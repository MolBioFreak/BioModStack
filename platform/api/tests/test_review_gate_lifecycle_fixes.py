from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

import database as db
from services.gpu_orchestrator import _reconcile_terminal_history_without_process
from services.stage_review import (
    close_review_gate,
    has_stage_gate,
    load_review_gate_snapshot,
    write_gate_snapshot,
)


def test_gate_snapshot_is_scoped_by_job_id_and_does_not_leak_to_resumed_child(tmp_path: Path):
    shared_out = tmp_path / "shared_run"
    shared_out.mkdir(parents=True)
    parent = SimpleNamespace(
        id="parent-job-1",
        status="awaiting_input",
        output_dir=str(shared_out),
        child_output_dir=None,
        awaiting_input=True,
        awaiting_stage="post_rfantibody",
        awaiting_payload={"stage": "post_rfantibody", "candidate_dir": str(shared_out)},
    )
    write_gate_snapshot(parent)
    assert has_stage_gate(parent) is True
    stage_p, payload_p = load_review_gate_snapshot(str(shared_out), "post_rfantibody", job_id="parent-job-1")
    assert stage_p == "post_rfantibody" and payload_p

    child = SimpleNamespace(
        id="resumed-child-2",
        status="running",
        output_dir=str(shared_out),
        child_output_dir=None,
        awaiting_input=False,
        awaiting_stage="post_rfantibody",
        awaiting_payload={},
    )
    assert has_stage_gate(child) is False
    stage_c, payload_c = load_review_gate_snapshot(str(shared_out), "post_rfantibody", job_id="resumed-child-2")
    assert stage_c is None and payload_c == {}


def test_close_review_gate_transitions_local_gate_and_preserves_saved_filter_sets(tmp_path: Path):
    out = tmp_path / "run1"
    out.mkdir(parents=True)
    saved_sets = [{"id": "set-1", "name": "Top hits", "design_ids": ["d1"]}]
    job = SimpleNamespace(
        id="job-review-1",
        status="awaiting_input",
        queue_status="completed",
        output_dir=str(out),
        child_output_dir=None,
        awaiting_input=True,
        awaiting_stage="post_fampnn",
        awaiting_payload={"stage": "post_fampnn", "review_filter_sets": saved_sets},
        current_stage="post_fampnn",
        stage_progress="review",
        saved_selection_sets=None,
        completed_at=None,
    )
    write_gate_snapshot(job)
    assert (out / "gates" / "gate_post_fampnn.json").exists()
    assert close_review_gate(job) is True
    assert job.status == "completed"
    assert job.queue_status == "completed"
    assert job.awaiting_input is False
    assert job.awaiting_stage is None
    assert job.awaiting_payload == {}
    assert job.current_stage == "Complete"
    assert job.completed_at is not None
    assert job.saved_selection_sets == saved_sets
    assert not (out / "gates" / "gate_post_fampnn.json").exists()
    assert not (out / "gates" / "gate_post_fampnn_job-review-1.json").exists()
    assert has_stage_gate(job) is False


def test_close_review_gate_never_clobbers_remote_results_or_component_checkpoints():
    remote_job = SimpleNamespace(
        id="rem-1", status="awaiting_input", queue_status="completed",
        output_dir=None, child_output_dir=None, awaiting_input=True,
        awaiting_stage="remote_results", awaiting_payload={"remote_state": "results_available"},
        current_stage="remote_results", stage_progress=None, saved_selection_sets=None, completed_at=None,
    )
    assert close_review_gate(remote_job) is False
    assert remote_job.status == "awaiting_input" and remote_job.awaiting_input is True

    ckpt_job = SimpleNamespace(
        id="ckpt-1", status="awaiting_input", queue_status="completed",
        output_dir=None, child_output_dir=None, awaiting_input=True,
        awaiting_stage="post_fampnn", awaiting_payload={"component_checkpoint": {"checkpoint_id": "c1"}},
        current_stage="post_fampnn", stage_progress=None, saved_selection_sets=None, completed_at=None,
    )
    assert close_review_gate(ckpt_job) is False
    assert ckpt_job.status == "awaiting_input" and ckpt_job.awaiting_input is True


def test_reconcile_terminal_history_never_produces_split_brain_awaiting_input():
    job = SimpleNamespace(
        id="split-1", name="split-1", status="running", queue_status="running",
        paused=False, assigned_gpu=0, assigned_gpus=[0], error_message=None,
        completed_at=None, awaiting_input=False, awaiting_stage=None, awaiting_payload={},
        current_stage="protenix", stage_progress="1/1",
    )
    # Even if a stale gate_present flag were passed with no awaiting_stage, OK history completes cleanly.
    assert _reconcile_terminal_history_without_process(
        job, history_status="OK", gate_present=True, age_seconds=120, stale_fail_after_seconds=300,
    ) is True
    assert job.status == "completed"
    assert job.queue_status == "completed"
    assert job.awaiting_input is False
    assert job.awaiting_stage is None

    # With a real stage gate, both status and awaiting_input stay consistent.
    gated = SimpleNamespace(
        id="gated-1", name="gated-1", status="running", queue_status="running",
        paused=False, assigned_gpu=0, assigned_gpus=[0], error_message=None,
        completed_at=None, awaiting_input=False, awaiting_stage="post_rfantibody", awaiting_payload={},
        current_stage="rfantibody", stage_progress="1/1",
    )
    assert _reconcile_terminal_history_without_process(
        gated, history_status="OK", gate_present=True, age_seconds=120, stale_fail_after_seconds=300,
    ) is True
    assert gated.status == "awaiting_input"
    assert gated.awaiting_input is True
    assert gated.current_stage == "post_rfantibody"


@pytest.mark.asyncio
async def test_result_state_integrity_repairs_split_brain_awaiting_input_row(tmp_path: Path):
    from services.result_state_integrity import repair_result_state
    eng = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'bms.db'}")
    sf = sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)
        out_dir = tmp_path / "sb_out"
        out_dir.mkdir(parents=True)
        pdb = out_dir / "d1.pdb"
        pdb.write_text("ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00 90.00           C" + chr(10) + "END" + chr(10))
        async with sf() as s:
            s.add(db.Job(
                id="sb-1", name="sb-1", model_id="protenix", mode="complex", params={},
                output_dir=str(out_dir),
                status="awaiting_input", queue_status="completed",
                awaiting_input=False, awaiting_stage=None, awaiting_payload={},
                current_stage="Complete",
            ))
            s.add(db.Design(id="d-1", job_id="sb-1", name="d1", pdb_path=str(pdb)))
            s.add(db.Job(
                id="sb-2", name="sb-2", model_id="protenix", mode="complex", params={},
                status="awaiting_input", queue_status="completed",
                awaiting_input=False, awaiting_stage=None, awaiting_payload={},
                current_stage="Complete",
            ))
            await s.commit()
        async with sf() as s:
            report = await repair_result_state(s, apply=True)
            codes = {getattr(c, 'record_id'): c.code for c in report.changes}
            assert codes.get("sb-1") == "split_brain_awaiting_input"
            assert codes.get("sb-2") == "split_brain_awaiting_input"
        async with sf() as s:
            fixed1 = await s.get(db.Job, "sb-1")
            assert fixed1.status == "completed" and fixed1.awaiting_input is False
            fixed2 = await s.get(db.Job, "sb-2")
            assert fixed2.status == "failed" and fixed2.awaiting_input is False
    finally:
        await eng.dispose()


@pytest.mark.asyncio
async def test_create_resumed_job_closes_parent_review_gate(tmp_path: Path, monkeypatch):
    from services import job_submission as js_mod
    monkeypatch.setattr(js_mod, "get_results_dir", lambda: tmp_path)
    eng = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'resume.db'}")
    sf = sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    out = tmp_path / "parent_out"
    out.mkdir(parents=True)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)
        async with sf() as s:
            parent = db.Job(
                id="parent-rev-1", name="parent-rev", model_id="boltz2", mode="predict",
                params={"sequence": "ACDEFGHIKLMNPQRSTVWY"},
                status="awaiting_input", queue_status="completed",
                awaiting_input=True, awaiting_stage="post_fampnn",
                awaiting_payload={"stage": "post_fampnn", "candidate_dir": str(out)},
                current_stage="post_fampnn", output_dir=str(out),
            )
            write_gate_snapshot(parent)
            s.add(parent)
            await s.commit()
        async with sf() as s:
            parent = await s.get(db.Job, "parent-rev-1")
            res = await js_mod.create_resumed_job(
                parent, "parent-rev-1", s, "_continued", {}, "fampnn", False,
                False, False, None, None, None, lambda jid, prov: prov,
            )
            assert res["new_job_id"]
        async with sf() as s:
            refreshed = await s.get(db.Job, "parent-rev-1")
            assert refreshed.status == "completed"
            assert refreshed.queue_status == "completed"
            assert refreshed.awaiting_input is False
            assert refreshed.awaiting_stage is None
            assert refreshed.awaiting_payload == {}
            assert len(refreshed.decision_history or []) == 1
            assert not (out / "gates" / "gate_post_fampnn.json").exists()
    finally:
        await eng.dispose()
