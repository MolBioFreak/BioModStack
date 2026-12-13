"""
Analytics API router - Aggregated metrics and batch comparisons.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.params import Param
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, desc
from sqlalchemy.orm import defer
from typing import List, Dict, Any, Optional
import hashlib
import json
from pydantic import BaseModel, Field

from services.scientific_analytics import MetricState, MetricDescriptor, MetricSource, ScientificCohort, owning_jobs, projection, persisted_projection, revision_for_job, partition, native_scalar_owner
from database import get_session, Job, Design
from services.analysis_registry import (
    COHORT_STRUCTURAL_COMPARE_ANALYSIS,
    JOB_CORRELATION_MATRIX_ANALYSIS,
    JOB_METRIC_SUMMARY_ANALYSIS,
    SELECTION_BATCH_SUMMARY_ANALYSIS,
    SELECTION_METRIC_SUMMARY_ANALYSIS,
    STRUCTURAL_CROSS_ANALYSIS_V1,
    STRUCTURAL_SURFACE_V1,
)
from services.analysis_runs import (
    extract_stats_run,
    get_analysis_run_by_id,
    get_latest_job_analysis_run_for_scope,
    get_matching_job_analysis_run,
    is_stats_toolkit_unavailable_run,
    load_analysis_result,
    request_selection_analysis,
    serialize_analysis_run,
    validate_job_analysis_request,
)
from services.stats_toolkit_client import STATS_TOOLKIT_UNAVAILABLE_REASON, StatsToolkitUnavailableError
from services.result_contracts import resolve_result_contract
from schemas import JobResponse

router = APIRouter()

# --- Schemas ---

class MetricDistribution(BaseModel):
    min: float
    max: float
    avg: float
    median: float
    std_dev: Optional[float] = None
    q1: Optional[float] = None
    q3: Optional[float] = None
    iqr: Optional[float] = None
    count: Optional[int] = None
    histogram_bins: List[float] = []
    histogram_counts: List[int] = []

class ScatterPoint(BaseModel):
    x: float
    y: float
    id: str

class JobAnalytics(BaseModel):
    scientific_cohorts: List[ScientificCohort] = []
    job_id: str
    design_count: int
    metrics: Dict[str, Optional[MetricDistribution]] | None
    correlations: Dict[str, List[ScatterPoint]] | None
    pipeline_summary: Dict[str, Any]
    analysis_run_id: Optional[str] = None
    stats_run: Optional[Dict[str, Any]] = None
    stats_status: Optional[str] = None
    stale: bool = False
    reason: Optional[str] = None
    histogram_bins: Optional[int] = None
    shared_bins: Optional[bool] = None

class DesignMetricPoint(BaseModel):
    model_config = {"extra": "forbid"}
    contract_revision: int | None = None
    source_job_id: str | None = None
    cohort_key: str | None = None
    metric_states: Dict[str, MetricState] | None = None
    metric_descriptors: Dict[str, MetricDescriptor] | None = None
    metric_sources: Dict[str, MetricSource | None] | None = None
    publication_state: MetricState | None = None
    id: str
    name: str
    metrics: Dict[str, float]

class BatchAnalytics(BaseModel):
    scientific_cohorts: List[ScientificCohort] = []
    job_ids: List[str]
    metrics_summary: Dict[str, Dict[str, float]]  # metric -> {job_id -> avg}
    common_metrics: List[str]
    run_id: Optional[str] = None
    selection_signature: Optional[str] = None
    stats_run: Optional[Dict[str, Any]] = None
    stats_status: Optional[str] = None
    reason: Optional[str] = None

class SelectionSummaryRequest(BaseModel):
    design_ids: List[str] = []
    job_ids: List[str] = []
    selection_signature: Optional[str] = None
    histogram_bins: int = 10
    shared_bins: bool = False
    force_refresh: bool = False


# --- Helpers ---

def extract_metrics(designs: List[Design]) -> Dict[str, List[float]]:
    """Extract all available numerical metrics from designs."""
    metrics = {
        "plddt_overall": [],
        "plddt_binder": [],
        "pae_overall": [],
        "pae_interaction": [],
        "rmsd_binder": [],
        "rmsd_overall": [],
        "mpnn_score": [],
        "conf_score": [],
        "ptm": [],
        "iptm": [],
        "ipsae": [],
        "ipsae_min": [],
        "pdockq": [],
        "pdockq2": [],
        "lis": [],
        "ranking_score": [],
        "buried_sasa": [],
        "interface_ddg": [],
        "rog": [],
        "ligand_iptm": [],
        "affinity_score": [],
        "binder_probability": [],
        "fampnn_psce": [],
        "maturation_interface_score": [],
        "maturation_rmsd": [],
        "maturation_delta_interface": [],
        "maturation_selected_interface_score": [],
        "maturation_selected_rmsd": [],
        "maturation_nonselected_rmsd": [],
        "ppiflow_objective_score": [],
        "ppiflow_primary_loop_rmsd": [],
        "frustration_high_count": [],
        "frustration_min_count": [],
        "frustration_pct_high": [],
    }
    
    for d in designs:
        capabilities = resolve_result_contract(
            review_profile_id=d.review_profile_id,
        ).viewer_capabilities
        has_interface = "complex_interface_metrics" in capabilities
        has_antibody = "antibody_backbone_metrics" in capabilities
        has_sequence = "sequence_design_metrics" in capabilities
        has_ppiflow = "ppiflow_maturation_metrics" in capabilities
        if d.plddt_overall is not None: metrics["plddt_overall"].append(d.plddt_overall)
        if has_interface and d.plddt_binder is not None: metrics["plddt_binder"].append(d.plddt_binder)
        if d.pae_overall is not None: metrics["pae_overall"].append(d.pae_overall)
        if has_interface and d.pae_interaction is not None: metrics["pae_interaction"].append(d.pae_interaction)
        if has_interface and d.rmsd_binder is not None: metrics["rmsd_binder"].append(d.rmsd_binder)
        if d.rmsd_overall is not None: metrics["rmsd_overall"].append(d.rmsd_overall)
        if has_sequence and d.mpnn_score is not None: metrics["mpnn_score"].append(d.mpnn_score)
        if d.conf_score is not None: metrics["conf_score"].append(d.conf_score)
        if d.ptm is not None: metrics["ptm"].append(d.ptm)
        if d.iptm is not None: metrics["iptm"].append(d.iptm)
        if d.ipsae is not None: metrics["ipsae"].append(d.ipsae)
        if d.ipsae_min is not None: metrics["ipsae_min"].append(d.ipsae_min)
        if d.pdockq is not None: metrics["pdockq"].append(d.pdockq)
        if d.pdockq2 is not None: metrics["pdockq2"].append(d.pdockq2)
        if d.lis is not None: metrics["lis"].append(d.lis)
        if d.ranking_score is not None: metrics["ranking_score"].append(d.ranking_score)
        if d.buried_sasa is not None: metrics["buried_sasa"].append(d.buried_sasa)
        if d.interface_ddg is not None: metrics["interface_ddg"].append(d.interface_ddg)
        if d.rog is not None: metrics["rog"].append(d.rog)
        if has_interface and d.ligand_iptm is not None: metrics["ligand_iptm"].append(d.ligand_iptm)
        if has_interface and d.affinity_score is not None: metrics["affinity_score"].append(d.affinity_score)
        if has_interface and d.binder_probability is not None: metrics["binder_probability"].append(d.binder_probability)
        if has_sequence and d.fampnn_psce is not None: metrics["fampnn_psce"].append(d.fampnn_psce)
        if has_ppiflow and d.maturation_interface_score is not None: metrics["maturation_interface_score"].append(d.maturation_interface_score)
        if has_ppiflow and d.maturation_rmsd is not None: metrics["maturation_rmsd"].append(d.maturation_rmsd)
        if has_ppiflow and d.maturation_delta_interface is not None: metrics["maturation_delta_interface"].append(d.maturation_delta_interface)
        if has_ppiflow and d.maturation_selected_interface_score is not None: metrics["maturation_selected_interface_score"].append(d.maturation_selected_interface_score)
        if has_ppiflow and d.maturation_selected_rmsd is not None: metrics["maturation_selected_rmsd"].append(d.maturation_selected_rmsd)
        if has_ppiflow and d.maturation_nonselected_rmsd is not None: metrics["maturation_nonselected_rmsd"].append(d.maturation_nonselected_rmsd)
        if has_ppiflow and d.ppiflow_objective_score is not None: metrics["ppiflow_objective_score"].append(d.ppiflow_objective_score)
        if has_ppiflow and d.ppiflow_primary_loop_rmsd is not None: metrics["ppiflow_primary_loop_rmsd"].append(d.ppiflow_primary_loop_rmsd)
        if d.frustration_high_count is not None: metrics["frustration_high_count"].append(float(d.frustration_high_count))
        if d.frustration_min_count is not None: metrics["frustration_min_count"].append(float(d.frustration_min_count))
        if d.frustration_pct_high is not None: metrics["frustration_pct_high"].append(d.frustration_pct_high)
            
    return metrics


def _scalar_design_query():
    """Avoid unrelated per-residue/matrix hydration for scalar endpoints.

    Native publication consumers still perform their own unchanged persisted
    reads and byte verification. These are not canonical metric projections.
    """
    return select(Design).options(
        defer(Design.pae_matrix, raiseload=True),
        defer(Design.stability_data, raiseload=True),
        defer(Design.residue_plddt, raiseload=True),
        defer(Design.chain_metrics, raiseload=True),
    )


async def _load_designs_for_job(
    session: AsyncSession,
    job_id: str,
    *,
    include_children: bool = True,
) -> List[Design]:
    """Load designs for a job, including child-job designs for parent lineage views."""
    job_result = await session.execute(select(Job).where(Job.id == job_id))
    job = job_result.scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    job_ids = [job_id]
    if include_children:
        child_result = await session.execute(select(Job.id).where(Job.parent_job_id == job_id))
        job_ids.extend(str(child_id) for child_id in child_result.scalars().all())

    result = await session.execute(_scalar_design_query().where(Design.job_id.in_(job_ids)))
    return result.scalars().all()


# --- Endpoints ---

@router.get("/job/{job_id}", response_model=JobAnalytics)
async def get_job_analytics(
    job_id: str,
    include_children: bool = Query(True, description="Include child-job designs for parent jobs"),
    session: AsyncSession = Depends(get_session)
):
    """Get aggregated analytics for a single job from its stored durable Toolkit run (R11)."""
    job = (await session.execute(select(Job).where(Job.id == job_id))).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    designs = await _load_designs_for_job(session, job_id, include_children=include_children)

    if not designs:
        return JobAnalytics(
            job_id=job_id,
            design_count=0,
            metrics=None,
            correlations=None,
            pipeline_summary={},
            stats_status="not_computed",
        )

    from services.scientific_analytics import assemble_cohort_from_toolkit, partition_rows
    owners = await owning_jobs(session, designs)
    legacy, grouped_cohorts = await partition_rows(designs, owners, session)

    # Raw scatter coordinates (not statistical aggregation)
    correlations: Dict[str, List[ScatterPoint]] = {}
    plddt_pae = [
        ScatterPoint(x=d.plddt_overall, y=d.pae_overall, id=d.id)
        for d in legacy if d.plddt_overall is not None and d.pae_overall is not None
    ]
    if plddt_pae:
        correlations["plddt_vs_pae"] = plddt_pae

    pipeline_summary = {
        "total_designs": len(designs),
        "favorites": sum(1 for d in designs if d.is_favorite),
    }

    run, _definition, _params, _cache_key, is_stale = await get_latest_job_analysis_run_for_scope(
        session,
        job,
        JOB_METRIC_SUMMARY_ANALYSIS,
        raw_params={"include_children": include_children},
    )
    if run is None:
        uncomputed_cohorts = [
            assemble_cohort_from_toolkit(
                key, rows, summary_columns={}, include_pairs=True, unavailable_reason="not_computed"
            )
            for key, rows in sorted(grouped_cohorts.items())
        ]
        return JobAnalytics(
            job_id=job_id,
            design_count=len(designs),
            scientific_cohorts=uncomputed_cohorts,
            metrics=None,
            correlations=correlations,
            pipeline_summary=pipeline_summary,
            stats_status="not_computed",
            stale=False,
        )

    stats_run = extract_stats_run(run)
    run_params = run.params_json or {}
    if is_stats_toolkit_unavailable_run(run):
        unavailable_cohorts = [
            assemble_cohort_from_toolkit(
                key, rows, summary_columns={}, include_pairs=True, unavailable_reason=STATS_TOOLKIT_UNAVAILABLE_REASON
            )
            for key, rows in sorted(grouped_cohorts.items())
        ]
        return JobAnalytics(
            job_id=job_id,
            design_count=len(designs),
            scientific_cohorts=unavailable_cohorts,
            metrics=None,
            correlations=correlations,
            pipeline_summary=pipeline_summary,
            analysis_run_id=run.id,
            stats_run=stats_run,
            stats_status="unavailable",
            stale=False,
            reason=STATS_TOOLKIT_UNAVAILABLE_REASON,
            histogram_bins=run_params.get("histogram_bins"),
            shared_bins=run_params.get("shared_bins"),
        )

    if run.status != "completed":
        pending_cohorts = [
            assemble_cohort_from_toolkit(
                key, rows, summary_columns={}, include_pairs=True, unavailable_reason=run.status
            )
            for key, rows in sorted(grouped_cohorts.items())
        ]
        return JobAnalytics(
            job_id=job_id,
            design_count=len(designs),
            scientific_cohorts=pending_cohorts,
            metrics=None,
            correlations=correlations,
            pipeline_summary=pipeline_summary,
            analysis_run_id=run.id,
            stats_run=stats_run,
            stats_status=run.status,
            stale=False,
            histogram_bins=run_params.get("histogram_bins"),
            shared_bins=run_params.get("shared_bins"),
        )

    try:
        payload = load_analysis_result(run)
    except StatsToolkitUnavailableError:
        unavailable_cohorts = [
            assemble_cohort_from_toolkit(
                key, rows, summary_columns={}, include_pairs=True, unavailable_reason=STATS_TOOLKIT_UNAVAILABLE_REASON
            )
            for key, rows in sorted(grouped_cohorts.items())
        ]
        return JobAnalytics(
            job_id=job_id,
            design_count=len(designs),
            scientific_cohorts=unavailable_cohorts,
            metrics=None,
            correlations=correlations,
            pipeline_summary=pipeline_summary,
            analysis_run_id=run.id,
            stats_run=stats_run,
            stats_status="unavailable",
            stale=bool(is_stale),
            reason=STATS_TOOLKIT_UNAVAILABLE_REASON,
            histogram_bins=run_params.get("histogram_bins"),
            shared_bins=run_params.get("shared_bins"),
        )

    payload_dict = payload if isinstance(payload, dict) else {}
    analyzed_metrics = {
        name: MetricDistribution.model_validate(dist)
        for name, dist in (payload_dict.get("metrics") or {}).items()
        if isinstance(dist, dict)
    }
    cohorts = [
        ScientificCohort.model_validate(item)
        for item in (payload_dict.get("scientific_cohorts") or [])
        if isinstance(item, dict)
    ]
    return JobAnalytics(
        job_id=job_id,
        design_count=len(designs),
        scientific_cohorts=cohorts,
        metrics=analyzed_metrics,
        correlations=correlations,
        pipeline_summary=pipeline_summary,
        analysis_run_id=run.id,
        stats_run=stats_run,
        stats_status="completed",
        stale=bool(is_stale),
        histogram_bins=run_params.get("histogram_bins"),
        shared_bins=run_params.get("shared_bins"),
    )

@router.get("/job/{job_id}/designs", response_model=List[DesignMetricPoint])
async def get_job_design_metrics(
    job_id: str,
    include_children: bool = Query(True, description="Include child-job designs for parent jobs"),
    session: AsyncSession = Depends(get_session)
):
    """Get raw metrics for all designs in a job (for custom client-side charting)."""
    designs = await _load_designs_for_job(session, job_id, include_children=include_children)
    
    owners = await owning_jobs(session, designs)
    from services.scientific_analytics import bulk_scalar_projections
    projections = await bulk_scalar_projections(designs, owners, session)
    return [
        DesignMetricPoint(id=d.id, name=d.name, **projections[d.id])
        if native_scalar_owner(owners.get(d.job_id)) else DesignMetricPoint(
            id=d.id,
            name=d.name,
            metrics={
                **({"plddt_overall": d.plddt_overall} if d.plddt_overall is not None else {}),
                **({"pae_overall": d.pae_overall} if d.pae_overall is not None else {}),
                **({"ptm": d.ptm} if d.ptm is not None else {}),
                **({"iptm": d.iptm} if d.iptm is not None else {}),
                **({"ipsae": d.ipsae} if d.ipsae is not None else {}),
                **({"ipsae_min": d.ipsae_min} if d.ipsae_min is not None else {}),
                **({"pdockq": d.pdockq} if d.pdockq is not None else {}),
                **({"pdockq2": d.pdockq2} if d.pdockq2 is not None else {}),
                **({"lis": d.lis} if d.lis is not None else {}),
                **({"ranking_score": d.ranking_score} if d.ranking_score is not None else {}),
                **({"buried_sasa": d.buried_sasa} if d.buried_sasa is not None else {}),
                **({"interface_ddg": d.interface_ddg} if d.interface_ddg is not None else {}),
                **(
                    {
                        **({"rmsd_binder": d.rmsd_binder} if d.rmsd_binder is not None else {}),
                    }
                    if "complex_interface_metrics" in resolve_result_contract(
                        review_profile_id=d.review_profile_id,
                    ).viewer_capabilities
                    else {}
                ),
                **(
                    {"fampnn_psce": d.fampnn_psce}
                    if d.fampnn_psce is not None
                    and "sequence_design_metrics" in resolve_result_contract(
                        review_profile_id=d.review_profile_id,
                    ).viewer_capabilities
                    else {}
                ),
                **(
                    {
                        "frustration_high_count": float(d.frustration_high_count),
                        "frustration_min_count": float(d.frustration_min_count),
                        "frustration_pct_high": d.frustration_pct_high,
                    }
                    if d.frustration_high_count is not None
                    and d.frustration_min_count is not None
                    and d.frustration_pct_high is not None
                    else {}
                ),
                **(
                    {
                        key: val
                        for key, val in (
                            ("maturation_interface_score", d.maturation_interface_score),
                            ("maturation_rmsd", d.maturation_rmsd),
                            ("maturation_delta_interface", d.maturation_delta_interface),
                            ("maturation_selected_interface_score", d.maturation_selected_interface_score),
                            ("maturation_selected_rmsd", d.maturation_selected_rmsd),
                            ("maturation_nonselected_rmsd", d.maturation_nonselected_rmsd),
                            ("ppiflow_objective_score", d.ppiflow_objective_score),
                            ("ppiflow_primary_loop_rmsd", d.ppiflow_primary_loop_rmsd),
                        )
                        if val is not None
                    }
                    if "ppiflow_maturation_metrics" in resolve_result_contract(
                        review_profile_id=d.review_profile_id,
                    ).viewer_capabilities
                    else {}
                ),
            },
        )
        for d in designs
    ]

@router.post("/batch", response_model=BatchAnalytics)
async def get_batch_analytics(
    job_ids: List[str],
    force_refresh: bool = Query(False, description="Force a superseding Stats Toolkit batch summary run"),
    histogram_bins: int = Query(10, ge=2, le=200, description="Histogram bin count"),
    shared_bins: bool = Query(False, description="Share histogram edges across cohorts"),
    session: AsyncSession = Depends(get_session)
):
    """Compare metrics across multiple jobs via a saved durable selection run (R13/C15)."""
    from services.analysis_subprocess import execute_analysis_run_in_session

    normalized_job_ids = sorted({str(jid).strip() for jid in job_ids if str(jid).strip()})
    if not normalized_job_ids:
        return BatchAnalytics(
            job_ids=[],
            scientific_cohorts=[],
            metrics_summary={},
            common_metrics=[],
            stats_status="not_computed",
        )

    design_rows = list(
        (await session.execute(
            select(Design.id, Design.job_id)
            .where(Design.job_id.in_(normalized_job_ids))
            .order_by(Design.job_id.asc(), Design.id.asc())
        )).all()
    )
    selection_signature = hashlib.sha256(
        json.dumps(
            {
                "kind": "batch",
                "job_ids": normalized_job_ids,
                "designs": [[str(r[0]), str(r[1])] for r in design_rows],
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()

    from services.analysis_runs import get_matching_selection_analysis_run
    fh_flag = bool(force_refresh) if not isinstance(force_refresh, Param) else bool(force_refresh.default)
    bins_val = int(histogram_bins) if not isinstance(histogram_bins, Param) else int(histogram_bins.default)
    shared_val = bool(shared_bins) if not isinstance(shared_bins, Param) else bool(shared_bins.default)
    batch_params = {
        "job_ids": normalized_job_ids,
        "histogram_bins": bins_val,
        "shared_bins": shared_val,
    }
    existing_batch = None
    if not fh_flag:
        existing_batch, _, _, _ = await get_matching_selection_analysis_run(
            session,
            selection_signature,
            SELECTION_BATCH_SUMMARY_ANALYSIS,
            raw_params=batch_params,
        )
    if existing_batch is not None and existing_batch.status == "failed" and not fh_flag:
        run = existing_batch
    else:
        run, _cache_hit = await request_selection_analysis(
            session,
            selection_signature,
            SELECTION_BATCH_SUMMARY_ANALYSIS,
            raw_params=batch_params,
            force_refresh=fh_flag,
            requested_by="ui",
        )
        if run.status == "queued":
            await execute_analysis_run_in_session(session, run.id)
            await session.refresh(run)

    stats_run = extract_stats_run(run)
    if is_stats_toolkit_unavailable_run(run):
        return BatchAnalytics(
            job_ids=normalized_job_ids,
            scientific_cohorts=[],
            metrics_summary={},
            common_metrics=[],
            run_id=run.id,
            selection_signature=selection_signature,
            stats_run=stats_run,
            stats_status="unavailable",
            reason=STATS_TOOLKIT_UNAVAILABLE_REASON,
        )
    if run.status != "completed":
        return BatchAnalytics(
            job_ids=normalized_job_ids,
            scientific_cohorts=[],
            metrics_summary={},
            common_metrics=[],
            run_id=run.id,
            selection_signature=selection_signature,
            stats_run=stats_run,
            stats_status=run.status,
        )
    try:
        payload = load_analysis_result(run)
    except StatsToolkitUnavailableError:
        return BatchAnalytics(
            job_ids=normalized_job_ids,
            scientific_cohorts=[],
            metrics_summary={},
            common_metrics=[],
            run_id=run.id,
            selection_signature=selection_signature,
            stats_run=stats_run,
            stats_status="unavailable",
            reason=STATS_TOOLKIT_UNAVAILABLE_REASON,
        )
    payload_dict = payload if isinstance(payload, dict) else {}
    cohorts = [
        ScientificCohort.model_validate(item)
        for item in (payload_dict.get("scientific_cohorts") or [])
        if isinstance(item, dict)
    ]
    metrics_summary = payload_dict.get("metrics_summary") or {}
    return BatchAnalytics(
        job_ids=normalized_job_ids,
        scientific_cohorts=cohorts,
        metrics_summary=metrics_summary,
        common_metrics=list(payload_dict.get("common_metrics") or sorted(metrics_summary.keys())),
        run_id=run.id,
        selection_signature=selection_signature,
        stats_run=stats_run,
        stats_status="completed",
    )


@router.post("/selection-summary")
async def request_selection_metric_summary(
    request: SelectionSummaryRequest,
    session: AsyncSession = Depends(get_session),
):
    """Compute or reuse a saved durable descriptive summary for a design selection (R13)."""
    from services.analysis_subprocess import execute_analysis_run_in_session

    design_ids = sorted({str(d).strip() for d in request.design_ids if str(d).strip()})
    job_ids = sorted({str(j).strip() for j in request.job_ids if str(j).strip()})
    selection_signature = request.selection_signature or hashlib.sha256(
        json.dumps(
            {"design_ids": design_ids, "job_ids": job_ids},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    from services.analysis_runs import get_matching_selection_analysis_run
    sel_params = {
        "design_ids": design_ids,
        "job_ids": job_ids,
        "histogram_bins": request.histogram_bins,
        "shared_bins": request.shared_bins,
    }
    existing_sel = None
    if not request.force_refresh:
        existing_sel, _, _, _ = await get_matching_selection_analysis_run(
            session,
            selection_signature,
            SELECTION_METRIC_SUMMARY_ANALYSIS,
            raw_params=sel_params,
        )
    if existing_sel is not None and existing_sel.status == "failed" and not request.force_refresh:
        run, cache_hit = existing_sel, True
    else:
        run, cache_hit = await request_selection_analysis(
            session,
            selection_signature,
            SELECTION_METRIC_SUMMARY_ANALYSIS,
            raw_params=sel_params,
            force_refresh=request.force_refresh,
            requested_by="ui",
        )
        if run.status == "queued":
            await execute_analysis_run_in_session(session, run.id)
            await session.refresh(run)
            cache_hit = False
    return serialize_analysis_run(
        run,
        analysis_type=run.analysis_type,
        subject_kind="selection",
        subject_id=selection_signature,
        params=run.params_json or {},
        cache_hit=cache_hit,
        include_result=True,
    )


# === NEW ADVANCED ANALYTICS ENDPOINTS ===

class CorrelationPoint(BaseModel):
    metric_x: str
    metric_y: str
    r: float  # Pearson R
    n: int    # Sample size

class CorrelationMatrix(BaseModel):
    scientific_cohorts: List[ScientificCohort] = []
    job_id: str
    metrics: List[str]
    matrix: List[List[float]]  # NxN correlation values
    sample_sizes: List[List[int]]  # NxN sample counts
    p_value_matrix: Optional[List[List[Optional[float]]]] = None
    adjusted_p_value_matrix: Optional[List[List[Optional[float]]]] = None
    pairs: Optional[List[Dict[str, Any]]] = None
    method: Optional[str] = None
    p_adjust_method: Optional[str] = None
    stats_backend: Optional[str] = None
    stats_tool_id: Optional[str] = None
    stats_method_version: Optional[str] = None
    analysis_run_id: Optional[str] = None
    stats_run: Optional[Dict[str, Any]] = None
    stale: bool = False

class AACount(BaseModel):
    aa: str
    count: int
    frequency: float

class CDRComposition(BaseModel):
    cdr_name: str
    total_residues: int
    composition: List[AACount]

class AACompositionResponse(BaseModel):
    job_id: str
    overall: List[AACount]
    by_cdr: List[CDRComposition]

class PositionFrequency(BaseModel):
    position: int
    frequencies: Dict[str, float]  # AA -> frequency

class SequenceLogoData(BaseModel):
    cdr_name: str
    length: int
    positions: List[PositionFrequency]
    consensus: str
    sequence_count: int

class CDRAnalysisResponse(BaseModel):
    job_id: str
    logos: List[SequenceLogoData]


STANDARD_AAs = "ACDEFGHIKLMNPQRSTVWY"


async def _get_cached_job_analysis_payload(
    session: AsyncSession,
    job: Job,
    analysis_type: str,
    *,
    include_children: bool = True,
    design_ids: Optional[list[str]] = None,
    extra_params: Optional[dict[str, Any]] = None,
    explicit_option_keys: frozenset[str] = frozenset(),
) -> Any:
    params: dict[str, Any] = {
        "include_children": include_children,
        "design_ids": design_ids or [],
    }
    if extra_params:
        params.update(extra_params)
    try:
        await validate_job_analysis_request(session, job, analysis_type, params)
        run, _definition, _params, _cache_key, is_stale = await get_latest_job_analysis_run_for_scope(
            session,
            job,
            analysis_type,
            raw_params=params,
            explicit_option_keys=explicit_option_keys,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if run is None:
        raise HTTPException(status_code=404, detail=f"{analysis_type} not computed yet")
    if is_stats_toolkit_unavailable_run(run):
        raise HTTPException(status_code=503, detail="stats_toolkit_unavailable")
    if run.status != "completed":
        raise HTTPException(status_code=409, detail=f"{analysis_type} status is {run.status}")

    try:
        payload = load_analysis_result(run)
    except StatsToolkitUnavailableError:
        raise HTTPException(status_code=503, detail=STATS_TOOLKIT_UNAVAILABLE_REASON)
    if payload is None:
        raise HTTPException(status_code=500, detail=f"Cached {analysis_type} payload is unavailable")
    if isinstance(payload, dict) and _definition.toolkit_backed:
        enriched = dict(payload)
        enriched["analysis_run_id"] = run.id
        stats_run = extract_stats_run(run)
        if stats_run is not None:
            enriched.setdefault("stats_run", stats_run)
        enriched["stale"] = is_stale
        return enriched
    return payload


@router.get("/job/{job_id}/correlation-matrix", response_model=CorrelationMatrix)
async def get_correlation_matrix(
    job_id: str,
    include_children: bool = Query(True, description="Include child-job designs in the analysis scope"),
    design_ids: Optional[str] = Query(None, description="Comma-separated design ids to restrict the analysis scope"),
    session: AsyncSession = Depends(get_session)
):
    """Return cached pairwise Pearson correlations between numeric metrics."""
    job = (await session.execute(select(Job).where(Job.id == job_id))).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    design_scope = [part.strip() for part in (design_ids or "").split(",") if part.strip()]
    payload = await _get_cached_job_analysis_payload(
        session,
        job,
        "job_correlation_matrix",
        include_children=include_children,
        design_ids=design_scope,
    )
    if not isinstance(payload, dict):
        raise HTTPException(status_code=500, detail="Cached correlation-matrix payload is unavailable")
    return CorrelationMatrix.model_validate(payload)


@router.get("/job/{job_id}/aa-composition", response_model=AACompositionResponse)
async def get_aa_composition(
    job_id: str,
    include_children: bool = Query(True, description="Include child-job designs in the analysis scope"),
    design_ids: Optional[str] = Query(None, description="Comma-separated design ids to restrict the analysis scope"),
    session: AsyncSession = Depends(get_session)
):
    """Return cached amino acid composition from CDR sequences."""
    job = (await session.execute(select(Job).where(Job.id == job_id))).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    design_scope = [part.strip() for part in (design_ids or "").split(",") if part.strip()]
    payload = await _get_cached_job_analysis_payload(
        session,
        job,
        "job_aa_composition",
        include_children=include_children,
        design_ids=design_scope,
    )
    if not isinstance(payload, dict):
        raise HTTPException(status_code=500, detail="Cached aa-composition payload is unavailable")
    return AACompositionResponse.model_validate(payload)


@router.get("/job/{job_id}/cdr-logos", response_model=CDRAnalysisResponse)
async def get_cdr_sequence_logos(
    job_id: str,
    include_children: bool = Query(True, description="Include child-job designs in the analysis scope"),
    design_ids: Optional[str] = Query(None, description="Comma-separated design ids to restrict the analysis scope"),
    session: AsyncSession = Depends(get_session)
):
    """Return cached sequence logo data for CDR regions."""
    job = (await session.execute(select(Job).where(Job.id == job_id))).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    design_scope = [part.strip() for part in (design_ids or "").split(",") if part.strip()]
    payload = await _get_cached_job_analysis_payload(
        session,
        job,
        "job_cdr_logo_pack",
        include_children=include_children,
        design_ids=design_scope,
    )
    if not isinstance(payload, dict):
        raise HTTPException(status_code=500, detail="Cached cdr-logo payload is unavailable")
    return CDRAnalysisResponse.model_validate(payload)


# === SLICE 4: COHORT STRUCTURAL COMPARE ENDPOINTS ===


class CohortCompareRequest(BaseModel):
    job_ids: List[str] = Field(..., min_length=1)
    reference_job_id: Optional[str] = None
    anchor_chain: str = "A"
    partner_chain: Optional[str] = "B"
    apo_job_ids: List[str] = Field(default_factory=list)
    plddt_threshold: float = Field(default=80.0, ge=0.0, le=100.0)
    contact_cutoff_angstrom: float = Field(default=4.5, gt=0.0, le=20.0)
    alignment_mode: str = "sequence_global"
    reference_sequence: Optional[str] = None
    reference_numbering_offset: int = 1
    reference_label: Optional[str] = None
    max_models_per_job: Optional[int] = Field(default=None, ge=1)
    title: Optional[str] = Field(default=None, max_length=255)
    caption: Optional[str] = Field(default=None, max_length=4000)
    force_refresh: bool = False


class CohortCompareResponse(BaseModel):
    run_id: str
    title: Optional[str] = None
    caption: Optional[str] = None
    status: str
    cache_hit: bool = False
    selection_signature: str
    error_message: Optional[str] = None
    config: Dict[str, Any] = Field(default_factory=dict)
    runs: List[Dict[str, Any]] = Field(default_factory=list)
    models: List[Dict[str, Any]] = Field(default_factory=list)
    models_total: int = 0
    models_offset: int = 0
    models_limit: int = 500
    contacts: List[Dict[str, Any]] = Field(default_factory=list)
    residue_plddt: List[Dict[str, Any]] = Field(default_factory=list)
    parquet_artifacts: Dict[str, Any] = Field(default_factory=dict)
    stats_toolkit: Dict[str, Any] = Field(default_factory=dict)


def _unwrap_query_param(value: Any) -> Any:
    return value.default if isinstance(value, Param) else value


async def _apply_analysis_run_labels(
    session: AsyncSession,
    run: Any,
    *,
    title: Optional[str],
    caption: Optional[str],
    commit: bool = True,
) -> None:
    changed = False
    if title is not None and title.strip():
        clean_title = title.strip()[:255]
        if run.title != clean_title:
            run.title = clean_title
            changed = True
    if caption is not None and caption.strip():
        clean_caption = caption.strip()[:4000]
        if run.caption != clean_caption:
            run.caption = clean_caption
            changed = True
    if changed and commit:
        await session.commit()



@router.post("/cohort-compare", response_model=CohortCompareResponse)
async def request_cohort_structural_compare(
    request: CohortCompareRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
):
    """Queue or reuse a cohort structural comparison run (200 on completed cache hit, 202 when queued/running)."""
    from services.cohort_structural_analytics import (
        apply_cohort_response_window,
        compute_cohort_selection_signature,
        normalize_cohort_structural_compare_params,
    )

    raw_params = request.model_dump(exclude={"force_refresh", "title", "caption"})
    try:
        normalized = normalize_cohort_structural_compare_params(raw_params)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    all_job_ids = sorted(set(normalized["job_ids"]) | set(normalized.get("apo_job_ids") or []))
    existing_jobs = set(
        (await session.execute(select(Job.id).where(Job.id.in_(all_job_ids)))).scalars().all()
    )
    missing = [jid for jid in all_job_ids if jid not in existing_jobs]
    if missing:
        raise HTTPException(status_code=404, detail=f"Job(s) not found: {', '.join(missing)}")

    selection_signature = await compute_cohort_selection_signature(session, normalized)
    try:
        run, cache_hit = await request_selection_analysis(
            session,
            selection_signature,
            COHORT_STRUCTURAL_COMPARE_ANALYSIS,
            raw_params=normalized,
            force_refresh=bool(request.force_refresh),
            requested_by="ui",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    await _apply_analysis_run_labels(session, run, title=request.title, caption=request.caption, commit=True)

    if run.status == "completed" and cache_hit:
        response.status_code = 200
    elif run.status in {"queued", "running"}:
        response.status_code = 202
    else:
        response.status_code = 200

    full_result = load_analysis_result(run) if run.status == "completed" else None
    payload = apply_cohort_response_window(
        full_result,
        run_id=str(run.id),
        status=str(run.status),
        cache_hit=bool(cache_hit),
        selection_signature=selection_signature,
        config=run.params_json or normalized,
        error_message=run.error_message,
        limit_models=500,
        offset_models=0,
        min_contact_persistence=0.05,
        job_id=None,
    )
    payload["title"] = getattr(run, "title", None)
    payload["caption"] = getattr(run, "caption", None)
    return CohortCompareResponse.model_validate(payload)


@router.get("/cohort-compare/{run_id}", response_model=CohortCompareResponse)
async def get_cohort_structural_compare(
    run_id: str,
    limit_models: int = Query(500, ge=1, le=5000),
    offset_models: int = Query(0, ge=0),
    min_contact_persistence: float = Query(0.05, ge=0.0, le=1.0),
    job_id: Optional[str] = Query(None),
    session: AsyncSession = Depends(get_session),
):
    """Fetch status and windowed results of a cohort structural compare run."""
    from services.cohort_structural_analytics import apply_cohort_response_window

    run = await get_analysis_run_by_id(session, run_id)
    if run is None or run.analysis_type != COHORT_STRUCTURAL_COMPARE_ANALYSIS:
        raise HTTPException(status_code=404, detail="Cohort comparison run not found")

    lim_val = int(_unwrap_query_param(limit_models))
    off_val = int(_unwrap_query_param(offset_models))
    min_p_val = float(_unwrap_query_param(min_contact_persistence))
    jid_val = _unwrap_query_param(job_id)

    full_result = load_analysis_result(run) if run.status == "completed" else None
    payload = apply_cohort_response_window(
        full_result,
        run_id=str(run.id),
        status=str(run.status),
        cache_hit=bool(run.status == "completed"),
        selection_signature=str(run.subject_id),
        config=run.params_json or {},
        error_message=run.error_message,
        limit_models=lim_val,
        offset_models=off_val,
        min_contact_persistence=min_p_val,
        job_id=str(jid_val).strip() if jid_val else None,
    )
    payload["title"] = getattr(run, "title", None)
    payload["caption"] = getattr(run, "caption", None)
    return CohortCompareResponse.model_validate(payload)


@router.get("/cohort-compare/{run_id}/export.tsv")
async def export_cohort_structural_compare_tsv(
    run_id: str,
    job_id: Optional[str] = Query(None),
    session: AsyncSession = Depends(get_session),
):
    """Export full cohort model table as tab-separated values."""
    from services.cohort_structural_analytics import render_cohort_tsv

    run = await get_analysis_run_by_id(session, run_id)
    if run is None or run.analysis_type != COHORT_STRUCTURAL_COMPARE_ANALYSIS:
        raise HTTPException(status_code=404, detail="Cohort comparison run not found")
    if run.status != "completed":
        raise HTTPException(status_code=409, detail=f"Cohort comparison run status is {run.status}")
    full_result = load_analysis_result(run)
    if not isinstance(full_result, dict):
        raise HTTPException(status_code=500, detail="Cohort comparison result payload is unavailable")

    jid_val = _unwrap_query_param(job_id)
    tsv_text = render_cohort_tsv(full_result, job_id=str(jid_val).strip() if jid_val else None)
    return Response(
        content=tsv_text,
        media_type="text/tab-separated-values",
        headers={"Content-Disposition": f'attachment; filename="cohort-compare-{run_id[:8]}.tsv"'},
    )


@router.get("/cohort-compare/{run_id}/aligned-cif")
async def get_cohort_structural_compare_aligned_cif(
    run_id: str,
    job_id: Optional[str] = Query(None),
    design_id: Optional[str] = Query(None),
    session: AsyncSession = Depends(get_session),
):
    """Stream an in-memory Kabsch-aligned mmCIF with _entity.pdbx_description chain labels."""
    import re
    from paths import resolve_runtime_data_path
    from pathlib import Path
    from services.cohort_structural_analytics import render_aligned_mmcif, resolve_job_chain_labels

    run = await get_analysis_run_by_id(session, run_id)
    if run is None or run.analysis_type != COHORT_STRUCTURAL_COMPARE_ANALYSIS:
        raise HTTPException(status_code=404, detail="Cohort comparison run not found")
    if run.status != "completed":
        raise HTTPException(status_code=409, detail=f"Cohort comparison run status is {run.status}")
    full_result = load_analysis_result(run)
    if not isinstance(full_result, dict):
        raise HTTPException(status_code=500, detail="Cohort comparison result payload is unavailable")

    jid_val = _unwrap_query_param(job_id)
    did_val = _unwrap_query_param(design_id)
    jid_str = str(jid_val).strip() if jid_val else None
    did_str = str(did_val).strip() if did_val else None

    runs_entries = [r for r in (full_result.get("runs") or []) if isinstance(r, dict)]
    models_entries = [m for m in (full_result.get("models") or []) if isinstance(m, dict)]

    target_model: Optional[Dict[str, Any]] = None
    if did_str:
        for m in models_entries:
            if str(m.get("design_id")) == did_str and (not jid_str or str(m.get("job_id")) == jid_str):
                target_model = m
                break
    elif jid_str:
        run_entry = next((r for r in runs_entries if str(r.get("job_id")) == jid_str), None)
        if run_entry and run_entry.get("representative_design_id"):
            rep_did = str(run_entry["representative_design_id"])
            target_model = next((m for m in models_entries if str(m.get("design_id")) == rep_did), None)
    else:
        ref_run = next((r for r in runs_entries if r.get("is_reference")), runs_entries[0] if runs_entries else None)
        if ref_run and ref_run.get("representative_design_id"):
            rep_did = str(ref_run["representative_design_id"])
            target_model = next((m for m in models_entries if str(m.get("design_id")) == rep_did), None)

    if target_model is None:
        raise HTTPException(status_code=404, detail="Requested model not found in cohort comparison run")

    target_did = str(target_model["design_id"])
    target_jid = str(target_model["job_id"])
    design = (await session.execute(select(Design).where(Design.id == target_did))).scalar_one_or_none()
    if design is None:
        raise HTTPException(status_code=404, detail="Design not found")
    job = (await session.execute(select(Job).where(Job.id == target_jid))).scalar_one_or_none()

    raw_pdb = str(design.pdb_path or "").strip()
    if not raw_pdb:
        raise HTTPException(status_code=404, detail="Structure file not found on disk")
    structure_path = resolve_runtime_data_path(raw_pdb)
    if not structure_path.exists():
        raise HTTPException(status_code=404, detail="Structure file not found on disk")

    chain_labels = resolve_job_chain_labels(job)
    if not chain_labels:
        run_entry = next((r for r in runs_entries if str(r.get("job_id")) == target_jid), None)
        if run_entry and isinstance(run_entry.get("chain_labels"), dict):
            chain_labels = dict(run_entry["chain_labels"])

    transform = target_model.get("transform_row_major_4x4")
    if not isinstance(transform, list) or len(transform) != 16:
        raise HTTPException(status_code=500, detail="Invalid superposition transform matrix")

    cif_text = render_aligned_mmcif(structure_path, transform, chain_labels)
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(design.name or target_did))[:80] or target_did
    return Response(
        content=cif_text,
        media_type="chemical/x-mmcif",
        headers={"Content-Disposition": f'inline; filename="{safe_name}_aligned.cif"'},
    )


# === SLICE 3: STRUCTURAL CROSS-ANALYSIS ENDPOINTS ===


class StructuralCrossAnalysisRequest(BaseModel):
    job_ids: List[str] = Field(..., min_length=1, max_length=250)
    anchor_chain: str = "A"
    cohort_run_id: Optional[str] = None
    reference_job_id: Optional[str] = None
    reference_sequence: Optional[str] = None
    reference_numbering_offset: Optional[int] = None
    reference_label: Optional[str] = None
    residue_crosswalk: Optional[Dict[str, Dict[str, int]]] = None
    rigid_core_plddt_cutoff: float = Field(default=80.0, ge=0.0, le=100.0)
    subdomains: List[Dict[str, Any]] = Field(default_factory=list)
    exclude_ranges: List[List[int]] = Field(default_factory=list)
    pocket_pairs: List[Dict[str, Any]] = Field(default_factory=list)
    shift_peak_threshold_angstrom: float = Field(default=1.5, gt=0.0, le=50.0)
    max_models_per_job: Optional[int] = Field(default=None, ge=1)
    compute_contact_persistence: bool = False
    contact_distance_cutoff_angstrom: float = Field(default=4.5, gt=0.0, le=20.0)
    receptor_chain: Optional[str] = None
    partner_chain: Optional[str] = None
    paralog_diff_pair: Optional[Dict[str, Any]] = None
    title: Optional[str] = Field(default=None, max_length=255)
    caption: Optional[str] = Field(default=None, max_length=4000)
    force_refresh: bool = False


class StructuralCrossAnalysisResponse(BaseModel):
    run_id: str
    title: Optional[str] = None
    caption: Optional[str] = None
    status: str
    cache_hit: bool = False
    selection_signature: str
    error_message: Optional[str] = None
    config: Dict[str, Any] = Field(default_factory=dict)
    pairwise_mode: str = "all_pairs"
    jobs: List[Dict[str, Any]] = Field(default_factory=list)
    pairwise_comparisons: List[Dict[str, Any]] = Field(default_factory=list)
    pocket_widths: List[Dict[str, Any]] = Field(default_factory=list)
    residue_rmsf: List[Dict[str, Any]] = Field(default_factory=list)
    contact_persistence: Optional[Dict[str, List[Dict[str, Any]]]] = None
    paralog_diff: Optional[Dict[str, Any]] = None
    parquet_artifacts: Dict[str, Any] = Field(default_factory=dict)
    stats_toolkit_status: str = "unavailable"
    stats_toolkit: Dict[str, Any] = Field(default_factory=dict)


@router.post("/structural-cross-analysis", response_model=StructuralCrossAnalysisResponse)
async def request_structural_cross_analysis(
    request: StructuralCrossAnalysisRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
):
    """Queue or reuse a structural cross-analysis run (200 on completed cache hit, 202 when queued/running)."""
    from services.structural_cross_analysis import format_structural_cross_analysis_response
    run, cache_hit, selection_signature, normalized = await _queue_cross_analysis(request, session)

    if run.status == "completed" and cache_hit:
        response.status_code = 200
    elif run.status in {"queued", "running"}:
        response.status_code = 202
    else:
        response.status_code = 200

    full_result = load_analysis_result(run) if run.status == "completed" else None
    payload = format_structural_cross_analysis_response(
        full_result,
        run_id=str(run.id),
        status=str(run.status),
        cache_hit=bool(cache_hit),
        selection_signature=selection_signature,
        config=run.params_json or normalized,
        error_message=run.error_message,
    )
    payload["title"] = getattr(run, "title", None)
    payload["caption"] = getattr(run, "caption", None)
    return StructuralCrossAnalysisResponse.model_validate(payload)

async def _queue_cross_analysis(request: StructuralCrossAnalysisRequest, session: AsyncSession, *, commit=True, actor="ui"):
    from services.structural_cross_analysis import (
        compute_structural_cross_analysis_selection_signature,
        normalize_structural_cross_analysis_params,
    )

    raw_params = request.model_dump(exclude={"force_refresh", "title", "caption"})
    try:
        normalized = normalize_structural_cross_analysis_params(raw_params)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    all_job_ids = list(normalized["job_ids"])
    existing_jobs = set(
        (await session.execute(select(Job.id).where(Job.id.in_(all_job_ids)))).scalars().all()
    )
    missing = [jid for jid in all_job_ids if jid not in existing_jobs]
    if missing:
        raise HTTPException(status_code=404, detail=f"Job(s) not found: {', '.join(missing)}")

    cohort_run_id = normalized.get("cohort_run_id")
    if cohort_run_id:
        linked_cohort = await get_analysis_run_by_id(session, str(cohort_run_id))
        if linked_cohort is None or linked_cohort.analysis_type != COHORT_STRUCTURAL_COMPARE_ANALYSIS:
            raise HTTPException(status_code=404, detail=f"Linked cohort_run_id not found: {cohort_run_id}")
        if linked_cohort.status != "completed":
            raise HTTPException(status_code=409, detail=f"Linked cohort_run_id status is {linked_cohort.status}")

    selection_signature = await compute_structural_cross_analysis_selection_signature(session, normalized)
    try:
        run, cache_hit = await request_selection_analysis(
            session,
            selection_signature,
            STRUCTURAL_CROSS_ANALYSIS_V1,
            raw_params=normalized,
            force_refresh=bool(request.force_refresh),
            requested_by=actor,
            commit=commit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    await _apply_analysis_run_labels(session, run, title=request.title, caption=request.caption, commit=commit)
    return run, cache_hit, selection_signature, normalized





@router.get("/structural-cross-analysis/{run_id}", response_model=StructuralCrossAnalysisResponse)
async def get_structural_cross_analysis(
    run_id: str,
    session: AsyncSession = Depends(get_session),
):
    """Fetch status and persisted results of a structural cross-analysis run."""
    from services.structural_cross_analysis import format_structural_cross_analysis_response

    run = await get_analysis_run_by_id(session, run_id)
    if run is None or run.analysis_type != STRUCTURAL_CROSS_ANALYSIS_V1:
        raise HTTPException(status_code=404, detail="Structural cross-analysis run not found")

    full_result = load_analysis_result(run) if run.status == "completed" else None
    payload = format_structural_cross_analysis_response(
        full_result,
        run_id=str(run.id),
        status=str(run.status),
        cache_hit=bool(run.status == "completed"),
        selection_signature=str(run.subject_id),
        config=run.params_json or {},
        error_message=run.error_message,
    )
    payload["title"] = getattr(run, "title", None)
    payload["caption"] = getattr(run, "caption", None)
    return StructuralCrossAnalysisResponse.model_validate(payload)


@router.get("/structural-cross-analysis/{run_id}/aligned-cif")
async def get_structural_cross_analysis_aligned_cif(
    run_id: str,
    job_id: Optional[str] = Query(None),
    session: AsyncSession = Depends(get_session),
):
    """Stream an in-memory Kabsch-aligned medoid mmCIF for Mol* superposition."""
    import re
    from pathlib import Path
    from paths import resolve_runtime_data_path
    from services.cohort_structural_analytics import render_aligned_mmcif, resolve_job_chain_labels

    run = await get_analysis_run_by_id(session, run_id)
    if run is None or run.analysis_type != STRUCTURAL_CROSS_ANALYSIS_V1:
        raise HTTPException(status_code=404, detail="Structural cross-analysis run not found")
    if run.status != "completed":
        raise HTTPException(status_code=409, detail=f"Structural cross-analysis run status is {run.status}")
    full_result = load_analysis_result(run)
    if not isinstance(full_result, dict):
        raise HTTPException(status_code=500, detail="Structural cross-analysis result payload is unavailable")

    jid_val = _unwrap_query_param(job_id)
    jid_str = str(jid_val).strip() if jid_val else None

    jobs_entries = [j for j in (full_result.get("jobs") or []) if isinstance(j, dict)]
    if jid_str:
        target_job = next((j for j in jobs_entries if str(j.get("job_id")) == jid_str), None)
    else:
        target_job = next(
            (j for j in jobs_entries if j.get("is_reference")),
            jobs_entries[0] if jobs_entries else None,
        )

    if target_job is None or not target_job.get("medoid_design_id"):
        raise HTTPException(status_code=404, detail="Requested job medoid not found in structural cross-analysis run")

    target_did = str(target_job["medoid_design_id"])
    target_jid = str(target_job["job_id"])
    design = (await session.execute(select(Design).where(Design.id == target_did))).scalar_one_or_none()
    if design is None:
        raise HTTPException(status_code=404, detail="Medoid design not found")
    job = (await session.execute(select(Job).where(Job.id == target_jid))).scalar_one_or_none()

    raw_pdb = str(design.pdb_path or "").strip()
    if not raw_pdb:
        raise HTTPException(status_code=404, detail="Structure file not found on disk")
    structure_path = resolve_runtime_data_path(raw_pdb)
    if not structure_path.exists():
        raise HTTPException(status_code=404, detail="Structure file not found on disk")

    chain_labels = resolve_job_chain_labels(job)
    if not chain_labels and isinstance(target_job.get("chain_labels"), dict):
        chain_labels = dict(target_job["chain_labels"])

    transform = target_job.get("transform_row_major_4x4")
    if not isinstance(transform, list) or len(transform) != 16:
        raise HTTPException(status_code=500, detail="Invalid superposition transform matrix")

    cif_text = render_aligned_mmcif(structure_path, transform, chain_labels)
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(design.name or target_did))[:80] or target_did
    return Response(
        content=cif_text,
        media_type="chemical/x-mmcif",
        headers={"Content-Disposition": f'inline; filename="{safe_name}_medoid_aligned.cif"'},
    )


# === SLICE 4: STRUCTURAL SURFACE BIOPHYSICS ENDPOINTS ===


class StructuralSurfaceRequest(BaseModel):
    design_by_job: Optional[Dict[str,str]] = None
    job_ids: List[str] = Field(..., min_length=1, max_length=500)
    anchor_chain: str = "A"
    cross_analysis_run_id: Optional[str] = None
    cohort_run_id: Optional[str] = None
    reference_job_id: Optional[str] = None
    reference_sequence: Optional[str] = None
    reference_numbering_offset: Optional[int] = None
    reference_label: Optional[str] = None
    subdomains: List[Dict[str, Any]] = Field(default_factory=list)
    custom_patches: Dict[str, List[int]] = Field(default_factory=dict)
    residue_crosswalk: Optional[Dict[str, Dict[str, int]]] = None
    ionic_strength_mM: float = Field(default=150.0, gt=0.0, le=5000.0)
    salt_bridge_cutoff_angstrom: float = Field(default=4.0, gt=0.0, le=15.0)
    exposed_sasa_threshold_angstrom2: float = Field(default=20.0, ge=0.0, le=500.0)
    compute_interface_complementarity: bool = False
    receptor_chain: Optional[str] = None
    partner_chain: Optional[str] = None
    interface_distance_cutoff_angstrom: float = Field(default=5.0, gt=0.0, le=20.0)
    title: Optional[str] = Field(default=None, max_length=255)
    caption: Optional[str] = Field(default=None, max_length=4000)
    force_refresh: bool = False


class StructuralSurfaceResponse(BaseModel):
    run_id: str
    title: Optional[str] = None
    caption: Optional[str] = None
    status: str
    cache_hit: bool = False
    selection_signature: str
    error_message: Optional[str] = None
    config: Dict[str, Any] = Field(default_factory=dict)
    pairwise_mode: str = "all_pairs"
    physics: Dict[str, Any] = Field(default_factory=dict)
    patch_definitions: Dict[str, Any] = Field(default_factory=dict)
    jobs: List[Dict[str, Any]] = Field(default_factory=list)
    pairwise_charge_diffs: List[Dict[str, Any]] = Field(default_factory=list)
    residue_surface: List[Dict[str, Any]] = Field(default_factory=list)
    interface_complementarity: Optional[List[Dict[str, Any]]] = None
    parquet_artifacts: Dict[str, Any] = Field(default_factory=dict)
    stats_toolkit_status: str = "unavailable"
    stats_toolkit: Dict[str, Any] = Field(default_factory=dict)


class StructuralBatch(BaseModel):
    kind: str = Field(pattern="^(cross|surface)$")
    settings: dict[str, Any]


async def _exact_surface_parts(session, settings, ids, ref, limit):
    """Freeze exact membership. One native row per job per part, never substitute a sibling."""
    from collections import defaultdict
    raw=settings['exact_design_ids']
    if not isinstance(raw,list) or not raw or not all(isinstance(d,str) and d for d in raw):
        raise HTTPException(422,'Select exact models')
    ordered=list(dict.fromkeys(raw))
    owners={}
    for i in range(0,len(ordered),500):
        owners.update((await session.execute(select(Design.id, Design.job_id).where(Design.id.in_(ordered[i:i+500])))).all())
    if len(owners)!=len(ordered) or set(owners.values())!=set(ids):
        raise HTTPException(422,'Models do not match the selected source jobs')
    groups=defaultdict(list)
    for did in ordered:
        groups[owners[did]].append(did)
    pages=[]
    for level in range(max(map(len,groups.values()))):
        # A second model belonging to the reference job is a different reference.
        # Keep it separate rather than attributing pairs to the first reference.
        wave={j:ds[level] for j,ds in groups.items() if len(ds)>level and j!=ref}
        ref_model=groups[ref][level] if level<len(groups[ref]) else groups[ref][0]
        targets=list(wave)
        for start in range(0,max(1,len(targets)),limit-1):
            mapping={ref:ref_model,**{j:wave[j] for j in targets[start:start+limit-1]}}
            pages.append(StructuralSurfaceRequest.model_validate({**settings,'job_ids':list(mapping),
                'design_by_job':mapping,'reference_job_id':ref}))
    return pages


@router.post("/structural-batch", status_code=202)
async def submit_structural_batch(request: StructuralBatch, session: AsyncSession = Depends(get_session)):
    """Commit every reference-anchored part together before acknowledging submission."""
    from uuid import uuid4
    from pydantic import ValidationError
    from services.structural_cross_analysis import MAX_JOBS_PER_CROSS_ANALYSIS, MAX_JOBS_PER_SURFACE_ANALYSIS

    raw = request.settings.get("job_ids")
    if not isinstance(raw, list) or not raw or not all(isinstance(j, str) and j.strip() for j in raw):
        raise HTTPException(422, "Select source jobs")
    ids = list(dict.fromkeys(raw))
    ref = request.settings.get("reference_job_id") or ids[0]
    if ref not in ids:
        raise HTTPException(422, "Reference must belong to the selection")
    ids.remove(ref)
    if request.kind == "surface":
        model, queue, limit = StructuralSurfaceRequest, _queue_surface, MAX_JOBS_PER_SURFACE_ANALYSIS
    else:
        model, queue, limit = StructuralCrossAnalysisRequest, _queue_cross_analysis, MAX_JOBS_PER_CROSS_ANALYSIS
    if len(ids) >= limit and request.settings.get("paralog_diff_pair"):
        raise HTTPException(422, "Choose a single part for a paralog comparison")
    width = limit - 1
    try:
        if 'exact_design_ids' in request.settings:
            if request.kind!='surface' or 'design_by_job' in request.settings:
                raise HTTPException(422,'Use exact_design_ids for surface batches only')
            pages=await _exact_surface_parts(session,request.settings,[ref,*ids],ref,limit)
        else:
            pages = [model.model_validate({**request.settings, "reference_job_id": ref,
                     "job_ids": [ref, *ids[i:i+width]]}) for i in range(0, max(1, len(ids)), width)]
    except ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc
    batch_id = uuid4().hex
    parts = []
    pending_parts = []
    try:
        for index, page in enumerate(pages, 1):
            actor = f"ui:{batch_id}:{index}/{len(pages)}" if len(pages) > 1 else "ui"
            run, hit, _, _ = await queue(page, session, commit=False, actor=actor)
            part = {"run_id": run.id, "status": run.status, "cache_hit": hit, "job_ids": page.job_ids}
            if 'exact_design_ids' in request.settings:
                part['reference_design_id'] = page.design_by_job[ref]
            parts.append(part)
            if len(pages) > 1:
                selection = dict(kind=request.kind, job_ids=page.job_ids, reference_job_id=ref,
                                 design_by_job=getattr(page, 'design_by_job', None) or {},
                                 reference_design_id=part.get('reference_design_id'))
                pending_parts.append((index, run.id, selection))
        if pending_parts:
            from collections import defaultdict
            from database import StructuralPart
            candidate_ids = list(await session.scalars(
                select(StructuralPart.batch_id).where(
                    StructuralPart.ordinal == 1,
                    StructuralPart.run_id == pending_parts[0][1],
                )
            ))
            reused_batch_id = None
            if candidate_ids:
                grouped = defaultdict(list)
                existing_rows = await session.scalars(
                    select(StructuralPart)
                    .where(StructuralPart.batch_id.in_(candidate_ids))
                    .order_by(StructuralPart.batch_id, StructuralPart.ordinal)
                )
                for row in existing_rows:
                    grouped[row.batch_id].append((row.ordinal, row.run_id, row.selection))
                for cand_id in sorted(grouped):
                    if grouped[cand_id] == pending_parts:
                        reused_batch_id = cand_id
                        break
            if reused_batch_id:
                batch_id = reused_batch_id
            else:
                for index, run_id_val, selection in pending_parts:
                    session.add(StructuralPart(batch_id=batch_id, ordinal=index, run_id=run_id_val, selection=selection))
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    return {"parts": parts, "batch_id": batch_id if len(parts) > 1 else None}


@router.get('/structural-batch/by-run/{run_id}')
async def batches_for_run(run_id: str, session: AsyncSession = Depends(get_session)):
    from services.structural_parts import from_child
    return await from_child(session, run_id)


@router.get('/structural-batch/{batch_id}')
async def combined_batch(batch_id: str, session: AsyncSession = Depends(get_session)):
    from services.structural_parts import combined
    return await combined(session, batch_id)


@router.post("/structural-surface", response_model=StructuralSurfaceResponse)
async def request_structural_surface(
    request: StructuralSurfaceRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
):
    """Queue or reuse a structural surface biophysics run (200 on completed cache hit, 202 when queued/running)."""
    from services.structural_surface_analytics import format_structural_surface_response
    run, cache_hit, selection_signature, normalized = await _queue_surface(request, session)

    if run.status == "completed" and cache_hit:
        response.status_code = 200
    elif run.status in {"queued", "running"}:
        response.status_code = 202
    else:
        response.status_code = 200

    full_result = load_analysis_result(run) if run.status == "completed" else None
    payload = format_structural_surface_response(
        full_result,
        run_id=str(run.id),
        status=str(run.status),
        cache_hit=bool(cache_hit),
        selection_signature=selection_signature,
        config=run.params_json or normalized,
        error_message=run.error_message,
    )
    payload["title"] = getattr(run, "title", None)
    payload["caption"] = getattr(run, "caption", None)
    return StructuralSurfaceResponse.model_validate(payload)

async def _queue_surface(request: StructuralSurfaceRequest, session: AsyncSession, *, commit=True, actor="ui"):
    from services.structural_surface_analytics import (
        compute_structural_surface_selection_signature,
        normalize_structural_surface_params,
    )

    raw_params = request.model_dump(exclude={"force_refresh", "title", "caption"})
    try:
        normalized = normalize_structural_surface_params(raw_params)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    all_job_ids = list(normalized["job_ids"])
    existing_jobs = set(
        (await session.execute(select(Job.id).where(Job.id.in_(all_job_ids)))).scalars().all()
    )
    missing = [jid for jid in all_job_ids if jid not in existing_jobs]
    if missing:
        raise HTTPException(status_code=404, detail=f"Job(s) not found: {', '.join(missing)}")

    cross_run_id = normalized.get("cross_analysis_run_id")
    if cross_run_id:
        linked_cross = await get_analysis_run_by_id(session, str(cross_run_id))
        if linked_cross is None or linked_cross.analysis_type != STRUCTURAL_CROSS_ANALYSIS_V1:
            raise HTTPException(status_code=404, detail=f"Linked cross_analysis_run_id not found: {cross_run_id}")
        if linked_cross.status != "completed":
            raise HTTPException(status_code=409, detail=f"Linked cross_analysis_run_id status is {linked_cross.status}")

    cohort_run_id = normalized.get("cohort_run_id")
    if cohort_run_id:
        linked_cohort = await get_analysis_run_by_id(session, str(cohort_run_id))
        if linked_cohort is None or linked_cohort.analysis_type != COHORT_STRUCTURAL_COMPARE_ANALYSIS:
            raise HTTPException(status_code=404, detail=f"Linked cohort_run_id not found: {cohort_run_id}")
        if linked_cohort.status != "completed":
            raise HTTPException(status_code=409, detail=f"Linked cohort_run_id status is {linked_cohort.status}")

    try:
        selection_signature = await compute_structural_surface_selection_signature(session, normalized)
        run, cache_hit = await request_selection_analysis(
            session,
            selection_signature,
            STRUCTURAL_SURFACE_V1,
            raw_params=normalized,
            force_refresh=bool(request.force_refresh),
            requested_by=actor,
            commit=commit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    await _apply_analysis_run_labels(session, run, title=request.title, caption=request.caption, commit=commit)
    return run, cache_hit, selection_signature, normalized





@router.get("/structural-surface/{run_id}", response_model=StructuralSurfaceResponse)
async def get_structural_surface(
    run_id: str,
    session: AsyncSession = Depends(get_session),
):
    """Fetch status and persisted results of a structural surface biophysics run."""
    from services.structural_surface_analytics import format_structural_surface_response

    run = await get_analysis_run_by_id(session, run_id)
    if run is None or run.analysis_type != STRUCTURAL_SURFACE_V1:
        raise HTTPException(status_code=404, detail="Structural surface analysis run not found")

    full_result = load_analysis_result(run) if run.status == "completed" else None
    payload = format_structural_surface_response(
        full_result,
        run_id=str(run.id),
        status=str(run.status),
        cache_hit=bool(run.status == "completed"),
        selection_signature=str(run.subject_id),
        config=run.params_json or {},
        error_message=run.error_message,
    )
    payload["title"] = getattr(run, "title", None)
    payload["caption"] = getattr(run, "caption", None)
    return StructuralSurfaceResponse.model_validate(payload)


# =============================================================================
# Unified Populations: Definition Validation, Geometry Preview & Rule Preview
# (R2.05, R2.06, R2.22, R2.23 — read-only preview routes under /api/analytics/populations/*;
#  durable statistical execution belongs to Stats Toolkit via /api/analyses/*)
# =============================================================================


class PopulationDefinitionValidateRequest(BaseModel):
    definition: Dict[str, Any]
    strict_conflicts: bool = False


class PopulationGeometryPreviewRequest(BaseModel):
    observable: Dict[str, Any]
    structure: Optional[Dict[str, Any]] = None
    path: Optional[str] = None
    design_id: Optional[str] = None
    model_number: Optional[int] = Field(default=None, ge=1)
    pbc_policy: str = "none"
    reference_source: Optional[Dict[str, Any]] = None


class PopulationDefinitionPreviewRequest(BaseModel):
    sources: List[Dict[str, Any]] = Field(..., min_length=1)
    definition: Dict[str, Any]
    alternate_definition: Optional[Dict[str, Any]] = None
    preview_limit: int = Field(default=100, ge=1, le=500)


@router.post("/populations/definitions/validate")
async def validate_population_definition_endpoint(
    request: PopulationDefinitionValidateRequest,
):
    """Validate and normalize a reusable population state definition (R2.06)."""
    from services.populations import validate_population_definition

    try:
        normalized = validate_population_definition(
            request.definition,
            strict_conflicts=bool(request.strict_conflicts),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        "valid": True,
        "definition": normalized,
        "definition_digest": normalized["definition_digest"],
        "measurement_digest": normalized["measurement_digest"],
        "semantic_digest": normalized["semantic_digest"],
        "rule_conflicts": normalized["rule_conflicts"],
        "has_ambiguity": normalized["has_ambiguity"],
    }


@router.post("/populations/geometry/preview")
async def preview_population_geometry_endpoint(
    request: PopulationGeometryPreviewRequest,
    session: AsyncSession = Depends(get_session),
):
    """Preview a single-structure coordinate geometry observable with exact atom identities (R2.22/C2.22)."""
    from services.populations.geometry import (
        GeometryError,
        evaluate_geometry_observable,
        load_structure_frame,
    )
    from services.populations.projection import _resolve_existing_path, _resolve_reference_frame

    frame = None
    try:
        if request.structure is not None:
            frame = load_structure_frame(request.structure, model_number=request.model_number)
        elif request.path is not None:
            resolved = _resolve_existing_path(request.path)
            if resolved is None:
                raise HTTPException(status_code=404, detail=f"Structure path not found: {request.path}")
            frame = load_structure_frame(resolved, model_number=request.model_number)
        elif request.design_id is not None:
            design = await session.get(Design, str(request.design_id))
            if design is None:
                raise HTTPException(status_code=404, detail=f"Design not found: {request.design_id}")
            resolved = _resolve_existing_path(design.pdb_path)
            if resolved is None:
                raise HTTPException(status_code=404, detail=f"Design structure file missing: {design.pdb_path}")
            frame = load_structure_frame(resolved, model_number=request.model_number)
        else:
            raise HTTPException(status_code=400, detail="Provide structure, path, or design_id for geometry preview")
    except KeyError:
        return {
            "value": None,
            "unit": request.observable.get("unit"),
            "eligible": False,
            "exclusion_reason": "missing_requested_model",
            "resolved_atoms": [],
            "fit_atoms": [],
            "pbc_applied": False,
            "rotation_det": None,
            "fit_rmsd": None,
            "details": {"requested_model_number": request.model_number},
            "mapping_metadata": {},
        }
    except (GeometryError, ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    ref_frame = None
    ref_err = None
    if request.reference_source is not None:
        ref_frame, ref_err = await _resolve_reference_frame(session, request.reference_source, principal_id=None)
        if ref_err is not None:
            return {
                "value": None,
                "unit": request.observable.get("unit"),
                "eligible": False,
                "exclusion_reason": ref_err,
                "resolved_atoms": [],
                "fit_atoms": [],
                "pbc_applied": False,
                "rotation_det": None,
                "fit_rmsd": None,
                "details": {},
                "mapping_metadata": {},
            }

    try:
        measurement = evaluate_geometry_observable(
            frame,
            request.observable,
            reference_frame=ref_frame,
            pbc_policy=request.pbc_policy,
        )
    except (GeometryError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return measurement.to_dict()


def _extract_populations_principal(http_request: Request | None) -> Any:
    if http_request is None:
        return None
    state_user = getattr(http_request.state, "current_user", None)
    if state_user is not None:
        return state_user
    state_principal = getattr(http_request.state, "authenticated_principal", None)
    if state_principal is not None:
        return state_principal
    hdr = http_request.headers.get("X-BMS-Principal") or http_request.headers.get("X-BMS-User")
    if hdr and hdr.strip():
        return {"id": hdr.strip(), "roles": []}
    return None


@router.post("/populations/definitions/preview")
async def preview_population_definition_endpoint(
    request: PopulationDefinitionPreviewRequest,
    http_request: Request,
    session: AsyncSession = Depends(get_session),
):
    """Read-only rule coverage & sensitivity preview over unified sources (R2.05/R2.06/R2.23).

    Returns coverage, exclusions, and optional paired sensitivity counts without inventing
    local statistical occupancy estimates (Stats Toolkit owns descriptive.state_occupancy).
    """
    from services.populations import (
        compare_population_sensitivity,
        project_population_observations,
        reclassify_projection,
        validate_population_definition,
    )

    current_user = _extract_populations_principal(http_request)
    try:
        base_proj = await project_population_observations(
            session,
            sources=request.sources,
            definition=request.definition,
            current_user=current_user,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    sensitivity = None
    alt_summary = None
    if request.alternate_definition is not None:
        try:
            norm_alt = validate_population_definition(request.alternate_definition)
            if base_proj.definition.get("measurement_digest") == norm_alt.get("measurement_digest"):
                alt_proj = reclassify_projection(base_proj, norm_alt)
            else:
                alt_proj = await project_population_observations(
                    session,
                    sources=request.sources,
                    definition=norm_alt,
                    current_user=current_user,
                )
            sensitivity = compare_population_sensitivity(base_proj, alt_proj)
            alt_summary = {
                "definition_digest": alt_proj.definition_digest,
                "row_count": alt_proj.row_count,
                "categories": alt_proj.categories,
                "mapping_diagnostics": alt_proj.mapping_diagnostics,
            }
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    cols = base_proj.columns
    n_preview = min(int(request.preview_limit), base_proj.row_count)
    preview_rows = [
        {
            "observation_id": cols["observation_ids"][i],
            "group": cols["groups"][i],
            "source_id": cols["source_ids"][i],
            "state": cols["states"][i],
            "value": cols["values"][i],
            "exclusion_reason": cols["exclusion_reasons"][i],
            "replica_id": cols["replica_ids"][i],
            "time": cols["times"][i],
            "model_number": cols["model_numbers"][i],
            "candidate_ref": cols["candidate_refs"][i],
            "additional_flags": cols["additional_flags"][i],
        }
        for i in range(n_preview)
    ]
    return {
        "schema_version": base_proj.schema_version,
        "row_count": base_proj.row_count,
        "preview_row_count": len(preview_rows),
        "preview_rows": preview_rows,
        "sampling_basis": base_proj.sampling_basis,
        "event_mode": base_proj.event_mode,
        "unit_of_independence": base_proj.unit_of_independence,
        "categories": base_proj.categories,
        "group_order": base_proj.group_order,
        "requested_counts_by_group": base_proj.requested_counts_by_group,
        "definition": base_proj.definition,
        "definition_digest": base_proj.definition_digest,
        "source_fingerprints": base_proj.source_fingerprints,
        "mapping_diagnostics": base_proj.mapping_diagnostics,
        "preparation_vs_production": base_proj.preparation_vs_production,
        "alternate_summary": alt_summary,
        "sensitivity": sensitivity,
        "stats_authority": "stats_toolkit_required",
    }
