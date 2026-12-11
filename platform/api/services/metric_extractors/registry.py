from __future__ import annotations

import csv
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from database import AnalysisRun, Design, Job
from metric_models import (
    _is_missing_metric_table_error,
    upsert_design_metrics,
    upsert_job_metrics,
)
from paths import resolve_runtime_data_path

# 7 new columns added to database.Design by Lane 3 (always guarded via hasattr).
EXTENDED_DESIGN_SCALAR_COLUMNS: Tuple[str, ...] = (
    "ipsae_min",
    "pdockq",
    "pdockq2",
    "lis",
    "ranking_score",
    "buried_sasa",
    "interface_ddg",
)

# Standard core scalar/summary columns already present on database.Design.
BASE_DESIGN_SCALAR_COLUMNS: Tuple[str, ...] = (
    "plddt_overall",
    "plddt_binder",
    "plddt_target",
    "pae_interaction",
    "pae_overall",
    "rmsd_overall",
    "rmsd_binder",
    "rmsd_target",
    "conf_score",
    "ptm",
    "iptm",
    "protein_iptm",
    "ligand_iptm",
    "complex_iplddt",
    "complex_ipde",
    "disorder",
    "num_recycles",
    "has_clash",
    "affinity_score",
    "binder_probability",
    "mpnn_score",
    "fampnn_psce",
    "rog",
    "rfd_rog",
    "num_helices",
    "num_strands",
    "binder_length",
    "ipsae",
    "ipsae_binder_to_target",
    "ipsae_target_to_binder",
    "ipsae_d0chn",
    "ipsae_d0dom",
    "ipsae_chain_pair",
    "ipsae_pae_cutoff",
    "ipsae_dist_cutoff",
    "frustration_high_count",
    "frustration_min_count",
    "frustration_pct_high",
    "maturation_delta_interface",
    "maturation_interface_score",
    "maturation_rmsd",
    "maturation_selected_delta_interface",
    "maturation_selected_interface_score",
    "maturation_selected_rmsd",
    "maturation_nonselected_rmsd",
    "ppiflow_objective_score",
    "humanness_score",
    "detected_antibody_chains",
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
    "fr2_contacts",
    "de_loop",
    "fr3_contacts",
    "fr4_contacts",
    "chain_metrics",
)

CORE_DESIGN_SCALAR_COLUMNS: Tuple[str, ...] = BASE_DESIGN_SCALAR_COLUMNS + EXTENDED_DESIGN_SCALAR_COLUMNS

SUPPORTED_MODEL_IDS: Tuple[str, ...] = (
    "protenix",
    "boltz2",
    "boltz_cp_experimental",
    "boltzgen",
    "chai",
    "opendde",
    "esmfold2",
    "bindcraft",
    "bindcraft2",
    "ppiflow",
    "template_antibody_denovo",
    "antibody_child",
    "rfantibody_child",
    "fampnn",
    "fampnn_child",
    "caliby_binder",
    "rfd4_proteina",
    "proteinbase",
    "proteinmpnn",
    "ligandmpnn",
    "molecular_dynamics",
    "pytorch_frustratometer",
    "frustrampnn",
)

SUPPORTED_ANALYSIS_TYPES: Tuple[str, ...] = (
    "ipsae_interface",
    "structure_summary",
    "chain_metrics",
    "antibody_annotation_pack",
    "fampnn_psce_profile",
    "frustratometer_summary",
    "job_metric_summary",
    "job_correlation_matrix",
    "binder_pose_comparison",
    "structural_cross_analysis_v1",
    "structural_surface_v1",
    "bioemu2_ensemble_mds",
    "md_convergence_diagnostics",
    "confornets_mds",
    "job_aa_composition",
    "job_cdr_logo_pack",
    "contact_map",
    "pae_matrix",
    "selection_metric_summary",
    "selection_batch_summary",
    "cohort_structural_compare_v1",
)

_INT_COLUMNS = frozenset({
    "num_helices",
    "num_strands",
    "num_recycles",
    "binder_length",
    "frustration_high_count",
    "frustration_min_count",
    "cdr_h1_length",
    "cdr_h2_length",
    "cdr_h3_length",
    "cdr_l1_length",
    "cdr_l2_length",
    "cdr_l3_length",
})
_BOOL_COLUMNS = frozenset({"has_clash"})
_TEXT_COLUMNS = frozenset({
    "ipsae_chain_pair",
    "detected_antibody_chains",
    "antibody_type",
    "cdr_h1",
    "cdr_h2",
    "cdr_h3",
    "cdr_l1",
    "cdr_l2",
    "cdr_l3",
    "fr2_contacts",
    "de_loop",
    "fr3_contacts",
    "fr4_contacts",
})
_JSON_COLUMNS = frozenset({"chain_metrics"})


@dataclass
class ExtractionResult:
    """Structured output of a model or analysis_run metric extraction."""

    core_scalars: Dict[str, Any] = field(default_factory=dict)
    design_metrics: List[Dict[str, Any]] = field(default_factory=list)
    job_metrics: List[Dict[str, Any]] = field(default_factory=list)
    producer_version: Optional[str] = None

    def add_core(self, field_name: str, value: Any, *, overwrite: bool = False) -> None:
        if value is None:
            return
        if not overwrite and self.core_scalars.get(field_name) is not None:
            return
        if field_name in _BOOL_COLUMNS:
            parsed_bool = _safe_bool(value)
            if parsed_bool is not None:
                self.core_scalars[field_name] = parsed_bool
            return
        if field_name in _INT_COLUMNS:
            parsed_int = _safe_int(value)
            if parsed_int is not None:
                self.core_scalars[field_name] = parsed_int
            return
        if field_name in _TEXT_COLUMNS:
            parsed_text = _safe_text(value)
            if parsed_text is not None:
                self.core_scalars[field_name] = parsed_text
            return
        if field_name in _JSON_COLUMNS:
            if isinstance(value, Mapping):
                self.core_scalars[field_name] = dict(value)
            return
        parsed_float = _safe_float(value)
        if parsed_float is not None:
            self.core_scalars[field_name] = parsed_float

    def add_design_metric(
        self,
        namespace: str,
        metric_key: str,
        value: Any,
        *,
        unit: Optional[str] = None,
        producer_version: Optional[str] = None,
        analysis_run_id: Optional[str] = None,
        design_id: Optional[str] = None,
    ) -> None:
        if value is None or not namespace or not metric_key:
            return
        entry: Dict[str, Any] = {
            "namespace": str(namespace),
            "metric_key": str(metric_key),
            "unit": unit,
            "producer_version": producer_version or self.producer_version,
            "analysis_run_id": analysis_run_id,
        }
        if design_id:
            entry["design_id"] = str(design_id)
        if isinstance(value, bool):
            entry["value_num"] = 1.0 if value else 0.0
            entry["value_text"] = "true" if value else "false"
        elif isinstance(value, (int, float)):
            parsed = _safe_float(value)
            if parsed is None:
                return
            entry["value_num"] = parsed
        else:
            parsed = _safe_float(value)
            if parsed is not None:
                entry["value_num"] = parsed
            else:
                text = _safe_text(value)
                if text is None:
                    return
                entry["value_text"] = text
        self.design_metrics.append(entry)

    def add_job_metric(
        self,
        namespace: str,
        metric_key: str,
        value: Any = None,
        *,
        summary_json: Any = None,
        analysis_run_id: Optional[str] = None,
        job_id: Optional[str] = None,
    ) -> None:
        if value is None and summary_json is None:
            return
        if not namespace or not metric_key:
            return
        entry: Dict[str, Any] = {
            "namespace": str(namespace),
            "metric_key": str(metric_key),
            "summary_json": summary_json,
            "analysis_run_id": analysis_run_id,
        }
        if job_id:
            entry["job_id"] = str(job_id)
        if value is not None:
            if isinstance(value, bool):
                entry["value_num"] = 1.0 if value else 0.0
                entry["value_text"] = "true" if value else "false"
            elif isinstance(value, (int, float)):
                parsed = _safe_float(value)
                if parsed is not None:
                    entry["value_num"] = parsed
            else:
                parsed = _safe_float(value)
                if parsed is not None:
                    entry["value_num"] = parsed
                else:
                    text = _safe_text(value)
                    if text is not None:
                        entry["value_text"] = text
        if entry.get("value_num") is None and entry.get("value_text") is None and entry.get("summary_json") is None:
            return
        self.job_metrics.append(entry)

    def merge(self, other: "ExtractionResult") -> None:
        for key, value in other.core_scalars.items():
            self.add_core(key, value)
        self.design_metrics.extend(other.design_metrics)
        self.job_metrics.extend(other.job_metrics)
        if not self.producer_version and other.producer_version:
            self.producer_version = other.producer_version


# ─────────────────────────────────────────────────────────────────────────────
# Scalar / Matrix Coercion Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _attr(obj: Any, key: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, Mapping):
        return obj.get(key)
    return getattr(obj, key, None)


def _safe_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _safe_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    parsed = _safe_float(value)
    if parsed is None:
        return None
    return int(round(parsed))


def _safe_bool(value: Any) -> Optional[bool]:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            return None
        return bool(float(value) != 0.0)
    text = str(value).strip().lower()
    if text in {"true", "1", "yes", "y"}:
        return True
    if text in {"false", "0", "no", "n"}:
        return False
    return None


def _safe_text(value: Any, *, max_len: int = 512) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text[:max_len] if text else None


def _latest_value(raw: Any) -> Any:
    if isinstance(raw, list):
        for item in reversed(raw):
            if item is not None and item != "":
                return item
        return None
    return raw


def _latest_float(mapping: Mapping[str, Any], *keys: str) -> Optional[float]:
    for key in keys:
        if key not in mapping:
            continue
        parsed = _safe_float(_latest_value(mapping.get(key)))
        if parsed is not None:
            return parsed
    return None


def _normalize_plddt_percent(value: Any) -> Optional[float]:
    parsed = _safe_float(_latest_value(value))
    if parsed is None:
        return None
    if 0.0 <= parsed <= 1.0:
        return round(parsed * 100.0, 4)
    return round(parsed, 4)


def _off_diagonal_matrix_values(matrix: Any) -> List[float]:
    """Extract all finite off-diagonal numeric values from a list-of-lists or dict-of-dicts matrix."""
    values: List[float] = []
    if isinstance(matrix, list):
        for i, row in enumerate(matrix):
            if not isinstance(row, list):
                continue
            for j, cell in enumerate(row):
                if i == j:
                    continue
                num = _safe_float(cell)
                if num is not None:
                    values.append(num)
    elif isinstance(matrix, Mapping):
        for i_key, row in matrix.items():
            if not isinstance(row, Mapping):
                continue
            for j_key, cell in row.items():
                if str(i_key) == str(j_key):
                    continue
                num = _safe_float(cell)
                if num is not None:
                    values.append(num)
    return values


def _off_diagonal_role_matrix_values(
    matrix: Any,
    chain_ids: Optional[Sequence[Any]],
    binder_chains: Optional[Sequence[str]],
    target_chains: Optional[Sequence[str]],
) -> List[float]:
    """Extract finite cross-role (binder <-> target) entries when roles & chain_ids align."""
    if not binder_chains or not target_chains:
        return []
    binder_set = {str(c).strip() for c in binder_chains if str(c).strip()}
    target_set = {str(c).strip() for c in target_chains if str(c).strip()}
    if not binder_set or not target_set:
        return []
    values: List[float] = []
    if isinstance(matrix, list) and isinstance(chain_ids, list) and len(chain_ids) == len(matrix):
        labels = [str(c).strip() for c in chain_ids]
        for i, row in enumerate(matrix):
            if not isinstance(row, list) or len(row) != len(labels):
                continue
            for j, cell in enumerate(row):
                if i == j:
                    continue
                ci, cj = labels[i], labels[j]
                if (ci in binder_set and cj in target_set) or (ci in target_set and cj in binder_set):
                    num = _safe_float(cell)
                    if num is not None:
                        values.append(num)
    elif isinstance(matrix, Mapping):
        for i_key, row in matrix.items():
            if not isinstance(row, Mapping):
                continue
            for j_key, cell in row.items():
                ci, cj = str(i_key).strip(), str(j_key).strip()
                if ci == cj:
                    continue
                if (ci in binder_set and cj in target_set) or (ci in target_set and cj in binder_set):
                    num = _safe_float(cell)
                    if num is not None:
                        values.append(num)
    return values


def _design_roles(design: Any) -> Tuple[List[str], List[str]]:
    role_map = _attr(design, "review_role_map")
    binder: List[str] = []
    target: List[str] = []
    if isinstance(role_map, Mapping):
        raw_b = role_map.get("binder_chains") or role_map.get("antibody_chains") or []
        raw_t = role_map.get("target_chains") or role_map.get("antigen_chains") or []
        if isinstance(raw_b, str):
            binder = [c.strip() for c in raw_b.split(",") if c.strip()]
        elif isinstance(raw_b, list):
            binder = [str(c).strip() for c in raw_b if str(c).strip()]
        if isinstance(raw_t, str):
            target = [c.strip() for c in raw_t.split(",") if c.strip()]
        elif isinstance(raw_t, list):
            target = [str(c).strip() for c in raw_t if str(c).strip()]
    if not binder:
        det_b = _attr(design, "detected_antibody_chains")
        if isinstance(det_b, str):
            binder = [c.strip() for c in det_b.split(",") if c.strip()]
    if not target:
        det_t = _attr(design, "detected_target_chain")
        if isinstance(det_t, str):
            target = [c.strip() for c in det_t.split(",") if c.strip()]
    return binder, target


def _resolve_path(raw: Any) -> Optional[Path]:
    if not raw:
        return None
    try:
        resolved = resolve_runtime_data_path(str(raw))
        if resolved.exists():
            return resolved
    except Exception:
        pass
    try:
        fallback = Path(str(raw)).expanduser()
        if fallback.exists():
            return fallback
    except Exception:
        pass
    return None


def _load_json_file(path: Optional[Path]) -> Optional[Dict[str, Any]]:
    if path is None or not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else None
    except Exception:
        return None


def _flatten_numeric_dict(
    payload: Mapping[str, Any],
    *,
    prefix: str = "",
    max_depth: int = 3,
    max_items: int = 200,
) -> List[Tuple[str, Any]]:
    """Flatten compact scalar/short-string entries from a nested dict (skips large arrays)."""
    out: List[Tuple[str, Any]] = []

    def _walk(node: Mapping[str, Any], cur_prefix: str, depth: int) -> None:
        if depth > max_depth or len(out) >= max_items:
            return
        for k, v in node.items():
            if len(out) >= max_items:
                break
            key_part = str(k).strip()
            if not key_part:
                continue
            full_key = f"{cur_prefix}.{key_part}" if cur_prefix else key_part
            if isinstance(v, Mapping):
                _walk(v, full_key, depth + 1)
            elif isinstance(v, bool):
                out.append((full_key, v))
            elif isinstance(v, (int, float)):
                num = _safe_float(v)
                if num is not None:
                    out.append((full_key, num))
            elif isinstance(v, str) and len(v.strip()) <= 128:
                if v.strip():
                    out.append((full_key, v.strip()))

    _walk(payload, prefix, 0)
    return out


def _extract_core_protein_scientific_scalars(cm: Mapping[str, Any]) -> Tuple[Dict[str, Tuple[float, Optional[str], Optional[str]]], Optional[str]]:
    """Read-only extraction of scalar entries from confidence_metrics['core_protein_scientific']['metrics']."""
    cps = cm.get("core_protein_scientific")
    if not isinstance(cps, Mapping):
        return {}, None
    metrics_block = cps.get("metrics")
    entries: List[Mapping[str, Any]] = []
    if isinstance(metrics_block, list):
        entries = [item for item in metrics_block if isinstance(item, Mapping)]
    elif isinstance(metrics_block, Mapping):
        entries = [item for item in metrics_block.values() if isinstance(item, Mapping)]
    scalars: Dict[str, Tuple[float, Optional[str], Optional[str]]] = {}
    producer_version: Optional[str] = None
    for item in entries:
        state = item.get("state")
        if state is not None and str(state).strip().lower() not in {"ok", "available", "present"}:
            continue
        key = _safe_text(item.get("metric_key"), max_len=128)
        val = _safe_float(item.get("value"))
        if not key or val is None:
            continue
        unit = _safe_text(item.get("unit"), max_len=64)
        pv = _safe_text(item.get("producer_version"), max_len=128)
        if pv and not producer_version:
            producer_version = pv
        scalars[key] = (val, unit, pv)
    return scalars, producer_version


def _resolve_model_id(design: Any, job: Any = None, explicit_model_id: Optional[str] = None) -> str:
    candidates = [
        explicit_model_id,
        _attr(job, "model_id"),
        _attr(design, "producer_model_id"),
    ]
    prov = _attr(design, "provenance")
    if isinstance(prov, Mapping):
        candidates.append(prov.get("model_id"))
        candidates.append(prov.get("source"))
        job_block = prov.get("job")
        if isinstance(job_block, Mapping):
            candidates.append(job_block.get("model_id"))
    candidates.append(_attr(design, "stage_family"))
    for cand in candidates:
        token = str(cand or "").strip().lower()
        if token:
            return token
    return "unknown"


# ─────────────────────────────────────────────────────────────────────────────
# Per-Model Design Extractors
# ─────────────────────────────────────────────────────────────────────────────


def _extract_protenix(design: Any, job: Any, cm: Mapping[str, Any], out: ExtractionResult, *, namespace: str = "protenix") -> None:
    binder_chains, target_chains = _design_roles(design)
    chain_ids = cm.get("chain_ids") if isinstance(cm.get("chain_ids"), list) else None

    # Core pLDDT / pTM / ipTM / ranking / disorder / clash / recycles
    plddt = _normalize_plddt_percent(cm.get("mean_plddt") if "mean_plddt" in cm else cm.get("plddt"))
    if plddt is None:
        plddt = _normalize_plddt_percent(_attr(design, "plddt_overall"))
    out.add_core("plddt_overall", plddt)
    out.add_design_metric(namespace, "plddt_overall", plddt, unit="percent")

    ptm = _latest_float(cm, "ptm")
    iptm = _latest_float(cm, "iptm")
    ranking_score = _latest_float(cm, "ranking_score")
    fraction_disordered = _latest_float(cm, "fraction_disordered", "disorder")
    gpde = _latest_float(cm, "gpde")
    num_recycles = _safe_int(cm.get("num_recycles"))
    has_clash = _safe_bool(cm.get("has_clash"))

    out.add_core("ptm", ptm)
    out.add_core("iptm", iptm)
    out.add_core("ranking_score", ranking_score)
    if ranking_score is not None:
        out.add_core("conf_score", ranking_score)
    out.add_core("disorder", fraction_disordered)
    out.add_core("num_recycles", num_recycles)
    out.add_core("has_clash", has_clash)

    out.add_design_metric(namespace, "ptm", ptm)
    out.add_design_metric(namespace, "iptm", iptm)
    out.add_design_metric(namespace, "ranking_score", ranking_score)
    out.add_design_metric(namespace, "fraction_disordered", fraction_disordered)
    out.add_design_metric(namespace, "gpde", gpde, unit="angstrom")
    out.add_design_metric(namespace, "num_recycles", num_recycles)
    out.add_design_metric(namespace, "has_clash", has_clash)

    # LIVE GAP FIX: extract pae_interaction from chain_pair_pae_min (or explicit pae_interaction/interface_pae)
    pae_interaction = _latest_float(cm, "pae_interaction", "interface_pae", "complex_ipae", "i_pae")
    cp_pae = cm.get("chain_pair_pae_min")
    if cp_pae is not None:
        role_vals = _off_diagonal_role_matrix_values(cp_pae, chain_ids, binder_chains, target_chains)
        off_vals = role_vals or _off_diagonal_matrix_values(cp_pae)
        if off_vals:
            min_pae = round(min(off_vals), 4)
            mean_pae = round(sum(off_vals) / len(off_vals), 4)
            if pae_interaction is None:
                pae_interaction = min_pae
            out.add_design_metric(namespace, "chain_pair_pae_min_min", min_pae, unit="angstrom")
            out.add_design_metric(namespace, "chain_pair_pae_min_mean", mean_pae, unit="angstrom")
    out.add_core("pae_interaction", pae_interaction)
    out.add_design_metric(namespace, "pae_interaction", pae_interaction, unit="angstrom")

    # chain_pair_max_contact
    cp_contact = cm.get("chain_pair_max_contact")
    if cp_contact is not None:
        role_contacts = _off_diagonal_role_matrix_values(cp_contact, chain_ids, binder_chains, target_chains)
        contact_vals = role_contacts or _off_diagonal_matrix_values(cp_contact)
        if contact_vals:
            max_contact = round(max(contact_vals), 4)
            mean_contact = round(sum(contact_vals) / len(contact_vals), 4)
            out.add_design_metric(namespace, "chain_pair_max_contact_max", max_contact)
            out.add_design_metric(namespace, "chain_pair_max_contact_mean", mean_contact)
            out.add_design_metric(namespace, "chain_pair_max_contact", max_contact)

    # chain_pair_gpde / complex_ipde
    cp_gpde = cm.get("chain_pair_gpde")
    if cp_gpde is not None:
        role_gpde = _off_diagonal_role_matrix_values(cp_gpde, chain_ids, binder_chains, target_chains)
        gpde_vals = role_gpde or _off_diagonal_matrix_values(cp_gpde)
        if gpde_vals:
            min_gpde = round(min(gpde_vals), 4)
            mean_gpde = round(sum(gpde_vals) / len(gpde_vals), 4)
            out.add_core("complex_ipde", min_gpde)
            out.add_design_metric(namespace, "chain_pair_gpde_min", min_gpde, unit="angstrom")
            out.add_design_metric(namespace, "chain_pair_gpde_mean", mean_gpde, unit="angstrom")
    elif gpde is not None:
        out.add_core("complex_ipde", gpde)

    # chain_pair_iptm summary
    cp_iptm = cm.get("chain_pair_iptm")
    if cp_iptm is not None:
        role_iptm = _off_diagonal_role_matrix_values(cp_iptm, chain_ids, binder_chains, target_chains)
        iptm_vals = role_iptm or _off_diagonal_matrix_values(cp_iptm)
        if iptm_vals:
            out.add_design_metric(namespace, "chain_pair_iptm_max", round(max(iptm_vals), 4))
            out.add_design_metric(namespace, "chain_pair_iptm_mean", round(sum(iptm_vals) / len(iptm_vals), 4))

    # RMSDs if present (Protenix validation/refolding)
    rmsd_overall = _latest_float(cm, "protenix_overall_rmsd", "rmsd_overall")
    rmsd_binder = _latest_float(cm, "protenix_binder_rmsd", "rmsd_binder")
    rmsd_target = _latest_float(cm, "protenix_target_rmsd", "rmsd_target")
    out.add_core("rmsd_overall", rmsd_overall)
    out.add_core("rmsd_binder", rmsd_binder)
    out.add_core("rmsd_target", rmsd_target)
    out.add_design_metric(namespace, "rmsd_overall", rmsd_overall, unit="angstrom")
    out.add_design_metric(namespace, "rmsd_binder", rmsd_binder, unit="angstrom")
    out.add_design_metric(namespace, "rmsd_target", rmsd_target, unit="angstrom")

    # Optional pDockQ / LIS / ipSAE if present in confidence_metrics
    for col_name, keys in (
        ("pdockq", ("pdockq", "pDockQ")),
        ("pdockq2", ("pdockq2", "pDockQ2")),
        ("lis", ("lis", "LIS")),
        ("ipsae", ("ipsae", "iPSAE")),
        ("ipsae_min", ("ipsae_min", "min_ipsae", "min_iPSAE")),
    ):
        val = _latest_float(cm, *keys)
        if val is not None:
            out.add_core(col_name, val)
            out.add_design_metric(namespace, col_name, val)


def _extract_boltz_family(design: Any, job: Any, cm: Mapping[str, Any], out: ExtractionResult, *, namespace: str) -> None:
    binder_chains, target_chains = _design_roles(design)
    chain_ids = cm.get("chain_ids") if isinstance(cm.get("chain_ids"), list) else None

    # Read-only extraction from native core_protein_scientific contract if present
    cps_scalars, pv = _extract_core_protein_scientific_scalars(cm)
    if pv:
        out.producer_version = pv
    flat_cm: Dict[str, Any] = dict(cm)
    for k, (val, unit, item_pv) in cps_scalars.items():
        flat_cm.setdefault(k, val)
        out.add_design_metric(namespace, k, val, unit=unit, producer_version=item_pv)

    # Also load design.json_path when confidence_metrics has no top-level Boltz scalars
    if not any(k in flat_cm for k in ("complex_plddt", "complex_ipae", "complex_ipde", "ptm", "iptm", "gpde")):
        json_payload = _load_json_file(_resolve_path(_attr(design, "json_path")))
        if json_payload:
            for k, v in json_payload.items():
                flat_cm.setdefault(k, v)

    plddt = _normalize_plddt_percent(
        flat_cm.get("complex_plddt")
        if flat_cm.get("complex_plddt") is not None
        else flat_cm.get("plddt")
    )
    if plddt is None:
        plddt = _normalize_plddt_percent(_attr(design, "plddt_overall"))
    out.add_core("plddt_overall", plddt)
    out.add_design_metric(namespace, "plddt_overall", plddt, unit="percent")

    conf_score = _latest_float(flat_cm, "confidence_score", "conf_score", "ranking_score")
    ranking_score = _latest_float(flat_cm, "ranking_score", "confidence_score")
    ptm = _latest_float(flat_cm, "ptm")
    iptm = _latest_float(flat_cm, "iptm")
    protein_iptm = _latest_float(flat_cm, "protein_iptm")
    ligand_iptm = _latest_float(flat_cm, "ligand_iptm")
    complex_iplddt = _latest_float(flat_cm, "complex_iplddt")
    complex_ipde = _latest_float(flat_cm, "complex_ipde", "complex_pde", "gpde")
    gpde = _latest_float(flat_cm, "gpde", "complex_pde", "complex_ipde")
    pae_overall = _latest_float(flat_cm, "complex_pae", "complex_pae_unweighted", "pae_overall")
    pae_interaction = _latest_float(
        flat_cm,
        "complex_ipae",
        "complex_ipae_unweighted",
        "pae_interaction",
        "interface_pae",
        "i_pae",
    )
    if pae_interaction is None:
        for mat_key in ("pair_chains_pae", "pair_chains_pae_unweighted", "chain_pair_pae_min"):
            mat = flat_cm.get(mat_key)
            if mat is not None:
                role_vals = _off_diagonal_role_matrix_values(mat, chain_ids, binder_chains, target_chains)
                off_vals = role_vals or _off_diagonal_matrix_values(mat)
                if off_vals:
                    pae_interaction = round(min(off_vals), 4)
                    out.add_design_metric(namespace, f"{mat_key}_min", pae_interaction, unit="angstrom")
                    out.add_design_metric(namespace, f"{mat_key}_mean", round(sum(off_vals) / len(off_vals), 4), unit="angstrom")
                    break

    # OpenDDE chain_pair_gpde off-diagonal fallback for complex_ipde
    cp_gpde = flat_cm.get("chain_pair_gpde")
    if cp_gpde is not None:
        role_gpde = _off_diagonal_role_matrix_values(cp_gpde, chain_ids, binder_chains, target_chains)
        gpde_vals = role_gpde or _off_diagonal_matrix_values(cp_gpde)
        if gpde_vals:
            min_gpde = round(min(gpde_vals), 4)
            mean_gpde = round(sum(gpde_vals) / len(gpde_vals), 4)
            if complex_ipde is None:
                complex_ipde = min_gpde
            out.add_design_metric(namespace, "chain_pair_gpde_min", min_gpde, unit="angstrom")
            out.add_design_metric(namespace, "chain_pair_gpde_mean", mean_gpde, unit="angstrom")

    pdockq = _latest_float(flat_cm, "pdockq", "pDockQ", "boltz2_pdockq")
    pdockq2 = _latest_float(flat_cm, "pdockq2", "pDockQ2", "boltz2_pdockq2")
    lis = _latest_float(flat_cm, "lis", "LIS", "boltz2_lis")
    ipsae = _latest_float(flat_cm, "ipsae", "iPSAE", "boltz2_ipsae")
    ipsae_min = _latest_float(flat_cm, "ipsae_min", "min_ipsae", "min_iPSAE", "boltz2_min_ipsae")
    affinity_score = _latest_float(flat_cm, "affinity_pred_value", "affinity_score")
    binder_probability = _latest_float(flat_cm, "affinity_probability_binary", "binder_probability")
    disorder = _latest_float(flat_cm, "disorder", "fraction_disordered")
    num_recycles = _safe_int(flat_cm.get("num_recycles"))
    has_clash = _safe_bool(flat_cm.get("has_clash"))

    out.add_core("conf_score", conf_score)
    out.add_core("ranking_score", ranking_score)
    out.add_core("ptm", ptm)
    out.add_core("iptm", iptm)
    out.add_core("protein_iptm", protein_iptm)
    out.add_core("ligand_iptm", ligand_iptm)
    out.add_core("complex_iplddt", complex_iplddt)
    out.add_core("complex_ipde", complex_ipde)
    out.add_core("pae_overall", pae_overall)
    out.add_core("pae_interaction", pae_interaction)
    out.add_core("pdockq", pdockq)
    out.add_core("pdockq2", pdockq2)
    out.add_core("lis", lis)
    out.add_core("ipsae", ipsae)
    out.add_core("ipsae_min", ipsae_min)
    out.add_core("affinity_score", affinity_score)
    out.add_core("binder_probability", binder_probability)
    out.add_core("disorder", disorder)
    out.add_core("num_recycles", num_recycles)
    out.add_core("has_clash", has_clash)

    for key, val, unit in (
        ("conf_score", conf_score, None),
        ("ranking_score", ranking_score, None),
        ("ptm", ptm, None),
        ("iptm", iptm, None),
        ("protein_iptm", protein_iptm, None),
        ("ligand_iptm", ligand_iptm, None),
        ("complex_iplddt", complex_iplddt, None),
        ("complex_ipde", complex_ipde, "angstrom"),
        ("gpde", gpde, "angstrom"),
        ("pae_overall", pae_overall, "angstrom"),
        ("pae_interaction", pae_interaction, "angstrom"),
        ("pdockq", pdockq, None),
        ("pdockq2", pdockq2, None),
        ("lis", lis, None),
        ("ipsae", ipsae, None),
        ("ipsae_min", ipsae_min, None),
        ("affinity_score", affinity_score, "log_ic50"),
        ("binder_probability", binder_probability, None),
        ("disorder", disorder, None),
        ("num_recycles", num_recycles, None),
        ("has_clash", has_clash, None),
    ):
        out.add_design_metric(namespace, key, val, unit=unit)

    # Stereochemistry / geometry QC counters (Boltz-2)
    for qc_key in (
        "bonds_checked",
        "bonds_out_of_range",
        "chiral_centers_checked",
        "chiral_centers_flattened",
        "chiral_centers_inverted",
    ):
        val = _safe_float(flat_cm.get(qc_key))
        if val is not None:
            out.add_design_metric(namespace, qc_key, val)


def _extract_boltzgen(design: Any, job: Any, cm: Mapping[str, Any], out: ExtractionResult) -> None:
    cps_scalars, pv = _extract_core_protein_scientific_scalars(cm)
    if pv:
        out.producer_version = pv
    merged: Dict[str, Any] = dict(cm)
    for k, (val, unit, item_pv) in cps_scalars.items():
        merged.setdefault(k, val)
        out.add_design_metric("boltzgen", k, val, unit=unit, producer_version=item_pv)

    out.add_core("plddt_overall", _normalize_plddt_percent(merged.get("plddt") or merged.get("complex_plddt") or merged.get("design_plddt")))
    out.add_core("iptm", _latest_float(merged, "iptm", "design_to_target_iptm", "min_design_to_target_iptm"))
    out.add_core("ptm", _latest_float(merged, "ptm", "design_ptm"))
    out.add_core("pae_interaction", _latest_float(merged, "pae_interaction", "min_interaction_pae", "interaction_pae"))
    out.add_core("rmsd_overall", _latest_float(merged, "bb_rmsd", "rmsd_overall", "design_rmsd"))
    out.add_core("binder_probability", _latest_float(merged, "affinity_probability", "binder_probability"))
    out.add_core("affinity_score", _latest_float(merged, "affinity_pred_value", "affinity_score"))
    out.add_core("ipsae", _latest_float(merged, "ipsae"))
    out.add_core("pdockq", _latest_float(merged, "pdockq", "pDockQ"))
    out.add_core("lis", _latest_float(merged, "lis", "LIS"))
    out.add_core("buried_sasa", _latest_float(merged, "delta_sasa_refolded", "buried_sasa", "dsasa"))
    out.add_core("interface_ddg", _latest_float(merged, "interface_ddg", "dg"))
    out.add_core("ranking_score", _latest_float(merged, "ranking_score", "final_rank_score"))

    for k, v in merged.items():
        if k.startswith("core_protein_") or isinstance(v, (dict, list)):
            continue
        out.add_design_metric("boltzgen", k, v)


def _extract_chai(design: Any, job: Any, cm: Mapping[str, Any], out: ExtractionResult) -> None:
    agg = _latest_float(cm, "aggregate_score", "ranking_score", "conf_score")
    ptm = _latest_float(cm, "ptm")
    iptm = _latest_float(cm, "iptm")
    plddt = _normalize_plddt_percent(cm.get("plddt") or cm.get("mean_plddt") or cm.get("plddt_overall"))
    pae_interaction = _latest_float(cm, "pae_interaction", "interface_pae", "complex_ipae")
    if pae_interaction is None:
        for mat_key in ("per_chain_pair_pae", "chain_pair_pae_min", "pair_chains_pae"):
            off = _off_diagonal_matrix_values(cm.get(mat_key))
            if off:
                pae_interaction = round(min(off), 4)
                break
    has_clash = _safe_bool(cm.get("has_inter_chain_clashes") if "has_inter_chain_clashes" in cm else cm.get("has_clash"))
    pdockq = _latest_float(cm, "pdockq", "pDockQ")
    lis = _latest_float(cm, "lis", "LIS")
    complex_ipde = _latest_float(cm, "complex_ipde", "gpde")

    out.add_core("conf_score", agg)
    out.add_core("ranking_score", agg)
    out.add_core("ptm", ptm)
    out.add_core("iptm", iptm)
    out.add_core("plddt_overall", plddt)
    out.add_core("pae_interaction", pae_interaction)
    out.add_core("has_clash", has_clash)
    out.add_core("pdockq", pdockq)
    out.add_core("lis", lis)
    out.add_core("complex_ipde", complex_ipde)

    for k, v, unit in (
        ("aggregate_score", agg, None),
        ("ptm", ptm, None),
        ("iptm", iptm, None),
        ("plddt_overall", plddt, "percent"),
        ("pae_interaction", pae_interaction, "angstrom"),
        ("has_inter_chain_clashes", has_clash, None),
        ("pdockq", pdockq, None),
        ("lis", lis, None),
        ("complex_ipde", complex_ipde, "angstrom"),
    ):
        out.add_design_metric("chai", k, v, unit=unit)


def _extract_esmfold2(design: Any, job: Any, cm: Mapping[str, Any], out: ExtractionResult) -> None:
    cps_scalars, pv = _extract_core_protein_scientific_scalars(cm)
    if pv:
        out.producer_version = pv
    merged: Dict[str, Any] = dict(cm)
    for k, (val, unit, item_pv) in cps_scalars.items():
        merged.setdefault(k, val)
        out.add_design_metric("esmfold2", k, val, unit=unit, producer_version=item_pv)
    nested = cm.get("esmfold2")
    if isinstance(nested, Mapping):
        for k, v in nested.items():
            if not isinstance(v, (dict, list)):
                merged.setdefault(k, v)
                out.add_design_metric("esmfold2", k, v)
    plddt = _normalize_plddt_percent(merged.get("plddt") or merged.get("mean_plddt") or _attr(design, "plddt_overall"))
    ptm = _latest_float(merged, "ptm")
    iptm = _latest_float(merged, "iptm")
    pae_overall = _latest_float(merged, "pae_overall", "mean_pae")
    pae_interaction = _latest_float(merged, "pae_interaction", "interface_pae")
    out.add_core("plddt_overall", plddt)
    out.add_core("ptm", ptm)
    out.add_core("iptm", iptm)
    out.add_core("pae_overall", pae_overall)
    out.add_core("pae_interaction", pae_interaction)
    out.add_design_metric("esmfold2", "plddt_overall", plddt, unit="percent")
    out.add_design_metric("esmfold2", "ptm", ptm)
    out.add_design_metric("esmfold2", "iptm", iptm)
    out.add_design_metric("esmfold2", "pae_overall", pae_overall, unit="angstrom")
    out.add_design_metric("esmfold2", "pae_interaction", pae_interaction, unit="angstrom")


def _find_bindcraft2_csv_row(design: Any, job: Any) -> Optional[Dict[str, str]]:
    design_name = str(_attr(design, "name") or "").strip()
    prov = _attr(design, "provenance")
    candidate_names: List[str] = [design_name] if design_name else []
    if isinstance(prov, Mapping):
        for key in ("retained_design", "scored_design", "trajectory_design"):
            val = str(prov.get(key) or "").strip()
            if val and val not in candidate_names:
                candidate_names.append(val)
    if not candidate_names:
        return None
    roots: List[Path] = []
    out_dir = _resolve_path(_attr(job, "output_dir"))
    if out_dir is not None and out_dir.is_dir():
        roots.append(out_dir)
    pdb_path = _resolve_path(_attr(design, "pdb_path"))
    if pdb_path is not None:
        for parent in pdb_path.parents[:4]:
            if parent.is_dir() and parent not in roots:
                roots.append(parent)
    rel_csvs = (
        "bindcraft2/campaign/3_Ranked/!_Ranked.csv",
        "native/campaign/3_Ranked/!_Ranked.csv",
        "3_Ranked/!_Ranked.csv",
        "bindcraft2/campaign/2_Refolded/!_Refolded.csv",
        "native/campaign/2_Refolded/!_Refolded.csv",
        "2_Refolded/!_Refolded.csv",
        "bindcraft2/campaign/1_Trajectories/!_Trajectories.csv",
        "native/campaign/1_Trajectories/!_Trajectories.csv",
        "1_Trajectories/!_Trajectories.csv",
    )
    for root in roots:
        for rel in rel_csvs:
            csv_path = root / rel
            if not csv_path.is_file():
                continue
            try:
                with csv_path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                    rows_by_name: Dict[str, Dict[str, str]] = {}
                    for row in csv.DictReader(fh):
                        name_val = str(row.get("design") or "").strip()
                        if name_val in candidate_names:
                            rows_by_name[name_val] = row
                    for cname in candidate_names:
                        if cname in rows_by_name:
                            return rows_by_name[cname]
            except Exception:
                continue
    return None


def _extract_bindcraft2(design: Any, job: Any, cm: Mapping[str, Any], out: ExtractionResult) -> None:
    merged: Dict[str, Any] = {}
    csv_row = _find_bindcraft2_csv_row(design, job)
    if csv_row:
        merged.update(csv_row)
    if isinstance(cm.get("bindcraft2"), Mapping):
        merged.update(cm["bindcraft2"])
    for k, v in cm.items():
        if k != "bindcraft2" and not isinstance(v, (dict, list)):
            merged.setdefault(k, v)

    pv = _safe_text(merged.get("bindcraft_version"), max_len=128)
    if pv:
        out.producer_version = pv

    plddt = _normalize_plddt_percent(merged.get("pLDDT") or merged.get("plddt") or merged.get("plddt_overall"))
    target_plddt = _normalize_plddt_percent(merged.get("Target_pLDDT") or merged.get("plddt_target"))
    unbound_plddt = _normalize_plddt_percent(merged.get("Unbound_Binder_pLDDT"))
    iptm = _latest_float(merged, "i_pTM", "iptm")
    ptm = _latest_float(merged, "pTM", "ptm")
    pae_interaction = _latest_float(merged, "i_pAE", "pae_interaction", "interface_pae")
    ipdae = _latest_float(merged, "i_pDAE", "ipdae")
    ipsae = _latest_float(merged, "i_pSAE", "ipsae", "i_pDAE")
    rmsd_binder = _latest_float(merged, "Binder_RMSD", "rmsd_binder")
    rmsd_target = _latest_float(merged, "Target_RMSD", "rmsd_target")
    rmsd_overall = _latest_float(merged, "rmsd_overall", "Binder_RMSD")
    conf_score = _latest_float(merged, "conf_score", "i_pDAE", "i_pTM")
    ranking_score = _latest_float(merged, "ranking_score", "i_pDAE", "i_pTM")
    buried_sasa = _latest_float(merged, "Interface_BuriedArea", "buried_sasa", "dSASA")
    interface_ddg = _latest_float(merged, "Interface_dG", "dG", "interface_ddg")
    binder_length = _safe_int(merged.get("length") or merged.get("binder_length"))
    bb_clashes = _safe_float(merged.get("Backbone_Clashes"))
    has_clash = (bb_clashes > 0.0) if bb_clashes is not None else _safe_bool(merged.get("has_clash"))

    out.add_core("plddt_overall", plddt)
    out.add_core("plddt_binder", plddt)
    out.add_core("plddt_target", target_plddt)
    out.add_core("iptm", iptm)
    out.add_core("ptm", ptm)
    out.add_core("pae_interaction", pae_interaction)
    out.add_core("ipsae", ipsae)
    out.add_core("rmsd_binder", rmsd_binder)
    out.add_core("rmsd_target", rmsd_target)
    out.add_core("rmsd_overall", rmsd_overall)
    out.add_core("conf_score", conf_score)
    out.add_core("ranking_score", ranking_score)
    out.add_core("buried_sasa", buried_sasa)
    out.add_core("interface_ddg", interface_ddg)
    out.add_core("binder_length", binder_length)
    out.add_core("has_clash", has_clash)

    # Canonical normalized keys + full BindCraft2 numeric columns
    out.add_design_metric("bindcraft2", "plddt_overall", plddt, unit="percent")
    out.add_design_metric("bindcraft2", "plddt_target", target_plddt, unit="percent")
    out.add_design_metric("bindcraft2", "unbound_binder_plddt", unbound_plddt, unit="percent")
    out.add_design_metric("bindcraft2", "iptm", iptm)
    out.add_design_metric("bindcraft2", "ptm", ptm)
    out.add_design_metric("bindcraft2", "pae_interaction", pae_interaction)
    out.add_design_metric("bindcraft2", "i_pdae", ipdae)
    out.add_design_metric("bindcraft2", "ipsae", ipsae)
    out.add_design_metric("bindcraft2", "rmsd_binder", rmsd_binder, unit="angstrom")
    out.add_design_metric("bindcraft2", "rmsd_target", rmsd_target, unit="angstrom")
    out.add_design_metric("bindcraft2", "buried_sasa", buried_sasa, unit="angstrom^2")
    out.add_design_metric("bindcraft2", "interface_ddg", interface_ddg, unit="kcal/mol")

    skip_cols = {
        "design", "Binder_Sequence", "Interface_Binder_Residues", "Interface_Target_Residues",
        "bms_attempt_sha256", "bms_scored_design", "bms_trajectory_design", "Timing", "hash",
        "bindcraft_version",
    }
    for col_key, raw_val in merged.items():
        if col_key in skip_cols or raw_val in (None, ""):
            continue
        norm_key = str(col_key).strip().lower()
        num = _safe_float(raw_val)
        if num is not None:
            out.add_design_metric("bindcraft2", norm_key, num)
        elif col_key in {"outcome", "failed_filters", "settings_core", "settings_modality"}:
            out.add_design_metric("bindcraft2", norm_key, str(raw_val).strip())


def _extract_bindcraft_v1(design: Any, job: Any, cm: Mapping[str, Any], out: ExtractionResult) -> None:
    merged: Dict[str, Any] = dict(cm)
    json_payload = _load_json_file(_resolve_path(_attr(design, "json_path")))
    if json_payload:
        for k, v in json_payload.items():
            merged.setdefault(k, v)
    plddt = _normalize_plddt_percent(
        merged.get("Average_pLDDT") or merged.get("plddt_overall") or merged.get("pLDDT") or _attr(design, "plddt_overall")
    )
    iptm = _latest_float(merged, "Average_i_pTM", "i_pTM", "iptm")
    ptm = _latest_float(merged, "Average_pTM", "pTM", "ptm")
    pae_interaction = _latest_float(merged, "Average_i_pAE", "i_pAE", "pae_interaction")
    interface_ddg = _latest_float(merged, "Average_dG", "dG", "interface_ddg")
    buried_sasa = _latest_float(merged, "Average_dSASA", "dSASA", "buried_sasa")
    rmsd_binder = _latest_float(merged, "Average_Binder_RMSD", "Binder_RMSD", "rmsd_binder")
    rmsd_target = _latest_float(merged, "Average_Target_RMSD", "Target_RMSD", "rmsd_target")
    mpnn_score = _latest_float(merged, "MPNN_score", "mpnn_score")

    out.add_core("plddt_overall", plddt)
    out.add_core("iptm", iptm)
    out.add_core("ptm", ptm)
    out.add_core("pae_interaction", pae_interaction)
    out.add_core("interface_ddg", interface_ddg)
    out.add_core("buried_sasa", buried_sasa)
    out.add_core("rmsd_binder", rmsd_binder)
    out.add_core("rmsd_target", rmsd_target)
    out.add_core("rmsd_overall", rmsd_binder)
    out.add_core("mpnn_score", mpnn_score)

    for k, v in merged.items():
        if isinstance(v, (dict, list)):
            continue
        num = _safe_float(v)
        if num is not None:
            out.add_design_metric("bindcraft", str(k).strip().lower(), num)
    if plddt is not None:
        out.add_design_metric("bindcraft", "plddt_overall", plddt, unit="percent")


def _find_ppiflow_sample_csv_row(design: Any, job: Any) -> Optional[Dict[str, str]]:
    json_payload = _load_json_file(_resolve_path(_attr(design, "json_path")))
    native_name = str((json_payload or {}).get("native_path") or "").strip()
    pdb_path = _resolve_path(_attr(design, "pdb_path"))
    pdb_name = pdb_path.name if pdb_path is not None else ""
    candidates = [c for c in (native_name, pdb_name, str(_attr(design, "name") or "").strip()) if c]
    if not candidates:
        return None
    roots: List[Path] = []
    out_dir = _resolve_path(_attr(job, "output_dir"))
    if out_dir is not None and out_dir.is_dir():
        roots.append(out_dir)
    if pdb_path is not None:
        for parent in pdb_path.parents[:4]:
            if parent.is_dir() and parent not in roots:
                roots.append(parent)
    for root in roots:
        for rel in ("ppiflow_generation/sample_metrics.csv", "sample_metrics.csv"):
            csv_path = root / rel
            if not csv_path.is_file():
                continue
            try:
                with csv_path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                    for row in csv.DictReader(fh):
                        row_name = str(row.get("pdb_name") or row.get("design") or "").strip()
                        if row_name in candidates:
                            return row
            except Exception:
                continue
    return None


def _extract_ppiflow(design: Any, job: Any, cm: Mapping[str, Any], out: ExtractionResult) -> None:
    prov = _attr(design, "provenance")
    prov_ppiflow = prov.get("ppiflow") if isinstance(prov, Mapping) and isinstance(prov.get("ppiflow"), Mapping) else {}
    score_block: Dict[str, Any] = {}
    for key in ("maturation_score", "partial_flow_score", "score"):
        sub = prov_ppiflow.get(key)
        if isinstance(sub, Mapping):
            score_block.update(sub)
    if isinstance(cm.get("ppiflow"), Mapping):
        for k, v in cm["ppiflow"].items():
            score_block.setdefault(k, v)
    json_payload = _load_json_file(_resolve_path(_attr(design, "json_path")))
    if json_payload:
        for k, v in json_payload.items():
            if not isinstance(v, (dict, list)):
                score_block.setdefault(k, v)
    csv_row = _find_ppiflow_sample_csv_row(design, job)
    if csv_row:
        for k, v in csv_row.items():
            score_block.setdefault(k, v)

    # Core scalars
    plddt = _normalize_plddt_percent(
        _attr(design, "plddt_overall")
        or score_block.get("plddt_overall")
        or score_block.get("plddt")
        or cm.get("plddt")
    )
    iptm = _latest_float(score_block, "iptm", "validator_iptm") or _latest_float(cm, "iptm", "validator_iptm") or _safe_float(_attr(design, "iptm"))
    ptm = _latest_float(score_block, "ptm") or _latest_float(cm, "ptm") or _safe_float(_attr(design, "ptm"))
    pae_interaction = (
        _latest_float(score_block, "pae_interaction", "i_pae", "interface_pae")
        or _latest_float(cm, "pae_interaction", "i_pae", "complex_ipae")
        or _safe_float(_attr(design, "pae_interaction"))
    )
    ipsae = _latest_float(score_block, "ipsae") or _latest_float(cm, "ipsae") or _safe_float(_attr(design, "ipsae"))
    rmsd_overall = (
        _safe_float(_attr(design, "rmsd_overall"))
        or _safe_float(_attr(design, "maturation_rmsd"))
        or _latest_float(score_block, "rmsd_backbone", "rmsd_overall", "maturation_rmsd")
    )
    conf_score = _latest_float(score_block, "conf_score", "confidence_score") or _safe_float(_attr(design, "conf_score"))
    rog = _safe_float(_attr(design, "rog")) or _latest_float(score_block, "radius_of_gyration", "rog")
    seq_len = _safe_int(score_block.get("seq_length") or _attr(design, "binder_length"))
    has_clash = _safe_bool(score_block.get("has_clash"))

    # Interface energies & maturation deltas
    mat_iface = _safe_float(_attr(design, "maturation_interface_score"))
    if mat_iface is None:
        mat_iface = _latest_float(score_block, "interface_score_matured", "maturation_interface_score")
    mat_delta = _safe_float(_attr(design, "maturation_delta_interface"))
    if mat_delta is None:
        mat_delta = _latest_float(score_block, "delta_interface_score", "maturation_delta_interface")
    mat_rmsd = _safe_float(_attr(design, "maturation_rmsd")) or _latest_float(score_block, "rmsd_backbone", "maturation_rmsd")
    mat_sel_delta = _safe_float(_attr(design, "maturation_selected_delta_interface")) or _latest_float(score_block, "selected_delta_interface_score")
    mat_sel_iface = _safe_float(_attr(design, "maturation_selected_interface_score")) or _latest_float(score_block, "selected_interface_score_matured")
    mat_sel_rmsd = _safe_float(_attr(design, "maturation_selected_rmsd")) or _latest_float(score_block, "selected_rmsd_backbone")
    mat_nonsel_rmsd = _safe_float(_attr(design, "maturation_nonselected_rmsd")) or _latest_float(score_block, "nonselected_rmsd_backbone")
    obj_score = _safe_float(_attr(design, "ppiflow_objective_score")) or _latest_float(score_block, "objective_score")
    rosetta_score = _latest_float(score_block, "rosetta_interface_score", "rosetta_interface_dg") or _latest_float(cm, "rosetta_interface_score", "rosetta_interface_dg")
    rosetta_dsasa = _latest_float(score_block, "rosetta_interface_dsasa", "dsasa", "buried_sasa") or _latest_float(cm, "rosetta_interface_dsasa")
    rosetta_packstat = _latest_float(score_block, "rosetta_interface_packstat") or _latest_float(cm, "rosetta_interface_packstat")
    rosetta_sc = _latest_float(score_block, "rosetta_interface_shape_complementarity") or _latest_float(cm, "rosetta_interface_shape_complementarity")
    rosetta_hbonds = _safe_int(score_block.get("rosetta_interface_hbond_count") or cm.get("rosetta_interface_hbond_count"))

    paper_rank: Optional[float] = None
    if iptm is not None and rosetta_score is not None:
        paper_rank = round(100.0 * iptm - rosetta_score, 6)

    out.add_core("plddt_overall", plddt)
    out.add_core("iptm", iptm)
    out.add_core("ptm", ptm)
    out.add_core("pae_interaction", pae_interaction)
    out.add_core("ipsae", ipsae)
    out.add_core("rmsd_overall", rmsd_overall)
    out.add_core("conf_score", conf_score)
    out.add_core("ranking_score", paper_rank if paper_rank is not None else conf_score)
    out.add_core("rog", rog)
    out.add_core("binder_length", seq_len)
    out.add_core("has_clash", has_clash)
    out.add_core("buried_sasa", rosetta_dsasa)
    out.add_core("interface_ddg", rosetta_score if rosetta_score is not None else mat_iface)
    out.add_core("maturation_interface_score", mat_iface)
    out.add_core("maturation_delta_interface", mat_delta)
    out.add_core("maturation_rmsd", mat_rmsd)
    out.add_core("maturation_selected_delta_interface", mat_sel_delta)
    out.add_core("maturation_selected_interface_score", mat_sel_iface)
    out.add_core("maturation_selected_rmsd", mat_sel_rmsd)
    out.add_core("maturation_nonselected_rmsd", mat_nonsel_rmsd)
    out.add_core("ppiflow_objective_score", obj_score)

    for k, v, unit in (
        ("plddt_overall", plddt, "percent"),
        ("iptm", iptm, None),
        ("ptm", ptm, None),
        ("pae_interaction", pae_interaction, "angstrom"),
        ("ipsae", ipsae, None),
        ("rmsd_overall", rmsd_overall, "angstrom"),
        ("conf_score", conf_score, None),
        ("rog", rog, "angstrom"),
        ("buried_sasa", rosetta_dsasa, "angstrom^2"),
        ("maturation_interface_score", mat_iface, "REU"),
        ("maturation_delta_interface", mat_delta, "REU"),
        ("maturation_rmsd", mat_rmsd, "angstrom"),
        ("maturation_selected_delta_interface", mat_sel_delta, "REU"),
        ("maturation_selected_interface_score", mat_sel_iface, "REU"),
        ("maturation_selected_rmsd", mat_sel_rmsd, "angstrom"),
        ("maturation_nonselected_rmsd", mat_nonsel_rmsd, "angstrom"),
        ("objective_score", obj_score, "bms_local_score"),
        ("rosetta_interface_score", rosetta_score, "REU"),
        ("rosetta_interface_dsasa", rosetta_dsasa, "angstrom^2"),
        ("rosetta_interface_packstat", rosetta_packstat, None),
        ("rosetta_interface_shape_complementarity", rosetta_sc, None),
        ("rosetta_interface_hbond_count", rosetta_hbonds, "count"),
        ("paper_rank_score", paper_rank, "composite_score"),
    ):
        out.add_design_metric("ppiflow", k, v, unit=unit)

    # Generation sample_metrics.csv geometry fields
    for csv_key in (
        "non_coil_percent",
        "coil_percent",
        "helix_percent",
        "strand_percent",
        "rog_div_by_len",
        "seq_length",
        "ca_ca_deviation",
        "ca_ca_valid_percent",
        "num_ca_ca_clashes",
        "has_clash",
        "dsasa",
    ):
        if csv_key in score_block:
            out.add_design_metric("ppiflow", csv_key, score_block[csv_key])

    # Primary loop & per-loop maturation metrics
    for attr_name in (
        "ppiflow_primary_loop",
        "ppiflow_primary_loop_rmsd",
        "ppiflow_primary_loop_target_contact_delta",
        "ppiflow_primary_loop_target_distance_delta",
        "ppiflow_primary_loop_epitope_contact_delta",
        "ppiflow_primary_loop_epitope_distance_delta",
        "ppiflow_filter_passed",
    ):
        val = _attr(design, attr_name)
        if val is not None:
            out.add_design_metric("ppiflow", attr_name.removeprefix("ppiflow_"), val)

    loop_metrics = _attr(design, "ppiflow_loop_metrics") or score_block.get("loop_metrics")
    if isinstance(loop_metrics, Mapping):
        for fk, fv in _flatten_numeric_dict(loop_metrics, prefix="loop"):
            out.add_design_metric("ppiflow", fk, fv)


def _extract_rfantibody(design: Any, job: Any, cm: Mapping[str, Any], out: ExtractionResult) -> None:
    """Extract RFantibody loop, hotspot, CDR, epitope/target geometry, and developability into namespace='rfantibody'."""
    ns = "rfantibody"
    scalar_attrs = (
        ("rfa_hotspot_covered_count", "count"),
        ("rfa_hotspot_min_distance", "angstrom"),
        ("rfa_hotspot_avg_min_distance", "angstrom"),
        ("rfa_runtime_seconds", "seconds"),
        ("rfa_diffusion_steps", "count"),
        ("rfa_noise_scale_ca", None),
        ("rfa_noise_scale_frame", None),
        ("rfa_guide_scale", None),
        ("rfa_plddt_initial", "percent"),
        ("rfa_plddt_final", "percent"),
        ("rfa_plddt_delta", "percent"),
        ("rfa_plddt_selected", "percent"),
        ("rfa_plddt_nonselected", "percent"),
        ("rfd_rog", "angstrom"),
        ("epitope_contact_count", "count"),
        ("epitope_min_distance", "angstrom"),
        ("epitope_min_atom_distance", "angstrom"),
        ("epitope_centroid_distance", "angstrom"),
        ("target_contact_count", "count"),
        ("target_min_distance", "angstrom"),
        ("target_min_atom_distance", "angstrom"),
        ("target_centroid_distance", "angstrom"),
        ("antibody_residue_count", "count"),
        ("target_residue_count", "count"),
        ("epitope_residue_count", "count"),
        ("passed_screen", None),
        ("binder_length", "residues"),
        ("cdr_h1_length", "residues"),
        ("cdr_h2_length", "residues"),
        ("cdr_h3_length", "residues"),
        ("cdr_l1_length", "residues"),
        ("cdr_l2_length", "residues"),
        ("cdr_l3_length", "residues"),
        ("humanness_score", None),
    )
    for attr_name, unit in scalar_attrs:
        val = _attr(design, attr_name)
        if val is not None:
            out.add_design_metric(ns, attr_name, val, unit=unit)

    for text_attr in ("antibody_type", "cdr_h1", "cdr_h2", "cdr_h3", "cdr_l1", "cdr_l2", "cdr_l3", "detected_antibody_chains", "detected_target_chain"):
        val = _attr(design, text_attr)
        if val is not None:
            out.add_design_metric(ns, text_attr, val)

    rfa_loops = _attr(design, "rfa_loop_metrics")
    if isinstance(rfa_loops, Mapping):
        for fk, fv in _flatten_numeric_dict(rfa_loops, prefix="loop"):
            out.add_design_metric(ns, fk, fv)

    rfa_hotspots = _attr(design, "rfa_hotspot_metrics")
    if isinstance(rfa_hotspots, Mapping):
        for fk, fv in _flatten_numeric_dict(rfa_hotspots, prefix="hotspot"):
            out.add_design_metric(ns, fk, fv)

    dev_flags = _attr(design, "developability_flags")
    if isinstance(dev_flags, Mapping):
        flag_count = 0
        for k, v in dev_flags.items():
            if isinstance(v, bool) and v:
                flag_count += 1
            elif isinstance(v, list):
                flag_count += len(v)
                out.add_design_metric(ns, f"developability.{k}_count", len(v), unit="count")
                continue
            elif isinstance(v, Mapping):
                for fk, fv in _flatten_numeric_dict(v, prefix=f"developability.{k}"):
                    out.add_design_metric(ns, fk, fv)
                continue
            out.add_design_metric(ns, f"developability.{k}", v)
        out.add_design_metric(ns, "developability.flag_count", flag_count, unit="count")
    elif isinstance(dev_flags, list):
        out.add_design_metric(ns, "developability.flag_count", len(dev_flags), unit="count")
        for idx, item in enumerate(dev_flags[:20]):
            if isinstance(item, Mapping):
                name = _safe_text(item.get("flag") or item.get("name") or item.get("code") or f"item_{idx}", max_len=64)
                if name:
                    out.add_design_metric(ns, f"developability.{name}", item.get("value") if item.get("value") is not None else True)
            elif item is not None:
                out.add_design_metric(ns, f"developability.flag_{idx}", str(item))

    # Also capture rfa_plddt_final into plddt_overall if design has none
    if _attr(design, "plddt_overall") is None and _attr(design, "rfa_plddt_final") is not None:
        out.add_core("plddt_overall", _normalize_plddt_percent(_attr(design, "rfa_plddt_final")))


def _extract_fampnn(design: Any, job: Any, cm: Mapping[str, Any], out: ExtractionResult, *, namespace: str = "fampnn") -> None:
    fam = cm.get("fampnn") if isinstance(cm.get("fampnn"), Mapping) else {}
    merged: Dict[str, Any] = dict(fam)
    for key in (
        "fampnn_avg_psce",
        "fampnn_max_residue_psce",
        "fampnn_min_residue_psce",
        "fampnn_mean_sampled_log_prob",
        "fampnn_mutation_score",
        "fampnn_parent_child_delta_score",
        "mpnn_score",
    ):
        if key in cm:
            merged.setdefault(key, cm[key])
    avg_psce = _latest_float(merged, "fampnn_avg_psce", "avg_psce")
    if avg_psce is None:
        avg_psce = _safe_float(_attr(design, "fampnn_psce"))
    max_psce = _latest_float(merged, "fampnn_max_residue_psce", "max_psce")
    min_psce = _latest_float(merged, "fampnn_min_residue_psce", "min_psce")
    mean_log_prob = _latest_float(merged, "fampnn_mean_sampled_log_prob", "mean_sampled_log_prob")
    mut_score = _latest_float(merged, "fampnn_mutation_score", "fampnn_parent_child_delta_score")
    mpnn_score = _latest_float(merged, "mpnn_score", "score") or _safe_float(_attr(design, "mpnn_score"))

    out.add_core("fampnn_psce", avg_psce)
    out.add_core("mpnn_score", mpnn_score)
    out.add_design_metric(namespace, "avg_psce", avg_psce, unit="angstrom")
    out.add_design_metric(namespace, "max_residue_psce", max_psce, unit="angstrom")
    out.add_design_metric(namespace, "min_residue_psce", min_psce, unit="angstrom")
    out.add_design_metric(namespace, "mean_sampled_log_prob", mean_log_prob)
    out.add_design_metric(namespace, "mutation_score", mut_score)
    out.add_design_metric(namespace, "mpnn_score", mpnn_score)

    chain_avg = merged.get("chain_avg_psce")
    if isinstance(chain_avg, Mapping):
        for chain_id, val in chain_avg.items():
            out.add_design_metric(namespace, f"chain.{chain_id}.avg_psce", val, unit="angstrom")


def _extract_caliby(design: Any, job: Any, cm: Mapping[str, Any], out: ExtractionResult) -> None:
    cal = cm.get("caliby") if isinstance(cm.get("caliby"), Mapping) else {}
    merged: Dict[str, Any] = dict(cal)
    json_payload = _load_json_file(_resolve_path(_attr(design, "json_path")))
    if json_payload:
        for k, v in json_payload.items():
            if not isinstance(v, (dict, list)):
                merged.setdefault(k, v)
        if isinstance(json_payload.get("metrics"), Mapping):
            for k, v in json_payload["metrics"].items():
                merged.setdefault(k, v)

    mpnn_score = _latest_float(merged, "caliby_score", "mpnn_score", "score", "nll", "loss")
    perplexity = _latest_float(merged, "perplexity", "ppl")
    seq_recovery = _latest_float(merged, "sequence_recovery", "seq_recovery", "recovery")
    plddt = _normalize_plddt_percent(merged.get("plddt_overall") or merged.get("plddt"))
    iptm = _latest_float(merged, "iptm")
    ptm = _latest_float(merged, "ptm")
    rmsd = _latest_float(merged, "rmsd_overall", "rmsd")
    out.add_core("mpnn_score", mpnn_score)
    out.add_core("plddt_overall", plddt)
    out.add_core("iptm", iptm)
    out.add_core("ptm", ptm)
    out.add_core("rmsd_overall", rmsd)
    out.add_design_metric("caliby_binder", "mpnn_score", mpnn_score)
    out.add_design_metric("caliby_binder", "perplexity", perplexity)
    out.add_design_metric("caliby_binder", "sequence_recovery", seq_recovery)
    out.add_design_metric("caliby_binder", "caliby_model", merged.get("caliby_model"))
    for fk, fv in _flatten_numeric_dict(merged):
        if not fk.startswith(("source_", "artifact_", "review_")):
            out.add_design_metric("caliby_binder", fk, fv)


def _extract_rfd4_proteina_design(design: Any, job: Any, cm: Mapping[str, Any], out: ExtractionResult) -> None:
    merged: Dict[str, Any] = dict(cm)
    out_dir = _resolve_path(_attr(job, "output_dir"))
    design_name = str(_attr(design, "name") or "").strip()
    if out_dir is not None and out_dir.is_dir():
        per_ex = out_dir / "collected/rfd4_proteina/native/inference_metrics/per_example_metrics.csv"
        if per_ex.is_file():
            try:
                with per_ex.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                    for row in csv.DictReader(fh):
                        ex_id = str(row.get("example_id") or "").strip()
                        if ex_id and (ex_id == design_name or ex_id in design_name):
                            for k, v in row.items():
                                merged.setdefault(k, v)
                            break
            except Exception:
                pass
    out.add_core("plddt_overall", _normalize_plddt_percent(merged.get("plddt") or merged.get("refold_plddt") or merged.get("mean_plddt")))
    out.add_core("rmsd_overall", _latest_float(merged, "sc_rmsd", "ca_rmsd", "rmsd_overall", "refold_rmsd"))
    out.add_core("ptm", _latest_float(merged, "ptm", "refold_ptm"))
    out.add_core("iptm", _latest_float(merged, "iptm", "refold_iptm"))
    out.add_core("pae_interaction", _latest_float(merged, "pae_interaction", "refold_pae_interaction"))
    out.add_core("pae_overall", _latest_float(merged, "pae_overall", "refold_pae"))
    out.add_core("ranking_score", _latest_float(merged, "ranking_score", "refold_ranking_score"))
    out.add_core("rog", _latest_float(merged, "radius_of_gyration", "rog"))
    for k, v in merged.items():
        if isinstance(v, (dict, list)) or str(k).startswith(("generation.", "ckpt_", "input_", "designed_structure_")):
            continue
        num = _safe_float(v)
        if num is not None:
            out.add_design_metric("rfd4_proteina", str(k).strip(), num)


def _extract_proteinbase(design: Any, job: Any, cm: Mapping[str, Any], out: ExtractionResult) -> None:
    """LIVE GAP FIX: extract boltz2_pdockq, boltz2_pdockq2, boltz2_lis, boltz2_ipsae, boltz2_min_ipsae + core scalars."""
    plddt = _normalize_plddt_percent(
        cm.get("boltz2_complex_plddt")
        if cm.get("boltz2_complex_plddt") is not None
        else (cm.get("boltz2_plddt") if cm.get("boltz2_plddt") is not None else cm.get("esmfold_plddt"))
    )
    iptm = _latest_float(cm, "boltz2_iptm", "iptm")
    ptm = _latest_float(cm, "boltz2_ptm", "ptm")
    ipsae = _latest_float(cm, "boltz2_ipsae", "ipsae")
    ipsae_min = _latest_float(cm, "boltz2_min_ipsae", "min_iPSAE", "min_ipsae", "ipsae_min")
    pdockq = _latest_float(cm, "boltz2_pdockq", "pDockQ", "pdockq")
    pdockq2 = _latest_float(cm, "boltz2_pdockq2", "pDockQ2", "pdockq2")
    lis = _latest_float(cm, "boltz2_lis", "LIS", "lis")
    complex_iplddt = _latest_float(cm, "boltz2_complex_iplddt", "complex_iplddt")
    complex_ipde = _latest_float(cm, "boltz2_complex_pde", "boltz2_complex_ipde", "complex_ipde")
    pae_interaction = _latest_float(cm, "boltz2_complex_ipae", "boltz2_pae_interaction", "pae_interaction")
    mpnn_score = _latest_float(cm, "redesigned_proteinmpnn_score", "proteinmpnn_score", "mpnn_score")
    esmfold_plddt = _normalize_plddt_percent(cm.get("esmfold_plddt"))

    out.add_core("plddt_overall", plddt)
    out.add_core("iptm", iptm)
    out.add_core("ptm", ptm)
    out.add_core("ipsae", ipsae)
    out.add_core("ipsae_min", ipsae_min)
    out.add_core("pdockq", pdockq)
    out.add_core("pdockq2", pdockq2)
    out.add_core("lis", lis)
    out.add_core("complex_iplddt", complex_iplddt)
    out.add_core("complex_ipde", complex_ipde)
    out.add_core("pae_interaction", pae_interaction)
    out.add_core("mpnn_score", mpnn_score)

    for key, val, unit in (
        ("boltz2_plddt", _normalize_plddt_percent(cm.get("boltz2_plddt")), "percent"),
        ("boltz2_complex_plddt", _normalize_plddt_percent(cm.get("boltz2_complex_plddt")), "percent"),
        ("esmfold_plddt", esmfold_plddt, "percent"),
        ("boltz2_iptm", iptm, None),
        ("boltz2_ptm", ptm, None),
        ("boltz2_ipsae", ipsae, None),
        ("boltz2_min_ipsae", ipsae_min, None),
        ("boltz2_pdockq", pdockq, None),
        ("boltz2_pdockq2", pdockq2, None),
        ("boltz2_lis", lis, None),
        ("boltz2_complex_iplddt", complex_iplddt, None),
        ("boltz2_complex_pde", complex_ipde, "angstrom"),
        ("pae_interaction", pae_interaction, "angstrom"),
        ("proteinmpnn_score", mpnn_score, None),
        ("ipsae", ipsae, None),
        ("ipsae_min", ipsae_min, None),
        ("pdockq", pdockq, None),
        ("pdockq2", pdockq2, None),
        ("lis", lis, None),
    ):
        out.add_design_metric("proteinbase", key, val, unit=unit)

    pb = cm.get("proteinbase")
    if isinstance(pb, Mapping):
        for text_key in ("design_method", "author"):
            if pb.get(text_key):
                out.add_design_metric("proteinbase", text_key, pb.get(text_key))
        length_aa = _safe_int(pb.get("length_aa"))
        if length_aa is not None:
            out.add_core("binder_length", length_aa)
            out.add_design_metric("proteinbase", "length_aa", length_aa, unit="residues")
        raw_evals = pb.get("raw_evaluations")
        if isinstance(raw_evals, list):
            out.add_design_metric("proteinbase", "evaluation_count", len(raw_evals), unit="count")
            for ev in raw_evals:
                if not isinstance(ev, Mapping):
                    continue
                ev_name = _safe_text(ev.get("metric") or ev.get("name") or ev.get("metric_name"), max_len=96)
                ev_val = _safe_float(ev.get("value"))
                if ev_name and ev_val is not None:
                    out.add_design_metric("proteinbase", f"eval.{ev_name}", ev_val)
    for cat_key in ("classification", "design_class"):
        cat_val = _latest_value(cm.get(cat_key))
        if isinstance(cat_val, str) and cat_val.strip():
            out.add_design_metric("proteinbase", cat_key, cat_val.strip())


def _extract_mpnn(design: Any, job: Any, cm: Mapping[str, Any], out: ExtractionResult, *, namespace: str) -> None:
    nested = cm.get(namespace) if isinstance(cm.get(namespace), Mapping) else {}
    merged: Dict[str, Any] = dict(nested)
    for k, v in cm.items():
        if not isinstance(v, (dict, list)):
            merged.setdefault(k, v)
    json_payload = _load_json_file(_resolve_path(_attr(design, "json_path")))
    if json_payload:
        for k, v in json_payload.items():
            if not isinstance(v, (dict, list)):
                merged.setdefault(k, v)
    mpnn_score = _latest_float(merged, "mpnn_score", "score", "overall_confidence", "mean_score") or _safe_float(_attr(design, "mpnn_score"))
    ligand_conf = _latest_float(merged, "ligand_confidence", "ligand_score")
    seq_rec = _latest_float(merged, "seq_recovery", "sequence_recovery", "seq_rec")
    perplexity = _latest_float(merged, "perplexity", "ppl")
    out.add_core("mpnn_score", mpnn_score)
    out.add_design_metric(namespace, "mpnn_score", mpnn_score)
    out.add_design_metric(namespace, "ligand_confidence", ligand_conf)
    out.add_design_metric(namespace, "seq_recovery", seq_rec)
    out.add_design_metric(namespace, "perplexity", perplexity)
    for fk, fv in _flatten_numeric_dict(merged):
        out.add_design_metric(namespace, fk, fv)


def _extract_antifold(design: Any, cm: Mapping[str, Any], out: ExtractionResult) -> None:
    af = cm.get("antifold") if isinstance(cm.get("antifold"), Mapping) else {}
    for fk, fv in _flatten_numeric_dict(af):
        out.add_design_metric("antifold", fk, fv)
    logits_path = _resolve_path(_attr(design, "antifold_logits_path"))
    if logits_path is not None and logits_path.is_file():
        try:
            max_probs: List[float] = []
            entropies: List[float] = []
            with logits_path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                reader = csv.DictReader(fh)
                aa_cols = [c for c in (reader.fieldnames or []) if len(c.strip()) == 1 and c.strip().isalpha()]
                for row in reader:
                    probs = [p for c in aa_cols if (p := _safe_float(row.get(c))) is not None and p > 0.0]
                    if probs:
                        total = sum(probs)
                        norm = [p / total for p in probs] if total > 0 else probs
                        max_probs.append(max(norm))
                        entropies.append(-sum(p * math.log(p) for p in norm if p > 0))
            if max_probs:
                mean_h = sum(entropies) / len(entropies)
                out.add_design_metric("antifold", "residue_count", len(max_probs), unit="residues")
                out.add_design_metric("antifold", "mean_max_probability", round(sum(max_probs) / len(max_probs), 6))
                out.add_design_metric("antifold", "mean_entropy", round(mean_h, 6))
                out.add_design_metric("antifold", "mean_perplexity", round(math.exp(mean_h), 6))
        except Exception:
            pass
    stability = _attr(design, "stability_data")
    if isinstance(stability, Mapping):
        ddg_vals: List[float] = []
        for k, v in stability.items():
            num = _safe_float(v)
            if num is not None:
                ddg_vals.append(num)
            elif isinstance(v, Mapping):
                for inner in v.values():
                    inum = _safe_float(inner)
                    if inum is not None:
                        ddg_vals.append(inum)
        if ddg_vals:
            out.add_design_metric("antifold", "stability_ddg_mean", round(sum(ddg_vals) / len(ddg_vals), 4), unit="kcal/mol")
            out.add_design_metric("antifold", "stability_ddg_min", round(min(ddg_vals), 4), unit="kcal/mol")
            out.add_design_metric("antifold", "stability_ddg_max", round(max(ddg_vals), 4), unit="kcal/mol")
            out.add_design_metric("antifold", "stability_stabilizing_count", sum(1 for v in ddg_vals if v < 0.0), unit="count")


def _extract_frustration_design(design: Any, cm: Mapping[str, Any], out: ExtractionResult, *, namespace: str = "pytorch_frustratometer") -> None:
    high_cnt = _safe_int(_attr(design, "frustration_high_count"))
    min_cnt = _safe_int(_attr(design, "frustration_min_count"))
    pct_high = _safe_float(_attr(design, "frustration_pct_high"))
    if high_cnt is not None:
        out.add_design_metric(namespace, "frustration_high_count", high_cnt, unit="count")
    if min_cnt is not None:
        out.add_design_metric(namespace, "frustration_min_count", min_cnt, unit="count")
    if pct_high is not None:
        out.add_design_metric(namespace, "frustration_pct_high", pct_high, unit="percent")

    fmpnn = cm.get("frustrampnn") if isinstance(cm.get("frustrampnn"), Mapping) else None
    if fmpnn:
        _extract_frustrampnn_payload(fmpnn, out, target="design")


def _extract_frustrampnn_payload(payload: Mapping[str, Any], out: ExtractionResult, *, target: str) -> None:
    ns = "frustrampnn"
    for section in (
        "complete_landscape_counts",
        "complete_landscape_fractions",
        "native_slot_counts",
        "native_slot_fractions",
    ):
        sub = payload.get(section)
        if isinstance(sub, Mapping):
            for k, v in sub.items():
                num = _safe_float(v)
                if num is None:
                    continue
                metric_key = f"{section}.{k}"
                if target == "design":
                    out.add_design_metric(ns, metric_key, num)
                else:
                    out.add_job_metric(ns, metric_key, num)
    native_counts = payload.get("native_slot_counts")
    native_fracs = payload.get("native_slot_fractions")
    if target == "design" and isinstance(native_counts, Mapping):
        out.add_core("frustration_high_count", _safe_int(native_counts.get("high")))
        out.add_core("frustration_min_count", _safe_int(native_counts.get("minimal")))
    if target == "design" and isinstance(native_fracs, Mapping):
        high_frac = _safe_float(native_fracs.get("high"))
        if high_frac is not None:
            out.add_core("frustration_pct_high", round(high_frac * 100.0 if high_frac <= 1.0 else high_frac, 4))
    for k, v in payload.items():
        if isinstance(v, (dict, list)) or k.endswith(("_sha256", "_id")):
            continue
        num = _safe_float(v)
        if num is not None:
            if target == "design":
                out.add_design_metric(ns, str(k), num)
            else:
                out.add_job_metric(ns, str(k), num)


def _summarize_md_replica_json(payload: Mapping[str, Any]) -> Dict[str, float]:
    stats: Dict[str, float] = {}
    for key in (
        "mean_rmsd_angstrom",
        "std_rmsd_angstrom",
        "max_rmsd_angstrom",
        "final_rmsd_angstrom",
        "mean_radius_of_gyration_angstrom",
        "std_radius_of_gyration_angstrom",
        "mean_rmsf_angstrom",
        "max_rmsf_angstrom",
        "mean_sasa_angstrom2",
        "mean_hbonds",
        "mean_potential_energy",
        "mean_temperature_k",
        "total_simulation_ns",
        "frame_count",
    ):
        val = _safe_float(payload.get(key))
        if val is not None:
            stats[key] = val
    # Summary nested block or block_statistics fallback
    summary = payload.get("summary")
    if isinstance(summary, Mapping):
        for k, v in summary.items():
            val = _safe_float(v)
            if val is not None:
                stats.setdefault(str(k), val)
    blocks = payload.get("block_statistics")
    if isinstance(blocks, list) and blocks:
        rmsd_vals = [v for b in blocks if isinstance(b, Mapping) and (v := _safe_float(b.get("mean_rmsd_angstrom"))) is not None]
        rog_vals = [v for b in blocks if isinstance(b, Mapping) and (v := _safe_float(b.get("mean_radius_of_gyration_angstrom"))) is not None]
        frame_cnt = sum(_safe_int(b.get("count")) or 0 for b in blocks if isinstance(b, Mapping))
        if rmsd_vals:
            stats.setdefault("mean_rmsd_angstrom", round(sum(rmsd_vals) / len(rmsd_vals), 4))
            stats.setdefault("max_rmsd_angstrom", round(max(rmsd_vals), 4))
            stats.setdefault("final_rmsd_angstrom", round(rmsd_vals[-1], 4))
        if rog_vals:
            stats.setdefault("mean_radius_of_gyration_angstrom", round(sum(rog_vals) / len(rog_vals), 4))
        if frame_cnt > 0:
            stats.setdefault("frame_count", float(frame_cnt))
    return stats


def _extract_md_design(design: Any, job: Any, cm: Mapping[str, Any], out: ExtractionResult) -> None:
    md_payload = cm.get("molecular_dynamics") if isinstance(cm.get("molecular_dynamics"), Mapping) else cm
    stats = _summarize_md_replica_json(md_payload)
    if not stats:
        json_payload = _load_json_file(_resolve_path(_attr(design, "json_path")))
        if json_payload:
            stats = _summarize_md_replica_json(json_payload)
    for k, v in stats.items():
        out.add_design_metric("molecular_dynamics", k, v)
    if "mean_rmsd_angstrom" in stats:
        out.add_core("rmsd_overall", stats["mean_rmsd_angstrom"])
    if "mean_radius_of_gyration_angstrom" in stats:
        out.add_core("rog", stats["mean_radius_of_gyration_angstrom"])
    if "mean_sasa_angstrom2" in stats:
        out.add_core("buried_sasa", stats["mean_sasa_angstrom2"])


def extract_design_metrics(
    design: Any,
    *,
    job: Any = None,
    model_id: Optional[str] = None,
) -> ExtractionResult:
    """Unified extractor for ANY BMS model design.

    Produces both core Design column scalar updates (compatible with hasattr guards)
    and normalized ``design_metrics`` rows without mutating ``design`` or its
    ``confidence_metrics['core_protein_scientific']`` contract.
    """
    out = ExtractionResult()
    resolved_model = _resolve_model_id(design, job=job, explicit_model_id=model_id)
    raw_cm = _attr(design, "confidence_metrics")
    cm: Mapping[str, Any] = raw_cm if isinstance(raw_cm, Mapping) else {}

    # Dispatch primary model extractor
    if resolved_model in {"protenix", "protenix_v2"}:
        _extract_protenix(design, job, cm, out, namespace="protenix")
    elif resolved_model in {"boltz2", "boltz", "boltz_api"}:
        _extract_boltz_family(design, job, cm, out, namespace="boltz2")
    elif resolved_model == "boltz_cp_experimental":
        _extract_boltz_family(design, job, cm, out, namespace="boltz_cp_experimental")
    elif resolved_model == "opendde":
        _extract_boltz_family(design, job, cm, out, namespace="opendde")
    elif resolved_model == "boltzgen":
        _extract_boltzgen(design, job, cm, out)
    elif resolved_model in {"chai", "chai1"}:
        _extract_chai(design, job, cm, out)
    elif resolved_model == "esmfold2":
        _extract_esmfold2(design, job, cm, out)
    elif resolved_model == "bindcraft":
        _extract_bindcraft_v1(design, job, cm, out)
    elif resolved_model == "bindcraft2":
        _extract_bindcraft2(design, job, cm, out)
    elif resolved_model == "ppiflow":
        _extract_ppiflow(design, job, cm, out)
    elif resolved_model in {"template_antibody_denovo", "antibody_child", "rfantibody_child"}:
        _extract_rfantibody(design, job, cm, out)
        # Multi-stage antibody pipelines often embed Protenix/Boltz2 validation, PPIFlow maturation, or FA-MPNN.
        if any(k in cm for k in ("chain_pair_pae_min", "chain_pair_gpde", "gpde", "ranking_score", "fraction_disordered", "mean_plddt")):
            _extract_protenix(design, job, cm, out, namespace="protenix")
        elif any(k in cm for k in ("complex_ipae", "complex_ipde", "complex_plddt", "confidence_score")):
            _extract_boltz_family(design, job, cm, out, namespace="boltz2")
    elif resolved_model in {"fampnn", "fampnn_child"}:
        _extract_fampnn(design, job, cm, out, namespace=resolved_model)
    elif resolved_model in {"caliby_binder", "caliby_experimental"}:
        _extract_caliby(design, job, cm, out)
    elif resolved_model == "rfd4_proteina":
        _extract_rfd4_proteina_design(design, job, cm, out)
    elif resolved_model == "proteinbase":
        _extract_proteinbase(design, job, cm, out)
    elif resolved_model in {"proteinmpnn", "ligandmpnn", "protonpottsmpnn"}:
        _extract_mpnn(design, job, cm, out, namespace=resolved_model)
    elif resolved_model in {"molecular_dynamics", "md"}:
        _extract_md_design(design, job, cm, out)
    elif resolved_model == "pytorch_frustratometer":
        _extract_frustration_design(design, cm, out, namespace="pytorch_frustratometer")
    elif resolved_model == "frustrampnn":
        _extract_frustration_design(design, cm, out, namespace="frustrampnn")
        if "complete_landscape_counts" in cm or "native_slot_counts" in cm:
            _extract_frustrampnn_payload(cm, out, target="design")
    else:
        # Generic fallback: attempt Protenix/Boltz2-style extraction if confidence keys exist
        if "chain_pair_pae_min" in cm or "fraction_disordered" in cm:
            _extract_protenix(design, job, cm, out, namespace=resolved_model)
        elif any(k in cm for k in ("complex_ipae", "complex_ipde", "ptm", "iptm", "plddt")):
            _extract_boltz_family(design, job, cm, out, namespace=resolved_model)

    # Cross-cutting secondary extractors for multi-stage or annotated designs
    if resolved_model not in {"template_antibody_denovo", "antibody_child", "rfantibody_child"}:
        if any(_attr(design, a) is not None for a in ("rfa_loop_metrics", "rfa_hotspot_metrics", "developability_flags", "cdr_h3")):
            _extract_rfantibody(design, job, cm, out)

    if resolved_model != "ppiflow":
        if any(_attr(design, a) is not None for a in ("maturation_interface_score", "maturation_delta_interface", "ppiflow_objective_score")):
            _extract_ppiflow(design, job, cm, out)

    if resolved_model not in {"fampnn", "fampnn_child"}:
        if isinstance(cm.get("fampnn"), Mapping) or _attr(design, "fampnn_psce") is not None:
            _extract_fampnn(design, job, cm, out, namespace="fampnn")

    if _attr(design, "antifold_logits_path") is not None or _attr(design, "stability_data") is not None or isinstance(cm.get("antifold"), Mapping):
        _extract_antifold(design, cm, out)

    if resolved_model not in {"pytorch_frustratometer", "frustrampnn"}:
        if any(_attr(design, a) is not None for a in ("frustration_high_count", "frustration_min_count", "frustration_pct_high")) or isinstance(cm.get("frustrampnn"), Mapping):
            _extract_frustration_design(design, cm, out)

    # Mirror existing or newly extracted ipSAE values into core + ipsae_interface namespace
    ipsae_val = _safe_float(_attr(design, "ipsae"))
    if ipsae_val is None:
        ipsae_val = _safe_float(out.core_scalars.get("ipsae"))
    b2t = _safe_float(_attr(design, "ipsae_binder_to_target"))
    if b2t is None:
        b2t = _safe_float(out.core_scalars.get("ipsae_binder_to_target"))
    t2b = _safe_float(_attr(design, "ipsae_target_to_binder"))
    if t2b is None:
        t2b = _safe_float(out.core_scalars.get("ipsae_target_to_binder"))
    ipsae_min_val = _safe_float(_attr(design, "ipsae_min"))
    if ipsae_min_val is None:
        ipsae_min_val = _safe_float(out.core_scalars.get("ipsae_min"))
    if ipsae_min_val is None and b2t is not None and t2b is not None:
        ipsae_min_val = min(b2t, t2b)
    if ipsae_min_val is not None:
        out.add_core("ipsae_min", ipsae_min_val)
    if ipsae_val is not None:
        out.add_design_metric("ipsae_interface", "ipsae", ipsae_val)
        if b2t is not None:
            out.add_design_metric("ipsae_interface", "ipsae_binder_to_target", b2t)
        if t2b is not None:
            out.add_design_metric("ipsae_interface", "ipsae_target_to_binder", t2b)
        if ipsae_min_val is not None:
            out.add_design_metric("ipsae_interface", "ipsae_min", ipsae_min_val)

    return out


# ─────────────────────────────────────────────────────────────────────────────
# Job-Level Model Extractors (covers 0-design jobs like MD, FrustraMPNN, RFD4, Frustratometer, BC2)
# ─────────────────────────────────────────────────────────────────────────────


def _parse_frustratometer_table(path: Path) -> Optional[Dict[str, float]]:
    """Parse whitespace-delimited PyTorch Frustratometer output tables (*_mutational, *_singleresidue)."""
    if not path.is_file():
        return None
    try:
        lines = [line.strip() for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
        if len(lines) < 2:
            return None
        headers = lines[0].split()
        idx_col = None
        state_col = None
        for i, h in enumerate(headers):
            hl = h.lower()
            if hl in {"frstindex", "frustrationindex", "frustration_index"}:
                idx_col = i
            elif hl in {"frststate", "frustrationstate", "frustration_state"}:
                state_col = i
        scores: List[float] = []
        high = 0
        minimal = 0
        neutral = 0
        for line in lines[1:]:
            cols = line.split()
            if idx_col is not None and idx_col < len(cols):
                val = _safe_float(cols[idx_col])
                if val is not None:
                    scores.append(val)
                    if state_col is None:
                        if val <= -1.0:
                            high += 1
                        elif val >= 0.78:
                            minimal += 1
                        else:
                            neutral += 1
            if state_col is not None and state_col < len(cols):
                st = cols[state_col].lower()
                if "high" in st:
                    high += 1
                elif "min" in st:
                    minimal += 1
                else:
                    neutral += 1
        total = high + minimal + neutral
        if total == 0 and not scores:
            return None
        stats: Dict[str, float] = {
            "total_count": float(total or len(scores)),
            "high_count": float(high),
            "minimal_count": float(minimal),
            "neutral_count": float(neutral),
        }
        if total > 0:
            stats["pct_high"] = round(100.0 * high / total, 4)
            stats["pct_minimal"] = round(100.0 * minimal / total, 4)
        if scores:
            stats["mean_frustration_index"] = round(sum(scores) / len(scores), 4)
            stats["min_frustration_index"] = round(min(scores), 4)
            stats["max_frustration_index"] = round(max(scores), 4)
        return stats
    except Exception:
        return None


def extract_job_metrics(job: Any, *, designs: Optional[Sequence[Any]] = None) -> ExtractionResult:
    """Extract job-level metrics from job provenance, output artifacts on disk, and optional designs."""
    out = ExtractionResult()
    job_id = str(_attr(job, "id") or "").strip()
    model_id = str(_attr(job, "model_id") or "unknown").strip().lower()
    prov = _attr(job, "provenance")
    prov_map: Mapping[str, Any] = prov if isinstance(prov, Mapping) else {}
    out_dir = _resolve_path(_attr(job, "output_dir"))

    # BindCraft2 job-level campaign stats & summary.csv
    if model_id == "bindcraft2":
        pub = prov_map.get("bindcraft2_native_publication")
        if isinstance(pub, Mapping) and isinstance(pub.get("arms"), list):
            totals: Dict[str, float] = {}
            for arm in pub["arms"]:
                if not isinstance(arm, Mapping):
                    continue
                for k in (
                    "claimed_attempts",
                    "emitted_trajectories",
                    "verified_attempts",
                    "scored_draws",
                    "passing_draws",
                    "rejected_draws",
                    "retained_sequences",
                    "qualified_documents",
                ):
                    v = _safe_float(arm.get(k))
                    if v is not None:
                        totals[k] = totals.get(k, 0.0) + v
            for k, v in totals.items():
                out.add_job_metric("bindcraft2", k, v, job_id=job_id)
        if out_dir is not None and out_dir.is_dir():
            for rel in ("bindcraft2/campaign/summary.csv", "native/campaign/summary.csv", "summary.csv"):
                summary_csv = out_dir / rel
                if not summary_csv.is_file():
                    continue
                try:
                    with summary_csv.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                        for row in csv.DictReader(fh):
                            scope = str(row.get("scope") or "campaign").strip()
                            metric = str(row.get("metric") or "").strip()
                            if not metric:
                                continue
                            mean_v = _safe_float(row.get("mean"))
                            summary_obj = {
                                k: _safe_float(row.get(k))
                                for k in ("samples", "mean", "std", "min", "max")
                                if _safe_float(row.get(k)) is not None
                            }
                            out.add_job_metric(
                                "bindcraft2",
                                f"{scope}.{metric}",
                                mean_v,
                                summary_json=summary_obj or None,
                                job_id=job_id,
                            )
                except Exception:
                    pass
                break

    # RFD4-Proteina aggregated_metrics.csv
    elif model_id == "rfd4_proteina" and out_dir is not None and out_dir.is_dir():
        agg_csv = out_dir / "collected/rfd4_proteina/native/inference_metrics/aggregated_metrics.csv"
        if agg_csv.is_file():
            try:
                with agg_csv.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                    for row in csv.DictReader(fh):
                        metric = str(row.get("metric") or "").strip()
                        reduction = str(row.get("reduction") or "mean").strip()
                        val = _safe_float(row.get("value"))
                        if metric and val is not None:
                            out.add_job_metric(
                                "rfd4_proteina",
                                f"{metric}.{reduction}",
                                val,
                                summary_json={"n": _safe_int(row.get("n")), "reduction": reduction},
                                job_id=job_id,
                            )
            except Exception:
                pass

    # FrustraMPNN job summary JSON
    elif model_id == "frustrampnn" and out_dir is not None and out_dir.is_dir():
        for summary_path in sorted(out_dir.rglob("frustrampnn_summary_v*.json"))[:20]:
            payload = _load_json_file(summary_path)
            if payload:
                _extract_frustrampnn_payload(payload, out, target="job")
                out.add_job_metric(
                    "frustrampnn",
                    "summary",
                    _safe_float((payload.get("native_slot_fractions") or {}).get("high")),
                    summary_json={
                        k: payload[k]
                        for k in ("candidate_id", "complete_landscape_counts", "complete_landscape_fractions", "native_slot_counts", "native_slot_fractions")
                        if k in payload
                    },
                    job_id=job_id,
                )
                break

    # PyTorch Frustratometer job output files
    elif model_id == "pytorch_frustratometer" and out_dir is not None and out_dir.is_dir():
        mode_summaries: Dict[str, Dict[str, float]] = {}
        for mode_suffix in ("singleresidue", "mutational", "configurational"):
            matches = [p for p in out_dir.rglob(f"*_{mode_suffix}") if p.is_file()]
            if not matches:
                continue
            parsed = _parse_frustratometer_table(matches[0])
            if parsed:
                mode_summaries[mode_suffix] = parsed
                for k, v in parsed.items():
                    out.add_job_metric("pytorch_frustratometer", f"{mode_suffix}.{k}", v, job_id=job_id)
        if mode_summaries:
            out.add_job_metric(
                "pytorch_frustratometer",
                "modes_summary",
                float(len(mode_summaries)),
                summary_json=mode_summaries,
                job_id=job_id,
            )

    # Molecular Dynamics job replica analysis JSONs
    elif model_id in {"molecular_dynamics", "md"} and out_dir is not None and out_dir.is_dir():
        replica_files = sorted(out_dir.rglob("md_analysis_replica_*.json"))
        replica_stats: List[Dict[str, float]] = []
        for rpath in replica_files:
            if rpath.name.endswith(".artifacts.json"):
                continue
            payload = _load_json_file(rpath)
            if not payload:
                continue
            stats = _summarize_md_replica_json(payload)
            if stats:
                replica_stats.append(stats)
        if replica_stats:
            out.add_job_metric("molecular_dynamics", "replica_count", float(len(replica_stats)), job_id=job_id)
            all_keys = sorted({k for s in replica_stats for k in s.keys()})
            agg_summary: Dict[str, Any] = {"replica_count": len(replica_stats)}
            for k in all_keys:
                vals = [s[k] for s in replica_stats if k in s]
                if vals:
                    mean_val = round(sum(vals) / len(vals), 4)
                    out.add_job_metric("molecular_dynamics", k, mean_val, job_id=job_id)
                    agg_summary[k] = {"mean": mean_val, "min": round(min(vals), 4), "max": round(max(vals), 4)}
            out.add_job_metric("molecular_dynamics", "summary", float(len(replica_stats)), summary_json=agg_summary, job_id=job_id)

    # Optional design-level aggregate metrics for any job with designs
    if designs:
        out.add_job_metric(model_id, "design_count", float(len(designs)), job_id=job_id)
        for col in ("plddt_overall", "iptm", "ptm", "pae_interaction", "ipsae", "conf_score", "mpnn_score", "fampnn_psce"):
            vals = [v for d in designs if (v := _safe_float(_attr(d, col))) is not None]
            if vals:
                out.add_job_metric(model_id, f"mean_{col}", round(sum(vals) / len(vals), 4), job_id=job_id)
                out.add_job_metric(model_id, f"max_{col}", round(max(vals), 4), job_id=job_id)
                out.add_job_metric(model_id, f"min_{col}", round(min(vals), 4), job_id=job_id)

    return out


# ─────────────────────────────────────────────────────────────────────────────
# AnalysisRun Completion Extractors
# ─────────────────────────────────────────────────────────────────────────────


def _unwrap_analysis_summary(raw_summary: Any) -> Dict[str, Any]:
    if not isinstance(raw_summary, Mapping):
        return {}
    inner = raw_summary.get("summary")
    if isinstance(inner, Mapping):
        merged = dict(inner)
        for k in ("stats_run", "analysis_version", "code_version", "duration_seconds"):
            if k in raw_summary and k not in merged:
                merged[k] = raw_summary[k]
        return merged
    return dict(raw_summary)


def _load_run_result_from_manifest(run: Any) -> Any:
    manifest = _attr(run, "artifact_manifest")
    if not isinstance(manifest, Mapping):
        return None
    result_rel = manifest.get("result_json")
    if not result_rel:
        return None
    try:
        from paths import resolve_allowed_path

        path = resolve_allowed_path(str(result_rel))
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return None


def extract_analysis_run_metrics(
    run: Any,
    *,
    result_payload: Any = None,
    summary_payload: Any = None,
) -> ExtractionResult:
    """Extract core Design updates and normalized design_metrics/job_metrics from a completed AnalysisRun."""
    out = ExtractionResult()
    analysis_type = str(_attr(run, "analysis_type") or "").strip().lower()
    subject_kind = str(_attr(run, "subject_kind") or "").strip().lower()
    subject_id = str(_attr(run, "subject_id") or "").strip()
    run_id = str(_attr(run, "id") or "").strip() or None
    code_version = _safe_text(_attr(run, "code_version"), max_len=128)
    out.producer_version = code_version

    summary = _unwrap_analysis_summary(summary_payload if summary_payload is not None else _attr(run, "summary_json"))
    result = result_payload
    if result is None:
        result = _attr(run, "result_inline_json")
    if result is None:
        result = _load_run_result_from_manifest(run)
    result_map: Mapping[str, Any] = result if isinstance(result, Mapping) else {}

    if analysis_type == "ipsae_interface":
        status = _safe_text(result_map.get("status") or summary.get("status"))
        reason = _safe_text(result_map.get("reason") or summary.get("reason"))
        ipsae = _latest_float(result_map, "ipsae")
        if ipsae is None:
            ipsae = _latest_float(summary, "ipsae")
        b2t = _latest_float(result_map, "ipsae_binder_to_target")
        t2b = _latest_float(result_map, "ipsae_target_to_binder")
        d0chn = _latest_float(result_map, "ipsae_d0chn")
        d0dom = _latest_float(result_map, "ipsae_d0dom")
        ipsae_min = _latest_float(result_map, "ipsae_min", "min_ipsae")
        if ipsae_min is None and b2t is not None and t2b is not None:
            ipsae_min = min(b2t, t2b)
        chain_pair = _safe_text(result_map.get("ipsae_chain_pair") or summary.get("ipsae_chain_pair"), max_len=64)
        pae_cut = _latest_float(result_map, "pae_cutoff") or _latest_float(summary, "pae_cutoff")
        dist_cut = _latest_float(result_map, "dist_cutoff") or _latest_float(summary, "dist_cutoff")
        pdockq = _latest_float(result_map, "pdockq", "pDockQ")
        pdockq2 = _latest_float(result_map, "pdockq2", "pDockQ2")
        lis = _latest_float(result_map, "lis", "LIS")

        out.add_core("ipsae", ipsae)
        out.add_core("ipsae_min", ipsae_min)
        out.add_core("ipsae_binder_to_target", b2t)
        out.add_core("ipsae_target_to_binder", t2b)
        out.add_core("ipsae_d0chn", d0chn)
        out.add_core("ipsae_d0dom", d0dom)
        out.add_core("ipsae_chain_pair", chain_pair)
        out.add_core("ipsae_pae_cutoff", pae_cut)
        out.add_core("ipsae_dist_cutoff", dist_cut)
        out.add_core("pdockq", pdockq)
        out.add_core("pdockq2", pdockq2)
        out.add_core("lis", lis)

        for k, v, unit in (
            ("ipsae", ipsae, None),
            ("ipsae_min", ipsae_min, None),
            ("ipsae_binder_to_target", b2t, None),
            ("ipsae_target_to_binder", t2b, None),
            ("ipsae_d0chn", d0chn, None),
            ("ipsae_d0dom", d0dom, None),
            ("ipsae_chain_pair", chain_pair, None),
            ("pae_cutoff", pae_cut, "angstrom"),
            ("dist_cutoff", dist_cut, "angstrom"),
            ("pair_count", summary.get("pair_count"), "count"),
            ("pdockq", pdockq, None),
            ("pdockq2", pdockq2, None),
            ("lis", lis, None),
            ("status", status or ("ok" if ipsae is not None else None), None),
            ("reason", reason, None),
        ):
            out.add_design_metric("ipsae_interface", k, v, unit=unit, analysis_run_id=run_id, design_id=subject_id)

        pair_scores = result_map.get("pair_scores")
        if isinstance(pair_scores, list):
            for pair in pair_scores[:16]:
                if not isinstance(pair, Mapping):
                    continue
                c1 = _safe_text(pair.get("chain_1"), max_len=16)
                c2 = _safe_text(pair.get("chain_2"), max_len=16)
                if not c1 or not c2:
                    continue
                prefix = f"pair.{c1}_{c2}"
                for pk in ("ipsae_d0res_max", "ipsae_d0dom_max", "ipsae_d0chn_max", "iptm_d0chn_max", "valid_pair_count"):
                    out.add_design_metric("ipsae_interface", f"{prefix}.{pk}", pair.get(pk), analysis_run_id=run_id, design_id=subject_id)

    elif analysis_type == "structure_summary":
        rog = _latest_float(result_map, "gyration_radius", "rog") or _latest_float(summary, "gyration_radius", "rog")
        res_count = _safe_int(result_map.get("residue_count") or summary.get("residue_count"))
        chain_count = _safe_int(summary.get("chain_count") or (len(result_map.get("chain_ids") or []) if isinstance(result_map.get("chain_ids"), list) else None))
        out.add_core("rog", rog)
        out.add_design_metric("structure_summary", "gyration_radius", rog, unit="angstrom", analysis_run_id=run_id, design_id=subject_id)
        out.add_design_metric("structure_summary", "residue_count", res_count, unit="residues", analysis_run_id=run_id, design_id=subject_id)
        out.add_design_metric("structure_summary", "chain_count", chain_count, unit="count", analysis_run_id=run_id, design_id=subject_id)
        ss = result_map.get("secondary_structure")
        if isinstance(ss, Mapping):
            for k in ("helix", "sheet", "coil"):
                out.add_design_metric("structure_summary", f"{k}_pct", ss.get(k), unit="percent", analysis_run_id=run_id, design_id=subject_id)

    elif analysis_type == "chain_metrics":
        # Distinguish legacy per-chain dict vs contract v1 ScientificViewerMetric envelope
        if result_map.get("schema_name") == "core_protein_viewer_metric" or result_map.get("contract_revision") == 1:
            out.add_design_metric("chain_metrics", "status", result_map.get("status") or summary.get("status"), analysis_run_id=run_id, design_id=subject_id)
            if result_map.get("reason"):
                out.add_design_metric("chain_metrics", "reason", result_map.get("reason"), analysis_run_id=run_id, design_id=subject_id)
            chains_ptm = result_map.get("chains_ptm")
            if isinstance(chains_ptm, Mapping):
                out.add_design_metric("chain_metrics", "chain_count", len(chains_ptm), unit="count", analysis_run_id=run_id, design_id=subject_id)
                for cid, val in chains_ptm.items():
                    out.add_design_metric("chain_metrics", f"chain.{cid}.ptm", val, analysis_run_id=run_id, design_id=subject_id)
            chain_index_map = result_map.get("chain_index_map")
            if isinstance(chain_index_map, list):
                out.add_design_metric("chain_metrics", "chain_index_count", len(chain_index_map), unit="count", analysis_run_id=run_id, design_id=subject_id)
        else:
            if result_map:
                out.add_core("chain_metrics", result_map)
            out.add_design_metric("chain_metrics", "chain_count", summary.get("chain_count") or (len(result_map) if result_map else None), unit="count", analysis_run_id=run_id, design_id=subject_id)
            out.add_design_metric("chain_metrics", "polymer_chain_count", summary.get("polymer_chain_count"), unit="count", analysis_run_id=run_id, design_id=subject_id)
            out.add_design_metric("chain_metrics", "residue_count", summary.get("residue_count"), unit="residues", analysis_run_id=run_id, design_id=subject_id)
            for cid, info in result_map.items():
                if not isinstance(info, Mapping):
                    continue
                for mk in ("length", "plddt", "avg_plddt", "ptm"):
                    if mk in info:
                        out.add_design_metric("chain_metrics", f"chain.{cid}.{mk}", info[mk], analysis_run_id=run_id, design_id=subject_id)

    elif analysis_type == "antibody_annotation_pack":
        binder_length = _safe_int(result_map.get("binder_length") or summary.get("binder_length"))
        ab_type = _safe_text(result_map.get("antibody_type") or summary.get("antibody_type"), max_len=20)
        det_chains = _safe_text(result_map.get("detected_antibody_chains") or summary.get("detected_antibody_chains"), max_len=64)
        humanness = _safe_float(result_map.get("humanness_score"))
        out.add_core("binder_length", binder_length)
        out.add_core("antibody_type", ab_type)
        out.add_core("detected_antibody_chains", det_chains)
        out.add_core("humanness_score", humanness)

        out.add_design_metric("antibody_annotation_pack", "binder_length", binder_length, unit="residues", analysis_run_id=run_id, design_id=subject_id)
        out.add_design_metric("antibody_annotation_pack", "antibody_type", ab_type, analysis_run_id=run_id, design_id=subject_id)
        out.add_design_metric("antibody_annotation_pack", "detected_antibody_chains", det_chains, analysis_run_id=run_id, design_id=subject_id)
        out.add_design_metric("antibody_annotation_pack", "humanness_score", humanness, analysis_run_id=run_id, design_id=subject_id)
        out.add_design_metric("antibody_annotation_pack", "overlay_count", summary.get("overlay_count"), unit="count", analysis_run_id=run_id, design_id=subject_id)

        cdrs = result_map.get("cdrs") if isinstance(result_map.get("cdrs"), Mapping) else {}
        cdr_lengths = result_map.get("cdr_lengths") if isinstance(result_map.get("cdr_lengths"), Mapping) else {}
        for label, col_prefix in (("H1", "cdr_h1"), ("H2", "cdr_h2"), ("H3", "cdr_h3"), ("L1", "cdr_l1"), ("L2", "cdr_l2"), ("L3", "cdr_l3")):
            seq_val = _safe_text(cdrs.get(label), max_len=100)
            len_val = _safe_int(cdr_lengths.get(label))
            out.add_core(col_prefix, seq_val)
            out.add_core(f"{col_prefix}_length", len_val)
            out.add_design_metric("antibody_annotation_pack", col_prefix, seq_val, analysis_run_id=run_id, design_id=subject_id)
            out.add_design_metric("antibody_annotation_pack", f"{col_prefix}_length", len_val, unit="residues", analysis_run_id=run_id, design_id=subject_id)
            out.add_design_metric("rfantibody", f"{col_prefix}_length", len_val, unit="residues", analysis_run_id=run_id, design_id=subject_id)

        fw = result_map.get("framework_regions") if isinstance(result_map.get("framework_regions"), Mapping) else {}
        for fw_key in ("fr2_contacts", "de_loop", "fr3_contacts", "fr4_contacts"):
            out.add_core(fw_key, fw.get(fw_key))
            out.add_design_metric("antibody_annotation_pack", fw_key, fw.get(fw_key), analysis_run_id=run_id, design_id=subject_id)

    elif analysis_type == "fampnn_psce_profile":
        avg_psce = _latest_float(summary, "avg_psce")
        min_psce = _latest_float(summary, "min_psce")
        max_psce = _latest_float(summary, "max_psce")
        out.add_core("fampnn_psce", avg_psce)
        out.add_design_metric("fampnn_psce_profile", "avg_psce", avg_psce, unit="angstrom", analysis_run_id=run_id, design_id=subject_id)
        out.add_design_metric("fampnn_psce_profile", "min_psce", min_psce, unit="angstrom", analysis_run_id=run_id, design_id=subject_id)
        out.add_design_metric("fampnn_psce_profile", "max_psce", max_psce, unit="angstrom", analysis_run_id=run_id, design_id=subject_id)
        out.add_design_metric("fampnn_psce_profile", "residue_count", summary.get("residue_count"), unit="residues", analysis_run_id=run_id, design_id=subject_id)
        out.add_design_metric("fampnn_psce_profile", "chain_count", summary.get("chain_count"), unit="count", analysis_run_id=run_id, design_id=subject_id)
        chains = result_map.get("chains")
        if isinstance(chains, Mapping):
            for cid, info in chains.items():
                if isinstance(info, Mapping):
                    out.add_design_metric("fampnn_psce_profile", f"chain.{cid}.avg_psce", info.get("avg_psce"), unit="angstrom", analysis_run_id=run_id, design_id=subject_id)

    elif analysis_type == "binder_pose_comparison":
        status = _safe_text(result_map.get("status") or summary.get("status"))
        binder_rmsd = _latest_float(result_map, "binder_fitted_ca_rmsd") or _latest_float(summary, "binder_fitted_ca_rmsd")
        target_rmsd = _latest_float(result_map, "target_fit_ca_rmsd") or _latest_float(summary, "target_fit_ca_rmsd")
        tf_binder_rmsd = _latest_float(result_map, "target_fitted_binder_ca_rmsd") or _latest_float(summary, "target_fitted_binder_ca_rmsd")
        if status in {None, "ok"}:
            out.add_core("rmsd_binder", binder_rmsd)
            out.add_core("rmsd_target", target_rmsd)
            out.add_core("rmsd_overall", tf_binder_rmsd)
        for k, v, unit in (
            ("binder_fitted_ca_rmsd", binder_rmsd, "angstrom"),
            ("target_fit_ca_rmsd", target_rmsd, "angstrom"),
            ("target_fitted_binder_ca_rmsd", tf_binder_rmsd, "angstrom"),
            ("status", status, None),
            ("reason", result_map.get("reason") or summary.get("reason"), None),
            ("reference_design_id", result_map.get("reference_design_id"), None),
        ):
            out.add_design_metric("binder_pose_comparison", k, v, unit=unit, analysis_run_id=run_id, design_id=subject_id)

    elif analysis_type == "frustratometer_summary":
        target_job_id = str(summary.get("job_id") or subject_id)
        for k in ("mode_count", "column_count", "histogram_bins", "mutation_aa_column_count", "mutation_res_alt_column_count"):
            if k in summary:
                out.add_job_metric("frustratometer_summary", k, summary[k], analysis_run_id=run_id, job_id=target_job_id)
        modes = summary.get("modes")
        if isinstance(modes, list):
            out.add_job_metric(
                "frustratometer_summary",
                "modes",
                ",".join(str(m) for m in modes),
                summary_json={"modes": modes, "stats_backend": summary.get("stats_backend")},
                analysis_run_id=run_id,
                job_id=target_job_id,
            )
        if isinstance(result_map.get("modes"), Mapping):
            for mode_name, mode_payload in result_map["modes"].items():
                if isinstance(mode_payload, Mapping):
                    for fk, fv in _flatten_numeric_dict(mode_payload, prefix=str(mode_name), max_depth=2, max_items=40):
                        out.add_job_metric("frustratometer_summary", fk, fv, analysis_run_id=run_id, job_id=target_job_id)

    elif analysis_type == "job_metric_summary":
        target_job_id = str(summary.get("job_id") or subject_id)
        for k in ("design_count", "metric_count", "histogram_bins"):
            if k in summary:
                out.add_job_metric("job_metric_summary", k, summary[k], analysis_run_id=run_id, job_id=target_job_id)
        out.add_job_metric(
            "job_metric_summary",
            "overview",
            summary.get("metric_count"),
            summary_json={
                k: summary[k]
                for k in ("design_count", "metric_count", "columns", "legacy_keys", "stats_backend")
                if k in summary
            },
            analysis_run_id=run_id,
            job_id=target_job_id,
        )
        metrics_stats = result_map.get("metrics") or result_map.get("summaries")
        if isinstance(metrics_stats, Mapping):
            for mkey, stats_obj in list(metrics_stats.items())[:50]:
                if not isinstance(stats_obj, Mapping):
                    continue
                for stat_name in ("mean", "median", "std", "min", "max", "count"):
                    if stat_name in stats_obj:
                        out.add_job_metric("job_metric_summary", f"{mkey}.{stat_name}", stats_obj[stat_name], analysis_run_id=run_id, job_id=target_job_id)

    elif analysis_type == "job_correlation_matrix":
        target_job_id = str(summary.get("job_id") or subject_id)
        for k in ("design_count", "metric_count", "method"):
            if k in summary:
                out.add_job_metric("job_correlation_matrix", k, summary[k], analysis_run_id=run_id, job_id=target_job_id)
        out.add_job_metric(
            "job_correlation_matrix",
            "overview",
            summary.get("metric_count"),
            summary_json={
                k: summary[k]
                for k in ("design_count", "metric_count", "method", "metrics", "p_adjust_method", "stats_backend")
                if k in summary
            },
            analysis_run_id=run_id,
            job_id=target_job_id,
        )
        matrix = result_map.get("matrix")
        metric_names = result_map.get("metrics") or summary.get("metrics")
        if isinstance(matrix, list) and isinstance(metric_names, list):
            n = min(len(matrix), len(metric_names), 12)
            for i in range(n):
                row = matrix[i]
                if not isinstance(row, list):
                    continue
                for j in range(i + 1, min(len(row), n)):
                    r_val = _safe_float(row[j])
                    if r_val is not None:
                        out.add_job_metric(
                            "job_correlation_matrix",
                            f"corr.{metric_names[i]}__{metric_names[j]}",
                            round(r_val, 6),
                            analysis_run_id=run_id,
                            job_id=target_job_id,
                        )

    elif analysis_type in {"structural_cross_analysis_v1", "structural_surface_v1", "cohort_structural_compare_v1"}:
        job_ids = summary.get("job_ids")
        target_jobs = [str(jid) for jid in job_ids if str(jid).strip()] if isinstance(job_ids, list) else []
        if not target_jobs and subject_kind == "job" and subject_id:
            target_jobs = [subject_id]
        compact_summary = {
            k: v for k, v in summary.items()
            if not isinstance(v, (dict, list)) or k in {"tools_invoked", "job_ids"}
        }
        for jid in target_jobs:
            for k, v in summary.items():
                if isinstance(v, (int, float, bool)):
                    out.add_job_metric(analysis_type, k, v, analysis_run_id=run_id, job_id=jid)
            out.add_job_metric(
                analysis_type,
                "summary",
                summary.get("n_pairs") or summary.get("n_jobs"),
                summary_json=compact_summary,
                analysis_run_id=run_id,
                job_id=jid,
            )

    elif analysis_type in {"bioemu2_ensemble_mds", "confornets_mds"}:
        target_job_id = subject_id
        sil = _latest_float(summary, "silhouette_score") or _latest_float(result_map, "silhouette_score")
        cand_ids = summary.get("candidate_ids") or summary.get("sample_ids") or []
        medoids = summary.get("medoid_candidate_ids") or []
        clusters = summary.get("cluster_summary")
        cluster_count = len(clusters) if isinstance(clusters, (list, Mapping)) else None
        out.add_job_metric(analysis_type, "silhouette_score", sil, analysis_run_id=run_id, job_id=target_job_id)
        if isinstance(cand_ids, list) and cand_ids:
            out.add_job_metric(analysis_type, "candidate_count", float(len(cand_ids)), analysis_run_id=run_id, job_id=target_job_id)
        if isinstance(medoids, list) and medoids:
            out.add_job_metric(analysis_type, "medoid_count", float(len(medoids)), analysis_run_id=run_id, job_id=target_job_id)
        if cluster_count is not None:
            out.add_job_metric(analysis_type, "cluster_count", float(cluster_count), analysis_run_id=run_id, job_id=target_job_id)
        out.add_job_metric(
            analysis_type,
            "summary",
            sil,
            summary_json={
                k: summary[k]
                for k in ("status", "silhouette_score", "cluster_summary", "medoid_candidate_ids")
                if k in summary
            } or None,
            analysis_run_id=run_id,
            job_id=target_job_id,
        )

    elif analysis_type in {"job_aa_composition", "job_cdr_logo_pack", "md_convergence_diagnostics", "contact_map", "pae_matrix", "selection_metric_summary", "selection_batch_summary"}:
        if subject_kind == "design":
            for k, v in summary.items():
                if not isinstance(v, (dict, list)):
                    out.add_design_metric(analysis_type, str(k), v, analysis_run_id=run_id, design_id=subject_id)
        elif subject_kind == "job":
            for k, v in summary.items():
                if not isinstance(v, (dict, list)):
                    out.add_job_metric(analysis_type, str(k), v, analysis_run_id=run_id, job_id=subject_id)
        elif subject_kind == "selection" and isinstance(summary.get("job_ids"), list):
            for jid in summary["job_ids"]:
                for k, v in summary.items():
                    if not isinstance(v, (dict, list)):
                        out.add_job_metric(analysis_type, str(k), v, analysis_run_id=run_id, job_id=str(jid))

    return out


# ─────────────────────────────────────────────────────────────────────────────
# Persistence Helpers (with hasattr guards for Lane-3 columns)
# ─────────────────────────────────────────────────────────────────────────────


def apply_core_design_scalars(
    design: Any,
    core_scalars: Mapping[str, Any],
    *,
    overwrite: bool = False,
) -> Dict[str, Any]:
    """Apply core scalar fields to a Design ORM object using hasattr guards for extended Lane-3 columns.

    Returns a dict of fields actually updated on ``design``.
    """
    applied: Dict[str, Any] = {}
    for field_name, value in core_scalars.items():
        if value is None:
            continue
        if field_name not in CORE_DESIGN_SCALAR_COLUMNS:
            continue
        if not hasattr(design, field_name):
            continue
        current = getattr(design, field_name, None)
        if not overwrite and current is not None:
            continue
        if current == value:
            continue
        setattr(design, field_name, value)
        applied[field_name] = value
    return applied


async def sync_design_metrics(
    session: AsyncSession,
    design: Design,
    *,
    job: Optional[Job] = None,
    model_id: Optional[str] = None,
    overwrite_core: bool = False,
    update_design_columns: bool = True,
    commit: bool = False,
) -> Dict[str, Any]:
    """Extract & sync a single Design's core columns + normalized design_metrics rows."""
    extracted = extract_design_metrics(design, job=job, model_id=model_id)
    updated_cols: Dict[str, Any] = {}
    if update_design_columns:
        updated_cols = apply_core_design_scalars(design, extracted.core_scalars, overwrite=overwrite_core)
    upserted = 0
    if extracted.design_metrics:
        try:
            upserted = await upsert_design_metrics(
                session,
                str(design.id),
                extracted.design_metrics,
                producer_version=extracted.producer_version,
                commit=False,
            )
        except OperationalError as exc:
            if not _is_missing_metric_table_error(exc):
                raise
    if commit:
        await session.commit()
    return {
        "design_id": str(design.id),
        "updated_columns": sorted(updated_cols.keys()),
        "design_metrics_upserted": upserted,
    }


async def sync_job_metrics(
    session: AsyncSession,
    job: Job,
    *,
    designs: Optional[Sequence[Design]] = None,
    commit: bool = False,
) -> Dict[str, Any]:
    """Extract & sync normalized job_metrics rows for a Job."""
    extracted = extract_job_metrics(job, designs=designs)
    upserted = 0
    if extracted.job_metrics:
        try:
            upserted = await upsert_job_metrics(
                session,
                str(job.id),
                extracted.job_metrics,
                commit=False,
            )
        except OperationalError as exc:
            if not _is_missing_metric_table_error(exc):
                raise
    if commit:
        await session.commit()
    return {
        "job_id": str(job.id),
        "job_metrics_upserted": upserted,
    }


async def sync_analysis_run_metrics(
    session: AsyncSession,
    run: AnalysisRun,
    *,
    result_payload: Any = None,
    summary_payload: Any = None,
    update_design_columns: bool = True,
    overwrite_core: bool = False,
    commit: bool = False,
) -> Dict[str, Any]:
    """Sync a completed AnalysisRun into Design core columns + design_metrics/job_metrics in the same transaction."""
    extracted = extract_analysis_run_metrics(
        run,
        result_payload=result_payload,
        summary_payload=summary_payload,
    )
    updated_cols: Dict[str, Any] = {}
    design_rows_upserted = 0
    job_rows_upserted = 0

    subject_kind = str(run.subject_kind or "").strip().lower()
    subject_id = str(run.subject_id or "").strip()

    if subject_kind == "design" and subject_id:
        design_result = await session.execute(select(Design).where(Design.id == subject_id))
        design = design_result.scalar_one_or_none()
        if design is not None:
            if update_design_columns and extracted.core_scalars:
                updated_cols = apply_core_design_scalars(
                    design,
                    extracted.core_scalars,
                    overwrite=overwrite_core,
                )
            if extracted.design_metrics:
                try:
                    design_rows_upserted = await upsert_design_metrics(
                        session,
                        subject_id,
                        extracted.design_metrics,
                        producer_version=extracted.producer_version,
                        analysis_run_id=str(run.id),
                        commit=False,
                    )
                except OperationalError as exc:
                    if not _is_missing_metric_table_error(exc):
                        raise

    if extracted.job_metrics:
        target_job_ids = sorted({str(m.get("job_id") or subject_id) for m in extracted.job_metrics if (m.get("job_id") or subject_id)})
        if target_job_ids:
            existing_jobs_result = await session.execute(select(Job.id).where(Job.id.in_(target_job_ids)))
            valid_job_ids = {str(r[0]) for r in existing_jobs_result.all()}
            filtered_job_metrics = [
                {**m, "job_id": str(m.get("job_id") or subject_id)}
                for m in extracted.job_metrics
                if str(m.get("job_id") or subject_id) in valid_job_ids
            ]
            if filtered_job_metrics:
                try:
                    job_rows_upserted = await upsert_job_metrics(
                        session,
                        None,
                        filtered_job_metrics,
                        analysis_run_id=str(run.id),
                        commit=False,
                    )
                except OperationalError as exc:
                    if not _is_missing_metric_table_error(exc):
                        raise

    if commit:
        await session.commit()

    return {
        "analysis_run_id": str(run.id),
        "analysis_type": str(run.analysis_type),
        "updated_columns": sorted(updated_cols.keys()),
        "design_metrics_upserted": design_rows_upserted,
        "job_metrics_upserted": job_rows_upserted,
    }
