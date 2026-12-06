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
from typing import Any, Literal, Mapping

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from database import Design, Job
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
)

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


class CapabilitiesResponse(BaseModel):
    stats_toolkit_status: Literal["ready", "unavailable"]
    reason: str | None = None
    available_tools: list[str] = Field(default_factory=list)
    missing_tools: list[str] = Field(default_factory=list)


class EnsembleInferenceRequest(BaseModel):
    job_ids: list[str] = Field(..., min_length=1)
    reference_job_id: str | None = None
    metric: str = "iptm"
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


class PairedCompareRequest(BaseModel):
    label_a: str = "Condition A"
    label_b: str = "Condition B"
    metric: str = "iptm"
    pairs: list[PairedCompareEntry] = Field(..., min_length=1)
    n_bootstrap: int = Field(default=1000, ge=2, le=50000)
    alpha: float = Field(default=0.05, gt=0.0, lt=1.0)


class ResolvedPairPoint(BaseModel):
    pair_id: str
    value_a: float
    value_b: float
    delta: float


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
    metrics: dict[str, float | None] = Field(default_factory=dict)


class CalibrationScreeningRequest(BaseModel):
    positive_job_ids: list[str] = Field(default_factory=list)
    negative_job_ids: list[str] = Field(default_factory=list)
    records: list[CalibrationRecordInput] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=lambda: ["iptm", "ptm", "conf_score"])
    enrichment_category: str | None = None
    top_k_fraction: float = Field(default=0.2, gt=0.0, le=1.0)
    regression_metric: str | None = None
    alpha: float = Field(default=0.05, gt=0.0, lt=1.0)


class ClassificationMetricEntry(BaseModel):
    metric: str
    roc_auc: float | None = None
    roc_auc_ci_low: float | None = None
    roc_auc_ci_high: float | None = None
    pr_auc: float | None = None
    youden_j: float | None = None
    optimal_threshold: float | None = None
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
    stats_toolkit_status: Literal["ready", "partial", "unavailable"]
    reason: str | None = None
    n_total: int
    n_positive: int
    n_negative: int
    classification_leaderboard: list[ClassificationMetricEntry] = Field(default_factory=list)
    enrichment: EnrichmentSummary
    logistic_regression: LogisticRegressionSummary
    robust_linear: RobustLinearSummary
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


def extract_design_metric(design: Any, metric: str) -> float | None:
    """Extract a finite numeric metric from a BMS Design row or confidence payload."""
    key = (metric or "").strip()
    if not key:
        return None

    confidence = getattr(design, "confidence_metrics", None)
    conf_map = confidence if isinstance(confidence, Mapping) else {}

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

    direct = _safe_finite_float(getattr(design, key, None))
    if direct is not None:
        return direct
    return _safe_finite_float(conf_map.get(key))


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
    run_ref, result = await asyncio.to_thread(client.run_tool, workspace_id, tool_id, inputs)
    return _normalize_stats_run(run_ref), result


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
    try:
        ready_payload = _probe_health_ready(active_client)
    except (StatsToolkitUnavailableError, StatsToolkitError) as exc:
        return CapabilitiesResponse(
            stats_toolkit_status="unavailable",
            reason=str(exc) or STATS_TOOLKIT_UNAVAILABLE_REASON,
            available_tools=[],
            missing_tools=list(PROTEIN_STATS_REQUIRED_TOOLS),
        )

    ready_state = str(ready_payload.get("status") or "").strip().lower()
    if ready_state != "ready":
        return CapabilitiesResponse(
            stats_toolkit_status="unavailable",
            reason=f"Stats Toolkit reported non-ready status: {ready_state or 'unknown'}",
            available_tools=[],
            missing_tools=list(PROTEIN_STATS_REQUIRED_TOOLS),
        )

    try:
        tools_payload = active_client.list_tools()
    except (StatsToolkitUnavailableError, StatsToolkitError) as exc:
        return CapabilitiesResponse(
            stats_toolkit_status="unavailable",
            reason=str(exc) or STATS_TOOLKIT_UNAVAILABLE_REASON,
            available_tools=[],
            missing_tools=list(PROTEIN_STATS_REQUIRED_TOOLS),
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
            val = extract_design_metric(design, req.metric)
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


async def run_paired_compare(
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

    job_vectors: dict[str, list[float]] = {}
    for jid in needed_job_ids:
        _job, designs = await _load_job_and_designs(session, jid, include_children=True)
        vals = [
            val
            for design in designs
            if (val := extract_design_metric(design, req.metric)) is not None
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
            resolved_pairs.append(
                ResolvedPairPoint(pair_id=entry.pair_id, value_a=va, value_b=vb, delta=delta)
            )
            values_a.append(va)
            values_b.append(vb)
            deltas.append(delta)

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
            wilcox_payload = {
                "before": values_a,
                "after": values_b,
                "alternative": "two_sided",
                "zero_method": "wilcox",
                "method": "auto",
                "alpha": float(req.alpha),
            }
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


async def run_calibration_screening(
    session: AsyncSession,
    req: CalibrationScreeningRequest,
    client: StatsToolkitClient | None = None,
) -> CalibrationScreeningResponse:
    """Run ROC/PR leaderboard, hypergeometric enrichment, logistic, and robust linear calibration."""
    requested_metrics = list(dict.fromkeys(m.strip() for m in req.metrics if m and m.strip()))
    reg_metric = (req.regression_metric or (requested_metrics[0] if requested_metrics else "iptm")).strip()
    all_extract_metrics = list(dict.fromkeys([*requested_metrics, reg_metric]))

    records: list[_ResolvedCalibrationRecord] = []

    # Explicit caller records
    for rec in req.records:
        clean_metrics: dict[str, float] = {}
        for mkey, mval in (rec.metrics or {}).items():
            parsed = _safe_finite_float(mval)
            if parsed is not None:
                clean_metrics[mkey] = parsed
        records.append(
            _ResolvedCalibrationRecord(
                record_id=rec.record_id,
                label_positive=rec.label_positive,
                assay_value=_safe_finite_float(rec.assay_value),
                category=rec.category.strip() if isinstance(rec.category, str) and rec.category.strip() else None,
                metrics=clean_metrics,
            )
        )

    # DB designs from positive_job_ids and negative_job_ids
    for is_positive, job_list in ((True, req.positive_job_ids), (False, req.negative_job_ids)):
        for jid in dict.fromkeys(j.strip() for j in job_list if j and j.strip()):
            job, designs = await _load_job_and_designs(session, jid, include_children=True)
            cat = str(job.name or jid)
            for design in designs:
                extracted: dict[str, float] = {}
                for mkey in all_extract_metrics:
                    val = extract_design_metric(design, mkey)
                    if val is not None:
                        extracted[mkey] = val
                records.append(
                    _ResolvedCalibrationRecord(
                        record_id=str(design.id),
                        label_positive=is_positive,
                        assay_value=None,
                        category=cat,
                        metrics=extracted,
                    )
                )

    n_total = len(records)
    n_positive = sum(1 for r in records if r.label_positive is True)
    n_negative = sum(1 for r in records if r.label_positive is False)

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

    try:
        # A. Per-metric ROC/PR/Youden/EF leaderboard (ranking.classification_metrics)
        enrichment_fractions = _build_enrichment_fractions(req.top_k_fraction)
        for metric_name in requested_metrics:
            labels_vec: list[int] = []
            scores_vec: list[float] = []
            for rec in records:
                if rec.label_positive is None:
                    continue
                score = rec.metrics.get(metric_name)
                if score is None:
                    continue
                labels_vec.append(1 if rec.label_positive else 0)
                scores_vec.append(score)

            if len(labels_vec) < 4 or len(set(labels_vec)) < 2:
                partial_reasons.append(
                    f"classification({metric_name}): requires at least 4 binary-labeled observations with both classes"
                )
                continue
            try:
                cls_payload = {
                    "labels": labels_vec,
                    "scores": scores_vec,
                    "enrichment_fractions": enrichment_fractions,
                    "alpha": float(req.alpha),
                }
                cls_ref, cls_res = await _run_tool_async(
                    active_client, workspace_id, "ranking.classification_metrics", cls_payload
                )
                _record_tool_invoked(tools_invoked, "ranking.classification_metrics")
                leaderboard.append(
                    ClassificationMetricEntry(
                        metric=metric_name,
                        roc_auc=_safe_finite_float(cls_res.get("roc_auc")),
                        roc_auc_ci_low=_safe_finite_float(cls_res.get("roc_auc_ci_low")),
                        roc_auc_ci_high=_safe_finite_float(cls_res.get("roc_auc_ci_high")),
                        pr_auc=_safe_finite_float(cls_res.get("pr_auc")),
                        youden_j=_safe_finite_float(cls_res.get("youden_j")),
                        optimal_threshold=_safe_finite_float(cls_res.get("youden_threshold")),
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
                scored = [r for r in records if reg_metric in r.metrics]
                scored.sort(key=lambda r: r.metrics[reg_metric], reverse=True)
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
            m for m in requested_metrics if sum(1 for r in labeled_records if m in r.metrics) >= 10
        ]
        complete_rows: list[_ResolvedCalibrationRecord] = []
        chosen_features: list[str] = []
        if candidate_features:
            joint = [r for r in labeled_records if all(m in r.metrics for m in candidate_features)]
            if len(joint) >= max(10, len(candidate_features) + 2):
                complete_rows = joint
                chosen_features = candidate_features[:30]
            else:
                # Fall back to single metric with maximum labeled coverage
                best_feature = max(
                    candidate_features,
                    key=lambda m: sum(1 for r in labeled_records if m in r.metrics),
                )
                complete_rows = [r for r in labeled_records if best_feature in r.metrics]
                chosen_features = [best_feature]

        y_log = [1 if r.label_positive else 0 for r in complete_rows]
        if len(complete_rows) < 10 or len(set(y_log)) < 2 or not chosen_features:
            logistic_out = LogisticRegressionSummary(
                status="skipped",
                reason="Logistic regression requires at least 10 complete binary-labeled rows with both classes",
            )
        else:
            x_log = [[r.metrics[m] for m in chosen_features] for r in complete_rows]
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
            (r.assay_value, r.metrics[reg_metric])
            for r in records
            if r.assay_value is not None and reg_metric in r.metrics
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
        classification_leaderboard=leaderboard,
        enrichment=enrichment_out,
        logistic_regression=logistic_out,
        robust_linear=robust_out,
        tools_invoked=tools_invoked,
    )


__all__ = [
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
    "LogisticRegressionSummary",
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
    "WilcoxonSummary",
    "discover_capabilities",
    "extract_design_cluster_key",
    "extract_design_metric",
    "run_calibration_screening",
    "run_ensemble_inference",
    "run_paired_compare",
]
