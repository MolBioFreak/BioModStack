"""Standalone API router for PyTorch Frustratometer."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_session
from experiment_database import get_experiment_session
from services.frustratometer.jobs import (
    MAX_UPLOAD_BYTES,
    analyze_loop_candidates,
    handoff_candidate,
    inspect_owned_structure,
    inspect_structure_bytes,
    list_published_candidates,
    load_frustratometer_job_output_root,
    reanalyze_job,
    resolve_job_artifact_file,
    resolve_job_structure_file,
    submit_standalone_analysis,
    submit_uploaded_analysis,
)
from services.frustratometer.reader import (
    FrustratometerReadError,
    apply_toolkit_summary_outputs,
    read_contact_mutations,
    read_contacts,
    read_density,
    read_residues,
    read_singleresidue_mutations,
    read_summary,
)
from services.frustratometer.settings import (
    DECOY_DISTRIBUTIONS,
    MODEL_ID,
    MODES,
    NATIVE_THRESHOLDS,
    default_settings,
    normalize_settings,
    parameter_schema,
    plan_cli_passes,
)

router = APIRouter(prefix="/api/frustratometer", tags=["frustratometer"])


class SettingsValidateRequest(BaseModel):
    settings: dict[str, Any] = Field(default_factory=dict)


class OwnedInspectRequest(BaseModel):
    target_pdb: str


class OwnedSubmitRequest(BaseModel):
    target_pdb: str
    settings: dict[str, Any] = Field(default_factory=dict)
    job_name: Optional[str] = None
    execution_target_id: Optional[str] = None
    launch_context_id: Optional[str] = None


class ReanalyzeRequest(BaseModel):
    settings: dict[str, Any] = Field(default_factory=dict)
    job_name: Optional[str] = None
    execution_target_id: Optional[str] = None
    launch_context_id: Optional[str] = None
    candidate_id: Optional[str] = None


class CandidateHandoffRequest(BaseModel):
    source_job_id: Optional[str] = None
    design_id: Optional[str] = None
    structure_path: Optional[str] = None
    settings: dict[str, Any] = Field(default_factory=dict)
    job_name: Optional[str] = None
    execution_target_id: Optional[str] = None
    launch_context_id: Optional[str] = None
    source_metadata: dict[str, Any] = Field(default_factory=dict)


class LoopCandidatesRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source_job_id: str
    design_ids: list[str] = Field(default_factory=list)
    names: list[str] = Field(default_factory=list)
    settings: dict[str, Any] = Field(default_factory=dict)
    job_name_prefix: Optional[str] = None
    execution_target_id: Optional[str] = None
    launch_context_id: Optional[str] = None
    idempotency_key: Optional[str] = Field(default=None, min_length=1, max_length=255)


class PathLoopCandidatesRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    design_ids: list[str] = Field(default_factory=list)
    names: list[str] = Field(default_factory=list)
    settings: dict[str, Any] = Field(default_factory=dict)
    job_name_prefix: Optional[str] = None
    execution_target_id: Optional[str] = None
    launch_context_id: Optional[str] = None
    idempotency_key: Optional[str] = Field(default=None, min_length=1, max_length=255)


def _parse_json_settings(raw: str | None) -> dict[str, Any]:
    if not raw or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(422, f"Invalid settings JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(422, "settings must be a JSON object")
    return parsed


async def _read_bounded_upload(upload: UploadFile) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"Structure exceeds maximum upload size of {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB")
        chunks.append(chunk)
    return b"".join(chunks)


@router.get("/settings")
async def get_settings_contract():
    return {
        "model_id": MODEL_ID,
        "defaults": default_settings(),
        "modes": list(MODES),
        "decoy_distributions": list(DECOY_DISTRIBUTIONS),
        "thresholds": NATIVE_THRESHOLDS,
        "schema": parameter_schema(),
    }


@router.post("/settings/validate")
async def validate_settings_endpoint(payload: SettingsValidateRequest):
    try:
        normalized = normalize_settings(payload.settings)
        passes = plan_cli_passes(normalized)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"settings": normalized, "passes": passes}


@router.post("/sources/inspect/upload")
async def inspect_upload_endpoint(file: UploadFile = File(...)):
    data = await _read_bounded_upload(file)
    try:
        return inspect_structure_bytes(data, file.filename or "structure.pdb")
    except (OSError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/sources/inspect/owned")
async def inspect_owned_endpoint(payload: OwnedInspectRequest):
    try:
        return inspect_owned_structure(payload.target_pdb)
    except (OSError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/jobs/upload")
async def submit_upload_job_endpoint(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    settings_json: Optional[str] = Form(default=None),
    job_name: Optional[str] = Form(default=None),
    execution_target_id: Optional[str] = Form(default=None),
    launch_context_id: Optional[str] = Form(default=None),
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    data = await _read_bounded_upload(file)
    settings = _parse_json_settings(settings_json)
    try:
        return await submit_uploaded_analysis(
            session,
            background_tasks,
            filename=file.filename or 'structure.pdb',
            payload=data,
            settings=settings,
            job_name=job_name,
            execution_target_id=execution_target_id,
            launch_context_id=launch_context_id,
            experiment_session=experiment_session,
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post('/jobs/owned')
async def submit_owned_job_endpoint(
    payload: OwnedSubmitRequest,
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    try:
        info = inspect_owned_structure(payload.target_pdb)
        return await submit_standalone_analysis(
            session,
            background_tasks,
            target_pdb=info['path'],
            settings=payload.settings,
            job_name=payload.job_name,
            execution_target_id=payload.execution_target_id,
            launch_context_id=payload.launch_context_id,
            source_kind='owned',
            experiment_session=experiment_session,
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post('/jobs/{job_id}/reanalyze')
async def reanalyze_job_endpoint(
    job_id: str,
    background_tasks: BackgroundTasks,
    payload: Optional[ReanalyzeRequest] = None,
    candidate_id: Optional[str] = Query(default=None),
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    from fastapi.params import Param
    req = payload or ReanalyzeRequest()
    q_cid = None if isinstance(candidate_id, Param) or candidate_id is None else str(candidate_id).strip() or None
    b_cid = None if req.candidate_id is None else str(req.candidate_id).strip() or None
    if q_cid and b_cid and q_cid != b_cid:
        raise HTTPException(422, "Conflicting candidate_id in request path/query and body")
    resolved_cid = q_cid or b_cid
    try:
        return await reanalyze_job(
            session,
            background_tasks,
            parent_job_id=job_id,
            candidate_id=resolved_cid,
            settings=req.settings,
            job_name=req.job_name,
            execution_target_id=req.execution_target_id,
            launch_context_id=req.launch_context_id,
            experiment_session=experiment_session,
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post('/jobs/{job_id}/candidates/{candidate_id}/reanalyze')
async def reanalyze_candidate_endpoint(
    job_id: str,
    candidate_id: str,
    background_tasks: BackgroundTasks,
    payload: Optional[ReanalyzeRequest] = None,
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    cleaned_cid = str(candidate_id or "").strip()
    if not cleaned_cid:
        raise HTTPException(404, "Completed candidate not found")
    return await reanalyze_job_endpoint(
        job_id=job_id,
        background_tasks=background_tasks,
        payload=payload,
        candidate_id=cleaned_cid,
        session=session,
        experiment_session=experiment_session,
    )


@router.post('/candidates/handoff')
async def handoff_candidate_endpoint(
    payload: CandidateHandoffRequest,
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    try:
        return await handoff_candidate(
            session,
            background_tasks,
            source_job_id=payload.source_job_id,
            design_id=payload.design_id,
            structure_path=payload.structure_path,
            settings=payload.settings,
            job_name=payload.job_name,
            execution_target_id=payload.execution_target_id,
            launch_context_id=payload.launch_context_id,
            source_metadata=payload.source_metadata,
            experiment_session=experiment_session,
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


def _format_loop_response(source_job_id: str, design_ids: list[str], jobs: list[Any]) -> dict[str, Any]:
    analyses = []
    for j in jobs:
        jparams = (getattr(j, 'params', None) if not isinstance(j, dict) else j.get('params')) or {}
        jid = getattr(j, 'id', None) if not isinstance(j, dict) else j.get('id')
        jname = getattr(j, 'name', None) if not isinstance(j, dict) else j.get('name')
        meta = jparams.get('source_metadata') or {}
        analyses.append({
            'job_id': jid,
            'design_id': jparams.get('source_design_id'),
            'candidate': meta.get('candidate_filename') or jname or jid,
        })
    return {
        'source_job_id': source_job_id,
        'loop_job_id': source_job_id,
        'selected_design_ids': list(design_ids),
        'selected_design_count': len(jobs),
        'count': len(jobs),
        'jobs': jobs,
        'launched_jobs': jobs,
        'analyses': analyses,
    }


@router.post('/jobs/loop-candidates')
async def analyze_loop_candidates_endpoint(
    payload: LoopCandidatesRequest,
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    try:
        jobs = await analyze_loop_candidates(
            session,
            background_tasks,
            source_job_id=payload.source_job_id,
            design_ids=payload.design_ids,
            names=payload.names,
            settings=payload.settings,
            job_name_prefix=payload.job_name_prefix,
            execution_target_id=payload.execution_target_id,
            launch_context_id=payload.launch_context_id,
            idempotency_key=payload.idempotency_key,
            experiment_session=experiment_session,
        )
        return _format_loop_response(payload.source_job_id, payload.design_ids, jobs)
    except (OSError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post('/jobs/{loop_job_id}/analyze-loop-candidates', status_code=202)
async def analyze_loop_candidates_by_path_endpoint(
    loop_job_id: str,
    payload: PathLoopCandidatesRequest,
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
    experiment_session: AsyncSession = Depends(get_experiment_session),
):
    try:
        jobs = await analyze_loop_candidates(
            session,
            background_tasks,
            source_job_id=loop_job_id,
            design_ids=payload.design_ids,
            names=payload.names,
            settings=payload.settings,
            job_name_prefix=payload.job_name_prefix,
            execution_target_id=payload.execution_target_id,
            launch_context_id=payload.launch_context_id,
            idempotency_key=payload.idempotency_key,
            experiment_session=experiment_session,
        )
        return _format_loop_response(loop_job_id, payload.design_ids, jobs)
    except (OSError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get('/jobs/{job_id}/fanout')
async def get_parent_fanout(job_id: str, session: AsyncSession = Depends(get_session)):
    return await list_published_candidates(session, job_id)


class SummaryRecomputeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    histogram_bins: int = Field(default=20, ge=2, le=200)
    shared_bins: bool = False

@router.get("/jobs/{job_id}/summary")
async def get_job_summary(
    job_id: str,
    hotspot_limit: int = Query(default=20, ge=1, le=200),
    histogram_bins: Optional[int] = Query(default=None, ge=2, le=200),
    shared_bins: Optional[bool] = Query(default=None),
    candidate_id: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    from fastapi.params import Param
    from services.analysis_registry import FRUSTRATOMETER_SUMMARY_ANALYSIS
    from services.analysis_runs import extract_stats_run, get_latest_job_analysis_run_for_scope, is_stats_toolkit_unavailable_run
    from services.stats_toolkit_client import STATS_TOOLKIT_UNAVAILABLE_REASON, StatsToolkitError, StatsToolkitUnavailableError, get_stats_toolkit_client
    hl = 20 if isinstance(hotspot_limit, Param) else int(hotspot_limit)
    hb = None if isinstance(histogram_bins, Param) else histogram_bins
    sb = None if isinstance(shared_bins, Param) else shared_bins
    cv = None if isinstance(candidate_id, Param) else candidate_id
    tjob, root = await load_frustratometer_job_output_root(session, job_id, cv)
    try:
        summary = await asyncio.to_thread(read_summary, root, hotspot_limit=hl)
    except FrustratometerReadError as exc:
        raise HTTPException(409, str(exc)) from exc
    ecand = "" if str(tjob.id) != str(job_id) else str(cv or "").strip()
    raw_p: dict[str, Any] = {"candidate_id": ecand}
    ek: set[str] = set()
    if hb is not None:
        raw_p["histogram_bins"] = int(hb); ek.add("histogram_bins")
    if sb is not None:
        raw_p["shared_bins"] = bool(sb); ek.add("shared_bins")
    run, _d, np_p, _ck, is_stale = await get_latest_job_analysis_run_for_scope(session, tjob, FRUSTRATOMETER_SUMMARY_ANALYSIS, raw_params=raw_p, explicit_option_keys=frozenset(ek))
    eb = int((np_p or {}).get("histogram_bins", 20))
    es = bool((np_p or {}).get("shared_bins", False))
    if run is not None:
        if run.status in {"queued", "running"}:
            apply_toolkit_summary_outputs(summary, None, stats_status=run.status, analysis_run_id=str(run.id), histogram_bins=eb, shared_bins=es)
        elif is_stats_toolkit_unavailable_run(run) or run.status == "failed":
            apply_toolkit_summary_outputs(summary, None, stats_status="unavailable", stats_unavailable_reason=STATS_TOOLKIT_UNAVAILABLE_REASON, analysis_run_id=str(run.id), histogram_bins=eb, shared_bins=es)
        elif run.status == "completed":
            sr = extract_stats_run(run)
            if sr and sr.get("run_id"):
                try:
                    ro = await asyncio.to_thread(get_stats_toolkit_client().read_run_outputs, str(sr["run_id"]))
                    run_summary_meta = (run.summary_json or {}).get("summary") if isinstance(run.summary_json, dict) else None
                    res_alt_truncated = (
                        run_summary_meta.get("per_residue_alternatives_truncated")
                        if isinstance(run_summary_meta, dict) and isinstance(run_summary_meta.get("per_residue_alternatives_truncated"), bool)
                        else None
                    )
                    apply_toolkit_summary_outputs(summary, ro if isinstance(ro, dict) else None, stats_status="ready", stats_run=sr, stale=is_stale, analysis_run_id=str(run.id), histogram_bins=eb, shared_bins=es, per_residue_alternatives_truncated=res_alt_truncated)
                except (StatsToolkitUnavailableError, StatsToolkitError):
                    apply_toolkit_summary_outputs(summary, None, stats_status="unavailable", stats_unavailable_reason=STATS_TOOLKIT_UNAVAILABLE_REASON, stats_run=sr, stale=is_stale, analysis_run_id=str(run.id), histogram_bins=eb, shared_bins=es)
            else:
                apply_toolkit_summary_outputs(summary, None, stats_status="ready", stale=is_stale, analysis_run_id=str(run.id), histogram_bins=eb, shared_bins=es)
    summary["job_id"] = tjob.id
    summary["job_status"] = tjob.status
    summary["job_name"] = tjob.name
    return summary

@router.post("/jobs/{job_id}/summary/recompute")
async def recompute_job_summary(
    job_id: str,
    payload: SummaryRecomputeRequest,
    candidate_id: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    from fastapi.params import Param
    from services.analysis_registry import FRUSTRATOMETER_SUMMARY_ANALYSIS
    from services.analysis_runs import request_job_analysis, serialize_analysis_run
    cv = None if isinstance(candidate_id, Param) else candidate_id
    tjob, _r = await load_frustratometer_job_output_root(session, job_id, cv)
    ecand = "" if str(tjob.id) != str(job_id) else str(cv or "").strip()
    try:
        run, hit = await request_job_analysis(session, tjob, FRUSTRATOMETER_SUMMARY_ANALYSIS, raw_params={"candidate_id": ecand, "histogram_bins": payload.histogram_bins, "shared_bins": payload.shared_bins}, force_refresh=True, requested_by="ui")
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return serialize_analysis_run(run, analysis_type=run.analysis_type, subject_kind="job", subject_id=str(tjob.id), params=run.params_json or {}, cache_hit=hit, include_result=False)

@router.get('/jobs/{job_id}/residues')
async def get_job_residues(
    job_id: str,
    chain: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
    include_rebuilt: bool = Query(default=True),
    candidate_id: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    _job, root = await load_frustratometer_job_output_root(session, job_id, candidate_id)
    try:
        return await asyncio.to_thread(read_residues, root, chain=chain, state=state, include_rebuilt=include_rebuilt)
    except FrustratometerReadError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get('/jobs/{job_id}/mutations')
async def get_job_mutations(
    job_id: str,
    chain: Optional[str] = Query(default=None),
    res_idx: Optional[int] = Query(default=None),
    auth_seq: Optional[int] = Query(default=None),
    candidate_id: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    _job, root = await load_frustratometer_job_output_root(session, job_id, candidate_id)
    try:
        return await asyncio.to_thread(read_singleresidue_mutations, root, chain=chain, res_idx=res_idx, auth_seq=auth_seq)
    except FrustratometerReadError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get('/jobs/{job_id}/contacts')
async def get_job_contacts(
    job_id: str,
    mode: str = Query(default='mutational'),
    chain: Optional[str] = Query(default=None),
    res_idx: Optional[int] = Query(default=None),
    state: Optional[str] = Query(default=None),
    welltype: Optional[str] = Query(default=None),
    min_abs_index: Optional[float] = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=500, ge=1, le=5000),
    candidate_id: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    _job, root = await load_frustratometer_job_output_root(session, job_id, candidate_id)
    try:
        return await asyncio.to_thread(
            read_contacts,
            root,
            mode=mode,
            chain=chain,
            res_idx=res_idx,
            state=state,
            welltype=welltype,
            min_abs_index=min_abs_index,
            offset=offset,
            limit=limit,
        )
    except FrustratometerReadError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get('/jobs/{job_id}/density')
async def get_job_density(
    job_id: str,
    mode: str = Query(default='mutational'),
    chain: Optional[str] = Query(default=None),
    candidate_id: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    _job, root = await load_frustratometer_job_output_root(session, job_id, candidate_id)
    try:
        return await asyncio.to_thread(read_density, root, mode=mode, chain=chain)
    except FrustratometerReadError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get('/jobs/{job_id}/contact-mutations')
async def get_job_contact_mutations(
    job_id: str,
    chain1: str = Query(...),
    res1: int = Query(...),
    chain2: str = Query(...),
    res2: int = Query(...),
    candidate_id: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    _job, root = await load_frustratometer_job_output_root(session, job_id, candidate_id)
    try:
        return await asyncio.to_thread(read_contact_mutations, root, chain1=chain1, res1=res1, chain2=chain2, res2=res2)
    except FrustratometerReadError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/jobs/{job_id}/structure")
async def download_job_structure(
    job_id: str,
    candidate_id: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    _job, path = await resolve_job_structure_file(session, job_id, candidate_id)
    media = "chemical/x-mmcif" if path.suffix.lower() in {".cif", ".mmcif"} else "chemical/x-pdb"
    return FileResponse(path=str(path), filename=path.name, media_type=media)


@router.get("/jobs/{job_id}/artifacts/{artifact_path:path}")
async def download_job_artifact(
    job_id: str,
    artifact_path: str,
    candidate_id: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    _job, path = await resolve_job_artifact_file(session, job_id, artifact_path, candidate_id)
    return FileResponse(path=str(path), filename=path.name, media_type="application/octet-stream")
