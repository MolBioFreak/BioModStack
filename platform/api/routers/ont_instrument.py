"""ONT instrument and MinKNOW control API endpoints."""

from __future__ import annotations
import asyncio
import math
from datetime import datetime
from typing import (
    Annotated,
    Any,
    Literal,
)
from fastapi import (
    APIRouter,
    HTTPException,
    Query,
)
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)
from services import ont_run_control
from services.host_agent_client import HostAgentRequestError
from services.ont_device_control import _safe_host_error_detail

router = APIRouter()


def _raise_ont_host_error(exc: HostAgentRequestError, fallback: str) -> None:
    detail = _safe_host_error_detail(exc, fallback)
    status = exc.status_code if 400 <= exc.status_code < 500 else 502
    raise HTTPException(status_code=status, detail=detail) from exc

def _require_literal_true(value: bool) -> bool:
    if value is not True:
        raise ValueError("confirmation flag must be literal true")
    return value

_ConfirmTrue = Annotated[StrictBool, AfterValidator(_require_literal_true)]

class _StrictOntRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

class OntRestartRequest(_StrictOntRequest):
    confirm_restart: _ConfirmTrue
    force: StrictBool = False

class OntConfirmStartRequest(_StrictOntRequest):
    confirm_start: _ConfirmTrue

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

class OntFlowCellWashRequest(_StrictOntRequest):
    confirm_increment: _ConfirmTrue

class OntValidateReferenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    reference_path: str | None = Field(default=None, min_length=1, max_length=500)
    reference_molbio_sequence_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]{1,64}$")
    reference_molbio_revision_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]{1,64}$")
    bed_path: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def require_reference_source(self) -> "OntValidateReferenceRequest":
        if not self.reference_path and not self.reference_molbio_sequence_id:
            raise ValueError("Provide reference_path or reference_molbio_sequence_id")
        return self

class OntPauseRequest(_StrictOntRequest):
    confirm_pause: _ConfirmTrue

class OntResumeRequest(_StrictOntRequest):
    confirm_resume: _ConfirmTrue

class OntMuxScanRequest(_StrictOntRequest):
    confirm_mux_scan: _ConfirmTrue

class OntStopRequest(_StrictOntRequest):
    confirm_stop: _ConfirmTrue
    data_action: Literal["default", "finish_processing", "keep_all_data"] = "default"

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

class OntConfirmResetSettingsRequest(_StrictOntRequest):
    confirm: _ConfirmTrue

class OntAnalysisStateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    enable: StrictBool

class OntRunBarcodeSample(BaseModel):
    """Per-barcode alias and optional control type for MinKNOW sample labeling."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    barcode: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]{1,32}$")
    alias: str = Field(min_length=1, max_length=ont_run_control.BARCODE_ALIAS_MAX_LEN)
    sample_type: Literal["test_sample", "positive_control", "negative_control", "no_template_control"] | None = None

class OntRunBasecallingChoice(BaseModel):
    """Live basecalling picked from the choices the protocol option listed; no model names."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    enabled: StrictBool | None = None
    quality: str | None = Field(default=None, pattern=r"^[a-z]{2,12}$")
    model_version: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._-]{1,32}$")
    duplex: StrictBool | None = None
    modified_bases: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_]{1,40}$")]] | None = Field(default=None, max_length=8)
    min_qscore: float | None = Field(default=None, ge=ont_run_control.MIN_QSCORE_MIN, le=ont_run_control.MIN_QSCORE_MAX)
    min_duplex_qscore: float | None = Field(default=None, ge=ont_run_control.MIN_DUPLEX_QSCORE_MIN, le=ont_run_control.MIN_DUPLEX_QSCORE_MAX)
    min_read_length: Literal[20, 200, 1000] | None = None
    min_bases: StrictInt | None = Field(default=None, ge=0, le=10_000_000)
    max_bases: StrictInt | None = Field(default=None, ge=0, le=10_000_000)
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
    """Live MinKNOW alignment against an uploaded BMS reference or MolBio library sequence."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    reference_path: str | None = Field(default=None, min_length=1, max_length=500)
    reference_molbio_sequence_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]{1,64}$")
    reference_molbio_revision_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]{1,64}$")
    bed_path: str | None = Field(default=None, max_length=500)
    filter_unaligned: StrictBool | None = None

    @model_validator(mode="after")
    def require_reference_source(self) -> "OntRunAlignmentChoice":
        if not self.reference_path and not self.reference_molbio_sequence_id:
            raise ValueError("alignment requires reference_path or reference_molbio_sequence_id")
        return self

class OntRunAdaptiveSampling(BaseModel):
    """Adaptive sampling run by MinKNOW: mode, uploaded or MolBio-staged files, and channel/balance options."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    mode: Literal["enrich", "deplete", "barcode_balance"]
    reference_path: str | None = Field(default=None, max_length=500)
    reference_molbio_sequence_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]{1,64}$")
    reference_molbio_revision_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]{1,64}$")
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
    bulk_file_content: list[Annotated[str, Field(min_length=1, max_length=96)]] | None = Field(default=None, max_length=32)
    output_subdirectory: str | None = Field(default=None, pattern=rf"^[A-Za-z0-9._-]{{1,{ont_run_control.OUTPUT_SUBDIR_MAX_LEN}}}$")

    @field_validator("bulk_file_content")
    @classmethod
    def validate_bulk_content(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [ont_run_control.validate_bulk_file_content_entry(item) for item in value]

    @model_validator(mode="after")
    def reject_mutually_exclusive_batching(self) -> "OntRunOutputOptions":
        for prefix in ("pod5", "fastq", "bam"):
            if getattr(self, f"{prefix}_reads_per_file") is not None and getattr(self, f"{prefix}_bases_per_batch") is not None:
                raise ValueError(
                    f"{prefix}_reads_per_file and {prefix}_bases_per_batch are mutually exclusive in MinKNOW"
                )
        return self

class OntRunAutoHandoffConfig(BaseModel):
    """Optional post-run auto-handoff configuration stored with the run."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    enabled: StrictBool
    mode: Literal["plasmid_qc", "barcode_basecall"] = "plasmid_qc"
    workflow_preset: str | None = Field(default=None, min_length=1, max_length=64)
    reference_molbio_sequence_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]{1,64}$")
    reference_molbio_revision_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]{1,64}$")
    barcode: str | None = Field(default=None, min_length=1, max_length=64)

class OntSimulatedFlowCellRequest(BaseModel):
    """Attach or detach a simulated flow cell on a MinKNOW simulated position."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    action: Literal["connect", "disconnect"]
    flow_cell_id: str | None = Field(default=None, min_length=1, max_length=64)
    product_code: str | None = Field(default=None, min_length=1, max_length=64)
    asic_id_str: str | None = Field(default=None, min_length=1, max_length=64)
    adapter_id: str | None = Field(default=None, min_length=1, max_length=64)
    use_count: StrictInt | None = Field(default=None, ge=0, le=100)
    flow_cell_partner: str | None = Field(default=None, min_length=1, max_length=64)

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
    auto_handoff: OntRunAutoHandoffConfig | None = None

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
    """Validate uploaded or MolBio library reference FASTA/MMI and optional BED files against MinKNOW."""
    try:
        return await ont_run_control.validate_reference_inputs(
            reference_path=payload.reference_path,
            reference_molbio_sequence_id=payload.reference_molbio_sequence_id,
            reference_molbio_revision_id=payload.reference_molbio_revision_id,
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

@router.post("/positions/{position}/simulated-flow-cell")
async def ont_manage_simulated_flow_cell(
    position: str,
    payload: OntSimulatedFlowCellRequest,
) -> dict[str, Any]:
    """Attach or detach a simulated flow cell on a MinKNOW simulated position via DebugService."""
    try:
        return await asyncio.to_thread(
            ont_run_control.manage_simulated_flow_cell,
            position,
            payload.model_dump(exclude_none=True),
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW could not update simulated flow cell.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc

@router.get("/runs/{run_id}/output-files")
async def ont_browse_run_output_files(
    run_id: str,
    subpath: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=200, ge=1, le=1000),
) -> dict[str, Any]:
    """Browse files inside one BMS-managed run's MinKNOW output directory."""
    try:
        return await ont_run_control.browse_instrument_run_output_files(run_id, subpath=subpath, limit=limit)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT instrument run: {run_id}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW run output files are unavailable.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc

@router.get("/positions/{position}/active-run/output-files")
async def ont_browse_position_active_run_output_files(
    position: str,
    subpath: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=200, ge=1, le=1000),
) -> dict[str, Any]:
    """Browse files inside the active MinKNOW run's output directory on one position."""
    try:
        return await ont_run_control.browse_position_active_run_output_files(position, subpath=subpath, limit=limit)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW active run output files are unavailable.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc

@router.post("/runs/{run_id}/auto-handoff")
async def ont_configure_run_auto_handoff(
    run_id: str,
    payload: OntRunAutoHandoffConfig,
) -> dict[str, Any]:
    """Configure or toggle optional post-run auto-handoff on one BMS-managed run."""
    try:
        return await ont_run_control.configure_run_auto_handoff(run_id, payload.model_dump(exclude_none=True))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT instrument run: {run_id}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

@router.get("/basecaller")
async def ont_get_basecaller_introspection() -> dict[str, Any]:
    """Introspect live MinKNOW/Dorado basecaller server health, hardware, and post-processing jobs."""
    try:
        return await asyncio.to_thread(ont_run_control.get_basecaller_introspection)
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW basecaller introspection is unavailable.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc

@router.get("/analysis-workflows")
async def ont_get_analysis_workflows_introspection() -> dict[str, Any]:
    """Introspect MinKNOW AnalysisWorkflowsService proxy (/workflows)."""
    try:
        return await asyncio.to_thread(ont_run_control.get_analysis_workflows_introspection)
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW analysis workflows introspection is unavailable.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc

@router.get("/positions/{position}/calibration")
async def ont_get_position_calibration(position: str) -> dict[str, Any]:
    """Read ADC-to-pA calibration summary for one ONT position."""
    try:
        return await asyncio.to_thread(ont_run_control.get_position_calibration, position)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown ONT position: {position}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_ont_host_error(exc, "MinKNOW position calibration is unavailable.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc
