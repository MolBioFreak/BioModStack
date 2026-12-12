"""Comprehensive API & service tests for Project Job Cards, Templates, Queue, Multi-Owner Dispatch, Unqueue, Save-from-Job, Setup Import, and Project Hub Index (C1-C8 & C11)."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import (
    Base as CoreBase,
    ConformationalMappingRequest,
    ConformationalMappingSource,
    ExecutionTarget,
    Job,
    MdRun,
    ProjectJobCard,
    ensure_project_job_cards_tables,
    get_session,
)
from experiment_database import get_experiment_session
from experiment_models import (
    ExperimentAggregateHead,
    ExperimentBase,
    ExperimentExternalEntityReceipt,
    ExperimentResource,
    ExperimentRevision,
    ExperimentWorkflowSetupContext,
)
from md_test_helpers import GROMACS_SIF_SHA256, ONE_AKI_FIXTURE, ONE_AKI_SHA256, _catalog, _intent_payload
from molbio_models import MolBioBase
from molbio_ngs_models import MolBioNGSBase
from routers import conformational_mapping as cm_router
from routers import molecular_dynamics as md_router
from routers import project_job_cards as pjc_router
from services import job_submission
from services import project_job_cards as pjc_service
from services.conformational_mapping import submission as cm_submission
from services.job_control import visible_job_clause
from services.md import launch_contract, native_launch
from services.project_hub import get_project_hub_payload, get_projects_summary_counts

API_DIR = Path(__file__).resolve().parents[1]

MINIMAL_MMCIF = b"""data_minimal
_entry.id minimal
loop_
_entity.id
_entity.type
1 polymer
loop_
_struct_asym.id
_struct_asym.entity_id
ASYM_A 1
_entity_poly.entity_id 1
_entity_poly.type 'polypeptide(L)'
_entity_poly.pdbx_seq_one_letter_code_can AG
loop_
_entity_poly_seq.entity_id
_entity_poly_seq.num
_entity_poly_seq.mon_id
_entity_poly_seq.hetero
1 1 ALA n
1 2 GLY n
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
_atom_site.auth_seq_id
_atom_site.auth_comp_id
_atom_site.auth_asym_id
_atom_site.auth_atom_id
_atom_site.pdbx_PDB_model_num
ATOM 1 N N . ALA ASYM_A 1 1 ? 0 0 0 1.00 10.00 10 ALA A N 1
ATOM 2 C CA . ALA ASYM_A 1 1 ? 1 0 0 1.00 10.00 10 ALA A CA 1
ATOM 3 C C . ALA ASYM_A 1 1 ? 2 0 0 1.00 10.00 10 ALA A C 1
ATOM 4 O O . ALA ASYM_A 1 1 ? 3 0 0 1.00 10.00 10 ALA A O 1
ATOM 5 N N . GLY ASYM_A 1 2 ? 4 0 0 1.00 10.00 11 GLY A N 1
ATOM 6 C CA . GLY ASYM_A 1 2 ? 5 0 0 1.00 10.00 11 GLY A CA 1
ATOM 7 C C . GLY ASYM_A 1 2 ? 6 0 0 1.00 10.00 11 GLY A C 1
ATOM 8 O O . GLY ASYM_A 1 2 ? 7 0 0 1.00 10.00 11 GLY A O 1
"""


def _enable_fk(engine):
    @event.listens_for(engine.sync_engine, "connect")
    def _pragma(dbapi_connection, _record):
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.close()


async def _seed_project(
    exp_session: AsyncSession,
    *,
    project_id: str,
    name: str = "Test Project",
    project_scope: str = "global",
) -> None:
    rev_id = f"rev-{uuid.uuid4().hex[:10]}"
    payload = {"schema": "bms.project.v2", "name": name, "status": "active", "project_scope": project_scope}
    exp_session.add(ExperimentResource(id=project_id, kind="workspace", workspace_id=None, lifecycle_owner_id=None))
    await exp_session.flush()
    exp_session.add(ExperimentResource(id=rev_id, kind="revision", workspace_id=project_id, lifecycle_owner_id=project_id))
    await exp_session.flush()
    exp_session.add(
        ExperimentRevision(
            resource_id=rev_id,
            subject_id=project_id,
            revision_number=1,
            parent_revision_id=None,
            schema_name="bms.project.v2",
            schema_version="2.0",
            canonical_payload=json.dumps(payload, sort_keys=True),
            payload_sha256=hashlib.sha256(rev_id.encode()).hexdigest(),
            dependency_graph_sha256="0" * 64,
            provenance_json="{}",
        )
    )
    await exp_session.flush()
    exp_session.add(
        ExperimentAggregateHead(
            aggregate_id=project_id,
            aggregate_kind="workspace",
            workspace_id=project_id,
            parent_id=None,
            current_revision_id=rev_id,
            head_generation=1,
            lifecycle_state="active",
            display_name=name,
            description="",
        )
    )
    await exp_session.commit()


async def _make_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    e_core = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'core.db'}")
    e_exp = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'experiments.db'}")
    e_mol = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'molbio.db'}")
    e_ngs = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'molbio_ngs.db'}")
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

    core_sf = async_sessionmaker(e_core, class_=AsyncSession, expire_on_commit=False)
    exp_sf = async_sessionmaker(e_exp, class_=AsyncSession, expire_on_commit=False)
    mol_sf = async_sessionmaker(e_mol, class_=AsyncSession, expire_on_commit=False)
    ngs_sf = async_sessionmaker(e_ngs, class_=AsyncSession, expire_on_commit=False)

    results_dir = tmp_path / "bms_results"
    results_dir.mkdir(parents=True, exist_ok=True)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("BMS_RESULTS_DIR", str(results_dir))
    monkeypatch.setenv("BMS_DATA", str(data_dir))
    monkeypatch.setattr(job_submission, "get_results_dir", lambda: results_dir)
    monkeypatch.setattr(cm_router, "get_results_dir", lambda: results_dir)
    monkeypatch.setattr(pjc_service, "get_gpu_stats", lambda: [])

    app = FastAPI()
    app.include_router(pjc_router.router)

    async def _override_core():
        async with core_sf() as s:
            yield s

    async def _override_exp():
        async with exp_sf() as s:
            yield s

    app.dependency_overrides[get_session] = _override_core
    app.dependency_overrides[get_experiment_session] = _override_exp

    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://testserver")
    return {
        "engines": (e_core, e_exp, e_mol, e_ngs),
        "core_sf": core_sf,
        "exp_sf": exp_sf,
        "mol_sf": mol_sf,
        "ngs_sf": ngs_sf,
        "client": client,
        "results_dir": results_dir,
        "data_dir": data_dir,
    }


async def _teardown_env(env: dict):
    await env["client"].aclose()
    for eng in env["engines"]:
        await eng.dispose()


def _esmfold_card_body(
    name: str = "ESMFold Ubiquitin",
    *,
    card_state: str = "staged",
    execution_target_id: str | None = None,
    pinned_gpu: int | None = None,
) -> dict:
    seq = "MQIFVKTLTGKTITLEVEPSDTIENVKAKIQDKEGIPPDQQRLIFAGKQLEDGRTLSDYNIQKESTLHLVLRLRGG"
    sub = {
        "name": name,
        "model_id": "esmfold2",
        "mode": "predict",
        "params": {"sequence": seq},
        "execution_target_id": execution_target_id,
        "execution_policy": {"remote_result_policy": "manual"},
        "pinned_gpu": pinned_gpu,
    }
    return {
        "name": name,
        "card_state": card_state,
        "payload_kind": "core_job",
        "model_id": "esmfold2",
        "mode": "predict",
        "native_route": "/submit?template=structure_prediction&pred_method=esmfold2",
        "editor_state": {"sequence": seq, "job_name": name, "native_job_request": copy.deepcopy(sub)},
        "submission_payload": sub,
        "execution_target_id": execution_target_id,
        "execution_policy": {"remote_result_policy": "manual"},
        "pinned_gpu": pinned_gpu,
    }


def _seed_ready_remote_target(target_id: str = "vast:ready-1") -> ExecutionTarget:
    now = datetime.utcnow()
    return ExecutionTarget(
        id=target_id,
        provider="vast",
        provider_instance_id="1001",
        name="RTX 5090 Worker",
        state="ready",
        active=True,
        host="10.0.0.10",
        port=22,
        username="root",
        remote_root="/workspace/bms",
        host_key_sha256="a" * 64,
        capabilities={"gpu_name": "RTX 5090", "gpu_count": 1, "gpu_vram_mb": 32607},
        provider_metadata={
            "inventory": {
                "present": True,
                "running": True,
                "status": "complete",
                "checked_at": now.isoformat(),
            },
            "setup": {"phase": "ready"},
        },
        last_seen_at=now,
        activated_at=now,
        created_at=now,
        updated_at=now,
    )


# =============================================================================
# C1: CRUD, Cloning, Reorder, Placement Sync, Validation, Zero Jobs Created
# =============================================================================

@pytest.mark.asyncio
async def test_c1_crud_clone_reorder_placement_sync_and_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = await _make_env(tmp_path, monkeypatch)
    try:
        async with env["exp_sf"]() as s_exp:
            await _seed_project(s_exp, project_id="proj-1", name="Alpha Project")
            await _seed_project(s_exp, project_id="proj-local", name="Local MolBio", project_scope="ngs_molbio_local")
        client = env["client"]

        # Reject invalid native_route (open redirect / external scheme)
        bad = _esmfold_card_body("Bad Route")
        bad["native_route"] = "//evil.example/submit"
        assert (await client.post("/api/projects/proj-1/job-cards", json=bad)).status_code == 422
        bad["native_route"] = "https://evil.example/submit"
        assert (await client.post("/api/projects/proj-1/job-cards", json=bad)).status_code == 422

        # Reject ngs_molbio_local project compute mutations
        assert (await client.post("/api/projects/proj-local/job-cards", json=_esmfold_card_body("No"))).status_code == 422

        # Incomplete draft permitted with is_ready=False, cannot be staged
        incomplete = {
            "name": "Incomplete Draft",
            "card_state": "draft",
            "payload_kind": "md_intent",
            "model_id": "molecular_dynamics",
            "mode": "simulate",
            "submission_payload": {"name": "Incomplete Draft"},
        }
        r_inc = await client.post("/api/projects/proj-1/job-cards", json=incomplete)
        assert r_inc.status_code == 201
        inc_card = r_inc.json()
        assert inc_card["is_ready"] is False
        assert inc_card["card_state"] == "draft"
        assert (await client.patch(f"/api/projects/proj-1/job-cards/{inc_card['id']}", json={"card_state": "staged"})).status_code == 422

        # Create 2 staged cards + 1 template
        r1 = await client.post("/api/projects/proj-1/job-cards", json=_esmfold_card_body("Card A", card_state="staged", pinned_gpu=0))
        r2 = await client.post("/api/projects/proj-1/job-cards", json=_esmfold_card_body("Card B", card_state="staged", pinned_gpu=1))
        assert r1.status_code == 201 and r2.status_code == 201
        c1, c2 = r1.json(), r2.json()
        assert c1["queue_position"] == 0 and c2["queue_position"] == 1
        assert c1["effective_state"] == "staged" and c1["can_unqueue"] is False
        assert any(f["key"] == "sequence" for f in c1["settings_summary"])

        # Global template creation + cloning from template and from card
        tpl_body = _esmfold_card_body("Global ESM Template", card_state="template")
        tpl_body["global_template"] = True
        r_tpl = await client.post("/api/projects/proj-1/job-cards", json=tpl_body)
        assert r_tpl.status_code == 201
        tpl = r_tpl.json()
        assert tpl["project_id"] is None and tpl["card_state"] == "template"

        r_clone = await client.post("/api/projects/proj-1/job-cards", json={
            "from_template_id": tpl["id"],
            "name": "Card C from Template",
            "card_state": "staged",
        })
        assert r_clone.status_code == 201
        c3 = r_clone.json()
        assert c3["source_template_id"] == tpl["id"]
        assert c3["queue_position"] == 2

        # Reorder staged cards: C, A, B -> dense 0, 1, 2
        r_reord = await client.post("/api/projects/proj-1/job-cards/reorder", json={"card_ids": [c3["id"], c1["id"], c2["id"]]})
        assert r_reord.status_code == 200
        reordered = r_reord.json()
        assert [(x["id"], x["queue_position"]) for x in reordered] == [(c3["id"], 0), (c1["id"], 1), (c2["id"], 2)]

        # Inline placement update syncs into submission_payload and editor_state
        r_patch = await client.patch(
            f"/api/projects/proj-1/job-cards/{c1['id']}",
            json={
                "execution_target_id": "vast:ready-1",
                "execution_policy": {"remote_result_policy": "automatic"},
            },
        )
        assert r_patch.status_code == 200
        patched = r_patch.json()
        assert patched["execution_target_id"] == "vast:ready-1"
        assert patched["pinned_gpu"] is None
        assert patched["submission_payload"]["execution_target_id"] == "vast:ready-1"
        assert patched["submission_payload"]["execution_policy"]["remote_result_policy"] == "automatic"
        assert patched["editor_state"]["execution_target_id"] == "vast:ready-1"
        assert patched["editor_state"]["native_job_request"]["execution_target_id"] == "vast:ready-1"

        # Delete card row and verify re-densified queue_position + zero Jobs created
        r_del = await client.delete(f"/api/projects/proj-1/job-cards/{c1['id']}")
        assert r_del.status_code == 200 and r_del.json() == {"deleted": True, "card_id": c1["id"]}
        assert (await client.get(f"/api/projects/proj-1/job-cards/{c1['id']}")).status_code == 404

        r_list = await client.get("/api/projects/proj-1/job-cards")
        assert r_list.status_code == 200
        staged_after = [c for c in r_list.json()["cards"] if c["card_state"] == "staged"]
        assert [(c["id"], c["queue_position"]) for c in staged_after] == [(c3["id"], 0), (c2["id"], 1)]

        async with env["core_sf"]() as s_core:
            job_count = await s_core.scalar(select(func.count(Job.id)))
            assert job_count == 0
    finally:
        await _teardown_env(env)


# =============================================================================
# C2: Live Status Projection, Active Edit Lock (409), ON DELETE SET NULL, Re-dispatch History
# =============================================================================

@pytest.mark.asyncio
async def test_c2_live_status_projection_lock_and_on_delete_set_null(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = await _make_env(tmp_path, monkeypatch)
    try:
        async with env["exp_sf"]() as s_exp:
            await _seed_project(s_exp, project_id="proj-2")
        client = env["client"]

        c = (await client.post("/api/projects/proj-2/job-cards", json=_esmfold_card_body("Projected Card", card_state="staged"))).json()
        d = (await client.post("/api/projects/proj-2/job-cards/dispatch", json={"card_ids": [c["id"]]})).json()
        job_id = d["submitted"][0]["job_id"]

        # Queued -> effective_state=queued, can_unqueue=True, payload edit blocked (409)
        g1 = (await client.get(f"/api/projects/proj-2/job-cards/{c['id']}")).json()
        assert g1["effective_state"] == "queued" and g1["can_unqueue"] is True and g1["last_run_status"] is None
        assert (await client.patch(f"/api/projects/proj-2/job-cards/{c['id']}", json={"model_id": "boltz2"})).status_code == 409
        assert (await client.patch(f"/api/projects/proj-2/job-cards/{c['id']}", json={"execution_target_id": "vast:x"})).status_code == 409

        # Preparing -> effective_state=preparing, can_unqueue=False
        async with env["core_sf"]() as s_core:
            job = await s_core.get(Job, job_id)
            job.queue_status = "preparing"
            await s_core.commit()
        g2 = (await client.get(f"/api/projects/proj-2/job-cards/{c['id']}")).json()
        assert g2["effective_state"] == "preparing" and g2["can_unqueue"] is False

        # Running -> effective_state=running, can_unqueue=False
        async with env["core_sf"]() as s_core:
            job = await s_core.get(Job, job_id)
            job.status = "running"
            job.queue_status = "running"
            job.started_at = datetime.utcnow()
            await s_core.commit()
        g3 = (await client.get(f"/api/projects/proj-2/job-cards/{c['id']}")).json()
        assert g3["effective_state"] == "running" and g3["can_unqueue"] is False

        # Completed -> effective_state falls back to card_state ('staged'), last_run_status='completed', open_href='/designs/...'
        async with env["core_sf"]() as s_core:
            job = await s_core.get(Job, job_id)
            job.status = "completed"
            job.queue_status = "completed"
            job.completed_at = datetime.utcnow()
            await s_core.commit()
        g4 = (await client.get(f"/api/projects/proj-2/job-cards/{c['id']}")).json()
        assert g4["effective_state"] == "staged"
        assert g4["last_run_status"] == "completed"
        assert g4["can_unqueue"] is False
        assert g4["active_job"]["open_href"] == f"/designs/{job_id}"

        # Re-dispatch terminal card -> archives prior job_id in run_history_job_ids
        d2 = (await client.post(
            "/api/projects/proj-2/job-cards/dispatch",
            json={"card_ids": [c["id"]]},
            headers={"Idempotency-Key": "rerun-1"},
        )).json()
        job_id_2 = d2["submitted"][0]["job_id"]
        assert job_id_2 != job_id
        g5 = (await client.get(f"/api/projects/proj-2/job-cards/{c['id']}")).json()
        assert g5["active_job_id"] == job_id_2
        assert g5["run_history_job_ids"] == [job_id]

        # Deleting Job row triggers ON DELETE SET NULL on ProjectJobCard.active_job_id
        async with env["core_sf"]() as s_core:
            j2 = await s_core.get(Job, job_id_2)
            await s_core.delete(j2)
            await s_core.commit()
        g6 = (await client.get(f"/api/projects/proj-2/job-cards/{c['id']}")).json()
        assert g6["active_job_id"] is None
        assert g6["active_job"] is None
        assert g6["effective_state"] == "staged"

        # Deleting card never deletes historical Job
        assert (await client.delete(f"/api/projects/proj-2/job-cards/{c['id']}")).status_code == 200
        async with env["core_sf"]() as s_core:
            assert await s_core.get(Job, job_id) is not None
    finally:
        await _teardown_env(env)


# =============================================================================
# C3: Empty Selector 422, Remote Unapproved/Stale 409, Approved 200, Local Direct, Idempotency
# =============================================================================

@pytest.mark.asyncio
async def test_c3_dispatch_guards_remote_approval_and_idempotency(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = await _make_env(tmp_path, monkeypatch)
    try:
        async with env["exp_sf"]() as s_exp:
            await _seed_project(s_exp, project_id="proj-3")
        async with env["core_sf"]() as s_core:
            s_core.add(_seed_ready_remote_target("vast:ready-1"))
            await s_core.commit()
        from component_runtime import SourceIdentity
        from services.remote_execution import bundle as remote_bundle
        _src = SourceIdentity("a" * 40, "b" * 40)
        monkeypatch.setattr(SourceIdentity, "from_checkout", classmethod(lambda cls, *_a, **_kw: _src))
        monkeypatch.setattr(remote_bundle, "current_source_identity", lambda: (_src.revision, _src.tree))

        client = env["client"]

        # Empty selector rejected with 422 (no blind dispatch-all)
        assert (await client.post("/api/projects/proj-3/job-cards/dispatch/preview", json={})).status_code == 422
        assert (await client.post("/api/projects/proj-3/job-cards/dispatch", json={})).status_code == 422
        assert (await client.post("/api/projects/proj-3/job-cards/dispatch", json={"card_ids": []})).status_code == 422

        # Create remote card and local card
        c_rem = (await client.post(
            "/api/projects/proj-3/job-cards",
            json=_esmfold_card_body("Remote Fold", card_state="staged", execution_target_id="vast:ready-1"),
        )).json()
        c_loc = (await client.post(
            "/api/projects/proj-3/job-cards",
            json=_esmfold_card_body("Local Fold", card_state="staged"),
        )).json()

        # Remote preview returns approval_digest and requires_approval=True
        prev_resp = await client.post("/api/projects/proj-3/job-cards/dispatch/preview", json={"card_ids": [c_rem["id"]]})
        assert prev_resp.status_code == 200
        prev = prev_resp.json()
        assert prev["requires_approval"] is True and prev["all_admissible"] is True, prev
        digest = prev["cards"][0]["approval_digest"]
        assert isinstance(digest, str) and len(digest) == 64

        # Unapproved remote dispatch -> 409 REMOTE_APPROVAL_REQUIRED with preview, zero Jobs created
        r_unapp = await client.post("/api/projects/proj-3/job-cards/dispatch", json={"card_ids": [c_rem["id"]]})
        assert r_unapp.status_code == 409
        detail = r_unapp.json()["detail"]
        assert detail["code"] == "REMOTE_APPROVAL_REQUIRED"
        assert detail["preview"]["cards"][0]["approval_digest"] == digest

        # Stale digest -> 409 REMOTE_APPROVAL_REQUIRED
        r_stale = await client.post(
            "/api/projects/proj-3/job-cards/dispatch",
            json={"card_ids": [c_rem["id"]], "approvals": {c_rem["id"]: "0" * 64}},
        )
        assert r_stale.status_code == 409
        assert r_stale.json()["detail"]["code"] == "REMOTE_APPROVAL_REQUIRED"

        # Pre-validation blocks entire batch before Job #1 when one card is incomplete
        inc = (await client.post("/api/projects/proj-3/job-cards", json={
            "name": "Broken Draft", "card_state": "draft", "payload_kind": "md_intent",
            "model_id": "molecular_dynamics", "mode": "simulate", "submission_payload": {"name": "Broken"},
        })).json()
        r_preval = await client.post("/api/projects/proj-3/job-cards/dispatch", json={"card_ids": [c_loc["id"], inc["id"]]})
        assert r_preval.status_code == 422
        async with env["core_sf"]() as s_core:
            assert await s_core.scalar(select(func.count(Job.id))) == 0

        # Approved remote dispatch -> 200 creates real Job bound to remote target
        r_app = await client.post(
            "/api/projects/proj-3/job-cards/dispatch",
            json={"card_ids": [c_rem["id"]], "approvals": {c_rem["id"]: digest}},
            headers={"Idempotency-Key": "remote-batch-1"},
        )
        assert r_app.status_code == 200
        rem_res = r_app.json()
        assert len(rem_res["submitted"]) == 1 and rem_res["failed"] == []
        assert rem_res["submitted"][0]["execution_target_id"] == "vast:ready-1"

        # Idempotency replay with same key + same body -> identical response, no duplicate Job
        r_replay = await client.post(
            "/api/projects/proj-3/job-cards/dispatch",
            json={"card_ids": [c_rem["id"]], "approvals": {c_rem["id"]: digest}},
            headers={"Idempotency-Key": "remote-batch-1"},
        )
        assert r_replay.status_code == 200
        assert r_replay.json() == rem_res

        # Idempotency conflict with same key + different body -> 409
        r_conflict = await client.post(
            "/api/projects/proj-3/job-cards/dispatch",
            json={"card_ids": [c_loc["id"]]},
            headers={"Idempotency-Key": "remote-batch-1"},
        )
        assert r_conflict.status_code == 409
        assert r_conflict.json()["detail"]["code"] == "IDEMPOTENCY_CONFLICT"

        # Already-active card without replay key -> 409 CARD_ALREADY_ACTIVE
        r_active = await client.post("/api/projects/proj-3/job-cards/dispatch", json={"card_ids": [c_rem["id"]]})
        assert r_active.status_code == 409
        assert r_active.json()["detail"]["code"] == "CARD_ALREADY_ACTIVE"

        # Local direct dispatch succeeds without any approval
        r_loc = await client.post("/api/projects/proj-3/job-cards/dispatch", json={"card_ids": [c_loc["id"]]})
        assert r_loc.status_code == 200
        assert len(r_loc.json()["submitted"]) == 1
        assert r_loc.json()["submitted"][0]["execution_target_id"] is None
    finally:
        await _teardown_env(env)


# =============================================================================
# C4, C5, C6: Multi-Owner (Core + MD + CM) Dispatch Order, Unqueue & Guards, Save-as-Card
# =============================================================================

def _prepare_md_and_cm_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[dict, dict, ConformationalMappingSource]:
    # Explicitly enable the experimental MD workflow gate so clean CI/empty-HOME runs do not depend on host config.
    monkeypatch.setenv("BMS_FEATURE_MOLECULAR_DYNAMICS", "1")
    # MD catalog + runtime identity + starting structure upload
    cat = _catalog()
    monkeypatch.setattr(md_router, "get_chemistry_catalog", lambda: cat)
    monkeypatch.setattr(native_launch, "get_chemistry_catalog", lambda: cat)
    monkeypatch.setattr(launch_contract, "get_chemistry_catalog", lambda: cat)
    monkeypatch.setattr(
        launch_contract,
        "_bound_engine_runtime_identity",
        lambda: {"image_name": "gromacs-md-2026.2.sif", "sif_sha256": GROMACS_SIF_SHA256},
    )
    md_intent = _intent_payload(cat, profile_id="gmx_amber99sb_ildn_tip3p_smoke_v1")
    md_intent["name"] = "MD 1AKI Smoke"

    # Patch MD resolve_source for our fixture upload ID
    from services.md import starting_structures
    orig_resolve = starting_structures.resolve_source

    async def _fake_resolve(source_ref, session):
        if source_ref.kind == "upload" and source_ref.id == md_intent["source_ref"]["id"]:
            return starting_structures.ResolvedStartingStructure(
                source_ref=source_ref, path=ONE_AKI_FIXTURE, label="1AKI.pdb"
            )
        return await orig_resolve(source_ref, session)

    monkeypatch.setattr(md_router, "resolve_source", _fake_resolve)
    monkeypatch.setattr(native_launch, "resolve_source", _fake_resolve)

    # CM external_import registered mmCIF source
    cm_root = tmp_path / "cm_sources"
    cm_root.mkdir(parents=True, exist_ok=True)
    cif_path = cm_root / "minimal.cif"
    cif_path.write_bytes(MINIMAL_MMCIF)
    cif_sha = hashlib.sha256(MINIMAL_MMCIF).hexdigest()
    cm_src = ConformationalMappingSource(
        source_id="cm-src-1",
        principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL,
        source_kind="structure_upload",
        storage_root=str(cm_root),
        relative_path="minimal.cif",
        content_sha256=cif_sha,
        size_bytes=len(MINIMAL_MMCIF),
        metadata_json={"name": "Minimal AG", "target_id": "MIN_AG"},
        immutable=True,
    )
    monkeypatch.setattr(
        cm_router,
        "_runtime_registry",
        lambda backend, **_kw: {
            "schema_name": "cm_runtime_registry",
            "schema_version": 1,
            "backend_version": "1",
            "backend_commit": "test-commit",
            "runtime_identity": "descriptor-safe-import-v1",
            "model_id": "external-import",
            "container_digest": "sha256:" + "0" * 64,
            "checkpoint_sha256": "0" * 64,
            "analysis_runtime": {"frustratometer": "disabled"},
        },
    )
    cm_req = {
        "name": "CM External Import",
        "backend": "external_import",
        "registered_artifact_ids": ["cm-src-1"],
        "ordered_seeds": [0],
        "samples_per_seed": 1,
        "feature_policy": {
            "mode": "features_disabled_control_v1",
            "protein_msa_enabled": False,
            "templates_enabled": False,
            "rna_msa_enabled": False,
        },
        "runtime_policy": {"use_default_params": True},
        "analysis_policy": cm_submission._canonical_analysis_policy(),
        "frustratometer_requiredness": "disabled",
    }
    return md_intent, cm_req, cm_src


@pytest.mark.asyncio
async def test_c4_c5_c6_multi_owner_dispatch_order_unqueue_and_save_as_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    env = await _make_env(tmp_path, monkeypatch)
    try:
        async with env["exp_sf"]() as s_exp:
            await _seed_project(s_exp, project_id="proj-multi")
        md_intent, cm_req, cm_src = _prepare_md_and_cm_offline(tmp_path, monkeypatch)
        async with env["core_sf"]() as s_core:
            s_core.add(cm_src)
            s_core.add(_seed_ready_remote_target("vast:ready-2"))
            await s_core.commit()

        client = env["client"]

        # Create 3 staged cards across all 3 owners (Core, MD, CM)
        c_core = (await client.post("/api/projects/proj-multi/job-cards", json=_esmfold_card_body("01 Core", card_state="staged"))).json()
        c_md = (await client.post("/api/projects/proj-multi/job-cards", json={
            "name": "02 MD",
            "card_state": "staged",
            "payload_kind": "md_intent",
            "model_id": "molecular_dynamics",
            "mode": "simulate",
            "native_route": "/submit?template=molecular_dynamics",
            "editor_state": {"intent": md_intent},
            "submission_payload": md_intent,
        })).json()
        c_cm = (await client.post("/api/projects/proj-multi/job-cards", json={
            "name": "03 CM",
            "card_state": "staged",
            "payload_kind": "cm_request",
            "model_id": "conformational_mapping",
            "mode": "external_import",
            "native_route": "/submit?template=conformational_mapping",
            "editor_state": {"backend": "external_import", "request": cm_req},
            "submission_payload": {"backend": "external_import", "request": cm_req},
        })).json()
        assert c_md.get("settings_summary") and c_cm.get("settings_summary"), (c_md, c_cm)

        # Reorder to CM (#0), Core (#1), MD (#2) and dispatch all three in one selective batch
        await client.post("/api/projects/proj-multi/job-cards/reorder", json={"card_ids": [c_cm["id"], c_core["id"], c_md["id"]]})
        d_resp = await client.post(
            "/api/projects/proj-multi/job-cards/dispatch",
            json={"card_ids": [c_md["id"], c_cm["id"], c_core["id"]], "batch_name": "Tri-Owner Batch"},
        )
        assert d_resp.status_code == 200, d_resp.text
        d = d_resp.json()
        assert d["failed"] == [] and len(d["submitted"]) == 3
        # Dispatch order strictly follows queue_position: CM -> Core -> MD
        assert [s["card_id"] for s in d["submitted"]] == [c_cm["id"], c_core["id"], c_md["id"]]

        cm_job_id, core_job_id, md_job_id = [s["job_id"] for s in d["submitted"]]
        async with env["core_sf"]() as s_core:
            j_cm = await s_core.get(Job, cm_job_id)
            j_core = await s_core.get(Job, core_job_id)
            j_md = await s_core.get(Job, md_job_id)
            assert j_cm.batch_id == j_core.batch_id == j_md.batch_id == d["batch_id"]
            assert j_cm.batch_name == j_core.batch_name == j_md.batch_name == "Tri-Owner Batch"
            assert j_cm.created_at < j_core.created_at < j_md.created_at
            assert await s_core.get(MdRun, md_job_id) is not None
            assert (await s_core.scalar(select(ConformationalMappingRequest).where(ConformationalMappingRequest.job_id == cm_job_id))) is not None

        # C6: Save-as-card round-trip across Core (stripping runtime keys + restoring provenance), MD, and CM
        # Inject runtime/cancellation/revision keys & provenance onto core job to verify sanitization
        async with env["core_sf"]() as s_core:
            jc = await s_core.get(Job, core_job_id)
            jc.params = {
                **dict(jc.params or {}),
                "remote_result_policy": "automatic",
                "cancellation_receipt": {"state": "requested"},
                "core_protein_scientific_contract": 1,
                "fampnn_analysis_declaration": {"foo": "bar"},
                "gpu_id": 2,
            }
            jc.provenance = {
                **dict(jc.provenance or {}),
                "sequence_design_request": {
                    "schema_version": 1,
                    "model_id": "proteinmpnn",
                    "params": {},
                },
            }
            # Also seed an internal child job to verify 422 guard
            child_job = Job(
                id=str(uuid.uuid4()),
                name="Internal Child",
                model_id="boltzgen_child",
                mode="protein_binder",
                params={},
                status="queued",
                queue_status="queued",
                parent_job_id=core_job_id,
            )
            md_replica_job = Job(
                id=str(uuid.uuid4()),
                name="MD Replica",
                model_id="molecular_dynamics",
                mode="replica",
                params={},
                status="queued",
                queue_status="queued",
            )
            s_core.add_all([child_job, md_replica_job])
            await s_core.commit()
            child_id, rep_id = child_job.id, md_replica_job.id

        # Reject internal child jobs with 422
        assert (await client.post(f"/api/jobs/{child_id}/save-as-card", json={"project_id": "proj-multi"})).status_code == 422
        assert (await client.post(f"/api/jobs/{rep_id}/save-as-card", json={"project_id": "proj-multi"})).status_code == 422

        # Save Core, MD, and CM jobs back as cards and verify preview + clean sanitization
        s_core_card = (await client.post(f"/api/jobs/{core_job_id}/save-as-card", json={"project_id": "proj-multi", "name": "Saved Core", "card_state": "staged"})).json()
        assert s_core_card["payload_kind"] == "core_job" and s_core_card["source_job_id"] == core_job_id
        core_saved_params = s_core_card["submission_payload"]["params"]
        for forbidden in ("remote_result_policy", "cancellation_receipt", "core_protein_scientific_contract", "fampnn_analysis_declaration", "gpu_id"):
            assert forbidden not in core_saved_params
        assert s_core_card["submission_payload"]["sequence_design"]["model_id"] == "proteinmpnn"
        assert (await client.post("/api/projects/proj-multi/job-cards/dispatch/preview", json={"card_ids": [s_core_card["id"]]})).json()["all_admissible"] is True

        s_md_card = (await client.post(f"/api/jobs/{md_job_id}/save-as-card", json={"project_id": "proj-multi", "name": "Saved MD", "card_state": "staged"})).json()
        assert s_md_card["payload_kind"] == "md_intent" and s_md_card["source_job_id"] == md_job_id
        assert (await client.post("/api/projects/proj-multi/job-cards/dispatch/preview", json={"card_ids": [s_md_card["id"]]})).json()["all_admissible"] is True

        s_cm_card = (await client.post(f"/api/jobs/{cm_job_id}/save-as-card", json={"project_id": "proj-multi", "name": "Saved CM", "card_state": "staged"})).json()
        assert s_cm_card["payload_kind"] == "cm_request" and s_cm_card["source_job_id"] == cm_job_id
        assert (await client.post("/api/projects/proj-multi/job-cards/dispatch/preview", json={"card_ids": [s_cm_card["id"]]})).json()["all_admissible"] is True

        # Clean up the synthetic child before testing local core unqueue
        async with env["core_sf"]() as s_core:
            ch = await s_core.get(Job, child_id)
            await s_core.delete(ch)
            await s_core.commit()

        # C5: Unqueue local Core (row removed + output dir cleaned), MD (cancel_running_md_run), CM (cancel transition)
        async with env["core_sf"]() as s_core:
            core_out_dir = Path((await s_core.get(Job, core_job_id)).output_dir)
        u_core = await client.post(f"/api/projects/proj-multi/job-cards/{c_core['id']}/unqueue", json={"restore_state": "staged"})
        assert u_core.status_code == 200, u_core.text
        u_core_j = u_core.json()
        assert u_core_j["active_job_id"] is None and u_core_j["card_state"] == "staged"
        assert core_job_id not in u_core_j["run_history_job_ids"]
        async with env["core_sf"]() as s_core:
            assert await s_core.get(Job, core_job_id) is None
        assert not core_out_dir.exists()

        u_md = await client.post(f"/api/projects/proj-multi/job-cards/{c_md['id']}/unqueue", json={"restore_state": "draft"})
        assert u_md.status_code == 200, u_md.text
        assert u_md.json()["active_job_id"] is None and u_md.json()["card_state"] == "draft"
        assert md_job_id not in u_md.json()["run_history_job_ids"]
        async with env["core_sf"]() as s_core:
            assert (await s_core.get(MdRun, md_job_id)).phase == "cancelled"
            assert (await s_core.get(Job, md_job_id)).status == "cancelled"

        u_cm = await client.post(f"/api/projects/proj-multi/job-cards/{c_cm['id']}/unqueue", json={"restore_state": "staged"})
        assert u_cm.status_code == 200, u_cm.text
        assert u_cm.json()["active_job_id"] is None and cm_job_id not in u_cm.json()["run_history_job_ids"]
        async with env["core_sf"]() as s_core:
            cm_rec = await s_core.scalar(select(ConformationalMappingRequest).where(ConformationalMappingRequest.job_id == cm_job_id))
            assert cm_rec.status == "cancelled"
            assert (await s_core.get(Job, cm_job_id)).status == "cancelled"

        # by_model_id dispatch with target override (Local) dispatches only staged esmfold2 cards
        d_by_type = await client.post(
            "/api/projects/proj-multi/job-cards/dispatch",
            json={"by_model_id": "esmfold2", "by_mode": "predict", "override_target": True, "execution_target_id": None},
        )
        assert d_by_type.status_code == 200
        assert len(d_by_type.json()["submitted"]) == 2  # c_core + s_core_card
    finally:
        await _teardown_env(env)


@pytest.mark.asyncio
async def test_c5_unqueue_remote_hidden_custody_and_409_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = await _make_env(tmp_path, monkeypatch)
    try:
        async with env["exp_sf"]() as s_exp:
            await _seed_project(s_exp, project_id="proj-u")
        async with env["core_sf"]() as s_core:
            s_core.add(_seed_ready_remote_target("vast:ready-u"))
            await s_core.commit()
        from component_runtime import SourceIdentity
        from services.remote_execution import bundle as remote_bundle
        _src = SourceIdentity("a" * 40, "b" * 40)
        monkeypatch.setattr(SourceIdentity, "from_checkout", classmethod(lambda cls, *_a, **_kw: _src))
        monkeypatch.setattr(remote_bundle, "current_source_identity", lambda: (_src.revision, _src.tree))
        client = env["client"]

        # 1. Remote unstarted core_job -> unqueue retains hidden cleanup custody (permanent_delete_cleanup=True)
        c_rem = (await client.post(
            "/api/projects/proj-u/job-cards",
            json=_esmfold_card_body("Rem Unqueue", card_state="staged", execution_target_id="vast:ready-u"),
        )).json()
        prev = (await client.post("/api/projects/proj-u/job-cards/dispatch/preview", json={"card_ids": [c_rem["id"]]})).json()
        digest = prev["cards"][0]["approval_digest"]
        rem_jid = (await client.post(
            "/api/projects/proj-u/job-cards/dispatch",
            json={"card_ids": [c_rem["id"]], "approvals": {c_rem["id"]: digest}},
        )).json()["submitted"][0]["job_id"]
        u_rem = await client.post(f"/api/projects/proj-u/job-cards/{c_rem['id']}/unqueue", json={"restore_state": "staged"})
        assert u_rem.status_code == 200
        assert u_rem.json()["active_job_id"] is None and rem_jid not in u_rem.json()["run_history_job_ids"]
        async with env["core_sf"]() as s_core:
            hidden = await s_core.get(Job, rem_jid)
            assert hidden is not None
            assert hidden.status == "cancelled"
            assert (hidden.params or {}).get("permanent_delete_cleanup") is True
            # Hidden from all public readers
            assert await s_core.scalar(select(Job).where(Job.id == rem_jid, visible_job_clause())) is None

        # 2. 409 guards: preparing, running, shared remote claim, legacy lease, started child
        async def _dispatch_fresh(label: str) -> tuple[str, str]:
            card = (await client.post("/api/projects/proj-u/job-cards", json=_esmfold_card_body(label, card_state="staged"))).json()
            jid = (await client.post("/api/projects/proj-u/job-cards/dispatch", json={"card_ids": [card["id"]]})).json()["submitted"][0]["job_id"]
            return card["id"], jid

        # Guard A: preparing
        cid_prep, jid_prep = await _dispatch_fresh("Guard Preparing")
        async with env["core_sf"]() as s_core:
            j = await s_core.get(Job, jid_prep)
            j.queue_status = "preparing"
            await s_core.commit()
        assert (await client.post(f"/api/projects/proj-u/job-cards/{cid_prep}/unqueue")).status_code == 409

        # Guard B: running
        cid_run, jid_run = await _dispatch_fresh("Guard Running")
        async with env["core_sf"]() as s_core:
            j = await s_core.get(Job, jid_run)
            j.status = "running"
            j.queue_status = "running"
            j.started_at = datetime.utcnow()
            await s_core.commit()
        assert (await client.post(f"/api/projects/proj-u/job-cards/{cid_run}/unqueue")).status_code == 409

        # Guard C: outstanding shared remote claim
        cid_claim, jid_claim = await _dispatch_fresh("Guard Claim")
        async with env["core_sf"]() as s_core:
            j = await s_core.get(Job, jid_claim)
            j.execution_target_id = "vast:ready-u"
            j.provenance = {
                "remote_execution_assignment": {
                    "policy": "vram_packing",
                    "lease_id": "lease-1",
                    "execution_target_id": "vast:ready-u",
                    "root_job_id": jid_claim,
                    "released_at": None,
                }
            }
            await s_core.commit()
        assert (await client.post(f"/api/projects/proj-u/job-cards/{cid_claim}/unqueue")).status_code == 409

        # Guard D: started child job -> 409 AND restores paused=False on root
        cid_ch, jid_ch = await _dispatch_fresh("Guard Child")
        async with env["core_sf"]() as s_core:
            s_core.add(
                Job(
                    id=str(uuid.uuid4()),
                    name="Started Child",
                    model_id="fampnn_child",
                    mode="sequence_design",
                    params={},
                    status="running",
                    queue_status="running",
                    started_at=datetime.utcnow(),
                    parent_job_id=jid_ch,
                )
            )
            await s_core.commit()
        r_ch = await client.post(f"/api/projects/proj-u/job-cards/{cid_ch}/unqueue")
        assert r_ch.status_code == 409
        assert r_ch.json()["detail"]["code"] == "CHILD_JOB_ALREADY_STARTED"
        async with env["core_sf"]() as s_core:
            assert (await s_core.get(Job, jid_ch)).paused is False
    finally:
        await _teardown_env(env)


# =============================================================================
# C7 & C8: Read-Only Synthetic Scratch DBs (Setup Import + Project Hub Counts)
# =============================================================================

async def _seed_workflow_setup_context(
    exp_session: AsyncSession,
    *,
    project_id: str,
    setup_id: str,
    display_name: str,
    capability_id: str,
    setup_destination: str,
    model_id: str,
    lifecycle_state: str = "open",
    params: dict | None = None,
) -> None:
    exp_id = f"exp-{setup_id}"
    dom_id = f"dom-{setup_id}"
    wf_id = f"wf-{setup_id}"
    rev_id = f"rev-{setup_id}"
    for rid, kind, parent in (
        (exp_id, "experiment", project_id),
        (dom_id, "domain_experiment", project_id),
        (wf_id, "workflow", project_id),
        (setup_id, "workflow_setup_context", project_id),
        (rev_id, "revision", project_id),
    ):
        exp_session.add(
            ExperimentResource(
                id=rid,
                kind=kind,
                workspace_id=project_id,
                lifecycle_owner_id=parent,
            )
        )
    await exp_session.flush()
    exp_session.add(
        ExperimentRevision(
            resource_id=rev_id,
            subject_id=wf_id,
            revision_number=1,
            parent_revision_id=None,
            schema_name="bms.workflow.v1",
            schema_version="1.0",
            canonical_payload=json.dumps({"name": display_name}, sort_keys=True),
            payload_sha256=hashlib.sha256(rev_id.encode()).hexdigest(),
            dependency_graph_sha256="0" * 64,
            provenance_json="{}",
        )
    )
    await exp_session.flush()
    exp_session.add(
        ExperimentAggregateHead(
            aggregate_id=wf_id,
            aggregate_kind="workflow",
            workspace_id=project_id,
            parent_id=project_id,
            current_revision_id=rev_id,
            head_generation=1,
            lifecycle_state="active",
            display_name=display_name,
            description="",
        )
    )
    await exp_session.flush()
    draft_payload = {
        "editor_state": {"system_name": display_name},
        "native_job_request": {
            "name": display_name,
            "model_id": model_id,
            "mode": "predict" if model_id == "protenix" else "design",
            "params": params or {"sequence": "MQIFVKTLTG", "num_samples": 1},
        },
    }
    draft_json = json.dumps(draft_payload, sort_keys=True)
    contract_json = json.dumps({"capability": {"label": display_name}, "parameter_schema": {}}, sort_keys=True)
    exp_session.add(
        ExperimentWorkflowSetupContext(
            setup_context_id=setup_id,
            project_id=project_id,
            global_experiment_id=exp_id,
            domain_experiment_id=dom_id,
            workflow_id=wf_id,
            relationship_kind="primary",
            capability_id=capability_id,
            capability_contract_json=contract_json,
            capability_contract_sha256=hashlib.sha256(contract_json.encode()).hexdigest(),
            setup_destination=setup_destination,
            draft_json=draft_json,
            draft_sha256=hashlib.sha256(draft_json.encode()).hexdigest(),
            generation=1,
            validation_state="ready",
            lifecycle_state=lifecycle_state,
        )
    )


@pytest.mark.asyncio
async def test_c7_c8_live_dev_db_scratch_copy_setup_import_and_project_hub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Self-contained synthetic C7/C8 check: idempotent setup import, hub counts, and read-only experiments.db."""
    scratch_core = tmp_path / "biomodstack.db"
    scratch_exp = tmp_path / "experiments.db"
    protenix_pid = "proj-c7-protenix-batch"
    binder_pid = "proj-c7-binder-single"

    e_core = create_async_engine(f"sqlite+aiosqlite:///{scratch_core}")
    e_exp = create_async_engine(f"sqlite+aiosqlite:///{scratch_exp}")
    e_mol = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'mol.db'}")
    e_ngs = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'ngs.db'}")
    _enable_fk(e_core)
    _enable_fk(e_exp)
    try:
        async with e_core.begin() as conn:
            await conn.run_sync(CoreBase.metadata.create_all)
            await ensure_project_job_cards_tables(conn)
        async with e_exp.begin() as conn:
            await conn.run_sync(ExperimentBase.metadata.create_all)
        async with e_mol.begin() as conn:
            await conn.run_sync(MolBioBase.metadata.create_all)
        async with e_ngs.begin() as conn:
            await conn.run_sync(MolBioNGSBase.metadata.create_all)

        core_sf = async_sessionmaker(e_core, class_=AsyncSession, expire_on_commit=False)
        exp_sf = async_sessionmaker(e_exp, class_=AsyncSession, expire_on_commit=False)
        mol_sf = async_sessionmaker(e_mol, class_=AsyncSession, expire_on_commit=False)
        ngs_sf = async_sessionmaker(e_ngs, class_=AsyncSession, expire_on_commit=False)

        async with exp_sf() as s_exp:
            await _seed_project(s_exp, project_id=protenix_pid, name="Synthetic Protenix Cohort")
            await _seed_project(s_exp, project_id=binder_pid, name="Synthetic Binder Design")
            for idx in range(3):
                await _seed_workflow_setup_context(
                    s_exp,
                    project_id=protenix_pid,
                    setup_id=f"sc-protenix-open-{idx}",
                    display_name=f"Protenix Setup {idx + 1}",
                    capability_id="protein.structure_prediction.protenix_v2",
                    setup_destination="/submit?template=structure_prediction&pred_method=protenix",
                    model_id="protenix",
                    lifecycle_state="open",
                )
            await _seed_workflow_setup_context(
                s_exp,
                project_id=protenix_pid,
                setup_id="sc-protenix-submitted-0",
                display_name="Protenix Submitted Setup",
                capability_id="protein.structure_prediction.protenix_v2",
                setup_destination="/submit?template=structure_prediction&pred_method=protenix",
                model_id="protenix",
                lifecycle_state="submitted",
            )
            await _seed_workflow_setup_context(
                s_exp,
                project_id=binder_pid,
                setup_id="sc-bindcraft2-open-0",
                display_name="BindCraft2 Target Setup",
                capability_id="protein.binder_design.bindcraft2",
                setup_destination="/submit?template=binder_design&model=bindcraft2",
                model_id="bindcraft2",
                lifecycle_state="open",
                params={
                    "bindcraft2_settings": {
                        "targets": [{"name": "synthetic_target", "chains": "A"}],
                        "binder_lengths": [60, 90],
                        "number_of_final_designs": 2,
                    }
                },
            )
            await s_exp.commit()

        # Close writer connections before snapshotting experiments.db so WAL/pages are flushed
        await e_exp.dispose()
        exp_sha_before = hashlib.sha256(scratch_exp.read_bytes()).hexdigest()

        with sqlite3.connect(str(scratch_exp)) as ec:
            protenix_open_count = ec.execute(
                "SELECT COUNT(*) FROM workflow_setup_contexts WHERE project_id=? AND deleted_at IS NULL AND lifecycle_state='open'",
                (protenix_pid,),
            ).fetchone()[0]
            protenix_total = ec.execute(
                "SELECT COUNT(*) FROM workflow_setup_contexts WHERE project_id=? AND deleted_at IS NULL AND capability_id='protein.structure_prediction.protenix_v2'",
                (protenix_pid,),
            ).fetchone()[0]
            binder_open_count = ec.execute(
                "SELECT COUNT(*) FROM workflow_setup_contexts WHERE project_id=? AND deleted_at IS NULL AND lifecycle_state='open'",
                (binder_pid,),
            ).fetchone()[0]
        assert protenix_total == 4
        assert protenix_open_count == 3
        assert binder_open_count == 1

        results_dir = tmp_path / "bms_results"
        results_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(job_submission, "get_results_dir", lambda: results_dir)
        monkeypatch.setattr(pjc_service, "get_gpu_stats", lambda: [])

        # Baseline Project Hub counts before importing or dispatching cards
        async with exp_sf() as s_exp, core_sf() as s_core, ngs_sf() as s_ngs, mol_sf() as s_mol:
            base_hub_px = await get_project_hub_payload(None, s_exp, s_core, s_ngs, s_mol, project_id=protenix_pid, limit=500)
            base_counts = await get_projects_summary_counts(s_exp, s_ngs, s_mol, [protenix_pid, binder_pid], core_session=s_core)
        assert base_hub_px is not None
        base_in_silico_px = base_hub_px["counts"]["in_silico"]
        assert base_counts[protenix_pid]["job_cards"] == 0

        app = FastAPI()
        app.include_router(pjc_router.router)
        async def _ov_core():
            async with core_sf() as s: yield s
        async def _ov_exp():
            async with exp_sf() as s: yield s
        app.dependency_overrides[get_session] = _ov_core
        app.dependency_overrides[get_experiment_session] = _ov_exp

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            # Pure read-only GET surfaces unimported setups and writes zero rows
            r_get_px = await client.get(f"/api/projects/{protenix_pid}/job-cards")
            assert r_get_px.status_code == 200
            d_px = r_get_px.json()
            assert d_px["cards"] == []
            assert len(d_px["unimported_setups"]) == protenix_open_count

            r_get_bc = await client.get(f"/api/projects/{binder_pid}/job-cards")
            assert r_get_bc.status_code == 200
            assert len(r_get_bc.json()["unimported_setups"]) == binder_open_count

            # Idempotent import of Protenix setups
            imp_px_1 = (await client.post(f"/api/projects/{protenix_pid}/job-cards/import-setups", json={"card_state": "staged"})).json()
            assert imp_px_1["imported_count"] == protenix_open_count and imp_px_1["skipped_count"] == 0
            assert all(c["model_id"] == "protenix" and c["native_route"].startswith("/submit") and c["settings_summary"] for c in imp_px_1["cards"])
            imp_px_2 = (await client.post(f"/api/projects/{protenix_pid}/job-cards/import-setups", json={"card_state": "staged"})).json()
            assert imp_px_2["imported_count"] == 0 and imp_px_2["skipped_count"] == protenix_open_count

            # Idempotent import of BindCraft2 setup
            imp_bc_1 = (await client.post(f"/api/projects/{binder_pid}/job-cards/import-setups", json={"card_state": "draft"})).json()
            assert imp_bc_1["imported_count"] == 1 and imp_bc_1["skipped_count"] == 0
            assert imp_bc_1["cards"][0]["model_id"] == "bindcraft2"
            assert imp_bc_1["cards"][0]["settings_summary"]
            imp_bc_2 = (await client.post(f"/api/projects/{binder_pid}/job-cards/import-setups", json={"card_state": "draft"})).json()
            assert imp_bc_2["imported_count"] == 0 and imp_bc_2["skipped_count"] == 1

            # After importing cards (no jobs dispatched yet), pre-existing in_silico hub counts stay exact
            async with exp_sf() as s_exp, core_sf() as s_core, ngs_sf() as s_ngs, mol_sf() as s_mol:
                hub_after_imp = await get_project_hub_payload(None, s_exp, s_core, s_ngs, s_mol, project_id=protenix_pid, limit=500)
                counts_after_imp = await get_projects_summary_counts(s_exp, s_ngs, s_mol, [protenix_pid, binder_pid], core_session=s_core)
            assert hub_after_imp["counts"]["in_silico"] == base_in_silico_px
            assert hub_after_imp["counts"]["job_cards"] == protenix_open_count
            assert counts_after_imp[protenix_pid]["in_silico"] == base_counts[protenix_pid]["in_silico"]
            assert counts_after_imp[protenix_pid]["job_cards"] == protenix_open_count
            assert counts_after_imp[binder_pid]["job_cards"] == 1

            # Dispatch a card, verify visible once in Project Hub & counts, absent after unqueue
            c_new = (await client.post(f"/api/projects/{protenix_pid}/job-cards", json=_esmfold_card_body("Synthetic Hub Card", card_state="staged"))).json()
            dispatched_jid = (await client.post(f"/api/projects/{protenix_pid}/job-cards/dispatch", json={"card_ids": [c_new["id"]]})).json()["submitted"][0]["job_id"]

            async with exp_sf() as s_exp, core_sf() as s_core, ngs_sf() as s_ngs, mol_sf() as s_mol:
                hub_with_job = await get_project_hub_payload(None, s_exp, s_core, s_ngs, s_mol, project_id=protenix_pid, limit=500)
                counts_with_job = await get_projects_summary_counts(s_exp, s_ngs, s_mol, [protenix_pid], core_session=s_core)
            assert hub_with_job["counts"]["in_silico"] == base_in_silico_px + 1
            assert counts_with_job[protenix_pid]["in_silico"] == base_counts[protenix_pid]["in_silico"] + 1
            assert sum(1 for i in hub_with_job["sections"]["in_silico"] if i["id"] == dispatched_jid) == 1

            # Unqueue removes job from Project Hub & counts
            assert (await client.post(f"/api/projects/{protenix_pid}/job-cards/{c_new['id']}/unqueue")).status_code == 200
            async with exp_sf() as s_exp, core_sf() as s_core, ngs_sf() as s_ngs, mol_sf() as s_mol:
                hub_after_unq = await get_project_hub_payload(None, s_exp, s_core, s_ngs, s_mol, project_id=protenix_pid, limit=500)
                counts_after_unq = await get_projects_summary_counts(s_exp, s_ngs, s_mol, [protenix_pid], core_session=s_core)
            assert hub_after_unq["counts"]["in_silico"] == base_in_silico_px
            assert counts_after_unq[protenix_pid]["in_silico"] == base_counts[protenix_pid]["in_silico"]
            assert not any(i["id"] == dispatched_jid for i in hub_after_unq["sections"]["in_silico"])

        # experiments.db was NEVER mutated (byte-for-byte identical)
        await e_exp.dispose()
        assert hashlib.sha256(scratch_exp.read_bytes()).hexdigest() == exp_sha_before
    finally:
        await e_core.dispose()
        await e_exp.dispose()
        await e_mol.dispose()
        await e_ngs.dispose()


@pytest.mark.asyncio
async def test_c7_project_hub_deduplicates_card_job_against_external_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    env = await _make_env(tmp_path, monkeypatch)
    try:
        async with env["exp_sf"]() as s_exp:
            await _seed_project(s_exp, project_id="proj-dedup")
        client = env["client"]
        c = (await client.post("/api/projects/proj-dedup/job-cards", json=_esmfold_card_body("Dedup Fold", card_state="staged"))).json()
        jid = (await client.post("/api/projects/proj-dedup/job-cards/dispatch", json={"card_ids": [c["id"]]})).json()["submitted"][0]["job_id"]

        # Mark job completed AND add an external_entity_receipt pointing to the SAME job_id
        async with env["core_sf"]() as s_core:
            j = await s_core.get(Job, jid)
            j.status = "completed"
            j.queue_status = "completed"
            await s_core.commit()
        async with env["exp_sf"]() as s_exp:
            rcpt_id = f"rcpt-{uuid.uuid4().hex[:8]}"
            s_exp.add(ExperimentResource(id=rcpt_id, kind="external_entity_receipt", workspace_id="proj-dedup", lifecycle_owner_id="proj-dedup"))
            await s_exp.flush()
            s_exp.add(
                ExperimentExternalEntityReceipt(
                    id=rcpt_id,
                    resource_id=rcpt_id,
                    workspace_id="proj-dedup",
                    store_id="core",
                    entity_kind="job",
                    entity_id=jid,
                    generation_or_revision="1",
                    content_digest="a" * 64,
                    availability="available",
                    verification_authority="bms.core-job.esmfold2.adapter.v1",
                    acknowledgement_json=json.dumps({"job_name": "Dedup Fold"}),
                )
            )
            await s_exp.commit()

        async with env["exp_sf"]() as s_exp, env["core_sf"]() as s_core, env["ngs_sf"]() as s_ngs, env["mol_sf"]() as s_mol:
            hub = await get_project_hub_payload(None, s_exp, s_core, s_ngs, s_mol, project_id="proj-dedup")
            counts = await get_projects_summary_counts(s_exp, s_ngs, s_mol, ["proj-dedup"], core_session=s_core)
        assert hub["counts"]["in_silico"] == 1
        assert len(hub["sections"]["in_silico"]) == 1
        assert counts["proj-dedup"]["in_silico"] == 1
    finally:
        await _teardown_env(env)


# =============================================================================
# C11: Cold-Boot Read-Only Router Verification When BMS_FEATURE_PROTEIN_COMPUTE=0
# =============================================================================

def test_c11_protein_compute_disabled_read_only_router_cold_boot(tmp_path: Path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("BMS_") and k != "DATABASE_URL"}
    env.update(
        HOME=str(tmp_path),
        BMS_HOME=str(API_DIR.parents[1]),
        BMS_DATA=str(tmp_path),
        BMS_DB_PATH=str(tmp_path / "core.db"),
        BMS_EXPERIMENT_DB_PATH=str(tmp_path / "experiments.db"),
        BMS_MOLBIO_DB_PATH=str(tmp_path / "molbio.db"),
        BMS_FEATURE_PROTEIN_COMPUTE="0",
        BMS_FEATURE_NGS_ONT="0",
        BMS_FEATURE_BIOXP="0",
        BMS_FEATURE_STATS="0",
    )
    mig = subprocess.run([sys.executable, "run_migrations.py"], cwd=API_DIR, env=env, capture_output=True, text=True, timeout=90)
    assert mig.returncode == 0, mig.stdout + mig.stderr

    probe = """
import asyncio, hashlib, json
from fastapi.testclient import TestClient
import main
from experiment_database import experiment_session_factory, init_experiment_db
from experiment_models import ExperimentAggregateHead, ExperimentResource, ExperimentRevision

async def seed():
    await init_experiment_db()
    async with experiment_session_factory() as s:
        s.add(ExperimentResource(id="proj-ro", kind="workspace", workspace_id=None, lifecycle_owner_id=None))
        await s.flush()
        s.add(ExperimentResource(id="rev-ro-1", kind="revision", workspace_id="proj-ro", lifecycle_owner_id="proj-ro"))
        await s.flush()
        rev = ExperimentRevision(
            resource_id="rev-ro-1", subject_id="proj-ro", revision_number=1,
            parent_revision_id=None, schema_name="bms.project.v2", schema_version="2.0",
            canonical_payload=json.dumps({"schema": "bms.project.v2", "name": "RO Project", "status": "active"}),
            payload_sha256="a" * 64, dependency_graph_sha256="0" * 64, provenance_json="{}",
        )
        s.add(rev)
        await s.flush()
        head = ExperimentAggregateHead(
            aggregate_id="proj-ro", aggregate_kind="workspace", workspace_id="proj-ro",
            parent_id=None, current_revision_id="rev-ro-1", head_generation=1,
            lifecycle_state="active", display_name="RO Project", description="",
        )
        s.add(head)
        await s.commit()

asyncio.run(seed())
with TestClient(main.app) as client:
    h = client.get("/api/health")
    assert h.status_code == 200, h.text
    g = client.get("/api/projects/proj-ro/job-cards")
    assert g.status_code == 200, g.text
    assert g.json()["cards"] == []
    # Mutations must all be blocked (404 or 405)
    assert client.post("/api/projects/proj-ro/job-cards", json={}).status_code in {404, 405}
    assert client.patch("/api/projects/proj-ro/job-cards/any-id", json={}).status_code in {404, 405}
    assert client.delete("/api/projects/proj-ro/job-cards/any-id").status_code in {404, 405}
    assert client.post("/api/projects/proj-ro/job-cards/dispatch", json={}).status_code in {404, 405}
    assert client.post("/api/jobs/any-job/save-as-card", json={}).status_code in {404, 405}
print("C11_OK")
"""
    res = subprocess.run([sys.executable, "-c", probe], cwd=API_DIR, env=env, capture_output=True, text=True, timeout=90)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "C11_OK" in res.stdout
