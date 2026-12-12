"""Consolidated offline Colab control-plane, lifecycle hardening, GPU partitioning, sizing, and telemetry tests."""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import copy
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from component_runtime import GeneratedInput, NativeInvocation, SourceIdentity
from database import Base, ExecutionTarget, Job, get_session
from native_components import native_resource_policy
from routers.execution_targets import router as execution_targets_router
import services.gpu_orchestrator as scheduler
from services.gpu_orchestrator import (
    GPUOrchestrator,
    _claim_remote_job,
    _reserve_remote_capacity,
    extract_partition_policy,
)
from services.remote_execution import (
    bundle,
    cache,
    colab,
    colab_proxy_bridge,
    critical_runtime,
    executor,
    managed_inventory,
    preloading,
    providers,
    targets,
    telemetry as telemetry_mod,
    telemetry_probe,
    transport,
)
from services.remote_execution.contracts import (
    ColabAccountUsage,
    ColabCreateRuntimeRequest,
    DiscoveredExecutionTarget,
    ExecutionTargetActivateRequest,
    ExecutionTargetInventoryResponse,
    PreloadRequest,
    SSHEndpoint,
    TargetPartitionPatchRequest,
)


@pytest.fixture(autouse=True)
def _isolate_state(tmp_path: Path, monkeypatch):
    data_root = tmp_path / "data_root"
    data_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(targets, "_inventory_state_path", lambda: data_root / "remote_inventory_state.json")
    monkeypatch.setenv("BMS_DATA_ROOT", str(data_root))
    monkeypatch.setenv("BMS_REMOTE_KNOWN_HOSTS", str(tmp_path / "known_hosts"))
    monkeypatch.setenv("BMS_COLAB_PROXY_STATE_PATH", str(tmp_path / "colab-proxy-tokens.json"))
    monkeypatch.setenv("BMS_COLAB_CONTROL_DIR", str(tmp_path / "colab-ssh"))
    monkeypatch.setenv("BMS_COLAB_ADC_PATH", str(tmp_path / "missing-adc.json"))
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    prev_vast = targets._empty_inventory_checked_at
    prev_colab = targets._colab_empty_inventory_checked_at
    targets._empty_inventory_checked_at = None
    targets._colab_empty_inventory_checked_at = None
    try:
        yield data_root
    finally:
        targets._empty_inventory_checked_at = prev_vast
        targets._colab_empty_inventory_checked_at = prev_colab


@pytest_asyncio.fixture
async def db_factory(tmp_path: Path):
    db_path = tmp_path / "colab-lifecycle.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}", connect_args={"timeout": 30})
    async with engine.begin() as conn:
        await conn.execute(text("PRAGMA journal_mode=WAL"))
        await conn.execute(text("PRAGMA busy_timeout=30000"))
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield factory, tmp_path
    finally:
        await engine.dispose()


def _make_app(factory) -> FastAPI:
    app = FastAPI()
    app.include_router(execution_targets_router, prefix="/api/execution-targets")

    async def _sessions():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _sessions
    return app


def _fresh_inventory(host: str = "8080-m-s-ep1.prod.colab.dev", port: int = 443) -> dict[str, Any]:
    return {
        "status": "complete",
        "present": True,
        "running": True,
        "ssh_endpoints": [{"host": host, "port": port}],
        "checked_at": datetime.utcnow().isoformat(),
    }


def _discovered_colab(
    endpoint: str = "m-s-ep1",
    *,
    accelerator: str = "A100",
    machine_shape: str | None = "hm",
    host: str | None = None,
    port: int = 443,
    name: str | None = "Colab A100",
    gpu_count: int = 1,
    gpu_vram_mb: int = 40960,
) -> DiscoveredExecutionTarget:
    resolved_host = host or f"8080-{endpoint}.prod.colab.dev"
    return DiscoveredExecutionTarget(
        provider="colab",
        provider_instance_id=endpoint,
        ssh_endpoints=[SSHEndpoint(host=resolved_host, port=port)],
        name=name,
        provider_state="running",
        host=resolved_host,
        port=port,
        username="root",
        gpu_name=accelerator,
        gpu_count=gpu_count,
        gpu_vram_mb=gpu_vram_mb,
        verified=True,
        accelerator=accelerator,
        machine_shape=machine_shape,
        notebook_url="https://colab.research.google.com/#create=true",
        raw={},
    )


def _make_colab_target(
    endpoint: str = "m-s-ep1",
    *,
    state: str = "ready",
    active: bool = True,
    accelerator: str = "H100",
    machine_shape: str | None = "hm",
    gpu_count: int = 1,
    gpu_vram_mb: int = 81920,
    partition: dict[str, Any] | None = None,
    extra_metadata: dict[str, Any] | None = None,
    name: str | None = None,
) -> ExecutionTarget:
    host = f"8080-{endpoint}.prod.colab.dev"
    now = datetime.utcnow()
    metadata: dict[str, Any] = {
        "inventory": _fresh_inventory(host=host, port=443),
        "managed_boot_id": "colab-boot-1",
        "colab": {
            "accelerator": accelerator,
            "notebook_url": "https://colab.research.google.com/#create=true",
            **({"machine_shape": machine_shape} if machine_shape is not None else {}),
        },
    }
    if partition is not None:
        metadata["partition"] = partition
    if extra_metadata:
        metadata.update(extra_metadata)
    caps: dict[str, Any] = {
        "gpu_name": accelerator,
        "gpu_count": gpu_count,
        "gpu_vram_mb": gpu_vram_mb,
        "provider_verified": True,
        "accelerator": accelerator,
        "notebook_url": "https://colab.research.google.com/#create=true",
        **({"machine_shape": machine_shape} if machine_shape is not None else {}),
    }
    return ExecutionTarget(
        id=f"colab:{endpoint}",
        provider="colab",
        provider_instance_id=endpoint,
        name=name or f"Custom {endpoint}",
        state=state,
        active=active,
        host=host,
        port=443,
        username="root",
        remote_root="/content/bms",
        host_key_sha256="a" * 64,
        capabilities=caps,
        pricing={"currency": "USD", "hourly_rate": None, "provider_started_at": None, "billing_continues_after_deactivation": True},
        provider_metadata=metadata,
        last_seen_at=now,
        activated_at=now,
        created_at=now,
        updated_at=now,
    )


def _make_job(
    job_id: str,
    *,
    target_id: str = "colab:m-s-ep1",
    model_id: str = "cpu-only",
    mode: str = "run",
    vram_estimate_mb: int = 8000,
    output_dir: str = "/tmp/out",
    params: dict[str, Any] | None = None,
) -> Job:
    return Job(
        id=job_id,
        name=job_id,
        model_id=model_id,
        mode=mode,
        params=dict(params or {}),
        status="queued",
        queue_status="queued",
        paused=False,
        priority=1,
        vram_estimate_mb=vram_estimate_mb,
        execution_target_id=target_id,
        output_dir=output_dir,
    )


def _gpu_telemetry(
    *,
    memory_total_mb: int = 40960,
    memory_used_mb: int = 0,
    gpu_count: int = 1,
    gpu_processes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "available": True,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "gpus": [
            {
                "index": idx,
                "uuid": f"GPU-{idx}",
                "name": "A100-SXM4-40GB",
                "memory_total_mb": memory_total_mb,
                "memory_used_mb": memory_used_mb,
                "utilization": 0,
            }
            for idx in range(gpu_count)
        ],
        "gpu_processes": list(gpu_processes or []),
    }


def _set_scheduler_config(monkeypatch, *, fill: float = 0.90, margin: int = 0, cooldown_ms: int = 0, nanopore_fraction: float = 0.75) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "global": {
            "enabled": True,
            "target_vram_fill": fill,
            "vram_safety_margin_mb": margin,
            "busy_threshold": 0.95,
            "cooldown_ms": cooldown_ms,
            "nanopore_vram_fraction": nanopore_fraction,
        },
        "overrides": {},
        "concurrency_limits": {},
    }
    monkeypatch.setattr(scheduler, "read_scheduler_config", lambda: cfg)
    return cfg


# ---------------------------------------------------------------------------
# 1. Colab HTTP Endpoints: Usage, Refresh, Create, Stop Fences & Partition
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_colab_usage_refresh_and_create_runtime_endpoints(db_factory, monkeypatch):
    factory, _ = db_factory
    usage = ColabAccountUsage(
        available=True, credential_configured=True, auth_mode="adc",
        current_balance=142.5, consumption_rate_hourly=11.2, assignments_count=1, message="ok",
    )
    monkeypatch.setattr(colab, "get_account_usage", lambda: asyncio.sleep(0, result=usage))
    instance = _discovered_colab("m-s-ref1", accelerator="L4", machine_shape="hm", gpu_vram_mb=23034)
    monkeypatch.setattr(
        colab,
        "list_owned_instances",
        lambda: asyncio.sleep(
            0,
            result=ExecutionTargetInventoryResponse(
                provider="colab", available=True, credential_configured=True, message="ok", instances=[instance]
            ),
        ),
    )

    create_calls: list[dict[str, Any]] = []

    async def fake_create(*, gpu: str, high_mem: bool = False, name: str | None = None):
        create_calls.append({"gpu": gpu, "high_mem": high_mem, "name": name})
        return _discovered_colab("m-s-new1", accelerator=gpu, machine_shape="hm" if high_mem else "standard", name=name)

    monkeypatch.setattr(colab, "create_runtime", fake_create)

    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url="http://test") as client:
        r_usage = await client.get("/api/execution-targets/providers/colab/usage")
        assert r_usage.status_code == 200 and r_usage.json()["current_balance"] == 142.5

        r_refresh = await client.post("/api/execution-targets/providers/colab/refresh")
        assert r_refresh.status_code == 200 and r_refresh.json()["instances"][0]["provider_instance_id"] == "m-s-ref1"

        listed = (await client.get("/api/execution-targets")).json()
        assert len(listed) == 1 and listed[0]["id"] == "colab:m-s-ref1"
        assert listed[0]["capabilities"]["accelerator"] == "L4"
        assert listed[0]["capabilities"]["scheduling"]["partition"] == {
            "max_vram_mb": None, "reserved_vram_mb": 0, "max_concurrent_jobs": None, "target_vram_fill": None,
        }
        assert (await client.get("/api/execution-targets/colab:m-s-ref1")).json() == listed[0]

        # Confirm gate: false or omitted returns 400 and never calls create_runtime.
        assert (await client.post("/api/execution-targets/providers/colab/runtimes", json={"gpu": "A100", "confirm": False})).status_code == 400
        assert (await client.post("/api/execution-targets/providers/colab/runtimes", json={"gpu": "T4"})).status_code == 400
        assert create_calls == []

        created = await client.post(
            "/api/execution-targets/providers/colab/runtimes",
            json={"gpu": "A100", "high_mem": True, "name": "Binder A100", "confirm": True},
        )
        assert created.status_code == 201 and created.json()["id"] == "colab:m-s-new1" and created.json()["state"] == "discovered"

        # Upstream errors map to 503/409.
        async def fail_inv(*_a, **_kw):
            raise colab.ColabInventoryError("Colab upstream error")

        monkeypatch.setattr(colab, "get_account_usage", fail_inv)
        monkeypatch.setattr(colab, "list_owned_instances", fail_inv)
        monkeypatch.setattr(colab, "create_runtime", fail_inv)
        assert (await client.get("/api/execution-targets/providers/colab/usage")).status_code == 503
        assert (await client.post("/api/execution-targets/providers/colab/refresh")).status_code == 503
        assert (await client.post("/api/execution-targets/providers/colab/runtimes", json={"gpu": "H100", "confirm": True})).status_code in {409, 503}


@pytest.mark.asyncio
async def test_stop_colab_runtime_safety_fences_force_atomic_fence_and_http_mapping(db_factory, monkeypatch):
    factory, _ = db_factory
    endpoint = "m-s-stopfence"
    target_key = f"colab:{endpoint}"
    preserved_partition = {"max_vram_mb": 24000, "reserved_vram_mb": 2048, "max_concurrent_jobs": 2, "target_vram_fill": 0.8}
    async with factory() as session:
        session.add(_make_colab_target(
            endpoint,
            partition=preserved_partition,
            extra_metadata={"preload": {"phase": "source_download_ready", "operation_id": "op-1"}},
        ))
        await session.commit()

    stop_calls: list[str] = []
    closed_masters: list[str] = []
    pruned_keys: list[tuple[str, int]] = []
    removed_creds: list[str] = []
    observed_db_during_stop: list[tuple[bool, str]] = []

    async def fake_stop(ep: str):
        stop_calls.append(ep)
        async with factory() as check:
            row = await check.get(ExecutionTarget, target_key)
            observed_db_during_stop.append((row.active, row.state))

    monkeypatch.setattr(colab, "stop_runtime", fake_stop)
    monkeypatch.setattr(colab_proxy_bridge.colab_control_master, "close_master", lambda ep: (closed_masters.append(ep), asyncio.sleep(0))[1])
    monkeypatch.setattr(targets, "prune_host_key", lambda h, p: (pruned_keys.append((h, p)), asyncio.sleep(0, result=True))[1])
    monkeypatch.setattr(colab, "remove_proxy_credentials", lambda ep: removed_creds.append(ep))

    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url="http://test") as client:
        assert (await client.post(f"/api/execution-targets/providers/colab/runtimes/{endpoint}/stop", json={"confirm": False})).status_code == 400
        assert (await client.post("/api/execution-targets/providers/colab/runtimes/bad!endpoint/stop", json={"confirm": True})).status_code == 400

        # Nonterminal running job -> 409; cancelled job with unreleased shared claim -> 409.
        async with factory() as session:
            session.add(Job(id="job-1", name="job-1", model_id="boltz2", mode="predict", params={}, status="running", queue_status="running", execution_target_id=target_key))
            await session.commit()
        assert (await client.post(f"/api/execution-targets/providers/colab/runtimes/{endpoint}/stop", json={"confirm": True})).status_code == 409

        async with factory() as session:
            j = await session.get(Job, "job-1")
            j.status = j.queue_status = "cancelled"
            j.provenance = {"remote_execution_assignment": {"policy": "vram_packing", "lease_id": "l1", "execution_target_id": target_key, "root_job_id": "job-1", "gpu_indices": [0]}}
            await session.commit()
        assert (await client.post(f"/api/execution-targets/providers/colab/runtimes/{endpoint}/stop", json={"confirm": True})).status_code == 409

        # Active result pull (returning) & diagnostic pull ALWAYS blocked even with force=True.
        async with factory() as session:
            j = await session.get(Job, "job-1")
            j.status, j.queue_status, j.awaiting_stage, j.remote_state, j.provenance = "awaiting_input", "completed", "remote_results", "returning", {}
            await session.commit()
        assert (await client.post(f"/api/execution-targets/providers/colab/runtimes/{endpoint}/stop", json={"confirm": True, "force": True})).status_code == 409

        async with factory() as session:
            j = await session.get(Job, "job-1")
            j.status, j.remote_state, j.awaiting_stage, j.provenance = "failed", "failed", None, {"remote_diagnostics": {"state": "returning"}}
            await session.commit()
        assert (await client.post(f"/api/execution-targets/providers/colab/runtimes/{endpoint}/stop", json={"confirm": True, "force": True})).status_code == 409

        # Unpulled results -> blocked without force, probing & active preload blocked even with force=True.
        async with factory() as session:
            j = await session.get(Job, "job-1")
            j.status, j.awaiting_stage, j.remote_state, j.provenance = "awaiting_input", "remote_results", "results_available", {}
            await session.commit()
        assert (await client.post(f"/api/execution-targets/providers/colab/runtimes/{endpoint}/stop", json={"confirm": True, "force": False})).status_code == 409

        async with factory() as session:
            row = await session.get(ExecutionTarget, target_key)
            row.state = "probing"
            await session.commit()
        assert (await client.post(f"/api/execution-targets/providers/colab/runtimes/{endpoint}/stop", json={"confirm": True, "force": True})).status_code == 409

        async with factory() as session:
            row = await session.get(ExecutionTarget, target_key)
            row.state = "ready"
            row.provider_metadata = {**row.provider_metadata, "preload": {"phase": "transferring", "operation_id": "op-1"}}
            await session.commit()
        assert (await client.post(f"/api/execution-targets/providers/colab/runtimes/{endpoint}/stop", json={"confirm": True, "force": True})).status_code == 409
        assert stop_calls == []

        # Clear active preload -> force=True succeeds, fences DB inactive BEFORE stop_runtime, and cleans up.
        async with factory() as session:
            row = await session.get(ExecutionTarget, target_key)
            row.provider_metadata = {**row.provider_metadata, "preload": {"phase": "source_download_ready", "operation_id": "op-1"}}
            await session.commit()
        r_ok = await client.post(f"/api/execution-targets/providers/colab/runtimes/{endpoint}/stop", json={"confirm": True, "force": True})
        assert r_ok.status_code == 200 and r_ok.json() == {"stopped": True, "endpoint": endpoint, "target_id": target_key}
        assert observed_db_during_stop == [(False, "inactive")]
        assert stop_calls == [endpoint] and closed_masters == [endpoint]
        assert pruned_keys == [(f"colab.{endpoint}", 22)] and removed_creds == [endpoint]

    async with factory() as session:
        row = await session.get(ExecutionTarget, target_key)
        assert not row.active and row.state == "inactive"
        assert row.provider_metadata["inventory"]["present"] is False
        assert row.provider_metadata["partition"] == preserved_partition
        assert row.provider_metadata["preload"]["operation_id"] == "op-1"

    # Upstream 503 failure maps to 503 and NEVER leaves active=True, state='ready'.
    ep_err = "m-s-stop503"
    async with factory() as session:
        session.add(_make_colab_target(ep_err))
        await session.commit()

    async def failing_stop(_ep: str):
        raise colab.ColabInventoryError("Colab runtime stop failed with HTTP 503")

    monkeypatch.setattr(colab, "stop_runtime", failing_stop)
    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url="http://test") as client:
        assert (await client.post(f"/api/execution-targets/providers/colab/runtimes/{ep_err}/stop", json={"confirm": True})).status_code == 503
    async with factory() as session:
        row = await session.get(ExecutionTarget, f"colab:{ep_err}")
        assert not row.active and row.state == "inactive" and "503" in (row.last_error or "")


@pytest.mark.asyncio
async def test_patch_partition_atomic_no_orm_load_partial_merge_and_validation(db_factory, request):
    factory, _ = db_factory
    endpoint = "m-s-part1"
    target_key = f"colab:{endpoint}"
    async with factory() as session:
        session.add(_make_colab_target(
            endpoint,
            extra_metadata={
                "setup": {"phase": "ready", "message": "ok", "started_at": "2026-11-29T00:00:00", "updated_at": "2026-11-29T00:00:01"},
                "preload": {
                    "operation_id": "op-keep", "phase": "source_download_ready", "sequence": 1,
                    "source_revision": "a" * 40, "source_tree": "b" * 40, "request_sha256": "c" * 64,
                    "message": "ready", "started_at": "2026-11-29T00:00:00", "updated_at": "2026-11-29T00:00:01", "artifacts": [],
                },
            },
        ))
        await session.commit()

    def forbid_load(_target, _context):
        pytest.fail("Compact status / partition patch loaded full ExecutionTarget ORM object")

    event.listen(ExecutionTarget, "load", forbid_load)
    request.addfinalizer(lambda: event.contains(ExecutionTarget, "load", forbid_load) and event.remove(ExecutionTarget, "load", forbid_load))

    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url="http://test") as client:
        assert (await client.patch("/api/execution-targets/colab:missing/partition", json={"max_vram_mb": 16000})).status_code == 404

        r_full = await client.patch(
            f"/api/execution-targets/{target_key}/partition",
            json={"max_vram_mb": 24576, "reserved_vram_mb": 4096, "max_concurrent_jobs": 2, "target_vram_fill": 0.85},
        )
        assert r_full.status_code == 200
        assert r_full.json()["setup"]["phase"] == "ready" and r_full.json()["preload"]["operation_id"] == "op-keep"

        # True partial merge updates only max_vram_mb; invalid merged bounds return 422; null resets reserved_vram_mb to 0.
        r_partial = await client.patch(f"/api/execution-targets/{target_key}/partition", json={"max_vram_mb": 20000})
        assert r_partial.status_code == 200 and r_partial.json()["capabilities"]["scheduling"]["partition"] == {
            "max_vram_mb": 20000, "reserved_vram_mb": 4096, "max_concurrent_jobs": 2, "target_vram_fill": 0.85,
        }
        assert (await client.patch(f"/api/execution-targets/{target_key}/partition", json={"max_vram_mb": 4096})).status_code == 422
        assert (await client.patch(f"/api/execution-targets/{target_key}/partition", json={"max_vram_mb": 8000, "reserved_vram_mb": 9000})).status_code == 422

        r_reset = await client.patch(f"/api/execution-targets/{target_key}/partition", json={"reserved_vram_mb": None})
        expected = {"max_vram_mb": 20000, "reserved_vram_mb": 0, "max_concurrent_jobs": 2, "target_vram_fill": 0.85}
        assert r_reset.status_code == 200 and r_reset.json()["capabilities"]["scheduling"]["partition"] == expected
        assert (await client.get("/api/execution-targets")).json()[0]["capabilities"]["scheduling"]["partition"] == expected
        assert (await client.get(f"/api/execution-targets/{target_key}")).json()["capabilities"]["scheduling"]["partition"] == expected

    event.remove(ExecutionTarget, "load", forbid_load)
    async with factory() as session:
        row = await session.get(ExecutionTarget, target_key)
        assert row.provider_metadata["partition"] == expected and row.provider_metadata["preload"]["operation_id"] == "op-keep"


# ---------------------------------------------------------------------------
# 2. Atomic Refresh, Cross-Process Lock, Empty Inventory & Lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_refresh_colab_targets_atomic_json_set_lock_concurrent_upsert_and_vanished_cleanup(db_factory, monkeypatch):
    factory, _ = db_factory
    lock_entries: list[str] = []
    real_lock = targets._cross_process_inventory_lock

    @asynccontextmanager
    async def tracked_lock(session):
        lock_entries.append("enter")
        async with real_lock(session):
            yield

    monkeypatch.setattr(targets, "_cross_process_inventory_lock", tracked_lock)

    endpoint = "m-s-atomic1"
    target_key = f"colab:{endpoint}"
    inst = _discovered_colab(endpoint, accelerator="A100", machine_shape="hm", name="Custom A100")
    monkeypatch.setattr(colab, "create_runtime", lambda **_kw: asyncio.sleep(0, result=inst))

    closed_masters: list[str] = []
    removed_creds: list[str] = []
    monkeypatch.setattr(colab_proxy_bridge.colab_control_master, "close_master", lambda ep: (closed_masters.append(ep), asyncio.sleep(0))[1])
    monkeypatch.setattr(colab, "remove_proxy_credentials", lambda ep: removed_creds.append(ep))

    preserved_partition = {"max_vram_mb": 32000, "reserved_vram_mb": 2048, "max_concurrent_jobs": 1, "target_vram_fill": 0.8}
    preserved_setup = {"phase": "ready", "message": "Ready", "started_at": "2026-11-29T01:00:00", "updated_at": "2026-11-29T01:05:00"}
    preserved_preload = {"operation_id": "op-99", "phase": "source_download_ready", "artifacts": []}

    async with factory() as session:
        await targets.create_colab_runtime(session, ColabCreateRuntimeRequest(gpu="A100", high_mem=True, name="Custom A100", confirm=True))
        assert len(lock_entries) == 1
        row = await session.get(ExecutionTarget, target_key)
        row.active, row.state = True, "ready"
        row.capabilities = {**row.capabilities, "readiness": {"architecture": "x86_64"}}
        row.provider_metadata = {
            **row.provider_metadata,
            "partition": preserved_partition,
            "setup": preserved_setup,
            "preload": preserved_preload,
            "dismissed_from_list": True,
        }
        await session.commit()

    # Refresh omitting name & machine_shape clears dismissal while preserving name, shape, partition, setup, preload & readiness.
    inst_omits = _discovered_colab(endpoint, accelerator="A100", machine_shape=None, name=None)
    monkeypatch.setattr(
        colab,
        "list_owned_instances",
        lambda: asyncio.sleep(0, result=ExecutionTargetInventoryResponse(provider="colab", available=True, credential_configured=True, message="ok", instances=[inst_omits])),
    )
    async with factory() as session:
        await targets.refresh_colab_targets(session)
        assert len(lock_entries) == 2
        row = await session.get(ExecutionTarget, target_key)
        assert row.active and row.state == "ready" and row.name == "Custom A100"
        assert "dismissed_from_list" not in row.provider_metadata
        assert row.capabilities["machine_shape"] == "hm" and row.capabilities["readiness"]["architecture"] == "x86_64"
        assert row.provider_metadata["partition"] == preserved_partition
        assert row.provider_metadata["setup"] == preserved_setup and row.provider_metadata["preload"] == preserved_preload

    # Invalidate patches only $.inventory.status without clobbering sibling keys.
    async with factory() as session:
        await targets.invalidate_colab_inventory(session)
        row = await session.get(ExecutionTarget, target_key)
        assert row.provider_metadata["inventory"]["status"] == "unknown"
        assert row.provider_metadata["partition"] == preserved_partition

    # Vanished runtime marks inactive/present=False, preserves sibling keys, closes ControlMaster, and removes creds.
    monkeypatch.setattr(
        colab,
        "list_owned_instances",
        lambda: asyncio.sleep(0, result=ExecutionTargetInventoryResponse(provider="colab", available=True, credential_configured=True, message="empty", instances=[])),
    )
    async with factory() as session:
        await targets.refresh_colab_targets(session)
        row = await session.get(ExecutionTarget, target_key)
        assert not row.active and row.state == "inactive" and row.provider_metadata["inventory"]["present"] is False
        assert row.provider_metadata["partition"] == preserved_partition and row.provider_metadata["preload"] == preserved_preload
        assert closed_masters == [endpoint] and removed_creds == [endpoint]

    # Concurrent INSERT IntegrityError in _upsert_colab_target falls back cleanly to UPDATE.
    inst_race = _discovered_colab("m-s-race-upsert", accelerator="L4", machine_shape="hm", name="Race L4")
    async with factory() as session:
        orig_commit = session.commit
        triggered = False

        async def racing_commit():
            nonlocal triggered
            if not triggered:
                triggered = True
                async with factory() as competitor:
                    await targets._upsert_colab_target(competitor, inst_race, datetime.utcnow())
                raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))
            return await orig_commit()

        monkeypatch.setattr(session, "commit", racing_commit)
        assert await targets._upsert_colab_target(session, inst_race, datetime.utcnow()) == "colab:m-s-race-upsert"
        assert triggered is True


@pytest.mark.asyncio
async def test_cross_process_empty_inventory_avoids_503_expiry_and_stale_global_invalidation(
    db_factory, _isolate_state, monkeypatch
):
    factory, _ = db_factory
    state_file = _isolate_state / "remote_inventory_state.json"

    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url="http://test") as client:
        assert (await client.get("/api/execution-targets")).status_code == 503

    monkeypatch.setattr(
        colab,
        "list_owned_instances",
        lambda: asyncio.sleep(0, result=ExecutionTargetInventoryResponse(provider="colab", available=True, credential_configured=True, message="empty", instances=[])),
    )
    monkeypatch.setattr(
        targets,
        "list_owned_instances",
        lambda: asyncio.sleep(0, result=ExecutionTargetInventoryResponse(provider="vast", available=True, credential_configured=True, message="empty", instances=[])),
    )

    # Worker refreshes empty Colab inventory; separate API process (cleared globals) sees 200 [].
    async with factory() as session:
        await targets.refresh_colab_targets(session)
    assert state_file.is_file()
    targets._empty_inventory_checked_at = None
    targets._colab_empty_inventory_checked_at = None
    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url="http://test") as client:
        ok = await client.get("/api/execution-targets")
        assert ok.status_code == 200 and ok.json() == []

    # Expired persisted timestamp (>120s) fails closed with 503.
    expired_iso = (datetime.utcnow() - timedelta(seconds=targets.INVENTORY_MAX_AGE_SECONDS + 30)).isoformat()
    state_file.write_text(json.dumps({"version": 1, "providers": {"colab": {"empty_checked_at": expired_iso}}}), encoding="utf-8")
    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url="http://test") as client:
        assert (await client.get("/api/execution-targets")).status_code == 503

    # Cross-process invalidation cannot be bypassed by stale in-memory globals for either Vast or Colab.
    async with factory() as session:
        await targets.refresh_vast_targets(session)
        stale_vast = targets._empty_inventory_checked_at
        assert await targets.list_targets(session) == [] and stale_vast is not None
        await targets.invalidate_vast_inventory(session)
        targets._empty_inventory_checked_at = stale_vast
        with pytest.raises(targets.ExecutionTargetError, match="unknown or expired"):
            await targets.list_targets(session)

        targets._empty_inventory_checked_at = None
        await targets.refresh_colab_targets(session)
        stale_colab = targets._colab_empty_inventory_checked_at
        assert await targets.list_targets(session) == [] and stale_colab is not None
        await targets.invalidate_colab_inventory(session)
        targets._colab_empty_inventory_checked_at = stale_colab
        with pytest.raises(targets.ExecutionTargetError, match="unknown or expired"):
            await targets.list_targets(session)


@pytest.mark.asyncio
async def test_colab_activation_deactivation_preserves_metadata_backfills_gpu_count_and_closes_master(
    db_factory, monkeypatch
):
    factory, _ = db_factory
    endpoint = "m-s-act1"
    target_key = f"colab:{endpoint}"

    async with factory() as session:
        session.add(_make_colab_target(
            endpoint,
            state="discovered",
            active=False,
            accelerator="T4",
            machine_shape="hm",
            gpu_count=0,
            partition={"max_vram_mb": 12000, "reserved_vram_mb": 1024, "max_concurrent_jobs": 1, "target_vram_fill": 0.8},
        ))
        await session.commit()

    omitting_instance = _discovered_colab(endpoint, accelerator="T4", machine_shape=None, name=None, gpu_count=0, gpu_vram_mb=15360)
    refresh_count = 0

    async def fake_colab_list():
        nonlocal refresh_count
        refresh_count += 1
        return ExecutionTargetInventoryResponse(provider="colab", available=True, credential_configured=True, message="ok", instances=[omitting_instance])

    captured_conns: list[transport.RemoteConnection] = []
    closed_masters: list[str] = []

    async def fake_capture(conn: transport.RemoteConnection):
        captured_conns.append(conn)
        return f"colab.{endpoint} ssh-ed25519 AAAA", "a" * 64

    async def fake_run_remote(conn: transport.RemoteConnection, command: list[str], **_kwargs):
        assert conn.provider == "colab" and conn.colab_endpoint == endpoint
        if command[:3] == ["sh", "-s", "--"]:
            return SimpleNamespace(stdout="BMS_ATTACHED\nBMS_TELEMETRY\n")
        if command[:4] == ["bash", "-s", "--", "install"]:
            # Simulate a 3-minute cold bootstrap aging inventory past 120s.
            async with factory() as other:
                row = await other.get(ExecutionTarget, target_key)
                row.provider_metadata = {
                    **row.provider_metadata,
                    "inventory": {**row.provider_metadata["inventory"], "checked_at": (datetime.utcnow() - timedelta(seconds=135)).isoformat()},
                }
                await other.commit()
        return SimpleNamespace(stdout="")

    manifest = {"selection": {"kind": "critical_runtime", "model_id": "worker"}}

    async def fake_helper(_conn, _req, fence):
        await fence()
        return {"boot_id": "colab-boot-act"}

    monkeypatch.setattr(colab, "list_owned_instances", fake_colab_list)
    monkeypatch.setattr(targets, "list_owned_instances", lambda: pytest.fail("Colab activation must not call Vast list"))
    monkeypatch.setattr(targets, "capture_host_key", lambda *_a, **_k: pytest.fail("Colab activation must dispatch via provider adapter"))
    monkeypatch.setattr(providers, "capture_target_host_key", fake_capture)
    monkeypatch.setattr(targets, "persist_host_key", lambda *_a: asyncio.sleep(0))
    monkeypatch.setattr(targets, "run_remote", fake_run_remote)
    monkeypatch.setattr(targets, "probe_readiness", lambda _c: asyncio.sleep(0, result={"architecture": "x86_64", "free_bytes": 50 * 1024**3, "gpus": ["0, GPU-0, Tesla T4, 15360"]}))
    monkeypatch.setattr(critical_runtime, "project_runtime", lambda *_a: (manifest, []))
    monkeypatch.setattr(critical_runtime, "runtime_binding", lambda *_a: {"release_sha256": "e" * 64})
    monkeypatch.setattr(cache, "_cache_artifacts", lambda *_a, **_k: asyncio.sleep(0))
    monkeypatch.setattr(managed_inventory, "helper_call", fake_helper)
    monkeypatch.setattr(managed_inventory, "activate_release", lambda *_a: asyncio.sleep(0, result=SimpleNamespace(critical=SimpleNamespace(observed={"backend": "udocker"}), model_dump=lambda **_k: {"state": "verified"})))
    monkeypatch.setattr(managed_inventory, "observe_releases", lambda *_a: asyncio.sleep(0, result=SimpleNamespace(boot_id="colab-boot-act", critical_runtime_ready=True, model_dump=lambda **_k: {"boot_id": "colab-boot-act"})))
    monkeypatch.setattr(colab_proxy_bridge.colab_control_master, "close_master", lambda ep: (closed_masters.append(ep), asyncio.sleep(0))[1])

    async with factory() as session:
        started = await targets.begin_activation(
            session, ExecutionTargetActivateRequest(provider="colab", provider_instance_id=endpoint, remote_root="/content/bms")
        )
        assert started.name == f"Custom {endpoint}" and started.capabilities.get("machine_shape") == "hm"
        assert started.capabilities["scheduling"]["partition"]["max_vram_mb"] == 12000

        ready = await targets.finish_activation(session, target_key)
        assert ready.state == "ready" and ready.active and ready.host_key_sha256 == "a" * 64
        assert refresh_count >= 2  # Proactive refresh fired after 135s install!
        assert ready.capabilities["gpu_count"] == 1
        assert ready.capabilities["scheduling"]["partition"]["max_vram_mb"] == 12000
        assert len(captured_conns) == 1 and captured_conns[0].colab_endpoint == endpoint

        deactivated = await targets.deactivate_target(session, target_key)
        assert not deactivated.active and deactivated.state == "inactive" and closed_masters == [endpoint]

    # HTTP /activate + RemoteHostKeyUnavailable uses provider pin check; cancel/error/recover close ControlMaster.
    ep_pin = "m-s-pin1"
    pin_checks: list[transport.RemoteConnection] = []
    monkeypatch.setattr(
        colab,
        "list_owned_instances",
        lambda: asyncio.sleep(0, result=ExecutionTargetInventoryResponse(provider="colab", available=True, credential_configured=True, message="ok", instances=[_discovered_colab(ep_pin, accelerator="T4", gpu_vram_mb=15360)])),
    )
    monkeypatch.setattr(providers, "capture_target_host_key", lambda _c: (_ for _ in ()).throw(transport.RemoteHostKeyUnavailable("unavailable")))
    monkeypatch.setattr(providers, "target_host_key_is_pinned", lambda c: (pin_checks.append(c), asyncio.sleep(0, result=True))[1])

    closed_masters.clear()
    app = _make_app(factory)
    controller = targets.AttachmentController(factory)
    app.state.attachment_controller = controller
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post("/api/execution-targets/activate", json={"provider": "colab", "provider_instance_id": ep_pin, "remote_root": "/content/bms"})
            assert resp.status_code == 202 and resp.json()["id"] == f"colab:{ep_pin}"
        await asyncio.gather(*list(controller.tasks.values()), return_exceptions=True)
        assert len(pin_checks) == 1 and pin_checks[0].colab_endpoint == ep_pin

        ep_cancel = "m-s-cancel1"
        async with factory() as session:
            session.add(_make_colab_target(ep_cancel, state="probing", active=False, extra_metadata={"setup": {"phase": "checking", "message": "ok", "started_at": "2026-11-30T00:00:00", "updated_at": "2026-11-30T00:00:00"}}))
            await session.commit()

        async def cancel_capture(_conn):
            raise asyncio.CancelledError()

        closed_masters.clear()
        monkeypatch.setattr(providers, "capture_target_host_key", cancel_capture)
        async with factory() as session:
            with pytest.raises(asyncio.CancelledError):
                await targets.finish_activation(session, f"colab:{ep_cancel}")
        assert closed_masters == [ep_cancel]

        closed_masters.clear()
        await controller.recover()
        assert closed_masters == [ep_cancel]
    finally:
        await controller.close()


@pytest.mark.asyncio
async def test_target_snapshot_preserves_colab_provider_for_preload_and_refresh_inventory(db_factory, monkeypatch):
    factory, _ = db_factory
    endpoint = "m-s-preload1"
    target_key = f"colab:{endpoint}"

    async with factory() as session:
        session.add(_make_colab_target(endpoint))
        session.add(Job(id="recipe-colab", name="recipe-colab", model_id="boltz2", mode="predict", params={"science": 42}, status="completed", queue_status="completed", output_dir="/managed/results/recipe-colab"))
        await session.commit()
        snap = preloading.TargetSnapshot.capture(await session.get(ExecutionTarget, target_key))
        assert snap.provider == "colab" and snap.provider_instance_id == endpoint
        conn = transport.RemoteConnection.from_target(snap)
        assert conn.provider == "colab" and conn.colab_endpoint == endpoint

    monkeypatch.setattr(preloading, "current_source_identity", lambda: ("a" * 40, "b" * 40))

    def fake_compile(_job, *, native_invocations=None):
        inv = NativeInvocation.capture(
            model_id="boltz2", mode="predict", command=("nextflow", "--saved", "42"),
            requested={"science": 42}, effective={"science": 42}, native_parameters={"science": 42},
            entrypoint="test.nf", generated_inputs=(GeneratedInput("inputs/gen.json", b"{}"),),
        )
        inv = inv.__class__(**{**inv.__dict__, "source_identity": SourceIdentity("a" * 40, "b" * 40)})
        if native_invocations is not None:
            native_invocations.append(inv)
        return list(inv.command)

    monkeypatch.setattr(preloading, "compile_recipe", fake_compile)
    seen_prewarm: list[transport.RemoteConnection] = []
    seen_refresh: list[transport.RemoteConnection] = []

    async def fake_prewarm(**kwargs):
        seen_prewarm.append(kwargs["connection"])
        return {"source_revision": "a" * 40, "source_tree": "b" * 40, "artifacts": []}

    async def fake_observe(connection, _manifests, fence):
        seen_refresh.append(connection)
        await fence()
        return SimpleNamespace(boot_id="colab-boot-1", model_dump=lambda **_k: {"boot_id": "colab-boot-1", "observed_at": datetime.utcnow().isoformat()})

    monkeypatch.setattr(managed_inventory, "observe_releases", fake_observe)
    monkeypatch.setattr(managed_inventory, "project_inventory", lambda _t: {"ok": True})

    controller = preloading.PreloadController(factory, prewarm=fake_prewarm)
    async with factory() as session:
        await controller.start(session, target_key, PreloadRequest(job_id="recipe-colab"))
    await asyncio.gather(*list(controller.tasks.values()))
    async with factory() as session:
        assert await controller.refresh_inventory(session, target_key) == {"ok": True}
    assert len(seen_prewarm) == 1 and seen_prewarm[0].colab_endpoint == endpoint
    assert len(seen_refresh) == 1 and seen_refresh[0].colab_endpoint == endpoint


@pytest.mark.asyncio
async def test_prove_pull_endpoint_supports_colab_and_rejects_drift(db_factory, monkeypatch):
    factory, _ = db_factory
    endpoint = "m-s-pull1"
    target_key = f"colab:{endpoint}"
    host = f"8080-{endpoint}.prod.colab.dev"
    receipt = {
        "attempt_id": "att-colab-1", "execution_target_id": target_key, "provider": "colab",
        "provider_instance_id": endpoint, "ssh_host": host, "ssh_port": 443, "ssh_username": "root",
        "source_revision": "1" * 40, "source_tree": "2" * 40, "execution_envelope_sha256": "3" * 64,
    }
    async with factory() as session:
        session.add(_make_colab_target(endpoint))
        session.add(Job(
            id="job-pull-colab", name="job-pull-colab", model_id="boltz2", mode="predict", params={},
            status="running", queue_status="running", remote_state="returning", execution_target_id=target_key,
            remote_attempt_id="att-colab-1", nextflow_run_id="remote:att-colab-1",
            execution_source_revision="1" * 40, execution_source_tree="2" * 40, execution_bundle_sha256="3" * 64,
            provenance={"remote_execution_receipt": receipt},
        ))
        await session.commit()

    verified_conns: list[transport.RemoteConnection] = []
    monkeypatch.setattr(colab, "get_owned_instance", lambda ep: asyncio.sleep(0, result=_discovered_colab(ep, host=host, port=443)))
    monkeypatch.setattr(executor, "_verify_remote_runner", lambda c, _t: (verified_conns.append(c), asyncio.sleep(0))[1])
    async with factory() as session:
        await executor._prove_pull_endpoint(session, await session.get(Job, "job-pull-colab"))
    assert len(verified_conns) == 1 and verified_conns[0].colab_endpoint == endpoint

    monkeypatch.setattr(colab, "get_owned_instance", lambda ep: asyncio.sleep(0, result=_discovered_colab(ep, host="other-proxy.prod.colab.dev", port=443)))
    monkeypatch.setattr(executor, "_verify_remote_runner", lambda *_a: pytest.fail("must not verify after drift"))
    async with factory() as session:
        with pytest.raises(executor.RemoteExecutionError, match="endpoint"):
            await executor._prove_pull_endpoint(session, await session.get(Job, "job-pull-colab"))


@pytest.mark.asyncio
async def test_worker_runtime_colab_inventory_refresh_and_late_credentials(db_factory, tmp_path: Path, monkeypatch):
    import worker as bms_worker

    factory, _ = db_factory

    # 1. WorkerRuntime starts colab-inventory-refresh unconditionally (configured & unconfigured) and closes masters on stop.
    for configured in (True, False):
        colab_started = asyncio.Event()
        colab_cancelled = asyncio.Event()
        invalidated_colab: list[bool] = []
        closed_all: list[bool] = []

        class _DummyWorker:
            async def start(self):
                pass

            async def stop(self):
                pass

        async def _slow_poll(_sf, _stop):
            await asyncio.sleep(60)

        async def _tracked_colab_poll(_sf, stop_event):
            colab_started.set()
            try:
                await stop_event.wait()
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                colab_cancelled.set()
                raise

        monkeypatch.setattr(bms_worker, "_worker_lock_path", lambda: tmp_path / f".worker-{configured}.lock")
        monkeypatch.setattr(bms_worker.catalog_authority, "require", lambda: None)
        monkeypatch.setattr(bms_worker, "init_db", lambda: asyncio.sleep(0))
        monkeypatch.setattr(bms_worker, "init_experiment_db", lambda: asyncio.sleep(0))
        monkeypatch.setattr(bms_worker, "async_session", factory)
        monkeypatch.setattr(bms_worker, "install_feature_enabled", lambda _k: False)
        monkeypatch.setattr(bms_worker, "workflow_launches_allowed", lambda: False)
        monkeypatch.setattr(bms_worker, "invalidate_vast_inventory", lambda _s: asyncio.sleep(0))
        monkeypatch.setattr(bms_worker, "invalidate_colab_inventory", lambda _s: (invalidated_colab.append(True), asyncio.sleep(0))[1])
        monkeypatch.setattr(bms_worker, "run_vast_inventory_refresh", _slow_poll)
        monkeypatch.setattr(bms_worker, "run_colab_inventory_refresh", _tracked_colab_poll)
        monkeypatch.setattr(bms_worker.remote_telemetry, "run", _slow_poll)
        monkeypatch.setattr(bms_worker.colab_client, "is_configured", lambda c=configured: c)
        monkeypatch.setattr(bms_worker.colab_control_master, "close_all", lambda: (closed_all.append(True), asyncio.sleep(0))[1])
        monkeypatch.setattr(bms_worker, "ExternalImportWorker", lambda *a, **k: _DummyWorker())
        monkeypatch.setattr(bms_worker, "AnalysisWorker", lambda *a, **k: _DummyWorker())

        rt = bms_worker.WorkerRuntime(acquire_lock=True)
        await rt.start()
        try:
            assert rt._colab_inventory_task is not None and rt._colab_inventory_task.get_name() == "colab-inventory-refresh"
            await asyncio.wait_for(colab_started.wait(), timeout=2.0)
            assert bool(invalidated_colab) is configured
        finally:
            await asyncio.wait_for(rt.stop(), timeout=2.0)
        assert rt._colab_inventory_task is None and colab_cancelled.is_set() and closed_all == [True]

    # 2. run_colab_inventory_refresh skips while unconfigured, picks up late credentials, invalidates on outage, then recovers.
    endpoint = "m-s-loop1"
    async with factory() as session:
        session.add(_make_colab_target(endpoint, partition={"max_vram_mb": 16000, "reserved_vram_mb": 1024, "max_concurrent_jobs": 1, "target_vram_fill": 0.8}))
        await session.commit()

    configured_flag = [False]
    calls = 0

    async def fake_list():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise colab.ColabInventoryError("temporary outage")
        return ExecutionTargetInventoryResponse(
            provider="colab", available=True, credential_configured=True, message="ok",
            instances=[_discovered_colab(endpoint, accelerator="H100", machine_shape="hm")],
        )

    monkeypatch.setattr(colab, "is_configured", lambda: configured_flag[0])
    monkeypatch.setattr(colab, "list_owned_instances", fake_list)
    stop = asyncio.Event()
    delays: list[int] = []

    async def fake_wait(seconds: int):
        delays.append(seconds)
        if len(delays) == 1:
            assert calls == 0
            configured_flag[0] = True
        elif len(delays) == 2:
            async with factory() as check:
                row = await check.get(ExecutionTarget, f"colab:{endpoint}")
                assert row.provider_metadata["inventory"]["status"] == "unknown"
                assert row.provider_metadata["partition"]["max_vram_mb"] == 16000
        elif len(delays) == 3:
            stop.set()

    await targets.run_colab_inventory_refresh(factory, stop, wait=fake_wait)
    assert delays == [60, 60, 60] and calls == 2
    async with factory() as check:
        row = await check.get(ExecutionTarget, f"colab:{endpoint}")
        assert row.provider_metadata["inventory"]["status"] == "complete" and row.provider_metadata["partition"]["max_vram_mb"] == 16000


# ---------------------------------------------------------------------------
# 3. GPU Partitioning, Non-Double-Counting, Nanopore Headroom & Concurrency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_extract_partition_policy_and_max_concurrent_jobs_gpu_and_cpu(db_factory, monkeypatch):
    defaults = {"max_vram_mb": None, "reserved_vram_mb": 0, "max_concurrent_jobs": None, "target_vram_fill": None}
    for raw in (None, {}, {"partition": None}, {"partition": "bad"}, {"partition": {"max_vram_mb": True, "reserved_vram_mb": -5, "max_concurrent_jobs": 0, "target_vram_fill": float("nan")}}):
        assert extract_partition_policy(raw) == defaults
    assert extract_partition_policy({"partition": {"max_vram_mb": "24000", "reserved_vram_mb": 4096, "max_concurrent_jobs": 2, "target_vram_fill": 0.85}}) == {
        "max_vram_mb": 24000, "reserved_vram_mb": 4096, "max_concurrent_jobs": 2, "target_vram_fill": 0.85,
    }
    assert extract_partition_policy({"partition": {"target_vram_fill": 1.5}})["target_vram_fill"] == 0.99
    assert extract_partition_policy({"partition": {"target_vram_fill": 0.01}})["target_vram_fill"] == 0.05

    factory, tmp_path = db_factory
    _set_scheduler_config(monkeypatch)
    monkeypatch.setattr(targets, "remote_target_telemetry", lambda _t: asyncio.sleep(0, result=_gpu_telemetry(memory_total_mb=40960)))

    async with factory() as s:
        s.add(_make_colab_target("uncapped", partition=None))
        s.add(_make_colab_target("capped", partition={"max_concurrent_jobs": 2}))
        s.add(_make_colab_target("cpu-cap", partition={"max_concurrent_jobs": 1}))
        for i in range(1, 5):
            s.add(_make_job(f"u-{i}", target_id="colab:uncapped", vram_estimate_mb=6000, output_dir=str(tmp_path / f"u-{i}")))
        for i in range(1, 4):
            s.add(_make_job(f"c-{i}", target_id="colab:capped", vram_estimate_mb=6000, output_dir=str(tmp_path / f"c-{i}")))
        s.add(_make_job("cpu-1", target_id="colab:cpu-cap", vram_estimate_mb=0, output_dir=str(tmp_path / "cpu-1")))
        s.add(_make_job("cpu-2", target_id="colab:cpu-cap", vram_estimate_mb=0, output_dir=str(tmp_path / "cpu-2")))
        await s.commit()

    async with factory() as s:
        for i in range(1, 5):
            assert await _claim_remote_job(s, await s.get(Job, f"u-{i}"), gpu_id=0, vram_estimate_mb=6000) is not None
        assert await _claim_remote_job(s, await s.get(Job, "c-1"), gpu_id=0, vram_estimate_mb=6000) is not None
        assert await _claim_remote_job(s, await s.get(Job, "c-2"), gpu_id=0, vram_estimate_mb=6000) is not None
        assert await _claim_remote_job(s, await s.get(Job, "c-3"), gpu_id=0, vram_estimate_mb=6000) is None
        assert await _claim_remote_job(s, await s.get(Job, "cpu-1"), gpu_id=None, vram_estimate_mb=0) is not None
        assert await _claim_remote_job(s, await s.get(Job, "cpu-2"), gpu_id=None, vram_estimate_mb=0) is None


@pytest.mark.asyncio
async def test_vram_partitioning_non_double_counting_max_vram_auto_pack_and_fill_override(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    _set_scheduler_config(monkeypatch, fill=0.90, margin=0)
    observed = {"used": 6000, "procs": [], "gpu_count": 1}

    async def fake_tel(_target):
        return _gpu_telemetry(memory_total_mb=40000, memory_used_mb=observed["used"], gpu_count=observed["gpu_count"], gpu_processes=observed["procs"])

    monkeypatch.setattr(targets, "remote_target_telemetry", fake_tel)

    async with factory() as s:
        # 1. reserved_vram_mb non-double-counting (notebook + attributed BMS + unattributed BMS).
        s.add(_make_colab_target("nb", partition={"reserved_vram_mb": 10000}))
        s.add(_make_colab_target("unattr", partition={"reserved_vram_mb": 4000}))
        s.add(_make_colab_target("cap", partition={"max_vram_mb": 16000}))
        s.add(_make_colab_target("dual", gpu_count=2, partition={"max_vram_mb": 12000}))
        s.add(_make_colab_target("fill", partition={"target_vram_fill": 0.50}))
        s.add(_make_colab_target("free", partition=None))
        s.add_all([
            _make_job("nb-over", target_id="colab:nb", vram_estimate_mb=27000, output_dir=str(tmp_path / "nb-over")),
            _make_job("nb-fit", target_id="colab:nb", vram_estimate_mb=26000, output_dir=str(tmp_path / "nb-fit")),
            _make_job("nb-extra", target_id="colab:nb", vram_estimate_mb=1000, output_dir=str(tmp_path / "nb-extra")),
            _make_job("nb-big2", target_id="colab:nb", vram_estimate_mb=23000, output_dir=str(tmp_path / "nb-big2")),
            _make_job("nb-fit2", target_id="colab:nb", vram_estimate_mb=22000, output_dir=str(tmp_path / "nb-fit2")),
            _make_job("cap-1", target_id="colab:cap", vram_estimate_mb=10000, output_dir=str(tmp_path / "cap-1")),
            _make_job("cap-over", target_id="colab:cap", vram_estimate_mb=7000, output_dir=str(tmp_path / "cap-over")),
            _make_job("cap-fit", target_id="colab:cap", vram_estimate_mb=6000, output_dir=str(tmp_path / "cap-fit")),
            _make_job("cap-phys-over", target_id="colab:cap", vram_estimate_mb=10000, output_dir=str(tmp_path / "cap-p1")),
            _make_job("cap-phys-fit", target_id="colab:cap", vram_estimate_mb=6000, output_dir=str(tmp_path / "cap-p2")),
            _make_job("d-1", target_id="colab:dual", vram_estimate_mb=10000, output_dir=str(tmp_path / "d-1")),
            _make_job("d-2", target_id="colab:dual", vram_estimate_mb=10000, output_dir=str(tmp_path / "d-2")),
            _make_job("d-3", target_id="colab:dual", vram_estimate_mb=4000, output_dir=str(tmp_path / "d-3")),
            _make_job("f-over", target_id="colab:fill", vram_estimate_mb=21000, output_dir=str(tmp_path / "f-over")),
            _make_job("f-fit", target_id="colab:fill", vram_estimate_mb=20000, output_dir=str(tmp_path / "f-fit")),
            _make_job("free-a", target_id="colab:free", vram_estimate_mb=16000, output_dir=str(tmp_path / "free-a")),
            _make_job("free-b", target_id="colab:free", vram_estimate_mb=16000, output_dir=str(tmp_path / "free-b")),
        ])
        # Unattributed running BMS job (12000 MB reserved, 10000 MB observed with empty gpu_processes)
        running_unattr = _make_job("u-run", target_id="colab:unattr", vram_estimate_mb=12000, output_dir=str(tmp_path / "u-run"))
        running_unattr.status = running_unattr.queue_status = "running"
        running_unattr.assigned_gpu = 0
        running_unattr.provenance = {
            "remote_execution_assignment": {
                "policy": "vram_packing", "lease_id": "lease-u1", "execution_target_id": "colab:unattr",
                "root_job_id": "u-run", "gpu_indices": [0],
                "admission_snapshot": {"required_per_gpu_mb": 12000, "devices": [{"gpu_index": 0, "gpu_uuid": "GPU-0"}]},
            }
        }
        s.add_all([running_unattr, _make_job("u-cand", target_id="colab:unattr", vram_estimate_mb=20000, output_dir=str(tmp_path / "u-cand"))])
        await s.commit()

    # Case A: Notebook uses 6000 < 10000 reserved -> effective_non_bms = max(6000, 10000) = 10000; 26000 fits, 27000 rejected.
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "nb-over"), gpu_id=0, vram_estimate_mb=27000) is None
        j1 = await s.get(Job, "nb-fit")
        assert await _claim_remote_job(s, j1, gpu_id=0, vram_estimate_mb=26000) is not None
        j1.queue_status, j1.remote_attempt_id = "running", "att-1"
        j1.provenance = {**j1.provenance, "remote_execution_receipt": {"boot_id": "colab-boot-1", "generation": 0}}
        await s.commit()

    # Case B: Attributed 16000 + shortfall 10000 + notebook reserve 10000 = 36000 -> even 1000 MB rejected.
    observed["used"] = 20000
    observed["procs"] = [{
        "gpu_uuid": "GPU-0", "memory_used_mb": 16000, "job_id": "nb-fit", "attempt_id": "att-1",
        "execution_target_id": "colab:nb", "boot_id": "colab-boot-1", "generation": 0, "continuation_lease_id": None,
    }]
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "nb-extra"), gpu_id=0, vram_estimate_mb=1000) is None
        j1 = await s.get(Job, "nb-fit")
        j1.provenance = {**j1.provenance, "remote_execution_assignment": {**j1.provenance["remote_execution_assignment"], "released_at": datetime.utcnow().isoformat() + "Z"}}
        await s.commit()

    # Case C: Notebook grows to 14000 (> 10000 reserved) -> 22000 fits, 23000 rejected.
    observed["used"], observed["procs"] = 14000, []
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "nb-big2"), gpu_id=0, vram_estimate_mb=23000) is None
        assert await _claim_remote_job(s, await s.get(Job, "nb-fit2"), gpu_id=0, vram_estimate_mb=22000) is not None

    # Case D: Unattributed BMS VRAM (udocker container) NOT double-counted: 4000 reserve + 12000 shortfall = 16000 -> 20000 fits!
    observed["used"] = 10000
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "u-cand"), gpu_id=0, vram_estimate_mb=20000) is not None

    # Case E: max_vram_mb enforces BMS cap AND physical headroom; fill override & multi-target independence work.
    observed["used"] = 0
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "cap-1"), gpu_id=0, vram_estimate_mb=10000) is not None
        assert await _claim_remote_job(s, await s.get(Job, "cap-over"), gpu_id=0, vram_estimate_mb=7000) is None
        assert await _claim_remote_job(s, await s.get(Job, "cap-fit"), gpu_id=0, vram_estimate_mb=6000) is not None
        for jid in ("cap-1", "cap-fit"):
            j = await s.get(Job, jid)
            j.provenance = {**j.provenance, "remote_execution_assignment": {**j.provenance["remote_execution_assignment"], "released_at": datetime.utcnow().isoformat() + "Z"}}
        await s.commit()
    observed["used"] = 30000  # Physical fillable = 36000 - 30000 = 6000 < BMS cap 16000
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "cap-phys-over"), gpu_id=0, vram_estimate_mb=10000) is None
        assert await _claim_remote_job(s, await s.get(Job, "cap-phys-fit"), gpu_id=0, vram_estimate_mb=6000) is not None

    observed["used"], observed["gpu_count"] = 0, 2
    async with factory() as s:
        d1, d2, d3 = await s.get(Job, "d-1"), await s.get(Job, "d-2"), await s.get(Job, "d-3")
        assert await _claim_remote_job(s, d1, gpu_id=0, vram_estimate_mb=10000) is not None and d1.assigned_gpu == 0
        assert await _claim_remote_job(s, d2, gpu_id=None, vram_estimate_mb=10000) is not None and d2.assigned_gpu == 1
        assert await _claim_remote_job(s, d3, gpu_id=None, vram_estimate_mb=4000) is None
        assert await _claim_remote_job(s, await s.get(Job, "f-over"), gpu_id=0, vram_estimate_mb=21000) is None
        assert await _claim_remote_job(s, await s.get(Job, "f-fit"), gpu_id=0, vram_estimate_mb=20000) is not None
        assert await _claim_remote_job(s, await s.get(Job, "free-a"), gpu_id=0, vram_estimate_mb=16000) is not None
        assert await _claim_remote_job(s, await s.get(Job, "free-b"), gpu_id=0, vram_estimate_mb=16000) is not None


@pytest.mark.asyncio
async def test_nanopore_vram_fraction_shortfall_partition_cap_physical_headroom_and_colab_binding(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    cfg = _set_scheduler_config(monkeypatch, fill=0.90, margin=0, nanopore_fraction=0.60)
    monkeypatch.setattr(bundle, "current_source_identity", lambda *_a, **_k: ("a" * 40, "b" * 40))

    observed = {"used": 0, "procs": []}
    monkeypatch.setattr(
        targets,
        "remote_target_telemetry",
        lambda _t: asyncio.sleep(0, result=_gpu_telemetry(memory_total_mb=81920, memory_used_mb=observed["used"], gpu_processes=observed["procs"])),
    )

    async with factory() as s:
        s.add(_make_colab_target("h100-full", accelerator="H100", gpu_vram_mb=81920))
        s.add(_make_colab_target("h100-part", accelerator="H100", gpu_vram_mb=81920, partition={"max_vram_mb": 40000, "reserved_vram_mb": 4096, "max_concurrent_jobs": 2, "target_vram_fill": 0.90}))
        s.add(_make_colab_target("h100-down", state="inactive", active=False))
        await s.commit()

    # 1. submission_target_fields binds both ONT nanopore & Boltz2 on ready Colab and rejects inactive Colab.
    async with factory() as s:
        fields = await targets.submission_target_fields(s, "colab:h100-part")
        assert fields == {"execution_target_id": "colab:h100-part", "execution_source_revision": "a" * 40, "execution_source_tree": "b" * 40}
        with pytest.raises(targets.ExecutionTargetError, match="active ready"):
            await targets.submission_target_fields(s, "colab:h100-down")

        s.add_all([
            _make_job("np-full-1", target_id="colab:h100-full", model_id="nanopore", vram_estimate_mb=12288, output_dir=str(tmp_path / "np1")),
            _make_job("np-full-2", target_id="colab:h100-full", model_id="nanopore", vram_estimate_mb=12288, output_dir=str(tmp_path / "np2")),
            _make_job("peer-big", target_id="colab:h100-full", vram_estimate_mb=30000, output_dir=str(tmp_path / "pb")),
            _make_job("peer-fit", target_id="colab:h100-full", vram_estimate_mb=20000, output_dir=str(tmp_path / "pf")),
            _make_job("peer-live-over", target_id="colab:h100-full", vram_estimate_mb=5000, output_dir=str(tmp_path / "plo")),
            _make_job("peer-live-fit", target_id="colab:h100-full", vram_estimate_mb=4000, output_dir=str(tmp_path / "plf")),
            _make_job("ont-part", target_id="colab:h100-part", model_id="nanopore", mode="basecall_dna", vram_estimate_mb=12288, output_dir=str(tmp_path / "op"), params={"workflow_id": "ont_basecall_dna"}),
            _make_job("boltz-over", target_id="colab:h100-part", model_id="boltz2", mode="predict", vram_estimate_mb=18000, output_dir=str(tmp_path / "bo")),
            _make_job("boltz-fit", target_id="colab:h100-part", model_id="boltz2", mode="predict", vram_estimate_mb=12000, output_dir=str(tmp_path / "bf")),
            _make_job("boltz-3rd", target_id="colab:h100-part", model_id="boltz2", mode="predict", vram_estimate_mb=2000, output_dir=str(tmp_path / "b3")),
        ])
        await s.commit()

    # 2. Full 80GB H100: 60% = 49152 MB; even with legacy 12288 snapshot, shortfall enforces 49152 MB floor + live attribution.
    async with factory() as s:
        np1 = await s.get(Job, "np-full-1")
        assert await _claim_remote_job(s, np1, gpu_id=0, vram_estimate_mb=12288) is not None
        assert np1.provenance["remote_execution_assignment"]["admission_snapshot"]["required_per_gpu_mb"] == int(81920 * 0.60)
        # Downgrade snapshot to simulate legacy claim -> shortfall floor still protects!
        np1.provenance = {**np1.provenance, "remote_execution_assignment": {**np1.provenance["remote_execution_assignment"], "admission_snapshot": {**np1.provenance["remote_execution_assignment"]["admission_snapshot"], "required_per_gpu_mb": 12288}}}
        await s.commit()

        assert await _claim_remote_job(s, await s.get(Job, "np-full-2"), gpu_id=0, vram_estimate_mb=12288) is None
        assert await _claim_remote_job(s, await s.get(Job, "peer-big"), gpu_id=0, vram_estimate_mb=30000) is None
        assert await _claim_remote_job(s, await s.get(Job, "peer-fit"), gpu_id=0, vram_estimate_mb=20000) is not None

        np1.queue_status, np1.remote_attempt_id = "running", "np-att-1"
        np1.provenance = {**np1.provenance, "remote_execution_receipt": {"boot_id": "colab-boot-1", "generation": 0}}
        await s.commit()

    observed["used"] = 20000
    observed["procs"] = [{
        "gpu_uuid": "GPU-0", "memory_used_mb": 20000, "job_id": "np-full-1", "attempt_id": "np-att-1",
        "execution_target_id": "colab:h100-full", "boot_id": "colab-boot-1", "generation": 0, "continuation_lease_id": None,
    }]
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "peer-live-over"), gpu_id=0, vram_estimate_mb=5000) is None
        assert await _claim_remote_job(s, await s.get(Job, "peer-live-fit"), gpu_id=0, vram_estimate_mb=4000) is not None

    # 3. Partitioned H100 (max_vram_mb=40000, max_concurrent_jobs=2): ONT gets 24000 MB, Boltz2 12000 fits, 18000 & 3rd blocked.
    observed["used"], observed["procs"] = 0, []
    async with factory() as s:
        ont = await s.get(Job, "ont-part")
        assert await _claim_remote_job(s, ont, gpu_id=0, vram_estimate_mb=12288) is not None
        assert ont.provenance["remote_execution_assignment"]["admission_snapshot"]["required_per_gpu_mb"] == 24000
        t_part = await s.get(ExecutionTarget, "colab:h100-part")
        assert await _reserve_remote_capacity(s, await s.get(Job, "boltz-over"), t_part, vram_estimate_mb=18000, gpu_ids=[0]) is None
        await s.rollback()
        assert await _claim_remote_job(s, await s.get(Job, "boltz-fit"), gpu_id=0, vram_estimate_mb=12000) is not None
        assert await _reserve_remote_capacity(s, await s.get(Job, "boltz-3rd"), await s.get(ExecutionTarget, "colab:h100-part"), vram_estimate_mb=2000, gpu_ids=[0]) is None
        await s.rollback()

    # 4. Physical headroom OOM guard against live notebook (safety_margin=2048 & tiny max_vram_mb).
    cfg["global"]["vram_safety_margin_mb"] = 2048
    cfg["global"]["nanopore_vram_fraction"] = 0.75
    observed["used"] = 52000
    async with factory() as s:
        s.add(_make_colab_target("np-oom", partition={"max_vram_mb": 32000}))
        s.add(_make_job("np-tight", target_id="colab:np-oom", model_id="nanopore", vram_estimate_mb=12288, output_dir=str(tmp_path / "npt")))
        await s.commit()
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "np-tight"), gpu_id=0, vram_estimate_mb=12288) is None
    cfg["global"]["vram_safety_margin_mb"] = 0
    observed["used"] = 72000
    async with factory() as s:
        row = await s.get(ExecutionTarget, "colab:np-oom")
        row.provider_metadata = {**row.provider_metadata, "partition": {"max_vram_mb": 12000}}
        await s.commit()
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "np-tight"), gpu_id=0, vram_estimate_mb=12288) is None


@pytest.mark.asyncio
async def test_aware_and_naive_utc_cooldown_begin_immediate_savepoint_and_process_cycle(db_factory, monkeypatch):
    # Direct _naive_utc sanity check.
    aware = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
    assert scheduler._naive_utc(aware).tzinfo is None
    assert (datetime(2026, 11, 28, 12, 0, 10) - scheduler._naive_utc(aware)).total_seconds() == 10.0

    factory, tmp_path = db_factory
    cfg = _set_scheduler_config(monkeypatch, fill=0.90, margin=0, cooldown_ms=60000)
    monkeypatch.setattr(targets, "remote_target_telemetry", lambda _t: asyncio.sleep(0, result=_gpu_telemetry(memory_total_mb=40960)))

    # 1. Mixed aware (+02:00 / Z) and naive UTC timestamps enforce cooldown without TypeError.
    now_utc = datetime.now(timezone.utc)
    plus_two = timezone(timedelta(hours=2))
    async with factory() as s:
        s.add(_make_colab_target("tz"))
        o1 = _make_job("tz-1", target_id="colab:tz", vram_estimate_mb=4000, output_dir=str(tmp_path / "tz-1"))
        o1.status = o1.queue_status = "running"
        o1.assigned_gpu = 0
        o1.started_at = (now_utc - timedelta(seconds=5)).replace(tzinfo=None)
        o1.provenance = {"remote_execution_assignment": {"policy": "vram_packing", "lease_id": "l1", "execution_target_id": "colab:tz", "root_job_id": "tz-1", "gpu_indices": [0], "claimed_at": (now_utc - timedelta(seconds=10)).astimezone(plus_two).isoformat(), "admission_snapshot": {"required_per_gpu_mb": 4000, "devices": [{"gpu_index": 0, "gpu_uuid": "GPU-0"}]}}}
        o2 = _make_job("tz-2", target_id="colab:tz", vram_estimate_mb=4000, output_dir=str(tmp_path / "tz-2"))
        o2.status = o2.queue_status = "running"
        o2.assigned_gpu = 0
        o2.started_at = now_utc - timedelta(seconds=2)
        o2.provenance = {"remote_execution_assignment": {"policy": "vram_packing", "lease_id": "l2", "execution_target_id": "colab:tz", "root_job_id": "tz-2", "gpu_indices": [0], "claimed_at": (now_utc - timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "admission_snapshot": {"required_per_gpu_mb": 4000, "devices": [{"gpu_index": 0, "gpu_uuid": "GPU-0"}]}}}
        s.add_all([o1, o2, _make_job("tz-3", target_id="colab:tz", vram_estimate_mb=4000, output_dir=str(tmp_path / "tz-3"))])
        await s.commit()

    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "tz-3"), gpu_id=0, vram_estimate_mb=4000) is None
        old_utc = now_utc - timedelta(seconds=120)
        for jid in ("tz-1", "tz-2"):
            owner = await s.get(Job, jid)
            owner.started_at = old_utc.astimezone(plus_two) if jid == "tz-2" else old_utc.replace(tzinfo=None)
            owner.provenance = {**owner.provenance, "remote_execution_assignment": {**owner.provenance["remote_execution_assignment"], "claimed_at": old_utc.astimezone(plus_two).isoformat()}}
        await s.commit()
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "tz-3"), gpu_id=0, vram_estimate_mb=4000) is not None

    # 2. 5-worker BEGIN IMMEDIATE race + nested savepoint safety reading fresh partition metadata.
    cfg["global"]["cooldown_ms"] = 0
    async with factory() as s:
        s.add(_make_colab_target("race", partition={"max_vram_mb": 16000, "max_concurrent_jobs": 2}))
        for i in range(1, 6):
            s.add(_make_job(f"r-{i}", target_id="colab:race", vram_estimate_mb=8000, output_dir=str(tmp_path / f"r-{i}")))
        await s.commit()

    barrier = asyncio.Event()
    ready = 0

    async def racer(job_id: str):
        nonlocal ready
        async with factory() as s:
            job = await s.get(Job, job_id)
            ready += 1
            if ready == 5:
                barrier.set()
            await barrier.wait()
            return await _claim_remote_job(s, job, gpu_id=0, vram_estimate_mb=8000)

    assert sum(res is not None for res in await asyncio.gather(*(racer(f"r-{i}") for i in range(1, 6)))) == 2

    async with factory() as s:
        target = await s.get(ExecutionTarget, "colab:race")
        s.add(_make_job("sp-job", target_id="colab:race", vram_estimate_mb=8000, output_dir=str(tmp_path / "sp")))
        await s.commit()
        async with factory() as updater:
            t_upd = await updater.get(ExecutionTarget, "colab:race")
            t_upd.provider_metadata = {**t_upd.provider_metadata, "partition": {"max_vram_mb": 24000, "max_concurrent_jobs": 3}}
            await updater.commit()
        async with s.begin_nested() as outer_sp:
            assert await _reserve_remote_capacity(s, await s.get(Job, "sp-job"), target, vram_estimate_mb=8000, gpu_ids=[0]) is not None
            await outer_sp.rollback()
        await s.rollback()

    # 3. _process_cycle commits dirty session before _claim_remote_job & isolates launch errors across jobs.
    now = datetime.utcnow()
    async with factory() as s:
        # Pause earlier queued jobs so this cycle only considers the 3 new jobs.
        for jid in ("r-1", "r-2", "r-3", "r-4", "r-5", "sp-job"):
            j = await s.get(Job, jid)
            if j and j.queue_status == "queued":
                j.paused = True
        s.add(_make_colab_target("proc1"))
        s.add(_make_colab_target("proc-down", state="inactive", active=False))
        for jid, tid, prio, age in (
            ("p-wait", "colab:proc-down", 10, 30),
            ("p-fail", "colab:proc1", 5, 20),
            ("p-ok", "colab:proc1", 1, 10),
        ):
            j = _make_job(jid, target_id=tid, vram_estimate_mb=4000, output_dir=str(tmp_path / jid))
            j.priority, j.created_at = prio, now - timedelta(seconds=age)
            s.add(j)
        await s.commit()

    begin_results: list[tuple[bool, bool]] = []
    real_begin = scheduler._begin_immediate_if_sqlite

    async def spy_begin(session, *, release_clean_read_tx: bool = False):
        was_dirty = bool(session.new or session.dirty or session.deleted)
        acquired = await real_begin(session, release_clean_read_tx=release_clean_read_tx)
        if release_clean_read_tx:
            begin_results.append((was_dirty, acquired))
        return acquired

    monkeypatch.setattr(scheduler, "_begin_immediate_if_sqlite", spy_begin)
    launched: list[str] = []

    async def fake_launch(*, job_id, **_kw):
        launched.append(job_id)
        if job_id == "p-fail":
            raise RuntimeError("simulated spawn failure")

    await GPUOrchestrator(factory, lambda: [], fake_launch, poll_interval=60.0)._process_cycle()
    assert begin_results == [(False, True), (False, True)]
    assert launched == ["p-fail", "p-ok"]
    async with factory() as s:
        assert (await s.get(Job, "p-wait")).remote_state == "waiting_target"
        assert (await s.get(Job, "p-fail")).status == "failed" and (await s.get(Job, "p-fail")).remote_state == "launch_failed"
        assert (await s.get(Job, "p-ok")).queue_status == "preparing"


# ---------------------------------------------------------------------------
# 4. Coordinator Waiter Cap, Multi-Tier Colab Sizing & Telemetry Hardening
# ---------------------------------------------------------------------------


def test_selected_plan_target_resources_coordinator_cap_and_colab_tier_adaptation(monkeypatch):
    gib = 1024**3

    def _coord(authority: str, *, cpus: int = 4, memory: str = "8 GB") -> SimpleNamespace:
        policy = json.loads(native_resource_policy({}, "CPU"))
        policy.update(execution_role="coordinator", max_forks=1, gpu=None)
        policy["cpus"]["value"] = cpus
        policy["memory"]["value"] = memory
        return SimpleNamespace(component_key=authority.rsplit(":", 1)[1], authority=authority, expansion_authority=None, resources_json=json.dumps(policy))

    compute = SimpleNamespace(component_key="gpu_compute", authority="workflows/antibody_denovo.nf:RunRFantibody", expansion_authority=None, resources_json=native_resource_policy({}, "gpu_light"))
    waiters = [
        _coord("workflows/antibody_denovo.nf:WaitForChildren"),
        _coord("workflows/antibody_denovo.nf:WaitForFAMPNNChildren"),
        _coord("workflows/antibody_denovo.nf:WaitForMaturationChildren"),
        _coord("workflows/antibody_denovo.nf:WaitForValidatedMaturationChildren"),
        _coord("workflows/antibody_denovo.nf:WaitAndAggregateChildResults"),
    ]
    full = targets.selected_plan_target_resources(SimpleNamespace(id="colab:t4"), SimpleNamespace(metadata=SimpleNamespace(static_components=(compute, *waiters), dynamic_templates=())), gpu_ids=[0], scratch_bytes=0)
    assert full["compute"] == {"cpus": 4, "memory_bytes": 16 * gib}
    assert full["coordinator_overlap"] == {"cpus": 1, "memory_bytes": 2 * gib}
    assert full["required"] == {"cpus": 5, "memory_bytes": 18 * gib, "scratch_bytes": 0}

    child = targets.selected_plan_target_resources(SimpleNamespace(id="colab:t4"), SimpleNamespace(metadata=SimpleNamespace(static_components=(compute, waiters[0]), dynamic_templates=())), gpu_ids=[0], scratch_bytes=0)
    assert child["coordinator_overlap"]["cpus"] <= full["coordinator_overlap"]["cpus"]

    # Multi-tier Colab resource adaptation + unknown target untouched.
    base_resources = {
        "schema": "bms.selected-plan-target-resources.v1", "execution_target_id": "colab:test", "policy": "vram_packing",
        "required": {"cpus": 4, "memory_bytes": 12 * gib, "scratch_bytes": 100}, "gpu_ids": [0], "components": [],
        "compute": {"cpus": 4, "memory_bytes": 12 * gib}, "coordinator_overlap": {"cpus": 0, "memory_bytes": 0},
        "minimum_gpu_memory_mb": 0, "admission_required": True,
    }
    base_plan = {"metadata": {"static_components": [{"authority": "modules/experimental/molecular_dynamics/gromacs_replica.nf:MD_GROMACS_REPLICA", "resources_json": {"cpus": {"value": 8, "parameter": "md_config.execution.ntmpi * md_config.execution.ntomp"}, "memory": {"value": "16 GB"}}}]}}
    base_cmd = ["/opt/bms/nextflow", "run", "/opt/bms/main.nf", "-profile", "esmfold2,workstation_ryzen7960x"]

    r0, _, c0 = bundle._adapt_remote_target_resources(SimpleNamespace(id="vast:minimal", remote_root="/opt/bms"), base_resources, base_plan, list(base_cmd), is_nextflow_command=True, original_command=list(base_cmd))
    assert r0 == base_resources and c0 == base_cmd

    t4_std = SimpleNamespace(id="colab:t4-std", provider="colab", remote_root="/opt/bms", capabilities={"accelerator": "T4", "machine_shape": "standard", "gpu_count": 1})
    monkeypatch.setattr(
        telemetry_mod.remote_telemetry,
        "read",
        lambda t, include_history=False: {"available": True, "cpu": {"allocated_cores": 2}, "ram": {"limit_bytes": int(12.7 * gib), "used_bytes": 2 * gib}} if t is t4_std else {"available": False},
    )
    r_t4, p_t4, c_t4 = bundle._adapt_remote_target_resources(t4_std, base_resources, base_plan, list(base_cmd), is_nextflow_command=True, original_command=list(base_cmd))
    assert r_t4["required"]["cpus"] == 2 and r_t4["required"]["memory_bytes"] == 9 * gib
    assert p_t4["metadata"]["static_components"][0]["resources_json"]["cpus"]["value"] == 2
    assert c_t4[c_t4.index("--cpus_per_gpu") + 1] == "2" and c_t4[c_t4.index("--memory_gpu") + 1] == "9GB"

    # Larger Colab tiers must preserve the native per-job CPU/RAM request (no whole-host scale-up)
    # so multiple jobs can pack concurrently onto one GPU, while still clamping oversized requests.
    for accel, tier_cpus in (("T4", 8), ("L4", 12), ("A100", 12), ("H100", 26)):
        t_hi = SimpleNamespace(id=f"colab:{accel.lower()}-hm", provider="colab", remote_root="/opt/bms", capabilities={"accelerator": accel, "machine_shape": "hm", "gpu_count": 1})
        r_hi, _, c_hi = bundle._adapt_remote_target_resources(t_hi, base_resources, base_plan, list(base_cmd), is_nextflow_command=True, original_command=list(base_cmd))
        assert r_hi["required"]["cpus"] == 4 and r_hi["required"]["memory_bytes"] == 12 * gib
        assert "target_adapted" not in r_hi
        assert c_hi[c_hi.index("--cpus_per_gpu") + 1] == "4" and c_hi[c_hi.index("--memory_gpu") + 1] == "12GB"

        oversized = copy.deepcopy(base_resources)
        oversized["required"]["cpus"] = tier_cpus + 4
        oversized["compute"]["cpus"] = tier_cpus + 4
        r_clamped, _, c_clamped = bundle._adapt_remote_target_resources(t_hi, oversized, base_plan, list(base_cmd), is_nextflow_command=True, original_command=list(base_cmd))
        assert r_clamped["required"]["cpus"] == tier_cpus
        assert r_clamped["target_adapted"]["cpus"] == tier_cpus
        assert c_clamped[c_clamped.index("--cpus_per_gpu") + 1] == str(tier_cpus)


def test_md_child_launch_respects_target_adapted_root_and_rejects_oversized_child(tmp_path, monkeypatch):
    from scripts.lib import component_adapter

    gib = 1024**3
    replica_policy = {
        "cpus": {"value": 2, "parameter": "md_config.execution.ntmpi * md_config.execution.ntomp"},
        "memory": {"value": "16 GB"},
        "gpu": {"count": 1, "minimum_gpu_memory_mb": 4096},
        "execution_role": "compute",
    }
    coord_policy = {
        "cpus": {"value": 1},
        "memory": {"value": "2 GB"},
        "gpu": None,
        "execution_role": "coordinator",
        "max_forks": 1,
    }
    root_components = (
        SimpleNamespace(
            component_key="MD_WAIT_FOR_REPLICAS",
            authority="workflows/experimental/molecular_dynamics/orchestrator.nf:MD_WAIT_FOR_REPLICAS",
            expansion_authority=None,
            resources_json=json.dumps(coord_policy),
        ),
        SimpleNamespace(
            component_key="MD_GROMACS_REPLICA",
            authority="modules/experimental/molecular_dynamics/gromacs_replica.nf:MD_GROMACS_REPLICA",
            expansion_authority=None,
            resources_json=json.dumps(replica_policy),
        ),
    )
    t4_std = SimpleNamespace(
        id="colab:t4-std-md", provider="colab", remote_root="/opt/bms",
        capabilities={"accelerator": "T4", "machine_shape": "standard", "gpu_count": 1},
    )
    monkeypatch.setattr(
        telemetry_mod.remote_telemetry,
        "read",
        lambda t, include_history=False: (
            {"available": True, "cpu": {"allocated_cores": 2}, "ram": {"limit_bytes": int(12.7 * gib), "used_bytes": 2 * gib}}
            if t is t4_std
            else {"available": False}
        ),
    )
    root_resources = targets.selected_plan_target_resources(
        t4_std,
        SimpleNamespace(metadata=SimpleNamespace(static_components=root_components, dynamic_templates=())),
        gpu_ids=[0],
        scratch_bytes=0,
    )
    assert root_resources["required"]["cpus"] == 3
    assert root_resources["required"]["memory_bytes"] == 18 * gib

    root_plan_dict = {
        "metadata": {
            "static_components": [
                {
                    "component_key": "MD_GROMACS_REPLICA",
                    "authority": "modules/experimental/molecular_dynamics/gromacs_replica.nf:MD_GROMACS_REPLICA",
                    "selection_json": {"native_process": "MD_GROMACS_REPLICA"},
                    "resources_json": replica_policy,
                }
            ]
        }
    }
    adapted_resources, _, _ = bundle._adapt_remote_target_resources(
        t4_std,
        root_resources,
        root_plan_dict,
        ["/opt/bms/nextflow", "run", "/opt/bms/orchestrator.nf"],
        is_nextflow_command=True,
        original_command=["/opt/bms/nextflow", "run", "/opt/bms/orchestrator.nf"],
    )
    assert adapted_resources["required"]["cpus"] == 2
    assert adapted_resources["required"]["memory_bytes"] == 9 * gib
    assert adapted_resources["compute"] == {"cpus": 1, "memory_bytes": 7 * gib}
    assert adapted_resources["target_adapted"]["unclamped_required"] == {"cpus": 3, "memory_bytes": 18 * gib}
    assert adapted_resources["target_adapted"]["unclamped_compute"] == {"cpus": 2, "memory_bytes": 16 * gib}

    def _child_invocation(child_policy: dict) -> SimpleNamespace:
        comp = SimpleNamespace(
            component_key="MD_GROMACS_REPLICA",
            authority="modules/experimental/molecular_dynamics/gromacs_replica.nf:MD_GROMACS_REPLICA",
            expansion_authority=None,
            resources_json=json.dumps(child_policy),
        )
        plan_dict = {
            "metadata": {
                "static_components": [
                    {
                        "component_key": "MD_GROMACS_REPLICA",
                        "authority": comp.authority,
                        "selection_json": {"native_process": "MD_GROMACS_REPLICA"},
                        "resources_json": child_policy,
                    }
                ]
            }
        }
        return SimpleNamespace(
            execution_plan=SimpleNamespace(
                metadata=SimpleNamespace(static_components=(comp,), dynamic_templates=()),
                to_dict=lambda: plan_dict,
            )
        )

    run_dir = tmp_path / "child-run"
    run_dir.mkdir()
    context = {
        "target_id": t4_std.id,
        "resources": adapted_resources,
        "resource_lock_path": str(tmp_path / "compute.lock"),
        "working_directory": str(tmp_path / "source"),
        "artifact_root": str(tmp_path / "results"),
        "ledger_path": str(tmp_path / "ledger" / "ledger.db"),
    }
    placed = component_adapter.resource_bound_command(
        ["nextflow", "run", "workflows/experimental/molecular_dynamics/replica.nf"],
        _child_invocation(replica_policy),
        context,
        run_dir,
    )
    cfg = (run_dir / "component-resources.config").read_text(encoding="utf-8")
    assert placed[-2:] == ["-c", str(run_dir / "component-resources.config")]
    assert "executor.cpus = 2" in cfg
    assert f"executor.memory = '{9 * gib} B'" in cfg
    assert "    cpus = 1" in cfg
    assert f"    memory = '{7 * gib} B'" in cfg

    # A child that genuinely exceeds the unclamped root reservation must still be rejected.
    oversized_policy = {**replica_policy, "memory": {"value": "32 GB"}}
    with pytest.raises(ValueError, match="compiled child exceeds the shared root resource reservation"):
        component_adapter.resource_bound_command(
            ["nextflow", "run", "workflows/experimental/molecular_dynamics/replica.nf"],
            _child_invocation(oversized_policy),
            context,
            run_dir,
        )


@pytest.mark.asyncio
async def test_telemetry_snapshot_inode_cache_pruning_and_cgroup_v2_probe(db_factory, tmp_path, monkeypatch):
    import paths as paths_mod

    factory, _ = db_factory
    monkeypatch.setattr(paths_mod, "get_data_root", lambda: tmp_path)

    # 1. Snapshot uses get_data_root, reports provider with provider-neutral source='active_remote', handles inode swap & pruning close_master.
    store = telemetry_mod.RemoteTelemetry(persist=True)
    snap_path = store._snapshot_path()
    assert snap_path == tmp_path / "remote_telemetry_state.json"

    worker = _make_colab_target("m-s-ino1")
    key = telemetry_mod.identity(worker)
    state = {"history": deque(maxlen=361), "failures": 0, "due": 0, "epoch": "ep-1"}
    store.entries[key] = state
    raw_payload = {
        "worker_time": 100.0,
        "gpus": [{"index": 0, "uuid": "GPU-0", "name": "T4", "memory_total_mb": 15360, "memory_used_mb": 512, "utilization": 10, "temperature": 45, "power_draw_w": 35, "power_limit_w": 70}],
        "cpu": {"scope": "cgroup", "allocated_cores": 2, "usage_seconds": 10.0},
        "ram": {"scope": "cgroup", "limit_bytes": 12 * 1024**3, "used_bytes": 2 * 1024**3},
        "disk": {"path": "/opt/biomodstack", "total_bytes": 100 * 1024**3, "free_bytes": 80 * 1024**3},
        "network": {},
    }
    monkeypatch.setattr(telemetry_mod, "run_remote", lambda *_a, **_k: asyncio.sleep(0, result=SimpleNamespace(stdout=json.dumps(raw_payload))))
    await store.collect(worker, state)

    reloaded = telemetry_mod.RemoteTelemetry(persist=True)
    reading = reloaded.read(worker)
    assert reading["available"] and reading["source"] == "active_remote" and reading["provider"] == "colab"
    none_reading = reloaded.read(None)
    assert none_reading["source"] == "active_remote" and "provider" not in none_reading

    # Same-size, same-mtime_ns replacement with new inode invalidates cache cleanly.
    key_str = store._key_str(key)
    now_wall = datetime.now(timezone.utc).timestamp()
    p1 = json.dumps({"epoch": "ep-1", "sequence": 1, "entries": {key_str: {"epoch": "ep-1", "history": [[1, now_wall, {"available": True, "gpus": [{"index": 0}], "tag": "A"}]]}}}, separators=(",", ":"))
    p2 = json.dumps({"epoch": "ep-1", "sequence": 2, "entries": {key_str: {"epoch": "ep-1", "history": [[2, now_wall, {"available": True, "gpus": [{"index": 0}], "tag": "B"}]]}}}, separators=(",", ":"))
    assert len(p1) == len(p2)
    snap_path.write_text(p1, encoding="utf-8")
    orig_stat = snap_path.stat()
    assert store._load_shared_entry(key)[0]["history"][-1][-1]["tag"] == "A"
    swap = tmp_path / "swap.tmp"
    swap.write_text(p2, encoding="utf-8")
    os.utime(swap, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
    swap.replace(snap_path)
    assert snap_path.stat().st_ino != orig_stat.st_ino
    assert store._load_shared_entry(key)[0]["history"][-1][-1]["tag"] == "B"

    # Pruning inactive Colab entry closes its ControlMaster.
    closed_masters: list[str] = []
    monkeypatch.setattr(colab_proxy_bridge.colab_control_master, "close_master", lambda ep: (closed_masters.append(ep), asyncio.sleep(0))[1])
    stop = asyncio.Event()

    async def stop_after_tick(coro, **_kw):
        coro.close()
        stop.set()
        raise asyncio.TimeoutError()

    monkeypatch.setattr(telemetry_mod.asyncio, "wait_for", stop_after_tick)
    await store.run(factory, stop)
    assert closed_masters == ["m-s-ino1"]

    # 2. telemetry_probe cgroup v2 active_file + inactive_file subtraction, clamping, fallbacks & timeout=6.
    real_path = telemetry_probe.Path
    orig_read = telemetry_probe.read
    timeouts: list[float] = []

    def fake_run(_argv, **kwargs):
        timeouts.append(kwargs.get("timeout"))
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(telemetry_probe.subprocess, "run", fake_run)
    monkeypatch.setattr(telemetry_probe, "read", lambda p: "MemTotal:       16777216 kB\nMemAvailable:   12582912 kB\n" if str(p) == "/proc/meminfo" else orig_read(p))

    for case, current, stat_text, cgroup_v2, expected_scope, expected_used in (
        ("sub", "9000000000", "anon 1000000000\nactive_file 3000000000\ninactive_file 4000000000\n", True, "cgroup", 2000000000),
        ("clamp", "2000000000", "inactive_file 5000000000\n", True, "cgroup", 0),
        ("missing_stat", "4000000000", None, True, "cgroup", 4000000000),
        ("malformed_stat", "4000000000", "anon 1000\nmalformed line\n", True, "cgroup", 4000000000),
        ("host_fallback", "4000000000", None, False, "host", (16777216 - 12582912) * 1024),
    ):
        cg = tmp_path / f"cg-{case}"
        cg.mkdir()
        if cgroup_v2:
            (cg / "cgroup.controllers").write_text("cpu memory\n")
            (cg / "memory.max").write_text("13631488000\n")
            (cg / "memory.current").write_text(current + "\n")
            if stat_text is not None:
                (cg / "memory.stat").write_text(stat_text)
        monkeypatch.setattr(telemetry_probe, "Path", lambda arg, c=cg: real_path(c) if str(arg) == "/sys/fs/cgroup" else real_path(arg))
        timeouts.clear()
        snap = telemetry_probe.snapshot(str(tmp_path))
        assert snap["ram"]["scope"] == expected_scope and snap["ram"]["used_bytes"] == expected_used
        assert timeouts == [6]

    attempt = tmp_path / "attempts" / "att-t6"
    attempt.mkdir(parents=True)
    pid = os.getpid()
    boot = orig_read("/proc/sys/kernel/random/boot_id")
    ticks = telemetry_probe.process_identity(pid)[1]
    (attempt / "status.json").write_text(json.dumps({"job_id": "j1", "attempt_id": "att-t6", "boot_id": boot, "workflow_pid": pid, "workflow_start_ticks": ticks}))
    (attempt / "execution-envelope.json").write_text(json.dumps({"job_id": "j1", "attempt_id": "att-t6", "execution_target_id": "colab:m-s-t6"}))
    timeouts.clear()
    telemetry_probe.gpu_processes(str(tmp_path))
    assert timeouts == [6]


@pytest.mark.asyncio
async def test_projected_paused_component_child_does_not_block_target_detach_or_stop(db_factory):
    factory, tmp_path = db_factory
    async with factory() as s:
        s.add(_make_colab_target("md-deadlock-ep"))
        parent = _make_job("md-parent-failed", target_id="colab:md-deadlock-ep", model_id="molecular_dynamics", mode="simulate", output_dir=str(tmp_path / "md-p"))
        parent.status = parent.queue_status = "failed"
        parent.remote_state = "failed"
        comp = _make_job("component:" + ("a" * 64), target_id="colab:md-deadlock-ep", model_id="molecular_dynamics", mode="replica", output_dir=str(tmp_path / "md-c"))
        comp.parent_job_id = parent.id
        comp.status = comp.queue_status = "paused"
        comp.paused = True
        s.add_all([parent, comp])
        await s.commit()

    async with factory() as s:
        assert await targets._has_nonterminal_jobs(s, "colab:md-deadlock-ep") is False
        # Still blocks while the real parent Job itself is nonterminal!
        parent = await s.get(Job, "md-parent-failed")
        parent.status = parent.queue_status = "running"
        await s.commit()
        assert await targets._has_nonterminal_jobs(s, "colab:md-deadlock-ep") is True


@pytest.mark.asyncio
async def test_colab_g4_adapted_resources_allow_multi_job_packing_and_gate_on_power_ratio(db_factory, monkeypatch):
    """Colab G4 adaptation keeps per-job CPU/RAM budgets and packs by VRAM + power ratio (not NVML util)."""
    factory, tmp_path = db_factory
    gib = 1024**3
    now = datetime.utcnow()
    tid = "colab:gpu-g4-pack"
    target = ExecutionTarget(
        id=tid,
        provider="colab",
        provider_instance_id="gpu-g4-pack",
        name="Colab G4",
        state="ready",
        active=True,
        host="8080-g4.colab.dev",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
        host_key_sha256="h" * 64,
        capabilities={"accelerator": "G4", "machine_shape": "standard", "gpu_count": 1, "gpu_vram_mb": 97887},
        provider_metadata={
            "inventory": {"status": "complete", "present": True, "running": True, "checked_at": now.isoformat()},
            "managed_boot_id": "boot-g4",
        },
    )
    async with factory() as s:
        s.add(target)
        for idx in (1, 2, 3):
            s.add(Job(
                id=f"g4-job-{idx}",
                name=f"g4-job-{idx}",
                model_id="protenix",
                mode="complex",
                status="queued",
                queue_status="queued",
                paused=False,
                params={},
                priority=0,
                execution_target_id=tid,
                output_dir=str(tmp_path / f"g4-job-{idx}"),
                vram_estimate_mb=12800,
                provenance={
                    "execution_plan_approval": {
                        "plan": {"resources": {"required": {"cpus": 4, "memory_bytes": 12 * gib, "gpus": 1}}}
                    }
                },
            ))
        await s.commit()

    monkeypatch.setattr(
        scheduler,
        "read_scheduler_config",
        lambda: {
            "global": {
                "enabled": True,
                "target_vram_fill": 0.90,
                "vram_safety_margin_mb": 2048,
                "busy_threshold": 0.95,
                "cooldown_ms": 0,
            },
            "overrides": {},
            "concurrency_limits": {},
        },
    )

    sample_state = {"util": 0, "used_mb": 0, "power_draw_w": 55.0, "power_limit_w": 600.0}

    def _tel():
        return {
            "available": True,
            "observed_at": now.isoformat() + "Z",
            "cpu": {"allocated_cores": 48},
            "ram": {"limit_bytes": 177 * gib, "used_bytes": 12 * gib},
            "gpus": [{
                "index": 0,
                "uuid": "GPU-G4-0",
                "name": "RTX PRO 6000",
                "memory_total_mb": 97887,
                "memory_used_mb": sample_state["used_mb"],
                "utilization": sample_state["util"],
                "power_draw_w": sample_state["power_draw_w"],
                "power_limit_w": sample_state["power_limit_w"],
            }],
            "gpu_processes": [],
        }

    monkeypatch.setattr(telemetry_mod.remote_telemetry, "read", lambda t, include_history=False: _tel())

    async def _remote_tel(t):
        return _tel()

    monkeypatch.setattr(targets, "remote_target_telemetry", _remote_tel)

    async with factory() as s:
        j1 = await s.get(Job, "g4-job-1")
        assert await scheduler._claim_remote_job(s, j1, gpu_id=None, vram_estimate_mb=12800) is not None

        # Simulate bundle._adapt_remote_target_resources persisting resources on Colab G4.
        base_resources = {
            "schema": "bms.selected-plan-target-resources.v1",
            "execution_target_id": tid,
            "policy": "vram_packing",
            "required": {"cpus": 4, "memory_bytes": 12 * gib, "scratch_bytes": 0},
            "gpu_ids": [0],
            "components": [],
            "compute": {"cpus": 4, "memory_bytes": 12 * gib},
            "coordinator_overlap": {"cpus": 0, "memory_bytes": 0},
            "minimum_gpu_memory_mb": 0,
            "admission_required": True,
        }
        t_row = await s.get(ExecutionTarget, tid)
        adapted, _, _ = bundle._adapt_remote_target_resources(
            t_row,
            base_resources,
            {"metadata": {"static_components": []}},
            ["/opt/bms/nextflow", "run", "/opt/bms/main.nf"],
            is_nextflow_command=True,
            original_command=["/opt/bms/nextflow", "run", "/opt/bms/main.nf"],
        )
        assert adapted["required"]["cpus"] == 4
        assert adapted["required"]["memory_bytes"] == 12 * gib
        prov = dict(j1.provenance or {})
        prov["remote_execution_assignment"] = {**prov["remote_execution_assignment"], "resources": adapted}
        j1.provenance = prov
        j1.status = "running"
        j1.queue_status = "running"
        j1.remote_state = "running"
        await s.commit()

        # 1) NVML util is 100%, but wattage is 403W/600W (67% < 95%) -> job 2 MUST pack.
        sample_state.update(util=100, used_mb=10200, power_draw_w=403.0, power_limit_w=600.0)
        j2 = await s.get(Job, "g4-job-2")
        assert await scheduler._claim_remote_job(s, j2, gpu_id=None, vram_estimate_mb=12800) is not None

        # 2) Wattage saturates at 580W/600W (96.7% >= 95%) -> job 3 MUST wait.
        sample_state.update(util=100, used_mb=20400, power_draw_w=580.0, power_limit_w=600.0)
        j3 = await s.get(Job, "g4-job-3")
        assert await scheduler._claim_remote_job(s, j3, gpu_id=None, vram_estimate_mb=12800) is None

        # 3) Missing wattage telemetry skips busy check (does not fall back to NVML util=100) -> job 3 packs.
        sample_state.update(util=100, used_mb=20400, power_draw_w=None, power_limit_w=None)
        assert await scheduler._claim_remote_job(s, j3, gpu_id=None, vram_estimate_mb=12800) is not None
