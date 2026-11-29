from __future__ import annotations

import importlib
import sqlite3

import pytest
from sqlalchemy.ext.asyncio import create_async_engine


@pytest.fixture(autouse=True)
def _fresh_telemetry_readiness(monkeypatch):
    readiness = importlib.import_module("readiness")
    monkeypatch.setattr(
        readiness,
        "telemetry_collection_readiness",
        lambda: _async_telemetry_result(True, "fresh"),
        raising=False,
    )


@pytest.mark.asyncio
async def test_native_readiness_does_not_require_workflow_adapter(monkeypatch) -> None:
    readiness = importlib.import_module("readiness")
    monkeypatch.setenv("BMS_CORE_RUNTIME_MODE", "0")
    monkeypatch.delenv("BMS_WORKFLOW_ADAPTER_URL", raising=False)
    monkeypatch.setenv("BMS_FRONTEND_HEALTH_URL", "http://frontend.test/bms/")
    monkeypatch.setattr(readiness, "core_database_readiness", lambda: _async_result(True, "ready"))
    monkeypatch.setattr(readiness, "core_migration_readiness", lambda: _async_migration_result(True, "at_head"))
    monkeypatch.setattr(readiness, "http_readiness", lambda _url: _async_result(True, "ready"))

    result = await readiness.collect_runtime_readiness(
        molbio={"status": "healthy", "restriction_digest": {"ready": True}},
    )

    assert result["mode"] == "native"
    assert result["checks"]["workflow_adapter"] == {
        "required": False,
        "ready": True,
        "status": "not_required",
    }
    assert result["checks"]["workflow_launch"]["allowed"] is True
    assert result["ready"] is True


@pytest.mark.asyncio
async def test_container_readiness_requires_reachable_adapter(monkeypatch) -> None:
    readiness = importlib.import_module("readiness")
    monkeypatch.setenv("BMS_CORE_RUNTIME_MODE", "1")
    monkeypatch.setenv("BMS_WORKFLOW_ADAPTER_URL", "http://adapter.test")
    monkeypatch.setenv("BMS_FRONTEND_HEALTH_URL", "http://frontend.test/bms/")
    monkeypatch.setattr(readiness, "core_database_readiness", lambda: _async_result(True, "ready"))
    monkeypatch.setattr(readiness, "core_migration_readiness", lambda: _async_migration_result(True, "at_head"))

    async def fake_http(url: str):
        if "adapter.test" in url:
            return False, "unreachable"
        return True, "ready"

    monkeypatch.setattr(readiness, "http_readiness", fake_http)

    result = await readiness.collect_runtime_readiness(
        molbio={"status": "healthy", "restriction_digest": {"ready": True}},
    )

    assert result["checks"]["workflow_adapter"]["required"] is True
    assert result["checks"]["workflow_adapter"]["ready"] is False
    assert result["checks"]["workflow_launch"]["allowed"] is False
    assert result["ready"] is False


@pytest.mark.asyncio
async def test_version_endpoint_reports_build_identity(monkeypatch) -> None:
    monkeypatch.setenv("BMS_BUILD_SHA", "fedcba9876543210fedcba9876543210fedcba98")
    monkeypatch.setenv("BMS_BUILD_ID", "phase5-test")
    monkeypatch.setenv("BMS_BUILD_TIME", "2026-07-18T04:00:00Z")
    main = importlib.import_module("main")

    response = await main.api_version()

    assert response["service"] == "biomodstack-api"
    assert response["build"]["revision"] == "fedcba9876543210fedcba9876543210fedcba98"


def test_api_route_signatures_are_unique() -> None:
    main = importlib.import_module("main")
    signatures: list[tuple[str, tuple[str, ...]]] = []
    for route in main.app.routes:
        methods = tuple(sorted(getattr(route, "methods", set()) or set()))
        if methods:
            signatures.append((route.path, methods))

    duplicates = sorted({signature for signature in signatures if signatures.count(signature) > 1})
    assert duplicates == []


async def _async_result(ready: bool, status: str):
    return ready, status


async def _async_migration_result(ready: bool, status: str):
    return ready, status, {
        "expected_version": 54, "expected_name": "drop_frustrampnn_tables",
        "applied_version": 54 if ready else 53,
        "applied_name": "drop_frustrampnn_tables" if ready else "enable_colab_execution_targets",
    }


async def _async_telemetry_result(ready: bool, status: str):
    return ready, status, {
        "latest_timestamp_ms": 1_700_000_000_000,
        "age_ms": 1_000 if ready else 15_001,
        "stale_after_ms": 15_000,
    }


@pytest.mark.asyncio
async def test_runtime_readiness_degrades_when_telemetry_collection_is_stale(monkeypatch) -> None:
    readiness = importlib.import_module("readiness")
    monkeypatch.setenv("BMS_CORE_RUNTIME_MODE", "0")
    monkeypatch.delenv("BMS_WORKFLOW_ADAPTER_URL", raising=False)
    monkeypatch.delenv("BMS_FRONTEND_HEALTH_URL", raising=False)
    monkeypatch.setattr(readiness, "core_database_readiness", lambda: _async_result(True, "ready"))
    monkeypatch.setattr(readiness, "core_migration_readiness", lambda: _async_migration_result(True, "at_head"))
    monkeypatch.setattr(
        readiness,
        "telemetry_collection_readiness",
        lambda: _async_telemetry_result(False, "stale"),
        raising=False,
    )

    result = await readiness.collect_runtime_readiness(molbio={"status": "healthy", "restriction_digest": {"ready": True}})

    assert result["ready"] is False
    assert result["checks"]["telemetry_collection"] == {
        "required": True,
        "ready": False,
        "status": "stale",
        "latest_timestamp_ms": 1_700_000_000_000,
        "age_ms": 15_001,
        "stale_after_ms": 15_000,
    }


@pytest.mark.asyncio
async def test_runtime_readiness_degrades_when_core_migrations_are_behind(monkeypatch) -> None:
    readiness = importlib.import_module("readiness")
    monkeypatch.setenv("BMS_CORE_RUNTIME_MODE", "0")
    monkeypatch.delenv("BMS_WORKFLOW_ADAPTER_URL", raising=False)
    monkeypatch.delenv("BMS_FRONTEND_HEALTH_URL", raising=False)
    monkeypatch.setattr(readiness, "core_database_readiness", lambda: _async_result(True, "ready"))
    monkeypatch.setattr(readiness, "core_migration_readiness", lambda: _async_migration_result(False, "behind"))

    result = await readiness.collect_runtime_readiness(molbio={"status": "healthy", "restriction_digest": {"ready": True}})

    assert result["ready"] is False
    assert result["checks"]["core_database"]["ready"] is True
    assert result["checks"]["core_schema_migrations"]["status"] == "behind"
    assert result["checks"]["core_schema_migrations"]["expected_version"] == 54


@pytest.mark.asyncio
async def test_migration_readiness_rejects_head_ledger_without_required_schema_objects(tmp_path, monkeypatch) -> None:
    readiness = importlib.import_module("readiness")
    candidate_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'forged-head.db'}")
    async with candidate_engine.begin() as connection:
        await connection.exec_driver_sql("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        for migration in readiness.MIGRATIONS:
            await connection.exec_driver_sql(
                "INSERT INTO schema_migrations(version, name) VALUES (?, ?)",
                (migration.version, migration.name),
            )
    monkeypatch.setattr(readiness, "engine", candidate_engine)

    ready, status, metadata = await readiness.core_migration_readiness()

    assert ready is False
    assert status == "schema_objects_missing"
    assert "jobs" in metadata["missing_schema_objects"]
    assert "designs" in metadata["missing_schema_objects"]
    await candidate_engine.dispose()

@pytest.mark.asyncio
async def test_drop_frustrampnn_tables_migration_drops_legacy_tables_and_readiness_accepts_head(tmp_path, monkeypatch) -> None:
    readiness = importlib.import_module("readiness")
    migration = importlib.import_module("migrations.drop_frustrampnn_tables")
    db_path = tmp_path / "legacy-head.db"
    with sqlite3.connect(db_path) as connection:
        connection.executescript(
            "CREATE TABLE jobs (id VARCHAR(36) PRIMARY KEY NOT NULL);"
            "CREATE TABLE designs (id VARCHAR(36) PRIMARY KEY NOT NULL);"
            "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL);"
        )
        for table in migration._FRUSTRAMPNN_TABLES:
            connection.execute(f"CREATE TABLE {table} (id TEXT PRIMARY KEY)")
        connection.execute(
            "CREATE TRIGGER trg_frustrampnn_landscape_projection_retired_insert BEFORE INSERT ON frustrampnn_landscape_rows BEGIN SELECT RAISE(ABORT, 'retired'); END;"
        )
        for m in readiness.MIGRATIONS:
            connection.execute("INSERT INTO schema_migrations(version, name) VALUES (?, ?)", (m.version, m.name))
        connection.commit()
    migration.migrate(db_path)
    migration.migrate(db_path)  # idempotent
    with sqlite3.connect(db_path) as connection:
        tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        triggers = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
        assert "jobs" in tables and "designs" in tables
        assert not (tables & set(migration._FRUSTRAMPNN_TABLES))
        assert not any("frustrampnn" in t.lower() for t in triggers)
    candidate_engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    monkeypatch.setattr(readiness, "engine", candidate_engine)
    ready, status, _metadata = await readiness.core_migration_readiness()
    assert ready is True
    assert status == "at_head"
    await candidate_engine.dispose()
