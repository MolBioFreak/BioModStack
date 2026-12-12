"""Pure, source-backed liquid settings. No hardware, persistence or admission policy."""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path

SOURCE_PATH = Path(__file__).with_name("schemas") / "bioxp_liquid_classes.json"
# Fields are independent scientific choices; lists (segments/correction points) are atomic.
FIELDS = frozenset("""target_volume_ul commanded_corrected_aspiration_ul aspirate_speed_ul_s
blowout_leading_air_gap_ul carry_trailing_air_gap_ul dispense_segments aspiration_delay_ms
 dispense_delay_ms air_gap_aspiration_speed_ul_s separate_carry_dispense_speed_ul_s
separate_blowout_dispense_speed_ul_s conditioning_volume_ul immersion_depth_mm retract_speed_mm_s
slope cutoff_speed_ul_s start_speed_ul_s excess_volume_ul excess_destination dispense_volume_ul
number_of_dispenses number_back_to_source retract_distance_mm aspiration_top_speed_ul_s
 dispense_top_speed_ul_s reaspiration_volume_ul dispense_to_reaspiration_delay_ms slope_n1 slope_n2
contact_mode dispense_speed_ul_s final_empty_tip search_speed_mm_s tracking touch_off lld
pressure_streaming backlash_increments correction_points calibration_function channels tip_profile_id
head_reference tip_policy selected_correction""".split())


def source_catalog_text() -> str:
    """Original bytes decoded UTF-8, including numeric spelling and source nulls."""
    return SOURCE_PATH.read_text(encoding="utf-8")


def load_source_catalog() -> dict:
    return json.loads(source_catalog_text())


def starter_profiles() -> list[dict]:
    """Source tip identity, deliberately not invented calibration/native support."""
    profiles = {}
    for entry in starter_entries():
        context = entry["context"]
        identity = context["tip_profile_id"]
        tip = entry["source"].get("tip", {})
        profiles.setdefault(identity, {
            "id": identity, "revision": 1, "generation": context["generation"],
            "family": tip.get("family", "Tecan LiHa disposable tips (DiTis)"),
            "nominal_capacity_ul": tip.get("nominal_capacity_ul", entry["source"].get("tip_size_without_filter_ul")),
            "filter_type": context["filter_type"], "source_variants": [],
            "native_addressing": None, "vessel_geometry": None, "dead_volume_ul": None,
            "tip_geometry": None, "tool_offsets": None, "rack_geometry": None,
            "adapter_support": "unknown", "consumable_fit": "unknown",
            "qualification": "not BioXP-qualified"})["source_variants"].append(entry["id"])
    return [profiles[key] for key in sorted(profiles)]


def recipe_accounting(settings: dict) -> dict:
    """Derived planning quantities, not manufacturer aggregate or measured delivery.

    Source return count and conditioning volume remain independent. An unknown
    member leaves the derived total unknown; no missing member is assumed zero.
    """
    def number(key):
        value = settings.get(key)
        try:
            result = Decimal(str(value))
            return result if not isinstance(value, bool) and result.is_finite() and result >= 0 else None
        except (InvalidOperation, ValueError):
            return None

    count, aliquot = number("number_of_dispenses"), number("dispense_volume_ul")
    back, conditioning = number("number_back_to_source"), number("conditioning_volume_ul")
    samples = count * aliquot if count is not None and count == count.to_integral_value() and aliquot is not None else None
    returns = back * conditioning if back is not None and back == back.to_integral_value() and conditioning is not None else None
    excess = number("excess_volume_ul")
    def text(value):
        return format(value, "f") if value is not None else None
    return {"basis": "derived intended-liquid accounting; not measured liquid or a source aggregate",
            "sample_liquid_ul": text(samples), "conditioning_return_ul": text(returns),
            "reserved_excess_ul": text(excess),
            "planned_loaded_liquid_ul": text(samples + returns + excess) if samples is not None and returns is not None and excess is not None else None,
            "commanded_corrected_aspiration_ul": deepcopy(settings.get("commanded_corrected_aspiration_ul")),
            "leading_air_ul": deepcopy(settings.get("blowout_leading_air_gap_ul")),
            "trailing_air_ul": deepcopy(settings.get("carry_trailing_air_gap_ul")),
            "dispense_segments": deepcopy(settings.get("dispense_segments")),
            "excess_destination": deepcopy(settings.get("excess_destination")),
            "reaspiration_volume_ul": deepcopy(settings.get("reaspiration_volume_ul")),
            "dispense_to_reaspiration_delay_ms": deepcopy(settings.get("dispense_to_reaspiration_delay_ms")),
            "final_empty_tip": deepcopy(settings.get("final_empty_tip"))}


# Starting values for settings the recipe tables leave unreported. They are
# editable defaults, never measured performance; each filled field is listed in
# settings_defaults_applied with its basis.
# - T200/T1000: middle of the Tecan 399156 V1.0 p3 "Parameters" ranges.
# - T50/T10: Tecan p3 says small volumes (<25 uL) need low speeds but publishes
#   no small-tip values, so these follow Opentrons' published water defaults for
#   its 50 uL / 20 uL air-displacement pipettes (cross-check, not Cavro data),
#   with the Tecan 30 uL/s air-gap floor. Approved by the operator 2026-10-29.
GUIDELINE_SOURCE = {"document": "399156 V1.0", "pdf_page": 3, "table": "Parameters (single dispense)",
                    "url": "https://www.tecan.com/hubfs/HubDB/Te-DocDB/pdf/QG_Pipetting_with_the_ADP_399156_V1-0.pdf"}
SMALL_TIP_SOURCE = {"cross_check": "Opentrons water liquid class (flex_1channel_50) and OT-2 P20 GEN2 default flow rates",
                    "url": "https://docs.opentrons.com/python-api/pipettes/characteristics/",
                    "tecan_note": "399156 p3: low speeds are needed when pipetting small volumes (<25 uL)"}
GUIDELINE_RANGES = {"air_gap_aspiration_speed_ul_s": (30, 70), "aspirate_speed_ul_s": (20, 200),
                    "dispense_speed_ul_s": (250, 600), "aspiration_delay_ms": (200, 1000)}
SMALL_TIP_DEFAULTS = {
    10: {"aspirate_speed_ul_s": 10, "dispense_speed_ul_s": 20, "air_gap_aspiration_speed_ul_s": 30, "aspiration_delay_ms": 200},
    50: {"aspirate_speed_ul_s": 20, "dispense_speed_ul_s": 50, "air_gap_aspiration_speed_ul_s": 30, "aspiration_delay_ms": 200},
}


def guideline_defaults(settings: dict, capacity, mode: str) -> dict:
    """Editable starting values for unreported single-dispense settings."""
    if mode != "single-dispense":
        return {}
    small = SMALL_TIP_DEFAULTS.get(int(capacity)) if capacity is not None else None
    applied = {}
    for key, (low, high) in GUIDELINE_RANGES.items():
        if settings.get(key) is not None:
            continue
        if key == "dispense_speed_ul_s" and settings.get("dispense_segments"):
            continue  # segmented recipes carry their own published dispense speeds
        if small:
            value, basis = small[key], {"basis": "small_tip_default", **SMALL_TIP_SOURCE}
        else:
            value, basis = (low + high) // 2, {"basis": "guideline_default", "range": [low, high], **GUIDELINE_SOURCE}
        settings[key] = value
        applied[key] = {"value": value, **basis}
    # One dispense of the whole commanded displacement at the dispense speed.
    corrected = settings.get("commanded_corrected_aspiration_ul")
    if not settings.get("dispense_segments") and corrected is not None and settings.get("dispense_speed_ul_s") is not None:
        settings["dispense_segments"] = [{"source_heading": "Single dispense (default)", "volume_ul": corrected,
                                          "speed_ul_s": settings["dispense_speed_ul_s"], "evidence": "default"}]
        applied["dispense_segments"] = {"value": deepcopy(settings["dispense_segments"]),
                                        "basis": "single_segment_default",
                                        "note": "Whole commanded displacement in one dispense at the dispense speed."}
    return applied


def starter_entries() -> list[dict]:
    catalog = load_source_catalog()
    entries = []
    variants = [(c, v, 8 if group == "single_dispense_variants" else 9)
                for c in catalog["classes"]
                for group in ("single_dispense_variants", "multi_dispense_variants")
                for v in c[group]]
    variants += [(catalog["classes"][0], v, 6)
                 for v in catalog["supplementary_water_performance_points"]]
    for family, variant, page in variants:
        tip = variant.get("tip", {})
        capacity = tip.get("nominal_capacity_ul", variant.get("tip_size_without_filter_ul"))
        context = {"generation": "original ADP", "tip_profile_id": f"tecan-liha-T{capacity}",
                   "filter_type": tip.get("filter_type", variant.get("tip_filter_type")),
                   "mode": variant["mode"], "recipe_context": f"399156-V1.0-p{page}"}
        if page == 9:
            context.update(aliquot_volume_ul=variant["dispense_volume_ul"],
                           sample_count=variant["number_of_dispenses"])
        else:
            context["target_volume_ul"] = variant["target_volume_ul"]
        settings = {k: deepcopy(v) for k, v in variant.items() if k in FIELDS}
        settings.update(deepcopy(variant.get("unreported_parameters", {})))
        applied = guideline_defaults(settings, capacity, variant["mode"])
        entries.append({"schema": "bms.bioxp-liquid-class.v1", "id": variant["id"],
                        "revision": family["revision"], "family_id": family["id"],
                        "label": family["label"], "context": context, "settings": settings,
                        "source": deepcopy(variant), "provenance_kind": "manufacturer",
                        "qualification": "not BioXP-qualified",
                        **({"settings_defaults_applied": applied} if applied else {})})
    return entries


def _context_mismatches(entry: dict | None, context: dict) -> dict[str, dict]:
    if not entry or not isinstance(entry.get("context"), dict):
        return {"context": {"declared": None, "requested": deepcopy(context)}}
    required = {"generation", "tip_profile_id", "filter_type", "mode", "recipe_context"}
    required |= ({"aliquot_volume_ul", "sample_count"} if context.get("mode") == "multi-dispense"
                 else {"target_volume_ul"})
    declared = entry["context"]
    mismatches: dict[str, dict] = {}
    for key in sorted(required - declared.keys()):
        mismatches[key] = {"declared": None, "requested": deepcopy(context.get(key))}

    def same(key, value):
        if key not in context:
            return False
        if key in {'target_volume_ul', 'aliquot_volume_ul', 'sample_count'}:
            if isinstance(value, bool) or isinstance(context[key], bool):
                return False
            try:
                left, right = Decimal(str(value)), Decimal(str(context[key]))
                return left.is_finite() and right.is_finite() and left == right
            except (InvalidOperation, ValueError):
                return False
        return context[key] == value

    for key, value in declared.items():
        if key == "composition":
            continue
        if not same(key, value):
            mismatches[key] = {"declared": deepcopy(value), "requested": deepcopy(context.get(key))}
    return mismatches


def _matches(entry: dict | None, context: dict) -> bool:
    return not _context_mismatches(entry, context)


def _available_measured_points_ul(entry: dict) -> list[int | float]:
    declared = entry.get("context") if isinstance(entry.get("context"), dict) else {}
    tip_profile = declared.get("tip_profile_id")
    mode = declared.get("mode")
    if mode != "single-dispense" or not tip_profile:
        return []
    entries = starter_entries()
    family_id = entry.get("family_id")
    if not family_id and entry.get("id"):
        matched = next((e for e in entries if e.get("id") == entry["id"]), None)
        if matched:
            family_id = matched.get("family_id")
    candidates = [
        e for e in entries
        if e["context"].get("mode") == mode
        and e["context"].get("tip_profile_id") == tip_profile
        and (family_id is None or e.get("family_id") == family_id)
        and e["context"].get("target_volume_ul") is not None
    ]
    points = sorted({e["context"]["target_volume_ul"] for e in candidates}, key=lambda v: Decimal(str(v)))
    return points


def _context_mismatch_issue(kind: str, entry: dict, context: dict) -> dict:
    mismatches = _context_mismatches(entry, context)
    entry_id = entry.get("id") or kind
    label = "Liquid class" if kind == "class" else "Water fallback"
    detail_parts = [
        f"{field} (class has {vals['declared']!r}, liquid.context has {vals['requested']!r})"
        for field, vals in mismatches.items()
    ]
    message = (
        f"{label} {entry_id!r} context mismatch on {', '.join(detail_parts)}; "
        "no interpolation performed."
    )
    issue: dict = {
        "code": "liquid_context_mismatch",
        "category": "advisory",
        "path": f"/{kind}",
        "entry_id": entry_id,
        "mismatches": mismatches,
        "message": message,
    }
    if "target_volume_ul" in mismatches:
        points = _available_measured_points_ul(entry)
        declared_vol = mismatches["target_volume_ul"]["declared"]
        requested_vol = mismatches["target_volume_ul"]["requested"]
        if points:
            issue["available_measured_points_ul"] = points
            message += f" Available measured points for this class/tip: {points} uL."
        if declared_vol is not None:
            message += (
                f" To apply proportional volume scaling, keep liquid.context.target_volume_ul at the class's "
                f"measured volume ({declared_vol} uL) and set the transfer step's volume_ul to "
                f"{requested_vol if requested_vol is not None else 'your target volume'}."
            )
        issue["message"] = message
    return issue


def resolve_liquid_settings(requested: dict, *, liquid_class: dict | None = None,
                            water: dict | None = None, context: dict) -> dict:
    """Omission inherits; explicit null/blank/invalid never does. Findings are advisory.

    context.applicable_fields optionally narrows the scientific field inventory. Without
    it only fields present in the selected class/Water/request are considered applicable.
    Source nulls remain unresolved evidence, not explicit user choices or numeric zero.
    """
    requested = deepcopy(requested)
    issues, records, substitutions, resolved = [], {}, [], {}
    class_ok, water_ok = _matches(liquid_class, context), _matches(water, context)
    for kind, entry, matches in (("class", liquid_class, class_ok), ("water", water, water_ok)):
        if entry and not matches:
            issues.append(_context_mismatch_issue(kind, entry, context))
    cls = liquid_class.get("settings", {}) if class_ok and liquid_class else {}
    wat = water.get("settings", {}) if water_ok and water else {}
    authored = (liquid_class or {}).get("authored_settings", {}) if class_ok else {}
    if not isinstance(authored, dict):
        authored = {}
    applicable = set(context.get("applicable_fields", set(cls) | set(wat) | set(requested) | set(authored)))
    for field in sorted(set(requested) | applicable):
        present = field in requested
        source, ref, found, value = "unspecified", None, False, None
        if present:
            source, found, value = "requested", True, requested[field]
        elif field in applicable and field in authored:
            source, ref, found, value = "liquid_class", liquid_class, True, authored[field]
        elif field in applicable and field in cls and (cls[field] is not None or
                (liquid_class or {}).get("provenance_kind") != "manufacturer"):
            source, ref, found, value = "liquid_class", liquid_class, True, cls[field]
        elif field != "selected_correction" and field in applicable and field in wat and wat[field] is not None:
            source, ref, found, value = "water", water, True, wat[field]
        if found:
            resolved[field] = deepcopy(value)
        reference = ({"id": ref.get("id"), "revision": ref.get("revision"),
                      "provenance_kind": ref.get("provenance_kind", "authored")}
                     if ref else None)
        record = {"requested": {"present": present},
                  "resolved": {"present": found, "source": source, "reference": reference},
                  "emitted": {"status": "not_emitted"}, "applied": {"status": "unknown"}}
        if present:
            record["requested"]["value"] = deepcopy(requested[field])
        if found:
            record["resolved"]["value"] = deepcopy(value)
        if field in cls:
            record["class_value"] = deepcopy(cls[field])
            record["authorship"] = {"status": "authored" if field in authored else
                "legacy_unknown" if "authored_settings" not in (liquid_class or {}) else "inherited"}
        if field in authored:
            record["authored_value"] = deepcopy(authored[field])
        if source == "water":
            substitutions.append({"field": field, "requested_present": False,
                                  "value": deepcopy(value), "water": reference,
                                  "context": deepcopy((water or {})["context"])})
        if not found:
            issues.append({"code": "liquid_value_unknown", "category": "advisory",
                           "path": "/" + field, "message": "No defined value in matching class or Water."})
        elif field.endswith(("_ul", "_ul_s", "_ms", "_mm", "_mm_s")):
            try:
                number = Decimal(str(value))
                valid = not isinstance(value, bool) and number.is_finite() and number >= 0
            except (InvalidOperation, ValueError):
                valid = False
            if not valid:
                issues.append({"code": "explicit_liquid_value_invalid", "category": "advisory",
                               "path": "/" + field, "message": "Explicit value retained without Water replacement."})
        records[field] = record
    return {"requested": requested, "resolved": resolved, "fields": records,
            "water_substitutions": substitutions, "issues": issues}


def record_liquid_application(resolution: dict, *, emitted: dict | None = None,
                              applied: dict | None = None) -> dict:
    """Attach actual emitter/outcome records keyed by field; never infer application."""
    result = deepcopy(resolution)
    for phase, values in (("emitted", emitted or {}), ("applied", applied or {})):
        for field, value in values.items():
            result["fields"].setdefault(field, {"requested": {"present": False},
                                               "resolved": {"present": False},
                                               "emitted": {"status": "not_emitted"},
                                               "applied": {"status": "unknown"}})[phase] = deepcopy(value)
    return result
