"""ONT/NGS analysis workflow preparation, submission, and barcode-unit endpoints."""

from __future__ import annotations
import re
from pathlib import Path
from typing import Any
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from database import (
    Job,
    current_launch_context_id,
    get_session,
)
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
from paths import get_allowed_roots, get_molbio_ngs_reference_root
from schemas import (
    ExecutionPolicy,
    JobCreate,
    JobResponse,
)
from services.job_requests import JobExecutionPlanPreview
from starlette.concurrency import run_in_threadpool
from services import (
    alignment_access,
    ont_raw_signal,
    ont_run_control,
    ont_submission_trust,
)
from services.ont_barcode_batches import (
    BarcodeBatchError,
    BarcodeBatchRequest,
    create_barcoded_reference_set,
    get_reference_set,
    list_reference_sets,
)
from services.ont_barcode_units import (
    load_barcode_unit,
    load_barcode_units,
)
from services.ont_pooled_reference_assignment import (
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
    job_create_for_ont_submit as _ont_job_create_for_submit,
    mode_for_ont_workflow as _mode_for_ont_workflow,
    safe_ont_job_name as _safe_ont_job_name,
    validate_ont_input_contract as _validate_ont_input_contract,
)

router = APIRouter()
barcode_router = APIRouter()


def _job_create_for_ont_submit(*args: Any, **kwargs: Any) -> JobCreate:
    kwargs.setdefault("confine_path", _confine_submitted_path)
    kwargs.setdefault("fasta_identity", normalized_fasta_sequence_identity)
    return _ont_job_create_for_submit(*args, **kwargs)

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

@router.get("/ngs/basecall-devices")
async def ont_basecall_devices(execution_target_id: str | None = None) -> dict[str, Any]:
    """CPU or CUDA choices for Dorado basecalling on this host."""
    from services.ont_ngs_contract import basecall_device_options
    return basecall_device_options(execution_target_id=execution_target_id)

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
            raw_ref = str(submitted.get("reference_fasta") or "").strip()
            managed_ref_allowed = False
            if raw_ref:
                try:
                    ref_root = get_molbio_ngs_reference_root().resolve()
                    ref_candidate = Path(raw_ref).expanduser().resolve(strict=True)
                    ref_candidate.relative_to(ref_root)
                    if ref_candidate.is_file():
                        submitted["reference_fasta"] = str(ref_candidate)
                        managed_ref_allowed = True
                except (OSError, ValueError):
                    managed_ref_allowed = False
                if not managed_ref_allowed:
                    raise ValueError(
                        "reference_fasta is server-controlled for reference-required NGS workflows; submit an immutable MolBio receipt"
                    )
            if (not receipt_id and request.managed_reference is None
                    and not managed_ref_allowed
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
