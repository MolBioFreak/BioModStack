"""Lease-owned reconciliation between generic child jobs and durable MD state."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import socket
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from database import Job, MdAttemptSegment, MdEvent, MdReconcilerLease, MdReplicaRun, MdRun
from services.md.state import (
    RETRYABLE_INFRASTRUCTURE_FAILURES,
    TERMINAL_PHASES,
    MdStateError,
    append_event_cas,
    bind_retry_child_projection,
    finalize_pause,
)

logger = logging.getLogger(__name__)

_TERMINAL_REPLICA_STATES = {"completed", "failed", "cancelled", "orphaned"}


def _completed_segment_bounds(parent: Job | None, replica: MdReplicaRun) -> tuple[int, float] | None:
    """Read terminal production bounds only from the validated replica publication."""

    if parent is None or not parent.output_dir:
        return None
    try:
        from paths import resolve_runtime_data_path
        root = resolve_runtime_data_path(parent.output_dir).resolve(strict=True)
        manifest = root / "replicas" / f"replica_{replica.replica_index}" / "manifest.json"
        if manifest.is_symlink() or not manifest.is_file():
            return None
        manifest.resolve(strict=True).relative_to(root)
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None
    if (
        payload.get("schema") != "bms.md.run.v1"
        or payload.get("job_id") != parent.id
        or payload.get("replica_index") != replica.replica_index
    ):
        return None
    config = payload.get("config")
    stages = payload.get("stages")
    if not isinstance(config, dict) or not isinstance(stages, dict):
        return None
    if config.get("schema") == "bms.md.job.v3" or isinstance(config.get("stages"), list):
        final_stage = str(payload.get("final_stage") or "production")
        endpoints = payload.get("native_endpoints")
        endpoint = endpoints.get(final_stage) if isinstance(endpoints, dict) else None
        if isinstance(endpoint, dict):
            step = endpoint.get("step")
            time_ps = endpoint.get("time_ps")
            if (
                isinstance(step, int) and not isinstance(step, bool) and step >= 0
                and isinstance(time_ps, (int, float)) and not isinstance(time_ps, bool)
            ):
                return step, float(time_ps)
        return None
    config_stages = config.get("stages")
    production = config_stages.get("production") if isinstance(config_stages, dict) else None
    observed = stages.get("production")
    if not isinstance(production, dict) or not isinstance(observed, dict):
        return None
    if production.get("enabled") is not True or observed.get("status") != "completed":
        return None
    steps = production.get("steps")
    timestep_fs = production.get("timestep_fs")
    if not isinstance(steps, int) or isinstance(steps, bool) or steps < 1:
        return None
    if not isinstance(timestep_fs, (int, float)) or isinstance(timestep_fs, bool) or timestep_fs <= 0:
        return None
    return steps, float(steps * timestep_fs / 1000.0)


def _project_child(job: Job) -> str:
    control = (job.provenance or {}).get('component_projection')
    if isinstance(control, dict):
        # Authenticated native collector evidence is a replica-level fact, not
        # whole-parent completion; the aggregate/analysis barrier remains below.
        state = control.get('state')
        if state in {'completed', 'failed', 'cancelled'}:
            return state
        if state == 'execution_finished':
            return 'running'
        if state == 'uncertain':
            return 'orphaned'
    status = str(job.status)
    if status in {"completed", "failed", "cancelled"}:
        return status
    if str(job.queue_status) == "failed":
        return "failed"
    if bool(job.paused) or job.queue_status == "paused":
        return "paused"
    if status == "running" or job.queue_status == "running":
        return "running"
    return "queued"


def _failure_from_child(job: Job | None, projected: str) -> dict | None:
    if job is None or projected not in {"failed", "orphaned"}:
        return None
    message = str(job.error_message or "worker ended without a failure receipt")[:2000]
    receipt = (job.provenance or {}).get("failure_receipt")
    if isinstance(receipt, dict):
        code = str(receipt.get("code") or "")
        source = str(receipt.get("source") or "")
        if code in RETRYABLE_INFRASTRUCTURE_FAILURES and source == "scheduler_launch":
            return {"code": code, "message": str(receipt.get("message") or message)[:2000], "source": source}
    if projected == "failed" and str(job.status) not in {"failed", "cancelled"} and str(job.queue_status) == "failed":
        return {"code": "spawn_rejected", "message": message, "source": "scheduler_launch"}
    return {"code": "execution_failed", "message": message, "source": "worker_terminal"}


def _phase(run: MdRun, states: list[str]) -> str:
    if run.phase in TERMINAL_PHASES | {"checkpointing", "paused", "cancelling"} or not states:
        return run.phase
    if any(state == "running" for state in states):
        return "replicas_running"
    if any(state in {"queued", "launching"} for state in states):
        return "replicas_queued"
    if all(state == "completed" for state in states):
        return "finalizing"
    if all(state in {"completed", "failed", "cancelled", "orphaned"} for state in states):
        return "partial" if any(state == "completed" for state in states) else "failed"
    return "reconciling"


_ACTIVE_PARENT_PHASES = frozenset({
    "replicas_queued", "replicas_running",
    "reconciling", "finalizing",
})


async def acquire_reconciler_lease(
    session: AsyncSession, *, owner_id: str, lease_seconds: int = 60,
) -> bool:
    now = datetime.utcnow(); expires = now + timedelta(seconds=lease_seconds)
    statement = sqlite_insert(MdReconcilerLease).values(
        name="md-lifecycle", owner_id=owner_id, expires_at=expires, updated_at=now,
    ).on_conflict_do_update(
        index_elements=[MdReconcilerLease.name],
        set_={"owner_id": owner_id, "expires_at": expires, "updated_at": now},
        where=or_(
            MdReconcilerLease.owner_id == owner_id,
            MdReconcilerLease.expires_at <= now,
        ),
    )
    result = await session.execute(statement)
    return result.rowcount == 1


async def reconcile_md_state(
    session: AsyncSession, *, owner_id: str, apply: bool = False,
) -> dict:
    stale_segment_runs = (
        select(MdReplicaRun.md_job_id)
        .join(MdAttemptSegment, MdAttemptSegment.replica_run_id == MdReplicaRun.id)
        .where(~MdAttemptSegment.state.in_(_TERMINAL_REPLICA_STATES | {"paused"}))
    )
    candidates = or_(
        ~MdRun.phase.in_(TERMINAL_PHASES),
        MdRun.job_id.in_(stale_segment_runs),
    )
    # Probe the full existing recovery selection, including unfinished segments
    # of terminal runs. Do not renew a global write lease for an empty sweep.
    has_work = await session.scalar(select(MdRun.job_id).where(candidates).limit(1)) is not None
    if apply and has_work:
        probe = await reconcile_md_state(session, owner_id=owner_id, apply=False)
        # Pending command/retry ownership is work even before it has a visible
        # projection delta. Stable paused observations are not lease renewals.
        pending_retry_runs = select(MdEvent.md_job_id).where(
            MdEvent.event_type == 'retry_requested',
            MdEvent.payload['source_child_job_id'].as_string().is_not(None),
            MdEvent.payload['shared_retry_receipt'].as_string().is_(None),
        )
        pending = await session.scalar(select(MdRun.job_id).where(candidates, or_(
            MdRun.phase == 'checkpointing', MdRun.job_id.in_(pending_retry_runs),
        )).limit(1))
        if not probe['change_count'] and pending is None:
            probe['dry_run'] = False
            probe['plan_sha256'] = hashlib.sha256(json.dumps(
                {key: value for key, value in probe.items() if key != 'plan_sha256'},
                sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest()
            probe['applied'] = True
            return probe
        if not await acquire_reconciler_lease(session, owner_id=owner_id):
            raise RuntimeError("MD_RECONCILER_LEASE_UNAVAILABLE")
    # Re-read under the existing lease; the probe is not mutation authority.
    runs = list((await session.scalars(select(MdRun).where(candidates).execution_options(populate_existing=True))).all()) if has_work else []
    changes: list[dict] = []
    planned: list[tuple[MdRun, Job | None, list[tuple[MdReplicaRun, MdAttemptSegment | None, str]], str]] = []
    for run in runs:
        parent = await session.get(Job, run.job_id, populate_existing=True)
        retry_events = list((await session.scalars(select(MdEvent).where(
            MdEvent.md_job_id == run.job_id, MdEvent.event_type == 'retry_requested',
        ))).all())
        pending_retry = False
        for event in retry_events:
            if ((event.payload or {}).get('source_child_job_id')
                    and not (event.payload or {}).get('shared_retry_receipt')):
                bound = parent is not None and await bind_retry_child_projection(
                    session, parent=parent, event=event, apply=apply)
                if bound:
                    changes.append(dict(kind='retry_child_projection', job_id=run.job_id,
                        operation_id=event.idempotency_key))
                pending_retry = pending_retry or not bound or not apply
        if pending_retry:
            # The shared scheduler may legitimately still be reacquiring the
            # original target. Native reconciliation cannot claim it is running.
            continue
        replicas = list((await session.scalars(select(MdReplicaRun).where(
            MdReplicaRun.md_job_id == run.job_id
        ).order_by(MdReplicaRun.replica_index, MdReplicaRun.attempt)
            .execution_options(populate_existing=True))).all())
        latest_by_index = {replica.replica_index: replica.id for replica in replicas}
        projections: list[tuple[MdReplicaRun, MdAttemptSegment | None, str]] = []
        effective: list[str] = []
        for replica in replicas:
            child = await session.get(Job, replica.child_job_id, populate_existing=True) if replica.child_job_id else None
            projected = _project_child(child) if child is not None else replica.state
            segment = await session.scalar(
                select(MdAttemptSegment)
                .where(MdAttemptSegment.replica_run_id == replica.id)
                .order_by(MdAttemptSegment.segment_index.desc())
                .execution_options(populate_existing=True)
            )
            if latest_by_index[replica.replica_index] == replica.id:
                effective.append(projected)
            segment_stale = (
                projected in _TERMINAL_REPLICA_STATES
                and segment is not None
                and segment.state not in _TERMINAL_REPLICA_STATES
            )
            projected_failure = (
                _failure_from_child(child, projected) if replica.failure is None else None
            )
            if projected != replica.state or segment_stale or projected_failure is not None:
                projections.append((replica, segment, projected))
            if projected != replica.state:
                changes.append({"kind": "replica_state", "job_id": run.job_id,
                                "replica_run_id": replica.id, "from": replica.state, "to": projected})
            if projected_failure is not None:
                changes.append({"kind": "replica_failure", "job_id": run.job_id,
                                "replica_run_id": replica.id, "failure": projected_failure})
            if segment_stale and segment is not None:
                changes.append({"kind": "segment_state", "job_id": run.job_id,
                                "segment_id": segment.id, "from": segment.state, "to": projected})
        parent_status = str(parent.status) if parent is not None else ""
        all_replicas_terminal = all(state in _TERMINAL_REPLICA_STATES for state in effective)
        if (
            parent_status == "completed"
            and bool(effective)
            and all(state == "completed" for state in effective)
        ):
            next_phase = "completed"
        elif (
            parent_status in {"failed", "cancelled"}
            and (not effective or all_replicas_terminal)
        ):
            next_phase = parent_status
        else:
            next_phase = _phase(run, effective)
        if next_phase != run.phase:
            changes.append({"kind": "parent_phase", "job_id": run.job_id,
                            "from": run.phase, "to": next_phase})
        if (
            parent is not None
            and not parent.execution_target_id
            and not (parent.provenance or {}).get("component_context_path")
            and next_phase in _ACTIVE_PARENT_PHASES
            and parent.status != "cancelled" and not parent.awaiting_input
            and (parent.status != "running" or parent.queue_status != "running"
                 or parent.error_message is not None or parent.completed_at is not None)
        ):
            changes.append({"kind": "parent_job_projection", "job_id": run.job_id,
                            "from": [parent.status, parent.queue_status],
                            "to": ["running", "running"]})
        planned.append((run, parent, projections, next_phase))
    receipt = {"schema": "bms.md.reconciliation.v1", "dry_run": not apply,
               "owner_id": owner_id, "change_count": len(changes), "changes": changes}
    receipt["plan_sha256"] = hashlib.sha256(json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if not apply:
        return receipt
    for run, parent, projections, next_phase in planned:
        try:
            async with session.begin_nested():
                if (parent is not None and next_phase in _ACTIVE_PARENT_PHASES
                        and parent.status != "cancelled" and not parent.awaiting_input
                        and not parent.execution_target_id
                        and not (parent.provenance or {}).get("component_context_path")):
                    parent.status = "running"
                    parent.queue_status = "running"
                    parent.error_message = None
                    parent.completed_at = None
                for replica, segment, state in projections:
                    replica.state = state
                    if state in _TERMINAL_REPLICA_STATES:
                        if replica.failure is None:
                            child = await session.get(Job, replica.child_job_id, populate_existing=True) if replica.child_job_id else None
                            replica.failure = _failure_from_child(child, state)
                        replica.active = False
                        replica.completed_at = datetime.utcnow()
                        if segment is not None and segment.state not in _TERMINAL_REPLICA_STATES:
                            segment.state = state
                            segment.completed_at = datetime.utcnow()
                            if state == "completed":
                                from types import SimpleNamespace
                                from services.remote_execution.executor import _joined_thread
                                parent_record = (SimpleNamespace(id=parent.id, output_dir=parent.output_dir)
                                    if parent is not None else None)
                                bounds = await _joined_thread(_completed_segment_bounds, parent_record,
                                    SimpleNamespace(replica_index=replica.replica_index))
                                if bounds is not None:
                                    segment.end_step, segment.end_time_ps = bounds
                if run.phase == "checkpointing":
                    try:
                        await finalize_pause(
                            session,
                            job_id=run.job_id,
                            expected_version=run.state_version,
                            idempotency_key=f"reconcile-pause:{run.job_id}:{run.state_version}",
                        )
                        continue
                    except MdStateError as exc:
                        if exc.code not in {"MD_PAUSE_INCOMPLETE"}:
                            raise
                if next_phase != run.phase:
                    await append_event_cas(
                        session, job_id=run.job_id,
                        idempotency_key=f"reconcile:{run.job_id}:{run.state_version}:{next_phase}",
                        event_type="reconciled", expected_version=run.state_version,
                        next_phase=next_phase, payload={"replica_updates": len(projections)},
                    )
        except MdStateError as exc:
            if exc.code == "MD_STATE_VERSION_CONFLICT":
                logger.warning("Skipping MD reconciliation for %s due to concurrent state update: %s", run.job_id, exc)
                continue
            raise
    await session.flush()
    receipt["applied"] = True
    return receipt


class MdReconcilerWorker:
    """Periodically reconciles persisted MD lineage after worker or API restarts."""

    def __init__(self, db_session_factory, *, poll_interval: float = 5.0, owner_id: str | None = None):
        self.db_session_factory = db_session_factory
        self.poll_interval = poll_interval
        self.owner_id = owner_id or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4()}"
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def run_once(self) -> dict:
        async with self.db_session_factory() as session:
            try:
                receipt = await reconcile_md_state(session, owner_id=self.owner_id, apply=True)
                await session.commit()
                return receipt
            except Exception:
                await session.rollback()
                raise

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.run_once()
            except RuntimeError as exc:
                if str(exc) != "MD_RECONCILER_LEASE_UNAVAILABLE":
                    logger.exception("MD reconciliation failed")
            except Exception:
                logger.exception("MD reconciliation failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.poll_interval)
            except TimeoutError:
                pass

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(self._run(), name="md-reconciler")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            await self._task
            self._task = None
