"""Exact native and Project-retained family alignment result readers."""
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from database import Job, JobArtifact, get_session
from experiment_database import get_experiment_session
from experiment_models import ExperimentArtifact, ExperimentExternalEntityReceipt, ExperimentResource, ExperimentAggregateHead, ExperimentRevision
from experiment_services import ExperimentServiceError, ValidationFailure, create_dataset, load_experiment_json, save_dataset_revision, sha256_text, verify_experiment_json_digest
from molbio_database import get_molbio_session
from routers._project_auth import _error, _operator_principal, _require_mutation_owner
from services.family_msa.sources import browse_dataset_resources, freeze_dataset_resources, resolve_molecular_member, resolve_design_member
from services.family_msa.publication import CustodyError, retained_path
from services.family_msa.read_model import alignment_document
from services.family_msa.results import (
    comparison_roster,
    document,
    native_output_check,
    project_result_data,
    reference_similarity_document,
    unavailable,
)
from services.family_msa.shared import SharedState
from services.global_experiments.adapters import AdapterError, _read_verified_file, _resolve_persisted_job_result_root_compat, registry
from services.global_experiments.result_surfaces import _acknowledgement, _validate_persisted_authority

router = APIRouter(prefix='/api/family-msa', tags=['family-msa-results'])


@router.get('/projects/{project_id}/receipts')
async def list_project_alignments(request: Request, project_id: str, after: str = '',
                                  session: AsyncSession = Depends(get_experiment_session)):
    """Page existing Project receipts, without creating computation records."""
    await _require_mutation_owner(request, session, resource_id=project_id)
    rows = (await session.scalars(select(ExperimentExternalEntityReceipt).where(
        ExperimentExternalEntityReceipt.workspace_id == project_id,
        ExperimentExternalEntityReceipt.entity_kind.in_(('family_msa_job_result', 'family_msa_import')),
        ExperimentExternalEntityReceipt.id > after,
    ).order_by(ExperimentExternalEntityReceipt.id).limit(101))).all()
    page = rows[:100]
    items = []
    for row in page:
        item = {'receipt_id': row.id, 'entity_kind': row.entity_kind,
                'availability': row.availability, 'created_at': row.created_at}
        try:
            entries, read = await project_result_data(session, project_id, row.id)
            receipts = [entry for entry in entries if entry['role'] == 'receipt']
            if len(receipts) != 1:
                raise ValueError('missing receipt')
            from services.family_msa.execution import _hydrate_blob_tree
            native = _hydrate_blob_tree(json.loads(await read(receipts[0]['id'])))
            roster = native['requested']['roster']
            labels = [r['header'] for r in roster['rows'][:3]]
            item['label'] = ' / '.join(label[:100] for label in labels)
            if len(roster['rows']) > 3:
                item['label'] += f" / +{len(roster['rows']) - 3} more"
            item['row_count'] = len(roster['rows'])
            item['molecule'] = roster.get('molecule')
        except (HTTPException, ValueError, KeyError, TypeError, UnicodeError):
            # A damaged result remains visible and retryable; never fabricate a
            # label or hide the rest of the Project's retained results.
            item['summary_unavailable'] = True
        items.append(item)
    return {'items': items, 'next_cursor': page[-1].id if len(rows) > 100 else None}


@router.get('/settings-schema')
async def settings_schema():
    """The request owner's schema is the shared settings inventory."""
    from bms_alignment import AlignmentRequest
    return AlignmentRequest.model_json_schema()


class SourceReceipt(BaseModel):
    receipt_id: str
    entity_kind: str
    entity_id: str
    adapter_id: str
    revision: str | None
    content_digest: str | None
    availability: str


class SourceOccurrence(BaseModel):
    ordinal: int
    role: str
    member_identity: str
    member_sha256: str
    media_type: str | None
    value: Any
    receipt: SourceReceipt | None
    ancestry: dict[str, Any]


class ResourcePage(BaseModel):
    schema_name: str = Field(alias='schema')
    project_id: str
    dataset_id: str
    revision_id: str
    revision_sha256: str
    items: list[SourceOccurrence]
    offset: int
    limit: int
    total: int
    next_offset: int | None


class ResourceSelection(BaseModel):
    schema_name: str = Field(alias='schema')
    project_id: str
    dataset_id: str
    revision_id: str
    revision_sha256: str
    members: list[SourceOccurrence]


class FreezeRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ordinals: list[StrictInt] | None = None


class ResolvedMember(BaseModel):
    schema_name: str = Field(alias='schema')
    project_id: str
    dataset_id: str
    revision_id: str
    revision_sha256: str
    ordinal: int
    member_identity: str
    member_sha256: str
    status: str
    reason: str | None = None
    source_kind: str | None = None
    source_identity: str | None = None
    source_digest: str | None = None
    molecule: str | None = None
    label: str | None = None
    start: int | None = None
    end: int | None = None
    sequence: str | None = None
    source_positions: list[int] | None = None
    structure_residue_map: dict[str, Any] | None = None
    chain: str | None = None
    chains: list[dict[str, Any]] | None = None


SOURCE_PATH = '/projects/{project_id}/datasets/{dataset_id}/revisions/{revision_id}'


@router.get(SOURCE_PATH + '/resources', response_model=ResourcePage)
async def source_resources(request: Request, project_id: str, dataset_id: str, revision_id: str,
                           offset: int = 0, limit: int = 50,
                           session: AsyncSession = Depends(get_experiment_session)):
    await _require_mutation_owner(request, session, resource_id=project_id)
    try:
        return await browse_dataset_resources(session, project_id=project_id, dataset_id=dataset_id,
                                              revision_id=revision_id, offset=offset, limit=limit)
    except ExperimentServiceError as exc:
        raise _error(exc) from exc


@router.post(SOURCE_PATH + '/resources/freeze', response_model=ResourceSelection)
async def source_freeze(request: Request, project_id: str, dataset_id: str, revision_id: str,
                        payload: FreezeRequest, session: AsyncSession = Depends(get_experiment_session)):
    """Return an immutable selection value; the Project draft owner persists it."""
    await _require_mutation_owner(request, session, resource_id=project_id)
    try:
        return await freeze_dataset_resources(session, project_id=project_id, dataset_id=dataset_id,
                                              revision_id=revision_id, ordinals=payload.ordinals)
    except ExperimentServiceError as exc:
        raise _error(exc) from exc


@router.get(SOURCE_PATH + '/resources/{ordinal}/molecular', response_model=ResolvedMember)
async def source_molecular(request: Request, project_id: str, dataset_id: str, revision_id: str,
                           ordinal: int, start: int | None = None, end: int | None = None,
                           session: AsyncSession = Depends(get_experiment_session),
                           core: AsyncSession = Depends(get_session),
                           molbio: AsyncSession = Depends(get_molbio_session)):
    await _require_mutation_owner(request, session, resource_id=project_id)
    try:
        return await resolve_molecular_member(session, core, molbio, project_id=project_id,
            dataset_id=dataset_id, revision_id=revision_id, ordinal=ordinal, start=start, end=end)
    except ExperimentServiceError as exc:
        raise _error(exc) from exc


@router.get(SOURCE_PATH + '/resources/{ordinal}/design', response_model=ResolvedMember)
async def source_design(request: Request, project_id: str, dataset_id: str, revision_id: str,
                        ordinal: int, chain: str | None = None, start: int | None = None, end: int | None = None,
                        session: AsyncSession = Depends(get_experiment_session), core: AsyncSession = Depends(get_session)):
    await _require_mutation_owner(request, session, resource_id=project_id)
    try:
        return await resolve_design_member(session, core, project_id=project_id, dataset_id=dataset_id, revision_id=revision_id, ordinal=ordinal, chain=chain, start=start, end=end)
    except ExperimentServiceError as exc:
        raise _error(exc) from exc


async def job_result(request, session, job_id):
    # Jobs have no per-user ownership model. Restrict this new scientific reader
    # to the established application operator boundary instead of inventing one.
    _operator_principal(request)
    job = await session.get(Job, job_id)
    if not job or job.model_id not in ('family_msa_protein', 'family_msa_nucleic') or job.mode != 'family_msa':
        raise HTTPException(404, detail='Result not found')
    try:
        receipt = await registry.get(f'bms.family-msa.{job.model_id}.adapter.v1').verify(session, job_id)
    except AdapterError as exc:
        raise unavailable(exc) from exc
    meta = receipt['metadata']
    entries = [{'id': meta['manifest_artifact_id'], 'role': 'result_manifest'}] + meta['artifacts']
    async def read(ident):
        if ident not in {x['id'] for x in entries}:
            raise HTTPException(404, detail='Artifact not found')
        artifact = await session.get(JobArtifact, ident)
        if artifact is None or artifact.owner_job_id != job_id:
            raise HTTPException(404, detail='Artifact not found')
        try:
            _, data = _read_verified_file(artifact.storage_path, artifact.sha256, artifact.bytes, canonical_root=_resolve_persisted_job_result_root_compat(job))
        except AdapterError as exc:
            raise unavailable(exc) from exc
        return data
    return entries, read


async def project_result(request, session, project_id, receipt_id):
    await _require_mutation_owner(request, session, resource_id=project_id)
    return await project_result_data(session, project_id, receipt_id)


def listing(entries):
    return {'artifacts': [{'id': x['id'], 'role': x['role'], 'logical_path': x.get('logical_path')} for x in entries]}


@router.get('/jobs/{job_id}')
async def get_job(request: Request, job_id: str, session: AsyncSession = Depends(get_session)):
    entries, _ = await job_result(request, session, job_id)
    return listing(entries)


@router.get('/jobs/{job_id}/artifacts/{artifact_id}')
async def get_job_artifact(request: Request, job_id: str, artifact_id: str, session: AsyncSession = Depends(get_session)):
    _, read = await job_result(request, session, job_id)
    return Response(await read(artifact_id), media_type='application/octet-stream', headers={'Content-Disposition': 'attachment'})


@router.get('/jobs/{job_id}/documents/{artifact_id}')
async def get_job_document(request: Request, job_id: str, artifact_id: str, session: AsyncSession = Depends(get_session)):
    entries, read = await job_result(request, session, job_id)
    return await document(entries, read, artifact_id)


@router.get('/jobs/{job_id}/documents/{artifact_id}/similarity')
async def get_job_document_similarity(
    request: Request,
    job_id: str,
    artifact_id: str,
    reference_row_id: str = Query(..., min_length=1),
    session: AsyncSession = Depends(get_session),
):
    entries, read = await job_result(request, session, job_id)
    return await reference_similarity_document(entries, read, artifact_id, reference_row_id)


@router.get('/projects/{project_id}/receipts/{receipt_id}')
async def get_project(request: Request, project_id: str, receipt_id: str, session: AsyncSession = Depends(get_experiment_session)):
    entries, _ = await project_result(request, session, project_id, receipt_id)
    result = listing(entries)
    receipt = await session.get(ExperimentExternalEntityReceipt, receipt_id)
    if receipt.entity_kind == 'family_msa_import':
        metadata = json.loads(receipt.acknowledgement_json)
        result['import_provenance'] = {key: metadata[key] for key in ('source_project_id', 'source_receipt_id', 'dependencies', 'shared_state')}
        result['import_provenance']['shared_states'] = metadata.get('shared_states', [])
        result['import_provenance']['artifact_id_map'] = metadata.get('artifact_id_map', {})
    return result


@router.get('/projects/{project_id}/receipts/{receipt_id}/artifacts/{artifact_id}')
async def get_project_artifact(request: Request, project_id: str, receipt_id: str, artifact_id: str, session: AsyncSession = Depends(get_experiment_session)):
    _, read = await project_result(request, session, project_id, receipt_id)
    return Response(await read(artifact_id), media_type='application/octet-stream', headers={'Content-Disposition': 'attachment'})


@router.get('/projects/{project_id}/receipts/{receipt_id}/documents/{artifact_id}')
async def get_project_document(request: Request, project_id: str, receipt_id: str, artifact_id: str, session: AsyncSession = Depends(get_experiment_session)):
    entries, read = await project_result(request, session, project_id, receipt_id)
    return await document(entries, read, artifact_id)


@router.get('/projects/{project_id}/receipts/{receipt_id}/documents/{artifact_id}/similarity')
async def get_project_document_similarity(
    request: Request,
    project_id: str,
    receipt_id: str,
    artifact_id: str,
    reference_row_id: str = Query(..., min_length=1),
    session: AsyncSession = Depends(get_experiment_session),
):
    entries, read = await project_result(request, session, project_id, receipt_id)
    return await reference_similarity_document(entries, read, artifact_id, reference_row_id)


class BrowserExport(BaseModel):
    model_config = ConfigDict(extra='forbid')
    shared_state_ids: list[str] = Field(default_factory=list)


@router.post('/projects/{project_id}/receipts/{receipt_id}/bundle')
async def export_browser_bundle(request: Request, project_id: str, receipt_id: str, payload: BrowserExport,
                                session: AsyncSession = Depends(get_experiment_session)):
    """Export selected Project state and the exact retained receipt as a portable ZIP."""
    import io
    import tempfile
    import zipfile
    from pathlib import Path
    from bms_alignment.bundle import make_bundle
    entries, read = await project_result(request, session, project_id, receipt_id)
    if not entries or len(set(payload.shared_state_ids)) != len(payload.shared_state_ids):
        raise HTTPException(400, detail='Invalid export selection')
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary) / 'source'; root.mkdir()
        inventory, states, files = [], [], []
        for index, entry in enumerate(entries):
            path = f'artifacts/{index:06d}'
            target = root / path; target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(await read(entry['id']))
            files.append(path)
            inventory.append({'id': entry['id'], 'role': entry['role'], 'logical_path': entry.get('logical_path'), 'path': path})
        for index, state_id in enumerate(payload.shared_state_ids):
            state = await get_shared_state(request, project_id, state_id, session=session)
            path = f'shared-state/{index:06d}.json'
            target = root / path; target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            files.append(path); states.append({'id': state_id, 'path': path})
        (root / 'project-export.json').write_text(json.dumps({'schema': 'bms.family-msa.project-export.v1',
            'project_id': project_id, 'receipt_id': receipt_id, 'artifacts': inventory, 'shared_states': states},
            ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        bundle = Path(temporary) / 'bundle'
        make_bundle(root, bundle, ['project-export.json', *files], excluded=[
            'Project shared states not explicitly selected', 'External dependencies not retained in the Project receipt'])
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
            for path in ['manifest.json', 'project-export.json', *files]:
                archive.write(bundle / path, path)
        return Response(output.getvalue(), media_type='application/zip',
                        headers={'Content-Disposition': 'attachment; filename="alignment-project-bundle.zip"'})


from services.family_msa.operations import OperationRequest, OperationStatus, ComparisonInput, EnsembleSupportInput


@router.post('/projects/{project_id}/operations', response_model=OperationStatus, status_code=202)
async def submit_operation(request: Request, project_id: str, payload: OperationRequest,
                           session: AsyncSession = Depends(get_experiment_session),
                           core: AsyncSession = Depends(get_session)):
    """Persist only identifiers; expensive reads and computation belong to the Job."""
    import uuid
    from fastapi import BackgroundTasks
    from schemas import JobCreate
    from services.job_submission import _create_job
    from services.family_msa.operations import status
    await _require_mutation_owner(request, session, resource_id=project_id)
    for key in ('receipt_id', 'left_receipt_id', 'right_receipt_id'):
        if key in payload.inputs:
            receipt = await session.get(ExperimentExternalEntityReceipt, payload.inputs[key])
            if not receipt or receipt.workspace_id != project_id or receipt.entity_kind not in ('family_msa_import', 'family_msa_job_result'):
                raise HTTPException(404, detail='Result not found')
    if payload.operation == 'export':
        # The source receipt owns molecule identity. Do not let a browser
        # default relabel a DNA/RNA export as a protein job (or vice versa).
        # Older results without a readable molecule keep the caller's value.
        entries, read = await project_result_data(session, project_id, payload.inputs['receipt_id'])
        receipts = [entry for entry in entries if entry['role'] == 'receipt']
        source_molecule = None
        try:
            if len(receipts) == 1:
                from services.family_msa.execution import _hydrate_blob_tree
                source_molecule = _hydrate_blob_tree(json.loads(await read(receipts[0]['id'])))['requested']['roster']['molecule']
        except (ValueError, KeyError, TypeError, UnicodeError):
            source_molecule = None
        if source_molecule in ('protein', 'dna', 'rna') and payload.molecule != source_molecule:
            payload = payload.model_copy(update={'molecule': source_molecule})
    job_id = str(uuid.uuid5(uuid.NAMESPACE_URL, 'bms.family-msa.operation:' + uuid.uuid4().hex))
    try:
        from services.family_msa.operations import bind_request
        snapshots = [await get_shared_state(request, project_id, ident, session=session)
                     for ident in payload.inputs.get('shared_state_ids', [])]
        operation = await bind_request(session, request=payload, project_id=project_id,
                                       shared_states=snapshots, job_id=job_id)
        await _create_job(JobCreate(name=payload.name,
            model_id='family_msa_protein' if payload.molecule == 'protein' else 'family_msa_nucleic',
            mode='family_msa', params={'managed_operation': operation.model_dump(mode='json')}),
            BackgroundTasks(), core, _preallocated_job_id=job_id)
        job = await core.get(Job, job_id)
        return status(job)
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


async def operation_job(request, project_id, job_id, session, core):
    await _require_mutation_owner(request, session, resource_id=project_id)
    job = await core.get(Job, job_id)
    if (not job or job.model_id not in ('family_msa_protein', 'family_msa_nucleic')
            or job.params.get('managed_operation', {}).get('project_id') != project_id):
        raise HTTPException(404, detail='Operation not found')
    return job


@router.get('/projects/{project_id}/operations/{job_id}', response_model=OperationStatus)
async def get_operation(request: Request, project_id: str, job_id: str,
                        session: AsyncSession = Depends(get_experiment_session),
                        core: AsyncSession = Depends(get_session)):
    from services.family_msa.operations import status
    return status(await operation_job(request, project_id, job_id, session, core))


@router.get('/projects/{project_id}/operations/{job_id}/artifact')
async def get_operation_artifact(request: Request, project_id: str, job_id: str,
                                session: AsyncSession = Depends(get_experiment_session),
                                core: AsyncSession = Depends(get_session)):
    from fastapi.responses import FileResponse
    job = await operation_job(request, project_id, job_id, session, core)
    if job.status != 'completed':
        raise HTTPException(409, detail='Operation is not completed')
    rows = (await core.scalars(select(JobArtifact).where(JobArtifact.owner_job_id == job_id,
        JobArtifact.attempt == (job.retry_count or 0)))).all()
    publication = next((row for row in rows if (row.provenance or {}).get('role') == 'operation_result'), None)
    retained_id = (publication.provenance or {}).get('retained_resource_id') if publication else None
    artifact = await session.get(ExperimentArtifact, retained_id) if retained_id else None
    resource = await session.get(ExperimentResource, retained_id) if retained_id else None
    if (not publication or not artifact or not resource or resource.workspace_id != project_id
            or resource.lifecycle_owner_id != job.params['managed_operation']['request_dataset_id']
            or artifact.logical_role != 'operation_result' or artifact.blob_sha256 != publication.sha256):
        raise HTTPException(404, detail='Operation artifact not found')
    try:
        path = await retained_path(session, artifact)
    except (CustodyError, OSError) as exc:
        raise unavailable(exc) from exc
    return FileResponse(path, media_type=publication.media_type, filename='alignment-operation.zip' if publication.media_type == 'application/zip' else 'alignment-operation.json')


class PairAgreement(BaseModel):
    method: str
    matched_rows: int
    shared_mapped_residues: int
    left_unmapped_residues: int
    right_unmapped_residues: int
    rows_with_unknown_mapping: int
    left_only_mapped_residues_known: int
    right_only_mapped_residues_known: int
    left_aligned_pairs: int
    right_aligned_pairs: int
    shared_aligned_pairs: int
    union_aligned_pairs: int
    jaccard: float | None


class ComparisonReport(BaseModel):
    model_config = ConfigDict(extra='allow')
    agreement: PairAgreement
    left_excluded: int
    right_excluded: int


class ComparisonResponse(BaseModel):
    method: str
    report: ComparisonReport


@router.post('/projects/{project_id}/compare', response_model=ComparisonResponse)
async def compare_project_results(request: Request, project_id: str, payload: ComparisonInput,
                                  session: AsyncSession = Depends(get_experiment_session)):
    from bms_alignment import compare
    left_entries, left_read = await project_result(request, session, project_id, payload.left_receipt_id)
    right_entries, right_read = await project_result(request, session, project_id, payload.right_receipt_id)
    left = await comparison_roster(left_entries, left_read, payload.left_artifact_id)
    right = await comparison_roster(right_entries, right_read, payload.right_artifact_id)
    return {'method': 'explicit-source-occurrence.v1', 'report': compare(left, right)}


@router.post('/projects/{project_id}/ensemble-support')
async def project_ensemble_support(request: Request, project_id: str, payload: EnsembleSupportInput,
                                   session: AsyncSession = Depends(get_experiment_session)):
    import asyncio
    from bms_alignment import ensemble_support
    entries, read = await project_result(request, session, project_id, payload.receipt_id)
    reference = await comparison_roster(entries, read, payload.reference_artifact_id)
    members = [await comparison_roster(entries, read, artifact_id) for artifact_id in payload.member_artifact_ids]
    report = await asyncio.to_thread(ensemble_support, reference, members)
    by_id = {entry['id']: entry for entry in entries if entry['role'] == 'alignment'}
    for sample, artifact_id in zip(report['samples'], payload.member_artifact_ids):
        sample.update({'receipt_id': payload.receipt_id, 'artifact_id': artifact_id,
                       'logical_path': by_id[artifact_id].get('logical_path')})
    return {'receipt_id': payload.receipt_id, 'reference_artifact_id': payload.reference_artifact_id,
            'reference_logical_path': by_id[payload.reference_artifact_id].get('logical_path'), 'report': report}


SHARED_KIND = 'family_msa.shared_state.v1'


class SharedCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=255)
    domain_experiment_id: str = Field(min_length=1, max_length=128)
    state: SharedState


class SharedSave(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_head_generation: StrictInt = Field(ge=0)
    state: SharedState


def shared_revision(head, revision):
    return {'id': head.aggregate_id, 'project_id': head.workspace_id,
            'head_generation': head.head_generation, 'revision_id': revision.resource_id,
            'revision_number': revision.revision_number, 'payload_sha256': revision.payload_sha256,
            'state': load_experiment_json(revision.canonical_payload)}


async def shared_head(session, project_id, dataset_id):
    head = await session.get(ExperimentAggregateHead, dataset_id)
    if not head or head.workspace_id != project_id or head.aggregate_kind != 'dataset' or head.dataset_kind != SHARED_KIND:
        raise HTTPException(404, detail='Shared alignment state not found')
    return head


@router.post('/projects/{project_id}/shared-state', status_code=201)
async def create_shared_state(request: Request, project_id: str, payload: SharedCreate,
                              session: AsyncSession = Depends(get_experiment_session)):
    await _require_mutation_owner(request, session, resource_id=project_id)
    try:
        head = await create_dataset(session, project_id, payload.name, SHARED_KIND,
                                    experiment_id=payload.domain_experiment_id)
        revision = await save_dataset_revision(session, head.aggregate_id, payload.state.model_dump(by_alias=True),
                                               expected_head_generation=head.head_generation)
        await session.commit()
        return shared_revision(head, revision)
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


@router.put('/projects/{project_id}/shared-state/{dataset_id}')
async def save_shared_state(request: Request, project_id: str, dataset_id: str, payload: SharedSave,
                            session: AsyncSession = Depends(get_experiment_session)):
    await _require_mutation_owner(request, session, resource_id=project_id)
    head = await shared_head(session, project_id, dataset_id)
    try:
        revision = await save_dataset_revision(session, dataset_id, payload.state.model_dump(by_alias=True),
                                               expected_head_generation=payload.expected_head_generation)
        await session.commit()
        await session.refresh(head)
        return shared_revision(head, revision)
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


@router.get('/projects/{project_id}/shared-state/{dataset_id}')
async def get_shared_state(request: Request, project_id: str, dataset_id: str, revision_id: str | None = None,
                           session: AsyncSession = Depends(get_experiment_session)):
    await _require_mutation_owner(request, session, resource_id=project_id)
    head = await shared_head(session, project_id, dataset_id)
    revision = await session.get(ExperimentRevision, revision_id or head.current_revision_id)
    if not revision or revision.subject_id != dataset_id:
        raise HTTPException(404, detail='Shared alignment revision not found')
    if not verify_experiment_json_digest(revision.canonical_payload, revision.payload_sha256):
        raise HTTPException(409, detail='Shared alignment revision corrupt')
    return shared_revision(head, revision)


class ImportBundle(BaseModel):
    model_config = ConfigDict(extra='forbid')
    replay_key: str = Field(min_length=1, max_length=255)
    manifest: dict[str, Any]
    files: dict[str, str]  # base64, keyed only by portable paths
    domain_experiment_id: str | None = None


class ImportReceipt(BaseModel):
    receipt_id: str
    replayed: bool
    shared_state: str
    shared_states: list[dict[str, Any]] = Field(default_factory=list)


@router.post('/projects/{project_id}/imports/alignment', response_model=ImportReceipt)
async def import_alignment(request: Request, project_id: str, format: str, replay_key: str, molecule: str,
                           session: AsyncSession = Depends(get_experiment_session)):
    """Retain an uploaded source and a clearly separate display projection."""
    import tempfile
    from pathlib import Path
    from bms_alignment.bundle import make_bundle
    from bms_alignment.formats import parse, project_a3m
    await _require_mutation_owner(request, session, resource_id=project_id)
    try:
        if format not in ('fasta', 'stockholm', 'clustal', 'a3m') or not replay_key or len(replay_key) > 255:
            raise ValueError('invalid import parameters')
        raw = await request.body()
        roster = parse(raw.decode('utf-8'), format, molecule)
        projected = {row['row_id']: row['match_columns'] for row in project_a3m(roster)} if format == 'a3m' else {}
        rows = [{'row_id': row.row_id, 'header': row.header,
                 'sequence': projected.get(row.row_id, row.sequence)} for row in roster.rows]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'source'; root.mkdir()
            (root / 'original').write_bytes(raw)
            (root / 'roster.json').write_text(roster.model_dump_json(), encoding='utf-8')
            (root / 'display.fasta').write_text(''.join(f">{row['row_id']}\n{row['sequence']}\n" for row in rows), encoding='utf-8')
            (root / 'receipt.json').write_text(json.dumps({'requested': {'roster': {'molecule': molecule, 'rows': rows}},
                'import': {'source_format': format, 'display': 'match columns only' if format == 'a3m' else 'row projection',
                           'molecule': molecule}}), encoding='utf-8')
            entries = [{'id': 'original', 'role': 'source', 'logical_path': f'original.{format}', 'path': 'original'},
                       {'id': 'alignment', 'role': 'alignment', 'logical_path': 'display.fasta', 'path': 'display.fasta'},
                       {'id': 'native-roster', 'role': 'source_metadata', 'logical_path': 'roster.json', 'path': 'roster.json'},
                       {'id': 'receipt', 'role': 'receipt', 'logical_path': 'receipt.json', 'path': 'receipt.json'}]
            (root / 'project-export.json').write_text(json.dumps({'schema': 'bms.family-msa.project-export.v1',
                'project_id': project_id, 'receipt_id': 'file-import', 'artifacts': entries, 'shared_states': []}), encoding='utf-8')
            bundle = Path(directory) / 'bundle'
            manifest = make_bundle(root, bundle, ['project-export.json', 'original', 'display.fasta', 'roster.json', 'receipt.json'])
            return await _import_directory(project_id, replay_key, manifest, bundle, session)
    except HTTPException:
        await session.rollback()
        raise
    except (ValueError, KeyError, TypeError, OSError, CustodyError) as exc:
        await session.rollback()
        raise HTTPException(400, detail='Unable to import alignment file') from exc


async def _import_directory(project_id, replay_key, manifest, root, session, domain_experiment_id=None):
    import hashlib
    from bms_alignment.bundle import inspect_project_bundle
    from bms_alignment.project_remap import remap_state
    from pydantic import ValidationError
    from experiment_services import _resource, canonical_json
    from services.family_msa.publication import retain_artifact

    inspection = inspect_project_bundle(root)
    inventory = inspection['inventory']
    raw_entries = inventory['artifacts']
    if not raw_entries or any(not isinstance(x.get('id'), str) or not isinstance(x.get('role'), str) or not x['role'] for x in raw_entries):
        raise ValueError('invalid artifact inventory')
    if len({x['id'] for x in raw_entries}) != len(raw_entries):
        raise ValueError('duplicate artifact identity')
    hashes = {item['path']: item['sha256'] for item in manifest['files']}
    digest_input = {'manifest': manifest, 'files': hashes}
    if domain_experiment_id is not None:
        digest_input['domain_experiment_id'] = domain_experiment_id
    digest = hashlib.sha256(canonical_json(digest_input).encode()).hexdigest()
    receipt_id = 'msa-import-' + hashlib.sha256(canonical_json([project_id, replay_key]).encode()).hexdigest()
    existing = await session.get(ExperimentExternalEntityReceipt, receipt_id)
    if existing:
        if existing.workspace_id != project_id or existing.entity_kind != 'family_msa_import' or existing.content_digest != digest:
            raise HTTPException(409, detail='Import replay key conflicts with different content')
        ack = json.loads(existing.acknowledgement_json)
        return {'receipt_id': receipt_id, 'replayed': True, 'shared_state': ack['shared_state'], 'shared_states': ack.get('shared_states', [])}
    await _resource(session, kind='external_entity_receipt', workspace_id=project_id, lifecycle_owner_id=project_id, resource_id=receipt_id)
    entries = []
    groups = [(x, x['role']) for x in raw_entries] + [(x, 'shared_state_snapshot') for x in inventory['shared_states']]
    descriptors = {x['path']: x for x in manifest['files']}
    for index, (entry, role) in enumerate(groups):
        artifact_id = receipt_id + '-' + str(index)
        descriptor = descriptors[entry['path']]
        with (root / entry['path']).open('rb') as source:
            artifact = await retain_artifact(session, source=source, workspace_id=project_id,
                lifecycle_owner_id=receipt_id, resource_id=artifact_id, logical_role=role,
                logical_key=entry.get('logical_path') or entry['path'], schema_name='bms.family-msa.import',
                schema_version='1', media_type='application/octet-stream', expected_sha256=descriptor['sha256'],
                expected_size=descriptor['size'], provenance={'producer': 'portable_import', 'source_id': entry['id']})
        entries.append({'id': artifact_id, 'role': role, 'logical_path': entry.get('logical_path'), 'sha256': artifact.blob_sha256})
    artifact_ids = {entry['id']: entries[index]['id'] for index, entry in enumerate(raw_entries)}
    reports = []
    for entry in inventory['shared_states']:
        report = {'source_id': entry['id'], 'status': 'retained_unmapped', 'dataset_id': None, 'unresolved': []}
        try:
            snapshot = json.loads((root / entry['path']).read_bytes())
            state = SharedState.model_validate(snapshot['state'])
            mapped = remap_state(state.model_dump(by_alias=True), artifact_ids)
            report['unresolved'] = [item.model_dump() for item in mapped.unresolved]
        except (ValueError, KeyError, TypeError, ValidationError):
            report['reason'] = 'unrecognized shared state snapshot'
        else:
            if domain_experiment_id:
                head = await create_dataset(session, project_id, 'Imported alignment state', SHARED_KIND,
                                            experiment_id=domain_experiment_id)
                await save_dataset_revision(session, head.aggregate_id, mapped.state,
                                            expected_head_generation=head.head_generation)
                report.update(status='imported', dataset_id=head.aggregate_id)
            else:
                report['reason'] = 'domain_experiment_id not supplied'
        reports.append(report)
    if not reports:
        state_status = 'retained_unmapped' if any(e['role'] == 'shared_state_snapshot' for e in raw_entries) else 'none'
    elif not all(r['status'] == 'imported' for r in reports):
        state_status = 'retained_unmapped'
    else:
        state_status = 'imported_with_unresolved' if any(r['unresolved'] for r in reports) else 'imported'
    ack = {'schema': 'bms.family-msa.import.v1', 'artifacts': entries,
           'source_project_id': inventory.get('project_id'), 'source_receipt_id': inventory.get('receipt_id'),
           'dependencies': inspection['dependencies'], 'shared_state': state_status, 'shared_states': reports, 'artifact_id_map': artifact_ids}
    session.add(ExperimentExternalEntityReceipt(id=receipt_id, workspace_id=project_id, resource_id=receipt_id,
        store_id='experiment', entity_kind='family_msa_import', entity_id=digest,
        generation_or_revision='1', content_digest=digest, availability='available',
        verification_authority='bms.family-msa.import.v1', acknowledgement_json=canonical_json(ack)))
    await session.commit()
    return {'receipt_id': receipt_id, 'replayed': False, 'shared_state': state_status, 'shared_states': reports}


@router.post('/projects/{project_id}/imports', response_model=ImportReceipt)
async def import_bundle(request: Request, project_id: str, payload: ImportBundle,
                        session: AsyncSession = Depends(get_experiment_session)):
    """Legacy JSON import; retained for existing clients."""
    import base64
    import tempfile
    from pathlib import Path
    from bms_alignment.bundle import _safe_name
    await _require_mutation_owner(request, session, resource_id=project_id)
    try:
        decoded = {name: base64.b64decode(value, validate=True) for name, value in payload.files.items()}
        if any(not _safe_name(name) for name in decoded):
            raise ValueError('unsafe bundle path')
        if set(decoded) != set(payload.manifest['dependencies']['included']):
            raise ValueError('uploaded files differ from manifest')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'manifest.json').write_text(json.dumps(payload.manifest), encoding='utf-8')
            for name, data in decoded.items():
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            return await _import_directory(project_id, payload.replay_key, payload.manifest, root, session, payload.domain_experiment_id)
    except HTTPException:
        await session.rollback()
        raise
    except (ValueError, KeyError, TypeError, OSError, CustodyError) as exc:
        await session.rollback()
        raise HTTPException(400, detail='Invalid or unavailable import bundle') from exc


@router.post('/projects/{project_id}/imports/stream', response_model=ImportReceipt)
async def import_bundle_stream(request: Request, project_id: str,
                               session: AsyncSession = Depends(get_experiment_session)):
    """Length-prefixed JSON metadata followed by manifest-ordered raw file bytes."""
    import tempfile
    from pathlib import Path
    from bms_alignment.bundle import _safe_name
    await _require_mutation_owner(request, session, resource_id=project_id)
    try:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            iterator = request.stream().__aiter__()
            # Retain a view instead of repeatedly copying a potentially large ASGI chunk.
            pending = memoryview(b'')
            async def take(n):
                nonlocal pending
                parts = []
                while n:
                    if not pending:
                        try:
                            pending = memoryview(await iterator.__anext__())
                        except StopAsyncIteration:
                            raise ValueError('truncated upload')
                        if not pending:
                            raise ValueError('truncated upload')
                    piece, pending = pending[:n], pending[n:]
                    parts.append(piece)
                    n -= len(piece)
                return b''.join(parts)
            header_size = int.from_bytes(await take(8), 'big')
            # Spool the declared header before parsing: an incomplete upload must not
            # accumulate its entire received prefix in memory.  json.load still
            # materializes complete metadata, as required by the existing model.
            with tempfile.TemporaryFile(mode='w+b', dir=directory) as header:
                remaining = header_size
                while remaining:
                    chunk = await take(min(remaining, 1024 * 1024))
                    header.write(chunk)
                    remaining -= len(chunk)
                header.seek(0)
                metadata = json.load(header)
            payload = ImportBundle.model_validate({**metadata, 'files': {}})
            manifest = payload.manifest
            descriptors = manifest['files']
            if not isinstance(descriptors, list):
                raise ValueError('invalid file descriptors')
            seen = set()
            for item in descriptors:
                name, size = item['path'], item['size']
                if not _safe_name(name) or name in seen or type(size) is not int or size < 0:
                    raise ValueError('invalid file descriptor')
                seen.add(name)
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open('wb') as dest:
                    remaining = size
                    while remaining:
                        chunk = await take(min(remaining, 1024 * 1024))
                        dest.write(chunk)
                        remaining -= len(chunk)
            if pending:
                raise ValueError('trailing upload bytes')
            async for chunk in iterator:
                if chunk:
                    raise ValueError('trailing upload bytes')
            (root / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            return await _import_directory(project_id, payload.replay_key, manifest, root, session, payload.domain_experiment_id)
    except HTTPException:
        await session.rollback()
        raise
    except (ValueError, KeyError, TypeError, OSError, CustodyError) as exc:
        await session.rollback()
        raise HTTPException(400, detail='Invalid or unavailable import bundle') from exc


@router.post('/projects/{project_id}/imports/zip', response_model=ImportReceipt)
async def import_bundle_zip(request: Request, project_id: str, replay_key: str,
                            domain_experiment_id: str | None = None,
                            session: AsyncSession = Depends(get_experiment_session)):
    """Spool a portable ZIP, then verify its regular, relative members before custody."""
    import shutil
    import stat
    import tempfile
    import zipfile
    from pathlib import Path
    from bms_alignment.bundle import _safe_name
    await _require_mutation_owner(request, session, resource_id=project_id)
    if not replay_key or len(replay_key) > 255:
        raise HTTPException(400, detail='Invalid replay key')
    if domain_experiment_id:
        domain = await session.get(ExperimentAggregateHead, domain_experiment_id)
        if not domain or domain.workspace_id != project_id or domain.aggregate_kind != 'domain_experiment':
            raise HTTPException(404, detail='Destination domain not found')
    try:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'bundle'
            root.mkdir()
            archive_path = Path(directory) / 'upload.zip'
            with archive_path.open('wb') as upload:
                async for chunk in request.stream():
                    upload.write(chunk)
            with zipfile.ZipFile(archive_path) as archive:
                infos = archive.infolist()
                names = [item.filename for item in infos]
                if len(names) != len(set(names)) or 'manifest.json' not in names:
                    raise ValueError('duplicate paths or missing manifest')
                for item in infos:
                    mode = item.external_attr >> 16
                    if (item.filename != 'manifest.json' and not _safe_name(item.filename)) or item.is_dir() or (stat.S_IFMT(mode) not in (0, stat.S_IFREG)):
                        raise ValueError('unsafe archive member')
                manifest = json.loads(archive.read('manifest.json'))
                descriptors = manifest['files']
                if not isinstance(descriptors, list) or set(names) != {'manifest.json', *(item['path'] for item in descriptors)}:
                    raise ValueError('archive members differ from manifest')
                sizes = {item['path']: item['size'] for item in descriptors}
                if len(sizes) != len(descriptors) or any(
                    type(size) is not int or size < 0 or archive.getinfo(name).file_size != size
                    for name, size in sizes.items()
                ):
                    raise ValueError('archive sizes differ from manifest')
                for item in infos:
                    target = root / item.filename
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(item) as source, target.open('wb') as dest:
                        shutil.copyfileobj(source, dest, length=1024 * 1024)
            return await _import_directory(project_id, replay_key, manifest, root, session, domain_experiment_id)
    except HTTPException:
        await session.rollback()
        raise
    except (ValueError, KeyError, TypeError, OSError, CustodyError, zipfile.BadZipFile, RuntimeError) as exc:
        await session.rollback()
        raise HTTPException(400, detail='Invalid or unavailable import bundle') from exc


class ConservationPositionInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    aligned_pos: StrictInt
    residue: str = Field(max_length=8)


class ConservationProjectionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    receipt_id: str = Field(min_length=1, max_length=255)
    target_sequence: str | None = None
    positions: list[ConservationPositionInput] | None = None
    reference_row_id: str | None = None
    design_id: str | None = None
    structure_digest: str | None = None
    chain: str | None = None
    artifact_id: str | None = None
    min_identity: float = Field(default=0.25, ge=0.0, le=1.0)
    clade_a_label: str | None = Field(default=None, max_length=128)
    clade_b_label: str | None = Field(default=None, max_length=128)
    clade_a_patterns: list[str] | None = None
    clade_b_patterns: list[str] | None = None
    clade_a_sequence_ids: list[str] | None = None
    clade_b_sequence_ids: list[str] | None = None
    interface_residues: list[StrictInt] | None = None
    outgroup_sequence_id: str | None = Field(default=None, max_length=255)
    persist_to_stats_toolkit: bool = False


@router.get('/projects/{project_id}/linkable-msas')
async def get_linkable_project_msas(
    request: Request,
    project_id: str,
    session: AsyncSession = Depends(get_experiment_session),
):
    """List read-only Family MSA job results and imports linkable in this Project."""
    from services.family_msa.conservation_bridge import list_linkable_project_msas

    await _require_mutation_owner(request, session, resource_id=project_id)
    items = await list_linkable_project_msas(session, project_id)
    return {'items': items}


@router.post('/projects/{project_id}/conservation-projection')
async def post_project_conservation_projection(
    request: Request,
    project_id: str,
    payload: ConservationProjectionRequest,
    session: AsyncSession = Depends(get_experiment_session),
):
    """Project per-column conservation from a retained Family MSA onto a target sequence."""
    from services.family_msa.conservation_bridge import project_msa_conservation_onto_sequence

    await _require_mutation_owner(request, session, resource_id=project_id)
    return await project_msa_conservation_onto_sequence(
        session,
        project_id,
        payload.receipt_id,
        target_sequence=payload.target_sequence,
        positions=(
            [pos.model_dump() for pos in payload.positions]
            if payload.positions is not None
            else None
        ),
        reference_row_id=payload.reference_row_id,
        design_id=payload.design_id,
        structure_digest=payload.structure_digest,
        chain=payload.chain,
        min_identity=payload.min_identity,
        artifact_id=payload.artifact_id,
        clade_a_label=payload.clade_a_label,
        clade_b_label=payload.clade_b_label,
        clade_a_patterns=payload.clade_a_patterns,
        clade_b_patterns=payload.clade_b_patterns,
        clade_a_sequence_ids=payload.clade_a_sequence_ids,
        clade_b_sequence_ids=payload.clade_b_sequence_ids,
        interface_residues=payload.interface_residues,
        outgroup_sequence_id=payload.outgroup_sequence_id,
        persist_to_stats_toolkit=payload.persist_to_stats_toolkit,
    )
