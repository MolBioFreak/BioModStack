"""Comprehensive regression tests for Colab lifecycle hardening, partitioning, and telemetry (Lane 2)."""
from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from component_runtime import GeneratedInput, NativeInvocation, SourceIdentity
from database import Base, ExecutionTarget, Job, get_session
from native_components import native_resource_policy
from routers.execution_targets import router as execution_targets_router
import services.gpu_orchestrator as scheduler
from services.gpu_orchestrator import GPUOrchestrator, _claim_remote_job
from services.remote_execution import (
    cache,
    colab,
    colab_proxy_bridge,
    critical_runtime,
    managed_inventory,
    preloading,
    providers,
    targets,
    telemetry as telemetry_mod,
    telemetry_probe,
    transport,
)
from services.remote_execution.contracts import (
    ColabCreateRuntimeRequest,
    ColabStopRuntimeRequest,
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
    db_path = tmp_path / "lane2-hardening.db"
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


def _fresh_inventory(host: str = "8080-m-s-ep1.prod.colab.dev", port: int = 443, *, age_seconds: float = 0) -> dict[str, Any]:
    return {
        "status": "complete",
        "present": True,
        "running": True,
        "ssh_endpoints": [{"host": host, "port": port}],
        "checked_at": (datetime.utcnow() - timedelta(seconds=age_seconds)).isoformat(),
    }


def _discovered_colab(
    endpoint: str = "m-s-ep1",
    *,
    accelerator: str = "T4",
    machine_shape: str | None = "hm",
    name: str | None = "My Colab Worker",
    gpu_count: int = 1,
) -> DiscoveredExecutionTarget:
    host = f"8080-{endpoint}.prod.colab.dev"
    return DiscoveredExecutionTarget(
        provider="colab",
        provider_instance_id=endpoint,
        ssh_endpoints=[SSHEndpoint(host=host, port=443)],
        name=name,
        provider_state="running",
        host=host,
        port=443,
        username="root",
        gpu_name=accelerator,
        gpu_count=gpu_count,
        gpu_vram_mb=15360 if accelerator == "T4" else 40960,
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
    accelerator: str = "A100",
    machine_shape: str | None = "hm",
    gpu_count: int = 1,
    partition: dict[str, Any] | None = None,
    extra_metadata: dict[str, Any] | None = None,
    inventory_age_seconds: float = 0,
) -> ExecutionTarget:
    host = f"8080-{endpoint}.prod.colab.dev"
    now = datetime.utcnow()
    metadata: dict[str, Any] = {
        "inventory": _fresh_inventory(host=host, port=443, age_seconds=inventory_age_seconds),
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
        "gpu_vram_mb": 40960,
        "provider_verified": True,
        "accelerator": accelerator,
        "notebook_url": "https://colab.research.google.com/#create=true",
    }
    if machine_shape is not None:
        caps["machine_shape"] = machine_shape
    return ExecutionTarget(
        id=f"colab:{endpoint}",
        provider="colab",
        provider_instance_id=endpoint,
        name=f"Custom {endpoint}",
        state=state,
        active=active,
        host=host,
        port=443,
        username="root",
        remote_root="/content/bms",
        host_key_sha256="a" * 64,
        capabilities=caps,
        pricing={},
        provider_metadata=metadata,
        last_seen_at=now,
        activated_at=now,
        created_at=now,
        updated_at=now,
    )


# ---------------------------------------------------------------------------
# 1. TargetSnapshot preserves Colab provider & endpoint in preload + refresh
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_target_snapshot_preserves_colab_provider_for_preload_and_refresh_inventory(db_factory, monkeypatch):
    factory, _ = db_factory
    endpoint = "m-s-preload1"
    target_key = f"colab:{endpoint}"

    async with factory() as session:
        session.add(_make_colab_target(endpoint))
        session.add(Job(
            id="recipe-colab",
            name="recipe-colab",
            model_id="boltz2",
            mode="predict",
            params={"science": 42},
            status="completed",
            queue_status="completed",
            output_dir="/managed/results/recipe-colab",
        ))
        await session.commit()

        row = await session.get(ExecutionTarget, target_key)
        snap = preloading.TargetSnapshot.capture(row)
        assert snap.provider == "colab"
        assert snap.provider_instance_id == endpoint
        conn = transport.RemoteConnection.from_target(snap)
        assert conn.provider == "colab"
        assert conn.colab_endpoint == endpoint

    # Verify PreloadController.start builds a Colab RemoteConnection
    monkeypatch.setattr(preloading, "current_source_identity", lambda: ("a" * 40, "b" * 40))

    def fake_compile(job, *, native_invocations=None):
        inv = NativeInvocation.capture(
            model_id="boltz2",
            mode="predict",
            command=("nextflow", "--saved", "42"),
            requested={"science": 42},
            effective={"science": 42},
            native_parameters={"science": 42},
            entrypoint="test.nf",
            generated_inputs=(GeneratedInput("inputs/gen.json", b"{}"),),
        )
        inv = inv.__class__(**{**inv.__dict__, "source_identity": SourceIdentity("a" * 40, "b" * 40)})
        if native_invocations is not None:
            native_invocations.append(inv)
        return list(inv.command)

    monkeypatch.setattr(preloading, "compile_recipe", fake_compile)

    seen_prewarm_conns: list[transport.RemoteConnection] = []

    async def fake_prewarm(**kwargs):
        seen_prewarm_conns.append(kwargs["connection"])
        return {"source_revision": "a" * 40, "source_tree": "b" * 40, "artifacts": []}

    controller = preloading.PreloadController(factory, prewarm=fake_prewarm)
    async with factory() as session:
        await controller.start(session, target_key, PreloadRequest(job_id="recipe-colab"))
    await asyncio.gather(*list(controller.tasks.values()))
    assert len(seen_prewarm_conns) == 1
    assert seen_prewarm_conns[0].provider == "colab"
    assert seen_prewarm_conns[0].colab_endpoint == endpoint

    # Verify PreloadController.refresh_inventory builds a Colab RemoteConnection
    seen_refresh_conns: list[transport.RemoteConnection] = []

    async def fake_observe(connection, manifests, fence):
        seen_refresh_conns.append(connection)
        await fence()
        return SimpleNamespace(
            boot_id="colab-boot-1",
            model_dump=lambda **_kw: {"boot_id": "colab-boot-1", "observed_at": datetime.utcnow().isoformat()},
        )

    monkeypatch.setattr(managed_inventory, "observe_releases", fake_observe)
    monkeypatch.setattr(managed_inventory, "project_inventory", lambda _t: {"ok": True})
    async with factory() as session:
        result = await controller.refresh_inventory(session, target_key)
        assert result == {"ok": True}
    assert len(seen_refresh_conns) == 1
    assert seen_refresh_conns[0].provider == "colab"
    assert seen_refresh_conns[0].colab_endpoint == endpoint


# ---------------------------------------------------------------------------
# 2. stop_colab_runtime safety fences, force=True, atomic fence & HTTP codes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stop_colab_runtime_safety_fences_force_atomic_fence_and_http_mapping(db_factory, monkeypatch):
    factory, _ = db_factory
    endpoint = "m-s-stopfence"
    target_key = f"colab:{endpoint}"

    async with factory() as session:
        session.add(_make_colab_target(endpoint))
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

    async def fake_close(ep: str):
        closed_masters.append(ep)

    async def fake_prune(host: str, port: int):
        pruned_keys.append((host, port))
        return True

    monkeypatch.setattr(colab, "stop_runtime", fake_stop)
    monkeypatch.setattr(colab_proxy_bridge.colab_control_master, "close_master", fake_close)
    monkeypatch.setattr(targets, "prune_host_key", fake_prune)
    monkeypatch.setattr(colab, "remove_proxy_credentials", lambda ep: removed_creds.append(ep))

    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url="http://test") as client:
        # Invalid endpoint -> 400
        bad_ep = await client.post(
            "/api/execution-targets/providers/colab/runtimes/bad!endpoint/stop",
            json={"confirm": True},
        )
        assert bad_ep.status_code == 400

        # Active result pull (returning) -> ALWAYS blocked even with force=True
        async with factory() as session:
            session.add(Job(
                id="job-returning",
                name="job-returning",
                model_id="boltz2",
                mode="predict",
                params={},
                status="awaiting_input",
                queue_status="completed",
                awaiting_stage="remote_results",
                remote_state="returning",
                execution_target_id=target_key,
            ))
            await session.commit()
        r_ret = await client.post(
            f"/api/execution-targets/providers/colab/runtimes/{endpoint}/stop",
            json={"confirm": True, "force": True},
        )
        assert r_ret.status_code == 409
        assert "pull" in r_ret.json()["detail"].lower()
        assert stop_calls == []

        # Active diagnostic pull -> ALWAYS blocked even with force=True
        async with factory() as session:
            job = await session.get(Job, "job-returning")
            job.status = "failed"
            job.remote_state = "failed"
            job.awaiting_stage = None
            job.provenance = {"remote_diagnostics": {"state": "returning"}}
            await session.commit()
        r_diag = await client.post(
            f"/api/execution-targets/providers/colab/runtimes/{endpoint}/stop",
            json={"confirm": True, "force": True},
        )
        assert r_diag.status_code == 409
        assert stop_calls == []

        # Unpulled results -> blocked without force, allowed with force=True (later)
        async with factory() as session:
            job = await session.get(Job, "job-returning")
            job.status = "awaiting_input"
            job.awaiting_stage = "remote_results"
            job.remote_state = "results_available"
            job.provenance = {}
            await session.commit()
        r_unpulled = await client.post(
            f"/api/execution-targets/providers/colab/runtimes/{endpoint}/stop",
            json={"confirm": True, "force": False},
        )
        assert r_unpulled.status_code == 409
        assert "force=true" in r_unpulled.json()["detail"].lower()
        assert stop_calls == []

        # state == "probing" -> blocked even with force=True
        async with factory() as session:
            row = await session.get(ExecutionTarget, target_key)
            row.state = "probing"
            await session.commit()
        r_probing = await client.post(
            f"/api/execution-targets/providers/colab/runtimes/{endpoint}/stop",
            json={"confirm": True, "force": True},
        )
        assert r_probing.status_code == 409
        assert stop_calls == []

        # Active preload -> blocked even with force=True
        async with factory() as session:
            row = await session.get(ExecutionTarget, target_key)
            row.state = "ready"
            row.provider_metadata = {**row.provider_metadata, "preload": {"phase": "transferring", "operation_id": "op-1"}}
            await session.commit()
        r_preload = await client.post(
            f"/api/execution-targets/providers/colab/runtimes/{endpoint}/stop",
            json={"confirm": True, "force": True},
        )
        assert r_preload.status_code == 409
        assert stop_calls == []

        # Clear preload -> force=True succeeds past results_available, fences DB BEFORE stop_runtime, and cleans up!
        async with factory() as session:
            row = await session.get(ExecutionTarget, target_key)
            row.provider_metadata = {**row.provider_metadata, "preload": {"phase": "source_download_ready", "operation_id": "op-1"}}
            await session.commit()
        r_ok = await client.post(
            f"/api/execution-targets/providers/colab/runtimes/{endpoint}/stop",
            json={"confirm": True, "force": True},
        )
        assert r_ok.status_code == 200, r_ok.text
        assert r_ok.json() == {"stopped": True, "endpoint": endpoint, "target_id": target_key}
        # Row was already fenced inactive BEFORE network stop_runtime ran!
        assert observed_db_during_stop == [(False, "inactive")]
        assert stop_calls == [endpoint]
        assert closed_masters == [endpoint]
        assert pruned_keys == [(f"colab.{endpoint}", 22)]
        assert removed_creds == [endpoint]

    # Upstream 503 failure -> maps to HTTP 503 and NEVER leaves active=True, state='ready'
    ep_err = "m-s-stop503"
    async with factory() as session:
        session.add(_make_colab_target(ep_err))
        await session.commit()

    async def failing_stop(_ep: str):
        raise colab.ColabInventoryError("Colab runtime stop failed with HTTP 503")

    monkeypatch.setattr(colab, "stop_runtime", failing_stop)
    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url="http://test") as client:
        r_503 = await client.post(
            f"/api/execution-targets/providers/colab/runtimes/{ep_err}/stop",
            json={"confirm": True},
        )
        assert r_503.status_code == 503

    async with factory() as session:
        row = await session.get(ExecutionTarget, f"colab:{ep_err}")
        assert row.active is False
        assert row.state == "inactive"
        assert "503" in (row.last_error or "")


# ---------------------------------------------------------------------------
# 3. Cross-process inventory lock, concurrent upsert, vanished cleanup,
#    dismissal clear, begin_activation preservation, long attach refresh,
#    gpu_count backfill, and ControlMaster cleanup on BaseException
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_colab_inventory_lock_concurrent_upsert_and_vanished_cleanup(db_factory, monkeypatch):
    factory, _ = db_factory
    lock_entries: list[str] = []
    real_lock = targets._cross_process_inventory_lock

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def tracked_lock(session):
        lock_entries.append("enter")
        async with real_lock(session):
            yield

    monkeypatch.setattr(targets, "_cross_process_inventory_lock", tracked_lock)

    inst = _discovered_colab("m-s-lock1", accelerator="T4", machine_shape="hm", name="Custom T4")

    async def fake_create(**_kw):
        return inst

    async def fake_list_present():
        return ExecutionTargetInventoryResponse(
            provider="colab", available=True, credential_configured=True, message="ok", instances=[inst]
        )

    async def fake_list_empty():
        return ExecutionTargetInventoryResponse(
            provider="colab", available=True, credential_configured=True, message="ok", instances=[]
        )

    closed_masters: list[str] = []
    removed_creds: list[str] = []

    async def fake_close(ep: str):
        closed_masters.append(ep)

    monkeypatch.setattr(colab, "create_runtime", fake_create)
    monkeypatch.setattr(colab, "list_owned_instances", fake_list_present)
    monkeypatch.setattr(colab_proxy_bridge.colab_control_master, "close_master", fake_close)
    monkeypatch.setattr(colab, "remove_proxy_credentials", lambda ep: removed_creds.append(ep))

    async with factory() as session:
        await targets.create_colab_runtime(session, ColabCreateRuntimeRequest(gpu="T4", high_mem=True, name="Custom T4", confirm=True))
        assert len(lock_entries) == 1

        # Simulate dismissed target rediscovered without machine_shape -> dismissal cleared, machine_shape & name preserved!
        row = await session.get(ExecutionTarget, "colab:m-s-lock1")
        row.provider_metadata = {**row.provider_metadata, "dismissed_from_list": True}
        await session.commit()

        inst_refresh_omits = _discovered_colab("m-s-lock1", accelerator="T4", machine_shape=None, name=None)

        async def fake_list_omits():
            return ExecutionTargetInventoryResponse(
                provider="colab", available=True, credential_configured=True, message="ok", instances=[inst_refresh_omits]
            )

        monkeypatch.setattr(colab, "list_owned_instances", fake_list_omits)
        await targets.refresh_colab_targets(session)
        assert len(lock_entries) == 2

        row = await session.get(ExecutionTarget, "colab:m-s-lock1")
        await session.refresh(row)
        assert "dismissed_from_list" not in row.provider_metadata
        assert row.name == "Custom T4"
        assert row.capabilities.get("machine_shape") == "hm"
        assert row.provider_metadata.get("colab", {}).get("machine_shape") == "hm"

        # Vanished runtime closes ControlMaster and removes proxy credentials
        monkeypatch.setattr(colab, "list_owned_instances", fake_list_empty)
        await targets.refresh_colab_targets(session)
        assert closed_masters == ["m-s-lock1"]
        assert removed_creds == ["m-s-lock1"]

    # Concurrent INSERT IntegrityError in _upsert_colab_target falls back cleanly to UPDATE
    inst_race = _discovered_colab("m-s-race-upsert", accelerator="L4", machine_shape="hm", name="Race L4")
    async with factory() as session:
        orig_commit = session.commit
        triggered = False

        async def racing_commit():
            nonlocal triggered
            if not triggered:
                triggered = True
                # Another process commits the same row first, then our INSERT hits IntegrityError.
                async with factory() as competitor:
                    await targets._upsert_colab_target(competitor, inst_race, datetime.utcnow())
                raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))
            return await orig_commit()

        monkeypatch.setattr(session, "commit", racing_commit)
        identifier = await targets._upsert_colab_target(session, inst_race, datetime.utcnow())
        assert identifier == "colab:m-s-race-upsert"
        assert triggered is True


@pytest.mark.asyncio
async def test_colab_activation_preserves_name_shape_refreshes_stale_inventory_backfills_gpu_count_and_closes_master(
    db_factory, monkeypatch
):
    factory, _ = db_factory
    endpoint = "m-s-long1"
    target_key = f"colab:{endpoint}"

    # Pre-seed target with custom name, machine_shape="hm", and gpu_count=0
    async with factory() as session:
        session.add(_make_colab_target(
            endpoint,
            state="discovered",
            active=False,
            accelerator="T4",
            machine_shape="hm",
            gpu_count=0,
        ))
        await session.commit()

    # Refresh omits name and machine_shape, and reports gpu_count=0
    omitting_instance = _discovered_colab(endpoint, accelerator="T4", machine_shape=None, name=None, gpu_count=0)
    refresh_count = 0

    async def fake_colab_list():
        nonlocal refresh_count
        refresh_count += 1
        return ExecutionTargetInventoryResponse(
            provider="colab", available=True, credential_configured=True, message="ok", instances=[omitting_instance]
        )

    async def fake_capture(_conn):
        return f"colab.{endpoint} ssh-ed25519 AAAA", "a" * 64

    async def fake_persist(_line, _fp):
        return None

    async def fake_run_remote(_conn, command, **_kwargs):
        if command[:3] == ["sh", "-s", "--"]:
            return SimpleNamespace(stdout="BMS_ATTACHED\nBMS_TELEMETRY\n")
        if command[:4] == ["bash", "-s", "--", "install"]:
            # Simulate a 3-minute cold bootstrap aging inventory past 90s/120s
            async with factory() as other:
                row = await other.get(ExecutionTarget, target_key)
                row.provider_metadata = {
                    **row.provider_metadata,
                    "inventory": {
                        **row.provider_metadata["inventory"],
                        "checked_at": (datetime.utcnow() - timedelta(seconds=135)).isoformat(),
                    },
                }
                await other.commit()
        return SimpleNamespace(stdout="")

    async def fake_probe(_conn):
        return {"architecture": "x86_64", "free_bytes": 50 * 1024**3, "gpus": ["0, GPU-0, Tesla T4, 15360"]}

    manifest = {"selection": {"kind": "critical_runtime", "model_id": "worker"}}

    async def fake_helper(_conn, _req, fence):
        await fence()
        return {"boot_id": "colab-boot-long"}

    async def fake_activate(*_args):
        return SimpleNamespace(
            critical=SimpleNamespace(observed={"backend": "udocker", "cuda": "BMS_CUDA_OK"}),
            model_dump=lambda **_kw: {"state": "verified"},
        )

    async def fake_observe(*_args):
        return SimpleNamespace(
            boot_id="colab-boot-long",
            critical_runtime_ready=True,
            model_dump=lambda **_kw: {"boot_id": "colab-boot-long"},
        )

    async def fake_noop(*_a, **_kw):
        return None

    monkeypatch.setattr(colab, "list_owned_instances", fake_colab_list)
    monkeypatch.setattr(providers, "capture_target_host_key", fake_capture)
    monkeypatch.setattr(targets, "persist_host_key", fake_persist)
    monkeypatch.setattr(targets, "run_remote", fake_run_remote)
    monkeypatch.setattr(targets, "probe_readiness", fake_probe)
    monkeypatch.setattr(critical_runtime, "project_runtime", lambda *_a: (manifest, []))
    monkeypatch.setattr(critical_runtime, "runtime_binding", lambda *_a: {"release_sha256": "e" * 64})
    monkeypatch.setattr(cache, "_cache_artifacts", fake_noop)
    monkeypatch.setattr(managed_inventory, "helper_call", fake_helper)
    monkeypatch.setattr(managed_inventory, "activate_release", fake_activate)
    monkeypatch.setattr(managed_inventory, "observe_releases", fake_observe)

    async with factory() as session:
        started = await targets.begin_activation(
            session,
            ExecutionTargetActivateRequest(provider="colab", provider_instance_id=endpoint, remote_root="/content/bms"),
        )
        # Custom name and machine_shape preserved despite refresh omitting them!
        assert started.name == f"Custom {endpoint}"
        assert started.capabilities.get("machine_shape") == "hm"

        ready = await targets.finish_activation(session, target_key)
        assert ready.state == "ready"
        assert ready.active is True
        # Proactive Colab inventory refresh fired after 135s install!
        assert refresh_count >= 2
        # gpu_count backfilled from probe["gpus"]!
        assert ready.capabilities["gpu_count"] == 1
        assert ready.name == f"Custom {endpoint}"
        assert ready.capabilities.get("machine_shape") == "hm"

    # Cancellation during finish_activation closes Colab ControlMaster!
    closed_masters: list[str] = []

    async def fake_close(ep: str):
        closed_masters.append(ep)

    monkeypatch.setattr(colab_proxy_bridge.colab_control_master, "close_master", fake_close)
    ep_cancel = "m-s-cancel1"
    async with factory() as session:
        session.add(_make_colab_target(
            ep_cancel,
            state="probing",
            active=False,
            extra_metadata={"setup": {"phase": "checking", "message": "ok", "started_at": "2026-11-30T00:00:00", "updated_at": "2026-11-30T00:00:00"}},
        ))
        await session.commit()

    async def cancel_capture(_conn):
        raise asyncio.CancelledError()

    monkeypatch.setattr(providers, "capture_target_host_key", cancel_capture)
    async with factory() as session:
        with pytest.raises(asyncio.CancelledError):
            await targets.finish_activation(session, f"colab:{ep_cancel}")
    assert closed_masters == [ep_cancel]

    # AttachmentController.recover also closes Colab ControlMaster!
    closed_masters.clear()
    controller = targets.AttachmentController(factory)
    await controller.recover()
    assert closed_masters == [ep_cancel]

    # ExecutionTargetError in finish_activation & AttachmentController._run closes Colab ControlMaster!
    closed_masters.clear()
    ep_err = "m-s-attach-err"
    async with factory() as session:
        session.add(_make_colab_target(
            ep_err,
            state="probing",
            active=False,
            extra_metadata={"setup": {"phase": "checking", "message": "ok", "started_at": "2026-11-30T00:00:00", "updated_at": "2026-11-30T00:00:00"}},
        ))
        await session.commit()

    async def fail_capture_target_err(_conn):
        raise targets.ExecutionTargetError("simulated attach failure")

    monkeypatch.setattr(providers, "capture_target_host_key", fail_capture_target_err)
    await controller._run(f"colab:{ep_err}", "2026-11-30T00:00:00")
    assert ep_err in closed_masters


# ---------------------------------------------------------------------------
# 4. Cross-process empty-inventory invalidation cannot be bypassed
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cross_process_empty_inventory_invalidation_not_bypassed_by_stale_globals(db_factory, monkeypatch):
    factory, _ = db_factory

    # 1. Vast: refresh empty -> simulate another process invalidating DB state file
    # while current process retains stale _empty_inventory_checked_at in memory.
    async def empty_vast():
        return ExecutionTargetInventoryResponse(
            provider="vast", available=True, credential_configured=True, message="empty", instances=[]
        )

    monkeypatch.setattr(targets, "list_owned_instances", empty_vast)
    async with factory() as session:
        await targets.refresh_vast_targets(session)
        assert await targets.list_targets(session) == []
        stale_vast_ts = targets._empty_inventory_checked_at
        assert stale_vast_ts is not None

        # Simulate worker invalidating Vast, then restore API's stale in-memory global.
        await targets.invalidate_vast_inventory(session)
        targets._empty_inventory_checked_at = stale_vast_ts
        with pytest.raises(targets.ExecutionTargetError, match="unknown or expired"):
            await targets.list_targets(session)

    # 2. Colab: refresh empty -> simulate another process invalidating persisted state file
    # while current process retains stale _colab_empty_inventory_checked_at in memory.
    async def empty_colab():
        return ExecutionTargetInventoryResponse(
            provider="colab", available=True, credential_configured=True, message="empty", instances=[]
        )

    monkeypatch.setattr(colab, "list_owned_instances", empty_colab)
    async with factory() as session:
        targets._empty_inventory_checked_at = None
        await targets.refresh_colab_targets(session)
        assert await targets.list_targets(session) == []
        stale_colab_ts = targets._colab_empty_inventory_checked_at
        assert stale_colab_ts is not None

        await targets.invalidate_colab_inventory(session)
        targets._colab_empty_inventory_checked_at = stale_colab_ts
        with pytest.raises(targets.ExecutionTargetError, match="unknown or expired"):
            await targets.list_targets(session)


# ---------------------------------------------------------------------------
# 5. run_colab_inventory_refresh skips when unconfigured & picks up credentials
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_colab_inventory_refresh_picks_up_late_credentials(db_factory, monkeypatch):
    factory, _ = db_factory
    configured = [False]
    refresh_calls: list[int] = []

    monkeypatch.setattr(colab, "is_configured", lambda: configured[0])

    async def fake_list():
        refresh_calls.append(len(refresh_calls) + 1)
        return ExecutionTargetInventoryResponse(
            provider="colab",
            available=True,
            credential_configured=True,
            message="ok",
            instances=[_discovered_colab("m-s-late1")],
        )

    monkeypatch.setattr(colab, "list_owned_instances", fake_list)
    stop = asyncio.Event()
    ticks = 0

    async def fake_wait(_seconds: int):
        nonlocal ticks
        ticks += 1
        if ticks == 1:
            assert refresh_calls == []
            configured[0] = True
        elif ticks == 2:
            stop.set()

    await targets.run_colab_inventory_refresh(factory, stop, wait=fake_wait)
    assert refresh_calls == [1]
    async with factory() as session:
        row = await session.get(ExecutionTarget, "colab:m-s-late1")
        assert row is not None
        assert row.provider == "colab"


# ---------------------------------------------------------------------------
# 6. selected_plan_target_resources caps sequential coordinator waiters
# ---------------------------------------------------------------------------


def test_selected_plan_target_resources_caps_sequential_coordinator_waiters():
    gib = 1024**3

    def _coord_component(authority: str, *, cpus: int = 4, memory: str = "8 GB") -> SimpleNamespace:
        policy = json.loads(native_resource_policy({}, "CPU"))
        policy["execution_role"] = "coordinator"
        policy["max_forks"] = 1
        policy["cpus"]["value"] = cpus
        policy["memory"]["value"] = memory
        policy["gpu"] = None
        return SimpleNamespace(
            component_key=authority.rsplit(":", 1)[1],
            authority=authority,
            expansion_authority=None,
            resources_json=json.dumps(policy),
        )

    compute = SimpleNamespace(
        component_key="gpu_compute",
        authority="workflows/antibody_denovo.nf:RunRFantibody",
        expansion_authority=None,
        resources_json=native_resource_policy({}, "gpu_light"),
    )
    antibody_waiters = [
        _coord_component("workflows/antibody_denovo.nf:WaitForChildren"),
        _coord_component("workflows/antibody_denovo.nf:WaitForFAMPNNChildren"),
        _coord_component("workflows/antibody_denovo.nf:WaitForMaturationChildren"),
        _coord_component("workflows/antibody_denovo.nf:WaitForValidatedMaturationChildren"),
        _coord_component("workflows/antibody_denovo.nf:WaitAndAggregateChildResults"),
    ]
    full_plan = SimpleNamespace(
        metadata=SimpleNamespace(static_components=(compute, *antibody_waiters), dynamic_templates=())
    )
    full = targets.selected_plan_target_resources(SimpleNamespace(id="colab:t4"), full_plan, gpu_ids=[0], scratch_bytes=0)
    assert full["compute"] == {"cpus": 4, "memory_bytes": 16 * gib}
    # Capped to 1 CPU / 2 GiB max across sequential waiters (NOT 5*4=20 CPUs / 40 GiB!).
    assert full["coordinator_overlap"] == {"cpus": 1, "memory_bytes": 2 * gib}
    assert full["required"] == {"cpus": 5, "memory_bytes": 18 * gib, "scratch_bytes": 0}

    # MD with two sequential 1 CPU / 2 GB waiters -> still max (1 CPU / 2 GiB), not sum (2 CPU / 4 GiB)
    md_waiters = [
        _coord_component("workflows/experimental/molecular_dynamics/orchestrator.nf:MD_WAIT_FOR_REPLICAS", cpus=1, memory="2 GB"),
        _coord_component("workflows/experimental/molecular_dynamics/orchestrator.nf:MD_WAIT_FOR_ANALYSIS", cpus=1, memory="2 GB"),
    ]
    md_plan = SimpleNamespace(
        metadata=SimpleNamespace(static_components=(compute, *md_waiters), dynamic_templates=())
    )
    md_res = targets.selected_plan_target_resources(SimpleNamespace(id="colab:t4"), md_plan, gpu_ids=[0], scratch_bytes=0)
    assert md_res["coordinator_overlap"] == {"cpus": 1, "memory_bytes": 2 * gib}

    # Child subset plan remains monotonic (<= parent)
    child_plan = SimpleNamespace(
        metadata=SimpleNamespace(static_components=(compute, antibody_waiters[0]), dynamic_templates=())
    )
    child_res = targets.selected_plan_target_resources(SimpleNamespace(id="colab:t4"), child_plan, gpu_ids=[0], scratch_bytes=0)
    assert child_res["coordinator_overlap"]["cpus"] <= full["coordinator_overlap"]["cpus"]
    assert child_res["coordinator_overlap"]["memory_bytes"] <= full["coordinator_overlap"]["memory_bytes"]


# ---------------------------------------------------------------------------
# 7. True PATCH semantics + validation on PATCH /{id}/partition
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_patch_partition_true_partial_merge_null_reset_and_validation(db_factory):
    factory, _ = db_factory
    endpoint = "m-s-patch1"
    target_key = f"colab:{endpoint}"

    async with factory() as session:
        session.add(_make_colab_target(
            endpoint,
            partition={
                "max_vram_mb": 24000,
                "reserved_vram_mb": 4096,
                "max_concurrent_jobs": 2,
                "target_vram_fill": 0.85,
            },
        ))
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=_make_app(factory)), base_url="http://test") as client:
        # Partial PATCH changing ONLY max_vram_mb preserves reserved_vram_mb, max_concurrent_jobs, target_vram_fill!
        r1 = await client.patch(
            f"/api/execution-targets/{target_key}/partition",
            json={"max_vram_mb": 20000},
        )
        assert r1.status_code == 200, r1.text
        assert r1.json()["capabilities"]["scheduling"]["partition"] == {
            "max_vram_mb": 20000,
            "reserved_vram_mb": 4096,
            "max_concurrent_jobs": 2,
            "target_vram_fill": 0.85,
        }

        # Partial PATCH causing merged reserved_vram_mb >= max_vram_mb -> HTTP 422!
        r_bad_merge = await client.patch(
            f"/api/execution-targets/{target_key}/partition",
            json={"max_vram_mb": 4096},
        )
        assert r_bad_merge.status_code == 422

        r_bad_both = await client.patch(
            f"/api/execution-targets/{target_key}/partition",
            json={"max_vram_mb": 8000, "reserved_vram_mb": 9000},
        )
        assert r_bad_both.status_code == 422

        # Explicit reserved_vram_mb=null resets it to 0 without clobbering other fields!
        r_reset = await client.patch(
            f"/api/execution-targets/{target_key}/partition",
            json={"reserved_vram_mb": None},
        )
        assert r_reset.status_code == 200, r_reset.text
        assert r_reset.json()["capabilities"]["scheduling"]["partition"] == {
            "max_vram_mb": 20000,
            "reserved_vram_mb": 0,
            "max_concurrent_jobs": 2,
            "target_vram_fill": 0.85,
        }


# ---------------------------------------------------------------------------
# 8. Unattributed BMS VRAM non-double-counting + Nanopore physical headroom
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unattributed_bms_vram_not_double_counted_and_nanopore_physical_headroom(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    config_holder = [{
        "global": {
            "target_vram_fill": 0.90,
            "vram_safety_margin_mb": 0,
            "busy_threshold": 0.95,
            "cooldown_ms": 0,
            "nanopore_vram_fraction": 0.75,
        },
        "overrides": {},
        "concurrency_limits": {},
    }]
    monkeypatch.setattr(scheduler, "read_scheduler_config", lambda: config_holder[0])

    observed = {"total": 40000, "used": 10000}

    async def fake_telemetry(_target):
        return {
            "available": True,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "gpus": [{
                "index": 0,
                "uuid": "GPU-COLAB-0",
                "name": "A100",
                "memory_total_mb": observed["total"],
                "memory_used_mb": observed["used"],
                "utilization": 0,
            }],
            "gpu_processes": [],  # Unattributed (e.g. udocker / Colab container namespace)
        }

    monkeypatch.setattr(targets, "remote_target_telemetry", fake_telemetry)

    endpoint = "m-s-vram1"
    target_key = f"colab:{endpoint}"
    async with factory() as session:
        session.add(_make_colab_target(endpoint, partition={"reserved_vram_mb": 4000}))
        running = Job(
            id="bms-run-1",
            name="bms-run-1",
            model_id="cpu-only",
            mode="run",
            params={},
            status="running",
            queue_status="running",
            assigned_gpu=0,
            vram_estimate_mb=12000,
            execution_target_id=target_key,
            output_dir=str(tmp_path / "r1"),
            provenance={
                "remote_execution_assignment": {
                    "policy": "vram_packing",
                    "lease_id": "lease-r1",
                    "execution_target_id": target_key,
                    "root_job_id": "bms-run-1",
                    "gpu_indices": [0],
                    "admission_snapshot": {"required_per_gpu_mb": 12000, "devices": [{"gpu_index": 0, "gpu_uuid": "GPU-COLAB-0"}]},
                }
            },
        )
        candidate = Job(
            id="bms-cand-2",
            name="bms-cand-2",
            model_id="cpu-only",
            mode="run",
            params={},
            status="queued",
            queue_status="queued",
            paused=False,
            vram_estimate_mb=20000,
            execution_target_id=target_key,
            output_dir=str(tmp_path / "c2"),
        )
        session.add_all([running, candidate])
        await session.commit()

    # 40000 MB card, fill=0.90 -> 36000 fillable.
    # bms-run-1 reserves 12000 MB and actually uses 10000 MB (unattributed); reserved_vram_mb = 4000.
    # Without double-counting: effective_used = 4000 (reserve) + 12000 (shortfall) = 16000 -> 20000 MB fits!
    # (With the old double-counting bug: non_bms=10000 + shortfall=12000 = 22000 -> 22000+20000=42000 REJECTED!)
    async with factory() as session:
        cand = await session.get(Job, "bms-cand-2")
        assert await _claim_remote_job(session, cand, gpu_id=0, vram_estimate_mb=20000) is not None

    # Nanopore physical headroom against a live notebook:
    # 80 GB card, safety_margin=2048, fill=0.90 (73728), max_vram_mb=32000 (incoming_req=24000),
    # live notebook uses 52000 MB -> 52000 + 24000 + 2048 = 78048 > 73728 -> REJECTED!
    config_holder[0]["global"]["vram_safety_margin_mb"] = 2048
    observed["total"] = 81920
    observed["used"] = 52000
    ep_np = "m-s-np-oom"
    tk_np = f"colab:{ep_np}"
    async with factory() as session:
        session.add(_make_colab_target(ep_np, partition={"max_vram_mb": 32000}))
        session.add(Job(
            id="np-tight",
            name="np-tight",
            model_id="nanopore",
            mode="basecall_dna",
            params={},
            status="queued",
            queue_status="queued",
            paused=False,
            vram_estimate_mb=12288,
            execution_target_id=tk_np,
            output_dir=str(tmp_path / "np-tight"),
        ))
        await session.commit()

    async with factory() as session:
        assert await _claim_remote_job(session, await session.get(Job, "np-tight"), gpu_id=0, vram_estimate_mb=12288) is None

    # Also rejected when tiny max_vram_mb=12000 shrinks incoming_req below vram_estimate_mb=12288
    # and live notebook leaves only 9920 MB physically free on the card.
    config_holder[0]["global"]["vram_safety_margin_mb"] = 0
    observed["used"] = 72000
    async with factory() as session:
        row = await session.get(ExecutionTarget, tk_np)
        row.provider_metadata = {**row.provider_metadata, "partition": {"max_vram_mb": 12000}}
        await session.commit()
    async with factory() as session:
        assert await _claim_remote_job(session, await session.get(Job, "np-tight"), gpu_id=0, vram_estimate_mb=12288) is None


# ---------------------------------------------------------------------------
# 9. _process_cycle commits dirty session before _claim_remote_job & isolates launch errors
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_process_cycle_commits_dirty_session_before_claim_and_isolates_launch_errors(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    monkeypatch.setattr(
        scheduler,
        "read_scheduler_config",
        lambda: {
            "global": {
                "enabled": True,
                "target_vram_fill": 0.90,
                "vram_safety_margin_mb": 0,
                "busy_threshold": 0.95,
                "cooldown_ms": 0,
            },
            "overrides": {},
            "concurrency_limits": {},
        },
    )

    async def fake_telemetry(_target):
        return {
            "available": True,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "gpus": [{"index": 0, "uuid": "GPU-0", "name": "A100", "memory_total_mb": 40960, "memory_used_mb": 0, "utilization": 0}],
            "gpu_processes": [],
        }

    monkeypatch.setattr(targets, "remote_target_telemetry", fake_telemetry)

    ready_target = _make_colab_target("m-s-proc1")
    unready_target = _make_colab_target("m-s-proc-down", state="inactive", active=False)
    now = datetime.utcnow()
    async with factory() as session:
        session.add_all([
            ready_target,
            unready_target,
            Job(
                id="job-1-waiting",
                name="job-1-waiting",
                model_id="cpu-only",
                mode="run",
                params={},
                status="queued",
                queue_status="queued",
                paused=False,
                priority=10,
                vram_estimate_mb=4000,
                execution_target_id=unready_target.id,
                output_dir=str(tmp_path / "j1"),
                created_at=now - timedelta(seconds=30),
            ),
            Job(
                id="job-2-launch-fails",
                name="job-2-launch-fails",
                model_id="cpu-only",
                mode="run",
                params={},
                status="queued",
                queue_status="queued",
                paused=False,
                priority=5,
                vram_estimate_mb=4000,
                execution_target_id=ready_target.id,
                output_dir=str(tmp_path / "j2"),
                created_at=now - timedelta(seconds=20),
            ),
            Job(
                id="job-3-succeeds",
                name="job-3-succeeds",
                model_id="cpu-only",
                mode="run",
                params={},
                status="queued",
                queue_status="queued",
                paused=False,
                priority=1,
                vram_estimate_mb=4000,
                execution_target_id=ready_target.id,
                output_dir=str(tmp_path / "j3"),
                created_at=now - timedelta(seconds=10),
            ),
        ])
        await session.commit()

    begin_immediate_results: list[tuple[bool, bool]] = []
    real_begin_immediate = scheduler._begin_immediate_if_sqlite

    async def spy_begin_immediate(session, *, release_clean_read_tx: bool = False):
        was_dirty = bool(session.new or session.dirty or session.deleted)
        acquired = await real_begin_immediate(session, release_clean_read_tx=release_clean_read_tx)
        if release_clean_read_tx:
            begin_immediate_results.append((was_dirty, acquired))
        return acquired

    monkeypatch.setattr(scheduler, "_begin_immediate_if_sqlite", spy_begin_immediate)

    launched: list[str] = []

    async def fake_launch(*, job_id, **_kwargs):
        launched.append(job_id)
        if job_id == "job-2-launch-fails":
            raise RuntimeError("simulated spawn failure")

    orch = GPUOrchestrator(
        db_session_factory=factory,
        get_gpu_stats_fn=lambda: [],
        launch_nextflow_job_fn=fake_launch,
        poll_interval=60.0,
    )
    await orch._process_cycle()

    # Session was CLEAN and BEGIN IMMEDIATE succeeded for both claimed remote jobs!
    assert begin_immediate_results == [(False, True), (False, True)]
    # Launch failure on job-2 did NOT abort job-3!
    assert launched == ["job-2-launch-fails", "job-3-succeeds"]

    async with factory() as session:
        j1 = await session.get(Job, "job-1-waiting")
        j2 = await session.get(Job, "job-2-launch-fails")
        j3 = await session.get(Job, "job-3-succeeds")
        assert j1.remote_state == "waiting_target"
        assert j2.status == "failed"
        assert j2.remote_state == "launch_failed"
        assert j3.queue_status == "preparing"


# ---------------------------------------------------------------------------
# 10. telemetry_probe active_file + inactive_file, timeout=6,
#     telemetry.py cache_sig st_ino & Colab ControlMaster pruning
# ---------------------------------------------------------------------------


def test_telemetry_probe_subtracts_active_and_inactive_file_and_uses_6s_timeout(tmp_path, monkeypatch):
    cg_dir = tmp_path / "cg"
    cg_dir.mkdir()
    (cg_dir / "cgroup.controllers").write_text("cpu memory\n")
    (cg_dir / "memory.max").write_text("13631488000\n")
    (cg_dir / "memory.current").write_text("9000000000\n")
    (cg_dir / "memory.stat").write_text("anon 1000000000\nactive_file 3000000000\ninactive_file 4000000000\n")

    real_path = telemetry_probe.Path
    monkeypatch.setattr(telemetry_probe, "Path", lambda arg: real_path(cg_dir) if str(arg) == "/sys/fs/cgroup" else real_path(arg))

    timeouts: list[float] = []

    def fake_run(argv, **kwargs):
        timeouts.append(kwargs.get("timeout"))
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(telemetry_probe.subprocess, "run", fake_run)
    orig_read = telemetry_probe.read
    monkeypatch.setattr(
        telemetry_probe,
        "read",
        lambda p: "MemTotal:       16777216 kB\nMemAvailable:   12582912 kB\n" if str(p) == "/proc/meminfo" else orig_read(p),
    )

    snap = telemetry_probe.snapshot(str(tmp_path))
    # 9 GB - (3 GB active_file + 4 GB inactive_file) = 2 GB used!
    assert snap["ram"]["used_bytes"] == 2000000000
    assert timeouts == [6]

    # Also verify gpu_processes passes timeout=6 when an active attempt matches
    attempt = tmp_path / "attempts" / "att-t6"
    attempt.mkdir(parents=True)
    pid = os.getpid()
    boot = orig_read("/proc/sys/kernel/random/boot_id")
    ticks = telemetry_probe.process_identity(pid)[1]
    (attempt / "status.json").write_text(json.dumps({
        "job_id": "j1", "attempt_id": "att-t6", "boot_id": boot,
        "workflow_pid": pid, "workflow_start_ticks": ticks,
    }))
    (attempt / "execution-envelope.json").write_text(json.dumps({
        "job_id": "j1", "attempt_id": "att-t6", "execution_target_id": "colab:m-s-t6",
    }))
    timeouts.clear()
    telemetry_probe.gpu_processes(str(tmp_path))
    assert timeouts == [6]


@pytest.mark.asyncio
async def test_telemetry_snapshot_cache_includes_inode_and_pruning_closes_colab_master(db_factory, tmp_path, monkeypatch):
    import paths as paths_mod

    factory, _ = db_factory
    monkeypatch.setattr(paths_mod, "get_data_root", lambda: tmp_path)

    store = telemetry_mod.RemoteTelemetry(persist=True)
    snap_path = store._snapshot_path()
    worker = _make_colab_target("m-s-ino1")
    key = telemetry_mod.identity(worker)
    key_str = store._key_str(key)
    now_wall = datetime.now(timezone.utc).timestamp()

    payload_1 = json.dumps({
        "epoch": "ep-1",
        "sequence": 1,
        "entries": {key_str: {"epoch": "ep-1", "history": [[1, now_wall, {"available": True, "gpus": [{"index": 0}], "tag": "A"}]]}},
    }, separators=(",", ":"))
    payload_2 = json.dumps({
        "epoch": "ep-1",
        "sequence": 2,
        "entries": {key_str: {"epoch": "ep-1", "history": [[2, now_wall, {"available": True, "gpus": [{"index": 0}], "tag": "B"}]]}},
    }, separators=(",", ":"))
    assert len(payload_1) == len(payload_2)

    snap_path.write_text(payload_1, encoding="utf-8")
    orig_stat = snap_path.stat()
    entry1, seq1 = store._load_shared_entry(key)
    assert seq1 == 1 and entry1["history"][-1][-1]["tag"] == "A"

    # Replace via a new inode with the EXACT same mtime_ns and file size!
    tmp_swap = tmp_path / "swap.tmp"
    tmp_swap.write_text(payload_2, encoding="utf-8")
    os.utime(tmp_swap, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
    tmp_swap.replace(snap_path)
    new_stat = snap_path.stat()
    assert new_stat.st_size == orig_stat.st_size
    assert new_stat.st_mtime_ns == orig_stat.st_mtime_ns
    assert new_stat.st_ino != orig_stat.st_ino

    entry2, seq2 = store._load_shared_entry(key)
    assert seq2 == 2 and entry2["history"][-1][-1]["tag"] == "B"

    # Pruning an inactive Colab entry closes its ControlMaster in worker!
    closed_masters: list[str] = []

    async def fake_close(ep: str):
        closed_masters.append(ep)

    monkeypatch.setattr(colab_proxy_bridge.colab_control_master, "close_master", fake_close)
    store.entries[key] = {"history": deque(maxlen=5), "failures": 0, "due": 0, "epoch": "ep-1"}

    stop = asyncio.Event()

    async def stop_after_tick(coro, **_kw):
        coro.close()
        stop.set()
        raise asyncio.TimeoutError()

    monkeypatch.setattr(telemetry_mod.asyncio, "wait_for", stop_after_tick)
    await store.run(factory, stop)
    assert closed_masters == ["m-s-ino1"]
