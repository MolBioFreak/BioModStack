from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base, Job, ProjectJobCard, get_session
from experiment_database import ExperimentBase, get_experiment_session
from experiment_models import (
    ExperimentAggregateHead,
    ExperimentLaunchContext,
    ExperimentResource,
    ExperimentRevision,
    ExperimentRunAttempt,
    ExperimentRunGroup,
    ExperimentWorkflowPreparation,
    ExperimentWorkflowRun,
    ExperimentWorkflowSetupContext,
)
from main import app
from molbio_database import MolBioBase, get_molbio_session
from molbio_ngs_database import MolBioNGSBase, get_molbio_ngs_session


def _ts() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _seed_project_with_direct_queued_and_running_jobs(
    core_session,
    exp_session,
) -> dict[str, str]:
    pid = f"proj-{uuid.uuid4().hex[:8]}"
    exp_id = f"exp-{uuid.uuid4().hex[:8]}"
    dom_id = f"dom-{uuid.uuid4().hex[:8]}"
    rev_id = f"rev-{uuid.uuid4().hex[:8]}"

    for rid, kind, ws in [
        (pid, "workspace", pid),
        (rev_id, "revision", pid),
        (exp_id, "experiment", pid),
        (dom_id, "domain_experiment", pid),
    ]:
        exp_session.add(ExperimentResource(id=rid, kind=kind, workspace_id=ws, lifecycle_owner_id="local", created_at=_ts()))

    exp_session.add(
        ExperimentRevision(
            resource_id=rev_id,
            subject_id=pid,
            revision_number=1,
            schema_name="bms.project.v2",
            schema_version="2",
            canonical_payload=json.dumps({"name": "Zebrafish Myosin V", "project_scope": "global"}),
            payload_sha256="a" * 64,
            dependency_graph_sha256="b" * 64,
            created_at=_ts(),
        )
    )
    exp_session.add(
        ExperimentAggregateHead(
            aggregate_id=pid,
            workspace_id=pid,
            aggregate_kind="workspace",
            display_name="Zebrafish Myosin V",
            lifecycle_state="active",
            current_revision_id=rev_id,
            head_generation=1,
            created_at=_ts(),
            updated_at=_ts(),
        )
    )
    exp_session.add(
        ExperimentAggregateHead(
            aggregate_id=exp_id,
            workspace_id=pid,
            aggregate_kind="experiment",
            parent_id=pid,
            display_name="Tranche 3A | Dimeric CC+GTD",
            lifecycle_state="active",
            current_revision_id=rev_id,
            head_generation=1,
            created_at=_ts(),
            updated_at=_ts(),
        )
    )
    exp_session.add(
        ExperimentAggregateHead(
            aggregate_id=dom_id,
            workspace_id=pid,
            aggregate_kind="domain_experiment",
            parent_id=exp_id,
            display_name="Tranche 3A Protein Domain",
            lifecycle_state="active",
            current_revision_id=rev_id,
            head_generation=1,
            created_at=_ts(),
            updated_at=_ts(),
        )
    )

    ids: dict[str, str] = {"project_id": pid, "experiment_id": exp_id}
    for key, name, status, started in [
        ("queued_job_id", "01_t3a_dimer_apo__zf_MyoVBb", "queued", None),
        ("running_job_id", "02_t3a_dimer_apo__zf_MyoVBa", "running", datetime.utcnow()),
    ]:
        jid = str(uuid.uuid4())
        wf_id = f"wf-{uuid.uuid4().hex[:8]}"
        rg_id = f"rg-{uuid.uuid4().hex[:8]}"
        wfr_id = f"wfr-{uuid.uuid4().hex[:8]}"
        prep_id = f"prep-{uuid.uuid4().hex[:8]}"
        ra_id = f"ra-{uuid.uuid4().hex[:8]}"
        lc_id = f"lc-{uuid.uuid4().hex[:8]}"
        sc_id = f"workflow-setup:{uuid.uuid4().hex[:8]}"
        src_rcpt_id = f"src-{uuid.uuid4().hex[:8]}"

        job_params = {
            "sequence": "M" + "A" * 45,
            "protenix_seeds": "101,102,103",
            "protenix_n_cycle": 10,
            "protenix_n_step": 200,
        }
        core_session.add(
            Job(
                id=jid,
                name=name,
                model_id="protenix",
                mode="predict",
                status=status,
                queue_status=status,
                batch_id="batch-t3a",
                batch_name="Tranche 3A Batch",
                params=job_params,
                started_at=started,
                assigned_gpu=0 if started else None,
            )
        )

        for rid, kind in [
            (wf_id, "workflow"),
            (rg_id, "run_group"),
            (wfr_id, "workflow_run"),
            (prep_id, "workflow_preparation"),
            (ra_id, "run_attempt"),
            (src_rcpt_id, "external_entity_receipt"),
        ]:
            exp_session.add(ExperimentResource(id=rid, kind=kind, workspace_id=pid, lifecycle_owner_id="local", created_at=_ts()))

        exp_session.add(
            ExperimentAggregateHead(
                aggregate_id=wf_id,
                workspace_id=pid,
                aggregate_kind="workflow",
                parent_id=dom_id,
                display_name="Tranche 3A | Dimeric CC+GTD — Protenix V2 structure prediction",
                lifecycle_state="active",
                current_revision_id=rev_id,
                head_generation=1,
                created_at=_ts(),
                updated_at=_ts(),
            )
        )
        exp_session.add(
            ExperimentWorkflowPreparation(
                resource_id=prep_id,
                workspace_id=pid,
                workflow_revision_id=rev_id,
                normalized_request_json="{}",
                normalized_request_sha256="b" * 64,
                scheduler_payload_json="{}",
                validation_status="passed",
                validation_receipt_json="{}",
                expected_cardinality=1,
                created_at=_ts(),
                prepared_at=_ts(),
            )
        )
        exp_session.add(
            ExperimentRunGroup(
                resource_id=rg_id,
                workspace_id=pid,
                launch_idempotency_key=f"ik-{rg_id}",
                request_sha256="e" * 64,
                state="dispatched",
                created_at=_ts(),
                updated_at=_ts(),
            )
        )
        exp_session.add(
            ExperimentWorkflowRun(
                resource_id=wfr_id,
                workspace_id=pid,
                run_group_id=rg_id,
                preparation_id=prep_id,
                node_id="node-1",
                state="dispatched",
                created_at=_ts(),
            )
        )
        exp_session.add(
            ExperimentRunAttempt(
                resource_id=ra_id,
                workspace_id=pid,
                workflow_run_id=wfr_id,
                preparation_id=prep_id,
                attempt_number=1,
                scheduler_job_id=jid,
                state="dispatched",
                created_at=_ts(),
            )
        )
        exp_session.add(
            ExperimentLaunchContext(
                launch_context_id=lc_id,
                project_id=pid,
                global_experiment_id=exp_id,
                domain_experiment_id=dom_id,
                workflow_id=wf_id,
                workflow_revision_id=rev_id,
                preparation_id=prep_id,
                run_attempt_id=ra_id,
                contract_version="1",
                source_receipt_id=src_rcpt_id,
                return_uri=f"/projects/{pid}",
                state="consumed",
                canonical_job_id=jid,
                issued_at=_ts(),
                expires_at=_ts(),
            )
        )
        exp_session.add(
            ExperimentWorkflowSetupContext(
                setup_context_id=sc_id,
                project_id=pid,
                global_experiment_id=exp_id,
                domain_experiment_id=dom_id,
                workflow_id=wf_id,
                relationship_kind="primary" if key == "queued_job_id" else "follow_up",
                capability_id="protein.structure_prediction.protenix_v2",
                capability_contract_json=json.dumps({"capability": {"label": "Protenix V2"}, "parameter_schema": {}}),
                capability_contract_sha256="c" * 64,
                setup_destination="/submit?template=structure_prediction&pred_method=protenix",
                draft_json=json.dumps({
                    "editor_state": {"system_name": name, "cohort": "tranche3a"},
                    "native_job_request": {
                        "name": name,
                        "model_id": "protenix",
                        "mode": "predict",
                        "batch_id": "batch-t3a",
                        "batch_name": "Tranche 3A Batch",
                        "params": job_params,
                    },
                }),
                draft_sha256="d" * 64,
                generation=1,
                validation_state="ready",
                lifecycle_state="submitted",
                created_at=_ts(),
                updated_at=_ts(),
                submitted_at=_ts(),
            )
        )
        ids[key] = jid

    # Also seed an unrelated foreign queued job to verify strict project scoping
    foreign_jid = str(uuid.uuid4())
    core_session.add(
        Job(
            id=foreign_jid,
            name="foreign_other_project_job",
            model_id="protenix",
            mode="predict",
            status="queued",
            queue_status="queued",
            params={"sequence": "M" + "G" * 30},
        )
    )
    ids["foreign_job_id"] = foreign_jid

    await core_session.commit()
    await exp_session.commit()
    return ids


@pytest.mark.asyncio
async def test_project_hub_and_job_cards_surface_direct_queued_jobs_and_adopt_or_recall(tmp_path):
    core_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'core.db'}")
    exp_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'exp.db'}")
    molbio_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'molbio.db'}")
    ngs_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'ngs.db'}")

    async with core_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with exp_engine.begin() as conn:
        await conn.run_sync(ExperimentBase.metadata.create_all)
    async with molbio_engine.begin() as conn:
        await conn.run_sync(MolBioBase.metadata.create_all)
    async with ngs_engine.begin() as conn:
        await conn.run_sync(MolBioNGSBase.metadata.create_all)

    core_sm = async_sessionmaker(core_engine, expire_on_commit=False)
    exp_sm = async_sessionmaker(exp_engine, expire_on_commit=False)
    molbio_sm = async_sessionmaker(molbio_engine, expire_on_commit=False)
    ngs_sm = async_sessionmaker(ngs_engine, expire_on_commit=False)

    async with core_sm() as cs, exp_sm() as es:
        ids = await _seed_project_with_direct_queued_and_running_jobs(cs, es)

    async def _ov_core():
        async with core_sm() as s:
            yield s

    async def _ov_exp():
        async with exp_sm() as s:
            yield s

    async def _ov_molbio():
        async with molbio_sm() as s:
            yield s

    async def _ov_ngs():
        async with ngs_sm() as s:
            yield s

    app.dependency_overrides[get_session] = _ov_core
    app.dependency_overrides[get_experiment_session] = _ov_exp
    app.dependency_overrides[get_molbio_session] = _ov_molbio
    app.dependency_overrides[get_molbio_ngs_session] = _ov_ngs

    try:
        pid = ids["project_id"]
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Project Hub surfaces both direct queued/running jobs AND enriched workflow_setups
            hub_resp = await client.get(f"/api/projects/{pid}/hub")
            assert hub_resp.status_code == 200
            hub = hub_resp.json()
            in_silico_by_id = {item["id"]: item for item in hub["sections"]["in_silico"]}
            assert ids["queued_job_id"] in in_silico_by_id
            assert ids["running_job_id"] in in_silico_by_id
            assert ids["foreign_job_id"] not in in_silico_by_id
            assert in_silico_by_id[ids["queued_job_id"]]["status"] == "queued"
            assert in_silico_by_id[ids["queued_job_id"]]["experiment_id"] == ids["experiment_id"]

            setups_by_label = {s["label"]: s for s in hub["project"]["workflow_setups"]}
            assert "01_t3a_dimer_apo__zf_MyoVBb" in setups_by_label
            s1 = setups_by_label["01_t3a_dimer_apo__zf_MyoVBb"]
            assert s1["experiment_name"] == "Tranche 3A | Dimeric CC+GTD"
            assert s1["batch_name"] == "Tranche 3A Batch"
            assert s1["job_id"] == ids["queued_job_id"]
            assert s1["job_status"] == "queued"
            assert s1["job_open_href"] == f"/jobs/{ids['queued_job_id']}"
            assert any(f["key"] == "sampling" for f in s1["settings_summary"])

            # 2. Job Cards endpoint surfaces both untracked active jobs with accurate recall flags
            cards_resp = await client.get(f"/api/projects/{pid}/job-cards")
            assert cards_resp.status_code == 200
            cards_body = cards_resp.json()
            assert len(cards_body["cards"]) == 0
            ext_by_id = {j["job_id"]: j for j in cards_body["external_active_jobs"]}
            assert set(ext_by_id.keys()) == {ids["queued_job_id"], ids["running_job_id"]}
            assert ext_by_id[ids["queued_job_id"]]["can_recall_to_staged"] is True
            assert ext_by_id[ids["running_job_id"]]["can_recall_to_staged"] is False

            # 3. Anti-IDOR: rejecting a foreign job_id
            bad_adopt = await client.post(
                f"/api/projects/{pid}/job-cards/adopt-active-jobs",
                json={"job_ids": [ids["foreign_job_id"]], "recall_to_staged": False},
            )
            assert bad_adopt.status_code == 404

            # 4. Recall queued + running jobs -> queued job recalled to Staged card; running job adopted live without cancelling
            recall_resp = await client.post(
                f"/api/projects/{pid}/job-cards/adopt-active-jobs",
                json={"recall_to_staged": True},
            )
            assert recall_resp.status_code == 200
            rec = recall_resp.json()
            assert rec["adopted_count"] == 2
            assert rec["recalled_count"] == 1
            assert len(rec["skipped"]) == 1
            assert rec["skipped"][0]["job_id"] == ids["running_job_id"]

            # Verify final job-cards listing: 0 external_active_jobs, 1 staged card, 1 running card
            after_resp = await client.get(f"/api/projects/{pid}/job-cards")
            assert after_resp.status_code == 200
            after = after_resp.json()
            assert after["external_active_jobs"] == []
            states_by_name = {c["name"]: c["effective_state"] for c in after["cards"]}
            assert states_by_name["01_t3a_dimer_apo__zf_MyoVBb"] == "staged"
            assert states_by_name["02_t3a_dimer_apo__zf_MyoVBa"] == "running"

            async with core_sm() as cs:
                cards_db = (await cs.scalars(select(ProjectJobCard).where(ProjectJobCard.project_id == pid))).all()
                assert len(cards_db) == 2
    finally:
        app.dependency_overrides.clear()
        await core_engine.dispose()
        await exp_engine.dispose()
        await molbio_engine.dispose()
        await ngs_engine.dispose()
