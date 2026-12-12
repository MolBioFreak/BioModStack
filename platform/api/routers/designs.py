"""
Designs API router - Query and manage protein designs.

Provides endpoints for listing, filtering, and managing designs
stored in the SQLite database after pipeline ingestion.
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, and_, case, inspect as sa_inspect
from sqlalchemy.exc import NoInspectionAvailable
from sqlalchemy.orm import load_only
from starlette.concurrency import run_in_threadpool
from typing import Optional, List, Dict, Any, Union, Literal
from pydantic import BaseModel, ConfigDict, Field
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import math
import re

from services.scientific_analytics import MetricState, MetricDescriptor, MetricSource, ScientificCohort, owning_jobs, projection, persisted_projection, revision_for_job, partition, native_scalar_owner
from database import get_session, Design, Job
from services.analysis_registry import scientific_contract_revision, unavailable_scientific_identity
from services.scientific_viewer_contract import ScientificViewerMetric, ScientificResidueMetric, ScientificAtomMetric, ScientificChainMetric, ViewerDocument
from paths import resolve_runtime_data_path, to_allowed_relative
from services.analysis_runs import get_matching_design_analysis_run, load_analysis_result, validate_owned_design_analysis_request
from services.cdr_annotator import extract_sequence_from_pdb
from services.stage_review import REVIEWABLE_STAGES, load_review_gate_snapshot
from services.result_contracts import REVIEW_CONTRACT_VERSION, build_review_artifact_manifest, resolve_result_contract
from services.design_metrics import build_design_metric_completeness, build_design_metric_provenance
from metric_models import query_design_metrics, query_design_metrics_grouped, query_job_metrics
from services.metric_extractors.heavy_arrays import load_residue_plddt
from services.metric_extractors.registry import CORE_DESIGN_SCALAR_COLUMNS, EXTENDED_DESIGN_SCALAR_COLUMNS
from antibody_pipeline_contract import infer_antibody_artifact_class_from_stage, normalize_antibody_artifact_class


router = APIRouter()

_TWO_LETTER_ELEMENTS = {
    "BR", "CL", "NA", "MG", "AL", "SI", "CA", "SC", "TI", "CR", "MN", "FE", "CO", "NI", "CU",
    "ZN", "GA", "GE", "AS", "SE", "SR", "ZR", "MO", "RU", "RH", "PD", "AG", "CD", "IN", "SN",
    "SB", "TE", "CS", "BA", "LA", "CE", "PR", "ND", "SM", "EU", "GD", "TB", "DY", "HO", "ER",
    "TM", "YB", "LU", "HF", "TA", "RE", "OS", "IR", "PT", "AU", "HG", "TL", "PB", "BI",
}
_PRESERVED_REVIEW_PAYLOAD_KEYS = ("review_filter_sets",)


def _guess_pdb_element(atom_name: str) -> str:
    raw_name = (atom_name or "")[:4].ljust(4)
    letters = "".join(char for char in raw_name if char.isalpha()).upper()
    if not letters:
        return ""

    # PDB atom names are alignment-sensitive. When the first column is blank,
    # names like " CA " are alpha carbons, not the element calcium.
    if raw_name[0].isspace() or raw_name[0].isdigit():
        return letters[0]

    if len(letters) >= 2 and raw_name[0].isalpha() and raw_name[1].isalpha() and letters[:2] in _TWO_LETTER_ELEMENTS:
        return letters[:2].title()
    return letters[0]


def _normalize_pdb_for_viewer(pdb_text: str) -> str:
    normalized_lines: list[str] = []
    for raw_line in pdb_text.splitlines():
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            continue
        record = line[:6].strip().upper()
        if record in {"ATOM", "HETATM"}:
            padded = line.ljust(80)
            element = padded[76:78].strip() or _guess_pdb_element(padded[12:16].strip())
            charge = padded[78:80].strip()
            normalized_lines.append(f"{padded[:76]}{element:>2}{charge:>2}")
            continue
        if record in {"ANISOU", "TER"}:
            normalized_lines.append(line.ljust(80))
            continue
        normalized_lines.append(line)

    if not normalized_lines or normalized_lines[-1].strip().upper() != "END":
        normalized_lines.append("END")

    return "\n".join(normalized_lines) + "\n"


def _merge_review_payload(
    gate_payload: Optional[Dict[str, Any]],
    existing_payload: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    merged = dict(gate_payload or {})
    existing = existing_payload if isinstance(existing_payload, dict) else {}
    for key in _PRESERVED_REVIEW_PAYLOAD_KEYS:
        if key in merged:
            continue
        preserved_value = existing.get(key)
        if isinstance(preserved_value, list) and preserved_value:
            merged[key] = preserved_value
    return merged


async def _hydrate_review_job(_session: AsyncSession, job: Optional[Job]) -> Optional[str]:
    """Read the persisted review state for a result view without mutating it.

    Gate restoration and review-row materialization are worker/repair duties;
    GET handlers must not modify database state as a side effect of rendering.
    """
    if job is None:
        return None

    gate_stage, _gate_payload = load_review_gate_snapshot(
        job.child_output_dir or job.output_dir,
        job.awaiting_stage,
        job_id=str(job.id),
    )
    review_stage = str(job.awaiting_stage or gate_stage or "").strip().lower()
    return review_stage if job.awaiting_input and review_stage in REVIEWABLE_STAGES else None


def _should_force_review_stage_listing(job: Optional[Job], review_stage: Optional[str]) -> bool:
    normalized_stage = str(review_stage or "").strip().lower()
    return bool(job and job.awaiting_input and normalized_stage in REVIEWABLE_STAGES)


def _structure_file_response(path: Path, filename_root: str):
    if not path.exists():
        raise HTTPException(status_code=404, detail="Structure file not found on disk")

    if path.suffix.lower() == ".pdb":
        normalized_pdb = _normalize_pdb_for_viewer(path.read_text(errors="ignore"))
        filename = f"{filename_root}{path.suffix or '.pdb'}"
        return Response(
            content=normalized_pdb,
            media_type="text/plain",
            headers={"Content-Disposition": f'inline; filename="{filename}"'},
        )

    return FileResponse(
        path=path,
        filename=f"{filename_root}{path.suffix or '.pdb'}",
        media_type="text/plain",
    )


# --- Pydantic Schemas ---


class ChainMetric(BaseModel):
    type: str
    length: int
    avg_plddt: Optional[float]
    plddt: Optional[List[float]]
    residue_numbers: Optional[List[int]]

class ChainMetricsResponse(BaseModel):
    design_id: str
    chains: Dict[str, ChainMetric]


class DesignResponse(BaseModel):
    core_protein_scientific_contract: Optional[int] = None
    scientific_structure_document: Optional[ViewerDocument] = None
    native_sample: Optional[Dict[str, Any]] = None
    id: str
    job_id: str
    name: str
    pdb_path: Optional[str]
    
    # Structural metrics
    num_helices: Optional[int]
    num_strands: Optional[int]
    rog: Optional[float]
    rfd_rog: Optional[float]
    
    # Sequence metrics
    mpnn_score: Optional[float]
    fampnn_psce: Optional[float]
    fampnn_max_residue_psce: Optional[float] = None
    fampnn_min_residue_psce: Optional[float] = None
    
    # Prediction metrics
    plddt_overall: Optional[float]
    plddt_binder: Optional[float]
    plddt_target: Optional[float]
    pae_interaction: Optional[float]
    pae_overall: Optional[float]
    rmsd_overall: Optional[float]
    rmsd_binder: Optional[float]
    rmsd_target: Optional[float]
    
    # Boltz-2 specific
    conf_score: Optional[float]
    ptm: Optional[float]
    ligand_iptm: Optional[float]
    affinity_score: Optional[float]
    binder_probability: Optional[float]
    
    # Interface metrics (complexes)
    iptm: Optional[float] = None
    protein_iptm: Optional[float] = None
    complex_iplddt: Optional[float] = None
    complex_ipde: Optional[float] = None
    disorder: Optional[float] = None
    num_recycles: Optional[int] = None
    has_clash: Optional[bool] = None
    chains_ptm: Optional[Union[Dict[str, Optional[float]], List[Optional[float]]]] = None  # {"0":0.76} or [0.76, None, ...]
    pair_chains_iptm: Optional[Union[Dict[str, Dict[str, Optional[float]]], List[List[Optional[float]]]]] = None  # matrix
    confidence_metrics: Optional[Dict[str, Any]] = None
    metric_provenance: Optional[Dict[str, Any]] = None
    metric_completeness: Optional[Dict[str, Any]] = None
    ipsae: Optional[float] = None
    ipsae_min: Optional[float] = None
    ipsae_binder_to_target: Optional[float] = None
    ipsae_target_to_binder: Optional[float] = None
    ipsae_d0chn: Optional[float] = None
    ipsae_d0dom: Optional[float] = None
    ipsae_chain_pair: Optional[str] = None
    pdockq: Optional[float] = None
    pdockq2: Optional[float] = None
    lis: Optional[float] = None
    ranking_score: Optional[float] = None
    buried_sasa: Optional[float] = None
    interface_ddg: Optional[float] = None
    normalized_metrics: Optional[Dict[str, Dict[str, Any]]] = None
    
    # Per-residue metrics (for charts)
    residue_plddt: Optional[List[float]] = None
    chain_metrics: Optional[Dict[str, ChainMetric]] = None
    
    # Antibody CDR annotation
    binder_length: Optional[int] = None
    binder_sequence: Optional[str] = None
    antibody_type: Optional[str] = None  # vhh, fab, scfv
    cdr_h1: Optional[str] = None
    cdr_h2: Optional[str] = None
    cdr_h3: Optional[str] = None
    cdr_l1: Optional[str] = None
    cdr_l2: Optional[str] = None
    cdr_l3: Optional[str] = None
    cdr_h1_length: Optional[int] = None
    cdr_h2_length: Optional[int] = None
    cdr_h3_length: Optional[int] = None
    cdr_l1_length: Optional[int] = None
    cdr_l2_length: Optional[int] = None
    cdr_l3_length: Optional[int] = None
    
    # User annotations. SQLite legacy/import rows may contain NULL despite the
    # modern ORM default, so the serializer normalizes that state to false.
    is_favorite: bool = False
    notes: Optional[str]

    # Lineage / provenance
    lineage_root_job_id: Optional[str] = None
    parent_design_id: Optional[str] = None
    origin_design_id: Optional[str] = None
    origin_job_id: Optional[str] = None
    origin_backbone_design_id: Optional[str] = None
    stage_family: Optional[str] = None
    stage_mode: Optional[str] = None
    source_stage_job_id: Optional[str] = None
    source_stage_family: Optional[str] = None
    source_stage_mode: Optional[str] = None
    source_pdb_path: Optional[str] = None
    source_design_name: Optional[str] = None
    artifact_class: Optional[str] = None
    artifact_schema_version: Optional[int] = None
    review_profile_id: Optional[str] = None
    review_contract_version: Optional[int] = None
    review_contract_source: Optional[str] = None
    review_artifact_manifest: Optional[Dict[str, Any]] = None
    review_role_map: Optional[Dict[str, Any]] = None
    result_set: Optional[str] = None
    result_set_label: Optional[str] = None
    analysis_contract_id: Optional[str] = None
    supported_analyzers: List[str] = Field(default_factory=list)
    viewer_capabilities: List[str] = Field(default_factory=list)
    required_fields: List[str] = Field(default_factory=list)
    required_artifacts: List[str] = Field(default_factory=list)
    result_contract_schema_version: Optional[int] = None
    result_contract_source: str = "unsupported"
    selected_loop_scope: Optional[Dict[str, Any]] = None
    provenance: Optional[Dict[str, Any]] = None
    is_imported: bool = False
    import_source: Optional[str] = None
    import_method: Optional[str] = None
    import_label: Optional[str] = None
    
    # Backbone grouping & epitope analysis
    backbone_id: Optional[int] = None
    epitope_contact_count: Optional[int] = None
    epitope_min_distance: Optional[float] = None
    epitope_min_atom_distance: Optional[float] = None
    epitope_nearest_antibody_residue: Optional[str] = None
    epitope_nearest_target_residue: Optional[str] = None
    epitope_nearest_antibody_atom: Optional[str] = None
    epitope_nearest_target_atom: Optional[str] = None
    epitope_mapping_mode: Optional[str] = None
    epitope_centroid_distance: Optional[float] = None
    target_contact_count: Optional[int] = None
    target_min_distance: Optional[float] = None
    target_min_atom_distance: Optional[float] = None
    target_nearest_antibody_residue: Optional[str] = None
    target_nearest_target_residue: Optional[str] = None
    target_nearest_antibody_atom: Optional[str] = None
    target_nearest_target_atom: Optional[str] = None
    target_centroid_distance: Optional[float] = None
    detected_antibody_chains: Optional[str] = None
    detected_target_chain: Optional[str] = None
    antibody_residue_count: Optional[int] = None
    target_residue_count: Optional[int] = None
    epitope_residue_count: Optional[int] = None
    passed_screen: Optional[bool] = None
    screening_reason: Optional[str] = None
    source_stage: Optional[str] = None
    artifact_group: Optional[str] = None
    rfa_loop_metrics: Optional[Dict[str, Any]] = None
    rfa_hotspot_metrics: Optional[Dict[str, Any]] = None
    rfa_hotspot_covered_count: Optional[int] = None
    rfa_hotspot_min_distance: Optional[float] = None
    rfa_hotspot_avg_min_distance: Optional[float] = None
    rfa_runtime_seconds: Optional[float] = None
    rfa_device: Optional[str] = None
    rfa_diffusion_steps: Optional[int] = None
    rfa_noise_scale_ca: Optional[float] = None
    rfa_noise_scale_frame: Optional[float] = None
    rfa_guide_scale: Optional[float] = None
    rfa_plddt_initial: Optional[float] = None
    rfa_plddt_final: Optional[float] = None
    rfa_plddt_delta: Optional[float] = None
    rfa_plddt_selected: Optional[float] = None
    rfa_plddt_nonselected: Optional[float] = None
    rfa_plddt_primary: Optional[float] = None
    rfa_plddt_modifiable: Optional[float] = None
    rfa_plddt_all_residue: Optional[float] = None
    rfa_plddt_nonmodifiable: Optional[float] = None
    rfa_plddt_framework: Optional[float] = None
    rfa_plddt_target: Optional[float] = None
    rfa_modifiable_residues: Optional[List[Dict[str, Any]]] = None
    rfa_modifiable_ranges: Optional[List[Dict[str, Any]]] = None
    rfa_confidence_scope: Optional[Dict[str, Any]] = None
    rfa_design_loops: Optional[List[str]] = None
    rfa_hotspots: Optional[List[str]] = None
    
    # Frustration analysis (Historical summary columns)
    frustration_high_count: Optional[int] = None
    frustration_min_count: Optional[int] = None
    frustration_pct_high: Optional[float] = None
    frustration_residues: Optional[List[dict]] = None  # [{pos, chain, frust, frustClass}]
    frustration_csv_path: Optional[str] = None
    frustration_csv_relpath: Optional[str] = None
    
    # PPIFlow Maturation
    maturation_delta_interface: Optional[float] = None
    maturation_interface_score: Optional[float] = None
    maturation_rmsd: Optional[float] = None
    maturation_selected_delta_interface: Optional[float] = None
    maturation_selected_interface_score: Optional[float] = None
    maturation_selected_rmsd: Optional[float] = None
    maturation_nonselected_rmsd: Optional[float] = None
    ppiflow_primary_loop: Optional[str] = None
    ppiflow_primary_loop_rmsd: Optional[float] = None
    ppiflow_primary_loop_target_contact_delta: Optional[int] = None
    ppiflow_primary_loop_target_distance_delta: Optional[float] = None
    ppiflow_primary_loop_epitope_contact_delta: Optional[int] = None
    ppiflow_primary_loop_epitope_distance_delta: Optional[float] = None
    ppiflow_objective_mode: Optional[str] = None
    ppiflow_objective_score: Optional[float] = None
    ppiflow_filter_passed: Optional[bool] = None
    ppiflow_filter_reason: Optional[str] = None
    ppiflow_loop_metrics: Optional[Dict[str, Any]] = None
    rosetta_interface_score: Optional[float] = None
    rosetta_interface_dg: Optional[float] = None
    rosetta_interface_dsasa: Optional[float] = None
    rosetta_interface_packstat: Optional[float] = None
    rosetta_interface_shape_complementarity: Optional[float] = None
    rosetta_interface_hbond_count: Optional[int] = None
    rosetta_interface_id: Optional[str] = None
    rosetta_interface_score_unit: Optional[str] = None
    rosetta_interface_score_direction: Optional[str] = None
    rosetta_interface_analyzer_used: Optional[bool] = None
    rosetta_interface_warning: Optional[str] = None
    
    # Imported rows can legitimately predate timestamp backfills.
    created_at: Optional[datetime] = None
    
    model_config = ConfigDict(from_attributes=True)


class DesignAggregateSummary(BaseModel):
    total: int
    favorites: int
    avg_plddt: Optional[float] = None
    avg_pae: Optional[float] = None
    avg_ptm: Optional[float] = None
    avg_iptm: Optional[float] = None
    avg_ipsae: Optional[float] = None
    avg_affinity: Optional[float] = None
    avg_binder_probability: Optional[float] = None
    avg_epitope_contacts: Optional[float] = None
    avg_target_contacts: Optional[float] = None
    avg_epitope_distance: Optional[float] = None
    avg_target_distance: Optional[float] = None
    avg_hotspot_coverage: Optional[float] = None
    avg_psce: Optional[float] = None
    high_confidence: int
    low_error: int
    high_contacts: int
    screen_passed: int
    screen_failed: int


class NativeScalarQuery(BaseModel):
    """One descriptor cohort and metric; bounds use the descriptor's raw unit."""
    model_config = {"extra": "forbid", "allow_inf_nan": False}
    cohort_key: str | None = None
    metric_id: str | None = None
    unit: str | None = None
    minimum: float | None = Field(default=None, strict=True)
    maximum: float | None = Field(default=None, strict=True)
    include_missing: bool = False
    order: Literal['asc', 'desc'] | None = None


class DesignList(BaseModel):
    designs: List[DesignResponse]
    total: int
    summary: Optional[DesignAggregateSummary] = None
    model_counts: Dict[str, int] = Field(default_factory=dict)
    scientific: Optional[Dict[str, Any]] = None


class DesignQueryRequest(BaseModel):
    native: NativeScalarQuery | None = None
    native_output: Literal["page", "ids", "json", "csv"] = "page"
    job_id: Optional[str] = None
    model_id: Optional[str] = None
    include_children: Optional[bool] = True
    design_ids: Optional[List[str]] = None
    q: Optional[str] = None
    backbone_id: Optional[int] = None
    plddt_min: Optional[float] = None
    pae_max: Optional[float] = None
    iptm_min: Optional[float] = None
    ipsae_min: Optional[float] = None
    epitope_contacts_min: Optional[int] = None
    target_contacts_min: Optional[int] = None
    epitope_max_dist: Optional[float] = None
    target_max_dist: Optional[float] = None
    binder_length_min: Optional[int] = None
    binder_length_max: Optional[int] = None
    cdr_h1_min: Optional[int] = None
    cdr_h1_max: Optional[int] = None
    cdr_h2_min: Optional[int] = None
    cdr_h2_max: Optional[int] = None
    cdr_h3_min: Optional[int] = None
    cdr_h3_max: Optional[int] = None
    rog_min: Optional[float] = None
    rog_max: Optional[float] = None
    rfd_rog_min: Optional[float] = None
    rfd_rog_max: Optional[float] = None
    favorites_only: Optional[bool] = False
    artifact_group: Optional[str] = None
    artifact_class: Optional[str] = None
    stage_family: Optional[str] = None
    source_stage_family: Optional[str] = None
    sort_by: Optional[str] = None
    sort_desc: Optional[bool] = True
    limit: Optional[int] = 100
    offset: Optional[int] = 0
    include_summary: Optional[bool] = False


class FavoriteUpdate(BaseModel):
    is_favorite: bool


class NotesUpdate(BaseModel):
    notes: str


class PlotlyMetricPoint(BaseModel):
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


class PlotlyMetricMetadata(BaseModel):
    label: str
    description: Optional[str] = None
    unit: Optional[str] = None
    source: Optional[str] = None
    semantics: Optional[str] = None
    higher_is_better: Optional[bool] = None
    color: Optional[str] = None


class PlotlyChartSuggestion(BaseModel):
    id: str
    label: str
    type: str
    xAxis: Optional[str] = None
    yAxis: Optional[str] = None
    zAxis: Optional[str] = None
    colorBy: Optional[str] = None
    description: Optional[str] = None


class PlotlyMetricsResponse(BaseModel):
    scientific_cohorts: List[ScientificCohort] = []
    job_id: str
    metric_keys: List[str]
    points: List[PlotlyMetricPoint]
    total: int
    metric_metadata: Dict[str, PlotlyMetricMetadata] = {}
    chart_suggestions: List[PlotlyChartSuggestion] = []
    analysis_run_id: Optional[str] = None
    stats_run: Optional[Dict[str, Any]] = None
    stats_status: Optional[str] = None
    stale: bool = False
    reason: Optional[str] = None
    histogram_bins: Optional[int] = None
    shared_bins: Optional[bool] = None
    correlation_run_id: Optional[str] = None
    correlation_stats_run: Optional[Dict[str, Any]] = None
    correlation_status: Optional[str] = None
    correlation_stale: bool = False
    correlation_method: Optional[str] = None
    correlation_p_adjust_method: Optional[str] = None


class PlotlyMetricsRequest(BaseModel):
    include_children: bool = True
    design_ids: Optional[List[str]] = None
    limit: int = Field(10000, ge=1, le=10000)
    offset: int = Field(0, ge=0)


# Analytics may return a larger, still bounded payload because this path uses
# a narrow numeric SQL projection rather than the ordinary design-list schema.
ANALYTICS_MAX_DESIGNS = 10000


ANALYTICS_LOAD_ONLY_COLUMNS = (
    Design.id,
    Design.name,
    Design.created_at,
    Design.pdb_path,
    Design.review_profile_id,
    Design.plddt_overall,
    Design.plddt_binder,
    Design.plddt_target,
    Design.pae_interaction,
    Design.pae_overall,
    Design.rmsd_overall,
    Design.rmsd_binder,
    Design.rmsd_target,
    Design.fampnn_psce,
    Design.conf_score,
    Design.ptm,
    Design.iptm,
    Design.protein_iptm,
    Design.ligand_iptm,
    Design.complex_iplddt,
    Design.complex_ipde,
    Design.ipsae,
    Design.ipsae_binder_to_target,
    Design.ipsae_target_to_binder,
    Design.ipsae_d0chn,
    Design.ipsae_d0dom,
    Design.ipsae_min,
    Design.pdockq,
    Design.pdockq2,
    Design.lis,
    Design.ranking_score,
    Design.buried_sasa,
    Design.interface_ddg,
    Design.disorder,
    Design.num_recycles,
    Design.affinity_score,
    Design.binder_probability,
    Design.rog,
    Design.rfd_rog,
    Design.mpnn_score,
    Design.cdr_h1_length,
    Design.cdr_h2_length,
    Design.cdr_h3_length,
    Design.binder_length,
    Design.epitope_contact_count,
    Design.epitope_min_distance,
    Design.epitope_min_atom_distance,
    Design.epitope_centroid_distance,
    Design.target_contact_count,
    Design.target_min_distance,
    Design.target_min_atom_distance,
    Design.target_centroid_distance,
    Design.rfa_hotspot_covered_count,
    Design.rfa_hotspot_min_distance,
    Design.rfa_hotspot_avg_min_distance,
    Design.rfa_runtime_seconds,
    Design.rfa_plddt_initial,
    Design.rfa_plddt_final,
    Design.rfa_plddt_delta,
    Design.rfa_plddt_selected,
    Design.rfa_plddt_nonselected,
    Design.frustration_high_count,
    Design.frustration_min_count,
    Design.frustration_pct_high,
    Design.maturation_delta_interface,
    Design.maturation_interface_score,
    Design.maturation_rmsd,
    Design.maturation_selected_delta_interface,
    Design.maturation_selected_interface_score,
    Design.maturation_selected_rmsd,
    Design.maturation_nonselected_rmsd,
    Design.ppiflow_primary_loop,
    Design.ppiflow_primary_loop_rmsd,
    Design.ppiflow_primary_loop_target_contact_delta,
    Design.ppiflow_primary_loop_target_distance_delta,
    Design.ppiflow_primary_loop_epitope_contact_delta,
    Design.ppiflow_primary_loop_epitope_distance_delta,
    Design.ppiflow_objective_mode,
    Design.ppiflow_objective_score,
    Design.ppiflow_filter_passed,
    Design.ppiflow_filter_reason,
    Design.ppiflow_loop_metrics,
    Design.lineage_root_job_id,
    Design.parent_design_id,
    Design.origin_design_id,
    Design.origin_job_id,
    Design.origin_backbone_design_id,
    Design.stage_family,
    Design.stage_mode,
    Design.source_stage_job_id,
    Design.source_stage_family,
    Design.source_stage_mode,
    Design.source_pdb_path,
    Design.source_design_name,
    Design.source_stage_job_id,
    Design.source_stage_family,
    Design.source_stage_mode,
    Design.source_pdb_path,
    Design.source_design_name,
    Design.source_stage_job_id,
    Design.source_stage_family,
    Design.source_stage_mode,
    Design.source_pdb_path,
    Design.source_design_name,
    Design.selected_loop_scope,
    Design.provenance,
    Design.screening_reason,
    Design.has_clash,
    Design.confidence_metrics,
)

DESIGN_LIST_LOAD_ONLY_COLUMNS = (
    Design.id,
    Design.job_id,
    Design.name,
    Design.pdb_path,
    Design.producer_model_id,
    Design.aligned_error_path,
    Design.aligned_error_format,
    Design.aligned_error_key,
    Design.review_profile_id,
    Design.review_contract_version,
    Design.review_contract_source,
    Design.review_role_map,
    Design.review_artifact_manifest,
    Design.num_helices,
    Design.num_strands,
    Design.rog,
    Design.rfd_rog,
    Design.mpnn_score,
    Design.fampnn_psce,
    Design.plddt_overall,
    Design.plddt_binder,
    Design.plddt_target,
    Design.pae_interaction,
    Design.pae_overall,
    Design.rmsd_overall,
    Design.rmsd_binder,
    Design.rmsd_target,
    Design.conf_score,
    Design.confidence_metrics,
    Design.ptm,
    Design.ligand_iptm,
    Design.affinity_score,
    Design.binder_probability,
    Design.iptm,
    Design.protein_iptm,
    Design.complex_iplddt,
    Design.complex_ipde,
    Design.disorder,
    Design.num_recycles,
    Design.has_clash,
    Design.ipsae,
    Design.ipsae_binder_to_target,
    Design.ipsae_target_to_binder,
    Design.ipsae_d0chn,
    Design.ipsae_d0dom,
    Design.ipsae_chain_pair,
    Design.binder_length,
    Design.antibody_type,
    Design.cdr_h1,
    Design.cdr_h2,
    Design.cdr_h3,
    Design.cdr_l1,
    Design.cdr_l2,
    Design.cdr_l3,
    Design.cdr_h1_length,
    Design.cdr_h2_length,
    Design.cdr_h3_length,
    Design.cdr_l1_length,
    Design.cdr_l2_length,
    Design.cdr_l3_length,
    Design.is_favorite,
    Design.notes,
    Design.backbone_id,
    Design.epitope_contact_count,
    Design.epitope_min_distance,
    Design.epitope_min_atom_distance,
    Design.epitope_nearest_antibody_residue,
    Design.epitope_nearest_target_residue,
    Design.epitope_nearest_antibody_atom,
    Design.epitope_nearest_target_atom,
    Design.epitope_mapping_mode,
    Design.epitope_centroid_distance,
    Design.target_contact_count,
    Design.target_min_distance,
    Design.target_min_atom_distance,
    Design.target_nearest_antibody_residue,
    Design.target_nearest_target_residue,
    Design.target_nearest_antibody_atom,
    Design.target_nearest_target_atom,
    Design.target_centroid_distance,
    Design.detected_antibody_chains,
    Design.detected_target_chain,
    Design.antibody_residue_count,
    Design.target_residue_count,
    Design.epitope_residue_count,
    Design.passed_screen,
    Design.screening_reason,
    Design.source_stage,
    Design.artifact_group,
    Design.artifact_class,
    Design.artifact_schema_version,
    Design.rfa_hotspot_covered_count,
    Design.rfa_hotspot_min_distance,
    Design.rfa_hotspot_avg_min_distance,
    Design.rfa_runtime_seconds,
    Design.rfa_device,
    Design.rfa_diffusion_steps,
    Design.rfa_noise_scale_ca,
    Design.rfa_noise_scale_frame,
    Design.rfa_guide_scale,
    Design.rfa_plddt_initial,
    Design.rfa_plddt_final,
    Design.rfa_plddt_delta,
    Design.rfa_plddt_selected,
    Design.rfa_plddt_nonselected,
    Design.fr2_contacts,
    Design.de_loop,
    Design.fr3_contacts,
    Design.fr4_contacts,
    Design.frustration_high_count,
    Design.frustration_min_count,
    Design.frustration_pct_high,
    Design.maturation_delta_interface,
    Design.maturation_interface_score,
    Design.maturation_rmsd,
    Design.maturation_selected_delta_interface,
    Design.maturation_selected_interface_score,
    Design.maturation_selected_rmsd,
    Design.maturation_nonselected_rmsd,
    Design.ppiflow_primary_loop,
    Design.ppiflow_primary_loop_rmsd,
    Design.ppiflow_primary_loop_target_contact_delta,
    Design.ppiflow_primary_loop_target_distance_delta,
    Design.ppiflow_primary_loop_epitope_contact_delta,
    Design.ppiflow_primary_loop_epitope_distance_delta,
    Design.ppiflow_objective_mode,
    Design.ppiflow_objective_score,
    Design.ppiflow_filter_passed,
    Design.ppiflow_filter_reason,
    Design.ppiflow_loop_metrics,
    Design.lineage_root_job_id,
    Design.parent_design_id,
    Design.origin_design_id,
    Design.origin_job_id,
    Design.origin_backbone_design_id,
    Design.stage_family,
    Design.stage_mode,
    Design.source_stage_job_id,
    Design.source_stage_family,
    Design.source_stage_mode,
    Design.source_pdb_path,
    Design.source_design_name,
    Design.selected_loop_scope,
    Design.provenance,
    Design.created_at,
    *(getattr(Design, _ext_col) for _ext_col in EXTENDED_DESIGN_SCALAR_COLUMNS if hasattr(Design, _ext_col)),
)

BACKBONE_SUMMARY_LOAD_ONLY_COLUMNS = (
    Design.id,
    Design.name,
    Design.pdb_path,
    Design.created_at,
    Design.backbone_id,
    Design.plddt_overall,
    Design.iptm,
    Design.ptm,
    Design.pae_overall,
    Design.target_contact_count,
    Design.epitope_contact_count,
    Design.target_min_distance,
    Design.epitope_min_distance,
    Design.cdr_h1_length,
    Design.cdr_h2_length,
    Design.cdr_h3_length,
    Design.rfa_hotspot_covered_count,
    Design.lineage_root_job_id,
    Design.parent_design_id,
    Design.origin_design_id,
    Design.origin_job_id,
    Design.origin_backbone_design_id,
    Design.stage_family,
    Design.stage_mode,
    Design.source_stage_job_id,
    Design.source_stage_family,
    Design.source_stage_mode,
    Design.source_pdb_path,
    Design.source_design_name,
    Design.selected_loop_scope,
    Design.provenance,
)


def _append_numeric_values(value: Any, out: List[float]) -> None:
    """Recursively collect finite numeric values from nested JSON-like structures."""
    if isinstance(value, bool):
        out.append(1.0 if value else 0.0)
        return
    if isinstance(value, (int, float)):
        val = float(value)
        if math.isfinite(val):
            out.append(val)
        return
    if isinstance(value, list):
        for item in value:
            _append_numeric_values(item, out)
        return
    if isinstance(value, dict):
        for item in value.values():
            _append_numeric_values(item, out)


def _inject_metric(metrics: Dict[str, float], key: str, value: Any) -> None:
    """Insert a scalar metric, or summarize nested metric values for plotting."""
    if isinstance(value, bool):
        metrics[key] = 1.0 if value else 0.0
        return
    if isinstance(value, (int, float)):
        val = float(value)
        if math.isfinite(val):
            metrics[key] = val
        return

    flattened: List[float] = []
    _append_numeric_values(value, flattened)
    if not flattened:
        return

    metrics[f"{key}_mean"] = float(sum(flattened) / len(flattened))
    metrics[f"{key}_min"] = float(min(flattened))
    metrics[f"{key}_max"] = float(max(flattened))
    metrics[f"{key}_n"] = float(len(flattened))


def _review_metric_allowed(design: Design, key: str) -> bool:
    normalized = key.strip().lower()
    # Native interchain confidence has no binder/target-role prerequisite.
    if normalized in {"iptm", "protein_iptm", "ligand_iptm", "pair_chains_iptm"}:
        return True
    if normalized in {
        "ipsae",
        "ipsae_min",
        "ipsae_binder_to_target",
        "ipsae_target_to_binder",
        "ipsae_d0chn",
        "ipsae_d0dom",
        "pdockq",
        "pdockq2",
        "lis",
        "ranking_score",
        "buried_sasa",
        "interface_ddg",
    }:
        return True
    capabilities = resolve_result_contract(
        review_profile_id=design.review_profile_id,
    ).viewer_capabilities
    if any(token in normalized for token in (
        "binder", "interface", "interaction", "iptm", "ipsae", "affinity",
        "epitope", "target_contact", "target_distance", "hotspot",
    )):
        return "complex_interface_metrics" in capabilities
    if any(token in normalized for token in ("cdr_", "antibody", "rfa_", "frustration")):
        return "antibody_backbone_metrics" in capabilities
    if any(token in normalized for token in ("maturation", "ppiflow", "selected_loop")):
        return "ppiflow_maturation_metrics" in capabilities
    if any(token in normalized for token in ("fampnn", "mpnn")):
        return "sequence_design_metrics" in capabilities
    return True


def _build_plotly_metrics(design: Design, *, job: Job | None = None) -> Dict[str, float]:
    """Keep legacy flattening isolated from the trusted revision-one projection."""
    if revision_for_job(job) == 1:
        return projection(design)["metrics"]
    metrics: Dict[str, float] = {}

    base_metrics = {
        "plddt_overall": design.plddt_overall,
        "plddt_binder": design.plddt_binder,
        "plddt_target": design.plddt_target,
        "pae_interaction": design.pae_interaction,
        "pae_overall": design.pae_overall,
        "rmsd_overall": design.rmsd_overall,
        "rmsd_binder": design.rmsd_binder,
        "rmsd_target": design.rmsd_target,
        "fampnn_psce": design.fampnn_psce,
        "conf_score": design.conf_score,
        "ptm": design.ptm,
        "iptm": design.iptm,
        "protein_iptm": design.protein_iptm,
        "ligand_iptm": design.ligand_iptm,
        "complex_iplddt": design.complex_iplddt,
        "complex_ipde": design.complex_ipde,
        "ipsae": design.ipsae,
        "ipsae_binder_to_target": design.ipsae_binder_to_target,
        "ipsae_target_to_binder": design.ipsae_target_to_binder,
        "ipsae_d0chn": design.ipsae_d0chn,
        "ipsae_d0dom": design.ipsae_d0dom,
        "ipsae_min": design.ipsae_min,
        "pdockq": design.pdockq,
        "pdockq2": design.pdockq2,
        "lis": design.lis,
        "ranking_score": design.ranking_score,
        "buried_sasa": design.buried_sasa,
        "interface_ddg": design.interface_ddg,
        "disorder": design.disorder,
        "num_recycles": design.num_recycles,
        "affinity_score": design.affinity_score,
        "binder_probability": design.binder_probability,
        "rog": design.rog,
        "rfd_rog": design.rfd_rog,
        "mpnn_score": design.mpnn_score,
        "cdr_h1_length": design.cdr_h1_length,
        "cdr_h2_length": design.cdr_h2_length,
        "cdr_h3_length": design.cdr_h3_length,
        "binder_length": design.binder_length,
        "epitope_contact_count": design.epitope_contact_count,
        "epitope_min_distance": design.epitope_min_distance,
        "epitope_min_atom_distance": design.epitope_min_atom_distance,
        "epitope_centroid_distance": design.epitope_centroid_distance,
        "target_contact_count": design.target_contact_count,
        "target_min_distance": design.target_min_distance,
        "target_min_atom_distance": design.target_min_atom_distance,
        "target_centroid_distance": design.target_centroid_distance,
        "rfa_hotspot_covered_count": design.rfa_hotspot_covered_count,
        "rfa_hotspot_min_distance": design.rfa_hotspot_min_distance,
        "rfa_hotspot_avg_min_distance": design.rfa_hotspot_avg_min_distance,
        "rfa_runtime_seconds": design.rfa_runtime_seconds,
        "rfa_plddt_initial": design.rfa_plddt_initial,
        "rfa_plddt_final": design.rfa_plddt_final,
        "rfa_plddt_delta": design.rfa_plddt_delta,
        "rfa_plddt_selected": design.rfa_plddt_selected,
        "rfa_plddt_nonselected": design.rfa_plddt_nonselected,
        "frustration_high_count": design.frustration_high_count,
        "frustration_min_count": design.frustration_min_count,
        "frustration_pct_high": design.frustration_pct_high,
        "maturation_delta_interface": design.maturation_delta_interface,
        "maturation_interface_score": design.maturation_interface_score,
        "maturation_rmsd": design.maturation_rmsd,
        "maturation_selected_delta_interface": design.maturation_selected_delta_interface,
        "maturation_selected_interface_score": design.maturation_selected_interface_score,
        "maturation_selected_rmsd": design.maturation_selected_rmsd,
        "maturation_nonselected_rmsd": design.maturation_nonselected_rmsd,
        "ppiflow_primary_loop_rmsd": design.ppiflow_primary_loop_rmsd,
        "ppiflow_primary_loop_target_contact_delta": design.ppiflow_primary_loop_target_contact_delta,
        "ppiflow_primary_loop_target_distance_delta": design.ppiflow_primary_loop_target_distance_delta,
        "ppiflow_primary_loop_epitope_contact_delta": design.ppiflow_primary_loop_epitope_contact_delta,
        "ppiflow_primary_loop_epitope_distance_delta": design.ppiflow_primary_loop_epitope_distance_delta,
        "ppiflow_objective_score": design.ppiflow_objective_score,
    }
    _inject_metric(metrics, "screening_reason_present", 1.0 if design.screening_reason else None)
    for key, value in base_metrics.items():
        if _review_metric_allowed(design, key):
            _inject_metric(metrics, key, value)
    if design.has_clash is not None:
        metrics["has_clash"] = 1.0 if design.has_clash else 0.0

    raw_conf = design.confidence_metrics if isinstance(design.confidence_metrics, dict) else {}
    for key, value in raw_conf.items():
        if _review_metric_allowed(design, key):
            _inject_metric(metrics, key, value)

    confornets_sample = raw_conf.get("confornets_sample") if isinstance(raw_conf.get("confornets_sample"), dict) else {}
    confornets_ensemble = raw_conf.get("confornets_ensemble") if isinstance(raw_conf.get("confornets_ensemble"), dict) else {}
    confornets_manifest = raw_conf.get("confornets_artifact_manifest") if isinstance(raw_conf.get("confornets_artifact_manifest"), dict) else {}
    confornets_landscape = raw_conf.get("confornets_landscape") if isinstance(raw_conf.get("confornets_landscape"), dict) else {}
    confornets_training = raw_conf.get("confornets_training_loss_summary") if isinstance(raw_conf.get("confornets_training_loss_summary"), dict) else {}
    confornets_confidence = raw_conf.get("confornets_confidence") if isinstance(raw_conf.get("confornets_confidence"), dict) else {}
    confornets_reference = raw_conf.get("confornets_reference_evaluation") if isinstance(raw_conf.get("confornets_reference_evaluation"), dict) else {}
    confornets_pairwise = raw_conf.get("confornets_pairwise_diversity") if isinstance(raw_conf.get("confornets_pairwise_diversity"), dict) else {}
    confornets_landscape_point = raw_conf.get("confornets_landscape_point") if isinstance(raw_conf.get("confornets_landscape_point"), dict) else {}
    confornets_evaluation_summary = raw_conf.get("confornets_evaluation_summary") if isinstance(raw_conf.get("confornets_evaluation_summary"), dict) else {}
    confornets_sample_index = confornets_sample.get(
        "sample_index",
        confornets_sample.get(
            "frame_index",
            confornets_ensemble.get("sample_index", confornets_ensemble.get("frame_index")),
        ),
    )
    confornets_metrics = {
        "confornets_sample_index": confornets_sample_index,
        "confornets_frame_index": confornets_sample.get("frame_index", confornets_ensemble.get("frame_index")),
        "confornets_bytes": confornets_sample.get("bytes"),
        "confornets_sample_count": confornets_manifest.get("sample_count", confornets_landscape.get("sample_count")),
        "confornets_training_first_loss": confornets_training.get("first_loss"),
        "confornets_training_final_loss": confornets_training.get("final_loss"),
        "confornets_training_min_loss": confornets_training.get("min_loss"),
        "confornets_training_max_loss": confornets_training.get("max_loss"),
        "confornets_training_step_count": confornets_training.get("row_count"),
        "confornets_training_first_step": confornets_training.get("first_step"),
        "confornets_training_last_step": confornets_training.get("last_step"),
        "confornets_confidence_plddt": confornets_confidence.get("plddt"),
        "confornets_confidence_gpde": confornets_confidence.get("gpde"),
        "confornets_confidence_ptm": confornets_confidence.get("ptm"),
        "confornets_confidence_iptm": confornets_confidence.get("iptm"),
        "confornets_min_reference_rmsd": confornets_reference.get("min_reference_rmsd"),
        "confornets_reference_success_at_1": confornets_reference.get("success_at_1"),
        "confornets_pairwise_min_rmsd": confornets_pairwise.get("min_pairwise_rmsd"),
        "confornets_pairwise_mean_rmsd": confornets_pairwise.get("mean_pairwise_rmsd"),
        "confornets_pairwise_max_rmsd": confornets_pairwise.get("max_pairwise_rmsd"),
        "confornets_landscape_x": confornets_landscape_point.get("x"),
        "confornets_landscape_y": confornets_landscape_point.get("y"),
        "confornets_success_at_1_rate": confornets_evaluation_summary.get("success_at_1_rate"),
        "confornets_reference_count": confornets_evaluation_summary.get("reference_count"),
        "confornets_rmsd_threshold": confornets_evaluation_summary.get("rmsd_threshold"),
    }
    for key, value in confornets_metrics.items():
        _inject_metric(metrics, key, value)

    provenance = design.provenance if isinstance(design.provenance, dict) else {}
    ppiflow = provenance.get("ppiflow") if isinstance(provenance.get("ppiflow"), dict) else {}
    ppiflow_score = (
        ppiflow.get("maturation_score") if isinstance(ppiflow.get("maturation_score"), dict)
        else ppiflow.get("partial_flow_score") if isinstance(ppiflow.get("partial_flow_score"), dict)
        else None
    ) or {}
    ppiflow_filter = ppiflow.get("maturation_filter") if isinstance(ppiflow.get("maturation_filter"), dict) else {}
    ppiflow_anchors = ppiflow.get("anchors") if isinstance(ppiflow.get("anchors"), dict) else {}
    ppiflow_interface = ppiflow.get("interface_score") if isinstance(ppiflow.get("interface_score"), dict) else {}

    ppiflow_sample_index = ppiflow.get("sample_index")
    if ppiflow_sample_index is None and isinstance(design.name, str):
        import re
        sample_match = re.search(r"_ppiflow_sample(\d+)$", design.name, re.IGNORECASE)
        if sample_match:
            try:
                ppiflow_sample_index = int(sample_match.group(1))
            except ValueError:
                ppiflow_sample_index = None

    ppiflow_metrics = {
        "ppiflow_sample_index": ppiflow_sample_index,
        "ppiflow_interface_score_original": ppiflow_score.get("interface_score_original"),
        "ppiflow_interface_score_matured": ppiflow_score.get("interface_score_matured"),
        "ppiflow_selected_interface_score_original": ppiflow_score.get("selected_interface_score_original"),
        "ppiflow_selected_interface_score_matured": ppiflow_score.get("selected_interface_score_matured"),
        "ppiflow_selected_delta_interface_score": ppiflow_score.get("selected_delta_interface_score"),
        "ppiflow_selected_rmsd_backbone": ppiflow_score.get("selected_rmsd_backbone"),
        "ppiflow_nonselected_rmsd_backbone": ppiflow_score.get("nonselected_rmsd_backbone"),
        "ppiflow_sequence_identity": ppiflow_score.get("sequence_identity"),
        "ppiflow_clash_count_ca": ppiflow_score.get("clash_count_ca"),
        "ppiflow_interface_residue_count_original": ppiflow_score.get("interface_residue_count_original"),
        "ppiflow_interface_residue_count_matured": ppiflow_score.get("interface_residue_count_matured"),
        "ppiflow_selected_interface_residue_count_original": ppiflow_score.get("selected_interface_residue_count_original"),
        "ppiflow_selected_interface_residue_count_matured": ppiflow_score.get("selected_interface_residue_count_matured"),
        "ppiflow_filter_threshold": ppiflow_filter.get("threshold"),
        "ppiflow_filter_passed": design.ppiflow_filter_passed if design.ppiflow_filter_passed is not None else ppiflow_filter.get("passed"),
        "ppiflow_anchor_count": ppiflow_anchors.get("anchor_count"),
        "ppiflow_anchor_interface_residue_count": ppiflow_anchors.get("interface_residue_count"),
        "ppiflow_source_interface_score": ppiflow_interface.get("interface_score"),
        "ppiflow_source_interface_residue_count": ppiflow_interface.get("interface_residue_count"),
        "ppiflow_primary_loop_target_contact_delta": design.ppiflow_primary_loop_target_contact_delta if design.ppiflow_primary_loop_target_contact_delta is not None else ppiflow_score.get("primary_loop_target_contact_delta"),
        "ppiflow_primary_loop_target_distance_delta": design.ppiflow_primary_loop_target_distance_delta if design.ppiflow_primary_loop_target_distance_delta is not None else ppiflow_score.get("primary_loop_target_distance_delta"),
        "ppiflow_primary_loop_epitope_contact_delta": design.ppiflow_primary_loop_epitope_contact_delta if design.ppiflow_primary_loop_epitope_contact_delta is not None else ppiflow_score.get("primary_loop_epitope_contact_delta"),
        "ppiflow_primary_loop_epitope_distance_delta": design.ppiflow_primary_loop_epitope_distance_delta if design.ppiflow_primary_loop_epitope_distance_delta is not None else ppiflow_score.get("primary_loop_epitope_distance_delta"),
        "ppiflow_primary_loop_rmsd": design.ppiflow_primary_loop_rmsd if design.ppiflow_primary_loop_rmsd is not None else ppiflow_score.get("primary_loop_rmsd"),
        "ppiflow_objective_score": design.ppiflow_objective_score if design.ppiflow_objective_score is not None else ppiflow_score.get("objective_score"),
    }
    for key, value in ppiflow_metrics.items():
        if _review_metric_allowed(design, key):
            _inject_metric(metrics, key, value)

    return metrics


_CONFORNETS_PLOTLY_METADATA: Dict[str, Dict[str, Any]] = {
    "confornets_sample_index": {
        "label": "ConforNets sample index",
        "description": "Zero-based independent generated conformer sample index. This is a sample selector, not a time-resolved simulation frame.",
        "source": "bms_wrapper",
        "semantics": "independent_generated_conformer_sample",
    },
    "confornets_frame_index": {
        "label": "ConforNets frame index",
        "description": "Legacy zero-based index carried by upstream/sample manifests; equivalent to sample index for current BMS ConforNets outputs.",
        "source": "bms_wrapper",
        "semantics": "independent_generated_conformer_sample",
    },
    "confornets_bytes": {
        "label": "Conformer file size",
        "description": "Size of the final normalized conformer structure artifact.",
        "unit": "bytes",
        "source": "bms_wrapper",
    },
    "confornets_sample_count": {
        "label": "ConforNets sample count",
        "description": "Number of final ConforNets conformer samples recorded in the final artifact manifest or landscape payload.",
        "source": "bms_wrapper",
    },
    "confornets_training_first_loss": {
        "label": "ConforNets first training loss",
        "description": "First parsed loss value from ConforNets training_loss.csv.",
        "source": "upstream_confornets",
        "higher_is_better": False,
    },
    "confornets_training_final_loss": {
        "label": "ConforNets final training loss",
        "description": "Final parsed loss value from ConforNets training_loss.csv.",
        "source": "upstream_confornets",
        "higher_is_better": False,
    },
    "confornets_training_min_loss": {
        "label": "ConforNets minimum training loss",
        "description": "Minimum parsed loss value from ConforNets training_loss.csv.",
        "source": "upstream_confornets",
        "higher_is_better": False,
    },
    "confornets_training_max_loss": {
        "label": "ConforNets maximum training loss",
        "description": "Maximum parsed loss value from ConforNets training_loss.csv.",
        "source": "upstream_confornets",
        "higher_is_better": False,
    },
    "confornets_training_step_count": {
        "label": "ConforNets training-loss rows",
        "description": "Number of parsed rows in ConforNets training_loss.csv.",
        "source": "bms_wrapper",
    },
    "confornets_training_first_step": {
        "label": "ConforNets first training step",
        "description": "First parsed step/iteration/epoch in ConforNets training_loss.csv.",
        "source": "upstream_confornets",
    },
    "confornets_training_last_step": {
        "label": "ConforNets last training step",
        "description": "Last parsed step/iteration/epoch in ConforNets training_loss.csv.",
        "source": "upstream_confornets",
    },
    "confornets_confidence_plddt": {
        "label": "ConforNets scalar pLDDT",
        "description": "Scalar pLDDT reported by ConforNets/OpenFold3 confidence evaluation for this sample. It is not a per-residue tensor unless a full confidence tensor artifact is present.",
        "source": "upstream_confornets",
        "semantics": "sample_scalar_confidence",
        "higher_is_better": True,
    },
    "confornets_confidence_gpde": {
        "label": "ConforNets gPDE",
        "description": "Global predicted distance error reported by ConforNets/OpenFold3 confidence evaluation for this sample.",
        "source": "upstream_confornets",
        "semantics": "sample_scalar_error",
        "higher_is_better": False,
    },
    "confornets_confidence_ptm": {
        "label": "ConforNets pTM",
        "description": "Predicted TM-score reported by ConforNets/OpenFold3 confidence evaluation for this sample.",
        "source": "upstream_confornets",
        "semantics": "sample_scalar_confidence",
        "higher_is_better": True,
    },
    "confornets_confidence_iptm": {
        "label": "ConforNets iPTM",
        "description": "Interface pTM if produced by the confidence path. For current monomer-only ConforNets this is usually absent.",
        "source": "upstream_confornets",
        "semantics": "sample_scalar_confidence",
        "higher_is_better": True,
    },
    "confornets_min_reference_rmsd": {
        "label": "Nearest staged-reference Cα RMSD",
        "description": "Minimum Cα RMSD after proper-rotation Kabsch alignment, using exact authoritative chain/residue/atom identity correspondence between this generated sample and each staged reference. Only meaningful when references were supplied and evaluation was enabled.",
        "unit": "Å",
        "source": "bms_wrapper",
        "semantics": "reference_conditioned_evaluation",
        "higher_is_better": False,
    },
    "confornets_reference_success_at_1": {
        "label": "Reference success@1",
        "description": "Whether this sample met the configured RMSD threshold to its nearest staged reference.",
        "source": "bms_wrapper",
        "semantics": "reference_conditioned_evaluation",
        "higher_is_better": True,
    },
    "confornets_pairwise_min_rmsd": {
        "label": "Post-hoc pairwise minimum RMSD",
        "description": "Minimum post-hoc pairwise Cα RMSD from this sample to other generated samples; not a thermodynamic trajectory statistic.",
        "unit": "Å",
        "source": "bms_wrapper",
        "semantics": "post_hoc_sample_space_diversity",
    },
    "confornets_pairwise_mean_rmsd": {
        "label": "Post-hoc pairwise sample RMSD",
        "description": "Mean post-hoc pairwise Cα RMSD from this sample to other generated samples; not a thermodynamic trajectory statistic.",
        "unit": "Å",
        "source": "bms_wrapper",
        "semantics": "post_hoc_sample_space_diversity",
    },
    "confornets_pairwise_max_rmsd": {
        "label": "Post-hoc pairwise maximum RMSD",
        "description": "Maximum post-hoc pairwise Cα RMSD from this sample to other generated samples; not a thermodynamic trajectory statistic.",
        "unit": "Å",
        "source": "bms_wrapper",
        "semantics": "post_hoc_sample_space_diversity",
    },
    "confornets_landscape_x": {
        "label": "ConforNets landscape X",
        "description": "Post-hoc 2D sample-landscape coordinate derived by classical metric MDS from exact-identity Cα Kabsch RMSD in the BMS wrapper. This is not calibrated thermodynamics.",
        "source": "bms_wrapper",
        "semantics": "post_hoc_sample_space_embedding",
    },
    "confornets_landscape_y": {
        "label": "ConforNets landscape Y",
        "description": "Post-hoc 2D sample-landscape coordinate derived by classical metric MDS from exact-identity Cα Kabsch RMSD in the BMS wrapper. This is not calibrated thermodynamics.",
        "source": "bms_wrapper",
        "semantics": "post_hoc_sample_space_embedding",
    },
    "confornets_success_at_1_rate": {
        "label": "ConforNets success@1 rate",
        "description": "Aggregate fraction of samples meeting the configured staged-reference RMSD threshold.",
        "source": "bms_wrapper",
        "semantics": "reference_conditioned_evaluation_summary",
        "higher_is_better": True,
    },
    "confornets_reference_count": {
        "label": "Staged reference count",
        "description": "Number of reference structures used for ConforNets reference RMSD evaluation.",
        "source": "bms_wrapper",
        "semantics": "reference_conditioned_evaluation_summary",
    },
    "confornets_rmsd_threshold": {
        "label": "Reference RMSD threshold",
        "description": "Configured Cα RMSD threshold used for success@1 reporting.",
        "unit": "Å",
        "source": "bms_wrapper",
        "semantics": "reference_conditioned_evaluation_summary",
    },
}


_BASE_PLOTLY_METADATA: Dict[str, Dict[str, Any]] = {
    "plddt_overall": {"label": "pLDDT", "description": "Overall predicted local distance difference test score.", "higher_is_better": True},
    "pae_overall": {"label": "PAE", "description": "Overall predicted aligned error.", "unit": "Å", "higher_is_better": False},
    "pae_interaction": {"label": "Interaction PAE", "description": "Predicted aligned error across the modeled interface.", "unit": "Å", "higher_is_better": False},
    "ptm": {"label": "pTM", "description": "Predicted TM-score.", "higher_is_better": True},
    "iptm": {"label": "iPTM", "description": "Predicted interface TM-score.", "higher_is_better": True},
    "conf_score": {"label": "Confidence score", "description": "Model-native confidence score when available.", "higher_is_better": True},
    "rmsd_overall": {"label": "RMSD", "description": "Overall root-mean-square deviation.", "unit": "Å", "higher_is_better": False},
    "rog": {"label": "Radius of gyration", "description": "Structure radius of gyration.", "unit": "Å"},
    "ipsae": {"label": "ipSAE", "description": "Interface predicted aligned error score.", "higher_is_better": True},
    "ipsae_min": {"label": "ipSAE (min)", "description": "Minimum directional interface predicted aligned error score.", "higher_is_better": True},
    "pdockq": {"label": "pDockQ", "description": "Predicted DockQ interface quality score.", "higher_is_better": True},
    "pdockq2": {"label": "pDockQ2", "description": "PAE-calibrated predicted DockQ v2 interface quality score.", "higher_is_better": True},
    "lis": {"label": "LIS", "description": "Local Interaction Score across predicted interface contacts.", "higher_is_better": True},
    "ranking_score": {"label": "Ranking score", "description": "Model-native composite ranking score.", "higher_is_better": True},
    "buried_sasa": {"label": "Buried SASA", "description": "Interface buried solvent-accessible surface area.", "unit": "Å²", "higher_is_better": True},
    "interface_ddg": {"label": "Interface ΔΔG", "description": "Predicted interface binding free-energy change.", "unit": "REU", "higher_is_better": False},
}


def _fallback_plotly_metric_label(key: str) -> str:
    label = key
    for suffix, rendered in (("_mean", " (mean)"), ("_min", " (min)"), ("_max", " (max)"), ("_n", " (n)")):
        if label.endswith(suffix):
            label = f"{label[:-len(suffix)]}{rendered}"
            break
    return " ".join(part.capitalize() for part in label.replace("_", " ").split())


def _build_plotly_metric_metadata(metric_keys: Any) -> Dict[str, Dict[str, Any]]:
    """Return label/source/semantics metadata for available plot-ready metric keys."""
    metadata: Dict[str, Dict[str, Any]] = {}
    for key in sorted(str(metric_key) for metric_key in metric_keys if metric_key):
        configured = _CONFORNETS_PLOTLY_METADATA.get(key) or _BASE_PLOTLY_METADATA.get(key)
        if configured:
            metadata[key] = dict(configured)
            continue
        source = "confidence_metrics" if key.startswith("confornets_") or "_mean" in key or "_min" in key or "_max" in key else "design"
        metadata[key] = {
            "label": _fallback_plotly_metric_label(key),
            "description": f"Numeric design metric '{key}' exposed for exploratory Plotly charting.",
            "source": source,
        }
    return metadata


def _build_plotly_chart_suggestions(metric_keys: Any) -> List[Dict[str, Any]]:
    """Suggest useful Plotly chart presets for the metric keys actually present."""
    keys = {str(metric_key) for metric_key in metric_keys if metric_key}
    suggestions: List[Dict[str, Any]] = []

    def has(*required: str) -> bool:
        return all(key in keys for key in required)

    if has("confornets_min_reference_rmsd", "confornets_confidence_plddt"):
        suggestions.append({
            "id": "confornets_reference_confidence",
            "label": "ConforNets reference RMSD vs confidence",
            "type": "scatter",
            "xAxis": "confornets_min_reference_rmsd",
            "yAxis": "confornets_confidence_plddt",
            "colorBy": "confornets_confidence_gpde" if "confornets_confidence_gpde" in keys else "confornets_sample_index",
            "description": "Compare staged-reference Cα RMSD against ConforNets scalar confidence for generated samples.",
        })
    if has("confornets_landscape_x", "confornets_landscape_y"):
        suggestions.append({
            "id": "confornets_sample_landscape",
            "label": "ConforNets post-hoc sample landscape",
            "type": "scatter",
            "xAxis": "confornets_landscape_x",
            "yAxis": "confornets_landscape_y",
            "colorBy": "confornets_min_reference_rmsd" if "confornets_min_reference_rmsd" in keys else "confornets_sample_index",
            "description": "Plot post-hoc RMSD/MDS sample-space coordinates. This is an exploratory embedding, not a thermodynamic trajectory.",
        })
    if has("confornets_sample_index", "confornets_training_final_loss"):
        suggestions.append({
            "id": "confornets_sample_training_loss",
            "label": "ConforNets sample index vs final loss",
            "type": "scatter",
            "xAxis": "confornets_sample_index",
            "yAxis": "confornets_training_final_loss",
            "colorBy": "confornets_confidence_plddt" if "confornets_confidence_plddt" in keys else None,
            "description": "Check whether final loss varies across generated sample rows for the ingested ConforNets run.",
        })
    return suggestions


def _normalize_chain_scalar_map(raw: Any) -> Dict[str, float]:
    """Normalize dict/list chain scalar maps (e.g. chains_ptm) into string-keyed dicts."""
    normalized: Dict[str, float] = {}
    if isinstance(raw, list):
        for idx, value in enumerate(raw):
            try:
                val = float(value)
                if math.isfinite(val):
                    normalized[str(idx)] = val
            except (TypeError, ValueError):
                continue
        return normalized
    if isinstance(raw, dict):
        for key, value in raw.items():
            try:
                val = float(value)
                if math.isfinite(val):
                    normalized[str(key)] = val
            except (TypeError, ValueError):
                continue
    return normalized


def _normalize_chain_matrix(raw: Any) -> Dict[str, Dict[str, float]]:
    """Normalize dict/list chain matrices into nested string-keyed dicts."""
    normalized: Dict[str, Dict[str, float]] = {}

    if isinstance(raw, list):
        for row_idx, row in enumerate(raw):
            if not isinstance(row, list):
                continue
            row_key = str(row_idx)
            normalized[row_key] = {}
            for col_idx, value in enumerate(row):
                try:
                    val = float(value)
                    if math.isfinite(val):
                        normalized[row_key][str(col_idx)] = val
                except (TypeError, ValueError):
                    continue
        return normalized

    if isinstance(raw, dict):
        for row_key, row in raw.items():
            row_dict: Dict[str, float] = {}
            if isinstance(row, dict):
                for col_key, value in row.items():
                    try:
                        val = float(value)
                        if math.isfinite(val):
                            row_dict[str(col_key)] = val
                    except (TypeError, ValueError):
                        continue
            elif isinstance(row, list):
                for col_idx, value in enumerate(row):
                    try:
                        val = float(value)
                        if math.isfinite(val):
                            row_dict[str(col_idx)] = val
                    except (TypeError, ValueError):
                        continue
            normalized[str(row_key)] = row_dict
    return normalized


def _chain_label(chain_idx: str) -> str:
    """Render numeric chain indices as A/B/C labels for readability."""
    if chain_idx.isdigit():
        idx = int(chain_idx)
        if 0 <= idx < 26:
            return f"Chain {chr(65 + idx)}"
    return f"Chain {chain_idx}"


def _round_nullable(value: Optional[float], digits: int) -> Optional[float]:
    if value is None:
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric):
        return None
    return round(numeric, digits)


def _numeric_record_value(record: Optional[Dict[str, Any]], *keys: str) -> Optional[float]:
    if not isinstance(record, dict):
        return None
    for key in keys:
        value = record.get(key)
        if isinstance(value, (int, float)):
            numeric = float(value)
            if math.isfinite(numeric):
                return numeric
    return None


def _text_record_value(record: Optional[Dict[str, Any]], *keys: str) -> Optional[str]:
    if not isinstance(record, dict):
        return None
    for key in keys:
        value = record.get(key)
        if isinstance(value, str):
            text = value.strip()
            if text:
                return text
    return None


def _normalize_stage_token(value: Any) -> Optional[str]:
    text = str(value or "").strip().lower()
    return text or None


def _infer_design_result_set(
    *,
    stage_family: Any,
    stage_mode: Any,
    artifact_class: Any,
    ppiflow_filter_passed: Any,
    passed_screen: Any,
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Return durable selector metadata for model-call result layers.

    Derived from stage/artifact/pass fields instead of filenames so old rows can
    be backfilled in API responses before every row has been reingested.
    """
    family = _normalize_stage_token(stage_family)
    mode = _normalize_stage_token(stage_mode)
    raw_artifact = _normalize_stage_token(artifact_class)
    if raw_artifact == "validated_binder_complex" or family == "binder_design":
        return "validated_binder_complex", "binder_candidates", "Binder candidates"
    normalized_artifact = normalize_antibody_artifact_class(artifact_class)
    if normalized_artifact is None:
        normalized_artifact = normalize_antibody_artifact_class(
            infer_antibody_artifact_class_from_stage(family, mode)
        )

    if family == "rfantibody" or normalized_artifact == "backbone_complex":
        return normalized_artifact, "rfantibody_backbones", "RFA/backbone"

    if family == "boltzgen":
        return normalized_artifact, "de_novo_backbones", "De-novo backbones"

    if family in {"fampnn", "proteinmpnn", "antifold", "caliby"}:
        return normalized_artifact, "sequence_designs", "Sequence designs"

    if family == "ppiflow" or (mode and ("ppiflow" in mode or "maturation" in mode)):
        passed = ppiflow_filter_passed
        if passed is None:
            passed = passed_screen
        if passed is True:
            return normalized_artifact, "ppiflow_passed", "PPIFlow passed"
        if passed is False:
            return normalized_artifact, "ppiflow_rejected", "PPIFlow rejected"
        return normalized_artifact, "ppiflow_candidates", "PPIFlow candidates"

    if normalized_artifact == "sequence_designed_complex":
        return normalized_artifact, "sequence_designs", "Sequence designs"
    if normalized_artifact == "validated_complex":
        return normalized_artifact, "validated", "Validated"
    if normalized_artifact == "post_validation_refined_complex":
        return normalized_artifact, "post_validation_refined", "Post-validation refined"

    return normalized_artifact, None, None


def _fampnn_payload_records(design: Design) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    try:
        state = sa_inspect(design)
        unloaded = set(state.unloaded)
    except NoInspectionAvailable:
        unloaded = set()
    provenance_value = None if "provenance" in unloaded else getattr(design, "provenance", None)
    confidence_value = None if "confidence_metrics" in unloaded else getattr(design, "confidence_metrics", None)
    provenance = provenance_value if isinstance(provenance_value, dict) else {}
    ppiflow = provenance.get("ppiflow") if isinstance(provenance.get("ppiflow"), dict) else {}
    confidence = confidence_value if isinstance(confidence_value, dict) else {}
    for candidate in (provenance.get("fampnn"), ppiflow.get("fampnn"), confidence.get("fampnn")):
        if isinstance(candidate, dict):
            records.append(candidate)
    return records


def _import_payload_records(design: Design) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    try:
        state = sa_inspect(design)
        unloaded = set(state.unloaded)
    except NoInspectionAvailable:
        unloaded = set()
    provenance_value = None if "provenance" in unloaded else getattr(design, "provenance", None)
    confidence_value = None if "confidence_metrics" in unloaded else getattr(design, "confidence_metrics", None)
    artifact_class_value = None if "artifact_class" in unloaded else getattr(design, "artifact_class", None)
    stage_mode_value = None if "stage_mode" in unloaded else getattr(design, "stage_mode", None)

    provenance = provenance_value if isinstance(provenance_value, dict) else {}
    confidence = confidence_value if isinstance(confidence_value, dict) else {}
    artifact_class = str(artifact_class_value or "").strip().lower()
    stage_mode = str(stage_mode_value or "").strip().lower()
    imported_hint = artifact_class.startswith("imported") or "import" in stage_mode or bool(provenance.get("import_source"))

    if provenance and (
        imported_hint
        or provenance.get("sequence")
        or provenance.get("length_aa")
        or provenance.get("binder_sequence")
        or provenance.get("binder_length")
    ):
        records.append(provenance)

    for value in confidence.values():
        if not isinstance(value, dict):
            continue
        if any(key in value for key in ("sequence", "length_aa", "binder_sequence", "binder_length", "raw_evaluations")):
            records.append(value)

    return records


def _normalize_import_source_value(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    aliases = {
        "external_import": "external",
        "external-import": "external",
        "competition_import": "competition",
        "competition-import": "competition",
    }
    return aliases.get(text, text)


def _format_import_source_label(value: Optional[str]) -> Optional[str]:
    if not value or value == "external":
        return None
    labels = {
        "competition": "Competition",
        "dataset": "Dataset",
    }
    return labels.get(value, value.replace("_", " ").replace("-", " ").title())


def _format_import_method_label(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    labels = {
        "boltz2": "Boltz2",
        "esmfold": "ESMFold",
    }
    return labels.get(value, value.replace("_", " ").replace("-", " ").title())


def _iter_import_metric_names(design: Design) -> List[str]:
    metric_names: List[str] = []
    try:
        state = sa_inspect(design)
        unloaded = set(state.unloaded)
    except NoInspectionAvailable:
        unloaded = set()

    confidence_value = None if "confidence_metrics" in unloaded else getattr(design, "confidence_metrics", None)
    confidence = confidence_value if isinstance(confidence_value, dict) else {}
    for key in confidence.keys():
        key_text = str(key or "").strip().lower()
        if key_text:
            metric_names.append(key_text)

    from services.storage_blobs import hydrate_if_blob_ref
    for record in _import_payload_records(design):
        raw_evaluations = hydrate_if_blob_ref(record.get("raw_evaluations"))
        if isinstance(raw_evaluations, list):
            for evaluation in raw_evaluations:
                if not isinstance(evaluation, dict):
                    continue
                metric_name = str(evaluation.get("metric") or "").strip().lower()
                if metric_name:
                    metric_names.append(metric_name)

        for key in record.keys():
            key_text = str(key or "").strip().lower()
            if key_text:
                metric_names.append(key_text)

    return metric_names


def _has_boltz2_import_metrics(design: Design) -> bool:
    for field_name in (
        "ptm",
        "iptm",
        "ipsae",
        "complex_iplddt",
        "complex_ipde",
        "protein_iptm",
        "ligand_iptm",
    ):
        value = getattr(design, field_name, None)
        if isinstance(value, (int, float)) and math.isfinite(float(value)):
            return True

    return any(metric_name.startswith("boltz2_") for metric_name in _iter_import_metric_names(design))


def _compute_import_metadata(design: Design) -> Dict[str, Any]:
    try:
        state = sa_inspect(design)
        unloaded = set(state.unloaded)
    except NoInspectionAvailable:
        unloaded = set()

    provenance_value = None if "provenance" in unloaded else getattr(design, "provenance", None)
    confidence_value = None if "confidence_metrics" in unloaded else getattr(design, "confidence_metrics", None)
    artifact_class_value = None if "artifact_class" in unloaded else getattr(design, "artifact_class", None)
    stage_mode_value = None if "stage_mode" in unloaded else getattr(design, "stage_mode", None)

    provenance = provenance_value if isinstance(provenance_value, dict) else {}
    confidence = confidence_value if isinstance(confidence_value, dict) else {}
    artifact_class = str(artifact_class_value or "").strip().lower()
    stage_mode = str(stage_mode_value or "").strip().lower()

    import_source = _normalize_import_source_value(provenance.get("import_source"))
    if import_source is None:
        import_source = _normalize_import_source_value(confidence.get("import_source"))

    is_imported = bool(import_source) or "import" in stage_mode or artifact_class.startswith("imported")
    if not is_imported:
        return {
            "is_imported": False,
            "import_source": None,
            "import_method": None,
            "import_label": None,
        }

    import_source = import_source or "external"
    import_metric_names = _iter_import_metric_names(design)
    import_method: Optional[str] = None
    if _has_boltz2_import_metrics(design):
        import_method = "boltz2"
    elif any(metric_name.startswith("esmfold_") for metric_name in import_metric_names):
        import_method = "esmfold"

    source_label = _format_import_source_label(import_source)
    method_label = _format_import_method_label(import_method)
    label_parts = [part for part in (source_label, method_label) if part]
    import_label = f"Imported • {' • '.join(label_parts)}" if label_parts else "Imported"

    return {
        "is_imported": True,
        "import_source": import_source,
        "import_method": import_method,
        "import_label": import_label,
    }


def _sequence_text_length(sequence: Optional[str]) -> Optional[int]:
    if not isinstance(sequence, str):
        return None
    parts = ["".join(segment.split()) for segment in sequence.split("|")]
    lengths = [len(part) for part in parts if part]
    return sum(lengths) if lengths else None


def _compute_fampnn_response_metrics(
    design: Design,
    *,
    include_structure_fallback: bool = False,
) -> Dict[str, Optional[float]]:
    payload_records = _fampnn_payload_records(design)
    avg_psce = _round_nullable(
        design.fampnn_psce if design.fampnn_psce is not None else next(
            (
                value
                for value in (
                    _numeric_record_value(record, "fampnn_avg_psce", "avg_psce")
                    for record in payload_records
                )
                if value is not None
            ),
            None,
        ),
        3,
    )
    max_psce = _round_nullable(
        next(
            (
                value
                for value in (
                    _numeric_record_value(record, "fampnn_max_residue_psce", "max_residue_psce")
                    for record in payload_records
                )
                if value is not None
            ),
            None,
        ),
        3,
    )
    min_psce = _round_nullable(
        next(
            (
                value
                for value in (
                    _numeric_record_value(record, "fampnn_min_residue_psce", "min_residue_psce")
                    for record in payload_records
                )
                if value is not None
            ),
            None,
        ),
        3,
    )

    if include_structure_fallback and (avg_psce is None or max_psce is None or min_psce is None):
        # Readback may complete a known policy, never reinterpret an old scalar.
        from services.structure_utils import fampnn_psce_authority, resolve_fampnn_psce_policy
        policy = resolve_fampnn_psce_policy(design, {})
        if policy is not None and design.pdb_path:
            try:
                summary = fampnn_psce_authority().compute_psce_profile(
                    resolve_runtime_data_path(design.pdb_path), policy)["summary"]
            except (ValueError, OSError):
                summary = {}
            if avg_psce is None:
                avg_psce = _round_nullable(summary.get("avg_psce"), 3)
            if max_psce is None:
                max_psce = _round_nullable(summary.get("max_psce"), 3)
            if min_psce is None:
                min_psce = _round_nullable(summary.get("min_psce"), 3)

    return {
        "fampnn_psce": avg_psce,
        "fampnn_max_residue_psce": max_psce,
        "fampnn_min_residue_psce": min_psce,
    }


def _compute_binder_sequence_response_value(design: Design) -> Optional[str]:
    persisted = getattr(design, "binder_sequence", None)
    if isinstance(persisted, str) and persisted.strip():
        return persisted.strip()

    # Binder identity must be explicit. Generic input `sequence` fields and
    # single-chain structure guesses are lineage/input data, not binder roles.
    for record in _fampnn_payload_records(design):
        binder_sequence = _text_record_value(record, "binder_sequence")
        if binder_sequence:
            return binder_sequence

    for record in _import_payload_records(design):
        binder_sequence = _text_record_value(record, "binder_sequence")
        if binder_sequence:
            return binder_sequence
    return None


def _compute_binder_length_response_value(
    design: Design,
    *,
    binder_sequence: Optional[str] = None,
) -> Optional[int]:
    binder_length = getattr(design, "binder_length", None)
    if isinstance(binder_length, int) and binder_length > 0:
        return binder_length

    if isinstance(binder_length, float) and math.isfinite(binder_length):
        rounded_length = int(round(binder_length))
        if rounded_length > 0:
            return rounded_length

    for record in _fampnn_payload_records(design):
        payload_length = _numeric_record_value(record, "binder_length")
        if payload_length is not None:
            rounded_length = int(round(payload_length))
            if rounded_length > 0:
                return rounded_length

    for record in _import_payload_records(design):
        payload_length = _numeric_record_value(record, "binder_length")
        if payload_length is not None:
            rounded_length = int(round(payload_length))
            if rounded_length > 0:
                return rounded_length

    return _sequence_text_length(binder_sequence)


def _design_summary_sort_key(design: Design) -> tuple:
    return (
        -(design.plddt_overall if design.plddt_overall is not None else float("-inf")),
        -(design.epitope_contact_count if design.epitope_contact_count is not None else float("-inf")),
        design.epitope_min_distance if design.epitope_min_distance is not None else float("inf"),
        design.created_at,
    )


def _safe_allowed_relative(path_str: Optional[str]) -> Optional[str]:
    if not path_str:
        return None
    try:
        return to_allowed_relative(Path(path_str))
    except Exception:
        return None


def _canonical_artifact_relpath(path_str: Optional[str]) -> Optional[str]:
    if not path_str:
        return None
    candidate = Path(path_str)
    if candidate.is_absolute() or len(candidate.parts) != 1 or candidate.name != path_str:
        return None
    return candidate.as_posix()


def _design_to_response(
    design: Design,
    *,
    include_fampnn_structure_fallback: bool = False,
    job: Optional[Job] = None,
    scalar_only: bool = False,
    normalized_metrics: Optional[Dict[str, Dict[str, Any]]] = None,
) -> DesignResponse:
    state = sa_inspect(design)
    unloaded = set(state.unloaded)
    data: Dict[str, Any] = {}
    for field_name in DesignResponse.model_fields.keys():
        if field_name in {"core_protein_scientific_contract", "scientific_structure_document"}:
            data[field_name] = None  # Only the Job/registered-producer adapter may publish authority.
            continue
        if field_name == "frustration_csv_relpath":
            continue
        if field_name in unloaded:
            data[field_name] = None
            continue
        data[field_name] = getattr(design, field_name, None)
    data["is_favorite"] = bool(data.get("is_favorite"))
    # These are internal review-manifest inputs rather than public top-level
    # response fields. List queries load them explicitly; preserve them here so
    # fail-closed readiness is rebuilt from real persisted artifacts.
    for field_name in ("aligned_error_path", "aligned_error_format", "aligned_error_key"):
        data[field_name] = None if field_name in unloaded else getattr(design, field_name, None)
    data["frustration_csv_relpath"] = None if "frustration_csv_path" in unloaded else _safe_allowed_relative(design.frustration_csv_path)
    fampnn_metrics = _compute_fampnn_response_metrics(
        design,
        include_structure_fallback=(include_fampnn_structure_fallback and
            not (job and job.model_id in ("boltz", "boltz2", "boltz_cp_experimental"))),
    )
    data.update(fampnn_metrics)
    provenance = design.provenance if isinstance(design.provenance, dict) else {}
    ppiflow = provenance.get("ppiflow") if isinstance(provenance.get("ppiflow"), dict) else {}
    ppiflow_score = (
        ppiflow.get("maturation_score") if isinstance(ppiflow.get("maturation_score"), dict)
        else ppiflow.get("partial_flow_score") if isinstance(ppiflow.get("partial_flow_score"), dict)
        else None
    ) or {}
    ppiflow_filter = ppiflow.get("maturation_filter") if isinstance(ppiflow.get("maturation_filter"), dict) else {}
    fallback_fields = {
        "ppiflow_primary_loop": ppiflow_score.get("primary_loop"),
        "ppiflow_primary_loop_rmsd": ppiflow_score.get("primary_loop_rmsd"),
        "ppiflow_primary_loop_target_contact_delta": ppiflow_score.get("primary_loop_target_contact_delta"),
        "ppiflow_primary_loop_target_distance_delta": ppiflow_score.get("primary_loop_target_distance_delta"),
        "ppiflow_primary_loop_epitope_contact_delta": ppiflow_score.get("primary_loop_epitope_contact_delta"),
        "ppiflow_primary_loop_epitope_distance_delta": ppiflow_score.get("primary_loop_epitope_distance_delta"),
        "ppiflow_objective_mode": ppiflow_score.get("objective_mode"),
        "ppiflow_objective_score": ppiflow_score.get("objective_score"),
        "ppiflow_filter_passed": ppiflow_filter.get("passed"),
        "ppiflow_filter_reason": ppiflow_filter.get("filter_reason"),
        "ppiflow_loop_metrics": ppiflow_score.get("loop_metrics"),
        "rosetta_interface_score": ppiflow_score.get("rosetta_interface_score"),
        "rosetta_interface_dg": ppiflow_score.get("rosetta_interface_dg"),
        "rosetta_interface_dsasa": ppiflow_score.get("rosetta_interface_dsasa"),
        "rosetta_interface_packstat": ppiflow_score.get("rosetta_interface_packstat"),
        "rosetta_interface_shape_complementarity": ppiflow_score.get("rosetta_interface_shape_complementarity"),
        "rosetta_interface_hbond_count": ppiflow_score.get("rosetta_interface_hbond_count"),
        "rosetta_interface_id": ppiflow_score.get("rosetta_interface_id"),
        "rosetta_interface_score_unit": ppiflow_score.get("rosetta_interface_score_unit"),
        "rosetta_interface_score_direction": ppiflow_score.get("rosetta_interface_score_direction"),
        "rosetta_interface_analyzer_used": ppiflow_score.get("rosetta_interface_analyzer_used"),
        "rosetta_interface_warning": ppiflow_score.get("rosetta_interface_warning"),
    }
    for field_name, fallback_value in fallback_fields.items():
        if data.get(field_name) in (None, "", [], {}, ()):
            data[field_name] = fallback_value
    artifact_class, result_set, result_set_label = _infer_design_result_set(
        stage_family=data.get("stage_family"),
        stage_mode=data.get("stage_mode"),
        artifact_class=data.get("artifact_class"),
        ppiflow_filter_passed=data.get("ppiflow_filter_passed"),
        passed_screen=data.get("passed_screen"),
    )
    if not data.get("artifact_class") and artifact_class:
        data["artifact_class"] = artifact_class
    if artifact_class and data.get("artifact_schema_version") is None:
        data["artifact_schema_version"] = 1
    data["result_set"] = result_set
    data["result_set_label"] = result_set_label
    legacy_contract_result_set = (
        result_set
        if result_set in {"ppiflow_candidates", "ppiflow_passed", "ppiflow_rejected"}
        else None
    )
    contract = resolve_result_contract(
        review_profile_id=data.get("review_profile_id"),
        result_set=legacy_contract_result_set,
    )
    data["analysis_contract_id"] = contract.analysis_contract_id
    if contract.analysis_contract_id:
        data["review_profile_id"] = contract.analysis_contract_id
        data["review_contract_version"] = data.get("review_contract_version") or contract.schema_version
        data["review_contract_source"] = data.get("review_contract_source") or contract.contract_source
    else:
        data["review_profile_id"] = "unsupported_legacy"
        data["review_contract_version"] = data.get("review_contract_version") or REVIEW_CONTRACT_VERSION
        data["review_contract_source"] = "unsupported_legacy"
    data["supported_analyzers"] = contract.supported_analyzers
    data["viewer_capabilities"] = contract.viewer_capabilities
    data["required_fields"] = contract.required_fields
    data["required_artifacts"] = contract.required_artifacts
    data["result_contract_schema_version"] = contract.schema_version
    data["result_contract_source"] = contract.contract_source

    # List queries intentionally project a bounded column set. Rebuild readiness
    # from already-loaded response values so this synchronous serializer never
    # triggers async SQLAlchemy lazy IO.
    artifact_manifest: Dict[str, Any] = build_review_artifact_manifest(SimpleNamespace(**data))
    roles_value = artifact_manifest.get("roles")
    roles: Dict[str, Any] = dict(roles_value) if isinstance(roles_value, dict) else {}
    if not contract.analysis_contract_id:
        roles = {"has_binder": False}
        data["review_role_map"] = {}
        artifact_manifest = {**artifact_manifest, "roles": roles}
    elif contract.analysis_contract_id in {"antibody_backbone_v1", "ppiflow_maturation_v1"}:
        roles = {**roles, "has_binder": True}
        artifact_manifest = {**artifact_manifest, "roles": roles}
    data["review_artifact_manifest"] = artifact_manifest

    binder_applicable = (
        "antibody_backbone_metrics" in contract.viewer_capabilities
        and roles.get("has_binder") is True
    )
    if binder_applicable:
        binder_sequence = _compute_binder_sequence_response_value(design)
        data["binder_sequence"] = binder_sequence
        data["binder_length"] = _compute_binder_length_response_value(
            design,
            binder_sequence=binder_sequence,
        )
    else:
        data["binder_sequence"] = None
        data["binder_length"] = None

    capabilities = set(contract.viewer_capabilities)
    if job is not None and job.model_id in ('boltz', 'boltz2', 'boltz_cp_experimental',
                                            'protenix', 'opendde', 'esmfold2', 'biohub_esmfold2'):
        # A prediction is not a FAMPNN coordinate product. Preserve persisted
        # upstream sequence/mutation evidence; a missing sidecar says nothing
        # about its validity. Filename matches cannot establish producer identity.
        confidence = dict(data.get('confidence_metrics') or {})
        provenance = dict(data.get('provenance') or {})
        for container in (confidence, provenance):
            payload = container.get('fampnn')
            if isinstance(payload, dict) and payload.get('producer_model_id') != 'fampnn':
                # Historical ingestion synthesized PSCE from prediction B factors.
                # Remove only that unsupported score, not other upstream evidence.
                container['fampnn'] = {k: v for k, v in payload.items()
                    if 'psce' not in k.lower()}
        for key in ('fampnn_psce', 'fampnn_max_residue_psce', 'fampnn_min_residue_psce'):
            data[key] = None
        if provenance.get('source') == 'fampnn':
            provenance['source'] = job.model_id
        data['confidence_metrics'], data['provenance'] = confidence, provenance
    if not scalar_only and job is not None and job.model_id == 'boltz_cp_experimental':
        from services.boltz_scientific_consumer import retained_cp_snapshot
        try:
            retained = retained_cp_snapshot(design, job, roles=('structure',))
            data['scientific_structure_document'] = dict(documentId='primary', candidateId=design.id,
                contentSha256=retained['artifacts']['structure']['sha256'], sourceKind='mmcif')
            data['native_sample'] = retained['producer']
        except (ValueError, TypeError, KeyError, OSError):
            pass

    def clear_review_fields(*, prefixes: tuple[str, ...] = (), names: tuple[str, ...] = ()) -> None:
        for field_name in tuple(data):
            if field_name in names or any(field_name.startswith(prefix) for prefix in prefixes):
                data[field_name] = None

    if "complex_interface_metrics" not in capabilities:
        # Native interchain confidence (iptm*, ipsae*) has no binder/target-role
        # prerequisite and matches _review_metric_allowed().
        clear_review_fields(
            prefixes=("binder_", "epitope_", "target_"),
            names=(
                "plddt_binder", "plddt_target", "pae_interaction", "rmsd_binder", "rmsd_target",
                "affinity_score",
                "binder_probability", "detected_target_chain",
            ),
        )
    if "antibody_backbone_metrics" not in capabilities:
        clear_review_fields(prefixes=("antibody_", "cdr_", "rfa_"), names=("detected_antibody_chains",))
    if "ppiflow_maturation_metrics" not in capabilities:
        clear_review_fields(prefixes=("maturation_", "ppiflow_", "rosetta_interface_"))
    if "sequence_design_metrics" not in capabilities:
        clear_review_fields(prefixes=("fampnn_",), names=("mpnn_score",))

    # Marked projections are rebuilt from persisted inputs under the owning Job;
    # cached display dictionaries (including historical optimistic availability)
    # are not scientific authority. Never lazy-load Job from this sync function.
    strict_rank = revision_for_job(job) == 1
    if job is not None and job.id != data.get("job_id"):
        raise ValueError("rank projection requires the design's owning Job")
    if strict_rank or not isinstance(data.get("metric_provenance"), dict):
        data["metric_provenance"] = build_design_metric_provenance(data, job=job)
    if strict_rank or not isinstance(data.get("metric_completeness"), dict):
        data["metric_completeness"] = build_design_metric_completeness(data, job=job)
    data.update(_compute_import_metadata(design))
    provenance = dict(data.get("provenance") or {})
    provenance.pop("producer_model_id", None)
    if design.producer_model_id:
        provenance["producer_model_id"] = design.producer_model_id
    data["provenance"] = provenance or None
    if normalized_metrics:
        data["normalized_metrics"] = normalized_metrics
        for _ext_col in EXTENDED_DESIGN_SCALAR_COLUMNS:
            if data.get(_ext_col) is not None:
                continue
            for _ns_vals in normalized_metrics.values():
                if not isinstance(_ns_vals, dict):
                    continue
                _cand = _ns_vals.get(_ext_col)
                if isinstance(_cand, (int, float)) and not isinstance(_cand, bool) and math.isfinite(float(_cand)):
                    data[_ext_col] = float(_cand)
                    break
    else:
        data["normalized_metrics"] = None
    from services.storage_blobs import is_blob_ref

    def _strip_blob_refs(value: Any) -> Any:
        if is_blob_ref(value):
            return None
        if isinstance(value, dict):
            return {k: _strip_blob_refs(v) for k, v in value.items()}
        if isinstance(value, list):
            return [_strip_blob_refs(item) for item in value]
        return value

    if isinstance(data.get("residue_plddt"), dict):
        # Externalized Tier-2 blob ref is served lazily via /{design_id}/residue-metrics
        data["residue_plddt"] = None
    for _json_field in (
        "confidence_metrics",
        "provenance",
        "review_artifact_manifest",
        "review_role_map",
        "chain_metrics",
        "stability_data",
        "pae_matrix",
        "metric_provenance",
        "metric_completeness",
        "developability_flags",
        "frustration_residues",
        "rfa_loop_metrics",
        "rfa_hotspot_metrics",
        "ppiflow_loop_metrics",
    ):
        if data.get(_json_field) is not None:
            data[_json_field] = _strip_blob_refs(data[_json_field])
    return DesignResponse.model_validate(data)


_SOURCE_UUID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_INHERITED_SOURCE_METADATA_FIELDS = (
    "binder_length",
    "binder_sequence",
    "antibody_type",
    "cdr_h1",
    "cdr_h2",
    "cdr_h3",
    "cdr_l1",
    "cdr_l2",
    "cdr_l3",
    "cdr_h1_length",
    "cdr_h2_length",
    "cdr_h3_length",
    "cdr_l1_length",
    "cdr_l2_length",
    "cdr_l3_length",
)


def _source_design_ids_from_child_name(name: Optional[str]) -> List[str]:
    text = str(name or "")
    return [match.group(0) for match in _SOURCE_UUID_PATTERN.finditer(text)]


def _enrich_design_responses_from_sources(responses: List[DesignResponse]) -> None:
    """Backfill child-stage display metadata from source designs in the same response.

    Some older PPIFlow imported rows lost parent_design_id while retaining the
    source design UUID in the child output name. The table should still show
    source-level antibody metadata (binder length/CDR annotation) for those
    children when the source row is included in the same lineage response.
    """
    by_id = {response.id: response for response in responses if response.id}
    by_source_token: Dict[str, DesignResponse] = {}
    for candidate in responses:
        if candidate.result_set in {"ppiflow_candidates", "ppiflow_passed", "ppiflow_rejected"}:
            continue
        for candidate_id in _source_design_ids_from_child_name(candidate.name):
            by_source_token.setdefault(candidate_id, candidate)
    for response in responses:
        if (
            response.result_set not in {"ppiflow_candidates", "ppiflow_passed", "ppiflow_rejected"}
            or response.analysis_contract_id != "ppiflow_maturation_v1"
            or "antibody_backbone_metrics" not in response.viewer_capabilities
        ):
            continue
        source: Optional[DesignResponse] = None
        if response.parent_design_id:
            source = by_id.get(response.parent_design_id)
        if source is None:
            for candidate_id in _source_design_ids_from_child_name(response.name):
                candidate = by_id.get(candidate_id) or by_source_token.get(candidate_id)
                if candidate is not None and candidate is not response:
                    source = candidate
                    break
        if source is None:
            continue
        source_manifest = source.review_artifact_manifest if isinstance(source.review_artifact_manifest, dict) else {}
        source_roles_value = source_manifest.get("roles")
        source_roles = source_roles_value if isinstance(source_roles_value, dict) else {}
        if (
            "antibody_backbone_metrics" not in (source.viewer_capabilities or [])
            or source_roles.get("has_binder") is not True
        ):
            # Source metadata is lineage only unless the source itself declares
            # binder/antibody applicability through its persisted review profile.
            continue
        for field_name in _INHERITED_SOURCE_METADATA_FIELDS:
            current = getattr(response, field_name, None)
            if current not in (None, "", [], {}, ()):  # preserve child-specific metadata when present
                continue
            inherited = getattr(source, field_name, None)
            if inherited in (None, "", [], {}, ()):
                continue
            setattr(response, field_name, inherited)


async def _get_cached_design_analysis_payload(
    session: AsyncSession,
    design: Design,
    analysis_type: str,
    raw_params: Optional[dict[str, Any]] = None,
) -> Any:
    contract_error = await validate_owned_design_analysis_request(design, analysis_type, session)
    if contract_error:
        raise HTTPException(status_code=409, detail=contract_error)
    try:
        run, _definition, _params, _cache_key = await get_matching_design_analysis_run(
            session,
            design,
            analysis_type,
            raw_params=raw_params,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if run is None:
        raise HTTPException(status_code=404, detail=f"{analysis_type} not computed yet")
    if run.status != "completed":
        raise HTTPException(status_code=409, detail=f"{analysis_type} status is {run.status}")

    payload = load_analysis_result(run)
    if payload is None:
        raise HTTPException(status_code=500, detail=f"Cached {analysis_type} payload is unavailable")
    return payload


async def _collect_plotly_metrics(
    job_id: str,
    include_children: bool,
    requested_design_ids: Optional[List[str]],
    limit: int,
    offset: int,
    session: AsyncSession,
) -> PlotlyMetricsResponse:
    job_result = await session.execute(select(Job).where(Job.id == job_id))
    job = job_result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if not include_children:
        await _hydrate_review_job(session, job)

    job_ids = await _resolve_design_query_job_ids(
        session,
        job_id,
        include_children=include_children,
        job=job,
    )

    clean_design_ids = [design_id.strip() for design_id in (requested_design_ids or []) if design_id and design_id.strip()]

    query = (
        select(Design)
        .options(load_only(Design.job_id, *ANALYTICS_LOAD_ONLY_COLUMNS))
        .where(Design.job_id.in_(job_ids))
        .order_by(Design.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    count_query = select(func.count(Design.id)).where(Design.job_id.in_(job_ids))
    if clean_design_ids:
        query = query.where(Design.id.in_(clean_design_ids))
        count_query = count_query.where(Design.id.in_(clean_design_ids))

    result = await session.execute(query)
    designs = result.scalars().all()
    total = (await session.execute(count_query)).scalar() or 0

    owners = await owning_jobs(session, designs)
    points: List[PlotlyMetricPoint] = []
    metric_keys: set[str] = set()
    for design in designs:
        scientific = await persisted_projection(design, session) if native_scalar_owner(owners.get(design.job_id)) else None
        metrics = scientific["metrics"] if scientific else _build_plotly_metrics(design)
        metric_keys.update(metrics.keys())
        points.append(
            PlotlyMetricPoint(
                id=design.id,
                name=design.name,
                **(scientific or {"metrics": metrics}),
            )
        )

    from services.analysis_registry import JOB_CORRELATION_MATRIX_ANALYSIS, JOB_METRIC_SUMMARY_ANALYSIS
    from services.analysis_runs import (
        extract_stats_run,
        get_latest_job_analysis_run_for_scope,
        is_stats_toolkit_unavailable_run,
        load_analysis_result,
    )
    from services.scientific_analytics import (
        MetricState,
        assemble_cohort_from_toolkit,
        metric_state,
        partition_rows,
    )
    from services.stats_toolkit_client import STATS_TOOLKIT_UNAVAILABLE_REASON, StatsToolkitUnavailableError

    _, grouped_cohorts = await partition_rows(designs, owners, session)
    scope_params = {"include_children": include_children, "design_ids": clean_design_ids}

    summary_run, _sdef, _sparams, _skey, summary_stale = await get_latest_job_analysis_run_for_scope(
        session,
        job,
        JOB_METRIC_SUMMARY_ANALYSIS,
        raw_params=scope_params,
    )
    corr_run, _cdef, _cparams, _ckey, corr_stale = await get_latest_job_analysis_run_for_scope(
        session,
        job,
        JOB_CORRELATION_MATRIX_ANALYSIS,
        raw_params=scope_params,
    )

    summary_columns: dict[str, dict] = {}
    stats_status: Optional[str] = "not_computed"
    stats_reason: Optional[str] = None
    stats_run_ref: Optional[Dict[str, Any]] = None
    summary_run_id: Optional[str] = None
    summary_bins: Optional[int] = None
    summary_shared_bins: Optional[bool] = None
    summary_unavailable_reason = "not_computed"
    if summary_run is not None:
        summary_run_id = summary_run.id
        stats_run_ref = extract_stats_run(summary_run)
        sparams_saved = summary_run.params_json or {}
        summary_bins = sparams_saved.get("histogram_bins")
        summary_shared_bins = sparams_saved.get("shared_bins")
        if is_stats_toolkit_unavailable_run(summary_run):
            stats_status = "unavailable"
            stats_reason = STATS_TOOLKIT_UNAVAILABLE_REASON
            summary_unavailable_reason = STATS_TOOLKIT_UNAVAILABLE_REASON
        elif summary_run.status != "completed":
            stats_status = summary_run.status
            summary_unavailable_reason = summary_run.status
        else:
            try:
                s_payload = load_analysis_result(summary_run)
                if isinstance(s_payload, dict) and isinstance(s_payload.get("columns"), dict):
                    summary_columns = s_payload["columns"]
                stats_status = "completed"
            except StatsToolkitUnavailableError:
                stats_status = "unavailable"
                stats_reason = STATS_TOOLKIT_UNAVAILABLE_REASON
                summary_unavailable_reason = STATS_TOOLKIT_UNAVAILABLE_REASON

    corr_lookup: dict[tuple[str, str], MetricState] | None = None
    corr_status: Optional[str] = "not_computed"
    corr_run_id: Optional[str] = None
    corr_stats_run_ref: Optional[Dict[str, Any]] = None
    corr_method: Optional[str] = None
    corr_p_adjust: Optional[str] = None
    if corr_run is not None:
        corr_run_id = corr_run.id
        corr_stats_run_ref = extract_stats_run(corr_run)
        cparams_saved = corr_run.params_json or {}
        corr_method = cparams_saved.get("method")
        corr_p_adjust = cparams_saved.get("p_adjust_method")
        if is_stats_toolkit_unavailable_run(corr_run):
            corr_status = "unavailable"
        elif corr_run.status != "completed":
            corr_status = corr_run.status
        else:
            try:
                c_payload = load_analysis_result(corr_run)
                corr_status = "completed"
                if isinstance(c_payload, dict):
                    corr_lookup = {}
                    for item in (c_payload.get("pairs") or []):
                        if isinstance(item, dict) and item.get("var_a") and item.get("var_b"):
                            stat = item.get("statistic")
                            corr_lookup[(str(item["var_a"]), str(item["var_b"]))] = (
                                metric_state(float(stat))
                                if stat is not None
                                else MetricState(state="unavailable", value=None, reason_code="constant_metric")
                            )
            except StatsToolkitUnavailableError:
                corr_status = "unavailable"

    scientific_cohorts = [
        assemble_cohort_from_toolkit(
            key,
            rows,
            summary_columns=summary_columns,
            correlation_lookup=corr_lookup,
            include_pairs=True,
            unavailable_reason=summary_unavailable_reason,
        )
        for key, rows in sorted(grouped_cohorts.items())
    ]

    sorted_metric_keys = sorted(metric_keys)
    return PlotlyMetricsResponse(
        job_id=job_id,
        metric_keys=sorted_metric_keys,
        points=points,
        scientific_cohorts=scientific_cohorts,
        total=int(total),
        metric_metadata=_build_plotly_metric_metadata(sorted_metric_keys),
        chart_suggestions=_build_plotly_chart_suggestions(sorted_metric_keys),
        analysis_run_id=summary_run_id,
        stats_run=stats_run_ref,
        stats_status=stats_status,
        stale=bool(summary_stale) if stats_status in {"completed", "unavailable"} else False,
        reason=stats_reason,
        histogram_bins=summary_bins,
        shared_bins=summary_shared_bins,
        correlation_run_id=corr_run_id,
        correlation_stats_run=corr_stats_run_ref,
        correlation_status=corr_status,
        correlation_stale=bool(corr_stale) if corr_status in {"completed", "unavailable"} else False,
        correlation_method=corr_method,
        correlation_p_adjust_method=corr_p_adjust,
    )


async def _resolve_design_query_job_ids(
    session: AsyncSession,
    job_id: str,
    include_children: bool,
    job: Optional[Job] = None,
) -> list[str]:
    if not include_children:
        return [job_id]

    # Parent rows are not proof that every child model/candidate is mirrored.
    # Resolve descendants in SQL, not from a capped browser Job list.
    descendants = select(Job.id).where(Job.id == job_id).cte(name="design_lineage", recursive=True)
    descendants = descendants.union(select(Job.id).join(descendants, Job.parent_job_id == descendants.c.id))
    return list((await session.execute(select(descendants.c.id))).scalars())


# --- Endpoints ---


@router.get("/reusable-structures")
async def list_reusable_structures(
    limit: int = Query(24, ge=1, le=50),
    session: AsyncSession = Depends(get_session),
):
    """List a bounded set of completed, existing structure artifacts for reuse."""
    result = await session.execute(
        select(
            Design.id,
            Design.name,
            Design.pdb_path,
            Job.id.label("job_id"),
            Job.name.label("job_name"),
            Job.model_id,
            Job.completed_at,
        )
        .join(Job, Job.id == Design.job_id)
        .where(
            Job.status == "completed",
            Design.pdb_path.is_not(None),
            Design.pdb_path != "",
        )
        .order_by(Job.completed_at.desc().nulls_last(), Design.created_at.desc())
        .limit(limit * 4)
    )
    structures = []
    for row in result.mappings():
        structure_path = resolve_runtime_data_path(str(row["pdb_path"]))
        if not structure_path.is_file():
            continue
        design_id = str(row["id"])
        structures.append({
            "design_id": design_id,
            "design_name": str(row["name"]),
            "job_id": str(row["job_id"]),
            "job_name": str(row["job_name"]),
            "model_id": str(row["model_id"]),
            "completed_at": row["completed_at"],
            "structure_url": f"/api/designs/{design_id}/pdb",
        })
        if len(structures) >= limit:
            break
    return {"structures": structures, "limit": limit}


async def _native_design_list(query, native, output, limit, offset, model_counts, session, scope):
    """Evaluate one resolved population before pagination; reuse its scalar points."""
    import csv
    import json
    import hashlib
    import io
    from fastapi.encoders import jsonable_encoder
    from fastapi.responses import JSONResponse, Response
    from services.scientific_analytics import bulk_scalar_projections

    compact = query.with_only_columns(Design.id, Design.job_id, Design.name, Design.confidence_metrics,
        Design.provenance, Design.pdb_path, Design.json_path, Design.source_stage, Design.producer_model_id)
    from types import SimpleNamespace
    designs = [SimpleNamespace(**row) for row in (await session.execute(compact)).mappings()]
    owners = await owning_jobs(session, designs)
    projections = await bulk_scalar_projections(designs, owners, session)
    for design in designs:
        if design.id not in projections:
            projections[design.id] = projection(design, invalid_reason='missing_native_scalar_authority',
                model_id=getattr(owners.get(design.job_id), 'model_id', None))
    grouped = {}
    for design in designs:
        point = projections.get(design.id)
        if point is not None:
            grouped.setdefault(point['cohort_key'], []).append((design.id, point))
    # Available descriptors describe the population, summaries the matching set.
    cohorts = {key: {'count': len(rows), 'metric_descriptors': rows[0][1]['metric_descriptors']}
               for key, rows in grouped.items()}
    numeric = native.minimum is not None or native.maximum is not None or native.order is not None
    if numeric and not (native.cohort_key and native.metric_id and native.unit):
        raise HTTPException(422, 'Native bounds/order require one cohort, metric and raw unit')
    if native.minimum is not None and native.maximum is not None and native.minimum > native.maximum:
        raise HTTPException(422, 'Minimum exceeds maximum')
    if native.cohort_key in cohorts and native.metric_id:
        descriptor = cohorts[native.cohort_key]['metric_descriptors'].get(native.metric_id)
        if descriptor is None or descriptor.unit != native.unit:
            raise HTTPException(422, 'Native metric/unit does not match the selected cohort')
    matching = []
    for design in designs:
        point = projections.get(design.id)
        if native.cohort_key and (point is None or point['cohort_key'] != native.cohort_key):
            continue
        if native.minimum is not None or native.maximum is not None:
            state = point['metric_states'].get(native.metric_id) if point else None
            if state is None or state.state != 'ok':
                if not native.include_missing:
                    continue
            elif ((native.minimum is not None and state.value < native.minimum)
                  or (native.maximum is not None and state.value > native.maximum)):
                continue
        matching.append(design)
    if native.order:
        def key(design):
            state = projections[design.id]['metric_states'].get(native.metric_id)
            value = state.value if state is not None and state.state == 'ok' else None
            return (value is None, 0 if value is None else value * (-1 if native.order == 'desc' else 1), design.id)
        matching.sort(key=key)
    unread_ids = [id for id, p in projections.items() if p['publication_state'] is not None and p['publication_state'].reason_code == 'scalar_read_failed']
    matched_ids = {d.id for d in matching} - set(unread_ids)
    identity = hashlib.sha256(json.dumps(jsonable_encoder([
        (d.id, projections.get(d.id)) for d in designs]), sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    selection_design_ids = sorted(matched_ids)
    selection_signature = hashlib.sha256(json.dumps(
        {'design_ids': selection_design_ids, 'read_identity': identity},
        sort_keys=True, separators=(',', ':'),
    ).encode()).hexdigest()
    from services.analysis_registry import SELECTION_METRIC_SUMMARY_ANALYSIS
    from services.analysis_runs import extract_stats_run, get_matching_selection_analysis_run
    saved_run, *_ = await get_matching_selection_analysis_run(
        session,
        selection_signature,
        SELECTION_METRIC_SUMMARY_ANALYSIS,
        raw_params={'design_ids': selection_design_ids},
    )
    summary_run = (
        {
            'run_id': saved_run.id,
            'status': saved_run.status,
            'stats_run': extract_stats_run(saved_run),
        }
        if saved_run is not None
        else None
    )
    unresolved_ids = sorted(set(scope.get('design_ids') or []) - {d.id for d in designs})
    scientific = dict(query=native.model_dump(), scope=scope, unresolved_ids=unresolved_ids, population_count=len(designs), evaluated_count=len(projections) - len(unread_ids),
        unread_ids=unread_ids, count_exact=not unread_ids,
        matching_count=len(matching), read_identity=identity, cohorts=cohorts,
        selection_signature=selection_signature, summary_run=summary_run,
        verification='scalar_bytes_and_persisted_document_binding; coordinates_not_rehashed',
        ids=[d.id for d in matching])
    page = matching[offset:offset + limit] if output == 'page' else matching
    scientific['points'] = [dict(id=d.id, name=d.name, **projections[d.id]) for d in page if d.id in projections]
    if output in ('json', 'csv'):
        payload = jsonable_encoder(scientific)
        filename = 'native-results-partial' if unread_ids or unresolved_ids else 'native-results'
        if output == 'json':
            return JSONResponse(payload, headers={'Content-Disposition': f'attachment; filename="{filename}.json"'})
        stream = io.StringIO(newline='')
        writer = csv.writer(stream)
        writer.writerow(['record_type', 'read_identity', 'count_exact', 'query_scope', 'design_id', 'name', 'job_id', 'cohort_key', 'metric', 'raw_value', 'unit', 'scope',
                         'state', 'reason', 'artifact_sha256', 'candidate_id', 'document_id'])
        writer.writerow(['metadata', identity, not unread_ids,
                         json.dumps({'scope': scope, 'native': native.model_dump()}, sort_keys=True),
                         *([''] * 13)])
        for point in payload['points']:
            if not point['metric_states']:
                writer.writerow(['value', identity, not unread_ids, '',
                    point['id'], point['name'], point['source_job_id'], point['cohort_key'], '', '', '', '',
                    'unavailable', (point['publication_state'] or {}).get('reason_code', 'no_native_metrics'), '', '', ''])
            for metric, state in point['metric_states'].items():
                descriptor, source = point['metric_descriptors'][metric], point['metric_sources'][metric] or {}
                writer.writerow(['value', identity, not unread_ids, '', point['id'], point['name'], point['source_job_id'], point['cohort_key'], metric,
                    state['value'], descriptor['unit'], descriptor['scope'], state['state'], state['reason_code'],
                    source.get('artifact_sha256'), source.get('candidate_id'), source.get('document_id')])
        return Response(stream.getvalue(), media_type='text/csv',
                        headers={'Content-Disposition': f'attachment; filename="{filename}.csv"'})
    if output == 'ids':
        scientific['points'] = []
        responses = []
    else:
        hydrated = {d.id: d for d in (await session.execute(select(Design).where(Design.id.in_([d.id for d in page]))
            .options(load_only(*DESIGN_LIST_LOAD_ONLY_COLUMNS, Design.json_path)))).scalars()}
        page = [hydrated[d.id] for d in page if d.id in hydrated]
        responses = await run_in_threadpool(lambda: [
            _design_to_response(d, job=owners.get(d.job_id), scalar_only=True) for d in page])
        for design, response in zip(page, responses):
            if native_scalar_owner(owners.get(design.job_id)):
                response.core_protein_scientific_contract = 1
                # Coordinates remain verified by the selected spatial endpoint.
                artifacts = (design.confidence_metrics or {}).get('core_protein_candidate_artifacts') or {}
                structure = artifacts.get('structure')
                if structure and projections[design.id]['publication_state'] is None:
                    response.scientific_structure_document = ViewerDocument(documentId='primary', candidateId=design.id,
                        contentSha256=structure['sha256'], sourceKind='mmcif' if structure['path'].endswith(('.cif', '.mmcif')) else 'pdb')
        _enrich_design_responses_from_sources(responses)
    return DesignList(designs=responses, total=len(matching), model_counts=model_counts, scientific=scientific)


async def _resolve_core_protein_documents(designs, responses, session, *, owners=None):
    """Contract revision and spatial document for a page of designs.

    One Job read per Job for the revision and one publication verification per
    Job for the documents, rather than both once per design.
    """
    revisions = {}
    if owners:
        for job_id, owner in owners.items():
            revisions[job_id] = revision_for_job(owner)
    missing = [d for d in designs if d.job_id not in revisions]
    if missing:
        from services.analysis_registry import scientific_contract_revisions
        revisions.update(await scientific_contract_revisions(missing, session))
    for design, response in zip(designs, responses):
        response.core_protein_scientific_contract = (revisions.get(design.job_id)
            or (1 if response.native_sample and response.scientific_structure_document else None))
    pending = [(design, response) for design, response in zip(designs, responses)
               if response.core_protein_scientific_contract == 1
               and not response.native_sample]
    if pending:
        from services.core_protein_scientific_contract import scientific_documents
        resolved = await scientific_documents(
            [design for design, _response in pending], session, owners=owners,
        )
        for design, response in pending:
            response.scientific_structure_document = resolved.get(design.id)


@router.get("", response_model=DesignList)
async def list_designs(
    native: Optional[str] = None,
    native_output: Literal["page", "ids", "json", "csv"] = "page",
    job_id: Optional[str] = None,
    model_id: Optional[str] = None,
    include_children: bool = Query(True, description="Include designs from child jobs (for parent jobs)"),
    design_ids: Optional[List[str]] = Query(None, description="Restrict to explicit design ids"),
    q: Optional[str] = Query(None, description="Case-insensitive name search"),
    backbone_id: Optional[int] = Query(None, description="Filter by backbone ID"),
    plddt_min: Optional[float] = Query(None, description="Minimum pLDDT score"),
    pae_max: Optional[float] = Query(None, description="Maximum pAE score"),
    iptm_min: Optional[float] = Query(None, description="Minimum iPTM score"),
    ipsae_min: Optional[float] = Query(None, description="Minimum ipSAE score"),
    epitope_contacts_min: Optional[int] = Query(None, description="Minimum selected-epitope contact count"),
    target_contacts_min: Optional[int] = Query(None, description="Minimum whole-target contact count"),
    epitope_max_dist: Optional[float] = Query(None, description="Maximum nearest CA distance to selected epitope residues"),
    target_max_dist: Optional[float] = Query(None, description="Maximum nearest CA distance to any target residue"),
    binder_length_min: Optional[int] = Query(None, description="Minimum binder length"),
    binder_length_max: Optional[int] = Query(None, description="Maximum binder length"),
    cdr_h1_min: Optional[int] = Query(None, description="Minimum CDR-H1 length"),
    cdr_h1_max: Optional[int] = Query(None, description="Maximum CDR-H1 length"),
    cdr_h2_min: Optional[int] = Query(None, description="Minimum CDR-H2 length"),
    cdr_h2_max: Optional[int] = Query(None, description="Maximum CDR-H2 length"),
    cdr_h3_min: Optional[int] = Query(None, description="Minimum CDR-H3 length"),
    cdr_h3_max: Optional[int] = Query(None, description="Maximum CDR-H3 length"),
    rog_min: Optional[float] = Query(None, description="Minimum radius of gyration"),
    rog_max: Optional[float] = Query(None, description="Maximum radius of gyration"),
    rfd_rog_min: Optional[float] = Query(None, description="Minimum backbone radius of gyration"),
    rfd_rog_max: Optional[float] = Query(None, description="Maximum backbone radius of gyration"),
    favorites_only: bool = Query(False, description="Show only favorites"),
    artifact_group: Optional[str] = Query(None, description="Filter by review artifact group"),
    artifact_class: Optional[str] = Query(None, description="Filter by canonical artifact class"),
    stage_family: Optional[str] = Query(None, description="Filter by producing stage family"),
    source_stage_family: Optional[str] = Query(None, description="Filter by source stage family"),
    sort_by: Optional[str] = Query(None, description="Sort field for table ordering"),
    sort_desc: bool = Query(True, description="Sort descending"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    include_summary: bool = Query(False, description="Include exact aggregates for the complete filtered result set"),
    session: AsyncSession = Depends(get_session)
):
    """
    List designs with optional filtering.
    
    Filters:
    - job_id: Filter by specific job (if include_children=True, also includes child job designs)
    - include_children: When job_id is specified, also fetch designs from child jobs
    - q: Case-insensitive substring match on design name
    - backbone_id: Filter by backbone number
    - plddt_min: Minimum pLDDT threshold
    - pae_max: Maximum pAE threshold
    - iptm_min: Minimum iPTM threshold
    - favorites_only: Show only favorited designs
    - sort_by: Sort by specific field
    """
    native_query = None
    if native is not None:
        try:
            native_query = NativeScalarQuery.model_validate_json(native)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    selected_job: Optional[Job] = None
    review_stage: Optional[str] = None
    if job_id:
        job_result = await session.execute(select(Job).where(Job.id == job_id))
        selected_job = job_result.scalar_one_or_none()
        if selected_job:
            review_stage = await _hydrate_review_job(session, selected_job)
            if _should_force_review_stage_listing(selected_job, review_stage):
                include_children = False

    # Build base query with optional sorting
    sort_field_map = {
        'plddt': Design.plddt_overall,
        'plddt_overall': Design.plddt_overall,
        'plddt_binder': Design.plddt_binder,
        'plddt_target': Design.plddt_target,
        'name': Design.name,
        'iptm': Design.iptm,
        'ipsae': Design.ipsae,
        'ptm': Design.ptm,
        'pae': Design.pae_overall,
        'pae_overall': Design.pae_overall,
        'pae_interaction': Design.pae_interaction,
        'conf_score': Design.conf_score,
        'ligand_iptm': Design.ligand_iptm,
        'rmsd_binder': Design.rmsd_binder,
        'rmsd_overall': Design.rmsd_overall,
        'rmsd_target': Design.rmsd_target,
        'has_clash': Design.has_clash,
        'confidence': Design.conf_score,
        'backbone': Design.backbone_id,
        'backbone_id': Design.backbone_id,
        'rog': Design.rog,
        'rfd_rog': Design.rfd_rog,
        'binder_length': Design.binder_length,
        'cdr_h1_length': Design.cdr_h1_length,
        'cdr_h2_length': Design.cdr_h2_length,
        'cdr_h3_length': Design.cdr_h3_length,
        'epitope_contact_count': Design.epitope_contact_count,
        'target_contact_count': Design.target_contact_count,
        'epitope_min_distance': Design.epitope_min_distance,
        'target_min_distance': Design.target_min_distance,
        'epitope_min_atom_distance': Design.epitope_min_atom_distance,
        'target_min_atom_distance': Design.target_min_atom_distance,
        'epitope_centroid_distance': Design.epitope_centroid_distance,
        'target_centroid_distance': Design.target_centroid_distance,
        'affinity_score': Design.affinity_score,
        'binder_probability': Design.binder_probability,
        'fampnn_psce': Design.fampnn_psce,
        'rfa_hotspot_covered_count': Design.rfa_hotspot_covered_count,
        'rfa_hotspot_min_distance': Design.rfa_hotspot_min_distance,
        'rfa_hotspot_avg_min_distance': Design.rfa_hotspot_avg_min_distance,
        'rfa_runtime_seconds': Design.rfa_runtime_seconds,
        'rfa_plddt_final': Design.rfa_plddt_final,
        'rfa_plddt_selected': Design.rfa_plddt_selected,
        'rfa_plddt_delta': Design.rfa_plddt_delta,
        'frustration_high_count': Design.frustration_high_count,
        'frustration_pct_high': Design.frustration_pct_high,
        'maturation_delta_interface': Design.maturation_delta_interface,
        'maturation_interface_score': Design.maturation_interface_score,
        'maturation_rmsd': Design.maturation_rmsd,
        'maturation_selected_delta_interface': Design.maturation_selected_delta_interface,
        'maturation_selected_interface_score': Design.maturation_selected_interface_score,
        'maturation_selected_rmsd': Design.maturation_selected_rmsd,
        'maturation_nonselected_rmsd': Design.maturation_nonselected_rmsd,
        'ppiflow_objective_score': Design.ppiflow_objective_score,
        'ppiflow_primary_loop_rmsd': Design.ppiflow_primary_loop_rmsd,
        'ppiflow_primary_loop_target_contact_delta': Design.ppiflow_primary_loop_target_contact_delta,
        'ppiflow_primary_loop_target_distance_delta': Design.ppiflow_primary_loop_target_distance_delta,
        'ppiflow_primary_loop_epitope_contact_delta': Design.ppiflow_primary_loop_epitope_contact_delta,
        'ppiflow_primary_loop_epitope_distance_delta': Design.ppiflow_primary_loop_epitope_distance_delta,
        'fr2_contacts': Design.fr2_contacts,
        'is_favorite': Design.is_favorite,
        'binding_tier': case(
            (Design.ipsae.is_not(None), Design.ipsae),
            else_=func.coalesce(Design.iptm, 0.0) + case(
                (Design.epitope_contact_count >= 5, 0.05),
                else_=0.0,
            ),
        ),
        **{_ext_col: getattr(Design, _ext_col) for _ext_col in EXTENDED_DESIGN_SCALAR_COLUMNS if hasattr(Design, _ext_col)},
    }
    
    order_col = sort_field_map.get(sort_by, Design.created_at)
    if sort_desc:
        query = select(Design).options(load_only(*DESIGN_LIST_LOAD_ONLY_COLUMNS)).order_by(order_col.desc().nulls_last(), Design.id.asc())
    else:
        query = select(Design).options(load_only(*DESIGN_LIST_LOAD_ONLY_COLUMNS)).order_by(order_col.asc().nulls_last(), Design.id.asc())
    
    # Apply filters - handle include_children for job_id
    conditions = []
    if job_id:
        if include_children:
            all_job_ids = await _resolve_design_query_job_ids(
                session,
                job_id,
                include_children=True,
                job=selected_job,
            )
            conditions.append(Design.job_id.in_(all_job_ids))
        else:
            conditions.append(Design.job_id == job_id)
            if review_stage:
                conditions.append(Design.source_stage == review_stage)
            else:
                conditions.append(Design.source_stage.is_(None))
    elif not include_children:
        conditions.append(Design.source_stage.is_(None))
    elif not job_id and not (native_query is not None and design_ids is not None):
        conditions.append(Design.source_stage.is_(None))
    # Lineage-wide model summary deliberately precedes display filters/pagination.
    model_identity = Design.producer_model_id
    model_query = select(model_identity, func.count(Design.id)).group_by(model_identity)
    if conditions:
        model_query = model_query.where(and_(*conditions))
    model_counts = {
        identity: int(count) for identity, count in (await session.execute(model_query)).all()
        if identity
    }
    if model_id:
        conditions.append(model_identity == model_id.strip().lower())
    clean_design_ids = [design_id.strip() for design_id in (design_ids or []) if design_id and design_id.strip()]
    if clean_design_ids or (native_query is not None and design_ids is not None):
        conditions.append(Design.id.in_(clean_design_ids))
    if q and q.strip():
        conditions.append(Design.name.ilike(f"%{q.strip()}%"))
    if backbone_id is not None:
        conditions.append(Design.backbone_id == backbone_id)
    if plddt_min is not None:
        conditions.append(Design.plddt_overall >= plddt_min)
    if pae_max is not None:
        conditions.append(Design.pae_overall <= pae_max)
    if iptm_min is not None:
        conditions.append(Design.iptm >= iptm_min)
    if ipsae_min is not None:
        conditions.append(Design.ipsae >= ipsae_min)
    if epitope_contacts_min is not None:
        conditions.append(Design.epitope_contact_count >= epitope_contacts_min)
    if target_contacts_min is not None:
        conditions.append(Design.target_contact_count >= target_contacts_min)
    if epitope_max_dist is not None:
        conditions.append(Design.epitope_min_distance <= epitope_max_dist)
    if target_max_dist is not None:
        conditions.append(Design.target_min_distance <= target_max_dist)
    if binder_length_min is not None:
        conditions.append(Design.binder_length >= binder_length_min)
    if binder_length_max is not None:
        conditions.append(Design.binder_length <= binder_length_max)
    if cdr_h1_min is not None:
        conditions.append(Design.cdr_h1_length >= cdr_h1_min)
    if cdr_h1_max is not None:
        conditions.append(Design.cdr_h1_length <= cdr_h1_max)
    if cdr_h2_min is not None:
        conditions.append(Design.cdr_h2_length >= cdr_h2_min)
    if cdr_h2_max is not None:
        conditions.append(Design.cdr_h2_length <= cdr_h2_max)
    if cdr_h3_min is not None:
        conditions.append(Design.cdr_h3_length >= cdr_h3_min)
    if cdr_h3_max is not None:
        conditions.append(Design.cdr_h3_length <= cdr_h3_max)
    if rog_min is not None:
        conditions.append(Design.rog >= rog_min)
    if rog_max is not None:
        conditions.append(Design.rog <= rog_max)
    if rfd_rog_min is not None:
        conditions.append(Design.rfd_rog >= rfd_rog_min)
    if rfd_rog_max is not None:
        conditions.append(Design.rfd_rog <= rfd_rog_max)
    if favorites_only:
        conditions.append(Design.is_favorite.is_(True))
    if artifact_group:
        conditions.append(Design.artifact_group == artifact_group)
    if artifact_class:
        conditions.append(Design.artifact_class == artifact_class)
    if stage_family:
        conditions.append(Design.stage_family == stage_family)
    if source_stage_family:
        conditions.append(Design.source_stage_family == source_stage_family)
    
    if conditions:
        query = query.where(and_(*conditions))
    
    if native_query is not None:
        if not 1 <= limit <= 500 or offset < 0:
            raise HTTPException(422, 'Native pages require limit 1–500 and a nonnegative offset')
        values = locals()
        scope = {key: values[key] for key in DesignQueryRequest.model_fields if key in values
                 and key not in {'native', 'native_output', 'limit', 'offset', 'include_summary'}}
        return await _native_design_list(query, native_query, native_output, limit, offset, model_counts, session, scope)

    # Get total count
    count_query = select(func.count(Design.id))
    if conditions:
        count_query = count_query.where(and_(*conditions))
    total = (await session.execute(count_query)).scalar()

    summary: Optional[DesignAggregateSummary] = None
    if include_summary:
        aggregate_query = select(
            func.count(case((Design.is_favorite.is_(True), 1))).label("favorites"),
            func.avg(Design.plddt_overall).label("avg_plddt"),
            func.avg(Design.pae_overall).label("avg_pae"),
            func.avg(Design.ptm).label("avg_ptm"),
            func.avg(Design.iptm).label("avg_iptm"),
            func.avg(Design.ipsae).label("avg_ipsae"),
            func.avg(Design.affinity_score).label("avg_affinity"),
            func.avg(Design.binder_probability).label("avg_binder_probability"),
            func.avg(Design.epitope_contact_count).label("avg_epitope_contacts"),
            func.avg(Design.target_contact_count).label("avg_target_contacts"),
            func.avg(Design.epitope_min_distance).label("avg_epitope_distance"),
            func.avg(Design.target_min_distance).label("avg_target_distance"),
            func.avg(Design.rfa_hotspot_covered_count).label("avg_hotspot_coverage"),
            func.avg(Design.fampnn_psce).label("avg_psce"),
            func.count(case((Design.plddt_overall >= 80, 1))).label("high_confidence"),
            func.count(case((Design.pae_overall <= 5, 1))).label("low_error"),
            func.count(case((Design.epitope_contact_count >= 5, 1))).label("high_contacts"),
            func.count(case((Design.passed_screen.is_(True), 1))).label("screen_passed"),
            func.count(case((Design.passed_screen.is_(False), 1))).label("screen_failed"),
        )
        if conditions:
            aggregate_query = aggregate_query.where(and_(*conditions))
        aggregate = (await session.execute(aggregate_query)).one()
        summary = DesignAggregateSummary(
            total=int(total or 0),
            favorites=int(aggregate.favorites or 0),
            avg_plddt=aggregate.avg_plddt,
            avg_pae=aggregate.avg_pae,
            avg_ptm=aggregate.avg_ptm,
            avg_iptm=aggregate.avg_iptm,
            avg_ipsae=aggregate.avg_ipsae,
            avg_affinity=aggregate.avg_affinity,
            avg_binder_probability=aggregate.avg_binder_probability,
            avg_epitope_contacts=aggregate.avg_epitope_contacts,
            avg_target_contacts=aggregate.avg_target_contacts,
            avg_epitope_distance=aggregate.avg_epitope_distance,
            avg_target_distance=aggregate.avg_target_distance,
            avg_hotspot_coverage=aggregate.avg_hotspot_coverage,
            avg_psce=aggregate.avg_psce,
            high_confidence=int(aggregate.high_confidence or 0),
            low_error=int(aggregate.low_error or 0),
            high_contacts=int(aggregate.high_contacts or 0),
            screen_passed=int(aggregate.screen_passed or 0),
            screen_failed=int(aggregate.screen_failed or 0),
        )
    
    # Apply pagination
    query = query.limit(limit).offset(offset)
    designs = list((await session.execute(query)).scalars())
    owners = await owning_jobs(session, designs)
    normalized_map = await query_design_metrics_grouped(
        session,
        [d.id for d in designs],
        tolerate_missing_table=True,
    )
    responses = await run_in_threadpool(
        lambda: [_design_to_response(d, job=owners.get(d.job_id), normalized_metrics=normalized_map.get(d.id)) for d in designs])
    bc2_documents = {}
    for owner in owners.values():
        if owner.model_id == 'bindcraft2':
            from services.bindcraft2_scientific_consumer import scientific_documents
            bc2_documents.update(await scientific_documents(
                [d for d in designs if d.job_id == owner.id], owner, session))
    for design, response in zip(designs, responses):
        if design.id in bc2_documents:
            response.scientific_structure_document = bc2_documents[design.id]
    await _resolve_core_protein_documents(designs, responses, session, owners=owners)
    _enrich_design_responses_from_sources(responses)
    
    return DesignList(
        designs=responses,
        total=total,
        summary=summary,
        model_counts=model_counts,
    )


@router.post("/query", response_model=DesignList)
async def query_designs(
    request: DesignQueryRequest,
    session: AsyncSession = Depends(get_session),
):
    """List designs via POST for large explicit design-id subsets."""
    return await list_designs(
        native=request.native.model_dump_json() if request.native is not None else None,
        native_output=request.native_output,
        job_id=request.job_id,
        model_id=request.model_id,
        include_children=True if request.include_children is None else request.include_children,
        design_ids=request.design_ids,
        q=request.q,
        backbone_id=request.backbone_id,
        plddt_min=request.plddt_min,
        pae_max=request.pae_max,
        iptm_min=request.iptm_min,
        ipsae_min=request.ipsae_min,
        epitope_contacts_min=request.epitope_contacts_min,
        target_contacts_min=request.target_contacts_min,
        epitope_max_dist=request.epitope_max_dist,
        target_max_dist=request.target_max_dist,
        binder_length_min=request.binder_length_min,
        binder_length_max=request.binder_length_max,
        cdr_h1_min=request.cdr_h1_min,
        cdr_h1_max=request.cdr_h1_max,
        cdr_h2_min=request.cdr_h2_min,
        cdr_h2_max=request.cdr_h2_max,
        cdr_h3_min=request.cdr_h3_min,
        cdr_h3_max=request.cdr_h3_max,
        rog_min=request.rog_min,
        rog_max=request.rog_max,
        rfd_rog_min=request.rfd_rog_min,
        rfd_rog_max=request.rfd_rog_max,
        favorites_only=bool(request.favorites_only),
        artifact_group=request.artifact_group,
        artifact_class=request.artifact_class,
        stage_family=request.stage_family,
        source_stage_family=request.source_stage_family,
        sort_by=request.sort_by,
        sort_desc=True if request.sort_desc is None else request.sort_desc,
        limit=100 if request.limit is None else request.limit,
        offset=0 if request.offset is None else request.offset,
        include_summary=bool(request.include_summary),
        session=session,
    )


@router.get("/by-job/{job_id}/backbone-summary")
async def get_backbone_summary(
    job_id: str,
    artifact_group: Optional[str] = Query(None, description="Filter stage-review summary by artifact group"),
    session: AsyncSession = Depends(get_session)
):
    """
    Get backbone-level aggregate statistics for a job.
    
    Returns counts and average metrics per backbone for UI toggle display.
    """
    job_result = await session.execute(select(Job).where(Job.id == job_id))
    job = job_result.scalar_one_or_none()
    review_stage = await _hydrate_review_job(session, job)

    summary_conditions = [Design.job_id == job_id]
    if review_stage:
        summary_conditions.append(Design.source_stage == review_stage)
    else:
        summary_conditions.append(Design.source_stage.is_(None))
    if artifact_group:
        summary_conditions.append(Design.artifact_group == artifact_group)

    result = await session.execute(
        select(Design)
        .options(load_only(*BACKBONE_SUMMARY_LOAD_ONLY_COLUMNS))
        .where(and_(*summary_conditions))
        .order_by(Design.created_at.asc())
    )
    designs = result.scalars().all()

    backbones: Dict[int, Dict[str, Any]] = {}
    for design in designs:
        if design.backbone_id is None:
            continue

        entry = backbones.setdefault(
            design.backbone_id,
            {
                "count": 0,
                "plddt_values": [],
                "iptm_values": [],
                "ptm_values": [],
                "pae_values": [],
                "target_contact_values": [],
                "epitope_contact_values": [],
                "target_distance_values": [],
                "epitope_distance_values": [],
                "cdr_h1_length_values": [],
                "cdr_h2_length_values": [],
                "cdr_h3_length_values": [],
                "representative": None,
            },
        )
        entry["count"] += 1

        for key, value in (
            ("plddt_values", design.plddt_overall),
            ("iptm_values", design.iptm),
            ("ptm_values", design.ptm),
            ("pae_values", design.pae_overall),
            ("target_contact_values", design.target_contact_count),
            ("epitope_contact_values", design.epitope_contact_count),
            ("target_distance_values", design.target_min_distance),
            ("epitope_distance_values", design.epitope_min_distance),
            ("cdr_h1_length_values", design.cdr_h1_length),
            ("cdr_h2_length_values", design.cdr_h2_length),
            ("cdr_h3_length_values", design.cdr_h3_length),
        ):
            if value is None:
                continue
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                continue
            if math.isfinite(numeric):
                entry[key].append(numeric)

        representative: Optional[Design] = entry["representative"]
        if representative is None or _design_summary_sort_key(design) < _design_summary_sort_key(representative):
            entry["representative"] = design

    formatted_backbones: Dict[int, Dict[str, Any]] = {}
    for backbone_id, entry in sorted(backbones.items()):
        plddt_values = entry["plddt_values"]
        iptm_values = entry["iptm_values"]
        ptm_values = entry["ptm_values"]
        pae_values = entry["pae_values"]
        target_contact_values = entry["target_contact_values"]
        contact_values = entry["epitope_contact_values"]
        target_distance_values = entry["target_distance_values"]
        distance_values = entry["epitope_distance_values"]
        h1_values = entry["cdr_h1_length_values"]
        h2_values = entry["cdr_h2_length_values"]
        h3_values = entry["cdr_h3_length_values"]
        representative = entry["representative"]

        formatted_backbones[backbone_id] = {
            "count": entry["count"],
            "avg_plddt": _round_nullable(sum(plddt_values) / len(plddt_values), 1) if plddt_values else None,
            "max_plddt": _round_nullable(max(plddt_values), 1) if plddt_values else None,
            "avg_iptm": _round_nullable(sum(iptm_values) / len(iptm_values), 3) if iptm_values else None,
            "avg_ptm": _round_nullable(sum(ptm_values) / len(ptm_values), 3) if ptm_values else None,
            "min_pae": _round_nullable(min(pae_values), 1) if pae_values else None,
            "avg_target_contacts": _round_nullable(sum(target_contact_values) / len(target_contact_values), 1) if target_contact_values else None,
            "min_target_contacts": int(min(target_contact_values)) if target_contact_values else None,
            "max_target_contacts": int(max(target_contact_values)) if target_contact_values else None,
            "avg_epitope_contacts": _round_nullable(sum(contact_values) / len(contact_values), 1) if contact_values else None,
            "min_epitope_contacts": int(min(contact_values)) if contact_values else None,
            "max_epitope_contacts": int(max(contact_values)) if contact_values else None,
            "avg_target_distance": _round_nullable(sum(target_distance_values) / len(target_distance_values), 2) if target_distance_values else None,
            "min_target_distance": _round_nullable(min(target_distance_values), 2) if target_distance_values else None,
            "max_target_distance": _round_nullable(max(target_distance_values), 2) if target_distance_values else None,
            "avg_epitope_distance": _round_nullable(sum(distance_values) / len(distance_values), 2) if distance_values else None,
            "min_epitope_distance": _round_nullable(min(distance_values), 2) if distance_values else None,
            "max_epitope_distance": _round_nullable(max(distance_values), 2) if distance_values else None,
            "avg_cdr_h1_length": _round_nullable(sum(h1_values) / len(h1_values), 1) if h1_values else None,
            "avg_cdr_h2_length": _round_nullable(sum(h2_values) / len(h2_values), 1) if h2_values else None,
            "avg_cdr_h3_length": _round_nullable(sum(h3_values) / len(h3_values), 1) if h3_values else None,
            "representative": (
                {
                    "id": representative.id,
                    "name": representative.name,
                    "pdb_path": representative.pdb_path,
                    "plddt_overall": _round_nullable(representative.plddt_overall, 1),
                    "epitope_contact_count": representative.epitope_contact_count,
                    "epitope_min_distance": _round_nullable(representative.epitope_min_distance, 2),
                    "target_contact_count": representative.target_contact_count,
                    "target_min_distance": _round_nullable(representative.target_min_distance, 2),
                    "rfa_hotspot_covered_count": representative.rfa_hotspot_covered_count,
                }
                if representative
                else None
            ),
        }

    total = len(designs)
    assigned_total = sum(entry["count"] for entry in formatted_backbones.values())

    return {
        "job_id": job_id,
        "total": total,
        "assigned_total": assigned_total,
        "unassigned_total": max(total - assigned_total, 0),
        "backbones": formatted_backbones,
    }


@router.get("/{design_id}", response_model=DesignResponse)
async def get_design(
    design_id: str,
    session: AsyncSession = Depends(get_session),
    job_id: Optional[str] = None,
    artifact_id: Optional[str] = None,
    target_state: Optional[str] = None,
):
    """Get a specific design by ID."""
    result = await session.execute(select(Design).where(Design.id == design_id))
    design = result.scalar_one_or_none()
    
    if design is None:
        raise HTTPException(status_code=404, detail="Design not found")
    
    if job_id:
        lineage_job_ids = await _resolve_design_query_job_ids(session, job_id, include_children=True)
        if design.job_id not in lineage_job_ids:
            raise HTTPException(status_code=404, detail="Design not found in requested Job lineage")
    owners = await owning_jobs(session, [design])
    normalized_map = await query_design_metrics_grouped(
        session,
        [design.id],
        tolerate_missing_table=True,
    )
    response = await run_in_threadpool(
        _design_to_response,
        design,
        include_fampnn_structure_fallback=True,
        job=owners.get(design.job_id),
        normalized_metrics=normalized_map.get(design.id),
    )
    owner = owners.get(design.job_id)
    if owner and owner.model_id == 'bindcraft2':
        from services.bindcraft2_scientific_consumer import scientific_document
        response.scientific_structure_document = await scientific_document(
            design, session, artifact_id=artifact_id, target_state=target_state)
    owner_rev = revision_for_job(owner) if owner is not None else await scientific_contract_revision(design, session)
    response.core_protein_scientific_contract = (owner_rev
            or (1 if response.native_sample and response.scientific_structure_document else None))
    if response.core_protein_scientific_contract == 1 and not response.native_sample:
        from services.core_protein_scientific_contract import scientific_document
        response.scientific_structure_document = await scientific_document(design, session, job=owner)
    return response


@router.get("/{design_id}/pdb")
async def get_design_pdb(
    design_id: str,
    session: AsyncSession = Depends(get_session),
    artifact_id: Optional[str] = None,
    target_state: Optional[str] = None,
):
    """Download the PDB file for a design."""
    result = await session.execute(select(Design).where(Design.id == design_id))
    design = result.scalar_one_or_none()
    
    if not design:
        raise HTTPException(status_code=404, detail="Design not found")
    
    if not design.pdb_path:
        raise HTTPException(status_code=404, detail="No PDB file for this design")
    
    owner = await session.get(Job, design.job_id)
    if artifact_id is not None or target_state is not None:
        if owner is None or owner.model_id != 'bindcraft2':
            raise HTTPException(400, 'Selected document download is not supported for this model')
        from services.bindcraft2_scientific_consumer import selected_document, ERRORS
        from fastapi.responses import Response
        try:
            _, _, raw = await selected_document(design, session, artifact_id=artifact_id, target_state=target_state)
        except ERRORS:
            raise HTTPException(404, 'Selected native document unavailable')
        return Response(content=raw, media_type='chemical/x-mmcif', headers={'Cache-Control': 'no-store'})
    from services.core_protein_scientific_contract import native_spatial_consumer, verified_native_spatial_design
    native_consumer = await native_spatial_consumer(design, session, job=owner) if revision_for_job(owner) == 1 else None
    if native_consumer is not None:
        from fastapi.responses import Response
        try:
            selected = await verified_native_spatial_design(design, session, structure_only=True, job=owner)
        except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError):
            raise HTTPException(status_code=409, detail="invalid_scientific_structure_binding")
        # Serve the very snapshot validated with the metric ledger, never reopen
        # a mutable pathname via FileResponse after verification.
        return Response(content=selected['snapshots']['structure'],
                        media_type='chemical/x-mmcif' if selected.get('source_kind') == 'mmcif' else 'chemical/x-pdb',
                        headers={'Cache-Control': 'no-store'})
    pdb_path = resolve_runtime_data_path(design.pdb_path)
    return _structure_file_response(pdb_path, design.name)


@router.get("/{design_id}/source-pdb")
async def get_design_source_pdb(
    design_id: str,
    session: AsyncSession = Depends(get_session)
):
    """Serve the source structure recorded in a design provenance payload."""
    result = await session.execute(select(Design).where(Design.id == design_id))
    design = result.scalar_one_or_none()

    if not design:
        raise HTTPException(status_code=404, detail="Design not found")

    source_pdb_path = str(getattr(design, "source_pdb_path", "") or "").strip()
    source_design_name = str(getattr(design, "source_design_name", "") or "").strip()
    if not source_pdb_path:
        provenance = design.provenance if isinstance(design.provenance, dict) else {}
        ppiflow = provenance.get("ppiflow") if isinstance(provenance.get("ppiflow"), dict) else {}
        source_pdb_path = str(ppiflow.get("source_pdb_path") or "").strip()
        if not source_design_name:
            source_design_name = str(ppiflow.get("source_design_name") or "").strip()

    if not source_design_name:
        source_design_name = f"{design.name}_source"
    if not source_pdb_path:
        raise HTTPException(status_code=404, detail="No source structure recorded for this design")

    return _structure_file_response(resolve_runtime_data_path(source_pdb_path), source_design_name)


class ResidueMetrics(BaseModel):
    """Per-residue metrics for charting."""
    design_id: str
    design_name: str
    residue_numbers: List[int]
    plddt: List[float]
    length: int


@router.get("/native/{job_id}/{artifact_id}/document")
async def get_native_comparison_document(job_id: str, artifact_id: str,
        session: AsyncSession = Depends(get_session), target_state: Optional[str] = None):
    from services.bindcraft2_scientific_consumer import native_document_metadata, ERRORS
    try:
        return dict(status='ok', reason=None,
            **await native_document_metadata(session, job_id, artifact_id, target_state=target_state))
    except ERRORS:
        return dict(status='unavailable', reason='missing_or_invalid_bindcraft2_native_evidence',
            candidate_ref=dict(kind='native_document', job_id=job_id, artifact_id=artifact_id),
            document=None, target_state=None)


@router.get("/native/{job_id}/{artifact_id}/residue-metrics", response_model=Union[ScientificViewerMetric, ScientificResidueMetric])
async def get_native_residue_metrics(job_id: str, artifact_id: str,
        session: AsyncSession = Depends(get_session), target_state: Optional[str] = None,
        model_number: Optional[int] = None):
    from services.bindcraft2_scientific_consumer import native_artifact_metric
    return await native_artifact_metric(session, job_id, artifact_id, 'residue_plddt', target_state=target_state, model_number=model_number)


@router.get("/native/{job_id}/{artifact_id}/chain-metrics", response_model=ScientificViewerMetric)
async def get_native_chain_metrics(job_id: str, artifact_id: str,
        session: AsyncSession = Depends(get_session), target_state: Optional[str] = None):
    from services.bindcraft2_scientific_consumer import native_artifact_metric
    return await native_artifact_metric(session, job_id, artifact_id, 'chain_metrics', target_state=target_state)


@router.get("/{design_id}/residue-metrics", response_model=Union[ResidueMetrics, ScientificViewerMetric, ScientificResidueMetric, ScientificAtomMetric])
async def get_residue_metrics(
    design_id: str,
    session: AsyncSession = Depends(get_session),
    artifact_id: Optional[str] = None,
    target_state: Optional[str] = None,
):
    """Get per-residue metrics for a design (for line charts)."""
    result = await session.execute(select(Design).where(Design.id == design_id))
    design = result.scalar_one_or_none()
    
    if not design:
        raise HTTPException(status_code=404, detail="Design not found")
    
    owner = await session.get(Job, design.job_id)
    if owner and owner.model_id == 'bindcraft2':
        from services.bindcraft2_scientific_consumer import compute_persisted_native_metric
        return await compute_persisted_native_metric(design, 'residue_plddt', session,
            artifact_id=artifact_id, target_state=target_state)
    if artifact_id is not None or target_state is not None:
        from services.bindcraft2_scientific_consumer import unavailable
        return unavailable(design, 'residue_plddt', 'selected_document_metrics_not_supported')
    if await scientific_contract_revision(design, session) == 1:
        from services.core_protein_scientific_contract import compute_persisted_native_metric
        return await compute_persisted_native_metric(design, "residue_plddt", session)

    if owner and owner.model_id == 'boltz_cp_experimental':
        from services.boltz_scientific_consumer import retained_cp_metric
        return retained_cp_metric(design, owner, 'residue_plddt')

    design_unloaded = set(sa_inspect(design).unloaded)
    from services.storage_blobs import hydrate_if_blob_ref
    raw_plddt = None if "residue_plddt" in design_unloaded else design.residue_plddt
    plddt_values = hydrate_if_blob_ref(raw_plddt) if raw_plddt is not None else None
    if not plddt_values:
        design_snapshot = {
            "id": design.id,
            "job_id": design.job_id,
            "residue_plddt": plddt_values,
            "pdb_path": None if "pdb_path" in design_unloaded else design.pdb_path,
            "json_path": None if "json_path" in design_unloaded else design.json_path,
            "confidence_metrics": None if "confidence_metrics" in design_unloaded else design.confidence_metrics,
        }
        owner_output_dir = None
        if owner is not None:
            owner_unloaded = set(sa_inspect(owner).unloaded)
            if "output_dir" in owner_unloaded:
                owner_output_dir = await session.scalar(select(Job.output_dir).where(Job.id == owner.id))
            else:
                owner_output_dir = owner.output_dir
        job_snapshot = (
            {"id": owner.id, "output_dir": owner_output_dir}
            if owner is not None
            else None
        )
        plddt_values = await run_in_threadpool(
            load_residue_plddt,
            design_snapshot,
            job=job_snapshot,
        )
    if not plddt_values:
        raise HTTPException(status_code=404, detail="No per-residue data available for this design")
    
    residue_numbers = list(range(1, len(plddt_values) + 1))
    
    return ResidueMetrics(
        design_id=design.id,
        design_name=design.name,
        residue_numbers=residue_numbers,
        plddt=plddt_values,
        length=len(plddt_values)
    )


@router.get("/{design_id}/metrics")
async def get_design_normalized_metrics(
    design_id: str,
    namespace: Optional[str] = Query(None, description="Optional metric namespace filter"),
    session: AsyncSession = Depends(get_session),
):
    """Return core scalar metrics and normalized design_metrics rows for a design."""
    result = await session.execute(select(Design).where(Design.id == design_id))
    design = result.scalar_one_or_none()
    if not design:
        raise HTTPException(status_code=404, detail="Design not found")
    rows = await query_design_metrics(
        session,
        design_id=design.id,
        namespace=namespace,
        tolerate_missing_table=True,
    )
    namespaces: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        bucket = namespaces.setdefault(row.namespace, {})
        bucket[row.metric_key] = row.value_num if row.value_num is not None else row.value_text
    core_scalars: Dict[str, Any] = {}
    for col in CORE_DESIGN_SCALAR_COLUMNS:
        if hasattr(design, col):
            val = getattr(design, col, None)
            if val is not None:
                core_scalars[col] = val
    return {
        "design_id": design.id,
        "job_id": design.job_id,
        "core_scalars": core_scalars,
        "namespaces": namespaces,
        "metrics": [row.to_dict() for row in rows],
    }


@router.get("/by-job/{job_id}/metrics")
async def get_job_normalized_metrics(
    job_id: str,
    namespace: Optional[str] = Query(None, description="Optional metric namespace filter"),
    session: AsyncSession = Depends(get_session),
):
    """Return normalized job_metrics rows for a job."""
    job_result = await session.execute(select(Job).where(Job.id == job_id))
    job = job_result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    rows = await query_job_metrics(
        session,
        job_id=job.id,
        namespace=namespace,
        tolerate_missing_table=True,
    )
    namespaces: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        bucket = namespaces.setdefault(row.namespace, {})
        bucket[row.metric_key] = {
            "value_num": row.value_num,
            "value_text": row.value_text,
            "summary_json": row.summary_json,
            "analysis_run_id": row.analysis_run_id,
        }
    return {
        "job_id": job.id,
        "model_id": job.model_id,
        "namespaces": namespaces,
        "metrics": [row.to_dict() for row in rows],
    }


@router.get("/{design_id}/chain-metrics", response_model=Union[ScientificViewerMetric, ScientificChainMetric, Dict[str, Any]])
async def get_chain_metrics(design_id: str, session: AsyncSession = Depends(get_session),
                            artifact_id: Optional[str] = None, target_state: Optional[str] = None):
    """Return per-chain pLDDT and type information."""
    result = await session.execute(select(Design).where(Design.id == design_id))
    design = result.scalar_one_or_none()
    
    if not design:
        raise HTTPException(status_code=404, detail="Design not found")

    owner = await session.get(Job, design.job_id)
    if owner and owner.model_id == 'bindcraft2':
        from services.bindcraft2_scientific_consumer import compute_persisted_native_metric
        return await compute_persisted_native_metric(design, 'chain_metrics', session,
            artifact_id=artifact_id, target_state=target_state)
    if artifact_id is not None or target_state is not None:
        from services.bindcraft2_scientific_consumer import unavailable
        return unavailable(design, 'chain_metrics', 'selected_document_metrics_not_supported')
    if await scientific_contract_revision(design, session) == 1:
        from services.core_protein_scientific_contract import compute_persisted_native_metric
        return await compute_persisted_native_metric(design, "chain_metrics", session)

    if owner and owner.model_id == 'boltz_cp_experimental':
        from services.boltz_scientific_consumer import retained_cp_metric
        return retained_cp_metric(design, owner, 'chain_metrics')

    payload = await _get_cached_design_analysis_payload(
        session,
        design,
        "chain_metrics",
        raw_params={},
    )
    if not isinstance(payload, dict):
        raise HTTPException(status_code=500, detail="Cached chain-metrics payload is unavailable")
    return payload


@router.post("/{design_id}/favorite")
async def toggle_favorite(
    design_id: str,
    update: FavoriteUpdate,
    session: AsyncSession = Depends(get_session)
):
    """Toggle favorite status for a design."""
    result = await session.execute(select(Design).where(Design.id == design_id))
    design = result.scalar_one_or_none()
    
    if not design:
        raise HTTPException(status_code=404, detail="Design not found")
    
    design.is_favorite = update.is_favorite
    await session.commit()
    
    return {"message": "Favorite updated", "is_favorite": design.is_favorite}


@router.patch("/{design_id}/notes")
async def update_notes(
    design_id: str,
    update: NotesUpdate,
    session: AsyncSession = Depends(get_session)
):
    """Update notes for a design."""
    result = await session.execute(select(Design).where(Design.id == design_id))
    design = result.scalar_one_or_none()
    
    if not design:
        raise HTTPException(status_code=404, detail="Design not found")
    
    design.notes = update.notes
    await session.commit()
    
    return {"message": "Notes updated", "notes": design.notes}


@router.get("/by-job/{job_id}/binder-evidence")
async def get_binder_evidence(
    job_id: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
    source_design_id: str | None = Query(None, min_length=1, pattern=r"^[^\s/]+$"),
    session: AsyncSession = Depends(get_session),
):
    from services.binder_evidence import binder_evidence

    job = await session.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    try:
        return await binder_evidence(session, job, offset=offset, limit=limit,
                                     source_design_id=source_design_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/by-job/{job_id}", response_model=DesignList)
async def get_designs_for_job(
    job_id: str,
    include_children: bool = Query(True, description="Include designs from child jobs (for parent jobs)"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session)
):
    """
    Get all designs for a specific job.
    
    If include_children is True (default), also fetches designs from all child jobs
    that have parent_job_id matching this job. This enables viewing all aggregated
    designs under the parent exploration job.
    """
    # Verify job exists
    job_result = await session.execute(select(Job).where(Job.id == job_id))
    job = job_result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if not include_children:
        await _hydrate_review_job(session, job)
    
    # Build job_id filter - include children if requested
    if include_children:
        all_job_ids = await _resolve_design_query_job_ids(
            session,
            job_id,
            include_children=True,
            job=job,
        )
        query = select(Design).where(Design.job_id.in_(all_job_ids)).order_by(Design.name)
        count_query = select(func.count(Design.id)).where(Design.job_id.in_(all_job_ids))
    else:
        # Only this specific job
        query = select(Design).where(Design.job_id == job_id).order_by(Design.name)
        count_query = select(func.count(Design.id)).where(Design.job_id == job_id)
    
    # Apply pagination
    query = query.limit(limit).offset(offset)
    
    designs = list((await session.execute(query)).scalars())
    
    # Count total
    total = (await session.execute(count_query)).scalar()
    owners = await owning_jobs(session, designs)
    normalized_map = await query_design_metrics_grouped(
        session,
        [d.id for d in designs],
        tolerate_missing_table=True,
    )
    responses = await run_in_threadpool(
        lambda: [_design_to_response(d, job=owners.get(d.job_id), normalized_metrics=normalized_map.get(d.id)) for d in designs])
    bc2_documents = {}
    for owner in owners.values():
        if owner.model_id == 'bindcraft2':
            from services.bindcraft2_scientific_consumer import scientific_documents
            bc2_documents.update(await scientific_documents(
                [d for d in designs if d.job_id == owner.id], owner, session))
    for design, response in zip(designs, responses):
        if design.id in bc2_documents:
            response.scientific_structure_document = bc2_documents[design.id]
    await _resolve_core_protein_documents(designs, responses, session, owners=owners)
    _enrich_design_responses_from_sources(responses)
    
    return DesignList(
        designs=responses,
        total=total
    )


@router.get("/by-job/{job_id}/plotly-metrics", response_model=PlotlyMetricsResponse)
async def get_plotly_metrics_for_job(
    job_id: str,
    include_children: bool = Query(True, description="Include child jobs when collecting metrics"),
    design_ids: Optional[str] = Query(None, description="Comma-separated design ids to restrict the analytics payload"),
    limit: int = Query(ANALYTICS_MAX_DESIGNS, ge=1, le=ANALYTICS_MAX_DESIGNS),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session)
):
    """Return flattened numeric metrics for Plotly charting (including raw confidence metrics)."""
    requested_design_ids = [part.strip() for part in (design_ids or "").split(",") if part.strip()]
    return await _collect_plotly_metrics(
        job_id=job_id,
        include_children=include_children,
        requested_design_ids=requested_design_ids,
        limit=limit,
        offset=offset,
        session=session,
    )


@router.post("/by-job/{job_id}/plotly-metrics", response_model=PlotlyMetricsResponse)
async def post_plotly_metrics_for_job(
    job_id: str,
    request: PlotlyMetricsRequest,
    session: AsyncSession = Depends(get_session)
):
    """Return flattened numeric metrics for a specific design subset without overloading query strings."""
    return await _collect_plotly_metrics(
        job_id=job_id,
        include_children=request.include_children,
        requested_design_ids=request.design_ids,
        limit=request.limit,
        offset=max(0, request.offset),
        session=session,
    )


# --- Phase 3: Biotite-Powered Structure Analysis Endpoints ---

class StructureAnalysis(BaseModel):
    """Computed structure analysis metrics (via Biotite)."""
    design_id: str
    design_name: str
    residue_count: int
    chain_ids: List[str]
    gyration_radius: Optional[float]
    secondary_structure: dict  # {"helix": n, "sheet": n, "coil": n}


@router.get("/{design_id}/structure-analysis", response_model=StructureAnalysis)
async def get_structure_analysis(
    design_id: str,
    session: AsyncSession = Depends(get_session)
):
    """
    Get computed structure analysis for a design.
    
    Uses Biotite to compute:
    - Residue count
    - Chain IDs
    - Radius of gyration
    - Secondary structure (helix/sheet/coil counts)
    """
    result = await session.execute(select(Design).where(Design.id == design_id))
    design = result.scalar_one_or_none()
    
    if not design:
        raise HTTPException(status_code=404, detail="Design not found")
    
    if not design.pdb_path:
        raise HTTPException(status_code=404, detail="No structure file for this design")
    
    structure_path = resolve_runtime_data_path(design.pdb_path)
    if not structure_path.exists():
        raise HTTPException(status_code=404, detail="Structure file not found on disk")
    
    payload = await _get_cached_design_analysis_payload(session, design, "structure_summary", {})
    if not isinstance(payload, dict):
        raise HTTPException(status_code=500, detail="Cached structure analysis payload is unavailable")
    return StructureAnalysis.model_validate(payload)


class StructureComparison(BaseModel):
    """RMSD comparison between two structures."""
    design_id: str
    other_design_id: str
    rmsd_backbone: Optional[float]
    rmsd_all_atom: Optional[float]


@router.get("/{design_id}/compare/{other_design_id}", response_model=StructureComparison)
async def compare_structures(
    design_id: str,
    other_design_id: str,
    session: AsyncSession = Depends(get_session)
):
    """
    Compute RMSD between two design structures.
    
    Returns backbone RMSD (N, CA, C atoms) and all-atom RMSD.
    """
    # Get both designs
    result1 = await session.execute(select(Design).where(Design.id == design_id))
    design1 = result1.scalar_one_or_none()
    
    result2 = await session.execute(select(Design).where(Design.id == other_design_id))
    design2 = result2.scalar_one_or_none()
    
    if not design1:
        raise HTTPException(status_code=404, detail=f"Design {design_id} not found")
    if not design2:
        raise HTTPException(status_code=404, detail=f"Design {other_design_id} not found")
    for candidate in (design1, design2):
        contract_error = validate_design_analysis_request(candidate, "structure_summary")
        if contract_error:
            raise HTTPException(status_code=409, detail=contract_error)
    
    if not design1.pdb_path or not design2.pdb_path:
        raise HTTPException(status_code=404, detail="One or both designs missing structure files")
    
    path1, path2 = resolve_runtime_data_path(design1.pdb_path), resolve_runtime_data_path(design2.pdb_path)
    if not path1.exists() or not path2.exists():
        raise HTTPException(status_code=404, detail="Structure files not found on disk")
    
    try:
        from services.structure_utils import compute_rmsd
    except ImportError:
        raise HTTPException(status_code=500, detail="Structure analysis module not available")
    
    return StructureComparison(
        design_id=design_id,
        other_design_id=other_design_id,
        rmsd_backbone=compute_rmsd(path1, path2, backbone_only=True),
        rmsd_all_atom=compute_rmsd(path1, path2, backbone_only=False)
    )


class PAEData(BaseModel):
    """PAE matrix data for heatmap visualization."""
    design_id: str
    design_name: str
    pae_matrix: List[List[float]]  # 2D matrix
    size: int  # Matrix dimension


@router.get("/{design_id}/confidence-artifacts")
async def get_confidence_artifacts(design_id: str, session: AsyncSession = Depends(get_session)):
    """Original retained evidence inventory; downloads use the existing file owner."""
    from urllib.parse import quote
    from services.boltz_scientific_consumer import retained_cp_paths, verified_boltz_design
    from services.boltz_scientific_persistence import _snapshot
    design = await session.get(Design, design_id)
    if design is None:
        raise HTTPException(status_code=404, detail='Design not found')
    job = await session.get(Job, design.job_id)
    entries, producer = [], None
    native_meta = None
    try:
        if job and revision_for_job(job) == 1 and job.model_id in ('boltz', 'boltz2'):
            selected = await verified_boltz_design(design, session, job=job)
            producer = selected['block']['producer']
            root = selected['publication_root']
            keys = {role: Path(a['path']).relative_to(root).as_posix() for role,a in selected['artifacts'].items()}
            # Optional native PDE is a same-sample sibling, never substituted
            # for PAE and never inferred from a launch/save flag.
            structure_key = Path(keys['structure'])
            keys['pde'] = (structure_key.parent / f'pde_{structure_key.stem}.npz').as_posix()
        elif job and revision_for_job(job) == 1 and job.model_id in ('protenix', 'opendde', 'esmfold2'):
            if job.model_id == 'protenix':
                from services.protenix_scientific_consumer import verified_native_design
                selected = await verified_native_design(design, session, parse_native=False, verify_only=True, job=job)
            elif job.model_id == 'opendde':
                from services.opendde_scientific_consumer import verified_native_design
                selected = await verified_native_design(design, session, parse_native=False, verify_only=True, job=job)
            else:
                from services.esmfold2_scientific_consumer import verified_native_design
                selected = await verified_native_design(design, session, job=job)
            sizes = selected.get('snapshot_sizes') or {}
            snaps = selected.get('snapshots') or {}
            native_meta = {
                role: (artifact, sizes[role] if role in sizes else len(snaps[role]))
                for role, artifact in selected['artifacts'].items()
                if role in sizes or role in snaps
            }
            producer = job.model_id
            root = selected['publication_root']
            keys = {role: Path(artifact['path']).relative_to(root).as_posix()
                    for role, (artifact, _) in native_meta.items()}
        else:
            found = retained_cp_paths(design, job)
            if found is None:
                return dict(design_id=design_id, status='unavailable', reason='native_inventory_unavailable', artifacts=[])
            root, keys, producer = found
        for role, key in keys.items():
            try:
                if native_meta is not None:
                    artifact, size_bytes = native_meta[role]
                else:
                    artifact, content = _snapshot(root, key)
                    size_bytes = len(content)
                relative = _safe_allowed_relative(artifact['path'])
                entries.append(dict(role=role, filename=Path(key).name, retained=True,
                    artifact_sha256=artifact['sha256'], size_bytes=size_bytes,
                    scope='original_native_artifact',
                    download_url=('/api/files/download/' + quote(relative, safe='/') if relative else
                        f'/api/designs/{design_id}/confidence-artifacts/{quote(role, safe="")}/download'
                        if native_meta is not None else None),
                    download_reason=None if relative or native_meta is not None else 'outside_existing_download_owner'))
            except (ValueError, OSError):
                entries.append(dict(role=role, filename=Path(key).name, retained=False,
                    scope='original_native_artifact', download_url=None, download_reason='not_retained'))
        return dict(design_id=design_id, status='ok', reason=None, producer=producer,
            artifacts=entries, mapping_endpoint=f'/api/designs/{design_id}/pae',
            saved_write_full_pae=(job.params or {}).get('write_full_pae'))
    except (ValueError, TypeError, KeyError, OSError):
        return dict(design_id=design_id, status='unavailable', reason='native_inventory_unverified', artifacts=[])


@router.get("/{design_id}/confidence-artifacts/{role}/download")
async def download_confidence_artifact(design_id: str, role: str, session: AsyncSession = Depends(get_session)):
    """Download exact verified snapshots, never an arbitrary imported path.

    Reuse native custody verification at download time, including external
    imports. Returning the verified bytes avoids a path reopen/TOCTOU window.
    """
    from fastapi.responses import Response
    from urllib.parse import quote
    design = await session.get(Design, design_id)
    job = await session.get(Job, design.job_id) if design is not None else None
    if job is None or revision_for_job(job) != 1:
        raise HTTPException(status_code=404, detail='Native artifact not found')
    if job.model_id == 'protenix':
        from services.protenix_scientific_consumer import verified_native_design
    elif job.model_id == 'opendde':
        from services.opendde_scientific_consumer import verified_native_design
    elif job.model_id == 'esmfold2':
        from services.esmfold2_scientific_consumer import verified_native_design
    else:
        raise HTTPException(status_code=404, detail='Native artifact not found')
    try:
        if job.model_id in ('protenix', 'opendde'):
            if role == 'structure':
                selected = await verified_native_design(design, session, structure_only=True, job=job)
            elif role in ('metrics', 'pae'):
                selected = await verified_native_design(
                    design, session, required_roles=(role,), parse_native=False, job=job,
                )
            else:
                raise KeyError(role)
        else:
            selected = await verified_native_design(design, session, job=job)
        artifact = selected['artifacts'][role]
        content = selected['snapshots'][role]
    except (ValueError, TypeError, KeyError, OSError):
        raise HTTPException(status_code=404, detail='Native artifact unavailable or unverified')
    filename = quote(Path(artifact['path']).name, safe='')
    return Response(content=content, media_type='application/octet-stream', headers={
        'Content-Disposition': "attachment; filename*=UTF-8''" + filename,
        'ETag': '"' + artifact['sha256'] + '"',
    })


@router.get("/{design_id}/pae", response_model=Union[PAEData, ScientificViewerMetric])
async def get_pae_data(
    design_id: str,
    max_size: int = Query(200, description="Maximum matrix dimension"),
    session: AsyncSession = Depends(get_session)
):
    """
    Get cached PAE matrix data for heatmap visualization.
    """
    result = await session.execute(select(Design).where(Design.id == design_id))
    design = result.scalar_one_or_none()
    
    if not design:
        raise HTTPException(status_code=404, detail="Design not found")
    
    if not design.pdb_path:
        raise HTTPException(status_code=404, detail="No structure file for this design")
    
    if await scientific_contract_revision(design, session) == 1:
        from services.core_protein_scientific_contract import compute_persisted_pae
        from services.analysis_registry import normalize_pae_matrix_params
        payload, _, _ = await compute_persisted_pae(design, normalize_pae_matrix_params({'max_size':max_size}), session)
        return ScientificViewerMetric.model_validate(payload)

    owner = await session.get(Job, design.job_id)
    if owner and owner.model_id == 'boltz_cp_experimental':
        from services.boltz_scientific_consumer import retained_cp_metric
        return retained_cp_metric(design, owner, 'pae', {'max_size': max_size})

    payload = await _get_cached_design_analysis_payload(
        session,
        design,
        "pae_matrix",
        raw_params={"max_size": max_size},
    )
    if not isinstance(payload, dict):
        raise HTTPException(status_code=500, detail="Cached PAE payload is unavailable")
    return PAEData.model_validate(payload)


class AntibodyData(BaseModel):
    """Aggregate antibody metrics."""
    design_id: str
    cdrs: Dict[str, Optional[str]]
    cdr_lengths: Dict[str, Optional[int]] = {}
    binder_length: Optional[int] = None
    antibody_type: Optional[str] = None
    humanness_score: Optional[float]
    stability_data: Optional[Dict[str, Any]]
    imgt_pdb_url: Optional[str]
    detected_antibody_chains: Optional[str] = None
    framework_regions: Dict[str, Optional[str]] = {}
    binder_chains: Dict[str, str] = {}
    overlay_selections: List[Dict[str, Union[str, int]]] = []


def _build_antibody_overlay_selections(
    design: Design,
    *,
    imgt_url: Optional[str],
    annotation,
    binder_chains: Dict[str, str],
) -> List[Dict[str, Union[str, int]]]:
    if not annotation:
        return []

    chain_metrics = design.chain_metrics if isinstance(design.chain_metrics, dict) else {}
    selections: List[Dict[str, Union[str, int]]] = []
    region_specs = [
        ("H1", "H", getattr(annotation, "cdr_h1_range", None), getattr(annotation, "cdr_h1_seq_range", None)),
        ("H2", "H", getattr(annotation, "cdr_h2_range", None), getattr(annotation, "cdr_h2_seq_range", None)),
        ("H3", "H", getattr(annotation, "cdr_h3_range", None), getattr(annotation, "cdr_h3_seq_range", None)),
        ("L1", "L", getattr(annotation, "cdr_l1_range", None), getattr(annotation, "cdr_l1_seq_range", None)),
        ("L2", "L", getattr(annotation, "cdr_l2_range", None), getattr(annotation, "cdr_l2_seq_range", None)),
        ("L3", "L", getattr(annotation, "cdr_l3_range", None), getattr(annotation, "cdr_l3_seq_range", None)),
    ]

    for region, chain_type, imgt_range, seq_range in region_specs:
        if imgt_url and imgt_range:
            selections.append(
                {
                    "region": region,
                    "chain_id": chain_type,
                    "start_residue_number": int(imgt_range[0]),
                    "end_residue_number": int(imgt_range[1]),
                }
            )
            continue

        chain_id = binder_chains.get(chain_type)
        chain_info = chain_metrics.get(chain_id or "", {}) if chain_id else {}
        residue_numbers = chain_info.get("residue_numbers") if isinstance(chain_info, dict) else None
        if not chain_id or not seq_range or not isinstance(residue_numbers, list):
            continue

        start_idx, end_idx = int(seq_range[0]), int(seq_range[1])
        if start_idx < 0 or end_idx < start_idx or end_idx >= len(residue_numbers):
            continue

        selections.append(
            {
                "region": region,
                "chain_id": str(chain_id),
                "start_residue_number": int(residue_numbers[start_idx]),
                "end_residue_number": int(residue_numbers[end_idx]),
            }
        )

    return selections

@router.get("/{design_id}/antibody", response_model=AntibodyData)
async def get_antibody_data(
    design_id: str,
    session: AsyncSession = Depends(get_session)
):
    """Get cached antibody-specific data (CDRs, overlays, stability)."""
    result = await session.execute(select(Design).where(Design.id == design_id))
    design = result.scalar_one_or_none()
    
    if not design:
        raise HTTPException(status_code=404, detail="Design not found")

    payload = await _get_cached_design_analysis_payload(
        session,
        design,
        "antibody_annotation_pack",
        raw_params={},
    )
    if not isinstance(payload, dict):
        raise HTTPException(status_code=500, detail="Cached antibody payload is unavailable")
    return AntibodyData.model_validate(payload)

@router.get("/{design_id}/pdb-imgt")
async def get_design_imgt_pdb(
    design_id: str,
    session: AsyncSession = Depends(get_session)
):
    """Download the IMGT-renumbered PDB file for a design."""
    result = await session.execute(select(Design).where(Design.id == design_id))
    design = result.scalar_one_or_none()
    
    if not design or not design.pdb_path:
        raise HTTPException(status_code=404, detail="Design not found or no PDB")
    
    pdb_path = resolve_runtime_data_path(design.pdb_path)
    imgt_path = pdb_path.parent / f"{pdb_path.stem}_imgt.pdb"
    
    if not imgt_path.exists():
        raise HTTPException(status_code=404, detail="IMGT renumbered PDB not found")
    
    return FileResponse(
        path=imgt_path,
        filename=f"{design.name}_imgt.pdb",
        media_type="text/plain"
    )

@router.get("/{design_id}/antifold-logits")
async def get_antifold_logits(
    design_id: str,
    session: AsyncSession = Depends(get_session)
):
    """Get AntiFold probability CSV data (if available)."""
    result = await session.execute(select(Design).where(Design.id == design_id))
    design = result.scalar_one_or_none()
    
    if not design or not design.antifold_logits_path:
        raise HTTPException(status_code=404, detail="No AntiFold data for this design")
        
    path = resolve_runtime_data_path(design.antifold_logits_path)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Logits file not found")
        
    return FileResponse(path, media_type="text/csv", filename=f"{design.name}_logits.csv")


# --- Phase 3a: Plotly Analytics Endpoints ---

class ContactMapData(BaseModel):
    """Contact map data for heatmap visualization."""
    design_id: str
    design_name: str
    distance_matrix: List[List[float]]  # 2D distance matrix
    residue_numbers: List[int]
    chain_ids: List[str]
    size: int


@router.get("/{design_id}/contact-map", response_model=ContactMapData)
async def get_contact_map(
    design_id: str,
    max_size: int = Query(400, description="Maximum matrix dimension"),
    session: AsyncSession = Depends(get_session)
):
    """
    Get Cα-Cα distance matrix for contact map visualization.
    
    Computes pairwise distances between all Cα atoms in the structure.
    Large structures are automatically downsampled for rendering performance.
    """
    result = await session.execute(select(Design).where(Design.id == design_id))
    design = result.scalar_one_or_none()
    
    if not design:
        raise HTTPException(status_code=404, detail="Design not found")
    
    if not design.pdb_path:
        raise HTTPException(status_code=404, detail="No structure file for this design")
    
    structure_path = resolve_runtime_data_path(design.pdb_path)
    if not structure_path.exists():
        raise HTTPException(status_code=404, detail="Structure file not found on disk")
    
    payload = await _get_cached_design_analysis_payload(
        session,
        design,
        "contact_map",
        {"max_size": max_size},
    )
    if not isinstance(payload, dict):
        raise HTTPException(status_code=500, detail="Cached contact-map payload is unavailable")
    return ContactMapData.model_validate(payload)


class ChainPairIptmData(BaseModel):
    """Chain-pair iPTM matrix data."""
    design_id: str
    design_name: str
    chain_ids: List[str]
    iptm_matrix: List[List[Optional[float]]]  # NxN matrix
    size: int


@router.get("/{design_id}/chain-iptm", response_model=ChainPairIptmData)
async def get_chain_pair_iptm(
    design_id: str,
    session: AsyncSession = Depends(get_session)
):
    """
    Get chain-pair iPTM matrix for interface quality visualization.
    
    Returns the NxN matrix of interface pTM scores between all chain pairs,
    already stored from Boltz2/AF3 predictions.
    """
    result = await session.execute(select(Design).where(Design.id == design_id))
    design = result.scalar_one_or_none()
    
    if not design:
        raise HTTPException(status_code=404, detail="Design not found")
    owner = await session.get(Job, design.job_id)
    if owner and owner.model_id in ('boltz', 'boltz2', 'boltz_cp_experimental') and (
            revision_for_job(owner) == 1 or owner.model_id == 'boltz_cp_experimental'):
        native = await get_chain_metrics(design_id, session)
        if isinstance(native, ScientificChainMetric):
            native_keys = [str(c.native_asym_id) for c in native.chain_index_map]
            return ChainPairIptmData(design_id=design.id, design_name=design.name,
                chain_ids=[c.chain_id for c in native.chain_index_map], size=len(native_keys),
                iptm_matrix=[[native.pair_chains_iptm[r][c] for c in native_keys] for r in native_keys])
        raise HTTPException(status_code=409, detail='native chain identity mapping unavailable')
    contract = resolve_result_contract(review_profile_id=design.review_profile_id)
    if "complex_interface_metrics" not in contract.viewer_capabilities:
        raise HTTPException(
            status_code=409,
            detail="chain-pair interface metrics are not allowed by this review profile",
        )
    
    pair_data = _normalize_chain_matrix(design.pair_chains_iptm)
    chains_ptm = _normalize_chain_scalar_map(design.chains_ptm)

    if not pair_data and not chains_ptm:
        raise HTTPException(status_code=404, detail="No chain-pair iPTM data for this design")

    # Get all chain indices from matrix rows/cols and diagonal chain pTM entries.
    chain_idx_set = set(chains_ptm.keys())
    for row_idx, row in pair_data.items():
        chain_idx_set.add(row_idx)
        chain_idx_set.update(row.keys())

    chain_indices = sorted(chain_idx_set, key=lambda x: int(x) if x.isdigit() else x)
    n = len(chain_indices)
    
    # Build symmetric matrix
    iptm_matrix = []
    for i in chain_indices:
        row = []
        for j in chain_indices:
            if i == j:
                # Diagonal: use chains_ptm if available
                if i in chains_ptm:
                    row.append(chains_ptm.get(i))
                else:
                    row.append(None)
            else:
                # Off-diagonal: get from pair_chains_iptm
                val = None
                if i in pair_data and j in pair_data[i]:
                    val = pair_data[i][j]
                elif j in pair_data and i in pair_data[j]:
                    val = pair_data[j][i]  # Symmetric
                row.append(val)
        iptm_matrix.append(row)
    
    # Convert chain indices to friendly names if possible
    chain_labels = [_chain_label(c) for c in chain_indices]
    
    return ChainPairIptmData(
        design_id=design.id,
        design_name=design.name,
        chain_ids=chain_labels,
        iptm_matrix=iptm_matrix,
        size=n
    )


@router.get("/export/fasta")
async def export_fasta(
    job_id: str = Query(...),
    mode: str = Query("binder", description="binder or cdr"),
    session: AsyncSession = Depends(get_session),
):
    """Export binder or CDR sequences as FASTA for all designs in a job."""
    from fastapi.responses import PlainTextResponse

    result = await session.execute(
        select(Design).where(Design.job_id == job_id)
    )
    designs = result.scalars().all()
    if not designs:
        raise HTTPException(status_code=404, detail="No designs found for this job")

    job_result = await session.execute(select(Job).where(Job.id == job_id))
    job_obj = job_result.scalar_one_or_none()

    lines: list[str] = []
    for d in designs:
        contract = resolve_result_contract(review_profile_id=d.review_profile_id)
        manifest = build_review_artifact_manifest(d)
        roles_value = manifest.get("roles")
        roles = dict(roles_value) if isinstance(roles_value, dict) else {}
        if "antibody_backbone_metrics" not in contract.viewer_capabilities or roles.get("has_binder") is not True:
            continue

        name_lower = (d.name or "").lower()
        if "normalized_target" in name_lower or "target" == name_lower:
            continue

        if mode == "cdr":
            cdr_parts: list[tuple[str, str]] = []
            for label, attr in [("CDR-H1", "cdr_h1"), ("CDR-H2", "cdr_h2"), ("CDR-H3", "cdr_h3"),
                                ("CDR-L1", "cdr_l1"), ("CDR-L2", "cdr_l2"), ("CDR-L3", "cdr_l3")]:
                val = getattr(d, attr, None)
                if isinstance(val, str) and val.strip():
                    cdr_parts.append((label, val.strip()))
            if cdr_parts:
                header_annot = " ".join(f"{lbl}={seq}" for lbl, seq in cdr_parts)
                lines.append(f">{d.name} {header_annot}")
                lines.append("".join(seq for _, seq in cdr_parts))
                continue

        seq = _compute_binder_sequence_response_value(d)
        detected_binder_chains = {
            chain_id.strip()
            for chain_id in str(getattr(d, "detected_antibody_chains", "") or "").split(",")
            if chain_id.strip()
        }
        if d.pdb_path and detected_binder_chains:
            try:
                structure_path = resolve_runtime_data_path(d.pdb_path)
                if structure_path.exists():
                    sequences = extract_sequence_from_pdb(str(structure_path))
                    binder_seqs = [
                        sequences[cid].strip()
                        for cid in detected_binder_chains
                        if isinstance(sequences.get(cid), str) and sequences[cid].strip()
                    ]
                    if binder_seqs:
                        seq = "|".join(binder_seqs)
            except Exception:
                pass
        if seq:
            chains = seq.split("|")
            if len(chains) > 1:
                for idx, chain in enumerate(chains):
                    if chain.strip():
                        lines.append(f">{d.name}_chain{idx + 1}")
                        lines.append(chain.strip())
            else:
                lines.append(f">{d.name}")
                lines.append(seq.strip())

    if not lines:
        raise HTTPException(status_code=404, detail="No sequences could be extracted")

    job_name = ((job_obj.name if job_obj else None) or "designs").replace(" ", "_")
    filename = f"{job_name}_{mode}_sequences.fasta"

    return PlainTextResponse(
        "\n".join(lines) + "\n",
        media_type="text/plain",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
