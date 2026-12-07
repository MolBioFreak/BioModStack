"""MinKNOW API adapter for BioModStack ONT instrument discovery.

This module is intentionally a thin normalization layer around ONT's
``minknow_api`` package.  MinKNOW remains the hardware driver/control plane;
BioModStack consumes normalized device/run state and hands resulting files to
Nextflow analysis workflows.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
from typing import Any, Callable, Iterable

DEFAULT_MINKNOW_HOST = "localhost"
DEFAULT_MINKNOW_MANAGER_PORT = 9502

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


@dataclass(frozen=True)
class MinknowConnectionConfig:
    host: str = DEFAULT_MINKNOW_HOST
    port: int | None = DEFAULT_MINKNOW_MANAGER_PORT
    api_token: str | None = None
    client_cert_chain: bytes | None = None
    client_key: bytes | None = None

    @classmethod
    def from_env(cls) -> "MinknowConnectionConfig":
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
        return getattr(obj, name, default)
    except (AttributeError, TypeError):
        # minknow_api message wrappers raise TypeError for fields absent from
        # this MinKNOW release (e.g. GetFlowCellInfoResponse.sample_rate).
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
        except Exception:  # noqa: BLE001
            return False
    return _safe_get(obj, name) is not None


def _enum_name(obj: Any, field_name: str, value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    descriptor = _safe_get(obj, "DESCRIPTOR")
    try:
        field = descriptor.fields_by_name[field_name]
        enum_value = field.enum_type.values_by_number.get(int(value))
        return enum_value.name if enum_value is not None else None
    except Exception:  # noqa: BLE001
        return None


def _timestamp_seconds(ts: Any) -> int | None:
    if ts is None:
        return None
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        val = int(ts)
        return val if val > 0 else None
    secs = _safe_get(ts, "seconds")
    if isinstance(secs, (int, float)) and not isinstance(secs, bool) and int(secs) > 0:
        return int(secs)
    return None


def infer_ont_device_type(*, position_name: str | None, product_code: str | None, description: Any = None) -> str | None:
    """Best-effort ONT device type classification from MinKNOW metadata.

    MinKNOW positions are often named generically (for example ``X1``), so this
    function only classifies when metadata explicitly contains an expected token.
    Unknown is safer than pretending a device type.
    """
    haystack = " ".join(
        str(part).lower()
        for part in (position_name, product_code, description)
        if part is not None
    )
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
    has_flow_cell = bool(_safe_get(flow_cell_info, "has_flow_cell", False))
    raw_barcodes = _safe_get(flow_cell_info, "barcodes", [])
    barcodes: list[str] = []
    if raw_barcodes and not isinstance(raw_barcodes, (str, bytes)):
        try:
            barcodes = [str(item).strip() for item in raw_barcodes if str(item).strip()]
        except TypeError:
            barcodes = []
    return {
        "present": has_flow_cell,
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
    heatsink = asic = current = target = None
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


def _normalize_current_protocol(protocol_run: Any, *, purpose: str | None = None) -> dict[str, Any] | None:
    if protocol_run is None:
        return None
    run_id = _string_or_none(_safe_get(protocol_run, "run_id"))
    if not run_id:
        return None
    raw_state = _safe_get(protocol_run, "state")
    raw_phase = _safe_get(protocol_run, "phase")
    protocol_id = _string_or_none(_safe_get(protocol_run, "protocol_id"))
    user_info = _safe_get(protocol_run, "user_info")
    sample_id = _string_or_none(_safe_get(protocol_run, "sample_id")) or (
        _string_or_none(_safe_get(_safe_get(user_info, "sample_id"), "value")) if user_info is not None else None
    )
    experiment_group = _string_or_none(_safe_get(protocol_run, "experiment_group")) or (
        _string_or_none(_safe_get(_safe_get(user_info, "protocol_group_id"), "value")) if user_info is not None else None
    )
    pqc = _safe_get(protocol_run, "pqc_result") if _has_field(protocol_run, "pqc_result") else None
    pqc_result = (
        {
            "flow_cell_id": _string_or_none(_safe_get(pqc, "flow_cell_id")),
            "passed": bool(_safe_get(pqc, "passed", False)),
            "total_pore_count": int(_safe_get(pqc, "total_pore_count", 0) or 0),
        }
        if pqc is not None
        else None
    )
    hcr = _safe_get(protocol_run, "hardware_check_result") if _has_field(protocol_run, "hardware_check_result") else None
    hc_status = _enum_name(hcr, "status", _safe_get(hcr, "status")) if hcr is not None else None
    hw_result = (
        {
            "status": hc_status,
            "failure_reason": _enum_name(hcr, "failure_reason", _safe_get(hcr, "failure_reason")) or "NoError",
        }
        if hcr is not None and hc_status and hc_status != "NONE"
        else None
    )
    proto_lower = (protocol_id or "").lower()
    return {
        "run_id": run_id,
        "protocol_id": protocol_id,
        "purpose": purpose or _string_or_none(_safe_get(protocol_run, "purpose")),
        "state": _enum_name(protocol_run, "state", raw_state) or _string_or_none(raw_state),
        "phase": _enum_name(protocol_run, "phase", raw_phase) or _string_or_none(raw_phase),
        "can_pause": bool(_safe_get(protocol_run, "can_pause", False)),
        "can_trigger_mux_scan": bool(_safe_get(protocol_run, "can_trigger_mux_scan", False)),
        "sample_id": sample_id,
        "experiment_group": experiment_group,
        "started_at": _timestamp_seconds(_safe_get(protocol_run, "start_time")),
        "hardware_check_like": hw_result is not None or "hardware_check" in proto_lower or "hardware_validation" in proto_lower,
        "platform_qc_like": pqc_result is not None or "platform_qc" in proto_lower or "flowcell_check" in proto_lower,
        "pqc_result": pqc_result,
        "hardware_check_result": hw_result,
    }


def normalize_position(position: Any) -> dict[str, Any]:
    """Normalize one MinKNOW position to the safe multi-device discovery contract.

    Never includes host addresses, output paths, RPC ports, raw exception text,
    or gRPC client objects.
    """
    position_name = _string_or_none(_safe_get(position, "name"))
    state = _string_or_none(_safe_get(position, "state"))
    running = bool(_safe_get(position, "running", False))
    description = _safe_get(position, "description")
    position_device_type = _string_or_none(_safe_get(position, "device_type"))

    flow_cell: dict[str, Any] = normalize_flow_cell_info(None)
    device_id = position_name
    is_simulated = bool(_safe_get(position, "is_simulated", False))
    raw_device_type = position_device_type
    device_state_str: str | None = None
    flow_cell_connector: str | None = None
    firmware_version: list[dict[str, str]] = []
    temperature: dict[str, Any] | None = None
    bias_voltage: float | None = None
    current_protocol: dict[str, Any] | None = None
    acq_state: str | None = None
    connection_error = False

    try:
        connection = position.connect()
        sample_rate = None
        try:
            sample_rate = _safe_get(connection.device.get_sample_rate(), "sample_rate")
        except Exception:  # noqa: BLE001
            sample_rate = None
        flow_cell = normalize_flow_cell_info(connection.device.get_flow_cell_info(), sample_rate=sample_rate)

        can_set_temp = False
        try:
            dev_info = connection.device.get_device_info()
            device_id = _string_or_none(_safe_get(dev_info, "device_id")) or position_name
            is_simulated = bool(_safe_get(dev_info, "is_simulated", is_simulated))
            raw_dt = _safe_get(dev_info, "device_type")
            raw_device_type = _enum_name(dev_info, "device_type", raw_dt) or _string_or_none(raw_dt) or raw_device_type
            can_set_temp = bool(_safe_get(dev_info, "can_set_temperature", False))
            firmware_version = [
                {
                    "component": _string_or_none(_safe_get(item, "component")) or "",
                    "version": _string_or_none(_safe_get(item, "version")) or "",
                }
                for item in (_safe_get(dev_info, "firmware_version", []) or [])
                if _string_or_none(_safe_get(item, "component")) or _string_or_none(_safe_get(item, "version"))
            ]
        except Exception:  # noqa: BLE001
            pass

        try:
            ds = connection.device.get_device_state()
            device_state_str = _enum_name(ds, "device_state", _safe_get(ds, "device_state")) or _string_or_none(_safe_get(ds, "device_state"))
            flow_cell_connector = _enum_name(ds, "flow_cell_connector", _safe_get(ds, "flow_cell_connector")) or _string_or_none(_safe_get(ds, "flow_cell_connector"))
        except Exception:  # noqa: BLE001
            pass

        try:
            temp_resp = connection.device.get_temperature()
        except Exception:  # noqa: BLE001
            temp_resp = None
        fan_speed: int | None = None
        try:
            minion_dev = _safe_get(connection, "minion_device")
            if minion_dev is not None:
                rpm = _safe_get(minion_dev.get_fan_speed(), "rpm")
                if isinstance(rpm, (int, float)) and not isinstance(rpm, bool) and int(rpm) >= 0:
                    fan_speed = int(rpm)
        except Exception:  # noqa: BLE001
            fan_speed = None
        temperature = _normalize_temperature(temp_resp, can_set_temperature=can_set_temp, fan_speed=fan_speed)

        try:
            bias_voltage = _float_or_none(_safe_get(connection.device.get_bias_voltage(), "bias_voltage"))
        except Exception:  # noqa: BLE001
            bias_voltage = None

        try:
            acq = connection.acquisition.current_status()
            acq_state = _enum_name(acq, "status", _safe_get(acq, "status")) or _string_or_none(_safe_get(acq, "status"))
        except Exception:  # noqa: BLE001
            acq_state = None

        try:
            raw_current = connection.protocol.get_current_protocol_run()
            purpose = None
            try:
                purpose = _string_or_none(_safe_get(connection.protocol.get_protocol_purpose(), "purpose"))
            except Exception:  # noqa: BLE001
                purpose = None
            current_protocol = _normalize_current_protocol(raw_current, purpose=purpose)
        except Exception:  # noqa: BLE001
            current_protocol = None
    except Exception:  # noqa: BLE001 - preserve device discovery without leaking exception strings
        connection_error = True

    if not connection_error and str(acq_state or "").upper() == "READY" and current_protocol is None:
        running = False
    state = acq_state or state or "unknown"

    product_code = flow_cell.get("user_specified_product_code") or flow_cell.get("product_code")
    device_type = normalize_device_type(
        raw_device_type,
        position_name=position_name,
        product_code=product_code,
        description=description,
    )
    protocol_state = _string_or_none(_safe_get(position, "protocol_state"))
    if protocol_state is None:
        if current_protocol and current_protocol.get("state"):
            protocol_state = str(current_protocol["state"])
        elif not running and not connection_error:
            protocol_state = "PROTOCOL_IDLE"

    return {
        "position": position_name,
        "device_type": device_type,
        "device_id": device_id,
        "is_simulated": is_simulated,
        "state": state,
        "device_state": device_state_str,
        "flow_cell_connector": flow_cell_connector,
        "running": running,
        "available_for_run": bool((not running) and flow_cell.get("present") and not connection_error),
        "protocol_state": protocol_state,
        "flow_cell": flow_cell,
        "temperature": temperature,
        "bias_voltage": bias_voltage,
        "firmware_version": firmware_version,
        "current_protocol": current_protocol,
        "last_flow_cell_check": None,
        "last_hardware_check": None,
        "fake_or_demo_device": False,
    }


def _collect_host_info(manager: Any) -> dict[str, Any] | None:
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
        except Exception:  # noqa: BLE001
            pass

    adaptive_supported = False
    live_basecalling_supported = bool(basecaller_ver)
    if rpc is not None:
        try:
            features = rpc.get_basecaller_features()
            adaptive_supported = bool(_safe_get(features, "is_live_basecalling_with_adaptive_sampling_recommended", False))
            if adaptive_supported:
                live_basecalling_supported = True
        except Exception:  # noqa: BLE001
            pass

    if not any((minknow_ver, bream_ver, basecaller_ver, proto_cfg_ver, adaptive_supported)):
        return None
    return {
        "minknow_version": minknow_ver,
        "bream_version": bream_ver,
        "basecaller_version": basecaller_ver,
        "protocol_configuration_version": proto_cfg_ver,
        "live_basecalling_supported": live_basecalling_supported,
        "adaptive_sampling_supported": adaptive_supported,
    }


def _collect_disk_space(manager: Any) -> dict[str, Any] | None:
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
    except Exception:  # noqa: BLE001
        return None


def build_manager(config: MinknowConnectionConfig):
    """Construct ONT's MinKNOW Manager client lazily.

    Importing here keeps BioModStack usable on machines where ``minknow_api`` is
    not installed yet.
    """
    from minknow_api.manager import Manager  # type: ignore[import-not-found]

    return Manager(
        host=config.host,
        port=config.port,
        developer_api_token=config.api_token,
        client_certificate_chain=config.client_cert_chain,
        client_private_key=config.client_key,
    )


def discover_minknow_devices(
    *,
    config: MinknowConnectionConfig | None = None,
    manager_factory: Callable[[MinknowConnectionConfig], Any] | None = None,
) -> dict[str, Any]:
    """Return browser-safe MinKNOW position/device discovery status for BMS.

    This projection deliberately excludes fake devices, raw client objects, host
    addresses, raw filesystem paths, RPC ports, and exception text.
    """
    config = config or MinknowConnectionConfig.from_env()
    manager_factory = manager_factory or build_manager
    try:
        manager = manager_factory(config)
        positions: Iterable[Any] = manager.flow_cell_positions()
        devices = [normalize_position(position) for position in positions]
        devices.sort(key=_device_sort_key)
        return {
            "implementation_status": MINKNOW_STATUS_CONFIGURED,
            "host_info": _collect_host_info(manager),
            "disk_space": _collect_disk_space(manager),
            "live_devices": devices,
            "fake_or_demo_devices": False,
            "message": "MinKNOW device discovery is available.",
        }
    except ModuleNotFoundError as exc:
        if exc.name and exc.name.startswith("minknow_api"):
            return {
                "implementation_status": MINKNOW_STATUS_CLIENT_MISSING,
                "host_info": None,
                "disk_space": None,
                "live_devices": [],
                "fake_or_demo_devices": False,
                "message": "minknow_api is not installed in this runtime.",
            }
        raise
    except PermissionError:
        return {
            "implementation_status": MINKNOW_STATUS_AUTH_ERROR,
            "host_info": None,
            "disk_space": None,
            "live_devices": [],
            "fake_or_demo_devices": False,
            "message": "MinKNOW authentication is unavailable.",
        }
    except Exception:  # noqa: BLE001 - manager connection errors vary by grpc/minknow_api version
        return {
            "implementation_status": MINKNOW_STATUS_UNREACHABLE,
            "host_info": None,
            "disk_space": None,
            "live_devices": [],
            "fake_or_demo_devices": False,
            "message": "MinKNOW discovery is unavailable.",
        }
