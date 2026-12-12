"""Regression tests for BMS SQLite bloat, WAL churn, and GPU starvation fixes (Items 1, 2, 5a, 5b)."""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, ExecutionTarget, Job, JobArtifact


async def _make_db(tmp_path: Path, name: str = "bloat_fixes.db"):
    db_path = tmp_path / name
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return engine, factory


# ============================================================================
# Item 1: Target manifest, managed inventory, preload, and artifact_inventory compaction
# ============================================================================

@pytest.mark.asyncio
async def test_item1_target_row_compaction_under_100kb_and_legacy_read_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.remote_execution import managed_inventory, manifest_store, preloading, targets
    from services.remote_execution.progress import publish_job_progress

    monkeypatch.setenv("BMS_DATA_ROOT", str(tmp_path / "data"))
    engine, factory = await _make_db(tmp_path, "item1.db")

    # Build realistic multi-thousand-file manifests/observations/preloads (>1 MB raw JSON)
    n_files = 1500
    raw_manifest = {
        "selection": {"kind": "critical_runtime", "model_id": "worker"},
        "source_revision": "a" * 40,
        "source_tree": "b" * 40,
        "artifacts": [
            {
                "kind": "support_python",
                "logical_id": f"support_python:lib/python3.12/site-packages/pkg_{i}/mod_{i}.py",
                "relative_path": f"support_python/pkg_{i}/mod_{i}.py",
                "sha256": hashlib.sha256(f"file-{i}".encode()).hexdigest(),
                "size_bytes": 4096,
                "mode": 0o644,
            }
            for i in range(n_files)
        ],
    }
    release_sha = managed_inventory.release_digest(raw_manifest)
    obs_artifacts = [
        {
            "name": f"support_python/pkg_{i}/mod_{i}.py",
            "sha256": hashlib.sha256(f"file-{i}".encode()).hexdigest(),
            "size_bytes": 4096,
            "state": "verified",
        }
        for i in range(n_files)
    ]
    raw_observation = {
        "observed_at": datetime.utcnow().isoformat() + "Z",
        "boot_id": "11111111-1111-4111-8111-111111111111",
        "releases": [
            {
                "release_sha256": release_sha,
                "selection": raw_manifest["selection"],
                "source_revision": raw_manifest["source_revision"],
                "source_tree": raw_manifest["source_tree"],
                "state": "verified",
                "artifacts": obs_artifacts,
            }
        ],
    }
    raw_preload = {
        "operation_id": "op-1",
        "selection": {"kind": "model", "model_id": "protenix"},
        "phase": "completed",
        "total_artifacts": n_files,
        "completed_artifacts": n_files,
        "total_bytes": n_files * 4096,
        "transferred_bytes": n_files * 4096,
        "artifact_progress": [
            {
                "name": f"protenix/shard_{i:04d}.bin",
                "sha256": hashlib.sha256(f"w-{i}".encode()).hexdigest(),
                "size_bytes": 4096,
                "state": "verified",
            }
            for i in range(n_files)
        ],
    }
    raw_artifact_inventory = {
        "operation_id": "op-1",
        "selection": {"kind": "model", "model_id": "protenix"},
        "observed_at": datetime.utcnow().isoformat() + "Z",
        "artifacts": [
            {
                "name": f"protenix/shard_{i:04d}.bin",
                "sha256": hashlib.sha256(f"w-{i}".encode()).hexdigest(),
                "size_bytes": 4096,
            }
            for i in range(n_files)
        ],
    }

    # Verify raw uncompressed payload would have been > 800 KB
    raw_total_bytes = len(json.dumps({
        "critical_runtime": raw_manifest,
        "managed_inventory": {"manifests": [raw_manifest], "observation": raw_observation},
        "preload": raw_preload,
        "artifact_inventory": raw_artifact_inventory,
    }).encode("utf-8"))
    assert raw_total_bytes > 700_000

    target_compact = ExecutionTarget(
        id="vast:compact-1",
        provider="vast",
        provider_instance_id="compact-1",
        active=True,
        state="ready",
        host="203.0.113.10",
        port=22,
        username="root",
        remote_root="/opt/bms",
        host_key_sha256="c" * 64,
        leased_job_id="job-progress",
        capabilities={
            "gpu_count": 1,
            "gpu_vram_mb": 24576,
            "critical_runtime": managed_inventory.compact_release_capability(raw_manifest),
        },
        provider_metadata={},
    )
    ep = managed_inventory.endpoint_digest(target_compact)
    target_compact.provider_metadata = {
        "inventory": {"status": "complete", "present": True, "running": True, "checked_at": datetime.utcnow().isoformat()},
        "managed_boot_id": "11111111-1111-4111-8111-111111111111",
        "critical_runtime_endpoint_sha256": ep,
        "critical_runtime_manifest": managed_inventory.compact_manifest(raw_manifest),
        "managed_inventory": managed_inventory.compact_managed_inventory_payload(
            endpoint_sha256=ep,
            manifests=[raw_manifest],
            observation=raw_observation,
        ),
        "preload": preloading.compact_preload_dict(raw_preload),
        "artifact_inventory": preloading.compact_artifact_inventory_dict(raw_artifact_inventory),
    }

    # Legacy bloated row with inline lists for backward-compatibility verification
    target_legacy = ExecutionTarget(
        id="vast:legacy-1",
        provider="vast",
        provider_instance_id="legacy-1",
        active=True,
        state="ready",
        host="203.0.113.11",
        port=22,
        username="root",
        remote_root="/opt/bms",
        host_key_sha256="d" * 64,
        capabilities={"gpu_count": 1, "gpu_vram_mb": 24576, "critical_runtime": raw_manifest},
        provider_metadata={},
    )
    ep_legacy = managed_inventory.endpoint_digest(target_legacy)
    target_legacy.provider_metadata = {
        "inventory": {"status": "complete", "present": True, "running": True, "checked_at": datetime.utcnow().isoformat()},
        "managed_boot_id": "11111111-1111-4111-8111-111111111111",
        "critical_runtime_endpoint_sha256": ep_legacy,
        "critical_runtime_manifest": raw_manifest,
        "managed_inventory": {"endpoint_sha256": ep_legacy, "manifests": [raw_manifest], "observation": raw_observation},
        "preload": raw_preload,
        "artifact_inventory": raw_artifact_inventory,
    }

    # Verify compact target row is < 100 KB (actually < 25 KB!)
    compact_row_bytes = (
        len(json.dumps(target_compact.capabilities).encode("utf-8"))
        + len(json.dumps(target_compact.provider_metadata).encode("utf-8"))
    )
    assert compact_row_bytes < 100_000, f"Compact target row too large: {compact_row_bytes} bytes"

    async with factory() as session:
        session.add(target_compact)
        session.add(target_legacy)
        session.add(
            Job(
                id="job-progress",
                name="progress-test",
                model_id="protenix",
                mode="predict",
                params={},
                status="running",
                queue_status="running",
                execution_target_id="vast:compact-1",
                remote_attempt_id="11111111-1111-4111-8111-111111111111",
                remote_state="running",
                output_dir=str(tmp_path / "out"),
            )
        )
        await session.commit()

    async with factory() as session:
        # Read parity across compact and legacy rows
        for tid in ("vast:compact-1", "vast:legacy-1"):
            summary = await managed_inventory.read_inventory_summary(session, tid)
            assert summary is not None
            assert len(summary.releases) == 1
            assert summary.releases[0].artifact_count == n_files
            assert summary.releases[0].release_sha256 == release_sha

            page = await managed_inventory.read_inventory_artifacts(
                session, tid, summary.observation_id, release_sha, offset=10, limit=5
            )
            assert page.total == n_files
            assert len(page.artifacts) == 5
            assert page.artifacts[0].name == "support_python/pkg_10/mod_10.py"

            cached_page = await targets.artifact_page(session, tid, collection="cached", offset=20, limit=4)
            assert cached_page.total_count == n_files
            assert len(cached_page.items) == 4
            assert cached_page.items[0].name == "protenix/shard_0020.bin"

            preload_page = await targets.artifact_page(session, tid, operation_id="op-1", collection="progress", offset=30, limit=3)
            assert preload_page.total_count == n_files
            assert len(preload_page.items) == 3
            assert preload_page.items[0].name == "protenix/shard_0030.bin"

            row = await session.get(ExecutionTarget, tid)
            obs_compact = targets.observed_artifact_inventory(row, compact=True)
            assert obs_compact is not None and obs_compact.artifact_count == n_files
            obs_full = targets.observed_artifact_inventory(row, compact=False)
            assert obs_full is not None and len(obs_full.artifacts) == n_files
            manifests = managed_inventory.saved_manifests(row)
            assert len(manifests) == 1 and len(manifests[0]["artifacts"]) == n_files

        # publish_job_progress succeeds on compact row without bloating it
        job = await session.get(Job, "job-progress")
        assert await publish_job_progress(session, job, phase="running", artifact=None, message="Running stage") is True
        refreshed = await session.get(ExecutionTarget, "vast:compact-1", populate_existing=True)
        assert len(json.dumps(refreshed.provider_metadata).encode("utf-8")) < 100_000

    # Tamper detection on content-addressed blob fails closed
    blob_sha = target_compact.provider_metadata["critical_runtime_manifest"]["manifest_sha256"]
    blob_path = manifest_store._blob_path(blob_sha)
    blob_path.chmod(0o600)
    blob_path.write_bytes(b"{\"tampered\":true}")
    with pytest.raises(ValueError, match="digest mismatch"):
        manifest_store.get_json(blob_sha)

    await engine.dispose()


# ============================================================================
# Item 2: No-op refresh and invalidation skip for settled inactive absent targets
# ============================================================================

@pytest.mark.asyncio
async def test_item2_inactive_absent_targets_issue_zero_updates_across_vast_colab_gcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.remote_execution import colab_proxy_bridge, targets
    from services.remote_execution.contracts import ExecutionTargetInventoryResponse

    engine, factory = await _make_db(tmp_path, "item2.db")
    old_ts = (datetime.utcnow() - timedelta(hours=2)).isoformat()

    def _absent_row(tid: str, provider: str, instance_id: str, error: str, *, dismissed: bool = False) -> ExecutionTarget:
        meta: dict[str, Any] = {
            "inventory": {"status": "complete", "present": False, "running": False, "checked_at": old_ts},
        }
        if dismissed:
            meta["dismissed_from_list"] = True
        return ExecutionTarget(
            id=tid,
            provider=provider,
            provider_instance_id=instance_id,
            active=False,
            state="inactive",
            last_error=error,
            provider_metadata=meta,
        )

    async with factory() as session:
        session.add_all([
            _absent_row("vast:100", "vast", "100", "Absent from complete owned Vast inventory"),
            _absent_row("vast:101", "vast", "101", "Absent from complete owned Vast inventory", dismissed=True),
            _absent_row("colab:m-s-old1", "colab", "m-s-old1", "Absent from complete owned Colab inventory"),
            _absent_row("gcp:us-central1-a/vm-old", "gcp", "us-central1-a/vm-old", "Absent from complete owned GCP inventory"),
            # One previously active Vast instance that just disappeared: should update once, then 0 times.
            ExecutionTarget(
                id="vast:200",
                provider="vast",
                provider_instance_id="200",
                active=True,
                state="ready",
                provider_metadata={"inventory": {"status": "complete", "present": True, "running": True, "checked_at": old_ts}},
            ),
        ])
        await session.commit()

    closed_masters: list[str] = []
    monkeypatch.setattr(
        colab_proxy_bridge.colab_control_master,
        "close_master",
        lambda ep: (closed_masters.append(ep), __import__("asyncio").sleep(0))[1],
    )

    updates: list[str] = []
    def on_sql(_conn, _cursor, statement, _params, _ctx, _execmany):
        if statement.lstrip().upper().startswith("UPDATE EXECUTION_TARGETS"):
            updates.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", on_sql)
    try:
        async with factory() as session:
            empty_vast = ExecutionTargetInventoryResponse(provider="vast", available=True, credential_configured=True, message="ok", instances=[])
            empty_colab = ExecutionTargetInventoryResponse(provider="colab", available=True, credential_configured=True, message="ok", instances=[])
            empty_gcp = ExecutionTargetInventoryResponse(provider="gcp", available=True, credential_configured=True, message="ok", instances=[])

            async def _vast_list(): return empty_vast
            async def _colab_list(): return empty_colab
            async def _gcp_list(): return empty_gcp
            monkeypatch.setattr(targets, "list_owned_instances", _vast_list)
            monkeypatch.setattr(targets, "get_provider", lambda name: SimpleNamespace(list_owned_instances=_colab_list if name == "colab" else _gcp_list))

            # First Vast refresh transitions vast:200 once (1 UPDATE), skips settled vast:100 and vast:101
            await targets._refresh_vast_targets(session)
            assert len(updates) == 1

            # Subsequent Vast/Colab/GCP refreshes issue ZERO UPDATEs on settled inactive absent rows!
            updates.clear()
            await targets._refresh_vast_targets(session)
            await targets._refresh_colab_targets(session)
            await targets._refresh_gcp_targets(session)
            assert updates == [], f"Expected 0 no-op target UPDATEs, got {len(updates)}"
            assert closed_masters == []

            # Invalidations also skip settled idle/dismissed inactive absent rows -> 0 UPDATEs!
            await targets.invalidate_vast_inventory(session)
            await targets.invalidate_colab_inventory(session)
            await targets.invalidate_gcp_inventory(session)
            assert updates == [], f"Expected 0 invalidation UPDATEs for settled absent targets, got {len(updates)}"
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", on_sql)
        await engine.dispose()


# ============================================================================
# Item 5a: Dead-target zombie reconciliation & cancelled cleanup
# ============================================================================

@pytest.mark.asyncio
async def test_item5a_dead_target_zombies_zero_ssh_and_absent_claim_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.gpu_orchestrator import GPUOrchestrator
    from services.job_control import cancel_job_lineage
    from services.remote_execution import executor

    engine, factory = await _make_db(tmp_path, "item5a.db")
    now = datetime.utcnow()
    absent_meta = {
        "inventory": {"status": "complete", "present": False, "running": False, "checked_at": now.isoformat()}
    }
    unknown_meta = {
        "inventory": {"status": "unknown", "present": None, "running": None, "checked_at": now.isoformat()}
    }

    async with factory() as session:
        session.add_all([
            ExecutionTarget(
                id="vast:dead-1", provider="vast", provider_instance_id="dead-1",
                active=False, state="inactive", leased_job_id="job-cancelled-claimed",
                provider_metadata=dict(absent_meta),
            ),
            ExecutionTarget(
                id="vast:unknown-1", provider="vast", provider_instance_id="unknown-1",
                active=False, state="inactive", leased_job_id="job-cancelled-unknown",
                provider_metadata=dict(unknown_meta),
            ),
            # 1. Historical review gate on dead target
            Job(
                id="job-review-dead", name="review-dead", model_id="protenix", mode="predict",
                params={}, status="awaiting_input", queue_status="completed",
                awaiting_input=True, awaiting_stage="review", awaiting_payload={"component_checkpoint": "chk-1"},
                execution_target_id="vast:dead-1", remote_attempt_id="11111111-1111-4111-8111-111111111111",
                nextflow_run_id="remote:11111111-1111-4111-8111-111111111111", remote_state="awaiting_input",
                output_dir=str(tmp_path / "r1"),
            ),
            # 2. Manual & auto results_available on dead target
            Job(
                id="job-manual-dead", name="manual-dead", model_id="protenix", mode="predict",
                params={"remote_result_policy": "manual"}, status="awaiting_input", queue_status="completed",
                awaiting_input=True, awaiting_stage="remote_results", awaiting_payload={},
                execution_target_id="vast:dead-1", remote_attempt_id="22222222-2222-4222-8222-222222222222",
                nextflow_run_id="remote:22222222-2222-4222-8222-222222222222", remote_state="results_available",
                output_dir=str(tmp_path / "r2"),
            ),
            Job(
                id="job-auto-dead", name="auto-dead", model_id="protenix", mode="predict",
                params={"remote_result_policy": "automatic"}, status="awaiting_input", queue_status="completed",
                awaiting_input=True, awaiting_stage="remote_results", awaiting_payload={},
                execution_target_id="vast:dead-1", remote_attempt_id="33333333-3333-4333-8333-333333333333",
                nextflow_run_id="remote:33333333-3333-4333-8333-333333333333", remote_state="results_available",
                output_dir=str(tmp_path / "r3"),
            ),
            # 3. Cancelled job with stale claim/lease on confirmed-absent dead target
            Job(
                id="job-cancelled-claimed", name="cancelled-claimed", model_id="protenix", mode="predict",
                params={}, status="cancelled", queue_status="cancelled",
                execution_target_id="vast:dead-1", remote_attempt_id="44444444-4444-4444-8444-444444444444",
                nextflow_run_id="remote:44444444-4444-4444-8444-444444444444", remote_state="running",
                output_dir=str(tmp_path / "r4"),
                provenance={"remote_execution_assignment": {
                    "policy": "vram_packing", "lease_id": "lease-dead", "execution_target_id": "vast:dead-1",
                    "root_job_id": "job-cancelled-claimed", "gpu_id": 0, "gpu_indices": [0],
                    "vram_estimate_mb": 8000, "claimed_at": now.isoformat() + "Z", "released_at": None,
                }},
            ),
            # 4. Cancelled job on target with UNKNOWN inventory (must NOT drop claim without proof)
            Job(
                id="job-cancelled-unknown", name="cancelled-unknown", model_id="protenix", mode="predict",
                params={}, status="cancelled", queue_status="cancelled",
                execution_target_id="vast:unknown-1", remote_attempt_id="55555555-5555-4555-8555-555555555555",
                nextflow_run_id="remote:55555555-5555-4555-8555-555555555555", remote_state="running",
                output_dir=str(tmp_path / "r5"),
            ),
            # 5. Queued unstarted remote job + claimless results_available job to cancel via cancel_job_lineage
            Job(
                id="job-queued-remote", name="queued-remote", model_id="protenix", mode="predict",
                params={}, status="queued", queue_status="queued",
                execution_target_id="vast:dead-1", remote_state="preparing",
                output_dir=str(tmp_path / "r6"),
            ),
            Job(
                id="job-results-to-cancel", name="results-cancel", model_id="protenix", mode="predict",
                params={"remote_result_policy": "manual"}, status="awaiting_input", queue_status="completed",
                awaiting_input=True, awaiting_stage="remote_results",
                execution_target_id="vast:dead-1", remote_attempt_id="66666666-6666-4666-8666-666666666666",
                nextflow_run_id="remote:66666666-6666-4666-8666-666666666666", remote_state="results_available",
                output_dir=str(tmp_path / "r7"),
            ),
        ])
        await session.commit()

    ssh_calls: list[str] = []
    async def poisoned_remote_status(_session, job):
        ssh_calls.append(str(job.id))
        raise executor.RemoteExecutionError("ssh unreachable")

    monkeypatch.setattr(executor, "remote_status", poisoned_remote_status)
    monkeypatch.setattr(executor, "cancel_remote_job", lambda *_a, **_kw: __import__("asyncio").sleep(0, result=False))

    # Direct reconcile_remote_job on dead review gate / results_available makes ZERO SSH calls
    async with factory() as session:
        for jid in ("job-review-dead", "job-manual-dead", "job-auto-dead"):
            j = await session.get(Job, jid)
            assert await executor.reconcile_remote_job(session, j) is False
        assert ssh_calls == []

        # Confirmed-absent cancelled job releases claim & sets remote_state=cancelled with ZERO SSH
        jc = await session.get(Job, "job-cancelled-claimed")
        assert await executor.reconcile_remote_job(session, jc) is True
        assert ssh_calls == []
        jc_after = await session.get(Job, "job-cancelled-claimed", populate_existing=True)
        t_dead = await session.get(ExecutionTarget, "vast:dead-1", populate_existing=True)
        assert jc_after.remote_state == "cancelled"
        assert t_dead.leased_job_id is None
        assert jc_after.provenance["remote_execution_assignment"]["released_at"] is not None
        assert jc_after.params["cancellation_receipt"].get("target_absent") is True

        # Negative authority check: UNKNOWN inventory target does NOT prematurely drop claim
        ju = await session.get(Job, "job-cancelled-unknown")
        await executor.reconcile_remote_job(session, ju)
        assert ssh_calls == ["job-cancelled-unknown"]
        t_unk = await session.get(ExecutionTarget, "vast:unknown-1", populate_existing=True)
        assert t_unk.leased_job_id == "job-cancelled-unknown"

        # cancel_job_lineage clears remote_state on unstarted queued & claimless results_available jobs
        await cancel_job_lineage("job-queued-remote", session)
        await cancel_job_lineage("job-results-to-cancel", session)
        assert (await session.get(Job, "job-queued-remote", populate_existing=True)).remote_state == "cancelled"
        assert (await session.get(Job, "job-results-to-cancel", populate_existing=True)).remote_state == "cancelled"

    # check_job_completions must NOT select any dead-target review gate, manual/auto dead results, or cancelled job
    reconciled_ids: list[str] = []
    orch = GPUOrchestrator(
        db_session_factory=factory,
        get_gpu_stats_fn=lambda: [],
        launch_nextflow_job_fn=lambda *_a, **_kw: None,
    )
    async def record_reconcile(rid: str):
        reconciled_ids.append(rid)
    monkeypatch.setattr(orch, "_reconcile_remote_job", record_reconcile)
    await orch.check_job_completions()
    for task in list(orch._remote_reconciliation_tasks.values()):
        await task
    assert set(reconciled_ids) == {"job-cancelled-unknown"}, f"Unexpected zombie reconciliations: {reconciled_ids}"

    await engine.dispose()


# ============================================================================
# Item 5b: Provenance bloat guards (execution_plan_approval & native_generation_manifest)
# ============================================================================

@pytest.mark.asyncio
async def test_item5b_execution_plan_approval_compaction_and_hydration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.remote_execution import bundle, manifest_store

    monkeypatch.setenv("BMS_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("BMS_INPUTS_DIR", str(tmp_path / "inputs"))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(tmp_path / "results"))
    (tmp_path / "inputs").mkdir(parents=True, exist_ok=True)
    out_dir = tmp_path / "results" / "j1"
    out_dir.mkdir(parents=True, exist_ok=True)

    # Small approval stays 100% inline unchanged
    small = {
        "approval_digest": "a" * 64,
        "plan_sha256": "b" * 64,
        "plan": {"complete": True, "metadata": {"static_components": ["stage1"]}},
        "input_identities": [],
        "input_request": {"model_id": "protenix", "mode": "predict", "params": {}, "output_dir": str(out_dir)},
    }
    assert manifest_store.compact_execution_plan_approval(small) == small

    # Huge approval (> 150 KB) gets compacted to < 16 KB while preserving SQL/stage/ONT/MD fields
    huge_identities = [
        {"source_path": f"/inputs/f_{i}.fasta", "sha256": "c" * 64, "size_bytes": 1024}
        for i in range(600)
    ]
    huge_request = {
        "model_id": "nanopore",
        "mode": "ont_plasmid_qc",
        "params": {"expected_plasmid_size": 7200, "bulk_blob": "X" * 50_000},
        "output_dir": str(out_dir),
    }
    huge_plan = {
        "schema_name": "bms.selected-plan",
        "schema_version": 1,
        "model_id": "nanopore",
        "mode": "ont_plasmid_qc",
        "plan_sha256": "d" * 64,
        "complete": True,
        "blockers": [],
        "native_parameters_json": {"out_dir": str(out_dir), "expected_plasmid_size": 7200, "huge_param": "Y" * 40_000},
        "metadata": {
            "static_components": [{"id": "qc", "resources_json": {"gpu": {"count": 0}}}],
            "dynamic_templates": [{"id": "dyn", "expansion_json": {"child_model": "molecular_dynamics"}}],
            "dependencies": [{"kind": "file", "logical_id": f"dep_{i}", "sha256": "e" * 64} for i in range(500)],
        },
    }
    huge_approval = {
        "approval_digest": "f" * 64,
        "plan_sha256": "d" * 64,
        "plan": huge_plan,
        "source_identity": {"revision": "a" * 40, "tree": "b" * 40},
        "input_identities": huge_identities,
        "input_request": huge_request,
        "deferred_preparation": [],
        "declared_expansions": [],
    }
    raw_size = len(json.dumps(huge_approval).encode("utf-8"))
    assert raw_size > 150_000

    compact = manifest_store.compact_execution_plan_approval(huge_approval)
    compact_size = len(json.dumps(compact).encode("utf-8"))
    assert compact_size < 16_000, f"Compact approval still too big: {compact_size}"
    assert "input_identities" not in compact
    assert compact["input_identities_count"] == 600
    assert compact["plan"]["native_parameters_json"]["expected_plasmid_size"] == 7200
    assert compact["plan"]["metadata"]["static_components"] == huge_plan["metadata"]["static_components"]
    assert compact["plan"]["metadata"]["dynamic_templates"] == huge_plan["metadata"]["dynamic_templates"]
    assert compact["plan"]["metadata"]["dependencies_count"] == 500

    # Hydration restores full exact plan, input_identities, and input_request
    hydrated = manifest_store.hydrate_execution_plan_approval(compact, require_inputs=True, require_plan=True)
    assert hydrated["plan"] == huge_plan
    assert hydrated["input_identities"] == huge_identities
    assert hydrated["input_request"] == huge_request

    # bundle.verify_approved_native_inputs works transparently with compacted approval
    monkeypatch.setattr("scripts.lib.portable_inputs.discover_native_input_references", lambda *_a, **_kw: huge_identities)
    fake_job = SimpleNamespace(provenance={"execution_plan_approval": compact})
    bundle.verify_approved_native_inputs(fake_job, runtime_references={})

    # Corrupting provenance blob fails closed with RemoteBundleError
    id_blob = manifest_store._blob_path(compact["input_identities_sha256"], namespace=manifest_store.PROVENANCE_STORE_NAMESPACE)
    id_blob.chmod(0o600)
    id_blob.write_bytes(b"[]")
    with pytest.raises(bundle.RemoteBundleError, match="lacks retained byte authority"):
        bundle.verify_approved_native_inputs(fake_job, runtime_references={})


@pytest.mark.asyncio
async def test_item5b_native_generation_manifest_not_inlined_and_legacy_compatible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.rfd4_proteina_results import (
        native_result_counts,
        publish_native_generation,
        read_published_generation_page,
    )

    monkeypatch.setenv("BMS_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(tmp_path / "results"))
    engine, factory = await _make_db(tmp_path, "item5b_rfd4.db")

    out_dir = tmp_path / "results" / "rfd4-job"
    native_dir = out_dir / "collected" / "rfd4_proteina"
    native_dir.mkdir(parents=True, exist_ok=True)
    pdb_file = native_dir / "design_0.pdb"
    pdb_bytes = b"ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00  0.00           C\nEND\n"
    pdb_file.write_bytes(pdb_bytes)
    pdb_sha = hashlib.sha256(pdb_bytes).hexdigest()

    manifest_payload = {
        "contract": "rfd4_proteina_v1",
        "model_id": "rfd4_proteina",
        "execution_status": "completed",
        "records": [
            {"document": "design_0.pdb", "population": "generated", "metrics": {"score": 0.91}},
            {"sequence": "ACDEFGHIKLMNPQRSTVWY", "population": "generated"},
            {"sequence": "WYVTSRQPNMLKIHGFEDCA", "population": "generated"},
        ],
        "artifacts": [{"path": "design_0.pdb", "sha256": pdb_sha, "size_bytes": len(pdb_bytes), "role": "structure"}],
        "receipt": {"generator": "rfd4_proteina"},
    }
    (native_dir / "manifest.json").write_text(json.dumps(manifest_payload), encoding="utf-8")

    async with factory() as session:
        job = Job(
            id="job-rfd4-compact",
            name="rfd4-compact",
            model_id="rfd4_proteina",
            mode="generate",
            params={},
            status="completed",
            queue_status="completed",
            retry_count=0,
            output_dir=str(out_dir),
            provenance={},
        )
        session.add(job)
        await session.flush()

        receipt = await publish_native_generation(session, job, out_dir)
        # Idempotent replay succeeds
        receipt2 = await publish_native_generation(session, job, out_dir)
        assert receipt2 == receipt
        await session.commit()

        # Verify JobArtifact.provenance does NOT inline native_generation_manifest
        index = await session.scalar(
            select(JobArtifact).where(
                JobArtifact.owner_job_id == "job-rfd4-compact",
                JobArtifact.logical_path == "collected/rfd4_proteina/manifest.json",
            )
        )
        assert index is not None
        assert "native_generation_manifest" not in index.provenance
        summary = index.provenance["native_generation_manifest_summary"]
        assert summary["record_count"] == 3
        assert summary["manifest_blob_sha256"]

        # Verify read_published_generation_page and native_result_counts work on compact row
        page = await read_published_generation_page(job, session, offset=0, limit=10)
        assert page["total"] == 3
        assert len(page["records"]) == 3
        assert await native_result_counts(session, ["job-rfd4-compact"]) == {"job-rfd4-compact": 3}

        # Verify legacy row with inline native_generation_manifest ALSO works
        session.add(
            JobArtifact(
                id="b" * 36,
                owner_job_id="job-rfd4-legacy",
                attempt=0,
                logical_path="collected/rfd4_proteina/manifest.json",
                storage_path="/legacy/manifest.json",
                sha256="0" * 64,
                bytes=10,
                media_type="application/octet-stream",
                provenance={"native_generation_manifest": {"records": [{"a": 1}, {"a": 2}]}},
            )
        )
        await session.commit()
        assert await native_result_counts(session, ["job-rfd4-compact", "job-rfd4-legacy"]) == {
            "job-rfd4-compact": 3,
            "job-rfd4-legacy": 2,
        }

    await engine.dispose()

# ============================================================================
# Staging Acceleration: trimmed source archive, lock-free parallel extract_source,
# single-stream tar-over-SSH attempt staging, and inline small runtime files
# ============================================================================

def test_staging_accel_source_archive_paths_excludes_non_worker_trees() -> None:
    from services.remote_execution import bundle

    paths = set(bundle._SOURCE_ARCHIVE_PATHS)
    assert '.' in paths
    for excluded in (
        ':(exclude,glob)artifacts/android/*.apk',
        ':(exclude)platform/api/tests',
        ':(exclude)platform/frontend',
        ':(exclude)docs',
        ':(exclude)docker',
        ':(exclude)packages',
    ):
        assert excluded in paths
    # Worker runtime trees must remain included
    for kept in ('modules', 'workflows', 'scripts', 'config', 'platform/api/tools', 'main.nf'):
        assert f':(exclude){kept}' not in paths


def test_staging_accel_extract_source_parallel_and_isolated(tmp_path: Path) -> None:
    import io
    import os
    import tarfile
    import threading
    import time
    from tools import bms_artifact_cache as ac

    incoming = tmp_path / 'cache' / 'incoming'
    incoming.mkdir(parents=True, exist_ok=True)
    tar_path = incoming / 'src.tar.gz'
    expected: dict[str, tuple[bytes, int]] = {}
    with tarfile.open(tar_path, 'w:gz') as tf:
        for i in range(40):
            rel = f'pkg_{i % 4}/file_{i:02d}.py'
            data = (f'print({i})' + chr(10)).encode('utf-8')
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))
            expected[rel] = (data, 0o644)
        sh_data = b'#!/bin/sh' + bytes([10]) + b'echo ok' + bytes([10])
        sh_info = tarfile.TarInfo(name='bin/run.sh')
        sh_info.size = len(sh_data)
        sh_info.mode = 0o755
        tf.addfile(sh_info, io.BytesIO(sh_data))
        expected['bin/run.sh'] = (sh_data, 0o755)

    raw = tar_path.read_bytes()
    item = {'sha256': hashlib.sha256(raw).hexdigest(), 'size_bytes': len(raw)}
    cache = ac.Cache(tmp_path / 'cache')
    cache.ingest(item, tar_path)

    # Pre-warm unpacked store once, then verify 2 concurrent extract_source calls
    # succeed cleanly with independent private inodes and verified manifests.
    dest_warm = tmp_path / 'warm'
    res_warm = cache.extract_source(item, dest_warm, immutable=True)
    assert res_warm['state'] == 'ready'

    results: dict[str, dict[str, Any]] = {}
    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def _worker(tag: str, dest: Path) -> None:
        try:
            barrier.wait(timeout=5)
            results[tag] = cache.extract_source(item, dest, immutable=True)
        except BaseException as exc:
            errors.append(exc)

    dest_a = tmp_path / 'attempt_a'
    dest_b = tmp_path / 'attempt_b'
    t1 = threading.Thread(target=_worker, args=('a', dest_a))
    t2 = threading.Thread(target=_worker, args=('b', dest_b))
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)
    assert not errors, errors
    assert results['a']['state'] == 'ready'
    assert results['b']['state'] == 'ready'
    assert (dest_a / '.bms-source-verified.json').is_file()
    assert (dest_b / '.bms-source-verified.json').is_file()

    for rel, (data, mode) in expected.items():
        pa = dest_a / rel
        pb = dest_b / rel
        assert pa.read_bytes() == data
        assert pb.read_bytes() == data
        assert (os.stat(pa).st_mode & 0o777) == (mode & 0o555)
        assert (os.stat(pb).st_mode & 0o777) == (mode & 0o555)
        assert os.stat(pa).st_ino != os.stat(pb).st_ino

    # Mutating one attempt must not affect the sibling attempt
    os.chmod(dest_a / 'pkg_0/file_00.py', 0o644); (dest_a / 'pkg_0/file_00.py').write_bytes(b'mutated')
    assert (dest_b / 'pkg_0/file_00.py').read_bytes() == expected['pkg_0/file_00.py'][0]


@pytest.mark.asyncio
async def test_staging_accel_single_stream_executor_and_inline_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess
    from services.remote_execution import cache as cache_mod, executor as exec_mod, transport as transport_mod
    from services.remote_execution.bundle import TransferPlan

    remote_calls: list[list[str]] = []
    rsync_calls: list[tuple[Path, str]] = []

    async def _local_run_remote(connection, argv, *, timeout=60, input_bytes=None, env=None):
        remote_calls.append(list(argv))
        proc = subprocess.run(argv, input=input_bytes, capture_output=True, check=True)
        return SimpleNamespace(stdout=proc.stdout.decode('utf-8', 'replace'), stderr=proc.stderr.decode('utf-8', 'replace'), returncode=0)

    async def _local_rsync(connection, source, destination, **kwargs):
        rsync_calls.append((Path(source), str(destination)))

    # Patch BOTH module and transport module with the same callables so identity check enables fast stream
    monkeypatch.setattr(transport_mod, 'run_remote', _local_run_remote)
    monkeypatch.setattr(transport_mod, 'rsync_to_remote', _local_rsync)
    monkeypatch.setattr(exec_mod, 'run_remote', _local_run_remote)
    monkeypatch.setattr(exec_mod, 'rsync_to_remote', _local_rsync)
    async def _noop_stage_cached(**kwargs):
        return None
    monkeypatch.setattr(cache_mod, 'stage_cached_bundle', _noop_stage_cached)

    local_attempt = tmp_path / 'local_attempt'
    (local_attempt / 'bundle').mkdir(parents=True)
    (local_attempt / 'bundle' / 'manifest.json').write_text('{"ok":true}', encoding='utf-8')
    run_sh = local_attempt / 'bundle' / 'launch.sh'
    run_sh.write_text('#!/bin/sh' + chr(10) + 'echo hi' + chr(10), encoding='utf-8')
    run_sh.chmod(0o755)

    local_in = tmp_path / 'in_small.json'
    local_in.write_text('{"seq":"ACDEF"}', encoding='utf-8')

    remote_root = tmp_path / 'remote'
    remote_attempt = str(remote_root / 'jobs/j1/attempts/a1')
    remote_source = str(remote_root / 'cache/src')
    remote_runtime = str(remote_root / 'cache/rt')
    (remote_root / 'cache/src').mkdir(parents=True)
    (remote_root / 'cache/rt').mkdir(parents=True)

    fake_bundle = SimpleNamespace(
        local_attempt_dir=local_attempt,
        remote_attempt_dir=remote_attempt,
        remote_source_dir=remote_source,
        remote_runtime_dir=remote_runtime,
        input_transfers=[
            TransferPlan(
                source=local_in,
                remote_destination=remote_attempt + '/bundle/inputs/in_small.json',
            )
        ],
    )
    fake_conn = SimpleNamespace(remote_root=str(remote_root))

    async def _noop_fence():
        return None

    await exec_mod._stage_bundle(fake_conn, fake_bundle, check_fence=_noop_fence)

    # Entire attempt + small input + symlinks delivered in ONE run_remote call, zero rsync!
    assert len(remote_calls) == 1
    assert rsync_calls == []
    staged_manifest = Path(remote_attempt) / 'bundle/manifest.json'
    staged_sh = Path(remote_attempt) / 'bundle/launch.sh'
    staged_in = Path(remote_attempt) / 'bundle/inputs/in_small.json'
    assert staged_manifest.read_text(encoding='utf-8') == '{"ok":true}'
    assert (staged_sh.stat().st_mode & 0o777) == 0o755
    assert staged_in.read_text(encoding='utf-8') == '{"seq":"ACDEF"}'
    assert (Path(remote_attempt) / 'bundle/source').is_symlink()
    assert str((Path(remote_attempt) / 'bundle/source').readlink()) == remote_source
    assert (Path(remote_attempt) / 'bundle/runtime').is_symlink()
    assert str((Path(remote_attempt) / 'bundle/runtime').readlink()) == remote_runtime
