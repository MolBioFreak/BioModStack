"""Core offline stage receipt, checkpoint recovery, review publication, and return/cancel tests."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid

from fastapi import BackgroundTasks
import pytest
import pytest_asyncio
from sqlalchemy import select

from component_runtime import (
    ComponentRuntime,
    GeneratedInput,
    NativeComponent,
    NativeInvocation,
    SelectedExecutionMetadata,
    SelectedExecutionPlan,
    SourceIdentity,
    canonical_bytes as runtime_canonical_bytes,
)
from database import Design, ExecutionTarget, Job
from services import job_control, job_submission, nextflow, stage_review
from services.remote_execution import executor as ex, result_generation as gen, targets, transport
from services.remote_execution.contracts import RemoteAttemptStatus, RemoteResultManifest
from services.remote_stage_receipts import canonical_bytes, validate_remote_stage_receipts, write_remote_stage_receipt
from tools import bms_remote_worker as worker
from _remote_fixtures import REVIEW_PDB, mounted, retrieved_review_root, store  # noqa: F401 (pytest fixture)

REPO_ROOT = Path(__file__).resolve().parents[3]
_GATE_STAGE = "post_structure_validation"
_IDENTITY = SourceIdentity(revision="a" * 40, tree="b" * 40)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _native_invocation(model, mode, params, output, *, generated=(), requested=None):
    req = params if requested is None else requested
    comp = NativeComponent(
        component_key="native", authority="fixture:native", selection_json=b"{}",
        resources_json=runtime_canonical_bytes(dict(cpus=dict(value=4), memory=dict(value="12 GB"), gpu=dict(count=1))),
    )
    meta = SelectedExecutionMetadata("fixture", "fixture", (comp,), (), (), (), (), b"{}", None, None, ())
    plan = SelectedExecutionPlan(
        _IDENTITY, "fixture", model, mode, "fixture.nf", runtime_canonical_bytes(req),
        runtime_canonical_bytes(params), runtime_canonical_bytes({**params, "out_dir": str(output)}), meta,
    )
    return replace(
        NativeInvocation.capture(
            model_id=model, mode=mode, command=["never-science"], requested=req, effective=params,
            native_parameters={**params, "out_dir": str(output)}, entrypoint="fixture.nf", generated_inputs=list(generated),
        ),
        source_identity=_IDENTITY, execution_plan=plan,
    )


def _paused_gate(tmp_path, artifact_root, *, job_id, target_id, lease_id, stage, boot_id, monkeypatch):
    monkeypatch.syspath_prepend(str(REPO_ROOT))
    from scripts.open_stage_gate import open_component_gate

    runtime = ComponentRuntime(
        tmp_path / "ledger.sqlite", artifact_root=artifact_root, attempt_id="attempt",
        root_job_id=job_id, target_id=target_id, lease_id=lease_id, source_identity=_IDENTITY.__dict__,
    )
    candidates = tmp_path / "candidates"
    candidates.mkdir(exist_ok=True)
    (candidates / "one.pdb").write_text("native fixture")
    checkpoint = open_component_gate(runtime, job_id=job_id, stage=stage, payload={}, directories={"candidate": candidates})
    runtime.claim_root(owner_id="owner", boot_id=boot_id)
    runtime.set_root_state("paused", owner_id="owner", boot_id=boot_id, quiescent=True)
    return runtime, checkpoint


# --- 1. Continuation budget rebinding ---


@pytest.mark.parametrize("denial", [None, "cpus"])
def test_worker_continuation_rebinds_actual_budget(tmp_path, monkeypatch, denial):
    runtime, checkpoint = _paused_gate(
        tmp_path, tmp_path, job_id="root", target_id="worker", lease_id="lease",
        stage="review", boot_id="boot", monkeypatch=monkeypatch,
    )
    from scripts.lib.component_adapter import current_generation_context

    devices = [dict(gpu_index=3, gpu_uuid="GPU-worker")]
    previous = dict(gpu_ids=[3], required=dict(cpus=1, memory_bytes=1, scratch_bytes=999999), admission=dict(devices=devices))
    context = dict(target_id="worker", resources=previous, artifact_root=str(tmp_path),
                   parent=dict(id="root", model_id="fixture", mode="run", params={}, output_dir=str(tmp_path)))
    runtime.context = context
    invocation = _native_invocation("fixture", "run", {}, tmp_path, generated=[GeneratedInput("new.json", b"new")])
    admission = dict(
        schema="bms.target-resource-admission.v1", execution_target_id="worker", devices=devices,
        required=dict(cpus=1, memory_bytes=1, scratch_bytes=0),
        available=dict(cpus=0 if denial == "cpus" else 8, memory_bytes=16 * 1024**3, scratch_bytes=3),
    )
    worker.atomic_json(worker.envelope_path(tmp_path), {})
    status = dict(attempt_id="attempt", boot_id="boot", state="awaiting_input", quiescent=True)
    worker.atomic_json(worker.status_path(tmp_path), status)
    monkeypatch.setattr(worker, "status", lambda _, **kw: status)
    monkeypatch.setattr(worker, "boot_id", lambda: "boot")
    monkeypatch.setattr(worker, "_component_checkpoint_runtime", lambda _: runtime)
    monkeypatch.setattr(nextflow, "compile_component_checkpoint_continuation", lambda *a: invocation)
    spawned = []
    monkeypatch.setattr(worker.subprocess, "Popen", lambda *a, **kw: spawned.append(a))
    kwargs = dict(
        attempt_id="attempt", expected_boot_id="boot", lease_id="lease", operation_id="review-op",
        checkpoint_id="root:review", checkpoint_sha256=checkpoint["checkpoint_sha256"],
        decision={"continue": True}, continuation_lease_id="new-lease", resource_admission=admission,
    )
    if denial:
        rejected = worker.checkpoint_control(tmp_path, **kwargs)
        assert rejected["operation"]["state"] == "rejected" and "capacity" in rejected["operation"]["error"]
        assert runtime.root_state()["state"] == "paused" and runtime.checkpoint_status("root:review")["decision"] is None
        assert not spawned and not (tmp_path / "new.json").exists()
    else:
        worker.checkpoint_control(tmp_path, **kwargs)
        projected = current_generation_context(context, runtime.root_state())
        assert projected["resources"]["required"] == dict(cpus=4, memory_bytes=12 * 1024**3, scratch_bytes=3)
        assert projected["resources"]["admission"]["required"] == projected["resources"]["required"]
        assert context["resources"] == previous and len(spawned) == 1 and (tmp_path / "new.json").read_bytes() == b"new"


# --- 2. Durable stage receipts & fail-closed outputs ---


@pytest.fixture
def remote(tmp_path, monkeypatch):
    attempt = str(uuid.uuid4())
    for k, v in {"BMS_REMOTE_EXECUTION": "1", "BMS_REMOTE_ATTEMPT_ID": attempt, "BMS_REMOTE_JOB_ID": "job-one", "BMS_REMOTE_OUTPUT_ROOT": str(tmp_path)}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("API_BASE_URL", raising=False)
    monkeypatch.delenv("BMS_STAGE_REPORT_TOKEN", raising=False)
    return tmp_path, attempt


def _manifest(root: Path, attempt: str):
    return SimpleNamespace(
        job_id="job-one", attempt_id=attempt, exit_code=0,
        artifacts=[
            SimpleNamespace(relative_path=p.relative_to(root).as_posix(), size_bytes=p.stat().st_size,
                            sha256=hashlib.sha256(p.read_bytes()).hexdigest(), link_target=None)
            for p in root.rglob("*") if p.is_file()
        ],
    )


def _write_receipt(stage="protenix", status="complete", outputs=None):
    return write_remote_stage_receipt(job_id="job-one", stage=stage, status=status, outputs=outputs or [], job_root_relative=True)


def test_remote_receipts_canonical_immutable_and_manifest_bound(remote):
    root, attempt = remote
    (root / "structure.cif").write_text("fixture-only")
    _write_receipt(status="start")
    receipt = _write_receipt(outputs=["structure.cif"])
    assert receipt.read_bytes() == canonical_bytes(json.loads(receipt.read_bytes()))
    assert _write_receipt(outputs=["structure.cif"]) == receipt
    with pytest.raises(ValueError, match="immutable"):
        _write_receipt(status="failed")
    result = validate_remote_stage_receipts(output_root=root, job_id="job-one", attempt_id=attempt, manifest=_manifest(root, attempt))
    assert {r["status"] for r in result} == {"start", "complete"}
    bound = _manifest(root, attempt)
    (root / "structure.cif").write_text("tampered")
    with pytest.raises(ValueError, match="size|digest"):
        validate_remote_stage_receipts(output_root=root, job_id="job-one", attempt_id=attempt, manifest=bound)


@pytest.mark.parametrize("output", ["../outside", ".bms-stage-receipts/a.json"])
def test_outputs_fail_closed(remote, output):
    with pytest.raises(ValueError):
        _write_receipt(outputs=[output])


# --- 3. Gate review row publication ---


@pytest.mark.asyncio
async def test_remote_gate_publishes_one_row_per_fetched_candidate(tmp_path, store, monkeypatch):
    monkeypatch.setattr(stage_review, "refresh_gate_payload", lambda payload, _out: payload)
    monkeypatch.setattr(stage_review, "resolve_review_path", lambda value, _out=None: Path(value) if value else None)
    artifacts = [
        dict(component_id="gate-job", relative_path=f".bms-review/abc/candidate/{n}.pdb",
             sha256="0" * 64, size_bytes=len(REVIEW_PDB), schema="bms.stage-review.candidate.v1")
        for n in ("one", "two", "three")
    ] + [dict(component_id="gate-job", relative_path=".bms-review/abc/gate-payload.json", sha256="1" * 64, size_bytes=2, schema="bms.stage-review.control.v1")]
    checkpoint = dict(artifacts=artifacts, checkpoint_id="gate-job:" + _GATE_STAGE, checkpoint_sha256="2" * 64, stage=_GATE_STAGE)
    monkeypatch.setattr(ex, "retrieve_remote_checkpoint_review", AsyncMock(return_value=retrieved_review_root(tmp_path, checkpoint)))
    async with store() as session:
        session.add(Job(
            id="gate-job", name="remote gate", model_id="protein_modification_experimental", mode="region_redesign",
            status="awaiting_input", queue_status="completed", awaiting_input=True, awaiting_stage=_GATE_STAGE,
            output_dir=str(tmp_path / "out"), params={}, awaiting_payload={"component_checkpoint": checkpoint},
        ))
        await session.commit()
        assert await ex.publish_remote_review_rows(session, await session.get(Job, "gate-job")) == 3
        rows = (await session.scalars(select(Design).where(Design.job_id == "gate-job"))).all()
        assert sorted(r.name for r in rows) == ["one", "three", "two"] and {r.source_stage for r in rows} == {_GATE_STAGE}


# --- 4. Crash-boundary checkpoint resume & cancel intent redelivery ---


async def _holds_claim(session):
    from services.remote_execution.claims import job_has_claim

    return job_has_claim(await session.get(ExecutionTarget, "target", populate_existing=True), await session.get(Job, "job", populate_existing=True))


@pytest_asyncio.fixture
async def lane(store, tmp_path, monkeypatch):
    local_barrier = AsyncMock(return_value=True)
    monkeypatch.setattr(ex, "cancel_local_result_transfer", local_barrier, raising=False)
    worker_cancel = ex.cancel_remote_job

    async def owned_cancel(job, *, guard_owned):
        assert guard_owned is True
        return await worker_cancel(job)

    monkeypatch.setattr(ex, "cancel_remote_job", owned_cancel)
    attempt = tmp_path / "attempt"
    artifacts = attempt / "results"
    artifacts.mkdir(parents=True)
    boot = worker.boot_id()
    runtime, opened = _paused_gate(
        attempt, artifacts, job_id="job", target_id="target", lease_id="original",
        stage="post_fampnn", boot_id=boot, monkeypatch=monkeypatch,
    )
    from scripts.open_stage_gate import component_checkpoint_projection

    checkpoint = component_checkpoint_projection(runtime)[0]
    admission = dict(
        schema="bms.target-resource-admission.v1", execution_target_id="target", devices=[dict(gpu_index=0, gpu_uuid="GPU-original")],
        required=dict(cpus=1, memory_bytes=1, scratch_bytes=0), available=dict(cpus=8, memory_bytes=16 * 1024**3, scratch_bytes=100000),
    )
    resources = dict(gpu_ids=[0], required=dict(cpus=4, memory_bytes=12 * 1024**3, scratch_bytes=0), admission=deepcopy(admission))
    context = dict(
        attempt_id="attempt", root_job_id="job", target_id="target", lease_id="original",
        source_identity=_IDENTITY.__dict__, artifact_root=str(artifacts), ledger_path=str(attempt / "ledger.sqlite"),
        working_directory=str(REPO_ROOT), resources=resources,
        parent=dict(id="job", model_id="antibody_design", mode="denovo", params={}, output_dir=str(artifacts)),
    )
    context_path = attempt / "context.json"
    context_path.write_text(json.dumps(context))
    worker.atomic_json(worker.envelope_path(attempt), dict(
        attempt_id="attempt", job_id="job", schema="bms.remote-execution.v1", source_revision="a" * 40,
        source_tree="b" * 40, output_directory=str(artifacts), working_directory=str(REPO_ROOT),
        environment={"BMS_COMPONENT_CONTEXT": str(context_path)},
        files=[dict(relative_path="inputs/component-context.json", size_bytes=context_path.stat().st_size, sha256=worker.sha256_file(context_path))],
    ))
    worker.atomic_json(worker.status_path(attempt), dict(
        attempt_id="attempt", job_id="job", boot_id=boot, generation=0, state="awaiting_input", quiescent=True, checkpoints=[checkpoint],
    ))
    epoch = _utc_now()
    rec = dict(
        attempt_id="attempt", boot_id=boot, generation=0, source_revision="a" * 40, source_tree="b" * 40,
        execution_envelope_sha256="c" * 64, lease_acquired_at=epoch.isoformat(),
        component_context_identity={k: context[k] for k in ("attempt_id", "root_job_id", "target_id", "lease_id")},
    )
    async with store() as session:
        target, job = await session.get(ExecutionTarget, "target"), await session.get(Job, "job")
        target.active, target.state, target.leased_job_id, target.lease_acquired_at = True, "ready", None, None
        target.capabilities = {"gpu_count": 1}
        target.provider_metadata = {"inventory": {"status": "complete", "present": True, "running": True, "checked_at": epoch.isoformat()}}
        job.model_id, job.mode, job.status, job.queue_status, job.remote_state = "antibody_design", "denovo", "awaiting_input", "completed", "awaiting_input"
        job.awaiting_input, job.awaiting_stage = True, "post_fampnn"
        job.awaiting_payload = {"component_checkpoint": checkpoint, "component_checkpoints": [checkpoint]}
        job.output_dir = str(tmp_path / "host-results")
        job.provenance = dict(remote_execution_receipt=rec, remote_execution_assignment={"resources": resources})
        await session.commit()

    monkeypatch.setattr(targets, "remote_target_telemetry", AsyncMock(return_value=dict(
        available=True, gpus=[dict(index=0, uuid="GPU-original", memory_total_mb=48000, memory_used_mb=0, utilization=0)]
    )))
    monkeypatch.setattr(targets, "get_ready_target", lambda s, *_: s.get(ExecutionTarget, "target", populate_existing=True))
    monkeypatch.setattr(targets, "admit_target_resources", AsyncMock(side_effect=lambda *a, **kw: deepcopy(admission)))
    monkeypatch.setattr(ex, "_connection_for_attempt", lambda *_: (None, str(attempt)))
    monkeypatch.setattr(ex, "_worker_argv", lambda _c, cmd, d, *args: [cmd, "--attempt-dir", d, *args])
    monkeypatch.setattr(nextflow, "compile_nextflow_invocation", lambda m, mode, p, out, **kw: _native_invocation(m, mode, p, out, requested=kw.get("requested_params")))
    spawns, calls, real_popen = [], [], worker.subprocess.Popen

    def spawn(*args, **kwargs):
        if not (args and isinstance(args[0], (list, tuple)) and "supervise" in args[0]):
            return real_popen(*args, **kwargs)
        spawns.append(args)
        cur = worker.load_json(worker.status_path(attempt))
        cur.update(state="running", supervisor_pid=os.getpid(), supervisor_start_ticks=worker.process_start_ticks(os.getpid()), started_at=worker.utc_now())
        worker.atomic_json(worker.status_path(attempt), cur)
        return SimpleNamespace(pid=os.getpid())

    monkeypatch.setattr(worker.subprocess, "Popen", spawn)

    async def fake_transport(_conn, argv, **kwargs):
        args = worker.parser().parse_args(argv)
        calls.append(args.command)
        if args.command in {"checkpoint-status", "checkpoint-resume"}:
            res = worker.checkpoint_control(
                attempt, attempt_id=args.attempt_id, expected_boot_id=args.expected_boot_id, lease_id=args.lease_id,
                checkpoint_id=args.checkpoint_id, checkpoint_sha256=args.checkpoint_sha256, operation_id=args.operation_id,
                decision=json.loads(args.decision_json), continuation_lease_id=args.continuation_lease_id,
                resource_admission=json.loads(args.resource_admission_json), observe_only=args.command == "checkpoint-status",
            )
        elif args.command == "status":
            res = worker.status(attempt)
        elif args.command == "cancel":
            res = worker.cancel(attempt, args.timeout_seconds)
        else:
            pytest.fail("unexpected control " + args.command)
        return SimpleNamespace(stdout=json.dumps(res))

    monkeypatch.setattr(ex, "run_remote", fake_transport)
    monkeypatch.setattr(job_submission, "_raise_if_workflow_launches_disabled", lambda *_: None)
    decision = dict(selected_artifacts=[r["relative_path"] for r in opened["checkpoint"]["artifacts"] if r["relative_path"].endswith(".pdb")])
    async with mounted(store) as client:
        yield SimpleNamespace(
            factory=store, client=client, attempt=attempt, runtime=runtime, checkpoint=checkpoint,
            receipt=rec, decision=decision, calls=calls, spawns=spawns, transport=fake_transport, local_barrier=local_barrier,
        )


@pytest.mark.asyncio
async def test_durable_same_operation_recovers_crash_boundary(lane, monkeypatch):
    original_resume, tripped = ComponentRuntime.resume_checkpoint, False

    def authorize(self, *args, **kwargs):
        nonlocal tripped
        result = original_resume(self, *args, **kwargs)
        if not tripped:
            tripped = True
            raise ex.RemoteTransportError("connection lost after ledger write")
        return result

    monkeypatch.setattr(ComponentRuntime, "resume_checkpoint", authorize)
    def body(dec):
        return dict(checkpoint_id=lane.checkpoint["checkpoint_id"], checkpoint_sha256=lane.checkpoint["checkpoint_sha256"], checkpoint_decision=dec)
    assert (await lane.client.post("/api/jobs/job/resume", json=body(lane.decision))).status_code == 409 and tripped
    async with lane.factory() as s:
        job = await s.get(Job, "job")
        intent = deepcopy(job.provenance["remote_checkpoint_operation"])
        assert job.provenance["remote_execution_receipt"]["generation"] == 0 and await _holds_claim(s)
    assert (await lane.client.post("/api/jobs/job/resume", json=body({"continue": True}))).status_code == 409
    async with lane.factory() as s:
        assert await ex.reconcile_remote_job(s, await s.get(Job, "job"))
    async with lane.factory() as s:
        job = await s.get(Job, "job")
        op = job.provenance["remote_checkpoint_operation"]
        assert op["binding"] == intent["binding"] and op["state"] == "accepted" and job.provenance["remote_execution_receipt"]["generation"] == 1
    assert len(lane.spawns) == 1 and lane.runtime.root_state()["generation"] == 1
    b = intent["binding"]
    with pytest.raises(RuntimeError, match="immutable"):
        worker.checkpoint_control(
            lane.attempt, attempt_id=b["attempt_id"], expected_boot_id=b["boot_id"], lease_id=b["original_lease_id"],
            checkpoint_id=b["checkpoint_id"], checkpoint_sha256=b["checkpoint_sha256"], decision={"continue": True},
            continuation_lease_id=b["continuation_lease_id"], resource_admission=b["resource_admission"], operation_id=b["operation_id"],
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("race", [None, "lease"])
async def test_cancel_intent_redelivers_original_attempt_and_never_releases_successor(lane, monkeypatch, race):
    monkeypatch.setattr(job_control, "cancel_nextflow_job", AsyncMock(return_value=False))
    async with lane.factory() as s:
        job, target = await s.get(Job, "job"), await s.get(ExecutionTarget, "target")
        job.status = job.queue_status = job.remote_state = "running"
        job.awaiting_input = False
        target.leased_job_id, target.lease_acquired_at = "job", datetime.fromisoformat(lane.receipt["lease_acquired_at"])
        await s.commit()
        await job_control.cancel_job_lineage("job", s)
    calls = 0

    async def transport_fn(connection, argv, **kwargs):
        nonlocal calls
        if argv[0] == "cancel":
            calls += 1
            if calls == 1:
                raise ex.RemoteTransportError("SSH failed before delivery")
            if race == "lease":
                async with lane.factory() as other:
                    (await other.get(ExecutionTarget, "target")).leased_job_id = "successor"
                    await other.commit()
        return await lane.transport(connection, argv, **kwargs)

    monkeypatch.setattr(ex, "run_remote", transport_fn)
    async with lane.factory() as s:
        assert not await ex.reconcile_remote_job(s, await s.get(Job, "job"))
    async with lane.factory() as s:
        assert await _holds_claim(s) and (await s.get(Job, "job")).queue_status == "cancelled"
    async with lane.factory() as s:
        assert await ex.reconcile_remote_job(s, await s.get(Job, "job"))
    assert calls == 2 and "cancel" in lane.calls
    async with lane.factory() as s:
        job, target = await s.get(Job, "job"), await s.get(ExecutionTarget, "target")
        if race is None:
            assert job.status == "cancelled" and target.leased_job_id is None
            assert lane.local_barrier.await_args.args[0].id == job.id and lane.local_barrier.await_args.kwargs == {"guard_owned": True}
        else:
            assert job.queue_status == "cancelled" and target.leased_job_id == "successor"


# --- 5. Returned native logs, fail-closed retained locator & job delete stops transport ---

_TRANSFER_WRITER = """
import os, sys, time
from pathlib import Path
root = Path(sys.argv[-1])
if len(sys.argv) > 2 and os.fork() == 0:
    while True:
        with (root / 'partial').open('ab') as f:
            f.write(b'x'); f.flush(); os.fsync(f.fileno())
        time.sleep(.01)
(root / 'ready').write_text(str(os.getpid()))
time.sleep(60)
"""


def _sealed_generation(job, *, failed=False, generation=1):
    now = _utc_now()
    contents = {
        "_remote/nextflow.log": b"old generation", "continued/_remote/nextflow.log": b"current generation",
        "continued/_remote/supervisor.log": b"native supervisor", "continued/partial.pdb": b"ATOM partial native bytes",
    }
    m = RemoteResultManifest(
        job_id=job.id, attempt_id=job.remote_attempt_id, source_revision=job.execution_source_revision,
        source_tree=job.execution_source_tree, execution_envelope_sha256=job.execution_bundle_sha256,
        generation=generation, exit_code=1 if failed else 0, completed_at=now,
        artifacts=[dict(relative_path=p, size_bytes=len(b), sha256=hashlib.sha256(b).hexdigest(), role="result") for p, b in contents.items()],
    )
    raw = m.model_dump_json().encode()
    digest = hashlib.sha256(raw).hexdigest()
    status = RemoteAttemptStatus(
        job_id="job", attempt_id="attempt", state="failed" if failed else "succeeded", exit_code=m.exit_code,
        started_at=now, completed_at=now, result_manifest_sha256=digest, generation=generation,
        native_output_directory="/fixture/attempt/results/continued", boot_id="worker-boot", quiescent=True,
    )
    job.provenance = dict(remote_execution_receipt=dict(
        ex._pull_identity(job), remote_attempt_dir="/fixture/attempt", local_result_root=job.output_dir,
        state=status.state, exit_code=status.exit_code, result_manifest_sha256=digest, generation=generation,
        boot_id=status.boot_id, native_output_directory=status.native_output_directory, terminal_status=status.model_dump(mode="json"),
    ))
    incoming = gen.staging_path(job, digest)
    incoming.mkdir(parents=True)
    (incoming / "result-manifest.json").write_bytes(raw)
    for name, data in contents.items():
        path = incoming / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return m, incoming, status, contents


@pytest.mark.asyncio
async def test_returned_native_logs_list_download_and_history(store, tmp_path, monkeypatch):
    async with store() as s:
        job = await s.get(Job, "job")
        job.output_dir, job.status, job.queue_status = str(tmp_path / "science"), "failed", "failed"
        Path(job.output_dir).mkdir()
        (Path(job.output_dir) / "prior-good.pdb").write_bytes(b"prior scientific output")
        m, incoming, status, contents = _sealed_generation(job, failed=True)
        await s.commit()
        monkeypatch.setattr(ex, "collect_remote_results", AsyncMock(return_value=(m, incoming)))
        monkeypatch.setattr(ex, "remote_status", AsyncMock(return_value=status))
        monkeypatch.setattr(ex, "_prove_pull_endpoint", AsyncMock())
        tasks = BackgroundTasks()
        await ex.request_remote_diagnostic_pull(s, job, tasks)
    await tasks()
    monkeypatch.setattr(ex, "run_remote", AsyncMock(side_effect=AssertionError("read surfaces must not contact worker")))
    async with mounted(store) as client:
        logs = (await client.get("/api/jobs/job/logs")).json()
        assert logs["nextflow_log"] == "current generation" and logs["nextflow_log_source"] == "remote_diagnostics"
        rows = (await client.get("/api/jobs/job/remote-artifacts", params={"diagnostics": True})).json()["artifacts"]
        assert len(rows) == len(contents) and next(r for r in rows if r["relative_path"] == "_remote/nextflow.log")["scope"] == "history"
        for row in rows:
            resp = await client.get(row["download_url"])
            assert resp.status_code == 200 and resp.content == contents[row["relative_path"]]
        bad = dict(path="../outside", attempt_id="attempt", manifest_sha256=status.result_manifest_sha256, diagnostics=True)
        assert (await client.get("/api/jobs/job/remote-artifacts/download", params=bad)).status_code == 409
        async with store() as s:
            job = await s.get(Job, "job")
            assert (Path(job.output_dir) / "prior-good.pdb").read_bytes() == b"prior scientific output"
            root, _, _, _ = ex.retained_result_view(job, diagnostics=True)
        selected = root / rows[0]["relative_path"]
        selected.unlink()
        selected.symlink_to(tmp_path / "outside")
        assert (await client.get(rows[0]["download_url"])).status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["attempt", "manifest"])
async def test_retained_locator_rejects_changed_authority(store, tmp_path, change):
    async with store() as s:
        job = await s.get(Job, "job")
        job.output_dir, job.status, job.queue_status = str(tmp_path / "science"), "completed", "completed"
        _, incoming, _, _ = _sealed_generation(job)
        root, _ = gen.publish(job, incoming)
        job.child_output_dir = str(root / "continued")
        job.provenance = dict(job.provenance, remote_execution_receipt=dict(job.provenance["remote_execution_receipt"], published_output_dir=job.child_output_dir))
        gen.recover(job)
        if change == "attempt":
            job.remote_attempt_id = "foreign"
        else:
            (root / "result-manifest.json").write_text("{}")
        await s.commit()
    async with mounted(store) as client:
        assert (await client.get("/api/jobs/job/remote-artifacts")).status_code == 409
        logs = (await client.get("/api/jobs/job/logs")).json()
        assert logs["nextflow_log"] is None and logs["remote_read_error"]


@pytest.mark.asyncio
async def test_job_delete_stops_real_selected_transport_and_retains_staging(store, tmp_path, monkeypatch):
    async with store() as s:
        job = await s.get(Job, "job")
        job.status, job.queue_status, job.remote_state = "awaiting_input", "completed", "results_available"
        job.awaiting_input, job.awaiting_stage, job.awaiting_payload = True, "remote_results", ex._pull_identity(job)
        job.output_dir, job.params = str(tmp_path / "science"), dict(remote_result_policy="manual")
        (await s.get(ExecutionTarget, "target")).leased_job_id = "other-job"
        _, incoming, status, _ = _sealed_generation(job, generation=0)
        raw = (incoming / "result-manifest.json").read_text()
        (incoming / "continued/partial.pdb").unlink()
        await s.commit()

    monkeypatch.setattr(ex, "_prove_pull_endpoint", AsyncMock())
    monkeypatch.setattr(ex, "remote_status", AsyncMock(return_value=status))
    monkeypatch.setattr(ex, "run_remote", AsyncMock(side_effect=lambda _, argv, **__: SimpleNamespace(stdout=status.model_dump_json() if argv[0] == "cancel" else raw)))
    monkeypatch.setattr(ex, "RESULT_DISK_RESERVE_BYTES", 0)
    monkeypatch.setattr(ex, "_connection_for_attempt", lambda *_: (transport.RemoteConnection("target", "localhost", 22, "user", "/fixture"), "/fixture/attempt"))
    monkeypatch.setattr(ex, "_worker_argv", lambda _, op, *args: [op])
    monkeypatch.setattr(transport, "_ssh_base", lambda *_: ["ssh", "fixture"])
    executable = tmp_path / "bin/rsync"
    executable.parent.mkdir()
    executable.write_text("#!" + sys.executable + "\n" + _TRANSFER_WRITER)
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", str(executable.parent) + os.pathsep + os.environ["PATH"])
    tasks = BackgroundTasks()
    async with store() as s:
        assert await ex.request_remote_result_pull(s, await s.get(Job, "job"), tasks, automatic=False)
    pull = asyncio.create_task(tasks())
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            marker = gen.transfer_marker(incoming)
            if (incoming / "ready").exists() and marker.exists() and "writer" in json.loads(marker.read_text()):
                break
            await asyncio.sleep(0.02)
        assert (incoming / "ready").exists()
        async with mounted(store) as client:
            assert (await asyncio.wait_for(client.delete("/api/jobs/job"), 8)).status_code == 200
        await asyncio.wait_for(pull, 5)
        partial = (incoming / "partial").read_bytes() if (incoming / "partial").exists() else b""
        await asyncio.sleep(0.1)
        assert not (incoming / "partial").exists() or (incoming / "partial").read_bytes() == partial
        assert (incoming / "_remote/nextflow.log").read_bytes() == b"old generation"
        async with store() as s:
            job = await s.get(Job, "job")
            assert job.status == "cancelled" and "remote_result_generation" not in job.provenance and not Path(job.output_dir).exists()
    finally:
        if not pull.done():
            pull.cancel()
        await asyncio.gather(pull, return_exceptions=True)
