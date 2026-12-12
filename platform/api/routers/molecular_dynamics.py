from __future__ import annotations

from services.md import native_launch


import asyncio
import copy
import hashlib
import json
import os
from typing import Any, Literal, NoReturn
from pathlib import Path
import shutil
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database import Job, JobArtifact, MdAttemptSegment, MdCheckpoint, MdEvent, MdReplicaRun, MdRun, get_session
from experiment_database import experiment_session_factory
from scripts.bms_md.native_config import INPUT_FILE_FIELDS, NATIVE_JOB_SCHEMA
from services.global_experiments.launch_contexts import LaunchContextError
from schemas import ExecutionPolicy, JobCreate, JobResponse
from paths import get_results_dir
from services.stage_review import resolve_output_dir

from services.md.prediction_detours import MdPredictionDetour, save_prediction_detour, load_prediction_detour
from services.md.cancel_actuator import cancel_running_md_run
from services.md.chemistry_catalog import ChemistryCatalogError, get_chemistry_catalog
from services.md.feature_gate import molecular_dynamics_feature_enabled, require_molecular_dynamics_feature
from services.workflow_request_types import NativeWorkflowDependencyRequest
from services.md.launch_contract import (
    MDLaunchError,
    SERVER_RESOLVED_CHEMISTRY_FIELDS,
    normalize_md_job_spec,
    native_input_identity,
)
from services.md.chemistry_catalog import ChemistryProfileSelectionError
from services.md.pause_actuator import pause_running_md_run
from services.md.read_model import md_queue_snapshot, md_run_snapshot
from services.md.starting_structures import (
    MdLaunchIntent,
    MdNativeLaunchIntent, MdNativeLaunchPreview, MdGuidedNativeInput,
    MdLaunchSourceIdentity, compile_native_job_intent,
    MdLaunchPreview,
    MdLaunchPreviewRequest,
    MdLaunchRequest,
    PredictionSourceCandidatePage,
    StartingStructureError,
    StartingStructureInspectRequest,
    StartingStructureInspection,
    StartingStructureServerFilePage,
    StartingStructureSourceRef,
    compile_guided_md_job_v3,
    compile_launch_preview,
    normalize_typed_launch_settings,
    inline_filename,
    inspect_resolved_structure,
    list_server_files,
    open_resolved_structure_snapshot,
    prediction_source_candidates,
    publish_upload,
    read_resolved_structure,
    require_expected_sha256,
    resolved_runtime_path,
    resolve_source,
)
from services.md.state import (
    MdStateError,
    resume_run,
    retry_replica_attempt,
)

router = APIRouter(prefix="/api/molecular-dynamics", tags=["molecular-dynamics"])


def _require_md_feature() -> None:
    require_molecular_dynamics_feature("molecular_dynamics")


_MD_FEATURE_DEP = [Depends(_require_md_feature)]


@router.post("/prediction-detours", status_code=201, dependencies=_MD_FEATURE_DEP)
async def create_prediction_detour(payload: MdPredictionDetour, session: AsyncSession = Depends(get_session)):
    return {"id": await save_prediction_detour(payload, session)}


@router.get("/prediction-detours/{identity}", response_model=MdPredictionDetour, response_model_exclude_unset=True, dependencies=_MD_FEATURE_DEP)
async def read_prediction_detour(identity: str, session: AsyncSession = Depends(get_session)):
    return await load_prediction_detour(identity, session)


@router.get("/native-parameters", dependencies=_MD_FEATURE_DEP)
async def get_native_parameters() -> dict[str, Any]:
    """Discover the same versioned MDP metadata used by native authoring."""
    from scripts.bms_md.native_parameters import native_parameter_catalog

    return native_parameter_catalog()


class LifecycleCommand(BaseModel):
    expected_state_version: int = Field(ge=0)
    idempotency_key: str = Field(min_length=1, max_length=128)


class FailedLaunchDeleteCommand(BaseModel):
    expected_state_version: int = Field(ge=0)


class ResumeCommand(LifecycleCommand):
    pass


class RetryCommand(LifecycleCommand):
    replica_index: int = Field(ge=0, le=63)


def sanitize_materialized_v3_contract(contract: dict[str, Any]) -> dict[str, Any]:
    """Turn an immutable server-materialized bms.md.job.v3 contract back into a caller-safe request."""
    raw = copy.deepcopy({key: value for key, value in contract.items() if key != "engine_runtime"})
    raw["input"] = dict(raw.get("input") or {})
    for field in INPUT_FILE_FIELDS:
        raw["input"].pop(f"{field}_sha256", None)
        raw["input"].pop(f"{field}_bytes", None)
    raw["input"].pop("topology_closure", None)
    if isinstance(raw.get("windows"), list):
        for window in raw["windows"]:
            if isinstance(window, dict):
                window.pop("coordinates_sha256", None)
                window.pop("coordinates_bytes", None)
    if isinstance(raw.get("chemistry"), dict):
        raw["chemistry"] = dict(raw["chemistry"])
        for key in (*SERVER_RESOLVED_CHEMISTRY_FIELDS, "resolved_approved_packs"):
            raw["chemistry"].pop(key, None)
    return raw


async def _pre_replica_terminal_parent(session: AsyncSession, job_id: str) -> tuple[Job, MdRun]:
    job = (await session.execute(select(Job).where(Job.id == job_id).with_for_update())).scalar_one_or_none()
    run = await session.get(MdRun, job_id)
    if job is None or run is None or job.model_id != "molecular_dynamics" or job.mode != "simulate" or job.parent_job_id is not None:
        raise HTTPException(status_code=409, detail={"code": "MD_PARENT_REQUIRED", "message": "MD parent job is required"})
    children = await session.scalar(select(func.count(Job.id)).where(Job.parent_job_id == job_id))
    replicas = await session.scalar(select(func.count(MdReplicaRun.id)).where(MdReplicaRun.md_job_id == job_id))
    artifacts = await session.scalar(select(func.count(JobArtifact.id)).where(JobArtifact.owner_job_id == job_id))
    checkpoints = await session.scalar(
        select(func.count(MdCheckpoint.id))
        .select_from(MdCheckpoint)
        .join(MdAttemptSegment, MdCheckpoint.segment_id == MdAttemptSegment.id)
        .join(MdReplicaRun, MdAttemptSegment.replica_run_id == MdReplicaRun.id)
        .where(MdReplicaRun.md_job_id == job_id, MdCheckpoint.accepted.is_(True))
    )
    if run.phase not in {"failed", "cancelled"} or any((children, replicas, artifacts, checkpoints)):
        raise HTTPException(status_code=409, detail={"code": "MD_PRE_REPLICA_TERMINAL_REQUIRED", "message": "Only a terminal MD parent with no replicas, children, artifacts, or checkpoints is eligible."})
    return job, run


def _canonical_failed_launch_root(job: Job) -> Path:
    """Return a safe direct child of the configured Development results root."""
    root = get_results_dir().expanduser().resolve()
    output = resolve_output_dir(job.output_dir)
    if output is None:
        raise HTTPException(status_code=409, detail={"code": "MD_OUTPUT_ROOT_INVALID", "message": "The failed launch has no canonical result root."})
    try:
        resolved = output.expanduser().resolve(strict=False)
    except OSError as exc:
        raise HTTPException(status_code=409, detail={"code": "MD_OUTPUT_ROOT_INVALID", "message": "The failed launch result root is unsafe."}) from exc
    if output.is_symlink() or resolved.parent != root or resolved == root:
        raise HTTPException(status_code=409, detail={"code": "MD_OUTPUT_ROOT_INVALID", "message": "The failed launch result root is not a canonical Development results child."})
    return resolved


def _trusted_reorchestration_input_resolver(job: Job, contract: dict[str, Any]):
    """Admit only digest-bound snapshots owned by this failed MD result root."""
    root = _canonical_failed_launch_root(job)
    input_root_path = root / "inputs"
    if input_root_path.is_symlink():
        raise HTTPException(status_code=409, detail={"code": "MD_REORCHESTRATE_INPUT_INVALID", "message": "The failed launch input snapshot root is unsafe."})
    try:
        input_root = input_root_path.resolve(strict=True)
    except OSError as exc:
        raise HTTPException(status_code=409, detail={"code": "MD_REORCHESTRATE_INPUT_INVALID", "message": "The failed launch input snapshot root is missing."}) from exc
    if not input_root.is_dir() or input_root.parent != root:
        raise HTTPException(status_code=409, detail={"code": "MD_REORCHESTRATE_INPUT_INVALID", "message": "The failed launch input snapshot root is not job-owned."})

    admitted: dict[str, tuple[str, str, int]] = {}
    input_value = contract.get("input")
    input_contract: dict[str, Any] = input_value if isinstance(input_value, dict) else {}
    for field in INPUT_FILE_FIELDS:
        value = input_contract.get(field)
        if not isinstance(value, str) or not value.strip():
            continue
        source = Path(value)
        if source.is_symlink():
            raise HTTPException(status_code=409, detail={"code": "MD_REORCHESTRATE_INPUT_INVALID", "message": f"The failed launch {field} snapshot is unsafe."})
        try:
            resolved = source.resolve(strict=True)
        except OSError as exc:
            raise HTTPException(status_code=409, detail={"code": "MD_REORCHESTRATE_INPUT_INVALID", "message": f"The failed launch {field} snapshot is missing."}) from exc
        if not resolved.is_file() or not resolved.is_relative_to(input_root):
            raise HTTPException(status_code=409, detail={"code": "MD_REORCHESTRATE_INPUT_INVALID", "message": f"The failed launch {field} snapshot is not job-owned."})
        expected_sha = input_contract.get(f"{field}_sha256")
        expected_bytes = input_contract.get(f"{field}_bytes")
        digest = hashlib.sha256()
        size = 0
        with resolved.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
                size += len(chunk)
        if (
            not isinstance(expected_sha, str)
            or type(expected_bytes) is not int
            or expected_sha != digest.hexdigest()
            or expected_bytes != size
        ):
            raise HTTPException(status_code=409, detail={"code": "MD_REORCHESTRATE_INPUT_INVALID", "message": f"The failed launch {field} snapshot digest no longer matches its durable contract."})
        admitted[value] = (str(resolved), expected_sha, expected_bytes)

    if not admitted:
        raise HTTPException(status_code=409, detail={"code": "MD_REORCHESTRATE_INPUT_INVALID", "message": "The failed launch has no admissible immutable input snapshot."})

    def resolve(value: str) -> str:
        admitted_entry = admitted.get(value)
        if admitted_entry is None:
            raise HTTPException(status_code=409, detail={"code": "MD_REORCHESTRATE_INPUT_INVALID", "message": "Re-orchestration requested an input outside the failed launch snapshot."})
        admitted_path, expected_sha, expected_bytes = admitted_entry
        candidate = Path(admitted_path)
        digest = hashlib.sha256()
        size = 0
        with candidate.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
                size += len(chunk)
        if digest.hexdigest() != expected_sha or size != expected_bytes:
            raise HTTPException(status_code=409, detail={"code": "MD_REORCHESTRATE_INPUT_INVALID", "message": "The failed launch input snapshot changed during re-orchestration."})
        return admitted_path

    return resolve


def _state_http_error(exc: MdStateError) -> NoReturn:
    status = 404 if exc.code.endswith("NOT_FOUND") else 409
    raise HTTPException(status_code=status, detail={"code": exc.code, "message": str(exc)}) from exc


@router.get("/capabilities")
def molecular_dynamics_capabilities() -> dict:
    view = native_launch._catalog_view_or_503()
    profiles = view.list_profiles()
    selectable = [profile["id"] for profile in profiles if profile["states"]["selectable"]]
    return {
        "schema": "bms.md.capabilities.v1",
        "feature_enabled": molecular_dynamics_feature_enabled(),
        "experimental": True,
        "contract_schemas": [NATIVE_JOB_SCHEMA],
        "catalog_schema": "bms.md.chemistry-profile.v1",
        "catalog_digest": view.catalog_digest,
        "automatic_preparation": {
            "available": bool(selectable),
            "selectable_profile_ids": selectable,
            "scope_limited": True,
        },
        "runtime_probe": view.public_probe_summary(),
        "public_refresh_supported": False,
    }


@router.get("/chemistry-profiles", dependencies=_MD_FEATURE_DEP)
def list_molecular_dynamics_chemistry_profiles() -> dict:
    view = native_launch._catalog_view_or_503()
    profiles = view.list_profiles()
    return {
        "schema": "bms.md.chemistry-profile-inventory.v1",
        "catalog_digest": view.catalog_digest,
        "profiles": profiles,
        "selectable_profile_ids": [
            profile["id"] for profile in profiles if profile["states"]["selectable"]
        ],
        "count": len(profiles),
        "bounded": True,
    }


@router.get("/chemistry-profiles/{profile_id}", dependencies=_MD_FEATURE_DEP)
def get_molecular_dynamics_chemistry_profile(profile_id: str) -> dict:
    view = native_launch._catalog_view_or_503()
    profile = view.get_profile(profile_id)
    if profile is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "MD_CHEMISTRY_PROFILE_UNKNOWN",
                "message": f"Unknown molecular-dynamics chemistry profile: {profile_id}",
            },
        )
    return profile


def _starting_structure_profile(profile_id: str | None) -> dict[str, Any] | None:
    if profile_id is None:
        return None
    try:
        catalog = get_chemistry_catalog()
        view = catalog.view()
    except (AttributeError, ChemistryCatalogError) as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "MD_LAUNCH_SERVICE_UNAVAILABLE",
                "message": "The molecular-dynamics chemistry catalog is unavailable.",
            },
        ) from exc
    return view.get_profile(profile_id)


@router.post(
    "/starting-structures/inspect",
    response_model=StartingStructureInspection,
    dependencies=_MD_FEATURE_DEP,
)
async def inspect_starting_structure(
    request: StartingStructureInspectRequest,
    session: AsyncSession = Depends(get_session),
) -> StartingStructureInspection:
    resolved = None
    try:
        resolved = await resolve_source(request.source_ref, session)
        profile = _starting_structure_profile(request.chemistry_profile_id)
        return await asyncio.to_thread(
            inspect_resolved_structure,
            resolved,
            chemistry_profile_id=request.chemistry_profile_id,
            profile=profile,
        )
    except StartingStructureError as exc:
        native_launch._starting_structure_http_error(exc)
    finally:
        if resolved is not None:
            resolved.close()


@router.post(
    "/starting-structures/upload",
    response_model=StartingStructureInspection,
    status_code=201,
    dependencies=_MD_FEATURE_DEP,
)
async def upload_starting_structure(
    file: UploadFile = File(...),
) -> StartingStructureInspection:
    try:
        def _publish_and_inspect() -> StartingStructureInspection:
            resolved = publish_upload(
                filename=str(file.filename or ""),
                file_object=file.file,
            )
            try:
                return inspect_resolved_structure(resolved)
            finally:
                resolved.close()

        return await asyncio.to_thread(_publish_and_inspect)
    except StartingStructureError as exc:
        native_launch._starting_structure_http_error(exc)
    finally:
        await file.close()


@router.get(
    "/starting-structures/server-files",
    response_model=StartingStructureServerFilePage,
    dependencies=_MD_FEATURE_DEP,
)
def browse_starting_structure_server_files(
    search: str = Query(default="", max_length=256),
    cursor: str | None = Query(default=None, min_length=1, max_length=256),
    limit: int = Query(default=24, ge=1, le=50),
) -> StartingStructureServerFilePage:
    try:
        return list_server_files(search=search, cursor=cursor, limit=limit)
    except StartingStructureError as exc:
        native_launch._starting_structure_http_error(exc)


@router.get(
    "/starting-structures/{source_kind}/{source_id}/content",
    dependencies=_MD_FEATURE_DEP,
)
async def starting_structure_content(
    source_kind: Literal[
        "rcsb", "design", "upload", "managed_fixture", "prior_md_input", "server_file", "candidate", "cm_candidate"
    ],
    source_id: str,
    expected_sha256: str = Query(pattern=r"^[0-9a-f]{64}$"),
    selection: str | None = Query(default=None, max_length=8192),
    cm_candidate_id: str | None = Query(default=None, min_length=1, max_length=256),
    session: AsyncSession = Depends(get_session),
) -> Response:
    resolved = None
    try:
        expected = require_expected_sha256(expected_sha256)
        try:
            if selection:
                source_ref = StartingStructureSourceRef.model_validate_json(selection)
            elif cm_candidate_id is not None:
                source_ref = StartingStructureSourceRef(kind=source_kind, id=source_id, cm_candidate_id=cm_candidate_id)
            else:
                source_ref = StartingStructureSourceRef(kind=source_kind, id=source_id)
        except ValueError as exc:
            raise StartingStructureError("MD_STARTING_STRUCTURE_SOURCE_INVALID", "Invalid exact source selection.") from exc
        if (
            source_ref.kind != source_kind
            or source_ref.id != source_id
            or (cm_candidate_id is not None and source_ref.cm_candidate_id != cm_candidate_id)
        ):
            raise StartingStructureError("MD_STARTING_STRUCTURE_SOURCE_ID_MISMATCH", "Selection differs from content owner.", status_code=409)
        resolved = await resolve_source(source_ref, session)
        snapshot = await asyncio.to_thread(
            open_resolved_structure_snapshot,
            resolved,
            expected_sha256=expected,
        )
        filename = inline_filename(resolved.label, snapshot.canonical_suffix)
        return StreamingResponse(
            snapshot.iter_chunks(),
            media_type=snapshot.media_type,
            headers={
                "Content-Disposition": f'inline; filename="{filename}"',
                "Content-Length": str(snapshot.size_bytes),
                "ETag": f'"sha256:{snapshot.sha256}"',
                "Cache-Control": "private, max-age=31536000, immutable",
                "X-Content-Type-Options": "nosniff",
            },
        )
    except StartingStructureError as exc:
        native_launch._starting_structure_http_error(exc)
    finally:
        if resolved is not None:
            resolved.close()


async def _compile_typed_preview(
    intent: MdLaunchIntent,
    session: AsyncSession,
) -> tuple[MdLaunchPreview, Any, dict[str, Any]]:
    await native_launch._validate_preview_launch_context(intent)
    resolved = await resolve_source(intent.source_ref, session)
    try:
        view, profile = native_launch._typed_launch_chemistry(intent)
        preview = compile_launch_preview(
            intent=intent,
            resolved=resolved,
            profile=profile,
            current_catalog_digest=view.catalog_digest,
        )
        if intent.execution_target_id:
            from component_runtime import SourceIdentity, digest
            from services.nextflow import build_selected_execution_plan
            from services.remote_execution.bundle import current_source_identity, RemoteBundleError
            normalized = await native_launch.normalize_md_provision_request(intent, session)
            try:
                source = SourceIdentity(*current_source_identity())
            except RemoteBundleError as exc:
                raise StartingStructureError('MD_REMOTE_SOURCE_UNAVAILABLE',
                    'Committed BMS source identity is unavailable.', status_code=503) from exc
            plan = build_selected_execution_plan(
                model_id=normalized.model_id, mode=normalized.mode,
                entrypoint=normalized.entrypoint, requested=normalized.requested_params,
                effective=normalized.effective_params, metadata_settings=normalized.effective_params,
                native_parameters={'input_bindings': normalized.input_bindings},
                source_identity=source)
            preview.execution_plan = plan.to_dict()
            preview.preview_digest = digest({'native_preview_digest': preview.preview_digest,
                                            'execution_plan': preview.execution_plan})
            if not plan.complete:
                raise StartingStructureError('MD_REMOTE_PLAN_UNSUPPORTED',
                    'Selected shared MD execution plan is incomplete: ' + '; '.join(row.reason for row in plan.blockers),
                    status_code=422)
        return preview, resolved, profile or {}
    except Exception:
        resolved.close()
        raise


@router.post(
    "/launch-preview",
    response_model=MdLaunchPreview | MdNativeLaunchPreview,
    dependencies=_MD_FEATURE_DEP,
)
async def preview_typed_md_launch(
    request: MdLaunchPreviewRequest,
    session: AsyncSession = Depends(get_session),
) -> MdLaunchPreview | MdNativeLaunchPreview:
    resolved = None
    try:
        if isinstance(request.intent, MdNativeLaunchIntent):
            preview, resolved, _resolver = await native_launch._compile_native_preview(request.intent, session)
            return preview
        preview, resolved, _profile = await _compile_typed_preview(request.intent, session)
        return preview
    except (MDLaunchError, ChemistryProfileSelectionError) as exc:
        raise HTTPException(status_code=getattr(exc, "status_code", 422), detail={"code": exc.code, "message": str(exc)}) from exc
    except StartingStructureError as exc:
        native_launch._starting_structure_http_error(exc)
    except LaunchContextError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    finally:
        if resolved is not None:
            resolved.close()


@router.post(
    "/launch",
    response_model=JobResponse,
    status_code=201,
    dependencies=_MD_FEATURE_DEP,
)
async def launch_typed_md_job(
    request: MdLaunchRequest,
    session: AsyncSession = Depends(get_session),
) -> JobResponse:
    resolved = None
    try:
        if isinstance(request.intent, MdNativeLaunchIntent):
            return await native_launch._launch_native_md_job(request, session)
        preview, resolved, profile = await _compile_typed_preview(request.intent, session)
        if preview.preview_digest != request.preview_digest:
            raise StartingStructureError(
                "MD_LAUNCH_PREVIEW_STALE",
                "The molecular-dynamics launch preview is stale.",
                status_code=409,
            )
        source_token = f"bms-md-starting-structure:{uuid.uuid4()}"
        md_job_spec = compile_guided_md_job_v3(
            preview=preview,
            profile=profile,
            job_id="assigned-by-server",
            source_token=source_token,
        )
        expected_sha256 = preview.source.sha256

        def trusted_source_resolver(value: str) -> str:
            if value == "bms-md-starting-structure:original" and resolved.original_runtime_path:
                return resolved.original_runtime_path
            if value != source_token:
                raise MDLaunchError(
                    "MD_INPUT_PATH_FORBIDDEN",
                    "Typed MD launch requested an untrusted starting-structure token.",
                    status_code=403,
                )
            current = read_resolved_structure(resolved)
            if current.sha256 != expected_sha256:
                raise MDLaunchError(
                    "MD_STARTING_STRUCTURE_CHANGED",
                    "The starting-structure bytes changed during launch materialization.",
                    status_code=409,
                )
            return resolved_runtime_path(resolved)

        from services.job_submission import submit_job
        from services.job_submission import TypedMdProjectLaunch

        source_provenance = {
            **copy.deepcopy(resolved.source_provenance or {}),
            "source_ref": preview.source.source_ref.model_dump(mode="json"),
            "source_sha256": expected_sha256,
        }
        params = {"md_job_spec": md_job_spec, "md_source_provenance": source_provenance,
                  "intent": request.intent.model_dump(mode="json")}
        if resolved.producer_job_id:
            from services.md.starting_structures import md_lineage_params
            producer_job = (
                await session.get(Job, resolved.producer_job_id)
                if not source_provenance.get("lineage_root_job_id")
                else None
            )
            lineage = md_lineage_params(resolved, source_provenance, producer_job=producer_job)
            if lineage.get("lineage_root_job_id") and not source_provenance.get("lineage_root_job_id"):
                source_provenance["lineage_root_job_id"] = lineage["lineage_root_job_id"]
            params.update(lineage)
        job_data = JobCreate(
            name=request.intent.name,
            model_id="molecular_dynamics",
            mode="simulate",
            # Keep coordinator/replica topology separate from scientific ancestry.
            parent_job_id=None,
            params=params,
            launch_context_id=request.intent.launch_context_id,
            execution_target_id=request.intent.execution_target_id,
            execution_policy=request.intent.execution_policy,
        )
        call_kwargs = {
            "_md_output_creation": {},
            "_md_input_resolver": trusted_source_resolver,
        }
        if request.intent.execution_target_id:
            from component_runtime import canonical_bytes
            from services.job_requests import ApprovedExecutionPlan
            call_kwargs['_approved_execution_plan'] = ApprovedExecutionPlan(
                canonical_bytes(job_data.model_dump(mode='json')),
                canonical_bytes({'approval_digest': preview.preview_digest,
                    'plan': preview.execution_plan, 'admissible': True,
                    'deferred_preparation': [], 'blockers': []}))
        if request.intent.launch_context_id is None:
            return await submit_job(
                job_data,
                BackgroundTasks(),
                session,
                **call_kwargs,
            )
        typed_project_launch = TypedMdProjectLaunch(
            request_schema_version=request.schema_version,
            intent=copy.deepcopy(request.intent.model_dump(mode="json")),
            preview=copy.deepcopy(preview.model_dump(mode="json")),
            preview_digest=request.preview_digest,
            md_job_spec=copy.deepcopy(md_job_spec),
            source_token=source_token,
            source_params=copy.deepcopy({key: value for key, value in params.items() if key != "md_job_spec"}),
        )
        async with experiment_session_factory() as experiment_session:
            return await submit_job(
                job_data,
                BackgroundTasks(),
                session,
                experiment_session=experiment_session,
                _typed_md_project_launch=typed_project_launch,
                **call_kwargs,
            )
    except (MDLaunchError, ChemistryProfileSelectionError) as exc:
        raise HTTPException(status_code=getattr(exc, "status_code", 422), detail={"code": exc.code, "message": str(exc)}) from exc
    except StartingStructureError as exc:
        native_launch._starting_structure_http_error(exc)
    except LaunchContextError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    finally:
        if resolved is not None:
            resolved.close()


@router.get(
    "/prediction-jobs/{job_id}/source-candidates",
    response_model=PredictionSourceCandidatePage,
    dependencies=_MD_FEATURE_DEP,
)
async def list_prediction_source_candidates(
    job_id: str,
    cursor: str | None = Query(default=None, min_length=1, max_length=512),
    limit: int = Query(default=24, ge=1, le=24),
    session: AsyncSession = Depends(get_session),
) -> PredictionSourceCandidatePage:
    try:
        return await prediction_source_candidates(
            session,
            job_id=job_id,
            cursor=cursor,
            limit=limit,
        )
    except StartingStructureError as exc:
        native_launch._starting_structure_http_error(exc)


@router.get("/runs", dependencies=_MD_FEATURE_DEP)
async def list_md_runs(
    limit: int = Query(default=25, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
) -> dict:
    return await md_queue_snapshot(session, limit=limit)


@router.get("/runs/{job_id}", dependencies=_MD_FEATURE_DEP)
async def get_md_run(job_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    payload = await md_run_snapshot(session, job_id)
    if payload is None:
        raise HTTPException(status_code=404, detail={"code": "MD_RUN_NOT_FOUND", "message": "MD run was not found"})
    return payload


@router.post("/runs/{job_id}/pause", dependencies=_MD_FEATURE_DEP)
async def pause_md_run(job_id: str, command: LifecycleCommand,
                       session: AsyncSession = Depends(get_session)) -> dict:
    try:
        await pause_running_md_run(
            session,
            job_id=job_id,
            expected_version=command.expected_state_version,
            idempotency_key=command.idempotency_key,
        )
        await session.commit()
    except MdStateError as exc:
        if exc.code in {"MD_PAUSE_ACTUATION_FAILED", "MD_PAUSE_CHECKPOINT_INVALID"}:
            await session.commit()
        else:
            await session.rollback()
        _state_http_error(exc)
    payload = await md_run_snapshot(session, job_id)
    if payload is None:
        raise HTTPException(status_code=404, detail={"code": "MD_RUN_NOT_FOUND", "message": "MD run was not found"})
    return payload


@router.post("/runs/{job_id}/resume", dependencies=_MD_FEATURE_DEP)
async def resume_md_run(job_id: str, command: ResumeCommand,
                        session: AsyncSession = Depends(get_session)) -> dict:
    try:
        segments = await resume_run(
            session, job_id=job_id, expected_version=command.expected_state_version,
            idempotency_key=command.idempotency_key,
        )
        await session.commit()
    except MdStateError as exc:
        if exc.code == "MD_RESUME_ACTUATION_FAILED":
            await session.commit()
        else:
            await session.rollback()
        _state_http_error(exc)
    return {"schema": "bms.md.resume-receipt.v1", "job_id": job_id,
            "segment_ids": [segment.id for segment in segments]}


@router.post("/runs/{job_id}/cancel", dependencies=_MD_FEATURE_DEP)
async def cancel_md_run(job_id: str, command: LifecycleCommand,
                        session: AsyncSession = Depends(get_session)) -> dict:
    try:
        await cancel_running_md_run(
            session,
            job_id=job_id,
            expected_version=command.expected_state_version,
            idempotency_key=command.idempotency_key,
        )
        await session.commit()
    except MdStateError as exc:
        if exc.code == "MD_CANCEL_ACTUATION_FAILED":
            await session.commit()
        else:
            await session.rollback()
        _state_http_error(exc)
    payload = await md_run_snapshot(session, job_id)
    if payload is None:
        raise HTTPException(status_code=404, detail={"code": "MD_RUN_NOT_FOUND", "message": "MD run was not found"})
    return payload


@router.post("/runs/{job_id}/retry", dependencies=_MD_FEATURE_DEP)
async def retry_md_replica(job_id: str, command: RetryCommand,
                           session: AsyncSession = Depends(get_session)) -> dict:
    try:
        replica = await retry_replica_attempt(
            session, job_id=job_id, replica_index=command.replica_index,
            expected_version=command.expected_state_version,
            idempotency_key=command.idempotency_key,
        )
        await session.commit()
    except MdStateError as exc:
        await session.rollback(); _state_http_error(exc)
    parent = await session.get(Job, job_id)
    event = await session.scalar(select(MdEvent).where(MdEvent.idempotency_key == command.idempotency_key))
    detail = dict(event.payload or {})
    transport = detail.get('shared_retry_receipt') or detail.get('pending_transport_receipt') or {}
    return {
        "schema": "bms.md.retry-receipt.v1",
        "state": 'accepted' if detail.get('shared_retry_receipt') else 'queued',
        "component_id": (transport.get('component_id') if detail.get('shared_retry_receipt') else
                         transport.get('child_job_id') if transport.get('replacement') else
                         transport.get('component_id') or transport.get('child_job_id')),
        "operation_id": command.idempotency_key, "job_id": job_id,
        "execution_target_id": parent.execution_target_id,
        "execution_policy": ExecutionPolicy.from_params(parent.params).model_dump(mode="json"),
        "replica_run_id": replica.id, "child_job_id": replica.child_job_id,
        "replica_index": replica.replica_index, "attempt": replica.attempt,
    }


@router.post("/runs/{job_id}/reorchestrate", status_code=201, dependencies=_MD_FEATURE_DEP)
async def reorchestrate_failed_md_run(job_id: str, command: LifecycleCommand,
                                      session: AsyncSession = Depends(get_session)) -> dict:
    """Create a fresh MD root from an eligible failed pre-replica v3 launch."""
    existing = await session.scalar(select(MdEvent).where(MdEvent.idempotency_key == command.idempotency_key))
    if existing is not None:
        if existing.md_job_id != job_id or existing.event_type != "reorchestrate" or existing.expected_state_version != command.expected_state_version:
            raise HTTPException(status_code=409, detail={"code": "MD_EVENT_CONFLICT", "message": "Idempotency key belongs to a different MD operation."})
        return {"schema": "bms.md.reorchestrate-receipt.v1", "job_id": job_id, "new_job_id": existing.payload.get("new_job_id"), "replayed": True}
    output_creation: dict[str, Any] = {}
    try:
        parent, run = await _pre_replica_terminal_parent(session, job_id)
        if run.state_version != command.expected_state_version:
            raise HTTPException(status_code=409, detail={"code": "MD_STATE_VERSION_CONFLICT", "message": "MD state changed; refresh and retry."})
        raw = sanitize_materialized_v3_contract(dict(run.normalized_request or {}))
        if raw.get("schema") != NATIVE_JOB_SCHEMA:
            raise HTTPException(status_code=409, detail={"code": "MD_REORCHESTRATE_CONTRACT_INVALID", "message": "Only a materialized MD v3 launch can be re-orchestrated."})
        new_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"bms-md-reorchestrate:{job_id}:{command.idempotency_key}"))
        from fastapi import BackgroundTasks
        from services.job_submission import submit_job
        lineage_root = parent.lineage_root_job_id or parent.id
        source_stage_key = parent.stage_mode or parent.child_stage or parent.mode
        input_resolver = _trusted_reorchestration_input_resolver(parent, dict(run.normalized_request or {}))
        job_data = JobCreate(name=parent.name, model_id="molecular_dynamics", mode="simulate", params={
                "md_job_spec": raw,
                "lineage_root_job_id": lineage_root,
                "source_stage_job_id": parent.id,
                "source_stage_family": parent.stage_family,
                "source_stage_mode": source_stage_key,
            }, pinned_gpu=None if parent.execution_target_id else parent.pinned_gpu,
               execution_target_id=parent.execution_target_id,
               execution_policy=ExecutionPolicy.from_params(parent.params),
               parent_job_id=None, child_stage=None, batch_id=None, batch_name=None,
               sequence_length=None, launch_context_id=None)
        approved_plan = None
        if parent.execution_target_id:
            from component_runtime import canonical_bytes
            from services.job_requests import ApprovedExecutionPlan
            from services.remote_execution.manifest_store import hydrate_execution_plan_approval
            try:
                approved = hydrate_execution_plan_approval(
                    (parent.provenance or {}).get('execution_plan_approval'),
                    require_plan=True,
                ) or {}
            except ValueError:
                approved = {}
            if not approved.get('approval_digest') or not isinstance(approved.get('plan'), dict):
                raise HTTPException(status_code=409, detail='Remote MD re-orchestration requires its retained approved plan; launch a new typed preview')
            approved_plan = ApprovedExecutionPlan(canonical_bytes(job_data.model_dump(mode='json')),
                canonical_bytes({'approval_digest': approved['approval_digest'], 'plan': approved['plan'],
                    'admissible': approved['plan'].get('complete') is True,
                    'deferred_preparation': [], 'blockers': approved['plan'].get('blockers', [])}))
        created = await submit_job(
            job_data, BackgroundTasks(), session, _preallocated_job_id=new_id, _commit=False,
            _md_output_creation=output_creation, _md_input_resolver=input_resolver,
            _approved_execution_plan=approved_plan,
        )
        new_job = await session.get(Job, created.id)
        new_run = await session.get(MdRun, created.id)
        if new_job is None or new_run is None:
            raise HTTPException(status_code=409, detail={"code": "MD_REORCHESTRATE_FAILED", "message": "The new MD root was not durably materialized."})
        if parent.execution_target_id:
            new_job.execution_source_revision = parent.execution_source_revision
            new_job.execution_source_tree = parent.execution_source_tree
        source_input = (run.normalized_request or {}).get("input") or {}
        new_input = (new_run.normalized_request or {}).get("input") or {}
        for field in INPUT_FILE_FIELDS:
            if field not in source_input:
                continue
            if (
                new_input.get(f"{field}_sha256") != source_input.get(f"{field}_sha256")
                or new_input.get(f"{field}_bytes") != source_input.get(f"{field}_bytes")
            ):
                raise HTTPException(status_code=409, detail={"code": "MD_REORCHESTRATE_INPUT_INVALID", "message": f"The new {field} snapshot does not match the failed launch contract."})
        provenance = dict(new_job.provenance or {})
        provenance["reorchestrated_from_job_id"] = job_id
        new_job.provenance = provenance
        result = await session.execute(update(MdRun).where(MdRun.job_id == job_id, MdRun.state_version == command.expected_state_version).values(state_version=command.expected_state_version + 1))
        if result.rowcount != 1:
            raise HTTPException(status_code=409, detail={"code": "MD_STATE_VERSION_CONFLICT", "message": "MD state changed; refresh and retry."})
        session.add(MdEvent(id=str(uuid.uuid4()), md_job_id=job_id, idempotency_key=command.idempotency_key, event_type="reorchestrate", expected_state_version=command.expected_state_version, resulting_state_version=command.expected_state_version + 1, payload={"new_job_id": new_id}))
        await session.commit()
        return {"schema": "bms.md.reorchestrate-receipt.v1", "job_id": job_id, "new_job_id": new_id, "replayed": False}
    except HTTPException:
        await session.rollback()
        if output_creation.get("created") and isinstance(output_creation.get("path"), Path):
            shutil.rmtree(output_creation["path"], ignore_errors=True)
        raise
    except Exception as exc:
        await session.rollback()
        if output_creation.get("created") and isinstance(output_creation.get("path"), Path):
            shutil.rmtree(output_creation["path"], ignore_errors=True)
        raise HTTPException(status_code=409, detail={"code": "MD_REORCHESTRATE_FAILED", "message": "MD re-orchestration could not be completed."}) from exc


@router.delete("/runs/{job_id}/failed-launch", dependencies=_MD_FEATURE_DEP)
async def delete_failed_md_launch(job_id: str, command: FailedLaunchDeleteCommand,
                                  session: AsyncSession = Depends(get_session)) -> dict:
    job, run = await _pre_replica_terminal_parent(session, job_id)
    if run.state_version != command.expected_state_version:
        raise HTTPException(status_code=409, detail={"code": "MD_STATE_VERSION_CONFLICT", "message": "MD state changed; refresh and retry."})
    # Acquire an atomic CAS claim on MdRun before touching the filesystem so two
    # concurrent delete/reorchestrate requests cannot race on the output directory.
    cas_claim = await session.execute(
        update(MdRun)
        .where(MdRun.job_id == job_id, MdRun.state_version == command.expected_state_version)
        .values(state_version=command.expected_state_version + 1)
    )
    if cas_claim.rowcount != 1:
        await session.rollback()
        raise HTTPException(status_code=409, detail={"code": "MD_STATE_VERSION_CONFLICT", "message": "MD state changed; refresh and retry."})
    root = _canonical_failed_launch_root(job)
    quarantine: Path | None = None
    if root.exists():
        quarantine = root.parent / f".bms-md-delete-{root.name}-{uuid.uuid4().hex}"
        os.replace(root, quarantine)
        if quarantine.is_symlink() or not quarantine.is_dir():
            os.replace(quarantine, root)
            await session.rollback()
            raise HTTPException(status_code=409, detail={"code": "MD_OUTPUT_ROOT_CHANGED", "message": "The failed launch result root changed during deletion."})
    try:
        from metric_models import delete_design_metrics_for_job_ids, delete_job_metrics_for_job_ids
        await delete_design_metrics_for_job_ids(session, [job_id])
        await delete_job_metrics_for_job_ids(session, [job_id])
        await session.delete(job)
        await session.commit()
    except Exception:
        await session.rollback()
        if quarantine is not None and quarantine.exists() and not root.exists():
            os.replace(quarantine, root)
        raise
    output_deleted = True
    if quarantine is not None:
        try:
            shutil.rmtree(quarantine)
        except OSError:
            # The authoritative path is already quarantined and cannot be
            # mistaken for a live run.  Report cleanup truthfully for repair.
            output_deleted = False
    return {
        "schema": "bms.md.failed-launch-delete.v1",
        "job_id": job_id,
        "deleted": True,
        "output_deleted": output_deleted,
    }
