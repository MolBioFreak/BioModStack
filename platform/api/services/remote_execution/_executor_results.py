"""Remote result staging, manifest verification, pull, generation publication, and finalization."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import and_, or_, select, update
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

logger = logging.getLogger(__name__)
RETAIN_INGESTED_ATTEMPTS_ENV = "BMS_REMOTE_RETAIN_INGESTED_ATTEMPTS"


def _safe_result_path(root: Path, relative_path: str, *, allow_root: bool = False) -> Path:
    relative = PurePosixPath(relative_path)
    if (relative.is_absolute() or ".." in relative.parts
            or (not relative.parts and not (allow_root and relative_path == '.'))):
        raise RemoteExecutionError("Returned artifact path escapes the result package")
    path = root.joinpath(*relative.parts)
    resolved_root = root.resolve()
    resolved_path = path.resolve()
    if resolved_path != resolved_root and resolved_root not in resolved_path.parents:
        raise RemoteExecutionError("Returned artifact path escapes the result package")
    return path

def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def _verify_result_package(
    incoming: Path,
    job: Job,
    status: RemoteAttemptStatus,
) -> RemoteResultManifest:
    manifest_path = incoming / "result-manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise RemoteExecutionError("Remote result manifest is missing")
    manifest_sha256 = _exec._sha256_file(manifest_path)
    if manifest_sha256 != status.result_manifest_sha256:
        raise RemoteExecutionError("Remote result manifest hash does not match terminal status")
    try:
        manifest = RemoteResultManifest.model_validate_json(manifest_path.read_bytes())
    except ValueError as exc:
        raise RemoteExecutionError("Remote result manifest is invalid") from exc
    if (
        manifest.job_id != str(job.id)
        or manifest.attempt_id != str(job.remote_attempt_id)
        or manifest.source_revision != str(job.execution_source_revision)
        or manifest.source_tree != str(job.execution_source_tree)
        or manifest.execution_envelope_sha256 != str(job.execution_bundle_sha256)
        or manifest.generation != status.generation
    ):
        raise RemoteExecutionError("Remote result manifest identity does not match the BMS Job")
    for relative in manifest.directories:
        path = _exec._safe_result_path(incoming, relative)
        if path.is_symlink() or not path.is_dir():
            raise RemoteExecutionError(f"Returned directory is missing: {relative}")
    declared: set[str] = set()
    for artifact in manifest.artifacts:
        path = _exec._safe_result_path(incoming, artifact.relative_path)
        if path.is_symlink() or not path.is_file():
            raise RemoteExecutionError(f"Returned artifact is missing: {artifact.relative_path}")
        if path.stat().st_size != artifact.size_bytes or _exec._sha256_file(path) != artifact.sha256:
            raise RemoteExecutionError(f"Returned artifact hash mismatch: {artifact.relative_path}")
        declared.add(artifact.relative_path)
    actual: set[str] = set()
    for path in incoming.rglob("*"):
        if path.is_symlink():
            raise RemoteExecutionError("Remote result package contains a symlink")
        if path.is_file() and path != manifest_path:
            actual.add(path.relative_to(incoming).as_posix())
    if actual != declared:
        raise RemoteExecutionError("Remote result package contains undeclared or missing files")
    return manifest

def _prepare_local_result_staging(
    incoming: Path,
    job: Job,
    manifest: RemoteResultManifest,
    manifest_bytes: bytes,
) -> None:
    import re
    from .result_generation import checked, committed_payloads, move, prepare_transfer, reuse_payload

    checked(incoming)
    prepare_transfer(incoming)
    if incoming.exists():
        saved = checked(incoming / "result-manifest.json")
        if saved.exists() and saved.read_bytes() != manifest_bytes:
            raise RemoteExecutionError("Retained result staging manifest identity changed")
        if not saved.exists() and any(incoming.iterdir()):
            raise RemoteExecutionError("Retained result staging has no manifest identity")
    else:
        incoming.mkdir(parents=True, exist_ok=False)
    # Reject unsafe/undeclared retained files. Reclaim only declared incomplete
    # files under the matching manifest; complete files survive explicit retry.
    declared = {a.relative_path: a for a in manifest.artifacts}
    for path in incoming.rglob("*"):
        checked(path)
        if path.is_file() and path != incoming / "result-manifest.json":
            relative = path.relative_to(incoming).as_posix()
            if relative not in declared:
                # rsync's unrenamed temporary file can survive machine death.
                # Only reclaim its exact declared sibling pattern, never relax
                # the final complete-package inventory/hash check.
                match = re.fullmatch(r"\.(.+)\.[A-Za-z0-9]{6}", path.name, re.DOTALL)
                temporary_for = match is not None and (
                    relative[:-len(path.name)] + match.group(1) in declared
                )
                if temporary_for:
                    path.unlink()
                else:
                    raise RemoteExecutionError("Retained result staging contains undeclared files")
    previous = committed_payloads(job)
    missing = []
    for artifact in manifest.artifacts:
        path = _exec._safe_result_path(incoming, artifact.relative_path)
        if path.exists():
            if path.is_file() and path.stat().st_size == artifact.size_bytes and _exec._sha256_file(path) == artifact.sha256:
                continue
            if not path.is_file():
                raise RemoteExecutionError("Retained artifact is not a regular file")
            path.unlink()
        missing.append(artifact)
    total_bytes = sum(int(artifact.size_bytes) for artifact in manifest.artifacts)
    configured_limit = int(os.environ.get("BMS_REMOTE_MAX_RETURN_BYTES", _exec.DEFAULT_MAX_RESULT_BYTES))
    if total_bytes > configured_limit:
        raise RemoteExecutionError("Remote result package exceeds the local return-byte budget")
    # A deterministic sibling temp cannot pollute the declared payload inventory.
    temporary = checked(incoming.with_name(incoming.name + ".manifest-tmp"))
    with temporary.open("wb") as handle:
        handle.write(manifest_bytes)
        handle.flush()
        os.fsync(handle.fileno())
    move(temporary, incoming / "result-manifest.json")
    for relative in manifest.directories:
        directory = checked(_exec._safe_result_path(incoming, relative))
        directory.mkdir(parents=True, exist_ok=True)
    for artifact in missing:
        reuse_payload(job, artifact, previous, _exec._safe_result_path(incoming, artifact.relative_path))
    missing_bytes = sum(int(artifact.size_bytes) for artifact in missing
                        if not _exec._safe_result_path(incoming, artifact.relative_path).is_file())
    free_budget = max(0, shutil.disk_usage(incoming.parent).free - _exec.RESULT_DISK_RESERVE_BYTES)
    if missing_bytes > free_budget:
        raise RemoteExecutionError("Remote result package exceeds the local return-byte budget")

async def _fetch_result_manifest(
    connection: RemoteConnection,
    remote_results_dir: str,
    incoming: Path,
    job: Job,
    status: RemoteAttemptStatus,
) -> RemoteResultManifest:
    manifest_path = f"{remote_results_dir.rstrip('/')}/result-manifest.json"
    reader = (
        "import pathlib,sys; "
        "p=pathlib.Path(sys.argv[1]); n=int(sys.argv[2]); "
        "f=p.open('rb'); b=f.read(n+1); f.close(); "
        "(_ for _ in ()).throw(RuntimeError('manifest too large')) if len(b)>n else None; "
        "sys.stdout.buffer.write(b)"
    )
    response = await _exec.run_remote(
        connection,
        ["python3", "-c", reader, manifest_path, str(_exec.MAX_RESULT_MANIFEST_BYTES)],
        timeout=30,
    )
    manifest_bytes = response.stdout.encode("utf-8")
    if not manifest_bytes or len(manifest_bytes) > _exec.MAX_RESULT_MANIFEST_BYTES:
        raise RemoteExecutionError("Remote result manifest exceeds the bounded size")
    if hashlib.sha256(manifest_bytes).hexdigest() != status.result_manifest_sha256:
        raise RemoteExecutionError("Remote result manifest hash does not match terminal status")
    try:
        manifest = RemoteResultManifest.model_validate_json(manifest_bytes)
    except ValueError as exc:
        raise RemoteExecutionError("Remote result manifest is invalid") from exc
    if (
        manifest.job_id != str(job.id)
        or manifest.attempt_id != str(job.remote_attempt_id)
        or manifest.source_revision != str(job.execution_source_revision)
        or manifest.source_tree != str(job.execution_source_tree)
        or manifest.execution_envelope_sha256 != str(job.execution_bundle_sha256)
        or manifest.generation != status.generation
    ):
        raise RemoteExecutionError("Remote result manifest identity does not match the BMS Job")
    if len(manifest.artifacts) > _exec.MAX_RESULT_ARTIFACTS:
        raise RemoteExecutionError("Remote result manifest exceeds the artifact-count limit")
    await asyncio.to_thread(_exec._prepare_local_result_staging, incoming, job, manifest, manifest_bytes)
    return manifest

async def collect_remote_results(
    session: AsyncSession,
    job: Job,
    status: RemoteAttemptStatus,
) -> tuple[RemoteResultManifest, Path]:
    target = await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
    if target is None:
        raise RemoteCollectionPending("Remote execution target record is missing")
    connection, attempt_dir = _exec._connection_for_attempt(target, job)
    from services.storage_paths import resolve_lexical_storage_path
    raw_output = str(job.child_output_dir or job.output_dir or "").strip()
    if not raw_output:
        raise RemoteExecutionError("Remote result destination is missing")
    try:
        local_output = resolve_lexical_storage_path(raw_output, data_dir=_exec.get_data_root())
    except ValueError as exc:
        raise RemoteExecutionError("Remote result destination is invalid") from exc
    if any(part.is_symlink() for part in (local_output, *local_output.parents)):
        raise RemoteExecutionError("Remote result destination traverses a symlink")
    local_output = local_output.resolve()
    from .result_generation import staging_path

    incoming = staging_path(job, str(status.result_manifest_sha256))
    incoming.parent.mkdir(parents=True, exist_ok=True)
    remote_results_dir = f"{attempt_dir}/results"
    transfer_authority = (_exec._pull_identity(job), job.status, job.queue_status, job.provenance)
    await session.commit()
    try:
        manifest = await _exec._fetch_result_manifest(
            connection,
            remote_results_dir,
            incoming,
            job,
            status,
        )
        missing = [artifact for artifact in manifest.artifacts
                   if not _exec._safe_result_path(incoming, artifact.relative_path).is_file()]
        if missing:
            from .result_generation import begin_transfer, end_transfer
            from .transport import partition_artifact_chunks

            async def _ensure_transfer_authority() -> None:
                await session.refresh(job)
                if ((_exec._pull_identity(job), job.status, job.queue_status, job.provenance) != transfer_authority
                        or job.queue_status == 'cancelling'):
                    raise RemoteExecutionError('Result transfer authority changed before writer launch')
                await session.commit()

            for chunk in partition_artifact_chunks(missing):
                await _ensure_transfer_authority()
                begin_transfer(incoming)
                try:
                    await _exec.rsync_selected_from_remote(
                        connection,
                        remote_results_dir,
                        incoming,
                        [artifact.relative_path for artifact in chunk],
                        max_file_bytes=max(int(artifact.size_bytes) for artifact in chunk),
                        before_retry=_ensure_transfer_authority,
                    )
                except asyncio.CancelledError:
                    # Never allow GenerationError from end_transfer to mask cancellation.
                    try:
                        end_transfer(incoming)
                    except Exception:
                        pass
                    raise
                except BaseException:
                    # Durable result transport must prove descendant quiescence.
                    # A timeout/exception alone cannot authorize marker removal;
                    # end_transfer retains the fence if its receipt is missing.
                    end_transfer(incoming)
                    raise
                else:
                    end_transfer(incoming)
        manifest = await asyncio.to_thread(_exec._verify_result_package, incoming, job, status)
    except (RemoteTransportError, RemoteExecutionError, OSError, ValueError) as exc:
        raise RemoteCollectionPending(str(exc)) from exc
    return manifest, incoming

def _publish_result_generation(job: Job, incoming: Path) -> tuple[Path, Path | None]:
    from .result_generation import publish

    return publish(job, incoming)

async def _recover_result_generation(session, job):
    """Repair only under both the controller lock and current DB write authority."""
    from .result_generation import journal_path, recover

    if not journal_path(job).exists():
        return False
    identity = _exec._pull_identity(job)
    # Import failure belongs to the pull transaction owner: it rolls back before
    # calling us (including flushed state). Do not discard unrelated caller work
    # here. Successful finalizers commit before entering this recovery boundary.
    await session.refresh(job)
    if _exec._pull_identity(job) != identity:
        raise RemoteExecutionError("Result publication recovery authority changed")
    fence = await session.execute(update(Job).where(
        Job.id == job.id, Job.remote_attempt_id == job.remote_attempt_id,
        Job.nextflow_run_id == job.nextflow_run_id,
        Job.execution_target_id == job.execution_target_id,
        Job.execution_source_revision == job.execution_source_revision,
        Job.execution_source_tree == job.execution_source_tree,
        Job.execution_bundle_sha256 == job.execution_bundle_sha256,
        Job.status == job.status, Job.queue_status == job.queue_status,
        Job.remote_state == job.remote_state, Job.provenance == job.provenance,
        Job.output_dir == job.output_dir, Job.child_output_dir == job.child_output_dir,
    ).values(provenance=job.provenance))
    if fence.rowcount != 1:
        await session.rollback()
        raise RemoteExecutionError("Result publication recovery lost current DB fence")
    repaired = await _exec._joined_thread(recover, job)
    await session.commit()
    return repaired

def _pull_identity(job):
    return {
        "schema": "bms.remote-result-pull.v1",
        "attempt_id": str(job.remote_attempt_id),
        "execution_target_id": str(job.execution_target_id),
        "source_revision": str(job.execution_source_revision),
        "source_tree": str(job.execution_source_tree),
        "execution_envelope_sha256": str(job.execution_bundle_sha256),
    }

async def _pull_failure(session, job, message):
    if (job.status, job.queue_status, job.remote_state) != ("running", "running", "returning"):
        return False
    return await _exec._publish_remote_transition(session, job, {
        "status": "awaiting_input", "queue_status": "completed",
        "awaiting_input": True, "awaiting_stage": "remote_results",
        "awaiting_payload": _exec._pull_identity(job), "remote_state": "result_pull_failed",
        "error_message": str(message)[:1500],
    }, require_lease=False)

async def request_remote_result_pull(session, job, background_tasks, *, automatic=False):
    """Reserve transfer before responding; keep the process lock through completion."""
    if automatic and (job.remote_state not in {"results_available", "returning"}
                      or not _exec.automatic_result_return_enabled(job)):
        return False
    if (not job.execution_target_id or not job.remote_attempt_id
            or not all(isinstance(value, str) and value.strip() and value != "None"
                       for value in (job.execution_source_revision, job.execution_source_tree,
                                     job.execution_bundle_sha256))
            or job.nextflow_run_id != f"remote:{job.remote_attempt_id}"):
        raise RemoteExecutionError("Job has no current remote result attempt with complete source identity")
    guard = _exec._controller_attempt_guard(str(job.id))
    owned = guard.__enter__()
    if not owned:
        guard.__exit__(None, None, None)
        if automatic or job.remote_state == "returning":
            return False
        raise RemoteExecutionError("Remote attempt controller is busy")
    scheduled = False
    try:
        # The caller's ORM snapshot is not policy authority. A concurrent
        # revocation/cancellation before reservation must win without transfer.
        identity = _exec._pull_identity(job)
        await session.refresh(job)
        if _exec._pull_identity(job) != identity:
            if automatic:
                return False
            raise RemoteExecutionError("Remote result attempt changed; refresh the Job")
        resuming = automatic and job.remote_state == "returning"
        if automatic and not _exec.automatic_result_return_enabled(job):
            return False
        if resuming:
            # One durable recovery reservation only. A second controller crash
            # leaves explicit Retry pull available instead of a blind loop.
            if ((job.provenance or {}).get("remote_result_resume_attempted") == identity
                    or (job.status, job.queue_status) != ("running", "running")):
                return False
            # A prior controller's transport may still own the incoming tree.
            # Waiting for its supervisor receipt must not spend the sole retry.
            from .result_generation import GenerationError, prepare_transfer, staging_path
            digest = ((job.provenance or {}).get("remote_execution_receipt") or {}).get("result_manifest_sha256")
            if digest:
                try:
                    prepare_transfer(staging_path(job, digest))
                except GenerationError:
                    return False
        elif automatic and (job.remote_state != "results_available"
                            or (job.status, job.queue_status) != ("awaiting_input", "completed")):
            return False
        receipt = dict((job.provenance or {}).get("remote_execution_receipt") or {})
        import_retry = (
            not automatic
            and (job.status, job.queue_status, job.remote_state)
                == ("failed", "failed", "result_import_failed")
            and receipt.get("received_manifest_sha256")
            and receipt.get("received_manifest_sha256") == receipt.get("result_manifest_sha256")
            and receipt.get("state") == "succeeded" and receipt.get("exit_code") == 0
            and all(receipt.get(key) == value for key, value in identity.items() if key != "schema")
        )
        if not import_retry and (job.status not in {"awaiting_input", "running"}
                or job.remote_state not in {"results_available", "result_pull_failed", "returning"}
                or job.awaiting_stage != "remote_results"
                or not job.awaiting_input or job.awaiting_payload != _exec._pull_identity(job)):
            raise RemoteExecutionError("Job is not awaiting an explicit result pull")
        changes = {
            "status": "running", "queue_status": "running", "remote_state": "returning",
            "error_message": None,
        }
        if import_retry:
            changes.update(completed_at=None, awaiting_input=True,
                           awaiting_stage="remote_results", awaiting_payload=identity)
        if resuming:
            changes["provenance"] = dict(job.provenance or {}, remote_result_resume_attempted=identity)
        if not await _exec._publish_remote_transition(session, job, changes, require_lease=False):
            raise RemoteExecutionError("Remote result attempt changed; refresh the Job")
        background_tasks.add_task(_exec._run_requested_pull, str(job.id), _exec._pull_identity(job), guard)
        scheduled = True
        return True
    finally:
        if not scheduled:
            guard.__exit__(None, None, None)

async def _prove_pull_endpoint(session, job, *, diagnostics=False):
    from .providers import get_provider
    from .targets import RUNNING_PROVIDER_STATES

    target = await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
    if target is None:
        raise RemoteExecutionError("Result source target is unavailable")
    try:
        provider = get_provider(str(target.provider))
    except ValueError as exc:
        raise RemoteExecutionError("Result source target is unavailable") from exc
    identity = _exec._pull_identity(job)
    receipt_snapshot = dict((job.provenance or {}).get("remote_execution_receipt") or {})
    lifecycle = (job.status, job.queue_status, job.remote_state)
    endpoint = (target.host, target.port, target.username, target.provider_instance_id)
    await session.commit()
    instance = await provider.get_owned_instance(str(target.provider_instance_id))
    await session.refresh(job)
    await session.refresh(target)
    valid_lifecycle = (job.status in {"failed", "cancelled"} if diagnostics else
                       (job.status, job.queue_status, job.remote_state) == ("running", "running", "returning"))
    if (_exec._pull_identity(job) != identity or not valid_lifecycle
            or (job.status, job.queue_status, job.remote_state) != lifecycle
            or dict((job.provenance or {}).get("remote_execution_receipt") or {}) != receipt_snapshot
            or (target.host, target.port, target.username, target.provider_instance_id) != endpoint):
        raise RemoteExecutionError("Result source changed during provider verification")
    advertised = {(instance.host, instance.port)}
    advertised.update((endpoint.host, endpoint.port)
                      for endpoint in (getattr(instance, 'ssh_endpoints', None) or ()))
    if (instance.provider_state not in RUNNING_PROVIDER_STATES
            or (target.host, target.port) not in advertised):
        raise RemoteExecutionError("Current provider endpoint does not match the result source")
    receipt = dict((job.provenance or {}).get("remote_execution_receipt") or {})
    if (receipt.get("attempt_id") != str(job.remote_attempt_id)
            or receipt.get("execution_target_id") != str(target.id)
            or (receipt.get("provider"), receipt.get("provider_instance_id"),
                receipt.get("ssh_host"), receipt.get("ssh_port"), receipt.get("ssh_username")) != (
                str(target.provider), str(target.provider_instance_id),
                str(target.host), target.port, str(target.username))
            or receipt.get("source_revision") != job.execution_source_revision
            or receipt.get("source_tree") != job.execution_source_tree
            or receipt.get("execution_envelope_sha256") != job.execution_bundle_sha256):
        raise RemoteExecutionError("Persisted result source identity is inconsistent")
    connection, _ = _exec._connection_for_attempt(target, job)
    await session.commit()
    await _exec._verify_remote_runner(connection, target)

async def _run_requested_pull(job_id, identity, guard):
    try:
        async with _exec.async_session() as session:
            finalizing_receipt = None
            try:
                job = await session.get(Job, job_id)
                if job is None or _exec._pull_identity(job) != identity or job.remote_state != "returning":
                    return
                await _exec._recover_result_generation(session, job)
                receipt = dict((job.provenance or {}).get("remote_execution_receipt") or {})
                received_digest = receipt.get("received_manifest_sha256")
                received = None
                if received_digest:
                    # These are already-authorized, fully received bytes. Import
                    # retry must not depend on a still-running worker/provider.
                    if (received_digest != receipt.get("result_manifest_sha256")
                            or receipt.get("state") != "succeeded" or receipt.get("exit_code") != 0
                            or receipt.get("attempt_id") != identity["attempt_id"]
                            or receipt.get("execution_target_id") != identity["execution_target_id"]
                            or receipt.get("source_revision") != identity["source_revision"]
                            or receipt.get("source_tree") != identity["source_tree"]
                            or receipt.get("execution_envelope_sha256") != identity["execution_envelope_sha256"]):
                        raise RemoteExecutionError("Received result authority no longer matches this attempt")
                    from .result_generation import staging_path, prepare_transfer

                    incoming = staging_path(job, received_digest)
                    prepare_transfer(incoming)
                    status = _exec._retained_terminal_status(job, receipt)
                    try:
                        manifest = await asyncio.to_thread(_exec._verify_result_package, incoming, job, status)
                        received = (status, manifest, incoming)
                    except (RemoteExecutionError, OSError, ValueError):
                        # A later loss/corruption needs the ordinary authorized
                        # transfer repair. Never trust the receipt over bytes.
                        receipt.pop("received_manifest_sha256", None)
                        if not await _exec._publish_remote_transition(session, job, {
                            "provenance": dict(job.provenance or {}, remote_execution_receipt=receipt),
                        }, require_lease=False):
                            return
                if received is None:
                    await _exec._prove_pull_endpoint(session, job)
                    status = await _exec.remote_status(session, job)
                    receipt = dict((job.provenance or {}).get("remote_execution_receipt") or {})
                    if (status.state != "succeeded" or status.exit_code != 0
                            or not status.result_manifest_sha256
                            or status.result_manifest_sha256 != receipt.get("result_manifest_sha256")):
                        raise RemoteExecutionError("Remote terminal result identity changed")
                    manifest, incoming = await _exec.collect_remote_results(session, job, status)
                else:
                    status, manifest, incoming = received
                await session.rollback()
                job = await session.get(Job, job_id, populate_existing=True)
                if (job is None or _exec._pull_identity(job) != identity or job.remote_state != "returning"
                        or job.status != "running" or job.queue_status != "running"
                        or dict((job.provenance or {}).get("remote_execution_receipt") or {}) != receipt):
                    return
                if receipt.get("received_manifest_sha256") != status.result_manifest_sha256:
                    receipt = dict(receipt, received_manifest_sha256=status.result_manifest_sha256,
                                   terminal_status=status.model_dump(mode='json'), generation=status.generation,
                                   boot_id=status.boot_id, plan_sha256=status.plan_sha256,
                                   native_output_directory=status.native_output_directory,
                                   returned_artifact_count=len(manifest.artifacts))
                    # Keep received-but-unimported distinct even if native import
                    # rolls back. Reuse the existing attempt CAS and journal.
                    if not await _exec._publish_remote_transition(session, job, {
                        "provenance": dict(job.provenance or {}, remote_execution_receipt=receipt),
                    }, require_lease=False):
                        return
                fence = await session.execute(update(Job).where(
                    Job.id == job_id, Job.status == "running", Job.queue_status == "running",
                    Job.remote_state == "returning", Job.remote_attempt_id == identity["attempt_id"],
                    Job.execution_target_id == identity["execution_target_id"],
                    Job.execution_source_revision == identity["source_revision"],
                    Job.execution_source_tree == identity["source_tree"],
                    Job.execution_bundle_sha256 == identity["execution_envelope_sha256"],
                    Job.provenance == job.provenance, Job.params == job.params,
                ).values(awaiting_input=False, awaiting_stage=None, awaiting_payload={}))
                if fence.rowcount != 1:
                    await session.rollback()
                    return
                # Hold the write fence across publication and receipt application.
                await session.refresh(job)
                finalizing_receipt = dict((job.provenance or {}).get("remote_execution_receipt") or {})
                await _exec._finalize_pulled_results(session, job, status, manifest, incoming)
                await session.rollback()
                job = await session.get(Job, job_id, populate_existing=True)
                if job is not None and _exec._pull_identity(job) == identity:
                    await _exec._recover_result_generation(session, job)
            except Exception as exc:
                await session.rollback()
                job = await session.get(Job, job_id, populate_existing=True)
                if (job is not None and _exec._pull_identity(job) == identity
                        and job.remote_state == "returning"
                        and (job.status, job.queue_status) == ("running", "running")):
                    await _exec._recover_result_generation(session, job)
                    from services.result_state_integrity import NoDesignResults

                    if isinstance(exc, NoDesignResults):
                        # Native execution and verified receipt remain succeeded;
                        # only the existing result owner's rejection is terminal.
                        if (_exec._pull_identity(job) == identity
                                and dict((job.provenance or {}).get("remote_execution_receipt") or {}) == finalizing_receipt
                                and (job.status, job.queue_status, job.remote_state)
                                == ("running", "running", "returning")):
                            await _exec._publish_remote_transition(session, job, {
                                "status": "failed", "queue_status": "failed",
                                "remote_state": "result_import_failed",
                                "awaiting_input": False, "awaiting_stage": None,
                                "awaiting_payload": {}, "completed_at": datetime.utcnow(),
                                "error_message": f"Result ingestion failed: {exc}"[:1500],
                            }, require_lease=False)
                    else:
                        await _exec._pull_failure(session, job, f"Result pull failed: {exc}")
    finally:
        guard.__exit__(None, None, None)

def _retained_terminal_status(job, receipt):
    """Restore authenticated control evidence, never infer owner from result JSON."""
    saved = receipt.get('terminal_status')
    if saved is None:
        # Retained generation-zero non-native attempts predate the full snapshot.
        saved = dict(job_id=str(job.id), attempt_id=str(job.remote_attempt_id),
            **{key: receipt[key] for key in ('state', 'exit_code', 'completed_at',
                'result_manifest_sha256', 'boot_id', 'quiescent', 'generation',
                'plan_sha256', 'native_output_directory', 'continuation_lease_id',
                'supervisor_pid', 'supervisor_start_ticks', 'control_group') if key in receipt})
    try:
        status = RemoteAttemptStatus.model_validate(saved)
    except ValueError as exc:
        raise RemoteExecutionError('Retained terminal control authority is unavailable') from exc
    if (status.job_id != str(job.id) or status.attempt_id != str(job.remote_attempt_id)
            or status.state not in _exec.TERMINAL_REMOTE_STATES
            or status.state != receipt.get('state') or status.exit_code != receipt.get('exit_code')
            or status.result_manifest_sha256 != receipt.get('result_manifest_sha256')
            or status.generation != receipt.get('generation', 0)
            or status.boot_id != receipt.get('boot_id')
            or status.plan_sha256 != receipt.get('plan_sha256')
            or status.native_output_directory != receipt.get('native_output_directory')
            or status.continuation_lease_id != receipt.get('continuation_lease_id')):
        raise RemoteExecutionError('Retained terminal control authority conflicts')
    return status

def _native_result_view(job, status, artifact_root, manifest):
    """Select the current native collector without discarding retained children."""
    receipt = (job.provenance or {}).get('remote_execution_receipt') or {}
    remote_root = PurePosixPath(receipt['remote_attempt_dir']) / 'results'
    if status.generation and not status.native_output_directory:
        raise RemoteExecutionError('Current continuation has no authenticated native output root')
    native = PurePosixPath(status.native_output_directory or str(remote_root))
    if not native.is_absolute() or '..' in native.parts:
        raise RemoteExecutionError('Native result root is not a contained attempt path')
    try:
        relative = native.relative_to(remote_root)
    except ValueError as exc:
        raise RemoteExecutionError('Native result root leaves its immutable attempt') from exc
    root = _exec._safe_result_path(artifact_root, relative.as_posix(), allow_root=True)
    records = []
    for artifact in manifest.artifacts:
        try:
            local = PurePosixPath(artifact.relative_path).relative_to(relative)
        except ValueError:
            continue
        records.append(artifact.model_copy(update={'relative_path': local.as_posix()}))
    # This is a native path projection of authenticated entries, not a new
    # transport manifest or any changed scientific bytes/digests.
    directories = []
    for directory in manifest.directories:
        try:
            local = PurePosixPath(directory).relative_to(relative)
        except ValueError:
            continue
        if local.parts:
            directories.append(local.as_posix())
    return relative, root, manifest.model_copy(update={'artifacts': records, 'directories': directories})

def _resequence_final_candidate_dir(job, relative, local_output):
    """The reviewed selection a remote Resequence continuation publishes, as its final candidate directory.

    A local Continue runs as a new job whose params name that selection (plr_final_candidate_dir). A remote
    continuation is the same job, so nothing names it, and the ingester would look in the continuation's
    log-only output folder. The selection is the continuation folder's parent, taken from the authenticated
    continuation output path. Only the final validation gate publishes finals.
    """
    binding = ((job.provenance or {}).get('remote_checkpoint_operation') or {}).get('binding') or {}
    resequence = (job.model_id == 'protein_local_redesign'
                  or (job.model_id == 'protein_modification_experimental' and job.mode == 'region_redesign'))
    parts = PurePosixPath(relative).parts
    if (not resequence or not str(binding.get('checkpoint_id') or '').endswith(':post_structure_validation')
            or len(parts) < 4 or parts[-1] != 'continuation' or parts[-3] != 'selections'):
        return None
    return Path(local_output).parent

def retained_result_view(job, *, diagnostics: bool = False):
    """One job-scoped authority for current logs and manifest-listed history.

    Validate the small sealed manifest here; hash only the selected artifact on
    read, rather than rehashing large scientific outputs on every logs request.
    """
    from .result_generation import checked, identity, output_path

    receipt = (job.provenance or {}).get('remote_execution_receipt') or {}
    status = _exec._retained_terminal_status(job, receipt)
    digest = status.result_manifest_sha256
    if not digest:
        raise RemoteExecutionError('No returned terminal manifest')
    if diagnostics:
        record = (job.provenance or {}).get('remote_diagnostics') or {}
        root = _exec._diagnostic_destination(str(job.id), _exec._pull_identity(job), digest)
        if (job.status not in {'failed', 'cancelled'} or record.get('state') != 'returned'
                or record.get('identity') != _exec._pull_identity(job)
                or record.get('result_manifest_sha256') != digest
                or record.get('output_dir') != str(root)):
            raise RemoteExecutionError('No current returned diagnostic archive')
    else:
        root = output_path(job)
        if (job.provenance or {}).get('remote_result_generation') != identity(job, digest):
            raise RemoteExecutionError('No committed current result generation')
    manifest_path = checked(root / 'result-manifest.json')
    if manifest_path.stat().st_size > _exec.MAX_RESULT_MANIFEST_BYTES:
        raise RemoteExecutionError('Returned manifest exceeds bounded size')
    raw = manifest_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise RemoteExecutionError('Returned manifest identity changed')
    manifest = RemoteResultManifest.model_validate_json(raw)
    if (manifest.job_id != str(job.id) or manifest.attempt_id != str(job.remote_attempt_id)
            or manifest.source_revision != str(job.execution_source_revision)
            or manifest.source_tree != str(job.execution_source_tree)
            or manifest.execution_envelope_sha256 != str(job.execution_bundle_sha256)
            or manifest.generation != status.generation or manifest.exit_code != status.exit_code
            or not status.quiescent or len(manifest.artifacts) > _exec.MAX_RESULT_ARTIFACTS):
        raise RemoteExecutionError('Returned manifest belongs to another attempt/generation')
    relative, native, _ = _exec._native_result_view(job, status, root, manifest)
    if not diagnostics and receipt.get('published_output_dir') != str(native):
        raise RemoteExecutionError('Published native generation root conflicts')
    return root, relative, manifest, status

def retained_result_file(root, manifest, relative_path):
    """Return only an immutable manifest member; caller cannot select a root."""
    from .result_generation import checked

    artifact = next((a for a in manifest.artifacts if a.relative_path == relative_path), None)
    if artifact is None:
        raise RemoteExecutionError('Artifact is not listed in the returned manifest')
    path = checked(_exec._safe_result_path(root, relative_path))
    if (not path.is_file() or path.stat().st_size != artifact.size_bytes
            or _exec._sha256_file(path) != artifact.sha256):
        raise RemoteExecutionError('Returned artifact integrity changed')
    return path

def _component_projection_context(job, status, relative, manifest):
    receipt = (job.provenance or {}).get('remote_execution_receipt') or {}
    expected = receipt.get('component_context_identity')
    if expected is None:
        return None
    path = (relative / '.bms-components.json').as_posix()
    if path not in {artifact.relative_path for artifact in manifest.artifacts}:
        raise RemoteExecutionError('Selected component projection is absent from the authenticated return')
    plan_sha256 = status.plan_sha256
    if (not plan_sha256
            or (receipt.get('plan_sha256') and plan_sha256 != receipt['plan_sha256'])
            or (status.generation == 0 and plan_sha256 != expected['plan_sha256'])):
        raise RemoteExecutionError('Current component plan identity is missing or conflicts')
    return dict(expected, current_plan_sha256=plan_sha256, generation=status.generation,
                projection_relative_path=path)

def _record_native_resource_execution(job, status):
    """Bind optional observations to authenticated ownership, never receipt data."""
    receipt = (job.provenance or {}).get('remote_execution_receipt') or {}
    issued = receipt.get('resource_execution')
    if (not isinstance(issued, dict) or issued.get('attempt_id') != job.remote_attempt_id
            or not status.quiescent or not status.boot_id or not status.control_group
            or not status.supervisor_pid or not status.supervisor_start_ticks):
        return False
    observed = dict(issued, boot_id=status.boot_id, supervisor_pid=status.supervisor_pid,
        supervisor_start_ticks=status.supervisor_start_ticks, control_group=status.control_group)
    observed['quiescent'] = True
    params = dict(job.params or {})
    attempts = list(params.get('execution_attempts') or [])
    same = [row for row in attempts if row.get('attempt_id') == issued['attempt_id']
            and row.get('generation') == issued.get('generation') and row.get('attempt') == issued.get('attempt')]
    if same and same != [observed]:
        return False
    if not same:
        attempts.append(observed)
    params['execution_attempts'] = attempts
    job.params = params
    return True

def _has_active_continuation(provenance: dict[str, Any], receipt: dict[str, Any]) -> bool:
    for key in ("remote_checkpoint_operation", "component_md_resume", "component_retry"):
        op = provenance.get(key)
        if isinstance(op, dict) and str(op.get("state") or "").strip().lower() in {
            "pending",
            "requested",
            "queued",
            "uncertain",
        }:
            return True
    lease_id = receipt.get("continuation_lease_id")
    if lease_id:
        terminal = receipt.get("terminal_status")
        if not (
            isinstance(terminal, dict)
            and terminal.get("state") == "succeeded"
            and terminal.get("exit_code") == 0
            and terminal.get("quiescent") is True
            and terminal.get("continuation_lease_id") == lease_id
            and terminal.get("result_manifest_sha256") == receipt.get("result_manifest_sha256")
        ):
            return True
    return False


async def _maybe_prune_ingested_remote_attempt(
    session: AsyncSession,
    job: Job,
) -> dict[str, Any] | None:
    """Best-effort post-ingestion pruning of heavy remote attempt directories.

    Strictly non-gating: never raises, retries, or alters committed Job status/remote_state.
    """
    try:
        if os.environ.get(RETAIN_INGESTED_ATTEMPTS_ENV, "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }:
            return None
        if job is None:
            return None
        if (
            job.status != JobStatus.COMPLETED.value
            or job.queue_status != "completed"
            or job.remote_state != "ingested"
            or bool(job.awaiting_input)
            or bool(getattr(job, "paused", False))
        ):
            return None
        job_id = str(job.id)
        if str(job.model_id or "").strip().lower() == "nanopore":
            return None
        execution_target_id = str(job.execution_target_id or "").strip()
        remote_attempt_id = str(job.remote_attempt_id or "").strip()
        if not execution_target_id or not remote_attempt_id:
            return None
        provenance = job.provenance if isinstance(job.provenance, dict) else {}
        receipt = provenance.get("remote_execution_receipt")
        if not isinstance(receipt, dict):
            return None
        if receipt.get("remote_attempt_pruned_at"):
            return None
        if _has_active_continuation(provenance, receipt):
            return None

        manifest_sha = str(receipt.get("result_manifest_sha256") or "").strip()
        if not manifest_sha:
            return None
        received_sha = receipt.get("received_manifest_sha256")
        if received_sha is not None and str(received_sha).strip() != manifest_sha:
            return None

        other_open = await session.execute(
            select(Job.id)
            .where(
                Job.id != str(job.id),
                Job.execution_target_id == execution_target_id,
                Job.remote_attempt_id == remote_attempt_id,
                or_(
                    Job.status.notin_(("completed", "failed", "cancelled")),
                    Job.awaiting_input.is_(True),
                    and_(Job.status == "completed", Job.remote_state != "ingested"),
                ),
            )
            .limit(1)
        )
        if other_open.scalar_one_or_none() is not None:
            return None

        target = await session.get(ExecutionTarget, execution_target_id, populate_existing=True)
        if target is None or not target.active or str(target.state or "") != "ready":
            return None

        connection, attempt_dir = _exec._connection_for_attempt(target, job)
        if (
            session.in_transaction()
            and not (session.new or session.dirty or session.deleted)
        ):
            await session.commit()
        response = await _exec.run_remote(
            connection,
            _exec._worker_argv(
                connection,
                "prune-attempt",
                attempt_dir,
                "--attempt-id",
                remote_attempt_id,
                "--expected-manifest-sha256",
                manifest_sha,
            ),
            timeout=30,
        )
        lines = [line for line in str(getattr(response, "stdout", "") or "").splitlines() if line.strip()]
        if not lines:
            logger.warning(
                "Remote attempt prune returned empty output for Job %s attempt %s",
                job_id,
                remote_attempt_id,
            )
            return None
        payload = json.loads(lines[-1])
        if not isinstance(payload, dict):
            logger.warning(
                "Remote attempt prune returned non-object payload for Job %s attempt %s",
                job_id,
                remote_attempt_id,
            )
            return None
        if payload.get("pruned") is True:
            pruned_at = payload.get("pruned_at")
            if not isinstance(pruned_at, str) or not pruned_at.strip():
                pruned_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            raw_bytes = payload.get("reclaimed_bytes")
            reclaimed_bytes = (
                raw_bytes
                if isinstance(raw_bytes, int) and not isinstance(raw_bytes, bool) and raw_bytes >= 0
                else 0
            )
            try:
                current = await session.get(Job, job_id, populate_existing=True)
                if (
                    current is not None
                    and current.status == JobStatus.COMPLETED.value
                    and current.queue_status == "completed"
                    and current.remote_state == "ingested"
                    and str(current.remote_attempt_id or "") == remote_attempt_id
                    and str(current.execution_target_id or "") == execution_target_id
                ):
                    current_provenance = dict(current.provenance or {})
                    current_receipt = dict(current_provenance.get("remote_execution_receipt") or {})
                    if not current_receipt.get("remote_attempt_pruned_at"):
                        updated_receipt = dict(
                            current_receipt,
                            remote_attempt_pruned_at=pruned_at,
                            remote_attempt_reclaimed_bytes=reclaimed_bytes,
                        )
                        updated_provenance = dict(
                            current_provenance,
                            remote_execution_receipt=updated_receipt,
                        )
                        res = await session.execute(
                            update(Job)
                            .where(
                                Job.id == str(current.id),
                                Job.status == JobStatus.COMPLETED.value,
                                Job.queue_status == "completed",
                                Job.remote_state == "ingested",
                                Job.remote_attempt_id == remote_attempt_id,
                                Job.execution_target_id == execution_target_id,
                                Job.provenance == current.provenance,
                            )
                            .values(provenance=updated_provenance)
                            .execution_options(synchronize_session=False)
                        )
                        if res.rowcount == 1:
                            await session.commit()
                            await session.refresh(current)
                        else:
                            await session.rollback()
            except Exception as db_exc:
                try:
                    await session.rollback()
                except Exception:
                    pass
                logger.warning(
                    "Best-effort remote prune receipt persistence failed for Job %s attempt %s: %s",
                    job_id,
                    remote_attempt_id,
                    db_exc,
                )
            return payload
        if payload.get("already_pruned") is True:
            return payload
        logger.warning(
            "Remote attempt prune skipped/refused for Job %s attempt %s: %s",
            job_id,
            remote_attempt_id,
            payload.get("reason") or payload,
        )
        return payload
    except Exception as exc:
        logger.warning(
            "Best-effort remote attempt prune failed for Job %s attempt %s: %s",
            getattr(job, "id", None),
            getattr(job, "remote_attempt_id", None),
            exc,
        )
        return None


async def _finalize_pulled_results(session, job, status, manifest, incoming):
    job_id = str(job.id)
    expected_attempt_id = str(job.remote_attempt_id)
    expected_run_id = str(job.nextflow_run_id)
    expected_target_id = str(job.execution_target_id)
    provenance = dict(job.provenance or {})
    receipt = dict(provenance.get("remote_execution_receipt") or {})
    receipt.update(
        {
            "state": status.state,
            "completed_at": status.completed_at.isoformat() if status.completed_at else None,
            "exit_code": status.exit_code,
            "result_manifest_sha256": status.result_manifest_sha256,
            "returned_artifact_count": len(manifest.artifacts),
        }
    )
    provenance["remote_execution_receipt"] = receipt
    job.provenance = provenance

    from .workflow_contract import get_workflow_adapter

    workflow_adapter = get_workflow_adapter(job.model_id, job.mode)
    if status.state == "succeeded" and status.exit_code == 0:
        expected_contract_sha256 = str(
            receipt.get("expected_result_contract_sha256") or ""
        )
        current_contract = _exec.resolve_job_result_contract(job)
        current_contract_sha256 = hashlib.sha256(
            json.dumps(current_contract, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        if expected_contract_sha256 != current_contract_sha256:
            raise RemoteExecutionError("REMOTE_RESULT_CONTRACT_IDENTITY_MISMATCH")
        from .result_generation import output_path

        relative, native_incoming, native_manifest = _exec._native_result_view(job, status, incoming, manifest)
        projection_context = _exec._component_projection_context(job, status, relative, manifest)
        canonical_root = output_path(job)
        job.child_output_dir = str(_exec._safe_result_path(canonical_root, relative.as_posix(), allow_root=True))
        validation_context = await workflow_adapter.validate_pulled_outputs(
            job,
            attempt_id=expected_attempt_id,
            output_root=native_incoming,
            manifest=native_manifest,
            status=status,
            record_resource_usage=_exec._record_native_resource_execution(job, status),
        )
        try:
            local_artifact_root, previous_generation = await _exec._joined_thread(
                _exec._publish_result_generation, job, incoming)
        except (OSError, RemoteExecutionError) as exc:
            raise RemoteCollectionPending(str(exc)) from exc
        local_output = _exec._safe_result_path(local_artifact_root, relative.as_posix(), allow_root=True)
        workflow_adapter.post_publish_adjustments(job, relative=relative, local_output=local_output)
        if projection_context is not None:
            from services.result_ingester import ingest_component_projection
            await ingest_component_projection(job, str(local_artifact_root), session,
                expected_context=projection_context)
        receipt["published_output_dir"] = str(local_output)
        receipt["previous_generation_quarantine"] = (
            str(previous_generation) if previous_generation is not None else None
        )
        provenance = dict(job.provenance or {}, remote_execution_receipt=receipt)
        job.provenance = provenance
        from services.remote_stage_receipts import apply_remote_stage_receipts

        if workflow_adapter.uses_generic_stage_receipts:
            await apply_remote_stage_receipts(
                session=session, job=job, attempt_id=expected_attempt_id,
                output_root=local_output, manifest=native_manifest,
            )
        await session.flush()
        disposition: str
        if job.awaiting_input:
            job.status = JobStatus.AWAITING_INPUT.value
            job.queue_status = "completed"
            disposition = "continue_standard"
        else:
            disposition = await workflow_adapter.finalize_pulled_results(
                session,
                job,
                local_output=local_output,
                status=status,
                manifest=native_manifest,
                validation_context=validation_context,
                expected_run_id=expected_run_id,
                expected_attempt_id=expected_attempt_id,
            )
        if disposition == "delegate_generic":
            from services.result_state_integrity import finalize_successful_job

            result = await finalize_successful_job(
                job,
                str(local_output),
                session,
            )
            # The ingester/finalizer may have committed and yielded to an
            # operator retry or cancellation. Discard every old ORM delta.
            await session.rollback()
            job = await session.get(Job, job_id, populate_existing=True)
            expected_terminal = (
                ("completed", "completed", "ingested") if result.completed
                else ("failed", "failed", "ingested") if result.integrity_state == "no_candidates"
                else ("failed", "failed", "returned_ingestion_failed")
            )
            if (job is None or str(job.remote_attempt_id or "") != expected_attempt_id
                    or str(job.nextflow_run_id or "") != expected_run_id
                    or str(job.execution_target_id or "") != expected_target_id
                    or (job.status, job.queue_status, job.remote_state) != expected_terminal):
                return False
            await _exec._recover_result_generation(session, job)
            # The finalizer committed the terminal state and lease release
            # atomically. Consume that result without claiming its old lease.
            if result.completed:
                from services.analysis_autorun import schedule_viewer_minimum_analyses_for_job
                from services.nextflow import maybe_trigger_mutation_seed_refinement

                schedule_viewer_minimum_analyses_for_job(job_id)
                await maybe_trigger_mutation_seed_refinement(job, session)
            await _exec._maybe_prune_ingested_remote_attempt(session, job)
            return True
        if workflow_adapter.finalize_component_projection_after_complete and job.status == 'completed':
            from services.result_state_integrity import finalize_component_projection
            await finalize_component_projection(job, session)
        job.remote_state = "awaiting_input" if job.awaiting_input else "ingested"
        if job.status != JobStatus.FAILED.value:
            job.error_message = None
    else:
        job.status = JobStatus.FAILED.value
        job.queue_status = "failed"
        job.remote_state = "failed"
        if status.state == "cancelled":
            job.error_message = "REMOTE_CANCELLED_WITHOUT_LOCAL_CANCELLATION_RECEIPT"
        else:
            job.error_message = status.error or f"Remote workflow exited with code {status.exit_code}"
        await workflow_adapter.on_remote_failure(session, job, status)
    job.assigned_gpu = None
    job.params = release_scheduler_gpu_assignment(job.params)
    if not job.awaiting_input:
        job.completed_at = job.completed_at or datetime.utcnow()
    await _exec._release_remote_target_lease(session, job)
    await session.commit()
    await _exec._recover_result_generation(session, job)
    await _exec._maybe_prune_ingested_remote_attempt(session, job)
    return True
