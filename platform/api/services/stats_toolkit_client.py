"""Typed HTTP client for the standalone BioModStack Stats Toolkit service."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import stat
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any

import httpx

DEFAULT_STATS_TOOLKIT_URL = "http://127.0.0.1:18181"
DEFAULT_STATS_TOOLKIT_TIMEOUT_SECONDS = 15.0
DEFAULT_STATS_TOOLKIT_READ_TIMEOUT_SECONDS = 2.0
DEFAULT_BMS_WORKSPACE_NAME = "BioModStack analyses"
DEFAULT_BMS_WORKSPACE_DESCRIPTION = "BioModStack centralized statistical analyses"
STATS_TOOLKIT_UNAVAILABLE_REASON = "stats_toolkit_unavailable"
BMS_STATS_PARQUET_ROOT_MAP_ENV = "BMS_STATS_PARQUET_ROOT_MAP"
DEFAULT_INLINE_VECTOR_CAP = 10_000
STATE_OCCUPANCY_TOOL_ID = "descriptive.state_occupancy"
STATE_OCCUPANCY_INLINE_ROW_CAP = DEFAULT_INLINE_VECTOR_CAP
INLINE_JSON_OVERFLOW_BYTES = 12 * 1024 * 1024
TOOL_INLINE_ROW_CAPS: dict[str, int] = {
    "multivariate.pca": 5_000,
    "ranking.classification_metrics": 50_000,
}
_STATE_OCCUPANCY_STRING_ROLES = frozenset(
    {
        "states",
        "groups",
        "observation_ids",
        "unit_ids",
        "pair_ids",
        "replica_ids",
        "segment_ids",
        "exclusion_reasons",
    }
)
_STATE_OCCUPANCY_FLOAT_ROLES = frozenset(
    {
        "times",
        "durations",
        "interval_starts",
        "interval_ends",
        "weights",
        "values",
    }
)
_STATE_OCCUPANCY_LIST_ROLES = frozenset({"additional_flags"})
_STATE_OCCUPANCY_SINGLE_ROLES = (
    _STATE_OCCUPANCY_STRING_ROLES
    | _STATE_OCCUPANCY_FLOAT_ROLES
    | _STATE_OCCUPANCY_LIST_ROLES
)
_STATE_OCCUPANCY_VECTOR_ROLES = _STATE_OCCUPANCY_SINGLE_ROLES | frozenset({"event_indicators"})

_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SHA256_CHUNK_BYTES = 1024 * 1024
_NON_TERMINAL_RUN_STATUSES = frozenset({"accepted", "validating", "prepared", "queued", "running"})
_WORKSPACE_CACHE_LOCK = threading.Lock()
_WORKSPACE_ID_CACHE: dict[tuple[str, str], str] = {}
_NON_VECTOR_LIST_KEYS = frozenset(
    {
        "enrichment_fractions",
        "top_k",
        "feature_names",
        "factor_a_level_order",
        "factor_b_level_order",
        "level_order",
        "interactions",
        "histogram_range",
        "objectives",
        "categories",
        "unknown_labels",
        "group_order",
        "contrasts",
        "sensitivity_block_sizes",
        "sensitivity_block_durations",
    }
)
_STRING_VECTOR_KEYS = frozenset(
    {
        "groups",
        "subject_ids",
        "within_levels",
        "factor_a",
        "factor_b",
        "group_ids",
        "sample_labels",
        "group_labels",
        "pair_labels",
        "labels",
    }
)
_SIMPLE_VECTOR_KEYS = frozenset(
    {
        "values",
        "times",
        "groups",
        "subject_ids",
        "within_levels",
        "factor_a",
        "factor_b",
        "group_ids",
        "before",
        "after",
        "pair_labels",
        "sample1",
        "sample2",
        "sample_a",
        "sample_b",
        "counts_a",
        "counts_b",
        "group1",
        "group2",
        "p_values",
        "labels",
        "response",
    }
)


class StatsToolkitError(RuntimeError):
    """Base error for Stats Toolkit service interactions."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class StatsToolkitUnavailableError(StatsToolkitError):
    """Raised when the Stats Toolkit service is unreachable, times out, or returns 5xx."""


class StatsToolkitValidationError(StatsToolkitError):
    """Raised when the Stats Toolkit rejects inputs with HTTP 422."""


class StatsToolkitNotFoundError(StatsToolkitError):
    """Raised when a requested tool or run does not exist (HTTP 404)."""


def clear_workspace_cache() -> None:
    """Clear the process-local workspace ID cache (primarily for tests)."""
    with _WORKSPACE_CACHE_LOCK:
        _WORKSPACE_ID_CACHE.clear()


def translate_local_parquet_path(local_path: str | Path) -> str | None:
    """Translate a host Parquet path to a container path using BMS_STATS_PARQUET_ROOT_MAP.

    BMS_STATS_PARQUET_ROOT_MAP accepts semicolon-separated host_prefix=container_prefix
    entries. Resolved realpath containment is enforced to reject symlink escapes and
    path traversal outside host_prefix.
    """
    raw_map = (os.environ.get(BMS_STATS_PARQUET_ROOT_MAP_ENV) or "").strip()
    if not raw_map:
        return None
    raw_local = str(local_path)
    if not raw_local or chr(0) in raw_local:
        return None
    candidate = Path(raw_local)
    if not candidate.is_absolute():
        try:
            from paths import resolve_runtime_data_path
            candidate = resolve_runtime_data_path(raw_local)
        except Exception:
            return None
        if not candidate.is_absolute():
            return None
    resolved_target = Path(os.path.realpath(candidate))

    mappings: list[tuple[Path, str]] = []
    for entry in raw_map.split(";"):
        item = entry.strip()
        if not item or "=" not in item:
            continue
        host_raw, container_raw = item.split("=", 1)
        host_prefix = host_raw.strip()
        container_prefix = container_raw.strip()
        if not host_prefix or not container_prefix or chr(0) in host_prefix or chr(0) in container_prefix:
            continue
        if not Path(host_prefix).is_absolute() or not PurePosixPath(container_prefix).is_absolute():
            continue
        host_root_real = Path(os.path.realpath(host_prefix))
        mappings.append((host_root_real, container_prefix))

    mappings.sort(key=lambda pair: (len(pair[0].parts), len(str(pair[0]))), reverse=True)
    for host_root_real, container_prefix in mappings:
        if resolved_target != host_root_real and resolved_target.is_relative_to(host_root_real):
            rel = resolved_target.relative_to(host_root_real)
            mapped = PurePosixPath(container_prefix) / PurePosixPath(*rel.parts)
            return str(mapped)
    return None


def _stream_sha256(local_path: Path) -> str:
    try:
        with local_path.open("rb") as handle:
            meta = os.fstat(handle.fileno())
            if not stat.S_ISREG(meta.st_mode):
                raise StatsToolkitValidationError(f"Local Parquet path is not a regular file: {local_path}")
            hasher = hashlib.sha256()
            while True:
                chunk = handle.read(_SHA256_CHUNK_BYTES)
                if not chunk:
                    break
                hasher.update(chunk)
            return hasher.hexdigest()
    except StatsToolkitValidationError:
        raise
    except OSError as exc:
        raise StatsToolkitValidationError(f"Local Parquet file is not readable: {local_path}") from exc


def _resolve_base_url(base_url: str | None = None) -> str:
    raw = (base_url or os.environ.get("BMS_STATS_TOOLKIT_URL") or DEFAULT_STATS_TOOLKIT_URL).strip()
    return raw.rstrip("/")


def _resolve_timeout(timeout: float | None = None, *, default: float = DEFAULT_STATS_TOOLKIT_TIMEOUT_SECONDS) -> float:
    if timeout is not None:
        return float(timeout)
    env_val = os.environ.get("BMS_STATS_TOOLKIT_TIMEOUT_SECONDS")
    if env_val:
        try:
            parsed = float(env_val)
            if parsed > 0:
                return parsed
        except ValueError:
            pass
    return default


def _extract_method_version(envelope: dict[str, Any], result: dict[str, Any]) -> str | None:
    mv = result.get("method_version")
    if isinstance(mv, str) and mv.strip():
        return mv.strip()
    provenance = envelope.get("provenance")
    if isinstance(provenance, dict):
        pmv = provenance.get("method_version")
        if isinstance(pmv, str) and pmv.strip():
            return pmv.strip()
    return None


def _inline_row_cap_for_tool(tool_id: str, override: int | None = None) -> int:
    if override is not None:
        return max(1, int(override))
    return TOOL_INLINE_ROW_CAPS.get(tool_id, DEFAULT_INLINE_VECTOR_CAP)


def _estimate_input_vector_count(tool_id: str, inputs: dict[str, Any]) -> int:
    if not isinstance(inputs, dict):
        return 0
    if tool_id == "multivariate.pca":
        matrix = inputs.get("matrix")
        counts = [len(matrix)] if isinstance(matrix, (list, tuple)) else []
        for label_key in ("sample_labels", "group_labels"):
            raw = inputs.get(label_key)
            if isinstance(raw, (list, tuple)):
                counts.append(len(raw))
        return max(counts, default=0)
    if tool_id == "models.logistic_regression":
        x_val = inputs.get("x")
        y_val = inputs.get("y")
        counts = []
        if isinstance(x_val, (list, tuple)):
            counts.append(len(x_val))
        if isinstance(y_val, (list, tuple)):
            counts.append(len(y_val))
        return max(counts, default=0)
    if tool_id == "ranking.classification_metrics":
        counts = []
        for key in ("labels", "scores"):
            raw = inputs.get(key)
            if isinstance(raw, (list, tuple)):
                counts.append(len(raw))
        comp = inputs.get("comparison_series")
        if isinstance(comp, dict):
            for val in comp.values():
                if isinstance(val, (list, tuple)):
                    counts.append(len(val))
        return max(counts, default=0)
    if tool_id == STATE_OCCUPANCY_TOOL_ID:
        counts: list[int] = []
        for role in _STATE_OCCUPANCY_SINGLE_ROLES:
            raw = inputs.get(role)
            if isinstance(raw, (list, tuple)):
                counts.append(len(raw))
        indicators = inputs.get("event_indicators")
        if isinstance(indicators, dict):
            for val in indicators.values():
                if isinstance(val, (list, tuple)):
                    counts.append(len(val))
        return max(counts, default=0)
    if tool_id == STATE_OCCUPANCY_TOOL_ID:
        indicators = inputs.get("event_indicators")
        if "event_indicators" in inputs:
            consumed_keys.add("event_indicators")
        if isinstance(indicators, dict) and indicators:
            ind_cols: list[str] = []
            for state_name, state_vals in indicators.items():
                if not isinstance(state_vals, (list, tuple)):
                    raise StatsToolkitValidationError(
                        f"event_indicators.{state_name} must be a sequence"
                    )
                converted = [None if v is None else int(v) for v in state_vals]
                ind_cols.append(_add_column(str(state_name), converted, "int", exact_name=True))
            column_bindings["event_indicators"] = ind_cols
        elif indicators is not None:
            raise StatsToolkitValidationError("event_indicators must be a non-empty mapping")
        for role in sorted(_STATE_OCCUPANCY_SINGLE_ROLES):
            if role not in inputs:
                continue
            consumed_keys.add(role)
            raw_col = inputs.get(role)
            if raw_col is None:
                continue
            if not isinstance(raw_col, (list, tuple)):
                raise StatsToolkitValidationError(f"{tool_id} role '{role}' must be a sequence")
            if role in _STATE_OCCUPANCY_STRING_ROLES:
                col_name = _add_column(role, [None if v is None else str(v) for v in raw_col], "string")
            elif role in _STATE_OCCUPANCY_FLOAT_ROLES:
                col_name = _add_column(role, [None if v is None else float(v) for v in raw_col], "float")
            else:
                col_name = _add_column(
                    role,
                    [None if v is None else [str(item) for item in v] for v in raw_col],
                    "list_string",
                )
            column_bindings[role] = [col_name]

    elif tool_id in {"descriptive.summary", "inference.correlation_matrix"}:
        cols = inputs.get("columns")
        if isinstance(cols, dict):
            return max((len(v) for v in cols.values() if isinstance(v, (list, tuple))), default=0)
        return 0

    max_len = 0
    for key, val in inputs.items():
        if key in _NON_VECTOR_LIST_KEYS:
            continue
        if isinstance(val, (list, tuple)):
            if len(val) > max_len:
                max_len = len(val)
        elif isinstance(val, dict):
            for sub in val.values():
                if isinstance(sub, (list, tuple)) and len(sub) > max_len:
                    max_len = len(sub)
    return max_len


def _serialized_json_byte_size(inputs: dict[str, Any]) -> int:
    return len(json.dumps(inputs, separators=(",", ":"), allow_nan=False).encode("utf-8"))


def _resolve_dataset_column_bindings(
    dataset: dict[str, Any],
    column_bindings: dict[str, list[str]],
) -> tuple[str, dict[str, list[str]]]:
    dataset_version_id = str(dataset.get("dataset_version_id") or "").strip()
    if not dataset_version_id:
        raise StatsToolkitUnavailableError(
            "Stats Toolkit dataset import response missing dataset_version_id"
        )
    columns = dataset.get("columns")
    if not isinstance(columns, list):
        raise StatsToolkitUnavailableError(
            "Stats Toolkit dataset import response missing columns list"
        )

    name_to_id: dict[str, str] = {}
    for col in columns:
        if not isinstance(col, dict):
            continue
        col_id = str(col.get("column_id") or "").strip()
        if not col_id:
            continue
        display = col.get("display_name")
        source = col.get("source_name")
        if isinstance(display, str) and display and display not in name_to_id:
            name_to_id[display] = col_id
        if isinstance(source, str) and source and source not in name_to_id:
            name_to_id[source] = col_id

    resolved_variables: dict[str, list[str]] = {}
    for role, col_names in column_bindings.items():
        if not isinstance(col_names, list) or not col_names:
            raise StatsToolkitValidationError(
                f"column_bindings role '{role}' must be a non-empty list of column names"
            )
        bound_ids: list[str] = []
        for col_name in col_names:
            col_id = name_to_id.get(col_name)
            if not col_id:
                raise StatsToolkitValidationError(
                    f"Column '{col_name}' for role '{role}' not found in registered dataset {dataset_version_id}"
                )
            bound_ids.append(col_id)
        resolved_variables[role] = bound_ids
    return dataset_version_id, resolved_variables


def _serialize_inputs_to_parquet(
    tool_id: str,
    inputs: dict[str, Any],
) -> tuple[bytes, dict[str, list[str]], dict[str, Any]]:
    """Lazily build Parquet bytes, column_bindings, and residual scalar parameters for dataset-backed runs."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    raw_columns: dict[str, tuple[list[Any], str]] = {}
    column_bindings: dict[str, list[str]] = {}
    parameters: dict[str, Any] = {}
    consumed_keys: set[str] = set()

    def _add_column(preferred: str, values: list[Any], kind: str, *, exact_name: bool = False) -> str:
        name = str(preferred)
        if not name or name == "row_locator":
            if exact_name:
                raise StatsToolkitValidationError(f"Invalid Parquet column name for {tool_id}: {preferred!r}")
            name = f"__bms_{preferred or 'col'}"
        if name in raw_columns:
            if exact_name:
                raise StatsToolkitValidationError(f"Duplicate Parquet column name '{name}' for {tool_id}")
            suffix = 1
            candidate = f"__bms_{name}"
            while candidate in raw_columns:
                suffix += 1
                candidate = f"__bms_{name}_{suffix}"
            name = candidate
        raw_columns[name] = (list(values), kind)
        return name

    if tool_id in {"descriptive.summary", "inference.correlation_matrix"}:
        cols_map = inputs.get("columns")
        if not isinstance(cols_map, dict) or not cols_map:
            raise StatsToolkitValidationError(f"{tool_id} requires non-empty columns mapping for Parquet overflow")
        bound_cols: list[str] = []
        for col_name, col_vals in cols_map.items():
            if not isinstance(col_vals, (list, tuple)):
                raise StatsToolkitValidationError(f"{tool_id} column '{col_name}' must be a sequence")
            bound_cols.append(_add_column(str(col_name), list(col_vals), "float", exact_name=True))
        column_bindings["columns"] = bound_cols
        consumed_keys.add("columns")

    elif tool_id == "ranking.classification_metrics":
        comp = inputs.get("comparison_series")
        if isinstance(comp, dict) and comp:
            comp_cols: list[str] = []
            for series_name, series_vals in comp.items():
                if not isinstance(series_vals, (list, tuple)):
                    raise StatsToolkitValidationError(f"comparison_series.{series_name} must be a sequence")
                comp_cols.append(_add_column(str(series_name), list(series_vals), "float", exact_name=True))
            column_bindings["comparison_series"] = comp_cols
            consumed_keys.add("comparison_series")
        labels = inputs.get("labels")
        scores = inputs.get("scores")
        if not isinstance(labels, (list, tuple)) or not isinstance(scores, (list, tuple)):
            raise StatsToolkitValidationError("ranking.classification_metrics requires labels and scores vectors")
        column_bindings["labels"] = [_add_column("labels", [int(v) for v in labels], "int")]
        column_bindings["scores"] = [_add_column("scores", list(scores), "float")]
        consumed_keys.update({"labels", "scores"})

    elif tool_id == "multivariate.pca":
        matrix = inputs.get("matrix")
        if not isinstance(matrix, (list, tuple)) or not matrix or not isinstance(matrix[0], (list, tuple)):
            raise StatsToolkitValidationError("multivariate.pca requires a non-empty 2D matrix")
        n_features = len(matrix[0])
        raw_names = inputs.get("feature_names")
        if isinstance(raw_names, (list, tuple)) and len(raw_names) == n_features:
            feature_names = [str(name) for name in raw_names]
        else:
            feature_names = [f"feature_{j}" for j in range(n_features)]
        matrix_cols: list[str] = []
        for j, fname in enumerate(feature_names):
            col_vals = [row[j] for row in matrix]
            matrix_cols.append(_add_column(fname, col_vals, "float", exact_name=True))
        column_bindings["matrix"] = matrix_cols
        consumed_keys.add("matrix")
        for label_role in ("sample_labels", "group_labels"):
            raw_labels = inputs.get(label_role)
            if isinstance(raw_labels, (list, tuple)) and raw_labels:
                column_bindings[label_role] = [_add_column(label_role, [str(v) for v in raw_labels], "string")]
                consumed_keys.add(label_role)

    elif tool_id == "models.logistic_regression":
        x_mat = inputs.get("x")
        y_vec = inputs.get("y")
        if (
            not isinstance(x_mat, (list, tuple))
            or not x_mat
            or not isinstance(x_mat[0], (list, tuple))
            or not isinstance(y_vec, (list, tuple))
        ):
            raise StatsToolkitValidationError("models.logistic_regression requires non-empty x matrix and y vector")
        n_features = len(x_mat[0])
        raw_names = inputs.get("feature_names")
        if isinstance(raw_names, (list, tuple)) and len(raw_names) == n_features:
            feature_names = [str(name) for name in raw_names]
        else:
            feature_names = [f"x_{j}" for j in range(n_features)]
        x_cols: list[str] = []
        for j, fname in enumerate(feature_names):
            x_cols.append(_add_column(fname, [row[j] for row in x_mat], "float", exact_name=True))
        column_bindings["x"] = x_cols
        column_bindings["y"] = [_add_column("y", [int(v) for v in y_vec], "int")]
        consumed_keys.update({"x", "y"})

    elif tool_id in {"models.linear_mixed_effects", "models.robust_linear", "models.multiple_ols"}:
        for role, kind in (
            ("numeric_predictors", "float"),
            ("categorical_predictors", "string"),
            ("random_slope_predictors", "float"),
        ):
            rows = inputs.get(role)
            if isinstance(rows, (list, tuple)) and rows and isinstance(rows[0], dict):
                keys = list(rows[0].keys())
                role_cols: list[str] = []
                for pred_key in keys:
                    col_vals = [str(row[pred_key]) if kind == "string" else row[pred_key] for row in rows]
                    role_cols.append(_add_column(str(pred_key), col_vals, kind, exact_name=True))
                column_bindings[role] = role_cols
                consumed_keys.add(role)
        response = inputs.get("response")
        if not isinstance(response, (list, tuple)):
            raise StatsToolkitValidationError(f"{tool_id} requires response vector for Parquet overflow")
        column_bindings["response"] = [_add_column("response", list(response), "float")]
        consumed_keys.add("response")
        group_ids = inputs.get("group_ids")
        if isinstance(group_ids, (list, tuple)):
            column_bindings["group_ids"] = [_add_column("group_ids", [str(v) for v in group_ids], "string")]
            consumed_keys.add("group_ids")

    elif tool_id == STATE_OCCUPANCY_TOOL_ID:
        ev_ind = inputs.get("event_indicators")
        if isinstance(ev_ind, dict) and ev_ind:
            ind_cols: list[str] = []
            for state_key, ind_vals in ev_ind.items():
                if not isinstance(ind_vals, (list, tuple)):
                    raise StatsToolkitValidationError(
                        f"event_indicators.{state_key} must be a sequence"
                    )
                clean_ind = [None if v is None else int(bool(v) if isinstance(v, bool) else v) for v in ind_vals]
                ind_cols.append(_add_column(str(state_key), clean_ind, "int", exact_name=True))
            column_bindings["event_indicators"] = ind_cols
            consumed_keys.add("event_indicators")
        for role in sorted(_STATE_OCCUPANCY_SINGLE_ROLES):
            val = inputs.get(role)
            if val is None:
                consumed_keys.add(role)
                continue
            if not isinstance(val, (list, tuple)):
                continue
            if len(val) == 0:
                consumed_keys.add(role)
                continue
            if role in _STATE_OCCUPANCY_STRING_ROLES:
                clean_str = [None if v is None else str(v) for v in val]
                col_name = _add_column(role, clean_str, "string")
            elif role in _STATE_OCCUPANCY_LIST_ROLES:
                clean_lists = [
                    None if v is None else [str(item) for item in v]
                    for v in val
                ]
                col_name = _add_column(role, clean_lists, "list_string")
            else:
                col_name = _add_column(role, list(val), "float")
            column_bindings[role] = [col_name]
            consumed_keys.add(role)

    else:
        for key, val in inputs.items():
            if key in _SIMPLE_VECTOR_KEYS and isinstance(val, (list, tuple)) and val:
                is_str_role = key in _STRING_VECTOR_KEYS and not (
                    tool_id == "ranking.classification_metrics" and key == "labels"
                )
                if is_str_role or isinstance(val[0], str):
                    col_name = _add_column(key, [str(v) for v in val], "string")
                else:
                    col_name = _add_column(key, list(val), "float")
                column_bindings[key] = [col_name]
                consumed_keys.add(key)

    if not raw_columns or not column_bindings:
        raise StatsToolkitValidationError(
            f"Tool '{tool_id}' inputs cannot be serialized into columnar Parquet overflow"
        )

    row_lengths = {len(vals) for vals, _kind in raw_columns.values()}
    if len(row_lengths) > 1:
        if tool_id == "descriptive.summary":
            max_rows = max(row_lengths)
            for col_name, (vals, kind) in list(raw_columns.items()):
                if len(vals) < max_rows:
                    raw_columns[col_name] = (vals + [None] * (max_rows - len(vals)), kind)
        else:
            raise StatsToolkitValidationError(
                f"Cannot pack unequal-length vectors ({sorted(row_lengths)}) for '{tool_id}' into Parquet dataset"
            )

    arrow_cols: dict[str, Any] = {}
    for col_name, (vals, kind) in raw_columns.items():
        if kind == "int":
            arrow_cols[col_name] = pa.array(vals, type=pa.int64())
        elif kind == "string":
            arrow_cols[col_name] = pa.array(vals, type=pa.string())
        elif kind == "list_string":
            arrow_cols[col_name] = pa.array(vals, type=pa.list_(pa.string()))
        else:
            arrow_cols[col_name] = pa.array(vals, type=pa.float64(), from_pandas=False)

    table = pa.table(arrow_cols)
    buf = io.BytesIO()
    pq.write_table(table, buf, compression="snappy")

    for key, val in inputs.items():
        if key not in consumed_keys:
            if tool_id == STATE_OCCUPANCY_TOOL_ID and val is None:
                continue
            parameters[key] = val

    return buf.getvalue(), column_bindings, parameters


def _has_nonfinite_state_occupancy_float(inputs: dict[str, Any]) -> bool:
    for role in _STATE_OCCUPANCY_FLOAT_ROLES:
        raw = inputs.get(role)
        if not isinstance(raw, (list, tuple)):
            continue
        for v in raw:
            if v is not None:
                try:
                    if not math.isfinite(float(v)):
                        return True
                except (TypeError, ValueError):
                    return True
    return False


def _serialize_state_occupancy_table_to_parquet(
    table: Any,
    *,
    event_indicator_columns: list[str] | None = None,
    event_mode: str | None = None,
) -> tuple[bytes, dict[str, list[str]]]:
    """Serialize a projected PyArrow Table into Parquet bytes + variable bindings for descriptive.state_occupancy."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    if not isinstance(table, pa.Table):
        raise StatsToolkitValidationError("arrow_table must be a pyarrow.Table")
    if table.num_rows == 0:
        raise StatsToolkitValidationError("arrow_table must contain at least one row")

    selected_cols: dict[str, Any] = {}
    column_bindings: dict[str, list[str]] = {}

    eff_mode = str(event_mode or "").strip().lower()
    explicit_indicators = list(event_indicator_columns or [])
    prefixed_indicators = [
        name for name in table.column_names if name.startswith("event_indicators.")
    ]
    has_nonnull_states = (
        "states" in table.column_names
        and not pa.types.is_null(table["states"].type)
        and int(table["states"].null_count) < table.num_rows
    )
    if eff_mode == "overlapping":
        include_indicators = True
        include_states = False
    elif eff_mode in {"exclusive", "binary"}:
        include_states = has_nonnull_states
        include_indicators = not has_nonnull_states
    else:
        include_indicators = bool(explicit_indicators or prefixed_indicators)
        include_states = True
    ind_col_names: list[str] = []
    if include_indicators:
        for src_name in explicit_indicators:
            if src_name not in table.column_names:
                raise StatsToolkitValidationError(
                    f"Event indicator column '{src_name}' missing from Arrow table"
                )
            col = table[src_name]
            if pa.types.is_null(col.type):
                col = pa.nulls(table.num_rows, type=pa.int64())
            elif pa.types.is_boolean(col.type):
                col = col.cast(pa.int8())
            selected_cols[src_name] = col
            ind_col_names.append(src_name)
        for src_name in prefixed_indicators:
            state_key = src_name[len("event_indicators."):]
            if not state_key or state_key in selected_cols:
                continue
            col = table[src_name]
            if pa.types.is_null(col.type):
                col = pa.nulls(table.num_rows, type=pa.int64())
            elif pa.types.is_boolean(col.type):
                col = col.cast(pa.int8())
            selected_cols[state_key] = col
            ind_col_names.append(state_key)
        if ind_col_names:
            column_bindings["event_indicators"] = ind_col_names

    for role in sorted(_STATE_OCCUPANCY_SINGLE_ROLES):
        if role == "states" and not include_states:
            continue
        if role not in table.column_names:
            continue
        col = table[role]
        if pa.types.is_null(col.type):
            continue
        if role not in {"states", "groups"} and int(col.null_count) >= table.num_rows:
            continue
        target_name = role
        if target_name in selected_cols:
            suffix = 1
            target_name = f"__bms_{role}"
            while target_name in selected_cols:
                suffix += 1
                target_name = f"__bms_{role}_{suffix}"
        selected_cols[target_name] = col
        column_bindings[role] = [target_name]

    if not selected_cols or not column_bindings:
        raise StatsToolkitValidationError(
            "Arrow table contains no descriptive.state_occupancy columns"
        )
    out_table = pa.table(selected_cols)
    buf = io.BytesIO()
    pq.write_table(out_table, buf, compression="snappy")
    return buf.getvalue(), column_bindings


class StatsToolkitClient:
    """Synchronous httpx client for calling the standalone Stats Toolkit API."""

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = _resolve_base_url(base_url)
        self.timeout = _resolve_timeout(timeout)
        self._transport = transport

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        from biomodstack_runtime_profile import install_feature_enabled

        if not install_feature_enabled("stats"):
            raise StatsToolkitUnavailableError("Stats Toolkit module is disabled for this installation")
        if self.base_url.lower() in {"", "off", "disabled", "none"}:
            raise StatsToolkitUnavailableError("Stats Toolkit client disabled by configuration")
        effective_timeout = self.timeout if timeout is None else float(timeout)
        url = f"{self.base_url}{path}"
        request_kwargs: dict[str, Any] = {
            "params": params,
            "headers": headers,
        }
        if json_body is not None:
            request_kwargs["json"] = json_body
        if data is not None:
            request_kwargs["data"] = data
        if files is not None:
            request_kwargs["files"] = files
        try:
            with httpx.Client(timeout=effective_timeout, transport=self._transport) as client:
                response = client.request(
                    method,
                    url,
                    **request_kwargs,
                )
        except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError) as exc:
            raise StatsToolkitUnavailableError(
                f"Stats Toolkit unavailable at {self.base_url}: {exc}"
            ) from exc
        except httpx.HTTPError as exc:
            raise StatsToolkitUnavailableError(
                f"Stats Toolkit HTTP transport error at {self.base_url}: {exc}"
            ) from exc
        except Exception as exc:
            if type(exc).__name__ == "SocketBlockedError":
                raise StatsToolkitUnavailableError(
                    f"Stats Toolkit unreachable (network sockets blocked): {exc}"
                ) from exc
            raise

        if response.status_code == 404:
            raise StatsToolkitNotFoundError(
                self._extract_detail(response, f"Not found: {path}"),
                status_code=404,
            )
        if response.status_code == 422:
            raise StatsToolkitValidationError(
                self._extract_detail(response, f"Validation failed for {path}"),
                status_code=422,
            )
        if response.status_code >= 500:
            raise StatsToolkitUnavailableError(
                f"Stats Toolkit returned HTTP {response.status_code}: {self._extract_detail(response, 'server error')}",
                status_code=response.status_code,
            )
        if response.status_code >= 400:
            raise StatsToolkitError(
                f"Stats Toolkit returned HTTP {response.status_code}: {self._extract_detail(response, 'request error')}",
                status_code=response.status_code,
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise StatsToolkitUnavailableError("Stats Toolkit returned non-JSON response") from exc
        if not isinstance(data, dict):
            raise StatsToolkitUnavailableError("Stats Toolkit returned unexpected JSON payload")
        return data

    @staticmethod
    def _extract_detail(response: httpx.Response, fallback: str) -> str:
        try:
            payload = response.json()
            if isinstance(payload, dict):
                detail = payload.get("detail") or payload.get("error")
                if isinstance(detail, dict):
                    return str(detail.get("message") or detail)
                if detail is not None:
                    return str(detail)
        except ValueError:
            pass
        return response.text.strip() or fallback

    def health_ready(self) -> dict[str, Any]:
        return self._request("GET", "/health/ready", timeout=DEFAULT_STATS_TOOLKIT_READ_TIMEOUT_SECONDS)

    def list_capabilities(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/capabilities", timeout=DEFAULT_STATS_TOOLKIT_READ_TIMEOUT_SECONDS)

    def supports_condition_labels(self, tool_id: str) -> bool:
        if tool_id not in {'inference.paired_t','inference.wilcoxon_signed_rank'}:
            return False
        try:
            contract = self._request('GET', '/api/v1/tools/'+tool_id, timeout=DEFAULT_STATS_TOOLKIT_READ_TIMEOUT_SECONDS)
        except StatsToolkitError:
            return False
        schema = contract.get('request_schema') or {}
        return {'before_label','after_label'}.issubset(schema.get('properties') or {})

    def list_tools(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/tools", timeout=DEFAULT_STATS_TOOLKIT_READ_TIMEOUT_SECONDS)

    def list_workspaces(self, *, offset: int = 0, limit: int = 100) -> list[dict[str, Any]]:
        data = self._request(
            "GET",
            "/api/v1/workspaces",
            params={"offset": int(offset), "limit": int(limit)},
            timeout=DEFAULT_STATS_TOOLKIT_READ_TIMEOUT_SECONDS,
        )
        workspaces = data.get("workspaces")
        if not isinstance(workspaces, list):
            raise StatsToolkitUnavailableError("Stats Toolkit workspaces response missing list")
        return [item for item in workspaces if isinstance(item, dict)]

    def create_workspace(self, name: str, description: str = "") -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/workspaces",
            json_body={"name": name, "description": description},
        )

    def resolve_workspace_id(self, *, name: str = DEFAULT_BMS_WORKSPACE_NAME) -> str:
        """Resolve the shared BMS Toolkit workspace ID once per process (D1)."""
        override = (os.environ.get("BMS_STATS_TOOLKIT_WORKSPACE_ID") or "").strip()
        if override:
            return override

        cache_key = (self.base_url, name)
        with _WORKSPACE_CACHE_LOCK:
            cached = _WORKSPACE_ID_CACHE.get(cache_key)
            if cached:
                return cached

            # Paginate workspaces to locate an active match by exact name.
            matched_id: str | None = None
            archived_fallback: str | None = None
            offset = 0
            page_size = 100
            for _ in range(50):
                page = self.list_workspaces(offset=offset, limit=page_size)
                for ws in page:
                    if ws.get("name") != name:
                        continue
                    ws_id = str(ws.get("workspace_id") or ws.get("id") or "").strip()
                    if not ws_id:
                        continue
                    status = str(ws.get("status") or "active").strip().lower()
                    if status != "archived":
                        matched_id = ws_id
                        break
                    if archived_fallback is None:
                        archived_fallback = ws_id
                if matched_id is not None or len(page) < page_size:
                    break
                offset += page_size

            if matched_id is None:
                created = self.create_workspace(name, DEFAULT_BMS_WORKSPACE_DESCRIPTION)
                ws_id = str(created.get("workspace_id") or created.get("id") or "").strip()
                if not ws_id:
                    raise StatsToolkitUnavailableError("Stats Toolkit create_workspace response missing workspace_id")
                matched_id = ws_id

            _WORKSPACE_ID_CACHE[cache_key] = matched_id
            return matched_id

    def execute_tool(self, tool_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        envelope = self._request("POST", f"/api/v1/tools/{tool_id}/execute", json_body=payload)
        result = envelope.get("result")
        if not isinstance(result, dict):
            raise StatsToolkitUnavailableError(f"Stats Toolkit response for {tool_id} missing result object")
        return result

    def create_run(
        self,
        workspace_id: str,
        tool_id: str,
        inputs: dict[str, Any],
        *,
        schema_version: str = "1.0",
        idempotency_key: str | None = None,
        title: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "schema_version": schema_version,
            "workspace_id": workspace_id,
            "tool_id": tool_id,
            "inputs": inputs,
        }
        if title and title.strip():
            body["title"] = title.strip()[:200]
        if notes and notes.strip():
            body["notes"] = notes.strip()[:4000]
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return self._request("POST", "/api/v1/runs", json_body=body, headers=headers)

    def get_run(self, run_id: str) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/api/v1/runs/{run_id}",
            timeout=DEFAULT_STATS_TOOLKIT_READ_TIMEOUT_SECONDS,
        )

    def update_run_metadata(
        self,
        run_id: str,
        *,
        title: Any = ...,
        notes: Any = ...,
        figure_settings: Any = ...,
        figure_settings_patch: Any = ...,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if title is not ...:
            body["title"] = title[:200] if isinstance(title, str) else title
        if notes is not ...:
            body["notes"] = notes[:4000] if isinstance(notes, str) else notes
        if figure_settings is not ...:
            body["figure_settings"] = figure_settings
        if figure_settings_patch is not ...:
            body["figure_settings_patch"] = figure_settings_patch
        return self._request(
            "PATCH",
            f"/api/v1/runs/{run_id}",
            json_body=body,
            timeout=DEFAULT_STATS_TOOLKIT_READ_TIMEOUT_SECONDS,
        )

    def _finalize_run(
        self,
        envelope: dict[str, Any],
        *,
        tool_id: str,
        resolved_ws: str,
        poll_timeout: float | None = None,
        poll_interval: float = 0.05,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        run_id = str(envelope.get("run_id") or "").strip()
        if not run_id:
            raise StatsToolkitUnavailableError(f"Stats Toolkit run for {tool_id} missing run_id")

        status = str(envelope.get("status") or "").strip().lower()
        if status in _NON_TERMINAL_RUN_STATUSES:
            budget = float(self.timeout if poll_timeout is None else poll_timeout)
            deadline = time.monotonic() + max(0.05, budget)
            delay = max(0.01, float(poll_interval))
            polls = 0
            while status in _NON_TERMINAL_RUN_STATUSES and time.monotonic() < deadline and polls < 60:
                time.sleep(min(delay, max(0.01, deadline - time.monotonic())))
                envelope = self.get_run(run_id)
                status = str(envelope.get("status") or "").strip().lower()
                delay = min(delay * 1.5, 0.5)
                polls += 1
            if status in _NON_TERMINAL_RUN_STATUSES:
                raise StatsToolkitUnavailableError(
                    f"Stats Toolkit run {run_id} did not reach terminal state (status={status})"
                )

        if status == "rejected":
            err = envelope.get("error")
            detail = err.get("message") if isinstance(err, dict) else str(err or "rejected")
            raise StatsToolkitValidationError(f"Stats Toolkit rejected run {run_id}: {detail}")
        if status != "completed":
            err = envelope.get("error")
            detail = err.get("message") if isinstance(err, dict) else str(err or status)
            if status == "recovery_required":
                raise StatsToolkitUnavailableError(f"Stats Toolkit run {run_id} requires recovery: {detail}")
            raise StatsToolkitError(f"Stats Toolkit run {run_id} ended with status={status}: {detail}")

        result = envelope.get("result")
        if not isinstance(result, dict):
            raise StatsToolkitUnavailableError(f"Stats Toolkit run {run_id} missing result object")

        tool_obj = envelope.get("tool") if isinstance(envelope.get("tool"), dict) else {}
        run_ref: dict[str, Any] = {
            "run_id": run_id,
            "workspace_id": str(envelope.get("workspace_id") or resolved_ws),
            "tool_id": str(envelope.get("tool_id") or tool_obj.get("id") or tool_id),
            "tool_version": str(envelope.get("tool_version") or tool_obj.get("version") or "1.0.0"),
            "method_version": _extract_method_version(envelope, result),
        }
        return run_ref, result

    def run_tool(
        self,
        workspace_id: str | None,
        tool_id: str,
        inputs: dict[str, Any],
        idempotency_key: str | None = None,
        *,
        poll_timeout: float | None = None,
        poll_interval: float = 0.05,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Create a durable Toolkit run, verify completion, and return (run_ref, outputs)."""
        resolved_ws = str(workspace_id).strip() if workspace_id else self.resolve_workspace_id()
        envelope = self.create_run(
            resolved_ws,
            tool_id,
            inputs,
            idempotency_key=idempotency_key,
        )
        return self._finalize_run(
            envelope,
            tool_id=tool_id,
            resolved_ws=resolved_ws,
            poll_timeout=poll_timeout,
            poll_interval=poll_interval,
        )

    def import_parquet_bytes(
        self,
        workspace_id: str | None,
        name: str,
        parquet_bytes: bytes,
        *,
        filename: str = "dataset.parquet",
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Upload raw Parquet bytes via multipart POST /api/v1/datasets/import."""
        if not isinstance(parquet_bytes, (bytes, bytearray, memoryview)) or len(parquet_bytes) == 0:
            raise StatsToolkitValidationError("parquet_bytes must be a non-empty bytes payload")
        raw_filename = str(filename or "dataset.parquet").strip()
        if (
            not raw_filename
            or Path(raw_filename).name != raw_filename
            or "/" in raw_filename
            or "\\" in raw_filename
            or chr(0) in raw_filename
        ):
            raise StatsToolkitValidationError(f"Invalid Parquet upload filename: {filename!r}")
        resolved_ws = str(workspace_id).strip() if workspace_id else self.resolve_workspace_id()
        resolved_name = str(name or "").strip() or raw_filename
        return self._request(
            "POST",
            "/api/v1/datasets/import",
            data={
                "workspace_id": resolved_ws,
                "name": resolved_name,
            },
            files={
                "file": (raw_filename, bytes(parquet_bytes), "application/vnd.apache.parquet"),
            },
            timeout=timeout,
        )

    def run_tool_with_parquet_overflow(
        self,
        workspace_id: str | None,
        tool_id: str,
        inputs: dict[str, Any],
        *,
        dataset_name: str | None = None,
        idempotency_key: str | None = None,
        poll_timeout: float | None = None,
        poll_interval: float = 0.05,
        inline_row_cap: int | None = None,
        inline_byte_cap: int = INLINE_JSON_OVERFLOW_BYTES,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Run a Toolkit tool inline, automatically overflowing to multipart Parquet upload when limits are exceeded."""
        row_cap = _inline_row_cap_for_tool(tool_id, override=inline_row_cap)
        row_count = _estimate_input_vector_count(tool_id, inputs)
        exceeds_rows = row_count > row_cap
        exceeds_bytes = False
        if not exceeds_rows and inline_byte_cap > 0:
            try:
                exceeds_bytes = _serialized_json_byte_size(inputs) > int(inline_byte_cap)
            except (TypeError, ValueError):
                exceeds_bytes = False

        if not exceeds_rows and not exceeds_bytes:
            return self.run_tool(
                workspace_id,
                tool_id,
                inputs,
                idempotency_key=idempotency_key,
                poll_timeout=poll_timeout,
                poll_interval=poll_interval,
            )

        resolved_ws = str(workspace_id).strip() if workspace_id else self.resolve_workspace_id()
        parquet_bytes, column_bindings, parameters = _serialize_inputs_to_parquet(tool_id, inputs)
        safe_tool_slug = re.sub(r"[^A-Za-z0-9._-]+", "_", tool_id).strip("_") or "tool"
        ds_name = (dataset_name or f"bms_overflow_{safe_tool_slug}").strip()
        dataset = self.import_parquet_bytes(
            resolved_ws,
            ds_name,
            parquet_bytes,
            filename=f"{safe_tool_slug}_overflow.parquet",
        )
        dataset_version_id, resolved_variables = _resolve_dataset_column_bindings(dataset, column_bindings)
        return self.run_tool_on_dataset(
            tool_id,
            dataset_version_id=dataset_version_id,
            variables=resolved_variables,
            parameters=parameters,
            workspace_id=resolved_ws,
            idempotency_key=idempotency_key,
            poll_timeout=poll_timeout,
            poll_interval=poll_interval,
        )

    def register_local_parquet(
        self,
        *,
        local_path: str | Path,
        name: str,
        workspace_id: str | None = None,
        expected_sha256: str | None = None,
    ) -> dict[str, Any]:
        """Register a host-side Parquet file zero-copy via POST /api/v1/datasets/import."""
        mapped_path = translate_local_parquet_path(local_path)
        if mapped_path is None:
            raise StatsToolkitValidationError(
                f"Local Parquet path is not within configured {BMS_STATS_PARQUET_ROOT_MAP_ENV} roots: {local_path}"
            )
        if expected_sha256 is None:
            digest = _stream_sha256(Path(os.path.realpath(local_path)))
        else:
            digest = str(expected_sha256).strip().lower()
            if not _SHA256_HEX_RE.fullmatch(digest):
                raise StatsToolkitValidationError("expected_sha256 must be a 64-character hex string")
        resolved_ws = str(workspace_id).strip() if workspace_id else self.resolve_workspace_id()
        return self._request(
            "POST",
            "/api/v1/datasets/import",
            json_body={
                "workspace_id": resolved_ws,
                "name": str(name),
                "local_path": mapped_path,
                "expected_sha256": digest,
            },
        )

    def run_tool_on_dataset(
        self,
        tool_id: str,
        *,
        dataset_version_id: str,
        variables: dict[str, list[str]],
        parameters: dict[str, Any] | None = None,
        workspace_id: str | None = None,
        idempotency_key: str | None = None,
        poll_timeout: float | None = None,
        poll_interval: float = 0.05,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Submit a canonical DatasetCreateRunRequest to POST /api/v1/runs and return (run_ref, outputs)."""
        resolved_dsv = str(dataset_version_id or "").strip()
        if not resolved_dsv:
            raise StatsToolkitValidationError("dataset_version_id must be a non-empty string")
        if not isinstance(variables, dict) or not variables:
            raise StatsToolkitValidationError("variables must be a non-empty mapping of role to column IDs")
        normalized_vars: dict[str, list[str]] = {}
        for role, col_ids in variables.items():
            if not isinstance(role, str) or not role.strip():
                raise StatsToolkitValidationError("variable role names must be non-empty strings")
            if not isinstance(col_ids, list) or not col_ids:
                raise StatsToolkitValidationError(f"variable role '{role}' must map to a non-empty list of column IDs")
            cleaned = [str(cid).strip() for cid in col_ids]
            if any(not cid for cid in cleaned):
                raise StatsToolkitValidationError(f"variable role '{role}' contains an empty column ID")
            normalized_vars[role] = cleaned
        resolved_ws = str(workspace_id).strip() if workspace_id else self.resolve_workspace_id()
        body = {
            "schema_version": "1.0",
            "workspace_id": resolved_ws,
            "tool_id": tool_id,
            "dataset_version_id": resolved_dsv,
            "variables": normalized_vars,
            "parameters": dict(parameters) if parameters is not None else {},
        }
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        envelope = self._request("POST", "/api/v1/runs", json_body=body, headers=headers)
        return self._finalize_run(
            envelope,
            tool_id=tool_id,
            resolved_ws=resolved_ws,
            poll_timeout=poll_timeout,
            poll_interval=poll_interval,
        )

    def run_tool_on_local_parquet(
        self,
        tool_id: str,
        *,
        local_path: str | Path,
        dataset_name: str,
        column_bindings: dict[str, list[str]],
        parameters: dict[str, Any] | None = None,
        inline_fallback_payload: dict[str, Any] | None = None,
        workspace_id: str | None = None,
        expected_sha256: str | None = None,
        idempotency_key: str | None = None,
        poll_timeout: float | None = None,
        poll_interval: float = 0.05,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Run a Toolkit tool against a zero-copy local Parquet file with automatic inline fallback."""
        mapped_path = translate_local_parquet_path(local_path)
        if mapped_path is None:
            if inline_fallback_payload is not None:
                return self.run_tool(
                    workspace_id,
                    tool_id,
                    inline_fallback_payload,
                    idempotency_key=idempotency_key,
                    poll_timeout=poll_timeout,
                    poll_interval=poll_interval,
                )
            raise StatsToolkitValidationError(
                f"Local Parquet path is not within configured {BMS_STATS_PARQUET_ROOT_MAP_ENV} roots: {local_path}"
            )

        resolved_ws = str(workspace_id).strip() if workspace_id else self.resolve_workspace_id()
        try:
            dataset = self.register_local_parquet(
                local_path=local_path,
                name=dataset_name,
                workspace_id=resolved_ws,
                expected_sha256=expected_sha256,
            )
        except StatsToolkitValidationError:
            if inline_fallback_payload is not None:
                return self.run_tool(
                    resolved_ws,
                    tool_id,
                    inline_fallback_payload,
                    idempotency_key=idempotency_key,
                    poll_timeout=poll_timeout,
                    poll_interval=poll_interval,
                )
            raise
        except StatsToolkitError as exc:
            if exc.status_code == 403 and inline_fallback_payload is not None:
                return self.run_tool(
                    resolved_ws,
                    tool_id,
                    inline_fallback_payload,
                    idempotency_key=idempotency_key,
                    poll_timeout=poll_timeout,
                    poll_interval=poll_interval,
                )
            raise

        dataset_version_id, resolved_variables = _resolve_dataset_column_bindings(dataset, column_bindings)

        return self.run_tool_on_dataset(
            tool_id,
            dataset_version_id=dataset_version_id,
            variables=resolved_variables,
            parameters=parameters,
            workspace_id=resolved_ws,
            idempotency_key=idempotency_key,
            poll_timeout=poll_timeout,
            poll_interval=poll_interval,
        )

    def list_runs(
        self,
        *,
        workspace_id: str | None = None,
        tool_id: str | None = None,
        status: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """List persisted runs from GET /api/v1/runs."""
        params: dict[str, Any] = {"offset": int(offset), "limit": int(limit)}
        if workspace_id:
            params["workspace_id"] = str(workspace_id).strip()
        if tool_id:
            params["tool_id"] = str(tool_id).strip()
        if status:
            params["status"] = str(status).strip()
        data = self._request(
            "GET",
            "/api/v1/runs",
            params=params,
            timeout=DEFAULT_STATS_TOOLKIT_READ_TIMEOUT_SECONDS,
        )
        runs = data.get("runs")
        if not isinstance(runs, list):
            raise StatsToolkitUnavailableError("Stats Toolkit runs response missing list")
        return [item for item in runs if isinstance(item, dict)]

    def recover_run(
        self,
        run_id: str,
        *,
        tool_id: str | None = None,
        workspace_id: str | None = None,
        poll_timeout: float | None = None,
        poll_interval: float = 0.05,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Reconcile an already-created Toolkit run by run_id without re-executing."""
        envelope = self.get_run(run_id)
        resolved_ws = str(envelope.get("workspace_id") or workspace_id or "").strip()
        tool_obj = envelope.get("tool") if isinstance(envelope.get("tool"), dict) else {}
        resolved_tool = str(envelope.get("tool_id") or tool_obj.get("id") or tool_id or "").strip()
        return self._finalize_run(
            envelope,
            tool_id=resolved_tool,
            resolved_ws=resolved_ws,
            poll_timeout=poll_timeout,
            poll_interval=poll_interval,
        )

    def run_state_occupancy(
        self,
        inputs: dict[str, Any] | None = None,
        *,
        arrow_table: Any | None = None,
        parameters: dict[str, Any] | None = None,
        event_indicator_columns: list[str] | None = None,
        workspace_id: str | None = None,
        dataset_name: str | None = None,
        idempotency_key: str | None = None,
        inline_row_cap: int | None = None,
        inline_byte_cap: int = INLINE_JSON_OVERFLOW_BYTES,
        force_parquet: bool = False,
        existing_run_id: str | None = None,
        existing_dataset_version_id: str | None = None,
        existing_variables: dict[str, list[str]] | None = None,
        on_dataset_imported: Any | None = None,
        poll_timeout: float | None = None,
        poll_interval: float = 0.05,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        """Execute descriptive.state_occupancy via inline JSON (<=cap) or columnar Parquet (>cap).

        Supports post-commit recovery via existing_run_id (GET /api/v1/runs/{id}) or
        idempotent replay using existing_dataset_version_id + existing_variables + idempotency_key.
        Returns (run_ref, outputs, execution_meta).
        """
        if existing_run_id:
            run_ref, outputs = self.recover_run(
                existing_run_id,
                tool_id=STATE_OCCUPANCY_TOOL_ID,
                workspace_id=workspace_id,
                poll_timeout=poll_timeout,
                poll_interval=poll_interval,
            )
            return (
                run_ref,
                outputs,
                {
                    "transport": "recovered",
                    "recovered": True,
                    "dataset_version_id": existing_dataset_version_id,
                    "variables": existing_variables,
                    "request_bytes": 0,
                    "row_count": int(outputs.get("returned_count") or 0),
                    "idempotency_key": idempotency_key,
                },
            )

        resolved_ws = str(workspace_id).strip() if workspace_id else self.resolve_workspace_id()
        clean_params: dict[str, Any] = {}
        if isinstance(inputs, dict):
            for k, v in inputs.items():
                if k not in _STATE_OCCUPANCY_VECTOR_ROLES and v is not None:
                    clean_params[k] = v
        if isinstance(parameters, dict):
            for k, v in parameters.items():
                if k not in _STATE_OCCUPANCY_VECTOR_ROLES and v is not None:
                    clean_params[k] = v

        if existing_dataset_version_id and existing_variables:
            req_body_preview = {
                "schema_version": "1.0",
                "workspace_id": resolved_ws,
                "tool_id": STATE_OCCUPANCY_TOOL_ID,
                "dataset_version_id": str(existing_dataset_version_id),
                "variables": existing_variables,
                "parameters": clean_params,
            }
            req_bytes = len(json.dumps(req_body_preview, separators=(",", ":")).encode("utf-8"))
            run_ref, outputs = self.run_tool_on_dataset(
                STATE_OCCUPANCY_TOOL_ID,
                dataset_version_id=str(existing_dataset_version_id),
                variables=existing_variables,
                parameters=clean_params,
                workspace_id=resolved_ws,
                idempotency_key=idempotency_key,
                poll_timeout=poll_timeout,
                poll_interval=poll_interval,
            )
            return (
                run_ref,
                outputs,
                {
                    "transport": "parquet",
                    "recovered": True,
                    "dataset_version_id": str(existing_dataset_version_id),
                    "variables": existing_variables,
                    "request_bytes": req_bytes,
                    "row_count": int(outputs.get("returned_count") or 0),
                    "idempotency_key": idempotency_key,
                },
            )

        row_cap = _inline_row_cap_for_tool(STATE_OCCUPANCY_TOOL_ID, override=inline_row_cap)

        if arrow_table is not None:
            row_count = int(getattr(arrow_table, "num_rows", 0))
            use_parquet = bool(force_parquet) or row_count > row_cap
            if not use_parquet:
                inline_dict: dict[str, Any] = dict(clean_params)
                eff_mode = str(clean_params.get("event_mode") or "exclusive").strip().lower()
                ind_cols = list(event_indicator_columns or [])
                prefixed = [n for n in arrow_table.column_names if n.startswith("event_indicators.")]
                has_nonnull_states = (
                    "states" in arrow_table.column_names
                    and any(v is not None for v in arrow_table["states"].to_pylist())
                )
                use_ind = (eff_mode == "overlapping") or (not has_nonnull_states and bool(ind_cols or prefixed))
                if use_ind and (ind_cols or prefixed):
                    ev_map: dict[str, list[Any]] = {}
                    for col_name in ind_cols:
                        ev_map[col_name] = [None if v is None else int(v) for v in arrow_table[col_name].to_pylist()]
                    for col_name in prefixed:
                        state_key = col_name[len("event_indicators."):]
                        if state_key and state_key not in ev_map:
                            ev_map[state_key] = [None if v is None else int(v) for v in arrow_table[col_name].to_pylist()]
                    if ev_map:
                        inline_dict["event_indicators"] = ev_map
                for role in sorted(_STATE_OCCUPANCY_SINGLE_ROLES):
                    if role == "states" and use_ind:
                        continue
                    if role in arrow_table.column_names:
                        vals = arrow_table[role].to_pylist()
                        if any(v is not None for v in vals):
                            inline_dict[role] = vals
                req_bytes = 0
                if _has_nonfinite_state_occupancy_float(inline_dict):
                    use_parquet = True
                else:
                    try:
                        req_bytes = _serialized_json_byte_size(inline_dict)
                        if inline_byte_cap > 0 and req_bytes > int(inline_byte_cap):
                            use_parquet = True
                    except (TypeError, ValueError):
                        use_parquet = True
                if not use_parquet:
                    run_ref, outputs = self.run_tool(
                        resolved_ws,
                        STATE_OCCUPANCY_TOOL_ID,
                        inline_dict,
                        idempotency_key=idempotency_key,
                        poll_timeout=poll_timeout,
                        poll_interval=poll_interval,
                    )
                    return (
                        run_ref,
                        outputs,
                        {
                            "transport": "inline",
                            "recovered": False,
                            "dataset_version_id": None,
                            "variables": None,
                            "request_bytes": req_bytes,
                            "row_count": row_count,
                            "idempotency_key": idempotency_key,
                        },
                    )

            parquet_bytes, column_bindings = _serialize_state_occupancy_table_to_parquet(
                arrow_table,
                event_indicator_columns=event_indicator_columns,
                event_mode=clean_params.get("event_mode"),
            )
            ds_name = (dataset_name or "bms_state_occupancy").strip()
            dataset = self.import_parquet_bytes(
                resolved_ws,
                ds_name,
                parquet_bytes,
                filename="state_occupancy.parquet",
            )
            dataset_version_id, resolved_variables = _resolve_dataset_column_bindings(
                dataset, column_bindings
            )
            if callable(on_dataset_imported):
                on_dataset_imported(
                    {
                        "workspace_id": resolved_ws,
                        "dataset_version_id": dataset_version_id,
                        "variables": resolved_variables,
                        "row_count": row_count,
                        "parquet_bytes": len(parquet_bytes),
                    }
                )
            req_body_preview = {
                "schema_version": "1.0",
                "workspace_id": resolved_ws,
                "tool_id": STATE_OCCUPANCY_TOOL_ID,
                "dataset_version_id": dataset_version_id,
                "variables": resolved_variables,
                "parameters": clean_params,
            }
            req_bytes = len(json.dumps(req_body_preview, separators=(",", ":")).encode("utf-8"))
            run_ref, outputs = self.run_tool_on_dataset(
                STATE_OCCUPANCY_TOOL_ID,
                dataset_version_id=dataset_version_id,
                variables=resolved_variables,
                parameters=clean_params,
                workspace_id=resolved_ws,
                idempotency_key=idempotency_key,
                poll_timeout=poll_timeout,
                poll_interval=poll_interval,
            )
            return (
                run_ref,
                outputs,
                {
                    "transport": "parquet",
                    "recovered": False,
                    "dataset_version_id": dataset_version_id,
                    "variables": resolved_variables,
                    "request_bytes": req_bytes,
                    "row_count": row_count,
                    "parquet_bytes": len(parquet_bytes),
                    "idempotency_key": idempotency_key,
                },
            )

        merged_inputs: dict[str, Any] = {}
        if isinstance(inputs, dict):
            for k, v in inputs.items():
                if v is not None:
                    merged_inputs[k] = v
        for k, v in clean_params.items():
            merged_inputs.setdefault(k, v)

        row_count = _estimate_input_vector_count(STATE_OCCUPANCY_TOOL_ID, merged_inputs)
        has_nonfinite = _has_nonfinite_state_occupancy_float(merged_inputs)
        exceeds_rows = row_count > row_cap
        exceeds_bytes = False
        req_bytes = 0
        if not force_parquet and not exceeds_rows and not has_nonfinite:
            try:
                req_bytes = _serialized_json_byte_size(merged_inputs)
                exceeds_bytes = inline_byte_cap > 0 and req_bytes > int(inline_byte_cap)
            except (TypeError, ValueError):
                exceeds_bytes = True

        if not force_parquet and not exceeds_rows and not exceeds_bytes and not has_nonfinite:
            run_ref, outputs = self.run_tool(
                resolved_ws,
                STATE_OCCUPANCY_TOOL_ID,
                merged_inputs,
                idempotency_key=idempotency_key,
                poll_timeout=poll_timeout,
                poll_interval=poll_interval,
            )
            return (
                run_ref,
                outputs,
                {
                    "transport": "inline",
                    "recovered": False,
                    "dataset_version_id": None,
                    "variables": None,
                    "request_bytes": req_bytes,
                    "row_count": row_count,
                    "idempotency_key": idempotency_key,
                },
            )

        parquet_bytes, column_bindings, residual_params = _serialize_inputs_to_parquet(
            STATE_OCCUPANCY_TOOL_ID, merged_inputs
        )
        ds_name = (dataset_name or "bms_state_occupancy").strip()
        dataset = self.import_parquet_bytes(
            resolved_ws,
            ds_name,
            parquet_bytes,
            filename="state_occupancy.parquet",
        )
        dataset_version_id, resolved_variables = _resolve_dataset_column_bindings(
            dataset, column_bindings
        )
        if callable(on_dataset_imported):
            on_dataset_imported(
                {
                    "workspace_id": resolved_ws,
                    "dataset_version_id": dataset_version_id,
                    "variables": resolved_variables,
                    "row_count": row_count,
                    "parquet_bytes": len(parquet_bytes),
                }
            )
        req_body_preview = {
            "schema_version": "1.0",
            "workspace_id": resolved_ws,
            "tool_id": STATE_OCCUPANCY_TOOL_ID,
            "dataset_version_id": dataset_version_id,
            "variables": resolved_variables,
            "parameters": residual_params,
        }
        req_bytes = len(json.dumps(req_body_preview, separators=(",", ":")).encode("utf-8"))
        run_ref, outputs = self.run_tool_on_dataset(
            STATE_OCCUPANCY_TOOL_ID,
            dataset_version_id=dataset_version_id,
            variables=resolved_variables,
            parameters=residual_params,
            workspace_id=resolved_ws,
            idempotency_key=idempotency_key,
            poll_timeout=poll_timeout,
            poll_interval=poll_interval,
        )
        return (
            run_ref,
            outputs,
            {
                "transport": "parquet",
                "recovered": False,
                "dataset_version_id": dataset_version_id,
                "variables": resolved_variables,
                "request_bytes": req_bytes,
                "row_count": row_count,
                "parquet_bytes": len(parquet_bytes),
                "idempotency_key": idempotency_key,
            },
        )

    def read_run_outputs(self, run_id: str) -> dict[str, Any]:
        """Read persisted outputs for a completed Toolkit run via GET /api/v1/runs/{run_id}."""
        envelope = self.get_run(run_id)
        status = str(envelope.get("status") or "").strip().lower()
        if status != "completed":
            raise StatsToolkitUnavailableError(
                f"Stats Toolkit run {run_id} is not completed (status={status})"
            )
        result = envelope.get("result")
        if not isinstance(result, dict):
            raise StatsToolkitUnavailableError(f"Stats Toolkit run {run_id} missing result object")
        return result


def get_stats_toolkit_client(
    base_url: str | None = None,
    timeout: float | None = None,
) -> StatsToolkitClient:
    return StatsToolkitClient(base_url=base_url, timeout=timeout)


def resolve_stats_toolkit_workspace_id(
    client: StatsToolkitClient | None = None,
    *,
    name: str = DEFAULT_BMS_WORKSPACE_NAME,
) -> str:
    active_client = client if client is not None else get_stats_toolkit_client()
    return active_client.resolve_workspace_id(name=name)


__all__ = [
    "BMS_STATS_PARQUET_ROOT_MAP_ENV",
    "DEFAULT_BMS_WORKSPACE_DESCRIPTION",
    "DEFAULT_BMS_WORKSPACE_NAME",
    "DEFAULT_INLINE_VECTOR_CAP",
    "STATE_OCCUPANCY_INLINE_ROW_CAP",
    "STATE_OCCUPANCY_TOOL_ID",
    "DEFAULT_STATS_TOOLKIT_TIMEOUT_SECONDS",
    "DEFAULT_STATS_TOOLKIT_URL",
    "INLINE_JSON_OVERFLOW_BYTES",
    "STATS_TOOLKIT_UNAVAILABLE_REASON",
    "TOOL_INLINE_ROW_CAPS",
    "StatsToolkitClient",
    "StatsToolkitError",
    "StatsToolkitNotFoundError",
    "StatsToolkitUnavailableError",
    "StatsToolkitValidationError",
    "clear_workspace_cache",
    "get_stats_toolkit_client",
    "resolve_stats_toolkit_workspace_id",
    "translate_local_parquet_path",
]
