"""Consolidated remote provisioning, workflow packs, preparation preview, and approved image selector suite.

Real offline cache helper, SQLite pools, and mounted FastAPI routes; no SSH hosts, providers, or model runs.
"""
from __future__ import annotations

import asyncio
from collections import Counter
import copy
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
import hashlib
from itertools import combinations
import json
import os
from pathlib import Path
import subprocess
import threading
from types import SimpleNamespace
from typing import Any
import uuid

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from component_runtime import NativeInvocation, SourceIdentity
from database import Base, ExecutionTarget, Job, get_session
import model_registry
from model_registry import (
    RuntimeDependencyRef,
    get_registry,
    native_checkpoint_dependencies,
    workflow_pack_components,
    workflow_pack_dependencies,
    workflow_pack_weight_groups,
)
import paths
from routers import jobs as jobs_router
from routers.execution_targets import provision_catalog, router as targets_router
from services import job_submission, nextflow
from services.remote_execution import (
    bundle,
    cache,
    executor as ex,
    images,
    managed_inventory,
    preloading as p,
    targets,
    telemetry,
)
from services.remote_execution.contracts import (
    DiscoveredExecutionTarget,
    ExecutionTargetInventoryResponse,
    PreloadProgress,
    ProvisionRequest,
    ProvisionSelection,
    RemoteAttemptStatus,
    WorkflowPackCatalogEntry,
    WorkflowPackRequest,
    WorkflowPackSelection,
    WorkflowProvisionSelection,
    WorkflowRuntimeSelection,
)
from tools import bms_artifact_cache, bms_managed_runtime
from lib.runtime_image_lifecycle import commit_release, transaction
from lib.shared_runtime_images import publish_image
from _remote_fixtures import independent_assets as assets, lifecycle_invocation
from test_multiworker_scheduling import workers
from test_remote_cache_integration import local_transport
from test_remote_preloading import settle, store


# Preserve the actual telemetry owner before shared fixtures replace transport leaves.
_ORIG_READ_TELEMETRY = targets.remote_target_telemetry
_PRELOAD_PHASES = ("checking", "transferring", "verifying", "cancelling", "recovery_blocked")
_STRUCTURE_SELECTION = WorkflowPackSelection(kind="workflow_pack", workflow_id="structure_prediction")
_PREVIEW_TARGET = SimpleNamespace(
    id="one", host="worker", port=22, username="root", remote_root="/worker", host_key_sha256="c" * 64
)


# ---------------------------------------------------------------------------
# 1. Provisioning DB session lifetime & preview hashing concurrency bounds
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def small_pool(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'pool.sqlite'}", pool_size=1, max_overflow=0, pool_timeout=0.5
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=True)
    monkeypatch.setattr(p, "current_source_identity", lambda: ("a" * 40, "b" * 40))
    async with factory() as session:
        session.add(
            ExecutionTarget(
                id="vast:1",
                provider="vast",
                provider_instance_id="1",
                active=True,
                state="ready",
                host="host",
                port=22,
                username="root",
                remote_root=str(tmp_path / "worker"),
                host_key_sha256="c" * 64,
                provider_metadata={
                    "inventory": {
                        "status": "complete",
                        "present": True,
                        "running": True,
                        "checked_at": datetime.utcnow().isoformat(),
                    }
                },
            )
        )
        await session.commit()
    yield engine, factory
    await engine.dispose()


async def _unrelated_get(factory):
    app = FastAPI()
    app.include_router(targets_router, prefix="/execution-targets")

    async def sessions():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = sessions
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await asyncio.wait_for(client.get("/execution-targets"), 2)
        assert response.status_code == 200, response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("admission", [False, True])
async def test_hashing_releases_request_connection_and_endpoint_cas(small_pool, assets, monkeypatch, admission):
    engine, factory = small_pool
    controller = p.PreloadController(factory)
    selection = ProvisionSelection(kind="model", model_id="protenix")
    async with factory() as session:
        preview = await controller.preview(session, "vast:1", selection)
    entered, release = threading.Event(), threading.Event()
    original = cache.independent_preview

    def blocked(*args):
        entered.set()
        assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(cache, "independent_preview", blocked)

    async def request():
        async with factory() as session:
            row = await session.get(ExecutionTarget, "vast:1")
            assert row.host == "host"
            if admission:
                return await controller.start(
                    session, "vast:1", ProvisionRequest(**selection.model_dump(), preview_sha256=preview.preview_sha256)
                )
            return await controller.preview(session, "vast:1", selection)

    task = asyncio.create_task(request())
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        assert engine.pool.checkedout() == 0
        await _unrelated_get(factory)
        async with factory() as session:
            (await session.get(ExecutionTarget, "vast:1")).host = "changed"
            await session.commit()
        release.set()
        if admission:
            with pytest.raises(p.ExecutionTargetError, match="changed"):
                await task
            assert not controller.tasks
        else:
            assert (await task).preview_sha256 == preview.preview_sha256
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await controller.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["none", "endpoint", "operation", "lease", "source"])
async def test_download_completion_has_no_connection_and_preserves_existing_fences(
    small_pool, assets, local_transport, monkeypatch, change
):
    engine, factory = small_pool
    controller = p.PreloadController(factory)
    entered, release = asyncio.Event(), asyncio.Event()
    original = cache.provision_cache

    async def blocked(**kwargs):
        receipt = await original(**kwargs)
        entered.set()
        await release.wait()
        return receipt

    monkeypatch.setattr(cache, "provision_cache", blocked)
    selection = ProvisionSelection(kind="model", model_id="protenix")
    async with factory() as session:
        preview = await controller.preview(session, "vast:1", selection)
        await controller.start(
            session, "vast:1", ProvisionRequest(**selection.model_dump(), preview_sha256=preview.preview_sha256)
        )
    try:
        await asyncio.wait_for(entered.wait(), 10)
        assert engine.pool.checkedout() == 0
        await _unrelated_get(factory)
        async with factory() as session:
            target = await session.get(ExecutionTarget, "vast:1")
            if change == "endpoint":
                target.host = "changed"
            elif change == "lease":
                target.leased_job_id = "other"
            elif change == "operation":
                target.provider_metadata = {
                    **target.provider_metadata,
                    "preload": {**target.provider_metadata["preload"], "operation_id": "replacement"},
                }
            await session.commit()
        if change == "source":
            monkeypatch.setattr(p, "current_source_identity", lambda: ("d" * 40, "e" * 40))
        release.set()
        await settle(controller)
        async with factory() as session:
            metadata = (await session.get(ExecutionTarget, "vast:1")).provider_metadata
            if change in {"none", "lease"}:
                assert metadata["preload"]["phase"] == "source_download_ready"
                assert metadata["artifact_inventory"]["artifacts"]
            else:
                assert "artifact_inventory" not in metadata
                if change == "operation":
                    assert metadata["preload"]["operation_id"] == "replacement"
                    assert metadata["preload"]["phase"] in p.PRELOAD_ACTIVE_PHASES
                else:
                    assert metadata["preload"]["phase"] == "recovery_blocked"
                    assert metadata["preload"]["recovery_required"] is True
    finally:
        release.set()
        await controller.close()


@pytest.mark.asyncio
async def test_preview_hashing_bound_includes_cancelled_threads(small_pool, assets, monkeypatch):
    engine, factory = small_pool
    controller = p.PreloadController(factory)
    selection = ProvisionSelection(kind="model", model_id="protenix")
    entered, release = threading.Event(), threading.Event()
    count_lock = threading.Lock()
    count = 0
    original = cache.independent_preview

    def blocked(*args):
        nonlocal count
        with count_lock:
            count += 1
            if count == 2:
                entered.set()
        assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(cache, "independent_preview", blocked)

    async def preview():
        async with factory() as session:
            return await controller.preview(session, "vast:1", selection)

    tasks = [asyncio.create_task(preview()) for _ in range(4)]
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        tasks[0].cancel()
        await _unrelated_get(factory)
        assert engine.pool.checkedout() == 0
        with count_lock:
            assert count == 2
        release.set()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        assert isinstance(results[0], asyncio.CancelledError)
        assert all(not isinstance(result, BaseException) for result in results[1:])
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await controller.close()


# ---------------------------------------------------------------------------
# 2. Download/compute concurrency & launch inventory refresh
# ---------------------------------------------------------------------------


async def _preparing_preload(worker_store, phase):
    now = datetime.utcnow()
    progress = PreloadProgress(
        operation_id="independent-download",
        source_revision="a" * 40,
        source_tree="b" * 40,
        request_sha256="c" * 64,
        phase=phase,
        message="Inert download fixture",
        started_at=now,
        updated_at=now,
        recovery_required=phase == "recovery_blocked",
    )
    async with worker_store() as session:
        target = await session.get(ExecutionTarget, "vast:2")
        target.remote_root = "/worker"
        target.provider_metadata = {**target.provider_metadata, "preload": progress.model_dump(mode="json")}
        await session.commit()
    return progress.model_dump(mode="json")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phase,shortage",
    [
        ("checking", None),
        ("transferring", "cpu"),
        ("verifying", "ram"),
        ("cancelling", "disk"),
        ("recovery_blocked", "vram"),
        ("recovery_blocked", None),
    ],
)
async def test_preload_keeps_telemetry_and_actual_resource_limits(workers, monkeypatch, phase, shortage):
    await _preparing_preload(workers, phase)
    sample: dict[str, Any] = dict(
        available=True,
        observed_at="inert",
        cpu={"allocated_cores": 8},
        ram={"limit_bytes": 1000, "used_bytes": 200},
        disk={"path": "/worker", "free_bytes": 500},
        gpus=[{"index": 0, "uuid": "GPU-0", "memory_total_mb": 24000, "memory_used_mb": 8000}],
    )
    if shortage == "cpu":
        sample["cpu"]["allocated_cores"] = 1
    elif shortage == "ram":
        sample["ram"]["used_bytes"] = 950
    elif shortage == "disk":
        sample["disk"]["free_bytes"] = 0
    elif shortage == "vram":
        sample["gpus"][0]["memory_total_mb"] = None
    monkeypatch.setattr(telemetry.remote_telemetry, "read", lambda *a, **kw: deepcopy(sample))
    monkeypatch.setattr(targets, "remote_target_telemetry", _ORIG_READ_TELEMETRY)
    async with workers() as session:
        target = await targets.get_ready_target(session, "vast:2")
        observed = await targets.remote_target_telemetry(target)
        assert observed["available"] is (shortage != "vram")
        status = await targets.target_status(session, target.id)
        assert status.capabilities["scheduling"]["new_work_ready"]
        assert status.preload.phase == phase
        request = dict(required_cpus=4, required_memory_bytes=100, required_scratch_bytes=200, gpu_ids=[0])
        if shortage:
            with pytest.raises(targets.ExecutionTargetError):
                await targets.admit_target_resources(target, **request)
        else:
            result = await targets.admit_target_resources(target, **request)
            assert result["required"] == {"cpus": 4, "memory_bytes": 100, "scratch_bytes": 200}
            assert result["devices"] == [{"gpu_index": 0, "gpu_uuid": "GPU-0"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", _PRELOAD_PHASES)
async def test_http_launch_preview_remains_available_during_preload(workers, monkeypatch, phase):
    original_preload = await _preparing_preload(workers, phase)
    calls = []

    def compile_preview(request, expansions):
        calls.append(request.model_dump())
        assert expansions == []
        return dict(
            schema="bms.job.execution-preview.v1",
            approval_digest="d" * 64,
            admissible=False,
            request=request.model_dump(),
            plan={},
            input_identities=[],
            generated_inputs=[],
            deferred_preparation=[],
            blockers=[{"code": "inert_fixture"}],
        )

    monkeypatch.setattr(job_submission, "_execution_plan_preview", compile_preview)
    app = FastAPI()
    app.include_router(jobs_router.router, prefix="/jobs")

    async def session():
        async with workers() as current:
            yield current

    app.dependency_overrides[get_session] = session
    app.dependency_overrides[jobs_router.get_experiment_session] = session
    payload = dict(
        name="preview only",
        model_id="boltz2",
        mode="predict",
        params={"sequence": "ACDEFG"},
        execution_target_id="vast:2",
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture") as client:
        response = await client.post("/jobs/execution-plan/preview", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["blockers"] == [{"code": "inert_fixture"}]
    assert len(calls) == 1 and calls[0]["execution_target_id"] == "vast:2"
    async with workers() as session:
        assert await session.scalar(select(func.count()).select_from(Job)) == 2
        target = await session.get(ExecutionTarget, "vast:2")
        assert target.provider_metadata["preload"] == original_preload
        assert target.leased_job_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "fresh",
        "stale",
        "unknown",
        "absent",
        "stopped",
        "inactive",
        "preload",
        "capacity",
        "endpoint",
        "fingerprint",
        "attachment",
        "runtime",
        "lease_epoch",
        "lease_owner",
        "cancelled",
    ],
)
async def test_bundle_preparation_refreshes_admission_without_retargeting(tmp_path, monkeypatch, change):
    class Clock(datetime):
        now_value = datetime.utcnow()

        @classmethod
        def utcnow(cls):
            return cls.now_value

    monkeypatch.setattr(targets, "datetime", Clock)
    url = f"sqlite+aiosqlite:///{tmp_path / 'state.sqlite'}"
    engine, writer_engine = create_async_engine(url), create_async_engine(url)
    assert engine.pool is not writer_engine.pool
    session_store = async_sessionmaker(engine, expire_on_commit=False)
    writer = async_sessionmaker(writer_engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    monkeypatch.setattr(ex, "async_session", session_store)
    monkeypatch.setattr(ex, "get_data_root", lambda: tmp_path)
    epoch = Clock.utcnow()
    async with session_store() as s:
        s.add(
            ExecutionTarget(
                id="vast:1",
                provider="vast",
                provider_instance_id="1",
                active=True,
                state="ready",
                host="worker.test",
                port=22,
                username="root",
                remote_root="/worker",
                host_key_sha256="fingerprint",
                activated_at=epoch,
                leased_job_id="job",
                lease_acquired_at=epoch,
                provider_metadata={
                    "inventory": {
                        "status": "complete",
                        "present": True,
                        "running": True,
                        "checked_at": epoch.isoformat(),
                    }
                },
            )
        )
        s.add(
            Job(
                id="job",
                name="job",
                model_id="boltz2",
                mode="predict",
                params={},
                status="queued",
                queue_status="preparing",
                remote_state="preparing",
                execution_target_id="vast:1",
                execution_source_revision="a" * 40,
                execution_source_tree="b" * 40,
                provenance={"remote_execution_assignment": {"claimed_at": epoch.isoformat() + "Z"}},
            )
        )
        await s.commit()

    async def inventory():
        return ExecutionTargetInventoryResponse(
            provider="vast",
            available=True,
            credential_configured=True,
            message="Complete owned inventory",
            instances=[
                DiscoveredExecutionTarget(
                    provider="vast",
                    provider_instance_id="1",
                    provider_state="running",
                    host="worker.test",
                    port=22,
                    username="root",
                    gpu_count=1,
                    gpu_name="Test GPU",
                    gpu_vram_mb=40960,
                )
            ],
        )

    monkeypatch.setattr(targets, "list_owned_instances", inventory)
    entered, release = threading.Event(), threading.Event()
    old_snapshots, admissions, staged, commands = [], [], [], []
    prepared_bundle = SimpleNamespace(
        attempt_id="attempt",
        envelope_sha256="hash",
        remote_attempt_dir="/worker/attempts/attempt",
        envelope=SimpleNamespace(
            source_revision="a" * 40,
            source_tree="b" * 40,
            environment={
                "BMS_TARGET_RESOURCES": json.dumps(
                    {"required": {"cpus": 1, "memory_bytes": 1, "scratch_bytes": 1}, "gpu_ids": [0]}
                )
            },
        ),
    )

    def prepare(**kwargs):
        old_snapshots.append(kwargs["target"].provider_metadata["inventory"]["checked_at"])
        entered.set()
        if not release.wait(10):
            raise TimeoutError("Inventory interleaving did not complete")
        return prepared_bundle

    def sample(target, **_):
        admissions.append(target.provider_metadata["inventory"]["checked_at"])
        return {
            "available": True,
            "observed_at": Clock.utcnow().isoformat(),
            "cpu": {"allocated_cores": 2},
            "ram": {"limit_bytes": 100, "used_bytes": 0},
            "disk": {"path": "/worker", "free_bytes": 0 if change == "capacity" else 100},
            "gpus": [{"index": 0, "uuid": "test-gpu", "memory_total_mb": 40960, "memory_used_mb": 0}],
        }

    async def noop(*_, **__):
        pass

    async def stage(*_):
        staged.append(True)

    async def remote(_connection, argv, **_):
        commands.append(argv[0])
        status = RemoteAttemptStatus(
            job_id="job",
            attempt_id="attempt",
            state="running",
            boot_id="test-boot",
            quiescent=False,
            started_at=Clock.utcnow(),
        )
        return SimpleNamespace(stdout=status.model_dump_json(), stderr="", returncode=0)

    monkeypatch.setattr(ex, "_verify_remote_runner", noop)
    monkeypatch.setattr(ex, "prepare_remote_bundle", prepare)
    monkeypatch.setattr(telemetry.remote_telemetry, "read", sample)
    monkeypatch.setattr(bundle, "bind_resource_admission", lambda value, admission, *, resource_monitor=None: value)
    monkeypatch.setattr(ex, "_archive_envelope", lambda *_: None)
    monkeypatch.setattr(ex, "_cleanup_local_bundle", lambda *_: None)
    monkeypatch.setattr(ex, "_stage_bundle", stage)
    monkeypatch.setattr(ex, "_worker_argv", lambda _, action, *__: [action])
    monkeypatch.setattr(ex, "run_remote", remote)
    monkeypatch.setattr(
        ex,
        "_remote_receipt",
        lambda b, t, **kw: {"attempt_id": b.attempt_id, "state": kw["state"], "lease_acquired_at": t.lease_acquired_at.isoformat()},
    )

    async def launch():
        async with session_store() as s:
            return await ex.launch_remote_job(
                s, await s.get(Job, "job"), command=["true"], native_invocation=lifecycle_invocation(["true"])
            )

    task = asyncio.create_task(launch())
    identity_changes = {"endpoint", "fingerprint", "attachment", "runtime", "lease_epoch", "lease_owner"}
    try:
        assert await asyncio.to_thread(entered.wait, 5), "Launch did not enter bundle preparation"
        Clock.now_value += timedelta(seconds=targets.INVENTORY_MAX_AGE_SECONDS + 1)
        async with writer() as s:
            if change != "stale":
                await targets.refresh_vast_targets(s)
            target = await s.get(ExecutionTarget, "vast:1")
            if change in {"unknown", "absent", "stopped"}:
                fields = {"unknown": {"status": "unknown"}, "absent": {"present": False}, "stopped": {"running": False}}[
                    change
                ]
                target.provider_metadata = {
                    **target.provider_metadata,
                    "inventory": {**target.provider_metadata["inventory"], **fields},
                }
            elif change == "inactive":
                target.active, target.state = False, "inactive"
            elif change == "preload":
                target.provider_metadata = {
                    **target.provider_metadata,
                    "preload": {"phase": "transferring", "operation_id": "new-preload"},
                }
            elif change == "endpoint":
                target.host = "other-worker.test"
            elif change == "fingerprint":
                target.host_key_sha256 = "new-fingerprint"
            elif change == "attachment":
                target.activated_at = Clock.utcnow()
            elif change == "runtime":
                target.capabilities = {
                    **target.capabilities,
                    "critical_runtime_binding": {"release_sha256": "replacement"},
                }
            elif change == "lease_epoch":
                target.lease_acquired_at = Clock.utcnow()
            elif change == "lease_owner":
                target.leased_job_id = "successor"
            elif change == "cancelled":
                job = await s.get(Job, "job")
                job.status, job.queue_status = "cancelled", "cancelled"
            await s.commit()
            assert targets.target_eligible(target) == (
                change in {"fresh", "preload", "capacity", "cancelled"} | identity_changes
            )
        release.set()
        if change in {"fresh", "preload"}:
            assert await asyncio.wait_for(task, 5) == "remote:attempt"
            assert staged == [True] and commands == ["prepare", "run"]
            assert admissions == [Clock.utcnow().isoformat()] * 2
            assert old_snapshots == [epoch.isoformat()]
            async with writer() as s:
                assert (await s.get(Job, "job")).status == "running"
        else:
            with pytest.raises(ex.RemoteExecutionError):
                await asyncio.wait_for(task, 5)
            assert not staged and not commands
            async with writer() as s:
                job = await s.get(Job, "job")
                target = await s.get(ExecutionTarget, "vast:1")
                if change in identity_changes:
                    assert job.status == "queued" and job.remote_attempt_id is None
                    assert target.leased_job_id == ("successor" if change == "lease_owner" else "job")
                elif change == "cancelled":
                    assert job.status == "cancelled" and job.remote_attempt_id is None
                else:
                    assert (job.status, job.remote_state) == ("failed", "launch_failed")
                    assert target.leased_job_id is None
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await engine.dispose()
        await writer_engine.dispose()


# ---------------------------------------------------------------------------
# 3. Structure workflow pack & selective component subsets
# ---------------------------------------------------------------------------


@pytest.fixture
def structure_pack_assets(assets):
    containers, weights = assets
    for ref in workflow_pack_dependencies("structure_prediction"):
        path = (containers if ref.kind == "image" else weights) / ref.relative_path
        if ref.relative_path in {"boltz", "esmfold2", "protenix/mmcif"}:
            path = path / "fixture.bin"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("inert fixture: " + ref.relative_path).encode())
    for ref in native_checkpoint_dependencies("RunBoltz", {})[0]:
        path = weights / ref.relative_path
        if path.name == "mols":
            path /= "inert.pkl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"inert selected Boltz member")
    for variant in ("fast", "full"):
        (weights / "esmfold2" / (variant + ".bin")).write_bytes(variant.encode())
    (weights / "esmfold2" / "alias.bin").symlink_to("fast.bin")
    return containers, weights


@pytest.mark.asyncio
async def test_mounted_preview_without_job_inputs_or_mutation(store, structure_pack_assets):
    app = FastAPI()
    app.include_router(targets_router, prefix="/execution-targets")
    controller = p.PreloadController(store)
    app.state.preload_controller = controller

    async def sessions():
        async with store() as session:
            yield session

    app.dependency_overrides[get_session] = sessions

    async def snapshot():
        async with store() as session:
            return [(j.id, j.status, j.params) for j in (await session.scalars(select(Job))).all()]

    before = await snapshot()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/execution-targets/vast:1/provision/preview", json=_STRUCTURE_SELECTION.model_dump()
            )
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["selection"] == _STRUCTURE_SELECTION.model_dump()
            assert body["blockers"] == [] and body["scientific_ready"] is False
            assert body["effective_params"] is None
            rejected = await client.post(
                "/execution-targets/vast:1/provision/preview",
                json={**_STRUCTURE_SELECTION.model_dump(), "sequence": "AAA"},
            )
            assert rejected.status_code == 422
        assert await snapshot() == before
        assert not controller.tasks
    finally:
        await controller.close()


def test_exact_pack_refs_exclude_bulk_templates():
    refs = [(r.kind, r.relative_path) for r in workflow_pack_dependencies("structure_prediction")]
    assert len(refs) == len(set(refs))
    assert {path for kind, path in refs if kind == "image"} == {
        "boltz2.sif",
        "fold-cp.sif",
        "protenix.sif",
        "esmfold2.sif",
        "pytorch_frustratometer.sif",
    }
    anchored, _ = native_checkpoint_dependencies(
        "ProtenixFromComplex", {"protenix_anchor_target": True, "protenix_use_template": False}
    )
    assert {path for kind, path in refs if kind == "weights"} == {
        "boltz",
        "esmfold2",
        *(d.relative_path for d in anchored),
    }
    assert ("weights", "protenix/mmcif") not in refs
    assert ("weights", "protenix/search_database/pdb_seqres_2022_09_28.fasta") not in refs
    assert get_registry().get_model("pytorch_frustratometer").enabled
    assert get_registry().get_model("rfantibody") is None
    with pytest.raises(ValueError):
        workflow_pack_dependencies("unknown")


@pytest.mark.parametrize(
    "extra",
    [dict(sequence="AAA"), dict(model_id="boltz2"), dict(workflow_request={}), dict(url="https://example.invalid")],
)
def test_closed_input_free_wire(extra):
    with pytest.raises(ValidationError):
        WorkflowPackSelection.model_validate({**_STRUCTURE_SELECTION.model_dump(), **extra})
    request = WorkflowPackRequest(**_STRUCTURE_SELECTION.model_dump(), preview_sha256="a" * 64)
    assert request.workflow_id == "structure_prediction"
    with pytest.raises(ValidationError):
        WorkflowPackSelection(kind="workflow_pack", workflow_id="protein_design")


@pytest.mark.asyncio
async def test_catalog_advertises_pack_not_internal_model():
    rows = [row.model_dump() for row in await provision_catalog()]
    expected = WorkflowPackCatalogEntry(
        kind="workflow_pack",
        workflow_id="structure_prediction",
        components=list(workflow_pack_components("structure_prediction")),
    ).model_dump()
    assert expected in rows
    assert {"kind": "model", "model_id": "pytorch_frustratometer"} in rows
    assert not any(row.get("model_id") == "rfantibody" for row in rows)
    assert {"kind": "image", "model_id": "boltz_cp_experimental"} in rows
    assert {"kind": "model", "model_id": "boltz_cp_experimental"} in rows


def test_preview_deduplicates_before_inventory_without_scientific_compilation(structure_pack_assets, monkeypatch):
    monkeypatch.setattr(
        nextflow,
        "compile_workflow_provision_request",
        lambda *a, **kw: pytest.fail("pack must not compile a scientific request"),
    )
    counts = Counter()
    original = cache._declared_runtime_records

    def counted(path, prefix, publication, **kwargs):
        counts[prefix] += 1
        return original(path, prefix, publication, **kwargs)

    monkeypatch.setattr(cache, "_declared_runtime_records", counted)
    preview, entries = cache.independent_preview(_STRUCTURE_SELECTION, _PREVIEW_TARGET)
    assert preview.blockers == []
    assert preview.effective_params is None and preview.plan_sha256 is None
    assert preview.scientific_ready is False
    assert counts["weights/boltz"] == 1
    assert counts["weights/esmfold2"] == 1
    assert all(count == 1 for count in counts.values())
    assert len(entries) == len({e.remote_destination for e in entries})
    by_name = {e.remote_destination: e for e in entries}
    alias = by_name["weights/esmfold2/alias.bin"]
    fast = by_name["weights/esmfold2/fast.bin"]
    assert alias.link_target is None and fast.link_target is None
    assert (alias.sha256, alias.size_bytes, alias.source) == (fast.sha256, fast.size_bytes, fast.source)
    assert {"weights/esmfold2/fast.bin", "weights/esmfold2/full.bin"} <= {e.remote_destination for e in entries}
    first = preview.preview_sha256
    (structure_pack_assets[1] / "boltz/fixture.bin").write_bytes(b"changed inert fixture")
    assert cache.independent_preview(_STRUCTURE_SELECTION, _PREVIEW_TARGET)[0].preview_sha256 != first


def test_optional_missing_asset_is_reported_without_acquisition(structure_pack_assets):
    (structure_pack_assets[1] / "protenix/common/release_date_cache.json").unlink()
    preview, _ = cache.independent_preview(_STRUCTURE_SELECTION, _PREVIEW_TARGET)
    assert not preview.estimates_complete
    assert preview.blockers == [
        "host_asset_unavailable: Install the selected assets on the host using managed setup "
        "(including any required license), then preview again. Worker/backend presence is separate."
    ]
    (structure_pack_assets[1] / "protenix/common/release_date_cache.json").write_bytes(b"restored fixture")
    repaired, _ = cache.independent_preview(_STRUCTURE_SELECTION, _PREVIEW_TARGET)
    assert repaired.estimates_complete and repaired.blockers == []


def test_layout_groups_match_native_members_without_rescan(structure_pack_assets, monkeypatch):
    entries = cache.independent_plan(_STRUCTURE_SELECTION)
    monkeypatch.setattr(cache, "_records_for_source", lambda *a: pytest.fail("layout must reuse inventory"))
    groups = cache.workflow_pack_weight_layouts(_STRUCTURE_SELECTION, entries)
    assert groups["boltz"] == groups["fold_cp"]
    assert groups["esmfold2_fast"] == groups["esmfold2_full"]
    metadata = workflow_pack_weight_groups("structure_prediction")
    assert set(groups) == set(metadata)

    def names(group):
        return {e.remote_destination.removeprefix("weights/") for e in groups[group]}

    assert names("protenix") == set(metadata["protenix"])
    assert names("protenix_anchored") == set(metadata["protenix_anchored"])
    assert names("boltz_protenix") == names("boltz") | names("protenix")
    native_boltz = tuple(d.relative_path for d in native_checkpoint_dependencies("RunBoltz", {})[0])
    assert metadata["boltz_native"] == native_boltz
    assert names("boltz_native") < names("boltz")
    assert names("boltz_native_protenix") == names("boltz_native") | names("protenix")
    assert names("protenix") < names("protenix_anchored")
    assert not any("templates" in name for name in groups)
    for rows in groups.values():
        digest, layout, _ = bms_artifact_cache.weight_layout(
            [
                dict(
                    name=e.remote_destination.removeprefix("weights/"),
                    sha256=e.sha256,
                    size_bytes=e.size_bytes,
                    mode=0o777 if e.link_target is not None else e.mode,
                    **({"target": e.link_target} if e.link_target is not None else {}),
                )
                for e in rows
            ]
        )
        assert len(digest) == 64 and layout


def test_manifest_uses_existing_opaque_worker_wire(structure_pack_assets):
    entries = cache.independent_plan(_STRUCTURE_SELECTION)
    manifest = managed_inventory.manifest_for(_STRUCTURE_SELECTION, entries, ("a" * 40, "b" * 40))
    assert WorkflowRuntimeSelection.model_validate(manifest["selection"]).kind == "workflow"
    assert "workflow_pack" not in str(manifest)
    bms_managed_runtime.validate_manifest(manifest, bms_artifact_cache)
    assert manifest == managed_inventory.manifest_for(_STRUCTURE_SELECTION, entries, ("a" * 40, "b" * 40))


def test_conflicting_identity_still_rejected_and_image_scope_unchanged(structure_pack_assets, monkeypatch):
    image = ProvisionSelection(kind="image", model_id="boltz_cp_experimental")
    assert [e.remote_destination for e in cache.independent_plan(image)] == ["containers/fold-cp.sif"]
    entries = cache.independent_plan(_STRUCTURE_SELECTION)
    monkeypatch.setattr(cache, "independent_plan", lambda _, **__: [*entries, replace(entries[0], sha256="0" * 64)])
    with pytest.raises(ValueError, match="Conflicting managed dependency destinations"):
        cache.independent_preview(_STRUCTURE_SELECTION, _PREVIEW_TARGET)


def _pack_refs(ids=None):
    return model_registry.workflow_pack_dependencies("structure_prediction", ids)


def _dep_keys(deps):
    return {(item.kind, item.relative_path) for item in deps}


def test_every_structure_subset_native_closure_and_full_compatibility():
    components = model_registry.workflow_pack_components("structure_prediction")
    ids = [item["model_id"] for item in components]
    assert {item["model_id"] for item in components if item["selected_by_default"]} == {
        "protenix",
        "pytorch_frustratometer",
    }
    assert _dep_keys(_pack_refs(ids)) == _dep_keys(_pack_refs())
    for count in range(len(ids) + 1):
        for subset in combinations(ids, count):
            actual = _pack_refs(subset)
            expected = set().union(*(_dep_keys(_pack_refs([name])) for name in subset))
            assert _dep_keys(actual) == expected
            assert len(actual) == len(expected)
            assert not any("mmcif" in item.relative_path or "search_database" in item.relative_path for item in actual)
    assert _dep_keys(_pack_refs(["pytorch_frustratometer"])) == _dep_keys(
        model_registry.model_runtime_dependencies("pytorch_frustratometer")
    )
    assert _dep_keys(_pack_refs(["boltz_cp_experimental"])) == _dep_keys(
        model_registry.model_runtime_dependencies("boltz_cp_experimental")
    )
    assert not any("esm" in item.relative_path for item in _pack_refs(["protenix", "pytorch_frustratometer"]))
    with pytest.raises(ValueError, match="Unknown workflow"):
        WorkflowPackSelection(kind="workflow_pack", workflow_id="structure_prediction", component_ids=["made_up"])


@pytest.fixture
def component_pack_assets(assets):
    for ref in _pack_refs():
        path = (assets[0] if ref.kind == "image" else assets[1]) / ref.relative_path
        if ref.relative_path in {"boltz", "esmfold2"}:
            path /= "fixture.bin"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("inert selected preparation " + ref.relative_path).encode())
    return assets


def test_selected_layouts_never_publish_partial_combined_consumers(component_pack_assets):
    selection = WorkflowPackSelection(
        kind="workflow_pack", workflow_id="structure_prediction", component_ids=["protenix", "pytorch_frustratometer"]
    )
    entries = cache.independent_plan(selection, publication={})
    groups = cache.workflow_pack_weight_layouts(selection, entries)
    assert set(groups) == {"protenix", "protenix_anchored"}
    assert all(groups.values())
    assert not any("esm" in entry.remote_destination or "boltz" in entry.remote_destination for entry in entries)


@pytest.mark.asyncio
async def test_catalog_preview_start_readback_exact_subset(store, component_pack_assets, local_transport, tmp_path):
    async with store() as session:
        await session.execute(delete(Job))
        target = await session.get(ExecutionTarget, "vast:1")
        target.remote_root = str(tmp_path / "worker")
        await session.commit()
    controller = p.PreloadController(store)
    app = FastAPI()
    app.include_router(targets_router, prefix="/api/execution-targets")
    app.state.preload_controller = controller

    async def sessions():
        async with store() as session:
            yield session

    app.dependency_overrides[get_session] = sessions
    prefix = "/api/execution-targets/vast:1"
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            catalog = (await client.get("/api/execution-targets/provision/catalog")).json()
            pack = next(item for item in catalog if item.get("workflow_id") == "structure_prediction")
            assert pack["components"] == list(model_registry.workflow_pack_components("structure_prediction"))
            selection = {key: pack[key] for key in ("kind", "workflow_id")}
            selection["component_ids"] = sorted(
                item["model_id"] for item in pack["components"] if item["selected_by_default"]
            )
            schema = app.openapi()["components"]["schemas"]["WorkflowPackSelection"]
            assert "component_ids" in schema["properties"]
            full = (
                await client.post(
                    prefix + "/provision/preview", json={key: selection[key] for key in ("kind", "workflow_id")}
                )
            ).json()
            response = await client.post(prefix + "/provision/preview", json=selection)
            assert response.status_code == 200, response.text
            preview = response.json()
            assert preview["selection"] == selection
            assert not preview["blockers"] and preview["effective_params"] is None
            assert preview["total_bytes"] < full["total_bytes"]
            assert preview["total_bytes"] == sum(item["size_bytes"] for item in preview["artifacts"])
            assert not any("esm" in item["name"] or "boltz" in item["name"] for item in preview["artifacts"])
            request = {**selection, "preview_sha256": preview["preview_sha256"]}
            for changed in ([], ["esmfold2"], None):
                rejected = await client.post(prefix + "/provision", json={**request, "component_ids": changed})
                assert rejected.status_code == 409, rejected.text
            assert not local_transport[0] and not local_transport[1]
            response = await client.post(prefix + "/provision", json=request)
            assert response.status_code == 202, response.text
            await settle(controller)
            inventory = (await client.get(prefix + "/artifact-inventory")).json()
            assert inventory["state"] == "download_verified"
            assert inventory["selection"] == selection
            assert inventory["artifacts"] == preview["artifacts"]
            other = {**selection, "component_ids": ["esmfold2"]}
            other_preview = (await client.post(prefix + "/provision/preview", json=other)).json()
            started = await client.post(
                prefix + "/provision", json={**other, "preview_sha256": other_preview["preview_sha256"]}
            )
            assert started.status_code == 202, started.text
            await settle(controller)
            other_inventory = (await client.get(prefix + "/artifact-inventory")).json()
            assert other_inventory["state"] == "download_verified"
            assert other_inventory["selection"] == other
            assert other_inventory["artifacts"] == other_preview["artifacts"]
            empty = (await client.post(prefix + "/provision/preview", json={**selection, "component_ids": []})).json()
            assert empty["selection"]["component_ids"] == [] and empty["artifacts"] == []
            for artifact in inventory["artifacts"]:
                digest = artifact["sha256"]
                obj = (
                    tmp_path / "worker/cache/runtime-images/objects/sha256" / digest / "runtime.sif"
                    if artifact["name"].endswith(".sif")
                    else tmp_path / "worker/cache/artifacts/v1/objects/sha256" / digest[:2] / digest
                )
                assert obj.exists()
            async with store() as session:
                assert await session.scalar(select(func.count()).select_from(Job)) == 0
    finally:
        await controller.close()


# ---------------------------------------------------------------------------
# 4. Independent provisioning & preparation preview wire contracts
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mounted_independent_readback_reuse_corruption_and_staleness(store, assets, local_transport, tmp_path):
    async with store() as s:
        await s.execute(delete(Job))
        target = await s.get(ExecutionTarget, "vast:1")
        target.remote_root = str(tmp_path / "worker")
        await s.commit()
    controller = p.PreloadController(store)
    app = FastAPI()
    app.include_router(targets_router, prefix="/execution-targets")
    app.state.preload_controller = controller

    async def sessions():
        async with store() as s:
            yield s

    app.dependency_overrides[get_session] = sessions
    calls, uploads = local_transport
    prefix = "/execution-targets/vast:1"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        catalog = (await client.get("/execution-targets/provision/catalog")).json()
        assert {"kind": "model", "model_id": "protenix"} in catalog
        assert {"kind": "model", "model_id": "boltz2"} in catalog
        assert (await client.get(prefix + "/artifact-inventory")).json() is None
        selection = {"kind": "model", "model_id": "protenix"}
        for bad in ({**selection, "url": "https://example.invalid"}, {**selection, "path": "/etc/passwd"}):
            assert (await client.post(prefix + "/provision/preview", json=bad)).status_code == 422
        blocked = await client.post(prefix + "/provision/preview", json={"kind": "model", "model_id": "boltz2"})
        assert blocked.status_code == 200
        assert blocked.json()["blockers"]
        response = await client.post(prefix + "/provision/preview", json=selection)
        assert response.status_code == 200, response.text
        preview = response.json()
        assert preview["scientific_ready"] is False
        assert len(preview["artifacts"]) == 2
        assert preview["total_bytes"] == sum(
            path.stat().st_size for path in [assets[0] / "protenix.sif", assets[1] / "protenix/model.pt"]
        )
        assert not calls and not uploads
        request = {**selection, "preview_sha256": preview["preview_sha256"]}
        assert (await client.post(prefix + "/provision", json={**request, "preview_sha256": "0" * 64})).status_code == 409
        for expected_uploads in (2, 2, 2):
            response = await client.post(prefix + "/provision", json=request)
            assert response.status_code == 202, response.text
            await settle(controller)
            inventory = (await client.get(prefix + "/artifact-inventory")).json()
            assert inventory is not None, (await client.get("/execution-targets")).text
            assert inventory["state"] == "download_verified"
            assert inventory["scientific_ready"] is False
            assert inventory["artifacts"] == preview["artifacts"]
            assert len(uploads) == expected_uploads
            for artifact in inventory["artifacts"]:
                digest = artifact["sha256"]
                obj = (
                    tmp_path / "worker/cache/runtime-images/objects/sha256" / digest / "runtime.sif"
                    if artifact["name"].endswith(".sif")
                    else tmp_path / "worker/cache/artifacts/v1/objects/sha256" / digest[:2] / digest
                )
                assert hashlib.sha256(obj.read_bytes()).hexdigest() == digest
            image = next(a for a in inventory["artifacts"] if a["name"].endswith(".sif"))
            image_obj = tmp_path / "worker/cache/runtime-images/objects/sha256" / image["sha256"] / "runtime.sif"
            assert image_obj.stat().st_mode & 0o777 == 0o400
        image_obj.chmod(0o600)
        image_obj.write_bytes(b"damaged published image")
        response = await client.post(prefix + "/provision", json=request)
        assert response.status_code == 202, response.text
        await settle(controller)
        async with store() as s:
            target = await s.get(ExecutionTarget, "vast:1")
            assert target.provider_metadata["preload"]["phase"] == "recovery_blocked"
        assert image_obj.read_bytes() == b"damaged published image"
        assert len(uploads) == 2
        assert (await client.get(prefix + "/artifact-inventory")).json()["artifacts"] == preview["artifacts"]
        assert not (tmp_path / "worker/attempts").exists()
        async with store() as s:
            assert await s.scalar(select(func.count()).select_from(Job)) == 0
            target = await s.get(ExecutionTarget, "vast:1")
            raw = dict(target.provider_metadata)
            raw["artifact_inventory"] = {
                **raw["artifact_inventory"],
                "observed_at": (datetime.utcnow() - timedelta(hours=1)).isoformat(),
            }
            target.provider_metadata = raw
            await s.commit()
        assert (await client.get(prefix + "/artifact-inventory")).json()["state"] == "stale"
    await controller.close()


def test_explicit_image_selection_requires_real_retained_reference(assets, tmp_path, monkeypatch):
    from services.remote_execution.images import image_reference

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    from publish_runtime_images import publish_references

    root = Path(os.environ["BMS_RUNTIME_IMAGE_STORE"])
    source = assets[0] / "protenix.sif"
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    monkeypatch.setenv("BMS_PROTENIX_CONTAINER_PATH", str(source))
    with pytest.raises(ValueError, match="not a retained managed reference"):
        cache.independent_plan(ProvisionSelection(kind="image", model_id="protenix"))
    publish_references(root, "development", {"BMS_PROTENIX_CONTAINER_PATH": {"source": str(source), "sha256": digest}})
    selected = root / "objects/sha256" / digest / "runtime.sif"
    monkeypatch.setenv("BMS_PROTENIX_CONTAINER_PATH", str(selected))
    assert image_reference("protenix.sif", assets[0]) == (selected, digest)
    entries = cache.independent_plan(ProvisionSelection(kind="image", model_id="protenix"))
    assert len(entries) == 1 and entries[0].source == selected and entries[0].sha256 == digest
    selected.parent.chmod(0o700)
    selected.unlink()
    selected.symlink_to(source)
    selected.parent.chmod(0o500)
    with pytest.raises((ValueError, RuntimeError, OSError)):
        cache.independent_plan(ProvisionSelection(kind="image", model_id="protenix"))


def test_model_requires_weights_image_does_not_and_preview_binds_bytes(assets, tmp_path):
    selection = ProvisionSelection(kind="model", model_id="protenix")
    first, _ = cache.independent_preview(selection, _PREVIEW_TARGET)
    (assets[1] / "protenix/model.pt").write_bytes(b"changed")
    second, _ = cache.independent_preview(selection, _PREVIEW_TARGET)
    assert second.preview_sha256 != first.preview_sha256
    (assets[1] / "protenix/model.pt").unlink()
    with pytest.raises(bundle.RemoteBundleError, match="empty"):
        cache.independent_plan(selection)
    assert len(cache.independent_plan(ProvisionSelection(kind="image", model_id="protenix"))) == 1
    outside = tmp_path / "outside-weights"
    outside.mkdir()
    (outside / "model.pt").write_bytes(b"uncontained fixture weights")
    (assets[1] / "protenix").rmdir()
    (assets[1] / "protenix").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="contained"):
        cache.independent_plan(selection)


@pytest.mark.asyncio
@pytest.mark.parametrize("corruption", ["bytes", "size"])
async def test_cold_ingestion_refuses_wrong_bytes_or_size(assets, local_transport, tmp_path, monkeypatch, corruption):
    connection = SimpleNamespace(remote_root=str(tmp_path / "worker"))
    entries = cache.independent_plan(ProvisionSelection(kind="image", model_id="protenix"))
    original = cache.rsync_to_remote

    async def corrupt_upload(connection, source, destination, **kwargs):
        await original(connection, source, destination, **kwargs)
        Path(destination).write_bytes(b"x" * (entries[0].size_bytes + (corruption == "size")))

    monkeypatch.setattr(cache, "rsync_to_remote", corrupt_upload)
    with pytest.raises(subprocess.CalledProcessError):
        await cache.provision_cache(
            connection=connection,
            entries=entries,
            operation_id=str(uuid.uuid4()),
            progress=cache._noop,
            check_fence=cache._noop,
        )
    obj = tmp_path / "worker/cache/runtime-images/objects/sha256" / entries[0].sha256 / "runtime.sif"
    assert not obj.exists()


@pytest.mark.asyncio
async def test_readback_detects_post_ingest_corruption(assets, local_transport, tmp_path):
    connection = SimpleNamespace(remote_root=str(tmp_path / "worker"))
    entries = cache.independent_plan(ProvisionSelection(kind="image", model_id="protenix"))

    async def download():
        return await cache.provision_cache(
            connection=connection,
            entries=entries,
            operation_id=str(uuid.uuid4()),
            progress=cache._noop,
            check_fence=cache._noop,
        )

    receipts = await download()
    worker_store = bms_artifact_cache.Cache(tmp_path / "worker/cache/artifacts/v1")
    obj = worker_store.image_store / "objects/sha256" / entries[0].sha256 / "runtime.sif"
    inode = obj.stat().st_ino
    obj.chmod(0o600)
    obj.write_bytes(b"x" * entries[0].size_bytes)
    obj.chmod(0o400)
    assert await download() == receipts
    assert obj.stat().st_ino == inode and obj.read_bytes() == b"x" * entries[0].size_bytes
    assert len(local_transport[1]) == 1
    with pytest.raises(RuntimeError, match="SHA-256"):
        bms_artifact_cache.runtime_images().verify_image(obj, entries[0].sha256)


def test_launch_and_independent_resolve_identical_reviewed_assets(assets, monkeypatch, tmp_path):
    (assets[1] / "protenix/model.pt").unlink()
    for member in (
        "checkpoint/protenix-v2.pt",
        "common/components.cif",
        "common/components.cif.rdkit_mol.pkl",
        "common/clusters-by-entity-40.txt",
        "common/obsolete_release_date.csv",
    ):
        path = assets[1] / "protenix" / member
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("controlled native asset " + member).encode())
    data = tmp_path / "data"
    (data / "runtime/cm-api-python/current").mkdir(parents=True)
    monkeypatch.delenv("BMS_CM_API_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(bundle, "get_container_dir", lambda: assets[0])
    monkeypatch.setattr(bundle, "get_weights_root", lambda: assets[1])
    monkeypatch.setattr(bundle, "get_data_root", lambda: data)
    settings = {"pred_method": "protenix", "protenix_use_msa": False, "run_frustratometer": False}
    plan = nextflow.build_selected_execution_plan(
        model_id="protenix",
        mode="predict",
        entrypoint="workflows/structure_prediction.nf",
        requested=settings,
        effective=settings,
        native_parameters={},
        source_identity=SourceIdentity("a" * 40, "b" * 40),
    )
    launched = bundle._runtime_assets("protenix", "predict", {}, selected_plan=plan)
    records = [
        r for path, prefix in launched if prefix != "support-python" for r in bundle._records_for_source(path, prefix, "runtime")
    ]
    provisioned = cache.independent_plan(ProvisionSelection(kind="model", model_id="protenix"))
    assert {(r.relative_path, r.sha256, r.size_bytes) for r in records} == {
        (r.remote_destination, r.sha256, r.size_bytes) for r in provisioned
    }


@pytest.mark.asyncio
async def test_caliby_catalog_and_default_prewarm_match_selected_launch(assets, monkeypatch):
    catalog = {(row.kind, row.model_id) for row in await provision_catalog() if row.kind in {"model", "image"}}
    assert {("model", "caliby_binder"), ("image", "caliby_binder")} <= catalog
    assert ("model", "caliby_experimental") in catalog
    containers, weights = assets
    (containers / "caliby.sif").write_bytes(b"fixture caliby image; not executable")
    checkpoint = weights / "caliby/model_params/caliby/soluble_caliby_v1.ckpt"
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_bytes(b"fixture selected checkpoint")
    (checkpoint.parent / "caliby.ckpt").write_bytes(b"unselected fixture checkpoint")
    (weights / "caliby/model_params/af2").mkdir()
    (weights / "caliby/model_params/af2/unselected").write_bytes(b"optional fixture")
    monkeypatch.setattr(bundle, "get_container_dir", lambda: containers)
    monkeypatch.setattr(bundle, "get_weights_root", lambda: weights)
    params = {"caliby_model_name": "soluble_caliby_v1", "caliby_run_self_consistency_eval": False}
    plan = nextflow.build_selected_execution_plan(
        model_id="caliby_binder",
        mode="design",
        entrypoint="workflows/caliby_binder.nf",
        requested=params,
        effective=params,
        native_parameters=params,
        source_identity=SourceIdentity("a" * 40, "b" * 40),
    )
    launched = bundle._runtime_assets(
        "caliby_binder", "design", params, selected_plan=plan, only_kinds=frozenset({"image", "weights"})
    )
    records = [r for path, prefix in launched for r in bundle._records_for_source(path, prefix, "runtime")]
    provisioned = cache.independent_plan(ProvisionSelection(kind="model", model_id="caliby_binder"))
    assert {(r.relative_path, r.sha256, r.size_bytes) for r in records} == {
        (r.remote_destination, r.sha256, r.size_bytes) for r in provisioned
    }
    assert {r.remote_destination for r in provisioned} == {
        "containers/caliby.sif",
        "weights/caliby/model_params/caliby/soluble_caliby_v1.ckpt",
    }
    checkpoint.unlink()
    with pytest.raises((ValueError, FileNotFoundError, bundle.RemoteBundleError)):
        cache.independent_plan(ProvisionSelection(kind="model", model_id="caliby_binder"))
    assert len(cache.independent_plan(ProvisionSelection(kind="image", model_id="caliby_binder"))) == 1


@pytest.mark.parametrize("path", ["/absolute", "../escape", "nested/../escape", "nested//member", "nested/./member"])
def test_runtime_dependency_members_remain_contained(path):
    with pytest.raises(ValueError):
        RuntimeDependencyRef(kind="weights", relative_path=path)


@pytest.mark.asyncio
async def test_missing_host_assets_are_actionable_and_cannot_start(store, assets):
    async with store() as session:
        await session.execute(delete(Job))
        await session.commit()
    controller = p.PreloadController(store)
    app = FastAPI()
    app.include_router(targets_router, prefix="/execution-targets")
    app.state.preload_controller = controller

    async def sessions():
        async with store() as session:
            yield session

    app.dependency_overrides[get_session] = sessions
    prefix = "/execution-targets/vast:1/provision"
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            selection = {"kind": "model", "model_id": "boltz2"}
            response = await client.post(prefix + "/preview", json=selection)
            assert response.status_code == 200, response.text
            preview = response.json()
            assert preview["blockers"]
            # Wire-equality contract shared with frontend blocked-preparation-preview.json fixture.
            wire_fixture = (
                Path(__file__).resolve().parents[2] / "frontend/tests/fixtures/blocked-preparation-preview.json"
            )
            assert preview == json.loads(wire_fixture.read_text())
            if evidence := os.environ.get("BMS_PREPARATION_WIRE_DIR"):
                Path(evidence, "blocked-preview.json").write_text(json.dumps(preview, indent=2))
            assert "host_asset_unavailable" in preview["blockers"][0]
            assert preview["estimates_complete"] is False
            assert preview["destination"]["target_id"] == "vast:1"
            assert {r["name"] for r in preview["dependencies"]} == {"containers/boltz2.sif", "weights/boltz"}
            assert all(r["sha256"] is None and r["size_bytes"] is None for r in preview["dependencies"])
            request = {**selection, "preview_sha256": preview["preview_sha256"]}
            rejected = await client.post(prefix, json=request)
            assert rejected.status_code == 409
            assert "blockers" in rejected.json()["detail"]
            assert not controller.tasks
            (assets[0] / "boltz2.sif").write_bytes(b"controlled image")
            (assets[1] / "boltz").mkdir()
            (assets[1] / "boltz/model.pt").write_bytes(b"controlled weights")
            ready = (await client.post(prefix + "/preview", json=selection)).json()
            assert ready["blockers"] == []
            assert ready["estimates_complete"] is True
            assert ready["preview_sha256"] != preview["preview_sha256"]
            assert (await client.post(prefix, json=request)).status_code == 409
    finally:
        await controller.close()


@pytest.mark.asyncio
async def test_scoped_image_catalog_is_not_composed_model_closure(assets, monkeypatch):
    monkeypatch.setenv("BMS_FEATURE_MOLECULAR_DYNAMICS", "1")
    catalog = [r.model_dump() for r in await provision_catalog()]
    for model, image in [("boltzgen", "boltzgen.sif"), ("molecular_dynamics", "gromacs-md-2026.2.sif")]:
        assert {"kind": "image", "model_id": model} in catalog
        assert {"kind": "model", "model_id": model} not in catalog
        (assets[0] / image).write_bytes(b"controlled image")
        image_preview, entries = cache.independent_preview(ProvisionSelection(kind="image", model_id=model), _PREVIEW_TARGET)
        assert not image_preview.blockers and len(entries) == 1
        assert entries[0].remote_destination == "containers/" + image
        blocked, entries = cache.independent_preview(ProvisionSelection(kind="model", model_id=model), _PREVIEW_TARGET)
        assert blocked.blockers[0].startswith("binding_unavailable:") and not entries
    model = "protein_modification_experimental"
    assert {"kind": "image", "model_id": model} in catalog
    assert {"kind": "model", "model_id": model} in catalog
    selection = ProvisionSelection(kind="image", model_id=model)
    blocked, entries = cache.independent_preview(selection, _PREVIEW_TARGET)
    assert blocked.blockers and not entries
    (assets[0] / "foundry.sif").write_bytes(b"controlled image")
    ready, entries = cache.independent_preview(selection, _PREVIEW_TARGET)
    assert not ready.blockers and len(entries) == 1
    assert entries[0].remote_destination == "containers/foundry.sif"
    assert {"kind": "image", "model_id": "boltz_cp_experimental"} in catalog
    assert {"kind": "model", "model_id": "boltz_cp_experimental"} in catalog
    assert not any(r.get("model_id") in {"antibody_child"} for r in catalog)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model, settings",
    [
        ("protenix", {"protenix_use_msa": False, "run_frustratometer": False, "seeds": [7]}),
        (
            "esmfold2",
            {
                "pred_method": "esmfold2",
                "structure_validator": "esmfold2",
                "model_variant": "fast",
                "local_files_only": True,
                "run_frustratometer": False,
            },
        ),
    ],
)
async def test_unsaved_workflow_missing_assets_keeps_native_settings(assets, monkeypatch, model, settings):
    monkeypatch.setattr(bundle, "get_container_dir", lambda: assets[0])
    monkeypatch.setattr(bundle, "get_weights_root", lambda: assets[1])
    identity = SourceIdentity.from_checkout(paths.get_code_root())
    source = (identity.revision, identity.tree)
    monkeypatch.setattr(cache, "current_source_identity", lambda: source)
    selection = WorkflowProvisionSelection(
        kind="workflow",
        workflow_request=dict(name="Unsaved", model_id=model, mode="predict", params={"sequence": "ACDE", **settings}),
    )
    (assets[0] / "protenix.sif").unlink()
    preview, entries = cache.independent_preview(selection, _PREVIEW_TARGET)
    assert preview.blockers[0].startswith("host_asset_unavailable:") and not entries
    assert preview.plan_sha256
    assert any(d.name == f"containers/{model}.sif" for d in preview.dependencies)
    for key, value in settings.items():
        assert preview.selection.workflow_request.params[key] == value
    expected = nextflow.compile_workflow_provision_request(selection.workflow_request).execution_plan
    assert preview.effective_params == json.loads(expected.effective_json)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["model", "workflow"])
async def test_hf_weight_aliases_prepare_without_duplicate_objects(store, assets, local_transport, tmp_path, monkeypatch, kind):
    source = SourceIdentity("a" * 40, "b" * 40)
    monkeypatch.setattr(SourceIdentity, "from_checkout", classmethod(lambda cls, *args: source))
    monkeypatch.setattr(cache, "current_source_identity", lambda *args: (source.revision, source.tree))
    monkeypatch.setattr(bundle, "get_container_dir", lambda: assets[0])
    monkeypatch.setattr(bundle, "get_weights_root", lambda: assets[1])
    (assets[0] / "esmfold2.sif").write_bytes(b"controlled image")
    root = assets[1] / "esmfold2"
    (root / "snapshots/revision").mkdir(parents=True)
    (root / "model.pt").write_bytes(b"controlled weight")
    (root / "snapshots/revision/model.pt").symlink_to("../../model.pt")
    selection = (
        {"kind": "model", "model_id": "esmfold2"}
        if kind == "model"
        else {
            "kind": "workflow",
            "workflow_request": {
                "name": "Unsaved HF",
                "model_id": "esmfold2",
                "mode": "predict",
                "params": {
                    "sequence": "ACDE",
                    "pred_method": "esmfold2",
                    "model_variant": "fast",
                    "local_files_only": True,
                    "run_frustratometer": False,
                },
            },
        }
    )
    selected = ProvisionSelection(**selection) if kind == "model" else WorkflowProvisionSelection(**selection)
    preview, entries = cache.independent_preview(selected, _PREVIEW_TARGET)
    assert not preview.blockers
    assert len(entries) == 3
    async with store() as session:
        await session.execute(delete(Job))
        row = await session.get(ExecutionTarget, "vast:1")
        row.remote_root = str(tmp_path / "worker")
        await session.commit()
    controller = p.PreloadController(store)
    app = FastAPI()
    app.include_router(targets_router, prefix="/execution-targets")
    app.state.preload_controller = controller

    async def sessions():
        async with store() as session:
            yield session

    app.dependency_overrides[get_session] = sessions
    prefix = "/execution-targets/vast:1/provision"
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(prefix + "/preview", json=selection)
            assert response.status_code == 200, response.text
            approved = response.json()
            response = await client.post(prefix, json={**selection, "preview_sha256": approved["preview_sha256"]})
            assert response.status_code == 202, response.text
            await settle(controller)
            async with store() as session:
                row = await session.get(ExecutionTarget, "vast:1")
                assert row.provider_metadata["preload"]["phase"] == "source_download_ready", row.provider_metadata["preload"]
            installed = list((tmp_path / "worker/cache/artifacts/v1/weights").rglob("snapshots/revision/model.pt"))
            assert len(installed) == 1
            assert not installed[0].is_symlink()
            assert not installed[0].stat().st_mode & 0o222
            assert installed[0].read_bytes() == (root / "model.pt").read_bytes()
            _, uploads = local_transport
            assert len(uploads) == 2
            response = await client.post(prefix, json={**selection, "preview_sha256": approved["preview_sha256"]})
            assert response.status_code == 202, response.text
            await settle(controller)
            assert len(uploads) == 2
            async with store() as session:
                row = await session.get(ExecutionTarget, "vast:1")
                assert row.provider_metadata["preload"]["phase"] == "source_download_ready"
                assert len(row.provider_metadata["artifact_inventory"]["artifacts"]) == 3
                assert "managed_inventory" not in row.provider_metadata
                assert (
                    row.provider_metadata["preload"]["message"]
                    == "Downloads complete; source cached and 1 shared weight layouts prepared"
                )
            manifest = managed_inventory.manifest_for(selected, entries, (source.revision, source.tree))
            assert not any(r.get("kind") == "runtime_link" for r in manifest["artifacts"])
            legacy = copy.deepcopy(manifest)
            link = next(r for r in legacy["artifacts"] if r["name"].endswith("snapshots/revision/model.pt"))
            target_link = "../../model.pt"
            link.update(
                kind="runtime_link",
                mode=0o777,
                target=target_link,
                sha256=hashlib.sha256(target_link.encode()).hexdigest(),
                size_bytes=len(target_link),
            )
            bms_managed_runtime.validate_manifest(legacy, bms_artifact_cache)
            for bad_target in ("/etc/passwd", "../../../outside", "../../absent", "model.pt"):
                bad = copy.deepcopy(legacy)
                bad_link = next(r for r in bad["artifacts"] if r.get("kind") == "runtime_link")
                bad_link.update(
                    target=bad_target,
                    sha256=hashlib.sha256(bad_target.encode()).hexdigest(),
                    size_bytes=len(bad_target),
                )
                with pytest.raises(ValueError):
                    bms_managed_runtime.validate_manifest(bad, bms_artifact_cache)
            rows = [
                dict(
                    name=e.remote_destination.removeprefix("weights/"),
                    sha256=e.sha256,
                    size_bytes=e.size_bytes,
                    mode=0o777 if e.link_target is not None else e.mode,
                    **({"target": e.link_target} if e.link_target is not None else {}),
                )
                for e in entries
                if e.remote_destination.startswith("weights/")
            ]
            worker_cache = bms_artifact_cache.Cache(tmp_path / "worker/cache/artifacts/v1")
            layout = worker_cache.weights(rows, full=True)
            leaf = installed[0].resolve()
            before = leaf.stat()
            leaf.chmod(0o600)
            leaf.write_bytes(b"x" * before.st_size)
            leaf.chmod(before.st_mode & 0o777)
            response = await client.post(prefix, json={**selection, "preview_sha256": approved["preview_sha256"]})
            assert response.status_code == 202, response.text
            await settle(controller)
            async with store() as session:
                row = await session.get(ExecutionTarget, "vast:1")
                assert row.provider_metadata["preload"]["phase"] == "source_download_ready"
            assert len(uploads) == 2 and worker_cache.weights(rows) == layout
            assert leaf.stat().st_ino == before.st_ino
            assert leaf.read_bytes() == b"x" * before.st_size
            with pytest.raises(ValueError, match="weight_hash_mismatch"):
                worker_cache.weights(rows, full=True)
            (root / "other.pt").write_bytes(b"other controlled weight")
            (root / "snapshots/revision/model.pt").unlink()
            (root / "snapshots/revision/model.pt").symlink_to("../../other.pt")
            changed = (await client.post(prefix + "/preview", json=selection)).json()
            assert changed["preview_sha256"] != approved["preview_sha256"]
            assert (
                await client.post(prefix, json={**selection, "preview_sha256": approved["preview_sha256"]})
            ).status_code == 409
    finally:
        await controller.close()


# ---------------------------------------------------------------------------
# 5. Approved remote image selectors & lane integrity
# ---------------------------------------------------------------------------


def _selector_invocation(model, command, native=None):
    native = {"pred_method": "protenix", "protenix_use_msa": False, "run_frustratometer": False, **(native or {})}
    invocation = NativeInvocation.capture(
        model_id=model,
        mode="predict",
        command=command,
        requested=native,
        effective=native,
        native_parameters=native,
        entrypoint="workflows/structure_prediction.nf",
    )
    invocation = replace(
        invocation, source_identity=SourceIdentity.from_checkout(Path(__file__).resolve().parents[3])
    )
    plan = nextflow.build_selected_execution_plan(
        model_id=model,
        mode=invocation.mode,
        entrypoint=invocation.entrypoint,
        requested=invocation.requested_json,
        effective=invocation.effective_json,
        native_parameters=invocation.native_parameters,
        source_identity=invocation.source_identity,
    )
    return replace(invocation, execution_plan=plan)


@pytest.fixture
def approved_images(tmp_path, monkeypatch):
    containers = tmp_path / "containers"
    containers.mkdir()
    root = tmp_path / "shared-store"
    monkeypatch.setenv("BMS_RUNTIME_IMAGE_STORE", str(root))
    monkeypatch.setenv("BMS_RUNTIME_IMAGE_LANE", "production")
    for _, selector in images.IMAGE_SELECTORS.values():
        monkeypatch.delenv(selector, raising=False)
    source = tmp_path / "fixture.sif"
    source.write_bytes(b"approved fixture image")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    image = publish_image(source, root, digest)
    source.unlink()
    keys = ["BMS_PROTENIX_CONTAINER_PATH", "BMS_CM_CONFORNETS_CONTAINER_PATH"]
    with transaction(root):
        commit_release(root, "production", {key: dict(path=str(image), sha256=digest) for key in keys})
    monkeypatch.setattr(bundle, "get_container_dir", lambda: containers)
    monkeypatch.setattr(paths, "get_container_dir", lambda: containers)
    weights = tmp_path / "weights"
    (weights / "protenix").mkdir(parents=True)
    for member in (
        "checkpoint/protenix-v2.pt",
        "common/components.cif",
        "common/components.cif.rdkit_mol.pkl",
        "common/clusters-by-entity-40.txt",
        "common/obsolete_release_date.csv",
    ):
        path = weights / "protenix" / member
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"offline dependency fixture; not model data")
    monkeypatch.setattr(bundle, "get_weights_root", lambda: weights)
    monkeypatch.setattr(paths, "get_weights_root", lambda: weights)
    runtime = tmp_path / "runtime"
    (runtime / "current").mkdir(parents=True)
    monkeypatch.setenv("BMS_CM_API_RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(bundle, "get_data_root", lambda: tmp_path)
    return containers, root, image, digest


@pytest.mark.parametrize("name", ["protenix.sif", "confornets-canonical.sif"])
@pytest.mark.parametrize("selection", ["lane", "environment", "typed"])
def test_inventory_and_transport_share_approved_selection(approved_images, monkeypatch, name, selection):
    containers, _, image, _ = approved_images
    flag, key = images.IMAGE_SELECTORS[name]
    argv = ["nextflow", "run", "workflows/structure_prediction.nf"]
    native = {}
    if selection == "environment":
        monkeypatch.setenv(key, str(image))
    if selection == "typed":
        argv += ["--" + flag, str(image)]
        native[flag] = str(image)
    assert images.resolve_image(name, containers, native) == image
    if name == "protenix.sif":
        invocation = _selector_invocation("protenix", argv, native)
        compiled, effective = bundle.compile_remote_dependencies(
            "protenix", "predict", argv, native_invocation=invocation
        )
        assert compiled[compiled.index("--" + flag) + 1] == str(image)
        selected_assets = bundle._runtime_assets("protenix", "predict", effective, native_invocation=invocation)
        assert [(p_path, n) for p_path, n in selected_assets if n.endswith(".sif")] == [(image, "containers/" + name)]
    assert not (containers / name).exists()
    assert image.stat().st_nlink == 1


@pytest.mark.parametrize("fault", ["missing", "unregistered", "corrupt", "writable", "symlink", "parent_symlink", "hardlink"])
def test_invalid_explicit_selection_never_falls_back(approved_images, monkeypatch, fault):
    containers, root, image, _ = approved_images
    (containers / "protenix.sif").write_bytes(b"fallback must never be read")
    selected = image
    if fault == "missing":
        selected = root / "missing.sif"
    elif fault == "unregistered":
        source = root / "unapproved.sif"
        source.write_bytes(b"arbitrary bytes")
        selected = publish_image(source, root, hashlib.sha256(source.read_bytes()).hexdigest())
    elif fault == "corrupt":
        image.chmod(0o600)
        image.write_bytes(b"x" * image.stat().st_size)
        image.chmod(0o400)
    elif fault == "writable":
        image.chmod(0o600)
    elif fault == "hardlink":
        os.link(image, root / "second-link")
    else:
        image.parent.chmod(0o700)
        if fault == "symlink":
            other = root / "moved"
            image.rename(other)
            image.symlink_to(other)
        else:
            parent = image.parent
            other = parent.with_name("moved")
            parent.rename(other)
            parent.symlink_to(other, target_is_directory=True)
        image.parent.chmod(0o500)
    monkeypatch.setenv("BMS_PROTENIX_CONTAINER_PATH", str(selected))
    with pytest.raises((OSError, RuntimeError, ValueError)):
        images.resolve_image("protenix.sif", containers)
    if fault in {"missing", "unregistered"}:
        with pytest.raises(bundle.RemoteBundleError):
            bundle.compile_remote_dependencies(
                "protenix",
                "predict",
                ["nextflow", "run", "workflows/structure_prediction.nf"],
                native_invocation=_selector_invocation("protenix", ["nextflow", "run", "workflows/structure_prediction.nf"]),
            )


def test_typed_retained_selection_precedes_current_lane_and_environment(approved_images, monkeypatch):
    _, root, retained, _ = approved_images
    source = root / "successor.sif"
    source.write_bytes(b"successor fixture")
    successor_digest = hashlib.sha256(source.read_bytes()).hexdigest()
    successor = publish_image(source, root, successor_digest)
    with transaction(root):
        commit_release(root, "production", {"BMS_PROTENIX_CONTAINER_PATH": dict(path=str(successor), sha256=successor_digest)})
    monkeypatch.setenv("BMS_PROTENIX_CONTAINER_PATH", str(successor))
    before = (root / "references/state.json").read_bytes()
    argv = ["nextflow", "run", "workflows/structure_prediction.nf", "--protenix_container_path", str(retained)]
    invocation = _selector_invocation("protenix", argv, {"protenix_container_path": str(retained)})
    _, params = bundle.compile_remote_dependencies("protenix", "predict", argv, native_invocation=invocation)
    assert params["protenix_container_path"] == str(retained)
    assert (retained, "containers/protenix.sif") in bundle._runtime_assets(
        "protenix", "predict", params, native_invocation=invocation
    )
    assert (root / "references/state.json").read_bytes() == before


@pytest.mark.parametrize("kind", ["image", "model"])
def test_standalone_provisioning_preserves_semantic_name_without_original(approved_images, kind):
    _, _, image, digest = approved_images
    entries = cache.independent_plan(SimpleNamespace(kind=kind, model_id="protenix"))
    image_entries = [entry for entry in entries if entry.role == "image"]
    assert len(image_entries) == 1
    entry = image_entries[0]
    assert (entry.source, entry.remote_destination, entry.sha256) == (image, "containers/protenix.sif", digest)
    assert len(entries) == (1 if kind == "image" else 6)


def test_public_image_binding_does_not_restore_retired_model(approved_images):
    for model in ("rfantibody", "conformational_mapping"):
        with pytest.raises(ValueError, match="Independent image binding is not available"):
            cache.independent_plan(SimpleNamespace(kind="image", model_id=model))
    assert get_registry().get_model("rfantibody") is None
    containers, _, _, _ = approved_images
    assert images.resolve_image("confornets.sif", containers) == containers / "confornets.sif"


def test_disabled_optional_image_selector_does_not_add_transport_or_input(approved_images, monkeypatch, tmp_path):
    containers, _, _, _ = approved_images
    missing = str(containers / "missing-frustratometer.sif")
    argv = [
        "nextflow",
        "run",
        "workflows/structure_prediction.nf",
        "--pytorch_frustratometer_container_path",
        missing,
    ]
    invocation = _selector_invocation(
        "protenix", argv, {"run_frustratometer": False, "pytorch_frustratometer_container_path": missing}
    )
    assert invocation.execution_plan is not None
    assert not any(d.relative_path == "pytorch_frustratometer.sif" for d in invocation.execution_plan.dependencies)
    command, effective = bundle.compile_remote_dependencies("protenix", "predict", argv, native_invocation=invocation)
    assert command[: len(argv)] == argv
    assert command[command.index("--protenix_container_path") + 1] == str(approved_images[2])
    assert effective["pytorch_frustratometer_container_path"] == missing
    selected_assets = bundle._runtime_assets("protenix", "predict", effective, native_invocation=invocation)
    assert (approved_images[2], "containers/protenix.sif") in selected_assets
    assert all(relative != "containers/pytorch_frustratometer.sif" for _, relative in selected_assets)
    monkeypatch.setattr(bundle, "get_data_root", lambda: tmp_path)
    monkeypatch.setattr(bundle, "get_inputs_dir", lambda: tmp_path)
    monkeypatch.setattr(bundle, "get_results_dir", lambda: tmp_path)
    assert (
        bundle._input_assets(
            effective,
            native_invocation=invocation,
            repo_root=tmp_path / "source",
            runtime_paths=set(),
            output_dir=tmp_path / "output",
        )
        == []
    )


def test_invalid_lane_cannot_reinstate_original(approved_images, monkeypatch):
    containers, _, _, _ = approved_images
    (containers / "protenix.sif").write_bytes(b"not a fallback")
    monkeypatch.setenv("BMS_RUNTIME_IMAGE_LANE", "unknown")
    with pytest.raises(bundle.RemoteBundleError):
        bundle.compile_remote_dependencies(
            "protenix",
            "predict",
            ["nextflow", "run", "workflows/structure_prediction.nf"],
            native_invocation=_selector_invocation("protenix", ["nextflow", "run", "workflows/structure_prediction.nf"]),
        )


def test_recording_rejects_changed_cas_bytes_instead_of_approving_new_hash(approved_images, monkeypatch):
    _, _, image, digest = approved_images
    bundle.compile_remote_dependencies(
        "protenix",
        "predict",
        ["nextflow", "run", "workflows/structure_prediction.nf"],
        native_invocation=_selector_invocation("protenix", ["nextflow", "run", "workflows/structure_prediction.nf"]),
    )

    def redundant_hash(path):
        raise AssertionError("Canonical recording must reuse the shared image verification digest")

    monkeypatch.setattr(bundle, "_sha256_file", redundant_hash)
    record = bundle._record_file(image, "runtime/containers/protenix.sif", "runtime")
    assert record.sha256 == digest
    image.chmod(0o600)
    image.write_bytes(b"changed after selector approval")
    image.chmod(0o400)
    with pytest.raises((RuntimeError, ValueError)):
        bundle._record_file(image, "runtime/containers/protenix.sif", "runtime")


def test_frustratometer_selector_requires_retained_approved_release(approved_images, monkeypatch):
    containers, root, image, digest = approved_images
    selector = "BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF"
    with transaction(root):
        commit_release(root, "production", {selector: dict(path=str(image), sha256=digest)})
    monkeypatch.setenv(selector, str(image))
    assert images.resolve_image("pytorch_frustratometer.sif", containers) == image
    assert not (containers / "pytorch_frustratometer.sif").exists()
    source = root / "unregistered-frustra.sif"
    source.write_bytes(b"unregistered scientific image")
    unregistered = publish_image(source, root, hashlib.sha256(source.read_bytes()).hexdigest())
    monkeypatch.setenv(selector, str(unregistered))
    with pytest.raises((OSError, RuntimeError, ValueError)):
        images.resolve_image("pytorch_frustratometer.sif", containers)
    monkeypatch.setenv(selector, str(image))
    image.chmod(0o600)
    image.write_bytes(b"tampered scientific image")
    image.chmod(0o400)
    with pytest.raises((OSError, RuntimeError, ValueError)):
        images.resolve_image("pytorch_frustratometer.sif", containers)
