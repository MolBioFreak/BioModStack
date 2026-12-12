"""General-purpose large-cohort group/paired/biophysical statistics and synchronous
AnalysisRun caching for BMS Project Analytics.

All statistical tests are executed exclusively through BioModStack Stats Toolkit
(no ad-hoc p-values or test statistics computed inside BMS). Results persist in
the existing ``analysis_runs`` table with deterministic input signatures so
unchanged analyses load instantly on reload or Project Hub reopen.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Literal, Mapping

from pydantic import BaseModel, Field, FiniteFloat
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import AnalysisRun, Design, Job
from services.analysis_registry import (
    PROTEIN_COHORT_GROUP_COMPARE_V1,
    get_analysis_definition,
)
from services.analysis_runs import load_analysis_result
from services.project_report import current, invoke_child, report_scope
from services.stats_toolkit_client import (
    StatsToolkitClient,
    StatsToolkitError,
    StatsToolkitUnavailableError,
    get_stats_toolkit_client,
)

_SEED_SUFFIX_RE = re.compile(
    r"(?:[_-]seed[_-]?\d+(?:[_-]sample[_-]?\d+)?|[_-]sample[_-]?\d+|[_-]model[_-]?\d+|[_-]rank[_-]?\d+)$",
    re.IGNORECASE,
)


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _sha256_json(payload: Any) -> str:
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _safe_float(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


async def _build_jobs_data_signature(
    session: AsyncSession,
    job_ids: list[str],
    extra_run_ids: list[str] | None = None,
) -> str:
    unique_jids = sorted({str(j).strip() for j in job_ids if str(j).strip()})
    # Changes in place, child membership and renamed batches all change the observation set.
    job_parts = []
    from services.protein_advanced_stats import _scalar_design_query
    for i in range(0, len(unique_jids), 400):
        chunk = unique_jids[i:i+400]
        jobs = (await session.execute(select(Job.id, Job.name, Job.batch_id, Job.batch_name,
            Job.model_id, Job.mode, Job.parent_job_id).where(
                Job.id.in_(chunk) | Job.parent_job_id.in_(chunk)))).all()
        job_parts.extend(_sha256_json(list(r)) for r in jobs)
        targets = sorted(j.id for j in jobs)
        for offset in range(0,len(targets),400):
            query = _scalar_design_query().where(Design.job_id.in_(targets[offset:offset+400]))
            rows = (await session.execute(query)).scalars()
            for row in rows:
                job_parts.append(_sha256_json({k:v for k,v in vars(row).items()
                    if k in Design.__table__.columns and k not in {"pae_matrix","stability_data","residue_plddt","chain_metrics"}}))
    job_parts.sort()

    run_parts: list[Any] = []
    for rid in sorted({str(r).strip() for r in (extra_run_ids or []) if str(r).strip()}):
        ar = await session.get(AnalysisRun, rid)
        if ar is not None:
            run_parts.append([str(ar.id), str(ar.status), str(ar.cache_key)])

    return _sha256_json({"jobs": unique_jids, "designs": job_parts, "linked_runs": run_parts})


async def lookup_cached_protein_stats_run(
    session: AsyncSession,
    *,
    analysis_type: str,
    request_payload: dict[str, Any],
    job_ids: list[str],
    extra_run_ids: list[str] | None = None,
    force_refresh: bool = False,
) -> tuple[str | None, dict[str, Any] | None, str, str, str]:
    """Return ``(run_id, cached_result, selection_sig, params_hash, input_sig)``."""
    definition = get_analysis_definition(analysis_type)
    code_version = definition.version if definition is not None else "2026-12-12-v1"
    clean_params = {k: v for k, v in request_payload.items() if k != "force_refresh"}
    params_hash = _sha256_json(clean_params)
    unique_jids = sorted({str(j).strip() for j in job_ids if str(j).strip()})
    selection_sig = _sha256_json({"analysis_type": analysis_type, "job_ids": unique_jids})[:48]
    input_sig = await _build_jobs_data_signature(session, unique_jids, extra_run_ids=extra_run_ids)
    cache_key = _sha256_json(
        {
            "analysis_type": analysis_type,
            "selection_sig": selection_sig,
            "params_hash": params_hash,
            "input_sig": input_sig,
            "code_version": code_version,
        }
    )

    if force_refresh:
        return None, None, selection_sig, params_hash, input_sig

    try:
        rows = (
            await session.execute(
                select(AnalysisRun)
                .where(
                    AnalysisRun.analysis_type == analysis_type,
                    AnalysisRun.cache_key == cache_key,
                    AnalysisRun.status == "completed",
                )
                .order_by(AnalysisRun.completed_at.desc(), AnalysisRun.queued_at.desc())
                .limit(1)
            )
        ).scalars().all()
    except Exception:
        # Unit tests using minimal mock DBs without analysis_runs table fall back cleanly.
        return None, None, selection_sig, params_hash, input_sig

    if rows:
        run = rows[0]
        cached = load_analysis_result(run)
        context = current.get()
        previous = run.summary_json or {}
        if context is not None:
            context.reusable.update(previous.get("toolkit_children") or {})
        if isinstance(cached, dict) and not previous.get("failed_children") and cached.get("stats_toolkit_status") not in {"partial", "unavailable"}:
            return str(run.id), dict(cached), selection_sig, params_hash, input_sig
    return None, None, selection_sig, params_hash, input_sig


async def persist_protein_stats_run(
    session: AsyncSession,
    *,
    analysis_type: str,
    request_payload: dict[str, Any],
    job_ids: list[str],
    selection_sig: str,
    params_hash: str,
    input_sig: str,
    response_dict: dict[str, Any],
    summary_extra: dict[str, Any] | None = None,
) -> str | None:
    """Persist a completed protein-stats response into ``analysis_runs`` for instant reload/reuse."""
    definition = get_analysis_definition(analysis_type)
    code_version = definition.version if definition is not None else "2026-12-12-v1"
    clean_params = {k: v for k, v in request_payload.items() if k != "force_refresh"}
    cache_key = _sha256_json(
        {
            "analysis_type": analysis_type,
            "selection_sig": selection_sig,
            "params_hash": params_hash,
            "input_sig": input_sig,
            "code_version": code_version,
        }
    )
    run_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    stored_payload = dict(response_dict)
    stored_payload["analysis_run_id"] = run_id
    stored_payload["cache_hit"] = False
    context = current.get()
    previous_id = await session.scalar(select(AnalysisRun.id).where(
        AnalysisRun.analysis_type==analysis_type, AnalysisRun.subject_id==selection_sig,
        AnalysisRun.params_hash==params_hash, AnalysisRun.status=="completed",
    ).order_by(AnalysisRun.completed_at.desc()).limit(1))
    summary = {
        "toolkit_children": context.children if context else {},
        "failed_children": context.errors if context else [],
        "analysis_type": analysis_type,
        "selection_signature": selection_sig,
        "source_job_ids": list(dict.fromkeys(job_ids)),
        "n_jobs": len({str(j).strip() for j in job_ids if str(j).strip()}),
        "stats_toolkit_status": stored_payload.get("stats_toolkit_status"),
        "tools_invoked": list(stored_payload.get("tools_invoked") or []),
        **(summary_extra or {}),
    }

    try:
        run = AnalysisRun(
            id=run_id,
            subject_kind="selection",
            supersedes_run_id=previous_id,
            subject_id=selection_sig,
            analysis_type=analysis_type,
            status="completed",
            resource_class="cpu_light",
            params_json=clean_params,
            params_hash=params_hash,
            input_signature=input_sig,
            code_version=code_version,
            cache_key=cache_key,
            summary_json=summary,
            result_inline_json=stored_payload,
            requested_by="project_analytics",
            queued_at=now,
            started_at=now,
            completed_at=now,
            last_accessed_at=now,
        )
        session.add(run)
        await session.commit()
        if analysis_type == PROTEIN_COHORT_GROUP_COMPARE_V1 and clean_params.get('observations'):
            from services.subjects import index_published
            await index_published(session, run, stored_payload)
        return run_id
    except Exception:
        try:
            await session.rollback()
        except Exception:
            pass
        raise


# ==============================================================================
# General-Purpose Cohort Group / Paired & Biophysical Comparison Engine
# ==============================================================================


class CohortGroupRule(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    pattern: str = Field(..., min_length=1, max_length=256)
    is_regex: bool = False


class SourceModel(BaseModel):
    design_id: str
    job_id: str
    row: int
    metrics: list[str]


class TableObservation(BaseModel):
    source_models: list[SourceModel] = Field(default_factory=list)
    label: str
    group: str = Field(min_length=1)
    block: str | None = None
    pair_key: str | None = None
    metrics: dict[str, FiniteFloat]
    source_job_ids: list[str] = Field(min_length=1)
    source_rows: list[int] = Field(min_length=1)


class CohortGroupCompareRequest(BaseModel):
    observations: list[TableObservation] = Field(default_factory=list)
    column_mapping: dict[str, Any] = Field(default_factory=dict)
    project_id: str | None = None
    job_ids: list[str] = Field(..., min_length=1)
    grouping_mode: Literal["pattern_rules", "batch", "mode", "model", "table"] = "pattern_rules"
    group_rules: list[CohortGroupRule] = Field(default_factory=list)
    target_granularity: Literal["job", "target"] = "job"
    pairing_mode: Literal["none", "strip_group_token", "regex_capture", "key"] = "none"
    pairing_regex: str | None = Field(default=None, max_length=256)
    metrics: list[str] = Field(default_factory=lambda: ["ipsae", "iptm", "ptm", "plddt"])
    chain_pair: tuple[int, int] | None = None
    surface_run_ids: list[str] = Field(default_factory=list)
    cross_run_ids: list[str] = Field(default_factory=list)
    surface_run_id: str | None = None
    cross_run_id: str | None = None
    correlate_x: str | None = None
    correlate_y: str | None = None
    run_pca: bool = True
    alpha: float = Field(default=0.05, gt=0.0, lt=1.0)
    force_refresh: bool = False
    workspace_id: str | None = None


class CohortGroupMetricSummary(BaseModel):
    metric: str
    label: str
    group_stats: dict[str, dict[str, float | int | None]] = Field(default_factory=dict)
    test_family: str | None = None
    primary_test: str | None = None
    statistic: float | None = None
    p_value: float | None = None
    q_value: float | None = None
    secondary_test: str | None = None
    secondary_p_value: float | None = None
    effect_size: float | None = None
    effect_size_label: str | None = None
    delta_mean: float | None = None
    delta_median: float | None = None
    delta_ci_low: float | None = None
    delta_ci_high: float | None = None
    n_pairs: int = 0
    frac_b_gt_a: float | None = None
    post_hoc: list[dict[str, Any]] = Field(default_factory=list)
    stats_run: dict[str, Any] | None = None
    secondary_stats_run: dict[str, Any] | None = None
    reason: str | None = None


class CohortGroupPcaSummary(BaseModel):
    status: Literal["completed", "skipped", "unavailable"] = "skipped"
    reason: str | None = None
    feature_names: list[str] = Field(default_factory=list)
    explained_variance_ratio: list[float] = Field(default_factory=list)
    points: list[dict[str, Any]] = Field(default_factory=list)
    centroids: dict[str, dict[str, float | int]] = Field(default_factory=dict)
    loadings: list[dict[str, Any]] = Field(default_factory=list)
    stats_run: dict[str, Any] | None = None


class CohortGroupCorrelationSummary(BaseModel):
    status: Literal["completed", "skipped", "unavailable"] = "skipped"
    reason: str | None = None
    metric_x: str | None = None
    metric_y: str | None = None
    n_points: int = 0
    spearman_rho: float | None = None
    spearman_p: float | None = None
    pearson_r: float | None = None
    pearson_p: float | None = None
    points: list[dict[str, Any]] = Field(default_factory=list)
    stats_run: dict[str, Any] | None = None


class CohortGroupCompareResponse(BaseModel):
    ambiguous_keys: list[str] = Field(default_factory=list)
    mixed_effects: dict[str, Any] = Field(default_factory=dict)
    column_mapping: dict[str, Any] = Field(default_factory=dict)
    analysis_run_id: str | None = None
    cache_hit: bool = False
    stats_toolkit_status: Literal["ready", "partial", "unavailable"]
    reason: str | None = None
    project_id: str | None = None
    grouping_mode: str
    target_granularity: str
    pairing_mode: str
    groups: list[str] = Field(default_factory=list)
    group_counts: dict[str, int] = Field(default_factory=dict)
    n_jobs_input: int = 0
    n_units_total: int = 0
    n_units_grouped: int = 0
    n_units_unmatched: int = 0
    n_matched_pairs: int = 0
    available_metrics: list[dict[str, str]] = Field(default_factory=list)
    metric_summaries: list[CohortGroupMetricSummary] = Field(default_factory=list)
    pca: CohortGroupPcaSummary | None = None
    correlation: CohortGroupCorrelationSummary | None = None
    units: list[dict[str, Any]] = Field(default_factory=list)
    paired_rows: list[dict[str, Any]] = Field(default_factory=list)
    linked_run_ids: list[str] = Field(default_factory=list)
    linked_surface_run_id: str | None = None
    linked_cross_run_id: str | None = None
    tools_invoked: list[str] = Field(default_factory=list)


_BIOPHYSICAL_LABELS: dict[str, str] = {
    "exposed_net_charge": "Exposed Net Charge (e)",
    "total_net_charge": "Total Net Charge (e)",
    "mean_esp_kTe": "Mean Surface ESP (kT/e)",
    "dipole_magnitude_debye": "Dipole Moment (D)",
    "salt_bridge_count": "Intramolecular Salt Bridges",
    "exposed_sasa_A2": "Whole Domain SASA (Å²)",
    "pos_sasa_frac": "Positive Surface SASA Fraction",
    "neg_sasa_frac": "Negative Surface SASA Fraction",
    "interface_esp_pearson_r": "Interface ESP Pearson r",
    "interface_esp_cosine_sim": "Interface ESP Cosine Sim",
    "interface_opposing_charge_frac": "Interface Opposing Charge Frac",
    "within_rmsd_median_A": "Within-Ensemble RMSD Median (Å)",
    "mean_rmsf_angstrom": "Mean Cα RMSF (Å)",
    "whole_rmsd_A": "Whole-Domain RMSD vs Ref (Å)",
    "rigid_core_rmsd_A": "Rigid-Core RMSD vs Ref (Å)",
    "hinge_angle_deg": "Inter-Subdomain Hinge Angle (°)",
    "hinge_com_shift_A": "Inter-Subdomain COM Shift (Å)",
}


def _strip_target_seed_suffix(design_name: str, fallback_job_name: str, pdb_path: str | None = None) -> str:
    import pathlib as _pl
    stem_clean = ""
    if pdb_path:
        stem = _pl.Path(str(pdb_path)).stem.strip()
        if stem:
            sc = _SEED_SUFFIX_RE.sub("", stem).strip(" _-")
            sc = re.sub(r"(?:[_-]sample\d+|[_-]model\d+|[_-]rank\d+)$", "", sc, flags=re.IGNORECASE).strip(" _-")
            if sc and not sc.lower().startswith(("design", "pred", "model", "sample")):
                stem_clean = sc
    cleaned = (design_name or "").strip()
    if cleaned:
        # Prefer untruncated pdb_path stem when design.name has hashed prefix like protenix_<64hex>_...
        if stem_clean and re.match(r"^(?:protenix|boltz2?|af3|colabfold)_[0-9a-f]{24,}_", cleaned, re.IGNORECASE):
            return stem_clean
        d_clean = _SEED_SUFFIX_RE.sub("", cleaned).strip(" _-")
        d_clean = re.sub(r"(?:[_-]sample\d+|[_-]model\d+|[_-]rank\d+)$", "", d_clean, flags=re.IGNORECASE).strip(" _-")
        return d_clean or cleaned
    return stem_clean or fallback_job_name


def _extract_surface_metrics_by_job(surface_result: Mapping[str, Any]) -> tuple[dict[str, dict[str, float]], dict[str, str]]:
    by_job: dict[str, dict[str, float]] = {}
    labels: dict[str, str] = {}
    for j in surface_result.get("jobs") or []:
        if not isinstance(j, Mapping):
            continue
        jid = str(j.get("job_id") or "")
        if not jid:
            continue
        m: dict[str, float] = {}
        wd = j.get("whole_domain") if isinstance(j.get("whole_domain"), Mapping) else {}
        for src_key, dst_key in (
            ("exposed_net_charge", "exposed_net_charge"),
            ("total_net_charge", "total_net_charge"),
            ("mean_esp_kTe", "mean_esp_kTe"),
            ("sasa", "exposed_sasa_A2"),
        ):
            val = _safe_float(wd.get(src_key))
            if val is not None:
                m[dst_key] = val
                labels[dst_key] = _BIOPHYSICAL_LABELS[dst_key]
        sasa = _safe_float(wd.get("sasa"))
        if sasa and sasa > 0:
            ps = _safe_float(wd.get("pos_sasa"))
            ns = _safe_float(wd.get("neg_sasa"))
            if ps is not None:
                m["pos_sasa_frac"] = ps / sasa
                labels["pos_sasa_frac"] = _BIOPHYSICAL_LABELS["pos_sasa_frac"]
            if ns is not None:
                m["neg_sasa_frac"] = ns / sasa
                labels["neg_sasa_frac"] = _BIOPHYSICAL_LABELS["neg_sasa_frac"]
        for src_key, dst_key in (
            ("dipole_magnitude_debye", "dipole_magnitude_debye"),
            ("salt_bridge_count", "salt_bridge_count"),
        ):
            val = _safe_float(j.get(src_key))
            if val is not None:
                m[dst_key] = val
                labels[dst_key] = _BIOPHYSICAL_LABELS[dst_key]
        subdomains = j.get("subdomains") if isinstance(j.get("subdomains"), Mapping) else {}
        for sname, svals in subdomains.items():
            if isinstance(svals, Mapping):
                sq = _safe_float(svals.get("exposed_net_charge"))
                if sq is not None:
                    k = f"subdomain_charge:{sname}"
                    m[k] = sq
                    labels[k] = f"{sname} Exposed Charge (e)"
                se = _safe_float(svals.get("mean_esp_kTe"))
                if se is not None:
                    k = f"subdomain_esp:{sname}"
                    m[k] = se
                    labels[k] = f"{sname} Mean ESP (kT/e)"
        by_job[jid] = m

    for ic in surface_result.get("interface_complementarity") or []:
        if not isinstance(ic, Mapping):
            continue
        jid = str(ic.get("job_id") or "")
        if not jid:
            continue
        m = by_job.setdefault(jid, {})
        for src_key, dst_key in (
            ("pearson_r", "interface_esp_pearson_r"),
            ("cosine_sim", "interface_esp_cosine_sim"),
            ("cosine_similarity", "interface_esp_cosine_sim"),
            ("opposing_charge_fraction", "interface_opposing_charge_frac"),
        ):
            val = _safe_float(ic.get(src_key))
            if val is not None:
                m[dst_key] = val
                labels[dst_key] = _BIOPHYSICAL_LABELS[dst_key]
    return by_job, labels


def _extract_cross_metrics_by_job(cross_result: Mapping[str, Any]) -> tuple[dict[str, dict[str, float]], dict[str, str]]:
    by_job: dict[str, dict[str, float]] = {}
    labels: dict[str, str] = {}
    ref_jid: str | None = None
    jobs_list = cross_result.get("jobs") or []
    if jobs_list and isinstance(jobs_list[0], Mapping):
        ref_jid = str(jobs_list[0].get("job_id") or "") or None
    for j in jobs_list:
        if not isinstance(j, Mapping):
            continue
        jid = str(j.get("job_id") or "")
        if not jid:
            continue
        m = by_job.setdefault(jid, {})
        wsum = j.get("within_rmsd_summary") if isinstance(j.get("within_rmsd_summary"), Mapping) else {}
        wmed = _safe_float(wsum.get("median"))
        if wmed is not None:
            m["within_rmsd_median_A"] = wmed
            labels["within_rmsd_median_A"] = _BIOPHYSICAL_LABELS["within_rmsd_median_A"]
        rmsf = _safe_float(j.get("mean_rmsf_angstrom"))
        if rmsf is not None:
            m["mean_rmsf_angstrom"] = rmsf
            labels["mean_rmsf_angstrom"] = _BIOPHYSICAL_LABELS["mean_rmsf_angstrom"]

    # Reference-anchored pairwise RMSD / subdomain / hinge metrics
    if ref_jid:
        ref_m = by_job.setdefault(ref_jid, {})
        ref_m.setdefault("whole_rmsd_A", 0.0)
        ref_m.setdefault("rigid_core_rmsd_A", 0.0)
        for pair in cross_result.get("pairwise_comparisons") or []:
            if not isinstance(pair, Mapping):
                continue
            ja = str(pair.get("job_a_id") or "")
            jb = str(pair.get("job_b_id") or "")
            if ja != ref_jid and jb != ref_jid:
                continue
            target_jid = jb if ja == ref_jid else ja
            m = by_job.setdefault(target_jid, {})
            for src_key, dst_key in (
                ("rmsd_all_angstrom", "whole_rmsd_A"),
                ("rigid_core_rmsd_angstrom", "rigid_core_rmsd_A"),
            ):
                val = _safe_float(pair.get(src_key))
                if val is not None:
                    m[dst_key] = val
                    labels[dst_key] = _BIOPHYSICAL_LABELS[dst_key]
            sub_rmsds = pair.get("subdomain_rmsds") if isinstance(pair.get("subdomain_rmsds"), Mapping) else {}
            for sname, svals in sub_rmsds.items():
                if isinstance(svals, Mapping):
                    rv = _safe_float(svals.get("rigid_rmsd_angstrom") or svals.get("all_rmsd_angstrom"))
                    if rv is not None:
                        k = f"subdomain_rmsd:{sname}"
                        m[k] = rv
                        ref_m.setdefault(k, 0.0)
                        labels[k] = f"{sname} RMSD vs Ref (Å)"
            hinges = pair.get("inter_subdomain_hinges") or []
            if hinges and isinstance(hinges[0], Mapping):
                ang = _safe_float(hinges[0].get("rotation_angle_deg"))
                sh = _safe_float(hinges[0].get("com_shift_angstrom"))
                if ang is not None:
                    m["hinge_angle_deg"] = ang
                    ref_m.setdefault("hinge_angle_deg", 0.0)
                    labels["hinge_angle_deg"] = _BIOPHYSICAL_LABELS["hinge_angle_deg"]
                if sh is not None:
                    m["hinge_com_shift_A"] = sh
                    ref_m.setdefault("hinge_com_shift_A", 0.0)
                    labels["hinge_com_shift_A"] = _BIOPHYSICAL_LABELS["hinge_com_shift_A"]
    return by_job, labels


def _match_group_and_pair_key(
    *,
    label: str,
    batch_name: str,
    mode: str,
    model_id: str,
    grouping_mode: str,
    compiled_rules: list[tuple[str, str, bool, re.Pattern[str] | None]],
    pairing_mode: str,
    compiled_pair_re: re.Pattern[str] | None,
) -> tuple[str | None, str | None]:
    group_name: str | None = None
    matched_rule_pat: str | None = None
    matched_rule_re: re.Pattern[str] | None = None

    if grouping_mode == "batch":
        group_name = batch_name.strip() or "(No Batch)"
    elif grouping_mode == "mode":
        group_name = mode.strip() or "(Unknown Mode)"
    elif grouping_mode == "model":
        group_name = model_id.strip() or "(Unknown Model)"
    else:
        lbl_low = label.lower()
        for r_name, r_pat, is_rx, rx in compiled_rules:
            if is_rx and rx is not None:
                if rx.search(label):
                    group_name = r_name
                    matched_rule_pat = r_pat
                    matched_rule_re = rx
                    break
            else:
                if r_pat.lower() in lbl_low:
                    group_name = r_name
                    matched_rule_pat = r_pat
                    break

    if group_name is None:
        return None, None

    pair_key: str | None = None
    if pairing_mode == "regex_capture" and compiled_pair_re is not None:
        m = compiled_pair_re.search(label)
        if m:
            pair_key = (m.group(1) if m.lastindex and m.lastindex >= 1 else m.group(0)).strip()
    elif pairing_mode == "strip_group_token":
        if matched_rule_re is not None:
            stripped = matched_rule_re.sub("", label)
        elif matched_rule_pat:
            stripped = re.sub(re.escape(matched_rule_pat), "", label, flags=re.IGNORECASE)
        else:
            stripped = label
        stripped = re.sub(r"[_\-\s]+", "_", stripped).strip("_- ")
        pair_key = stripped or None

    return group_name, pair_key


async def _run_toolkit_safe(
    client: StatsToolkitClient,
    workspace_id: str,
    tool_id: str,
    inputs: dict[str, Any],
    tools_invoked: list[str],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
    try:
        run_ref, result = await invoke_child(client, workspace_id, tool_id, inputs)
        if tool_id not in tools_invoked:
            tools_invoked.append(tool_id)
        ref_out = {
            "run_id": run_ref.get("run_id"),
            "workspace_id": run_ref.get("workspace_id") or workspace_id,
            "tool_id": tool_id,
            "tool_version": run_ref.get("tool_version"),
        }
        return ref_out, (result if isinstance(result, dict) else {}), None
    except StatsToolkitUnavailableError as exc:
        return None, None, f"Stats Toolkit unavailable: {exc}"
    except StatsToolkitError as exc:
        return None, None, str(exc)
    except Exception as exc:
        return None, None, str(exc)


@report_scope
async def run_cohort_group_compare(
    session: AsyncSession,
    req: CohortGroupCompareRequest,
    *,
    client: StatsToolkitClient | None = None,
) -> CohortGroupCompareResponse:
    from services.protein_advanced_stats import (
        METRIC_METADATA,
        ProteinStatsInputError,
        extract_design_metric,
        _scalar_design_query,
        normalize_metric_name,
    )

    unique_jids = list(dict.fromkeys(str(j).strip() for j in req.job_ids if str(j).strip()))
    table = req.grouping_mode == "table"
    if table != bool(req.observations) or (req.pairing_mode == "key" and not table):
        raise ProteinStatsInputError("Table mode requires explicit observations")
    if table and {j for r in req.observations for j in r.source_job_ids} != set(unique_jids):
        raise ProteinStatsInputError("Table sources do not match job selection")
    if not table and len(unique_jids) < 2:
        raise ProteinStatsInputError("Select at least 2 jobs for cohort group comparison.")

    # Compile pattern rules & pairing regex up front for fast validation
    compiled_rules: list[tuple[str, str, bool, re.Pattern[str] | None]] = []
    if req.grouping_mode == "pattern_rules":
        if len(req.group_rules) < 2:
            raise ProteinStatsInputError("Provide at least 2 group matching rules (e.g. Group A vs Group B).")
        for rule in req.group_rules:
            rx: re.Pattern[str] | None = None
            if rule.is_regex:
                try:
                    rx = re.compile(rule.pattern, re.IGNORECASE)
                except re.error as exc:
                    raise ProteinStatsInputError(f"Invalid regex in group rule '{rule.name}': {exc}") from exc
            compiled_rules.append((rule.name.strip(), rule.pattern.strip(), bool(rule.is_regex), rx))

    compiled_pair_re: re.Pattern[str] | None = None
    if req.pairing_mode == "regex_capture":
        if not (req.pairing_regex or "").strip():
            raise ProteinStatsInputError("pairing_regex is required when pairing_mode='regex_capture'.")
        try:
            compiled_pair_re = re.compile(req.pairing_regex.strip(), re.IGNORECASE)
        except re.error as exc:
            raise ProteinStatsInputError(f"Invalid pairing_regex: {exc}") from exc

    surface_ids = list(dict.fromkeys(filter(None,[req.surface_run_id,*req.surface_run_ids])))
    cross_ids = list(dict.fromkeys(filter(None,[req.cross_run_id,*req.cross_run_ids])))
    extra_run_ids = surface_ids + cross_ids
    req_dump = req.model_dump(mode="json")
    for observation in req_dump.get('observations', []):
        if not observation['source_models']:
            observation.pop('source_models')  # Preserve signatures of existing tables.
    cached_id, cached_dict, sel_sig, params_hash, input_sig = await lookup_cached_protein_stats_run(
        session,
        analysis_type=PROTEIN_COHORT_GROUP_COMPARE_V1,
        request_payload=req_dump,
        job_ids=unique_jids,
        extra_run_ids=extra_run_ids,
        force_refresh=req.force_refresh,
    )
    if cached_id and cached_dict:
        cached_dict["analysis_run_id"] = cached_id
        cached_dict["cache_hit"] = True
        return CohortGroupCompareResponse.model_validate(cached_dict)

    # Load linked Surface / Cross-Analysis biophysical metrics if provided
    biophys_by_job: dict[str, dict[str, float]] = {}
    biophys_labels: dict[str, str] = {}
    linked_surface_id: str | None = None
    linked_cross_id: str | None = None

    for run_ids, run_type, extract in (
        (surface_ids,"structural_surface_v1",_extract_surface_metrics_by_job),
        (cross_ids,"structural_cross_analysis_v1",_extract_cross_metrics_by_job),
    ):
        baseline = None
        for rid in run_ids:
            saved = await session.get(AnalysisRun, rid)
            if not saved or saved.status != "completed" or saved.analysis_type != run_type:
                raise ProteinStatsInputError(f"Expected a completed {run_type} result: {rid}")
            settings = {k:v for k,v in (saved.params_json or {}).items() if k != "job_ids"}
            if baseline is not None and baseline != settings:
                raise ProteinStatsInputError("Select parts with the same reference and analysis settings.")
            baseline = settings
            result = load_analysis_result(saved)
            if not isinstance(result, Mapping):
                raise ProteinStatsInputError(f"Missing result: {rid}")
            extracted, labels = extract(result)
            for jid, values in extracted.items():
                merged = biophys_by_job.setdefault(jid,{})
                if any(merged[k] != v for k,v in values.items() if k in merged):
                    raise ProteinStatsInputError(f"Conflicting measurements for {jid}; review selected runs.")
                merged.update(values)
            biophys_labels.update(labels)
    linked_surface_id = surface_ids[0] if surface_ids else None
    linked_cross_id = cross_ids[0] if cross_ids else None

    # Chunk-load jobs & designs safely (immune to SQLite 999-parameter bind limit)
    jobs_by_id: dict[str, Job] = {}
    designs_by_job: dict[str, list[Design]] = {}
    for i in range(0, len(unique_jids), 400):
        chunk = unique_jids[i : i + 400]
        j_rows = (await session.execute(select(Job).where(Job.id.in_(chunk)))).scalars().all()
        for j in j_rows:
            jobs_by_id[str(j.id)] = j
        if table:
            continue
        d_rows = (
            await session.execute(
                _scalar_design_query()
                .where(Design.job_id.in_(chunk))
                .order_by(Design.job_id, Design.name, Design.id)
            )
        ).scalars().all()
        for d in d_rows:
            designs_by_job.setdefault(str(d.job_id), []).append(d)

    # Determine requested metrics + confidence vs biophysical split
    requested_metrics = list(dict.fromkeys(m.strip() for m in req.metrics if m and m.strip()))
    for extra_m in (req.correlate_x, req.correlate_y):
        if extra_m and extra_m.strip() and extra_m.strip() not in requested_metrics:
            requested_metrics.append(extra_m.strip())
    if not requested_metrics:
        requested_metrics = ["ipsae", "iptm", "ptm", "plddt"]

    available_metrics: list[dict[str, str]] = []
    for mk, meta in METRIC_METADATA.items():
        available_metrics.append({"metric": mk, "label": str(meta.get("label") or mk), "source": "confidence"})
    for bk, bl in sorted(biophys_labels.items()):
        available_metrics.append({"metric": bk, "label": bl, "source": "biophysical"})

    def _label_for_metric(m_key: str) -> str:
        if table:
            return m_key
        if m_key in biophys_labels:
            return biophys_labels[m_key]
        if m_key in _BIOPHYSICAL_LABELS:
            return _BIOPHYSICAL_LABELS[m_key]
        canon = normalize_metric_name(m_key)
        meta = METRIC_METADATA.get(canon)
        return str(meta.get("label") or m_key) if isinstance(meta, Mapping) else m_key

    # Build unit-level rows (seed means per job or per target inside multi-target batch jobs)
    conf_metrics = [m for m in requested_metrics if m not in biophys_labels and m not in _BIOPHYSICAL_LABELS]
    units: list[dict[str, Any]] = []
    n_unmatched = 0

    if table:
        if set(jobs_by_id) != set(unique_jids):
            raise ProteinStatsInputError("Unknown source job in table")
        available_metrics = [dict(metric=m, label=m, source="imported") for m in requested_metrics]
        units = [dict(**r.model_dump(), job_id=r.source_job_ids[0], unit_id=f"row:{i}",
                      n_models=len(r.source_rows)) for i,r in enumerate(req.observations)]
    for jid in ([] if table else unique_jids):
        job = jobs_by_id.get(jid)
        if job is None:
            continue
        job_name = str(job.name or jid)
        batch_name = str(getattr(job, "batch_name", None) or getattr(job, "batch_id", None) or "")
        mode_str = str(getattr(job, "mode", None) or getattr(job, "job_type", None) or "")
        model_str = str(getattr(job, "model_id", None) or getattr(job, "job_type", None) or "")
        j_designs = designs_by_job.get(jid) or []

        if req.target_granularity == "target" and j_designs:
            buckets: dict[str, list[Design]] = {}
            for d in j_designs:
                tname = _strip_target_seed_suffix(str(d.name or ""), job_name, getattr(d,"pdb_path",None))
                buckets.setdefault(tname, []).append(d)
        else:
            buckets = {job_name: j_designs}

        for unit_label, u_designs in buckets.items():
            grp, pkey = _match_group_and_pair_key(
                label=unit_label,
                batch_name=batch_name,
                mode=mode_str,
                model_id=model_str,
                grouping_mode=req.grouping_mode,
                compiled_rules=compiled_rules,
                pairing_mode=req.pairing_mode,
                compiled_pair_re=compiled_pair_re,
            )
            if grp is None:
                n_unmatched += 1
                continue

            metric_vals: dict[str, float] = {}
            for cm in conf_metrics:
                vals: list[float] = []
                for d in u_designs:
                    v = extract_design_metric(d, cm, chain_pair=req.chain_pair)
                    if v is not None and math.isfinite(v):
                        vals.append(float(v))
                if vals:
                    metric_vals[cm] = round(sum(vals) / float(len(vals)), 6)

            # Attach job-level biophysical metrics if available
            bmap = (biophys_by_job.get(jid) or {}) if len(buckets) == 1 else {}
            for mk in requested_metrics:
                if mk in bmap and math.isfinite(bmap[mk]):
                    metric_vals[mk] = round(float(bmap[mk]), 6)

            units.append(
                {
                    "unit_id": f"{jid}::{unit_label}" if req.target_granularity == "target" else jid,
                    "job_id": jid,
                    "label": unit_label,
                    "group": grp,
                    "pair_key": pkey,
                    "batch_name": batch_name or None,
                    "n_models": len(u_designs),
                    "metrics": metric_vals,
                }
            )

    # Preserve rule order for pattern_rules, sorted order for batch/mode/model
    if req.grouping_mode == "pattern_rules":
        present_set = {u["group"] for u in units}
        groups = [r[0] for r in compiled_rules if r[0] in present_set]
    else:
        groups = sorted({u["group"] for u in units})
    group_counts = {g: sum(1 for u in units if u["group"] == g) for g in groups}

    if len(groups) < 2:
        raise ProteinStatsInputError(
            f"Only {len(groups)} non-empty group matched ({group_counts}). Adjust group patterns or selection so at least 2 groups match."
        )

    # Resolve paired rows if exactly 2 groups and pairing requested
    ambiguous_keys: list[str] = []
    if req.pairing_mode != "none" and len(groups) != 2:
        raise ProteinStatsInputError("Paired comparisons require exactly two groups")
    paired_rows: list[dict[str, Any]] = []
    if len(groups) == 2 and req.pairing_mode != "none":
        g_a, g_b = groups[0], groups[1]
        by_pair: dict[str, dict[str, list[dict[str, Any]]]] = {}
        for u in units:
            pk = u.get("pair_key")
            if pk:
                by_pair.setdefault(str(pk), {}).setdefault(u["group"], []).append(u)
        for pk in by_pair:
            lst_a = by_pair[pk].get(g_a) or []
            lst_b = by_pair[pk].get(g_b) or []
            if len(lst_a)>1 or len(lst_b)>1:
                ambiguous_keys.append(pk)
                continue
            if not lst_a or not lst_b:
                continue
            ua, ub = lst_a[0], lst_b[0]
            pair_metrics: dict[str, dict[str, float]] = {}
            for mk in requested_metrics:
                va = _safe_float(ua["metrics"].get(mk))
                vb = _safe_float(ub["metrics"].get(mk))
                if va is not None and vb is not None:
                    pair_metrics[mk] = {
                        "a": va,
                        "b": vb,
                        "delta": round(vb - va, 6),
                    }
            paired_rows.append(
                {
                    "pair_key": pk,
                    "job_a_id": ua["job_id"],
                    "job_b_id": ub["job_id"],
                    "label_a": ua["label"],
                    "label_b": ub["label"],
                    "metrics": pair_metrics,
                }
            )

    active_client = client or get_stats_toolkit_client()
    tools_invoked: list[str] = []
    toolkit_unavailable = False
    partial_errors: list[str] = []

    try:
        workspace_id = (
            req.workspace_id.strip()
            if isinstance(req.workspace_id, str) and req.workspace_id.strip()
            else await asyncio.to_thread(active_client.resolve_workspace_id)
        )
    except StatsToolkitUnavailableError as exc:
        return CohortGroupCompareResponse(
            stats_toolkit_status="unavailable",
            reason=f"Stats Toolkit unavailable: {exc}",
            project_id=req.project_id,
            grouping_mode=req.grouping_mode,
            target_granularity=req.target_granularity,
            pairing_mode=req.pairing_mode,
            groups=groups,
            group_counts=group_counts,
            n_jobs_input=len(unique_jids),
            n_units_total=len(units) + n_unmatched,
            n_units_grouped=len(units),
            n_units_unmatched=n_unmatched,
            n_matched_pairs=len(paired_rows),
            available_metrics=available_metrics,
            units=units,
            paired_rows=paired_rows,
            linked_surface_run_id=linked_surface_id,
            linked_cross_run_id=linked_cross_id,
            tools_invoked=[],
        )

    # 1. Descriptive summaries via Stats Toolkit (batched by group::metric)
    desc_cols: dict[str, list[float]] = {}
    for mk in requested_metrics:
        for g in groups:
            vals = [float(u["metrics"][mk]) for u in units if u["group"] == g and mk in u["metrics"]]
            if vals:
                desc_cols[f"{g}::{mk}"] = vals
    desc_out: dict[str, dict[str, Any]] = {}
    col_keys = list(desc_cols.keys())
    for i in range(0, len(col_keys), 40):
        chunk_map = {k: desc_cols[k] for k in col_keys[i : i + 40]}
        _, res_d, err_d = await _run_toolkit_safe(
            active_client,
            workspace_id,
            "descriptive.summary",
            {"columns": chunk_map, "histogram_bins": 10, "shared_bins": False},
            tools_invoked,
        )
        if err_d:
            if "unavailable" in err_d.lower():
                toolkit_unavailable = True
            partial_errors.append(err_d)
        elif isinstance(res_d, Mapping):
            cols_block = res_d.get("columns") if isinstance(res_d.get("columns"), Mapping) else {}
            for ck, cinfo in cols_block.items():
                if isinstance(cinfo, Mapping):
                    desc_out[str(ck)] = dict(cinfo)

    # 2. Group / Paired statistical inference via Stats Toolkit
    metric_summaries: list[CohortGroupMetricSummary] = []
    fdr_indices: list[int] = []
    fdr_pvals: list[float] = []
    fdr_labels: list[str] = []

    for mk in requested_metrics:
        g_stats: dict[str, dict[str, float | int | None]] = {}
        for g in groups:
            raw_vals = [float(u["metrics"][mk]) for u in units if u["group"] == g and mk in u["metrics"]]
            dinfo = desc_out.get(f"{g}::{mk}") or {}
            g_stats[g] = {
                "n": int(dinfo.get("count") or len(raw_vals)),
                "mean": _safe_float(dinfo.get("mean")),
                "sd": _safe_float(dinfo.get("std") or dinfo.get("sd")),
                "median": _safe_float(dinfo.get("median")),
                "q25": _safe_float(dinfo.get("q25") or dinfo.get("p25")),
                "q75": _safe_float(dinfo.get("q75") or dinfo.get("p75")),
                "min": _safe_float(dinfo.get("min")),
                "max": _safe_float(dinfo.get("max")),
            }

        summary_item = CohortGroupMetricSummary(
            metric=mk,
            label=_label_for_metric(mk),
            group_stats=g_stats,
        )

        if len(groups) == 2:
            g_a, g_b = groups[0], groups[1]
            # Paired comparison if pairing matched >= 3 pairs for this metric
            p_a = [float(pr["metrics"][mk]["a"]) for pr in paired_rows if mk in pr["metrics"]]
            p_b = [float(pr["metrics"][mk]["b"]) for pr in paired_rows if mk in pr["metrics"]]
            if req.pairing_mode != "none" and len(p_a) >= 3:
                deltas = [b - a for a, b in zip(p_a, p_b)]
                summary_item.test_family = "paired_2group"
                summary_item.n_pairs = len(p_a)
                summary_item.delta_mean = round(sum(deltas) / float(len(deltas)), 6)
                s_d = sorted(deltas)
                mid = len(s_d) // 2
                summary_item.delta_median = round(
                    s_d[mid] if len(s_d) % 2 == 1 else 0.5 * (s_d[mid - 1] + s_d[mid]), 6
                )
                summary_item.frac_b_gt_a = round(sum(1 for d in deltas if d > 0) / float(len(deltas)), 4)

                conditions = {'before_label':g_a,'after_label':g_b}
                keys = [str(pr['pair_key']) for pr in paired_rows if mk in pr['metrics']]
                labels = {'pair_labels':keys} if all(k.strip() and len(k)<=200 for k in keys) else {}
                w_ref, w_res, w_err = await _run_toolkit_safe(
                    active_client,
                    workspace_id,
                    "inference.wilcoxon_signed_rank",
                    {**conditions, **labels, "before": p_a, "after": p_b, "alternative": "two_sided", "zero_method": "wilcox", "method": "auto", "alpha": req.alpha},
                    tools_invoked,
                )
                if w_res is not None:
                    summary_item.primary_test = "Wilcoxon signed-rank"
                    summary_item.statistic = _safe_float(w_res.get("statistic"))
                    summary_item.p_value = _safe_float(w_res.get("p_value"))
                    summary_item.stats_run = w_ref
                elif w_err:
                    summary_item.reason = w_err

                pt_ref, pt_res, _ = await _run_toolkit_safe(
                    active_client,
                    workspace_id,
                    "inference.paired_t",
                    {**conditions, "before": p_a, "after": p_b, "alpha": req.alpha},
                    tools_invoked,
                )
                if pt_res is not None:
                    summary_item.secondary_test = "Paired t-test"
                    summary_item.secondary_p_value = _safe_float(pt_res.get("p_value"))
                    summary_item.secondary_stats_run = pt_ref
                    dz = _safe_float(pt_res.get("cohens_d") or pt_res.get("effect_size"))
                    if dz is not None:
                        summary_item.effect_size = dz
                        summary_item.effect_size_label = "Cohen's dz"

                _, bs_res, _ = await _run_toolkit_safe(
                    active_client,
                    workspace_id,
                    "inference.bootstrap_interval",
                    {"sample1": deltas, "statistic": "mean", "interval_method": "percentile", "n_resamples": 1999, "seed": 42, "alpha": req.alpha},
                    tools_invoked,
                )
                if bs_res is not None:
                    raw_ci = bs_res.get("confidence_interval")
                    if isinstance(raw_ci, list) and len(raw_ci) >= 2:
                        summary_item.delta_ci_low = _safe_float(raw_ci[0])
                        summary_item.delta_ci_high = _safe_float(raw_ci[1])
                    elif isinstance(raw_ci, Mapping):
                        summary_item.delta_ci_low = _safe_float(raw_ci.get("lower") or raw_ci.get("ci_low"))
                        summary_item.delta_ci_high = _safe_float(raw_ci.get("upper") or raw_ci.get("ci_high"))
                    else:
                        summary_item.delta_ci_low = _safe_float(bs_res.get("ci_low"))
                        summary_item.delta_ci_high = _safe_float(bs_res.get("ci_high"))
            elif req.pairing_mode != "none":
                summary_item.test_family = "paired_2group"
                summary_item.n_pairs = len(p_a)
                summary_item.reason = "Fewer than three complete unambiguous pairs; no independent test substituted."
            else:
                v_a = [float(u["metrics"][mk]) for u in units if u["group"] == g_a and mk in u["metrics"]]
                v_b = [float(u["metrics"][mk]) for u in units if u["group"] == g_b and mk in u["metrics"]]
                summary_item.test_family = "unpaired_2group"
                if len(v_a) >= 2 and len(v_b) >= 2:
                    ma = sum(v_a) / float(len(v_a))
                    mb = sum(v_b) / float(len(v_b))
                    summary_item.delta_mean = round(mb - ma, 6)
                    mw_ref, mw_res, mw_err = await _run_toolkit_safe(
                        active_client,
                        workspace_id,
                        "inference.mann_whitney_u",
                        {"group1": v_a, "group2": v_b, "alternative": "two_sided", "method": "auto", "alpha": req.alpha},
                        tools_invoked,
                    )
                    if mw_res is not None:
                        summary_item.primary_test = "Mann-Whitney U"
                        summary_item.statistic = _safe_float(mw_res.get("statistic") or mw_res.get("u_statistic"))
                        summary_item.p_value = _safe_float(mw_res.get("p_value"))
                        summary_item.stats_run = mw_ref
                        eff = _safe_float(mw_res.get("rank_biserial") or mw_res.get("effect_size"))
                        if eff is not None:
                            summary_item.effect_size = eff
                            summary_item.effect_size_label = "Rank-biserial r"
                    elif mw_err:
                        summary_item.reason = mw_err

                    wt_ref, wt_res, _ = await _run_toolkit_safe(
                        active_client,
                        workspace_id,
                        "inference.welch_t",
                        {"group1": v_a, "group2": v_b, "alpha": req.alpha},
                        tools_invoked,
                    )
                    if wt_res is not None:
                        summary_item.secondary_test = "Welch's t-test"
                        summary_item.secondary_p_value = _safe_float(wt_res.get("p_value"))
                        summary_item.secondary_stats_run = wt_ref
                        if summary_item.effect_size is None:
                            cd = _safe_float(wt_res.get("cohens_d") or wt_res.get("hedges_g"))
                            if cd is not None:
                                summary_item.effect_size = cd
                                summary_item.effect_size_label = "Cohen's d"
                else:
                    summary_item.reason = "Need >= 2 observations per group"
        else:
            # 3+ groups: Kruskal-Wallis + Dunn-Holm + Welch/Equal ANOVA
            vals_all: list[float] = []
            grps_all: list[str] = []
            for u in units:
                if mk in u["metrics"]:
                    vals_all.append(float(u["metrics"][mk]))
                    grps_all.append(u["group"])
            non_empty_g = {g for g in grps_all}
            summary_item.test_family = "multi_group"
            if len(non_empty_g) >= 2 and len(vals_all) >= len(non_empty_g) + 2:
                kw_ref, kw_res, kw_err = await _run_toolkit_safe(
                    active_client,
                    workspace_id,
                    "inference.kruskal_wallis",
                    {"values": vals_all, "groups": grps_all, "alpha": req.alpha, "post_hoc": "dunn_holm"},
                    tools_invoked,
                )
                if kw_res is not None:
                    summary_item.primary_test = "Kruskal-Wallis (Dunn-Holm)"
                    summary_item.statistic = _safe_float(kw_res.get("statistic") or kw_res.get("h_statistic"))
                    summary_item.p_value = _safe_float(kw_res.get("p_value"))
                    summary_item.stats_run = kw_ref
                    eta2 = _safe_float(kw_res.get("epsilon_squared") or kw_res.get("eta_squared") or kw_res.get("effect_size"))
                    if eta2 is not None:
                        summary_item.effect_size = eta2
                        summary_item.effect_size_label = "Epsilon²"
                    ph = kw_res.get("pairwise") or kw_res.get("post_hoc_results") or kw_res.get("pairwise_comparisons") or kw_res.get("post_hoc")
                    if isinstance(ph, list):
                        summary_item.post_hoc = [dict(x) for x in ph if isinstance(x, Mapping)]
                elif kw_err:
                    summary_item.reason = kw_err

                aov_ref, aov_res, _ = await _run_toolkit_safe(
                    active_client,
                    workspace_id,
                    "inference.one_way_anova",
                    {"values": vals_all, "groups": grps_all, "variance_model": "welch", "post_hoc": "games_howell", "alpha": req.alpha},
                    tools_invoked,
                )
                if aov_res is None:
                    aov_ref, aov_res, _ = await _run_toolkit_safe(
                        active_client,
                        workspace_id,
                        "inference.one_way_anova",
                        {"values": vals_all, "groups": grps_all, "variance_model": "equal", "post_hoc": "tukey_hsd", "alpha": req.alpha},
                        tools_invoked,
                    )
                if aov_res is not None:
                    summary_item.secondary_test = "One-way ANOVA"
                    summary_item.secondary_p_value = _safe_float(aov_res.get("p_value"))
                    summary_item.secondary_stats_run = aov_ref
            else:
                summary_item.reason = "Insufficient observations across groups"

        if summary_item.p_value is not None:
            fdr_indices.append(len(metric_summaries))
            fdr_pvals.append(summary_item.p_value)
            fdr_labels.append(mk)
        metric_summaries.append(summary_item)

    # 3. Benjamini-Hochberg FDR across tested metrics
    if len(fdr_pvals) >= 2:
        _, fdr_res, _ = await _run_toolkit_safe(
            active_client,
            workspace_id,
            "inference.adjust_p_values",
            {"p_values": fdr_pvals, "method": "benjamini_hochberg", "alpha": req.alpha, "labels": fdr_labels},
            tools_invoked,
        )
        if fdr_res is not None:
            adj = fdr_res.get("adjusted_p_values") or fdr_res.get("q_values") or []
            if isinstance(adj, list) and len(adj) == len(fdr_indices):
                for idx_m, qv in zip(fdr_indices, adj):
                    metric_summaries[idx_m].q_value = _safe_float(qv)
    elif len(fdr_pvals) == 1:
        metric_summaries[fdr_indices[0]].q_value = fdr_pvals[0]

    # 4. Multi-metric standardized PCA via Stats Toolkit
    pca_summary: CohortGroupPcaSummary | None = None
    if req.run_pca and len(requested_metrics) >= 2:
        # Keep metrics that have non-zero variance and >= 50% coverage across grouped units
        usable_feats: list[str] = []
        for mk in requested_metrics:
            vals = [float(u["metrics"][mk]) for u in units if mk in u["metrics"]]
            if len(vals) >= max(4, int(0.5 * len(units))) and (max(vals) - min(vals)) > 1e-12:
                usable_feats.append(mk)
        pca_rows = [u for u in units if all(mk in u["metrics"] for mk in usable_feats)]
        if len(usable_feats) >= 2 and len(pca_rows) >= 4:
            mat = [[float(u["metrics"][mk]) for mk in usable_feats] for u in pca_rows]
            n_comp = min(4, len(usable_feats), len(pca_rows) - 1)
            pca_ref, pca_res, pca_err = await _run_toolkit_safe(
                active_client,
                workspace_id,
                "multivariate.pca",
                {"matrix": mat, "n_components": n_comp, "standardize": True},
                tools_invoked,
            )
            if pca_res is not None:
                raw_scores = pca_res.get("scores") or pca_res.get("transformed") or []
                evr = [float(x) for x in (pca_res.get("explained_variance_ratio") or [])]
                pts: list[dict[str, Any]] = []
                by_g: dict[str, list[tuple[float, float]]] = {}
                for u, sc in zip(pca_rows, raw_scores):
                    pc1 = float(sc[0]) if len(sc) > 0 else 0.0
                    pc2 = float(sc[1]) if len(sc) > 1 else 0.0
                    pts.append(
                        {
                            "unit_id": u["unit_id"],
                            "job_id": u["job_id"],
                            "label": u["label"],
                            "group": u["group"],
                            "pc1": round(pc1, 4),
                            "pc2": round(pc2, 4),
                        }
                    )
                    by_g.setdefault(u["group"], []).append((pc1, pc2))
                centroids: dict[str, dict[str, float | int]] = {}
                for g, gpts in by_g.items():
                    centroids[g] = {
                        "n": len(gpts),
                        "pc1_mean": round(sum(p[0] for p in gpts) / float(len(gpts)), 4),
                        "pc2_mean": round(sum(p[1] for p in gpts) / float(len(gpts)), 4),
                    }
                raw_loadings = pca_res.get("loadings") or []
                loadings_out: list[dict[str, Any]] = []
                if isinstance(raw_loadings, list) and len(raw_loadings) >= 2:
                    # loadings shape is (n_components, n_features)
                    if len(raw_loadings[0]) == len(usable_feats):
                        for fi, fname in enumerate(usable_feats):
                            loadings_out.append(
                                {
                                    "feature": fname,
                                    "label": _label_for_metric(fname),
                                    "pc1": round(float(raw_loadings[0][fi]), 4),
                                    "pc2": round(float(raw_loadings[1][fi]), 4),
                                }
                            )
                pca_summary = CohortGroupPcaSummary(
                    status="completed",
                    feature_names=usable_feats,
                    explained_variance_ratio=[round(x, 4) for x in evr],
                    points=pts,
                    centroids=centroids,
                    loadings=loadings_out,
                    stats_run=pca_ref,
                )
            else:
                pca_summary = CohortGroupPcaSummary(status="skipped", reason=pca_err or "PCA failed")
        else:
            pca_summary = CohortGroupPcaSummary(
                status="skipped",
                reason="Need >= 2 varying metrics across >= 4 complete runs for PCA.",
            )

    # 5. Optional X vs Y cross-metric correlation via Stats Toolkit (Spearman + Pearson)
    corr_summary: CohortGroupCorrelationSummary | None = None
    if req.correlate_x and req.correlate_y and req.correlate_x != req.correlate_y:
        mx, my = req.correlate_x.strip(), req.correlate_y.strip()
        c_pts = [
            {
                "unit_id": u["unit_id"],
                "job_id": u["job_id"],
                "label": u["label"],
                "group": u["group"],
                "x": float(u["metrics"][mx]),
                "y": float(u["metrics"][my]),
            }
            for u in units
            if mx in u["metrics"] and my in u["metrics"]
        ]
        if len(c_pts) >= 4:
            xs = [p["x"] for p in c_pts]
            ys = [p["y"] for p in c_pts]
            sp_ref, sp_res, sp_err = await _run_toolkit_safe(
                active_client,
                workspace_id,
                "inference.correlation_matrix",
                {"columns": {"x": xs, "y": ys}, "method": "spearman", "p_adjust_method": "benjamini_hochberg", "alpha": req.alpha},
                tools_invoked,
            )
            _, pr_res, _ = await _run_toolkit_safe(
                active_client,
                workspace_id,
                "inference.correlation_matrix",
                {"columns": {"x": xs, "y": ys}, "method": "pearson", "p_adjust_method": "benjamini_hochberg", "alpha": req.alpha},
                tools_invoked,
            )

            def _extract_pair_corr(res_obj: Mapping[str, Any] | None) -> tuple[float | None, float | None]:
                if not isinstance(res_obj, Mapping):
                    return None, None
                pairs_list = res_obj.get("pairs")
                if isinstance(pairs_list, list) and pairs_list:
                    p0 = pairs_list[0]
                    if isinstance(p0, Mapping):
                        return _safe_float(p0.get("statistic",p0.get("r",p0.get("correlation",p0.get("rho"))))), _safe_float(p0.get("p_value"))
                mat_c = res_obj.get("correlation_matrix") or res_obj.get("matrix")
                mat_p = res_obj.get("p_value_matrix") or res_obj.get("p_values")
                r_val = _safe_float(mat_c[0][1]) if isinstance(mat_c, list) and len(mat_c) >= 2 and len(mat_c[0]) >= 2 else None
                p_val = _safe_float(mat_p[0][1]) if isinstance(mat_p, list) and len(mat_p) >= 2 and len(mat_p[0]) >= 2 else None
                return r_val, p_val

            rho, rho_p = _extract_pair_corr(sp_res)
            pr_r, pr_p = _extract_pair_corr(pr_res)
            corr_summary = CohortGroupCorrelationSummary(
                status="completed" if sp_res is not None else "skipped",
                reason=sp_err if sp_res is None else None,
                metric_x=mx,
                metric_y=my,
                n_points=len(c_pts),
                spearman_rho=rho,
                spearman_p=rho_p,
                pearson_r=pr_r,
                pearson_p=pr_p,
                points=c_pts,
                stats_run=sp_ref,
            )
        else:
            corr_summary = CohortGroupCorrelationSummary(
                status="skipped",
                metric_x=mx,
                metric_y=my,
                n_points=len(c_pts),
                reason="Need >= 4 complete points for both X and Y metrics.",
            )

    # Secondary tests can fail without setting a metric-level reason.
    report = current.get()
    if report and report.errors and not partial_errors:
        partial_errors.append("Failed Toolkit operations: " + ", ".join(dict.fromkeys(report.errors)))

    st_status: Literal["ready", "partial", "unavailable"] = (
        "unavailable"
        if toolkit_unavailable
        else ("partial" if partial_errors else "ready")
    )

    mixed = {}
    if table and any(u.get("block") for u in units):
        for metric in requested_metrics:
            complete = [u for u in units if u.get("block") and metric in u["metrics"]]
            ref, result, error = await _run_toolkit_safe(active_client, workspace_id,
                "models.linear_mixed_effects", {
                    "response": [u["metrics"][metric] for u in complete],
                    "group_ids": [u["block"] for u in complete],
                    "categorical_predictors": [{"condition":u["group"]} for u in complete],
                    "interactions": [], "reference_levels": {"condition":groups[0]},
                    "covariance_structure":"independent", "alpha":req.alpha, "max_iterations":300,
                }, tools_invoked)
            mixed[metric] = dict(n=len(complete), stats_run=ref, result=result, error=error)
            if error:
                st_status = "partial"
                partial_errors.append(error)
    resp = CohortGroupCompareResponse(
        mixed_effects=mixed, ambiguous_keys=ambiguous_keys, column_mapping=req.column_mapping,
        analysis_run_id=None,
        cache_hit=False,
        stats_toolkit_status=st_status,
        reason="; ".join(partial_errors[:3]) if partial_errors else None,
        project_id=req.project_id,
        grouping_mode=req.grouping_mode,
        target_granularity=req.target_granularity,
        pairing_mode=req.pairing_mode,
        groups=groups,
        group_counts=group_counts,
        n_jobs_input=len(unique_jids),
        n_units_total=len(units) + n_unmatched,
        n_units_grouped=len(units),
        n_units_unmatched=n_unmatched,
        n_matched_pairs=len(paired_rows),
        available_metrics=available_metrics,
        metric_summaries=metric_summaries,
        pca=pca_summary,
        correlation=corr_summary,
        units=units,
        paired_rows=paired_rows,
        linked_run_ids=extra_run_ids,
        linked_surface_run_id=linked_surface_id,
        linked_cross_run_id=linked_cross_id,
        tools_invoked=tools_invoked,
    )

    if st_status in {"ready", "partial"}:
        saved_id = await persist_protein_stats_run(
            session,
            analysis_type=PROTEIN_COHORT_GROUP_COMPARE_V1,
            request_payload=req_dump,
            job_ids=unique_jids,
            selection_sig=sel_sig,
            params_hash=params_hash,
            input_sig=input_sig,
            response_dict=resp.model_dump(mode="json"),
            summary_extra={
                "groups": groups,
                "n_units_grouped": len(units),
                "n_matched_pairs": len(paired_rows),
                "metrics": requested_metrics,
            },
        )
        if saved_id:
            resp.analysis_run_id = saved_id

    return resp
