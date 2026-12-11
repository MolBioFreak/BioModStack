from __future__ import annotations

from datetime import datetime
import mimetypes
import json
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select, update

from database import Job, JobArtifact, MdAttemptSegment, MdReplicaRun, MdRun
from services.md.results import (
    MDJobRecord, MDResultError, _load_inventory, _open_verified_descriptor, _analysis_inventory, _load_json,
    apply_completion_barrier, completion_barrier, result_record, optional_analysis,
)


_ARTIFACT_NAMESPACE = uuid.UUID("c87eb7cb-9684-470a-9b63-10b9500beef1")


def _read_frame_endpoints(root, inventory):
    endpoints: dict[int, tuple[int, float, int, float]] = {}
    for item in inventory:
        if item.semantic_role != "trajectory_frame_map":
            continue
        try:
            _artifact, handle = _open_verified_descriptor(root, item)
            with handle:
                frame_map = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise MDResultError("MD_ARTIFACT_PROVENANCE_INVALID", "MD frame-map artifact cannot be decoded", 409) from exc
        frames = frame_map.get("frames") if isinstance(frame_map, dict) else None
        if not isinstance(frames, list) or not frames:
            raise MDResultError("MD_ARTIFACT_PROVENANCE_INVALID", "MD frame-map artifact has no governed frames", 409)
        first, last = frames[0], frames[-1]
        if not isinstance(first, dict) or not isinstance(last, dict):
            raise MDResultError("MD_ARTIFACT_PROVENANCE_INVALID", "MD frame-map artifact has invalid endpoint records", 409)
        try:
            endpoints[item.replica_index] = (
                int(first["step"]), float(first["time_ps"]),
                int(last["step"]), float(last["time_ps"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise MDResultError("MD_ARTIFACT_PROVENANCE_INVALID", "MD frame-map artifact has invalid endpoint values", 409) from exc

    return endpoints


def _prepare_completion(job):
    digests = {}
    inventory = _load_inventory(job, include_analysis=not optional_analysis((job.params or {}).get("md_job_spec")), _digests=digests)
    snapshot = completion_barrier(job, _inventory=inventory, _digests=digests)
    if optional_analysis((job.params or {}).get("md_job_spec")):
        try:
            analyses = _analysis_inventory(inventory[0], inventory[1], job, _digests=digests)
            for artifact in analyses:
                if artifact.bytes <= 0:
                    raise MDResultError('MD_ANALYSIS_ARTIFACT_MANIFEST_INVALID', 'MD analysis artifact is empty', 409)
                _artifact, handle = _open_verified_descriptor(inventory[0], artifact)
                handle.close()
            inventory[2].extend(analyses)
        except MDResultError as exc:
            snapshot['analysis_state'] = 'failed'
            snapshot['analysis_error'] = {'code': exc.code, 'message': str(exc)}
    return snapshot, inventory, _read_frame_endpoints(inventory[0], inventory[2])


async def _ingest_durable_artifacts(job: MDJobRecord, session: Any, *, _inventory=None, _frame_endpoints=None) -> None:
    if job.params is None:
        raise MDResultError("MD_ARTIFACT_PROVENANCE_INVALID", "MD requested protocol is missing", 409)
    from services.remote_execution.executor import _joined_thread
    record = result_record(job)
    root, _aggregate, inventory = (_inventory if _inventory is not None
        else await _joined_thread(_load_inventory, record))
    replicas = list((await session.scalars(
        select(MdReplicaRun).where(MdReplicaRun.md_job_id == job.id)
        .order_by(MdReplicaRun.replica_index, MdReplicaRun.attempt.desc())
    )).all())
    replicas_by_index: dict[int, MdReplicaRun] = {}
    for replica in replicas:
        replicas_by_index.setdefault(replica.replica_index, replica)
    replicas = list(replicas_by_index.values())
    if {replica.child_job_id for replica in replicas} != set(_aggregate["lineage"]["child_ids"]):
        raise MDResultError("MD_ARTIFACT_PROVENANCE_INVALID", "MD result children do not match latest durable replica attempts", 409)
    segments = list((await session.scalars(
        select(MdAttemptSegment)
        .join(MdReplicaRun, MdReplicaRun.id == MdAttemptSegment.replica_run_id)
        .where(MdReplicaRun.md_job_id == job.id)
        .execution_options(populate_existing=True)
        .order_by(MdAttemptSegment.replica_run_id, MdAttemptSegment.segment_index.desc())
    )).all())
    latest_segment: dict[str, MdAttemptSegment] = {}
    for segment in segments:
        latest_segment.setdefault(segment.replica_run_id, segment)

    # Reject before either native endpoint updates or legacy frame-map closure.
    for replica in replicas:
        segment = latest_segment.get(replica.id)
        if segment is not None and segment.state in {'failed', 'cancelled', 'orphaned'}:
            raise MDResultError('MD_COMPLETION_CONFLICT', 'Native completion would rewrite a failed segment', 409)

    id_by_artifact = {
        item.artifact_id: str(uuid.uuid5(
            _ARTIFACT_NAMESPACE,
            f"{job.id}:{item.replica_index}:{item.path.relative_to(root).as_posix()}:{item.sha256}",
        ))
        for item in inventory
    }
    trajectories = {
        (item.replica_index, item.sha256): item
        for item in inventory if item.semantic_role == "analysis_trajectory"
    }
    existing_rows = list((await session.scalars(
        select(JobArtifact).where(JobArtifact.owner_job_id.in_([
            replica.child_job_id for replica in replicas if replica.child_job_id
        ]))
    )).all()) if replicas else []
    existing = {(row.owner_job_id, row.attempt, row.logical_path): row for row in existing_rows}
    frame_endpoints = (_frame_endpoints if _frame_endpoints is not None
        else await _joined_thread(_read_frame_endpoints, root, inventory))
    native = job.params["md_job_spec"].get("schema") == "bms.md.job.v3"
    if native:
        # Native checkpoint observations, not authored durations or saved frames,
        # describe actual endpoints (including compiled TPR and nonzero tinit).
        for index, replica in replicas_by_index.items():
            manifest = await _joined_thread(_load_json, root / "replicas" / f"replica_{index}" / "manifest.json", "MD_REPLICA_MANIFEST_INVALID")
            endpoint = manifest.get("native_endpoints", {}).get(manifest.get("final_stage"), {})
            segment = latest_segment.get(replica.id)
            if segment is not None:
                if type(endpoint.get("step")) is int:
                    segment.end_step = endpoint["step"]
                if isinstance(endpoint.get("time_ps"), (int, float)):
                    segment.end_time_ps = endpoint["time_ps"]
    for replica_index, endpoint in (() if native else frame_endpoints.items()):
        replica = replicas_by_index.get(replica_index)
        segment = latest_segment.get(replica.id) if replica is not None else None
        if segment is None:
            raise MDResultError("MD_ARTIFACT_PROVENANCE_INVALID", "MD frame-map endpoint has no durable segment owner", 409)
        # Frame endpoints describe saved samples of the whole append trajectory,
        # not segment boundaries (a checkpoint may lie between saved frames).
        production = job.params["md_job_spec"]["stages"]["production"]
        end_step = int(production["steps"])
        end_time_ps = end_step * float(production["timestep_fs"]) / 1000.0
        if not (0 <= endpoint[0] <= endpoint[2] <= end_step and 0 <= endpoint[1] <= endpoint[3] <= end_time_ps):
            raise MDResultError("MD_ARTIFACT_PROVENANCE_INVALID", "MD frame-map lies outside completed production bounds", 409)
        if ((segment.end_step is not None and segment.end_step != end_step)
                or (segment.end_time_ps is not None and segment.end_time_ps != end_time_ps)):
            raise MDResultError("MD_ARTIFACT_PROVENANCE_INVALID", "MD production endpoint conflicts with durable segment state", 409)
        if segment.source_checkpoint_id is None:
            if segment.start_step not in (None, 0) or segment.start_time_ps not in (None, 0.0):
                raise MDResultError("MD_ARTIFACT_PROVENANCE_INVALID", "MD initial segment has inconsistent start bounds", 409)
            segment.start_step, segment.start_time_ps = 0, 0.0
        elif (segment.start_step is None or segment.start_time_ps is None
                or not 0 <= segment.start_step <= end_step
                or not 0 <= segment.start_time_ps <= end_time_ps):
            raise MDResultError("MD_ARTIFACT_PROVENANCE_INVALID", "MD continuation segment lacks valid checkpoint start bounds", 409)
        segment.end_step, segment.end_time_ps = end_step, end_time_ps
        segment.state = "completed"

    # Native manifests may legitimately declare several roles for one file
    # (for example final coordinates also serve as representative structure).
    # JobArtifact owns bytes by logical path, not one row per manifest alias.
    # Keep every declaration in the unchanged native manifest and retain the
    # complete role set in provenance while registering the file only once.
    by_file: dict[tuple[int, str], list[Any]] = {}
    for item in inventory:
        key = (item.replica_index, item.path.relative_to(root).as_posix())
        by_file.setdefault(key, []).append(item)
    for aliases in by_file.values():
        item = next((alias for alias in aliases if alias.semantic_role), aliases[0])
        if any((alias.sha256, alias.bytes, alias.path) != (item.sha256, item.bytes, item.path)
               for alias in aliases):
            raise MDResultError("MD_ARTIFACT_PROVENANCE_INVALID", "MD file aliases have conflicting byte identity", 409)
        replica = replicas_by_index.get(item.replica_index)
        segment = latest_segment.get(replica.id) if replica is not None else None
        if replica is None or not replica.child_job_id or segment is None:
            raise MDResultError(
                "MD_ARTIFACT_PROVENANCE_INVALID",
                f"MD artifact replica {item.replica_index} lacks durable attempt/segment lineage",
                409,
            )
        logical_path = item.path.relative_to(root).as_posix()
        if item.bytes <= 0:
            raise MDResultError("MD_ARTIFACT_PROVENANCE_INVALID", "MD artifacts must be non-empty", 409)
        sources: list[dict[str, str]] = []
        if item.semantic_role == "trajectory_frame_map":
            source_digest = item.source_trajectory_sha256
            source = trajectories.get((item.replica_index, source_digest)) if source_digest else None
            if source is None:
                raise MDResultError(
                    "MD_ARTIFACT_PROVENANCE_INVALID",
                    "MD trajectory frame map lacks its exact trajectory source",
                    409,
                )
            sources.append({"artifact_id": id_by_artifact[source.artifact_id], "sha256": source.sha256})
        semantic_role = item.semantic_role or f"md_artifact:{item.name}"
        provenance = {
            "schema": "bms.md.artifact-provenance.v1",
            "md_job_id": job.id,
            "replica_run_id": replica.id,
            "segment_id": segment.id,
            "semantic_role": semantic_role,
            "sources": sources,
        }
        if len(aliases) > 1:
            provenance["semantic_roles"] = sorted({
                alias.semantic_role or f"md_artifact:{alias.name}" for alias in aliases
            })
        key = (replica.child_job_id, replica.attempt, logical_path)
        prior = existing.get(key)
        expected = (
            id_by_artifact[item.artifact_id], item.sha256, item.bytes,
            str(item.path), provenance,
        )
        if prior is not None:
            from services.storage_paths import same_storage_path
            actual = (prior.id, prior.sha256, prior.bytes, prior.provenance)
            expected_meta = (expected[0], expected[1], expected[2], expected[4])
            if actual != expected_meta or not same_storage_path(prior.storage_path, expected[3]):
                raise MDResultError(
                    "MD_COMPLETION_CONFLICT",
                    f"Durable MD artifact replay conflicts at {logical_path}",
                    409,
                )
            continue
        media_type = mimetypes.guess_type(Path(logical_path).name)[0] or "application/octet-stream"
        session.add(JobArtifact(
            id=expected[0], owner_job_id=replica.child_job_id, attempt=replica.attempt,
            logical_path=logical_path, storage_path=str(item.path), sha256=item.sha256,
            bytes=item.bytes, media_type=media_type, provenance=provenance,
        ))
    await session.flush()


async def validate_and_finalize_md_job(job: Job, session: Any, *,
        expected_attempt: tuple[str | None, str | None] | None = None) -> dict[str, Any]:
    """Apply the MD-specific terminal barrier to the caller's current DB transaction."""

    from services.remote_execution.executor import _joined_thread
    if expected_attempt is None:
        expected_attempt = (job.nextflow_run_id, job.remote_attempt_id)
    with session.no_autoflush:
        await session.refresh(job, attribute_names=['status', 'queue_status', 'awaiting_input', 'paused'])
    run = await session.get(MdRun, job.id, populate_existing=True)
    if (job.status == "cancelled" or job.awaiting_input or job.paused
            or (run is not None and run.phase in {"cancelled", "cancelling", "paused", "checkpointing"})):
        raise MDResultError("MD_COMPLETION_CONFLICT", "MD cancellation or review owns the parent", 409)
    status, queue_status = job.status, job.queue_status
    snapshot, inventory, endpoints = await _joined_thread(_prepare_completion, result_record(job))
    # Take writer ownership only after pure readback. The exact-state CAS protects
    # against cancellation/review arriving while the filesystem leaf is running.
    claimed = await session.execute(update(Job).where(
        Job.id == job.id, Job.nextflow_run_id == expected_attempt[0],
        Job.remote_attempt_id == expected_attempt[1], Job.status == status, Job.queue_status == queue_status,
        Job.status != "cancelled", Job.awaiting_input.is_(False), Job.paused.is_(False),
    ).values(status=status).execution_options(synchronize_session=False))
    if claimed.rowcount != 1:
        raise MDResultError("MD_COMPLETION_CONFLICT", "MD terminal ownership changed during validation", 409)
    with session.no_autoflush:
        await session.refresh(job, attribute_names=['status', 'queue_status', 'awaiting_input', 'paused'])
    run = await session.get(MdRun, job.id, populate_existing=True)
    if run is None or run.phase in {"cancelled", "cancelling", "paused", "checkpointing"}:
        raise MDResultError("MD_COMPLETION_CONFLICT", "Authoritative MD run does not own completion", 409)
    # Require the exact current native children after ALL replica/analysis
    # contracts passed. Shared finalize_component_projection owns host promotion
    # after the caller marks this parent completed in the same transaction.
    for key, stage in (('replica_child_ids', 'md_replica'), ('analysis_child_ids', 'md_analysis')):
        for child_id in snapshot[key]:
            child = await session.get(Job, child_id, populate_existing=True)
            if child is None or child.parent_job_id != job.id or child.child_stage != stage:
                raise MDResultError('MD_COMPLETION_CONFLICT', 'Native completion child projection is missing', 409)
            control = (child.provenance or {}).get('component_projection')
            if control is not None:
                if (control.get('root_job_id') != job.id
                        or control.get('state') != 'completed'
                        or not (control.get('result') or {}).get('references')):
                    raise MDResultError('MD_COMPLETION_CONFLICT', 'Native completion lacks validated component evidence', 409)
            elif (stage == 'md_analysis' and child.status != 'completed'
                    and not optional_analysis(job.params['md_job_spec'])):
                raise MDResultError('MD_COMPLETION_CONFLICT', 'Required MD analysis child has not succeeded', 409)
    await _ingest_durable_artifacts(job, session, _inventory=inventory, _frame_endpoints=endpoints)
    if optional_analysis((job.params or {}).get("md_job_spec")):
        latest_analysis = {}
        children = (await session.scalars(select(Job).where(
            Job.parent_job_id == job.id, Job.child_stage == 'md_analysis',
        ).order_by(Job.created_at.desc(), Job.id.desc()))).all()
        for child in children:
            index = (child.params or {}).get('md_replica_index')
            if type(index) is int:
                latest_analysis.setdefault(index, child)
        failures = [child for child in latest_analysis.values() if child.status in {'failed', 'cancelled'}]
        if failures:
            snapshot['analysis_state'] = 'partial' if any(child.status == 'completed' for child in latest_analysis.values()) else 'failed'
            snapshot['analysis_error'] = {'code': 'MD_ANALYSIS_EXECUTION_FAILED',
                'message': '; '.join(child.error_message or f'{child.id}: {child.status}' for child in failures)}
    # Close the exact accepted replicas and their latest segments now, not on a
    # later background reconciliation. Historical failed attempts stay untouched.
    replicas = list((await session.scalars(select(MdReplicaRun).where(
        MdReplicaRun.md_job_id == job.id,
        MdReplicaRun.child_job_id.in_(snapshot['replica_child_ids']),
    ))).all())
    if {replica.child_job_id for replica in replicas} != set(snapshot['replica_child_ids']):
        raise MDResultError('MD_COMPLETION_CONFLICT', 'Native completion replica lineage is incomplete', 409)
    completed_at = getattr(job, 'completed_at', None) or datetime.utcnow()
    for replica in replicas:
        if replica.state in {'failed', 'cancelled', 'orphaned'}:
            raise MDResultError('MD_COMPLETION_CONFLICT', 'Native completion would rewrite a failed replica', 409)
        replica.state = 'completed'
        replica.active = False
        replica.completed_at = replica.completed_at or completed_at
        segment = await session.scalar(select(MdAttemptSegment).where(
            MdAttemptSegment.replica_run_id == replica.id,
        ).order_by(MdAttemptSegment.segment_index.desc()).limit(1))
        if segment is None:
            raise MDResultError('MD_COMPLETION_CONFLICT', 'Native completion segment is missing', 409)
        segment.state = 'completed'
        segment.completed_at = segment.completed_at or completed_at
    run = await session.get(MdRun, job.id)
    if run is None:
        raise MDResultError("MD_COMPLETION_CONFLICT", "Authoritative MD run state is missing", 409)
    if run.phase != "completed" or run.verification_status != "verified":
        run.state_version += 1
    apply_completion_barrier(job, _snapshot=snapshot)
    run.phase = "completed"
    run.verification_status = "verified"
    run.controls_blocked = False
    return snapshot
