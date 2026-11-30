"""Core remote provisioning, admission refresh, preview concurrency, and image selector contracts.

Real offline SQLite pools and mounted FastAPI routes; no SSH hosts, providers, or model runs.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from component_runtime import NativeInvocation, SourceIdentity
from database import Base, ExecutionTarget, Job, get_session
from model_registry import RuntimeDependencyRef
import paths
from routers import jobs as jobs_router
from routers.execution_targets import router as targets_router
from services import job_submission, nextflow
from services.remote_execution import bundle, cache, executor as ex, images, preloading as p, targets, telemetry
from services.remote_execution.contracts import (
    DiscoveredExecutionTarget,
    ExecutionTargetInventoryResponse,
    PreloadProgress,
    ProvisionRequest,
    ProvisionSelection,
    RemoteAttemptStatus,
    WorkflowPackRequest,
    WorkflowPackSelection,
)
from lib.runtime_image_lifecycle import commit_release, transaction
from lib.shared_runtime_images import publish_image
from _remote_fixtures import independent_assets as assets, lifecycle_invocation  # noqa: F401 (pytest fixture)
from test_multiworker_scheduling import workers  # noqa: F401 (pytest fixture)

_ORIG_READ_TELEMETRY = targets.remote_target_telemetry
_STRUCTURE_SELECTION = WorkflowPackSelection(kind="workflow_pack", workflow_id="structure_prediction")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# --- 1. Provisioning DB session lifetime & endpoint CAS ---


@pytest_asyncio.fixture
async def small_pool(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'pool.sqlite'}", pool_size=1, max_overflow=0, pool_timeout=0.5)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=True)
    monkeypatch.setattr(p, "current_source_identity", lambda: ("a" * 40, "b" * 40))
    async with factory() as s:
        s.add(ExecutionTarget(
            id="vast:1", provider="vast", provider_instance_id="1", active=True, state="ready",
            host="host", port=22, username="root", remote_root=str(tmp_path / "worker"), host_key_sha256="c" * 64,
            provider_metadata={"inventory": {"status": "complete", "present": True, "running": True, "checked_at": _utc_now().isoformat()}},
        ))
        await s.commit()
    yield engine, factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_hashing_releases_request_connection_and_endpoint_cas(small_pool, assets, monkeypatch):
    engine, factory = small_pool
    controller = p.PreloadController(factory)
    selection = ProvisionSelection(kind="model", model_id="protenix")
    async with factory() as s:
        preview = await controller.preview(s, "vast:1", selection)
    entered, release, original = threading.Event(), threading.Event(), cache.independent_preview

    def blocked(*args):
        entered.set()
        assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(cache, "independent_preview", blocked)

    async def start_request():
        async with factory() as s:
            assert (await s.get(ExecutionTarget, "vast:1")).host == "host"
            return await controller.start(s, "vast:1", ProvisionRequest(**selection.model_dump(), preview_sha256=preview.preview_sha256))

    app = FastAPI()
    app.include_router(targets_router, prefix="/execution-targets")

    async def sessions():
        async with factory() as s:
            yield s

    app.dependency_overrides[get_session] = sessions
    task = asyncio.create_task(start_request())
    try:
        assert await asyncio.to_thread(entered.wait, 5) and engine.pool.checkedout() == 0
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await asyncio.wait_for(client.get("/execution-targets"), 2)).status_code == 200
        async with factory() as s:
            (await s.get(ExecutionTarget, "vast:1")).host = "changed"
            await s.commit()
        release.set()
        with pytest.raises(p.ExecutionTargetError, match="changed"):
            await task
        assert not controller.tasks
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await controller.close()


# --- 2. Preload telemetry/resource limits, preview availability & admission refresh ---


async def _preparing_preload(worker_store, phase: str) -> dict:
    now = _utc_now()
    progress = PreloadProgress(
        operation_id="independent-download", source_revision="a" * 40, source_tree="b" * 40,
        request_sha256="c" * 64, phase=phase, message="Inert download fixture",
        started_at=now, updated_at=now, recovery_required=phase == "recovery_blocked",
    )
    async with worker_store() as s:
        target = await s.get(ExecutionTarget, "vast:2")
        target.remote_root = "/worker"
        target.provider_metadata = {**target.provider_metadata, "preload": progress.model_dump(mode="json")}
        await s.commit()
    return progress.model_dump(mode="json")


@pytest.mark.asyncio
@pytest.mark.parametrize("phase,shortage", [("checking", None), ("transferring", "cpu"), ("recovery_blocked", "vram")])
async def test_preload_keeps_telemetry_and_actual_resource_limits(workers, monkeypatch, phase, shortage):
    await _preparing_preload(workers, phase)
    sample: dict[str, Any] = dict(
        available=True, observed_at="inert",
        cpu={"allocated_cores": 1 if shortage == "cpu" else 8},
        ram={"limit_bytes": 1000, "used_bytes": 200},
        disk={"path": "/worker", "free_bytes": 500},
        gpus=[{"index": 0, "uuid": "GPU-0", "memory_total_mb": None if shortage == "vram" else 24000, "memory_used_mb": 8000}],
    )
    monkeypatch.setattr(telemetry.remote_telemetry, "read", lambda *a, **kw: deepcopy(sample))
    monkeypatch.setattr(targets, "remote_target_telemetry", _ORIG_READ_TELEMETRY)
    async with workers() as s:
        target = await targets.get_ready_target(s, "vast:2")
        assert (await targets.remote_target_telemetry(target))["available"] is (shortage != "vram")
        status = await targets.target_status(s, target.id)
        assert status.capabilities["scheduling"]["new_work_ready"] and status.preload.phase == phase
        req = dict(required_cpus=4, required_memory_bytes=100, required_scratch_bytes=200, gpu_ids=[0])
        if shortage:
            with pytest.raises(targets.ExecutionTargetError):
                await targets.admit_target_resources(target, **req)
        else:
            res = await targets.admit_target_resources(target, **req)
            assert res["required"] == {"cpus": 4, "memory_bytes": 100, "scratch_bytes": 200}
            assert res["devices"] == [{"gpu_index": 0, "gpu_uuid": "GPU-0"}]


@pytest.mark.asyncio
async def test_http_launch_preview_remains_available_during_preload(workers, monkeypatch):
    original_preload = await _preparing_preload(workers, "transferring")
    calls = []

    def compile_preview(request, expansions):
        calls.append(request.model_dump())
        assert expansions == []
        return dict(
            schema="bms.job.execution-preview.v1", approval_digest="d" * 64, admissible=False,
            request=request.model_dump(), plan={}, input_identities=[], generated_inputs=[],
            deferred_preparation=[], blockers=[{"code": "inert_fixture"}],
        )

    monkeypatch.setattr(job_submission, "_execution_plan_preview", compile_preview)
    app = FastAPI()
    app.include_router(jobs_router.router, prefix="/jobs")

    async def session():
        async with workers() as current:
            yield current

    app.dependency_overrides[get_session] = session
    app.dependency_overrides[jobs_router.get_experiment_session] = session
    payload = dict(name="preview only", model_id="boltz2", mode="predict", params={"sequence": "ACDEFG"}, execution_target_id="vast:2")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture") as client:
        resp = await client.post("/jobs/execution-plan/preview", json=payload)
    assert resp.status_code == 200 and resp.json()["blockers"] == [{"code": "inert_fixture"}]
    assert len(calls) == 1 and calls[0]["execution_target_id"] == "vast:2"
    async with workers() as s:
        assert await s.scalar(select(func.count()).select_from(Job)) == 2
        target = await s.get(ExecutionTarget, "vast:2")
        assert target.provider_metadata["preload"] == original_preload and target.leased_job_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["fresh", "stale", "inactive", "cancelled"])
async def test_bundle_preparation_refreshes_admission_without_retargeting(tmp_path, monkeypatch, change):
    class Clock(datetime):
        now_value = _utc_now()

        @classmethod
        def utcnow(cls):
            return cls.now_value

    monkeypatch.setattr(targets, "datetime", Clock)
    url = f"sqlite+aiosqlite:///{tmp_path / 'state.sqlite'}"
    engine, writer_engine = create_async_engine(url), create_async_engine(url)
    session_store, writer = async_sessionmaker(engine, expire_on_commit=False), async_sessionmaker(writer_engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    monkeypatch.setattr(ex, "async_session", session_store)
    monkeypatch.setattr(ex, "get_data_root", lambda: tmp_path)
    epoch = Clock.utcnow()
    async with session_store() as s:
        s.add(ExecutionTarget(
            id="vast:1", provider="vast", provider_instance_id="1", active=True, state="ready",
            host="worker.test", port=22, username="root", remote_root="/worker", host_key_sha256="fingerprint",
            activated_at=epoch, leased_job_id="job", lease_acquired_at=epoch,
            provider_metadata={"inventory": {"status": "complete", "present": True, "running": True, "checked_at": epoch.isoformat()}},
        ))
        s.add(Job(
            id="job", name="job", model_id="boltz2", mode="predict", params={}, status="queued",
            queue_status="preparing", remote_state="preparing", execution_target_id="vast:1",
            execution_source_revision="a" * 40, execution_source_tree="b" * 40,
            provenance={"remote_execution_assignment": {"claimed_at": epoch.isoformat() + "Z"}},
        ))
        await s.commit()

    monkeypatch.setattr(targets, "list_owned_instances", AsyncMock(return_value=ExecutionTargetInventoryResponse(
        provider="vast", available=True, credential_configured=True, message="Complete owned inventory",
        instances=[DiscoveredExecutionTarget(
            provider="vast", provider_instance_id="1", provider_state="running",
            host="worker.test", port=22, username="root", gpu_count=1, gpu_name="Test GPU", gpu_vram_mb=40960,
        )],
    )))
    entered, release = threading.Event(), threading.Event()
    old_snapshots, admissions, staged, commands = [], [], [], []
    prepared_bundle = SimpleNamespace(
        attempt_id="attempt", envelope_sha256="hash", remote_attempt_dir="/worker/attempts/attempt",
        envelope=SimpleNamespace(
            source_revision="a" * 40, source_tree="b" * 40,
            environment={"BMS_TARGET_RESOURCES": json.dumps({"required": {"cpus": 1, "memory_bytes": 1, "scratch_bytes": 1}, "gpu_ids": [0]})},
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
            "available": True, "observed_at": Clock.utcnow().isoformat(), "cpu": {"allocated_cores": 2},
            "ram": {"limit_bytes": 100, "used_bytes": 0}, "disk": {"path": "/worker", "free_bytes": 100},
            "gpus": [{"index": 0, "uuid": "test-gpu", "memory_total_mb": 40960, "memory_used_mb": 0}],
        }

    async def remote(_conn, argv, **_):
        commands.append(argv[0])
        status = RemoteAttemptStatus(job_id="job", attempt_id="attempt", state="running", boot_id="test-boot", quiescent=False, started_at=Clock.utcnow())
        return SimpleNamespace(stdout=status.model_dump_json(), stderr="", returncode=0)

    monkeypatch.setattr(ex, "_verify_remote_runner", AsyncMock())
    monkeypatch.setattr(ex, "prepare_remote_bundle", prepare)
    monkeypatch.setattr(telemetry.remote_telemetry, "read", sample)
    monkeypatch.setattr(bundle, "bind_resource_admission", lambda v, adm, *, resource_monitor=None: v)
    monkeypatch.setattr(ex, "_archive_envelope", lambda *_: None)
    monkeypatch.setattr(ex, "_cleanup_local_bundle", lambda *_: None)
    monkeypatch.setattr(ex, "_stage_bundle", AsyncMock(side_effect=lambda *_: staged.append(True)))
    monkeypatch.setattr(ex, "_worker_argv", lambda _, action, *__: [action])
    monkeypatch.setattr(ex, "run_remote", remote)
    monkeypatch.setattr(ex, "_remote_receipt", lambda b, t, **kw: {"attempt_id": b.attempt_id, "state": kw["state"], "lease_acquired_at": t.lease_acquired_at.isoformat()})

    async def launch():
        async with session_store() as s:
            return await ex.launch_remote_job(s, await s.get(Job, "job"), command=["true"], native_invocation=lifecycle_invocation(["true"]))

    task = asyncio.create_task(launch())
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        Clock.now_value += timedelta(seconds=targets.INVENTORY_MAX_AGE_SECONDS + 1)
        async with writer() as s:
            if change != "stale":
                await targets.refresh_vast_targets(s)
            target = await s.get(ExecutionTarget, "vast:1")
            if change == "inactive":
                target.active, target.state = False, "inactive"
            elif change == "cancelled":
                job = await s.get(Job, "job")
                job.status, job.queue_status = "cancelled", "cancelled"
            await s.commit()
            assert targets.target_eligible(target) == (change in {"fresh", "cancelled"})
        release.set()
        if change == "fresh":
            assert await asyncio.wait_for(task, 5) == "remote:attempt"
            assert staged == [True] and commands == ["prepare", "run"]
            assert admissions == [Clock.utcnow().isoformat()] * 2 and old_snapshots == [epoch.isoformat()]
            async with writer() as s:
                assert (await s.get(Job, "job")).status == "running"
        else:
            with pytest.raises(ex.RemoteExecutionError):
                await asyncio.wait_for(task, 5)
            assert not staged and not commands
            async with writer() as s:
                job, target = await s.get(Job, "job"), await s.get(ExecutionTarget, "vast:1")
                if change == "cancelled":
                    assert job.status == "cancelled" and job.remote_attempt_id is None
                else:
                    assert (job.status, job.remote_state) == ("failed", "launch_failed") and target.leased_job_id is None
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await engine.dispose()
        await writer_engine.dispose()


# --- 3. Closed input-free wire, dependency containment & explicit image selector ---


def test_closed_input_free_wire():
    for extra in (dict(sequence="AAA"), dict(url="https://example.invalid")):
        with pytest.raises(ValidationError):
            WorkflowPackSelection.model_validate({**_STRUCTURE_SELECTION.model_dump(), **extra})
    assert WorkflowPackRequest(**_STRUCTURE_SELECTION.model_dump(), preview_sha256="a" * 64).workflow_id == "structure_prediction"
    with pytest.raises(ValidationError):
        WorkflowPackSelection(kind="workflow_pack", workflow_id="protein_design")


def test_runtime_dependency_members_remain_contained():
    for path in ("/absolute", "../escape"):
        with pytest.raises(ValueError):
            RuntimeDependencyRef(kind="weights", relative_path=path)


def _selector_invocation(model: str, command: list[str]):
    native = {"pred_method": "protenix", "protenix_use_msa": False, "run_frustratometer": False}
    invocation = replace(
        NativeInvocation.capture(
            model_id=model, mode="predict", command=command, requested=native, effective=native,
            native_parameters=native, entrypoint="workflows/structure_prediction.nf",
        ),
        source_identity=SourceIdentity.from_checkout(Path(__file__).resolve().parents[3]),
    )
    plan = nextflow.build_selected_execution_plan(
        model_id=model, mode=invocation.mode, entrypoint=invocation.entrypoint,
        requested=invocation.requested_json, effective=invocation.effective_json,
        native_parameters=invocation.native_parameters, source_identity=invocation.source_identity,
    )
    return replace(invocation, execution_plan=plan)


@pytest.fixture
def approved_images(tmp_path, monkeypatch):
    containers, root = tmp_path / "containers", tmp_path / "shared-store"
    containers.mkdir()
    monkeypatch.setenv("BMS_RUNTIME_IMAGE_STORE", str(root))
    monkeypatch.setenv("BMS_RUNTIME_IMAGE_LANE", "production")
    for _, selector in images.IMAGE_SELECTORS.values():
        monkeypatch.delenv(selector, raising=False)
    source = tmp_path / "fixture.sif"
    source.write_bytes(b"approved fixture image")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    image = publish_image(source, root, digest)
    source.unlink()
    with transaction(root):
        commit_release(root, "production", {"BMS_PROTENIX_CONTAINER_PATH": dict(path=str(image), sha256=digest)})
    monkeypatch.setattr(bundle, "get_container_dir", lambda: containers)
    monkeypatch.setattr(paths, "get_container_dir", lambda: containers)
    weights = tmp_path / "weights"
    for member in ("checkpoint/protenix-v2.pt", "common/components.cif", "common/components.cif.rdkit_mol.pkl", "common/clusters-by-entity-40.txt", "common/obsolete_release_date.csv"):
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


@pytest.mark.parametrize("fault", ["unregistered", "corrupt"])
def test_invalid_explicit_selection_never_falls_back(approved_images, monkeypatch, fault):
    containers, root, image, _ = approved_images
    (containers / "protenix.sif").write_bytes(b"fallback must never be read")
    if fault == "unregistered":
        source = root / "unapproved.sif"
        source.write_bytes(b"arbitrary bytes")
        selected = publish_image(source, root, hashlib.sha256(source.read_bytes()).hexdigest())
    else:
        selected = image
        image.chmod(0o600)
        image.write_bytes(b"x" * image.stat().st_size)
        image.chmod(0o400)
    monkeypatch.setenv("BMS_PROTENIX_CONTAINER_PATH", str(selected))
    with pytest.raises((OSError, RuntimeError, ValueError)):
        images.resolve_image("protenix.sif", containers)
    if fault == "unregistered":
        argv = ["nextflow", "run", "workflows/structure_prediction.nf"]
        with pytest.raises(bundle.RemoteBundleError):
            bundle.compile_remote_dependencies("protenix", "predict", argv, native_invocation=_selector_invocation("protenix", argv))
