"""FastAPI router for Project Job Cards, Templates, On-Command Queue, and Save-from-Job."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, Header, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_session
from experiment_database import get_experiment_session
from services import project_job_cards as service

router = APIRouter(tags=["project-job-cards"])

CardState = Literal["draft", "staged", "template"]
PayloadKind = Literal["core_job", "md_intent", "cm_request"]


class ExecutionPolicyInput(BaseModel):
    model_config = ConfigDict(extra="allow")
    remote_result_policy: str = "manual"


class CreateProjectJobCardBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=500)
    experiment_id: str | None = Field(default=None, max_length=128)
    card_state: CardState | None = None
    payload_kind: PayloadKind | None = None
    model_id: str | None = Field(default=None, max_length=64)
    mode: str | None = Field(default=None, max_length=100)
    native_route: str | None = Field(default=None, max_length=500)
    editor_state: dict[str, Any] | None = None
    submission_payload: dict[str, Any] | None = None
    execution_target_id: str | None = Field(default=None, max_length=160)
    execution_policy: ExecutionPolicyInput | None = None
    pinned_gpu: int | None = Field(default=None, ge=0)
    is_ready: bool | None = None
    from_card_id: str | None = Field(default=None, max_length=36)
    from_template_id: str | None = Field(default=None, max_length=36)
    global_template: bool = False


class UpdateProjectJobCardBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=500)
    experiment_id: str | None = Field(default=None, max_length=128)
    card_state: CardState | None = None
    payload_kind: PayloadKind | None = None
    model_id: str | None = Field(default=None, max_length=64)
    mode: str | None = Field(default=None, max_length=100)
    native_route: str | None = Field(default=None, max_length=500)
    editor_state: dict[str, Any] | None = None
    submission_payload: dict[str, Any] | None = None
    execution_target_id: str | None = Field(default=None, max_length=160)
    execution_policy: ExecutionPolicyInput | None = None
    pinned_gpu: int | None = Field(default=None, ge=0)
    queue_position: int | None = Field(default=None, ge=0)
    is_ready: bool | None = None


class ReorderProjectJobCardsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    card_ids: list[str]


class ImportSetupsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    setup_context_ids: list[str] | None = None
    card_state: Literal["draft", "staged"] = "draft"


class AdoptActiveJobsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_ids: list[str] | None = None
    recall_to_staged: bool = False


class DispatchSelectorBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    card_ids: list[str] | None = None
    by_model_id: str | None = Field(default=None, max_length=64)
    by_mode: str | None = Field(default=None, max_length=100)
    override_target: bool = False
    execution_target_id: str | None = Field(default=None, max_length=160)
    execution_policy: ExecutionPolicyInput | None = None
    pinned_gpu: int | None = Field(default=None, ge=0)
    batch_name: str | None = Field(default=None, max_length=255)


class DispatchCardsBody(DispatchSelectorBody):
    approvals: dict[str, str] | None = None
    approved_requests: dict[str, dict[str, Any]] | None = None


class UnqueueCardBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    restore_state: Literal["staged", "draft"] = "staged"


class SaveJobAsCardBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str = Field(..., min_length=1, max_length=128)
    experiment_id: str | None = Field(default=None, max_length=128)
    name: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=500)
    card_state: CardState = "draft"


@router.get("/api/projects/{project_id}/job-cards")
async def list_project_job_cards(
    project_id: str,
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    return await service.list_project_job_cards(session, experiment_session, project_id)


@router.post("/api/projects/{project_id}/job-cards", status_code=201)
async def create_project_job_card(
    project_id: str,
    body: CreateProjectJobCardBody,
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    payload = body.model_dump(mode="json", include=set(body.model_fields_set))
    if "global_template" in body.model_fields_set:
        payload["global_template"] = body.global_template
    return await service.create_project_job_card(session, experiment_session, project_id, payload)


@router.post("/api/projects/{project_id}/job-cards/reorder")
async def reorder_project_job_cards(
    project_id: str,
    body: ReorderProjectJobCardsBody,
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    return await service.reorder_project_job_cards(session, experiment_session, project_id, body.card_ids)


@router.post("/api/projects/{project_id}/job-cards/import-setups")
async def import_project_workflow_setups(
    project_id: str,
    body: ImportSetupsBody | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    req = body or ImportSetupsBody()
    return await service.import_project_workflow_setups(
        session,
        experiment_session,
        project_id,
        setup_context_ids=req.setup_context_ids,
        card_state=req.card_state,
    )


@router.post("/api/projects/{project_id}/job-cards/adopt-active-jobs")
async def adopt_project_active_jobs(
    project_id: str,
    body: AdoptActiveJobsBody | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    req = body or AdoptActiveJobsBody()
    return await service.adopt_project_active_jobs(
        session,
        experiment_session,
        project_id,
        job_ids=req.job_ids,
        recall_to_staged=req.recall_to_staged,
    )


@router.post("/api/projects/{project_id}/job-cards/dispatch/preview")
async def preview_project_job_cards_dispatch(
    project_id: str,
    body: DispatchSelectorBody,
    request: Request,
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    payload = body.model_dump(mode="json", include=set(body.model_fields_set))
    return await service.preview_project_job_cards_dispatch(
        session,
        experiment_session,
        project_id,
        payload,
        request=request,
    )


@router.post("/api/projects/{project_id}/job-cards/dispatch")
async def dispatch_project_job_cards(
    project_id: str,
    body: DispatchCardsBody,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    payload = body.model_dump(mode="json", include=set(body.model_fields_set))
    return await service.dispatch_project_job_cards(
        session,
        experiment_session,
        project_id,
        payload,
        idempotency_key=idempotency_key,
        request=request,
    )


@router.get("/api/projects/{project_id}/job-cards/{card_id}")
async def get_project_job_card(
    project_id: str,
    card_id: str,
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    return await service.get_project_job_card(session, experiment_session, project_id, card_id)


@router.patch("/api/projects/{project_id}/job-cards/{card_id}")
async def update_project_job_card(
    project_id: str,
    card_id: str,
    body: UpdateProjectJobCardBody,
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    updates = body.model_dump(mode="json", include=set(body.model_fields_set))
    return await service.update_project_job_card(session, experiment_session, project_id, card_id, updates)


@router.delete("/api/projects/{project_id}/job-cards/{card_id}")
async def delete_project_job_card(
    project_id: str,
    card_id: str,
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    return await service.delete_project_job_card(session, experiment_session, project_id, card_id)


@router.post("/api/projects/{project_id}/job-cards/{card_id}/unqueue")
async def unqueue_project_job_card(
    project_id: str,
    card_id: str,
    body: UnqueueCardBody | None = Body(default=None),
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    req = body or UnqueueCardBody()
    return await service.unqueue_project_job_card(
        session,
        experiment_session,
        project_id,
        card_id,
        restore_state=req.restore_state,
    )


@router.post("/api/jobs/{job_id}/save-as-card", status_code=201)
async def save_job_as_card(
    job_id: str,
    body: SaveJobAsCardBody,
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    payload = body.model_dump(mode="json")
    return await service.save_job_as_card(session, experiment_session, job_id, payload)
