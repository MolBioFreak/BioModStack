"""Contract tests for ONT device status, Mk1D reconnect auth/socket, host-agent timeouts, and state mapping."""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import urllib.error
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parent.parent
SCRIPTS_ROOT = REPO_ROOT / "scripts"
for _p in (API_ROOT, SCRIPTS_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import bms_host_agent  # noqa: E402
from lib import ont_minknow_host  # noqa: E402
from routers import ont_devices  # noqa: E402
from services import host_agent_client, ont_device_control  # noqa: E402
from services.mk1d_reconnect import request_mk1d_reconnect  # noqa: E402


def test_literal_host_booleans_and_not_configured_status() -> None:
    raw = {"position": "X1", "device_type": "mk1d", "running": "false", "available_for_run": 1, "flow_cell": {"present": "true"}}
    for projected in (ont_device_control._public_mk1d_device(raw), bms_host_agent._public_ont_device(raw)):
        assert projected is not None
        assert projected["running"] is False and projected["available_for_run"] is False and projected["flow_cell"]["present"] is False

    app = FastAPI()
    app.include_router(ont_devices.router, prefix="/api/ont")
    resp = TestClient(app).get("/api/ont/devices/status")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["implementation_status"] == "not_configured" and payload["live_devices"] == [] and payload["fake_or_demo_devices"] is False


def test_device_status_sorting_redaction_and_timeout_diagnostics(monkeypatch) -> None:
    monkeypatch.setenv("BMS_ONT_MINKNOW_ENABLED", "1")
    monkeypatch.setattr(ont_device_control, "host_agent_enabled", lambda: True)
    monkeypatch.setattr(
        ont_device_control,
        "get_ont_status",
        lambda: {
            "implementation_status": "configured",
            "minknow": {"host": "PRIVATE-HOST", "output_directories": {"reads": "/private/output"}},
            "disk_space": {"filesystem_id": "/dev/nvme0n1p1", "mount_path": "/private/mount", "bytes_available": 500, "bytes_capacity": 1000, "bytes_used": 500, "recommended_for_stopping": False, "recommended_for_alert": False},
            "live_devices": [
                {"position": "PRO-001", "device_type": "promethion", "available_for_run": True},
                {"position": "MN-10002", "device_type": "mk1b", "available_for_run": True},
                {"position": "MD-105428", "device_type": "mk1d", "available_for_run": True, "rpc_ports": {"secure": 9502}, "connection_error": "grpc /private/secret"},
            ],
            "fake_or_demo_devices": False,
        },
    )
    payload = ont_device_control.get_device_control_status()
    assert [d["position"] for d in payload["live_devices"]] == ["MD-105428", "MN-10002", "PRO-001"]
    rendered = str(payload)
    for secret in ("PRIVATE-HOST", "/private/output", "/private/mount", "/dev/nvme0n1p1", "9502", "connection_error"):
        assert secret not in rendered

    monkeypatch.setattr(
        ont_device_control,
        "get_ont_status",
        lambda: (_ for _ in ()).throw(host_agent_client.HostAgentTimeoutError(url="http://127.0.0.1:18798/ont/status", timeout=10.0)),
    )
    timeout_payload = ont_device_control.get_device_control_status()
    assert timeout_payload["implementation_status"] == "host_agent_timeout" and "18798" not in str(timeout_payload)


def test_manual_mk1d_reconnect_auth_and_socket_permissions(monkeypatch, tmp_path: Path, request) -> None:
    app = FastAPI()
    app.include_router(ont_devices.router, prefix="/api/ont")
    monkeypatch.setenv("BMS_MK1D_RECONNECT_LOCAL_PROXY_SECRET", "local-bms-web-secret")
    monkeypatch.setattr(ont_devices.ont_device_control, "reconnect_mk1d", lambda: {"connected": False})
    trusted = TestClient(app, client=("127.0.0.1", 50000), headers={"X-BMS-MK1D-Reconnect-Proxy-Secret": "local-bms-web-secret"})
    for bad in (None, {"confirm_reconnect": False}, {"confirm_reconnect": 1}, {"confirm_reconnect": "true"}, {"confirm_reconnect": True, "command": "x"}):
        assert trusted.post("/api/ont/devices/reconnect", json=bad).status_code == 422
    assert trusted.post("/api/ont/devices/reconnect", json={"confirm_reconnect": True}).status_code == 202

    forged = TestClient(app, client=("127.0.0.1", 50000), headers={"X-Forwarded-For": "127.0.0.1", "X-BMS-MK1D-Reconnect-Proxy-Secret": "forged"})
    remote = TestClient(app, client=("100.64.0.4", 50000), headers={"X-BMS-MK1D-Reconnect-Proxy-Secret": "local-bms-web-secret"})
    assert forged.post("/api/ont/devices/reconnect", json={"confirm_reconnect": True}).status_code == 401
    assert remote.post("/api/ont/devices/reconnect", json={"confirm_reconnect": True}).status_code == 401

    directory_fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    request.addfinalizer(lambda: os.close(directory_fd))
    sock_path = Path(f"/proc/self/fd/{directory_fd}/mk1d-reconnect.sock")
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(sock_path))
    os.chown(sock_path, os.geteuid(), os.getegid())
    os.chmod(sock_path, 0o660)
    listener.listen(1)

    def _serve() -> None:
        conn, _ = listener.accept()
        with conn:
            conn.sendall(b'{"schema":"bms.mk1d-reconnect-receipt.v1","receipt_id":"test","status":"completed","minknow":"already_active","host_agent_recreate":"requested","host_agent_health":"verified"}')

    worker = threading.Thread(target=_serve)
    worker.start()
    monkeypatch.setenv("BMS_MK1D_RECONNECT_SOCKET", str(sock_path))
    try:
        receipt = request_mk1d_reconnect()
    finally:
        worker.join(timeout=2)
        listener.close()
    assert sock_path.stat().st_mode & 0o777 == 0o660 and receipt["status"] == "completed"


def test_host_agent_timeouts_state_mappings_and_fail_closed_guards(monkeypatch) -> None:
    # 1. Host-agent client enforces >=10s timeout and distinguishes TimeoutError vs ConnectionRefusedError
    seen: list[tuple[str, float]] = []
    class _Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps({"implementation_status": "configured", "live_devices": []}).encode()

    monkeypatch.setenv("BMS_HOST_AGENT_URL", "http://127.0.0.1:18798")
    monkeypatch.delenv("BMS_HOST_AGENT_TIMEOUT_SECONDS", raising=False)
    monkeypatch.setattr(host_agent_client.urllib.request, "urlopen", lambda req, timeout=None: (seen.append((req.full_url, float(timeout))), _Resp())[1])
    host_agent_client.get_ont_status()
    host_agent_client.get_ont_position("MD-105428")
    assert seen == [("http://127.0.0.1:18798/ont/status", 10.0), ("http://127.0.0.1:18798/ont/positions/MD-105428", 10.0)]

    monkeypatch.setattr(host_agent_client.urllib.request, "urlopen", lambda req, timeout=None: (_ for _ in ()).throw(urllib.error.URLError(TimeoutError("timed out"))))
    with pytest.raises(host_agent_client.HostAgentTimeoutError):
        host_agent_client.get_ont_status()
    monkeypatch.setattr(host_agent_client.urllib.request, "urlopen", lambda req, timeout=None: (_ for _ in ()).throw(urllib.error.URLError(ConnectionRefusedError("refused"))))
    with pytest.raises(RuntimeError) as exc_info:
        host_agent_client.get_ont_status()
    assert not isinstance(exc_info.value, TimeoutError)

    # 2. Hardware check stream timeout capped <= 0.25s; unconfirmed hardware_check & stop fail closed before touching MinKNOW
    hw_timeouts: list[float] = []
    ont_minknow_host._latest_hardware_checks_by_position(NS(hardware_check=NS(stream_hardware_check_results=lambda count=10, _timeout=2.0: (hw_timeouts.append(float(_timeout)), iter([]))[1])))
    assert len(hw_timeouts) == 1 and hw_timeouts[0] <= 0.25

    monkeypatch.setattr(ont_minknow_host, "build_manager", lambda _c: (_ for _ in ()).throw(AssertionError("must not connect")))
    for bad in ({}, {"confirm_start": False}, {"confirm_start": "true"}, {"confirm_start": 1}):
        assert ont_minknow_host.begin_hardware_check("MD-105428", bad)[0] == 400
    for bad in (False, "true", 1, None):
        assert ont_minknow_host.stop_protocol("run-1", {"confirm_stop": bad})[0] == 400

    # 3. Protobuf enum normalization + finite state mapping + acquisition state vs service running
    class _EnumRun:
        DESCRIPTOR = NS(fields_by_name={"state": NS(enum_type=NS(values_by_number={2: NS(name="PROTOCOL_STATE_RUNNING")}))})
        run_id = "run-enum"
        state = 2
    assert ont_minknow_host.normalize_protocol_run(_EnumRun())["state"] == "PROTOCOL_STATE_RUNNING"

    for raw_state, expected in (("PROTOCOL_STATE_RUNNING", "active"), ("PROTOCOL_STATE_COMPLETED", "completed"), ("error_recovery_pending", "unknown")):
        monkeypatch.setattr(ont_minknow_host, "discover_status", lambda rs=raw_state: {
            "implementation_status": ont_minknow_host.MINKNOW_STATUS_CONFIGURED,
            "live_devices": [{"running": False, "current_protocol": {}, "protocol_runs": [{"run_id": "r1", "state": rs}], "acquisition_runs": []}],
        })
        assert ont_minknow_host.observe_run("r1")["status"] == expected

    for acq_state, expected_running in (("READY", False), ("PROCESSING", True), ("UNKNOWN", True)):
        conn = NS(
            device=NS(get_sample_rate=lambda: {"sample_rate": 5000}, get_flow_cell_info=lambda: {"has_flow_cell": True}, get_device_info=lambda: {"device_type": "MINION_MK1D"}, get_device_state=lambda: {}),
            instance=NS(get_output_directories=lambda: {"output": "/reads"}),
            acquisition=NS(current_status=lambda: {"status": acq_state}),
            protocol=NS(get_current_protocol_run=lambda: (_ for _ in ()).throw(RuntimeError("idle"))),
        )
        pos = ont_minknow_host.normalize_position(NS(name="MD-test", state="running", running=True, connect=lambda: conn))
        assert pos["running"] is expected_running and pos["available_for_run"] is (not expected_running)
