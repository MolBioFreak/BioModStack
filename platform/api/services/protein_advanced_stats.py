"""Advanced protein statistics pack backed exclusively by BioModStack Stats Toolkit.

Zero duplicate local statistical math: every mixed-effects model, bootstrap interval,
permutation test, distribution divergence, Wilcoxon signed-rank test, paired t-test,
BH-FDR adjustment, ROC/PR classification benchmark, hypergeometric enrichment,
logistic regression, robust linear model, and job-level median delegates to
StatsToolkitClient.run_tool in the shared BMS workspace.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass
from itertools import combinations
from typing import Any, Literal, Mapping

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from database import Design, Job, ProjectJobCard
from services.project_report import report_scope, invoke_child
from services.stats_toolkit_client import (
    STATS_TOOLKIT_UNAVAILABLE_REASON,
    StatsToolkitClient,
    StatsToolkitError,
    StatsToolkitUnavailableError,
    StatsToolkitValidationError,
    get_stats_toolkit_client,
)

PROTEIN_STATS_REQUIRED_TOOLS: tuple[str, ...] = (
    "models.linear_mixed_effects",
    "inference.bootstrap_interval",
    "inference.permutation_test",
    "inference.distribution_comparison",
    "inference.wilcoxon_signed_rank",
    "inference.paired_t",
    "inference.adjust_p_values",
    "ranking.classification_metrics",
    "inference.hypergeometric_enrichment",
    "models.logistic_regression",
    "models.robust_linear",
    "descriptive.summary",
    "inference.factorial_anova",
)

_METRIC_ALIASES: dict[str, str] = {
    "ipsae_t2b": "ipsae_target_to_binder",
    "ipsae_b2t": "ipsae_binder_to_target",
    "min_ipsae": "ipsae_min",
    "boltz2_min_ipsae": "ipsae_min",
    "pDockQ": "pdockq",
    "pDockQ2": "pdockq2",
    "LIS": "lis",
}

METRIC_METADATA: dict[str, dict[str, Any]] = {
    "iptm": {
        "label": "ipTM",
        "lower_is_better": False,
        "provenance_note": None,
    },
    "ptm": {
        "label": "pTM",
        "lower_is_better": False,
        "provenance_note": None,
    },
    "conf_score": {
        "label": "Confidence Score",
        "lower_is_better": False,
        "provenance_note": None,
    },
    "score": {
        "label": "Score",
        "lower_is_better": False,
        "provenance_note": None,
    },
    "plddt": {
        "label": "pLDDT",
        "lower_is_better": False,
        "provenance_note": None,
    },
    "rmsd": {
        "label": "RMSD",
        "lower_is_better": True,
        "provenance_note": None,
    },
    "pae": {
        "label": "PAE",
        "lower_is_better": True,
        "provenance_note": None,
    },
    "ipsae": {
        "label": "ipSAE",
        "lower_is_better": False,
        "provenance_note": "Interface predicted aligned error score (Dunbrack ipSAE; higher indicates stronger predicted interface).",
    },
    "ipsae_target_to_binder": {
        "label": "ipSAE (Target -> Binder)",
        "lower_is_better": False,
        "provenance_note": "Directional ipSAE aligned on target chains and scored over binder chains (alias: ipsae_t2b).",
    },
    "ipsae_binder_to_target": {
        "label": "ipSAE (Binder -> Target)",
        "lower_is_better": False,
        "provenance_note": "Directional ipSAE aligned on binder chains and scored over target chains (alias: ipsae_b2t).",
    },
    "complex_ipde": {
        "label": "Complex iPDE",
        "lower_is_better": True,
        "provenance_note": (
            "Boltz-2 reports native interface PDE (complex_ipde), whereas Protenix and OpenDDE "
            "populate this column with global predicted distance error (gpde); verify producer_model_id "
            "before pooling across predictors."
        ),
    },
    "pair_iptm_AB": {
        "label": "Chain-Pair ipTM (A,B)",
        "lower_is_better": False,
        "provenance_note": (
            "Off-diagonal chain-pair ipTM extracted from pair_chains_iptm (defaults to chain_pair=(0, 1); "
            "returns null for monomers, 1x1 matrices, or out-of-bounds indices)."
        ),
    },
    "ipsae_min": {"label": "ipSAE (min)", "lower_is_better": False, "provenance_note": "Minimum directional ipSAE across interface directions."},
    "pdockq": {"label": "pDockQ", "lower_is_better": False, "provenance_note": None},
    "pdockq2": {"label": "pDockQ2", "lower_is_better": False, "provenance_note": None},
    "lis": {"label": "LIS", "lower_is_better": False, "provenance_note": "Local Interaction Score across predicted interface."},
    "ranking_score": {"label": "Ranking Score", "lower_is_better": False, "provenance_note": None},
    "buried_sasa": {"label": "Buried SASA", "lower_is_better": False, "provenance_note": None},
    "interface_ddg": {"label": "Interface ddG", "lower_is_better": True, "provenance_note": None},
}

_METRIC_CANDIDATES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "iptm": (("iptm", "protein_iptm", "ligand_iptm"), ("iptm", "i_ptm", "protein_iptm", "ligand_iptm")),
    "ptm": (("ptm",), ("ptm", "pTM")),
    "conf_score": (("conf_score",), ("conf_score", "confidence_score", "ranking_score")),
    "score": (
        ("mpnn_score", "conf_score", "affinity_score", "ppiflow_objective_score"),
        ("score", "ranking_score", "confidence_score", "mpnn_score"),
    ),
    "plddt": (
        ("plddt_overall", "complex_iplddt", "plddt_binder"),
        ("plddt_overall", "plddt_mean", "plddt", "complex_plddt"),
    ),
    "rmsd": (
        ("rmsd_overall", "rmsd_binder", "maturation_rmsd"),
        ("rmsd_overall", "rmsd", "filter_rmsd", "rmsd_binder"),
    ),
    "pae": (
        ("pae_interaction", "pae_overall"),
        ("pae_interaction", "pae_overall", "i_pae", "pae"),
    ),
    "ipsae": (
        ("ipsae",),
        ("ipsae", "ipSAE", "ipsae_max"),
    ),
    "ipsae_target_to_binder": (
        ("ipsae_target_to_binder",),
        ("ipsae_target_to_binder", "ipsae_t2b"),
    ),
    "ipsae_binder_to_target": (
        ("ipsae_binder_to_target",),
        ("ipsae_binder_to_target", "ipsae_b2t"),
    ),
    "complex_ipde": (
        ("complex_ipde",),
        ("complex_ipde", "ipde", "gpde"),
    ),
    "pair_iptm_AB": (
        ("pair_chains_iptm",),
        ("pair_chains_iptm", "chain_pair_iptm"),
    ),
    "ipsae_min": (("ipsae_min",), ("ipsae_min", "boltz2_min_ipsae", "min_ipsae")),
    "pdockq": (("pdockq",), ("pdockq", "boltz2_pdockq", "pDockQ")),
    "pdockq2": (("pdockq2",), ("pdockq2", "boltz2_pdockq2", "pDockQ2")),
    "lis": (("lis",), ("lis", "boltz2_lis", "LIS")),
    "ranking_score": (("ranking_score", "conf_score"), ("ranking_score", "confidence_score")),
    "buried_sasa": (("buried_sasa",), ("buried_sasa", "dSASA", "dsasa")),
    "interface_ddg": (("interface_ddg",), ("interface_ddg", "dG_separated", "ddg")),
}

_SEED_NUM_RE = re.compile(
    r"(?:^|[/_.-])seed(?:_(-?[0-9]+)|-(-?[0-9]+)|([0-9]+))(?:$|[/_.-])",
    re.IGNORECASE,
)
_SEED_ALNUM_RE = re.compile(r"(?:^|[/_.-])seed[_-]([A-Za-z0-9]+)(?:$|[/_.-])", re.IGNORECASE)
_BACKBONE_RE = re.compile(r"(?:^|[/_.-])backbone[_-]?([A-Za-z0-9]+)(?:$|[/_.-])", re.IGNORECASE)


class ProteinStatsNotFoundError(LookupError):
    """Raised when a referenced BMS Job does not exist."""


class ProteinStatsInputError(ValueError):
    """Raised when caller request inputs are structurally invalid."""


# ---------------------------------------------------------------------------
# Request & Response Contracts (CONTRACTS_ADVANCED_STATS.md)
# ---------------------------------------------------------------------------


class MetricCatalogEntry(BaseModel):
    metric: str
    label: str
    lower_is_better: bool
    provenance_note: str | None = None
    aliases: list[str] = Field(default_factory=list)


class CapabilitiesResponse(BaseModel):
    stats_toolkit_status: Literal["ready", "unavailable"]
    reason: str | None = None
    available_tools: list[str] = Field(default_factory=list)
    missing_tools: list[str] = Field(default_factory=list)
    metrics_catalog: list[MetricCatalogEntry] = Field(default_factory=list)


class EnsembleInferenceRequest(BaseModel):
    job_ids: list[str] = Field(..., min_length=1)
    reference_job_id: str | None = None
    metric: str = "iptm"
    chain_pair: tuple[int, int] | None = None
    random_effect: Literal["seed", "parent_design", "none"] = "seed"
    n_bootstrap: int = Field(default=1000, ge=2, le=50000)
    n_permutations: int = Field(default=1000, ge=1, le=50000)
    alpha: float = Field(default=0.05, gt=0.0, lt=1.0)


class BootstrapCIResult(BaseModel):
    estimate: float
    ci_low: float
    ci_high: float
    statistic: str = "median"
    stats_run: dict[str, Any] = Field(default_factory=dict)


class EnsembleGroupSummary(BaseModel):
    job_id: str
    job_name: str
    n_observations: int
    n_clusters: int
    bootstrap_ci: BootstrapCIResult | None = None


class MixedEffectsSummary(BaseModel):
    status: Literal["completed", "skipped", "unavailable"]
    reason: str | None = None
    fixed_effects: list[dict[str, Any]] = Field(default_factory=list)
    random_effect_variance: float | None = None
    residual_variance: float | None = None
    icc: float | None = None
    raw_result: dict[str, Any] = Field(default_factory=dict)
    stats_run: dict[str, Any] | None = None


class PairwiseComparisonSummary(BaseModel):
    job_id: str
    job_name: str
    permutation_p: float | None = None
    permutation_fdr_q: float | None = None
    effect_diff: float | None = None
    wasserstein_distance: float | None = None
    ks_statistic: float | None = None
    ks_p: float | None = None
    js_divergence: float | None = None
    stats_runs: dict[str, dict[str, Any] | None] = Field(default_factory=dict)


class EnsembleInferenceResponse(BaseModel):
    stats_toolkit_status: Literal["ready", "partial", "unavailable"]
    reason: str | None = None
    metric: str
    reference_job_id: str
    random_effect: Literal["seed", "parent_design", "none"]
    groups: list[EnsembleGroupSummary] = Field(default_factory=list)
    mixed_effects: MixedEffectsSummary
    pairwise_vs_reference: list[PairwiseComparisonSummary] = Field(default_factory=list)
    tools_invoked: list[str] = Field(default_factory=list)


class PairedCompareEntry(BaseModel):
    pair_id: str
    job_id_a: str | None = None
    job_id_b: str | None = None
    value_a: float | None = None
    value_b: float | None = None
    outgroup_job_id: str | None = None
    outgroup_value: float | None = None


class PairedCompareRequest(BaseModel):
    label_a: str = "Condition A"
    label_b: str = "Condition B"
    metric: str = "iptm"
    chain_pair: tuple[int, int] | None = None
    pairs: list[PairedCompareEntry] = Field(..., min_length=1)
    n_bootstrap: int = Field(default=1000, ge=2, le=50000)
    alpha: float = Field(default=0.05, gt=0.0, lt=1.0)
    outgroup_reference_value: float | None = None
    outgroup_tolerance: float = Field(default=0.05, ge=0.0)
    force_refresh: bool = False


class ResolvedPairPoint(BaseModel):
    pair_id: str
    value_a: float
    value_b: float
    delta: float
    outgroup_value: float | None = None
    delta_a_vs_outgroup: float | None = None
    delta_b_vs_outgroup: float | None = None
    polarity: Literal["ancestral_retained", "derived_a", "derived_b", "divergent_both"] | None = None


class WilcoxonSummary(BaseModel):
    status: Literal["completed", "skipped", "unavailable"] = "completed"
    reason: str | None = None
    statistic: float | None = None
    p_value: float | None = None
    raw_result: dict[str, Any] = Field(default_factory=dict)
    stats_run: dict[str, Any] | None = None


class PairedTSummary(BaseModel):
    status: Literal["completed", "skipped", "unavailable"] = "completed"
    reason: str | None = None
    statistic: float | None = None
    p_value: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None
    raw_result: dict[str, Any] = Field(default_factory=dict)
    stats_run: dict[str, Any] | None = None


class DeltaBootstrapCISummary(BaseModel):
    status: Literal["completed", "skipped", "unavailable"] = "completed"
    reason: str | None = None
    estimate: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None
    stats_run: dict[str, Any] | None = None


class PairedCompareResponse(BaseModel):
    analysis_run_id: str | None = None
    cache_hit: bool = False
    stats_toolkit_status: Literal["ready", "partial", "unavailable"]
    reason: str | None = None
    label_a: str
    label_b: str
    metric: str
    n_pairs: int
    pairs: list[ResolvedPairPoint] = Field(default_factory=list)
    wilcoxon: WilcoxonSummary | None = None
    paired_t: PairedTSummary | None = None
    delta_bootstrap_ci: DeltaBootstrapCISummary | None = None
    tools_invoked: list[str] = Field(default_factory=list)


class CalibrationRecordInput(BaseModel):
    record_id: str
    label_positive: bool | None = None
    assay_value: float | None = None
    category: str | None = None
    group: str | None = None
    job_id: str | None = None
    seed: str | None = None
    metrics: dict[str, float | None] = Field(default_factory=dict)


class CalibrationScreeningRequest(BaseModel):
    positive_job_ids: list[str] = Field(default_factory=list)
    negative_job_ids: list[str] = Field(default_factory=list)
    records: list[CalibrationRecordInput] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=lambda: ["iptm", "ptm", "conf_score"])
    chain_pair: tuple[int, int] | None = None
    exclude_groups: list[str] = Field(default_factory=list)
    aggregation_unit: Literal["design_sample", "job_median", "seed_mean"] = "design_sample"
    enrichment_category: str | None = None
    top_k_fraction: float = Field(default=0.2, gt=0.0, le=1.0)
    regression_metric: str | None = None
    alpha: float = Field(default=0.05, gt=0.0, lt=1.0)
    force_refresh: bool = False


class ClassificationMetricEntry(BaseModel):
    metric: str
    roc_auc: float | None = None
    roc_auc_ci_low: float | None = None
    roc_auc_ci_high: float | None = None
    pr_auc: float | None = None
    youden_j: float | None = None
    optimal_threshold: float | None = None
    inverted_for_roc: bool = False
    enrichment_factors: dict[str, float] = Field(default_factory=dict)
    raw_result: dict[str, Any] = Field(default_factory=dict)
    stats_run: dict[str, Any] = Field(default_factory=dict)


class EnrichmentSummary(BaseModel):
    status: Literal["completed", "skipped", "unavailable"]
    reason: str | None = None
    category: str | None = None
    p_value: float | None = None
    fold_enrichment: float | None = None
    raw_result: dict[str, Any] = Field(default_factory=dict)
    stats_run: dict[str, Any] | None = None


class LogisticRegressionSummary(BaseModel):
    status: Literal["completed", "skipped", "unavailable"]
    reason: str | None = None
    odds_ratios: list[dict[str, Any]] = Field(default_factory=list)
    raw_result: dict[str, Any] = Field(default_factory=dict)
    stats_run: dict[str, Any] | None = None


class RobustLinearSummary(BaseModel):
    status: Literal["completed", "skipped", "unavailable"]
    reason: str | None = None
    metric: str | None = None
    slope: float | None = None
    intercept: float | None = None
    raw_result: dict[str, Any] = Field(default_factory=dict)
    stats_run: dict[str, Any] | None = None


class CalibrationScreeningResponse(BaseModel):
    analysis_run_id: str | None = None
    cache_hit: bool = False
    stats_toolkit_status: Literal["ready", "partial", "unavailable"]
    reason: str | None = None
    n_total: int
    n_positive: int
    n_negative: int
    aggregation_unit: Literal["design_sample", "job_median", "seed_mean"] = "design_sample"
    excluded_groups: list[str] = Field(default_factory=list)
    roc_overlay_stats_run: dict[str, Any] | None = None
    classification_leaderboard: list[ClassificationMetricEntry] = Field(default_factory=list)
    enrichment: EnrichmentSummary
    logistic_regression: LogisticRegressionSummary
    robust_linear: RobustLinearSummary
    tools_invoked: list[str] = Field(default_factory=list)


class FactorialCellSpec(BaseModel):
    job_id: str
    row_factor: str
    col_factor: str
    expected_positive: bool | None = None
    subgroup: str | None = None
    label: str | None = None


class FactorialMatrixRequest(BaseModel):
    project_id: str | None = None
    factor_rows: list[FactorialCellSpec] = Field(..., min_length=1)
    metric: str = "ipsae"
    chain_pair: tuple[int, int] | None = None
    aggregation_unit: Literal["seed_mean", "design_sample", "job_median"] = "seed_mean"
    anova_subgrid_rows: list[str] | None = None
    anova_subgrid_cols: list[str] | None = None
    pca_n_clusters: int = Field(default=4, ge=2, le=10)
    contrasts: list[tuple[str, str, str]] | None = None
    workspace_id: str | None = None
    alpha: float = Field(default=0.05, gt=0.0, lt=1.0)
    calibration_threshold: float | None = None
    calibration_gray_margin: float | None = Field(default=None, ge=0.0)
    force_refresh: bool = False


class FactorialMatrixCell(BaseModel):
    row_factor: str
    col_factor: str
    job_id: str
    job_ids: list[str] = Field(default_factory=list)
    label: str | None = None
    expected_positive: bool | None = None
    subgroup: str | None = None
    n_designs: int = 0
    n_seeds: int = 0
    n_units: int = 0
    mean: float | None = None
    median: float | None = None
    std: float | None = None
    iqr: float | None = None
    q1: float | None = None
    q3: float | None = None
    min: float | None = None
    max: float | None = None
    summary_value: float | None = None
    seed_means: list[float] = Field(default_factory=list)
    seed_min: float | None = None
    seed_max: float | None = None
    seed_iqr: float | None = None
    seed_values: list[float] | None = None
    calibration_band: Literal["above", "gray_zone", "below"] | None = None


class SuggestFactorTableRequest(BaseModel):
    project_id: str
    job_ids: list[str] | None = None
    include_completed_only: bool = True


class SuggestedFactorRow(BaseModel):
    job_id: str
    row_factor: str
    col_factor: str
    label: str | None = None
    expected_positive: bool | None = None


class SuggestFactorTableResponse(BaseModel):
    project_id: str
    suggested_rows: list[SuggestedFactorRow] = Field(default_factory=list)
    row_factors: list[str] = Field(default_factory=list)
    col_factors: list[str] = Field(default_factory=list)
    unmatched_job_ids: list[str] = Field(default_factory=list)
    strategy: str = "none"
    confidence_note: str = ""


class AnovaSubgridInfo(BaseModel):
    rows: list[str] = Field(default_factory=list)
    cols: list[str] = Field(default_factory=list)
    dropped_rows: list[str] = Field(default_factory=list)
    dropped_cols: list[str] = Field(default_factory=list)
    selection_mode: Literal["full", "explicit", "auto_largest_complete", "none"] = "none"
    n_cells: int = 0
    n_observations: int = 0
    design_columns: int = 0
    df_resid: int = 0


class FactorialAnovaSummary(BaseModel):
    status: Literal["completed", "skipped", "unavailable"]
    reason: str | None = None
    anova_table: list[dict[str, Any]] = Field(default_factory=list)
    cell_summaries: list[dict[str, Any]] = Field(default_factory=list)
    marginal_summaries: list[dict[str, Any]] = Field(default_factory=list)
    residual_degrees_of_freedom: int | None = None
    raw_result: dict[str, Any] = Field(default_factory=dict)
    stats_run: dict[str, Any] | None = None


class FactorialPcaSummary(BaseModel):
    status: Literal["completed", "skipped", "unavailable"]
    reason: str | None = None
    row_labels: list[str] = Field(default_factory=list)
    feature_names: list[str] = Field(default_factory=list)
    dropped_cols: list[str] = Field(default_factory=list)
    group_labels: list[str] = Field(default_factory=list)
    explained_variance_ratio: list[float] = Field(default_factory=list)
    scores: list[list[float]] = Field(default_factory=list)
    loadings: list[list[float]] = Field(default_factory=list)
    group_summaries: list[dict[str, Any]] = Field(default_factory=list)
    raw_result: dict[str, Any] = Field(default_factory=dict)
    stats_run: dict[str, Any] | None = None


class FactorialClusterEntry(BaseModel):
    cluster_id: int
    size: int
    medoid_index: int
    medoid_label: str | None = None
    mean_intra_distance: float | None = None
    member_indices: list[int] = Field(default_factory=list)
    member_labels: list[str] = Field(default_factory=list)


class FactorialClusteringSummary(BaseModel):
    status: Literal["completed", "skipped", "unavailable"]
    reason: str | None = None
    row_labels: list[str] = Field(default_factory=list)
    n_clusters: int = 0
    labels: list[int] = Field(default_factory=list)
    clusters: list[FactorialClusterEntry] = Field(default_factory=list)
    silhouette_mean: float | None = None
    mds_coordinates: list[list[float]] = Field(default_factory=list)
    raw_result: dict[str, Any] = Field(default_factory=dict)
    stats_run: dict[str, Any] | None = None


class FactorialContrastEntry(BaseModel):
    contrast_id: str
    row_a: str
    row_b: str
    col_factor: str
    status: Literal["completed", "skipped", "unavailable"] = "completed"
    reason: str | None = None
    n_a: int = 0
    n_b: int = 0
    median_a: float | None = None
    median_b: float | None = None
    u_statistic: float | None = None
    p_value: float | None = None
    fdr_q: float | None = None
    significant: bool | None = None
    cliffs_delta: float | None = None
    rank_biserial_correlation: float | None = None
    stats_run: dict[str, Any] | None = None


class FactorialContrastsSummary(BaseModel):
    status: Literal["completed", "skipped", "unavailable"]
    reason: str | None = None
    items: list[FactorialContrastEntry] = Field(default_factory=list)
    stats_run: dict[str, Any] | None = None


class FactorialMatrixResponse(BaseModel):
    analysis_run_id: str | None = None
    cache_hit: bool = False
    stats_toolkit_status: Literal["ready", "partial", "unavailable"]
    reason: str | None = None
    project_id: str | None = None
    metric: str
    aggregation_unit: Literal["seed_mean", "design_sample", "job_median"]
    row_levels: list[str] = Field(default_factory=list)
    col_levels: list[str] = Field(default_factory=list)
    matrix_cells: list[FactorialMatrixCell] = Field(default_factory=list)
    summary_stats_run: dict[str, Any] | None = None
    anova_subgrid: AnovaSubgridInfo = Field(default_factory=AnovaSubgridInfo)
    factorial_anova: FactorialAnovaSummary
    pca: FactorialPcaSummary
    clustering: FactorialClusteringSummary
    contrasts: FactorialContrastsSummary
    tools_invoked: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Internal Helpers (DB extraction, cluster parsing, Toolkit provenance)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _ResolvedCalibrationRecord:
    record_id: str
    label_positive: bool | None
    assay_value: float | None
    category: str | None
    metrics: dict[str, float]


def _safe_finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _deterministic_seed(*parts: str) -> int:
    joined = "|" .join(parts)
    digest = hashlib.sha256(joined.encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


def _normalize_stats_run(run_ref: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(run_ref, Mapping):
        return {}
    normalized: dict[str, Any] = {
        "run_id": run_ref.get("run_id"),
        "workspace_id": run_ref.get("workspace_id"),
        "tool_id": run_ref.get("tool_id"),
        "method_version": run_ref.get("method_version"),
    }
    if run_ref.get("tool_version") is not None:
        normalized["tool_version"] = run_ref.get("tool_version")
    return normalized


def _record_tool_invoked(tools_invoked: list[str], tool_id: str) -> None:
    if tool_id not in tools_invoked:
        tools_invoked.append(tool_id)


def _scalar_design_query():
    return select(Design).options(
        defer(Design.pae_matrix, raiseload=True),
        defer(Design.stability_data, raiseload=True),
        defer(Design.residue_plddt, raiseload=True),
        defer(Design.chain_metrics, raiseload=True),
    )


async def _load_job_and_designs(
    session: AsyncSession,
    job_id: str,
    *,
    include_children: bool = True,
) -> tuple[Job, list[Design]]:
    job = (await session.execute(select(Job).where(Job.id == job_id))).scalar_one_or_none()
    if job is None:
        raise ProteinStatsNotFoundError(f"Job not found: {job_id}")

    target_job_ids = [job_id]
    if include_children:
        child_ids = (await session.execute(select(Job.id).where(Job.parent_job_id == job_id))).scalars().all()
        target_job_ids.extend(str(cid) for cid in child_ids)

    designs = list(
        (
            await session.execute(
                _scalar_design_query()
                .where(Design.job_id.in_(target_job_ids))
                .order_by(Design.created_at, Design.name, Design.id)
            )
        ).scalars().all()
    )
    return job, designs


def normalize_metric_name(metric: str) -> str:
    """Resolve known metric aliases (e.g. ipsae_t2b -> ipsae_target_to_binder)."""
    key = (metric or "").strip()
    return _METRIC_ALIASES.get(key, key)


def is_lower_is_better_metric(metric: str) -> bool:
    """Return True when smaller values indicate better quality for this metric."""
    canonical = normalize_metric_name(metric)
    meta = METRIC_METADATA.get(canonical)
    return bool(meta.get("lower_is_better")) if isinstance(meta, Mapping) else False


def _metric_display_label(metric: str, *, inverted: bool = False) -> str:
    canonical = normalize_metric_name(metric)
    meta = METRIC_METADATA.get(canonical)
    base = str(meta["label"]) if isinstance(meta, Mapping) and meta.get("label") else (metric or canonical)
    label = f"-{base} (inverted)" if inverted else base
    return label[:200]


def _build_metrics_catalog() -> list[MetricCatalogEntry]:
    aliases_by_canonical: dict[str, list[str]] = {}
    for alias, canonical in _METRIC_ALIASES.items():
        aliases_by_canonical.setdefault(canonical, []).append(alias)
    catalog: list[MetricCatalogEntry] = []
    for metric_key, meta in METRIC_METADATA.items():
        catalog.append(
            MetricCatalogEntry(
                metric=metric_key,
                label=str(meta["label"]),
                lower_is_better=bool(meta["lower_is_better"]),
                provenance_note=meta.get("provenance_note"),
                aliases=list(aliases_by_canonical.get(metric_key, [])),
            )
        )
    return catalog


def _lookup_chain_pair_entry(raw: Any, i: int, j: int) -> float | None:
    if isinstance(raw, list):
        if len(raw) < 2 or i >= len(raw) or j >= len(raw):
            return None
        row_i = raw[i]
        if isinstance(row_i, (list, tuple)) and j < len(row_i):
            val = _safe_finite_float(row_i[j])
            if val is not None:
                return val
        row_j = raw[j]
        if isinstance(row_j, (list, tuple)) and i < len(row_j):
            return _safe_finite_float(row_j[i])
        return None

    if isinstance(raw, Mapping):
        if not raw:
            return None
        distinct_keys: set[str] = set()
        for rk, rv in raw.items():
            distinct_keys.add(str(rk))
            if isinstance(rv, Mapping):
                distinct_keys.update(str(ck) for ck in rv.keys())
            elif isinstance(rv, (list, tuple)):
                distinct_keys.update(str(idx) for idx in range(len(rv)))
        if len(distinct_keys) < 2:
            return None

        def _get_cell(row_idx: int, col_idx: int) -> float | None:
            row_obj = raw.get(str(row_idx))
            if row_obj is None:
                row_obj = raw.get(row_idx)
            if isinstance(row_obj, Mapping):
                val = row_obj.get(str(col_idx))
                if val is None:
                    val = row_obj.get(col_idx)
                return _safe_finite_float(val)
            if isinstance(row_obj, (list, tuple)) and 0 <= col_idx < len(row_obj):
                return _safe_finite_float(row_obj[col_idx])
            return None

        direct = _get_cell(i, j)
        if direct is not None:
            return direct
        return _get_cell(j, i)

    return None


def _extract_pair_chains_iptm(
    design: Any,
    conf_map: Mapping[str, Any],
    *,
    chain_pair: tuple[int, int] | None = None,
) -> float | None:
    """Extract normalized off-diagonal pair_chains_iptm for Boltz-2 dicts and Protenix lists."""
    pair = chain_pair if chain_pair is not None else (0, 1)
    if len(pair) != 2:
        return None
    i, j = int(pair[0]), int(pair[1])
    if i < 0 or j < 0 or i == j:
        return None

    candidates = (
        getattr(design, "pair_chains_iptm", None),
        conf_map.get("pair_chains_iptm"),
        conf_map.get("chain_pair_iptm"),
    )
    for raw in candidates:
        if raw is None:
            continue
        val = _lookup_chain_pair_entry(raw, i, j)
        if val is not None:
            return val
    return None


def extract_design_metric(
    design: Any,
    metric: str,
    *,
    chain_pair: tuple[int, int] | None = None,
) -> float | None:
    """Extract a finite numeric metric from a BMS Design row or confidence payload."""
    raw_key = (metric or "").strip()
    if not raw_key:
        return None
    key = normalize_metric_name(raw_key)

    confidence = getattr(design, "confidence_metrics", None)
    conf_map = confidence if isinstance(confidence, Mapping) else {}

    if key == "pair_iptm_AB":
        return _extract_pair_chains_iptm(design, conf_map, chain_pair=chain_pair)

    if key in _METRIC_CANDIDATES:
        attr_names, conf_keys = _METRIC_CANDIDATES[key]
        for attr in attr_names:
            val = _safe_finite_float(getattr(design, attr, None))
            if val is not None:
                return val
        for ckey in conf_keys:
            val = _safe_finite_float(conf_map.get(ckey))
            if val is not None:
                return val
        return None

    direct = _safe_finite_float(getattr(design, raw_key, None))
    if direct is not None:
        return direct
    if key != raw_key:
        direct_canonical = _safe_finite_float(getattr(design, key, None))
        if direct_canonical is not None:
            return direct_canonical
    conf_val = _safe_finite_float(conf_map.get(raw_key))
    if conf_val is not None:
        return conf_val
    return _safe_finite_float(conf_map.get(key)) if key != raw_key else None


def _extract_seed_from_mapping(payload: Any) -> str | None:
    if not isinstance(payload, Mapping):
        return None
    for seed_key in ("seed", "producer_seed", "random_seed"):
        direct = payload.get(seed_key)
        if direct is not None and not isinstance(direct, bool) and str(direct).strip():
            raw = str(direct).strip()
            return raw if raw.lower().startswith("seed") else f"seed_{raw}"
    for path_key in ("producer_output_key", "output_key", "sample_id"):
        raw_text = payload.get(path_key)
        found_text = _parse_seed_from_text(raw_text)
        if found_text:
            return found_text
    for nested_key in ("native_sample", "native_producer", "external_import", "producer", "sample"):
        nested = payload.get(nested_key)
        if isinstance(nested, Mapping):
            found = _extract_seed_from_mapping(nested)
            if found:
                return found
    return None


def _parse_seed_from_text(text: Any) -> str | None:
    if not isinstance(text, str) or not text.strip():
        return None
    match = _SEED_NUM_RE.search(text)
    if match:
        token = next((grp for grp in match.groups() if grp is not None), None)
        if token is not None:
            return f"seed_{token}"
    match = _SEED_ALNUM_RE.search(text)
    if match:
        return f"seed_{match.group(1)}"
    return None


def extract_design_cluster_key(design: Any, random_effect: str) -> str | None:
    """Extract cluster key (seed or parent_design) from a BMS Design record."""
    if random_effect == "none":
        return None

    if random_effect == "parent_design":
        for attr in ("parent_design_id", "origin_backbone_design_id", "origin_design_id", "source_design_name"):
            raw = getattr(design, attr, None)
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
        backbone_id = getattr(design, "backbone_id", None)
        if backbone_id is not None and not isinstance(backbone_id, bool):
            return f"backbone_{backbone_id}"
        for text_attr in ("name", "pdb_path"):
            text = getattr(design, text_attr, None)
            if isinstance(text, str):
                match = _BACKBONE_RE.search(text)
                if match:
                    return f"backbone_{match.group(1)}"
        return None

    if random_effect == "seed":
        for container in (
            getattr(design, "native_sample", None),
            getattr(design, "provenance", None),
            getattr(design, "confidence_metrics", None),
            getattr(design, "metric_provenance", None),
        ):
            found = _extract_seed_from_mapping(container)
            if found:
                return found
        for text_attr in ("name", "pdb_path"):
            found = _parse_seed_from_text(getattr(design, text_attr, None))
            if found:
                return found
        return None

    return None


async def _resolve_workspace_async(client: StatsToolkitClient) -> str:
    return await asyncio.to_thread(client.resolve_workspace_id)


async def _run_tool_async(
    client: StatsToolkitClient,
    workspace_id: str,
    tool_id: str,
    inputs: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    run_ref, result = await invoke_child(client, workspace_id, tool_id, inputs)
    return _normalize_stats_run(run_ref), result


async def _run_descriptive_summary_batched(
    client: StatsToolkitClient,
    workspace_id: str,
    columns: dict[str, list[float]],
    tools_invoked: list[str],
) -> tuple[dict[str, Any] | None, dict[str, Mapping[str, Any]]]:
    """Run descriptive.summary in a single batched call (chunking at 5,000 columns if oversized)."""
    if not columns:
        return None, {}
    keys = list(columns.keys())
    chunk_size = 5000
    merged_cols: dict[str, Mapping[str, Any]] = {}
    last_ref: dict[str, Any] | None = None
    for start in range(0, len(keys), chunk_size):
        chunk_keys = keys[start : start + chunk_size]
        chunk_payload = {"columns": {key: columns[key] for key in chunk_keys}}
        ref, res = await _run_tool_async(client, workspace_id, "descriptive.summary", chunk_payload)
        _record_tool_invoked(tools_invoked, "descriptive.summary")
        last_ref = ref
        cols_out = res.get("columns")
        if isinstance(cols_out, Mapping):
            for key in chunk_keys:
                col_stat = cols_out.get(key)
                if isinstance(col_stat, Mapping):
                    merged_cols[key] = col_stat
    return last_ref, merged_cols


def _extract_random_intercept_variance(result: Mapping[str, Any]) -> float | None:
    cov_entries = result.get("random_covariance")
    if not isinstance(cov_entries, list):
        return None
    for entry in cov_entries:
        if not isinstance(entry, Mapping):
            continue
        if entry.get("term_a") == "random_intercept" and entry.get("term_b") == "random_intercept":
            return _safe_finite_float(entry.get("covariance"))
    for entry in cov_entries:
        if isinstance(entry, Mapping):
            val = _safe_finite_float(entry.get("covariance"))
            if val is not None:
                return val
    return None


# ---------------------------------------------------------------------------
# 1. Capabilities Discovery
# ---------------------------------------------------------------------------


def _probe_health_ready(client: StatsToolkitClient) -> dict[str, Any]:
    """Probe GET /health/ready with enough budget for SQLite/DuckDB readiness checks."""
    use_direct_request = (
        "health_ready" not in getattr(client, "__dict__", {})
        and getattr(type(client), "health_ready", None) is StatsToolkitClient.health_ready
        and callable(getattr(client, "_request", None))
    )
    if use_direct_request:
        probe_timeout = min(max(float(getattr(client, "timeout", 5.0)), 5.0), 10.0)
        return client._request("GET", "/health/ready", timeout=probe_timeout)
    return client.health_ready()


def discover_capabilities(client: StatsToolkitClient | None = None) -> CapabilitiesResponse:
    """Check live Stats Toolkit readiness and report available vs missing protein-stats tools."""
    active_client = client if client is not None else get_stats_toolkit_client()
    metrics_catalog = _build_metrics_catalog()
    try:
        ready_payload = _probe_health_ready(active_client)
    except (StatsToolkitUnavailableError, StatsToolkitError) as exc:
        return CapabilitiesResponse(
            stats_toolkit_status="unavailable",
            reason=str(exc) or STATS_TOOLKIT_UNAVAILABLE_REASON,
            available_tools=[],
            missing_tools=list(PROTEIN_STATS_REQUIRED_TOOLS),
            metrics_catalog=metrics_catalog,
        )

    ready_state = str(ready_payload.get("status") or "").strip().lower()
    if ready_state != "ready":
        return CapabilitiesResponse(
            stats_toolkit_status="unavailable",
            reason=f"Stats Toolkit reported non-ready status: {ready_state or 'unknown'}",
            available_tools=[],
            missing_tools=list(PROTEIN_STATS_REQUIRED_TOOLS),
            metrics_catalog=metrics_catalog,
        )

    try:
        tools_payload = active_client.list_tools()
    except (StatsToolkitUnavailableError, StatsToolkitError) as exc:
        return CapabilitiesResponse(
            stats_toolkit_status="unavailable",
            reason=str(exc) or STATS_TOOLKIT_UNAVAILABLE_REASON,
            available_tools=[],
            missing_tools=list(PROTEIN_STATS_REQUIRED_TOOLS),
            metrics_catalog=metrics_catalog,
        )

    raw_tools = tools_payload.get("tools")
    live_tool_ids: set[str] = set()
    if isinstance(raw_tools, list):
        for entry in raw_tools:
            if isinstance(entry, Mapping) and isinstance(entry.get("id"), str):
                live_tool_ids.add(entry["id"])
            elif isinstance(entry, str):
                live_tool_ids.add(entry)

    available = [tool_id for tool_id in PROTEIN_STATS_REQUIRED_TOOLS if tool_id in live_tool_ids]
    missing = [tool_id for tool_id in PROTEIN_STATS_REQUIRED_TOOLS if tool_id not in live_tool_ids]
    return CapabilitiesResponse(
        stats_toolkit_status="ready",
        reason=None,
        available_tools=available,
        missing_tools=missing,
        metrics_catalog=metrics_catalog,
    )


# ---------------------------------------------------------------------------
# 2. Ensemble Inference (LME + Bootstrap + Permutation + Distribution + FDR)
# ---------------------------------------------------------------------------


async def run_ensemble_inference(
    session: AsyncSession,
    req: EnsembleInferenceRequest,
    client: StatsToolkitClient | None = None,
) -> EnsembleInferenceResponse:
    """Run clustered mixed-effects, bootstrap CI, permutation, distribution, and BH-FDR analysis."""
    deduped_job_ids = list(dict.fromkeys(jid.strip() for jid in req.job_ids if jid and jid.strip()))
    if not deduped_job_ids:
        raise ProteinStatsInputError("job_ids must contain at least one non-empty job ID")

    reference_job_id = (req.reference_job_id or deduped_job_ids[0]).strip()
    if reference_job_id not in deduped_job_ids:
        raise ProteinStatsInputError(f"reference_job_id '{reference_job_id}' must be included in job_ids")

    job_names: dict[str, str] = {}
    job_values: dict[str, list[float]] = {}
    job_cluster_rows: dict[str, list[tuple[float, str]]] = {}
    job_unique_clusters: dict[str, set[str]] = {}

    for jid in deduped_job_ids:
        job, designs = await _load_job_and_designs(session, jid, include_children=True)
        job_names[jid] = str(job.name or jid)
        vals: list[float] = []
        clustered: list[tuple[float, str]] = []
        clusters: set[str] = set()
        for design in designs:
            val = extract_design_metric(design, req.metric, chain_pair=req.chain_pair)
            if val is None:
                continue
            vals.append(val)
            ckey = extract_design_cluster_key(design, req.random_effect)
            if ckey is not None:
                clusters.add(ckey)
                clustered.append((val, ckey))
        job_values[jid] = vals
        job_cluster_rows[jid] = clustered
        job_unique_clusters[jid] = clusters

    active_client = client if client is not None else get_stats_toolkit_client()
    try:
        workspace_id = await _resolve_workspace_async(active_client)
    except StatsToolkitUnavailableError as exc:
        reason = str(exc) or STATS_TOOLKIT_UNAVAILABLE_REASON
        return EnsembleInferenceResponse(
            stats_toolkit_status="unavailable",
            reason=reason,
            metric=req.metric,
            reference_job_id=reference_job_id,
            random_effect=req.random_effect,
            groups=[
                EnsembleGroupSummary(
                    job_id=jid,
                    job_name=job_names[jid],
                    n_observations=len(job_values[jid]),
                    n_clusters=len(job_unique_clusters[jid]),
                    bootstrap_ci=None,
                )
                for jid in deduped_job_ids
            ],
            mixed_effects=MixedEffectsSummary(status="unavailable", reason=reason),
            pairwise_vs_reference=[],
            tools_invoked=[],
        )

    tools_invoked: list[str] = []
    partial_reasons: list[str] = []
    groups_out: list[EnsembleGroupSummary] = []

    try:
        # A. Per-group bootstrap confidence intervals (inference.bootstrap_interval)
        for jid in deduped_job_ids:
            vals = job_values[jid]
            boot_ci: BootstrapCIResult | None = None
            if len(vals) >= 2:
                try:
                    boot_payload = {
                        "sample1": vals,
                        "statistic": "median",
                        "interval_method": "percentile",
                        "n_resamples": int(req.n_bootstrap),
                        "seed": _deterministic_seed("ensemble_bootstrap", jid, req.metric),
                        "alpha": float(req.alpha),
                    }
                    run_ref, boot_res = await _run_tool_async(
                        active_client, workspace_id, "inference.bootstrap_interval", boot_payload
                    )
                    _record_tool_invoked(tools_invoked, "inference.bootstrap_interval")
                    ci = boot_res.get("confidence_interval") or [None, None]
                    boot_ci = BootstrapCIResult(
                        estimate=float(boot_res["point_estimate"]),
                        ci_low=float(ci[0]),
                        ci_high=float(ci[1]),
                        statistic=str(boot_res.get("statistic_name") or "median"),
                        stats_run=run_ref,
                    )
                except StatsToolkitValidationError as exc:
                    partial_reasons.append(f"bootstrap({jid}): {exc}")
            else:
                partial_reasons.append(f"bootstrap({jid}): requires at least 2 observations")
            groups_out.append(
                EnsembleGroupSummary(
                    job_id=jid,
                    job_name=job_names[jid],
                    n_observations=len(vals),
                    n_clusters=len(job_unique_clusters[jid]),
                    bootstrap_ci=boot_ci,
                )
            )

        # B. Linear mixed-effects model (models.linear_mixed_effects)
        if req.random_effect == "none":
            mixed_effects_out = MixedEffectsSummary(
                status="skipped",
                reason="random_effect is 'none'",
            )
        else:
            lme_response: list[float] = []
            lme_cats: list[dict[str, str]] = []
            nested_group_ids: list[str] = []
            raw_group_ids: list[str] = []
            lme_job_levels: set[str] = set()
            for jid in deduped_job_ids:
                for val, ckey in job_cluster_rows[jid]:
                    lme_response.append(val)
                    lme_cats.append({"job": jid})
                    lme_job_levels.add(jid)
                    nested_group_ids.append(f"{jid}:{ckey}")
                    raw_group_ids.append(ckey)

            if req.random_effect == "seed":
                nested_counts = Counter(nested_group_ids)
                raw_counts = Counter(raw_group_ids)
                if sum(c >= 2 for c in nested_counts.values()) >= 2:
                    lme_group_ids = nested_group_ids
                elif sum(c >= 2 for c in raw_counts.values()) >= 2:
                    lme_group_ids = raw_group_ids
                else:
                    lme_group_ids = nested_group_ids
            else:
                lme_group_ids = raw_group_ids

            if len(lme_response) == 0:
                mixed_effects_out = MixedEffectsSummary(
                    status="skipped",
                    reason=f"No '{req.random_effect}' cluster identifiers extracted from designs",
                )
                partial_reasons.append(mixed_effects_out.reason or "mixed_effects skipped")
            elif len(lme_job_levels) < 2:
                mixed_effects_out = MixedEffectsSummary(
                    status="skipped",
                    reason="Mixed-effects model requires clustered observations across at least 2 jobs",
                )
                partial_reasons.append(mixed_effects_out.reason or "mixed_effects skipped")
            else:
                ref_level = reference_job_id if reference_job_id in lme_job_levels else lme_cats[0]["job"]
                lme_payload = {
                    "response": lme_response,
                    "categorical_predictors": lme_cats,
                    "group_ids": lme_group_ids,
                    "interactions": [],
                    "reference_levels": {"job": ref_level},
                    "fit_method": "reml",
                    "covariance_structure": "independent",
                    "alpha": float(req.alpha),
                    "max_iterations": 300,
                }
                try:
                    lme_ref, lme_res = await _run_tool_async(
                        active_client, workspace_id, "models.linear_mixed_effects", lme_payload
                    )
                    _record_tool_invoked(tools_invoked, "models.linear_mixed_effects")
                    fixed_effects = lme_res.get("fixed_effects")
                    mixed_effects_out = MixedEffectsSummary(
                        status="completed",
                        reason=None,
                        fixed_effects=list(fixed_effects) if isinstance(fixed_effects, list) else [],
                        random_effect_variance=_extract_random_intercept_variance(lme_res),
                        residual_variance=_safe_finite_float(lme_res.get("residual_variance")),
                        icc=_safe_finite_float(lme_res.get("intraclass_correlation")),
                        raw_result=dict(lme_res),
                        stats_run=lme_ref,
                    )
                except StatsToolkitValidationError as exc:
                    mixed_effects_out = MixedEffectsSummary(
                        status="skipped",
                        reason=str(exc),
                    )
                    partial_reasons.append(f"mixed_effects: {exc}")

        # C. Pairwise comparisons vs reference (permutation_test + distribution_comparison)
        ref_values = job_values[reference_job_id]
        pairwise_out: list[PairwiseComparisonSummary] = []
        fdr_indices: list[int] = []
        fdr_p_values: list[float] = []
        fdr_labels: list[str] = []

        for jid in deduped_job_ids:
            if jid == reference_job_id:
                continue
            target_values = job_values[jid]
            perm_p: float | None = None
            effect_diff: float | None = None
            wasserstein: float | None = None
            ks_stat: float | None = None
            ks_p: float | None = None
            js_div: float | None = None
            stats_runs: dict[str, dict[str, Any] | None] = {
                "permutation": None,
                "distribution": None,
                "fdr": None,
            }

            if len(ref_values) >= 2 and len(target_values) >= 2:
                try:
                    perm_payload = {
                        "sample1": target_values,
                        "sample2": ref_values,
                        "paired": False,
                        "statistic": "median_difference",
                        "alternative": "two_sided",
                        "n_resamples": int(req.n_permutations),
                        "seed": _deterministic_seed("ensemble_perm", reference_job_id, jid, req.metric),
                        "alpha": float(req.alpha),
                    }
                    perm_ref, perm_res = await _run_tool_async(
                        active_client, workspace_id, "inference.permutation_test", perm_payload
                    )
                    _record_tool_invoked(tools_invoked, "inference.permutation_test")
                    perm_p = _safe_finite_float(perm_res.get("p_value"))
                    effect_diff = _safe_finite_float(perm_res.get("observed_statistic"))
                    stats_runs["permutation"] = perm_ref
                except StatsToolkitValidationError as exc:
                    partial_reasons.append(f"permutation({jid}): {exc}")

                try:
                    dist_payload = {
                        "mode": "continuous",
                        "sample_a": ref_values,
                        "sample_b": target_values,
                        "histogram_bins": 10,
                        "log_base": "bits",
                        "alpha": float(req.alpha),
                    }
                    dist_ref, dist_res = await _run_tool_async(
                        active_client, workspace_id, "inference.distribution_comparison", dist_payload
                    )
                    _record_tool_invoked(tools_invoked, "inference.distribution_comparison")
                    wasserstein = _safe_finite_float(dist_res.get("wasserstein_distance"))
                    ks_stat = _safe_finite_float(dist_res.get("ks_statistic"))
                    ks_p = _safe_finite_float(dist_res.get("ks_p_value"))
                    js_div = _safe_finite_float(dist_res.get("js_divergence"))
                    stats_runs["distribution"] = dist_ref
                except StatsToolkitValidationError as exc:
                    partial_reasons.append(f"distribution({jid}): {exc}")
            else:
                partial_reasons.append(
                    f"pairwise({jid}): requires at least 2 observations in both target and reference jobs"
                )

            if perm_p is not None:
                fdr_indices.append(len(pairwise_out))
                fdr_p_values.append(perm_p)
                fdr_labels.append(jid)

            pairwise_out.append(
                PairwiseComparisonSummary(
                    job_id=jid,
                    job_name=job_names[jid],
                    permutation_p=perm_p,
                    permutation_fdr_q=None,
                    effect_diff=effect_diff,
                    wasserstein_distance=wasserstein,
                    ks_statistic=ks_stat,
                    ks_p=ks_p,
                    js_divergence=js_div,
                    stats_runs=stats_runs,
                )
            )

        # D. Benjamini-Hochberg FDR across pairwise permutation p-values (inference.adjust_p_values)
        if len(fdr_p_values) >= 2:
            try:
                fdr_payload = {
                    "p_values": fdr_p_values,
                    "method": "benjamini_hochberg",
                    "alpha": float(req.alpha),
                    "labels": fdr_labels,
                }
                fdr_ref, fdr_res = await _run_tool_async(
                    active_client, workspace_id, "inference.adjust_p_values", fdr_payload
                )
                _record_tool_invoked(tools_invoked, "inference.adjust_p_values")
                adjusted = fdr_res.get("adjusted_p_values") or []
                for pos, pair_idx in enumerate(fdr_indices):
                    if pos < len(adjusted):
                        pairwise_out[pair_idx].permutation_fdr_q = _safe_finite_float(adjusted[pos])
                    pairwise_out[pair_idx].stats_runs["fdr"] = fdr_ref
            except StatsToolkitValidationError as exc:
                partial_reasons.append(f"fdr: {exc}")
    except StatsToolkitUnavailableError as exc:
        reason = str(exc) or STATS_TOOLKIT_UNAVAILABLE_REASON
        return EnsembleInferenceResponse(
            stats_toolkit_status="unavailable",
            reason=reason,
            metric=req.metric,
            reference_job_id=reference_job_id,
            random_effect=req.random_effect,
            groups=[
                EnsembleGroupSummary(
                    job_id=jid,
                    job_name=job_names[jid],
                    n_observations=len(job_values[jid]),
                    n_clusters=len(job_unique_clusters[jid]),
                    bootstrap_ci=None,
                )
                for jid in deduped_job_ids
            ],
            mixed_effects=MixedEffectsSummary(status="unavailable", reason=reason),
            pairwise_vs_reference=[],
            tools_invoked=[],
        )

    overall_status: Literal["ready", "partial"] = "partial" if partial_reasons else "ready"
    return EnsembleInferenceResponse(
        stats_toolkit_status=overall_status,
        reason="; ".join(partial_reasons) if partial_reasons else None,
        metric=req.metric,
        reference_job_id=reference_job_id,
        random_effect=req.random_effect,
        groups=groups_out,
        mixed_effects=mixed_effects_out,
        pairwise_vs_reference=pairwise_out,
        tools_invoked=tools_invoked,
    )


# ---------------------------------------------------------------------------
# 3. Paired Compare (Wilcoxon + Paired-t + Bootstrap CI on Deltas)
# ---------------------------------------------------------------------------


@report_scope
async def run_paired_compare(
    session: AsyncSession,
    req: PairedCompareRequest,
    client: StatsToolkitClient | None = None,
) -> PairedCompareResponse:
    from services.analysis_registry import PROTEIN_PAIRED_COMPARE_V1
    from services.project_cohort_stats import lookup_cached_protein_stats_run, persist_protein_stats_run

    job_ids = [
        jid
        for p in req.pairs
        for jid in (p.job_id_a, p.job_id_b, p.outgroup_job_id)
        if jid
    ]
    req_dump = req.model_dump(mode="json")
    cached_id, cached_dict, sel_sig, params_hash, input_sig = await lookup_cached_protein_stats_run(
        session,
        analysis_type=PROTEIN_PAIRED_COMPARE_V1,
        request_payload=req_dump,
        job_ids=job_ids,
        force_refresh=req.force_refresh,
    )
    if cached_id and cached_dict:
        cached_dict["analysis_run_id"] = cached_id
        cached_dict["cache_hit"] = True
        return PairedCompareResponse.model_validate(cached_dict)

    resp = await _compute_paired_compare(session, req, client=client)
    if resp.stats_toolkit_status in {"ready", "partial"}:
        saved_id = await persist_protein_stats_run(
            session,
            analysis_type=PROTEIN_PAIRED_COMPARE_V1,
            request_payload=req_dump,
            job_ids=job_ids,
            selection_sig=sel_sig,
            params_hash=params_hash,
            input_sig=input_sig,
            response_dict=resp.model_dump(mode="json"),
            summary_extra={"metric": resp.metric, "n_pairs": resp.n_pairs},
        )
        if saved_id:
            resp.analysis_run_id = saved_id
    return resp


async def _compute_paired_compare(
    session: AsyncSession,
    req: PairedCompareRequest,
    client: StatsToolkitClient | None = None,
) -> PairedCompareResponse:
    """Compare matched pairs (from job medians or explicit numeric vectors) via Stats Toolkit."""
    needed_job_ids: list[str] = []
    for entry in req.pairs:
        if entry.value_a is None and entry.job_id_a:
            jid = entry.job_id_a.strip()
            if jid and jid not in needed_job_ids:
                needed_job_ids.append(jid)
        if entry.value_b is None and entry.job_id_b:
            jid = entry.job_id_b.strip()
            if jid and jid not in needed_job_ids:
                needed_job_ids.append(jid)
        if entry.outgroup_value is None and entry.outgroup_job_id:
            jid = entry.outgroup_job_id.strip()
            if jid and jid not in needed_job_ids:
                needed_job_ids.append(jid)

    job_vectors: dict[str, list[float]] = {}
    for jid in needed_job_ids:
        _job, designs = await _load_job_and_designs(session, jid, include_children=True)
        vals = [
            val
            for design in designs
            if (val := extract_design_metric(design, req.metric, chain_pair=req.chain_pair)) is not None
        ]
        job_vectors[jid] = vals

    active_client = client if client is not None else get_stats_toolkit_client()
    try:
        workspace_id = await _resolve_workspace_async(active_client)
    except StatsToolkitUnavailableError as exc:
        reason = str(exc) or STATS_TOOLKIT_UNAVAILABLE_REASON
        return PairedCompareResponse(
            stats_toolkit_status="unavailable",
            reason=reason,
            label_a=req.label_a,
            label_b=req.label_b,
            metric=req.metric,
            n_pairs=0,
            pairs=[],
            wilcoxon=None,
            paired_t=None,
            delta_bootstrap_ci=None,
            tools_invoked=[],
        )

    tools_invoked: list[str] = []
    partial_reasons: list[str] = []

    try:
        # Resolve per-job medians strictly through Stats Toolkit descriptive.summary (zero local math)
        job_medians: dict[str, float] = {}
        summary_columns = {jid: vals for jid, vals in job_vectors.items() if vals}
        if summary_columns:
            _sum_ref, sum_res = await _run_tool_async(
                active_client,
                workspace_id,
                "descriptive.summary",
                {"columns": summary_columns},
            )
            _record_tool_invoked(tools_invoked, "descriptive.summary")
            cols_out = sum_res.get("columns") or {}
            for jid in summary_columns:
                col_stats = cols_out.get(jid)
                if isinstance(col_stats, Mapping):
                    med = _safe_finite_float(col_stats.get("median"))
                    if med is not None:
                        job_medians[jid] = med

        resolved_pairs: list[ResolvedPairPoint] = []
        values_a: list[float] = []
        values_b: list[float] = []
        deltas: list[float] = []
        pair_labels: list[str] = []
        ref_outgroup = _safe_finite_float(req.outgroup_reference_value)
        outgroup_tol = float(req.outgroup_tolerance)
        for entry in req.pairs:
            va = _safe_finite_float(entry.value_a)
            if va is None and entry.job_id_a:
                va = job_medians.get(entry.job_id_a.strip())
            vb = _safe_finite_float(entry.value_b)
            if vb is None and entry.job_id_b:
                vb = job_medians.get(entry.job_id_b.strip())
            if va is None or vb is None:
                continue
            delta = vb - va
            og_val = _safe_finite_float(entry.outgroup_value)
            if og_val is None and entry.outgroup_job_id:
                og_val = job_medians.get(entry.outgroup_job_id.strip())
            if og_val is None:
                og_val = ref_outgroup
            delta_a_og: float | None = None
            delta_b_og: float | None = None
            polarity: Literal["ancestral_retained", "derived_a", "derived_b", "divergent_both"] | None = None
            if og_val is not None:
                delta_a_og = va - og_val
                delta_b_og = vb - og_val
                a_diverged = abs(delta_a_og) > outgroup_tol
                b_diverged = abs(delta_b_og) > outgroup_tol
                if not a_diverged and not b_diverged:
                    polarity = "ancestral_retained"
                elif a_diverged and not b_diverged:
                    polarity = "derived_a"
                elif b_diverged and not a_diverged:
                    polarity = "derived_b"
                else:
                    polarity = "divergent_both"
            resolved_pairs.append(
                ResolvedPairPoint(
                    pair_id=entry.pair_id,
                    value_a=va,
                    value_b=vb,
                    delta=delta,
                    outgroup_value=og_val,
                    delta_a_vs_outgroup=delta_a_og,
                    delta_b_vs_outgroup=delta_b_og,
                    polarity=polarity,
                )
            )
            values_a.append(va)
            values_b.append(vb)
            deltas.append(delta)
            clean_label = str(entry.pair_id or "").strip()[:200]
            pair_labels.append(clean_label)

        if len(resolved_pairs) < 2:
            skip_msg = "Paired comparison requires at least 2 complete numeric pairs"
            return PairedCompareResponse(
                stats_toolkit_status="partial",
                reason=skip_msg,
                label_a=req.label_a,
                label_b=req.label_b,
                metric=req.metric,
                n_pairs=len(resolved_pairs),
                pairs=resolved_pairs,
                wilcoxon=WilcoxonSummary(status="skipped", reason=skip_msg),
                paired_t=PairedTSummary(status="skipped", reason=skip_msg),
                delta_bootstrap_ci=DeltaBootstrapCISummary(status="skipped", reason=skip_msg),
                tools_invoked=tools_invoked,
            )

        # A. Wilcoxon signed-rank test (inference.wilcoxon_signed_rank)
        try:
            wilcox_payload: dict[str, Any] = {
                "before_label": req.label_a, "after_label": req.label_b,
                "before": values_a,
                "after": values_b,
                "alternative": "two_sided",
                "zero_method": "wilcox",
                "method": "auto",
                "alpha": float(req.alpha),
            }
            if pair_labels and all(pair_labels):
                wilcox_payload["pair_labels"] = pair_labels
            w_ref, w_res = await _run_tool_async(
                active_client, workspace_id, "inference.wilcoxon_signed_rank", wilcox_payload
            )
            _record_tool_invoked(tools_invoked, "inference.wilcoxon_signed_rank")
            wilcoxon_out = WilcoxonSummary(
                status="completed",
                reason=None,
                statistic=_safe_finite_float(w_res.get("statistic")),
                p_value=_safe_finite_float(w_res.get("p_value")),
                raw_result=dict(w_res),
                stats_run=w_ref,
            )
        except StatsToolkitValidationError as exc:
            wilcoxon_out = WilcoxonSummary(status="skipped", reason=str(exc))
            partial_reasons.append(f"wilcoxon: {exc}")

        # B. Paired t-test (inference.paired_t)
        try:
            pt_payload = {
                "before_label": req.label_a, "after_label": req.label_b,
                "before": values_a,
                "after": values_b,
                "alpha": float(req.alpha),
            }
            pt_ref, pt_res = await _run_tool_async(
                active_client, workspace_id, "inference.paired_t", pt_payload
            )
            _record_tool_invoked(tools_invoked, "inference.paired_t")
            pt_ci = pt_res.get("confidence_interval")
            ci_low = (
                _safe_finite_float(pt_ci[0])
                if isinstance(pt_ci, list) and len(pt_ci) >= 2
                else _safe_finite_float(pt_res.get("ci_low"))
            )
            ci_high = (
                _safe_finite_float(pt_ci[1])
                if isinstance(pt_ci, list) and len(pt_ci) >= 2
                else _safe_finite_float(pt_res.get("ci_high"))
            )
            paired_t_out = PairedTSummary(
                status="completed",
                reason=None,
                statistic=_safe_finite_float(pt_res.get("statistic")),
                p_value=_safe_finite_float(pt_res.get("p_value")),
                ci_low=ci_low,
                ci_high=ci_high,
                raw_result=dict(pt_res),
                stats_run=pt_ref,
            )
        except StatsToolkitValidationError as exc:
            paired_t_out = PairedTSummary(status="skipped", reason=str(exc))
            partial_reasons.append(f"paired_t: {exc}")

        # C. Bootstrap CI on paired deltas (inference.bootstrap_interval)
        try:
            boot_payload = {
                "sample1": deltas,
                "statistic": "mean",
                "interval_method": "percentile",
                "n_resamples": int(req.n_bootstrap),
                "seed": _deterministic_seed("paired_delta_boot", req.label_a, req.label_b, req.metric),
                "alpha": float(req.alpha),
            }
            b_ref, b_res = await _run_tool_async(
                active_client, workspace_id, "inference.bootstrap_interval", boot_payload
            )
            _record_tool_invoked(tools_invoked, "inference.bootstrap_interval")
            b_ci = b_res.get("confidence_interval") or [None, None]
            delta_boot_out = DeltaBootstrapCISummary(
                status="completed",
                reason=None,
                estimate=_safe_finite_float(b_res.get("point_estimate")),
                ci_low=_safe_finite_float(b_ci[0]) if len(b_ci) >= 1 else None,
                ci_high=_safe_finite_float(b_ci[1]) if len(b_ci) >= 2 else None,
                stats_run=b_ref,
            )
        except StatsToolkitValidationError as exc:
            delta_boot_out = DeltaBootstrapCISummary(status="skipped", reason=str(exc))
            partial_reasons.append(f"delta_bootstrap_ci: {exc}")
    except StatsToolkitUnavailableError as exc:
        reason = str(exc) or STATS_TOOLKIT_UNAVAILABLE_REASON
        return PairedCompareResponse(
            stats_toolkit_status="unavailable",
            reason=reason,
            label_a=req.label_a,
            label_b=req.label_b,
            metric=req.metric,
            n_pairs=0,
            pairs=[],
            wilcoxon=None,
            paired_t=None,
            delta_bootstrap_ci=None,
            tools_invoked=[],
        )

    overall_status: Literal["ready", "partial"] = "partial" if partial_reasons else "ready"
    return PairedCompareResponse(
        stats_toolkit_status=overall_status,
        reason="; ".join(partial_reasons) if partial_reasons else None,
        label_a=req.label_a,
        label_b=req.label_b,
        metric=req.metric,
        n_pairs=len(resolved_pairs),
        pairs=resolved_pairs,
        wilcoxon=wilcoxon_out,
        paired_t=paired_t_out,
        delta_bootstrap_ci=delta_boot_out,
        tools_invoked=tools_invoked,
    )


# ---------------------------------------------------------------------------
# 4. Calibration & Screening (ROC/PR + Hypergeometric + Logistic + Robust LM)
# ---------------------------------------------------------------------------


def _build_enrichment_fractions(top_k_fraction: float) -> list[float]:
    fractions: list[float] = []
    for candidate in (top_k_fraction, 0.1, 0.2, 0.5):
        if 0.0 < candidate < 1.0:
            rounded = round(float(candidate), 6)
            if rounded not in fractions:
                fractions.append(rounded)
    fractions.sort()
    return fractions or [0.2]


def _format_enrichment_factors(raw_factors: Any) -> dict[str, float]:
    out: dict[str, float] = {}
    if isinstance(raw_factors, list):
        for item in raw_factors:
            if not isinstance(item, Mapping):
                continue
            frac = _safe_finite_float(item.get("fraction"))
            ef = _safe_finite_float(item.get("ef"))
            if frac is not None and ef is not None:
                pct = frac * 100.0
                label = f"top_{int(round(pct))}%" if abs(pct - round(pct)) < 1e-6 else f"top_{pct:g}%"
                out[label] = ef
    elif isinstance(raw_factors, Mapping):
        for key, val in raw_factors.items():
            parsed = _safe_finite_float(val)
            if parsed is not None:
                out[str(key)] = parsed
    return out


def _lookup_record_metric(metrics: Mapping[str, float], metric_name: str) -> float | None:
    if metric_name in metrics:
        return metrics[metric_name]
    canonical = normalize_metric_name(metric_name)
    if canonical in metrics:
        return metrics[canonical]
    for alias, target in _METRIC_ALIASES.items():
        if target == canonical and alias in metrics:
            return metrics[alias]
    return None


@dataclass
class _PendingCalibrationUnit:
    record_id: str
    label_positive: bool | None
    category: str | None
    assay_values: list[float]
    metric_vectors: dict[str, list[float]]


@report_scope
async def run_calibration_screening(
    session: AsyncSession,
    req: CalibrationScreeningRequest,
    client: StatsToolkitClient | None = None,
) -> CalibrationScreeningResponse:
    from services.analysis_registry import PROTEIN_CALIBRATION_SCREENING_V1
    from services.project_cohort_stats import lookup_cached_protein_stats_run, persist_protein_stats_run

    job_ids = list(req.positive_job_ids) + list(req.negative_job_ids) + [
        r.job_id for r in req.records if r.job_id
    ]
    req_dump = req.model_dump(mode="json")
    cached_id, cached_dict, sel_sig, params_hash, input_sig = await lookup_cached_protein_stats_run(
        session,
        analysis_type=PROTEIN_CALIBRATION_SCREENING_V1,
        request_payload=req_dump,
        job_ids=job_ids,
        force_refresh=req.force_refresh,
    )
    if cached_id and cached_dict:
        cached_dict["analysis_run_id"] = cached_id
        cached_dict["cache_hit"] = True
        return CalibrationScreeningResponse.model_validate(cached_dict)

    resp = await _compute_calibration_screening(session, req, client=client)
    if resp.stats_toolkit_status in {"ready", "partial"}:
        saved_id = await persist_protein_stats_run(
            session,
            analysis_type=PROTEIN_CALIBRATION_SCREENING_V1,
            request_payload=req_dump,
            job_ids=job_ids,
            selection_sig=sel_sig,
            params_hash=params_hash,
            input_sig=input_sig,
            response_dict=resp.model_dump(mode="json"),
            summary_extra={"n_total": resp.n_total, "n_positive": resp.n_positive, "n_negative": resp.n_negative},
        )
        if saved_id:
            resp.analysis_run_id = saved_id
    return resp


async def _compute_calibration_screening(
    session: AsyncSession,
    req: CalibrationScreeningRequest,
    client: StatsToolkitClient | None = None,
) -> CalibrationScreeningResponse:
    """Run ROC/PR leaderboard, hypergeometric enrichment, logistic, and robust linear calibration."""
    requested_metrics = list(dict.fromkeys(m.strip() for m in req.metrics if m and m.strip()))
    reg_metric = (req.regression_metric or (requested_metrics[0] if requested_metrics else "iptm")).strip()
    all_extract_metrics = list(dict.fromkeys([*requested_metrics, reg_metric]))
    excluded_groups_list = list(
        dict.fromkeys(g.strip() for g in req.exclude_groups if isinstance(g, str) and g.strip())
    )
    excluded_set = set(excluded_groups_list)

    resolved_direct_records: list[_ResolvedCalibrationRecord] = []
    pending_units: list[_PendingCalibrationUnit] = []
    explicit_unit_buckets: dict[tuple[str, str], _PendingCalibrationUnit] = {}

    # 1. Explicit caller records (filtering exclude_groups)
    for rec in req.records:
        rec_cat = rec.category.strip() if isinstance(rec.category, str) and rec.category.strip() else None
        rec_group = rec.group.strip() if isinstance(rec.group, str) and rec.group.strip() else None
        rec_job = rec.job_id.strip() if isinstance(rec.job_id, str) and rec.job_id.strip() else None
        rec_seed = rec.seed.strip() if isinstance(rec.seed, str) and rec.seed.strip() else None
        if excluded_set and (
            rec.record_id.strip() in excluded_set
            or (rec_cat is not None and rec_cat in excluded_set)
            or (rec_group is not None and rec_group in excluded_set)
            or (rec_job is not None and rec_job in excluded_set)
        ):
            continue

        clean_metrics: dict[str, float] = {}
        for mkey, mval in (rec.metrics or {}).items():
            parsed = _safe_finite_float(mval)
            if parsed is not None:
                clean_metrics[mkey] = parsed
        assay_val = _safe_finite_float(rec.assay_value)

        if req.aggregation_unit == "job_median" and rec_job is not None:
            bkey = ("explicit_job", rec_job)
            bucket = explicit_unit_buckets.get(bkey)
            if bucket is None:
                bucket = _PendingCalibrationUnit(
                    record_id=rec_job,
                    label_positive=rec.label_positive,
                    category=rec_cat or rec_group,
                    assay_values=[],
                    metric_vectors={},
                )
                explicit_unit_buckets[bkey] = bucket
                pending_units.append(bucket)
            if assay_val is not None:
                bucket.assay_values.append(assay_val)
            for mkey in all_extract_metrics:
                val = _lookup_record_metric(clean_metrics, mkey)
                if val is not None:
                    bucket.metric_vectors.setdefault(mkey, []).append(val)
        elif req.aggregation_unit == "seed_mean" and rec_seed is not None:
            seed_scope = rec_job or rec_cat or rec_group or "explicit"
            bkey = ("explicit_seed", f"{seed_scope}::{rec_seed}")
            bucket = explicit_unit_buckets.get(bkey)
            if bucket is None:
                bucket = _PendingCalibrationUnit(
                    record_id=f"{seed_scope}::{rec_seed}",
                    label_positive=rec.label_positive,
                    category=rec_cat or rec_group,
                    assay_values=[],
                    metric_vectors={},
                )
                explicit_unit_buckets[bkey] = bucket
                pending_units.append(bucket)
            if assay_val is not None:
                bucket.assay_values.append(assay_val)
            for mkey in all_extract_metrics:
                val = _lookup_record_metric(clean_metrics, mkey)
                if val is not None:
                    bucket.metric_vectors.setdefault(mkey, []).append(val)
        else:
            resolved_direct_records.append(
                _ResolvedCalibrationRecord(
                    record_id=rec.record_id,
                    label_positive=rec.label_positive,
                    assay_value=assay_val,
                    category=rec_cat or rec_group,
                    metrics=clean_metrics,
                )
            )

    # 2. DB designs from positive_job_ids and negative_job_ids (filtering exclude_groups)
    seen_design_ids: set[str] = set()
    for is_positive, job_list in ((True, req.positive_job_ids), (False, req.negative_job_ids)):
        for jid in dict.fromkeys(j.strip() for j in job_list if j and j.strip()):
            job, designs = await _load_job_and_designs(session, jid, include_children=True)
            cat = str(job.name or jid)
            batch_name = str(job.batch_name).strip() if getattr(job, "batch_name", None) else None
            if excluded_set and (
                jid in excluded_set
                or cat in excluded_set
                or (batch_name is not None and batch_name in excluded_set)
            ):
                continue

            unique_designs: list[Design] = []
            for design in designs:
                did = str(design.id)
                if did in seen_design_ids:
                    continue
                seen_design_ids.add(did)
                unique_designs.append(design)

            if req.aggregation_unit == "design_sample":
                for design in unique_designs:
                    extracted: dict[str, float] = {}
                    for mkey in all_extract_metrics:
                        val = extract_design_metric(design, mkey, chain_pair=req.chain_pair)
                        if val is not None:
                            extracted[mkey] = val
                    resolved_direct_records.append(
                        _ResolvedCalibrationRecord(
                            record_id=str(design.id),
                            label_positive=is_positive,
                            assay_value=None,
                            category=cat,
                            metrics=extracted,
                        )
                    )
            elif req.aggregation_unit == "job_median":
                if not unique_designs:
                    continue
                mvecs: dict[str, list[float]] = {}
                for design in unique_designs:
                    for mkey in all_extract_metrics:
                        val = extract_design_metric(design, mkey, chain_pair=req.chain_pair)
                        if val is not None:
                            mvecs.setdefault(mkey, []).append(val)
                pending_units.append(
                    _PendingCalibrationUnit(
                        record_id=jid,
                        label_positive=is_positive,
                        category=cat,
                        assay_values=[],
                        metric_vectors=mvecs,
                    )
                )
            else:  # seed_mean
                seed_groups: dict[str, list[Design]] = {}
                for design in unique_designs:
                    seed_key = extract_design_cluster_key(design, "seed") or "default_seed"
                    seed_groups.setdefault(seed_key, []).append(design)
                for seed_key, seed_designs in seed_groups.items():
                    mvecs = {}
                    for design in seed_designs:
                        for mkey in all_extract_metrics:
                            val = extract_design_metric(design, mkey, chain_pair=req.chain_pair)
                            if val is not None:
                                mvecs.setdefault(mkey, []).append(val)
                    pending_units.append(
                        _PendingCalibrationUnit(
                            record_id=f"{jid}::{seed_key}",
                            label_positive=is_positive,
                            category=cat,
                            assay_values=[],
                            metric_vectors=mvecs,
                        )
                    )

    n_total = len(resolved_direct_records) + len(pending_units)
    n_positive = sum(1 for r in resolved_direct_records if r.label_positive is True) + sum(
        1 for u in pending_units if u.label_positive is True
    )
    n_negative = sum(1 for r in resolved_direct_records if r.label_positive is False) + sum(
        1 for u in pending_units if u.label_positive is False
    )

    active_client = client if client is not None else get_stats_toolkit_client()
    try:
        workspace_id = await _resolve_workspace_async(active_client)
    except StatsToolkitUnavailableError as exc:
        reason = str(exc) or STATS_TOOLKIT_UNAVAILABLE_REASON
        return CalibrationScreeningResponse(
            stats_toolkit_status="unavailable",
            reason=reason,
            n_total=n_total,
            n_positive=n_positive,
            n_negative=n_negative,
            aggregation_unit=req.aggregation_unit,
            excluded_groups=excluded_groups_list,
            roc_overlay_stats_run=None,
            classification_leaderboard=[],
            enrichment=EnrichmentSummary(
                status="unavailable",
                reason=reason,
                category=req.enrichment_category,
            ),
            logistic_regression=LogisticRegressionSummary(status="unavailable", reason=reason),
            robust_linear=RobustLinearSummary(status="unavailable", reason=reason, metric=reg_metric),
            tools_invoked=[],
        )

    tools_invoked: list[str] = []
    partial_reasons: list[str] = []
    leaderboard: list[ClassificationMetricEntry] = []
    roc_overlay_stats_run: dict[str, Any] | None = None

    try:
        # 3. Resolve aggregated units (job_median / seed_mean) strictly via single batched descriptive.summary
        records: list[_ResolvedCalibrationRecord] = list(resolved_direct_records)
        if pending_units:
            stat_field = "median" if req.aggregation_unit == "job_median" else "mean"
            summary_columns: dict[str, list[float]] = {}
            for idx, unit in enumerate(pending_units):
                if unit.assay_values:
                    summary_columns[f"u{idx}::__assay__"] = unit.assay_values
                for mkey, vals in unit.metric_vectors.items():
                    if vals:
                        summary_columns[f"u{idx}::m::{mkey}"] = vals

            _sum_ref, sum_cols = await _run_descriptive_summary_batched(
                active_client, workspace_id, summary_columns, tools_invoked
            )
            for idx, unit in enumerate(pending_units):
                agg_assay: float | None = None
                assay_col = sum_cols.get(f"u{idx}::__assay__")
                if isinstance(assay_col, Mapping):
                    agg_assay = _safe_finite_float(assay_col.get(stat_field))
                agg_metrics: dict[str, float] = {}
                for mkey in unit.metric_vectors:
                    mstat = sum_cols.get(f"u{idx}::m::{mkey}")
                    if isinstance(mstat, Mapping):
                        parsed = _safe_finite_float(mstat.get(stat_field))
                        if parsed is not None:
                            agg_metrics[mkey] = parsed
                records.append(
                    _ResolvedCalibrationRecord(
                        record_id=unit.record_id,
                        label_positive=unit.label_positive,
                        assay_value=agg_assay,
                        category=unit.category,
                        metrics=agg_metrics,
                    )
                )

        n_total = len(records)
        n_positive = sum(1 for r in records if r.label_positive is True)
        n_negative = sum(1 for r in records if r.label_positive is False)

        # A. Per-metric ROC/PR/Youden/EF leaderboard (ranking.classification_metrics)
        enrichment_fractions = _build_enrichment_fractions(req.top_k_fraction)
        metric_labeled_counts: dict[str, int] = {}
        for metric_name in requested_metrics:
            inverted = is_lower_is_better_metric(metric_name)
            labels_vec: list[int] = []
            scores_vec: list[float] = []
            for rec in records:
                if rec.label_positive is None:
                    continue
                score = _lookup_record_metric(rec.metrics, metric_name)
                if score is None:
                    continue
                labels_vec.append(1 if rec.label_positive else 0)
                scores_vec.append(-score if inverted else score)

            if len(labels_vec) < 4 or len(set(labels_vec)) < 2:
                partial_reasons.append(
                    f"classification({metric_name}): requires at least 4 binary-labeled observations with both classes"
                )
                continue
            metric_labeled_counts[metric_name] = len(labels_vec)
            try:
                cls_payload: dict[str, Any] = {
                    "labels": labels_vec,
                    "scores": scores_vec,
                    "enrichment_fractions": enrichment_fractions,
                    "alpha": float(req.alpha),
                }
                series_label = _metric_display_label(metric_name, inverted=inverted)
                if series_label:
                    cls_payload["score_label"] = series_label
                cls_ref, cls_res = await _run_tool_async(
                    active_client, workspace_id, "ranking.classification_metrics", cls_payload
                )
                _record_tool_invoked(tools_invoked, "ranking.classification_metrics")
                raw_thr = _safe_finite_float(cls_res.get("youden_threshold"))
                if inverted and raw_thr is not None:
                    opt_thr = 0.0 if raw_thr == 0.0 else -raw_thr
                else:
                    opt_thr = raw_thr
                leaderboard.append(
                    ClassificationMetricEntry(
                        metric=metric_name,
                        roc_auc=_safe_finite_float(cls_res.get("roc_auc")),
                        roc_auc_ci_low=_safe_finite_float(cls_res.get("roc_auc_ci_low")),
                        roc_auc_ci_high=_safe_finite_float(cls_res.get("roc_auc_ci_high")),
                        pr_auc=_safe_finite_float(cls_res.get("pr_auc")),
                        youden_j=_safe_finite_float(cls_res.get("youden_j")),
                        optimal_threshold=opt_thr,
                        inverted_for_roc=inverted,
                        enrichment_factors=_format_enrichment_factors(cls_res.get("enrichment_factors")),
                        raw_result=dict(cls_res),
                        stats_run=cls_ref,
                    )
                )
            except StatsToolkitValidationError as exc:
                partial_reasons.append(f"classification({metric_name}): {exc}")

        leaderboard.sort(
            key=lambda item: (item.roc_auc is not None, item.roc_auc if item.roc_auc is not None else -1.0),
            reverse=True,
        )

        # A2. Multi-series ROC/PR overlay run when >= 2 metrics are evaluated
        if len(leaderboard) == 1:
            roc_overlay_stats_run = leaderboard[0].stats_run
        elif len(leaderboard) >= 2:
            primary_metric = leaderboard[0].metric
            primary_inverted = is_lower_is_better_metric(primary_metric)
            labeled_with_primary = [
                rec
                for rec in records
                if rec.label_positive is not None
                and _lookup_record_metric(rec.metrics, primary_metric) is not None
            ]
            chosen_others: list[str] = []
            active_rows = labeled_with_primary
            for candidate_entry in leaderboard[1:13]:
                cand_metric = candidate_entry.metric
                next_rows = [
                    rec
                    for rec in active_rows
                    if _lookup_record_metric(rec.metrics, cand_metric) is not None
                ]
                next_classes = {1 if rec.label_positive else 0 for rec in next_rows}
                if len(next_rows) >= 4 and len(next_classes) >= 2:
                    chosen_others.append(cand_metric)
                    active_rows = next_rows

            if chosen_others and len(active_rows) >= 4:
                common_labels = [1 if rec.label_positive else 0 for rec in active_rows]
                primary_scores = [
                    (-val if primary_inverted else val)
                    for rec in active_rows
                    if (val := _lookup_record_metric(rec.metrics, primary_metric)) is not None
                ]
                primary_label = _metric_display_label(primary_metric, inverted=primary_inverted)
                used_labels: set[str] = {primary_label}
                comparison_series: dict[str, list[float]] = {}
                for other_metric in chosen_others:
                    other_inv = is_lower_is_better_metric(other_metric)
                    other_label = _metric_display_label(other_metric, inverted=other_inv)
                    if other_label in used_labels:
                        other_label = f"{other_label} [{other_metric}]"[:200]
                    used_labels.add(other_label)
                    comparison_series[other_label] = [
                        (-val if other_inv else val)
                        for rec in active_rows
                        if (val := _lookup_record_metric(rec.metrics, other_metric)) is not None
                    ]
                if comparison_series:
                    try:
                        overlay_payload: dict[str, Any] = {
                            "labels": common_labels,
                            "scores": primary_scores,
                            "score_label": primary_label,
                            "comparison_series": comparison_series,
                            "enrichment_fractions": enrichment_fractions,
                            "alpha": float(req.alpha),
                        }
                        overlay_ref, overlay_res = await _run_tool_async(
                            active_client, workspace_id, "ranking.classification_metrics", overlay_payload
                        )
                        _record_tool_invoked(tools_invoked, "ranking.classification_metrics")
                        roc_overlay_stats_run = overlay_ref
                        if len(common_labels) == metric_labeled_counts.get(primary_metric):
                            leaderboard[0].stats_run = overlay_ref
                            leaderboard[0].raw_result = dict(overlay_res)
                    except StatsToolkitValidationError as exc:
                        partial_reasons.append(f"classification_overlay: {exc}")

        # B. Hypergeometric enrichment (inference.hypergeometric_enrichment)
        enrich_cat = req.enrichment_category.strip() if isinstance(req.enrichment_category, str) else ""
        if not enrich_cat:
            enrichment_out = EnrichmentSummary(
                status="skipped",
                reason="No enrichment_category specified",
                category=None,
            )
        else:
            labeled = [r for r in records if r.label_positive is not None]
            if labeled and n_positive > 0:
                population_size = len(labeled)
                population_successes = sum(1 for r in labeled if r.category == enrich_cat)
                sample_size = n_positive
                observed_successes = sum(
                    1 for r in labeled if r.label_positive is True and r.category == enrich_cat
                )
            else:
                scored = [r for r in records if _lookup_record_metric(r.metrics, reg_metric) is not None]
                scored.sort(
                    key=lambda r: _lookup_record_metric(r.metrics, reg_metric) or 0.0,
                    reverse=not is_lower_is_better_metric(reg_metric),
                )
                population_size = len(scored)
                population_successes = sum(1 for r in scored if r.category == enrich_cat)
                sample_size = max(1, int(math.ceil(population_size * req.top_k_fraction))) if population_size else 0
                top_slice = scored[:sample_size]
                observed_successes = sum(1 for r in top_slice if r.category == enrich_cat)

            if population_size < 1 or sample_size < 1:
                enrichment_out = EnrichmentSummary(
                    status="skipped",
                    reason="Insufficient observations for hypergeometric enrichment",
                    category=enrich_cat,
                )
                partial_reasons.append(enrichment_out.reason or "enrichment skipped")
            else:
                try:
                    hyp_payload = {
                        "population_size": int(population_size),
                        "population_successes": int(population_successes),
                        "sample_size": int(sample_size),
                        "observed_successes": int(observed_successes),
                        "alternative": "greater",
                        "alpha": float(req.alpha),
                    }
                    hyp_ref, hyp_res = await _run_tool_async(
                        active_client, workspace_id, "inference.hypergeometric_enrichment", hyp_payload
                    )
                    _record_tool_invoked(tools_invoked, "inference.hypergeometric_enrichment")
                    enrichment_out = EnrichmentSummary(
                        status="completed",
                        reason=None,
                        category=enrich_cat,
                        p_value=_safe_finite_float(hyp_res.get("p_value")),
                        fold_enrichment=_safe_finite_float(hyp_res.get("fold_enrichment")),
                        raw_result=dict(hyp_res),
                        stats_run=hyp_ref,
                    )
                except StatsToolkitValidationError as exc:
                    enrichment_out = EnrichmentSummary(
                        status="skipped",
                        reason=str(exc),
                        category=enrich_cat,
                    )
                    partial_reasons.append(f"enrichment: {exc}")

        # C. Logistic regression (models.logistic_regression) when binary labels & >= 10 rows
        labeled_records = [r for r in records if r.label_positive is not None]
        candidate_features = [
            m
            for m in requested_metrics
            if sum(1 for r in labeled_records if _lookup_record_metric(r.metrics, m) is not None) >= 10
        ]
        complete_rows: list[_ResolvedCalibrationRecord] = []
        chosen_features: list[str] = []
        if candidate_features:
            joint = [
                r
                for r in labeled_records
                if all(_lookup_record_metric(r.metrics, m) is not None for m in candidate_features)
            ]
            if len(joint) >= max(10, len(candidate_features) + 2):
                complete_rows = joint
                chosen_features = candidate_features[:30]
            else:
                # Fall back to single metric with maximum labeled coverage
                best_feature = max(
                    candidate_features,
                    key=lambda m: sum(
                        1 for r in labeled_records if _lookup_record_metric(r.metrics, m) is not None
                    ),
                )
                complete_rows = [
                    r for r in labeled_records if _lookup_record_metric(r.metrics, best_feature) is not None
                ]
                chosen_features = [best_feature]

        y_log = [1 if r.label_positive else 0 for r in complete_rows]
        if len(complete_rows) < 10 or len(set(y_log)) < 2 or not chosen_features:
            logistic_out = LogisticRegressionSummary(
                status="skipped",
                reason="Logistic regression requires at least 10 complete binary-labeled rows with both classes",
            )
        else:
            x_log = [
                [_lookup_record_metric(r.metrics, m) for m in chosen_features]
                for r in complete_rows
            ]
            try:
                log_payload = {
                    "x": x_log,
                    "y": y_log,
                    "feature_names": chosen_features,
                    "fit_intercept": True,
                    "alpha": float(req.alpha),
                }
                log_ref, log_res = await _run_tool_async(
                    active_client, workspace_id, "models.logistic_regression", log_payload
                )
                _record_tool_invoked(tools_invoked, "models.logistic_regression")
                raw_coefs = log_res.get("coefficients") or []
                odds_ratios = [
                    dict(coef)
                    for coef in raw_coefs
                    if isinstance(coef, Mapping) and str(coef.get("name") or "").lower() != "intercept"
                ]
                logistic_out = LogisticRegressionSummary(
                    status="completed",
                    reason=None,
                    odds_ratios=odds_ratios,
                    raw_result=dict(log_res),
                    stats_run=log_ref,
                )
            except StatsToolkitValidationError as exc:
                logistic_out = LogisticRegressionSummary(status="skipped", reason=str(exc))
                partial_reasons.append(f"logistic_regression: {exc}")

        # D. Robust linear regression (models.robust_linear) when continuous assay_value is provided
        assay_rows = [
            (r.assay_value, val)
            for r in records
            if r.assay_value is not None and (val := _lookup_record_metric(r.metrics, reg_metric)) is not None
        ]
        if len(assay_rows) == 0:
            robust_out = RobustLinearSummary(
                status="skipped",
                reason="No continuous assay_value observations provided",
                metric=reg_metric,
            )
        elif len(assay_rows) < 3:
            robust_out = RobustLinearSummary(
                status="skipped",
                reason="Robust linear regression requires at least 3 paired assay_value observations",
                metric=reg_metric,
            )
            partial_reasons.append(robust_out.reason or "robust_linear skipped")
        else:
            rlm_payload = {
                "response": [y for y, _x in assay_rows],
                "numeric_predictors": [{reg_metric: x} for _y, x in assay_rows],
                "interactions": [],
                "include_intercept": True,
                "estimator": "huber_t",
                "scale_estimator": "mad",
                "tuning_constant": 1.345,
                "alpha": float(req.alpha),
                "max_iterations": 200,
            }
            try:
                rlm_ref, rlm_res = await _run_tool_async(
                    active_client, workspace_id, "models.robust_linear", rlm_payload
                )
                _record_tool_invoked(tools_invoked, "models.robust_linear")
                intercept_val: float | None = None
                slope_val: float | None = None
                for coef in rlm_res.get("coefficients") or []:
                    if not isinstance(coef, Mapping):
                        continue
                    term = str(coef.get("term") or "")
                    if term.lower() == "intercept":
                        intercept_val = _safe_finite_float(coef.get("estimate"))
                    elif term == reg_metric or slope_val is None:
                        slope_val = _safe_finite_float(coef.get("estimate"))
                robust_out = RobustLinearSummary(
                    status="completed",
                    reason=None,
                    metric=reg_metric,
                    slope=slope_val,
                    intercept=intercept_val,
                    raw_result=dict(rlm_res),
                    stats_run=rlm_ref,
                )
            except StatsToolkitValidationError as exc:
                robust_out = RobustLinearSummary(
                    status="skipped",
                    reason=str(exc),
                    metric=reg_metric,
                )
                partial_reasons.append(f"robust_linear: {exc}")
    except StatsToolkitUnavailableError as exc:
        reason = str(exc) or STATS_TOOLKIT_UNAVAILABLE_REASON
        return CalibrationScreeningResponse(
            stats_toolkit_status="unavailable",
            reason=reason,
            n_total=n_total,
            n_positive=n_positive,
            n_negative=n_negative,
            aggregation_unit=req.aggregation_unit,
            excluded_groups=excluded_groups_list,
            roc_overlay_stats_run=None,
            classification_leaderboard=[],
            enrichment=EnrichmentSummary(
                status="unavailable",
                reason=reason,
                category=req.enrichment_category,
            ),
            logistic_regression=LogisticRegressionSummary(status="unavailable", reason=reason),
            robust_linear=RobustLinearSummary(status="unavailable", reason=reason, metric=reg_metric),
            tools_invoked=[],
        )

    overall_status: Literal["ready", "partial"] = "partial" if partial_reasons else "ready"
    return CalibrationScreeningResponse(
        stats_toolkit_status=overall_status,
        reason="; ".join(partial_reasons) if partial_reasons else None,
        n_total=n_total,
        n_positive=n_positive,
        n_negative=n_negative,
        aggregation_unit=req.aggregation_unit,
        excluded_groups=excluded_groups_list,
        roc_overlay_stats_run=roc_overlay_stats_run,
        classification_leaderboard=leaderboard,
        enrichment=enrichment_out,
        logistic_regression=logistic_out,
        robust_linear=robust_out,
        tools_invoked=tools_invoked,
    )


# ---------------------------------------------------------------------------
# 5. Factorial Matrix (Batched Summary + Factorial ANOVA + PCA + Clustering + Contrasts)
# ---------------------------------------------------------------------------


def _select_anova_subgrid(
    row_levels: list[str],
    col_levels: list[str],
    cell_obs_counts: Mapping[tuple[str, str], int],
    *,
    explicit_rows: list[str] | None = None,
    explicit_cols: list[str] | None = None,
    max_levels_per_factor: int = 20,
    max_design_columns: int = 64,
) -> AnovaSubgridInfo:
    """Resolve explicit or largest complete non-empty rectangular sub-grid for factorial ANOVA."""
    row_set = set(row_levels)
    col_set = set(col_levels)

    def _build_info(
        rows: list[str],
        cols: list[str],
        mode: Literal["full", "explicit", "auto_largest_complete", "none"],
    ) -> AnovaSubgridInfo:
        n_cells = len(rows) * len(cols)
        n_obs = sum(cell_obs_counts.get((r, c), 0) for r in rows for c in cols)
        return AnovaSubgridInfo(
            rows=rows,
            cols=cols,
            dropped_rows=[r for r in row_levels if r not in rows],
            dropped_cols=[c for c in col_levels if c not in cols],
            selection_mode=mode,
            n_cells=n_cells,
            n_observations=n_obs,
            design_columns=n_cells,
            df_resid=n_obs - n_cells,
        )

    if explicit_rows is not None or explicit_cols is not None:
        if explicit_rows is not None:
            cleaned_rows = list(dict.fromkeys(r.strip() for r in explicit_rows if isinstance(r, str) and r.strip()))
            unknown_rows = [r for r in cleaned_rows if r not in row_set]
            if unknown_rows:
                raise ProteinStatsInputError(f"Unknown anova_subgrid_rows: {', '.join(unknown_rows)}")
        else:
            cleaned_rows = []
        if explicit_cols is not None:
            cleaned_cols = list(dict.fromkeys(c.strip() for c in explicit_cols if isinstance(c, str) and c.strip()))
            unknown_cols = [c for c in cleaned_cols if c not in col_set]
            if unknown_cols:
                raise ProteinStatsInputError(f"Unknown anova_subgrid_cols: {', '.join(unknown_cols)}")
        else:
            cleaned_cols = []

        if explicit_rows is not None and explicit_cols is None:
            complete = [
                c for c in col_levels if cleaned_rows and all(cell_obs_counts.get((r, c), 0) > 0 for r in cleaned_rows)
            ]
            cleaned_cols = complete if complete else list(col_levels)
        elif explicit_cols is not None and explicit_rows is None:
            complete = [
                r for r in row_levels if cleaned_cols and all(cell_obs_counts.get((r, c), 0) > 0 for c in cleaned_cols)
            ]
            cleaned_rows = complete if complete else list(row_levels)
        return _build_info(cleaned_rows, cleaned_cols, "explicit")

    n_rows = len(row_levels)
    n_cols = len(col_levels)
    if (
        2 <= n_rows <= max_levels_per_factor
        and 2 <= n_cols <= max_levels_per_factor
        and n_rows * n_cols <= max_design_columns
        and all(cell_obs_counts.get((r, c), 0) > 0 for r in row_levels for c in col_levels)
    ):
        return _build_info(list(row_levels), list(col_levels), "full")

    if n_rows < 2 or n_cols < 2:
        return _build_info([], [], "none")

    best_score: tuple[int, int, int] = (0, -1, -1)
    best_pair: tuple[list[int], list[int]] | None = None

    def _consider(r_indices: list[int], c_indices: list[int]) -> None:
        nonlocal best_score, best_pair
        if len(r_indices) < 2 or len(c_indices) < 2:
            return
        if len(r_indices) > max_levels_per_factor or len(c_indices) > max_levels_per_factor:
            return
        area = len(r_indices) * len(c_indices)
        if area > max_design_columns:
            return
        total_obs = sum(cell_obs_counts.get((row_levels[i], col_levels[j]), 0) for i in r_indices for j in c_indices)
        non_saturated = 1 if (total_obs >= 8 and total_obs > area) else 0
        score = (area, non_saturated, total_obs)
        if score > best_score:
            best_score = score
            best_pair = (list(r_indices), list(c_indices))

    row_masks = [
        sum((1 << j) for j, c in enumerate(col_levels) if cell_obs_counts.get((r, c), 0) > 0)
        for r in row_levels
    ]
    col_masks = [
        sum((1 << i) for i, r in enumerate(row_levels) if cell_obs_counts.get((r, c), 0) > 0)
        for c in col_levels
    ]

    def _bits_to_indices(mask: int, limit: int) -> list[int]:
        return [idx for idx in range(limit) if (mask >> idx) & 1]

    if min(n_rows, n_cols) <= 16:
        if n_rows <= n_cols:
            all_cols_mask = (1 << n_cols) - 1
            for k in range(2, min(n_rows, max_levels_per_factor) + 1):
                max_other = min(n_cols, max_levels_per_factor, max_design_columns // k)
                if max_other < 2:
                    break
                for r_subset in combinations(range(n_rows), k):
                    inter = all_cols_mask
                    for r_idx in r_subset:
                        inter &= row_masks[r_idx]
                        if inter == 0:
                            break
                    compat_cols = _bits_to_indices(inter, n_cols)
                    if len(compat_cols) < 2:
                        continue
                    if len(compat_cols) > max_other:
                        compat_cols = sorted(
                            compat_cols,
                            key=lambda j: (
                                sum(cell_obs_counts.get((row_levels[i], col_levels[j]), 0) for i in r_subset),
                                -j,
                            ),
                            reverse=True,
                        )[:max_other]
                        compat_cols.sort()
                    _consider(list(r_subset), compat_cols)
        else:
            all_rows_mask = (1 << n_rows) - 1
            for k in range(2, min(n_cols, max_levels_per_factor) + 1):
                max_other = min(n_rows, max_levels_per_factor, max_design_columns // k)
                if max_other < 2:
                    break
                for c_subset in combinations(range(n_cols), k):
                    inter = all_rows_mask
                    for c_idx in c_subset:
                        inter &= col_masks[c_idx]
                        if inter == 0:
                            break
                    compat_rows = _bits_to_indices(inter, n_rows)
                    if len(compat_rows) < 2:
                        continue
                    if len(compat_rows) > max_other:
                        compat_rows = sorted(
                            compat_rows,
                            key=lambda i: (
                                sum(cell_obs_counts.get((row_levels[i], col_levels[j]), 0) for j in c_subset),
                                -i,
                            ),
                            reverse=True,
                        )[:max_other]
                        compat_rows.sort()
                    _consider(compat_rows, list(c_subset))
    else:
        # Large matrix fallback: peel sparsest row/column until complete, then trim to cap
        cur_rows = list(range(n_rows))
        cur_cols = list(range(n_cols))
        while len(cur_rows) >= 2 and len(cur_cols) >= 2:
            row_fills = {
                i: sum(1 for j in cur_cols if cell_obs_counts.get((row_levels[i], col_levels[j]), 0) > 0)
                for i in cur_rows
            }
            col_fills = {
                j: sum(1 for i in cur_rows if cell_obs_counts.get((row_levels[i], col_levels[j]), 0) > 0)
                for j in cur_cols
            }
            min_r = min(cur_rows, key=lambda i: (row_fills[i], i))
            min_c = min(cur_cols, key=lambda j: (col_fills[j], j))
            if row_fills[min_r] == len(cur_cols) and col_fills[min_c] == len(cur_rows):
                while len(cur_rows) > max_levels_per_factor:
                    cur_rows.pop()
                while len(cur_cols) > max_levels_per_factor:
                    cur_cols.pop()
                while len(cur_rows) * len(cur_cols) > max_design_columns:
                    if len(cur_rows) >= len(cur_cols):
                        cur_rows.pop()
                    else:
                        cur_cols.pop()
                _consider(cur_rows, cur_cols)
                break
            if row_fills[min_r] / len(cur_cols) <= col_fills[min_c] / len(cur_rows):
                cur_rows.remove(min_r)
            else:
                cur_cols.remove(min_c)

    if best_pair is None:
        return _build_info([], [], "none")
    chosen_rows = [row_levels[i] for i in best_pair[0]]
    chosen_cols = [col_levels[j] for j in best_pair[1]]
    return _build_info(chosen_rows, chosen_cols, "auto_largest_complete")


def _generate_default_contrasts(
    row_levels: list[str],
    col_levels: list[str],
    unit_vectors: Mapping[tuple[str, str], list[float]],
    cell_expected_positive: Mapping[tuple[str, str], bool | None],
    *,
    max_contrasts: int = 32,
) -> list[tuple[str, str, str]]:
    """Auto-generate key positive-vs-negative and adjacent paralog contrasts per column."""
    generated: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()

    def _add(row_a: str, row_b: str, col: str) -> None:
        if row_a == row_b or len(generated) >= max_contrasts:
            return
        key = (row_a, row_b, col)
        rev_key = (row_b, row_a, col)
        if key in seen or rev_key in seen:
            return
        seen.add(key)
        generated.append(key)

    for col in col_levels:
        eligible = [r for r in row_levels if len(unit_vectors.get((r, col), ())) >= 2]
        if len(eligible) < 2:
            continue
        pos_rows = [r for r in eligible if cell_expected_positive.get((r, col)) is True]
        neg_rows = [r for r in eligible if cell_expected_positive.get((r, col)) is False]
        for pr in pos_rows:
            for nr in neg_rows:
                _add(pr, nr, col)
        for idx in range(len(eligible) - 1):
            _add(eligible[idx], eligible[idx + 1], col)
        if len(generated) >= max_contrasts:
            break
    return generated


def _compute_linear_quantile(sorted_vals: list[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])


def _compute_seed_iqr(values: list[float]) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return 0.0
    s = sorted(values)
    return _compute_linear_quantile(s, 0.75) - _compute_linear_quantile(s, 0.25)


def _classify_calibration_band(
    value: float | None,
    threshold: float | None,
    margin: float,
    *,
    lower_is_better: bool,
) -> Literal["above", "gray_zone", "below"] | None:
    if value is None or threshold is None:
        return None
    if lower_is_better:
        if value <= threshold - margin:
            return "above"
        if value > threshold + margin:
            return "below"
        return "gray_zone"
    if value >= threshold + margin:
        return "above"
    if value < threshold - margin:
        return "below"
    return "gray_zone"


def _euclidean_distance_matrix(rows: list[list[float]]) -> list[list[float]]:
    n = len(rows)
    matrix: list[list[float]] = [[0.0] * n for _ in range(n)]
    for i in range(n):
        ri = rows[i]
        for j in range(i + 1, n):
            rj = rows[j]
            dist = math.sqrt(sum((a - b) * (a - b) for a, b in zip(ri, rj)))
            matrix[i][j] = dist
            matrix[j][i] = dist
    return matrix


@report_scope
async def run_factorial_matrix(
    session: AsyncSession,
    req: FactorialMatrixRequest,
    client: StatsToolkitClient | None = None,
) -> FactorialMatrixResponse:
    from services.analysis_registry import PROTEIN_FACTORIAL_MATRIX_V1
    from services.project_cohort_stats import lookup_cached_protein_stats_run, persist_protein_stats_run

    job_ids = [r.job_id for r in req.factor_rows if r.job_id]
    req_dump = req.model_dump(mode="json")
    cached_id, cached_dict, sel_sig, params_hash, input_sig = await lookup_cached_protein_stats_run(
        session,
        analysis_type=PROTEIN_FACTORIAL_MATRIX_V1,
        request_payload=req_dump,
        job_ids=job_ids,
        force_refresh=req.force_refresh,
    )
    if cached_id and cached_dict:
        cached_dict["analysis_run_id"] = cached_id
        cached_dict["cache_hit"] = True
        return FactorialMatrixResponse.model_validate(cached_dict)

    resp = await _compute_factorial_matrix(session, req, client=client)
    if resp.stats_toolkit_status in {"ready", "partial"}:
        saved_id = await persist_protein_stats_run(
            session,
            analysis_type=PROTEIN_FACTORIAL_MATRIX_V1,
            request_payload=req_dump,
            job_ids=job_ids,
            selection_sig=sel_sig,
            params_hash=params_hash,
            input_sig=input_sig,
            response_dict=resp.model_dump(mode="json"),
            summary_extra={"metric": resp.metric, "n_cells": len(resp.matrix_cells)},
        )
        if saved_id:
            resp.analysis_run_id = saved_id
    return resp


async def _compute_factorial_matrix(
    session: AsyncSession,
    req: FactorialMatrixRequest,
    client: StatsToolkitClient | None = None,
) -> FactorialMatrixResponse:
    """Run factorial matrix summaries, factorial ANOVA, PCA, clustering, and Mann-Whitney contrasts via Stats Toolkit."""
    if not req.factor_rows:
        raise ProteinStatsInputError("factor_rows must contain at least one cell specification")

    row_levels: list[str] = []
    col_levels: list[str] = []
    normalized_specs: list[tuple[str, str, str, FactorialCellSpec]] = []
    for spec in req.factor_rows:
        jid = (spec.job_id or "").strip()
        row_f = (spec.row_factor or "").strip()
        col_f = (spec.col_factor or "").strip()
        if not jid or not row_f or not col_f:
            raise ProteinStatsInputError("Each factor_rows entry requires non-empty job_id, row_factor, and col_factor")
        if row_f not in row_levels:
            row_levels.append(row_f)
        if col_f not in col_levels:
            col_levels.append(col_f)
        normalized_specs.append((jid, row_f, col_f, spec))

    # Upfront structural validation (HTTP 422 regardless of Stats Toolkit availability)
    row_level_set = set(row_levels)
    col_level_set = set(col_levels)
    if req.anova_subgrid_rows is not None:
        cleaned_sub_rows = [r.strip() for r in req.anova_subgrid_rows if isinstance(r, str) and r.strip()]
        unknown_rows = [r for r in cleaned_sub_rows if r not in row_level_set]
        if unknown_rows:
            raise ProteinStatsInputError(f"Unknown anova_subgrid_rows: {', '.join(unknown_rows)}")
    if req.anova_subgrid_cols is not None:
        cleaned_sub_cols = [c.strip() for c in req.anova_subgrid_cols if isinstance(c, str) and c.strip()]
        unknown_cols = [c for c in cleaned_sub_cols if c not in col_level_set]
        if unknown_cols:
            raise ProteinStatsInputError(f"Unknown anova_subgrid_cols: {', '.join(unknown_cols)}")
    if req.contrasts is not None:
        for row_a_raw, row_b_raw, col_raw in req.contrasts:
            if not (row_a_raw or "").strip() or not (row_b_raw or "").strip() or not (col_raw or "").strip():
                raise ProteinStatsInputError("Each contrast tuple (row_a, row_b, col) must have non-empty strings")

    # Load all referenced jobs once (404 on missing job)
    loaded_jobs: dict[str, tuple[Job, list[Design]]] = {}
    for jid, _r, _c, _spec in normalized_specs:
        if jid not in loaded_jobs:
            loaded_jobs[jid] = await _load_job_and_designs(session, jid, include_children=True)

    # Assemble deduplicated designs per (row_factor, col_factor) cell and per (job_id, seed)
    cell_job_ids: dict[tuple[str, str], list[str]] = {}
    cell_labels: dict[tuple[str, str], str | None] = {}
    cell_expected_positive: dict[tuple[str, str], bool | None] = {}
    cell_subgroups: dict[tuple[str, str], str | None] = {}
    cell_seen_designs: dict[tuple[str, str], set[str]] = {}
    cell_all_samples: dict[tuple[str, str], list[float]] = {}
    cell_seed_samples: dict[tuple[str, str], dict[tuple[str, str], list[float]]] = {}
    cell_job_samples: dict[tuple[str, str], dict[str, list[float]]] = {}
    row_subgroups: dict[str, str | None] = {}

    for jid, row_f, col_f, spec in normalized_specs:
        cell_key = (row_f, col_f)
        job, designs = loaded_jobs[jid]
        cell_job_ids.setdefault(cell_key, [])
        if jid not in cell_job_ids[cell_key]:
            cell_job_ids[cell_key].append(jid)
        if cell_key not in cell_labels:
            cell_labels[cell_key] = (
                spec.label.strip() if isinstance(spec.label, str) and spec.label.strip() else str(job.name or jid)
            )
        if cell_key not in cell_expected_positive and spec.expected_positive is not None:
            cell_expected_positive[cell_key] = spec.expected_positive
        if cell_key not in cell_subgroups and isinstance(spec.subgroup, str) and spec.subgroup.strip():
            cell_subgroups[cell_key] = spec.subgroup.strip()
        if row_f not in row_subgroups and isinstance(spec.subgroup, str) and spec.subgroup.strip():
            row_subgroups[row_f] = spec.subgroup.strip()

        seen_ids = cell_seen_designs.setdefault(cell_key, set())
        all_vals = cell_all_samples.setdefault(cell_key, [])
        seed_map = cell_seed_samples.setdefault(cell_key, {})
        job_map = cell_job_samples.setdefault(cell_key, {})

        for design in designs:
            did = str(design.id)
            if did in seen_ids:
                continue
            seen_ids.add(did)
            val = extract_design_metric(design, req.metric, chain_pair=req.chain_pair)
            if val is None:
                continue
            all_vals.append(val)
            seed_key = extract_design_cluster_key(design, "seed") or f"job_{design.job_id}"
            seed_map.setdefault((jid, seed_key), []).append(val)
            job_map.setdefault(jid, []).append(val)

    def _unavailable_response(reason: str) -> FactorialMatrixResponse:
        skeleton_cells: list[FactorialMatrixCell] = []
        for r in row_levels:
            for c in col_levels:
                ckey = (r, c)
                if ckey not in cell_job_ids:
                    continue
                jids = cell_job_ids[ckey]
                skeleton_cells.append(
                    FactorialMatrixCell(
                        row_factor=r,
                        col_factor=c,
                        job_id=jids[0],
                        job_ids=list(jids),
                        label=cell_labels.get(ckey),
                        expected_positive=cell_expected_positive.get(ckey),
                        subgroup=cell_subgroups.get(ckey),
                        n_designs=len(cell_all_samples.get(ckey, [])),
                        n_seeds=len(cell_seed_samples.get(ckey, {})),
                        n_units=0,
                    )
                )
        return FactorialMatrixResponse(
            stats_toolkit_status="unavailable",
            reason=reason,
            project_id=req.project_id,
            metric=req.metric,
            aggregation_unit=req.aggregation_unit,
            row_levels=row_levels,
            col_levels=col_levels,
            matrix_cells=skeleton_cells,
            summary_stats_run=None,
            anova_subgrid=AnovaSubgridInfo(),
            factorial_anova=FactorialAnovaSummary(status="unavailable", reason=reason),
            pca=FactorialPcaSummary(status="unavailable", reason=reason),
            clustering=FactorialClusteringSummary(status="unavailable", reason=reason),
            contrasts=FactorialContrastsSummary(status="unavailable", reason=reason),
            tools_invoked=[],
        )

    active_client = client if client is not None else get_stats_toolkit_client()
    try:
        workspace_id = (
            req.workspace_id.strip()
            if isinstance(req.workspace_id, str) and req.workspace_id.strip()
            else await _resolve_workspace_async(active_client)
        )
    except StatsToolkitUnavailableError as exc:
        return _unavailable_response(str(exc) or STATS_TOOLKIT_UNAVAILABLE_REASON)

    tools_invoked: list[str] = []
    partial_reasons: list[str] = []

    try:
        # 1. Batched descriptive.summary for raw cell samples, per-seed means, and per-job medians (zero local math)
        batch1_columns: dict[str, list[float]] = {}
        ordered_cell_keys = [
            (r, c) for r in row_levels for c in col_levels if (r, c) in cell_job_ids
        ]
        seed_col_keys: dict[tuple[str, str], list[str]] = {}
        job_col_keys: dict[tuple[str, str], list[str]] = {}
        for c_idx, ckey in enumerate(ordered_cell_keys):
            raw_vals = cell_all_samples.get(ckey, [])
            if raw_vals:
                batch1_columns[f"c{c_idx}::raw"] = raw_vals
            s_keys: list[str] = []
            for s_idx, (_seed_pair, svals) in enumerate(cell_seed_samples.get(ckey, {}).items()):
                if svals:
                    col_k = f"c{c_idx}::s{s_idx}"
                    batch1_columns[col_k] = svals
                    s_keys.append(col_k)
            seed_col_keys[ckey] = s_keys
            if req.aggregation_unit == "job_median":
                j_keys: list[str] = []
                for j_idx, (_jid, jvals) in enumerate(cell_job_samples.get(ckey, {}).items()):
                    if jvals:
                        col_k = f"c{c_idx}::j{j_idx}"
                        batch1_columns[col_k] = jvals
                        j_keys.append(col_k)
                job_col_keys[ckey] = j_keys

        summary_run_ref, batch1_out = await _run_descriptive_summary_batched(
            active_client, workspace_id, batch1_columns, tools_invoked
        )

        # Extract per-seed means & analysis unit vectors
        cell_seed_means: dict[tuple[str, str], list[float]] = {}
        cell_unit_vectors: dict[tuple[str, str], list[float]] = {}
        batch2_columns: dict[str, list[float]] = {}

        for c_idx, ckey in enumerate(ordered_cell_keys):
            s_means: list[float] = []
            for sk in seed_col_keys.get(ckey, []):
                stat = batch1_out.get(sk)
                if isinstance(stat, Mapping):
                    mval = _safe_finite_float(stat.get("mean"))
                    if mval is not None:
                        s_means.append(mval)
            cell_seed_means[ckey] = s_means

            if req.aggregation_unit == "seed_mean":
                cell_unit_vectors[ckey] = list(s_means)
                if s_means:
                    batch2_columns[f"c{c_idx}::unit"] = s_means
            elif req.aggregation_unit == "job_median":
                j_meds: list[float] = []
                for jk in job_col_keys.get(ckey, []):
                    stat = batch1_out.get(jk)
                    if isinstance(stat, Mapping):
                        med_v = _safe_finite_float(stat.get("median"))
                        if med_v is not None:
                            j_meds.append(med_v)
                cell_unit_vectors[ckey] = j_meds
                if len(j_meds) >= 2:
                    batch2_columns[f"c{c_idx}::unit"] = j_meds
            else:  # design_sample
                cell_unit_vectors[ckey] = list(cell_all_samples.get(ckey, []))

            if req.aggregation_unit != "seed_mean" and s_means:
                batch2_columns[f"c{c_idx}::seeds"] = s_means

        batch2_out: dict[str, Mapping[str, Any]] = {}
        if batch2_columns:
            unit_run_ref, batch2_out = await _run_descriptive_summary_batched(
                active_client, workspace_id, batch2_columns, tools_invoked
            )
            if unit_run_ref is not None:
                summary_run_ref = unit_run_ref

        # Build matrix_cells and cell summary lookup for PCA/clustering
        matrix_cells: list[FactorialMatrixCell] = []
        cell_summary_val: dict[tuple[str, str], float] = {}
        cell_obs_counts: dict[tuple[str, str], int] = {}
        lower_is_better = is_lower_is_better_metric(req.metric)
        cal_threshold = _safe_finite_float(req.calibration_threshold)
        cal_margin_raw = _safe_finite_float(req.calibration_gray_margin)
        cal_margin = 0.05 if cal_margin_raw is None else cal_margin_raw

        for c_idx, ckey in enumerate(ordered_cell_keys):
            r, c = ckey
            jids = cell_job_ids[ckey]
            raw_stat = batch1_out.get(f"c{c_idx}::raw")
            unit_stat = batch2_out.get(f"c{c_idx}::unit")
            active_stat = unit_stat if isinstance(unit_stat, Mapping) else (
                raw_stat if isinstance(raw_stat, Mapping) else {}
            )
            mean_v = _safe_finite_float(active_stat.get("mean"))
            median_v = _safe_finite_float(active_stat.get("median"))
            std_v = _safe_finite_float(active_stat.get("std"))
            iqr_v = _safe_finite_float(active_stat.get("iqr"))
            q1_v = _safe_finite_float(active_stat.get("q1"))
            q3_v = _safe_finite_float(active_stat.get("q3"))
            min_v = _safe_finite_float(active_stat.get("min"))
            max_v = _safe_finite_float(active_stat.get("max"))
            unit_vec = cell_unit_vectors.get(ckey, [])
            cell_obs_counts[ckey] = len(unit_vec)

            if req.aggregation_unit == "job_median":
                summary_v = median_v if median_v is not None else mean_v
            else:
                summary_v = mean_v if mean_v is not None else median_v
            if summary_v is not None:
                cell_summary_val[ckey] = summary_v

            s_means = list(cell_seed_means.get(ckey, []))
            seed_stat = unit_stat if req.aggregation_unit == "seed_mean" else batch2_out.get(f"c{c_idx}::seeds")
            if s_means:
                seed_min_v = _safe_finite_float(seed_stat.get("min")) if isinstance(seed_stat, Mapping) else None
                if seed_min_v is None:
                    seed_min_v = min(s_means)
                seed_max_v = _safe_finite_float(seed_stat.get("max")) if isinstance(seed_stat, Mapping) else None
                if seed_max_v is None:
                    seed_max_v = max(s_means)
                seed_iqr_v = _safe_finite_float(seed_stat.get("iqr")) if isinstance(seed_stat, Mapping) else None
                if seed_iqr_v is None:
                    seed_iqr_v = _compute_seed_iqr(s_means)
                seed_values_out: list[float] | None = list(s_means)
            else:
                seed_min_v = None
                seed_max_v = None
                seed_iqr_v = None
                seed_values_out = []

            cal_value = mean_v if mean_v is not None else summary_v
            cal_band = _classify_calibration_band(
                cal_value,
                cal_threshold,
                cal_margin,
                lower_is_better=lower_is_better,
            )

            matrix_cells.append(
                FactorialMatrixCell(
                    row_factor=r,
                    col_factor=c,
                    job_id=jids[0],
                    job_ids=list(jids),
                    label=cell_labels.get(ckey),
                    expected_positive=cell_expected_positive.get(ckey),
                    subgroup=cell_subgroups.get(ckey),
                    n_designs=len(cell_all_samples.get(ckey, [])),
                    n_seeds=len(s_means),
                    n_units=len(unit_vec),
                    mean=mean_v,
                    median=median_v,
                    std=std_v,
                    iqr=iqr_v,
                    q1=q1_v,
                    q3=q3_v,
                    min=min_v,
                    max=max_v,
                    summary_value=summary_v,
                    seed_means=s_means,
                    seed_min=seed_min_v,
                    seed_max=seed_max_v,
                    seed_iqr=seed_iqr_v,
                    seed_values=seed_values_out,
                    calibration_band=cal_band,
                )
            )

        # 2. Factorial ANOVA (inference.factorial_anova) on complete rectangular sub-grid
        anova_subgrid = _select_anova_subgrid(
            row_levels,
            col_levels,
            cell_obs_counts,
            explicit_rows=req.anova_subgrid_rows,
            explicit_cols=req.anova_subgrid_cols,
        )
        sub_rows = anova_subgrid.rows
        sub_cols = anova_subgrid.cols
        empty_in_subgrid = [
            f"{r}×{c}" for r in sub_rows for c in sub_cols if cell_obs_counts.get((r, c), 0) < 1
        ]
        if len(sub_rows) < 2 or len(sub_cols) < 2:
            anova_out = FactorialAnovaSummary(
                status="skipped",
                reason="Factorial ANOVA requires a complete sub-grid of at least 2 row_factor levels and 2 col_factor levels",
            )
            partial_reasons.append(anova_out.reason or "factorial_anova skipped")
        elif empty_in_subgrid:
            anova_out = FactorialAnovaSummary(
                status="skipped",
                reason=f"Active factorial sub-grid contains empty cells: {', '.join(empty_in_subgrid[:6])}",
            )
            partial_reasons.append(anova_out.reason or "factorial_anova skipped")
        elif len(sub_rows) > 20 or len(sub_cols) > 20 or len(sub_rows) * len(sub_cols) > 64:
            anova_out = FactorialAnovaSummary(
                status="skipped",
                reason=(
                    f"Active factorial sub-grid ({len(sub_rows)}x{len(sub_cols)}={len(sub_rows) * len(sub_cols)} cells) "
                    "exceeds Stats Toolkit limits (max 20 levels per factor and 64 design columns)"
                ),
            )
            partial_reasons.append(anova_out.reason or "factorial_anova skipped")
        elif anova_subgrid.n_observations < 8:
            anova_out = FactorialAnovaSummary(
                status="skipped",
                reason=f"Factorial ANOVA requires at least 8 observations in active sub-grid (got {anova_subgrid.n_observations})",
            )
            partial_reasons.append(anova_out.reason or "factorial_anova skipped")
        elif anova_subgrid.df_resid <= 0:
            anova_out = FactorialAnovaSummary(
                status="skipped",
                reason=(
                    f"Factorial design is saturated (n_obs={anova_subgrid.n_observations} <= "
                    f"{len(sub_rows)}x{len(sub_cols)}={anova_subgrid.design_columns} design columns, "
                    f"df_resid={anova_subgrid.df_resid}); single-seed cells require replicate seeds or design_sample aggregation"
                ),
            )
            partial_reasons.append(anova_out.reason or "factorial_anova skipped")
        else:
            anova_values: list[float] = []
            anova_factor_a: list[str] = []
            anova_factor_b: list[str] = []
            for r in sub_rows:
                for c in sub_cols:
                    for val in cell_unit_vectors.get((r, c), []):
                        anova_values.append(val)
                        anova_factor_a.append(r)
                        anova_factor_b.append(c)
            anova_payload = {
                "values": anova_values,
                "factor_a": anova_factor_a,
                "factor_b": anova_factor_b,
                "include_interaction": True,
                "sum_of_squares": "type_2",
                "alpha": float(req.alpha),
                "factor_a_level_order": list(sub_rows),
                "factor_b_level_order": list(sub_cols),
            }
            try:
                anova_ref, anova_res = await _run_tool_async(
                    active_client, workspace_id, "inference.factorial_anova", anova_payload
                )
                _record_tool_invoked(tools_invoked, "inference.factorial_anova")
                anova_out = FactorialAnovaSummary(
                    status="completed",
                    reason=None,
                    anova_table=list(anova_res.get("anova_table") or []),
                    cell_summaries=list(anova_res.get("cell_summaries") or []),
                    marginal_summaries=list(anova_res.get("marginal_summaries") or []),
                    residual_degrees_of_freedom=(
                        int(anova_res["residual_degrees_of_freedom"])
                        if isinstance(anova_res.get("residual_degrees_of_freedom"), (int, float))
                        else anova_subgrid.df_resid
                    ),
                    raw_result=dict(anova_res),
                    stats_run=anova_ref,
                )
            except StatsToolkitValidationError as exc:
                anova_out = FactorialAnovaSummary(status="skipped", reason=str(exc))
                partial_reasons.append(f"factorial_anova: {exc}")

        # 3. Distance clustering + PCA on row_factor x complete col_factor summary matrix
        active_rows = [
            r for r in row_levels if any((r, c) in cell_summary_val for c in col_levels)
        ]
        complete_cols = [
            c for c in col_levels if active_rows and all((r, c) in cell_summary_val for r in active_rows)
        ]
        dropped_pca_cols = [c for c in col_levels if c not in complete_cols]
        summary_matrix = [
            [cell_summary_val[(r, c)] for c in complete_cols]
            for r in active_rows
        ]

        pca_group_labels: list[str] | None = None
        if len(active_rows) < 3 or len(complete_cols) < 1:
            clustering_out = FactorialClusteringSummary(
                status="skipped",
                reason="Distance clustering requires at least 3 rows and 1 complete column with finite values",
                row_labels=active_rows,
            )
            partial_reasons.append(clustering_out.reason or "clustering skipped")
        else:
            dist_matrix = _euclidean_distance_matrix(summary_matrix)
            eff_k = max(1, min(int(req.pca_n_clusters), len(active_rows)))
            clust_payload = {
                "distance_matrix": dist_matrix,
                "method": "hierarchical",
                "linkage": "average",
                "n_clusters": eff_k,
                "mds_components": min(2, len(active_rows) - 1),
            }
            try:
                clust_ref, clust_res = await _run_tool_async(
                    active_client, workspace_id, "multivariate.distance_clustering", clust_payload
                )
                _record_tool_invoked(tools_invoked, "multivariate.distance_clustering")
                raw_labels = [int(lbl) for lbl in (clust_res.get("labels") or [])]
                cluster_entries: list[FactorialClusterEntry] = []
                for c_item in clust_res.get("clusters") or []:
                    if not isinstance(c_item, Mapping):
                        continue
                    med_idx = int(c_item.get("medoid_index", 0))
                    mem_indices = [int(i) for i in (c_item.get("member_indices") or [])]
                    cluster_entries.append(
                        FactorialClusterEntry(
                            cluster_id=int(c_item.get("cluster_id", len(cluster_entries) + 1)),
                            size=int(c_item.get("size", len(mem_indices))),
                            medoid_index=med_idx,
                            medoid_label=active_rows[med_idx] if 0 <= med_idx < len(active_rows) else None,
                            mean_intra_distance=_safe_finite_float(c_item.get("mean_intra_distance")),
                            member_indices=mem_indices,
                            member_labels=[active_rows[i] for i in mem_indices if 0 <= i < len(active_rows)],
                        )
                    )
                if len(raw_labels) == len(active_rows):
                    pca_group_labels = [f"Cluster {lbl}" for lbl in raw_labels]
                clustering_out = FactorialClusteringSummary(
                    status="completed",
                    reason=None,
                    row_labels=active_rows,
                    n_clusters=int(clust_res.get("n_clusters", len(cluster_entries))),
                    labels=raw_labels,
                    clusters=cluster_entries,
                    silhouette_mean=_safe_finite_float(clust_res.get("silhouette_mean")),
                    mds_coordinates=list(clust_res.get("mds_coordinates") or []),
                    raw_result=dict(clust_res),
                    stats_run=clust_ref,
                )
            except StatsToolkitValidationError as exc:
                clustering_out = FactorialClusteringSummary(
                    status="skipped",
                    reason=str(exc),
                    row_labels=active_rows,
                )
                partial_reasons.append(f"clustering: {exc}")

        if pca_group_labels is None and active_rows and all(row_subgroups.get(r) for r in active_rows):
            pca_group_labels = [str(row_subgroups[r]) for r in active_rows]

        if len(active_rows) < 2 or len(complete_cols) < 1:
            pca_out = FactorialPcaSummary(
                status="skipped",
                reason="PCA requires at least 2 rows and 1 complete column with no missing values",
                row_labels=active_rows,
                feature_names=complete_cols,
                dropped_cols=dropped_pca_cols,
            )
            partial_reasons.append(pca_out.reason or "pca skipped")
        else:
            pca_payload: dict[str, Any] = {
                "matrix": summary_matrix,
                "n_components": min(3, len(active_rows), len(complete_cols)),
                "standardize": False,
                "feature_names": list(complete_cols),
                "sample_labels": [str(r)[:200] for r in active_rows],
            }
            if pca_group_labels and len(pca_group_labels) == len(active_rows):
                pca_payload["group_labels"] = [str(g)[:200] for g in pca_group_labels]
            try:
                pca_ref, pca_res = await _run_tool_async(
                    active_client, workspace_id, "multivariate.pca", pca_payload
                )
                _record_tool_invoked(tools_invoked, "multivariate.pca")
                pca_out = FactorialPcaSummary(
                    status="completed",
                    reason=None,
                    row_labels=active_rows,
                    feature_names=list(pca_res.get("feature_names") or complete_cols),
                    dropped_cols=dropped_pca_cols,
                    group_labels=list(pca_res.get("group_labels") or (pca_group_labels or [])),
                    explained_variance_ratio=[
                        float(v) for v in (pca_res.get("explained_variance_ratio") or [])
                    ],
                    scores=list(pca_res.get("scores") or []),
                    loadings=list(pca_res.get("loadings") or []),
                    group_summaries=list(pca_res.get("group_summaries") or []),
                    raw_result=dict(pca_res),
                    stats_run=pca_ref,
                )
            except StatsToolkitValidationError as exc:
                pca_out = FactorialPcaSummary(
                    status="skipped",
                    reason=str(exc),
                    row_labels=active_rows,
                    feature_names=complete_cols,
                    dropped_cols=dropped_pca_cols,
                )
                partial_reasons.append(f"pca: {exc}")

        # 4. Pairwise contrasts (inference.mann_whitney_u + BH-FDR via inference.adjust_p_values)
        if req.contrasts is not None:
            requested_contrasts: list[tuple[str, str, str]] = []
            seen_c: set[tuple[str, str, str]] = set()
            for row_a_raw, row_b_raw, col_raw in req.contrasts:
                ra = (row_a_raw or "").strip()
                rb = (row_b_raw or "").strip()
                col = (col_raw or "").strip()
                if not ra or not rb or not col:
                    raise ProteinStatsInputError("Each contrast tuple (row_a, row_b, col) must have non-empty strings")
                if ra == rb:
                    continue
                ctup = (ra, rb, col)
                if ctup not in seen_c:
                    seen_c.add(ctup)
                    requested_contrasts.append(ctup)
        else:
            requested_contrasts = _generate_default_contrasts(
                row_levels,
                col_levels,
                cell_unit_vectors,
                cell_expected_positive,
            )

        contrast_items: list[FactorialContrastEntry] = []
        fdr_indices: list[int] = []
        fdr_p_values: list[float] = []
        fdr_labels: list[str] = []
        first_mwu_run: dict[str, Any] | None = None

        for ra, rb, col in requested_contrasts:
            cid = f"{ra} vs {rb} @ {col}"
            vec_a = cell_unit_vectors.get((ra, col), [])
            vec_b = cell_unit_vectors.get((rb, col), [])
            if len(vec_a) < 2 or len(vec_b) < 2:
                skip_reason = (
                    f"Mann-Whitney U requires at least 2 observations per cell (got n_a={len(vec_a)}, n_b={len(vec_b)})"
                )
                contrast_items.append(
                    FactorialContrastEntry(
                        contrast_id=cid,
                        row_a=ra,
                        row_b=rb,
                        col_factor=col,
                        status="skipped",
                        reason=skip_reason,
                        n_a=len(vec_a),
                        n_b=len(vec_b),
                    )
                )
                if req.contrasts is not None:
                    partial_reasons.append(f"contrast({cid}): {skip_reason}")
                continue
            try:
                mwu_payload = {
                    "group1": vec_a,
                    "group2": vec_b,
                    "alternative": "two_sided",
                    "method": "auto",
                    "alpha": float(req.alpha),
                }
                mwu_ref, mwu_res = await _run_tool_async(
                    active_client, workspace_id, "inference.mann_whitney_u", mwu_payload
                )
                _record_tool_invoked(tools_invoked, "inference.mann_whitney_u")
                if first_mwu_run is None:
                    first_mwu_run = mwu_ref
                p_val = _safe_finite_float(mwu_res.get("p_value"))
                g1 = mwu_res.get("group1") if isinstance(mwu_res.get("group1"), Mapping) else {}
                g2 = mwu_res.get("group2") if isinstance(mwu_res.get("group2"), Mapping) else {}
                if p_val is not None:
                    fdr_indices.append(len(contrast_items))
                    fdr_p_values.append(p_val)
                    fdr_labels.append(cid[:200])
                contrast_items.append(
                    FactorialContrastEntry(
                        contrast_id=cid,
                        row_a=ra,
                        row_b=rb,
                        col_factor=col,
                        status="completed",
                        reason=None,
                        n_a=len(vec_a),
                        n_b=len(vec_b),
                        median_a=_safe_finite_float(g1.get("median")),
                        median_b=_safe_finite_float(g2.get("median")),
                        u_statistic=_safe_finite_float(mwu_res.get("statistic")),
                        p_value=p_val,
                        fdr_q=None,
                        significant=bool(mwu_res["significant"]) if isinstance(mwu_res.get("significant"), bool) else None,
                        cliffs_delta=_safe_finite_float(mwu_res.get("cliffs_delta")),
                        rank_biserial_correlation=_safe_finite_float(mwu_res.get("rank_biserial_correlation")),
                        stats_run=mwu_ref,
                    )
                )
            except StatsToolkitValidationError as exc:
                contrast_items.append(
                    FactorialContrastEntry(
                        contrast_id=cid,
                        row_a=ra,
                        row_b=rb,
                        col_factor=col,
                        status="skipped",
                        reason=str(exc),
                        n_a=len(vec_a),
                        n_b=len(vec_b),
                    )
                )
                partial_reasons.append(f"contrast({cid}): {exc}")

        contrasts_run_ref: dict[str, Any] | None = first_mwu_run
        if len(fdr_p_values) >= 2:
            try:
                fdr_payload = {
                    "p_values": fdr_p_values,
                    "method": "benjamini_hochberg",
                    "alpha": float(req.alpha),
                    "labels": fdr_labels,
                }
                fdr_ref, fdr_res = await _run_tool_async(
                    active_client, workspace_id, "inference.adjust_p_values", fdr_payload
                )
                _record_tool_invoked(tools_invoked, "inference.adjust_p_values")
                contrasts_run_ref = fdr_ref
                adjusted = fdr_res.get("adjusted_p_values") or []
                rejected = fdr_res.get("rejected") or []
                for pos, item_idx in enumerate(fdr_indices):
                    if pos < len(adjusted):
                        contrast_items[item_idx].fdr_q = _safe_finite_float(adjusted[pos])
                    if pos < len(rejected) and isinstance(rejected[pos], bool):
                        contrast_items[item_idx].significant = rejected[pos]
            except StatsToolkitValidationError as exc:
                partial_reasons.append(f"contrasts_fdr: {exc}")

        if not contrast_items:
            contrasts_out = FactorialContrastsSummary(
                status="skipped",
                reason="No feasible pairwise contrasts with at least 2 observations per cell",
                items=[],
                stats_run=None,
            )
            if req.contrasts is not None:
                partial_reasons.append(contrasts_out.reason or "contrasts skipped")
        elif any(item.status == "completed" for item in contrast_items):
            contrasts_out = FactorialContrastsSummary(
                status="completed",
                reason=None,
                items=contrast_items,
                stats_run=contrasts_run_ref,
            )
        else:
            contrasts_out = FactorialContrastsSummary(
                status="skipped",
                reason="All pairwise contrasts were skipped due to insufficient observations",
                items=contrast_items,
                stats_run=None,
            )
    except StatsToolkitUnavailableError as exc:
        return _unavailable_response(str(exc) or STATS_TOOLKIT_UNAVAILABLE_REASON)

    overall_status: Literal["ready", "partial"] = "partial" if partial_reasons else "ready"
    return FactorialMatrixResponse(
        stats_toolkit_status=overall_status,
        reason="; ".join(partial_reasons) if partial_reasons else None,
        project_id=req.project_id,
        metric=req.metric,
        aggregation_unit=req.aggregation_unit,
        row_levels=row_levels,
        col_levels=col_levels,
        matrix_cells=matrix_cells,
        summary_stats_run=summary_run_ref,
        anova_subgrid=anova_subgrid,
        factorial_anova=anova_out,
        pca=pca_out,
        clustering=clustering_out,
        contrasts=contrasts_out,
        tools_invoked=tools_invoked,
    )


# ---------------------------------------------------------------------------
# 6. Agnostic Auto-Suggest Factor Table (Read-Only Project Inspection)
# ---------------------------------------------------------------------------

_AA_OR_NT_CHARS = set("ACDEFGHIKLMNPQRSTVWYXU")
_GENERIC_CHAIN_ID_RE = re.compile(r"^(?:chain[_\s-]?)?[A-Za-z0-9]$", re.IGNORECASE)
_EXPLICIT_PAIR_KEYS: tuple[tuple[str, str], ...] = (
    ("target_name", "binder_name"),
    ("receptor_name", "ligand_name"),
    ("bait_name", "prey_name"),
    ("chain_a_name", "chain_b_name"),
    ("protein_a", "protein_b"),
    ("partner_a", "partner_b"),
)
_ENTITY_LIST_KEYS: tuple[str, ...] = (
    "sequences",
    "entities",
    "chains",
    "proteins",
    "inputs",
    "components",
)
_ENTITY_WRAPPER_KEYS: tuple[str, ...] = ("protein", "ligand", "dna", "rna", "chain", "entity")
_ENTITY_NAME_KEYS: tuple[str, ...] = (
    "name",
    "label",
    "entity_name",
    "chain_name",
    "display_name",
    "title",
    "molecule_name",
    "id",
)
_GROUP_PARAM_KEYS: tuple[str, ...] = (
    "workflow_setup_group",
    "setup_group",
    "group_label",
    "group_name",
    "group",
    "condition",
)
_NAME_SEPARATORS: tuple[tuple[str, re.Pattern[str], int], ...] = (
    ("__", re.compile(r"__"), 5),
    ("_x_", re.compile(r"(?:\s+[xX×]\s+|_[xX]_)"), 4),
    ("|", re.compile(r"\s*\|\s*"), 3),
    ("vs", re.compile(r"(?:\s+vs\.?\s+|_vs_)", re.IGNORECASE), 2),
    ("/", re.compile(r"\s*/\s*"), 1),
)
_CORE_PROJECT_STORES = {"core", "bms-core-development"}
_IGNORED_PROJECT_ENTITY_KINDS = {
    "ngs_molbio_domain_state",
    "ngs_molbio_global_binding",
    "ngs_molbio_project_binding",
    "stats_toolkit_run",
    "analysis_run",
}


def _looks_like_raw_sequence(text: str) -> bool:
    cleaned = text.strip()
    if len(cleaned) < 25:
        return False
    if any(ch.isspace() for ch in cleaned):
        return False
    upper = cleaned.upper()
    seq_chars = sum(1 for ch in upper if ch in _AA_OR_NT_CHARS)
    return (seq_chars / len(upper)) >= 0.9


def _is_meaningful_entity_label(text: Any) -> str | None:
    if not isinstance(text, str):
        return None
    cleaned = text.strip()
    if not cleaned:
        return None
    if _looks_like_raw_sequence(cleaned):
        return None
    if _GENERIC_CHAIN_ID_RE.match(cleaned):
        return None
    return cleaned


def _extract_chain_entity_pair(job: Job) -> tuple[str, str] | None:
    params = job.params if isinstance(job.params, Mapping) else {}
    for key_a, key_b in _EXPLICIT_PAIR_KEYS:
        val_a = _is_meaningful_entity_label(params.get(key_a))
        val_b = _is_meaningful_entity_label(params.get(key_b))
        if val_a and val_b:
            return (val_a, val_b)

    for list_key in _ENTITY_LIST_KEYS:
        raw_items = params.get(list_key)
        if not isinstance(raw_items, list) or len(raw_items) < 2:
            continue
        names: list[str] = []
        for item in raw_items:
            candidate_obj: Any = item
            if isinstance(item, Mapping):
                for wrap_k in _ENTITY_WRAPPER_KEYS:
                    wrapped = item.get(wrap_k)
                    if isinstance(wrapped, Mapping):
                        candidate_obj = wrapped
                        break
                extracted: str | None = None
                if isinstance(candidate_obj, Mapping):
                    for nk in _ENTITY_NAME_KEYS:
                        extracted = _is_meaningful_entity_label(candidate_obj.get(nk))
                        if extracted:
                            break
                if extracted is None:
                    for nk in _ENTITY_NAME_KEYS:
                        extracted = _is_meaningful_entity_label(item.get(nk))
                        if extracted:
                            break
                if extracted and extracted not in names:
                    names.append(extracted)
            elif isinstance(item, str):
                extracted = _is_meaningful_entity_label(item)
                if extracted and extracted not in names:
                    names.append(extracted)
        if len(names) >= 2:
            return (names[0], names[1])
    return None


def _extract_group_label_pair(job: Job) -> tuple[str, str] | None:
    params = job.params if isinstance(job.params, Mapping) else {}
    group_val: str | None = None
    if isinstance(job.batch_name, str) and job.batch_name.strip():
        group_val = job.batch_name.strip()
    else:
        for key in _GROUP_PARAM_KEYS:
            raw = params.get(key)
            if isinstance(raw, str) and raw.strip():
                group_val = raw.strip()
                break
    job_name = str(job.name or "").strip()
    if group_val and job_name and group_val != job_name:
        return (group_val, job_name)
    return None


def _split_job_names_for_separator(
    jobs: list[Job],
    pattern: re.Pattern[str],
) -> dict[str, tuple[str, str]]:
    tokenized: dict[str, list[str]] = {}
    for job in jobs:
        name = str(job.name or "").strip()
        if not name:
            continue
        parts = [p.strip() for p in pattern.split(name) if p and p.strip()]
        if len(parts) >= 2:
            tokenized[str(job.id)] = parts
    if not tokenized:
        return {}

    # If many jobs have >=3 tokens, trim constant leading/trailing wrapper tokens
    if any(len(parts) > 2 for parts in tokenized.values()):
        n_tok = len(tokenized)
        while True:
            multi = [parts for parts in tokenized.values() if len(parts) > 2]
            if not multi:
                break
            first_counts = Counter(parts[0] for parts in tokenized.values())
            top_first, top_first_n = first_counts.most_common(1)[0]
            if top_first_n / n_tok >= 0.8:
                for jid, parts in list(tokenized.items()):
                    if len(parts) > 2 and parts[0] == top_first:
                        tokenized[jid] = parts[1:]
                continue
            last_counts = Counter(parts[-1] for parts in tokenized.values())
            top_last, top_last_n = last_counts.most_common(1)[0]
            if top_last_n / n_tok >= 0.8:
                for jid, parts in list(tokenized.items()):
                    if len(parts) > 2 and parts[-1] == top_last:
                        tokenized[jid] = parts[:-1]
                continue
            break

    return {jid: (parts[0], parts[1]) for jid, parts in tokenized.items() if len(parts) >= 2}


def _score_factor_candidate(
    pairs_by_job: Mapping[str, tuple[str, str]],
    priority: int,
) -> tuple[int, int, int, float, int, int]:
    matched = len(pairs_by_job)
    if matched == 0:
        return (0, 0, 0, 0.0, 0, priority)
    rows = {r for r, _c in pairs_by_job.values()}
    cols = {c for _r, c in pairs_by_job.values()}
    unique_cells = len(set(pairs_by_job.values()))
    n_rows = len(rows)
    n_cols = len(cols)
    is_2d = 1 if (n_rows >= 2 and n_cols >= 2) else 0
    has_overlap = 1 if (n_rows < matched or n_cols < matched) else 0
    fill_ratio = round(unique_cells / (n_rows * n_cols), 4) if (n_rows and n_cols) else 0.0
    return (is_2d, has_overlap, matched, fill_ratio, unique_cells, priority)


async def _collect_project_job_ids_readonly(
    session: AsyncSession,
    project_id: str,
    experiment_session: AsyncSession | None = None,
) -> list[str]:
    """Collect unique job IDs linked to a project without any DB writes."""
    ordered_ids: list[str] = []
    seen: set[str] = set()

    def _add(raw_id: Any) -> None:
        if raw_id is None:
            return
        val = str(raw_id).strip()
        if val and val not in seen:
            seen.add(val)
            ordered_ids.append(val)

    if experiment_session is not None:
        try:
            from sqlalchemy.exc import OperationalError
            from experiment_models import (
                ExperimentExternalEntityReceipt,
                ExperimentLaunchContext,
                ExperimentRunAttempt,
            )

            receipt_rows = (
                await experiment_session.execute(
                    select(
                        ExperimentExternalEntityReceipt.entity_id,
                        ExperimentExternalEntityReceipt.store_id,
                        ExperimentExternalEntityReceipt.entity_kind,
                    ).where(ExperimentExternalEntityReceipt.workspace_id == project_id)
                )
            ).all()
            for entity_id, store_id, entity_kind in receipt_rows:
                if store_id in _CORE_PROJECT_STORES and entity_kind not in _IGNORED_PROJECT_ENTITY_KINDS:
                    _add(entity_id)

            lc_rows = (
                await experiment_session.execute(
                    select(ExperimentLaunchContext.canonical_job_id).where(
                        ExperimentLaunchContext.project_id == project_id,
                        ExperimentLaunchContext.canonical_job_id.is_not(None),
                    )
                )
            ).scalars().all()
            for jid in lc_rows:
                _add(jid)

            ra_rows = (
                await experiment_session.execute(
                    select(ExperimentRunAttempt.scheduler_job_id).where(
                        ExperimentRunAttempt.workspace_id == project_id,
                        ExperimentRunAttempt.scheduler_job_id.is_not(None),
                    )
                )
            ).scalars().all()
            for jid in ra_rows:
                _add(jid)
        except OperationalError:
            pass

    card_rows = (
        await session.execute(
            select(
                ProjectJobCard.active_job_id,
                ProjectJobCard.run_history_job_ids,
            ).where(ProjectJobCard.project_id == project_id)
        )
    ).all()
    for active_jid, hist in card_rows:
        _add(active_jid)
        if isinstance(hist, list):
            for jid in hist:
                _add(jid)

    return ordered_ids


async def suggest_factor_table(
    session: AsyncSession,
    req: SuggestFactorTableRequest,
    *,
    experiment_session: AsyncSession | None = None,
) -> SuggestFactorTableResponse:
    """Read-only generic 2-factor table auto-suggestion from project job metadata."""
    project_id = (req.project_id or "").strip()
    if not project_id:
        raise ProteinStatsInputError("project_id must be non-empty")

    project_job_ids = await _collect_project_job_ids_readonly(
        session, project_id, experiment_session=experiment_session
    )
    if req.job_ids is not None:
        requested_ids: list[str] = []
        for raw_jid in req.job_ids:
            cleaned = str(raw_jid or "").strip()
            if cleaned and cleaned not in requested_ids:
                requested_ids.append(cleaned)
        if project_job_ids:
            proj_set = set(project_job_ids)
            candidate_ids = [jid for jid in requested_ids if jid in proj_set]
        else:
            candidate_ids = requested_ids
    else:
        candidate_ids = project_job_ids

    if not candidate_ids:
        return SuggestFactorTableResponse(
            project_id=project_id,
            suggested_rows=[],
            row_factors=[],
            col_factors=[],
            unmatched_job_ids=[],
            strategy="none",
            confidence_note="No jobs found for this project.",
        )

    job_rows = list(
        (
            await session.execute(
                select(Job)
                .where(Job.id.in_(candidate_ids))
                .order_by(Job.created_at, Job.name, Job.id)
            )
        ).scalars().all()
    )
    candidate_set = {str(j.id) for j in job_rows}
    filtered_jobs: list[Job] = []
    for job in job_rows:
        if req.include_completed_only and str(job.status or "").strip().lower() != "completed":
            continue
        if job.parent_job_id and str(job.parent_job_id) in candidate_set:
            continue
        filtered_jobs.append(job)

    if not filtered_jobs:
        return SuggestFactorTableResponse(
            project_id=project_id,
            suggested_rows=[],
            row_factors=[],
            col_factors=[],
            unmatched_job_ids=[],
            strategy="none",
            confidence_note="No eligible jobs matched the completion filter.",
        )

    # Evaluate generic factor-extraction strategies (100% protein-family agnostic)
    candidates: list[tuple[str, dict[str, tuple[str, str]], int]] = []

    chain_pairs: dict[str, tuple[str, str]] = {}
    for job in filtered_jobs:
        pair = _extract_chain_entity_pair(job)
        if pair is not None:
            chain_pairs[str(job.id)] = pair
    if chain_pairs:
        candidates.append(("chain_entities", chain_pairs, 6))

    for sep_label, sep_re, priority in _NAME_SEPARATORS:
        sep_pairs = _split_job_names_for_separator(filtered_jobs, sep_re)
        if sep_pairs:
            candidates.append((f"name_separator:{sep_label}", sep_pairs, priority))

    group_pairs: dict[str, tuple[str, str]] = {}
    for job in filtered_jobs:
        pair = _extract_group_label_pair(job)
        if pair is not None:
            group_pairs[str(job.id)] = pair
    if group_pairs:
        candidates.append(("group_label", group_pairs, 0))

    if not candidates:
        all_ids = [str(j.id) for j in filtered_jobs]
        return SuggestFactorTableResponse(
            project_id=project_id,
            suggested_rows=[],
            row_factors=[],
            col_factors=[],
            unmatched_job_ids=all_ids,
            strategy="none",
            confidence_note=f"No 2-factor structure detected across {len(all_ids)} project job(s).",
        )

    best_strategy, best_pairs, _best_prio = max(
        candidates,
        key=lambda item: _score_factor_candidate(item[1], item[2]),
    )

    row_factors: list[str] = []
    col_factors: list[str] = []
    suggested_rows: list[SuggestedFactorRow] = []
    unmatched_job_ids: list[str] = []
    for job in filtered_jobs:
        jid = str(job.id)
        pair = best_pairs.get(jid)
        if pair is None:
            unmatched_job_ids.append(jid)
            continue
        r, c = pair
        if r not in row_factors:
            row_factors.append(r)
        if c not in col_factors:
            col_factors.append(c)
        suggested_rows.append(
            SuggestedFactorRow(
                job_id=jid,
                row_factor=r,
                col_factor=c,
                label=str(job.name or jid),
                expected_positive=None,
            )
        )

    n_rows = len(row_factors)
    n_cols = len(col_factors)
    unique_cells = len({(row.row_factor, row.col_factor) for row in suggested_rows})
    fill_pct = int(round((100.0 * unique_cells) / (n_rows * n_cols))) if (n_rows and n_cols) else 0
    confidence_note = (
        f"Matched {len(suggested_rows)}/{len(filtered_jobs)} job(s) into a {n_rows}x{n_cols} grid "
        f"via {best_strategy} ({fill_pct}% cell fill)."
    )
    return SuggestFactorTableResponse(
        project_id=project_id,
        suggested_rows=suggested_rows,
        row_factors=row_factors,
        col_factors=col_factors,
        unmatched_job_ids=unmatched_job_ids,
        strategy=best_strategy,
        confidence_note=confidence_note,
    )


__all__ = [
    "AnovaSubgridInfo",
    "BootstrapCIResult",
    "CalibrationRecordInput",
    "CalibrationScreeningRequest",
    "CalibrationScreeningResponse",
    "CapabilitiesResponse",
    "ClassificationMetricEntry",
    "DeltaBootstrapCISummary",
    "EnsembleGroupSummary",
    "EnsembleInferenceRequest",
    "EnsembleInferenceResponse",
    "EnrichmentSummary",
    "FactorialAnovaSummary",
    "FactorialCellSpec",
    "FactorialClusterEntry",
    "FactorialClusteringSummary",
    "FactorialContrastEntry",
    "FactorialContrastsSummary",
    "FactorialMatrixCell",
    "FactorialMatrixRequest",
    "FactorialMatrixResponse",
    "FactorialPcaSummary",
    "LogisticRegressionSummary",
    "METRIC_METADATA",
    "MetricCatalogEntry",
    "MixedEffectsSummary",
    "PROTEIN_STATS_REQUIRED_TOOLS",
    "PairedCompareEntry",
    "PairedCompareRequest",
    "PairedCompareResponse",
    "PairedTSummary",
    "PairwiseComparisonSummary",
    "ProteinStatsInputError",
    "ProteinStatsNotFoundError",
    "ResolvedPairPoint",
    "RobustLinearSummary",
    "SuggestFactorTableRequest",
    "SuggestFactorTableResponse",
    "SuggestedFactorRow",
    "WilcoxonSummary",
    "discover_capabilities",
    "extract_design_cluster_key",
    "extract_design_metric",
    "is_lower_is_better_metric",
    "normalize_metric_name",
    "run_calibration_screening",
    "run_ensemble_inference",
    "run_factorial_matrix",
    "run_paired_compare",
    "suggest_factor_table",
]
