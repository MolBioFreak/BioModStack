"""Tests for unified read-only prior-run job structure sources endpoints."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

API_ROOT = Path(__file__).resolve().parents[1]
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

import paths  # noqa: E402
from database import (  # noqa: E402
    Base,
    ConformationalMappingArtifact,
    ConformationalMappingRequest,
    Design,
    Job,
    JobArtifact,
)
from routers import jobs as jobs_router  # noqa: E402


@pytest.mark.asyncio
async def test_structure_sources_index_lineage_dedupe_download_and_readonly(
    tmp_path: Path, monkeypatch
) -> None:
    results_dir = tmp_path / "bms_results"
    results_dir.mkdir(parents=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir(parents=True)

    monkeypatch.setattr(paths, "get_results_dir", lambda: results_dir)

    # Write valid structure and non-structure files under allowed root.
    job1_dir = results_dir / "job1"
    job1_dir.mkdir()
    shared_cif = job1_dir / "model_shared.cif"
    shared_cif.write_text("data_shared\n#\n", encoding="utf-8")
    child_pdb = job1_dir / "child_design.PDB"
    child_pdb.write_text("HEADER CHILD\nEND\n", encoding="utf-8")
    grandchild_mmcif = job1_dir / "grandchild_pose.mmcif"
    grandchild_mmcif.write_text("data_grandchild\n#\n", encoding="utf-8")
    non_struct_json = job1_dir / "confidence.json"
    non_struct_json.write_text("{}", encoding="utf-8")

    job2_dir = results_dir / "job2"
    job2_dir.mkdir()
    cm_cif = job2_dir / "state_0.cif"
    cm_cif.write_text("data_cm_state_0\n#\n", encoding="utf-8")
    cm_json = job2_dir / "summary.json"
    cm_json.write_text("{}", encoding="utf-8")

    outside_pdb = outside_dir / "secret.pdb"
    outside_pdb.write_text("HEADER SECRET\nEND\n", encoding="utf-8")

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'structure-sources.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    t0 = datetime(2026, 11, 1, 12, 0, 0)

    async with session_factory() as session:
        # Parent job with Design + overlapping JobArtifact + child + grandchild.
        parent_job = Job(
            id="job-parent-1",
            name="RBX1 Boltz Batch",
            status="completed",
            model_id="boltz2",
            mode="complex",
            params={},
            created_at=t0,
            completed_at=t0 + timedelta(minutes=10),
        )
        child_job = Job(
            id="job-child-1",
            name="RBX1 Boltz Child",
            status="completed",
            model_id="boltz2",
            mode="complex",
            params={},
            parent_job_id="job-parent-1",
            created_at=t0 + timedelta(minutes=1),
        )
        grandchild_job = Job(
            id="job-grandchild-1",
            name="RBX1 Boltz Grandchild",
            status="completed",
            model_id="protenix",
            mode="complex",
            params={},
            parent_job_id="job-child-1",
            created_at=t0 + timedelta(minutes=2),
        )
        # Conformational mapping job.
        cm_job = Job(
            id="job-cm-2",
            name="Kinase Conformations",
            status="completed",
            model_id="conformational_mapping",
            mode="ensemble",
            params={},
            created_at=t0 + timedelta(hours=1),
            completed_at=t0 + timedelta(hours=1, minutes=5),
        )
        # Non-structure job (only JSON artifact + missing structure).
        non_struct_job = Job(
            id="job-empty-3",
            name="Metadata Only Run",
            status="completed",
            model_id="family_msa_protein",
            mode="align",
            params={},
            created_at=t0 + timedelta(hours=2),
        )
        # Hidden job (permanent_delete_cleanup=True) must never appear.
        hidden_job = Job(
            id="job-hidden-4",
            name="Deleted Boltz Run",
            status="completed",
            model_id="boltz2",
            mode="predict",
            params={"permanent_delete_cleanup": True},
            created_at=t0 + timedelta(hours=3),
        )
        # Disallowed-path job (only outside-root structure -> excluded from index, 403 on file).
        disallowed_job = Job(
            id="job-disallowed-5",
            name="Escaped Path Job",
            status="completed",
            model_id="boltz2",
            mode="predict",
            params={},
            created_at=t0 + timedelta(hours=4),
        )
        session.add_all([
            parent_job,
            child_job,
            grandchild_job,
            cm_job,
            non_struct_job,
            hidden_job,
            disallowed_job,
        ])

        # Design on parent_job pointing to shared_cif (relative path) with full metrics.
        session.add(
            Design(
                id="design-shared",
                job_id="job-parent-1",
                name="rbx1_top_pose",
                pdb_path="bms_results/job1/model_shared.cif",
                artifact_class="final_design",
                plddt_overall=91.4,
                iptm=0.83,
                ptm=0.88,
                pae_interaction=3.1,
                conf_score=0.92,
                created_at=t0 + timedelta(minutes=3),
            )
        )
        # Overlapping JobArtifact on parent_job pointing to the EXACT SAME file via absolute path.
        session.add(
            JobArtifact(
                id="art-shared",
                owner_job_id="job-parent-1",
                attempt=1,
                logical_path="predictions/model_shared.cif",
                storage_path=str(shared_cif),
                sha256="a" * 64,
                bytes=shared_cif.stat().st_size,
                media_type="chemical/x-mmcif",
                provenance={"role": "predicted_structure"},
                created_at=t0 + timedelta(minutes=4),
            )
        )
        # Non-structure JobArtifact on parent_job (must be ignored in list and 400 on /file).
        session.add(
            JobArtifact(
                id="art-json",
                owner_job_id="job-parent-1",
                attempt=1,
                logical_path="predictions/confidence.json",
                storage_path=str(non_struct_json),
                sha256="b" * 64,
                bytes=non_struct_json.stat().st_size,
                media_type="application/json",
                provenance={},
                created_at=t0 + timedelta(minutes=4),
            )
        )
        # Child Design (.PDB uppercase extension -> pdb format).
        session.add(
            Design(
                id="design-child",
                job_id="job-child-1",
                name="rbx1_child_pose",
                pdb_path=str(child_pdb),
                plddt_overall=78.0,
                iptm=0.61,
                ptm=0.72,
                pae_overall=6.5,
                conf_score=0.75,
                created_at=t0 + timedelta(minutes=5),
            )
        )
        # Grandchild standalone JobArtifact (.mmcif).
        session.add(
            JobArtifact(
                id="art-grandchild",
                owner_job_id="job-grandchild-1",
                attempt=1,
                logical_path="native/grandchild_pose.mmcif",
                storage_path=str(grandchild_mmcif),
                sha256="c" * 64,
                bytes=grandchild_mmcif.stat().st_size,
                media_type="chemical/x-mmcif",
                provenance={"semantic_role": "refined_pose"},
                created_at=t0 + timedelta(minutes=6),
            )
        )
        # CM request + structure artifact + non-structure json artifact.
        session.add(
            ConformationalMappingRequest(
                request_id="cm-req-1",
                job_id="job-cm-2",
                principal_id="local",
                backend="bioemu",
                status="completed",
                request_sha256="1" * 64,
                coordinate_plan_sha256="2" * 64,
                resume_key="r1",
                result_contract_id="cm.v1",
                request_json={},
                coordinate_plan_json={},
                progress_json={},
            )
        )
        session.add_all([
            ConformationalMappingArtifact(
                artifact_id="cm-art-cif",
                request_id="cm-req-1",
                candidate_id="state_0",
                role="conformation_state",
                relative_path="states/state_0.cif",
                storage_path=str(cm_cif),
                content_sha256="d" * 64,
                size_bytes=cm_cif.stat().st_size,
                media_type="chemical/x-mmcif",
                metadata_json={},
                created_at=t0 + timedelta(hours=1, minutes=2),
            ),
            ConformationalMappingArtifact(
                artifact_id="cm-art-json",
                request_id="cm-req-1",
                candidate_id="state_0",
                role="summary",
                relative_path="states/summary.json",
                storage_path=str(cm_json),
                content_sha256="e" * 64,
                size_bytes=cm_json.stat().st_size,
                media_type="application/json",
                metadata_json={},
                created_at=t0 + timedelta(hours=1, minutes=2),
            ),
        ])
        # Non-structure job rows (missing file + json only).
        session.add(
            Design(
                id="design-missing",
                job_id="job-empty-3",
                name="missing_file",
                pdb_path="bms_results/job1/does_not_exist.pdb",
            )
        )
        # Hidden job design (must never appear).
        session.add(
            Design(
                id="design-hidden",
                job_id="job-hidden-4",
                name="hidden_pose",
                pdb_path=str(shared_cif),
            )
        )
        # Disallowed-path designs (absolute outside root + relative traversal).
        session.add_all([
            Design(
                id="design-evil",
                job_id="job-disallowed-5",
                name="escaped_pose",
                pdb_path=str(outside_pdb),
            ),
            Design(
                id="design-traversal",
                job_id="job-disallowed-5",
                name="traversal_pose",
                pdb_path="bms_results/../../outside/secret.pdb",
            ),
        ])
        await session.commit()

    async def override_get_session():
        async with session_factory() as session:
            yield session

    app = FastAPI()
    app.dependency_overrides[jobs_router.get_session] = override_get_session
    app.include_router(jobs_router.router, prefix="/api/jobs")
    client = TestClient(app)

    write_statements: list[str] = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def track_writes(_conn, _cursor, statement, _parameters, _context, _executemany):
        verb = statement.lstrip().split(None, 1)[0].upper() if statement.strip() else ""
        if verb in {"INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "DROP", "ALTER"}:
            write_statements.append(statement)

    # 1. GET /api/jobs/structure-sources (static route precedes /{job_id}).
    res = client.get("/api/jobs/structure-sources")
    assert res.status_code == 200
    payload = res.json()
    assert payload["total"] == 2
    assert payload["limit"] == 20
    assert payload["offset"] == 0
    returned_ids = [j["id"] for j in payload["jobs"]]
    # Ordered newest first: job-cm-2 then job-parent-1; empty/hidden/disallowed/child excluded.
    assert returned_ids == ["job-cm-2", "job-parent-1"]

    by_id = {j["id"]: j for j in payload["jobs"]}
    assert by_id["job-parent-1"]["structure_count"] == 3  # shared (deduped) + child + grandchild
    assert by_id["job-parent-1"]["formats"] == ["mmcif", "pdb"]
    assert by_id["job-cm-2"]["structure_count"] == 1
    assert by_id["job-cm-2"]["formats"] == ["mmcif"]
    assert payload["models"] == [
        {"model_id": "boltz2", "count": 1},
        {"model_id": "conformational_mapping", "count": 1},
    ]

    # 2. model_id filter filters jobs, while models facet remains unfiltered by model_id.
    res_model = client.get("/api/jobs/structure-sources", params={"model_id": "boltz2"})
    assert res_model.status_code == 200
    model_payload = res_model.json()
    assert [j["id"] for j in model_payload["jobs"]] == ["job-parent-1"]
    assert model_payload["total"] == 1
    assert model_payload["models"] == [
        {"model_id": "boltz2", "count": 1},
        {"model_id": "conformational_mapping", "count": 1},
    ]

    # 3. search filter applies to BOTH jobs and models facet.
    res_search = client.get("/api/jobs/structure-sources", params={"search": "kinase"})
    assert res_search.status_code == 200
    search_payload = res_search.json()
    assert [j["id"] for j in search_payload["jobs"]] == ["job-cm-2"]
    assert search_payload["models"] == [{"model_id": "conformational_mapping", "count": 1}]

    # 4. GET /api/jobs/{job_id}/structure-sources deduplication, lineage, and nulls-last sorting.
    res_items = client.get(
        "/api/jobs/job-parent-1/structure-sources",
        params={"sort_by": "plddt", "sort_desc": "true"},
    )
    assert res_items.status_code == 200
    items_payload = res_items.json()
    assert items_payload["job_id"] == "job-parent-1"
    assert items_payload["job_name"] == "RBX1 Boltz Batch"
    assert items_payload["model_id"] == "boltz2"
    assert items_payload["total"] == 3

    items = items_payload["items"]
    assert [i["source_id"] for i in items] == ["design-shared", "design-child", "art-grandchild"]

    # Overlapping Design + JobArtifact preserved Design metrics AND JobArtifact artifact_id/sha256.
    merged = items[0]
    assert merged["source_kind"] == "design"
    assert merged["design_id"] == "design-shared"
    assert merged["artifact_id"] == "art-shared"
    assert merged["sha256"] == "a" * 64
    assert merged["format"] == "mmcif"
    assert merged["media_type"] == "chemical/x-mmcif"
    assert merged["plddt"] == 91.4
    assert merged["iptm"] == 0.83
    assert merged["ptm"] == 0.88
    assert merged["pae"] == 3.1
    assert merged["conf_score"] == 0.92
    assert merged["download_url"] == (
        "/api/jobs/job-parent-1/structure-sources/file?source_kind=design&source_id=design-shared"
    )

    # Ascending sort still keeps null-metric JobArtifact last.
    res_asc = client.get(
        "/api/jobs/job-parent-1/structure-sources",
        params={"sort_by": "plddt", "sort_desc": "false"},
    )
    assert [i["source_id"] for i in res_asc.json()["items"]] == [
        "design-child",
        "design-shared",
        "art-grandchild",
    ]

    # 5. ConformationalMappingArtifact listing + download.
    res_cm = client.get("/api/jobs/job-cm-2/structure-sources")
    assert res_cm.status_code == 200
    cm_items = res_cm.json()["items"]
    assert len(cm_items) == 1
    assert cm_items[0]["source_kind"] == "cm_artifact"
    assert cm_items[0]["source_id"] == "cm-art-cif"
    assert cm_items[0]["role"] == "conformation_state"
    assert cm_items[0]["format"] == "mmcif"

    # 6. File downloads with exact media_type and filename across all 3 owners + descendants.
    dl_design = client.get(merged["download_url"])
    assert dl_design.status_code == 200
    assert dl_design.headers["content-type"].startswith("chemical/x-mmcif")
    assert 'filename="model_shared.cif"' in dl_design.headers["content-disposition"]
    assert dl_design.content == shared_cif.read_bytes()

    dl_child = client.get(items[1]["download_url"])
    assert dl_child.status_code == 200
    assert dl_child.headers["content-type"].startswith("chemical/x-pdb")
    assert 'filename="child_design.PDB"' in dl_child.headers["content-disposition"]
    assert dl_child.content == child_pdb.read_bytes()

    dl_grandchild = client.get(items[2]["download_url"])
    assert dl_grandchild.status_code == 200
    assert dl_grandchild.headers["content-type"].startswith("chemical/x-mmcif")
    assert dl_grandchild.content == grandchild_mmcif.read_bytes()

    dl_cm = client.get(cm_items[0]["download_url"])
    assert dl_cm.status_code == 200
    assert dl_cm.headers["content-type"].startswith("chemical/x-mmcif")
    assert 'filename="state_0.cif"' in dl_cm.headers["content-disposition"]
    assert dl_cm.content == cm_cif.read_bytes()

    # 7. Ownership, disallowed path, non-structure, and hidden job checks.
    # Cross-job ownership rejected (404).
    cross = client.get(
        "/api/jobs/job-cm-2/structure-sources/file",
        params={"source_kind": "design", "source_id": "design-shared"},
    )
    assert cross.status_code == 404

    # Pagination works cleanly on both jobs and per-job items endpoints.
    paged_jobs = client.get("/api/jobs/structure-sources", params={"limit": 1, "offset": 1})
    assert paged_jobs.status_code == 200
    assert paged_jobs.json()["total"] == 2
    assert [j["id"] for j in paged_jobs.json()["jobs"]] == ["job-parent-1"]

    paged_items = client.get(
        "/api/jobs/job-parent-1/structure-sources",
        params={"sort_by": "plddt", "sort_desc": "true", "limit": 1, "offset": 1},
    )
    assert paged_items.status_code == 200
    assert paged_items.json()["total"] == 3
    assert [i["source_id"] for i in paged_items.json()["items"]] == ["design-child"]

    # Querying a child job directly returns its own structures plus descendants.
    child_items = client.get("/api/jobs/job-child-1/structure-sources")
    assert child_items.status_code == 200
    assert {i["source_id"] for i in child_items.json()["items"]} == {"design-child", "art-grandchild"}

    # Outside-allowed-roots and relative-traversal paths rejected (403).
    evil = client.get(
        "/api/jobs/job-disallowed-5/structure-sources/file",
        params={"source_kind": "design", "source_id": "design-evil"},
    )
    assert evil.status_code == 403

    traversal = client.get(
        "/api/jobs/job-disallowed-5/structure-sources/file",
        params={"source_kind": "design", "source_id": "design-traversal"},
    )
    assert traversal.status_code == 403

    # Non-structure artifact rejected (400).
    non_struct_dl = client.get(
        "/api/jobs/job-parent-1/structure-sources/file",
        params={"source_kind": "job_artifact", "source_id": "art-json"},
    )
    assert non_struct_dl.status_code == 400

    # Invalid source_kind rejected (400).
    bad_kind = client.get(
        "/api/jobs/job-parent-1/structure-sources/file",
        params={"source_kind": "unknown", "source_id": "design-shared"},
    )
    assert bad_kind.status_code == 400

    # Hidden job returns 404.
    hidden_res = client.get("/api/jobs/job-hidden-4/structure-sources")
    assert hidden_res.status_code == 404

    # 8. Strictly read-only guarantee: zero SQL write statements executed.
    assert write_statements == []

    await engine.dispose()


@pytest.mark.asyncio
async def test_structure_sources_batch_resolver_symlinks_traversal_and_o1_roots(
    tmp_path: Path, monkeypatch
) -> None:
    """Batch resolver rejects symlink escapes/traversal, evaluates allowed roots O(1), and offloads I/O."""
    from services import job_structure_sources as jss

    results_dir = tmp_path / "bms_results"
    results_dir.mkdir(parents=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir(parents=True)
    monkeypatch.setattr(paths, "get_results_dir", lambda: results_dir)

    job_dir = results_dir / "job_batch"
    job_dir.mkdir()
    outside_pdb = outside_dir / "secret.pdb"
    outside_pdb.write_text("HEADER SECRET\nEND\n", encoding="utf-8")
    inside_cif = job_dir / "real_0.cif"
    inside_cif.write_text("data_real\n#\n", encoding="utf-8")
    valid_link = job_dir / "valid_link.cif"
    valid_link.symlink_to(inside_cif)
    escape_link = job_dir / "escape_link.pdb"
    escape_link.symlink_to(outside_pdb)
    non_struct = job_dir / "notes.txt"
    non_struct.write_text("plain", encoding="utf-8")
    bad_ext_link = job_dir / "masquerade.pdb"
    bad_ext_link.symlink_to(non_struct)

    extra_files = []
    for idx in range(1, 25):
        fp = job_dir / f"pose_{idx}.cif"
        fp.write_text("data_pose\n#\n", encoding="utf-8")
        extra_files.append(fp)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'batch.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    t0 = datetime(2026, 11, 2, 12, 0, 0)

    async with session_factory() as session:
        session.add(Job(
            id="job-batch-1",
            name="Batch Perf Job",
            status="completed",
            model_id="boltz2",
            mode="complex",
            params={},
            created_at=t0,
        ))
        session.add(Design(id="d-0", job_id="job-batch-1", name="real_0", pdb_path=str(inside_cif), created_at=t0))
        session.add(Design(id="d-link-ok", job_id="job-batch-1", name="valid_link", pdb_path=str(valid_link), created_at=t0))
        session.add(Design(id="d-link-esc", job_id="job-batch-1", name="escape", pdb_path=str(escape_link), created_at=t0))
        session.add(Design(id="d-link-txt", job_id="job-batch-1", name="masquerade", pdb_path=str(bad_ext_link), created_at=t0))
        session.add(Design(id="d-trav", job_id="job-batch-1", name="traversal", pdb_path="bms_results/../outside/secret.pdb", created_at=t0))
        for idx, fp in enumerate(extra_files, start=1):
            session.add(Design(id=f"d-extra-{idx}", job_id="job-batch-1", name=f"pose_{idx}", pdb_path=str(fp), created_at=t0))
        await session.commit()

    real_get_allowed_roots = paths.get_allowed_roots
    root_calls = 0
    def counted_get_allowed_roots():
        nonlocal root_calls
        root_calls += 1
        return real_get_allowed_roots()
    monkeypatch.setattr(paths, "get_allowed_roots", counted_get_allowed_roots)

    async with session_factory() as session:
        index_res = await jss.list_structure_source_jobs(session, limit=20, offset=0)
        assert root_calls == 1
        assert index_res["total"] == 1
        assert index_res["jobs"][0]["structure_count"] == 25
        assert index_res["jobs"][0]["formats"] == ["mmcif"]

        detail_res = await jss.list_job_structure_sources(session, "job-batch-1", limit=50, offset=0)
        assert root_calls == 2
        assert detail_res["total"] == 25
        names = {item["name"] for item in detail_res["items"]}
        assert "escape" not in names
        assert "masquerade" not in names
        assert "traversal" not in names

    await engine.dispose()
