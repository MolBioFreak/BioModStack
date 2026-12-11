"""Deep telemetry, Run-Until, reports, notifications, and diagnostic history helpers for MinKNOW.

Runs inside the host-agent process alongside ``ont_minknow_host.py``. Every helper
degrades gracefully when a MinKNOW release, device type, or run phase lacks a
specific metric, and never leaks raw host paths or unhandled transport exceptions.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
from typing import Any

logger = logging.getLogger(__name__)

_BENIGN_GRPC_CODES = frozenset({"UNIMPLEMENTED", "FAILED_PRECONDITION", "NOT_FOUND", "CANCELLED"})
_WARN_GRPC_CODES = frozenset({"DEADLINE_EXCEEDED", "UNAVAILABLE", "INTERNAL", "RESOURCE_EXHAUSTED", "PERMISSION_DENIED", "UNAUTHENTICATED"})


def log_rpc_error(op: str, exc: Exception, *, warnings: list[str] | None = None) -> None:
    """Log a MinKNOW RPC error with gRPC status classification and optional safe UI warning."""
    code_fn = getattr(exc, "code", None)
    code_obj = code_fn() if callable(code_fn) else None
    code_name = str(getattr(code_obj, "name", "") or "").upper()
    if code_name in _WARN_GRPC_CODES:
        logger.warning("MinKNOW %s failed (%s)", op, code_name)
        if warnings is not None:
            entry = f"{op}: {code_name.lower()}"
            if entry not in warnings:
                warnings.append(entry)
    elif code_name in _BENIGN_GRPC_CODES:
        logger.debug("MinKNOW %s unavailable (%s)", op, code_name)
    else:
        logger.debug("MinKNOW %s failed (%s): %s", op, type(exc).__name__, exc)

_CHART_POINTS = 240
_MAX_REPORT_CHARS = 20 * 1024 * 1024

_SEQUENCING_STATES = frozenset({"strand", "adapter"})
_OPEN_PORE_STATES = frozenset({"pore"})
_RECOVERING_STATES = frozenset({"unavailable", "unblocking", "active_feedback"})

_DEVICE_TYPE_MAP = {
    "MINION_MK1D": "mk1d",
    "MINION": "mk1b",
    "MINION_MK1B": "mk1b",
    "MINION_MK1C": "mk1c",
    "GRIDION": "gridion",
    "PROMETHION": "promethion",
    "P2_SOLO": "p2_solo",
    "P2_INTEGRATED": "p2_integrated",
    "PEBBLE": "pebble",
}

# Maps public JSON criterion key -> (MinKNOW criterion name, protobuf kind).
# Verified against MinKNOW 26.01.30 / Bream 8.10.20 run_until_criteria.py.
RUN_UNTIL_CRITERIA_SPEC: dict[str, tuple[str, str]] = {
    "runtime_seconds": ("runtime", "uint64"),
    "estimated_bases": ("estimated_bases", "uint64"),
    "passed_basecalled_bases": ("passed_basecalled_bases", "uint64"),
    "available_pores_percent": ("available_pores", "percent_float"),
    "number_available_pores": ("number_available_pores", "uint64"),
    "coverage": ("coverage", "float"),
    "barcode_coverage": ("barcode_coverage", "float"),
    "bed_coverage": ("bed_coverage", "float"),
    "bed_barcode_coverage": ("bed_barcode_coverage", "float"),
    "read_count": ("read_count", "int64"),
    "barcode_read_count": ("barcode_read_count", "int64"),
}

_MINKNOW_TO_PUBLIC_CRITERIA: dict[str, tuple[str, str]] = {
    mk_name: (public_name, kind)
    for public_name, (mk_name, kind) in RUN_UNTIL_CRITERIA_SPEC.items()
}


def safe_get(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    try:
        return getattr(obj, name)
    except (AttributeError, TypeError):
        return default


def string_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def enum_name(obj: Any, field_name: str, value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    descriptor = safe_get(obj, "DESCRIPTOR")
    try:
        field = descriptor.fields_by_name[field_name]
        enum_value = field.enum_type.values_by_number.get(int(value))
        return enum_value.name if enum_value is not None else None
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def timestamp_seconds(ts: Any) -> int | None:
    if ts is None:
        return None
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        val = int(ts)
        return val if val > 0 else None
    secs = safe_get(ts, "seconds")
    if isinstance(secs, (int, float)) and not isinstance(secs, bool) and int(secs) > 0:
        return int(secs)
    return None


def activity_group(name: str) -> str:
    lowered = str(name or "").strip().lower()
    if lowered in _SEQUENCING_STATES:
        return "sequencing"
    if lowered in _OPEN_PORE_STATES:
        return "pore"
    if lowered in _RECOVERING_STATES:
        return "recovering"
    if lowered.startswith(("unclassified", "pending")):
        return "unclassified"
    return "inactive"


def stream_deadline(error: Exception) -> bool:
    code = getattr(error, "code", None)
    return getattr(code() if callable(code) else None, "name", "") in {"DEADLINE_EXCEEDED", "CANCELLED"}


def first_stream_messages(stream: Any, *, limit: int = 64, errors: list[Exception] | None = None) -> list[Any]:
    messages: list[Any] = []
    try:
        for message in stream:
            messages.append(message)
            if len(messages) >= limit:
                break
    except Exception as error:  # noqa: BLE001
        if errors is not None and not stream_deadline(error):
            errors.append(error)
    finally:
        cancel = getattr(stream, "cancel", None)
        if callable(cancel):
            try:
                cancel()
            except Exception as cancel_err:  # noqa: BLE001
                logger.debug("Stream cancel error: %s", cancel_err)
    return messages


def _float_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        # Support google.protobuf.wrappers_pb2.FloatValue / DoubleValue
        inner = safe_get(value, "value")
        if inner is None or isinstance(inner, bool) or not isinstance(inner, (int, float)):
            return None
        value = inner
    val = float(value)
    if not math.isfinite(val):
        return None
    return val


def _has_field(obj: Any, name: str) -> bool:
    checker = getattr(obj, "HasField", None)
    if callable(checker):
        try:
            return bool(checker(name))
        except (AttributeError, TypeError, ValueError):
            return False
    return safe_get(obj, name) is not None


# ---------------------------------------------------------------------------
# Run-Until Criteria Pack / Unpack & Read / Write
# ---------------------------------------------------------------------------


def _validate_positive_number(
    key: str,
    raw: Any,
    *,
    is_int: bool,
    max_val: float | None = None,
    allow_zero: bool = False,
) -> int | float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"run_until criterion '{key}' must be a number")
    val = float(raw)
    if not math.isfinite(val) or (val < 0 if allow_zero else val <= 0):
        bound = "at least 0" if allow_zero else "greater than 0"
        raise ValueError(f"run_until criterion '{key}' must be {bound}")
    if max_val is not None and val > max_val:
        raise ValueError(f"run_until criterion '{key}' must be at most {max_val}")
    return int(round(val)) if is_int else val


def normalize_run_until_criteria_dict(criteria: Any) -> dict[str, int | float]:
    """Validate and normalize a public run-until criteria dictionary."""
    if not criteria:
        return {}
    if not isinstance(criteria, dict):
        raise ValueError("run_until criteria must be an object")
    normalized: dict[str, int | float] = {}
    for raw_key, raw_val in criteria.items():
        if raw_val is None:
            continue
        key = str(raw_key).strip()
        # Accept MinKNOW native aliases cleanly as well.
        if key == "runtime":
            key = "runtime_seconds"
        elif key == "available_pores":
            # Native MinKNOW available_pores is 0..1 fraction; convert to percent if <= 1.
            val = _validate_positive_number(key, raw_val, is_int=False, max_val=100.0, allow_zero=True)
            normalized["available_pores_percent"] = round(val * 100.0, 4) if val <= 1.0 else round(val, 4)
            continue
        if key not in RUN_UNTIL_CRITERIA_SPEC:
            raise ValueError(f"Unsupported run_until criterion: {key}")
        _mk_name, kind = RUN_UNTIL_CRITERIA_SPEC[key]
        allow_zero = key in {"available_pores_percent", "number_available_pores"}
        if kind in {"uint64", "int64"}:
            normalized[key] = int(_validate_positive_number(key, raw_val, is_int=True, allow_zero=allow_zero))
        elif kind == "percent_float":
            normalized[key] = float(_validate_positive_number(key, raw_val, is_int=False, max_val=100.0, allow_zero=allow_zero))
        else:
            normalized[key] = float(_validate_positive_number(key, raw_val, is_int=False, allow_zero=allow_zero))
    return normalized


def build_criteria_values(criteria: dict[str, Any] | None) -> Any:
    """Build a ``minknow_api.run_until_pb2.CriteriaValues`` protobuf message."""
    from minknow_api import run_until_pb2  # type: ignore[import-not-found]
    from minknow_api.tools.any_helpers import (  # type: ignore[import-not-found]
        make_float_any,
        make_int64_any,
        make_uint64_any,
    )

    normalized = normalize_run_until_criteria_dict(criteria)
    packed: dict[str, Any] = {}
    for public_key, value in normalized.items():
        mk_name, kind = RUN_UNTIL_CRITERIA_SPEC[public_key]
        if kind == "uint64":
            packed[mk_name] = make_uint64_any(int(value))
        elif kind == "int64":
            packed[mk_name] = make_int64_any(int(value))
        elif kind == "percent_float":
            fraction = max(0.0, min(float(value) / 100.0, 1.0))
            packed[mk_name] = make_float_any(fraction)
        else:
            packed[mk_name] = make_float_any(float(value))
    return run_until_pb2.CriteriaValues(criteria=packed)


def build_target_run_until_criteria(
    run_until: dict[str, Any] | None,
    *,
    fallback_run_hours: float | None = None,
) -> Any:
    """Build ``minknow_api.acquisition_pb2.TargetRunUntilCriteria`` for start_protocol."""
    from minknow_api import acquisition_pb2  # type: ignore[import-not-found]

    stop_raw = (run_until or {}).get("stop_criteria") if isinstance(run_until, dict) else None
    pause_raw = (run_until or {}).get("pause_criteria") if isinstance(run_until, dict) else None
    stop_norm = normalize_run_until_criteria_dict(stop_raw)
    pause_norm = normalize_run_until_criteria_dict(pause_raw)

    if fallback_run_hours is not None and "runtime_seconds" not in stop_norm:
        stop_norm["runtime_seconds"] = int(round(float(fallback_run_hours) * 3600))

    kwargs: dict[str, Any] = {}
    if stop_norm:
        kwargs["stop_criteria"] = build_criteria_values(stop_norm)
    if pause_norm:
        kwargs["pause_criteria"] = build_criteria_values(pause_norm)
    return acquisition_pb2.TargetRunUntilCriteria(**kwargs)


def _unpack_any_value(raw: Any) -> Any:
    if raw is None or isinstance(raw, (int, float, bool, str)):
        return raw
    try:
        from minknow_api.tools.any_helpers import unpack_well_known_type_any  # type: ignore[import-not-found]

        return unpack_well_known_type_any(raw)
    except Exception:  # noqa: BLE001
        inner = safe_get(raw, "value")
        return inner if inner is not None else None


def unpack_criteria_values(criteria_msg: Any) -> dict[str, Any]:
    """Unpack a protobuf CriteriaValues (or plain dict) into public JSON keys."""
    if criteria_msg is None:
        return {}
    raw_map = criteria_msg if isinstance(criteria_msg, dict) else safe_get(criteria_msg, "criteria")
    if not raw_map:
        return {}
    try:
        items = dict(raw_map).items()
    except (TypeError, ValueError):
        return {}
    result: dict[str, Any] = {}
    for mk_name, any_val in items:
        unpacked = _unpack_any_value(any_val)
        if unpacked is None:
            continue
        key = str(mk_name)
        if key in _MINKNOW_TO_PUBLIC_CRITERIA:
            public_key, kind = _MINKNOW_TO_PUBLIC_CRITERIA[key]
            if kind == "percent_float":
                val = _float_or_none(unpacked)
                if val is not None:
                    result[public_key] = round(val * 100.0, 2) if val <= 1.0 else round(val, 2)
            elif kind in {"uint64", "int64"}:
                try:
                    result[public_key] = int(unpacked)
                except (TypeError, ValueError):
                    pass
            else:
                val = _float_or_none(unpacked)
                if val is not None:
                    result[public_key] = round(val, 4)
        elif key in RUN_UNTIL_CRITERIA_SPEC:
            result[key] = unpacked
    return result


def read_run_until_state(
    connection: Any,
    acquisition_id: str,
    acquisition_info: Any = None,
) -> dict[str, Any] | None:
    """Read current target criteria, progress values, and ETA for one acquisition."""
    stop_criteria: dict[str, Any] = {}
    pause_criteria: dict[str, Any] = {}
    progress: dict[str, Any] = {}
    eta_seconds: int | None = None
    found_any = False

    run_until_svc = safe_get(connection, "run_until")
    if run_until_svc is not None:
        try:
            stream = run_until_svc.stream_target_criteria(acquisition_run_id=acquisition_id, _timeout=1.5)
            messages = first_stream_messages(stream, limit=1)
            if messages:
                stop_criteria = unpack_criteria_values(safe_get(messages[0], "stop_criteria"))
                pause_criteria = unpack_criteria_values(safe_get(messages[0], "pause_criteria"))
                found_any = True
        except Exception as exc:  # noqa: BLE001
            log_rpc_error("run_until.stream_target_criteria", exc)

    if not found_any and acquisition_info is not None:
        target = safe_get(acquisition_info, "target_run_until_criteria")
        if target is not None:
            stop_criteria = unpack_criteria_values(safe_get(target, "stop_criteria"))
            pause_criteria = unpack_criteria_values(safe_get(target, "pause_criteria"))
            if stop_criteria or pause_criteria:
                found_any = True

    if run_until_svc is not None:
        try:
            stream = run_until_svc.stream_updates(acquisition_run_id=acquisition_id, start_idx=-1, _timeout=1.5)
            updates = first_stream_messages(stream, limit=1)
            now = time.time()
            for resp in updates:
                upd = safe_get(resp, "update")
                if upd is None:
                    continue
                prog = safe_get(upd, "current_progress_update")
                if prog is not None:
                    unpacked_prog = unpack_criteria_values(prog)
                    if unpacked_prog:
                        progress.update(unpacked_prog)
                        found_any = True
                est_upd = safe_get(upd, "estimated_time_remaining_update")
                stop_est = safe_get(est_upd, "stop_estimates")
                est_map = safe_get(stop_est, "estimated_times")
                if est_map:
                    candidates: list[int] = []
                    for _k, est_time in dict(est_map).items():
                        estimated = safe_get(est_time, "estimated")
                        if estimated is None:
                            continue
                        target_sec = (
                            timestamp_seconds(safe_get(estimated, "max_time"))
                            or timestamp_seconds(safe_get(estimated, "min_time"))
                        )
                        if target_sec is not None:
                            candidates.append(max(0, int(target_sec - now)))
                    if candidates:
                        eta_seconds = min(candidates)
                        found_any = True
        except Exception as exc:  # noqa: BLE001
            log_rpc_error("run_until.stream_updates", exc)

    if not found_any:
        return None
    return {
        "stop_criteria": stop_criteria,
        "pause_criteria": pause_criteria,
        "progress": progress,
        "eta_seconds": eta_seconds,
    }


def write_run_until_criteria(
    connection: Any,
    acquisition_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Update live run-until stop and/or pause criteria for an active acquisition."""
    if not isinstance(payload, dict):
        raise ValueError("Run-until update payload must be an object")
    has_stop = "stop_criteria" in payload and payload["stop_criteria"] is not None
    has_pause = "pause_criteria" in payload and payload["pause_criteria"] is not None
    if not has_stop and not has_pause:
        raise ValueError("Provide stop_criteria and/or pause_criteria (use {} to clear)")

    stop_norm = normalize_run_until_criteria_dict(payload.get("stop_criteria")) if has_stop else None
    pause_norm = normalize_run_until_criteria_dict(payload.get("pause_criteria")) if has_pause else None

    kwargs: dict[str, Any] = {"acquisition_run_id": acquisition_id}
    if has_stop:
        kwargs["stop_criteria"] = build_criteria_values(stop_norm)
    if has_pause:
        kwargs["pause_criteria"] = build_criteria_values(pause_norm)
    connection.run_until.write_target_criteria(**kwargs)

    return {
        "acquisition_id": acquisition_id,
        "stop_criteria": stop_norm if has_stop else {},
        "pause_criteria": pause_norm if has_pause else {},
        "updated": True,
        "fake_or_demo_devices": False,
    }


# ---------------------------------------------------------------------------
# Deep Live & Completed Acquisition Telemetry
# ---------------------------------------------------------------------------


def read_length_n50(
    connection: Any,
    acquisition_id: str,
    statistics: Any = None,
) -> dict[str, float | None] | None:
    """Read live estimated and basecalled read-length N50 for an acquisition."""
    del statistics
    try:
        resp = connection.statistics.read_length_n50(
            acquisition_run_id=acquisition_id,
            _timeout=2.0,
        )
    except Exception as exc:  # noqa: BLE001
        log_rpc_error("statistics.get_read_length_n50", exc)
        return None
    n50_data = safe_get(resp, "n50_data")
    source = n50_data if n50_data is not None else resp
    estimated = _float_or_none(safe_get(source, "estimated_n50"))
    basecalled = _float_or_none(safe_get(source, "basecalled_n50"))
    if estimated is not None and estimated <= 0:
        estimated = None
    if basecalled is not None and basecalled <= 0:
        basecalled = None
    if estimated is None and basecalled is None:
        return None
    return {
        "estimated_n50": round(estimated, 2) if estimated is not None else None,
        "basecalled_n50": round(basecalled, 2) if basecalled is not None else None,
    }


def _is_unfiltered_histogram_entry(entry: Any) -> bool:
    filtering = list(safe_get(entry, "filtering", []) or [])
    if not filtering:
        return True
    for key in filtering:
        if any(
            safe_get(key, attr)
            for attr in ("barcode_name", "barcode_alias", "alignment_reference", "lamp_barcode_id")
        ):
            return False
        end_reason = safe_get(key, "read_end_reason")
        if end_reason not in (None, 0, "All", "ALL"):
            return False
    return True


def select_histogram_series(data: list[Any], bucket_count: int) -> tuple[Any | None, list[int]]:
    """Select an unfiltered histogram series explicitly, or aggregate across filtered series."""
    if not data or bucket_count <= 0:
        return None, []
    for entry in data:
        if _is_unfiltered_histogram_entry(entry):
            vals = [int(v) for v in (safe_get(entry, "bucket_values", []) or [])][:bucket_count]
            return entry, vals
    if len(data) == 1:
        vals = [int(v) for v in (safe_get(data[0], "bucket_values", []) or [])][:bucket_count]
        return data[0], vals
    combined = [0] * bucket_count
    dominant_entry = data[0]
    dominant_total = -1
    max_len = 0
    for entry in data:
        vals = [int(v) for v in (safe_get(entry, "bucket_values", []) or [])][:bucket_count]
        if len(vals) > max_len:
            max_len = len(vals)
        total = sum(vals)
        if total > dominant_total:
            dominant_total = total
            dominant_entry = entry
        for idx, val in enumerate(vals):
            combined[idx] += val
    return dominant_entry, combined[:max_len]


def read_q_score_histogram(connection: Any, acquisition_id: str, statistics: Any) -> dict[str, Any] | None:
    """Q-score distribution histogram for basecalled reads."""
    del statistics
    stream = connection.statistics.stream_q_score_histogram(acquisition_run_id=acquisition_id, _timeout=3.0)
    messages = first_stream_messages(stream, limit=1)
    if not messages:
        return None
    ranges = list(safe_get(messages[0], "bucket_ranges", []) or [])
    data = list(safe_get(messages[0], "histogram_data", []) or [])
    if not ranges or not data:
        return None
    chosen, values = select_histogram_series(data, len(ranges))
    if chosen is None or sum(values) <= 0:
        return None
    buckets = [
        {
            "start": round(float(safe_get(ranges[i], "start", 0.0) or 0.0), 3),
            "end": round(float(safe_get(ranges[i], "end", 0.0) or 0.0), 3),
            "value": values[i],
        }
        for i in range(len(values))
    ]
    modal = _float_or_none(safe_get(chosen, "modal_q_score"))
    result: dict[str, Any] = {"buckets": buckets}
    if modal is not None:
        result["modal_q_score"] = round(modal, 2)
    return result


def read_q_accuracy_histogram(connection: Any, acquisition_id: str, statistics: Any) -> dict[str, Any] | None:
    """Q-accuracy distribution histogram (available when live alignment is active)."""
    del statistics
    stream = connection.statistics.stream_q_accuracy_histogram(acquisition_run_id=acquisition_id, _timeout=3.0)
    messages = first_stream_messages(stream, limit=1)
    if not messages:
        return None
    ranges = list(safe_get(messages[0], "bucket_ranges", []) or [])
    data = list(safe_get(messages[0], "histogram_data", []) or [])
    if not ranges or not data:
        return None
    chosen, values = select_histogram_series(data, len(ranges))
    if chosen is None or sum(values) <= 0:
        return None
    buckets = [
        {
            "start": round(float(safe_get(ranges[i], "start", 0.0) or 0.0), 3),
            "end": round(float(safe_get(ranges[i], "end", 0.0) or 0.0), 3),
            "value": values[i],
        }
        for i in range(len(values))
    ]
    modal = _float_or_none(safe_get(chosen, "modal_q_accuracy"))
    result: dict[str, Any] = {"buckets": buckets}
    if modal is not None:
        result["modal_q_accuracy"] = round(modal, 2)
    return result


def read_basecall_boxplots(
    connection: Any,
    acquisition_id: str,
    statistics: Any,
    *,
    kind: str,
    dataset_width: int = 10,
) -> list[dict[str, Any]]:
    """Q-score or translocation speed boxplots over time."""
    req_cls = safe_get(statistics, "StreamBoxplotRequest")
    if kind == "speed":
        data_type = safe_get(req_cls, "BASES_PER_SECOND", 1)
    else:
        data_type = safe_get(req_cls, "QSCORE", 0)
    stream = connection.statistics.stream_basecall_boxplots(
        acquisition_run_id=acquisition_id,
        data_type=data_type,
        dataset_width=dataset_width,
        _timeout=3.0,
    )
    messages = first_stream_messages(stream, limit=1)
    if not messages:
        return []
    datasets = list(safe_get(messages[0], "datasets", []) or [])
    rows: list[dict[str, Any]] = []
    for index, ds in enumerate(datasets):
        count = int(safe_get(ds, "count", 0) or 0)
        q50 = _float_or_none(safe_get(ds, "q50"))
        if count <= 0 and q50 is None:
            continue
        rows.append({
            "seconds": (index + 1) * dataset_width * 60,
            "min": round(_float_or_none(safe_get(ds, "min")) or 0.0, 2),
            "q25": round(_float_or_none(safe_get(ds, "q25")) or 0.0, 2),
            "median": round(q50 or 0.0, 2),
            "q75": round(_float_or_none(safe_get(ds, "q75")) or 0.0, 2),
            "max": round(_float_or_none(safe_get(ds, "max")) or 0.0, 2),
        })
    return rows[-_CHART_POINTS:]


def _packet_temperature(packet: Any) -> tuple[float | None, float | None]:
    """Extract (current_celsius, target_celsius) from a TemperaturePacket."""
    current: float | None = None
    if _has_field(packet, "minion"):
        minion = safe_get(packet, "minion")
        current = _float_or_none(safe_get(minion, "heatsink_temperature")) or _float_or_none(safe_get(minion, "asic_temperature"))
    elif _has_field(packet, "promethion"):
        prom = safe_get(packet, "promethion")
        current = _float_or_none(safe_get(prom, "flowcell_temperature")) or _float_or_none(safe_get(prom, "chamber_temperature"))
    elif _has_field(packet, "pebble"):
        peb = safe_get(packet, "pebble")
        current = _float_or_none(safe_get(peb, "asic_temperature")) or _float_or_none(safe_get(peb, "instrument_temperature"))
    else:
        current = _float_or_none(safe_get(packet, "current"))

    target: float | None = None
    target_range = safe_get(packet, "target_temperature")
    if target_range is not None:
        lo = _float_or_none(safe_get(target_range, "minimum"))
        hi = _float_or_none(safe_get(target_range, "maximum"))
        if lo is not None and hi is not None and (lo != 0.0 or hi != 0.0):
            target = round((lo + hi) / 2.0, 2)
        elif lo is not None and lo != 0.0:
            target = round(lo, 2)
        else:
            direct_t = _float_or_none(target_range)
            if direct_t is not None:
                target = round(direct_t, 2)
    return (round(current, 2) if current is not None else None), target


def read_temperature_series(
    connection: Any,
    acquisition_id: str,
    statistics: Any,
    step: int,
    *,
    duration_seconds: int | None = None,
) -> list[dict[str, Any]]:
    """Device temperature over time for an acquisition."""
    requested_stride = max(60, int(step))
    stream = connection.statistics.stream_temperature(
        acquisition_run_id=acquisition_id,
        data_selection=statistics.DataSelection(step=requested_stride),
        _timeout=1.5,
    )
    messages = first_stream_messages(stream, limit=1)
    if not messages:
        return []
    msg = messages[0]
    packets = list(safe_get(msg, "temperatures", []) or [])
    rows: list[dict[str, Any]] = []
    # MinKNOW rounds DataSelection.step down to native granularity; derive actual spacing
    # from response data_selection.step or known acquisition duration rather than drifting.
    actual_ds_step = safe_get(safe_get(msg, "data_selection"), "step")
    if isinstance(actual_ds_step, (int, float)) and not isinstance(actual_ds_step, bool) and actual_ds_step > 0:
        stride = float(actual_ds_step)
    elif (
        duration_seconds is not None
        and duration_seconds > 0
        and len(packets) > 1
        and len(packets) * requested_stride > duration_seconds * 1.25
    ):
        stride = max(1.0, float(duration_seconds) / float(len(packets)))
    else:
        stride = float(requested_stride)
    for index, packet in enumerate(packets):
        current, target = _packet_temperature(packet)
        if current is None:
            continue
        sec_override = safe_get(packet, "seconds")
        if sec_override is None:
            sec_override = safe_get(packet, "time_seconds")
        seconds = (
            int(sec_override)
            if isinstance(sec_override, (int, float)) and not isinstance(sec_override, bool)
            else int(round((index + 1) * stride))
        )
        rows.append({"seconds": seconds, "current": current, "target": target})
    return rows[-_CHART_POINTS:]


def read_bias_voltages(connection: Any, acquisition_id: str, statistics: Any) -> list[dict[str, Any]]:
    """Bias voltage history for an acquisition."""
    del statistics
    stream = connection.statistics.stream_bias_voltages(acquisition_run_id=acquisition_id, _timeout=1.5)
    messages = first_stream_messages(stream, limit=1)
    points: dict[int, float] = {}
    for message in messages:
        for packet in safe_get(message, "bias_voltages", []) or []:
            voltage = _float_or_none(safe_get(packet, "bias_voltage"))
            if voltage is None:
                continue
            seconds = int(safe_get(packet, "time_seconds", 0) or 0)
            points[seconds] = round(voltage, 2)
    return [{"seconds": sec, "voltage": points[sec]} for sec in sorted(points)][-_CHART_POINTS:]


def read_mux_scans(acquisition_info: Any) -> list[dict[str, Any]]:
    """Mux scan history from AcquisitionRunInfo.bream_info.mux_scan_results."""
    bream = safe_get(acquisition_info, "bream_info")
    scans = list(safe_get(bream, "mux_scan_results", []) or [])
    rows: list[dict[str, Any]] = []
    for scan in scans:
        raw_counts = safe_get(scan, "counts")
        counts: dict[str, int] = {}
        if raw_counts:
            try:
                for key, val in dict(raw_counts).items():
                    counts[str(key)] = int(val or 0)
            except (TypeError, ValueError):
                logger.debug("Could not parse mux scan counts map")
        rows.append({
            "timestamp_seconds": int(safe_get(scan, "mux_scan_timestamp", 0) or 0),
            "counts": counts,
        })
    return rows


READ_END_REASON_METADATA: dict[int, tuple[str, str, str]] = {
    0: ("all", "All reads", "all"),
    1: ("unknown", "Unknown", "unknown"),
    2: ("partial", "In progress (partial)", "in_progress"),
    3: ("mux_change", "Mux change", "mux_or_device"),
    4: ("unblock_mux_change", "Device unblock (mux change)", "mux_or_device"),
    5: ("signal_positive", "Signal positive (normal read end)", "normal_signal"),
    6: ("signal_negative", "Signal negative (normal read end)", "normal_signal"),
    7: ("data_service_unblock_mux_change", "Adaptive sampling unblock", "adaptive_unblock"),
    8: ("analysis_config_change", "Analysis config change", "control"),
    9: ("device_data_error", "Device data error", "mux_or_device"),
    10: ("api_request", "Explicit API break", "control"),
    11: ("paused", "Protocol paused", "control"),
}

_READ_END_REASON_NAME_TO_CODE: dict[str, int] = {
    key: code for code, (key, _label, _cat) in READ_END_REASON_METADATA.items()
}
_READ_END_REASON_NAME_TO_CODE.update({
    "all": 0,
    "unknown": 1,
    "partial": 2,
    "muxchange": 3,
    "unblockmuxchange": 4,
    "signalpositive": 5,
    "signalnegative": 6,
    "dataserviceunblockmuxchange": 7,
    "analysisconfigchange": 8,
    "devicedataerror": 9,
    "apirequest": 10,
    "paused": 11,
})


def _normalize_end_reason_code(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw in READ_END_REASON_METADATA else None
    text = str(raw).strip()
    if not text:
        return None
    if text.isdigit():
        code = int(text)
        return code if code in READ_END_REASON_METADATA else None
    norm = text.split(".")[-1].lower().replace("_", "")
    return _READ_END_REASON_NAME_TO_CODE.get(norm)


def read_end_reason_breakdown(
    connection: Any,
    acquisition_id: str,
    statistics: Any,
) -> list[dict[str, Any]]:
    """Full 12-reason MinKNOW ReadEndReason breakdown (including adaptive sampling unblocks)."""
    rows: dict[int, dict[str, Any]] = {}
    try:
        stream = connection.statistics.stream_acquisition_output(
            acquisition_run_id=acquisition_id,
            split=statistics.AcquisitionOutputSplit(read_end_reason=True),
            _timeout=1.5,
        )
        messages = first_stream_messages(stream, limit=1)
        for message in messages:
            for group in safe_get(message, "snapshots", []) or []:
                keys = list(safe_get(group, "filtering", []) or [])
                if not keys:
                    continue
                code = _normalize_end_reason_code(safe_get(keys[0], "read_end_reason"))
                if code is None:
                    continue
                snapshots = list(safe_get(group, "snapshots", []) or [])
                if not snapshots:
                    continue
                latest = max(snapshots, key=lambda item: int(safe_get(item, "seconds", 0) or 0))
                seconds = int(safe_get(latest, "seconds", 0) or 0)
                if code in rows and rows[code]["_seconds"] > seconds:
                    continue
                ys = safe_get(latest, "yield_summary")
                key, label, category = READ_END_REASON_METADATA[code]
                rows[code] = {
                    "_seconds": seconds,
                    "code": code,
                    "key": key,
                    "label": label,
                    "category": category,
                    "read_count": int(safe_get(ys, "read_count", 0) or 0),
                    "pass_reads": int(safe_get(ys, "basecalled_pass_read_count", 0) or 0),
                    "fail_reads": int(safe_get(ys, "basecalled_fail_read_count", 0) or 0),
                    "pass_bases": int(safe_get(ys, "basecalled_pass_bases", 0) or 0),
                    "fail_bases": int(safe_get(ys, "basecalled_fail_bases", 0) or 0),
                    "estimated_bases": int(safe_get(ys, "estimated_selected_bases", 0) or 0),
                }
    except Exception as exc:  # noqa: BLE001 - fall back to histogram split when acquisition split unavailable
        logger.debug("stream_acquisition_output(read_end_reason) unavailable: %s", exc)

    # Fallback to histogram split if acquisition split yielded no concrete end reasons.
    concrete_codes = [c for c in rows if c != 0]
    if not concrete_codes:
        try:
            stream = connection.statistics.stream_read_length_histogram(
                acquisition_run_id=acquisition_id,
                read_length_type=statistics.EstimatedBases,
                bucket_value_type=statistics.ReadCounts,
                split=statistics.ReadLengthHistogramSplit(read_end_reason=True),
                _timeout=2.0,
            )
            messages = first_stream_messages(stream, limit=1)
            if messages:
                for entry in safe_get(messages[0], "histogram_data", []) or []:
                    keys = list(safe_get(entry, "filtering", []) or [])
                    if not keys:
                        continue
                    code = _normalize_end_reason_code(safe_get(keys[0], "read_end_reason"))
                    if code is None or code == 0:
                        continue
                    total_reads = sum(int(v or 0) for v in (safe_get(entry, "bucket_values", []) or []))
                    key, label, category = READ_END_REASON_METADATA[code]
                    rows[code] = {
                        "_seconds": 0,
                        "code": code,
                        "key": key,
                        "label": label,
                        "category": category,
                        "read_count": total_reads,
                        "pass_reads": 0,
                        "fail_reads": 0,
                        "pass_bases": 0,
                        "fail_bases": 0,
                        "estimated_bases": 0,
                    }
        except Exception as exc:  # noqa: BLE001
            logger.debug("stream_read_length_histogram(read_end_reason) unavailable: %s", exc)

    selected = [item for code, item in rows.items() if code != 0] or list(rows.values())
    total_reads = sum(max(0, int(item["read_count"])) for item in selected)
    result: list[dict[str, Any]] = []
    for item in sorted(selected, key=lambda r: (-int(r["read_count"]), int(r["code"]))):
        reads = max(0, int(item["read_count"]))
        clean = {k: v for k, v in item.items() if k != "_seconds"}
        clean["fraction_of_reads"] = round(reads / total_reads, 4) if total_reads > 0 else 0.0
        result.append(clean)
    return result


def read_alignment_summary(connection: Any, acquisition_id: str, statistics: Any) -> list[dict[str, Any]]:
    """Per-reference (and per-barcode) alignment yield summary when live alignment is active."""
    stream = connection.statistics.stream_acquisition_output(
        acquisition_run_id=acquisition_id,
        split=statistics.AcquisitionOutputSplit(alignment_reference=True, barcode_name=True),
        _timeout=1.5,
    )
    messages = first_stream_messages(stream, limit=1)
    entries: dict[tuple[str, str | None], dict[str, Any]] = {}
    for message in messages:
        for group in safe_get(message, "snapshots", []) or []:
            keys = list(safe_get(group, "filtering", []) or [])
            if not keys:
                continue
            ref = string_or_none(safe_get(keys[0], "alignment_reference"))
            if not ref:
                continue
            barcode = string_or_none(safe_get(keys[0], "barcode_name"))
            snapshots = list(safe_get(group, "snapshots", []) or [])
            if not snapshots:
                continue
            latest = max(snapshots, key=lambda item: int(safe_get(item, "seconds", 0) or 0))
            seconds = int(safe_get(latest, "seconds", 0) or 0)
            key_pair = (ref, barcode)
            if key_pair in entries and entries[key_pair]["_seconds"] > seconds:
                continue
            ys = safe_get(latest, "yield_summary")
            entries[key_pair] = {
                "_seconds": seconds,
                "reference": ref,
                "barcode": barcode,
                "read_count": int(safe_get(ys, "read_count", 0) or 0),
                "pass_reads": int(safe_get(ys, "basecalled_pass_read_count", 0) or 0),
                "pass_bases": int(safe_get(ys, "basecalled_pass_bases", 0) or 0),
            }
    return [
        {k: v for k, v in item.items() if k != "_seconds"}
        for item in sorted(entries.values(), key=lambda x: (x["reference"], x["barcode"] or ""))
    ]


def read_writer_throughput(
    connection: Any,
    acquisition_id: str,
    statistics: Any,
    acquisition_info: Any = None,
) -> dict[str, Any] | None:
    """Summarize bytes/reads written to disk for an acquisition."""
    writer = safe_get(acquisition_info, "writer_summary") if acquisition_info is not None else None
    bytes_written = int(safe_get(writer, "bytes_to_write_completed", 0) or 0) if writer is not None else 0
    bytes_produced = int(safe_get(writer, "bytes_to_write_produced", 0) or 0) if writer is not None else 0
    bytes_failed = int(safe_get(writer, "bytes_to_write_failed", 0) or 0) if writer is not None else 0
    has_writer = writer is not None and (bytes_written > 0 or bytes_produced > 0 or bytes_failed > 0)

    if not has_writer:
        try:
            stream = connection.statistics.stream_writer_output(
                acquisition_run_id=acquisition_id,
                data_selection=statistics.DataSelection(start=-1),
                _timeout=2.0,
            )
            messages = first_stream_messages(stream, limit=1)
            snapshots = list(safe_get(messages[0], "snapshots", []) or []) if messages else []
            if snapshots:
                wo = safe_get(snapshots[-1], "writer_output")
                bytes_written = int(safe_get(wo, "bytes_to_write_completed", 0) or 0)
                bytes_produced = int(safe_get(wo, "bytes_to_write_produced", 0) or 0)
                bytes_failed = int(safe_get(wo, "bytes_to_write_failed", 0) or 0)
                has_writer = True
        except Exception as exc:  # noqa: BLE001
            log_rpc_error("statistics.stream_writer_output", exc)

    if not has_writer:
        return None
    ys = safe_get(acquisition_info, "yield_summary") if acquisition_info is not None else None
    reads_written = int(safe_get(ys, "read_count", 0) or 0) if ys is not None else 0
    raw_files = safe_get(writer, "files_written") if writer is not None else None
    files_written = (
        int(raw_files)
        if isinstance(raw_files, int) and not isinstance(raw_files, bool) and raw_files >= 0
        else None
    )
    result: dict[str, Any] = {
        "bytes_written": bytes_written,
        "reads_written": reads_written,
        "bytes_to_write_produced": bytes_produced,
        "bytes_to_write_failed": bytes_failed,
    }
    if files_written is not None:
        result["files_written"] = files_written
    return result


def read_channel_map(connection: Any, channel_count: int | None = None) -> dict[str, Any] | None:
    """Build physical pore-map grid (x, y, state, group) via get_channels_layout + get_channel_states."""
    coords: dict[int, tuple[int, int]] = {}
    try:
        layout = connection.device.get_channels_layout()
        for record in safe_get(layout, "channel_records", []) or []:
            ch_id = int(safe_get(record, "id", 0) or 0)
            if ch_id <= 0:
                continue
            muxes = list(safe_get(record, "mux_records", []) or [])
            if muxes:
                px = int(safe_get(muxes[0], "phys_x", 0) or 0)
                py = int(safe_get(muxes[0], "phys_y", 0) or 0)
                coords[ch_id] = (px, py)
    except Exception:  # noqa: BLE001
        coords = {}

    total_channels = max(
        int(channel_count or 0),
        max(coords.keys()) if coords else 0,
    )
    if total_channels <= 0:
        try:
            fc = connection.device.get_flow_cell_info()
            total_channels = int(safe_get(fc, "channel_count", 0) or 0)
        except Exception:  # noqa: BLE001
            total_channels = 0
    if total_channels <= 0:
        return None

    states_by_channel: dict[int, str] = {}
    try:
        stream = connection.data.get_channel_states(
            first_channel=1,
            last_channel=total_channels,
            wait_for_processing=False,
            _timeout=2.5,
        )
        deadline = time.monotonic() + 2.5
        try:
            for msg in stream:
                for item in safe_get(msg, "channel_states", []) or []:
                    ch = int(safe_get(item, "channel", 0) or 0)
                    if ch <= 0:
                        continue
                    state = string_or_none(safe_get(item, "state_name")) or str(safe_get(item, "state_id", "unknown"))
                    states_by_channel[ch] = state
                if len(states_by_channel) >= total_channels or time.monotonic() >= deadline:
                    break
        except Exception as err:  # noqa: BLE001
            if not stream_deadline(err) and not states_by_channel and not coords:
                return None
        finally:
            cancel = getattr(stream, "cancel", None)
            if callable(cancel):
                try:
                    cancel()
                except Exception as cancel_err:  # noqa: BLE001
                    logger.debug("Channel map stream cancel error: %s", cancel_err)
    except Exception:  # noqa: BLE001
        if not coords:
            return None

    # Normalize coordinates onto a compact 0-based grid; synthesize grid if layout unavailable.
    if coords:
        xs = sorted({pt[0] for pt in coords.values()})
        ys = sorted({pt[1] for pt in coords.values()})
        x_idx = {val: i for i, val in enumerate(xs)}
        y_idx = {val: i for i, val in enumerate(ys)}
        width, height = len(xs), len(ys)
        channels_out = []
        for ch in range(1, total_channels + 1):
            if ch not in coords:
                continue
            px, py = coords[ch]
            state = states_by_channel.get(ch, "unknown")
            channels_out.append({
                "channel": ch,
                "x": x_idx[px],
                "y": y_idx[py],
                "state": state,
                "group": activity_group(state),
            })
    else:
        width = 32 if total_channels >= 512 else 16
        height = (total_channels + width - 1) // width
        channels_out = []
        for ch in range(1, total_channels + 1):
            state = states_by_channel.get(ch, "unknown")
            channels_out.append({
                "channel": ch,
                "x": (ch - 1) % width,
                "y": (ch - 1) // width,
                "state": state,
                "group": activity_group(state),
            })

    return {"width": width, "height": height, "channels": channels_out}



_UNIX_HOST_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_:/.-])/(?:var|opt|home|etc|tmp|mnt|usr|srv|root|proc|sys|run|dev|boot|private|Users|Volumes|Library|System)(?:/[^\s\"'<>`,)}\]\\]*)+"
)
_UNIX_FULL_HOST_PATH_RE = re.compile(
    r"^\s*/(?:var|opt|home|etc|tmp|mnt|usr|srv|root|proc|sys|run|dev|boot|private|Users|Volumes|Library|System)(?:/[^\r\n]*)?$"
)
_SCRIPT_HOST_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_:/.-])/(?:var/(?:lib|log|run|tmp|spool|cache)|opt/(?:ont|minknow|local)|home/[A-Za-z0-9._-]+|etc/[A-Za-z0-9._-]+|tmp/[A-Za-z0-9._-]+|mnt/[A-Za-z0-9._-]+|usr/(?:local|share|lib|bin)|srv/[A-Za-z0-9._-]+|root/[A-Za-z0-9._-]+|Users/[A-Za-z0-9._-]+|Volumes/[A-Za-z0-9._-]+|private/(?:var|tmp|etc))(?:/[^\s\"'<>`,)}\]\\]*)*"
)
_WIN_HOST_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:\\(?:[^\s\"'<>`,)}\]\\]+)")
_REPORT_DATA_ASSIGN_RE = re.compile(r"((?:(?:const|let|var)\s+|window\.)reportData\s*=\s*)")
_SCRIPT_OR_STYLE_RE = re.compile(r"(<(?:script|style)\b[^>]*>.*?</(?:script|style)>)", re.IGNORECASE | re.DOTALL)
_REDACTED_PATH = "<redacted-path>"


def scrub_host_paths_in_text(text: str) -> str:
    """Replace raw absolute host filesystem paths while preserving URLs and HTML tags."""
    if not text:
        return text
    cleaned = _UNIX_HOST_PATH_RE.sub(_REDACTED_PATH, text)
    cleaned = _WIN_HOST_PATH_RE.sub(_REDACTED_PATH, cleaned)
    return cleaned


def _scrub_json_string(value: str) -> str:
    if not value:
        return value
    if _UNIX_FULL_HOST_PATH_RE.fullmatch(value):
        return _REDACTED_PATH
    return scrub_host_paths_in_text(value)


def _scrub_json_value(value: Any) -> Any:
    if isinstance(value, str):
        return _scrub_json_string(value)
    if isinstance(value, list):
        return [_scrub_json_value(item) for item in value]
    if isinstance(value, dict):
        return {
            (_scrub_json_string(k) if isinstance(k, str) else k): _scrub_json_value(v)
            for k, v in value.items()
        }
    return value


def _json_for_html_script(obj: Any) -> str:
    return (
        json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        .replace("</", r"<\/")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _scrub_embedded_report_data(html: str) -> str:
    decoder = json.JSONDecoder()
    out: list[str] = []
    cursor = 0
    for match in _REPORT_DATA_ASSIGN_RE.finditer(html):
        if match.start() < cursor:
            continue
        json_start = match.end()
        try:
            parsed, json_end = decoder.raw_decode(html, json_start)
        except json.JSONDecodeError:
            continue
        out.append(html[cursor:json_start])
        out.append(_json_for_html_script(_scrub_json_value(parsed)))
        cursor = json_end
    if cursor == 0:
        return html
    out.append(html[cursor:])
    return "".join(out)


def _scrub_html_report(html: str) -> str:
    scrubbed = _scrub_embedded_report_data(html)
    parts = _SCRIPT_OR_STYLE_RE.split(scrubbed)
    result: list[str] = []
    for idx, part in enumerate(parts):
        if not part:
            continue
        if idx % 2 == 1:
            # Inside <script> or <style>: reportData JSON is already scrubbed structurally.
            # Only scrub unambiguous multi-segment host paths so JS regexes like /var/g are untouched.
            cleaned = _SCRIPT_HOST_PATH_RE.sub(_REDACTED_PATH, part)
            cleaned = _WIN_HOST_PATH_RE.sub(_REDACTED_PATH, cleaned)
            result.append(cleaned)
        else:
            result.append(scrub_host_paths_in_text(part))
    return "".join(result)


def scrub_report_content(content: str, *, report_format: str | None = None) -> str:
    """Structure-preserving scrubber removing raw host paths from JSON and HTML reports."""
    if not content:
        return ""
    fmt = str(report_format or "").strip().lower()
    trimmed = content.lstrip()
    if fmt == "json" or (not fmt and trimmed.startswith(("{", "["))):
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            return scrub_host_paths_in_text(content)
        return json.dumps(_scrub_json_value(parsed), ensure_ascii=False, separators=(",", ":"))
    return _scrub_html_report(content)


# ---------------------------------------------------------------------------
# Official Run Reports
# ---------------------------------------------------------------------------


def generate_run_report(
    connection: Any,
    minknow_run_id: str,
    *,
    report_format: str = "html",
) -> dict[str, Any]:
    """Generate MinKNOW's official HTML or JSON run report via protocol.generate_run_report."""
    fmt = str(report_format or "html").strip().lower()
    if fmt not in {"html", "json"}:
        raise ValueError("format must be 'html' or 'json'")
    include_input = fmt == "json"
    stream = connection.protocol.generate_run_report(
        protocol_run_id=minknow_run_id,
        include_input_data=include_input,
        _timeout=15.0,
    )
    chunks: list[str] = []
    total_len = 0
    stream_errors: list[Exception] = []
    for msg in first_stream_messages(stream, limit=2048, errors=stream_errors):
        piece = str(safe_get(msg, "input_data" if include_input else "report_data", "") or "")
        if not piece:
            continue
        if total_len + len(piece) > _MAX_REPORT_CHARS:
            chunks.append(piece[: max(0, _MAX_REPORT_CHARS - total_len)])
            break
        chunks.append(piece)
        total_len += len(piece)
    content = "".join(chunks)
    if not content and stream_errors:
        raise LookupError("Official MinKNOW run report is not available for this protocol run")
    return {
        "run_id": minknow_run_id,
        "format": fmt,
        "content": scrub_report_content(content, report_format=fmt),
        "fake_or_demo_devices": False,
    }


# ---------------------------------------------------------------------------
# Notifications & User Messages
# ---------------------------------------------------------------------------


def _normalize_severity(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if "error" in text:
        return "error"
    if "warn" in text:
        return "warning"
    if "trace" in text:
        return "info"
    return "info"


def list_notifications(manager: Any, *, limit: int = 200) -> dict[str, Any]:
    """Read MinKNOW notifications and manager log user messages safely."""
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    # 1. Manager NotificationsService
    try:
        svc_getter = getattr(manager, "notifications_service", None)
        notif_svc = svc_getter() if callable(svc_getter) else svc_getter
        if notif_svc is not None:
            stream = notif_svc.stream_notifications(include_updates_for_existing=False, _timeout=2.0)
            for resp in first_stream_messages(stream, limit=16):
                for notif in safe_get(resp, "notifications", []) or []:
                    nid = string_or_none(safe_get(notif, "id"))
                    if not nid or nid in seen_ids:
                        continue
                    seen_ids.add(nid)
                    content = safe_get(notif, "content")
                    raw_type = safe_get(content, "type")
                    type_label = enum_name(content, "type", raw_type) or str(raw_type or "")
                    extra = safe_get(content, "extra_data")
                    position = None
                    if extra:
                        try:
                            extra_dict = dict(extra)
                            position = string_or_none(
                                extra_dict.get("position")
                                or extra_dict.get("position_id")
                                or extra_dict.get("device_id")
                            )
                        except Exception:  # noqa: BLE001
                            position = None
                    items.append({
                        "id": nid,
                        "severity": _normalize_severity(type_label),
                        "code": string_or_none(safe_get(content, "notification_code")),
                        "message": str(safe_get(content, "notification_text", "") or ""),
                        "created_at": timestamp_seconds(safe_get(notif, "created_at")),
                        "read": bool(safe_get(notif, "read", False)),
                        "position": position,
                        "source": "notification",
                    })
    except Exception as exc:  # noqa: BLE001
        log_rpc_error("notifications.stream_notifications", exc)

    # 2. Manager LogService user messages
    try:
        log_getter = getattr(manager, "log", None)
        log_svc = log_getter() if callable(log_getter) else log_getter
        if log_svc is not None:
            stream = log_svc.get_user_messages(include_old_messages=True, _timeout=2.0)
            for msg in first_stream_messages(stream, limit=100):
                created_at = timestamp_seconds(safe_get(msg, "time"))
                ident = string_or_none(safe_get(msg, "identifier"))
                text = str(safe_get(msg, "user_message", "") or "")
                raw_sev = safe_get(msg, "severity")
                sev_label = enum_name(msg, "severity", raw_sev) or str(raw_sev or "")
                if "trace" in sev_label.lower():
                    continue
                digest = hashlib.sha1(f"{created_at}:{ident}:{text}".encode("utf-8", errors="ignore")).hexdigest()[:16]
                uid = f"user-msg-{digest}"
                if uid in seen_ids:
                    continue
                seen_ids.add(uid)
                extra = safe_get(msg, "extra_data")
                position = None
                if extra:
                    try:
                        extra_dict = dict(extra)
                        position = string_or_none(
                            extra_dict.get("position")
                            or extra_dict.get("position_id")
                            or extra_dict.get("device_id")
                        )
                    except Exception:  # noqa: BLE001
                        position = None
                items.append({
                    "id": uid,
                    "severity": _normalize_severity(sev_label),
                    "code": ident,
                    "message": text,
                    "created_at": created_at,
                    "read": True,
                    "position": position,
                    "source": "user_message",
                })
    except Exception as exc:  # noqa: BLE001
        log_rpc_error("log.get_user_messages", exc)

    items.sort(key=lambda row: (row.get("created_at") or 0), reverse=True)
    return {"notifications": items[:limit], "fake_or_demo_devices": False}


def mark_notifications_read(manager: Any, ids: list[str]) -> dict[str, Any]:
    """Mark one or more MinKNOW notifications as read."""
    clean_ids: list[str] = []
    skipped_ids: list[str] = []
    for raw in ids:
        nid = str(raw).strip()
        if not nid:
            continue
        if nid.startswith("user-msg-"):
            if nid not in skipped_ids:
                skipped_ids.append(nid)
        elif nid not in clean_ids:
            clean_ids.append(nid)
    if clean_ids:
        svc_getter = getattr(manager, "notifications_service", None)
        notif_svc = svc_getter() if callable(svc_getter) else svc_getter
        if notif_svc is None:
            raise RuntimeError("MinKNOW notifications service is unavailable")
        notif_svc.mark_notifications_as_read(ids=clean_ids)
    return {
        "marked": len(clean_ids),
        "marked_ids": clean_ids,
        "skipped_ids": skipped_ids,
        "updated": bool(clean_ids),
        "fake_or_demo_devices": False,
    }


# ---------------------------------------------------------------------------
# Hardware Check & Flow Cell Check (Platform QC) History
# ---------------------------------------------------------------------------


def _normalize_device_type_enum(obj: Any, field_name: str, raw: Any) -> str:
    label = (enum_name(obj, field_name, raw) or string_or_none(raw) or "").strip().upper()
    return _DEVICE_TYPE_MAP.get(label, label.lower() or "unknown")


def list_hardware_checks(
    manager: Any,
    *,
    position: str | None = None,
    count: int = 20,
) -> list[dict[str, Any]]:
    """Read recent manager-level hardware checks via HardwareCheckService.stream_hardware_check_results."""
    hc_getter = getattr(manager, "hardware_check", None)
    hc_svc = hc_getter() if callable(hc_getter) else hc_getter
    if hc_svc is None:
        return []
    stream = hc_svc.stream_hardware_check_results(count=count, _timeout=2.0)
    by_id: dict[str, dict[str, Any]] = {}
    for resp in first_stream_messages(stream, limit=max(count * 2, 40)):
        item = safe_get(resp, "hardware_check_result")
        if item is None:
            continue
        check_id = string_or_none(safe_get(item, "hardware_check_id"))
        if not check_id:
            continue
        raw_state = safe_get(item, "state")
        state_name = enum_name(item, "state", raw_state) or string_or_none(raw_state) or "UNKNOWN"
        script = safe_get(item, "hardware_check_script_data")
        positions_out: list[dict[str, Any]] = []
        for pos_res in safe_get(script, "position_check_results", []) or []:
            pos_id = string_or_none(safe_get(pos_res, "position_id")) or ""
            dev_type = _normalize_device_type_enum(pos_res, "device_type", safe_get(pos_res, "device_type"))
            hcr = safe_get(pos_res, "hardware_check_result")
            raw_status = safe_get(hcr, "status")
            raw_reason = safe_get(hcr, "failure_reason")
            positions_out.append({
                "position_id": pos_id,
                "device_type": dev_type,
                "status": enum_name(hcr, "status", raw_status) or string_or_none(raw_status) or "NONE",
                "failure_reason": enum_name(hcr, "failure_reason", raw_reason) or string_or_none(raw_reason) or "NoError",
                "adapter_id": string_or_none(safe_get(pos_res, "adapter_id")),
            })
        completed_at = timestamp_seconds(safe_get(item, "end_time"))
        overall_raw = safe_get(script, "overall_result") if script is not None else None
        is_terminal = state_name != "HARDWARE_CHECK_RUNNING"
        overall_result: bool | None = bool(overall_raw) if (is_terminal and overall_raw is not None) else None
        by_id[check_id] = {
            "hardware_check_id": check_id,
            "state": state_name,
            "progress_percent": int(safe_get(script, "progress_percent", 0) or 0) if script is not None else 0,
            "progress_eta_seconds": int(safe_get(script, "progress_eta_seconds", 0) or 0) if script is not None else 0,
            "overall_result": overall_result,
            "started_at": timestamp_seconds(safe_get(item, "start_time")),
            "completed_at": completed_at,
            "positions": positions_out,
        }
    checks = sorted(by_id.values(), key=lambda row: (row.get("started_at") or 0), reverse=True)
    if position:
        pos_str = str(position).strip()
        checks = [
            c for c in checks
            if any(p.get("position_id") == pos_str for p in c.get("positions") or [])
        ]
    return checks[:count]


def generate_hardware_check_report(manager: Any, check_id: str) -> dict[str, Any]:
    """Stream a hardware check report via HardwareCheckService.generate_hardware_check_report."""
    hc_getter = getattr(manager, "hardware_check", None)
    hc_svc = hc_getter() if callable(hc_getter) else hc_getter
    if hc_svc is None:
        raise RuntimeError("MinKNOW hardware check service is unavailable")
    stream = hc_svc.generate_hardware_check_report(hardware_check_id=check_id, _timeout=15.0)
    chunks: list[str] = []
    total_len = 0
    for msg in first_stream_messages(stream, limit=2048):
        piece = str(safe_get(msg, "report_data", "") or "")
        if not piece:
            continue
        if total_len + len(piece) > _MAX_REPORT_CHARS:
            chunks.append(piece[: max(0, _MAX_REPORT_CHARS - total_len)])
            break
        chunks.append(piece)
        total_len += len(piece)
    raw_content = "".join(chunks)
    return {
        "hardware_check_id": check_id,
        "content": scrub_report_content(raw_content),
        "fake_or_demo_devices": False,
    }


def list_flow_cell_checks(connection: Any, position_name: str, *, count: int = 20) -> list[dict[str, Any]]:
    """List Platform QC (flow cell check) runs for one MinKNOW position."""
    del position_name
    run_ids: list[str] = []
    used_pqc_filter = False
    try:
        from minknow_api import protocol_pb2  # type: ignore[import-not-found]

        filt = protocol_pb2.FilteringInfo(
            pqc_filter=protocol_pb2.FilteringInfo.PlatformQcFilter(),
            count=count,
        )
        resp = connection.protocol.list_protocol_runs(filter_info=filt)
        run_ids = [str(rid) for rid in (safe_get(resp, "run_ids", []) or []) if str(rid).strip()]
        used_pqc_filter = True
    except Exception:  # noqa: BLE001
        run_ids = []

    if not used_pqc_filter:
        try:
            resp = connection.protocol.list_protocol_runs()
            raw_ids = [str(rid) for rid in (safe_get(resp, "run_ids", []) or []) if str(rid).strip()]
            run_ids = raw_ids[-max(count * 3, 30):]
        except Exception as exc:  # noqa: BLE001
            log_rpc_error("protocol.list_protocol_runs", exc)
            return []

    checks: list[dict[str, Any]] = []
    for rid in run_ids:
        try:
            info = connection.protocol.get_run_info(run_id=rid)
        except Exception as exc:  # noqa: BLE001
            log_rpc_error("protocol.get_run_info", exc)
            continue
        has_pqc = _has_field(info, "pqc_result")
        pqc = safe_get(info, "pqc_result") if has_pqc else None
        proto_id = (string_or_none(safe_get(info, "protocol_id")) or "").lower()
        is_pqc = used_pqc_filter or has_pqc or "platform_qc" in proto_id or "flowcell_check" in proto_id
        if not is_pqc:
            continue
        fc = safe_get(info, "flow_cell")
        fc_id = (
            string_or_none(safe_get(pqc, "flow_cell_id"))
            or string_or_none(safe_get(fc, "user_specified_flow_cell_id"))
            or string_or_none(safe_get(fc, "flow_cell_id"))
        )
        prod_code = (
            string_or_none(safe_get(fc, "user_specified_product_code"))
            or string_or_none(safe_get(fc, "product_code"))
        )
        raw_state = safe_get(info, "state")
        state_name = enum_name(info, "state", raw_state) or string_or_none(raw_state) or "UNKNOWN"
        checks.append({
            "run_id": rid,
            "flow_cell_id": fc_id,
            "product_code": prod_code,
            "passed": bool(safe_get(pqc, "passed", False)) if pqc is not None else False,
            "total_pore_count": int(safe_get(pqc, "total_pore_count", 0) or 0) if pqc is not None else 0,
            "started_at": timestamp_seconds(safe_get(info, "start_time")),
            "completed_at": timestamp_seconds(safe_get(info, "end_time")),
            "state": state_name,
        })
    checks.sort(key=lambda row: (row.get("started_at") or 0), reverse=True)
    return checks[:count]
