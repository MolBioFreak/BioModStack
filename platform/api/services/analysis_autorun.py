from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
import time
from typing import Iterable, Mapping, Sequence
import weakref

from sqlalchemy import select

import database
from database import AnalysisRun, Design, Job, async_session
from services.analysis_registry import (
    ANTIBODY_ANNOTATION_PACK_ANALYSIS,
    CHAIN_METRICS_ANALYSIS,
    FAMPNN_PSCE_PROFILE_ANALYSIS,
    FRUSTRATOMETER_SUMMARY_ANALYSIS,
    IPSAE_INTERFACE_ANALYSIS,
    JOB_CORRELATION_MATRIX_ANALYSIS,
    JOB_METRIC_SUMMARY_ANALYSIS,
    PAE_MATRIX_ANALYSIS,
    BINDER_POSE_COMPARISON_ANALYSIS,
    STRUCTURE_SUMMARY_ANALYSIS,
)
from services.analysis_runs import (
    REUSABLE_ANALYSIS_STATUSES, normalize_analysis_params,
    request_design_analysis, request_job_analysis, stable_json_hash,
)
from runtime_policy import acquire_workflow_mutation_lease, run_with_workflow_mutation_lease


logger = logging.getLogger(__name__)

_RECENT_AUTORUN_REQUESTS: dict[str, float] = {}
_AUTORUN_DEBOUNCE_SECONDS = 45.0
# Round predictions found fully analyzed by a pass. Scheduler recovery re-checks every completed
# prediction on each cycle; a settled one is left alone for a while instead of re-reading its
# designs and analysis runs. Completion and ingest callers do not consult this.
_SETTLED_ROUND_PREDICTIONS: dict[str, float] = {}
_SETTLED_RECOVERY_SECONDS = 600.0
_INITIAL_ASYNC_SESSION = async_session
_JOB_AUTORUN_LOCKS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[str, tuple[asyncio.Lock, int]]
] = weakref.WeakKeyDictionary()


def _session_factory():
    if async_session is not _INITIAL_ASYNC_SESSION:
        return async_session
    return database.async_session


@asynccontextmanager
async def _job_autorun_lock(job_id: str):
    loop = asyncio.get_running_loop()
    locks = _JOB_AUTORUN_LOCKS.setdefault(loop, {})
    lock, waiters = locks.get(job_id, (None, 0))
    if lock is None:
        lock = asyncio.Lock()
    locks[job_id] = (lock, waiters + 1)
    try:
        async with lock:
            yield
    finally:
        current = locks.get(job_id)
        if current is not None:
            cur_lock, cur_waiters = current
            if cur_waiters <= 1:
                locks.pop(job_id, None)
            else:
                locks[job_id] = (cur_lock, cur_waiters - 1)


def recently_settled(job_id: str | None) -> bool:
    """True when the last pass for this round prediction found every analysis already recorded."""
    settled = _SETTLED_ROUND_PREDICTIONS.get(str(job_id or "").strip())
    return settled is not None and (time.monotonic() - settled) < _SETTLED_RECOVERY_SECONDS


def _autorun_max_designs() -> int:
    try:
        return max(1, int(os.getenv("BMS_ANALYSIS_AUTORUN_MAX_DESIGNS", "500")))
    except (TypeError, ValueError):
        return 500


def _is_antibody_like_job(job: Job | None) -> bool:
    if job is None:
        return False
    model_id = str(job.model_id or "").strip().lower()
    mode = str(job.mode or "").strip().lower()
    name = str(job.name or "").strip().lower()
    return (
        model_id in {"rfantibody", "antibody_child"} or
        "antibody" in model_id or
        "antibody" in mode or
        "nanobody" in mode or
        "vhh" in mode or
        "antibody" in name or
        "nanobody" in name or
        "vhh" in name
    )


def _terminal_or_review_ready(job: Job | None) -> bool:
    if job is None:
        return False
    status = str(job.status or "").strip().lower()
    return status in {"completed", "awaiting_input"}


def _is_binder_round_prediction(job: Job) -> bool:
    step = (job.provenance or {}).get("binder_round_step")
    return (isinstance(step, dict) and step.get("schema_version") == 1
            and step.get("stage") == "prediction")


def _viewer_minimum_analysis_types(job: Job, design: Design) -> list[str]:
    analysis_types = [
        STRUCTURE_SUMMARY_ANALYSIS,
        CHAIN_METRICS_ANALYSIS,
    ]
    if design.aligned_error_path and design.aligned_error_format:
        analysis_types.append(IPSAE_INTERFACE_ANALYSIS)
    if _is_binder_round_prediction(job):
        # Native confidence has its own immutable publication; it need not have
        # the legacy Design aligned_error_path fields. These are observations,
        # not success conditions for the prediction or its source candidate.
        if job.model_id in {"protenix", "opendde", "boltz2"}:
            analysis_types.extend([PAE_MATRIX_ANALYSIS, IPSAE_INTERFACE_ANALYSIS])
        analysis_types.append(BINDER_POSE_COMPARISON_ANALYSIS)
    if _is_antibody_like_job(job):
        analysis_types.append(ANTIBODY_ANNOTATION_PACK_ANALYSIS)
    if design.fampnn_psce is not None:
        analysis_types.append(FAMPNN_PSCE_PROFILE_ANALYSIS)
    return analysis_types


def _iter_unique(items: Sequence[str]) -> Iterable[str]:
    seen: set[str] = set()
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        yield item


_JOB_STATS_ANALYSIS_TYPES = (
    JOB_METRIC_SUMMARY_ANALYSIS,
    JOB_CORRELATION_MATRIX_ANALYSIS,
)


def _resolve_bioemu2_result_root(job: Job) -> Path | None:
    raw_output_dir = str(job.output_dir or "").strip()
    if not raw_output_dir:
        return None
    output_path = Path(raw_output_dir)
    if not output_path.exists() or not output_path.is_dir():
        return None
    from services.conformational_mapping.bioemu2_contract import BIOEMU2_BACKEND_DIR

    exact_roots = (
        output_path / "final" / "conformational_mapping" / BIOEMU2_BACKEND_DIR / "canonical_result",
        output_path / "final" / "conformational_mapping" / BIOEMU2_BACKEND_DIR,
        output_path / BIOEMU2_BACKEND_DIR / "canonical_result",
        output_path / BIOEMU2_BACKEND_DIR,
        output_path,
    )
    for candidate in exact_roots:
        if (
            candidate.is_dir()
            and not candidate.is_symlink()
            and (candidate / "cm_native_artifacts_v1.json").is_file()
            and (candidate / "cm_ensemble_v1.json").is_file()
        ):
            return candidate
    return None


async def _ensure_bioemu2_job_analytics(session, job: Job) -> tuple[int, int, int]:
    queued = reused = skipped = 0
    from database import ConformationalMappingRecord, ConformationalMappingRequest
    from services.conformational_mapping.bioemu2_contract import BIOEMU2_BACKEND
    from services.conformational_mapping.bioemu2_convergence import (
        BIOEMU2_CONVERGENCE_RECORD_KEY,
        ingest_bioemu2_convergence_for_job,
    )
    from services.conformational_mapping.bioemu2_mds import (
        BIOEMU2_MDS_RECORD_KEY,
        ingest_bioemu2_mds_for_job,
    )
    from services.scientific_artifacts import resolve_json_value

    cm_req = (
        await session.execute(
            select(ConformationalMappingRequest).where(
                ConformationalMappingRequest.job_id == str(job.id),
            )
        )
    ).scalar_one_or_none()
    if cm_req is None or cm_req.backend != BIOEMU2_BACKEND:
        return queued, reused, skipped

    result_root = _resolve_bioemu2_result_root(job)
    if result_root is None:
        return queued, reused, skipped

    rec_rows = list(
        (
            await session.execute(
                select(ConformationalMappingRecord).where(
                    ConformationalMappingRecord.request_id == str(cm_req.request_id),
                    ConformationalMappingRecord.record_type.in_(("bioemu2_mds", "bioemu2_convergence")),
                )
            )
        ).scalars().all()
    )
    existing_by_key = {
        (row.record_type, row.record_key): resolve_json_value(row.payload_json)
        for row in rec_rows
    }
    dirty = False

    existing_mds = existing_by_key.get(("bioemu2_mds", BIOEMU2_MDS_RECORD_KEY))
    mds_settled = (
        isinstance(existing_mds, Mapping)
        and (
            existing_mds.get("status") == "available"
            or (
                existing_mds.get("status") == "unavailable"
                and existing_mds.get("reason") in {"insufficient_candidates", "exceeds_toolkit_limit"}
            )
            or (
                existing_mds.get("status") == "not_computed"
                and existing_mds.get("reason") == "empty_distance_matrix"
            )
        )
    )
    if mds_settled:
        reused += 1
    else:
        try:
            async with session.begin_nested():
                mds_res = await ingest_bioemu2_mds_for_job(
                    session,
                    job,
                    request_id=str(cm_req.request_id),
                    result_root=result_root,
                )
            if mds_res is None:
                skipped += 1
            else:
                dirty = True
                if mds_res.get("status") == "available":
                    queued += 1
                else:
                    skipped += 1
        except Exception as exc:
            skipped += 1
            logger.warning("[ANALYSIS AUTO] BioEmu2 MDS recovery failed for %s (%s): %s", job.name, job.id, exc)

    req_bioemu2 = (cm_req.request_json or {}).get("bioemu2")
    req_prop = req_bioemu2.get("propagation") if isinstance(req_bioemu2, Mapping) else None
    is_rollout = (
        isinstance(req_bioemu2, Mapping)
        and req_bioemu2.get("sampling_kind") == "propagation"
        and isinstance(req_prop, Mapping)
        and req_prop.get("propagation_mode") == "rollout"
    )
    if is_rollout:
        existing_conv = existing_by_key.get(("bioemu2_convergence", BIOEMU2_CONVERGENCE_RECORD_KEY))
        conv_settled = (
            isinstance(existing_conv, Mapping)
            and (
                existing_conv.get("status") == "available"
                or (
                    existing_conv.get("status") == "unavailable"
                    and existing_conv.get("reason") == "insufficient_frames"
                )
            )
        )
        if conv_settled:
            reused += 1
        else:
            try:
                async with session.begin_nested():
                    conv_res = await ingest_bioemu2_convergence_for_job(
                        session,
                        job,
                        request_id=str(cm_req.request_id),
                        result_root=result_root,
                    )
                if conv_res is None:
                    skipped += 1
                else:
                    dirty = True
                    if conv_res.get("status") == "available":
                        queued += 1
                    else:
                        skipped += 1
            except Exception as exc:
                skipped += 1
                logger.warning(
                    "[ANALYSIS AUTO] BioEmu2 rollout convergence recovery failed for %s (%s): %s",
                    job.name,
                    job.id,
                    exc,
                )

    if dirty:
        await session.commit()
    return queued, reused, skipped


async def _ensure_job_stats_analyses(
    session,
    job: Job,
    *,
    existing_job_tasks: set[tuple[str, str, str]] | None = None,
) -> dict[str, int]:
    queued = reused = skipped = 0
    if str(job.model_id or "").strip().lower() == "pytorch_frustratometer":
        try:
            _r, wr = await request_job_analysis(session, job, FRUSTRATOMETER_SUMMARY_ANALYSIS, requested_by="system:auto")
            reused += int(bool(wr)); queued += int(not wr)
        except ValueError:
            skipped += 1
        return {"queued": queued, "reused": reused, "skipped": skipped}
    if str(job.model_id or "").strip().lower() == "conformational_mapping":
        try:
            bq, br, bs = await _ensure_bioemu2_job_analytics(session, job)
            queued += bq
            reused += br
            skipped += bs
        except Exception as exc:
            skipped += 1
            logger.warning("[ANALYSIS AUTO] BioEmu2 analytics recovery failed for %s (%s): %s", job.name, job.id, exc)
    for analysis_type in _JOB_STATS_ANALYSIS_TYPES:
        if existing_job_tasks is not None:
            definition, params = normalize_analysis_params(analysis_type, None)
            if (analysis_type, definition.version, stable_json_hash(params)) in existing_job_tasks:
                reused += 1
                continue
        try:
            _r, wr = await request_job_analysis(session, job, analysis_type, requested_by="system:auto")
            reused += int(bool(wr)); queued += int(not wr)
        except ValueError:
            skipped += 1
    if not job.output_dir:
        return {"queued": queued, "reused": reused, "skipped": skipped}
    try:
        from services.frustratometer.jobs import list_published_candidates, load_frustratometer_job_output_root
        cp = await list_published_candidates(session, str(job.id))
        for cand in (cp.get("candidates") or []):
            cid = str((cand or {}).get("candidate_id") or "").strip()
            if not cid or (cand or {}).get("status") != "completed":
                continue
            try:
                tj, _rt = await load_frustratometer_job_output_root(session, str(job.id), cid)
                ec = "" if str(tj.id) != str(job.id) else cid
                _r, wr = await request_job_analysis(session, tj, FRUSTRATOMETER_SUMMARY_ANALYSIS, raw_params={"candidate_id": ec}, requested_by="system:auto")
                reused += int(bool(wr)); queued += int(not wr)
            except Exception:
                skipped += 1
    except Exception:
        pass
    return {"queued": queued, "reused": reused, "skipped": skipped}

async def ensure_viewer_minimum_analyses_for_job(job_id: str) -> dict[str, int]:
    normalized_job_id = str(job_id or "").strip()
    if not normalized_job_id:
        return {"designs": 0, "queued": 0, "reused": 0, "skipped": 0}
    async with _job_autorun_lock(normalized_job_id):
        return await _ensure_viewer_minimum_analyses_for_job_unlocked(normalized_job_id)


async def _ensure_viewer_minimum_analyses_for_job_unlocked(job_id: str) -> dict[str, int]:
    async with _session_factory()() as session:
        result = await session.execute(select(Job).where(Job.id == str(job_id)))
        job = result.scalar_one_or_none()
        if job is None or not _terminal_or_review_ready(job):
            return {"designs": 0, "queued": 0, "reused": 0, "skipped": 0}

        # Prioritize top-level/results-view jobs to avoid duplicating auto work on
        # every transient child shard that also writes structures.
        if (job.parent_job_id and not _is_binder_round_prediction(job)
                and str(job.model_id or "").strip().lower() != "pytorch_frustratometer"
                and str(job.status or "").strip().lower() != "awaiting_input"):
            return {"designs": 0, "queued": 0, "reused": 0, "skipped": 0}

        round_prediction = _is_binder_round_prediction(job)
        existing_job_tasks: set[tuple[str, str, str]] | None = None
        if round_prediction:
            job_task_rows = await session.execute(
                select(
                    AnalysisRun.analysis_type,
                    AnalysisRun.code_version,
                    AnalysisRun.params_hash,
                ).where(
                    AnalysisRun.subject_kind == "job",
                    AnalysisRun.subject_id == str(job.id),
                    AnalysisRun.status.in_(REUSABLE_ANALYSIS_STATUSES),
                )
            )
            existing_job_tasks = {tuple(row) for row in job_task_rows}

        # Queue job-level stats analyses in an isolated error boundary independent
        # of the 500-design per-design viewer cap (R09).
        try:
            await _ensure_job_stats_analyses(session, job, existing_job_tasks=existing_job_tasks)
        except Exception as exc:
            logger.warning(
                "[ANALYSIS AUTO] Failed job-level stats queueing for %s (%s): %s",
                job.name,
                job.id,
                exc,
            )

        design_result = await session.execute(
            select(Design)
            .where(Design.job_id == str(job.id))
            .order_by(Design.created_at.asc(), Design.id.asc())
        )
        designs = list(design_result.scalars().all())
        design_count = len(designs)
        if design_count == 0:
            return {"designs": 0, "queued": 0, "reused": 0, "skipped": 0}
        if design_count > _autorun_max_designs() and not round_prediction:
            logger.info(
                "[ANALYSIS AUTO] Skipping viewer-minimum bundle for %s (%s designs exceeds cap %s)",
                job.name,
                design_count,
                _autorun_max_designs(),
            )
            return {"designs": design_count, "queued": 0, "reused": 0, "skipped": design_count}

        queued = 0
        reused = 0
        skipped = 0
        failed = 0
        # Round recovery finds missing default analysis tasks, rather than
        # reopening immutable native publications for every historical sample
        # on every scheduler poll. Explicit analysis requests retain the normal
        # signature/readback checks at their owning API and worker boundaries.
        existing_round_tasks = set()
        if round_prediction:
            rows = await session.execute(select(
                AnalysisRun.subject_id, AnalysisRun.analysis_type,
                AnalysisRun.code_version, AnalysisRun.params_hash,
            ).join(Design, Design.id == AnalysisRun.subject_id).where(
                Design.job_id == str(job.id), AnalysisRun.subject_kind == 'design',
                AnalysisRun.status.in_(REUSABLE_ANALYSIS_STATUSES),
            ))
            existing_round_tasks = {tuple(row) for row in rows}
        for design in designs:
            if not design.pdb_path:
                skipped += 1
                continue
            for analysis_type in _iter_unique(_viewer_minimum_analysis_types(job, design)):
                try:
                    if round_prediction:
                        definition, params = normalize_analysis_params(analysis_type, None)
                        if (design.id, analysis_type, definition.version,
                                stable_json_hash(params)) in existing_round_tasks:
                            reused += 1
                            continue
                    _run, was_reused = await request_design_analysis(
                        session,
                        design,
                        analysis_type,
                        requested_by="system:auto",
                    )
                    if was_reused:
                        reused += 1
                    else:
                        queued += 1
                except Exception as exc:
                    failed += 1
                    logger.warning(
                        "[ANALYSIS AUTO] Failed to queue %s for %s (%s): %s",
                        analysis_type,
                        design.name,
                        design.id,
                        exc,
                    )
        logger.info(
            "[ANALYSIS AUTO] Viewer-minimum bundle queued for %s: designs=%s queued=%s reused=%s skipped=%s",
            job.name,
            design_count,
            queued,
            reused,
            skipped,
        )
        if round_prediction and reused and not (queued or skipped or failed):
            _SETTLED_ROUND_PREDICTIONS[str(job.id)] = time.monotonic()
        else:
            _SETTLED_ROUND_PREDICTIONS.pop(str(job.id), None)
        return {"designs": design_count, "queued": queued, "reused": reused, "skipped": skipped}


def schedule_viewer_minimum_analyses_for_job(job_id: str | None) -> bool:
    if not job_id:
        return False
    normalized = str(job_id).strip()
    if not normalized:
        return False

    now = time.monotonic()
    last_requested = _RECENT_AUTORUN_REQUESTS.get(normalized)
    if last_requested is not None and (now - last_requested) < _AUTORUN_DEBOUNCE_SECONDS:
        return False
    _RECENT_AUTORUN_REQUESTS[normalized] = now

    async def _runner() -> None:
        try:
            await ensure_viewer_minimum_analyses_for_job(normalized)
        except Exception as exc:
            logger.warning("[ANALYSIS AUTO] Failed viewer-minimum autorun for %s: %s", normalized, exc)

    mutation_lease = acquire_workflow_mutation_lease()
    operation = _runner()
    try:
        asyncio.create_task(run_with_workflow_mutation_lease(mutation_lease, operation))
    except BaseException:
        operation.close()
        mutation_lease.close()
        raise
    return True

