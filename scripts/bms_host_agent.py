#!/usr/bin/env python3
"""Host-local BioModStack control daemon.

This is intentionally narrow: it exposes only localhost HTTP endpoints used by the
socket-free BMS API container to inspect/control optional host-owned services.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from lib.native_diagnostics import redact_text
from lib.ont_minknow_host import active_run_action as ont_active_run_action
from lib.ont_minknow_host import active_run_get_run_until as get_ont_active_run_until
from lib.ont_minknow_host import active_run_live_stats as ont_active_run_live_stats
from lib.ont_minknow_host import active_run_update_run_until as update_ont_active_run_until
from lib.ont_minknow_host import add_simulated_device as add_ont_simulated_device
from lib.ont_minknow_host import begin_flow_cell_check as begin_ont_flow_cell_check
from lib.ont_minknow_host import begin_hardware_check as begin_ont_hardware_check
from lib.ont_minknow_host import discover_status as discover_ont_status
from lib.ont_minknow_host import generate_run_report as ont_run_report
from lib.ont_minknow_host import get_run_until as get_ont_run_until
from lib.ont_minknow_host import hardware_check_report as ont_hardware_check_report
from lib.ont_minknow_host import increment_flow_cell_use_count as increment_ont_flow_cell_use_count
from lib.ont_minknow_host import list_flow_cell_checks as list_ont_flow_cell_checks
from lib.ont_minknow_host import list_hardware_checks as list_ont_hardware_checks
from lib.ont_minknow_host import list_notifications as list_ont_notifications
from lib.ont_minknow_host import list_position_runs as list_ont_position_runs
from lib.ont_minknow_host import mark_notifications_read as mark_ont_notifications_read
from lib.ont_minknow_host import normalize_device_type as normalize_ont_device_type
from lib.ont_minknow_host import observe_run as observe_ont_run
from lib.ont_minknow_host import pause_protocol as pause_ont_protocol
from lib.ont_minknow_host import protocol_options as discover_ont_protocol_options
from lib.ont_minknow_host import refresh_position as refresh_ont_position
from lib.ont_minknow_host import remove_simulated_device as remove_ont_simulated_device
from lib.ont_minknow_host import restart_position as restart_ont_position
from lib.ont_minknow_host import resume_protocol as resume_ont_protocol
from lib.ont_minknow_host import run_live_stats as ont_run_live_stats
from lib.ont_minknow_host import set_flow_cell_identity as set_ont_flow_cell_identity
from lib.ont_minknow_host import set_position_temperature as set_ont_position_temperature
from lib.ont_minknow_host import start_protocol as start_ont_protocol
from lib.ont_minknow_host import stop_hardware_check as stop_ont_hardware_check
from lib.ont_minknow_host import stop_protocol as stop_ont_protocol
from lib.ont_minknow_host import trigger_mux_scan as trigger_ont_mux_scan
from lib.ont_minknow_host import update_run_until as update_ont_run_until
from lib.ont_minknow_host import clear_protocol_history as clear_ont_protocol_history
from lib.ont_minknow_host import dump_position_state as dump_ont_position_state
from lib.ont_minknow_host import get_position_analysis_state as get_ont_position_analysis_state
from lib.ont_minknow_host import get_position_output_directories as get_ont_position_output_directories
from lib.ont_minknow_host import reset_position_device_settings as reset_ont_position_device_settings
from lib.ont_minknow_host import restart_device_admin_service as restart_ont_device_admin_service
from lib.ont_minknow_host import send_position_log_note as send_ont_position_log_note
from lib.ont_minknow_host import set_position_analysis_state as set_ont_position_analysis_state
from lib.ont_minknow_host import set_position_bias_voltage as set_ont_position_bias_voltage
from lib.ont_minknow_host import set_position_reads_directory as set_ont_position_reads_directory
from lib.ont_minknow_host import browse_active_run_output_files as browse_ont_active_run_output_files
from lib.ont_minknow_host import browse_run_output_files as browse_ont_run_output_files
from lib.ont_minknow_host import get_position_calibration as get_ont_position_calibration
from lib.ont_minknow_host import inspect_analysis_workflows as inspect_ont_analysis_workflows
from lib.ont_minknow_host import inspect_basecaller_runtime as inspect_ont_basecaller_runtime
from lib.ont_minknow_host import manage_simulated_flow_cell as manage_ont_simulated_flow_cell
from lib.ont_minknow_host import set_position_sample_rate as set_ont_position_sample_rate
from lib.ont_minknow_host import validate_reference as validate_ont_reference
from lib.ont_start_receipts import read_start_receipt

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROJECT = "biomodstack-core-runtime"
DEFAULT_COMPOSE_FILE = REPO_ROOT / "compose.core-runtime.yml"
SUPPORTED_ACTIONS = {"status", "health", "logs", "start", "restart", "stop"}

SERVICES: dict[str, dict[str, Any]] = {}


def redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_value(item) for key, item in value.items()}
    return value


def _safe_str(value: Any, *, max_len: int = 160) -> str | None:
    if value is None or isinstance(value, (bool, dict, list, tuple)):
        return None
    text = str(value).strip()
    if not text or len(text) > max_len:
        return None
    return text


def _safe_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return None


def _safe_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _public_flow_cell(raw: Any) -> dict[str, Any]:
    fc = raw if isinstance(raw, dict) else {}
    raw_barcodes = fc.get("barcodes")
    barcodes = (
        [str(item).strip() for item in raw_barcodes if isinstance(item, str) and item.strip()][:384]
        if isinstance(raw_barcodes, list)
        else []
    )
    return {
        "present": fc.get("present") is True,
        "is_ctc": fc.get("is_ctc") is True,
        "has_adapter": fc.get("has_adapter") is True,
        "adapter_id": _safe_str(fc.get("adapter_id"), max_len=128),
        "flow_cell_id": _safe_str(fc.get("flow_cell_id"), max_len=128),
        "user_specified_flow_cell_id": _safe_str(fc.get("user_specified_flow_cell_id"), max_len=128),
        "product_code": _safe_str(fc.get("product_code"), max_len=128),
        "user_specified_product_code": _safe_str(fc.get("user_specified_product_code"), max_len=128),
        "sample_rate": _safe_int(fc.get("sample_rate")),
        "channel_count": _safe_int(fc.get("channel_count")),
        "wells_per_channel": _safe_int(fc.get("wells_per_channel")),
        "use_count": _safe_int(fc.get("use_count")),
        "use_count_limit": _safe_int(fc.get("use_count_limit")),
        "barcode_kit": _safe_str(fc.get("barcode_kit"), max_len=128),
        "barcodes": barcodes,
        "asic_version": _safe_str(fc.get("asic_version"), max_len=64),
    }


def _public_temperature(raw: Any, *, device_info: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    can_set = raw.get("can_set_temperature") is True or (
        isinstance(device_info, dict) and device_info.get("can_set_temperature") is True
    )
    return {
        "current": _safe_float(raw.get("current")),
        "target": _safe_float(raw.get("target")),
        "heatsink": _safe_float(raw.get("heatsink")),
        "asic": _safe_float(raw.get("asic")),
        "can_set_temperature": can_set,
        "fan_speed": _safe_int(raw.get("fan_speed")),
    }


def _public_current_protocol(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not _safe_str(raw.get("run_id"), max_len=128):
        return None
    pqc_raw = raw.get("pqc_result")
    pqc_result = (
        {
            "flow_cell_id": _safe_str(pqc_raw.get("flow_cell_id"), max_len=128),
            "passed": pqc_raw.get("passed") is True,
            "total_pore_count": _safe_int(pqc_raw.get("total_pore_count")) or 0,
        }
        if isinstance(pqc_raw, dict)
        else None
    )
    hc_raw = raw.get("hardware_check_result")
    hc_result = (
        {
            "status": _safe_str(hc_raw.get("status"), max_len=64),
            "failure_reason": _safe_str(hc_raw.get("failure_reason"), max_len=64),
        }
        if isinstance(hc_raw, dict)
        else None
    )
    return {
        "run_id": _safe_str(raw.get("run_id"), max_len=128),
        "protocol_id": _safe_str(raw.get("protocol_id"), max_len=256),
        "purpose": _safe_str(raw.get("purpose"), max_len=128),
        "state": _safe_str(raw.get("state"), max_len=128),
        "phase": _safe_str(raw.get("phase"), max_len=128),
        "can_pause": raw.get("can_pause") is True,
        "can_trigger_mux_scan": raw.get("can_trigger_mux_scan") is True,
        "sample_id": _safe_str(raw.get("sample_id"), max_len=256),
        "experiment_group": _safe_str(raw.get("experiment_group"), max_len=256),
        "started_at": _safe_int(raw.get("started_at")),
        "hardware_check_like": raw.get("hardware_check_like") is True,
        "platform_qc_like": raw.get("platform_qc_like") is True,
        "pqc_result": pqc_result,
        "hardware_check_result": hc_result,
    }


def _public_last_flow_cell_check(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not _safe_str(raw.get("run_id"), max_len=128):
        return None
    return {
        "run_id": _safe_str(raw.get("run_id"), max_len=128),
        "flow_cell_id": _safe_str(raw.get("flow_cell_id"), max_len=128),
        "product_code": _safe_str(raw.get("product_code"), max_len=128),
        "passed": raw.get("passed") is True,
        "total_pore_count": _safe_int(raw.get("total_pore_count")) or 0,
        "completed_at": _safe_int(raw.get("completed_at")),
    }


def _public_last_hardware_check(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not _safe_str(raw.get("run_id"), max_len=128):
        return None
    overall = raw.get("overall_result")
    return {
        "run_id": _safe_str(raw.get("run_id"), max_len=128),
        "status": _safe_str(raw.get("status"), max_len=64) or "UNKNOWN",
        "overall_result": overall if isinstance(overall, bool) else None,
        "completed_at": _safe_int(raw.get("completed_at")),
    }


def _public_host_info(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {
        "minknow_version": _safe_str(raw.get("minknow_version"), max_len=64),
        "bream_version": _safe_str(raw.get("bream_version"), max_len=64),
        "basecaller_version": _safe_str(raw.get("basecaller_version"), max_len=64),
        "protocol_configuration_version": _safe_str(raw.get("protocol_configuration_version"), max_len=64),
        "live_basecalling_supported": raw.get("live_basecalling_supported") is True,
        "adaptive_sampling_supported": raw.get("adaptive_sampling_supported") is True,
    }
    for opt_key in ("host_device", "can_basecall", "can_connect_to_usb_device"):
        val = _safe_str(raw.get(opt_key), max_len=64)
        if val is not None:
            out[opt_key] = val
    hw = raw.get("basecalling_hardware")
    if isinstance(hw, dict):
        gpus = [_safe_str(g, max_len=128) for g in (hw.get("gpus") or []) if _safe_str(g, max_len=128)]
        out["basecalling_hardware"] = {"is_gpu": hw.get("is_gpu") is True, "gpus": gpus[:16]}
    api_port = _safe_int(raw.get("basecaller_api_port"))
    if api_port is not None and api_port > 0:
        out["basecaller_api_port"] = api_port
    return out


def _public_disk_space(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    return {
        "bytes_available": _safe_int(raw.get("bytes_available")) or 0,
        "bytes_capacity": _safe_int(raw.get("bytes_capacity")) or 0,
        "bytes_used": _safe_int(raw.get("bytes_used")) or 0,
        "recommended_for_stopping": raw.get("recommended_for_stopping") is True,
        "recommended_for_alert": raw.get("recommended_for_alert") is True,
    }


def _public_ont_device(device: dict[str, Any]) -> dict[str, Any] | None:
    """Return the host-agent's safe browser/API status projection for all ONT device types."""
    if not isinstance(device, dict):
        return None
    device_info = device.get("device_info") if isinstance(device.get("device_info"), dict) else {}
    raw_flow_cell = device.get("flow_cell")
    flow_cell = _public_flow_cell(raw_flow_cell)

    position_name = _safe_str(device.get("position"), max_len=128) or "ONT position"
    raw_type = device.get("device_type") or device_info.get("device_type")
    device_type = normalize_ont_device_type(
        raw_type,
        position_name=position_name,
        product_code=flow_cell.get("user_specified_product_code") or flow_cell.get("product_code"),
    )

    raw_dev_state = device.get("device_state")
    if isinstance(raw_dev_state, dict):
        device_state = _safe_str(raw_dev_state.get("device_state"), max_len=64)
        flow_cell_connector = _safe_str(
            device.get("flow_cell_connector") or raw_dev_state.get("flow_cell_connector"),
            max_len=64,
        )
    else:
        device_state = _safe_str(raw_dev_state, max_len=64)
        flow_cell_connector = _safe_str(device.get("flow_cell_connector"), max_len=64)

    fw_raw = device.get("firmware_version")
    if fw_raw is None:
        fw_raw = device_info.get("firmware_version")
    firmware_version = [
        {
            "component": _safe_str(item.get("component"), max_len=64) or "",
            "version": _safe_str(item.get("version"), max_len=64) or "",
        }
        for item in (fw_raw if isinstance(fw_raw, list) else [])
        if isinstance(item, dict)
    ]

    return {
        "position": position_name,
        "device_type": device_type,
        "device_id": _safe_str(device.get("device_id") or device_info.get("device_id"), max_len=128) or position_name,
        "is_simulated": device.get("is_simulated") is True or device_info.get("is_simulated") is True,
        "state": _safe_str(device.get("state"), max_len=64),
        "device_state": device_state,
        "flow_cell_connector": flow_cell_connector,
        "running": device.get("running") is True,
        "available_for_run": device.get("available_for_run") is True,
        "protocol_state": _safe_str(device.get("protocol_state"), max_len=64),
        "flow_cell": flow_cell,
        "temperature": _public_temperature(device.get("temperature"), device_info=device_info),
        "bias_voltage": _safe_float(device.get("bias_voltage")),
        "firmware_version": firmware_version,
        "current_protocol": _public_current_protocol(device.get("current_protocol")),
        "last_flow_cell_check": _public_last_flow_cell_check(device.get("last_flow_cell_check")),
        "last_hardware_check": _public_last_hardware_check(device.get("last_hardware_check")),
        "fake_or_demo_device": False,
    }


def _query_bool(query: dict[str, list[str]], key: str, default: bool = False) -> bool:
    values = query.get(key)
    if not values:
        return default
    text = str(values[0]).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def ont_get_route_response(path: str) -> tuple[int, dict[str, Any]] | None:
    """Return (status_code, payload) for host-agent ONT GET routes, or None if not matched."""
    parsed = urlparse(path)
    route_path = parsed.path.rstrip("/") or "/"
    query = parse_qs(parsed.query)

    # Runtime introspection (basecaller & analysis workflows)
    if route_path == "/ont/basecaller":
        return inspect_ont_basecaller_runtime()
    if route_path == "/ont/analysis-workflows":
        return inspect_ont_analysis_workflows()

    # Notifications
    if route_path == "/ont/notifications":
        return 200, list_ont_notifications()

    # Hardware checks
    if route_path == "/ont/hardware-checks":
        pos = (query.get("position") or [None])[0]
        return 200, list_ont_hardware_checks(position=pos)
    if route_path.startswith("/ont/hardware-checks/") and route_path.endswith("/report"):
        check_id = unquote(route_path.removeprefix("/ont/hardware-checks/").removesuffix("/report")).strip().rstrip("/")
        return ont_hardware_check_report(check_id)

    # Run-scoped routes (specific suffixes before bare /ont/runs/{id})
    if route_path.startswith("/ont/runs/"):
        rest = route_path.removeprefix("/ont/runs/")
        if rest.endswith("/live"):
            run_id = unquote(rest.removesuffix("/live")).strip().rstrip("/")
            if _query_bool(query, "include_channels", False):
                return 200, ont_run_live_stats(run_id, include_channels=True)
            return 200, ont_run_live_stats(run_id)
        if rest.endswith("/output-files"):
            run_id = unquote(rest.removesuffix("/output-files")).strip().rstrip("/")
            subpath = (query.get("subpath") or [None])[0]
            limit_raw = (query.get("limit") or [None])[0]
            try:
                limit_val = int(limit_raw) if limit_raw is not None else 200
            except ValueError:
                return 400, {"detail": "limit must be an integer", "fake_or_demo_devices": False}
            return browse_ont_run_output_files(run_id, subpath=subpath, limit=limit_val)
        if rest.endswith("/run-until"):
            run_id = unquote(rest.removesuffix("/run-until")).strip().rstrip("/")
            return get_ont_run_until(run_id)
        if rest.endswith("/report"):
            run_id = unquote(rest.removesuffix("/report")).strip().rstrip("/")
            fmt = str((query.get("format") or ["html"])[0]).strip().lower()
            pos = (query.get("position") or [None])[0]
            if pos:
                return ont_run_report(run_id, report_format=fmt, position=str(pos).strip())
            return ont_run_report(run_id, report_format=fmt)
        minknow_run_id = unquote(rest).strip()
        return 200, observe_ont_run(minknow_run_id)

    # Position-scoped routes that do not need full discover_ont_status()
    if route_path.startswith("/ont/positions/"):
        rest = route_path.removeprefix("/ont/positions/")
        if "/start-requests/" in rest:
            position, request_id = rest.split("/start-requests/", 1)
            try:
                return 200, read_start_receipt(unquote(position), unquote(request_id))
            except ValueError:
                return None
        if rest.endswith("/flow-cell-checks"):
            position = unquote(rest.removesuffix("/flow-cell-checks")).strip().rstrip("/")
            return list_ont_flow_cell_checks(position)
        if rest.endswith("/runs"):
            position = unquote(rest.removesuffix("/runs")).strip().rstrip("/")
            return list_ont_position_runs(position)
        if rest.endswith("/active-run/live"):
            position = unquote(rest.removesuffix("/active-run/live")).strip().rstrip("/")
            inc = _query_bool(query, "include_channels", False)
            return 200, ont_active_run_live_stats(position, include_channels=inc)
        if rest.endswith("/active-run/output-files"):
            position = unquote(rest.removesuffix("/active-run/output-files")).strip().rstrip("/")
            subpath = (query.get("subpath") or [None])[0]
            limit_raw = (query.get("limit") or [None])[0]
            try:
                limit_val = int(limit_raw) if limit_raw is not None else 200
            except ValueError:
                return 400, {"detail": "limit must be an integer", "fake_or_demo_devices": False}
            return browse_ont_active_run_output_files(position, subpath=subpath, limit=limit_val)
        if rest.endswith("/active-run/run-until"):
            position = unquote(rest.removesuffix("/active-run/run-until")).strip().rstrip("/")
            return get_ont_active_run_until(position)
        if rest.endswith("/output-directories"):
            position = unquote(rest.removesuffix("/output-directories")).strip().rstrip("/")
            return get_ont_position_output_directories(position)
        if rest.endswith("/analysis-state"):
            position = unquote(rest.removesuffix("/analysis-state")).strip().rstrip("/")
            return get_ont_position_analysis_state(position)
        if rest.endswith("/calibration"):
            position = unquote(rest.removesuffix("/calibration")).strip().rstrip("/")
            return get_ont_position_calibration(position)

    if route_path not in {"/ont/status", "/ont/positions"} and not route_path.startswith("/ont/positions/"):
        return None

    status = discover_ont_status()
    raw_devices = list(status.get("live_devices") or []) if isinstance(status, dict) else []
    devices = [projection for projection in (_public_ont_device(device) for device in raw_devices) if projection is not None]
    impl_status = status.get("implementation_status") if isinstance(status, dict) else "unknown"
    base = {
        "implementation_status": impl_status,
        "fake_or_demo_devices": False,
    }
    if route_path == "/ont/status":
        return 200, {
            **base,
            "host_info": _public_host_info(status.get("host_info") if isinstance(status, dict) else None),
            "disk_space": _public_disk_space(status.get("disk_space") if isinstance(status, dict) else None),
            "live_devices": devices,
            "message": (
                "MinKNOW device discovery is available."
                if impl_status == "configured"
                else "MinKNOW device discovery is unavailable."
            ),
        }
    if route_path == "/ont/positions":
        return 200, {**base, "positions": devices}

    if route_path.endswith("/protocol-options"):
        requested = unquote(route_path.removeprefix("/ont/positions/").removesuffix("/protocol-options")).strip().rstrip("/")
        kit = (query.get("kit") or [None])[0]
        basecalling_text = str((query.get("basecalling_enabled") or ["1"])[0]).strip().lower()
        basecalling_enabled = basecalling_text not in {"0", "false", "no", "off"}
        extra_kwargs: dict[str, Any] = {}
        expansion_raw = (query.get("expansion_kits") or [None])[0]
        if expansion_raw:
            extra_kwargs["expansion_kits"] = expansion_raw
        proto_raw = (query.get("protocol_id") or [None])[0]
        if proto_raw:
            extra_kwargs["protocol_id"] = proto_raw
        hours_raw = (query.get("run_hours") or [None])[0]
        if hours_raw is not None:
            try:
                extra_kwargs["run_hours"] = float(hours_raw)
            except ValueError:
                return 400, {"detail": "run_hours must be a number", "fake_or_demo_devices": False}
        result = discover_ont_protocol_options(
            requested,
            kit=kit,
            basecalling_enabled=basecalling_enabled,
            status=status,
            **extra_kwargs,
        )
        return (200, result) if result is not None else None

    requested = unquote(route_path.removeprefix("/ont/positions/")).strip()
    for device in devices:
        if str(device.get("position") or "") == requested:
            return 200, {**base, "position": device}
    return None


def ont_route_payload(path: str) -> dict[str, Any] | None:
    """Return host-agent ONT GET route payloads or None for unknown/not-found routes."""
    matched = ont_get_route_response(path)
    if matched is None:
        return None
    _status, body = matched
    return body


def ont_post_route_payload(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    route_path = urlparse(path).path.rstrip("/") or "/"

    # Top-level ONT actions
    if route_path == "/ont/validate-reference":
        return validate_ont_reference(payload)
    if route_path == "/ont/simulated-devices":
        return add_ont_simulated_device(payload)
    if route_path.startswith("/ont/simulated-devices/") and route_path.endswith("/remove"):
        name = unquote(route_path.removeprefix("/ont/simulated-devices/").removesuffix("/remove")).strip().rstrip("/")
        return remove_ont_simulated_device(name, payload)
    if route_path == "/ont/notifications/mark-read":
        return mark_ont_notifications_read(payload)
    if route_path == "/ont/admin/restart-device-admin":
        return restart_ont_device_admin_service(payload)
    if route_path.startswith("/ont/hardware-checks/") and route_path.endswith("/stop"):
        check_id = unquote(route_path.removeprefix("/ont/hardware-checks/").removesuffix("/stop")).strip().rstrip("/")
        return stop_ont_hardware_check(check_id, payload)

    # Position-scoped actions
    if route_path.startswith("/ont/positions/"):
        rest = route_path.removeprefix("/ont/positions/")
        if rest.endswith("/refresh"):
            position = unquote(rest.removesuffix("/refresh")).strip().rstrip("/")
            code, body = refresh_ont_position(position)
            if code == 200 and isinstance(body, dict) and isinstance(body.get("position"), dict):
                projected = _public_ont_device(body["position"])
                if projected is not None:
                    body = {**body, "position": projected}
            return code, body
        if rest.endswith("/restart"):
            position = unquote(rest.removesuffix("/restart")).strip().rstrip("/")
            return restart_ont_position(position, payload)
        if rest.endswith("/temperature"):
            position = unquote(rest.removesuffix("/temperature")).strip().rstrip("/")
            return set_ont_position_temperature(position, payload)
        if rest.endswith("/flow-cell-identity"):
            position = unquote(rest.removesuffix("/flow-cell-identity")).strip().rstrip("/")
            return set_ont_flow_cell_identity(position, payload)
        if rest.endswith("/flow-cell-wash"):
            position = unquote(rest.removesuffix("/flow-cell-wash")).strip().rstrip("/")
            return increment_ont_flow_cell_use_count(position, payload)
        if rest.endswith("/flow-cell-check"):
            position = unquote(rest.removesuffix("/flow-cell-check")).strip().rstrip("/")
            return begin_ont_flow_cell_check(position, payload)
        if rest.endswith("/hardware-check"):
            position = unquote(rest.removesuffix("/hardware-check")).strip().rstrip("/")
            return begin_ont_hardware_check(position, payload)
        if rest.endswith("/protocol-runs"):
            position = unquote(rest.removesuffix("/protocol-runs")).strip().rstrip("/")
            return start_ont_protocol(position, payload)
        for act in ("pause", "resume", "mux-scan", "stop"):
            suffix = f"/active-run/{act}"
            if rest.endswith(suffix):
                position = unquote(rest.removesuffix(suffix)).strip().rstrip("/")
                return ont_active_run_action(position, act, payload)
        if rest.endswith("/active-run/run-until"):
            position = unquote(rest.removesuffix("/active-run/run-until")).strip().rstrip("/")
            return update_ont_active_run_until(position, payload)
        if rest.endswith("/reads-directory"):
            position = unquote(rest.removesuffix("/reads-directory")).strip().rstrip("/")
            return set_ont_position_reads_directory(position, payload)
        if rest.endswith("/clear-history"):
            position = unquote(rest.removesuffix("/clear-history")).strip().rstrip("/")
            return clear_ont_protocol_history(position, payload)
        if rest.endswith("/log-note"):
            position = unquote(rest.removesuffix("/log-note")).strip().rstrip("/")
            return send_ont_position_log_note(position, payload)
        if rest.endswith("/dump-state"):
            position = unquote(rest.removesuffix("/dump-state")).strip().rstrip("/")
            return dump_ont_position_state(position, payload)
        if rest.endswith("/bias-voltage"):
            position = unquote(rest.removesuffix("/bias-voltage")).strip().rstrip("/")
            return set_ont_position_bias_voltage(position, payload)
        if rest.endswith("/sample-rate"):
            position = unquote(rest.removesuffix("/sample-rate")).strip().rstrip("/")
            return set_ont_position_sample_rate(position, payload)
        if rest.endswith("/reset-settings"):
            position = unquote(rest.removesuffix("/reset-settings")).strip().rstrip("/")
            return reset_ont_position_device_settings(position, payload)
        if rest.endswith("/analysis-state"):
            position = unquote(rest.removesuffix("/analysis-state")).strip().rstrip("/")
            return set_ont_position_analysis_state(position, payload)
        if rest.endswith("/simulated-flow-cell"):
            position = unquote(rest.removesuffix("/simulated-flow-cell")).strip().rstrip("/")
            return manage_ont_simulated_flow_cell(position, payload)

    # Run-scoped actions
    if route_path.startswith("/ont/runs/"):
        rest = route_path.removeprefix("/ont/runs/")
        if rest.endswith("/pause"):
            minknow_run_id = unquote(rest.removesuffix("/pause")).strip().rstrip("/")
            return pause_ont_protocol(minknow_run_id, payload)
        if rest.endswith("/resume"):
            minknow_run_id = unquote(rest.removesuffix("/resume")).strip().rstrip("/")
            return resume_ont_protocol(minknow_run_id, payload)
        if rest.endswith("/mux-scan"):
            minknow_run_id = unquote(rest.removesuffix("/mux-scan")).strip().rstrip("/")
            return trigger_ont_mux_scan(minknow_run_id, payload)
        if rest.endswith("/stop"):
            minknow_run_id = unquote(rest.removesuffix("/stop")).strip().rstrip("/")
            return stop_ont_protocol(minknow_run_id, payload)
        if rest.endswith("/run-until"):
            minknow_run_id = unquote(rest.removesuffix("/run-until")).strip().rstrip("/")
            return update_ont_run_until(minknow_run_id, payload)

    return None


def ont_delete_route_payload(path: str) -> tuple[int, dict[str, Any]] | None:
    route_path = urlparse(path).path.rstrip("/") or "/"
    if route_path.startswith("/ont/simulated-devices/"):
        name = unquote(route_path.removeprefix("/ont/simulated-devices/")).strip().rstrip("/")
        if name and "/" not in name:
            return remove_ont_simulated_device(name, {"confirm_remove": True})
    return None


class HostAgentHandler(BaseHTTPRequestHandler):
    server_version = "BMSHostAgent/0.2"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), fmt % args))

    def _send_json(self, status: int, payload: Any) -> None:
        raw = json.dumps(redact_value(payload), sort_keys=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        if not raw:
            return {}
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("request JSON must be an object")
        return parsed

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        ont_response = ont_get_route_response(self.path)
        if ont_response is not None:
            status, body = ont_response
            self._send_json(status, body)
            return
        if parsed.path.rstrip("/") in {"/health", "/api/host-agent/health"}:
            self._send_json(200, {"status": "healthy", "service": "bms-host-agent"})
            return
        self._send_json(404, {"detail": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        try:
            payload = self._read_json()
        except ValueError as exc:
            self._send_json(400, {"detail": str(exc)})
            return
        ont_payload = ont_post_route_payload(self.path, payload)
        if ont_payload is not None:
            status, body = ont_payload
            self._send_json(status, body)
            return
        self._send_json(404, {"detail": "not found"})

    def do_DELETE(self) -> None:  # noqa: N802
        ont_payload = ont_delete_route_payload(self.path)
        if ont_payload is not None:
            status, body = ont_payload
            self._send_json(status, body)
            return
        self._send_json(404, {"detail": "not found"})


def main() -> int:
    parser = argparse.ArgumentParser(description="BMS host-local ONT/MinKNOW bridge agent")
    parser.add_argument("--host", default=os.getenv("BMS_HOST_AGENT_BIND", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("BMS_HOST_AGENT_PORT", "18798")))
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), HostAgentHandler)
    print(f"bms-host-agent listening on http://{args.host}:{args.port}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
