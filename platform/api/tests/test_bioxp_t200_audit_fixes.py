"""Comprehensive regression tests for the 2026-11-30 BioXP T200 compiler & recovery audit fixes."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
from ipaddress import ip_address
import json
import re
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bioxp_method_compiler import compile_method
from bioxp_method_liquids import resolve_liquid_settings, starter_entries
from bioxp_method_model import liquid_detection_schema, method_catalog
from bioxp_method_planning import scale_class_volume, validate_single_recipe_volume_conservation
from database import UserTemplate, get_session
from migrations.add_user_template_revisions import migrate
from routers import bioxp
from services.bioxp.connection import BioXpConnectionService
from services.bioxp.errors import RobotResponseError, RobotTransportError
from services.bioxp.method_report import occurrence_outcomes
from services.bioxp.models import BioXpProfile
from services.bioxp.profile_store import BioXpProfileStore
from services.bioxp.robot_client import BioXpRobotClient, DEFAULT_ROBOT_ROUTES
from services.bioxp.target_policy import BioXpTargetPolicy, ValidatedBioXpTarget
from test_bioxp_confirm_tip_removal import _LeasedConnection
from test_bioxp_operator_controls import make_client
from test_bioxp_protocol_relay import JOB, bundle
from test_bioxp_same_run_recovery import held_bundle, recovery

_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{7,199}$")


def _starter(class_id: str) -> dict:
    return deepcopy(next(e for e in starter_entries() if e["id"] == class_id))


def _transfer_request(
    class_id: str,
    volume_ul: int | float | str,
    *,
    pinned: bool = False,
    recipe_extra: dict | None = None,
    context_override: dict | None = None,
    requested: dict | None = None,
    liquid_detection: dict | None = None,
    include_liquid_detection: bool = False,
) -> dict:
    entry = _starter(class_id)
    context = deepcopy(entry["context"])
    if context_override:
        context.update(context_override)
    inputs: dict = {
        "source": {"station": "LOC_RC", "location_id": 3, "wells": ["A1"]},
        "destination": {"station": "LOC_OC", "location_id": 1, "wells": ["A1"]},
        "liquid": {
            "liquid_class": class_id if pinned else entry,
            "context": context,
            "requested": requested or {},
        },
        "recipe": deepcopy(recipe_extra) if recipe_extra is not None else {},
        "channels": [0, 1, 2, 3],
        "volume_ul": volume_ul,
        "source_position_flag": 1,
        "destination_position_flag": 1,
        "source_lift_height_steps": None,
        "destination_lift_height_steps": None,
    }
    if include_liquid_detection:
        inputs["liquid_detection"] = {} if liquid_detection is None else deepcopy(liquid_detection)
    return {
        "method": {
            "schema": "bms.bioxp-method.v1",
            "name": f"T200 test {class_id} {volume_ul}",
            "steps": [{"step_id": "t1", "type": "action", "action": "transfer", "inputs": inputs}],
        },
        "bindings": {},
        "dependencies": {"liquid_classes": [entry]} if pinned else {},
        "initial_state": {},
    }


def _compiled_actions(result: dict) -> list[dict]:
    assert result["document"] is not None, result["issues"]
    return [a for stage in result["document"]["stages"] for a in stage["actions"]]


# ---------------------------------------------------------------------------
# 1. [P0] Multi-segment T200 volume scaling + compile-time volume conservation
# 2. [P0] Pinned-by-ID liquid_class scaling parity with inline class dicts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("class_id,expected_by_volume", [
    (
        "ethanol-t200-200ul-single-p8",
        {
            20: (Decimal("22.125"), [(Decimal("22.125"), 875)]),
            50: (Decimal("55.3125"), [(Decimal("30.3125"), 375), (Decimal("25"), 875)]),
            100: (Decimal("110.625"), [(Decimal("85.625"), 375), (Decimal("25"), 875)]),
            200: (Decimal("221.25"), [(Decimal("196.25"), 375), (Decimal("25"), 875)]),
        },
    ),
    (
        "water-t200-200ul-single-p8",
        {
            20: (Decimal("20.75"), [(Decimal("20.75"), 875)]),
            50: (Decimal("51.875"), [(Decimal("26.875"), 375), (Decimal("25"), 875)]),
            100: (Decimal("103.75"), [(Decimal("78.75"), 375), (Decimal("25"), 875)]),
            200: (Decimal("207.5"), [(Decimal("182.5"), 375), (Decimal("25"), 875)]),
        },
    ),
    (
        "ethanol-t200-20ul-single-p8",
        {
            20: (Decimal("24.5"), [(Decimal("24.5"), 875)]),
            50: (Decimal("61.25"), [(Decimal("61.25"), 875)]),
            100: (Decimal("122.5"), [(Decimal("122.5"), 875)]),
            200: (Decimal("245"), [(Decimal("245"), 875)]),
        },
    ),
    (
        "water-t200-20ul-single-p8",
        {
            20: (Decimal("22.5"), [(Decimal("22.5"), 875)]),
            50: (Decimal("56.25"), [(Decimal("56.25"), 875)]),
            100: (Decimal("112.5"), [(Decimal("112.5"), 875)]),
            200: (Decimal("225"), [(Decimal("225"), 875)]),
        },
    ),
])
@pytest.mark.parametrize("volume_ul", [20, 50, 100, 200])
def test_t200_inline_and_pinned_by_id_scale_segments_with_exact_conservation(
    class_id, expected_by_volume, volume_ul
):
    expected_cmd, expected_segs = expected_by_volume[volume_ul]
    inline_res = compile_method(_transfer_request(class_id, volume_ul, pinned=False))
    pinned_res = compile_method(_transfer_request(class_id, volume_ul, pinned=True))
    inline_actions = _compiled_actions(inline_res)
    pinned_actions = _compiled_actions(pinned_res)
    assert len(inline_actions) == len(pinned_actions) == 2  # cavro_liquid_recipe + trailing lift after blowout

    inline_recipe = inline_actions[0]["params"]["recipe"]
    pinned_recipe = pinned_actions[0]["params"]["recipe"]
    for recipe in (inline_recipe, pinned_recipe):
        cmd = Decimal(str(recipe["commanded_aspiration_ul"]))
        segs = [(Decimal(str(s["volume_ul"])), s["speed_ul_s"]) for s in recipe["dispense_segments"]]
        assert cmd == expected_cmd
        assert segs == expected_segs
        assert sum((v for v, _ in segs), Decimal(0)) == cmd
        assert recipe["final_empty_speed_ul_s"] == 875

    # Pinned-by-ID and inline must produce identical executable liquid parameters.
    for key in ("target_liquid_ul", "commanded_aspiration_ul", "dispense_segments", "leading_air", "trailing_air", "final_empty_speed_ul_s"):
        assert pinned_recipe[key] == inline_recipe[key]


def test_scale_class_volume_three_segments_proportional_and_collapse():
    base_recipe = {
        "commanded_aspiration_ul": 110,
        "dispense_segments": [
            {"volume_ul": 50, "speed_ul_s": 200},
            {"volume_ul": 40, "speed_ul_s": 400},
            {"volume_ul": 20, "speed_ul_s": 875},
        ],
        "liquid_settings": {"bms_resolution": {"fields": {
            "commanded_corrected_aspiration_ul": {"requested": {"present": False}},
            "dispense_segments": {"requested": {"present": False}},
        }}},
    }
    # 50 uL -> scaled = 55 uL > 20 uL -> proportional across all 3 segments, exact Decimal sum.
    r_mid = deepcopy(base_recipe)
    scale_class_volume(r_mid, 50, 100)
    assert Decimal(r_mid["commanded_aspiration_ul"]) == Decimal("55")
    assert len(r_mid["dispense_segments"]) == 3
    assert sum(Decimal(str(s["volume_ul"])) for s in r_mid["dispense_segments"]) == Decimal("55")

    # Non-terminating ratio: 33 uL from 100 -> scaled = 36.3 uL, exact sum with remainder in last segment.
    r_odd = deepcopy(base_recipe)
    scale_class_volume(r_odd, 33, 100)
    assert sum(Decimal(str(s["volume_ul"])) for s in r_odd["dispense_segments"]) == Decimal(r_odd["commanded_aspiration_ul"])

    # 15 uL -> scaled = 16.5 uL <= 20 uL -> collapses cleanly to 1 segment at final speed 875.
    r_small = deepcopy(base_recipe)
    scale_class_volume(r_small, 15, 100)
    assert r_small["dispense_segments"] == [{"volume_ul": "16.5", "speed_ul_s": 875}]


def test_pinned_by_id_conditioned_single_transfer_scales_identically_to_inline():
    inline_actions = _compiled_actions(compile_method(_transfer_request("water-t10-1ul-single-p6", "0.5", pinned=False)))
    pinned_actions = _compiled_actions(compile_method(_transfer_request("water-t10-1ul-single-p6", "0.5", pinned=True)))
    r_in = inline_actions[0]["params"]["recipe"]
    r_pin = pinned_actions[0]["params"]["recipe"]
    assert r_in["mode"] == r_pin["mode"] == "multi"
    assert r_in["commanded_aspiration_ul"] == r_pin["commanded_aspiration_ul"] == "5.1625"
    assert r_in["multi"]["aliquots"][0]["segments"] == r_pin["multi"]["aliquots"][0]["segments"] == [{"volume_ul": "0.5875", "speed_ul_s": 20}]
    assert r_in["final_empty_speed_ul_s"] == r_pin["final_empty_speed_ul_s"] == 20


def test_compile_time_volume_conservation_guard_rejects_over_dispense():
    # Unscaled dispense_segments (221.25 uL) against 55.3125 uL aspiration + 45 uL air (= 100.3125 uL) must fail.
    bad_transfer = _transfer_request(
        "ethanol-t200-200ul-single-p8",
        50,
        recipe_extra={
            "dispense_segments": [
                {"volume_ul": 196.25, "speed_ul_s": 375},
                {"volume_ul": 25, "speed_ul_s": 875},
            ],
        },
    )
    rejected = compile_method(bad_transfer)
    assert rejected["document"] is None
    assert any("exceeding total aspirated stroke" in i["message"] for i in rejected["issues"])

    # Direct liquid_recipe action must also enforce the conservation invariant.
    raw_recipe = {
        "mode": "single", "channels": [0], "timeout_ms": 2000,
        "target_liquid_ul": 50, "commanded_aspiration_ul": 55, "aspiration_speed_ul_s": 50,
        "aspiration_delay_ms": 0, "leading_air": {"volume_ul": 10, "speed_ul_s": 50},
        "trailing_air": {"volume_ul": 5, "speed_ul_s": 50},
        "before_leading_air": [], "before_liquid": [], "after_liquid": [],
        "before_dispense": [], "after_dispense": [],
        "dispense_segments": [{"volume_ul": 70.0001, "speed_ul_s": 375}],
        "final_empty_speed_ul_s": None, "final_empty_before": [], "multi": None,
    }
    res_bad = compile_method({"method": {"schema": "bms.bioxp-method.v1", "steps": [
        {"step_id": "raw", "type": "action", "action": "liquid_recipe", "inputs": {"recipe": raw_recipe}},
    ]}})
    assert res_bad["document"] is None
    assert any("exceeding total aspirated stroke" in i["message"] for i in res_bad["issues"])

    # Boundary: exact sum == commanded_aspiration + leading_air + trailing_air (70.0 uL) is legal.
    ok_recipe = deepcopy(raw_recipe)
    ok_recipe["dispense_segments"] = [{"volume_ul": 70, "speed_ul_s": 375}]
    res_ok = compile_method({"method": {"schema": "bms.bioxp-method.v1", "steps": [
        {"step_id": "raw", "type": "action", "action": "liquid_recipe", "inputs": {"recipe": ok_recipe}},
    ]}})
    assert res_ok["document"] is not None, res_ok["issues"]

    # Direct helper check.
    with pytest.raises(ValueError, match="exceeding total aspirated stroke"):
        validate_single_recipe_volume_conservation(raw_recipe)


# ---------------------------------------------------------------------------
# 3. [P1] Tecan p7-p8 single-dispense blowout (final_empty_speed_ul_s)
# ---------------------------------------------------------------------------


def test_single_dispense_blowout_defaults_and_explicit_overrides():
    # Omitted final_empty_speed_ul_s on T200 starter -> defaults to final segment speed (875) + post-blowout lift.
    defaulted = _compiled_actions(compile_method(_transfer_request("ethanol-t200-200ul-single-p8", 100)))
    assert [a["params"]["operation"] for a in defaulted] == ["cavro_liquid_recipe", "lift"]
    recipe = defaulted[0]["params"]["recipe"]
    assert recipe["final_empty_speed_ul_s"] == 875
    assert recipe["after_dispense"] == []
    assert recipe["liquid_settings"]["final_empty_default"]["speed_ul_s"] == 875

    # Explicit null or 0 disables blowout and keeps destination lift inside after_dispense.
    for override in (None, 0):
        disabled = _compiled_actions(compile_method(
            _transfer_request("ethanol-t200-200ul-single-p8", 100, recipe_extra={"final_empty_speed_ul_s": override})
        ))
        assert [a["params"]["operation"] for a in disabled] == ["cavro_liquid_recipe"]
        rec = disabled[0]["params"]["recipe"]
        assert rec["final_empty_speed_ul_s"] is None
        assert rec["after_dispense"][-1]["positioning"]["operation"] == "lift"

    # Explicit positive speed is preserved unchanged.
    custom = _compiled_actions(compile_method(
        _transfer_request("ethanol-t200-200ul-single-p8", 100, recipe_extra={"final_empty_speed_ul_s": 400})
    ))
    assert [a["params"]["operation"] for a in custom] == ["cavro_liquid_recipe", "lift"]
    assert custom[0]["params"]["recipe"]["final_empty_speed_ul_s"] == 400


# ---------------------------------------------------------------------------
# 4. [P1] LLD schema default ('pressure'), omitted LLD clarity, off-point context error
# ---------------------------------------------------------------------------


def test_lld_schema_default_is_pressure_and_omission_documented():
    schema = liquid_detection_schema()
    assert schema["properties"]["sensing"]["default"] == "pressure"
    assert schema["properties"]["sensing"]["enum"][0] == "pressure"
    assert "omitted" in schema["description"].lower()
    assert "{}" in schema["description"]

    catalog = method_catalog()
    transfer = next(a for a in catalog["actions"] if a["action"] == "transfer")
    class_variant = next(v for v in transfer["inputs"]["oneOf"] if "liquid_detection" in v["properties"])
    assert class_variant["properties"]["liquid_detection"]["properties"]["sensing"]["default"] == "pressure"

    # Passing {} enables pressure sensing on first draw; omitting keeps calibrated lowering.
    with_lld = _compiled_actions(compile_method(
        _transfer_request("ethanol-t200-200ul-single-p8", 100, include_liquid_detection=True)
    ))
    assert with_lld[0]["params"]["recipe"]["liquid_detection"]["sensing"] == "pressure"
    assert with_lld[0]["params"]["recipe"]["before_liquid"] == []

    without_lld = _compiled_actions(compile_method(
        _transfer_request("ethanol-t200-200ul-single-p8", 100, include_liquid_detection=False)
    ))
    assert "liquid_detection" not in without_lld[0]["params"]["recipe"]
    assert without_lld[0]["params"]["recipe"]["before_liquid"][-1]["positioning"]["operation"] == "lower"


def test_off_point_context_mismatch_surfaces_actionable_error_instead_of_timeout():
    # Setting context.target_volume_ul=50 against ethanol-t200-200ul-single-p8 must not fail with timeout_ms.
    req = _transfer_request(
        "ethanol-t200-200ul-single-p8",
        50,
        context_override={"target_volume_ul": 50},
    )
    result = compile_method(req)
    assert result["document"] is None
    rep_errors = [i for i in result["issues"] if i.get("category") == "representation"]
    assert rep_errors
    msg = rep_errors[0]["message"]
    assert "command timeout" not in msg.lower()
    assert "ethanol-t200-200ul-single-p8" in msg
    assert "target_volume_ul" in msg
    assert "[5, 20, 200]" in msg
    assert "volume scaling" in msg.lower()

    # Direct resolve_liquid_settings still stays advisory and reports available points.
    entry = _starter("ethanol-t200-200ul-single-p8")
    resolved = resolve_liquid_settings({}, liquid_class=entry, context={**entry["context"], "target_volume_ul": 50})
    assert resolved["resolved"] == {}
    assert resolved["issues"][0]["code"] == "liquid_context_mismatch"
    assert resolved["issues"][0]["available_measured_points_ul"] == [5, 20, 200]


# ---------------------------------------------------------------------------
# 5a. [P1] POST /api/bioxp/pipette/reinitialize + robot_client ok=True guard
# ---------------------------------------------------------------------------


def _make_reinit_client(
    monkeypatch,
    *,
    mutations: bool = True,
    status_code: int = 200,
    response_body: dict | None = None,
    failure: type[Exception] | None = None,
    generation: int = 77,
):
    monkeypatch.setenv("BMS_BIOXP_MUTATIONS_ENABLED", "1" if mutations else "0")
    requests: list[httpx.Request] = []
    default_body = {"ok": True, "outcome": "reinitialized", "process_status_codes": [32, 32, 32, 32]}

    def transport(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if failure is not None:
            raise failure("robot timeout", request=request)
        return httpx.Response(status_code, json=default_body if response_body is None else response_body)

    target = ValidatedBioXpTarget(
        api_url="http://robot:8123",
        scheme="http",
        hostname="robot",
        port=8123,
        resolved_addresses=(ip_address("192.0.2.10"),),
    )
    robot = BioXpRobotClient(target, transport=httpx.MockTransport(transport))
    conn = _LeasedConnection(robot, generation=generation)
    app = FastAPI()
    app.state.bioxp_runtime = SimpleNamespace(connection=conn)
    app.include_router(bioxp.router, prefix="/api/bioxp")
    return TestClient(app), requests, conn, robot


def test_robot_client_pipette_reinitialize_idempotency_and_ok_check():
    assert DEFAULT_ROBOT_ROUTES["pipette_reinitialize"] == ("POST", "/liquid/reinitialize", 185.0)
    calls: list[httpx.Request] = []
    next_response = {"ok": True, "outcome": "reinitialized", "process_status_codes": [32, 32, 32, 32]}

    def transport(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=next_response)

    target = ValidatedBioXpTarget(
        api_url="http://robot:8123",
        scheme="http",
        hostname="robot",
        port=8123,
        resolved_addresses=(ip_address("192.0.2.10"),),
    )
    robot = BioXpRobotClient(target, transport=httpx.MockTransport(transport))
    try:
        # Invalid explicit idempotency key is rejected before transport.
        with pytest.raises(RobotTransportError, match="idempotency key"):
            asyncio.run(robot.request("pipette_reinitialize", json_data={"idempotency_key": "short"}))
        assert calls == []

        # Omitted idempotency key generates a valid header automatically.
        payload = asyncio.run(robot.request("pipette_reinitialize"))
        assert payload["ok"] is True
        assert len(calls) == 1
        assert calls[0].method == "POST"
        assert calls[0].url.path == "/liquid/reinitialize"
        assert _IDEMPOTENCY_RE.fullmatch(calls[0].headers.get("idempotency-key", "")) is not None

        # HTTP 200 with ok=False MUST raise RobotResponseError(502, payload).
        next_response = {"ok": False, "outcome": "reinitialize_status_not_all_0", "process_status_codes": [64, 64, 64, 64]}
        with pytest.raises(RobotResponseError) as exc_info:
            asyncio.run(robot.request("pipette_reinitialize", json_data={"idempotency_key": "reinit:explicit-0001"}))
        assert exc_info.value.status_code == 502
        assert exc_info.value.detail == next_response
        assert calls[1].headers.get("idempotency-key") == "reinit:explicit-0001"
    finally:
        asyncio.run(robot.close())


def test_reinitialize_endpoint_relays_gates_and_surfaces_http200_ok_false(monkeypatch):
    # Happy path with auto-generated and forwarded Idempotency-Key.
    client, requests, conn, robot = _make_reinit_client(monkeypatch)
    try:
        r1 = client.post("/api/bioxp/pipette/reinitialize", json={"expected_connection_generation": 77})
        assert r1.status_code == 200, r1.text
        assert r1.json()["ok"] is True
        assert len(requests) == 1
        assert requests[0].url.path == "/liquid/reinitialize"
        assert _IDEMPOTENCY_RE.fullmatch(requests[0].headers.get("idempotency-key", "")) is not None

        r2 = client.post(
            "/api/bioxp/pipette/reinitialize",
            json={"expected_connection_generation": 77},
            headers={"Idempotency-Key": "ui:reinit-pipettes-0001"},
        )
        assert r2.status_code == 200, r2.text
        assert requests[1].headers.get("idempotency-key") == "ui:reinit-pipettes-0001"
        assert conn.lease_calls == [
            {"expected_generation": 77, "require_fresh": False},
            {"expected_generation": 77, "require_fresh": False},
        ]
    finally:
        asyncio.run(robot.close())

    # HTTP 200 with ok=False from robot must surface as HTTP 502 with robot payload intact.
    failed_body = {"ok": False, "outcome": "reinitialize_status_not_all_0", "process_status_codes": [64, 64, 64, 64]}
    client, requests, _, robot = _make_reinit_client(monkeypatch, status_code=200, response_body=failed_body)
    try:
        r = client.post("/api/bioxp/pipette/reinitialize", json={"expected_connection_generation": 77})
        assert r.status_code == 502, r.text
        assert r.json()["detail"] == failed_body
    finally:
        asyncio.run(robot.close())

    # Mutation access disabled -> 503 before transport.
    client, requests, _, robot = _make_reinit_client(monkeypatch, mutations=False)
    try:
        r = client.post("/api/bioxp/pipette/reinitialize", json={"expected_connection_generation": 77})
        assert r.status_code == 503
        assert requests == []
    finally:
        asyncio.run(robot.close())

    # Generation mismatch -> 409 before transport.
    client, requests, _, robot = _make_reinit_client(monkeypatch, generation=77)
    try:
        r = client.post("/api/bioxp/pipette/reinitialize", json={"expected_connection_generation": 78})
        assert r.status_code == 409
        assert requests == []
    finally:
        asyncio.run(robot.close())


# ---------------------------------------------------------------------------
# 5b. [P1] Pre-run software_initialized check in methods.py + connection.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pre_run_software_initialized_check_blocks_pipetting_allows_eject_and_clears_after_reinit(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("BMS_BIOXP_MUTATIONS_ENABLED", "1")
    db_path = tmp_path / "methods.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn_db:
        await conn_db.run_sync(lambda connection: UserTemplate.__table__.create(connection))
    migrate(db_path)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def session_dependency():
        async with sessions() as session:
            yield session

    robot_state = {"initialized": False, "calls": []}

    def dashboard_payload():
        return {
            "schema_version": "bioxp.operator_dashboard.v2",
            "generated_at": 1700000000.0,
            "ownership_generation": 1,
            "telemetry": {
                "pipettes": {
                    "channels": [
                        {"channel": ch, "available": True, "software_initialized": robot_state["initialized"]}
                        for ch in range(4)
                    ],
                },
            },
        }

    def robot_transport(request: httpx.Request) -> httpx.Response:
        robot_state["calls"].append((request.method, request.url.path))
        if request.url.path == "/status":
            return httpx.Response(200, json={"runtime_ready": True, "hardware_ready": True})
        if request.url.path == "/operator/v2/dashboard":
            return httpx.Response(200, json=dashboard_payload())
        if request.url.path == "/liquid/reinitialize":
            robot_state["initialized"] = True
            return httpx.Response(200, json={"ok": True, "outcome": "reinitialized", "process_status_codes": [32, 32, 32, 32]})
        if request.url.path == "/protocol/execute":
            body = json.loads(request.content)
            payload = bundle()
            job_id = "protocol-live-" + sha256(body["idempotency_key"].strip().encode()).hexdigest()
            payload["job_id"] = job_id
            payload["command"].update(command_id=job_id, idempotency_key=body["idempotency_key"].strip())
            payload["execution"]["runtime_state"]["job_id"] = job_id
            payload["execution"]["runtime_state"]["workflow"]["command_id"] = job_id
            payload["protocol"]["document"] = deepcopy(body["document"])
            return httpx.Response(202, json=payload)
        raise AssertionError(f"Unexpected robot path: {request.method} {request.url.path}")

    async def fake_resolver(_host: str) -> tuple[str, ...]:
        return ("10.0.0.10",)

    target_policy = BioXpTargetPolicy(
        allowed_hosts=("robot",),
        allowed_cidrs=("10.0.0.0/8",),
        resolver=fake_resolver,
    )
    profile_store = BioXpProfileStore(tmp_path / "profile.json")
    service = BioXpConnectionService(
        profile_store,
        target_policy,
        client_factory=lambda target: BioXpRobotClient(target, transport=httpx.MockTransport(robot_transport)),
        initial_generation=10,
    )
    await service.save_profile(BioXpProfile(api_url="http://robot:8123", display_name="Test BioXP"))
    snapshot = await service.connect()
    gen = snapshot.generation

    app = FastAPI()
    app.include_router(bioxp.router, prefix="/api/bioxp")
    app.dependency_overrides[get_session] = session_dependency
    app.state.bioxp_runtime = SimpleNamespace(connection=service)

    transfer_req = _transfer_request("ethanol-t200-200ul-single-p8", 50)
    eject_method = {
        "schema": "bms.bioxp-method.v1",
        "name": "Eject tips",
        "steps": [{"step_id": "e1", "type": "action", "action": "tip_eject", "inputs": {"channels": [0, 1, 2, 3]}}],
    }

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # 1. Pipetting quick-run is refused with 409 BEFORE /protocol/execute when software_initialized=False.
            blocked = await client.post("/api/bioxp/methods/quick-runs", json={
                "method": transfer_req["method"],
                "bindings": {},
                "dependencies": {},
                "idempotency_key": "run-blocked-0001",
                "expected_generation": gen,
                "acknowledge_live": True,
            })
            assert blocked.status_code == 409, blocked.text
            detail = blocked.json()["detail"]
            assert detail["code"] == "pipettes_not_initialized"
            assert detail["uninitialized_channels"] == [0, 1, 2, 3]
            assert detail["delivery"] == "not_submitted"
            assert not any(path == "/protocol/execute" for _, path in robot_state["calls"])

            # 2. tip_eject quick-run MUST still be allowed even when software_initialized=False (E0R recovery).
            eject_reply = await client.post("/api/bioxp/methods/quick-runs", json={
                "method": eject_method,
                "bindings": {},
                "dependencies": {},
                "idempotency_key": "run-eject-0001",
                "expected_generation": gen,
                "acknowledge_live": True,
            })
            assert eject_reply.status_code == 202, eject_reply.text

            # 3. Reinitialize pipettes invalidates cache and sets software_initialized=True.
            reinit = await client.post("/api/bioxp/pipette/reinitialize", json={"expected_connection_generation": gen})
            assert reinit.status_code == 200, reinit.text
            assert reinit.json()["ok"] is True

            # 4. Now pipetting quick-run succeeds and dispatches /protocol/execute!
            allowed = await client.post("/api/bioxp/methods/quick-runs", json={
                "method": transfer_req["method"],
                "bindings": {},
                "dependencies": {},
                "idempotency_key": "run-allowed-0001",
                "expected_generation": gen,
                "acknowledge_live": True,
            })
            assert allowed.status_code == 202, allowed.text
    finally:
        await service.close()
        await engine.dispose()


# ---------------------------------------------------------------------------
# 5c. [P1] method_report.py preserves 'ambiguous' + method_recovery.py 'reconciling'
# ---------------------------------------------------------------------------


def test_method_report_preserves_ambiguous_status_on_child_and_occurrence():
    stage = SimpleNamespace(current_action_id=None, completed_actions=["a1"], status="completed")
    snapshot = {"compilation": {"provenance": [
        {"occurrence_id": "occ-1", "native_action_ids": ["a1", "a2"]},
    ]}}
    # Direct ambiguous action result (no explicit ok=False).
    state = SimpleNamespace(
        action_results=[
            {"action_id": "a1", "ok": True, "status": "completed"},
            {"action_id": "a2", "status": "ambiguous"},
        ],
        stage_states={"stage": stage},
    )
    row = occurrence_outcomes(snapshot, state)[0]
    assert row["children"][0]["status"] == "completed"
    assert row["children"][1]["status"] == "ambiguous"
    assert row["status"] == "ambiguous"

    # Nested child_outcome with status='ambiguous' also preserves 'ambiguous'.
    nested_stage = SimpleNamespace(current_action_id=None, completed_actions=[], status="completed")
    nested_state = SimpleNamespace(
        action_results=[{"action_id": "a1", "child_outcomes": [{"status": "ambiguous"}]}],
        stage_states={"stage": nested_stage},
    )
    nested_row = occurrence_outcomes(
        {"compilation": {"provenance": [{"occurrence_id": "occ-2", "native_action_ids": ["a1"]}]}},
        nested_state,
    )[0]
    assert nested_row["children"][0]["status"] == "ambiguous"
    assert nested_row["status"] == "ambiguous"

    # Explicit failure still takes precedence over ambiguous.
    fail_state = SimpleNamespace(
        action_results=[{"action_id": "a1", "ok": False, "status": "failed", "child_outcomes": [{"status": "ambiguous"}]}],
        stage_states={"stage": nested_stage},
    )
    fail_row = occurrence_outcomes(
        {"compilation": {"provenance": [{"occurrence_id": "occ-3", "native_action_ids": ["a1"]}]}},
        fail_state,
    )[0]
    assert fail_row["children"][0]["status"] == "failed"
    assert fail_row["status"] == "failed"


def test_method_recovery_preview_reports_clear_message_for_reconciling_phase(monkeypatch):
    client, runtime = make_client(monkeypatch, mutations=False)
    job = held_bundle()
    job["execution"]["runtime_state"]["workflow"].update(
        phase="reconciling",
        held_reason="workflow_settlement_unknown",
    )
    runtime.connection.client.responses["protocol_job"] = job
    response = client.post(f"/api/bioxp/methods/runs/{JOB}/recovery-preview", json=recovery())
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert "reconciling" in detail.lower()
    assert "workflow_settlement_unknown" in detail
    assert "Selected hold is not current" not in detail
