from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any, BinaryIO, Iterator

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import AnalysisRun, Job, get_session
from datetime import datetime, timezone
import uuid
from routers.files import _guess_media_type, _parse_byte_range
from schemas import JobCreate
from scripts.bms_md.aggregate_children import publish_json_immutable
from scripts.bms_md.spawn_analysis import QUALIFIED_RUNTIME_SHA256
from services.analysis_registry import MD_CONVERGENCE_DIAGNOSTICS_ANALYSIS
from services.analysis_runs import _cache_key_for_subject, normalize_analysis_params, stable_json_hash
from services.md.results import (
    MDResultError,
    MIN_CONVERGENCE_FRAMES,
    _compute_replica_convergence_diagnostics,
    _extract_eligible_md_convergence_series,
    _job_root,
    analysis_report,
    artifact_inventory,
    completed_rmsd_reports,
    md_convergence_input_signature,
    open_verified_artifact,
    read_persisted_md_convergence_diagnostics,
    resolve_md_analysis_dir,
    result_record,
    summary,
)

from services.remote_execution.executor import _joined_thread, _join_mutation

router = APIRouter()
MD_AUTHORIZATION_SCOPE = "job-bound/no-authenticated-principal"


async def _job(job_id: str, session: AsyncSession) -> Job:
    job = await session.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


def _current_dynamics_generation(job: Job) -> tuple[Path, dict[str, Any], list[tuple[int, str, Path]], str, str]:
    parent_root = _job_root(result_record(job))
    aggregate_path = parent_root / "manifest.json"
    aggregate = json.loads(aggregate_path.read_text(encoding="utf-8"))
    replica_indices = sorted(int(item["replica_index"]) for item in aggregate.get("replicas") or [])
    manifest_records: list[tuple[int, str, Path]] = []
    for replica in replica_indices:
        manifest_path = parent_root / "replicas" / f"replica_{replica}" / "manifest.json"
        json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest_records.append((replica, hashlib.sha256(manifest_path.read_bytes()).hexdigest(), manifest_path))
    aggregate_sha256 = hashlib.sha256(aggregate_path.read_bytes()).hexdigest()
    manifest_set_sha256 = hashlib.sha256(
        json.dumps([(replica, digest) for replica, digest, _manifest in manifest_records], separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return parent_root, aggregate, manifest_records, aggregate_sha256, manifest_set_sha256


def _generation_matches_accepted(job: Job) -> bool:
    md = (job.provenance or {}).get("md") if isinstance(job.provenance, dict) else None
    if not isinstance(md, dict):
        return False
    try:
        _root, _aggregate, _records, aggregate_sha256, manifest_set_sha256 = _current_dynamics_generation(job)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False
    return (
        md.get("aggregate_manifest_sha256") == aggregate_sha256
        and md.get("replica_manifest_set_sha256") == manifest_set_sha256
    )


def _raise(error: MDResultError) -> None:
    raise HTTPException(status_code=error.status_code, detail={"code": error.code, "message": str(error)})


@router.get("/{job_id}/md/summary", description=f"Authorization scope: {MD_AUTHORIZATION_SCOPE}")
async def get_md_summary(job_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    try:
        return await _joined_thread(summary, result_record(await _job(job_id, session)))
    except MDResultError as exc:
        _raise(exc)


@router.get("/{job_id}/md/artifacts", description=f"Authorization scope: {MD_AUTHORIZATION_SCOPE}")
async def get_md_artifacts(job_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    try:
        return await _joined_thread(artifact_inventory, result_record(await _job(job_id, session)))
    except MDResultError as exc:
        _raise(exc)


@router.get("/{job_id}/md/analysis", description=f"Authorization scope: {MD_AUTHORIZATION_SCOPE}")
async def get_md_analysis(
    job_id: str,
    session: AsyncSession = Depends(get_session),
    recompute: bool = False,
) -> dict:
    try:
        job = await _job(job_id, session)
        record = result_record(job)
        report = await _joined_thread(analysis_report, record)
        completed_reports = completed_rmsd_reports(report.get("reports") or [])
        if _extract_eligible_md_convergence_series(completed_reports):
            sig = md_convergence_input_signature(completed_reports)
            definition, normalized_params = normalize_analysis_params(MD_CONVERGENCE_DIAGNOSTICS_ANALYSIS, None)
            params_hash = stable_json_hash(normalized_params)
            cache_key = _cache_key_for_subject(
                subject_kind="job",
                subject_id=job_id,
                analysis_type=definition.analysis_type,
                params=normalized_params,
                input_signature=sig,
                code_version=definition.version,
            )
            existing_run = (
                await session.execute(
                    select(AnalysisRun)
                    .where(
                        AnalysisRun.subject_kind == "job",
                        AnalysisRun.subject_id == job_id,
                        AnalysisRun.analysis_type == MD_CONVERGENCE_DIAGNOSTICS_ANALYSIS,
                        AnalysisRun.status == "completed",
                    )
                    .order_by(AnalysisRun.queued_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if (
                existing_run is not None
                and not recompute
                and existing_run.input_signature == sig
                and isinstance(existing_run.summary_json, dict)
                and existing_run.summary_json.get("replica_runs")
            ):
                conv = await _joined_thread(read_persisted_md_convergence_diagnostics, existing_run.summary_json)
                conv["analysis_run_id"] = existing_run.id
                conv["stale"] = False
                report["convergence_diagnostics"] = conv
            else:
                idem_prefix = None if recompute else f"bms:md-conv:{job_id}:{sig[:16]}"
                conv = await _joined_thread(
                    _compute_replica_convergence_diagnostics,
                    completed_reports,
                    idempotency_prefix=idem_prefix,
                    analysis_dir=resolve_md_analysis_dir(record),
                )
                if conv is not None:
                    if conv.get("status") == "available" and conv.get("stats_run"):
                        now = datetime.now(timezone.utc)
                        run_row = AnalysisRun(
                            id=str(uuid.uuid4()),
                            subject_kind="job",
                            subject_id=job_id,
                            analysis_type=definition.analysis_type,
                            input_signature=sig,
                            params_json=normalized_params,
                            params_hash=params_hash,
                            code_version=definition.version,
                            cache_key=cache_key,
                            status="completed",
                            supersedes_run_id=existing_run.id if existing_run is not None else None,
                            summary_json={
                                "stats_run": conv["stats_run"],
                                "stats_runs": conv.get("stats_runs") or [],
                                "stats_method_version": conv.get("stats_method_version"),
                                "replica_runs": [
                                    {"replica": r.get("replica"), "stats_run": r.get("stats_run")}
                                    for r in conv.get("replicas") or []
                                ],
                            },
                            result_inline_json=None,
                            queued_at=now,
                            started_at=now,
                            completed_at=now,
                        )
                        session.add(run_row)
                        await session.commit()
                        conv["analysis_run_id"] = run_row.id
                        conv["stale"] = False
                    report["convergence_diagnostics"] = conv
        elif completed_reports and all(len(r.get("points") or []) < MIN_CONVERGENCE_FRAMES for r in completed_reports):
            report["convergence_diagnostics"] = {
                "status": "unavailable", "reason": "insufficient_frames",
                "minimum_frames": MIN_CONVERGENCE_FRAMES, "replicas": [],
            }
        children = list(
            (
                await session.execute(
                    select(Job).where(
                        Job.parent_job_id == job_id,
                        Job.model_id == "molecular_dynamics",
                        Job.mode == "analyze",
                        Job.child_stage == "md_analysis",
                    )
                )
            ).scalars()
        )
        latest: dict[int, Job] = {}
        for child in children:
            params = child.params if isinstance(child.params, dict) else {}
            replica = params.get("md_replica_index")
            if type(replica) is not int:
                continue
            current = latest.get(replica)
            if current is None or (child.created_at, str(child.id)) > (current.created_at, str(current.id)):
                latest[replica] = child
        report["execution"] = [
            {"replica": replica, "job_id": child.id, "status": child.status,
             "error": child.error_message}
            for replica, child in sorted(latest.items())
        ]
        active = any(str(child.status or child.queue_status).lower() in {"queued", "running", "pending"} for child in children)
        raw_states = report.get("replica_states")
        states: list[Any] = raw_states if isinstance(raw_states, list) else []
        failed_or_missing = any(
            isinstance(state, dict) and state.get("status") in {"failed", "absent"}
            for state in states
        )
        md = (job.provenance or {}).get("md") if isinstance(job.provenance, dict) else None
        accepted_set = md.get("replica_manifest_set_sha256") if isinstance(md, dict) else None
        shared = bool(job.execution_target_id or (job.provenance or {}).get("component_context_path"))
        lifecycle_retrying = (isinstance(md, dict) and md.get("analysis_state") == "retrying"
                              and job.status != "failed" and not (shared and job.status == "completed"))
        analysis_incomplete = report.get("status") != "completed"
        if shared:
            # Current retained components, not replaced projections or an older
            # report, own shared retry eligibility. POST still owns admission.
            try:
                roster = await _joined_thread(_retained_analysis_roster, dict(job.provenance or {}),
                    str(job.id), job.execution_target_id or "local",
                    _job_root(result_record(job)))
            except (OSError, ValueError, TypeError, KeyError, MDResultError):
                roster = {}
            if roster:
                active = any(row["status"] in {"queued", "running", "uncertain"} for row in roster.values())
                failed_or_missing = any(row["status"] == "failed" for row in roster.values())
                analysis_incomplete = failed_or_missing
        generation_matches = await _joined_thread(_generation_matches_accepted, result_record(job))
        eligible = bool(
            analysis_incomplete
            and failed_or_missing
            and not active
            and not lifecycle_retrying
            and job.status != "cancelled" and not job.awaiting_input
            and isinstance(accepted_set, str)
            and generation_matches
        )
        report["retry"] = {
            "eligible": eligible,
            "active": active or lifecycle_retrying,
            "reason": (
                "failed_or_missing_analysis" if eligible
                else "dynamics_generation_changed" if failed_or_missing and not generation_matches
                else "analysis_not_retryable"
            ),
        }
        return report
    except MDResultError as exc:
        _raise(exc)


def _retained_analysis_roster(provenance: dict, root_job_id: str, target_id: str,
                              parent_root: Path) -> dict[int, dict]:
    """Resolve exact current requests, including retained but unprojected lanes."""
    context_path = provenance.get("component_context_path")
    if context_path:
        from scripts.lib.component_adapter import runtime_from_environment
        runtime = runtime_from_environment(Path(context_path))
        if runtime.root_job_id != root_job_id or runtime.target_id != target_id:
            raise ValueError("Retained analysis roster root/target conflicts")
        rows = runtime.children(root_job_id, "md_analysis")
    else:
        # Remote terminal return retains the real ledger snapshot even for lanes
        # the host importer did not project. Use its issued attempt identities.
        path = parent_root / ".bms-components.json"
        if not path.exists():
            return {}
        if path.is_symlink() or not path.is_file():
            raise ValueError("Retained analysis roster must be a regular publication")
        envelope = json.loads(path.read_bytes())
        receipt = provenance.get("remote_execution_receipt") or {}
        expected = receipt.get("component_context_identity") or provenance.get("assignment_context") or {}
        for key in ("root_job_id", "attempt_id", "target_id", "lease_id", "source_identity", "plan_sha256"):
            if envelope.get(key) != expected.get(key) or key not in expected:
                raise ValueError("Retained analysis roster attempt identity conflicts")
        if (envelope.get("schema_name") != "bms.component-projection.v1"
                or envelope.get("generation") != receipt.get("generation", 0)
                or envelope.get("current_plan_sha256") != receipt.get("plan_sha256", expected["plan_sha256"])):
            raise ValueError("Retained analysis roster generation conflicts")
        from component_runtime import ComponentRequest
        replaced = {row["original"] for row in envelope.get("replacements", [])}
        rows = []
        for row in [*envelope.get("components", []), *envelope.get("unprojected_components", [])]:
            request = ComponentRequest.capture(**row["request"])
            if request.component_id != row["component_id"]:
                raise ValueError("Retained analysis component request identity conflicts")
            if request.component_id not in replaced and request.stage == "md_analysis":
                rows.append(dict(id=request.component_id, status=row["state"],
                                 required=request.required, params=request.payload["params"]))
    roster = {}
    for row in rows:
        index = row["params"]["md_replica_index"]
        if type(index) is not int or index < 0 or index in roster:
            raise ValueError("Retained analysis roster replica identity conflicts")
        roster[index] = row
    return roster


@router.post("/{job_id}/md/analysis/retry", description=f"Authorization scope: {MD_AUTHORIZATION_SCOPE}")
async def retry_md_analysis(job_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    parent = (
        await session.execute(select(Job).where(Job.id == job_id).with_for_update())
    ).scalar_one_or_none()
    if parent is None:
        raise HTTPException(status_code=404, detail="Job not found")
    try:
        await _joined_thread(summary, result_record(parent))
    except MDResultError as exc:
        _raise(exc)
    if parent.model_id != "molecular_dynamics" or parent.mode != "simulate" or parent.parent_job_id is not None:
        raise HTTPException(status_code=409, detail={"code": "MD_PARENT_REQUIRED", "message": "MD parent job is required"})
    await session.refresh(parent)
    if parent.status == "cancelled" or parent.awaiting_input:
        raise HTTPException(status_code=409, detail={"code": "MD_ANALYSIS_RETRY_NOT_ELIGIBLE",
            "message": "MD cancellation or review owns the parent"})
    current_md = (parent.provenance or {}).get("md") if isinstance(parent.provenance, dict) else None
    retained_intent = (parent.provenance or {}).get("component_retry") or {}
    recovering = (retained_intent.get("actor") == "md-analysis-retry:" + job_id
                  and retained_intent.get("state") in {"pending", "requested", "uncertain"})
    shared = bool(parent.execution_target_id or (parent.provenance or {}).get("component_context_path"))
    if (isinstance(current_md, dict) and current_md.get("analysis_state") == "retrying"
            and parent.status != "failed" and not recovering
            and not (shared and parent.status == "completed")):
        raise HTTPException(
            status_code=409,
            detail={"code": "MD_ANALYSIS_RETRY_ACTIVE", "message": "An MD analysis retry is already active"},
        )

    children = list(
        (
            await session.execute(
                select(Job).where(
                    Job.parent_job_id == job_id,
                    Job.model_id == "molecular_dynamics",
                    Job.mode == "analyze",
                    Job.child_stage == "md_analysis",
                )
            )
        ).scalars()
    )
    latest: dict[int, Job] = {}
    for child in children:
        params = child.params if isinstance(child.params, dict) else {}
        replica = params.get("md_replica_index")
        if type(replica) is not int or replica < 0:
            continue
        current = latest.get(replica)
        if current is None or (child.created_at, str(child.id)) > (current.created_at, str(current.id)):
            latest[replica] = child
    active = [child for child in children if str(child.status or child.queue_status).lower() in {"queued", "running", "pending"}]
    if active and not recovering and not shared:
        raise HTTPException(
            status_code=409,
            detail={"code": "MD_ANALYSIS_RETRY_ACTIVE", "message": "An MD analysis retry is already active"},
        )

    try:
        parent_root, aggregate, manifest_records, current_aggregate_sha256, manifest_set_sha256 = await _joined_thread(
            _current_dynamics_generation, result_record(parent))
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "MD_DYNAMICS_GENERATION_INVALID", "message": "Accepted dynamics generation is unavailable or invalid"},
        ) from exc
    replica_indices = [replica for replica, _digest, _manifest in manifest_records]
    retry_indices = [
        replica
        for replica in replica_indices
        if replica not in latest or str(latest[replica].status or latest[replica].queue_status).lower() != "completed"
    ]
    if not retry_indices and not (parent.execution_target_id or (parent.provenance or {}).get("component_context_path")):
        raise HTTPException(
            status_code=409,
            detail={"code": "MD_ANALYSIS_RETRY_NOT_ELIGIBLE", "message": "No failed or missing MD analysis lane is retryable"},
        )

    accepted_sets = {
        value
        for child in (latest.values() if shared else children)
        if isinstance(child.params, dict)
        for value in [child.params.get("md_replica_manifest_set_sha256")]
        if isinstance(value, str)
    }
    if isinstance(current_md, dict) and isinstance(current_md.get("replica_manifest_set_sha256"), str):
        accepted_sets.add(current_md["replica_manifest_set_sha256"])
    if (
        not isinstance(current_md, dict)
        or current_md.get("aggregate_manifest_sha256") != current_aggregate_sha256
        or current_md.get("replica_manifest_set_sha256") != manifest_set_sha256
        or len(accepted_sets) != 1
        or manifest_set_sha256 not in accepted_sets
    ):
        raise HTTPException(
            status_code=409,
            detail={"code": "MD_DYNAMICS_GENERATION_CHANGED", "message": "Analysis retry must reuse the accepted immutable dynamics generation"},
        )

    approved = None
    if parent.execution_target_id:
        from services.remote_execution.manifest_store import hydrate_execution_plan_approval
        try:
            approved = hydrate_execution_plan_approval(
                (parent.provenance or {}).get('execution_plan_approval'),
                require_plan=True,
            ) or {}
        except ValueError:
            approved = {}
        plan = approved.get('plan') or {}
        templates = (plan.get('metadata') or {}).get('dynamic_templates') or []
        if (not approved.get('approval_digest') or plan.get('complete') is not True
                or not any((row.get('expansion_json') or {}).get('child_model') == 'molecular_dynamics'
                    and (row.get('expansion_json') or {}).get('child_mode') == 'analyze'
                    and (row.get('expansion_json') or {}).get('child_stage') == 'md_analysis'
                    for row in templates)):
            raise HTTPException(status_code=409, detail='Remote MD analysis retry requires its retained approved analysis expansion')

    shared_context = (parent.provenance or {}).get("component_context_path")
    if approved is not None or shared_context:
        from services.remote_execution.executor import retry_component_execution
        # The retained shared owner persists its own exact-operation intent and
        # reacquires the original target. Never submit a scheduler-visible leaf.
        try:
            roster = (await _joined_thread(_retained_analysis_roster, dict(parent.provenance or {}),
                str(parent.id), parent.execution_target_id or "local", parent_root) if not recovering else {})
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise HTTPException(status_code=409, detail={"code": "MD_ANALYSIS_RETRY_ACTUATION_UNCERTAIN",
                "message": "Retained runtime analysis roster requires same-attempt recovery"}) from exc
        # The existing authority replaces one exact failed component per operation.
        # A later explicit operator request addresses the next failed lane; never
        # launch a background roster retry or call one replacement roster success.
        if roster:
            retry_indices = sorted(index for index, row in roster.items()
                                   if row["status"] != "completed")
            if any(row["status"] in {"queued", "running", "uncertain"} for row in roster.values()):
                raise HTTPException(status_code=409, detail={"code": "MD_ANALYSIS_RETRY_ACTIVE",
                    "message": "Retained analysis components are still active"})
        elif active and not recovering:
            raise HTTPException(status_code=409, detail={"code": "MD_ANALYSIS_RETRY_ACTIVE",
                "message": "An MD analysis retry is already active"})
        if recovering and not retry_indices:
            retry_indices = replica_indices
        if not retry_indices:
            raise HTTPException(status_code=409, detail={"code": "MD_ANALYSIS_RETRY_NOT_ELIGIBLE",
                "message": "No failed or missing MD analysis lane is retryable"})
        selected_index = retry_indices[0]
        source = latest.get(selected_index)
        component_id = (roster[selected_index]["id"] if selected_index in roster else
                        str((source.provenance or {}).get("component_id") or source.id) if source else None)
        if recovering:
            component_id = retained_intent["component_id"]
        if component_id is None:
            raise HTTPException(status_code=409, detail={"code": "MD_ANALYSIS_RETRY_ACTUATION_UNCERTAIN",
                "message": "Retained runtime analysis roster is unavailable; no component identity was invented"})
        operation_id = "md-analysis:" + hashlib.sha256(json.dumps(
            [job_id, parent.remote_attempt_id, manifest_set_sha256, selected_index, component_id],
            separators=(",", ":"),
        ).encode()).hexdigest()
        if recovering:
            operation_id = retained_intent["operation_id"]
        try:
            receipt = await retry_component_execution(session, parent,
                component_id=component_id, operation_id=operation_id,
                actor="md-analysis-retry:" + job_id, failure_code="execution_failed")
        except Exception as exc:
            # The shared outbox remains the uncertainty owner. No replacement
            # Jobs, fallback leaf admission or automatic replay is introduced.
            raise HTTPException(status_code=409, detail={
                "code": "MD_ANALYSIS_RETRY_ACTUATION_UNCERTAIN",
                "message": "Retained shared analysis retry requires explicit same-operation recovery",
            }) from exc
        await session.refresh(parent)
        if parent.status == "cancelled" or parent.awaiting_input:
            return {"schema": "bms.md.analysis-retry.v1", "status": "cancelled",
                "created_child_ids": []}
        from services.md.state import apply_remote_md_analysis_retrying
        if not await apply_remote_md_analysis_retrying(
            session,
            parent,
            aggregate_manifest_sha256=current_aggregate_sha256,
            replica_manifest_set_sha256=manifest_set_sha256,
        ):
            await session.refresh(parent)
            return {"schema": "bms.md.analysis-retry.v1", "status": "cancelled" if parent.status == "cancelled" else "ownership_changed",
                "created_child_ids": []}
        child_id = receipt.get("child_job_id") or receipt.get("component_id")
        selected_index = ((receipt.get("replacement") or {}).get("payload") or {}).get("params", {}).get("md_replica_index", selected_index)
        return {"schema": "bms.md.analysis-retry.v1", "status": "scheduled",
            "created_child_ids": [str(child_id)] if child_id else [],
            "scheduled_replica_indices": [selected_index],
            "remaining_replica_indices": [index for index in retry_indices if index != selected_index]}

    from services.md.state import (
        mark_md_analysis_retry_child_cancelled,
        mark_md_analysis_retry_failed,
        mark_md_analysis_retrying,
    )
    await mark_md_analysis_retrying(
        session,
        parent,
        aggregate_manifest_sha256=current_aggregate_sha256,
        replica_manifest_set_sha256=manifest_set_sha256,
    )

    from services.job_submission import submit_job

    created_ids: list[str] = []
    work_item_dir = parent_root / "orchestration" / "analysis_retry_work_items"
    try:
        for replica, digest, manifest in manifest_records:
            if replica not in retry_indices:
                continue
            work_item = {
                "schema": "bms.md.analysis-work-item.v1",
                "job_id": job_id,
                "replica_index": replica,
                "manifest": str(manifest),
                "manifest_sha256": digest,
                "replica_manifest_set_sha256": manifest_set_sha256,
            }
            work_item_path = work_item_dir / f"replica_{replica}.json"
            await _joined_thread(publish_json_immutable, work_item, work_item_path)
            child_request = JobCreate(
                    name=f"{parent.name} - MD analysis retry replica {replica}",
                    model_id="molecular_dynamics",
                    mode="analyze",
                    params={
                        "md_analysis_work_item": str(work_item_path),
                        "md_analysis_sif_sha256": QUALIFIED_RUNTIME_SHA256,
                        "md_replica_index": replica,
                        "md_replica_manifest_sha256": digest,
                        "md_replica_manifest_set_sha256": manifest_set_sha256,
                        "lineage_root_job_id": job_id,
                    },
                    parent_job_id=job_id,
                    batch_id=job_id,
                    batch_name=parent.name,
                    child_stage="md_analysis",
                    pinned_gpu=None,
                    sequence_length=None,
                )
            response = await submit_job(child_request, BackgroundTasks(), session)
            created_ids.append(str(response.id))
    except Exception as exc:
        await session.rollback()
        from services.job_control import cancel_job_lineage

        for created_id in created_ids:
            try:
                await cancel_job_lineage(
                    created_id,
                    session,
                    error_message="Cancelled after incomplete MD analysis retry admission",
                )
            except Exception:
                await session.rollback()
                await mark_md_analysis_retry_child_cancelled(session, created_id)
        failed_parent = await _job(job_id, session)
        await mark_md_analysis_retry_failed(
            session,
            failed_parent,
            aggregate_manifest_sha256=current_aggregate_sha256,
            replica_manifest_set_sha256=manifest_set_sha256,
            created_child_ids=created_ids,
        )
        raise HTTPException(
            status_code=500,
            detail={
                "code": "MD_ANALYSIS_RETRY_SCHEDULING_FAILED",
                "message": "MD analysis retry scheduling failed; any partially created children were cancelled and remain recorded for reconciliation",
            },
        ) from exc
    return {"schema": "bms.md.analysis-retry.v1", "status": "scheduled", "created_child_ids": created_ids}


def _iter_verified_handle(handle: BinaryIO, start: int, end: int) -> Iterator[bytes]:
    remaining = end - start + 1
    try:
        handle.seek(start)
        while remaining:
            chunk = handle.read(min(1024 * 1024, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        handle.close()


def _stream_verified_artifact(
    handle: BinaryIO,
    *,
    name: str,
    size: int,
    request: Request,
    sha256: str | None = None,
) -> Response:
    etag = f'"sha256:{sha256}"' if sha256 else None
    headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=3600, immutable" if etag else "no-store, no-cache, must-revalidate",
        "X-Content-Type-Options": "nosniff",
    }
    if etag:
        headers["ETag"] = etag
        if_none_match = request.headers.get("if-none-match")
        if if_none_match and etag in {token.strip() for token in if_none_match.split(",")}:
            handle.close()
            return Response(status_code=304, headers=headers)
    range_header = request.headers.get("range")
    status_code = 200
    start, end = 0, size - 1
    if range_header:
        try:
            start, end = _parse_byte_range(range_header, size)
        except ValueError:
            handle.close()
            return Response(
                status_code=416,
                headers={**headers, "Content-Range": f"bytes */{size}", "Content-Length": "0"},
            )
        status_code = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(end - start + 1)
    return StreamingResponse(
        _iter_verified_handle(handle, start, end),
        status_code=status_code,
        headers=headers,
        media_type=_guess_media_type(Path(name)),
    )


@router.get("/{job_id}/md/artifacts/{artifact_id}/content", description=f"Authorization scope: {MD_AUTHORIZATION_SCOPE}")
async def get_md_artifact_content(job_id: str, artifact_id: str, request: Request, session: AsyncSession = Depends(get_session)):
    try:
        record = result_record(await _job(job_id, session))
        task = asyncio.create_task(asyncio.to_thread(open_verified_artifact, record, artifact_id))
        try:
            artifact, handle = await asyncio.shield(task)
        except asyncio.CancelledError:
            await _join_mutation(task)
            if not task.cancelled() and task.exception() is None:
                task.result()[1].close()
            raise
        return _stream_verified_artifact(
            handle,
            name=artifact.path.name,
            size=artifact.bytes,
            request=request,
            sha256=artifact.sha256,
        )
    except MDResultError as exc:
        _raise(exc)
