"""Lean DB, manifest, path-confinement, reconciliation, and recovery tests for ont_run_control."""
from __future__ import annotations

import asyncio
import copy
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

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
from database import Base, OntInstrumentRun, OntInstrumentRunEvent  # noqa: E402
from migrations.add_ont_instrument_run_ledger import migrate as migrate_ont_ledger  # noqa: E402
from migrations.add_ont_protocol_preflight import migrate as migrate_ont_preflight  # noqa: E402
from migrations.add_ont_terminal_artifact_manifests import migrate as migrate_ont_terminal_manifests  # noqa: E402
from migrations.sqlite_sha256 import register_sqlite_sha256  # noqa: E402
from routers import ont_runs  # noqa: E402
from services import ont_run_control  # noqa: E402


async def _seed_server_observed_run(
    *,
    state: str = "running",
    minknow_run_id: str = "PRIVATE-MINKNOW-RUN",
    output_files: dict[str, list[str]] | None = None,
    output_directories: dict[str, str] | None = None,
) -> str:
    """Seed a host-observed row for server-internal lifecycle tests (also imported by test_ont_policy_regression)."""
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


@pytest.fixture(scope="module")
def _run_control_template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db_path = tmp_path_factory.mktemp("ont_run_ctl_tpl") / "template.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        poolclass=NullPool,
        json_serializer=database._canonical_sqlite_json,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _init_pragmas(dbapi_connection, _record) -> None:
        register_sqlite_sha256(dbapi_connection)
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA synchronous=OFF")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    async def _build() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await engine.dispose()

    asyncio.run(_build())
    migrate_ont_ledger(str(db_path))
    migrate_ont_preflight(str(db_path))
    migrate_ont_terminal_manifests(str(db_path))
    return db_path


@pytest.fixture()
def durable_test_ledger(_run_control_template_db: Path, monkeypatch, tmp_path: Path):
    db_path = tmp_path / "ont-ledger.db"
    shutil.copy2(_run_control_template_db, db_path)
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        poolclass=NullPool,
        json_serializer=database._canonical_sqlite_json,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def register_manifest_hashing(dbapi_connection, _record) -> None:
        register_sqlite_sha256(dbapi_connection)
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    factory = sessionmaker(engine, class_=ont_run_control.AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(ont_run_control, "async_session", factory)
    yield factory
    asyncio.run(engine.dispose())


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
    monkeypatch.setattr(ont_run_control, "get_position_protocol_options", lambda _pos, _kit=None: _ready_host_preflight())
    catalog = await ont_run_control.issue_position_protocol_catalog("X1", kit="SQK-LSK114", run_hours=run_hours)
    option = catalog["options"][0]
    intent = await ont_run_control.create_run_intent("X1", {
        "option_id": option["option_id"],
        "option_receipt_id": option["option_receipt_id"],
        "sample_id": "plasmid-A12",
        "experiment_group": "domain-1",
    })
    return catalog, intent


def test_terminal_output_filter_rejects_symlinks_outside_root_and_traversal(tmp_path: Path) -> None:
    approved = tmp_path / "minknow-output"
    actual = approved / "actual"
    actual.mkdir(parents=True)
    real = actual / "reads.fastq"
    real.write_text("@r\nACGT\n+\nIIII\n", encoding="utf-8")
    outside = tmp_path / "outside.fastq"
    outside.write_text("@r\nACGT\n+\nIIII\n", encoding="utf-8")
    file_link = approved / "link.fastq"
    file_link.symlink_to(real)
    dir_link = approved / "alias"
    dir_link.symlink_to(actual, target_is_directory=True)
    traversal = actual / ".." / "actual" / "reads.fastq"

    empty = {"fastq": [], "pod5": [], "bam": []}
    assert ont_run_control._existing_output_files({"fastq": [str(file_link)]}, approved_roots=(approved,)) == empty
    assert ont_run_control._existing_output_files({"fastq": [str(dir_link / "reads.fastq")]}, approved_roots=(approved,)) == empty
    record = OntInstrumentRun(minknow_run_id="MNK-1", output_directories={"reads": str(approved)})
    for bad in (outside, traversal):
        _, files, _ = ont_run_control._bounded_host_snapshot(
            record, {"status": "completed", "minknow_run_id": "MNK-1", "output_files": {"fastq": [str(bad)]}}
        )
        assert files == empty


def test_terminal_manifest_validation_rejects_digest_consistent_noncanonical_bindings() -> None:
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
        id="ont-run-bound", position_id="X1", minknow_run_id="MNK-bound", state="completed",
        observed_at=ont_run_control._utc_now(), observed_generation=7, output_directories={}, output_files={},
        terminal_artifact_manifest=manifest, terminal_artifact_manifest_sha256=ont_run_control._canonical_digest(manifest),
    )
    assert ont_run_control._valid_terminal_manifest(record) is not None

    for label, mutate in (
        ("empty_artifacts", lambda v: v.update(artifacts=[])),
        ("wrong_schema", lambda v: v.update(schema="bms.ont.instrument-terminal-artifacts.v2")),
        ("wrong_schema_version", lambda v: v.update(schema_version=2)),
        ("wrong_run", lambda v: v.update(run_id="other")),
        ("wrong_terminal_state", lambda v: v.update(terminal_state="failed")),
        ("wrong_generation", lambda v: v.update(observed_generation=8)),
        ("wrong_minknow_binding", lambda v: v.update(minknow_run_id_sha256="b" * 64)),
        ("unordered_artifacts", lambda v: v.update(artifacts=list(reversed(v["artifacts"])))),
    ):
        cand = copy.deepcopy(manifest)
        mutate(cand)
        record.terminal_artifact_manifest = cand
        record.terminal_artifact_manifest_sha256 = ont_run_control._canonical_digest(cand)
        assert ont_run_control._valid_terminal_manifest(record) is None, label


def test_confirm_models_and_finite_blocker_mapping() -> None:
    for bad in ("true", "false", 0, 1, None):
        with pytest.raises(ValidationError):
            ont_runs.OntIntentStartRequest.model_validate({"confirm_start": bad, "intent_generation": 1})
    with pytest.raises(ValueError, match="confirm_start=true"):
        asyncio.run(ont_run_control.validate_armed_intent_start("ont-run-nonexistent", {"confirm_start": False, "intent_generation": 1}))
    blockers = ont_run_control._catalog_blockers({"protocol_id": "opaque", "blockers": ["flowcell_absent", "/secret/path: failed"]})
    assert blockers == ["flowcell_absent", "host_preflight_unavailable"] and "/secret" not in " ".join(blockers)
    assert ont_run_control._option_snapshot("X1", {"basecalling_enabled": "false"})["basecalling_enabled"] is False


@pytest.mark.asyncio
async def test_armed_intent_opaque_binding_and_flowcell_mismatch_invalidation(durable_test_ledger, monkeypatch) -> None:
    catalog, intent = await _armed_intent(monkeypatch)
    option = catalog["options"][0]
    assert intent["state"] == "armed" and intent["flow_cell_identity"] != "FC-001" and "minknow_run_id" not in intent
    with pytest.raises(ValueError, match="opaque option"):
        await ont_run_control.create_run_intent("X1", {
            "option_id": option["option_id"], "option_receipt_id": option["option_receipt_id"],
            "protocol": {"arbitrary": "json"}, "output_directory": "/caller/path",
        })
    monkeypatch.setattr(
        ont_run_control,
        "get_position_protocol_options",
        lambda _pos, _kit=None: _ready_host_preflight(flow_cell={"present": True, "flow_cell_id": "FC-CHANGED", "product_code": "FLO-MIN114"}),
    )
    monkeypatch.setattr(
        ont_run_control,
        "request_host_agent",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start after flowcell change")),
    )
    with pytest.raises(ValueError, match="flowcell_mismatch"):
        await ont_run_control.validate_armed_intent_start(
            intent["id"], {"confirm_start": True, "intent_generation": intent["observed_generation"]}
        )
    persisted = await ont_run_control.get_instrument_run(intent["id"])
    assert persisted is not None and persisted["preflight"]["invalidation_reason"] == "flowcell_mismatch"


@pytest.mark.asyncio
async def test_reconcile_lifecycle_terminal_manifest_live_pod5_and_immutability(
    durable_test_ledger, monkeypatch, tmp_path: Path
) -> None:
    fastq = tmp_path / "reads.fastq"
    fastq.write_text("@r1\nACGT\n+\nIIII\n", encoding="utf-8")
    pod5 = tmp_path / "chunk.pod5"
    pod5.write_bytes(b"closed-pod5")
    run_id = await _seed_server_observed_run(state="starting", output_directories={"reads": str(tmp_path)})

    live_calls: list[dict] = []
    async def _fake_register(_session, **kwargs):
        live_calls.append(kwargs)
        return []
    monkeypatch.setattr(ont_run_control, "register_live_pod5_chunks", _fake_register)

    snaps = iter([
        {"status": "active", "minknow_run_id": "PRIVATE-MINKNOW-RUN", "acquisition_id": "ACQ-1", "output_files": {"fastq": [], "pod5": [str(pod5)], "bam": []}},
        {"status": "active", "minknow_run_id": "PRIVATE-MINKNOW-RUN", "acquisition_id": "ACQ-1", "output_files": {"fastq": [], "pod5": [str(pod5)], "bam": []}},
        {"status": "completed", "minknow_run_id": "PRIVATE-MINKNOW-RUN", "output_files": {"fastq": [str(fastq)], "pod5": [str(pod5)], "bam": []}},
        {"status": "running", "minknow_run_id": "PRIVATE-MINKNOW-RUN", "output_files": {"fastq": [], "pod5": [], "bam": []}},
    ])
    monkeypatch.setattr(ont_run_control, "request_host_agent", lambda *a, **k: next(snaps))

    active1 = await ont_run_control.reconcile_instrument_run(run_id)
    active2 = await ont_run_control.reconcile_instrument_run(run_id)
    assert active1["state"] == "running" and active2["observed_generation"] == active1["observed_generation"]
    assert len(live_calls) == 1 and live_calls[0]["stable_paths"] == [pod5]

    completed = await ont_run_control.reconcile_instrument_run(run_id)
    stale_running = await ont_run_control.reconcile_instrument_run(run_id)
    assert completed["state"] == "completed" and completed["handoff_ready"] is True
    assert completed["terminal_artifact_manifest"]["artifact_counts"] == {"fastq": 1, "pod5": 1, "bam": 0}
    # Hash-bound terminal manifest is immutable even if host later reports running
    assert stale_running["state"] == "completed" and stale_running["observed_generation"] == completed["observed_generation"]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["accepted", "unknown", "rejected", "wrong_position"])
@pytest.mark.parametrize("poll_owner", ["monitor", "raw_worker"])
async def test_lost_start_reply_recovery_by_matching_receipt(durable_test_ledger, monkeypatch, outcome: str, poll_owner: str) -> None:
    _catalog, intent = await _armed_intent(monkeypatch)
    monkeypatch.setattr(ont_run_control, "request_host_agent", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("lost reply")))
    with pytest.raises(RuntimeError, match="Lost contact"):
        await ont_run_control.validate_armed_intent_start(
            intent["id"], {"confirm_start": True, "intent_generation": intent["observed_generation"]}
        )
    calls = []

    def _recover(method, path, payload=None, **kwargs):
        calls.append((method, path))
        assert method == "GET"
        if "/start-requests/" in path:
            return {
                "position": "X2" if outcome == "wrong_position" else "X1",
                "start_request_id": intent["id"],
                "start_outcome": "accepted" if outcome == "wrong_position" else outcome,
                "minknow_run_id": "recovered-mnk-1" if outcome in {"accepted", "wrong_position"} else None,
            }
        return {"status": "running", "minknow_run_id": "recovered-mnk-1", "output_files": {}}

    monkeypatch.setattr(ont_run_control, "request_host_agent", _recover)
    if poll_owner == "raw_worker":
        from services.ont_raw_signal_worker import OntRawSignalWorker
        poll = OntRawSignalWorker(ont_run_control.async_session)._reconcile_live_runs_once
    else:
        poll = ont_run_control.reconcile_active_runs_once
    assert await poll() == 1
    persisted = await ont_run_control.get_instrument_run(intent["id"])
    assert persisted["state"] == {"accepted": "running", "rejected": "failed"}.get(outcome, "unknown")
    assert calls[0] == ("GET", f"/ont/positions/X1/start-requests/{intent['id']}")


def test_run_list_standalone_and_exact_project_pagination(durable_test_ledger) -> None:
    base = datetime(2026, 1, 1)

    async def _seed() -> None:
        async with ont_run_control.async_session() as session:
            for idx, grp in enumerate([None, "project-a", "project-a", "project-b", "project-b"]):
                session.add(OntInstrumentRun(
                    id=f"ont-run-page-{idx}", position_id="X1", state="completed",
                    observed_at=base + timedelta(minutes=idx), observed_generation=1,
                    experiment_group=grp, output_directories={}, output_files={},
                    created_at=base + timedelta(minutes=idx),
                ))
            await session.commit()

    asyncio.run(_seed())
    app = FastAPI()
    app.include_router(ont_runs.router, prefix="/api/ont")
    with TestClient(app) as client:
        unfiltered = client.get("/api/ont/runs", params={"limit": 5})
        project_a = client.get("/api/ont/runs", params={"limit": 1, "offset": 1, "experiment_group": "project-a"})
        prefix_only = client.get("/api/ont/runs", params={"experiment_group": "project"})
        neg = client.get("/api/ont/runs", params={"offset": -1})
    assert [r["run_id"] for r in unfiltered.json()] == [f"ont-run-page-{i}" for i in (4, 3, 2, 1, 0)]
    assert unfiltered.json()[-1]["experiment_group"] is None
    assert [r["run_id"] for r in project_a.json()] == ["ont-run-page-1"]
    assert prefix_only.json() == [] and neg.status_code == 422
