"""Behavioral regression tests for BioXP BMS backend audit fixes."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from hashlib import sha256
from ipaddress import ip_address
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
import httpx
import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bioxp_method_compiler import compile_method
from bioxp_method_liquids import starter_entries
from bioxp_method_model import method_catalog
from bioxp_method_outline import step_line
from bioxp_method_planning import default_transfer_timeout
from database import UserTemplate, get_session
from migrations.add_user_template_revisions import migrate
from routers.bioxp import connection as connection_routes
from routers.bioxp import methods as methods_routes
from routers.bioxp import operator_controls, router
from services.bioxp import service_control as service_control_module
from services.bioxp.connection import BioXpConnectionService
from services.bioxp.errors import ConnectionStateError, RobotResponseError, RobotTimeoutError, RobotTransportError
from services.bioxp.models import BioXpProfile
from services.bioxp.profile_store import BioXpProfileStore
from services.bioxp.protocol_models import ProtocolJob, ProtocolReviewRequest
from services.bioxp.robot_client import BioXpRobotClient, DEFAULT_ROBOT_ROUTES
from services.bioxp.target_policy import BioXpTargetPolicy, ValidatedBioXpTarget
from test_bioxp_connection import _service
from test_bioxp_methods_api import BASE as METHODS_BASE, RAW, create as create_method, run_body, store  # noqa: F401
from test_bioxp_operator_controls import make_client
from test_bioxp_protocol_relay import JOB, bundle, control_body


# ---------------------------------------------------------------------------
# 1. Protocol Wire Contract 502 Fixes
# ---------------------------------------------------------------------------


def test_protocol_wire_contract_accepts_review_control_prepare_hold_and_pressure_baseline(monkeypatch):
    client, runtime = make_client(monkeypatch)
    payload = bundle("waiting")
    payload["command"]["status"] = "dispatched"
    payload["status"] = "dispatched"
    state = payload["execution"]["runtime_state"]
    state["workflow"].update(
        phase="waiting",
        gate="review",
        gate_id="prepare-review-1",
        requested_control={"action": "review", "gate_id": "prepare-review-1"},
        held_reason="source_preparation_operator_decision_required",
    )
    state["source_model"] = {
        "pressure_baseline": [None, 12.5, {"channel": 2, "adc": 412}],
    }
    payload["operator"] = {
        "manual_review_required": True,
        "pending_review": {
            "stage_id": "lifecycle:prepare",
            "action_id": "prepare-1",
            "reason": "source_preparation_operator_decision_required",
            "decisions": ["ignore", "abort"],
            "inspection_issues": [{"code": "cover_mismatch", "station": "LOC_OC"}],
            "deck_manifest": {"labware": [{"id": "lw1", "station": "LOC_OC"}]},
        },
        "reviews": [],
    }
    runtime.connection.client.responses["protocol_job"] = payload

    resp = client.get(f"/api/bioxp/protocols/jobs/{JOB}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["execution"]["runtime_state"]["workflow"]["requested_control"] == {
        "action": "review",
        "gate_id": "prepare-review-1",
    }
    assert body["execution"]["runtime_state"]["workflow"]["held_reason"] == (
        "source_preparation_operator_decision_required"
    )
    assert body["operator"]["pending_review"]["decisions"] == ["ignore", "abort"]
    assert body["operator"]["pending_review"]["inspection_issues"] == [{"code": "cover_mismatch", "station": "LOC_OC"}]
    assert body["operator"]["pending_review"]["deck_manifest"] == {"labware": [{"id": "lw1", "station": "LOC_OC"}]}
    assert body["execution"]["runtime_state"]["source_model"]["pressure_baseline"] == [
        None,
        12.5,
        {"channel": 2, "adc": 412},
    ]

    # pressure_baseline=None is also valid; unknown extra fields on pending_review still fail closed (502).
    payload_none = deepcopy(payload)
    payload_none["execution"]["runtime_state"]["source_model"]["pressure_baseline"] = None
    assert ProtocolJob.model_validate(payload_none).execution.runtime_state.source_model.pressure_baseline is None

    payload_extra = deepcopy(payload)
    payload_extra["operator"]["pending_review"]["unexpected_field"] = True
    runtime.connection.client.responses["protocol_job"] = payload_extra
    assert client.get(f"/api/bioxp/protocols/jobs/{JOB}").status_code == 502


@pytest.mark.parametrize("decision", ["ignore", "abort", None])
def test_protocol_review_request_supports_optional_decision_and_rejects_invalid(monkeypatch, decision):
    client, runtime = make_client(monkeypatch)
    runtime.connection.client.responses["protocol_review"] = bundle()
    body = control_body(stage_id="lifecycle:prepare", action_id="prepare-1")
    if decision is not None:
        body["decision"] = decision
    resp = client.post(f"/api/bioxp/protocols/jobs/{JOB}/review", json=body)
    assert resp.status_code == 200, resp.text
    sent = runtime.connection.client.calls[-1][1]["json_data"]
    if decision is None:
        assert "decision" not in sent
    else:
        assert sent["decision"] == decision

    invalid = client.post(
        f"/api/bioxp/protocols/jobs/{JOB}/review",
        json=control_body(stage_id="lifecycle:prepare", decision="retry"),
    )
    assert invalid.status_code == 422
    assert ProtocolReviewRequest.model_validate(control_body(stage_id="s1", decision="abort")).decision == "abort"


# ---------------------------------------------------------------------------
# 2. Heated Lid & Thermal Cycler Readings
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "thermal_payload,expected",
    [
        (
            {
                "domains": {
                    "thermal": {
                        "observation": {
                            "temps": {
                                "tc_temp_c": {"ack": {"status": 100, "value": 94500}},
                                "lid_temp_c": {"ack": {"status": 100, "value": 105250}},
                                "ped_temp_c": {"ack": {"status": 100, "value": 25000}},
                            }
                        }
                    }
                }
            },
            {"nest": 94.5, "lid": 105.25, "pedestal": 25.0},
        ),
        (
            {
                "thermal": {
                    "temps": {
                        "tc_temp_c": {"temp_c": 60.5},
                        "lid_temp_c": {"ack": {"status": 2, "value": 99000}, "temp_c": 99.0},
                        "ped_temp_c": 22.0,
                    }
                }
            },
            {"nest": 60.5, "lid": None, "pedestal": 22.0},
        ),
        (
            {
                "temps": {
                    "tc_temp_c": {"ack": {"status": 100, "value": 37000}},
                    "lid_temp_c": {"temp_c": 100.0},
                    "ped_temp_c": None,
                }
            },
            {"nest": 37.0, "lid": 100.0, "pedestal": None},
        ),
    ],
)
async def test_thermal_readings_include_chiller_and_thermal_blocks(thermal_payload, expected):
    assert DEFAULT_ROBOT_ROUTES["thermal_snapshot"] == ("GET", "/thermal/snapshot", 5.0)
    calls = []

    async def fake_query(route, *, expected_generation, require_fresh=True, **kwargs):
        calls.append((route, expected_generation, require_fresh))
        if route == "thermal_fan_services":
            return {"services": [{"board": 7, "fan_speed": 10}]}
        if route == "chiller_snapshot":
            return {
                "domains": {
                    "chiller": {
                        "observation": {
                            "temps": {
                                "rc_temp_c": {"ack": {"status": 100, "value": 4200}},
                                "oc_temp_c": {"ack": {"status": 100, "value": 10500}},
                            }
                        }
                    }
                }
            }
        if route == "thermal_snapshot":
            return thermal_payload
        raise AssertionError(route)

    app = FastAPI()
    app.state.bioxp_runtime = SimpleNamespace(
        connection=SimpleNamespace(generation=12, request_active_query=fake_query)
    )
    app.include_router(router, prefix="/api/bioxp")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/bioxp/operator-controls/thermal/readings", params={"include_chiller_blocks": True})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "services": [{"board": 7, "fan_speed": 10}],
        "chiller_blocks_c": {"rc": 4.2, "oc": 10.5},
        "thermal_blocks_c": expected,
    }
    assert calls == [
        ("thermal_fan_services", 12, False),
        ("chiller_snapshot", 12, False),
        ("thermal_snapshot", 12, False),
    ]


@pytest.mark.asyncio
async def test_thermal_readings_degrade_on_transport_error_and_fence_connection_error():
    async def transport_error_query(route, *, expected_generation, require_fresh=True, **kwargs):
        if route == "thermal_fan_services":
            return {"services": []}
        if route == "chiller_snapshot":
            return {}
        if route == "thermal_snapshot":
            raise RobotTransportError("thermal snapshot unavailable")
        raise AssertionError(route)

    app = FastAPI()
    app.state.bioxp_runtime = SimpleNamespace(
        connection=SimpleNamespace(generation=5, request_active_query=transport_error_query)
    )
    app.include_router(router, prefix="/api/bioxp")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        ok = await client.get("/api/bioxp/operator-controls/thermal/readings", params={"include_chiller_blocks": True})
    assert ok.status_code == 200
    assert ok.json()["thermal_blocks_c"] == {"nest": None, "lid": None, "pedestal": None}

    async def gen_mismatch_query(route, *, expected_generation, require_fresh=True, **kwargs):
        if route == "thermal_fan_services":
            return {"services": []}
        if route == "chiller_snapshot":
            return {}
        raise ConnectionStateError("generation changed")

    app.state.bioxp_runtime = SimpleNamespace(
        connection=SimpleNamespace(generation=5, request_active_query=gen_mismatch_query)
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        fenced = await client.get("/api/bioxp/operator-controls/thermal/readings", params={"include_chiller_blocks": True})
    assert fenced.status_code == 409


# ---------------------------------------------------------------------------
# 3. Generation Fence, Sanitization, Cache, Long-Poll, Drain, Timeout, Service Control
# ---------------------------------------------------------------------------


def test_v2_receipt_and_export_filename_hardening(monkeypatch):
    client, runtime = make_client(monkeypatch)
    stale = client.get(
        "/api/bioxp/operator-controls/v2/receipts/cmd-1",
        params={"expected_connection_generation": 76},
    )
    assert stale.status_code == 409
    assert runtime.connection.client.calls == []

    fresh = client.get(
        "/api/bioxp/operator-controls/v2/receipts/cmd-1",
        params={"expected_connection_generation": 77},
    )
    assert fresh.status_code == 200

    # Sanitize Content-Disposition filename on report export download.
    async def fake_bytes(route_name, **kwargs):
        return SimpleNamespace(content=b"{}", content_type="application/json", sha256="a" * 64)

    runtime.connection.request_active_bytes = fake_bytes
    evil = client.get('/api/bioxp/operator-controls/reports/exports/exp-1"; filename="evil.exe/download')
    assert evil.status_code == 200
    cd = evil.headers["content-disposition"]
    assert cd == 'attachment; filename="bioxp-report-exp-1filenameevil.exe"'
    assert "\r" not in cd and "\n" not in cd


@pytest.mark.asyncio
async def test_v2_query_cache_hits_with_params_and_invalidates_on_mutation(tmp_path):
    clients = []
    service = _service(tmp_path, clients)
    await service.save_profile(BioXpProfile(api_url="http://robot:8123"))
    gen = (await service.connect()).generation
    calls = []
    version = 1

    async def fake_request(route_name, **kwargs):
        nonlocal version
        calls.append((route_name, deepcopy(kwargs.get("params"))))
        if route_name == "operator_dashboard_v2":
            return {
                "version": version,
                "params": kwargs.get("params"),
                "telemetry": {"pipettes": {"channels": [{"channel": 0, "software_initialized": version > 1}]}},
            }
        if route_name == "operator_control_catalog_v2":
            return {"version": version, "params": kwargs.get("params")}
        version += 1
        return {"ok": True}

    clients[0].request = fake_request
    try:
        # Parameterized v2 queries (as sent by real routes with schema_version) must cache!
        p_dash = {"schema_version": "bioxp.operator_dashboard.v2"}
        r1 = await service.request_active_v2_query("operator_dashboard_v2", expected_generation=gen, params=p_dash)
        r2 = await service.request_active_v2_query("operator_dashboard_v2", expected_generation=gen, params=p_dash)
        assert r1 == r2
        assert len(calls) == 1

        # check_pipettes_initialized reuses cached parameterized observation without extra robot call.
        service._last_v2_pipettes = None
        assert await service.check_pipettes_initialized(expected_generation=gen) == [0]
        assert len(calls) == 1

        # Different query params (e.g. view=metadata) get distinct cache key.
        p_meta = {"schema_version": "bioxp.operator_control_catalog.v2", "view": "metadata"}
        p_full = {"schema_version": "bioxp.operator_control_catalog.v2"}
        c1 = await service.request_active_v2_query("operator_control_catalog_v2", expected_generation=gen, params=p_meta)
        c2 = await service.request_active_v2_query("operator_control_catalog_v2", expected_generation=gen, params=p_full)
        c3 = await service.request_active_v2_query("operator_control_catalog_v2", expected_generation=gen, params=p_meta)
        assert c1 == c3 and c1 != c2
        assert len(calls) == 3

        # Mutation invalidates all cached entries.
        await service.request_active_v2_enqueue(
            "invoke_operator_action_v2",
            expected_generation=gen,
            path_params={"action_id": "oem.y.move_steps"},
            json_data={"inputs": {"steps": 10}},
        )
        r3 = await service.request_active_v2_query("operator_dashboard_v2", expected_generation=gen, params=p_dash)
        assert r3["version"] == 2
        assert await service.check_pipettes_initialized(expected_generation=gen) == []
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_operator_updates_bounds_different_cursor_wait_and_validates_envelope(tmp_path):
    calls: list[dict] = []
    started = asyncio.Event()
    release = asyncio.Event()
    block = True
    response_body: dict = {
        "schema_version": "bioxp.operator_updates.v1",
        "source_instance_id": "native-A",
        "ownership_generation": 2,
        "next_after_sequence": 10,
        "pose_sequence": 1,
        "changed_command_ids": [],
        "active_command_ids": [],
        "has_more": False,
        "reset": False,
        "pose": None,
    }

    async def transport(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/status":
            return httpx.Response(200, json={"runtime_ready": True})
        calls.append(dict(request.url.params))
        started.set()
        if block:
            await release.wait()
        return httpx.Response(200, json=deepcopy(response_body))

    async def resolve(_host: str) -> tuple[str, ...]:
        return ("100.64.0.10",)

    service = BioXpConnectionService(
        BioXpProfileStore(tmp_path / "profile.json"),
        BioXpTargetPolicy(allowed_hosts={"robot"}, allowed_cidrs={"100.64.0.0/10"}, resolver=resolve),
        client_factory=lambda target: BioXpRobotClient(target, transport=httpx.MockTransport(transport)),
        initial_generation=0,
    )
    await service.save_profile(BioXpProfile(api_url="http://robot:8123"))
    gen = (await service.connect()).generation
    try:
        # Two concurrent long-pollers with different cursors must use bounded >=0.25s wait, not 0.0 hot-loop.
        t1 = asyncio.create_task(service.operator_updates(expected_generation=gen, after_sequence=10, wait_s=25.0))
        await asyncio.wait_for(started.wait(), 1.0)
        t2 = asyncio.create_task(service.operator_updates(expected_generation=gen, after_sequence=11, wait_s=25.0))
        await asyncio.sleep(0.05)
        block = False
        release.set()
        res1, res2 = await asyncio.wait_for(asyncio.gather(t1, t2), 1.0)
        assert res1["source_instance_id"] == res2["source_instance_id"] == "native-A"
        assert float(calls[1]["wait_s"]) >= 0.25

        # Malformed envelope missing source_instance_id / ownership_generation raises RobotResponseError(502), not KeyError.
        response_body = {"schema_version": "bioxp.operator_updates.v1"}
        with pytest.raises(RobotResponseError) as exc_info:
            await service.operator_updates(expected_generation=gen, after_sequence=10, wait_s=0.0)
        assert exc_info.value.status_code == 502
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_disconnect_and_close_bound_stuck_lease_drain(tmp_path):
    clients = []
    service = _service(tmp_path, clients, drain_timeout_seconds=0.05)
    await service.save_profile(BioXpProfile(api_url="http://robot:8123"))
    gen = (await service.connect()).generation
    stuck_client = clients[0]
    stuck_client.request_started = asyncio.Event()
    stuck_client.request_release = asyncio.Event()  # Never set -> simulates hung MJPEG / long action

    stuck_task = asyncio.create_task(
        service.request_active("protocol_execute", expected_generation=gen, json_data={})
    )
    await asyncio.wait_for(stuck_client.request_started.wait(), 1.0)
    try:
        # disconnect() must finish within bounded drain timeout rather than hanging forever.
        snapshot = await asyncio.wait_for(service.disconnect(), 1.0)
        assert snapshot.active is False
        assert snapshot.generation == gen + 1
        assert stuck_client.closed is True
    finally:
        stuck_client.request_release.set()
        await asyncio.gather(stuck_task, return_exceptions=True)
        await service.close()


def test_robot_client_pool_timeout_is_not_dispatched_and_reinit_timeout_is_185():
    assert DEFAULT_ROBOT_ROUTES["pipette_reinitialize"] == ("POST", "/liquid/reinitialize", 185.0)

    class PoolTimeoutTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise httpx.PoolTimeout("connection pool exhausted", request=request)

    target = ValidatedBioXpTarget(
        api_url="http://robot:8123",
        scheme="http",
        hostname="robot",
        port=8123,
        resolved_addresses=(ip_address("100.64.0.10"),),
    )
    client = BioXpRobotClient(target, transport=PoolTimeoutTransport())
    try:
        with pytest.raises(RobotTimeoutError) as exc_info:
            asyncio.run(client.request("protocol_execute", json_data={}))
        assert exc_info.value.dispatched is False
        assert exc_info.value.dispatch_state == "not_dispatched"
        assert exc_info.value.caller_can_retry is True
    finally:
        asyncio.run(client.close())


@pytest.mark.asyncio
async def test_service_restart_and_reboot_bump_generation_and_clear_cache_without_touching_client(tmp_path, monkeypatch):
    monkeypatch.setenv("BMS_BIOXP_MUTATIONS_ENABLED", "1")
    monkeypatch.setenv("BMS_BIOXP_SERVICE_SSH_TARGET", "operator@robot-fixture")
    monkeypatch.setenv("BMS_BIOXP_SERVICE_API_URL", "http://robot-fixture:8123")
    store_obj = BioXpProfileStore(tmp_path / "profile.json")
    store_obj.save(BioXpProfile(display_name="Fixture", api_url="http://robot-fixture:8123"))
    conn = BioXpConnectionService(store_obj, BioXpTargetPolicy(allowed_hosts=["robot-fixture"]), initial_generation=10)
    conn._client = Mock(side_effect=AssertionError("unresponsive native client touched"))
    conn._v2_query_cache[("operator_dashboard_v2", ())] = (10, 0.0, {"stale": True})
    conn._last_v2_pipettes = (10, 0.0, [])

    owner = service_control_module.BioXpServiceControl()
    monkeypatch.setattr(connection_routes, "service_control", owner)

    class OkProc:
        returncode = None
        async def communicate(self):
            self.returncode = 0
            return b"SubState=running\nMainPID=99\nActiveState=active\nInvocationID=0123456789abcdef0123456789abcdef\n", None
        def kill(self):
            self.returncode = -9
        async def wait(self):
            return self.returncode

    async def fake_spawn(*args, **kwargs):
        return OkProc()

    monkeypatch.setattr(service_control_module.asyncio, "create_subprocess_exec", fake_spawn)
    app = FastAPI()
    app.state.bioxp_runtime = SimpleNamespace(connection=conn)
    app.include_router(router, prefix="/api/bioxp")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        r1 = await client.post("/api/bioxp/service/restart", json={})
        assert r1.status_code == 200
        assert conn.generation == 11
        assert conn._v2_query_cache == {}
        assert conn._last_v2_pipettes is None

        conn._v2_query_cache[("operator_dashboard_v2", ())] = (11, 0.0, {"stale": True})
        r2 = await client.post("/api/bioxp/service/reboot", json={})
        assert r2.status_code == 200
        assert conn.generation == 12
        assert conn._v2_query_cache == {}

        # Refused before SSH (503) must NOT bump generation.
        monkeypatch.setenv("BMS_BIOXP_SERVICE_SSH_TARGET", "")
        r3 = await client.post("/api/bioxp/service/restart", json={})
        assert r3.status_code == 503
        assert conn.generation == 12


# ---------------------------------------------------------------------------
# 4. Method Planning, Outline, Park Doc, Runs Method Names, N+1, Pre-dispatch 404
# ---------------------------------------------------------------------------


def test_default_transfer_timeout_includes_multi_and_conditioned_strokes():
    # Conditioned single transfer (water-t10-1ul-single-p6 @ 0.5 uL) clears dispense_segments via apply_conditioning().
    entry = deepcopy(next(e for e in starter_entries() if e["id"] == "water-t10-1ul-single-p6"))
    req = {
        "method": {
            "schema": "bms.bioxp-method.v1",
            "name": "Conditioned single",
            "steps": [{
                "step_id": "s1",
                "type": "action",
                "action": "transfer",
                "inputs": {
                    "source": {"station": "LOC_RC", "location_id": 3, "wells": ["A1"]},
                    "destination": {"station": "LOC_OC", "location_id": 1, "wells": ["A1"]},
                    "liquid": {"liquid_class": entry, "context": deepcopy(entry["context"]), "requested": {}},
                    "recipe": {},
                    "channels": [0],
                    "volume_ul": "0.5",
                    "source_position_flag": 1,
                    "destination_position_flag": 1,
                    "source_lift_height_steps": None,
                    "destination_lift_height_steps": None,
                },
            }],
        },
        "bindings": {},
        "dependencies": {},
        "initial_state": {},
    }
    compiled = compile_method(req)
    assert compiled["document"] is not None, compiled["issues"]
    recipe = next(
        a["params"]["recipe"]
        for a in compiled["document"]["stages"][0]["actions"]
        if a["params"].get("operation") == "cavro_liquid_recipe"
    )
    # Slow conditioned single transfer: conditioning (4.575 uL @ 2 uL/s = 2.2875 s) + aliquot (0.5875 @ 2 = 0.29375 s)
    # must raise timeout_ms well above the 2000 ms floor even though apply_conditioning() clears dispense_segments.
    slow_req = deepcopy(req)
    slow_req["method"]["steps"][0]["inputs"]["liquid"]["requested"] = {
        "dispense_segments": [{"volume_ul": 1.175, "speed_ul_s": 2}],
    }
    slow_compiled = compile_method(slow_req)
    assert slow_compiled["document"] is not None, slow_compiled["issues"]
    slow_recipe = next(
        a["params"]["recipe"]
        for a in slow_compiled["document"]["stages"][0]["actions"]
        if a["params"].get("operation") == "cavro_liquid_recipe"
    )
    assert slow_recipe["dispense_segments"] == []
    assert slow_recipe["timeout_ms"] > 6000

    # Slow multi-dispense recipe with conditioning, 4 aliquots, excess, reaspiration, and delay.
    multi_recipe = {
        "mode": "multi",
        "commanded_aspiration_ul": 100,
        "aspiration_speed_ul_s": 50,  # 2.0 s
        "aspiration_delay_ms": 200,
        "dispense_delay_ms": 100,  # 5 dispenses (4 aliquots + 1 excess) = 500 ms
        "leading_air": {"volume_ul": 10, "speed_ul_s": 50},  # 0.2 s
        "trailing_air": None,
        "dispense_segments": [],
        "final_empty_speed_ul_s": None,
        "multi": {
            "sample_count": 4,
            "sample_volume_ul": 15,
            "conditioning_volume_ul": 10,
            "conditioning_back_to_source_count": 2,  # 20 uL / 20 = 1.0 s
            "conditioning_speed_ul_s": 20,
            "excess_volume_ul": 10,
            "excess": {"before": [], "segments": [{"volume_ul": 10, "speed_ul_s": 20}], "after": []},  # 0.5 s
            "reaspiration": {"volume_ul": 2.5, "speed_ul_s": 25},  # 4 * 2.5 / 25 = 0.4 s
            "dispense_to_reaspiration_delay_ms": 150,  # 4 * 150 = 600 ms
            "aliquots": [
                {"before": [], "segments": [{"volume_ul": 15, "speed_ul_s": 20}], "after": []}
                for _ in range(4)
            ],  # 60 / 20 = 3.0 s
        },
    }
    default_transfer_timeout(multi_recipe)
    # Strokes: 2.0 + 0.2 + 1.0 + 3.0 + 0.5 + 0.4 = 7.1 s = 7100 ms
    # Delays: 200 + 500 + 600 = 1300 ms -> expected = 8400 ms -> timeout = 2 * 8400 + 1000 = 17800 ms
    assert multi_recipe["timeout_ms"] == 17800
    assert recipe["timeout_ms"] >= 2000


def test_outline_move_shows_target_and_park_catalog_describes_true_default():
    assert step_line({"action": "move", "inputs": {"target": "LOC_TROUGH_MICRO_ROW_1_SLOT_1_P1"}}) == (
        "move — LOC_TROUGH_MICRO_ROW_1_SLOT_1_P1"
    )
    assert step_line({"action": "move", "inputs": {"station": "LOC_OC", "well": "A1"}}) == "move — LOC_OC A1"
    assert step_line({"action": "move", "inputs": {"location_id": 6}}) == "move — loc 6"

    park = next(a for a in method_catalog()["actions"] if a["action"] == "park")
    assert "true default" in park["effects"].lower()
    assert "false default" not in park["effects"].lower()


@pytest.mark.asyncio
async def test_methods_runs_attaches_method_name_before_search_and_caps_cache(store):
    client, transport, _, _ = store
    methods_routes._RECENT_RUN_METHOD_NAMES.clear()
    named = {
        "schema": "bms.bioxp-method.v1",
        "name": "Golden Gate Assembly Alpha",
        "steps": [{"step_id": "n1", "type": "action", "action": "note", "inputs": {"message": "ready"}}],
    }
    submit = await client.post(
        METHODS_BASE + "/quick-runs",
        json=run_body(method=named, bindings={}, dependencies={}),
    )
    assert submit.status_code == 202, submit.text
    job_id = submit.json()["job_id"]

    # 1. Full bundle row resolves method_name from embedded bms_method_run even after process cache reset.
    methods_routes._RECENT_RUN_METHOD_NAMES.clear()
    from_bundle = (await client.get(METHODS_BASE + "/runs", params={"search": "Golden Gate"})).json()
    assert len(from_bundle["rows"]) == 1
    assert from_bundle["rows"][0]["method_name"] == "Golden Gate Assembly Alpha"

    # 2. Compact summary row (no protocol.document attached) resolves method_name from bounded process cache.
    methods_routes._remember_run_method_name(job_id, "Golden Gate Assembly Alpha")
    summary_row = {
        "job_id": job_id,
        "status": "dispatched",
        "dry_run": False,
        "protocol_id": "method",
        "source_type": "native",
        "created_at": "2026-12-01T00:00:00+00:00",
        "updated_at": "2026-12-01T00:00:01+00:00",
        "pending_review": None,
    }
    orig_request = transport.request

    async def summary_request(route, **kwargs):
        if route == "protocol_jobs":
            return {"rows": [deepcopy(summary_row)]}
        return await orig_request(route, **kwargs)

    transport.request = summary_request
    found = (await client.get(METHODS_BASE + "/runs", params={"search": "Golden Gate"})).json()
    assert len(found["rows"]) == 1
    assert found["rows"][0]["method_name"] == "Golden Gate Assembly Alpha"
    assert found["rows"][0]["job_id"] == job_id

    # 3. Direct extraction from method_snapshot / protocol_name / label fallbacks.
    assert methods_routes._extract_run_method_name({"method_snapshot": {"method": {"name": "Snap Method"}}}) == "Snap Method"
    assert methods_routes._extract_run_method_name({"protocol_name": "Proto Name"}) == "Proto Name"
    assert methods_routes._extract_run_method_name({"label": "Label Name"}) == "Label Name"

    # 4. Bounded cache cap.
    for idx in range(methods_routes._MAX_RECENT_RUN_METHOD_NAMES + 25):
        methods_routes._remember_run_method_name(f"job-{idx}", f"Method {idx}")
    assert len(methods_routes._RECENT_RUN_METHOD_NAMES) == methods_routes._MAX_RECENT_RUN_METHOD_NAMES


@pytest.mark.asyncio
async def test_methods_collection_list_avoids_n_plus_one_and_saved_run_404_has_delivery(tmp_path, monkeypatch):
    monkeypatch.setenv("BMS_BIOXP_MUTATIONS_ENABLED", "1")
    db_path = tmp_path / "nplus1.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: UserTemplate.__table__.create(c))
    migrate(db_path)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def session_dep():
        async with sessions() as session:
            yield session

    app = FastAPI()
    app.include_router(router, prefix="/api/bioxp")
    app.dependency_overrides[get_session] = session_dep
    app.state.bioxp_runtime = SimpleNamespace(connection=SimpleNamespace(generation=1))

    sql_statements: list[str] = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def record_sql(conn, cursor, statement, parameters, context, executemany):
        sql_statements.append(statement)

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # Create 12 revisioned methods (some updated to rev 2) + 1 legacy revision-0 row.
            for idx in range(12):
                created = await create_method(client, {**RAW, "name": f"Method {idx:02d}"})
                if idx % 3 == 0:
                    upd = await client.put(
                        f"{METHODS_BASE}/library/{created['id']}",
                        json={"method": {**RAW, "name": f"Method {idx:02d}", "v": 2}, "expected_base_revision": 1},
                    )
                    assert upd.status_code == 200
            async with sessions() as session:
                session.add(
                    UserTemplate(
                        id="legacy-rev0",
                        name="Legacy Draft",
                        mode="bioxp_workflow",
                        params={"schema": "bms.bioxp-workflow-draft.v1", "steps": []},
                    )
                )
                await session.commit()

            sql_statements.clear()
            listed = await client.get(f"{METHODS_BASE}/library")
            assert listed.status_code == 200, listed.text
            items = listed.json()
            assert len(items) == 13
            select_count = sum(1 for stmt in sql_statements if stmt.lstrip().upper().startswith("SELECT"))
            assert select_count <= 2, f"Expected <=2 SELECT queries (batch load), got {select_count}: {sql_statements}"
            by_id = {item["id"]: item for item in items}
            assert by_id["legacy-rev0"]["revision"] == 0

            # Pre-dispatch 404 on missing template and missing revision includes delivery="not_submitted".
            missing_tpl = await client.post(
                f"{METHODS_BASE}/library/nonexistent-id/runs",
                json=run_body(revision=1),
            )
            assert missing_tpl.status_code == 404
            assert missing_tpl.json()["detail"]["delivery"] == "not_submitted"
            assert "message" in missing_tpl.json()["detail"]

            first_id = next(item["id"] for item in items if item["id"] != "legacy-rev0")
            missing_rev = await client.post(
                f"{METHODS_BASE}/library/{first_id}/runs",
                json=run_body(revision=999),
            )
            assert missing_rev.status_code == 404
            assert missing_rev.json()["detail"]["delivery"] == "not_submitted"
            assert "message" in missing_rev.json()["detail"]
    finally:
        await engine.dispose()

@pytest.mark.asyncio
async def test_combined_catalog_bypasses_v2_cache_for_v1_v2_coherence(tmp_path):
    clients = []
    service = _service(tmp_path, clients)
    await service.save_profile(BioXpProfile(api_url="http://robot:8123"))
    gen = (await service.connect()).generation
    version = 1
    calls = []

    async def fake_request(route_name, **kwargs):
        calls.append((route_name, deepcopy(kwargs.get("params"))))
        view = (kwargs.get("params") or {}).get("view")
        if route_name == "operator_control_catalog":
            return {
                "version": version,
                "actions": [],
                **({"catalog_view": view, "assessment_revision": f"v1-{version}"} if view else {}),
            }
        if route_name == "operator_control_catalog_v2":
            return {
                "version": version,
                "actions": [],
                "dashboard": {"telemetry": {"pipettes": {"channels": []}}},
                **({"catalog_view": view, "assessment_revision": f"v2-{version}"} if view else {}),
            }
        raise AssertionError(route_name)

    clients[0].request = fake_request
    app = FastAPI()
    app.state.bioxp_runtime = SimpleNamespace(connection=service)
    app.include_router(router, prefix="/api/bioxp")
    try:
        warm = await service.request_active_v2_query(
            "operator_control_catalog_v2",
            expected_generation=gen,
            params={"schema_version": "bioxp.operator_control_catalog.v2"},
        )
        assert warm["version"] == 1
        assert len(calls) == 1

        version = 2
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/bioxp/operator-controls/catalog")
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["version"] == 2
            assert body["canonical"]["version"] == 2

            version = 3
            resp_assess = await client.get(
                "/api/bioxp/operator-controls/catalog",
                params={"view": "assessment"},
            )
            assert resp_assess.status_code == 200, resp_assess.text
            assess_body = resp_assess.json()
            assert assess_body["version"] == 3
            assert assess_body["canonical"]["version"] == 3
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_operator_updates_loop_invalidates_v2_query_cache(tmp_path):
    version = 1
    dashboard_calls = 0
    update_payload = {
        "schema_version": "bioxp.operator_updates.v1",
        "source_instance_id": "native-A",
        "ownership_generation": 1,
        "next_after_sequence": 1,
        "pose_sequence": 1,
        "changed_command_ids": ["cmd-1"],
        "active_command_ids": [],
        "has_more": False,
        "reset": False,
        "pose": None,
    }

    async def transport(request: httpx.Request) -> httpx.Response:
        nonlocal dashboard_calls
        if request.url.path == "/status":
            return httpx.Response(200, json={"runtime_ready": True})
        if request.url.path == "/operator/v2/dashboard":
            dashboard_calls += 1
            return httpx.Response(
                200,
                json={
                    "version": version,
                    "telemetry": {"pipettes": {"channels": [{"channel": 0, "software_initialized": version > 1}]}},
                },
            )
        if request.url.path == "/operator/updates":
            return httpx.Response(200, json=deepcopy(update_payload))
        raise AssertionError(f"Unexpected path {request.url.path}")

    async def resolve(_host: str) -> tuple[str, ...]:
        return ("100.64.0.10",)

    service = BioXpConnectionService(
        BioXpProfileStore(tmp_path / "profile.json"),
        BioXpTargetPolicy(allowed_hosts={"robot"}, allowed_cidrs={"100.64.0.0/10"}, resolver=resolve),
        client_factory=lambda target: BioXpRobotClient(target, transport=httpx.MockTransport(transport)),
        initial_generation=0,
    )
    await service.save_profile(BioXpProfile(api_url="http://robot:8123"))
    gen = (await service.connect()).generation
    params = {"schema_version": "bioxp.operator_dashboard.v2"}
    try:
        first = await service.request_active_v2_query("operator_dashboard_v2", expected_generation=gen, params=params)
        second = await service.request_active_v2_query("operator_dashboard_v2", expected_generation=gen, params=params)
        assert first["version"] == 1 and second == first
        assert dashboard_calls == 1
        assert service._v2_query_cache
        assert service._last_v2_pipettes is not None

        version = 2
        update_payload["next_after_sequence"] = 2
        await service.operator_updates(expected_generation=gen, after_sequence=1, wait_s=0.0)
        assert service._v2_query_cache == {}
        assert service._last_v2_pipettes is None

        third = await service.request_active_v2_query("operator_dashboard_v2", expected_generation=gen, params=params)
        assert third["version"] == 2
        assert dashboard_calls == 2

        version = 3
        update_payload["source_instance_id"] = "native-B"
        update_payload["changed_command_ids"] = []
        await service.operator_updates(expected_generation=gen, after_sequence=2, wait_s=0.0)
        assert service._v2_query_cache == {}

        fourth = await service.request_active_v2_query("operator_dashboard_v2", expected_generation=gen, params=params)
        assert fourth["version"] == 3
        assert dashboard_calls == 3
    finally:
        await service.close()
