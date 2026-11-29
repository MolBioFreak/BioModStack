"""Isolated SQLite and unit tests for Lane 1B GPU partitioning and telemetry fixes."""
from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from database import Base, ExecutionTarget, Job
import services.gpu_orchestrator as scheduler
from services.gpu_orchestrator import (
    _claim_remote_job,
    _reserve_remote_capacity,
    extract_partition_policy,
)
from services.remote_execution import targets, telemetry as telemetry_mod, telemetry_probe


def _fresh_inventory() -> dict[str, Any]:
    return {
        "status": "complete",
        "present": True,
        "running": True,
        "checked_at": datetime.utcnow().isoformat(),
    }


def _make_target(
    target_id: str = "vast:1",
    *,
    instance_id: str = "1",
    gpu_count: int = 1,
    partition: dict[str, Any] | None = None,
    managed_boot_id: str = "boot-1",
) -> ExecutionTarget:
    metadata: dict[str, Any] = {
        "inventory": _fresh_inventory(),
        "managed_boot_id": managed_boot_id,
    }
    if partition is not None:
        metadata["partition"] = partition
    return ExecutionTarget(
        id=target_id,
        provider="vast",
        provider_instance_id=instance_id,
        active=True,
        state="ready",
        host="worker.example.test",
        port=22,
        username="root",
        remote_root="/opt/biomodstack",
        host_key_sha256="a" * 64,
        activated_at=datetime.utcnow(),
        capabilities={"gpu_count": gpu_count},
        provider_metadata=metadata,
        pricing={},
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )


def _make_job(
    job_id: str,
    *,
    target_id: str = "vast:1",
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
    per_gpu_used: dict[int, int] | None = None,
) -> dict[str, Any]:
    used_map = per_gpu_used or {}
    return {
        "available": True,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "gpus": [
            {
                "index": idx,
                "uuid": f"GPU-{idx}",
                "name": "A100-SXM4-40GB",
                "memory_total_mb": memory_total_mb,
                "memory_used_mb": used_map.get(idx, memory_used_mb),
                "utilization": 0,
            }
            for idx in range(gpu_count)
        ],
        "gpu_processes": list(gpu_processes or []),
    }


@pytest_asyncio.fixture
async def db_factory(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        scheduler,
        "read_scheduler_config",
        lambda: {
            "global": {
                "target_vram_fill": 0.90,
                "vram_safety_margin_mb": 0,
                "busy_threshold": 0.95,
                "cooldown_ms": 0,
                "nanopore_vram_fraction": 0.75,
            },
            "overrides": {},
            "concurrency_limits": {},
        },
    )
    db_path = tmp_path / "partition-test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}", connect_args={"timeout": 30})
    async with engine.begin() as conn:
        await conn.execute(text("PRAGMA journal_mode=WAL"))
        await conn.execute(text("PRAGMA busy_timeout=30000"))
        await conn.run_sync(Base.metadata.create_all)
    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield factory, tmp_path
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 1. extract_partition_policy unit tests
# ---------------------------------------------------------------------------

def test_extract_partition_policy_defaults_and_normalization():
    expected_defaults = {
        "max_vram_mb": None,
        "reserved_vram_mb": 0,
        "max_concurrent_jobs": None,
        "target_vram_fill": None,
    }
    assert extract_partition_policy(None) == expected_defaults
    assert extract_partition_policy({}) == expected_defaults
    assert extract_partition_policy({"partition": None}) == expected_defaults
    assert extract_partition_policy({"partition": "bad"}) == expected_defaults

    assert extract_partition_policy({
        "partition": {
            "max_vram_mb": "24000",
            "reserved_vram_mb": 4096,
            "max_concurrent_jobs": 2,
            "target_vram_fill": 0.85,
        }
    }) == {
        "max_vram_mb": 24000,
        "reserved_vram_mb": 4096,
        "max_concurrent_jobs": 2,
        "target_vram_fill": 0.85,
    }

    # Booleans, non-positives, NaN/Inf, and invalid strings fall back safely.
    assert extract_partition_policy({
        "partition": {
            "max_vram_mb": True,
            "reserved_vram_mb": -500,
            "max_concurrent_jobs": 0,
            "target_vram_fill": float("nan"),
        }
    }) == expected_defaults

    assert extract_partition_policy({
        "partition": {
            "max_vram_mb": -100,
            "reserved_vram_mb": "nope",
            "max_concurrent_jobs": False,
            "target_vram_fill": 1.5,
        }
    }) == {
        "max_vram_mb": None,
        "reserved_vram_mb": 0,
        "max_concurrent_jobs": None,
        "target_vram_fill": 0.99,
    }

    assert extract_partition_policy({"partition": {"target_vram_fill": 0.01}}) == {
        "max_vram_mb": None,
        "reserved_vram_mb": 0,
        "max_concurrent_jobs": None,
        "target_vram_fill": 0.05,
    }


# ---------------------------------------------------------------------------
# 2. max_concurrent_jobs: only enforced when explicitly configured
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_max_concurrent_jobs_default_uncapped_and_explicit_cap_enforced(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    async def telemetry(_target):
        return _gpu_telemetry(memory_total_mb=40960, memory_used_mb=0)
    monkeypatch.setattr(targets, "remote_target_telemetry", telemetry)

    async with factory() as s:
        s.add(_make_target("vast:uncapped", instance_id="1", partition=None))
        s.add(_make_target("vast:capped", instance_id="2", partition={"max_concurrent_jobs": 2}))
        for i in range(1, 5):
            s.add(_make_job(f"u-{i}", target_id="vast:uncapped", vram_estimate_mb=6000, output_dir=str(tmp_path / f"u-{i}")))
        for i in range(1, 4):
            s.add(_make_job(f"c-{i}", target_id="vast:capped", vram_estimate_mb=6000, output_dir=str(tmp_path / f"c-{i}")))
        await s.commit()

    # Uncapped target admits all 4 fitting jobs (no implicit fixed concurrency cap).
    async with factory() as s:
        for i in range(1, 5):
            job = await s.get(Job, f"u-{i}")
            assert await _claim_remote_job(s, job, gpu_id=0, vram_estimate_mb=6000) is not None

    # Explicitly capped target (max_concurrent_jobs=2) admits 2 and rejects the 3rd.
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "c-1"), gpu_id=0, vram_estimate_mb=6000) is not None
        assert await _claim_remote_job(s, await s.get(Job, "c-2"), gpu_id=0, vram_estimate_mb=6000) is not None
        assert await _claim_remote_job(s, await s.get(Job, "c-3"), gpu_id=0, vram_estimate_mb=6000) is None


@pytest.mark.asyncio
async def test_max_concurrent_jobs_applies_to_cpu_only_remote_jobs(db_factory):
    factory, tmp_path = db_factory
    async with factory() as s:
        s.add(_make_target("vast:cpu", instance_id="cpu", partition={"max_concurrent_jobs": 1}))
        s.add(_make_job("cpu-1", target_id="vast:cpu", vram_estimate_mb=0, output_dir=str(tmp_path / "cpu-1")))
        s.add(_make_job("cpu-2", target_id="vast:cpu", vram_estimate_mb=0, output_dir=str(tmp_path / "cpu-2")))
        await s.commit()

    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "cpu-1"), gpu_id=None, vram_estimate_mb=0) is not None
        assert await _claim_remote_job(s, await s.get(Job, "cpu-2"), gpu_id=None, vram_estimate_mb=0) is None


# ---------------------------------------------------------------------------
# 3. reserved_vram_mb non-double-counting with notebook & attributed BMS jobs
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_reserved_vram_non_double_counting_notebook_and_bms_processes(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    # 40000 MB card, fill=0.90 -> 36000 MB fillable budget, safety_margin=0.
    # Operator reserves 10000 MB for Colab notebook.
    observed = {"used": 6000, "procs": []}
    async def telemetry(_target):
        return _gpu_telemetry(
            memory_total_mb=40000,
            memory_used_mb=observed["used"],
            gpu_processes=observed["procs"],
        )
    monkeypatch.setattr(targets, "remote_target_telemetry", telemetry)

    async with factory() as s:
        s.add(_make_target("vast:nb", instance_id="nb", partition={"reserved_vram_mb": 10000}))
        s.add(_make_job("j1", target_id="vast:nb", vram_estimate_mb=26000, output_dir=str(tmp_path / "j1")))
        s.add(_make_job("j2", target_id="vast:nb", vram_estimate_mb=27000, output_dir=str(tmp_path / "j2")))
        await s.commit()

    # Case A: Notebook uses 6000 MB (< 10000 reserved).
    # effective_non_bms = max(6000, 10000) = 10000 (NOT 6000 + 10000 = 16000!).
    # Available = 36000 - 10000 = 26000 MB -> 27000 rejected, 26000 admitted!
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "j2"), gpu_id=0, vram_estimate_mb=27000) is None
        assert await _claim_remote_job(s, await s.get(Job, "j1"), gpu_id=0, vram_estimate_mb=26000) is not None

    # Case B: Now j1 is running and positively attributed 16000 MB (estimate 26000 -> shortfall 10000).
    # Notebook uses 4000 MB (observed_used = 20000).
    # bms_obs = 16000, non_bms_obs = 4000 -> effective_non_bms = max(4000, 10000) = 10000.
    # effective_used = 16000 + 10000 + 10000 = 36000 -> even a 1000 MB job must be rejected
    # (proves notebook reserve is STILL protected when BMS job is running!).
    async with factory() as s:
        j1 = await s.get(Job, "j1")
        j1.queue_status = "running"
        j1.remote_attempt_id = "att-1"
        j1.provenance = {**j1.provenance, "remote_execution_receipt": {"boot_id": "boot-1", "generation": 0}}
        s.add(_make_job("j3", target_id="vast:nb", vram_estimate_mb=1000, output_dir=str(tmp_path / "j3")))
        await s.commit()

    observed["used"] = 20000
    observed["procs"] = [{
        "gpu_uuid": "GPU-0",
        "memory_used_mb": 16000,
        "job_id": "j1",
        "attempt_id": "att-1",
        "execution_target_id": "vast:nb",
        "boot_id": "boot-1",
        "generation": 0,
        "continuation_lease_id": None,
    }]
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "j3"), gpu_id=0, vram_estimate_mb=1000) is None

    # Case C: Notebook grows to 14000 MB (> 10000 reserved) while no BMS jobs active.
    # effective_non_bms = max(14000, 10000) = 14000; available = 36000 - 14000 = 22000.
    async with factory() as s:
        j1 = await s.get(Job, "j1")
        j1.provenance = {
            **j1.provenance,
            "remote_execution_assignment": {
                **j1.provenance["remote_execution_assignment"],
                "released_at": datetime.utcnow().isoformat() + "Z",
            },
        }
        s.add(_make_job("j4", target_id="vast:nb", vram_estimate_mb=23000, output_dir=str(tmp_path / "j4")))
        s.add(_make_job("j5", target_id="vast:nb", vram_estimate_mb=22000, output_dir=str(tmp_path / "j5")))
        await s.commit()

    observed["used"] = 14000
    observed["procs"] = []
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "j4"), gpu_id=0, vram_estimate_mb=23000) is None
        assert await _claim_remote_job(s, await s.get(Job, "j5"), gpu_id=0, vram_estimate_mb=22000) is not None


# ---------------------------------------------------------------------------
# 4. max_vram_mb (both BMS cap AND physical headroom) + target_vram_fill
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_max_vram_mb_enforces_both_bms_cap_and_physical_headroom(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    # 40000 MB physical card, max_vram_mb=16000, fill=0.90 (physical fillable = 36000).
    used_holder = [0]
    async def telemetry(_target):
        return _gpu_telemetry(memory_total_mb=40000, memory_used_mb=used_holder[0])
    monkeypatch.setattr(targets, "remote_target_telemetry", telemetry)

    async with factory() as s:
        s.add(_make_target("vast:cap", instance_id="cap", partition={"max_vram_mb": 16000}))
        s.add(_make_job("p1", target_id="vast:cap", vram_estimate_mb=10000, output_dir=str(tmp_path / "p1")))
        s.add(_make_job("p2", target_id="vast:cap", vram_estimate_mb=7000, output_dir=str(tmp_path / "p2")))
        s.add(_make_job("p3", target_id="vast:cap", vram_estimate_mb=6000, output_dir=str(tmp_path / "p3")))
        await s.commit()

    # BMS cap check: 10000 fits (<= 16000); 10000+7000=17000 > 16000 rejected; 10000+6000=16000 fits!
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "p1"), gpu_id=0, vram_estimate_mb=10000) is not None
        assert await _claim_remote_job(s, await s.get(Job, "p2"), gpu_id=0, vram_estimate_mb=7000) is None
        assert await _claim_remote_job(s, await s.get(Job, "p3"), gpu_id=0, vram_estimate_mb=6000) is not None

    # Physical headroom check: release p1 & p3, then notebook consumes 30000 MB.
    # Physical fillable = 36000 - 30000 = 6000 MB; BMS cap = 16000 MB.
    # A 10000 MB job fits BMS cap (10000 <= 16000) but MUST be rejected on physical headroom!
    async with factory() as s:
        for jid in ("p1", "p3"):
            j = await s.get(Job, jid)
            j.provenance = {
                **j.provenance,
                "remote_execution_assignment": {
                    **j.provenance["remote_execution_assignment"],
                    "released_at": datetime.utcnow().isoformat() + "Z",
                },
            }
        s.add(_make_job("p4", target_id="vast:cap", vram_estimate_mb=10000, output_dir=str(tmp_path / "p4")))
        s.add(_make_job("p5", target_id="vast:cap", vram_estimate_mb=6000, output_dir=str(tmp_path / "p5")))
        await s.commit()

    used_holder[0] = 30000
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "p4"), gpu_id=0, vram_estimate_mb=10000) is None
        assert await _claim_remote_job(s, await s.get(Job, "p5"), gpu_id=0, vram_estimate_mb=6000) is not None


@pytest.mark.asyncio
async def test_max_vram_mb_auto_packs_onto_uncapped_sibling_gpu(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    async def telemetry(_target):
        return _gpu_telemetry(memory_total_mb=40000, memory_used_mb=0, gpu_count=2)
    monkeypatch.setattr(targets, "remote_target_telemetry", telemetry)

    async with factory() as s:
        s.add(_make_target("vast:dual", instance_id="dual", gpu_count=2, partition={"max_vram_mb": 12000}))
        s.add(_make_job("d-1", target_id="vast:dual", vram_estimate_mb=10000, output_dir=str(tmp_path / "d-1")))
        s.add(_make_job("d-2", target_id="vast:dual", vram_estimate_mb=10000, output_dir=str(tmp_path / "d-2")))
        s.add(_make_job("d-3", target_id="vast:dual", vram_estimate_mb=4000, output_dir=str(tmp_path / "d-3")))
        await s.commit()

    async with factory() as s:
        j1 = await s.get(Job, "d-1")
        assert await _claim_remote_job(s, j1, gpu_id=0, vram_estimate_mb=10000) is not None
        assert j1.assigned_gpu == 0
        # Auto-pack (gpu_id=None) skips GPU 0 (10000+10000 > 12000) and places d-2 on GPU 1.
        j2 = await s.get(Job, "d-2")
        assert await _claim_remote_job(s, j2, gpu_id=None, vram_estimate_mb=10000) is not None
        assert j2.assigned_gpu == 1
        # Both GPUs have 10000/12000 used; 4000 MB fits neither.
        j3 = await s.get(Job, "d-3")
        assert await _claim_remote_job(s, j3, gpu_id=None, vram_estimate_mb=4000) is None


@pytest.mark.asyncio
async def test_partition_target_vram_fill_override(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    # Global fill is 0.90 (36000 MB on 40000 MB card), but partition overrides fill to 0.50 (20000 MB).
    async def telemetry(_target):
        return _gpu_telemetry(memory_total_mb=40000, memory_used_mb=0)
    monkeypatch.setattr(targets, "remote_target_telemetry", telemetry)

    async with factory() as s:
        s.add(_make_target("vast:fill", instance_id="fill", partition={"target_vram_fill": 0.50}))
        s.add(_make_job("f-big", target_id="vast:fill", vram_estimate_mb=21000, output_dir=str(tmp_path / "f-big")))
        s.add(_make_job("f-ok", target_id="vast:fill", vram_estimate_mb=20000, output_dir=str(tmp_path / "f-ok")))
        await s.commit()

    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "f-big"), gpu_id=0, vram_estimate_mb=21000) is None
        assert await _claim_remote_job(s, await s.get(Job, "f-ok"), gpu_id=0, vram_estimate_mb=20000) is not None


# ---------------------------------------------------------------------------
# 5. Landmine 4: nanopore_vram_fraction + active nanopore shortfall + max_vram_mb
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_nanopore_remote_fraction_and_active_owner_shortfall_on_large_gpu(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    # 80 GB H100 (81920 MB) with custom nanopore_vram_fraction=0.60 -> 49152 MB per nanopore job!
    monkeypatch.setattr(
        scheduler,
        "read_scheduler_config",
        lambda: {
            "global": {
                "target_vram_fill": 0.90,
                "vram_safety_margin_mb": 0,
                "busy_threshold": 0.95,
                "cooldown_ms": 0,
                "nanopore_vram_fraction": 0.60,
            },
            "overrides": {},
            "concurrency_limits": {},
        },
    )
    observed = {"used": 0, "procs": []}
    async def telemetry(_target):
        return _gpu_telemetry(
            memory_total_mb=81920,
            memory_used_mb=observed["used"],
            gpu_processes=observed["procs"],
        )
    monkeypatch.setattr(targets, "remote_target_telemetry", telemetry)

    async with factory() as s:
        s.add(_make_target("vast:h100", instance_id="h100"))
        s.add(_make_job("np-1", target_id="vast:h100", model_id="nanopore", vram_estimate_mb=12288, output_dir=str(tmp_path / "np-1")))
        s.add(_make_job("np-2", target_id="vast:h100", model_id="nanopore", vram_estimate_mb=12288, output_dir=str(tmp_path / "np-2")))
        s.add(_make_job("peer-big", target_id="vast:h100", model_id="cpu-only", vram_estimate_mb=30000, output_dir=str(tmp_path / "peer-big")))
        s.add(_make_job("peer-fit", target_id="vast:h100", model_id="cpu-only", vram_estimate_mb=20000, output_dir=str(tmp_path / "peer-fit")))
        await s.commit()

    # Claim first nanopore job: admission_snapshot records full 49152 MB (not 12288 MB!).
    async with factory() as s:
        np1 = await s.get(Job, "np-1")
        assert await _claim_remote_job(s, np1, gpu_id=0, vram_estimate_mb=12288) is not None
        snap = np1.provenance["remote_execution_assignment"]["admission_snapshot"]
        assert snap["required_per_gpu_mb"] == int(81920 * 0.60)

    # Even if an older/legacy nanopore claim recorded required_per_gpu_mb=12288,
    # active nanopore owner shortfall MUST still use the per-card 49152 MB floor!
    async with factory() as s:
        np1 = await s.get(Job, "np-1")
        prov = dict(np1.provenance)
        assign = dict(prov["remote_execution_assignment"])
        assign["admission_snapshot"] = {**assign["admission_snapshot"], "required_per_gpu_mb": 12288}
        prov["remote_execution_assignment"] = assign
        np1.provenance = prov
        await s.commit()

    async with factory() as s:
        # Second nanopore job needs 49152 MB; only 81920 - 49152 = 32768 MB free -> REJECTED.
        assert await _claim_remote_job(s, await s.get(Job, "np-2"), gpu_id=0, vram_estimate_mb=12288) is None
        # Non-nanopore 30000 MB job: fill budget = 81920 * 0.90 = 73728; 73728 - 49152 = 24576 < 30000 -> REJECTED.
        # (If nanopore had been under-reserved at 12288, 73728 - 12288 = 61440 would have wrongly admitted it!)
        assert await _claim_remote_job(s, await s.get(Job, "peer-big"), gpu_id=0, vram_estimate_mb=30000) is None
        # Non-nanopore 20000 MB job fits inside remaining 24576 MB -> ADMITTED.
        assert await _claim_remote_job(s, await s.get(Job, "peer-fit"), gpu_id=0, vram_estimate_mb=20000) is not None

    # Partial live attribution (20000 MB observed out of 49152 MB nanopore floor):
    # shortfall = 29152 MB so total nanopore reservation stays 49152 MB (+ 20000 peer-fit = 69152).
    async with factory() as s:
        np1 = await s.get(Job, "np-1")
        np1.queue_status = "running"
        np1.remote_attempt_id = "np-att-1"
        np1.provenance = {**np1.provenance, "remote_execution_receipt": {"boot_id": "boot-1", "generation": 0}}
        s.add(_make_job("peer-over-live", target_id="vast:h100", model_id="cpu-only", vram_estimate_mb=5000, output_dir=str(tmp_path / "peer-over-live")))
        s.add(_make_job("peer-fit-live", target_id="vast:h100", model_id="cpu-only", vram_estimate_mb=4000, output_dir=str(tmp_path / "peer-fit-live")))
        await s.commit()

    observed["used"] = 20000
    observed["procs"] = [{
        "gpu_uuid": "GPU-0",
        "memory_used_mb": 20000,
        "job_id": "np-1",
        "attempt_id": "np-att-1",
        "execution_target_id": "vast:h100",
        "boot_id": "boot-1",
        "generation": 0,
        "continuation_lease_id": None,
    }]
    # Fill budget = 73728; used = 20000 + 29152 (np-1 shortfall) + 20000 (peer-fit) = 69152; 4576 MB left.
    async with factory() as s:
        assert await _claim_remote_job(s, await s.get(Job, "peer-over-live"), gpu_id=0, vram_estimate_mb=5000) is None
        assert await _claim_remote_job(s, await s.get(Job, "peer-fit-live"), gpu_id=0, vram_estimate_mb=4000) is not None


@pytest.mark.asyncio
async def test_nanopore_incoming_respects_partition_max_vram_mb(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    # 80 GB card, notebook uses 40000 MB, partition max_vram_mb=32000, nanopore_vram_fraction=0.75.
    # effective_card_mb = min(81920, 32000) = 32000 -> incoming_req = 24000 MB.
    # Physical: 40000 + 24000 = 64000 <= 81920 (PASS). BMS cap: 0 + 24000 <= 32000 (PASS).
    used_holder = [40000]
    async def telemetry(_target):
        return _gpu_telemetry(memory_total_mb=81920, memory_used_mb=used_holder[0])
    monkeypatch.setattr(targets, "remote_target_telemetry", telemetry)

    async with factory() as s:
        s.add(_make_target("vast:part-np", instance_id="part-np", partition={"max_vram_mb": 32000}))
        s.add(_make_job("np-a", target_id="vast:part-np", model_id="nanopore", vram_estimate_mb=12288, output_dir=str(tmp_path / "np-a")))
        s.add(_make_job("np-b", target_id="vast:part-np", model_id="nanopore", vram_estimate_mb=12288, output_dir=str(tmp_path / "np-b")))
        s.add(_make_job("fit-8k", target_id="vast:part-np", model_id="cpu-only", vram_estimate_mb=8000, output_dir=str(tmp_path / "fit-8k")))
        await s.commit()

    async with factory() as s:
        np_a = await s.get(Job, "np-a")
        assert await _claim_remote_job(s, np_a, gpu_id=0, vram_estimate_mb=12288) is not None
        assert np_a.provenance["remote_execution_assignment"]["admission_snapshot"]["required_per_gpu_mb"] == 24000
        # Second nanopore needs 24000 MB; 24000 + 24000 = 48000 > max_vram_mb (32000) -> REJECTED.
        assert await _claim_remote_job(s, await s.get(Job, "np-b"), gpu_id=0, vram_estimate_mb=12288) is None
        # Remaining BMS partition headroom is 32000 - 24000 = 8000 MB; physical fillable = 81920*0.9 - 64000 = 9728 >= 8000 -> ADMITTED.
        assert await _claim_remote_job(s, await s.get(Job, "fit-8k"), gpu_id=0, vram_estimate_mb=8000) is not None


# ---------------------------------------------------------------------------
# 6. Landmine 4: aware vs naive UTC started_at & claimed_at normalization
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_aware_and_naive_started_at_claimed_at_utc_cooldown_safety(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    monkeypatch.setattr(
        scheduler,
        "read_scheduler_config",
        lambda: {
            "global": {
                "target_vram_fill": 0.90,
                "vram_safety_margin_mb": 0,
                "busy_threshold": 0.95,
                "cooldown_ms": 60000,
            },
            "overrides": {},
            "concurrency_limits": {},
        },
    )
    async def telemetry(_target):
        return _gpu_telemetry(memory_total_mb=40960, memory_used_mb=0)
    monkeypatch.setattr(targets, "remote_target_telemetry", telemetry)

    now_utc = datetime.now(timezone.utc)
    plus_two = timezone(timedelta(hours=2))
    async with factory() as s:
        s.add(_make_target("vast:tz", instance_id="tz"))
        # Owner 1 has naive UTC started_at (5s ago) and non-UTC offset claimed_at (+02:00, 10s ago).
        owner1 = _make_job("tz-1", target_id="vast:tz", vram_estimate_mb=4000, output_dir=str(tmp_path / "tz-1"))
        owner1.status = "running"
        owner1.queue_status = "running"
        owner1.assigned_gpu = 0
        owner1.started_at = (now_utc - timedelta(seconds=5)).replace(tzinfo=None)
        owner1.provenance = {
            "remote_execution_assignment": {
                "policy": "vram_packing",
                "lease_id": "lease-1",
                "execution_target_id": "vast:tz",
                "root_job_id": "tz-1",
                "gpu_indices": [0],
                "claimed_at": (now_utc - timedelta(seconds=10)).astimezone(plus_two).isoformat(),
                "admission_snapshot": {"required_per_gpu_mb": 4000, "devices": [{"gpu_index": 0, "gpu_uuid": "GPU-0"}]},
            }
        }
        # Owner 2 has aware UTC started_at (2s ago) and Z claimed_at (30s ago).
        owner2 = _make_job("tz-2", target_id="vast:tz", vram_estimate_mb=4000, output_dir=str(tmp_path / "tz-2"))
        owner2.status = "running"
        owner2.queue_status = "running"
        owner2.assigned_gpu = 0
        owner2.started_at = now_utc - timedelta(seconds=2)
        owner2.provenance = {
            "remote_execution_assignment": {
                "policy": "vram_packing",
                "lease_id": "lease-2",
                "execution_target_id": "vast:tz",
                "root_job_id": "tz-2",
                "gpu_indices": [0],
                "claimed_at": (now_utc - timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                "admission_snapshot": {"required_per_gpu_mb": 4000, "devices": [{"gpu_index": 0, "gpu_uuid": "GPU-0"}]},
            }
        }
        candidate = _make_job("tz-3", target_id="vast:tz", vram_estimate_mb=4000, output_dir=str(tmp_path / "tz-3"))
        s.add_all([owner1, owner2, candidate])
        await s.commit()

    # Must not raise TypeError comparing aware/naive datetimes, and must enforce the 60s cooldown.
    async with factory() as s:
        cand = await s.get(Job, "tz-3")
        assert await _claim_remote_job(s, cand, gpu_id=0, vram_estimate_mb=4000) is None

    # Move both owners outside the 60s cooldown (using aware +02:00 started_at and Z claimed_at): must admit.
    old_utc = now_utc - timedelta(seconds=120)
    async with factory() as s:
        for jid in ("tz-1", "tz-2"):
            owner = await s.get(Job, jid)
            owner.started_at = old_utc.astimezone(plus_two) if jid == "tz-2" else old_utc.replace(tzinfo=None)
            owner.provenance = {
                **owner.provenance,
                "remote_execution_assignment": {
                    **owner.provenance["remote_execution_assignment"],
                    "claimed_at": old_utc.astimezone(plus_two).isoformat(),
                },
            }
        await s.commit()

    async with factory() as s:
        cand = await s.get(Job, "tz-3")
        assert await _claim_remote_job(s, cand, gpu_id=0, vram_estimate_mb=4000) is not None


# ---------------------------------------------------------------------------
# 7. Multi-target independence + BEGIN IMMEDIATE concurrency + savepoint safety
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_multi_target_partition_independence(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    async def telemetry(_target):
        # Identical GPU index 0 / UUID GPU-0 on both targets.
        return _gpu_telemetry(memory_total_mb=40000, memory_used_mb=0)
    monkeypatch.setattr(targets, "remote_target_telemetry", telemetry)

    async with factory() as s:
        # t1: 40000 MB card, fill=0.50 -> 20000 MB fillable; reserved=16000 -> 4000 MB headroom;
        # max_vram_mb=10000, max_concurrent_jobs=1.
        s.add(_make_target(
            "vast:t1", instance_id="t1",
            partition={"max_vram_mb": 10000, "reserved_vram_mb": 16000, "max_concurrent_jobs": 1, "target_vram_fill": 0.50},
        ))
        s.add(_make_target("vast:t2", instance_id="t2", partition=None))
        s.add(_make_job("t1-over", target_id="vast:t1", vram_estimate_mb=8000, output_dir=str(tmp_path / "t1-over")))
        s.add(_make_job("t1-a", target_id="vast:t1", vram_estimate_mb=4000, output_dir=str(tmp_path / "t1-a")))
        s.add(_make_job("t1-b", target_id="vast:t1", vram_estimate_mb=1000, output_dir=str(tmp_path / "t1-b")))
        s.add(_make_job("t2-a", target_id="vast:t2", vram_estimate_mb=16000, output_dir=str(tmp_path / "t2-a")))
        s.add(_make_job("t2-b", target_id="vast:t2", vram_estimate_mb=16000, output_dir=str(tmp_path / "t2-b")))
        await s.commit()

    async with factory() as s:
        # 8000 MB exceeds t1's 4000 MB fillable headroom (40000*0.5 - 16000).
        assert await _claim_remote_job(s, await s.get(Job, "t1-over"), gpu_id=0, vram_estimate_mb=8000) is None
        # 4000 MB fits t1.
        assert await _claim_remote_job(s, await s.get(Job, "t1-a"), gpu_id=0, vram_estimate_mb=4000) is not None
        # Blocked on t1 by max_concurrent_jobs=1.
        assert await _claim_remote_job(s, await s.get(Job, "t1-b"), gpu_id=0, vram_estimate_mb=1000) is None
        # t2 is completely independent: admits two 16000 MB jobs despite t1's strict partition.
        assert await _claim_remote_job(s, await s.get(Job, "t2-a"), gpu_id=0, vram_estimate_mb=16000) is not None
        assert await _claim_remote_job(s, await s.get(Job, "t2-b"), gpu_id=0, vram_estimate_mb=16000) is not None


@pytest.mark.asyncio
async def test_concurrent_claims_begin_immediate_and_nested_savepoint_safety(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    async def telemetry(_target):
        return _gpu_telemetry(memory_total_mb=40000, memory_used_mb=0)
    monkeypatch.setattr(targets, "remote_target_telemetry", telemetry)

    async with factory() as s:
        s.add(_make_target("vast:race", instance_id="race", partition={"max_vram_mb": 16000, "max_concurrent_jobs": 2}))
        for i in range(1, 6):
            s.add(_make_job(f"r-{i}", target_id="vast:race", vram_estimate_mb=8000, output_dir=str(tmp_path / f"r-{i}")))
        await s.commit()

    barrier = asyncio.Event()
    ready = 0

    async def worker(job_id: str):
        nonlocal ready
        async with factory() as s:
            job = await s.get(Job, job_id)
            ready += 1
            if ready == 5:
                barrier.set()
            await barrier.wait()
            return await _claim_remote_job(s, job, gpu_id=0, vram_estimate_mb=8000)

    results = await asyncio.gather(*(worker(f"r-{i}") for i in range(1, 6)))
    assert sum(res is not None for res in results) == 2

    # Also verify calling _reserve_remote_capacity inside an existing caller savepoint
    # never breaks or commits the outer savepoint, and reads fresh partition metadata under lock.
    async with factory() as s:
        target = await s.get(ExecutionTarget, "vast:race")
        s.add(_make_job("sp-job", target_id="vast:race", vram_estimate_mb=8000, output_dir=str(tmp_path / "sp")))
        await s.commit()

        # Concurrently relax partition in a second session while `target` stays stale in `s`.
        async with factory() as updater:
            t_upd = await updater.get(ExecutionTarget, "vast:race")
            t_upd.provider_metadata = {
                **t_upd.provider_metadata,
                "partition": {"max_vram_mb": 24000, "max_concurrent_jobs": 3},
            }
            await updater.commit()

        sp_job = await s.get(Job, "sp-job")
        async with s.begin_nested() as outer_sp:
            assignment = await _reserve_remote_capacity(
                s, sp_job, target, vram_estimate_mb=8000, gpu_ids=[0]
            )
            assert assignment is not None
            await outer_sp.rollback()
        await s.rollback()


# ---------------------------------------------------------------------------
# 8. Landmine 2: telemetry.py get_data_root persistence & provider metadata
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_telemetry_snapshot_persistence_uses_get_data_root_and_reports_provider(tmp_path, monkeypatch):
    import paths as paths_mod

    monkeypatch.setattr(paths_mod, "get_data_root", lambda: tmp_path)
    store = telemetry_mod.RemoteTelemetry(persist=True)
    assert store._snapshot_path() == tmp_path / "remote_telemetry_state.json"

    worker = _make_target("vast:42", instance_id="42")
    state = {"history": deque(maxlen=361), "failures": 0, "due": 0, "epoch": "ep-1"}
    store.entries[telemetry_mod.identity(worker)] = state

    raw_payload = {
        "worker_time": 100.0,
        "gpus": [{
            "index": 0, "uuid": "GPU-0", "name": "T4",
            "memory_total_mb": 15360, "memory_used_mb": 512, "utilization": 10,
            "temperature": 45, "power_draw_w": 35, "power_limit_w": 70,
        }],
        "cpu": {"scope": "cgroup", "allocated_cores": 2, "usage_seconds": 10.0},
        "ram": {"scope": "cgroup", "limit_bytes": 12 * 1024**3, "used_bytes": 2 * 1024**3},
        "disk": {"path": "/opt/biomodstack", "total_bytes": 100 * 1024**3, "free_bytes": 80 * 1024**3},
        "network": {},
    }

    async def fake_run_remote(*_args, **_kwargs):
        return SimpleNamespace(stdout=json.dumps(raw_payload))

    monkeypatch.setattr(telemetry_mod, "run_remote", fake_run_remote)
    await store.collect(worker, state)

    snap_file = tmp_path / "remote_telemetry_state.json"
    assert snap_file.is_file()

    # A second RemoteTelemetry instance reloads the persisted snapshot from get_data_root().
    reloaded = telemetry_mod.RemoteTelemetry(persist=True)
    reading = reloaded.read(worker)
    assert reading["available"] is True
    assert reading["source"] == "active_vast"
    assert reading["provider"] == "vast"
    assert len(reading["gpus"]) == 1

    # target=None preserves source='active_vast' and omits provider.
    none_reading = reloaded.read(None)
    assert none_reading["source"] == "active_vast"
    assert "provider" not in none_reading
    assert none_reading["available"] is False

    # Colab provider is surfaced cleanly while keeping source='active_vast' for compatibility.
    colab_target = SimpleNamespace(
        id="colab:m-s-abc",
        provider="colab",
        provider_instance_id="m-s-abc",
        active=False,
        state="ready",
        host="proxy.example.test",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
        host_key_sha256="b" * 64,
        activated_at=datetime.utcnow(),
        provider_metadata={"inventory": _fresh_inventory()},
    )
    colab_reading = reloaded.read(colab_target)
    assert colab_reading["source"] == "active_vast"
    assert colab_reading["provider"] == "colab"


# ---------------------------------------------------------------------------
# 9. Landmine 5: telemetry_probe.py cgroup v2 inactive_file subtraction
# ---------------------------------------------------------------------------

def _run_probe_with_fake_cgroup(
    monkeypatch,
    tmp_path: Path,
    *,
    memory_max: str = "13631488000",
    memory_current: str = "8000000000",
    memory_stat: str | None = "anon 1000000000\nfile 6500000000\ninactive_file 5000000000\nactive_file 1500000000\n",
    cgroup_v2: bool = True,
) -> dict[str, Any]:
    cg_dir = tmp_path / "cg"
    cg_dir.mkdir(parents=True, exist_ok=True)
    if cgroup_v2:
        (cg_dir / "cgroup.controllers").write_text("cpu memory\n")
        (cg_dir / "memory.max").write_text(memory_max + "\n")
        (cg_dir / "memory.current").write_text(memory_current + "\n")
        if memory_stat is not None:
            (cg_dir / "memory.stat").write_text(memory_stat)

    real_path = telemetry_probe.Path

    def patched_path(arg):
        if str(arg) == "/sys/fs/cgroup":
            return real_path(cg_dir)
        return real_path(arg)

    monkeypatch.setattr(telemetry_probe, "Path", patched_path)
    monkeypatch.setattr(telemetry_probe, "gpu_processes", lambda _root: [])
    monkeypatch.setattr(
        telemetry_probe.subprocess,
        "run",
        lambda *_a, **_k: SimpleNamespace(stdout=""),
    )
    orig_read = telemetry_probe.read

    def fake_read(p):
        if str(p) == "/proc/meminfo":
            return "MemTotal:       16777216 kB\nMemAvailable:   12582912 kB\n"
        return orig_read(p)

    monkeypatch.setattr(telemetry_probe, "read", fake_read)
    return telemetry_probe.snapshot(str(tmp_path))


def test_telemetry_probe_cgroup_v2_subtracts_inactive_file(tmp_path, monkeypatch):
    snap = _run_probe_with_fake_cgroup(
        monkeypatch,
        tmp_path,
        memory_max="13631488000",
        memory_current="8000000000",
        memory_stat="anon 1000000000\ninactive_file 5000000000\nactive_file 1500000000\n",
    )
    assert snap["ram"]["scope"] == "cgroup"
    assert snap["ram"]["limit_bytes"] == 13631488000
    assert snap["ram"]["used_bytes"] == 3000000000


def test_telemetry_probe_cgroup_v2_clamps_to_zero_when_inactive_exceeds_used(tmp_path, monkeypatch):
    snap = _run_probe_with_fake_cgroup(
        monkeypatch,
        tmp_path,
        memory_current="2000000000",
        memory_stat="inactive_file 5000000000\n",
    )
    assert snap["ram"]["scope"] == "cgroup"
    assert snap["ram"]["used_bytes"] == 0


def test_telemetry_probe_cgroup_v2_falls_back_when_memory_stat_missing_or_lacks_key(tmp_path, monkeypatch):
    snap_missing = _run_probe_with_fake_cgroup(
        monkeypatch, tmp_path / "a", memory_current="4000000000", memory_stat=None
    )
    assert snap_missing["ram"]["used_bytes"] == 4000000000

    snap_no_key = _run_probe_with_fake_cgroup(
        monkeypatch, tmp_path / "b", memory_current="4000000000", memory_stat="anon 1000\nmalformed line here\n"
    )
    assert snap_no_key["ram"]["used_bytes"] == 4000000000


def test_telemetry_probe_host_fallback_without_cgroup_v2(tmp_path, monkeypatch):
    snap = _run_probe_with_fake_cgroup(monkeypatch, tmp_path, cgroup_v2=False)
    assert snap["ram"]["scope"] == "host"
    assert snap["ram"]["used_bytes"] == (16777216 - 12582912) * 1024
