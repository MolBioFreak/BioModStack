"""Durable selection-based conformational population analysis runner (R2.14 / R2.15).

All statistical state-occupancy, uncertainty-interval, weighting, reconciliation,
and contrast computations delegate strictly to Stats Toolkit
`descriptive.state_occupancy` (inline <=10,000 rows, columnar Parquet >10,000 rows).
This module NEVER implements local occupancy/contrast/CI statistics.
"""

from __future__ import annotations

import asyncio
import csv
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import importlib
import inspect
import io
import json
import math
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import load_only

from database import AnalysisRun, Design, Job
from paths import resolve_allowed_path, to_allowed_relative
from services import stats_toolkit_client
from services.stats_toolkit_client import (
    DEFAULT_INLINE_VECTOR_CAP,
    STATE_OCCUPANCY_TOOL_ID,
    STATS_TOOLKIT_UNAVAILABLE_REASON,
    StatsToolkitUnavailableError,
)

CONFORMATIONAL_POPULATION_ANALYSIS = "conformational_population"
POPULATION_PROJECTION_SCHEMA = "bms.population_projection.v1"
INLINE_RESULT_MAX_BYTES = 64 * 1024
TOOLKIT_RECEIPT_FILENAME = "toolkit_receipt.json"
DIRECT_OBSERVATIONS_PARQUET_FILENAME = "input_observations.parquet"

_VALID_SAMPLING_BASES = frozenset({"independent", "paired", "nested", "time_series", "weighted", "unknown"})
_VALID_EVENT_MODES = frozenset({"binary", "exclusive", "overlapping"})
_VALID_UNITS_OF_INDEPENDENCE = frozenset({"observation", "parent", "paired_unit", "replica", "block", "unknown"})
_VALID_INTERVAL_METHODS = frozenset(
    {
        "auto",
        "none",
        "wilson",
        "newcombe_wilson",
        "paired_unit_bootstrap",
        "nested_unit_bootstrap",
        "replica_bootstrap",
        "block_bootstrap",
    }
)
_OBSERVATION_STRING_COLUMNS = (
    "states",
    "groups",
    "observation_ids",
    "unit_ids",
    "pair_ids",
    "replica_ids",
    "segment_ids",
    "exclusion_reasons",
    "source_ids",
    "candidate_refs",
)
_OBSERVATION_FLOAT_COLUMNS = (
    "times",
    "durations",
    "interval_starts",
    "interval_ends",
    "weights",
    "values",
)
_OBSERVATION_LIST_COLUMNS = ("additional_flags",)
_OBSERVATION_INT_COLUMNS = ("model_numbers",)
_TOOLKIT_SINGLE_COLUMN_ROLES = frozenset(
    {
        "states",
        "groups",
        "observation_ids",
        "unit_ids",
        "pair_ids",
        "replica_ids",
        "segment_ids",
        "exclusion_reasons",
        "times",
        "durations",
        "interval_starts",
        "interval_ends",
        "weights",
        "values",
        "additional_flags",
    }
)
_TOOLKIT_SCALAR_PARAM_KEYS = (
    "sampling_basis",
    "event_mode",
    "unit_of_independence",
    "target_state",
    "categories",
    "unknown_labels",
    "group_order",
    "requested_count",
    "requested_counts_by_group",
    "replica_aggregation",
    "max_time_gap",
    "time_unit",
    "weight_source",
    "weight_normalization",
    "missing_weight_policy",
    "contrasts",
    "interval_method",
    "alpha",
    "n_resamples",
    "seed",
    "block_size",
    "block_duration",
    "sensitivity_block_sizes",
    "sensitivity_block_durations",
    "confirmatory_family",
)

# Process-local registry for coalesced in-flight sync executions (detached from caller cancellation).
_INFLIGHT_TASKS: dict[str, asyncio.Task[Any]] = {}
_PENDING_DIRECT_OBSERVATIONS: dict[str, dict[str, Any]] = {}
_PENDING_EXEC_OPTIONS: dict[str, dict[str, Any]] = {}


class PopulationSourceAccessDeniedError(PermissionError):
    """Raised when the caller lacks authorization for one or more population sources."""

    def __init__(self, message: str, *, inaccessible_sources: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.detail = message
        self.inaccessible_sources = inaccessible_sources


@dataclass
class StandalonePopulationProjection:
    """Standalone PopulationProjectionResult matching CONTRACTS.md section 7."""

    schema_version: str = POPULATION_PROJECTION_SCHEMA
    row_count: int = 0
    columns: dict[str, Any] = field(default_factory=dict)
    sampling_basis: str = "independent"
    event_mode: str = "exclusive"
    unit_of_independence: str = "observation"
    categories: list[str] | None = None
    group_order: list[str] | None = None
    requested_counts_by_group: dict[str, int] | None = None
    source_fingerprints: list[dict[str, Any]] = field(default_factory=list)
    mapping_diagnostics: dict[str, Any] = field(default_factory=dict)
    preparation_vs_production: dict[str, Any] = field(default_factory=dict)
    definition_digest: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "row_count": self.row_count,
            "columns": self.columns,
            "sampling_basis": self.sampling_basis,
            "event_mode": self.event_mode,
            "unit_of_independence": self.unit_of_independence,
            "categories": self.categories,
            "group_order": self.group_order,
            "requested_counts_by_group": self.requested_counts_by_group,
            "source_fingerprints": self.source_fingerprints,
            "mapping_diagnostics": self.mapping_diagnostics,
            "preparation_vs_production": self.preparation_vs_production,
            "definition_digest": self.definition_digest,
        }

    def to_pyarrow_table(self):
        import pyarrow as pa

        arrow_cols: dict[str, Any] = {}
        cols = self.columns or {}
        ev_ind = cols.get("event_indicators")
        if isinstance(ev_ind, dict):
            for state_name, vals in ev_ind.items():
                arrow_cols[f"event_indicators.{state_name}"] = pa.array(
                    [None if v is None else int(v) for v in vals],
                    type=pa.int64(),
                )
        for key in _OBSERVATION_STRING_COLUMNS:
            vals = cols.get(key)
            if isinstance(vals, (list, tuple)):
                arrow_cols[key] = pa.array(
                    [None if v is None else str(v) for v in vals],
                    type=pa.string(),
                )
        for key in _OBSERVATION_FLOAT_COLUMNS:
            vals = cols.get(key)
            if isinstance(vals, (list, tuple)):
                arrow_cols[key] = pa.array(
                    [None if v is None else float(v) for v in vals],
                    type=pa.float64(),
                    from_pandas=False,
                )
        for key in _OBSERVATION_LIST_COLUMNS:
            vals = cols.get(key)
            if isinstance(vals, (list, tuple)):
                arrow_cols[key] = pa.array(
                    [None if v is None else [str(item) for item in v] for v in vals],
                    type=pa.list_(pa.string()),
                )
        for key in _OBSERVATION_INT_COLUMNS:
            vals = cols.get(key)
            if isinstance(vals, (list, tuple)):
                arrow_cols[key] = pa.array(
                    [None if v is None else int(v) for v in vals],
                    type=pa.int64(),
                )
        return pa.table(arrow_cols)


def _stable_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _stable_hash(payload: Any) -> str:
    return hashlib.sha256(_stable_json(payload).encode("utf-8")).hexdigest()


def _load_populations_package():
    try:
        return importlib.import_module("services.populations")
    except ModuleNotFoundError as exc:
        if exc.name in {"services.populations", "populations"}:
            return None
        raise


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _normalize_principal(current_user: Any) -> tuple[str | None, frozenset[str]]:
    if current_user is None:
        return None, frozenset()
    if isinstance(current_user, str):
        cleaned = current_user.strip()
        return (cleaned or None), frozenset()
    if isinstance(current_user, Mapping):
        actor = current_user.get("id") or current_user.get("subject") or current_user.get("principal_id") or current_user.get("user_id")
        raw_roles = current_user.get("roles") or ()
    else:
        actor = (
            getattr(current_user, "id", None)
            or getattr(current_user, "subject", None)
            or getattr(current_user, "principal_id", None)
            or getattr(current_user, "user_id", None)
        )
        raw_roles = getattr(current_user, "roles", ()) or ()
    if isinstance(raw_roles, str):
        raw_roles = [raw_roles]
    roles = frozenset(str(r).strip().lower() for r in raw_roles if str(r).strip())
    cleaned_actor = str(actor).strip() if actor is not None else ""
    return (cleaned_actor or None), roles


def _extract_access_policy(provenance: Any) -> dict[str, Any] | None:
    if not isinstance(provenance, Mapping):
        return None
    ac = provenance.get("access_control")
    visibility = str(provenance.get("visibility") or "").strip().lower()
    owner = provenance.get("owner_principal_id") or provenance.get("owner_id")
    revoked = bool(provenance.get("access_revoked"))
    if not ac and not visibility and not owner and not revoked:
        return None
    policy: dict[str, Any] = {}
    if visibility:
        policy["visibility"] = visibility
    if owner:
        policy["owner_principal_id"] = str(owner)
    if revoked:
        policy["access_revoked"] = True
    if isinstance(ac, Mapping):
        policy["access_control"] = dict(ac)
    return policy


def _is_provenance_accessible(provenance: Any, current_user: Any) -> bool:
    if not isinstance(provenance, Mapping):
        return True
    if provenance.get("access_revoked") is True:
        return False
    ac = provenance.get("access_control")
    visibility = str(provenance.get("visibility") or "").strip().lower()
    owner = provenance.get("owner_principal_id") or provenance.get("owner_id")
    restricted = (
        visibility in {"restricted", "private", "revoked"}
        or (
            isinstance(ac, Mapping)
            and (
                ac.get("restricted") is True
                or ac.get("revoked") is True
                or "allowed_principals" in ac
                or "allowed_users" in ac
            )
        )
    )
    if not restricted:
        return True
    if isinstance(ac, Mapping) and ac.get("revoked") is True:
        return False
    principal_id, roles = _normalize_principal(current_user)
    if not principal_id:
        return False
    if "admin" in roles:
        return True
    allowed: set[str] = set()
    if owner:
        allowed.add(str(owner))
    if isinstance(ac, Mapping):
        if ac.get("owner"):
            allowed.add(str(ac["owner"]))
        raw_allowed = ac.get("allowed_principals") or ac.get("allowed_users") or []
        if isinstance(raw_allowed, (list, tuple, set)):
            allowed.update(str(x).strip() for x in raw_allowed if str(x).strip())
    return principal_id in allowed


def _normalize_string_list(raw: Any, *, preserve_order: bool = False) -> list[str] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
    elif isinstance(raw, Sequence):
        items = [str(item).strip() for item in raw if item is not None and str(item).strip()]
    else:
        raise ValueError("Expected a list of strings")
    if preserve_order:
        seen: set[str] = set()
        ordered: list[str] = []
        for item in items:
            if item not in seen:
                seen.add(item)
                ordered.append(item)
        return ordered
    return sorted(set(items))


def _normalize_source_entry(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError("Each population source must be a JSON object")
    entry: dict[str, Any] = {}
    source_kind = str(raw.get("source_kind") or raw.get("kind") or "").strip().lower()
    job_id = str(raw.get("job_id") or "").strip() or None
    design_id = str(raw.get("design_id") or "").strip() or None
    request_id = str(raw.get("request_id") or "").strip() or None
    published_ref = raw.get("published_ref")
    source_id = str(raw.get("source_id") or "").strip() or None

    if not source_kind:
        if request_id and not job_id and not design_id:
            source_kind = "cm_ensemble"
        elif design_id and not job_id:
            source_kind = "design"
        elif job_id:
            source_kind = "job"
        elif published_ref is not None:
            source_kind = "published_ref"
        else:
            source_kind = "cohort"
    if not source_id:
        if design_id:
            source_id = design_id
        elif request_id:
            source_id = request_id
        elif job_id:
            source_id = job_id
        elif isinstance(published_ref, str) and published_ref.strip():
            source_id = published_ref.strip()
        elif isinstance(published_ref, Mapping):
            source_id = str(
                published_ref.get("id")
                or published_ref.get("job_id")
                or published_ref.get("design_id")
                or _stable_hash(dict(published_ref))[:16]
            )
    if not source_id:
        raise ValueError("Population source missing source_id/job_id/design_id/request_id/published_ref")

    entry["source_kind"] = source_kind
    entry["source_id"] = source_id
    if job_id:
        entry["job_id"] = job_id
    if design_id:
        entry["design_id"] = design_id
    if request_id:
        entry["request_id"] = request_id
    if published_ref is not None:
        entry["published_ref"] = published_ref
    for str_key in (
        "revision",
        "group",
        "label",
        "role",
        "sampling_basis",
        "reference_ref",
        "weight_ref",
        "pairing_ref",
        "membership_ref",
        "units",
        "pbc_policy",
    ):
        val = raw.get(str_key)
        if val is not None and str(val).strip():
            entry[str_key] = str(val).strip()
    for obj_key in ("conditions", "mapping", "time_scope", "candidate_ref"):
        val = raw.get(obj_key)
        if val is not None:
            entry[obj_key] = val
    if raw.get("model_number") is not None:
        entry["model_number"] = int(raw["model_number"])
    # Preserve any additional semantic fields deterministically (excluding runtime/mutable hints).
    skip = set(entry.keys()) | {"kind", "accessible", "status", "fingerprint", "row_count"}
    for k, v in sorted(raw.items()):
        if k not in skip and v is not None:
            entry[str(k)] = v
    return entry


def _normalize_contrasts(raw_contrasts: Any) -> list[dict[str, Any]]:
    if not raw_contrasts:
        return []
    items = [raw_contrasts] if isinstance(raw_contrasts, Mapping) else list(raw_contrasts)
    normalized: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            raise ValueError("Each contrast must be an object with 'left' and 'right'")
        left = str(item.get("left") or "").strip()
        right = str(item.get("right") or "").strip()
        if not left or not right:
            raise ValueError("Each contrast requires non-empty 'left' and 'right' group names")
        c: dict[str, Any] = {"left": left, "right": right}
        label = str(item.get("label") or "").strip()
        if label:
            c["label"] = label
        state = str(item.get("state") or "").strip()
        if state:
            c["state"] = state
        normalized.append(c)
    # Sort multiple independent contrasts while NEVER swapping left/right roles!
    normalized.sort(
        key=lambda c: (c["left"], c["right"], c.get("state", ""), c.get("label", ""))
    )
    return normalized


def _validate_definition_fallback(definition: Mapping[str, Any]) -> dict[str, Any]:
    raw = dict(definition or {})
    out: dict[str, Any] = {}
    if raw.get("observable") is not None and str(raw["observable"]).strip():
        out["observable"] = str(raw["observable"]).strip()
    event_mode = str(raw.get("event_mode") or "exclusive").strip().lower()
    if event_mode not in _VALID_EVENT_MODES:
        raise ValueError(f"Unsupported event_mode: {event_mode}")
    out["event_mode"] = event_mode
    raw_cats = raw.get("categories") if raw.get("categories") is not None else raw.get("labels")
    cats = _normalize_string_list(raw_cats, preserve_order=True)
    if cats:
        out["categories"] = cats
    unknown_labels = _normalize_string_list(raw.get("unknown_labels"), preserve_order=False)
    if unknown_labels is not None:
        out["unknown_labels"] = unknown_labels
    for key in ("unknown_policy", "other_label", "target_state", "pbc_policy", "reference_source", "units", "closure"):
        val = raw.get(key)
        if val is not None and str(val).strip():
            out[key] = str(val).strip()
    rules = raw.get("state_rules") if raw.get("state_rules") is not None else raw.get("rules")
    if rules is not None:
        out["state_rules"] = rules
    for key in ("bounds", "mapping", "alternatives"):
        if raw.get(key) is not None:
            out[key] = raw[key]
    for k, v in sorted(raw.items()):
        if k not in out and k not in {"labels", "rules"} and v is not None:
            out[str(k)] = v
    return out


def validate_population_definition_sync(definition: Mapping[str, Any] | None) -> dict[str, Any]:
    raw = dict(definition or {})
    pop_pkg = _load_populations_package()
    if pop_pkg is not None and hasattr(pop_pkg, "validate_population_definition"):
        try:
            res = pop_pkg.validate_population_definition(raw)
            if not inspect.isawaitable(res) and isinstance(res, Mapping):
                return dict(res)
        except ValueError:
            if isinstance(raw.get("observable"), Mapping):
                raise
    return _validate_definition_fallback(raw)


def _canonical_observations_summary(
    observations: Mapping[str, Any],
    *,
    sampling_basis: str,
) -> dict[str, Any]:
    """Compute compact row count, column list, and canonical digest for direct observation payloads."""
    if not isinstance(observations, Mapping) or not observations:
        raise ValueError("observations must be a non-empty mapping of aligned column arrays")
    col_lengths: dict[str, int] = {}
    present_cols: dict[str, Any] = {}
    ev_ind = observations.get("event_indicators")
    if isinstance(ev_ind, Mapping) and ev_ind:
        present_cols["event_indicators"] = {}
        for state_name in sorted(ev_ind.keys()):
            seq = ev_ind[state_name]
            if not isinstance(seq, Sequence) or isinstance(seq, (str, bytes)):
                raise ValueError(f"observations.event_indicators.{state_name} must be a sequence")
            col_lengths[f"event_indicators.{state_name}"] = len(seq)
            present_cols["event_indicators"][str(state_name)] = list(seq)
    for key in (*_OBSERVATION_STRING_COLUMNS, *_OBSERVATION_FLOAT_COLUMNS, *_OBSERVATION_LIST_COLUMNS, *_OBSERVATION_INT_COLUMNS):
        val = observations.get(key)
        if val is None:
            continue
        if not isinstance(val, Sequence) or isinstance(val, (str, bytes)):
            raise ValueError(f"observations.{key} must be a sequence")
        col_lengths[key] = len(val)
        present_cols[key] = list(val)
    if not col_lengths:
        raise ValueError("observations contains no recognized observation columns")
    unique_lengths = set(col_lengths.values())
    if len(unique_lengths) != 1:
        raise ValueError(f"Observation columns must have equal lengths, got {col_lengths}")
    row_count = next(iter(unique_lengths))
    has_time_axis = sampling_basis == "time_series" or any(
        k in present_cols for k in ("times", "durations", "interval_starts", "interval_ends")
    )
    col_names = sorted(col_lengths.keys())
    # Compute canonical digest. For unordered non-time-series rows, sort row tuples so
    # reordering unordered rows leaves identity stable; for time-series preserve order.
    hasher = hashlib.sha256()
    hasher.update(json.dumps({"columns": col_names, "row_count": row_count, "ordered": has_time_axis}, separators=(",", ":")).encode("utf-8"))
    if has_time_axis or row_count > 50_000:
        for col_key in col_names:
            if col_key.startswith("event_indicators."):
                st_k = col_key[len("event_indicators."):]
                seq = present_cols["event_indicators"][st_k]
            else:
                seq = present_cols[col_key]
            hasher.update(col_key.encode("utf-8"))
            hasher.update(b"\0")
            hasher.update(json.dumps(seq, separators=(",", ":"), default=str).encode("utf-8"))
    else:
        # Build canonical per-row string representations and sort for order-invariance.
        col_seqs: list[list[Any]] = []
        for col_key in col_names:
            if col_key.startswith("event_indicators."):
                st_k = col_key[len("event_indicators."):]
                col_seqs.append(present_cols["event_indicators"][st_k])
            else:
                col_seqs.append(present_cols[col_key])
        row_reprs = [
            json.dumps([seq[idx] for seq in col_seqs], separators=(",", ":"), default=str)
            for idx in range(row_count)
        ]
        row_reprs.sort()
        for line in row_reprs:
            hasher.update(line.encode("utf-8"))
            hasher.update(b"\n")
    return {
        "row_count": row_count,
        "columns": col_names,
        "ordered": has_time_axis,
        "digest": hasher.hexdigest(),
    }


def normalize_conformational_population_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize semantic inputs for conformational_population (R2.14 / C2.14).

    Reordering unordered inputs (sources, design_ids, job_ids, unknown_labels, multiple
    contrasts, unordered observations) produces an identical normalized representation.
    Swapping contrast left/right roles or changing reference, membership, time, units,
    mapping, conditions, or method changes the normalized representation.
    Non-semantic transport flags (force_refresh, execute_mode, inline_row_cap, etc.)
    are excluded from semantic identity.
    """
    p = dict(raw or {})
    raw_sources = p.get("sources") or []
    if not isinstance(raw_sources, Sequence) or isinstance(raw_sources, (str, bytes)):
        raise ValueError("sources must be a list")
    sources = [_normalize_source_entry(s) for s in raw_sources]
    sources.sort(key=_stable_json)

    raw_selection = dict(p.get("selection") or {}) if isinstance(p.get("selection"), Mapping) else {}
    selection: dict[str, Any] = {}
    if raw_selection.get("membership_ref"):
        selection["membership_ref"] = str(raw_selection["membership_ref"]).strip()
    if raw_selection.get("pairing_ref"):
        selection["pairing_ref"] = str(raw_selection["pairing_ref"]).strip()
    design_ids = _normalize_string_list(raw_selection.get("design_ids"), preserve_order=False)
    if design_ids:
        selection["design_ids"] = design_ids
    job_ids = _normalize_string_list(raw_selection.get("job_ids"), preserve_order=False)
    if job_ids:
        selection["job_ids"] = job_ids
    if raw_selection.get("candidate_refs") is not None:
        crefs = list(raw_selection["candidate_refs"])
        crefs.sort(key=_stable_json)
        if crefs:
            selection["candidate_refs"] = crefs
    if raw_selection.get("time_scope") is not None:
        selection["time_scope"] = raw_selection["time_scope"]
    if raw_selection.get("conditions") is not None:
        selection["conditions"] = raw_selection["conditions"]
    for k, v in sorted(raw_selection.items()):
        if k not in selection and k not in {"design_ids", "job_ids", "candidate_refs"} and v is not None:
            selection[str(k)] = v

    raw_measure = dict(p.get("measure") or {}) if isinstance(p.get("measure"), Mapping) else {}
    measure: dict[str, Any] = {}
    for k, v in sorted(raw_measure.items()):
        if v is None:
            continue
        if isinstance(v, str):
            cleaned = v.strip()
            if cleaned:
                measure[str(k)] = cleaned
        else:
            measure[str(k)] = v

    raw_definition = dict(p.get("definition") or {}) if isinstance(p.get("definition"), Mapping) else {}
    raw_estimate = dict(p.get("estimate") or {}) if isinstance(p.get("estimate"), Mapping) else {}
    raw_interval = dict(p.get("interval") or {}) if isinstance(p.get("interval"), Mapping) else {}

    # Harmonize event_mode across definition & estimate.
    est_event_mode = raw_estimate.get("event_mode")
    def_event_mode = raw_definition.get("event_mode")
    if est_event_mode and def_event_mode and str(est_event_mode).strip().lower() != str(def_event_mode).strip().lower():
        raise ValueError("Conflicting event_mode between definition and estimate")
    if est_event_mode and not def_event_mode:
        raw_definition["event_mode"] = str(est_event_mode).strip().lower()

    # Harmonize reference_ref / reference_source.
    if measure.get("reference_ref") and not raw_definition.get("reference_source"):
        raw_definition["reference_source"] = measure["reference_ref"]
    elif raw_definition.get("reference_source") and not measure.get("reference_ref"):
        measure["reference_ref"] = str(raw_definition["reference_source"]).strip()

    definition = validate_population_definition_sync(raw_definition)
    definition_digest = _stable_hash(definition)

    sampling_basis = str(
        raw_estimate.get("sampling_basis")
        or raw_estimate.get("basis")
        or p.get("sampling_basis")
        or "independent"
    ).strip().lower()
    if sampling_basis not in _VALID_SAMPLING_BASES:
        raise ValueError(f"Unsupported sampling_basis: {sampling_basis}")

    unit_of_independence = str(
        raw_estimate.get("unit_of_independence")
        or p.get("unit_of_independence")
        or "observation"
    ).strip().lower()
    if unit_of_independence not in _VALID_UNITS_OF_INDEPENDENCE:
        raise ValueError(f"Unsupported unit_of_independence: {unit_of_independence}")

    event_mode = str(definition.get("event_mode") or "exclusive").strip().lower()

    estimate: dict[str, Any] = {
        "sampling_basis": sampling_basis,
        "event_mode": event_mode,
        "unit_of_independence": unit_of_independence,
    }
    group_order = _normalize_string_list(
        raw_estimate.get("group_order") or raw_estimate.get("grouping") or p.get("group_order"),
        preserve_order=True,
    )
    if group_order:
        estimate["group_order"] = group_order
    for key in (
        "replica_aggregation",
        "time_unit",
        "weight_ref",
        "weight_source",
        "weight_normalization",
        "missing_weight_policy",
    ):
        val = raw_estimate.get(key) if raw_estimate.get(key) is not None else p.get(key)
        if val is not None and str(val).strip():
            estimate[key] = str(val).strip()
    max_time_gap = raw_estimate.get("max_time_gap") if raw_estimate.get("max_time_gap") is not None else p.get("max_time_gap")
    if max_time_gap is not None:
        estimate["max_time_gap"] = float(max_time_gap)
    req_count = raw_estimate.get("requested_count") if raw_estimate.get("requested_count") is not None else p.get("requested_count")
    if req_count is not None:
        estimate["requested_count"] = int(req_count)
    req_by_grp = raw_estimate.get("requested_counts_by_group") if raw_estimate.get("requested_counts_by_group") is not None else p.get("requested_counts_by_group")
    if isinstance(req_by_grp, Mapping) and req_by_grp:
        estimate["requested_counts_by_group"] = {
            str(k).strip(): int(v) for k, v in sorted(req_by_grp.items()) if str(k).strip()
        }

    # Merge contrasts from top-level and estimate.
    raw_contrast_list: list[Any] = []
    for src in (p.get("contrasts"), raw_estimate.get("contrasts"), raw_estimate.get("contrast")):
        if isinstance(src, Mapping):
            raw_contrast_list.append(src)
        elif isinstance(src, Sequence) and not isinstance(src, (str, bytes)):
            raw_contrast_list.extend(src)
    contrasts = _normalize_contrasts(raw_contrast_list)

    interval_method = str(
        raw_interval.get("interval_method")
        or raw_interval.get("method")
        or p.get("interval_method")
        or "auto"
    ).strip().lower()
    if interval_method not in _VALID_INTERVAL_METHODS:
        raise ValueError(f"Unsupported interval_method: {interval_method}")
    raw_alpha = raw_interval.get("alpha") if raw_interval.get("alpha") is not None else p.get("alpha")
    raw_coverage = raw_interval.get("coverage") if raw_interval.get("coverage") is not None else p.get("coverage")
    if raw_alpha is not None and raw_coverage is not None:
        alpha = float(raw_alpha)
        coverage = float(raw_coverage)
        if abs((1.0 - alpha) - coverage) > 1e-6:
            raise ValueError("Conflicting interval alpha and coverage values")
    elif raw_alpha is not None:
        alpha = float(raw_alpha)
        coverage = round(1.0 - alpha, 12)
    elif raw_coverage is not None:
        coverage = float(raw_coverage)
        alpha = round(1.0 - coverage, 12)
    else:
        alpha = 0.05
        coverage = 0.95
    if not (0.0 < alpha < 1.0):
        raise ValueError("alpha must be strictly between 0 and 1")

    interval: dict[str, Any] = {
        "interval_method": interval_method,
        "alpha": alpha,
        "coverage": coverage,
    }
    n_resamples = raw_interval.get("n_resamples") if raw_interval.get("n_resamples") is not None else p.get("n_resamples")
    if n_resamples is not None:
        interval["n_resamples"] = int(n_resamples)
    seed = raw_interval.get("seed") if raw_interval.get("seed") is not None else p.get("seed")
    if seed is not None:
        interval["seed"] = int(seed)
    block_size = raw_interval.get("block_size")
    if block_size is None and isinstance(raw_interval.get("blocks"), int):
        block_size = raw_interval.get("blocks")
    if block_size is None:
        block_size = p.get("block_size")
    if block_size is not None:
        interval["block_size"] = int(block_size)
    block_duration = raw_interval.get("block_duration") if raw_interval.get("block_duration") is not None else p.get("block_duration")
    if block_duration is not None:
        interval["block_duration"] = float(block_duration)
    sens_bs = raw_interval.get("sensitivity_block_sizes") if raw_interval.get("sensitivity_block_sizes") is not None else p.get("sensitivity_block_sizes")
    if isinstance(sens_bs, Sequence) and not isinstance(sens_bs, (str, bytes)) and sens_bs:
        interval["sensitivity_block_sizes"] = sorted({int(x) for x in sens_bs})
    sens_bd = raw_interval.get("sensitivity_block_durations") if raw_interval.get("sensitivity_block_durations") is not None else p.get("sensitivity_block_durations")
    if isinstance(sens_bd, Sequence) and not isinstance(sens_bd, (str, bytes)) and sens_bd:
        interval["sensitivity_block_durations"] = sorted({float(x) for x in sens_bd})
    conf_fam = raw_interval.get("confirmatory_family") if raw_interval.get("confirmatory_family") is not None else p.get("confirmatory_family")
    if isinstance(conf_fam, Mapping):
        interval["confirmatory_family"] = {
            "name": str(conf_fam.get("name") or "").strip(),
            "adjustment": str(conf_fam.get("adjustment") or "none").strip().lower(),
        }

    normalized: dict[str, Any] = {
        "sources": sources,
        "selection": selection,
        "measure": measure,
        "definition": definition,
        "definition_digest": definition_digest,
        "estimate": estimate,
        "contrasts": contrasts,
        "interval": interval,
    }

    if p.get("observations_summary") is not None and isinstance(p.get("observations_summary"), Mapping):
        normalized["observations_summary"] = dict(p["observations_summary"])
    elif p.get("observations") is not None:
        normalized["observations_summary"] = _canonical_observations_summary(
            p["observations"], sampling_basis=sampling_basis
        )

    if not sources and "observations_summary" not in normalized:
        raise ValueError("Population analysis requires at least one source or direct observations payload")
    return normalized


def derive_population_selection_signature(normalized_params: Mapping[str, Any]) -> str:
    """Derive deterministic server-side selection subject_id from semantic request identity."""
    # Exclude mutable per-source revisions from logical selection_signature so staleness
    # can still relate updated source revisions to the same logical selection while
    # explicit pinned revisions in request still affect input_signature.
    logical_sources = [
        {k: v for k, v in s.items() if k != "revision"}
        for s in (normalized_params.get("sources") or [])
    ]
    logical_payload = {
        "analysis_type": CONFORMATIONAL_POPULATION_ANALYSIS,
        "sources": logical_sources,
        "selection": normalized_params.get("selection") or {},
        "measure": normalized_params.get("measure") or {},
        "definition": normalized_params.get("definition") or {},
        "estimate": normalized_params.get("estimate") or {},
        "contrasts": normalized_params.get("contrasts") or [],
        "interval": normalized_params.get("interval") or {},
        "observations_summary": normalized_params.get("observations_summary"),
    }
    return _stable_hash(logical_payload)


async def compute_population_source_fingerprints(
    session: AsyncSession,
    *,
    sources: Sequence[Mapping[str, Any]],
    observations_summary: Mapping[str, Any] | None = None,
    saved_access_policies: Mapping[str, Mapping[str, Any]] | None = None,
    current_user: Any = None,
) -> list[dict[str, Any]]:
    """Compute bounded read-only per-source fingerprints and authorization checks (R2.15).

    Executes at most O(1) batched SQL queries (zero writes, zero trajectory scans).
    Delegates to services.populations.compute_source_fingerprints when Lane 2E is present.
    """
    source_list = [dict(s) for s in (sources or [])]
    if not source_list:
        if observations_summary:
            digest = str(observations_summary.get("digest") or "")
            return [
                {
                    "source_kind": "inline_observations",
                    "source_id": "inline",
                    "group": None,
                    "role": None,
                    "fingerprint": digest or None,
                    "revision": digest[:16] if digest else None,
                    "row_count": int(observations_summary.get("row_count") or 0),
                    "status": "available",
                    "accessible": True,
                }
            ]
        return []

    pop_pkg = _load_populations_package()
    if pop_pkg is not None and hasattr(pop_pkg, "compute_source_fingerprints"):
        raw_fps = await _maybe_await(
            pop_pkg.compute_source_fingerprints(
                session,
                sources=source_list,
                current_user=current_user,
            )
        )
        if isinstance(raw_fps, Sequence):
            return [dict(item) for item in raw_fps]

    # Bounded read-only fallback metadata inspection (batched SELECTs, zero writes).
    job_ids: set[str] = set()
    design_ids: set[str] = set()
    for src in source_list:
        kind = str(src.get("source_kind") or "").lower()
        sid = str(src.get("source_id") or "").strip()
        if src.get("job_id"):
            job_ids.add(str(src["job_id"]).strip())
        elif kind in {"job", "md", "cm", "cohort", "structure_job", "design_job"} and sid:
            job_ids.add(sid)
        if src.get("design_id"):
            design_ids.add(str(src["design_id"]).strip())
        elif kind == "design" and sid:
            design_ids.add(sid)

    jobs_by_id: dict[str, Job] = {}
    design_stats_by_job: dict[str, tuple[int, str | None, str | None, float]] = {}
    designs_by_id: dict[str, Design] = {}

    if design_ids:
        design_rows = (
            await session.execute(
                select(Design)
                .options(
                    load_only(
                        Design.id,
                        Design.job_id,
                        Design.name,
                        Design.pdb_path,
                        Design.review_profile_id,
                        Design.plddt_overall,
                        Design.provenance,
                    )
                )
                .where(Design.id.in_(sorted(design_ids)))
            )
        ).scalars().all()
        for d in design_rows:
            designs_by_id[str(d.id)] = d
            if d.job_id:
                job_ids.add(str(d.job_id))

    if job_ids:
        sorted_job_ids = sorted(job_ids)
        job_rows = (
            await session.execute(
                select(Job)
                .options(
                    load_only(
                        Job.id,
                        Job.name,
                        Job.status,
                        Job.model_id,
                        Job.mode,
                        Job.output_dir,
                        Job.started_at,
                        Job.completed_at,
                        Job.params,
                        Job.provenance,
                    )
                )
                .where(Job.id.in_(sorted_job_ids))
            )
        ).scalars().all()
        for j in job_rows:
            jobs_by_id[str(j.id)] = j

        agg_rows = (
            await session.execute(
                select(
                    Design.job_id,
                    func.count(Design.id),
                    func.min(Design.id),
                    func.max(Design.id),
                    func.sum(func.coalesce(Design.plddt_overall, 0.0)),
                )
                .where(Design.job_id.in_(sorted_job_ids))
                .group_by(Design.job_id)
            )
        ).all()
        for jid, cnt, min_id, max_id, plddt_sum in agg_rows:
            design_stats_by_job[str(jid)] = (
                int(cnt or 0),
                str(min_id) if min_id is not None else None,
                str(max_id) if max_id is not None else None,
                round(float(plddt_sum or 0.0), 6),
            )

    saved_policies = saved_access_policies or {}
    fingerprints: list[dict[str, Any]] = []
    for src in source_list:
        kind = str(src.get("source_kind") or "cohort").lower()
        sid = str(src.get("source_id") or "").strip()
        policy_key = f"{kind}:{sid}"
        saved_policy = saved_policies.get(policy_key)
        explicit_rev = str(src.get("revision") or "").strip() or None

        if kind == "design" or (src.get("design_id") and not src.get("job_id")):
            did = str(src.get("design_id") or sid)
            design = designs_by_id.get(did)
            if design is None:
                accessible = _is_provenance_accessible(saved_policy, current_user)
                fingerprints.append(
                    {
                        "source_kind": kind,
                        "source_id": did,
                        "group": src.get("group"),
                        "role": src.get("role"),
                        "fingerprint": None,
                        "revision": None,
                        "row_count": None,
                        "status": "removed" if accessible else "access_denied",
                        "accessible": accessible,
                    }
                )
                continue
            owner_job = jobs_by_id.get(str(design.job_id)) if design.job_id else None
            accessible = _is_provenance_accessible(design.provenance, current_user) and (
                owner_job is None
                or (
                    _is_provenance_accessible(owner_job.provenance, current_user)
                    and _is_provenance_accessible(owner_job.params, current_user)
                )
            )
            if not accessible:
                fingerprints.append(
                    {
                        "source_kind": kind,
                        "source_id": did,
                        "group": src.get("group"),
                        "role": src.get("role"),
                        "fingerprint": None,
                        "revision": None,
                        "row_count": None,
                        "status": "access_denied",
                        "accessible": False,
                    }
                )
                continue
            d_prov = design.provenance if isinstance(design.provenance, Mapping) else {}
            rev = str(d_prov.get("revision") or explicit_rev or "").strip() or None
            fp = _stable_hash(
                {
                    "design_id": design.id,
                    "job_id": design.job_id,
                    "name": design.name,
                    "pdb_path": design.pdb_path,
                    "review_profile_id": design.review_profile_id,
                    "plddt_overall": design.plddt_overall,
                    "revision": rev,
                }
            )
            access_policy = _extract_access_policy(design.provenance) or (
                (_extract_access_policy(owner_job.provenance) or _extract_access_policy(owner_job.params))
                if owner_job is not None
                else None
            )
            entry = {
                "source_kind": kind,
                "source_id": did,
                "group": src.get("group"),
                "role": src.get("role"),
                "fingerprint": fp,
                "revision": rev or fp[:16],
                "row_count": 1,
                "status": "available",
                "accessible": True,
            }
            if access_policy:
                entry["access_policy"] = access_policy
            fingerprints.append(entry)
            continue

        if kind in {"job", "md", "cm", "cohort", "structure_job", "design_job"} or src.get("job_id"):
            jid = str(src.get("job_id") or sid)
            job = jobs_by_id.get(jid)
            if job is None:
                accessible = _is_provenance_accessible(saved_policy, current_user)
                fingerprints.append(
                    {
                        "source_kind": kind,
                        "source_id": jid,
                        "group": src.get("group"),
                        "role": src.get("role"),
                        "fingerprint": None,
                        "revision": None,
                        "row_count": None,
                        "status": "removed" if accessible else "access_denied",
                        "accessible": accessible,
                    }
                )
                continue
            accessible = _is_provenance_accessible(job.provenance, current_user) and _is_provenance_accessible(
                job.params, current_user
            )
            if not accessible:
                fingerprints.append(
                    {
                        "source_kind": kind,
                        "source_id": jid,
                        "group": src.get("group"),
                        "role": src.get("role"),
                        "fingerprint": None,
                        "revision": None,
                        "row_count": None,
                        "status": "access_denied",
                        "accessible": False,
                    }
                )
                continue
            j_prov = job.provenance if isinstance(job.provenance, Mapping) else {}
            cnt, min_id, max_id, plddt_sum = design_stats_by_job.get(jid, (0, None, None, 0.0))
            prov_rev = (
                j_prov.get("membership_revision")
                or j_prov.get("revision")
                or j_prov.get("content_sha256")
                or explicit_rev
            )
            rev_str = str(prov_rev).strip() if prov_rev is not None and str(prov_rev).strip() else None
            fp = _stable_hash(
                {
                    "job_id": job.id,
                    "status": job.status,
                    "model_id": job.model_id,
                    "mode": job.mode,
                    "output_dir": job.output_dir,
                    "completed_at": job.completed_at.isoformat() if job.completed_at else None,
                    "revision": rev_str,
                    "design_count": cnt,
                    "min_design_id": min_id,
                    "max_design_id": max_id,
                    "plddt_sum": plddt_sum,
                }
            )
            access_policy = _extract_access_policy(job.provenance) or _extract_access_policy(job.params)
            entry = {
                "source_kind": kind,
                "source_id": jid,
                "group": src.get("group"),
                "role": src.get("role"),
                "fingerprint": fp,
                "revision": rev_str or fp[:16],
                "row_count": cnt,
                "status": "available",
                "accessible": True,
            }
            if access_policy:
                entry["access_policy"] = access_policy
            fingerprints.append(entry)
            continue

        # External / published_ref source without a backing BMS DB row.
        accessible = _is_provenance_accessible(saved_policy, current_user)
        if not accessible:
            fingerprints.append(
                {
                    "source_kind": kind,
                    "source_id": sid,
                    "group": src.get("group"),
                    "role": src.get("role"),
                    "fingerprint": None,
                    "revision": None,
                    "row_count": None,
                    "status": "access_denied",
                    "accessible": False,
                }
            )
            continue
        if explicit_rev is None:
            fingerprints.append(
                {
                    "source_kind": kind,
                    "source_id": sid,
                    "group": src.get("group"),
                    "role": src.get("role"),
                    "fingerprint": None,
                    "revision": None,
                    "row_count": None,
                    "status": "unknown_revision",
                    "accessible": True,
                }
            )
        else:
            fp = _stable_hash({"source_kind": kind, "source_id": sid, "revision": explicit_rev})
            fingerprints.append(
                {
                    "source_kind": kind,
                    "source_id": sid,
                    "group": src.get("group"),
                    "role": src.get("role"),
                    "fingerprint": fp,
                    "revision": explicit_rev,
                    "row_count": None,
                    "status": "available",
                    "accessible": True,
                }
            )
    return fingerprints


def _assert_sources_accessible(source_fingerprints: Sequence[Mapping[str, Any]]) -> None:
    inaccessible = [
        {
            "source_kind": fp.get("source_kind"),
            "source_id": fp.get("source_id"),
            "state": "inaccessible",
            "accessible": False,
        }
        for fp in source_fingerprints
        if fp.get("accessible") is False or str(fp.get("status") or "").lower() in {"access_denied", "inaccessible", "forbidden"}
    ]
    if inaccessible:
        raise PopulationSourceAccessDeniedError(
            "Access to one or more sources in this population analysis is denied",
            inaccessible_sources=inaccessible,
        )


async def build_conformational_population_signature(
    subject: Any,
    params: dict[str, Any],
    session: AsyncSession,
) -> str:
    """Build server-side input_signature incorporating source fingerprints, revisions, and definition."""
    precomputed_fps = None
    current_user = None
    if isinstance(subject, Mapping):
        precomputed_fps = subject.get("source_fingerprints")
        current_user = subject.get("current_user")
    if precomputed_fps is None:
        precomputed_fps = await compute_population_source_fingerprints(
            session,
            sources=params.get("sources") or [],
            observations_summary=params.get("observations_summary"),
            current_user=current_user,
        )
    compact_fps = [
        {
            "source_kind": fp.get("source_kind"),
            "source_id": fp.get("source_id"),
            "fingerprint": fp.get("fingerprint"),
            "revision": fp.get("revision"),
            "row_count": fp.get("row_count"),
            "status": fp.get("status"),
        }
        for fp in precomputed_fps
    ]
    compact_fps.sort(key=_stable_json)
    return _stable_hash(
        {
            "analysis_type": CONFORMATIONAL_POPULATION_ANALYSIS,
            "definition_digest": params.get("definition_digest"),
            "source_fingerprints": compact_fps,
            "observations_summary": params.get("observations_summary"),
            "params": {
                k: params.get(k)
                for k in ("sources", "selection", "measure", "definition", "estimate", "contrasts", "interval")
            },
        }
    )


def _classify_values_with_rules(
    values: Sequence[Any],
    definition: Mapping[str, Any],
) -> list[str | None]:
    """Row-level state assignment from scalar values + definition rules (no statistical aggregation)."""
    rules = definition.get("state_rules") or []
    other_label = str(definition.get("other_label") or "Other")
    unknown_labels = definition.get("unknown_labels") or ["Unknown"]
    unknown_label = str(unknown_labels[0]) if unknown_labels else "Unknown"
    assigned: list[str | None] = []
    for val in values:
        if val is None:
            assigned.append(unknown_label)
            continue
        try:
            num = float(val)
        except (TypeError, ValueError):
            assigned.append(unknown_label)
            continue
        if not math.isfinite(num):
            assigned.append(unknown_label)
            continue
        matched: str | None = None
        for rule in rules:
            if not isinstance(rule, Mapping):
                continue
            label = str(rule.get("label") or rule.get("state") or "").strip()
            if not label:
                continue
            lo = rule.get("min") if rule.get("min") is not None else rule.get("lower")
            hi = rule.get("max") if rule.get("max") is not None else rule.get("upper")
            inc_lo = bool(rule.get("inclusive_min", True))
            inc_hi = bool(rule.get("inclusive_max", True))
            ok_lo = lo is None or (num >= float(lo) if inc_lo else num > float(lo))
            ok_hi = hi is None or (num <= float(hi) if inc_hi else num < float(hi))
            if ok_lo and ok_hi:
                matched = label
                break
        assigned.append(matched if matched is not None else other_label)
    return assigned


async def project_population_observations_for_run(
    session: AsyncSession,
    *,
    params: Mapping[str, Any],
    observations: Mapping[str, Any] | None = None,
    current_user: Any = None,
) -> Any:
    """Project observation columns via Lane 2E services.populations or standalone fallback adapter."""
    sources = list(params.get("sources") or [])
    definition = dict(params.get("definition") or {})
    estimate = dict(params.get("estimate") or {})
    measure = dict(params.get("measure") or {})
    selection = dict(params.get("selection") or {})

    # Direct observations payload path (standalone / pre-projected mode).
    if observations is not None:
        fps = await compute_population_source_fingerprints(
            session,
            sources=sources,
            observations_summary=params.get("observations_summary"),
            current_user=current_user,
        )
        _assert_sources_accessible(fps)
        cols: dict[str, Any] = {}
        row_count = 0
        ev_ind = observations.get("event_indicators")
        if isinstance(ev_ind, Mapping) and ev_ind:
            cols["event_indicators"] = {str(k): list(v) for k, v in ev_ind.items()}
            row_count = len(next(iter(cols["event_indicators"].values())))
        for key in (*_OBSERVATION_STRING_COLUMNS, *_OBSERVATION_FLOAT_COLUMNS, *_OBSERVATION_LIST_COLUMNS, *_OBSERVATION_INT_COLUMNS):
            val = observations.get(key)
            if val is not None:
                cols[key] = list(val)
                row_count = len(cols[key])
        if "states" not in cols and "event_indicators" not in cols and "values" in cols and definition.get("state_rules"):
            cols["states"] = _classify_values_with_rules(cols["values"], definition)
        return StandalonePopulationProjection(
            schema_version=POPULATION_PROJECTION_SCHEMA,
            row_count=row_count,
            columns=cols,
            sampling_basis=str(estimate.get("sampling_basis") or "independent"),
            event_mode=str(estimate.get("event_mode") or definition.get("event_mode") or "exclusive"),
            unit_of_independence=str(estimate.get("unit_of_independence") or "observation"),
            categories=definition.get("categories"),
            group_order=estimate.get("group_order"),
            requested_counts_by_group=estimate.get("requested_counts_by_group"),
            source_fingerprints=fps,
            mapping_diagnostics={"adapter": "direct_observations"},
            preparation_vs_production={},
            definition_digest=str(params.get("definition_digest") or _stable_hash(definition)),
        )

    # Delegate to Lane 2E services.populations when installed.
    pop_pkg = _load_populations_package()
    if pop_pkg is not None and hasattr(pop_pkg, "project_population_observations"):
        pop_def = dict(definition)
        if not isinstance(pop_def.get("observable"), Mapping):
            obs_name = str(pop_def.get("observable") or measure.get("observable") or measure.get("kind") or "").strip()
            if obs_name:
                pop_def["observable"] = {"kind": "stored_field", "field": obs_name}
        if isinstance(pop_def.get("state_rules"), Sequence):
            norm_rules = []
            for r in pop_def["state_rules"]:
                if isinstance(r, Mapping):
                    rc = dict(r)
                    if "state" not in rc and rc.get("label"):
                        rc["state"] = rc["label"]
                    norm_rules.append(rc)
                else:
                    norm_rules.append(r)
            pop_def["state_rules"] = norm_rules
        if isinstance(pop_def.get("observable"), Mapping):
            proj = await _maybe_await(
                pop_pkg.project_population_observations(
                    session,
                    sources=sources,
                    definition=pop_def,
                    current_user=current_user,
                )
            )
            fps = list(getattr(proj, "source_fingerprints", None) or [])
            _assert_sources_accessible(fps)
            return proj

    # Standalone DB fallback adapter for BMS Job/Design cohorts when Lane 2E is not installed.
    fps = await compute_population_source_fingerprints(
        session,
        sources=sources,
        observations_summary=None,
        current_user=current_user,
    )
    _assert_sources_accessible(fps)
    observable = str(definition.get("observable") or measure.get("observable") or measure.get("kind") or "").strip()
    if not observable:
        raise ValueError(
            "Source projection requires platform/api/services/populations or direct observations/observable"
        )
    job_sources = [s for s in sources if s.get("job_id") or str(s.get("source_kind") or "").lower() in {"job", "cohort", "design_job", "structure_job"}]
    if not job_sources:
        raise ValueError("No projectable BMS job sources available in standalone fallback adapter")

    job_ids = sorted({str(s.get("job_id") or s.get("source_id")) for s in job_sources})
    design_filter = set(selection.get("design_ids") or [])
    query = select(Design).where(Design.job_id.in_(job_ids)).order_by(Design.job_id.asc(), Design.id.asc())
    if design_filter:
        query = query.where(Design.id.in_(sorted(design_filter)))
    designs = list((await session.execute(query)).scalars().all())
    designs_by_job: dict[str, list[Design]] = {}
    for d in designs:
        designs_by_job.setdefault(str(d.job_id), []).append(d)

    values_col: list[float | None] = []
    groups_col: list[str] = []
    obs_ids_col: list[str] = []
    source_ids_col: list[str] = []
    for src in job_sources:
        jid = str(src.get("job_id") or src.get("source_id"))
        grp = str(src.get("group") or src.get("label") or jid)
        for d in designs_by_job.get(jid, []):
            raw_val = getattr(d, observable, None)
            if raw_val is None and isinstance(d.confidence_metrics, Mapping):
                raw_val = d.confidence_metrics.get(observable)
            values_col.append(float(raw_val) if raw_val is not None else None)
            groups_col.append(grp)
            obs_ids_col.append(str(d.id))
            source_ids_col.append(jid)

    states_col = _classify_values_with_rules(values_col, definition) if definition.get("state_rules") else [
        str(v) if v is not None else "Unknown" for v in values_col
    ]
    cols = {
        "states": states_col,
        "groups": groups_col,
        "observation_ids": obs_ids_col,
        "values": values_col,
        "source_ids": source_ids_col,
    }
    return StandalonePopulationProjection(
        schema_version=POPULATION_PROJECTION_SCHEMA,
        row_count=len(states_col),
        columns=cols,
        sampling_basis=str(estimate.get("sampling_basis") or "independent"),
        event_mode=str(estimate.get("event_mode") or definition.get("event_mode") or "exclusive"),
        unit_of_independence=str(estimate.get("unit_of_independence") or "observation"),
        categories=definition.get("categories"),
        group_order=estimate.get("group_order"),
        requested_counts_by_group=estimate.get("requested_counts_by_group"),
        source_fingerprints=fps,
        mapping_diagnostics={"adapter": "standalone_design_scalar_fallback", "observable": observable},
        preparation_vs_production={},
        definition_digest=str(params.get("definition_digest") or _stable_hash(definition)),
    )


def _artifact_dir_for_manifest(artifact_manifest: Mapping[str, Any] | None) -> Path | None:
    if not isinstance(artifact_manifest, Mapping):
        return None
    cache_dir = artifact_manifest.get("cache_dir")
    if not cache_dir:
        return None
    try:
        return resolve_allowed_path(str(cache_dir))
    except Exception:
        return None


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


def _read_json_if_exists(path: Path | None) -> dict[str, Any] | None:
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _write_direct_observations_parquet(artifact_dir: Path, observations: Mapping[str, Any]) -> Path:
    import pyarrow as pa
    import pyarrow.parquet as pq

    proj = StandalonePopulationProjection(
        columns=dict(observations),
        row_count=0,
    )
    table = proj.to_pyarrow_table()
    out_path = artifact_dir / DIRECT_OBSERVATIONS_PARQUET_FILENAME
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".parquet.tmp")
    pq.write_table(table, tmp, compression="snappy")
    os.replace(tmp, out_path)
    return out_path


def _read_direct_observations_parquet(path: Path) -> dict[str, Any]:
    import pyarrow.parquet as pq

    table = pq.read_table(path)
    out: dict[str, Any] = {}
    ev_ind: dict[str, list[Any]] = {}
    for name in table.column_names:
        if name.startswith("event_indicators."):
            ev_ind[name[len("event_indicators."):]] = table[name].to_pylist()
        else:
            out[name] = table[name].to_pylist()
    if ev_ind:
        out["event_indicators"] = ev_ind
    return out


def _build_toolkit_parameters(params: Mapping[str, Any], projection: Any) -> dict[str, Any]:
    definition = params.get("definition") if isinstance(params.get("definition"), Mapping) else {}
    estimate = params.get("estimate") if isinstance(params.get("estimate"), Mapping) else {}
    interval = params.get("interval") if isinstance(params.get("interval"), Mapping) else {}
    contrasts = params.get("contrasts") or []

    tk_params: dict[str, Any] = {
        "sampling_basis": str(getattr(projection, "sampling_basis", None) or estimate.get("sampling_basis") or "independent"),
        "event_mode": str(getattr(projection, "event_mode", None) or estimate.get("event_mode") or definition.get("event_mode") or "exclusive"),
        "unit_of_independence": str(getattr(projection, "unit_of_independence", None) or estimate.get("unit_of_independence") or "observation"),
    }
    categories = getattr(projection, "categories", None) or definition.get("categories")
    if categories:
        tk_params["categories"] = list(categories)
    if definition.get("unknown_labels") is not None:
        tk_params["unknown_labels"] = list(definition["unknown_labels"])
    if definition.get("target_state"):
        tk_params["target_state"] = str(definition["target_state"])
    group_order = getattr(projection, "group_order", None) or estimate.get("group_order")
    if group_order:
        tk_params["group_order"] = list(group_order)
    req_by_grp = getattr(projection, "requested_counts_by_group", None) or estimate.get("requested_counts_by_group")
    if req_by_grp:
        tk_params["requested_counts_by_group"] = dict(req_by_grp)
    for key in (
        "requested_count",
        "replica_aggregation",
        "max_time_gap",
        "time_unit",
        "weight_source",
        "weight_normalization",
        "missing_weight_policy",
    ):
        if estimate.get(key) is not None:
            tk_params[key] = estimate[key]
    if contrasts:
        tk_params["contrasts"] = [dict(c) for c in contrasts]
    for key in (
        "interval_method",
        "alpha",
        "n_resamples",
        "seed",
        "block_size",
        "block_duration",
        "sensitivity_block_sizes",
        "sensitivity_block_durations",
        "confirmatory_family",
    ):
        if interval.get(key) is not None:
            tk_params[key] = interval[key]
    return {k: v for k, v in tk_params.items() if k in _TOOLKIT_SCALAR_PARAM_KEYS and v is not None}


def _sanitize_source_fingerprints_for_summary(fps: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Store compact per-source identities and revisions once per source (R2.15)."""
    compact: list[dict[str, Any]] = []
    for fp in fps:
        entry: dict[str, Any] = {
            "source_kind": fp.get("source_kind"),
            "source_id": fp.get("source_id"),
            "group": fp.get("group"),
            "role": fp.get("role"),
            "fingerprint": fp.get("fingerprint"),
            "revision": fp.get("revision"),
            "row_count": fp.get("row_count"),
            "status": fp.get("status"),
            "accessible": bool(fp.get("accessible", True)),
        }
        if isinstance(fp.get("access_policy"), Mapping):
            entry["access_policy"] = dict(fp["access_policy"])
        compact.append(entry)
    return compact


def _build_population_result_and_summary(
    *,
    selection_signature: str,
    params: Mapping[str, Any],
    projection: Any,
    toolkit_outputs: Mapping[str, Any],
    stats_run: Mapping[str, Any],
    exec_meta: Mapping[str, Any],
    exec_options: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    """Assemble persisted BMS population result + compact summary strictly from Toolkit outputs."""
    source_fps = _sanitize_source_fingerprints_for_summary(
        getattr(projection, "source_fingerprints", None) or []
    )
    definition_snapshot = {
        "definition": params.get("definition") or {},
        "definition_digest": params.get("definition_digest"),
        "measure": params.get("measure") or {},
        "estimate": params.get("estimate") or {},
        "interval": params.get("interval") or {},
        "contrasts": params.get("contrasts") or [],
        "selection": params.get("selection") or {},
    }
    mapping_diagnostics = dict(getattr(projection, "mapping_diagnostics", None) or {})
    prep_vs_prod = dict(getattr(projection, "preparation_vs_production", None) or {})

    # Authoritative statistical outputs verbatim from Stats Toolkit descriptive.state_occupancy.
    result_payload: dict[str, Any] = {
        **dict(toolkit_outputs),
        "schema_version": POPULATION_PROJECTION_SCHEMA,
        "selection_signature": selection_signature,
        "stats_backend": "stats_toolkit",
        "stats_tool_id": STATE_OCCUPANCY_TOOL_ID,
        "stats_method_version": toolkit_outputs.get("method_version") or stats_run.get("method_version"),
        "stats_run": dict(stats_run),
        "definition_snapshot": definition_snapshot,
        "source_fingerprints": source_fps,
        "mapping_diagnostics": mapping_diagnostics,
        "preparation_vs_production": prep_vs_prod,
        "transport": {
            "mode": exec_meta.get("transport"),
            "recovered": bool(exec_meta.get("recovered", False)),
            "dataset_version_id": exec_meta.get("dataset_version_id"),
            "request_bytes": exec_meta.get("request_bytes"),
            "row_count": int(exec_meta.get("row_count") or getattr(projection, "row_count", 0) or 0),
            "idempotency_key": exec_meta.get("idempotency_key"),
        },
    }

    result_bytes = len(json.dumps(result_payload, separators=(",", ":"), default=str).encode("utf-8"))
    opts = exec_options or {}
    inline_limit = int(opts.get("inline_result_max_bytes") or INLINE_RESULT_MAX_BYTES)
    force_artifact = bool(opts.get("force_artifact_backed", False))
    storage_mode = "artifact" if (force_artifact or result_bytes > inline_limit) else "inline"
    inline_payload = None if storage_mode == "artifact" else result_payload

    limitations = list(toolkit_outputs.get("warnings") or [])
    if isinstance(toolkit_outputs.get("diagnostics"), list):
        for diag in toolkit_outputs["diagnostics"]:
            if isinstance(diag, Mapping) and diag.get("message"):
                limitations.append(str(diag["message"]))
            elif isinstance(diag, str):
                limitations.append(diag)

    summary_payload: dict[str, Any] = {
        "schema_version": POPULATION_PROJECTION_SCHEMA,
        "selection_signature": selection_signature,
        "stats_backend": "stats_toolkit",
        "stats_tool_id": STATE_OCCUPANCY_TOOL_ID,
        "stats_method_version": result_payload["stats_method_version"],
        "definition_snapshot": definition_snapshot,
        "source_fingerprints": source_fps,
        "source_count": len(source_fps),
        "row_count": int(toolkit_outputs.get("returned_count") or getattr(projection, "row_count", 0) or 0),
        "eligible_count": toolkit_outputs.get("eligible_count"),
        "excluded_count": toolkit_outputs.get("excluded_count"),
        "group_count": toolkit_outputs.get("group_count"),
        "contrast_count": toolkit_outputs.get("contrast_count"),
        "sampling_basis": toolkit_outputs.get("sampling_basis"),
        "event_mode": toolkit_outputs.get("event_mode"),
        "unit_of_independence": toolkit_outputs.get("unit_of_independence"),
        "categories": toolkit_outputs.get("categories"),
        "group_order": toolkit_outputs.get("group_order"),
        "scope": {
            "source_count": len(source_fps),
            "selection": params.get("selection") or {},
        },
        "limitations": limitations,
        "mapping_diagnostics": mapping_diagnostics,
        "preparation_vs_production": prep_vs_prod,
        "storage_mode": storage_mode,
        "transport": result_payload["transport"],
        "toolkit_status": "saved_snapshot",
    }
    return result_payload, summary_payload, inline_payload


async def _find_recoverable_receipt(
    session: AsyncSession,
    *,
    artifact_dir: Path | None,
    supersedes_run_id: str | None,
    force_refresh: bool,
) -> dict[str, Any] | None:
    """Locate a durable post-Toolkit-commit receipt on this run or its superseded failed retry parent."""
    if artifact_dir is not None:
        own = _read_json_if_exists(artifact_dir / TOOLKIT_RECEIPT_FILENAME)
        if own:
            return own
    if force_refresh or not supersedes_run_id:
        return None
    prior = (
        await session.execute(select(AnalysisRun).where(AnalysisRun.id == str(supersedes_run_id)))
    ).scalar_one_or_none()
    if prior is None or prior.status != "failed":
        return None
    prior_dir = _artifact_dir_for_manifest(prior.artifact_manifest)
    if prior_dir is not None:
        prior_receipt = _read_json_if_exists(prior_dir / TOOLKIT_RECEIPT_FILENAME)
        if prior_receipt:
            return prior_receipt
    if isinstance(prior.summary_json, Mapping) and isinstance(prior.summary_json.get("stats_run"), Mapping):
        sr = prior.summary_json["stats_run"]
        if sr.get("run_id"):
            return {"stats_run": dict(sr), "idempotency_key": prior.summary_json.get("idempotency_key")}
    return None


async def compute_conformational_population(
    session: AsyncSession,
    selection_signature: str,
    params: dict[str, Any],
    *,
    cache_key: str,
    bms_run_id: str,
    artifact_manifest: Mapping[str, Any] | None = None,
    observations: Mapping[str, Any] | None = None,
    exec_options: Mapping[str, Any] | None = None,
    current_user: Any = None,
    supersedes_run_id: str | None = None,
    force_refresh: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None, dict[str, Any]]:
    """Execute conformational_population via Stats Toolkit descriptive.state_occupancy.

    Persists a pre-commit toolkit_receipt.json so restarts or retries after Toolkit
    commit reconcile the committed Toolkit run without re-executing.
    """
    from starlette.concurrency import run_in_threadpool

    del cache_key
    artifact_dir = _artifact_dir_for_manifest(artifact_manifest)
    receipt_path = (artifact_dir / TOOLKIT_RECEIPT_FILENAME) if artifact_dir is not None else None

    # Check for direct observations stored in memory or staged as Parquet for worker subprocess.
    resolved_obs = observations
    if resolved_obs is None:
        resolved_obs = _PENDING_DIRECT_OBSERVATIONS.get(bms_run_id)
    if resolved_obs is None and artifact_dir is not None:
        staged_pq = artifact_dir / DIRECT_OBSERVATIONS_PARQUET_FILENAME
        if staged_pq.is_file():
            resolved_obs = await run_in_threadpool(_read_direct_observations_parquet, staged_pq)

    resolved_opts = dict(exec_options or _PENDING_EXEC_OPTIONS.get(bms_run_id) or {})
    if current_user is None and "_current_user" in resolved_opts:
        current_user = resolved_opts.get("_current_user")
    if not force_refresh and resolved_opts.get("_force_refresh"):
        force_refresh = True

    # Recoverable Toolkit receipt check (post-Toolkit-commit recovery).
    prior_receipt = await _find_recoverable_receipt(
        session,
        artifact_dir=artifact_dir,
        supersedes_run_id=supersedes_run_id,
        force_refresh=force_refresh,
    )
    prior_stats_run = prior_receipt.get("stats_run") if isinstance(prior_receipt, Mapping) else None
    existing_toolkit_run_id = (
        str(prior_stats_run.get("run_id")).strip()
        if isinstance(prior_stats_run, Mapping) and prior_stats_run.get("run_id")
        else None
    )
    existing_dsv = (
        str(prior_receipt.get("dataset_version_id")).strip()
        if isinstance(prior_receipt, Mapping) and prior_receipt.get("dataset_version_id")
        else None
    )
    existing_vars = (
        dict(prior_receipt.get("variables"))
        if isinstance(prior_receipt, Mapping) and isinstance(prior_receipt.get("variables"), Mapping)
        else None
    )
    idempotency_key = (
        str(prior_receipt.get("idempotency_key")).strip()
        if isinstance(prior_receipt, Mapping) and prior_receipt.get("idempotency_key") and not force_refresh
        else f"bms:pop:{bms_run_id}"
    )[:200]

    client = stats_toolkit_client.get_stats_toolkit_client()

    # Fast path: Toolkit already committed and recorded its run_id in toolkit_receipt.json!
    if existing_toolkit_run_id:
        fps = await compute_population_source_fingerprints(
            session,
            sources=params.get("sources") or [],
            observations_summary=params.get("observations_summary"),
            current_user=current_user,
        )
        _assert_sources_accessible(fps)
        saved_proj_meta = prior_receipt.get("projection_meta") if isinstance(prior_receipt, Mapping) else {}
        stub_proj = StandalonePopulationProjection(
            schema_version=POPULATION_PROJECTION_SCHEMA,
            row_count=int((saved_proj_meta or {}).get("row_count") or 0),
            source_fingerprints=fps,
            mapping_diagnostics=dict((saved_proj_meta or {}).get("mapping_diagnostics") or {}),
            preparation_vs_production=dict((saved_proj_meta or {}).get("preparation_vs_production") or {}),
            definition_digest=str(params.get("definition_digest") or ""),
        )
        stats_run, toolkit_outputs, exec_meta = await run_in_threadpool(
            lambda: client.run_state_occupancy(
                existing_run_id=existing_toolkit_run_id,
                existing_dataset_version_id=existing_dsv,
                existing_variables=existing_vars,
                idempotency_key=idempotency_key,
            )
        )
        result_payload, summary_payload, inline_payload = _build_population_result_and_summary(
            selection_signature=selection_signature,
            params=params,
            projection=stub_proj,
            toolkit_outputs=toolkit_outputs,
            stats_run=stats_run,
            exec_meta=exec_meta,
            exec_options=resolved_opts,
        )
        return result_payload, summary_payload, inline_payload, stats_run

    # Project observations (authorizes sources before touching Stats Toolkit).
    projection = await project_population_observations_for_run(
        session,
        params=params,
        observations=resolved_obs,
        current_user=current_user,
    )
    tk_params = _build_toolkit_parameters(params, projection)
    proj_meta = {
        "row_count": int(getattr(projection, "row_count", 0) or 0),
        "mapping_diagnostics": dict(getattr(projection, "mapping_diagnostics", None) or {}),
        "preparation_vs_production": dict(getattr(projection, "preparation_vs_production", None) or {}),
        "source_fingerprints": _sanitize_source_fingerprints_for_summary(
            getattr(projection, "source_fingerprints", None) or []
        ),
    }

    # Persist pre-submit receipt so a crash after Toolkit commit can recover idempotently.
    if existing_dsv and existing_vars and isinstance(prior_receipt, Mapping) and isinstance(prior_receipt.get("toolkit_parameters"), Mapping):
        tk_params = dict(prior_receipt["toolkit_parameters"])
    receipt_state: dict[str, Any] = {
        "bms_run_id": bms_run_id,
        "selection_signature": selection_signature,
        "idempotency_key": idempotency_key,
        "dataset_version_id": existing_dsv,
        "variables": existing_vars,
        "toolkit_parameters": dict(tk_params),
        "projection_meta": proj_meta,
    }
    if receipt_path is not None:
        _atomic_write_json(receipt_path, receipt_state)

    def _on_dataset_imported(ds_info: dict[str, Any]) -> None:
        receipt_state["workspace_id"] = ds_info.get("workspace_id")
        receipt_state["dataset_version_id"] = ds_info.get("dataset_version_id")
        receipt_state["variables"] = ds_info.get("variables")
        if receipt_path is not None:
            _atomic_write_json(receipt_path, receipt_state)

    inline_row_cap = resolved_opts.get("inline_row_cap")
    force_parquet = bool(resolved_opts.get("force_parquet", False))
    row_cap = int(inline_row_cap) if inline_row_cap is not None else DEFAULT_INLINE_VECTOR_CAP
    row_count = int(getattr(projection, "row_count", 0) or 0)

    # Use direct Arrow table for large (>cap) projections when projection exposes to_pyarrow_table().
    use_arrow_direct = (
        not (existing_dsv and existing_vars)
        and (force_parquet or row_count > row_cap)
        and callable(getattr(projection, "to_pyarrow_table", None))
    )
    if use_arrow_direct:
        arrow_table = await run_in_threadpool(projection.to_pyarrow_table)
        stats_run, toolkit_outputs, exec_meta = await run_in_threadpool(
            lambda: client.run_state_occupancy(
                arrow_table=arrow_table,
                parameters=tk_params,
                dataset_name=f"bms_pop_{selection_signature[:12]}",
                idempotency_key=idempotency_key,
                inline_row_cap=row_cap,
                force_parquet=force_parquet,
                on_dataset_imported=_on_dataset_imported,
            )
        )
    else:
        cols = getattr(projection, "columns", None) or {}
        tk_inputs: dict[str, Any] = dict(tk_params)
        eff_event_mode = str(tk_params.get("event_mode") or getattr(projection, "event_mode", None) or "exclusive").strip().lower()
        has_states = isinstance(cols.get("states"), Sequence) and not isinstance(cols.get("states"), (str, bytes)) and any(v is not None for v in cols["states"])
        has_indicators = isinstance(cols.get("event_indicators"), Mapping) and bool(cols["event_indicators"])
        use_indicators = (eff_event_mode == "overlapping") or (has_indicators and not has_states)
        if use_indicators and has_indicators:
            tk_inputs["event_indicators"] = dict(cols["event_indicators"])
        for role in sorted(_TOOLKIT_SINGLE_COLUMN_ROLES):
            if role == "states" and use_indicators:
                continue
            vals = cols.get(role)
            if vals is not None:
                if role not in {"states", "groups"} and isinstance(vals, Sequence) and not isinstance(vals, (str, bytes)) and not any(v is not None for v in vals):
                    continue
                tk_inputs[role] = vals
        stats_run, toolkit_outputs, exec_meta = await run_in_threadpool(
            lambda: client.run_state_occupancy(
                tk_inputs,
                dataset_name=f"bms_pop_{selection_signature[:12]}",
                idempotency_key=idempotency_key,
                inline_row_cap=row_cap,
                force_parquet=force_parquet,
                existing_dataset_version_id=existing_dsv,
                existing_variables=existing_vars,
                on_dataset_imported=_on_dataset_imported,
            )
        )

    # Persist committed Toolkit run_id BEFORE BMS SQLite completion commit!
    receipt_state["stats_run"] = dict(stats_run)
    receipt_state["exec_meta"] = dict(exec_meta)
    if receipt_path is not None:
        _atomic_write_json(receipt_path, receipt_state)

    result_payload, summary_payload, inline_payload = _build_population_result_and_summary(
        selection_signature=selection_signature,
        params=params,
        projection=projection,
        toolkit_outputs=toolkit_outputs,
        stats_run=stats_run,
        exec_meta=exec_meta,
        exec_options=resolved_opts,
    )
    return result_payload, summary_payload, inline_payload, stats_run


async def recover_orphaned_population_run(session: AsyncSession, run: AnalysisRun) -> bool:
    """Reconcile an orphaned conformational_population run after restart if Toolkit committed.

    Returns True if reconciled to completed, False if unrecoverable (caller may mark failed).
    """
    if run.analysis_type != CONFORMATIONAL_POPULATION_ANALYSIS or run.status == "cancelled":
        return False
    artifact_dir = _artifact_dir_for_manifest(run.artifact_manifest)
    receipt = _read_json_if_exists((artifact_dir / TOOLKIT_RECEIPT_FILENAME) if artifact_dir else None)
    if not receipt:
        return False
    stats_run_rec = receipt.get("stats_run") if isinstance(receipt.get("stats_run"), Mapping) else None
    existing_run_id = (
        str(stats_run_rec.get("run_id")).strip()
        if isinstance(stats_run_rec, Mapping) and stats_run_rec.get("run_id")
        else None
    )
    existing_dsv = str(receipt.get("dataset_version_id") or "").strip() or None
    existing_vars = dict(receipt["variables"]) if isinstance(receipt.get("variables"), Mapping) else None
    idem_key = str(receipt.get("idempotency_key") or f"bms:pop:{run.id}").strip()
    if not existing_run_id and not (existing_dsv and existing_vars):
        return False

    from services import analysis_runs as analysis_runs_mod
    from starlette.concurrency import run_in_threadpool

    params = dict(run.params_json or {})
    client = stats_toolkit_client.get_stats_toolkit_client()
    try:
        if existing_run_id:
            stats_run, toolkit_outputs, exec_meta = await run_in_threadpool(
                lambda: client.run_state_occupancy(
                    existing_run_id=existing_run_id,
                    existing_dataset_version_id=existing_dsv,
                    existing_variables=existing_vars,
                    idempotency_key=idem_key,
                )
            )
        else:
            saved_proj_meta = receipt.get("projection_meta") or {}
            stub = StandalonePopulationProjection(
                schema_version=POPULATION_PROJECTION_SCHEMA,
                row_count=int(saved_proj_meta.get("row_count") or 0),
                source_fingerprints=list(saved_proj_meta.get("source_fingerprints") or []),
                mapping_diagnostics=dict(saved_proj_meta.get("mapping_diagnostics") or {}),
                preparation_vs_production=dict(saved_proj_meta.get("preparation_vs_production") or {}),
                definition_digest=str(params.get("definition_digest") or ""),
            )
            tk_params = (
                dict(receipt["toolkit_parameters"])
                if isinstance(receipt.get("toolkit_parameters"), Mapping)
                else _build_toolkit_parameters(params, stub)
            )
            stats_run, toolkit_outputs, exec_meta = await run_in_threadpool(
                lambda: client.run_state_occupancy(
                    parameters=tk_params,
                    existing_dataset_version_id=existing_dsv,
                    existing_variables=existing_vars,
                    idempotency_key=idem_key,
                )
            )
    except Exception:
        return False

    saved_proj_meta = receipt.get("projection_meta") or {}
    stub_proj = StandalonePopulationProjection(
        schema_version=POPULATION_PROJECTION_SCHEMA,
        row_count=int(saved_proj_meta.get("row_count") or toolkit_outputs.get("returned_count") or 0),
        source_fingerprints=list(saved_proj_meta.get("source_fingerprints") or []),
        mapping_diagnostics=dict(saved_proj_meta.get("mapping_diagnostics") or {}),
        preparation_vs_production=dict(saved_proj_meta.get("preparation_vs_production") or {}),
        definition_digest=str(params.get("definition_digest") or ""),
    )
    result_payload, summary_payload, inline_payload = _build_population_result_and_summary(
        selection_signature=str(run.subject_id),
        params=params,
        projection=stub_proj,
        toolkit_outputs=toolkit_outputs,
        stats_run=stats_run,
        exec_meta=exec_meta,
    )
    completed_at = datetime.utcnow()
    manifest = run.artifact_manifest if isinstance(run.artifact_manifest, dict) else analysis_runs_mod.build_artifact_manifest_for_run(run)
    summary_record = {
        "analysis_type": run.analysis_type,
        "analysis_version": run.code_version,
        "subject_kind": run.subject_kind,
        "subject_id": run.subject_id,
        "params": params,
        "input_signature": run.input_signature,
        "code_version": run.code_version,
        "started_at": (run.started_at or completed_at).isoformat(),
        "completed_at": completed_at.isoformat(),
        "recovered_after_restart": True,
        "summary": summary_payload,
        "stats_run": stats_run,
    }
    summary_path = resolve_allowed_path(str(manifest["summary_json"]))
    _atomic_write_json(summary_path, summary_record)
    result_path = resolve_allowed_path(str(manifest["result_json"]))
    _atomic_write_json(result_path, result_payload)

    await analysis_runs_mod.complete_analysis_run(
        session,
        run,
        summary_record=summary_record,
        result_payload=result_payload,
        inline_payload=inline_payload,
        artifact_manifest=manifest,
        update_design_columns=False,
        completed_at=completed_at,
        commit=True,
    )
    return True


def cancel_inflight_population_task(run_id: str) -> bool:
    task = _INFLIGHT_TASKS.get(str(run_id))
    if task is not None and not task.done():
        task.cancel()
        return True
    return False


async def _run_population_detached(
    session_factory: async_sessionmaker[AsyncSession],
    run_id: str,
    *,
    observations: Mapping[str, Any] | None = None,
    exec_options: Mapping[str, Any] | None = None,
    current_user: Any = None,
    force_refresh: bool = False,
) -> int:
    from services.analysis_subprocess import execute_analysis_run_in_session

    if observations is not None:
        _PENDING_DIRECT_OBSERVATIONS[run_id] = dict(observations)
    if exec_options:
        _PENDING_EXEC_OPTIONS[run_id] = {
            **dict(exec_options),
            "_current_user": current_user,
            "_force_refresh": force_refresh,
        }
    else:
        _PENDING_EXEC_OPTIONS[run_id] = {
            "_current_user": current_user,
            "_force_refresh": force_refresh,
        }
    try:
        async with session_factory() as worker_session:
            return await execute_analysis_run_in_session(worker_session, run_id)
    finally:
        _PENDING_DIRECT_OBSERVATIONS.pop(run_id, None)
        _PENDING_EXEC_OPTIONS.pop(run_id, None)
        _INFLIGHT_TASKS.pop(run_id, None)


async def submit_population_analysis(
    session: AsyncSession,
    payload: Mapping[str, Any],
    *,
    current_user: Any = None,
    requested_by: str = "ui",
) -> tuple[AnalysisRun, bool]:
    """Authorize, normalize, coalesce, and execute/queue a conformational_population run (R2.14)."""
    from services.analysis_runs import request_selection_analysis

    raw = dict(payload or {})
    force_refresh = bool(raw.get("force_refresh", False))
    raw_options = dict(raw.get("options") or {}) if isinstance(raw.get("options"), Mapping) else {}
    execute_mode = str(raw_options.get("execute_mode") or ("sync" if raw_options.get("execute_sync", True) else "async")).strip().lower()
    observations = raw.get("observations") if isinstance(raw.get("observations"), Mapping) else None

    normalized_params = normalize_conformational_population_params(raw)
    source_fps = await compute_population_source_fingerprints(
        session,
        sources=normalized_params.get("sources") or [],
        observations_summary=normalized_params.get("observations_summary"),
        current_user=current_user,
    )
    _assert_sources_accessible(source_fps)
    selection_signature = derive_population_selection_signature(normalized_params)

    run, cache_hit = await request_selection_analysis(
        session,
        selection_signature,
        CONFORMATIONAL_POPULATION_ANALYSIS,
        raw_params=normalized_params,
        force_refresh=force_refresh,
        requested_by=requested_by,
        subject_context={
            "selection_signature": selection_signature,
            "source_fingerprints": source_fps,
            "current_user": current_user,
        },
    )

    # Stage direct observations to Parquet on disk if queued for separate AnalysisWorker subprocess.
    if execute_mode == "async":
        if observations is not None and run.status == "queued":
            artifact_dir = _artifact_dir_for_manifest(run.artifact_manifest)
            if artifact_dir is not None:
                _write_direct_observations_parquet(artifact_dir, observations)
        return run, cache_hit

    # Coalesce concurrent sync waiters onto ONE shielded detached execution task.
    if run.status in {"queued", "running"}:
        task = _INFLIGHT_TASKS.get(run.id)
        if task is None or task.done():
            if run.status == "queued":
                raw_bind = getattr(session, "bind", None)
                if isinstance(raw_bind, AsyncEngine):
                    async_bind = raw_bind
                else:
                    sync_bind = session.get_bind()
                    sync_engine = getattr(sync_bind, "engine", sync_bind)
                    async_bind = (
                        sync_engine
                        if isinstance(sync_engine, AsyncEngine)
                        else AsyncEngine(sync_engine)
                    )
                session_factory = async_sessionmaker(bind=async_bind, expire_on_commit=False)
                task = asyncio.create_task(
                    _run_population_detached(
                        session_factory,
                        run.id,
                        observations=observations,
                        exec_options=raw_options,
                        current_user=current_user,
                        force_refresh=force_refresh,
                    )
                )
                _INFLIGHT_TASKS[run.id] = task
        if task is not None:
            run_id = str(run.id)
            # Shield so client disconnect/cancel detaches WITHOUT cancelling the durable run!
            await asyncio.shield(task)
            if session.in_transaction():
                await session.rollback()
            session.expire_all()
            refreshed = (
                await session.execute(select(AnalysisRun).where(AnalysisRun.id == run_id))
            ).scalar_one_or_none()
            if refreshed is not None:
                run = refreshed

    return run, cache_hit


async def evaluate_population_run_readback(
    session: AsyncSession,
    run: AnalysisRun,
    *,
    current_user: Any = None,
    include_result: bool = True,
) -> dict[str, Any]:
    """Strictly observational ZERO-WRITE readback for conformational_population runs (R2.15).

    NEVER commits, flushes, mutates ORM rows, or writes files to disk.
    Raises PopulationSourceAccessDeniedError when any included source is inaccessible.
    """
    from services.analysis_runs import (
        extract_stats_run,
        is_stats_toolkit_unavailable_run,
        load_analysis_result,
        load_analysis_summary,
        serialize_analysis_run,
    )

    raw_summary = load_analysis_summary(run)
    summary_outer = dict(raw_summary) if isinstance(raw_summary, Mapping) else {}
    inner = summary_outer.get("summary") if isinstance(summary_outer.get("summary"), Mapping) else summary_outer
    saved_fps = list(inner.get("source_fingerprints") or []) if isinstance(inner, Mapping) else []
    params = dict(run.params_json or {})
    saved_sources = list(params.get("sources") or [])

    saved_policies: dict[str, Mapping[str, Any]] = {}
    saved_by_key: dict[tuple[str, str], Mapping[str, Any]] = {}
    for fp in saved_fps:
        if not isinstance(fp, Mapping):
            continue
        sk = str(fp.get("source_kind") or "").lower()
        sid = str(fp.get("source_id") or "").strip()
        saved_by_key[(sk, sid)] = fp
        if isinstance(fp.get("access_policy"), Mapping):
            saved_policies[f"{sk}:{sid}"] = fp["access_policy"]

    current_fps = await compute_population_source_fingerprints(
        session,
        sources=saved_sources,
        observations_summary=params.get("observations_summary"),
        saved_access_policies=saved_policies,
        current_user=current_user,
    )
    _assert_sources_accessible(current_fps)

    # Compute per-source freshness purely in memory (zero DB/disk writes).
    per_source_status: list[dict[str, Any]] = []
    has_changed = False
    has_removed = False
    has_unknown_rev = False
    for cur in current_fps:
        sk = str(cur.get("source_kind") or "").lower()
        sid = str(cur.get("source_id") or "").strip()
        saved = saved_by_key.get((sk, sid)) or {}
        cur_status = str(cur.get("status") or "available").lower()
        saved_fp = saved.get("fingerprint")
        cur_fp = cur.get("fingerprint")
        saved_rev = saved.get("revision")
        cur_rev = cur.get("revision")
        if cur_status in {"removed", "missing"}:
            state = "removed_retained"
            stale_src = False
            removed_src = True
            unknown_src = False
            has_removed = True
        elif cur_status in {"unknown_revision", "unknown", "unsupported"} or (saved_fp is None and cur_fp is None):
            state = "unknown_revision"
            stale_src = False
            removed_src = False
            unknown_src = True
            has_unknown_rev = True
        elif saved_fp is not None and cur_fp is not None and saved_fp != cur_fp:
            state = "stale"
            stale_src = True
            removed_src = False
            unknown_src = False
            has_changed = True
        elif saved_rev is not None and cur_rev is not None and saved_rev != cur_rev:
            state = "stale"
            stale_src = True
            removed_src = False
            unknown_src = False
            has_changed = True
        else:
            state = "current"
            stale_src = False
            removed_src = False
            unknown_src = False
        per_source_status.append(
            {
                "source_kind": cur.get("source_kind"),
                "source_id": cur.get("source_id"),
                "group": cur.get("group") or saved.get("group"),
                "role": cur.get("role") or saved.get("role"),
                "saved_revision": saved_rev,
                "saved_fingerprint": saved_fp,
                "current_revision": cur_rev,
                "current_fingerprint": cur_fp,
                "state": state,
                "accessible": True,
                "stale": stale_src,
                "removed": removed_src,
                "unknown_revision": unknown_src,
            }
        )

    is_stale = bool(has_changed)
    freshness_block = {
        "stale": is_stale,
        "has_changed_sources": has_changed,
        "has_removed_sources": has_removed,
        "has_unknown_revision_sources": has_unknown_rev,
        "has_inaccessible_sources": False,
        "sources": per_source_status,
    }

    # Build non-mutating response payload with graceful offline-Toolkit degradation.
    stats_run = extract_stats_run(run)
    status = run.status
    reason: str | None = None
    error_message = run.error_message
    result_payload: Any = None
    toolkit_status = "saved_snapshot"

    if is_stats_toolkit_unavailable_run(run):
        status = "unavailable"
        reason = STATS_TOOLKIT_UNAVAILABLE_REASON
        toolkit_status = "offline"
    elif include_result and run.status == "completed":
        try:
            result_payload = load_analysis_result(run)
            if result_payload is None and stats_run is not None:
                raw_outputs = stats_toolkit_client.get_stats_toolkit_client().read_run_outputs(
                    str(stats_run["run_id"])
                )
                result_payload = {**raw_outputs, "stats_run": stats_run}
                toolkit_status = "live_toolkit"
        except StatsToolkitUnavailableError as exc:
            # Graceful offline degradation: keep saved summary readable!
            reason = STATS_TOOLKIT_UNAVAILABLE_REASON
            error_message = str(exc)
            toolkit_status = "offline"
            result_payload = None

    enriched_summary = dict(summary_outer) if summary_outer else {}
    enriched_summary["source_freshness"] = freshness_block
    enriched_summary["toolkit_status"] = toolkit_status
    if isinstance(enriched_summary.get("summary"), Mapping):
        inner_copy = dict(enriched_summary["summary"])
        inner_copy["source_freshness"] = freshness_block
        inner_copy["toolkit_status"] = toolkit_status
        enriched_summary["summary"] = inner_copy

    # Sanitize artifact manifest so no raw worker absolute paths leak.
    safe_artifacts: dict[str, Any] = {}
    for k, v in (run.artifact_manifest or {}).items():
        if isinstance(v, str) and not Path(v).is_absolute():
            safe_artifacts[k] = v
        elif isinstance(v, str):
            try:
                safe_artifacts[k] = to_allowed_relative(Path(v))
            except Exception:
                continue

    base = serialize_analysis_run(
        run,
        analysis_type=run.analysis_type,
        subject_kind=run.subject_kind,
        subject_id=run.subject_id,
        params=params,
        cache_hit=run.status == "completed" and not is_stale,
        include_result=False,
        stale=is_stale,
    )
    base["status"] = status
    base["reason"] = reason
    base["error_message"] = error_message
    base["summary"] = enriched_summary
    base["result"] = result_payload
    base["stats_run"] = stats_run
    base["artifacts"] = safe_artifacts
    return base


async def export_population_run(
    session: AsyncSession,
    run: AnalysisRun,
    *,
    export_format: str = "json",
    current_user: Any = None,
) -> tuple[str, str]:
    """Strictly observational ZERO-WRITE export of a saved population run (JSON or CSV)."""
    readback = await evaluate_population_run_readback(
        session,
        run,
        current_user=current_user,
        include_result=True,
    )
    fmt = str(export_format or "json").strip().lower()
    if fmt == "json":
        return "application/json", json.dumps(readback, indent=2, default=str)
    if fmt != "csv":
        raise ValueError(f"Unsupported export format: {export_format}")

    result = readback.get("result") if isinstance(readback.get("result"), Mapping) else {}
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "record_kind",
            "group_or_label",
            "state",
            "left_group",
            "right_group",
            "positive_count",
            "eligible_count",
            "excluded_count",
            "fraction_or_difference",
            "ci_low",
            "ci_high",
            "coverage",
            "method",
            "independent_unit",
            "unit_count",
            "unavailable_reason",
        ]
    )
    for grp in (result.get("groups") or []):
        if not isinstance(grp, Mapping):
            continue
        gname = grp.get("group", "")
        for st in (grp.get("states") or []):
            if not isinstance(st, Mapping):
                continue
            iv = st.get("interval") if isinstance(st.get("interval"), Mapping) else {}
            writer.writerow(
                [
                    "state_occupancy",
                    gname,
                    st.get("state", ""),
                    "",
                    "",
                    st.get("positive_count", ""),
                    st.get("eligible_count", ""),
                    st.get("excluded_count", ""),
                    st.get("fraction", ""),
                    iv.get("low", ""),
                    iv.get("high", ""),
                    iv.get("coverage", ""),
                    iv.get("method", ""),
                    iv.get("independent_unit", ""),
                    iv.get("unit_count", ""),
                    st.get("unavailable_reason") or iv.get("unavailable_reason") or "",
                ]
            )
    for ct in (result.get("contrasts") or []):
        if not isinstance(ct, Mapping):
            continue
        iv = ct.get("interval") if isinstance(ct.get("interval"), Mapping) else {}
        writer.writerow(
            [
                "contrast",
                ct.get("label", ""),
                ct.get("state", ""),
                ct.get("left_group", ""),
                ct.get("right_group", ""),
                "",
                "",
                "",
                ct.get("difference", ""),
                iv.get("low", ""),
                iv.get("high", ""),
                iv.get("coverage", ""),
                iv.get("method", ""),
                iv.get("independent_unit", ""),
                iv.get("unit_count", ""),
                ct.get("unavailable_reason") or iv.get("unavailable_reason") or "",
            ]
        )
    return "text/csv", buf.getvalue()
