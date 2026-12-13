"""Canonical Project, Global Experiment, and Domain Experiment routes."""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
from datetime import date, datetime, timezone
from pathlib import PurePosixPath
from typing import Any, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from paths import resolve_allowed_path
import rfc8785
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from experiment_database import get_experiment_session
from database import get_session as get_core_session
from molbio_database import get_molbio_session
from molbio_ngs_database import get_molbio_ngs_session
from molbio_ngs_models import MolBioNGSDomainState
from services.project_hub import (
    get_project_hub_payload,
    get_project_sequences_payload,
    get_projects_summary_counts,
    resolve_hub_capabilities,
)
from experiment_models import (
    ExperimentAggregateHead,
    ExperimentAuditEvent,
    ExperimentExternalEntityReceipt,
    ExperimentLineageEdge,
    ExperimentResource,
    ExperimentResearchRecord,
    ExperimentRevision,
    ExperimentWorkflowRun,
)
from experiment_services import (
    ExperimentServiceError,
    IdempotencyConflict,
    NotFound,
    RevisionConflict,
    ValidationFailure,
    add_audit_event,
    append_research_record,
    archive_aggregate,
    canonical_json,
    create_domain_experiment,
    create_global_experiment,
    create_project,
    load_experiment_json,
    new_id,
    public_workflow_payload,
    restore_aggregate,
    save_hierarchy_revision,
)
from experiment_operations import ExperimentOperationError, register_external_entity_receipt
from routers._project_auth import (
    _APPLICATION_PROXY_HEADER,
    _authenticated_principal,
    _mutation_principal,
    _operator_principal,
    _require_mutation_owner,
)
from routers._projects_domain_ops import (
    WorkflowSetupCreateRequest,
    _edition_adapter,
    _launch_context_document,
    _service_error,
    list_domain_adapters,
    router as _domain_ops_router,
)
from services.ngs_molbio_binding import (
    ConnectorConflict,
    ConnectorUnavailable,
    bind_domain_to_hub,
    get_binding_status,
)


_projects_router = APIRouter(prefix="/api/projects", tags=["projects"])


class StrictRequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExternalReference(StrictRequestModel):
    kind: Literal["doi", "url", "accession", "ticket", "other"]
    value: str = Field(min_length=1)
    label: str = ""


class ProjectV1CreateRequest(StrictRequestModel):
    schema_: Literal["bms.project.v1"] = Field(default="bms.project.v1", alias="schema")
    name: str = Field(min_length=1, max_length=255)
    description: str = ""
    research_objective: str = ""
    owner: str | None = None
    contributors: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    status: Literal["draft", "active", "on_hold", "completed"] = "draft"
    start_date: date | None = None
    target_end_date: date | None = None
    external_references: list[ExternalReference] = Field(default_factory=list)
    created_by: str | None = None
    change_summary: str = "created"
    project_scope: Literal["global", "ngs_molbio_local"] = "global"


class ProjectV2CreateRequest(StrictRequestModel):
    schema_: Literal["bms.project.v2"] = Field(alias="schema")
    project_scope: Literal["global", "ngs_molbio_local"]
    name: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=8192)
    research_objective: str = Field(default="", max_length=8192)
    owner: str | None = None
    contributors: list[str] = Field(default_factory=list, max_length=128)
    tags: list[str] = Field(default_factory=list, max_length=64)
    status: Literal["draft", "active", "on_hold", "completed", "archived"] = "draft"
    start_date: date | None = None
    target_end_date: date | None = None
    external_references: list[ExternalReference] = Field(default_factory=list, max_length=128)
    created_by: str | None = None
    change_summary: str = Field(default="created", min_length=1, max_length=1024)


class ProjectUpgradeRequest(ProjectV2CreateRequest):
    expected_head_generation: int = Field(ge=0)


ProjectCreateRequest = ProjectV1CreateRequest | ProjectV2CreateRequest


class ProjectPatchRequest(StrictRequestModel):
    expected_head_generation: int = Field(ge=0)
    schema_: Literal["bms.project.v1", "bms.project.v2"] | None = Field(default=None, alias="schema")
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    research_objective: str | None = None
    owner: str | None = None
    contributors: list[str] | None = None
    tags: list[str] | None = None
    status: Literal["draft", "active", "on_hold", "completed", "archived"] | None = None
    start_date: date | None = None
    target_end_date: date | None = None
    external_references: list[ExternalReference] | None = None
    created_by: str | None = None
    change_summary: str | None = None


class GlobalExperimentV1CreateRequest(StrictRequestModel):
    schema_: Literal["bms.global-experiment.v1"] = Field(default="bms.global-experiment.v1", alias="schema")
    name: str = Field(min_length=1, max_length=255)
    objective: str = ""
    scientific_question: str = ""
    hypothesis: str | None = None
    description: str = ""
    status: Literal["draft", "planned", "active", "analysis", "review", "completed", "blocked"] = "draft"
    priority: Literal["low", "normal", "high", "critical"] = "normal"
    tags: list[str] = Field(default_factory=list)
    shared_source_receipt_ids: list[str] = Field(default_factory=list)
    shared_dataset_ids: list[str] = Field(default_factory=list)
    comparison_plan: str | None = None
    success_criteria: list[str] = Field(default_factory=list)
    review_summary: str | None = None
    conclusion: str | None = None
    created_by: str | None = None
    change_summary: str = "created"


class GlobalExperimentV2CreateRequest(StrictRequestModel):
    schema_: Literal["bms.global-experiment.v2"] = Field(alias="schema")
    name: str = Field(min_length=1, max_length=255)
    objective: str = Field(default="", max_length=8192)
    scientific_question: str = Field(default="", max_length=8192)
    hypothesis: str | None = Field(default=None, max_length=8192)
    description: str = Field(default="", max_length=8192)
    status: Literal["draft", "planned", "active", "analysis", "review", "completed", "blocked", "archived"] = "draft"
    priority: Literal["low", "normal", "high", "critical"] = "normal"
    tags: list[str] = Field(default_factory=list, max_length=64)
    shared_source_receipt_ids: list[str] = Field(default_factory=list, max_length=256)
    shared_dataset_ids: list[str] = Field(default_factory=list, max_length=128)
    comparison_plan: str | None = Field(default=None, max_length=8192)
    success_criteria: list[str] = Field(default_factory=list, max_length=128)
    review_summary: str | None = Field(default=None, max_length=8192)
    conclusion: str | None = Field(default=None, max_length=8192)
    created_by: str | None = None
    change_summary: str = Field(default="created", min_length=1, max_length=1024)


class GlobalExperimentUpgradeRequest(GlobalExperimentV2CreateRequest):
    expected_head_generation: int = Field(ge=0)


GlobalExperimentCreateRequest = GlobalExperimentV1CreateRequest | GlobalExperimentV2CreateRequest


class GlobalExperimentPatchRequest(StrictRequestModel):
    expected_head_generation: int = Field(ge=0)
    schema_: Literal["bms.global-experiment.v1", "bms.global-experiment.v2"] | None = Field(default=None, alias="schema")
    name: str | None = Field(default=None, min_length=1, max_length=255)
    objective: str | None = None
    scientific_question: str | None = None
    hypothesis: str | None = None
    description: str | None = None
    status: Literal["draft", "planned", "active", "analysis", "review", "completed", "blocked", "archived"] | None = None
    priority: Literal["low", "normal", "high", "critical"] | None = None
    tags: list[str] | None = None
    shared_source_receipt_ids: list[str] | None = None
    shared_dataset_ids: list[str] | None = None
    comparison_plan: str | None = None
    success_criteria: list[str] | None = None
    review_summary: str | None = None
    conclusion: str | None = None
    created_by: str | None = None
    change_summary: str | None = None


class ProteinTarget(StrictRequestModel):
    target_id: str = Field(min_length=1)
    label: str = ""
    entity_receipt_ids: list[str] = Field(default_factory=list)
    role: Literal["target", "binder", "partner", "template", "reference", "control", "other"]


class ProteinInSilicoPayload(StrictRequestModel):
    schema_: Literal["bms.protein-in-silico-experiment.v1"] = Field(alias="schema")
    experiment_mode: Literal["exploration", "design", "redesign", "prediction", "validation", "comparison", "simulation", "analysis"]
    targets: list[ProteinTarget]
    scientific_objective: str
    design_constraints: list[Any] = Field(max_length=0)
    planned_capabilities: list[str]
    comparison_groups: list[dict[str, Any]]
    validation_strategy: list[str]


class NgsMolBioPayload(StrictRequestModel):
    schema_: Literal["bms.ngs-molbio-experiment.v1"] = Field(alias="schema")


class ProteinTargetV2(StrictRequestModel):
    schema_: Literal["bms.protein-target.v2"] = Field(alias="schema")
    target_id: str = Field(min_length=1, max_length=128)
    label: str = Field(min_length=1, max_length=255)
    role: Literal["target", "binder", "partner", "template", "reference", "control", "other"]
    molecule_type: Literal["protein", "peptide", "protein_complex"]
    source_entity_receipt_ids: list[str] = Field(min_length=1, max_length=128)
    source_dataset_revision_ids: list[str] = Field(max_length=64)
    chain_ids: list[str] = Field(max_length=64)
    copy_count: int = Field(ge=1, le=64)
    notes: str | None = Field(default=None, max_length=4096)


class ProteinInSilicoV2Payload(StrictRequestModel):
    schema_: Literal["bms.protein-in-silico-experiment.v2"] = Field(alias="schema")
    experiment_mode: Literal["exploration", "design", "redesign", "prediction", "validation", "comparison", "simulation", "analysis"]
    targets: list[ProteinTargetV2] = Field(max_length=128)
    scientific_objective: str = Field(max_length=8192)
    design_constraints: list[Any] = Field(max_length=0)
    planned_capability_ids: list[str] = Field(max_length=64)
    comparison_groups: list[dict[str, Any]] = Field(max_length=128)
    validation_capability_ids: list[str] = Field(max_length=64)
    acceptance_criteria: list[dict[str, Any]] = Field(max_length=128)
    evidence_requirements: list[dict[str, Any]] = Field(max_length=128)
    sample_receipt_ids: list[str] = Field(max_length=128)
    managed_reference_revision_ids: list[str] = Field(max_length=128)
    source_dataset_revision_ids: list[str] = Field(max_length=128)
    lifecycle_state: Literal["draft", "active", "on_hold", "completed", "archived"]


class NgsMolBioV2Payload(StrictRequestModel):
    schema_: Literal["bms.ngs-molbio-experiment.v2"] = Field(alias="schema")
    experiment_mode: Literal["molecular_design", "assembly_validation", "pcr_validation", "sequencing", "quality_control", "alignment", "comparison", "analysis"]
    scientific_objective: str = Field(max_length=8192)
    planned_capability_ids: list[str] = Field(max_length=64)
    grouping_intent: list[dict[str, Any]] = Field(max_length=128)
    acceptance_criteria: list[dict[str, Any]] = Field(max_length=128)
    evidence_plan: list[dict[str, Any]] = Field(max_length=128)


class DomainExperimentV1CreateRequest(StrictRequestModel):
    schema_: Literal["bms.domain-experiment.v1"] = Field(default="bms.domain-experiment.v1", alias="schema")
    domain_kind: Literal["protein_in_silico", "ngs_molbio"]
    domain_contract_version: str = Field(default="1", min_length=1)
    name: str = Field(min_length=1, max_length=255)
    objective: str = ""
    status: Literal["draft", "planned", "active", "analysis", "review", "completed", "blocked"] = "draft"
    tags: list[str] = Field(default_factory=list)
    source_receipt_ids: list[str] = Field(default_factory=list)
    dataset_ids: list[str] = Field(default_factory=list)
    created_by: str | None = None
    change_summary: str = "created"
    domain_payload: ProteinInSilicoPayload | NgsMolBioPayload


class DomainExperimentV2CreateRequest(StrictRequestModel):
    schema_: Literal["bms.domain-experiment.v2"] = Field(alias="schema")
    domain_kind: Literal["protein_in_silico", "ngs_molbio"]
    domain_contract_version: Literal["2"]
    name: str = Field(min_length=1, max_length=255)
    objective: str = Field(max_length=8192)
    status: Literal["draft", "planned", "active", "analysis", "review", "completed", "blocked", "archived"]
    tags: list[str] = Field(max_length=64)
    source_receipt_ids: list[str] = Field(max_length=256)
    dataset_revision_ids: list[str] = Field(max_length=128)
    change_summary: str = Field(min_length=1, max_length=1024)
    domain_payload: ProteinInSilicoV2Payload | NgsMolBioV2Payload


class DomainExperimentV4CreateRequest(StrictRequestModel):
    schema_: Literal["bms.domain-experiment.v4"] = Field(alias="schema")
    domain_kind: Literal["protein_in_silico", "ngs_molbio"]
    domain_contract_version: Literal["3"]
    name: str = Field(min_length=1, max_length=255)
    objective: str = Field(max_length=8192)
    status: Literal["draft", "planned", "active", "analysis", "review", "completed", "blocked"]
    tags: list[str] = Field(max_length=64)
    source_receipt_ids: list[str] = Field(max_length=256)
    dataset_revision_ids: list[str] = Field(max_length=128)
    change_summary: str = Field(min_length=1, max_length=1024)
    domain_payload: dict[str, Any]


DomainExperimentCreateRequest = DomainExperimentV1CreateRequest | DomainExperimentV2CreateRequest | DomainExperimentV4CreateRequest


class DomainExperimentPatchRequest(StrictRequestModel):
    expected_head_generation: int = Field(ge=0)
    schema_: Literal["bms.domain-experiment.v1", "bms.domain-experiment.v2", "bms.domain-experiment.v4"] | None = Field(default=None, alias="schema")
    domain_contract_version: str | None = Field(default=None, min_length=1)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    objective: str | None = None
    status: Literal["draft", "planned", "active", "analysis", "review", "completed", "blocked"] | None = None
    tags: list[str] | None = None
    source_receipt_ids: list[str] | None = None
    dataset_ids: list[str] | None = None
    dataset_revision_ids: list[str] | None = None
    change_summary: str | None = None
    domain_payload: ProteinInSilicoPayload | ProteinInSilicoV2Payload | NgsMolBioPayload | NgsMolBioV2Payload | dict[str, Any] | None = None


class DomainExperimentUpgradeRequest(DomainExperimentV4CreateRequest):
    expected_head_generation: int = Field(ge=0)


class LifecycleRequest(StrictRequestModel):
    expected_head_generation: int = Field(ge=0)


class ResearchRecordRequest(StrictRequestModel):
    record_kind: Literal["note", "observation", "decision", "conclusion"]
    body: str = Field(min_length=1)
    author: str | None = None
    source_receipt_ids: list[str] = Field(default_factory=list)
    supersedes_record_id: str | None = None


class NgsDataFile(StrictRequestModel):
    name: str = Field(min_length=1, max_length=255)
    path: str = Field(min_length=1, max_length=2048)
    size: int = Field(ge=0)


class NgsDataRecordRequest(StrictRequestModel):
    """Operational intake; it never asserts scientific acceptance or job completion."""
    schema_: Literal["bns.ngs-data-record.v1"] = Field(alias="schema")
    record_key: UUID
    title: str = Field(min_length=1, max_length=255)
    sample_name: str = Field(default="", max_length=255)
    data_format: Literal["fastq", "pod5", "slow5", "blow5", "bam", "fasta", "results", "other"]
    use_case: Literal["sequence_identity", "clone_selection", "plasmid_screening", "plasmid_onboarding", "transcriptomics", "genomic_sequencing", "other"]
    workflow_stage: Literal["planned", "acquired", "basecalled", "analysing", "review", "complete"]
    data_location: str = Field(default="", max_length=2048)
    notes: str = Field(default="", max_length=8192)
    files: list[NgsDataFile] = Field(default_factory=list, max_length=50)


def _error(exc: Exception) -> HTTPException:
    message = str(exc)
    if isinstance(exc, ConnectorUnavailable):
        return HTTPException(status_code=503, detail={"code": exc.code, "message": message})
    if isinstance(exc, ConnectorConflict):
        return HTTPException(status_code=409, detail={"code": exc.code, "message": message})
    if isinstance(exc, NotFound):
        return HTTPException(status_code=404, detail={"code": "not_found", "message": message})
    if isinstance(exc, RevisionConflict):
        return HTTPException(status_code=409, detail={"code": "stale_generation", "message": message})
    if isinstance(exc, IdempotencyConflict):
        return HTTPException(status_code=409, detail={"code": "idempotency_conflict", "message": message})
    if isinstance(exc, ValidationFailure):
        transition = any(token in message.lower() for token in ("archive", "restore", "lifecycle", "transition"))
        code = "invalid_transition" if transition else "validation_failed"
        return HTTPException(status_code=422, detail={"code": code, "message": message})
    return HTTPException(status_code=400, detail={"code": "unsupported_operation", "message": message})


async def _head_or_404(
    session: AsyncSession,
    aggregate_id: str,
    aggregate_kind: str,
    *,
    project_id: str | None = None,
    parent_id: str | None = None,
) -> ExperimentAggregateHead:
    head = await session.get(ExperimentAggregateHead, aggregate_id)
    resource = await session.get(ExperimentResource, aggregate_id)
    if head is None or resource is None or head.aggregate_kind != aggregate_kind:
        raise NotFound(f"{aggregate_kind} not found: {aggregate_id}")
    if project_id is not None and head.workspace_id != project_id:
        raise NotFound(f"{aggregate_kind} not found: {aggregate_id}")
    if parent_id is not None and head.parent_id != parent_id:
        raise NotFound(f"{aggregate_kind} not found: {aggregate_id}")
    return head


async def _project(session: AsyncSession, project_id: str) -> ExperimentAggregateHead:
    return await _head_or_404(session, project_id, "workspace")


async def _global_experiment(
    session: AsyncSession, project_id: str, experiment_id: str
) -> ExperimentAggregateHead:
    await _project(session, project_id)
    return await _head_or_404(
        session,
        experiment_id,
        "experiment",
        project_id=project_id,
        parent_id=project_id,
    )


async def _domain_experiment(
    session: AsyncSession,
    project_id: str,
    experiment_id: str,
    domain_id: str,
) -> ExperimentAggregateHead:
    await _global_experiment(session, project_id, experiment_id)
    return await _head_or_404(
        session,
        domain_id,
        "domain_experiment",
        project_id=project_id,
        parent_id=experiment_id,
    )


async def _payload(session: AsyncSession, head: ExperimentAggregateHead) -> dict[str, Any]:
    if not head.current_revision_id:
        return {}
    revision = await session.get(ExperimentRevision, head.current_revision_id)
    return load_experiment_json(revision.canonical_payload) if revision is not None else {}


def _require_current_contract(payload: dict[str, Any], *, aggregate_kind: str) -> None:
    expected = {
        "workspace": "bms.project.v2",
        "experiment": "bms.global-experiment.v2",
        "domain_experiment": "bms.domain-experiment.v4",
    }[aggregate_kind]
    if payload.get("schema") != expected:
        code = {
            "workspace": "project_contract_upgrade_required",
            "experiment": "global_experiment_contract_upgrade_required",
            "domain_experiment": "domain_contract_upgrade_required",
        }[aggregate_kind]
        raise HTTPException(status_code=409, detail={"code": code, "message": f"{aggregate_kind} requires its successor contract before mutation"})


async def _head_json(
    session: AsyncSession,
    head: ExperimentAggregateHead,
    *,
    exposed_kind: str,
    storage_kind: str,
    parent_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if payload is None:
        payload = await _payload(session, head)
    lifecycle_state = head.lifecycle_state
    result = {
        "id": head.aggregate_id,
        "kind": exposed_kind,
        "storage_kind": storage_kind,
        "project_id": head.workspace_id,
        "workspace_id": head.workspace_id,
        "parent_id": parent_id if parent_id is not None else head.parent_id,
        "current_revision_id": head.current_revision_id,
        "head_generation": head.head_generation,
        "lifecycle_state": lifecycle_state,
        "status": "archived" if lifecycle_state == "archived" else payload.get("status", lifecycle_state),
        "name": payload.get("name", head.display_name),
        "description": payload.get("description", head.description),
        "payload": (
            public_workflow_payload(payload)
            if storage_kind == "workflow"
            else payload
        ) or None,
        "created_at": head.created_at,
        "updated_at": head.updated_at,
    }
    if exposed_kind == "project":
        result["project_id"] = head.aggregate_id
        result["workspace_id"] = head.aggregate_id
        result["project_scope"] = (
            "ngs_molbio_local"
            if payload.get("project_scope") == "ngs_molbio_local"
            else "global"
        )
    if exposed_kind == "global_experiment":
        result["experiment_id"] = head.aggregate_id
    if exposed_kind == "domain_experiment":
        result["domain_experiment_id"] = head.aggregate_id
        result["global_experiment_id"] = head.parent_id
        result["domain_kind"] = payload.get("domain_kind")
    return result


def _encode_cursor(family: str, scope: str, sort_coordinate: str, identity: str) -> str:
    payload = json.dumps(
        [family, scope, sort_coordinate, identity],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str | None, family: str, scope: str) -> tuple[str, str] | None:
    if cursor is None:
        return None
    try:
        padding = "=" * (-len(cursor) % 4)
        decoded = json.loads(base64.urlsafe_b64decode(cursor + padding).decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValidationFailure(f"invalid {family} cursor") from exc
    if (
        not isinstance(decoded, list)
        or len(decoded) != 4
        or decoded[0] != family
        or decoded[1] != scope
        or not isinstance(decoded[2], str)
        or not decoded[2]
        or not isinstance(decoded[3], str)
        or not decoded[3]
    ):
        raise ValidationFailure(f"invalid {family} cursor")
    return decoded[2], decoded[3]


async def _list_json(
    session: AsyncSession,
    *,
    project_id: str | None,
    aggregate_kind: str,
    exposed_kind: str,
    storage_kind: str,
    parent_id: str | None = None,
    cursor: str | None,
    limit: int,
    cursor_scope: str,
) -> dict[str, Any]:
    filters = [ExperimentAggregateHead.aggregate_kind == aggregate_kind]
    if project_id is not None:
        filters.append(ExperimentAggregateHead.workspace_id == project_id)
    if parent_id is not None:
        filters.append(ExperimentAggregateHead.parent_id == parent_id)
    decoded_cursor = _decode_cursor(cursor, exposed_kind, cursor_scope)
    if decoded_cursor is not None:
        created_at, aggregate_id = decoded_cursor
        filters.append(
            or_(
                ExperimentAggregateHead.created_at < created_at,
                and_(
                    ExperimentAggregateHead.created_at == created_at,
                    ExperimentAggregateHead.aggregate_id < aggregate_id,
                ),
            )
        )
    rows = (
        await session.execute(
            select(ExperimentAggregateHead, ExperimentRevision.canonical_payload)
            .outerjoin(ExperimentRevision, ExperimentRevision.resource_id == ExperimentAggregateHead.current_revision_id)
            .where(*filters)
            .order_by(
                ExperimentAggregateHead.created_at.desc(),
                ExperimentAggregateHead.aggregate_id.desc(),
            )
            .limit(limit + 1)
        )
    ).all()
    page = rows[:limit]
    items = [
        await _head_json(
            session,
            head,
            exposed_kind=exposed_kind,
            storage_kind=storage_kind,
            parent_id=parent_id,
            payload=load_experiment_json(canonical_payload) if canonical_payload is not None else {},
        )
        for head, canonical_payload in page
    ]
    next_cursor = None
    if len(rows) > limit and page:
        anchor = page[-1][0]
        next_cursor = _encode_cursor(
            exposed_kind,
            cursor_scope,
            anchor.created_at,
            anchor.aggregate_id,
        )
    return {"items": items, "next_cursor": next_cursor}


def _record_json(record: ExperimentResearchRecord) -> dict[str, Any]:
    return {
        "id": record.resource_id,
        "workspace_id": record.workspace_id,
        "subject_resource_id": record.subject_resource_id,
        "record_kind": record.record_kind,
        "body": record.body,
        "author": record.author,
        "source_receipt_ids": json.loads(record.source_receipt_ids_json),
        "supersedes_record_id": record.supersedes_record_id,
        "created_at": record.created_at,
    }


async def _records(
    session: AsyncSession,
    subject_resource_id: str,
    kind: str | None,
    cursor: str | None,
    limit: int,
    body_schema: str | None = None,
    *,
    include_descendants: bool = False,
    exclude_schemas: list[str] | None = None,
) -> dict[str, Any]:
    scope = ExperimentResearchRecord.workspace_id if include_descendants else ExperimentResearchRecord.subject_resource_id
    filters = [scope == subject_resource_id]
    if kind is not None:
        filters.append(ExperimentResearchRecord.record_kind == kind)
    if body_schema is not None:
        filters.append(ExperimentResearchRecord.body.contains(f'"schema":"{body_schema}"'))
    if exclude_schemas:
        for schema_name in exclude_schemas:
            cleaned = str(schema_name or "").strip()
            if cleaned:
                filters.append(~ExperimentResearchRecord.body.contains(f'"schema":"{cleaned}"'))
    if cursor is not None:
        anchor = await session.get(ExperimentResearchRecord, cursor)
        if anchor is None or getattr(anchor, scope.key) != subject_resource_id:
            raise ValidationFailure("record cursor is invalid for this subject")
        filters.append(
            or_(
                ExperimentResearchRecord.created_at < anchor.created_at,
                and_(
                    ExperimentResearchRecord.created_at == anchor.created_at,
                    ExperimentResearchRecord.resource_id < anchor.resource_id,
                ),
            )
        )
    rows = (
        await session.execute(
            select(ExperimentResearchRecord)
            .where(*filters)
            .order_by(ExperimentResearchRecord.created_at.desc(), ExperimentResearchRecord.resource_id.desc())
            .limit(limit + 1)
        )
    ).scalars().all()
    has_more = len(rows) > limit
    page = rows[:limit]
    items = [_record_json(row) for row in page]
    if include_descendants and items:
        subjects = {key: (name, kind) for key, name, kind in (await session.execute(
            select(ExperimentAggregateHead.aggregate_id, ExperimentAggregateHead.display_name, ExperimentAggregateHead.aggregate_kind)
            .where(ExperimentAggregateHead.workspace_id == subject_resource_id,
                   ExperimentAggregateHead.aggregate_id.in_({row.subject_resource_id for row in page}))
        )).all()}
        for item in items:
            item["subject_name"], item["subject_kind"] = subjects.get(item["subject_resource_id"], (item["subject_resource_id"], "record"))
    return {"items": items, "next_cursor": page[-1].resource_id if has_more else None}


def _revision_json(revision: ExperimentRevision) -> dict[str, Any]:
    payload = load_experiment_json(revision.canonical_payload)
    return {
        "id": revision.resource_id,
        "subject_id": revision.subject_id,
        "revision_number": revision.revision_number,
        "parent_revision_id": revision.parent_revision_id,
        "schema_name": revision.schema_name,
        "schema_version": revision.schema_version,
        "payload": (
            public_workflow_payload(payload)
            if revision.schema_name.startswith("bms.workflow.")
            else payload
        ),
        "payload_sha256": revision.payload_sha256,
        "dependency_graph_sha256": revision.dependency_graph_sha256,
        "provenance": load_experiment_json(revision.provenance_json),
        "created_at": revision.created_at,
    }


async def _revisions(
    session: AsyncSession,
    subject_resource_id: str,
    cursor: str | None,
    limit: int,
) -> dict[str, Any]:
    filters = [ExperimentRevision.subject_id == subject_resource_id]
    if cursor is not None:
        anchor = await session.get(ExperimentRevision, cursor)
        if anchor is None or anchor.subject_id != subject_resource_id:
            raise ValidationFailure("revision cursor is invalid for this subject")
        filters.append(ExperimentRevision.revision_number < anchor.revision_number)
    rows = (
        await session.execute(
            select(ExperimentRevision)
            .where(*filters)
            .order_by(ExperimentRevision.revision_number.desc())
            .limit(limit + 1)
        )
    ).scalars().all()
    has_more = len(rows) > limit
    page = rows[:limit]
    return {"items": [_revision_json(row) for row in page], "next_cursor": page[-1].resource_id if has_more else None}


async def _merge_patch(
    session: AsyncSession,
    head: ExperimentAggregateHead,
    patch: BaseModel,
) -> dict[str, Any]:
    current = await _payload(session, head)
    updates = patch.model_dump(mode="json", by_alias=True, exclude_unset=True)
    updates.pop("expected_head_generation", None)
    current.update(updates)
    return current


def _complete_domain_v4_attestations(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("schema") != "bms.domain-experiment.v4":
        return payload
    domain_payload = payload.get("domain_payload")
    if not isinstance(domain_payload, dict):
        raise ValidationFailure("Domain v4 domain_payload must be an object")
    payload = dict(payload)
    payload["domain_payload_canonical_size_bytes"] = len(rfc8785.dumps(domain_payload))
    without_size = dict(payload)
    without_size.pop("canonical_size_bytes", None)
    payload["canonical_size_bytes"] = len(rfc8785.dumps(without_size))
    return payload


@_projects_router.get("")
async def list_projects(
    request: Request = None,
    cursor: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    project_scope: Literal["global", "ngs_molbio_local", "all"] = Query(default="all"),
    session: AsyncSession = Depends(get_experiment_session),
    native_session: AsyncSession = Depends(get_molbio_ngs_session),
    molbio_session: AsyncSession = Depends(get_molbio_session),
) -> dict[str, Any]:
    return await search_projects(
        request=request,
        q="",
        status_filter=None,
        archive="all",
        cursor=cursor,
        limit=limit,
        project_scope=project_scope,
        session=session,
        native_session=native_session,
        molbio_session=molbio_session,
    )


@_projects_router.post("", status_code=status.HTTP_201_CREATED)
async def create_project_route(
    payload: ProjectCreateRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        owner_principal = _mutation_principal(request)
        if payload.owner not in {None, owner_principal} or payload.created_by not in {None, owner_principal}:
            raise HTTPException(status_code=403, detail="Project owner must match the authenticated principal")
        project_payload = payload.model_dump(mode="json", by_alias=True)
        project_payload["owner"] = owner_principal
        project_payload["created_by"] = owner_principal
        head = await create_project(session, project_payload)
        add_audit_event(
            session,
            workspace_id=head.aggregate_id,
            resource_id=head.aggregate_id,
            event_type="workspace_owner_bound",
            generation=0,
            payload={"principal_id": owner_principal},
        )
        await session.commit()
        return await _head_json(session, head, exposed_kind="project", storage_kind="workspace")
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.get("/search")
async def search_projects(
    request: Request = None,
    q: str = Query(default="", max_length=256),
    status_filter: str | None = Query(default=None, alias="status"),
    archive: Literal["active", "archived", "all"] = Query(default="active"),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    project_scope: Literal["global", "ngs_molbio_local", "all"] = Query(default="all"),
    session: AsyncSession = Depends(get_experiment_session),
    native_session: AsyncSession = Depends(get_molbio_ngs_session),
    molbio_session: AsyncSession = Depends(get_molbio_session),
) -> dict[str, Any]:
    from db_dialect import json_text

    filters = [ExperimentAggregateHead.aggregate_kind == "workspace"]
    if project_scope == "global":
        filters.append(
            or_(
                json_text(ExperimentRevision.canonical_payload, "project_scope").is_(None),
                json_text(ExperimentRevision.canonical_payload, "project_scope") == "global",
            )
        )
    elif project_scope == "ngs_molbio_local":
        filters.append(
            json_text(ExperimentRevision.canonical_payload, "project_scope") == "ngs_molbio_local"
        )
    if archive == "active":
        filters.append(ExperimentAggregateHead.lifecycle_state != "archived")
    elif archive == "archived":
        filters.append(ExperimentAggregateHead.lifecycle_state == "archived")
    if status_filter:
        allowed_statuses = {"draft", "active", "on_hold", "completed", "archived"}
        if status_filter not in allowed_statuses:
            raise HTTPException(status_code=422, detail={"code": "validation_failed", "message": "invalid Project status filter"})
        filters.append(ExperimentAggregateHead.lifecycle_state == status_filter)
    normalized = q.strip()
    cursor_scope = json.dumps(
        [normalized, status_filter or "", archive, project_scope],
        separators=(",", ":"),
        ensure_ascii=True,
    )
    statement = select(ExperimentAggregateHead, ExperimentRevision.canonical_payload).join(
        ExperimentRevision,
        ExperimentRevision.resource_id == ExperimentAggregateHead.current_revision_id,
    )
    if normalized:
        pattern = f"%{normalized}%"
        filters.append(
            or_(
                ExperimentAggregateHead.display_name.ilike(pattern),
                json_text(ExperimentRevision.canonical_payload, "research_objective").ilike(pattern),
                json_text(ExperimentRevision.canonical_payload, "owner").ilike(pattern),
                json_text(ExperimentRevision.canonical_payload, "tags").ilike(pattern),
            )
        )
    try:
        decoded_cursor = _decode_cursor(cursor, "project-search", cursor_scope)
    except ValidationFailure as exc:
        raise _error(exc) from exc
    if decoded_cursor is not None:
        updated_at, aggregate_id = decoded_cursor
        filters.append(
            or_(
                ExperimentAggregateHead.updated_at < updated_at,
                and_(
                    ExperimentAggregateHead.updated_at == updated_at,
                    ExperimentAggregateHead.aggregate_id < aggregate_id,
                ),
            )
        )
    rows = (
        await session.execute(
            statement.where(*filters)
            .order_by(ExperimentAggregateHead.updated_at.desc(), ExperimentAggregateHead.aggregate_id.desc())
            .limit(limit + 1)
        )
    ).all()
    page = rows[:limit]
    project_ids = [head.aggregate_id for head, _payload_text in page]
    active_counts: dict[str, int] = {}
    blocked_counts: dict[str, int] = {}
    failed_run_counts: dict[str, int] = {}
    if project_ids:
        active_counts = dict((await session.execute(
            select(ExperimentAggregateHead.workspace_id, func.count())
            .where(
                ExperimentAggregateHead.workspace_id.in_(project_ids),
                ExperimentAggregateHead.aggregate_kind.in_(("experiment", "domain_experiment")),
                ExperimentAggregateHead.lifecycle_state == "active",
            )
            .group_by(ExperimentAggregateHead.workspace_id)
        )).all())
        blocked_counts = dict((await session.execute(
            select(ExperimentAggregateHead.workspace_id, func.count())
            .where(
                ExperimentAggregateHead.workspace_id.in_(project_ids),
                ExperimentAggregateHead.aggregate_kind.in_(("experiment", "domain_experiment")),
                ExperimentAggregateHead.lifecycle_state == "blocked",
            )
            .group_by(ExperimentAggregateHead.workspace_id)
        )).all())
        failed_run_counts = dict((await session.execute(
            select(ExperimentWorkflowRun.workspace_id, func.count())
            .where(
                ExperimentWorkflowRun.workspace_id.in_(project_ids),
                ExperimentWorkflowRun.state == "failed",
            )
            .group_by(ExperimentWorkflowRun.workspace_id)
        )).all())
    items: list[dict[str, Any]] = []
    linked_project_ids: set[str] = set()
    if project_ids:
        linked_project_ids = set((await session.execute(
            select(ExperimentLineageEdge.target_resource_id).distinct().where(
                ExperimentLineageEdge.target_resource_id.in_(project_ids),
                ExperimentLineageEdge.edge_mode == "references",
                ExperimentLineageEdge.edge_key.like("ngs-molbio-project-link:%"),
            )
        )).scalars().all())
    capabilities = resolve_hub_capabilities(request)
    summary_counts = await get_projects_summary_counts(session, native_session if capabilities["has_ngs_ont"] else None, molbio_session, project_ids)
    for head, payload_text in page:
        item = await _head_json(session, head, exposed_kind="project", storage_kind="workspace", payload=load_experiment_json(payload_text))
        item["has_ngs_molbio_links"] = head.aggregate_id in linked_project_ids
        item["active_experiment_count"] = int(active_counts.get(head.aggregate_id, 0))
        item["unresolved_failure_count"] = int(blocked_counts.get(head.aggregate_id, 0)) + int(failed_run_counts.get(head.aggregate_id, 0))
        item["counts"] = summary_counts.get(head.aggregate_id, {"in_silico": 0, "molecular_sequences": 0, "molecular_operations": 0, "ngs_ont_and_alignments": 0})
        items.append(item)
    return {
        "items": items,
        "capabilities": capabilities,
        "next_cursor": (
            _encode_cursor(
                "project-search",
                cursor_scope,
                page[-1][0].updated_at,
                page[-1][0].aggregate_id,
            )
            if len(rows) > limit and page
            else None
        ),
    }


@_projects_router.get("/{project_id}")
async def get_project(project_id: str, session: AsyncSession = Depends(get_experiment_session)) -> dict[str, Any]:
    try:
        head = await _project(session, project_id)
        return await _head_json(session, head, exposed_kind="project", storage_kind="workspace")
    except ExperimentServiceError as exc:
        raise _error(exc) from exc


@_projects_router.get("/{project_id}/hub")
async def get_project_hub(
    project_id: str,
    request: Request,
    experiment_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    cursor: str | None = Query(default=None),
    session: AsyncSession = Depends(get_experiment_session),
    core_session: AsyncSession = Depends(get_core_session),
    native_session: AsyncSession = Depends(get_molbio_ngs_session),
    molbio_session: AsyncSession = Depends(get_molbio_session),
) -> dict[str, Any]:
    payload = await get_project_hub_payload(
        request,
        session,
        core_session,
        native_session,
        molbio_session,
        project_id=project_id,
        experiment_id=experiment_id,
        limit=limit,
        cursor=cursor,
    )
    if payload is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Project not found"})
    return payload


@_projects_router.get("/{project_id}/sequences")
async def get_project_sequences(
    project_id: str,
    request: Request = None,
    domain_experiment_id: str | None = Query(default=None),
    state_revision_id: str | None = Query(default=None),
    experiment_id: str | None = Query(default=None),
    session: AsyncSession = Depends(get_experiment_session),
    native_session: AsyncSession = Depends(get_molbio_ngs_session),
    molbio_session: AsyncSession = Depends(get_molbio_session),
) -> dict[str, Any]:
    payload = await get_project_sequences_payload(
        session,
        native_session if resolve_hub_capabilities(request)["has_ngs_ont"] else None,
        molbio_session,
        project_id=project_id,
        domain_experiment_id=domain_experiment_id,
        state_revision_id=state_revision_id,
        experiment_id=experiment_id,
    )
    if payload is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Project not found"})
    return payload


@_projects_router.post("/{project_id}/upgrade")
async def upgrade_project_route(
    project_id: str,
    payload: ProjectUpgradeRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        actor = _mutation_principal(request)
        await _require_mutation_owner(request, session, resource_id=project_id)
        head = await _project(session, project_id)
        current = await _payload(session, head)
        if current.get("schema") != "bms.project.v1":
            raise HTTPException(status_code=409, detail={"code": "project_contract_upgrade_not_required", "message": "Project already uses the v2 contract"})
        body = payload.model_dump(mode="json", by_alias=True)
        expected_generation = int(body.pop("expected_head_generation"))
        body["owner"] = actor
        body["created_by"] = actor
        body["needs_metadata_review"] = any(
            field not in current
            for field in ("project_scope", "contributors", "tags", "start_date", "target_end_date", "external_references")
        )
        await save_hierarchy_revision(
            session,
            project_id,
            "workspace",
            body,
            expected_head_generation=expected_generation,
            lifecycle_operation="workspace_contract_upgrade",
        )
        await session.commit()
        return await _head_json(session, await _project(session, project_id), exposed_kind="project", storage_kind="workspace")
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.patch("/{project_id}")
async def patch_project(
    project_id: str,
    payload: ProjectPatchRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        head = await _project(session, project_id)
        if payload.model_fields_set - {'expected_head_generation', 'name', 'change_summary', 'description', 'tags'}:
            _require_current_contract(await _payload(session, head), aggregate_kind="workspace")
        await save_hierarchy_revision(
            session,
            project_id,
            "workspace",
            await _merge_patch(session, head, payload),
            expected_head_generation=payload.expected_head_generation,
        )
        await session.commit()
        refreshed = await _project(session, project_id)
        return await _head_json(session, refreshed, exposed_kind="project", storage_kind="workspace")
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.post("/{project_id}/archive")
async def archive_project(
    project_id: str,
    payload: LifecycleRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        head = await _project(session, project_id)
        archived = await archive_aggregate(session, head.aggregate_id, expected_head_generation=payload.expected_head_generation)
        await session.commit()
        return await _head_json(session, archived, exposed_kind="project", storage_kind="workspace")
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.post("/{project_id}/restore")
async def restore_project(
    project_id: str,
    payload: LifecycleRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        head = await _project(session, project_id)
        restored = await restore_aggregate(session, head.aggregate_id, expected_head_generation=payload.expected_head_generation)
        await session.commit()
        return await _head_json(session, restored, exposed_kind="project", storage_kind="workspace")
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.get("/{project_id}/experiments")
async def list_global_experiments(
    project_id: str,
    cursor: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _project(session, project_id)
        return await _list_json(
            session,
            project_id=project_id,
            aggregate_kind="experiment",
            exposed_kind="global_experiment",
            storage_kind="experiment",
            parent_id=project_id,
            cursor=cursor,
            limit=limit,
            cursor_scope=project_id,
        )
    except ExperimentServiceError as exc:
        raise _error(exc) from exc


@_projects_router.post("/{project_id}/experiments", status_code=status.HTTP_201_CREATED)
async def create_global_experiment_route(
    project_id: str,
    payload: GlobalExperimentCreateRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        await _project(session, project_id)
        head = await create_global_experiment(session, project_id, payload.model_dump(mode="json", by_alias=True))
        await session.commit()
        return await _head_json(
            session,
            head,
            exposed_kind="global_experiment",
            storage_kind="experiment",
            parent_id=project_id,
        )
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.get("/{project_id}/experiments/{experiment_id}")
async def get_global_experiment(
    project_id: str,
    experiment_id: str,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        head = await _global_experiment(session, project_id, experiment_id)
        return await _head_json(
            session,
            head,
            exposed_kind="global_experiment",
            storage_kind="experiment",
            parent_id=project_id,
        )
    except ExperimentServiceError as exc:
        raise _error(exc) from exc


@_projects_router.post("/{project_id}/experiments/{experiment_id}/upgrade")
async def upgrade_global_experiment_route(
    project_id: str,
    experiment_id: str,
    payload: GlobalExperimentUpgradeRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        actor = _mutation_principal(request)
        await _require_mutation_owner(request, session, resource_id=project_id)
        head = await _global_experiment(session, project_id, experiment_id)
        current = await _payload(session, head)
        if current.get("schema") != "bms.global-experiment.v1":
            raise HTTPException(status_code=409, detail={"code": "global_experiment_contract_upgrade_not_required", "message": "Global Experiment already uses the v2 contract"})
        body = payload.model_dump(mode="json", by_alias=True)
        expected_generation = int(body.pop("expected_head_generation"))
        body["created_by"] = actor
        body["needs_metadata_review"] = any(
            field not in current
            for field in ("hypothesis", "tags", "shared_source_receipt_ids", "shared_dataset_ids", "comparison_plan", "success_criteria", "review_summary", "conclusion")
        )
        await save_hierarchy_revision(
            session,
            experiment_id,
            "experiment",
            body,
            expected_head_generation=expected_generation,
            lifecycle_operation="experiment_contract_upgrade",
        )
        await session.commit()
        return await _head_json(session, await _global_experiment(session, project_id, experiment_id), exposed_kind="global_experiment", storage_kind="global_experiment")
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.patch("/{project_id}/experiments/{experiment_id}")
async def patch_global_experiment(
    project_id: str,
    experiment_id: str,
    payload: GlobalExperimentPatchRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        head = await _global_experiment(session, project_id, experiment_id)
        if payload.model_fields_set - {'expected_head_generation', 'name', 'change_summary', 'description', 'tags'}:
            _require_current_contract(await _payload(session, head), aggregate_kind="experiment")
        await save_hierarchy_revision(
            session,
            experiment_id,
            "experiment",
            await _merge_patch(session, head, payload),
            expected_head_generation=payload.expected_head_generation,
        )
        await session.commit()
        refreshed = await _global_experiment(session, project_id, experiment_id)
        return await _head_json(
            session,
            refreshed,
            exposed_kind="global_experiment",
            storage_kind="experiment",
            parent_id=project_id,
        )
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.post("/{project_id}/experiments/{experiment_id}/archive")
async def archive_global_experiment(
    project_id: str,
    experiment_id: str,
    payload: LifecycleRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        head = await _global_experiment(session, project_id, experiment_id)
        archived = await archive_aggregate(session, head.aggregate_id, expected_head_generation=payload.expected_head_generation)
        await session.commit()
        return await _head_json(session, archived, exposed_kind="global_experiment", storage_kind="experiment", parent_id=project_id)
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.post("/{project_id}/experiments/{experiment_id}/restore")
async def restore_global_experiment(
    project_id: str,
    experiment_id: str,
    payload: LifecycleRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        head = await _global_experiment(session, project_id, experiment_id)
        restored = await restore_aggregate(session, head.aggregate_id, expected_head_generation=payload.expected_head_generation)
        await session.commit()
        return await _head_json(session, restored, exposed_kind="global_experiment", storage_kind="experiment", parent_id=project_id)
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.get("/{project_id}/experiments/{experiment_id}/domains")
async def list_domain_experiments(
    project_id: str,
    experiment_id: str,
    cursor: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _global_experiment(session, project_id, experiment_id)
        return await _list_json(
            session,
            project_id=project_id,
            aggregate_kind="domain_experiment",
            exposed_kind="domain_experiment",
            storage_kind="domain_experiment",
            parent_id=experiment_id,
            cursor=cursor,
            limit=limit,
            cursor_scope=f"{project_id}:{experiment_id}",
        )
    except ExperimentServiceError as exc:
        raise _error(exc) from exc


@_projects_router.post("/{project_id}/experiments/{experiment_id}/domains", status_code=status.HTTP_201_CREATED)
async def create_domain_experiment_route(
    project_id: str,
    experiment_id: str,
    payload: DomainExperimentCreateRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
    domain_session: AsyncSession = Depends(get_molbio_ngs_session),
) -> dict[str, Any]:
    try:
        actor = await _require_mutation_owner(request, session, resource_id=project_id)
        await _global_experiment(session, project_id, experiment_id)
        domain_payload = payload.model_dump(mode="json", by_alias=True)
        if domain_payload.get("domain_contract_version") not in {"2", "3"}:
            raise ValidationFailure("new Domain Experiments require the frozen v2 or v4 contract")
        domain_payload["created_by"] = actor
        domain_payload = _complete_domain_v4_attestations(domain_payload)
        head = await create_domain_experiment(
            session,
            project_id,
            experiment_id,
            domain_payload,
        )
        binding = None
        if domain_payload.get("domain_kind") in {"ngs_molbio", "protein_in_silico"}:
            binding = await _bind_domain_revision(
                session,
                domain_session,
                project_id=project_id,
                experiment_id=experiment_id,
                domain_id=head.aggregate_id,
                domain_revision_id=str(head.current_revision_id),
                idempotency_key=f"domain-create:{head.aggregate_id}:{head.current_revision_id}",
                operation="initialize",
            )
        await session.commit()
        result = await _head_json(
            session,
            head,
            exposed_kind="domain_experiment",
            storage_kind="domain_experiment",
            parent_id=experiment_id,
        )
        if binding is not None:
            result["binding"] = binding
        return result
    except (ExperimentServiceError, ConnectorConflict, ConnectorUnavailable) as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.get("/{project_id}/experiments/{experiment_id}/domains/{domain_id}")
async def get_domain_experiment(
    project_id: str,
    experiment_id: str,
    domain_id: str,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        head = await _domain_experiment(session, project_id, experiment_id, domain_id)
        return await _head_json(
            session,
            head,
            exposed_kind="domain_experiment",
            storage_kind="domain_experiment",
            parent_id=experiment_id,
        )
    except ExperimentServiceError as exc:
        raise _error(exc) from exc


async def _bind_domain_revision(
    session: AsyncSession,
    domain_session: AsyncSession,
    *,
    project_id: str,
    experiment_id: str,
    domain_id: str,
    domain_revision_id: str,
    idempotency_key: str,
    operation: str = "reverify",
) -> dict[str, Any]:
    return await bind_domain_to_hub(
        session,
        domain_session,
        project_id=project_id,
        global_experiment_id=experiment_id,
        domain_id=domain_id,
        expected_domain_revision_id=domain_revision_id,
        idempotency_key=idempotency_key,
        operation=operation,
    )


@_projects_router.get("/{project_id}/experiments/{experiment_id}/domains/{domain_id}/binding")
async def get_ngs_molbio_binding(
    project_id: str,
    experiment_id: str,
    domain_id: str,
    session: AsyncSession = Depends(get_experiment_session),
    domain_session: AsyncSession = Depends(get_molbio_ngs_session),
) -> dict[str, Any]:
    try:
        return await get_binding_status(
            session,
            domain_session,
            project_id=project_id,
            global_experiment_id=experiment_id,
            domain_id=domain_id,
        )
    except (ExperimentServiceError, ConnectorConflict, ConnectorUnavailable) as exc:
        raise _error(exc) from exc


@_projects_router.post("/{project_id}/experiments/{experiment_id}/domains/{domain_id}/upgrade")
async def upgrade_domain_experiment(
    project_id: str,
    experiment_id: str,
    domain_id: str,
    payload: DomainExperimentUpgradeRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
    domain_session: AsyncSession = Depends(get_molbio_ngs_session),
) -> dict[str, Any]:
    try:
        actor = await _require_mutation_owner(request, session, resource_id=project_id)
        head = await _domain_experiment(session, project_id, experiment_id, domain_id)
        current_payload = await _payload(session, head)
        if current_payload.get("schema") not in {"bms.domain-experiment.v1", "bms.domain-experiment.v2"}:
            raise HTTPException(status_code=409, detail={"code": "domain_contract_upgrade_not_required", "message": "Domain head is already on the current contract"})
        if current_payload.get("domain_kind") != payload.domain_kind:
            raise HTTPException(status_code=409, detail={"code": "domain_kind_mismatch", "message": "Domain kind is immutable"})
        successor = payload.model_dump(mode="json", by_alias=True, exclude={"expected_head_generation"})
        successor["created_by"] = actor
        successor = _complete_domain_v4_attestations(successor)
        revision = await save_hierarchy_revision(
            session,
            domain_id,
            "domain_experiment",
            successor,
            expected_head_generation=payload.expected_head_generation,
            lifecycle_operation="domain_contract_upgrade",
        )
        binding = None
        if successor.get("domain_kind") == "ngs_molbio":
            binding = await _bind_domain_revision(
                session,
                domain_session,
                project_id=project_id,
                experiment_id=experiment_id,
                domain_id=domain_id,
                domain_revision_id=revision.resource_id,
                idempotency_key=f"domain-upgrade:{domain_id}:{revision.resource_id}",
            )
        await session.commit()
        refreshed = await _domain_experiment(session, project_id, experiment_id, domain_id)
        result = await _head_json(
            session,
            refreshed,
            exposed_kind="domain_experiment",
            storage_kind="domain_experiment",
            parent_id=experiment_id,
        )
        if binding is not None:
            result["binding"] = binding
        return result
    except (ExperimentServiceError, ConnectorConflict, ConnectorUnavailable) as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.patch("/{project_id}/experiments/{experiment_id}/domains/{domain_id}")
async def patch_domain_experiment(
    project_id: str,
    experiment_id: str,
    domain_id: str,
    payload: DomainExperimentPatchRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
    domain_session: AsyncSession = Depends(get_molbio_ngs_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        head = await _domain_experiment(session, project_id, experiment_id, domain_id)
        if payload.model_fields_set - {'expected_head_generation', 'name', 'change_summary', 'tags'}:
            _require_current_contract(await _payload(session, head), aggregate_kind="domain_experiment")
        revision = await save_hierarchy_revision(
            session,
            domain_id,
            "domain_experiment",
            _complete_domain_v4_attestations(await _merge_patch(session, head, payload)),
            expected_head_generation=payload.expected_head_generation,
        )
        binding = None
        refreshed_payload = await _payload(session, head)
        if refreshed_payload.get("domain_kind") == "ngs_molbio" and refreshed_payload.get("schema") == "bms.domain-experiment.v4":
            binding = await _bind_domain_revision(
                session,
                domain_session,
                project_id=project_id,
                experiment_id=experiment_id,
                domain_id=domain_id,
                domain_revision_id=revision.resource_id,
                idempotency_key=f"domain-revision:{domain_id}:{revision.resource_id}",
            )
        await session.commit()
        refreshed = await _domain_experiment(session, project_id, experiment_id, domain_id)
        result = await _head_json(
            session,
            refreshed,
            exposed_kind="domain_experiment",
            storage_kind="domain_experiment",
            parent_id=experiment_id,
        )
        if binding is not None:
            result["binding"] = binding
        return result
    except (ExperimentServiceError, ConnectorConflict, ConnectorUnavailable) as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.post("/{project_id}/experiments/{experiment_id}/domains/{domain_id}/archive")
async def archive_domain_experiment(
    project_id: str,
    experiment_id: str,
    domain_id: str,
    payload: LifecycleRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
    domain_session: AsyncSession = Depends(get_molbio_ngs_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        head = await _domain_experiment(session, project_id, experiment_id, domain_id)
        domain_payload = await _payload(session, head)
        archived = await archive_aggregate(
            session,
            head.aggregate_id,
            expected_head_generation=payload.expected_head_generation,
        )
        binding = None
        if domain_payload.get("domain_kind") == "ngs_molbio" and domain_payload.get("schema") == "bms.domain-experiment.v4":
            binding = await _bind_domain_revision(
                session,
                domain_session,
                project_id=project_id,
                experiment_id=experiment_id,
                domain_id=domain_id,
                domain_revision_id=str(archived.current_revision_id),
                idempotency_key=f"domain-archive:{domain_id}:{archived.current_revision_id}",
            )
        await session.commit()
        result = await _head_json(
            session,
            archived,
            exposed_kind="domain_experiment",
            storage_kind="domain_experiment",
            parent_id=experiment_id,
        )
        if binding is not None:
            result["binding"] = binding
        return result
    except (ExperimentServiceError, ConnectorConflict, ConnectorUnavailable) as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.post("/{project_id}/experiments/{experiment_id}/domains/{domain_id}/restore")
async def restore_domain_experiment(
    project_id: str,
    experiment_id: str,
    domain_id: str,
    payload: LifecycleRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
    domain_session: AsyncSession = Depends(get_molbio_ngs_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        head = await _domain_experiment(session, project_id, experiment_id, domain_id)
        domain_payload = await _payload(session, head)
        restored = await restore_aggregate(
            session,
            head.aggregate_id,
            expected_head_generation=payload.expected_head_generation,
        )
        binding = None
        if domain_payload.get("domain_kind") == "ngs_molbio" and domain_payload.get("schema") == "bms.domain-experiment.v4":
            binding = await _bind_domain_revision(
                session,
                domain_session,
                project_id=project_id,
                experiment_id=experiment_id,
                domain_id=domain_id,
                domain_revision_id=str(restored.current_revision_id),
                idempotency_key=f"domain-restore:{domain_id}:{restored.current_revision_id}",
            )
        await session.commit()
        result = await _head_json(
            session,
            restored,
            exposed_kind="domain_experiment",
            storage_kind="domain_experiment",
            parent_id=experiment_id,
        )
        if binding is not None:
            result["binding"] = binding
        return result
    except (ExperimentServiceError, ConnectorConflict, ConnectorUnavailable) as exc:
        await session.rollback()
        raise _error(exc) from exc


async def _append_record_route(
    session: AsyncSession,
    *,
    project_id: str,
    subject_resource_id: str,
    payload: ResearchRecordRequest,
) -> dict[str, Any]:
    record = await append_research_record(
        session,
        workspace_id=project_id,
        subject_resource_id=subject_resource_id,
        record_kind=payload.record_kind,
        body=payload.body,
        author=payload.author,
        source_receipt_ids=payload.source_receipt_ids,
        supersedes_record_id=payload.supersedes_record_id,
    )
    await session.commit()
    return _record_json(record)


@_projects_router.get("/{project_id}/revisions")
async def list_project_revisions(
    project_id: str,
    cursor: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _project(session, project_id)
        return await _revisions(session, project_id, cursor, limit)
    except ExperimentServiceError as exc:
        raise _error(exc) from exc


@_projects_router.get("/{project_id}/experiments/{experiment_id}/revisions")
async def list_global_experiment_revisions(
    project_id: str,
    experiment_id: str,
    cursor: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _global_experiment(session, project_id, experiment_id)
        return await _revisions(session, experiment_id, cursor, limit)
    except ExperimentServiceError as exc:
        raise _error(exc) from exc


@_projects_router.get("/{project_id}/ngs-data-records")
async def list_ngs_data_records(
    project_id: str,
    cursor: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _project(session, project_id)
        page = await _records(session, project_id, "observation", cursor, limit, "bns.ngs-data-record.v1")
        return {"schema": "bns.ngs-data-record-list.v1", "items": [
            {"id": item["id"], "created_at": item["created_at"], "author": item["author"],
             "payload": NgsDataRecordRequest.model_validate_json(item["body"]).model_dump(mode="json", by_alias=True)}
            for item in page["items"]
        ], "next_cursor": page["next_cursor"]}
    except ExperimentServiceError as exc:
        raise _error(exc) from exc


@_projects_router.post("/{project_id}/ngs-data-records", status_code=status.HTTP_201_CREATED)
async def append_ngs_data_record(
    project_id: str,
    payload: NgsDataRecordRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        actor = await _require_mutation_owner(request, session, resource_id=project_id)
        await _project(session, project_id)
        body = canonical_json(payload.model_dump(mode="json", by_alias=True))
        existing = (await session.execute(select(ExperimentResearchRecord).where(
            ExperimentResearchRecord.subject_resource_id == project_id,
            ExperimentResearchRecord.record_kind == "observation",
            ExperimentResearchRecord.body.contains(f'"record_key":"{payload.record_key}"'),
        ))).scalars().first()
        if existing is not None:
            if existing.body != body:
                raise HTTPException(409, detail="This record key already contains different data. Start a new record.")
            record = _record_json(existing)
        else:
            for file in payload.files:
                expected_root = PurePosixPath("inputs", "bns-projects", project_id)
                relative = PurePosixPath(file.path)
                if relative.parent != expected_root or ".." in relative.parts:
                    raise HTTPException(422, detail="Uploaded files must belong to this Project's input directory.")
                try:
                    resolved = resolve_allowed_path(file.path)
                    if resolved.parent != resolve_allowed_path(str(expected_root)) or not resolved.is_file() or resolved.stat().st_size != file.size:
                        raise ValueError("missing file or changed size")
                except (ValueError, OSError) as exc:
                    raise HTTPException(422, detail="An uploaded input is missing or its size changed.") from exc
            record = await _append_record_route(session, project_id=project_id, subject_resource_id=project_id,
                payload=ResearchRecordRequest(record_kind="observation", body=body, author=actor))
        return {"id": record["id"], "created_at": record["created_at"], "author": record["author"],
                "payload": payload.model_dump(mode="json", by_alias=True)}
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.get("/{project_id}/records")
async def list_project_records(
    project_id: str,
    include_descendants: bool = False,
    kind: Literal["note", "observation", "decision", "conclusion"] | None = Query(default=None),
    body_schema: str | None = Query(default=None),
    exclude_schemas: list[str] | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _project(session, project_id)
        return await _records(
            session,
            project_id,
            kind,
            cursor,
            limit,
            body_schema=body_schema,
            include_descendants=include_descendants,
            exclude_schemas=exclude_schemas,
        )
    except ExperimentServiceError as exc:
        raise _error(exc) from exc


@_projects_router.post("/{project_id}/records", status_code=status.HTTP_201_CREATED)
async def append_project_record(
    project_id: str,
    payload: ResearchRecordRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        await _project(session, project_id)
        return await _append_record_route(session, project_id=project_id, subject_resource_id=project_id, payload=payload)
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.get("/{project_id}/experiments/{experiment_id}/records")
async def list_global_experiment_records(
    project_id: str,
    experiment_id: str,
    kind: Literal["note", "observation", "decision", "conclusion"] | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _global_experiment(session, project_id, experiment_id)
        return await _records(session, experiment_id, kind, cursor, limit)
    except ExperimentServiceError as exc:
        raise _error(exc) from exc


@_projects_router.post("/{project_id}/experiments/{experiment_id}/records", status_code=status.HTTP_201_CREATED)
async def append_global_experiment_record(
    project_id: str,
    experiment_id: str,
    payload: ResearchRecordRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        await _global_experiment(session, project_id, experiment_id)
        return await _append_record_route(session, project_id=project_id, subject_resource_id=experiment_id, payload=payload)
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.get("/{project_id}/experiments/{experiment_id}/domains/{domain_id}/records")
async def list_domain_experiment_records(
    project_id: str,
    experiment_id: str,
    domain_id: str,
    kind: Literal["note", "observation", "decision", "conclusion"] | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _domain_experiment(session, project_id, experiment_id, domain_id)
        return await _records(session, domain_id, kind, cursor, limit)
    except ExperimentServiceError as exc:
        raise _error(exc) from exc


@_projects_router.post("/{project_id}/experiments/{experiment_id}/domains/{domain_id}/records", status_code=status.HTTP_201_CREATED)
async def append_domain_experiment_record(
    project_id: str,
    experiment_id: str,
    domain_id: str,
    payload: ResearchRecordRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        await _domain_experiment(session, project_id, experiment_id, domain_id)
        return await _append_record_route(session, project_id=project_id, subject_resource_id=domain_id, payload=payload)
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


PROJECT_ANALYTICS_CONFIG_SCHEMA = "bms.project.analytics-config.v1"
STATS_TOOLKIT_RUN_VERIFIER = "bms.stats-toolkit.run.adapter.v1"
ANALYSIS_RUN_VERIFIER = "bms.analysis-run.adapter.v1"


class ProjectAnalyticsFactorRow(StrictRequestModel):
    job_id: str = Field(min_length=1, max_length=255)
    row_factor: str = Field(min_length=1, max_length=128)
    col_factor: str = Field(min_length=1, max_length=128)
    expected_positive: bool | None = None
    subgroup: str | None = Field(default=None, max_length=128)
    label: str | None = Field(default=None, max_length=255)


class ProjectAnalyticsSubdomain(StrictRequestModel):
    name: str = Field(min_length=1, max_length=64)
    ranges: list[tuple[int, int]] = Field(min_length=1, max_length=32)


class ProjectAnalyticsPocketPair(StrictRequestModel):
    label: str = Field(min_length=1, max_length=128)
    pos_a: int
    pos_b: int


class ProjectAnalyticsSavedCohort(StrictRequestModel):
    id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=160)
    job_ids: list[str] = Field(default_factory=list)
    filter_query: str | None = Field(default=None, max_length=255)
    created_at: str | None = Field(default=None, max_length=64)


class ProjectAnalyticsConfigPayload(StrictRequestModel):
    schema_name: Literal["bms.project.analytics-config.v1"] = Field(
        default=PROJECT_ANALYTICS_CONFIG_SCHEMA,
        alias="schema",
    )
    title: str = Field(default="Project Analytics Configuration", min_length=1, max_length=255)
    reference_label: str | None = Field(default=None, max_length=128)
    reference_offset: int = 1
    rigid_core_plddt_cutoff: float = Field(default=80.0, ge=0.0, le=100.0)
    exclude_ranges: list[tuple[int, int]] = Field(default_factory=list)
    factor_rows: list[ProjectAnalyticsFactorRow] = Field(default_factory=list)
    subdomains: list[ProjectAnalyticsSubdomain] = Field(default_factory=list)
    pocket_pairs: list[ProjectAnalyticsPocketPair] = Field(default_factory=list)
    residue_crosswalk: dict[str, dict[str, int]] = Field(default_factory=dict)
    linked_msa_receipt_id: str | None = Field(default=None, max_length=255)
    saved_cohorts: list[ProjectAnalyticsSavedCohort] = Field(default_factory=list)


@_projects_router.get("/{project_id}/analytics/config")
async def get_project_analytics_config(
    project_id: str,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        await _project(session, project_id)
        page = await _records(
            session,
            project_id,
            "decision",
            None,
            10,
            body_schema=PROJECT_ANALYTICS_CONFIG_SCHEMA,
        )
        items = page.get("items") or []
        if not items:
            return {
                "project_id": project_id,
                "record_id": None,
                "supersedes_record_id": None,
                "created_at": None,
                "author": None,
                "config": ProjectAnalyticsConfigPayload().model_dump(mode="json", by_alias=True),
            }
        latest = items[0]
        parsed = ProjectAnalyticsConfigPayload.model_validate_json(latest["body"])
        return {
            "project_id": project_id,
            "record_id": latest["id"],
            "supersedes_record_id": latest["supersedes_record_id"],
            "created_at": latest["created_at"],
            "author": latest["author"],
            "config": parsed.model_dump(mode="json", by_alias=True),
        }
    except ExperimentServiceError as exc:
        raise _error(exc) from exc


@_projects_router.put("/{project_id}/analytics/config")
async def save_project_analytics_config(
    project_id: str,
    payload: ProjectAnalyticsConfigPayload,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
) -> dict[str, Any]:
    try:
        actor = await _require_mutation_owner(request, session, resource_id=project_id)
        await _project(session, project_id)
        for sub in payload.subdomains:
            for start, end in sub.ranges:
                if start > end:
                    raise HTTPException(422, detail=f"Subdomain {sub.name!r} has inverted interval [{start}, {end}]")
        for start, end in payload.exclude_ranges:
            if start > end:
                raise HTTPException(422, detail=f"Excluded range has inverted interval [{start}, {end}]")
        prev_page = await _records(
            session,
            project_id,
            "decision",
            None,
            1,
            body_schema=PROJECT_ANALYTICS_CONFIG_SCHEMA,
        )
        prev_id = prev_page["items"][0]["id"] if prev_page.get("items") else None
        body = canonical_json(payload.model_dump(mode="json", by_alias=True))
        record = await _append_record_route(
            session,
            project_id=project_id,
            subject_resource_id=project_id,
            payload=ResearchRecordRequest(
                record_kind="decision",
                body=body,
                author=actor,
                supersedes_record_id=prev_id,
            ),
        )
        return {
            "project_id": project_id,
            "record_id": record["id"],
            "supersedes_record_id": record["supersedes_record_id"],
            "created_at": record["created_at"],
            "author": record["author"],
            "config": payload.model_dump(mode="json", by_alias=True),
        }
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


class StatsHandoffRequest(StrictRequestModel):
    stats_run_id: str = Field(min_length=1, max_length=255)
    entity_kind: Literal["stats_toolkit_run", "analysis_run"] = "stats_toolkit_run"
    toolkit_version: str = Field(default="1.3.0", min_length=1, max_length=128)
    title: str | None = Field(default=None, max_length=255)
    caption: str | None = Field(default=None, max_length=4000)
    tool_id: str | None = Field(default=None, max_length=128)
    source_resource_ids: list[str] = Field(default_factory=list)
    source_content_digests: list[str] = Field(default_factory=list)
    source_job_ids: list[str] = Field(default_factory=list)
    analysis_run_ids: list[str] = Field(default_factory=list)
    result_content_digest: str | None = Field(default=None, min_length=64, max_length=64)
    result_generation_or_revision: str = Field(default="1", min_length=1, max_length=255)
    acknowledgement: dict[str, Any] = Field(default_factory=dict)


class ProjectRunLabelPatchRequest(StrictRequestModel):
    entity_kind: Literal["analysis_run", "stats_toolkit_run"] | None = None
    title: str | None = Field(default=None, max_length=255)
    caption: str | None = Field(default=None, max_length=4000)
    sync_remote: bool = True


@_projects_router.post("/{project_id}/analytics/stats-handoffs", status_code=status.HTTP_201_CREATED)
async def register_stats_toolkit_handoff(
    project_id: str,
    payload: StatsHandoffRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
    core_session: AsyncSession = Depends(get_core_session),
) -> dict[str, Any]:
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        await _project(session, project_id)
        if len(payload.source_resource_ids) != len(payload.source_content_digests):
            raise ExperimentOperationError("Stats Toolkit source IDs and digests must have equal length")
        if not payload.source_resource_ids and not payload.source_job_ids and not payload.analysis_run_ids:
            raise ExperimentOperationError(
                "Stats Toolkit handoff requires at least one source_resource_id, source_job_id, or analysis_run_id"
            )
        for resource_id, digest in zip(payload.source_resource_ids, payload.source_content_digests):
            resource = await session.get(ExperimentResource, resource_id)
            if resource is None or (resource.id != project_id and resource.workspace_id != project_id):
                raise ExperimentOperationError("Stats Toolkit source is not owned by this workspace")
            if len(digest) != 64 or digest != digest.lower() or any(char not in "0123456789abcdef" for char in digest):
                raise ExperimentOperationError("Stats Toolkit source digest must be lowercase SHA-256")

        from database import AnalysisRun, Job
        from services.stats_toolkit_client import (
            StatsToolkitError,
            StatsToolkitUnavailableError,
            get_stats_toolkit_client,
        )

        validated_job_ids: list[str] = []
        if payload.source_job_ids:
            unique_jids = list(dict.fromkeys(str(j).strip() for j in payload.source_job_ids if str(j).strip()))
            if unique_jids:
                existing_jids: set[str] = set()
                for i in range(0, len(unique_jids), 400):
                    chunk = unique_jids[i : i + 400]
                    existing_jids.update(
                        (await core_session.execute(select(Job.id).where(Job.id.in_(chunk)))).scalars().all()
                    )
                missing_jids = [jid for jid in unique_jids if jid not in existing_jids]
                if missing_jids:
                    raise HTTPException(
                        status_code=404,
                        detail=f"Referenced source jobs not found: {', '.join(missing_jids[:5])}",
                    )
                validated_job_ids = unique_jids

        verified_at = datetime.now(timezone.utc).isoformat()
        resolved_tool_id = payload.tool_id
        resolved_toolkit_version = payload.toolkit_version
        resolved_revision = payload.result_generation_or_revision
        resolved_digest = payload.result_content_digest
        store_id = "stats-toolkit"
        verification_authority = STATS_TOOLKIT_RUN_VERIFIER
        reopen_uri = f"/stats?run_id={quote(payload.stats_run_id, safe='')}"
        verified_envelope_meta: dict[str, Any] = {}

        if payload.entity_kind == "analysis_run":
            analysis_run = await core_session.get(AnalysisRun, payload.stats_run_id)
            if analysis_run is None:
                raise HTTPException(status_code=404, detail=f"AnalysisRun not found: {payload.stats_run_id}")
            if str(analysis_run.status) != "completed":
                raise HTTPException(
                    status_code=409,
                    detail=f"AnalysisRun {payload.stats_run_id} is not completed (status={analysis_run.status})",
                )
            store_id = "core"
            verification_authority = ANALYSIS_RUN_VERIFIER
            resolved_tool_id = str(analysis_run.analysis_type)
            params = analysis_run.params_json or {}
            sources = (analysis_run.summary_json or {}).get("source_job_ids")
            if sources is None and params.get("job_ids"):
                sources = [*params["job_ids"], *(params.get("apo_job_ids") or [])]
            if sources is not None:
                validated_job_ids = list(dict.fromkeys(sources))
            resolved_revision = str(analysis_run.code_version or payload.result_generation_or_revision)
            from services.project_hub import analytics_open_href_for_run
            reopen_uri = analytics_open_href_for_run(project_id, payload.stats_run_id, str(analysis_run.analysis_type))
            digest_basis = {
                "analysis_run_id": str(analysis_run.id),
                "analysis_type": str(analysis_run.analysis_type),
                "cache_key": str(analysis_run.cache_key),
                "code_version": str(analysis_run.code_version),
                "input_signature": str(analysis_run.input_signature),
            }
            resolved_digest = resolved_digest or hashlib.sha256(canonical_json(digest_basis).encode("utf-8")).hexdigest()
            verified_envelope_meta = {
                "analysis_type": str(analysis_run.analysis_type),
                "cache_key": str(analysis_run.cache_key),
            }
        else:
            client = get_stats_toolkit_client()
            try:
                envelope = await asyncio.to_thread(client.get_run, payload.stats_run_id)
            except StatsToolkitUnavailableError as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            except StatsToolkitError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            run_status = str(envelope.get("status") or "").strip().lower()
            if run_status != "completed":
                raise HTTPException(
                    status_code=409,
                    detail=f"Stats Toolkit run {payload.stats_run_id} is not completed (status={run_status or 'unknown'})",
                )
            tool_obj = envelope.get("tool") if isinstance(envelope.get("tool"), dict) else {}
            resolved_tool_id = str(envelope.get("tool_id") or tool_obj.get("id") or resolved_tool_id or "stats_toolkit")
            resolved_toolkit_version = str(
                envelope.get("tool_version") or tool_obj.get("version") or payload.toolkit_version
            )
            resolved_revision = str(envelope.get("method_version") or payload.result_generation_or_revision)
            digest_basis = {
                "run_id": str(envelope.get("run_id") or payload.stats_run_id),
                "workspace_id": str(envelope.get("workspace_id") or ""),
                "tool_id": resolved_tool_id,
                "tool_version": resolved_toolkit_version,
                "result": envelope.get("result"),
            }
            resolved_digest = resolved_digest or hashlib.sha256(canonical_json(digest_basis).encode("utf-8")).hexdigest()
            verified_envelope_meta = {
                "workspace_id": str(envelope.get("workspace_id") or ""),
                "tool_id": resolved_tool_id,
                "tool_version": resolved_toolkit_version,
            }

        if len(resolved_digest) != 64 or resolved_digest != resolved_digest.lower() or any(
            char not in "0123456789abcdef" for char in resolved_digest
        ):
            raise ExperimentOperationError("Stats Toolkit result digest must be lowercase SHA-256")

        contract_payload = {
            "schema": "bms.experiment.stats-handoff.v1",
            "store_id": store_id,
            "entity_kind": payload.entity_kind,
            "entity_id": payload.stats_run_id,
            "entity_revision_id": resolved_revision,
            "content_digest": resolved_digest,
            "tool_id": resolved_tool_id,
            "toolkit_version": resolved_toolkit_version,
            "source_resource_ids": payload.source_resource_ids,
            "source_content_digests": payload.source_content_digests,
            "source_job_ids": validated_job_ids,
            "analysis_run_ids": list(dict.fromkeys(str(a).strip() for a in payload.analysis_run_ids if str(a).strip())),
        }
        contract_digest = hashlib.sha256(canonical_json(contract_payload).encode("utf-8")).hexdigest()

        verified_ack = {
            "schema": "bms.global.external-entity-receipt.v1",
            "verifier_id": verification_authority,
            "store_id": store_id,
            "entity_kind": payload.entity_kind,
            "entity_id": payload.stats_run_id,
            "entity_revision_id": resolved_revision,
            "content_digest": resolved_digest,
            "contract_digest": contract_digest,
            "availability": "available",
            "source_build_revision": resolved_toolkit_version,
            "verified_at": verified_at,
            "reopen_uri": reopen_uri,
            "metadata": {
                **contract_payload,
                "title": (
                    (payload.title or "").strip()
                    or (
                        str(envelope.get("title") or "").strip()
                        if payload.entity_kind == "stats_toolkit_run"
                        else str(getattr(analysis_run, "title", None) or "").strip()
                    )
                    or resolved_tool_id
                    or payload.stats_run_id
                ),
                **(
                    {
                        "caption": (
                            (payload.caption or "").strip()
                            or (
                                str(envelope.get("notes") or "").strip()
                                if payload.entity_kind == "stats_toolkit_run"
                                else str(getattr(analysis_run, "caption", None) or "").strip()
                            )
                        )
                    }
                    if (
                        (payload.caption or "").strip()
                        or (
                            payload.entity_kind == "stats_toolkit_run"
                            and str(envelope.get("notes") or "").strip()
                        )
                        or (
                            payload.entity_kind == "analysis_run"
                            and str(getattr(analysis_run, "caption", None) or "").strip()
                        )
                    )
                    else {}
                ),
                "verified_source": verified_envelope_meta,
                "caller_acknowledgement": dict(payload.acknowledgement),
            },
        }

        receipt = await register_external_entity_receipt(
            session,
            workspace_id=project_id,
            store_id=store_id,
            entity_kind=payload.entity_kind,
            entity_id=payload.stats_run_id,
            generation_or_revision=resolved_revision,
            content_digest=resolved_digest,
            availability="available",
            verification_authority=verification_authority,
            acknowledgement=verified_ack,
        )
        await session.commit()
        resolved_title = verified_ack["metadata"]["title"]
        resolved_caption = verified_ack["metadata"].get("caption")
        if (payload.title and payload.title.strip()) or (payload.caption and payload.caption.strip()):
            from database import ProjectRunLabel
            label_row = await core_session.get(
                ProjectRunLabel, (project_id, payload.entity_kind, payload.stats_run_id)
            )
            now_utc = datetime.utcnow()
            if label_row is None:
                label_row = ProjectRunLabel(
                    project_id=project_id,
                    entity_kind=payload.entity_kind,
                    run_id=payload.stats_run_id,
                    title=(payload.title or "").strip() or None,
                    caption=(payload.caption or "").strip() or None,
                    updated_at=now_utc,
                )
                core_session.add(label_row)
            else:
                if payload.title and payload.title.strip():
                    label_row.title = payload.title.strip()
                if payload.caption and payload.caption.strip():
                    label_row.caption = payload.caption.strip()
                label_row.updated_at = now_utc
            if payload.entity_kind == "analysis_run":
                if payload.title and payload.title.strip():
                    analysis_run.title = payload.title.strip()
                if payload.caption and payload.caption.strip():
                    analysis_run.caption = payload.caption.strip()
            await core_session.commit()
            if payload.entity_kind == "stats_toolkit_run":
                try:
                    sync_client = get_stats_toolkit_client()
                    if hasattr(sync_client, "update_run_metadata"):
                        await asyncio.to_thread(
                            sync_client.update_run_metadata,
                        payload.stats_run_id,
                            title=(payload.title.strip() if payload.title and payload.title.strip() else ...),
                            notes=(payload.caption.strip() if payload.caption and payload.caption.strip() else ...),
                        )
                except (StatsToolkitUnavailableError, StatsToolkitError):
                    pass
        return {
            "schema": "bms.experiment.stats-handoff.v1",
            "receipt_id": receipt.id,
            "project_id": project_id,
            "workspace_id": project_id,
            "entity_kind": payload.entity_kind,
            "stats_run_id": payload.stats_run_id,
            "tool_id": resolved_tool_id,
            "title": resolved_title,
            "caption": resolved_caption,
            "result_content_digest": receipt.content_digest,
            "contract_digest": contract_digest,
            "verification_authority": receipt.verification_authority,
            "availability": receipt.availability,
            "reopen_uri": reopen_uri,
            "source_resource_ids": payload.source_resource_ids,
            "source_job_ids": validated_job_ids,
            "toolkit_version": resolved_toolkit_version,
        }
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


@_projects_router.patch("/{project_id}/analytics/runs/{run_id}")
async def update_project_analytics_run_label(
    project_id: str,
    run_id: str,
    payload: ProjectRunLabelPatchRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
    core_session: AsyncSession = Depends(get_core_session),
) -> dict[str, Any]:
    if "title" not in payload.model_fields_set and "caption" not in payload.model_fields_set:
        raise HTTPException(status_code=422, detail="Provide title and/or caption to update")
    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        await _project(session, project_id)
    except ExperimentServiceError as exc:
        raise _error(exc) from exc

    from database import AnalysisRun, ProjectRunLabel
    from experiment_models import ExperimentExternalEntityReceipt

    clean_run_id = run_id.strip()
    if not clean_run_id or len(clean_run_id) > 255:
        raise HTTPException(status_code=422, detail="Invalid run_id")

    analysis_run = await core_session.get(AnalysisRun, clean_run_id)
    resolved_kind = payload.entity_kind
    if resolved_kind is None:
        if analysis_run is not None:
            resolved_kind = "analysis_run"
        else:
            receipt_row = (
                await session.execute(
                    select(ExperimentExternalEntityReceipt.entity_kind).where(
                        ExperimentExternalEntityReceipt.workspace_id == project_id,
                        ExperimentExternalEntityReceipt.entity_id == clean_run_id,
                        ExperimentExternalEntityReceipt.entity_kind.in_(
                            ("stats_toolkit_run", "analysis_run")
                        ),
                    ).limit(1)
                )
            ).scalar_one_or_none()
            if receipt_row is None:
                raise HTTPException(status_code=404, detail=f"Analytics run not found: {clean_run_id}")
            resolved_kind = str(receipt_row)
    elif resolved_kind == "analysis_run" and analysis_run is None:
        receipt_exists = (
            await session.execute(
                select(ExperimentExternalEntityReceipt.id).where(
                    ExperimentExternalEntityReceipt.workspace_id == project_id,
                    ExperimentExternalEntityReceipt.entity_id == clean_run_id,
                    ExperimentExternalEntityReceipt.entity_kind == "analysis_run",
                ).limit(1)
            )
        ).scalar_one_or_none()
        if receipt_exists is None:
            raise HTTPException(status_code=404, detail=f"AnalysisRun not found: {clean_run_id}")
    elif resolved_kind == "stats_toolkit_run":
        receipt_exists = (
            await session.execute(
                select(ExperimentExternalEntityReceipt.id).where(
                    ExperimentExternalEntityReceipt.workspace_id == project_id,
                    ExperimentExternalEntityReceipt.entity_id == clean_run_id,
                    ExperimentExternalEntityReceipt.entity_kind == "stats_toolkit_run",
                ).limit(1)
            )
        ).scalar_one_or_none()
        if receipt_exists is None:
            raise HTTPException(status_code=404, detail=f"Stats Toolkit run not linked to this project: {clean_run_id}")

    now_utc = datetime.utcnow()
    label_row = await core_session.get(
        ProjectRunLabel, (project_id, resolved_kind, clean_run_id)
    )
    if label_row is None:
        init_title: str | None = None
        init_caption: str | None = None
        if resolved_kind == "analysis_run" and analysis_run is not None:
            init_title = getattr(analysis_run, "title", None)
            init_caption = getattr(analysis_run, "caption", None)
        else:
            existing_ack_json = (
                await session.execute(
                    select(ExperimentExternalEntityReceipt.acknowledgement_json)
                    .where(
                        ExperimentExternalEntityReceipt.workspace_id == project_id,
                        ExperimentExternalEntityReceipt.entity_kind == resolved_kind,
                        ExperimentExternalEntityReceipt.entity_id == clean_run_id,
                    )
                    .order_by(ExperimentExternalEntityReceipt.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if existing_ack_json:
                try:
                    parsed_ack = json.loads(existing_ack_json)
                    if isinstance(parsed_ack, dict):
                        ack_meta = parsed_ack.get("metadata") if isinstance(parsed_ack.get("metadata"), dict) else {}
                        init_title = str(ack_meta.get("title") or parsed_ack.get("title") or "").strip() or None
                        init_caption = str(ack_meta.get("caption") or parsed_ack.get("caption") or "").strip() or None
                except Exception:
                    pass
        label_row = ProjectRunLabel(
            project_id=project_id,
            entity_kind=resolved_kind,
            run_id=clean_run_id,
            title=init_title,
            caption=init_caption,
            updated_at=now_utc,
        )
        core_session.add(label_row)

    title_patch: Any = ...
    caption_patch: Any = ...
    if "title" in payload.model_fields_set:
        clean_title = (payload.title or "").strip() or None
        label_row.title = clean_title
        title_patch = clean_title
        if resolved_kind == "analysis_run" and analysis_run is not None:
            analysis_run.title = clean_title
    if "caption" in payload.model_fields_set:
        clean_caption = (payload.caption or "").strip() or None
        label_row.caption = clean_caption
        caption_patch = clean_caption
        if resolved_kind == "analysis_run" and analysis_run is not None:
            analysis_run.caption = clean_caption
    label_row.updated_at = now_utc
    await core_session.commit()

    remote_synced = False
    if resolved_kind == "stats_toolkit_run" and payload.sync_remote:
        from services.stats_toolkit_client import (
            StatsToolkitError,
            StatsToolkitUnavailableError,
            get_stats_toolkit_client,
        )
        try:
            client = get_stats_toolkit_client()
            await asyncio.to_thread(
                client.update_run_metadata,
                clean_run_id,
                title=title_patch,
                notes=caption_patch,
            )
            remote_synced = True
        except (StatsToolkitUnavailableError, StatsToolkitError):
            remote_synced = False

    return {
        "project_id": project_id,
        "run_id": clean_run_id,
        "entity_kind": resolved_kind,
        "title": label_row.title,
        "caption": label_row.caption,
        "updated_at": label_row.updated_at.isoformat() + "Z",
        "remote_synced": remote_synced,
    }


class ProjectDetachRequest(StrictRequestModel):
    target_id: str = Field(min_length=1, max_length=255)
    kind: str | None = Field(default=None, max_length=64)
    receipt_id: str | None = Field(default=None, max_length=128)
    domain_experiment_id: str | None = Field(default=None, max_length=128)
    experiment_id: str | None = Field(default=None, max_length=128)


@_projects_router.post("/{project_id}/detach")
async def detach_project_item(
    project_id: str,
    payload: ProjectDetachRequest,
    request: Request,
    session: AsyncSession = Depends(get_experiment_session),
    core_session: AsyncSession = Depends(get_core_session),
    native_session: AsyncSession = Depends(get_molbio_ngs_session),
) -> dict[str, Any]:
    """Detach a non-molecular item (NGS job, ONT run, sample, reference, or alignment) from a Project.

    Canonical jobs, instrument runs, and files in their source stores remain untouched.
    """
    from sqlalchemy import delete as sa_delete, or_ as sa_or
    from database import ProjectJobCard
    from experiment_models import (
        ExperimentExternalEntityReceipt,
        ExperimentLaunchContext,
        ExperimentLineageEdge,
        ExperimentRunAttempt,
    )
    from molbio_ngs_models import MolBioNGSReferenceResource, MolBioNGSSample

    try:
        await _require_mutation_owner(request, session, resource_id=project_id)
        await _project(session, project_id)

        removed = {
            "receipts": 0,
            "samples": 0,
            "references": 0,
            "job_cards": 0,
            "launch_contexts": 0,
            "run_attempts": 0,
        }
        kind = (payload.kind or "").strip().lower() or None
        target_id = payload.target_id.strip()
        now_iso = datetime.now(timezone.utc).isoformat()

        # 1. Detach matching external entity receipts & their project lineage edges.
        receipt_cond = [ExperimentExternalEntityReceipt.workspace_id == project_id]
        if payload.receipt_id:
            receipt_cond.append(ExperimentExternalEntityReceipt.resource_id == payload.receipt_id)
        else:
            receipt_cond.append(ExperimentExternalEntityReceipt.entity_id == target_id)
        receipt_rows = (
            await session.execute(select(ExperimentExternalEntityReceipt).where(*receipt_cond))
        ).scalars().all()
        if receipt_rows:
            res_ids = [r.resource_id for r in receipt_rows]
            await session.execute(
                sa_delete(ExperimentLineageEdge).where(
                    ExperimentLineageEdge.workspace_id == project_id,
                    sa_or(
                        ExperimentLineageEdge.target_resource_id.in_(res_ids),
                        ExperimentLineageEdge.source_resource_id.in_(res_ids),
                    ),
                )
            )
            for row in receipt_rows:
                await session.delete(row)
            removed["receipts"] = len(receipt_rows)

        # 2. Detach native NGS sample / reference resources by archiving membership in this project's domains.
        if kind in {"ngs_sample", "ngs_reference"}:
            dom_stmt = select(ExperimentAggregateHead.aggregate_id).where(
                ExperimentAggregateHead.workspace_id == project_id,
                ExperimentAggregateHead.aggregate_kind == "domain_experiment",
            )
            if payload.domain_experiment_id:
                dom_stmt = dom_stmt.where(
                    ExperimentAggregateHead.aggregate_id == payload.domain_experiment_id
                )
            dom_ids = list((await session.execute(dom_stmt)).scalars().all())
            if dom_ids:
                try:
                    if kind == "ngs_sample":
                        samples = (
                            await native_session.execute(
                                select(MolBioNGSSample).where(
                                    MolBioNGSSample.global_domain_experiment_id.in_(dom_ids),
                                    MolBioNGSSample.id == target_id,
                                    MolBioNGSSample.archived_at.is_(None),
                                )
                            )
                        ).scalars().all()
                        for sample in samples:
                            sample.archived_at = now_iso
                            sample.updated_at = now_iso
                        removed["samples"] = len(samples)
                    elif kind == "ngs_reference":
                        refs = (
                            await native_session.execute(
                                select(MolBioNGSReferenceResource).where(
                                    MolBioNGSReferenceResource.global_domain_experiment_id.in_(dom_ids),
                                    MolBioNGSReferenceResource.id == target_id,
                                    MolBioNGSReferenceResource.archived_at.is_(None),
                                )
                            )
                        ).scalars().all()
                        for ref in refs:
                            ref.archived_at = now_iso
                            ref.updated_at = now_iso
                        removed["references"] = len(refs)
                except HTTPException as exc:
                    if exc.status_code != 503:
                        raise

        # 3. Detach job-card, launch-context, and run-attempt job associations for job-backed items.
        if kind in {None, "ngs_job", "alignment", "in_silico"}:
            cards = (
                await core_session.execute(
                    select(ProjectJobCard).where(ProjectJobCard.project_id == project_id)
                )
            ).scalars().all()
            for card in cards:
                changed = False
                if card.active_job_id == target_id:
                    card.active_job_id = None
                    changed = True
                if isinstance(card.run_history_job_ids, list) and target_id in card.run_history_job_ids:
                    card.run_history_job_ids = [jid for jid in card.run_history_job_ids if jid != target_id]
                    changed = True
                if changed:
                    removed["job_cards"] += 1

            lcs = (
                await session.execute(
                    select(ExperimentLaunchContext).where(
                        ExperimentLaunchContext.project_id == project_id,
                        ExperimentLaunchContext.canonical_job_id == target_id,
                    )
                )
            ).scalars().all()
            for lc in lcs:
                lc.canonical_job_id = None
            removed["launch_contexts"] = len(lcs)

            attempts = (
                await session.execute(
                    select(ExperimentRunAttempt).where(
                        ExperimentRunAttempt.workspace_id == project_id,
                        ExperimentRunAttempt.scheduler_job_id == target_id,
                    )
                )
            ).scalars().all()
            for attempt in attempts:
                attempt.scheduler_job_id = None
            removed["run_attempts"] = len(attempts)

        total_removed = sum(removed.values())
        if total_removed == 0:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": "Project attachment not found"},
            )

        await session.commit()
        if removed["job_cards"]:
            await core_session.commit()
        if removed["samples"] or removed["references"]:
            await native_session.commit()

        return {
            "schema": "bms.project.detach-result.v1",
            "detached": True,
            "project_id": project_id,
            "target_id": target_id,
            "kind": kind,
            "removed": removed,
        }
    except ExperimentServiceError as exc:
        await session.rollback()
        raise _error(exc) from exc


router = APIRouter(tags=["projects"])
router.include_router(_projects_router)
router.include_router(_domain_ops_router)

__all__ = [
    "router",
    "WorkflowSetupCreateRequest",
    "_edition_adapter",
    "_launch_context_document",
    "_service_error",
    "get_core_session",
    "list_domain_adapters",
]

