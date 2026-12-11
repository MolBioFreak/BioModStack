"""Remote MD pause/resume, component retry, and checkpoint review/continuation helpers."""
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


async def pause_md_production(session: AsyncSession, job: Job, *, operation_id: str,
                              timeout_seconds: float = 125.0) -> dict:
    """Stop the existing root owner; return native checkpoint custody, not review."""
    if job.execution_target_id:
        with _exec._controller_attempt_guard(str(job.id)) as owned:
            if not owned:
                raise RemoteExecutionError('Remote attempt controller is busy; retry MD pause')
            await session.refresh(job)
            return await _exec._pause_md_production_unlocked(
                session, job, operation_id=operation_id, timeout_seconds=timeout_seconds
            )
    return await _exec._pause_md_production_unlocked(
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
        connection, attempt_dir = _exec._connection_for_attempt(target, job)
        args = ['--attempt-id', str(job.remote_attempt_id), '--expected-boot-id', receipt['boot_id'],
                '--lease-id', context['lease_id'], '--operation-id', operation_id]
        await session.commit()
        await _exec._verify_remote_runner(connection, target)
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while True:
        if runtime is not None:
            observed = runtime.root_state()
        else:
            response = await _exec.run_remote(connection, _exec._worker_argv(connection, 'md-pause', attempt_dir, *args), timeout=60)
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
        status = await _exec.remote_status(session, job, include_activity=False)
        if status.state != 'paused' or not status.quiescent:
            raise RemoteExecutionError('MD worker outer writer ownership remains unresolved')
        remote_root = Path(attempt_dir) / 'results'
        from services.storage_paths import resolve_storage_path
        output = resolve_storage_path(job.output_dir, data_dir=_exec.get_data_root())
        from services.result_ingester import ingest_component_projection
        edge = observed.get('continuation_edge') or {}
        native_output = Path((edge.get('parent_snapshot') or {}).get('output_dir', str(remote_root)))
        locator = (native_output.relative_to(remote_root) / '.bms-components.json').as_posix()
        descriptor = observed['component_projection']
        if descriptor['relative_path'] != locator:
            raise RemoteExecutionError('MD pause projection generation locator conflicts')
        await _exec.rsync_selected_from_remote(connection, str(remote_root), output, [locator],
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
            await _exec.rsync_selected_from_remote(connection, str(remote_root), output,
                sorted({reference.relative_path for reference in references}),
                max_file_bytes=max(reference.size_bytes for reference in references), timeout=300)
        for row in projection['components']:
            # Executed failed/processless outputs can be empty. Bind only the
            # authenticated native directory, never fabricate scientific files.
            _exec._safe_result_path(output, row['output_relative_path']).mkdir(parents=True, exist_ok=True)
        for identity, checkpoint in observed['md_checkpoints'].items():
            native = Path(checkpoint['md_resume_output_dir'])
            relative = native.relative_to(remote_root).as_posix()
            local = output
            local.mkdir(parents=True, exist_ok=True)
            checkpoint_path = checkpoint['receipt']['checkpoint_path']
            # Reuse canonical relative-path containment before selected transport.
            _exec._safe_result_path(local / relative, checkpoint_path)
            selected = [relative + '/' + checkpoint_path, relative + '/md-checkpoint-receipt.json']
            await _exec.rsync_selected_from_remote(connection, str(remote_root), local, selected,
                max_file_bytes=max(checkpoint['receipt']['bytes'], checkpoint['receipt_bytes']), timeout=300)
            checkpoint['local_output_dir'] = str(local / relative)
        await ingest_component_projection(job, str(output), session, expected_context=expected)
        if not await _exec._publish_remote_transition(session, job,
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
        with _exec._controller_attempt_guard(str(job.id)) as owned:
            if not owned:
                raise RemoteExecutionError('Remote attempt controller is busy; retry MD resume')
            await session.refresh(job)
            return await _exec._resume_md_production_unlocked(
                session, job, operation_id=operation_id, checkpoints=checkpoints
            )
    return await _exec._resume_md_production_unlocked(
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
        if not await _exec._publish_remote_transition(session, job, {
                'provenance':dict(provenance, component_md_resume=dict(intent,state='queued')),
                'status':'queued', 'queue_status':'queued', 'paused':False, 'pinned_gpu':gpu,
                'assigned_gpu':None, 'nextflow_run_id':None, 'started_at':None, 'completed_at':None,
                'params':release_scheduler_gpu_assignment(job.params)}, require_lease=False):
            raise RemoteExecutionError('MD continuation changed before scheduler admission')
        return dict(state='queued', operation_id=operation_id)
    from .targets import get_ready_target, admit_target_resources
    target = await get_ready_target(session, str(job.execution_target_id))
    connection, attempt_dir = _exec._connection_for_attempt(target, job)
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
        assignment = await _exec._reacquire_remote_claim(session, job, target, resources)
        receipt['claim_lease_id'] = assignment['lease_id']
        intent.update(attempt_id=str(job.remote_attempt_id), resources=dict(resources,admission=admission))
        provenance.update(component_md_resume=intent, remote_execution_receipt=receipt,
                          remote_execution_assignment=assignment)
        if not await _exec._publish_remote_transition(session, job,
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
        await _exec._verify_remote_runner(connection,target)
        response = await _exec.run_remote(connection,_exec._worker_argv(connection,'md-resume',attempt_dir,*args),timeout=180)
        state = json.loads(response.stdout)
        edge = state.get('continuation_edge') or {}
        if (edge.get('operation_id') != operation_id or edge.get('continuation_lease_id') != intent['continuation_lease_id']
                or edge.get('md_resume') != intent['checkpoints']):
            raise RemoteExecutionError('MD worker continuation response conflicts')
        observed = await _exec.remote_status(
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
        await _exec._publish_remote_transition(session,job, {'remote_state':'running',
            'provenance':dict(job.provenance or {},component_md_resume=dict(intent,state='accepted'),remote_execution_receipt=receipt)})
        return dict(state='continuing',operation_id=operation_id)
    except Exception:
        await _exec._publish_remote_transition(session,job,{'remote_state':'md_resume_uncertain'})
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
        from services.storage_paths import resolve_storage_path
        root = resolve_storage_path(job.child_output_dir or job.output_dir, data_dir=_exec.get_data_root()).resolve()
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
    with _exec._controller_attempt_guard(str(job.id)) as owned:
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
                              and _exec._completed_optional_md_retry(job, component_id))
        if saved:
            intent = dict(saved)
        elif previous:
            if (job.status != 'failed' and not completed_optional) or previous.get('state') not in {'accepted', 'queued'}:
                raise RemoteExecutionError('Another component retry is still pending')
            history[previous['operation_id']] = previous
        if provenance.get('component_checkpoint_resume'):
            raise RemoteExecutionError('A pending review continuation cannot be bypassed by retry')
        if not job.execution_target_id:
            return await _exec._queue_local_component_retry(session, job, intent, history, saved)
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
            if not await _exec._publish_remote_transition(session, job, {'provenance': dict(provenance,
                    component_retry=intent, component_retry_history=history)}, require_lease=False):
                raise RemoteExecutionError('Component retry intent changed before control')
        return await _exec._retry_remote_component_owned(session, job, intent)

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
    if not await _exec._publish_remote_transition(session, job, {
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
    connection, attempt_dir = _exec._connection_for_attempt(target, job)
    await session.commit()
    await _exec._verify_remote_runner(connection, target)
    args = ['--attempt-id', intent['attempt_id'], '--expected-boot-id', intent['boot_id'],
        '--lease-id', intent['original_lease_id'], '--component-id', intent['component_id'],
        '--operation-id', intent['operation_id'], '--actor', intent['actor']]
    response = await _exec.run_remote(connection,
        _exec._worker_argv(connection, 'component-retry-status', attempt_dir, *args), timeout=60)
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
    accepted = await _exec._publish_remote_transition(session, job, {
        'provenance': provenance, 'remote_state': 'cancelling' if job.queue_status == 'cancelling' else 'running',
        'status': 'running', 'queue_status': job.queue_status, 'completed_at': None, 'error_message': None,
        'awaiting_input': False, 'awaiting_stage': None, 'awaiting_payload': {},
    })
    if not accepted:
        raise RemoteExecutionError('Retry publication lost its current attempt/lease fence')
    return True

async def _retry_remote_component_owned(session, job, intent: dict[str, Any]):
    job_id = str(job.id)
    target, connection, attempt_dir, args, edge, status = await _exec._observe_component_retry(session, job, intent)
    if edge is not None:
        if intent.get('state') == 'accepted':
            return edge  # Pure replay must not reopen terminal/imported science.
        if await _exec._accept_component_retry(session, job, intent, edge, status):
            return edge
        if (job.provenance or {}).get('component_retry', {}).get('operation_id') != intent['operation_id']:
            return edge
    if edge is None and intent.get('state') not in {'requested', 'uncertain'}:
        receipt = (job.provenance or {}).get('remote_execution_receipt') or {}
        optional = status.state == 'succeeded' and _exec._completed_optional_md_retry(job, intent['component_id'])
        if ((status.state != 'failed' and not optional) or not status.quiescent
                or status.generation != intent['predecessor_generation']
                or status.continuation_lease_id != receipt.get('continuation_lease_id')):
            raise RemoteExecutionError('Retry predecessor is not an owned quiescent eligible generation')
        from .targets import admit_target_resources
        target = await _exec.get_ready_target(session, str(job.execution_target_id))
        connection, attempt_dir = _exec._connection_for_attempt(target, job)
        resources = dict((job.provenance or {}).get('remote_execution_assignment', {}).get('resources') or {})
        required = resources['required']
        admission = await admit_target_resources(target, required_cpus=required['cpus'],
            required_memory_bytes=required['memory_bytes'], required_scratch_bytes=required.get('scratch_bytes', 0),
            gpu_ids=resources['gpu_ids'], minimum_gpu_memory_mb=resources.get('minimum_gpu_memory_mb', 0))
        if admission['devices'] != resources.get('admission', {}).get('devices'):
            raise RemoteExecutionError('Retry physical target devices changed')
        resources['admission'] = admission
        assignment = await _exec._reacquire_remote_claim(session, job, target, resources)
        intent = dict(intent, state='requested', resources=resources)
        provenance = dict(job.provenance or {})
        receipt = dict(provenance.get('remote_execution_receipt') or {},
            claim_lease_id=assignment['lease_id'], continuation_lease_id=intent['continuation_lease_id'],
            generation=intent['predecessor_generation'] + 1)
        provenance.update(component_retry=intent, remote_execution_receipt=receipt,
                          remote_execution_assignment=assignment)
        if not await _exec._publish_remote_transition(session, job, {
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
        if not await _exec._publish_remote_transition(session, job, {'remote_state': 'component_retry_requested'}):
            raise RemoteExecutionError('Retry continuation lease is no longer owned')
    try:
        response = await _exec.run_remote(connection, _exec._worker_argv(connection, 'component-retry', attempt_dir,
            *args, '--failure-code', intent['failure_code'],
            '--continuation-lease-id', intent['continuation_lease_id'],
            '--resource-admission-json', json.dumps(resources, sort_keys=True, separators=(',', ':'))), timeout=60)
        payload = json.loads(response.stdout)
        # Read the worker's durable edge again through the same identity checks;
        # never treat a transport response alone as replacement authorization.
        _, _, _, _, edge, status = await _exec._observe_component_retry(session, job, intent)
        if edge is None or payload.get('child_job_id') != edge['child_job_id']:
            raise RemoteExecutionError('Retry did not return its durable replacement')
        if not await _exec._accept_component_retry(session, job, intent, edge, status):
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
            await _exec._publish_remote_transition(session, current, {
                'provenance': provenance, 'remote_state': 'component_retry_uncertain'})
        raise RemoteExecutionError('Retry start is unresolved; original lease retained: ' + str(exc)) from exc

async def request_remote_checkpoint_resume(session: AsyncSession, job: Job, checkpoint: dict, decision: dict) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _exec.CHECKPOINT_RESUME_LOCK_WAIT_SECONDS
    while True:
        with _exec._controller_attempt_guard(str(job.id)) as owned:
            if owned:
                # The lock holder (reconcile) may have rewritten the job while we waited; the owned path's
                # compare-and-swap must see the current row, not the snapshot the request loaded earlier.
                await session.refresh(job)
                from .targets import ExecutionTargetError
                try:
                    return await _exec._request_remote_checkpoint_resume_owned(session, job, checkpoint, decision)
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
    connection, attempt_dir = _exec._connection_for_attempt(target, job)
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
    assignment = await _exec._reacquire_remote_claim(session, job, target, resources)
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
    if not await _exec._publish_remote_transition(session, job, {
        "status": "running", "queue_status": "running", "remote_state": "checkpoint_resume_requested",
        "awaiting_input": False, "provenance": provenance,
    }, require_lease=False, checkpoint_history=checkpoint_history):
        raise RemoteExecutionError("Checkpoint owner changed during resource reacquisition")
    await _exec._recover_remote_checkpoint(session, job)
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
    if not await _exec._publish_remote_transition(session, job, {'remote_state': job.remote_state}):
        return False
    target = await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
    connection, attempt_dir = _exec._connection_for_attempt(target, job)
    await session.commit()
    args = ['--attempt-id', binding['attempt_id'], '--expected-boot-id', binding['boot_id'],
        '--lease-id', binding['original_lease_id'], '--checkpoint-id', binding['checkpoint_id'],
        '--checkpoint-sha256', binding['checkpoint_sha256'], '--operation-id', binding['operation_id'],
        '--decision-json', json.dumps(binding['decision'], sort_keys=True),
        '--continuation-lease-id', binding['continuation_lease_id'],
        '--resource-admission-json', json.dumps(binding['resource_admission'], sort_keys=True)]
    try:
        if job.queue_status == 'cancelling':
            await _exec.cancel_remote_job(job, guard_owned=True)
        response = await _exec.run_remote(connection, _exec._worker_argv(connection, 'checkpoint-status', attempt_dir, *args), timeout=60)
        payload = json.loads(response.stdout)
        operation, observed = payload['operation'], RemoteAttemptStatus.model_validate(payload['worker_status'])
        if (observed.job_id != str(job.id) or observed.attempt_id != binding['attempt_id']
                or observed.boot_id != binding['boot_id']
                or (operation is not None and operation.get('binding') != binding)):
            raise RemoteExecutionError('Checkpoint operation observation conflicts')
        if job.queue_status == 'cancelling':
            if observed.state in _exec.TERMINAL_REMOTE_STATES and observed.quiescent:
                return await _exec._finish_remote_cancellation(session, job, observed)
            return False
        if operation is None or (operation['state'] == 'accepted' and
                (observed.generation != operation['generation'] or observed.state == 'prepared')):
            # CAS again after observation: cancellation or a successor forbids replay.
            if not await _exec._publish_remote_transition(session, job, {'remote_state': job.remote_state}):
                return False
            response = await _exec.run_remote(connection, _exec._worker_argv(connection, 'checkpoint-resume', attempt_dir, *args), timeout=60)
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
            return await _exec._publish_remote_transition(session, job, {'provenance': provenance,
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
        return await _exec._publish_remote_transition(session, job, {'remote_state': 'running',
            'provenance': provenance, 'awaiting_input': False, 'awaiting_stage': None, 'awaiting_payload': {}})
    except (RemoteTransportError, RemoteExecutionError, ValueError, KeyError) as exc:
        # Publish against the original snapshot, never a refreshed successor.
        await _exec._publish_remote_transition(session, job, {'remote_state': 'checkpoint_resume_uncertain'})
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
    from services.storage_paths import resolve_storage_path
    output = resolve_storage_path(job.output_dir, data_dir=_exec.get_data_root())
    review_root = output / '.bms-review-import'
    review_root.mkdir(parents=True, exist_ok=True)
    destination = review_root / checkpoint['checkpoint_sha256']
    if destination.exists():
        if json.loads((destination / 'checkpoint-review.json').read_text()) != checkpoint:
            raise RemoteExecutionError('Retained review checkpoint identity conflicts')
        for ref in required:
            ref.resolve(destination)
        return destination
    observed = await _exec.remote_status(session, job)
    if (observed.state != 'awaiting_input' or not observed.quiescent
            or checkpoint not in observed.checkpoints):
        raise RemoteExecutionError('Review checkpoint is no longer the quiescent owned observation')
    target = await session.get(ExecutionTarget, str(job.execution_target_id), populate_existing=True)
    connection, attempt_dir = _exec._connection_for_attempt(target, job)
    with tempfile.TemporaryDirectory(prefix='.incoming-', dir=review_root) as temporary:
        incoming = Path(temporary)
        await _exec.rsync_selected_from_remote(connection, attempt_dir + '/results', incoming,
            [ref.relative_path for ref in required], max_file_bytes=64 * 1024 * 1024, timeout=300)
        for ref in required:
            ref.resolve(incoming)
        if optional:
            try:
                await _exec.rsync_selected_from_remote(connection, attempt_dir + '/results', incoming,
                    [ref.relative_path for ref in optional], max_file_bytes=64 * 1024 * 1024, timeout=300)
            except (RemoteTransportError, OSError, ValueError):
                import logging
                logging.getLogger(__name__).warning('Optional validator score transfer failed for Job %s', job.id, exc_info=True)
        current = await _exec.remote_status(session, job)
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
    from services.storage_paths import resolve_storage_path
    root = (await _exec.retrieve_remote_checkpoint_review(session, job, checkpoint) if job.execution_target_id
            else resolve_storage_path(job.output_dir, data_dir=_exec.get_data_root()))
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
        by_path = {resolve_storage_path(row.pdb_path, data_dir=_exec.get_data_root()).resolve(): row for row in rows if row.pdb_path}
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
    existing = _exec.checkpoint_successor_id(source, binding)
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
        from services.storage_paths import resolve_storage_path
        output = resolve_storage_path(job.output_dir, data_dir=_exec.get_data_root())
        retained = output / '.bms-review-import' / checkpoint['checkpoint_sha256']
        artifacts = checkpoint.get('artifacts') or []
        expected = {('candidate', str((retained / item['relative_path']).resolve())) for item in artifacts
                    if item.get('schema') == 'bms.stage-review.candidate.v1'}
        candidate_dirs = {str(Path(path).parent) for _, path in expected}
        mixed_groups = any(item.get('schema') in {'bms.stage-review.raw.v1', 'bms.stage-review.filtered.v1'}
                           for item in artifacts)
        if (expected and not mixed_groups and len(candidate_dirs) == 1
                and (job.awaiting_payload or {}).get('candidate_dir') in candidate_dirs):
            rows = (await session.execute(select(Design.artifact_group, Design.pdb_path)
                .join(Job, Job.id == Design.job_id).where(*owner, Design.source_stage == job.awaiting_stage))).all()
            normalized_rows = {
                (group, str(resolve_storage_path(pdb_path, data_dir=_exec.get_data_root()).resolve()) if pdb_path else pdb_path)
                for group, pdb_path in rows
            }
            if len(rows) == len(expected) and normalized_rows == expected:
                return len(rows)
        root = await _exec.retrieve_remote_checkpoint_review(session, job, checkpoint)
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
