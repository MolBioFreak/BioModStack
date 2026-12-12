"""Durable initial binder rounds on existing Jobs and Project submission owners.

A retained plan precedes submission. Child insertion binds its step provenance in
that same core transaction. Reconciliation repairs a crash between insertion and
progress bookkeeping by reading that provenance. No numerical result lives here.
"""
from __future__ import annotations

from copy import deepcopy
import asyncio
import json
import logging
import uuid

from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import Boolean, select, update
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.visitors import InternalTraversal

from database import Design, Job
from schemas import BinderRoundRequest, BinderRoundStepReference, JobCreate, SequenceDesignRequest
from services.sequence_round_inputs import REQUEST as SEQUENCE_REQUEST

REQUEST = 'binder_round_request'
PROGRESS = 'binder_round_progress'
STEP = 'binder_round_step'
logger = logging.getLogger(__name__)


def identity(root_id, stage, design_id, target, sample=0, *, model_id=None):
    # Historical v1 children must keep their exact deterministic identity.
    parts = [root_id, stage, design_id, target, sample]
    version = 1
    if model_id is not None:
        parts.append(model_id)
        version = 2
    value = json.dumps(parts, sort_keys=True, separators=(',', ':'))
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f'bms:binder-round:v{version}:' + value))


async def lock_root(session, root_id):
    # Same transaction as the following read/write; SQLite obtains its writer
    # lock and PostgreSQL locks this row. No independent nested transaction.
    await session.execute(update(Job).where(Job.id == root_id).values(provenance=Job.provenance))
    root = await session.get(Job, root_id, populate_existing=True)
    if root is None:
        raise HTTPException(404, 'Binder round Job not found')
    return root


def progress_of(root):
    from services.storage_blobs import hydrate_if_blob_ref

    raw = hydrate_if_blob_ref((root.provenance or {}).get(PROGRESS))
    return deepcopy(raw if isinstance(raw, dict) else
                    {'schema_version': 1, 'state': 'pending', 'steps': {}, 'errors': {}})


def save(root, progress):
    root.provenance = {**(root.provenance or {}), PROGRESS: deepcopy(progress)}


async def refresh_children(session, root_id, retained):
    """Recover atomic Job insertions before interpreting dependency progress."""
    children = await session.scalars(select(Job).where(
        Job.provenance[STEP]['root_job_id'].as_string() == root_id).execution_options(populate_existing=True))
    for child in children:
        step = retained['steps'].get(child.provenance[STEP]['step_id'])
        if step is not None:
            step.update(job_id=child.id, state=child.status)
            step.pop('error', None)


def round_state(retained):
    states = {s['state'] for s in retained['steps'].values() if not s.get('superseded_by')}
    dependencies = {d['state'] for d in retained.get('dependencies', {}).values()}
    if retained['errors'] or 'error' in states or 'publication_error' in dependencies:
        return 'needs_retry'
    if 'review_required' in states:
        return 'review_required'
    if states - {'completed', 'failed', 'cancelled'} or dependencies & {'awaiting_predecessor', 'awaiting_publication'}:
        return 'running'
    return 'completed_with_errors' if states & {'failed', 'cancelled'} else 'completed'


async def submit_step(session, experiments, step, *, destination, context):
    """One ordinary Job/Project submission boundary for initial and selected rounds."""
    from services.job_submission import submit_selected_child_jobs
    tasks = BackgroundTasks()
    try:
        if step['metadata'].get('route') == 'md_native':
            from services.md.native_launch import _launch_native_md_job
            from services.md.starting_structures import MdLaunchRequest
            launch = MdLaunchRequest.model_validate(step['metadata']['md_launch_request'])
            if (launch.intent.execution_target_id and
                    step['metadata'].get('approved_md_preview_digest') != launch.preview_digest):
                return {'state': 'review_required', 'review': {
                    'code': 'md_native_preview_approval_required',
                    'preview_digest': launch.preview_digest}}, tasks
            child = await _launch_native_md_job(launch, session,
                round_step=BinderRoundStepReference.model_validate(step['request']['binder_round_step']),
                destination_launch_context_id=destination, experiment_session=experiments)
            return {'state': child.status, 'job_id': child.id}, tasks
        if step['metadata'].get('route') == 'boltz_api':
            from services.boltz_api_jobs import queue_boltz_api_job
            metadata = step['metadata']
            if not metadata.get('approved_estimate_fingerprint'):
                return {'state': 'review_required', 'review': {
                    'code': 'boltz_api_estimate_approval_required',
                    'model': metadata['provider_model'], 'provider_input': metadata['provider_input']}}, tasks
            child = await queue_boltz_api_job(session, name=step['request']['name'],
                client_request_id=metadata['step_id'], model=metadata['provider_model'],
                provider_input=metadata['provider_input'],
                approved_estimate_fingerprint=metadata['approved_estimate_fingerprint'],
                local_round_step=metadata)
            return {'state': child.status, 'job_id': child.id}, tasks
        response = await submit_selected_child_jobs(
            [JobCreate.model_validate(step['request'])], tasks, session, experiments,
            destination_launch_context_id=destination,
            idempotency_key=step['metadata']['step_id'], response_context=context)
        outcome = {'state': 'queued', 'job_id': response[0].id}
    except HTTPException as exc:
        if exc.status_code == 409 and isinstance(exc.detail, dict) and exc.detail.get('code') == 'remote_prepared_job_review_required':
            outcome = {'state': 'review_required', 'review': exc.detail}
            prepared = exc.detail.get('job_request') or exc.detail.get('job_requests', [None])[0]
            if prepared:
                outcome['request'] = prepared
        else:
            await session.rollback()
            outcome = {'state': 'error', 'error': str(exc.detail)}
    except asyncio.CancelledError:
        await session.rollback()
        await experiments.rollback()
        raise
    except Exception as exc:
        logger.exception('Round submission failed for %s', context)
        await session.rollback()
        outcome = {'state': 'error', 'error': str(exc)}
    return outcome, tasks


def requested_envelope(provenance):
    # Disabled editor companions do not override an enabled authored operation.
    entries = [(SequenceDesignRequest, provenance.get(SEQUENCE_REQUEST)),
               (BinderRoundRequest, provenance.get(REQUEST))]
    return next((entry for entry in entries if entry[1] and entry[1].get('enabled')),
                next((entry for entry in entries if entry[1] is not None), (None, None)))


async def read_round(session, root_id, *, round_id=None):
    root = await session.get(Job, root_id)
    if root is None:
        raise HTTPException(404, 'Binder round Job not found')
    result = progress_of(root)
    provenance = root.provenance or {}
    request_type, envelope = requested_envelope(provenance)
    if envelope is None:
        result['state'] = 'not_requested'
    elif not envelope['enabled']:
        result['state'] = 'generation_only'
    elif root.status in {'failed', 'cancelled'} and not result['steps']:
        result.update(state=root.status, outcome='no_follow_on')
    result.update(job_id=root.id, binder_round=provenance.get(REQUEST),
                  sequence_design=provenance.get(SEQUENCE_REQUEST),
                  kind='general_sequence_design' if request_type is SequenceDesignRequest else 'binder')
    # Observational readback only, including cancellation/failure before a
    # scheduler tick. Never materialize, submit or compute in GET.
    children = await session.scalars(select(Job).where(Job.provenance[STEP]['root_job_id'].as_string() == root_id))
    for child in children:
        step_id = child.provenance[STEP]['step_id']
        if step_id in result['steps']:
            result['steps'][step_id].update(job_id=child.id, state=child.status)
    from services.binder_selected_round import read_selected
    result['selected_rounds'] = await read_selected(session, root, round_id=round_id)
    return result


async def bind_step(session, request, preallocated_id=None, *, project_bound=False):
    """Validate the opaque retained request at ordinary create/remote approval."""
    reference = request.binder_round_step
    if reference is None:
        return None, preallocated_id, None
    root = await lock_root(session, reference.root_job_id)
    progress = progress_of(root)
    step = progress['steps'].get(reference.step_id)
    if step is None:
        step = next((r['steps'][reference.step_id] for r in progress.get('selected_rounds', [])
                     if reference.step_id in r['steps']), None)
    if step is None:
        raise HTTPException(409, 'Binder round preparation is unavailable')
    expected = JobCreate.model_validate(step['request']).model_dump(mode='json')
    actual = request.model_dump(mode='json')
    for key in ('execution_plan_approval',):
        expected.pop(key, None)
        actual.pop(key, None)
    if project_bound:
        # The existing Project adapter validates the added workflow/resource
        # binding. All retained scientific keys still have to agree here.
        expected.pop('launch_context_id', None)
        actual.pop('launch_context_id', None)
        for key in ('workflow_adapter', '_global_resource_admission', '_global_dispatch_authority'):
            expected['params'].pop(key, None)
            actual['params'].pop(key, None)
    if expected != actual:
        raise HTTPException(409, 'Binder round retained request changed')
    existing = await session.scalar(select(Job).where(
        Job.provenance[STEP]['root_job_id'].as_string() == root.id,
        Job.provenance[STEP]['step_id'].as_string() == reference.step_id))
    if existing is not None:
        return step['metadata'], existing.id, existing
    if root.status == 'cancelled' and not step['metadata'].get('round_id'):
        raise HTTPException(409, 'Binder round was cancelled')
    return step['metadata'], preallocated_id if isinstance(preallocated_id, str) else reference.step_id, None


def _binder_round_to_selected_plan(root, request: BinderRoundRequest):
    from types import SimpleNamespace
    from schemas import SelectedRoundPlan
    from services import binder_selected_round as selected
    from services.binder_round_inputs import requires_design

    try:
        needs_design = requires_design(root, SimpleNamespace(artifact_class=None, provenance={}))
    except ValueError:
        needs_design = bool(request.design_stages)

    def _design_stage_params(stage):
        params = deepcopy(stage.params)
        if request.binder_chains:
            binder_csv = ','.join(request.binder_chains)
            if stage.model_id in {'proteinmpnn', 'fampnn'}:
                params.setdefault('design_chain', binder_csv)
            elif stage.model_id == 'caliby_binder':
                params.setdefault('binder_chains', binder_csv)
        if request.target_chains:
            target_csv = ','.join(request.target_chains)
            if stage.model_id == 'fampnn':
                params.setdefault('target_chain', target_csv)
            elif stage.model_id == 'caliby_binder':
                params.setdefault('target_chains', target_csv)
        return params

    stages = []
    if needs_design:
        stages.append({
            'id': 'sequence_design',
            'kind': 'sequence_design',
            'input': {'selected': True},
            'models': [
                {
                    'invocation_id': f'design-{idx}-{stage.model_id}',
                    'model_id': stage.model_id,
                    'mode': selected.MODES[stage.model_id],
                    'params': _design_stage_params(stage),
                }
                for idx, stage in enumerate(request.design_stages)
            ],
        })
    stages.append({
        'id': 'prediction',
        'kind': 'prediction',
        'input': {'stage_id': 'sequence_design'} if needs_design else {'selected': True},
        'models': [
            {
                'invocation_id': f'pred-{idx}-{stage.model_id}',
                'model_id': stage.model_id,
                'mode': selected.MODES[stage.model_id],
                'params': deepcopy(stage.params),
            }
            for idx, stage in enumerate(request.prediction_stages)
        ],
    })
    return SelectedRoundPlan.model_validate({'schema_version': 2, 'stages': stages})


async def _plan_invocations(session, root, progress, request, *, round_plan=None, branch=None):
    """Initial outputs enter the same invocation compiler as selected outputs."""
    from schemas import SelectedRoundRequest, ExecutionPolicy
    from services import binder_selected_round as selected
    plan_to_use = round_plan if round_plan is not None else request.round_plan
    if 'request' not in progress:
        idem_key = f'initial:{branch}' if branch else 'initial'
        round_id = f'initial:{root.id}:{branch}' if branch else ('initial:' + root.id)
        submitted = SelectedRoundRequest(operation='round', source_job_id=root.id,
            idempotency_key=idem_key, round_plan=plan_to_use,
            execution_target_id=root.execution_target_id,
            launch_context_id=(root.provenance or {}).get('launch_context_id'),
            execution_policy=ExecutionPolicy.from_params(root.params))
        progress.update(round_id=round_id, source_job_id=root.id, root_job_id=root.id,
            submitted_request=submitted.model_dump(mode='json'),
            request=selected.normalize(submitted).model_dump(mode='json'),
            selection={'candidate_refs': [], 'resolved': []}, resolved_outputs={})
    # Publication failures are observations on this source, not empty success.
    dependency = progress.setdefault('dependencies', {}).setdefault('initial-publication', {})
    if dependency.get('state') in {'resolved_outputs', 'valid_empty'} and not progress['errors']:
        await selected.plan(session, root, progress)
        return
    try:
        refs = await selected.output_refs(session, root)
    except FileNotFoundError:
        dependency['state'] = 'awaiting_publication'
        return
    except (ValueError, OSError, HTTPException) as exc:
        dependency.update(state='publication_error', error=str(exc))
        return
    dependency.update(state='resolved_outputs' if refs else 'valid_empty')
    dependency.pop('error', None)
    rows = progress['selection']['resolved']
    for ref in refs:
        key = selected.digest(ref)
        if any(row['ref'] == ref for row in rows):
            continue
        try:
            resolved = await selected.resolve_ref(session, root, ref, output_format='native')
            if isinstance(request, BinderRoundRequest):
                if request.binder_chains and not resolved.get('binder_chains'):
                    resolved['binder_chains'] = list(request.binder_chains)
                if request.target_chains and not resolved.get('target_chains'):
                    resolved['target_chains'] = list(request.target_chains)
            rows.append(resolved)
            progress['selection']['candidate_refs'].append(ref)
            progress['errors'].pop(key, None)
        except (ValueError, OSError, HTTPException) as exc:
            progress['errors'][key] = str(exc)
    await selected.plan(session, root, progress)


async def plan_authored_envelopes(session, root, progress, *, retry=False):
    """Compile each enabled envelope from the original sources, never each other.

    Steps remain in the existing round ledger/submission owner. Only compiler
    observations are branch-local; the general branch retains historical IDs.
    """
    provenance = root.provenance or {}
    enabled = [(key, cls, provenance.get(key)) for key, cls in
               ((SEQUENCE_REQUEST, SequenceDesignRequest), (REQUEST, BinderRoundRequest))
               if (provenance.get(key) or {}).get('enabled')]
    if len(enabled) < 2:
        for _, cls, envelope in enabled:
            await _plan(session, root, progress, cls.model_validate(envelope), retry=retry)
        return
    branches = progress.setdefault('authored_branches', {})
    for key, cls, envelope in enabled:
        # Pre-composition retained work belongs to the formerly selected general
        # envelope. Keep its IDs, snapshots, retries and publication observations.
        local = branches.get(key)
        if local is None:
            local = ({k: deepcopy(v) for k, v in progress.items()
                      if k not in {'steps', 'state', 'authored_branches', 'selected_rounds'}}
                     if key == SEQUENCE_REQUEST else {'errors': {}, 'dependencies': {}})
        local['steps'] = {sid: step for sid, step in progress['steps'].items()
                          if step['metadata'].get('authored_envelope', SEQUENCE_REQUEST) == key}
        await _plan(session, root, local, cls.model_validate(envelope), retry=retry,
                    branch=key if key == REQUEST else None)
        for step in local['steps'].values():
            step['metadata']['authored_envelope'] = key
        progress['steps'].update(local.pop('steps'))
        branches[key] = local
    for field in ('errors', 'dependencies'):
        progress[field] = {key + ':' + item: value for key, branch in branches.items()
                           for item, value in branch.get(field, {}).items()}


async def _plan(session, root, progress, request, *, retry=False, branch=None):
    if isinstance(request, SequenceDesignRequest) and request.schema_version == 2:
        return await _plan_invocations(session, root, progress, request)
    from services.binder_diagnostic_selection import declared_targets
    from services.binder_round_inputs import candidate_roles, requires_design, design_request, prediction_request
    from services.job_requests import normalize_job_request
    root_designs = list(await session.scalars(
        select(Design).where(Design.job_id == root.id).order_by(Design.id)))
    if isinstance(request, BinderRoundRequest) and not root_designs:
        from services.rfd4_proteina_results import has_native_publication
        if (
            has_native_publication(root)
            or bool((root.provenance or {}).get('native_generation_publication'))
            or 'selection' in progress
        ):
            return await _plan_invocations(
                session,
                root,
                progress,
                request,
                round_plan=_binder_round_to_selected_plan(root, request),
                branch=branch,
            )
    sources = [(root, design, design.id, None) for design in root_designs]
    # Only the exact sequence-design owners in this round contribute descendants.
    for child in await session.scalars(select(Job).where(
            Job.provenance[STEP]['root_job_id'].as_string() == root.id,
            Job.provenance[STEP]['stage'].as_string() == 'sequence_design', Job.status == 'completed')):
        metadata = child.provenance[STEP]
        if metadata.get('round_id') or (branch and metadata.get('authored_envelope') != branch):
            continue
        for design in await session.scalars(select(Design).where(Design.job_id == child.id).order_by(Design.id)):
            sources.append((child, design, metadata['backbone_design_id'], metadata))
    general = isinstance(request, SequenceDesignRequest)
    if general:
        sources = [item for item in sources if item[0].id == root.id]
    targets = None
    for owner, design, backbone_id, prior in sources:
        if design.id in progress['errors'] and not retry:
            continue
        try:
            is_backbone = True if general else requires_design(owner, design)
            stage = 'sequence_design' if is_backbone else 'prediction'
            binder, target = ([], []) if general else (
                candidate_roles(owner, design, request) if prior is None else (
                    list(prior['binder_chains']), list(prior['target_chains'])))
            if stage == 'prediction' and targets is None:
                targets = await declared_targets(root, session)
                if not targets:
                    raise ValueError('No independently declared target input is available')
            stage_targets = [None] if is_backbone else targets
            if not is_backbone:
                # Native CSV exports belong to explicit producing candidates;
                # do not cross-predict unrelated batch rows or cropped states.
                stage_targets = [t for t in stage_targets if not t.get('source_design_ids')
                                 or backbone_id in t['source_design_ids']]
                if not stage_targets:
                    raise ValueError('No independently declared target input is available for this candidate')
            multi = not general and request.schema_version == 2
            stages = [request] if general else (request.design_stages if is_backbone else request.prediction_stages)
            for settings in stages:
                samples = settings.params.get('num_parallel_jobs', 1) or 1
                for target_source in stage_targets:
                    base_request = None
                    binding = {}
                    for sample in range(samples):
                        step_id = identity(root.id if branch is None else root.id + ':' + branch,
                                stage, design.id, target_source, sample,
                                model_id=settings.model_id if multi else None)
                        error_key = step_id if multi else design.id
                        if error_key in progress['errors'] and not retry:
                            continue
                        if step_id in progress['steps']:
                            continue
                        try:
                            metadata = {'schema_version': 1, 'step_id': step_id, 'stage': stage,
                                'root_job_id': root.id, 'source_job_id': owner.id, 'source_design_id': design.id,
                                'backbone_design_id': backbone_id,
                                'candidate_key': (prior or {}).get('candidate_key') or
                                    (design.provenance or {}).get('candidate_key') or
                                    (design.provenance or {}).get('producer_candidate_key'),
                                'target_state': target_source.get('name') if target_source else None,
                                'binder_chains': binder, 'target_chains': target, 'sample_index': sample}
                            if multi:
                                metadata.update(model_id=settings.model_id,
                                    designer_model_id=settings.model_id if is_backbone else (prior or {}).get('model_id'))
                            if base_request is None:
                                # Resolve immutable inputs only when this pair needs work.
                                # Outputs/step identity stay private to every child below.
                                if general:
                                    from services.sequence_round_inputs import design_request as general_design_request
                                    base_request, binding = general_design_request(root, owner, design, request)
                                elif is_backbone:
                                    base_request = design_request(root, owner, design, request, binder, target, settings=settings)
                                else:
                                    base_request, binding = prediction_request(root, owner, design, request, binder, target, target_source, settings=settings)
                            child_request = base_request.model_copy(deep=True)
                            metadata.update(deepcopy(binding))
                            child_request.name = f'binder-round-{step_id}'
                            child_request.params['num_parallel_jobs'] = 1
                            child_request.binder_round_step = BinderRoundStepReference(root_job_id=root.id, step_id=step_id)
                            child_request = normalize_job_request(child_request)
                            progress['steps'][step_id] = {'metadata': metadata,
                                'request': child_request.model_dump(mode='json'), 'state': 'prepared', 'job_id': None}
                            progress['errors'].pop(error_key, None)
                        except (ValueError, OSError, HTTPException) as exc:
                            if not multi:
                                raise
                            progress['errors'][error_key] = f'{settings.model_id}: {exc.detail if isinstance(exc, HTTPException) else exc}'
            progress['errors'].pop(design.id, None)
        except (ValueError, OSError, HTTPException) as exc:
            progress['errors'][design.id] = str(exc.detail if isinstance(exc, HTTPException) else exc)


async def refresh_md_retry(session, replacement):
    if replacement['metadata'].get('route') != 'md_native':
        return
    from services.md.native_launch import _compile_native_preview, _native_md_job_request
    from services.md.starting_structures import MdLaunchRequest
    launch = MdLaunchRequest.model_validate(replacement['metadata']['md_launch_request'])
    launch.intent.name = replacement['request']['name']
    launch.intent.launch_context_id = None
    preview, resolved, resolver = await _compile_native_preview(launch.intent, session)
    try:
        launch.preview_digest = preview.preview_digest
        request = _native_md_job_request(launch, preview, resolved, md_input_resolver=resolver)
        request.binder_round_step = BinderRoundStepReference.model_validate(replacement['request']['binder_round_step'])
        replacement['request'] = request.model_dump(mode='json')
        replacement['metadata']['md_launch_request'] = launch.model_dump(mode='json')
        replacement['metadata']['md_preview'] = preview.model_dump(mode='json')
        # Existing remote review remains explicit; a replacement is a new attempt.
        replacement['metadata'].pop('approved_md_preview_digest', None)
    finally:
        if resolved is not None:
            resolved.close()


async def reconcile_round(session, experiment_session, root_id, *, retry=False):
    """Recovery tick; generation completion and native result rows are immutable."""
    root = await lock_root(session, root_id)
    request_type, envelope = requested_envelope(root.provenance or {})
    if envelope is None:
        await session.rollback()
        return await read_round(session, root_id)
    progress = progress_of(root)
    if not retry and progress['state'] in {'completed', 'completed_with_errors', 'cancelled', 'generation_only'}:
        await session.rollback()
        return await read_round(session, root_id)
    await refresh_children(session, root_id, progress)
    if retry:
        # Explicit retries create new ordinary Jobs from the retained settings;
        # failed/cancelled observations and their source generation stay intact.
        for old_id, old in list(progress['steps'].items()):
            if old.get('superseded_by'):
                continue
            child = await session.get(Job, old['job_id']) if old.get('job_id') else None
            if child is None or child.status not in {'failed', 'cancelled'}:
                continue
            new_id = str(uuid.uuid5(uuid.NAMESPACE_URL, 'bms:binder-round:retry:' + old_id))
            replacement = deepcopy(old)
            replacement.update(state='prepared', job_id=None)
            replacement.pop('review', None)
            replacement.pop('error', None)
            replacement['metadata'].update(step_id=new_id, retry_of_job_id=child.id, retry_of_step_id=old_id)
            replacement['request'].update(name=f'binder-round-{new_id}', launch_context_id=None,
                execution_plan_approval=None, binder_round_step={'root_job_id': root_id, 'step_id': new_id})
            for key in ('workflow_adapter', '_global_resource_admission', '_global_dispatch_authority'):
                replacement['request']['params'].pop(key, None)
            await refresh_md_retry(session, replacement)
            progress['steps'][new_id] = replacement
            old['superseded_by'] = new_id
    if not envelope['enabled'] or root.status != 'completed':
        progress['state'] = 'generation_only' if not envelope['enabled'] else (
            root.status if root.status in {'failed', 'cancelled'} else 'waiting_generation')
        save(root, progress)
        await session.commit()
        return await read_round(session, root_id)
    await plan_authored_envelopes(session, root, progress, retry=retry)
    save(root, progress)
    # Retained input snapshots and requested settings survive a failed submit or
    # cancellation. The existing submission owner is responsible for commits.
    await session.commit()
    for step_id in list(progress['steps']):
        root = await lock_root(session, root_id)
        progress = progress_of(root)
        step = progress['steps'][step_id]
        existing = await session.scalar(select(Job).where(
            Job.provenance[STEP]['root_job_id'].as_string() == root_id,
            Job.provenance[STEP]['step_id'].as_string() == step_id))
        if existing is not None:
            step.update(job_id=existing.id, state=existing.status)
            save(root, progress)
            await session.commit()
            continue
        if step.get('superseded_by') or root.status != 'completed' or step['state'] == 'review_required' or (step['state'] == 'error' and not retry):
            await session.rollback()
            continue
        outcome, tasks = await submit_step(session, experiment_session, step,
            destination=(root.provenance or {}).get('launch_context_id'),
            context={'root_job_id': root_id, 'binder_round_step_id': step_id})
        root = await lock_root(session, root_id)
        progress = progress_of(root)
        progress['steps'][step_id].update(outcome)
        save(root, progress)
        await session.commit()
        # Canonical Jobs are scheduler-visible already. Preserve any ordinary
        # owner's post-commit background work when invoked outside an HTTP route.
        await tasks()
    root = await lock_root(session, root_id)
    progress = progress_of(root)
    await refresh_children(session, root_id, progress)
    await plan_authored_envelopes(session, root, progress, retry=retry)
    progress['state'] = round_state(progress)
    save(root, progress)
    await session.commit()
    return await read_round(session, root_id)


async def reconcile_selected(session, experiments, root_id, round_id, *, retry=False):
    from services import binder_round as rounds
    from services.binder_selected_round import KEY, plan, read_selected, output_refs
    root = await lock_root(session, root_id)
    progress = rounds.progress_of(root)
    retained = next((r for r in progress.get(KEY, []) if r['round_id'] == round_id), None)
    if retained is None:
        raise HTTPException(404, 'Selected round not found')
    if not retry and retained['state'] in {'completed', 'completed_with_errors'}:
        await session.rollback()
        root = await session.get(Job, root_id)
        return (await read_selected(session, root, round_id=round_id))[0]
    await rounds.refresh_children(session, root_id, retained)
    if retry:
        retained.pop('outputs_retained', None)
        retained['errors'] = {}
        for old_id, step in list(retained['steps'].items()):
            child = await session.get(Job, step['job_id']) if step.get('job_id') else None
            if step.get('superseded_by') or child is None or child.status not in {'failed', 'cancelled'}:
                continue
            identity = str(uuid.uuid5(uuid.NAMESPACE_URL, 'bms:selected-round:retry:' + old_id))
            replacement = deepcopy(step)
            replacement.update(state='prepared', job_id=None, outputs=[])
            for key in ('review', 'error'):
                replacement.pop(key, None)
            replacement['metadata'].update(step_id=identity, retry_of_step_id=old_id, retry_of_job_id=child.id)
            replacement['request'].update(name=f'binder-round-{identity}', launch_context_id=None,
                execution_plan_approval=None, binder_round_step={'root_job_id': root_id, 'step_id': identity})
            for key in ('workflow_adapter', '_global_resource_admission', '_global_dispatch_authority'):
                replacement['request']['params'].pop(key, None)
            await refresh_md_retry(session, replacement)
            step['superseded_by'] = identity
            retained['steps'][identity] = replacement
    await plan(session, root, retained)
    rounds.save(root, progress)
    await session.commit()
    for identity in list(retained['steps']):
        root = await rounds.lock_root(session, root_id)
        progress = rounds.progress_of(root)
        retained = next(r for r in progress[KEY] if r['round_id'] == round_id)
        step = retained['steps'][identity]
        child = await session.scalar(select(Job).where(Job.provenance[rounds.STEP]['root_job_id'].as_string() == root_id,
            Job.provenance[rounds.STEP]['step_id'].as_string() == identity))
        if child:
            step.update(job_id=child.id, state=child.status)
            rounds.save(root, progress)
            await session.commit()
            continue
        if step.get('superseded_by') or step['state'] == 'review_required' or (step['state'] == 'error' and not retry):
            await session.rollback()
            continue
        outcome, tasks = await rounds.submit_step(session, experiments, step,
            destination=retained['request']['launch_context_id'],
            context={'operation': 'round', 'root_job_id': root_id, 'round_id': round_id,
                     'binder_round_step_id': identity, 'source_job_id': retained['source_job_id']})
        root = await rounds.lock_root(session, root_id)
        progress = rounds.progress_of(root)
        retained = next(r for r in progress[KEY] if r['round_id'] == round_id)
        retained['steps'][identity].update(outcome)
        rounds.save(root, progress)
        await session.commit()
        await tasks()
    root = await rounds.lock_root(session, root_id)
    progress = rounds.progress_of(root)
    retained = next(r for r in progress[KEY] if r['round_id'] == round_id)
    await rounds.refresh_children(session, root_id, retained)
    # A predecessor may have completed during submission. Retain its newly
    # expanded successors now; prepared children remain scheduler-recoverable.
    await plan(session, root, retained)
    retained['state'] = rounds.round_state(retained)
    if retained['state'] in {'completed', 'completed_with_errors'}:
        # Freeze leaf output references too, so terminal GET never needs source
        # bytes. Missing leaf publication is an observation, not a new gate.
        for step in retained['steps'].values():
            if not step.get('job_id') or step.get('outputs'):
                continue
            child = await session.get(Job, step['job_id'])
            try:
                step['outputs'] = await output_refs(session, child)
            except (ValueError, OSError, HTTPException) as exc:
                step['publication_error'] = str(exc.detail if isinstance(exc, HTTPException) else exc)
        retained['outputs_retained'] = True
    rounds.save(root, progress)
    await session.commit()
    return (await read_selected(session, root, round_id=round_id))[0]


class _JsonBoolTrue(ColumnElement[bool]):
    """Portable JSON boolean == true predicate preserving SQLite partial-index match."""

    type = Boolean()
    inherit_cache = True
    _traverse_internals = [("expr", InternalTraversal.dp_clauseelement)]

    def __init__(self, expr: ColumnElement[Any]) -> None:
        self.expr = expr


@compiles(_JsonBoolTrue)
@compiles(_JsonBoolTrue, "sqlite")
def _compile_json_bool_true_sqlite(element: _JsonBoolTrue, compiler, **kw) -> str:
    return f"{compiler.process(element.expr, **kw)} = 1"


@compiles(_JsonBoolTrue, "postgresql")
def _compile_json_bool_true_postgresql(element: _JsonBoolTrue, compiler, **kw) -> str:
    return f"({compiler.process(element.expr, **kw)} IN ('true', '1'))"


def binder_recovery_roots_query():
    from sqlalchemy import func, literal_column, or_
    from db_dialect import json_text

    return select(Job.id).where(
        Job.status == literal_column("'completed'"),
        or_(
            _JsonBoolTrue(json_text(Job.provenance, "binder_round_request", "enabled")),
            _JsonBoolTrue(json_text(Job.provenance, "sequence_design_request", "enabled")),
        ),
        func.coalesce(json_text(Job.provenance, PROGRESS, "state"), "pending").not_in(
            ["completed", "completed_with_errors", "cancelled", "generation_only"]
        ),
    )


def binder_recovery_predictions_query():
    from sqlalchemy import literal_column
    from db_dialect import json_text

    return select(Job.id).where(
        Job.status == literal_column("'completed'"),
        json_text(Job.provenance, "binder_round_step", "stage") == literal_column("'prediction'"),
    )


def binder_recovery_selected_query():
    from db_dialect import json_text

    return select(Job.id, Job.provenance).where(
        json_text(Job.provenance, "binder_round_progress", "selected_rounds").is_not(None)
    )


def binder_recovery_compacted_progress_query():
    from db_dialect import json_text
    from services.storage_blobs import BLOB_REF_KEY

    return select(Job.id, Job.provenance).where(
        _JsonBoolTrue(json_text(Job.provenance, PROGRESS, BLOB_REF_KEY))
    )


async def recover_rounds(session_factory, experiment_session_factory):
    """Existing scheduler recovery, including remote-return completion."""
    from services.analysis_autorun import recently_settled, schedule_viewer_minimum_analyses_for_job
    async with session_factory() as session:
        roots = list(await session.scalars(binder_recovery_roots_query()))
        predictions = list(await session.scalars(binder_recovery_predictions_query()))
    for child_id in predictions:
        if recently_settled(child_id):
            continue
        try:
            schedule_viewer_minimum_analyses_for_job(child_id)
        except Exception:
            logger.exception('Binder prediction analysis recovery failed for %s', child_id)
    from services.storage_blobs import hydrate_if_blob_ref
    async with session_factory() as session:
        selected_rows = list((await session.execute(binder_recovery_selected_query())).all())
        seen_selected_ids = {job_id for job_id, _ in selected_rows}
        compacted_rows = (await session.execute(binder_recovery_compacted_progress_query())).all()
        for job_id, prov in compacted_rows:
            if job_id not in seen_selected_ids:
                selected_rows.append((job_id, prov))
                seen_selected_ids.add(job_id)
        selected = []
        for job_id, prov in selected_rows:
            hydrated = hydrate_if_blob_ref((prov or {}).get(PROGRESS))
            if not isinstance(hydrated, dict):
                continue
            for r in hydrated.get('selected_rounds', []):
                if isinstance(r, dict) and r.get('state') not in {'completed', 'completed_with_errors'}:
                    selected.append((job_id, r['round_id']))
    from services.binder_selected_round import reconcile
    for root_id, round_id in selected:
        try:
            async with session_factory() as session, experiment_session_factory() as experiments:
                await reconcile(session, experiments, root_id, round_id)
        except Exception:
            logger.exception('Selected binder round recovery failed for %s', round_id)
    for root_id in roots:
        try:
            async with session_factory() as session, experiment_session_factory() as experiments:
                await reconcile_round(session, experiments, root_id)
        except Exception:
            logger.exception('Binder round recovery failed for %s', root_id)
