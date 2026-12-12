"""Small selected-operation boundary; no antibody modality or workflow fallback."""
from typing import Any, Literal
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from schemas import SelectedRoundRequest
from database import Job, get_session
from experiment_database import get_experiment_session
from services.binder_continuation import individual_model_requests, model_request, resolve_selection, resolve_candidate_documents, snapshot_selection
from services.binder_diagnostic_selection import CandidateDocument
from services.frustratometer.settings import default_settings as default_frustratometer_settings, normalize_settings as normalize_frustratometer_settings

router = APIRouter()


@router.get('/{job_id}/round')
async def get_round(job_id: str, round_id: str | None = None, session: AsyncSession = Depends(get_session)):
    from services.binder_round import read_round
    from services.binder_continuation import resolve_root
    _, root = await resolve_root(session, job_id)
    return await read_round(session, root.id, round_id=round_id)


@router.post('/{job_id}/round/retry')
async def retry_round(job_id: str, round_id: str | None = None, session: AsyncSession = Depends(get_session),
                      experiment_session: AsyncSession = Depends(get_experiment_session)):
    if round_id is not None:
        from services.binder_continuation import resolve_root
        from services.binder_selected_round import reconcile
        _, root = await resolve_root(session, job_id)
        return await reconcile(session, experiment_session, root.id, round_id, retry=True)
    from services.binder_round import reconcile_round
    return await reconcile_round(session, experiment_session, job_id, retry=True)


class PaidRoundApproval(BaseModel):
    model_config = ConfigDict(extra='forbid')
    approved_estimate_fingerprint: str = Field(min_length=1)


@router.post('/{job_id}/round/{round_id}/steps/{step_id}/paid-approval')
async def approve_paid_round_step(job_id: str, round_id: str, step_id: str, approval: PaidRoundApproval,
                                 session: AsyncSession = Depends(get_session),
                                 experiment_session: AsyncSession = Depends(get_experiment_session)):
    from services import binder_round as rounds
    from services.binder_continuation import resolve_root
    _, source_root = await resolve_root(session, job_id)
    root_id = source_root.id
    root = await rounds.lock_root(session, root_id)
    progress = rounds.progress_of(root)
    retained = next((r for r in progress.get('selected_rounds', []) if r['round_id'] == round_id), None)
    if retained is None and progress.get('round_id') == round_id:
        retained = progress
    step = (retained or {}).get('steps', {}).get(step_id)
    if step is None or step['metadata'].get('route') != 'boltz_api':
        raise HTTPException(404, 'Paid round step not found')
    if not step.get('job_id'):
        step['metadata']['approved_estimate_fingerprint'] = approval.approved_estimate_fingerprint
        step.update(state='prepared')
        step.pop('error', None)
        step.pop('review', None)
        retained['state'] = 'running'
        rounds.save(root, progress)
        await session.commit()
    else:
        await session.rollback()
    if retained is progress:
        return await rounds.reconcile_round(session, experiment_session, root_id)
    return await rounds.reconcile_selected(session, experiment_session, root_id, round_id)


class MdRoundApproval(BaseModel):
    model_config = ConfigDict(extra='forbid')
    preview_digest: str = Field(pattern=r'^[0-9a-f]{64}$')


@router.post('/{job_id}/round/{round_id}/steps/{step_id}/md-approval')
async def approve_md_round_step(job_id: str, round_id: str, step_id: str, approval: MdRoundApproval,
                               session: AsyncSession = Depends(get_session),
                               experiment_session: AsyncSession = Depends(get_experiment_session)):
    from services import binder_round as rounds
    from services.binder_continuation import resolve_root
    _, source_root = await resolve_root(session, job_id)
    root_id = source_root.id
    root = await rounds.lock_root(session, root_id)
    progress = rounds.progress_of(root)
    retained = next((r for r in progress.get('selected_rounds', []) if r['round_id'] == round_id), None)
    if retained is None and progress.get('round_id') == round_id:
        retained = progress
    step = (retained or {}).get('steps', {}).get(step_id)
    if step is None or step['metadata'].get('route') != 'md_native':
        raise HTTPException(404, 'MD round step not found')
    if approval.preview_digest != step['metadata']['md_launch_request']['preview_digest']:
        raise HTTPException(409, 'MD round preview changed')
    if not step.get('job_id'):
        step['metadata']['approved_md_preview_digest'] = approval.preview_digest
        step.update(state='prepared')
        step.pop('error', None)
        step.pop('review', None)
        retained['state'] = 'running'
        rounds.save(root, progress)
        await session.commit()
    else:
        await session.rollback()
    if retained is progress:
        return await rounds.reconcile_round(session, experiment_session, root_id)
    return await rounds.reconcile_selected(session, experiment_session, root_id, round_id)


class NativeSource(BaseModel):
    model_config = ConfigDict(extra='forbid')
    job_id: str
    artifact_id: str


class SelectedOperationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source_job_id: str
    design_ids: list[str] = Field(default_factory=list)
    native_sources: list[NativeSource] = Field(default_factory=list)
    operation: Literal['refine', 'caliby', 'pytorch_frustratometer', 'fampnn', 'proteinmpnn', 'protonpottsmpnn', 'predict_boltz2', 'predict_protenix', 'predict_opendde']
    params: dict[str, Any] = Field(default_factory=dict)
    frustratometer_settings: dict[str, Any] | None = None
    execution_target_id: str | None = None
    candidate_documents: dict[str, CandidateDocument] = Field(default_factory=dict)
    launch_context_id: str | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=255)


async def _launch_selected(request: SelectedOperationRequest, background_tasks: BackgroundTasks,
                          session: AsyncSession = Depends(get_session),
                          experiment_session: AsyncSession = Depends(get_experiment_session)):
    from routers.job_results import get_job
    from services.job_submission import submit_job
    if not request.design_ids and not request.native_sources:
        raise HTTPException(422, 'Select at least one Design or native source')
    source, root, designs = await resolve_selection(session, request.source_job_id, request.design_ids)
    try:
        from services.binder_native_selection import resolve_native_sources
        documents = await resolve_candidate_documents(session, designs, request.candidate_documents)
        native = await resolve_native_sources(session, root, request.native_sources)
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc
    if request.operation == 'pytorch_frustratometer':
        from services.frustratometer.jobs import submit_selected_binder_frustratometer
        if request.params:
            raise HTTPException(422, 'PyTorch Frustratometer uses its model-owned frustratometer_settings')
        try:
            norm_settings = default_frustratometer_settings() if request.frustratometer_settings is None else normalize_frustratometer_settings(request.frustratometer_settings)
            launched = await submit_selected_binder_frustratometer(
                session,
                experiment_session,
                background_tasks,
                source_job=source,
                root_job=root,
                designs=designs,
                candidate_documents=documents,
                native_sources=native,
                settings=norm_settings,
                execution_target_id=request.execution_target_id,
                launch_context_id=request.launch_context_id,
                idempotency_key=request.idempotency_key,
            )
        except (ValueError, OSError) as exc:
            await session.rollback()
            raise HTTPException(422, str(exc)) from exc
    else:
        if request.frustratometer_settings is not None:
            raise HTTPException(422, 'Frustratometer settings belong to the pytorch_frustratometer operation')
        try:
            directory = snapshot_selection(source, root, designs, candidate_documents=documents, native_sources=native)
        except (ValueError, OSError) as exc:
            raise HTTPException(422, str(exc)) from exc
        job = model_request(operation=request.operation, params=request.params,
                            source=source, root=root, selection_dir=directory,
                            execution_target_id=request.execution_target_id)
        requests = individual_model_requests(job, request.operation, directory)
        response_context = {'source_job_id': source.id, 'root_job_id': root.id,
                            'operation': request.operation, 'selected_design_count': len(designs), 'selected_native_count': len(native)}
        from services.job_submission import submit_selected_child_jobs
        launched = await submit_selected_child_jobs(
            requests, background_tasks, session, experiment_session,
            destination_launch_context_id=request.launch_context_id,
            # Reusable input custody is not a fresh Job submission identity.
            idempotency_key=request.idempotency_key or str(uuid.uuid4()), response_context=response_context)
    return {'source_job_id': source.id, 'root_job_id': root.id,
            'operation': request.operation, 'selected_design_count': len(designs), 'selected_native_count': len(native),
            'launched_jobs': launched}


@router.post('/selected', status_code=201)
async def launch_selected(request: SelectedRoundRequest | SelectedOperationRequest, background_tasks: BackgroundTasks,
                          session: AsyncSession = Depends(get_session),
                          experiment_session: AsyncSession = Depends(get_experiment_session)):
    if isinstance(request, SelectedRoundRequest):
        from services.binder_selected_round import submit, response
        try:
            retained = await submit(session, experiment_session, request)
            return await response(session, retained)
        except (ValueError, OSError) as exc:
            await session.rollback()
            raise HTTPException(422, str(exc)) from exc
    if not request.launch_context_id or not request.idempotency_key:
        return await _launch_selected(request, background_tasks, session, experiment_session)
    from fastapi.encoders import jsonable_encoder
    from services.global_experiments.workflow_setups import _claim, _replay, _request_digest
    from experiment_services import ExperimentServiceError
    from routers.projects import _service_error
    scope = f'binder-selected:{request.launch_context_id}'
    digest = _request_digest(request.model_dump(mode='json'))
    try:
        replay = await _replay(experiment_session, scope=scope, key=request.idempotency_key, request_sha256=digest)
        if replay is not None:
            if replay['status'] == 409:
                raise HTTPException(409, replay['body'])
            return replay['body']
        try:
            body = await _launch_selected(request, background_tasks, session, experiment_session)
            status = 201
        except HTTPException as exc:
            if not (exc.status_code == 409 and isinstance(exc.detail, dict)
                    and exc.detail.get('code') == 'remote_prepared_job_review_required'):
                raise
            status, body = 409, exc.detail
        body = jsonable_encoder(body)
        await _claim(experiment_session, scope=scope, key=request.idempotency_key, request_sha256=digest,
                     result_resource_id=request.launch_context_id, response={'status': status, 'body': body})
        await experiment_session.commit()
        if status == 409:
            raise HTTPException(409, body)
        return body
    except ExperimentServiceError as exc:
        await experiment_session.rollback()
        raise _service_error(exc) from exc
