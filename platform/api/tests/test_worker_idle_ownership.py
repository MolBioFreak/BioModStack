"""Real scratch SQLite regressions for read probes and owned statistics threads."""
from __future__ import annotations

import asyncio
import sqlite3
import threading
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import (Base, Job, MdAttemptSegment,
                      MdReconcilerLease, MdRun)
from services.md import reconcile as md
from services.md.state import create_md_run, create_replica_attempt
from test_md_reconcile import _request


@pytest_asyncio.fixture
async def store(tmp_path):
    path = tmp_path / "idle.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}", connect_args={"timeout": 0.2})
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    statements = []
    event.listen(engine.sync_engine, "before_cursor_execute",
                 lambda conn, cursor, statement, parameters, context, many: statements.append(statement))
    try:
        yield path, async_sessionmaker(engine, expire_on_commit=False), statements
    finally:
        await engine.dispose()


def _dml(statements):
    return [sql for sql in statements if sql.lstrip().split()[0].upper() in {"INSERT", "UPDATE", "DELETE", "REPLACE"}]




@pytest.mark.asyncio
@pytest.mark.parametrize("worker_kind", ["md"])
@pytest.mark.parametrize("retained", [False, True])
async def test_empty_polls_emit_no_dml_under_other_writer(store, worker_kind, retained):
    path, sessions, statements = store
    if retained:
        async with sessions() as session:
            if worker_kind == "md":
                parent = Job(id="settled", name="settled", model_id="md", mode="molecular_dynamics", params={}, status="completed")
                session.add(parent)
                await session.flush()
                run = await create_md_run(session, job=parent, normalized_request=_request())
                run.phase = "completed"
                assert await md.acquire_reconciler_lease(session, owner_id="previous-owner")
            await session.commit()
    worker = md.MdReconcilerWorker(sessions, owner_id="idle-owner")
    with sqlite3.connect(path) as writer:
        writer.execute("BEGIN IMMEDIATE")
        statements.clear()
        for _ in range(3):
            receipt = await asyncio.wait_for(worker.run_once(), 1)
            assert receipt["changes"] == [] and receipt["applied"]
        assert _dml(statements) == []
        assert writer.in_transaction
        writer.rollback()
    if retained and worker_kind == "md":
        async with sessions() as session:
            assert (await session.get(MdReconcilerLease, "md-lifecycle")).owner_id == "previous-owner"






@pytest.mark.asyncio
@pytest.mark.parametrize("terminal_run", [False, True])
async def test_md_arrival_and_terminal_segment_recovery_preserve_lease(store, terminal_run):
    _, sessions, _ = store
    worker = md.MdReconcilerWorker(sessions, owner_id="new-owner")
    assert (await worker.run_once())["change_count"] == 0
    async with sessions() as session:
        parent = Job(id="parent", name="MD", model_id="md", mode="molecular_dynamics", params={}, status="completed")
        child = Job(id="child", name="replica", model_id="md", mode="molecular_dynamics", params={}, status="completed")
        session.add_all([parent, child])
        await session.flush()
        run = await create_md_run(session, job=parent, normalized_request=_request())
        run.phase = "replicas_running"
        replica, segment = await create_replica_attempt(session, job_id=parent.id, replica_index=0, attempt=0,
            engine="gromacs", execution_plan_sha256="b" * 64, compatibility_key="c" * 64, child_job_id=child.id)
        segment_id = segment.id
        if terminal_run:
            run.phase = "completed"
        assert await md.acquire_reconciler_lease(session, owner_id="old-owner")
        await session.commit()
    with pytest.raises(RuntimeError, match="MD_RECONCILER_LEASE_UNAVAILABLE"):
        await worker.run_once()
    async with sessions() as session:
        lease = await session.get(MdReconcilerLease, "md-lifecycle")
        lease.expires_at = datetime.utcnow() - timedelta(seconds=1)
        await session.commit()
    receipt = await worker.run_once()
    assert any(change["kind"] == "segment_state" for change in receipt["changes"])
    async with sessions() as session:
        assert (await session.get(MdAttemptSegment, segment_id)).state == "completed"
        assert (await session.get(MdRun, "parent")).phase == "completed"
        assert (await session.get(MdReconcilerLease, "md-lifecycle")).owner_id == "new-owner"






