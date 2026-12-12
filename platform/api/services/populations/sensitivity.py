"""Population definition sensitivity comparison (R2.23 / C2.23).

Strictly separates true semantic label reclassification on the common evaluable subset
from eligibility/denominator loss or gain. Renaming a state label alone yields
reclassified_count == 0 and eligibility_delta == 0. Never silently pools across
conditions, never invents local statistical occupancy estimates, and never emits
automatic best-state recommendations.
"""

from __future__ import annotations

from collections import Counter, defaultdict
import math
from typing import Any, Mapping

POPULATION_SENSITIVITY_SCHEMA = "bms.population_sensitivity.v1"


def _as_projection_dict(proj: Any) -> dict[str, Any]:
    if hasattr(proj, "to_dict") and callable(proj.to_dict):
        return dict(proj.to_dict())
    if isinstance(proj, Mapping):
        return dict(proj)
    raise TypeError("Expected PopulationProjectionResult or mapping")


def _build_label_equivalence_map(
    base_def: Mapping[str, Any] | None,
    alt_def: Mapping[str, Any] | None,
) -> tuple[dict[str, str], dict[str, str], bool]:
    """Build base_label -> alt_label equivalence map for pure label renames.

    Returns ``(base_to_alt_map, renamed_labels, is_semantically_identical_definition)``.
    """
    if not isinstance(base_def, Mapping) or not isinstance(alt_def, Mapping):
        return {}, {}, False

    base_rules = list(base_def.get("state_rules") or ())
    alt_rules = list(alt_def.get("state_rules") or ())
    alt_by_id = {str(r["rule_id"]): r for r in alt_rules if isinstance(r, Mapping) and r.get("rule_id")}
    alt_by_pred: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for r in alt_rules:
        if isinstance(r, Mapping) and r.get("predicate_digest"):
            alt_by_pred[str(r["predicate_digest"])].append(r)

    base_to_alt: dict[str, str] = {}
    used_alt_labels: set[str] = set()
    for br in base_rules:
        if not isinstance(br, Mapping):
            continue
        b_lbl = str(br.get("label" ) or "")
        b_id = str(br.get("rule_id") or "")
        b_pred = str(br.get("predicate_digest") or "")
        matched_alt: Mapping[str, Any] | None = None
        if b_id and b_id in alt_by_id:
            cand = alt_by_id[b_id]
            if not b_pred or str(cand.get("predicate_digest") or "") == b_pred:
                matched_alt = cand
        if matched_alt is None and b_pred and len(alt_by_pred.get(b_pred, ())) == 1:
            cand = alt_by_pred[b_pred][0]
            if str(cand.get("label") or "") not in used_alt_labels:
                matched_alt = cand
        if matched_alt is not None:
            a_lbl = str(matched_alt.get("label") or "")
            if b_lbl and a_lbl:
                base_to_alt[b_lbl] = a_lbl
                used_alt_labels.add(a_lbl)

    b_other = str(base_def.get("other_label", "Other"))
    a_other = str(alt_def.get("other_label", "Other"))
    base_to_alt.setdefault(b_other, a_other)

    b_unk = str(base_def.get("unknown_label", "Unknown"))
    a_unk = str(alt_def.get("unknown_label", "Unknown"))
    base_to_alt.setdefault(b_unk, a_unk)

    renames = {k: v for k, v in base_to_alt.items() if k != v}
    sem_same = bool(
        base_def.get("semantic_digest")
        and alt_def.get("semantic_digest")
        and str(base_def["semantic_digest"]) == str(alt_def["semantic_digest"])
    )
    return base_to_alt, renames, sem_same


def _extract_rows(proj: Mapping[str, Any]) -> tuple[dict[tuple[str, str], dict[str, Any]], list[tuple[str, str]]]:
    cols = proj.get("columns") or {}
    n = int(proj.get("row_count", 0))
    states = cols.get("states") or [None] * n
    groups = cols.get("groups") or ["all"] * n
    obs_ids = cols.get("observation_ids") or [str(i) for i in range(n)]
    excl = cols.get("exclusion_reasons") or [None] * n
    values = cols.get("values") or [None] * n
    source_ids = cols.get("source_ids") or ["unknown_source"] * n
    replica_ids = cols.get("replica_ids") or [None] * n
    indicators = cols.get("event_indicators") or {}
    unknown_labels = set(proj.get("unknown_labels") or ["Unknown"])
    defn = proj.get("definition")
    if isinstance(defn, Mapping) and defn.get("unknown_label"):
        unknown_labels.add(str(defn["unknown_label"]))
    event_mode = str(proj.get("event_mode", "exclusive"))

    rows_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    order: list[tuple[str, str]] = []
    for idx in range(n):
        grp = str(groups[idx]) if groups[idx] is not None else "all"
        oid = str(obs_ids[idx]) if obs_ids[idx] is not None else f"row_{idx}"
        key = (grp, oid)
        st = states[idx] if idx < len(states) else None
        ex = excl[idx] if idx < len(excl) else None
        val = values[idx] if idx < len(values) else None
        sid = str(source_ids[idx]) if idx < len(source_ids) and source_ids[idx] is not None else "unknown_source"
        rep = str(replica_ids[idx]) if idx < len(replica_ids) and replica_ids[idx] is not None else None
        ev_row = {
            str(k): (v[idx] if idx < len(v) else None)
            for k, v in indicators.items()
        }
        if event_mode == "overlapping":
            has_any_indicator = any(v is not None for v in ev_row.values())
            eligible = (ex is None) and has_any_indicator and (st not in unknown_labels)
        else:
            eligible = (ex is None) and (st is not None) and (st not in unknown_labels)
        rows_by_key[key] = {
            "group": grp,
            "observation_id": oid,
            "state": st,
            "exclusion_reason": ex,
            "value": val,
            "source_id": sid,
            "replica_id": rep,
            "event_indicators": ev_row,
            "eligible": eligible,
        }
        order.append(key)
    return rows_by_key, order


def _compare_toolkit_stats(
    base_stats: Mapping[str, Any] | None,
    alternate_stats: Mapping[str, Any] | None,
    label_map: Mapping[str, str],
) -> dict[str, Any] | None:
    """Summarize side-by-side differences between two Stats Toolkit state_occupancy runs.

    Never invents or estimates statistics locally — only surfaces exact differences
    between supplied Stats Toolkit outputs.
    """
    if not isinstance(base_stats, Mapping) or not isinstance(alternate_stats, Mapping):
        return None

    def _index_groups(payload: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
        out: dict[str, Mapping[str, Any]] = {}
        for grp in payload.get("groups") or ():
            if isinstance(grp, Mapping) and grp.get("group") is not None:
                out[str(grp["group"])] = grp
        return out

    def _state_frac(group_entry: Mapping[str, Any], state_label: str) -> dict[str, Any] | None:
        for st in group_entry.get("states") or ():
            if isinstance(st, Mapping) and str(st.get("state")) == state_label:
                iv = st.get("interval") if isinstance(st.get("interval"), Mapping) else {}
                return {
                    "fraction": st.get("fraction"),
                    "ci_low": iv.get("low", iv.get("lower")),
                    "ci_high": iv.get("high", iv.get("upper")),
                }
        return None

    b_groups = _index_groups(base_stats)
    a_groups = _index_groups(alternate_stats)
    all_groups = list(dict.fromkeys([*b_groups.keys(), *a_groups.keys()]))
    group_deltas: dict[str, dict[str, Any]] = {}
    for g in all_groups:
        bg = b_groups.get(g)
        ag = a_groups.get(g)
        if bg is None or ag is None:
            group_deltas[g] = {"comparable": False, "reason": "group_missing_in_one_run"}
            continue
        b_states = [str(s["state"]) for s in (bg.get("states") or ()) if isinstance(s, Mapping) and s.get("state") is not None]
        state_shifts: dict[str, dict[str, Any]] = {}
        for bs in b_states:
            mapped_as = label_map.get(bs, bs)
            bf = _state_frac(bg, bs)
            af = _state_frac(ag, mapped_as)
            delta = None
            if bf and af and isinstance(bf["fraction"], (int, float)) and isinstance(af["fraction"], (int, float)):
                delta = round(float(af["fraction"]) - float(bf["fraction"]), 12)
            state_shifts[bs] = {
                "base_state": bs,
                "alternate_state": mapped_as,
                "base_fraction": bf["fraction"] if bf else None,
                "alternate_fraction": af["fraction"] if af else None,
                "delta_fraction": delta,
                "base_interval": [bf["ci_low"], bf["ci_high"]] if bf else None,
                "alternate_interval": [af["ci_low"], af["ci_high"]] if af else None,
            }
        group_deltas[g] = {"comparable": True, "states": state_shifts}

    # Compare signed contrasts if present in both
    b_contrasts = {
        (str(c.get("left_group") or c.get("left")), str(c.get("right_group") or c.get("right")), str(c.get("state"))): c
        for c in (base_stats.get("contrasts") or ())
        if isinstance(c, Mapping)
    }
    a_contrasts = {
        (str(c.get("left_group") or c.get("left")), str(c.get("right_group") or c.get("right")), str(c.get("state"))): c
        for c in (alternate_stats.get("contrasts") or ())
        if isinstance(c, Mapping)
    }
    contrast_shifts: list[dict[str, Any]] = []
    for (lg, rg, b_st), bc in b_contrasts.items():
        a_st = label_map.get(b_st, b_st)
        ac = a_contrasts.get((lg, rg, a_st))
        b_diff = bc.get("difference")
        a_diff = ac.get("difference") if ac is not None else None
        shift = (
            round(float(a_diff) - float(b_diff), 12)
            if isinstance(b_diff, (int, float)) and isinstance(a_diff, (int, float))
            else None
        )
        contrast_shifts.append({
            "left_group": lg,
            "right_group": rg,
            "base_state": b_st,
            "alternate_state": a_st,
            "base_difference": b_diff,
            "alternate_difference": a_diff,
            "shift": shift,
        })

    return {
        "source": "stats_toolkit",
        "by_group": group_deltas,
        "contrasts": contrast_shifts,
    }


def compare_population_sensitivity(
    base_projection: Any,
    alternate_projection: Any,
    *,
    base_stats: Mapping[str, Any] | None = None,
    alternate_stats: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare two projections under different state definitions (R2.23 / C2.23).

    Strictly separates:
      - True reclassification on common eligible observations (``reclassified_count``)
      - Eligibility / denominator loss or gain (``eligibility_delta``, ``lost_eligibility_count``, ``gained_eligibility_count``)
      - Pure label renames (``renamed_only_count``, yielding ``reclassified_count == 0`` and ``eligibility_delta == 0``).
    """
    base = _as_projection_dict(base_projection)
    alt = _as_projection_dict(alternate_projection)
    base_def = base.get("definition") if isinstance(base.get("definition"), Mapping) else None
    alt_def = alt.get("definition") if isinstance(alt.get("definition"), Mapping) else None

    label_map, label_renames, sem_same = _build_label_equivalence_map(base_def, alt_def)
    base_rows, base_order = _extract_rows(base)
    alt_rows, alt_order = _extract_rows(alt)

    all_keys = list(dict.fromkeys([*base_order, *alt_order]))
    event_mode_base = str(base.get("event_mode", "exclusive"))
    event_mode_alt = str(alt.get("event_mode", "exclusive"))

    common_eligible_count = 0
    unchanged_count = 0
    renamed_only_count = 0
    reclassified_count = 0
    reclassified_ids: list[str] = []

    lost_eligibility_count = 0
    lost_ids: list[str] = []
    lost_by_reason: Counter[str] = Counter()

    gained_eligibility_count = 0
    gained_ids: list[str] = []
    gained_by_reason: Counter[str] = Counter()

    both_ineligible_count = 0

    raw_transition: dict[str, Counter[str]] = defaultdict(Counter)
    canonical_transition: dict[str, Counter[str]] = defaultdict(Counter)
    common_base_counts: Counter[str] = Counter()
    common_alt_counts: Counter[str] = Counter()

    base_full_state_counts: Counter[str] = Counter()
    base_full_excl_counts: Counter[str] = Counter()
    alt_full_state_counts: Counter[str] = Counter()
    alt_full_excl_counts: Counter[str] = Counter()

    def _new_bucket() -> dict[str, Any]:
        return {
            "common_eligible_count": 0,
            "unchanged_count": 0,
            "renamed_only_count": 0,
            "reclassified_count": 0,
            "lost_eligibility_count": 0,
            "gained_eligibility_count": 0,
            "both_ineligible_count": 0,
            "base_eligible_count": 0,
            "alternate_eligible_count": 0,
            "lost_by_reason": Counter(),
            "gained_by_reason": Counter(),
            "transition_matrix": defaultdict(Counter),
        }

    by_group: dict[str, dict[str, Any]] = defaultdict(_new_bucket)
    by_source: dict[str, dict[str, Any]] = defaultdict(_new_bucket)
    by_replica: dict[str, dict[str, Any]] = defaultdict(_new_bucket)

    values_compared = 0
    values_identical = True

    for key in all_keys:
        grp, oid = key
        brow = base_rows.get(key)
        arow = alt_rows.get(key)
        src_id = (
            str(brow["source_id"]) if brow is not None
            else (str(arow["source_id"]) if arow is not None else "unknown_source")
        )
        rep_id = (
            brow["replica_id"] if (brow is not None and brow["replica_id"] is not None)
            else (arow["replica_id"] if arow is not None else None)
        )
        rep_key = f"{grp}::{rep_id}" if rep_id is not None else None

        b_elig = bool(brow and brow["eligible"])
        a_elig = bool(arow and arow["eligible"])

        if brow is not None:
            if b_elig:
                base_full_state_counts[str(brow["state"])] += 1
                by_group[grp]["base_eligible_count"] += 1
                by_source[src_id]["base_eligible_count"] += 1
                if rep_key:
                    by_replica[rep_key]["base_eligible_count"] += 1
            else:
                base_full_excl_counts[str(brow["exclusion_reason"] or "unknown")] += 1
        if arow is not None:
            if a_elig:
                alt_full_state_counts[str(arow["state"])] += 1
                by_group[grp]["alternate_eligible_count"] += 1
                by_source[src_id]["alternate_eligible_count"] += 1
                if rep_key:
                    by_replica[rep_key]["alternate_eligible_count"] += 1
            else:
                alt_full_excl_counts[str(arow["exclusion_reason"] or "unknown")] += 1

        if brow is not None and arow is not None:
            bv, av = brow["value"], arow["value"]
            if bv is not None and av is not None:
                values_compared += 1
                if not (math.isfinite(float(bv)) and math.isfinite(float(av)) and abs(float(bv) - float(av)) <= 1e-12):
                    values_identical = False
            elif (bv is None) != (av is None):
                values_identical = False

        if b_elig and a_elig:
            assert brow is not None and arow is not None
            common_eligible_count += 1
            by_group[grp]["common_eligible_count"] += 1
            by_source[src_id]["common_eligible_count"] += 1
            if rep_key:
                by_replica[rep_key]["common_eligible_count"] += 1

            b_state = str(brow["state"])
            a_state = str(arow["state"])
            common_base_counts[b_state] += 1
            common_alt_counts[a_state] += 1
            raw_transition[b_state][a_state] += 1
            by_group[grp]["transition_matrix"][b_state][a_state] += 1
            by_source[src_id]["transition_matrix"][b_state][a_state] += 1
            if rep_key:
                by_replica[rep_key]["transition_matrix"][b_state][a_state] += 1

            if event_mode_base == "overlapping" and event_mode_alt == "overlapping":
                b_ind = brow["event_indicators"]
                a_ind = arow["event_indicators"]
                mapped_b = {label_map.get(k, k): v for k, v in b_ind.items()}
                same_semantic = mapped_b == a_ind
                same_raw = b_ind == a_ind
                mapped_b_state = ",".join(label_map.get(p, p) for p in b_state.split(","))
            else:
                mapped_b_state = label_map.get(b_state, b_state)
                same_semantic = mapped_b_state == a_state
                same_raw = b_state == a_state
            canonical_transition[mapped_b_state][a_state] += 1

            if not same_semantic:
                reclassified_count += 1
                reclassified_ids.append(oid)
                by_group[grp]["reclassified_count"] += 1
                by_source[src_id]["reclassified_count"] += 1
                if rep_key:
                    by_replica[rep_key]["reclassified_count"] += 1
            elif not same_raw:
                renamed_only_count += 1
                by_group[grp]["renamed_only_count"] += 1
                by_source[src_id]["renamed_only_count"] += 1
                if rep_key:
                    by_replica[rep_key]["renamed_only_count"] += 1
            else:
                unchanged_count += 1
                by_group[grp]["unchanged_count"] += 1
                by_source[src_id]["unchanged_count"] += 1
                if rep_key:
                    by_replica[rep_key]["unchanged_count"] += 1
        elif b_elig and not a_elig:
            lost_eligibility_count += 1
            lost_ids.append(oid)
            reason = str(arow["exclusion_reason"] or "unknown") if arow is not None else "absent_in_alternate"
            lost_by_reason[reason] += 1
            by_group[grp]["lost_eligibility_count"] += 1
            by_group[grp]["lost_by_reason"][reason] += 1
            by_source[src_id]["lost_eligibility_count"] += 1
            by_source[src_id]["lost_by_reason"][reason] += 1
            if rep_key:
                by_replica[rep_key]["lost_eligibility_count"] += 1
                by_replica[rep_key]["lost_by_reason"][reason] += 1
        elif not b_elig and a_elig:
            gained_eligibility_count += 1
            gained_ids.append(oid)
            reason = str(brow["exclusion_reason"] or "unknown") if brow is not None else "absent_in_base"
            gained_by_reason[reason] += 1
            by_group[grp]["gained_eligibility_count"] += 1
            by_group[grp]["gained_by_reason"][reason] += 1
            by_source[src_id]["gained_eligibility_count"] += 1
            by_source[src_id]["gained_by_reason"][reason] += 1
            if rep_key:
                by_replica[rep_key]["gained_eligibility_count"] += 1
                by_replica[rep_key]["gained_by_reason"][reason] += 1
        else:
            both_ineligible_count += 1
            by_group[grp]["both_ineligible_count"] += 1
            by_source[src_id]["both_ineligible_count"] += 1
            if rep_key:
                by_replica[rep_key]["both_ineligible_count"] += 1

    base_eligible_count = common_eligible_count + lost_eligibility_count
    alternate_eligible_count = common_eligible_count + gained_eligibility_count
    eligibility_delta = alternate_eligible_count - base_eligible_count

    def _finalize_buckets(raw_map: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for bk in sorted(raw_map.keys()):
            item = raw_map[bk]
            out[bk] = {
                "common_eligible_count": item["common_eligible_count"],
                "unchanged_count": item["unchanged_count"],
                "renamed_only_count": item["renamed_only_count"],
                "reclassified_count": item["reclassified_count"],
                "lost_eligibility_count": item["lost_eligibility_count"],
                "gained_eligibility_count": item["gained_eligibility_count"],
                "both_ineligible_count": item["both_ineligible_count"],
                "base_eligible_count": item["base_eligible_count"],
                "alternate_eligible_count": item["alternate_eligible_count"],
                "eligibility_delta": item["alternate_eligible_count"] - item["base_eligible_count"],
                "lost_by_reason": dict(sorted(item["lost_by_reason"].items())),
                "gained_by_reason": dict(sorted(item["gained_by_reason"].items())),
                "transition_matrix": {
                    sk: dict(sorted(tc.items())) for sk, tc in sorted(item["transition_matrix"].items())
                },
            }
        return out

    warnings: list[str] = []
    # R2.23: Cluster labels from separate fits are not shared state identities without mapping
    if isinstance(base_def, Mapping) and isinstance(alt_def, Mapping):
        b_obs = base_def.get("observable") or {}
        a_obs = alt_def.get("observable") or {}
        if b_obs.get("kind") == "cluster_assignment" or a_obs.get("kind") == "cluster_assignment":
            b_fit = b_obs.get("cluster_fit_id")
            a_fit = a_obs.get("cluster_fit_id")
            if b_fit != a_fit and not (b_obs.get("cluster_mapping") or a_obs.get("cluster_mapping")):
                warnings.append("cluster_labels_from_separate_fits_unmapped")

    # Check conditions from mapping_diagnostics so we never silently pool across conditions
    b_diag = base.get("mapping_diagnostics") if isinstance(base.get("mapping_diagnostics"), Mapping) else {}
    a_diag = alt.get("mapping_diagnostics") if isinstance(alt.get("mapping_diagnostics"), Mapping) else {}
    conditions_by_group = dict(b_diag.get("conditions_by_group") or {})
    for gk, conds in (a_diag.get("conditions_by_group") or {}).items():
        existing = set(conditions_by_group.get(gk) or ())
        existing.update(conds or ())
        conditions_by_group[gk] = sorted(existing)
    distinct_conditions = sorted({c for conds in conditions_by_group.values() for c in (conds or ())})
    if len(distinct_conditions) > 1:
        warnings.append("distinct_conditions_preserved_not_pooled")

    same_measurement = bool(
        isinstance(base_def, Mapping)
        and isinstance(alt_def, Mapping)
        and base_def.get("measurement_digest")
        and base_def.get("measurement_digest") == alt_def.get("measurement_digest")
    )
    reused_measured_values = bool((same_measurement or values_compared > 0) and values_identical)
    is_pure_label_rename = bool(
        (sem_same or bool(label_renames))
        and reclassified_count == 0
        and eligibility_delta == 0
        and lost_eligibility_count == 0
        and gained_eligibility_count == 0
        and bool(label_renames)
    )

    stats_cmp = _compare_toolkit_stats(base_stats, alternate_stats, label_map)

    return {
        "schema_version": POPULATION_SENSITIVITY_SCHEMA,
        "base_definition_digest": base.get("definition_digest"),
        "alternate_definition_digest": alt.get("definition_digest"),
        "reused_measured_values": reused_measured_values,
        "exploratory": bool(alt_def.get("exploratory", False)) if isinstance(alt_def, Mapping) else False,
        "is_pure_label_rename": is_pure_label_rename,
        "label_renames": dict(sorted(label_renames.items())),
        "renamed_only_count": renamed_only_count,
        "total_aligned_observations": len(all_keys),
        "common_eligible_count": common_eligible_count,
        "unchanged_count": unchanged_count,
        "reclassified_count": reclassified_count,
        "reclassified_observation_ids": reclassified_ids,
        "lost_eligibility_count": lost_eligibility_count,
        "lost_observation_ids": lost_ids,
        "lost_by_reason": dict(sorted(lost_by_reason.items())),
        "gained_eligibility_count": gained_eligibility_count,
        "gained_observation_ids": gained_ids,
        "gained_by_reason": dict(sorted(gained_by_reason.items())),
        "both_ineligible_count": both_ineligible_count,
        "base_eligible_count": base_eligible_count,
        "alternate_eligible_count": alternate_eligible_count,
        "eligibility_delta": eligibility_delta,
        "transition_matrix": {sk: dict(sorted(tc.items())) for sk, tc in sorted(raw_transition.items())},
        "canonical_transition_matrix": {
            sk: dict(sorted(tc.items())) for sk, tc in sorted(canonical_transition.items())
        },
        "common_evaluable_subset": {
            "count": common_eligible_count,
            "base_counts_by_state": dict(sorted(common_base_counts.items())),
            "alternate_counts_by_state": dict(sorted(common_alt_counts.items())),
            "reclassified_count": reclassified_count,
        },
        "full_denominators": {
            "base": {
                "total_count": len(base_rows),
                "eligible_count": base_eligible_count,
                "excluded_count": len(base_rows) - base_eligible_count,
                "counts_by_state": dict(sorted(base_full_state_counts.items())),
                "excluded_by_reason": dict(sorted(base_full_excl_counts.items())),
            },
            "alternate": {
                "total_count": len(alt_rows),
                "eligible_count": alternate_eligible_count,
                "excluded_count": len(alt_rows) - alternate_eligible_count,
                "counts_by_state": dict(sorted(alt_full_state_counts.items())),
                "excluded_by_reason": dict(sorted(alt_full_excl_counts.items())),
            },
        },
        "by_group": _finalize_buckets(by_group),
        "by_source": _finalize_buckets(by_source),
        "by_replica": _finalize_buckets(by_replica),
        "conditions_by_group": conditions_by_group,
        "pooled_across_conditions": False,
        "automatic_recommendation": None,
        "stats_comparison": stats_cmp,
        "stats_comparison_status": "available" if stats_cmp is not None else "not_provided",
        "warnings": warnings,
    }
