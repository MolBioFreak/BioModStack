"""Host-side MinKNOW discovery, device control, protocol launch, and telemetry helpers.

This module runs in the host-agent process, not inside the BMS API container.
It must never fabricate devices: every returned position comes from MinKNOW's
``flow_cell_positions()`` call, and unavailable states return an empty list.
"""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
import logging
import math
import os
from pathlib import Path
import random
import re
import shutil
import stat
import threading
import time
from typing import Any, Callable, Iterable
from uuid import uuid4

from . import ont_minknow_telemetry as telemetry
from .ont_start_receipts import claim_start, finish_start

logger = logging.getLogger(__name__)

DEFAULT_MINKNOW_HOST = "localhost"
DEFAULT_MINKNOW_MANAGER_PORT = 9502
MAX_DISCOVERED_OUTPUT_FILES = 100000

MINKNOW_STATUS_CONFIGURED = "configured"
MINKNOW_STATUS_CLIENT_MISSING = "client_missing"
MINKNOW_STATUS_UNREACHABLE = "unreachable"
MINKNOW_STATUS_AUTH_ERROR = "auth_error"

_DEVICE_TYPE_MAP: dict[str, str] = {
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

_DEVICE_TYPE_SORT_RANK: dict[str, int] = {
    "mk1d": 0,
    "mk1b": 1,
    "mk1c": 2,
    "gridion": 3,
    "p2_solo": 4,
    "p2_integrated": 5,
    "promethion": 6,
    "pebble": 7,
    "unknown": 8,
}

_SAFE_SUBDIR_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
_SAFE_FC_IDENTITY_RE = re.compile(r"^[A-Za-z0-9 _-]{1,64}$")
_SAFE_SIM_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")
MIN_QSCORE_MIN = 0.0
MIN_QSCORE_MAX = 30.0
MIN_DUPLEX_QSCORE_MIN = 0.0
MIN_DUPLEX_QSCORE_MAX = 30.0
BARCODE_ALIAS_MAX_LEN = 64
RUN_HOURS_MAX = 168.0
_ALLOWED_MIN_READ_LENGTHS = frozenset({20, 200, 1000})
_BULK_CHANNEL_KEYS = frozenset({
    "raw",
    "unprocessed_raw",
    "events",
    "reads",
    "read_table",
    "multiplex",
    "mux_table",
    "channel_states",
})
_BULK_BOOL_KEYS = frozenset({
    "device_metadata",
    "device_commands",
    "dynamic_analysis_config",
    "force_all_read_metrics",
})
_BULK_ALLOWED_KEYS = _BULK_CHANNEL_KEYS | _BULK_BOOL_KEYS
_BULK_KEY_ALIASES: dict[str, str] = {"read_table": "reads", "mux_table": "multiplex"}
_POSITION_START_LOCKS_GUARD = threading.Lock()
_POSITION_START_LOCKS: dict[str, threading.Lock] = {}
_POLL_CACHE_LOCK = threading.Lock()
_PQC_CACHE: dict[tuple[str, str | None], tuple[float, dict[str, Any] | None]] = {}
_PQC_CACHE_TTL_SECONDS = 10.0
_HOST_INFO_CACHE: dict[tuple[str, int | None], tuple[float, dict[str, Any] | None]] = {}
_HOST_INFO_CACHE_TTL_SECONDS = 30.0
_BARCODE_KEYS_CACHE: dict[tuple[str, ...], tuple[float, list[str]]] = {}
_BARCODE_KEYS_CACHE_TTL_SECONDS = 60.0
_ALLOWED_SAMPLE_TYPES = frozenset({
    "test_sample",
    "positive_control",
    "negative_control",
    "no_template_control",
    "positive_control_1",
    "positive_control_2",
})
_ALLOWED_DATA_ACTIONS = {
    "default": "STOP_DEFAULT",
    "keep_all_data": "STOP_KEEP_ALL_DATA",
    "finish_processing": "STOP_FINISH_PROCESSING",
}


@dataclass(frozen=True)
class MinknowHostConfig:
    host: str = DEFAULT_MINKNOW_HOST
    port: int | None = DEFAULT_MINKNOW_MANAGER_PORT
    api_token: str | None = None
    client_cert_chain: bytes | None = None
    client_key: bytes | None = None

    @classmethod
    def from_env(cls) -> "MinknowHostConfig":
        port_text = os.getenv("BMS_ONT_MINKNOW_PORT", str(DEFAULT_MINKNOW_MANAGER_PORT)).strip()
        try:
            port: int | None = int(port_text) if port_text else None
        except ValueError:
            port = DEFAULT_MINKNOW_MANAGER_PORT
        return cls(
            host=os.getenv("BMS_ONT_MINKNOW_HOST", DEFAULT_MINKNOW_HOST).strip() or DEFAULT_MINKNOW_HOST,
            port=port,
            api_token=os.getenv("BMS_ONT_MINKNOW_API_TOKEN") or None,
        )


def _safe_get(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    try:
        return getattr(obj, name)
    except (AttributeError, TypeError):
        return default


def _string_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _float_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        inner = _safe_get(value, "value")
        if inner is None or isinstance(inner, bool) or not isinstance(inner, (int, float)):
            return None
        value = inner
    val = float(value)
    return round(val, 3) if math.isfinite(val) else None


def _has_field(obj: Any, name: str) -> bool:
    checker = getattr(obj, "HasField", None)
    if callable(checker):
        try:
            return bool(checker(name))
        except (AttributeError, TypeError, ValueError):
            return False
    return _safe_get(obj, name) is not None


def _enum_name(obj: Any, field_name: str, value: Any) -> str | None:
    """Best-effort protobuf enum label for MinKNOW MessageWrapper fields."""
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    descriptor = _safe_get(obj, "DESCRIPTOR")
    try:
        field = descriptor.fields_by_name[field_name]
        enum_value = field.enum_type.values_by_number.get(int(value))
        return enum_value.name if enum_value is not None else None
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def _message_firmware_versions(device_info: Any) -> list[dict[str, str]]:
    versions: list[dict[str, str]] = []
    for item in _safe_get(device_info, "firmware_version", []) or []:
        component = _string_or_none(_safe_get(item, "component"))
        version = _string_or_none(_safe_get(item, "version"))
        if component or version:
            versions.append({"component": component or "", "version": version or ""})
    return versions


def normalize_device_info(device_info: Any) -> dict[str, Any]:
    device_type = _safe_get(device_info, "device_type")
    return {
        "device_id": _string_or_none(_safe_get(device_info, "device_id")),
        "device_type": _enum_name(device_info, "device_type", device_type) or _string_or_none(device_type),
        "is_simulated": bool(_safe_get(device_info, "is_simulated", False)),
        "max_channel_count": _safe_get(device_info, "max_channel_count"),
        "max_wells_per_channel": _safe_get(device_info, "max_wells_per_channel"),
        "can_set_temperature": bool(_safe_get(device_info, "can_set_temperature", False)),
        "digitisation": _safe_get(device_info, "digitisation"),
        "firmware_version": _message_firmware_versions(device_info),
    }


def normalize_device_state(device_state: Any) -> dict[str, Any]:
    raw_state = _safe_get(device_state, "device_state")
    connector = _safe_get(device_state, "flow_cell_connector")
    return {
        "device_state": _enum_name(device_state, "device_state", raw_state) or _string_or_none(raw_state),
        "flow_cell_connector": _enum_name(device_state, "flow_cell_connector", connector) or _string_or_none(connector),
    }


def normalize_output_directories(output_dirs: Any) -> dict[str, str]:
    normalized: dict[str, str] = {}
    for key in ("output", "reads", "log"):
        value = _string_or_none(_safe_get(output_dirs, key))
        if value:
            normalized[key] = value
    return normalized


def _message_repeated(obj: Any, name: str) -> list[Any]:
    values = _safe_get(obj, name, [])
    try:
        return list(values or [])
    except TypeError:
        return []


def _extract_wrapper_string(obj: Any, key: str) -> str | None:
    raw = _safe_get(obj, key)
    if raw is None:
        return None
    if isinstance(raw, str):
        return raw.strip() or None
    val = _safe_get(raw, "value")
    return _string_or_none(val)


def _normalize_pqc_result(protocol_run: Any) -> dict[str, Any] | None:
    if not _has_field(protocol_run, "pqc_result"):
        return None
    pqc = _safe_get(protocol_run, "pqc_result")
    if pqc is None:
        return None
    fc_id = _string_or_none(_safe_get(pqc, "flow_cell_id"))
    pore_count = int(_safe_get(pqc, "total_pore_count", 0) or 0)
    passed = bool(_safe_get(pqc, "passed", False))
    if fc_id is None and pore_count == 0 and not passed and isinstance(pqc, dict) and not pqc:
        return None
    return {
        "flow_cell_id": fc_id,
        "passed": passed,
        "total_pore_count": pore_count,
    }


def _normalize_hw_check_result(protocol_run: Any) -> dict[str, Any] | None:
    if not _has_field(protocol_run, "hardware_check_result"):
        return None
    hcr = _safe_get(protocol_run, "hardware_check_result")
    if hcr is None:
        return None
    raw_status = _safe_get(hcr, "status")
    status_name = _enum_name(hcr, "status", raw_status) or _string_or_none(raw_status)
    if not status_name or status_name == "NONE":
        return None
    raw_reason = _safe_get(hcr, "failure_reason")
    reason_name = _enum_name(hcr, "failure_reason", raw_reason) or _string_or_none(raw_reason) or "NoError"
    return {
        "status": status_name,
        "failure_reason": reason_name,
    }


def _extract_protocol_purpose(protocol_run: Any, explicit_purpose: str | None = None) -> str | None:
    if explicit_purpose:
        return explicit_purpose
    direct = _string_or_none(_safe_get(protocol_run, "purpose"))
    if direct:
        return direct
    meta = _safe_get(protocol_run, "meta_info")
    tags = _safe_get(meta, "tags")
    if tags:
        try:
            exp_tag = tags["experiment type"]
            val = _string_or_none(_safe_get(exp_tag, "string_value"))
            if val:
                return val
        except (AttributeError, KeyError, TypeError, ValueError):
            logger.debug("Could not read protocol_run experiment_type tag")
    proto_id = (_string_or_none(_safe_get(protocol_run, "protocol_id")) or "").lower()
    if "platform_qc" in proto_id or "flowcell_check" in proto_id:
        return "platform_qc"
    if "hardware_check" in proto_id or "hardware_validation" in proto_id:
        return "hardware_check"
    if "sequencing" in proto_id:
        return "sequencing"
    return None


def _extract_protocol_phase(protocol_run: Any) -> str | None:
    """Read current protocol phase from phase_history[-1] (MinKNOW 6.1+), falling back to deprecated phase."""
    history = list(_safe_get(protocol_run, "phase_history", []) or [])
    if history:
        latest = history[-1]
        raw_hist_phase = _safe_get(latest, "phase")
        resolved = _enum_name(latest, "phase", raw_hist_phase) or _string_or_none(raw_hist_phase)
        if resolved:
            return resolved
    raw_phase = _safe_get(protocol_run, "phase")
    if raw_phase is None:
        return None
    return _enum_name(protocol_run, "phase", raw_phase) or _string_or_none(raw_phase)


def normalize_protocol_run(run: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key in ("run_id", "protocol_id", "identifier", "state", "sample_id", "experiment_group", "user_info"):
        value = _safe_get(run, key)
        if value is not None:
            result[key] = _enum_name(run, key, value) or _string_or_none(value) or value
    phase_label = _extract_protocol_phase(run)
    if phase_label is not None:
        result["phase"] = phase_label
    text = str(run)
    lowered = text.lower()
    if "hardware" in lowered or "flowcell_check" in lowered or "platform_qc" in lowered:
        result["hardware_check_like"] = True
    if "flowcell_check" in lowered or "platform_qc" in lowered:
        result["platform_qc_like"] = True
    return result or {"raw": text[:1200]}


def normalize_protocol_runs(payload: Any) -> list[dict[str, Any]]:
    runs = _message_repeated(payload, "protocol_runs") or _message_repeated(payload, "runs")
    if runs:
        return [normalize_protocol_run(run) for run in runs]
    run_ids = _message_repeated(payload, "run_ids")
    return [{"run_id": _string_or_none(run_id) or str(run_id)} for run_id in run_ids]


def normalize_acquisition_run(run: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key in ("run_id", "state", "status", "start_time", "end_time"):
        value = _safe_get(run, key)
        if value is not None:
            result[key] = _enum_name(run, key, value) or _string_or_none(value) or value
    return result or {"raw": str(run)[:1200]}


def normalize_acquisition_runs(payload: Any) -> list[dict[str, Any]]:
    runs = _message_repeated(payload, "acquisition_runs") or _message_repeated(payload, "runs")
    if runs:
        return [normalize_acquisition_run(run) for run in runs]
    run_ids = _message_repeated(payload, "run_ids")
    return [{"run_id": _string_or_none(run_id) or str(run_id)} for run_id in run_ids]


def normalize_current_protocol(protocol_run: Any, *, purpose: str | None = None) -> dict[str, Any] | None:
    if protocol_run is None:
        return None
    result: dict[str, Any] = {}
    for key in ("run_id", "protocol_id", "state", "sample_id", "experiment_group"):
        value = _safe_get(protocol_run, key)
        if value is not None:
            result[key] = _enum_name(protocol_run, key, value) or _string_or_none(value) or value
    phase_label = _extract_protocol_phase(protocol_run)
    if phase_label is not None:
        result["phase"] = phase_label

    user_info = _safe_get(protocol_run, "user_info")
    if user_info is not None:
        if not result.get("sample_id"):
            sample_id = _extract_wrapper_string(user_info, "sample_id")
            if sample_id:
                result["sample_id"] = sample_id
        if not result.get("experiment_group"):
            group_id = _extract_wrapper_string(user_info, "protocol_group_id")
            if group_id:
                result["experiment_group"] = group_id

    resolved_purpose = _extract_protocol_purpose(protocol_run, purpose)
    if resolved_purpose is not None:
        result["purpose"] = resolved_purpose

    result["can_pause"] = bool(_safe_get(protocol_run, "can_pause", False))
    result["can_trigger_mux_scan"] = bool(_safe_get(protocol_run, "can_trigger_mux_scan", False))
    started_at = telemetry.timestamp_seconds(_safe_get(protocol_run, "start_time"))
    if started_at is not None:
        result["started_at"] = started_at

    pqc_result = _normalize_pqc_result(protocol_run)
    if pqc_result is not None:
        result["pqc_result"] = pqc_result
    hw_result = _normalize_hw_check_result(protocol_run)
    if hw_result is not None:
        result["hardware_check_result"] = hw_result

    protocol_text = str(result.get("protocol_id") or "").lower()
    purpose_text = str(result.get("purpose") or "").lower()
    raw_text = str(protocol_run).lower()
    hw_like = (
        hw_result is not None
        or "hardware_check" in protocol_text
        or "hardware_validation" in protocol_text
        or "hardwarecheck" in raw_text
        or "hardware_check" in purpose_text
    )
    pqc_like = (
        pqc_result is not None
        or "platform_qc" in protocol_text
        or "flowcell_check" in protocol_text
        or "platform_qc" in purpose_text
        or "platform qc" in purpose_text
    )
    result["hardware_check_like"] = hw_like
    result["platform_qc_like"] = pqc_like
    return result or {"raw": str(protocol_run)}


def normalize_acquisition_status(status: Any) -> dict[str, Any]:
    raw = _safe_get(status, "status")
    return {"status": _enum_name(status, "status", raw) or _string_or_none(raw)}


def infer_ont_device_type(*, position_name: str | None, product_code: str | None, description: Any = None) -> str | None:
    haystack = " ".join(str(part).lower() for part in (position_name, product_code, description) if part is not None)
    if "mk1d" in haystack or "minion_mk1d" in haystack:
        return "mk1d"
    if "mk1c" in haystack or "minion_mk1c" in haystack:
        return "mk1c"
    if "mk1b" in haystack or "minion_mk1b" in haystack:
        return "mk1b"
    if "p2_integrated" in haystack or "p2 integrated" in haystack:
        return "p2_integrated"
    if "p2_solo" in haystack or "p2 solo" in haystack or "p2s-" in haystack:
        return "p2_solo"
    if "gridion" in haystack:
        return "gridion"
    if "promethion" in haystack:
        return "promethion"
    if "pebble" in haystack:
        return "pebble"
    if "minion" in haystack:
        return "mk1b"
    return None


def normalize_device_type(
    raw_device_type: Any = None,
    *,
    position_name: str | None = None,
    product_code: str | None = None,
    description: Any = None,
) -> str:
    if raw_device_type is not None:
        token = str(raw_device_type).strip().upper()
        if token in _DEVICE_TYPE_MAP:
            return _DEVICE_TYPE_MAP[token]
        if token.lower() in _DEVICE_TYPE_SORT_RANK:
            return token.lower()
    inferred = infer_ont_device_type(
        position_name=position_name,
        product_code=product_code,
        description=description,
    )
    return inferred or "unknown"


def _device_sort_key(device: dict[str, Any]) -> tuple[int, int, str]:
    dtype = str(device.get("device_type") or "unknown").strip().lower()
    rank = _DEVICE_TYPE_SORT_RANK.get(dtype, 8)
    sim_rank = 1 if device.get("is_simulated") is True else 0
    pos = str(device.get("position") or "").strip().lower()
    return (rank, sim_rank, pos)


def normalize_flow_cell_info(flow_cell_info: Any, *, sample_rate: Any = None) -> dict[str, Any]:
    raw_barcodes = _safe_get(flow_cell_info, "barcodes", [])
    barcodes: list[str] = []
    if raw_barcodes and not isinstance(raw_barcodes, (str, bytes)):
        try:
            barcodes = [str(item).strip() for item in raw_barcodes if str(item).strip()]
        except TypeError:
            barcodes = []
    return {
        "present": bool(_safe_get(flow_cell_info, "has_flow_cell", False)),
        "is_ctc": bool(_safe_get(flow_cell_info, "is_ctc", False)),
        "has_adapter": bool(_safe_get(flow_cell_info, "has_adapter", False)),
        "adapter_id": _string_or_none(_safe_get(flow_cell_info, "adapter_id")),
        "flow_cell_id": _string_or_none(_safe_get(flow_cell_info, "flow_cell_id")),
        "user_specified_flow_cell_id": _string_or_none(_safe_get(flow_cell_info, "user_specified_flow_cell_id")),
        "product_code": _string_or_none(_safe_get(flow_cell_info, "product_code")),
        "user_specified_product_code": _string_or_none(_safe_get(flow_cell_info, "user_specified_product_code")),
        "sample_rate": _safe_get(flow_cell_info, "sample_rate", sample_rate),
        "channel_count": _safe_get(flow_cell_info, "channel_count"),
        "wells_per_channel": _safe_get(flow_cell_info, "wells_per_channel"),
        "use_count": _safe_get(flow_cell_info, "use_count"),
        "use_count_limit": _safe_get(flow_cell_info, "use_count_limit"),
        "barcode_kit": _string_or_none(_safe_get(flow_cell_info, "barcode_kit")),
        "barcodes": barcodes,
        "asic_version": _string_or_none(_safe_get(flow_cell_info, "asic_version")),
    }


def _normalize_temperature(
    temp_resp: Any,
    *,
    can_set_temperature: bool = False,
    fan_speed: int | None = None,
) -> dict[str, Any] | None:
    if temp_resp is None and fan_speed is None and not can_set_temperature:
        return None
    heatsink: float | None = None
    asic: float | None = None
    current: float | None = None
    target: float | None = None

    if temp_resp is not None:
        target = _float_or_none(_safe_get(temp_resp, "target_temperature"))
        if _has_field(temp_resp, "minion"):
            minion = _safe_get(temp_resp, "minion")
            heatsink = _float_or_none(_safe_get(minion, "heatsink_temperature"))
            asic = _float_or_none(_safe_get(minion, "asic_temperature"))
            current = heatsink if heatsink is not None else asic
        elif _has_field(temp_resp, "promethion"):
            prom = _safe_get(temp_resp, "promethion")
            heatsink = _float_or_none(_safe_get(prom, "flowcell_temperature"))
            asic = _float_or_none(_safe_get(prom, "chamber_temperature"))
            current = heatsink if heatsink is not None else asic
        elif _has_field(temp_resp, "pebble"):
            peb = _safe_get(temp_resp, "pebble")
            asic = _float_or_none(_safe_get(peb, "asic_temperature"))
            heatsink = _float_or_none(_safe_get(peb, "instrument_temperature"))
            current = asic if asic is not None else heatsink
        elif isinstance(temp_resp, dict):
            current = _float_or_none(temp_resp.get("current"))
            heatsink = _float_or_none(temp_resp.get("heatsink"))
            asic = _float_or_none(temp_resp.get("asic"))
            if target is None:
                target = _float_or_none(temp_resp.get("target"))

    if current is None and target is None and heatsink is None and asic is None and fan_speed is None:
        return None
    return {
        "current": current,
        "target": target,
        "heatsink": heatsink,
        "asic": asic,
        "can_set_temperature": bool(can_set_temperature),
        "fan_speed": fan_speed,
    }


def _read_temperature_snapshot(connection: Any, *, can_set_temperature: bool = False) -> dict[str, Any] | None:
    temp_resp = None
    fan_speed: int | None = None
    try:
        temp_resp = connection.device.get_temperature()
    except Exception:  # noqa: BLE001
        temp_resp = None
    try:
        minion_dev = _safe_get(connection, "minion_device")
        if minion_dev is not None:
            rpm = _safe_get(minion_dev.get_fan_speed(), "rpm")
            if isinstance(rpm, (int, float)) and not isinstance(rpm, bool) and int(rpm) >= 0:
                fan_speed = int(rpm)
    except Exception:  # noqa: BLE001
        fan_speed = None
    return _normalize_temperature(temp_resp, can_set_temperature=can_set_temperature, fan_speed=fan_speed)


def normalize_position(
    position: Any,
    *,
    last_hardware_check: dict[str, Any] | None = None,
    include_history: bool = True,
    use_cache: bool = False,
) -> dict[str, Any]:
    position_name = _string_or_none(_safe_get(position, "name"))
    state = _string_or_none(_safe_get(position, "state"))
    running = bool(_safe_get(position, "running", False))
    description = _safe_get(position, "description")
    rpc_ports = _safe_get(description, "rpc_ports")
    secure_port = _safe_get(rpc_ports, "secure")
    position_device_type = _string_or_none(_safe_get(position, "device_type"))

    flow_cell: dict[str, Any] = {"present": False}
    device_info: dict[str, Any] = {}
    device_state_dict: dict[str, Any] = {}
    output_directories: dict[str, str] = {}
    acquisition_status: dict[str, Any] = {}
    current_protocol: dict[str, Any] | None = None
    protocol_runs: list[dict[str, Any]] = []
    acquisition_runs: list[dict[str, Any]] = []
    temperature: dict[str, Any] | None = None
    bias_voltage: float | None = None
    last_flow_cell_check: dict[str, Any] | None = None
    connection_error = None

    try:
        connection = position.connect()
        try:
            sample_rate = _safe_get(connection.device.get_sample_rate(), "sample_rate")
        except Exception:  # noqa: BLE001
            sample_rate = None
        flow_cell = normalize_flow_cell_info(connection.device.get_flow_cell_info(), sample_rate=sample_rate)
        device_info = normalize_device_info(connection.device.get_device_info())
        device_state_dict = normalize_device_state(connection.device.get_device_state())
        output_directories = normalize_output_directories(connection.instance.get_output_directories())
        acquisition_status = normalize_acquisition_status(connection.acquisition.current_status())

        temperature = _read_temperature_snapshot(
            connection,
            can_set_temperature=bool(device_info.get("can_set_temperature", False)),
        )
        try:
            bias_voltage = _float_or_none(_safe_get(connection.device.get_bias_voltage(), "bias_voltage"))
        except Exception:  # noqa: BLE001
            bias_voltage = None

        try:
            raw_current = connection.protocol.get_current_protocol_run()
            purpose = None
            try:
                purpose = _string_or_none(_safe_get(connection.protocol.get_protocol_purpose(), "purpose"))
            except Exception:  # noqa: BLE001
                purpose = None
            current_protocol = normalize_current_protocol(raw_current, purpose=purpose)
        except Exception:  # noqa: BLE001 - no current protocol is a normal MinKNOW state
            current_protocol = None

        if include_history:
            try:
                protocol_runs = normalize_protocol_runs(connection.protocol.list_protocol_runs())
            except Exception:  # noqa: BLE001 - history availability varies by MinKNOW version/state
                protocol_runs = []

            try:
                acquisition_runs = normalize_acquisition_runs(connection.acquisition.list_acquisition_runs())
            except Exception:  # noqa: BLE001 - history availability varies by MinKNOW version/state
                acquisition_runs = []

            pqc_cache_key = (position_name or "", flow_cell.get("flow_cell_id"))
            cached_pqc_hit = False
            if use_cache:
                now_mono = time.monotonic()
                with _POLL_CACHE_LOCK:
                    cached_entry = _PQC_CACHE.get(pqc_cache_key)
                    if cached_entry is not None and (now_mono - cached_entry[0]) < _PQC_CACHE_TTL_SECONDS:
                        last_flow_cell_check = dict(cached_entry[1]) if cached_entry[1] is not None else None
                        cached_pqc_hit = True
            if not cached_pqc_hit:
                try:
                    pqc_history = telemetry.list_flow_cell_checks(connection, position_name or "", count=1)
                    if pqc_history:
                        latest_pqc = pqc_history[0]
                        last_flow_cell_check = {
                            "run_id": latest_pqc["run_id"],
                            "flow_cell_id": latest_pqc.get("flow_cell_id"),
                            "product_code": latest_pqc.get("product_code"),
                            "passed": bool(latest_pqc.get("passed", False)),
                            "total_pore_count": int(latest_pqc.get("total_pore_count", 0) or 0),
                            "completed_at": latest_pqc.get("completed_at"),
                        }
                except Exception:  # noqa: BLE001
                    last_flow_cell_check = None
                if use_cache:
                    with _POLL_CACHE_LOCK:
                        _PQC_CACHE[pqc_cache_key] = (
                            time.monotonic(),
                            dict(last_flow_cell_check) if last_flow_cell_check is not None else None,
                        )
    except Exception as exc:  # noqa: BLE001 - MinKNOW/grpc exceptions vary by version
        connection_error = _safe_grpc_detail(exc, "MinKNOW position connection error")

    # Manager.position.running means the position's MinKNOW service is up,
    # not that sequencing is active. Only positive READY + no current protocol
    # evidence makes an otherwise running position idle; unknown states block.
    acquisition_state = str(acquisition_status.get("status") or "").upper()
    if not connection_error and acquisition_state == "READY" and current_protocol is None:
        running = False
    state = str(acquisition_status.get("status") or state or "unknown")

    product_code = flow_cell.get("user_specified_product_code") or flow_cell.get("product_code")
    normalized_type = normalize_device_type(
        device_info.get("device_type") or position_device_type,
        position_name=position_name,
        product_code=product_code,
        description=description,
    )

    is_simulated = bool(device_info.get("is_simulated", False)) or bool(_safe_get(position, "is_simulated", False))
    protocol_state = _string_or_none(_safe_get(position, "protocol_state"))
    if protocol_state is None:
        if current_protocol and current_protocol.get("state"):
            protocol_state = str(current_protocol["state"])
        elif not running and not connection_error:
            protocol_state = "PROTOCOL_IDLE"

    return {
        "position": position_name,
        "device_type": normalized_type,
        "device_id": device_info.get("device_id") or position_name,
        "is_simulated": is_simulated,
        "state": state,
        "device_state": device_state_dict.get("device_state"),
        "flow_cell_connector": device_state_dict.get("flow_cell_connector"),
        "running": running,
        "protocol_state": protocol_state,
        "available_for_run": bool((not running) and flow_cell.get("present") and not connection_error),
        "flow_cell": flow_cell,
        "temperature": temperature,
        "bias_voltage": bias_voltage,
        "firmware_version": device_info.get("firmware_version") or [],
        "device_info": device_info,
        "output_directories": output_directories,
        "acquisition_status": acquisition_status,
        "current_protocol": current_protocol,
        "last_flow_cell_check": last_flow_cell_check,
        "last_hardware_check": last_hardware_check,
        "protocol_runs": protocol_runs,
        "acquisition_runs": acquisition_runs,
        "hardware_check_runs": (
            ([current_protocol] if current_protocol and current_protocol.get("hardware_check_like") else [])
            + [run for run in protocol_runs if run.get("hardware_check_like")]
        ),
        "rpc_ports": {"secure": secure_port} if secure_port is not None else {},
        "connection_error": connection_error,
    }


def _collect_host_info(manager: Any, *, warnings: list[str] | None = None) -> dict[str, Any] | None:
    """Safely extract MinKNOW/Bream/basecaller versions and basecaller features."""
    minknow_ver = _string_or_none(_safe_get(manager, "core_version"))
    bream_ver = _string_or_none(_safe_get(manager, "bream_version"))
    basecaller_ver = _string_or_none(_safe_get(manager, "guppy_version"))
    proto_cfg_ver = _string_or_none(_safe_get(manager, "config_version"))
    rpc = _safe_get(manager, "rpc")
    if rpc is not None and (minknow_ver is None or bream_ver is None or basecaller_ver is None or proto_cfg_ver is None):
        try:
            ver = rpc.get_version_info()
            mk = _safe_get(ver, "minknow")
            minknow_ver = minknow_ver or _string_or_none(_safe_get(mk, "full"))
            bream_ver = bream_ver or _string_or_none(_safe_get(ver, "bream"))
            basecaller_ver = basecaller_ver or _string_or_none(
                _safe_get(ver, "basecaller_connected_version") or _safe_get(ver, "basecaller_build_version")
            )
            proto_cfg_ver = proto_cfg_ver or _string_or_none(_safe_get(ver, "protocol_configuration"))
        except Exception as exc:  # noqa: BLE001
            telemetry.log_rpc_error("manager.get_version_info", exc, warnings=warnings)

    adaptive_supported = False
    live_basecalling_supported = bool(basecaller_ver)
    if rpc is not None:
        try:
            features = rpc.get_basecaller_features()
            adaptive_supported = bool(_safe_get(features, "is_live_basecalling_with_adaptive_sampling_recommended", False))
            if adaptive_supported:
                live_basecalling_supported = True
        except Exception as exc:  # noqa: BLE001
            telemetry.log_rpc_error("manager.get_basecaller_features", exc, warnings=warnings)

    host_device: str | None = None
    can_basecall: str | None = None
    can_connect_usb: str | None = None
    basecalling_hardware: dict[str, Any] | None = None
    basecaller_api_port: int | None = None
    if rpc is not None:
        describe_fn = getattr(rpc, "describe_host", None)
        if callable(describe_fn):
            try:
                host_desc = describe_fn()
                raw_hd = _safe_get(host_desc, "type_of_host_device")
                host_device = _enum_name(host_desc, "type_of_host_device", raw_hd) or _string_or_none(raw_hd)
                raw_cb = _safe_get(host_desc, "can_basecall")
                can_basecall = _enum_name(host_desc, "can_basecall", raw_cb) or _string_or_none(raw_cb)
                raw_usb = _safe_get(host_desc, "can_connect_to_usb_device")
                can_connect_usb = _enum_name(host_desc, "can_connect_to_usb_device", raw_usb) or _string_or_none(raw_usb)
                hw = _safe_get(host_desc, "current_basecalling_hardware")
                if hw is not None:
                    gpus = [str(g) for g in (_safe_get(hw, "gpus", []) or []) if str(g).strip()]
                    basecalling_hardware = {"is_gpu": bool(_safe_get(hw, "is_gpu", False)), "gpus": gpus[:16]}
            except Exception as exc:  # noqa: BLE001
                logger.debug("manager.describe_host unavailable: %s", exc)
        bc_api_fn = getattr(rpc, "basecaller_api", None)
        if callable(bc_api_fn):
            try:
                bc_api = bc_api_fn()
                sec_port = _safe_get(bc_api, "secure")
                if isinstance(sec_port, int) and not isinstance(sec_port, bool) and sec_port > 0:
                    basecaller_api_port = sec_port
            except Exception as exc:  # noqa: BLE001
                logger.debug("manager.basecaller_api unavailable: %s", exc)

    if not any((minknow_ver, bream_ver, basecaller_ver, proto_cfg_ver, adaptive_supported, host_device)):
        return None
    out: dict[str, Any] = {
        "minknow_version": minknow_ver,
        "bream_version": bream_ver,
        "basecaller_version": basecaller_ver,
        "protocol_configuration_version": proto_cfg_ver,
        "live_basecalling_supported": live_basecalling_supported,
        "adaptive_sampling_supported": adaptive_supported,
    }
    if host_device is not None:
        out["host_device"] = host_device
    if can_basecall is not None:
        out["can_basecall"] = can_basecall
    if can_connect_usb is not None:
        out["can_connect_to_usb_device"] = can_connect_usb
    if basecalling_hardware is not None:
        out["basecalling_hardware"] = basecalling_hardware
    if basecaller_api_port is not None:
        out["basecaller_api_port"] = basecaller_api_port
    return out


def _collect_disk_space(manager: Any, *, warnings: list[str] | None = None) -> dict[str, Any] | None:
    """Safely extract disk capacity/usage metrics without leaking any mount paths or filesystem IDs."""
    rpc = _safe_get(manager, "rpc")
    if rpc is None:
        return None
    try:
        resp = rpc.get_disk_space_info()
        entries = list(_safe_get(resp, "filesystem_disk_space_info", []) or [])
        if not entries:
            return None
        chosen = next(
            (e for e in entries if any("read" in str(t).lower() for t in (_safe_get(e, "file_types_stored", []) or []))),
            entries[0],
        )
        capacity = int(_safe_get(chosen, "bytes_capacity", 0) or 0)
        available = int(_safe_get(chosen, "bytes_available", 0) or 0)
        used = max(0, capacity - available) if capacity > 0 else 0
        return {
            "bytes_available": available,
            "bytes_capacity": capacity,
            "bytes_used": used,
            "recommended_for_stopping": bool(_safe_get(chosen, "recommend_stop", False)),
            "recommended_for_alert": bool(_safe_get(chosen, "recommend_alert", False)),
        }
    except Exception as exc:  # noqa: BLE001
        telemetry.log_rpc_error("manager.get_disk_space_info", exc, warnings=warnings)
        return None


_HARDWARE_CHECK_STATUS_STREAM_TIMEOUT_SECONDS = 0.15
_HARDWARE_CHECK_CACHE_TTL_SECONDS = 15.0
_HARDWARE_CHECK_CACHE_LOCK = threading.Lock()
_HARDWARE_CHECK_CACHE: dict[tuple[str, int], tuple[float, dict[str, dict[str, Any]]]] = {}


def _clear_hardware_check_cache(cache_key: tuple[str, int] | None = None) -> None:
    with _HARDWARE_CHECK_CACHE_LOCK:
        if cache_key is None:
            _HARDWARE_CHECK_CACHE.clear()
        else:
            _HARDWARE_CHECK_CACHE.pop(cache_key, None)


class _ShortTimeoutHardwareCheckService:
    """Cap stream_hardware_check_results _timeout so idle streams do not stall /ont/status."""

    def __init__(self, wrapped: Any, *, timeout_seconds: float) -> None:
        self._wrapped = wrapped
        self._timeout_seconds = float(timeout_seconds)

    def stream_hardware_check_results(self, *args: Any, **kwargs: Any) -> Any:
        requested = kwargs.get("_timeout")
        if requested is None:
            kwargs["_timeout"] = self._timeout_seconds
        else:
            try:
                kwargs["_timeout"] = min(float(requested), self._timeout_seconds)
            except (TypeError, ValueError):
                kwargs["_timeout"] = self._timeout_seconds
        return self._wrapped.stream_hardware_check_results(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._wrapped, name)


class _ShortTimeoutHardwareCheckManager:
    def __init__(self, manager: Any, *, timeout_seconds: float) -> None:
        self._manager = manager
        self._timeout_seconds = float(timeout_seconds)

    def hardware_check(self) -> Any:
        hc_getter = getattr(self._manager, "hardware_check", None)
        hc_svc = hc_getter() if callable(hc_getter) else hc_getter
        if hc_svc is None:
            return None
        return _ShortTimeoutHardwareCheckService(hc_svc, timeout_seconds=self._timeout_seconds)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._manager, name)


def _latest_hardware_checks_by_position(
    manager: Any,
    *,
    stream_timeout: float = _HARDWARE_CHECK_STATUS_STREAM_TIMEOUT_SECONDS,
) -> dict[str, dict[str, Any]]:
    by_pos: dict[str, dict[str, Any]] = {}
    try:
        bounded_manager = _ShortTimeoutHardwareCheckManager(manager, timeout_seconds=stream_timeout)
        checks = telemetry.list_hardware_checks(bounded_manager, count=10)
    except Exception as exc:  # noqa: BLE001
        telemetry.log_rpc_error("hardware_check.list_hardware_checks", exc)
        return by_pos
    for check in checks:
        for pos in check.get("positions") or []:
            pid = _string_or_none(pos.get("position_id"))
            if not pid or pid in by_pos:
                continue
            by_pos[pid] = {
                "run_id": check["hardware_check_id"],
                "status": pos.get("status") or check.get("state") or "UNKNOWN",
                "overall_result": check.get("overall_result"),
                "completed_at": check.get("completed_at"),
            }
    return by_pos



_OUTSIDE_ALLOWED_ROOTS_MSG = "Path is outside allowed input directories"
_GRPC_INTERNAL_RE = re.compile(
    r"_InactiveRpcError|StatusCode\.[A-Z_]+|debug_error_string|grpc_message|grpc_status|created_time|file_line",
    re.IGNORECASE,
)
_LOCALHOST_ADDR_RE = re.compile(
    r"(?:ipv4:|ipv6:)?(?:\[::1\]|127\.0\.0\.1|localhost)(?::\d+)?",
    re.IGNORECASE,
)
_ERR_HOST_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_:/.-])(?:/[A-Za-z0-9._-]+){2,}|(?<![A-Za-z0-9_])[A-Za-z]:\\[^\s\"'<>`,)}\]\\]+"
)
_TRANSPORT_NOISE_RE = re.compile(
    r"failed to connect|connection refused|socket closed|deadline exceeded|dns resolution|transport is closing|handshake failed|\bunavailable\b",
    re.IGNORECASE,
)


def _safe_grpc_detail(exc: Exception, fallback: str) -> str:
    """Return a safe, redacted error detail without raw gRPC frames, ports, or host paths."""
    details_fn = getattr(exc, "details", None)
    raw: str | None = None
    if callable(details_fn):
        try:
            raw = _string_or_none(details_fn())
        except Exception:  # noqa: BLE001
            raw = None
    elif isinstance(exc, ValueError):
        raw = _string_or_none(str(exc))
    if not raw:
        return fallback
    single_line = raw.replace("\r", " ").replace("\n", " ").strip()
    if not single_line:
        return fallback
    if (
        _GRPC_INTERNAL_RE.search(single_line)
        or _LOCALHOST_ADDR_RE.search(single_line)
        or _TRANSPORT_NOISE_RE.search(single_line)
    ):
        return fallback
    cleaned = _ERR_HOST_PATH_RE.sub("<path>", single_line)
    cleaned = _LOCALHOST_ADDR_RE.sub("<host>", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned or cleaned == "<path>" or "/" in cleaned or ":\\" in cleaned:
        return fallback
    return cleaned[:240]


def _allowed_input_roots() -> list[Path]:
    """Return resolved host roots permitted for reference, BED, and playback inputs."""
    override = os.environ.get("BMS_HOST_AGENT_ALLOWED_INPUT_ROOTS", "").strip()
    raw_roots: list[Path] = []
    if override:
        for entry in override.split(os.pathsep):
            cleaned = entry.strip()
            if cleaned:
                raw_roots.append(Path(cleaned))
    else:
        inputs_env = os.environ.get("BMS_INPUTS_DIR", "").strip()
        if inputs_env:
            raw_roots.append(Path(inputs_env))
        data_env = os.environ.get("BMS_DATA_DIR", "").strip()
        if data_env:
            raw_roots.append(Path(data_env) / "inputs")
        home = Path.home()
        raw_roots.extend([
            home / ".biomodstack-dev" / "inputs",
            home / ".biomodstack" / "inputs",
            Path("/var/lib/minknow/data"),
        ])
    resolved_roots: list[Path] = []
    seen: set[str] = set()
    for root in raw_roots:
        try:
            resolved = root.expanduser().resolve(strict=False)
        except OSError:
            continue
        key = str(resolved)
        if key not in seen:
            seen.add(key)
            resolved_roots.append(resolved)
    return resolved_roots


def _resolve_allowed_input_path(raw_path: str) -> Path:
    """Resolve raw_path and verify containment inside allowed input roots before touching disk."""
    text = str(raw_path or "").strip()
    if not text or "\x00" in text:
        raise PermissionError(_OUTSIDE_ALLOWED_ROOTS_MSG)
    candidate = Path(text)
    if not candidate.is_absolute():
        raise PermissionError(_OUTSIDE_ALLOWED_ROOTS_MSG)
    try:
        resolved = candidate.resolve(strict=False)
    except OSError as exc:
        raise PermissionError(_OUTSIDE_ALLOWED_ROOTS_MSG) from exc
    for root in _allowed_input_roots():
        try:
            if resolved != root and resolved.is_relative_to(root):
                return resolved
        except ValueError:
            continue
    raise PermissionError(_OUTSIDE_ALLOWED_ROOTS_MSG)


_OUTSIDE_ALLOWED_READS_ROOTS_MSG = "Path is outside allowed reads directories"
_SAFE_LOG_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_SAFE_PROTOCOL_RUN_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def _allowed_reads_roots() -> list[Path]:
    """Return resolved host roots permitted for MinKNOW reads output directories."""
    override = os.environ.get("BMS_HOST_AGENT_ALLOWED_READS_ROOTS", "").strip()
    raw_roots: list[Path] = []
    if override:
        for entry in override.split(os.pathsep):
            cleaned = entry.strip()
            if cleaned:
                raw_roots.append(Path(cleaned))
    else:
        for env_key in ("BMS_ONT_READS_ROOT", "BMS_DATA_DIR"):
            val = os.environ.get(env_key, "").strip()
            if val:
                raw_roots.append(Path(val))
        input_override = os.environ.get("BMS_HOST_AGENT_ALLOWED_INPUT_ROOTS", "").strip()
        if input_override:
            for entry in input_override.split(os.pathsep):
                cleaned = entry.strip()
                if cleaned:
                    raw_roots.append(Path(cleaned))
        home = Path.home()
        raw_roots.extend([
            home / ".biomodstack-dev",
            home / ".biomodstack",
            Path("/var/lib/minknow/data"),
        ])
    resolved_roots: list[Path] = []
    seen: set[str] = set()
    for root in raw_roots:
        try:
            resolved = root.expanduser().resolve(strict=False)
        except OSError:
            continue
        key = str(resolved)
        if key not in seen:
            seen.add(key)
            resolved_roots.append(resolved)
    return resolved_roots


def _resolve_allowed_reads_path(raw_path: str) -> Path:
    """Resolve raw_path and verify containment inside allowed reads roots before touching MinKNOW."""
    text = str(raw_path or "").strip()
    if not text or "\x00" in text:
        raise PermissionError(_OUTSIDE_ALLOWED_READS_ROOTS_MSG)
    candidate = Path(text)
    if not candidate.is_absolute():
        raise PermissionError(_OUTSIDE_ALLOWED_READS_ROOTS_MSG)
    try:
        resolved = candidate.resolve(strict=False)
    except OSError as exc:
        raise PermissionError(_OUTSIDE_ALLOWED_READS_ROOTS_MSG) from exc
    for root in _allowed_reads_roots():
        try:
            if resolved == root or resolved.is_relative_to(root):
                return resolved
        except ValueError:
            continue
    raise PermissionError(_OUTSIDE_ALLOWED_READS_ROOTS_MSG)


def build_protocol_options_preflight(
    *,
    position: dict[str, Any],
    kit: str | None,
    basecalling_enabled: bool = True,
    output_directories: dict[str, Any] | None = None,
    protocol_id: str | None = None,
    basecalling_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    blockers: list[str] = []
    flow_cell = position.get("flow_cell") if isinstance(position, dict) else None
    if not (isinstance(flow_cell, dict) and flow_cell.get("present")):
        blockers.append("flowcell_absent")
    if bool(position.get("running")):
        blockers.append("position_already_running")
    if not str(kit or "").strip():
        blockers.append("kit_missing")
    if basecalling_enabled and not (basecalling_options or {}).get("simplex_models"):
        blockers.append("basecalling_model_missing")
    if not output_directories:
        blockers.append("output_directory_missing")
    return {
        "position": position.get("position"),
        "device_type": position.get("device_type"),
        "kit": kit,
        "can_start": not blockers,
        "blockers": blockers,
        "protocol_id": protocol_id,
        "basecalling_enabled": bool(basecalling_enabled),
        "basecalling_options": basecalling_options or {},
        "output_directories": output_directories or {},
        "flow_cell": flow_cell or {"present": False},
        "fake_or_demo_devices": False,
    }


def _protocols_module():
    from minknow_api.tools import protocols  # type: ignore[import-not-found]

    return protocols


def _connect_position(
    position_name: str,
    *,
    config: MinknowHostConfig | None = None,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[Any, Any]:
    """Return (manager, position connection) for one named MinKNOW position."""
    config = config or MinknowHostConfig.from_env()
    manager = (manager_factory or build_manager)(config)
    for position in manager.flow_cell_positions():
        if str(_safe_get(position, "name") or "") == str(position_name):
            return manager, position.connect()
    raise LookupError(f"MinKNOW position {position_name} was not found")


def _find_run_connection(
    minknow_run_id: str,
    *,
    position: str | None = None,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[Any, str, Any, Any] | None:
    """Locate (manager, position_name, connection, run_info) for a protocol run ID across positions."""
    config = MinknowHostConfig.from_env()
    manager = (manager_factory or build_manager)(config)
    target_position = _string_or_none(position)
    for pos_entry in manager.flow_cell_positions():
        pos_name = _string_or_none(_safe_get(pos_entry, "name"))
        if not pos_name:
            continue
        if target_position is not None and pos_name != target_position:
            continue
        position = pos_entry
        try:
            connection = position.connect()
            info = connection.protocol.get_run_info(run_id=minknow_run_id)
        except Exception as exc:  # noqa: BLE001
            telemetry.log_rpc_error("protocol.get_run_info", exc)
            continue
        if _string_or_none(_safe_get(info, "run_id")) == minknow_run_id:
            return manager, pos_name, connection, info
    return None


def _product_code(connection: Any) -> str | None:
    info = connection.device.get_flow_cell_info()
    return (
        _string_or_none(_safe_get(info, "user_specified_product_code"))
        or _string_or_none(_safe_get(info, "product_code"))
    )


def _sequencing_kits(connection: Any, product_code: str | None) -> list[str]:
    kits: set[str] = set()
    for protocol in _safe_get(connection.protocol.list_protocols(), "protocols", []) or []:
        tags = _safe_get(protocol, "tags", {}) or {}
        try:
            if tags["experiment type"].string_value != "sequencing":
                continue
            if product_code and tags["flow cell"].string_value != product_code:
                continue
            kit = tags["kit"].string_value
        except (KeyError, AttributeError, TypeError):
            continue
        if kit:
            kits.add(kit)
    return sorted(kits)


def _basecall_model_catalog(config: Any) -> list[dict[str, Any]]:
    """All non-outdated simplex models grouped by variant, with versions, stereo, and modification models."""
    by_variant: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for simplex in _safe_get(config, "simplex_models", []) or []:
        name = _string_or_none(_safe_get(simplex, "name"))
        variant = (_string_or_none(_safe_get(simplex, "variant")) or "").casefold()
        if not name or not variant or _safe_get(simplex, "outdated", False) is True:
            continue
        stereo_models = [
            str(_safe_get(s, "name"))
            for s in (_safe_get(simplex, "stereo_models", []) or [])
            if _string_or_none(_safe_get(s, "name")) and _safe_get(s, "outdated", False) is not True
        ]
        if variant in by_variant:
            entry = by_variant[variant]
            if name not in entry["versions"]:
                entry["versions"].append(name)
            for s_name in stereo_models:
                if s_name not in entry["stereo_models"]:
                    entry["stereo_models"].append(s_name)
                    entry["duplex_supported"] = True
            continue
        modified = [
            {
                "name": str(_safe_get(model, "name")),
                "variant": str(_safe_get(model, "variant")),
                "canonical_base": _string_or_none(_safe_get(model, "canonical_base")),
                "context": _string_or_none(_safe_get(model, "context")),
            }
            for model in _safe_get(simplex, "modified_models", []) or []
            if _string_or_none(_safe_get(model, "name"))
            and _string_or_none(_safe_get(model, "variant"))
            and _safe_get(model, "outdated", False) is not True
        ]
        by_variant[variant] = {
            "name": name,
            "variant": variant,
            "min_qscore": _safe_get(simplex, "default_q_score_cutoff"),
            "versions": [name],
            "duplex_supported": bool(stereo_models),
            "stereo_models": stereo_models,
            "modified_models": modified,
        }
        order.append(variant)
    return [by_variant[v] for v in order]


def _parse_expansion_kits(expansion_kits: list[str] | str | None) -> list[str]:
    if not expansion_kits:
        return []
    if isinstance(expansion_kits, str):
        items = [part.strip() for part in expansion_kits.split(",") if part.strip()]
    else:
        items = [str(part).strip() for part in expansion_kits if str(part).strip()]
    deduped: list[str] = []
    for item in items:
        if item not in deduped:
            deduped.append(item)
    return deduped


def _query_kit_catalogs(
    manager: Any,
    connection: Any,
    product_code: str | None,
    *,
    listed_protocols: list[Any] | None = None,
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Query dynamic sequencing kits, expansion kits, and barcode kit metadata."""
    kit_catalog: list[dict[str, Any]] = []
    expansion_kit_catalog: list[dict[str, Any]] = []
    barcode_info_map: dict[str, dict[str, Any]] = {}

    rpc = _safe_get(manager, "rpc")
    if rpc is not None:
        try:
            bki_resp = rpc.get_barcode_kit_info()
            raw_map = _safe_get(bki_resp, "barcode_kit_info") or {}
            for kit_name, info in dict(raw_map).items():
                barcode_info_map[str(kit_name)] = {
                    "both_ends_supported": bool(_safe_get(info, "is_both_ends", False)),
                }
        except Exception as exc:  # noqa: BLE001
            telemetry.log_rpc_error("manager.get_barcode_kit_info", exc)

    get_kits_fn = getattr(manager, "get_sequencing_kits", None)
    if callable(get_kits_fn):
        try:
            resp = get_kits_fn(flow_cell_product_code=product_code)
            raw_expansions = list(_safe_get(resp, "barcoding_expansion_kits", []) or [])
            expansion_codes = [
                _string_or_none(_safe_get(exp, "product_code")) or ""
                for exp in raw_expansions
            ]
            for exp_code in expansion_codes:
                if exp_code:
                    expansion_kit_catalog.append({
                        "id": exp_code,
                        "is_barcoding": True,
                        "barcode_count": None,
                    })
            for item in _safe_get(resp, "kits", []) or []:
                code = _string_or_none(_safe_get(item, "product_code"))
                if not code or bool(_safe_get(item, "no_sequencing_protocol", False)):
                    continue
                filters: list[str] = []
                for flag in ("dna", "rna", "pcr", "pcr_free", "frequently_used"):
                    if bool(_safe_get(item, flag, False)):
                        filters.append(flag)
                exp_indices = list(_safe_get(item, "barcoding_expansion_kits", []) or [])
                compatible_exps = [
                    expansion_codes[idx]
                    for idx in exp_indices
                    if isinstance(idx, int) and 0 <= idx < len(expansion_codes) and expansion_codes[idx]
                ]
                kit_catalog.append({
                    "id": code,
                    "filters": filters,
                    "is_barcoding": bool(_safe_get(item, "includes_barcoding", False)),
                    "expansion_kits": compatible_exps,
                    "barcode_count": None,
                })
        except Exception:  # noqa: BLE001
            kit_catalog = []
            expansion_kit_catalog = []

    available_kits = sorted({entry["id"] for entry in kit_catalog})
    if not available_kits:
        available_kits = _sequencing_kits(connection, product_code)
        for code in available_kits:
            kit_catalog.append({
                "id": code,
                "filters": [],
                "is_barcoding": code in barcode_info_map,
                "expansion_kits": [],
                "barcode_count": None,
            })

    # Merge expansion kits & kit metadata from connection.protocol.list_protocols() tags
    # (MinKNOW 6.10's experimental get_sequencing_kits returns empty barcoding_expansion_kits,
    # whereas list_protocols carries the authoritative per-(flow_cell, kit) "barcoding kits" tag).
    try:
        listed = (
            list(listed_protocols)
            if listed_protocols is not None
            else (_safe_get(connection.protocol.list_protocols(), "protocols", []) or [])
        )
        kit_by_id = {entry["id"]: entry for entry in kit_catalog}
        exp_by_id = {entry["id"]: entry for entry in expansion_kit_catalog}
        for proto in listed:
            tags = _safe_get(proto, "tags", {}) or {}
            try:
                exp_type = _string_or_none(_safe_get(tags["experiment type"], "string_value")) or ""
            except Exception:  # noqa: BLE001
                exp_type = ""
            if exp_type and exp_type != "sequencing":
                continue
            try:
                fc_tag = _string_or_none(_safe_get(tags["flow cell"], "string_value"))
            except Exception:  # noqa: BLE001
                fc_tag = None
            if product_code and fc_tag and fc_tag != product_code:
                continue
            try:
                kit_tag = _string_or_none(_safe_get(tags["kit"], "string_value"))
            except Exception:  # noqa: BLE001
                kit_tag = None
            if not kit_tag:
                continue
            tag_exps: list[str] = []
            try:
                if "barcoding kits" in tags:
                    raw_arr = _string_or_none(_safe_get(tags["barcoding kits"], "array_value"))
                    if raw_arr:
                        parsed = json.loads(raw_arr)
                        if isinstance(parsed, list):
                            tag_exps = [str(x).strip() for x in parsed if str(x).strip()]
            except Exception:  # noqa: BLE001
                tag_exps = []
            entry = kit_by_id.get(kit_tag)
            if entry is not None and tag_exps:
                merged_exps = list(entry.get("expansion_kits") or [])
                for ek in tag_exps:
                    if ek not in merged_exps:
                        merged_exps.append(ek)
                entry["expansion_kits"] = merged_exps
            for ek in tag_exps:
                if ek not in exp_by_id:
                    exp_entry = {
                        "id": ek,
                        "is_barcoding": (ek in barcode_info_map) if barcode_info_map else True,
                        "barcode_count": None,
                    }
                    expansion_kit_catalog.append(exp_entry)
                    exp_by_id[ek] = exp_entry
        # Reconcile is_barcoding against barcode_info_map when available (e.g. Cas9 EXP-C9S001 is non-barcoding).
        if barcode_info_map:
            for exp_entry in expansion_kit_catalog:
                exp_entry["is_barcoding"] = exp_entry["id"] in barcode_info_map
    except Exception as exc:  # noqa: BLE001
        telemetry.log_rpc_error("manager.get_barcode_kit_info", exc)

    return available_kits, kit_catalog, expansion_kit_catalog, barcode_info_map


def _query_barcode_keys(manager: Any, barcode_kits: list[str], *, use_cache: bool = False) -> list[str]:
    if not barcode_kits:
        return []
    cache_key = tuple(barcode_kits)
    if use_cache:
        now_mono = time.monotonic()
        with _POLL_CACHE_LOCK:
            cached = _BARCODE_KEYS_CACHE.get(cache_key)
            if cached is not None and (now_mono - cached[0]) < _BARCODE_KEYS_CACHE_TTL_SECONDS:
                return list(cached[1])
    rpc = _safe_get(manager, "rpc")
    if rpc is None:
        return []
    try:
        resp = rpc.get_barcode_keys(barcode_kit_names=barcode_kits)
        keys = [str(k) for k in (_safe_get(resp, "barcode_keys", []) or []) if str(k).strip()]
        if use_cache:
            with _POLL_CACHE_LOCK:
                _BARCODE_KEYS_CACHE[cache_key] = (time.monotonic(), list(keys))
        return keys
    except Exception as exc:  # noqa: BLE001
        telemetry.log_rpc_error("manager.get_barcode_keys", exc)
        return []


def _query_available_protocols(
    manager: Any,
    connection: Any,
    product_code: str | None,
    kit: str | None,
    *,
    listed_protocols: list[Any] | None = None,
) -> list[dict[str, Any]]:
    protocols_by_id: dict[str, dict[str, Any]] = {}
    try:
        listed = (
            list(listed_protocols)
            if listed_protocols is not None
            else (_safe_get(connection.protocol.list_protocols(), "protocols", []) or [])
        )
        for proto in listed:
            ident = _string_or_none(_safe_get(proto, "identifier"))
            if not ident:
                continue
            tags = _safe_get(proto, "tags", {}) or {}
            try:
                exp_type = _string_or_none(_safe_get(tags["experiment type"], "string_value")) or ""
            except Exception:  # noqa: BLE001
                exp_type = ""
            if exp_type and exp_type != "sequencing":
                continue
            try:
                fc_tag = _string_or_none(_safe_get(tags["flow cell"], "string_value"))
            except Exception:  # noqa: BLE001
                fc_tag = None
            if product_code and fc_tag and fc_tag != product_code:
                continue
            try:
                kit_tag = _string_or_none(_safe_get(tags["kit"], "string_value"))
            except Exception:  # noqa: BLE001
                kit_tag = None
            if kit and kit_tag and kit_tag != kit:
                continue
            speed = None
            sample_rate = None
            try:
                if "speed" in tags:
                    speed = int(_safe_get(tags["speed"], "int_value", 0) or 0) or None
            except (AttributeError, KeyError, TypeError, ValueError):
                speed = None
            try:
                if "sample rate" in tags:
                    sample_rate = int(_safe_get(tags["sample rate"], "int_value", 0) or 0) or None
            except (AttributeError, KeyError, TypeError, ValueError):
                sample_rate = None
            protocols_by_id[ident] = {
                "identifier": ident,
                "name": _string_or_none(_safe_get(proto, "name")) or ident,
                "experiment_type": exp_type or "sequencing",
                "speed": speed,
                "sample_rate": sample_rate,
            }
    except Exception as exc:  # noqa: BLE001
        telemetry.log_rpc_error("protocol.list_protocols", exc)

    find_fn = getattr(manager, "find_protocols", None)
    if not protocols_by_id and callable(find_fn) and product_code:
        try:
            from minknow_api import manager_pb2  # type: ignore[import-not-found]

            resp = find_fn(
                experiment_type=manager_pb2.SEQUENCING,
                flow_cell_product_code=product_code,
                sequencing_kit=kit,
            )
            for item in _safe_get(resp, "protocols", []) or []:
                ident = _string_or_none(_safe_get(item, "identifier"))
                if ident and ident not in protocols_by_id:
                    protocols_by_id[ident] = {
                        "identifier": ident,
                        "name": ident.split(":", 1)[0],
                        "experiment_type": "sequencing",
                        "speed": None,
                        "sample_rate": None,
                    }
        except Exception as exc:  # noqa: BLE001
            telemetry.log_rpc_error("manager.find_protocols", exc)

    return sorted(protocols_by_id.values(), key=lambda row: row["identifier"])


_INTERNAL_MINKNOW_SUBDIRS = frozenset({
    "rpc-certs",
    "core-dump-db",
    "intermediate",
    "persistence",
    "queued_reads",
    "reads",
})


def _query_output_subdirectories(manager: Any) -> list[str]:
    """Return ONLY safe top-level directory names under MinKNOW's protocol output dir (no paths)."""
    rpc = _safe_get(manager, "rpc")
    if rpc is None:
        return []
    try:
        resp = rpc.list_protocol_output_dir_files(path="")
        names: list[str] = []
        direct_dirs = _safe_get(resp, "directories")
        if direct_dirs is not None:
            chunks: list[Any] = [resp]
        elif hasattr(resp, "__iter__"):
            chunks = list(resp)
        else:
            chunks = []
        for chunk in chunks:
            for entry in _safe_get(chunk, "directories", []) or []:
                name = _string_or_none(_safe_get(entry, "name"))
                if (
                    name
                    and not name.startswith(".")
                    and name not in _INTERNAL_MINKNOW_SUBDIRS
                    and _SAFE_SUBDIR_RE.fullmatch(name)
                    and name not in names
                ):
                    names.append(name)
        return sorted(names)
    except Exception as exc:  # noqa: BLE001
        telemetry.log_rpc_error("manager.list_protocol_output_dir_files", exc)
        return []


def protocol_options(
    position: str,
    *,
    kit: str | None = None,
    expansion_kits: list[str] | str | None = None,
    protocol_id: str | None = None,
    basecalling_enabled: bool = True,
    run_hours: float | None = None,
    status: dict[str, Any] | None = None,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> dict[str, Any] | None:
    """Resolve MinKNOW protocols, kits, barcoding kits, models, and output subdirs for any device."""
    status = status or (discover_status(manager_factory=manager_factory) if manager_factory is not None else discover_status())
    devices = status.get("live_devices") if isinstance(status, dict) else []
    selected_expansions = _parse_expansion_kits(expansion_kits)
    requested_protocol_id = _string_or_none(protocol_id)

    for device in devices or []:
        if str(device.get("position") or "") != str(position):
            continue
        output_dirs = (
            device.get("output_directories")
            or ((status.get("minknow") or {}).get("output_directories") or {})
            if isinstance(status, dict)
            else {}
        )
        resolved_protocol_id: str | None = None
        basecalling_options: dict[str, Any] = {}
        available_kits: list[str] = []
        kit_catalog: list[dict[str, Any]] = []
        expansion_kit_catalog: list[dict[str, Any]] = []
        available_barcoding_kits: list[dict[str, Any]] = []
        available_protocols: list[dict[str, Any]] = []
        output_subdirectories: list[str] = []
        barcoding_kits_for_selection: list[str] = []
        barcode_names: list[str] = []
        lookup_error: str | None = None

        flow_cell = device.get("flow_cell") if isinstance(device.get("flow_cell"), dict) else {"present": False}

        if flow_cell.get("present"):
            try:
                manager, connection = _connect_position(position, manager_factory=manager_factory)
                product = _product_code(connection)
                try:
                    listed_protocols = list(_safe_get(connection.protocol.list_protocols(), "protocols", []) or [])
                except Exception:  # noqa: BLE001
                    listed_protocols = []
                available_kits, kit_catalog, expansion_kit_catalog, barcode_info_map = _query_kit_catalogs(
                    manager, connection, product, listed_protocols=listed_protocols
                )
                available_protocols = _query_available_protocols(
                    manager, connection, product, kit, listed_protocols=listed_protocols
                )
                output_subdirectories = _query_output_subdirectories(manager)

                kit_entry = next((entry for entry in kit_catalog if entry["id"] == kit), None)
                if kit_entry and kit_entry.get("is_barcoding"):
                    barcoding_kits_for_selection.append(str(kit))
                elif kit and kit in barcode_info_map:
                    barcoding_kits_for_selection.append(str(kit))
                for exp in selected_expansions:
                    if exp not in barcoding_kits_for_selection:
                        barcoding_kits_for_selection.append(exp)

                use_bc_cache = manager_factory is None
                if barcoding_kits_for_selection:
                    barcode_names = _query_barcode_keys(
                        manager, barcoding_kits_for_selection, use_cache=use_bc_cache
                    )

                # Build available_barcoding_kits metadata without an N-RPC fanout loop.
                # Barcode keys are fetched once for the selected barcoding kits (above);
                # unselected kits reuse barcode_info_map metadata + any cached keys.
                relevant_bkits: list[str] = []
                for bk in barcoding_kits_for_selection:
                    if bk not in relevant_bkits and (not barcode_info_map or bk in barcode_info_map):
                        relevant_bkits.append(bk)
                if kit_entry:
                    for exp in kit_entry.get("expansion_kits") or []:
                        if exp not in relevant_bkits and (not barcode_info_map or exp in barcode_info_map):
                            relevant_bkits.append(exp)
                elif not kit:
                    for entry in kit_catalog:
                        if entry.get("is_barcoding") and entry["id"] not in relevant_bkits:
                            relevant_bkits.append(entry["id"])
                    for exp_entry in expansion_kit_catalog:
                        if exp_entry.get("is_barcoding") and exp_entry["id"] not in relevant_bkits:
                            relevant_bkits.append(exp_entry["id"])
                for bk in relevant_bkits[:24]:
                    if [bk] == barcoding_kits_for_selection:
                        bk_keys = list(barcode_names)
                    elif use_bc_cache:
                        with _POLL_CACHE_LOCK:
                            cached_bk = _BARCODE_KEYS_CACHE.get((bk,))
                            bk_keys = list(cached_bk[1]) if cached_bk is not None else []
                    else:
                        bk_keys = []
                    if barcode_info_map and bk not in barcode_info_map and not bk_keys:
                        continue
                    available_barcoding_kits.append({
                        "id": bk,
                        "barcode_count": len(bk_keys),
                        "barcodes": bk_keys,
                        "both_ends_supported": bool((barcode_info_map.get(bk) or {}).get("both_ends_supported", False)),
                    })

                if kit:
                    tools = _protocols_module()
                    if requested_protocol_id and (
                        not available_protocols
                        or any(p["identifier"] == requested_protocol_id for p in available_protocols)
                    ):
                        resolved_protocol_id = requested_protocol_id
                    else:
                        found = tools.find_protocol(
                            connection,
                            product_code=product,
                            kit=kit,
                            experiment_type="sequencing",
                        )
                        resolved_protocol_id = _string_or_none(
                            found if isinstance(found, str) else _safe_get(found, "identifier")
                        )
                    if resolved_protocol_id and basecalling_enabled:
                        sample_rate = flow_cell.get("sample_rate")
                        configs = manager.find_basecall_configurations(product, kit, sample_rate)
                        if not configs:
                            configs = manager.find_basecall_configurations(product, kit)
                            rates = {_safe_get(config, "sampling_rate") for config in configs}
                            if len(rates) == 1:
                                sample_rate = rates.pop()
                        _config, simplex = tools.find_default_simplex_model(connection, kit, sample_rate, configs)
                        basecalling_options = {
                            "simplex_models": [simplex.name],
                            "min_qscore": _safe_get(simplex, "default_q_score_cutoff"),
                        }
                        models = _basecall_model_catalog(_config)
                        if models:
                            basecalling_options["models"] = models
            except Exception as exc:  # noqa: BLE001 - grpc/minknow failures vary by version
                lookup_error = _safe_grpc_detail(exc, "MinKNOW protocol lookup failed")

        result = build_protocol_options_preflight(
            position=device,
            kit=kit,
            basecalling_enabled=basecalling_enabled,
            output_directories=output_dirs,
            protocol_id=resolved_protocol_id,
            basecalling_options=basecalling_options,
        )
        if kit and not resolved_protocol_id and "protocol_unavailable" not in result["blockers"]:
            result["blockers"].append("protocol_unavailable")
            result["can_start"] = False
        result["available_kits"] = available_kits
        result["kit_catalog"] = kit_catalog
        result["expansion_kit_catalog"] = expansion_kit_catalog
        result["available_barcoding_kits"] = available_barcoding_kits
        result["available_protocols"] = available_protocols
        result["selected_expansion_kits"] = selected_expansions
        result["output_subdirectories"] = output_subdirectories
        result["barcoding_supported"] = bool(barcoding_kits_for_selection)
        result["barcoding_kits_for_selection"] = barcoding_kits_for_selection
        result["barcode_names"] = barcode_names
        result["is_flongle"] = bool(flow_cell.get("has_adapter", False))
        result["channel_count"] = flow_cell.get("channel_count")
        if run_hours is not None:
            result["run_hours"] = run_hours
        if lookup_error:
            result["lookup_error"] = lookup_error
        return result
    return None


def _count_fasta_stats(path: Path) -> tuple[int | None, int | None]:
    """Quick FASTA sequence count & total base length (returns (None, None) for binary .mmi)."""
    if path.suffix.lower() == ".mmi":
        return None, None
    try:
        seq_count = 0
        total_bases = 0
        with path.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                stripped = line.strip()
                if not stripped:
                    continue
                if stripped.startswith(">"):
                    seq_count += 1
                else:
                    total_bases += len(stripped)
        return (seq_count if seq_count > 0 else None), (total_bases if total_bases > 0 else None)
    except OSError:
        return None, None


def validate_reference(
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Validate an alignment/adaptive-sampling reference FASTA/MMI and optional BED via MinKNOW."""
    ref_source = _string_or_none(payload.get("reference_path"))
    bed_source = _string_or_none(payload.get("bed_path"))
    if not ref_source:
        return 400, {"detail": "reference_path is required", "fake_or_demo_devices": False}
    try:
        ref_path = _resolve_allowed_input_path(ref_source)
        bed_path = _resolve_allowed_input_path(bed_source) if bed_source else None
    except PermissionError:
        return 400, {"detail": _OUTSIDE_ALLOWED_ROOTS_MSG, "fake_or_demo_devices": False}
    if not ref_path.is_file():
        return 400, {
            "valid": False,
            "reference": {"valid": False, "sequence_count": None, "total_length": None, "error": "Reference file not found"},
            "bed": None,
            "fake_or_demo_devices": False,
        }
    if bed_path is not None and not bed_path.is_file():
        return 400, {
            "valid": False,
            "reference": {"valid": True, "sequence_count": None, "total_length": None, "error": None},
            "bed": {"valid": False, "error": "BED file not found"},
            "fake_or_demo_devices": False,
        }

    config = MinknowHostConfig.from_env()
    try:
        manager = (manager_factory or build_manager)(config)
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}

    staging = _adaptive_sampling_dir() / f"validate-{uuid4().hex[:12]}"
    try:
        staging.mkdir(parents=True, exist_ok=True)
        staging.chmod(0o755)
        suffix = ref_path.suffix.lower()
        staged_ref = staging / f"reference{suffix if suffix in {'.fasta', '.fa', '.fna', '.mmi'} else '.fasta'}"
        shutil.copyfile(ref_path, staged_ref)
        staged_ref.chmod(0o644)

        staged_bed: Path | None = None
        if bed_path is not None:
            staged_bed = staging / "targets.bed"
            shutil.copyfile(bed_path, staged_bed)
            staged_bed.chmod(0o644)

        seq_count, fasta_length = _count_fasta_stats(staged_ref)
        ref_result: dict[str, Any] = {
            "valid": True,
            "sequence_count": seq_count,
            "total_length": fasta_length,
            "error": None,
        }
        try:
            info = manager.get_alignment_reference_information(path=str(staged_ref))
            est_bases = int(_safe_get(info, "estimated_reference_size_bases", 0) or 0)
            if ref_result["total_length"] is None and est_bases > 0:
                ref_result["total_length"] = est_bases
            ref_result["estimated_load_time_seconds"] = _float_or_none(_safe_get(info, "estimated_load_time_seconds"))
            ref_result["recommended_live_usage"] = bool(_safe_get(info, "recommended_live_usage", True))
            ref_result["recommended_adaptive_sampling_usage"] = bool(
                _safe_get(info, "recommended_adaptive_sampling_usage", True)
            )
        except Exception as exc:  # noqa: BLE001
            ref_result["valid"] = False
            ref_result["error"] = _safe_grpc_detail(exc, "Reference validation failed")

        bed_result: dict[str, Any] | None = None
        if staged_bed is not None:
            bed_result = {"valid": False, "error": None}
            if not ref_result["valid"]:
                bed_result["error"] = "Reference validation failed"
            else:
                try:
                    rpc = _safe_get(manager, "rpc")
                    check_fn = getattr(rpc, "check_bed_file", None) or getattr(manager, "check_bed_file", None)
                    if callable(check_fn):
                        resp = check_fn(bed_file_path=str(staged_bed), index_file_path=str(staged_ref))
                        passed = bool(_safe_get(resp, "passed", False))
                        bed_result["valid"] = passed
                        if not passed:
                            bed_result["error"] = "BED file did not pass MinKNOW validation against reference"
                    else:
                        bed_result["valid"] = True
                except Exception as exc:  # noqa: BLE001
                    bed_result["valid"] = False
                    bed_result["error"] = _safe_grpc_detail(exc, "BED validation failed")

        overall_valid = bool(ref_result["valid"]) and (bed_result is None or bool(bed_result["valid"]))
        return 200, {
            "valid": overall_valid,
            "reference": ref_result,
            "bed": bed_result,
            "fake_or_demo_devices": False,
        }
    except OSError as exc:
        return 400, {"detail": _safe_grpc_detail(exc, "Could not stage reference files"), "fake_or_demo_devices": False}
    finally:
        shutil.rmtree(staging, ignore_errors=True)


# ---------------------------------------------------------------------------
# Protocol Start & Full Configuration Translation
# ---------------------------------------------------------------------------


def _stage_readable_file(request_id: str, source_path: str, target_stem: str, allowed_suffixes: set[str], default_suffix: str) -> Path:
    try:
        src = _resolve_allowed_input_path(source_path)
    except PermissionError as exc:
        raise ValueError(_OUTSIDE_ALLOWED_ROOTS_MSG) from exc
    if not src.is_file():
        raise FileNotFoundError(f"File not found: {src.name}")
    folder = _adaptive_sampling_dir() / request_id
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o755)
    suffix = src.suffix.lower()
    dest = folder / f"{target_stem}{suffix if suffix in allowed_suffixes else default_suffix}"
    shutil.copyfile(src, dest)
    dest.chmod(0o644)
    return dest


def _format_barcode_balance_barcodes(raw_barcodes: list[Any]) -> str | None:
    """Format barcode list (e.g. ['barcode01', 'barcode05'] or [1, 5]) for read_until parse_barcode_list."""
    nums: list[int] = []
    for item in raw_barcodes:
        if isinstance(item, int) and not isinstance(item, bool) and item > 0:
            nums.append(item)
            continue
        match = re.search(r"(\d+)$", str(item).strip())
        if match:
            val = int(match.group(1))
            if val > 0:
                nums.append(val)
    unique_nums = sorted(set(nums))
    if not unique_nums:
        return None
    return "[" + ",".join(str(n) for n in unique_nums) + "]"


def _on_off(value: bool) -> str:
    return "on" if value else "off"


def _position_start_lock(position_name: str) -> threading.Lock:
    with _POSITION_START_LOCKS_GUARD:
        lock = _POSITION_START_LOCKS.get(position_name)
        if lock is None:
            lock = threading.Lock()
            _POSITION_START_LOCKS[position_name] = lock
        return lock


def _format_bulk_file_content_entry(raw_entry: Any, channel_count: int) -> str:
    """Format one bulk_file_content item into MinKNOW config_argparse key=literal syntax."""
    token = str(raw_entry or "").strip()
    if not token:
        raise ValueError("bulk_file_content entries must be non-empty")
    safe_channels = max(1, int(channel_count))
    if "=" in token:
        raw_label, raw_val = token.split("=", 1)
        label = raw_label.strip()
        if label not in _BULK_ALLOWED_KEYS:
            raise ValueError(f"Unsupported bulk_file_content key: {label}")
        canonical = _BULK_KEY_ALIASES.get(label, label)
        try:
            parsed = ast.literal_eval(raw_val.strip())
        except (ValueError, SyntaxError) as exc:
            raise ValueError(f"Invalid bulk_file_content value for {label}") from exc
        if canonical in _BULK_BOOL_KEYS:
            if not isinstance(parsed, bool):
                raise ValueError(f"bulk_file_content '{canonical}' expects a boolean literal")
            return f"{canonical}={parsed}"
        if (
            not isinstance(parsed, list)
            or not parsed
            or not all(
                isinstance(rng, list)
                and len(rng) == 2
                and all(isinstance(v, int) and not isinstance(v, bool) for v in rng)
                and 1 <= rng[0] <= rng[1] <= max(safe_channels, 3000)
                for rng in parsed
            )
        ):
            raise ValueError(f"bulk_file_content '{canonical}' expects [[start,end]] channel ranges")
        compact = "[" + ",".join(f"[{rng[0]},{rng[1]}]" for rng in parsed) + "]"
        return f"{canonical}={compact}"
    if token not in _BULK_ALLOWED_KEYS:
        raise ValueError(f"Unsupported bulk_file_content key: {token}")
    canonical = _BULK_KEY_ALIASES.get(token, token)
    if canonical in _BULK_BOOL_KEYS:
        return f"{canonical}=True"
    return f"{canonical}=[[1,{safe_channels}]]"


def _dedupe_flag_group(proto_args: list[str], flag: str) -> list[str]:
    """Keep only the last occurrence of a multi-value CLI flag group (e.g. --barcoding)."""
    positions = [idx for idx, tok in enumerate(proto_args) if tok == flag]
    if len(positions) <= 1:
        return proto_args
    drop_starts = set(positions[:-1])
    cleaned: list[str] = []
    i = 0
    while i < len(proto_args):
        if i in drop_starts:
            i += 1
            while i < len(proto_args) and not proto_args[i].startswith("-"):
                i += 1
            continue
        cleaned.append(proto_args[i])
        i += 1
    return cleaned


def _apply_output_subdirectory(
    manager: Any,
    connection: Any,
    subdirectory: str | None,
) -> str | None:
    """Create and activate an output subdirectory (or restore default output dir when omitted).

    Returns the previous output directory path if mutated so callers can roll back on failure.
    """
    instance = _safe_get(connection, "instance")
    if instance is None or not hasattr(instance, "set_output_directory"):
        return None
    previous_output: str | None = None
    try:
        current_dirs = instance.get_output_directories()
        previous_output = _string_or_none(_safe_get(current_dirs, "output"))
    except Exception:  # noqa: BLE001
        previous_output = None
    default_output: str | None = None
    try:
        defaults = instance.get_default_output_directories()
        default_output = _string_or_none(_safe_get(defaults, "output"))
    except Exception:  # noqa: BLE001
        default_output = None
    if default_output is None:
        rpc = _safe_get(manager, "rpc")
        if rpc is not None:
            try:
                defaults = rpc.get_default_output_directories()
                default_output = _string_or_none(_safe_get(defaults, "output"))
            except Exception:  # noqa: BLE001
                default_output = None
    if subdirectory:
        if not _SAFE_SUBDIR_RE.fullmatch(subdirectory):
            raise ValueError("output_subdirectory must contain only letters, digits, '.', '_', or '-' (max 120 chars)")
        parent = default_output or ""
        create_fn = getattr(manager, "create_directory", None)
        if callable(create_fn):
            target_path = create_fn(name=subdirectory, parent_path=parent)
        elif parent:
            target_path = str(Path(parent) / subdirectory)
        else:
            raise ValueError("Cannot determine default MinKNOW output root for output_subdirectory")
        target_str = str(target_path)
        instance.set_output_directory(path=target_str)
        rollback_target = previous_output or default_output
        return rollback_target if rollback_target and rollback_target != target_str else None
    if default_output and previous_output and previous_output != default_output:
        try:
            instance.set_output_directory(path=default_output)
            return previous_output
        except Exception as exc:  # noqa: BLE001
            telemetry.log_rpc_error("instance.set_output_directory", exc)
    return None


def _build_barcode_user_data(tools: Any, raw_samples: list[Any]) -> list[Any] | None:
    if not raw_samples:
        return None
    items: list[Any] = []
    for item in raw_samples:
        if not isinstance(item, dict):
            continue
        barcode = str(item.get("barcode") or "").strip()
        alias = str(item.get("alias") or "").strip()
        if not barcode:
            continue
        if len(alias) > BARCODE_ALIAS_MAX_LEN:
            raise ValueError(f"Barcode alias must be at most {BARCODE_ALIAS_MAX_LEN} characters")
        kwargs: dict[str, Any] = {"barcode_name": barcode, "alias": alias}
        sample_type = _string_or_none(item.get("sample_type"))
        if sample_type:
            normalized_st = sample_type.lower()
            if normalized_st not in _ALLOWED_SAMPLE_TYPES:
                raise ValueError(f"Unsupported barcode sample_type: {sample_type}")
            enum_val = getattr(tools.BarcodeUserData, normalized_st, None)
            kwargs["type"] = enum_val if enum_val is not None else normalized_st
        items.append(tools.BarcodeUserData(**kwargs))
    return items or None


def start_protocol(
    position_name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Start one sequencing protocol with full MinKNOW parity configuration."""
    if payload.get("confirm_start") is not True:
        return 400, {"detail": "confirm_start=true is required to start a MinKNOW run"}
    protocol_id = _string_or_none(payload.get("protocol_id"))
    if not protocol_id:
        return 400, {"detail": "protocol_id is required"}

    run_until_cfg = payload.get("run_until") if isinstance(payload.get("run_until"), dict) else None
    run_hours = payload.get("run_hours")
    if run_hours is not None:
        if isinstance(run_hours, bool) or not isinstance(run_hours, (int, float)) or not 0 < run_hours <= 168:
            return 400, {"detail": "run_hours must be greater than 0 and at most 168"}
    elif not run_until_cfg or not (run_until_cfg.get("stop_criteria") or run_until_cfg.get("pause_criteria")):
        return 400, {"detail": "run_hours must be greater than 0 and at most 168"}

    try:
        previous = claim_start(position_name, payload)
    except ValueError as exc:
        return 400, {"detail": str(exc)}
    if previous is not None:
        return previous
    request_id = payload["start_request_id"]

    def rejected(code: int, detail: str):
        return finish_start(position_name, request_id, code, {"detail": detail, "start_outcome": "rejected"})

    try:
        manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return rejected(404, str(exc))
    except Exception as exc:  # noqa: BLE001
        return rejected(503, _safe_grpc_detail(exc, "MinKNOW is unreachable"))

    flow_cell_info = connection.device.get_flow_cell_info()
    if not bool(_safe_get(flow_cell_info, "has_flow_cell", False)):
        return rejected(409, "No flow cell is inserted in this position")
    is_flongle = bool(_safe_get(flow_cell_info, "has_adapter", False))

    try:
        current = connection.protocol.get_current_protocol_run()
    except Exception:  # noqa: BLE001 - MinKNOW reports "no current protocol" as an error
        current = None
    if _string_or_none(_safe_get(current, "run_id")):
        return rejected(409, "A protocol is already running on this position")

    tools = _protocols_module()

    # Merge legacy flat keys and nested config sections seamlessly.
    bc_cfg = payload.get("basecalling") if isinstance(payload.get("basecalling"), dict) else {}
    barcoding_cfg = payload.get("barcoding") if isinstance(payload.get("barcoding"), dict) else {}
    alignment_cfg = payload.get("alignment") if isinstance(payload.get("alignment"), dict) else None
    adaptive_cfg = payload.get("adaptive_sampling") if isinstance(payload.get("adaptive_sampling"), dict) else None
    seq_cfg = payload.get("sequencing") if isinstance(payload.get("sequencing"), dict) else {}
    out_cfg = payload.get("output") if isinstance(payload.get("output"), dict) else {}

    basecalling_enabled = payload.get("basecalling_enabled") is True
    if "enabled" in bc_cfg:
        basecalling_enabled = bc_cfg.get("enabled") is True

    extra_args: list[str] = []
    basecalling = None
    modified_models: list[str] | None = None
    alignment_args = None
    ignore_unspecified_barcodes = (
        barcoding_cfg.get("ignore_unspecified_barcodes") is True
        if "ignore_unspecified_barcodes" in barcoding_cfg
        else payload.get("ignore_unspecified_barcodes") is True
    )
    barcoding_kits_list: list[str] = []
    trim_barcodes = (
        barcoding_cfg.get("trim_barcodes") is True
        if "trim_barcodes" in barcoding_cfg
        else payload.get("trim_barcodes") is True
    )
    barcodes_both_ends = (
        barcoding_cfg.get("barcodes_both_ends") is True
        if "barcodes_both_ends" in barcoding_cfg
        else payload.get("barcodes_both_ends") is True
    )
    min_qscore = bc_cfg.get("min_qscore") if "min_qscore" in bc_cfg else payload.get("min_qscore")
    min_duplex_qscore = bc_cfg.get("min_duplex_qscore") if "min_duplex_qscore" in bc_cfg else payload.get("min_duplex_qscore")
    min_bases = bc_cfg.get("min_bases") if "min_bases" in bc_cfg else payload.get("min_bases")
    max_bases = bc_cfg.get("max_bases") if "max_bases" in bc_cfg else payload.get("max_bases")

    if basecalling_enabled:
        simplex_model = (
            _string_or_none(bc_cfg.get("simplex_model"))
            or _string_or_none(payload.get("simplex_model"))
            or _string_or_none(bc_cfg.get("model_version"))
            or _string_or_none(payload.get("model_version"))
        )
        if not simplex_model:
            return rejected(400, "Basecalling needs a simplex model")

        stereo_model = _string_or_none(bc_cfg.get("stereo_model")) or _string_or_none(payload.get("stereo_model"))
        if not stereo_model and (bc_cfg.get("duplex") is True or payload.get("duplex") is True):
            # Resolve matching stereo model from MinKNOW's basecall configurations when duplex=True.
            try:
                product = _product_code(connection)
                kit_name = _string_or_none(payload.get("kit"))
                configs = manager.find_basecall_configurations(product, kit_name) if hasattr(manager, "find_basecall_configurations") else []
                for cfg in configs or []:
                    for sm in _safe_get(cfg, "simplex_models", []) or []:
                        if _string_or_none(_safe_get(sm, "name")) == simplex_model:
                            for st in _safe_get(sm, "stereo_models", []) or []:
                                if _safe_get(st, "outdated", False) is not True and _string_or_none(_safe_get(st, "name")):
                                    stereo_model = _string_or_none(_safe_get(st, "name"))
                                    break
                        if stereo_model:
                            break
                    if stereo_model:
                        break
            except Exception:  # noqa: BLE001
                stereo_model = None
        raw_bkits = barcoding_cfg.get("kits") if "kits" in barcoding_cfg else payload.get("barcoding_kits")
        if barcoding_cfg.get("enabled") is False:
            raw_bkits = []
        barcoding_kits_list = [str(k).strip() for k in (raw_bkits or []) if str(k).strip()]
        barcoding = (
            tools.BarcodingArgs(
                kits=barcoding_kits_list,
                trim_barcodes=trim_barcodes,
                barcodes_both_ends=barcodes_both_ends,
            )
            if barcoding_kits_list
            else None
        )
        raw_mods = bc_cfg.get("modified_models") if "modified_models" in bc_cfg else payload.get("modified_models")
        modified_models = [str(name).strip() for name in (raw_mods or []) if str(name).strip()] or None

        if alignment_cfg and _string_or_none(alignment_cfg.get("reference_path")):
            try:
                staged_align_ref = _stage_readable_file(
                    request_id,
                    str(alignment_cfg["reference_path"]),
                    "alignment_reference",
                    {".fasta", ".fa", ".fna", ".mmi"},
                    ".fasta",
                )
                staged_align_bed = None
                if _string_or_none(alignment_cfg.get("bed_path")):
                    staged_align_bed = _stage_readable_file(
                        request_id,
                        str(alignment_cfg["bed_path"]),
                        "alignment_targets",
                        {".bed"},
                        ".bed",
                    )
            except (ValueError, OSError) as exc:
                detail = _safe_grpc_detail(exc, "Alignment files could not be set up")
                return rejected(400, detail if detail == "Alignment files could not be set up" else f"Alignment files could not be set up: {detail}")
            align_ctor = getattr(tools, "AlignmentArgs", None)
            if callable(align_ctor):
                alignment_args = align_ctor(
                    reference_files=[str(staged_align_ref)],
                    bed_file=str(staged_align_bed) if staged_align_bed else None,
                )
            else:
                alignment_args = {
                    "reference_files": [str(staged_align_ref)],
                    "bed_file": str(staged_align_bed) if staged_align_bed else None,
                }
            if alignment_cfg.get("filter_unaligned") is True:
                extra_args.append("--filter_unaligned=on")
            elif alignment_cfg.get("filter_unaligned") is False:
                extra_args.append("--filter_unaligned=off")

        basecalling = tools.BasecallingArgs(
            simplex_model=simplex_model,
            modified_models=modified_models,
            stereo_model=stereo_model,
            barcoding=barcoding,
            alignment=alignment_args,
            min_qscore=min_qscore,
        )

        if min_qscore is not None:
            if isinstance(min_qscore, bool) or not isinstance(min_qscore, (int, float)) or not math.isfinite(float(min_qscore)) or not MIN_QSCORE_MIN <= float(min_qscore) <= MIN_QSCORE_MAX:
                return rejected(400, f"min_qscore must be between {int(MIN_QSCORE_MIN)} and {int(MIN_QSCORE_MAX)}")
        if min_duplex_qscore is not None:
            if isinstance(min_duplex_qscore, bool) or not isinstance(min_duplex_qscore, (int, float)) or not math.isfinite(float(min_duplex_qscore)) or not MIN_DUPLEX_QSCORE_MIN <= float(min_duplex_qscore) <= MIN_DUPLEX_QSCORE_MAX:
                return rejected(400, f"min_duplex_qscore must be between {int(MIN_DUPLEX_QSCORE_MIN)} and {int(MIN_DUPLEX_QSCORE_MAX)}")

        # Extended basecaller options passed through config_argparse extra_args.
        # Always override --barcoding with Python boolean literals because MinKNOW 6.10
        # config_argparse.apply_evaluated_config_options uses ast.literal_eval() and
        # crashes on unquoted trim_barcodes=on / require_barcodes_both_ends=on emitted
        # by minknow_api.tools.protocols.
        if barcoding_kits_list:
            bc_override = [
                "--barcoding",
                "barcoding_kits=['" + "','".join(barcoding_kits_list) + "',]",
                f"trim_barcodes={bool(trim_barcodes)}",
                f"require_barcodes_both_ends={bool(barcodes_both_ends)}",
            ]
            if ignore_unspecified_barcodes:
                bc_override.append("ignore_unspecified_barcodes=True")
            extra_args.extend(bc_override)

        if min_duplex_qscore is not None or min_bases is not None or max_bases is not None:
            rf_args = ["--read_filtering"]
            if min_qscore is not None:
                rf_args.append(f"min_qscore={min_qscore}")
            if min_duplex_qscore is not None:
                rf_args.append(f"min_duplex_qscore={min_duplex_qscore}")
            if min_bases is not None and int(min_bases) > 0:
                rf_args.append(f"min_bases={int(min_bases)}")
            if max_bases is not None and int(max_bases) > 0:
                rf_args.append(f"max_bases={int(max_bases)}")
            if len(rf_args) > 1:
                extra_args.extend(rf_args)

        estimate_poly_a = (
            bc_cfg.get("estimate_poly_a")
            if "estimate_poly_a" in bc_cfg
            else payload.get("estimate_poly_a")
        )
        if estimate_poly_a is not None:
            extra_args.append("--poly_a_tail_length_estimation=" + _on_off(bool(estimate_poly_a)))
    else:
        # Explicitly disable basecalling so protocol TOML defaults cannot re-enable it.
        extra_args.append("--base_calling=off")

    # Min read length (applies as custom setting in config_argparse: 20, 200, or 1000)
    min_read_length = bc_cfg.get("min_read_length") if "min_read_length" in bc_cfg else payload.get("min_read_length")
    if min_read_length is not None:
        if isinstance(min_read_length, bool) or int(min_read_length) not in _ALLOWED_MIN_READ_LENGTHS:
            return rejected(400, "min_read_length must be 20, 200, or 1000")
        extra_args.append(f"--min_read_length={int(min_read_length)}")

    # Adaptive sampling / Read Until
    read_until = None
    extra_read_until_tokens: list[str] = []
    if adaptive_cfg:
        try:
            read_until = _adaptive_sampling_args(tools, request_id, adaptive_cfg)
            if adaptive_cfg.get("skip_rejected_reads") is True:
                extra_args.append("--skip_rejected_reads=on")
            elif adaptive_cfg.get("skip_rejected_reads") is False:
                extra_args.append("--skip_rejected_reads=off")
            if adaptive_cfg.get("mode") == "barcode_balance":
                bb_barcodes = adaptive_cfg.get("barcode_balance_barcodes")
                if isinstance(bb_barcodes, list) and bb_barcodes:
                    formatted = _format_barcode_balance_barcodes(bb_barcodes)
                    if formatted:
                        extra_read_until_tokens.append(f"barcode_balance_barcodes={formatted}")
                if adaptive_cfg.get("barcode_balance_after_seconds") is not None:
                    after_s = int(adaptive_cfg["barcode_balance_after_seconds"])
                    if not 0 <= after_s <= 86400:
                        raise ValueError("barcode_balance_after_seconds must be between 0 and 86400")
                    extra_read_until_tokens.append(f"barcode_balance_after_x_s={after_s}")
                if adaptive_cfg.get("barcode_balance_min_percent") is not None:
                    min_pct = int(adaptive_cfg["barcode_balance_min_percent"])
                    if not 0 <= min_pct <= 100:
                        raise ValueError("barcode_balance_min_percent must be between 0 and 100")
                    extra_read_until_tokens.append(f"barcode_balance_min_percent={min_pct}")
        except (ValueError, OSError) as exc:
            detail = _safe_grpc_detail(exc, "Adaptive sampling could not be set up")
            return rejected(400, detail if detail == "Adaptive sampling could not be set up" else f"Adaptive sampling could not be set up: {detail}")

    # Sequencing parameters
    disable_acs: bool | None = None
    mux_scan_period: float | None = None
    simulation_path: Path | None = None
    if seq_cfg:
        if "active_channel_selection" in seq_cfg and seq_cfg["active_channel_selection"] is not None:
            disable_acs = not bool(seq_cfg["active_channel_selection"])
        if seq_cfg.get("mux_scan_period") is not None:
            msp = float(seq_cfg["mux_scan_period"])
            if not 0.0 <= msp <= 24.0:
                return rejected(400, "mux_scan_period must be between 0 and 24 hours")
            mux_scan_period = msp
        if "pore_reserve" in seq_cfg and seq_cfg["pore_reserve"] is not None:
            extra_args.append("--pore_reserve=" + _on_off(bool(seq_cfg["pore_reserve"])))
        if seq_cfg.get("group_change_period") is not None:
            gcp = float(seq_cfg["group_change_period"])
            if not 0.5 <= gcp <= 48.0:
                return rejected(400, "group_change_period must be between 0.5 and 48 hours")
            extra_args.append(f"--group_change_period={gcp}")
        if seq_cfg.get("start_bias_voltage") is not None:
            sbv = int(seq_cfg["start_bias_voltage"])
            if not -300 <= sbv <= -100:
                return rejected(400, "start_bias_voltage must be between -300 and -100 mV")
            extra_args.append(f"--start_bias_voltage={sbv}")
        if _string_or_none(seq_cfg.get("simulation_path")):
            try:
                simulation_path = _stage_readable_file(
                    request_id,
                    str(seq_cfg["simulation_path"]),
                    "simulation_playback",
                    {".fast5", ".hdf5", ".h5", ".pod5"},
                    ".fast5",
                )
            except (ValueError, OSError) as exc:
                detail = _safe_grpc_detail(exc, "Simulation playback file could not be set up")
                return rejected(400, detail if detail == "Simulation playback file could not be set up" else f"Simulation playback file could not be set up: {detail}")

    # Output format configuration (preserving exact legacy defaults when out_cfg is absent!)
    pod5_enabled = bool(out_cfg.get("pod5", True))
    fastq_enabled = bool(out_cfg.get("fastq", bool(basecalling)))
    fastq_compress = bool(out_cfg.get("fastq_compress", True))
    bam_default = bool(modified_models or alignment_args)
    bam_enabled = bool(out_cfg.get("bam", bam_default))

    for prefix in ("pod5", "fastq", "bam"):
        rpf_val = out_cfg.get(f"{prefix}_reads_per_file")
        bpb_val = out_cfg.get(f"{prefix}_bases_per_batch")
        if rpf_val is not None and bpb_val is not None:
            return rejected(
                400,
                f"output.{prefix}_reads_per_file and output.{prefix}_bases_per_batch are mutually exclusive in MinKNOW",
            )

    def _out_args(prefix: str, enabled: bool) -> Any:
        if not enabled:
            return None
        rpf = out_cfg.get(f"{prefix}_reads_per_file")
        bd = out_cfg.get(f"{prefix}_batch_duration")
        bpb = out_cfg.get(f"{prefix}_bases_per_batch")
        if bpb is not None and int(bpb) > 0:
            extra_args.append(f"--{prefix}_bases_per_batch={int(bpb)}")
        return tools.OutputArgs(
            reads_per_file=int(rpf) if rpf is not None else None,
            batch_duration=int(bd) if bd is not None else None,
        )

    pod5_args = _out_args("pod5", pod5_enabled)
    fastq_args = _out_args("fastq", fastq_enabled)
    bam_args = _out_args("bam", bam_enabled)

    fc_channels_raw = _safe_get(flow_cell_info, "channel_count")
    channel_count = (
        int(fc_channels_raw)
        if isinstance(fc_channels_raw, int) and not isinstance(fc_channels_raw, bool) and fc_channels_raw > 0
        else (126 if is_flongle else 512)
    )

    if out_cfg:
        if "bam_only_primary_alignment" in out_cfg and out_cfg["bam_only_primary_alignment"] is not None and bam_enabled:
            extra_args.append("--bam_only_write_primary_alignment=" + _on_off(bool(out_cfg["bam_only_primary_alignment"])))
        if "split_files_by_barcode" in out_cfg and out_cfg["split_files_by_barcode"] is not None:
            extra_args.append("--split_files_by_barcode=" + _on_off(bool(out_cfg["split_files_by_barcode"])))
        if "split_pod5_files_by_barcode" in out_cfg and out_cfg["split_pod5_files_by_barcode"] is not None:
            extra_args.append("--split_pod5_files_by_barcode=" + _on_off(bool(out_cfg["split_pod5_files_by_barcode"])))
        if "generate_bulk_file" in out_cfg and out_cfg["generate_bulk_file"] is not None:
            gen_bulk = bool(out_cfg["generate_bulk_file"])
            extra_args.append("--generate_bulk_file=" + _on_off(gen_bulk))
            bulk_content = out_cfg.get("bulk_file_content")
            if gen_bulk and isinstance(bulk_content, list) and bulk_content:
                try:
                    formatted_bulk = [
                        _format_bulk_file_content_entry(item, channel_count)
                        for item in bulk_content
                        if str(item or "").strip()
                    ]
                except ValueError as exc:
                    return rejected(400, str(exc))
                if formatted_bulk:
                    extra_args.extend(["--bulk_file_content", *formatted_bulk])

    # Barcode user info
    try:
        barcode_info = _build_barcode_user_data(tools, payload.get("barcode_samples") or [])
    except ValueError as exc:
        return rejected(400, str(exc))

    # Validate run_until criteria before touching MinKNOW
    if run_until_cfg:
        try:
            telemetry.normalize_run_until_criteria_dict(run_until_cfg.get("stop_criteria"))
            telemetry.normalize_run_until_criteria_dict(run_until_cfg.get("pause_criteria"))
        except ValueError as exc:
            return rejected(400, str(exc))

    # Determine whether features require direct connection.protocol.start_protocol
    # (features that minknow_api.tools.protocols.start_protocol cannot express natively).
    pool_output = bool(payload.get("pool_output", False))
    needs_direct_rpc = (
        pool_output
        or bool(run_until_cfg)
        or (fastq_enabled and not fastq_compress)
        or bool(extra_read_until_tokens)
    )

    # Output subdirectory management + protocol start are serialized per position,
    # and any global output directory mutation is rolled back if start_protocol fails.
    output_subdir = _string_or_none(out_cfg.get("output_subdirectory"))

    def _rollback_output_dir(prev_path: str | None) -> None:
        if not prev_path:
            return
        inst = _safe_get(connection, "instance")
        if inst is not None and hasattr(inst, "set_output_directory"):
            try:
                inst.set_output_directory(path=prev_path)
            except Exception as exc:  # noqa: BLE001
                telemetry.log_rpc_error("instance.set_output_directory.rollback", exc)

    with _position_start_lock(position_name):
        try:
            previous_output_dir = _apply_output_subdirectory(manager, connection, output_subdir)
        except (ValueError, Exception) as exc:  # noqa: BLE001
            detail = _safe_grpc_detail(exc, "Output subdirectory could not be configured")
            return rejected(400, detail if detail == "Output subdirectory could not be configured" else f"Output subdirectory could not be configured: {detail}")

        try:
            if needs_direct_rpc and hasattr(connection.protocol, "start_protocol"):
                from minknow_api import protocol_pb2  # type: ignore[import-not-found]

                proto_args = tools.make_protocol_arguments(
                    basecalling=basecalling,
                    read_until=read_until,
                    pod5_arguments=pod5_args,
                    fastq_arguments=fastq_args,
                    bam_arguments=bam_args,
                    disable_active_channel_selection=bool(disable_acs) if disable_acs is not None else False,
                    mux_scan_period=mux_scan_period if mux_scan_period is not None else 1.5,
                    simulation_path=simulation_path,
                    args=extra_args or None,
                    is_flongle=is_flongle,
                )
                proto_args = _dedupe_flag_group(list(proto_args), "--barcoding")
                # Remove forced --fastq_data compress if fastq_compress is explicitly False.
                if fastq_enabled and not fastq_compress:
                    cleaned_args: list[str] = []
                    i = 0
                    while i < len(proto_args):
                        if proto_args[i] == "--fastq_data" and i + 1 < len(proto_args) and proto_args[i + 1] == "compress":
                            i += 2
                            continue
                        cleaned_args.append(proto_args[i])
                        i += 1
                    proto_args = cleaned_args
                # Inject extra barcode_balance tokens inside the single --read_until block!
                if extra_read_until_tokens and "--read_until" in proto_args:
                    idx = proto_args.index("--read_until") + 1
                    while idx < len(proto_args) and not proto_args[idx].startswith("-"):
                        idx += 1
                    proto_args[idx:idx] = extra_read_until_tokens

                user_info = protocol_pb2.ProtocolRunUserInfo()
                sample_id = _string_or_none(payload.get("sample_id")) or ""
                exp_group = _string_or_none(payload.get("experiment_group")) or ""
                if sample_id:
                    user_info.sample_id.value = sample_id
                if exp_group:
                    user_info.protocol_group_id.value = exp_group
                if pool_output:
                    user_info.pool_output = True
                if barcode_info:
                    user_info.barcode_user_info.extend(barcode_info)

                target_criteria = telemetry.build_target_run_until_criteria(
                    run_until_cfg,
                    fallback_run_hours=float(run_hours) if run_hours is not None else None,
                )
                started = connection.protocol.start_protocol(
                    identifier=protocol_id,
                    args=proto_args,
                    user_info=user_info,
                    target_run_until_criteria=target_criteria,
                )
                run_id = _string_or_none(_safe_get(started, "run_id"))
            else:
                start_kwargs: dict[str, Any] = {
                    "identifier": protocol_id,
                    "sample_id": _string_or_none(payload.get("sample_id")) or "",
                    "experiment_group": _string_or_none(payload.get("experiment_group")) or "",
                    "barcode_info": barcode_info,
                    "basecalling": basecalling,
                    "pod5_arguments": pod5_args,
                    "fastq_arguments": fastq_args,
                    "experiment_duration": float(run_hours) if run_hours is not None else 24.0,
                }
                if bam_args is not None:
                    start_kwargs["bam_arguments"] = bam_args
                if read_until is not None:
                    start_kwargs["read_until"] = read_until
                if disable_acs is not None:
                    start_kwargs["disable_active_channel_selection"] = disable_acs
                if mux_scan_period is not None:
                    start_kwargs["mux_scan_period"] = mux_scan_period
                if simulation_path is not None:
                    start_kwargs["simulation_path"] = simulation_path
                if extra_args:
                    start_kwargs["args"] = extra_args
                run_id = tools.start_protocol(connection, **start_kwargs)
        except Exception as exc:  # noqa: BLE001
            _rollback_output_dir(previous_output_dir)
            return finish_start(position_name, request_id, 502, {
                "detail": _safe_grpc_detail(exc, "MinKNOW start outcome is unknown"),
                "start_outcome": "unknown",
            })

        if not isinstance(run_id, str) or not run_id.strip():
            _rollback_output_dir(previous_output_dir)
            return finish_start(position_name, request_id, 502, {
                "detail": "MinKNOW returned no run ID; check MinKNOW before starting another run.",
                "start_outcome": "unknown",
            })
    return finish_start(position_name, request_id, 201, {
        "minknow_run_id": run_id,
        "start_outcome": "accepted",
        "fake_or_demo_devices": False,
    })


def build_manager(config: MinknowHostConfig):
    from minknow_api.manager import Manager  # type: ignore[import-not-found]

    return Manager(
        host=config.host,
        port=config.port,
        developer_api_token=config.api_token,
        client_certificate_chain=config.client_cert_chain,
        client_private_key=config.client_key,
    )


# ---------------------------------------------------------------------------
# Pre-Run Diagnostics & Device Controls
# ---------------------------------------------------------------------------


def begin_flow_cell_check(
    position_name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Start a MinKNOW Platform QC (Flow Cell Check) on one position."""
    if payload.get("confirm_start") is not True:
        return 400, {"detail": "confirm_start=true is required to start a flow cell check", "fake_or_demo_devices": False}
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}

    fc = normalize_flow_cell_info(connection.device.get_flow_cell_info())
    if not fc.get("present"):
        return 409, {"detail": "No flow cell is inserted in this position", "fake_or_demo_devices": False}

    try:
        current = connection.protocol.get_current_protocol_run()
    except Exception:  # noqa: BLE001
        current = None
    if _string_or_none(_safe_get(current, "run_id")):
        return 409, {"detail": "A protocol is already running on this position", "fake_or_demo_devices": False}

    product = fc.get("user_specified_product_code") or fc.get("product_code")
    fc_id = fc.get("user_specified_flow_cell_id") or fc.get("flow_cell_id")
    run_id: str | None = None

    begin_pqc = getattr(connection.protocol, "begin_platform_qc", None)
    if callable(begin_pqc):
        try:
            resp = begin_pqc()
            run_id = _string_or_none(_safe_get(resp, "run_id"))
        except Exception:  # noqa: BLE001
            run_id = None

    if not run_id:
        try:
            tools = _protocols_module()
            found = tools.find_protocol(connection, product_code=product or "", kit="", experiment_type="platform QC")
            proto_id = _string_or_none(found if isinstance(found, str) else _safe_get(found, "identifier"))
            if not proto_id:
                return 409, {"detail": "No Platform QC protocol available for this flow cell", "fake_or_demo_devices": False}
            resp = connection.protocol.start_protocol(identifier=proto_id, args=[])
            run_id = _string_or_none(_safe_get(resp, "run_id"))
        except Exception as exc:  # noqa: BLE001
            return 502, {"detail": _safe_grpc_detail(exc, "Failed to start flow cell check"), "fake_or_demo_devices": False}

    if not run_id:
        return 502, {"detail": "MinKNOW returned no run ID for flow cell check", "fake_or_demo_devices": False}
    with _POLL_CACHE_LOCK:
        for key in [k for k in _PQC_CACHE if k[0] == position_name]:
            _PQC_CACHE.pop(key, None)
    return 201, {
        "run_id": run_id,
        "position": position_name,
        "flow_cell_id": fc_id,
        "product_code": product,
        "status": "starting",
        "fake_or_demo_devices": False,
    }


def list_flow_cell_checks(
    position_name: str,
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Return Platform QC (flow cell check) history for one position."""
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    checks = telemetry.list_flow_cell_checks(connection, position_name, count=20)
    return 200, {
        "position": position_name,
        "checks": checks,
        "fake_or_demo_devices": False,
    }


def begin_hardware_check(
    position_name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Start a real MinKNOW hardware check via HardwareCheckService (or protocol fallback)."""
    if payload.get("confirm_start") is not True:
        return 400, {"detail": "confirm_start=true is required to start a hardware check", "fake_or_demo_devices": False}
    config = MinknowHostConfig.from_env()
    try:
        manager = (manager_factory or build_manager)(config)
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}

    check_id: str | None = None
    hc_getter = getattr(manager, "hardware_check", None)
    hc_svc = hc_getter() if callable(hc_getter) else hc_getter
    if hc_svc is not None:
        try:
            resp = hc_svc.start_hardware_check(position_ids=[position_name])
            check_id = _string_or_none(_safe_get(resp, "hardware_check_id"))
        except Exception as exc:  # noqa: BLE001
            hc_err = _safe_grpc_detail(exc, "Failed to start hardware check")
            # Fall through to protocol.begin_hardware_check if HardwareCheckService rejects.
            check_id = None
        else:
            hc_err = ""
    else:
        hc_err = ""

    if not check_id:
        try:
            _mgr, connection = _connect_position(position_name, manager_factory=lambda _c: manager)
            begin_hc = getattr(connection.protocol, "begin_hardware_check", None)
            if callable(begin_hc):
                resp = begin_hc()
                check_id = _string_or_none(_safe_get(resp, "run_id"))
        except LookupError as exc:
            return 404, {"detail": str(exc), "fake_or_demo_devices": False}
        except Exception as exc:  # noqa: BLE001
            detail = hc_err or _safe_grpc_detail(exc, "Failed to start hardware check")
            return 502, {"detail": detail, "fake_or_demo_devices": False}

    if not check_id:
        detail = hc_err or "MinKNOW did not return a hardware check ID"
        return 502, {"detail": detail[:500], "fake_or_demo_devices": False}
    _clear_hardware_check_cache((config.host, config.port))
    return 201, {
        "hardware_check_id": check_id,
        "position": position_name,
        "status": "running",
        "fake_or_demo_devices": False,
    }


def stop_hardware_check(
    check_id: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Stop a running manager-level hardware check."""
    if payload.get("confirm_stop") is not True:
        return 400, {"detail": "confirm_stop=true is required to stop a hardware check", "fake_or_demo_devices": False}
    requested = _string_or_none(check_id)
    if not requested:
        return 400, {"detail": "hardware_check_id is required", "fake_or_demo_devices": False}
    config = MinknowHostConfig.from_env()
    try:
        manager = (manager_factory or build_manager)(config)
        hc_getter = getattr(manager, "hardware_check", None)
        hc_svc = hc_getter() if callable(hc_getter) else hc_getter
        if hc_svc is None:
            return 503, {"detail": "MinKNOW hardware check service is unavailable", "fake_or_demo_devices": False}
        hc_svc.stop_hardware_check(hardware_check_id=requested)
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "Failed to stop hardware check"), "fake_or_demo_devices": False}
    _clear_hardware_check_cache((config.host, config.port))
    return 202, {
        "hardware_check_id": requested,
        "accepted": True,
        "fake_or_demo_devices": False,
    }


def list_hardware_checks(
    position: str | None = None,
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> dict[str, Any]:
    """List recent hardware check runs across the host (optionally filtered by position)."""
    config = MinknowHostConfig.from_env()
    try:
        manager = (manager_factory or build_manager)(config)
        checks = telemetry.list_hardware_checks(manager, position=position, count=20)
    except Exception:  # noqa: BLE001
        checks = []
    return {"hardware_checks": checks, "fake_or_demo_devices": False}


def hardware_check_report(
    check_id: str,
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Generate a hardware check report from MinKNOW."""
    requested = _string_or_none(check_id)
    if not requested:
        return 400, {"detail": "hardware_check_id is required", "fake_or_demo_devices": False}
    config = MinknowHostConfig.from_env()
    try:
        manager = (manager_factory or build_manager)(config)
        report = telemetry.generate_hardware_check_report(manager, requested)
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "Failed to generate hardware check report"), "fake_or_demo_devices": False}
    return 200, report


def refresh_position(
    position_name: str,
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    status = discover_status(manager_factory=manager_factory) if manager_factory is not None else discover_status()
    if status.get("implementation_status") != MINKNOW_STATUS_CONFIGURED:
        return 503, {
            "detail": "MinKNOW is not configured/reachable from the BMS host-agent",
            "implementation_status": status.get("implementation_status"),
            "fake_or_demo_devices": False,
        }
    for device in status.get("live_devices") or []:
        if str(device.get("position") or "") == str(position_name):
            return 200, {
                "action": "refresh",
                "detail": "Reopened the MinKNOW position connection and reread device/flow-cell state; this does not power-cycle the instrument.",
                "position": device,
                "fake_or_demo_devices": False,
            }
    return 404, {"detail": f"unknown ONT position: {position_name}", "fake_or_demo_devices": False}


def restart_position(
    position_name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Reset one MinKNOW position software instance via manager.reset_position."""
    if payload.get("confirm_restart") is not True:
        return 400, {"detail": "confirm_restart=true is required before resetting a position", "fake_or_demo_devices": False}
    force = bool(payload.get("force", False))
    config = MinknowHostConfig.from_env()
    try:
        manager = (manager_factory or build_manager)(config)
        if hasattr(manager, "reset_positions"):
            manager.reset_positions([position_name], force=force)
        elif hasattr(manager, "reset_position"):
            try:
                manager.reset_position(positions=[position_name], force=force)
            except TypeError:
                manager.reset_position(position_name, force=force)
        else:
            manager.rpc.reset_position(positions=[position_name], force=force)
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "Failed to reset MinKNOW position"), "fake_or_demo_devices": False}
    return 202, {
        "action": "restart",
        "position": position_name,
        "accepted": True,
        "detail": "MinKNOW position software reset requested.",
        "fake_or_demo_devices": False,
    }


def set_position_temperature(
    position_name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Set target temperature (15.0..45.0 C) for one position."""
    raw_temp = payload.get("temperature")
    if isinstance(raw_temp, bool) or not isinstance(raw_temp, (int, float)):
        return 400, {"detail": "temperature must be a number between 15.0 and 45.0", "fake_or_demo_devices": False}
    temp = float(raw_temp)
    if not math.isfinite(temp) or not 15.0 <= temp <= 45.0:
        return 400, {"detail": "temperature must be between 15.0 and 45.0 C", "fake_or_demo_devices": False}
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    try:
        connection.device.set_temperature(temperature=temp)
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "MinKNOW refused temperature update"), "fake_or_demo_devices": False}
    can_set = True
    try:
        can_set = bool(_safe_get(connection.device.get_device_info(), "can_set_temperature", True))
    except Exception as exc:  # noqa: BLE001
        telemetry.log_rpc_error("device.get_device_info", exc)
    snapshot = _read_temperature_snapshot(connection, can_set_temperature=can_set)
    return 200, {
        "position": position_name,
        "temperature": snapshot,
        "fake_or_demo_devices": False,
    }


def set_flow_cell_identity(
    position_name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Set user-specified flow cell ID and/or product code for EEPROM-less flow cells."""
    fc_id = _string_or_none(payload.get("flow_cell_id"))
    product_code = _string_or_none(payload.get("product_code"))
    if fc_id is None and product_code is None:
        return 400, {"detail": "Provide flow_cell_id and/or product_code", "fake_or_demo_devices": False}
    if fc_id is not None and not _SAFE_FC_IDENTITY_RE.fullmatch(fc_id):
        return 400, {"detail": "flow_cell_id must contain only alphanumeric, space, '-' or '_' characters", "fake_or_demo_devices": False}
    if product_code is not None and not _SAFE_FC_IDENTITY_RE.fullmatch(product_code):
        return 400, {"detail": "product_code must contain only alphanumeric, space, '-' or '_' characters", "fake_or_demo_devices": False}
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    try:
        if fc_id is not None:
            connection.device.set_user_specified_flow_cell_id(id=fc_id)
        if product_code is not None:
            connection.device.set_user_specified_product_code(code=product_code)
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "Failed to update flow cell identity"), "fake_or_demo_devices": False}
    try:
        sample_rate = _safe_get(connection.device.get_sample_rate(), "sample_rate")
    except Exception:  # noqa: BLE001
        sample_rate = None
    fc = normalize_flow_cell_info(connection.device.get_flow_cell_info(), sample_rate=sample_rate)
    return 200, {
        "position": position_name,
        "flow_cell": fc,
        "fake_or_demo_devices": False,
    }


def increment_flow_cell_use_count(
    position_name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Increment the washed flow cell use count on one position."""
    if payload.get("confirm_increment") is not True:
        return 400, {"detail": "confirm_increment=true is required to increment flow cell use count", "fake_or_demo_devices": False}
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    try:
        connection.device.increment_flow_cell_use_count()
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "Failed to increment flow cell use count"), "fake_or_demo_devices": False}
    try:
        sample_rate = _safe_get(connection.device.get_sample_rate(), "sample_rate")
    except Exception:  # noqa: BLE001
        sample_rate = None
    fc = normalize_flow_cell_info(connection.device.get_flow_cell_info(), sample_rate=sample_rate)
    return 200, {
        "position": position_name,
        "flow_cell": fc,
        "fake_or_demo_devices": False,
    }


def add_simulated_device(
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Create a real MinKNOW simulated device via ManagerService.add_simulated_device."""
    dev_type = str(payload.get("device_type") or "").strip().lower()
    if dev_type not in {"minion", "promethion", "p2"}:
        return 400, {"detail": "device_type must be 'minion', 'promethion', or 'p2'", "fake_or_demo_devices": False}
    requested_name = _string_or_none(payload.get("name"))
    if requested_name is not None and not _SAFE_SIM_NAME_RE.fullmatch(requested_name):
        return 400, {"detail": "Invalid simulated device name", "fake_or_demo_devices": False}

    config = MinknowHostConfig.from_env()
    try:
        manager = (manager_factory or build_manager)(config)
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}

    name = requested_name
    if not name:
        existing: set[str] = set()
        try:
            existing = {str(_safe_get(p, "name") or "") for p in manager.flow_cell_positions()}
        except Exception as exc:  # noqa: BLE001
            telemetry.log_rpc_error("manager.flow_cell_positions", exc)
        for _ in range(20):
            digits = f"{random.randint(10000, 99999)}"
            candidate = f"MS{digits}" if dev_type == "minion" else (f"P2S-{digits}" if dev_type == "p2" else f"PRO-{digits}")
            if candidate not in existing:
                name = candidate
                break
        name = name or f"MS{random.randint(10000, 99999)}"

    try:
        from minknow_api import manager_pb2  # type: ignore[import-not-found]

        type_map = {
            "minion": manager_pb2.SIMULATED_MINION,
            "promethion": manager_pb2.SIMULATED_PROMETHION,
            "p2": manager_pb2.SIMULATED_P2,
        }
        sim_enum = type_map[dev_type]
    except Exception:  # noqa: BLE001
        sim_enum = {"minion": 1, "promethion": 3, "p2": 4}[dev_type]

    try:
        manager.add_simulated_device(name=name, type=sim_enum)
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "Failed to add simulated device"), "fake_or_demo_devices": False}
    return 201, {
        "name": name,
        "device_type": dev_type,
        "added": True,
        "fake_or_demo_devices": False,
    }


def remove_simulated_device(
    name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Remove a MinKNOW simulated device via ManagerService.remove_simulated_device."""
    if payload.get("confirm_remove") is not True:
        return 400, {"detail": "confirm_remove=true is required to remove a simulated device", "fake_or_demo_devices": False}
    target = _string_or_none(name)
    if not target:
        return 400, {"detail": "device name is required", "fake_or_demo_devices": False}
    config = MinknowHostConfig.from_env()
    try:
        manager = (manager_factory or build_manager)(config)
        manager.remove_simulated_device(name=target)
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "Failed to remove simulated device"), "fake_or_demo_devices": False}
    return 200, {
        "name": target,
        "removed": True,
        "fake_or_demo_devices": False,
    }


def manage_simulated_flow_cell(
    position_name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Attach or detach a flow cell on a MinKNOW simulated position via DebugService."""
    action = str(payload.get("action") or "").strip().lower()
    if action not in {"connect", "disconnect"}:
        return 400, {"detail": "action must be 'connect' or 'disconnect'", "fake_or_demo_devices": False}

    config = MinknowHostConfig.from_env()
    try:
        manager = (manager_factory or build_manager)(config)
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}

    target_pos = None
    for position in manager.flow_cell_positions():
        if str(_safe_get(position, "name") or "") == position_name:
            target_pos = position
            break
    if target_pos is None:
        return 404, {"detail": f"MinKNOW position not found: {position_name}", "fake_or_demo_devices": False}

    try:
        connection = target_pos.connect()
        dev_info = normalize_device_info(connection.device.get_device_info())
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "Could not connect to MinKNOW position"), "fake_or_demo_devices": False}

    is_sim = bool(dev_info.get("is_simulated", False)) or bool(_safe_get(target_pos, "is_simulated", False))
    if not is_sim:
        return 400, {
            "detail": "Simulated flow-cell attach/detach is only allowed on simulated MinKNOW positions",
            "fake_or_demo_devices": False,
        }

    debug_svc = getattr(connection, "debug", None)
    if debug_svc is None:
        return 502, {"detail": "MinKNOW DebugService is unavailable on this position", "fake_or_demo_devices": False}

    if action == "connect":
        connect_kwargs: dict[str, Any] = {}
        for field in ("flow_cell_id", "product_code", "asic_id_str", "adapter_id", "flow_cell_partner"):
            val = _string_or_none(payload.get(field))
            if val is not None:
                if not _SAFE_FC_IDENTITY_RE.fullmatch(val):
                    return 400, {"detail": f"Invalid {field}", "fake_or_demo_devices": False}
                connect_kwargs[field] = val
        if "use_count" in payload and payload["use_count"] is not None:
            uc = payload["use_count"]
            if isinstance(uc, bool) or not isinstance(uc, int) or not 0 <= uc <= 100:
                return 400, {"detail": "use_count must be an integer from 0 to 100", "fake_or_demo_devices": False}
            connect_kwargs["use_count"] = uc
        if "product_code" not in connect_kwargs:
            connect_kwargs["product_code"] = "FLO-MIN114"
        if "flow_cell_id" not in connect_kwargs:
            connect_kwargs["flow_cell_id"] = f"SIM{random.randint(10000, 99999)}"
        try:
            debug_svc.connect_flow_cell(**connect_kwargs)
        except Exception as exc:  # noqa: BLE001
            return 502, {"detail": _safe_grpc_detail(exc, "Failed to attach simulated flow cell"), "fake_or_demo_devices": False}
    else:
        try:
            debug_svc.disconnect_flow_cell()
        except Exception as exc:  # noqa: BLE001
            return 502, {"detail": _safe_grpc_detail(exc, "Failed to detach simulated flow cell"), "fake_or_demo_devices": False}

    with _POLL_CACHE_LOCK:
        for k in [key for key in _PQC_CACHE if key[0] == position_name]:
            _PQC_CACHE.pop(k, None)
    try:
        sample_rate = _safe_get(connection.device.get_sample_rate(), "sample_rate")
    except Exception:  # noqa: BLE001
        sample_rate = None
    try:
        fc = normalize_flow_cell_info(connection.device.get_flow_cell_info(), sample_rate=sample_rate)
    except Exception:  # noqa: BLE001
        fc = {"present": action == "connect"}
    return 200, {
        "position": position_name,
        "action": action,
        "connected": bool(fc.get("present", action == "connect")),
        "flow_cell": fc,
        "fake_or_demo_devices": False,
    }


def _classify_output_file_kind(filename: str) -> str:
    lower = filename.lower()
    if lower.endswith((".fastq", ".fastq.gz", ".fq", ".fq.gz")):
        return "fastq"
    if lower.endswith(".pod5"):
        return "pod5"
    if lower.endswith((".bam", ".bam.bai", ".sam", ".cram")):
        return "bam"
    if lower.endswith((".html", ".json", ".md")) and ("report" in lower or "duty_time" in lower or "throughput" in lower):
        return "report"
    if lower.endswith((".txt", ".csv", ".tsv")) and ("summary" in lower or "sample_sheet" in lower or "barcode" in lower):
        return "summary"
    return "other"


def _validate_relative_subpath(raw_subpath: str | None) -> list[str]:
    text = str(raw_subpath or "").strip()
    if not text or text in {".", "/"}:
        return []
    if text.startswith("/") or "\\" in text or "\x00" in text:
        raise ValueError("subpath must be a safe relative path within the run output directory")
    parts: list[str] = []
    for seg in text.split("/"):
        if not seg or seg == ".":
            continue
        if seg == ".." or len(seg) > 255 or any(ord(ch) < 32 for ch in seg):
            raise ValueError("subpath contains forbidden path traversal or control characters")
        parts.append(seg)
    if len(parts) > 16:
        raise ValueError("subpath nesting depth exceeds maximum of 16")
    return parts


def _browse_confined_directory(root_path: Path, rel_parts: list[str], *, limit: int) -> dict[str, Any]:
    """List immediate child dirs and files under root_path/rel_parts without following symlinks."""
    if not root_path.is_absolute():
        raise ValueError("output root must be absolute")
    fd_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    current_fd = os.open(os.fsencode(str(root_path)), os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in rel_parts:
            next_fd = os.open(os.fsencode(part), fd_flags, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = next_fd
        directories: list[dict[str, Any]] = []
        files: list[dict[str, Any]] = []
        prefix = "/".join(rel_parts)
        with os.scandir(current_fd) as it:
            for entry in it:
                name = entry.name if isinstance(entry.name, str) else os.fsdecode(entry.name)
                try:
                    st = os.stat(entry.name, dir_fd=current_fd, follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISLNK(st.st_mode):
                    continue
                child_subpath = f"{prefix}/{name}" if prefix else name
                if stat.S_ISDIR(st.st_mode):
                    dir_count = 0
                    file_count = 0
                    try:
                        sub_fd = os.open(entry.name, fd_flags, dir_fd=current_fd)
                        try:
                            with os.scandir(sub_fd) as sub_it:
                                for idx, sub_e in enumerate(sub_it):
                                    if idx >= 5000:
                                        break
                                    try:
                                        sub_st = os.stat(sub_e.name, dir_fd=sub_fd, follow_symlinks=False)
                                    except OSError:
                                        continue
                                    if stat.S_ISLNK(sub_st.st_mode):
                                        continue
                                    if stat.S_ISDIR(sub_st.st_mode):
                                        dir_count += 1
                                    elif stat.S_ISREG(sub_st.st_mode):
                                        file_count += 1
                        finally:
                            os.close(sub_fd)
                    except OSError:
                        pass
                    directories.append({
                        "name": name,
                        "subpath": child_subpath,
                        "directory_count": dir_count,
                        "file_count": file_count,
                    })
                elif stat.S_ISREG(st.st_mode):
                    files.append({
                        "name": name,
                        "subpath": child_subpath,
                        "kind": _classify_output_file_kind(name),
                        "bytes": int(st.st_size),
                        "mtime_epoch": round(float(st.st_mtime), 3),
                    })
    finally:
        os.close(current_fd)

    directories.sort(key=lambda item: item["name"].lower())
    files.sort(key=lambda item: (-item["mtime_epoch"], item["name"].lower()))
    total_entries = len(directories) + len(files)
    truncated = total_entries > limit
    if truncated:
        kept_dirs = directories[:limit]
        rem = max(0, limit - len(kept_dirs))
        kept_files = files[:rem]
    else:
        kept_dirs = directories
        kept_files = files
    return {
        "current_subpath": "/".join(rel_parts),
        "parent_subpath": "/".join(rel_parts[:-1]) if rel_parts else None,
        "directories": kept_dirs,
        "files": kept_files,
        "total_entries": total_entries,
        "truncated": truncated,
    }


def browse_run_output_files(
    minknow_run_id: str,
    subpath: str | None = None,
    *,
    limit: int = 200,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Confined live/completed output file browser for one MinKNOW protocol run."""
    requested = str(minknow_run_id or "").strip()
    if not requested:
        return 400, {"detail": "minknow_run_id is required", "fake_or_demo_devices": False}
    try:
        rel_parts = _validate_relative_subpath(subpath)
    except ValueError as exc:
        return 400, {"detail": str(exc), "fake_or_demo_devices": False}
    bounded_limit = max(1, min(1000, int(limit or 200)))
    status = _call_discover_status(manager_factory=manager_factory, include_history=False)
    if status.get("implementation_status") != MINKNOW_STATUS_CONFIGURED:
        return 503, {"detail": "MinKNOW is unavailable", "fake_or_demo_devices": False}
    output_path: str | None = None
    found_position: str | None = None
    for device in status.get("live_devices") or []:
        pos_name = _string_or_none(device.get("position"))
        if not pos_name:
            continue
        try:
            _mgr, conn = (
                _connect_position(pos_name, manager_factory=manager_factory)
                if manager_factory is not None
                else _connect_position(pos_name)
            )
            info = conn.protocol.get_run_info(run_id=requested)
        except Exception as exc:  # noqa: BLE001
            telemetry.log_rpc_error("protocol.get_run_info", exc)
            continue
        if _string_or_none(_safe_get(info, "run_id")) == requested:
            output_path = _string_or_none(_safe_get(info, "output_path"))
            found_position = pos_name
            break
    if found_position is None:
        return 404, {"detail": f"MinKNOW run not found: {requested}", "fake_or_demo_devices": False}
    if not output_path:
        return 200, {
            "minknow_run_id": requested,
            "position": found_position,
            "available": False,
            "current_subpath": "/".join(rel_parts),
            "parent_subpath": "/".join(rel_parts[:-1]) if rel_parts else None,
            "directories": [],
            "files": [],
            "total_entries": 0,
            "truncated": False,
            "fake_or_demo_devices": False,
        }
    root = Path(output_path)
    if not root.exists() or not root.is_dir():
        return 200, {
            "minknow_run_id": requested,
            "position": found_position,
            "available": False,
            "current_subpath": "/".join(rel_parts),
            "parent_subpath": "/".join(rel_parts[:-1]) if rel_parts else None,
            "directories": [],
            "files": [],
            "total_entries": 0,
            "truncated": False,
            "fake_or_demo_devices": False,
        }
    try:
        listing = _browse_confined_directory(root, rel_parts, limit=bounded_limit)
    except FileNotFoundError:
        return 404, {"detail": "Output subdirectory not found", "fake_or_demo_devices": False}
    except (NotADirectoryError, PermissionError, OSError, ValueError) as exc:
        return 400, {"detail": _safe_grpc_detail(exc, "Cannot browse requested output subdirectory"), "fake_or_demo_devices": False}
    return 200, {
        "minknow_run_id": requested,
        "position": found_position,
        "available": True,
        **listing,
        "fake_or_demo_devices": False,
    }


def browse_active_run_output_files(
    position_name: str,
    subpath: str | None = None,
    *,
    limit: int = 200,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Confined output browser for the active protocol run on a MinKNOW position."""
    try:
        _mgr, conn = _connect_position(position_name, manager_factory=manager_factory)
        current = conn.protocol.get_current_protocol_run()
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 404, {"detail": _safe_grpc_detail(exc, "No active run on this position"), "fake_or_demo_devices": False}
    run_id = _string_or_none(_safe_get(current, "run_id"))
    if not run_id:
        return 404, {"detail": "No active run on this position", "fake_or_demo_devices": False}
    return browse_run_output_files(run_id, subpath=subpath, limit=limit, manager_factory=manager_factory)


def _parse_debug_json(raw: Any) -> Any:
    text = _string_or_none(raw)
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return _safe_grpc_detail(ValueError(text), "debug state")[:500]
    return parsed


def inspect_basecaller_runtime(
    *,
    config: MinknowHostConfig | None = None,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Introspect MinKNOW's live Dorado/basecaller server, GPU substrate, models, and post-processing jobs."""
    cfg = config or MinknowHostConfig.from_env()
    try:
        manager = (manager_factory or build_manager)(cfg)
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}

    rpc = _safe_get(manager, "rpc")
    api_port: int | None = None
    guppy_version: str | None = _string_or_none(_safe_get(manager, "guppy_version"))
    guppy_port: int | None = None
    basecalling_availability: str | None = None
    hardware: dict[str, Any] | None = None
    adaptive_recommended: bool | None = None
    configs_count: int = 0

    if rpc is not None:
        try:
            bc_api = rpc.basecaller_api()
            p = _safe_get(bc_api, "secure")
            if isinstance(p, int) and not isinstance(p, bool) and p > 0:
                api_port = p
        except Exception as exc:  # noqa: BLE001
            logger.debug("basecaller_api unavailable: %s", exc)
        try:
            g_info = rpc.get_guppy_info()
            guppy_version = _string_or_none(_safe_get(g_info, "version")) or guppy_version
            gp = _safe_get(g_info, "port")
            if isinstance(gp, int) and not isinstance(gp, bool) and gp > 0:
                guppy_port = gp
        except Exception as exc:  # noqa: BLE001
            logger.debug("get_guppy_info unavailable: %s", exc)
        try:
            desc = rpc.describe_host()
            raw_cb = _safe_get(desc, "can_basecall")
            basecalling_availability = _enum_name(desc, "can_basecall", raw_cb) or _string_or_none(raw_cb)
            hw = _safe_get(desc, "current_basecalling_hardware")
            if hw is not None:
                hardware = {
                    "is_gpu": bool(_safe_get(hw, "is_gpu", False)),
                    "gpus": [str(g) for g in (_safe_get(hw, "gpus", []) or []) if str(g).strip()][:16],
                }
        except Exception as exc:  # noqa: BLE001
            logger.debug("describe_host unavailable: %s", exc)
        try:
            feats = rpc.get_basecaller_features()
            adaptive_recommended = bool(_safe_get(feats, "is_live_basecalling_with_adaptive_sampling_recommended", False))
        except Exception as exc:  # noqa: BLE001
            logger.debug("get_basecaller_features unavailable: %s", exc)
        try:
            cfgs = rpc.find_basecall_configurations()
            configs_count = len(list(_safe_get(cfgs, "configurations", []) or []))
        except Exception as exc:  # noqa: BLE001
            logger.debug("find_basecall_configurations unavailable: %s", exc)

    server_state: Any = None
    client_states: list[Any] = []
    try:
        for pos in manager.flow_cell_positions():
            try:
                conn = pos.connect()
                debug_svc = getattr(conn, "debug", None)
                if debug_svc is None:
                    continue
                try:
                    raw_srv = _safe_get(debug_svc.get_basecaller_server_state(), "server_state")
                    server_state = _parse_debug_json(raw_srv)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("debug.get_basecaller_server_state unavailable: %s", exc)
                try:
                    raw_clients = list(_safe_get(debug_svc.get_basecall_clients_states(), "client_state", []) or [])
                    client_states = [item for item in (_parse_debug_json(c) for c in raw_clients[:16]) if item is not None]
                except Exception as exc:  # noqa: BLE001
                    logger.debug("debug.get_basecall_clients_states unavailable: %s", exc)
                break
            except Exception as exc:  # noqa: BLE001
                telemetry.log_rpc_error("debug.basecaller_state", exc)
                continue
    except Exception as exc:  # noqa: BLE001
        logger.debug("position debug lookup skipped: %s", exc)

    active_runs: list[dict[str, Any]] = []
    post_processing_protocols: list[dict[str, Any]] = []
    bc_client = None
    try:
        bc_attr = getattr(manager, "basecaller", None)
        bc_client = bc_attr() if callable(bc_attr) else bc_attr
    except Exception as exc:  # noqa: BLE001
        logger.debug("manager.basecaller unavailable: %s", exc)
    if bc_client is not None:
        bc_rpc = getattr(bc_client, "rpc", bc_client)
        try:
            info_stream = bc_rpc.get_info(_timeout=2.0)
            for msg in _first_stream_messages(info_stream, limit=32):
                for run in _safe_get(msg, "runs", []) or []:
                    rid = _string_or_none(_safe_get(run, "id"))
                    if not rid:
                        continue
                    raw_st = _safe_get(run, "state")
                    active_runs.append({
                        "id": rid,
                        "state": _enum_name(run, "state", raw_st) or _string_or_none(raw_st) or "unknown",
                        "progress": _float_or_none(_safe_get(run, "progress")),
                    })
        except Exception as exc:  # noqa: BLE001
            logger.debug("basecaller.get_info unavailable: %s", exc)
        try:
            pp_resp = bc_rpc.list_post_processing_protocols(_timeout=2.0)
            for proto in list(_safe_get(pp_resp, "protocols", []) or [])[:64]:
                pid = _string_or_none(_safe_get(proto, "identifier"))
                if pid:
                    post_processing_protocols.append({
                        "identifier": pid,
                        "name": _string_or_none(_safe_get(proto, "name")) or pid,
                    })
        except Exception as exc:  # noqa: BLE001
            logger.debug("basecaller.list_post_processing_protocols unavailable: %s", exc)

    available = bool(api_port or guppy_version or server_state is not None or configs_count > 0)
    return 200, {
        "available": available,
        "api_port": api_port,
        "guppy_port": guppy_port,
        "basecaller_version": guppy_version,
        "basecalling_availability": basecalling_availability,
        "hardware": hardware,
        "adaptive_sampling_recommended": adaptive_recommended,
        "configs_count": configs_count,
        "server_state": server_state,
        "client_states": client_states,
        "active_runs": active_runs,
        "post_processing_protocols": post_processing_protocols,
        "fake_or_demo_devices": False,
    }


def inspect_analysis_workflows(
    *,
    config: MinknowHostConfig | None = None,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Introspect MinKNOW's AnalysisWorkflowsService proxy (/workflows)."""
    cfg = config or MinknowHostConfig.from_env()
    try:
        manager = (manager_factory or build_manager)(cfg)
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}

    aw_svc = getattr(manager, "analysis_workflows", None)
    if aw_svc is None:
        try:
            for pos in manager.flow_cell_positions():
                try:
                    conn = pos.connect()
                    aw_svc = getattr(conn, "analysis_workflows", None)
                    if aw_svc is not None:
                        break
                except Exception as exc:  # noqa: BLE001
                    telemetry.log_rpc_error("analysis_workflows.connect", exc)
                    continue
        except Exception:  # noqa: BLE001
            aw_svc = None
    if aw_svc is None:
        return 200, {
            "available": False,
            "status_code": None,
            "workflows": [],
            "detail": "AnalysisWorkflowsService is not exposed by any connected MinKNOW position",
            "fake_or_demo_devices": False,
        }

    try:
        stream = aw_svc.proxy(api="/workflows", method=0, _timeout=3.0)
        messages = _first_stream_messages(stream, limit=16)
    except Exception as exc:  # noqa: BLE001
        return 200, {
            "available": False,
            "status_code": None,
            "workflows": [],
            "detail": _safe_grpc_detail(exc, "MinKNOW analysis workflows proxy unavailable"),
            "fake_or_demo_devices": False,
        }
    if not messages:
        return 200, {
            "available": False,
            "status_code": None,
            "workflows": [],
            "detail": "No response from MinKNOW analysis workflows proxy",
            "fake_or_demo_devices": False,
        }
    status_code = int(_safe_get(messages[0], "status_code", 0) or 0)
    body_text = "".join(str(_safe_get(m, "response_body", "") or "") for m in messages)
    workflows: list[dict[str, Any]] = []
    if body_text.strip():
        try:
            parsed = json.loads(body_text)
            raw_items = parsed if isinstance(parsed, list) else (parsed.get("workflows") or parsed.get("items") or [] if isinstance(parsed, dict) else [])
            for entry in raw_items[:128]:
                if not isinstance(entry, dict):
                    continue
                wf_id = _string_or_none(entry.get("id") or entry.get("workflow_id") or entry.get("name"))
                if not wf_id:
                    continue
                workflows.append({
                    "id": wf_id,
                    "name": _string_or_none(entry.get("name")) or wf_id,
                    "version": _string_or_none(entry.get("version")),
                    "description": _string_or_none(entry.get("description")),
                })
        except ValueError:
            pass
    return 200, {
        "available": 200 <= status_code < 300,
        "status_code": status_code or None,
        "workflows": workflows,
        "detail": None if 200 <= status_code < 300 else f"MinKNOW workflows proxy returned HTTP {status_code}",
        "fake_or_demo_devices": False,
    }


def get_position_calibration(
    position_name: str,
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Read ADC-to-pA calibration summary for one MinKNOW position via DeviceService.get_calibration."""
    try:
        _mgr, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    try:
        dev_info = connection.device.get_device_info()
        channel_count = int(_safe_get(dev_info, "channel_count", 512) or 512)
        cal = connection.device.get_calibration(first_channel=1, last_channel=max(1, channel_count))
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "MinKNOW calibration data unavailable"), "fake_or_demo_devices": False}
    offsets = [float(v) for v in (_safe_get(cal, "offsets", []) or []) if isinstance(v, (int, float)) and not isinstance(v, bool)]
    pa_ranges = [float(v) for v in (_safe_get(cal, "pa_ranges", []) or []) if isinstance(v, (int, float)) and not isinstance(v, bool)]
    has_cal = bool(_safe_get(cal, "has_calibration", bool(offsets or pa_ranges)))
    digitisation = int(_safe_get(cal, "digitisation", 0) or 0) or None

    def _summary(vals: list[float]) -> dict[str, float] | None:
        if not vals:
            return None
        ordered = sorted(vals)
        mid = ordered[len(ordered) // 2]
        return {"min": round(ordered[0], 3), "median": round(mid, 3), "max": round(ordered[-1], 3)}

    return 200, {
        "position": position_name,
        "has_calibration": has_cal,
        "digitisation": digitisation,
        "channel_count": len(offsets) or len(pa_ranges) or channel_count,
        "offset_summary": _summary(offsets),
        "pa_range_summary": _summary(pa_ranges),
        "fake_or_demo_devices": False,
    }


# ---------------------------------------------------------------------------
# Mid-Run Controls (Pause / Resume / Mux Scan / Stop) & External Runs
# ---------------------------------------------------------------------------


def _find_active_protocol_connection(
    minknow_run_id: str,
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[Any, str] | tuple[None, None]:
    config = MinknowHostConfig.from_env()
    manager = (manager_factory or build_manager)(config)
    for position in manager.flow_cell_positions():
        try:
            connection = position.connect()
            current = connection.protocol.get_current_protocol_run()
        except Exception as exc:  # noqa: BLE001 - idle positions report no current run
            telemetry.log_rpc_error("protocol.get_current_protocol_run", exc)
            continue
        if _string_or_none(_safe_get(current, "run_id")) == minknow_run_id:
            return connection, str(_safe_get(position, "name") or "")
    return None, None


def _is_grpc_precondition(exc: Exception) -> bool:
    code_fn = getattr(exc, "code", None)
    if callable(code_fn):
        code_val = code_fn()
        if getattr(code_val, "name", "") == "FAILED_PRECONDITION":
            return True
    return "FAILED_PRECONDITION" in str(exc).upper()


def pause_protocol(
    minknow_run_id: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Pause one active MinKNOW protocol run."""
    if payload.get("confirm_pause") is not True:
        return 400, {"detail": "confirm_pause=true is required before pausing a MinKNOW run"}
    requested = _string_or_none(minknow_run_id)
    if not requested:
        return 400, {"detail": "MinKNOW run id is required"}
    try:
        connection, _pos = _find_active_protocol_connection(requested, manager_factory=manager_factory)
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable")}
    if connection is None:
        return 409, {"detail": "That run is not currently running in MinKNOW", "minknow_run_id": requested}
    try:
        connection.protocol.pause_protocol(protocol_run_id=requested)
    except Exception as exc:  # noqa: BLE001
        if _is_grpc_precondition(exc):
            return 409, {"detail": _safe_grpc_detail(exc, "This protocol cannot be paused in its current phase")}
        return 502, {"detail": _safe_grpc_detail(exc, "MinKNOW refused pause request")}
    return 202, {"minknow_run_id": requested, "action": "pause", "accepted": True, "fake_or_demo_devices": False}


def resume_protocol(
    minknow_run_id: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Resume one paused MinKNOW protocol run."""
    if payload.get("confirm_resume") is not True:
        return 400, {"detail": "confirm_resume=true is required before resuming a MinKNOW run"}
    requested = _string_or_none(minknow_run_id)
    if not requested:
        return 400, {"detail": "MinKNOW run id is required"}
    try:
        connection, _pos = _find_active_protocol_connection(requested, manager_factory=manager_factory)
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable")}
    if connection is None:
        return 409, {"detail": "That run is not currently active in MinKNOW", "minknow_run_id": requested}
    try:
        connection.protocol.resume_protocol(protocol_run_id=requested)
    except Exception as exc:  # noqa: BLE001
        if _is_grpc_precondition(exc):
            return 409, {"detail": _safe_grpc_detail(exc, "This protocol cannot be resumed in its current phase")}
        return 502, {"detail": _safe_grpc_detail(exc, "MinKNOW refused resume request")}
    return 202, {"minknow_run_id": requested, "action": "resume", "accepted": True, "fake_or_demo_devices": False}


def trigger_mux_scan(
    minknow_run_id: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Trigger an immediate mux scan on one active MinKNOW protocol run."""
    if payload.get("confirm_mux_scan") is not True:
        return 400, {"detail": "confirm_mux_scan=true is required before triggering a mux scan"}
    requested = _string_or_none(minknow_run_id)
    if not requested:
        return 400, {"detail": "MinKNOW run id is required"}
    try:
        connection, _pos = _find_active_protocol_connection(requested, manager_factory=manager_factory)
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable")}
    if connection is None:
        return 409, {"detail": "That run is not currently running in MinKNOW", "minknow_run_id": requested}
    try:
        connection.protocol.trigger_mux_scan()
    except Exception as exc:  # noqa: BLE001
        if _is_grpc_precondition(exc):
            return 409, {"detail": _safe_grpc_detail(exc, "Mux scan cannot be triggered in the current protocol phase")}
        return 502, {"detail": _safe_grpc_detail(exc, "MinKNOW refused mux scan trigger")}
    return 202, {"minknow_run_id": requested, "action": "mux_scan", "accepted": True, "fake_or_demo_devices": False}


def stop_protocol(
    minknow_run_id: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Stop one MinKNOW protocol run, optionally specifying data_action."""
    if payload.get("confirm_stop") is not True:
        return 400, {"detail": "confirm_stop=true is required before stopping a MinKNOW run"}
    requested = _string_or_none(minknow_run_id)
    if not requested:
        return 400, {"detail": "MinKNOW run id is required"}

    raw_action = _string_or_none(payload.get("data_action"))
    stop_kwargs: dict[str, Any] = {"protocol_run_id": requested}
    if raw_action:
        key = raw_action.lower()
        if key not in _ALLOWED_DATA_ACTIONS:
            return 400, {"detail": "data_action must be 'default', 'finish_processing', or 'keep_all_data'"}
        enum_label = _ALLOWED_DATA_ACTIONS[key]
        try:
            from minknow_api import acquisition_pb2  # type: ignore[import-not-found]

            stop_kwargs["data_action_on_stop"] = getattr(acquisition_pb2.StopRequest, enum_label)
        except Exception:  # noqa: BLE001
            stop_kwargs["data_action_on_stop"] = {"default": 0, "keep_all_data": 1, "finish_processing": 2}[key]

    config = MinknowHostConfig.from_env()
    try:
        manager = (manager_factory or build_manager)(config)
        positions = list(manager.flow_cell_positions())
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable")}
    for position in positions:
        try:
            connection = position.connect()
            current = connection.protocol.get_current_protocol_run()
        except Exception as exc:  # noqa: BLE001 - idle positions report no current run
            telemetry.log_rpc_error("protocol.get_current_protocol_run", exc)
            continue
        if _string_or_none(_safe_get(current, "run_id")) != requested:
            continue
        try:
            connection.protocol.stop_protocol(**stop_kwargs)
        except Exception as exc:  # noqa: BLE001
            return 502, {"detail": _safe_grpc_detail(exc, "MinKNOW refused stop request")}
        return 202, {"minknow_run_id": requested, "accepted": True, "fake_or_demo_devices": False}
    return 409, {"detail": "That run is not currently running in MinKNOW", "minknow_run_id": requested}


def active_run_action(
    position_name: str,
    action: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute pause, resume, mux-scan, or stop against whatever run is active on a position."""
    normalized_action = str(action or "").strip().lower()
    if normalized_action not in {"pause", "resume", "mux-scan", "stop"}:
        return 400, {"detail": f"Unsupported active-run action: {action}", "fake_or_demo_devices": False}
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    try:
        current = connection.protocol.get_current_protocol_run()
    except Exception:  # noqa: BLE001
        current = None
    run_id = _string_or_none(_safe_get(current, "run_id"))
    if not run_id:
        return 409, {"detail": "No protocol is currently running on this position", "fake_or_demo_devices": False}
    if normalized_action == "pause":
        return pause_protocol(run_id, payload, manager_factory=manager_factory)
    if normalized_action == "resume":
        return resume_protocol(run_id, payload, manager_factory=manager_factory)
    if normalized_action == "mux-scan":
        return trigger_mux_scan(run_id, payload, manager_factory=manager_factory)
    return stop_protocol(run_id, payload, manager_factory=manager_factory)


def active_run_live_stats(
    position_name: str,
    *,
    include_channels: bool = False,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> dict[str, Any]:
    """Return live stats for whatever protocol run is currently active on a position."""
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
        current = connection.protocol.get_current_protocol_run()
    except Exception as exc:  # noqa: BLE001
        telemetry.log_rpc_error("protocol.get_current_protocol_run", exc)
        return {"position": position_name, "available": False, "fake_or_demo_devices": False}
    run_id = _string_or_none(_safe_get(current, "run_id"))
    if not run_id:
        return {"position": position_name, "available": False, "fake_or_demo_devices": False}
    return run_live_stats(run_id, include_channels=include_channels, manager_factory=manager_factory)


def list_position_runs(
    position_name: str,
    *,
    count: int = 25,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """List recent MinKNOW protocol runs on one position with safe metadata (for external run adoption)."""
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}

    run_ids: list[str] = []
    try:
        from minknow_api import protocol_pb2  # type: ignore[import-not-found]

        resp = connection.protocol.list_protocol_runs(filter_info=protocol_pb2.FilteringInfo(count=count))
        run_ids = [str(r) for r in (_safe_get(resp, "run_ids", []) or []) if str(r).strip()]
    except Exception:  # noqa: BLE001
        try:
            resp = connection.protocol.list_protocol_runs()
            raw_ids = [str(r) for r in (_safe_get(resp, "run_ids", []) or []) if str(r).strip()]
            run_ids = list(reversed(raw_ids[-count:]))
        except Exception:  # noqa: BLE001
            run_ids = []

    runs_out: list[dict[str, Any]] = []
    for rid in run_ids[:count]:
        try:
            info = connection.protocol.get_run_info(run_id=rid)
        except Exception as exc:  # noqa: BLE001
            telemetry.log_rpc_error("protocol.get_run_info", exc)
            continue
        user_info = _safe_get(info, "user_info")
        fc = _safe_get(info, "flow_cell")
        raw_state = _safe_get(info, "state")
        raw_phase = _safe_get(info, "phase")
        state_str = _enum_name(info, "state", raw_state) or _string_or_none(raw_state) or "UNKNOWN"
        phase_str = _enum_name(info, "phase", raw_phase) or _string_or_none(raw_phase)
        runs_out.append({
            "minknow_run_id": rid,
            "protocol_id": _string_or_none(_safe_get(info, "protocol_id")),
            "purpose": _extract_protocol_purpose(info),
            "state": state_str,
            "status": _protocol_status_from_info(info),
            "phase": phase_str,
            "sample_id": _extract_wrapper_string(user_info, "sample_id") if user_info is not None else None,
            "experiment_group": _extract_wrapper_string(user_info, "protocol_group_id") if user_info is not None else None,
            "started_at": telemetry.timestamp_seconds(_safe_get(info, "start_time")),
            "ended_at": telemetry.timestamp_seconds(_safe_get(info, "end_time")),
            "flow_cell_id": (
                _string_or_none(_safe_get(fc, "user_specified_flow_cell_id"))
                or _string_or_none(_safe_get(fc, "flow_cell_id"))
            ) if fc is not None else None,
            "product_code": (
                _string_or_none(_safe_get(fc, "user_specified_product_code"))
                or _string_or_none(_safe_get(fc, "product_code"))
            ) if fc is not None else None,
            "pqc_result": _normalize_pqc_result(info),
            "hardware_check_result": _normalize_hw_check_result(info),
        })
    return 200, {
        "position": position_name,
        "runs": runs_out,
        "fake_or_demo_devices": False,
    }


# ---------------------------------------------------------------------------
# Live Run-Until Criteria Read / Write & Official Run Reports & Notifications
# ---------------------------------------------------------------------------


def _resolve_target_acquisition_id(connection: Any, info: Any) -> str | None:
    """Resolve the active acquisition run_id when the protocol is running, else fall back to the latest recorded one."""
    acqs = [str(item) for item in (_safe_get(info, "acquisition_run_ids", []) or []) if str(item).strip()]
    protocol_status = _protocol_status_from_info(info)
    if protocol_status in {"running", "paused", "starting"}:
        acq_svc = _safe_get(connection, "acquisition")
        current_fn = getattr(acq_svc, "get_current_acquisition_run", None) if acq_svc is not None else None
        if callable(current_fn):
            try:
                cur = current_fn()
                cur_id = _string_or_none(_safe_get(cur, "run_id"))
                if cur_id:
                    return cur_id
            except Exception as exc:  # noqa: BLE001
                telemetry.log_rpc_error("acquisition.get_current_acquisition_run", exc)
    return acqs[-1] if acqs else None


def get_run_until(
    minknow_run_id: str,
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    requested = _string_or_none(minknow_run_id)
    if not requested:
        return 400, {"detail": "MinKNOW run id is required", "fake_or_demo_devices": False}
    try:
        found = _find_run_connection(requested, manager_factory=manager_factory)
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    if found is None:
        return 404, {"detail": f"MinKNOW run {requested} was not found", "fake_or_demo_devices": False}
    _manager, pos_name, connection, info = found
    acq_id = _resolve_target_acquisition_id(connection, info)
    if not acq_id:
        return 200, {
            "minknow_run_id": requested,
            "position": pos_name,
            "acquisition_id": None,
            "stop_criteria": {},
            "pause_criteria": {},
            "progress": {},
            "eta_seconds": None,
            "fake_or_demo_devices": False,
        }
    try:
        acq_info = connection.acquisition.get_acquisition_info(run_id=acq_id)
    except Exception:  # noqa: BLE001
        acq_info = None
    state = telemetry.read_run_until_state(connection, acq_id, acq_info) or {
        "stop_criteria": {},
        "pause_criteria": {},
        "progress": {},
        "eta_seconds": None,
    }
    return 200, {
        "minknow_run_id": requested,
        "position": pos_name,
        "acquisition_id": acq_id,
        **state,
        "fake_or_demo_devices": False,
    }


def update_run_until(
    minknow_run_id: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    requested = _string_or_none(minknow_run_id)
    if not requested:
        return 400, {"detail": "MinKNOW run id is required", "fake_or_demo_devices": False}
    try:
        found = _find_run_connection(requested, manager_factory=manager_factory)
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    if found is None:
        return 404, {"detail": f"MinKNOW run {requested} was not found", "fake_or_demo_devices": False}
    _manager, pos_name, connection, info = found
    acq_id = _resolve_target_acquisition_id(connection, info)
    if not acq_id:
        return 409, {"detail": "No active acquisition yet for this run", "fake_or_demo_devices": False}
    try:
        updated = telemetry.write_run_until_criteria(connection, acq_id, payload)
    except ValueError as exc:
        return 400, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        err_text = str(exc).lower()
        is_transition_conflict = (
            "failed_precondition" in err_text
            or "finished acquisition" in err_text
            or "not running" in err_text
        )
        if is_transition_conflict:
            # Retry once in case MinKNOW just switched from initial mux scan to main sequencing acquisition.
            try:
                refreshed_info = connection.protocol.get_run_info(run_id=requested)
                refreshed_acq_id = _resolve_target_acquisition_id(connection, refreshed_info)
                if refreshed_acq_id and refreshed_acq_id != acq_id:
                    updated = telemetry.write_run_until_criteria(connection, refreshed_acq_id, payload)
                    return 200, {"minknow_run_id": requested, "position": pos_name, **updated}
            except ValueError as retry_val_exc:
                return 400, {"detail": str(retry_val_exc), "fake_or_demo_devices": False}
            except Exception as retry_exc:  # noqa: BLE001
                telemetry.log_rpc_error("run_until.write_retry", retry_exc)
            return 409, {
                "detail": "Run-Until criteria cannot be updated while the acquisition is transitioning or finished; retry once sequencing is active.",
                "fake_or_demo_devices": False,
            }
        return 502, {"detail": _safe_grpc_detail(exc, "MinKNOW refused run-until update"), "fake_or_demo_devices": False}
    return 200, {"minknow_run_id": requested, "position": pos_name, **updated}


def active_run_get_run_until(
    position_name: str,
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
        current = connection.protocol.get_current_protocol_run()
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 409, {"detail": _safe_grpc_detail(exc, f"No active run on {position_name}"), "fake_or_demo_devices": False}
    run_id = _string_or_none(_safe_get(current, "run_id"))
    if not run_id:
        return 409, {"detail": "No protocol is currently running on this position", "fake_or_demo_devices": False}
    return get_run_until(run_id, manager_factory=manager_factory)


def active_run_update_run_until(
    position_name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
        current = connection.protocol.get_current_protocol_run()
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 409, {"detail": _safe_grpc_detail(exc, f"No active run on {position_name}"), "fake_or_demo_devices": False}
    run_id = _string_or_none(_safe_get(current, "run_id"))
    if not run_id:
        return 409, {"detail": "No protocol is currently running on this position", "fake_or_demo_devices": False}
    return update_run_until(run_id, payload, manager_factory=manager_factory)


def generate_run_report(
    minknow_run_id: str,
    *,
    report_format: str = "html",
    position: str | None = None,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Generate MinKNOW's official HTML or JSON run report for any protocol run."""
    requested = _string_or_none(minknow_run_id)
    if not requested:
        return 400, {"detail": "MinKNOW run id is required", "fake_or_demo_devices": False}
    fmt = str(report_format or "html").strip().lower()
    if fmt not in {"html", "json"}:
        return 400, {"detail": "format must be 'html' or 'json'", "fake_or_demo_devices": False}
    requested_position = _string_or_none(position)
    try:
        found = _find_run_connection(
            requested,
            position=requested_position,
            manager_factory=manager_factory,
        )
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    if found is None:
        return 404, {"detail": f"MinKNOW run {requested} was not found", "fake_or_demo_devices": False}
    _manager, pos_name, connection, _info = found
    try:
        report = telemetry.generate_run_report(connection, requested, report_format=fmt)
    except ValueError as exc:
        return 400, {"detail": _safe_grpc_detail(exc, "Invalid report request"), "fake_or_demo_devices": False}
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "Failed to generate run report"), "fake_or_demo_devices": False}
    return 200, {**report, "position": pos_name}


def list_notifications(
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> dict[str, Any]:
    config = MinknowHostConfig.from_env()
    try:
        manager = (manager_factory or build_manager)(config)
        return telemetry.list_notifications(manager)
    except Exception as exc:  # noqa: BLE001
        telemetry.log_rpc_error("notifications.list_notifications", exc)
        return {"notifications": [], "fake_or_demo_devices": False}


def mark_notifications_read(
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    raw_ids = payload.get("ids")
    if not isinstance(raw_ids, list):
        return 400, {"detail": "ids must be a list of notification IDs", "fake_or_demo_devices": False}
    config = MinknowHostConfig.from_env()
    try:
        manager = (manager_factory or build_manager)(config)
        result = telemetry.mark_notifications_read(manager, [str(i) for i in raw_ids])
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "Failed to mark notifications read"), "fake_or_demo_devices": False}
    return 200, result


def get_position_output_directories(
    position_name: str,
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Return current MinKNOW output/reads/log directories for one position."""
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    try:
        raw_dirs = connection.instance.get_output_directories()
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "Failed to read MinKNOW output directories"), "fake_or_demo_devices": False}
    return 200, {
        "position": position_name,
        "output_directories": normalize_output_directories(raw_dirs),
        "fake_or_demo_devices": False,
    }


def set_position_reads_directory(
    position_name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Set MinKNOW reads output directory after verifying confinement to allowed roots."""
    raw_path = payload.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return 400, {"detail": "path must be a non-empty absolute directory path", "fake_or_demo_devices": False}
    try:
        resolved = _resolve_allowed_reads_path(raw_path)
    except PermissionError as exc:
        return 400, {"detail": str(exc), "fake_or_demo_devices": False}
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    try:
        connection.instance.set_reads_directory(path=str(resolved))
    except Exception as exc:  # noqa: BLE001
        err_text = str(exc).lower()
        status = 409 if "failed_precondition" in err_text else 502
        return status, {"detail": _safe_grpc_detail(exc, "MinKNOW refused reads directory update"), "fake_or_demo_devices": False}
    try:
        dirs = normalize_output_directories(connection.instance.get_output_directories())
    except Exception:  # noqa: BLE001
        dirs = {"reads": str(resolved)}
    return 200, {
        "position": position_name,
        "reads_directory": str(resolved),
        "output_directories": dirs,
        "fake_or_demo_devices": False,
    }


def clear_protocol_history(
    position_name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Clear MinKNOW protocol history data for specific run IDs or all non-active runs."""
    raw_clear_all = payload.get("clear_all", False)
    if not isinstance(raw_clear_all, bool):
        return 400, {"detail": "clear_all must be a boolean", "fake_or_demo_devices": False}
    raw_ids = payload.get("protocol_ids")
    if raw_ids is not None and not isinstance(raw_ids, list):
        return 400, {"detail": "protocol_ids must be a list of strings", "fake_or_demo_devices": False}
    explicit_ids: list[str] = []
    if not raw_clear_all:
        for item in raw_ids or []:
            if not isinstance(item, str):
                return 400, {"detail": "protocol_ids must contain only strings", "fake_or_demo_devices": False}
            cleaned = item.strip()
            if not cleaned or not _SAFE_PROTOCOL_RUN_ID_RE.fullmatch(cleaned):
                return 400, {"detail": "Invalid protocol run ID in protocol_ids", "fake_or_demo_devices": False}
            if cleaned not in explicit_ids:
                explicit_ids.append(cleaned)
        if not explicit_ids:
            return 400, {"detail": "Provide non-empty protocol_ids or set clear_all=true", "fake_or_demo_devices": False}
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    if raw_clear_all:
        active_run_id: str | None = None
        try:
            current = connection.protocol.get_current_protocol_run()
            cur_id = _string_or_none(_safe_get(current, "run_id"))
            if cur_id:
                cur_status = _protocol_status_from_info(current)
                if cur_status not in {"completed", "stopped", "failed", "errored"}:
                    active_run_id = cur_id
        except Exception:  # noqa: BLE001
            active_run_id = None
        try:
            listed = connection.protocol.list_protocol_runs()
        except Exception as exc:  # noqa: BLE001
            return 502, {"detail": _safe_grpc_detail(exc, "Failed to list MinKNOW protocol runs"), "fake_or_demo_devices": False}
        ids: list[str] = []
        for rid in _message_repeated(listed, "run_ids"):
            cleaned = _string_or_none(rid)
            if cleaned and cleaned != active_run_id and cleaned not in ids:
                ids.append(cleaned)
        if not ids:
            for run in _message_repeated(listed, "protocol_runs"):
                cleaned = _string_or_none(_safe_get(run, "run_id"))
                if cleaned and cleaned != active_run_id and cleaned not in ids:
                    ids.append(cleaned)
        if not ids:
            return 400, {"detail": "No completed protocol history runs available to clear", "fake_or_demo_devices": False}
    else:
        ids = explicit_ids
    try:
        connection.protocol.clear_protocol_history_data(protocol_ids=ids)
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "MinKNOW refused clearing protocol history"), "fake_or_demo_devices": False}
    with _POLL_CACHE_LOCK:
        for key in [k for k in _PQC_CACHE if k[0] == position_name]:
            _PQC_CACHE.pop(key, None)
    return 200, {
        "position": position_name,
        "cleared_protocol_ids": ids,
        "cleared_count": len(ids),
        "fake_or_demo_devices": False,
    }


def send_position_log_note(
    position_name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Send an operator user log note to MinKNOW's log stream."""
    raw_message = payload.get("message")
    if not isinstance(raw_message, str) or not raw_message.strip():
        return 400, {"detail": "message must be a non-empty string", "fake_or_demo_devices": False}
    message = raw_message.strip()
    if len(message) > 2000:
        return 400, {"detail": "message must be at most 2000 characters", "fake_or_demo_devices": False}
    raw_severity = payload.get("severity", "info")
    if not isinstance(raw_severity, str):
        return 400, {"detail": "severity must be 'info', 'warning', or 'error'", "fake_or_demo_devices": False}
    severity = raw_severity.strip().lower()
    if severity == "trace" or severity not in {"info", "warning", "error"}:
        return 400, {"detail": "severity must be 'info', 'warning', or 'error' (trace is not allowed)", "fake_or_demo_devices": False}
    raw_identifier = payload.get("identifier")
    if raw_identifier is None:
        identifier = "bms.operator_note"
    else:
        if not isinstance(raw_identifier, str):
            return 400, {"detail": "identifier must be a string", "fake_or_demo_devices": False}
        identifier = raw_identifier.strip()
        if not identifier or not _SAFE_LOG_IDENTIFIER_RE.fullmatch(identifier):
            return 400, {"detail": "Invalid log identifier", "fake_or_demo_devices": False}
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    try:
        from minknow_api import log_pb2  # type: ignore[import-not-found]

        sev_map = {
            "info": log_pb2.MESSAGE_SEVERITY_INFO,
            "warning": log_pb2.MESSAGE_SEVERITY_WARNING,
            "error": log_pb2.MESSAGE_SEVERITY_ERROR,
        }
        sev_enum = sev_map[severity]
    except Exception:  # noqa: BLE001
        sev_enum = {"info": 1, "warning": 2, "error": 3}[severity]
    try:
        connection.log.send_user_message(
            severity=sev_enum,
            identifier=identifier,
            user_message=message,
        )
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "MinKNOW refused user log message"), "fake_or_demo_devices": False}
    return 200, {
        "position": position_name,
        "sent": True,
        "severity": severity,
        "identifier": identifier,
        "fake_or_demo_devices": False,
    }


def dump_position_state(
    position_name: str,
    payload: dict[str, Any] | None = None,
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Trigger a MinKNOW device-state diagnostic dump into the control-server log."""
    del payload
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    try:
        connection.device.dump_state()
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "MinKNOW refused device state dump"), "fake_or_demo_devices": False}
    return 200, {
        "position": position_name,
        "dumped": True,
        "detail": "Device state diagnostic dump triggered in MinKNOW log.",
        "fake_or_demo_devices": False,
    }


def set_position_bias_voltage(
    position_name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Set manual bias voltage (-300.0..300.0 mV) on one position."""
    raw_bv = payload.get("bias_voltage")
    if isinstance(raw_bv, bool) or not isinstance(raw_bv, (int, float)):
        return 400, {"detail": "bias_voltage must be a number between -300 and 300 mV", "fake_or_demo_devices": False}
    bv = float(raw_bv)
    if not math.isfinite(bv) or not -300.0 <= bv <= 300.0:
        return 400, {"detail": "bias_voltage must be between -300 and 300 mV", "fake_or_demo_devices": False}
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    try:
        connection.device.set_bias_voltage(bias_voltage=bv)
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "MinKNOW refused bias voltage update"), "fake_or_demo_devices": False}
    observed = bv
    try:
        got = _float_or_none(_safe_get(connection.device.get_bias_voltage(), "bias_voltage"))
        if got is not None:
            observed = got
    except Exception as exc:  # noqa: BLE001
        telemetry.log_rpc_error("device.get_bias_voltage", exc)
    return 200, {
        "position": position_name,
        "bias_voltage": observed,
        "fake_or_demo_devices": False,
    }


def set_position_sample_rate(
    position_name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Set device sample rate (1000..20000 Hz) on one position."""
    raw_sr = payload.get("sample_rate")
    if isinstance(raw_sr, bool) or not isinstance(raw_sr, int):
        return 400, {"detail": "sample_rate must be an integer between 1000 and 20000 Hz", "fake_or_demo_devices": False}
    if not 1000 <= raw_sr <= 20000:
        return 400, {"detail": "sample_rate must be between 1000 and 20000 Hz", "fake_or_demo_devices": False}
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    try:
        resp = connection.device.set_sample_rate(sample_rate=raw_sr)
    except Exception as exc:  # noqa: BLE001
        err_text = str(exc).lower()
        status = 409 if "failed_precondition" in err_text else 502
        return status, {"detail": _safe_grpc_detail(exc, "MinKNOW refused sample rate update"), "fake_or_demo_devices": False}
    real_sr = _safe_get(resp, "real_sample_rate")
    effective = int(real_sr) if isinstance(real_sr, (int, float)) and not isinstance(real_sr, bool) and int(real_sr) > 0 else raw_sr
    return 200, {
        "position": position_name,
        "sample_rate": raw_sr,
        "real_sample_rate": effective,
        "fake_or_demo_devices": False,
    }


def reset_position_device_settings(
    position_name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Reset all MinKNOW device settings on one position to boot defaults."""
    if payload.get("confirm") is not True:
        return 400, {"detail": "confirm=true is required before resetting device settings", "fake_or_demo_devices": False}
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    try:
        connection.device.reset_device_settings()
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "MinKNOW refused resetting device settings"), "fake_or_demo_devices": False}
    return 200, {
        "position": position_name,
        "reset": True,
        "detail": "MinKNOW device settings reset to defaults.",
        "fake_or_demo_devices": False,
    }


def get_position_analysis_state(
    position_name: str,
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Read high-level analysis & basecalling enabled summary for one position."""
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    try:
        summary = connection.analysis_configuration.get_summary()
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "Failed to read MinKNOW analysis state"), "fake_or_demo_devices": False}
    return 200, {
        "position": position_name,
        "analysis_enabled": bool(_safe_get(summary, "analysis_enabled", False)),
        "basecalling_enabled": bool(_safe_get(summary, "basecalling_enabled", False)),
        "fake_or_demo_devices": False,
    }


def set_position_analysis_state(
    position_name: str,
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Enable or disable MinKNOW analysis pipeline on one position."""
    enable = payload.get("enable")
    if not isinstance(enable, bool):
        return 400, {"detail": "enable must be a boolean", "fake_or_demo_devices": False}
    try:
        _manager, connection = _connect_position(position_name, manager_factory=manager_factory)
    except LookupError as exc:
        return 404, {"detail": str(exc), "fake_or_demo_devices": False}
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    try:
        connection.analysis_configuration.set_analysis_enabled_state(enable=enable)
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "MinKNOW refused analysis state update"), "fake_or_demo_devices": False}
    analysis_enabled = enable
    basecalling_enabled: bool | None = None
    try:
        summary = connection.analysis_configuration.get_summary()
        analysis_enabled = bool(_safe_get(summary, "analysis_enabled", enable))
        basecalling_enabled = bool(_safe_get(summary, "basecalling_enabled", False))
    except Exception as exc:  # noqa: BLE001
        telemetry.log_rpc_error("analysis_configuration.get_summary", exc)
    return 200, {
        "position": position_name,
        "analysis_enabled": analysis_enabled,
        "basecalling_enabled": basecalling_enabled,
        "fake_or_demo_devices": False,
    }


def restart_device_admin_service(
    payload: dict[str, Any],
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Forcibly halt and restart MinKNOW device administration services (e.g. Mooneye)."""
    if payload.get("confirm") is not True:
        return 400, {"detail": "confirm=true is required before restarting the device admin service", "fake_or_demo_devices": False}
    config = MinknowHostConfig.from_env()
    try:
        manager = (manager_factory or build_manager)(config)
    except Exception as exc:  # noqa: BLE001
        return 503, {"detail": _safe_grpc_detail(exc, "MinKNOW is unreachable"), "fake_or_demo_devices": False}
    try:
        if hasattr(manager, "restart_device_admin_service"):
            manager.restart_device_admin_service()
        else:
            manager.rpc.restart_device_admin_service()
    except Exception as exc:  # noqa: BLE001
        return 502, {"detail": _safe_grpc_detail(exc, "Failed to restart MinKNOW device admin service"), "fake_or_demo_devices": False}
    return 202, {
        "action": "restart_device_admin",
        "accepted": True,
        "detail": "MinKNOW device administration service restart requested.",
        "fake_or_demo_devices": False,
    }


# ---------------------------------------------------------------------------
# Output File Discovery & Host Discovery Status
# ---------------------------------------------------------------------------


_MINKNOW_RUN_FOLDER_RE = re.compile(r"^\d{8}_\d{4}_[^/]+_([0-9A-Za-z]{8})$")


def _run_folder_matches(part: str, minknow_run_id: str) -> bool:
    """Match MinKNOW's run folder to the bound protocol run identity.

    MinKNOW names run folders ``{date}_{time}_{device}_{flow_cell}_{short_id}``
    where ``short_id`` is the first eight characters of the protocol run ID;
    the full ID is never a path component under the default layout.
    """
    if part == minknow_run_id:
        return True
    match = _MINKNOW_RUN_FOLDER_RE.fullmatch(part)
    return bool(match) and len(minknow_run_id) >= 8 and match.group(1).lower() == minknow_run_id[:8].lower()


_MAX_FALLBACK_SCAN_DEPTH = 4


def _discover_run_outputs(
    output_directories: dict[str, Any],
    minknow_run_id: str,
    *,
    exact_run_root: bool = False,
) -> dict[str, list[str]]:
    """Discover bounded regular outputs below MinKNOW-issued roots without links.

    When ``exact_run_root=True`` (the root came directly from MinKNOW's
    ``protocol.get_run_info().output_path``), every regular output under that
    root belongs to the run — including barcode alias subfolders >= 20 chars.
    Otherwise, fallback discovery prunes non-matching run folders and caps
    unmatched search depth so it never crawls an unrelated archive tree.
    """
    result: dict[str, list[str]] = {"fastq": [], "pod5": [], "bam": []}
    roots: list[Path] = []
    for key in ("output", "reads"):
        raw = str(output_directories.get(key) or "").strip()
        if raw and os.path.isabs(raw):
            root = Path(os.path.abspath(raw))
            if root not in roots:
                roots.append(root)
    discovered = 0
    for root in roots:
        try:
            for directory, directory_names, file_names, directory_fd in os.fwalk(root, topdown=True, follow_symlinks=False):
                rel_parts = Path(directory).relative_to(root).parts
                matched_ancestor = exact_run_root or any(
                    _run_folder_matches(part, minknow_run_id) for part in rel_parts
                )
                next_dirs: list[str] = []
                for dname in sorted(directory_names):
                    if dname.startswith("."):
                        continue
                    if not exact_run_root and not rel_parts and dname in _INTERNAL_MINKNOW_SUBDIRS:
                        continue
                    try:
                        d_st = os.stat(dname, dir_fd=directory_fd, follow_symlinks=False)
                    except OSError:
                        continue
                    if not stat.S_ISDIR(d_st.st_mode):
                        continue
                    if not matched_ancestor:
                        if _MINKNOW_RUN_FOLDER_RE.fullmatch(dname) and not _run_folder_matches(dname, minknow_run_id):
                            continue
                        if len(rel_parts) >= _MAX_FALLBACK_SCAN_DEPTH and not _run_folder_matches(dname, minknow_run_id):
                            continue
                    next_dirs.append(dname)
                directory_names[:] = next_dirs
                for name in sorted(file_names):
                    if discovered >= MAX_DISCOVERED_OUTPUT_FILES:
                        return result
                    lowered = name.lower()
                    kind = (
                        "pod5" if lowered.endswith(".pod5") else
                        "bam" if lowered.endswith(".bam") else
                        "fastq" if lowered.endswith((".fastq", ".fastq.gz", ".fq", ".fq.gz")) else
                        None
                    )
                    if kind is None:
                        continue
                    try:
                        f_st = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                    except OSError:
                        continue
                    if not stat.S_ISREG(f_st.st_mode):
                        continue
                    if not matched_ancestor:
                        run_like_parts = [part for part in rel_parts if _MINKNOW_RUN_FOLDER_RE.fullmatch(part)]
                        if run_like_parts:
                            continue
                    candidate = str(Path(directory) / name)
                    result[kind].append(candidate)
                    discovered += 1
        except OSError:
            continue
    return result


def discover_status(
    *,
    config: MinknowHostConfig | None = None,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
    include_history: bool = True,
) -> dict[str, Any]:
    config = config or MinknowHostConfig.from_env()
    use_cache = manager_factory is None
    manager_factory = manager_factory or build_manager
    minknow = {"host": config.host, "manager_port": config.port}
    try:
        manager = manager_factory(config)
        positions_list = list(manager.flow_cell_positions())
        cache_key = (config.host, config.port)
        hw_by_pos: dict[str, dict[str, Any]] | None = None
        if include_history:
            if use_cache:
                now_mono = time.monotonic()
                with _HARDWARE_CHECK_CACHE_LOCK:
                    cached = _HARDWARE_CHECK_CACHE.get(cache_key)
                    if cached is not None and (now_mono - cached[0]) < _HARDWARE_CHECK_CACHE_TTL_SECONDS:
                        hw_by_pos = dict(cached[1])
            if hw_by_pos is None:
                hw_by_pos = _latest_hardware_checks_by_position(manager)
                if use_cache:
                    with _HARDWARE_CHECK_CACHE_LOCK:
                        _HARDWARE_CHECK_CACHE[cache_key] = (time.monotonic(), dict(hw_by_pos))
        else:
            hw_by_pos = {}

        def _norm_one(pos: Any) -> dict[str, Any]:
            return normalize_position(
                pos,
                last_hardware_check=hw_by_pos.get(_string_or_none(_safe_get(pos, "name")) or ""),
                include_history=include_history,
                use_cache=use_cache,
            )

        if len(positions_list) > 1:
            with ThreadPoolExecutor(max_workers=min(8, len(positions_list))) as pool:
                live_devices = list(pool.map(_norm_one, positions_list))
        else:
            live_devices = [_norm_one(pos) for pos in positions_list]
        live_devices.sort(key=_device_sort_key)
        first_output_dirs = next(
            (device.get("output_directories") for device in live_devices if device.get("output_directories")),
            {},
        )
        host_info: dict[str, Any] | None = None
        if use_cache:
            now_mono = time.monotonic()
            with _POLL_CACHE_LOCK:
                cached_hi = _HOST_INFO_CACHE.get(cache_key)
                if cached_hi is not None and (now_mono - cached_hi[0]) < _HOST_INFO_CACHE_TTL_SECONDS:
                    host_info = dict(cached_hi[1]) if cached_hi[1] is not None else None
        status_warnings: list[str] = []
        if host_info is None:
            host_info = _collect_host_info(manager, warnings=status_warnings)
            if use_cache:
                with _POLL_CACHE_LOCK:
                    _HOST_INFO_CACHE[cache_key] = (
                        time.monotonic(),
                        dict(host_info) if host_info is not None else None,
                    )
        disk_space = _collect_disk_space(manager, warnings=status_warnings)
        status_out: dict[str, Any] = {
            "implementation_status": MINKNOW_STATUS_CONFIGURED,
            "minknow": {**minknow, "output_directories": first_output_dirs},
            "host_info": host_info,
            "disk_space": disk_space,
            "live_devices": live_devices,
            "fake_or_demo_devices": False,
            "message": "MinKNOW API reachable from BMS host-agent; live_devices reflects manager.flow_cell_positions().",
        }
        if status_warnings:
            status_out["warnings"] = status_warnings
        return status_out
    except ModuleNotFoundError as exc:
        if exc.name and exc.name.startswith("minknow_api"):
            return {
                "implementation_status": MINKNOW_STATUS_CLIENT_MISSING,
                "minknow": minknow,
                "host_info": None,
                "disk_space": None,
                "live_devices": [],
                "fake_or_demo_devices": False,
                "message": "minknow_api is not installed in the BMS host-agent Python environment.",
            }
        raise
    except PermissionError as exc:
        return {
            "implementation_status": MINKNOW_STATUS_AUTH_ERROR,
            "minknow": minknow,
            "host_info": None,
            "disk_space": None,
            "live_devices": [],
            "fake_or_demo_devices": False,
            "message": _safe_grpc_detail(exc, "MinKNOW authentication failed"),
        }
    except Exception as exc:  # noqa: BLE001 - MinKNOW/grpc connection failures vary by version
        return {
            "implementation_status": MINKNOW_STATUS_UNREACHABLE,
            "minknow": minknow,
            "host_info": None,
            "disk_space": None,
            "live_devices": [],
            "fake_or_demo_devices": False,
            "message": _safe_grpc_detail(exc, "MinKNOW is unreachable"),
        }


# ---------------------------------------------------------------------------
# Protocol State Mapping & Live Telemetry
# ---------------------------------------------------------------------------


_PROTOCOL_STATE_MAP = {
    "protocol_running": "active",
    "protocol_waiting_for_temperature": "active",
    "protocol_waiting_for_acquisition": "active",
    "protocol_waiting_for_resource": "active",
    "protocol_paused": "paused",
    "protocol_completed": "completed",
    "protocol_finished_unable_to_send_telemetry": "completed",
    "protocol_stopped_by_user": "stopped",
}

_PAUSED_PHASES = frozenset({
    "phase_paused",
    "phase_pausing",
    "phase_bad_temperature_automatic_pause",
    "phase_flowcell_disconnect_automatic_pause",
    "phase_flowcell_mismatch_automatic_pause",
    "phase_device_error_automatic_pause",
    "phase_low_disk_space_automatic_pause",
})


def _protocol_state_to_status(raw: str) -> str:
    state = raw.strip().lower()
    if state in _PROTOCOL_STATE_MAP:
        return _PROTOCOL_STATE_MAP[state]
    if state in _PAUSED_PHASES:
        return "paused"
    if state.startswith("protocol_finished_with_"):
        return "failed"
    return _LEGACY_STATES.get(state, "unknown")


def _call_discover_status(
    *,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
    include_history: bool = False,
) -> dict[str, Any]:
    """Invoke discover_status with include_history, falling back if monkeypatched in tests."""
    if manager_factory is not None:
        try:
            return discover_status(manager_factory=manager_factory, include_history=include_history)
        except TypeError:
            return discover_status(manager_factory=manager_factory)
    try:
        return discover_status(include_history=include_history)
    except TypeError:
        return discover_status()


def _protocol_status_from_info(info: Any) -> str:
    raw_state = _safe_get(info, "state")
    state_label = _enum_name(info, "state", raw_state) or _string_or_none(raw_state) or ""
    status = _protocol_state_to_status(state_label)
    if status == "active":
        phase_label = (_extract_protocol_phase(info) or "").strip().lower()
        if phase_label in _PAUSED_PHASES:
            return "paused"
    return status


_LEGACY_STATES = {
    "active": "active",
    "running": "active",
    "paused": "paused",
    "protocol_state_paused": "paused",
    "protocol_state_running": "active",
    "acquisition_running": "active",
    "acquisition_state_running": "active",
    "complete": "completed",
    "completed": "completed",
    "finished": "completed",
    "protocol_finished": "completed",
    "protocol_state_finished": "completed",
    "protocol_state_completed": "completed",
    "acquisition_finished": "completed",
    "acquisition_completed": "completed",
    "acquisition_state_finished": "completed",
    "acquisition_state_completed": "completed",
    "failed": "failed",
    "failure": "failed",
    "error": "failed",
    "protocol_error": "failed",
    "protocol_state_error": "failed",
    "acquisition_error": "failed",
    "acquisition_state_error": "failed",
    "stop": "stopped",
    "stopped": "stopped",
    "cancelled": "stopped",
    "canceled": "stopped",
    "aborted": "stopped",
    "protocol_stopped": "stopped",
    "protocol_state_stopped": "stopped",
    "acquisition_stopped": "stopped",
    "acquisition_state_stopped": "stopped",
}


def _run_info(position_name: str, minknow_run_id: str) -> dict[str, Any] | None:
    """Read MinKNOW's own record of one protocol run, or None if this position lacks it."""
    try:
        _manager, connection = _connect_position(position_name)
        info = connection.protocol.get_run_info(run_id=minknow_run_id)
    except Exception as exc:  # noqa: BLE001 - unknown run ids and offline positions both raise
        telemetry.log_rpc_error("protocol.get_run_info", exc)
        return None
    if _string_or_none(_safe_get(info, "run_id")) != minknow_run_id:
        return None
    raw_state = _safe_get(info, "state")
    acquisitions = [str(item) for item in (_safe_get(info, "acquisition_run_ids", []) or [])]
    return {
        "state": _enum_name(info, "state", raw_state) or _string_or_none(raw_state) or "",
        "phase": _extract_protocol_phase(info) or "",
        "status": _protocol_status_from_info(info),
        "output_path": _string_or_none(_safe_get(info, "output_path")),
        "acquisition_id": acquisitions[-1] if acquisitions else None,
    }


_YIELD_FIELDS = (
    "read_count", "basecalled_pass_read_count", "basecalled_fail_read_count",
    "basecalled_pass_bases", "basecalled_fail_bases", "estimated_selected_bases",
)
_SEQUENCING_STATES = frozenset({"strand", "adapter"})
_OPEN_PORE_STATES = frozenset({"pore"})


def _yield_counts(summary: Any) -> dict[str, int]:
    return {field: int(_safe_get(summary, field, 0) or 0) for field in _YIELD_FIELDS}


def _stream_deadline(error: Exception) -> bool:
    return telemetry.stream_deadline(error)


def _first_stream_messages(stream: Any, *, limit: int = 64, errors: list[Exception] | None = None) -> list[Any]:
    return telemetry.first_stream_messages(stream, limit=limit, errors=errors)


def _acquisition_barcodes(connection: Any, acquisition_id: str, statistics: Any) -> dict[str, dict[str, Any]]:
    """Latest per-barcode output of one acquisition, keyed by barcode name."""
    stream = connection.statistics.stream_acquisition_output(
        acquisition_run_id=acquisition_id, split=statistics.AcquisitionOutputSplit(barcode_name=True), _timeout=1.5)
    barcodes: dict[str, dict[str, Any]] = {}
    errors: list[Exception] = []
    messages = _first_stream_messages(stream, errors=errors)
    if errors and not messages:
        raise errors[0]
    for message in messages:
        for group in _safe_get(message, "snapshots", []) or []:
            keys = list(_safe_get(group, "filtering", []) or [])
            name = _string_or_none(_safe_get(keys[0], "barcode_name")) if keys else None
            snapshots = list(_safe_get(group, "snapshots", []) or [])
            if not name or not snapshots:
                continue
            latest = max(snapshots, key=lambda item: int(_safe_get(item, "seconds", 0) or 0))
            seconds = int(_safe_get(latest, "seconds", 0) or 0)
            if name in barcodes and barcodes[name]["seconds"] > seconds:
                continue
            barcodes[name] = {
                "barcode": name,
                "alias": _string_or_none(_safe_get(keys[0], "barcode_alias")),
                "seconds": seconds,
                **_yield_counts(_safe_get(latest, "yield_summary")),
            }
    return barcodes


def _acquisition_channels(connection: Any, acquisition_id: str, statistics: Any) -> dict[str, Any] | None:
    """Share of channel time sequencing, open and otherwise in the latest full minute of one acquisition."""
    stream = connection.statistics.stream_duty_time(
        acquisition_run_id=acquisition_id, data_selection=statistics.DataSelection(step=60), _timeout=1.5)
    messages = _first_stream_messages(stream, limit=1)
    if not messages:
        return None
    ranges = list(_safe_get(messages[0], "bucket_ranges", []) or [])
    states = {
        str(name): list(_safe_get(data, "state_times", []) or [])
        for name, data in dict(_safe_get(messages[0], "channel_states", {}) or {}).items()
    }
    # The newest bucket is still filling, so the one before it is the latest full minute.
    index = len(ranges) - 2 if len(ranges) > 1 else len(ranges) - 1
    if index < 0:
        return None
    times = {name: int(values[index]) for name, values in states.items() if len(values) > index}
    total = sum(times.values())
    if total <= 0:
        return None

    def share(names: frozenset[str]) -> float:
        return round(sum(times.get(name, 0) for name in names) / total, 4)

    return {
        "minute_start_seconds": int(_safe_get(ranges[index], "start", 0) or 0),
        "sequencing_fraction": share(_SEQUENCING_STATES),
        "open_pore_fraction": share(_OPEN_PORE_STATES),
        "other_fraction": round(1 - share(_SEQUENCING_STATES | _OPEN_PORE_STATES), 4),
    }


_RECOVERING_STATES = frozenset({"unavailable", "unblocking", "active_feedback"})
_ACTIVITY_GROUPS = ("sequencing", "pore", "recovering", "inactive", "unclassified")
_CHART_POINTS = 240


def _activity_group(name: str) -> str:
    return telemetry.activity_group(name)


def _chart_step(latest: dict[str, Any]) -> int:
    """Seconds per graph point: one minute, widened so a long run stays near 120 points."""
    started = int(latest.get("started_at") or 0)
    ended = int(latest.get("ended_at") or 0) or int(time.time())
    minutes = max(1, (ended - started) // 60) if started else 1
    return 60 * max(1, -(-minutes // 120))


def _pore_activity(connection: Any, acquisition_id: str, statistics: Any, step: int) -> list[dict[str, Any]]:
    """Share of channel time per state group for each time bucket, as MinKNOW's pore activity plot."""
    stream = connection.statistics.stream_duty_time(
        acquisition_run_id=acquisition_id, data_selection=statistics.DataSelection(step=step), _timeout=1.5)
    messages = _first_stream_messages(stream, limit=1)
    if not messages:
        return []
    ranges = list(_safe_get(messages[0], "bucket_ranges", []) or [])
    states = {
        str(name): list(_safe_get(data, "state_times", []) or [])
        for name, data in dict(_safe_get(messages[0], "channel_states", {}) or {}).items()
    }
    rows: list[dict[str, Any]] = []
    for index, bucket in enumerate(ranges):
        groups = dict.fromkeys(_ACTIVITY_GROUPS, 0)
        for name, values in states.items():
            if len(values) > index:
                groups[_activity_group(name)] += int(values[index])
        total = sum(groups.values())
        if total > 0:
            rows.append({
                "start_seconds": int(_safe_get(bucket, "start", 0) or 0),
                **{group: round(value / total, 4) for group, value in groups.items()},
            })
    return rows[-_CHART_POINTS:]


def _cumulative_output(connection: Any, acquisition_id: str, statistics: Any, step: int) -> list[dict[str, Any]]:
    """Reads and bases so far at each time point, for the cumulative output plot."""
    stream = connection.statistics.stream_acquisition_output(
        acquisition_run_id=acquisition_id, data_selection=statistics.DataSelection(step=step), _timeout=1.5)
    points: dict[int, dict[str, Any]] = {}
    for message in _first_stream_messages(stream):
        for group in _safe_get(message, "snapshots", []) or []:
            for snapshot in _safe_get(group, "snapshots", []) or []:
                seconds = int(_safe_get(snapshot, "seconds", 0) or 0)
                points[seconds] = {"seconds": seconds, **_yield_counts(_safe_get(snapshot, "yield_summary"))}
    return [points[key] for key in sorted(points)][-_CHART_POINTS:]


def _read_lengths(connection: Any, acquisition_id: str, statistics: Any) -> dict[str, Any] | None:
    """Estimated bases per read-length bin with the N50, trimmed of the far tail and at most 80 bars."""
    stream = connection.statistics.stream_read_length_histogram(
        acquisition_run_id=acquisition_id, read_length_type=statistics.EstimatedBases,
        bucket_value_type=statistics.ReadLengths, _timeout=1.5)
    messages = _first_stream_messages(stream, limit=1)
    data = list(_safe_get(messages[0], "histogram_data", []) or []) if messages else []
    if not data:
        return None
    ranges = list(_safe_get(messages[0], "bucket_ranges", []) or [])
    chosen_data, values = telemetry.select_histogram_series(data, len(ranges))
    total = sum(values)
    if total <= 0:
        return None
    running, cut = 0, len(values)
    for index, value in enumerate(values):
        running += value
        if running >= 0.995 * total:
            cut = index + 1
            break
    size = max(1, -(-cut // 80))
    rejected = _rejected_lengths(connection, acquisition_id, statistics, ranges, len(values))
    buckets = []
    for start in range(0, cut, size):
        end = min(start + size, cut)
        bucket = {
            "start": int(_safe_get(ranges[start], "start", 0) or 0),
            "end": int(_safe_get(ranges[end - 1], "end", 0) or 0),
            "value": sum(values[start:end]),
        }
        if rejected is not None:
            bucket["rejected"] = sum(rejected[start:end])
        buckets.append(bucket)
    return {"n50": float(_safe_get(chosen_data, "n50", 0) or 0), "buckets": buckets}


def _acquisition_charts(connection: Any, latest: dict[str, Any], statistics: Any) -> dict[str, Any]:
    """Series for the run graphs. Each is read on its own, so one missing series leaves the others."""
    acquisition_id, step = latest["acquisition_id"], _chart_step(latest)
    started = int(latest.get("started_at") or 0)
    ended = int(latest.get("ended_at") or 0) or int(time.time())
    acq_duration = max(0, ended - started) if started > 0 else None

    def attempt(read: Any, default: Any) -> Any:
        try:
            return read()
        except Exception as exc:  # noqa: BLE001 - a series MinKNOW cannot give yet shows as empty
            telemetry.log_rpc_error("statistics.chart_series", exc)
            return default

    with ThreadPoolExecutor(max_workers=6) as pool:
        activity = pool.submit(attempt, lambda: _pore_activity(connection, acquisition_id, statistics, step), [])
        cumulative = pool.submit(attempt, lambda: _cumulative_output(connection, acquisition_id, statistics, step), [])
        lengths = pool.submit(attempt, lambda: _read_lengths(connection, acquisition_id, statistics), None)
        q_scores = pool.submit(attempt, lambda: telemetry.read_q_score_histogram(connection, acquisition_id, statistics), None)
        q_accuracy = pool.submit(attempt, lambda: telemetry.read_q_accuracy_histogram(connection, acquisition_id, statistics), None)
        q_box = pool.submit(attempt, lambda: telemetry.read_basecall_boxplots(connection, acquisition_id, statistics, kind="qscore"), [])
        speed_box = pool.submit(attempt, lambda: telemetry.read_basecall_boxplots(connection, acquisition_id, statistics, kind="speed"), [])
        temps = pool.submit(attempt, lambda: telemetry.read_temperature_series(connection, acquisition_id, statistics, step, duration_seconds=acq_duration), [])
        bias = pool.submit(attempt, lambda: telemetry.read_bias_voltages(connection, acquisition_id, statistics), [])
        return {
            "pore_activity": activity.result(),
            "cumulative": cumulative.result(),
            "read_lengths": lengths.result(),
            "q_scores": q_scores.result(),
            "q_accuracy": q_accuracy.result(),
            "q_score_boxplots": q_box.result(),
            "speed_boxplots": speed_box.result(),
            "temperature": temps.result(),
            "bias_voltages": bias.result(),
        }


_ADAPTIVE_MODES = frozenset({"enrich", "deplete", "barcode_balance"})
_ADAPTIVE_REJECTION_REASON = 7  # ReadEndReason.DataServiceUnblockMuxChange: ejected by adaptive sampling


def _adaptive_sampling_dir() -> Path:
    """Where MinKNOW, which cannot read a home directory, is given the reference and target files."""
    return Path(os.environ.get("BMS_ONT_ADAPTIVE_SAMPLING_DIR") or "/var/lib/minknow/data/bms_adaptive_sampling")


def _adaptive_sampling_args(tools: Any, request_id: str, adaptive: Any) -> Any:
    """MinKNOW's own adaptive sampling arguments, with the files copied to where MinKNOW can read them."""
    mode = str((adaptive or {}).get("mode") or "") if isinstance(adaptive, dict) else ""
    if mode not in _ADAPTIVE_MODES:
        raise ValueError("adaptive sampling mode must be enrich, deplete or barcode_balance")
    reference = bed = None
    if mode != "barcode_balance":
        source = _string_or_none(adaptive.get("reference_path"))
        if not source:
            raise ValueError("enrich and deplete need a reference FASTA")
        reference = _stage_readable_file(
            request_id,
            source,
            "reference",
            {".fasta", ".fa", ".fna", ".mmi"},
            ".fasta",
        )
        bed_source = _string_or_none(adaptive.get("bed_path"))
        if bed_source:
            bed = _stage_readable_file(
                request_id,
                bed_source,
                "targets",
                {".bed"},
                ".bed",
            )
    first_ch = adaptive.get("first_channel")
    last_ch = adaptive.get("last_channel")
    if first_ch is not None:
        if isinstance(first_ch, bool) or not 1 <= int(first_ch) <= 3000:
            raise ValueError("first_channel must be between 1 and 3000")
        first_ch = int(first_ch)
    if last_ch is not None:
        if isinstance(last_ch, bool) or not 1 <= int(last_ch) <= 3000:
            raise ValueError("last_channel must be between 1 and 3000")
        last_ch = int(last_ch)
    if first_ch is not None and last_ch is not None and first_ch > last_ch:
        raise ValueError("first_channel cannot be greater than last_channel")
    return tools.ReadUntilArgs(
        filter_type=mode,
        reference_files=[str(reference)] if reference else None,
        bed_file=str(bed) if bed else None,
        first_channel=first_ch,
        last_channel=last_ch,
    )


def _rejected_lengths(connection: Any, acquisition_id: str, statistics: Any, ranges: list[Any], count: int) -> list[int] | None:
    """Bases per read-length bin from strands adaptive sampling ejected, when MinKNOW gives them on the same bins."""
    try:
        stream = connection.statistics.stream_read_length_histogram(
            acquisition_run_id=acquisition_id, read_length_type=statistics.EstimatedBases,
            bucket_value_type=statistics.ReadLengths,
            split=statistics.ReadLengthHistogramSplit(read_end_reason=True), _timeout=3.0)
        messages = _first_stream_messages(stream, limit=1)
    except Exception as exc:  # noqa: BLE001 - the plain histogram stays useful without the split
        telemetry.log_rpc_error("statistics.rejected_read_lengths", exc)
        return None
    if not messages:
        return None

    def edges(items: list[Any]) -> list[tuple[int, int]]:
        return [(int(_safe_get(item, "start", 0) or 0), int(_safe_get(item, "end", 0) or 0)) for item in items]

    if edges(list(_safe_get(messages[0], "bucket_ranges", []) or [])) != edges(ranges):
        return None
    for data in _safe_get(messages[0], "histogram_data", []) or []:
        keys = list(_safe_get(data, "filtering", []) or [])
        if keys and _safe_get(keys[0], "read_end_reason") == _ADAPTIVE_REJECTION_REASON:
            values = [int(value) for value in _safe_get(data, "bucket_values", []) or []][:count]
            return values + [0] * (count - len(values))
    return None


def _statistics_module():
    from minknow_api import statistics_pb2  # noqa: PLC0415 - only present in the MinKNOW runtime
    return statistics_pb2


def run_live_stats(
    minknow_run_id: str,
    *,
    include_channels: bool = False,
    manager_factory: Callable[[MinknowHostConfig], Any] | None = None,
) -> dict[str, Any]:
    """Read-only live & completed telemetry for one run: totals, barcodes, charts, run-until, and optional pore map."""
    requested = str(minknow_run_id or "").strip()
    result: dict[str, Any] = {"minknow_run_id": requested, "available": False, "fake_or_demo_devices": False}
    status = _call_discover_status(manager_factory=manager_factory, include_history=False)
    if not requested or status.get("implementation_status") != MINKNOW_STATUS_CONFIGURED:
        return result
    statistics = _statistics_module()
    for device in status.get("live_devices") or []:
        position_name = _string_or_none(device.get("position"))
        if not position_name:
            continue
        try:
            _manager, connection = (
                _connect_position(position_name, manager_factory=manager_factory)
                if manager_factory is not None
                else _connect_position(position_name)
            )
            info = connection.protocol.get_run_info(run_id=requested)
        except Exception as exc:  # noqa: BLE001 - unknown run ids and offline positions both raise
            telemetry.log_rpc_error("protocol.get_run_info", exc)
            continue
        if _string_or_none(_safe_get(info, "run_id")) != requested:
            continue
        acquisition_ids = [str(item) for item in (_safe_get(info, "acquisition_run_ids", []) or [])]
        totals = dict.fromkeys(_YIELD_FIELDS, 0)
        barcodes: dict[str, dict[str, Any]] = {}
        latest: dict[str, Any] | None = None
        latest_acq_info: Any = None
        barcodes_available = True
        for acquisition_id in acquisition_ids:
            try:
                acquisition = connection.acquisition.get_acquisition_info(run_id=acquisition_id)
            except Exception as exc:  # noqa: BLE001
                telemetry.log_rpc_error("acquisition.get_acquisition_info", exc)
                continue
            latest_acq_info = acquisition
            summary = _safe_get(acquisition, "yield_summary")
            counts = _yield_counts(summary)
            for field in _YIELD_FIELDS:
                totals[field] += counts[field]
            config = _safe_get(acquisition, "config_summary")
            started = int(_safe_get(_safe_get(acquisition, "start_time"), "seconds", 0) or 0)
            ended = int(_safe_get(_safe_get(acquisition, "end_time"), "seconds", 0) or 0)
            latest = {
                "acquisition_id": acquisition_id,
                "started_at": started or None,
                "ended_at": ended or None,
                "basecalling_enabled": bool(_safe_get(config, "basecalling_enabled", False)),
                "channel_count": int(_safe_get(config, "channel_count", 0) or 0) or None,
                "fraction_basecalled": float(_safe_get(summary, "fraction_basecalled", 0) or 0),
                "fraction_skipped": float(_safe_get(summary, "fraction_skipped", 0) or 0),
            }
            try:
                for name, item in _acquisition_barcodes(connection, acquisition_id, statistics).items():
                    seen = barcodes.setdefault(name, {"barcode": name, "alias": item["alias"], **dict.fromkeys(_YIELD_FIELDS, 0)})
                    seen["alias"] = seen["alias"] or item["alias"]
                    for field in _YIELD_FIELDS:
                        seen[field] += item[field]
            except Exception as exc:  # noqa: BLE001 - totals stay useful when the per-barcode stream is unavailable
                telemetry.log_rpc_error("statistics.stream_acquisition_output.barcodes", exc)
                barcodes_available = False

        channels = None
        charts: dict[str, Any] = {}
        run_until_state = None
        mux_scans: list[dict[str, Any]] = []
        alignment_summary: list[dict[str, Any]] = []
        end_reason_breakdown: list[dict[str, Any]] = []
        writer_throughput = None
        read_length_n50 = None
        channel_map = None
        live_warnings: list[str] = []
        warn_lock = threading.Lock()

        if latest is not None:
            latest_id = latest["acquisition_id"]

            def _safe_call(fn: Callable[[], Any], default: Any, op: str) -> Any:
                try:
                    return fn()
                except Exception as exc:  # noqa: BLE001
                    local_warns: list[str] = []
                    telemetry.log_rpc_error(op, exc, warnings=local_warns)
                    if local_warns:
                        with warn_lock:
                            for w in local_warns:
                                if w not in live_warnings:
                                    live_warnings.append(w)
                    return default

            with ThreadPoolExecutor(max_workers=8) as pool:
                f_channels = pool.submit(_safe_call, lambda: _acquisition_channels(connection, latest_id, statistics), None, "live.channels")
                f_charts = pool.submit(_safe_call, lambda: _acquisition_charts(connection, latest, statistics), {}, "live.charts")
                f_run_until = pool.submit(_safe_call, lambda: telemetry.read_run_until_state(connection, latest_id, latest_acq_info), None, "live.run_until")
                f_align = pool.submit(_safe_call, lambda: telemetry.read_alignment_summary(connection, latest_id, statistics), [], "live.alignment")
                f_end_reasons = pool.submit(_safe_call, lambda: telemetry.read_end_reason_breakdown(connection, latest_id, statistics), [], "live.end_reasons")
                f_writer = pool.submit(_safe_call, lambda: telemetry.read_writer_throughput(connection, latest_id, statistics, latest_acq_info), None, "live.writer_throughput")
                f_n50 = pool.submit(_safe_call, lambda: telemetry.read_length_n50(connection, latest_id, statistics), None, "live.read_length_n50")
                f_ch_map = (
                    pool.submit(_safe_call, lambda: telemetry.read_channel_map(connection, latest.get("channel_count")), None, "live.channel_map")
                    if include_channels
                    else None
                )
                mux_scans = _safe_call(lambda: telemetry.read_mux_scans(latest_acq_info), [], "live.mux_scans")
                channels = f_channels.result()
                charts = f_charts.result()
                run_until_state = f_run_until.result()
                alignment_summary = f_align.result()
                end_reason_breakdown = f_end_reasons.result()
                writer_throughput = f_writer.result()
                read_length_n50 = f_n50.result()
                channel_map = f_ch_map.result() if f_ch_map is not None else None

        protocol_phase = _extract_protocol_phase(info)
        result.update({
            "available": latest is not None,
            "position": position_name,
            "status": _protocol_status_from_info(info),
            "protocol_phase": protocol_phase,
            "can_pause": bool(_safe_get(info, "can_pause", False)),
            "can_trigger_mux_scan": bool(_safe_get(info, "can_trigger_mux_scan", False)),
            "acquisition_count": len(acquisition_ids),
            "latest_acquisition": latest,
            "totals": totals,
            "barcodes": sorted(barcodes.values(), key=lambda item: item["barcode"]),
            "barcodes_available": barcodes_available,
            "channels": channels,
            "charts": charts,
            "run_until": run_until_state,
            "mux_scans": mux_scans,
            "alignment_summary": alignment_summary,
            "end_reason_breakdown": end_reason_breakdown,
            "writer_throughput": writer_throughput,
            "read_length_n50": read_length_n50,
            "channel_map": channel_map,
        })
        if live_warnings:
            result["warnings"] = live_warnings
        return result
    return result


def observe_run(minknow_run_id: str) -> dict[str, Any]:
    """Return a bounded status snapshot and discovered outputs for one bound run."""
    requested = str(minknow_run_id or "").strip()
    empty = {"fastq": [], "pod5": [], "bam": []}
    status = _call_discover_status(include_history=False)
    if not requested or status.get("implementation_status") != MINKNOW_STATUS_CONFIGURED:
        return {
            "found": False,
            "position": None,
            "status": "unknown",
            "minknow_run_id": requested,
            "output_files": empty,
            "fake_or_demo_devices": False,
        }
    for device in status.get("live_devices") or []:
        position_name = _string_or_none(device.get("position"))
        info = _run_info(position_name, requested) if position_name else None
        if info is not None:
            output_path = info["output_path"]
            output_files = (
                _discover_run_outputs({"output": output_path}, requested, exact_run_root=True)
                if output_path else _discover_run_outputs(device.get("output_directories") or {}, requested)
            )
            return {
                "found": True,
                "position": position_name,
                "status": info.get("status") or _protocol_state_to_status(info["state"]),
                "protocol_phase": info.get("phase") or None,
                "minknow_run_id": requested,
                "acquisition_id": info["acquisition_id"],
                "output_files": output_files,
                "fake_or_demo_devices": False,
            }
        current = device.get("current_protocol") if isinstance(device.get("current_protocol"), dict) else {}
        candidates = [current, *(device.get("protocol_runs") or []), *(device.get("acquisition_runs") or [])]
        matching = next((run for run in candidates if isinstance(run, dict) and str(run.get("run_id") or "").strip() == requested), None)
        if matching is None:
            continue
        raw_state = str(matching.get("state") or matching.get("status") or "")
        computed_status = _protocol_state_to_status(raw_state)
        if computed_status == "active":
            raw_phase = str(matching.get("phase") or "").strip().lower()
            if raw_phase in _PAUSED_PHASES:
                computed_status = "paused"
        return {
            "found": True,
            "position": position_name,
            "status": computed_status,
            "minknow_run_id": requested,
            "acquisition_id": str(matching.get("acquisition_id") or "").strip() or None,
            "output_files": _discover_run_outputs(device.get("output_directories") or {}, requested),
            "fake_or_demo_devices": False,
        }
    return {
        "found": False,
        "position": None,
        "status": "unknown",
        "minknow_run_id": requested,
        "output_files": empty,
        "fake_or_demo_devices": False,
    }
