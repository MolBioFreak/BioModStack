"""Relay tests for POST /api/bioxp/confirm-tip-removal through real router and robot client."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from ipaddress import ip_address
import json
import re
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routers import bioxp
from services.bioxp.connection import BioXpConnectionService
from services.bioxp.errors import ConnectionStateError, RobotTransportError
from services.bioxp.robot_client import BioXpRobotClient, DEFAULT_ROBOT_ROUTES
from services.bioxp.target_policy import ValidatedBioXpTarget

_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{7,199}$")

ROBOT_OK_RESPONSE = {
    "ok": True,
    "channels_requested": [0, 2],
    "reconciled_empty_channels": [0],
    "still_loaded_channels": [2],
    "physical_effect_verified": False,
}


class _LeasedConnection:
    request_active = BioXpConnectionService.request_active
    _request_client = staticmethod(BioXpConnectionService._request_client)

    def __init__(self, client: BioXpRobotClient, *, generation: int = 77) -> None:
        self.client = client
        self.generation = generation
        self._v1_workflow_lock = asyncio.Lock()
        self.lease_calls: list[dict[str, object]] = []

    @asynccontextmanager
    async def active_request_lease(self, *, expected_generation: int, require_fresh: bool):
        self.lease_calls.append({
            "expected_generation": expected_generation,
            "require_fresh": require_fresh,
        })
        if expected_generation != self.generation:
            raise ConnectionStateError(
                f"BioXP connection generation mismatch: expected {expected_generation}, current {self.generation}"
            )
        yield self.client


def _make_client(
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

    def transport(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if failure is not None:
            raise failure("robot timeout", request=request)
        return httpx.Response(status_code, json=ROBOT_OK_RESPONSE if response_body is None else response_body)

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


def test_robot_route_contract_and_idempotency_enforcement():
    assert DEFAULT_ROBOT_ROUTES["confirm_tip_removal"] == ("POST", "/liquid/confirm-tip-removal", 125.0)
    calls: list[httpx.Request] = []

    def transport(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=ROBOT_OK_RESPONSE)

    target = ValidatedBioXpTarget(
        api_url="http://robot:8123",
        scheme="http",
        hostname="robot",
        port=8123,
        resolved_addresses=(ip_address("192.0.2.10"),),
    )
    robot = BioXpRobotClient(target, transport=httpx.MockTransport(transport))
    try:
        with pytest.raises(RobotTransportError, match="idempotency key"):
            asyncio.run(robot.request("confirm_tip_removal", json_data={"channels": [0]}))
        with pytest.raises(RobotTransportError, match="idempotency key"):
            asyncio.run(robot.request("confirm_tip_removal", json_data={"channels": [0], "idempotency_key": "short"}))
        assert calls == []

        payload = asyncio.run(
            robot.request("confirm_tip_removal", json_data={"channels": [0, 2], "idempotency_key": "confirm:key-12345"})
        )
        assert payload == ROBOT_OK_RESPONSE
        assert len(calls) == 1
        assert calls[0].method == "POST"
        assert calls[0].url.path == "/liquid/confirm-tip-removal"
        assert calls[0].headers.get("idempotency-key") == "confirm:key-12345"
        assert json.loads(calls[0].content) == {"channels": [0, 2]}
    finally:
        asyncio.run(robot.close())


def test_confirm_tip_removal_relays_with_generated_and_forwarded_idempotency_key(monkeypatch):
    client, requests, conn, robot = _make_client(monkeypatch)
    try:
        # Without caller Idempotency-Key header: BMS supplies a valid robot key.
        r1 = client.post(
            "/api/bioxp/confirm-tip-removal",
            json={"expected_connection_generation": 77, "channels": [0, 2]},
        )
        assert r1.status_code == 200, r1.text
        assert r1.json() == ROBOT_OK_RESPONSE
        assert len(requests) == 1
        assert requests[0].method == "POST"
        assert requests[0].url.path == "/liquid/confirm-tip-removal"
        assert json.loads(requests[0].content) == {"channels": [0, 2]}
        generated_key = requests[0].headers.get("idempotency-key", "")
        assert _IDEMPOTENCY_RE.fullmatch(generated_key) is not None

        # With caller Idempotency-Key header: BMS forwards exact key unchanged.
        explicit_key = "ui:confirm-tip-removal-0001"
        r2 = client.post(
            "/api/bioxp/confirm-tip-removal",
            json={"expected_connection_generation": 77, "channels": [1, 3]},
            headers={"Idempotency-Key": explicit_key},
        )
        assert r2.status_code == 200, r2.text
        assert len(requests) == 2
        assert requests[1].headers.get("idempotency-key") == explicit_key
        assert json.loads(requests[1].content) == {"channels": [1, 3]}
        assert conn.lease_calls == [
            {"expected_generation": 77, "require_fresh": False},
            {"expected_generation": 77, "require_fresh": False},
        ]
    finally:
        asyncio.run(robot.close())


@pytest.mark.parametrize(
    "body",
    [
        {"expected_connection_generation": 77, "channels": []},
        {"expected_connection_generation": 77, "channels": [0, 0]},
        {"expected_connection_generation": 77, "channels": [-1]},
        {"expected_connection_generation": 77, "channels": [4]},
        {"expected_connection_generation": 77, "channels": [0, 1, 2, 3, 4]},
        {"expected_connection_generation": 77, "channels": [True]},
        {"expected_connection_generation": 77, "channels": [False]},
        {"expected_connection_generation": 77, "channels": ["0"]},
        {"expected_connection_generation": 77, "channels": [0.0]},
        {"expected_connection_generation": -1, "channels": [0]},
        {"expected_connection_generation": True, "channels": [0]},
        {"channels": [0]},
        {"expected_connection_generation": 77, "channels": [0], "extra": 1},
    ],
)
def test_confirm_tip_removal_rejects_invalid_payloads_before_transport(monkeypatch, body):
    client, requests, _, robot = _make_client(monkeypatch)
    try:
        response = client.post("/api/bioxp/confirm-tip-removal", json=body)
        assert response.status_code == 422, response.text
        assert requests == []
    finally:
        asyncio.run(robot.close())


@pytest.mark.parametrize("bad_headers", [
    [("Idempotency-Key", "short")],
    [("Idempotency-Key", "bad key-1234")],
    [("Idempotency-Key", "")],
    [("Idempotency-Key", "confirm:dup-12345"), ("Idempotency-Key", "confirm:dup-12345")],
])
def test_confirm_tip_removal_rejects_invalid_or_duplicate_idempotency_headers(monkeypatch, bad_headers):
    client, requests, _, robot = _make_client(monkeypatch)
    try:
        response = client.post(
            "/api/bioxp/confirm-tip-removal",
            json={"expected_connection_generation": 77, "channels": [0]},
            headers=bad_headers,
        )
        assert response.status_code == 422, response.text
        assert requests == []
    finally:
        asyncio.run(robot.close())


def test_confirm_tip_removal_enforces_mutation_access_generation_and_robot_errors(monkeypatch):
    # Mutation guard blocks when BMS_BIOXP_MUTATIONS_ENABLED=0.
    client, requests, _, robot = _make_client(monkeypatch, mutations=False)
    try:
        r = client.post("/api/bioxp/confirm-tip-removal", json={"expected_connection_generation": 77, "channels": [0]})
        assert r.status_code == 503
        assert requests == []
    finally:
        asyncio.run(robot.close())

    # Generation mismatch refuses before robot transport.
    client, requests, _, robot = _make_client(monkeypatch, generation=77)
    try:
        r = client.post("/api/bioxp/confirm-tip-removal", json={"expected_connection_generation": 78, "channels": [0]})
        assert r.status_code == 409
        assert requests == []
    finally:
        asyncio.run(robot.close())

    # Robot 502 error response is translated via _translate_robot_error.
    robot_err = {"detail": {"ok": False, "error": "tip_query_invalid"}}
    client, requests, _, robot = _make_client(monkeypatch, status_code=502, response_body=robot_err)
    try:
        r = client.post("/api/bioxp/confirm-tip-removal", json={"expected_connection_generation": 77, "channels": [0]})
        assert r.status_code == 502
        assert r.json()["detail"] == robot_err["detail"]
        assert len(requests) == 1
    finally:
        asyncio.run(robot.close())

    # Timeout is translated as 504 without retry.
    client, requests, _, robot = _make_client(monkeypatch, failure=httpx.ReadTimeout)
    try:
        r = client.post("/api/bioxp/confirm-tip-removal", json={"expected_connection_generation": 77, "channels": [0]})
        assert r.status_code == 504
        assert len(requests) == 1
    finally:
        asyncio.run(robot.close())
