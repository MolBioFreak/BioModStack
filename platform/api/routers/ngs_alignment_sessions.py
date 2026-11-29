"""Job-scoped ONT alignment viewer, artifact streaming, and read-inspection routes."""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import re
import stat
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, BinaryIO, Iterator, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool
import rfc8785

from database import Job, OntRawSignalRepresentation, get_session
from experiment_database import get_experiment_session
from molbio_ngs_database import get_molbio_ngs_session
from routers._project_auth import _authenticated_principal, _require_mutation_owner
from ont_ngs_result_response import OntFastqQcResultResponse
from services import alignment_access
from services import ngs_alignment_sessions as service
from services.ont_read_metrics import (
    OntReadMetricError,
    RAW_READ_METRICS_CONTRACT,
    load_read_metrics_for_ids,
)
from services.ont_ngs_completion import (
    OntNgsCompletionError,
    canonical_ngs_package_authority,
    is_ont_fastq_qc_job,
    is_ont_signal_alignment_job,
)
from services.ont_ngs_results import (
    OntNgsResultError,
    build_ont_fastq_qc_result,
)
from services.ont_ngs_hierarchy import (
    PROVENANCE_HIERARCHY_KEY,
)
from services.job_result_roots import JobResultRootError, resolve_persisted_job_result_root
from services.sequence_qc_manifest import (
    SequenceQcManifestError,
    find_canonical_fastq_manifest as _find_canonical_fastq_manifest,
    find_manifest_in_result_root as find_generic_manifest_in_result_root,
    load_sequence_qc_manifest,
)

router = APIRouter()


_RETRYABLE_NGS_CODES = ("NGS_CAPABILITY_DENIED", "NGS_CAPABILITY_ROTATION_CONFLICT", "NGS_PRESENTATION_BUSY")


class OntNgsErrorV1(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "allOf": [{
                "if": {"properties": {"code": {"enum": list(_RETRYABLE_NGS_CODES)}}, "required": ["code"]},
                "then": {"properties": {"retryable": {"const": True}}, "required": ["retryable"]},
                "else": {"properties": {"retryable": {"const": False}}, "required": ["retryable"]},
            }],
        },
    )
    schema_version: Literal["bms.ngs.error.v1"] = Field(alias="schema")
    code: Literal[
        "NGS_CAPABILITY_DENIED", "NGS_HIERARCHY_DENIED", "NGS_PRINCIPAL_DENIED",
        "NGS_ROTATION_ORIGIN_DENIED", "NGS_RESOURCE_NOT_FOUND", "NGS_AUTHORITY_CONFLICT",
        "NGS_PACKAGE_INTEGRITY_CONFLICT", "NGS_CAPABILITY_ROTATION_CONFLICT",
        "NGS_ROTATION_INELIGIBLE", "NGS_ARTIFACT_INTEGRITY_CONFLICT",
        "NGS_READ_SCAN_TRUNCATED", "NGS_RANGE_INVALID", "NGS_RANGE_UNSATISFIABLE",
        "NGS_PRESENTATION_BUSY",
    ]
    message: str = Field(min_length=1, max_length=512)
    job_id: str = Field(json_schema_extra={"format": "uuid"})
    resource: Literal["result", "manifest", "session", "artifact", "range", "rotation", "read"]
    retryable: bool

    @model_validator(mode="after")
    def _retryable_matches_code(self):
        expected = self.code in _RETRYABLE_NGS_CODES
        if self.retryable is not expected:
            raise ValueError("retryable disagrees with governed NGS error code")
        return self


class OntFastqQcResultV1(OntFastqQcResultResponse):
    pass


class OntAlignmentArtifactV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_id: str
    url: str
    sha256: str
    size_bytes: int
    mime_type: str
    range_capable: Literal[True]
    source_manifest_sha256: str


class OntAlignmentArtifactsV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alignment: OntAlignmentArtifactV1
    alignment_index: OntAlignmentArtifactV1
    coverage_depth: OntAlignmentArtifactV1 | None = None
    gc_content: OntAlignmentArtifactV1 | None = None
    gc_zscore: OntAlignmentArtifactV1 | None = None
    junction_hotspots: OntAlignmentArtifactV1 | None = None
    position_gradient: OntAlignmentArtifactV1 | None = None
    reference: OntAlignmentArtifactV1
    reference_index: OntAlignmentArtifactV1
    report: OntAlignmentArtifactV1 | None = None
    soft_clip_density: OntAlignmentArtifactV1 | None = None
    split_read_density: OntAlignmentArtifactV1 | None = None
    track_config: OntAlignmentArtifactV1 | None = None


class OntAlignmentReferenceV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contig: str
    length_bp: int
    topology: Literal["linear", "circular"]
    normalized_sequence_sha256: str
    fasta_sha256: str
    fai_sha256: str


class OntEmptyAlignmentArtifactsV1(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OntReadyAlignmentSessionV1(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    schema_version: Literal["bms.ngs.alignment-session.v1"] = Field(alias="schema")
    session_id: str
    job_id: str
    mode: Literal["primary", "dimer_candidates"]
    ready: Literal[True]
    unavailable_reason: None
    reads_url: str
    sequence_qc_manifest_sha256: str
    verification_manifest_sha256: str
    artifact_set_sha256: str
    reference: OntAlignmentReferenceV1
    artifacts: OntAlignmentArtifactsV1
    alignment_pair_sha256: str


class OntUnavailableAlignmentSessionV1(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    schema_version: Literal["bms.ngs.alignment-session.v1"] = Field(alias="schema")
    session_id: str
    job_id: str
    mode: Literal["primary", "dimer_candidates"]
    ready: Literal[False]
    unavailable_reason: str
    reads_url: None
    sequence_qc_manifest_sha256: None
    verification_manifest_sha256: None
    artifact_set_sha256: None
    reference: None
    artifacts: OntEmptyAlignmentArtifactsV1
    alignment_pair_sha256: None


class OntAlignmentSessionV1(RootModel[OntReadyAlignmentSessionV1 | OntUnavailableAlignmentSessionV1]):
    pass


class OntAlignmentSessionListV1(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    schema_version: Literal["bms.ngs.alignment-session-list.v1"] = Field(alias="schema")
    job_id: str = Field(json_schema_extra={"format": "uuid"})
    sessions: list[OntAlignmentSessionV1] = Field(max_length=2)

    @model_validator(mode="after")
    def _unique_sessions(self):
        modes = [session.root.mode for session in self.sessions]
        if len(modes) != len(set(modes)):
            raise ValueError("duplicate alignment session mode")
        return self


class OntAlignmentSessionDetailV1(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    schema_version: Literal["bms.ngs.alignment-session-detail.v1"] = Field(alias="schema")
    job_id: str
    session: OntAlignmentSessionV1


class OntNgsRotationSuccessV1(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    schema_version: Literal["bms.ngs.rotation-success.v1"] = Field(alias="schema")
    job_id: str
    rotated: Literal[True]
    scheme: Literal["opaque_job_capability_v1"]
    rotation_count: int
    expires_at: datetime


class OntNgsCapabilityRevocationSuccessV1(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    schema_version: Literal["bms.ngs.capability-revocation-success.v1"] = Field(alias="schema")
    job_id: str
    revoked: Literal[True]
    scheme: Literal["opaque_job_capability_v1"]


class BinaryArtifactResponse(RootModel[bytes]):
    pass


class OntDerivedArtifactV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str
    url: str
    sha256: str
    size_bytes: int
    mime_type: str
    range_capable: Literal[True]


class OntPresentationSourceV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    package_manifest_sha256: str
    alignment_sha256: str
    alignment_size_bytes: int
    alignment_index_sha256: str
    alignment_index_size_bytes: int
    primary_read_count: int
    alignment_record_count: int


class OntPresentationPolicyV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    version: int
    target_reads: int
    max_preview_bytes: int
    max_coverage_bins: int
    max_seconds: float


class OntPresentationPreviewV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["primary_read_preview"]
    selected_read_count: int
    selected_record_count: int
    selected_read_set_sha256: str
    forward_count: int
    reverse_count: int
    bam: OntDerivedArtifactV1
    index: OntDerivedArtifactV1


class OntPresentationCoverageV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["full_source_primary_coverage"]
    bin_width_bp: int
    primary_read_count: int
    artifact: OntDerivedArtifactV1


class OntAlignmentPresentationV1(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    schema_version: Literal["bms.ngs.alignment-presentation.v1"] = Field(alias="schema")
    job_id: str
    session_id: str
    mode: Literal["primary", "dimer_candidates"]
    state: Literal["ready"]
    source: OntPresentationSourceV1
    policy: OntPresentationPolicyV1
    preview: OntPresentationPreviewV1
    coverage: OntPresentationCoverageV1
    manifest: OntDerivedArtifactV1


class OntAlignmentLocusSliceRequestV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contig: str
    start_1based: int
    end_1based: int
    max_reads: int


class OntAlignmentLocusPolicyV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Literal["bounded-full-source-locus-slice"]
    version: Literal[1]
    max_reads: int
    max_records: int
    max_bytes: int
    max_span_bp: int
    max_seconds: float


class OntAlignmentLocusSliceV1(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    schema_version: Literal["bms.ngs.alignment-locus-slice.v1"] = Field(alias="schema")
    job_id: str
    session_id: str
    slice_id: str
    state: Literal["ready"]
    contig: str
    start_1based: int
    end_1based: int
    overlapping_read_count: int
    selected_read_count: int
    selected_record_count: int
    capped: bool
    policy: OntAlignmentLocusPolicyV1
    bam: OntDerivedArtifactV1
    index: OntDerivedArtifactV1
    manifest: OntDerivedArtifactV1


class OntSortableReadV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    read_id: str
    length: int | None = None
    mean_quality: float | None = None
    contig: str | None = None
    start_1based: int | None = None
    alignment_end_1based: int | None = None
    strand: Literal["+", "-"]
    mapq: int | None = None
    cigar: str | None = None
    flags: int
    unmapped: bool
    aligned_query_bases: int | None = None
    aligned_reference_bases: int | None = None
    inserted_bases: int | None = None
    deleted_bases: int | None = None
    skipped_reference_bases: int | None = None
    clipped_bases: int | None = None
    edit_distance: int | None = None
    reference_substitution_count: int | None = None
    reference_substitution_rate: float | None = None
    aligned_fraction: float | None = None
    clipped_fraction: float | None = None
    reference_disagreement_rate: float | None = None
    sample_count: int | None = None
    sampling_rate_hz: int | None = None
    duration_seconds: float | None = None
    channel_number: int | None = None
    start_mux: int | None = None
    start_time_samples: int | None = None
    acquisition_start_seconds: float | None = None
    time_since_mux_change_seconds: float | None = None
    num_reads_since_mux_change: int | None = None
    num_minknow_events: int | None = None
    minknow_event_rate_per_second: float | None = None
    median_before_pa: float | None = None
    open_pore_level_pa: float | None = None
    tracked_scaling_shift: float | None = None
    tracked_scaling_scale: float | None = None
    predicted_scaling_shift: float | None = None
    predicted_scaling_scale: float | None = None
    current_mean_pa: float | None = None
    current_median_pa: float | None = None
    current_stddev_pa: float | None = None
    current_mad_pa: float | None = None
    current_min_pa: float | None = None
    current_max_pa: float | None = None
    dorado_move_stride_samples: int | None = None
    dorado_emitted_bases: int | None = None
    mapped_signal_start_sample: int | None = None
    mapped_signal_end_sample: int | None = None
    mapped_signal_span_samples: int | None = None
    dorado_emission_rate_bases_per_second: float | None = None
    samples_per_aligned_reference_base: float | None = None
    signal_to_reference_dwell_mean_samples: float | None = None
    signal_to_reference_dwell_median_samples: float | None = None
    signal_to_reference_dwell_stddev_samples: float | None = None
    signal_to_reference_dwell_mad_samples: float | None = None


class OntSortableReadPageV1(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    schema_version: Literal["bms.ngs.sortable-read-page.v1"] = Field(alias="schema")
    job_id: str
    session_id: str
    slice_id: str
    authority_sha256: str
    selected_read_count: int
    overlapping_read_count: int
    capped: bool
    filtered_read_count: int
    sort_by: str
    sort_direction: Literal["asc", "desc"]
    null_order: Literal["last"]
    tie_breaker: list[Literal["read_id", "start_1based", "flags"]]
    signal_metrics_state: Literal["ready", "unavailable", "not_bound"]
    signal_metrics_artifact_sha256: str | None
    raw_representation_id: str | None
    mapping_metrics_state: Literal["not_bound"]
    metric_contract: Literal["bms.ont.literature-backed-read-metrics.v1"]
    reads: list[OntSortableReadV1]
    next_cursor: str | None
    limit: int


def _typed_errors(*statuses: int) -> dict[int | str, dict[str, Any]]:
    return {
        status: {"model": OntNgsErrorV1, "description": "Typed governed NGS failure"}
        for status in statuses
    }


_STANDARD_GOVERNED_ERRORS = _typed_errors(403, 404, 409)
_READ_ERRORS = _typed_errors(400, 403, 404, 409)
_BINARY_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {"model": BinaryArtifactResponse, "description": "Complete immutable artifact"},
    206: {
        "model": BinaryArtifactResponse,
        "description": "Immutable artifact byte range",
        "headers": {"Content-Range": {"schema": {"type": "string"}}},
    },
    304: {"description": "Not modified"},
    **_typed_errors(400, 403, 404, 409),
    416: {
        "model": OntNgsErrorV1,
        "description": "Typed governed NGS range failure",
        "headers": {"Content-Range": {"schema": {"type": "string"}}},
    },
}

_PRESENTATION_BINARY_RESPONSES = {**_BINARY_RESPONSES, **_typed_errors(503)}

_GOVERNED_OPENAPI_SUFFIXES = (
    "/alignment-access/rotate",
    "/alignment-access",
    "/alignment-sessions",
    "/ngs-result",
    "/ngs-artifacts",
    "/alignment-artifacts",
    "/alignment-session-artifacts",
    "/preview/{kind}",
    "/presentation",
    "/presentation/{kind}",
    "/locus-slices",
    "/locus-slices/{slice_id}/{artifact_sha256}/{kind}",
    "/reads",
    "/sequence-qc-manifest",
    "/manifest",
)


def install_governed_ngs_openapi(app: Any) -> None:
    """Remove FastAPI's generic 422 from the closed governed-route contract."""

    original_openapi = app.openapi

    def governed_openapi() -> dict[str, Any]:
        document = original_openapi()
        for path, path_item in document.get("paths", {}).items():
            if "/jobs/{job_id}/" not in path or not any(marker in path for marker in _GOVERNED_OPENAPI_SUFFIXES):
                continue
            for method in ("get", "head", "post", "delete"):
                operation = path_item.get(method)
                if isinstance(operation, dict):
                    operation.get("responses", {}).pop("422", None)
        return document

    app.openapi = governed_openapi

_CLOSED_ARTIFACT_EXTENSIONS = (
    "fastq.gz", "vcf.gz", "bedgraph", "fasta", "fastq", "json", "html", "csv", "tsv",
    "bam", "bai", "fai", "vcf", "bed", "log", "txt", "gz", "bin", "ab1", "svg", "gbk",
)
_INLINE_ARTIFACT_EXTENSIONS = frozenset({"bam", "bai", "fasta", "fai"})


class _InvalidRange(ValueError):
    pass


class _UnsatisfiableRange(ValueError):
    pass


class OntNgsRouteError(Exception):
    def __init__(
        self, *, status_code: int, code: str, message: str, job_id: str, resource: str,
        headers: dict[str, str] | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.job_id = job_id
        self.resource = resource
        self.headers = headers


def _ngs_error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    job_id: str,
    resource: str,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "schema": "bms.ngs.error.v1",
            "code": code,
            "message": message,
            "job_id": job_id,
            "resource": resource,
            "retryable": code in _RETRYABLE_NGS_CODES,
        },
        headers=headers,
    )


def _artifact_content_disposition(path: Path, metadata: dict, digest: str) -> str:
    raw_kind = str(metadata.get("kind") or "artifact").lower()
    kind = raw_kind if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", raw_kind) else "artifact"
    declared_extension = metadata.get("filename_extension")
    if isinstance(declared_extension, str) and declared_extension in _CLOSED_ARTIFACT_EXTENSIONS:
        extension = declared_extension
    else:
        lower_name = path.name.lower()
        extension = next(
            (candidate for candidate in _CLOSED_ARTIFACT_EXTENSIONS if lower_name.endswith(f".{candidate}")),
            "bin",
        )
    declared_disposition = metadata.get("content_disposition")
    if declared_disposition in {"inline", "attachment"}:
        disposition = str(declared_disposition)
    else:
        disposition = "inline" if extension in _INLINE_ARTIFACT_EXTENSIONS else "attachment"
    return f'{disposition}; filename="{kind}-{digest[:12]}.{extension}"'


async def ont_ngs_route_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, OntNgsRouteError):
        raise exc
    return _ngs_error_response(
        status_code=exc.status_code,
        code=exc.code,
        message=exc.message,
        job_id=exc.job_id,
        resource=exc.resource,
        headers=exc.headers,
    )


async def _require_governed_project_principal(
    request: Request,
    experiment_session: AsyncSession,
    project_id: str,
    job_id: str,
) -> str:
    try:
        actor, roles = _authenticated_principal(request)
        if roles.intersection({"operator", "admin"}):
            return actor
        return await _require_mutation_owner(
            request,
            experiment_session,
            resource_id=project_id,
        )
    except HTTPException as exc:
        raise OntNgsRouteError(
            status_code=403,
            code="NGS_PRINCIPAL_DENIED",
            message="Project operator authority is required.",
            job_id=job_id,
            resource="result",
        ) from exc


async def _require_ngs_job_principal(request: Request, experiment_session: AsyncSession, job: Job) -> str:
    """Authorize the persisted Job/project without rebuilding experiment lineage."""
    try:
        actor, roles = _authenticated_principal(request)
        if roles.intersection({"operator", "admin"}):
            return actor
    except HTTPException as exc:
        raise OntNgsRouteError(status_code=403, code="NGS_PRINCIPAL_DENIED",
                               message="NGS operator authority is required.",
                               job_id=str(job.id), resource="result") from exc
    provenance = job.provenance if isinstance(job.provenance, dict) else {}
    record = provenance.get(PROVENANCE_HIERARCHY_KEY)
    document = record.get("document") if isinstance(record, dict) else None
    project = document.get("project") if isinstance(document, dict) else None
    params = job.params if isinstance(job.params, dict) else {}
    project_id = project.get("id") if isinstance(project, dict) else params.get("global_project_id")
    if not isinstance(project_id, str) or not project_id:
        raise OntNgsRouteError(status_code=403, code="NGS_PRINCIPAL_DENIED",
                               message="Standalone NGS access requires an authenticated operator.",
                               job_id=str(job.id), resource="result")
    return await _require_governed_project_principal(request, experiment_session, project_id, str(job.id))


def _is_canonical_fastq(job: Job) -> bool:
    try:
        return is_ont_fastq_qc_job(job)
    except OntNgsCompletionError as exc:
        raise OntNgsRouteError(
            status_code=409,
            code="NGS_AUTHORITY_CONFLICT",
            message="NGS result validation failed.",
            job_id=str(job.id),
            resource="result",
        ) from exc


LOCAL_DEVELOPMENT_ADMIN_HOSTS = frozenset({"127.0.0.1", "::1"})


async def require_alignment_job(
    job_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    domain_session: AsyncSession = Depends(get_molbio_ngs_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
) -> Job:
    """Authorize the exact Job without validating unrelated result sections."""
    result = await session.execute(select(Job).where(Job.id == job_id))
    job = result.scalar_one_or_none()
    if job is None:
        raise OntNgsRouteError(
            status_code=404,
            code="NGS_RESOURCE_NOT_FOUND",
            message="NGS job not found.",
            job_id=job_id,
            resource="result",
        )
    provenance = job.provenance if isinstance(job.provenance, dict) else {}
    token = alignment_access.request_alignment_token(request, job_id)
    if not alignment_access.capability_matches(
        token,
        provenance.get(alignment_access.PROVENANCE_DIGEST_KEY),
    ):
        raise OntNgsRouteError(
            status_code=403,
            code="NGS_CAPABILITY_DENIED",
            message="Access to this job’s NGS results was denied.",
            job_id=job_id,
            resource="result",
        )
    if _is_canonical_fastq(job):
        await _require_ngs_job_principal(request, experiment_session, job)
    return job


def _http_error(
    exc: service.AlignmentSessionError,
    *,
    job_id: str,
    resource: str,
) -> OntNgsRouteError:
    if isinstance(exc, service.AlignmentPresentationBusy):
        return OntNgsRouteError(
            status_code=503, code="NGS_PRESENTATION_BUSY",
            message="Read preview preparation is busy. Try again shortly.",
            job_id=job_id, resource=resource,
        )
    message = str(exc).lower()
    if "not found" in message:
        return OntNgsRouteError(
            status_code=404,
            code="NGS_RESOURCE_NOT_FOUND",
            message="NGS resource not found.",
            job_id=job_id,
            resource=resource,
        )
    if any(term in message for term in ("digest", "size", "inode", "changed", "integrity")):
        return OntNgsRouteError(
            status_code=409,
            code="NGS_ARTIFACT_INTEGRITY_CONFLICT",
            message="Artifact integrity check failed.",
            job_id=job_id,
            resource="artifact",
        )
    return OntNgsRouteError(
        status_code=409,
        code="NGS_AUTHORITY_CONFLICT",
        message="NGS result validation failed.",
        job_id=job_id,
        resource=resource,
    )


def _job_output_dir(job: Job) -> str | None:
    return getattr(job, "child_output_dir", None) or job.output_dir


@asynccontextmanager
async def _validated_pinned_result_root(job: Job):
    try:
        persisted_root = (
            resolve_persisted_job_result_root(job)
            if isinstance(job, Job)
            else _job_output_dir(job)
        )
        if persisted_root is None:
            raise JobResultRootError("persisted NGS result root is unavailable")
        if not isinstance(job, Job) and not Path(persisted_root).is_dir():
            yield Path(persisted_root)
            return
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(persisted_root, flags)
    except (OSError, JobResultRootError) as exc:
        raise service.AlignmentSessionError("persisted NGS result root is unavailable") from exc
    try:
        if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise service.AlignmentSessionError("persisted result root is not a directory")
        pinned_root = Path(f"/proc/self/fd/{descriptor}")
        yield pinned_root
    finally:
        os.close(descriptor)


def _job_authority(job: Job) -> dict[str, str]:
    params = getattr(job, "params", None)
    params = params if isinstance(params, dict) else {}
    source_reference_sha256 = params.get("reference_sequence_sha256")
    workflow_id = params.get("ont_workflow_id") or params.get("workflow_id")
    input_mode = params.get("ont_input_mode") or params.get("input_mode")
    if not all(isinstance(value, str) and value for value in (source_reference_sha256, workflow_id, input_mode)):
        raise service.AlignmentSessionError("authorized alignment job provenance is required")
    return {
        "source_reference_sha256": str(source_reference_sha256),
        "workflow_id": str(workflow_id),
        "input_mode": str(input_mode),
    }


def _job_manifest_digests(job: Job) -> dict[str, str]:
    provenance = job.provenance if isinstance(job.provenance, dict) else {}
    record = provenance.get("result_integrity") or provenance.get("ont_fastq_qc_reconciliation_v1") or {}
    paths = {"fastq_qc/qc_manifest.json": record.get("sequence_qc_manifest_sha256"),
             "verification/qc_manifest.json": record.get("construct_verification_manifest_sha256") or record.get("verification_manifest_sha256")}
    if is_ont_signal_alignment_job(job):
        paths["qc_manifest.json"] = record.get("sequence_qc_manifest_sha256")
    return {path: digest for path, digest in paths.items() if isinstance(digest, str)}


def _job_session_authority(job: Job) -> dict[str, Any]:
    authority = _job_authority(job)
    provenance = getattr(job, "provenance", None)
    provenance = provenance if isinstance(provenance, dict) else {}
    integrity = provenance.get("result_integrity")
    package_digest = integrity.get("artifact_set_sha256") if isinstance(integrity, dict) else None
    if not isinstance(package_digest, str) or re.fullmatch(r"[0-9a-f]{64}", package_digest) is None:
        reconciliation = provenance.get("ont_fastq_qc_reconciliation_v1")
        if not (
            isinstance(reconciliation, dict)
            and reconciliation.get("schema") == "bms.ont-fastq-qc-reconciliation.v1"
            and reconciliation.get("job_id") == str(job.id)
            and reconciliation.get("workflow_id") == authority["workflow_id"]
            and reconciliation.get("input_mode") == authority["input_mode"]
        ):
            raise service.AlignmentSessionError("persisted package artifact-set authority is required")
        package_digest = reconciliation.get("artifact_set_sha256")
    if not isinstance(package_digest, str) or re.fullmatch(r"[0-9a-f]{64}", package_digest) is None:
        raise service.AlignmentSessionError("persisted package artifact-set authority is required")
    return {**authority, "package_artifact_set_sha256": package_digest, "manifest_digests": _job_manifest_digests(job)}


def _uses_native_artifact_catalog(job: Job) -> bool:
    return (str(getattr(job, "model_id", "") or "").lower() == "nanopore"
            and not _is_canonical_fastq(job) and not is_ont_signal_alignment_job(job))


def _job_package_authority(job: Job) -> dict[str, Any]:
    params = getattr(job, "params", None)
    params = params if isinstance(params, dict) else {}
    provenance = getattr(job, "provenance", None) or {}
    integrity = provenance.get("result_integrity")
    inventory = integrity.get("artifacts") if isinstance(integrity, dict) else None
    if isinstance(inventory, list):
        observed = canonical_ngs_package_authority(inventory)
        if observed["artifact_set_sha256"] != integrity.get("artifact_set_sha256"):
            raise service.AlignmentSessionError("persisted artifact inventory identity disagrees")
    # Native publication already belongs to this persisted Job/root. Clone,
    # methylation and pooled outputs do not require unrelated FASTQ-QC metadata.
    # If an inventory was published, retain its identities rather than resealing.
    if _uses_native_artifact_catalog(job):
        input_mode = params.get("ont_input_mode") or params.get("input_mode")
        source_key = {"fastq": "fastq_path", "bam": "bam_path", "pod5": "pod5_dir"}.get(input_mode or "")
        return {"native_outputs": True, "published_artifacts": inventory,
                "source_input_path": params.get(source_key, "") if source_key else ""}
    authority = _job_authority(job)
    source_key = {"fastq": "fastq_path", "bam": "bam_path", "pod5": "pod5_dir"}.get(authority["input_mode"])
    source_path = params.get(source_key) if source_key is not None else None
    if not isinstance(source_path, str) or not source_path.strip():
        raise service.AlignmentSessionError("authorized source input path is required")
    return {**authority, "source_input_path": source_path, "published_artifacts": inventory,
            "include_native_outputs": True}





def _require_local_development_browser(request: Request, job_id: str) -> None:
    client_host = request.client.host if request.client is not None else None
    secure_transport = alignment_access.secure_alignment_transport(request)
    if (
        not secure_transport
        and (client_host not in LOCAL_DEVELOPMENT_ADMIN_HOSTS or os.environ.get("BMS_RUNTIME_MODE") != "dev")
    ):
        raise OntNgsRouteError(
            status_code=403, code="NGS_ROTATION_ORIGIN_DENIED",
            message="Results can only be opened from the BMS web page on this computer or its Tailnet address.",
            job_id=job_id, resource="rotation",
        )
    configured = urlsplit(os.environ.get("BMS_FRONTEND_HEALTH_URL", ""))
    supplied = urlsplit(request.headers.get("origin", ""))
    external = urlsplit(str(request.base_url))
    supplied_origin = (supplied.scheme, supplied.netloc)
    configured_origin = (configured.scheme, configured.netloc)
    external_origin = (external.scheme, external.netloc)
    tailnet_user = request.headers.get("tailscale-user-login", "").strip()
    selected_tailnet_origin = (
        secure_transport
        and supplied.scheme == "https"
        and bool(supplied.hostname)
        and supplied.hostname.rstrip(".").casefold().endswith(".ts.net")
        and bool(tailnet_user)
    )
    allowed_origins = {
        configured_origin,
        external_origin if secure_transport else configured_origin,
    }
    if selected_tailnet_origin:
        allowed_origins.add(supplied_origin)
    if (
        request.headers.get("sec-fetch-site", "").lower() != "same-origin"
        or configured.scheme not in {"http", "https"}
        or not configured.netloc
        or supplied_origin not in allowed_origins
    ):
        raise OntNgsRouteError(
            status_code=403, code="NGS_ROTATION_ORIGIN_DENIED",
            message="Open these results from the BMS web page itself, not from another site or port.",
            job_id=job_id, resource="rotation",
        )


@router.post(
    "/jobs/{job_id}/alignment-access/rotate",
    response_model=OntNgsRotationSuccessV1,
    responses=_STANDARD_GOVERNED_ERRORS,
)
async def rotate_alignment_access(
    job_id: str,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    domain_session: AsyncSession = Depends(get_molbio_ngs_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    _require_local_development_browser(request, job_id)
    result = await session.execute(select(Job).where(Job.id == job_id))
    job = result.scalar_one_or_none()
    if job is None:
        raise OntNgsRouteError(
            status_code=404, code="NGS_RESOURCE_NOT_FOUND", message="NGS job not found.",
            job_id=job_id, resource="rotation",
        )
    if job.model_id != "nanopore" or job.status != "completed":
        raise OntNgsRouteError(
            status_code=409, code="NGS_ROTATION_INELIGIBLE",
            message="Capability rotation requires a completed Nanopore Job.",
            job_id=job_id, resource="rotation",
        )
    await _require_ngs_job_principal(request, experiment_session, job)
    previous = job.provenance if isinstance(job.provenance, dict) else {}
    previous_digest = previous.get(alignment_access.PROVENANCE_DIGEST_KEY)
    revoked_authority = (
        previous_digest is None
        and previous.get("alignment_access_revoked") is True
        and previous.get(alignment_access.PROVENANCE_SCHEME_KEY) == alignment_access.SCHEME
    )
    if not isinstance(previous_digest, str) and not revoked_authority:
        raise OntNgsRouteError(
            status_code=409, code="NGS_AUTHORITY_CONFLICT",
            message="Persisted alignment capability authority is missing.",
            job_id=job_id, resource="rotation",
        )
    previous_rotation_count = previous.get("alignment_access_rotation_count", 0)
    if isinstance(previous_rotation_count, bool) or not isinstance(previous_rotation_count, int) or previous_rotation_count < 0:
        raise OntNgsRouteError(
            status_code=409, code="NGS_AUTHORITY_CONFLICT",
            message="Persisted alignment capability authority is malformed.",
            job_id=job_id, resource="rotation",
        )
    token, token_digest = alignment_access.issue_alignment_access_token()
    rotation_count = previous_rotation_count + 1
    updated = {
        **previous,
        alignment_access.PROVENANCE_DIGEST_KEY: token_digest,
        alignment_access.PROVENANCE_SCHEME_KEY: alignment_access.SCHEME,
        "alignment_access_rotation_count": rotation_count,
    }
    updated.pop("alignment_access_revoked", None)
    changed = await alignment_access.rotate_alignment_authority_cas(
        session,
        job_id=job_id,
        previous=previous,
        updated=updated,
    )
    if not changed:
        await session.rollback()
        raise OntNgsRouteError(
            status_code=409, code="NGS_CAPABILITY_ROTATION_CONFLICT",
            message="The job changed during this request.",
            job_id=job_id, resource="rotation",
        )
    await session.commit()
    alignment_access.set_alignment_access_cookie(job_id, token, response, request)
    return {
        "schema": "bms.ngs.rotation-success.v1",
        "job_id": job_id,
        "rotated": True,
        "scheme": alignment_access.SCHEME,
        "rotation_count": rotation_count,
        "expires_at": datetime.now(timezone.utc) + timedelta(minutes=30),
    }


@router.delete(
    "/jobs/{job_id}/alignment-access",
    response_model=OntNgsCapabilityRevocationSuccessV1,
    responses=_STANDARD_GOVERNED_ERRORS,
)
async def revoke_alignment_access(
    job_id: str,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    domain_session: AsyncSession = Depends(get_molbio_ngs_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    _require_local_development_browser(request, job_id)
    result = await session.execute(select(Job).where(Job.id == job_id))
    job = result.scalar_one_or_none()
    if job is None:
        raise OntNgsRouteError(
            status_code=404, code="NGS_RESOURCE_NOT_FOUND", message="NGS job not found.",
            job_id=job_id, resource="rotation",
        )
    await _require_ngs_job_principal(request, experiment_session, job)
    previous = job.provenance if isinstance(job.provenance, dict) else {}
    token = alignment_access.request_alignment_token(request, job_id)
    previous_digest = previous.get(alignment_access.PROVENANCE_DIGEST_KEY)
    if token is not None and not alignment_access.capability_matches(
        token, previous_digest if isinstance(previous_digest, str) else None,
    ):
        alignment_access.expire_alignment_access_cookie(job_id, response, request)
        raise OntNgsRouteError(
            status_code=403, code="NGS_CAPABILITY_DENIED", message="Alignment capability access was denied.",
            job_id=job_id, resource="rotation",
            headers={"Set-Cookie": alignment_access.alignment_access_cookie_expiration_header(job_id, request)},
        )
    updated = dict(previous)
    updated.pop(alignment_access.PROVENANCE_DIGEST_KEY, None)
    updated[alignment_access.PROVENANCE_SCHEME_KEY] = alignment_access.SCHEME
    updated["alignment_access_revoked"] = True
    changed = await alignment_access.rotate_alignment_authority_cas(
        session, job_id=job_id, previous=previous, updated=updated,
    )
    if not changed:
        await session.rollback()
        current_result = await session.execute(
            select(Job).where(Job.id == job_id).execution_options(populate_existing=True)
        )
        current = current_result.scalar_one_or_none()
        current_provenance = current.provenance if current is not None and isinstance(current.provenance, dict) else {}
        current_digest = current_provenance.get(alignment_access.PROVENANCE_DIGEST_KEY)
        if isinstance(current_digest, str):
            raise OntNgsRouteError(
                status_code=409, code="NGS_CAPABILITY_ROTATION_CONFLICT",
                message="The job changed during this request.",
                job_id=job_id, resource="rotation",
            )
        if (
            current_provenance.get("alignment_access_revoked") is not True
            or current_provenance.get(alignment_access.PROVENANCE_SCHEME_KEY) != alignment_access.SCHEME
        ):
            raise OntNgsRouteError(
                status_code=409, code="NGS_CAPABILITY_ROTATION_CONFLICT",
                message="Alignment capability revocation was not persisted.",
                job_id=job_id, resource="rotation",
            )
    else:
        await session.commit()
    alignment_access.expire_alignment_access_cookie(job_id, response, request)
    return {
        "schema": "bms.ngs.capability-revocation-success.v1",
        "job_id": job_id,
        "revoked": True,
        "scheme": alignment_access.SCHEME,
    }


def _parse_range(value: str, size: int) -> tuple[int, int]:
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", value)
    if match is None or "," in value:
        raise _InvalidRange("range syntax is invalid")
    start_raw, end_raw = match.groups()
    if not start_raw and not end_raw:
        raise _InvalidRange("range bounds are empty")
    if any(len(raw) > 19 or (raw and int(raw) > 2**63 - 1) for raw in (start_raw, end_raw)):
        raise _InvalidRange("range bound overflows")
    if not start_raw:
        suffix = int(end_raw)
        if suffix == 0:
            raise _InvalidRange("range suffix is zero")
        if size == 0:
            raise _UnsatisfiableRange("empty artifact has no satisfiable range")
        return max(0, size - suffix), size - 1
    start = int(start_raw)
    if size == 0 or start >= size:
        raise _UnsatisfiableRange("range starts beyond the artifact")
    end = size - 1 if not end_raw else int(end_raw)
    if end < start:
        raise _InvalidRange("range is reversed")
    return start, min(end, size - 1)


def _iter_range(
    snapshot: BinaryIO,
    start: int,
    end: int,
    chunk_size: int = 1024 * 1024,
) -> Iterator[bytes]:
    remaining = end - start + 1
    try:
        snapshot.seek(start)
        while remaining:
            chunk = snapshot.read(min(chunk_size, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        snapshot.close()


class _ArtifactStreamingResponse(StreamingResponse):
    """Close the pinned artifact even when disconnect precedes iteration."""

    def __init__(self, snapshot: BinaryIO, *args, **kwargs):
        self._snapshot = snapshot
        super().__init__(*args, **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._snapshot.close()


async def _serve_artifact(
    path: Path,
    metadata: dict,
    request: Request,
    *,
    job_id: str,
) -> Response:
    size = int(metadata["size_bytes"])
    digest = str(metadata["sha256"])
    etag = f'"sha256:{digest}"'
    base_headers = {
        "Accept-Ranges": "bytes",
        "ETag": etag,
        "Cache-Control": "private, no-cache, must-revalidate",
        "X-Content-Type-Options": "nosniff",
        "Content-Type": str(metadata["mime_type"]),
        "Content-Disposition": _artifact_content_disposition(path, metadata, digest),
    }
    if metadata.get("mime_type") == "text/html":
        base_headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    if request.headers.get("if-none-match") == etag:
        try:
            await run_in_threadpool(
                service.verify_current_artifact_bytes,
                path,
                expected_size=size,
                expected_sha256=digest,
            )
        except service.AlignmentSessionError:
            return _ngs_error_response(
                status_code=409,
                code="NGS_ARTIFACT_INTEGRITY_CONFLICT",
                message="Artifact integrity check failed.",
                job_id=job_id,
                resource="artifact",
            )
        return Response(status_code=304, headers=base_headers)

    start, end = 0, max(0, size - 1)
    status_code = 200
    range_header = request.headers.get("range") if request.method != "HEAD" else None
    parsed_range: tuple[int, int] | None = None
    if range_header is not None:
        try:
            parsed_range = _parse_range(range_header, size)
        except _InvalidRange:
            return _ngs_error_response(
                status_code=400,
                code="NGS_RANGE_INVALID",
                message="The requested byte range is invalid.",
                job_id=job_id,
                resource="range",
            )
        except _UnsatisfiableRange:
            return _ngs_error_response(
                status_code=416,
                code="NGS_RANGE_UNSATISFIABLE",
                message="The requested byte range is outside the artifact.",
                job_id=job_id,
                resource="range",
                headers={
                    "Accept-Ranges": "bytes",
                    "ETag": etag,
                    "Content-Range": f"bytes */{size}",
                },
            )
        if_range = request.headers.get("if-range")
        if if_range is None or if_range == etag:
            start, end = parsed_range
            status_code = 206

    headers = dict(base_headers)
    if status_code == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        headers["Content-Length"] = str(end - start + 1)
    else:
        headers["Content-Length"] = str(size)

    try:
        snapshot = await run_in_threadpool(
            service.open_verified_artifact_snapshot,
            path,
            expected_size=size,
            expected_sha256=digest,
            # Only called after the existing job-scoped artifact authorization.
            # Historical writable leaves still take the private snapshot path.
            retained=True,
        )
    except service.AlignmentSessionError:
        return _ngs_error_response(
            status_code=409,
            code="NGS_ARTIFACT_INTEGRITY_CONFLICT",
            message="Artifact integrity check failed.",
            job_id=job_id,
            resource="artifact",
        )
    if request.method == "HEAD":
        snapshot.close()
        return Response(status_code=200, headers=headers)
    return _ArtifactStreamingResponse(
        snapshot,
        _iter_range(snapshot, start, end),
        status_code=status_code,
        headers=headers,
        media_type=str(metadata["mime_type"]),
    )


@router.get(
    "/jobs/{job_id}/alignment-sessions",
    response_model=OntAlignmentSessionListV1,
    responses=_STANDARD_GOVERNED_ERRORS,
)
async def list_alignment_sessions(
    job_id: str,
    authorized_job: Job = Depends(require_alignment_job),
):
    try:
        try:
            authority = _job_session_authority(authorized_job)
        except service.AlignmentSessionError:
            if not _uses_native_artifact_catalog(authorized_job):
                raise
            # Native publication need not have an ordinary verification session.
            # Preserve one when present; otherwise the catalog's co-published
            # IGV references remain available without invented QC evidence.
            return {"schema": "bms.ngs.alignment-session-list.v1", "job_id": job_id, "sessions": []}
        async with _validated_pinned_result_root(authorized_job) as pinned_root:
            sessions = await run_in_threadpool(
                service.build_alignment_sessions,
                job_id,
                **authority,
                job_output_dir=pinned_root,
                pinned_root_descriptor=True,
            )
        return {
            "schema": "bms.ngs.alignment-session-list.v1",
            "job_id": job_id,
            "sessions": sessions,
        }
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc


def find_canonical_fastq_manifest(result_root: Path) -> Path:
    """Resolve the canonical manifest below an already pinned result root."""
    return _find_canonical_fastq_manifest(result_root, pinned_root_descriptor=True)


@router.get("/jobs/{job_id}/sequence-qc-manifest", responses=_STANDARD_GOVERNED_ERRORS)
async def get_job_scoped_sequence_qc_manifest(
    job_id: str,
    authorized_job: Job = Depends(require_alignment_job),
):
    try:
        async with _validated_pinned_result_root(authorized_job) as result_root:
            manifest_path = (
                find_canonical_fastq_manifest(result_root)
                if _is_canonical_fastq(authorized_job)
                else find_generic_manifest_in_result_root(result_root)
            )
            _manifest_document, manifest_bytes, _manifest_digest, _manifest_size = service._read_bounded_json_nofollow(
                manifest_path,
                label="job-scoped sequence-QC manifest",
            )
            authority = _job_authority(authorized_job)
            return load_sequence_qc_manifest(
                manifest_path,
                raw_bytes=manifest_bytes,
                expected_job_id=job_id,
                expected_workflow_id=authority["workflow_id"],
                expected_input_mode=authority["input_mode"],
                expected_analysis_status="completed",
            )
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc
    except (JobResultRootError, SequenceQcManifestError) as exc:
        raise _http_error(
            service.AlignmentSessionError(str(exc)), job_id=job_id, resource="manifest"
        ) from exc


@router.get(
    "/jobs/{job_id}/ngs-result",
    response_model=OntFastqQcResultV1,
    responses=_STANDARD_GOVERNED_ERRORS,
)
async def get_job_scoped_ngs_result(
    job_id: str,
    request: Request,
    authorized_job: Job = Depends(require_alignment_job),
    variant_offset: int = Query(default=0, ge=0),
    artifact_offset: int = Query(default=0, ge=0),
    page_size: int = Query(default=64, ge=0, le=256, description="Rows per collection; zero returns the scientific summary independently."),
    collection: Literal["all", "variants", "artifacts"] = Query(default="all"),
):
    try:
        return await build_ont_fastq_qc_result(authorized_job, variant_offset=variant_offset, artifact_offset=artifact_offset, page_size=page_size, collection=collection)
    except (JobResultRootError, SequenceQcManifestError, OntNgsResultError, service.AlignmentSessionError) as exc:
        raise _http_error(
            service.AlignmentSessionError(str(exc)), job_id=job_id, resource="result"
        ) from exc


@router.get(
    "/jobs/{job_id}/alignment-sessions/{session_id}",
    response_model=OntAlignmentSessionDetailV1,
    responses=_STANDARD_GOVERNED_ERRORS,
)
async def get_alignment_session(
    job_id: str,
    session_id: str,
    authorized_job: Job = Depends(require_alignment_job),
):
    try:
        async with _validated_pinned_result_root(authorized_job) as pinned_root:
            session = await run_in_threadpool(
                service.resolve_alignment_session,
                job_id,
                session_id,
                **_job_session_authority(authorized_job),
                job_output_dir=pinned_root,
                pinned_root_descriptor=True,
            )
        return {
            "schema": "bms.ngs.alignment-session-detail.v1",
            "job_id": job_id,
            "session": session,
        }
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc


@router.get("/jobs/{job_id}/ngs-artifacts", responses=_STANDARD_GOVERNED_ERRORS)
async def list_ngs_package_artifacts(
    job_id: str,
    authorized_job: Job = Depends(require_alignment_job),
):
    try:
        async with _validated_pinned_result_root(authorized_job) as pinned_root:
            artifacts = await run_in_threadpool(
                service.build_ngs_package_artifacts,
                job_id,
                **_job_package_authority(authorized_job),
                job_output_dir=pinned_root,
                pinned_root_descriptor=True,
            )
        return {
            "job_id": job_id,
            "artifacts": [
                {**{key: value for key, value in artifact.items() if key != "relative_path" and not key.startswith("_")},
                 **({"filename": artifact.get("filename") or Path(str(artifact["relative_path"])).name}
                    if artifact.get("filename") or artifact.get("relative_path") else {})}
                for artifact in artifacts
            ],
            "igv": service.native_igv_references(artifacts),
        }
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc


async def _plasmid_summary_catalog(job_id: str, authorized_job: Job, pinned_root: Path) -> list[dict[str, Any]]:
    return await run_in_threadpool(
        service.build_ngs_package_artifacts, job_id, **_job_package_authority(authorized_job),
        job_output_dir=pinned_root, pinned_root_descriptor=True,
    )


async def _plasmid_summary_path(job_id: str, authorized_job: Job, pinned_root: Path, artifact_id: str) -> Path:
    path, _metadata = await run_in_threadpool(
        service.resolve_ngs_package_artifact, job_id, artifact_id,
        **_job_package_authority(authorized_job), job_output_dir=pinned_root, pinned_root_descriptor=True,
    )
    return Path(path)


@router.get("/jobs/{job_id}/ngs-plasmid-summary", responses=_STANDARD_GOVERNED_ERRORS)
async def get_ngs_plasmid_summary(
    job_id: str,
    authorized_job: Job = Depends(require_alignment_job),
):
    """The workflow's own plasmid summary and the published files that make up the result."""
    import json
    from services import ont_plasmid_summary as plasmid_summary
    try:
        async with _validated_pinned_result_root(authorized_job) as pinned_root:
            artifacts = await _plasmid_summary_catalog(job_id, authorized_job, pinned_root)
            chosen = plasmid_summary.select_summary_artifact(artifacts)
            if chosen is None:
                raise OntNgsRouteError(status_code=404, code="NGS_RESOURCE_NOT_FOUND",
                                       message="This job published no plasmid summary.", job_id=job_id, resource="artifact")
            path = await _plasmid_summary_path(job_id, authorized_job, pinned_root, chosen["artifact_id"])
            document = await run_in_threadpool(lambda: json.loads(path.read_text(encoding="utf-8")))
            files = plasmid_summary.select_summary_files(artifacts)
            host_item = plasmid_summary.select_host_composition_artifact(artifacts)
            host_composition = None
            if host_item is not None:
                host_path = await _plasmid_summary_path(job_id, authorized_job, pinned_root, host_item["artifact_id"])
                host_composition = await run_in_threadpool(lambda: json.loads(host_path.read_text(encoding="utf-8")))
        inside, left_out = plasmid_summary.plan_zip(files)
        public = lambda item: {key: item[key] for key in ("key", "label", "format", "url", "size_bytes", "filename")}
        return {
            "schema": "bms.ngs.plasmid-summary-response.v1", "job_id": job_id, "summary": document,
            "host_composition": host_composition,
            "files": [public(item) for item in files],
            "download_all": {"url": f"/api/jobs/{job_id}/ngs-plasmid-summary/download-all",
                             "included": [item["key"] for item in inside],
                             "left_out": [item["key"] for item in left_out]},
        }
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc
    except (OSError, ValueError) as exc:
        raise OntNgsRouteError(status_code=409, code="NGS_AUTHORITY_CONFLICT", message="The plasmid summary could not be read.",
                               job_id=job_id, resource="artifact") from exc


@router.get("/jobs/{job_id}/ngs-plasmid-summary/download-all", responses=_BINARY_RESPONSES)
async def download_ngs_plasmid_result(
    job_id: str,
    authorized_job: Job = Depends(require_alignment_job),
):
    """Every file of the plasmid result as one zip."""
    import tempfile
    from starlette.background import BackgroundTask
    from services import ont_plasmid_summary as plasmid_summary
    handle = tempfile.NamedTemporaryFile(prefix="bms-plasmid-result-", suffix=".zip", delete=False)
    handle.close()
    archive = Path(handle.name)
    try:
        async with _validated_pinned_result_root(authorized_job) as pinned_root:
            artifacts = await _plasmid_summary_catalog(job_id, authorized_job, pinned_root)
            files = plasmid_summary.select_summary_files(artifacts)
            if not files:
                raise OntNgsRouteError(status_code=404, code="NGS_RESOURCE_NOT_FOUND",
                                       message="This job published no plasmid result files.", job_id=job_id, resource="artifact")
            inside, left_out = plasmid_summary.plan_zip(files)
            members = [(item["filename"], await _plasmid_summary_path(job_id, authorized_job, pinned_root, item["artifact_id"]))
                       for item in inside]
            sample = re.sub(r"[^A-Za-z0-9._-]", "_", str(getattr(authorized_job, "name", "") or job_id))[:80] or "plasmid_result"
            await run_in_threadpool(plasmid_summary.write_zip, archive, members, left_out, sample)
    except BaseException as exc:
        archive.unlink(missing_ok=True)
        if isinstance(exc, service.AlignmentSessionError):
            raise _http_error(exc, job_id=job_id, resource="artifact") from exc
        raise

    def chunks() -> Iterator[bytes]:
        with archive.open("rb") as stream:
            while block := stream.read(1024 * 1024):
                yield block
    return StreamingResponse(
        chunks(), media_type="application/zip", background=BackgroundTask(archive.unlink, missing_ok=True),
        headers={"Content-Disposition": f'attachment; filename="{sample}_plasmid_result.zip"',
                 "Content-Length": str(archive.stat().st_size), "Cache-Control": "private, no-store"},
    )


@router.get("/jobs/{job_id}/ngs-read-report", responses=_STANDARD_GOVERNED_ERRORS)
async def get_ngs_read_report(
    job_id: str,
    authorized_job: Job = Depends(require_alignment_job),
    poly_a_tsv: bool = Query(False),
):
    """Yield, length, quality, mapping and modification summary from the job's reads BAM."""
    from services.ont_read_report import (
        OntReadReportError,
        load_or_build_read_report,
        poly_a_tsv_text,
        select_reads_bam,
    )

    try:
        async with _validated_pinned_result_root(authorized_job) as pinned_root:
            artifacts = await run_in_threadpool(
                service.build_ngs_package_artifacts,
                job_id,
                **_job_package_authority(authorized_job),
                job_output_dir=pinned_root,
                pinned_root_descriptor=True,
            )
            chosen = select_reads_bam(artifacts)
            if chosen is None or not chosen.get("artifact_id"):
                raise OntNgsRouteError(status_code=404, code="NGS_RESOURCE_NOT_FOUND",
                                       message="This job published no reads BAM.", job_id=job_id, resource="artifact")
            path, metadata = await run_in_threadpool(
                service.resolve_ngs_package_artifact,
                job_id,
                chosen["artifact_id"],
                **_job_package_authority(authorized_job),
                job_output_dir=pinned_root,
                pinned_root_descriptor=True,
            )
            public = {**metadata, "filename": chosen.get("filename") or Path(str(chosen.get("relative_path") or "")).name,
                      "url": chosen.get("url")}
            if poly_a_tsv:
                text = await run_in_threadpool(poly_a_tsv_text, Path(path))
                return Response(content=text, media_type="text/tab-separated-values",
                                headers={"Content-Disposition": 'attachment; filename="poly_a_tail_lengths.tsv"'})
            molecule = (authorized_job.params or {}).get("ont_molecule_type") if isinstance(authorized_job.params, dict) else None
            bam_path = Path(path)
            precomputed_candidates: list[Path] = []
            if metadata.get("owner_scope") != "managed_input_snapshot":
                precomputed_candidates.append(bam_path.parent / "read_report.json")
            chosen_rel = str(chosen.get("relative_path") or "")
            chosen_dir = Path(chosen_rel).parent.as_posix() if chosen_rel else ""
            for item in artifacts:
                if item.get("state") != "present":
                    continue
                rel = str(item.get("relative_path") or "")
                fname = str(item.get("filename") or Path(rel).name)
                if fname != "read_report.json" or not rel:
                    continue
                rel_path = Path(rel)
                if rel_path.is_absolute() or any(part in {"", ".", ".."} for part in rel_path.parts):
                    continue
                candidate = pinned_root / rel_path
                if chosen_dir and rel_path.parent.as_posix() == chosen_dir:
                    precomputed_candidates.insert(0, candidate)
                else:
                    precomputed_candidates.append(candidate)
            for subdir in ("align", "basecall"):
                precomputed_candidates.append(pinned_root / subdir / "read_report.json")
            report = await run_in_threadpool(
                load_or_build_read_report,
                bam_path,
                artifact=public,
                molecule_type=str(molecule) if molecule else None,
                precomputed_paths=precomputed_candidates,
            )
            # The quick squiggle reads this run's own POD5; say whether it can before the page offers it.
            report["quick_squiggle"] = quick_squiggle_availability(authorized_job, artifacts)
            return report
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc
    except OntReadReportError as exc:
        raise OntNgsRouteError(status_code=409, code="NGS_AUTHORITY_CONFLICT", message=str(exc),
                               job_id=job_id, resource="artifact") from exc


def _job_pod5_input(authorized_job: Job) -> tuple[Path | None, str | None]:
    """This run's own POD5 input, or why it cannot be read."""
    from paths import get_allowed_roots
    params = authorized_job.params if isinstance(authorized_job.params, dict) else {}
    raw_pod5 = params.get("pod5_dir")
    if not isinstance(raw_pod5, str) or not raw_pod5.strip():
        return None, "This run did not start from POD5, so it has no raw signal."
    pod5_dir = Path(raw_pod5).resolve()
    roots = [Path(root).resolve() for root in get_allowed_roots().values()]
    if not pod5_dir.exists() or not any(pod5_dir == root or root in pod5_dir.parents for root in roots):
        return None, "This run's POD5 input is no longer available."
    return pod5_dir, None


def quick_squiggle_availability(authorized_job: Job, artifacts: list[dict[str, Any]]) -> dict[str, Any]:
    """Whether the quick squiggle has both things it reads: the run's POD5 and its basecall BAM."""
    _pod5_dir, reason = _job_pod5_input(authorized_job)
    if reason is None and not any(item.get("state") == "present" and str(item.get("relative_path") or "") == "basecall/calls.bam"
                                  for item in artifacts):
        reason = "This run published no basecall BAM."
    return {"available": reason is None, "reason": reason}


async def _job_basecall_bam_and_pod5(job_id: str, authorized_job: Job, pinned_root: Path, *,
                                     expected_calls_sha256: str | None = None) -> tuple[Path, Path]:
    """Move-tagged basecall BAM and the job's own POD5 input, both job-owned."""
    pod5_dir, reason = _job_pod5_input(authorized_job)
    if pod5_dir is None:
        raise OntNgsRouteError(status_code=404, code="NGS_RESOURCE_NOT_FOUND", message=str(reason),
                               job_id=job_id, resource="artifact")
    artifacts = await run_in_threadpool(
        service.build_ngs_package_artifacts, authorized_job.id, **_job_package_authority(authorized_job),
        job_output_dir=pinned_root, pinned_root_descriptor=True,
    )
    calls = next((item for item in artifacts if item.get("state") == "present"
                  and str(item.get("relative_path") or "") == "basecall/calls.bam"), None)
    if calls is None:
        raise OntNgsRouteError(status_code=404, code="NGS_RESOURCE_NOT_FOUND",
                               message="This run published no basecall BAM.", job_id=job_id, resource="artifact")
    path, _metadata = await run_in_threadpool(
        service.resolve_ngs_package_artifact, authorized_job.id, calls["artifact_id"],
        **_job_package_authority(authorized_job), job_output_dir=pinned_root, pinned_root_descriptor=True,
    )
    if expected_calls_sha256 is not None and _metadata.get("sha256") != expected_calls_sha256:
        raise service.AlignmentSessionError("barcode source calls digest mismatch")
    return Path(path), pod5_dir


def _child_barcode_bam(child: Job, source: Job, pinned_root: Path) -> tuple[Path, str]:
    """Resolve the child's server-selected unit, never a path supplied by a viewer."""
    from services.ont_barcode_units import load_barcode_unit

    params = child.params
    binding = params.get("barcode_mapping_binding")
    terminal = (source.provenance or {}).get("ont_dorado_terminal_products")
    products = terminal.get("products") if isinstance(terminal, dict) else None
    anchor = products.get("demux_manifest") if isinstance(products, dict) else None
    if (not isinstance(binding, dict) or binding.get("binding_source") != "server_authorized_completed_dorado_demux"
            or binding.get("unit_id") != params.get("source_barcode_unit")
            or not isinstance(anchor, dict) or not isinstance(anchor.get("sha256"), str)
            or anchor["sha256"] != params.get("source_barcode_manifest_sha256")):
        raise service.AlignmentSessionError("barcode child source binding disagrees")
    root = pinned_root.resolve(strict=True)
    try:
        unit = load_barcode_unit(root / "demux/demux_manifest.json", root, params["source_barcode_unit"],
                                 expected_manifest_sha256=anchor["sha256"])
    except (OSError, ValueError, KeyError) as exc:
        raise service.AlignmentSessionError("barcode unit validation failed") from exc
    if (unit["bam_sha256"] != binding.get("source_bam_sha256") or unit["bam_sha256"] != params.get("bam_source_sha256")
            or unit["unit_manifest_sha256"] != binding.get("source_unit_manifest_sha256")
            or unit["unit_manifest_sha256"] != params.get("source_barcode_unit_manifest_sha256")
            or unit["source_calls_sha256"] != params.get("source_barcode_source_calls_sha256")
            or unit["bam_path"] != params.get("bam_path")):
        raise service.AlignmentSessionError("barcode child input identity disagrees")
    return pinned_root / Path(unit["bam_path"]).relative_to(root), unit["source_calls_sha256"]


@asynccontextmanager
async def _squiggle_inputs(child: Job, db: AsyncSession):
    params = child.params or {}
    barcode = "source_barcode_unit" in params or "barcode_mapping_binding" in params
    source = child
    if barcode:
        source_id = params.get("source_ont_job_id")
        if not source_id or source_id != (child.provenance or {}).get("source_stage_job_id"):
            raise service.AlignmentSessionError("barcode source job binding disagrees")
        source = await db.get(Job, source_id)
        if not source or source.model_id != "nanopore" or source.mode != "basecall_dna" or source.status != "completed":
            raise service.AlignmentSessionError("barcode source basecall unavailable")
    async with _validated_pinned_result_root(source) as root:
        membership, digest = None, None
        if barcode:
            membership, digest = await run_in_threadpool(_child_barcode_bam, child, source, root)
        calls, pod5 = await _job_basecall_bam_and_pod5(child.id, source, root, expected_calls_sha256=digest)
        yield calls, pod5, membership, (source.params or {}).get("ont_molecule_type")


@router.get("/jobs/{job_id}/ngs-squiggle/reads", responses=_STANDARD_GOVERNED_ERRORS)
async def list_ngs_squiggle_reads(
    job_id: str,
    limit: int = Query(50, ge=1, le=200),
    authorized_job: Job = Depends(require_alignment_job),
    db: AsyncSession = Depends(get_session),
):
    """Reads in this run that can be drawn as squiggles, longest first."""
    from services.ont_read_report import OntReadReportError
    from services.ont_read_squiggle import list_reads

    try:
        async with _squiggle_inputs(authorized_job, db) as (bam, _pod5, membership, _molecule):
            return await run_in_threadpool(list_reads, bam, limit=limit, membership_bam=membership)
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc
    except OntReadReportError as exc:
        raise OntNgsRouteError(status_code=409, code="NGS_AUTHORITY_CONFLICT", message=str(exc),
                               job_id=job_id, resource="artifact") from exc


@router.get("/jobs/{job_id}/ngs-squiggle/reads/{read_id}", responses=_STANDARD_GOVERNED_ERRORS)
async def get_ngs_read_squiggle(
    job_id: str,
    read_id: str,
    start_base: int = Query(0, ge=0),
    bases: int = Query(200, ge=10, le=400),
    authorized_job: Job = Depends(require_alignment_job),
    db: AsyncSession = Depends(get_session),
):
    """Signal (pA) segmented per called base, with per-base modification probabilities."""
    from services.ont_read_report import OntReadReportError
    from services.ont_read_squiggle import BarcodeReadNotFound, read_squiggle

    try:
        async with _squiggle_inputs(authorized_job, db) as (bam, pod5_dir, membership, molecule):
            return await run_in_threadpool(read_squiggle, bam, pod5_dir, read_id, start_base=start_base, bases=bases,
                                           molecule_type=str(molecule) if molecule else None, membership_bam=membership)
    except BarcodeReadNotFound as exc:
        raise OntNgsRouteError(status_code=404, code="NGS_RESOURCE_NOT_FOUND", message=str(exc),
                               job_id=job_id, resource="read") from exc
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="read") from exc
    except OntReadReportError as exc:
        raise OntNgsRouteError(status_code=409, code="NGS_AUTHORITY_CONFLICT", message=str(exc),
                               job_id=job_id, resource="read") from exc


@router.get("/jobs/{job_id}/ngs-artifacts/{artifact_id}", responses=_BINARY_RESPONSES)
@router.head("/jobs/{job_id}/ngs-artifacts/{artifact_id}", responses=_BINARY_RESPONSES)
async def get_ngs_package_artifact(
    job_id: str,
    artifact_id: str,
    request: Request,
    authorized_job: Job = Depends(require_alignment_job),
):
    try:
        async with _validated_pinned_result_root(authorized_job) as pinned_root:
            path, metadata = await run_in_threadpool(
                service.resolve_ngs_package_artifact,
                job_id,
                artifact_id,
                **_job_package_authority(authorized_job),
                job_output_dir=pinned_root,
                pinned_root_descriptor=True,
            )
            return await _serve_artifact(path, metadata, request, job_id=job_id)
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc


@router.get("/jobs/{job_id}/alignment-artifacts/{artifact_id}", responses=_BINARY_RESPONSES)
@router.head("/jobs/{job_id}/alignment-artifacts/{artifact_id}", responses=_BINARY_RESPONSES)
async def get_alignment_artifact(
    job_id: str,
    artifact_id: str,
    request: Request,
    authorized_job: Job = Depends(require_alignment_job),
):
    try:
        async with _validated_pinned_result_root(authorized_job) as pinned_root:
            path, metadata = await run_in_threadpool(
                service._resolve_internal_artifact,
                job_id,
                artifact_id,
                **_job_authority(authorized_job),
                manifest_digests=_job_manifest_digests(authorized_job),
                job_output_dir=pinned_root,
                pinned_root_descriptor=True,
            )
            return await _serve_artifact(path, metadata, request, job_id=job_id)
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc


@router.get("/jobs/{job_id}/alignment-session-artifacts/{mode}/{role}/{sha256}", responses=_BINARY_RESPONSES)
@router.head("/jobs/{job_id}/alignment-session-artifacts/{mode}/{role}/{sha256}", responses=_BINARY_RESPONSES)
async def get_alignment_session_artifact(
    job_id: str,
    mode: str,
    role: str,
    sha256: str,
    request: Request,
    authorized_job: Job = Depends(require_alignment_job),
):
    try:
        async with _validated_pinned_result_root(authorized_job) as pinned_root:
            path, metadata = await run_in_threadpool(
                service.resolve_alignment_artifact_by_role,
                job_id,
                mode,
                role,
                sha256,
                **_job_authority(authorized_job),
                manifest_digests=_job_manifest_digests(authorized_job),
                job_output_dir=pinned_root,
                pinned_root_descriptor=True,
            )
            return await _serve_artifact(path, metadata, request, job_id=job_id)
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc


def _derived_descriptor(metadata: dict[str, Any], url: str) -> dict[str, Any]:
    return {"kind": metadata["kind"], "url": url, "sha256": metadata["sha256"],
            "size_bytes": metadata["size_bytes"], "mime_type": metadata["mime_type"], "range_capable": True}





async def _build_presentation(bam: Path, *, wait: bool, **authority):
    while True:
        try:
            return await run_in_threadpool(service.build_alignment_presentation, bam, **authority)
        except service.AlignmentPresentationPending as pending:
            if not wait:
                raise
            # A cancelled GET must not cancel the producer or another viewer.
            try:
                await asyncio.shield(asyncio.wrap_future(pending.done))
            except Exception:
                if pending.same_authority:
                    raise
            # Reopen using our pinned authority and the producer-observed digest,
            # never paths borrowed from the request which owned the producer.


@asynccontextmanager
async def _prepared_presentation(job_id: str, session_id: str, job: Job, *, wait: bool = False):
    async with _validated_pinned_result_root(job) as root:
        session = await run_in_threadpool(
            service.resolve_alignment_session, job_id, session_id,
            **_job_session_authority(job), job_output_dir=root, pinned_root_descriptor=True,
        )
        if not session.get("ready"):
            raise service.AlignmentSessionError(session.get("unavailable_reason") or "alignment session unavailable")
        bam, bam_metadata, index, index_metadata = await run_in_threadpool(
            service.resolve_session_alignment_bundle, job_id, session_id,
            **_job_authority(job), job_output_dir=root, pinned_root_descriptor=True,
        )
        package = await _build_presentation(
            bam, wait=wait,
            bam_sha256=bam_metadata["sha256"], bam_size_bytes=bam_metadata["size_bytes"],
            index=index, index_sha256=index_metadata["sha256"], index_size_bytes=index_metadata["size_bytes"],
            source_manifest_sha256=bam_metadata["source_manifest_sha256"],
            source_alignment_relative_path=bam_metadata.get("relative_path"),
            source_index_relative_path=index_metadata.get("relative_path"),
            job_id=job_id, session_id=session_id, mode=session["mode"],
            cache_root=root / ".alignment-presentations",
            artifact_set_sha256=session["artifact_set_sha256"],
            alignment_pair_sha256=session["alignment_pair_sha256"],
        )
        yield package, root


def _presentation_response(job_id: str, session_id: str, package: dict[str, Any]) -> dict[str, Any]:
    manifest = package["manifest"]
    base = (
        f"/api/jobs/{job_id}/alignment-sessions/{session_id}/presentation/"
        f"{manifest['authority_sha256']}"
    )
    return {
        "schema": "bms.ngs.alignment-presentation.v1", "job_id": job_id, "session_id": session_id,
        "mode": manifest["mode"], "state": "ready",
        "source": {"package_manifest_sha256": manifest["package_manifest_sha256"],
                   "alignment_sha256": manifest["source_alignment_sha256"],
                   "alignment_size_bytes": manifest["source_alignment_size_bytes"],
                   "alignment_index_sha256": manifest["source_index_sha256"],
                   "alignment_index_size_bytes": manifest["source_index_size_bytes"],
                   "primary_read_count": manifest["source_primary_mapped_read_count"],
                   "alignment_record_count": manifest["source_alignment_record_count"]},
        "policy": manifest["policy"],
        "preview": {"kind": "primary_read_preview", "selected_read_count": manifest["selected_read_count"],
                    "selected_record_count": manifest["selected_alignment_record_count"],
                    "selected_read_set_sha256": manifest["selected_read_set_sha256"],
                    "forward_count": manifest["selected_strand_counts"]["forward"],
                    "reverse_count": manifest["selected_strand_counts"]["reverse"],
                    "bam": _derived_descriptor(package["bam_metadata"], f"{base}/bam"),
                    "index": _derived_descriptor(package["index_metadata"], f"{base}/bai")},
        "coverage": {"kind": "full_source_primary_coverage", "bin_width_bp": manifest["coverage_bin_width"],
                     "primary_read_count": manifest["source_primary_mapped_read_count"],
                     "artifact": _derived_descriptor(package["coverage_metadata"], f"{base}/coverage")},
        "manifest": _derived_descriptor(package["manifest_metadata"], f"{base}/manifest"),
    }


def _require_current_locus_authority(receipt: dict[str, Any], presentation: dict[str, Any]) -> None:
    current = presentation["manifest"]
    current_source_fields = {
        "source_manifest_sha256": current.get("source_manifest_sha256"),
        "source_alignment_sha256": current.get("source_alignment_sha256"),
        "source_alignment_size_bytes": current.get("source_alignment_size_bytes"),
        "source_index_sha256": current.get("source_index_sha256"),
        "source_index_size_bytes": current.get("source_index_size_bytes"),
        "source_identity": current.get("source_identity"),
        "source_index_identity": current.get("source_index_identity"),
    }
    if any(receipt.get(key) != value for key, value in current_source_fields.items()):
        raise service.AlignmentSessionError("alignment locus slice source authority is stale")
    if (
        receipt.get("presentation_authority_sha256") != current.get("authority_sha256")
        or receipt.get("presentation_manifest_sha256") != presentation["manifest_metadata"].get("sha256")
    ):
        raise service.AlignmentSessionError("alignment locus slice presentation authority is stale")


@router.get("/jobs/{job_id}/alignment-sessions/{session_id}/presentation",
            response_model=OntAlignmentPresentationV1, responses=_typed_errors(403, 404, 409, 503))
async def get_alignment_presentation(
    job_id: str, session_id: str, authorized_job: Job = Depends(require_alignment_job),
    db: AsyncSession = Depends(get_session), experiment_db: AsyncSession = Depends(get_experiment_session),
):
    # Admission is complete. Detach the loaded Job and return read connections
    # before the potentially long generation/wait (no later ORM lookups here).
    await db.close()
    await experiment_db.close()
    try:
        async with _prepared_presentation(job_id, session_id, authorized_job, wait=True) as (package, _pinned_result_root):
            return _presentation_response(job_id, session_id, package)
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc


@router.get("/jobs/{job_id}/alignment-sessions/{session_id}/presentation/{kind}", responses=_PRESENTATION_BINARY_RESPONSES)
@router.head("/jobs/{job_id}/alignment-sessions/{session_id}/presentation/{kind}", responses=_PRESENTATION_BINARY_RESPONSES)
@router.get("/jobs/{job_id}/alignment-sessions/{session_id}/presentation/{presentation_id}/{kind}", responses=_PRESENTATION_BINARY_RESPONSES)
@router.head("/jobs/{job_id}/alignment-sessions/{session_id}/presentation/{presentation_id}/{kind}", responses=_PRESENTATION_BINARY_RESPONSES)
async def get_alignment_presentation_artifact(job_id: str, session_id: str, kind: str, request: Request,
                                               authorized_job: Job = Depends(require_alignment_job),
                                               presentation_id: str | None = None):
    if kind not in {"bam", "bai", "coverage", "manifest"}:
        raise OntNgsRouteError(status_code=404, code="NGS_RESOURCE_NOT_FOUND",
                               message="The governed presentation artifact was not found.",
                               job_id=job_id, resource="artifact")
    try:
        async with _prepared_presentation(job_id, session_id, authorized_job) as (package, _pinned_result_root):
            if presentation_id is not None and presentation_id != package["manifest"].get("authority_sha256"):
                raise service.AlignmentSessionError("alignment presentation identity does not match")
            path_key, metadata_key = {"bam": ("bam_path", "bam_metadata"), "bai": ("index_path", "index_metadata"),
                                      "coverage": ("coverage_path", "coverage_metadata"),
                                      "manifest": ("manifest_path", "manifest_metadata")}[kind]
            return await _serve_artifact(package[path_key], package[metadata_key], request, job_id=job_id)
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc


@router.post("/jobs/{job_id}/alignment-sessions/{session_id}/locus-slices",
             response_model=OntAlignmentLocusSliceV1, responses=_typed_errors(400, 403, 404, 409, 503))
async def create_alignment_locus_slice(job_id: str, session_id: str, body: OntAlignmentLocusSliceRequestV1,
                                       authorized_job: Job = Depends(require_alignment_job)):
    if (not service.SAFE_CONTIG_RE.fullmatch(body.contig) or body.start_1based < 1
            or body.end_1based < body.start_1based
            or body.end_1based - body.start_1based + 1 > service.LOCUS_MAX_SPAN
            or body.max_reads < 1 or body.max_reads > service.LOCUS_MAX_READS):
        return _ngs_error_response(status_code=400, code="NGS_RANGE_INVALID",
                                   message="The locus slice request is invalid.", job_id=job_id, resource="range")
    try:
        async with _prepared_presentation(job_id, session_id, authorized_job) as (presentation, pinned_root):
            manifest = presentation["manifest"]
            with service.open_presentation_source_bundle(
                presentation, pinned_root,
            ) as (bam, index, identity, index_identity):
                package = await run_in_threadpool(
                    service.build_alignment_locus_slice, bam,
                    bam_sha256=manifest["source_alignment_sha256"],
                    bam_size_bytes=manifest["source_alignment_size_bytes"], index=index,
                    index_sha256=manifest["source_index_sha256"],
                    index_size_bytes=manifest["source_index_size_bytes"],
                    source_identity=identity, source_index_identity=index_identity,
                    source_manifest_sha256=manifest["package_manifest_sha256"],
                    presentation_authority_sha256=manifest["authority_sha256"],
                    presentation_manifest_sha256=presentation["manifest_metadata"]["sha256"],
                    job_id=job_id, session_id=session_id, contig=body.contig,
                    start=body.start_1based, end=body.end_1based, max_reads=body.max_reads,
                )
        receipt = package["receipt"]
        base = f"/api/jobs/{job_id}/alignment-sessions/{session_id}/locus-slices/{package['slice_id']}"
        return {"schema": "bms.ngs.alignment-locus-slice.v1", "job_id": job_id, "session_id": session_id,
                "slice_id": package["slice_id"], "state": "ready", "contig": body.contig,
                "start_1based": body.start_1based, "end_1based": body.end_1based,
                "overlapping_read_count": receipt["overlapping_read_count"],
                "selected_read_count": receipt["selected_read_count"],
                "selected_record_count": receipt["selected_record_count"], "capped": receipt["capped"],
                "policy": receipt["policy"],
                "bam": _derived_descriptor(package["bam_metadata"], f"{base}/{package['bam_metadata']['sha256']}/bam"),
                "index": _derived_descriptor(package["index_metadata"], f"{base}/{package['index_metadata']['sha256']}/bai"),
                "manifest": _derived_descriptor(package["manifest_metadata"], f"{base}/{package['manifest_metadata']['sha256']}/manifest")}
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc


@router.get("/jobs/{job_id}/alignment-sessions/{session_id}/locus-slices/{slice_id}/{artifact_sha256}/{kind}", responses=_PRESENTATION_BINARY_RESPONSES)
@router.head("/jobs/{job_id}/alignment-sessions/{session_id}/locus-slices/{slice_id}/{artifact_sha256}/{kind}", responses=_PRESENTATION_BINARY_RESPONSES)
async def get_alignment_locus_slice_artifact(job_id: str, session_id: str, slice_id: str,
                                              artifact_sha256: str, kind: str,
                                              request: Request, authorized_job: Job = Depends(require_alignment_job)):
    if kind not in {"bam", "bai", "manifest"}:
        raise OntNgsRouteError(status_code=404, code="NGS_RESOURCE_NOT_FOUND",
                               message="The governed locus artifact was not found.", job_id=job_id, resource="artifact")
    try:
        async with _prepared_presentation(job_id, session_id, authorized_job) as (presentation, _pinned_result_root):
            package = await run_in_threadpool(service.resolve_cached_alignment_locus_slice, slice_id)
            receipt = package["receipt"]
            if receipt.get("job_id") != job_id or receipt.get("session_id") != session_id:
                raise service.AlignmentSessionError("alignment locus slice not found")
            _require_current_locus_authority(receipt, presentation)
            path_key, metadata_key = {"bam": ("bam_path", "bam_metadata"), "bai": ("index_path", "index_metadata"),
                                      "manifest": ("manifest_path", "manifest_metadata")}[kind]
            if package[metadata_key].get("sha256") != artifact_sha256:
                raise service.AlignmentSessionError("alignment locus artifact digest does not match")
            return await _serve_artifact(package[path_key], package[metadata_key], request, job_id=job_id)
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc


@router.get("/jobs/{job_id}/alignment-sessions/{session_id}/preview/{kind}", responses=_PRESENTATION_BINARY_RESPONSES)
@router.head("/jobs/{job_id}/alignment-sessions/{session_id}/preview/{kind}", responses=_PRESENTATION_BINARY_RESPONSES)
async def get_alignment_preview(
    job_id: str,
    session_id: str,
    kind: str,
    request: Request,
    authorized_job: Job = Depends(require_alignment_job),
):
    if kind not in {"bam", "bai"}:
        raise OntNgsRouteError(
            status_code=404,
            code="NGS_RESOURCE_NOT_FOUND",
            message="The governed alignment preview was not found.",
            job_id=job_id,
            resource="artifact",
        )
    try:
        async with _prepared_presentation(job_id, session_id, authorized_job) as (package, _pinned_result_root):
            if kind == "bam":
                return await _serve_artifact(package["bam_path"], package["bam_metadata"], request, job_id=job_id)
            return await _serve_artifact(package["index_path"], package["index_metadata"], request, job_id=job_id)
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc


@router.get(
    "/jobs/{job_id}/alignment-sessions/{session_id}/locus-slices/{slice_id}/reads",
    response_model=OntSortableReadPageV1,
    responses=_typed_errors(400, 403, 404, 409, 503),
)
async def list_sortable_alignment_reads(
    job_id: str,
    session_id: str,
    slice_id: str,
    sort_by: str = Query(default="mean_quality"),
    sort_direction: str = Query(default="desc"),
    q: str | None = Query(default=None),
    metric_min: str | None = Query(default=None),
    metric_max: str | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: str | None = Query(default=None),
    raw_run_id: str | None = Query(default=None),
    raw_observed_generation: str | None = Query(default=None),
    raw_representation_id: str | None = Query(default=None),
    authorized_job: Job = Depends(require_alignment_job),
    db: AsyncSession = Depends(get_session),
):
    try:
        parsed_limit = int(limit) if limit is not None else 50
        parsed_min = float(metric_min) if metric_min is not None else None
        parsed_max = float(metric_max) if metric_max is not None else None
        raw_values = (raw_run_id, raw_observed_generation, raw_representation_id)
        raw_bound = all(value not in (None, "") for value in raw_values)
        if any(value not in (None, "") for value in raw_values) and not raw_bound:
            raise ValueError("raw-signal authority is incomplete")
        parsed_generation = int(str(raw_observed_generation)) if raw_bound else None
        if (
            sort_by not in service.SORTABLE_READ_FIELDS
            or sort_direction not in {"asc", "desc"}
            or parsed_limit < 1
            or parsed_limit > service.MAX_READ_PAGE
            or (q is not None and len(q) > 255)
            or (cursor is not None and len(cursor) > service.MAX_SORTABLE_READ_CURSOR_BYTES)
            or (parsed_generation is not None and parsed_generation < 1)
            or (parsed_min is not None and not math.isfinite(parsed_min))
            or (parsed_max is not None and not math.isfinite(parsed_max))
            or (parsed_min is not None and parsed_max is not None and parsed_min > parsed_max)
        ):
            raise ValueError("sortable read parameters are invalid")
    except (TypeError, ValueError, OverflowError):
        return _ngs_error_response(
            status_code=400,
            code="NGS_RANGE_INVALID",
            message="The sortable read query parameters are invalid.",
            job_id=job_id,
            resource="read",
        )

    if raw_bound:
        job_params = authorized_job.params if isinstance(authorized_job.params, dict) else {}
        if (
            job_params.get("source_instrument_run_id") != raw_run_id
            or job_params.get("source_instrument_observed_generation") != parsed_generation
        ):
            raise _http_error(
                service.AlignmentSessionError("raw-signal authority does not match persisted job authority"),
                job_id=job_id,
                resource="artifact",
            )

    try:
        async with _prepared_presentation(job_id, session_id, authorized_job) as (presentation, _pinned_result_root):
            package = await run_in_threadpool(service.resolve_cached_alignment_locus_slice, slice_id)
            receipt = package["receipt"]
            if receipt.get("job_id") != job_id or receipt.get("session_id") != session_id:
                raise service.AlignmentSessionError("alignment locus slice not found")
            _require_current_locus_authority(receipt, presentation)
            reads = await run_in_threadpool(
                service.read_locus_primary_rows,
                package["bam_path"],
                bam_sha256=package["bam_metadata"]["sha256"],
                bam_size_bytes=package["bam_metadata"]["size_bytes"],
                index=package["index_path"],
                index_sha256=package["index_metadata"]["sha256"],
                index_size_bytes=package["index_metadata"]["size_bytes"],
            )
            if len(reads) != int(receipt.get("selected_read_count", -1)):
                raise service.AlignmentSessionError("sortable read population diverged from locus authority")

            raw_metrics: dict[str, dict[str, Any]] = {}
            metric_artifact = None
            representation = None
            signal_metrics_state = "not_bound"
            if raw_bound:
                representation = await db.get(OntRawSignalRepresentation, str(raw_representation_id))
                if (
                    representation is None
                    or representation.run_id != raw_run_id
                    or representation.observed_generation != parsed_generation
                    or representation.state != "ready"
                    or representation.format != "blow5"
                ):
                    raise service.AlignmentSessionError("raw-signal representation authority does not match")
                try:
                    raw_metrics, metric_artifact = await load_read_metrics_for_ids(
                        db,
                        representation=representation,
                        read_ids=[str(row["read_id"]) for row in reads],
                    )
                except OntReadMetricError as exc:
                    raise service.AlignmentSessionError(str(exc)) from exc
                signal_metrics_state = "ready" if metric_artifact is not None else "unavailable"

            enriched = await run_in_threadpool(service.enrich_locus_read_metrics, reads, raw_metrics)
            creation_revision, creation_source_tree = service._creation_authority()
            authority = {
                "schema": "bms.ngs.sortable-read-authority.v1",
                "slice_id": slice_id,
                "slice_manifest_sha256": package["manifest_metadata"]["sha256"],
                "slice_bam_sha256": package["bam_metadata"]["sha256"],
                "slice_index_sha256": package["index_metadata"]["sha256"],
                "package_authority": presentation.get("source") if isinstance(presentation, dict) else None,
                "raw_representation_id": representation.id if representation is not None else None,
                "raw_representation_manifest_sha256": representation.manifest_sha256 if representation is not None else None,
                "signal_metrics_artifact_sha256": metric_artifact.content_sha256 if metric_artifact is not None else None,
                "metric_contract": RAW_READ_METRICS_CONTRACT,
                "mapping_authority": {"state": "not_bound"},
                "creation_revision": creation_revision,
                "creation_source_tree": creation_source_tree,
            }
            authority_sha256 = hashlib.sha256(rfc8785.dumps(authority)).hexdigest()
            page = await run_in_threadpool(
                service.sort_locus_read_metrics_page,
                enriched,
                authority_sha256=authority_sha256,
                sort_by=sort_by,
                sort_direction=sort_direction,
                query=q,
                metric_min=parsed_min,
                metric_max=parsed_max,
                cursor=cursor,
                limit=parsed_limit,
            )
            return {
                "schema": "bms.ngs.sortable-read-page.v1",
                "job_id": job_id,
                "session_id": session_id,
                "slice_id": slice_id,
                "authority_sha256": authority_sha256,
                "selected_read_count": len(enriched),
                "overlapping_read_count": int(receipt["overlapping_read_count"]),
                "capped": bool(receipt["capped"]),
                "filtered_read_count": page["filtered_read_count"],
                "sort_by": sort_by,
                "sort_direction": sort_direction,
                "null_order": page["null_order"],
                "tie_breaker": page["tie_breaker"],
                "signal_metrics_state": signal_metrics_state,
                "signal_metrics_artifact_sha256": metric_artifact.content_sha256 if metric_artifact is not None else None,
                "raw_representation_id": representation.id if representation is not None else None,
                "mapping_metrics_state": "not_bound",
                "metric_contract": RAW_READ_METRICS_CONTRACT,
                "reads": page["reads"],
                "next_cursor": page["next_cursor"],
                "limit": parsed_limit,
            }
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc


@router.get("/jobs/{job_id}/reads", responses=_READ_ERRORS)
async def list_alignment_reads(
    job_id: str,
    session_id: str | None = Query(default=None),
    contig: str | None = Query(default=None),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    q: str | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: str | None = Query(default=None),
    include_sequence: str | None = Query(default=None),
    authorized_job: Job = Depends(require_alignment_job),
):
    try:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id is required")
        parsed_start = int(start) if start is not None else None
        parsed_end = int(end) if end is not None else None
        parsed_limit = int(limit) if limit is not None else 50
        if (parsed_start is not None and parsed_start < 1) or (parsed_end is not None and parsed_end < 1):
            raise ValueError("region is invalid")
        if parsed_limit < 1 or parsed_limit > service.MAX_READ_PAGE:
            raise ValueError("limit is invalid")
        if q is not None and len(q) > 255:
            raise ValueError("query is invalid")
        if cursor is not None and len(cursor) > 32:
            raise ValueError("cursor is invalid")
        normalized_include_sequence = (include_sequence or "false").lower()
        if normalized_include_sequence not in {"true", "false"}:
            raise ValueError("include_sequence is invalid")
    except (TypeError, ValueError):
        return _ngs_error_response(
            status_code=400, code="NGS_RANGE_INVALID",
            message="The read query parameters are invalid.",
            job_id=job_id, resource="read",
        )
    try:
        async with _validated_pinned_result_root(authorized_job) as pinned_root:
            bam, bam_metadata, index, index_metadata = await run_in_threadpool(
                service.resolve_session_alignment_bundle,
                job_id,
                session_id.strip(),
                **_job_authority(authorized_job),
                job_output_dir=pinned_root,
                pinned_root_descriptor=True,
            )
            return await run_in_threadpool(
                service.read_bam_page,
                bam,
                bam_sha256=bam_metadata["sha256"], bam_size_bytes=bam_metadata["size_bytes"],
                index=index, index_sha256=index_metadata["sha256"], index_size_bytes=index_metadata["size_bytes"],
                contig=contig, start=parsed_start, end=parsed_end, q=q, cursor=cursor,
                limit=parsed_limit, include_sequence=normalized_include_sequence == "true",
            )
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc


@router.get("/jobs/{job_id}/reads/{read_id}", responses=_READ_ERRORS)
async def get_alignment_read(
    job_id: str,
    read_id: str,
    session_id: str | None = Query(default=None),
    contig: str | None = Query(default=None),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    authorized_job: Job = Depends(require_alignment_job),
):
    if not read_id or len(read_id) > 255:
        raise OntNgsRouteError(
            status_code=404, code="NGS_RESOURCE_NOT_FOUND", message="The governed read was not found.",
            job_id=job_id, resource="read",
        )
    try:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id is required")
        parsed_start = int(start) if start is not None else None
        parsed_end = int(end) if end is not None else None
        if (parsed_start is not None and parsed_start < 1) or (parsed_end is not None and parsed_end < 1):
            raise ValueError("region is invalid")
    except (TypeError, ValueError):
        return _ngs_error_response(
            status_code=400, code="NGS_RANGE_INVALID",
            message="The read query parameters are invalid.",
            job_id=job_id, resource="read",
        )
    try:
        async with _validated_pinned_result_root(authorized_job) as pinned_root:
            bam, bam_metadata, index, index_metadata = await run_in_threadpool(
                service.resolve_session_alignment_bundle,
                job_id,
                session_id.strip(),
                **_job_authority(authorized_job),
                job_output_dir=pinned_root,
                pinned_root_descriptor=True,
            )
            payload = await run_in_threadpool(
                service.read_bam_exact,
                bam, read_id,
                bam_sha256=bam_metadata["sha256"], bam_size_bytes=bam_metadata["size_bytes"],
                index=index, index_sha256=index_metadata["sha256"], index_size_bytes=index_metadata["size_bytes"],
                contig=contig, start=parsed_start, end=parsed_end,
            )
    except service.AlignmentSessionError as exc:
        raise _http_error(exc, job_id=job_id, resource="artifact") from exc
    if payload["read"] is not None:
        return JSONResponse(payload["read"])
    if payload["scan_truncated"]:
        raise OntNgsRouteError(
            status_code=409, code="NGS_READ_SCAN_TRUNCATED",
            message="The bounded read scan ended before absence could be proved.",
            job_id=job_id, resource="read",
        )
    raise OntNgsRouteError(
        status_code=404, code="NGS_RESOURCE_NOT_FOUND", message="The governed read was not found.",
        job_id=job_id, resource="read",
    )
