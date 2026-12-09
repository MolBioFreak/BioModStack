"""Controller post-ingestion remote attempt pruning (R8) and JIT cache dir staging (R1) tests."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from types import SimpleNamespace

import pytest

from database import ExecutionTarget, Job
from services.remote_execution import cache, executor as ex, result_generation as gen
from services.remote_execution.contracts import RemoteAttemptStatus, RemoteResultManifest
from services.remote_execution.transport import RemoteTransportError
from tools import bms_remote_worker as worker
from _remote_fixtures import store  # noqa: F401 (pytest fixture)

REPO_ROOT = Path(__file__).resolve().parents[3]
MANIFEST_SHA = "a" * 64


async def _configure_ingested_job(
    store_factory,
    *,
    model_id: str = "protenix",
    status: str = "completed",
    queue_status: str = "completed",
    remote_state: str = "ingested",
    awaiting_input: bool = False,
    target_active: bool = True,
    target_state: str = "ready",
    receipt_extra: dict | None = None,
    provenance_extra: dict | None = None,
    remote_root: str = "/opt/biomodstack",
    attempt_id: str = "attempt",
) -> None:
    async with store_factory() as session:
        target = await session.get(ExecutionTarget, "target")
        target.active = target_active
        target.state = target_state
        target.host = "worker.example"
        target.port = 2222
        target.username = "bms"
        target.remote_root = remote_root
        target.leased_job_id = None

        job = await session.get(Job, "job")
        job.model_id = model_id
        job.status = status
        job.queue_status = queue_status
        job.remote_state = remote_state
        job.awaiting_input = awaiting_input
        job.remote_attempt_id = attempt_id
        job.nextflow_run_id = f"remote:{attempt_id}"
        receipt = {
            "attempt_id": attempt_id,
            "execution_target_id": "target",
            "provider": "vast",
            "provider_instance_id": "1",
            "ssh_host": "worker.example",
            "ssh_port": 2222,
            "ssh_username": "bms",
            "remote_root": remote_root,
            "remote_attempt_dir": f"{remote_root}/attempts/{attempt_id}",
            "state": "succeeded",
            "exit_code": 0,
            "quiescent": True,
            "result_manifest_sha256": MANIFEST_SHA,
            "received_manifest_sha256": MANIFEST_SHA,
        }
        if receipt_extra:
            receipt.update(receipt_extra)
        prov = {"remote_execution_receipt": receipt}
        if provenance_extra:
            prov.update(provenance_extra)
        job.provenance = prov
        await session.commit()


@pytest.mark.asyncio
async def test_stage_bundle_creates_remote_jit_cache_dir(tmp_path, monkeypatch):
    local_attempt = tmp_path / "attempt"
    local_attempt.mkdir()
    bundle = SimpleNamespace(
        remote_runtime_dir="/opt/biomodstack/attempts/att-1/materialized/runtime",
        remote_attempt_dir="/opt/biomodstack/attempts/att-1",
        remote_source_dir="/opt/biomodstack/attempts/att-1/materialized/source",
        local_attempt_dir=local_attempt,
        input_transfers=(),
    )
    commands: list[list[str]] = []

    async def fake_stage_cached(**kwargs):
        return None

    async def fake_run_remote(connection, argv, **kwargs):
        commands.append(list(argv))
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    async def fake_rsync(*args, **kwargs):
        return None

    monkeypatch.setattr(cache, "stage_cached_bundle", fake_stage_cached)
    monkeypatch.setattr(ex, "run_remote", fake_run_remote)
    monkeypatch.setattr(ex, "rsync_to_remote", fake_rsync)

    await ex._stage_bundle(None, bundle)
    assert any(
        cmd[:2] == ["mkdir", "-p"]
        and "/opt/biomodstack/attempts/att-1/work" in cmd
        and "/opt/biomodstack/cache/jit" in cmd
        for cmd in commands
    ), commands


@pytest.mark.asyncio
@pytest.mark.parametrize("model_id", ["protenix", "boltz2", "pytorch_frustratometer"])
async def test_prune_ingested_completed_job_invokes_worker_and_records_receipt(
    store, monkeypatch, model_id
):
    monkeypatch.delenv("BMS_REMOTE_RETAIN_INGESTED_ATTEMPTS", raising=False)
    await _configure_ingested_job(store, model_id=model_id)
    calls: list[tuple[list[str], float | None]] = []

    async def fake_run_remote(connection, argv, timeout=None, **kwargs):
        calls.append((list(argv), timeout))
        return SimpleNamespace(
            stdout=json.dumps(
                {
                    "pruned": True,
                    "attempt_id": "attempt",
                    "reclaimed_bytes": 123456789,
                    "pruned_at": "2026-12-09T17:00:00Z",
                    "removed": ["work", "results", "materialized"],
                }
            ),
            stderr="",
            returncode=0,
        )

    monkeypatch.setattr(ex, "run_remote", fake_run_remote)

    async with store() as session:
        job = await session.get(Job, "job")
        result = await ex._maybe_prune_ingested_remote_attempt(session, job)

    assert result is not None and result["pruned"] is True
    assert len(calls) == 1
    argv, timeout = calls[0]
    assert timeout == 30
    assert "prune-attempt" in argv
    assert argv[argv.index("--attempt-dir") + 1] == "/opt/biomodstack/attempts/attempt"
    assert argv[argv.index("--attempt-id") + 1] == "attempt"
    assert argv[argv.index("--expected-manifest-sha256") + 1] == MANIFEST_SHA

    async with store() as session:
        refreshed = await session.get(Job, "job")
        assert (refreshed.status, refreshed.queue_status, refreshed.remote_state) == (
            "completed",
            "completed",
            "ingested",
        )
        rec = refreshed.provenance["remote_execution_receipt"]
        assert rec["remote_attempt_pruned_at"] == "2026-12-09T17:00:00Z"
        assert rec["remote_attempt_reclaimed_bytes"] == 123456789
        # Second invocation skips SSH because remote_attempt_pruned_at is already persisted.
        second = await ex._maybe_prune_ingested_remote_attempt(session, refreshed)
        assert second is None
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("env_value,should_skip", [("1", True), ("true", True), ("YES", True), ("on", True), ("0", False)])
async def test_prune_opt_out_env_respected(store, monkeypatch, env_value, should_skip):
    monkeypatch.setenv("BMS_REMOTE_RETAIN_INGESTED_ATTEMPTS", env_value)
    await _configure_ingested_job(store)
    calls = []

    async def fake_run_remote(connection, argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(
            stdout=json.dumps(
                {
                    "pruned": True,
                    "attempt_id": "attempt",
                    "reclaimed_bytes": 100,
                    "pruned_at": "2026-12-09T17:00:00Z",
                    "removed": ["work"],
                }
            )
        )

    monkeypatch.setattr(ex, "run_remote", fake_run_remote)
    async with store() as session:
        res = await ex._maybe_prune_ingested_remote_attempt(session, await session.get(Job, "job"))

    if should_skip:
        assert res is None and not calls
    else:
        assert res is not None and res["pruned"] is True and len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case,kwargs",
    [
        ("nanopore_excluded", {"model_id": "nanopore"}),
        ("failed_job", {"status": "failed", "queue_status": "failed", "remote_state": "failed"}),
        ("cancelled_job", {"status": "cancelled", "queue_status": "cancelled", "remote_state": "cancelled"}),
        ("awaiting_input_job", {"status": "awaiting_input", "awaiting_input": True, "remote_state": "results_available"}),
        ("result_import_failed", {"status": "failed", "queue_status": "failed", "remote_state": "result_import_failed"}),
        ("returning_not_ingested", {"remote_state": "returning"}),
        ("completed_still_awaiting_input", {"awaiting_input": True}),
        ("missing_manifest_sha", {"receipt_extra": {"result_manifest_sha256": None}}),
        ("manifest_sha_mismatch", {"receipt_extra": {"received_manifest_sha256": "b" * 64}}),
        ("already_pruned", {"receipt_extra": {"remote_attempt_pruned_at": "2026-12-09T16:00:00Z"}}),
        ("active_continuation_lease", {"receipt_extra": {"continuation_lease_id": "lease-active"}}),
        ("pending_checkpoint_op", {"provenance_extra": {"remote_checkpoint_operation": {"state": "requested"}}}),
        ("pending_component_retry", {"provenance_extra": {"component_retry": {"state": "pending"}}}),
        ("pending_md_resume", {"provenance_extra": {"component_md_resume": {"state": "requested"}}}),
        ("target_inactive_flag", {"target_active": False}),
        ("target_state_inactive", {"target_state": "inactive"}),
        ("target_state_unavailable", {"target_state": "unavailable"}),
        ("target_state_probing", {"target_state": "probing"}),
    ],
)
async def test_prune_skips_ineligible_jobs_without_ssh(store, monkeypatch, case, kwargs):
    monkeypatch.delenv("BMS_REMOTE_RETAIN_INGESTED_ATTEMPTS", raising=False)
    await _configure_ingested_job(store, **kwargs)

    async def forbidden(*args, **kw):
        pytest.fail(f"run_remote must not be called for ineligible case: {case}")

    monkeypatch.setattr(ex, "run_remote", forbidden)
    async with store() as session:
        result = await ex._maybe_prune_ingested_remote_attempt(session, await session.get(Job, "job"))
    assert result is None


@pytest.mark.asyncio
async def test_prune_skips_when_open_child_job_references_same_attempt(store, monkeypatch):
    monkeypatch.delenv("BMS_REMOTE_RETAIN_INGESTED_ATTEMPTS", raising=False)
    await _configure_ingested_job(store)
    async with store() as session:
        session.add(
            Job(
                id="child-continuation",
                name="child",
                parent_job_id="job",
                model_id="protenix",
                mode="predict",
                params={},
                status="running",
                queue_status="running",
                execution_target_id="target",
                remote_attempt_id="attempt",
                remote_state="running",
            )
        )
        await session.commit()

    calls = []

    async def fake_run_remote(connection, argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(
            stdout=json.dumps(
                {
                    "pruned": True,
                    "attempt_id": "attempt",
                    "reclaimed_bytes": 4096,
                    "pruned_at": "2026-12-09T17:10:00Z",
                    "removed": ["work"],
                }
            )
        )

    monkeypatch.setattr(ex, "run_remote", fake_run_remote)

    # Blocked while child job is open.
    async with store() as session:
        assert await ex._maybe_prune_ingested_remote_attempt(session, await session.get(Job, "job")) is None
    assert not calls

    # Once child job is also completed + ingested, pruning proceeds.
    async with store() as session:
        child = await session.get(Job, "child-continuation")
        child.status = "completed"
        child.queue_status = "completed"
        child.remote_state = "ingested"
        await session.commit()
        res = await ex._maybe_prune_ingested_remote_attempt(session, await session.get(Job, "job"))
    assert res is not None and res["pruned"] is True and len(calls) == 1


@pytest.mark.asyncio
async def test_prune_allows_completed_job_with_completed_past_continuation(store, monkeypatch):
    monkeypatch.delenv("BMS_REMOTE_RETAIN_INGESTED_ATTEMPTS", raising=False)
    await _configure_ingested_job(
        store,
        receipt_extra={
            "continuation_lease_id": "lease-gen-1",
            "terminal_status": {
                "state": "succeeded",
                "exit_code": 0,
                "quiescent": True,
                "continuation_lease_id": "lease-gen-1",
                "result_manifest_sha256": MANIFEST_SHA,
            },
        },
        provenance_extra={"remote_checkpoint_operation": {"state": "accepted"}},
    )
    calls = []

    async def fake_run_remote(connection, argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(
            stdout=json.dumps(
                {
                    "pruned": True,
                    "attempt_id": "attempt",
                    "reclaimed_bytes": 9999,
                    "pruned_at": "2026-12-09T17:15:00Z",
                    "removed": ["work", "results"],
                }
            )
        )

    monkeypatch.setattr(ex, "run_remote", fake_run_remote)
    async with store() as session:
        res = await ex._maybe_prune_ingested_remote_attempt(session, await session.get(Job, "job"))
    assert res is not None and res["pruned"] is True and len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_mode", ["ssh_error", "timeout", "bad_json", "worker_refusal", "db_error"])
async def test_prune_errors_never_raise_or_alter_committed_job(
    store, monkeypatch, caplog, failure_mode
):
    monkeypatch.delenv("BMS_REMOTE_RETAIN_INGESTED_ATTEMPTS", raising=False)
    await _configure_ingested_job(store)

    async def fake_run_remote(connection, argv, **kwargs):
        if failure_mode == "ssh_error":
            raise RemoteTransportError("SSH connection timed out")
        if failure_mode == "timeout":
            raise asyncio.TimeoutError("prune timed out")
        if failure_mode == "bad_json":
            return SimpleNamespace(stdout="not-json-garbage")
        if failure_mode == "worker_refusal":
            return SimpleNamespace(stdout=json.dumps({"pruned": False, "reason": "active_writers"}))
        return SimpleNamespace(
            stdout=json.dumps(
                {
                    "pruned": True,
                    "attempt_id": "attempt",
                    "reclaimed_bytes": 555,
                    "pruned_at": "2026-12-09T17:20:00Z",
                    "removed": ["work"],
                }
            )
        )

    monkeypatch.setattr(ex, "run_remote", fake_run_remote)

    with caplog.at_level(logging.WARNING):
        async with store() as session:
            job = await session.get(Job, "job")
            if failure_mode == "db_error":
                orig_execute = session.execute
                call_count = 0

                async def flaky_execute(stmt, *args, **kwargs):
                    nonlocal call_count
                    call_count += 1
                    # Let the initial open-child SELECT succeed, fail the CAS UPDATE.
                    if call_count >= 2:
                        raise RuntimeError("simulated database locked")
                    return await orig_execute(stmt, *args, **kwargs)

                monkeypatch.setattr(session, "execute", flaky_execute)
            result = await ex._maybe_prune_ingested_remote_attempt(session, job)

    if failure_mode == "worker_refusal":
        assert result == {"pruned": False, "reason": "active_writers"}
    elif failure_mode == "db_error":
        assert result is not None and result["pruned"] is True
    else:
        assert result is None
    assert any(rec.levelno >= logging.WARNING for rec in caplog.records)

    async with store() as session:
        persisted = await session.get(Job, "job")
        assert (persisted.status, persisted.queue_status, persisted.remote_state) == (
            "completed",
            "completed",
            "ingested",
        )
        assert "remote_attempt_pruned_at" not in persisted.provenance["remote_execution_receipt"]


@pytest.mark.asyncio
@pytest.mark.parametrize("disposition", ["delegate_generic", "continue_standard"])
async def test_finalize_pulled_results_calls_prune_after_commit_on_both_return_paths(
    store, tmp_path, monkeypatch, disposition
):
    from services.remote_execution import workflow_contract
    from services import result_state_integrity, analysis_autorun, nextflow as nf_service

    monkeypatch.delenv("BMS_REMOTE_RETAIN_INGESTED_ATTEMPTS", raising=False)
    output_dir = tmp_path / "local-output"
    incoming_dir = tmp_path / "incoming"
    incoming_dir.mkdir(parents=True)
    (incoming_dir / "model.cif").write_bytes(b"data_model\n")
    now = datetime.now(timezone.utc)
    manifest = RemoteResultManifest(
        job_id="job",
        attempt_id="attempt",
        source_revision="a" * 40,
        source_tree="b" * 40,
        execution_envelope_sha256="c" * 64,
        generation=0,
        exit_code=0,
        completed_at=now,
        artifacts=[
            {
                "relative_path": "model.cif",
                "size_bytes": len(b"data_model\n"),
                "sha256": hashlib.sha256(b"data_model\n").hexdigest(),
                "role": "result",
            }
        ],
    )
    raw_manifest = manifest.model_dump_json().encode("utf-8")
    (incoming_dir / "result-manifest.json").write_bytes(raw_manifest)
    manifest_sha = hashlib.sha256(raw_manifest).hexdigest()
    status = RemoteAttemptStatus(
        job_id="job",
        attempt_id="attempt",
        state="succeeded",
        boot_id="boot-1",
        quiescent=True,
        exit_code=0,
        started_at=now,
        completed_at=now,
        result_manifest_sha256=manifest_sha,
    )

    contract = {"schema": "test-contract"}
    contract_sha = hashlib.sha256(json.dumps(contract, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    async with store() as session:
        job = await session.get(Job, "job")
        job.model_id = "protenix"
        job.output_dir = str(output_dir)
        job.status, job.queue_status, job.remote_state = "running", "running", "returning"
        job.provenance = {
            "remote_execution_receipt": {
                "attempt_id": "attempt",
                "execution_target_id": "target",
                "remote_root": "/opt/biomodstack",
                "remote_attempt_dir": "/opt/biomodstack/attempts/attempt",
                "expected_result_contract_sha256": contract_sha,
                "result_manifest_sha256": manifest_sha,
                "received_manifest_sha256": manifest_sha,
            }
        }
        await session.commit()

    events: list[str] = []

    class FakeAdapter:
        uses_generic_stage_receipts = False
        finalize_component_projection_after_complete = False

        async def validate_pulled_outputs(self, *args, **kwargs):
            return {}

        def post_publish_adjustments(self, *args, **kwargs):
            return None

        async def finalize_pulled_results(self, session, job, **kwargs):
            if disposition == "continue_standard":
                job.status = "completed"
                job.queue_status = "completed"
            return disposition

    async def fake_finalize_successful(job, out_dir, session):
        job.status = "completed"
        job.queue_status = "completed"
        job.remote_state = "ingested"
        await session.commit()
        events.append("generic_commit")
        return SimpleNamespace(completed=True, integrity_state="ok")

    async def fake_recover(session, job):
        events.append("recover")
        return False

    async def fake_prune(session, job):
        # Verify committed terminal state is already visible in a fresh session!
        async with store() as verify_session:
            fresh = await verify_session.get(Job, "job")
            assert (fresh.status, fresh.queue_status, fresh.remote_state) == (
                "completed",
                "completed",
                "ingested",
            )
        events.append("prune")
        return {"pruned": True}

    def fake_publish(job, incoming):
        output_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(incoming / "model.cif", output_dir / "model.cif")
        shutil.copy2(incoming / "result-manifest.json", output_dir / "result-manifest.json")
        return output_dir, None

    monkeypatch.setattr(workflow_contract, "get_workflow_adapter", lambda *a, **k: FakeAdapter())
    monkeypatch.setattr(ex, "resolve_job_result_contract", lambda job: contract)
    monkeypatch.setattr(ex, "_publish_result_generation", fake_publish)
    monkeypatch.setattr(ex, "_recover_result_generation", fake_recover)
    monkeypatch.setattr(ex, "_maybe_prune_ingested_remote_attempt", fake_prune)
    monkeypatch.setattr(result_state_integrity, "finalize_successful_job", fake_finalize_successful)
    monkeypatch.setattr(analysis_autorun, "schedule_viewer_minimum_analyses_for_job", lambda *a, **k: None)

    async def noop_refine(*args, **kwargs):
        return None

    monkeypatch.setattr(nf_service, "maybe_trigger_mutation_seed_refinement", noop_refine)

    async with store() as session:
        job = await session.get(Job, "job")
        assert await ex._finalize_pulled_results(session, job, status, manifest, incoming_dir)

    assert events[-2:] == ["recover", "prune"]


@pytest.mark.asyncio
async def test_end_to_end_controller_prune_with_real_worker_preserves_retained_result_view(
    store, tmp_path, monkeypatch
):
    monkeypatch.delenv("BMS_REMOTE_RETAIN_INGESTED_ATTEMPTS", raising=False)
    remote_root = tmp_path / "remote-worker"
    attempt_id = "attempt-e2e"
    attempt_dir = remote_root / "attempts" / attempt_id
    source_bundle = attempt_dir / "bundle/source"
    source = attempt_dir / "materialized/source"
    output = attempt_dir / "results"
    source_bundle.mkdir(parents=True)
    source.mkdir(parents=True)
    output.mkdir(parents=True)
    archive = source_bundle / ".bms-source.tar"
    with tarfile.open(archive, "w") as tar:
        for rel in ("scripts/lib/portable_inputs.py", "scripts/lib/native_diagnostics.py"):
            tar.add(REPO_ROOT / rel, arcname=rel)
    with tarfile.open(archive) as tar:
        tar.extractall(source, filter="data")

    payload_bytes = b"ATOM      1  N   ALA A   1       0.000   0.000   0.000\n"
    script = f"from pathlib import Path; Path({str(output / 'pred.pdb')!r}).write_bytes({payload_bytes!r})"
    envelope = {
        "schema": "bms.remote-execution.v1",
        "job_id": "job",
        "attempt_id": attempt_id,
        "source_revision": "a" * 40,
        "source_tree": "b" * 40,
        "source_archive_sha256": worker.sha256_file(archive),
        "files": [
            {
                "relative_path": str(archive.relative_to(attempt_dir / "bundle")),
                "sha256": worker.sha256_file(archive),
                "size_bytes": archive.stat().st_size,
                "mode": archive.stat().st_mode & 0o777,
            }
        ],
        "command": [sys.executable, "-c", script],
        "working_directory": str(source),
        "output_directory": str(output),
        "environment": {},
    }
    worker.atomic_json(attempt_dir / worker.ENVELOPE_FILE, envelope)
    envelope_sha = worker.sha256_file(attempt_dir / worker.ENVELOPE_FILE)
    worker.prepare(attempt_dir)
    proc = subprocess.run(
        [sys.executable, worker.__file__, "supervise", "--attempt-dir", str(attempt_dir)],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    worker_status = worker.status(attempt_dir)
    manifest_sha = worker_status["result_manifest_sha256"]

    # Add heavy scratch files in work/ and data/ to be reclaimed.
    (attempt_dir / "work").mkdir()
    (attempt_dir / "work/huge.tmp").write_bytes(b"S" * 8192)
    (attempt_dir / "data").mkdir()
    (attempt_dir / "data/cache.bin").write_bytes(b"D" * 4096)

    # Copy remote results into controller local output directory as an ingested generation.
    local_output = tmp_path / "controller-results" / "job"
    shutil.copytree(output, local_output)

    async with store() as session:
        target = await session.get(ExecutionTarget, "target")
        target.active = True
        target.state = "ready"
        target.host = "worker.example"
        target.port = 2222
        target.username = "bms"
        target.remote_root = str(remote_root)
        target.leased_job_id = None

        job = await session.get(Job, "job")
        job.model_id = "protenix"
        job.status = "completed"
        job.queue_status = "completed"
        job.remote_state = "ingested"
        job.awaiting_input = False
        job.remote_attempt_id = attempt_id
        job.nextflow_run_id = f"remote:{attempt_id}"
        job.execution_bundle_sha256 = envelope_sha
        job.output_dir = str(local_output)
        job.provenance = {
            "remote_result_generation": gen.identity(job, manifest_sha),
            "remote_execution_receipt": {
                "attempt_id": attempt_id,
                "execution_target_id": "target",
                "provider": "vast",
                "provider_instance_id": "1",
                "ssh_host": "worker.example",
                "ssh_port": 2222,
                "ssh_username": "bms",
                "remote_root": str(remote_root),
                "remote_attempt_dir": str(attempt_dir),
                "state": "succeeded",
                "exit_code": 0,
                "quiescent": True,
                "boot_id": worker_status["boot_id"],
                "generation": 0,
                "native_output_directory": str(output),
                "published_output_dir": str(local_output),
                "result_manifest_sha256": manifest_sha,
                "received_manifest_sha256": manifest_sha,
                "terminal_status": {
                    k: v for k, v in worker_status.items() if k not in {"pruned_at", "reclaimed_bytes"}
                },
            },
        }
        await session.commit()

    # Route _worker_argv & run_remote directly to the real local worker script.
    monkeypatch.setattr(
        ex,
        "_worker_argv",
        lambda conn, cmd, att_dir, *extra: [sys.executable, "-B", worker.__file__, cmd, "--attempt-dir", att_dir, *extra],
    )

    async def local_run_remote(connection, argv, timeout=None, **kwargs):
        completed = subprocess.run(argv, capture_output=True, text=True, timeout=timeout or 30, check=True)
        return SimpleNamespace(stdout=completed.stdout, stderr=completed.stderr, returncode=completed.returncode)

    monkeypatch.setattr(ex, "run_remote", local_run_remote)

    async with store() as session:
        job = await session.get(Job, "job")
        prune_res = await ex._maybe_prune_ingested_remote_attempt(session, job)

    assert prune_res is not None and prune_res["pruned"] is True
    assert prune_res["reclaimed_bytes"] > 8192 + 4096
    assert not (attempt_dir / "work").exists()
    assert not (attempt_dir / "results").exists()
    assert not (attempt_dir / "materialized").exists()
    assert (attempt_dir / worker.STATUS_FILE).is_file()
    assert (attempt_dir / worker.ENVELOPE_FILE).is_file()
    assert (attempt_dir / worker.RESULT_MANIFEST_FILE).is_file()

    # Controller retained_result_view & retained_result_file still validate all local artifacts cleanly!
    async with store() as session:
        job = await session.get(Job, "job")
        rec = job.provenance["remote_execution_receipt"]
        assert rec["remote_attempt_pruned_at"] == prune_res["pruned_at"]
        assert rec["remote_attempt_reclaimed_bytes"] == prune_res["reclaimed_bytes"]
        root, relative, manifest, term_status = ex.retained_result_view(job)
        assert root == local_output
        assert term_status.result_manifest_sha256 == manifest_sha
        pdb_path = ex.retained_result_file(root, manifest, "pred.pdb")
        assert pdb_path.read_bytes() == payload_bytes
