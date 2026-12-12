"""Remote result-pull awaiting_input must stay live; worker commits late receipts."""
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from test_denovo_complete_terminal_project import _assert_links, _bound_terminal, _publish, _reconcile
from test_native_protein_launch_authority_regression import (  # noqa: F401
    native_core_store, native_http, policy_cache, prepared_setup,
)
from test_project_workflow_setups import setup_store  # noqa: F401


@pytest.mark.asyncio
async def test_remote_results_awaiting_input_stays_running_until_results_pulled(
        native_http, setup_store, native_core_store, tmp_path):
    from database import Job
    from experiment_models import ExperimentExternalEntityReceipt

    ids = await _bound_terminal(native_http, setup_store, native_core_store, tmp_path, "rfd4_proteina", "awaiting_input")
    async with native_core_store() as core:
        job = await core.get(Job, ids[4])
        job.awaiting_input = True
        job.awaiting_stage = "remote_results"
        job.remote_state = "results_available"
        job.completed_at = None
        await core.commit()

    from experiment_models import ExperimentRunAttempt
    from experiment_services import reconcile_run_group
    async with setup_store() as session, native_core_store() as core:
        group = await reconcile_run_group(session, core, ids[0], ids[2])
        await session.commit()
        attempt = await session.get(ExperimentRunAttempt, ids[3])
        assert group.state == "running"
        assert attempt.state == "running"
        assert attempt.terminal_receipt_json is None

    await _publish(native_core_store, ids[4], 2)
    async with native_core_store() as core:
        job = await core.get(Job, ids[4])
        job.status = "completed"
        job.awaiting_input = False
        job.awaiting_stage = None
        job.remote_state = "completed"
        job.completed_at = datetime.now(timezone.utc)
        await core.commit()

    after_pull = await _reconcile(setup_store, native_core_store, ids)
    assert after_pull[0] == "completed"
    assert after_pull[2] == "completed"
    assert after_pull[4].get("output_receipt_ids")
    assert "output_evidence" not in after_pull[4]
    await _assert_links(setup_store, ids, after_pull[4], 2)
    async with setup_store() as session:
        receipts = list(await session.scalars(select(ExperimentExternalEntityReceipt)))
        assert len(receipts) == 1


@pytest.mark.asyncio
async def test_worker_recovery_commits_late_receipts_for_terminal_groups(
        native_http, setup_store, native_core_store, tmp_path, monkeypatch):
    import worker
    from experiment_models import ExperimentExternalEntityReceipt

    ids = await _bound_terminal(native_http, setup_store, native_core_store, tmp_path, "rfd4_proteina", "failed")
    before = await _reconcile(setup_store, native_core_store, ids)
    assert before[0] == before[2] == "failed" and before[4].get("output_evidence")
    async with setup_store() as session:
        assert list(await session.scalars(select(ExperimentExternalEntityReceipt))) == []

    await _publish(native_core_store, ids[4], 2)
    monkeypatch.setattr(worker, "experiment_session_factory", setup_store)
    monkeypatch.setattr(worker, "async_session", native_core_store)
    await worker.run_launch_context_recovery_once(limit=10)

    await setup_store.kw["bind"].dispose()
    await _assert_links(setup_store, ids, None, 2)
    async with setup_store() as session:
        receipts = list(await session.scalars(select(ExperimentExternalEntityReceipt)))
        assert len(receipts) == 1
    await worker.run_launch_context_recovery_once(limit=10)
    async with setup_store() as session:
        receipts = list(await session.scalars(select(ExperimentExternalEntityReceipt)))
        assert len(receipts) == 1
