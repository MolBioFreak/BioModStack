#!/usr/bin/env python3
"""Safe live MinKNOW 6.10.3 simulated flow-cell probe.

Connects to the local MinKNOW manager (via ``scripts/lib/ont_minknow_host.py``
or ``minknow_api`` directly), inspects all positions, enforces strict safety
guards so real physical MinION/Mk1D/PromethION positions are NEVER touched,
and exercises ``debug.connect_flow_cell``, ``device.get_flow_cell_info``
readback, read-only protocol/device inspection, and
``debug.disconnect_flow_cell`` on a simulated position (default ``MS00000``).
Prints structured JSON proof to stdout.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time
from typing import Any

SCHEMA_VERSION = "biomodstack.minknow_sim_probe.v1"

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load_host_helpers():
    try:
        from scripts.lib import ont_minknow_host as host_mod  # type: ignore[import-not-found]

        return host_mod
    except Exception:
        return None


def _safe_get(obj: Any, attr: str, default: Any = None) -> Any:
    if obj is None:
        return default
    try:
        return getattr(obj, attr)
    except Exception:
        return default


def _enum_name(value: Any) -> str:
    if value is None:
        return "unknown"
    return str(getattr(value, "name", value))


def _summarize_position(pos: Any) -> dict[str, Any]:
    return {
        "name": str(_safe_get(pos, "name", "")),
        "state": _enum_name(_safe_get(pos, "state")),
        "running": bool(_safe_get(pos, "running", False)),
        "is_simulated": bool(_safe_get(pos, "is_simulated", False)),
        "device_type": _enum_name(_safe_get(pos, "device_type")),
    }


def _summarize_flow_cell(fc: Any, host_mod: Any) -> dict[str, Any]:
    if host_mod is not None and hasattr(host_mod, "normalize_flow_cell_info"):
        norm = host_mod.normalize_flow_cell_info(fc)
        norm = dict(norm)
        norm["asic_id_str"] = str(_safe_get(fc, "asic_id_str", "") or "") or None
        norm["has_flow_cell"] = bool(_safe_get(fc, "has_flow_cell", norm.get("present", False)))
        return norm
    has_fc = bool(_safe_get(fc, "has_flow_cell", False))
    return {
        "present": has_fc,
        "has_flow_cell": has_fc,
        "flow_cell_id": str(_safe_get(fc, "flow_cell_id", "") or "") or None,
        "product_code": str(_safe_get(fc, "product_code", "") or "") or None,
        "asic_id_str": str(_safe_get(fc, "asic_id_str", "") or "") or None,
        "channel_count": int(_safe_get(fc, "channel_count", 0) or 0),
        "wells_per_channel": int(_safe_get(fc, "wells_per_channel", 0) or 0),
        "use_count": int(_safe_get(fc, "use_count", 0) or 0),
    }


def _build_manager(host: str, port: int, api_token: str | None, host_mod: Any):
    if host_mod is not None and hasattr(host_mod, "MinknowHostConfig") and hasattr(host_mod, "build_manager"):
        cfg = host_mod.MinknowHostConfig(host=host, port=port, api_token=api_token)
        return host_mod.build_manager(cfg), "scripts.lib.ont_minknow_host.build_manager"
    from minknow_api.manager import Manager  # type: ignore[import-not-found]

    return Manager(host=host, port=port, developer_api_token=api_token), "minknow_api.manager.Manager"


def _find_position(manager: Any, name: str) -> Any | None:
    for pos in manager.flow_cell_positions():
        if str(_safe_get(pos, "name", "")) == name:
            return pos
    return None


def _wait_for_position_running(manager: Any, name: str, timeout_s: float = 30.0) -> Any:
    deadline = time.monotonic() + timeout_s
    last_pos = None
    while time.monotonic() < deadline:
        pos = _find_position(manager, name)
        if pos is not None:
            last_pos = pos
            if bool(_safe_get(pos, "running", False)):
                return pos
        time.sleep(0.5)
    raise TimeoutError(
        f"Simulated position {name!r} did not reach running state within {timeout_s}s (last={_summarize_position(last_pos) if last_pos else None})"
    )


def _wait_for_flow_cell_state(
    connection: Any, host_mod: Any, *, expected_present: bool, timeout_s: float = 15.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_fc: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last_fc = _summarize_flow_cell(connection.device.get_flow_cell_info(), host_mod)
        if bool(last_fc.get("present")) is expected_present:
            return last_fc
        time.sleep(0.25)
    return last_fc


def run_probe(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    host_mod = _load_host_helpers()
    api_token = os.environ.get("BMS_ONT_MINKNOW_API_TOKEN") or None
    result: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "ok": False,
        "host": args.host,
        "port": args.port,
        "requested_position": args.position,
        "safety_policy": "simulated_positions_only_never_touch_physical_hardware",
    }

    try:
        manager, connector_used = _build_manager(args.host, args.port, api_token, host_mod)
    except Exception as exc:
        result["error"] = f"Failed to connect to MinKNOW manager: {type(exc).__name__}: {exc}"
        return 2, result

    result["connector"] = connector_used
    version = manager.rpc.get_version_info()
    result["minknow_version"] = {
        "minknow": str(_safe_get(_safe_get(version, "minknow"), "full", "")),
        "bream": str(_safe_get(version, "bream", "")),
        "basecaller": str(_safe_get(version, "basecaller_build_version", "")),
        "protocol_configuration": str(_safe_get(version, "protocol_configuration", "")),
    }

    positions_before = list(manager.flow_cell_positions())
    physical_before = [_summarize_position(p) for p in positions_before if not bool(_safe_get(p, "is_simulated", False))]
    simulated_before = [_summarize_position(p) for p in positions_before if bool(_safe_get(p, "is_simulated", False))]
    physical_names = {entry["name"] for entry in physical_before}

    result["positions_observed"] = {
        "physical_untouched": physical_before,
        "simulated_before": simulated_before,
    }

    # Safety guard 0: Refuse immediately if requested name matches any physical device
    if args.position in physical_names:
        result["error"] = f"SAFETY ABORT: requested position {args.position!r} is a real physical device!"
        return 3, result

    # Pick an existing simulated position if requested or available, else create simulated MinION
    target_pos = None
    target_name = args.position
    created_by_probe = False
    if args.position:
        candidate = _find_position(manager, args.position)
        if candidate is not None:
            if not bool(_safe_get(candidate, "is_simulated", False)):
                result["error"] = f"SAFETY ABORT: position {args.position!r} has is_simulated=False!"
                return 3, result
            target_pos = candidate
    elif simulated_before:
        target_name = simulated_before[0]["name"]
        target_pos = _find_position(manager, target_name)

    if target_pos is None:
        if not args.create_if_missing:
            result["error"] = "No simulated position available and --no-create was specified."
            return 4, result
        target_name = target_name or "MS00000"
        if target_name in physical_names:
            result["error"] = f"SAFETY ABORT: target name {target_name!r} collides with physical device!"
            return 3, result
        from minknow_api import manager_pb2  # type: ignore[import-not-found]

        manager.add_simulated_device(name=target_name, type=manager_pb2.SIMULATED_MINION)
        created_by_probe = True
        target_pos = _wait_for_position_running(manager, target_name, timeout_s=args.timeout)

    connected_fc_by_probe = False
    cleaned_up = False
    try:
        # Safety guard 1: manager-level is_simulated MUST be True
        if not bool(_safe_get(target_pos, "is_simulated", False)):
            raise RuntimeError(f"SAFETY ABORT: manager reports is_simulated=False for {target_name!r}")
        if str(_safe_get(target_pos, "name", "")) in physical_names:
            raise RuntimeError(f"SAFETY ABORT: {target_name!r} is in physical_names set")

        connection = target_pos.connect()

        # Safety guard 2: device-level get_device_info().is_simulated MUST be True
        dev_info = connection.device.get_device_info()
        dev_is_simulated = bool(_safe_get(dev_info, "is_simulated", False))
        if not dev_is_simulated:
            raise RuntimeError(
                f"SAFETY ABORT: device.get_device_info().is_simulated is False for {target_name!r}"
            )

        # Safety guard 3: Do not disturb an actively running protocol on a pre-existing simulated position
        try:
            active_run = connection.protocol.get_current_protocol_run()
            active_run_id = str(_safe_get(active_run, "run_id", "") or "").strip()
        except Exception:
            active_run_id = ""
        if active_run_id:
            raise RuntimeError(
                f"SAFETY ABORT: simulated position {target_name!r} has an active protocol run {active_run_id!r}"
            )

        dev_type_raw = _safe_get(dev_info, "device_type")
        try:
            from minknow_api import device_pb2  # type: ignore[import-not-found]

            dev_type_name = device_pb2.GetDeviceInfoResponse.DeviceType.Name(int(dev_type_raw))
        except Exception:
            dev_type_name = _enum_name(dev_type_raw)
        result["target_position"] = {
            "name": target_name,
            "created_by_probe": created_by_probe,
            "is_simulated_manager": True,
            "is_simulated_device": dev_is_simulated,
            "device_id": str(_safe_get(dev_info, "device_id", "")),
            "device_type": dev_type_name,
        }

        # Step 1: Ensure clean disconnected baseline on the simulated position.
        # Newly spawned simulated MinION positions asynchronously auto-attach a default
        # simulated flow cell (~1s after startup); let that settle before disconnecting.
        if created_by_probe:
            _wait_for_flow_cell_state(connection, host_mod, expected_present=True, timeout_s=3.5)
        pre_reset_fc = _summarize_flow_cell(connection.device.get_flow_cell_info(), host_mod)
        result["steps"] = {"pre_reset_flow_cell": pre_reset_fc}
        connection.debug.disconnect_flow_cell()
        initial_fc = _wait_for_flow_cell_state(connection, host_mod, expected_present=False, timeout_s=15.0)
        time.sleep(0.5)
        initial_fc = _summarize_flow_cell(connection.device.get_flow_cell_info(), host_mod)
        result["steps"]["initial_flow_cell"] = initial_fc

        # Step 2: Connect simulated flow cell via debug.connect_flow_cell
        connect_req: dict[str, Any] = {
            "flow_cell_id": args.flow_cell_id,
            "product_code": args.product_code,
        }
        if args.asic_id:
            connect_req["asic_id_str"] = args.asic_id
        connection.debug.connect_flow_cell(**connect_req)
        connected_fc_by_probe = True
        after_connect_fc = _wait_for_flow_cell_state(connection, host_mod, expected_present=True, timeout_s=15.0)
        deadline = time.monotonic() + 15.0
        while (
            time.monotonic() < deadline
            and (
                not bool(after_connect_fc.get("present"))
                or after_connect_fc.get("flow_cell_id") != args.flow_cell_id
                or after_connect_fc.get("product_code") != args.product_code
            )
        ):
            time.sleep(0.25)
            after_connect_fc = _summarize_flow_cell(connection.device.get_flow_cell_info(), host_mod)

        # Step 3: Read-only RPC verification while simulated flow cell is attached
        dev_state_raw = _safe_get(connection.device.get_device_state(), "device_state")
        try:
            from minknow_api import device_pb2 as _dpb2  # type: ignore[import-not-found]

            device_state = _dpb2.GetDeviceStateResponse.DeviceState.Name(int(dev_state_raw))
        except Exception:
            device_state = _enum_name(dev_state_raw)
        sample_rate = int(_safe_get(connection.device.get_sample_rate(), "sample_rate", 0) or 0)
        protocols = list(connection.protocol.list_protocols().protocols)

        # Step 4: Disconnect simulated flow cell via debug.disconnect_flow_cell
        connection.debug.disconnect_flow_cell()
        connected_fc_by_probe = False
        after_disconnect_fc = _wait_for_flow_cell_state(connection, host_mod, expected_present=False)

        verified_present = bool(after_connect_fc.get("present"))
        verified_fc_id = after_connect_fc.get("flow_cell_id") == args.flow_cell_id
        verified_product = after_connect_fc.get("product_code") == args.product_code
        verified_absent = not bool(after_disconnect_fc.get("present"))

        result["steps"] = {
            "pre_reset_flow_cell": pre_reset_fc,
            "initial_flow_cell": initial_fc,
            "connect_flow_cell": {
                "requested": connect_req,
                "rpc_ok": True,
                "observed": after_connect_fc,
                "verified_present": verified_present,
                "verified_flow_cell_id": verified_fc_id,
                "verified_product_code": verified_product,
            },
            "readonly_rpc_checks": {
                "device_state": device_state,
                "sample_rate_hz": sample_rate,
                "available_protocol_count": len(protocols),
            },
            "disconnect_flow_cell": {
                "rpc_ok": True,
                "observed": after_disconnect_fc,
                "verified_absent": verified_absent,
            },
        }
        result["ok"] = bool(verified_present and verified_fc_id and verified_product and verified_absent)
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if connected_fc_by_probe:
            try:
                pos_cleanup = _find_position(manager, target_name)
                if pos_cleanup is not None and bool(_safe_get(pos_cleanup, "is_simulated", False)):
                    pos_cleanup.connect().debug.disconnect_flow_cell()
            except Exception:
                pass
        if created_by_probe and not args.keep_simulated:
            try:
                pos_cleanup = _find_position(manager, target_name)
                if pos_cleanup is not None and bool(_safe_get(pos_cleanup, "is_simulated", False)):
                    manager.remove_simulated_device(name=target_name)
                    cleaned_up = True
            except Exception as exc:
                result["cleanup_warning"] = f"Failed to remove simulated position {target_name}: {exc}"

    if "target_position" in result:
        result["target_position"]["cleaned_up"] = cleaned_up
    positions_after = list(manager.flow_cell_positions())
    result["positions_observed"]["physical_after"] = [
        _summarize_position(p) for p in positions_after if not bool(_safe_get(p, "is_simulated", False))
    ]
    result["positions_observed"]["simulated_after"] = [
        _summarize_position(p) for p in positions_after if bool(_safe_get(p, "is_simulated", False))
    ]
    return (0 if result["ok"] else 1), result


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Safely probe local MinKNOW 6.10.x simulated flow-cell attach/detach (never touches physical devices)."
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("BMS_ONT_MINKNOW_HOST", "localhost").strip() or "localhost",
        help="MinKNOW manager host (default: BMS_ONT_MINKNOW_HOST or localhost).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("BMS_ONT_MINKNOW_PORT", "9502").strip() or "9502"),
        help="MinKNOW manager gRPC port (default: BMS_ONT_MINKNOW_PORT or 9502).",
    )
    parser.add_argument(
        "--position",
        default="MS00000",
        help="Simulated position name to probe or create (default: MS00000).",
    )
    parser.add_argument("--flow-cell-id", default="FAZ00000", help="Simulated flow cell ID to attach.")
    parser.add_argument("--product-code", default="FLO-MIN114", help="Simulated flow cell product code.")
    parser.add_argument("--asic-id", default=None, help="Optional simulated ASIC ID string (omitted by default so MinKNOW assigns one valid for the simulated device).")
    parser.add_argument(
        "--no-create",
        dest="create_if_missing",
        action="store_false",
        help="Fail instead of creating a temporary simulated MinION if none exists.",
    )
    parser.add_argument(
        "--keep-simulated",
        action="store_true",
        help="Keep the simulated position if this script created it (default: remove cleanly on exit).",
    )
    parser.add_argument("--timeout", type=float, default=30.0, help="Startup timeout in seconds.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    rc, payload = run_probe(args)
    print(json.dumps(payload, indent=2, sort_keys=True))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
