"""Tests for Slice 1+2 API: D1 policy default, job filters, bounded batch pull, chain labels, and display mmCIF."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import hashlib
from pathlib import Path
from types import SimpleNamespace

import gemmi
import httpx
import pytest
import pytest_asyncio
from fastapi import BackgroundTasks, FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, Design, ExecutionTarget, Job, get_session
from routers import job_results, jobs as jobs_router
from schemas import (
    BatchPullResultsRequest,
    ExecutionPolicy,
    JobCreate,
    JobResponse,
    JobSummaryResponse,
)
from services.chain_labels import build_display_mmcif, resolve_chain_labels
from services.remote_execution import executor as ex
from services.remote_execution.contracts import RemoteAttemptStatus


SAMPLE_MMCIF = """data_test_complex
_entry.id test_complex
loop_
_entity.id
_entity.type
1 polymer
2 polymer
loop_
_entity_poly.entity_id
_entity_poly.type
_entity_poly.pdbx_strand_id
1 polypeptide(L) A
2 polypeptide(L) B
loop_
_struct_asym.id
_struct_asym.entity_id
A 1
B 2
loop_
_atom_site.group_PDB
_atom_site.id
_atom_site.type_symbol
_atom_site.label_atom_id
_atom_site.label_alt_id
_atom_site.label_comp_id
_atom_site.label_asym_id
_atom_site.label_entity_id
_atom_site.label_seq_id
_atom_site.pdbx_PDB_ins_code
_atom_site.Cartn_x
_atom_site.Cartn_y
_atom_site.Cartn_z
_atom_site.occupancy
_atom_site.B_iso_or_equiv
_atom_site.pdbx_formal_charge
_atom_site.auth_seq_id
_atom_site.auth_asym_id
_atom_site.pdbx_PDB_model_num
ATOM 1 N N . ALA A 1 1 ? 1.000 2.000 3.000 1.00 94.20 ? 1 A 1
ATOM 2 C CA . ALA A 1 1 ? 2.000 2.000 3.000 1.00 94.20 ? 1 A 1
ATOM 3 N N . GLY B 2 1 ? 10.000 2.000 3.000 1.00 88.50 ? 1 B 1
ATOM 4 C CA . GLY B 2 1 ? 11.000 2.000 3.000 1.00 88.50 ? 1 B 1
"""

SAMPLE_SINGLE_ENTITY_MMCIF = """data_single
_entity.id 1
_entity.type polymer
loop_
_atom_site.group_PDB
_atom_site.id
_atom_site.type_symbol
_atom_site.label_atom_id
_atom_site.label_alt_id
_atom_site.label_comp_id
_atom_site.label_asym_id
_atom_site.label_entity_id
_atom_site.label_seq_id
_atom_site.pdbx_PDB_ins_code
_atom_site.Cartn_x
_atom_site.Cartn_y
_atom_site.Cartn_z
_atom_site.occupancy
_atom_site.B_iso_or_equiv
_atom_site.pdbx_formal_charge
_atom_site.auth_seq_id
_atom_site.auth_asym_id
_atom_site.pdbx_PDB_model_num
ATOM 1 C CA . ALA A 1 1 ? 1.000 2.000 3.000 1.00 91.00 ? 1 A 1
"""

SAMPLE_PDB = (
    "ATOM      1  N   ALA A   1       1.000   2.000   3.000  1.00 93.00           N\n"
    "ATOM      2  CA  ALA A   1       2.000   2.000   3.000  1.00 93.00           C\n"
    "TER\n"
    "ATOM      3  N   GLY B   1      10.000   2.000   3.000  1.00 86.00           N\n"
    "ATOM      4  CA  GLY B   1      11.000   2.000   3.000  1.00 86.00           C\n"
    "END\n"
)


@pytest_asyncio.fixture
async def api_store(tmp_path: Path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'lane_a.sqlite'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(ex, "async_session", factory)
    monkeypatch.setattr(ex, "get_data_root", lambda: tmp_path)
    yield factory
    await engine.dispose()


def _mount_app(factory) -> FastAPI:
    app = FastAPI()
    app.include_router(jobs_router.router, prefix="/api/jobs")

    async def _override_session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[jobs_router.get_session] = _override_session
    return app


def _make_remote_job(
    job_id: str,
    *,
    remote_state: str = "results_available",
    status: str = "awaiting_input",
    queue_status: str = "completed",
    batch_id: str | None = None,
    params: dict | None = None,
    created_at: datetime | None = None,
) -> Job:
    attempt_id = f"attempt-{job_id}"
    job = Job(
        id=job_id,
        name=f"job-{job_id}",
        model_id="protenix",
        mode="complex",
        params=dict(params or {}),
        status=status,
        queue_status=queue_status,
        batch_id=batch_id,
        execution_target_id="target-1",
        execution_source_revision="a" * 40,
        execution_source_tree="b" * 40,
        execution_bundle_sha256="c" * 64,
        nextflow_run_id=f"remote:{attempt_id}",
        remote_attempt_id=attempt_id,
        remote_state=remote_state,
        awaiting_input=remote_state in {"results_available", "result_pull_failed"},
        awaiting_stage="remote_results" if remote_state in {"results_available", "result_pull_failed"} else None,
        created_at=created_at or datetime(2026, 12, 1, 12, 0, 0),
    )
    if remote_state in {"results_available", "result_pull_failed"}:
        job.awaiting_payload = ex._pull_identity(job)
        job.provenance = {
            "remote_execution_receipt": {
                "remote_attempt_dir": f"/fixture/{attempt_id}",
                "result_manifest_sha256": "d" * 64,
                "state": "succeeded",
                "exit_code": 0,
            }
        }
    return job


# ---------------------------------------------------------------------------
# D1: New-job automatic default vs strictly fail-closed legacy rows
# ---------------------------------------------------------------------------


def test_d1_execution_policy_new_job_default_and_legacy_fail_closed():
    assert ExecutionPolicy().remote_result_policy == "automatic"
    created_req = JobCreate(name="new-job", model_id="boltz2", mode="predict", params={"sequence": "ACDEFG"})
    assert created_req.execution_policy.remote_result_policy == "automatic"
    explicit_manual = JobCreate(
        name="manual-job",
        model_id="boltz2",
        mode="predict",
        params={"sequence": "ACDEFG"},
        execution_policy={"remote_result_policy": "manual"},
    )
    assert explicit_manual.execution_policy.remote_result_policy == "manual"

    # Legacy/missing/malformed params MUST fail closed to manual.
    for legacy_params in (None, {}, {"sequence": "ACDE"}, {"remote_result_policy": None}, {"remote_result_policy": "manual"}, {"remote_result_policy": "AUTOMATIC"}):
        assert ExecutionPolicy.from_params(legacy_params).remote_result_policy == "manual"
    assert ExecutionPolicy.from_params({"remote_result_policy": "automatic"}).remote_result_policy == "automatic"

    # automatic_result_return_enabled remains fail-closed on legacy rows.
    legacy_job = SimpleNamespace(params={})
    manual_job = SimpleNamespace(params={"remote_result_policy": "manual"})
    auto_job = SimpleNamespace(params={"remote_result_policy": "automatic"})
    assert ex.automatic_result_return_enabled(legacy_job) is False
    assert ex.automatic_result_return_enabled(manual_job) is False
    assert ex.automatic_result_return_enabled(auto_job) is True

    # JobSummaryResponse and JobResponse fail closed when reading legacy rows.
    summary = JobSummaryResponse(id="s1", name="legacy", status="completed", model_id="boltz2", mode="predict")
    assert summary.execution_policy.remote_result_policy == "manual"
    orm_legacy = Job(id="j-legacy", name="legacy", status="completed", model_id="boltz2", mode="predict", params={})
    assert JobResponse.model_validate(orm_legacy).execution_policy.remote_result_policy == "manual"


# ---------------------------------------------------------------------------
# Slice 1: GET /api/jobs remote_state and batch_id query filters
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_jobs_list_remote_state_and_batch_id_filters(api_store):
    base_time = datetime(2026, 12, 1, 10, 0, 0)
    async with api_store() as session:
        session.add_all([
            _make_remote_job(
                "j-ready",
                remote_state="results_available",
                batch_id="batch-alpha",
                params={"batch_id": "batch-alpha"},
                created_at=base_time + timedelta(seconds=1),
            ),
            _make_remote_job(
                "j-failed-pull",
                remote_state="result_pull_failed",
                batch_id=None,
                params={"batch_id": "batch-params-only"},
                created_at=base_time + timedelta(seconds=2),
            ),
            _make_remote_job(
                "j-ingested",
                remote_state="ingested",
                status="completed",
                queue_status="completed",
                batch_id="batch-alpha",
                params={"remote_result_policy": "automatic"},
                created_at=base_time + timedelta(seconds=3),
            ),
            Job(
                id="j-local",
                name="local-job",
                model_id="boltz2",
                mode="predict",
                status="completed",
                queue_status="completed",
                batch_id="batch-beta",
                params={},
                created_at=base_time + timedelta(seconds=4),
            ),
        ])
        await session.commit()

    app = _mount_app(api_store)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        r1 = await client.get("/api/jobs", params={"remote_state": "results_available"})
        assert r1.status_code == 200
        assert r1.json()["total"] == 1
        assert [j["id"] for j in r1.json()["jobs"]] == ["j-ready"]

        r2 = await client.get("/api/jobs", params={"remote_state": "results_available,result_pull_failed", "summary": "true"})
        assert r2.status_code == 200
        assert r2.json()["total"] == 2
        assert {j["id"] for j in r2.json()["jobs"]} == {"j-ready", "j-failed-pull"}
        # Legacy rows without remote_result_policy still fail closed in summary mode.
        assert all(j["execution_policy"] == {"remote_result_policy": "manual"} for j in r2.json()["jobs"])

        r3 = await client.get("/api/jobs", params={"batch_id": "batch-alpha"})
        assert r3.status_code == 200
        assert r3.json()["total"] == 2
        assert {j["id"] for j in r3.json()["jobs"]} == {"j-ready", "j-ingested"}

        r4 = await client.get("/api/jobs", params={"batch_id": "batch-params-only", "summary": "true"})
        assert r4.status_code == 200
        assert r4.json()["total"] == 1
        assert [j["id"] for j in r4.json()["jobs"]] == ["j-failed-pull"]

        r5 = await client.get("/api/jobs", params={"remote_state": "results_available", "batch_id": "batch-alpha"})
        assert r5.status_code == 200
        assert r5.json()["total"] == 1
        assert [j["id"] for j in r5.json()["jobs"]] == ["j-ready"]


# ---------------------------------------------------------------------------
# Slice 1: Bounded-concurrency POST /api/jobs/batch-pull-results
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_batch_pull_results_bounded_semaphore_idempotency_and_classification(api_store, monkeypatch):
    async with api_store() as session:
        session.add(
            ExecutionTarget(
                id="target-1",
                provider="vast",
                provider_instance_id="inst-1",
                leased_job_id=None,
            )
        )
        ready_ids = [f"ready-{i}" for i in range(6)]
        for idx, jid in enumerate(ready_ids):
            session.add(_make_remote_job(jid, remote_state="results_available" if idx < 5 else "result_pull_failed"))
        session.add(_make_remote_job("already-ingested", remote_state="ingested", status="completed", queue_status="completed"))
        session.add(_make_remote_job("still-running", remote_state="running", status="running", queue_status="running"))
        session.add(Job(id="local-only", name="local", model_id="boltz2", mode="predict", status="completed", queue_status="completed", params={}))
        await session.commit()

    in_flight = 0
    max_observed = 0
    pulled_jobs: list[str] = []
    sessions_opened = 0
    active_sessions = 0
    max_active_sessions = 0

    class _TrackedSessionCtx:
        def __init__(self, inner):
            self._inner = inner

        async def __aenter__(self):
            nonlocal sessions_opened, active_sessions, max_active_sessions
            sessions_opened += 1
            active_sessions += 1
            max_active_sessions = max(max_active_sessions, active_sessions)
            return await self._inner.__aenter__()

        async def __aexit__(self, exc_type, exc, tb):
            nonlocal active_sessions
            try:
                return await self._inner.__aexit__(exc_type, exc, tb)
            finally:
                active_sessions -= 1

    monkeypatch.setattr(ex, "async_session", lambda: _TrackedSessionCtx(api_store()))

    async def fake_proof(_session, _job, *_):
        nonlocal in_flight, max_observed
        in_flight += 1
        max_observed = max(max_observed, in_flight)
        try:
            await asyncio.sleep(0.04)
        finally:
            in_flight -= 1

    async def fake_status(_session, job):
        now = datetime(2026, 12, 1, 12, 5, 0)
        return RemoteAttemptStatus(
            job_id=str(job.id),
            attempt_id=str(job.remote_attempt_id),
            state="succeeded",
            exit_code=0,
            started_at=now,
            completed_at=now,
            result_manifest_sha256="d" * 64,
            quiescent=True,
        )

    async def fake_collect(*_):
        return SimpleNamespace(artifacts=[]), "/unused"

    async def fake_finalize(session, job, *_):
        pulled_jobs.append(str(job.id))
        await ex._publish_remote_transition(
            session,
            job,
            {"status": "completed", "queue_status": "completed", "remote_state": "ingested"},
            require_lease=False,
        )

    monkeypatch.setattr(ex, "_prove_pull_endpoint", fake_proof)
    monkeypatch.setattr(ex, "remote_status", fake_status)
    monkeypatch.setattr(ex, "collect_remote_results", fake_collect)
    monkeypatch.setattr(ex, "_finalize_pulled_results", fake_finalize)

    # First verify direct handler scheduling: single coordinator task + in-flight idempotency.
    bg_first = BackgroundTasks()
    bg_dup = BackgroundTasks()
    async with api_store() as session:
        first_resp = await job_results.batch_pull_remote_job_results(
            BatchPullResultsRequest(
                job_ids=[
                    *ready_ids,
                    "ready-0",  # duplicate should be deduplicated
                    "already-ingested",
                    "still-running",
                    "local-only",
                    "does-not-exist",
                ],
                max_concurrency=2,
            ),
            bg_first,
            session,
        )
        assert first_resp.max_concurrency == 2
        assert first_resp.accepted == ready_ids
        skipped_map = {item.job_id: item for item in first_resp.skipped}
        assert set(skipped_map) == {"already-ingested", "still-running", "local-only"}
        assert skipped_map["already-ingested"].remote_state == "ingested"
        assert skipped_map["still-running"].remote_state == "running"
        assert skipped_map["local-only"].remote_state is None
        assert [(e.job_id, e.reason) for e in first_resp.errors] == [("does-not-exist", "Job not found")]
        # MUST schedule a SINGLE coordinator background task.
        assert len(bg_first.tasks) == 1

        # Second immediate call while pulls are reserved/in-flight is idempotent.
        dup_resp = await job_results.batch_pull_remote_job_results(
            BatchPullResultsRequest(job_ids=ready_ids, max_concurrency=2),
            bg_dup,
            session,
        )
        assert dup_resp.accepted == []
        assert len(dup_resp.skipped) == len(ready_ids)
        assert all(item.remote_state == "returning" for item in dup_resp.skipped)
        assert len(bg_dup.tasks) == 0

    # Execute the single coordinator background task and verify semaphore bound == 2.
    await bg_first()
    assert sorted(pulled_jobs) == sorted(ready_ids)
    assert max_observed == 2
    assert sessions_opened == len(ready_ids)
    assert max_active_sessions == 2
    assert active_sessions == 0

    # Verify HTTP endpoint validation and post-ingestion idempotency.
    app = _mount_app(api_store)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        bad_low = await client.post("/api/jobs/batch-pull-results", json={"job_ids": ready_ids, "max_concurrency": 0})
        assert bad_low.status_code == 422
        bad_high = await client.post("/api/jobs/batch-pull-results", json={"job_ids": ready_ids, "max_concurrency": 5})
        assert bad_high.status_code == 422

        replay = await client.post("/api/jobs/batch-pull-results", json={"job_ids": [*ready_ids, "missing-id"]})
        assert replay.status_code == 202
        body = replay.json()
        assert body["max_concurrency"] == 3
        assert body["accepted"] == []
        assert {item["job_id"] for item in body["skipped"]} == set(ready_ids)
        assert all(item["remote_state"] == "ingested" for item in body["skipped"])
        assert body["errors"] == [{"job_id": "missing-id", "reason": "Job not found"}]


# ---------------------------------------------------------------------------
# Slice 2: Persisted chain display labels & gemmi display mmCIF export
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chain_labels_patch_persistence_resolution_and_summary_parity(api_store):
    original_components = [
        {"id": "A", "type": "protein", "name": "MyoVBa_GTD", "sequence": "ACDEFGHIK"},
        {"id": "B", "type": "protein", "name": "Rab11a", "sequence": "LMNPQRSTV"},
    ]
    async with api_store() as session:
        session.add(
            Job(
                id="job-labels",
                name="complex-run",
                model_id="protenix",
                mode="complex",
                status="completed",
                queue_status="completed",
                params={
                    "sequence": "ACDEFGHIK",
                    "complex_components": original_components,
                    "core_protein_scientific_contract": 1,
                },
            )
        )
        await session.commit()

    app = _mount_app(api_store)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Default resolution from complex_components on both JobResponse and JobSummaryResponse.
        detail_before = await client.get("/api/jobs/job-labels")
        assert detail_before.status_code == 200
        assert detail_before.json()["chain_labels"] == {"A": "MyoVBa_GTD", "B": "Rab11a"}

        summary_before = await client.get("/api/jobs", params={"summary": "true"})
        assert summary_before.status_code == 200
        etag_before = summary_before.headers["etag"]
        assert summary_before.json()["jobs"][0]["chain_labels"] == {"A": "MyoVBa_GTD", "B": "Rab11a"}

        # PATCH trims names, persists to job.params['chain_labels'], and merges over complex_components.
        patched = await client.patch(
            "/api/jobs/job-labels/chain-labels",
            json={"chain_labels": {"A": "  Myo5b GTD (WT)  ", "C": "Mg2+ Cofactor"}},
        )
        assert patched.status_code == 200
        assert patched.json() == {
            "job_id": "job-labels",
            "chain_labels": {"A": "Myo5b GTD (WT)", "B": "Rab11a", "C": "Mg2+ Cofactor"},
        }

        # Scientific params remain untouched in DB.
        async with api_store() as session:
            stored = await session.get(Job, "job-labels")
            assert stored.params["chain_labels"] == {"A": "Myo5b GTD (WT)", "C": "Mg2+ Cofactor"}
            assert stored.params["complex_components"] == original_components
            assert stored.params["sequence"] == "ACDEFGHIK"
            assert stored.params["core_protein_scientific_contract"] == 1

        # Summary ETag invalidates and reflects updated labels.
        summary_after = await client.get("/api/jobs", params={"summary": "true"}, headers={"If-None-Match": etag_before})
        assert summary_after.status_code == 200
        assert summary_after.headers["etag"] != etag_before
        assert summary_after.json()["jobs"][0]["chain_labels"] == {
            "A": "Myo5b GTD (WT)",
            "B": "Rab11a",
            "C": "Mg2+ Cofactor",
        }

        # Empty string removes override (reverts A to complex_components name, removes C).
        cleared = await client.patch(
            "/api/jobs/job-labels/chain-labels",
            json={"chain_labels": {"A": "", "C": "   "}},
        )
        assert cleared.status_code == 200
        assert cleared.json() == {
            "job_id": "job-labels",
            "chain_labels": {"A": "MyoVBa_GTD", "B": "Rab11a"},
        }

        # Validation errors: >120 chars, control chars, bad chain ID, unknown job.
        assert (await client.patch("/api/jobs/job-labels/chain-labels", json={"chain_labels": {"A": "x" * 121}})).status_code == 422
        assert (await client.patch("/api/jobs/job-labels/chain-labels", json={"chain_labels": {"A": "bad\nlabel"}})).status_code == 422
        assert (await client.patch("/api/jobs/job-labels/chain-labels", json={"chain_labels": {"bad chain!": "ok"}})).status_code == 422
        assert (await client.patch("/api/jobs/missing-job/chain-labels", json={"chain_labels": {"A": "ok"}})).status_code == 404


@pytest.mark.asyncio
async def test_display_cif_populates_entity_description_without_modifying_on_disk_files(api_store, tmp_path: Path):
    cif_path = tmp_path / "pred_complex.cif"
    cif_path.write_text(SAMPLE_MMCIF, encoding="utf-8")
    cif_sha_before = hashlib.sha256(cif_path.read_bytes()).hexdigest()

    pdb_path = tmp_path / "pred_complex.pdb"
    pdb_path.write_text(SAMPLE_PDB, encoding="utf-8")
    pdb_sha_before = hashlib.sha256(pdb_path.read_bytes()).hexdigest()

    async with api_store() as session:
        session.add(
            Job(
                id="job-cif",
                name="display-cif-job",
                model_id="protenix",
                mode="complex",
                status="completed",
                queue_status="completed",
                output_dir=str(tmp_path),
                params={
                    "complex_components": [
                        {"id": "A", "type": "protein", "name": "DefaultA", "sequence": "ACDE"},
                        {"id": "B", "type": "protein", "name": "Rab11a", "sequence": "FGHI"},
                    ],
                    "chain_labels": {"A": "Myo5b GTD (WT) #1"},
                },
            )
        )
        session.add(
            Job(
                id="job-other",
                name="other-job",
                model_id="protenix",
                mode="complex",
                status="completed",
                queue_status="completed",
                params={},
            )
        )
        session.add_all([
            Design(id="design-cif", job_id="job-cif", name="sample_0", pdb_path=str(cif_path)),
            Design(id="design-pdb", job_id="job-cif", name="sample_pdb", pdb_path=str(pdb_path)),
        ])
        await session.commit()

    app = _mount_app(api_store)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. mmCIF source: _entity.pdbx_description updated in memory, on-disk file byte-identical.
        cif_resp = await client.get("/api/jobs/job-cif/designs/design-cif/display-cif")
        assert cif_resp.status_code == 200
        assert cif_resp.headers["content-type"].startswith("chemical/x-mmcif")

        parsed_cif = gemmi.cif.read_string(cif_resp.content.decode("utf-8"))
        entity_rows = {
            gemmi.cif.as_string(row[0]): gemmi.cif.as_string(row[1])
            for row in parsed_cif.sole_block().find("_entity.", ["id", "pdbx_description"])
        }
        assert entity_rows == {"1": "Myo5b GTD (WT) #1", "2": "Rab11a"}
        assert hashlib.sha256(cif_path.read_bytes()).hexdigest() == cif_sha_before

        # 2. PDB source: converted in memory to mmCIF with _entity.pdbx_description, on-disk PDB byte-identical.
        pdb_resp = await client.get("/api/jobs/job-cif/designs/design-pdb/display-cif")
        assert pdb_resp.status_code == 200
        assert pdb_resp.headers["content-type"].startswith("chemical/x-mmcif")

        parsed_pdb_cif = gemmi.cif.read_string(pdb_resp.content.decode("utf-8"))
        pdb_entity_descs = {
            gemmi.cif.as_string(row[0]): gemmi.cif.as_string(row[1])
            for row in parsed_pdb_cif.sole_block().find("_entity.", ["id", "pdbx_description"])
        }
        assert set(pdb_entity_descs.values()) == {"Myo5b GTD (WT) #1", "Rab11a"}
        assert hashlib.sha256(pdb_path.read_bytes()).hexdigest() == pdb_sha_before

        # 3. Cross-job ownership check & missing design return 404.
        assert (await client.get("/api/jobs/job-other/designs/design-cif/display-cif")).status_code == 404
        assert (await client.get("/api/jobs/job-cif/designs/missing-design/display-cif")).status_code == 404


def test_build_display_mmcif_handles_scalar_entity_pairs_and_copy_ids():
    labels = resolve_chain_labels({
        "complex_components": [
            {"type": "protein", "name": "Homodimer", "count": 2, "copy_ids": ["A", "B"]},
            {"type": "ligand", "name": "GTP", "id": "C"},
        ],
        "chain_labels": {"B": "Chain B Override"},
    })
    assert labels == {"A": "Homodimer", "B": "Chain B Override", "C": "GTP"}

    out = build_display_mmcif(SAMPLE_SINGLE_ENTITY_MMCIF.encode("utf-8"), {"A": "Single Chain 'Alpha'"})
    parsed = gemmi.cif.read_string(out.decode("utf-8"))
    rows = list(parsed.sole_block().find("_entity.", ["id", "pdbx_description"]))
    assert len(rows) == 1
    assert gemmi.cif.as_string(rows[0][0]) == "1"
    assert gemmi.cif.as_string(rows[0][1]) == "Single Chain 'Alpha'"
