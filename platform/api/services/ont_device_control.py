"""Truthful ONT MinKNOW device-control boundary for BioModStack.

Live ONT/MinKNOW operation is owned by the BMS service/API layer.
Nextflow receives existing run outputs for reproducible analysis; it does not
own live device handles.
"""

from __future__ import annotations

import math
import os
import re
import urllib.parse
from typing import Any

from services.host_agent_client import (
    HostAgentRequestError,
    HostAgentTimeoutError,
    get_ont_status,
    host_agent_enabled,
    request_host_agent,
)
from services.mk1d_reconnect import (
    ReconnectHelperProtocolError,
    ReconnectHelperUnavailable,
    request_mk1d_reconnect,
)
from services.ont_ngs_contract import ANALYSIS_OWNER, DEVICE_CONTROL_OWNER

DEVICE_CONTROL_STATUS_NOT_CONFIGURED = "not_configured"

SUPPORTED_DEVICE_TYPES = (
    {"id": "mk1d", "display_name": "ONT MinION Mk1D", "requires_minknow": True, "primary": True},
    {"id": "mk1b", "display_name": "ONT MinION Mk1B", "requires_minknow": True, "primary": True},
    {"id": "mk1c", "display_name": "ONT MinION Mk1C", "requires_minknow": True, "primary": False},
    {"id": "gridion", "display_name": "ONT GridION", "requires_minknow": True, "primary": False},
    {"id": "p2_solo", "display_name": "ONT PromethION P2 Solo", "requires_minknow": True, "primary": False},
    {"id": "p2_integrated", "display_name": "ONT PromethION P2 Integrated", "requires_minknow": True, "primary": False},
    {"id": "promethion", "display_name": "ONT PromethION", "requires_minknow": True, "primary": False},
)

ONT_DEVICE_CONTROL_CAPABILITIES: dict[str, Any] = {
    "owner": DEVICE_CONTROL_OWNER,
    "not_owned_by": ANALYSIS_OWNER,
    "supported_device_types": SUPPORTED_DEVICE_TYPES,
    "controls": [
        "discover_devices",
        "inspect_flowcell",
        "manage_simulated_devices",
        "control_temperature",
        "override_flowcell_identity",
        "run_flowcell_check",
        "run_hardware_check",
        "issue_opaque_run_intent",
        "monitor_run",
        "control_active_run",
        "handoff_verified_outputs_to_analysis",
    ],
    "analysis_handoff_inputs": ("pod5", "fastq", "bam"),
}

_DEVICE_TYPE_MAP: dict[str, str] = {
    "mk1d": "mk1d",
    "minion_mk1d": "mk1d",
    "mk1b": "mk1b",
    "minion": "mk1b",
    "minion_mk1b": "mk1b",
    "mk1c": "mk1c",
    "minion_mk1c": "mk1c",
    "gridion": "gridion",
    "promethion": "promethion",
    "p2_solo": "p2_solo",
    "p2solo": "p2_solo",
    "p2_integrated": "p2_integrated",
    "p2integrated": "p2_integrated",
    "pebble": "pebble",
}

_PRIMARY_SORT_TYPES = frozenset({"mk1d", "mk1b", "mk1c"})
_ENUM_RE = re.compile(r"^[A-Za-z0-9_. -]{1,64}$")
_ID_RE = re.compile(r"^[A-Za-z0-9_.:/@-]{1,160}$")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9._+: -]{1,64}$")
_PROTOCOL_ID_RE = re.compile(r"^[A-Za-z0-9_.:/@-]{1,200}$")
_SIMULATED_DEVICE_TYPES = frozenset({"minion", "promethion", "p2"})
_HOST_PATH_SCRUB_RE = re.compile(
    r"(?<![A-Za-z0-9_:/.-])(?:/[A-Za-z0-9._-]+){2,}|(?<![A-Za-z0-9_])[A-Za-z]:\\[^\s\"'<>`,)}\]\\]+"
)
_GRPC_TAIL_RE = re.compile(r"<?_InactiveRpcError\b.*|debug_error_string\b.*", re.IGNORECASE)
_GRPC_TOKEN_RE = re.compile(
    r"(?:StatusCode\.[A-Z_]+|grpc_message\b[^,}\]]*|grpc_status\b[^,}\]]*|created_time\b[^,}\]]*|file_line\b[^,}\]]*)",
    re.IGNORECASE,
)
_LOCALHOST_ADDR_RE = re.compile(
    r"(?:ipv4:|ipv6:)?(?:\[::1\]|127\.0\.0\.1|localhost)(?::\d+)?",
    re.IGNORECASE,
)


def _safe_enum(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or len(text) > 64 or not _ENUM_RE.fullmatch(text):
        return None
    return text


def _safe_short_str(value: Any, *, max_len: int = 128) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or len(text) > max_len or "\n" in text or "\r" in text:
        return None
    if text.startswith("/") or ".." in text:
        return None
    return text


def _safe_version(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or len(text) > 64 or not _VERSION_RE.fullmatch(text):
        return None
    return text


def _safe_protocol_id(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or len(text) > 200 or text.startswith("/") or ".." in text:
        return None
    if not _PROTOCOL_ID_RE.fullmatch(text):
        return None
    return text


def _safe_text(value: Any, *, max_len: int = 240) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    if not text:
        return None
    text = _GRPC_TAIL_RE.sub("", text)
    text = _GRPC_TOKEN_RE.sub("", text)
    text = _LOCALHOST_ADDR_RE.sub("", text)
    text = _HOST_PATH_SCRUB_RE.sub("<path>", text)
    text = re.sub(r"\s+", " ", text).strip(" ,;:-")
    if not text or text == "<path>":
        return None
    return text[:max_len]


def _safe_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return None


def _safe_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    return None


def _safe_host_error_detail(exc: HostAgentRequestError, fallback: str) -> str:
    raw: Any = exc.detail
    if isinstance(raw, dict):
        raw = raw.get("detail") or raw.get("message") or raw.get("error")
    cleaned = _safe_text(raw, max_len=280)
    return cleaned or fallback


def _normalize_device_type(device: dict[str, Any]) -> str:
    raw_candidates: list[str] = []
    if device.get("device_type") is not None:
        raw_candidates.append(str(device.get("device_type")))
    device_info = device.get("device_info")
    if isinstance(device_info, dict) and device_info.get("device_type") is not None:
        raw_candidates.append(str(device_info.get("device_type")))
    for candidate in raw_candidates:
        normalized = candidate.strip().lower()
        if not normalized:
            continue
        if normalized in _DEVICE_TYPE_MAP:
            return _DEVICE_TYPE_MAP[normalized]
    haystack = " ".join(
        [
            *raw_candidates,
            str(device.get("position") or ""),
            str(device.get("device_id") or ""),
        ]
    ).lower()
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
    return "unknown"


def _public_flow_cell(raw_flow_cell: Any) -> dict[str, Any]:
    """Project only browser-safe flow-cell metadata with literal booleans."""
    flow_cell = raw_flow_cell if isinstance(raw_flow_cell, dict) else {}
    raw_barcodes = flow_cell.get("barcodes")
    barcodes: list[str] = []
    if isinstance(raw_barcodes, list):
        for item in raw_barcodes[:384]:
            label = _safe_short_str(item, max_len=64)
            if label and _ID_RE.fullmatch(label):
                barcodes.append(label)
    return {
        "present": flow_cell.get("present") is True,
        "is_ctc": flow_cell.get("is_ctc") is True,
        "has_adapter": flow_cell.get("has_adapter") is True,
        "adapter_id": _safe_short_str(flow_cell.get("adapter_id"), max_len=64),
        "flow_cell_id": _safe_short_str(flow_cell.get("flow_cell_id"), max_len=64),
        "user_specified_flow_cell_id": _safe_short_str(flow_cell.get("user_specified_flow_cell_id"), max_len=64),
        "product_code": _safe_short_str(flow_cell.get("product_code"), max_len=64),
        "user_specified_product_code": _safe_short_str(flow_cell.get("user_specified_product_code"), max_len=64),
        "sample_rate": _safe_int(flow_cell.get("sample_rate")),
        "channel_count": _safe_int(flow_cell.get("channel_count")),
        "wells_per_channel": _safe_int(flow_cell.get("wells_per_channel")),
        "use_count": _safe_int(flow_cell.get("use_count")),
        "use_count_limit": _safe_int(flow_cell.get("use_count_limit")),
        "barcode_kit": _safe_short_str(flow_cell.get("barcode_kit"), max_len=64),
        "barcodes": barcodes,
        "asic_version": _safe_short_str(flow_cell.get("asic_version"), max_len=64),
    }


def _public_temperature(raw_temp: Any, *, device_info: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if not isinstance(raw_temp, dict):
        return None
    can_set = raw_temp.get("can_set_temperature") is True
    if not can_set and isinstance(device_info, dict) and device_info.get("can_set_temperature") is True:
        can_set = True
    return {
        "current": _safe_float(raw_temp.get("current")),
        "target": _safe_float(raw_temp.get("target")),
        "heatsink": _safe_float(raw_temp.get("heatsink")),
        "asic": _safe_float(raw_temp.get("asic")),
        "can_set_temperature": can_set,
        "fan_speed": _safe_float(raw_temp.get("fan_speed")),
    }


def _public_firmware_version(raw_fw: Any) -> list[dict[str, str]]:
    if not isinstance(raw_fw, list):
        return []
    result: list[dict[str, str]] = []
    for item in raw_fw[:32]:
        if not isinstance(item, dict):
            continue
        component = _safe_short_str(item.get("component"), max_len=64) or ""
        version = _safe_version(item.get("version")) or ""
        if component or version:
            result.append({"component": component, "version": version})
    return result


def _public_pqc_result(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    pore_count = _safe_int(raw.get("total_pore_count"))
    if pore_count is None and raw.get("passed") is None:
        return None
    return {
        "flow_cell_id": _safe_short_str(raw.get("flow_cell_id"), max_len=64),
        "passed": raw.get("passed") is True,
        "total_pore_count": pore_count if pore_count is not None else 0,
    }


def _public_hardware_check_result(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    status = _safe_enum(raw.get("status"))
    failure_reason = _safe_text(raw.get("failure_reason"), max_len=240)
    if status is None and failure_reason is None:
        return None
    return {
        "status": status or "unknown",
        "failure_reason": failure_reason,
    }


def _public_current_protocol(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not raw:
        return None
    run_id = _safe_short_str(raw.get("run_id"), max_len=128)
    protocol_id = _safe_protocol_id(raw.get("protocol_id"))
    state = _safe_enum(raw.get("state"))
    if not run_id and not protocol_id and not state:
        return None
    return {
        "run_id": run_id or "",
        "protocol_id": protocol_id,
        "purpose": _safe_short_str(raw.get("purpose"), max_len=64),
        "state": state,
        "phase": _safe_enum(raw.get("phase")),
        "can_pause": raw.get("can_pause") is True,
        "can_trigger_mux_scan": raw.get("can_trigger_mux_scan") is True,
        "sample_id": _safe_short_str(raw.get("sample_id"), max_len=255),
        "experiment_group": _safe_short_str(raw.get("experiment_group"), max_len=255),
        "started_at": _safe_int(raw.get("started_at")),
        "hardware_check_like": raw.get("hardware_check_like") is True,
        "platform_qc_like": raw.get("platform_qc_like") is True,
        "pqc_result": _public_pqc_result(raw.get("pqc_result")),
        "hardware_check_result": _public_hardware_check_result(raw.get("hardware_check_result")),
    }


def _public_last_flow_cell_check(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    run_id = _safe_short_str(raw.get("run_id"), max_len=128)
    if not run_id:
        return None
    pore_count = _safe_int(raw.get("total_pore_count"))
    return {
        "run_id": run_id,
        "flow_cell_id": _safe_short_str(raw.get("flow_cell_id"), max_len=64),
        "product_code": _safe_short_str(raw.get("product_code"), max_len=64),
        "passed": raw.get("passed") is True,
        "total_pore_count": pore_count if pore_count is not None else 0,
        "completed_at": _safe_int(raw.get("completed_at")),
    }


def _public_last_hardware_check(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    run_id = _safe_short_str(raw.get("run_id") or raw.get("hardware_check_id"), max_len=128)
    status = _safe_enum(raw.get("status"))
    if not run_id and not status:
        return None
    overall = raw.get("overall_result")
    return {
        "run_id": run_id or "",
        "status": status or "unknown",
        "overall_result": overall if isinstance(overall, bool) else None,
        "completed_at": _safe_int(raw.get("completed_at")),
    }


def _public_ont_device(device: Any) -> dict[str, Any] | None:
    """Project one discovered ONT device onto the browser-safe contract.

    Strictly redacts host addresses, output directories, RPC ports, raw
    protocol/acquisition histories, and connection exceptions.
    """
    if not isinstance(device, dict):
        return None
    position = _safe_short_str(device.get("position"), max_len=128)
    if not position:
        return None
    device_type = _normalize_device_type(device)
    device_info = device.get("device_info") if isinstance(device.get("device_info"), dict) else {}
    raw_device_state = device.get("device_state")
    if isinstance(raw_device_state, dict):
        device_state = _safe_enum(raw_device_state.get("device_state"))
        flow_cell_connector = _safe_enum(
            device.get("flow_cell_connector") or raw_device_state.get("flow_cell_connector")
        )
    else:
        device_state = _safe_enum(raw_device_state)
        flow_cell_connector = _safe_enum(device.get("flow_cell_connector"))
    device_id = _safe_short_str(device.get("device_id") or device_info.get("device_id"), max_len=128)
    is_simulated = device.get("is_simulated") is True or device_info.get("is_simulated") is True
    firmware_source = device.get("firmware_version") if device.get("firmware_version") is not None else device_info.get("firmware_version")
    return {
        "position": position,
        "device_type": device_type,
        "device_id": device_id,
        "is_simulated": is_simulated,
        "state": _safe_enum(device.get("state")),
        "device_state": device_state,
        "flow_cell_connector": flow_cell_connector,
        "running": device.get("running") is True,
        "available_for_run": device.get("available_for_run") is True,
        "protocol_state": _safe_enum(device.get("protocol_state")),
        "flow_cell": _public_flow_cell(device.get("flow_cell")),
        "temperature": _public_temperature(device.get("temperature"), device_info=device_info),
        "bias_voltage": _safe_float(device.get("bias_voltage")),
        "firmware_version": _public_firmware_version(firmware_source),
        "current_protocol": _public_current_protocol(device.get("current_protocol")),
        "last_flow_cell_check": _public_last_flow_cell_check(device.get("last_flow_cell_check")),
        "last_hardware_check": _public_last_hardware_check(device.get("last_hardware_check")),
        "fake_or_demo_device": False,
    }


# Backward-compatible alias for existing callers and tests.
_public_mk1d_device = _public_ont_device


def _device_sort_key(device: dict[str, Any]) -> tuple[int, int, str]:
    dtype = str(device.get("device_type") or "unknown")
    primary_rank = 0 if dtype in _PRIMARY_SORT_TYPES else 1
    sim_rank = 1 if device.get("is_simulated") is True else 0
    return (primary_rank, sim_rank, str(device.get("position") or "").lower())


def _public_host_info(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {
        "minknow_version": _safe_version(raw.get("minknow_version")),
        "bream_version": _safe_version(raw.get("bream_version")),
        "basecaller_version": _safe_version(raw.get("basecaller_version")),
        "protocol_configuration_version": _safe_version(raw.get("protocol_configuration_version")),
        "live_basecalling_supported": raw.get("live_basecalling_supported") is True,
        "adaptive_sampling_supported": raw.get("adaptive_sampling_supported") is True,
    }
    for opt_key in ("host_device", "can_basecall", "can_connect_to_usb_device"):
        val = _safe_enum(raw.get(opt_key))
        if val is not None:
            out[opt_key] = val
    hw = raw.get("basecalling_hardware")
    if isinstance(hw, dict):
        gpus = [_safe_short_str(g, max_len=128) for g in (hw.get("gpus") or []) if _safe_short_str(g, max_len=128)]
        out["basecalling_hardware"] = {"is_gpu": hw.get("is_gpu") is True, "gpus": gpus[:16]}
    api_port = _safe_int(raw.get("basecaller_api_port"))
    if api_port is not None and api_port > 0:
        out["basecaller_api_port"] = api_port
    return out


def _public_disk_space(raw: Any) -> dict[str, Any] | None:
    """Project only numeric capacity and alert booleans; never mount paths."""
    if not isinstance(raw, dict):
        return None
    bytes_available = _safe_int(raw.get("bytes_available"))
    bytes_capacity = _safe_int(raw.get("bytes_capacity"))
    bytes_used = _safe_int(raw.get("bytes_used"))
    if bytes_available is None and bytes_capacity is None and bytes_used is None:
        return None
    return {
        "bytes_available": bytes_available if bytes_available is not None else 0,
        "bytes_capacity": bytes_capacity if bytes_capacity is not None else 0,
        "bytes_used": bytes_used if bytes_used is not None else 0,
        "recommended_for_stopping": raw.get("recommended_for_stopping") is True,
        "recommended_for_alert": raw.get("recommended_for_alert") is True,
    }


def _status_message(implementation_status: str, devices: list[dict[str, Any]]) -> str:
    if implementation_status == "host_agent_timeout":
        return "MinKNOW host agent timed out while querying device status."
    if implementation_status == "host_agent_unavailable":
        return "Local MinKNOW host agent is not reachable on this host."
    if implementation_status == "unreachable":
        return "MinKNOW service is not responding."
    if implementation_status == "client_missing":
        return "MinKNOW Python client is not installed on this host."
    if implementation_status == "auth_error":
        return "MinKNOW authentication failed."
    if implementation_status == "configured":
        count = len(devices)
        if count == 0:
            return "MinKNOW is connected, but no Mk1D or ONT positions are currently detected."
        noun = "position" if count == 1 else "positions"
        if any(device.get("device_type") == "mk1d" for device in devices):
            return f"MinKNOW is connected; {count} ONT {noun} detected (including Mk1D)."
        return f"MinKNOW is connected; {count} ONT {noun} detected."
    return "MinKNOW device discovery is unavailable."


def _public_device_status(discovered: dict[str, Any]) -> dict[str, Any]:
    """Strip host, RPC, path, raw history, and exception details."""
    devices = [
        projection
        for projection in (_public_ont_device(device) for device in (discovered.get("live_devices") or []))
        if projection is not None
    ]
    devices.sort(key=_device_sort_key)
    implementation_status = str(discovered.get("implementation_status") or "unknown")
    out: dict[str, Any] = {
        "implementation_status": implementation_status,
        "host_info": _public_host_info(discovered.get("host_info")),
        "disk_space": _public_disk_space(discovered.get("disk_space")),
        "live_devices": devices,
        "fake_or_demo_devices": False,
        "message": _status_message(implementation_status, devices),
    }
    raw_warnings = discovered.get("warnings")
    if isinstance(raw_warnings, list) and raw_warnings:
        safe_warnings = [_safe_text(w, max_len=160) for w in raw_warnings[:16] if _safe_text(w, max_len=160)]
        if safe_warnings:
            out["warnings"] = safe_warnings
    return out


def get_device_control_status() -> dict[str, Any]:
    """Return current ONT device-control status without inventing devices.

    By default BMS reports the live-control boundary as not configured. When
    ``BMS_ONT_MINKNOW_ENABLED=1`` is set, this delegates discovery to the
    MinKNOW API adapter and returns normalized real device positions.
    """
    if os.getenv("BMS_ONT_MINKNOW_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}:
        if host_agent_enabled():
            try:
                discovered = get_ont_status()
            except (HostAgentTimeoutError, TimeoutError):
                discovered = {
                    "implementation_status": "host_agent_timeout",
                    "live_devices": [],
                    "fake_or_demo_devices": False,
                    "message": "MinKNOW host agent timed out while querying device status.",
                }
            except Exception as exc:  # noqa: BLE001 - host-agent/network failures must degrade truthfully
                discovered = {
                    "implementation_status": "host_agent_unavailable",
                    "live_devices": [],
                    "fake_or_demo_devices": False,
                    "message": f"BMS host-agent ONT status unavailable: {exc}",
                }
        else:
            discovered = {
                "implementation_status": "host_agent_unavailable",
                "live_devices": [],
                "message": "Local MinKNOW host agent is not configured on this BMS instance.",
            }
        return {
            "owner": DEVICE_CONTROL_OWNER,
            "analysis_owner": ANALYSIS_OWNER,
            "supported_device_types": list(SUPPORTED_DEVICE_TYPES),
            **_public_device_status(discovered),
        }

    return {
        "owner": DEVICE_CONTROL_OWNER,
        "analysis_owner": ANALYSIS_OWNER,
        "implementation_status": DEVICE_CONTROL_STATUS_NOT_CONFIGURED,
        "supported_device_types": list(SUPPORTED_DEVICE_TYPES),
        "host_info": None,
        "disk_space": None,
        "live_devices": [],
        "fake_or_demo_devices": False,
        "message": "MinKNOW/ONT device control is not configured on this BMS instance.",
    }


def add_simulated_device(device_type: str, *, name: str | None = None) -> dict[str, Any]:
    """Ask MinKNOW (via host-agent) to add a real MinKNOW-managed simulated device."""
    normalized_type = str(device_type or "").strip().lower()
    if normalized_type not in _SIMULATED_DEVICE_TYPES:
        raise ValueError("device_type must be minion, promethion, or p2")
    body: dict[str, Any] = {"device_type": normalized_type}
    if name is not None:
        cleaned_name = str(name).strip()
        if not _SAFE_NAME_RE.fullmatch(cleaned_name):
            raise ValueError("simulated device name must be 1-64 characters of letters, numbers, _ or -")
        body["name"] = cleaned_name
    host_payload = request_host_agent("POST", "/ont/simulated-devices", body, timeout=30.0)
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object simulated device payload")
    returned_name = _safe_short_str(host_payload.get("name"), max_len=64) or body.get("name") or ""
    returned_type = _safe_short_str(host_payload.get("device_type"), max_len=32) or normalized_type
    return {
        "name": returned_name,
        "device_type": returned_type,
        "added": host_payload.get("added", True) is not False,
        "fake_or_demo_devices": False,
    }


def restart_device_admin_service(*, confirm: bool) -> dict[str, Any]:
    """Request MinKNOW to restart its device administration service (e.g. Mooneye)."""
    if confirm is not True:
        raise ValueError("confirm must be literal true")
    host_payload = request_host_agent(
        "POST",
        "/ont/admin/restart-device-admin",
        {"confirm": True},
        timeout=30.0,
    )
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object device admin restart payload")
    return {
        "action": "restart_device_admin",
        "accepted": host_payload.get("accepted", True) is not False,
        "detail": _safe_text(host_payload.get("detail"), max_len=240)
        or "MinKNOW device administration service restart requested.",
        "fake_or_demo_devices": False,
    }


def remove_simulated_device(name: str) -> dict[str, Any]:
    """Ask MinKNOW (via host-agent) to remove an existing simulated device."""
    cleaned_name = str(name or "").strip()
    if not _SAFE_NAME_RE.fullmatch(cleaned_name):
        raise ValueError("simulated device name must be 1-64 characters of letters, numbers, _ or -")
    quoted = urllib.parse.quote(cleaned_name, safe="")
    host_payload = request_host_agent(
        "POST",
        f"/ont/simulated-devices/{quoted}/remove",
        {"confirm_remove": True},
        timeout=30.0,
    )
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object simulated device removal payload")
    return {
        "name": _safe_short_str(host_payload.get("name"), max_len=64) or cleaned_name,
        "removed": host_payload.get("removed", True) is not False,
        "fake_or_demo_devices": False,
    }


def _safe_post_action_observation(status: dict[str, Any]) -> dict[str, Any]:
    """Project only read-only Mk1D evidence needed by the recovery receipt."""
    implementation_status = str(status.get("implementation_status") or "unknown")
    positions: list[dict[str, Any]] = []
    for device in status.get("live_devices") or []:
        if not isinstance(device, dict) or device.get("device_type") != "mk1d":
            continue
        connection_error = device.get("connection_error")
        positions.append(
            {
                "position": str(device.get("position") or "unknown"),
                "connection_error": connection_error if isinstance(connection_error, str) and connection_error else None,
            }
        )
    safe_mk1d_observed = implementation_status == "configured" and any(
        position["connection_error"] is None for position in positions
    )
    return {
        "implementation_status": implementation_status,
        "mk1d_positions": positions,
        "safe_mk1d_observed": safe_mk1d_observed,
    }


def reconnect_mk1d() -> dict[str, Any]:
    """Execute one admitted recovery transaction and then reread only status.

    The receipt says whether recreation was requested and whether the helper
    verified its read-only health/status probes. It is not a connection claim:
    ``connected`` is true only after a separate safe Mk1D observation with no
    connection error. This path never starts a protocol or hardware check.
    """
    receipt = request_mk1d_reconnect()
    observation = _safe_post_action_observation(get_device_control_status())
    device_status_observed = observation["safe_mk1d_observed"] is True
    helper_verified = receipt["status"] == "completed" and receipt["host_agent_health"] == "verified"
    return {
        "action": "manual_mk1d_reconnect",
        "receipt": receipt,
        "post_action_device_status": observation,
        "device_status_observed": device_status_observed,
        "connected": helper_verified and device_status_observed,
    }
