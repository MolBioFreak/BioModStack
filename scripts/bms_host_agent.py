#!/usr/bin/env python3
"""Host-local BioModStack ONT/MinKNOW bridge daemon.

Exposes narrow localhost HTTP endpoints used by the socket-free BMS API to
discover and control local Oxford Nanopore Mk1D / MinKNOW instrumentation.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from lib.native_diagnostics import redact_text
from lib.ont_minknow_host import begin_hardware_check as begin_ont_hardware_check
from lib.ont_minknow_host import discover_status as discover_ont_status
from lib.ont_minknow_host import observe_run as observe_ont_run
from lib.ont_minknow_host import protocol_options as discover_ont_protocol_options
from lib.ont_minknow_host import refresh_position as refresh_ont_position
from lib.ont_minknow_host import restart_position as restart_ont_position
from lib.ont_minknow_host import run_live_stats as ont_run_live_stats
from lib.ont_minknow_host import start_protocol as start_ont_protocol
from lib.ont_minknow_host import stop_protocol as stop_ont_protocol
from lib.ont_start_receipts import read_start_receipt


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


def _public_ont_device(device: dict[str, Any]) -> dict[str, Any] | None:
    """Return the host-agent's safe browser/API status projection for Mk1D only."""
    if str(device.get("device_type") or "").strip().lower() != "mk1d":
        return None
    raw_flow_cell = device.get("flow_cell")
    flow_cell = raw_flow_cell if isinstance(raw_flow_cell, dict) else {}
    return {
        "position": str(device.get("position") or "").strip() or "Mk1D position",
        "device_type": "mk1d",
        "state": device.get("state"),
        "running": device.get("running") is True,
        "available_for_run": device.get("available_for_run") is True,
        "flow_cell": {"present": flow_cell.get("present") is True},
        "fake_or_demo_device": False,
    }


def ont_route_payload(path: str) -> dict[str, Any] | None:
    """Return host-agent ONT route payloads or None for unknown/not-found routes."""
    parsed = urlparse(path)
    route_path = parsed.path.rstrip("/") or "/"
    if route_path.startswith("/ont/positions/") and "/start-requests/" in route_path:
        position, request_id = route_path.removeprefix("/ont/positions/").split("/start-requests/", 1)
        try:
            return read_start_receipt(unquote(position), unquote(request_id))
        except ValueError:
            return None
    if route_path.startswith("/ont/runs/") and route_path.endswith("/live"):
        return ont_run_live_stats(
            unquote(route_path.removeprefix("/ont/runs/").removesuffix("/live")).strip().rstrip("/")
        )
    if route_path.startswith("/ont/runs/"):
        minknow_run_id = unquote(route_path.removeprefix("/ont/runs/")).strip()
        return observe_ont_run(minknow_run_id)
    if route_path not in {"/ont/status", "/ont/positions"} and not route_path.startswith("/ont/positions/"):
        return None

    status = discover_ont_status()
    raw_devices = list(status.get("live_devices") or []) if isinstance(status, dict) else []
    devices = [
        projection
        for projection in (_public_ont_device(device) for device in raw_devices)
        if projection is not None
    ]
    base = {
        "implementation_status": status.get("implementation_status") if isinstance(status, dict) else "unknown",
        "fake_or_demo_devices": False,
    }
    if route_path == "/ont/status":
        return {
            **base,
            "live_devices": devices,
            "message": (
                "Mk1D discovery is available."
                if base["implementation_status"] == "configured"
                else "Mk1D discovery is unavailable."
            ),
        }
    if route_path == "/ont/positions":
        return {**base, "positions": devices}

    if route_path.endswith("/protocol-options"):
        requested = (
            unquote(route_path.removeprefix("/ont/positions/").removesuffix("/protocol-options")).strip().rstrip("/")
        )
        query = parse_qs(parsed.query)
        kit = (query.get("kit") or [None])[0]
        basecalling_text = str((query.get("basecalling_enabled") or ["1"])[0]).strip().lower()
        basecalling_enabled = basecalling_text not in {"0", "false", "no", "off"}
        return discover_ont_protocol_options(
            requested,
            kit=kit,
            basecalling_enabled=basecalling_enabled,
            status=status,
        )

    requested = unquote(route_path.removeprefix("/ont/positions/")).strip()
    for device in devices:
        if str(device.get("position") or "") == requested:
            return {**base, "position": device}
    return None


def ont_post_route_payload(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    route_path = urlparse(path).path.rstrip("/") or "/"
    if route_path.startswith("/ont/positions/") and route_path.endswith("/hardware-check"):
        position = unquote(route_path.removeprefix("/ont/positions/").removesuffix("/hardware-check")).strip().rstrip("/")
        return begin_ont_hardware_check(position, payload)
    if route_path.startswith("/ont/positions/") and route_path.endswith("/refresh"):
        position = unquote(route_path.removeprefix("/ont/positions/").removesuffix("/refresh")).strip().rstrip("/")
        return refresh_ont_position(position)
    if route_path.startswith("/ont/positions/") and route_path.endswith("/restart"):
        position = unquote(route_path.removeprefix("/ont/positions/").removesuffix("/restart")).strip().rstrip("/")
        return restart_ont_position(position, payload)
    if route_path.startswith("/ont/positions/") and route_path.endswith("/protocol-runs"):
        position = unquote(route_path.removeprefix("/ont/positions/").removesuffix("/protocol-runs")).strip().rstrip("/")
        return start_ont_protocol(position, payload)
    if route_path.startswith("/ont/runs/") and route_path.endswith("/stop"):
        minknow_run_id = unquote(route_path.removeprefix("/ont/runs/").removesuffix("/stop")).strip().rstrip("/")
        return stop_ont_protocol(minknow_run_id, payload)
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
        ont_payload = ont_route_payload(self.path)
        if ont_payload is not None:
            self._send_json(200, ont_payload)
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
