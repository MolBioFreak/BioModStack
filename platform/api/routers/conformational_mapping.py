"""Authenticated typed API for canonical conformational mapping."""

from __future__ import annotations

from services.conformational_mapping import submission as cm_submission


from services.scientific_artifacts.query import artifact_query

import asyncio
import hashlib
import httpx
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import uuid
import copy
import stat
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, BinaryIO, Literal, Mapping, Sequence, cast
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema, field_validator, model_validator
from sqlalchemy import Text, cast as sql_cast, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from database import (
    ConformationalMappingArtifact,
    ConformationalMappingRecord,
    ConformationalMappingRequest,
    ConformationalMappingSource,
    Job,
    get_session,
)
from paths import (
    _candidate_data_roots,
    get_data_root,
    get_results_dir,
    get_container_dir,
    get_weights_root,
)
from services.conformational_mapping.contracts import FeaturePolicy, candidate_id, canonical_sha256, validate_schema
from services.conformational_mapping.import_stager import (
    ImportStagingError,
    RegisteredArtifact,
    read_registered_artifact,
    stage_registered_artifacts,
    stage_registered_assets,
    verify_registered_artifact,
)
from services.conformational_mapping.import_snapshot import (
    ImportSnapshotError,
    MAX_IMPORT_MMCIF_BYTES,
    build_import_snapshot_from_mmcif,
    build_staged_import_snapshots,
)
from services.conformational_mapping import frustratometer_adapter as _frustratometer_runtime
from services.conformational_mapping.frustratometer_adapter import (
    FrustratometerAdapterError,
    build_cm_frustratometer_source_inspection,
)
from services.conformational_mapping.persistence import (
    ConformationalPersistenceError,
    MAX_STATE_LANDSCAPE_ANALYSIS_PAGE_OFFSET,
    StateLandscapeAnalysisProjectionAbsent,
    StateLandscapeAnalysisProjectionAmbiguous,

    get_request,
    issue_request_capability,
    paged_landscape,
    paged_state_landscape_analysis_rows,
    persist_derived_record,
    register_prepared_request,
    resolve_json_value,
    resolve_state_landscape_analysis_projection,
    state_landscape_analysis_artifact,
    state_landscape_analysis_pair_summaries,
    transition_request,
)
from services.conformational_mapping.mutagenesis_handoff import MutagenesisHandoffError, prepare_handoff
from services.conformational_mapping.resampling import ResamplingError, materialize_resampling_pair
from services.conformational_mapping.request_builder import (
    ConformationalMappingRequestError,
    bind_materialized_source_snapshot,
    materialize_trusted_internal_request,
    validate_materialized_coordinate_plan,
    validate_request_params,
    validate_request_controls,
)
from services.conformational_mapping.rcsb_source import (
    RcsbSourceError,
    discover_rcsb_contexts,
    resolve_and_materialize_rcsb_selection,
)
from services.scientific_artifacts import (
    ScientificArtifactError,
    artifact_root,
    is_artifact_reference,
    query_json_envelope_page,
    require_artifact_reference,
    resolve_json_envelope_fields,
)
from services.storage_blobs import hydrate_if_blob_ref, is_blob_ref
from schemas import ExecutionPolicy
from services.remote_execution.targets import ExecutionTargetError, submission_target_fields
from services.job_control import cancel_job_lineage
from services.conformational_mapping.submission import SubmitRequest
from services.conformational_mapping.bioemu2_contract import BIOEMU2_BACKEND
from services.conformational_mapping.bioemu2_rmsf import (
    BIOEMU2_MDS_ARTIFACT_FILENAME,
    build_bioemu2_rmsf_status_payload,
    get_or_compute_bioemu2_rmsf,
    resolve_bioemu2_canonical_result_dir,
    serialize_bioemu2_rmsf_csv,
)
from services.workflow_request_types import NativeWorkflowDependencyRequest


router = APIRouter(prefix="/api/conformational-mapping", tags=["conformational-mapping"])
_COOKIE_PREFIX = "bms_cm_access_"
_CM_RESULT_INLINE_MAX_BYTES = 256 * 1024
_CM_RESULT_INLINE_MAX_ROWS = 4096
_CM_RESULT_INITIAL_PAGE_SIZE = 10
_CM_RESULT_PAGE_SIZE = 100
_CM_RESULT_COLLECTIONS: dict[str, tuple[str, ...]] = {
    "analysis": ("results", "support_records", "pair_ledger", "exclusions", "clash_records"),
    "support": ("records", "pair_ledger", "clash_records"),
    "missingness": ("result_records", "coordinate_exclusions"),
    "structure_map": ("rows",),
    "bioemu2_mds": ("coordinates",),
    "bioemu2_convergence": ("rollouts",),
}
_CM_RESULT_SUMMARY_FIELDS: dict[str, tuple[str, ...]] = {
    "analysis": (
        "schema_name", "schema_version", "analysis_id", "source_ensemble_sha256",
        "source_landscape_sha256", "formula_version", "expected_strata", "ranking_policy",
        "exclusions", "pair_ledger", "stats_status", "stats_unavailable_reason", "stats_runs",
    ),
    "support": (
        "schema_name", "schema_version", "analysis_id", "request_id",
        "source_analysis_sha256", "pair_ledger", "ranking_policy",
    ),
    "missingness": (
        "schema_name", "schema_version", "analysis_id", "request_id",
        "source_analysis_sha256", "coordinate_exclusions",
    ),
    "structure_map": (
        "schema_name", "schema_version", "target_id", "candidate_id", "original_cif_sha256",
        "source_format", "source_sha256", "source_bytes", "normalized_pdb_sha256",
        "selected_source_model", "altloc_policy", "normalizer_version",
    ),
    "bioemu2_mds": (
        "schema_name", "schema_version", "status", "stats_backend", "stats_tool_id",
        "stats_run", "candidate_ids", "cluster_labels", "medoid_indices",
        "silhouette_score", "cluster_summary", "reason", "analysis_run_id",
    ),
    "bioemu2_convergence": (
        "schema_name", "schema_version", "status", "reason", "minimum_frames",
        "lag_time_ns", "stats_backend", "stats_tool_id", "stats_method_version",
        "stats_run", "stats_runs", "analysis_run_id", "errors",
    ),
}


class CmFrustratometerInspectableEntity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    entity_instance_id: str = Field(min_length=1)
    source_entity_id: str | None
    label_asym_id: str | None
    auth_asym_id: str | None
    pdb_chain_id: str | None


class CmFrustratometerSequenceSpan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    entity_instance_id: str = Field(min_length=1)
    source_entity_id: str | None
    label_asym_id: str | None
    auth_asym_id: str | None
    sequence_start: int = Field(ge=1)
    sequence_end: int = Field(ge=1)

    @model_validator(mode="after")
    def _ordered(self) -> "CmFrustratometerSequenceSpan":
        if self.sequence_start > self.sequence_end:
            raise ValueError("sequence span start must not exceed end")
        return self


class CmFrustratometerInspectableResidue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    entity_instance_id: str = Field(min_length=1)
    source_entity_id: str | None
    label_asym_id: str | None
    auth_asym_id: str = Field(min_length=1)
    auth_seq_id: int
    insertion_code: str = Field(pattern=r"^(?:|[A-Za-z0-9])$")
    sequence_index: int = Field(ge=1)
    wt: str = Field(pattern=r"^[ACDEFGHIKLMNPQRSTVWY]$")


class CmFrustratometerSourceInspectionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    source_models: list[int]
    selected_source_model: int = Field(ge=1)
    observed_altlocs: list[str]
    selected_altloc: str = Field(pattern=r"^(?:|[A-Za-z0-9])$")
    protein_entities: list[CmFrustratometerInspectableEntity]
    protein_sequence_spans: list[CmFrustratometerSequenceSpan]
    mapped_residues: list[CmFrustratometerInspectableResidue]


class HandoffRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_row_key: str
    substitution: str = Field(min_length=1, max_length=1)
    structure_map_key: str
    feature_policy: Annotated[dict[str, Any], WithJsonSchema(FeaturePolicy.model_json_schema())]
    resampling_settings: dict[str, Any]
    expected_source_hashes: dict[str, str]


class AnalysisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recompute: bool = False


class ResamplingLaunchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    handoff_key: str
    wt_features: dict[str, dict[str, Any]]
    mutant_features: dict[str, dict[str, Any]]
    tool_identity: dict[str, Any]


class RegisterStructureSourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_structure: dict[str, Any] | None = None
    candidate: dict[str, Any] | None = None
    job_id: str | None = Field(default=None, min_length=1, max_length=128)
    design_id: str | None = Field(default=None, min_length=1, max_length=128)
    artifact_id: str | None = Field(default=None, min_length=1, max_length=256)
    document: dict[str, Any] | str | None = None
    target_state: str | None = Field(default=None, max_length=128)
    model_number: int | None = Field(default=None, ge=1)
    label: str | None = Field(default=None, max_length=255)
    project_id: str | None = Field(default=None, max_length=128)


_SOURCE_KINDS = frozenset({
    "complex_snapshot", "structure_upload", "structure_artifact", "protein_sequence",
    "confornets_checkpoint", "confornets_config", "confornets_state",
})
from services.conformational_mapping.submission import (
    CM_VRAM_ESTIMATE_MB as _CM_VRAM_ESTIMATE_MB,
    RETRY_OPTIONAL_SIDECARS as _RETRY_OPTIONAL_SIDECARS,
    RETRY_REGISTERED_DIRECTORIES as _RETRY_REGISTERED_DIRECTORIES,
    RETRY_REQUIRED_SIDECARS as _RETRY_REQUIRED_SIDECARS,
    build_retry_authority as _build_retry_authority,
    cm_job_admission as _cm_job_admission,
    retry_authority_paths as _retry_authority_paths,
    runtime_registry as _runtime_registry,
    stable_file_identity as _stable_file_identity,
    validate_cm_submission_target_capacity as _validate_cm_submission_target_capacity,
)


def _cm_placement_projection(job: Job | None) -> dict[str, Any]:
    return {
        "execution_target_id": job.execution_target_id if job else None,
        "execution_policy": ExecutionPolicy.from_params(job.params if job else {}).model_dump(),
    }


async def _cm_target_fields(
    session: AsyncSession,
    target_id: str | None,
    *,
    parent_job: Job | None = None,
    backend: str | None = None,
    admission: Mapping[str, Any] | None = None,
    request_payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        fields = await submission_target_fields(session, target_id, parent_job=parent_job)
        if target_id and admission is not None:
            await _validate_cm_submission_target_capacity(
                session,
                target_id,
                backend=str(backend or "conformational_mapping"),
                admission=admission,
                request_payload=request_payload,
            )
        return fields
    except ExecutionTargetError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _validated_source_suffix(source_kind: str, filename: str) -> str:
    source_suffix = Path(filename).suffix.lower()
    allowed_suffixes = {
        "structure_upload": {".cif", ".mmcif"},
        "structure_artifact": {".cif", ".mmcif"},
        "complex_snapshot": {".json"},
        "protein_sequence": {".txt", ".fa", ".fasta", ""},
        "confornets_checkpoint": {".pt", ".pth", ".ckpt"},
        "confornets_config": {".json", ".yaml", ".yml"},
        "confornets_state": {".pt", ".pth", ".ckpt"},
    }.get(source_kind)
    if allowed_suffixes is None or source_suffix not in allowed_suffixes:
        detail = (
            "structure sources must be mmCIF (.cif or .mmcif); PDB is not accepted"
            if source_kind in {"structure_upload", "structure_artifact"}
            else "registered source extension is unsupported"
        )
        raise HTTPException(status_code=422, detail=detail)
    return source_suffix


def _validate_upload_source_kind(source_kind: str) -> None:
    if source_kind == "structure_artifact":
        raise HTTPException(
            status_code=422,
            detail="prior-run artifact authority must use the Your Runs registration endpoint",
        )
    if source_kind == "confornets_checkpoint":
        raise HTTPException(
            status_code=422,
            detail="ConforNets checkpoint authority is server-managed",
        )


def _registered_source_format(relative_path: str) -> str:
    suffix = Path(relative_path).suffix.lower()
    if suffix in {".cif", ".mmcif"}:
        return "mmcif"
    return suffix.removeprefix(".") or "unknown"


def _reject_reserved_source_metadata(metadata: Mapping[str, Any]) -> None:
    if any(str(key).startswith("resolved_") for key in metadata) or {
        "normalization_receipt", "provider_receipt",
    }.intersection(metadata):
        raise HTTPException(status_code=422, detail="server source receipts are server-owned")


def _publish_source_authority(
    source: ConformationalMappingSource,
    *,
    authority_kind: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    cm_submission._validate_source_authority_payload(
        source, authority_kind=authority_kind, payload=payload
    )
    unsigned = {
        "schema_name": "cm_source_authority_receipt",
        "schema_version": 1,
        "source_id": source.source_id,
        "source_kind": source.source_kind,
        "content_sha256": source.content_sha256,
        "authority_kind": authority_kind,
        "payload": dict(payload),
    }
    receipt = {**unsigned, "receipt_sha256": canonical_sha256(unsigned)}
    destination = cm_submission._source_authority_path(source.source_id)
    if destination.exists() or destination.is_symlink():
        existing = cm_submission._read_source_authority(source)
        if existing is None:
            raise RuntimeError("source authority path exists but is not a valid receipt")
        existing_unsigned = {
            key: value for key, value in existing.items() if key != "receipt_sha256"
        }
        if existing_unsigned != unsigned:
            raise RuntimeError("source authority identity conflicts with an existing receipt")
        return existing
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{source.source_id}.", suffix=".tmp", dir=destination.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary_name, 0o600)
        os.replace(temporary_name, destination)
        directory_fd = os.open(
            destination.parent,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
        )
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        Path(temporary_name).unlink(missing_ok=True)
    return receipt


def _snapshot_entity_ids(snapshots: Sequence[Mapping[str, Any]]) -> list[str]:
    values: list[str] = []
    for snapshot in snapshots:
        entities = snapshot.get("entities")
        if not isinstance(entities, list):
            continue
        for entity in entities:
            if not isinstance(entity, Mapping):
                continue
            entity_id = str(entity.get("source_entity_id") or "").strip()
            if entity_id and entity_id not in values:
                values.append(entity_id)
    return values


def _write_all(descriptor: int, payload: bytes) -> None:
    view = memoryview(payload)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise OSError("short write while publishing registered source")
        view = view[written:]


# One observation only; browsing may reuse bytes, never an ORM identity row.


async def _ensure_managed_confornets_checkpoint(
    session: AsyncSession,
) -> ConformationalMappingSource | None:
    managed = await cm_submission._read_managed_confornets_checkpoint(session, reuse_discovery_checksum=True)
    if managed is not None:
        session.add(managed)
    return managed


def _source_detail(row, managed_checkpoint_source_id):
    return {"source_id": row.source_id, "source_kind": row.source_kind,
            "format": _registered_source_format(row.relative_path),
            "sha256": row.content_sha256, "bytes": row.size_bytes,
            "metadata": row.metadata_json,
            "managed_checkpoint": row.source_id == managed_checkpoint_source_id,
            "authority_receipt": cm_submission._read_source_authority(row),
            "submission_policy": cm_submission._confornets_submission_policy() if row.source_kind == "protein_sequence" else None,
            "created_at": row.created_at.isoformat() + "Z"}


async def _picker_scope(request, session):
    principal_id = cm_submission._principal(request)
    managed_checkpoint = await _ensure_managed_confornets_checkpoint(session)
    managed_id = managed_checkpoint.source_id if managed_checkpoint is not None else None
    if managed_checkpoint is not None and managed_checkpoint in session.new:
        await session.commit()
    return (ConformationalMappingSource.immutable.is_(True), or_(
        ConformationalMappingSource.principal_id == principal_id,
        ConformationalMappingSource.source_id == managed_id,
    )), managed_id


@router.get("/sources")
async def list_sources(
    request: Request, session: AsyncSession = Depends(get_session),
    summary: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    after: Annotated[str | None, Query()] = None,
    source_kind: Annotated[str | None, Query()] = None,
    search: Annotated[str, Query(max_length=200)] = "",
):
    scope, managed_id = await _picker_scope(request, session)
    source = ConformationalMappingSource
    if not summary:
        rows = (await session.execute(select(source).where(*scope).order_by(
            source.created_at, source.source_id))).scalars().all()
        return {"sources": [_source_detail(row, managed_id) for row in rows]}
    # Project in SQL: no full metadata materialization or authority-file reads for page rows.
    columns = (source.source_id, source.source_kind, source.relative_path,
               source.content_sha256, source.size_bytes, source.created_at,
               source.metadata_json["rcsb_entry"]["accession"].as_string().is_not(None).label("rcsb_source"))
    statement = select(*columns).where(*scope)
    if source_kind:
        statement = statement.where(source.source_kind == source_kind)
    if search:
        statement = statement.where(source.source_id.contains(search, autoescape=True))
    if after:
        statement = statement.where(source.source_id > after)
    rows = (await session.execute(statement.order_by(source.source_id).limit(limit + 1))).all()
    def serialize(row):
        return {"source_id": row.source_id, "source_kind": row.source_kind,
                "format": _registered_source_format(row.relative_path),
                "sha256": row.content_sha256, "bytes": row.size_bytes,
                "metadata": {}, "summary": True, "rcsb_source": row.rcsb_source,
                "managed_checkpoint": row.source_id == managed_id,
                "created_at": row.created_at.isoformat() + "Z"}
    managed = (await session.execute(select(*columns).where(*scope, source.source_id == managed_id))).first() if managed_id else None
    return {"sources": [serialize(row) for row in rows[:limit]],
            "next_cursor": rows[limit - 1].source_id if len(rows) > limit else None,
            "managed_source": serialize(managed) if managed else None}


@router.get("/sources/{source_id}")
async def source_detail(source_id: str, request: Request, session: AsyncSession = Depends(get_session)):
    scope, managed_id = await _picker_scope(request, session)
    row = (await session.execute(select(ConformationalMappingSource).where(
        *scope, ConformationalMappingSource.source_id == source_id))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Registered source not found")
    return _source_detail(row, managed_id)


_REUSABLE_CM_ARTIFACT_ROLES = frozenset({"authoritative_cif"})
_REUSABLE_CM_MEDIA_TYPES = frozenset({"chemical/x-mmcif", "chemical/mmcif"})


def _verified_reusable_artifact(job: Job, artifact: ConformationalMappingArtifact) -> bool:
    if (
        artifact.role not in _REUSABLE_CM_ARTIFACT_ROLES
        or artifact.media_type not in _REUSABLE_CM_MEDIA_TYPES
        or not job.output_dir
    ):
        return False
    try:
        descriptor = _open_verified_artifact_descriptor(
            storage_path=artifact.storage_path,
            root_path=job.output_dir,
            size_bytes=artifact.size_bytes,
            content_sha256=artifact.content_sha256,
        )
    except (OSError, ValueError, HTTPException):
        return False
    os.close(descriptor)
    return True


@router.get("/runs")
async def list_reusable_runs(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Discover only caller-owned completed runs with reusable verified mmCIF bytes."""
    principal_id = cm_submission._principal(request)
    rows = (await session.execute(
        select(ConformationalMappingRequest, Job, ConformationalMappingArtifact)
        .join(Job, Job.id == ConformationalMappingRequest.job_id)
        .join(
            ConformationalMappingArtifact,
            ConformationalMappingArtifact.request_id == ConformationalMappingRequest.request_id,
        )
        .where(
            ConformationalMappingRequest.principal_id == principal_id,
            ConformationalMappingRequest.status == "completed",
            Job.status == "completed",
            ConformationalMappingArtifact.role.in_(_REUSABLE_CM_ARTIFACT_ROLES),
        )
        .order_by(ConformationalMappingRequest.created_at.desc(), ConformationalMappingArtifact.artifact_id)
    )).all()
    grouped: dict[str, dict[str, Any]] = {}
    for record, job, artifact in rows:
        if not _verified_reusable_artifact(job, artifact):
            continue
        run = grouped.setdefault(record.request_id, {
            "request_id": record.request_id,
            "job_id": job.id,
            "workflow": "conformational_mapping",
            "name": job.name,
            "status": "completed",
            "backend": record.backend,
            "completed_at": record.terminal_at.isoformat() + "Z" if record.terminal_at else None,
            "artifacts": [],
        })
        run["artifacts"].append({
            "artifact_id": artifact.artifact_id,
            "candidate_id": artifact.candidate_id,
            "name": artifact.candidate_id or artifact.artifact_id,
            "role": artifact.role,
            "artifact_type": artifact.role,
            "format": "mmcif",
            "media_type": artifact.media_type,
            "sha256": artifact.content_sha256,
            "bytes": artifact.size_bytes,
            "available": True,
            "backend_coordinates": (artifact.metadata_json or {}).get("backend_coordinates"),
        })
    return {"runs": list(grouped.values())}


@router.post("/runs/{request_id}/artifacts/{artifact_id}/sources", status_code=201)
async def register_reusable_run_artifact(
    request_id: str,
    artifact_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Issue a source handle bound to one explicitly selected completed-run artifact."""
    record = await _authorized_record(request_id, request, session, mutation=True)
    job = await session.get(Job, record.job_id)
    artifact = await session.get(ConformationalMappingArtifact, artifact_id)
    if (
        job is None
        or record.status != "completed"
        or job.status != "completed"
        or artifact is None
        or artifact.request_id != request_id
        or not _verified_reusable_artifact(job, artifact)
    ):
        raise HTTPException(status_code=409, detail="selected completed-run artifact is unavailable")
    principal_id = cm_submission._principal(request)
    binding = canonical_sha256({
        "principal_id": principal_id,
        "request_id": request_id,
        "artifact_id": artifact_id,
        "content_sha256": artifact.content_sha256,
    })
    source_id = f"cm_src_{binding[:48]}"
    existing = await session.get(ConformationalMappingSource, source_id)
    if existing is not None:
        authority = cm_submission._read_source_authority(existing)
        authority_payload = authority.get("payload") if isinstance(authority, Mapping) else None
        if (
            existing.principal_id != principal_id
            or existing.source_kind != "structure_artifact"
            or existing.content_sha256 != artifact.content_sha256
            or existing.size_bytes != artifact.size_bytes
            or not existing.immutable
            or not isinstance(authority, Mapping)
            or authority.get("authority_kind") != "completed_run_artifact"
            or not isinstance(authority_payload, Mapping)
            or authority_payload.get("request_id") != request_id
            or authority_payload.get("artifact_id") != artifact_id
            or authority_payload.get("content_sha256") != artifact.content_sha256
        ):
            raise HTTPException(status_code=409, detail="run artifact source authority is unavailable")
        return {"source_id": existing.source_id, "source_kind": existing.source_kind,
                "sha256": existing.content_sha256, "bytes": existing.size_bytes,
                "format": _registered_source_format(existing.relative_path),
                "metadata": existing.metadata_json, "authority_receipt": authority}
    try:
        from paths import resolve_runtime_data_path
        root = resolve_runtime_data_path(job.output_dir).resolve(strict=True)
        path = resolve_runtime_data_path(artifact.storage_path).resolve(strict=True)
        relative = path.relative_to(root).as_posix()
    except (OSError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=409, detail="selected completed-run artifact is outside its job authority") from exc
    source = ConformationalMappingSource(
        source_id=source_id,
        principal_id=principal_id,
        source_kind="structure_artifact",
        storage_root=str(root),
        relative_path=relative,
        content_sha256=artifact.content_sha256,
        size_bytes=artifact.size_bytes,
        metadata_json={
            "name": f"{job.name}: {artifact.candidate_id or artifact.artifact_id}",
            "producer_backend": record.backend,
            "candidate_id": artifact.candidate_id,
            "backend_coordinates": (artifact.metadata_json or {}).get("backend_coordinates"),
        },
        immutable=True,
        created_at=datetime.utcnow(),
    )
    authority_path = cm_submission._source_authority_path(source_id)
    try:
        session.add(source)
        await session.flush()
        authority = _publish_source_authority(
            source,
            authority_kind="completed_run_artifact",
            payload={
                "request_id": request_id,
                "job_id": job.id,
                "artifact_id": artifact.artifact_id,
                "candidate_id": artifact.candidate_id,
                "content_sha256": artifact.content_sha256,
                "backend_coordinates": (artifact.metadata_json or {}).get("backend_coordinates"),
            },
        )
        await session.commit()
    except Exception:
        await session.rollback()
        authority_path.unlink(missing_ok=True)
        raise
    return {"source_id": source_id, "source_kind": "structure_artifact",
            "sha256": artifact.content_sha256, "bytes": artifact.size_bytes,
            "format": "mmcif", "metadata": source.metadata_json,
            "authority_receipt": authority}


def _remove_source_publication(destination_dir: Path, destination: Path | None = None) -> None:
    """Remove only the publication directory created by one source attempt."""

    if destination is not None:
        destination.unlink(missing_ok=True)
    if destination_dir.is_symlink():
        destination_dir.unlink(missing_ok=True)
    elif destination_dir.exists():
        destination_dir.rmdir()


def _requested_source_authority(request: Request) -> tuple[str, dict[str, Any]] | None:
    value = getattr(request.state, "_cm_source_authority", None)
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise HTTPException(status_code=500, detail="source authority request is malformed")
    authority_kind = value.get("authority_kind")
    payload = value.get("payload")
    if not isinstance(authority_kind, str) or not isinstance(payload, Mapping):
        raise HTTPException(status_code=500, detail="source authority request is malformed")
    return authority_kind, dict(payload)


def _existing_rcsb_authority_matches(
    existing: Mapping[str, Any] | None,
    payload: Mapping[str, Any],
) -> bool:
    if not isinstance(existing, Mapping) or existing.get("authority_kind") != "rcsb_download":
        return False
    existing_payload = existing.get("payload")
    if not isinstance(existing_payload, Mapping):
        return False
    return (
        existing_payload.get("provider") == "RCSB"
        and str(existing_payload.get("accession") or "").upper()
        == str(payload.get("accession") or "").upper()
        and existing_payload.get("selection", {}) == payload.get("selection", {})
        and existing_payload.get("source_sha256") == payload.get("source_sha256")
        and existing_payload.get("download_sha256") == payload.get("download_sha256")
        and existing_payload.get("materialization") == payload.get("materialization")
    )


async def _register_source_impl(
    *,
    request: Request,
    source_kind: str,
    metadata_json: str,
    file: UploadFile,
    session: AsyncSession,
) -> dict[str, Any]:
    principal_id = cm_submission._mutation_principal(request)
    if source_kind not in _SOURCE_KINDS:
        raise HTTPException(status_code=422, detail="unsupported conformational-mapping source kind")
    _validate_upload_source_kind(source_kind)
    try:
        metadata = json.loads(metadata_json)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=422, detail="source metadata must be valid JSON") from exc
    if not isinstance(metadata, dict):
        raise HTTPException(status_code=422, detail="source metadata must be an object")
    _reject_reserved_source_metadata(metadata)
    requested_authority = _requested_source_authority(request)
    registry = get_data_root() / "conformational_mapping_sources"
    registry.mkdir(mode=0o750, parents=True, exist_ok=True)
    temporary = registry / f".upload-{uuid.uuid4()}"
    destination_dir: Path | None = None
    destination: Path | None = None
    authority_path: Path | None = None
    authority_published = False
    digest = hashlib.sha256()
    size = 0
    try:
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o440,
        )
        try:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > cm_submission._SOURCE_MAX_BYTES[source_kind]:
                    raise HTTPException(status_code=413, detail="registered source exceeds its server limit")
                digest.update(chunk)
                _write_all(descriptor, chunk)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        if size == 0:
            raise HTTPException(status_code=422, detail="registered source is empty")
        content_sha256 = digest.hexdigest()
        owner_tag = hashlib.sha256(principal_id.encode("utf-8")).hexdigest()[:8]
        source_id = f"cm_src_{owner_tag}_{source_kind[:10]}_{content_sha256[:32]}"
        existing = await session.get(ConformationalMappingSource, source_id)
        if existing is not None:
            if (
                existing.principal_id != principal_id or existing.source_kind != source_kind
                or existing.content_sha256 != content_sha256 or existing.size_bytes != size
                or not existing.immutable
            ):
                raise HTTPException(status_code=409, detail="registered source identity is not available")
            try:
                verify_registered_artifact(
                    cm_submission._registered(existing), principal_id=principal_id,
                    maximum_bytes=2 * 1024 * 1024 * 1024,
                )
            except ImportStagingError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            authority_receipt = cm_submission._read_source_authority(existing)
            if requested_authority is not None:
                authority_kind, authority_payload = requested_authority
                if authority_kind != "rcsb_download" or not _existing_rcsb_authority_matches(
                    authority_receipt, authority_payload
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="registered source bytes already have a different authority",
                    )
            elif source_kind == "complex_snapshot" and authority_receipt is None:
                existing_snapshots = cm_submission._read_registered_json(existing)
                if isinstance(existing_snapshots, Mapping):
                    existing_snapshots = [existing_snapshots]
                if not isinstance(existing_snapshots, list) or not existing_snapshots:
                    raise HTTPException(status_code=409, detail="registered complex snapshot authority is unavailable")
                for snapshot in existing_snapshots:
                    validate_schema("cm_complex_snapshot_v1", snapshot)
                authority_receipt = _publish_source_authority(
                    existing,
                    authority_kind="complex_snapshot_normalization",
                    payload={"chain_ids": cm_submission._snapshot_chain_ids(existing_snapshots)},
                )
            return {
                "source_id": source_id, "source_kind": source_kind,
                "format": _registered_source_format(existing.relative_path),
                "sha256": content_sha256, "bytes": size, "metadata": existing.metadata_json,
                "authority_receipt": authority_receipt,
            }

        destination_dir = registry / source_id
        try:
            destination_dir.mkdir(mode=0o750)
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail="registered source publication raced or is ambiguous") from exc
        source_suffix = _validated_source_suffix(source_kind, file.filename or "")
        destination = destination_dir / f"content{source_suffix}"
        os.link(temporary, destination, follow_symlinks=False)
        temporary.unlink()
        directory_fd = os.open(destination_dir, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

        snapshots: list[Mapping[str, Any]] = []
        if source_kind == "complex_snapshot":
            try:
                payload = json.loads(destination.read_text(encoding="utf-8"))
                snapshots = payload if isinstance(payload, list) else [payload]
                for snapshot in snapshots:
                    validate_schema("cm_complex_snapshot_v1", snapshot)
                metadata = {
                    **metadata,
                    "target_ids": [value["target_id"] for value in snapshots],
                }
            except Exception as exc:
                raise HTTPException(status_code=422, detail=f"invalid complex snapshot: {exc}") from exc
        elif source_kind == "protein_sequence":
            sequence = "".join(destination.read_text(encoding="utf-8").split()).upper()
            if not sequence or any(value not in "ACDEFGHIKLMNPQRSTVWY" for value in sequence):
                raise HTTPException(status_code=422, detail="protein sequence source is invalid")
            metadata = {**metadata, "sequence": sequence, "target_id": str(metadata.get("target_id") or source_id)}

        source_record = ConformationalMappingSource(
            source_id=source_id, principal_id=principal_id, source_kind=source_kind,
            storage_root=str(registry), relative_path=f"{source_id}/{destination.name}",
            content_sha256=content_sha256, size_bytes=size, metadata_json=metadata,
            immutable=True, created_at=datetime.utcnow(),
        )
        authority_spec = requested_authority
        if authority_spec is None and source_kind == "complex_snapshot":
            authority_spec = (
                "complex_snapshot_normalization",
                {"chain_ids": cm_submission._snapshot_chain_ids(snapshots)},
            )
        session.add(source_record)
        if authority_spec is not None:
            authority_path = cm_submission._source_authority_path(source_id)
            authority_receipt = _publish_source_authority(
                source_record,
                authority_kind=authority_spec[0],
                payload=authority_spec[1],
            )
            authority_published = True
        else:
            authority_receipt = None
        destination_dir.chmod(0o550)
        await session.commit()
        return {
            "source_id": source_id, "source_kind": source_kind,
            "format": _registered_source_format(destination.name),
            "sha256": content_sha256, "bytes": size, "metadata": metadata,
            "authority_receipt": authority_receipt,
        }
    except Exception:
        try:
            await session.rollback()
        finally:
            if authority_path is not None and (authority_published or authority_path.exists()):
                authority_path.unlink(missing_ok=True)
            if destination_dir is not None and destination_dir.exists():
                _remove_source_publication(destination_dir, destination)
        raise
    finally:
        temporary.unlink(missing_ok=True)


def _pdb_bytes_to_canonical_mmcif_bytes(pdb_bytes: bytes, *, entry_id: str = "BMS_SOURCE") -> bytes:
    """Convert a single-model PDB structure to canonical mmCIF preserving exact atom order and coordinates."""
    import io
    from Bio.PDB.PDBParser import PDBParser
    from services.conformational_mapping.structure_normalizer import THREE_TO_ONE

    text = pdb_bytes.decode("utf-8", errors="strict")
    structure = PDBParser(QUIET=True).get_structure(entry_id, io.StringIO(text))
    models = list(structure)
    if len(models) != 1:
        raise HTTPException(
            status_code=422,
            detail="PDB source must resolve to a single explicit model; pass model_number to select one model",
        )
    model = models[0]
    safe_entry = re.sub(r"[^A-Za-z0-9_]+", "_", entry_id).strip("_") or "BMS_SOURCE"

    entity_rows: list[tuple[str, str]] = []
    asym_rows: list[tuple[str, str]] = []
    poly_rows: list[tuple[str, str, str]] = []
    poly_seq_rows: list[tuple[str, int, str]] = []
    atom_rows: list[str] = []
    atom_serial = 0
    entity_counter = 0

    for chain in model:
        chain_id = str(chain.id or "A").strip() or "A"
        protein_residues = []
        het_residues = []
        for residue in chain:
            hetflag = residue.id[0]
            resname = str(residue.get_resname() or "").strip().upper()
            if hetflag == " " and resname in THREE_TO_ONE:
                protein_residues.append(residue)
            else:
                het_residues.append(residue)
        if protein_residues:
            entity_counter += 1
            entity_id = str(entity_counter)
            entity_rows.append((entity_id, "polymer"))
            asym_rows.append((chain_id, entity_id))
            seq_letters: list[str] = []
            for seq_num, residue in enumerate(protein_residues, start=1):
                resname = str(residue.get_resname()).strip().upper()
                seq_letters.append(THREE_TO_ONE[resname])
                poly_seq_rows.append((entity_id, seq_num, resname))
                auth_seq_id = int(residue.id[1])
                ins_code = str(residue.id[2] or "").strip() or "?"
                for atom in residue.get_unpacked_list():
                    atom_serial += 1
                    atom_name = str(atom.get_name() or "").strip().upper()
                    altloc = str(atom.get_altloc() or "").strip() or "."
                    element = str(getattr(atom, "element", "") or "").strip().upper()
                    if not element:
                        element = next((c for c in atom_name if c.isalpha()), "C")
                    coord = atom.get_coord()
                    occ = float(atom.get_occupancy() if atom.get_occupancy() is not None else 1.0)
                    bfac = float(atom.get_bfactor() if atom.get_bfactor() is not None else 0.0)
                    atom_rows.append(
                        f"ATOM {atom_serial} {element} {atom_name} {altloc} {resname} {chain_id} {entity_id} {seq_num} {ins_code} "
                        f"{float(coord[0]):.3f} {float(coord[1]):.3f} {float(coord[2]):.3f} {occ:.2f} {bfac:.2f} "
                        f"{auth_seq_id} {resname} {chain_id} {atom_name} 1"
                    )
            poly_rows.append((entity_id, "polypeptide(L)", "".join(seq_letters)))
        if het_residues:
            entity_counter += 1
            entity_id = str(entity_counter)
            het_asym = f"{chain_id}_HET" if protein_residues else chain_id
            entity_rows.append((entity_id, "non-polymer"))
            asym_rows.append((het_asym, entity_id))
            for residue in het_residues:
                resname = str(residue.get_resname() or "UNK").strip().upper()
                auth_seq_id = int(residue.id[1])
                ins_code = str(residue.id[2] or "").strip() or "?"
                for atom in residue.get_unpacked_list():
                    atom_serial += 1
                    atom_name = str(atom.get_name() or "").strip().upper()
                    altloc = str(atom.get_altloc() or "").strip() or "."
                    element = str(getattr(atom, "element", "") or "").strip().upper()
                    if not element:
                        element = next((c for c in atom_name if c.isalpha()), "C")
                    coord = atom.get_coord()
                    occ = float(atom.get_occupancy() if atom.get_occupancy() is not None else 1.0)
                    bfac = float(atom.get_bfactor() if atom.get_bfactor() is not None else 0.0)
                    atom_rows.append(
                        f"HETATM {atom_serial} {element} {atom_name} {altloc} {resname} {het_asym} {entity_id} . {ins_code} "
                        f"{float(coord[0]):.3f} {float(coord[1]):.3f} {float(coord[2]):.3f} {occ:.2f} {bfac:.2f} "
                        f"{auth_seq_id} {resname} {chain_id} {atom_name} 1"
                    )
    if not atom_rows:
        raise HTTPException(status_code=422, detail="PDB source contains no coordinate records")

    out: list[str] = [
        f"data_{safe_entry}",
        "#",
        f"_entry.id {safe_entry}",
        "#",
        "loop_",
        "_entity.id",
        "_entity.type",
        *[f"{eid} {etype}" for eid, etype in entity_rows],
        "#",
        "loop_",
        "_struct_asym.id",
        "_struct_asym.entity_id",
        *[f"{aid} {eid}" for aid, eid in asym_rows],
        "#",
    ]
    if poly_rows:
        out.extend([
            "loop_",
            "_entity_poly.entity_id",
            "_entity_poly.type",
            "_entity_poly.pdbx_seq_one_letter_code_can",
            *[f"{eid} '{ptype}' {seq}" for eid, ptype, seq in poly_rows],
            "#",
            "loop_",
            "_entity_poly_seq.entity_id",
            "_entity_poly_seq.num",
            "_entity_poly_seq.mon_id",
            *[f"{eid} {num} {mon}" for eid, num, mon in poly_seq_rows],
            "#",
        ])
    out.extend([
        "loop_",
        "_atom_site.group_PDB",
        "_atom_site.id",
        "_atom_site.type_symbol",
        "_atom_site.label_atom_id",
        "_atom_site.label_alt_id",
        "_atom_site.label_comp_id",
        "_atom_site.label_asym_id",
        "_atom_site.label_entity_id",
        "_atom_site.label_seq_id",
        "_atom_site.pdbx_PDB_ins_code",
        "_atom_site.Cartn_x",
        "_atom_site.Cartn_y",
        "_atom_site.Cartn_z",
        "_atom_site.occupancy",
        "_atom_site.B_iso_or_equiv",
        "_atom_site.auth_seq_id",
        "_atom_site.auth_comp_id",
        "_atom_site.auth_asym_id",
        "_atom_site.auth_atom_id",
        "_atom_site.pdbx_PDB_model_num",
        *atom_rows,
        "#",
    ])
    return (chr(10).join(out) + chr(10)).encode("utf-8")


def _read_bounded_regular_bytes(path: Path, *, max_bytes: int = MAX_IMPORT_MMCIF_BYTES) -> bytes:
    if path.is_symlink():
        raise HTTPException(status_code=409, detail="selected BMS structure path is symlinked")
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        raise HTTPException(status_code=404, detail="selected BMS structure bytes are unavailable") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise HTTPException(status_code=409, detail="selected BMS structure is not a regular file")
        if info.st_size == 0:
            raise HTTPException(status_code=422, detail="selected BMS structure file is empty")
        if info.st_size > max_bytes:
            raise HTTPException(status_code=413, detail="selected BMS structure exceeds the CM size limit")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw = handle.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise HTTPException(status_code=413, detail="selected BMS structure exceeds the CM size limit")
        if not raw:
            raise HTTPException(status_code=422, detail="selected BMS structure file is empty")
        return raw
    finally:
        if fd >= 0:
            os.close(fd)


def _bms_structure_source_response(
    source: ConformationalMappingSource,
    authority_receipt: dict[str, Any] | None,
) -> dict[str, Any]:
    metadata = source.metadata_json if isinstance(source.metadata_json, Mapping) else {}
    payload = authority_receipt.get("payload") if isinstance(authority_receipt, Mapping) else None
    payload_map = payload if isinstance(payload, Mapping) else {}
    return {
        "source_id": source.source_id,
        "source_kind": source.source_kind,
        "format": _registered_source_format(source.relative_path),
        "sha256": source.content_sha256,
        "bytes": source.size_bytes,
        "metadata": source.metadata_json,
        "authority_receipt": authority_receipt,
        "created_at": source.created_at.isoformat() + "Z",
        "source_job_id": payload_map.get("source_job_id") or metadata.get("source_job_id"),
        "lineage_root_job_id": payload_map.get("lineage_root_job_id") or metadata.get("lineage_root_job_id"),
        "source_artifact_id": payload_map.get("source_artifact_id") or metadata.get("source_artifact_id"),
        "model_number": payload_map.get("model_number") if "model_number" in payload_map else metadata.get("model_number"),
        "selection_source_type": "structure",
    }


@router.post("/sources/from-structure", status_code=201)
async def register_source_from_structure(
    body: RegisterStructureSourceRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Register a verified BMS structure artifact or candidate without browser re-upload."""
    from database import Design
    from paths import resolve_allowed_path
    from schemas import CandidateRef
    from services.binder_diagnostic_selection import CandidateDocument
    from services.binder_source_materialization import (
        StructureSourceRequest,
        materialize_source_bytes,
        resolve_structure_source,
        structure_suffix,
    )
    from services.md.starting_structures import StartingStructureError, select_structure_model

    principal_id = cm_submission._mutation_principal(request)
    src = dict(body.source_structure) if isinstance(body.source_structure, Mapping) else {}
    raw_src_kind = src.get("kind")
    if isinstance(raw_src_kind, str) and raw_src_kind.strip().lower() in {"sequence", "observation"}:
        raise HTTPException(
            status_code=422,
            detail="Conformational Mapping structure registration requires a coordinate-bearing structure (design or native_document), not a sequence or observation.",
        )

    def _pick_consistent(field: str, top_val: Any, nested_val: Any) -> Any:
        if top_val is not None and nested_val is not None and top_val != nested_val:
            raise HTTPException(status_code=422, detail=f"conflicting {field} values in structure registration request")
        return top_val if top_val is not None else nested_val

    raw_candidate = body.candidate if body.candidate is not None else src.get("candidate")
    candidate_ref: CandidateRef | None = None
    if raw_candidate is not None:
        try:
            candidate_ref = CandidateRef.model_validate(raw_candidate)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"invalid candidate reference: {exc}") from exc
        if candidate_ref.kind not in {"design", "native_document"}:
            raise HTTPException(
                status_code=422,
                detail="Conformational Mapping structure registration requires a coordinate-bearing structure (design or native_document), not a sequence or observation.",
            )

    raw_doc = body.document if body.document is not None else src.get("document")
    doc_artifact_id: str | None = None
    doc_target_state: str | None = None
    doc_model: int | None = None
    if isinstance(raw_doc, Mapping):
        raw_doc_aid = raw_doc.get("artifact_id")
        if isinstance(raw_doc_aid, str) and raw_doc_aid.strip():
            doc_artifact_id = raw_doc_aid.strip()
        raw_doc_state = raw_doc.get("target_state")
        if isinstance(raw_doc_state, str) and raw_doc_state.strip():
            doc_target_state = raw_doc_state.strip()
        raw_doc_model = raw_doc.get("model")
        if raw_doc_model is not None:
            if isinstance(raw_doc_model, bool) or not isinstance(raw_doc_model, int) or raw_doc_model < 1:
                raise HTTPException(status_code=422, detail="document.model must be a positive integer")
            doc_model = raw_doc_model
    elif isinstance(raw_doc, str) and raw_doc.strip():
        doc_artifact_id = raw_doc.strip()

    cand_job_id = candidate_ref.job_id if candidate_ref is not None else None
    cand_design_id = candidate_ref.design_id if candidate_ref is not None else None
    cand_artifact_id = (
        candidate_ref.document.artifact_id
        if candidate_ref is not None and candidate_ref.document is not None
        else (candidate_ref.artifact_id if candidate_ref is not None else None)
    )
    cand_target_state = (
        candidate_ref.document.target_state
        if candidate_ref is not None and candidate_ref.document is not None
        else (candidate_ref.target_state if candidate_ref is not None else None)
    )
    cand_model = (
        candidate_ref.document.model
        if candidate_ref is not None and candidate_ref.document is not None
        else (candidate_ref.model if candidate_ref is not None else None)
    )

    job_id = _pick_consistent("job_id", body.job_id, src.get("job_id"))
    job_id = _pick_consistent("job_id", job_id, cand_job_id)
    design_id = _pick_consistent("design_id", body.design_id, src.get("design_id"))
    design_id = _pick_consistent("design_id", design_id, cand_design_id)
    artifact_id = _pick_consistent("artifact_id", body.artifact_id, src.get("artifact_id"))
    artifact_id = _pick_consistent("artifact_id", artifact_id, cand_artifact_id)
    if artifact_id is None and doc_artifact_id is not None:
        artifact_id = doc_artifact_id
    elif artifact_id is not None and doc_artifact_id is not None and artifact_id != doc_artifact_id and isinstance(raw_doc, Mapping):
        raise HTTPException(status_code=422, detail="conflicting artifact_id values in structure registration request")

    target_state = _pick_consistent("target_state", body.target_state, src.get("target_state"))
    target_state = _pick_consistent("target_state", target_state, doc_target_state)
    target_state = _pick_consistent("target_state", target_state, cand_target_state)

    src_model = src.get("model_number")
    if src_model is not None and (isinstance(src_model, bool) or not isinstance(src_model, int) or src_model < 1):
        raise HTTPException(status_code=422, detail="source_structure.model_number must be a positive integer")
    model_number = _pick_consistent("model_number", body.model_number, src_model)
    model_number = _pick_consistent("model_number", model_number, doc_model)
    model_number = _pick_consistent("model_number", model_number, cand_model)

    expected_sha256 = src.get("expected_sha256")
    if expected_sha256 is not None and (not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)):
        raise HTTPException(status_code=422, detail="expected_sha256 must be a 64-character lowercase hex digest")
    retained_path = src.get("path") if isinstance(src.get("path"), str) and src.get("path").strip() else None

    if candidate_ref is None and not job_id and not design_id:
        raise HTTPException(
            status_code=422,
            detail="provide source_structure, candidate, job_id+artifact_id, or design_id",
        )

    selected_doc = (
        CandidateDocument(artifact_id=artifact_id, target_state=target_state)
        if artifact_id or target_state is not None
        else None
    )
    try:
        if candidate_ref is not None:
            materialization_req = StructureSourceRequest(
                path=retained_path,
                candidate=candidate_ref,
                model_number=model_number,
                expected_sha256=expected_sha256,
            )
        else:
            materialization_req = StructureSourceRequest(
                path=retained_path,
                job_id=job_id,
                design_id=design_id,
                document=selected_doc,
                model_number=model_number,
                expected_sha256=expected_sha256,
            )
        resolved_path, identity = await resolve_structure_source(materialization_req, session)
    except HTTPException:
        raise
    except ValueError as exc:
        msg = str(exc)
        status_code = 404 if "not found" in msg.lower() else 422
        raise HTTPException(status_code=status_code, detail=msg) from exc

    original_bytes = await asyncio.to_thread(_read_bounded_regular_bytes, resolved_path)
    original_sha256 = hashlib.sha256(original_bytes).hexdigest()
    if expected_sha256 is not None and original_sha256 != expected_sha256:
        raise HTTPException(status_code=409, detail="selected BMS structure bytes changed (expected_sha256 mismatch)")

    suffix = structure_suffix(resolved_path)
    if suffix not in {".cif", ".mmcif", ".pdb", ".bcif", ".cif.gz", ".mmcif.gz", ".cif.zst", ".mmcif.zst", ".bcif.gz", ".bcif.zst"}:
        raise HTTPException(status_code=422, detail=f"unsupported BMS structure format: {suffix or resolved_path.suffix}")

    def _prepare_mmcif() -> tuple[bytes, str]:
        if suffix.endswith((".gz", ".zst", ".bcif")):
            staging_root = get_data_root() / "conformational_mapping_sources"
            staging_root.mkdir(mode=0o750, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".decode-", dir=staging_root) as tmpdir:
                decoded = materialize_source_bytes(original_bytes, suffix, Path(tmpdir), output_format="native")
                decoded_bytes = Path(resolve_allowed_path(decoded["decoded_path"])).read_bytes()
            native_fmt = "pdb" if decoded["native_format"] == "pdb" else "cif"
        else:
            decoded_bytes = original_bytes
            native_fmt = "pdb" if suffix == ".pdb" else "cif"
        selected_bytes = (
            select_structure_model(decoded_bytes, native_fmt, model_number)
            if model_number is not None
            else decoded_bytes
        )
        if native_fmt == "pdb":
            return _pdb_bytes_to_canonical_mmcif_bytes(selected_bytes, entry_id=resolved_path.stem or "BMS_SOURCE"), "pdb"
        return selected_bytes, "cif"

    try:
        mmcif_bytes, source_native_format = await asyncio.to_thread(_prepare_mmcif)
    except HTTPException:
        raise
    except StartingStructureError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if len(mmcif_bytes) > MAX_IMPORT_MMCIF_BYTES:
        raise HTTPException(status_code=413, detail="materialized mmCIF exceeds the CM size limit")
    content_sha256 = hashlib.sha256(mmcif_bytes).hexdigest()
    size_bytes = len(mmcif_bytes)

    source_job_id = str(identity.get("owner_job_id") or job_id or "").strip()
    producer_job = await session.get(Job, source_job_id) if source_job_id else None
    design_row = await session.get(Design, design_id) if design_id else None
    if not source_job_id and design_row is not None:
        source_job_id = str(design_row.job_id)
        producer_job = await session.get(Job, source_job_id)
    if not source_job_id:
        raise HTTPException(status_code=422, detail="unable to determine owning BMS Job for structure source")

    lineage_root_job_id = str(
        identity.get("lineage_root_job_id")
        or getattr(design_row, "lineage_root_job_id", None)
        or getattr(producer_job, "lineage_root_job_id", None)
        or (str(producer_job.id) if producer_job is not None else None)
        or source_job_id
    )
    source_artifact_id = identity.get("artifact_id") or artifact_id
    source_design_id = identity.get("design_id") or design_id
    source_stage_family = (
        identity.get("source_stage_family")
        or getattr(design_row, "stage_family", None)
        or getattr(producer_job, "stage_family", None)
    )
    source_stage_mode = (
        identity.get("source_stage_mode")
        or getattr(design_row, "stage_mode", None)
        or getattr(producer_job, "stage_mode", None)
        or getattr(producer_job, "mode", None)
    )
    label = (
        (body.label.strip() if isinstance(body.label, str) and body.label.strip() else None)
        or (str(src.get("label")).strip() if isinstance(src.get("label"), str) and str(src.get("label")).strip() else None)
        or (str(design_row.name).strip() if design_row is not None and getattr(design_row, "name", None) else None)
        or (f"{producer_job.name}: {resolved_path.name}" if producer_job is not None and getattr(producer_job, "name", None) else resolved_path.name)
    )[:255]
    project_id = body.project_id or (str(src.get("project_id")).strip() if isinstance(src.get("project_id"), str) and str(src.get("project_id")).strip() else None)

    binding = canonical_sha256({
        "principal_id": principal_id,
        "authority_kind": "bms_structure_source",
        "source_job_id": source_job_id,
        "source_artifact_id": source_artifact_id,
        "source_design_id": source_design_id,
        "model_number": model_number,
        "content_sha256": content_sha256,
    })
    source_id = f"cm_src_{binding[:48]}"

    authority_payload: dict[str, Any] = {
        "source_job_id": source_job_id,
        "lineage_root_job_id": lineage_root_job_id,
        "source_artifact_id": source_artifact_id,
        "source_design_id": source_design_id,
        "model_number": model_number,
        "target_state": target_state if target_state is not None else identity.get("target_state"),
        "original_sha256": original_sha256,
        "content_sha256": content_sha256,
        "selection_source_type": "structure",
        "source_native_format": source_native_format,
        "source_stage_family": source_stage_family,
        "source_stage_mode": source_stage_mode,
        "project_id": project_id,
    }

    existing = await session.get(ConformationalMappingSource, source_id)
    if existing is not None:
        existing_authority = cm_submission._read_source_authority(existing)
        existing_payload = existing_authority.get("payload") if isinstance(existing_authority, Mapping) else None
        if (
            existing.principal_id != principal_id
            or existing.source_kind != "structure_artifact"
            or existing.content_sha256 != content_sha256
            or existing.size_bytes != size_bytes
            or not existing.immutable
            or not isinstance(existing_authority, Mapping)
            or existing_authority.get("authority_kind") != "bms_structure_source"
            or not isinstance(existing_payload, Mapping)
            or existing_payload.get("source_job_id") != source_job_id
            or existing_payload.get("content_sha256") != content_sha256
        ):
            raise HTTPException(status_code=409, detail="BMS structure source authority is unavailable")
        try:
            verify_registered_artifact(
                cm_submission._registered(existing),
                principal_id=principal_id,
                maximum_bytes=MAX_IMPORT_MMCIF_BYTES,
            )
        except ImportStagingError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _bms_structure_source_response(existing, existing_authority)

    registry = get_data_root() / "conformational_mapping_sources"
    registry.mkdir(mode=0o750, parents=True, exist_ok=True)
    temporary = registry / f".bms-struct-{uuid.uuid4()}"
    destination_dir: Path | None = None
    destination: Path | None = None
    authority_path: Path | None = None
    authority_published = False
    try:
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o440,
        )
        try:
            _write_all(descriptor, mmcif_bytes)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        destination_dir = registry / source_id
        try:
            destination_dir.mkdir(mode=0o750)
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail="registered BMS structure source publication raced") from exc
        destination = destination_dir / "content.cif"
        os.link(temporary, destination, follow_symlinks=False)
        temporary.unlink()
        directory_fd = os.open(destination_dir, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

        metadata: dict[str, Any] = {
            "name": label,
            "label": label,
            "source_job_id": source_job_id,
            "lineage_root_job_id": lineage_root_job_id,
            "source_artifact_id": source_artifact_id,
            "source_design_id": source_design_id,
            "model_number": model_number,
            "target_state": target_state if target_state is not None else identity.get("target_state"),
            "original_sha256": original_sha256,
            "selection_source_type": "structure",
            "source_stage_family": source_stage_family,
            "source_stage_mode": source_stage_mode,
            "producer_model_id": identity.get("producer_model_id") or getattr(producer_job, "model_id", None),
            "source_filename": resolved_path.name,
            **({"project_id": project_id} if project_id else {}),
            **({"candidate_ref": candidate_ref.model_dump(mode="json", exclude_none=True)} if candidate_ref is not None else {}),
        }
        source_record = ConformationalMappingSource(
            source_id=source_id,
            principal_id=principal_id,
            source_kind="structure_artifact",
            storage_root=str(registry),
            relative_path=f"{source_id}/{destination.name}",
            content_sha256=content_sha256,
            size_bytes=size_bytes,
            metadata_json=metadata,
            immutable=True,
            created_at=datetime.utcnow(),
        )
        session.add(source_record)
        await session.flush()
        authority_path = cm_submission._source_authority_path(source_id)
        authority_receipt = _publish_source_authority(
            source_record,
            authority_kind="bms_structure_source",
            payload=authority_payload,
        )
        authority_published = True
        destination_dir.chmod(0o550)
        await session.commit()
        return _bms_structure_source_response(source_record, authority_receipt)
    except Exception:
        try:
            await session.rollback()
        finally:
            if authority_path is not None and (authority_published or authority_path.exists()):
                authority_path.unlink(missing_ok=True)
            if destination_dir is not None and destination_dir.exists():
                _remove_source_publication(destination_dir, destination)
        raise
    finally:
        temporary.unlink(missing_ok=True)


@router.post("/sources")
async def register_source(
    request: Request, source_kind: str = Form(...), metadata_json: str = Form("{}"),
    file: UploadFile = File(...), session: AsyncSession = Depends(get_session),
):
    return await _register_source_impl(
        request=request,
        source_kind=source_kind,
        metadata_json=metadata_json,
        file=file,
        session=session,
    )


def _rcsb_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(30.0), follow_redirects=False)


async def _download_rcsb_mmcif(accession: str) -> bytes:
    """Download one deposited asymmetric-unit mmCIF under the CM source limit."""

    maximum_bytes = cm_submission._SOURCE_MAX_BYTES["structure_upload"]
    spool = tempfile.SpooledTemporaryFile(
        max_size=min(maximum_bytes, 8 * 1024 * 1024), mode="w+b"
    )
    prefix = bytearray()
    size = 0
    try:
        try:
            async with _rcsb_http_client() as client:
                async with client.stream(
                    "GET", f"https://files.rcsb.org/download/{accession}.cif"
                ) as response:
                    if response.status_code == 404:
                        raise HTTPException(status_code=404, detail="RCSB accession was not found")
                    if response.status_code != 200:
                        raise HTTPException(
                            status_code=502,
                            detail="RCSB mmCIF download returned an unexpected status",
                        )
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > maximum_bytes:
                            raise HTTPException(
                                status_code=413,
                                detail="RCSB mmCIF exceeds the registered-source limit",
                            )
                        if len(prefix) < 4096:
                            prefix.extend(chunk[: 4096 - len(prefix)])
                        spool.write(chunk)
        except HTTPException:
            raise
        except httpx.TimeoutException as exc:
            raise HTTPException(status_code=504, detail="RCSB mmCIF download timed out") from exc
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail="RCSB mmCIF download failed") from exc
        if not bytes(prefix).lstrip().startswith(b"data_"):
            raise HTTPException(status_code=502, detail="RCSB response is not raw mmCIF")
        spool.seek(0)
        return spool.read(maximum_bytes + 1)
    finally:
        spool.close()


@router.post("/sources/rcsb/{pdb_id}")
async def register_rcsb_mmcif_source(
    pdb_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    selection: cm_submission.RcsbSelection | None = None,
):
    """Register exact server-resolved RCSB model/chain/entity mmCIF bytes."""

    accession = pdb_id.strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{4}", accession):
        raise HTTPException(status_code=422, detail="RCSB accession must be exactly four letters or digits")
    if selection is None:
        selection = cm_submission.RcsbSelection(accession=accession)
    elif selection.accession and selection.accession != accession:
        raise HTTPException(status_code=422, detail="RCSB selection accession does not match the URL accession")
    else:
        selection = selection.model_copy(update={"accession": accession})

    downloaded = await _download_rcsb_mmcif(accession)
    try:
        discovery, resolved_selection, materialized = resolve_and_materialize_rcsb_selection(
            accession,
            downloaded,
            selection.model_dump(mode="json", exclude_none=True),
        )
    except RcsbSourceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    source_sha256 = hashlib.sha256(materialized).hexdigest()
    authority_payload = {
        "provider": "RCSB",
        "accession": accession,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "selection": resolved_selection,
        "source_sha256": source_sha256,
        "download_sha256": hashlib.sha256(downloaded).hexdigest(),
        "materialization": "selected_asymmetric_unit_context_v1",
    }
    metadata = {
        "name": f"RCSB {accession}",
        "rcsb_entry": {
            "accession": accession,
            "title": f"RCSB entry {accession}",
            **discovery,
        },
        **resolved_selection,
    }
    spool = tempfile.SpooledTemporaryFile(
        max_size=min(len(materialized), 8 * 1024 * 1024), mode="w+b"
    )
    try:
        spool.write(materialized)
        spool.seek(0)
        upload = UploadFile(filename=f"{accession}.cif", file=cast(BinaryIO, spool))
        request.state._cm_source_authority = {
            "authority_kind": "rcsb_download",
            "payload": authority_payload,
        }
        try:
            registration = await register_source(
                request=request,
                source_kind="structure_upload",
                metadata_json=json.dumps(metadata),
                file=upload,
                session=session,
            )
        finally:
            try:
                del request.state._cm_source_authority
            except AttributeError:
                pass
        source = await session.get(ConformationalMappingSource, registration["source_id"])
        if source is None:
            raise HTTPException(status_code=500, detail="registered RCSB source authority is unavailable")
        authority_receipt = registration.get("authority_receipt") or cm_submission._read_source_authority(source)
        # Compatibility wrappers may bypass the normal transactional publisher.
        if authority_receipt is None:
            authority_receipt = _publish_source_authority(
                source, authority_kind="rcsb_download", payload=authority_payload
            )
        return {**registration, "authority_receipt": authority_receipt}
    finally:
        spool.close()


def _rcsb_human_metadata(accession: str, payload: Mapping[str, Any] | None) -> dict[str, Any]:
    value = payload if isinstance(payload, Mapping) else {}
    struct_value = value.get("struct")
    struct: Mapping[str, Any] = struct_value if isinstance(struct_value, Mapping) else {}
    entry_info_value = value.get("rcsb_entry_info")
    entry_info: Mapping[str, Any] = (
        entry_info_value if isinstance(entry_info_value, Mapping) else {}
    )
    accession_info_value = value.get("rcsb_accession_info")
    accession_info: Mapping[str, Any] = (
        accession_info_value if isinstance(accession_info_value, Mapping) else {}
    )
    experimental = value.get("exptl")
    methods = [
        str(item.get("method"))
        for item in experimental
        if isinstance(item, Mapping) and item.get("method")
    ] if isinstance(experimental, list) else []
    resolution_values = entry_info.get("resolution_combined")
    resolution = (
        resolution_values[0]
        if isinstance(resolution_values, list) and resolution_values
        else resolution_values
    )
    return {
        "accession": accession,
        "title": str(struct.get("title") or value.get("name") or f"RCSB entry {accession}"),
        "experimental_methods": methods,
        "resolution": resolution,
        "deposition_date": accession_info.get("deposit_date"),
        "entity_count": entry_info.get("polymer_entity_count"),
        "assembly_count": entry_info.get("assembly_count"),
    }


async def _rcsb_entry_metadata(
    accession: str,
    *,
    require_materializable: bool = True,
) -> dict[str, Any]:
    try:
        async with _rcsb_http_client() as client:
            response = await client.get(f"https://data.rcsb.org/rest/v1/core/entry/{accession}")
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=504, detail="RCSB metadata request timed out") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="RCSB metadata request failed") from exc
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="RCSB accession was not found")
    if response.status_code != 200:
        raise HTTPException(status_code=502, detail="RCSB metadata returned an unexpected status")
    try:
        payload = response.json()
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="RCSB metadata was not valid JSON") from exc
    if not isinstance(payload, Mapping):
        raise HTTPException(status_code=502, detail="RCSB metadata was not an object")
    downloaded = await _download_rcsb_mmcif(accession)
    try:
        discovery = discover_rcsb_contexts(
            accession,
            downloaded,
            require_materializable=require_materializable,
        )
    except RcsbSourceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {**_rcsb_human_metadata(accession, payload), **discovery}


async def _cached_rcsb_entries(
    principal_id: str,
    session: AsyncSession,
) -> list[dict[str, Any]]:
    rows = (await session.execute(
        select(ConformationalMappingSource).where(
            ConformationalMappingSource.principal_id == principal_id,
            ConformationalMappingSource.source_kind == "structure_upload",
            ConformationalMappingSource.immutable.is_(True),
        ).order_by(ConformationalMappingSource.created_at.desc())
    )).scalars().all()
    entries: list[dict[str, Any]] = []
    for source in rows:
        receipt = cm_submission._read_source_authority(source)
        if not isinstance(receipt, Mapping) or receipt.get("authority_kind") != "rcsb_download":
            continue
        payload = receipt.get("payload")
        if not isinstance(payload, Mapping):
            continue
        accession = str(payload.get("accession") or "").upper()
        if not re.fullmatch(r"[A-Z0-9]{4}", accession):
            continue
        stored_entry = source.metadata_json.get("rcsb_entry")
        entry = _rcsb_human_metadata(accession, source.metadata_json)
        if isinstance(stored_entry, Mapping):
            entry.update(stored_entry)
        entry.update({
            "source_id": source.source_id,
            "source_kind": source.source_kind,
            "sha256": source.content_sha256,
            "bytes": source.size_bytes,
            "cached": True,
            "selection": payload.get("selection", {}),
        })
        entries.append(entry)
    return entries


@router.get("/sources/rcsb/cached")
async def list_cached_rcsb_sources(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return {"entries": await _cached_rcsb_entries(cm_submission._principal(request), session)}


@router.get("/sources/rcsb/search")
async def search_rcsb_sources(
    request: Request,
    keyword: str | None = Query(default=None, min_length=2, max_length=200),
    accession: str | None = Query(default=None, min_length=4, max_length=4),
    purpose: Literal["cm_import", "full_structure_context"] = "cm_import",
    limit: Annotated[int, Query(ge=1, le=20)] = 10,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    principal_id = cm_submission._principal(request)
    normalized_accession = accession.strip().upper() if accession else None
    if normalized_accession and not re.fullmatch(r"[A-Z0-9]{4}", normalized_accession):
        raise HTTPException(status_code=422, detail="RCSB accession must be exactly four letters or digits")
    normalized_keyword = keyword.strip() if keyword else None
    if not normalized_accession and not normalized_keyword:
        raise HTTPException(status_code=422, detail="RCSB accession or keyword is required")
    require_materializable = purpose == "cm_import"
    cached = await _cached_rcsb_entries(principal_id, session) if require_materializable else []
    if normalized_accession:
        cached_match = [entry for entry in cached if entry["accession"] == normalized_accession]
        if cached_match:
            return {"query": normalized_accession, "entries": cached_match, "cached": True}
        entry = await _rcsb_entry_metadata(
            normalized_accession,
            require_materializable=require_materializable,
        )
        return {"query": normalized_accession, "entries": [entry], "cached": False}
    lowered = normalized_keyword.casefold()
    cached_matches = [
        entry for entry in cached
        if lowered in str(entry.get("title") or "").casefold()
        or lowered in str(entry.get("accession") or "").casefold()
    ]
    if cached_matches:
        return {"query": normalized_keyword, "entries": cached_matches[:limit], "cached": True}
    search_payload = {
        "query": {
            "type": "terminal",
            "service": "full_text",
            "parameters": {"value": normalized_keyword},
        },
        "return_type": "entry",
        "request_options": {"paginate": {"start": 0, "rows": limit}},
    }
    try:
        async with _rcsb_http_client() as client:
            response = await client.post(
                "https://search.rcsb.org/rcsbsearch/v2/query", json=search_payload
            )
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=504, detail="RCSB search request timed out") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="RCSB search request failed") from exc
    if response.status_code != 200:
        raise HTTPException(status_code=502, detail="RCSB search returned an unexpected status")
    try:
        result_payload = response.json()
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="RCSB search was not valid JSON") from exc
    result_set = result_payload.get("result_set") if isinstance(result_payload, Mapping) else None
    if not isinstance(result_set, list):
        raise HTTPException(status_code=502, detail="RCSB search result set is invalid")
    entries: list[dict[str, Any]] = []
    for item in result_set[:limit]:
        if not isinstance(item, Mapping):
            continue
        candidate = str(item.get("identifier") or "").upper()
        if not re.fullmatch(r"[A-Z0-9]{4}", candidate):
            continue
        try:
            metadata = await _rcsb_entry_metadata(
                candidate,
                require_materializable=require_materializable,
            )
        except HTTPException as exc:
            if exc.status_code == 422:
                continue
            raise
        metadata["score"] = item.get("score")
        entries.append(metadata)
    return {"query": normalized_keyword, "entries": entries, "cached": False}


def _capability_cookie_name(request_id: str) -> str:
    return f"{_COOKIE_PREFIX}{request_id.replace('-', '_')}"


async def _authorized_record(
    request_id: str,
    request: Request,
    session: AsyncSession,
    *,
    mutation: bool = False,
):
    record = await get_request(session, request_id)
    if record is None:
        cm_submission._principal(request)
        raise HTTPException(status_code=404, detail="conformational-mapping request not found")
    if mutation:
        principal_id = cm_submission._principal(request)
        if record.principal_id != principal_id:
            raise HTTPException(status_code=404, detail="conformational-mapping request not found")
        return record
    principal = getattr(request.state, "authenticated_principal", None)
    supplied = ""
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        supplied = authorization[7:].strip()
    if not supplied:
        supplied = request.cookies.get(_capability_cookie_name(request_id), "")
    progress = record.progress_json or {}
    expected = str(
        progress.get("request_capability_sha256")
        or progress.get("capability_sha256")
        or ""
    )
    capability_matches_record = bool(
        expected
        and supplied
        and secrets.compare_digest(
            expected, hashlib.sha256(supplied.encode("utf-8")).hexdigest()
        )
    )
    principal_id = record.principal_id if principal is None and capability_matches_record else cm_submission._principal(request)
    if record.principal_id != principal_id:
        if not capability_matches_record:
            raise HTTPException(status_code=404, detail="conformational-mapping request not found")
    return record


async def _authorized_state_analysis_summary_record(
    request_id: str,
    request: Request,
    session: AsyncSession,
):
    """Apply the same owner or capability authority as every CM read route."""

    return await _authorized_record(request_id, request, session)


@router.get(
    "/sources/{source_id}/frustratometer-inspection",
    response_model=CmFrustratometerSourceInspectionResponse,
)
async def source_frustratometer_inspection(
    source_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    principal_id = cm_submission._principal(request)
    source = await cm_submission._source(
        session,
        source_id,
        principal_id,
        {
            "protein_sequence",
            "complex_snapshot",
            "structure_upload",
            "structure_artifact",
        },
    )
    try:
        payload = read_registered_artifact(
            cm_submission._registered(source),
            principal_id=principal_id,
            maximum_bytes=cm_submission._SOURCE_MAX_BYTES[source.source_kind],
        )
    except ImportStagingError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    try:
        if source.source_kind == "protein_sequence":
            sequence = "".join(payload.decode("utf-8").split()).upper()
            if not sequence or any(residue not in "ACDEFGHIKLMNPQRSTVWY" for residue in sequence):
                raise FrustratometerAdapterError("registered protein sequence is invalid")
            recorded_sequence = str(source.metadata_json.get("sequence") or "")
            if recorded_sequence != sequence:
                raise FrustratometerAdapterError(
                    "registered protein sequence bytes disagree with source metadata"
                )
            target_id = str(source.metadata_json.get("target_id") or source.source_id)
            snapshot = _confornets_snapshot(
                target_id=target_id,
                sequence=sequence,
                chain_id=cm_submission._CONFORNETS_CHAIN_ID,
                source_sha256=source.content_sha256,
                coordinates=[{
                    "backend": "confornets",
                    "target_id": target_id,
                    "task": "source_inspection",
                    "test_case_id": cm_submission._CONFORNETS_TEST_CASE_ID,
                    "reference_id": None,
                    "run_index": 0,
                    "saved_step": 0,
                    "confornet_index": 0,
                    "sample_index": 0,
                }],
            )
        elif source.source_kind == "complex_snapshot":
            decoded = json.loads(payload.decode("utf-8"))
            snapshots = decoded if isinstance(decoded, list) else [decoded]
            if len(snapshots) != 1 or not isinstance(snapshots[0], Mapping):
                raise FrustratometerAdapterError(
                    "PyTorch Frustratometer region inspection requires exactly one snapshot target"
                )
            snapshot = snapshots[0]
        else:
            snapshot = build_import_snapshot_from_mmcif(
                payload,
                target_id=str(
                    source.metadata_json.get("target_id") or source.source_id
                ),
                candidate_id="source-inspection",
                original_source_path=source.relative_path,
            )
        inspection = build_cm_frustratometer_source_inspection(snapshot)
        return CmFrustratometerSourceInspectionResponse.model_validate(
            inspection,
            strict=True,
        ).model_dump(mode="json")
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        FrustratometerAdapterError,
        ImportSnapshotError,
    ) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/sources/{source_id}/content")
async def source_content(
    source_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    principal_id = cm_submission._principal(request)
    source = await cm_submission._source(
        session,
        source_id,
        principal_id,
        {"structure_upload", "structure_artifact"},
    )
    if _registered_source_format(source.relative_path) != "mmcif":
        raise HTTPException(status_code=415, detail="browser preview requires registered mmCIF")
    try:
        payload = read_registered_artifact(
            cm_submission._registered(source),
            principal_id=principal_id,
            maximum_bytes=64 * 1024 * 1024,
        )
    except ImportStagingError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return Response(
        content=payload,
        media_type="chemical/x-mmcif",
        headers={
            "ETag": f'"sha256:{source.content_sha256}"',
            "Cache-Control": "private, immutable, max-age=31536000",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _validate_rcsb_selection_against_snapshots(
    source: ConformationalMappingSource,
    snapshots: Sequence[Mapping[str, Any]],
) -> cm_submission.RcsbSelection | None:
    selection = cm_submission._source_rcsb_selection(source)
    if selection is None:
        return None
    model_ids = {
        str(snapshot.get("source_model_id") or "").strip()
        for snapshot in snapshots
        if str(snapshot.get("source_model_id") or "").strip()
    }
    chain_ids = set(cm_submission._snapshot_chain_ids(snapshots))
    entity_ids = set(_snapshot_entity_ids(snapshots))
    if selection.model_id and selection.model_id not in model_ids:
        raise HTTPException(status_code=422, detail="selected RCSB model is not present in the staged source")
    if selection.chain_ids and set(selection.chain_ids) != chain_ids:
        raise HTTPException(
            status_code=422,
            detail="selected RCSB chains do not match the complete staged source context",
        )
    if selection.entity_ids and set(selection.entity_ids) != entity_ids:
        raise HTTPException(
            status_code=422,
            detail="selected RCSB entities do not match the complete staged source context",
        )
    return selection


def _remove_request_root(path: Path) -> None:
    if path.is_symlink():
        path.unlink(missing_ok=True)
    elif path.exists():
        shutil.rmtree(path)


def _confornets_snapshot(
    *, target_id: str, sequence: str, chain_id: str,
    source_sha256: str, coordinates: list[Mapping[str, Any]],
) -> dict[str, Any]:
    mappings = []
    for coordinate in coordinates:
        stable_id = candidate_id(coordinate)
        mappings.append({
            "source_entity_id": "1", "source_instance_id": chain_id,
            "runtime_target_id": target_id, "runtime_entity_id": "1",
            "runtime_instance_id": chain_id, "runtime_order": 0,
            "candidate_id": stable_id, "output_entity_id": "1",
            "output_label_asym_id": chain_id, "output_auth_asym_id": chain_id,
            "output_entity_order": 0,
        })
    snapshot = {
        "schema_name": "cm_complex_snapshot", "schema_version": 1,
        "target_id": target_id, "target_order": 0,
        "original_source_path": "registered/protein_sequence",
        "original_source_sha256": source_sha256,
        "normalized_source_sha256": "0" * 64,
        "entities": [{
            "entity_type": "protein", "source_entity_id": "1", "count": 1,
            "ordered_instance_ids": [chain_id], "sequence": sequence,
        }],
        "bonds": [], "instance_mappings": mappings,
        "admission": {
            "token_count": len(sequence), "atom_count": len(sequence) * 4,
            "token_limit": 20000, "conversion_omissions": [],
        },
        "unsupported_fields": [],
    }
    snapshot["normalized_source_sha256"] = canonical_sha256(
        {key: value for key, value in snapshot.items() if key != "normalized_source_sha256"}
    )
    validate_schema("cm_complex_snapshot_v1", snapshot)
    return snapshot


async def submit_cm_request_internal(
    body: SubmitRequest,
    session: AsyncSession,
    *,
    principal_id: str,
    batch_id: str | None = None,
    batch_name: str | None = None,
    created_at: datetime | None = None,
    pinned_gpu: int | None = None,
) -> tuple[dict[str, Any], str | None]:
    normalized = await cm_submission._normalize_cm_submission(body, principal_id, session)
    if normalized.checkpoint_source is not None:
        session.add(normalized.checkpoint_source)
    params = normalized.params
    import_sources = normalized.import_sources
    confor_sources = normalized.confor_sources
    snapshot_source = normalized.snapshot_source
    sequence_source = normalized.sequence_source
    snapshots = normalized.snapshots
    checkpoint_source = normalized.checkpoint_source
    references = normalized.references
    config_source = normalized.config_source
    transfer_source = normalized.transfer_source
    x0_sources = normalized.x0_sources

    request_id = (
        str(uuid.uuid5(uuid.NAMESPACE_URL, f"bms:cm:submit:{principal_id}:{body.idempotency_key}"))
        if body.idempotency_key else str(uuid.uuid4())
    )
    submission_sha256 = canonical_sha256(body.model_dump(mode="json", exclude_none=True))
    existing_request = await get_request(session, request_id)
    if existing_request is not None:
        if existing_request.principal_id != principal_id:
            raise HTTPException(status_code=409, detail="idempotent request identity is unavailable")
        existing_job = await session.get(Job, existing_request.job_id)
        if not existing_job or (existing_job.provenance or {}).get("cm_submission_sha256") != submission_sha256:
            raise HTTPException(status_code=409, detail="idempotency key was reused with a different submission")
        return {
            "request_id": existing_request.request_id, "job_id": existing_request.job_id,
            "status": existing_request.status, "backend": existing_request.backend,
            **_cm_placement_projection(existing_job),
            "request_sha256": existing_request.request_sha256,
            "coordinate_plan_sha256": existing_request.coordinate_plan_sha256,
            "expected_cardinality": existing_request.coordinate_plan_json["expected_cardinality"],
            "idempotent_retry": True,
        }, None
    root = get_results_dir() / f"conformational_mapping_{request_id}"
    staged_import = None
    try:
        if snapshot_source is not None:
            snapshot_artifact = cm_submission._registered(snapshot_source)
            staged_snapshot = (await asyncio.to_thread(
                stage_registered_assets,
                [snapshot_artifact], principal_id=principal_id,
                destination_root=root / "registered_snapshot",
            ))[snapshot_artifact.artifact_id]
            snapshot_payload = snapshots if isinstance(snapshots, list) else [snapshots]
            (root / "cm_complex_snapshots_v1.json").write_text(
                json.dumps(snapshot_payload, sort_keys=True, separators=(",", ":")),
                encoding="utf-8",
            )
        if confor_sources:
            assert checkpoint_source is not None
            confor_artifacts = [
                cm_submission._registered(source)
                for source in confor_sources if source is not checkpoint_source
            ]
            staged_assets = await asyncio.to_thread(
                stage_registered_assets,
                confor_artifacts,
                principal_id=principal_id, destination_root=root / "registered",
            )
            settings = params["confornets"]
            settings["checkpoint"]["path"] = f"registered/{checkpoint_source.source_id}{Path(checkpoint_source.relative_path).suffix.lower()}"
            if config_source is not None:
                settings["config"]["path"] = staged_assets[config_source.source_id].relative_to(root).as_posix()
            for item, source in zip(settings["references"], references, strict=True):
                item["staged_path"] = staged_assets[source.source_id].relative_to(root).as_posix()
            if transfer_source is not None:
                settings["transfer_source"]["staged_path"] = staged_assets[transfer_source.source_id].relative_to(root).as_posix()
        if x0_sources:
            x0_artifacts = [cm_submission._registered(source) for source in x0_sources]
            staged_x0 = await asyncio.to_thread(
                stage_registered_assets,
                x0_artifacts,
                principal_id=principal_id,
                destination_root=root / "registered",
                maximum_bytes=MAX_IMPORT_MMCIF_BYTES,
            )
            params["bioemu2"]["propagation"]["x0_sources"] = [
                cm_submission.build_bioemu2_x0_source_entry(
                    source,
                    x0_index=idx,
                    staged_path=staged_x0[source.source_id].relative_to(root).as_posix(),
                )
                for idx, source in enumerate(x0_sources)
            ]
        if import_sources:
            import_artifacts = [cm_submission._registered(source) for source in import_sources]
            staged_import = await asyncio.to_thread(
                stage_registered_artifacts,
                import_artifacts, principal_id=principal_id,
                request_id=request_id, destination_root=root / "registered_import",
                maximum_bytes=MAX_IMPORT_MMCIF_BYTES,
            )
            params["import_receipt_id"] = staged_import.receipt["receipt_sha256"]
            params["resolved_import_entries"] = staged_import.receipt["entries"]
        validate_request_params(params)
        materialized = materialize_trusted_internal_request(
            params, output_dir=root, request_id=request_id, principal_id=principal_id,
        )
        request_payload = json.loads(materialized.request_path.read_text(encoding="utf-8"))
        coordinate_plan = json.loads(materialized.coordinate_plan_path.read_text(encoding="utf-8"))
        analysis_targets = snapshots if body.backend == "bioemu2_ensemble" and snapshots else request_payload["targets"]
        if body.backend == "external_import":
            if staged_import is None:
                raise ImportSnapshotError("external import staging did not produce an immutable receipt")
            import_snapshots = build_staged_import_snapshots(
                staged_root=staged_import.root,
                entries=staged_import.receipt["entries"],
                targets=request_payload["targets"],
                coordinates=coordinate_plan["coordinates"],
            )
            analysis_targets = import_snapshots
            (root / "cm_complex_snapshots_v1.json").write_text(
                json.dumps(import_snapshots, sort_keys=True, separators=(",", ":")),
                encoding="utf-8",
            )
            normalized_snapshot = import_snapshots[0]
            rcsb_selection = _validate_rcsb_selection_against_snapshots(
                import_sources[0], import_snapshots
            )
            selected_model_id = str(normalized_snapshot.get("source_model_id") or "") or None
            selected_sample_id = rcsb_selection.sample_id if rcsb_selection else None
            selected_chain_ids = (
                list(rcsb_selection.chain_ids)
                if rcsb_selection and rcsb_selection.chain_ids
                else cm_submission._snapshot_chain_ids(import_snapshots)
            )
            selected_entity_ids = (
                list(rcsb_selection.entity_ids)
                if rcsb_selection and rcsb_selection.entity_ids
                else _snapshot_entity_ids(import_snapshots)
            )
            request_payload, coordinate_plan = bind_materialized_source_snapshot(
                materialized,
                source_snapshot_sha256=canonical_sha256(normalized_snapshot),
                selected_input=cm_submission._run_record_selected_input(
                    import_sources[0],
                    model_id=selected_model_id,
                    sample_id=selected_sample_id,
                    chain_ids=selected_chain_ids,
                    entity_ids=selected_entity_ids,
                ),
            )
        if body.backend == "confornets":
            if sequence_source is None:
                raise ConformationalMappingRequestError("registered sequence authority is unavailable")
            confor_snapshot = _confornets_snapshot(
                target_id=request_payload["targets"][0]["target_id"],
                sequence=request_payload["confornets"]["sequence"],
                chain_id=request_payload["confornets"]["chain_id"],
                source_sha256=sequence_source.content_sha256,
                coordinates=coordinate_plan["coordinates"],
            )
            analysis_targets = [confor_snapshot]
            (root / "cm_complex_snapshots_v1.json").write_text(
                json.dumps([confor_snapshot], sort_keys=True, separators=(",", ":")),
                encoding="utf-8",
            )
        run_frustratometer = request_payload.get('frustratometer_requiredness', 'required') != 'disabled'
        _, retry_authority = await asyncio.to_thread(
            cm_submission.seal_cm_submission_runtime_and_retry_authority,
            root=root,
            backend=body.backend,
            run_frustratometer=run_frustratometer,
            runtime_registry_fn=_runtime_registry,
            build_retry_authority_fn=_build_retry_authority,
        )
        # The producer binds installed runtime/container/checkpoint bytes into the
        # full descriptor. Persistence locks that descriptor atomically at first
        # successful ingestion; no partial output is resumable before then.
        resume_key = "0" * 64
        token, token_digest = issue_request_capability()
        admission_request = {**request_payload, "targets": analysis_targets}
        admission = _cm_job_admission(body.backend, admission_request)
        target_fields = await _cm_target_fields(
            session,
            body.execution_target_id,
            backend=body.backend,
            admission=admission,
            request_payload=admission_request,
        )
        extra_job_fields: dict[str, Any] = {}
        if batch_id is not None:
            extra_job_fields["batch_id"] = batch_id
        if batch_name is not None:
            extra_job_fields["batch_name"] = batch_name
        if created_at is not None:
            extra_job_fields["created_at"] = created_at
        from services.remote_execution.targets import is_execution_target_pool
        if pinned_gpu is not None and not is_execution_target_pool(body.execution_target_id):
            if body.execution_target_id:
                cm_target = await session.get(ExecutionTarget, str(body.execution_target_id), populate_existing=True)
                cm_gpu_count = int((cm_target.capabilities or {}).get("gpu_count") or 0) if cm_target is not None else 0
                if pinned_gpu < 0 or pinned_gpu >= cm_gpu_count:
                    raise HTTPException(status_code=422, detail=f"pinned_gpu {pinned_gpu} is outside target GPU inventory (gpu_count={cm_gpu_count})")
            extra_job_fields["pinned_gpu"] = pinned_gpu
        cm_source_lineage = cm_submission.extract_cm_submission_lineage([
            *import_sources, *x0_sources, snapshot_source, sequence_source, *references,
        ])
        lineage_job_fields: dict[str, Any] = {}
        if cm_source_lineage:
            lineage_job_fields = {
                "selection_source_job_id": cm_source_lineage.get("selection_source_job_id"),
                "source_stage_job_id": cm_source_lineage.get("source_stage_job_id"),
                "selection_source_type": cm_source_lineage.get("selection_source_type"),
                "source_stage_family": cm_source_lineage.get("source_stage_family"),
                "source_stage_mode": cm_source_lineage.get("source_stage_mode"),
                "source_selection_count": cm_source_lineage.get("source_selection_count"),
            }
        job = Job(
            id=request_id, name=body.name.strip(), status="queued", model_id="conformational_mapping",
            mode="map", params={**materialized.launch_params, "remote_result_policy": body.execution_policy.remote_result_policy},
            output_dir=str(root), queue_status="queued",
            **target_fields,
            **admission,
            **extra_job_fields,
            **lineage_job_fields,
            lineage_root_job_id=cm_source_lineage.get("lineage_root_job_id") or request_id,
            stage_family="conformational_mapping", stage_mode=body.backend,
            provenance={
                "cm_request_sha256": request_payload["request_sha256"],
                "cm_coordinate_plan_sha256": coordinate_plan["coordinate_plan_sha256"],
                "cm_principal_id": principal_id,
                "cm_submission_sha256": submission_sha256,
                "cm_retry_authority_v1": retry_authority,
                **({
                    "source_structure": cm_source_lineage["source_structure"],
                    "source_structure_identity": cm_source_lineage["source_structure_identity"],
                } if cm_source_lineage else {}),
                **({
                    "model_version": "opendde_v2",
                    "weights_license": "OpenDDE-v2 Community License",
                } if body.backend == "opendde_v2_ensemble" else {}),
            },
        )
        cm_record = await register_prepared_request(
            session, job=job, principal_id=principal_id, request=request_payload,
            coordinate_plan=coordinate_plan, resume_key=resume_key,
            capability_sha256=token_digest,
        )
        if cm_record.status == "prepared":
            await transition_request(session, cm_record, status="queued", progress={"phase": "queued"})
        await session.commit()
        return {
            "request_id": request_id, "job_id": request_id, "status": "queued",
            **_cm_placement_projection(job),
            "backend": body.backend, "request_sha256": request_payload["request_sha256"],
            "coordinate_plan_sha256": coordinate_plan["coordinate_plan_sha256"],
            "expected_cardinality": coordinate_plan["expected_cardinality"],
        }, token
    except HTTPException:
        await session.rollback()
        _remove_request_root(root)
        raise
    except (
        ConformationalMappingRequestError,
        ImportStagingError,
        ImportSnapshotError,
        ConformationalPersistenceError,
        OSError,
        KeyError,
        TypeError,
    ) as exc:
        await session.rollback()
        _remove_request_root(root)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        # A database, runtime-registry, or materializer failure must not leave
        # a directory that looks resumable without its durable request row.
        await session.rollback()
        _remove_request_root(root)
        logging.getLogger(__name__).exception("CM request materialization failed")
        raise HTTPException(status_code=500, detail="conformational-mapping request could not be materialized") from exc


@router.post("/requests", status_code=201)
async def submit_request(
    body: SubmitRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
):
    principal_id = cm_submission._mutation_principal(request)
    result, token = await submit_cm_request_internal(body, session, principal_id=principal_id)
    if token is not None:
        response.set_cookie(
            key=_capability_cookie_name(result["request_id"]), value=token,
            httponly=True, secure=request.url.scheme == "https", samesite="strict",
            path=f"/api/conformational-mapping/requests/{result['request_id']}",
        )
    return result


def _project_request_state(
    record: ConformationalMappingRequest,
    job: Job | None,
) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
    """Project one read-only status view from the request and its current job."""

    status = str(record.status or "prepared")
    progress = dict(record.progress_json or {})
    failure_receipt = record.failure_receipt_json if status == "failed" else None
    if status == "completed":
        # A historical failure receipt is audit data, not the current state.
        return status, progress, None
    if job is None:
        return status, progress, failure_receipt

    job_state = str(job.status or job.queue_status or "").lower()
    if job_state == "running" and status in {"prepared", "queued", "running"}:
        status = "running"
        progress["phase"] = "running"
    elif job_state == "queued" and status == "prepared":
        status = "queued"
        progress["phase"] = "queued"
    elif job_state in {"failed", "cancelled"} and status not in {"failed", "cancelled"}:
        status = job_state
        progress["phase"] = job_state
        failure_receipt = None
        if job_state == "failed":
            failure_receipt = {
                "schema_name": "cm_failure_receipt", "schema_version": 1,
                "request_id": record.request_id, "job_id": job.id,
                "terminal_state": job_state,
                "message": str(job.error_message or "canonical job failed"),
                "recorded_at": datetime.utcnow().isoformat() + "Z",
            }
    current_stage = getattr(job, "current_stage", None)
    if current_stage:
        progress["job_stage"] = current_stage
    stage_progress = getattr(job, "stage_progress", None)
    if stage_progress is not None:
        progress["job_progress"] = stage_progress
    return status, progress, failure_receipt


@router.get("/requests/{request_id}")
async def request_status(
    request_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    record = await _authorized_record(request_id, request, session)
    job = await session.get(Job, record.job_id)
    status, progress, failure_receipt = _project_request_state(record, job)
    raw_request_json = getattr(record, "request_json", None)
    admitted_request = dict(raw_request_json) if isinstance(raw_request_json, dict) and raw_request_json else None
    return {
        "request_id": record.request_id, "job_id": record.job_id, "backend": record.backend,
        "status": status, "job_status": job.status if job else None,
        **_cm_placement_projection(job),
        "progress": progress, "failure_receipt": failure_receipt,
        "retry_eligible": status in {"failed", "cancelled"},
        "result_contract_id": record.result_contract_id,
        "run_record": (admitted_request or {}).get("run_record"),
        "request": admitted_request,
    }


@router.get("/requests/{request_id}/progress")
async def request_progress(
    request_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    record = await _authorized_record(request_id, request, session)
    job = await session.get(Job, record.job_id)
    status, progress, _failure_receipt = _project_request_state(record, job)
    return {
        "request_id": request_id, "status": status,
        "progress": progress,
        "job_stage": progress.get("job_stage"),
        "job_progress": progress.get("job_progress"),
    }


@router.get("/requests/{request_id}/failure-receipts")
async def request_failure_receipts(
    request_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    await _authorized_record(request_id, request, session)
    rows = (
        await session.execute(
            select(ConformationalMappingRecord).where(
                ConformationalMappingRecord.request_id == request_id,
                ConformationalMappingRecord.record_type == "failure_receipt",
            ).order_by(ConformationalMappingRecord.created_at, ConformationalMappingRecord.record_key)
        )
    ).scalars().all()
    return {
        "request_id": request_id,
        "failure_receipts": [
            {"receipt_id": row.record_key, "sha256": row.content_sha256, "payload": resolve_json_value(row.payload_json)}
            for row in rows
        ],
    }


async def _canonical_record(
    session: AsyncSession, request_id: str, record_type: str, record_key: str | None = None
) -> ConformationalMappingRecord:
    statement = select(ConformationalMappingRecord).where(
        ConformationalMappingRecord.request_id == request_id,
        ConformationalMappingRecord.record_type == record_type,
    )
    if record_key is not None:
        statement = statement.where(ConformationalMappingRecord.record_key == record_key)
    rows = list((await session.execute(statement.order_by(ConformationalMappingRecord.created_at))).scalars().all())
    if len(rows) != 1:
        raise HTTPException(status_code=409, detail=f"canonical {record_type} authority is missing or ambiguous")
    return rows[0]


@router.post("/requests/{request_id}/analysis")
async def compute_analysis(
    request_id: str, _body: AnalysisRequest, request: Request,
    session: AsyncSession = Depends(get_session),
):
    source_record = await _authorized_record(request_id, request, session, mutation=bool(_body.recompute))
    summary_row = (
        await session.execute(
            select(ConformationalMappingRecord).where(
                ConformationalMappingRecord.request_id == request_id,
                ConformationalMappingRecord.record_type == 'frustratometer_summary',
                ConformationalMappingRecord.record_key == 'cm_frustratometer_summary_v1',
            )
        )
    ).scalar_one_or_none()
    summary_payload = resolve_json_value(summary_row.payload_json) if summary_row is not None else None
    if (
        (source_record.request_json or {}).get('frustratometer_requiredness') == 'disabled'
        or (isinstance(summary_payload, Mapping) and summary_payload.get('status') == 'skipped')
    ):
        raise HTTPException(status_code=409, detail='PyTorch Frustratometer was skipped for this run')
    analysis = resolve_json_value((await _canonical_record(session, request_id, 'analysis')).payload_json)
    if _body.recompute and not (analysis.get('pair_ledger') or []):
        from starlette.concurrency import run_in_threadpool
        from services.conformational_mapping.analysis import refresh_cm_analysis_on_controller
        from services.conformational_mapping.persistence import (
            load_cm_landscapes_from_job_artifacts,
            supersede_cm_analysis_bundle,
        )

        ensemble = resolve_json_value((await _canonical_record(session, request_id, 'ensemble', 'primary')).payload_json)
        landscapes_map = await load_cm_landscapes_from_job_artifacts(session, source_record)
        cm_policy = (source_record.request_json or {}).get('analysis_policy') or analysis.get('ranking_policy')
        scored_ids = (
            list(summary_payload['scored_candidate_ids'])
            if isinstance(summary_payload, Mapping) and summary_payload.get('status') == 'partial'
            else None
        )
        if landscapes_map and isinstance(cm_policy, dict):
            analysis, support, missingness = await run_in_threadpool(
                lambda: refresh_cm_analysis_on_controller(
                    request_id=request_id,
                    ensemble=ensemble,
                    landscapes_by_candidate=landscapes_map,
                    policy=cm_policy,
                    existing_analysis=analysis,
                    scored_candidate_ids=scored_ids,
                )
            )
            await supersede_cm_analysis_bundle(
                session,
                request_id,
                analysis=analysis,
                support=support,
                missingness=missingness,
            )
            await session.commit()
    return {
        "request_id": request_id,
        "analysis_id": analysis["analysis_id"],
        "result_count": len(analysis["results"]),
        "analysis_sha256": canonical_sha256(analysis),
        "stats_status": analysis.get("stats_status"),
        "stats_unavailable_reason": analysis.get("stats_unavailable_reason"),
        "stats_runs": analysis.get("stats_runs") or [],
    }


@router.post("/requests/{request_id}/handoffs", status_code=201)
async def prepare_mutagenesis_handoff(
    request_id: str, body: HandoffRequest, request: Request,
    session: AsyncSession = Depends(get_session),
):
    await _authorized_record(request_id, request, session, mutation=True)
    ensemble = resolve_json_value((await _canonical_record(session, request_id, "ensemble", "primary")).payload_json)
    analysis = resolve_json_value((await _canonical_record(session, request_id, "analysis")).payload_json)
    structure_map = resolve_json_value(
        (await _canonical_record(session, request_id, "structure_map", body.structure_map_key)).payload_json
    )
    source_record = await get_request(session, request_id)
    job = await session.get(Job, source_record.job_id if source_record else "")
    if job is None:
        raise HTTPException(status_code=409, detail="canonical source job is missing")
    from paths import resolve_runtime_data_path
    snapshot_path = resolve_runtime_data_path(job.output_dir) / "cm_complex_snapshots_v1.json"
    try:
        snapshots = json.loads(snapshot_path.read_text(encoding="utf-8"))
        selected_result = next(
            item for item in analysis.get("results", [])
            if item.get("source_row_key") == body.source_row_key
        )
        target_id = selected_result["identity"]["target_id"]
        snapshot = next(value for value in snapshots if value["target_id"] == target_id)
        handoff = prepare_handoff(
            ensemble=ensemble, analysis=analysis, complex_snapshot=snapshot,
            structure_map=structure_map, source_row_key=body.source_row_key,
            substitution=body.substitution.upper(), feature_policy=body.feature_policy,
            resampling_settings=body.resampling_settings,
            expected_source_hashes=body.expected_source_hashes,
        )
        key = handoff["idempotency_key"]
        await persist_derived_record(
            session, request_id, record_type="handoff", record_key=key, payload=handoff,
        )
        await session.commit()
    except (OSError, StopIteration, json.JSONDecodeError, MutagenesisHandoffError, ConformationalPersistenceError, KeyError, TypeError) as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "request_id": request_id, "prepared_handoff_id": f"cm_handoff_{key}",
        "idempotency_key": key, "scheduler_launch_count": 0,
        "consumer_contract": {
            "adapter_version": handoff["adapter_version"],
            "chain_id": handoff["auth_asym_id"], "author_position": handoff["auth_seq_id"],
            "insertion_code": handoff["insertion_code"], "wt": handoff["validated_wt"],
            "substitution": handoff["substitution"], "mutation_set_string": handoff["mutation_set_string"],
        },
    }


def _resampling_snapshot(snapshot: Mapping[str, Any], *, target_id: str) -> dict[str, Any]:
    value = copy.deepcopy(dict(snapshot))
    value["target_id"] = target_id
    for mapping in value.get("instance_mappings", []):
        mapping["runtime_target_id"] = target_id
        mapping["candidate_id"] = "pending-runtime-candidate"
    value["normalized_source_sha256"] = canonical_sha256(
        {key: item for key, item in value.items() if key != "normalized_source_sha256"}
    )
    return value


@router.post("/requests/{request_id}/resampling", status_code=201)
async def launch_resampling(
    request_id: str, body: ResamplingLaunchRequest, request: Request,
    session: AsyncSession = Depends(get_session),
):
    """Atomically materialize and queue one idempotent matched WT/mutant launch."""

    source_record = await _authorized_record(request_id, request, session, mutation=True)
    principal_id = source_record.principal_id
    handoff_row = await _canonical_record(session, request_id, "handoff", body.handoff_key)
    handoff = resolve_json_value(handoff_row.payload_json)
    source_job = await session.get(Job, source_record.job_id)
    if source_job is None or not source_job.output_dir:
        raise HTTPException(status_code=409, detail="canonical source job is missing")
    from paths import resolve_runtime_data_path
    snapshot_path = resolve_runtime_data_path(source_job.output_dir) / "cm_complex_snapshots_v1.json"
    root: Path | None = None
    root_created = False
    try:
        snapshots = json.loads(snapshot_path.read_text(encoding="utf-8"))
        snapshots = snapshots if isinstance(snapshots, list) else [snapshots]
        snapshot = next(item for item in snapshots if item["target_id"] == handoff["target_id"])
        pair = materialize_resampling_pair(
            snapshot, handoff, wt_features=body.wt_features,
            mutant_features=body.mutant_features, tool_identity=body.tool_identity,
        )
        child_request_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"bms:cm:resampling:{pair['pair_id']}"))
        existing = await get_request(session, child_request_id)
        if existing is not None:
            if existing.principal_id != principal_id:
                raise HTTPException(status_code=409, detail="resampling identity is unavailable")
            return {
                "request_id": child_request_id, "job_id": existing.job_id,
                "source_request_id": request_id, "pair_id": pair["pair_id"],
                "status": existing.status, "idempotent_retry": True,
                **_cm_placement_projection(await session.get(Job, existing.job_id)),
            }
        wt_target_id = f"{snapshot['target_id']}:wt"
        mutant_target_id = f"{snapshot['target_id']}:mutant:{handoff['mutation_set_id'][:12]}"
        pair_snapshots = [
            _resampling_snapshot(pair["wt_snapshot"], target_id=wt_target_id),
            _resampling_snapshot(pair["mutant_snapshot"], target_id=mutant_target_id),
        ]
        settings = handoff["resampling_settings"]
        resampling_backend = (
            "opendde_v2_ensemble"
            if source_record.backend == "opendde_v2_ensemble"
            else "protenix_v2_ensemble"
        )
        params = {
            "backend": resampling_backend,
            "targets": [
                {"target_id": wt_target_id, "target_order": 0},
                {"target_id": mutant_target_id, "target_order": 1},
            ],
            "ordered_seeds": settings["ordered_seeds"],
            "samples_per_seed": settings["samples_per_seed"],
            "feature_policy": handoff["feature_policy"],
            "runtime_policy": settings["runtime_policy"],
            "analysis_policy": source_record.request_json["analysis_policy"],
            **((
                {"opendde_snapshot_id": f"cm_resampling_pair:{pair['pair_id']}"}
                | ({"opendde": source_record.request_json["opendde"]} if isinstance(source_record.request_json.get("opendde"), Mapping) else {})
            ) if resampling_backend == "opendde_v2_ensemble" else {
                "protenix_snapshot_id": f"cm_resampling_pair:{pair['pair_id']}",
            }),
        }
        root = get_results_dir() / f"conformational_mapping_{child_request_id}"
        if root.exists():
            raise ConformationalPersistenceError("resampling request root exists without durable authority")
        root_created = True
        materialized = materialize_trusted_internal_request(
            params, output_dir=root, request_id=child_request_id,
            principal_id=principal_id, source_kind="cm_resampling_v1",
        )
        (root / "cm_complex_snapshots_v1.json").write_text(
            json.dumps(pair_snapshots, sort_keys=True, separators=(",", ":")), encoding="utf-8"
        )
        (root / "cm_resampling_pair_request_v1.json").write_text(
            json.dumps(pair, sort_keys=True, separators=(",", ":")), encoding="utf-8"
        )
        _, retry_authority = await asyncio.to_thread(
            cm_submission.seal_cm_submission_runtime_and_retry_authority,
            root=root,
            backend=resampling_backend,
            run_frustratometer=True,
            runtime_registry_fn=_runtime_registry,
            build_retry_authority_fn=_build_retry_authority,
        )
        request_payload = json.loads(materialized.request_path.read_text(encoding="utf-8"))
        plan = json.loads(materialized.coordinate_plan_path.read_text(encoding="utf-8"))
        token, token_digest = issue_request_capability()
        admission = _cm_job_admission(resampling_backend, request_payload)
        target_fields = await _cm_target_fields(
            session,
            source_job.execution_target_id,
            parent_job=source_job,
            backend=resampling_backend,
            admission=admission,
            request_payload=request_payload,
        )
        job = Job(
            id=child_request_id, name=f"CM resampling {handoff['mutation_set_string']}",
            status="queued", model_id="conformational_mapping", mode="map",
            params={**materialized.launch_params, "remote_result_policy": ExecutionPolicy.from_params(source_job.params).remote_result_policy},
            output_dir=str(root), queue_status="queued",
            **target_fields,
            **admission,
            parent_job_id=source_job.id, lineage_root_job_id=source_job.lineage_root_job_id or source_job.id,
            stage_family="conformational_mapping", stage_mode="resampling",
            provenance={
                "cm_pair_id": pair["pair_id"],
                "cm_handoff_key": body.handoff_key,
                "cm_retry_authority_v1": retry_authority,
            },
        )
        child = await register_prepared_request(
            session, job=job, principal_id=principal_id, request=request_payload,
            coordinate_plan=plan, resume_key="0" * 64, capability_sha256=token_digest,
        )
        child.retry_of_request_id = request_id
        await persist_derived_record(
            session, request_id, record_type="resampling", record_key=pair["pair_id"],
            payload={**pair, "child_request_id": child_request_id, "status": "queued"},
        )
        await transition_request(session, child, status="queued", progress={"phase": "queued"})
        await session.commit()
        response_payload = {
            "request_id": child_request_id, "job_id": child_request_id,
            "source_request_id": request_id, "pair_id": pair["pair_id"],
            **_cm_placement_projection(job),
            "status": "queued", "idempotent_retry": False,
        }
        return response_payload
    except HTTPException:
        await session.rollback()
        if root_created and root is not None:
            _remove_request_root(root)
        raise
    except (OSError, StopIteration, json.JSONDecodeError, KeyError, TypeError,
            ResamplingError, ConformationalMappingRequestError,
            ConformationalPersistenceError) as exc:
        await session.rollback()
        if root_created and root is not None:
            _remove_request_root(root)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        await session.rollback()
        if root_created and root is not None:
            _remove_request_root(root)
        logging.getLogger(__name__).exception("CM resampling materialization failed")
        raise HTTPException(status_code=500, detail="conformational-mapping resampling could not be materialized") from exc


async def cancel_cm_request_internal(
    record: ConformationalMappingRequest,
    session: AsyncSession,
    *,
    error_message: str = "Cancelled through typed CM API",
) -> dict[str, Any]:
    if record.status not in {"prepared", "queued", "running"}:
        raise HTTPException(status_code=409, detail="request is not cancellable")
    try:
        async def persist_cancellation_intent() -> None:
            progress = dict(record.progress_json or {})
            progress.update({"phase": "cancellation_requested"})
            record.progress_json = progress
            record.updated_at = datetime.utcnow()
            await session.flush()

        async def persist_terminal_cancellation() -> None:
            await transition_request(
                session,
                record,
                status="cancelled",
                progress={"phase": "cancelled"},
                flush=False,
            )

        await cancel_job_lineage(
            record.job_id,
            session,
            error_message=error_message,
            commit=True,
            before_intent_commit=persist_cancellation_intent,
            before_terminal_commit=persist_terminal_cancellation,
        )
    except Exception:
        await session.rollback()
        raise
    return {"request_id": record.request_id, "status": "cancelled"}


@router.post("/requests/{request_id}/cancel")
async def cancel_request(
    request_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    record = await _authorized_record(request_id, request, session, mutation=True)
    return await cancel_cm_request_internal(record, session)


def _clean_retry_launch_params(
    params: Mapping[str, Any], *, attempt_root: Path
) -> dict[str, Any]:
    """Build clean-attempt launch parameters without accepting old work state."""

    from services.execution_ownership import release_scheduler_gpu_assignment
    cleaned = release_scheduler_gpu_assignment(dict(params))
    for key in (
        "gpu_id", "pinned_gpus", "bcp_gpu_ids",
        "resume_work_dir",
        "work_dir",
        "nextflow_work_dir",
        "nextflow_run_id",
        "resume",
    ):
        cleaned.pop(key, None)
    cleaned["cm_request_path"] = str(attempt_root / "cm_request_v1.json")
    return cleaned


def _verified_retry_documents(record: ConformationalMappingRequest) -> tuple[dict[str, Any], dict[str, Any]]:
    request_payload = dict(record.request_json or {})
    coordinate_plan = dict(record.coordinate_plan_json or {})
    try:
        validate_materialized_coordinate_plan(request_payload, coordinate_plan)
    except (TypeError, ValueError, KeyError) as exc:
        raise HTTPException(status_code=409, detail="persisted CM retry authority is not schema-valid") from exc
    if request_payload.get("request_id") != record.request_id:
        raise HTTPException(status_code=409, detail="persisted CM request identity does not match its record")
    if request_payload.get("backend") != record.backend:
        raise HTTPException(status_code=409, detail="persisted CM backend identity does not match its record")
    request_digest = canonical_sha256(
        {key: value for key, value in request_payload.items() if key != "request_sha256"}
    )
    plan_digest = canonical_sha256(
        {key: value for key, value in coordinate_plan.items() if key != "coordinate_plan_sha256"}
    )
    if request_digest != record.request_sha256 or request_payload.get("request_sha256") != request_digest:
        raise HTTPException(status_code=409, detail="persisted CM request authority is not byte-valid")
    if (
        plan_digest != record.coordinate_plan_sha256
        or coordinate_plan.get("coordinate_plan_sha256") != plan_digest
        or coordinate_plan.get("request_sha256") != request_digest
    ):
        raise HTTPException(status_code=409, detail="persisted CM coordinate plan authority is not byte-valid")
    return request_payload, coordinate_plan


def _validated_retry_authority(authority: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not isinstance(authority, Mapping) or set(authority) != {
        "schema_name", "schema_version", "files", "authority_sha256",
    }:
        raise HTTPException(status_code=409, detail="persisted CM retry authority is unavailable")
    unsigned = {key: value for key, value in authority.items() if key != "authority_sha256"}
    if (
        authority.get("schema_name") != "cm_retry_authority"
        or authority.get("schema_version") != 1
        or authority.get("authority_sha256") != canonical_sha256(unsigned)
        or not isinstance(authority.get("files"), Mapping)
    ):
        raise HTTPException(status_code=409, detail="persisted CM retry authority is invalid")
    files: dict[str, dict[str, Any]] = {}
    for raw_relative_path, raw_identity in authority["files"].items():
        relative_path = str(raw_relative_path)
        path = Path(relative_path)
        if (
            not relative_path
            or path.is_absolute()
            or "\\" in relative_path
            or any(part in {"", ".", ".."} for part in path.parts)
            or not isinstance(raw_identity, Mapping)
            or set(raw_identity) != {"sha256", "size_bytes"}
            or not re.fullmatch(r"[0-9a-f]{64}", str(raw_identity.get("sha256") or ""))
            or not isinstance(raw_identity.get("size_bytes"), int)
            or raw_identity["size_bytes"] < 0
        ):
            raise HTTPException(status_code=409, detail="persisted CM retry authority contains an invalid file identity")
        if (
            relative_path not in _RETRY_REQUIRED_SIDECARS | _RETRY_OPTIONAL_SIDECARS
            and path.parts[0] not in _RETRY_REGISTERED_DIRECTORIES
        ):
            raise HTTPException(status_code=409, detail="persisted CM retry authority contains an ungoverned path")
        files[relative_path] = {
            "sha256": str(raw_identity["sha256"]),
            "size_bytes": int(raw_identity["size_bytes"]),
        }
    if not _RETRY_REQUIRED_SIDECARS.issubset(files):
        raise HTTPException(status_code=409, detail="persisted CM retry authority is missing required sidecars")
    return files


def _copy_verified_retry_file(source: Path, destination: Path, identity: Mapping[str, Any]) -> None:
    source_descriptor: int | None = None
    destination_descriptor: int | None = None
    try:
        source_descriptor = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        before = os.fstat(source_descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size != identity["size_bytes"]:
            raise OSError("retry authority file size changed")
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        destination_descriptor = os.open(
            destination,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        digest = hashlib.sha256()
        size = 0
        while chunk := os.read(source_descriptor, 1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
            _write_all(destination_descriptor, chunk)
        os.fsync(destination_descriptor)
        after = os.fstat(source_descriptor)
        if (
            before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns
        ) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
        ) or size != identity["size_bytes"] or digest.hexdigest() != identity["sha256"]:
            raise OSError("retry authority file digest changed")
    finally:
        if destination_descriptor is not None:
            os.close(destination_descriptor)
        if source_descriptor is not None:
            os.close(source_descriptor)


def _copy_clean_retry_authority(
    *,
    source_root: Path,
    attempt_root: Path,
    request_payload: Mapping[str, Any],
    coordinate_plan: Mapping[str, Any],
    persisted_authority: Mapping[str, Any] | None,
) -> None:
    if attempt_root.exists():
        raise HTTPException(status_code=409, detail="clean retry attempt root already exists")
    if source_root.is_symlink() or not source_root.is_dir():
        raise HTTPException(status_code=409, detail="clean retry authority root is unavailable")
    source_root = source_root.resolve(strict=True)
    request_path = source_root / "cm_request_v1.json"
    plan_path = source_root / "cm_coordinate_plan_v1.json"
    if (
        request_path.is_symlink() or not request_path.is_file()
        or plan_path.is_symlink() or not plan_path.is_file()
    ):
        raise HTTPException(status_code=409, detail="clean retry authority documents are unavailable")
    try:
        on_disk_request = json.loads(request_path.read_text(encoding="utf-8"))
        on_disk_plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=409, detail="clean retry authority documents are unreadable") from exc
    if on_disk_request != request_payload or on_disk_plan != coordinate_plan:
        raise HTTPException(status_code=409, detail="retry input files disagree with persisted CM authority")

    expected_files = _validated_retry_authority(persisted_authority)
    installed_checkpoint = None
    checkpoint_name = None
    if request_payload.get('backend') == 'confornets':
        from scripts.lib.portable_inputs import cm_checkpoint_inventory
        checkpoint = request_payload['confornets']['checkpoint']
        candidate = Path(checkpoint['path'])
        if not candidate.is_absolute() and '..' not in candidate.parts:
            try:
                inventory = cm_checkpoint_inventory(request_payload, weights_root=get_weights_root())
            except (OSError, ValueError):
                # Historical private-only sources keep their existing custody;
                # an unavailable managed version is not permission to use latest.
                inventory = {}
            if inventory:
                installed_checkpoint = next(iter(inventory.values()))
                checkpoint_name = candidate.as_posix()
                expected_checkpoint = expected_files.get(checkpoint_name)
                if expected_checkpoint is not None and expected_checkpoint != {
                    'sha256': installed_checkpoint['sha256'], 'size_bytes': installed_checkpoint['size_bytes']
                }:
                    raise HTTPException(status_code=409, detail='persisted CM checkpoint authority differs from selected runtime')
    try:
        source_files = _retry_authority_paths(source_root)
    except OSError as exc:
        raise HTTPException(status_code=409, detail="persisted CM retry authority contains unsafe source paths") from exc
    if installed_checkpoint is not None:
        # Retain old authority/document identities but do not create another
        # checkpoint body. Subsequent retries resolve the same sealed digest.
        source_files.pop(checkpoint_name, None)
        expected_files.pop(checkpoint_name, None)
    if set(source_files) != set(expected_files):
        raise HTTPException(status_code=409, detail="persisted CM retry authority does not match registered source files")

    attempt_root.mkdir(parents=True, mode=0o700)
    try:
        # Reconstruct the two schema-governed documents from their already verified
        # persisted rows instead of reusing mutable source-path bytes after the check.
        (attempt_root / "cm_request_v1.json").write_text(
            json.dumps(request_payload, sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )
        (attempt_root / "cm_coordinate_plan_v1.json").write_text(
            json.dumps(coordinate_plan, sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )
        for relative_path, source in source_files.items():
            _copy_verified_retry_file(
                source,
                attempt_root / relative_path,
                expected_files[relative_path],
            )
        try:
            runtime_registry = json.loads(
                (attempt_root / "cm_runtime_registry_v1.json").read_text(encoding="utf-8")
            )
            snapshots = json.loads(
                (attempt_root / "cm_complex_snapshots_v1.json").read_text(encoding="utf-8")
            )
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=409, detail="persisted CM retry authority sidecars are unreadable") from exc
        if not isinstance(runtime_registry, Mapping):
            raise HTTPException(status_code=409, detail="persisted CM retry authority runtime registry is invalid")
        snapshot_bundle = snapshots if isinstance(snapshots, list) else [snapshots]
        if not snapshot_bundle or any(not isinstance(snapshot, Mapping) for snapshot in snapshot_bundle):
            raise HTTPException(status_code=409, detail="persisted CM retry authority snapshot bundle is invalid")
        try:
            for snapshot in snapshot_bundle:
                validate_schema("cm_complex_snapshot_v1", snapshot)
        except (TypeError, ValueError, KeyError) as exc:
            raise HTTPException(status_code=409, detail="persisted CM retry authority snapshot bundle is not schema-valid") from exc
    except OSError as exc:
        shutil.rmtree(attempt_root, ignore_errors=True)
        raise HTTPException(status_code=409, detail="persisted CM retry authority byte identity is unavailable") from exc
    except Exception:
        shutil.rmtree(attempt_root, ignore_errors=True)
        raise


@router.post("/requests/{request_id}/retry")
async def retry_request(
    request_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    record = await _authorized_record(request_id, request, session, mutation=True)
    if record.status == "completed":
        raise HTTPException(status_code=409, detail="completed request authority cannot be retried")
    job = await session.get(Job, record.job_id)
    if job is None:
        raise HTTPException(status_code=409, detail="request job is missing")
    job_state = str(job.status or job.queue_status or "").lower()
    if record.status not in {"failed", "cancelled"} and job_state not in {"failed", "cancelled"}:
        raise HTTPException(status_code=409, detail="request is not retry eligible")
    retry_count = int(job.retry_count or 0) + 1
    if retry_count > int(getattr(job, "max_retries", 2) or 2):
        raise HTTPException(status_code=409, detail="request retry limit is exhausted")
    request_payload, coordinate_plan = _verified_retry_documents(record)
    attempt_job_id = str(uuid.uuid4())
    attempt_root = get_results_dir() / f"conformational_mapping_{request_id}_retry_{retry_count}_{attempt_job_id}"
    attempt_root_created = False
    try:
        source_root = _resolve_artifact_runtime_alias(str(job.output_dir))
        await asyncio.to_thread(
            _copy_clean_retry_authority,
            source_root=source_root,
            attempt_root=attempt_root,
            request_payload=request_payload,
            coordinate_plan=coordinate_plan,
            persisted_authority=(job.provenance or {}).get("cm_retry_authority_v1"),
        )
        attempt_root_created = True
        retry_params = _clean_retry_launch_params(dict(job.params or {}), attempt_root=attempt_root)
        provenance = dict(job.provenance or {})
        # The prior Job retains its attempt evidence; the retry must acquire its own lease.
        for key in ("remote_execution_assignment", "remote_execution_receipt"):
            provenance.pop(key, None)
        provenance.update(
            {
                "cm_retry_parent_job_id": job.id,
                "cm_retry_attempt": retry_count,
                "cm_request_sha256": record.request_sha256,
                "cm_coordinate_plan_sha256": record.coordinate_plan_sha256,
            }
        )
        retry_job = Job(
            id=attempt_job_id,
            name=job.name,
            status="queued",
            model_id=job.model_id,
            mode=job.mode,
            params=retry_params,
            **await _cm_target_fields(session, job.execution_target_id, parent_job=job),
            output_dir=str(attempt_root),
            queue_status="queued",
            batch_id=job.batch_id,
            batch_name=job.batch_name,
            lineage_root_job_id=job.lineage_root_job_id or job.id,
            parent_job_id=job.id,
            source_stage_job_id=job.id,
            source_stage_family=job.stage_family,
            stage_family=job.stage_family,
            stage_mode=job.stage_mode,
            retry_count=retry_count,
            max_retries=job.max_retries,
            oom_tolerance=job.oom_tolerance,
            sequence_length=job.sequence_length,
            vram_estimate_mb=job.vram_estimate_mb,
            provenance=provenance,
        )
        if record.status not in {"failed", "cancelled"}:
            await transition_request(
                session, record, status=job_state, progress={"phase": job_state},
                failure_receipt={
                    "schema_name": "cm_failure_receipt", "schema_version": 1,
                    "request_id": record.request_id, "job_id": job.id,
                    "terminal_state": job_state,
                    "message": str(job.error_message or f"canonical job {job_state}"),
                    "recorded_at": datetime.utcnow().isoformat() + "Z",
                } if job_state == "failed" else None,
            )
        session.add(retry_job)
        await session.flush()
        record.job_id = retry_job.id
        await transition_request(
            session,
            record,
            status="queued",
            progress={"phase": "queued", "completed_coordinates": 0, "retry_attempt": retry_count},
            flush=False,
        )
        await session.commit()
    except HTTPException:
        await session.rollback()
        if attempt_root_created:
            _remove_request_root(attempt_root)
        raise
    except Exception as exc:
        await session.rollback()
        if attempt_root_created:
            _remove_request_root(attempt_root)
        logging.getLogger(__name__).exception("CM clean retry materialization failed")
        raise HTTPException(status_code=500, detail="conformational-mapping retry could not be materialized") from exc
    return {
        "request_id": request_id,
        "job_id": retry_job.id,
        "status": "queued",
        "retry_count": retry_count,
        **_cm_placement_projection(retry_job),
        "parent_job_id": job.id,
    }


def _cm_record_mapping(value: object) -> Mapping[str, Any] | None:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, Mapping) else None
    return None


def _cm_record_artifact_reference(row: ConformationalMappingRecord) -> Mapping[str, Any] | None:
    mapping = _cm_record_mapping(row.payload_json)
    if mapping is None or not is_artifact_reference(mapping):
        return None
    reference = require_artifact_reference(mapping)
    return reference


def _cm_record_artifact_descriptor(reference: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "artifact_id": reference["artifact_id"],
        "owner_kind": reference["owner_kind"],
        "owner_id": reference["owner_id"],
        "role": reference["role"],
        "schema_id": reference["schema_id"],
        "schema_version": reference["schema_version"],
        "content_sha256": reference["content_sha256"],
        "size_bytes": reference["size_bytes"],
        "row_count": reference["row_count"],
        "relative_path": reference["relative_path"],
        "media_type": "application/vnd.apache.parquet",
    }


def _cm_page_descriptor(page: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "offset": page["offset"],
        "limit": page["limit"],
        "total_count": page["total_count"],
        "next_offset": page["next_offset"],
    }


def _bounded_cm_record_payload(
    row: ConformationalMappingRecord,
) -> tuple[Any, dict[str, dict[str, Any]], dict[str, Any] | None]:
    reference = _cm_record_artifact_reference(row)
    if reference is None:
        raw = row.payload_json
        if isinstance(raw, str) and len(raw.encode("utf-8")) > _CM_RESULT_INLINE_MAX_BYTES:
            return {
                "schema_name": "bms.scientific-artifact-reference",
                "schema_version": 1,
                "payload_omitted": True,
                "reason": "legacy inline scientific payload exceeds the bounded response limit",
            }, {}, None
        parsed = _cm_record_mapping(raw)
        if parsed is not None and is_blob_ref(parsed):
            if int(parsed.get("size_bytes") or 0) > _CM_RESULT_INLINE_MAX_BYTES:
                return {
                    "schema_name": "bms.scientific-artifact-reference",
                    "schema_version": 1,
                    "payload_omitted": True,
                    "content_sha256": parsed.get("sha256"),
                    "reason": "externalized scientific payload exceeds the bounded response limit",
                }, {}, None
            return hydrate_if_blob_ref(parsed), {}, None
        if parsed is not None:
            return parsed, {}, None
        return resolve_json_value(raw), {}, None

    artifact = _cm_record_artifact_descriptor(reference)
    if (
        row.record_type not in {"analysis", "support", "missingness", "structure_map"}
        and int(reference["size_bytes"]) <= _CM_RESULT_INLINE_MAX_BYTES
        and int(reference["row_count"]) <= _CM_RESULT_INLINE_MAX_ROWS
    ):
        return resolve_json_value(reference), {}, artifact

    collections = _CM_RESULT_COLLECTIONS.get(row.record_type, ())
    fields = _CM_RESULT_SUMMARY_FIELDS.get(row.record_type, ())
    if not fields:
        return {
            "schema_name": "bms.scientific-artifact-reference",
            "schema_version": 1,
            "payload_omitted": True,
            "artifact_id": reference["artifact_id"],
            "content_sha256": reference["content_sha256"],
            "row_count": reference["row_count"],
        }, {}, artifact

    root = artifact_root()
    with artifact_query(reference, root=root) as query:
        payload = resolve_json_envelope_fields(reference, keys=fields, root=root, query=query)
        pages: dict[str, dict[str, Any]] = {}
        for collection in collections:
            initial_limit = (
                _CM_RESULT_INITIAL_PAGE_SIZE
                if (row.record_type == "analysis" and collection == "results")
                or row.record_type == "structure_map"
                else 1
            )
            page = query_json_envelope_page(
                reference,
                key=collection,
                offset=0,
                limit=initial_limit,
                root=root,
                max_limit=_CM_RESULT_PAGE_SIZE,
                query=query,
            )
            payload[collection] = page["rows"] if initial_limit > 1 else []
            descriptor = _cm_page_descriptor(page)
            if initial_limit == 1 and page["total_count"]:
                descriptor["next_offset"] = 0
            pages[collection] = descriptor
    return payload, pages, artifact


def _cm_record_response(row: ConformationalMappingRecord) -> dict[str, Any]:
    payload, pages, artifact = _bounded_cm_record_payload(row)
    return {
        "type": row.record_type,
        "key": row.record_key,
        "sha256": row.content_sha256,
        "payload": payload,
        "artifact": artifact,
        "pages": pages,
    }


@router.get("/requests/{request_id}/results")
async def request_results(
    request_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    record = await _authorized_record(request_id, request, session)
    rows = (
        await session.execute(
            select(
                ConformationalMappingRecord.record_type,
                ConformationalMappingRecord.record_key,
                ConformationalMappingRecord.content_sha256,
                sql_cast(ConformationalMappingRecord.payload_json, Text).label("payload_json"),
            ).where(
                ConformationalMappingRecord.request_id == request_id
            ).order_by(ConformationalMappingRecord.record_type, ConformationalMappingRecord.record_key)
        )
    ).all()
    artifacts = (
        await session.execute(
            select(ConformationalMappingArtifact).where(
                ConformationalMappingArtifact.request_id == request_id
            ).order_by(
                ConformationalMappingArtifact.candidate_id,
                ConformationalMappingArtifact.relative_path,
                ConformationalMappingArtifact.artifact_id,
            )
        )
    ).scalars().all()
    result_records = []
    section_errors = []
    for row in rows:
        try:
            result_records.append(_cm_record_response(row))
        except (OSError, ScientificArtifactError, TypeError, ValueError):
            # An unreadable record is not absence and is never projected as valid
            # science. Independent normalized state and exact Frustra readbacks
            # retain their own identity/authority checks.
            section_errors.append({
                "type": row.record_type, "key": row.record_key,
                "status": "unavailable",
                "detail": "CM scientific result artifact is unavailable or invalid",
            })
    return {
        "request_id": request_id, "result_contract_id": record.result_contract_id,
        "records": result_records,
        "section_errors": section_errors,
        "artifacts": [
            {
                "artifact_id": item.artifact_id, "candidate_id": item.candidate_id,
                "role": item.role, "relative_path": item.relative_path,
                "sha256": item.content_sha256, "bytes": item.size_bytes,
                "media_type": item.media_type, "metadata": item.metadata_json,
            }
            for item in artifacts
        ],
    }


@router.get("/requests/{request_id}/records/{record_type}/{record_key}/page")
async def request_record_page(
    request_id: str,
    record_type: str,
    record_key: str,
    request: Request,
    collection: str = Query(..., min_length=1, max_length=64),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=_CM_RESULT_PAGE_SIZE, ge=1, le=_CM_RESULT_PAGE_SIZE),
    session: AsyncSession = Depends(get_session),
):
    await _authorized_record(request_id, request, session)
    allowed_collections = _CM_RESULT_COLLECTIONS.get(record_type, ())
    if collection not in allowed_collections:
        raise HTTPException(status_code=422, detail="requested CM record collection is not supported")
    row = (
        await session.execute(
            select(
                ConformationalMappingRecord.record_type,
                ConformationalMappingRecord.record_key,
                ConformationalMappingRecord.content_sha256,
                sql_cast(ConformationalMappingRecord.payload_json, Text).label("payload_json"),
            ).where(
                ConformationalMappingRecord.request_id == request_id,
                ConformationalMappingRecord.record_type == record_type,
                ConformationalMappingRecord.record_key == record_key,
            )
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="CM result record was not found")
    reference = _cm_record_artifact_reference(row)
    if reference is None:
        raise HTTPException(status_code=409, detail="CM record does not have a page-addressable artifact")
    try:
        page = query_json_envelope_page(
            reference,
            key=collection,
            offset=offset,
            limit=limit,
            root=artifact_root(),
            max_limit=_CM_RESULT_PAGE_SIZE,
        )
    except (OSError, ScientificArtifactError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail="CM scientific result page is unavailable or invalid") from exc
    return {
        "request_id": request_id,
        "record_type": record_type,
        "record_key": record_key,
        "sha256": row.content_sha256,
        "collection": collection,
        "artifact": _cm_record_artifact_descriptor(reference),
        **page,
    }


@router.get("/requests/{request_id}/landscape")
async def request_landscape(
    request_id: str, request: Request, candidate_id: str | None = None,
    entity_instance_id: str | None = None,
    sequence_start: int | None = Query(default=None, ge=1),
    sequence_end: int | None = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0), limit: int = Query(default=200, ge=1, le=1000),
    session: AsyncSession = Depends(get_session),
):
    await _authorized_record(request_id, request, session)
    try:
        rows = await paged_landscape(
            session, request_id, candidate_id=candidate_id,
            entity_instance_id=entity_instance_id,
            sequence_start=sequence_start, sequence_end=sequence_end,
            offset=offset, limit=limit,
        )
        has_more = False
        if len(rows) == limit:
            lookahead = await paged_landscape(
                session, request_id, candidate_id=candidate_id,
                entity_instance_id=entity_instance_id,
                sequence_start=sequence_start, sequence_end=sequence_end,
                offset=offset + len(rows), limit=1,
            )
            has_more = bool(lookahead)
    except ConformationalPersistenceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "request_id": request_id, "offset": offset, "limit": limit,
        "candidate_id": candidate_id, "entity_instance_id": entity_instance_id,
        "sequence_start": sequence_start, "sequence_end": sequence_end,
        "next_offset": offset + len(rows) if has_more else None,
        "rows": [
            {
                "candidate_id": row.candidate_id, "entity_instance_id": row.entity_instance_id,
                "auth_asym_id": row.auth_asym_id, "auth_seq_id": row.auth_seq_id,
                "insertion_code": row.insertion_code, "sequence_index": row.sequence_index,
                "wt": row.wt, "mutation_aa": row.mutation_aa, "score": row.score,
                "class": row.score_class, "scoreable": row.scoreable,
                "status": row.status, "reason": row.reason, "provenance": row.provenance_json,
            }
            for row in rows
        ],
    }


@router.get("/requests/{request_id}/state-landscape-analysis")
async def state_landscape_analysis_summary(
    request_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    analysis_id: str | None = None,
):
    """Expose one compact, request-governed state-analysis header without canonical payload reads."""

    await _authorized_state_analysis_summary_record(request_id, request, session)
    try:
        header = await resolve_state_landscape_analysis_projection(
            session, request_id, analysis_id=analysis_id,
        )
    except StateLandscapeAnalysisProjectionAbsent as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except StateLandscapeAnalysisProjectionAmbiguous as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    pairs = await state_landscape_analysis_pair_summaries(session, header)
    artifact = await state_landscape_analysis_artifact(session, header)
    if artifact is None:
        raise HTTPException(
            status_code=409,
            detail="state landscape analysis immutable export is unavailable or ambiguous",
        )
    return {
        "request_id": request_id,
        "analysis_id": header.analysis_id,
        "authority": {
            "content_sha256": header.content_sha256,
            "source_ensemble_sha256": header.source_ensemble_sha256,
            "source_landscape_sha256": header.source_landscape_sha256,
            "source_structure_map_sha256": header.source_structure_map_sha256,
            "comparison_sha256": header.comparison_sha256,
            "formula_version": header.formula_version,
            "formula_sha256": header.formula_sha256,
            "policy_sha256": header.policy_sha256,
        },
        "comparison": {
            "mode": header.comparison_mode,
            "target_id": header.comparison_target_id,
            "scope": header.comparison_scope,
            "reference_backend_coordinates": header.reference_backend_coordinates_json,
            "reference_candidate_id": header.reference_candidate_id,
        },
        "counts": {
            "pairs": header.pair_count,
            "rows": header.row_count,
            "exclusions": header.exclusion_count,
        },
        "pairs": [
            {
                "pair_id": pair.pair_id,
                "candidate_a_id": pair.candidate_a_id,
                "candidate_b_id": pair.candidate_b_id,
            }
            for pair in pairs
        ],
        "artifact": None if artifact is None else {
            "artifact_id": artifact.artifact_id,
            "content_sha256": artifact.content_sha256,
            "size_bytes": artifact.size_bytes,
            "media_type": artifact.media_type,
            "download_url": f"/api/conformational-mapping/requests/{request_id}/artifacts/{artifact.artifact_id}",
        },
    }


@router.get("/requests/{request_id}/state-landscape-analysis/rows")
async def state_landscape_analysis_rows(
    request_id: str,
    request: Request,
    analysis_id: str | None = None,
    pair_id: str | None = None,
    candidate_id: str | None = None,
    entity_instance_id: str | None = None,
    auth_asym_id: str | None = None,
    sequence_start: int | None = None,
    sequence_end: int | None = None,
    offset: Annotated[int, Query(ge=0, le=MAX_STATE_LANDSCAPE_ANALYSIS_PAGE_OFFSET)] = 0,
    limit: int = 200,
    session: AsyncSession = Depends(get_session),
):
    """Page normalized state-analysis rows; all values are persisted artifact projections."""

    if offset > MAX_STATE_LANDSCAPE_ANALYSIS_PAGE_OFFSET:
        raise HTTPException(status_code=422, detail="invalid state landscape analysis page")
    await _authorized_record(request_id, request, session)
    try:
        header, rows, has_more = await paged_state_landscape_analysis_rows(
            session,
            request_id,
            analysis_id=analysis_id,
            pair_id=pair_id,
            candidate_id=candidate_id,
            entity_instance_id=entity_instance_id,
            auth_asym_id=auth_asym_id,
            sequence_start=sequence_start,
            sequence_end=sequence_end,
            offset=offset,
            limit=limit,
        )
    except StateLandscapeAnalysisProjectionAbsent as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except StateLandscapeAnalysisProjectionAmbiguous as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ConformationalPersistenceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "request_id": request_id,
        "selected_analysis_id": header.analysis_id,
        "offset": offset,
        "limit": limit,
        "applied_filters": {
            "pair_id": pair_id,
            "candidate_id": candidate_id,
            "entity_instance_id": entity_instance_id,
            "auth_asym_id": auth_asym_id,
            "sequence_start": sequence_start,
            "sequence_end": sequence_end,
        },
        "next_offset": offset + len(rows) if has_more else None,
        "rows": [
            {
                "pair_id": row.pair_id,
                "candidate_a_id": row.candidate_a_id,
                "candidate_b_id": row.candidate_b_id,
                "identity": {
                    "target_id": row.target_id,
                    "entity_instance_id": row.entity_instance_id,
                    "auth_asym_id": row.auth_asym_id,
                    "auth_seq_id": row.auth_seq_id,
                    "insertion_code": row.insertion_code,
                    "sequence_index": row.sequence_index,
                    "validated_wt": row.validated_wt,
                },
                "metrics": row.metrics_json,
                "availability": row.availability_json,
            }
            for row in rows
        ],
    }


@router.get("/requests/{request_id}/lineage")
async def request_lineage(
    request_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    await _authorized_record(request_id, request, session)
    rows = (
        await session.execute(
            select(ConformationalMappingRecord).where(
                ConformationalMappingRecord.request_id == request_id,
                ConformationalMappingRecord.record_type.in_(["lineage", "handoff", "resampling"]),
            ).order_by(ConformationalMappingRecord.record_type, ConformationalMappingRecord.record_key)
        )
    ).scalars().all()
    return {"request_id": request_id, "lineage": [resolve_json_value(row.payload_json) for row in rows]}


def _resolve_artifact_runtime_alias(path: str | Path) -> Path:
    """Translate a known data-root prefix without dereferencing the artifact leaf."""
    candidate = Path(os.path.abspath(os.path.expanduser(str(path))))
    current_root = Path(os.path.abspath(str(get_data_root())))
    alias_roots = [current_root]
    for variable in ("BMS_CONTAINER_STATE_PATH", "BMS_STATE_DIR", "BMS_DATA"):
        configured_root = os.getenv(variable, "").strip()
        if configured_root:
            alias_roots.append(Path(configured_root))
    alias_roots.extend(_candidate_data_roots())

    seen: set[str] = set()
    for raw_root in alias_roots:
        alias_root = Path(os.path.abspath(os.path.expanduser(str(raw_root))))
        if str(alias_root) in seen:
            continue
        seen.add(str(alias_root))
        try:
            relative_path = candidate.relative_to(alias_root)
        except ValueError:
            continue
        remapped = current_root / relative_path
        if remapped.exists() or remapped.is_symlink():
            return remapped
    return candidate


def _open_verified_artifact_descriptor(
    *, storage_path: str, root_path: str, size_bytes: int, content_sha256: str,
) -> int:
    """Open one persisted artifact through the active runtime's data-root alias."""
    root = _resolve_artifact_runtime_alias(root_path).resolve(strict=True)
    lexical_path = _resolve_artifact_runtime_alias(storage_path)
    descriptor: int | None = None
    try:
        descriptor = os.open(lexical_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        opened = Path(f"/proc/self/fd/{descriptor}").resolve(strict=True)
        opened.relative_to(root)
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size != size_bytes:
            raise OSError("artifact is not the registered regular file")
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
        after = os.fstat(descriptor)
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
        ) or digest.hexdigest() != content_sha256:
            raise OSError("artifact identity changed")
        return descriptor
    except (OSError, ValueError):
        if descriptor is not None:
            os.close(descriptor)
        raise


def _artifact_byte_range(supplied_range: str | None, size_bytes: int) -> tuple[int, int, int]:
    """Resolve one HTTP byte range, clamping a satisfiable end at EOF."""
    if not supplied_range:
        return 0, size_bytes - 1, 200
    try:
        unit, value = supplied_range.split("=", 1)
        left, right = value.split("-", 1)
        if unit != "bytes" or "," in value or size_bytes <= 0:
            raise ValueError
        if left:
            start = int(left)
            if start < 0 or start >= size_bytes:
                raise ValueError
            end = min(int(right), size_bytes - 1) if right else size_bytes - 1
            if end < start:
                raise ValueError
        else:
            suffix_bytes = int(right)
            if suffix_bytes <= 0:
                raise ValueError
            start = max(0, size_bytes - suffix_bytes)
            end = size_bytes - 1
        return start, end, 206
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=416,
            detail="invalid artifact byte range",
            headers={"Content-Range": f"bytes */{size_bytes}"},
        )


@router.get("/requests/{request_id}/artifacts/{artifact_id}")
async def download_artifact(
    request_id: str, artifact_id: str, request: Request,
    session: AsyncSession = Depends(get_session),
):
    await _authorized_record(request_id, request, session)
    artifact = await session.get(ConformationalMappingArtifact, artifact_id)
    if artifact is None or artifact.request_id != request_id:
        raise HTTPException(status_code=404, detail="artifact not found")
    record = await get_request(session, request_id)
    job = await session.get(Job, record.job_id if record else "")
    if job is None or not job.output_dir:
        raise HTTPException(status_code=409, detail="artifact storage authority is unavailable")
    try:
        descriptor = _open_verified_artifact_descriptor(
            storage_path=artifact.storage_path,
            root_path=job.output_dir,
            size_bytes=artifact.size_bytes,
            content_sha256=artifact.content_sha256,
        )
    except (OSError, ValueError):
        raise HTTPException(status_code=409, detail="artifact byte identity is unavailable")

    try:
        start, end, status_code = _artifact_byte_range(
            request.headers.get("range"), artifact.size_bytes,
        )
    except HTTPException:
        os.close(descriptor)
        raise
    os.lseek(descriptor, start, os.SEEK_SET)
    remaining = end - start + 1

    def content():
        nonlocal remaining
        try:
            while remaining:
                chunk = os.read(descriptor, min(1024 * 1024, remaining))
                if not chunk:
                    raise RuntimeError("artifact became truncated during transfer")
                remaining -= len(chunk)
                yield chunk
        finally:
            os.close(descriptor)

    headers = {
        "ETag": f'"{artifact.content_sha256}"', "X-Content-Type-Options": "nosniff",
        "Accept-Ranges": "bytes", "Content-Length": str(end - start + 1),
        "Content-Disposition": f'attachment; filename="{Path(artifact.relative_path).name.replace(chr(34), "")}"',
    }
    if status_code == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{artifact.size_bytes}"
    return StreamingResponse(content(), status_code=status_code, media_type=artifact.media_type, headers=headers)


@router.get("/requests/{request_id}/bioemu2/rmsf")
async def request_bioemu2_rmsf(
    request_id: str,
    request: Request,
    format: Literal["json", "csv"] = Query(default="json"),
    recompute: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
):
    record = await _authorized_record(request_id, request, session)
    if record.backend != BIOEMU2_BACKEND:
        payload = build_bioemu2_rmsf_status_payload(
            request_id=request_id,
            status="unavailable",
            reason="not_bioemu2_ensemble",
        )
    else:
        job = await session.get(Job, record.job_id)
        status, _progress, _failure = _project_request_state(record, job)
        if status != "completed":
            payload = build_bioemu2_rmsf_status_payload(
                request_id=request_id,
                status="unavailable",
                reason="request_not_completed",
            )
        else:
            canonical_dir = resolve_bioemu2_canonical_result_dir(
                job.output_dir if job is not None else None
            )
            if canonical_dir is None:
                payload = build_bioemu2_rmsf_status_payload(
                    request_id=request_id,
                    status="unavailable",
                    reason="result_directory_unavailable",
                )
            else:
                db_mds_payload: Mapping[str, Any] | None = None
                if not (canonical_dir / BIOEMU2_MDS_ARTIFACT_FILENAME).is_file():
                    mds_row = (
                        await session.execute(
                            select(
                                sql_cast(ConformationalMappingRecord.payload_json, Text).label("payload_json"),
                            ).where(
                                ConformationalMappingRecord.request_id == request_id,
                                ConformationalMappingRecord.record_type == "bioemu2_mds",
                                ConformationalMappingRecord.record_key == "cm_bioemu2_mds_v1",
                            )
                        )
                    ).one_or_none()
                    if mds_row is not None:
                        try:
                            resolved_mds = resolve_json_value(mds_row.payload_json)
                            if isinstance(resolved_mds, Mapping):
                                db_mds_payload = resolved_mds
                        except (OSError, ScientificArtifactError, TypeError, ValueError):
                            db_mds_payload = None
                payload = await asyncio.to_thread(
                    get_or_compute_bioemu2_rmsf,
                    canonical_dir,
                    request_id=request_id,
                    recompute=recompute,
                    mds_payload=db_mds_payload,
                )

    if format == "csv":
        safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", str(request_id)).strip("_") or "request"
        return Response(
            content=serialize_bioemu2_rmsf_csv(payload),
            media_type="text/csv; charset=utf-8",
            headers={
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": f'attachment; filename="bioemu2_rmsf_{safe_id}.csv"',
            },
        )
    return payload
