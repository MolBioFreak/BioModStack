"""Project Manager adapter, attachment, read-model, and surface routes."""
from __future__ import annotations

import base64
import binascii
import json
import hashlib
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from database import (
    Design,
    Job,
    get_session as get_core_session,
)
from experiment_database import get_experiment_session
from molbio_ngs_database import get_molbio_ngs_session
from molbio_ngs_models import MolBioNGSDomainState
from experiment_models import (
    ExperimentAggregateHead,
    ExperimentDispatchOutbox,
    ExperimentExternalEntityReceipt,
    ExperimentIdempotencyClaim,
    ExperimentLineageEdge,
    ExperimentLaunchContext,
    ExperimentResource,
    ExperimentRevision,
    ExperimentRevisionEdge,
    ExperimentRunAttempt,
    ExperimentRunGroup,
    ExperimentWorkflowPreparation,
    ExperimentWorkflowPlanAuthority,
    ExperimentWorkflowDraft,
    ExperimentWorkflowRun,
)
from experiment_services import (
    add_audit_event,
    canonical_json,
    load_experiment_json,
    verify_experiment_json_digest,
    ExistingJobMaterializer,
    ExperimentServiceError,
    IdempotencyConflict,
    NotFound,
    RevisionConflict,
    ValidationFailure,
    create_run_group,
    dispatch_pending_outbox,
    create_workflow,
    load_workflow_plan_authority,
    new_id,
    persist_workflow_plan_authority,
    prepare_workflow,
    public_preparation_scheduler,
    public_workflow_payload,
    save_workflow_draft,
    save_workflow_revision,
    validate_preparation_authority,
    validate_workflow_payload_for_plan,
)
from services.global_experiments.adapters import AdapterError, registry
from services.global_experiments.launch_contexts import (
    LaunchContextError,
    claim_launch_context,
    consume_launch_context,
    context_document,
    create_launch_context,
    create_prepared_launch_context,
    publish_launch_context_binding,
    resolve_launch_context_for_display,
    validate_bound_job,
    workflow_pinned_gpu,
)
from services.global_experiments.workflow_setups import (
    create_workflow_setup,
    delete_workflow_setup,
    get_workflow_setup,
    mark_workflow_setup_submitted,
    prepare_workflow_setup_launch,
    save_workflow_setup_draft,
)
from services.global_experiments.receipts import attach_verified_entity
from services.global_experiments.result_surfaces import result_surface_for_receipt
from services.project_hub import resolve_hub_capabilities
from services.ngs_molbio_binding import exact_local_launch_authority
from services.ngs_molbio_capabilities import NgsMolBioCapabilityError, capability_inventory
from services.protein_project_capabilities import (
    ProteinProjectCapabilityError,
    protein_capability_inventory,
)
from services.job_control import cancel_project_run_group
from schemas import LaunchContextCreateRequest, LaunchContextResponse
from routers._project_auth import _require_mutation_owner
from services.global_experiments.launch_contexts import (
    _project_bound_job,
)


router = APIRouter(tags=["projects"])


class StrictRequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class WorkflowSetupExperimentRequest(StrictRequestModel):
    name: str = Field(min_length=1, max_length=255)
    objective: str = Field(min_length=1, max_length=2000)


class WorkflowSetupCreateRequest(StrictRequestModel):
    schema_id: Literal["bms.project-workflow-setup.create.v1"] = Field(alias="schema")
    relationship_kind: Literal["primary", "follow_up"]
    global_experiment_id: str | None = Field(default=None, min_length=1, max_length=128)
    experiment: WorkflowSetupExperimentRequest | None = None
    domain_kind: Literal["protein_in_silico", "ngs_molbio"]
    capability_id: str = Field(min_length=1, max_length=255)

    @model_validator(mode="after")
    def validate_relationship(self) -> "WorkflowSetupCreateRequest":
        if self.relationship_kind == "primary":
            if self.global_experiment_id is not None or self.experiment is None:
                raise ValueError("primary setup requires experiment and no global_experiment_id")
        elif self.global_experiment_id is None or self.experiment is not None:
            raise ValueError("follow_up setup requires global_experiment_id and no experiment")
        return self


class WorkflowSetupDraftRequest(StrictRequestModel):
    expected_generation: int = Field(ge=0)
    draft: dict[str, Any]


class WorkflowSetupPrepareRequest(StrictRequestModel):
    expected_generation: int = Field(ge=0)


class AttachRequest(StrictRequestModel):
    adapter_id: str = Field(min_length=1)
    entity_id: str = Field(min_length=1)
    operation: Literal["attach_reference", "bind_input", "link_output", "attach_evidence"]
    role: Literal["references", "uses_input", "produced", "validated_by"]
    note: str | None = Field(default=None, max_length=2000)
    expected_head_generation: int = Field(ge=0)


class LaunchContextBindRequest(StrictRequestModel):
    job_id: str = Field(min_length=1)


class PlanCreateRequest(StrictRequestModel):
    name: str = Field(min_length=1, max_length=255)
    capability_id: str = Field(min_length=1, max_length=255)
    expected_domain_revision_id: str = Field(min_length=1, max_length=128)


class DraftReplaceRequest(StrictRequestModel):
    expected_draft_generation: int = Field(ge=0)
    payload: dict[str, Any]



class RevisionPublishRequest(StrictRequestModel):
    expected_head_generation: int = Field(ge=0)
    expected_draft_generation: int = Field(ge=0)
    change_summary: str = Field(min_length=1, max_length=1024)



class PreparationRequest(StrictRequestModel):
    input_dataset_revision_ids: list[str] = Field(max_length=128)


class PreparedHandoffRequest(StrictRequestModel):
    return_uri: str = Field(min_length=1, max_length=1000)


class PreparationLaunch(StrictRequestModel):
    preparation_id: str = Field(min_length=1, max_length=128)
    launch_context_id: str | None = Field(default=None, min_length=1, max_length=128)


class RunGroupLaunchRequest(StrictRequestModel):
    preparation_launches: list[PreparationLaunch] = Field(min_length=1, max_length=128)


class RunGroupCancelRequest(StrictRequestModel):
    expected_run_group_generation: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=1024)


def _service_error(exc: ExperimentServiceError) -> HTTPException:
    message = str(exc)
    if isinstance(exc, NotFound):
        return HTTPException(404, detail={"code": "not_found", "message": message})
    if isinstance(exc, RevisionConflict):
        return HTTPException(409, detail={"code": "stale_generation", "message": message})
    if isinstance(exc, IdempotencyConflict):
        return HTTPException(409, detail={"code": "idempotency_conflict", "message": message})
    if isinstance(exc, ValidationFailure):
        if message == "replacement_preparation_required":
            return HTTPException(409, detail={"code": "replacement_preparation_required", "message": message})
        if message == "canonical Job authority is not yet available for cancellation":
            return HTTPException(409, detail={"code": "canonical_job_authority_required", "message": message})
        return HTTPException(422, detail={"code": "validation_failed", "message": message})
    return HTTPException(400, detail={"code": "unsupported_operation", "message": message})


def _adapter_error(exc: AdapterError) -> HTTPException:
    status_by_code = {
        "unknown_adapter": 404,
        "entity_not_found": 404,
        "invalid_entity_id": 422,
        "invalid_limit": 422,
        "invalid_query": 422,
        "source_contract_invalid": 409,
        "source_contract_unavailable": 409,
        "source_artifact_unavailable": 409,
        "source_digest_mismatch": 409,
        "source_revision_unavailable": 503,
    }
    return HTTPException(
        status_by_code.get(exc.code, 422),
        detail={"code": exc.code, "message": str(exc)},
    )


def _launch_context_error(exc: LaunchContextError) -> HTTPException:
    return HTTPException(
        exc.status_code,
        detail={"code": exc.code, "message": str(exc)},
    )


def _allowed_adapter_domain_kinds(request: Request | None = None) -> frozenset[str]:
    caps = resolve_hub_capabilities(request)
    allowed = {"ngs_molbio"}
    if caps.get("has_in_silico"):
        allowed.add("protein_in_silico")
    return frozenset(allowed)


@router.get("/api/domain-adapters")
async def list_domain_adapters(request: Request) -> dict:
    allowed = _allowed_adapter_domain_kinds(request)
    return {"schema": "bms.global.adapter-registry.v1", "adapters": [
        item for item in registry.list() if item["domain_kind"] in allowed
    ]}


def _edition_adapter(adapter_id: str, request: Request | None = None):
    adapter = registry.get(adapter_id)
    if adapter.domain_kind not in _allowed_adapter_domain_kinds(request):
        raise AdapterError("unknown_adapter", "adapter is not available when protein compute is not installed")
    return adapter


@router.get("/api/protein-project-capabilities")
async def list_protein_project_capabilities() -> dict[str, Any]:
    """Expose only server-adapted Protein workflows for Project creation."""
    return protein_capability_inventory(project_ready_only=True)


@router.get("/api/family-msa-project-capabilities")
async def list_family_msa_project_capabilities() -> dict[str, Any]:
    """Discover editor setup routes; this does not attest Job execution readiness."""
    from services.family_msa_project_capabilities import family_msa_capability_inventory
    return family_msa_capability_inventory()


@router.post("/api/projects/{project_id}/workflow-setups", status_code=status.HTTP_201_CREATED)
async def create_project_workflow_setup(
    project_id: str,
    payload: WorkflowSetupCreateRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        response = await create_workflow_setup(
            session,
            project_id=project_id,
            relationship_kind=payload.relationship_kind,
            global_experiment_id=payload.global_experiment_id,
            experiment_name=payload.experiment.name if payload.experiment else None,
            experiment_objective=payload.experiment.objective if payload.experiment else None,
            domain_kind=payload.domain_kind,
            capability_id=payload.capability_id,
            idempotency_key=_idempotency_key(request),
        )
        await session.commit()
        return response
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _service_error(exc) from exc


@router.get("/api/projects/{project_id}/workflow-setups/{setup_context_id}")
async def resume_project_workflow_setup(
    project_id: str,
    setup_context_id: str,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        return await get_workflow_setup(
            session, project_id=project_id, setup_context_id=setup_context_id
        )
    except ExperimentServiceError as exc:
        raise _service_error(exc) from exc


@router.put("/api/projects/{project_id}/workflow-setups/{setup_context_id}/draft")
async def replace_project_workflow_setup_draft(
    project_id: str,
    setup_context_id: str,
    payload: WorkflowSetupDraftRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        response = await save_workflow_setup_draft(
            session,
            project_id=project_id,
            setup_context_id=setup_context_id,
            draft=payload.draft,
            expected_generation=payload.expected_generation,
            idempotency_key=_idempotency_key(request),
        )
        await session.commit()
        return response
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _service_error(exc) from exc


@router.post("/api/projects/{project_id}/workflow-setups/{setup_context_id}/prepare-launch")
async def prepare_project_workflow_setup_launch(
    project_id: str,
    setup_context_id: str,
    payload: WorkflowSetupPrepareRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
    core_session: AsyncSession = Depends(get_core_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        response = await prepare_workflow_setup_launch(
            session,
            core_session=core_session,
            project_id=project_id,
            setup_context_id=setup_context_id,
            expected_generation=payload.expected_generation,
            idempotency_key=_idempotency_key(request),
        )
        # Keep the immutable native input before publishing its Project Plan.
        # A later Project failure can reuse the same model-owned preparation.
        await core_session.commit()
        await session.commit()
        return response
    except ExperimentServiceError as exc:
        await core_session.rollback()
        await session.rollback()
        raise _service_error(exc) from exc


@router.delete("/api/projects/{project_id}/workflow-setups/{setup_context_id}")
async def remove_project_workflow_setup(
    project_id: str,
    setup_context_id: str,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        response = await delete_workflow_setup(
            session,
            project_id=project_id,
            setup_context_id=setup_context_id,
            idempotency_key=_idempotency_key(request),
        )
        await session.commit()
        return response
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _service_error(exc) from exc


async def _launch_context_document(
    session: AsyncSession,
    context: ExperimentLaunchContext,
) -> dict[str, object]:
    document = context_document(context)
    if context.preparation_id:
        preparation = await session.get(ExperimentWorkflowPreparation, context.preparation_id)
        if preparation is not None:
            try:
                scheduler = load_experiment_json(preparation.scheduler_payload_json)
            except (TypeError, ValueError) as exc:
                raise LaunchContextError(
                    "launch_context_preparation_invalid",
                    "Prepared scheduler payload is invalid.",
                    status_code=409,
                ) from exc
            if not isinstance(scheduler, dict):
                raise LaunchContextError(
                    "launch_context_preparation_invalid",
                    "Prepared scheduler payload is not an object.",
                    status_code=409,
                )
            if context.workflow_id:
                from experiment_services import load_workflow_plan_authority
                plan = await load_workflow_plan_authority(session, context.workflow_id, required=False)
                native_request = plan[1]['capability'].get('normalized_job_request') if plan else None
                if native_request is not None:
                    # The editor submits this exact retained JobCreate, including
                    # placement/lineage. Plan-only resources are not Job fields.
                    scheduler = {**native_request, 'params': scheduler['params'],
                                 'launch_context_id': context.launch_context_id}
            document["pinned_scheduler"] = scheduler
    return document


@router.post(
    "/api/projects/{project_id}/experiments/{experiment_id}/domains/{domain_id}/launch-contexts",
    response_model=LaunchContextResponse,
    status_code=status.HTTP_201_CREATED,
)
async def issue_launch_context(
    project_id: str,
    experiment_id: str,
    domain_id: str,
    payload: LaunchContextCreateRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        context = await create_launch_context(
            session,
            project_id=project_id,
            global_experiment_id=experiment_id,
            domain_experiment_id=domain_id,
            workflow_id=payload.workflow_id,
            workflow_revision_id=payload.workflow_revision_id,
            return_uri=payload.return_uri,
        )
        document = await _launch_context_document(session, context)
        document["pinned_gpu"] = await workflow_pinned_gpu(session, context)
        await session.commit()
        return document
    except LaunchContextError as exc:
        await session.rollback()
        raise _launch_context_error(exc) from exc


@router.get("/api/launch-contexts/{launch_context_id}", response_model=LaunchContextResponse)
async def get_launch_context(
    launch_context_id: str,
    session: AsyncSession = Depends(get_experiment_session),
    core_session: AsyncSession = Depends(get_core_session),
) -> dict[str, object]:
    try:
        context = await resolve_launch_context_for_display(session, launch_context_id)
        document = await _launch_context_document(session, context)
        document["pinned_gpu"] = await workflow_pinned_gpu(session, context)
        if context.canonical_job_id is None:
            from db_dialect import json_text

            job_ids = list((await core_session.scalars(
                select(Job.id)
                .where(json_text(Job.provenance, "launch_context_id") == launch_context_id)
                .limit(2)
            )).all())
            if len(job_ids) == 1:
                document["recovery_job_id"] = str(job_ids[0])
            elif len(job_ids) > 1:
                raise LaunchContextError("launch_context_job_ambiguous", "Multiple Jobs claim this launch context.", status_code=409)
        return document
    except LaunchContextError as exc:
        raise _launch_context_error(exc) from exc


@router.post("/api/launch-contexts/{launch_context_id}/bind")
async def bind_launch_context_to_job(
    launch_context_id: str,
    payload: LaunchContextBindRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
    core_session: AsyncSession = Depends(get_core_session),
) -> dict:
    try:
        context = await resolve_launch_context_for_display(session, launch_context_id)
        if context.contract_version != "2":
            raise LaunchContextError(
                "launch_context_version_read_only",
                "Historical v1 launch contexts are display-only and cannot be bound.",
                status_code=409,
            )
        await _require_mutation_owner(request, session, resource_id=context.project_id)
        if context.run_attempt_id:
            fenced_attempt = await session.get(ExperimentRunAttempt, context.run_attempt_id)
            fenced_run = await session.get(
                ExperimentWorkflowRun,
                fenced_attempt.workflow_run_id if fenced_attempt is not None else "",
            )
            if fenced_attempt is None or fenced_run is None:
                raise ValidationFailure("prepared launch context attempt authority is unavailable")
        job = await core_session.get(Job, payload.job_id)
        if job is None:
            raise LaunchContextError("launch_context_job_unavailable", "Bound Job does not exist.", status_code=409)
        await validate_bound_job(session, context, job)
        job_provenance = dict(job.provenance or {})
        if job_provenance.get("launch_context_id") != launch_context_id:
            raise LaunchContextError(
                "launch_context_job_mismatch",
                "Job was not created by this launch context.",
                status_code=409,
            )
        if context.state == "consumed":
            if context.canonical_job_id != payload.job_id or not context.binding_receipt_json:
                raise LaunchContextError("launch_context_consumed", "Launch context was consumed by another Job.", status_code=409)
            binding = load_experiment_json(context.binding_receipt_json)
        else:
            if context.state == "reserved" and context.claim_token:
                claim_token = context.claim_token
            else:
                context, claim_token = await claim_launch_context(session, launch_context_id)
            context, binding = await consume_launch_context(
                session,
                launch_context_id=launch_context_id,
                claim_token=claim_token,
                canonical_job_id=payload.job_id,
                canonical_batch_id=None,
            )
        projection = await _project_bound_job(session, core_session, context, job, binding)
        await session.commit()
        await publish_launch_context_binding(
            core_session,
            context=context,
            job=job,
            binding=binding,
        )
        return {
            "schema": "bms.launch-context-binding-response.v1",
            "launch_context_id": launch_context_id,
            "job_id": payload.job_id,
            "binding_receipt": binding,
            "project_projection": projection,
            "return_uri": context.return_uri,
        }
    except ExperimentServiceError as exc:
        await session.rollback()
        await core_session.rollback()
        raise _service_error(exc) from exc
    except (LaunchContextError, json.JSONDecodeError) as exc:
        await session.rollback()
        await core_session.rollback()
        if isinstance(exc, LaunchContextError):
            raise _launch_context_error(exc) from exc
        raise HTTPException(status_code=500, detail="stored launch binding receipt is malformed") from exc


@router.get("/api/domain-adapters/{adapter_id}/entities/search")
async def search_adapter_entities(
    adapter_id: str,
    request: Request,
    q: str = Query(default="", max_length=255),
    limit: int = Query(default=25, ge=1, le=100),
    core_session: AsyncSession = Depends(get_core_session),
) -> dict:
    try:
        adapter = _edition_adapter(adapter_id, request)
        projections = await adapter.search(core_session, query=q, limit=limit)
        items: list[dict] = []
        for projection in projections:
            item = {"adapter_id": adapter.adapter_id, **projection.as_dict()}
            try:
                verification = await adapter.verify(core_session, projection.entity_id)
                item.update(
                    attachable=True,
                    reason=None,
                    reopen_uri=str(verification["reopen_uri"]),
                )
            except AdapterError as verification_error:
                item.update(
                    attachable=False,
                    reason=verification_error.message,
                    reopen_uri="",
                )
            items.append(item)
        return {
            "schema": "bms.global.adapter-search.v1",
            "adapter_id": adapter.adapter_id,
            "adapter_version": adapter.adapter_version,
            "items": items,
            "next_cursor": None,
        }
    except AdapterError as exc:
        raise _adapter_error(exc) from exc


@router.post(
    "/api/projects/{project_id}/experiments/{experiment_id}/domains/{domain_id}/attach",
    status_code=status.HTTP_201_CREATED,
)
async def attach_domain_entity(
    project_id: str,
    experiment_id: str,
    domain_id: str,
    payload: AttachRequest,
    request: Request,
    experiment_session: AsyncSession = Depends(get_experiment_session),
    core_session: AsyncSession = Depends(get_core_session),
) -> dict:
    try:
        await _require_mutation_owner(request, experiment_session, resource_id=project_id)
        _edition_adapter(payload.adapter_id, request)
        receipt = await attach_verified_entity(
            experiment_session,
            core_session,
            project_id=project_id,
            global_experiment_id=experiment_id,
            domain_experiment_id=domain_id,
            adapter_id=payload.adapter_id,
            entity_id=payload.entity_id,
            operation=payload.operation,
            role=payload.role,
            note=payload.note,
            expected_head_generation=payload.expected_head_generation,
        )
        await experiment_session.commit()
        return receipt
    except AdapterError as exc:
        await experiment_session.rollback()
        raise _adapter_error(exc) from exc
    except ExperimentServiceError as exc:
        await experiment_session.rollback()
        raise _service_error(exc) from exc


def _idempotency_key(request: Request) -> str:
    value = request.headers.get("Idempotency-Key", "")
    if not value or len(value) > 255 or any(ord(char) < 33 or ord(char) > 126 for char in value):
        raise HTTPException(422, detail={"code": "invalid_idempotency_key", "message": "Idempotency-Key must contain 1..255 visible ASCII characters."})
    return value


async def _domain_hierarchy(session: AsyncSession, project_id: str, experiment_id: str, domain_id: str) -> tuple[ExperimentAggregateHead, ExperimentAggregateHead, ExperimentAggregateHead]:
    project = await session.get(ExperimentAggregateHead, project_id)
    experiment = await session.get(ExperimentAggregateHead, experiment_id)
    domain = await session.get(ExperimentAggregateHead, domain_id)
    if project is None or project.aggregate_kind != "workspace":
        raise NotFound("Project not found")
    if experiment is None or experiment.aggregate_kind != "experiment" or experiment.workspace_id != project_id or experiment.parent_id != project_id:
        raise NotFound("Global Experiment not found in Project")
    if domain is None or domain.aggregate_kind != "domain_experiment" or domain.workspace_id != project_id or domain.parent_id != experiment_id:
        raise NotFound("Domain Experiment not found in Global Experiment")
    return project, experiment, domain


def _domain_capability_authority(
    revision: ExperimentRevision | None,
) -> tuple[str, dict[str, Any]]:
    if revision is None:
        raise ValidationFailure("current Domain revision authority is unavailable")
    try:
        payload = load_experiment_json(revision.canonical_payload)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValidationFailure("current Domain revision authority is malformed") from exc
    if not isinstance(payload, dict) or payload.get("domain_kind") not in {"ngs_molbio", "protein_in_silico"}:
        raise ValidationFailure("current Domain kind has no capability authority")
    raw_domain_payload = payload.get("domain_payload")
    if not isinstance(raw_domain_payload, dict):
        raise ValidationFailure("current Domain revision has no exact domain payload authority")
    experiment_mode = raw_domain_payload.get("experiment_mode")
    if not isinstance(experiment_mode, str) or not experiment_mode:
        raise ValidationFailure("current Domain revision has no exact experiment_mode authority")
    inventory = (
        protein_capability_inventory()
        if payload["domain_kind"] == "protein_in_silico"
        else capability_inventory()
    )
    return experiment_mode, inventory


def _capability_applies_to_domain(capability: dict[str, Any], experiment_mode: str) -> bool:
    allowed_modes = capability.get("allowed_domain_modes")
    return isinstance(allowed_modes, list) and experiment_mode in allowed_modes


def _capability_is_allowed_for_domain(capability: dict[str, Any], experiment_mode: str) -> bool:
    return (
        capability.get("plannable") is True
        and capability.get("exposure_state") == "accepted"
        and _capability_applies_to_domain(capability, experiment_mode)
    )


async def _active_ngs_binding(domain_session: AsyncSession, *, project_id: str, experiment_id: str, domain: ExperimentAggregateHead) -> MolBioNGSDomainState:
    state = await domain_session.get(MolBioNGSDomainState, domain.aggregate_id)
    if (
        state is None
        or state.project_id != project_id
        or state.global_experiment_id != experiment_id
        or state.global_domain_experiment_id != domain.aggregate_id
        or state.global_domain_experiment_revision_id != domain.current_revision_id
    ):
        raise HTTPException(409, detail={"code": "current_acknowledged_binding_required", "message": "The exact current Domain revision has no active acknowledged binding."})
    return state


async def _is_native_protein_domain(session: AsyncSession, revision_id: str) -> bool:
    revision = await session.get(ExperimentRevision, revision_id)
    if revision is None:
        return False
    payload = load_experiment_json(revision.canonical_payload)
    # Connector-backed v2/v4 Domains retain their existing local proof, including
    # historical Protein Domains. Native setups use the global v1 hierarchy.
    return payload.get("schema") == "bms.domain-experiment.v1" and payload.get("domain_kind") == "protein_in_silico"


async def _domain_binding_revision(
    session: AsyncSession, domain_session: AsyncSession, *, project_id: str,
    experiment_id: str, domain: ExperimentAggregateHead,
) -> str:
    if await _is_native_protein_domain(session, domain.current_revision_id):
        return domain.current_revision_id
    binding = await _active_ngs_binding(
        domain_session, project_id=project_id, experiment_id=experiment_id, domain=domain
    )
    return binding.global_domain_experiment_revision_id


async def _plan_launch_authority(
    session: AsyncSession, domain_session: AsyncSession, *, project_id: str,
    global_experiment_id: str, domain_id: str,
    plan_authority: ExperimentWorkflowPlanAuthority,
    pinned: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if ((isinstance(pinned, dict) and pinned.get("schema") == "bms.protein-setup-launch-authority.v1")
            or await _is_native_protein_domain(session, plan_authority.expected_domain_revision_id)):
        from experiment_services import protein_setup_launch_authority
        return await protein_setup_launch_authority(session, plan_authority, pinned=pinned)
    authority = await exact_local_launch_authority(
        session, domain_session, project_id=project_id,
        global_experiment_id=global_experiment_id, domain_id=domain_id,
        expected_domain_revision_id=plan_authority.expected_domain_revision_id,
    )
    authority["capability_contract_sha256"] = plan_authority.capability_contract_sha256
    return authority


async def _current_preparation_launch_authority(
    global_session: AsyncSession,
    domain_session: AsyncSession,
    *,
    project_id: str,
    global_experiment_id: str,
    domain_id: str,
    plan_authority: ExperimentWorkflowPlanAuthority,
    preparation: ExperimentWorkflowPreparation,
    proof_cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    try:
        normalized_preparation = load_experiment_json(preparation.normalized_request_json)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValidationFailure("replacement_preparation_required") from exc
    if not isinstance(normalized_preparation, dict):
        raise ValidationFailure("replacement_preparation_required")
    pinned = normalized_preparation.get("launch_authority")
    native = ((isinstance(pinned, dict) and pinned.get("schema") == "bms.protein-setup-launch-authority.v1")
              or await _is_native_protein_domain(global_session, plan_authority.expected_domain_revision_id))
    # Native proof includes the preparation's pinned Project/Experiment revisions
    # and capability. A Domain-only cache must not substitute another Plan's proof.
    current_authority = (
        proof_cache.get(plan_authority.expected_domain_revision_id)
        if proof_cache is not None and not native
        else None
    )
    if current_authority is None:
        current_authority = await _plan_launch_authority(
            global_session, domain_session, project_id=project_id,
            global_experiment_id=global_experiment_id, domain_id=domain_id,
            plan_authority=plan_authority,
            pinned=pinned if native and isinstance(pinned, dict) else None,
        )
        if proof_cache is not None and not native:
            proof_cache[plan_authority.expected_domain_revision_id] = current_authority
    current_authority = dict(current_authority)
    current_authority["capability_contract_sha256"] = plan_authority.capability_contract_sha256
    if pinned != current_authority:
        raise ValidationFailure("replacement_preparation_required")
    return current_authority


async def _require_v2_plan_launch_context(
    session: AsyncSession,
    *,
    project_id: str,
    global_experiment_id: str,
    domain_id: str,
    workflow_id: str,
    workflow_revision_id: str,
    preparation: ExperimentWorkflowPreparation,
    launch_context_id: str | None,
    execution_mode: str,
) -> ExperimentLaunchContext | None:
    if execution_mode != "typed_launcher_handoff":
        if launch_context_id is not None:
            raise ValidationFailure("replacement_preparation_required")
        return None
    if not launch_context_id:
        raise ValidationFailure("replacement_preparation_required")
    context = await session.get(ExperimentLaunchContext, launch_context_id)
    if (
        context is None
        or context.contract_version != "2"
        or context.project_id != project_id
        or context.global_experiment_id != global_experiment_id
        or context.domain_experiment_id != domain_id
        or context.workflow_id != workflow_id
        or context.workflow_revision_id != workflow_revision_id
        or context.preparation_id != preparation.resource_id
        or context.normalized_request_sha256 != preparation.normalized_request_sha256
        or context.validation_receipt_id != preparation.validation_resource_id
        or not verify_experiment_json_digest(
            preparation.validation_receipt_json, context.validation_receipt_sha256
        )
        or context.source_receipt_id != workflow_revision_id
    ):
        raise ValidationFailure("replacement_preparation_required")
    return context


async def _plan_head(session: AsyncSession, *, project_id: str, domain_id: str, plan_id: str) -> ExperimentAggregateHead:
    plan = await session.get(ExperimentAggregateHead, plan_id)
    if plan is None or plan.aggregate_kind != "workflow" or plan.workspace_id != project_id or plan.parent_id != domain_id:
        raise NotFound("Workflow Plan not found in Domain")
    return plan


def _is_plan_create_idempotency_integrity_error(exc: IntegrityError) -> bool:
    message = str(getattr(exc, "orig", exc)).lower()
    return (
        "unique constraint failed: idempotency_claims.scope, idempotency_claims.idempotency_key"
        in message
        or "idempotency_claims_pkey" in message
    )


async def _replay_plan_create_claim(
    session: AsyncSession,
    *,
    project_id: str,
    domain_id: str,
    scope: str,
    key: str,
    request_sha256: str,
    expected_domain_revision_id: str,
    capability_id: str,
) -> tuple[ExperimentAggregateHead, ExperimentWorkflowPlanAuthority, dict[str, Any]]:
    claim = await session.get(ExperimentIdempotencyClaim, (scope, key))
    if claim is None:
        raise IdempotencyConflict("concurrent Plan idempotency authority is unavailable")
    if claim.request_sha256 != request_sha256:
        raise IdempotencyConflict("idempotency key was reused with a different plan request")
    plan = await _plan_head(
        session,
        project_id=project_id,
        domain_id=domain_id,
        plan_id=claim.result_resource_id,
    )
    authority, capability_contract = await _stored_plan_authority(session, plan)
    if (
        authority.expected_domain_revision_id != expected_domain_revision_id
        or capability_contract["capability"].get("capability_id") != capability_id
    ):
        raise IdempotencyConflict("Plan replay conflicts with its immutable stored authority")
    return plan, authority, capability_contract


async def _stored_plan_authority(
    session: AsyncSession,
    head: ExperimentAggregateHead,
) -> tuple[ExperimentWorkflowPlanAuthority, dict[str, Any]]:
    loaded = await load_workflow_plan_authority(session, head.aggregate_id)
    if loaded is None:
        raise ValidationFailure("Workflow Plan authority is unavailable")
    authority, contract = loaded
    if authority.workspace_id != head.workspace_id or authority.domain_experiment_id != head.parent_id:
        raise ValidationFailure("Workflow Plan authority does not match its Project/Domain")
    return authority, contract


def _plan_document(
    head: ExperimentAggregateHead,
    draft: ExperimentWorkflowDraft | None,
    authority: ExperimentWorkflowPlanAuthority,
    capability_contract: dict[str, Any],
) -> dict[str, Any]:
    capability = capability_contract["capability"]
    return {
        "schema": "bms.workflow-plan-head.v1", "plan_id": head.aggregate_id,
        "name": head.display_name, "capability_id": capability["capability_id"],
        "current_revision_id": head.current_revision_id, "head_generation": head.head_generation,
        "draft_id": draft.resource_id if draft else None,
        "draft_generation": draft.generation if draft else None,
        "domain_revision_id": authority.expected_domain_revision_id,
        "capability_contract": capability_contract,
        "capability_contract_sha256": authority.capability_contract_sha256,
        "workflow_family": capability["workflow_family"],
        "adapter_id": capability["workflow_adapter_id"],
        "lifecycle_state": head.lifecycle_state,
        "created_at": head.created_at, "updated_at": head.updated_at,
    }


def _revision_document(revision: ExperimentRevision) -> dict[str, Any]:
    return {
        "schema": "bms.workflow-plan-revision.v1", "revision_id": revision.resource_id,
        "plan_id": revision.subject_id, "revision_number": revision.revision_number,
        "parent_revision_id": revision.parent_revision_id,
        "payload": public_workflow_payload(json.loads(revision.canonical_payload)),
        "payload_sha256": revision.payload_sha256,
        "dependency_graph_sha256": revision.dependency_graph_sha256,
        "created_at": revision.created_at,
    }


def _preparation_document(preparation: ExperimentWorkflowPreparation) -> dict[str, Any]:
    normalized = load_experiment_json(preparation.normalized_request_json)
    input_authority = normalized.get("input_authority")
    if isinstance(input_authority, dict):
        datasets = input_authority.get("dataset_inputs")
        sources = input_authority.get("workflow_source_receipts")
        normalized["input_authority"] = {
            "schema": input_authority.get("schema"),
            "workflow_revision_id": input_authority.get("workflow_revision_id"),
            "project_id": input_authority.get("project_id"),
            "global_experiment_id": input_authority.get("global_experiment_id"),
            "domain_id": input_authority.get("domain_id"),
            "dataset_count": len(datasets) if isinstance(datasets, list) else None,
            "source_receipt_count": len(sources) if isinstance(sources, list) else None,
            "authority_sha256": hashlib.sha256(
                json.dumps(input_authority, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest(),
        }
    public_scheduler = public_preparation_scheduler(json.loads(preparation.scheduler_payload_json))
    return {
        "schema": "bms.workflow-preparation.v1", "preparation_id": preparation.resource_id,
        "workflow_revision_id": preparation.workflow_revision_id,
        "normalized_request": normalized,
        "normalized_request_sha256": preparation.normalized_request_sha256,
        "requested_settings": normalized.get("workflow", {}).get("parameters", {}),
        "effective_settings": public_scheduler.get("params", {}),
        "scheduler": public_scheduler,
        "validation_receipt_id": preparation.validation_resource_id,
        "validation": load_experiment_json(preparation.validation_receipt_json),
        "status": preparation.validation_status,
        "expected_cardinality": preparation.expected_cardinality,
        "created_at": preparation.created_at, "prepared_at": preparation.prepared_at,
    }


async def _run_group_document(session: AsyncSession, group: ExperimentRunGroup) -> dict[str, Any]:
    runs = (await session.scalars(
        select(ExperimentWorkflowRun)
        .where(ExperimentWorkflowRun.run_group_id == group.resource_id)
        .order_by(ExperimentWorkflowRun.created_at, ExperimentWorkflowRun.resource_id)
    )).all()
    run_ids = [run.resource_id for run in runs]
    attempts_by_run: dict[str, list[ExperimentRunAttempt]] = {rid: [] for rid in run_ids}
    all_attempt_ids: list[str] = []
    for idx in range(0, len(run_ids), 500):
        chunk = run_ids[idx:idx + 500]
        chunk_attempts = (await session.scalars(
            select(ExperimentRunAttempt)
            .where(ExperimentRunAttempt.workflow_run_id.in_(chunk))
            .order_by(ExperimentRunAttempt.attempt_number, ExperimentRunAttempt.resource_id)
        )).all()
        for attempt in chunk_attempts:
            attempts_by_run.setdefault(attempt.workflow_run_id, []).append(attempt)
            all_attempt_ids.append(attempt.resource_id)
    contexts_by_attempt: dict[str, ExperimentLaunchContext] = {}
    for idx in range(0, len(all_attempt_ids), 500):
        chunk = all_attempt_ids[idx:idx + 500]
        chunk_contexts = (await session.scalars(
            select(ExperimentLaunchContext)
            .where(ExperimentLaunchContext.run_attempt_id.in_(chunk))
        )).all()
        for ctx in chunk_contexts:
            contexts_by_attempt[ctx.run_attempt_id] = ctx
    items: list[dict[str, Any]] = []
    for run in runs:
        projected_attempts = []
        for attempt in attempts_by_run.get(run.resource_id, []):
            context = contexts_by_attempt.get(attempt.resource_id)
            projected_attempts.append({
                "attempt_id": attempt.resource_id, "attempt_number": attempt.attempt_number,
                "preparation_id": attempt.preparation_id, "state": attempt.state,
                "canonical_job_id": attempt.scheduler_job_id,
                "launch_context": context_document(context) if context else None,
                "terminal_receipt": load_experiment_json(attempt.terminal_receipt_json) if attempt.terminal_receipt_json else None,
            })
        items.append({"run_id": run.resource_id, "preparation_id": run.preparation_id, "state": run.state, "generation": run.generation, "attempts": projected_attempts})
    return {"schema": "bms.run-group.v1", "run_group_id": group.resource_id, "request_sha256": group.request_sha256, "state": group.state, "generation": group.generation, "runs": items, "created_at": group.created_at, "updated_at": group.updated_at}


@router.post("/api/projects/{project_id}/experiments/{experiment_id}/domains/{domain_id}/plans", status_code=201)
async def create_domain_plan(project_id: str, experiment_id: str, domain_id: str, payload: PlanCreateRequest, request: Request, session: AsyncSession = Depends(get_experiment_session), domain_session: AsyncSession = Depends(get_molbio_ngs_session)) -> dict:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        _project, _experiment, domain = await _domain_hierarchy(session, project_id, experiment_id, domain_id)
        key = _idempotency_key(request)
        normalized = {"project_id": project_id, "experiment_id": experiment_id, "domain_id": domain_id, **payload.model_dump()}
        digest = hashlib.sha256(json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        scope = f"plan-create:{hashlib.sha256(f'{project_id}:{domain_id}'.encode()).hexdigest()}"
        claim = await session.get(ExperimentIdempotencyClaim, (scope, key))
        if claim:
            plan, authority, capability_contract = await _replay_plan_create_claim(
                session,
                project_id=project_id,
                domain_id=domain_id,
                scope=scope,
                key=key,
                request_sha256=digest,
                expected_domain_revision_id=payload.expected_domain_revision_id,
                capability_id=payload.capability_id,
            )
        else:
            await _domain_binding_revision(session, domain_session, project_id=project_id, experiment_id=experiment_id, domain=domain)
            if domain.current_revision_id != payload.expected_domain_revision_id:
                raise RevisionConflict("Domain revision changed")
            domain_revision = await session.get(ExperimentRevision, payload.expected_domain_revision_id)
            experiment_mode, inventory = _domain_capability_authority(domain_revision)
            selected_capability = next(
                (
                    capability
                    for capability in inventory["capabilities"]
                    if capability.get("capability_id") == payload.capability_id
                ),
                None,
            )
            if selected_capability is None or not _capability_is_allowed_for_domain(
                selected_capability, experiment_mode
            ):
                raise ValidationFailure(
                    "capability is not accepted for the exact Domain experiment_mode"
                )
            try:
                async with session.begin_nested():
                    plan = await create_workflow(session, project_id, payload.name, payload.capability_id, experiment_id=domain_id)
                    authority, capability_contract = await persist_workflow_plan_authority(
                        session,
                        workflow_id=plan.aggregate_id,
                        workspace_id=project_id,
                        domain_experiment_id=domain_id,
                        expected_domain_revision_id=payload.expected_domain_revision_id,
                        capability_id=payload.capability_id,
                    )
                    session.add(ExperimentIdempotencyClaim(scope=scope, idempotency_key=key, request_sha256=digest, result_resource_id=plan.aggregate_id, response_json=json.dumps({"plan_id": plan.aggregate_id}), created_at=datetime.now(timezone.utc).isoformat()))
                    await session.flush()
            except IntegrityError as exc:
                if not _is_plan_create_idempotency_integrity_error(exc):
                    raise
                await session.rollback()
                plan, authority, capability_contract = await _replay_plan_create_claim(
                    session,
                    project_id=project_id,
                    domain_id=domain_id,
                    scope=scope,
                    key=key,
                    request_sha256=digest,
                    expected_domain_revision_id=payload.expected_domain_revision_id,
                    capability_id=payload.capability_id,
                )
        draft = await session.scalar(select(ExperimentWorkflowDraft).where(ExperimentWorkflowDraft.workflow_id == plan.aggregate_id))
        await session.commit()
        return _plan_document(plan, draft, authority, capability_contract)
    except NgsMolBioCapabilityError as exc:
        await session.rollback()
        raise HTTPException(503, detail={"code": "capability_authority_unavailable", "message": str(exc)}) from exc
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _service_error(exc) from exc
    except IntegrityError:
        await session.rollback()
        raise


@router.put("/api/projects/{project_id}/experiments/{experiment_id}/domains/{domain_id}/plans/{plan_id}/draft")
async def replace_domain_plan_draft(project_id: str, experiment_id: str, domain_id: str, plan_id: str, payload: DraftReplaceRequest, request: Request, session: AsyncSession = Depends(get_experiment_session), domain_session: AsyncSession = Depends(get_molbio_ngs_session)) -> dict:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        _project, _experiment, domain = await _domain_hierarchy(session, project_id, experiment_id, domain_id)
        binding_revision_id = await _domain_binding_revision(session, domain_session, project_id=project_id, experiment_id=experiment_id, domain=domain)
        plan = await _plan_head(session, project_id=project_id, domain_id=domain_id, plan_id=plan_id)
        authority, _capability_contract = await _stored_plan_authority(session, plan)
        if authority.expected_domain_revision_id != binding_revision_id:
            raise RevisionConflict("Workflow Plan Domain revision changed")
        draft = await save_workflow_draft(session, plan_id, payload.payload, expected_generation=payload.expected_draft_generation)
        await session.commit()
        return {"schema": "bms.workflow-plan-draft.v1", "draft_id": draft.resource_id, "plan_id": plan_id, "generation": draft.generation, "payload": public_workflow_payload(json.loads(draft.canonical_payload)), "payload_sha256": hashlib.sha256(draft.canonical_payload.encode()).hexdigest(), "updated_at": draft.updated_at}
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _service_error(exc) from exc



@router.post("/api/projects/{project_id}/experiments/{experiment_id}/domains/{domain_id}/plans/{plan_id}/revisions", status_code=201)
async def publish_domain_plan_revision(project_id: str, experiment_id: str, domain_id: str, plan_id: str, payload: RevisionPublishRequest, request: Request, session: AsyncSession = Depends(get_experiment_session), domain_session: AsyncSession = Depends(get_molbio_ngs_session)) -> dict:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        _project, _experiment, domain = await _domain_hierarchy(session, project_id, experiment_id, domain_id)
        binding_revision_id = await _domain_binding_revision(session, domain_session, project_id=project_id, experiment_id=experiment_id, domain=domain)
        plan = await _plan_head(session, project_id=project_id, domain_id=domain_id, plan_id=plan_id)
        authority, _capability_contract = await _stored_plan_authority(session, plan)
        if authority.expected_domain_revision_id != binding_revision_id:
            raise RevisionConflict("Workflow Plan Domain revision changed")
        draft = await session.scalar(select(ExperimentWorkflowDraft).where(ExperimentWorkflowDraft.workflow_id == plan_id))
        if draft is None or draft.generation != payload.expected_draft_generation:
            raise RevisionConflict("Workflow Plan draft generation changed")
        revision = await save_workflow_revision(session, plan_id, expected_head_generation=payload.expected_head_generation, change_summary=payload.change_summary)
        await session.commit()
        result = _revision_document(revision)
        result["change_summary"] = payload.change_summary
        return result
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _service_error(exc) from exc



@router.post("/api/projects/{project_id}/experiments/{experiment_id}/domains/{domain_id}/plans/{plan_id}/revisions/{revision_id}/preparations", status_code=201)
async def prepare_domain_plan(project_id: str, experiment_id: str, domain_id: str, plan_id: str, revision_id: str, payload: PreparationRequest, request: Request, session: AsyncSession = Depends(get_experiment_session), core_session: AsyncSession = Depends(get_core_session), domain_session: AsyncSession = Depends(get_molbio_ngs_session)) -> dict:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        _project, _experiment, _domain = await _domain_hierarchy(session, project_id, experiment_id, domain_id)
        plan = await _plan_head(session, project_id=project_id, domain_id=domain_id, plan_id=plan_id)
        plan_authority, _capability_contract = await _stored_plan_authority(session, plan)
        revision = await session.get(ExperimentRevision, revision_id)
        if revision is None or revision.subject_id != plan_id:
            raise NotFound("Workflow Plan revision not found")
        launch_authority = await _plan_launch_authority(
            session, domain_session, project_id=project_id,
            global_experiment_id=experiment_id, domain_id=domain_id,
            plan_authority=plan_authority,
        )
        key = _idempotency_key(request)
        normalized_request = {"project_id": project_id, "experiment_id": experiment_id, "domain_id": domain_id, "plan_id": plan_id, "revision_id": revision_id, "input_dataset_revision_ids": payload.input_dataset_revision_ids, "launch_authority": launch_authority}
        digest = hashlib.sha256(json.dumps(normalized_request, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        scope = f"prepare:{hashlib.sha256(revision_id.encode()).hexdigest()}"
        claim = await session.get(ExperimentIdempotencyClaim, (scope, key))
        if claim:
            if claim.request_sha256 != digest:
                raise IdempotencyConflict("idempotency key was reused with a different preparation request")
            preparation = await session.get(ExperimentWorkflowPreparation, claim.result_resource_id)
            if preparation is None:
                raise ValidationFailure("preparation idempotency authority is unavailable")
            await validate_preparation_authority(
                session, preparation, core_session=core_session
            )
            if load_experiment_json(preparation.normalized_request_json).get("launch_authority") != launch_authority:
                raise IdempotencyConflict("preparation replay conflicts with its immutable launch authority")
        else:
            prior = await session.scalar(select(ExperimentWorkflowPreparation).join(ExperimentRevision, ExperimentRevision.resource_id == ExperimentWorkflowPreparation.workflow_revision_id).where(ExperimentRevision.subject_id == plan_id).order_by(ExperimentWorkflowPreparation.created_at.desc(), ExperimentWorkflowPreparation.resource_id.desc()))
            prior_authority = None
            if prior is not None:
                try:
                    prior_authority = load_experiment_json(prior.normalized_request_json).get("launch_authority")
                except (TypeError, ValueError):
                    prior_authority = None
            if (
                prior is not None
                and prior.workflow_revision_id == revision_id
                and prior_authority == launch_authority
            ):
                preparation = prior
            else:
                preparation = await prepare_workflow(
                    session,
                    revision_id,
                    {"input_dataset_revision_ids": payload.input_dataset_revision_ids, "launch_authority": launch_authority},
                    core_session=core_session,
                    normalize_native_job=await _is_native_protein_domain(session, plan_authority.expected_domain_revision_id),
                )
                if prior is not None and prior.resource_id != preparation.resource_id:
                    session.add(ExperimentLineageEdge(id=f"preparation-supersedes:{uuid.uuid4()}", workspace_id=project_id, source_resource_id=preparation.resource_id, target_resource_id=prior.resource_id, edge_mode="retry_of", edge_key="prior-preparation", metadata_json=json.dumps({"reason": "current-authority-revalidation"}), created_at=datetime.now(timezone.utc).isoformat()))
            session.add(ExperimentIdempotencyClaim(scope=scope, idempotency_key=key, request_sha256=digest, result_resource_id=preparation.resource_id, response_json=json.dumps({"preparation_id": preparation.resource_id}), created_at=datetime.now(timezone.utc).isoformat()))
        await session.commit()
        return _preparation_document(preparation)
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _service_error(exc) from exc


@router.get("/api/projects/{project_id}/experiments/{experiment_id}/domains/{domain_id}/preparations/{preparation_id}")
async def get_domain_preparation(project_id: str, experiment_id: str, domain_id: str, preparation_id: str, session: AsyncSession = Depends(get_experiment_session)) -> dict:
    try:
        await _domain_hierarchy(session, project_id, experiment_id, domain_id)
        preparation = await session.get(ExperimentWorkflowPreparation, preparation_id)
        revision = await session.get(ExperimentRevision, preparation.workflow_revision_id if preparation else "")
        plan = await session.get(ExperimentAggregateHead, revision.subject_id if revision else "")
        if preparation is None or revision is None or plan is None or preparation.workspace_id != project_id or plan.parent_id != domain_id:
            raise NotFound("Preparation not found in Domain")
        return _preparation_document(preparation)
    except ExperimentServiceError as exc:
        raise _service_error(exc) from exc


@router.post("/api/projects/{project_id}/experiments/{experiment_id}/domains/{domain_id}/preparations/{preparation_id}/launch-contexts", status_code=201)
async def issue_prepared_handoff(project_id: str, experiment_id: str, domain_id: str, preparation_id: str, payload: PreparedHandoffRequest, request: Request, session: AsyncSession = Depends(get_experiment_session), core_session: AsyncSession = Depends(get_core_session), domain_session: AsyncSession = Depends(get_molbio_ngs_session)) -> dict:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        _project, _experiment, _domain = await _domain_hierarchy(session, project_id, experiment_id, domain_id)
        preparation = await session.get(ExperimentWorkflowPreparation, preparation_id)
        revision = await session.get(ExperimentRevision, preparation.workflow_revision_id if preparation else "")
        plan = await session.get(ExperimentAggregateHead, revision.subject_id if revision else "")
        if preparation is None or revision is None or plan is None or preparation.workspace_id != project_id or plan.parent_id != domain_id:
            raise NotFound("Preparation not found in Domain")
        await validate_preparation_authority(
            session, preparation, core_session=core_session
        )
        plan_authority, capability_contract = await _stored_plan_authority(session, plan)
        await _current_preparation_launch_authority(
            session,
            domain_session,
            project_id=project_id,
            global_experiment_id=experiment_id,
            domain_id=domain_id,
            plan_authority=plan_authority,
            preparation=preparation,
        )
        if capability_contract["capability"].get("launch_mode") != "typed_launcher_handoff":
            raise ValidationFailure("capability does not use typed launcher handoff")
        key = _idempotency_key(request)
        normalized = {"project_id": project_id, "experiment_id": experiment_id, "domain_id": domain_id, "preparation_id": preparation_id, "return_uri": payload.return_uri}
        digest = hashlib.sha256(json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        scope = f"handoff:{hashlib.sha256(preparation_id.encode()).hexdigest()}"
        claim = await session.get(ExperimentIdempotencyClaim, (scope, key))
        if claim:
            if claim.request_sha256 != digest:
                raise IdempotencyConflict("idempotency key was reused with a different handoff request")
            context = await session.get(ExperimentLaunchContext, claim.result_resource_id)
            if (
                context is None
                or context.launch_context_id != claim.result_resource_id
                or context.return_uri != payload.return_uri
            ):
                raise ValidationFailure("launch-context idempotency authority is unavailable or mismatched")
        else:
            context = await create_prepared_launch_context(session, project_id=project_id, global_experiment_id=experiment_id, domain_experiment_id=domain_id, preparation_id=preparation_id, return_uri=payload.return_uri)
            session.add(ExperimentIdempotencyClaim(scope=scope, idempotency_key=key, request_sha256=digest, result_resource_id=context.launch_context_id, response_json=json.dumps({"launch_context_id": context.launch_context_id}), created_at=datetime.now(timezone.utc).isoformat()))
        await _require_v2_plan_launch_context(
            session,
            project_id=project_id,
            global_experiment_id=experiment_id,
            domain_id=domain_id,
            workflow_id=plan.aggregate_id,
            workflow_revision_id=revision.resource_id,
            preparation=preparation,
            launch_context_id=context.launch_context_id,
            execution_mode="typed_launcher_handoff",
        )
        await session.commit()
        return context_document(context)
    except (ExperimentServiceError, LaunchContextError) as exc:
        await session.rollback()
        if isinstance(exc, LaunchContextError):
            raise _launch_context_error(exc) from exc
        raise _service_error(exc) from exc


async def _launch_authority(
    session: AsyncSession,
    core_session: AsyncSession,
    domain_session: AsyncSession,
    *,
    project_id: str,
    global_experiment_id: str,
    domain_id: str,
    launches: list[PreparationLaunch],
) -> tuple[list[str], dict[str, str]]:
    preparation_ids = [item.preparation_id for item in launches]
    if len(preparation_ids) != len(set(preparation_ids)):
        raise ValidationFailure("preparation_launches must contain unique preparation IDs")
    context_ids = [item.launch_context_id for item in launches if item.launch_context_id]
    if len(context_ids) != len(set(context_ids)):
        raise ValidationFailure("launch contexts must be unique")
    contexts: dict[str, str] = {}
    proof_cache: dict[str, dict[str, Any]] = {}
    for item in launches:
        preparation = await session.get(ExperimentWorkflowPreparation, item.preparation_id)
        revision = await session.get(ExperimentRevision, preparation.workflow_revision_id if preparation else "")
        plan = await session.get(ExperimentAggregateHead, revision.subject_id if revision else "")
        if preparation is None or revision is None or plan is None or preparation.workspace_id != project_id or plan.parent_id != domain_id:
            raise NotFound("Preparation not found in Domain")
        await validate_preparation_authority(
            session, preparation, core_session=core_session
        )
        plan_authority, capability_contract = await _stored_plan_authority(session, plan)
        await _current_preparation_launch_authority(
            session,
            domain_session,
            project_id=project_id,
            global_experiment_id=global_experiment_id,
            domain_id=domain_id,
            plan_authority=plan_authority,
            preparation=preparation,
            proof_cache=proof_cache,
        )
        mode = capability_contract["capability"].get("launch_mode")
        if mode not in {"typed_launcher_handoff", "managed_materialization"}:
            raise ValidationFailure("capability is not accepted for managed Workflow Plan launch")
        context = await _require_v2_plan_launch_context(
            session,
            project_id=project_id,
            global_experiment_id=global_experiment_id,
            domain_id=domain_id,
            workflow_id=plan.aggregate_id,
            workflow_revision_id=revision.resource_id,
            preparation=preparation,
            launch_context_id=item.launch_context_id,
            execution_mode=mode,
        )
        if context is not None:
            contexts[item.preparation_id] = context.launch_context_id
    return preparation_ids, contexts


async def _drain_managed_run_group_dispatch(
    session: AsyncSession,
    core_session: AsyncSession,
    run_group_id: str,
) -> None:
    """Best-effort eager materialization of managed outbox rows; worker recovery remains the safety net."""
    for _ in range(16):
        try:
            dispatched = await dispatch_pending_outbox(
                session,
                ExistingJobMaterializer(core_session),
                core_session=core_session,
                lease_owner="api:run_group_launch",
                run_group_id=run_group_id,
            )
        except Exception:
            break
        if dispatched == 0:
            break


@router.post("/api/projects/{project_id}/experiments/{experiment_id}/domains/{domain_id}/run-groups", status_code=201)
async def launch_domain_run_group(project_id: str, experiment_id: str, domain_id: str, payload: RunGroupLaunchRequest, request: Request, session: AsyncSession = Depends(get_experiment_session), core_session: AsyncSession = Depends(get_core_session), domain_session: AsyncSession = Depends(get_molbio_ngs_session)) -> dict:
    actor = ""
    try:
        actor = await _require_mutation_owner(request, session, resource_id=project_id)
        await _domain_hierarchy(session, project_id, experiment_id, domain_id)
        preparation_ids, contexts = await _launch_authority(
            session,
            core_session,
            domain_session,
            project_id=project_id,
            global_experiment_id=experiment_id,
            domain_id=domain_id,
            launches=payload.preparation_launches,
        )
        group = await create_run_group(
            session,
            project_id,
            preparation_ids,
            idempotency_key=_idempotency_key(request),
            idempotency_authority={"project_id": project_id, "experiment_id": experiment_id, "domain_id": domain_id},
            launch_context_ids=contexts,
            core_session=core_session,
            source_domain_id=domain_id,
        )
        for preparation_id in preparation_ids:
            if preparation_id in contexts:
                continue
            preparation = await session.get(ExperimentWorkflowPreparation, preparation_id)
            revision = await session.get(
                ExperimentRevision, preparation.workflow_revision_id if preparation is not None else ""
            )
            if revision is not None:
                await mark_workflow_setup_submitted(
                    session, project_id=project_id, workflow_id=revision.subject_id
                )
        await session.commit()
        await _drain_managed_run_group_dispatch(session, core_session, group.resource_id)
        group = await session.get(ExperimentRunGroup, group.resource_id) or group
        return await _run_group_document(session, group)
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _service_error(exc) from exc


@router.get("/api/projects/{project_id}/experiments/{experiment_id}/domains/{domain_id}/run-groups/{run_group_id}")
async def get_domain_run_group(project_id: str, experiment_id: str, domain_id: str, run_group_id: str, session: AsyncSession = Depends(get_experiment_session)) -> dict:
    try:
        await _domain_hierarchy(session, project_id, experiment_id, domain_id)
        group = await session.get(ExperimentRunGroup, run_group_id)
        if group is None or group.workspace_id != project_id:
            raise NotFound("Run group not found")
        runs = (await session.scalars(select(ExperimentWorkflowRun).where(ExperimentWorkflowRun.run_group_id == run_group_id))).all()
        for run in runs:
            preparation = await session.get(ExperimentWorkflowPreparation, run.preparation_id)
            revision = await session.get(ExperimentRevision, preparation.workflow_revision_id if preparation else "")
            plan = await session.get(ExperimentAggregateHead, revision.subject_id if revision else "")
            if plan is None or plan.parent_id != domain_id:
                raise NotFound("Run group not found in Domain")
        return await _run_group_document(session, group)
    except ExperimentServiceError as exc:
        raise _service_error(exc) from exc


@router.post("/api/projects/{project_id}/experiments/{experiment_id}/domains/{domain_id}/run-groups/{run_group_id}/cancel")
async def cancel_domain_run_group(project_id: str, experiment_id: str, domain_id: str, run_group_id: str, payload: RunGroupCancelRequest, request: Request, session: AsyncSession = Depends(get_experiment_session), core_session: AsyncSession = Depends(get_core_session), domain_session: AsyncSession = Depends(get_molbio_ngs_session)) -> dict:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        _project, _experiment, domain = await _domain_hierarchy(session, project_id, experiment_id, domain_id)
        await _domain_binding_revision(session, domain_session, project_id=project_id, experiment_id=experiment_id, domain=domain)
        return await cancel_project_run_group(
            session,
            core_session,
            workspace_id=project_id,
            run_group_id=run_group_id,
            expected_generation=payload.expected_run_group_generation,
            reason=payload.reason,
        )
    except ExperimentServiceError as exc:
        await session.rollback()
        await core_session.rollback()
        raise _service_error(exc) from exc


@router.get("/api/projects/{project_id}/receipts/{receipt_id}/surface")
async def project_receipt_surface(
    project_id: str,
    receipt_id: str,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict:
    try:
        return await result_surface_for_receipt(session, project_id=project_id, receipt_id=receipt_id)
    except ExperimentServiceError as exc:
        raise _service_error(exc) from exc


__all__ = ["router"]


@router.get("/api/projects/{project_id}/native-results/{receipt_id}")
async def get_retained_native_result(project_id: str, receipt_id: str, request: Request,
                                     session: AsyncSession = Depends(get_experiment_session)):
    from services.global_experiments.receipts import retained_native_result
    from services.family_msa.publication import CustodyError
    await _require_mutation_owner(request, session, resource_id=project_id)
    try:
        acknowledgement, files = await retained_native_result(session, workspace_id=project_id, receipt_id=receipt_id)
        return {"receipt_id": receipt_id, "producer": acknowledgement,
                "artifacts": [{**entry, "content_url": f"/api/projects/{project_id}/native-results/{receipt_id}/artifacts/{entry['resource_id']}"}
                              for entry, _ in files]}
    except (CustodyError, ValidationFailure, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(409, "Retained native result is unavailable or changed") from exc


@router.get("/api/projects/{project_id}/native-results/{receipt_id}/artifacts/{artifact_id}")
async def get_retained_native_artifact(project_id: str, receipt_id: str, artifact_id: str, request: Request,
                                       session: AsyncSession = Depends(get_experiment_session)):
    from fastapi.responses import FileResponse
    from pathlib import PurePosixPath
    from services.global_experiments.receipts import retained_native_artifact
    from services.family_msa.publication import CustodyError
    await _require_mutation_owner(request, session, resource_id=project_id)
    try:
        found = await retained_native_artifact(
            session, workspace_id=project_id, receipt_id=receipt_id, artifact_id=artifact_id,
        )
        if found is None:
            raise HTTPException(404, "Retained native artifact not found")
        _, entry, path = found
        return FileResponse(path, media_type=entry['media_type'], filename=PurePosixPath(entry['logical_path']).name)
    except (CustodyError, ValidationFailure, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(409, "Retained native result is unavailable or changed") from exc
