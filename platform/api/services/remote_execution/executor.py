"""Remote attempt staging, durable control, collection, and local finalization."""
from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
import shutil
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database import ExecutionTarget, Job, async_session
from paths import get_data_root
from schemas import JobStatus
from services.execution_ownership import release_scheduler_gpu_assignment
from services import stage_reporting

from .bundle import (
    PreparedRemoteBundle,
    RemoteBundleError,
    TransferPlan,
    prepare_remote_bundle,
    resolve_job_result_contract,
)
from .contracts import RemoteAttemptStatus, RemoteResultManifest
from .targets import ExecutionTargetError, get_ready_target
from .claims import job_has_claim, shared_assignment, target_claim_authority, job_claim_authority
from .transport import (
    RemoteConnection,
    RemoteTransportError,
    rsync_selected_from_remote,
    rsync_to_remote,
    run_remote,
)

REMOTE_RUN_PREFIX = "remote:"
TERMINAL_REMOTE_STATES = frozenset({"cancelled", "succeeded", "failed", "lost"})
MAX_RESULT_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_RESULT_ARTIFACTS = 100_000
DEFAULT_MAX_RESULT_BYTES = 1024 * 1024 * 1024 * 1024
RESULT_DISK_RESERVE_BYTES = 10 * 1024 * 1024 * 1024


class RemoteExecutionError(RuntimeError):
    pass


class RemoteRunnerIntegrityError(RemoteExecutionError):
    pass


class RemoteCollectionPending(RemoteExecutionError):
    pass


class RemoteStagingIncomplete(RemoteExecutionError):
    pass


async def _join_mutation(task: asyncio.Task) -> None:
    """Do not leave a thread mutating after its guard/session/staging owner exits."""
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
        except Exception:
            break
    if not task.cancelled():
        task.exception()  # Consume a failed writer only on the cancellation path.


async def _joined_thread(fn, *args, **kwargs):
    task = asyncio.create_task(asyncio.to_thread(fn, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await _join_mutation(task)
        raise


def is_remote_run_id(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(REMOTE_RUN_PREFIX)


def _remote_attempt_id(run_id: str) -> str:
    value = str(run_id or "")
    if not is_remote_run_id(value):
        raise RemoteExecutionError("Run identity is not a remote attempt")
    attempt_id = value[len(REMOTE_RUN_PREFIX) :]
    if not attempt_id or "/" in attempt_id or ".." in attempt_id:
        raise RemoteExecutionError("Remote attempt identity is invalid")
    return attempt_id


def _worker_path(connection: RemoteConnection) -> str:
    if connection.runtime_binding:
        return connection.runtime_binding["paths"]["runner"]
    return f"{connection.remote_root}/runner/bms_remote_worker.py"


def _worker_argv(
    connection: RemoteConnection,
    command: str,
    attempt_dir: str,
    *extra: str,
) -> list[str]:
    # -B: these run over SSH beside live containers that guard the read-only release tree. Without it the
    # worker interpreter writes bytecode into that tree mid-task (for example while delivering a generated
    # MSA) and the container reports "declared scientific input changed during execution".
    return [
        connection.runtime_binding["paths"]["python"] if connection.runtime_binding else "python3",
        "-B",
        _worker_path(connection),
        command,
        "--attempt-dir",
        attempt_dir,
        *extra,
    ]


async def _verify_remote_runner(
    connection: RemoteConnection,
    target: ExecutionTarget,
) -> None:
    capabilities = target.capabilities if isinstance(target.capabilities, dict) else {}
    expected = [
        str(capabilities.get("runner_sha256") or ""),
        str(capabilities.get("nextflow_launcher_sha256") or ""),
    ]
    paths = [f"{connection.remote_root}/runner/bms_remote_worker.py",
             f"{connection.remote_root}/runner/nextflow"]
    if connection.runtime_binding:
        binding = connection.runtime_binding
        keys = ("runner", "nextflow") + (("python",) if "python" in binding["sha256"] else ())
        expected = [binding["sha256"][key] for key in keys]
        paths = [binding["paths"][key] for key in keys]
    if any(
        len(value) != 64 or any(char not in "0123456789abcdef" for char in value)
        for value in expected
    ):
        raise RemoteExecutionError("Execution target has no verified runner identity")
    response = await run_remote(
        connection,
        ["sha256sum", *paths],
        timeout=30,
    )
    observed = [line.split()[0] for line in response.stdout.splitlines() if line.strip()]
    if observed != expected:
        raise RemoteRunnerIntegrityError(
            "Remote runner identity changed after target activation; integrity verification failed; retry Attach"
        )


async def _verify_launch_runner(session, job, connection, target) -> None:
    # Freeze the observed attachment and claim before remote I/O. Inventory
    # refreshes may continue; a newer attachment/lease/claim must never be poisoned.
    generation = [
        ExecutionTarget.id == target.id,
        ExecutionTarget.active.is_(True), ExecutionTarget.state == "ready",
        ExecutionTarget.activated_at == target.activated_at,
        ExecutionTarget.provider_metadata["setup"]["started_at"].as_string() ==
            (target.provider_metadata or {}).get("setup", {}).get("started_at"),
        ExecutionTarget.host == target.host, ExecutionTarget.port == target.port,
        ExecutionTarget.username == target.username, ExecutionTarget.remote_root == target.remote_root,
        ExecutionTarget.capabilities["runner_sha256"].as_string() == (target.capabilities or {}).get("runner_sha256"),
        ExecutionTarget.capabilities["nextflow_launcher_sha256"].as_string() == (target.capabilities or {}).get("nextflow_launcher_sha256"),
        target_claim_authority(job),
    ]
    attached_binding = (target.capabilities or {}).get("critical_runtime_binding")
    if attached_binding:
        generation.append(ExecutionTarget.capabilities["critical_runtime_binding"]["release_sha256"].as_string()
                          == attached_binding["release_sha256"])
    claim = select(Job.id).where(
        Job.id == str(job.id), Job.status == job.status, Job.queue_status == job.queue_status,
        Job.execution_target_id == job.execution_target_id, Job.nextflow_run_id == job.nextflow_run_id,
        Job.remote_attempt_id == job.remote_attempt_id, Job.remote_state == job.remote_state,
        Job.provenance == job.provenance, Job.params == job.params,
    ).exists()
    await session.commit()
    try:
        await _verify_remote_runner(connection, target)
    except RemoteRunnerIntegrityError as exc:
        with session.no_autoflush:
            await session.execute(update(ExecutionTarget).where(*generation, claim).values(
                active=False, state="unavailable", last_error=str(exc), updated_at=datetime.utcnow(),
            ).execution_options(synchronize_session=False))
        await session.commit()
        # Lease release and job terminalization remain with the existing attempt CAS.
        raise


def _parse_status(payload: str) -> RemoteAttemptStatus:
    try:
        raw = json.loads(payload.strip().splitlines()[-1])
        return RemoteAttemptStatus.model_validate(raw)
    except (IndexError, json.JSONDecodeError, ValueError) as exc:
        raise RemoteExecutionError("Remote worker returned an invalid attempt status") from exc


async def _mkdir_for_transfer(
    connection: RemoteConnection,
    transfer: TransferPlan,
) -> None:
    destination = PurePosixPath(transfer.remote_destination)
    directory = destination if transfer.source.is_dir() else destination.parent
    await run_remote(connection, ["mkdir", "-p", str(directory)])


async def _transfer_plan(
    connection: RemoteConnection,
    transfer: TransferPlan,
) -> None:
    await _mkdir_for_transfer(connection, transfer)
    await rsync_to_remote(connection, transfer.source, transfer.remote_destination)


async def _noop_staging(*args, **kwargs):
    pass


async def _stage_bundle(
    connection: RemoteConnection,
    bundle: PreparedRemoteBundle,
    progress=_noop_staging,
    check_fence=_noop_staging,
) -> None:
    from .cache import stage_cached_bundle

    await stage_cached_bundle(connection=connection, bundle=bundle,
                              progress=progress, check_fence=check_fence)
    await check_fence()
    await run_remote(
        connection,
        [
            "mkdir",
            "-p",
            f"{bundle.remote_runtime_dir}/containers",
            f"{bundle.remote_runtime_dir}/weights",
            f"{bundle.remote_runtime_dir}/data/runtime/cm-api-python/releases",
        ],
    )
    await run_remote(
        connection,
        [
            "mkdir",
            "-p",
            f"{bundle.remote_attempt_dir}/bundle",
            f"{bundle.remote_attempt_dir}/results",
            f"{bundle.remote_attempt_dir}/work",
            f"{bundle.remote_attempt_dir}/apptainer-cache",
            f"{bundle.remote_attempt_dir}/msa-cache",
            f"{bundle.remote_attempt_dir}/data",
        ],
    )
    await rsync_to_remote(
        connection,
        bundle.local_attempt_dir,
        bundle.remote_attempt_dir,
        delete=False,
    )
    for transfer in bundle.input_transfers:
        await check_fence()
        await _transfer_plan(connection, transfer)
    await run_remote(
        connection,
        [
            "ln",
            "-sfn",
            bundle.remote_source_dir,
            f"{bundle.remote_attempt_dir}/bundle/source",
        ],
    )
    await run_remote(
        connection,
        [
            "ln",
            "-sfn",
            bundle.remote_runtime_dir,
            f"{bundle.remote_attempt_dir}/bundle/runtime",
        ],
    )


async def _cached_ont_work_attempt(session, job):
    """Find the existing native cache owner, not its lease/process authority.

    Cached successors have new attempts but share the original work/cache. Walk
    the existing resume ancestry so repeated resumes do not drift namespaces.
    Legacy rows without ancestry/attempt observations keep the existing default.
    """
    if job.model_id != 'nanopore' or not (job.params or {}).get('resume_work_dir'):
        return None
    seen, attempt = {str(job.id)}, None
    source_id = (job.params or {}).get('resume_job_id')
    while source_id and str(source_id) not in seen:
        seen.add(str(source_id))
        source = await session.get(Job, str(source_id))
        if source is None or source.execution_target_id != job.execution_target_id:
            break
        if source.remote_attempt_id:
            attempt = str(source.remote_attempt_id)
        source_id = ((source.params or {}).get('resume_job_id')
                     if (source.params or {}).get('resume_work_dir') else None)
    return attempt


def _archive_envelope(bundle: PreparedRemoteBundle) -> None:
    envelope_root = get_data_root() / "remote-execution" / "envelopes"
    envelope_root.mkdir(parents=True, exist_ok=True)
    source = bundle.local_attempt_dir / "execution-envelope.json"
    destination = envelope_root / f"{bundle.attempt_id}.json"
    temporary = destination.with_suffix(".json.tmp")
    shutil.copy2(source, temporary)
    os.replace(temporary, destination)


def _cleanup_local_bundle(bundle: PreparedRemoteBundle) -> None:
    shutil.rmtree(bundle.local_attempt_dir.parent, ignore_errors=True)


def _remote_receipt(
    bundle: PreparedRemoteBundle,
    target: ExecutionTarget,
    *,
    state: str,
    started_at: datetime | None = None,
    error: str | None = None,
    job: Job | None = None,
) -> dict[str, Any]:
    capabilities = target.capabilities if isinstance(target.capabilities, dict) else {}
    context_identity = None
    context_destination = bundle.remote_attempt_dir + '/bundle/inputs/component-context.json'
    for transfer in bundle.input_transfers:
        if transfer.remote_destination == context_destination:
            context = json.loads(transfer.source.read_bytes())
            context_identity = {key: context[key] for key in (
                'root_job_id', 'attempt_id', 'target_id', 'lease_id', 'source_identity',
                'plan_sha256', 'artifact_root')}
            context_identity['external_services'] = context['execution_plan']['metadata']['external_services']
    local_roots = [local for local, remote in bundle.envelope.path_map.items()
                   if remote == bundle.envelope.output_directory]
    if len(local_roots) != 1:
        raise RemoteExecutionError('Remote envelope lacks its exact controller result root')
    return {
        "schema": "bms.remote-execution-receipt.v1",
        "local_result_root": local_roots[0],
        "component_context_identity": context_identity,
        "resource_execution": (bundle.envelope.resource_monitor or {}).get('execution'),
        "generation": 0,
        "state": state,
        "attempt_id": bundle.attempt_id,
        "execution_target_id": str(target.id),
        "provider": str(target.provider),
        "provider_instance_id": str(target.provider_instance_id),
        "ssh_host": str(target.host),
        "ssh_port": target.port,
        "ssh_username": str(target.username),
        "lease_acquired_at": (target.lease_acquired_at.isoformat()
            if target.lease_acquired_at and not shared_assignment(job) else None),
        "claim_lease_id": shared_assignment(job).get("lease_id"),
        "remote_root": str(target.remote_root),
        "remote_attempt_dir": bundle.remote_attempt_dir,
        "source_revision": bundle.envelope.source_revision,
        "source_tree": bundle.envelope.source_tree,
        "source_archive_sha256": bundle.envelope.source_archive_sha256,
        "execution_envelope_sha256": bundle.envelope_sha256,
        "runtime_identity_sha256": bundle.runtime_identity_sha256,
        "expected_result_contract_sha256": hashlib.sha256(
            json.dumps(
                bundle.envelope.expected_result_contract,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest(),
        "critical_runtime_binding": capabilities.get("critical_runtime_binding"),
        "runner_sha256": capabilities.get("runner_sha256"),
        "nextflow_launcher_sha256": capabilities.get("nextflow_launcher_sha256"),
        "command_sha256": hashlib.sha256(
            json.dumps(
                bundle.envelope.command,
                ensure_ascii=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest(),
        "started_at": started_at.isoformat() if started_at else None,
        "error": error[:1500] if error else None,
    }


def _attempt_lease_predicates(job: Job) -> list:
    receipt = dict((job.provenance or {}).get("remote_execution_receipt") or {})
    raw = receipt.get("lease_acquired_at")
    if raw is None:
        return []  # Retained legacy attempts still use job/attempt CAS.
    try:
        epoch = datetime.fromisoformat(str(raw))
    except ValueError as exc:
        raise RemoteExecutionError("Invalid persisted attempt lease epoch") from exc
    return [ExecutionTarget.lease_acquired_at == epoch]


_UNSET_CHECKPOINT_HISTORY = object()


async def _publish_remote_transition(
    session: AsyncSession, job: Job, values: dict[str, Any], *, release_lease: bool = False, require_lease: bool = True,
    checkpoint_history: Any = _UNSET_CHECKPOINT_HISTORY,
) -> bool:
    """CAS the complete attempt/claim snapshot; never autoflush a stale owner."""
    lease_authority = [job_claim_authority(job)]
    if not require_lease:
        lease_authority = []
    with session.no_autoflush:
        result = await session.execute(
            update(Job).where(
                *lease_authority,
                *([Job.decision_history == checkpoint_history] if checkpoint_history is not _UNSET_CHECKPOINT_HISTORY else []),
                Job.id == str(job.id),
                Job.status == job.status,
                Job.queue_status == job.queue_status,
                Job.execution_target_id == job.execution_target_id,
                Job.nextflow_run_id == job.nextflow_run_id,
                Job.remote_attempt_id == job.remote_attempt_id,
                Job.remote_state == job.remote_state,
                Job.provenance == job.provenance,
                Job.params == job.params,
                Job.execution_source_revision == job.execution_source_revision,
                Job.execution_source_tree == job.execution_source_tree,
                Job.execution_bundle_sha256 == job.execution_bundle_sha256,
                Job.awaiting_payload == job.awaiting_payload,
            ).values(**values).execution_options(synchronize_session=False)
        )
    if result.rowcount != 1:
        await session.rollback()
        return False
    if release_lease:
        await _release_remote_target_lease(session, job, flush=False)
    # Discard the stale ORM projection before commit can flush it.
    session.expire(job)
    await session.commit()
    await session.refresh(job)
    return True


async def fail_remote_prestart(session: AsyncSession, job: Job, error: str) -> bool:
    if (job.status != "queued" or job.queue_status != "preparing"
            or job.remote_state not in {"preparing", "staging"}):
        return False
    return await _publish_remote_transition(session, job, {
        "status": "failed", "queue_status": "failed", "remote_state": "launch_failed",
        "error_message": error[:2000], "completed_at": datetime.utcnow(),
        "assigned_gpu": None, "params": release_scheduler_gpu_assignment(job.params),
    }, release_lease=True)


async def _publish_started_receipt(
    session: AsyncSession, job: Job, status: RemoteAttemptStatus,
    receipt: dict[str, Any] | None = None,
) -> bool:
    identity = (str(job.id), job.execution_target_id, job.remote_attempt_id, job.nextflow_run_id)
    assignment = dict((job.provenance or {}).get("remote_execution_assignment") or {})
    for _ in range(8):
        await session.rollback()
        current = await session.get(Job, identity[0], populate_existing=True)
        if (current is None or
                (str(current.id), current.execution_target_id, current.remote_attempt_id, current.nextflow_run_id) != identity or
                dict((current.provenance or {}).get("remote_execution_assignment") or {}) != assignment or
                (current.status, current.queue_status) not in {("queued", "preparing"), ("running", "running")}):
            return False
        provenance = dict(current.provenance or {})
        merged = dict(provenance.get("remote_execution_receipt") or {})
        merged.update(receipt or {})
        merged.update(state=status.state, boot_id=status.boot_id, quiescent=status.quiescent,
                      generation=status.generation, native_output_directory=status.native_output_directory,
                      started_at=status.started_at.isoformat())
        provenance["remote_execution_receipt"] = merged
        if await _publish_remote_transition(session, current, {
            "status": "running", "queue_status": "running", "started_at": status.started_at,
            "remote_state": status.state, "provenance": provenance,
        }):
            # Supersede the last staging message (e.g. "Materializing ...") now
            # that the attempt is running; activity detail replaces it later.
            # Display-only: a progress write failure must never undo the start receipt.
            try:
                from .progress import publish_job_progress
                await publish_job_progress(session, current, phase="running", artifact=None, message="Running")
            except Exception:
                __import__("logging").getLogger(__name__).warning("Remote job progress supersede unavailable")
            return True
    return False


@contextmanager
def _controller_attempt_guard(job_id: str):
    """Exclude active producers/reconcilers across local controller processes.

    The kernel releases ownership on process death. Keep the lock file in place:
    unlinking it could give competing controllers different lock inodes.
    Cancellation remains on its separate interrupt lane.
    """
    root = get_data_root() / "remote-execution" / "controller-locks"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = hashlib.sha256(str(job_id).encode()).hexdigest()
    fd = os.open(root / f"{key}.lock", os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            try:
                yield True
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


async def launch_remote_job(
    session: AsyncSession, job: Job, *, command: list[str], native_invocation,
    environment: dict[str, str] | None = None,
    secret_environment: dict[str, str] | None = None,
) -> str:
    with _controller_attempt_guard(str(job.id)) as owned:
        if not owned:
            raise RemoteExecutionError("Remote attempt already has an active controller")
        return await _launch_remote_job_owned(session, job, command=command,
            native_invocation=native_invocation,
            environment=environment, secret_environment=secret_environment)


def _resource_monitor_contract(job, bundle, invocation, admission):
    """Project an existing target reservation into native resource evidence.

    This issues no allocation and claims no hard containment. Only native
    contracts which require a usage receipt request the shared worker observer.
    """
    if job.model_id != 'nanopore':
        return None
    from services.resource_usage_evidence import (
        build_resource_admission_handoff, build_dispatch_materialization_authority,
    )
    resources = json.loads(bundle.envelope.environment['BMS_TARGET_RESOURCES'])
    assignment = (job.provenance or {}).get('remote_execution_assignment') or {}
    devices = admission['devices']
    if not assignment.get('lease_id') or len(devices) > 1:
        raise RemoteExecutionError('Native resource evidence requires its exact single-device or CPU reservation')
    device = devices[0] if devices else {}
    canonical = lambda value: json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    payload_sha256 = hashlib.sha256(canonical({
        'requested': json.loads(invocation.requested_json),
        'effective': invocation.native_parameters,
        'plan_sha256': invocation.execution_plan.plan_sha256,
        'command': list(invocation.command),
    })).hexdigest()
    handoff = build_resource_admission_handoff(
        admission_id=hashlib.sha256(canonical(admission)).hexdigest(),
        run_attempt_id=bundle.attempt_id, canonical_job_id=str(job.id),
        preparation_id=invocation.execution_plan.plan_sha256,
        cpu_threads=resources['required']['cpus'], dram_bytes=resources['required']['memory_bytes'],
        gpu_index=device.get('gpu_index'), gpu_uuid=device.get('gpu_uuid'),
        policy_source='services.remote_execution.targets.selected_plan_target_resources',
        policy_version=resources['schema'], owner=str(job.execution_target_id),
        lease_token=assignment['lease_id'], source_revision=bundle.envelope.source_revision,
        source_tree=bundle.envelope.source_tree,
    )
    dispatch = build_dispatch_materialization_authority(
        payload_sha256=payload_sha256, handoff=handoff, assign_admitted_gpu=bool(devices),
    )
    # First execution of this newly issued immutable attempt. Owner observations
    # are supplied later by the authenticated supervisor, never by this builder.
    return {'params': {'_global_resource_admission': handoff, '_global_dispatch_authority': dispatch},
            'execution': {'generation': 1, 'attempt': 1, 'attempt_id': bundle.attempt_id}}


async def _launch_remote_job_owned(
    session: AsyncSession,
    job: Job,
    *,
    command: list[str],
    native_invocation,
    environment: dict[str, str] | None = None,
    secret_environment: dict[str, str] | None = None,
) -> str:
    if (not job.execution_target_id or job.status != "queued" or job.queue_status != "preparing"
            or job.remote_state != "preparing" or job.remote_attempt_id or job.nextflow_run_id):
        raise RemoteExecutionError("Remote launch requires a fresh durable preparing claim")
    bundle: PreparedRemoteBundle | None = None
    requested_attempt_id = str(uuid.uuid4())
    start_requested = False
    fenced = False
    try:
        target = await get_ready_target(session, str(job.execution_target_id))
        connection = RemoteConnection.from_target(target)
        def target_generation(row):
            return (RemoteConnection.from_target(row), row.host_key_sha256, row.activated_at,
                    *((row.leased_job_id, row.lease_acquired_at) if not shared_assignment(job) else ()),
                    (row.provider_metadata or {}).get("setup", {}).get("started_at"),
                    (row.capabilities or {}).get("runner_sha256"),
                    (row.capabilities or {}).get("nextflow_launcher_sha256"))

        admitted_generation = target_generation(target)

        async def refresh_admission_target():
            nonlocal fenced
            # Bundle hashing/transfer can outlive the inventory freshness window.
            # Read its current DB observation, but never adopt another attachment
            # or lease merely because that newer generation is itself ready.
            await session.refresh(target)
            if target_generation(target) != admitted_generation:
                fenced = True
                raise RemoteExecutionError("Remote target attachment or lease changed during preparation")

        await _verify_launch_runner(session, job, connection, target)
        cached_work_attempt_id = await _cached_ont_work_attempt(session, job)
        preparation = asyncio.create_task(asyncio.to_thread(
            prepare_remote_bundle, job=job, target=target, command=command,
            native_invocation=native_invocation,
            environment=environment, attempt_id=requested_attempt_id,
            cached_work_attempt_id=cached_work_attempt_id,
        ))
        try:
            bundle = await asyncio.shield(preparation)
        except asyncio.CancelledError:
            await _join_mutation(preparation)
            if not preparation.cancelled() and preparation.exception() is None:
                bundle = preparation.result()
            raise
        await refresh_admission_target()
        from .targets import admit_target_resources
        from .bundle import bind_resource_admission
        resources = json.loads(bundle.envelope.environment['BMS_TARGET_RESOURCES'])
        required = resources['required']
        admission = await admit_target_resources(target, required_cpus=required['cpus'],
            required_memory_bytes=required['memory_bytes'], required_scratch_bytes=required['scratch_bytes'],
            gpu_ids=resources['gpu_ids'], minimum_gpu_memory_mb=resources.get('minimum_gpu_memory_mb', 0))
        resource_monitor = _resource_monitor_contract(job, bundle, native_invocation, admission)
        bundle = await _joined_thread(bind_resource_admission, bundle, admission, resource_monitor=resource_monitor)
        resources = json.loads(bundle.envelope.environment['BMS_TARGET_RESOURCES'])
        run_id = f"{REMOTE_RUN_PREFIX}{bundle.attempt_id}"
        provenance = dict(job.provenance or {})
        provenance['remote_execution_assignment'] = {
            **provenance.get('remote_execution_assignment', {}), 'resources': resources}
        provenance["remote_execution_receipt"] = _remote_receipt(bundle, target, state="staging", job=job)
        if not await _publish_remote_transition(session, job, {
            "nextflow_run_id": run_id, "remote_attempt_id": bundle.attempt_id,
            "remote_state": "staging", "execution_source_revision": bundle.envelope.source_revision,
            "execution_source_tree": bundle.envelope.source_tree,
            "execution_bundle_sha256": bundle.envelope_sha256, "provenance": provenance,
            "params": {**dict(job.params or {}), **(resource_monitor["params"] if resource_monitor else {})},
        }):
            fenced = True
            raise RemoteExecutionError("Remote preparing claim was superseded")
        await _joined_thread(_archive_envelope, bundle)
        job_id, target_id, attempt_id = str(job.id), str(job.execution_target_id), bundle.attempt_id
        lease_epoch = target.lease_acquired_at
        assignment = dict((job.provenance or {}).get("remote_execution_assignment") or {})

        async def check_fence():
            nonlocal fenced
            async with async_session() as authority:
                current = await authority.get(Job, job_id)
                owner = await authority.get(ExecutionTarget, target_id)
                valid = (current is not None and owner is not None
                    and (current.status, current.queue_status, current.remote_state) == ("queued", "preparing", "staging")
                    and current.remote_attempt_id == attempt_id
                    and current.nextflow_run_id == run_id and current.execution_target_id == target_id
                    and job_has_claim(owner, current)
                    and (bool(shared_assignment(current)) or owner.lease_acquired_at == lease_epoch)
                    and target_generation(owner) == admitted_generation
                    and dict((current.provenance or {}).get("remote_execution_assignment") or {}) == assignment)
            if not valid:
                fenced = True
                raise RemoteExecutionError("Remote staging attempt or lease was superseded")

        async def progress(event):
            from .progress import publish_job_progress
            await check_fence()
            async with async_session() as authority:
                current = await authority.get(Job, job_id)
                if not await publish_job_progress(authority, current, **event):
                    raise RemoteExecutionError("Remote staging progress lost its lease")

        # CAS refresh opens a read transaction; close it before any SSH work.
        await session.commit()
        await check_fence()
        await _stage_bundle(connection, bundle, progress, check_fence)
        await check_fence()
        # File-based remote stage receipts need no workstation callback credential.
        await run_remote(connection, _worker_argv(connection, "prepare", bundle.remote_attempt_dir), timeout=300)
        await check_fence()
        await refresh_admission_target()
        # Declared bundle storage is now materialized, not a second pending copy.
        # Its original capacity receipt remains sealed in the execution envelope.
        fresh_admission = await admit_target_resources(target, required_cpus=required['cpus'],
            required_memory_bytes=required['memory_bytes'], required_scratch_bytes=0,
            gpu_ids=resources['gpu_ids'], minimum_gpu_memory_mb=resources.get('minimum_gpu_memory_mb', 0))
        if fresh_admission['devices'] != admission['devices']:
            raise RemoteExecutionError('Target physical devices changed during staging')
        provenance = dict(job.provenance or {})
        provenance['remote_execution_assignment'] = {**assignment,
            'resources': {**resources, 'admission': fresh_admission}}
        # Publish fresh admission and start intent under one attempt/source/lease
        # CAS; no external work needs an intermediate provenance-only commit.
        if not await _publish_remote_transition(session, job, {
            "remote_state": "launch_requested", "provenance": provenance,
        }):
            fenced = True
            raise RemoteExecutionError("Remote start claim was superseded")
        await session.commit()
        start_requested = True
        try:
            response = await run_remote(connection, _worker_argv(connection, "run", bundle.remote_attempt_dir), timeout=60)
            status = _parse_status(response.stdout)
            if (status.job_id != str(job.id) or status.attempt_id != bundle.attempt_id
                    or status.state not in {"running", *TERMINAL_REMOTE_STATES}
                    or status.started_at is None):
                raise RemoteExecutionError("Remote worker did not publish a valid started receipt")
        except Exception as exc:
            # Start may have arrived. Never release its lease or declare failure.
            await _publish_remote_transition(session, job, {
                "remote_state": "launch_uncertain", "error_message": str(exc)[:1500],
            })
            return run_id
        provenance = dict(job.provenance or {})
        provenance["remote_execution_receipt"] = _remote_receipt(
            bundle, target, state=status.state, started_at=status.started_at, job=job,
        )
        published = await _publish_started_receipt(
            session, job, status, provenance["remote_execution_receipt"],
        )
        if not published:
            # Only this immutable old attempt is stopped; no successor DB writes.
            await run_remote(connection, _worker_argv(connection, "cancel", bundle.remote_attempt_dir), timeout=60)
        return run_id
    except Exception as exc:
        if not fenced and not start_requested:
            await fail_remote_prestart(session, job, str(exc))
        if isinstance(exc, RemoteExecutionError):
            raise
        raise RemoteExecutionError(str(exc)) from exc
    finally:
        if bundle is not None:
            await _joined_thread(_cleanup_local_bundle, bundle)
        else:
            await _joined_thread(shutil.rmtree,
                get_data_root() / "remote-execution" / "staging" / requested_attempt_id, True)


def _connection_for_attempt(target: ExecutionTarget, job: Job) -> tuple[RemoteConnection, str]:
    connection = RemoteConnection.from_target(target)
    receipt = (
        dict(job.provenance.get("remote_execution_receipt") or {})
        if isinstance(job.provenance, dict)
        else {}
    )
    for key, actual in (("execution_target_id", target.id),
                        ("provider_instance_id", target.provider_instance_id),
                        ("ssh_host", connection.host), ("ssh_port", connection.port),
                        ("ssh_username", connection.username)):
        if receipt.get(key) is not None and str(receipt[key]) != str(actual):
            raise RemoteExecutionError("Existing attempt endpoint identity changed; explicit resolution required")
    receipt_attempt = str(receipt.get("attempt_id") or "")
    if receipt_attempt and receipt_attempt != str(job.remote_attempt_id):
        raise RemoteExecutionError("Persisted receipt belongs to another attempt")
    receipt_root = str(receipt.get("remote_root") or "").rstrip("/")
    receipt_attempt_dir = str(receipt.get("remote_attempt_dir") or "")
    if receipt_attempt == str(job.remote_attempt_id) and receipt_root and receipt_attempt_dir:
        expected_attempt_dir = f"{receipt_root}/attempts/{job.remote_attempt_id}"
        if receipt_attempt_dir != expected_attempt_dir:
            raise RemoteExecutionError("Persisted remote attempt path is invalid")
        binding = receipt.get('critical_runtime_binding')
        if binding is None and receipt.get('runner_sha256') and receipt.get('nextflow_launcher_sha256'):
            # Retained pre-generation attempts still own these pinned legacy
            # bytes; reattachment cannot substitute the current target hashes.
            binding = dict(paths=dict(runner=receipt_root + '/runner/bms_remote_worker.py',
                nextflow=receipt_root + '/runner/nextflow', python='python3'),
                sha256=dict(runner=receipt['runner_sha256'], nextflow=receipt['nextflow_launcher_sha256']))
        connection = RemoteConnection(
            target_id=connection.target_id,
            host=connection.host,
            port=connection.port,
            username=connection.username,
            remote_root=receipt_root,
            # Control the original pinned generation, never a later attachment.
            # A legacy receipt intentionally keeps its legacy runner path.
            runtime_binding=binding,
        )
        return connection, receipt_attempt_dir
    return connection, f"{connection.remote_root}/attempts/{job.remote_attempt_id}"


async def _acquire_remote_terminal_fence(session: AsyncSession, job: Job) -> bool:
    """Acquire the caller transaction's terminal publication authority."""

    result = await session.execute(
        update(Job)
        .where(
            Job.id == str(job.id),
            Job.status == JobStatus.RUNNING.value,
            Job.queue_status == "running",
            Job.execution_target_id == job.execution_target_id,
            Job.remote_state == job.remote_state,
            job_claim_authority(job),
            Job.nextflow_run_id == job.nextflow_run_id,
            Job.remote_attempt_id == job.remote_attempt_id,
        )
        .values(remote_state="validating_return")
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        await session.rollback()
        return False
    job.remote_state = "validating_return"
    return True


async def _release_remote_target_lease(session: AsyncSession, job: Job, *, flush: bool = True) -> bool:
    target_id = str(job.execution_target_id or "").strip()
    if not target_id:
        return False
    assignment = shared_assignment(job)
    if assignment:
        from sqlalchemy import func
        from sqlalchemy.orm.attributes import set_committed_value
        if flush:
            await session.flush()
        with session.no_autoflush:
            current = (await session.execute(select(Job.provenance).where(
                Job.id == str(job.id), Job.execution_target_id == target_id,
                Job.provenance["remote_execution_assignment"]["lease_id"].as_string() == assignment.get("lease_id"),
                Job.provenance["remote_execution_assignment"]["released_at"].as_string().is_(None),
            ))).scalar_one_or_none()
            if current is None:
                return False
            provenance = dict(current)
            provenance["remote_execution_assignment"] = dict(
                current["remote_execution_assignment"], released_at=datetime.utcnow().isoformat() + "Z")
            released = await session.execute(update(Job).where(
                Job.id == str(job.id), Job.provenance == current,
            ).values(provenance=provenance).execution_options(synchronize_session=False))
            if released.rowcount != 1:
                return False
            # Do not replace provider_metadata: a sibling may publish progress.
            await session.execute(update(ExecutionTarget).where(ExecutionTarget.id == target_id).values(
                provider_metadata=func.json_remove(ExecutionTarget.provider_metadata,
                    '$.job_progress.' + json.dumps(str(job.id))),
            ).execution_options(synchronize_session=False))
        set_committed_value(job, "provenance", provenance)
        await session.execute(update(ExecutionTarget).where(
            ExecutionTarget.id == target_id, ExecutionTarget.leased_job_id == str(job.id),
            *_attempt_lease_predicates(job),
        ).values(leased_job_id=None, lease_acquired_at=None,
                 updated_at=datetime.utcnow()).execution_options(synchronize_session=False))
        return True
    released = await session.execute(
        update(ExecutionTarget)
        .where(
            ExecutionTarget.id == target_id,
            ExecutionTarget.leased_job_id == str(job.id),
            *_attempt_lease_predicates(job),
        )
        .values(
            leased_job_id=None,
            lease_acquired_at=None,
            updated_at=datetime.utcnow(),
        )
        .execution_options(synchronize_session=False)
    )

    return released.rowcount == 1


def _preparation_expired(job: Job) -> bool:
    from datetime import timezone as _tz

    assignment = dict((job.provenance or {}).get("remote_execution_assignment") or {})
    raw = assignment.get("claimed_at")
    try:
        origin = datetime.fromisoformat(str(raw).replace("Z", "+00:00")) if raw else None
    except ValueError:
        origin = None
    # Legacy rows use their persisted age, never a new clock on every poll.
    origin = origin or job.started_at or job.created_at
    if origin is not None and origin.tzinfo is not None:
        origin = origin.astimezone(_tz.utc).replace(tzinfo=None)
    grace = max(0, int(os.environ.get("BMS_REMOTE_STAGING_RECOVERY_GRACE_SECONDS", "900")))
    return origin is None or (datetime.utcnow() - origin).total_seconds() >= grace


async def pause_md_production(session: AsyncSession, job: Job, *, operation_id: str,
                              timeout_seconds: float = 125.0) -> dict:
    """Stop the existing root owner; return native checkpoint custody, not review."""
    if job.execution_target_id:
        with _controller_attempt_guard(str(job.id)) as owned:
            if not owned:
                raise RemoteExecutionError('Remote attempt controller is busy; retry MD pause')
            await session.refresh(job)
            return await _pause_md_production_unlocked(
                session, job, operation_id=operation_id, timeout_seconds=timeout_seconds
            )
    return await _pause_md_production_unlocked(
        session, job, operation_id=operation_id, timeout_seconds=timeout_seconds
    )


async def _pause_md_production_unlocked(session: AsyncSession, job: Job, *, operation_id: str,
                                        timeout_seconds: float = 125.0) -> dict:
    from scripts.lib.component_adapter import runtime_from_environment
    provenance = dict(job.provenance or {})
    local_path = provenance.get('component_context_path')
    runtime = runtime_from_environment(local_path) if local_path and not job.execution_target_id else None
    if runtime is not None:
        if runtime.root_job_id != str(job.id) or runtime.target_id != 'local':
            raise RemoteExecutionError('MD pause retained root conflicts')
        runtime.request_md_pause(operation_id, boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip())
        await session.commit()
        connection = attempt_dir = args = None
    else:
        receipt = provenance.get('remote_execution_receipt') or {}
        context = receipt.get('component_context_identity') or {}
        if (context.get('root_job_id') != str(job.id) or context.get('attempt_id') != str(job.remote_attempt_id)
                or context.get('target_id') != job.execution_target_id
                or receipt.get('source_revision') != job.execution_source_revision
                or receipt.get('source_tree') != job.execution_source_tree
                or receipt.get('execution_envelope_sha256') != job.execution_bundle_sha256
                or not context.get('lease_id') or not receipt.get('boot_id')):
            raise RemoteExecutionError('MD pause remote attempt/source/lease conflicts')
        target = await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
        connection, attempt_dir = _connection_for_attempt(target, job)
        args = ['--attempt-id', str(job.remote_attempt_id), '--expected-boot-id', receipt['boot_id'],
                '--lease-id', context['lease_id'], '--operation-id', operation_id]
        await session.commit()
        await _verify_remote_runner(connection, target)
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while True:
        if runtime is not None:
            observed = runtime.root_state()
        else:
            response = await run_remote(connection, _worker_argv(connection, 'md-pause', attempt_dir, *args), timeout=60)
            observed = json.loads(response.stdout)
        if observed.get('md_pause', {}).get('operation_id') != operation_id:
            raise RemoteExecutionError('MD pause observation operation conflicts')
        if observed.get('state') == 'paused' and observed.get('quiescent'):
            break
        if observed.get('state') in {'failed','cancelled','uncertain'} or asyncio.get_running_loop().time() >= deadline:
            raise RemoteExecutionError('MD pause remains unresolved: ' + str(observed.get('state')))
        await asyncio.sleep(0.1)
    if runtime is not None:
        from services.nextflow import project_local_components
        runtime.publish_projection()
        await project_local_components(job, session, local_path)
    else:
        status = await remote_status(session, job, include_activity=False)
        if status.state != 'paused' or not status.quiescent:
            raise RemoteExecutionError('MD worker outer writer ownership remains unresolved')
        remote_root = Path(attempt_dir) / 'results'
        output = Path(job.output_dir)
        if not output.is_absolute(): output = get_data_root() / output
        from services.result_ingester import ingest_component_projection
        edge = observed.get('continuation_edge') or {}
        native_output = Path((edge.get('parent_snapshot') or {}).get('output_dir', str(remote_root)))
        locator = (native_output.relative_to(remote_root) / '.bms-components.json').as_posix()
        descriptor = observed['component_projection']
        if descriptor['relative_path'] != locator:
            raise RemoteExecutionError('MD pause projection generation locator conflicts')
        await rsync_selected_from_remote(connection, str(remote_root), output, [locator],
            max_file_bytes=descriptor['bytes'], timeout=300)
        expected = dict(context, generation=observed.get('generation', 0),
            current_plan_sha256=edge.get('plan_sha256', context.get('plan_sha256')),
            projection_relative_path=locator, projection_sha256=descriptor['sha256'])
        raw_projection = (output / locator).read_bytes()
        if hashlib.sha256(raw_projection).hexdigest() != descriptor['sha256']:
            raise RemoteExecutionError('MD pause returned projection digest conflicts')
        from component_runtime import ResultReference
        projection = json.loads(raw_projection)
        references = [ResultReference(**reference)
            for row in projection['components']
            for reference in (row.get('result') or {}).get('references', [])]
        if references:
            await rsync_selected_from_remote(connection, str(remote_root), output,
                sorted({reference.relative_path for reference in references}),
                max_file_bytes=max(reference.size_bytes for reference in references), timeout=300)
        for row in projection['components']:
            # Executed failed/processless outputs can be empty. Bind only the
            # authenticated native directory, never fabricate scientific files.
            _safe_result_path(output, row['output_relative_path']).mkdir(parents=True, exist_ok=True)
        for identity, checkpoint in observed['md_checkpoints'].items():
            native = Path(checkpoint['md_resume_output_dir'])
            relative = native.relative_to(remote_root).as_posix()
            local = output
            local.mkdir(parents=True, exist_ok=True)
            checkpoint_path = checkpoint['receipt']['checkpoint_path']
            # Reuse canonical relative-path containment before selected transport.
            _safe_result_path(local / relative, checkpoint_path)
            selected = [relative + '/' + checkpoint_path, relative + '/md-checkpoint-receipt.json']
            await rsync_selected_from_remote(connection, str(remote_root), local, selected,
                max_file_bytes=max(checkpoint['receipt']['bytes'], checkpoint['receipt_bytes']), timeout=300)
            checkpoint['local_output_dir'] = str(local / relative)
        await ingest_component_projection(job, str(output), session, expected_context=expected)
        if not await _publish_remote_transition(session, job,
                {'remote_state':'paused', 'status':'paused', 'queue_status':'paused', 'paused':True}, release_lease=True):
            raise RemoteExecutionError('MD pause current attempt changed during checkpoint return')
    return observed


async def _reacquire_remote_claim(session, job, target, resources):
    """Continue through the scheduler's target-scoped VRAM admission owner.

    The existing continuation Job CAS commits this claim and the operation
    together; capacity refusal rolls back without disturbing any sibling.
    """
    from services.gpu_orchestrator import _reserve_remote_capacity, estimate_vram
    indices = list(resources.get("gpu_ids") or [])
    estimate = int(job.vram_estimate_mb or 0)
    if indices and not estimate:
        estimate = estimate_vram(job.model_id or "default", job.sequence_length or 300, job.params or {})
    assignment = await _reserve_remote_capacity(session, job, target,
        vram_estimate_mb=estimate if indices else 0, gpu_ids=indices)
    if assignment is None:
        await session.rollback()
        raise RemoteExecutionError("Continuation target GPU reservations leave insufficient VRAM capacity")
    return {**((job.provenance or {}).get("remote_execution_assignment") or {}),
            **assignment, "resources": resources, "released_at": None}


async def resume_md_production(session: AsyncSession, job: Job, *, operation_id: str,
                               checkpoints: dict) -> dict:
    """Reacquire the original root reservation, never queue projected replicas."""
    if job.execution_target_id:
        with _controller_attempt_guard(str(job.id)) as owned:
            if not owned:
                raise RemoteExecutionError('Remote attempt controller is busy; retry MD resume')
            await session.refresh(job)
            return await _resume_md_production_unlocked(
                session, job, operation_id=operation_id, checkpoints=checkpoints
            )
    return await _resume_md_production_unlocked(
        session, job, operation_id=operation_id, checkpoints=checkpoints
    )


async def _resume_md_production_unlocked(session: AsyncSession, job: Job, *, operation_id: str,
                                         checkpoints: dict) -> dict:
    provenance = dict(job.provenance or {})
    pause = provenance.get('md_production_pause') or {}
    observation = pause.get('observation') or {}
    if not operation_id or not pause.get('operation_id'):
        raise RemoteExecutionError('MD continuation lacks its committed production pause')
    # Native paths remain worker-owned. The API supplies only the newly committed
    # segment identity; copied controller artifact paths must never replace them.
    native = {identity: {key:value for key,value in checkpoint.items() if key != 'local_output_dir'}
              for identity,checkpoint in observation.get('md_checkpoints', {}).items()}
    if set(native) != set(checkpoints):
        raise RemoteExecutionError('MD continuation segment coverage conflicts')
    for identity, segment in checkpoints.items():
        if set(segment) != {'md_resume_segment_id'} or not segment['md_resume_segment_id']:
            raise RemoteExecutionError('MD continuation requires exact segment identity only')
        native[identity].update(segment)
    prior = provenance.get('component_md_resume')
    if prior and prior['operation_id'] == operation_id:
        if prior['checkpoints'] != native or prior['pause_operation_id'] != pause['operation_id']:
            raise RemoteExecutionError('MD continuation operation conflicts')
        intent = dict(prior)
    else:
        if job.status != 'paused' or not job.paused:
            raise RemoteExecutionError('MD continuation requires its paused root')
        intent = dict(kind='md_production', operation_id=operation_id,
            pause_operation_id=pause['operation_id'], checkpoints=native,
            continuation_lease_id=uuid.uuid4().hex, state='requested')
    if not job.execution_target_id:
        from scripts.lib.component_adapter import runtime_from_environment
        path = Path(provenance['component_context_path'])
        runtime = runtime_from_environment(path)
        if runtime.root_job_id != str(job.id) or runtime.target_id != 'local':
            raise RemoteExecutionError('MD continuation retained root conflicts')
        intent['attempt_id'] = runtime.attempt_id
        if prior and prior['operation_id'] == operation_id:
            return dict(state=intent['state'], operation_id=operation_id)
        gpu = runtime.context['resources'].get('gpu_id')
        if not await _publish_remote_transition(session, job, {
                'provenance':dict(provenance, component_md_resume=dict(intent,state='queued')),
                'status':'queued', 'queue_status':'queued', 'paused':False, 'pinned_gpu':gpu,
                'assigned_gpu':None, 'nextflow_run_id':None, 'started_at':None, 'completed_at':None,
                'params':release_scheduler_gpu_assignment(job.params)}, require_lease=False):
            raise RemoteExecutionError('MD continuation changed before scheduler admission')
        return dict(state='queued', operation_id=operation_id)
    from .targets import get_ready_target, admit_target_resources
    target = await get_ready_target(session, str(job.execution_target_id))
    connection, attempt_dir = _connection_for_attempt(target, job)
    receipt = dict(provenance['remote_execution_receipt'])
    context = receipt['component_context_identity']
    if (context['root_job_id'] != str(job.id) or context['attempt_id'] != str(job.remote_attempt_id)
            or context['target_id'] != job.execution_target_id
            or receipt.get('source_revision') != job.execution_source_revision
            or receipt.get('source_tree') != job.execution_source_tree
            or receipt.get('execution_envelope_sha256') != job.execution_bundle_sha256):
        raise RemoteExecutionError('MD continuation remote source/attempt conflicts')
    if not prior or prior['operation_id'] != operation_id:
        resources = provenance['remote_execution_assignment']['resources']
        admission = await admit_target_resources(target, required_cpus=resources['required']['cpus'],
            required_memory_bytes=resources['required']['memory_bytes'], required_scratch_bytes=0,
            gpu_ids=resources['gpu_ids'], minimum_gpu_memory_mb=resources.get('minimum_gpu_memory_mb',0))
        if admission['devices'] != resources.get('admission',{}).get('devices'):
            raise RemoteExecutionError('MD continuation physical devices changed')
        assignment = await _reacquire_remote_claim(session, job, target, resources)
        receipt['claim_lease_id'] = assignment['lease_id']
        intent.update(attempt_id=str(job.remote_attempt_id), resources=dict(resources,admission=admission))
        provenance.update(component_md_resume=intent, remote_execution_receipt=receipt,
                          remote_execution_assignment=assignment)
        if not await _publish_remote_transition(session, job,
                {'provenance':provenance,'status':'running','queue_status':'running','paused':False,
                 'remote_state':'md_resume_requested','completed_at':None}, require_lease=False):
            raise RemoteExecutionError('MD continuation root changed during reservation')
    await session.commit()
    args = ['--attempt-id',str(job.remote_attempt_id),'--expected-boot-id',receipt['boot_id'],
        '--lease-id',context['lease_id'],'--operation-id',operation_id,
        '--pause-operation-id',intent['pause_operation_id'],'--continuation-lease-id',intent['continuation_lease_id'],
        '--resources-json',json.dumps(intent['resources'],sort_keys=True),
        '--checkpoints-json',json.dumps(intent['checkpoints'],sort_keys=True)]
    try:
        await _verify_remote_runner(connection,target)
        response = await run_remote(connection,_worker_argv(connection,'md-resume',attempt_dir,*args),timeout=180)
        state = json.loads(response.stdout)
        edge = state.get('continuation_edge') or {}
        if (edge.get('operation_id') != operation_id or edge.get('continuation_lease_id') != intent['continuation_lease_id']
                or edge.get('md_resume') != intent['checkpoints']):
            raise RemoteExecutionError('MD worker continuation response conflicts')
        observed = await remote_status(
            session,
            job,
            include_activity=False,
            expected_generation=state['generation'],
            expected_continuation_lease_id=intent['continuation_lease_id'],
        )
        if (observed.generation != state['generation'] or observed.continuation_lease_id != intent['continuation_lease_id']
                or observed.plan_sha256 != edge['plan_sha256']):
            raise RemoteExecutionError('MD worker continuation outer owner remains unresolved')
        receipt.update(generation=state['generation'],plan_sha256=edge['plan_sha256'],
            continuation_lease_id=intent['continuation_lease_id'],native_output_directory=edge['parent_snapshot']['output_dir'])
        await _publish_remote_transition(session,job, {'remote_state':'running',
            'provenance':dict(job.provenance or {},component_md_resume=dict(intent,state='accepted'),remote_execution_receipt=receipt)})
        return dict(state='continuing',operation_id=operation_id)
    except Exception:
        await _publish_remote_transition(session,job,{'remote_state':'md_resume_uncertain'})
        raise


def _completed_optional_md_retry(job, component_id):
    """Read requiredness from the retained request, never from the retry caller."""
    from component_runtime import ComponentRequest
    provenance = job.provenance or {}
    if not job.execution_target_id:
        from scripts.lib.component_adapter import runtime_from_environment
        runtime = runtime_from_environment(Path(provenance['component_context_path']))
        if runtime.root_job_id != str(job.id) or runtime.target_id != 'local':
            raise RemoteExecutionError('Retry retained root/target conflicts')
        request = runtime.request(component_id)
    else:
        root = Path(job.child_output_dir or job.output_dir).expanduser().resolve()
        path = root / '.bms-components.json'
        if path.is_symlink() or not path.is_file():
            raise RemoteExecutionError('Retry retained component publication is unavailable')
        publication = json.loads(path.read_bytes())
        receipt = provenance.get('remote_execution_receipt') or {}
        expected = receipt.get('component_context_identity') or provenance.get('assignment_context') or {}
        for key in ('root_job_id', 'attempt_id', 'target_id', 'lease_id', 'source_identity', 'plan_sha256'):
            if key not in expected or publication.get(key) != expected[key]:
                raise RemoteExecutionError('Retry retained component attempt conflicts')
        if (publication.get('schema_name') != 'bms.component-projection.v1'
                or publication.get('generation') != receipt.get('generation', 0)
                or publication.get('current_plan_sha256') != receipt.get('plan_sha256', expected['plan_sha256'])):
            raise RemoteExecutionError('Retry retained component generation conflicts')
        rows = [row for row in [*publication.get('components', []), *publication.get('unprojected_components', [])]
                if row['component_id'] == component_id]
        if len(rows) != 1:
            raise RemoteExecutionError('Retry retained component request is unavailable')
        request = ComponentRequest.capture(**rows[0]['request'])
    if request.component_id != component_id or request.parent_job_id != str(job.id):
        raise RemoteExecutionError('Retry retained component identity conflicts')
    return request.optional_md_analysis


async def retry_component_execution(session: AsyncSession, job: Job, *, component_id: str,
                                    operation_id: str, actor: str, failure_code: str) -> dict:
    """Explicit native retry outbox; one original root, target and durable edge."""
    if not all(isinstance(value, str) and value.strip() for value in
               (component_id, operation_id, actor, failure_code)):
        raise RemoteExecutionError('Component retry requires immutable operation identity')
    with _controller_attempt_guard(str(job.id)) as owned:
        if not owned:
            raise RemoteExecutionError('Component attempt controller is busy; replay the same operation')
        await session.refresh(job)
        child = await session.get(Job, component_id)
        if child is not None:
            if child.parent_job_id != str(job.id) or child.execution_target_id != job.execution_target_id:
                raise RemoteExecutionError('Retry child does not belong to this retained target/root')
            component_id = (child.provenance or {}).get('component_id') or component_id
        intent = dict(component_id=component_id, operation_id=operation_id,
                      actor=actor, failure_code=failure_code)
        provenance = dict(job.provenance or {})
        previous = provenance.get('component_retry') or {}
        history = dict(provenance.get('component_retry_history') or {})
        saved = previous if previous.get('operation_id') == operation_id else history.get(operation_id)
        if saved and any(saved.get(key) != value for key, value in intent.items()):
            raise RemoteExecutionError('Immutable component retry operation conflicts')
        completed_optional = (job.status == 'completed' and not saved
                              and _completed_optional_md_retry(job, component_id))
        if saved:
            intent = dict(saved)
        elif previous:
            if (job.status != 'failed' and not completed_optional) or previous.get('state') not in {'accepted', 'queued'}:
                raise RemoteExecutionError('Another component retry is still pending')
            history[previous['operation_id']] = previous
        if provenance.get('component_checkpoint_resume'):
            raise RemoteExecutionError('A pending review continuation cannot be bypassed by retry')
        if not job.execution_target_id:
            return await _queue_local_component_retry(session, job, intent, history, saved)
        if not saved:
            if job.status != 'failed' and not completed_optional:
                raise RemoteExecutionError('Component retry requires a failed root or retained optional MD analysis')
            receipt = provenance.get('remote_execution_receipt') or {}
            context = receipt.get('component_context_identity') or provenance.get('assignment_context') or {}
            if (context.get('root_job_id') != str(job.id)
                    or context.get('attempt_id') != job.remote_attempt_id
                    or context.get('target_id') != job.execution_target_id
                    or context.get('source_identity') != {'revision': job.execution_source_revision,
                                                         'tree': job.execution_source_tree}
                    or not context.get('lease_id') or not receipt.get('boot_id')):
                raise RemoteExecutionError('Original remote component context/lease/source is unavailable')
            intent.update(attempt_id=str(job.remote_attempt_id), original_lease_id=context['lease_id'],
                boot_id=receipt['boot_id'], predecessor_generation=receipt.get('generation', 0),
                continuation_lease_id=uuid.uuid4().hex, state='pending')
            if not await _publish_remote_transition(session, job, {'provenance': dict(provenance,
                    component_retry=intent, component_retry_history=history)}, require_lease=False):
                raise RemoteExecutionError('Component retry intent changed before control')
        return await _retry_remote_component_owned(session, job, intent)


async def _queue_local_component_retry(session, job, intent, history, saved):
    import sys
    from paths import get_code_root
    code_root = str(get_code_root())
    if code_root not in sys.path:
        sys.path.insert(0, code_root)
    from scripts.lib.component_adapter import runtime_from_environment
    from scripts.bms_md.spawn_replicas import prepare_replica_retry
    from scripts.bms_md.spawn_analysis import prepare_analysis_retry

    provenance = dict(job.provenance or {})
    path = Path(str(provenance.get('component_context_path') or ''))
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise RemoteExecutionError('Local retry requires its retained context.json')
    context = json.loads(path.read_bytes())
    from component_runtime import SourceIdentity
    from dataclasses import asdict
    if (context.get('source_identity') != asdict(SourceIdentity.from_checkout(Path(code_root)))
            or not Path(context['ledger_path']).is_file() or context['root_job_id'] != str(job.id)
            or context['target_id'] != 'local'):
        raise RemoteExecutionError('Local retry ledger/root/target conflicts')
    runtime = runtime_from_environment(str(path))
    prior = runtime.retry_status(intent['operation_id'])
    if prior is not None:
        if (not saved or prior['component_id'] != intent['component_id']
                or prior['actor'] != intent['actor'] or prior['attempt_id'] != context['attempt_id']
                or prior['continuation_lease_id'] != intent['continuation_lease_id']):
            raise RemoteExecutionError('Local retry replay ownership conflicts')
        return prior
    if saved:
        if intent.get('attempt_id') != context['attempt_id']:
            raise RemoteExecutionError('Local retry pending attempt conflicts')
        return dict(child_job_id=intent['child_job_id'], attempt_id=intent['attempt_id'],
                    target_id='local', state='queued', operation_id=intent['operation_id'])
    state = runtime.root_state() or {}
    optional = runtime.request(intent['component_id']).optional_md_analysis
    if (not (job.status == 'failed' or (job.status == 'completed' and optional))
            or not (state.get('state') == 'failed' or (state.get('state') == 'completed' and optional))
            or not state.get('quiescent')
            or state.get('boot_id') != Path('/proc/sys/kernel/random/boot_id').read_text().strip()):
        raise RemoteExecutionError('Local retry requires same-boot quiescent failed root or completed optional MD analysis')
    prepare_retry = (prepare_analysis_retry if runtime.request(intent['component_id']).stage == 'md_analysis'
                     else prepare_replica_retry)
    replacement, _ = prepare_retry(runtime, component_id=intent['component_id'],
        operation_id=intent['operation_id'], failure_code=intent['failure_code'])
    gpu = runtime.context['resources'].get('gpu_id')
    if type(gpu) is not int or gpu < 0:
        raise RemoteExecutionError('Local MD retry has no retained physical GPU assignment')
    intent.update(attempt_id=context['attempt_id'], continuation_lease_id=uuid.uuid4().hex,
                  predecessor_run_id=job.nextflow_run_id,
                  child_job_id=replacement.component_id, state='queued')
    # No ledger authorization here: normal scheduler readmission sets running and
    # reacquires this GPU before _compile_local_component_retry authorizes it.
    if not await _publish_remote_transition(session, job, {
            'provenance': dict(provenance, component_retry=intent, component_retry_history=history),
            'status': 'queued', 'queue_status': 'queued', 'paused': False,
            'awaiting_input': False, 'awaiting_stage': None, 'awaiting_payload': {},
            'pinned_gpu': gpu, 'assigned_gpu': None, 'nextflow_run_id': None, 'started_at': None,
            'params': release_scheduler_gpu_assignment(job.params),
            'completed_at': None, 'error_message': None,
        }, require_lease=False):
        raise RemoteExecutionError('Local component retry changed before scheduler admission')
    return dict(child_job_id=replacement.component_id, attempt_id=context['attempt_id'],
                target_id='local', state='queued', operation_id=intent['operation_id'])


async def _observe_component_retry(session, job, intent):
    receipt = (job.provenance or {}).get('remote_execution_receipt') or {}
    context = receipt.get('component_context_identity') or (job.provenance or {}).get('assignment_context') or {}
    if (intent['attempt_id'] != str(job.remote_attempt_id)
            or receipt.get('source_revision') != job.execution_source_revision
            or receipt.get('source_tree') != job.execution_source_tree
            or receipt.get('execution_envelope_sha256') != job.execution_bundle_sha256
            or context.get('root_job_id') != str(job.id)
            or context.get('target_id') != job.execution_target_id
            or context.get('attempt_id') != intent['attempt_id']
            or context.get('lease_id') != intent['original_lease_id']
            or receipt.get('boot_id') != intent['boot_id']):
        raise RemoteExecutionError('Retry belongs to another remote source/attempt/lease')
    target = await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
    if target is None:
        raise RemoteExecutionError('Retained retry target is missing')
    connection, attempt_dir = _connection_for_attempt(target, job)
    await session.commit()
    await _verify_remote_runner(connection, target)
    args = ['--attempt-id', intent['attempt_id'], '--expected-boot-id', intent['boot_id'],
        '--lease-id', intent['original_lease_id'], '--component-id', intent['component_id'],
        '--operation-id', intent['operation_id'], '--actor', intent['actor']]
    response = await run_remote(connection,
        _worker_argv(connection, 'component-retry-status', attempt_dir, *args), timeout=60)
    payload = json.loads(response.stdout)
    status = RemoteAttemptStatus.model_validate(payload['worker_status'])
    if (status.job_id != str(job.id) or status.attempt_id != intent['attempt_id']
            or status.boot_id != intent['boot_id']):
        raise RemoteExecutionError('Remote retry observation identity conflicts')
    edge = payload['retry']
    if edge is not None:
        if any(edge.get(key) != intent[key] for key in
               ('component_id', 'operation_id', 'actor', 'attempt_id', 'continuation_lease_id')):
            raise RemoteExecutionError('Remote durable retry operation conflicts')
        if (edge.get('target_id') != str(job.execution_target_id)
                or edge.get('generation') != intent['predecessor_generation'] + 1):
            raise RemoteExecutionError('Remote durable retry target/generation conflicts')
    return target, connection, attempt_dir, args, edge, status


async def _accept_component_retry(session, job, intent, edge, status):
    # A ledger edge can precede the status/launch claim. Observation alone never
    # launches it or interprets the former generation's terminal status as new.
    if (status.generation != edge['generation']
            or status.continuation_lease_id != edge['continuation_lease_id']):
        return False
    if (status.plan_sha256 != edge['plan_sha256']
            or status.native_output_directory != edge['parent_snapshot']['output_dir']):
        raise RemoteExecutionError('Retry current native plan/output differs from durable edge')
    if (job.status != 'running' or job.queue_status not in {'running', 'cancelling'}
            or job.remote_state not in {'component_retry_requested', 'component_retry_uncertain'}):
        return False
    provenance = dict(job.provenance or {})
    if (provenance.get('component_retry') or {}).get('operation_id') != intent['operation_id']:
        return False  # An historical operation read must never rewind the root.
    receipt = dict(provenance.get('remote_execution_receipt') or {})
    receipt.update(generation=edge['generation'], plan_sha256=edge['plan_sha256'],
        native_output_directory=status.native_output_directory,
        continuation_lease_id=edge['continuation_lease_id'])
    for key in ('terminal_status', 'result_manifest_sha256', 'received_manifest_sha256',
                'published_output_dir', 'completed_at', 'exit_code'):
        receipt.pop(key, None)
    provenance.update(remote_execution_receipt=receipt,
        component_retry=dict(intent, state='accepted', child_job_id=edge['child_job_id']))
    accepted = await _publish_remote_transition(session, job, {
        'provenance': provenance, 'remote_state': 'cancelling' if job.queue_status == 'cancelling' else 'running',
        'status': 'running', 'queue_status': job.queue_status, 'completed_at': None, 'error_message': None,
        'awaiting_input': False, 'awaiting_stage': None, 'awaiting_payload': {},
    })
    if not accepted:
        raise RemoteExecutionError('Retry publication lost its current attempt/lease fence')
    return True


async def _retry_remote_component_owned(session, job, intent: dict[str, Any]):
    job_id = str(job.id)
    target, connection, attempt_dir, args, edge, status = await _observe_component_retry(session, job, intent)
    if edge is not None:
        if intent.get('state') == 'accepted':
            return edge  # Pure replay must not reopen terminal/imported science.
        if await _accept_component_retry(session, job, intent, edge, status):
            return edge
        if (job.provenance or {}).get('component_retry', {}).get('operation_id') != intent['operation_id']:
            return edge
    if edge is None and intent.get('state') not in {'requested', 'uncertain'}:
        receipt = (job.provenance or {}).get('remote_execution_receipt') or {}
        optional = status.state == 'succeeded' and _completed_optional_md_retry(job, intent['component_id'])
        if ((status.state != 'failed' and not optional) or not status.quiescent
                or status.generation != intent['predecessor_generation']
                or status.continuation_lease_id != receipt.get('continuation_lease_id')):
            raise RemoteExecutionError('Retry predecessor is not an owned quiescent eligible generation')
        from .targets import admit_target_resources
        target = await get_ready_target(session, str(job.execution_target_id))
        connection, attempt_dir = _connection_for_attempt(target, job)
        resources = dict((job.provenance or {}).get('remote_execution_assignment', {}).get('resources') or {})
        required = resources['required']
        admission = await admit_target_resources(target, required_cpus=required['cpus'],
            required_memory_bytes=required['memory_bytes'], required_scratch_bytes=required.get('scratch_bytes', 0),
            gpu_ids=resources['gpu_ids'], minimum_gpu_memory_mb=resources.get('minimum_gpu_memory_mb', 0))
        if admission['devices'] != resources.get('admission', {}).get('devices'):
            raise RemoteExecutionError('Retry physical target devices changed')
        resources['admission'] = admission
        assignment = await _reacquire_remote_claim(session, job, target, resources)
        intent = dict(intent, state='requested', resources=resources)
        provenance = dict(job.provenance or {})
        receipt = dict(provenance.get('remote_execution_receipt') or {},
            claim_lease_id=assignment['lease_id'], continuation_lease_id=intent['continuation_lease_id'],
            generation=intent['predecessor_generation'] + 1)
        provenance.update(component_retry=intent, remote_execution_receipt=receipt,
                          remote_execution_assignment=assignment)
        if not await _publish_remote_transition(session, job, {
                'provenance': provenance, 'status': 'running', 'queue_status': 'running',
                'remote_state': 'component_retry_requested', 'completed_at': None,
                'awaiting_input': False, 'awaiting_stage': None, 'awaiting_payload': {},
            }, require_lease=False):
            raise RemoteExecutionError('Retry ownership changed during resource reacquisition')
    else:
        # Explicit retry of the SAME operation (not an automatic science retry).
        # Even an absent edge may have a delayed command: reuse its issued lease
        # and resources; the worker's durable operation/start claim fences spawn.
        if job.status != 'running' or job.queue_status != 'running':
            raise RemoteExecutionError('Retry control no longer owns a runnable root')
        resources = edge['resources'] if edge is not None else intent['resources']
        if not await _publish_remote_transition(session, job, {'remote_state': 'component_retry_requested'}):
            raise RemoteExecutionError('Retry continuation lease is no longer owned')
    try:
        response = await run_remote(connection, _worker_argv(connection, 'component-retry', attempt_dir,
            *args, '--failure-code', intent['failure_code'],
            '--continuation-lease-id', intent['continuation_lease_id'],
            '--resource-admission-json', json.dumps(resources, sort_keys=True, separators=(',', ':'))), timeout=60)
        payload = json.loads(response.stdout)
        # Read the worker's durable edge again through the same identity checks;
        # never treat a transport response alone as replacement authorization.
        _, _, _, _, edge, status = await _observe_component_retry(session, job, intent)
        if edge is None or payload.get('child_job_id') != edge['child_job_id']:
            raise RemoteExecutionError('Retry did not return its durable replacement')
        if not await _accept_component_retry(session, job, intent, edge, status):
            raise RemoteExecutionError('Retry generation handoff is still unresolved')
        return edge
    except (RemoteTransportError, RemoteExecutionError, ValueError, KeyError) as exc:
        await session.rollback()
        current = await session.get(Job, job_id, populate_existing=True)
        if (current is not None and current.remote_attempt_id == intent['attempt_id']
                and current.status == 'running' and current.queue_status == 'running'
                and current.remote_state in {'component_retry_requested', 'component_retry_uncertain'}
                and (current.provenance or {}).get('component_retry', {}).get('operation_id') == intent['operation_id']):
            provenance = dict(current.provenance or {}, component_retry=dict(intent, state='uncertain'))
            await _publish_remote_transition(session, current, {
                'provenance': provenance, 'remote_state': 'component_retry_uncertain'})
        raise RemoteExecutionError('Retry start is unresolved; original lease retained: ' + str(exc)) from exc


# The orchestrator's periodic status check holds the per-job controller lock while it reads the worker (up to its
# 30 s transport timeout). A Continue that lands in that window waits for it instead of being refused at once.
CHECKPOINT_RESUME_LOCK_WAIT_SECONDS = 40.0


async def request_remote_checkpoint_resume(session: AsyncSession, job: Job, checkpoint: dict, decision: dict) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + CHECKPOINT_RESUME_LOCK_WAIT_SECONDS
    while True:
        with _controller_attempt_guard(str(job.id)) as owned:
            if owned:
                # The lock holder (reconcile) may have rewritten the job while we waited; the owned path's
                # compare-and-swap must see the current row, not the snapshot the request loaded earlier.
                await session.refresh(job)
                from .targets import ExecutionTargetError
                try:
                    return await _request_remote_checkpoint_resume_owned(session, job, checkpoint, decision)
                except ExecutionTargetError as exc:
                    await session.rollback()
                    raise RemoteExecutionError(str(exc)) from exc
        if loop.time() >= deadline:
            raise RemoteExecutionError('Checkpoint controller operation is already active')
        await asyncio.sleep(0.25)


async def _request_remote_checkpoint_resume_owned(session: AsyncSession, job: Job, checkpoint: dict, decision: dict) -> dict:
    """Commit the explicit operation before transport; acceptance owns generation."""
    checkpoint_history = job.decision_history
    if any((entry.get('checkpoint_successor') or {}).get('checkpoint_sha256') == checkpoint.get('checkpoint_sha256')
           for entry in checkpoint_history or []):
        raise RemoteExecutionError('Checkpoint already continued as a successor')
    if (job.provenance or {}).get('remote_checkpoint_operation', {}).get('state') in {'requested', 'uncertain'}:
        raise RemoteExecutionError('Checkpoint decision is unresolved; reconcile the original operation')
    if not job.awaiting_input or job.status != 'awaiting_input' or job.queue_status == 'cancelling':
        raise RemoteExecutionError('Checkpoint review is not awaiting an explicit decision')
    from .targets import get_ready_target
    import uuid
    target = await get_ready_target(session, str(job.execution_target_id))
    connection, attempt_dir = _connection_for_attempt(target, job)
    receipt = dict((job.provenance or {}).get("remote_execution_receipt") or {})
    context = receipt.get('component_context_identity') or (job.provenance or {}).get('assignment_context') or {}
    if (not receipt.get("boot_id") or checkpoint.get("attempt_id") != job.remote_attempt_id
            or checkpoint.get("target_id") != job.execution_target_id or not checkpoint.get("lease_id")
            or context.get('lease_id') != checkpoint['lease_id']
            or context.get('attempt_id') != str(job.remote_attempt_id)
            or context.get('target_id') != str(job.execution_target_id)
            or context.get('root_job_id') != str(job.id)
            or receipt.get('source_revision') != job.execution_source_revision
            or receipt.get('source_tree') != job.execution_source_tree
            or receipt.get('execution_envelope_sha256') != job.execution_bundle_sha256):
        raise RemoteExecutionError("Checkpoint attempt/boot/lease identity is incomplete")
    from .targets import admit_target_resources
    resources = (job.provenance or {}).get('remote_execution_assignment', {}).get('resources') or {}
    # The worker compiles the actual edge. Request a fresh capacity observation,
    # not admission against an obsolete predecessor's CPU/RAM/scratch budget.
    admission = await admit_target_resources(target, required_cpus=1,
        required_memory_bytes=1, required_scratch_bytes=0, gpu_ids=resources['gpu_ids'], minimum_gpu_memory_mb=resources.get('minimum_gpu_memory_mb', 0))
    if admission['devices'] != resources.get('admission', {}).get('devices'):
        raise RemoteExecutionError('Checkpoint physical target devices changed')
    continuation_lease = uuid.uuid4().hex
    assignment = await _reacquire_remote_claim(session, job, target, resources)
    provenance = dict(job.provenance or {})
    binding = dict(operation_id=uuid.uuid4().hex, attempt_id=str(job.remote_attempt_id),
        boot_id=receipt['boot_id'], original_lease_id=checkpoint['lease_id'],
        checkpoint_id=checkpoint['checkpoint_id'], checkpoint_sha256=checkpoint['checkpoint_sha256'],
        decision=decision, continuation_lease_id=continuation_lease, resource_admission=admission)
    provenance['remote_checkpoint_operation'] = dict(binding=binding, state='requested',
        predecessor_receipt=dict(receipt), checkpoint=checkpoint)
    receipt.update(claim_lease_id=assignment["lease_id"])
    provenance["remote_execution_assignment"] = assignment
    provenance["remote_execution_receipt"] = receipt
    # Target claim above and full existing job/source/attempt CAS below commit
    # together. Its prior lease epoch no longer applies to this fresh lease.
    if not await _publish_remote_transition(session, job, {
        "status": "running", "queue_status": "running", "remote_state": "checkpoint_resume_requested",
        "awaiting_input": False, "provenance": provenance,
    }, require_lease=False, checkpoint_history=checkpoint_history):
        raise RemoteExecutionError("Checkpoint owner changed during resource reacquisition")
    await _recover_remote_checkpoint(session, job)
    intent = (job.provenance or {}).get('remote_checkpoint_operation') or {}
    if intent.get('state') == 'rejected':
        raise RemoteExecutionError('Checkpoint continuation rejected: ' + intent['error'])
    return dict(job_id=str(job.id), checkpoint_id=checkpoint["checkpoint_id"],
                execution_target_id=str(job.execution_target_id),
                state='continuing' if intent.get('state') == 'accepted' else 'pending')


async def _recover_remote_checkpoint(session: AsyncSession, job: Job) -> bool:
    """Observe/replay ONLY the already committed explicit operation, before status CAS."""
    if job.status != 'running' or job.queue_status not in {'running', 'cancelling'}:
        return False
    intent = (job.provenance or {}).get('remote_checkpoint_operation') or {}
    binding = intent.get('binding') or {}
    receipt = dict((job.provenance or {}).get('remote_execution_receipt') or {})
    context = receipt.get('component_context_identity') or (job.provenance or {}).get('assignment_context') or {}
    if (binding.get('attempt_id') != str(job.remote_attempt_id)
            or binding.get('boot_id') != receipt.get('boot_id')
            or context.get('lease_id') != binding.get('original_lease_id')
            or context.get('target_id') != str(job.execution_target_id)
            or context.get('root_job_id') != str(job.id)
            or context.get('attempt_id') != str(job.remote_attempt_id)
            or receipt.get('source_revision') != job.execution_source_revision
            or receipt.get('source_tree') != job.execution_source_tree
            or receipt.get('execution_envelope_sha256') != job.execution_bundle_sha256):
        raise RemoteExecutionError('Checkpoint operation source/attempt/lease binding conflicts')
    if not await _publish_remote_transition(session, job, {'remote_state': job.remote_state}):
        return False
    target = await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
    connection, attempt_dir = _connection_for_attempt(target, job)
    await session.commit()
    args = ['--attempt-id', binding['attempt_id'], '--expected-boot-id', binding['boot_id'],
        '--lease-id', binding['original_lease_id'], '--checkpoint-id', binding['checkpoint_id'],
        '--checkpoint-sha256', binding['checkpoint_sha256'], '--operation-id', binding['operation_id'],
        '--decision-json', json.dumps(binding['decision'], sort_keys=True),
        '--continuation-lease-id', binding['continuation_lease_id'],
        '--resource-admission-json', json.dumps(binding['resource_admission'], sort_keys=True)]
    try:
        if job.queue_status == 'cancelling':
            await cancel_remote_job(job, guard_owned=True)
        response = await run_remote(connection, _worker_argv(connection, 'checkpoint-status', attempt_dir, *args), timeout=60)
        payload = json.loads(response.stdout)
        operation, observed = payload['operation'], RemoteAttemptStatus.model_validate(payload['worker_status'])
        if (observed.job_id != str(job.id) or observed.attempt_id != binding['attempt_id']
                or observed.boot_id != binding['boot_id']
                or (operation is not None and operation.get('binding') != binding)):
            raise RemoteExecutionError('Checkpoint operation observation conflicts')
        if job.queue_status == 'cancelling':
            if observed.state in TERMINAL_REMOTE_STATES and observed.quiescent:
                return await _finish_remote_cancellation(session, job, observed)
            return False
        if operation is None or (operation['state'] == 'accepted' and
                (observed.generation != operation['generation'] or observed.state == 'prepared')):
            # CAS again after observation: cancellation or a successor forbids replay.
            if not await _publish_remote_transition(session, job, {'remote_state': job.remote_state}):
                return False
            response = await run_remote(connection, _worker_argv(connection, 'checkpoint-resume', attempt_dir, *args), timeout=60)
            payload = json.loads(response.stdout)
            operation, observed = payload['operation'], RemoteAttemptStatus.model_validate(payload['worker_status'])
            if (operation is None or operation.get('binding') != binding
                    or observed.job_id != str(job.id) or observed.attempt_id != binding['attempt_id']
                    or observed.boot_id != binding['boot_id']):
                raise RemoteExecutionError('Checkpoint continuation receipt identity mismatch')
        provenance = dict(job.provenance or {})
        if operation['state'] == 'rejected':
            predecessor = intent['predecessor_receipt']
            if (observed.state != 'awaiting_input' or not observed.quiescent
                    or observed.generation != predecessor.get('generation', 0)
                    or observed.continuation_lease_id != predecessor.get('continuation_lease_id')
                    or intent['checkpoint'] not in observed.checkpoints):
                raise RemoteExecutionError('Checkpoint rejection lacks quiescent predecessor proof')
            provenance.update(remote_execution_receipt=dict(predecessor),
                remote_checkpoint_operation=dict(intent, state='rejected', error=operation['error']))
            return await _publish_remote_transition(session, job, {'provenance': provenance,
                'status': 'awaiting_input', 'queue_status': 'completed', 'remote_state': 'awaiting_input',
                'awaiting_input': True}, release_lease=True)
        edge = operation['edge']
        if (operation['generation'] != intent['predecessor_receipt'].get('generation', 0) + 1
                or observed.generation != operation['generation']
                or observed.continuation_lease_id != binding['continuation_lease_id']
                or observed.plan_sha256 != edge['plan_sha256']
                or observed.native_output_directory != edge['parent_snapshot']['output_dir']):
            raise RemoteExecutionError('Checkpoint accepted generation binding conflicts')
        if observed.state == 'prepared':
            return False  # Keep the replay lane until a supervisor owns the generation.
        receipt.update(generation=observed.generation, continuation_lease_id=observed.continuation_lease_id,
            plan_sha256=observed.plan_sha256, native_output_directory=observed.native_output_directory)
        provenance.update(remote_execution_receipt=receipt, remote_checkpoint_operation=dict(intent, state='accepted'))
        return await _publish_remote_transition(session, job, {'remote_state': 'running',
            'provenance': provenance, 'awaiting_input': False, 'awaiting_stage': None, 'awaiting_payload': {}})
    except (RemoteTransportError, RemoteExecutionError, ValueError, KeyError) as exc:
        # Publish against the original snapshot, never a refreshed successor.
        await _publish_remote_transition(session, job, {'remote_state': 'checkpoint_resume_uncertain'})
        raise RemoteExecutionError('Checkpoint start is unresolved; original lease retained: ' + str(exc)) from exc


async def retrieve_remote_checkpoint_review(session: AsyncSession, job: Job, checkpoint: dict) -> Path:
    """Explicit selected-file transfer only; no terminal result import or release."""
    import tempfile
    from component_runtime import ResultReference
    refs = [ResultReference(**item) for item in checkpoint['artifacts']]
    optional = [ref for ref in refs if ref.schema == 'bms.stage-review.validator-scores.v1']
    required = [ref for ref in refs if ref.schema != 'bms.stage-review.validator-scores.v1']
    if not required or sum(ref.size_bytes for ref in required) > 64 * 1024 * 1024:
        raise RemoteExecutionError('Declared review set is empty or exceeds the bounded 64 MiB review transfer')
    if sum(ref.size_bytes for ref in refs) > 64 * 1024 * 1024:
        optional = []  # oversized advisory scores do not prevent stage pickup
    output = Path(job.output_dir)
    if not output.is_absolute():
        output = get_data_root() / output
    review_root = output / '.bms-review-import'
    review_root.mkdir(parents=True, exist_ok=True)
    destination = review_root / checkpoint['checkpoint_sha256']
    if destination.exists():
        if json.loads((destination / 'checkpoint-review.json').read_text()) != checkpoint:
            raise RemoteExecutionError('Retained review checkpoint identity conflicts')
        for ref in required:
            ref.resolve(destination)
        return destination
    observed = await remote_status(session, job)
    if (observed.state != 'awaiting_input' or not observed.quiescent
            or checkpoint not in observed.checkpoints):
        raise RemoteExecutionError('Review checkpoint is no longer the quiescent owned observation')
    target = await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
    connection, attempt_dir = _connection_for_attempt(target, job)
    with tempfile.TemporaryDirectory(prefix='.incoming-', dir=review_root) as temporary:
        incoming = Path(temporary)
        await rsync_selected_from_remote(connection, attempt_dir + '/results', incoming,
            [ref.relative_path for ref in required], max_file_bytes=64 * 1024 * 1024, timeout=300)
        for ref in required:
            ref.resolve(incoming)
        if optional:
            try:
                await rsync_selected_from_remote(connection, attempt_dir + '/results', incoming,
                    [ref.relative_path for ref in optional], max_file_bytes=64 * 1024 * 1024, timeout=300)
            except (RemoteTransportError, OSError, ValueError):
                import logging
                logging.getLogger(__name__).warning('Optional validator score transfer failed for Job %s', job.id, exc_info=True)
        current = await remote_status(session, job)
        if current.attempt_id != observed.attempt_id or current.boot_id != observed.boot_id or checkpoint not in current.checkpoints:
            raise RemoteExecutionError('Checkpoint changed during explicit review transfer')
        # Registration is an immutable native artifact projection, not scientific completion.
        (incoming / 'checkpoint-review.json').write_text(json.dumps(checkpoint, sort_keys=True))
        if destination.exists():
            for ref in required:
                ref.resolve(destination)
        else:
            os.rename(incoming, destination)
    return destination


async def prepare_checkpoint_successor(session: AsyncSession, job: Job, checkpoint: dict,
                                       decision: dict, execution_target_id: str | None,
                                       name_suffix: str = '_continued'):
    """Prepare an ordinary JobCreate from a completed native review boundary.

    This does not move an attempt, acquire a lease, approve a plan, or enqueue.
    The caller submits through create_job, with claim_checkpoint_successor in
    that same transaction. The retained checkpoint is the scientific source.
    """
    from copy import deepcopy
    from types import SimpleNamespace
    from component_runtime import ResultReference, canonical_bytes, digest, durable_write
    from database import Design
    from schemas import JobCreate
    from services.binder_continuation import _native_gate_resume_params, _native_checkpoint_domain_follow_on, _derive_source_stage_payload, _build_selection_manifest_item
    from services.job_requests import _selection_manifest_path
    from services.stage_review import ensure_stage_review_rows

    if (not job.awaiting_input or job.status != 'awaiting_input'
            or job.queue_status == 'cancelling'
            or (job.params or {}).get('cancellation_receipt', {}).get('state') in {'requested', 'completed'}
            or (job.awaiting_payload or {}).get('component_checkpoint') != checkpoint):
        raise RemoteExecutionError('Checkpoint owner changed or was cancelled')
    if execution_target_id is not None:
        from services.remote_execution.targets import target_eligible
        target = await session.get(ExecutionTarget, execution_target_id, populate_existing=True)
        if target is None or not target_eligible(target):
            raise RemoteExecutionError('execution_target_id is not an active ready execution target')
    if set(decision) != {'selected_artifacts'}:
        raise RemoteExecutionError('Checkpoint decision requires only selected_artifacts')
    selected = decision['selected_artifacts']
    if (not isinstance(selected, list) or not selected
            or any(not isinstance(p, str) for p in selected) or len(set(selected)) != len(selected)):
        raise RemoteExecutionError('Explicit nonempty unique review selection required')
    root = (await retrieve_remote_checkpoint_review(session, job, checkpoint) if job.execution_target_id
            else Path(job.output_dir) if Path(job.output_dir).is_absolute() else get_data_root() / job.output_dir)
    refs = {r['relative_path']: ResultReference(**r) for r in checkpoint['artifacts']}
    controls = [r for r in refs.values() if r.schema == 'bms.stage-review.control.v1']
    if len(controls) != 1:
        raise RemoteExecutionError('Native gate control artifact required')
    control = json.loads(controls[0].resolve(root).read_text())
    stage = control['stage']
    if stage != checkpoint['stage'] or stage != job.awaiting_stage:
        raise RemoteExecutionError('Checkpoint stage identity conflicts')
    chosen = []
    for relative in selected:
        ref = refs.get(relative)
        if (ref is None or ref.schema not in {'bms.stage-review.candidate.v1',
                'bms.stage-review.raw.v1', 'bms.stage-review.filtered.v1'}
                or Path(relative).suffix.lower() not in {'.pdb', '.cif'}):
            raise RemoteExecutionError('Selection contains a foreign or nonstructure review artifact')
        ref.resolve(root)
        chosen.append(ref)
    if len({Path(r.relative_path).name for r in chosen}) != len(chosen):
        raise RemoteExecutionError('Selected native candidate filenames collide')
    parent = dict(id=job.id, name=job.name, model_id=job.model_id, mode=job.mode,
                  params=deepcopy(job.params or {}), output_dir=str(root), pinned_gpu=None)
    if control.get('generation') and not control.get('continuation'):
        raise RemoteExecutionError('Retained generation is missing its native continuation authority')
    if control.get('continuation'):
        previous = control['continuation']
        parent.update(model_id=previous['model_id'], mode=previous['mode'], params=deepcopy(previous['native_parameters']))
    binding = dict(source_job_id=job.id, checkpoint_id=checkpoint['checkpoint_id'],
                   checkpoint_sha256=checkpoint['checkpoint_sha256'], decision=deepcopy(decision),
                   execution_target_id=execution_target_id, name_suffix=name_suffix)
    selection = root / '.bms-review' / 'successor-selections' / digest(binding)
    for ref in chosen:
        destination = selection / Path(ref.relative_path).name
        body = ref.resolve(root).read_bytes()
        if destination.exists() and destination.read_bytes() != body:
            raise RemoteExecutionError('Immutable selected artifact conflicts')
        durable_write(destination, body)
    source = SimpleNamespace(**parent, awaiting_input=True, awaiting_stage=stage,
                             awaiting_payload={'candidate_dir': str(selection)})
    if stage in {'post_boltzgen', 'post_ppiflow_generator'}:
        request, manifest_path, manifest = _native_checkpoint_domain_follow_on(parent, stage, selection, chosen)
    else:
        if stage not in {'post_rfantibody', 'post_fampnn', 'post_caliby', 'post_structure_validation'}:
            raise RemoteExecutionError('This native gate has no supported continuation policy')
        # Publish exact local document identities through the existing stage owner.
        folders = {ref.resolve(root).parent for ref in chosen}
        if len(folders) == 1:
            await ensure_stage_review_rows(session, job, candidate_dir=next(iter(folders)))
        rows = (await session.scalars(select(Design).where(Design.job_id == job.id,
                                                         Design.source_stage == stage))).all()
        by_path = {Path(row.pdb_path).resolve(): row for row in rows if row.pdb_path}
        designs = [by_path.get(ref.resolve(root)) for ref in chosen]
        if any(row is None for row in designs):
            raise RemoteExecutionError('Selected review document identity is no longer available')
        metadata = _derive_source_stage_payload(job, designs, selection)
        overrides, hint = _native_gate_resume_params(source, {})
        params = {**parent['params'], **overrides, **metadata}
        # A successor has fresh runtime authority and never carries old cache/GPU bindings.
        for key in list(params):
            if key.startswith('resume_') or key in {'out_dir', 'output_dir', 'work_dir', 'stage_work_dir',
                    'batch_name', 'job_name', 'gpu_id', 'gpu_ids', 'pinned_gpus', 'execution_target_id',
                    'remote_result_policy', 'execution_policy', 'core_protein_scientific_contract',
                    'core_protein_requested_params', 'checkpoint_successor',
                    'fampnn_analysis_declaration', 'fampnn_analysis_policy'}:
                params.pop(key, None)
        params.update(resume_requested_stage=hint, reorchestrated_from_job_id=job.id,
            lineage_root_job_id=job.lineage_root_job_id or job.id,
            selection_source_type='review_gate', selection_source_job_id=job.id,
            interactive_gate_continue=True)
        manifest_path = _selection_manifest_path(selection)
        manifest = dict(action='continue_review', root_job_id=job.lineage_root_job_id or job.id,
            source_job_id=job.id, design_count=len(designs), **metadata,
            designs=[_build_selection_manifest_item(row, source_path=ref.resolve(root),
                selection_path=selection / Path(ref.relative_path).name, selection_entry_mode='copy',
                extra={'checkpoint_artifact_sha256': ref.sha256, 'checkpoint_artifact_path': ref.relative_path})
                for row, ref in zip(designs, chosen)])
        request = JobCreate(name=job.name + name_suffix, model_id=parent['model_id'], mode=parent['mode'],
                            params=params, execution_target_id=execution_target_id)
    body = canonical_bytes(manifest)
    if manifest_path.exists() and manifest_path.read_bytes() != body:
        raise RemoteExecutionError('Immutable selected lineage conflicts')
    durable_write(manifest_path, body)
    request.execution_target_id = execution_target_id
    request.pinned_gpu = None
    request.execution_plan_approval = None
    request.params['checkpoint_successor'] = binding
    return request


def checkpoint_successor_id(job: Job, binding: dict) -> str | None:
    """One successor per exact checkpoint; retry returns the existing Job."""
    for entry in job.decision_history or []:
        prior = entry.get('checkpoint_successor')
        if prior and prior.get('checkpoint_sha256') == binding.get('checkpoint_sha256'):
            if prior != binding:
                raise RemoteExecutionError('Checkpoint already continued with a different selection or target')
            return entry['new_job_id']
    return None


async def claim_checkpoint_successor(session: AsyncSession, source: Job, successor: Job, binding: dict) -> None:
    """CAS the existing decision history in the successor insertion transaction.

    Call before any ORM flush, after ordinary admission. Never commit here.
    Do not change source completion, stop custody, claims, or native settings.
    """
    from sqlalchemy import update
    from services.job_control import checkpoint_continuation_predicates
    checkpoint = (source.awaiting_payload or {}).get('component_checkpoint') or {}
    if (binding.get('source_job_id') != source.id
            or binding.get('checkpoint_id') != checkpoint.get('checkpoint_id')
            or binding.get('checkpoint_sha256') != checkpoint.get('checkpoint_sha256')
            or binding.get('execution_target_id') != successor.execution_target_id):
        raise RemoteExecutionError('Successor checkpoint binding conflicts')
    existing = checkpoint_successor_id(source, binding)
    if existing:
        if existing == successor.id:
            return
        raise RemoteExecutionError('Checkpoint already continued as ' + existing)
    history = [*(source.decision_history or []), dict(stage=source.awaiting_stage,
        new_job_id=successor.id, resume_mode='checkpoint_successor', checkpoint_successor=binding)]
    with session.no_autoflush:
        changed = await session.execute(update(Job).where(*checkpoint_continuation_predicates(source),
            Job.decision_history == source.decision_history).values(decision_history=history)
            .execution_options(synchronize_session=False))
    if changed.rowcount != 1:
        raise RemoteExecutionError('Checkpoint owner changed while queueing successor')
    await session.refresh(source)


_review_row_attempts: dict[str, float] = {}


async def publish_remote_review_rows(session: AsyncSession, job: Job) -> int:
    """Fetch a remote gate's bounded review set and publish the review rows the results view reads.

    A remote gate carries its candidates only as checkpoint artifacts on the worker, so the host-side
    row publisher (which scans a local candidate directory) saw nothing and the gate listed 0 designs.
    Best effort: the gate is already open and never depends on this.
    """
    import logging
    log = logging.getLogger(__name__)
    checkpoint = (job.awaiting_payload or {}).get('component_checkpoint')
    if not checkpoint:
        return 0
    try:
        from database import Design
        from services.job_control import checkpoint_continuation_predicates
        from services.stage_review import ensure_stage_review_rows
        owner = (*checkpoint_continuation_predicates(job),
                 Job.awaiting_stage == checkpoint.get('stage'),
                 Job.remote_attempt_id == job.remote_attempt_id,
                 Job.execution_target_id == job.execution_target_id)
        if not await session.scalar(select(Job.id).where(*owner)):
            return 0
        # A completed frozen projection is already durable evidence. Poll only
        # its document identities, not every artifact byte or the retired host.
        # Explicit source pickup/Continue still validates the retained files.
        output = Path(job.output_dir)
        if not output.is_absolute():
            output = get_data_root() / output
        retained = output / '.bms-review-import' / checkpoint['checkpoint_sha256']
        artifacts = checkpoint.get('artifacts') or []
        expected = {('candidate', str(retained / item['relative_path'])) for item in artifacts
                    if item.get('schema') == 'bms.stage-review.candidate.v1'}
        candidate_dirs = {str(Path(path).parent) for _, path in expected}
        mixed_groups = any(item.get('schema') in {'bms.stage-review.raw.v1', 'bms.stage-review.filtered.v1'}
                           for item in artifacts)
        if (expected and not mixed_groups and len(candidate_dirs) == 1
                and (job.awaiting_payload or {}).get('candidate_dir') in candidate_dirs):
            rows = (await session.execute(select(Design.artifact_group, Design.pdb_path)
                .join(Job, Job.id == Design.job_id).where(*owner, Design.source_stage == job.awaiting_stage))).all()
            if len(rows) == len(expected) and set(rows) == expected:
                return len(rows)
        root = await retrieve_remote_checkpoint_review(session, job, checkpoint)
        folders = sorted({(root / item['relative_path']).parent for item in checkpoint['artifacts']
                          if item.get('schema') == 'bms.stage-review.candidate.v1'})
        if len(folders) != 1:
            return 0
        from component_runtime import ResultReference
        score_roots = set()
        try:
            for item in checkpoint['artifacts']:
                if item.get('schema') == 'bms.stage-review.validator-scores.v1':
                    ResultReference(**item).resolve(root)
                    if '/validator-scores/' in item['relative_path']:
                        score_roots.add(root / item['relative_path'].split('/validator-scores/', 1)[0])
        except (OSError, ValueError, RuntimeError):
            score_roots.clear()  # optional, never block candidate receiving
        return await ensure_stage_review_rows(session, job, candidate_dir=folders[0],
            validation_root=next(iter(score_roots)) if len(score_roots) == 1 else '')
    except Exception:
        log.exception("Job %s: remote review rows for gate '%s' were not published; the gate stays open",
                      job.id, job.awaiting_stage)
        await session.rollback()
        return 0


async def remote_status(
    session: AsyncSession,
    job: Job,
    *,
    recover_staging: bool = True,
    include_activity: bool = True,
    expected_generation: int | None = None,
    expected_continuation_lease_id: str | None = None,
) -> RemoteAttemptStatus:
    if not job.execution_target_id or not job.remote_attempt_id:
        raise RemoteExecutionError("Job has no complete remote attempt identity")
    target = await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
    if target is None:
        raise RemoteExecutionError("Remote execution target record is missing")
    connection, attempt_dir = _connection_for_attempt(target, job)
    await session.commit()
    argv = _worker_argv(connection, "status", attempt_dir)
    if not include_activity:
        # Interpreter hint: pinned workers ignore it and receive unchanged script argv.
        argv.insert(1, "-Xbms_no_activity")
    try:
        response = await run_remote(
            connection,
            argv,
            timeout=30,
        )
    except RemoteTransportError as exc:
        if not recover_staging or str(job.remote_state or "") != "staging":
            raise RemoteExecutionError(str(exc)) from exc
        try:
            response = await run_remote(
                connection,
                _worker_argv(connection, "prepare", attempt_dir),
                timeout=300,
            )
        except RemoteTransportError as prepare_exc:
            if _preparation_expired(job):
                raise RemoteStagingIncomplete(
                    "Remote attempt did not reach a durable prepared receipt"
                ) from prepare_exc
            raise RemoteExecutionError(
                "Remote attempt staging is not ready for restart recovery"
            ) from prepare_exc
    status = _parse_status(response.stdout)
    if status.job_id != str(job.id) or status.attempt_id != str(job.remote_attempt_id):
        raise RemoteExecutionError("Remote attempt status does not match the BMS Job")
    receipt = dict((job.provenance or {}).get("remote_execution_receipt") or {})
    prior_boot = receipt.get("boot_id")
    cancelling = job.queue_status in {"cancelling", "cancelled"} or job.status == "cancelled"
    # A checkpoint may have advanced while the controller was offline. Its
    # generation cannot authorize science/replay, but stop owns the *entire*
    # attempt and must still reach its newly running writer.
    target_generation = receipt.get("generation", 0) if expected_generation is None else expected_generation
    target_continuation_lease_id = (
        receipt.get("continuation_lease_id")
        if expected_continuation_lease_id is None
        else expected_continuation_lease_id
    )
    if not cancelling and status.generation != target_generation:
        raise RemoteExecutionError("Component generation observation is stale; retain attempt ownership")
    if not cancelling and target_continuation_lease_id and status.continuation_lease_id != target_continuation_lease_id:
        raise RemoteExecutionError("Checkpoint generation observation is stale; retain lease")
    if prior_boot and status.boot_id != prior_boot and status.state not in TERMINAL_REMOTE_STATES:
        raise RemoteExecutionError("Attempt boot epoch changed without lost/terminal reconciliation")
    return status


async def remote_live_logs(session: AsyncSession, job: Job, *, tail: int = 200) -> dict:
    """Observe only the current attempt; never prepare, pull, or publish results."""
    from copy import deepcopy
    from tools import bms_remote_log_reader as reader

    receipt = deepcopy((job.provenance or {}).get('remote_execution_receipt') or {})
    ownership = (job.execution_target_id, job.remote_attempt_id, job.status)
    observed = await remote_status(session, job, recover_staging=False, include_activity=False)
    if observed.state in TERMINAL_REMOTE_STATES:
        raise RemoteExecutionError('Remote attempt is terminal; retained result logs are not yet available')
    target = await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
    if target is None:
        raise RemoteExecutionError('Remote execution target record is missing')
    connection, attempt_dir = _connection_for_attempt(target, job)
    identity = {key: getattr(observed, key) for key in reader.IDENTITY_FIELDS}
    from scripts.lib import native_diagnostics
    import inspect
    from tools import bms_remote_worker as worker
    helpers = "from pathlib import Path\nfrom typing import Any\n" + "\n".join(
        inspect.getsource(fn) for fn in (worker.boot_id, worker.process_start_ticks, worker.process_matches))
    script = helpers + "\nexec(" + repr(Path(native_diagnostics.__file__).read_text()) + ")\n" + Path(reader.__file__).read_text()
    response = await run_remote(connection, [
        connection.runtime_binding['paths']['python'] if connection.runtime_binding else 'python3',
        '-B', '-c', script, attempt_dir,
        json.dumps(identity), str(max(1, min(int(tail), 5000))),
    ], timeout=30)
    # A retry/reattachment while SSH was in flight must not expose predecessor logs.
    await session.refresh(job)
    target = await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
    if (ownership != (job.execution_target_id, job.remote_attempt_id, job.status)
            or receipt != ((job.provenance or {}).get('remote_execution_receipt') or {})
            or target is None or _connection_for_attempt(target, job) != (connection, attempt_dir)):
        raise RemoteExecutionError('Active attempt log ownership changed during read')
    if len(response.stdout) > 16 * reader.MAX_LOG_BYTES:
        raise RemoteExecutionError('Remote logs exceed bounded response size')
    payload = json.loads(response.stdout)
    if (not isinstance(payload, dict) or set(payload) != {'nextflow_log', 'command_log'}
            or any(value is not None and (not isinstance(value, str)
                or len(value) > reader.MAX_LOG_BYTES) for value in payload.values())):
        raise RemoteExecutionError('Remote log response is invalid')
    return dict(payload, nextflow_log_source='remote_live', remote_attempt_identity=identity)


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
    manifest_sha256 = _sha256_file(manifest_path)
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
        path = _safe_result_path(incoming, relative)
        if path.is_symlink() or not path.is_dir():
            raise RemoteExecutionError(f"Returned directory is missing: {relative}")
    declared: set[str] = set()
    for artifact in manifest.artifacts:
        path = _safe_result_path(incoming, artifact.relative_path)
        if path.is_symlink() or not path.is_file():
            raise RemoteExecutionError(f"Returned artifact is missing: {artifact.relative_path}")
        if path.stat().st_size != artifact.size_bytes or _sha256_file(path) != artifact.sha256:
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
        path = _safe_result_path(incoming, artifact.relative_path)
        if path.exists():
            if path.is_file() and path.stat().st_size == artifact.size_bytes and _sha256_file(path) == artifact.sha256:
                continue
            if not path.is_file():
                raise RemoteExecutionError("Retained artifact is not a regular file")
            path.unlink()
        missing.append(artifact)
    total_bytes = sum(int(artifact.size_bytes) for artifact in manifest.artifacts)
    configured_limit = int(os.environ.get("BMS_REMOTE_MAX_RETURN_BYTES", DEFAULT_MAX_RESULT_BYTES))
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
        directory = checked(_safe_result_path(incoming, relative))
        directory.mkdir(parents=True, exist_ok=True)
    for artifact in missing:
        reuse_payload(job, artifact, previous, _safe_result_path(incoming, artifact.relative_path))
    missing_bytes = sum(int(artifact.size_bytes) for artifact in missing
                        if not _safe_result_path(incoming, artifact.relative_path).is_file())
    free_budget = max(0, shutil.disk_usage(incoming.parent).free - RESULT_DISK_RESERVE_BYTES)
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
    response = await run_remote(
        connection,
        ["python3", "-c", reader, manifest_path, str(MAX_RESULT_MANIFEST_BYTES)],
        timeout=30,
    )
    manifest_bytes = response.stdout.encode("utf-8")
    if not manifest_bytes or len(manifest_bytes) > MAX_RESULT_MANIFEST_BYTES:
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
    if len(manifest.artifacts) > MAX_RESULT_ARTIFACTS:
        raise RemoteExecutionError("Remote result manifest exceeds the artifact-count limit")
    await asyncio.to_thread(_prepare_local_result_staging, incoming, job, manifest, manifest_bytes)
    return manifest


async def collect_remote_results(
    session: AsyncSession,
    job: Job,
    status: RemoteAttemptStatus,
) -> tuple[RemoteResultManifest, Path]:
    target = await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
    if target is None:
        raise RemoteCollectionPending("Remote execution target record is missing")
    connection, attempt_dir = _connection_for_attempt(target, job)
    local_output = Path(str(job.child_output_dir or job.output_dir)).expanduser()
    if any(part.is_symlink() for part in (local_output, *local_output.parents)):
        raise RemoteExecutionError("Remote result destination traverses a symlink")
    local_output = local_output.resolve()
    from .result_generation import staging_path

    incoming = staging_path(job, str(status.result_manifest_sha256))
    incoming.parent.mkdir(parents=True, exist_ok=True)
    remote_results_dir = f"{attempt_dir}/results"
    transfer_authority = (_pull_identity(job), job.status, job.queue_status, job.provenance)
    await session.commit()
    try:
        manifest = await _fetch_result_manifest(
            connection,
            remote_results_dir,
            incoming,
            job,
            status,
        )
        missing = [artifact for artifact in manifest.artifacts
                   if not _safe_result_path(incoming, artifact.relative_path).is_file()]
        if missing:
            from .result_generation import begin_transfer, end_transfer

            await session.refresh(job)
            if ((_pull_identity(job), job.status, job.queue_status, job.provenance) != transfer_authority
                    or job.queue_status == 'cancelling'):
                raise RemoteExecutionError('Result transfer authority changed before writer launch')
            await session.commit()
            begin_transfer(incoming)
            try:
                await rsync_selected_from_remote(
                    connection,
                    remote_results_dir,
                    incoming,
                    [artifact.relative_path for artifact in missing],
                    max_file_bytes=max(int(artifact.size_bytes) for artifact in missing),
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
        manifest = await asyncio.to_thread(_verify_result_package, incoming, job, status)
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
    identity = _pull_identity(job)
    # Import failure belongs to the pull transaction owner: it rolls back before
    # calling us (including flushed state). Do not discard unrelated caller work
    # here. Successful finalizers commit before entering this recovery boundary.
    await session.refresh(job)
    if _pull_identity(job) != identity:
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
    repaired = await _joined_thread(recover, job)
    await session.commit()
    return repaired


async def _finish_remote_cancellation(session: AsyncSession, job: Job, status=None) -> bool:
    target = (await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
              if job.execution_target_id else None)
    leased = job_has_claim(target, job)
    if job.remote_attempt_id and leased and (status is None or not getattr(status, "quiescent", False)):
        return False
    if not await cancel_local_result_transfer(job, guard_owned=True):
        return False
    provenance = dict(job.provenance or {})
    if status is not None:
        receipt = dict(provenance.get("remote_execution_receipt") or {})
        receipt.update(state=status.state, boot_id=status.boot_id, quiescent=status.quiescent, exit_code=status.exit_code,
            generation=status.generation, plan_sha256=status.plan_sha256,
            native_output_directory=status.native_output_directory, terminal_status=status.model_dump(mode='json'),
            result_manifest_sha256=status.result_manifest_sha256, error=status.error,
            completed_at=status.completed_at.isoformat() if status.completed_at else None)
        provenance["remote_execution_receipt"] = receipt
    params = release_scheduler_gpu_assignment(job.params)
    cancellation_receipt = dict(params.get("cancellation_receipt") or {})
    cancellation_receipt.update(
        {
            "schema": "bms.workflow-cancellation.v1",
            "state": "completed",
            "completed_at": datetime.utcnow().isoformat() + "Z",
            "run_identity": str(job.nextflow_run_id or ""),
            "remote_stop_verified": bool(
                (status is not None and status.state in TERMINAL_REMOTE_STATES and status.quiescent)
                or cancellation_receipt.get("remote_stop_verified") is True
            ),
        }
    )
    params["cancellation_receipt"] = cancellation_receipt
    return await _publish_remote_transition(session, job, {
        "status": "cancelled", "queue_status": "cancelled", "remote_state": "cancelled",
        "params": params, "provenance": provenance, "paused": False, "assigned_gpu": None,
        "completed_at": job.completed_at or datetime.utcnow(),
        "error_message": job.error_message or "Cancelled by user",
        "awaiting_input": False, "awaiting_stage": None, "awaiting_payload": {},
        "current_stage": None, "stage_progress": None, "retry_count": 0,
    }, release_lease=leased, require_lease=leased)


# Retain controller tasks independently of browser/HTTP request lifetime.
_result_return_tasks: set[asyncio.Task] = set()


def automatic_result_return_enabled(job: Job) -> bool:
    """Only the persisted per-job opt-in authorizes successful result retrieval.

    Missing/legacy/invalid settings fail closed to manual. Failure diagnostics
    and interrupted transfers never inherit this authorization.
    """
    params = job.params if isinstance(job.params, dict) else {}
    return params.get("remote_result_policy") == "automatic"


async def reconcile_remote_job(session: AsyncSession, job: Job, *, background_tasks=None) -> bool:
    job_id = str(job.id)
    with _controller_attempt_guard(job_id) as owned:
        if not owned:
            return False
        changed = await _reconcile_remote_job_owned(session, job)
    # Release the observation guard before entering the same reservation lane
    # used by manual pulls. Refresh persisted authority, including revocation.
    job = await session.get(Job, job_id, populate_existing=True)
    if (job is None or job.remote_state not in {"results_available", "returning"}
            or not automatic_result_return_enabled(job)):
        return changed
    from fastapi import BackgroundTasks

    tasks = background_tasks if background_tasks is not None else BackgroundTasks()
    admitted = await request_remote_result_pull(session, job, tasks, automatic=True)
    if admitted and background_tasks is None:
        task = asyncio.create_task(tasks())
        _result_return_tasks.add(task)
        task.add_done_callback(_result_return_tasks.discard)
    return changed or bool(admitted)


async def _service_remote_external_inputs(session, job, status) -> None:
    """Deliver declared external-stage data; scientific execution stays on worker."""
    from biomodstack_msa_api import ClientConfig, PendingMSA
    from datetime import timedelta, timezone
    from .result_generation import checked, prepare_transfer, begin_transfer
    from component_runtime import canonical_bytes
    from services.model_msa_handoff import (prepare_generated_msa_on_controller,
        await_controller_service_operation, generated_msa_service_supported)
    receipt = dict((job.provenance or {}).get('remote_execution_receipt') or {})
    authority = receipt.get('component_context_identity') or {}
    selected = [row for row in authority.get('external_services', []) if generated_msa_service_supported(row)]
    if not selected or status.state != 'running':
        return
    target = await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
    if target is None:
        raise RemoteExecutionError('External service target is unavailable')
    connection, attempt_dir = _connection_for_attempt(target, job)
    snapshot = canonical_bytes({key: getattr(job, key) for key in
        ('status', 'queue_status', 'remote_attempt_id', 'nextflow_run_id', 'execution_target_id',
         'execution_source_revision', 'execution_source_tree', 'execution_bundle_sha256', 'params')})
    lease_epoch = receipt.get('lease_acquired_at')
    claim_id = shared_assignment(job).get('lease_id')

    async def check_fence():
        await session.refresh(job)
        current_target = (await session.execute(select(ExecutionTarget).where(
            target_claim_authority(job)))).scalar_one_or_none()
        current = canonical_bytes({key: getattr(job, key) for key in
            ('status', 'queue_status', 'remote_attempt_id', 'nextflow_run_id', 'execution_target_id',
             'execution_source_revision', 'execution_source_tree', 'execution_bundle_sha256', 'params')})
        current_receipt = (job.provenance or {}).get('remote_execution_receipt') or {}
        if (current != snapshot or (job.status, job.queue_status) != ('running', 'running')
                or current_receipt.get('component_context_identity') != authority
                or current_target is None
                or (claim_id is not None and shared_assignment(job).get('lease_id') != claim_id)
                or (claim_id is None and (not lease_epoch
                    or current_receipt.get('lease_acquired_at') != lease_epoch))):
            raise asyncio.CancelledError('External service owner changed')

    await check_fence()
    args = ['--attempt-id', authority['attempt_id'], '--expected-boot-id', status.boot_id,
            '--lease-id', authority['lease_id'], '--plan-sha256', authority['plan_sha256']]
    response = await run_remote(connection, _worker_argv(connection, 'external-service-status', attempt_dir, *args), timeout=60)
    observed = json.loads(response.stdout.strip().splitlines()[-1])
    await check_fence()
    if observed.get('artifact_root') != authority['artifact_root']:
        raise RemoteExecutionError('External service artifact custody conflicts')
    for request in observed['requests']:
        if request.get('service') not in selected:
            raise RemoteExecutionError('External service provider/settings differ from selected plan')
        if any(request.get(key) != authority.get(key) for key in
               ('attempt_id', 'root_job_id', 'target_id', 'lease_id', 'source_identity', 'plan_sha256')):
            raise RemoteExecutionError('External service request belongs to a foreign attempt')
        # Use the existing attempt staging/transfer fence across controller death.
        # No old source tree is reclaimed until its transport proves quiescence.
        from component_runtime import digest
        if request.get('request_id') != digest({k: v for k, v in request.items() if k != 'request_id'}):
            raise RemoteExecutionError('External service request digest conflicts')
        receipt = dict((job.provenance or {}).get('remote_execution_receipt') or {})
        pending = dict(receipt.get('generated_msa_pending') or {})
        wait = pending.get(request['request_id'])
        if wait and datetime.now(timezone.utc) < datetime.fromisoformat(wait['retry_at']):
            # Request identity includes the attempt, source, lease and settings.
            # Reloaded durable deadlines survive controller/session restart;
            # ordinary worker observation and cancellation remain unfettered.
            # Keep the existing serial service boundary: later requests must
            # not jump ahead of this provider's pending operation either.
            return
        staging = checked(get_data_root() / 'remote-execution' / 'staging' / ('msa-' + request['request_id']))
        staging.parent.mkdir(parents=True, exist_ok=True)
        prepare_transfer(staging)
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir()
        package = staging / 'prepared'
        try:
            sha = await prepare_generated_msa_on_controller(request, package, check_fence)
        except PendingMSA as exc:
            await check_fence()
            operation = exc.operation or {}
            delay = max(1.0, operation.get('retry_after_seconds', ClientConfig().poll_seconds))
            retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
            receipt = dict((job.provenance or {}).get('remote_execution_receipt') or {})
            pending = dict(receipt.get('generated_msa_pending') or {})
            pending[request['request_id']] = {'operation': operation, 'retry_at': retry_at.isoformat()}
            receipt['generated_msa_pending'] = pending
            await _publish_remote_transition(session, job, {
                'provenance': dict(job.provenance or {}, remote_execution_receipt=receipt)})
            return  # Pending service work is not a failed worker stage.
        except Exception:
            await check_fence()
            await run_remote(connection, _worker_argv(connection, 'external-service-deliver', attempt_dir,
                *args, '--request-id', request['request_id'], '--failed'), timeout=60)
            raise
        await check_fence()
        destination = str(PurePosixPath(authority['artifact_root']) / 'external-services' / request['request_id'] / sha)
        await run_remote(connection, ['mkdir', '-p', destination])
        begin_transfer(staging)
        transfer = asyncio.create_task(rsync_to_remote(connection, package, destination, delete=False,
                                                       ownership_directory=staging))
        await await_controller_service_operation(transfer, check_fence)
        await check_fence()
        # Worker rechecks cancellation, request/settings/native identities and
        # every alignment digest before publishing its sole ledger receipt.
        await run_remote(connection, _worker_argv(connection, 'external-service-deliver', attempt_dir,
            *args, '--request-id', request['request_id'], '--manifest-sha256', sha), timeout=60)
        prepare_transfer(staging)
        shutil.rmtree(staging)
        await check_fence()
        receipt = dict((job.provenance or {}).get('remote_execution_receipt') or {})
        pending = dict(receipt.get('generated_msa_pending') or {})
        if request['request_id'] in pending:
            del pending[request['request_id']]
            receipt['generated_msa_pending'] = pending
            if not await _publish_remote_transition(session, job, {
                    'provenance': dict(job.provenance or {}, remote_execution_receipt=receipt)}):
                return


async def _reconcile_remote_job_owned(session: AsyncSession, job: Job) -> bool:
    """Reconcile one running remote Job. Return true when local state changed."""
    if (job.queue_status not in {'cancelling', 'cancelled'} and job.status != 'cancelled'
            and job.remote_state in {'md_resume_requested', 'md_resume_uncertain'}):
        # Explicit same-operation recovery only; never replay uncertain science.
        return False
    job_id = str(job.id)
    # A cancellation after the output rename but before its DB commit must
    # restore the prior visible result, not leave an uncommitted generation.
    await _recover_result_generation(session, job)
    if job.queue_status not in {"cancelling", "cancelled"} and job.status != "cancelled" and job.remote_state in {'checkpoint_resume_requested', 'checkpoint_resume_uncertain'}:
        return await _recover_remote_checkpoint(session, job)
    pending = (job.provenance or {}).get('component_retry') or {}
    if job.queue_status not in {"cancelling", "cancelled"} and job.status != "cancelled" and job.remote_state in {'component_retry_requested', 'component_retry_uncertain'}:
        # Reconcile the durable operation BEFORE ordinary generation comparison.
        # Never auto-authorize a replacement or repeat a scientific start.
        _, _, _, _, edge, observed = await _observe_component_retry(session, job, pending)
        if edge is None:
            return False
        return await _accept_component_retry(session, job, pending, edge, observed)
    if job.status in {"completed", "failed", "cancelled"}:
        changed = await _recover_diagnostic_return(session, job)
        target = await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
        if job.status == "cancelled" and not job.remote_attempt_id:
            if job.nextflow_run_id and (job.params or {}).get("cancellation_receipt", {}).get("remote_stop_verified") is not True:
                # A run id without an attempt cannot be correlated to an
                # observed remote shutdown; leave its worker excluded.
                return changed
            return await _finish_remote_cancellation(session, job) or changed
        if job.status == "cancelled" and job.remote_attempt_id and (
                not job_has_claim(target, job)):
            # Compute can release its lease before local result return finishes.
            if job.remote_state == "cancelled":
                return changed
            return await _finish_remote_cancellation(session, job) or changed
        if not job_has_claim(target, job) or not job.remote_attempt_id:
            return changed
        identity = _pull_identity(job)
        try:
            observed = await remote_status(session, job)
        except RemoteStagingIncomplete:
            if job.status != "cancelled":
                raise
            # Cancelled while staging before any remote attempt ever prepared:
            # confirm local transfer quiescence and release the stale claim.
            if not await cancel_local_result_transfer(job, guard_owned=True):
                return changed
            return await _publish_remote_transition(session, job, {
                "status": "cancelled", "queue_status": "cancelled", "remote_state": "cancelled",
                "assigned_gpu": None, "params": release_scheduler_gpu_assignment(job.params),
                "completed_at": job.completed_at or datetime.utcnow(),
                "error_message": job.error_message or "Cancelled by user",
                "awaiting_input": False, "awaiting_stage": None, "awaiting_payload": {},
            }, release_lease=True) or changed
        except RemoteExecutionError:
            if job.status != "cancelled":
                raise
            # Stale status is not shutdown proof; still request the owned stop.
            await cancel_remote_job(job, guard_owned=True)
            return changed
        await session.rollback()
        job = await session.get(Job, job_id, populate_existing=True)
        target = await session.get(ExecutionTarget, str(identity["execution_target_id"]), populate_existing=True)
        if (job is None or _pull_identity(job) != identity or
                job.status not in {"completed", "failed", "cancelled"} or
                not job_has_claim(target, job)):
            return changed
        if job.status == "cancelled":
            if observed.state not in TERMINAL_REMOTE_STATES or not observed.quiescent:
                # Retaining a lease is not cleanup: actively request stop.
                await cancel_remote_job(job, guard_owned=True)
                observed = await remote_status(session, job)
            if observed.state in TERMINAL_REMOTE_STATES and observed.quiescent:
                return await _finish_remote_cancellation(session, job, observed) or changed
            return changed
        if observed.state in TERMINAL_REMOTE_STATES and observed.quiescent:
            released = await _publish_remote_transition(session, job,
                {"remote_state": job.remote_state}, release_lease=True)
            return released or changed
        return changed
    if job.queue_status == "cancelling" and not job.remote_attempt_id and not job.nextflow_run_id:
        return await _finish_remote_cancellation(session, job)
    if job.remote_state == "returning" and job.queue_status != "cancelling":
        if not automatic_result_return_enabled(job):
            return await _pull_failure(session, job, "Result pull interrupted; choose Retry pull")
        if (job.provenance or {}).get("remote_result_resume_attempted") == _pull_identity(job):
            return await _pull_failure(session, job, "Automatic result pull recovery interrupted; choose Retry pull")
        # The previous controller may have died mid-transfer. The same attempt
        # guard and transfer journal resume it after the guard becomes free.
        return False
    if job.awaiting_stage == "remote_results" and job.queue_status != "cancelling":
        return False
    expected_run_id = str(job.nextflow_run_id or "")
    expected_attempt_id = str(job.remote_attempt_id or "")
    expected_target_id = str(job.execution_target_id or "")
    expected_authority = (job.execution_source_revision, job.execution_source_tree,
                          job.execution_bundle_sha256, job.provenance)
    if not expected_run_id or not expected_attempt_id:
        if job.queue_status == "cancelling" and not expected_run_id and not expected_attempt_id:
            return await _finish_remote_cancellation(session, job)
        if job.queue_status == "preparing" and _preparation_expired(job):
            return await fail_remote_prestart(session, job, "Remote preparation expired before durable attempt identity")
        return False
    try:
        status = await remote_status(session, job)
    except RemoteStagingIncomplete as exc:
        return await fail_remote_prestart(session, job, str(exc))
    # Remote I/O can outlive a concurrent operator action. End the current read
    # transaction and reload local authority before any resume or publication.
    await session.rollback()
    current_job = await session.get(Job, job_id)
    if current_job is None:
        return False
    job = current_job
    if (
        str(job.nextflow_run_id or "") != expected_run_id
        or str(job.remote_attempt_id or "") != expected_attempt_id
        or str(job.execution_target_id or "") != expected_target_id
        or expected_authority != (job.execution_source_revision, job.execution_source_tree,
                                  job.execution_bundle_sha256, job.provenance)
    ):
        return False
    if job.status in {"cancelled", "completed", "failed"}:
        return False
    if job.queue_status == "cancelling":
        if status.state in TERMINAL_REMOTE_STATES and status.quiescent:
            return await _finish_remote_cancellation(session, job, status)
        # Delivery is not completion. Keep the original attempt/lease until a
        # subsequent owned observation proves all writers stopped.
        if not await _publish_remote_transition(session, job, {'remote_state': 'cancelling'}):
            return False
        await cancel_remote_job(job, guard_owned=True)
        status = await remote_status(session, job)
        if status.state in TERMINAL_REMOTE_STATES and status.quiescent:
            return await _finish_remote_cancellation(session, job, status)
        return False
    if status.state in TERMINAL_REMOTE_STATES and not getattr(status, "quiescent", False):
        return False
    if status.state == "awaiting_input":
        if job.remote_state in {"checkpoint_resume_requested", "checkpoint_resume_uncertain"}:
            return False  # An in-flight control command can still arrive; retain its lease.
        if not status.quiescent or not status.checkpoints:
            return False
        receipt = (job.provenance or {}).get('remote_execution_receipt') or {}
        context = receipt.get('component_context_identity') or (job.provenance or {}).get('assignment_context') or {}
        if not status.boot_id:
            raise RemoteExecutionError('Remote review checkpoint has no observed boot identity')
        for checkpoint in status.checkpoints:
            if (checkpoint.get("attempt_id") != expected_attempt_id
                    or checkpoint.get("target_id") != expected_target_id
                    or not checkpoint.get('lease_id')
                    or (context.get('lease_id') and checkpoint['lease_id'] != context['lease_id'])
                    or not checkpoint.get("checkpoint_sha256") or not checkpoint.get("artifacts")):
                raise RemoteExecutionError("Remote review checkpoint identity is incomplete or foreign")
        if job.remote_state == "awaiting_input" and job.awaiting_input:
            # Rows missing (first attempt failed or predates this publisher): retry, at most once a minute.
            now = time.monotonic()
            if now - _review_row_attempts.get(str(job.id), -60.0) >= 60.0:
                _review_row_attempts[str(job.id)] = now
                await publish_remote_review_rows(session, job)
            return False
        receipt = dict((job.provenance or {}).get('remote_execution_receipt') or {})
        receipt.update(boot_id=status.boot_id, generation=status.generation,
            continuation_lease_id=status.continuation_lease_id, plan_sha256=status.plan_sha256,
            native_output_directory=status.native_output_directory,
            started_at=status.started_at.isoformat() if status.started_at else None)
        published = await _publish_remote_transition(session, job, {
            "provenance": dict(job.provenance or {}, remote_execution_receipt=receipt),
            "status": "awaiting_input", "queue_status": "completed", "remote_state": "awaiting_input",
            "awaiting_input": True, "awaiting_stage": status.checkpoints[0]["stage"],
            "awaiting_payload": {"component_checkpoint": status.checkpoints[0],
                                 "component_checkpoints": status.checkpoints},
            "assigned_gpu": None,
            "params": release_scheduler_gpu_assignment(job.params),
        }, release_lease=True)
        if published:
            _review_row_attempts[str(job.id)] = time.monotonic()
            await publish_remote_review_rows(session, job)
        return published
    if (job.status, job.queue_status) not in {("running", "running"), ("queued", "preparing")}:
        return False
    if status.state == "prepared":
        if status.continuation_lease_id:
            return False  # Checkpoint command already owns the sole supervisor spawn.
        if job.remote_state in {"launch_requested", "launch_uncertain"}:
            # A prior start effect is ambiguous. Observation/cancellation only;
            # a prepared snapshot is not proof the command never arrived.
            return False
        target = await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
        if target is None:
            raise RemoteExecutionError("Remote execution target record is missing")
        connection, attempt_dir = _connection_for_attempt(target, job)
        await _verify_launch_runner(session, job, connection, target)
        from .targets import admit_target_resources
        resources = (job.provenance or {}).get('remote_execution_assignment', {}).get('resources') or {}
        required = resources.get('required') or {}
        if not required or not resources.get('admission'):
            raise RemoteExecutionError('Prepared recovery lacks retained resource admission')
        admission = await admit_target_resources(target, required_cpus=required['cpus'],
            required_memory_bytes=required['memory_bytes'], required_scratch_bytes=required.get('scratch_bytes', 0),
            gpu_ids=resources['gpu_ids'], minimum_gpu_memory_mb=resources.get('minimum_gpu_memory_mb', 0))
        if admission['devices'] != resources['admission'].get('devices'):
            raise RemoteExecutionError('Prepared recovery physical target devices changed')
        if not await _publish_remote_transition(session, job, {"remote_state": "launch_requested"}):
            return False
        await session.commit()
        try:
            response = await run_remote(
                connection,
                _worker_argv(connection, "run", attempt_dir),
                timeout=60,
            )
            status = _parse_status(response.stdout)
            if status.job_id != str(job.id) or status.attempt_id != str(job.remote_attempt_id):
                raise RemoteExecutionError("Resumed remote attempt does not match the BMS Job")
            if status.state not in {"running", *TERMINAL_REMOTE_STATES} or status.started_at is None:
                raise RemoteExecutionError("Resumed remote attempt has no valid started receipt")
        except Exception:
            await _publish_remote_transition(session, job, {"remote_state": "launch_uncertain"})
            raise
        started = await _publish_started_receipt(session, job, status)
        if not started:
            await cancel_remote_job(job, guard_owned=True)
        return started
    if job.queue_status == "preparing":
        if status.state in TERMINAL_REMOTE_STATES and status.quiescent and status.started_at is None:
            return await _publish_remote_transition(session, job, {
                "status": "failed", "queue_status": "failed", "remote_state": "launch_failed",
                "error_message": status.error or "Remote attempt stopped before starting",
                "completed_at": datetime.utcnow(), "assigned_gpu": None,
                "params": release_scheduler_gpu_assignment(job.params),
            }, release_lease=True)
        if status.started_at is None or status.state not in {"running", *TERMINAL_REMOTE_STATES}:
            return False
        return await _publish_started_receipt(session, job, status)
    if status.state not in TERMINAL_REMOTE_STATES:
        await _service_remote_external_inputs(session, job, status)
        if status.activity is not None:
            from .progress import publish_job_progress

            await publish_job_progress(session, job, phase="running", artifact=None,
                message="Running " + status.activity.stage, activity=status.activity)
        if job.remote_state == status.state:
            return False
        return await _publish_remote_transition(session, job, {"remote_state": status.state})
    if not status.result_manifest_sha256:
        if not await _acquire_remote_terminal_fence(session, job):
            return False
        job.status = JobStatus.FAILED.value
        job.queue_status = "failed"
        job.remote_state = "failed_integrity"
        job.error_message = (
            status.error
            or "Remote attempt reached terminal state without a terminal artifact manifest"
        )
        job.assigned_gpu = None
        job.params = release_scheduler_gpu_assignment(job.params)
        job.completed_at = job.completed_at or datetime.utcnow()
        provenance = dict(job.provenance or {})
        receipt = dict(provenance.get("remote_execution_receipt") or {})
        receipt.update(
            {
                "state": status.state,
                "completed_at": status.completed_at.isoformat() if status.completed_at else None,
                "exit_code": status.exit_code,
                "result_manifest_sha256": None,
                "integrity_failure": "missing_terminal_artifact_manifest",
            }
        )
        provenance["remote_execution_receipt"] = receipt
        job.provenance = provenance
        if str(job.model_id or "").lower() == "conformational_mapping":
            from services.conformational_mapping.persistence import terminalize_failed_request_for_job

            await terminalize_failed_request_for_job(session, job_id=str(job.id))
        await _release_remote_target_lease(session, job)
        await session.commit()
        return True
    provenance = dict(job.provenance or {})
    receipt = dict(provenance.get("remote_execution_receipt") or {})
    receipt.update(state=status.state, boot_id=status.boot_id, quiescent=status.quiescent, exit_code=status.exit_code,
        generation=status.generation, plan_sha256=status.plan_sha256,
        native_output_directory=status.native_output_directory,
        terminal_status=status.model_dump(mode='json'),
        completed_at=status.completed_at.isoformat() if status.completed_at else None,
        result_manifest_sha256=status.result_manifest_sha256, error=status.error)
    provenance["remote_execution_receipt"] = receipt
    if status.state != "succeeded" or status.exit_code != 0:
        published = await _publish_remote_transition(session, job, {
            "status": "failed", "queue_status": "failed", "remote_state": "failed",
            "provenance": provenance,
            "error_message": status.error or f"Remote workflow exited with code {status.exit_code}",
            "assigned_gpu": None, "params": release_scheduler_gpu_assignment(job.params),
            "completed_at": datetime.utcnow(),
        }, release_lease=True)
        if published and str(job.model_id or "").lower() == "conformational_mapping":
            from services.conformational_mapping.persistence import terminalize_failed_request_for_job

            await terminalize_failed_request_for_job(session, job_id=str(job.id))
            await session.commit()
        return published
    return await _publish_remote_transition(session, job, {
        "status": "awaiting_input", "queue_status": "completed",
        "awaiting_input": True, "awaiting_stage": "remote_results",
        "awaiting_payload": _pull_identity(job), "remote_state": "results_available",
        "provenance": provenance, "assigned_gpu": None,
        "params": release_scheduler_gpu_assignment(job.params), "error_message": None,
    }, release_lease=True)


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
    return await _publish_remote_transition(session, job, {
        "status": "awaiting_input", "queue_status": "completed",
        "awaiting_input": True, "awaiting_stage": "remote_results",
        "awaiting_payload": _pull_identity(job), "remote_state": "result_pull_failed",
        "error_message": str(message)[:1500],
    }, require_lease=False)


async def request_remote_result_pull(session, job, background_tasks, *, automatic=False):
    """Reserve transfer before responding; keep the process lock through completion."""
    if automatic and (job.remote_state not in {"results_available", "returning"}
                      or not automatic_result_return_enabled(job)):
        return False
    if (not job.execution_target_id or not job.remote_attempt_id
            or not all(isinstance(value, str) and value.strip() and value != "None"
                       for value in (job.execution_source_revision, job.execution_source_tree,
                                     job.execution_bundle_sha256))
            or job.nextflow_run_id != f"remote:{job.remote_attempt_id}"):
        raise RemoteExecutionError("Job has no current remote result attempt with complete source identity")
    guard = _controller_attempt_guard(str(job.id))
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
        identity = _pull_identity(job)
        await session.refresh(job)
        if _pull_identity(job) != identity:
            if automatic:
                return False
            raise RemoteExecutionError("Remote result attempt changed; refresh the Job")
        resuming = automatic and job.remote_state == "returning"
        if automatic and not automatic_result_return_enabled(job):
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
                or not job.awaiting_input or job.awaiting_payload != _pull_identity(job)):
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
        if not await _publish_remote_transition(session, job, changes, require_lease=False):
            raise RemoteExecutionError("Remote result attempt changed; refresh the Job")
        background_tasks.add_task(_run_requested_pull, str(job.id), _pull_identity(job), guard)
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
    identity = _pull_identity(job)
    receipt_snapshot = dict((job.provenance or {}).get("remote_execution_receipt") or {})
    lifecycle = (job.status, job.queue_status, job.remote_state)
    endpoint = (target.host, target.port, target.username, target.provider_instance_id)
    await session.commit()
    instance = await provider.get_owned_instance(str(target.provider_instance_id))
    await session.refresh(job)
    await session.refresh(target)
    valid_lifecycle = (job.status in {"failed", "cancelled"} if diagnostics else
                       (job.status, job.queue_status, job.remote_state) == ("running", "running", "returning"))
    if (_pull_identity(job) != identity or not valid_lifecycle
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
    connection, _ = _connection_for_attempt(target, job)
    await session.commit()
    await _verify_remote_runner(connection, target)


async def _run_requested_pull(job_id, identity, guard):
    try:
        async with async_session() as session:
            finalizing_receipt = None
            try:
                job = await session.get(Job, job_id)
                if job is None or _pull_identity(job) != identity or job.remote_state != "returning":
                    return
                await _recover_result_generation(session, job)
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
                    status = _retained_terminal_status(job, receipt)
                    try:
                        manifest = await asyncio.to_thread(_verify_result_package, incoming, job, status)
                        received = (status, manifest, incoming)
                    except (RemoteExecutionError, OSError, ValueError):
                        # A later loss/corruption needs the ordinary authorized
                        # transfer repair. Never trust the receipt over bytes.
                        receipt.pop("received_manifest_sha256", None)
                        if not await _publish_remote_transition(session, job, {
                            "provenance": dict(job.provenance or {}, remote_execution_receipt=receipt),
                        }, require_lease=False):
                            return
                if received is None:
                    await _prove_pull_endpoint(session, job)
                    status = await remote_status(session, job)
                    receipt = dict((job.provenance or {}).get("remote_execution_receipt") or {})
                    if (status.state != "succeeded" or status.exit_code != 0
                            or not status.result_manifest_sha256
                            or status.result_manifest_sha256 != receipt.get("result_manifest_sha256")):
                        raise RemoteExecutionError("Remote terminal result identity changed")
                    manifest, incoming = await collect_remote_results(session, job, status)
                else:
                    status, manifest, incoming = received
                await session.rollback()
                job = await session.get(Job, job_id, populate_existing=True)
                if (job is None or _pull_identity(job) != identity or job.remote_state != "returning"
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
                    if not await _publish_remote_transition(session, job, {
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
                await _finalize_pulled_results(session, job, status, manifest, incoming)
                await session.rollback()
                job = await session.get(Job, job_id, populate_existing=True)
                if job is not None and _pull_identity(job) == identity:
                    await _recover_result_generation(session, job)
            except Exception as exc:
                await session.rollback()
                job = await session.get(Job, job_id, populate_existing=True)
                if (job is not None and _pull_identity(job) == identity
                        and job.remote_state == "returning"
                        and (job.status, job.queue_status) == ("running", "running")):
                    await _recover_result_generation(session, job)
                    from services.result_state_integrity import NoDesignResults

                    if isinstance(exc, NoDesignResults):
                        # Native execution and verified receipt remain succeeded;
                        # only the existing result owner's rejection is terminal.
                        if (_pull_identity(job) == identity
                                and dict((job.provenance or {}).get("remote_execution_receipt") or {}) == finalizing_receipt
                                and (job.status, job.queue_status, job.remote_state)
                                == ("running", "running", "returning")):
                            await _publish_remote_transition(session, job, {
                                "status": "failed", "queue_status": "failed",
                                "remote_state": "result_import_failed",
                                "awaiting_input": False, "awaiting_stage": None,
                                "awaiting_payload": {}, "completed_at": datetime.utcnow(),
                                "error_message": f"Result ingestion failed: {exc}"[:1500],
                            }, require_lease=False)
                    else:
                        await _pull_failure(session, job, f"Result pull failed: {exc}")
    finally:
        guard.__exit__(None, None, None)


async def request_remote_diagnostic_pull(session, job, background_tasks):
    """Explicit failed-attempt archive pull; never reclassifies scientific history."""
    identity = _pull_identity(job)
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
    guard = _controller_attempt_guard(str(job.id))
    if not guard.__enter__():
        guard.__exit__(None, None, None)
        if prior.get("state") == "returning" and prior.get("identity") == identity:
            return
        raise RemoteExecutionError("Remote attempt controller is busy")
    scheduled = False
    try:
        await session.refresh(job)
        if (
            _pull_identity(job) != identity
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
        if not await _publish_remote_transition(session, job, {"provenance": provenance}, require_lease=False):
            raise RemoteExecutionError("Remote diagnostic attempt changed; refresh the Job")
        background_tasks.add_task(_run_requested_diagnostics, str(job.id), identity, digest, guard, receipt)
        scheduled = True
    finally:
        if not scheduled:
            guard.__exit__(None, None, None)


def _diagnostic_authority(job, identity, digest, receipt_snapshot=None):
    if job is None or job.status not in {"failed", "cancelled"} or _pull_identity(job) != identity:
        return False
    record = (job.provenance or {}).get("remote_diagnostics") or {}
    receipt = (job.provenance or {}).get("remote_execution_receipt") or {}
    return (record.get("state") == "returning" and record.get("identity") == identity
            and record.get("result_manifest_sha256") == digest
            and receipt.get("result_manifest_sha256") == digest
            and job.nextflow_run_id == f"remote:{identity['attempt_id']}"
            and (receipt_snapshot is None or receipt == receipt_snapshot))


def _diagnostic_destination(job_id, identity, digest):
    root = get_data_root() / "remote-execution" / "diagnostics"
    destination = _safe_result_path(root, "/".join((job_id, identity["attempt_id"], digest)))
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
    relative, native_output, _ = _native_result_view(job, status, destination, manifest)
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
    expected = _component_projection_context(job, status, relative, manifest)
    if expected is not None:
        from services.result_ingester import ingest_component_projection
        await ingest_component_projection(job, str(destination), session, expected_context=expected)
    # Lineage only: never invoke native success or finalize_component_projection.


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
    identity = _pull_identity(job)
    receipt = dict((job.provenance or {}).get("remote_execution_receipt") or {})
    digest = receipt.get("result_manifest_sha256")
    recovered = dict(record, state="failed", output_dir=None,
                     error="Diagnostic pull interrupted; choose Retry diagnostics")
    try:
        if not _diagnostic_authority(job, identity, digest):
            raise RemoteExecutionError("Diagnostic return identity changed; refresh the Job")
        status = _retained_terminal_status(job, receipt)
        if status.state not in TERMINAL_REMOTE_STATES or not digest:
            raise RemoteExecutionError("Diagnostic terminal manifest authority is missing")
        destination = _diagnostic_destination(str(job.id), identity, digest)
        if destination.exists():
            manifest = await asyncio.to_thread(_verify_result_package, destination, job, status)
            if not await _diagnostic_write_fence(session, job, identity):
                return False
            await _project_remote_diagnostics(session, job, status, manifest, destination)
            recovered.update(state="returned", output_dir=str(destination), error=None)
    except Exception as exc:
        await session.rollback()
        job = await session.get(Job, job_id, populate_existing=True)
        if not _diagnostic_authority(job, identity, digest, receipt):
            return False
        recovered["error"] = f"Diagnostic recovery blocked: {exc}"[:1500]
    # CAS includes the receipt/policy/lifecycle snapshot observed before hashing;
    # a newer attempt, cancellation or diagnostic request cannot be overwritten.
    return await _publish_remote_transition(session, job, {
        "provenance": dict(job.provenance or {}, remote_diagnostics=recovered),
    }, require_lease=False)


async def _run_requested_diagnostics(job_id, identity, digest, guard, receipt_snapshot=None):
    incoming = None
    try:
        async with async_session() as session:
            try:
                job = await session.get(Job, job_id)
                if not _diagnostic_authority(job, identity, digest, receipt_snapshot):
                    return
                destination = _diagnostic_destination(job_id, identity, digest)
                receipt = (job.provenance or {}).get('remote_execution_receipt') or {}
                if destination.exists():
                    status = _retained_terminal_status(job, receipt)
                    manifest = await asyncio.to_thread(_verify_result_package, destination, job, status)
                else:
                    await _prove_pull_endpoint(session, job, diagnostics=True)
                    status = await remote_status(session, job)
                    if (status.state not in TERMINAL_REMOTE_STATES
                            or status.result_manifest_sha256 != digest
                            or status.state != receipt.get('state') or status.exit_code != receipt.get('exit_code')):
                        raise RemoteExecutionError('Remote diagnostic terminal identity changed')
                    manifest, incoming = await collect_remote_results(session, job, status)
                await session.rollback()
                job = await session.get(Job, job_id, populate_existing=True)
                if not _diagnostic_authority(job, identity, digest, receipt_snapshot):
                    return
                # Acquire a write fence before filesystem publication; never touch
                # scientific outputs, lifecycle timestamps or any successor lease.
                if not await _diagnostic_write_fence(session, job, identity):
                    return
                destination = _diagnostic_destination(job_id, identity, digest)
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.exists():
                    await asyncio.to_thread(_verify_result_package, destination, job, status)
                else:
                    if incoming is None:
                        raise RemoteExecutionError('Verified diagnostic archive disappeared before publication')
                    os.replace(incoming, destination)
                await _project_remote_diagnostics(session, job, status, manifest, destination)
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
                if _diagnostic_authority(job, identity, digest, receipt_snapshot):
                    provenance = dict(job.provenance or {})
                    provenance["remote_diagnostics"] = dict(state="failed", identity=identity,
                        result_manifest_sha256=digest, output_dir=None, error=str(exc)[:1500])
                    await _publish_remote_transition(session, job, {"provenance": provenance}, require_lease=False)
    finally:
        # Failed/cancelled publication retains verified staging for explicit retry.
        # In particular, never reclaim bytes on a missing supervisor receipt.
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
    status = RemoteAttemptStatus.model_validate(saved)
    if (status.job_id != str(job.id) or status.attempt_id != str(job.remote_attempt_id)
            or status.state not in TERMINAL_REMOTE_STATES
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
    root = _safe_result_path(artifact_root, relative.as_posix(), allow_root=True)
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
    status = _retained_terminal_status(job, receipt)
    digest = status.result_manifest_sha256
    if not digest:
        raise RemoteExecutionError('No returned terminal manifest')
    if diagnostics:
        record = (job.provenance or {}).get('remote_diagnostics') or {}
        root = _diagnostic_destination(str(job.id), _pull_identity(job), digest)
        if (job.status not in {'failed', 'cancelled'} or record.get('state') != 'returned'
                or record.get('identity') != _pull_identity(job)
                or record.get('result_manifest_sha256') != digest
                or record.get('output_dir') != str(root)):
            raise RemoteExecutionError('No current returned diagnostic archive')
    else:
        root = output_path(job)
        if (job.provenance or {}).get('remote_result_generation') != identity(job, digest):
            raise RemoteExecutionError('No committed current result generation')
    manifest_path = checked(root / 'result-manifest.json')
    if manifest_path.stat().st_size > MAX_RESULT_MANIFEST_BYTES:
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
            or not status.quiescent or len(manifest.artifacts) > MAX_RESULT_ARTIFACTS):
        raise RemoteExecutionError('Returned manifest belongs to another attempt/generation')
    relative, native, _ = _native_result_view(job, status, root, manifest)
    if not diagnostics and receipt.get('published_output_dir') != str(native):
        raise RemoteExecutionError('Published native generation root conflicts')
    return root, relative, manifest, status


def retained_result_file(root, manifest, relative_path):
    """Return only an immutable manifest member; caller cannot select a root."""
    from .result_generation import checked

    artifact = next((a for a in manifest.artifacts if a.relative_path == relative_path), None)
    if artifact is None:
        raise RemoteExecutionError('Artifact is not listed in the returned manifest')
    path = checked(_safe_result_path(root, relative_path))
    if (not path.is_file() or path.stat().st_size != artifact.size_bytes
            or _sha256_file(path) != artifact.sha256):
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

    if status.state == "succeeded" and status.exit_code == 0:
        expected_contract_sha256 = str(
            receipt.get("expected_result_contract_sha256") or ""
        )
        current_contract = resolve_job_result_contract(job)
        current_contract_sha256 = hashlib.sha256(
            json.dumps(current_contract, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        if expected_contract_sha256 != current_contract_sha256:
            raise RemoteExecutionError("REMOTE_RESULT_CONTRACT_IDENTITY_MISMATCH")
        from services.remote_stage_receipts import validate_remote_stage_receipts
        from .result_generation import output_path

        relative, native_incoming, native_manifest = _native_result_view(job, status, incoming, manifest)
        projection_context = _component_projection_context(job, status, relative, manifest)
        canonical_root = output_path(job)
        job.child_output_dir = str(_safe_result_path(canonical_root, relative.as_posix(), allow_root=True))
        if job.model_id == 'molecular_dynamics' and job.mode != 'simulate':
            raise RemoteExecutionError('Remote MD root lacks its native orchestration contract')
        ngs_completion_path = None
        if job.model_id == 'nanopore':
            from services.ont_ngs_completion import validate_and_prepare_remote_ont_completion

            resource_receipt = None
            if _record_native_resource_execution(job, status):
                resource_path = native_incoming / '.bms-resource-usage.json'
                try:
                    if (not resource_path.is_symlink() and resource_path.is_file()
                            and resource_path.stat().st_size <= 256 * 1024):
                        resource_receipt = json.loads(resource_path.read_bytes())
                except (OSError, ValueError):
                    # Optional observations cannot decide scientific completion.
                    # The native owner still rejects unbound/malformed telemetry.
                    resource_receipt = None
            completion = await validate_and_prepare_remote_ont_completion(job,
                attempt_id=expected_attempt_id, output_root=native_incoming,
                manifest=native_manifest, resource_usage_receipt=resource_receipt)
            ngs_completion_path = completion['completion_path']
        else:
            # Domain-native NGS validation above owns its receipts and lifecycle;
            # generic stage receipts never substitute for that completion proof.
            validate_remote_stage_receipts(output_root=native_incoming, job_id=str(job.id),
                attempt_id=expected_attempt_id, manifest=native_manifest)
        try:
            local_artifact_root, previous_generation = await _joined_thread(
                _publish_result_generation, job, incoming)
        except (OSError, RemoteExecutionError) as exc:
            raise RemoteCollectionPending(str(exc)) from exc
        local_output = _safe_result_path(local_artifact_root, relative.as_posix(), allow_root=True)
        final_candidates = _resequence_final_candidate_dir(job, relative, local_output)
        if final_candidates is not None:
            job.params = {**dict(job.params or {}), 'plr_final_candidate_dir': str(final_candidates)}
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

        # Native MD/NGS/Family-MSA completion owns lifecycle; other consumers use the
        # same authenticated stage-format adapter as local execution.
        if job.model_id not in {"molecular_dynamics", "nanopore", "family_msa_protein", "family_msa_nucleic"}:
            await apply_remote_stage_receipts(
                session=session, job=job, attempt_id=expected_attempt_id,
                output_root=local_output, manifest=native_manifest,
            )
        await session.flush()
        if job.model_id in {"family_msa_protein", "family_msa_nucleic"}:
            from services.family_msa.remote import ingest_remote_family_msa_results

            ingestion = await ingest_remote_family_msa_results(session, job, local_output)
            if ingestion.get("returncode"):
                job.status = JobStatus.FAILED.value
                job.queue_status = "failed"
                job.error_message = str(ingestion.get("error") or "Family alignment engine failed")[:1500]
            else:
                job.status = JobStatus.COMPLETED.value
                job.queue_status = "completed"
                job.error_message = None
            job.completed_at = job.completed_at or datetime.utcnow()
        elif job.model_id == "nanopore" and ngs_completion_path not in {"shared_native_import", "pooled_review"}:
            job.completed_at = job.completed_at or datetime.utcnow()
        elif job.awaiting_input:
            job.status = JobStatus.AWAITING_INPUT.value
            job.queue_status = "completed"
        elif job.model_id == "molecular_dynamics" and job.mode == "simulate":
            from services.md.completion import validate_and_finalize_md_job

            await validate_and_finalize_md_job(job, session, expected_attempt=(expected_run_id, expected_attempt_id))
        else:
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
            await _recover_result_generation(session, job)
            # The finalizer committed the terminal state and lease release
            # atomically. Consume that result without claiming its old lease.
            if result.completed:
                from services.analysis_autorun import schedule_viewer_minimum_analyses_for_job
                from services.nextflow import maybe_trigger_mutation_seed_refinement

                schedule_viewer_minimum_analyses_for_job(job_id)
                await maybe_trigger_mutation_seed_refinement(job, session)
            return True
        if job.model_id in {'molecular_dynamics', 'nanopore'} and job.status == 'completed':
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
        if str(job.model_id or "").lower() == "conformational_mapping":
            from services.conformational_mapping.persistence import terminalize_failed_request_for_job

            await terminalize_failed_request_for_job(session, job_id=str(job.id))
    job.assigned_gpu = None
    job.params = release_scheduler_gpu_assignment(job.params)
    if not job.awaiting_input:
        job.completed_at = job.completed_at or datetime.utcnow()
    await _release_remote_target_lease(session, job)
    await session.commit()
    await _recover_result_generation(session, job)
    return True


async def cancel_local_result_transfer(job: Job, *, timeout: float = 5.0, guard_owned: bool = False) -> bool:
    """Stop the manifest-addressed controller writer; absence alone is not proof.

    Called after durable cancellation intent. Recovery already holding the
    controller guard passes guard_owned=True. A live producer must either expose
    its supervisor or release that guard before absence can mean quiescence.
    """
    from .result_generation import staging_path, prepare_transfer
    from .transport import cancel_owned_transfer

    receipt = (job.provenance or {}).get('remote_execution_receipt') or {}
    digest = receipt.get('result_manifest_sha256')
    try:
        # Generated-input preparation/uploads own the same controller guard
        # before a terminal result manifest exists. Their lifetime must join too.
        incoming = staging_path(job, digest) if digest else None
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            stopped = (await cancel_owned_transfer(incoming, timeout=max(0.01, deadline - asyncio.get_running_loop().time()))
                       if incoming is not None else None)
            if stopped is True:
                return True
            if guard_owned:
                if incoming is not None:
                    prepare_transfer(incoming)
                return True
            with _controller_attempt_guard(str(job.id)) as owned:
                if owned:
                    if incoming is not None:
                        prepare_transfer(incoming)
                    return True
            if asyncio.get_running_loop().time() >= deadline:
                return False
            # Bounded startup/guard handoff, not polling scientific Job state.
            await asyncio.sleep(0.05)
    except (OSError, ValueError):
        return False


async def cancel_remote_job(job: Job, *, graceful_timeout_seconds: float = 30.0, guard_owned: bool = False) -> bool:
    if not job.execution_target_id or not job.remote_attempt_id:
        return False
    local_quiescent = await cancel_local_result_transfer(job, timeout=min(5.0, graceful_timeout_seconds), guard_owned=guard_owned)
    async with async_session() as session:
        target = await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
        if target is None:
            return False
        try:
            connection, attempt_dir = _connection_for_attempt(target, job)
            response = await run_remote(
                connection,
                _worker_argv(
                    connection,
                    "cancel",
                    attempt_dir,
                    "--timeout-seconds",
                    str(max(1.0, graceful_timeout_seconds)),
                ),
                timeout=max(45.0, graceful_timeout_seconds + 20.0),
            )
        except (RemoteTransportError, RemoteExecutionError):
            return False
        status = _parse_status(response.stdout)
        if status.job_id != str(job.id) or status.attempt_id != str(job.remote_attempt_id):
            return False
        # Terminal state alone is not proof all attempt writers stopped.
        return local_quiescent and status.state in TERMINAL_REMOTE_STATES and getattr(status, "quiescent", False)


async def cancel_remote_run_id(
    nextflow_run_id: str,
    *,
    graceful_timeout_seconds: float = 30.0,
) -> bool:
    attempt_id = _remote_attempt_id(nextflow_run_id)
    async with async_session() as session:
        result = await session.execute(
            select(Job).where(
                Job.remote_attempt_id == attempt_id,
                Job.nextflow_run_id == nextflow_run_id,
            )
        )
        job = result.scalar_one_or_none()
        if job is None:
            return False
    return await cancel_remote_job(job, graceful_timeout_seconds=graceful_timeout_seconds)
