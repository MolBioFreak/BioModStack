"""Comprehensive Backend & Host-Agent parity test suite for ONT MinKNOW integration.

Covers both host-agent layers (ont_minknow_host, ont_minknow_telemetry, bms_host_agent)
and backend API/service layers (ont_device_control, ont_run_control, ont_devices, ont_runs).
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parent.parent
SCRIPTS_ROOT = REPO_ROOT / "scripts"

for _path in (API_ROOT, SCRIPTS_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import bms_host_agent  # noqa: E402
import database  # noqa: E402
from database import Base, OntInstrumentRun, OntInstrumentRunEvent  # noqa: E402
from lib import ont_minknow_host as host  # noqa: E402
from lib import ont_minknow_telemetry as telemetry  # noqa: E402
from migrations.add_ont_instrument_run_ledger import migrate as migrate_ont_ledger  # noqa: E402
from migrations.add_ont_protocol_preflight import migrate as migrate_ont_preflight  # noqa: E402
from migrations.add_ont_terminal_artifact_manifests import migrate as migrate_ont_terminal_manifests  # noqa: E402
from migrations.sqlite_sha256 import register_sqlite_sha256  # noqa: E402
from routers import ont_devices, ont_runs  # noqa: E402
from services import ont_device_control, ont_minknow_client, ont_run_control  # noqa: E402


# ---------------------------------------------------------------------------
# Shared fixtures & helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def durable_parity_ledger(monkeypatch, tmp_path: Path):
    """Isolated SQLite ledger + start receipt dir for every test."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg_state"))
    db_path = tmp_path / "ont-parity-ledger.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        poolclass=NullPool,
        json_serializer=database._canonical_sqlite_json,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _register_sqlite_funcs(dbapi_connection, _connection_record) -> None:
        register_sqlite_sha256(dbapi_connection)
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async def _create_schema() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_create_schema())
    migrate_ont_ledger(str(db_path))
    migrate_ont_preflight(str(db_path))
    migrate_ont_terminal_manifests(str(db_path))
    factory = sessionmaker(engine, class_=ont_run_control.AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(ont_run_control, "async_session", factory)
    yield
    asyncio.run(engine.dispose())


def _build_api_client() -> TestClient:
    app = FastAPI()
    app.include_router(ont_devices.router, prefix="/api/ont")
    app.include_router(ont_runs.router, prefix="/api/ont")
    return TestClient(app)


async def _seed_run(
    *,
    run_id: str = "ont-run-parity-1",
    position_id: str = "MD-105428",
    minknow_run_id: str | None = "mnk-run-parity-1",
    state: str = "running",
    kit: str = "SQK-RBK114-24",
    sample_id: str = "sample-A",
    experiment_group: str = "exp-group-1",
    output_directories: dict[str, str] | None = None,
    output_files: dict[str, list[str]] | None = None,
    armed_payload: dict[str, Any] | None = None,
) -> str:
    now = ont_run_control._utc_now()
    files = output_files or {"fastq": [], "pod5": [], "bam": []}
    async with ont_run_control.async_session() as session:
        session.add(
            OntInstrumentRun(
                id=run_id,
                position_id=position_id,
                minknow_run_id=minknow_run_id,
                state=state,
                observed_at=now,
                observed_generation=1,
                sample_id=sample_id,
                experiment_group=experiment_group,
                kit=kit,
                output_directories=output_directories or {"output": "/tmp/minknow-out"},
                output_files=files,
                handoff_ready=False,
                last_minknow_payload={"source": "seed"},
            )
        )
        session.add(
            OntInstrumentRunEvent(
                id=f"ev-{run_id}-1",
                run_id=run_id,
                event_type="preflight_armed" if armed_payload else "status_observed",
                state=state,
                observed_at=now,
                observed_generation=1,
                minknow_payload=armed_payload or {"source": "seed"},
                output_files=files,
            )
        )
        await session.commit()
    return run_id


def _make_fake_position(
    name: str,
    *,
    device_type: str = "MINION_MK1D",
    is_simulated: bool = False,
    has_flow_cell: bool = True,
    flow_cell_id: str = "FAX12345",
    product_code: str = "FLO-MIN114",
    has_adapter: bool = False,
    adapter_id: str = "",
    channel_count: int = 512,
    sample_rate: int = 5000,
    temp_kind: str = "minion",
    fan_rpm: int | None = 2400,
    bias_voltage: float = -195.0,
    acq_status: str = "READY",
    current_protocol: Any = None,
    output_dir: str = "/var/lib/minknow/data",
    pqc_runs: list[Any] | None = None,
) -> Any:
    if temp_kind == "promethion":
        temp_obj = NS(
            target_temperature=NS(value=37.0),
            promethion=NS(flowcell_temperature=NS(value=36.9), chamber_temperature=NS(value=34.2)),
            HasField=lambda f: f == "promethion",
        )
    else:
        temp_obj = NS(
            target_temperature=NS(value=35.0),
            minion=NS(heatsink_temperature=NS(value=35.0), asic_temperature=NS(value=35.2)),
            HasField=lambda f: f == "minion",
        )

    fc_info = NS(
        has_flow_cell=has_flow_cell,
        is_ctc=False,
        has_adapter=has_adapter,
        adapter_id=adapter_id,
        flow_cell_id=flow_cell_id,
        user_specified_flow_cell_id="",
        product_code=product_code,
        user_specified_product_code="",
        sample_rate=sample_rate,
        channel_count=channel_count,
        wells_per_channel=4,
        use_count=1,
        use_count_limit=4,
        barcode_kit="",
        barcodes=[],
        asic_version="IA02D",
    )
    dev_info = NS(
        device_id=name,
        device_type=device_type,
        is_simulated=is_simulated,
        max_channel_count=channel_count,
        max_wells_per_channel=4,
        can_set_temperature=True,
        digitisation=8192,
        firmware_version=[NS(component="FPGA", version="2.0.3")],
    )
    dev_state = NS(device_state="DEVICE_READY", flow_cell_connector="FCC_MINION_MK1")

    pqc_map = {r.run_id: r for r in (pqc_runs or [])}

    def get_current_proto():
        if current_protocol is None:
            raise RuntimeError("No current protocol")
        return current_protocol

    def list_proto_runs(**_kwargs):
        return NS(run_ids=list(pqc_map.keys()))

    def get_run_info(run_id: str):
        if run_id in pqc_map:
            return pqc_map[run_id]
        raise KeyError(run_id)

    connection = NS(
        device=NS(
            get_sample_rate=lambda: NS(sample_rate=sample_rate),
            get_flow_cell_info=lambda: fc_info,
            get_device_info=lambda: dev_info,
            get_device_state=lambda: dev_state,
            get_temperature=lambda: temp_obj,
            get_bias_voltage=lambda: NS(bias_voltage=bias_voltage),
        ),
        minion_device=NS(get_fan_speed=lambda: NS(rpm=fan_rpm)) if fan_rpm is not None else None,
        instance=NS(get_output_directories=lambda: NS(output=output_dir, reads=f"{output_dir}/reads", log="/var/log/minknow")),
        acquisition=NS(current_status=lambda: NS(status=acq_status), list_acquisition_runs=lambda: NS(run_ids=[])),
        protocol=NS(
            get_current_protocol_run=get_current_proto,
            get_protocol_purpose=lambda: NS(purpose="sequencing"),
            list_protocol_runs=list_proto_runs,
            get_run_info=get_run_info,
        ),
    )
    return NS(
        name=name,
        state="STATE_RUNNING",
        running=True,
        is_simulated=is_simulated,
        description=NS(rpc_ports=NS(secure=9503)),
        connect=lambda: connection,
    )


# ---------------------------------------------------------------------------
# 1. Multi-Device Discovery, Sorting, Host Info & Path-Free Disk Space
# ---------------------------------------------------------------------------


def test_multi_device_discovery_sorting_host_info_and_path_free_disk_space(monkeypatch) -> None:
    pqc_run = NS(
        run_id="pqc-run-1",
        protocol_id="checks/platform_qc:FLO-MIN114",
        state="PROTOCOL_COMPLETED",
        start_time=NS(seconds=1700000100),
        end_time=NS(seconds=1700000400),
        flow_cell=NS(flow_cell_id="FAX12345", product_code="FLO-MIN114"),
        pqc_result=NS(flow_cell_id="FAX12345", passed=True, total_pore_count=1420),
        HasField=lambda f: f == "pqc_result",
    )
    hw_msg = NS(
        hardware_check_result=NS(
            hardware_check_id="hc-latest-1",
            state="HARDWARE_CHECK_SUCCEEDED",
            start_time=NS(seconds=1700000010),
            end_time=NS(seconds=1700000090),
            hardware_check_script_data=NS(
                progress_percent=100,
                progress_eta_seconds=0,
                overall_result=True,
                position_check_results=[
                    NS(
                        position_id="MD-105428",
                        device_type="MINION_MK1D",
                        hardware_check_result=NS(status="PASSED", failure_reason="NoError"),
                        adapter_id="",
                    )
                ],
            ),
        )
    )
    positions = [
        _make_fake_position("PRO-1A", device_type="PROMETHION", product_code="FLO-PRO114M", channel_count=3000, temp_kind="promethion", fan_rpm=None),
        _make_fake_position("MS90001", device_type="MINION", is_simulated=True, product_code="FLO-MIN114"),
        _make_fake_position("FLG-B1", device_type="MINION", has_adapter=True, adapter_id="ADF9876", product_code="FLO-FLG114", channel_count=126),
        _make_fake_position("MD-105428", device_type="MINION_MK1D", flow_cell_id="FAX12345", pqc_runs=[pqc_run]),
        _make_fake_position("CUSTOM-01", device_type="CUSTOM_DEV_TYPE"),
    ]

    fake_rpc = NS(
        get_version_info=lambda: NS(
            minknow=NS(full="6.10.22"),
            bream="8.10.20",
            basecaller_connected_version="7.13.13",
            protocol_configuration="6.11.1",
        ),
        get_basecaller_features=lambda: NS(is_live_basecalling_with_adaptive_sampling_recommended=True),
        get_disk_space_info=lambda: NS(
            filesystem_disk_space_info=[
                NS(
                    filesystem_id="/dev/nvme0n1p1",
                    mount_path="/var/lib/minknow/data",
                    file_types_stored=["reads"],
                    bytes_capacity=1_000_000_000_000,
                    bytes_available=400_000_000_000,
                    recommend_stop=False,
                    recommend_alert=True,
                )
            ]
        ),
    )
    fake_manager = NS(
        flow_cell_positions=lambda: positions,
        rpc=fake_rpc,
        hardware_check=NS(stream_hardware_check_results=lambda count=10, _timeout=2.0: iter([hw_msg])),
    )

    # Host-agent raw discovery + bms_host_agent /ont/status + backend /api/ont/devices/status
    host_raw = host.discover_status(manager_factory=lambda _c: fake_manager)
    assert host_raw["implementation_status"] == "configured"
    # Host sorts by device rank (mk1d -> mk1b non-sim -> mk1b sim -> promethion -> unknown)
    assert [d["position"] for d in host_raw["live_devices"]] == [
        "MD-105428",
        "FLG-B1",
        "MS90001",
        "PRO-1A",
        "CUSTOM-01",
    ]
    assert host_raw["live_devices"][0]["last_flow_cell_check"]["total_pore_count"] == 1420
    assert host_raw["live_devices"][0]["last_hardware_check"]["run_id"] == "hc-latest-1"

    monkeypatch.setattr(bms_host_agent, "discover_ont_status", lambda: host_raw)
    agent_status = bms_host_agent.ont_route_payload("/ont/status")
    assert agent_status is not None

    monkeypatch.setenv("BMS_ONT_MINKNOW_ENABLED", "1")
    monkeypatch.setenv("BMS_HOST_AGENT_URL", "http://127.0.0.1:8798")
    monkeypatch.setattr(ont_device_control, "get_ont_status", lambda: agent_status)

    client = _build_api_client()
    resp = client.get("/api/ont/devices/status")
    assert resp.status_code == 200
    body = resp.json()

    # Backend sorts primary (mk1d/mk1b/mk1c) non-simulated first, then primary simulated, then non-primary.
    assert [d["position"] for d in body["live_devices"]] == [
        "FLG-B1",
        "MD-105428",
        "MS90001",
        "CUSTOM-01",
        "PRO-1A",
    ]
    by_pos = {d["position"]: d for d in body["live_devices"]}
    assert by_pos["MD-105428"]["device_type"] == "mk1d"
    assert by_pos["MD-105428"]["temperature"]["heatsink"] == 35.0
    assert by_pos["MD-105428"]["temperature"]["fan_speed"] == 2400
    assert by_pos["MD-105428"]["bias_voltage"] == -195.0
    assert by_pos["MD-105428"]["firmware_version"] == [{"component": "FPGA", "version": "2.0.3"}]
    assert by_pos["MD-105428"]["last_flow_cell_check"]["passed"] is True
    assert by_pos["MD-105428"]["last_hardware_check"]["overall_result"] is True
    assert by_pos["FLG-B1"]["flow_cell"]["has_adapter"] is True
    assert by_pos["FLG-B1"]["flow_cell"]["adapter_id"] == "ADF9876"
    assert by_pos["FLG-B1"]["flow_cell"]["channel_count"] == 126
    assert by_pos["MS90001"]["is_simulated"] is True
    assert by_pos["PRO-1A"]["device_type"] == "promethion"
    assert by_pos["PRO-1A"]["temperature"]["current"] == 36.9
    assert by_pos["CUSTOM-01"]["device_type"] == "unknown"  # unknown devices are never dropped!

    assert body["host_info"] == {
        "minknow_version": "6.10.22",
        "bream_version": "8.10.20",
        "basecaller_version": "7.13.13",
        "protocol_configuration_version": "6.11.1",
        "live_basecalling_supported": True,
        "adaptive_sampling_supported": True,
    }
    assert body["disk_space"] == {
        "bytes_available": 400_000_000_000,
        "bytes_capacity": 1_000_000_000_000,
        "bytes_used": 600_000_000_000,
        "recommended_for_stopping": False,
        "recommended_for_alert": True,
    }
    # Security: no mount paths, device nodes, host dirs, or RPC ports ever leak.
    for secret in ("/var/lib/minknow", "/var/log/minknow", "/dev/nvme0n1p1", "9503", "rpc_ports"):
        assert secret not in resp.text

    # Direct client module also produces safe multi-device status + disk_space + host_info.
    direct = ont_minknow_client.discover_minknow_devices(manager_factory=lambda _c: fake_manager)
    assert direct["implementation_status"] == "configured"
    assert len(direct["live_devices"]) == 5
    assert direct["host_info"]["minknow_version"] == "6.10.22"
    assert direct["disk_space"]["bytes_used"] == 600_000_000_000
    assert "/var/lib/minknow" not in str(direct) and "/dev/nvme0n1p1" not in str(direct)


# ---------------------------------------------------------------------------
# 2. Device Controls: Temperature, Flow-Cell Identity, Wash, Restart, Refresh, Simulated
# ---------------------------------------------------------------------------


def test_device_controls_temperature_identity_wash_restart_refresh_and_simulated(monkeypatch) -> None:
    client = _build_api_client()

    # --- Host-agent unit checks ---
    temp_calls: list[float] = []
    fc_id_calls: list[str] = []
    fc_pc_calls: list[str] = []
    wash_calls: list[bool] = []
    reset_calls: list[tuple[list[str], bool]] = []
    sim_added: list[tuple[str, Any]] = []
    sim_removed: list[str] = []

    fc_state = {"use_count": 1, "user_fc_id": "", "user_pc": ""}

    def _get_fc():
        return NS(
            has_flow_cell=True,
            flow_cell_id="FAX001",
            user_specified_flow_cell_id=fc_state["user_fc_id"],
            product_code="FLO-MIN114",
            user_specified_product_code=fc_state["user_pc"],
            use_count=fc_state["use_count"],
            use_count_limit=4,
            sample_rate=5000,
            channel_count=512,
        )

    def _set_fc_id(*, id: str):
        fc_id_calls.append(id)
        fc_state["user_fc_id"] = id

    def _set_fc_pc(*, code: str):
        fc_pc_calls.append(code)
        fc_state["user_pc"] = code

    def _inc_wash():
        wash_calls.append(True)
        fc_state["use_count"] += 1

    fake_conn = NS(
        device=NS(
            set_temperature=lambda *, temperature: temp_calls.append(temperature),
            get_temperature=lambda: NS(
                target_temperature=NS(value=temp_calls[-1] if temp_calls else 35.0),
                minion=NS(heatsink_temperature=NS(value=34.8), asic_temperature=NS(value=35.1)),
                HasField=lambda f: f == "minion",
            ),
            get_device_info=lambda: NS(can_set_temperature=True),
            get_sample_rate=lambda: NS(sample_rate=5000),
            get_flow_cell_info=_get_fc,
            set_user_specified_flow_cell_id=_set_fc_id,
            set_user_specified_product_code=_set_fc_pc,
            increment_flow_cell_use_count=_inc_wash,
        ),
        minion_device=NS(get_fan_speed=lambda: NS(rpm=2600)),
    )
    fake_pos = NS(name="MD-105428", connect=lambda: fake_conn)
    fake_mgr = NS(
        flow_cell_positions=lambda: [fake_pos],
        reset_position=lambda *, positions, force=False: reset_calls.append((list(positions), force)),
        add_simulated_device=lambda *, name, type: sim_added.append((name, type)),
        remove_simulated_device=lambda *, name: sim_removed.append(name),
    )
    mgr_factory = lambda _cfg: fake_mgr

    # Temperature host validation & execution
    assert host.set_position_temperature("MD-105428", {"temperature": 14.9}, manager_factory=mgr_factory)[0] == 400
    assert host.set_position_temperature("MD-105428", {"temperature": 45.1}, manager_factory=mgr_factory)[0] == 400
    assert host.set_position_temperature("MD-105428", {"temperature": True}, manager_factory=mgr_factory)[0] == 400
    code, body = host.set_position_temperature("MD-105428", {"temperature": 37.5}, manager_factory=mgr_factory)
    assert code == 200 and body["temperature"]["target"] == 37.5 and body["temperature"]["fan_speed"] == 2600
    assert temp_calls == [37.5]

    # Flow cell identity host validation & execution
    assert host.set_flow_cell_identity("MD-105428", {}, manager_factory=mgr_factory)[0] == 400
    assert host.set_flow_cell_identity("MD-105428", {"flow_cell_id": "../bad"}, manager_factory=mgr_factory)[0] == 400
    code, body = host.set_flow_cell_identity(
        "MD-105428", {"flow_cell_id": "CUSTOM-FC-01", "product_code": "FLO-MIN114"}, manager_factory=mgr_factory
    )
    assert code == 200
    assert body["flow_cell"]["user_specified_flow_cell_id"] == "CUSTOM-FC-01"
    assert body["flow_cell"]["user_specified_product_code"] == "FLO-MIN114"
    assert fc_id_calls == ["CUSTOM-FC-01"] and fc_pc_calls == ["FLO-MIN114"]

    # Flow cell wash host validation & execution
    for bad in ({}, {"confirm_increment": False}, {"confirm_increment": "true"}, {"confirm_increment": 1}):
        assert host.increment_flow_cell_use_count("MD-105428", bad, manager_factory=mgr_factory)[0] == 400
    code, body = host.increment_flow_cell_use_count("MD-105428", {"confirm_increment": True}, manager_factory=mgr_factory)
    assert code == 200 and body["flow_cell"]["use_count"] == 2 and wash_calls == [True]

    # Restart host validation & force flag
    assert host.restart_position("MD-105428", {"confirm_restart": False}, manager_factory=mgr_factory)[0] == 400
    code, body = host.restart_position("MD-105428", {"confirm_restart": True, "force": True}, manager_factory=mgr_factory)
    assert code == 202 and body["accepted"] is True and reset_calls == [(["MD-105428"], True)]

    # Simulated devices host add/remove + bms_host_agent DELETE route
    assert host.add_simulated_device({"device_type": "invalid"}, manager_factory=mgr_factory)[0] == 400
    code, body = host.add_simulated_device({"device_type": "minion", "name": "MS12345"}, manager_factory=mgr_factory)
    assert code == 201 and body == {"name": "MS12345", "device_type": "minion", "added": True, "fake_or_demo_devices": False}
    assert host.remove_simulated_device("MS12345", {"confirm_remove": False}, manager_factory=mgr_factory)[0] == 400
    code, body = host.remove_simulated_device("MS12345", {"confirm_remove": True}, manager_factory=mgr_factory)
    assert code == 200 and body == {"name": "MS12345", "removed": True, "fake_or_demo_devices": False}
    assert sim_removed == ["MS12345"]

    monkeypatch.setattr(
        bms_host_agent,
        "remove_ont_simulated_device",
        lambda name, payload: (200, {"name": name, "removed": payload.get("confirm_remove") is True, "fake_or_demo_devices": False}),
    )
    assert bms_host_agent.ont_delete_route_payload("/ont/simulated-devices/MS12345") == (
        200,
        {"name": "MS12345", "removed": True, "fake_or_demo_devices": False},
    )

    # --- Backend FastAPI routes ---
    host_calls: list[tuple[str, str, Any]] = []

    def fake_host_request(method: str, path: str, payload: Any = None, *, query=None, timeout=None):
        host_calls.append((method, path, payload))
        if path.endswith("/temperature"):
            return {"position": "MD-105428", "temperature": {"current": 35.0, "target": payload["temperature"], "can_set_temperature": True, "fan_speed": 2500}}
        if path.endswith("/flow-cell-identity"):
            return {"position": "MD-105428", "flow_cell": {"present": True, "user_specified_flow_cell_id": payload.get("flow_cell_id"), "user_specified_product_code": payload.get("product_code")}}
        if path.endswith("/flow-cell-wash"):
            return {"position": "MD-105428", "flow_cell": {"present": True, "use_count": 3, "use_count_limit": 4}}
        if path.endswith("/restart"):
            return {"action": "restart", "position": "MD-105428", "accepted": True, "detail": "Reset requested."}
        if path.endswith("/refresh"):
            return {"position": {"position": "MD-105428", "device_type": "mk1d", "flow_cell": {"present": True, "flow_cell_id": "FAX001"}, "output_directories": {"reads": "/secret/out"}}}
        if path == "/ont/simulated-devices":
            return {"name": payload.get("name") or "MS55555", "device_type": payload["device_type"], "added": True}
        if path == "/ont/simulated-devices/MS55555/remove":
            return {"name": "MS55555", "removed": True}
        raise AssertionError(f"unexpected host call: {method} {path}")

    monkeypatch.setattr(ont_run_control, "request_host_agent", fake_host_request)
    monkeypatch.setattr(ont_device_control, "request_host_agent", fake_host_request)

    # API temperature validation & happy path
    assert client.post("/api/ont/positions/MD-105428/temperature", json={"temperature": 14.5}).status_code == 422
    assert client.post("/api/ont/positions/MD-105428/temperature", json={"temperature": 46.0}).status_code == 422
    assert client.post("/api/ont/positions/MD-105428/temperature", json={"temperature": True}).status_code == 422
    r_temp = client.post("/api/ont/positions/MD-105428/temperature", json={"temperature": 37.0})
    assert r_temp.status_code == 200 and r_temp.json()["temperature"]["target"] == 37.0

    # API flow-cell-identity validation & happy path
    assert client.post("/api/ont/positions/MD-105428/flow-cell-identity", json={}).status_code == 422
    r_fc = client.post("/api/ont/positions/MD-105428/flow-cell-identity", json={"flow_cell_id": "USER-FC1", "product_code": "FLO-MIN114"})
    assert r_fc.status_code == 200 and r_fc.json()["flow_cell"]["user_specified_flow_cell_id"] == "USER-FC1"

    # API flow-cell-wash strict confirmation
    for bad in ({}, {"confirm_increment": False}, {"confirm_increment": "true"}, {"confirm_increment": 1}):
        assert client.post("/api/ont/positions/MD-105428/flow-cell-wash", json=bad).status_code == 422
    r_wash = client.post("/api/ont/positions/MD-105428/flow-cell-wash", json={"confirm_increment": True})
    assert r_wash.status_code == 200 and r_wash.json()["flow_cell"]["use_count"] == 3

    # API restart with force=True
    r_restart = client.post("/api/ont/positions/MD-105428/restart", json={"confirm_restart": True, "force": True})
    assert r_restart.status_code == 200 and r_restart.json()["accepted"] is True
    assert ("POST", "/ont/positions/MD-105428/restart", {"confirm_restart": True, "force": True}) in host_calls

    # API refresh strips internal paths
    r_refresh = client.post("/api/ont/positions/MD-105428/refresh")
    assert r_refresh.status_code == 200 and r_refresh.json()["position"]["flow_cell"]["flow_cell_id"] == "FAX001"
    assert "/secret/out" not in r_refresh.text

    # API simulated devices add & delete
    assert client.post("/api/ont/devices/simulated", json={"device_type": "gridion"}).status_code == 422
    assert client.post("/api/ont/devices/simulated", json={"device_type": "minion", "name": "../bad"}).status_code == 422
    r_sim_add = client.post("/api/ont/devices/simulated", json={"device_type": "p2", "name": "MS55555"})
    assert r_sim_add.status_code == 201 and r_sim_add.json()["added"] is True and r_sim_add.json()["name"] == "MS55555"
    r_sim_del = client.delete("/api/ont/devices/simulated/MS55555")
    assert r_sim_del.status_code == 200 and r_sim_del.json() == {"name": "MS55555", "removed": True, "fake_or_demo_devices": False}


# ---------------------------------------------------------------------------
# 3. Flow Cell Check & Hardware Check (Start, Fallback, Stop, List, Report)
# ---------------------------------------------------------------------------


def test_flow_cell_check_and_hardware_check_end_to_end(monkeypatch) -> None:
    client = _build_api_client()

    # --- Host-agent Flow Cell Check (direct begin_platform_qc AND find_protocol fallback) ---
    started_proto_args: list[str] = []

    def _make_pqc_mgr(*, has_direct_pqc: bool):
        pqc_run = NS(
            run_id="pqc-hist-1",
            protocol_id="checks/platform_qc:FLO-MIN114",
            state="PROTOCOL_COMPLETED",
            start_time=NS(seconds=1700001000),
            end_time=NS(seconds=1700001300),
            flow_cell=NS(flow_cell_id="FAX777", product_code="FLO-MIN114"),
            pqc_result=NS(flow_cell_id="FAX777", passed=True, total_pore_count=1510),
            HasField=lambda f: f == "pqc_result",
        )
        proto_ns = NS(
            get_current_protocol_run=lambda: (_ for _ in ()).throw(RuntimeError("none")),
            start_protocol=lambda *, identifier, args: started_proto_args.append(identifier) or NS(run_id="pqc-fallback-run"),
            list_protocol_runs=lambda **_kw: NS(run_ids=["pqc-hist-1"]),
            get_run_info=lambda *, run_id: pqc_run,
        )
        if has_direct_pqc:
            proto_ns.begin_platform_qc = lambda: NS(run_id="pqc-direct-run")
        conn = NS(
            device=NS(get_flow_cell_info=lambda: NS(has_flow_cell=True, flow_cell_id="FAX777", product_code="FLO-MIN114")),
            protocol=proto_ns,
        )
        return NS(flow_cell_positions=lambda: [NS(name="MD-105428", connect=lambda: conn)])

    assert host.begin_flow_cell_check("MD-105428", {"confirm_start": False})[0] == 400
    code, body = host.begin_flow_cell_check("MD-105428", {"confirm_start": True}, manager_factory=lambda _c: _make_pqc_mgr(has_direct_pqc=True))
    assert code == 201 and body["run_id"] == "pqc-direct-run" and body["flow_cell_id"] == "FAX777"

    monkeypatch.setattr(host, "_protocols_module", lambda: NS(find_protocol=lambda _conn, **_kw: "checks/platform_qc:FLO-MIN114"))
    code, body = host.begin_flow_cell_check("MD-105428", {"confirm_start": True}, manager_factory=lambda _c: _make_pqc_mgr(has_direct_pqc=False))
    assert code == 201 and body["run_id"] == "pqc-fallback-run" and started_proto_args == ["checks/platform_qc:FLO-MIN114"]

    code, hist = host.list_flow_cell_checks("MD-105428", manager_factory=lambda _c: _make_pqc_mgr(has_direct_pqc=True))
    assert code == 200 and len(hist["checks"]) == 1 and hist["checks"][0]["total_pore_count"] == 1510

    # --- Host-agent Hardware Check (fallback, stop, list with position filter, report) ---
    stopped_ids: list[str] = []
    hc_items = [
        NS(
            hardware_check_result=NS(
                hardware_check_id="hc-1",
                state="HARDWARE_CHECK_SUCCEEDED",
                start_time=NS(seconds=200),
                end_time=NS(seconds=260),
                hardware_check_script_data=NS(
                    progress_percent=100,
                    progress_eta_seconds=0,
                    overall_result=True,
                    position_check_results=[
                        NS(position_id="MD-105428", device_type="MINION_MK1D", hardware_check_result=NS(status="PASSED", failure_reason="NoError"), adapter_id=""),
                    ],
                ),
            )
        ),
        NS(
            hardware_check_result=NS(
                hardware_check_id="hc-2",
                state="HARDWARE_CHECK_RUNNING",
                start_time=NS(seconds=300),
                end_time=NS(seconds=0),
                hardware_check_script_data=NS(
                    progress_percent=45,
                    progress_eta_seconds=90,
                    overall_result=False,
                    position_check_results=[
                        NS(position_id="MN-2", device_type="MINION", hardware_check_result=NS(status="IN_PROGRESS", failure_reason="NoError"), adapter_id="ADF1"),
                    ],
                ),
            )
        ),
    ]
    fake_hc_mgr = NS(
        hardware_check=NS(
            start_hardware_check=lambda *, position_ids: (_ for _ in ()).throw(RuntimeError("legacy fallback")),
            stop_hardware_check=lambda *, hardware_check_id: stopped_ids.append(hardware_check_id),
            stream_hardware_check_results=lambda count=20, _timeout=2.0: iter(hc_items),
            generate_hardware_check_report=lambda *, hardware_check_id, _timeout=15.0: iter([
                NS(report_data='{"hardware_check_id":"'),
                NS(report_data=f'{hardware_check_id}","passed":true}}'),
            ]),
        ),
        flow_cell_positions=lambda: [
            NS(name="MD-105428", connect=lambda: NS(protocol=NS(begin_hardware_check=lambda: NS(run_id="hc-proto-fallback"))))
        ],
    )
    code, body = host.begin_hardware_check("MD-105428", {"confirm_start": True}, manager_factory=lambda _c: fake_hc_mgr)
    assert code == 201 and body["hardware_check_id"] == "hc-proto-fallback"

    assert host.stop_hardware_check("hc-2", {"confirm_stop": False}, manager_factory=lambda _c: fake_hc_mgr)[0] == 400
    code, body = host.stop_hardware_check("hc-2", {"confirm_stop": True}, manager_factory=lambda _c: fake_hc_mgr)
    assert code == 202 and body["accepted"] is True and stopped_ids == ["hc-2"]

    listed_all = host.list_hardware_checks(manager_factory=lambda _c: fake_hc_mgr)
    assert [c["hardware_check_id"] for c in listed_all["hardware_checks"]] == ["hc-2", "hc-1"]
    assert listed_all["hardware_checks"][0]["overall_result"] is None  # still running!
    assert listed_all["hardware_checks"][1]["overall_result"] is True
    listed_pos = host.list_hardware_checks(position="MD-105428", manager_factory=lambda _c: fake_hc_mgr)
    assert [c["hardware_check_id"] for c in listed_pos["hardware_checks"]] == ["hc-1"]

    code, report = host.hardware_check_report("hc-1", manager_factory=lambda _c: fake_hc_mgr)
    assert code == 200 and '"hc-1"' in report["content"]

    # --- Backend FastAPI routes ---
    def fake_host(method: str, path: str, payload=None, *, query=None, timeout=None):
        if path == "/ont/positions/MD-105428/flow-cell-check":
            return {"run_id": "pqc-api-1", "position": "MD-105428", "flow_cell_id": "FAX777", "product_code": "FLO-MIN114", "status": "starting"}
        if path == "/ont/positions/MD-105428/flow-cell-checks":
            return {"position": "MD-105428", "checks": hist["checks"]}
        if path == "/ont/hardware-checks":
            return listed_pos if (query or {}).get("position") == "MD-105428" else listed_all
        if path == "/ont/hardware-checks/hc-2/stop":
            return {"hardware_check_id": "hc-2", "status": "stopping", "stopped": True}
        if path == "/ont/hardware-checks/hc-1/report":
            return {"hardware_check_id": "hc-1", "format": "json", "content": report["content"]}
        raise AssertionError(f"unexpected {method} {path}")

    monkeypatch.setattr(ont_run_control, "request_host_agent", fake_host)

    assert client.post("/api/ont/positions/MD-105428/flow-cell-check", json={"confirm_start": "true"}).status_code == 422
    r_pqc = client.post("/api/ont/positions/MD-105428/flow-cell-check", json={"confirm_start": True})
    assert r_pqc.status_code == 201 and r_pqc.json()["run_id"] == "pqc-api-1"

    r_pqc_list = client.get("/api/ont/positions/MD-105428/flow-cell-checks")
    assert r_pqc_list.status_code == 200 and r_pqc_list.json()["checks"][0]["total_pore_count"] == 1510

    r_hc_list = client.get("/api/ont/hardware-checks", params={"position": "MD-105428"})
    assert r_hc_list.status_code == 200 and len(r_hc_list.json()["hardware_checks"]) == 1

    assert client.post("/api/ont/hardware-checks/hc-2/stop", json={"confirm_stop": False}).status_code == 422
    r_hc_stop = client.post("/api/ont/hardware-checks/hc-2/stop", json={"confirm_stop": True})
    assert r_hc_stop.status_code == 200 and r_hc_stop.json()["stopped"] is True

    r_hc_rep = client.get("/api/ont/hardware-checks/hc-1/report")
    assert r_hc_rep.status_code == 200 and '"hc-1"' in r_hc_rep.json()["content"]


# ---------------------------------------------------------------------------
# 4. Dynamic Protocol Options, basecalling_enabled=false & Non-Mk1D Positions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("position_name,device_type", [
    ("MN-10002", "mk1b"),
    ("PRO-1A", "promethion"),
    ("MS90001", "mk1b"),
])
def test_dynamic_protocol_options_and_pod5_only_run_across_device_types(
    monkeypatch, position_name: str, device_type: str
) -> None:
    # Host-agent dynamic catalog discovery with basecalling_enabled=False
    fake_conn = NS(
        device=NS(get_flow_cell_info=lambda: NS(has_flow_cell=True, flow_cell_id="PAO111", product_code="FLO-MIN114", sample_rate=5000, channel_count=512, has_adapter=False)),
        protocol=NS(
            list_protocols=lambda: NS(
                protocols=[
                    NS(
                        identifier="sequencing/sequencing_MIN114_DNA_e8_2_400K:FLO-MIN114:SQK-LSK114",
                        name="DNA 400bps 5kHz",
                        tags={
                            "experiment type": NS(string_value="sequencing"),
                            "flow cell": NS(string_value="FLO-MIN114"),
                            "kit": NS(string_value="SQK-LSK114"),
                            "speed": NS(int_value=400),
                            "sample rate": NS(int_value=5000),
                        },
                    )
                ]
            ),
            get_current_protocol_run=lambda: (_ for _ in ()).throw(RuntimeError("idle")),
        ),
    )
    fake_mgr = NS(
        flow_cell_positions=lambda: [NS(name=position_name, connect=lambda: fake_conn)],
        get_sequencing_kits=lambda flow_cell_product_code=None: NS(
            barcoding_expansion_kits=[NS(product_code="EXP-PBC001")],
            kits=[
                NS(product_code="SQK-LSK114", dna=True, pcr_free=True, includes_barcoding=False, barcoding_expansion_kits=[0], no_sequencing_protocol=False),
                NS(product_code="SQK-RBK114-24", dna=True, pcr_free=True, includes_barcoding=True, barcoding_expansion_kits=[], no_sequencing_protocol=False),
            ],
        ),
        find_basecall_configurations=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not query basecall configs when basecalling_enabled=False")),
        rpc=NS(
            get_barcode_kit_info=lambda: NS(barcode_kit_info={"EXP-PBC001": NS(is_both_ends=True), "SQK-RBK114-24": NS(is_both_ends=False)}),
            get_barcode_keys=lambda barcode_kit_names: NS(barcode_keys=["barcode01", "barcode02", "barcode03"]),
            list_protocol_output_dir_files=lambda path="": NS(directories=[NS(name="project_alpha"), NS(name="../escape"), NS(name="batch-2026")]),
        ),
    )
    monkeypatch.setattr(
        host,
        "_protocols_module",
        lambda: NS(find_protocol=lambda _c, **_kw: "sequencing/sequencing_MIN114_DNA_e8_2_400K:FLO-MIN114:SQK-LSK114"),
    )
    status_payload = {
        "implementation_status": "configured",
        "live_devices": [{
            "position": position_name,
            "device_type": device_type,
            "is_simulated": position_name.startswith("MS"),
            "running": False,
            "flow_cell": {"present": True, "flow_cell_id": "PAO111", "product_code": "FLO-MIN114", "sample_rate": 5000, "channel_count": 512, "has_adapter": False},
            "output_directories": {"output": "/var/lib/minknow/data"},
        }],
    }
    host_opts = host.protocol_options(
        position_name,
        kit="SQK-LSK114",
        expansion_kits="EXP-PBC001",
        basecalling_enabled=False,
        run_hours=12.0,
        status=status_payload,
        manager_factory=lambda _c: fake_mgr,
    )
    assert host_opts is not None
    assert host_opts["can_start"] is True
    assert host_opts["basecalling_enabled"] is False
    assert host_opts["selected_expansion_kits"] == ["EXP-PBC001"]
    assert host_opts["barcoding_kits_for_selection"] == ["EXP-PBC001"]
    assert host_opts["barcode_names"] == ["barcode01", "barcode02", "barcode03"]
    assert host_opts["output_subdirectories"] == ["batch-2026", "project_alpha"]
    assert "../escape" not in host_opts["output_subdirectories"]
    assert any(k["id"] == "SQK-LSK114" and "EXP-PBC001" in k["expansion_kits"] for k in host_opts["kit_catalog"])
    assert any(k["id"] == "EXP-PBC001" and k["is_barcoding"] for k in host_opts["expansion_kit_catalog"])
    assert any(bk["id"] == "EXP-PBC001" and bk["both_ends_supported"] for bk in host_opts["available_barcoding_kits"])
    assert len(host_opts["available_protocols"]) == 1

    # Backend API end-to-end: basecalling_enabled=false forwarded -> armed -> started -> --base_calling=off
    seen_queries: list[dict[str, Any]] = []
    sent_start_payloads: list[dict[str, Any]] = []
    host_tools_calls: list[dict[str, Any]] = []

    def fake_host_agent(method: str, path: str, payload=None, *, query=None, timeout=None):
        if path.endswith("/protocol-options"):
            seen_queries.append(dict(query or {}))
            assert (query or {}).get("basecalling_enabled") == "0"
            return host_opts
        if path.endswith("/protocol-runs"):
            sent_start_payloads.append(dict(payload or {}))
            # Feed directly into real host.start_protocol to verify --base_calling=off!
            tools_stub = NS(
                start_protocol=lambda _conn, **kw: host_tools_calls.append(kw) or "mnk-pod5-only-run",
                OutputArgs=lambda **kw: kw,
            )
            monkeypatch.setattr(host, "_protocols_module", lambda: tools_stub)
            code, resp_body = host.start_protocol(position_name, payload, manager_factory=lambda _c: fake_mgr)
            assert code == 201, resp_body
            return resp_body
        if path.startswith("/ont/runs/"):
            return {"status": "running", "minknow_run_id": "mnk-pod5-only-run", "output_files": {"fastq": [], "pod5": [], "bam": []}}
        raise AssertionError(f"unexpected {method} {path}")

    monkeypatch.setattr(ont_run_control, "request_host_agent", fake_host_agent)
    client = _build_api_client()

    r_opts = client.get(
        f"/api/ont/positions/{position_name}/protocol-options",
        params={"kit": "SQK-LSK114", "expansion_kits": "EXP-PBC001", "basecalling_enabled": "false", "run_hours": 12},
    )
    assert r_opts.status_code == 200, r_opts.text
    catalog = r_opts.json()
    assert catalog["can_start"] is True
    assert catalog["basecalling_enabled"] is False
    assert catalog["selected_expansion_kits"] == ["EXP-PBC001"]
    assert catalog["output_subdirectories"] == ["batch-2026", "project_alpha"]
    assert catalog["kit_catalog"] and catalog["expansion_kit_catalog"] and catalog["available_barcoding_kits"] and catalog["available_protocols"]
    opt = catalog["options"][0]
    assert opt["basecalling_enabled"] is False
    assert opt["basecalling_choices"] == []
    assert opt["barcoding_supported"] is True
    assert opt["barcoding_kits_for_selection"] == ["EXP-PBC001"]
    assert opt["barcode_names"] == ["barcode01", "barcode02", "barcode03"]

    r_intent = client.post(
        f"/api/ont/positions/{position_name}/run-intents",
        json={
            "option_id": opt["option_id"],
            "option_receipt_id": opt["option_receipt_id"],
            "sample_id": "raw-pod5-sample",
            "basecalling": {"enabled": False},
            "output": {"pod5": True, "fastq": False},
        },
    )
    assert r_intent.status_code == 200, r_intent.text
    intent = r_intent.json()

    r_start = client.post(
        f"/api/ont/runs/{intent['id']}/start",
        json={"confirm_start": True, "intent_generation": intent["observed_generation"]},
    )
    assert r_start.status_code == 200, r_start.text
    assert r_start.json()["state"] == "running"
    assert sent_start_payloads[0]["basecalling_enabled"] is False
    assert sent_start_payloads[0]["simplex_model"] is None
    assert host_tools_calls[0]["basecalling"] is None
    assert "--base_calling=off" in host_tools_calls[0]["args"]
    assert host_tools_calls[0]["pod5_arguments"] == {"reads_per_file": None, "batch_duration": None}
    assert host_tools_calls[0]["fastq_arguments"] is None
    assert all(q.get("basecalling_enabled") == "0" for q in seen_queries)


# ---------------------------------------------------------------------------
# 5. Reference & BED Validation (POST /api/ont/validate-reference)
# ---------------------------------------------------------------------------


def test_validate_reference_allowed_and_rejected_paths(monkeypatch, tmp_path: Path) -> None:
    import paths

    inputs_dir = tmp_path / "inputs"
    (inputs_dir / "refs").mkdir(parents=True)
    ref_file = inputs_dir / "refs" / "plasmid.fa"
    bed_file = inputs_dir / "refs" / "targets.bed"
    ref_file.write_text(">seq1\nACGTACGT\n>seq2\nTTTT\n", encoding="utf-8")
    bed_file.write_text("seq1\t0\t8\n", encoding="utf-8")
    monkeypatch.setattr(paths, "get_allowed_roots", lambda: {"inputs": inputs_dir})
    monkeypatch.setenv("BMS_ONT_ADAPTIVE_SAMPLING_DIR", str(tmp_path / "minknow_staging"))
    monkeypatch.setenv("BMS_HOST_AGENT_ALLOWED_INPUT_ROOTS", str(inputs_dir))

    seen_ref_paths: list[str] = []
    seen_bed_calls: list[tuple[str, str]] = []

    def _fake_ref_info(*, path: str):
        seen_ref_paths.append(path)
        assert (Path(path).stat().st_mode & 0o044) == 0o044
        return NS(estimated_reference_size_bases=12, estimated_load_time_seconds=0.2, recommended_live_usage=True, recommended_adaptive_sampling_usage=True)

    def _fake_check_bed(*, bed_file_path: str, index_file_path: str):
        seen_bed_calls.append((bed_file_path, index_file_path))
        return NS(passed=True)

    fake_mgr = NS(
        get_alignment_reference_information=_fake_ref_info,
        rpc=NS(check_bed_file=_fake_check_bed),
    )

    def _host_bridge(method: str, path: str, payload=None, *, query=None, timeout=None):
        assert method == "POST" and path == "/ont/validate-reference"
        code, body = host.validate_reference(payload, manager_factory=lambda _c: fake_mgr)
        assert code == 200
        return body

    monkeypatch.setattr(ont_run_control, "request_host_agent", _host_bridge)
    client = _build_api_client()

    # Valid inputs/... paths succeed and staging dir is cleaned up afterwards.
    ok = client.post(
        "/api/ont/validate-reference",
        json={"reference_path": "inputs/refs/plasmid.fa", "bed_path": "inputs/refs/targets.bed"},
    )
    assert ok.status_code == 200, ok.text
    data = ok.json()
    assert data["valid"] is True
    assert data["reference"] == {"valid": True, "sequence_count": 2, "total_length": 12, "error": None}
    assert data["bed"] == {"valid": True, "error": None}
    assert len(seen_ref_paths) == 1 and len(seen_bed_calls) == 1
    assert not Path(seen_ref_paths[0]).exists()  # cleaned up!

    # Paths outside inputs/ or traversal or missing are rejected with 422 before contacting host agent.
    monkeypatch.setattr(
        ont_run_control,
        "request_host_agent",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("invalid path must not reach host agent")),
    )
    for bad in (
        {"reference_path": "/etc/passwd"},
        {"reference_path": "inputs/../../etc/passwd"},
        {"reference_path": "inputs/refs/does_not_exist.fa"},
        {"reference_path": "inputs/refs/plasmid.fa", "bed_path": "/etc/hosts"},
    ):
        resp = client.post("/api/ont/validate-reference", json=bad)
        assert resp.status_code == 422, bad


# ---------------------------------------------------------------------------
# 6. Full OntRunIntentRequest -> start_protocol End-to-End Verification
# ---------------------------------------------------------------------------


def test_full_run_intent_to_start_protocol_end_to_end(monkeypatch, tmp_path: Path) -> None:
    import paths

    inputs_dir = tmp_path / "inputs"
    (inputs_dir / "ont").mkdir(parents=True)
    align_ref = inputs_dir / "ont" / "align_ref.fa"
    align_bed = inputs_dir / "ont" / "align.bed"
    adapt_ref = inputs_dir / "ont" / "adapt_ref.fa"
    adapt_bed = inputs_dir / "ont" / "adapt.bed"
    sim_bulk = inputs_dir / "ont" / "playback.fast5"
    align_ref.write_text(">chr1\nACGTACGT\n")
    align_bed.write_text("chr1\t0\t8\n")
    adapt_ref.write_text(">target\nGGGGCCCC\n")
    adapt_bed.write_text("target\t0\t8\n")
    sim_bulk.write_bytes(b"FAKE-BULK")
    monkeypatch.setattr(paths, "get_allowed_roots", lambda: {"inputs": inputs_dir})
    monkeypatch.setenv("BMS_ONT_ADAPTIVE_SAMPLING_DIR", str(tmp_path / "minknow_staging"))
    monkeypatch.setenv("BMS_HOST_AGENT_ALLOWED_INPUT_ROOTS", str(inputs_dir))

    full_models = [
        {
            "name": "dna_r10.4.1_e8.2_400bps_sup@v5.2.0",
            "variant": "sup",
            "min_qscore": 10.0,
            "versions": ["dna_r10.4.1_e8.2_400bps_sup@v5.2.0", "dna_r10.4.1_e8.2_400bps_sup@v5.0.0"],
            "version_models": {"v5.2.0": "dna_r10.4.1_e8.2_400bps_sup@v5.2.0", "v5.0.0": "dna_r10.4.1_e8.2_400bps_sup@v5.0.0"},
            "duplex_supported": True,
            "stereo_model": "dna_r10.4.1_e8.2_400bps_sup@v5.2.0_stereo@v1",
            "modified_models": [
                {"name": "dna_r10.4.1_e8.2_400bps_sup@v5.2.0_6mA@v1", "variant": "6mA", "canonical_base": "A", "context": "A"},
            ],
        }
    ]
    host_preflight = {
        "position": "MD-105428",
        "device_type": "mk1d",
        "can_start": True,
        "blockers": [],
        "protocol_id": "sequencing/sequencing_MIN114_DNA_e8_2_400K:FLO-MIN114:SQK-RBK114-24",
        "kit": "SQK-RBK114-24",
        "available_kits": ["SQK-RBK114-24"],
        "available_barcoding_kits": [
            {"id": "SQK-RBK114-24", "barcode_count": 24, "barcodes": [f"barcode{i:02d}" for i in range(1, 25)], "both_ends_supported": True}
        ],
        "barcoding_supported": True,
        "barcoding_kits_for_selection": ["SQK-RBK114-24"],
        "barcode_names": [f"barcode{i:02d}" for i in range(1, 25)],
        "basecalling_enabled": True,
        "basecalling_options": {
            "simplex_models": ["dna_r10.4.1_e8.2_400bps_sup@v5.2.0"],
            "min_qscore": 10.0,
            "models": full_models,
        },
        "output_directories": {"output": "/var/lib/minknow/data"},
        "flow_cell": {"present": True, "flow_cell_id": "FAX900", "product_code": "FLO-MIN114", "channel_count": 512},
        "running": False,
        "fake_or_demo_devices": False,
    }

    created_dirs: list[tuple[str, str]] = []
    set_output_dirs: list[str] = []
    captured_rpc_starts: list[dict[str, Any]] = []

    def _rpc_start_protocol(*, identifier, args, user_info, target_run_until_criteria):
        captured_rpc_starts.append({
            "identifier": identifier,
            "args": list(args),
            "user_info": user_info,
            "target_run_until_criteria": target_run_until_criteria,
        })
        return NS(run_id="mnk-full-parity-run-1")

    fake_conn = NS(
        device=NS(get_flow_cell_info=lambda: NS(has_flow_cell=True, has_adapter=False, product_code="FLO-MIN114")),
        protocol=NS(
            get_current_protocol_run=lambda: (_ for _ in ()).throw(RuntimeError("idle")),
            start_protocol=_rpc_start_protocol,
        ),
        instance=NS(
            get_default_output_directories=lambda: NS(output="/var/lib/minknow/data"),
            get_output_directories=lambda: NS(output="/var/lib/minknow/data"),
            set_output_directory=lambda *, path: set_output_dirs.append(path),
        ),
    )
    fake_mgr = NS(
        flow_cell_positions=lambda: [NS(name="MD-105428", connect=lambda: fake_conn)],
        create_directory=lambda *, name, parent_path: created_dirs.append((name, parent_path)) or f"{parent_path}/{name}",
    )

    def _host_bridge(method: str, path: str, payload=None, *, query=None, timeout=None):
        if path.endswith("/protocol-options"):
            return host_preflight
        if path == "/ont/positions/MD-105428/protocol-runs":
            code, resp_body = host.start_protocol("MD-105428", payload, manager_factory=lambda _c: fake_mgr)
            assert code == 201, resp_body
            return resp_body
        if path == "/ont/runs/mnk-full-parity-run-1":
            return {"status": "running", "minknow_run_id": "mnk-full-parity-run-1", "output_files": {"fastq": [], "pod5": [], "bam": []}}
        raise AssertionError(f"unexpected {method} {path}")

    monkeypatch.setattr(ont_run_control, "request_host_agent", _host_bridge)
    client = _build_api_client()

    cat = client.get("/api/ont/positions/MD-105428/protocol-options", params={"kit": "SQK-RBK114-24", "run_hours": 8}).json()
    opt = cat["options"][0]
    assert opt["basecalling_choices"][0]["duplex_supported"] is True
    assert opt["basecalling_choices"][0]["versions"] == ["v5.2.0", "v5.0.0"]

    # Reject traversal output_subdirectory, bad bias voltage step, and inverted bounds before arming.
    for bad_patch in (
        {"output": {"output_subdirectory": "../escape"}},
        {"output": {"output_subdirectory": "/abs/dir"}},
        {"output": {"output_subdirectory": "sub/nested"}},
        {"sequencing": {"start_bias_voltage": -183}},  # not step of 5
        {"basecalling": {"quality": "sup", "min_bases": 500, "max_bases": 200}},
        {"adaptive_sampling": {"mode": "enrich", "reference_path": "inputs/ont/adapt_ref.fa", "first_channel": 300, "last_channel": 100}},
    ):
        rejected = client.post(
            "/api/ont/positions/MD-105428/run-intents",
            json={"option_id": opt["option_id"], "option_receipt_id": opt["option_receipt_id"], **bad_patch},
        )
        assert rejected.status_code == 422, bad_patch

    all_11_stop_criteria = {
        "runtime_seconds": 14400,
        "estimated_bases": 500_000_000,
        "passed_basecalled_bases": 400_000_000,
        "available_pores_percent": 15.0,
        "number_available_pores": 50,
        "coverage": 30.0,
        "barcode_coverage": 25.0,
        "bed_coverage": 40.0,
        "bed_barcode_coverage": 20.0,
        "read_count": 100_000,
        "barcode_read_count": 5_000,
    }
    pause_criteria = {
        "runtime_seconds": 7200,
        "available_pores_percent": 25.0,
        "read_count": 50_000,
    }

    r_intent = client.post(
        "/api/ont/positions/MD-105428/run-intents",
        json={
            "option_id": opt["option_id"],
            "option_receipt_id": opt["option_receipt_id"],
            "sample_id": "pool-S1",
            "experiment_group": "dom-exp-99",
            "pool_output": True,
            "barcode_samples": [
                {"barcode": "barcode01", "alias": "clone_A", "sample_type": "test_sample"},
                {"barcode": "barcode02", "alias": "pos_ctrl", "sample_type": "positive_control"},
                {"barcode": "barcode03", "alias": "neg_ctrl", "sample_type": "negative_control"},
                {"barcode": "barcode04", "alias": "ntc_blank", "sample_type": "no_template_control"},
            ],
            "basecalling": {
                "quality": "sup",
                "model_version": "v5.2.0",
                "duplex": True,
                "modified_bases": ["6mA"],
                "min_qscore": 11.0,
                "min_duplex_qscore": 15.0,
                "min_read_length": 200,
                "min_bases": 150,
                "max_bases": 50_000,
                "enable_read_splitting": True,
                "min_score_read_splitting": 6.5,
                "estimate_poly_a": True,
            },
            "barcoding": {
                "enabled": True,
                "kits": ["SQK-RBK114-24"],
                "trim_barcodes": True,
                "barcodes_both_ends": True,
                "ignore_unspecified_barcodes": True,
            },
            "alignment": {
                "reference_path": "inputs/ont/align_ref.fa",
                "bed_path": "inputs/ont/align.bed",
                "filter_unaligned": True,
            },
            "adaptive_sampling": {
                "mode": "enrich",
                "reference_path": "inputs/ont/adapt_ref.fa",
                "bed_path": "inputs/ont/adapt.bed",
                "first_channel": 1,
                "last_channel": 256,
                "skip_rejected_reads": True,
            },
            "sequencing": {
                "active_channel_selection": True,
                "mux_scan_period": 2.5,
                "pore_reserve": True,
                "group_change_period": 4.0,
                "start_bias_voltage": -185,
                "simulation_path": "inputs/ont/playback.fast5",
            },
            "run_until": {
                "stop_criteria": all_11_stop_criteria,
                "pause_criteria": pause_criteria,
            },
            "output": {
                "pod5": True,
                "fastq": True,
                "fastq_compress": False,
                "bam": True,
                "bam_only_primary_alignment": True,
                "split_files_by_barcode": True,
                "split_pod5_files_by_barcode": True,
                "pod5_reads_per_file": 2000,
                "pod5_bases_per_batch": 10_000_000,
                "pod5_batch_duration": 300,
                "fastq_reads_per_file": 2000,
                "fastq_bases_per_batch": 5_000_000,
                "fastq_batch_duration": 180,
                "bam_reads_per_file": 1000,
                "bam_bases_per_batch": 4_000_000,
                "bam_batch_duration": 120,
                "generate_bulk_file": True,
                "bulk_file_content": ["raw", "events"],
                "output_subdirectory": "project_2026_run1",
            },
        },
    )
    assert r_intent.status_code == 200, r_intent.text
    intent = r_intent.json()

    r_start = client.post(
        f"/api/ont/runs/{intent['id']}/start",
        json={"confirm_start": True, "intent_generation": intent["observed_generation"]},
    )
    assert r_start.status_code == 200, r_start.text
    assert r_start.json()["state"] == "running"

    assert len(captured_rpc_starts) == 1
    rpc = captured_rpc_starts[0]
    args = rpc["args"]
    user_info = rpc["user_info"]
    target_criteria = rpc["target_run_until_criteria"]

    # User info & barcode sample types
    assert user_info.sample_id.value == "pool-S1"
    assert user_info.protocol_group_id.value == "dom-exp-99"
    assert user_info.pool_output is True
    assert [(b.barcode_name, b.alias, b.type) for b in user_info.barcode_user_info] == [
        ("barcode01", "clone_A", 0),
        ("barcode02", "pos_ctrl", 1),
        ("barcode03", "neg_ctrl", 2),
        ("barcode04", "ntc_blank", 3),
    ]

    # Output subdirectory created & applied
    assert created_dirs == [("project_2026_run1", "/var/lib/minknow/data")]
    assert set_output_dirs == ["/var/lib/minknow/data/project_2026_run1"]

    # Basecalling, duplex, read filtering, read splitting, poly-A, alignment, barcoding, adaptive, sequencing, output flags
    assert any("stereo_model=" in tok for tok in args)
    assert "--filter_unaligned=on" in args
    assert "ignore_unspecified_barcodes=on" in args
    assert "trim_barcodes=on" in args
    assert "require_barcodes_both_ends=on" in args
    assert "min_duplex_qscore=15.0" in args
    assert "min_bases=150" in args
    assert "max_bases=50000" in args
    assert "--min_read_length=200" in args
    assert "--read_splitting" in args and "enable=on" in args and "min_score_read_splitting=6.5" in args
    assert "--poly_a_tail_length_estimation=on" in args
    assert "--skip_rejected_reads=on" in args
    assert "first_channel=1" in args and "last_channel=256" in args
    assert "--active_channel_selection=on" in args
    assert "--mux_scan_period=2.5" in args
    assert "--pore_reserve=on" in args
    assert "--group_change_period=4.0" in args
    assert "--start_bias_voltage=-185" in args
    assert "--fastq=on" in args and "--fastq_data" not in args  # fastq_compress=False stripped!
    assert "--pod5=on" in args and "--pod5_reads_per_file=2000" in args and "--pod5_bases_per_batch=10000000" in args
    assert "--fastq_reads_per_file=2000" in args and "--fastq_bases_per_batch=5000000" in args
    assert "--bam=on" in args and "--bam_reads_per_file=1000" in args and "--bam_bases_per_batch=4000000" in args
    assert "--bam_only_write_primary_alignment=on" in args
    assert "--split_files_by_barcode=on" in args
    assert "--split_pod5_files_by_barcode=on" in args
    assert "--generate_bulk_file=on" in args and "--bulk_file_content" in args and "raw" in args and "events" in args

    # All 11 stop criteria + 3 pause criteria round-trip cleanly!
    unpacked_stop = telemetry.unpack_criteria_values(target_criteria.stop_criteria)
    unpacked_pause = telemetry.unpack_criteria_values(target_criteria.pause_criteria)
    assert unpacked_stop == all_11_stop_criteria
    assert unpacked_pause == pause_criteria


def test_barcode_balance_adaptive_sampling_splices_into_single_read_until_block(monkeypatch) -> None:
    captured_args: list[list[str]] = []

    fake_conn = NS(
        device=NS(get_flow_cell_info=lambda: NS(has_flow_cell=True, has_adapter=False, product_code="FLO-MIN114")),
        protocol=NS(
            get_current_protocol_run=lambda: (_ for _ in ()).throw(RuntimeError("idle")),
            start_protocol=lambda *, identifier, args, user_info, target_run_until_criteria: (
                captured_args.append(list(args)) or NS(run_id="mnk-bb-run-1")
            ),
        ),
        instance=NS(
            get_default_output_directories=lambda: NS(output="/var/lib/minknow/data"),
            get_output_directories=lambda: NS(output="/var/lib/minknow/data"),
            set_output_directory=lambda *, path: None,
        ),
    )
    fake_mgr = NS(flow_cell_positions=lambda: [NS(name="MD-105428", connect=lambda: fake_conn)])

    code, body = host.start_protocol(
        "MD-105428",
        {
            "confirm_start": True,
            "start_request_id": "ont-run-" + "b" * 32,
            "protocol_id": "sequencing/min114",
            "run_hours": 4.0,
            "basecalling_enabled": True,
            "simplex_model": "dna_r10.4.1_e8.2_400bps_hac@v5.2.0",
            "barcoding_kits": ["SQK-RBK114-24"],
            "adaptive_sampling": {
                "mode": "barcode_balance",
                "first_channel": 1,
                "last_channel": 512,
                "barcode_balance_barcodes": ["barcode01", "barcode05", "barcode12"],
                "barcode_balance_after_seconds": 600,
                "barcode_balance_min_percent": 10,
            },
        },
        manager_factory=lambda _c: fake_mgr,
    )
    assert code == 201 and body["minknow_run_id"] == "mnk-bb-run-1"
    args = captured_args[0]
    assert args.count("--read_until") == 1
    ru_idx = args.index("--read_until")
    ru_block = []
    for tok in args[ru_idx + 1:]:
        if tok.startswith("-"):
            break
        ru_block.append(tok)
    assert "filter_type=barcode_balance" in ru_block
    assert "barcode_balance_barcodes=[1,5,12]" in ru_block
    assert "barcode_balance_after_x_s=600" in ru_block
    assert "barcode_balance_min_percent=10" in ru_block


# ---------------------------------------------------------------------------
# 7. Mid-Run Controls (Pause, Resume, Mux-Scan, Stop w/ data_action), Paused Ledger & Live Run-Until
# ---------------------------------------------------------------------------


def test_mid_run_controls_paused_state_transitions_and_live_run_until(monkeypatch) -> None:
    run_id = asyncio.run(_seed_run(run_id="ont-run-mid-1", minknow_run_id="mnk-mid-1", state="running"))

    # Host-agent mid-run actions unit checks
    host_proto_calls: list[tuple[str, Any]] = []
    written_criteria: list[dict[str, Any]] = []
    fake_conn = NS(
        protocol=NS(
            get_current_protocol_run=lambda: NS(run_id="mnk-mid-1"),
            get_run_info=lambda *, run_id: NS(run_id=run_id, acquisition_run_ids=["acq-mid-1"]),
            pause_protocol=lambda *, protocol_run_id: host_proto_calls.append(("pause", protocol_run_id)),
            resume_protocol=lambda *, protocol_run_id: host_proto_calls.append(("resume", protocol_run_id)),
            trigger_mux_scan=lambda: host_proto_calls.append(("mux_scan", True)),
            stop_protocol=lambda **kw: host_proto_calls.append(("stop", kw)),
        ),
        acquisition=NS(get_acquisition_info=lambda *, run_id: NS()),
        run_until=NS(
            stream_target_criteria=lambda *, acquisition_run_id, _timeout=2.0: iter([
                NS(
                    stop_criteria=telemetry.build_criteria_values({"runtime_seconds": 3600, "available_pores_percent": 10.0}),
                    pause_criteria=telemetry.build_criteria_values({"read_count": 5000}),
                )
            ]),
            stream_updates=lambda *, acquisition_run_id, start_idx=-1, _timeout=2.0: iter([
                NS(
                    update=NS(
                        current_progress_update={"runtime": 600, "read_count": 1200},
                        estimated_time_remaining_update=NS(
                            stop_estimates=NS(
                                estimated_times={
                                    "runtime": NS(estimated=NS(max_time=NS(seconds=int(time.time()) + 3000)))
                                }
                            )
                        ),
                    )
                )
            ]),
            write_target_criteria=lambda **kw: written_criteria.append(kw),
        ),
    )
    fake_mgr = NS(flow_cell_positions=lambda: [NS(name="MD-105428", connect=lambda: fake_conn)])

    assert host.pause_protocol("mnk-mid-1", {"confirm_pause": False}, manager_factory=lambda _c: fake_mgr)[0] == 400
    assert host.pause_protocol("mnk-mid-1", {"confirm_pause": True}, manager_factory=lambda _c: fake_mgr)[0] == 202
    assert host.resume_protocol("mnk-mid-1", {"confirm_resume": True}, manager_factory=lambda _c: fake_mgr)[0] == 202
    assert host.trigger_mux_scan("mnk-mid-1", {"confirm_mux_scan": True}, manager_factory=lambda _c: fake_mgr)[0] == 202
    assert host.stop_protocol("mnk-mid-1", {"confirm_stop": True, "data_action": "bad"}, manager_factory=lambda _c: fake_mgr)[0] == 400
    assert host.stop_protocol("mnk-mid-1", {"confirm_stop": True, "data_action": "finish_processing"}, manager_factory=lambda _c: fake_mgr)[0] == 202
    assert host.stop_protocol("mnk-mid-1", {"confirm_stop": True, "data_action": "keep_all_data"}, manager_factory=lambda _c: fake_mgr)[0] == 202
    assert host_proto_calls[0] == ("pause", "mnk-mid-1")
    assert host_proto_calls[1] == ("resume", "mnk-mid-1")
    assert host_proto_calls[2] == ("mux_scan", True)
    assert host_proto_calls[3][1]["data_action_on_stop"] == 2  # STOP_FINISH_PROCESSING
    assert host_proto_calls[4][1]["data_action_on_stop"] == 1  # STOP_KEEP_ALL_DATA

    # Host paused phase mapping check
    assert host._protocol_status_from_info(NS(state="PROTOCOL_RUNNING", phase="PHASE_PAUSED")) == "paused"
    assert host._protocol_status_from_info(NS(state="PROTOCOL_PAUSED", phase="PHASE_SEQUENCING")) == "paused"

    # Host live run-until read & write
    code, ru_state = host.get_run_until("mnk-mid-1", manager_factory=lambda _c: fake_mgr)
    assert code == 200
    assert ru_state["stop_criteria"] == {"runtime_seconds": 3600, "available_pores_percent": 10.0}
    assert ru_state["pause_criteria"] == {"read_count": 5000}
    assert ru_state["progress"]["runtime_seconds"] == 600
    assert ru_state["eta_seconds"] is not None and ru_state["eta_seconds"] > 0

    code, ru_upd = host.update_run_until(
        "mnk-mid-1",
        {"stop_criteria": {"runtime_seconds": 7200}, "pause_criteria": {"available_pores_percent": 20.0}},
        manager_factory=lambda _c: fake_mgr,
    )
    assert code == 200 and ru_upd["updated"] is True and len(written_criteria) == 1

    # --- Backend FastAPI mid-run lifecycle & ledger transitions ---
    live_status = {"value": "running"}
    stop_payloads: list[dict[str, Any]] = []

    def _api_host(method: str, path: str, payload=None, *, query=None, timeout=None):
        if path == "/ont/runs/mnk-mid-1/pause":
            live_status["value"] = "PHASE_PAUSED"
            return {"accepted": True}
        if path == "/ont/runs/mnk-mid-1/resume":
            live_status["value"] = "running"
            return {"accepted": True}
        if path == "/ont/runs/mnk-mid-1/mux-scan":
            return {"accepted": True, "detail": "Mux scan triggered"}
        if path == "/ont/runs/mnk-mid-1/stop":
            stop_payloads.append(dict(payload or {}))
            live_status["value"] = "stopped"
            return {"accepted": True}
        if path == "/ont/runs/mnk-mid-1/run-until":
            if method == "GET":
                return ru_state
            return {"stop_criteria": payload.get("stop_criteria", {}), "pause_criteria": payload.get("pause_criteria", {}), "progress": {}, "eta_seconds": 7000}
        if path == "/ont/runs/mnk-mid-1":
            return {"status": live_status["value"], "minknow_run_id": "mnk-mid-1", "output_files": {"fastq": [], "pod5": [], "bam": []}}
        raise AssertionError(f"unexpected {method} {path}")

    monkeypatch.setattr(ont_run_control, "request_host_agent", _api_host)
    client = _build_api_client()

    # Pause: strict confirmation -> running -> paused
    assert client.post(f"/api/ont/runs/{run_id}/pause", json={"confirm_pause": "true"}).status_code == 422
    r_pause = client.post(f"/api/ont/runs/{run_id}/pause", json={"confirm_pause": True})
    assert r_pause.status_code == 200 and r_pause.json()["state"] == "paused"
    assert r_pause.json()["can_pause"] is False and r_pause.json()["can_resume"] is True and r_pause.json()["can_stop"] is True

    # Summary listing reflects paused capabilities too
    summary = client.get("/api/ont/runs").json()[0]
    assert summary["status"] == "paused" and summary["can_resume"] is True and summary["can_pause"] is False and summary["can_stop"] is True

    # Live run-until GET and POST
    r_ru_get = client.get(f"/api/ont/runs/{run_id}/run-until")
    assert r_ru_get.status_code == 200 and r_ru_get.json()["stop_criteria"]["runtime_seconds"] == 3600
    r_ru_post = client.post(
        f"/api/ont/runs/{run_id}/run-until",
        json={"stop_criteria": {"runtime_seconds": 7200}, "pause_criteria": {"estimated_bases": 1_000_000}},
    )
    assert r_ru_post.status_code == 200 and r_ru_post.json()["stop_criteria"] == {"runtime_seconds": 7200}

    # Resume: strict confirmation -> paused -> running
    assert client.post(f"/api/ont/runs/{run_id}/resume", json={"confirm_resume": False}).status_code == 422
    r_resume = client.post(f"/api/ont/runs/{run_id}/resume", json={"confirm_resume": True})
    assert r_resume.status_code == 200 and r_resume.json()["state"] == "running" and r_resume.json()["can_pause"] is True

    # Mux scan
    assert client.post(f"/api/ont/runs/{run_id}/mux-scan", json={"confirm_mux_scan": 1}).status_code == 422
    r_mux = client.post(f"/api/ont/runs/{run_id}/mux-scan", json={"confirm_mux_scan": True})
    assert r_mux.status_code == 200 and r_mux.json()["accepted"] is True

    # Stop with data_action
    assert client.post(f"/api/ont/runs/{run_id}/stop", json={"confirm_stop": True, "data_action": "drop_all"}).status_code == 422
    r_stop = client.post(f"/api/ont/runs/{run_id}/stop", json={"confirm_stop": True, "data_action": "finish_processing"})
    assert r_stop.status_code == 200 and r_stop.json()["state"] == "stopped"
    assert stop_payloads == [{"confirm_stop": True, "data_action": "finish_processing"}]


# ---------------------------------------------------------------------------
# 8. External & Active Position Runs + Idempotent Adoption
# ---------------------------------------------------------------------------


def test_external_position_runs_active_controls_and_idempotent_adoption(monkeypatch, tmp_path: Path) -> None:
    tracked_bms_id = asyncio.run(_seed_run(run_id="ont-run-tracked-1", minknow_run_id="mnk-tracked-1", state="running"))

    # Create a real output FASTQ file so adoption + reconcile produces a verified terminal manifest!
    out_root = tmp_path / "minknow_out"
    out_root.mkdir()
    ext_fastq = out_root / "ext_reads.fastq"
    ext_fastq.write_text("@r1\nACGT\n+\nIIII\n", encoding="utf-8")

    # Host-agent list_position_runs + active_run_action check
    ext_info = NS(
        run_id="mnk-ext-99",
        protocol_id="sequencing/sequencing_MIN114_DNA:FLO-MIN114:SQK-LSK114",
        state="PROTOCOL_COMPLETED",
        phase="PHASE_COMPLETED",
        start_time=NS(seconds=1700002000),
        end_time=NS(seconds=1700005600),
        user_info=NS(sample_id=NS(value="ext-sample"), protocol_group_id=NS(value="ext-exp")),
        flow_cell=NS(flow_cell_id="FAX-EXT", product_code="FLO-MIN114"),
        HasField=lambda _f: False,
    )
    tracked_info = NS(
        run_id="mnk-tracked-1",
        protocol_id="sequencing/sequencing_MIN114_DNA:FLO-MIN114:SQK-RBK114-24",
        state="PROTOCOL_RUNNING",
        phase="PHASE_SEQUENCING",
        start_time=NS(seconds=1700006000),
        end_time=NS(seconds=0),
        user_info=NS(sample_id=NS(value="sample-A"), protocol_group_id=NS(value="exp-group-1")),
        flow_cell=NS(flow_cell_id="FAX-TRK", product_code="FLO-MIN114"),
        HasField=lambda _f: False,
    )
    run_map = {"mnk-tracked-1": tracked_info, "mnk-ext-99": ext_info}
    action_log: list[str] = []
    fake_conn = NS(
        protocol=NS(
            list_protocol_runs=lambda **_kw: NS(run_ids=["mnk-tracked-1", "mnk-ext-99"]),
            get_run_info=lambda *, run_id: run_map[run_id],
            get_current_protocol_run=lambda: NS(run_id="mnk-tracked-1"),
            pause_protocol=lambda *, protocol_run_id: action_log.append(f"pause:{protocol_run_id}"),
            resume_protocol=lambda *, protocol_run_id: action_log.append(f"resume:{protocol_run_id}"),
            trigger_mux_scan=lambda: action_log.append("mux_scan"),
            stop_protocol=lambda **kw: action_log.append(f"stop:{kw['protocol_run_id']}"),
        )
    )
    fake_mgr = NS(flow_cell_positions=lambda: [NS(name="MD-105428", connect=lambda: fake_conn)])

    code, host_runs = host.list_position_runs("MD-105428", manager_factory=lambda _c: fake_mgr)
    assert code == 200 and [r["minknow_run_id"] for r in host_runs["runs"]] == ["mnk-tracked-1", "mnk-ext-99"]

    assert host.active_run_action("MD-105428", "pause", {"confirm_pause": True}, manager_factory=lambda _c: fake_mgr)[0] == 202
    assert host.active_run_action("MD-105428", "resume", {"confirm_resume": True}, manager_factory=lambda _c: fake_mgr)[0] == 202
    assert host.active_run_action("MD-105428", "mux-scan", {"confirm_mux_scan": True}, manager_factory=lambda _c: fake_mgr)[0] == 202
    assert host.active_run_action("MD-105428", "stop", {"confirm_stop": True}, manager_factory=lambda _c: fake_mgr)[0] == 202
    assert action_log == ["pause:mnk-tracked-1", "resume:mnk-tracked-1", "mux_scan", "stop:mnk-tracked-1"]

    # --- Backend FastAPI routes ---
    pos_action_calls: list[tuple[str, str, Any]] = []

    def _api_host(method: str, path: str, payload=None, *, query=None, timeout=None):
        pos_action_calls.append((method, path, payload))
        if path == "/ont/positions/MD-105428/runs":
            return host_runs
        if path == "/ont/positions/MD-105428/active-run/live":
            return {
                "available": True,
                "minknow_run_id": "mnk-tracked-1",
                "status": "active",
                "protocol_phase": "PHASE_SEQUENCING",
                "can_pause": True,
                "can_trigger_mux_scan": True,
                "totals": {"read_count": 250, "basecalled_pass_read_count": 200, "basecalled_fail_read_count": 10, "basecalled_pass_bases": 1_000_000, "basecalled_fail_bases": 50_000, "estimated_selected_bases": 1_200_000},
                "latest_acquisition": {"basecalling_enabled": True, "channel_count": 512},
                "barcodes": [],
                "charts": {},
            }
        if path.startswith("/ont/positions/MD-105428/active-run/"):
            suffix = path.rsplit("/", 1)[-1]
            if suffix == "run-until":
                return {"stop_criteria": {"runtime_seconds": 3600}, "pause_criteria": {}, "progress": {}, "eta_seconds": 1800}
            return {"accepted": True, "detail": f"{suffix} ok"}
        if path == "/ont/runs/mnk-ext-99":
            return {
                "status": "completed",
                "minknow_run_id": "mnk-ext-99",
                "output_directories": {"output": str(out_root)},
                "output_files": {"fastq": [str(ext_fastq)], "pod5": [], "bam": []},
            }
        raise AssertionError(f"unexpected {method} {path}")

    monkeypatch.setattr(ont_run_control, "request_host_agent", _api_host)
    client = _build_api_client()

    # List MinKNOW runs cross-links BMS tracking ID
    r_list = client.get("/api/ont/positions/MD-105428/minknow-runs")
    assert r_list.status_code == 200
    by_mk = {r["minknow_run_id"]: r for r in r_list.json()["runs"]}
    assert by_mk["mnk-tracked-1"]["already_tracked_bms_run_id"] == tracked_bms_id
    assert by_mk["mnk-ext-99"]["already_tracked_bms_run_id"] is None

    # Active-run live cross-links BMS run ID
    r_live = client.get("/api/ont/positions/MD-105428/active-run/live")
    assert r_live.status_code == 200
    assert r_live.json()["available"] is True
    assert r_live.json()["already_tracked_bms_run_id"] == tracked_bms_id
    assert r_live.json()["run_id"] == tracked_bms_id

    # Active-run actions (pause, resume, mux-scan, stop, run-until)
    assert client.post("/api/ont/positions/MD-105428/active-run/pause", json={"confirm_pause": True}).status_code == 200
    assert client.post("/api/ont/positions/MD-105428/active-run/resume", json={"confirm_resume": True}).status_code == 200
    assert client.post("/api/ont/positions/MD-105428/active-run/mux-scan", json={"confirm_mux_scan": True}).status_code == 200
    assert client.post("/api/ont/positions/MD-105428/active-run/stop", json={"confirm_stop": True, "data_action": "keep_all_data"}).status_code == 200
    assert client.get("/api/ont/positions/MD-105428/active-run/run-until").status_code == 200
    assert client.post("/api/ont/positions/MD-105428/active-run/run-until", json={"stop_criteria": {"runtime_seconds": 1800}}).status_code == 200

    # Adopt external run: creates durable ledger row, reconciles to completed + handoff_ready
    r_adopt_1 = client.post(
        "/api/ont/positions/MD-105428/adopt-run",
        json={"minknow_run_id": "mnk-ext-99", "experiment_group": "override-group"},
    )
    assert r_adopt_1.status_code == 201, r_adopt_1.text
    adopted = r_adopt_1.json()
    assert adopted["state"] == "completed"
    assert adopted["experiment_group"] == "override-group"
    assert adopted["sample_id"] == "ext-sample"
    assert adopted["handoff_ready"] is True
    assert adopted["terminal_artifact_manifest"]["artifact_counts"] == {"fastq": 1, "pod5": 0, "bam": 0}
    assert [e["event_type"] for e in adopted["events"]] == ["run_adopted", "completed_observed"]

    # Second adopt call for same minknow_run_id is idempotent (same BMS id, no duplicate)
    r_adopt_2 = client.post(
        "/api/ont/positions/MD-105428/adopt-run",
        json={"minknow_run_id": "mnk-ext-99"},
    )
    assert r_adopt_2.status_code == 201
    assert r_adopt_2.json()["id"] == adopted["id"]
    assert r_adopt_2.json()["observed_generation"] == adopted["observed_generation"]


# ---------------------------------------------------------------------------
# 9. Deep Telemetry (include_channels=true) & Per-Stream Failure Resilience
# ---------------------------------------------------------------------------


def test_deep_telemetry_and_stream_failure_resilience(monkeypatch) -> None:
    run_id = asyncio.run(_seed_run(run_id="ont-run-deep-1", minknow_run_id="mnk-deep-1", state="running"))

    def _build_deep_connection(*, break_optional_streams: bool = False):
        def _maybe_fail(fn):
            if break_optional_streams:
                return lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("optional stream down"))
            return fn

        acq_info = NS(
            yield_summary=NS(
                read_count=5000,
                basecalled_pass_read_count=4200,
                basecalled_fail_read_count=300,
                basecalled_pass_bases=20_000_000,
                basecalled_fail_bases=900_000,
                estimated_selected_bases=25_000_000,
                fraction_basecalled=0.9,
                fraction_skipped=0.05,
            ),
            start_time=NS(seconds=1000),
            end_time=NS(seconds=0),
            config_summary=NS(basecalling_enabled=True, channel_count=4),
            bream_info=NS(
                mux_scan_results=[
                    NS(mux_scan_timestamp=60, counts={"single_pore": 400, "reserved_pore": 50, "unavailable": 30, "saturated": 2})
                ]
            ),
            writer_summary=NS(bytes_to_write_completed=123_456_789, bytes_to_write_produced=125_000_000, bytes_to_write_failed=0),
        )

        def _acq_output(acquisition_run_id, _timeout=3.0, split=None, data_selection=None):
            if split is not None and getattr(split, "alignment_reference", False):
                if break_optional_streams:
                    raise RuntimeError("alignment stream failed")
                return iter([
                    NS(
                        snapshots=[
                            NS(
                                filtering=[NS(alignment_reference="/var/lib/minknow/data/bms_adaptive_sampling/r1/reference.fa", barcode_name="barcode01")],
                                snapshots=[NS(seconds=120, yield_summary=NS(read_count=300, basecalled_pass_read_count=280, basecalled_pass_bases=1_400_000))],
                            )
                        ]
                    )
                ])
            if split is not None and getattr(split, "barcode_name", False):
                return iter([
                    NS(
                        snapshots=[
                            NS(
                                filtering=[NS(barcode_name="barcode01", barcode_alias="sample_1")],
                                snapshots=[NS(seconds=120, yield_summary=NS(read_count=1000, basecalled_pass_read_count=900, basecalled_fail_read_count=100, basecalled_pass_bases=4_500_000, basecalled_fail_bases=200_000, estimated_selected_bases=5_000_000))],
                            )
                        ]
                    )
                ])
            return iter([NS(snapshots=[NS(filtering=[], snapshots=[NS(seconds=120, yield_summary=acq_info.yield_summary)])])])

        channel_layout_calls: list[bool] = []

        def _get_layout():
            channel_layout_calls.append(True)
            return NS(
                channel_records=[
                    NS(id=1, mux_records=[NS(phys_x=0, phys_y=0)]),
                    NS(id=2, mux_records=[NS(phys_x=1, phys_y=0)]),
                    NS(id=3, mux_records=[NS(phys_x=0, phys_y=1)]),
                    NS(id=4, mux_records=[NS(phys_x=1, phys_y=1)]),
                ]
            )

        conn = NS(
            _layout_calls=channel_layout_calls,
            protocol=NS(
                get_run_info=lambda *, run_id: NS(
                    run_id=run_id,
                    state="PROTOCOL_RUNNING",
                    phase="PHASE_SEQUENCING",
                    can_pause=True,
                    can_trigger_mux_scan=True,
                    acquisition_run_ids=["acq-deep-1"],
                )
            ),
            acquisition=NS(get_acquisition_info=lambda *, run_id: acq_info),
            device=NS(get_channels_layout=_get_layout),
            data=NS(
                get_channel_states=_maybe_fail(
                    lambda **kw: iter([
                        NS(
                            channel_states=[
                                NS(channel=1, state_name="strand"),
                                NS(channel=2, state_name="pore"),
                                NS(channel=3, state_name="unavailable"),
                                NS(channel=4, state_name="zero"),
                            ]
                        )
                    ])
                )
            ),
            run_until=NS(
                stream_target_criteria=_maybe_fail(
                    lambda *, acquisition_run_id, _timeout=2.0: iter([
                        NS(stop_criteria=telemetry.build_criteria_values({"runtime_seconds": 3600}), pause_criteria=None)
                    ])
                ),
                stream_updates=_maybe_fail(lambda *, acquisition_run_id, start_idx=-1, _timeout=2.0: iter([])),
            ),
            statistics=NS(
                stream_acquisition_output=_acq_output,
                stream_duty_time=lambda **kw: iter([
                    NS(
                        bucket_ranges=[NS(start=0, end=60), NS(start=60, end=120)],
                        channel_states={"strand": NS(state_times=[60, 60]), "pore": NS(state_times=[40, 40])},
                    )
                ]),
                stream_read_length_histogram=lambda **kw: iter([
                    NS(bucket_ranges=[NS(start=0, end=500)], histogram_data=[NS(n50=300.0, filtering=[], bucket_values=[100])])
                ]),
                stream_q_score_histogram=_maybe_fail(
                    lambda **kw: iter([
                        NS(bucket_ranges=[NS(start=8.0, end=12.0), NS(start=12.0, end=16.0)], histogram_data=[NS(bucket_values=[200, 800], modal_q_score=14.2)])
                    ])
                ),
                stream_q_accuracy_histogram=_maybe_fail(
                    lambda **kw: iter([
                        NS(bucket_ranges=[NS(start=10.0, end=20.0)], histogram_data=[NS(bucket_values=[500], modal_q_accuracy=17.5)])
                    ])
                ),
                stream_basecall_boxplots=_maybe_fail(
                    lambda *, acquisition_run_id, data_type, dataset_width, _timeout=3.0: iter([
                        NS(
                            datasets=[
                                NS(count=100, min=8.0 if data_type == 0 else 350.0, q25=11.0 if data_type == 0 else 390.0, q50=14.0 if data_type == 0 else 410.0, q75=16.0 if data_type == 0 else 430.0, max=20.0 if data_type == 0 else 460.0)
                            ]
                        )
                    ])
                ),
                stream_temperature=_maybe_fail(
                    lambda **kw: iter([
                        NS(
                            temperatures=[
                                NS(
                                    seconds=60,
                                    minion=NS(heatsink_temperature=NS(value=35.1), asic_temperature=NS(value=35.3)),
                                    target_temperature=NS(minimum=34.5, maximum=35.5),
                                    HasField=lambda f: f == "minion",
                                )
                            ]
                        )
                    ])
                ),
                stream_bias_voltages=_maybe_fail(
                    lambda **kw: iter([NS(bias_voltages=[NS(time_seconds=60, bias_voltage=-185.0), NS(time_seconds=120, bias_voltage=-190.0)])])
                ),
            ),
        )
        return conn

    # 1) Full deep telemetry with include_channels=True via host -> API
    full_conn = _build_deep_connection(break_optional_streams=False)
    fake_mgr = NS(flow_cell_positions=lambda: [NS(name="MD-105428", connect=lambda: full_conn)])
    monkeypatch.setattr(host, "discover_status", lambda **_kw: {"implementation_status": "configured", "live_devices": [{"position": "MD-105428"}]})
    monkeypatch.setattr(host, "_connect_position", lambda _pos, **_kw: (fake_mgr, full_conn))
    monkeypatch.setattr(
        host,
        "_statistics_module",
        lambda: NS(
            AcquisitionOutputSplit=lambda **kw: NS(**kw),
            DataSelection=lambda **kw: NS(**kw),
            ReadLengthHistogramSplit=lambda **kw: NS(**kw),
            StreamBoxplotRequest=NS(QSCORE=0, BASES_PER_SECOND=1),
            EstimatedBases=1,
            ReadLengths=1,
        ),
    )

    # First verify default include_channels=False does NOT fetch channel layout!
    host_light = host.run_live_stats("mnk-deep-1", include_channels=False)
    assert host_light["channel_map"] is None and full_conn._layout_calls == []

    # Now verify full API GET /api/ont/runs/{id}/live?include_channels=true
    def _api_host(method: str, path: str, payload=None, *, query=None, timeout=None):
        assert method == "GET" and path == "/ont/runs/mnk-deep-1/live"
        inc = (query or {}).get("include_channels") == "1"
        return host.run_live_stats("mnk-deep-1", include_channels=inc)

    monkeypatch.setattr(ont_run_control, "request_host_agent", _api_host)
    client = _build_api_client()

    resp = client.get(f"/api/ont/runs/{run_id}/live", params={"include_channels": "true"})
    assert resp.status_code == 200, resp.text
    live = resp.json()
    assert live["available"] is True
    assert live["protocol_phase"] == "PHASE_SEQUENCING"
    assert live["can_pause"] is True
    assert live["can_trigger_mux_scan"] is True
    assert live["run_until"]["stop_criteria"] == {"runtime_seconds": 3600}
    assert live["mux_scans"] == [{"timestamp_seconds": 60, "counts": {"single_pore": 400, "reserved_pore": 50, "unavailable": 30, "saturated": 2}}]
    # Raw host path prefix stripped from alignment reference name!
    assert live["alignment_summary"] == [{"reference": "reference.fa", "barcode": "barcode01", "read_count": 300, "pass_reads": 280, "pass_bases": 1_400_000}]
    assert "/var/lib/minknow" not in resp.text
    assert live["writer_throughput"] == {"bytes_written": 123_456_789, "reads_written": 5000, "files_written": 0}
    charts = live["charts"]
    assert charts["q_scores"]["buckets"] == [{"start": 8.0, "end": 12.0, "value": 200}, {"start": 12.0, "end": 16.0, "value": 800}]
    assert charts["q_accuracy"]["buckets"] == [{"start": 10.0, "end": 20.0, "value": 500}]
    assert charts["q_score_boxplots"][0]["median"] == 14.0
    assert charts["speed_boxplots"][0]["median"] == 410.0
    assert charts["temperature"] == [{"seconds": 60, "current": 35.1, "target": 35.0}]
    assert charts["bias_voltages"] == [{"seconds": 60, "voltage": -185.0}, {"seconds": 120, "voltage": -190.0}]
    assert live["channel_map"] == {
        "width": 2,
        "height": 2,
        "channels": [
            {"channel": 1, "x": 0, "y": 0, "state": "strand", "group": "sequencing"},
            {"channel": 2, "x": 1, "y": 0, "state": "pore", "group": "pore"},
            {"channel": 3, "x": 0, "y": 1, "state": "unavailable", "group": "recovering"},
            {"channel": 4, "x": 1, "y": 1, "state": "zero", "group": "inactive"},
        ],
    }

    # 2) Resilience when every optional stream raises an error
    broken_conn = _build_deep_connection(break_optional_streams=True)
    monkeypatch.setattr(host, "_connect_position", lambda _pos, **_kw: (fake_mgr, broken_conn))
    resilient = client.get(f"/api/ont/runs/{run_id}/live", params={"include_channels": "true"}).json()
    assert resilient["available"] is True
    assert resilient["totals"]["read_count"] == 5000
    assert resilient["charts"]["q_scores"] is None
    assert resilient["charts"]["q_accuracy"] is None
    assert resilient["charts"]["q_score_boxplots"] == []
    assert resilient["charts"]["speed_boxplots"] == []
    assert resilient["charts"]["temperature"] == []
    assert resilient["charts"]["bias_voltages"] == []
    assert resilient["alignment_summary"] == []
    assert resilient["run_until"] is None
    assert resilient["mux_scans"]  # unaffected!


# ---------------------------------------------------------------------------
# 10. Official Run Reports & MinKNOW Notifications
# ---------------------------------------------------------------------------


def test_official_run_reports_and_notifications(monkeypatch) -> None:
    run_id = asyncio.run(_seed_run(run_id="ont-run-rep-1", minknow_run_id="mnk-rep-1", state="completed"))

    # Host-agent report streaming (HTML + JSON) & Notifications
    marked_ids_seen: list[list[str]] = []

    def _gen_report(*, protocol_run_id, include_input_data, _timeout=15.0):
        if include_input_data:
            return iter([NS(input_data='{"protocol_run_id":"'), NS(input_data=f'{protocol_run_id}"}}')])
        return iter([NS(report_data="<html><body><h1>"), NS(report_data=f"Run {protocol_run_id}</h1></body></html>")])

    fake_conn = NS(
        protocol=NS(
            get_run_info=lambda *, run_id: NS(run_id=run_id),
            generate_run_report=_gen_report,
        )
    )
    fake_mgr = NS(
        flow_cell_positions=lambda: [NS(name="MD-105428", connect=lambda: fake_conn)],
        notifications_service=NS(
            stream_notifications=lambda *, include_updates_for_existing=False, _timeout=2.0: iter([
                NS(
                    notifications=[
                        NS(
                            id="notif-1",
                            read=False,
                            created_at=NS(seconds=1700009000),
                            content=NS(
                                type="NOTIFICATION_WARNING",
                                notification_code="DISK_LOW",
                                notification_text="Disk space below 20% on /var/lib/minknow/data",
                                extra_data={"position_id": "MD-105428"},
                            ),
                        )
                    ]
                )
            ]),
            mark_notifications_as_read=lambda *, ids: marked_ids_seen.append(list(ids)),
        ),
        log=NS(
            get_user_messages=lambda *, include_old_messages=True, _timeout=2.0: iter([
                NS(time=NS(seconds=1700009500), identifier="MUX_COMPLETE", user_message="Mux scan finished", severity="MESSAGE_SEVERITY_INFO", extra_data={"position": "MD-105428"}),
                NS(time=NS(seconds=1700009600), identifier="TRACE_NOISE", user_message="ignore trace", severity="MESSAGE_SEVERITY_TRACE", extra_data={}),
            ])
        ),
    )

    code, html_rep = host.generate_run_report("mnk-rep-1", report_format="html", manager_factory=lambda _c: fake_mgr)
    assert code == 200 and html_rep["format"] == "html" and "<h1>Run mnk-rep-1</h1>" in html_rep["content"]
    code, json_rep = host.generate_run_report("mnk-rep-1", report_format="json", manager_factory=lambda _c: fake_mgr)
    assert code == 200 and json_rep["format"] == "json" and '"mnk-rep-1"' in json_rep["content"]
    assert host.generate_run_report("mnk-rep-1", report_format="pdf", manager_factory=lambda _c: fake_mgr)[0] == 400

    host_notifs = host.list_notifications(manager_factory=lambda _c: fake_mgr)
    assert len(host_notifs["notifications"]) == 2  # TRACE message filtered out!
    assert host_notifs["notifications"][0]["source"] == "user_message"  # sorted newest first
    assert host_notifs["notifications"][1]["id"] == "notif-1" and host_notifs["notifications"][1]["severity"] == "warning"

    # Synthetic user-msg-* IDs are not sent to MinKNOW's mark_notifications_as_read
    user_msg_id = host_notifs["notifications"][0]["id"]
    code, mark_res = host.mark_notifications_read({"ids": ["notif-1", user_msg_id]}, manager_factory=lambda _c: fake_mgr)
    assert code == 200 and marked_ids_seen == [["notif-1"]]

    # --- Backend FastAPI routes ---
    def _api_host(method: str, path: str, payload=None, *, query=None, timeout=None):
        if path == "/ont/runs/mnk-rep-1/report":
            fmt = (query or {}).get("format", "html")
            return host.generate_run_report("mnk-rep-1", report_format=fmt, manager_factory=lambda _c: fake_mgr)[1]
        if path == "/ont/notifications":
            return host_notifs
        if path == "/ont/notifications/mark-read":
            return {"marked": len(payload["ids"]), "detail": "Marked read."}
        raise AssertionError(f"unexpected {method} {path}")

    monkeypatch.setattr(ont_run_control, "request_host_agent", _api_host)
    client = _build_api_client()

    # BMS-tracked run report (HTML + JSON + invalid format)
    r_html = client.get(f"/api/ont/runs/{run_id}/report", params={"format": "html"})
    assert r_html.status_code == 200 and r_html.json()["run_id"] == run_id and "<h1>Run mnk-rep-1</h1>" in r_html.json()["content"]
    r_json = client.get(f"/api/ont/runs/{run_id}/report", params={"format": "json"})
    assert r_json.status_code == 200 and r_json.json()["format"] == "json" and '"mnk-rep-1"' in r_json.json()["content"]
    assert client.get(f"/api/ont/runs/{run_id}/report", params={"format": "xml"}).status_code == 422

    # Position-level external MinKNOW run report
    r_ext_rep = client.get("/api/ont/positions/MD-105428/minknow-runs/mnk-rep-1/report", params={"format": "html"})
    assert r_ext_rep.status_code == 200 and r_ext_rep.json()["run_id"] == "mnk-rep-1"

    # Notifications GET scrubs host paths in message text; POST mark-read validates non-empty list
    r_notifs = client.get("/api/ont/notifications")
    assert r_notifs.status_code == 200
    assert len(r_notifs.json()["notifications"]) == 2
    assert "/var/lib/minknow/data" not in r_notifs.text  # path scrubbed to <path>!
    assert "<path>" in r_notifs.text

    assert client.post("/api/ont/notifications/mark-read", json={"ids": []}).status_code == 422
    r_mark = client.post("/api/ont/notifications/mark-read", json={"ids": ["notif-1"]})
    assert r_mark.status_code == 200 and r_mark.json()["marked"] == 1


# ---------------------------------------------------------------------------
# 11. Additional Edge Cases & bms_host_agent Complete Route Dispatch
# ---------------------------------------------------------------------------


def test_host_active_channel_selection_off_stereo_autoresolve_and_default_output_restore(monkeypatch) -> None:
    set_dirs: list[str] = []
    captured: list[dict[str, Any]] = []

    fake_conn = NS(
        device=NS(get_flow_cell_info=lambda: NS(has_flow_cell=True, has_adapter=False, product_code="FLO-MIN114")),
        protocol=NS(
            get_current_protocol_run=lambda: (_ for _ in ()).throw(RuntimeError("idle")),
            start_protocol=lambda *, identifier, args, user_info, target_run_until_criteria: (
                captured.append({"args": list(args)}) or NS(run_id="mnk-edge-1")
            ),
        ),
        instance=NS(
            get_default_output_directories=lambda: NS(output="/var/lib/minknow/data"),
            get_output_directories=lambda: NS(output="/var/lib/minknow/data/old_subdir"),
            set_output_directory=lambda *, path: set_dirs.append(path),
        ),
    )
    fake_mgr = NS(
        flow_cell_positions=lambda: [NS(name="MD-105428", connect=lambda: fake_conn)],
        find_basecall_configurations=lambda product, kit: [
            NS(
                simplex_models=[
                    NS(
                        name="dna_r10.4.1_e8.2_400bps_sup@v5.2.0",
                        stereo_models=[NS(name="dna_r10.4.1_e8.2_400bps_sup@v5.2.0_stereo@v1", outdated=False)],
                    )
                ]
            )
        ],
    )

    code, body = host.start_protocol(
        "MD-105428",
        {
            "confirm_start": True,
            "start_request_id": "ont-run-" + "c" * 32,
            "protocol_id": "sequencing/min114",
            "kit": "SQK-LSK114",
            "run_hours": 2.0,
            "basecalling_enabled": True,
            "simplex_model": "dna_r10.4.1_e8.2_400bps_sup@v5.2.0",
            "duplex": True,
            "sequencing": {"active_channel_selection": False},
            "run_until": {"stop_criteria": {"runtime_seconds": 7200}},
        },
        manager_factory=lambda _c: fake_mgr,
    )
    assert code == 201 and body["minknow_run_id"] == "mnk-edge-1"
    # Restored default output dir because output_subdirectory was omitted
    assert set_dirs == ["/var/lib/minknow/data"]
    args = captured[0]["args"]
    assert "--active_channel_selection=off" in args
    assert any("stereo_model='dna_r10.4.1_e8.2_400bps_sup@v5.2.0_stereo@v1'" in tok for tok in args)

    # Host also rejects unsafe output_subdirectory directly
    bad_code, bad_body = host.start_protocol(
        "MD-105428",
        {
            "confirm_start": True,
            "start_request_id": "ont-run-" + "d" * 32,
            "protocol_id": "sequencing/min114",
            "run_hours": 2.0,
            "basecalling_enabled": False,
            "output": {"output_subdirectory": "../escape"},
        },
        manager_factory=lambda _c: fake_mgr,
    )
    assert bad_code == 400 and "Output subdirectory" in bad_body["detail"]


def test_intent_validation_rejects_alignment_without_basecalling_and_barcodes_when_disabled(monkeypatch, tmp_path: Path) -> None:
    import paths

    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir()
    (inputs_dir / "ref.fa").write_text(">p\nACGT\n")
    monkeypatch.setattr(paths, "get_allowed_roots", lambda: {"inputs": inputs_dir})

    host_preflight_no_bc = {
        "position": "MD-105428",
        "device_type": "mk1d",
        "can_start": True,
        "blockers": [],
        "protocol_id": "sequencing/min114",
        "kit": "SQK-RBK114-24",
        "basecalling_enabled": False,
        "basecalling_options": {},
        "output_directories": {"output": "/var/lib/minknow/data"},
        "flow_cell": {"present": True, "flow_cell_id": "FAX01", "product_code": "FLO-MIN114"},
        "running": False,
    }
    monkeypatch.setattr(ont_run_control, "get_position_protocol_options", lambda *_a, **_kw: host_preflight_no_bc)
    client = _build_api_client()

    cat = client.get("/api/ont/positions/MD-105428/protocol-options", params={"kit": "SQK-RBK114-24", "basecalling_enabled": "false"}).json()
    opt = cat["options"][0]

    # Live alignment requires basecalling enabled
    r_align = client.post(
        "/api/ont/positions/MD-105428/run-intents",
        json={
            "option_id": opt["option_id"],
            "option_receipt_id": opt["option_receipt_id"],
            "alignment": {"reference_path": "inputs/ref.fa"},
        },
    )
    assert r_align.status_code == 422 and "basecalling" in r_align.text.lower()

    # Barcode samples rejected when barcoding.enabled=False
    r_bc = client.post(
        "/api/ont/positions/MD-105428/run-intents",
        json={
            "option_id": opt["option_id"],
            "option_receipt_id": opt["option_receipt_id"],
            "barcoding": {"enabled": False},
            "barcode_samples": [{"barcode": "barcode01", "alias": "sample_a"}],
        },
    )
    assert r_bc.status_code == 422 and "barcoding is disabled" in r_bc.text.lower()


def test_bms_host_agent_routes_dispatch_all_parity_endpoints(monkeypatch) -> None:
    seen: list[tuple[str, Any]] = []

    monkeypatch.setattr(bms_host_agent, "list_ont_notifications", lambda: {"notifications": [], "fake_or_demo_devices": False})
    monkeypatch.setattr(bms_host_agent, "mark_ont_notifications_read", lambda p: seen.append(("mark_read", p)) or (200, {"updated": True}))
    monkeypatch.setattr(bms_host_agent, "list_ont_hardware_checks", lambda position=None: {"hardware_checks": [], "position": position})
    monkeypatch.setattr(bms_host_agent, "ont_hardware_check_report", lambda cid: (200, {"hardware_check_id": cid, "content": "{}"}))
    monkeypatch.setattr(bms_host_agent, "stop_ont_hardware_check", lambda cid, p: (202, {"hardware_check_id": cid, "accepted": True}))
    monkeypatch.setattr(bms_host_agent, "ont_run_live_stats", lambda rid, include_channels=False: {"run_id": rid, "include_channels": include_channels})
    monkeypatch.setattr(bms_host_agent, "get_ont_run_until", lambda rid: (200, {"run_id": rid, "stop_criteria": {}}))
    monkeypatch.setattr(bms_host_agent, "update_ont_run_until", lambda rid, p: (200, {"run_id": rid, "updated": True}))
    monkeypatch.setattr(bms_host_agent, "ont_run_report", lambda rid, report_format="html": (200, {"run_id": rid, "format": report_format, "content": "<html/>"}))
    monkeypatch.setattr(bms_host_agent, "list_ont_flow_cell_checks", lambda pos: (200, {"position": pos, "checks": []}))
    monkeypatch.setattr(bms_host_agent, "begin_ont_flow_cell_check", lambda pos, p: (201, {"position": pos, "run_id": "pqc1"}))
    monkeypatch.setattr(bms_host_agent, "list_ont_position_runs", lambda pos: (200, {"position": pos, "runs": []}))
    monkeypatch.setattr(bms_host_agent, "ont_active_run_live_stats", lambda pos, include_channels=False: {"position": pos, "include_channels": include_channels})
    monkeypatch.setattr(bms_host_agent, "get_ont_active_run_until", lambda pos: (200, {"position": pos, "stop_criteria": {}}))
    monkeypatch.setattr(bms_host_agent, "update_ont_active_run_until", lambda pos, p: (200, {"position": pos, "updated": True}))
    monkeypatch.setattr(bms_host_agent, "ont_active_run_action", lambda pos, act, p: (202, {"position": pos, "action": act}))
    monkeypatch.setattr(bms_host_agent, "validate_ont_reference", lambda p: (200, {"valid": True}))
    monkeypatch.setattr(bms_host_agent, "add_ont_simulated_device", lambda p: (201, {"name": "MS1", "added": True}))
    monkeypatch.setattr(bms_host_agent, "remove_ont_simulated_device", lambda name, p: (200, {"name": name, "removed": True}))
    monkeypatch.setattr(bms_host_agent, "set_ont_position_temperature", lambda pos, p: (200, {"position": pos, "temperature": p["temperature"]}))
    monkeypatch.setattr(bms_host_agent, "set_ont_flow_cell_identity", lambda pos, p: (200, {"position": pos}))
    monkeypatch.setattr(bms_host_agent, "increment_ont_flow_cell_use_count", lambda pos, p: (200, {"position": pos}))
    monkeypatch.setattr(bms_host_agent, "pause_ont_protocol", lambda rid, p: (202, {"minknow_run_id": rid, "action": "pause"}))
    monkeypatch.setattr(bms_host_agent, "resume_ont_protocol", lambda rid, p: (202, {"minknow_run_id": rid, "action": "resume"}))
    monkeypatch.setattr(bms_host_agent, "trigger_ont_mux_scan", lambda rid, p: (202, {"minknow_run_id": rid, "action": "mux_scan"}))
    monkeypatch.setattr(bms_host_agent, "stop_ont_protocol", lambda rid, p: (202, {"minknow_run_id": rid, "accepted": True}))

    # GET routes
    assert bms_host_agent.ont_get_route_response("/ont/notifications")[0] == 200
    assert bms_host_agent.ont_get_route_response("/ont/hardware-checks?position=X1") == (200, {"hardware_checks": [], "position": "X1"})
    assert bms_host_agent.ont_get_route_response("/ont/hardware-checks/hc1/report") == (200, {"hardware_check_id": "hc1", "content": "{}"})
    assert bms_host_agent.ont_get_route_response("/ont/runs/r1/live?include_channels=1") == (200, {"run_id": "r1", "include_channels": True})
    assert bms_host_agent.ont_get_route_response("/ont/runs/r1/run-until") == (200, {"run_id": "r1", "stop_criteria": {}})
    assert bms_host_agent.ont_get_route_response("/ont/runs/r1/report?format=json") == (200, {"run_id": "r1", "format": "json", "content": "<html/>"})
    assert bms_host_agent.ont_get_route_response("/ont/positions/X1/flow-cell-checks") == (200, {"position": "X1", "checks": []})
    assert bms_host_agent.ont_get_route_response("/ont/positions/X1/runs") == (200, {"position": "X1", "runs": []})
    assert bms_host_agent.ont_get_route_response("/ont/positions/X1/active-run/live?include_channels=true") == (200, {"position": "X1", "include_channels": True})
    assert bms_host_agent.ont_get_route_response("/ont/positions/X1/active-run/run-until") == (200, {"position": "X1", "stop_criteria": {}})

    # POST routes
    assert bms_host_agent.ont_post_route_payload("/ont/validate-reference", {"reference_path": "/a"}) == (200, {"valid": True})
    assert bms_host_agent.ont_post_route_payload("/ont/simulated-devices", {"device_type": "minion"}) == (201, {"name": "MS1", "added": True})
    assert bms_host_agent.ont_post_route_payload("/ont/simulated-devices/MS1/remove", {"confirm_remove": True}) == (200, {"name": "MS1", "removed": True})
    assert bms_host_agent.ont_post_route_payload("/ont/notifications/mark-read", {"ids": ["n1"]}) == (200, {"updated": True})
    assert bms_host_agent.ont_post_route_payload("/ont/hardware-checks/hc1/stop", {"confirm_stop": True}) == (202, {"hardware_check_id": "hc1", "accepted": True})
    assert bms_host_agent.ont_post_route_payload("/ont/positions/X1/temperature", {"temperature": 35.0}) == (200, {"position": "X1", "temperature": 35.0})
    assert bms_host_agent.ont_post_route_payload("/ont/positions/X1/flow-cell-identity", {"flow_cell_id": "F1"}) == (200, {"position": "X1"})
    assert bms_host_agent.ont_post_route_payload("/ont/positions/X1/flow-cell-wash", {"confirm_increment": True}) == (200, {"position": "X1"})
    assert bms_host_agent.ont_post_route_payload("/ont/positions/X1/flow-cell-check", {"confirm_start": True}) == (201, {"position": "X1", "run_id": "pqc1"})
    for act in ("pause", "resume", "mux-scan", "stop"):
        assert bms_host_agent.ont_post_route_payload(f"/ont/positions/X1/active-run/{act}", {}) == (202, {"position": "X1", "action": act})
    assert bms_host_agent.ont_post_route_payload("/ont/positions/X1/active-run/run-until", {"stop_criteria": {}}) == (200, {"position": "X1", "updated": True})
    assert bms_host_agent.ont_post_route_payload("/ont/runs/r1/pause", {"confirm_pause": True}) == (202, {"minknow_run_id": "r1", "action": "pause"})
    assert bms_host_agent.ont_post_route_payload("/ont/runs/r1/resume", {"confirm_resume": True}) == (202, {"minknow_run_id": "r1", "action": "resume"})
    assert bms_host_agent.ont_post_route_payload("/ont/runs/r1/mux-scan", {"confirm_mux_scan": True}) == (202, {"minknow_run_id": "r1", "action": "mux_scan"})
    assert bms_host_agent.ont_post_route_payload("/ont/runs/r1/stop", {"confirm_stop": True}) == (202, {"minknow_run_id": "r1", "accepted": True})
    assert bms_host_agent.ont_post_route_payload("/ont/runs/r1/run-until", {"stop_criteria": {}}) == (200, {"run_id": "r1", "updated": True})


# ---------------------------------------------------------------------------
# 12. Security & Validation Audit Regressions (Defects 1-6)
# ---------------------------------------------------------------------------


def test_supported_device_types_gate_catalog_preflight_and_start(monkeypatch) -> None:
    # Every device type declared in ont_device_control.SUPPORTED_DEVICE_TYPES passes.
    for entry in ont_device_control.SUPPORTED_DEVICE_TYPES:
        dev_id = entry["id"]
        assert ont_run_control._catalog_blockers({"device_type": dev_id, "protocol_id": "seq/p", "blockers": []}) == []
        preflight = ont_run_control.build_start_preflight(
            position={"position": "POS-1", "device_type": dev_id, "running": False, "flow_cell": {"present": True}},
            kit="SQK-LSK114",
            basecalling_enabled=False,
            output_directories={"output": "/var/lib/minknow/data"},
        )
        assert preflight["can_start"] is True and preflight["blockers"] == []

    # Unsupported / unknown / blank device types are blocked everywhere.
    for bad_dev in ("unknown", "unsupported_sequencer", "", None):
        blockers = ont_run_control._catalog_blockers({"device_type": bad_dev, "protocol_id": "seq/p", "blockers": []})
        assert "unsupported_device_type" in blockers
        preflight = ont_run_control.build_start_preflight(
            position={"position": "POS-1", "device_type": bad_dev, "running": False, "flow_cell": {"present": True}},
            kit="SQK-LSK114",
            basecalling_enabled=False,
            output_directories={"output": "/var/lib/minknow/data"},
        )
        assert preflight["can_start"] is False
        assert "unsupported_device_type" in preflight["blockers"]

    # API protocol-options and start revalidation refuse unsupported device types.
    current_dev = {"type": "mk1d"}

    def _host_opts(method: str, path: str, payload=None, *, query=None, timeout=None):
        return {
            "position": "POS-GATE",
            "device_type": current_dev["type"],
            "can_start": True,
            "blockers": [],
            "protocol_id": "sequencing/test:FLO-MIN114:SQK-LSK114",
            "kit": "SQK-LSK114",
            "available_kits": ["SQK-LSK114"],
            "basecalling_enabled": False,
            "basecalling_options": {},
            "output_directories": {"output": "/var/lib/minknow/data"},
            "flow_cell": {"present": True, "flow_cell_id": "FC-GATE", "product_code": "FLO-MIN114"},
            "running": False,
        }

    monkeypatch.setattr(ont_run_control, "request_host_agent", _host_opts)
    client = _build_api_client()

    # First arm an intent while device_type is supported.
    cat_ok = client.get("/api/ont/positions/POS-GATE/protocol-options", params={"kit": "SQK-LSK114", "basecalling_enabled": "false"})
    assert cat_ok.status_code == 200 and cat_ok.json()["can_start"] is True
    opt = cat_ok.json()["options"][0]
    armed = client.post(
        "/api/ont/positions/POS-GATE/run-intents",
        json={"option_id": opt["option_id"], "option_receipt_id": opt["option_receipt_id"], "sample_id": "s1", "experiment_group": "g1"},
    )
    assert armed.status_code == 200
    run_id = armed.json()["id"]

    # Now switch device_type to unsupported: catalog blocks AND start refuses.
    current_dev["type"] = "unsupported_sequencer"
    cat_bad = client.get("/api/ont/positions/POS-GATE/protocol-options", params={"kit": "SQK-LSK114", "basecalling_enabled": "false"})
    assert cat_bad.status_code == 200
    assert cat_bad.json()["can_start"] is False
    assert cat_bad.json()["blockers"] == ["unsupported_device_type"]
    assert cat_bad.json()["options"] == []

    started = client.post(f"/api/ont/runs/{run_id}/start", json={"confirm_start": True, "intent_generation": armed.json()["observed_generation"]})
    assert started.status_code == 409
    assert "unsupported_device_type" in started.text


def test_adopt_run_and_position_report_reject_bogus_and_wrong_position_ids(monkeypatch) -> None:
    # 1. Host-agent observe_run returns explicit found & position fields.
    monkeypatch.setattr(
        host,
        "discover_status",
        lambda: {
            "implementation_status": host.MINKNOW_STATUS_CONFIGURED,
            "live_devices": [
                {
                    "position": "POS-A",
                    "current_protocol": {"run_id": "run-on-a", "state": "PROTOCOL_RUNNING"},
                    "output_directories": {},
                },
                {
                    "position": "POS-B",
                    "current_protocol": {"run_id": "run-on-b", "state": "PROTOCOL_COMPLETED"},
                    "output_directories": {},
                },
            ],
        },
    )
    monkeypatch.setattr(host, "_run_info", lambda _pos, _rid: None)
    obs_ok = host.observe_run("run-on-b")
    assert obs_ok["found"] is True and obs_ok["position"] == "POS-B"
    obs_missing = host.observe_run("bogus-nonexistent-run")
    assert obs_missing["found"] is False and obs_missing["position"] is None and obs_missing["status"] == "unknown"

    # 2. Host-agent generate_run_report enforces position filter when passed.
    def _gen_report(*, protocol_run_id, include_input_data, _timeout=15.0):
        return iter([NS(report_data=f"<html><body><h1>{protocol_run_id}</h1></body></html>")])

    conn_a = NS(protocol=NS(get_run_info=lambda *, run_id: NS(run_id=run_id) if run_id == "run-on-a" else (_ for _ in ()).throw(RuntimeError("not found")), generate_run_report=_gen_report))
    conn_b = NS(protocol=NS(get_run_info=lambda *, run_id: NS(run_id=run_id) if run_id == "run-on-b" else (_ for _ in ()).throw(RuntimeError("not found")), generate_run_report=_gen_report))
    fake_mgr = NS(flow_cell_positions=lambda: [NS(name="POS-A", connect=lambda: conn_a), NS(name="POS-B", connect=lambda: conn_b)])

    assert host.generate_run_report("run-on-b", position="POS-A", manager_factory=lambda _c: fake_mgr)[0] == 404
    assert host.generate_run_report("bogus-run", position="POS-A", manager_factory=lambda _c: fake_mgr)[0] == 404
    code_ok, rep_ok = host.generate_run_report("run-on-b", position="POS-B", manager_factory=lambda _c: fake_mgr)
    assert code_ok == 200 and rep_ok["position"] == "POS-B"

    # 3. API adopt-run & position report return 404 for bogus and wrong-position IDs and never write SQLite rows.
    from sqlalchemy import select
    from services.host_agent_client import HostAgentRequestError

    async def _count_runs() -> int:
        async with ont_run_control.async_session() as session:
            rows = (await session.execute(select(OntInstrumentRun))).scalars().all()
            return len(rows)

    before_count = asyncio.run(_count_runs())

    def _api_host(method: str, path: str, payload=None, *, query=None, timeout=None):
        if path == "/ont/positions/POS-A/runs":
            return {"position": "POS-A", "runs": [{"minknow_run_id": "run-on-a", "state": "PROTOCOL_RUNNING"}]}
        if path == "/ont/positions/POS-B/runs":
            return {"position": "POS-B", "runs": [{"minknow_run_id": "run-on-b", "state": "PROTOCOL_COMPLETED"}]}
        if path.startswith("/ont/runs/") and path.endswith("/report"):
            rid = path.removeprefix("/ont/runs/").removesuffix("/report")
            pos = (query or {}).get("position")
            code, body = host.generate_run_report(rid, report_format=(query or {}).get("format", "html"), position=pos, manager_factory=lambda _c: fake_mgr)
            if code >= 400:
                raise HostAgentRequestError(status_code=code, url=path, detail=body)
            return body
        if path.startswith("/ont/runs/"):
            rid = path.removeprefix("/ont/runs/")
            return host.observe_run(rid)
        raise AssertionError(f"unexpected {method} {path}")

    monkeypatch.setattr(ont_run_control, "request_host_agent", _api_host)
    client = _build_api_client()

    assert client.post("/api/ont/positions/POS-A/adopt-run", json={"minknow_run_id": "bogus-nonexistent-run"}).status_code == 404
    assert client.post("/api/ont/positions/POS-A/adopt-run", json={"minknow_run_id": "run-on-b"}).status_code == 404
    assert asyncio.run(_count_runs()) == before_count

    assert client.get("/api/ont/positions/POS-A/minknow-runs/bogus-nonexistent-run/report").status_code == 404
    assert client.get("/api/ont/positions/POS-A/minknow-runs/run-on-b/report").status_code == 404
    r_valid = client.get("/api/ont/positions/POS-B/minknow-runs/run-on-b/report")
    assert r_valid.status_code == 200 and "run-on-b" in r_valid.json()["content"]


def test_report_path_scrubber_preserves_json_html_and_strips_host_paths(monkeypatch) -> None:
    import json
    from lib import ont_minknow_telemetry as telemetry

    raw_json = json.dumps({
        "output_path": "/var/lib/minknow/data/./exp1/sample1/20261201_run",
        "config_toml": "/opt/ont/minknow/conf/package/sequencing/seq.toml",
        "nested": [
            {"note": "Copied from /home/example/refs/p.fa and /tmp/staging/x.bed to /var/tmp/bms/out"},
            {"url": "https://nanoporetech.com/support/docs"},
        ],
    })
    scrubbed_json = telemetry.scrub_report_content(raw_json, report_format="json")
    parsed = json.loads(scrubbed_json)
    assert parsed["output_path"] == "<redacted-path>"
    assert parsed["config_toml"] == "<redacted-path>"
    assert parsed["nested"][1]["url"] == "https://nanoporetech.com/support/docs"
    for bad in ("/var/lib/minknow", "/opt/ont", "/home/example", "/tmp/staging", "/var/tmp/bms"):
        assert bad not in scrubbed_json

    raw_html = (
        '<!doctype html><html><head><link href="https://fonts.googleapis.com/css2?family=Noto+Sans" rel="stylesheet" />'
        '<script>const reportData={"data_location":"/var/lib/minknow/data/run_1","url":"https://nanoporetech.com/a"};</script>'
        '<script type="module">/* license */var re=/var/g;const u="https://reactjs.org/docs";</script>'
        '</head><body><div>Saved in /home/example/out and /etc/minknow/conf</div></body></html>'
    )
    scrubbed_html = telemetry.scrub_report_content(raw_html, report_format="html")
    for bad in ("/var/lib/minknow", "/home/example", "/etc/minknow"):
        assert bad not in scrubbed_html
    assert "/* license */var re=/var/g;" in scrubbed_html
    assert "https://fonts.googleapis.com/css2?family=Noto+Sans" in scrubbed_html
    assert "https://nanoporetech.com/a" in scrubbed_html
    assert "</div></body></html>" in scrubbed_html

    # Verify defensive scrubbing in ont_run_control even if host-agent returned unscrubbed bytes.
    monkeypatch.setattr(
        ont_run_control,
        "request_host_agent",
        lambda method, path, payload=None, *, query=None, timeout=None: (
            {"hardware_check_id": "hc-raw", "format": "json", "content": raw_json}
            if "hardware-checks" in path
            else {"run_id": "mnk-raw", "position": "POS-A", "format": "html", "content": raw_html}
        ),
    )
    client = _build_api_client()
    hc_res = client.get("/api/ont/hardware-checks/hc-raw/report")
    assert hc_res.status_code == 200
    assert "/var/lib/minknow" not in hc_res.text and "/opt/ont" not in hc_res.text
    assert json.loads(hc_res.json()["content"])["output_path"] == "<redacted-path>"
    pos_res = client.get("/api/ont/positions/POS-A/minknow-runs/mnk-raw/report")
    assert pos_res.status_code == 200
    assert "/var/lib/minknow" not in pos_res.text and "/home/example" not in pos_res.text


def test_grpc_exception_and_localhost_port_redaction_everywhere(monkeypatch, tmp_path: Path) -> None:
    from services.host_agent_client import HostAgentRequestError

    class _InactiveRpcError(Exception):
        def details(self) -> str:
            return "failed to connect to all addresses; last error: UNKNOWN: ipv4:127.0.0.1:9502: /var/lib/minknow/data/run"

        def __str__(self) -> str:
            return (
                "<_InactiveRpcError of RPC that terminated with:\n"
                "\tstatus = StatusCode.UNAVAILABLE\n"
                "\tdetails = \"failed to connect to all addresses; ipv4:127.0.0.1:9502\"\n"
                "\tdebug_error_string = \"UNKNOWN:Error received from peer ipv4:127.0.0.1:9502 {grpc_message:'bad', file:'/var/lib/minknow/x'}\">"
            )

    raw_exc = _InactiveRpcError()
    forbidden = ("_InactiveRpcError", "StatusCode.", "debug_error_string", "grpc_message", "127.0.0.1", "localhost:9502", "9502", "/var/lib/minknow")

    # 1. Host-agent _safe_grpc_detail and gRPC handlers
    safe_msg = host._safe_grpc_detail(raw_exc, "MinKNOW is unreachable")
    assert safe_msg == "MinKNOW is unreachable"
    code, body = host.stop_protocol("mnk-1", {"confirm_stop": True}, manager_factory=lambda _c: (_ for _ in ()).throw(raw_exc))
    assert code == 503
    for token in forbidden:
        assert token not in body["detail"]

    # 2. ont_device_control _safe_text and _safe_host_error_detail
    host_err = HostAgentRequestError(status_code=502, url="http://127.0.0.1/ont/runs/mnk-grpc-1/stop", detail={"detail": f"MinKNOW refused: {raw_exc} localhost:9502"})
    cleaned_detail = ont_device_control._safe_host_error_detail(host_err, "Fallback error")
    for token in forbidden:
        assert token not in cleaned_detail
    assert ont_device_control._safe_text(str(raw_exc)) is None
    assert "127.0.0.1" not in (ont_device_control._safe_text("Error on 127.0.0.1:9502 and localhost:9502") or "")

    # 3. ont_run_control stop_instrument_run & validate_reference_files
    run_id = asyncio.run(_seed_run(run_id="ont-run-grpc-1", minknow_run_id="mnk-grpc-1", state="running"))
    monkeypatch.setattr(ont_run_control, "request_host_agent", lambda *a, **kw: (_ for _ in ()).throw(host_err))
    client = _build_api_client()
    stop_res = client.post(f"/api/ont/runs/{run_id}/stop", json={"confirm_stop": True})
    assert stop_res.status_code == 409
    for token in forbidden:
        assert token not in stop_res.text

    import paths

    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir()
    ref = inputs_dir / "a.fa"
    ref.write_text(">s1\nACGT\n")
    monkeypatch.setattr(paths, "get_allowed_roots", lambda: {"inputs": inputs_dir})
    monkeypatch.setattr(
        ont_run_control,
        "request_host_agent",
        lambda *a, **kw: {
            "valid": False,
            "reference": {"valid": False, "sequence_count": None, "total_length": None, "error": str(raw_exc)},
            "bed": {"valid": False, "error": f"ipv4:127.0.0.1:9502 {raw_exc}"},
        },
    )
    val_res = client.post("/api/ont/validate-reference", json={"reference_path": "inputs/a.fa"})
    assert val_res.status_code == 200
    for token in forbidden:
        assert token not in val_res.text
    assert val_res.json()["reference"]["error"] == "Reference validation failed"
    assert val_res.json()["bed"]["error"] == "BED validation failed"


def test_host_agent_path_confinement_eliminates_oracle_and_blocks_symlink_escape(monkeypatch, tmp_path: Path) -> None:
    allowed = tmp_path / "allowed_inputs"
    allowed.mkdir()
    outside = tmp_path / "outside_secret"
    outside.mkdir()
    secret_file = outside / "secret.fa"
    secret_file.write_text(">secret\nAAAA\n")
    valid_file = allowed / "ok.fa"
    valid_file.write_text(">ok\nACGT\n")
    escaping_link = allowed / "escape.fa"
    escaping_link.symlink_to(secret_file)

    monkeypatch.setenv("BMS_HOST_AGENT_ALLOWED_INPUT_ROOTS", str(allowed))
    monkeypatch.setenv("BMS_ONT_ADAPTIVE_SAMPLING_DIR", str(tmp_path / "staging"))

    # Existing outside file, nonexistent outside file, traversal, and escaping symlink all get the exact same 400.
    for probe in (
        str(secret_file),
        str(outside / "definitely_does_not_exist_12345.fa"),
        str(allowed / ".." / "outside_secret" / "secret.fa"),
        str(escaping_link),
        "/etc/passwd",
        "/etc/definitely_not_a_real_file_98765",
    ):
        code, body = host.validate_reference({"reference_path": probe})
        assert code == 400, probe
        assert body == {"detail": "Path is outside allowed input directories", "fake_or_demo_devices": False}, (probe, body)

    # Out-of-root bed_path with valid reference_path is also rejected before is_file().
    code, body = host.validate_reference({"reference_path": str(valid_file), "bed_path": str(escaping_link)})
    assert code == 400 and body["detail"] == "Path is outside allowed input directories"

    # _stage_readable_file rejects escaping symlinks and outside paths cleanly.
    for bad_src in (str(secret_file), str(escaping_link), "/etc/passwd"):
        with pytest.raises(ValueError, match="Path is outside allowed input directories"):
            host._stage_readable_file("req-1", bad_src, "ref", {".fa"}, ".fa")


# ---------------------------------------------------------------------------
# Remaining MinKNOW Instrument Control Gaps (N50, Dirs, History, Log/Dump,
# Overrides, Analysis State, Device Admin Restart)
# ---------------------------------------------------------------------------


def test_live_read_length_n50_telemetry_and_projection(monkeypatch) -> None:
    conn_ok = NS(
        statistics=NS(
            read_length_n50=lambda acquisition_run_id, _timeout=2.0: NS(
                n50_data=NS(estimated_n50=4123.456, basecalled_n50=3987.5)
            )
        )
    )
    assert telemetry.read_length_n50(conn_ok, "acq-1") == {
        "estimated_n50": 4123.46,
        "basecalled_n50": 3987.5,
    }

    # Error degrades gracefully to None
    conn_err = NS(
        statistics=NS(
            read_length_n50=lambda **_kw: (_ for _ in ()).throw(RuntimeError("UNAVAILABLE"))
        )
    )
    assert telemetry.read_length_n50(conn_err, "acq-1") is None

    # run_live_stats includes read_length_n50
    fake_conn = NS(
        protocol=NS(
            get_run_info=lambda run_id: NS(
                run_id=run_id,
                state="PROTOCOL_RUNNING",
                phase="PHASE_SEQUENCING",
                can_pause=True,
                can_trigger_mux_scan=True,
                acquisition_run_ids=["acq-n50-1"],
            )
        ),
        acquisition=NS(
            get_acquisition_info=lambda run_id: NS(
                run_id=run_id,
                start_time=NS(seconds=1700000000),
                end_time=NS(seconds=0),
                config_summary=NS(basecalling_enabled=True, channel_count=512),
                yield_summary=NS(
                    read_count=100,
                    basecalled_pass_read_count=90,
                    basecalled_fail_read_count=10,
                    basecalled_pass_bases=400000,
                    basecalled_fail_bases=20000,
                    estimated_selected_bases=420000,
                    fraction_basecalled=0.95,
                    fraction_skipped=0.05,
                ),
            )
        ),
        statistics=NS(
            read_length_n50=lambda acquisition_run_id, _timeout=2.0: NS(
                n50_data=NS(estimated_n50=5200.0, basecalled_n50=5100.25)
            )
        ),
    )
    fake_pos = NS(name="MD-N50", connect=lambda: fake_conn)
    fake_mgr = NS(flow_cell_positions=lambda: [fake_pos])
    monkeypatch.setattr(
        host,
        "discover_status",
        lambda **_kw: {
            "implementation_status": host.MINKNOW_STATUS_CONFIGURED,
            "live_devices": [{"position": "MD-N50"}],
        },
    )
    monkeypatch.setattr(host, "_statistics_module", lambda: NS(EstimatedBases=1, ReadLengths=1))
    live = host.run_live_stats("mnk-n50-1", manager_factory=lambda _c: fake_mgr)
    assert live["available"] is True
    assert live["read_length_n50"] == {"estimated_n50": 5200.0, "basecalled_n50": 5100.25}

    # Backend projection preserves valid read_length_n50 and drops invalid shapes
    projected = ont_run_control._project_live_telemetry(
        live,
        run_id="ont-run-n50",
        state="running",
        samples={},
        barcoding=False,
        include_channels=False,
    )
    assert projected["read_length_n50"] == {"estimated_n50": 5200.0, "basecalled_n50": 5100.25}
    assert ont_run_control._sanitize_read_length_n50({"estimated_n50": True, "basecalled_n50": float("nan")}) is None


def test_host_agent_output_and_reads_directory_confinement(monkeypatch, tmp_path: Path) -> None:
    allowed_root = tmp_path / "reads_root"
    allowed_root.mkdir()
    target_dir = allowed_root / "run_reads"
    target_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    escape_link = allowed_root / "escape_link"
    escape_link.symlink_to(outside_dir)
    monkeypatch.setenv("BMS_HOST_AGENT_ALLOWED_READS_ROOTS", str(allowed_root))

    current_reads = [str(allowed_root)]
    set_calls: list[str] = []

    def _set_reads(path: str) -> None:
        set_calls.append(path)
        current_reads[0] = path

    conn = NS(
        instance=NS(
            get_output_directories=lambda: NS(
                output=str(allowed_root),
                reads=current_reads[0],
                log="/var/log/minknow",
            ),
            set_reads_directory=_set_reads,
        )
    )
    fake_mgr = NS(flow_cell_positions=lambda: [NS(name="MD-105428", connect=lambda: conn)])
    monkeypatch.setattr(host, "build_manager", lambda _c: fake_mgr)

    code, body = bms_host_agent.ont_get_route_response("/ont/positions/MD-105428/output-directories")
    assert code == 200
    assert body["output_directories"]["reads"] == str(allowed_root)

    # Valid confined directory succeeds
    code, body = bms_host_agent.ont_post_route_payload(
        "/ont/positions/MD-105428/reads-directory",
        {"path": str(target_dir)},
    )
    assert code == 200
    assert set_calls == [str(target_dir.resolve())]
    assert body["reads_directory"] == str(target_dir.resolve())
    assert body["output_directories"]["reads"] == str(target_dir.resolve())

    # Relative, outside, traversal, and symlink escape all rejected with 400 before RPC
    for bad in (
        "",
        "relative/reads",
        str(outside_dir),
        str(allowed_root / ".." / "outside"),
        str(escape_link),
        "/etc/passwd",
    ):
        code, body = bms_host_agent.ont_post_route_payload(
            "/ont/positions/MD-105428/reads-directory",
            {"path": bad},
        )
        assert code == 400, bad
    assert len(set_calls) == 1


def test_host_agent_clear_protocol_history_explicit_and_clear_all(monkeypatch) -> None:
    cleared_batches: list[list[str]] = []
    active_run = [NS(run_id="run-active", state="PROTOCOL_RUNNING")]
    all_runs = [["run-old-1", "run-old-2", "run-active"]]

    conn = NS(
        protocol=NS(
            get_current_protocol_run=lambda: active_run[0],
            list_protocol_runs=lambda: NS(run_ids=list(all_runs[0])),
            clear_protocol_history_data=lambda protocol_ids: cleared_batches.append(list(protocol_ids)),
        )
    )
    fake_mgr = NS(flow_cell_positions=lambda: [NS(name="MD-105428", connect=lambda: conn)])
    monkeypatch.setattr(host, "build_manager", lambda _c: fake_mgr)

    # Empty rejected with 400
    code, _ = bms_host_agent.ont_post_route_payload("/ont/positions/MD-105428/clear-history", {})
    assert code == 400
    code, _ = bms_host_agent.ont_post_route_payload("/ont/positions/MD-105428/clear-history", {"protocol_ids": []})
    assert code == 400

    # Explicit IDs
    code, body = bms_host_agent.ont_post_route_payload(
        "/ont/positions/MD-105428/clear-history",
        {"protocol_ids": ["run-old-1"]},
    )
    assert code == 200
    assert body["cleared_protocol_ids"] == ["run-old-1"]
    assert cleared_batches[-1] == ["run-old-1"]

    # clear_all excludes active run
    code, body = bms_host_agent.ont_post_route_payload(
        "/ont/positions/MD-105428/clear-history",
        {"clear_all": True},
    )
    assert code == 200
    assert body["cleared_protocol_ids"] == ["run-old-1", "run-old-2"]
    assert "run-active" not in body["cleared_protocol_ids"]
    assert cleared_batches[-1] == ["run-old-1", "run-old-2"]

    # clear_all when only active run exists -> 400
    all_runs[0] = ["run-active"]
    code, _ = bms_host_agent.ont_post_route_payload(
        "/ont/positions/MD-105428/clear-history",
        {"clear_all": True},
    )
    assert code == 400


def test_host_agent_log_note_dump_state_overrides_analysis_and_admin_restart(monkeypatch) -> None:
    sent_logs: list[dict[str, Any]] = []
    dumped: list[bool] = []
    bias_calls: list[float] = []
    sr_calls: list[int] = []
    reset_calls: list[bool] = []
    analysis_state = [True, True]
    admin_restarts: list[str] = []

    conn = NS(
        log=NS(
            send_user_message=lambda severity, identifier, user_message: sent_logs.append(
                {"severity": severity, "identifier": identifier, "user_message": user_message}
            )
        ),
        device=NS(
            dump_state=lambda: dumped.append(True),
            set_bias_voltage=lambda bias_voltage: bias_calls.append(bias_voltage),
            get_bias_voltage=lambda: NS(bias_voltage=bias_calls[-1] if bias_calls else -180.0),
            set_sample_rate=lambda sample_rate: (sr_calls.append(sample_rate), NS(real_sample_rate=sample_rate))[1],
            reset_device_settings=lambda: reset_calls.append(True),
        ),
        analysis_configuration=NS(
            get_summary=lambda: NS(analysis_enabled=analysis_state[0], basecalling_enabled=analysis_state[1]),
            set_analysis_enabled_state=lambda enable: analysis_state.__setitem__(0, bool(enable)),
        ),
    )
    fake_mgr = NS(
        flow_cell_positions=lambda: [NS(name="MD-105428", connect=lambda: conn)],
        rpc=NS(restart_device_admin_service=lambda: admin_restarts.append("rpc")),
    )
    monkeypatch.setattr(host, "build_manager", lambda _c: fake_mgr)

    # Log note valid + invalid (empty / trace)
    code, body = bms_host_agent.ont_post_route_payload(
        "/ont/positions/MD-105428/log-note",
        {"message": "Added wash buffer", "severity": "warning", "identifier": "bms.wash"},
    )
    assert code == 200 and body["sent"] is True and body["severity"] == "warning"
    assert sent_logs[-1]["user_message"] == "Added wash buffer"
    assert sent_logs[-1]["identifier"] == "bms.wash"

    for bad_payload in ({"message": ""}, {"message": "   "}, {"message": "hi", "severity": "trace"}, {"message": "hi", "severity": "TRACE"}):
        code, _ = bms_host_agent.ont_post_route_payload("/ont/positions/MD-105428/log-note", bad_payload)
        assert code == 400, bad_payload

    # Dump state
    code, body = bms_host_agent.ont_post_route_payload("/ont/positions/MD-105428/dump-state", {})
    assert code == 200 and body["dumped"] is True and dumped == [True]

    # Bias voltage boundaries
    code, body = bms_host_agent.ont_post_route_payload("/ont/positions/MD-105428/bias-voltage", {"bias_voltage": -210.5})
    assert code == 200 and body["bias_voltage"] == -210.5
    for bad_bv in (-301, 300.1, True, "-180", float("nan")):
        code, _ = bms_host_agent.ont_post_route_payload("/ont/positions/MD-105428/bias-voltage", {"bias_voltage": bad_bv})
        assert code == 400, bad_bv

    # Sample rate boundaries
    code, body = bms_host_agent.ont_post_route_payload("/ont/positions/MD-105428/sample-rate", {"sample_rate": 5000})
    assert code == 200 and body["sample_rate"] == 5000 and body["real_sample_rate"] == 5000
    for bad_sr in (999, 20001, True, 5000.5, "5000"):
        code, _ = bms_host_agent.ont_post_route_payload("/ont/positions/MD-105428/sample-rate", {"sample_rate": bad_sr})
        assert code == 400, bad_sr

    # Reset settings requires confirm=true
    code, _ = bms_host_agent.ont_post_route_payload("/ont/positions/MD-105428/reset-settings", {"confirm": False})
    assert code == 400
    code, body = bms_host_agent.ont_post_route_payload("/ont/positions/MD-105428/reset-settings", {"confirm": True})
    assert code == 200 and body["reset"] is True and reset_calls == [True]

    # Analysis state GET & POST
    code, body = bms_host_agent.ont_get_route_response("/ont/positions/MD-105428/analysis-state")
    assert code == 200 and body["analysis_enabled"] is True and body["basecalling_enabled"] is True
    code, _ = bms_host_agent.ont_post_route_payload("/ont/positions/MD-105428/analysis-state", {"enable": "yes"})
    assert code == 400
    code, body = bms_host_agent.ont_post_route_payload("/ont/positions/MD-105428/analysis-state", {"enable": False})
    assert code == 200 and body["analysis_enabled"] is False

    # Restart device admin service
    code, _ = bms_host_agent.ont_post_route_payload("/ont/admin/restart-device-admin", {"confirm": False})
    assert code == 400
    code, body = bms_host_agent.ont_post_route_payload("/ont/admin/restart-device-admin", {"confirm": True})
    assert code == 202 and body["accepted"] is True and admin_restarts == ["rpc"]


def test_fastapi_routes_for_remaining_minknow_controls(monkeypatch) -> None:
    calls: list[tuple[str, str, Any]] = []

    def fake_request_host_agent(method: str, path: str, payload: Any = None, **_kw: Any) -> dict[str, Any]:
        calls.append((method, path, payload))
        if path.endswith("/output-directories"):
            return {"position": "MD-105428", "output_directories": {"output": "/var/lib/minknow/data", "reads": "/var/lib/minknow/data/reads"}}
        if path.endswith("/reads-directory"):
            return {"position": "MD-105428", "reads_directory": payload["path"], "output_directories": {"reads": payload["path"]}}
        if path.endswith("/clear-history"):
            ids = payload.get("protocol_ids") or ["run-1"]
            return {"position": "MD-105428", "cleared_protocol_ids": ids, "cleared_count": len(ids)}
        if path.endswith("/log-note"):
            return {"position": "MD-105428", "sent": True, "severity": payload["severity"], "identifier": payload.get("identifier", "bms.operator_note")}
        if path.endswith("/dump-state"):
            return {"position": "MD-105428", "dumped": True, "detail": "Dumped"}
        if path.endswith("/bias-voltage"):
            return {"position": "MD-105428", "bias_voltage": payload["bias_voltage"]}
        if path.endswith("/sample-rate"):
            return {"position": "MD-105428", "sample_rate": payload["sample_rate"], "real_sample_rate": payload["sample_rate"]}
        if path.endswith("/reset-settings"):
            return {"position": "MD-105428", "reset": True, "detail": "Reset"}
        if path.endswith("/analysis-state") and method == "GET":
            return {"position": "MD-105428", "analysis_enabled": True, "basecalling_enabled": False}
        if path.endswith("/analysis-state") and method == "POST":
            return {"position": "MD-105428", "analysis_enabled": payload["enable"], "basecalling_enabled": False}
        if path == "/ont/admin/restart-device-admin":
            return {"action": "restart_device_admin", "accepted": True, "detail": "Restart requested."}
        raise AssertionError(f"unexpected path: {method} {path}")

    monkeypatch.setattr(ont_run_control, "request_host_agent", fake_request_host_agent)
    monkeypatch.setattr(ont_device_control, "request_host_agent", fake_request_host_agent)
    client = _build_api_client()

    # 1. Output & reads directory
    res = client.get("/api/ont/positions/MD-105428/output-directories")
    assert res.status_code == 200 and res.json()["output_directories"]["reads"] == "/var/lib/minknow/data/reads"
    assert client.post("/api/ont/positions/MD-105428/reads-directory", json={"path": "relative/dir"}).status_code == 422
    res = client.post("/api/ont/positions/MD-105428/reads-directory", json={"path": "/var/lib/minknow/data/custom"})
    assert res.status_code == 200 and res.json()["reads_directory"] == "/var/lib/minknow/data/custom"

    # 2. Clear history
    assert client.post("/api/ont/positions/MD-105428/clear-history", json={}).status_code == 422
    res = client.post("/api/ont/positions/MD-105428/clear-history", json={"clear_all": True})
    assert res.status_code == 200 and res.json()["cleared_count"] == 1

    # 3. Log note & dump state
    assert client.post("/api/ont/positions/MD-105428/log-note", json={"message": "x", "severity": "trace"}).status_code == 422
    assert client.post("/api/ont/positions/MD-105428/log-note", json={"message": "   "}).status_code == 422
    res = client.post("/api/ont/positions/MD-105428/log-note", json={"message": "Checked flow cell", "severity": "info"})
    assert res.status_code == 200 and res.json()["sent"] is True
    res = client.post("/api/ont/positions/MD-105428/dump-state")
    assert res.status_code == 200 and res.json()["dumped"] is True

    # 4. Bias voltage, sample rate, reset settings, analysis state
    assert client.post("/api/ont/positions/MD-105428/bias-voltage", json={"bias_voltage": 400}).status_code == 422
    res = client.post("/api/ont/positions/MD-105428/bias-voltage", json={"bias_voltage": -180.0})
    assert res.status_code == 200 and res.json()["bias_voltage"] == -180.0

    assert client.post("/api/ont/positions/MD-105428/sample-rate", json={"sample_rate": 500}).status_code == 422
    res = client.post("/api/ont/positions/MD-105428/sample-rate", json={"sample_rate": 4000})
    assert res.status_code == 200 and res.json()["real_sample_rate"] == 4000

    assert client.post("/api/ont/positions/MD-105428/reset-settings", json={"confirm": False}).status_code == 422
    res = client.post("/api/ont/positions/MD-105428/reset-settings", json={"confirm": True})
    assert res.status_code == 200 and res.json()["reset"] is True

    res = client.get("/api/ont/positions/MD-105428/analysis-state")
    assert res.status_code == 200 and res.json()["analysis_enabled"] is True
    assert client.post("/api/ont/positions/MD-105428/analysis-state", json={"enable": "true"}).status_code == 422
    res = client.post("/api/ont/positions/MD-105428/analysis-state", json={"enable": False})
    assert res.status_code == 200 and res.json()["analysis_enabled"] is False

    # 5. Restart device admin service
    assert client.post("/api/ont/devices/restart-admin", json={"confirm": False}).status_code == 422
    res = client.post("/api/ont/devices/restart-admin", json={"confirm": True})
    assert res.status_code == 202 and res.json()["accepted"] is True
