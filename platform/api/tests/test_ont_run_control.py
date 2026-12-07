from __future__ import annotations

import asyncio
import copy
import hashlib
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

API_ROOT = Path(__file__).resolve().parents[1]
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

import database  # noqa: E402
from database import Base, OntInstrumentRun, OntInstrumentRunEvent
from migrations.add_ont_instrument_run_ledger import migrate as migrate_ont_ledger  # noqa: E402
from migrations.add_ont_protocol_preflight import migrate as migrate_ont_preflight  # noqa: E402
from migrations.add_ont_terminal_artifact_manifests import migrate as migrate_ont_terminal_manifests  # noqa: E402
from migrations.sqlite_sha256 import register_sqlite_sha256  # noqa: E402
from routers import ont_runs  # noqa: E402
from services import ont_run_control  # noqa: E402
from services.ont_run_control import (  # noqa: E402
    build_start_preflight,
    build_plasmid_qc_handoff,
)


async def _seed_server_observed_run(
    *,
    state: str = "running",
    minknow_run_id: str = "PRIVATE-MINKNOW-RUN",
    output_files: dict[str, list[str]] | None = None,
    output_directories: dict[str, str] | None = None,
) -> str:
    """Seed a host-observed row only for server-internal lifecycle tests.

    Physical starts are retired in this phase, so tests that exercise retained
    refresh/stop/handoff internals must not recreate a browser-reachable start.
    """
    run_id = "ont-run-server-observed"
    now = ont_run_control._utc_now()
    files = output_files or {"fastq": [], "pod5": [], "bam": []}
    async with ont_run_control.async_session() as session:
        session.add(
            OntInstrumentRun(
                id=run_id,
                position_id="X1",
                minknow_run_id=minknow_run_id,
                state=state,
                observed_at=now,
                observed_generation=1,
                sample_id="sample-safe",
                experiment_group="group-safe",
                kit="PRIVATE-KIT",
                output_directories=output_directories or {"reads": "/private/output"},
                output_files=files,
                handoff_ready=bool(files.get("fastq") or files.get("bam")),
                last_minknow_payload={"protocol_id": "PRIVATE-PROTOCOL", "rpc": {"target": "PRIVATE-RPC"}},
            )
        )
        session.add(
            OntInstrumentRunEvent(
                id="ont-run-event-server-observed",
                run_id=run_id,
                event_type="status_observed",
                state=state,
                observed_at=now,
                observed_generation=1,
                minknow_payload={"flow_cell_id": "PRIVATE-FLOWCELL", "history": ["PRIVATE-HISTORY"]},
                output_files=files,
            )
        )
        await session.commit()
    return run_id


@pytest.fixture(autouse=True)
def durable_test_ledger(monkeypatch, tmp_path: Path):
    db_path = tmp_path / "ont-ledger.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        poolclass=NullPool,
        json_serializer=database._canonical_sqlite_json,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def register_manifest_hashing(dbapi_connection, _connection_record) -> None:
        register_sqlite_sha256(dbapi_connection)
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async def create_schema() -> None:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    asyncio.run(create_schema())
    migrate_ont_ledger(str(db_path))
    migrate_ont_preflight(str(db_path))
    migrate_ont_terminal_manifests(str(db_path))
    factory = sessionmaker(engine, class_=ont_run_control.AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(ont_run_control, "async_session", factory)
    yield
    asyncio.run(engine.dispose())


def test_start_preflight_blocks_running_position_and_missing_output_directory() -> None:
    payload = build_start_preflight(
        position={
            "position": "X1",
            "running": True,
            "flow_cell": {"present": True, "product_code": "FLO-MIN114"},
        },
        kit="SQK-LSK114",
        basecalling_enabled=False,
        output_directories={},
    )

    assert payload["can_start"] is False
    assert payload["blockers"] == ["position_already_running", "output_directory_missing"]


def test_start_preflight_allows_ready_position_with_requested_kit_and_output_dir() -> None:
    payload = build_start_preflight(
        position={
            "position": "X1",
            "running": False,
            "flow_cell": {"present": True, "product_code": "FLO-MIN114"},
        },
        kit="SQK-LSK114",
        basecalling_enabled=True,
        basecalling_options={"simplex_models": ["dna_r10.4.1_e8.2_400bps_sup"]},
        output_directories={"reads": "/data/minknow"},
    )

    assert payload["can_start"] is True
    assert payload["blockers"] == []
    assert payload["protocol_id"] is None
    assert payload["basecalling_options"]["simplex_models"] == ["dna_r10.4.1_e8.2_400bps_sup"]


def test_restart_position_requires_confirmation_but_remains_host_agent_contract(monkeypatch) -> None:
    calls: list[tuple[str, str, dict | None]] = []

    def fake_request(method, path, payload=None, *, query=None):
        calls.append((method, path, payload))
        return {
            "detail": "BMS does not yet perform a MinKNOW/Mk1D instrument restart",
            "position": {"position": "MD-105428", "device_type": "MINION"},
            "host": "secret-host",
            "output_directory": "/secret/path",
            "protocol_id": "secret-protocol",
        }

    monkeypatch.setattr(ont_run_control, "request_host_agent", fake_request)

    for invalid_confirmation in (False, "false", 1, None):
        with pytest.raises(ValueError, match="confirm_restart"):
            ont_run_control.restart_position("MD-105428", confirm_restart=invalid_confirmation)

    payload = ont_run_control.restart_position("MD-105428", confirm_restart=True)

    assert payload == {
        "action": "restart",
        "detail": "BMS does not yet perform a MinKNOW/Mk1D instrument restart",
        "position": "MD-105428",
        "accepted": False,
        "fake_or_demo_devices": False,
    }
    assert calls == [("POST", "/ont/positions/MD-105428/restart", {"confirm_restart": True})]


def test_restart_endpoint_rejects_browser_fields_outside_literal_confirmation(monkeypatch) -> None:
    app = FastAPI()
    app.include_router(ont_runs.router, prefix="/api/ont")
    client = TestClient(app)
    calls: list[tuple[object, ...]] = []

    def fake_request(*args, **kwargs):
        calls.append((*args, kwargs))
        return {
            "detail": "restart remains disabled",
            "position": "MD-105428",
            "host": "secret-host",
        }

    monkeypatch.setattr(ont_run_control, "request_host_agent", fake_request)

    invalid_bodies = (
        {},
        {"confirm_restart": False},
        {"confirm_restart": None},
        {"confirm_restart": "true"},
        {"confirm_restart": "false"},
        {"confirm_restart": 1},
        {"confirm_restart": 0},
        {"confirm_restart": []},
        {"confirm_restart": {}},
        {"confirm_restart": True, "host": "browser-injected"},
    )
    for body in invalid_bodies:
        rejected = client.post("/api/ont/positions/MD-105428/restart", json=body)
        assert rejected.status_code == 422, body
    assert calls == []

    accepted = client.post(
        "/api/ont/positions/MD-105428/restart",
        json={"confirm_restart": True},
    )
    assert accepted.status_code == 200
    assert calls == [(
        "POST",
        "/ont/positions/MD-105428/restart",
        {"confirm_restart": True},
        {},
    )]


def test_protocol_catalog_issues_opaque_receipts_without_exposing_protocol_paths_or_models(monkeypatch) -> None:
    app = FastAPI()
    app.include_router(ont_runs.router, prefix="/api/ont")
    client = TestClient(app)
    monkeypatch.setattr(
        ont_run_control,
        "get_position_protocol_options",
        lambda position, kit=None, basecalling_enabled=True: {
            "position": position,
            "device_type": "mk1d",
            "can_start": True,
            "blockers": [],
            "protocol_id": "sequencing/sequencing_MIN114_DNA_e8_2_400K",
            "kit": "SQK-LSK114",
            "basecalling_enabled": True,
            "basecalling_options": {"simplex_models": ["dna_r10.4.1_e8.2_400bps_sup"]},
            "output_directories": {"reads": "/var/lib/minknow/data"},
            "flow_cell": {"present": True, "flow_cell_id": "FC-001", "product_code": "FLO-MIN114"},
            "fake_or_demo_devices": False,
        },
    )

    response = client.get("/api/ont/positions/X1/protocol-options")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["position"] == "X1"
    assert payload["can_start"] is True
    assert payload["options"] and len(payload["options"]) == 1
    option = payload["options"][0]
    assert option["option_id"].startswith("ont-option-")
    assert option["option_receipt_id"].startswith("ont-preflight-")
    assert option["output_policy_id"].startswith("ont-output-policy-")
    assert option["protocol_label"]
    assert "protocol_id" not in option
    assert "basecalling_options" not in option
    assert "output_directories" not in payload
    assert "/var/lib/minknow/data" not in response.text
    assert "dna_r10.4.1_e8.2_400bps_sup" not in response.text


@pytest.mark.asyncio
async def test_intent_start_requires_literal_true_before_database_access() -> None:
    for invalid_confirmation in (False, "false", 1, None):
        with pytest.raises(ValueError, match="confirm_start"):
            await ont_run_control.validate_armed_intent_start(
                "not-loaded",
                {"confirm_start": invalid_confirmation, "intent_generation": 1},
            )


@pytest.mark.parametrize("invalid_confirmation", ["true", "false", 0, 1, None])
def test_intent_start_request_model_rejects_coercible_confirmations(invalid_confirmation) -> None:
    with pytest.raises(ValidationError):
        ont_runs.OntIntentStartRequest.model_validate(
            {"confirm_start": invalid_confirmation, "intent_generation": 1}
        )


def test_terminal_output_filter_rejects_host_reported_symlink(tmp_path: Path) -> None:
    target = tmp_path / "real.fastq"
    target.write_text("@read\nACGT\n+\n!!!!\n", encoding="utf-8")
    link = tmp_path / "reported.fastq"
    link.symlink_to(target)

    assert ont_run_control._existing_output_files(
        {"fastq": [str(link)]}, approved_roots=(tmp_path,)
    ) == {
        "fastq": [],
        "pod5": [],
        "bam": [],
    }


def test_terminal_output_filter_rejects_symlinked_parent_before_resolution(tmp_path: Path) -> None:
    actual = tmp_path / "actual"
    actual.mkdir()
    target = actual / "reads.fastq"
    target.write_text("@read\nACGT\n+\n!!!!\n", encoding="utf-8")
    alias = tmp_path / "alias"
    alias.symlink_to(actual, target_is_directory=True)

    assert ont_run_control._existing_output_files(
        {"fastq": [str(alias / "reads.fastq")]}, approved_roots=(tmp_path,)
    ) == {
        "fastq": [],
        "pod5": [],
        "bam": [],
    }


def test_terminal_output_filter_rejects_file_outside_configured_minknow_root(tmp_path: Path) -> None:
    approved = tmp_path / "minknow-output"
    approved.mkdir()
    outside = tmp_path / "outside.fastq"
    outside.write_text("@read\nACGT\n+\n!!!!\n", encoding="utf-8")
    record = OntInstrumentRun(
        minknow_run_id="PRIVATE-MINKNOW-RUN",
        output_directories={"reads": str(approved)},
    )

    _state, output_files, _snapshot = ont_run_control._bounded_host_snapshot(
        record,
        {
            "status": "completed",
            "minknow_run_id": "PRIVATE-MINKNOW-RUN",
            "output_files": {"fastq": [str(outside)]},
        },
    )

    assert output_files == {"fastq": [], "pod5": [], "bam": []}


def test_terminal_output_filter_rejects_lexical_traversal_inside_configured_root(tmp_path: Path) -> None:
    approved = tmp_path / "minknow-output"
    approved.mkdir()
    (approved / "nested").mkdir()
    target = approved / "reads.fastq"
    target.write_text("@read\nACGT\n+\n!!!!\n", encoding="utf-8")
    traversal = approved / "nested" / ".." / target.name
    record = OntInstrumentRun(
        minknow_run_id="PRIVATE-MINKNOW-RUN",
        output_directories={"reads": str(approved)},
    )

    _state, output_files, _snapshot = ont_run_control._bounded_host_snapshot(
        record,
        {
            "status": "completed",
            "minknow_run_id": "PRIVATE-MINKNOW-RUN",
            "output_files": {"fastq": [str(traversal)]},
        },
    )

    assert output_files == {"fastq": [], "pod5": [], "bam": []}


def test_protocol_catalog_maps_arbitrary_host_blockers_to_finite_public_reason() -> None:
    blockers = ont_run_control._catalog_blockers(
        {
            "protocol_id": "opaque-internal-protocol",
            "blockers": ["flowcell_absent", "/secret/path: protocol internal-id failed"],
        }
    )

    assert blockers == ["flowcell_absent", "host_preflight_unavailable"]
    assert "/secret" not in " ".join(blockers)


@pytest.mark.asyncio
async def test_protocol_catalog_requires_literal_host_booleans(monkeypatch) -> None:
    malformed = {
        "position": "X1",
        "device_type": "mk1d",
        "can_start": "false",
        "blockers": [],
        "protocol_id": "sequencing/opaque",
        "kit": "SQK-LSK114",
        "basecalling_enabled": "false",
        "basecalling_options": {},
        "output_directories": {"reads": "/var/lib/minknow/data"},
        "flow_cell": {"present": "false"},
    }
    monkeypatch.setattr(
        ont_run_control,
        "get_position_protocol_options",
        lambda *_args, **_kwargs: malformed,
    )

    catalog = await ont_run_control.issue_position_protocol_catalog("X1")

    assert catalog["can_start"] is False
    assert catalog["flow_cell_present"] is False
    assert catalog["options"] == []
    assert ont_run_control._option_snapshot("X1", malformed)["basecalling_enabled"] is False


def test_stop_route_requires_literal_confirmation(monkeypatch) -> None:
    app = FastAPI()
    app.include_router(ont_runs.router, prefix="/api/ont")
    calls = []
    monkeypatch.setattr(ont_run_control, "request_host_agent", lambda *a, **k: calls.append(a) or {})

    response = TestClient(app).post("/api/ont/runs/run-1/stop", json={"confirm_stop": "true"})

    assert response.status_code == 422
    assert calls == []


@pytest.mark.asyncio
async def test_run_intent_binds_opaque_option_to_durable_ledger_and_rejects_raw_protocol_inputs(monkeypatch) -> None:
    host_preflight = {
        "position": "X1",
        "device_type": "mk1d",
        "can_start": True,
        "blockers": [],
        "protocol_id": "sequencing/sequencing_MIN114_DNA_e8_2_400K",
        "kit": "SQK-LSK114",
        "basecalling_enabled": True,
        "basecalling_options": {"simplex_models": ["sup"]},
        "output_directories": {"reads": "/var/lib/minknow/data"},
        "flow_cell": {"present": True, "flow_cell_id": "FC-001", "product_code": "FLO-MIN114"},
        "fake_or_demo_devices": False,
    }
    monkeypatch.setattr(ont_run_control, "get_position_protocol_options", lambda *_args, **_kwargs: host_preflight)

    catalog = await ont_run_control.issue_position_protocol_catalog("X1")
    option = catalog["options"][0]
    intent = await ont_run_control.create_run_intent(
        "X1",
        {
            "option_id": option["option_id"],
            "option_receipt_id": option["option_receipt_id"],
            "sample_id": "plasmid-A12",
            "experiment_group": "verification",
        },
    )

    assert intent["id"].startswith("ont-run-")
    assert intent["state"] == "armed"
    assert intent["selected_option_id"] == option["option_id"]
    assert intent["flow_cell_identity"] != "FC-001"
    assert "minknow_run_id" not in intent
    assert [event["event_type"] for event in intent["events"]] == ["preflight_armed"]
    with pytest.raises(ValueError, match="opaque option"):
        await ont_run_control.create_run_intent(
            "X1",
            {
                "option_id": option["option_id"],
                "option_receipt_id": option["option_receipt_id"],
                "protocol": {"arbitrary": "json"},
                "output_directory": "/caller/chosen/path",
            },
        )


@pytest.mark.asyncio
async def test_public_start_failure_is_reported_without_backend_internals(monkeypatch) -> None:
    async def lost_contact(_run_id: str, _payload: dict) -> dict:
        raise RuntimeError("Lost contact with MinKNOW while starting. Check MinKNOW before retrying.")

    monkeypatch.setattr(ont_run_control, "validate_armed_intent_start", lost_contact)
    app = FastAPI()
    app.include_router(ont_runs.router, prefix="/api/ont")
    response = TestClient(app).post(
        "/api/ont/runs/ont-run-safe/start",
        json={"confirm_start": True, "intent_generation": 1},
    )

    assert response.status_code == 502
    assert response.json() == {"detail": "Lost contact with MinKNOW while starting. Check MinKNOW before retrying."}


@pytest.mark.asyncio
async def test_intent_start_rereads_position_and_invalidates_changed_flowcell_without_host_start(monkeypatch) -> None:
    host_preflight = {
        "position": "X1",
        "device_type": "mk1d",
        "can_start": True,
        "blockers": [],
        "protocol_id": "sequencing/min114",
        "kit": "SQK-LSK114",
        "basecalling_enabled": True,
        "basecalling_options": {"simplex_models": ["sup"]},
        "output_directories": {"reads": "/var/lib/minknow/data"},
        "flow_cell": {"present": True, "flow_cell_id": "FC-001", "product_code": "FLO-MIN114"},
    }
    monkeypatch.setattr(ont_run_control, "get_position_protocol_options", lambda *_args, **_kwargs: host_preflight)
    option = (await ont_run_control.issue_position_protocol_catalog("X1"))["options"][0]
    intent = await ont_run_control.create_run_intent(
        "X1", {"option_id": option["option_id"], "option_receipt_id": option["option_receipt_id"]}
    )
    monkeypatch.setattr(
        ont_run_control,
        "get_position_protocol_options",
        lambda _position, _kit=None: {
            "position": "X1",
            "device_type": "mk1d",
            "running": False,
            "flow_cell": {"present": True, "flow_cell_id": "FC-CHANGED", "product_code": "FLO-MIN114"},
        },
    )
    monkeypatch.setattr(
        ont_run_control,
        "request_host_agent",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("start must not call host-agent")),
    )

    with pytest.raises(ValueError, match="flowcell_mismatch"):
        await ont_run_control.validate_armed_intent_start(
            intent["id"], {"confirm_start": True, "intent_generation": intent["observed_generation"]}
        )

    persisted = await ont_run_control.get_instrument_run(intent["id"])
    assert persisted is not None
    assert persisted["state"] == "armed"
    assert persisted["preflight"]["invalidation_reason"] == "flowcell_mismatch"
    assert [event["event_type"] for event in persisted["events"]] == ["preflight_armed", "preflight_invalidated"]


@pytest.mark.asyncio
async def test_intent_start_invalidates_changed_protocol_capability_digest_without_host_start(monkeypatch) -> None:
    initial = {
        "position": "X1",
        "device_type": "mk1d",
        "can_start": True,
        "blockers": [],
        "protocol_id": "sequencing/initial-protocol",
        "kit": "SQK-LSK114",
        "basecalling_enabled": True,
        "basecalling_options": {"simplex_models": ["initial-model"]},
        "output_directories": {"reads": "/private/initial-output"},
        "flow_cell": {"present": True, "flow_cell_id": "FC-001", "product_code": "FLO-MIN114"},
    }
    monkeypatch.setattr(ont_run_control, "get_position_protocol_options", lambda *_args, **_kwargs: initial)
    option = (await ont_run_control.issue_position_protocol_catalog("X1"))["options"][0]
    intent = await ont_run_control.create_run_intent(
        "X1", {"option_id": option["option_id"], "option_receipt_id": option["option_receipt_id"]}
    )
    changed = {**initial, "basecalling_options": {"simplex_models": ["replacement-model"]}}
    monkeypatch.setattr(ont_run_control, "get_position_protocol_options", lambda *_args, **_kwargs: changed)
    monkeypatch.setattr(ont_run_control, "get_ont_position", lambda _position, _kit=None: initial)
    monkeypatch.setattr(
        ont_run_control,
        "request_host_agent",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("intent start must not contact a raw host start route")),
    )

    with pytest.raises(ValueError, match="capability_mismatch"):
        await ont_run_control.validate_armed_intent_start(
            intent["id"], {"confirm_start": True, "intent_generation": intent["observed_generation"]}
        )


@pytest.mark.asyncio
async def test_public_intent_projection_omits_raw_protocol_flowcell_paths_and_event_payloads(monkeypatch) -> None:
    monkeypatch.setattr(
        ont_run_control,
        "get_position_protocol_options",
        lambda *_args, **_kwargs: {
            "position": "X1",
            "device_type": "mk1d",
            "can_start": True,
            "blockers": [],
            "protocol_id": "protocol/PRIVATE-PROTOCOL",
            "kit": "PRIVATE-KIT",
            "basecalling_enabled": True,
            "basecalling_options": {"simplex_models": ["PRIVATE-MODEL"]},
            "output_directories": {"reads": "/private/output"},
            "flow_cell": {"present": True, "flow_cell_id": "PRIVATE-FLOWCELL", "product_code": "PRIVATE-PRODUCT"},
        },
    )
    option = (await ont_run_control.issue_position_protocol_catalog("X1"))["options"][0]
    intent = await ont_run_control.create_run_intent(
        "X1", {"option_id": option["option_id"], "option_receipt_id": option["option_receipt_id"]}
    )

    rendered = str(intent)
    for secret in ("PRIVATE-PROTOCOL", "PRIVATE-KIT", "PRIVATE-MODEL", "/private/output", "PRIVATE-FLOWCELL", "PRIVATE-PRODUCT"):
        assert secret not in rendered
    assert "minknow_payload" not in rendered
    assert "output_files" not in rendered


@pytest.mark.asyncio
async def test_armed_intent_revalidation_rejects_nonliteral_host_can_start(monkeypatch) -> None:
    host_preflight = {
        "position": "X1",
        "device_type": "mk1d",
        "can_start": True,
        "blockers": [],
        "protocol_id": "PRIVATE-PROTOCOL",
        "kit": "PRIVATE-KIT",
        "basecalling_enabled": True,
        "basecalling_options": {"simplex_models": ["PRIVATE-MODEL"]},
        "output_directories": {"reads": "/private/output"},
        "flow_cell": {"present": True, "flow_cell_id": "PRIVATE-FLOWCELL"},
    }
    monkeypatch.setattr(
        ont_run_control,
        "get_position_protocol_options",
        lambda *_args, **_kwargs: host_preflight,
    )
    option = (await ont_run_control.issue_position_protocol_catalog("X1"))["options"][0]
    intent = await ont_run_control.create_run_intent(
        "X1", {"option_id": option["option_id"], "option_receipt_id": option["option_receipt_id"]}
    )
    host_preflight["can_start"] = "false"

    with pytest.raises(ValueError, match="protocol_capability_unavailable"):
        await ont_run_control.validate_armed_intent_start(
            intent["id"], {"confirm_start": True, "intent_generation": intent["observed_generation"]}
        )


@pytest.mark.asyncio
async def test_armed_intent_revalidation_rejects_nonboolean_basecalling_evidence(monkeypatch) -> None:
    host_preflight = {
        "position": "X1",
        "device_type": "mk1d",
        "can_start": True,
        "blockers": [],
        "protocol_id": "PRIVATE-PROTOCOL",
        "kit": "PRIVATE-KIT",
        "basecalling_enabled": False,
        "basecalling_options": {},
        "output_directories": {"reads": "/private/output"},
        "flow_cell": {"present": True, "flow_cell_id": "PRIVATE-FLOWCELL"},
    }
    monkeypatch.setattr(
        ont_run_control,
        "get_position_protocol_options",
        lambda *_args, **_kwargs: host_preflight,
    )
    option = (await ont_run_control.issue_position_protocol_catalog("X1"))["options"][0]
    intent = await ont_run_control.create_run_intent(
        "X1", {"option_id": option["option_id"], "option_receipt_id": option["option_receipt_id"]}
    )
    host_preflight["basecalling_enabled"] = "false"

    with pytest.raises(ValueError, match="protocol_capability_unavailable"):
        await ont_run_control.validate_armed_intent_start(
            intent["id"], {"confirm_start": True, "intent_generation": intent["observed_generation"]}
        )


@pytest.mark.asyncio
async def test_retained_server_handoff_keeps_paths_internal(monkeypatch, tmp_path: Path) -> None:
    minknow_root = tmp_path / "minknow-output"
    minknow_root.mkdir()
    fastq = minknow_root / "reads.fastq.gz"
    reference = tmp_path / "reference.fasta"
    inputs_root = tmp_path / "inputs"
    inputs_root.mkdir()
    fastq.write_text("@r1\nACGT\n+\n!!!!\n")
    reference.write_text(">plasmid\nACGT\n")
    run_id = await _seed_server_observed_run(
        state="starting",
        output_files={"fastq": [str(fastq)], "pod5": [], "bam": []},
        output_directories={"reads": str(minknow_root)},
    )
    monkeypatch.setattr(ont_run_control, "get_inputs_dir", lambda: inputs_root, raising=False)
    monkeypatch.setattr(
        ont_run_control,
        "request_host_agent",
        lambda *_args, **_kwargs: {"status": "completed", "minknow_run_id": "PRIVATE-MINKNOW-RUN", "output_files": {"fastq": [str(fastq)], "pod5": [], "bam": []}},
    )
    await ont_run_control.reconcile_instrument_run(run_id)

    handoff = await build_plasmid_qc_handoff(run_id, {"reference_fasta": str(reference)})

    snapshot = Path(handoff["params"]["fastq_path"])
    assert snapshot != fastq
    assert snapshot.is_relative_to(inputs_root / "ont_instrument_launch_snapshots")
    assert snapshot.read_bytes() == fastq.read_bytes()
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == handoff["params"]["source_instrument_artifact_sha256"]
    assert snapshot.stat().st_size == handoff["params"]["source_instrument_artifact_bytes"]
    assert os.stat(snapshot).st_mode & 0o222 == 0
    assert handoff["params"]["reference_fasta"] == str(reference)
    assert handoff["params"]["source_instrument_run_id"] == run_id
    assert handoff["params"]["source_instrument_observed_generation"] == 2
    assert handoff["params"]["source_instrument_artifact_manifest_sha256"] != handoff["params"]["source_instrument_artifact_sha256"]


@pytest.mark.asyncio
async def test_handoff_rejects_source_changed_after_terminal_manifest_without_snapshot(monkeypatch, tmp_path: Path) -> None:
    minknow_root = tmp_path / "minknow-output"
    minknow_root.mkdir()
    fastq = minknow_root / "reads.fastq"
    reference = tmp_path / "reference.fasta"
    inputs_root = tmp_path / "inputs"
    inputs_root.mkdir()
    fastq.write_text("@r1\nACGT\n+\n!!!!\n", encoding="utf-8")
    reference.write_text(">plasmid\nACGT\n", encoding="utf-8")
    run_id = await _seed_server_observed_run(
        state="starting",
        output_directories={"reads": str(minknow_root)},
    )
    monkeypatch.setattr(ont_run_control, "get_inputs_dir", lambda: inputs_root, raising=False)
    monkeypatch.setattr(
        ont_run_control,
        "request_host_agent",
        lambda *_args, **_kwargs: {
            "status": "completed",
            "minknow_run_id": "PRIVATE-MINKNOW-RUN",
            "output_files": {"fastq": [str(fastq)], "pod5": [], "bam": []},
        },
    )
    await ont_run_control.reconcile_instrument_run(run_id)
    fastq.write_text("@r1\nTGCA\n+\n!!!!\n", encoding="utf-8")

    with pytest.raises(ValueError, match="digest-mismatched"):
        await build_plasmid_qc_handoff(run_id, {"reference_fasta": str(reference)})

    snapshot_root = inputs_root / "ont_instrument_launch_snapshots"
    assert not snapshot_root.exists() or not any(snapshot_root.rglob("*.fastq"))


def test_raw_start_route_rejects_browser_protocol_payload_without_contacting_host_agent(monkeypatch) -> None:
    app = FastAPI()
    app.include_router(ont_runs.router, prefix="/api/ont")
    monkeypatch.setattr(
        ont_run_control,
        "request_host_agent",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("retired route must not contact host-agent")),
    )

    with TestClient(app) as client:
        response = client.post(
            "/api/ont/positions/MD-105428/start",
            json={"kit": "SQK-LSK114", "protocol": {"caller": "json"}, "confirm_start": True},
        )

    assert response.status_code == 410
    assert "/runs/{id}/start" in response.text


def test_intent_start_schema_rejects_raw_protocol_model_and_path_fields_before_service_call(monkeypatch) -> None:
    app = FastAPI()
    app.include_router(ont_runs.router, prefix="/api/ont")
    monkeypatch.setattr(
        ont_run_control,
        "validate_armed_intent_start",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("schema rejection must precede intent validation")),
    )

    response = TestClient(app).post(
        "/api/ont/runs/ont-run-safe/start",
        json={
            "confirm_start": True,
            "intent_generation": 1,
            "protocol_id": "PRIVATE-PROTOCOL",
            "model_id": "PRIVATE-MODEL",
            "output_directory": "/private/output",
            "flow_cell_id": "PRIVATE-FLOWCELL",
        },
    )

    assert response.status_code == 422
    for secret in ("PRIVATE-PROTOCOL", "PRIVATE-MODEL", "/private/output", "PRIVATE-FLOWCELL"):
        assert secret not in response.text


def test_raw_handoff_descriptor_route_is_retired_without_serializing_paths(monkeypatch) -> None:
    app = FastAPI()
    app.include_router(ont_runs.router, prefix="/api/ont")
    monkeypatch.setattr(
        ont_run_control,
        "build_plasmid_qc_handoff",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("retired handoff route must not build a descriptor")),
    )

    response = TestClient(app).post(
        "/api/ont/runs/ont-run-safe/handoff/plasmid-qc",
        json={"reference_fasta": "/private/reference.fasta", "output_directory": "/private/output"},
    )

    assert response.status_code == 410
    assert "/runs/{id}/handoff/plasmid-qc/submit" in response.text
    assert "/private/reference.fasta" not in response.text
    assert "/private/output" not in response.text


def test_public_terminal_run_projection_survives_unknown_host_status_without_raw_disclosure(monkeypatch) -> None:
    app = FastAPI()
    app.include_router(ont_runs.router, prefix="/api/ont")
    run_id = asyncio.run(
        _seed_server_observed_run(
            state="completed",
            output_files={"fastq": ["/private/output/reads.fastq.gz"], "pod5": [], "bam": []},
        )
    )
    monkeypatch.setattr(
        ont_run_control,
        "request_host_agent",
        lambda *_args, **_kwargs: {"status": "unknown", "history": ["PRIVATE-HISTORY"], "rpc_payload": "PRIVATE-RPC"},
    )

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(f"/api/ont/runs/{run_id}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "completed"
    assert payload["output_summary"] == {"fastq": 1, "pod5": 0, "bam": 0}
    rendered = response.text
    for secret in (
        "PRIVATE-MINKNOW-RUN",
        "PRIVATE-KIT",
        "PRIVATE-PROTOCOL",
        "PRIVATE-FLOWCELL",
        "PRIVATE-HISTORY",
        "PRIVATE-RPC",
        "/private/output/reads.fastq.gz",
        "minknow_payload",
        "output_files",
    ):
        assert secret not in rendered


def test_hardware_check_public_route_is_a_fail_closed_tombstone(monkeypatch) -> None:
    calls: list[tuple[str, str, dict | None]] = []

    def fake_request(method, path, payload=None, *, query=None, timeout=None):
        calls.append((method, path, payload))
        return {
            "hardware_check_id": "hc-run-42",
            "position": "MD-105428",
            "status": "running",
            "fake_or_demo_devices": False,
        }

    monkeypatch.setattr(ont_run_control, "request_host_agent", fake_request)

    app = FastAPI()
    app.include_router(ont_runs.router, prefix="/api/ont")
    client = TestClient(app)

    invalid_bodies = (
        {},
        {"confirm_hardware_check": True},
        {"confirm_start": False},
        {"confirm_start": "true"},
        {"confirm_start": 1},
        {"confirm_start": None},
        {"confirm_start": True, "extra": "forbidden"},
    )
    for body in invalid_bodies:
        rejected = client.post("/api/ont/positions/MD-105428/hardware-check", json=body)
        assert rejected.status_code == 422, body
    assert calls == []

    accepted = client.post("/api/ont/positions/MD-105428/hardware-check", json={"confirm_start": True})
    assert accepted.status_code == 201, accepted.text
    assert accepted.json() == {
        "hardware_check_id": "hc-run-42",
        "position": "MD-105428",
        "status": "running",
        "fake_or_demo_devices": False,
    }
    assert calls == [("POST", "/ont/positions/MD-105428/hardware-check", {"confirm_start": True})]


@pytest.mark.asyncio
async def test_reconcile_observes_active_then_completed_once_and_materializes_terminal_artifact_manifest(
    monkeypatch, tmp_path: Path
) -> None:
    """A bounded host snapshot advances durable state once per semantic observation."""
    fastq = tmp_path / "reads.fastq"
    fastq.write_text("@r1\nACGT\n+\n!!!!\n", encoding="utf-8")
    run_id = await _seed_server_observed_run(
        state="starting", output_directories={"reads": str(tmp_path)}
    )
    snapshots = iter(
        [
            {"status": "active", "minknow_run_id": "PRIVATE-MINKNOW-RUN", "output_files": {"fastq": [], "pod5": [], "bam": []}},
            {"status": "completed", "minknow_run_id": "PRIVATE-MINKNOW-RUN", "output_files": {"fastq": [str(fastq)], "pod5": [], "bam": []}},
        ]
    )
    def observed_or_unreachable(*_args, **_kwargs):
        try:
            return next(snapshots)
        except StopIteration:
            raise RuntimeError("host-agent is unreachable after the terminal observation") from None
    monkeypatch.setattr(ont_run_control, "request_host_agent", observed_or_unreachable)

    active = await ont_run_control.reconcile_instrument_run(run_id)
    completed = await ont_run_control.reconcile_instrument_run(run_id)
    repeat = await ont_run_control.reconcile_instrument_run(run_id)

    assert active["state"] == "running"
    assert completed["state"] == "completed"
    assert completed["handoff_ready"] is True
    assert completed["terminal_artifact_manifest"]["sha256"]
    assert completed["terminal_artifact_manifest"]["artifact_counts"] == {"fastq": 1, "pod5": 0, "bam": 0}
    assert repeat["observed_generation"] == completed["observed_generation"]
    assert [event["event_type"] for event in repeat["events"]] == [
        "status_observed",
        "active_observed",
        "completed_observed",
    ]


@pytest.mark.asyncio
async def test_reconcile_queues_a_pod5_chunk_after_two_identical_running_observations(
    monkeypatch, tmp_path: Path
) -> None:
    pod5 = tmp_path / "chunk.pod5"
    pod5.write_bytes(b"closed-pod5")
    run_id = await _seed_server_observed_run(
        state="starting", output_directories={"reads": str(tmp_path)}
    )
    snapshot = {
        "status": "active",
        "minknow_run_id": "PRIVATE-MINKNOW-RUN",
        "acquisition_id": "PRIVATE-ACQUISITION",
        "output_files": {"fastq": [], "pod5": [str(pod5)], "bam": []},
    }
    calls: list[dict] = []

    async def fake_register(_session, **kwargs):
        calls.append(kwargs)
        return []

    monkeypatch.setattr(ont_run_control, "request_host_agent", lambda *_args, **_kwargs: snapshot)
    monkeypatch.setattr(ont_run_control, "register_live_pod5_chunks", fake_register)

    first = await ont_run_control.reconcile_instrument_run(run_id)
    second = await ont_run_control.reconcile_instrument_run(run_id)

    assert first["state"] == "running"
    assert second["observed_generation"] == first["observed_generation"]
    assert len(calls) == 1
    assert calls[0]["stable_paths"] == [pod5]
    assert calls[0]["identity_snapshot"][str(pod5)]["bytes"] == len(b"closed-pod5")


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["completed", "failed", "stopped"])
async def test_reconcile_records_terminal_state_without_fabricating_empty_artifact_evidence(monkeypatch, state: str) -> None:
    run_id = await _seed_server_observed_run(state="running")
    monkeypatch.setattr(
        ont_run_control,
        "request_host_agent",
        lambda *_args, **_kwargs: {"status": state, "minknow_run_id": "PRIVATE-MINKNOW-RUN", "output_files": {"fastq": [], "pod5": [], "bam": []}},
    )

    observed = await ont_run_control.reconcile_instrument_run(run_id)

    assert observed["state"] == state
    assert observed["events"][-1]["event_type"] == f"{state}_observed"
    assert observed["terminal_artifact_manifest"] is None
    assert observed["handoff_ready"] is False


@pytest.mark.asyncio
async def test_reconcile_preserves_terminal_projection_when_host_is_unavailable(monkeypatch) -> None:
    run_id = await _seed_server_observed_run(state="completed")
    monkeypatch.setattr(
        ont_run_control,
        "request_host_agent",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("host unavailable")),
    )

    reconciled = await ont_run_control.reconcile_instrument_run(run_id)

    assert reconciled["state"] == "completed"
    assert reconciled["observed_generation"] == 1
    assert [event["event_type"] for event in reconciled["events"]] == ["status_observed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("false_terminal", ["completed", "failed", "stopped"])
async def test_reconcile_corrects_unmanifested_false_terminal_with_valid_running_observation(
    monkeypatch, false_terminal: str
) -> None:
    run_id = await _seed_server_observed_run(state=false_terminal)
    monkeypatch.setattr(
        ont_run_control,
        "request_host_agent",
        lambda *_args, **_kwargs: {
            "status": "running",
            "minknow_run_id": "PRIVATE-MINKNOW-RUN",
            "output_files": {"fastq": [], "pod5": [], "bam": []},
        },
    )

    reconciled = await ont_run_control.reconcile_instrument_run(run_id)

    assert reconciled["state"] == "running"
    assert reconciled["observed_generation"] == 2
    assert [event["event_type"] for event in reconciled["events"]] == [
        "status_observed",
        "terminal_state_corrected",
    ]


@pytest.mark.asyncio
async def test_reconcile_does_not_supersede_hash_bound_terminal_manifest(monkeypatch, tmp_path: Path) -> None:
    fastq = tmp_path / "manifest.fastq"
    fastq.write_text("@r1\nACGT\n+\n!!!!\n", encoding="utf-8")
    run_id = await _seed_server_observed_run(
        state="running", output_directories={"reads": str(tmp_path)}
    )
    snapshots = iter(
        [
            {
                "status": "completed",
                "minknow_run_id": "PRIVATE-MINKNOW-RUN",
                "output_files": {"fastq": [str(fastq)], "pod5": [], "bam": []},
            },
            {
                "status": "running",
                "minknow_run_id": "PRIVATE-MINKNOW-RUN",
                "output_files": {"fastq": [], "pod5": [], "bam": []},
            },
        ]
    )
    monkeypatch.setattr(ont_run_control, "request_host_agent", lambda *_args, **_kwargs: next(snapshots))

    completed = await ont_run_control.reconcile_instrument_run(run_id)
    repeated = await ont_run_control.reconcile_instrument_run(run_id)

    assert completed["state"] == "completed"
    assert completed["terminal_artifact_manifest"]["sha256"]
    assert repeated["state"] == "completed"
    assert repeated["observed_generation"] == completed["observed_generation"]


def test_terminal_manifest_validation_rejects_digest_consistent_noncanonical_bindings() -> None:
    """A matching digest alone cannot make an empty or cross-run manifest authoritative."""
    manifest = {
        "schema": "bms.ont.instrument-terminal-artifacts.v1",
        "schema_version": 1,
        "run_id": "ont-run-bound",
        "minknow_run_id_sha256": ont_run_control.hashlib.sha256(b"MNK-bound").hexdigest(),
        "terminal_state": "completed",
        "observed_generation": 7,
        "artifacts": [
            {"kind": "fastq", "path": "/trusted/reads.fastq", "bytes": 12, "sha256": "a" * 64},
            {"kind": "pod5", "path": "/trusted/reads.pod5", "bytes": 24, "sha256": "c" * 64},
        ],
    }
    record = OntInstrumentRun(
        id="ont-run-bound",
        position_id="X1",
        minknow_run_id="MNK-bound",
        state="completed",
        observed_at=ont_run_control._utc_now(),
        observed_generation=7,
        output_directories={},
        output_files={},
        terminal_artifact_manifest=manifest,
        terminal_artifact_manifest_sha256=ont_run_control._canonical_digest(manifest),
    )
    assert ont_run_control._valid_terminal_manifest(record) is not None

    mutations = {
        "empty_artifacts": lambda value: value.update(artifacts=[]),
        "wrong_schema": lambda value: value.update(schema="bms.ont.instrument-terminal-artifacts.v2"),
        "wrong_schema_version": lambda value: value.update(schema_version=2),
        "wrong_run": lambda value: value.update(run_id="another-run"),
        "wrong_terminal_state": lambda value: value.update(terminal_state="failed"),
        "wrong_observation_generation": lambda value: value.update(observed_generation=8),
        "wrong_minknow_binding": lambda value: value.update(minknow_run_id_sha256="b" * 64),
        "unordered_artifacts": lambda value: value.update(artifacts=list(reversed(value["artifacts"]))),
    }
    for label, mutate in mutations.items():
        candidate = copy.deepcopy(manifest)
        mutate(candidate)
        record.terminal_artifact_manifest = candidate
        record.terminal_artifact_manifest_sha256 = ont_run_control._canonical_digest(candidate)
        assert ont_run_control._valid_terminal_manifest(record) is None, label


@pytest.mark.asyncio
async def test_reserved_handoff_attack_does_not_burn_a_durable_server_issued_molbio_receipt(monkeypatch, tmp_path: Path) -> None:
    """Route validation must reject browser provenance before receipt consumption or job creation."""
    from database import Job, MolBioNgsReceipt
    from schemas import JobResponse, JobStatus
    from services import molbio_ngs_receipts

    monkeypatch.setattr(molbio_ngs_receipts, "get_inputs_dir", lambda: tmp_path / "inputs")
    revision = SimpleNamespace(
        id="revision-safe",
        content_sha256=molbio_ngs_receipts.sha256_text("ACGT"),
        snapshot={"sequence": "ACGT", "sequence_type": "dna"},
    )

    async with ont_run_control.async_session() as session:
        receipt = await molbio_ngs_receipts.issue_molbio_ngs_receipt(session, sequence_id="sequence-safe", revision=revision)
        receipt_id = receipt.id
        await session.commit()

    async def durable_session_override():
        async with ont_run_control.async_session() as session:
            yield session

    created_jobs: list[str] = []

    async def fake_handoff(_run_id: str, payload: dict) -> dict:
        assert payload["reference_fasta"].endswith("expected_reference.fasta")
        return {"params": {
            "fastq_path": "/trusted/reads.fastq",
            "reference_fasta": payload["reference_fasta"],
            "source_instrument_observed_generation": 3,
        }}

    async def fake_attach_instrument_run(_domain_session, _core_session, **kwargs):
        assert kwargs["global_domain_experiment_id"] == "domain-safe"
        assert kwargs["state_revision_id"] == "state-safe"
        assert kwargs["run_id"] == "ont-run-safe"
        assert kwargs["observed_generation"] == 3
        return SimpleNamespace(
            receipt_id="ont-receipt-safe",
            content_digest="e" * 64,
        )

    def fake_job_create(*_args, **_kwargs):
        return SimpleNamespace(params={})

    async def fake_create_pipeline_job(_job, _background_tasks, session, *_args, **_kwargs) -> JobResponse:
        created_jobs.append("job-after-rejected-attack")
        session.add(Job(
            id=created_jobs[-1], name="ONT plasmid QC", status="queued",
            model_id="nanopore", mode="plasmid_qc", params={},
            output_dir="/tmp/job-after-rejected-attack",
        ))
        await session.flush()
        return JobResponse(
            id=created_jobs[-1],
            name="ONT plasmid QC",
            status=JobStatus.QUEUED,
            model_id="nanopore",
            mode="plasmid_qc",
            params={},
            created_at=ont_run_control._utc_now(),
            output_dir="/tmp/job-after-rejected-attack",
            design_count=0,
        )

    monkeypatch.setattr(ont_runs.ont_run_control, "build_plasmid_qc_handoff", fake_handoff)
    monkeypatch.setattr(ont_runs, "attach_instrument_run_evidence", fake_attach_instrument_run)
    monkeypatch.setattr(ont_runs, "_job_create_for_ont_submit", fake_job_create)
    monkeypatch.setattr(ont_runs, "_create_pipeline_job", fake_create_pipeline_job)
    app = FastAPI()
    app.include_router(ont_runs.router, prefix="/api/ont")
    app.dependency_overrides[ont_runs.get_session] = durable_session_override
    app.dependency_overrides[ont_runs.get_molbio_ngs_session] = durable_session_override

    with TestClient(app) as client:
        attack = client.post(
            "/api/ont/runs/ont-run-safe/handoff/plasmid-qc/submit",
            json={
                "molbio_ngs_receipt_id": receipt_id,
                "global_domain_experiment_id": "domain-safe",
                "molbio_ngs_state_revision_id": "state-safe",
                "params": {"output_dir": "/browser/chosen/output"},
            },
        )
        assert attack.status_code == 422
        assert created_jobs == []
        assert "/browser/chosen/output" not in attack.text

        async with ont_run_control.async_session() as session:
            persisted = await session.get(MolBioNgsReceipt, receipt_id)
            assert persisted is not None
            assert persisted.consumed_at is None
            assert persisted.consumed_job_id is None

        usable_after_attack = client.post(
            "/api/ont/runs/ont-run-safe/handoff/plasmid-qc/submit",
            json={
                "molbio_ngs_receipt_id": receipt_id,
                "global_domain_experiment_id": "domain-safe",
                "molbio_ngs_state_revision_id": "state-safe",
                "params": {"igv_report_max_sites": 7},
            },
        )

    assert usable_after_attack.status_code == 201, usable_after_attack.text
    assert created_jobs == ["job-after-rejected-attack"]
    async with ont_run_control.async_session() as session:
        persisted = await session.get(MolBioNgsReceipt, receipt_id)
        assert persisted is not None
        assert persisted.consumed_at is not None
        assert persisted.consumed_job_id == "job-after-rejected-attack"


@pytest.mark.asyncio
@pytest.mark.parametrize("host_payload", [
    {"status": "PRIVATE-UNKNOWN-STATUS", "output_files": {"fastq": ["/private/malformed.fastq"], "pod5": [], "bam": []}},
    {"status": "unknown", "error": "PRIVATE-HOST-ERROR /private/output", "output_files": {"fastq": ["/private/unknown.fastq"], "pod5": [], "bam": []}},
])
async def test_terminal_reconcile_malformed_or_unknown_host_status_returns_safe_durable_projection_without_mutation(
    monkeypatch, tmp_path: Path, host_payload: dict
) -> None:
    fastq = tmp_path / "reads.fastq"
    fastq.write_text("@r1\nACGT\n+\n!!!!\n", encoding="utf-8")
    run_id = await _seed_server_observed_run(state="starting")
    monkeypatch.setattr(
        ont_run_control,
        "request_host_agent",
        lambda *_args, **_kwargs: {"status": "completed", "minknow_run_id": "PRIVATE-MINKNOW-RUN", "output_files": {"fastq": [str(fastq)], "pod5": [], "bam": []}},
    )
    terminal = await ont_run_control.reconcile_instrument_run(run_id)
    monkeypatch.setattr(ont_run_control, "request_host_agent", lambda *_args, **_kwargs: host_payload)

    safe = await ont_run_control.reconcile_instrument_run(run_id)

    assert safe["state"] == "completed"
    assert safe["observed_generation"] == terminal["observed_generation"]
    assert safe["terminal_artifact_manifest"] == terminal["terminal_artifact_manifest"]
    rendered = str(safe)
    for secret in ("PRIVATE-UNKNOWN-STATUS", "PRIVATE-HOST-ERROR", "/private/malformed.fastq", "/private/unknown.fastq", "/private/output"):
        assert secret not in rendered


@pytest.mark.asyncio
async def test_handoff_ready_ignores_prehashed_output_files_without_an_immutable_manifest(tmp_path: Path) -> None:
    fastq = tmp_path / "unverified.fastq"
    fastq.write_text("@r1\nACGT\n+\n!!!!\n", encoding="utf-8")
    run_id = await _seed_server_observed_run(
        state="completed", output_files={"fastq": [str(fastq)], "pod5": [], "bam": []}
    )

    projection = await ont_run_control.get_instrument_run(run_id)

    assert projection is not None
    assert projection["terminal_artifact_manifest"] is None
    assert projection["handoff_ready"] is False



def _ready_host_preflight(**overrides):
    payload = {
        "position": "X1",
        "device_type": "mk1d",
        "can_start": True,
        "blockers": [],
        "protocol_id": "sequencing/sequencing_MIN114_DNA_e8_2_400K:FLO-MIN114:SQK-LSK114",
        "kit": "SQK-LSK114",
        "available_kits": ["SQK-LSK114", "SQK-RBK114-24"],
        "basecalling_enabled": True,
        "basecalling_options": {"simplex_models": ["dna_r10.4.1_e8.2_400bps_hac@v5.0.0"], "min_qscore": 9},
        "output_directories": {"output": "/var/lib/minknow/data"},
        "flow_cell": {"present": True, "flow_cell_id": "FC-001", "product_code": "FLO-MIN114"},
        "running": False,
    }
    payload.update(overrides)
    return payload


async def _armed_intent(monkeypatch, *, run_hours: float = 2.0):
    monkeypatch.setattr(ont_run_control, "get_position_protocol_options", lambda _position, _kit=None: _ready_host_preflight())
    catalog = await ont_run_control.issue_position_protocol_catalog("X1", kit="SQK-LSK114", run_hours=run_hours)
    option = catalog["options"][0]
    return catalog, await ont_run_control.create_run_intent("X1", {
        "option_id": option["option_id"], "option_receipt_id": option["option_receipt_id"],
        "sample_id": "plasmid-A12", "experiment_group": "domain-1",
    })


@pytest.mark.asyncio
async def test_catalog_exposes_kits_and_run_length_but_not_protocol_internals(monkeypatch) -> None:
    catalog, _intent = await _armed_intent(monkeypatch, run_hours=6)

    assert catalog["kit"] == "SQK-LSK114"
    assert catalog["available_kits"] == ["SQK-LSK114", "SQK-RBK114-24"]
    assert catalog["run_hours"] == 6
    assert catalog["options"][0]["protocol_label"] == "SQK-LSK114 sequencing · 6 h"
    rendered = repr(catalog)
    assert "sequencing_MIN114" not in rendered and "400bps_hac" not in rendered
    with pytest.raises(ValueError, match="kit"):
        await ont_run_control.issue_position_protocol_catalog("X1", kit="bad kit; rm -rf /")


@pytest.mark.asyncio
async def test_start_sends_sealed_protocol_to_minknow_and_tracks_the_run(monkeypatch) -> None:
    _catalog, intent = await _armed_intent(monkeypatch)
    calls = []

    def host(method, path, payload=None, *, query=None, timeout=None):
        calls.append((method, path, payload))
        if path == "/ont/positions/X1/protocol-runs":
            return {"minknow_run_id": "7f3c1a2b-0000-4000-8000-000000000001", "position": "X1"}
        if path.startswith("/ont/runs/"):
            return {"status": "running", "minknow_run_id": "7f3c1a2b-0000-4000-8000-000000000001",
                    "output_files": {"fastq": [], "pod5": [], "bam": []}}
        raise AssertionError(path)

    monkeypatch.setattr(ont_run_control, "request_host_agent", host)

    started = await ont_run_control.validate_armed_intent_start(
        intent["id"], {"confirm_start": True, "intent_generation": intent["observed_generation"]},
    )

    start_call = next(call for call in calls if call[1] == "/ont/positions/X1/protocol-runs")
    assert start_call[0] == "POST"
    assert start_call[2] == {
        "confirm_start": True,
        "start_request_id": intent["id"],
        "protocol_id": "sequencing/sequencing_MIN114_DNA_e8_2_400K:FLO-MIN114:SQK-LSK114",
        "basecalling_enabled": True,
        "simplex_model": "dna_r10.4.1_e8.2_400bps_hac@v5.0.0",
        "min_qscore": 9,
        "run_hours": 2.0,
        "sample_id": "plasmid-A12",
        "experiment_group": "domain-1",
    }
    assert started["state"] == "running"
    events = [event["event_type"] for event in started["events"]]
    assert events[:4] == ["preflight_armed", "preflight_revalidated", "start_requested", "start_accepted"]
    async with ont_run_control.async_session() as session:
        record = await session.get(OntInstrumentRun, intent["id"])
        assert record.minknow_run_id == "7f3c1a2b-0000-4000-8000-000000000001"


@pytest.mark.asyncio
async def test_start_rejected_by_minknow_marks_run_failed(monkeypatch) -> None:
    from services.host_agent_client import HostAgentRequestError

    _catalog, intent = await _armed_intent(monkeypatch)

    def host(method, path, payload=None, *, query=None, timeout=None):
        raise HostAgentRequestError(status_code=409, detail={"detail": "A protocol is already running on this position"}, url=path)

    monkeypatch.setattr(ont_run_control, "request_host_agent", host)

    with pytest.raises(ValueError, match="already running"):
        await ont_run_control.validate_armed_intent_start(
            intent["id"], {"confirm_start": True, "intent_generation": intent["observed_generation"]},
        )
    persisted = await ont_run_control.get_instrument_run(intent["id"])
    assert persisted["state"] == "failed"
    assert persisted["events"][-1]["event_type"] == "start_failed"


@pytest.mark.asyncio
async def test_start_with_lost_host_contact_is_unknown_not_retried(monkeypatch) -> None:
    _catalog, intent = await _armed_intent(monkeypatch)
    monkeypatch.setattr(ont_run_control, "request_host_agent",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("connection reset")))

    with pytest.raises(RuntimeError, match="Lost contact"):
        await ont_run_control.validate_armed_intent_start(
            intent["id"], {"confirm_start": True, "intent_generation": intent["observed_generation"]},
        )
    persisted = await ont_run_control.get_instrument_run(intent["id"])
    assert persisted["state"] == "unknown"
    with pytest.raises(ValueError, match="not an armed"):
        await ont_run_control.validate_armed_intent_start(
            intent["id"], {"confirm_start": True, "intent_generation": persisted["observed_generation"]},
        )


@pytest.mark.asyncio
async def test_stop_sends_stop_and_user_stopped_run_keeps_its_reads(monkeypatch, tmp_path: Path) -> None:
    fastq = tmp_path / "reads.fastq.gz"
    fastq.write_bytes(b"@r1\nACGT\n+\n!!!!\n")
    run_id = await _seed_server_observed_run(state="running", output_directories={"output": str(tmp_path)})
    status = {"value": "running"}
    calls = []

    def host(method, path, payload=None, *, query=None, timeout=None):
        calls.append((method, path, payload))
        if path.endswith("/stop"):
            status["value"] = "stopped"
            return {"accepted": True}
        return {"status": status["value"], "minknow_run_id": "PRIVATE-MINKNOW-RUN",
                "output_files": {"fastq": [str(fastq)], "pod5": [], "bam": []}}

    monkeypatch.setattr(ont_run_control, "request_host_agent", host)

    stopped = await ont_run_control.stop_instrument_run(run_id, confirm_stop=True)

    assert ("POST", "/ont/runs/PRIVATE-MINKNOW-RUN/stop", {"confirm_stop": True}) in calls
    assert stopped["state"] == "stopped"
    assert stopped["handoff_ready"] is True
    assert stopped["terminal_artifact_manifest"] is not None
    with pytest.raises(ValueError, match="only an active"):
        await ont_run_control.stop_instrument_run(run_id, confirm_stop=True)


@pytest.mark.asyncio
async def test_monitor_polls_every_active_minknow_run(monkeypatch) -> None:
    await _seed_server_observed_run(state="running")
    seen = []

    async def fake_reconcile(run_id):
        seen.append(run_id)
        return {}

    monkeypatch.setattr(ont_run_control, "reconcile_instrument_run", fake_reconcile)

    assert await ont_run_control.reconcile_active_runs_once() == 1
    assert seen == ["ont-run-server-observed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["accepted", "unknown", "rejected", "wrong_position"])
@pytest.mark.parametrize("poll_owner", ["monitor", "raw_worker"])
async def test_lost_start_reply_is_polled_and_only_matching_receipt_can_recover(monkeypatch, outcome, poll_owner) -> None:
    _catalog, intent = await _armed_intent(monkeypatch)
    monkeypatch.setattr(ont_run_control, "request_host_agent",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("lost reply")))
    with pytest.raises(RuntimeError, match="Lost contact"):
        await ont_run_control.validate_armed_intent_start(
            intent["id"], {"confirm_start": True, "intent_generation": intent["observed_generation"]})
    calls = []
    def recover(method, path, payload=None, **kwargs):
        calls.append((method, path))
        assert method == "GET", "recovery must never send another start"
        if "/start-requests/" in path:
            return {"position": "X2" if outcome == "wrong_position" else "X1",
                    "start_request_id": intent["id"],
                    "start_outcome": "accepted" if outcome == "wrong_position" else outcome,
                    "minknow_run_id": "recovered-minknow-run" if outcome in {"accepted", "wrong_position"} else None}
        assert path == "/ont/runs/recovered-minknow-run"
        return {"status": "running", "minknow_run_id": "recovered-minknow-run", "output_files": {}}
    monkeypatch.setattr(ont_run_control, "request_host_agent", recover)
    if poll_owner == "raw_worker":
        from services.ont_raw_signal_worker import OntRawSignalWorker
        poll = OntRawSignalWorker(ont_run_control.async_session)._reconcile_live_runs_once
    else:
        poll = ont_run_control.reconcile_active_runs_once
    assert await poll() == 1
    persisted = await ont_run_control.get_instrument_run(intent["id"])
    expected = {"accepted": "running", "rejected": "failed"}.get(outcome, "unknown")
    assert persisted["state"] == expected
    summary = (await ont_run_control.list_instrument_runs())[0]
    assert summary["can_stop"] is (outcome == "accepted")
    assert calls[0] == ("GET", f"/ont/positions/X1/start-requests/{intent['id']}")


@pytest.mark.asyncio
async def test_host_502_does_not_falsely_mark_ambiguous_acquisition_failed(monkeypatch) -> None:
    _catalog, intent = await _armed_intent(monkeypatch)
    def ambiguous(*a, **kw):
        raise ont_run_control.HostAgentRequestError(status_code=502, detail={"start_outcome": "unknown"}, url="host")
    monkeypatch.setattr(ont_run_control, "request_host_agent", ambiguous)
    with pytest.raises(RuntimeError, match="Lost contact"):
        await ont_run_control.validate_armed_intent_start(
            intent["id"], {"confirm_start": True, "intent_generation": intent["observed_generation"]})
    assert (await ont_run_control.get_instrument_run(intent["id"]))["state"] == "unknown"


def test_run_list_filters_exact_project_before_limit_and_pages_with_offset() -> None:
    from datetime import datetime, timedelta

    base = datetime(2026, 1, 1)

    async def seed() -> None:
        async with ont_run_control.async_session() as session:
            # Three older runs for project-a, then five newer runs for project-b.
            for index in range(8):
                group = "project-a" if index < 3 else "project-b"
                session.add(
                    OntInstrumentRun(
                        id=f"ont-run-page-{index}",
                        position_id="X1",
                        state="completed",
                        observed_at=base + timedelta(minutes=index),
                        observed_generation=1,
                        experiment_group=group,
                        output_directories={},
                        output_files={},
                        created_at=base + timedelta(minutes=index),
                    )
                )
            await session.commit()

    asyncio.run(seed())
    app = FastAPI()
    app.include_router(ont_runs.router, prefix="/api/ont")
    with TestClient(app) as client:
        unfiltered = client.get("/api/ont/runs", params={"limit": 3})
        project_a = client.get("/api/ont/runs", params={"limit": 3, "experiment_group": "project-a"})
        first_page = client.get("/api/ont/runs", params={"limit": 2, "experiment_group": "project-a"})
        second_page = client.get(
            "/api/ont/runs", params={"limit": 2, "offset": 2, "experiment_group": "project-a"},
        )
        prefix_only = client.get("/api/ont/runs", params={"experiment_group": "project"})
        negative_offset = client.get("/api/ont/runs", params={"offset": -1})

    assert unfiltered.status_code == 200
    # Existing callers keep the global newest-first behaviour.
    assert [run["run_id"] for run in unfiltered.json()] == ["ont-run-page-7", "ont-run-page-6", "ont-run-page-5"]
    assert [run["run_id"] for run in project_a.json()] == ["ont-run-page-2", "ont-run-page-1", "ont-run-page-0"]
    assert [run["run_id"] for run in first_page.json()] == ["ont-run-page-2", "ont-run-page-1"]
    assert [run["run_id"] for run in second_page.json()] == ["ont-run-page-0"]
    assert prefix_only.json() == []
    assert negative_offset.status_code == 422


_KIT_MODELS = [
    {"name": "dna_r10.4.1_e8.2_400bps_fast@v5.2.0", "variant": "fast", "min_qscore": 8.0, "modified_models": []},
    {"name": "dna_r10.4.1_e8.2_400bps_hac@v5.0.0", "variant": "hac", "min_qscore": 9, "modified_models": [
        {"name": "dna_r10.4.1_e8.2_400bps_hac@v5.0.0_6mA@v1", "variant": "6mA", "canonical_base": "A", "context": "A"}]},
    {"name": "dna_r10.4.1_e8.2_400bps_sup@v5.2.0", "variant": "sup", "min_qscore": 10.0, "modified_models": [
        {"name": "dna_r10.4.1_e8.2_400bps_sup@v5.2.0_6mA@v1", "variant": "6mA", "canonical_base": "A", "context": "A"},
        {"name": "dna_r10.4.1_e8.2_400bps_sup@v5.2.0_5mCG_5hmCG@v2", "variant": "5mCG_5hmCG", "canonical_base": "C", "context": "CG"},
        {"name": "dna_r10.4.1_e8.2_400bps_sup@v5.2.0_5mC_5hmC@v2", "variant": "5mC_5hmC", "canonical_base": "C", "context": "C"}]},
]


async def _kit_catalog(monkeypatch):
    preflight = _ready_host_preflight(
        kit="SQK-RBK114-24",
        basecalling_options={"simplex_models": ["dna_r10.4.1_e8.2_400bps_hac@v5.0.0"], "min_qscore": 9, "models": _KIT_MODELS})
    monkeypatch.setattr(ont_run_control, "get_position_protocol_options", lambda _position, _kit=None: preflight)
    return await ont_run_control.issue_position_protocol_catalog("X1", kit="SQK-RBK114-24")


@pytest.mark.asyncio
async def test_catalog_offers_accuracy_and_modifications_without_model_names(monkeypatch) -> None:
    catalog = await _kit_catalog(monkeypatch)

    choices = catalog["options"][0]["basecalling_choices"]
    assert [(choice["quality"], choice["default"], choice["default_min_qscore"]) for choice in choices] == [
        ("fast", False, 8.0), ("hac", True, 9), ("sup", False, 10.0)]
    assert choices[0]["modified_bases"] == []
    assert [item["id"] for item in choices[2]["modified_bases"]] == ["6mA", "5mCG_5hmCG", "5mC_5hmC"]
    assert choices[2]["modified_bases"][1] == {"id": "5mCG_5hmCG", "canonical_base": "C", "context": "CG"}
    assert "400bps" not in repr(catalog) and "@v" not in repr(catalog)


@pytest.mark.asyncio
async def test_chosen_accuracy_modifications_and_qscore_reach_the_minknow_start(monkeypatch) -> None:
    catalog = await _kit_catalog(monkeypatch)
    option = catalog["options"][0]
    intent = await ont_run_control.create_run_intent("X1", {
        "option_id": option["option_id"], "option_receipt_id": option["option_receipt_id"],
        "experiment_group": "domain-1",
        "barcode_samples": [{"barcode": "barcode01", "alias": "plasmid_A"}],
        "basecalling": {"quality": "sup", "modified_bases": ["6mA", "5mCG_5hmCG"], "min_qscore": 12},
    })
    calls = []

    def host(method, path, payload=None, *, query=None, timeout=None):
        calls.append((method, path, payload))
        if path == "/ont/positions/X1/protocol-runs":
            return {"minknow_run_id": "7f3c1a2b-0000-4000-8000-000000000002", "position": "X1"}
        if path.startswith("/ont/runs/"):
            return {"status": "running", "minknow_run_id": "7f3c1a2b-0000-4000-8000-000000000002",
                    "output_files": {"fastq": [], "pod5": [], "bam": []}}
        raise AssertionError(path)

    monkeypatch.setattr(ont_run_control, "request_host_agent", host)
    await ont_run_control.validate_armed_intent_start(
        intent["id"], {"confirm_start": True, "intent_generation": intent["observed_generation"]})

    sent = next(call for call in calls if call[1] == "/ont/positions/X1/protocol-runs")[2]
    assert sent["simplex_model"] == "dna_r10.4.1_e8.2_400bps_sup@v5.2.0"
    assert sent["modified_models"] == ["dna_r10.4.1_e8.2_400bps_sup@v5.2.0_6mA@v1",
                                       "dna_r10.4.1_e8.2_400bps_sup@v5.2.0_5mCG_5hmCG@v2"]
    assert sent["min_qscore"] == 12
    assert sent["barcoding_kits"] == ["SQK-RBK114-24"]
    assert sent["barcode_samples"] == [{"barcode": "barcode01", "alias": "plasmid_A"}]


@pytest.mark.asyncio
async def test_accuracy_alone_uses_that_models_own_qscore_and_no_modifications(monkeypatch) -> None:
    catalog = await _kit_catalog(monkeypatch)
    option = catalog["options"][0]
    intent = await ont_run_control.create_run_intent("X1", {
        "option_id": option["option_id"], "option_receipt_id": option["option_receipt_id"],
        "basecalling": {"quality": "sup"}})
    sent = {}

    def host(method, path, payload=None, *, query=None, timeout=None):
        if path == "/ont/positions/X1/protocol-runs":
            sent.update(payload)
            return {"minknow_run_id": "7f3c1a2b-0000-4000-8000-000000000003", "position": "X1"}
        return {"status": "running", "minknow_run_id": "7f3c1a2b-0000-4000-8000-000000000003",
                "output_files": {"fastq": [], "pod5": [], "bam": []}}

    monkeypatch.setattr(ont_run_control, "request_host_agent", host)
    await ont_run_control.validate_armed_intent_start(
        intent["id"], {"confirm_start": True, "intent_generation": intent["observed_generation"]})

    assert sent["simplex_model"] == "dna_r10.4.1_e8.2_400bps_sup@v5.2.0" and sent["min_qscore"] == 10.0
    assert "modified_models" not in sent


@pytest.mark.asyncio
@pytest.mark.parametrize("choice, message", [
    ({"quality": "fast", "modified_bases": ["6mA"]}, "no 6mA modification model for FAST"),
    ({"quality": "sup", "modified_bases": ["5mCG_5hmCG", "5mC_5hmC"]}, "one modification model per base"),
    ({"quality": "ultra"}, "no basecalling model of that accuracy"),
    ({"quality": "sup", "min_qscore": 31}, "min_qscore"),
    ({"quality": "sup", "simplex_model": "anything"}, "basecalling accepts"),
])
async def test_a_basecalling_choice_minknow_does_not_offer_is_refused_before_arming(monkeypatch, choice, message) -> None:
    catalog = await _kit_catalog(monkeypatch)
    option = catalog["options"][0]
    with pytest.raises(ValueError, match=message):
        await ont_run_control.create_run_intent("X1", {
            "option_id": option["option_id"], "option_receipt_id": option["option_receipt_id"], "basecalling": choice})
    # A refused choice leaves the option unused, so the same receipt still arms a run.
    intent = await ont_run_control.create_run_intent("X1", {
        "option_id": option["option_id"], "option_receipt_id": option["option_receipt_id"]})
    assert intent["state"] == "armed"


def test_run_intent_route_accepts_a_basecalling_choice_and_refuses_model_names(monkeypatch) -> None:
    app = FastAPI()
    app.include_router(ont_runs.router, prefix="/api/ont")
    client = TestClient(app)
    seen = []

    async def create(position, payload):
        seen.append(payload)
        return {"id": "ont-run-x"}

    monkeypatch.setattr(ont_run_control, "create_run_intent", create)
    body = {"option_id": "ont-option-a", "option_receipt_id": "ont-preflight-a"}
    ok = client.post("/api/ont/positions/X1/run-intents",
                     json={**body, "basecalling": {"quality": "sup", "modified_bases": ["6mA"], "min_qscore": 12}})
    assert ok.status_code == 200, ok.text
    assert seen[0]["basecalling"] == {"quality": "sup", "modified_bases": ["6mA"], "min_qscore": 12}
    for bad in ({"simplex_model": "dna_r10.4.1_e8.2_400bps_sup@v5.2.0"}, {"quality": "sup", "min_qscore": 40},
                {"quality": "../x"}, {"modified_bases": ["6mA; rm"]}):
        assert client.post("/api/ont/positions/X1/run-intents", json={**body, "basecalling": bad}).status_code == 422
    assert len(seen) == 1


async def _running_barcoded_run(monkeypatch, live):
    catalog = await _kit_catalog(monkeypatch)
    option = catalog["options"][0]
    intent = await ont_run_control.create_run_intent("X1", {
        "option_id": option["option_id"], "option_receipt_id": option["option_receipt_id"],
        "barcode_samples": [{"barcode": "barcode01", "alias": "plasmid_A"}]})
    calls = []

    def host(method, path, payload=None, *, query=None, timeout=None):
        calls.append((method, path))
        if path == "/ont/positions/X1/protocol-runs":
            return {"minknow_run_id": "7f3c1a2b-0000-4000-8000-000000000009", "position": "X1"}
        if path.endswith("/live"):
            if isinstance(live, Exception):
                raise live
            return live
        return {"status": "running", "minknow_run_id": "7f3c1a2b-0000-4000-8000-000000000009",
                "output_files": {"fastq": [], "pod5": [], "bam": []}}

    monkeypatch.setattr(ont_run_control, "request_host_agent", host)
    await ont_run_control.validate_armed_intent_start(
        intent["id"], {"confirm_start": True, "intent_generation": intent["observed_generation"]})
    return intent["id"], calls


_LIVE_COUNTS = {"read_count": 1000, "basecalled_pass_read_count": 700, "basecalled_fail_read_count": 100,
                "basecalled_pass_bases": 3_500_000, "basecalled_fail_bases": 400_000, "estimated_selected_bases": 5_000_000}


@pytest.mark.asyncio
async def test_live_run_numbers_come_from_minknow_with_the_run_sample_names(monkeypatch) -> None:
    barcode = {**_LIVE_COUNTS, "read_count": 600, "basecalled_pass_read_count": 500}
    run_id, calls = await _running_barcoded_run(monkeypatch, {
        "available": True, "totals": _LIVE_COUNTS,
        "latest_acquisition": {"basecalling_enabled": True, "fraction_basecalled": 0.8, "channel_count": 512,
                               "acquisition_id": "acq-seq", "started_at": 200, "ended_at": None},
        "barcodes": [{"barcode": "barcode01", "alias": "barcode01", **barcode},
                     {"barcode": "barcode02", "alias": "barcode02", **barcode},
                     {"barcode": "unclassified", "alias": None, **barcode}],
        "channels": {"sequencing_fraction": 0.6, "open_pore_fraction": 0.2, "other_fraction": 0.2},
    })
    before = await ont_run_control.get_instrument_run(run_id)

    live = await ont_run_control.get_instrument_run_live(run_id)

    assert calls[-1] == ("GET", "/ont/runs/7f3c1a2b-0000-4000-8000-000000000009/live")
    assert live["available"] is True and live["run_id"] == run_id and live["totals"] == _LIVE_COUNTS
    assert live["basecalling_enabled"] is True and live["fraction_basecalled"] == 0.8
    assert [(item["barcode"], item["alias"], item["basecalled_pass_read_count"]) for item in live["barcodes"]] == [
        ("barcode01", "plasmid_A", 500), ("barcode02", None, 500), ("unclassified", None, 500)]
    assert live["channels"]["sequencing_fraction"] == 0.6
    assert "acq-seq" not in repr(live) and "7f3c1a2b" not in repr(live)
    # Monitoring only reads: the run record gains no event and keeps its state.
    after = await ont_run_control.get_instrument_run(run_id)
    assert after["observed_generation"] == before["observed_generation"] and len(after["events"]) == len(before["events"])


@pytest.mark.asyncio
@pytest.mark.parametrize("live", [RuntimeError("bridge down"), {"available": False}, "not json"])
async def test_live_run_numbers_are_unavailable_when_minknow_has_none(monkeypatch, live) -> None:
    run_id, _calls = await _running_barcoded_run(monkeypatch, live)
    result = await ont_run_control.get_instrument_run_live(run_id)
    assert result["available"] is False and result["run_id"] == run_id and "totals" not in result


@pytest.mark.asyncio
async def test_live_numbers_for_a_run_that_never_started_do_not_contact_minknow(monkeypatch) -> None:
    catalog = await _kit_catalog(monkeypatch)
    option = catalog["options"][0]
    intent = await ont_run_control.create_run_intent("X1", {
        "option_id": option["option_id"], "option_receipt_id": option["option_receipt_id"]})

    def host(*args, **kwargs):
        raise AssertionError("an armed run has nothing live to read")

    monkeypatch.setattr(ont_run_control, "request_host_agent", host)
    assert (await ont_run_control.get_instrument_run_live(intent["id"]))["available"] is False


def test_live_route_returns_the_numbers_and_404s_an_unknown_run(monkeypatch) -> None:
    app = FastAPI()
    app.include_router(ont_runs.router, prefix="/api/ont")
    client = TestClient(app)

    async def live(run_id):
        if run_id != "ont-run-x":
            raise KeyError(run_id)
        return {"run_id": run_id, "available": True}

    monkeypatch.setattr(ont_run_control, "get_instrument_run_live", live)
    assert client.get("/api/ont/runs/ont-run-x/live").json() == {"run_id": "ont-run-x", "available": True}
    assert client.get("/api/ont/runs/nope/live").status_code == 404


@pytest.mark.asyncio
async def test_adaptive_sampling_choice_reaches_the_minknow_start_with_resolved_files(monkeypatch, tmp_path) -> None:
    import paths
    (tmp_path / "ont-adaptive-sampling").mkdir()
    (tmp_path / "ont-adaptive-sampling" / "ref.fa").write_text(">p\nACGT\n")
    (tmp_path / "ont-adaptive-sampling" / "targets.bed").write_text("p\t0\t4\n")
    monkeypatch.setattr(paths, "get_allowed_roots", lambda: {"inputs": tmp_path})
    catalog = await _kit_catalog(monkeypatch)
    option = catalog["options"][0]
    intent = await ont_run_control.create_run_intent("X1", {
        "option_id": option["option_id"], "option_receipt_id": option["option_receipt_id"],
        "adaptive_sampling": {"mode": "enrich", "reference_path": "inputs/ont-adaptive-sampling/ref.fa",
                              "bed_path": "inputs/ont-adaptive-sampling/targets.bed"}})
    sent = {}

    def host(method, path, payload=None, *, query=None, timeout=None):
        if path == "/ont/positions/X1/protocol-runs":
            sent.update(payload)
            return {"minknow_run_id": "7f3c1a2b-0000-4000-8000-000000000011", "position": "X1"}
        return {"status": "running", "minknow_run_id": "7f3c1a2b-0000-4000-8000-000000000011",
                "output_files": {"fastq": [], "pod5": [], "bam": []}}

    monkeypatch.setattr(ont_run_control, "request_host_agent", host)
    await ont_run_control.validate_armed_intent_start(
        intent["id"], {"confirm_start": True, "intent_generation": intent["observed_generation"]})
    assert sent["adaptive_sampling"] == {
        "mode": "enrich", "reference_path": str((tmp_path / "ont-adaptive-sampling" / "ref.fa").resolve()),
        "bed_path": str((tmp_path / "ont-adaptive-sampling" / "targets.bed").resolve())}


@pytest.mark.asyncio
@pytest.mark.parametrize("choice, message", [
    ({"mode": "enrich"}, "need a reference FASTA"),
    ({"mode": "enrich", "reference_path": "/etc/passwd"}, "uploaded to BMS first"),
    ({"mode": "enrich", "reference_path": "inputs/../../etc/passwd"}, "escapes|not found"),
    ({"mode": "enrich", "reference_path": "inputs/missing.fa"}, "not found"),
    ({"mode": "sideways"}, "mode must be"),
    ({"mode": "enrich", "reference_path": "inputs/x.fa", "args": "--x"}, "adaptive_sampling accepts"),
])
async def test_adaptive_sampling_outside_uploaded_files_is_refused_before_arming(monkeypatch, tmp_path, choice, message) -> None:
    import paths
    monkeypatch.setattr(paths, "get_allowed_roots", lambda: {"inputs": tmp_path})
    catalog = await _kit_catalog(monkeypatch)
    option = catalog["options"][0]
    with pytest.raises(ValueError, match=message):
        await ont_run_control.create_run_intent("X1", {
            "option_id": option["option_id"], "option_receipt_id": option["option_receipt_id"], "adaptive_sampling": choice})


@pytest.mark.asyncio
@pytest.mark.parametrize("adaptive, expected", [({"mode": "barcode_balance"}, {"mode": "barcode_balance"}), (None, None)])
async def test_barcode_balancing_and_plain_runs(monkeypatch, adaptive, expected) -> None:
    catalog = await _kit_catalog(monkeypatch)
    option = catalog["options"][0]
    intent = await ont_run_control.create_run_intent("X1", {
        "option_id": option["option_id"], "option_receipt_id": option["option_receipt_id"],
        **({"adaptive_sampling": adaptive} if adaptive else {})})
    sent = {}

    def host(method, path, payload=None, *, query=None, timeout=None):
        if path == "/ont/positions/X1/protocol-runs":
            sent.update(payload)
            return {"minknow_run_id": "7f3c1a2b-0000-4000-8000-000000000012", "position": "X1"}
        return {"status": "running", "minknow_run_id": "7f3c1a2b-0000-4000-8000-000000000012",
                "output_files": {"fastq": [], "pod5": [], "bam": []}}

    monkeypatch.setattr(ont_run_control, "request_host_agent", host)
    await ont_run_control.validate_armed_intent_start(
        intent["id"], {"confirm_start": True, "intent_generation": intent["observed_generation"]})
    assert sent.get("adaptive_sampling") == expected


@pytest.mark.asyncio
async def test_live_numbers_carry_the_graph_series(monkeypatch) -> None:
    charts = {"pore_activity": [{"start_seconds": 0, "sequencing": 0.6, "pore": 0.2, "recovering": 0.1, "inactive": 0.05, "unclassified": 0.05}],
              "cumulative": [{"seconds": 60, **_LIVE_COUNTS}],
              "read_lengths": {"n50": 5500.0, "buckets": [{"start": 0, "end": 100, "value": 10}]}}
    run_id, _calls = await _running_barcoded_run(monkeypatch, {
        "available": True, "totals": _LIVE_COUNTS, "latest_acquisition": {"basecalling_enabled": True}, "barcodes": [],
        "charts": charts})
    assert (await ont_run_control.get_instrument_run_live(run_id))["charts"] == charts


@pytest.mark.asyncio
async def test_live_numbers_without_graph_series_give_empty_graphs(monkeypatch) -> None:
    run_id, _calls = await _running_barcoded_run(monkeypatch, {
        "available": True, "totals": _LIVE_COUNTS, "latest_acquisition": {}, "barcodes": []})
    assert (await ont_run_control.get_instrument_run_live(run_id))["charts"] == {
        "pore_activity": [], "cumulative": [], "read_lengths": None}


@pytest.mark.asyncio
async def test_live_numbers_say_when_barcode_output_could_not_be_read(monkeypatch) -> None:
    run_id, _calls = await _running_barcoded_run(monkeypatch, {
        "available": True, "totals": _LIVE_COUNTS, "acquisition_count": 2, "barcodes": [], "barcodes_available": False,
        "latest_acquisition": {"basecalling_enabled": True, "fraction_basecalled": 0.7, "fraction_skipped": 0.2}})
    live = await ont_run_control.get_instrument_run_live(run_id)
    assert live["barcodes_available"] is False and live["barcoding_enabled"] is True
    assert live["fraction_basecalled"] == 0.7 and live["fraction_skipped"] == 0.2 and live["acquisition_count"] == 2


@pytest.mark.asyncio
async def test_live_numbers_from_an_older_bridge_count_barcode_output_as_read(monkeypatch) -> None:
    run_id, _calls = await _running_barcoded_run(monkeypatch, {
        "available": True, "totals": _LIVE_COUNTS, "latest_acquisition": {}, "barcodes": []})
    assert (await ont_run_control.get_instrument_run_live(run_id))["barcodes_available"] is True
