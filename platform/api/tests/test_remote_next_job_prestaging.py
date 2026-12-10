"""Tests for R13 next-job background remote pre-staging & R14 post-run GPU release handoff (C8, C9)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, ExecutionTarget, Job
from services import gpu_orchestrator as scheduler
from services.remote_execution import claims as claims_module
from services.remote_execution import executor as executor_module
from services.remote_execution import prestaging as prestaging_module
from services.remote_execution import targets as targets_module
from services.remote_execution.bundle import PreparedRemoteBundle, TransferPlan, _canonical_bytes
from services.remote_execution.contracts import (
    RemoteAttemptStatus,
    RemoteExecutionEnvelope,
    RemoteFileRecord,
)
from services.remote_execution.transport import CommandResult, RemoteTransportError

SOURCE_REV = "a" * 40
SOURCE_TREE = "b" * 40
RUNNER_SHA = "1" * 64
LAUNCHER_SHA = "2" * 64
HOST_KEY_SHA = "c" * 64
BOOT_ID_1 = "11111111-1111-1111-1111-111111111111"
BOOT_ID_2 = "22222222-2222-2222-2222-222222222222"


@pytest.fixture(autouse=True)
def _clean_prestage_registry():
    prestaging_module.reset_prestage_registry()
    yield
    for _tid, (_jid, task) in list(prestaging_module.active_prestage_tasks().items()):
        if not task.done():
            task.cancel()
    prestaging_module.reset_prestage_registry()


async def _make_db(tmp_path: Path, name: str = "prestage.db"):
    db_path = tmp_path / name
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return engine, session_factory


def _make_target(
    target_id: str = "vast:1",
    *,
    host: str = "203.0.113.10",
    port: int = 2210,
    remote_root: str = "/opt/biomodstack",
    host_key_sha256: str = HOST_KEY_SHA,
    gpu_count: int = 1,
    gpu_vram_mb: int = 16384,
    boot_id: str | None = BOOT_ID_1,
    now: datetime | None = None,
) -> ExecutionTarget:
    ts = now or datetime.utcnow()
    metadata: dict[str, Any] = {
        "setup": {"started_at": ts.isoformat()},
        "inventory": {
            "status": "complete",
            "present": True,
            "running": True,
            "checked_at": ts.isoformat(),
        },
        "attachment": {
            "started_at": ts.isoformat(),
            "telemetry": True,
            "host": host,
            "port": port,
            "username": "root",
            "remote_root": remote_root,
            "fingerprint": host_key_sha256,
        },
    }
    if boot_id is not None:
        metadata["managed_boot_id"] = boot_id
    return ExecutionTarget(
        id=target_id,
        provider="vast",
        provider_instance_id=target_id.split(":")[-1],
        active=True,
        state="ready",
        host=host,
        port=port,
        username="root",
        remote_root=remote_root,
        host_key_sha256=host_key_sha256,
        activated_at=ts,
        leased_job_id=None,
        lease_acquired_at=None,
        capabilities={
            "runner_sha256": RUNNER_SHA,
            "nextflow_launcher_sha256": LAUNCHER_SHA,
            "gpu_count": gpu_count,
            "gpu_vram_mb": gpu_vram_mb,
        },
        provider_metadata=metadata,
    )


def _make_active_job(
    job_id: str = "job-running",
    *,
    target_id: str = "vast:1",
    attempt_id: str = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    lease_id: str = "lease-running-1",
    gpu_id: int = 0,
    vram_mb: int = 12000,
    output_dir: str = "/tmp/results/job-running",
    now: datetime | None = None,
) -> Job:
    ts = now or datetime.utcnow()
    return Job(
        id=job_id,
        name=job_id,
        model_id="protenix",
        mode="predict",
        params={"gpu_id": gpu_id, "remote_result_policy": "manual"},
        status="running",
        queue_status="running",
        paused=False,
        assigned_gpu=gpu_id,
        assigned_gpus=[gpu_id],
        vram_estimate_mb=vram_mb,
        output_dir=output_dir,
        execution_target_id=target_id,
        nextflow_run_id=f"remote:{attempt_id}",
        remote_attempt_id=attempt_id,
        remote_state="running",
        execution_source_revision=SOURCE_REV,
        execution_source_tree=SOURCE_TREE,
        execution_bundle_sha256="f" * 64,
        provenance={
            "remote_execution_assignment": {
                "policy": "vram_packing",
                "lease_id": lease_id,
                "execution_target_id": target_id,
                "root_job_id": job_id,
                "gpu_id": gpu_id,
                "gpu_indices": [gpu_id],
                "vram_estimate_mb": vram_mb,
                "claimed_at": ts.isoformat() + "Z",
                "released_at": None,
                "boot_id": BOOT_ID_1,
            },
            "remote_execution_receipt": {
                "attempt_id": attempt_id,
                "execution_target_id": target_id,
                "provider_instance_id": target_id.split(":")[-1],
                "ssh_host": "203.0.113.10",
                "ssh_port": 2210,
                "ssh_username": "root",
                "remote_root": "/opt/biomodstack",
                "remote_attempt_dir": f"/opt/biomodstack/attempts/{attempt_id}",
                "local_result_root": output_dir,
                "generation": 0,
                "boot_id": BOOT_ID_1,
                "claim_lease_id": lease_id,
            },
        },
    )


def _make_queued_job(
    job_id: str,
    *,
    target_id: str = "vast:1",
    output_dir: str,
    model_id: str = "protenix",
    vram_mb: int = 12000,
    remote_state: str | None = "waiting_remote_capacity",
    params: dict[str, Any] | None = None,
    provenance: dict[str, Any] | None = None,
    source_rev: str | None = SOURCE_REV,
    source_tree: str | None = SOURCE_TREE,
    priority: int = 0,
) -> Job:
    return Job(
        id=job_id,
        name=job_id,
        model_id=model_id,
        mode="predict",
        params=dict(params or {"remote_result_policy": "manual"}),
        status="queued",
        queue_status="queued",
        paused=False,
        assigned_gpu=None,
        assigned_gpus=None,
        vram_estimate_mb=vram_mb,
        output_dir=output_dir,
        execution_target_id=target_id,
        remote_state=remote_state,
        execution_source_revision=source_rev,
        execution_source_tree=source_tree,
        provenance=dict(provenance or {}),
        priority=priority,
    )


def _make_real_bundle(
    tmp_path: Path,
    *,
    job: Any,
    target: Any,
    attempt_id: str,
    command: list[str] | None = None,
    created_at: datetime | None = None,
    input_bytes: bytes = b">seq1\nMKTAYIAKQRQISFVKSHFSRQ\n",
    source_rev: str | None = None,
    source_tree: str | None = None,
) -> PreparedRemoteBundle:
    """Build a real Pydantic RemoteExecutionEnvelope & local staging directory."""
    staging_root = tmp_path / "data" / "remote-execution" / "staging" / attempt_id
    staging_root.mkdir(parents=True, exist_ok=False)
    local_attempt = staging_root / "attempt"
    local_attempt.mkdir()
    source_dir = staging_root / "source"
    source_dir.mkdir()
    input_file = staging_root / "input.fasta"
    input_file.write_bytes(input_bytes)

    remote_root = str(target.remote_root).rstrip("/")
    remote_attempt = f"{remote_root}/attempts/{attempt_id}"
    remote_source = f"{remote_attempt}/materialized/source"
    remote_runtime = f"{remote_attempt}/materialized/runtime"
    remote_results = f"{remote_attempt}/results"

    # Determine gpu_ids from job assignment or assigned_gpu, matching bundle.py:2713
    assignment = (getattr(job, "provenance", None) or {}).get("remote_execution_assignment") or {}
    gpu_ids = assignment.get("gpu_indices")
    if not isinstance(gpu_ids, list):
        gpu_ids = [] if getattr(job, "assigned_gpu", None) is None else [int(job.assigned_gpu)]

    rev = source_rev or getattr(job, "execution_source_revision", None) or SOURCE_REV
    tree = source_tree or getattr(job, "execution_source_tree", None) or SOURCE_TREE
    archive_bytes = f"fake-source-{rev}".encode("utf-8")
    archive_path = source_dir / ".bms-source.tar.gz"
    archive_path.write_bytes(archive_bytes)
    archive_sha = hashlib.sha256(archive_bytes).hexdigest()
    input_sha = hashlib.sha256(input_bytes).hexdigest()

    resources = {
        "schema": "bms.target-resources.v1",
        "required": {"cpus": 2, "memory_bytes": 4 * 1024**3, "scratch_bytes": len(input_bytes)},
        "gpu_ids": list(gpu_ids),
        "minimum_gpu_memory_mb": 0,
        "admission_required": True,
    }
    local_output = Path(str(getattr(job, "child_output_dir", None) or getattr(job, "output_dir")))
    local_output.mkdir(parents=True, exist_ok=True)
    effective_cmd = list(command or ["python3", "-c", "print('ok')"])
    records = [
        RemoteFileRecord(
            relative_path="source/.bms-source.tar.gz",
            sha256=archive_sha,
            size_bytes=len(archive_bytes),
            mode=0o644,
            role="source",
        ),
        RemoteFileRecord(
            relative_path="inputs/input.fasta",
            sha256=input_sha,
            size_bytes=len(input_bytes),
            mode=0o644,
            role="input",
        ),
    ]
    envelope = RemoteExecutionEnvelope(
        job_id=str(job.id),
        root_job_id=str(job.id),
        parent_job_id=None,
        attempt_id=attempt_id,
        execution_target_id=str(target.id),
        source_revision=rev,
        source_tree=tree,
        source_archive_sha256=archive_sha,
        command=effective_cmd,
        working_directory=remote_source,
        environment={
            "BMS_TARGET_RESOURCES": json.dumps(resources, sort_keys=True),
            "CUDA_VISIBLE_DEVICES": ",".join(str(g) for g in gpu_ids),
            "BMS_REMOTE_ATTEMPT_ID": attempt_id,
            "BMS_REMOTE_JOB_ID": str(job.id),
            "BMS_REMOTE_OUTPUT_ROOT": remote_results,
            "NXF_ANSI_LOG": "false",
        },
        output_directory=remote_results,
        expected_result_contract={"required_globs": []},
        path_map={str(local_output): remote_results},
        files=records,
        created_at=created_at or datetime.now(timezone.utc),
    )
    payload = _canonical_bytes(envelope.model_dump(mode="json", by_alias=True))
    env_sha = hashlib.sha256(payload).hexdigest()
    (local_attempt / "execution-envelope.json").write_bytes(payload)
    return PreparedRemoteBundle(
        attempt_id=attempt_id,
        local_attempt_dir=local_attempt,
        remote_attempt_dir=remote_attempt,
        remote_source_dir=remote_source,
        remote_runtime_dir=remote_runtime,
        remote_output_alias=remote_results,
        local_output_dir=local_output,
        envelope=envelope,
        envelope_sha256=env_sha,
        runtime_identity_sha256="e" * 64,
        source_transfer=TransferPlan(source_dir, remote_source),
        runtime_transfers=(),
        input_transfers=(TransferPlan(input_file, f"{remote_attempt}/bundle/inputs/input.fasta"),),
    )


def _dummy_invocation(command: list[str] | None = None):
    return SimpleNamespace(
        command=tuple(command or ["python3", "-c", "print('ok')"]),
        requested_json="{}",
        native_parameters={},
        execution_plan=SimpleNamespace(plan_sha256="d" * 64, metadata=SimpleNamespace(dynamic_templates=(), static_components=(), dependencies=(), blockers=())),
    )


def _make_admission(
    target_id: str,
    gpu_ids: list[int],
    *,
    required_cpus: int = 2,
    required_memory_bytes: int = 4 * 1024**3,
    required_scratch_bytes: int = 0,
    minimum_gpu_memory_mb: int = 0,
) -> dict[str, Any]:
    return {
        "schema": "bms.target-resource-admission.v1",
        "execution_target_id": target_id,
        "policy": "vram_packing",
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "required": {
            "cpus": required_cpus,
            "memory_bytes": required_memory_bytes,
            "scratch_bytes": required_scratch_bytes,
        },
        "available": {"cpus": 8, "memory_bytes": 32 * 1024**3, "scratch_bytes": 100 * 1024**3},
        "minimum_gpu_memory_mb": minimum_gpu_memory_mb,
        "devices": [{"gpu_index": g, "gpu_uuid": f"GPU-{g}"} for g in gpu_ids],
    }


@pytest.mark.asyncio
async def test_r13_prestage_queued_job_preserves_queue_state_and_writes_sealed_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C8: Pre-staging stages + prepares queued job WITHOUT changing queue/lease/VRAM state."""
    engine, session_factory = await _make_db(tmp_path)
    data_root = tmp_path / "data"
    monkeypatch.setattr(executor_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(prestaging_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(executor_module, "async_session", session_factory)
    monkeypatch.setattr(prestaging_module, "async_session", session_factory)

    stage_calls: list[str] = []
    prepare_calls: list[list[str]] = []

    async def fake_compile(job_proxy):
        cmd = ["python3", "-c", "print('ok')"]
        return cmd, _dummy_invocation(cmd), {"NXF_ANSI_LOG": "false"}

    async def fake_verify_runner(_conn, _target):
        return None

    async def fake_stage_bundle(_conn, bundle, progress=None, check_fence=None):
        if check_fence is not None:
            await check_fence()
        stage_calls.append(bundle.attempt_id)

    async def fake_run_remote(_conn, argv, **_kwargs):
        prepare_calls.append(list(argv))
        attempt_dir = argv[argv.index("--attempt-dir") + 1]
        attempt_id = attempt_dir.rsplit("/", 1)[-1]
        payload = json.dumps({
            "schema": "bms.remote-attempt-status.v1",
            "attempt_id": attempt_id,
            "job_id": "job-next",
            "state": "prepared",
            "boot_id": BOOT_ID_1,
            "quiescent": False,
        })
        return CommandResult(returncode=0, stdout=payload, stderr="")

    monkeypatch.setattr(prestaging_module, "_compile_prestage_invocation", fake_compile)
    monkeypatch.setattr(prestaging_module, "current_source_identity", lambda: (SOURCE_REV, SOURCE_TREE))
    monkeypatch.setattr(
        prestaging_module,
        "prepare_remote_bundle",
        lambda **kw: _make_real_bundle(
            tmp_path,
            job=kw["job"],
            target=kw["target"],
            attempt_id=kw["attempt_id"],
            command=kw["command"],
        ),
    )
    monkeypatch.setattr(executor_module, "_verify_remote_runner", fake_verify_runner)
    monkeypatch.setattr(executor_module, "_stage_bundle", fake_stage_bundle)
    monkeypatch.setattr(prestaging_module, "run_remote", fake_run_remote)

    try:
        out_next = str(tmp_path / "results" / "job-next")
        async with session_factory() as session:
            target = _make_target("vast:1")
            idle_target = _make_target("vast:idle")
            job_running = _make_active_job("job-running", target_id="vast:1")
            job_next = _make_queued_job("job-next", target_id="vast:1", output_dir=out_next)
            job_on_idle = _make_queued_job(
                "job-idle", target_id="vast:idle", output_dir=str(tmp_path / "results" / "job-idle")
            )
            session.add_all([target, idle_target, job_running, job_next, job_on_idle])
            await session.commit()

        # Idle target (no active claims) must NOT schedule pre-staging.
        async with session_factory() as session:
            idle_t = await session.get(ExecutionTarget, "vast:idle")
            idle_j = await session.get(Job, "job-idle")
            assert (
                await prestaging_module.maybe_schedule_remote_prestage(
                    session, target=idle_t, job=idle_j, session_factory=session_factory
                )
                is None
            )

        # Busy target schedules pre-staging for queued job_next.
        async with session_factory() as session:
            t = await session.get(ExecutionTarget, "vast:1")
            j = await session.get(Job, "job-next")
            task = await prestaging_module.maybe_schedule_remote_prestage(
                session, target=t, job=j, session_factory=session_factory
            )
            assert task is not None
        receipt = await asyncio.wait_for(task, timeout=10)
        assert receipt is not None
        assert len(stage_calls) == 1
        assert len(prepare_calls) == 1
        assert "prepare" in prepare_calls[0]

        # Verify persisted receipt and strict non-mutation / zero-claim invariants.
        async with session_factory() as session:
            t = await session.get(ExecutionTarget, "vast:1")
            j = await session.get(Job, "job-next")
            assert j.status == "queued"
            assert j.queue_status == "queued"
            assert j.paused is False
            assert j.assigned_gpu is None
            assert j.assigned_gpus is None
            assert j.started_at is None
            assert j.remote_state == "waiting_remote_capacity"
            assert j.remote_attempt_id is None
            assert j.nextflow_run_id is None
            assert j.error_message is None
            assert claims_module.job_has_claim(t, j) is False
            assert t.leased_job_id is None
            assert "remote_execution_assignment" not in (j.provenance or {})

            saved = j.provenance["remote_prestaged_attempt"]
            assert saved["schema"] == "bms.remote-prestaged-attempt.v1"
            assert saved["attempt_id"] == stage_calls[0]
            assert saved["execution_target_id"] == "vast:1"
            assert saved["target_identity"] == prestaging_module.target_identity_dict(t)
            assert saved["boot_id"] == BOOT_ID_1
            assert saved["source_revision"] == SOURCE_REV
            assert saved["source_tree"] == SOURCE_TREE
            assert saved["remote_attempt_dir"] == f"/opt/biomodstack/attempts/{saved['attempt_id']}"
            assert saved["remote_source_dir"] == f"/opt/biomodstack/attempts/{saved['attempt_id']}/materialized/source"
            assert saved["remote_runtime_dir"] == f"/opt/biomodstack/attempts/{saved['attempt_id']}/materialized/runtime"
            assert saved["gpu_ids"] == [0]
            assert len(saved["envelope_sha256"]) == 64
            assert len(saved["launch_fingerprint_sha256"]) == 64
            assert saved["prepared_at"].endswith("Z")

            # Local staging dir must have been cleaned up.
            assert not (data_root / "remote-execution" / "staging" / saved["attempt_id"]).exists()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_r13_per_target_cap_max_one_inflight_and_one_prestaged_across_fleet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C8: Strictly at most 1 in-flight task & 1 pre-staged job per target; sibling target runs independently."""
    engine, session_factory = await _make_db(tmp_path)
    data_root = tmp_path / "data"
    monkeypatch.setattr(executor_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(prestaging_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(prestaging_module, "async_session", session_factory)

    entered_t1 = asyncio.Event()
    release_t1 = asyncio.Event()
    staged_jobs: list[tuple[str, str]] = []

    async def fake_compile(job_proxy):
        cmd = ["python3", "-c", "print('ok')"]
        return cmd, _dummy_invocation(cmd), {"NXF_ANSI_LOG": "false"}

    async def fake_stage_bundle(_conn, bundle, progress=None, check_fence=None):
        staged_jobs.append((bundle.envelope.execution_target_id, bundle.envelope.job_id))
        if bundle.envelope.execution_target_id == "vast:1":
            entered_t1.set()
            await release_t1.wait()

    async def fake_run_remote(_conn, argv, **_kwargs):
        attempt_id = argv[argv.index("--attempt-dir") + 1].rsplit("/", 1)[-1]
        return CommandResult(
            returncode=0,
            stdout=json.dumps({"attempt_id": attempt_id, "state": "prepared", "boot_id": BOOT_ID_1}),
            stderr="",
        )

    monkeypatch.setattr(prestaging_module, "_compile_prestage_invocation", fake_compile)
    monkeypatch.setattr(prestaging_module, "current_source_identity", lambda: (SOURCE_REV, SOURCE_TREE))
    monkeypatch.setattr(
        prestaging_module,
        "prepare_remote_bundle",
        lambda **kw: _make_real_bundle(
            tmp_path, job=kw["job"], target=kw["target"], attempt_id=kw["attempt_id"], command=kw["command"]
        ),
    )
    monkeypatch.setattr(executor_module, "_verify_remote_runner", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(executor_module, "_stage_bundle", fake_stage_bundle)
    monkeypatch.setattr(prestaging_module, "run_remote", fake_run_remote)

    try:
        async with session_factory() as session:
            t1 = _make_target("vast:1", host="203.0.113.10")
            t2 = _make_target("vast:2", host="203.0.113.20")
            r1 = _make_active_job("run-1", target_id="vast:1", lease_id="lease-r1")
            r2 = _make_active_job("run-2", target_id="vast:2", lease_id="lease-r2")
            q1 = _make_queued_job("q-1", target_id="vast:1", output_dir=str(tmp_path / "res" / "q-1"))
            q2 = _make_queued_job("q-2", target_id="vast:1", output_dir=str(tmp_path / "res" / "q-2"))
            q3 = _make_queued_job("q-3", target_id="vast:2", output_dir=str(tmp_path / "res" / "q-3"))
            session.add_all([t1, t2, r1, r2, q1, q2, q3])
            await session.commit()

        async with session_factory() as session:
            t1 = await session.get(ExecutionTarget, "vast:1")
            t2 = await session.get(ExecutionTarget, "vast:2")
            q1 = await session.get(Job, "q-1")
            q2 = await session.get(Job, "q-2")
            q3 = await session.get(Job, "q-3")

            task1 = await prestaging_module.maybe_schedule_remote_prestage(
                session, target=t1, job=q1, session_factory=session_factory
            )
            assert task1 is not None
            await asyncio.wait_for(entered_t1.wait(), timeout=5)

            # Second queued job on SAME target must NOT start concurrently.
            task2 = await prestaging_module.maybe_schedule_remote_prestage(
                session, target=t1, job=q2, session_factory=session_factory
            )
            assert task2 is None

            # Independent busy target vast:2 CAN pre-stage concurrently.
            task3 = await prestaging_module.maybe_schedule_remote_prestage(
                session, target=t2, job=q3, session_factory=session_factory
            )
            assert task3 is not None
            await asyncio.wait_for(task3, timeout=10)

            release_t1.set()
            await asyncio.wait_for(task1, timeout=10)

        assert staged_jobs == [("vast:1", "q-1"), ("vast:2", "q-3")]

        # Now q-1 is persisted as pre-staged on vast:1 -> scheduling q-1 or q-2 MUST NOT launch another task!
        async with session_factory() as session:
            t1 = await session.get(ExecutionTarget, "vast:1")
            q1 = await session.get(Job, "q-1")
            q2 = await session.get(Job, "q-2")
            assert "remote_prestaged_attempt" in q1.provenance
            assert "remote_prestaged_attempt" not in (q2.provenance or {})
            scheduled = await prestaging_module.maybe_schedule_remote_prestaging(
                session,
                [{"target": t1, "job": q1}, {"target": t1, "job": q2}],
                session_factory=session_factory,
                current_source=(SOURCE_REV, SOURCE_TREE),
            )
            assert scheduled == {}
            assert await prestaging_module.maybe_schedule_remote_prestage(
                session, target=t1, job=q2, session_factory=session_factory
            ) is None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_r13_r14_fast_path_handoff_while_predecessor_in_results_available_and_returning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C8 + C9: Pre-staged job launches directly via `run` (0 stage/prepare calls) while predecessor is in results_available/returning."""
    engine, session_factory = await _make_db(tmp_path)
    data_root = tmp_path / "data"
    monkeypatch.setattr(executor_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(prestaging_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(executor_module, "async_session", session_factory)
    monkeypatch.setattr(prestaging_module, "async_session", session_factory)

    prestage_ts = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)
    launch_ts = prestage_ts + timedelta(minutes=5)
    clock = {"now": prestage_ts}

    stage_calls: list[str] = []
    worker_cmds: list[tuple[str, str]] = []
    admit_calls: list[dict[str, Any]] = []

    def fake_prepare_bundle(**kw):
        return _make_real_bundle(
            tmp_path,
            job=kw["job"],
            target=kw["target"],
            attempt_id=kw["attempt_id"],
            command=kw["command"],
            created_at=clock["now"],
        )

    async def fake_compile(job_proxy):
        cmd = ["python3", "-c", "print('ok')"]
        return cmd, _dummy_invocation(cmd), {"NXF_ANSI_LOG": "false"}

    async def fake_stage_bundle(_conn, bundle, progress=None, check_fence=None):
        stage_calls.append(bundle.attempt_id)

    async def fake_run_remote(_conn, argv, **_kwargs):
        # Extract command verb (prepare/run) and attempt dir from _worker_argv
        idx = argv.index("--attempt-dir")
        cmd_verb = argv[idx - 1]
        attempt_dir = argv[idx + 1]
        attempt_id = attempt_dir.rsplit("/", 1)[-1]
        worker_cmds.append((cmd_verb, attempt_dir))
        if cmd_verb == "prepare":
            status = RemoteAttemptStatus(
                attempt_id=attempt_id,
                job_id="job-b",
                state="prepared",
                boot_id=BOOT_ID_1,
                quiescent=False,
            )
        else:
            status = RemoteAttemptStatus(
                attempt_id=attempt_id,
                job_id="job-b",
                state="running",
                boot_id=BOOT_ID_1,
                quiescent=False,
                started_at=launch_ts,
                generation=0,
                native_output_directory=f"{attempt_dir}/results",
            )
        return CommandResult(returncode=0, stdout=status.model_dump_json(), stderr="")

    async def fake_admit(target, **kw):
        admit_calls.append(dict(kw))
        return _make_admission(str(target.id), kw["gpu_ids"], required_cpus=kw["required_cpus"], required_memory_bytes=kw["required_memory_bytes"], required_scratch_bytes=kw["required_scratch_bytes"], minimum_gpu_memory_mb=kw.get("minimum_gpu_memory_mb", 0))

    monkeypatch.setattr(prestaging_module, "_compile_prestage_invocation", fake_compile)
    monkeypatch.setattr(prestaging_module, "current_source_identity", lambda: (SOURCE_REV, SOURCE_TREE))
    monkeypatch.setattr(prestaging_module, "prepare_remote_bundle", fake_prepare_bundle)
    monkeypatch.setattr(executor_module, "prepare_remote_bundle", fake_prepare_bundle)
    monkeypatch.setattr(executor_module, "_verify_remote_runner", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(executor_module, "_stage_bundle", fake_stage_bundle)
    monkeypatch.setattr(prestaging_module, "run_remote", fake_run_remote)
    monkeypatch.setattr(executor_module, "run_remote", fake_run_remote)
    monkeypatch.setattr(targets_module, "admit_target_resources", fake_admit)

    try:
        out_a = str(tmp_path / "results" / "job-a")
        out_b = str(tmp_path / "results" / "job-b")
        async with session_factory() as session:
            target = _make_target("vast:1")
            job_a = _make_active_job("job-a", target_id="vast:1", output_dir=out_a, now=datetime.utcnow() - timedelta(minutes=5))
            job_b = _make_queued_job("job-b", target_id="vast:1", output_dir=out_b)
            session.add_all([target, job_a, job_b])
            await session.commit()

        # Phase 1: Pre-stage job_b while job_a is running on vast:1.
        prestaged = await prestaging_module.prestage_remote_job(
            session_factory,
            job_id="job-b",
            target_id="vast:1",
            gpu_ids=[0],
            current_source=(SOURCE_REV, SOURCE_TREE),
        )
        assert prestaged is not None
        assert len(stage_calls) == 1
        assert len(worker_cmds) == 1 and worker_cmds[0][0] == "prepare"

        # Reset counters before handoff so we strictly prove 0 stage + 0 prepare calls at launch!
        stage_calls.clear()
        worker_cmds.clear()

        # Phase 2 (R14/C9): job_a completes on worker -> reconcile transitions job_a to
        # results_available and IMMEDIATELY releases GPU 0 + lease before result pull!
        terminal_a = RemoteAttemptStatus(
            attempt_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            job_id="job-a",
            state="succeeded",
            boot_id=BOOT_ID_1,
            quiescent=True,
            exit_code=0,
            started_at=prestage_ts,
            completed_at=launch_ts,
            result_manifest_sha256="9" * 64,
            generation=0,
            native_output_directory="/opt/biomodstack/attempts/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa/results",
        )
        monkeypatch.setattr(executor_module, "remote_status", lambda *_a, **_kw: asyncio.sleep(0, result=terminal_a))

        async with session_factory() as session:
            ja = await session.get(Job, "job-a")
            assert await executor_module.reconcile_remote_job(session, ja) is True

        async with session_factory() as session:
            ja = await session.get(Job, "job-a")
            assert ja.remote_state == "results_available"
            assert ja.assigned_gpu is None
            assert ja.provenance["remote_execution_assignment"]["released_at"] is not None
            # Simulate active result pull in progress (returning) while GPU is free.
            ja.remote_state = "returning"
            await session.commit()

        # Phase 3: Claim job_b onto freed GPU 0 while job_a is STILL in `returning`!
        async with session_factory() as session:
            jb = await session.get(Job, "job-b")
            assert await claims_module.has_target_claims(session, "vast:1") is False
            claimed = await scheduler._claim_remote_job(
                session,
                jb,
                gpu_id=0,
                vram_estimate_mb=12000,
                current_source=(SOURCE_REV, SOURCE_TREE),
                admission_snapshot={
                    "telemetry": {
                        "available": True,
                        "gpus": [{"index": 0, "uuid": "GPU-0", "memory_total_mb": 16384, "memory_used_mb": 0}],
                    }
                },
            )
            assert claimed is not None
            assert jb.queue_status == "preparing"
            assert jb.assigned_gpu == 0

        # Phase 4: Launch job_b at launch_ts (> prestage_ts) -> fast-path prestaged hit!
        clock["now"] = launch_ts
        async with session_factory() as session:
            jb = await session.get(Job, "job-b")
            run_id = await executor_module.launch_remote_job(
                session,
                jb,
                command=["python3", "-c", "print('ok')"],
                native_invocation=_dummy_invocation(),
                environment={"NXF_ANSI_LOG": "false"},
            )

        assert run_id == f"remote:{prestaged['attempt_id']}"
        assert stage_calls == []  # ZERO _stage_bundle calls!
        assert worker_cmds == [("run", prestaged["remote_attempt_dir"])]  # ZERO prepare calls, ONLY run!
        assert len(admit_calls) == 1
        assert admit_calls[0]["required_scratch_bytes"] == 0

        async with session_factory() as session:
            ja = await session.get(Job, "job-a")
            jb = await session.get(Job, "job-b")
            assert ja.remote_state == "returning"
            assert jb.status == "running"
            assert jb.queue_status == "running"
            assert jb.remote_state == "running"
            assert jb.remote_attempt_id == prestaged["attempt_id"]
            assert jb.execution_bundle_sha256 == prestaged["envelope_sha256"]
            receipt = jb.provenance["remote_execution_receipt"]
            assert receipt["prestaged_hit"] is True
            assert receipt["execution_envelope_sha256"] == prestaged["envelope_sha256"]

        # Archived controller envelope MUST match exact pre-staged envelope_sha256!
        archived = data_root / "remote-execution" / "envelopes" / f"{prestaged['attempt_id']}.json"
        assert archived.is_file()
        assert hashlib.sha256(archived.read_bytes()).hexdigest() == prestaged["envelope_sha256"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "drift_kind",
    [
        "gpu_ids_changed",
        "source_revision_changed",
        "input_bytes_changed",
        "target_identity_changed",
        "target_reassigned",
        "boot_id_changed",
        "command_params_changed",
    ],
)
async def test_r13_drift_invalidation_falls_back_cleanly_to_fresh_attempt(
    drift_kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C8: Any drift in GPU IDs, source, input bytes, target identity, target ID, or boot_id invalidates pre-staging cleanly."""
    engine, session_factory = await _make_db(tmp_path, name=f"drift_{drift_kind}.db")
    data_root = tmp_path / "data"
    monkeypatch.setattr(executor_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(prestaging_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(executor_module, "async_session", session_factory)
    monkeypatch.setattr(prestaging_module, "async_session", session_factory)

    state = {
        "input_bytes": b">seq1\nMKTAYIAK\n",
        "source_rev": SOURCE_REV,
        "source_tree": SOURCE_TREE,
    }
    stage_calls: list[str] = []
    worker_cmds: list[tuple[str, str]] = []

    def fake_prepare_bundle(**kw):
        return _make_real_bundle(
            tmp_path,
            job=kw["job"],
            target=kw["target"],
            attempt_id=kw["attempt_id"],
            command=kw["command"],
            input_bytes=state["input_bytes"],
            source_rev=state["source_rev"],
            source_tree=state["source_tree"],
        )

    async def fake_compile(job_proxy):
        cmd = ["python3", "-c", "print('ok')"]
        return cmd, _dummy_invocation(cmd), {"NXF_ANSI_LOG": "false"}

    async def fake_stage_bundle(_conn, bundle, progress=None, check_fence=None):
        stage_calls.append(bundle.attempt_id)

    async def fake_run_remote(_conn, argv, **_kwargs):
        idx = argv.index("--attempt-dir")
        cmd_verb = argv[idx - 1]
        attempt_dir = argv[idx + 1]
        attempt_id = attempt_dir.rsplit("/", 1)[-1]
        worker_cmds.append((cmd_verb, attempt_id))
        now_utc = datetime.now(timezone.utc)
        if cmd_verb == "prepare":
            st = RemoteAttemptStatus(
                attempt_id=attempt_id, job_id="job-drift", state="prepared", boot_id=BOOT_ID_1, quiescent=False
            )
        else:
            st = RemoteAttemptStatus(
                attempt_id=attempt_id,
                job_id="job-drift",
                state="running",
                boot_id=BOOT_ID_2 if drift_kind == "boot_id_changed" else BOOT_ID_1,
                quiescent=False,
                started_at=now_utc,
                generation=0,
                native_output_directory=f"{attempt_dir}/results",
            )
        return CommandResult(returncode=0, stdout=st.model_dump_json(), stderr="")

    async def fake_admit(target, **kw):
        return _make_admission(str(target.id), kw["gpu_ids"], required_cpus=kw["required_cpus"], required_memory_bytes=kw["required_memory_bytes"], required_scratch_bytes=kw["required_scratch_bytes"], minimum_gpu_memory_mb=kw.get("minimum_gpu_memory_mb", 0))

    monkeypatch.setattr(prestaging_module, "_compile_prestage_invocation", fake_compile)
    monkeypatch.setattr(prestaging_module, "current_source_identity", lambda: (SOURCE_REV, SOURCE_TREE))
    monkeypatch.setattr(prestaging_module, "prepare_remote_bundle", fake_prepare_bundle)
    monkeypatch.setattr(executor_module, "prepare_remote_bundle", fake_prepare_bundle)
    monkeypatch.setattr(executor_module, "_verify_remote_runner", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(executor_module, "_stage_bundle", fake_stage_bundle)
    monkeypatch.setattr(prestaging_module, "run_remote", fake_run_remote)
    monkeypatch.setattr(executor_module, "run_remote", fake_run_remote)
    monkeypatch.setattr(targets_module, "admit_target_resources", fake_admit)

    try:
        out_dir = str(tmp_path / "results" / "job-drift")
        async with session_factory() as session:
            t1 = _make_target("vast:1", gpu_count=2)
            t2 = _make_target("vast:2", host="203.0.113.20", gpu_count=2)
            active = _make_active_job("job-active", target_id="vast:1")
            j = _make_queued_job("job-drift", target_id="vast:1", output_dir=out_dir)
            session.add_all([t1, t2, active, j])
            await session.commit()

        prestaged = await prestaging_module.prestage_remote_job(
            session_factory,
            job_id="job-drift",
            target_id="vast:1",
            gpu_ids=[0],
            current_source=(SOURCE_REV, SOURCE_TREE),
        )
        assert prestaged is not None
        prestaged_attempt_id = prestaged["attempt_id"]
        stage_calls.clear()
        worker_cmds.clear()

        # Apply the requested drift mutation and prepare the claim for launch.
        now = datetime.utcnow()
        launch_target_id = "vast:1"
        launch_gpu_id = 0
        launch_boot_id = BOOT_ID_1
        new_rev = SOURCE_REV
        new_tree = SOURCE_TREE

        if drift_kind == "gpu_ids_changed":
            launch_gpu_id = 1
        elif drift_kind == "source_revision_changed":
            new_rev = "9" * 40
            new_tree = "8" * 40
            state["source_rev"] = new_rev
            state["source_tree"] = new_tree
        elif drift_kind == "input_bytes_changed":
            state["input_bytes"] = b">seq1\nDIFFERENTSEQUENCE\n"
        elif drift_kind == "target_identity_changed":
            async with session_factory() as session:
                t1 = await session.get(ExecutionTarget, "vast:1")
                t1.host_key_sha256 = "d" * 64
                await session.commit()
        elif drift_kind == "target_reassigned":
            launch_target_id = "vast:2"
        elif drift_kind == "boot_id_changed":
            launch_boot_id = BOOT_ID_2
            async with session_factory() as session:
                t1 = await session.get(ExecutionTarget, "vast:1")
                t1.provider_metadata = {**dict(t1.provider_metadata or {}), "managed_boot_id": BOOT_ID_2}
                await session.commit()

        async with session_factory() as session:
            j = await session.get(Job, "job-drift")
            j.queue_status = "preparing"
            j.remote_state = "preparing"
            j.execution_target_id = launch_target_id
            j.assigned_gpu = launch_gpu_id
            j.assigned_gpus = [launch_gpu_id]
            j.execution_source_revision = new_rev
            j.execution_source_tree = new_tree
            j.provenance = {
                **dict(j.provenance or {}),
                "remote_execution_assignment": {
                    "policy": "vram_packing",
                    "lease_id": "lease-drift",
                    "execution_target_id": launch_target_id,
                    "root_job_id": "job-drift",
                    "gpu_id": launch_gpu_id,
                    "gpu_indices": [launch_gpu_id],
                    "claimed_at": now.isoformat() + "Z",
                    "released_at": None,
                    "boot_id": launch_boot_id,
                },
            }
            await session.commit()

        launch_cmd = (
            ["python3", "-c", "print('changed-params')"]
            if drift_kind == "command_params_changed"
            else ["python3", "-c", "print('ok')"]
        )
        async with session_factory() as session:
            j = await session.get(Job, "job-drift")
            run_id = await executor_module.launch_remote_job(
                session,
                j,
                command=launch_cmd,
                native_invocation=_dummy_invocation(launch_cmd),
                environment={"NXF_ANSI_LOG": "false"},
            )

        fresh_attempt_id = run_id.removeprefix("remote:")
        assert fresh_attempt_id != prestaged_attempt_id
        assert stage_calls == [fresh_attempt_id]
        assert worker_cmds == [("prepare", fresh_attempt_id), ("run", fresh_attempt_id)]

        async with session_factory() as session:
            j = await session.get(Job, "job-drift")
            assert j.status == "running"
            assert j.remote_attempt_id == fresh_attempt_id
            assert "remote_prestaged_attempt" not in (j.provenance or {})
            assert j.provenance["remote_execution_receipt"].get("prestaged_hit") is not True
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure_point",
    ["compile_error", "runner_verify_error", "stage_bundle_error", "prepare_error"],
)
async def test_r13_error_isolation_never_mutates_or_fails_queued_job(
    failure_point: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C8: Pre-staging failures are logged and isolated; queued job remains completely intact."""
    engine, session_factory = await _make_db(tmp_path, name=f"err_{failure_point}.db")
    data_root = tmp_path / "data"
    monkeypatch.setattr(executor_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(prestaging_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(prestaging_module, "async_session", session_factory)

    pruned_dirs: list[str] = []

    async def fake_compile(job_proxy):
        if failure_point == "compile_error":
            raise RuntimeError("transient compile error")
        cmd = ["python3", "-c", "print('ok')"]
        return cmd, _dummy_invocation(cmd), {"NXF_ANSI_LOG": "false"}

    async def fake_verify_runner(_conn, _target):
        if failure_point == "runner_verify_error":
            raise RemoteTransportError("ssh hiccup")

    async def fake_stage_bundle(_conn, bundle, progress=None, check_fence=None):
        if failure_point == "stage_bundle_error":
            raise RemoteTransportError("rsync broken pipe")

    async def fake_run_remote(_conn, argv, **_kwargs):
        if argv[0] == "rm":
            pruned_dirs.append(argv[-1])
            return CommandResult(returncode=0, stdout="", stderr="")
        if failure_point == "prepare_error":
            raise RemoteTransportError("remote prepare failed")
        return CommandResult(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(prestaging_module, "_compile_prestage_invocation", fake_compile)
    monkeypatch.setattr(prestaging_module, "current_source_identity", lambda: (SOURCE_REV, SOURCE_TREE))
    monkeypatch.setattr(
        prestaging_module,
        "prepare_remote_bundle",
        lambda **kw: _make_real_bundle(
            tmp_path, job=kw["job"], target=kw["target"], attempt_id=kw["attempt_id"], command=kw["command"]
        ),
    )
    monkeypatch.setattr(executor_module, "_verify_remote_runner", fake_verify_runner)
    monkeypatch.setattr(executor_module, "_stage_bundle", fake_stage_bundle)
    monkeypatch.setattr(prestaging_module, "run_remote", fake_run_remote)

    try:
        out_dir = str(tmp_path / "results" / "job-err")
        async with session_factory() as session:
            t = _make_target("vast:1")
            active = _make_active_job("job-active", target_id="vast:1")
            j = _make_queued_job("job-err", target_id="vast:1", output_dir=out_dir)
            session.add_all([t, active, j])
            await session.commit()

        result = await prestaging_module.prestage_remote_job(
            session_factory,
            job_id="job-err",
            target_id="vast:1",
            gpu_ids=[0],
            current_source=(SOURCE_REV, SOURCE_TREE),
        )
        assert result is None

        async with session_factory() as session:
            j = await session.get(Job, "job-err")
            assert j.status == "queued"
            assert j.queue_status == "queued"
            assert j.assigned_gpu is None
            assert j.assigned_gpus is None
            assert j.remote_state == "waiting_remote_capacity"
            assert j.error_message is None
            assert "remote_prestaged_attempt" not in (j.provenance or {})

        if failure_point == "prepare_error":
            assert len(pruned_dirs) == 1
            assert pruned_dirs[0].startswith("/opt/biomodstack/attempts/")

        # Local staging directory must be completely cleaned up.
        staging_root = data_root / "remote-execution" / "staging"
        assert not staging_root.exists() or list(staging_root.iterdir()) == []
        assert prestaging_module.active_prestage_tasks() == {}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_r13_cancellation_mid_prestage_aborts_and_cancelled_job_unblocks_next_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C8: Cancelling mid-prestage aborts without writing receipt; cancelling a pre-staged job frees the slot for the next job."""
    engine, session_factory = await _make_db(tmp_path)
    data_root = tmp_path / "data"
    monkeypatch.setattr(executor_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(prestaging_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(prestaging_module, "async_session", session_factory)

    entered_stage = asyncio.Event()
    release_stage = asyncio.Event()
    pruned_dirs: list[str] = []

    async def fake_compile(job_proxy):
        cmd = ["python3", "-c", "print('ok')"]
        return cmd, _dummy_invocation(cmd), {"NXF_ANSI_LOG": "false"}

    async def fake_stage_bundle(_conn, bundle, progress=None, check_fence=None):
        if bundle.envelope.job_id == "job-cancel-mid":
            entered_stage.set()
            await release_stage.wait()
        if check_fence is not None:
            await check_fence()

    async def fake_run_remote(_conn, argv, **_kwargs):
        if argv[0] == "rm":
            pruned_dirs.append(argv[-1])
            return CommandResult(returncode=0, stdout="", stderr="")
        attempt_id = argv[argv.index("--attempt-dir") + 1].rsplit("/", 1)[-1]
        return CommandResult(
            returncode=0,
            stdout=json.dumps({"attempt_id": attempt_id, "state": "prepared", "boot_id": BOOT_ID_1}),
            stderr="",
        )

    monkeypatch.setattr(prestaging_module, "_compile_prestage_invocation", fake_compile)
    monkeypatch.setattr(prestaging_module, "current_source_identity", lambda: (SOURCE_REV, SOURCE_TREE))
    monkeypatch.setattr(
        prestaging_module,
        "prepare_remote_bundle",
        lambda **kw: _make_real_bundle(
            tmp_path, job=kw["job"], target=kw["target"], attempt_id=kw["attempt_id"], command=kw["command"]
        ),
    )
    monkeypatch.setattr(executor_module, "_verify_remote_runner", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(executor_module, "_stage_bundle", fake_stage_bundle)
    monkeypatch.setattr(prestaging_module, "run_remote", fake_run_remote)

    try:
        async with session_factory() as session:
            t = _make_target("vast:1")
            active = _make_active_job("job-active", target_id="vast:1")
            j_mid = _make_queued_job("job-cancel-mid", target_id="vast:1", output_dir=str(tmp_path / "r" / "mid"))
            j_after = _make_queued_job("job-cancel-after", target_id="vast:1", output_dir=str(tmp_path / "r" / "after"))
            j_next = _make_queued_job("job-next", target_id="vast:1", output_dir=str(tmp_path / "r" / "next"))
            session.add_all([t, active, j_mid, j_after, j_next])
            await session.commit()

        # Part A: Cancel job-cancel-mid while staging is paused.
        task = asyncio.create_task(
            prestaging_module.prestage_remote_job(
                session_factory,
                job_id="job-cancel-mid",
                target_id="vast:1",
                gpu_ids=[0],
                current_source=(SOURCE_REV, SOURCE_TREE),
            )
        )
        await asyncio.wait_for(entered_stage.wait(), timeout=5)
        async with session_factory() as session:
            j = await session.get(Job, "job-cancel-mid")
            j.status = "cancelled"
            j.queue_status = "cancelled"
            await session.commit()
        release_stage.set()
        assert await asyncio.wait_for(task, timeout=10) is None

        async with session_factory() as session:
            j = await session.get(Job, "job-cancel-mid")
            assert j.status == "cancelled"
            assert "remote_prestaged_attempt" not in (j.provenance or {})

        # Part B: Pre-stage job-cancel-after, then cancel it -> slot frees up for job-next!
        rec_after = await prestaging_module.prestage_remote_job(
            session_factory,
            job_id="job-cancel-after",
            target_id="vast:1",
            gpu_ids=[0],
            current_source=(SOURCE_REV, SOURCE_TREE),
        )
        assert rec_after is not None
        async with session_factory() as session:
            j = await session.get(Job, "job-cancel-after")
            j.status = "cancelled"
            j.queue_status = "cancelled"
            await session.commit()

        async with session_factory() as session:
            t = await session.get(ExecutionTarget, "vast:1")
            jn = await session.get(Job, "job-next")
            task_next = await prestaging_module.maybe_schedule_remote_prestage(
                session,
                target=t,
                job=jn,
                session_factory=session_factory,
                current_source=(SOURCE_REV, SOURCE_TREE),
            )
            assert task_next is not None
        rec_next = await asyncio.wait_for(task_next, timeout=10)
        assert rec_next is not None

        async with session_factory() as session:
            ja = await session.get(Job, "job-cancel-after")
            jn = await session.get(Job, "job-next")
            # Stale cancelled receipt was cleaned up automatically.
            assert "remote_prestaged_attempt" not in (ja.provenance or {})
            assert jn.provenance["remote_prestaged_attempt"]["attempt_id"] == rec_next["attempt_id"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_value,expected",
    [
        (None, True),
        ("", True),
        ("1", True),
        ("true", True),
        ("yes", True),
        ("0", False),
        ("false", False),
        ("FALSE", False),
        ("off", False),
        ("no", False),
    ],
)
async def test_r13_kill_switch_controls_prestaging(
    raw_value: str | None,
    expected: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C8: BMS_REMOTE_PRESTAGE_ENABLED defaults ON and cleanly disables pre-staging when off."""
    if raw_value is None:
        monkeypatch.delenv("BMS_REMOTE_PRESTAGE_ENABLED", raising=False)
    else:
        monkeypatch.setenv("BMS_REMOTE_PRESTAGE_ENABLED", raw_value)
    assert prestaging_module.is_remote_prestage_enabled() is expected

    if not expected:
        engine, session_factory = await _make_db(tmp_path, name=f"ks_{raw_value}.db")
        try:
            async with session_factory() as session:
                t = _make_target("vast:1")
                active = _make_active_job("run-1", target_id="vast:1")
                q = _make_queued_job("q-1", target_id="vast:1", output_dir=str(tmp_path / "r" / "q1"))
                session.add_all([t, active, q])
                await session.commit()

            async with session_factory() as session:
                t = await session.get(ExecutionTarget, "vast:1")
                q = await session.get(Job, "q-1")
                assert (
                    await prestaging_module.maybe_schedule_remote_prestage(
                        session, target=t, job=q, session_factory=session_factory
                    )
                    is None
                )
            assert (
                await prestaging_module.prestage_remote_job(
                    session_factory, job_id="q-1", target_id="vast:1", gpu_ids=[0]
                )
                is None
            )
            assert prestaging_module.active_prestage_tasks() == {}
        finally:
            await engine.dispose()


@pytest.mark.asyncio
async def test_r13_orchestrator_cycle_schedules_background_prestaging_for_waiting_remote_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C8: GPUOrchestrator._process_cycle launches job-1 and triggers background pre-staging for job-2 (not job-3)."""
    engine, session_factory = await _make_db(tmp_path)
    data_root = tmp_path / "data"
    monkeypatch.setattr(executor_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(prestaging_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(prestaging_module, "async_session", session_factory)

    async def fake_telemetry(_target):
        return {
            "available": True,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "cpu": {"allocated_cores": 8},
            "ram": {"limit_bytes": 64 * 1024**3, "used_bytes": 1 * 1024**3},
            "disk": {"path": "/opt/biomodstack", "free_bytes": 200 * 1024**3},
            "gpus": [{"index": 0, "uuid": "GPU-0", "memory_total_mb": 16384, "memory_used_mb": 0}],
            "gpu_processes": [],
        }

    async def fake_compile(job_proxy):
        cmd = ["python3", "-c", "print('ok')"]
        return cmd, _dummy_invocation(cmd), {"NXF_ANSI_LOG": "false"}

    async def fake_stage_bundle(_conn, bundle, progress=None, check_fence=None):
        if check_fence is not None:
            await check_fence()

    async def fake_run_remote(_conn, argv, **_kwargs):
        attempt_id = argv[argv.index("--attempt-dir") + 1].rsplit("/", 1)[-1]
        return CommandResult(
            returncode=0,
            stdout=json.dumps({"attempt_id": attempt_id, "state": "prepared", "boot_id": BOOT_ID_1}),
            stderr="",
        )

    monkeypatch.setattr(targets_module, "remote_target_telemetry", fake_telemetry)
    monkeypatch.setattr(
        scheduler,
        "read_scheduler_config",
        lambda: {
            "global": {"enabled": True, "target_vram_fill": 0.9, "vram_safety_margin_mb": 0},
            "overrides": {},
        },
    )
    monkeypatch.setattr(prestaging_module, "_compile_prestage_invocation", fake_compile)
    monkeypatch.setattr(prestaging_module, "current_source_identity", lambda: (SOURCE_REV, SOURCE_TREE))
    monkeypatch.setattr("services.remote_execution.bundle.current_source_identity", lambda *a, **kw: (SOURCE_REV, SOURCE_TREE))
    monkeypatch.setattr(
        prestaging_module,
        "prepare_remote_bundle",
        lambda **kw: _make_real_bundle(
            tmp_path, job=kw["job"], target=kw["target"], attempt_id=kw["attempt_id"], command=kw["command"]
        ),
    )
    monkeypatch.setattr(executor_module, "_verify_remote_runner", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(executor_module, "_stage_bundle", fake_stage_bundle)
    monkeypatch.setattr(prestaging_module, "run_remote", fake_run_remote)

    try:
        async with session_factory() as session:
            t = _make_target("vast:1", gpu_count=1, gpu_vram_mb=16384)
            j1 = _make_queued_job("job-1", target_id="vast:1", output_dir=str(tmp_path / "r" / "j1"), vram_mb=12000, remote_state=None, priority=10)
            j2 = _make_queued_job("job-2", target_id="vast:1", output_dir=str(tmp_path / "r" / "j2"), vram_mb=12000, remote_state=None, priority=5)
            j3 = _make_queued_job("job-3", target_id="vast:1", output_dir=str(tmp_path / "r" / "j3"), vram_mb=12000, remote_state=None, priority=1)
            session.add_all([t, j1, j2, j3])
            await session.commit()

        launched: list[str] = []

        async def fake_launch(**kwargs):
            launched.append(kwargs["job_id"])

        orch = scheduler.GPUOrchestrator(session_factory, lambda: [], fake_launch)
        await orch._process_cycle()

        assert launched == ["job-1"]

        # Wait for the background pre-staging task scheduled by _process_cycle().
        active = prestaging_module.active_prestage_tasks()
        if "vast:1" in active:
            sched_job_id, sched_task = active["vast:1"]
            assert sched_job_id == "job-2"
            await asyncio.wait_for(sched_task, timeout=10)

        async with session_factory() as session:
            j1 = await session.get(Job, "job-1")
            j2 = await session.get(Job, "job-2")
            j3 = await session.get(Job, "job-3")
            t = await session.get(ExecutionTarget, "vast:1")

            assert j1.queue_status == "preparing"
            assert claims_module.job_has_claim(t, j1) is True

            assert j2.status == "queued"
            assert j2.queue_status == "queued"
            assert j2.assigned_gpu is None
            assert j2.remote_state == "waiting_remote_capacity"
            assert claims_module.job_has_claim(t, j2) is False
            assert j2.provenance["remote_prestaged_attempt"]["execution_target_id"] == "vast:1"

            # Strictly max 1 pre-staged job per target: job-3 must NOT be pre-staged.
            assert j3.status == "queued"
            assert "remote_prestaged_attempt" not in (j3.provenance or {})
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_r13_real_worker_end_to_end_prestaged_prepare_then_launch_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C8 end-to-end: Real bms_remote_worker.py `prepare` during pre-staging then `run` on fast-path launch with exact manifest envelope SHA-256."""
    engine, session_factory = await _make_db(tmp_path)
    data_root = tmp_path / "data"
    remote_root = tmp_path / "remote_root"
    remote_root.mkdir(parents=True)
    worker_script = Path(__file__).resolve().parents[1] / "tools" / "bms_remote_worker.py"
    assert worker_script.is_file()

    monkeypatch.setattr(executor_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(prestaging_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(executor_module, "async_session", session_factory)
    monkeypatch.setattr(prestaging_module, "async_session", session_factory)

    prestage_ts = datetime(2026, 12, 9, 14, 0, 0, tzinfo=timezone.utc)
    launch_ts = prestage_ts + timedelta(minutes=2)
    clock = {"now": prestage_ts}

    stage_calls: list[str] = []
    worker_verbs: list[str] = []

    def build_real_worker_bundle(**kw):
        attempt_id = kw["attempt_id"]
        job = kw["job"]
        target = kw["target"]
        staging_root = data_root / "remote-execution" / "staging" / attempt_id
        staging_root.mkdir(parents=True, exist_ok=False)
        local_attempt = staging_root / "attempt"
        local_attempt.mkdir()
        source_dir = staging_root / "source"
        source_dir.mkdir()
        input_file = staging_root / "payload.txt"
        input_bytes = b"hello-prestaged-science\n"
        input_file.write_bytes(input_bytes)

        # Reuse deterministic cached source archive bytes (matching bundle._staged_source_archive).
        cached_archive = data_root / "source-cache.tar.gz"
        if not cached_archive.is_file():
            cached_archive.parent.mkdir(parents=True, exist_ok=True)
            dummy_src = staging_root / "README.txt"
            dummy_src.write_text("source\n", encoding="utf-8")
            with tarfile.open(cached_archive, "w:gz") as tf:
                tf.add(dummy_src, arcname="README.txt")
        archive_path = source_dir / ".bms-source.tar.gz"
        shutil.copy2(cached_archive, archive_path)
        archive_bytes = archive_path.read_bytes()
        archive_sha = hashlib.sha256(archive_bytes).hexdigest()
        input_sha = hashlib.sha256(input_bytes).hexdigest()

        r_root = str(target.remote_root).rstrip("/")
        r_attempt = f"{r_root}/attempts/{attempt_id}"
        r_source = f"{r_attempt}/materialized/source"
        r_runtime = f"{r_attempt}/materialized/runtime"
        r_results = f"{r_attempt}/results"

        local_out = Path(str(job.output_dir))
        local_out.mkdir(parents=True, exist_ok=True)
        assignment = (job.provenance or {}).get("remote_execution_assignment") or {}
        gpu_ids = assignment.get("gpu_indices", [0])
        resources = {
            "schema": "bms.target-resources.v1",
            "required": {"cpus": 1, "memory_bytes": 1024**3, "scratch_bytes": len(input_bytes)},
            "gpu_ids": list(gpu_ids),
            "minimum_gpu_memory_mb": 0,
            "admission_required": True,
        }
        cmd = [
            sys.executable,
            "-c",
            "import os, pathlib; pathlib.Path(os.environ['BMS_REMOTE_OUTPUT_ROOT'], 'out.txt').write_text('done\\n')",
        ]
        records = [
            RemoteFileRecord(
                relative_path="source/.bms-source.tar.gz",
                sha256=archive_sha,
                size_bytes=len(archive_bytes),
                mode=archive_path.stat().st_mode & 0o777,
                role="source",
            ),
            RemoteFileRecord(
                relative_path="inputs/payload.txt",
                sha256=input_sha,
                size_bytes=len(input_bytes),
                mode=input_file.stat().st_mode & 0o777,
                role="input",
            ),
        ]
        envelope = RemoteExecutionEnvelope(
            job_id=str(job.id),
            root_job_id=str(job.id),
            parent_job_id=None,
            attempt_id=attempt_id,
            execution_target_id=str(target.id),
            source_revision=SOURCE_REV,
            source_tree=SOURCE_TREE,
            source_archive_sha256=archive_sha,
            command=cmd,
            working_directory=r_source,
            environment={
                "BMS_TARGET_RESOURCES": json.dumps(resources, sort_keys=True),
                "CUDA_VISIBLE_DEVICES": ",".join(str(g) for g in gpu_ids),
                "BMS_REMOTE_ATTEMPT_ID": attempt_id,
                "BMS_REMOTE_JOB_ID": str(job.id),
                "BMS_REMOTE_OUTPUT_ROOT": r_results,
                "NXF_ANSI_LOG": "false",
            },
            output_directory=r_results,
            expected_result_contract={"required_globs": []},
            path_map={str(local_out): r_results},
            files=records,
            created_at=clock["now"],
        )
        payload = _canonical_bytes(envelope.model_dump(mode="json", by_alias=True))
        env_sha = hashlib.sha256(payload).hexdigest()
        (local_attempt / "execution-envelope.json").write_bytes(payload)
        return PreparedRemoteBundle(
            attempt_id=attempt_id,
            local_attempt_dir=local_attempt,
            remote_attempt_dir=r_attempt,
            remote_source_dir=r_source,
            remote_runtime_dir=r_runtime,
            remote_output_alias=r_results,
            local_output_dir=local_out,
            envelope=envelope,
            envelope_sha256=env_sha,
            runtime_identity_sha256="e" * 64,
            source_transfer=TransferPlan(source_dir, r_source),
            runtime_transfers=(),
            input_transfers=(TransferPlan(input_file, f"{r_attempt}/bundle/inputs/payload.txt"),),
        )

    async def local_stage_bundle(_conn, bundle, progress=None, check_fence=None):
        stage_calls.append(bundle.attempt_id)
        r_attempt = Path(bundle.remote_attempt_dir)
        r_source = Path(bundle.remote_source_dir)
        r_runtime = Path(bundle.remote_runtime_dir)
        (r_attempt / "bundle" / "inputs").mkdir(parents=True, exist_ok=True)
        (r_attempt / "results").mkdir(parents=True, exist_ok=True)
        r_source.mkdir(parents=True, exist_ok=True)
        r_runtime.mkdir(parents=True, exist_ok=True)
        shutil.copy2(
            bundle.local_attempt_dir / "execution-envelope.json",
            r_attempt / "execution-envelope.json",
        )
        shutil.copy2(
            bundle.source_transfer.source / ".bms-source.tar.gz",
            r_source / ".bms-source.tar.gz",
        )
        repo_root = Path(__file__).resolve().parents[3]
        diag_dest = r_source / "scripts" / "lib" / "native_diagnostics.py"
        diag_dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(repo_root / "scripts" / "lib" / "native_diagnostics.py", diag_dest)
        for tr in bundle.input_transfers:
            dest = Path(tr.remote_destination)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(tr.source, dest)
        (r_attempt / "bundle" / "source").symlink_to(r_source)
        (r_attempt / "bundle" / "runtime").symlink_to(r_runtime)

    async def run_real_worker(_conn, argv, **_kwargs):
        idx = argv.index("--attempt-dir")
        verb = argv[idx - 1]
        attempt_dir = argv[idx + 1]
        worker_verbs.append(verb)
        proc = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-B", str(worker_script), verb, "--attempt-dir", attempt_dir],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        return CommandResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)

    async def fake_compile(job_proxy):
        cmd = ["python3", "-c", "print('ok')"]
        return cmd, _dummy_invocation(cmd), {"NXF_ANSI_LOG": "false"}

    async def fake_admit(target, **kw):
        return _make_admission(str(target.id), kw["gpu_ids"], required_cpus=kw["required_cpus"], required_memory_bytes=kw["required_memory_bytes"], required_scratch_bytes=kw["required_scratch_bytes"], minimum_gpu_memory_mb=kw.get("minimum_gpu_memory_mb", 0))

    monkeypatch.setattr(prestaging_module, "_compile_prestage_invocation", fake_compile)
    monkeypatch.setattr(prestaging_module, "current_source_identity", lambda: (SOURCE_REV, SOURCE_TREE))
    monkeypatch.setattr(prestaging_module, "prepare_remote_bundle", build_real_worker_bundle)
    monkeypatch.setattr(executor_module, "prepare_remote_bundle", build_real_worker_bundle)
    monkeypatch.setattr(executor_module, "_verify_remote_runner", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(executor_module, "_stage_bundle", local_stage_bundle)
    monkeypatch.setattr(prestaging_module, "run_remote", run_real_worker)
    monkeypatch.setattr(executor_module, "run_remote", run_real_worker)
    monkeypatch.setattr(targets_module, "admit_target_resources", fake_admit)

    try:
        real_boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        out_dir = str(tmp_path / "results" / "job-e2e")
        async with session_factory() as session:
            t = _make_target("vast:1", remote_root=str(remote_root), boot_id=real_boot)
            active = _make_active_job("job-active", target_id="vast:1")
            j = _make_queued_job("job-e2e", target_id="vast:1", output_dir=out_dir)
            session.add_all([t, active, j])
            await session.commit()

        # 1. Pre-stage onto real remote_root using real bms_remote_worker.py prepare.
        prestaged = await prestaging_module.prestage_remote_job(
            session_factory,
            job_id="job-e2e",
            target_id="vast:1",
            gpu_ids=[0],
            current_source=(SOURCE_REV, SOURCE_TREE),
        )
        assert prestaged is not None
        assert prestaged["boot_id"] == real_boot
        assert stage_calls == [prestaged["attempt_id"]]
        assert worker_verbs == ["prepare"]
        status_on_disk = json.loads((Path(prestaged["remote_attempt_dir"]) / "status.json").read_text())
        assert status_on_disk["state"] == "prepared"
        assert status_on_disk["boot_id"] == real_boot

        stage_calls.clear()
        worker_verbs.clear()

        # 2. Claim job-e2e and launch at a later timestamp -> real bms_remote_worker.py run directly!
        clock["now"] = launch_ts
        async with session_factory() as session:
            j = await session.get(Job, "job-e2e")
            j.queue_status = "preparing"
            j.remote_state = "preparing"
            j.assigned_gpu = 0
            j.assigned_gpus = [0]
            j.provenance = {
                **dict(j.provenance or {}),
                "remote_execution_assignment": {
                    "policy": "vram_packing",
                    "lease_id": "lease-e2e",
                    "execution_target_id": "vast:1",
                    "root_job_id": "job-e2e",
                    "gpu_id": 0,
                    "gpu_indices": [0],
                    "claimed_at": datetime.utcnow().isoformat() + "Z",
                    "released_at": None,
                    "boot_id": real_boot,
                },
            }
            await session.commit()

        async with session_factory() as session:
            j = await session.get(Job, "job-e2e")
            run_id = await executor_module.launch_remote_job(
                session,
                j,
                command=["python3", "-c", "print('ok')"],
                native_invocation=_dummy_invocation(),
                environment={"NXF_ANSI_LOG": "false"},
            )

        assert run_id == f"remote:{prestaged['attempt_id']}"
        assert stage_calls == []
        assert worker_verbs == ["run"]

        # 3. Wait for real supervisor to finish and verify exact manifest envelope SHA-256 parity!
        manifest_path = Path(prestaged["remote_attempt_dir"]) / "results" / "result-manifest.json"
        for _ in range(100):
            if manifest_path.is_file():
                break
            await asyncio.sleep(0.05)
        assert manifest_path.is_file(), "Real worker supervisor did not write result-manifest.json"
        manifest = json.loads(manifest_path.read_text())
        assert manifest["exit_code"] == 0
        assert (Path(prestaged["remote_attempt_dir"]) / "results" / "out.txt").read_text() == "done\n"

        async with session_factory() as session:
            j = await session.get(Job, "job-e2e")
            assert j.execution_bundle_sha256 == prestaged["envelope_sha256"]
            assert manifest["execution_envelope_sha256"] == j.execution_bundle_sha256
            assert j.provenance["remote_execution_receipt"]["prestaged_hit"] is True
            assert j.provenance["remote_execution_receipt"]["execution_envelope_sha256"] == manifest["execution_envelope_sha256"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_r13_orchestrator_pool_jobs_prestage_across_busy_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C8: pool:any_remote jobs waiting on multiple busy targets pre-stage at most 1 queued job per busy target."""
    engine, session_factory = await _make_db(tmp_path, name="pool_prestage.db")
    data_root = tmp_path / "data"
    monkeypatch.setattr(executor_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(prestaging_module, "get_data_root", lambda: data_root)
    monkeypatch.setattr(prestaging_module, "async_session", session_factory)

    async def fake_telemetry(target):
        return {
            "available": True,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "cpu": {"allocated_cores": 8},
            "ram": {"limit_bytes": 64 * 1024**3, "used_bytes": 1 * 1024**3},
            "disk": {"path": target.remote_root, "free_bytes": 200 * 1024**3},
            "gpus": [{"index": 0, "uuid": f"GPU-{target.id}-0", "memory_total_mb": 16384, "memory_used_mb": 0}],
            "gpu_processes": [],
        }

    async def fake_compile(job_proxy):
        cmd = ["python3", "-c", "print('ok')"]
        return cmd, _dummy_invocation(cmd), {"NXF_ANSI_LOG": "false"}

    async def fake_stage_bundle(_conn, bundle, progress=None, check_fence=None):
        if check_fence is not None:
            await check_fence()

    async def fake_run_remote(_conn, argv, **_kwargs):
        attempt_id = argv[argv.index("--attempt-dir") + 1].rsplit("/", 1)[-1]
        return CommandResult(
            returncode=0,
            stdout=json.dumps({"attempt_id": attempt_id, "state": "prepared", "boot_id": BOOT_ID_1}),
            stderr="",
        )

    monkeypatch.setattr(targets_module, "remote_target_telemetry", fake_telemetry)
    monkeypatch.setattr(
        scheduler,
        "read_scheduler_config",
        lambda: {
            "global": {"enabled": True, "target_vram_fill": 0.9, "vram_safety_margin_mb": 0},
            "overrides": {},
        },
    )
    monkeypatch.setattr(prestaging_module, "_compile_prestage_invocation", fake_compile)
    monkeypatch.setattr(prestaging_module, "current_source_identity", lambda: (SOURCE_REV, SOURCE_TREE))
    monkeypatch.setattr("services.remote_execution.bundle.current_source_identity", lambda *a, **kw: (SOURCE_REV, SOURCE_TREE))
    monkeypatch.setattr(
        prestaging_module,
        "prepare_remote_bundle",
        lambda **kw: _make_real_bundle(
            tmp_path, job=kw["job"], target=kw["target"], attempt_id=kw["attempt_id"], command=kw["command"]
        ),
    )
    monkeypatch.setattr(executor_module, "_verify_remote_runner", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(executor_module, "_stage_bundle", fake_stage_bundle)
    monkeypatch.setattr(prestaging_module, "run_remote", fake_run_remote)

    try:
        async with session_factory() as session:
            t1 = _make_target("vast:1", host="203.0.113.10", gpu_count=1, gpu_vram_mb=16384)
            t2 = _make_target("vast:2", host="203.0.113.20", gpu_count=1, gpu_vram_mb=16384)
            r1 = _make_active_job("run-1", target_id="vast:1", lease_id="lease-r1")
            r2 = _make_active_job("run-2", target_id="vast:2", lease_id="lease-r2")
            p1 = _make_queued_job("pool-1", target_id="pool:any_remote", output_dir=str(tmp_path / "r" / "p1"), vram_mb=12000, remote_state=None, priority=10)
            p2 = _make_queued_job("pool-2", target_id="pool:any_remote", output_dir=str(tmp_path / "r" / "p2"), vram_mb=12000, remote_state=None, priority=5)
            p3 = _make_queued_job("pool-3", target_id="pool:any_remote", output_dir=str(tmp_path / "r" / "p3"), vram_mb=12000, remote_state=None, priority=1)
            session.add_all([t1, t2, r1, r2, p1, p2, p3])
            await session.commit()

        launched: list[str] = []

        async def fake_launch(**kwargs):
            launched.append(kwargs["job_id"])

        orch = scheduler.GPUOrchestrator(session_factory, lambda: [], fake_launch)
        await orch._process_cycle()
        assert launched == []

        tasks = [task for _jid, task in prestaging_module.active_prestage_tasks().values()]
        if tasks:
            await asyncio.wait_for(asyncio.gather(*tasks), timeout=10)

        async with session_factory() as session:
            p1 = await session.get(Job, "pool-1")
            p2 = await session.get(Job, "pool-2")
            p3 = await session.get(Job, "pool-3")
            # pool-1 & pool-2 pre-staged onto distinct busy targets vast:1 and vast:2; pool-3 NOT pre-staged!
            assert p1.status == "queued" and p1.execution_target_id == "pool:any_remote" and p1.assigned_gpu is None
            assert p2.status == "queued" and p2.execution_target_id == "pool:any_remote" and p2.assigned_gpu is None
            assert p3.status == "queued" and p3.execution_target_id == "pool:any_remote" and p3.assigned_gpu is None
            t_p1 = p1.provenance["remote_prestaged_attempt"]["execution_target_id"]
            t_p2 = p2.provenance["remote_prestaged_attempt"]["execution_target_id"]
            assert {t_p1, t_p2} == {"vast:1", "vast:2"}
            assert "remote_prestaged_attempt" not in (p3.provenance or {})
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_r13_protenix_hosted_msa_prestage_compiles_complete_plan_and_matches_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 4: Queued Protenix hosted-MSA jobs pre-stage with complete plan and bit-exact launch match."""
    from biomodstack_msa_handoff import digest as msa_digest
    from services import msa_preparation, msa_provider_setup
    from services.nextflow import (
        _apply_protenix_preflight,
        _bind_protenix_msa_transport,
        _resolve_launch_gpu_id,
        compile_job_nextflow_invocation,
    )
    from services.colabfold_cuda_policy import resolve_workflow_colabfold_cuda_flags
    from services.core_protein_scientific_contract import workflow_params
    from services.model_msa_handoff import prepare_launch_msa
    from paths import get_container_dir, get_weights_root

    engine, session_factory = await _make_db(tmp_path, "protenix_prestage.db")
    seq = "ACDEFGHIKLMNPQRSTVWYACDEFGHIKLMNPQRSTVWY"
    a3m_path = tmp_path / "cached-chain-0.a3m"
    a3m_path.write_text(f">query\n{seq}\n>hit1\n{seq}\n", encoding="utf-8")
    a3m_sha = msa_digest(a3m_path.read_bytes())

    # Simulate real MSAClient cache lifecycle: first call is a cold fetch (cache_hit=False),
    # all subsequent calls replay from the warm persistent cache (cache_hit=True, 0 network).
    provider_calls: list[bool] = []
    def fake_prepare_model_msa(*, sequences, params):
        is_warm = len(provider_calls) > 0
        provider_calls.append(is_warm)
        return {
            "provider": "neurosnap_api",
            "request_digest": "d" * 64,
            "provenance": {"service": "https://neurosnap.ai/api", "retrieved_at": "2026-01-01T00:00:00Z"},
            "cache_hit": is_warm,
            "artifacts": [{"chain_index": 0, "role": "unpaired", "path": str(a3m_path), "sha256": a3m_sha}],
        }

    monkeypatch.setattr(msa_preparation, "prepare_model_msa", fake_prepare_model_msa)
    monkeypatch.setattr(msa_provider_setup, "selected_provider", lambda _p: "neurosnap_api")

    out_running = tmp_path / "results" / "job-running"
    out_queued = tmp_path / "results" / "job-protenix-queued"
    out_running.mkdir(parents=True, exist_ok=True)
    out_queued.mkdir(parents=True, exist_ok=True)

    queued_params = {
        "sequence": seq,
        "sequence_name": "protenix_prestage_test",
        "protenix_use_msa": True,
        "msa_provider": "neurosnap_api",
        "protenix_n_sample": 1,
        "remote_result_policy": "manual",
    }

    async with session_factory() as session:
        session.add(_make_target("vast:1"))
        session.add(_make_active_job("job-running", target_id="vast:1", output_dir=str(out_running)))
        session.add(
            Job(
                id="job-protenix-queued",
                name="protenix-queued",
                model_id="protenix",
                mode="predict",
                params=dict(queued_params),
                status="queued",
                queue_status="queued",
                paused=False,
                vram_estimate_mb=12000,
                output_dir=str(out_queued),
                execution_target_id="vast:1",
                provenance={"scientific_contract_revision": 1},
            )
        )
        await session.commit()

    # Exercise REAL _compile_prestage_invocation (NOT monkeypatched!) inside prestage_remote_job.
    staged_bundles: dict[str, PreparedRemoteBundle] = {}

    bundle_counter = 0

    def fake_prepare_bundle(**kw):
        nonlocal bundle_counter
        bundle_counter += 1
        inv = kw["native_invocation"]
        assert inv.execution_plan is not None
        assert inv.execution_plan.complete is True, f"Plan incomplete: {inv.execution_plan.blockers}"
        assert "--protenix_prepared_msa_dir" in kw["command"]
        assert "--protenix_prepared_msa_sha256" in kw["command"]
        msa_manifest_path = Path(out_queued) / "prepared-msa" / "msa-inputs.json"
        assert msa_manifest_path.is_file()
        bundle = _make_real_bundle(
            tmp_path / f"stage-{bundle_counter}",
            job=kw["job"],
            target=kw["target"],
            attempt_id=kw["attempt_id"],
            command=list(kw["command"]),
            input_bytes=msa_manifest_path.read_bytes(),
            source_rev=SOURCE_REV,
            source_tree=SOURCE_TREE,
        )
        staged_bundles[kw["attempt_id"]] = bundle
        return bundle

    async def fake_run_remote(_conn, argv, **_kw):
        if "prepare" in argv:
            return CommandResult(returncode=0, stdout=json.dumps({"boot_id": BOOT_ID_1}), stderr="")
        return CommandResult(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(prestaging_module, "current_source_identity", lambda: (SOURCE_REV, SOURCE_TREE))
    from component_runtime import SourceIdentity
    monkeypatch.setattr("services.remote_execution.bundle.current_source_identity", lambda *a, **kw: (SOURCE_REV, SOURCE_TREE))
    monkeypatch.setattr(SourceIdentity, "from_checkout", classmethod(lambda cls, _root: cls(SOURCE_REV, SOURCE_TREE)))
    monkeypatch.setattr(prestaging_module, "prepare_remote_bundle", fake_prepare_bundle)
    monkeypatch.setattr(executor_module, "_verify_remote_runner", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(executor_module, "_stage_bundle", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(prestaging_module, "run_remote", fake_run_remote)

    receipt = await prestaging_module.prestage_remote_job(
        session_factory,
        job_id="job-protenix-queued",
        target_id="vast:1",
        gpu_ids=[0],
    )
    assert receipt is not None
    # Cold fetch + immediate warm cache re-seal -> 2 calls, manifest records cache_hit: true
    assert provider_calls == [False, True]
    manifest_on_disk = json.loads((out_queued / "prepared-msa" / "msa-inputs.json").read_text(encoding="utf-8"))
    assert manifest_on_disk["provenance"]["cache_hit"] is True

    # Verify queued job state was NEVER mutated by pre-staging
    async with session_factory() as session:
        qjob = await session.get(Job, "job-protenix-queued")
        target = await session.get(ExecutionTarget, "vast:1")
        assert qjob is not None and target is not None
        assert qjob.status == "queued"
        assert qjob.queue_status == "queued"
        assert qjob.assigned_gpu is None
        assert qjob.remote_state is None
        assert qjob.remote_attempt_id is None
        assert (qjob.provenance or {}).get(prestaging_module.PRESTAGED_ATTEMPT_PROVENANCE_KEY) == receipt

        # Now simulate launch-time nextflow compilation for this exact job and verify
        # match_prestaged_bundle achieves a bit-exact fast-path hit!
        launch_params = workflow_params(qjob, {**dict(qjob.params or {}), "gpu_id": 0})
        launch_params, _ = _apply_protenix_preflight(launch_params)
        cf = resolve_workflow_colabfold_cuda_flags(
            "protenix", launch_params, mode="predict",
            container_root=get_container_dir(), weights_root=get_weights_root(), require_installed=True,
        )
        if cf.get("params_updates"):
            launch_params = {**launch_params, **cf["params_updates"]}
        launch_gpu = _resolve_launch_gpu_id(qjob, launch_params, "protenix")
        if launch_gpu is not None:
            launch_params["gpu_id"] = launch_gpu
        prep_inv = compile_job_nextflow_invocation(qjob, launch_params, str(out_queued))
        prep_inv.materialize_inputs(out_queued)
        prepared = prepare_launch_msa(
            "protenix", {**launch_params, **prep_inv.native_parameters},
            out_queued / "prepared-msa", native_invocation=prep_inv,
        )
        launch_params = {
            **launch_params,
            **{k: prepared[k] for k in ("protenix_prepared_msa_dir", "protenix_prepared_msa_sha256") if k in prepared},
        }
        launch_inv = _bind_protenix_msa_transport(prep_inv, launch_params)
        qjob.assigned_gpu = 0
        launch_bundle = fake_prepare_bundle(
            job=qjob,
            target=target,
            command=list(launch_inv.command),
            native_invocation=launch_inv,
            environment={"NXF_ANSI_LOG": "false", "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True"},
            attempt_id=receipt["attempt_id"],
        )
        matched = prestaging_module.match_prestaged_bundle(receipt, launch_bundle)
        assert matched is not None, "Launch-time Protenix bundle did not match pre-staged receipt bit-for-bit"
        assert matched.envelope_sha256 == receipt["envelope_sha256"]

    await engine.dispose()


@pytest.mark.asyncio
async def test_r13_prestage_msa_aborts_cleanly_when_fence_breaks_during_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 4: Cancelling/claiming a queued job while pre-staging waits on PendingMSA aborts cleanly."""
    from biomodstack_msa_api import PendingMSA
    from services import model_msa_handoff

    calls = 0
    fence_checks = 0

    def fake_prepare_launch_msa(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise PendingMSA("waiting", operation={"retry_after_seconds": 0.5})

    async def breaking_fence():
        nonlocal fence_checks
        fence_checks += 1
        if fence_checks >= 2:
            raise prestaging_module._PrestageAborted("job claimed during MSA wait")

    monkeypatch.setattr(model_msa_handoff, "prepare_launch_msa", fake_prepare_launch_msa)

    with pytest.raises(prestaging_module._PrestageAborted, match="job claimed during MSA wait"):
        await prestaging_module._prepare_prestage_msa_on_controller(
            "protenix",
            {"sequence": "ACDEFGHIKLMNPQRSTVWY"},
            tmp_path / "prepared-msa",
            check_fence=breaking_fence,
        )
    assert calls == 1
    assert fence_checks >= 2
