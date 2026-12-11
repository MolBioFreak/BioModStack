"""ONT instrument-run and ONT/NGS analysis submission API endpoints."""

from __future__ import annotations

import asyncio
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from database import Job, current_launch_context_id, get_session
from experiment_database import get_experiment_session
from molbio_ngs_database import get_molbio_ngs_session
from molbio_ngs_services import (
    DomainStateNotFound,
    MolBioNGSServiceError,
    resolve_state_analysis_launch_policy,
)
from services.molbio_ngs_evidence import attach_instrument_run_evidence
from services.molbio_ngs_receipts import (
    build_molbio_revision_binding,
    consume_molbio_ngs_receipt,
    receipt_reference_topology,
    validate_molbio_ngs_receipt,
)
from services.molbio_ngs_references import resolve_managed_reference_for_launch
from services.ngs_comparison_panels import (
    consume_comparison_panel_receipt,
    materialize_comparison_launch,
    validate_comparison_panel_receipt,
)
from paths import (
    get_allowed_roots,
    get_molbio_ngs_reference_root,
    resolve_allowed_path,
)
from schemas import ExecutionPolicy, JobCreate, JobResponse
from services.job_requests import JobExecutionPlanPreview
from starlette.concurrency import run_in_threadpool
from services import alignment_access, ont_raw_signal, ont_run_control, ont_submission_trust
from services.host_agent_client import HostAgentRequestError
from services.ont_device_control import _safe_host_error_detail
from services.ont_barcode_batches import (
    BarcodeBatchError,
    BarcodeBatchRequest,
    create_barcoded_reference_set,
    get_reference_set,
    list_reference_sets,
)
from services.ont_barcode_units import load_barcode_unit, load_barcode_units
from services.ont_pooled_reference_assignment import (
    ASSIGNMENT_WORKFLOW_ID,
    PooledAssignmentError,
    PooledAssignmentReleaseRequest,
    PooledReferenceAssignmentRequest,
    get_pooled_assignment_manifest,
    get_pooled_assignment_targets,
    release_pooled_assignment,
    submit_pooled_reference_assignment,
)
from services.ont_ngs_contract import (
    get_ont_workflow_spec,
    normalize_ont_launch_params,
    normalized_fasta_sequence_identity,
    resolve_expected_plasmid_size,
    resolve_ont_workflow_alias,
)

from services.ont_submission import (
    ONT_PRIMARY_INPUT_KEYS,
    ONT_REFERENCE_OPTIONAL_WORKFLOWS,
    ONT_REFERENCE_REQUIRED_WORKFLOWS,
    ONT_SERVER_CONTROLLED_PROVENANCE_PARAMS,
    ONT_SERVER_CONTROLLED_RUNTIME_PARAMS,
    ONT_WORKFLOW_MODEL_MODES,
    OntFastqLaunchSnapshot,
    OntManagedReferenceRequest,
    OntNgsSubmitRequest,
    confine_submitted_path as _confine_submitted_path,
    job_create_for_ont_submit as _job_create_for_ont_submit,
    mode_for_ont_workflow as _mode_for_ont_workflow,
    safe_ont_job_name as _safe_ont_job_name,
    validate_ont_input_contract as _validate_ont_input_contract,
)

router = APIRouter()
barcode_router = APIRouter()

ONT_MANAGED_REFERENCE_EVIDENCE_PARAMS = frozenset(
    {
        "expected_result_manifest_schema",
        "global_domain_experiment_id",
        "molbio_ngs_state_revision_id",
        "ngs_reference_artifact_id",
        "ngs_reference_id",
        "ngs_reference_revision_id",
        "selected_reference_sha256",
        "state_membership_receipt_id",
        "expected_reference_fasta_sha256",
        "managed_reference_snapshot_sha256",
        "managed_reference_snapshot_size_bytes",
    }
)


def _raise_ont_host_error(exc: HostAgentRequestError, fallback: str) -> None:
    detail = _safe_host_error_detail(exc, fallback)
    status = exc.status_code if 400 <= exc.status_code < 500 else 502
    raise HTTPException(status_code=status, detail=detail) from exc


class OntRestartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_restart: StrictBool
    force: StrictBool = False

    @field_validator("confirm_restart")
    @classmethod
    def require_literal_true(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("confirm_restart must be literal true")
        return value


class OntConfirmStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    confirm_start: StrictBool

    @field_validator("confirm_start")
    @classmethod
    def require_literal_true(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("confirm_start must be literal true")
        return value


class OntTemperatureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    temperature: float = Field(ge=15.0, le=45.0)

    @field_validator("temperature", mode="before")
    @classmethod
    def reject_bool_and_non_finite(cls, value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise ValueError("temperature must be a finite number between 15.0 and 45.0")
        return value


class OntFlowCellIdentityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    flow_cell_id: str | None = Field(default=None, max_length=64)
    product_code: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def require_at_least_one(self) -> "OntFlowCellIdentityRequest":
        if self.flow_cell_id is None and self.product_code is None:
            raise ValueError("provide flow_cell_id and/or product_code")
        return self


class OntFlowCellWashRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    confirm_increment: StrictBool

    @field_validator("confirm_increment")
    @classmethod
    def require_literal_true(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("confirm_increment must be literal true")
        return value


class OntValidateReferenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    reference_path: str = Field(min_length=1, max_length=500)
    bed_path: str | None = Field(default=None, max_length=500)


class OntPauseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    confirm_pause: StrictBool

    @field_validator("confirm_pause")
    @classmethod
    def require_literal_true(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("confirm_pause must be literal true")
        return value


class OntResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    confirm_resume: StrictBool

    @field_validator("confirm_resume")
    @classmethod
    def require_literal_true(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("confirm_resume must be literal true")
        return value


class OntMuxScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    confirm_mux_scan: StrictBool

    @field_validator("confirm_mux_scan")
    @classmethod
    def require_literal_true(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("confirm_mux_scan must be literal true")
        return value


class OntStopRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    confirm_stop: StrictBool
    data_action: Literal["default", "finish_processing", "keep_all_data"] = "default"

    @field_validator("confirm_stop")
    @classmethod
    def require_literal_true(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("confirm_stop must be literal true")
        return value


class OntAdoptRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    minknow_run_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]{1,128}$")
    experiment_group: str | None = Field(default=None, max_length=255)
    sample_id: str | None = Field(default=None, max_length=255)


class OntNotificationsMarkReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    ids: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(min_length=1, max_length=200)


class OntReadsDirectoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    path: str = Field(min_length=1, max_length=500)


class OntClearHistoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    protocol_ids: list[Annotated[str, Field(min_length=1, max_length=128)]] | None = Field(default=None, max_length=500)
    clear_all: StrictBool = False

    @model_validator(mode="after")
    def require_ids_or_clear_all(self) -> "OntClearHistoryRequest":
        if not self.clear_all and not (self.protocol_ids and len(self.protocol_ids) > 0):
            raise ValueError("Provide non-empty protocol_ids or set clear_all=true")
        return self


class OntLogNoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    message: str = Field(min_length=1, max_length=2000)
    severity: Literal["info", "warning", "error"] = "info"
    identifier: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("message")
    @classmethod
    def require_non_blank_message(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message must not be blank")
        return value


class OntBiasVoltageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    bias_voltage: float = Field(ge=-300.0, le=300.0)

    @field_validator("bias_voltage", mode="before")
    @classmethod
    def reject_bool_and_non_finite(cls, value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise ValueError("bias_voltage must be a finite number between -300 and 300 mV")
        return value


class OntSampleRateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    sample_rate: StrictInt = Field(ge=1000, le=20000)


class OntConfirmResetSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    confirm: StrictBool

    @field_validator("confirm")
    @classmethod
    def require_literal_true(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("confirm must be literal true")
        return value


class OntAnalysisStateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    enable: StrictBool

# Browser-submitted handoff tuning is a separate, tiny allowlist below; primary
# input, output/reference paths, and source provenance never enter it.

ONT_INSTRUMENT_HANDOFF_SAFE_TUNING_PARAMS = frozenset(
    {
        "igv_report_max_sites",
        "enable_rotating_reference_frames",
        "rotation_scan_step_bp",
        "single_ref_split_min_mapq",
        "single_ref_split_min_segment_bp",
        "single_ref_split_max_query_gap_bp",
    }
)

ONT_COMPARISON_PANEL_WORKFLOWS = frozenset({"ont_plasmid_qc", "ont_construct_screening", "ont_fastq_qc"})


def _validate_comparison_panel_launch(workflow_id: str, expected_receipt_id: str, panel_receipt_id: str) -> None:
    """Keep comparison attribution out of vendor clone and non-QC routes."""
    if panel_receipt_id and not expected_receipt_id:
        raise ValueError("comparison attribution requires both expected-construct and approved-panel receipts")
    if panel_receipt_id and workflow_id not in ONT_COMPARISON_PANEL_WORKFLOWS:
        raise ValueError("approved comparison panels are only available for generic plasmid QC, construct screening, or FASTQ QC")


def _instrument_handoff_tuning_params(raw_params: Any) -> dict[str, Any]:
    """Validate the tiny browser-facing tuning contract without pass-through keys."""
    if raw_params is None:
        return {}
    if not isinstance(raw_params, dict):
        raise ValueError("instrument handoff params must be an object")
    if set(raw_params) - ONT_INSTRUMENT_HANDOFF_SAFE_TUNING_PARAMS:
        raise ValueError("instrument handoff params contain unsupported fields")

    normalized: dict[str, Any] = {}
    integer_limits = {
        "igv_report_max_sites": (1, 10_000),
        "rotation_scan_step_bp": (1, 10_000),
        "single_ref_split_min_mapq": (0, 60),
        "single_ref_split_min_segment_bp": (1, 1_000_000),
        "single_ref_split_max_query_gap_bp": (0, 1_000_000),
    }
    for key, (lower, upper) in integer_limits.items():
        if key not in raw_params:
            continue
        value = raw_params[key]
        if isinstance(value, bool) or not isinstance(value, int) or not lower <= value <= upper:
            raise ValueError("instrument handoff tuning value is outside the allowed integer range")
        normalized[key] = value
    if "enable_rotating_reference_frames" in raw_params:
        value = raw_params["enable_rotating_reference_frames"]
        if not isinstance(value, bool):
            raise ValueError("enable_rotating_reference_frames must be boolean")
        normalized["enable_rotating_reference_frames"] = value
    return normalized


class OntNgsPreparedReview(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    workflow_id: str
    request: OntNgsSubmitRequest
    preview: JobExecutionPlanPreview


class OntRunBarcodeSample(BaseModel):
    """Per-barcode alias and optional control type for MinKNOW sample labeling."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    barcode: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]{1,32}$")
    alias: str = Field(min_length=1, max_length=64)
    sample_type: Literal["test_sample", "positive_control", "negative_control", "no_template_control"] | None = None


class OntRunBasecallingChoice(BaseModel):
    """Live basecalling picked from the choices the protocol option listed; no model names."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    enabled: StrictBool | None = None
    quality: str | None = Field(default=None, pattern=r"^[a-z]{2,12}$")
    model_version: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._-]{1,32}$")
    duplex: StrictBool | None = None
    modified_bases: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_]{1,40}$")]] | None = Field(default=None, max_length=8)
    min_qscore: float | None = Field(default=None, ge=0, le=30)
    min_duplex_qscore: float | None = Field(default=None, ge=0, le=30)
    min_read_length: Literal[20, 200, 1000] | None = None
    min_bases: StrictInt | None = Field(default=None, ge=0, le=10_000_000)
    max_bases: StrictInt | None = Field(default=None, ge=0, le=10_000_000)
    enable_read_splitting: StrictBool | None = None
    min_score_read_splitting: float | None = Field(default=None, ge=0, le=20)
    estimate_poly_a: StrictBool | None = None


class OntRunBarcodingChoice(BaseModel):
    """Live MinKNOW barcoding kit and demultiplexing options."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    enabled: StrictBool | None = None
    kits: list[Annotated[str, Field(pattern=r"^[A-Z0-9][A-Z0-9-]{2,63}$")]] | None = Field(default=None, max_length=16)
    trim_barcodes: StrictBool | None = None
    barcodes_both_ends: StrictBool | None = None
    ignore_unspecified_barcodes: StrictBool | None = None


class OntRunAlignmentChoice(BaseModel):
    """Live MinKNOW alignment against an uploaded BMS reference FASTA/MMI."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    reference_path: str = Field(min_length=1, max_length=500)
    bed_path: str | None = Field(default=None, max_length=500)
    filter_unaligned: StrictBool | None = None


class OntRunAdaptiveSampling(BaseModel):
    """Adaptive sampling run by MinKNOW: mode, uploaded BMS files, and channel/balance options."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    mode: Literal["enrich", "deplete", "barcode_balance"]
    reference_path: str | None = Field(default=None, max_length=500)
    bed_path: str | None = Field(default=None, max_length=500)
    first_channel: StrictInt | None = Field(default=None, ge=1, le=3000)
    last_channel: StrictInt | None = Field(default=None, ge=1, le=3000)
    skip_rejected_reads: StrictBool | None = None
    barcode_balance_barcodes: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")]] | None = Field(default=None, max_length=384)
    barcode_balance_after_seconds: StrictInt | None = Field(default=None, ge=0, le=86400)
    barcode_balance_min_percent: StrictInt | None = Field(default=None, ge=0, le=100)


class OntRunSequencingOptions(BaseModel):
    """Advanced MinKNOW sequencing and pore-management controls."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    active_channel_selection: StrictBool | None = None
    mux_scan_period: float | None = Field(default=None, ge=0, le=24)
    pore_reserve: StrictBool | None = None
    group_change_period: float | None = Field(default=None, ge=0.5, le=48)
    start_bias_voltage: StrictInt | None = Field(default=None, ge=-300, le=-100)
    simulation_path: str | None = Field(default=None, max_length=500)


class OntRunUntilCriteria(BaseModel):
    """MinKNOW Run-Until stop or pause threshold criteria."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    runtime_seconds: StrictInt | None = Field(default=None, ge=1, le=604800)
    estimated_bases: StrictInt | None = Field(default=None, ge=1)
    passed_basecalled_bases: StrictInt | None = Field(default=None, ge=1)
    available_pores_percent: float | None = Field(default=None, ge=0, le=100)
    number_available_pores: StrictInt | None = Field(default=None, ge=0)
    coverage: float | None = Field(default=None, gt=0)
    barcode_coverage: float | None = Field(default=None, gt=0)
    bed_coverage: float | None = Field(default=None, gt=0)
    bed_barcode_coverage: float | None = Field(default=None, gt=0)
    read_count: StrictInt | None = Field(default=None, ge=1)
    barcode_read_count: StrictInt | None = Field(default=None, ge=1)


class OntRunUntilChoice(BaseModel):
    """Stop and pause Run-Until criteria set at start or edited mid-run."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    stop_criteria: OntRunUntilCriteria | None = None
    pause_criteria: OntRunUntilCriteria | None = None


class OntRunOutputOptions(BaseModel):
    """MinKNOW output format, compression, batching, bulk file, and safe subfolder controls."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    pod5: StrictBool | None = None
    fastq: StrictBool | None = None
    fastq_compress: StrictBool | None = None
    bam: StrictBool | None = None
    bam_only_primary_alignment: StrictBool | None = None
    split_files_by_barcode: StrictBool | None = None
    split_pod5_files_by_barcode: StrictBool | None = None
    pod5_reads_per_file: StrictInt | None = Field(default=None, ge=1, le=1_000_000)
    pod5_bases_per_batch: StrictInt | None = Field(default=None, ge=1)
    pod5_batch_duration: StrictInt | None = Field(default=None, ge=1, le=86400)
    fastq_reads_per_file: StrictInt | None = Field(default=None, ge=1, le=1_000_000)
    fastq_bases_per_batch: StrictInt | None = Field(default=None, ge=1)
    fastq_batch_duration: StrictInt | None = Field(default=None, ge=1, le=86400)
    bam_reads_per_file: StrictInt | None = Field(default=None, ge=1, le=1_000_000)
    bam_bases_per_batch: StrictInt | None = Field(default=None, ge=1)
    bam_batch_duration: StrictInt | None = Field(default=None, ge=1, le=86400)
    generate_bulk_file: StrictBool | None = None
    bulk_file_content: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,64}$")]] | None = Field(default=None, max_length=32)
    output_subdirectory: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._-]{1,120}$")


class OntRunIntentRequest(BaseModel):
    """Bounded browser input: only server-issued option handles and validated sequencing options."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    option_id: str = Field(min_length=1, max_length=80)
    option_receipt_id: str = Field(min_length=1, max_length=80)
    sample_id: str | None = Field(default=None, max_length=255)
    experiment_group: str | None = Field(default=None, max_length=255)
    pool_output: StrictBool | None = None
    barcode_samples: list[OntRunBarcodeSample] | None = Field(default=None, max_length=384)
    basecalling: OntRunBasecallingChoice | None = None
    barcoding: OntRunBarcodingChoice | None = None
    alignment: OntRunAlignmentChoice | None = None
    adaptive_sampling: OntRunAdaptiveSampling | None = None
    sequencing: OntRunSequencingOptions | None = None
    run_until: OntRunUntilChoice | None = None
    output: OntRunOutputOptions | None = None


class OntIntentStartRequest(BaseModel):
    """Confirmation for a persisted intent; no protocol/path/model fields exist here."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    confirm_start: StrictBool
    intent_generation: int = Field(ge=1)


class OntOutputCounts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fastq: int = Field(ge=0)
    pod5: int = Field(ge=0)
    bam: int = Field(ge=0)


class OntRunGenerationReopenParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    observed_generation: int = Field(ge=1)


class OntRunGenerationReopenDestination(BaseModel):
    model_config = ConfigDict(extra="forbid")

    surface: Literal["ont-instrument-run-generation"]
    params: OntRunGenerationReopenParams


class OntRunSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    position_id: str
    can_stop: bool = False
    can_pause: bool = False
    can_resume: bool = False
    status: Literal[
        "armed",
        "starting",
        "running",
        "paused",
        "stopping",
        "stopped",
        "completed",
        "failed",
        "unknown",
    ]
    observed_at: datetime
    observed_generation: int = Field(ge=1)
    created_at: datetime
    sample_id: str | None
    experiment_group: str | None
    output_counts: OntOutputCounts
    terminal_manifest_sha256: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$"
    )
    reopen_destination: OntRunGenerationReopenDestination


class OntRunGenerationResponse(OntRunSummaryResponse):
    event_id: str
    event_type: str


class OntRawSignalExternalRegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["pod5", "slow5", "blow5"]
    input_file_id: str = Field(min_length=1, max_length=36)
    index_input_file_id: str | None = Field(default=None, min_length=1, max_length=36)
    source_fidelity: Literal["unknown", "native", "known_degraded", "verified_exact_samples"] = "unknown"


class OntRawSignalExternalRunRequest(OntRawSignalExternalRegisterRequest):
    sample_id: str | None = Field(default=None, max_length=255)
    experiment_group: str | None = Field(default=None, max_length=255)


class OntExternalPod5CandidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    experiment_group: str = Field(min_length=1, max_length=255)
    sample_id: str | None = Field(default=None, max_length=255)


class OntRawSignalUploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_path: str = Field(min_length=1, max_length=512)
    format: Literal["pod5", "slow5", "blow5"]
    index_file_path: str | None = Field(default=None, max_length=512)
    experiment_group: str = Field(min_length=1, max_length=255)
    sample_id: str | None = Field(default=None, max_length=255)


class OntRawSignalDerivationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_representation_id: str = Field(min_length=1, max_length=96)
    consumer_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
    representation_preference: Literal["auto", "blow5"] = "auto"


class OntRawSignalWaveformRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    representation_id: str = Field(min_length=1, max_length=96)
    read_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")


class OntBarcodeUnitSubmitRequest(BaseModel):
    """Exact per-barcode BAM resubmission; arbitrary parameter overrides are forbidden."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    target_workflow: str = Field(pattern="^(ont_plasmid_qc|ont_construct_screening)$")
    reference_fasta: str = Field(min_length=1)
    name: str | None = None
    pinned_gpu: int | None = None


async def _authorized_barcode_source(job_id: str, request: Request, session: AsyncSession) -> tuple[Job, Path, str]:
    result = await session.execute(select(Job).where(Job.id == job_id))
    job = result.scalar_one_or_none()
    if job is None or job.model_id != "nanopore":
        raise HTTPException(status_code=404, detail="Nanopore source job not found")
    if job.mode != "basecall_dna":
        raise HTTPException(status_code=422, detail="Source job is not a DNA barcode-basecalling job")
    from services.ont_ngs_contract import accepted_barcode_kits  # noqa: PLC0415
    if str((job.params or {}).get("barcode_kit") or "").strip() not in accepted_barcode_kits():
        raise HTTPException(status_code=422, detail="Source job is not bound to the locked barcode kit")
    if job.status != "completed":
        raise HTTPException(status_code=409, detail="Source barcode job is not complete")
    completed_stages = list(job.completed_stages or [])
    stage_outputs = dict(job.stage_outputs or {})
    demux_outputs = stage_outputs.get("dorado_demux")
    if "dorado_demux" not in completed_stages or not isinstance(demux_outputs, list) or not any(
        str(value).replace("\\", "/").endswith("/demux/demux_manifest.json") for value in demux_outputs
    ):
        raise HTTPException(status_code=409, detail="Source job has no recorded terminal dorado_demux product")
    terminal = (job.provenance or {}).get("ont_dorado_terminal_products")
    products = terminal.get("products") if isinstance(terminal, dict) else None
    required_products = {
        "demux_manifest",
        "barcode_units_manifest",
        "dorado_preflight",
        "dorado_runtime_provenance",
    }
    product_digests = {
        key: str(value.get("sha256") or "")
        for key, value in products.items()
        if isinstance(products, dict) and isinstance(value, dict)
    } if isinstance(products, dict) else {}
    manifest_sha256 = product_digests.get("demux_manifest", "")
    if (
        not isinstance(terminal, dict)
        or terminal.get("schema") != "biomodstack.ont_dorado_terminal_products.v1"
        or not required_products <= set(product_digests)
        or any(not re.fullmatch(r"[0-9a-f]{64}", product_digests[key]) for key in required_products)
    ):
        raise HTTPException(status_code=409, detail="Source job terminal Dorado product anchor is missing or malformed")
    if not alignment_access.request_is_authorized(request, job.id, job.provenance):
        raise HTTPException(status_code=403, detail="alignment access denied")
    from paths import resolve_runtime_data_path
    raw_output_dir = str(job.output_dir or "").strip()
    output_dir = resolve_runtime_data_path(raw_output_dir) if raw_output_dir else Path()
    if not raw_output_dir or not output_dir.is_dir():
        raise HTTPException(status_code=409, detail="authoritative source result root is unavailable")
    return job, output_dir, manifest_sha256


async def _authorized_barcode_unit(job_id: str, unit_id: str, request: Request, session: AsyncSession) -> tuple[Job, dict[str, Any]]:
    job, output_dir, manifest_sha256 = await _authorized_barcode_source(job_id, request, session)
    try:
        unit = load_barcode_unit(
            output_dir / "demux" / "demux_manifest.json",
            output_dir,
            unit_id,
            expected_manifest_sha256=manifest_sha256,
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return job, unit


async def _create_pipeline_job(
    job: JobCreate,
    background_tasks: BackgroundTasks,
    session: AsyncSession,
    experiment_session: AsyncSession,
    response: Response,
    request: Request,
    *,
    commit: bool = True,
) -> JobResponse:
    from services.job_submission import submit_job  # noqa: PLC0415

    # Ordinary prepare projects context before review (including explicit None).
    # Preserve legacy internal callers which have not passed through that adapter.
    if "launch_context_id" not in getattr(job, "model_fields_set", set()):
        launch_context_id = current_launch_context_id.get()
        if launch_context_id:
            job = job.model_copy(update={"launch_context_id": launch_context_id})
    token, token_digest = alignment_access.issue_alignment_access_token()
    with ont_submission_trust.trusted_ont_job_creation(token_digest):
        created = await submit_job(
            job,
            background_tasks,
            session,
            _commit=commit,
            experiment_session=experiment_session,
        )
    alignment_access.set_alignment_access_cookie(created.id, token, response, request)
    return created


@router.get("/positions/{position}/protocol-options")
async def ont_position_protocol_options(
    position: str,
    kit: str | None = Query(None, max_length=64),
    expansion_kits: str | None = Query(None, max_length=512),
    protocol_id: str | None = Query(None, max_length=200),
    basecalling_enabled: bool = Query(True),
    run_hours: float = Query(ont_run_control.DEFAULT_RUN_HOURS, gt=0, le=168),
) -> dict[str, Any]:
    """Issue an expiring protocol option for one live position, kit, expansion kits, and run length."""
    try:
        return await ont_run_control.issue_position_protocol_catalog(
            position,
            kit=kit,
            expansion_kits=expansion_kits,
            protocol_id=protocol_id,
            basecalling_enabled=basecalling_enabled,
            run_hours=run_hours,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW protocol options are unavailable.")


@router.post("/validate-reference")
async def ont_validate_reference(payload: OntValidateReferenceRequest) -> dict[str, Any]:
    """Validate uploaded reference FASTA/MMI and optional BED files against MinKNOW."""
    try:
        return await asyncio.to_thread(
            ont_run_control.validate_reference_files,
            reference_path=payload.reference_path,
            bed_path=payload.bed_path,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW reference validation failed.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/run-intents")
async def ont_create_run_intent(position: str, payload: OntRunIntentRequest) -> dict[str, Any]:
    try:
        return await ont_run_control.create_run_intent(position, payload.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/runs/{run_id}/start")
async def ont_validate_and_start_intent(run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Revalidate an armed run against the live position and start it in MinKNOW."""
    try:
        confirmed = OntIntentStartRequest.model_validate(payload)
    except ValidationError as exc:
        # Do not reflect rejected body values: callers may have supplied host
        # protocol/path identifiers that are intentionally browser-opaque.
        raise HTTPException(status_code=422, detail="Invalid run-intent confirmation; provide confirm_start and intent_generation.") from exc
    try:
        return await ont_run_control.validate_armed_intent_start(run_id, confirmed.model_dump())
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT instrument run: {run_id}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/positions/{position}/hardware-check", status_code=201)
async def ont_begin_position_hardware_check(
    position: str,
    payload: OntConfirmStartRequest,
) -> dict[str, Any]:
    """Start a MinKNOW hardware check on one live position."""
    try:
        return await asyncio.to_thread(
            ont_run_control.start_hardware_check,
            position,
            confirm_start=payload.confirm_start,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW could not start the hardware check.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.get("/hardware-checks")
async def ont_list_hardware_checks(
    position: str | None = Query(None, max_length=64),
) -> dict[str, Any]:
    """List recent MinKNOW hardware check runs and per-position outcomes."""
    try:
        return await asyncio.to_thread(ont_run_control.list_hardware_checks, position)
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW hardware check history is unavailable.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/hardware-checks/{check_id}/stop")
async def ont_stop_hardware_check(
    check_id: str,
    payload: OntStopRequest,
) -> dict[str, Any]:
    """Stop an in-progress MinKNOW hardware check."""
    try:
        return await asyncio.to_thread(
            ont_run_control.stop_hardware_check,
            check_id,
            confirm_stop=payload.confirm_stop,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown hardware check: {check_id}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW could not stop the hardware check.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.get("/hardware-checks/{check_id}/report")
async def ont_get_hardware_check_report(check_id: str) -> dict[str, Any]:
    """Fetch the MinKNOW hardware check report for one hardware check ID."""
    try:
        return await asyncio.to_thread(ont_run_control.get_hardware_check_report, check_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown hardware check: {check_id}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW hardware check report is unavailable.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/flow-cell-check", status_code=201)
async def ont_start_flow_cell_check(
    position: str,
    payload: OntConfirmStartRequest,
) -> dict[str, Any]:
    """Start a MinKNOW Platform QC (Flow Cell Check) on one position."""
    try:
        return await asyncio.to_thread(
            ont_run_control.start_flow_cell_check,
            position,
            confirm_start=payload.confirm_start,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW could not start the flow cell check.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.get("/positions/{position}/flow-cell-checks")
async def ont_list_flow_cell_checks(position: str) -> dict[str, Any]:
    """List past Platform QC (Flow Cell Check) results on one position."""
    try:
        return await asyncio.to_thread(ont_run_control.list_flow_cell_checks, position)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW flow cell check history is unavailable.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/temperature")
async def ont_set_position_temperature(
    position: str,
    payload: OntTemperatureRequest,
) -> dict[str, Any]:
    """Set target temperature (15.0 to 45.0 °C) on one ONT position."""
    try:
        return await asyncio.to_thread(
            ont_run_control.set_position_temperature,
            position,
            temperature=payload.temperature,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW could not set the position temperature.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/flow-cell-identity")
async def ont_set_position_flow_cell_identity(
    position: str,
    payload: OntFlowCellIdentityRequest,
) -> dict[str, Any]:
    """Set user-specified flow cell ID and/or product code for EEPROM-less flow cells."""
    try:
        return await asyncio.to_thread(
            ont_run_control.set_position_flow_cell_identity,
            position,
            flow_cell_id=payload.flow_cell_id,
            product_code=payload.product_code,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW could not update flow cell identity.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/flow-cell-wash")
async def ont_increment_position_flow_cell_wash(
    position: str,
    payload: OntFlowCellWashRequest,
) -> dict[str, Any]:
    """Increment the washed flow cell use counter in MinKNOW."""
    try:
        return await asyncio.to_thread(
            ont_run_control.increment_position_flow_cell_wash,
            position,
            confirm_increment=payload.confirm_increment,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW could not increment flow cell wash count.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/refresh")
async def ont_refresh_position_state(position: str) -> dict[str, Any]:
    """Re-read MinKNOW state for a position without power-cycling the instrument."""
    try:
        return await asyncio.to_thread(ont_run_control.refresh_position_state, position)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW position refresh failed.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/restart")
async def ont_restart_position(position: str, payload: OntRestartRequest) -> dict[str, Any]:
    """Reset position software via MinKNOW manager.reset_position."""
    try:
        return await asyncio.to_thread(
            ont_run_control.restart_position,
            position,
            confirm_restart=payload.confirm_restart,
            force=payload.force,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW position reset failed.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/start")
async def ont_start_instrument_run(position: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Old raw start route; runs start from a saved run intent instead."""
    del position, payload
    raise HTTPException(
        status_code=410,
        detail="Start runs with POST /runs/{id}/start after creating a run intent.",
    )


@router.get("/runs", response_model=list[OntRunSummaryResponse])
async def ont_list_instrument_runs(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    experiment_group: str | None = Query(None, min_length=1, max_length=256),
) -> list[OntRunSummaryResponse]:
    """List persisted run summaries without contacting MinKNOW.

    ``experiment_group`` restricts the list to one exact Project before
    ``offset``/``limit`` paging is applied.
    """
    try:
        return [
            OntRunSummaryResponse.model_validate(item)
            for item in await ont_run_control.list_instrument_runs(
                limit=limit,
                offset=offset,
                experiment_group=experiment_group,
            )
        ]
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get(
    "/runs/{run_id}/generations/{observed_generation}",
    response_model=OntRunGenerationResponse,
)
async def ont_get_instrument_run_generation(
    run_id: str,
    observed_generation: int,
) -> OntRunGenerationResponse:
    """Read one exact persisted generation without contacting MinKNOW."""
    try:
        record = await ont_run_control.get_instrument_run_generation(
            run_id, observed_generation
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if record is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"unknown ONT instrument run generation: "
                f"{run_id}/{observed_generation}"
            ),
        )
    return OntRunGenerationResponse.model_validate(record)


@router.get("/runs/{run_id}")
async def ont_get_instrument_run(run_id: str) -> dict[str, Any]:
    """Read the durable BMS ledger without contacting MinKNOW or mutating it."""
    record = await ont_run_control.get_instrument_run(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"unknown ONT instrument run: {run_id}")
    return record


@router.get("/runs/{run_id}/live")
async def ont_get_instrument_run_live(
    run_id: str,
    include_channels: bool = Query(False),
) -> dict[str, Any]:
    """Live or completed telemetry (reads, yield, charts, pore map) from MinKNOW. Read-only."""
    try:
        if include_channels:
            return await ont_run_control.get_instrument_run_live(run_id, include_channels=True)
        return await ont_run_control.get_instrument_run_live(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT instrument run: {run_id}") from exc


@router.post("/runs/{run_id}/handoff/barcode-basecall")
async def ont_barcode_basecall_handoff(run_id: str) -> dict[str, Any]:
    """Open a finished run in the ONT form: its POD5 folder, barcoding kit and sample names."""
    try:
        return await ont_run_control.build_barcode_basecall_handoff(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT instrument run: {run_id}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class OntRawSignalRetentionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy: Literal["pod5_and_blow5", "blow5_only"]


@router.get("/ngs/basecall-devices")
async def ont_basecall_devices(execution_target_id: str | None = None) -> dict[str, Any]:
    """CPU or CUDA choices for Dorado basecalling on this host."""
    from services.ont_ngs_contract import basecall_device_options
    return basecall_device_options(execution_target_id=execution_target_id)


@router.post("/runs/{run_id}/generations/{observed_generation}/raw-signal/{representation_id}/restore-pod5", status_code=202)
async def ont_restore_pod5(
    run_id: str, observed_generation: int, representation_id: str,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Rebuild POD5 from a ready BLOW5 representation so it can be basecalled."""
    from database import OntRawSignalRepresentation
    from services import ont_pod5_restore
    representation = await session.get(OntRawSignalRepresentation, representation_id)
    if representation is None or representation.run_id != run_id or representation.observed_generation != observed_generation:
        raise HTTPException(status_code=404, detail="BLOW5 representation not found for this run generation")
    try:
        return await ont_pod5_restore.request_restore(representation)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/runs/{run_id}/generations/{observed_generation}/raw-signal/{representation_id}/restore-pod5")
async def ont_restore_pod5_status(run_id: str, observed_generation: int, representation_id: str) -> dict[str, Any]:
    from services import ont_pod5_restore
    status = ont_pod5_restore.restore_status(representation_id)
    if status.get("run_id") not in (None, run_id):
        raise HTTPException(status_code=404, detail="restore belongs to a different run")
    return status


@router.get("/raw-signal/retention")
async def ont_raw_signal_retention() -> dict[str, Any]:
    """Whether converted POD5 is kept beside its verified BLOW5."""
    return ont_raw_signal.retention_settings()


@router.put("/raw-signal/retention")
async def ont_set_raw_signal_retention(request: OntRawSignalRetentionRequest) -> dict[str, Any]:
    """Applies to conversions that finish after the change; existing files are untouched."""
    return ont_raw_signal.save_raw_signal_retention_policy(request.policy)


@router.get("/raw-signal/external-pod5-candidates")
async def ont_list_external_pod5_candidates() -> dict[str, Any]:
    """List path-opaque POD5 candidates from the single governed server root."""
    try:
        return {"candidates": ont_raw_signal.list_external_pod5_candidates()}
    except (OSError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail="external POD5 source is unavailable") from exc


@router.post("/raw-signal/external-pod5-candidates/register", status_code=201)
async def ont_register_external_pod5_candidate(
    request: OntExternalPod5CandidateRequest,
    session: AsyncSession = Depends(get_session),
    domain_session: AsyncSession = Depends(get_molbio_ngs_session),
) -> dict[str, Any]:
    """Register one governed POD5 candidate as a sealed, durable run generation."""
    try:
        result = await ont_raw_signal.register_external_pod5_candidate(
            session,
            domain_session,
            candidate_id=request.candidate_id,
            sample_id=request.sample_id,
            experiment_group=request.experiment_group,
        )
        await session.commit()
        return result
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="external POD5 candidate not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="external POD5 registration conflict") from exc
    except (OSError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail="external POD5 source is unavailable") from exc
    finally:
        if session.in_transaction():
            await session.rollback()


@router.post("/raw-signal/import", status_code=201)
async def ont_import_uploaded_raw_signal(
    request: OntRawSignalUploadRequest,
    session: AsyncSession = Depends(get_session),
    domain_session: AsyncSession = Depends(get_molbio_ngs_session),
) -> dict[str, Any]:
    try:
        result = await ont_raw_signal.import_uploaded_raw_signal(
            session, domain_session, **request.model_dump(),
        )
        await session.commit()
        return result
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="raw-signal upload not found") from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/raw-signal/external-runs", status_code=201)
async def ont_create_external_raw_signal_run(
    request: OntRawSignalExternalRunRequest,
    session: AsyncSession = Depends(get_session),
    domain_session: AsyncSession = Depends(get_molbio_ngs_session),
) -> dict[str, Any]:
    """Create one sealed external SLOW5/BLOW5/POD5 generation without invented ancestry."""
    try:
        result = await ont_raw_signal.create_external_run_registration(
            session,
            domain_session=domain_session,
            format=request.format,
            input_file_id=request.input_file_id,
            index_input_file_id=request.index_input_file_id,
            source_fidelity=request.source_fidelity,
            sample_id=request.sample_id,
            experiment_group=request.experiment_group,
        )
        await session.commit()
        return result
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="tracked input not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/runs/{run_id}/generations/{observed_generation}/raw-signal")
async def ont_get_raw_signal_capabilities(
    run_id: str,
    observed_generation: int,
    representation_preference: Literal["auto", "pod5", "blow5"] = Query("auto"),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Return independent, typed raw-signal readiness for one exact generation."""
    try:
        response = await ont_raw_signal.capabilities(
            session,
            run_id=run_id,
            observed_generation=observed_generation,
            preference=representation_preference,
        )
        return response
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown ONT run generation") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/runs/{run_id}/generations/{observed_generation}/raw-signal/external", status_code=201)
async def ont_register_external_raw_signal(
    run_id: str,
    observed_generation: int,
    request: OntRawSignalExternalRegisterRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Register external native evidence through opaque tracked input IDs."""
    try:
        result = await ont_raw_signal.register_external_source(
            session,
            run_id=run_id,
            observed_generation=observed_generation,
            format=request.format,
            input_file_id=request.input_file_id,
            index_input_file_id=request.index_input_file_id,
            source_fidelity=request.source_fidelity,
        )
        await session.commit()
        return result
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="run generation or tracked input not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/runs/{run_id}/generations/{observed_generation}/raw-signal/derive-blow5", status_code=202)
async def ont_request_blow5_derivation(
    run_id: str,
    observed_generation: int,
    request: OntRawSignalDerivationRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Create a durable fail-closed derivation request outside the HTTP worker."""
    try:
        result = await ont_raw_signal.request_blow5_derivation(
            session,
            run_id=run_id,
            observed_generation=observed_generation,
            source_representation_id=request.source_representation_id,
            consumer_id=request.consumer_id,
            preference=request.representation_preference,
        )
        await session.commit()
        return result
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown ONT run generation") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/runs/{run_id}/generations/{observed_generation}/raw-signal/waveforms", status_code=202)
async def ont_request_raw_signal_waveform(
    run_id: str,
    observed_generation: int,
    request: OntRawSignalWaveformRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        return await ont_raw_signal.request_waveform_lookup(
            session, run_id=run_id, observed_generation=observed_generation,
            representation_id=request.representation_id, read_id=request.read_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/raw-signal/waveforms/{lookup_id}")
async def ont_get_raw_signal_waveform(
    lookup_id: str,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        return await ont_raw_signal.get_waveform_lookup(session, lookup_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown raw-signal waveform lookup") from exc


@router.get("/raw-signal/sources")
async def ont_list_raw_signal_sources(
    experiment_group: str = Query(min_length=1, max_length=256),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Runs and imported files of one Project that hold raw signal. Reads BMS records only."""
    return {"sources": await ont_raw_signal.list_signal_sources(session, experiment_group=experiment_group)}


@router.get("/runs/{run_id}/generations/{observed_generation}/raw-signal/waveform-lookups")
async def ont_list_raw_signal_waveform_lookups(
    run_id: str, observed_generation: int, session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return {"lookups": await ont_raw_signal.list_waveform_lookups(
        session, run_id=run_id, observed_generation=observed_generation)}


@router.get("/runs/{run_id}/generations/{observed_generation}/raw-signal/{representation_id}/reads")
async def ont_list_raw_signal_reads(
    run_id: str, observed_generation: int, representation_id: str,
    offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=500),
    q: str | None = Query(None, max_length=128, pattern=r"^[A-Za-z0-9_.-]*$"),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Read IDs held by one ready indexed BLOW5, sorted and paged."""
    try:
        return await ont_raw_signal.list_representation_reads(
            session, run_id=run_id, observed_generation=observed_generation,
            representation_id=representation_id, offset=offset, limit=limit, query=q)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown raw-signal file") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/raw-signal/derivations/{job_id}/cancel", status_code=202)
async def ont_cancel_raw_signal_derivation(
    job_id: str,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Request durable cancellation without accepting process or path controls."""
    try:
        return await ont_raw_signal.cancel_derivation(session, job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown raw-signal derivation") from exc


@router.post("/runs/{run_id}/reconcile")
async def ont_reconcile_instrument_run(run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Reconcile a durable run from the bounded host-agent status snapshot only."""
    if payload:
        raise HTTPException(status_code=422, detail="instrument reconciliation accepts no browser-controlled fields")
    try:
        return await ont_run_control.reconcile_instrument_run(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT instrument run: {run_id}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/runs/{run_id}/handoff/plasmid-qc")
async def ont_handoff_plasmid_qc(run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Retired because a handoff descriptor contains server-only file paths.

    The submit endpoint below still builds this descriptor internally and passes
    it directly to the job-creation boundary; it must never serialize it back to
    the browser.
    """
    del run_id, payload
    raise HTTPException(
        status_code=410,
        detail="This endpoint no longer returns run-output paths. Submit plasmid QC through /runs/{id}/handoff/plasmid-qc/submit.",
    )


@router.post("/ngs/pooled-reference-assignment/submit", status_code=201)
@router.post("/ngs/pooled-reference-assignment/prepare")
async def ont_submit_pooled_reference_assignment(
    request: PooledReferenceAssignmentRequest,
    background_tasks: BackgroundTasks,
    http_request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Atomically stage receipts and launch one review-only pooled assignment."""
    try:
        return await submit_pooled_reference_assignment(
            prepare_only=http_request.url.path.endswith("/prepare"),
            session=session,
            request=request,
            background_tasks=background_tasks,
            http_request=http_request,
            response=response,
        )
    except PooledAssignmentError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc


async def _prepare_ont_ngs_workflow(
    workflow_id: str, request: OntNgsSubmitRequest,
    session: AsyncSession, molbio_ngs_session: AsyncSession,
) -> tuple[JobCreate, OntNgsSubmitRequest, str, str]:
    """Resolve current authority and publish or reuse only governed input snapshots."""
    managed_launch = None
    try:
        submitted = dict(request.params)
        if {"ont_input_provenance", "comparison_panel_binding"}.intersection(submitted):
            raise ValueError("ONT input provenance and comparison-panel bindings are server-controlled")
        caller_managed_evidence = sorted(
            ONT_MANAGED_REFERENCE_EVIDENCE_PARAMS.intersection(submitted)
        )
        if caller_managed_evidence:
            raise ValueError(
                "managed-reference evidence parameters are server-controlled: "
                + ", ".join(caller_managed_evidence)
            )
        if str(submitted.get("molbio_sequence_id") or "").strip():
            raise ValueError("molbio_sequence_id is not accepted at submission; submit a server-issued molbio_ngs_receipt_id")
        receipt_id = str(submitted.pop("molbio_ngs_receipt_id", "") or "").strip()
        panel_receipt_id = str(submitted.pop("ngs_comparison_panel_receipt_id", "") or "").strip()
        canonical_id = resolve_ont_workflow_alias(workflow_id)
        workflow_spec = get_ont_workflow_spec(canonical_id)
        if canonical_id in ONT_REFERENCE_REQUIRED_WORKFLOWS:
            if str(submitted.get("reference_fasta") or "").strip():
                raise ValueError(
                    "reference_fasta is server-controlled for reference-required NGS workflows; submit an immutable MolBio receipt"
                )
            if (not receipt_id and request.managed_reference is None
                    and canonical_id not in ONT_REFERENCE_OPTIONAL_WORKFLOWS):
                raise ValueError(
                    f"workflow {canonical_id!r} requires a server-issued molbio_ngs_receipt_id or exact managed-reference authority"
                )
        _validate_comparison_panel_launch(canonical_id, receipt_id, panel_receipt_id)
        if request.managed_reference is not None:
            expected_result_manifest_schema = await resolve_state_analysis_launch_policy(
                molbio_ngs_session,
                global_domain_experiment_id=request.managed_reference.global_domain_experiment_id,
                state_revision_id=request.managed_reference.molbio_ngs_state_revision_id,
                canonical_workflow_id=workflow_spec.workflow_id,
            )
            managed_launch = await resolve_managed_reference_for_launch(
                molbio_ngs_session,
                global_domain_experiment_id=request.managed_reference.global_domain_experiment_id,
                molbio_ngs_state_revision_id=request.managed_reference.molbio_ngs_state_revision_id,
                ngs_reference_revision_id=request.managed_reference.ngs_reference_revision_id,
                **({"launch_snapshot_id": request.managed_reference.launch_snapshot_id}
                   if request.managed_reference.launch_snapshot_id is not None else {}),
            )
            submitted.update(
                {
                    "reference_fasta": str(managed_launch.reference_fasta_path),
                    "global_domain_experiment_id": managed_launch.global_domain_experiment_id,
                    "molbio_ngs_state_revision_id": managed_launch.molbio_ngs_state_revision_id,
                    "ngs_reference_id": managed_launch.ngs_reference_id,
                    "ngs_reference_revision_id": managed_launch.ngs_reference_revision_id,
                    "ngs_reference_artifact_id": managed_launch.ngs_reference_artifact_id,
                    "state_membership_receipt_id": managed_launch.state_membership_receipt_id,
                    "selected_reference_sha256": managed_launch.selected_reference_sha256,
                    "expected_reference_fasta_sha256": managed_launch.expected_reference_fasta_sha256,
                    "managed_reference_snapshot_sha256": managed_launch.launch_snapshot_sha256,
                    "managed_reference_snapshot_size_bytes": managed_launch.launch_snapshot_size_bytes,
                    "expected_result_manifest_schema": expected_result_manifest_schema,
                }
            )
        if managed_launch is not None and managed_launch.topology in {"linear", "circular"}:
            submitted["reference_topology"] = managed_launch.topology
        receipt_authority = None
        panel_receipt_authority = None
        if receipt_id:
            receipt_authority = await validate_molbio_ngs_receipt(
                session, receipt_id=receipt_id
            )
            submitted["reference_fasta"] = receipt_authority.reference_snapshot_path
            saved_topology = receipt_reference_topology(receipt_authority)
            if saved_topology:
                submitted["reference_topology"] = saved_topology
        if panel_receipt_id:
            if receipt_authority is None:
                raise ValueError("comparison panel launch has no expected receipt authority")
            panel_receipt_authority = await validate_comparison_panel_receipt(
                session, receipt_id=panel_receipt_id, expected_receipt_id=receipt_id
            )
            staged = materialize_comparison_launch(
                expected_fasta=receipt_authority.reference_snapshot_path,
                expected_sha256=receipt_authority.reference_snapshot_sha256,
                panel_receipt=panel_receipt_authority,
                **({"comparison_launch_id": request.comparison_launch_id}
                   if request.comparison_launch_id is not None else {}),
            )
            submitted["reference_fasta"] = staged["reference_fasta"]
        retained = request.model_copy(deep=True)
        replay_fastq = None
        if request.fastq_snapshot is not None:
            if canonical_id != "ont_fastq_qc" or not submitted.get("fastq_path"):
                raise ValueError("FASTQ snapshot replay applies only to ordinary FASTQ QC")
            replay_fastq = await run_in_threadpool(
                ont_submission_trust.resolve_fastq_launch_custody,
                **request.fastq_snapshot.model_dump(), submitted_path=submitted["fastq_path"],
            )
            submitted["fastq_path"] = replay_fastq["fastq_path"]
        submit_request = request.model_copy(update={"params": submitted})
        if managed_launch is not None:
            job = _job_create_for_ont_submit(
                workflow_id,
                submit_request,
                trusted_server_params=ONT_MANAGED_REFERENCE_EVIDENCE_PARAMS,
                trusted_reference_fasta=managed_launch.reference_fasta_path,
            )
        else:
            job = _job_create_for_ont_submit(workflow_id, submit_request)
        if receipt_authority is not None:
            job.params["molbio_revision_binding"] = build_molbio_revision_binding(
                receipt_authority
            )
        if panel_receipt_authority is not None:
            job.params["comparison_panel_snapshot"] = staged["comparison_panel_snapshot"]
            job.params["comparison_panel_binding"] = {
                "panel_id": panel_receipt_authority.panel_id,
                "panel_version": panel_receipt_authority.panel_version,
                "panel_snapshot_sha256": panel_receipt_authority.panel_snapshot_sha256,
                "receipt_id": panel_receipt_authority.id,
                "task_input_root": staged["input_root"],
                "binding_source": "server_approved_panel_receipt",
            }
        if canonical_id == "ont_fastq_qc" and job.params.get("ont_input_mode") == "fastq":
            if replay_fastq is not None:
                job.params.update(replay_fastq)
            else:
                job.params = await run_in_threadpool(
                    ont_submission_trust.materialize_fastq_launch_custody, job.params,
                )
            provenance = job.params["ont_input_provenance"]
            retained.fastq_snapshot = OntFastqLaunchSnapshot.model_validate(
                ont_submission_trust.fastq_launch_snapshot_descriptor(job.params)
            )
            retained.params["fastq_path"] = provenance["submitted_path"]
        elif replay_fastq is not None:
            raise ValueError("FASTQ snapshot replay requires the ordinary FASTQ input branch")
        if job.params.get('ont_input_mode') == 'pod5':
            binding = await ont_raw_signal.retained_pod5_launch_binding(session, Path(job.params['pod5_dir']))
            if binding is not None:
                job.params['ont_input_provenance'].update(source='retained_pod5_generation', retained_pod5=binding)
        if managed_launch is not None:
            ont_submission_trust.verify_managed_reference_snapshot(job.params)
            retained.managed_reference = request.managed_reference.model_copy(update={
                "launch_snapshot_id": managed_launch.reference_fasta_path.parent.name,
            })
        if panel_receipt_authority is not None:
            retained.comparison_launch_id = Path(staged["input_root"]).name
        retained.name = job.name
        retained.execution_policy = ExecutionPolicy.model_validate(job.execution_policy.model_dump())
        retained.execution_plan_approval = None
    except OSError as exc:
        raise HTTPException(status_code=422, detail="retained ONT launch input is unavailable") from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DomainStateNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except MolBioNGSServiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return job, retained, receipt_id, panel_receipt_id


@router.post("/ngs/{workflow_id}/prepare", response_model=OntNgsPreparedReview, response_model_exclude_unset=True)
async def ont_prepare_ngs_workflow(
    workflow_id: str, request: OntNgsSubmitRequest,
    session: AsyncSession = Depends(get_session),
    molbio_ngs_session: AsyncSession = Depends(get_molbio_ngs_session),
) -> OntNgsPreparedReview:
    """Materialize stable selections without claiming receipts or inserting a Job."""
    from services.job_requests import _execution_plan_preview

    job, retained, _, _ = await _prepare_ont_ngs_workflow(workflow_id, request, session, molbio_ngs_session)
    try:
        preview = await run_in_threadpool(_execution_plan_preview, job)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return OntNgsPreparedReview(workflow_id=workflow_id, request=retained, preview=JobExecutionPlanPreview.model_validate(preview))


@router.post("/ngs/{workflow_id}/submit", response_model=JobResponse, status_code=201)
async def ont_submit_ngs_workflow(
    workflow_id: str,
    request: OntNgsSubmitRequest,
    background_tasks: BackgroundTasks,
    http_request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
    molbio_ngs_session: AsyncSession = Depends(get_molbio_ngs_session),
) -> JobResponse:
    """Submit an ONT/NGS Nextflow analysis job.

    This is the typed ONT product-family launch seam. It normalizes workflow
    aliases/defaults through the ONT registry, then delegates to the canonical
    job creation path so queueing, runtime policy, validation, and orchestrator
    behavior remain identical to other BioModStack jobs.
    """
    job, retained, receipt_id, panel_receipt_id = await _prepare_ont_ngs_workflow(
        workflow_id, request, session, molbio_ngs_session,
    )
    try:
        receipt = None
        panel_receipt = None
        # These claims and job insertion share one transaction. Every fallible
        # policy, snapshot, manifest, and job-shape check above is non-consuming.
        if receipt_id:
            receipt = await consume_molbio_ngs_receipt(
                session, receipt_id=receipt_id
            )
        if panel_receipt_id:
            panel_receipt = await consume_comparison_panel_receipt(
                session,
                receipt_id=panel_receipt_id,
                expected_receipt_id=receipt_id,
            )
        created = await _create_pipeline_job(
            job,
            background_tasks,
            session,
            experiment_session,
            response,
            http_request,
            commit=not receipt_id and not panel_receipt_id,
        )
        if receipt is not None:
            receipt.consumed_job_id = created.id
        if panel_receipt is not None:
            panel_receipt.consumed_job_id = created.id
        if receipt is not None or panel_receipt is not None:
            await session.commit()
    except Exception:
        await session.rollback()
        raise
    if retained.managed_reference is not None:
        public_params = dict(created.params)
        public_params.pop("reference_fasta", None)
        created = created.model_copy(update={"params": public_params})
    return created
@barcode_router.get("/{assignment_job_id}/pooled-assignment/manifest")
async def ont_get_pooled_assignment_manifest(
    assignment_job_id: str,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Read and revalidate one canonical immutable pooled manifest."""
    try:
        return await get_pooled_assignment_manifest(
            session, assignment_job_id=assignment_job_id
        )
    except PooledAssignmentError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc


@barcode_router.get("/{assignment_job_id}/pooled-assignment/targets")
async def ont_get_pooled_assignment_targets(
    assignment_job_id: str,
    session: AsyncSession = Depends(get_session),
    read_limit: int = Query(0, ge=0, le=1000, description="Explicit per-read inspection; zero keeps target polling unchanged."),
    read_offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    """Read target identities, optionally with one page of numerical observations."""
    try:
        return await get_pooled_assignment_targets(
            session, assignment_job_id=assignment_job_id,
            read_limit=read_limit, read_offset=read_offset,
        )
    except PooledAssignmentError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc


@barcode_router.post("/{assignment_job_id}/pooled-assignment/release", status_code=201)
@barcode_router.post("/{assignment_job_id}/pooled-assignment/release/prepare")
async def ont_release_pooled_assignment(
    assignment_job_id: str,
    request: PooledAssignmentReleaseRequest,
    background_tasks: BackgroundTasks,
    http_request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Atomically release selected reviewed targets into consensus-QC children."""
    try:
        return await release_pooled_assignment(
            prepare_only=http_request.url.path.endswith("/prepare"),
            session=session,
            assignment_job_id=assignment_job_id,
            request=request,
            background_tasks=background_tasks,
            http_request=http_request,
            response=response,
        )
    except PooledAssignmentError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc


@barcode_router.get("/{job_id}/barcode-units")
async def ont_list_barcode_units(
    job_id: str,
    http_request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """List every digest-verified unit from a completed authorized source job."""
    _, output_dir, manifest_sha256 = await _authorized_barcode_source(job_id, http_request, session)
    try:
        units = load_barcode_units(
            output_dir / "demux" / "demux_manifest.json",
            output_dir,
            expected_manifest_sha256=manifest_sha256,
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"job_id": job_id, "units": units}


@barcode_router.get("/{job_id}/barcode-units/{unit_id}")
async def ont_get_barcode_unit(
    job_id: str,
    unit_id: str,
    http_request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Return one exact digest-bound barcode unit after source-job authorization."""
    _, unit = await _authorized_barcode_unit(job_id, unit_id, http_request, session)
    return unit


@barcode_router.post("/{source_job_id}/barcode-batches", status_code=201)
@barcode_router.post("/{source_job_id}/barcode-batches/prepare")
async def ont_submit_barcode_batch(
    source_job_id: str,
    request: BarcodeBatchRequest,
    background_tasks: BackgroundTasks,
    http_request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Atomically create all intended barcode children from one completed demux."""
    source_job, output_dir, manifest_sha256 = await _authorized_barcode_source(
        source_job_id, http_request, session
    )
    try:
        return await create_barcoded_reference_set(
            prepare_only=http_request.url.path.endswith("/prepare"),
            session=session,
            source_job=source_job,
            source_root=output_dir,
            source_demux_manifest_sha256=manifest_sha256,
            request=request,
            background_tasks=background_tasks,
            http_request=http_request,
            response=response,
        )
    except BarcodeBatchError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc


@barcode_router.get("/{source_job_id}/reference-sets")
async def ont_list_reference_sets(
    source_job_id: str,
    http_request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """List immutable reference-set manifests for an authorized source demux."""
    await _authorized_barcode_source(source_job_id, http_request, session)
    try:
        return await list_reference_sets(session, source_job_id=source_job_id)
    except BarcodeBatchError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc


@barcode_router.get("/{source_job_id}/reference-sets/{reference_set_id}")
async def ont_get_reference_set(
    source_job_id: str,
    reference_set_id: str,
    http_request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Read one immutable reference-set manifest and its child bindings."""
    await _authorized_barcode_source(source_job_id, http_request, session)
    try:
        return await get_reference_set(
            session,
            source_job_id=source_job_id,
            reference_set_id=reference_set_id,
        )
    except BarcodeBatchError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc


@barcode_router.get("/{source_job_id}/reference-sets/{reference_set_id}/manifest")
async def ont_get_reference_set_manifest(
    source_job_id: str,
    reference_set_id: str,
    http_request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Read the canonical JSON payload of one immutable reference-set manifest."""
    result = await ont_get_reference_set(
        source_job_id=source_job_id,
        reference_set_id=reference_set_id,
        http_request=http_request,
        session=session,
    )
    return result["manifest"]


@barcode_router.post("/{job_id}/barcode-units/{unit_id}/submit", status_code=410)
async def ont_submit_barcode_unit(
    job_id: str,
    unit_id: str,
    request: OntBarcodeUnitSubmitRequest,
    background_tasks: BackgroundTasks,
    http_request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Retired: browser paths are never an authority for barcode submissions."""
    del job_id, unit_id, request, background_tasks, http_request, response, session
    raise HTTPException(
        status_code=410,
        detail="single barcode submission is retired; use the server-authorized barcode-batches endpoint",
    )


@router.post("/runs/{run_id}/handoff/plasmid-qc/submit", response_model=JobResponse, status_code=201)
async def ont_submit_plasmid_qc_from_run(
    run_id: str,
    payload: dict[str, Any],
    background_tasks: BackgroundTasks,
    http_request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
    molbio_ngs_session: AsyncSession = Depends(get_molbio_ngs_session),
) -> JobResponse:
    """Submit generic plasmid QC from a durable artifact and a one-time MolBio receipt."""
    allowed_fields = {
        "name",
        "params",
        "pinned_gpu",
        "molbio_ngs_receipt_id",
        "global_domain_experiment_id",
        "molbio_ngs_state_revision_id",
    }
    if not isinstance(payload, dict) or set(payload) - allowed_fields:
        raise HTTPException(status_code=422, detail="instrument handoff accepts only a name, tuning params, pinned_gpu, and molbio_ngs_receipt_id")
    name = payload.get("name")
    if name is not None and (not isinstance(name, str) or len(name.strip()) > 255):
        raise HTTPException(status_code=422, detail="Instrument handoff name must be text with at most 255 characters after trimming.")
    pinned_gpu = payload.get("pinned_gpu")
    if pinned_gpu is not None and (isinstance(pinned_gpu, bool) or not isinstance(pinned_gpu, int) or pinned_gpu < 0):
        raise HTTPException(status_code=422, detail="instrument handoff pinned_gpu must be a non-negative integer")
    try:
        extra_params = _instrument_handoff_tuning_params(payload.get("params"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    receipt_id = str(payload.get("molbio_ngs_receipt_id") or "").strip()
    if not receipt_id:
        raise HTTPException(status_code=422, detail="instrument handoff requires a server-issued molbio_ngs_receipt_id")
    global_domain_experiment_id = str(
        payload.get("global_domain_experiment_id") or ""
    ).strip()
    state_revision_id = str(payload.get("molbio_ngs_state_revision_id") or "").strip()
    if not global_domain_experiment_id or not state_revision_id:
        raise HTTPException(
            status_code=422,
            detail="instrument handoff requires an exact Domain Experiment and state revision",
        )
    try:
        receipt_authority = await validate_molbio_ngs_receipt(
            session, receipt_id=receipt_id
        )
        handoff = await ont_run_control.build_plasmid_qc_handoff(
            run_id,
            {"reference_fasta": receipt_authority.reference_snapshot_path},
        )
        observed_generation = handoff["params"].get(
            "source_instrument_observed_generation"
        )
        if (
            isinstance(observed_generation, bool)
            or not isinstance(observed_generation, int)
            or observed_generation < 1
        ):
            raise ValueError("instrument handoff lacks an exact observed generation")
        instrument_receipt = await attach_instrument_run_evidence(
            molbio_ngs_session,
            session,
            global_domain_experiment_id=global_domain_experiment_id,
            state_revision_id=state_revision_id,
            run_id=run_id,
            observed_generation=observed_generation,
            idempotency_key=(
                f"plasmid-qc-handoff:{global_domain_experiment_id}:"
                f"{state_revision_id}:{run_id}:{observed_generation}"
            ),
        )
        await molbio_ngs_session.commit()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT instrument run: {run_id}") from exc
    except DomainStateNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except MolBioNGSServiceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    submit_request = OntNgsSubmitRequest(
        name=(name or "ONT plasmid QC").strip(),
        params={**extra_params, **handoff["params"]},
        pinned_gpu=pinned_gpu,
        source_instrument_run_id=run_id,
    )
    try:
        job = _job_create_for_ont_submit(
            "ont_plasmid_qc",
            submit_request,
            trusted_server_params=frozenset(handoff["params"]).intersection(
                ONT_SERVER_CONTROLLED_PROVENANCE_PARAMS | ONT_SERVER_CONTROLLED_RUNTIME_PARAMS
            ),
            trusted_result_paths=frozenset({"fastq_path"}),
        )
        job.params["molbio_revision_binding"] = build_molbio_revision_binding(
            receipt_authority
        )
        job.params.update(
            {
                "global_domain_experiment_id": global_domain_experiment_id,
                "molbio_ngs_state_revision_id": state_revision_id,
                "ont_instrument_run_receipt_id": instrument_receipt.receipt_id,
                "ont_instrument_run_binding": {
                    "run_id": run_id,
                    "observed_generation": observed_generation,
                    "observation_sha256": instrument_receipt.content_digest,
                    "receipt_id": instrument_receipt.receipt_id,
                },
            }
        )
        # Final job creation is the sole consumer; claim and insert are one
        # transaction and any downstream error rolls both back.
        receipt = await consume_molbio_ngs_receipt(
            session, receipt_id=receipt_id
        )
        created = await _create_pipeline_job(
            job,
            background_tasks,
            session,
            experiment_session,
            response,
            http_request,
            commit=False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception:
        await session.rollback()
        raise
    receipt.consumed_job_id = created.id
    await session.commit()
    return created


@router.post("/runs/{run_id}/stop")
async def ont_stop_instrument_run(run_id: str, payload: OntStopRequest) -> dict[str, Any]:
    """Stop an active or paused run in MinKNOW. Data acquired so far is kept and sealed."""
    try:
        return await ont_run_control.stop_instrument_run(
            run_id,
            confirm_stop=payload.confirm_stop,
            data_action=payload.data_action,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT instrument run: {run_id}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/runs/{run_id}/pause")
async def ont_pause_instrument_run(run_id: str, payload: OntPauseRequest) -> dict[str, Any]:
    """Pause an active BMS-managed run in MinKNOW."""
    try:
        return await ont_run_control.pause_instrument_run(run_id, confirm_pause=payload.confirm_pause)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT instrument run: {run_id}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/runs/{run_id}/resume")
async def ont_resume_instrument_run(run_id: str, payload: OntResumeRequest) -> dict[str, Any]:
    """Resume a paused BMS-managed run in MinKNOW."""
    try:
        return await ont_run_control.resume_instrument_run(run_id, confirm_resume=payload.confirm_resume)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT instrument run: {run_id}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/runs/{run_id}/mux-scan")
async def ont_trigger_instrument_run_mux_scan(run_id: str, payload: OntMuxScanRequest) -> dict[str, Any]:
    """Trigger an immediate mux scan on an active BMS-managed run."""
    try:
        return await ont_run_control.trigger_instrument_run_mux_scan(
            run_id, confirm_mux_scan=payload.confirm_mux_scan
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT instrument run: {run_id}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/runs/{run_id}/run-until")
async def ont_get_instrument_run_until(run_id: str) -> dict[str, Any]:
    """Read active Run-Until criteria and progress for a BMS-managed run."""
    try:
        return await ont_run_control.get_instrument_run_until(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT instrument run: {run_id}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/runs/{run_id}/run-until")
async def ont_update_instrument_run_until(run_id: str, payload: OntRunUntilChoice) -> dict[str, Any]:
    """Update Run-Until stop/pause criteria live on a BMS-managed run."""
    try:
        return await ont_run_control.update_instrument_run_until(
            run_id, payload.model_dump(exclude_unset=True)
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT instrument run: {run_id}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.get("/runs/{run_id}/report")
async def ont_get_instrument_run_report(
    run_id: str,
    format: Literal["html", "json"] = Query("html"),
) -> dict[str, Any]:
    """Fetch official MinKNOW HTML or JSON run report for a BMS-managed run."""
    try:
        return await ont_run_control.get_instrument_run_report(run_id, report_format=format)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT instrument run: {run_id}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.get("/positions/{position}/minknow-runs")
async def ont_list_position_minknow_runs(position: str) -> dict[str, Any]:
    """List recent MinKNOW protocol runs on one position, cross-linked with BMS tracking."""
    try:
        return await ont_run_control.list_position_minknow_runs(position)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW run history is unavailable.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.get("/positions/{position}/minknow-runs/{minknow_run_id}/report")
async def ont_get_position_minknow_run_report(
    position: str,
    minknow_run_id: str,
    format: Literal["html", "json"] = Query("html"),
) -> dict[str, Any]:
    """Fetch official MinKNOW HTML or JSON run report for any MinKNOW run on a position."""
    try:
        return await ont_run_control.get_position_minknow_run_report(
            position, minknow_run_id, report_format=format
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown MinKNOW run: {minknow_run_id}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.get("/positions/{position}/active-run/live")
async def ont_get_position_active_run_live(
    position: str,
    include_channels: bool = Query(False),
) -> dict[str, Any]:
    """Read live telemetry for whichever run (BMS or external) is active on one position."""
    try:
        return await ont_run_control.get_position_active_run_live(
            position, include_channels=include_channels
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc


@router.post("/positions/{position}/active-run/pause")
async def ont_pause_position_active_run(position: str, payload: OntPauseRequest) -> dict[str, Any]:
    """Pause the active protocol run on one position (including externally started runs)."""
    try:
        return await ont_run_control.pause_position_active_run(position, confirm_pause=payload.confirm_pause)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/active-run/resume")
async def ont_resume_position_active_run(position: str, payload: OntResumeRequest) -> dict[str, Any]:
    """Resume the paused protocol run on one position (including externally started runs)."""
    try:
        return await ont_run_control.resume_position_active_run(position, confirm_resume=payload.confirm_resume)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/active-run/mux-scan")
async def ont_trigger_position_active_run_mux_scan(
    position: str,
    payload: OntMuxScanRequest,
) -> dict[str, Any]:
    """Trigger an immediate mux scan on the active protocol run on one position."""
    try:
        return await ont_run_control.trigger_position_active_run_mux_scan(
            position, confirm_mux_scan=payload.confirm_mux_scan
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/active-run/stop")
async def ont_stop_position_active_run(position: str, payload: OntStopRequest) -> dict[str, Any]:
    """Stop the active protocol run on one position (including externally started runs)."""
    try:
        return await ont_run_control.stop_position_active_run(
            position,
            confirm_stop=payload.confirm_stop,
            data_action=payload.data_action,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.get("/positions/{position}/active-run/run-until")
async def ont_get_position_active_run_until(position: str) -> dict[str, Any]:
    """Read Run-Until criteria and progress for the active run on one position."""
    try:
        return await ont_run_control.get_position_active_run_until(position)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/active-run/run-until")
async def ont_update_position_active_run_until(
    position: str,
    payload: OntRunUntilChoice,
) -> dict[str, Any]:
    """Update Run-Until stop/pause criteria live for the active run on one position."""
    try:
        return await ont_run_control.update_position_active_run_until(
            position, payload.model_dump(exclude_unset=True)
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/adopt-run", status_code=201)
async def ont_adopt_position_run(position: str, payload: OntAdoptRunRequest) -> dict[str, Any]:
    """Adopt an externally started MinKNOW run into the durable BMS run ledger and reconcile."""
    try:
        return await ont_run_control.adopt_minknow_run(position, payload.model_dump(exclude_unset=True))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position or MinKNOW run: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "Could not adopt MinKNOW run.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.get("/notifications")
async def ont_get_notifications() -> dict[str, Any]:
    """Fetch MinKNOW notifications and user messages."""
    try:
        return await asyncio.to_thread(ont_run_control.get_notifications)
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW notifications are unavailable.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/notifications/mark-read")
async def ont_mark_notifications_read(payload: OntNotificationsMarkReadRequest) -> dict[str, Any]:
    """Mark MinKNOW notifications as read."""
    try:
        return await asyncio.to_thread(ont_run_control.mark_notifications_read, payload.ids)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "Could not mark MinKNOW notifications as read.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.get("/positions/{position}/output-directories")
async def ont_get_position_output_directories(position: str) -> dict[str, Any]:
    """Return current MinKNOW output/reads/log directories for one position."""
    try:
        return await asyncio.to_thread(ont_run_control.get_position_output_directories, position)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW output directories are unavailable.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/reads-directory")
async def ont_set_position_reads_directory(
    position: str,
    payload: OntReadsDirectoryRequest,
) -> dict[str, Any]:
    """Set the MinKNOW reads output directory for one position (confined to allowed roots)."""
    try:
        return await asyncio.to_thread(
            ont_run_control.set_position_reads_directory,
            position,
            path=payload.path,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW could not update the reads directory.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/clear-history")
async def ont_clear_position_history(
    position: str,
    payload: OntClearHistoryRequest,
) -> dict[str, Any]:
    """Clear MinKNOW protocol history for explicit run IDs or all non-active runs."""
    try:
        return await asyncio.to_thread(
            ont_run_control.clear_position_protocol_history,
            position,
            protocol_ids=payload.protocol_ids,
            clear_all=payload.clear_all,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW could not clear protocol history.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/log-note")
async def ont_send_position_log_note(
    position: str,
    payload: OntLogNoteRequest,
) -> dict[str, Any]:
    """Write an operator log note to MinKNOW's user log stream."""
    try:
        return await asyncio.to_thread(
            ont_run_control.send_position_log_note,
            position,
            message=payload.message,
            severity=payload.severity,
            identifier=payload.identifier,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW could not record the operator log note.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/dump-state")
async def ont_dump_position_state(position: str) -> dict[str, Any]:
    """Trigger a MinKNOW device-state diagnostic dump into the control-server log."""
    try:
        return await asyncio.to_thread(ont_run_control.dump_position_state, position)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW could not dump device state.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/bias-voltage")
async def ont_set_position_bias_voltage(
    position: str,
    payload: OntBiasVoltageRequest,
) -> dict[str, Any]:
    """Set manual bias voltage (-300 to 300 mV) on one ONT position."""
    try:
        return await asyncio.to_thread(
            ont_run_control.set_position_bias_voltage,
            position,
            bias_voltage=payload.bias_voltage,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW could not set bias voltage.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/sample-rate")
async def ont_set_position_sample_rate(
    position: str,
    payload: OntSampleRateRequest,
) -> dict[str, Any]:
    """Set device sample rate (1000 to 20000 Hz) on one ONT position."""
    try:
        return await asyncio.to_thread(
            ont_run_control.set_position_sample_rate,
            position,
            sample_rate=payload.sample_rate,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW could not set sample rate.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/reset-settings")
async def ont_reset_position_device_settings(
    position: str,
    payload: OntConfirmResetSettingsRequest,
) -> dict[str, Any]:
    """Reset MinKNOW device settings on one position to boot defaults."""
    try:
        return await asyncio.to_thread(
            ont_run_control.reset_position_device_settings,
            position,
            confirm=payload.confirm,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW could not reset device settings.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.get("/positions/{position}/analysis-state")
async def ont_get_position_analysis_state(position: str) -> dict[str, Any]:
    """Read analysis and basecalling enabled state for one ONT position."""
    try:
        return await asyncio.to_thread(ont_run_control.get_position_analysis_state, position)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW analysis state is unavailable.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/positions/{position}/analysis-state")
async def ont_set_position_analysis_state(
    position: str,
    payload: OntAnalysisStateRequest,
) -> dict[str, Any]:
    """Enable or disable MinKNOW analysis pipeline for one ONT position."""
    try:
        return await asyncio.to_thread(
            ont_run_control.set_position_analysis_state,
            position,
            enable=payload.enable,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW could not update analysis state.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc
