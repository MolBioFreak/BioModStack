"""Reusable population state definitions, validation, and rule classification (R2.06 / C2.06).

Supports stored scalar/categorical fields, cluster assignments (with explicit fit/mapping
provenance), and R2.22 coordinate-geometry observables. Explicitly distinguishes
Other (valid measured observation outside named ranges) from Unknown (unevaluable /
missing / excluded with explicit exclusion_reason). Never invents default activity
cutoffs and rejects classification from plotted density, zoom, or brush selections.
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from typing import Any, Mapping, Sequence

from .geometry import (
    GEOMETRY_MAPPING_REVISION,
    VALID_ALIGNMENT_MODES,
    VALID_FIT_MODES,
    VALID_GEOMETRY_METRICS,
    VALID_PBC_POLICIES,
    VALID_WRAP_INTERVALS,
    canonical_unit,
    convert_unit,
    wrap_periodic_angle,
)

POPULATION_DEFINITION_SCHEMA = "bms.population_definition.v1"
DEFAULT_OTHER_LABEL = "Other"
DEFAULT_UNKNOWN_LABEL = "Unknown"

VALID_EVENT_MODES = frozenset({"exclusive", "binary", "overlapping"})
VALID_OVERLAP_POLICIES = frozenset({"ambiguous", "explicit_precedence", "reject"})
VALID_OBSERVABLE_KINDS = frozenset({
    "stored_field",
    "geometry",
    "cluster_assignment",
    "categorical",
})
FORBIDDEN_OBSERVABLE_KINDS = frozenset({
    "density_region",
    "plot_brush",
    "zoom_window",
    "embedding_brush",
    "density",
    "brush",
    "zoom",
    "viewport_selection",
    "plotted_density",
})


class PopulationDefinitionError(ValueError):
    """Raised when a population state definition is invalid or scientifically ambiguous."""


def _canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _finite_optional_float(val: Any, *, field_name: str) -> float | None:
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise PopulationDefinitionError(f"{field_name} must be a finite number or null")
    fval = float(val)
    if not math.isfinite(fval):
        raise PopulationDefinitionError(f"{field_name} must be finite")
    return fval


def _normalize_reference_source(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise PopulationDefinitionError("reference_source must be an object or null")
    ref: dict[str, Any] = {}
    for key in (
        "kind",
        "job_id",
        "design_id",
        "artifact_id",
        "request_id",
        "candidate_id",
        "source_id",
        "path",
        "sha256",
        "label",
        "role",
        "revision",
        "unavailable",
        "unavailable_reason",
    ):
        if key in raw and raw[key] is not None:
            ref[key] = raw[key]
    if "model_number" in raw and raw["model_number"] is not None:
        if isinstance(raw["model_number"], bool) or not isinstance(raw["model_number"], int) or int(raw["model_number"]) < 1:
            raise PopulationDefinitionError("reference_source.model_number must be a positive integer")
        ref["model_number"] = int(raw["model_number"])
    if "candidate_ref" in raw and raw["candidate_ref"] is not None:
        if not isinstance(raw["candidate_ref"], Mapping):
            raise PopulationDefinitionError("reference_source.candidate_ref must be an object")
        ref["candidate_ref"] = dict(raw["candidate_ref"])
    if "structure" in raw and raw["structure"] is not None:
        if not isinstance(raw["structure"], Mapping):
            raise PopulationDefinitionError("reference_source.structure must be an object")
        ref["structure"] = deepcopy(dict(raw["structure"]))
    if "role" not in ref:
        ref["role"] = "intended_reference"
    ref["reference_digest"] = _canonical_sha256(ref)
    return ref


def _normalize_observable(raw: Any, *, top_pbc: str | None = None) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise PopulationDefinitionError("definition.observable must be an object")
    raw_kind = str(raw.get("kind") or "").strip().lower()
    raw_source = str(raw.get("source") or "").strip().lower()
    if raw_kind in FORBIDDEN_OBSERVABLE_KINDS or raw_source in FORBIDDEN_OBSERVABLE_KINDS:
        raise PopulationDefinitionError(
            f"Classification from plotted density, zoom, or brush is forbidden ({raw_kind or raw_source})"
        )

    # Allow shorthand geometry kinds like kind='distance' / 'dihedral' / 'rmsd'
    metric: str | None = None
    if raw_kind in VALID_GEOMETRY_METRICS:
        kind = "geometry"
        metric = "dihedral" if raw_kind == "torsion" else ("rmsd" if raw_kind == "reference_rmsd" else raw_kind)
    elif raw_kind in VALID_OBSERVABLE_KINDS:
        kind = raw_kind
        if kind == "geometry":
            raw_metric = str(raw.get("metric") or "").strip().lower()
            if raw_metric not in VALID_GEOMETRY_METRICS:
                raise PopulationDefinitionError(f"Unsupported geometry metric: {raw_metric!r}")
            metric = "dihedral" if raw_metric == "torsion" else ("rmsd" if raw_metric == "reference_rmsd" else raw_metric)
    else:
        raise PopulationDefinitionError(
            f"Unsupported observable.kind {raw_kind!r}; expected one of {sorted(VALID_OBSERVABLE_KINDS | VALID_GEOMETRY_METRICS)}"
        )

    unit = canonical_unit(raw.get("unit"))
    source_unit = canonical_unit(raw.get("source_unit"))
    periodic_flag = bool(raw.get("periodic", False))
    wrap_interval = raw.get("wrap_interval")

    if kind == "geometry":
        if metric == "dihedral":
            periodic_flag = True
            wrap_interval = str(wrap_interval or "(-180,180]")
            unit = unit or "deg"
        elif metric == "angle":
            if periodic_flag or wrap_interval is not None:
                raise PopulationDefinitionError("Unsigned 3-site angle cannot be declared periodic; use dihedral for periodic torsions")
            periodic_flag = False
            unit = unit or "deg"
        elif metric in {"distance", "rmsd"}:
            unit = unit or "angstrom"
        elif metric == "contact_count":
            unit = unit or "count"
        elif metric == "contact_fraction":
            unit = unit or "fraction"
        elif metric == "contact_event":
            unit = unit or "binary"
    else:
        if wrap_interval is not None:
            periodic_flag = True

    if periodic_flag:
        wrap_interval = str(wrap_interval or "(-180,180]")
        if wrap_interval not in VALID_WRAP_INTERVALS:
            raise PopulationDefinitionError(f"Unsupported wrap_interval: {wrap_interval!r}")
        unit = unit or "deg"

    field_name = str(raw.get("field") or "").strip() or None
    if kind in {"stored_field", "categorical"} and not field_name:
        raise PopulationDefinitionError(f"observable.field is required for kind={kind!r}")
    if kind == "cluster_assignment" and not field_name:
        field_name = "cluster_id"

    pbc_val = str(raw.get("pbc_policy", top_pbc or "none") or "none").strip().lower()
    if pbc_val not in VALID_PBC_POLICIES:
        raise PopulationDefinitionError(f"Unsupported pbc_policy: {pbc_val!r}")

    fit_mode = str(raw.get("fit_mode", "kabsch") or "kabsch").strip().lower()
    if fit_mode not in VALID_FIT_MODES:
        raise PopulationDefinitionError(f"Unsupported fit_mode: {fit_mode!r}")

    alignment_mode = str(raw.get("alignment_mode", "explicit") or "explicit").strip().lower()
    if alignment_mode not in VALID_ALIGNMENT_MODES:
        raise PopulationDefinitionError(f"Unsupported alignment_mode: {alignment_mode!r}")

    model_number = raw.get("model_number")
    if model_number is not None:
        if isinstance(model_number, bool) or not isinstance(model_number, int) or int(model_number) < 1:
            raise PopulationDefinitionError("observable.model_number must be a positive integer")
        model_number = int(model_number)

    obs: dict[str, Any] = {
        "kind": kind,
        "field": field_name,
        "metric": metric,
        "unit": unit,
        "source_unit": source_unit,
        "periodic": periodic_flag,
        "wrap_interval": wrap_interval,
        "pbc_policy": pbc_val,
        "model_scope": str(raw.get("model_scope") or ("single_model" if model_number is not None else "all_models")),
        "model_number": model_number,
        "mapping_revision": str(raw.get("mapping_revision") or GEOMETRY_MAPPING_REVISION),
    }

    if kind == "geometry":
        obs["altloc_rule"] = str(raw.get("altloc_rule", "first") or "first").strip()
        obs["alignment_mode"] = alignment_mode
        if isinstance(raw.get("chain_mapping"), Mapping):
            obs["chain_mapping"] = {str(k): str(v) for k, v in raw["chain_mapping"].items()}
        else:
            obs["chain_mapping"] = {}
        if metric in {"distance", "angle", "dihedral"}:
            expected_sites = {"distance": 2, "angle": 3, "dihedral": 4}[metric]
            raw_sites = raw.get("sites")
            if raw_sites is None and metric == "distance" and "site_a" in raw and "site_b" in raw:
                raw_sites = [raw["site_a"], raw["site_b"]]
            if not isinstance(raw_sites, Sequence) or isinstance(raw_sites, (str, bytes)) or len(raw_sites) != expected_sites:
                raise PopulationDefinitionError(f"geometry metric {metric!r} requires exactly {expected_sites} sites")
            obs["sites"] = [deepcopy(dict(s)) for s in raw_sites]
        elif metric == "rmsd":
            obs["fit_mode"] = fit_mode
            if "fit_selection" in raw and raw["fit_selection"] is not None:
                obs["fit_selection"] = deepcopy(raw["fit_selection"])
            if "measure_selection" in raw and raw["measure_selection"] is not None:
                obs["measure_selection"] = deepcopy(raw["measure_selection"])
        elif metric in {"contact_count", "contact_fraction", "contact_event"}:
            cutoff = _finite_optional_float(raw.get("cutoff_angstrom", 4.5), field_name="observable.cutoff_angstrom")
            if cutoff is None or cutoff <= 0.0:
                raise PopulationDefinitionError("observable.cutoff_angstrom must be > 0")
            min_sep = raw.get("min_seq_sep", 1)
            if isinstance(min_sep, bool) or not isinstance(min_sep, int) or min_sep < 0:
                raise PopulationDefinitionError("observable.min_seq_sep must be a nonnegative integer")
            obs["cutoff_angstrom"] = cutoff
            obs["min_seq_sep"] = int(min_sep)
            obs["granularity"] = str(raw.get("granularity", "residue") or "residue").strip().lower()
            obs["strict_cutoff"] = bool(raw.get("strict_cutoff", False))
            if "selection_a" in raw and raw["selection_a"] is not None:
                obs["selection_a"] = deepcopy(raw["selection_a"])
            elif "selection" in raw and raw["selection"] is not None:
                obs["selection_a"] = deepcopy(raw["selection"])
            if "selection_b" in raw and raw["selection_b"] is not None:
                obs["selection_b"] = deepcopy(raw["selection_b"])
            if "sites" in raw and raw["sites"] is not None:
                obs["sites"] = deepcopy(raw["sites"])

    if kind == "cluster_assignment":
        obs["cluster_fit_id"] = str(raw["cluster_fit_id"]).strip() if raw.get("cluster_fit_id") else None
        if isinstance(raw.get("cluster_mapping"), Mapping):
            obs["cluster_mapping"] = {str(k): str(v) for k, v in raw["cluster_mapping"].items()}
        else:
            obs["cluster_mapping"] = None

    return obs


def _intervals_overlap_linear(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    lo_a = -math.inf if a["lower"] is None else float(a["lower"])
    hi_a = math.inf if a["upper"] is None else float(a["upper"])
    lo_b = -math.inf if b["lower"] is None else float(b["lower"])
    hi_b = math.inf if b["upper"] is None else float(b["upper"])
    lo_a_inc = True if a["lower"] is None else bool(a["lower_inclusive"])
    hi_a_inc = True if a["upper"] is None else bool(a["upper_inclusive"])
    lo_b_inc = True if b["lower"] is None else bool(b["lower_inclusive"])
    hi_b_inc = True if b["upper"] is None else bool(b["upper_inclusive"])

    # Compute intersection lower bound
    if lo_a > lo_b:
        lo, lo_inc = lo_a, lo_a_inc
    elif lo_b > lo_a:
        lo, lo_inc = lo_b, lo_b_inc
    else:
        lo, lo_inc = lo_a, (lo_a_inc and lo_b_inc)

    # Compute intersection upper bound
    if hi_a < hi_b:
        hi, hi_inc = hi_a, hi_a_inc
    elif hi_b < hi_a:
        hi, hi_inc = hi_b, hi_b_inc
    else:
        hi, hi_inc = hi_a, (hi_a_inc and hi_b_inc)

    if lo < hi:
        return True
    if lo == hi:
        return bool(lo_inc and hi_inc)
    return False


def _expand_periodic_segments(rule: Mapping[str, Any], wrap_interval: str) -> list[dict[str, Any]]:
    lo = float(rule["lower"])
    hi = float(rule["upper"])
    lo_inc = bool(rule["lower_inclusive"])
    hi_inc = bool(rule["upper_inclusive"])
    dom_lo, dom_hi = (-180.0, 180.0) if wrap_interval == "(-180,180]" else (0.0, 360.0)
    dom_lo_inc, dom_hi_inc = (False, True) if wrap_interval == "(-180,180]" else (True, False)
    if lo <= hi:
        return [{"lower": lo, "upper": hi, "lower_inclusive": lo_inc, "upper_inclusive": hi_inc}]
    # Wrapped interval crossing wrap boundary: [lo, dom_hi] U [dom_lo, hi]
    return [
        {"lower": lo, "upper": dom_hi, "lower_inclusive": lo_inc, "upper_inclusive": dom_hi_inc},
        {"lower": dom_lo, "upper": hi, "lower_inclusive": dom_lo_inc, "upper_inclusive": hi_inc},
    ]


def _rules_overlap(a: Mapping[str, Any], b: Mapping[str, Any], *, wrap_interval: str | None) -> bool:
    ka, kb = a["kind"], b["kind"]
    if ka in {"interval", "periodic_interval"} and kb in {"interval", "periodic_interval"}:
        if wrap_interval is not None and (ka == "periodic_interval" or kb == "periodic_interval"):
            segs_a = _expand_periodic_segments(a, wrap_interval) if ka == "periodic_interval" else [a]
            segs_b = _expand_periodic_segments(b, wrap_interval) if kb == "periodic_interval" else [b]
            return any(_intervals_overlap_linear(sa, sb) for sa in segs_a for sb in segs_b)
        return _intervals_overlap_linear(a, b)
    if ka in {"equals", "in_set", "boolean"} and kb in {"equals", "in_set", "boolean"}:
        sa = set(a.get("values") or ())
        sb = set(b.get("values") or ())
        return bool(sa & sb)
    return False


def _normalize_rule(
    raw: Any,
    *,
    index: int,
    observable: Mapping[str, Any],
    other_label: str,
    unknown_label: str,
) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise PopulationDefinitionError(f"state_rules[{index}] must be an object")
    label = str(raw.get("label", raw.get("state", "")) or "").strip()
    if not label:
        raise PopulationDefinitionError(f"state_rules[{index}].label must be a non-empty string")
    if label == unknown_label:
        raise PopulationDefinitionError(f"state_rules[{index}].label cannot equal unknown_label ({unknown_label!r})")
    if label == other_label:
        raise PopulationDefinitionError(f"state_rules[{index}].label cannot equal other_label ({other_label!r})")

    raw_priority = raw.get("priority")
    priority: int | None = None
    if raw_priority is not None:
        if isinstance(raw_priority, bool) or not isinstance(raw_priority, int):
            raise PopulationDefinitionError(f"state_rules[{index}].priority must be an integer")
        priority = int(raw_priority)

    obs_unit = observable.get("unit")
    periodic = bool(observable.get("periodic"))
    wrap_interval = observable.get("wrap_interval")

    # Determine rule kind
    raw_kind = str(raw.get("kind") or "").strip().lower()
    has_bounds = any(k in raw for k in ("lower", "upper", "min", "max"))
    has_values = any(k in raw for k in ("values", "equals", "value", "in_set"))
    if not raw_kind:
        if has_bounds:
            raw_kind = "periodic_interval" if periodic else "interval"
        elif has_values:
            raw_kind = "equals" if ("equals" in raw or "value" in raw) else "in_set"
        else:
            raise PopulationDefinitionError(
                f"state_rules[{index}] ({label!r}) must declare explicit bounds or category values (no default cutoff)"
            )

    if raw_kind in {"interval", "periodic_interval"}:
        if periodic:
            raw_kind = "periodic_interval"
        raw_rule_unit = canonical_unit(raw.get("unit"))
        effective_raw_unit = (
            canonical_unit(raw.get("raw_unit"))
            if "raw_unit" in raw and raw.get("raw_unit") is not None
            else (raw_rule_unit or obs_unit)
        )
        lo = _finite_optional_float(raw.get("lower", raw.get("min")), field_name=f"state_rules[{index}].lower")
        hi = _finite_optional_float(raw.get("upper", raw.get("max")), field_name=f"state_rules[{index}].upper")
        if lo is None and hi is None:
            raise PopulationDefinitionError(f"state_rules[{index}] ({label!r}) requires at least one of lower or upper")
        lo_inc = bool(raw.get("lower_inclusive", raw.get("min_inclusive", True)))
        hi_inc = bool(raw.get("upper_inclusive", raw.get("max_inclusive", True)))

        if raw_rule_unit is not None and obs_unit is not None and raw_rule_unit != obs_unit:
            if lo is not None:
                lo = convert_unit(lo, raw_rule_unit, obs_unit)
            if hi is not None:
                hi = convert_unit(hi, raw_rule_unit, obs_unit)

        if raw_kind == "periodic_interval":
            if lo is None or hi is None:
                raise PopulationDefinitionError(f"Periodic interval rule {label!r} requires both lower and upper bounds")
            target_wrap = str(wrap_interval or "(-180,180]")
            if canonical_unit(obs_unit) == "rad":
                lo_deg = wrap_periodic_angle(convert_unit(lo, "rad", "deg"), wrap_interval=target_wrap)
                hi_deg = wrap_periodic_angle(convert_unit(hi, "rad", "deg"), wrap_interval=target_wrap)
                lo = convert_unit(lo_deg, "deg", "rad")
                hi = convert_unit(hi_deg, "deg", "rad")
            else:
                lo = wrap_periodic_angle(lo, wrap_interval=target_wrap)
                hi = wrap_periodic_angle(hi, wrap_interval=target_wrap)
        else:
            if lo is not None and hi is not None:
                if lo > hi:
                    raise PopulationDefinitionError(
                        f"state_rules[{index}] ({label!r}) lower ({lo}) exceeds upper ({hi}); "
                        "use a periodic observable for wrapped intervals"
                    )
                if lo == hi and not (lo_inc and hi_inc):
                    raise PopulationDefinitionError(
                        f"state_rules[{index}] ({label!r}) empty interval [{lo}, {hi}] with non-inclusive endpoint"
                    )

        predicate_core = {
            "kind": raw_kind,
            "lower": lo,
            "upper": hi,
            "lower_inclusive": lo_inc,
            "upper_inclusive": hi_inc,
            "unit": obs_unit,
        }
        pred_digest = _canonical_sha256(predicate_core)
        rule_id = str(raw.get("rule_id", raw.get("id", "")) or "").strip() or f"rule_{pred_digest[:12]}"
        return {
            "rule_id": rule_id,
            "label": label,
            "kind": raw_kind,
            "lower": lo,
            "upper": hi,
            "lower_inclusive": lo_inc,
            "upper_inclusive": hi_inc,
            "raw_unit": effective_raw_unit,
            "unit": obs_unit,
            "values": None,
            "priority": priority,
            "predicate_digest": pred_digest,
        }

    if raw_kind in {"equals", "in_set", "boolean"}:
        if "values" in raw and raw["values"] is not None:
            raw_vals = raw["values"]
            if isinstance(raw_vals, (str, bytes)) or not isinstance(raw_vals, Sequence):
                raise PopulationDefinitionError(f"state_rules[{index}].values must be a list")
            vals = list(raw_vals)
        elif "in_set" in raw and raw["in_set"] is not None:
            vals = list(raw["in_set"])
        elif "equals" in raw:
            vals = [raw["equals"]]
        elif "value" in raw:
            vals = [raw["value"]]
        else:
            raise PopulationDefinitionError(f"state_rules[{index}] ({label!r}) requires values or equals")
        if not vals:
            raise PopulationDefinitionError(f"state_rules[{index}] ({label!r}) values must be non-empty")
        if raw_kind == "boolean":
            vals = [bool(v) for v in vals]
        # Deduplicate while preserving deterministic order
        dedup_vals: list[Any] = []
        for v in vals:
            if v not in dedup_vals:
                dedup_vals.append(v)
        predicate_core = {
            "kind": raw_kind,
            "values": dedup_vals,
        }
        pred_digest = _canonical_sha256(predicate_core)
        rule_id = str(raw.get("rule_id", raw.get("id", "")) or "").strip() or f"rule_{pred_digest[:12]}"
        return {
            "rule_id": rule_id,
            "label": label,
            "kind": raw_kind,
            "lower": None,
            "upper": None,
            "lower_inclusive": True,
            "upper_inclusive": True,
            "raw_unit": None,
            "unit": obs_unit,
            "values": dedup_vals,
            "priority": priority,
            "predicate_digest": pred_digest,
        }

    raise PopulationDefinitionError(f"Unsupported state_rules[{index}].kind: {raw_kind!r}")


def validate_population_definition(
    definition: Mapping[str, Any],
    *,
    strict_conflicts: bool = False,
) -> dict[str, Any]:
    """Validate and normalize a reusable population state definition (R2.06 / C2.06).

    Normalizes observable, state_rules, event_mode, inclusive bounds, explicit Other vs
    Unknown labels, pbc_policy, reference_source, conflict diagnostics, and digests.
    """
    if not isinstance(definition, Mapping):
        raise PopulationDefinitionError("Population definition must be a mapping")

    event_mode = str(definition.get("event_mode", "exclusive") or "exclusive").strip().lower()
    if event_mode not in VALID_EVENT_MODES:
        raise PopulationDefinitionError(f"event_mode must be one of {sorted(VALID_EVENT_MODES)}")

    other_label = str(definition.get("other_label", DEFAULT_OTHER_LABEL) or DEFAULT_OTHER_LABEL).strip()
    unknown_label = str(definition.get("unknown_label", DEFAULT_UNKNOWN_LABEL) or DEFAULT_UNKNOWN_LABEL).strip()
    if not other_label or not unknown_label:
        raise PopulationDefinitionError("other_label and unknown_label must be non-empty strings")
    if other_label == unknown_label:
        raise PopulationDefinitionError("other_label and unknown_label must be distinct")

    top_pbc = str(definition.get("pbc_policy", "none") or "none").strip().lower()
    if top_pbc not in VALID_PBC_POLICIES:
        raise PopulationDefinitionError(f"pbc_policy must be one of {sorted(VALID_PBC_POLICIES)}")

    observable = _normalize_observable(definition.get("observable"), top_pbc=top_pbc)
    # Keep top-level pbc_policy synchronized with observable.pbc_policy
    effective_pbc = observable["pbc_policy"]
    reference_source = _normalize_reference_source(definition.get("reference_source"))

    raw_rules = definition.get("state_rules")
    if raw_rules is None:
        # Categorical / cluster observables may allow pass-through categories only when explicitly requested
        if observable["kind"] in {"categorical", "cluster_assignment"} and definition.get("categories"):
            raw_rules = [
                {"label": str(cat), "kind": "equals", "equals": cat}
                for cat in definition["categories"]
                if str(cat) not in {other_label, unknown_label}
            ]
        else:
            raise PopulationDefinitionError(
                "state_rules must be explicitly declared (no implicit default activity cutoff)"
            )
    if not isinstance(raw_rules, Sequence) or isinstance(raw_rules, (str, bytes)) or len(raw_rules) == 0:
        raise PopulationDefinitionError("state_rules must be a non-empty list of rules")

    normalized_rules: list[dict[str, Any]] = []
    seen_labels: set[str] = set()
    seen_rule_ids: set[str] = set()
    for idx, r in enumerate(raw_rules):
        norm_r = _normalize_rule(
            r,
            index=idx,
            observable=observable,
            other_label=other_label,
            unknown_label=unknown_label,
        )
        if norm_r["label"] in seen_labels:
            raise PopulationDefinitionError(f"Duplicate state label in state_rules: {norm_r['label']!r}")
        seen_labels.add(norm_r["label"])
        if norm_r["rule_id"] in seen_rule_ids:
            norm_r["rule_id"] = f"{norm_r['rule_id']}_{idx}"
        seen_rule_ids.add(norm_r["rule_id"])
        normalized_rules.append(norm_r)

    overlap_policy = str(definition.get("overlap_policy", "ambiguous") or "ambiguous").strip().lower()
    if overlap_policy not in VALID_OVERLAP_POLICIES:
        raise PopulationDefinitionError(f"overlap_policy must be one of {sorted(VALID_OVERLAP_POLICIES)}")

    # Check precedence declaration when overlap_policy == explicit_precedence
    if event_mode == "exclusive" and overlap_policy == "explicit_precedence":
        if any(r["priority"] is None for r in normalized_rules):
            # Explicit precedence_order list can also assign priorities
            raw_order = definition.get("precedence_order")
            if isinstance(raw_order, Sequence) and not isinstance(raw_order, (str, bytes)):
                rank_map = {str(lbl): idx for idx, lbl in enumerate(raw_order)}
                for r in normalized_rules:
                    if r["priority"] is None:
                        if r["label"] in rank_map:
                            r["priority"] = rank_map[r["label"]]
                        elif r["rule_id"] in rank_map:
                            r["priority"] = rank_map[r["rule_id"]]
            if any(r["priority"] is None for r in normalized_rules):
                raise PopulationDefinitionError(
                    "overlap_policy='explicit_precedence' requires explicit priority on every rule or precedence_order"
                )

    # Detect static overlaps among exclusive rules
    rule_conflicts: list[dict[str, Any]] = []
    if event_mode == "exclusive":
        wrap_iv = observable["wrap_interval"] if observable["periodic"] else None
        for i in range(len(normalized_rules)):
            for j in range(i + 1, len(normalized_rules)):
                ra, rb = normalized_rules[i], normalized_rules[j]
                if _rules_overlap(ra, rb, wrap_interval=wrap_iv):
                    resolved_by_prec = (
                        overlap_policy == "explicit_precedence"
                        and ra["priority"] is not None
                        and rb["priority"] is not None
                        and ra["priority"] != rb["priority"]
                    )
                    rule_conflicts.append({
                        "rule_a_id": ra["rule_id"],
                        "rule_a_label": ra["label"],
                        "rule_b_id": rb["rule_id"],
                        "rule_b_label": rb["label"],
                        "resolved_by_precedence": resolved_by_prec,
                        "winner": (
                            (ra["label"] if ra["priority"] < rb["priority"] else rb["label"])
                            if resolved_by_prec
                            else None
                        ),
                    })

    unresolved_conflicts = [c for c in rule_conflicts if not c["resolved_by_precedence"]]
    if unresolved_conflicts and (strict_conflicts or overlap_policy == "reject"):
        pairs = ", ".join(f"{c['rule_a_label']} vs {c['rule_b_label']}" for c in unresolved_conflicts)
        raise PopulationDefinitionError(
            f"Conflicting overlapping exclusive state_rules without explicit precedence: {pairs}"
        )

    target_state: str | None = None
    if event_mode == "binary":
        raw_target = definition.get("target_state")
        if raw_target is not None and str(raw_target).strip():
            target_state = str(raw_target).strip()
            if target_state not in seen_labels:
                raise PopulationDefinitionError(f"target_state {target_state!r} must match a declared rule label")
        elif len(normalized_rules) == 1:
            target_state = normalized_rules[0]["label"]
        else:
            raise PopulationDefinitionError("binary mode requires target_state when multiple rules are provided")

    include_other_default = event_mode == "exclusive"
    include_other = bool(definition.get("include_other", include_other_default))
    if event_mode == "exclusive":
        categories = [r["label"] for r in normalized_rules]
        if include_other:
            categories.append(other_label)
    elif event_mode == "binary":
        assert target_state is not None
        categories = [target_state]
    else:
        categories = [r["label"] for r in normalized_rules]

    revision = definition.get("revision", 1)
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise PopulationDefinitionError("revision must be a positive integer")

    measurement_core = {
        "observable": observable,
        "pbc_policy": effective_pbc,
        "reference_source": reference_source,
    }
    measurement_digest = _canonical_sha256(measurement_core)

    semantic_core = {
        "measurement_digest": measurement_digest,
        "event_mode": event_mode,
        "overlap_policy": overlap_policy,
        "include_other": include_other,
        "rules": [
            {
                "rule_id": r["rule_id"],
                "predicate_digest": r["predicate_digest"],
                "priority": r["priority"],
            }
            for r in normalized_rules
        ],
    }
    semantic_digest = _canonical_sha256(semantic_core)

    canonical_body = {
        "schema_version": POPULATION_DEFINITION_SCHEMA,
        "revision": int(revision),
        "exploratory": bool(definition.get("exploratory", False)),
        "observable": observable,
        "event_mode": event_mode,
        "overlap_policy": overlap_policy,
        "state_rules": normalized_rules,
        "target_state": target_state,
        "other_label": other_label,
        "unknown_label": unknown_label,
        "include_other": include_other,
        "pbc_policy": effective_pbc,
        "reference_source": reference_source,
        "categories": categories,
    }
    definition_digest = _canonical_sha256(canonical_body)
    definition_id = str(definition.get("definition_id") or f"popdef_{definition_digest[:12]}").strip()
    name = str(definition.get("name") or definition.get("label") or definition_id).strip()

    return {
        **canonical_body,
        "definition_id": definition_id,
        "name": name,
        "unknown_labels": [unknown_label],
        "rule_conflicts": rule_conflicts,
        "has_ambiguity": bool(unresolved_conflicts),
        "definition_digest": definition_digest,
        "measurement_digest": measurement_digest,
        "semantic_digest": semantic_digest,
    }


def _match_single_rule(
    value: Any,
    rule: Mapping[str, Any],
    *,
    wrap_interval: str | None,
    obs_unit: str | None,
) -> bool:
    kind = rule["kind"]
    if kind == "interval":
        fval = float(value)
        lo = rule["lower"]
        hi = rule["upper"]
        if lo is not None:
            if rule["lower_inclusive"]:
                if fval < float(lo):
                    return False
            elif fval <= float(lo):
                return False
        if hi is not None:
            if rule["upper_inclusive"]:
                if fval > float(hi):
                    return False
            elif fval >= float(hi):
                return False
        return True

    if kind == "periodic_interval":
        fval = float(value)
        lo = float(rule["lower"])
        hi = float(rule["upper"])
        lo_inc = bool(rule["lower_inclusive"])
        hi_inc = bool(rule["upper_inclusive"])
        if lo <= hi:
            ok_lo = (fval >= lo) if lo_inc else (fval > lo)
            ok_hi = (fval <= hi) if hi_inc else (fval < hi)
            return bool(ok_lo and ok_hi)
        # Wrapped interval crossing wrap boundary: value >=/> lo OR value <=/< hi
        ok_lo = (fval >= lo) if lo_inc else (fval > lo)
        ok_hi = (fval <= hi) if hi_inc else (fval < hi)
        return bool(ok_lo or ok_hi)

    if kind == "boolean":
        if isinstance(value, bool):
            return value in (rule["values"] or ())
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value in (0, 1):
            return bool(value) in (rule["values"] or ())
        return False

    # equals / in_set
    allowed = rule["values"] or ()
    if value in allowed:
        return True
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return any(str(v) == str(value) for v in allowed)
    return str(value) in {str(v) for v in allowed}


def classify_value(
    value: Any,
    normalized_definition: Mapping[str, Any],
    *,
    upstream_exclusion: str | None = None,
    source_unit: str | None = None,
) -> tuple[str | None, dict[str, int | None], str | None, list[str], float | None]:
    """Classify one observation value under a validated population definition.

    Returns ``(state_label, event_indicators_row, exclusion_reason, extra_flags, canonical_numeric_value)``.
    """
    event_mode = str(normalized_definition["event_mode"])
    other_label = str(normalized_definition["other_label"])
    unknown_label = str(normalized_definition["unknown_label"])
    include_other = bool(normalized_definition.get("include_other", event_mode == "exclusive"))
    overlap_policy = str(normalized_definition.get("overlap_policy", "ambiguous"))
    rules = list(normalized_definition["state_rules"])
    observable = normalized_definition["observable"]
    obs_unit = observable.get("unit")
    eff_src_unit = source_unit or observable.get("source_unit")
    periodic = bool(observable.get("periodic"))
    wrap_interval = observable.get("wrap_interval")
    obs_kind = str(observable["kind"])

    indicator_keys = (
        [str(normalized_definition["target_state"])]
        if event_mode == "binary"
        else [str(r["label"]) for r in rules]
    )
    null_indicators: dict[str, int | None] = {k: None for k in indicator_keys}

    def _numeric_or_none(v: Any) -> float | None:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        fv = float(v)
        return fv if math.isfinite(fv) else None

    if upstream_exclusion:
        return unknown_label, null_indicators, str(upstream_exclusion), [], _numeric_or_none(value)

    if value is None:
        return unknown_label, null_indicators, "missing_value", [], None

    # Cluster mapping application if configured
    eval_value = value
    if obs_kind == "cluster_assignment" and isinstance(observable.get("cluster_mapping"), Mapping):
        cmap = observable["cluster_mapping"]
        key = str(value)
        if key in cmap:
            eval_value = cmap[key]
        elif value in cmap:
            eval_value = cmap[value]

    # Check whether rules expect numeric values
    numeric_rules = any(r["kind"] in {"interval", "periodic_interval"} for r in rules)
    canonical_num: float | None = None
    if numeric_rules:
        if isinstance(eval_value, bool) or not isinstance(eval_value, (int, float)):
            return unknown_label, null_indicators, "non_numeric_value", [], None
        fval = float(eval_value)
        if not math.isfinite(fval):
            return unknown_label, null_indicators, "nonfinite_value", [], None
        if eff_src_unit is not None and obs_unit is not None and canonical_unit(eff_src_unit) != canonical_unit(obs_unit):
            fval = convert_unit(fval, eff_src_unit, obs_unit)
        if periodic:
            target_wrap = str(wrap_interval or "(-180,180]")
            if canonical_unit(obs_unit) == "rad":
                fval = convert_unit(
                    wrap_periodic_angle(convert_unit(fval, "rad", "deg"), wrap_interval=target_wrap),
                    "deg",
                    "rad",
                )
            else:
                fval = wrap_periodic_angle(fval, wrap_interval=target_wrap)
        eval_value = fval
        canonical_num = fval
    else:
        canonical_num = _numeric_or_none(eval_value)
        if isinstance(eval_value, float) and not math.isfinite(eval_value):
            return unknown_label, null_indicators, "nonfinite_value", [], None
        if isinstance(eval_value, str) and not eval_value.strip():
            return unknown_label, null_indicators, "missing_value", [], None
        if str(eval_value) == unknown_label:
            return unknown_label, null_indicators, "unknown_category_value", [], canonical_num

    matched_rules = [
        r for r in rules
        if _match_single_rule(eval_value, r, wrap_interval=wrap_interval, obs_unit=obs_unit)
    ]

    if event_mode == "overlapping":
        matched_labels = [str(r["label"]) for r in matched_rules]
        matched_set = set(matched_labels)
        indicators = {k: (1 if k in matched_set else 0) for k in indicator_keys}
        if len(matched_labels) == 0:
            state = other_label
        elif len(matched_labels) == 1:
            state = matched_labels[0]
        else:
            state = ",".join(matched_labels)
        return state, indicators, None, [], canonical_num

    if event_mode == "binary":
        target = str(normalized_definition["target_state"])
        is_pos = any(str(r["label"]) == target for r in matched_rules)
        return (
            target if is_pos else other_label,
            {target: 1 if is_pos else 0},
            None,
            [],
            canonical_num,
        )

    # exclusive mode
    if len(matched_rules) == 0:
        if include_other:
            return other_label, {k: 0 for k in indicator_keys}, None, [], canonical_num
        return unknown_label, null_indicators, "unmatched_category", [], canonical_num

    if len(matched_rules) == 1:
        lbl = str(matched_rules[0]["label"])
        return lbl, {k: (1 if k == lbl else 0) for k in indicator_keys}, None, [], canonical_num

    # Multiple exclusive rules matched
    if overlap_policy == "explicit_precedence":
        ordered = sorted(matched_rules, key=lambda r: int(r["priority"]))
        if int(ordered[0]["priority"]) < int(ordered[1]["priority"]):
            lbl = str(ordered[0]["label"])
            return (
                lbl,
                {k: (1 if k == lbl else 0) for k in indicator_keys},
                None,
                ["resolved_by_precedence"],
                canonical_num,
            )

    matched_ids = [str(r["rule_id"]) for r in matched_rules]
    return (
        unknown_label,
        null_indicators,
        "ambiguous_rule_overlap",
        ["ambiguous_rule_overlap", *[f"overlap_rule:{rid}" for rid in matched_ids]],
        canonical_num,
    )


def serialize_population_definition(definition: Mapping[str, Any]) -> dict[str, Any]:
    """Return a clean, reusable, JSON-serializable copy of a validated definition."""
    norm = (
        deepcopy(dict(definition))
        if definition.get("schema_version") == POPULATION_DEFINITION_SCHEMA and definition.get("definition_digest")
        else validate_population_definition(definition)
    )
    return norm
