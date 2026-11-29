"""Remote failed/cancelled attempt diagnostic archive pull and verification helpers."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import time
import uuid
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database import ExecutionTarget, Job
from schemas import JobStatus
from services.execution_ownership import release_scheduler_gpu_assignment

from . import executor as _exec
from .claims import job_has_claim, target_claim_authority, job_claim_authority
from .contracts import RemoteAttemptStatus, RemoteResultManifest
from .executor import (
    RemoteCollectionPending,
    RemoteExecutionError,
    RemoteRunnerIntegrityError,
    RemoteStagingIncomplete,
)
from .targets import ExecutionTargetError
from .transport import RemoteConnection, RemoteTransportError


async def request_remote_diagnostic_pull(session, job, background_tasks):
    """Explicit failed-attempt archive pull; never reclassifies scientific history."""
    identity = _exec._pull_identity(job)
    receipt = dict((job.provenance or {}).get("remote_execution_receipt") or {})
    digest = receipt.get("result_manifest_sha256")
    if (job.status not in {"failed", "cancelled"} or not job.execution_target_id
            or not job.remote_attempt_id or job.nextflow_run_id != f"remote:{job.remote_attempt_id}"
            or any(not value or value == "None" for key, value in identity.items())
            or not isinstance(digest, str) or len(digest) != 64
            or any(c not in "0123456789abcdef" for c in digest)):
        raise RemoteExecutionError("No integrity-bound terminal remote diagnostics are available")
    prior = dict((job.provenance or {}).get("remote_diagnostics") or {})
    if prior.get("state") == "returned" and prior.get("identity") == identity and prior.get("result_manifest_sha256") == digest:
        return
    guard = _exec._controller_attempt_guard(str(job.id))
    if not guard.__enter__():
        guard.__exit__(None, None, None)
        if prior.get("state") == "returning" and prior.get("identity") == identity:
            return
        raise RemoteExecutionError("Remote attempt controller is busy")
    scheduled = False
    try:
        await session.refresh(job)
        if (
            _exec._pull_identity(job) != identity
            or job.status not in {"failed", "cancelled"}
            or dict((job.provenance or {}).get("remote_execution_receipt") or {}).get("result_manifest_sha256") != digest
        ):
            raise RemoteExecutionError("Remote diagnostic attempt changed; refresh the Job")
        prior = dict((job.provenance or {}).get("remote_diagnostics") or {})
        if prior.get("state") == "returned" and prior.get("identity") == identity and prior.get("result_manifest_sha256") == digest:
            return
        record = dict(state="returning", identity=identity, result_manifest_sha256=digest,
                      error=None, output_dir=None)
        provenance = dict(job.provenance or {}, remote_diagnostics=record)
        if not await _exec._publish_remote_transition(session, job, {"provenance": provenance}, require_lease=False):
            raise RemoteExecutionError("Remote diagnostic attempt changed; refresh the Job")
        background_tasks.add_task(_exec._run_requested_diagnostics, str(job.id), identity, digest, guard, receipt)
        scheduled = True
    finally:
        if not scheduled:
            guard.__exit__(None, None, None)

def _diagnostic_authority(job, identity, digest, receipt_snapshot=None):
    if job is None or job.status not in {"failed", "cancelled"} or _exec._pull_identity(job) != identity:
        return False
    record = (job.provenance or {}).get("remote_diagnostics") or {}
    receipt = (job.provenance or {}).get("remote_execution_receipt") or {}
    return (record.get("state") == "returning" and record.get("identity") == identity
            and record.get("result_manifest_sha256") == digest
            and receipt.get("result_manifest_sha256") == digest
            and job.nextflow_run_id == f"remote:{identity['attempt_id']}"
            and (receipt_snapshot is None or receipt == receipt_snapshot))

def _diagnostic_destination(job_id, identity, digest):
    root = _exec.get_data_root() / "remote-execution" / "diagnostics"
    destination = _exec._safe_result_path(root, "/".join((job_id, identity["attempt_id"], digest)))
    if any(p.is_symlink() for p in (destination, *destination.parents)):
        raise RemoteExecutionError("Diagnostic destination traverses a symlink")
    return destination

async def _diagnostic_write_fence(session, job, identity):
    with session.no_autoflush:
        fence = await session.execute(update(Job).where(
            Job.id == str(job.id), Job.status == job.status,
            Job.queue_status == job.queue_status, Job.remote_state == job.remote_state,
            Job.nextflow_run_id == f"remote:{identity['attempt_id']}",
            Job.remote_attempt_id == identity['attempt_id'],
            Job.execution_target_id == identity['execution_target_id'],
            Job.execution_source_revision == identity['source_revision'],
            Job.execution_source_tree == identity['source_tree'],
            Job.execution_bundle_sha256 == identity['execution_envelope_sha256'],
            Job.provenance == job.provenance,
        ).values(provenance=job.provenance))
    if fence.rowcount != 1:
        await session.rollback()
        return False
    return True

async def _project_remote_diagnostics(session, job, status, manifest, destination):
    relative, native_output, _ = _exec._native_result_view(job, status, destination, manifest)
    # The caller has verified the immutable returned tree and acquired the
    # current-attempt write fence. Partial native publication is observational:
    # no success finalizer, scientific retry, or terminal lifecycle transition.
    from services.binder_result_observation import observe_retained_binder_results

    from services.binder_publication_roots import receiving_native_root
    with receiving_native_root(job, native_output):
        await observe_retained_binder_results(session, job, native_output, commit=False)
    if (relative / '.bms-components.json').as_posix() not in {
            artifact.relative_path for artifact in manifest.artifacts}:
        return  # A pre-runtime failure can seal logs without executed children.
    expected = _exec._component_projection_context(job, status, relative, manifest)
    if expected is not None:
        from services.result_ingester import ingest_component_projection
        await ingest_component_projection(job, str(destination), session, expected_context=expected)

async def _recover_diagnostic_return(session, job):
    """Recover an abandoned archive claim locally, never pull failed science.

    Called only with the controller guard. An immutable manifest-bound directory
    is the publication journal: a rename before DB commit can be verified and
    adopted without worker connectivity. Missing/corrupt archives remain explicit
    retry, preserving every byte and the original scientific terminal history.
    """
    job_id = str(job.id)
    record = dict((job.provenance or {}).get("remote_diagnostics") or {})
    if job.status not in {"failed", "cancelled"} or record.get("state") != "returning":
        return False
    identity = _exec._pull_identity(job)
    receipt = dict((job.provenance or {}).get("remote_execution_receipt") or {})
    digest = receipt.get("result_manifest_sha256")
    recovered = dict(record, state="failed", output_dir=None,
                     error="Diagnostic pull interrupted; choose Retry diagnostics")
    try:
        if not _exec._diagnostic_authority(job, identity, digest):
            raise RemoteExecutionError("Diagnostic return identity changed; refresh the Job")
        status = _exec._retained_terminal_status(job, receipt)
        if status.state not in _exec.TERMINAL_REMOTE_STATES or not digest:
            raise RemoteExecutionError("Diagnostic terminal manifest authority is missing")
        destination = _exec._diagnostic_destination(str(job.id), identity, digest)
        if destination.exists():
            manifest = await asyncio.to_thread(_exec._verify_result_package, destination, job, status)
            if not await _exec._diagnostic_write_fence(session, job, identity):
                return False
            await _exec._project_remote_diagnostics(session, job, status, manifest, destination)
            recovered.update(state="returned", output_dir=str(destination), error=None)
    except Exception as exc:
        await session.rollback()
        job = await session.get(Job, job_id, populate_existing=True)
        if not _exec._diagnostic_authority(job, identity, digest, receipt):
            return False
        recovered["error"] = f"Diagnostic recovery blocked: {exc}"[:1500]
    # CAS includes the receipt/policy/lifecycle snapshot observed before hashing;
    # a newer attempt, cancellation or diagnostic request cannot be overwritten.
    return await _exec._publish_remote_transition(session, job, {
        "provenance": dict(job.provenance or {}, remote_diagnostics=recovered),
    }, require_lease=False)

async def _run_requested_diagnostics(job_id, identity, digest, guard, receipt_snapshot=None):
    incoming = None
    try:
        async with _exec.async_session() as session:
            try:
                job = await session.get(Job, job_id)
                if not _exec._diagnostic_authority(job, identity, digest, receipt_snapshot):
                    return
                destination = _exec._diagnostic_destination(job_id, identity, digest)
                receipt = (job.provenance or {}).get('remote_execution_receipt') or {}
                if destination.exists():
                    status = _exec._retained_terminal_status(job, receipt)
                    manifest = await asyncio.to_thread(_exec._verify_result_package, destination, job, status)
                else:
                    await _exec._prove_pull_endpoint(session, job, diagnostics=True)
                    status = await _exec.remote_status(session, job)
                    if (status.state not in _exec.TERMINAL_REMOTE_STATES
                            or status.result_manifest_sha256 != digest
                            or status.state != receipt.get('state') or status.exit_code != receipt.get('exit_code')):
                        raise RemoteExecutionError('Remote diagnostic terminal identity changed')
                    manifest, incoming = await _exec.collect_remote_results(session, job, status)
                await session.rollback()
                job = await session.get(Job, job_id, populate_existing=True)
                if not _exec._diagnostic_authority(job, identity, digest, receipt_snapshot):
                    return
                # Acquire a write fence before filesystem publication; never touch
                # scientific outputs, lifecycle timestamps or any successor lease.
                if not await _exec._diagnostic_write_fence(session, job, identity):
                    return
                destination = _exec._diagnostic_destination(job_id, identity, digest)
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.exists():
                    await asyncio.to_thread(_exec._verify_result_package, destination, job, status)
                else:
                    if incoming is None:
                        raise RemoteExecutionError('Verified diagnostic archive disappeared before publication')
                    os.replace(incoming, destination)
                await _exec._project_remote_diagnostics(session, job, status, manifest, destination)
                provenance = dict(job.provenance or {})
                provenance['remote_execution_receipt'] = dict(receipt,
                    terminal_status=status.model_dump(mode='json'), generation=status.generation,
                    boot_id=status.boot_id, plan_sha256=status.plan_sha256,
                    native_output_directory=status.native_output_directory)
                provenance["remote_diagnostics"] = dict(state="returned", identity=identity,
                    result_manifest_sha256=digest, output_dir=str(destination), error=None)
                job.provenance = provenance
                await session.commit()
            except Exception as exc:
                await session.rollback()
                job = await session.get(Job, job_id, populate_existing=True)
                if _exec._diagnostic_authority(job, identity, digest, receipt_snapshot):
                    provenance = dict(job.provenance or {})
                    provenance["remote_diagnostics"] = dict(state="failed", identity=identity,
                        result_manifest_sha256=digest, output_dir=None, error=str(exc)[:1500])
                    await _exec._publish_remote_transition(session, job, {"provenance": provenance}, require_lease=False)
    finally:
        # Failed/cancelled publication retains verified staging for explicit retry.
        # In particular, never reclaim bytes on a missing supervisor receipt.
        guard.__exit__(None, None, None)
