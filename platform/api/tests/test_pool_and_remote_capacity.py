"""End-to-end tests for dynamic execution target pools, remote CPU/RAM capacity,
concrete remote GPU pinning, boltz2 VRAM estimates, and cgroup PIDs telemetry.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base as CoreBase, ExecutionTarget, Job, get_session
from experiment_database import get_experiment_session
from experiment_models import (
    ExperimentAggregateHead,
    ExperimentBase,
    ExperimentResource,
    ExperimentRevision,
)
from molbio_models import MolBioBase
from molbio_ngs_models import MolBioNGSBase
from routers import project_job_cards as pjc_router
from routers import queue as queue_router
import services.gpu_orchestrator as scheduler
from services.remote_execution import targets as target_service
from services.remote_execution import telemetry as telemetry_service


def _enable_fk(engine):
    @event.listens_for(engine.sync_engine, "connect")
    def _pragma(dbapi_connection, _record):
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.close()


def _ready_target(
    target_id: str,
    *,
    provider: str = "vast",
    gpu_count: int = 2,
    gpu_name: str = "NVIDIA RTX 4090",
    gpu_vram_mb: int = 24576,
    model_affinity: str | None = None,
    extra_metadata: dict | None = None,
) -> ExecutionTarget:
    meta: dict = {
        "inventory": {
            "status": "complete",
            "present": True,
            "running": True,
            "checked_at": datetime.utcnow().isoformat(),
        },
    }
    if model_affinity:
        meta["runtime_inventory"] = {
            "releases": [
                {
                    "selection": {"model_id": model_affinity},
                    "state": "verified",
                }
            ]
        }
    if extra_metadata:
        meta.update(extra_metadata)
    return ExecutionTarget(
        id=target_id,
        provider=provider,
        provider_instance_id=target_id.split(":", 1)[-1],
        active=True,
        state="ready",
        capabilities={
            "gpu_count": gpu_count,
            "gpu_name": gpu_name,
            "gpu_vram_mb": gpu_vram_mb,
        },
        provider_metadata=meta,
    )


def _make_telemetry(
    *,
    gpu_count: int = 2,
    memory_total_mb: int = 24576,
    memory_used_by_gpu: dict[int, int] | None = None,
    allocated_cores: float | None = None,
    ram_limit_bytes: int | None = None,
    ram_used_bytes: int = 0,
) -> dict:
    used_map = memory_used_by_gpu or {}
    payload: dict = {
        "available": True,
        "observed_at": datetime.utcnow().isoformat() + "Z",
        "gpus": [
            {
                "index": i,
                "uuid": f"GPU-{i}",
                "name": "NVIDIA RTX 4090",
                "memory_total_mb": memory_total_mb,
                "memory_used_mb": used_map.get(i, 0),
                "utilization": 0,
            }
            for i in range(gpu_count)
        ],
        "gpu_processes": [],
    }
    if allocated_cores is not None:
        payload["cpu"] = {"allocated_cores": allocated_cores, "used_percent": 5.0}
    if ram_limit_bytes is not None:
        payload["ram"] = {"limit_bytes": ram_limit_bytes, "used_bytes": ram_used_bytes}
    return payload


def test_pool_sentinel_helpers_and_boltz2_vram_estimate():
    assert target_service.is_execution_target_pool("pool:any_remote") is True
    assert target_service.is_execution_target_pool("pool:any_worker") is True
    assert target_service.is_any_remote_pool("pool:any_remote") is True
    assert target_service.is_any_remote_pool("pool:any_worker") is False
    assert target_service.is_any_worker_pool("pool:any_worker") is True
    assert target_service.is_execution_target_pool("vast:123") is False
    assert target_service.is_execution_target_pool(None) is False
    assert target_service.pool_target_label("pool:any_remote") == "Any Ready Remote"
    assert target_service.pool_target_label("pool:any_worker") == "Any Worker (Local + Remote)"
    assert target_service.pool_target_label("vast:123") is None

    # boltz2 must share boltz VRAM calibration instead of falling back to 12000 MB default
    v_boltz = scheduler.estimate_vram("boltz", 300, {})
    v_boltz2 = scheduler.estimate_vram("boltz2", 300, {})
    assert v_boltz2 == v_boltz
    assert v_boltz2 < 12000


def test_cgroup_pids_telemetry_derived_observability_only():
    raw = {
        "ts": 1700000000,
        "cpu": {"cores_logical": 8, "usage_usec": 100000},
        "ram": {"limit_bytes": 16 * 1024**3, "used_bytes": 4 * 1024**3},
        "disk": {"path": "/workspace", "free_bytes": 100 * 1024**3, "total_bytes": 200 * 1024**3},
        "pids": {"scope": "cgroup_v2", "current": 42, "limit": 1024, "events_max": 2},
        "gpus": [],
        "network": {},
    }
    sample = telemetry_service.derive(raw, None)
    assert sample["pids"] == {
        "scope": "cgroup_v2",
        "current": 42,
        "limit": 1024,
        "events_max": 2,
        "percent": pytest.approx(42 / 1024 * 100.0, rel=1e-2),
    }

    # Unlimited pids omits percent cleanly
    raw_unlim = dict(raw, pids={"scope": "cgroup_v2", "current": 18, "limit": None, "events_max": 0})
    sample_unlim = telemetry_service.derive(raw_unlim, None)
    assert sample_unlim["pids"]["current"] == 18
    assert sample_unlim["pids"]["limit"] is None
    assert sample_unlim["pids"]["percent"] is None


@pytest.mark.asyncio
async def test_remote_cpu_and_ram_capacity_accounting_and_multi_gpu_pinning(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'sched.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(CoreBase.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    # 2-GPU worker with 8 CPU cores and 16 GiB RAM
    telemetry_state = {
        "vast:1": _make_telemetry(
            gpu_count=2,
            memory_total_mb=24576,
            allocated_cores=8.0,
            ram_limit_bytes=16 * 1024**3,
            ram_used_bytes=1 * 1024**3,
        )
    }

    async def fake_telemetry(target):
        return telemetry_state[str(target.id)]

    monkeypatch.setattr(target_service, "remote_target_telemetry", fake_telemetry)
    monkeypatch.setattr(scheduler, "read_scheduler_config", lambda: {"global": {"enabled": True, "target_vram_fill": 0.9, "cooldown_ms": 0}})

    def _plan_prov(cpus: int, ram_gb: int) -> dict:
        return {
            "execution_plan_approval": {
                "plan": {
                    "resources": {
                        "required": {
                            "cpus": cpus,
                            "memory_bytes": ram_gb * 1024**3,
                        }
                    }
                }
            }
        }

    async with factory() as session:
        session.add(_ready_target("vast:1", gpu_count=2))
        # Job A needs 6 CPUs, 8 GiB RAM, pinned to GPU 1
        session.add(Job(
            id="job-pin-gpu1", name="pin-gpu1", params={}, status="queued",
            queue_status="queued", paused=False, priority=10,
            model_id="boltz2", mode="predict", vram_estimate_mb=6000,
            pinned_gpu=1, execution_target_id="vast:1",
            provenance=_plan_prov(6, 8),
            output_dir=str(tmp_path / "out-a"),
        ))
        # Job B needs 4 CPUs (6+4=10 > 8 allocated cores -> must wait despite GPU 0 being free!)
        session.add(Job(
            id="job-cpu-blocked", name="cpu-blocked", params={}, status="queued",
            queue_status="queued", paused=False, priority=5,
            model_id="boltz2", mode="predict", vram_estimate_mb=6000,
            execution_target_id="vast:1",
            provenance=_plan_prov(4, 4),
            output_dir=str(tmp_path / "out-b"),
        ))
        # Job C needs 2 CPUs and 4 GiB RAM (6+2=8 <= 8, 8+4=12 <= 16 -> fits on GPU 0!)
        session.add(Job(
            id="job-fits-gpu0", name="fits-gpu0", params={}, status="queued",
            queue_status="queued", paused=False, priority=1,
            model_id="boltz2", mode="predict", vram_estimate_mb=6000,
            execution_target_id="vast:1",
            provenance=_plan_prov(2, 4),
            output_dir=str(tmp_path / "out-c"),
        ))
        await session.commit()

    launched: list[tuple[str, int | None]] = []

    async def fake_launch(**kwargs):
        launched.append((kwargs["job_id"], kwargs["params"].get("gpu_id")))

    orch = scheduler.GPUOrchestrator(factory, lambda: [], fake_launch)
    await orch._process_cycle()

    async with factory() as session:
        ja = await session.get(Job, "job-pin-gpu1")
        jb = await session.get(Job, "job-cpu-blocked")
        jc = await session.get(Job, "job-fits-gpu0")
        assert ja.queue_status == "preparing"
        assert ja.assigned_gpu == 1  # concrete remote GPU pin respected
        assert jb.queue_status == "queued"  # held back by cumulative CPU budget (6+4 > 8)
        assert jb.remote_state == "waiting_remote_capacity"
        assert jc.queue_status == "preparing"
        assert jc.assigned_gpu == 0  # packed onto the other GPU alongside job A
        snap_c = jc.provenance["remote_execution_assignment"]["admission_snapshot"]
        assert snap_c["required_cpus"] == 2
        assert snap_c["reserved_cpus"] == 6
        assert snap_c["allocated_cores"] == 8.0

    # Also verify pinned GPU wait: GPU 1 occupied -> another job pinned to GPU 1 waits even when GPU 0 is freed
    async with factory() as session:
        jc = await session.get(Job, "job-fits-gpu0")
        jc.status = jc.queue_status = "completed"
        jc.remote_state = "completed"
        # Raise CPU cores so CPU isn't the blocker, saturate GPU 1 VRAM
        telemetry_state["vast:1"] = _make_telemetry(
            gpu_count=2,
            memory_total_mb=24576,
            memory_used_by_gpu={0: 0, 1: 22000},
            allocated_cores=32.0,
            ram_limit_bytes=64 * 1024**3,
        )
        session.add(Job(
            id="job-pin-gpu1-again", name="pin-gpu1-again", params={}, status="queued",
            queue_status="queued", paused=False, priority=20,
            model_id="boltz2", mode="predict", vram_estimate_mb=6000,
            pinned_gpu=1, execution_target_id="vast:1",
            output_dir=str(tmp_path / "out-d"),
        ))
        await session.commit()

    await orch._process_cycle()
    async with factory() as session:
        jd = await session.get(Job, "job-pin-gpu1-again")
        assert jd.queue_status == "queued"  # must NOT silently move to GPU 0!
        assert jd.assigned_gpu is None

    await engine.dispose()


@pytest.mark.asyncio
async def test_pool_any_remote_never_falls_back_to_local_and_spreads_across_workers(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'pool_remote.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(CoreBase.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    local_gpus = [scheduler.GPUState(index=0, name="Local 5090", memory_used_mb=500, memory_total_mb=32768, memory_free_mb=32268, utilization=0, temperature=40)]
    monkeypatch.setattr(scheduler, "read_scheduler_config", lambda: {"global": {"enabled": True, "target_vram_fill": 0.9, "cooldown_ms": 0}})

    launched: list[str] = []

    async def fake_launch(**kwargs):
        launched.append(kwargs["job_id"])

    async with factory() as session:
        session.add(Job(
            id="job-remote-pool-1", name="rp-1", params={}, status="queued",
            queue_status="queued", paused=False, priority=10,
            model_id="boltz2", mode="predict", vram_estimate_mb=6000,
            execution_target_id="pool:any_remote",
            output_dir=str(tmp_path / "rp-1"),
        ))
        session.add(Job(
            id="job-remote-pool-2", name="rp-2", params={}, status="queued",
            queue_status="queued", paused=False, priority=5,
            model_id="boltz2", mode="predict", vram_estimate_mb=6000,
            execution_target_id="pool:any_remote",
            output_dir=str(tmp_path / "rp-2"),
        ))
        await session.commit()

    orch = scheduler.GPUOrchestrator(factory, lambda: local_gpus, fake_launch)
    # Cycle 1: 0 ready remote workers, idle Local GPU -> MUST wait, never run locally!
    await orch._process_cycle()
    assert launched == []
    async with factory() as session:
        j1 = await session.get(Job, "job-remote-pool-1")
        assert j1.queue_status == "queued"
        assert j1.execution_target_id == "pool:any_remote"
        assert j1.remote_state == "waiting_remote_target"

    # Cycle 2: add two ready remote workers (vast:b has model affinity for boltz2)
    async def fake_telemetry(target):
        return _make_telemetry(gpu_count=1, memory_total_mb=24576)

    monkeypatch.setattr(target_service, "remote_target_telemetry", fake_telemetry)
    async with factory() as session:
        session.add(_ready_target("vast:a", gpu_count=1))
        session.add(_ready_target("vast:b", gpu_count=1, model_affinity="boltz2"))
        await session.commit()

    await orch._process_cycle()
    assert set(launched) == {"job-remote-pool-1", "job-remote-pool-2"}
    async with factory() as session:
        j1 = await session.get(Job, "job-remote-pool-1")
        j2 = await session.get(Job, "job-remote-pool-2")
        # Higher-priority job gets affinity target vast:b, second spreads to vast:a
        assert j1.execution_target_id == "vast:b"
        assert j2.execution_target_id == "vast:a"
        assert j1.provenance["requested_execution_target_id"] == "pool:any_remote"
        assert j1.provenance["resolved_execution_target_id"] == "vast:b"
        assert j2.provenance["requested_execution_target_id"] == "pool:any_remote"
        assert j2.provenance["resolved_execution_target_id"] == "vast:a"

    await engine.dispose()


@pytest.mark.asyncio
async def test_pool_any_worker_prefers_remote_and_overflows_to_local_atomically(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'pool_any.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(CoreBase.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    local_gpus = [scheduler.GPUState(index=0, name="Local 5090", memory_used_mb=500, memory_total_mb=32768, memory_free_mb=32268, utilization=0, temperature=40)]
    monkeypatch.setattr(scheduler, "read_scheduler_config", lambda: {"global": {"enabled": True, "target_vram_fill": 0.9, "cooldown_ms": 0}})

    # One remote worker that can hold only 1 job (max_concurrent_jobs=1)
    async def fake_telemetry(target):
        return _make_telemetry(gpu_count=1, memory_total_mb=24576)

    monkeypatch.setattr(target_service, "remote_target_telemetry", fake_telemetry)
    async with factory() as session:
        session.add(_ready_target(
            "vast:only",
            gpu_count=1,
            extra_metadata={"partition": {"max_concurrent_jobs": 1}},
        ))
        session.add(Job(
            id="job-aw-1", name="aw-1", params={}, status="queued",
            queue_status="queued", paused=False, priority=10,
            model_id="boltz2", mode="predict", vram_estimate_mb=6000,
            execution_target_id="pool:any_worker",
            output_dir=str(tmp_path / "aw-1"),
        ))
        session.add(Job(
            id="job-aw-2", name="aw-2", params={}, status="queued",
            queue_status="queued", paused=False, priority=5,
            model_id="boltz2", mode="predict", vram_estimate_mb=6000,
            execution_target_id="pool:any_worker",
            output_dir=str(tmp_path / "aw-2"),
        ))
        await session.commit()

    launched: list[str] = []

    async def fake_launch(**kwargs):
        launched.append(kwargs["job_id"])

    orch = scheduler.GPUOrchestrator(factory, lambda: local_gpus, fake_launch)
    await orch._process_cycle()

    assert set(launched) == {"job-aw-1", "job-aw-2"}
    async with factory() as session:
        j1 = await session.get(Job, "job-aw-1")
        j2 = await session.get(Job, "job-aw-2")
        # First claims remote, second overflows cleanly to Local!
        assert j1.execution_target_id == "vast:only"
        assert j1.queue_status == "preparing"
        assert j1.provenance["requested_execution_target_id"] == "pool:any_worker"
        assert j1.provenance["resolved_execution_target_id"] == "vast:only"

        assert j2.execution_target_id is None
        assert j2.queue_status == "running"
        assert j2.assigned_gpu == 0
        assert j2.provenance["requested_execution_target_id"] == "pool:any_worker"
        assert j2.provenance["resolved_execution_target"] == "local"

    # Third any_worker job when BOTH remote (saturated) and local (no free VRAM) are full stays pool:any_worker
    full_local_gpus = [scheduler.GPUState(index=0, name="Local 5090", memory_used_mb=31000, memory_total_mb=32768, memory_free_mb=1768, utilization=99, temperature=70)]
    async with factory() as session:
        session.add(Job(
            id="job-aw-3", name="aw-3", params={}, status="queued",
            queue_status="queued", paused=False, priority=1,
            model_id="boltz2", mode="predict", vram_estimate_mb=6000,
            execution_target_id="pool:any_worker",
            output_dir=str(tmp_path / "aw-3"),
        ))
        await session.commit()

    orch_full = scheduler.GPUOrchestrator(factory, lambda: full_local_gpus, fake_launch)
    await orch_full._process_cycle()
    async with factory() as session:
        j3 = await session.get(Job, "job-aw-3")
        assert j3.queue_status == "queued"
        assert j3.execution_target_id == "pool:any_worker"

    await engine.dispose()


@pytest.mark.asyncio
async def test_queue_pin_api_and_project_job_cards_pool_and_remote_gpu_pin(tmp_path, monkeypatch):
    e_core = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'core.db'}")
    e_exp = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'exp.db'}")
    e_mol = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'mol.db'}")
    e_ngs = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'ngs.db'}")
    _enable_fk(e_core)
    _enable_fk(e_exp)
    async with e_core.begin() as conn:
        await conn.run_sync(CoreBase.metadata.create_all)
    async with e_exp.begin() as conn:
        await conn.run_sync(ExperimentBase.metadata.create_all)
    async with e_mol.begin() as conn:
        await conn.run_sync(MolBioBase.metadata.create_all)
    async with e_ngs.begin() as conn:
        await conn.run_sync(MolBioNGSBase.metadata.create_all)

    core_factory = async_sessionmaker(e_core, class_=AsyncSession, expire_on_commit=False)
    exp_factory = async_sessionmaker(e_exp, class_=AsyncSession, expire_on_commit=False)

    # Seed project
    project_id = "proj-pool-1"
    async with exp_factory() as es:
        rev_id = f"rev-{uuid.uuid4().hex[:8]}"
        es.add(ExperimentResource(id=project_id, kind="workspace", workspace_id=None, lifecycle_owner_id=None))
        await es.flush()
        es.add(ExperimentResource(id=rev_id, kind="revision", workspace_id=project_id, lifecycle_owner_id=project_id))
        await es.flush()
        es.add(ExperimentRevision(
            resource_id=rev_id, subject_id=project_id, revision_number=1,
            parent_revision_id=None, schema_name="bms.project.v2", schema_version="2.0",
            canonical_payload=json.dumps({"schema": "bms.project.v2", "name": "Pool Test", "status": "active", "project_scope": "global"}),
            payload_sha256=hashlib.sha256(rev_id.encode()).hexdigest(),
            dependency_graph_sha256="0" * 64, provenance_json="{}",
        ))
        await es.flush()
        es.add(ExperimentAggregateHead(
            aggregate_id=project_id, aggregate_kind="workspace", workspace_id=project_id,
            parent_id=None, current_revision_id=rev_id, head_generation=1,
            lifecycle_state="active", display_name="Pool Test", description="",
        ))
        await es.commit()

    # Seed one 2-GPU ready remote target and two queued jobs (one concrete remote, one pool)
    async with core_factory() as cs:
        cs.add(_ready_target("vast:dual", gpu_count=2, gpu_name="NVIDIA RTX 5090"))
        cs.add(Job(
            id="q-remote", name="q-remote", params={}, status="queued",
            queue_status="queued", paused=False, priority=0,
            model_id="boltz2", mode="predict", vram_estimate_mb=6000,
            execution_target_id="vast:dual", output_dir=str(tmp_path / "qr"),
        ))
        cs.add(Job(
            id="q-pool", name="q-pool", params={}, status="queued",
            queue_status="queued", paused=False, priority=0,
            model_id="boltz2", mode="predict", vram_estimate_mb=6000,
            execution_target_id="pool:any_remote", output_dir=str(tmp_path / "qp"),
        ))
        await cs.commit()

    app = FastAPI()
    app.include_router(queue_router.router, prefix="/api")
    app.include_router(pjc_router.router)

    async def _dep_core():
        async with core_factory() as s:
            yield s

    async def _dep_exp():
        async with exp_factory() as s:
            yield s

    app.dependency_overrides[get_session] = _dep_core
    app.dependency_overrides[get_experiment_session] = _dep_exp

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Queue pin API: concrete 2-GPU remote job accepts GPU 1, rejects GPU 2
        r_ok = await client.post("/api/queue/q-remote/pin", json={"gpu_id": 1})
        assert r_ok.status_code == 200, r_ok.text
        r_oor = await client.post("/api/queue/q-remote/pin", json={"gpu_id": 2})
        assert r_oor.status_code == 400
        # Pool job rejects concrete GPU pin with 409, permits clearing to None
        r_pool_pin = await client.post("/api/queue/q-pool/pin", json={"gpu_id": 0})
        assert r_pool_pin.status_code == 409
        r_pool_clear = await client.post("/api/queue/q-pool/pin", json={"gpu_id": None})
        assert r_pool_clear.status_code == 200

        # 2. Project job cards: create pool card + concrete remote pinned card
        base_payload = {
            "name": "Pool Boltz",
            "model_id": "boltz2",
            "mode": "predict",
            "params": {"sequence": "ACDEFGHIKLMNPQRSTVWY", "sequence_name": "pep"},
        }
        r_pool_card = await client.post(
            f"/api/projects/{project_id}/job-cards",
            json={
                "name": "Any Remote Card",
                "payload_kind": "core_job",
                "model_id": "boltz2",
                "mode": "predict",
                "native_route": "/submit?template=structure_prediction",
                "submission_payload": base_payload,
                "execution_target_id": "pool:any_remote",
            },
        )
        assert r_pool_card.status_code == 201, r_pool_card.text
        pool_card = r_pool_card.json()
        assert pool_card["execution_target_id"] == "pool:any_remote"
        assert pool_card["pinned_gpu"] is None

        r_pin_card = await client.post(
            f"/api/projects/{project_id}/job-cards",
            json={
                "name": "Dual Remote Pinned",
                "payload_kind": "core_job",
                "model_id": "boltz2",
                "mode": "predict",
                "native_route": "/submit?template=structure_prediction",
                "submission_payload": base_payload,
                "execution_target_id": "vast:dual",
                "pinned_gpu": 1,
            },
        )
        assert r_pin_card.status_code == 201, r_pin_card.text
        pin_card = r_pin_card.json()
        assert pin_card["execution_target_id"] == "vast:dual"
        assert pin_card["pinned_gpu"] == 1

        # Changing target to pool:any_worker clears pinned_gpu automatically
        r_switch = await client.patch(
            f"/api/projects/{project_id}/job-cards/{pin_card['id']}",
            json={"execution_target_id": "pool:any_worker"},
        )
        assert r_switch.status_code == 200, r_switch.text
        switched = r_switch.json()
        assert switched["execution_target_id"] == "pool:any_worker"
        assert switched["pinned_gpu"] is None

        # Listing cards includes remote_targets with gpus inventory
        r_list = await client.get(f"/api/projects/{project_id}/job-cards")
        assert r_list.status_code == 200
        listing = r_list.json()
        dual = next(t for t in listing["targets"]["remote_targets"] if t["id"] == "vast:dual")
        assert dual["gpu_count"] == 2
        assert [g["index"] for g in dual["gpus"]] == [0, 1]

        # Preview dispatch for pool cards works cleanly (even without concrete target match)
        r_prev = await client.post(
            f"/api/projects/{project_id}/job-cards/dispatch/preview",
            json={"card_ids": [pool_card["id"], switched["id"]]},
        )
        assert r_prev.status_code == 200, r_prev.text
        prev_body = r_prev.json()
        assert prev_body["requires_approval"] is True and prev_body["all_admissible"] is True, prev_body
        prev_items = prev_body["cards"]
        assert all(item["admissible"] and len(item["approval_digest"]) == 64 for item in prev_items)
        assert [item["effective_target_id"] for item in prev_items] == ["pool:any_remote", "pool:any_worker"]

    await e_core.dispose()
    await e_exp.dispose()
    await e_mol.dispose()
    await e_ngs.dispose()



@pytest.mark.asyncio
async def test_remote_ram_capacity_and_execution_plan_preview_for_pools(tmp_path, monkeypatch):
    from routers import jobs as jobs_router

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'ram_preview.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(CoreBase.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    # Verify RAM ceiling enforcement on remote worker (16 GiB RAM limit, 2 GPUs, 32 CPUs)
    async def fake_telemetry(target):
        return _make_telemetry(
            gpu_count=2,
            memory_total_mb=24576,
            allocated_cores=32.0,
            ram_limit_bytes=16 * 1024**3,
            ram_used_bytes=2 * 1024**3,
        )

    monkeypatch.setattr(target_service, "remote_target_telemetry", fake_telemetry)
    monkeypatch.setattr(scheduler, "read_scheduler_config", lambda: {"global": {"enabled": True, "target_vram_fill": 0.9, "cooldown_ms": 0}})

    def _plan_prov(cpus: int, ram_gb: int) -> dict:
        return {
            "execution_plan_approval": {
                "plan": {
                    "resources": {
                        "required": {
                            "cpus": cpus,
                            "memory_bytes": ram_gb * 1024**3,
                        }
                    }
                }
            }
        }

    async with factory() as session:
        session.add(_ready_target("vast:ram", gpu_count=2))
        session.add(Job(
            id="job-ram-1", name="ram-1", params={}, status="queued",
            queue_status="queued", paused=False, priority=10,
            model_id="boltz2", mode="predict", vram_estimate_mb=6000,
            execution_target_id="vast:ram", provenance=_plan_prov(2, 10),
            output_dir=str(tmp_path / "ram-1"),
        ))
        # 10 GiB + 8 GiB = 18 GiB > 16 GiB limit -> must wait!
        session.add(Job(
            id="job-ram-2", name="ram-2", params={}, status="queued",
            queue_status="queued", paused=False, priority=5,
            model_id="boltz2", mode="predict", vram_estimate_mb=6000,
            execution_target_id="vast:ram", provenance=_plan_prov(2, 8),
            output_dir=str(tmp_path / "ram-2"),
        ))
        await session.commit()

    async def fake_launch(**kwargs):
        pass

    orch = scheduler.GPUOrchestrator(factory, lambda: [], fake_launch)
    await orch._process_cycle()
    async with factory() as session:
        r1 = await session.get(Job, "job-ram-1")
        r2 = await session.get(Job, "job-ram-2")
        assert r1.queue_status == "preparing"
        assert r2.queue_status == "queued"
        assert r2.remote_state == "waiting_remote_capacity"

    # Also test execution-plan/preview for pool:any_remote and pool:any_worker with 0 ready workers
    e_empty = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'empty_preview.db'}")
    async with e_empty.begin() as conn:
        await conn.run_sync(CoreBase.metadata.create_all)
    empty_factory = async_sessionmaker(e_empty, class_=AsyncSession, expire_on_commit=False)

    app = FastAPI()
    app.include_router(jobs_router.router, prefix="/api/jobs")

    async def _dep_empty():
        async with empty_factory() as s:
            yield s

    app.dependency_overrides[get_session] = _dep_empty

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for pool_id in ("pool:any_remote", "pool:any_worker"):
            r = await client.post(
                "/api/jobs/execution-plan/preview",
                json={
                    "name": f"Preview {pool_id}",
                    "model_id": "boltz2",
                    "mode": "predict",
                    "execution_target_id": pool_id,
                    "params": {"sequence": "ACDEFGHIKLMNPQRSTVWY", "sequence_name": "pep"},
                },
            )
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["request"]["execution_target_id"] == pool_id
            assert isinstance(body.get("approval_digest"), str) and len(body["approval_digest"]) == 64
            reqs = target_service.selected_plan_cpu_ram_requirements(body["plan"])
            assert reqs["cpus"] > 0 and reqs["memory_bytes"] > 0

    await engine.dispose()
    await e_empty.dispose()
