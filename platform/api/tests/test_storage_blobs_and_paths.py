"""Comprehensive unit and integration tests for Lane 1 storage blobs, portable paths, write-boundary bloat removal, and reversible backfill."""
from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base, Design, Job, JobArtifact
from services import storage_blobs, storage_paths
from services.remote_execution import manifest_store


# ---------------------------------------------------------------------------
# 1. Tier-2 content-addressed gzipped blob store (storage_blobs.py)
# ---------------------------------------------------------------------------


def test_storage_blobs_json_text_gzip_layout_and_dedup(tmp_path, monkeypatch):
    data_dir = tmp_path / "bms_data"
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))

    payload_a = {"b": 2, "a": [1, 2, 3], "text": "ACDEFGHIKLMNPQRSTVWY" * 50}
    payload_b = {"a": [1, 2, 3], "text": "ACDEFGHIKLMNPQRSTVWY" * 50, "b": 2}

    ref_a = storage_blobs.store_blob_json(payload_a, summary={"keys": ["a", "b", "text"]})
    ref_b = storage_blobs.store_blob_json(payload_b)

    assert storage_blobs.is_blob_ref(ref_a)
    assert ref_a["sha256"] == ref_b["sha256"]
    assert ref_a["rel_path"] == f"blobs/sha256/{ref_a['sha256'][:2]}/{ref_a['sha256']}.json.gz"
    assert ref_a["summary"] == {"keys": ["a", "b", "text"]}

    disk_path = data_dir / ref_a["rel_path"]
    assert disk_path.is_file()
    raw_disk = disk_path.read_bytes()
    assert raw_disk.startswith(b"\x1f\x8b")
    assert len(raw_disk) < ref_a["size_bytes"]
    assert storage_blobs.load_blob_json(ref_a) == payload_a
    assert storage_blobs.load_blob_json(ref_a["sha256"]) == payload_a

    a3m_text = ">query\nACDEFGHIKLMNPQRSTVWY\n>hit1\nACDEFGHIKLMNPQRSTVWY\n" * 40
    text_ref = storage_blobs.store_blob_text(a3m_text, ext="a3m")
    assert text_ref["rel_path"].endswith(".a3m.gz")
    assert (data_dir / text_ref["rel_path"]).is_file()
    assert storage_blobs.load_blob_text(text_ref) == a3m_text
    assert storage_blobs.hydrate_if_blob_ref(text_ref) == a3m_text


def test_storage_blobs_tamper_corrupt_gzip_and_symlink_refusal(tmp_path, monkeypatch):
    data_dir = tmp_path / "bms_data"
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))

    ref = storage_blobs.store_blob_json({"hello": "world"})
    disk_path = data_dir / ref["rel_path"]

    # Corrupt gzip stream (raw bytes) must fail with digest mismatch
    disk_path.write_bytes(b'{"tampered": true}')
    with pytest.raises(ValueError, match="digest mismatch"):
        storage_blobs.load_blob_json(ref)

    # Valid gzip stream with altered payload must also fail SHA-256 verification
    disk_path.write_bytes(gzip.compress(b'{"hello": "tampered"}'))
    with pytest.raises(ValueError, match="digest mismatch"):
        storage_blobs.load_blob_json(ref)

    # Symlink refusal on read
    other = tmp_path / "external.json.gz"
    other.write_bytes(gzip.compress(b'{"hello": "world"}'))
    disk_path.unlink()
    disk_path.symlink_to(other)
    with pytest.raises(ValueError, match="symlink"):
        storage_blobs.load_blob_json(ref)

    # Invalid digest / extension validation
    with pytest.raises(ValueError):
        storage_blobs.load_blob_bytes("not-a-sha")
    with pytest.raises(ValueError):
        storage_blobs.store_blob_bytes(b"abc", ext="../escape")


def test_storage_blobs_compact_hydrate_and_gc(tmp_path, monkeypatch):
    data_dir = tmp_path / "bms_data"
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))

    small = {"k": "v"}
    assert storage_blobs.compact_large_value(small, threshold_bytes=128) == small
    assert storage_blobs.hydrate_if_blob_ref(small) == small

    large = {"rows": [{"id": i, "seq": "ACDEFGHIKLMNPQRSTVWY"} for i in range(100)]}
    ref = storage_blobs.compact_large_value(large, threshold_bytes=128, summary={"row_count": 100})
    assert storage_blobs.is_blob_ref(ref)
    assert ref["summary"] == {"row_count": 100}
    # Idempotent on an existing ref
    assert storage_blobs.compact_large_value(ref, threshold_bytes=128) == ref
    assert storage_blobs.hydrate_if_blob_ref(ref) == large

    # GC: keep referenced + recent unreferenced, remove expired unreferenced
    kept_ref = storage_blobs.store_blob_json({"keep": True})
    recent_orphan = storage_blobs.store_blob_json({"recent_orphan": True})
    expired_orphan = storage_blobs.store_blob_json({"expired_orphan": True})

    expired_path = data_dir / expired_orphan["rel_path"]
    old_mtime = time.time() - (10 * 86400)
    os.utime(expired_path, (old_mtime, old_mtime))

    dry = storage_blobs.gc_unreferenced_blobs(
        {ref["sha256"], kept_ref["sha256"]},
        grace_seconds=604800,
        dry_run=True,
    )
    assert dry["scanned_files"] == 4
    assert dry["referenced_files"] == 2
    assert dry["grace_protected_files"] == 1
    assert dry["candidate_files"] == 1
    assert dry["deleted_files"] == 0
    assert expired_path.is_file()

    applied = storage_blobs.gc_unreferenced_blobs(
        {ref["sha256"], kept_ref["sha256"]},
        grace_seconds=604800,
        dry_run=False,
    )
    assert applied["deleted_files"] == 1
    assert not expired_path.exists()
    assert (data_dir / recent_orphan["rel_path"]).is_file()
    assert (data_dir / kept_ref["rel_path"]).is_file()


# ---------------------------------------------------------------------------
# 2. manifest_store integration & legacy compatibility
# ---------------------------------------------------------------------------


def test_manifest_store_unified_gzip_and_legacy_read_compat(tmp_path, monkeypatch):
    data_dir = tmp_path / "bms_data"
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))

    doc = {"plan": "unified", "entries": [{"i": i} for i in range(10)]}
    sha, raw_size = manifest_store.put_json(doc)
    assert storage_blobs.is_sha256_hex(sha)
    assert raw_size > 0
    blob_disk = storage_blobs.blob_path(sha, ext="json", data_dir=data_dir)
    assert blob_disk.is_file()
    assert blob_disk.read_bytes().startswith(b"\x1f\x8b")
    assert manifest_store.get_json(sha) == doc
    assert storage_blobs.load_blob_json(sha) == doc

    # Legacy uncompressed manifest_store blob under remote-execution/<ns>/v1/<aa>/<sha>.json
    legacy_doc = {"legacy": True, "version": 1}
    legacy_bytes = json.dumps(legacy_doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
    import hashlib
    legacy_sha = hashlib.sha256(legacy_bytes).hexdigest()
    legacy_path = data_dir / "remote-execution" / "manifest-store" / "v1" / legacy_sha[:2] / f"{legacy_sha}.json"
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_path.write_bytes(legacy_bytes)
    assert manifest_store.get_json(legacy_sha) == legacy_doc

    # Force-externalize execution_plan_approval prevents inline copies even for small plans
    approval = {
        "approval_digest": "a" * 64,
        "preview_digest": "b" * 64,
        "plan_digest": "c" * 64,
        "plan": {"target": "vast:1", "steps": ["run"], "native_parameters_json": {"x": 1}},
        "input_request": {"model_id": "boltz2", "mode": "predict", "params": {"sequence": "ACDEFG"}},
        "input_identities": [{"logical_path": "a.pdb", "sha256": "d" * 64, "size_bytes": 42}],
    }
    compact = manifest_store.compact_execution_plan_approval(approval, force_externalize=True)
    assert compact["plan"]["schema"] == "bms.compact-plan-ref.v1"
    assert storage_blobs.is_sha256_hex(compact["plan"]["plan_blob_sha256"])
    assert compact["input_request"]["schema"] == "bms.compact-input-request-ref.v1"
    assert storage_blobs.is_sha256_hex(compact["input_request"]["input_request_sha256"])
    assert "input_identities" not in compact
    assert storage_blobs.is_sha256_hex(compact["input_identities_sha256"])
    hydrated = manifest_store.hydrate_execution_plan_approval(
        compact, require_inputs=True, require_plan=True
    )
    assert hydrated["plan"] == approval["plan"]
    assert hydrated["input_request"] == approval["input_request"]
    assert hydrated["input_identities"] == approval["input_identities"]


# ---------------------------------------------------------------------------
# 3. Portable relative path resolver & legacy rebasing (storage_paths.py)
# ---------------------------------------------------------------------------


def test_storage_paths_relativize_rebase_and_resolve(tmp_path, monkeypatch):
    data_dir = tmp_path / "moved_data"
    data_dir.mkdir(parents=True)
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))

    inside = data_dir / "bms_results" / "job_123" / "manifest.json"
    inside.parent.mkdir(parents=True, exist_ok=True)
    inside.write_text("{}", encoding="utf-8")

    rel = storage_paths.to_relative_storage_path(inside)
    assert rel == "bms_results/job_123/manifest.json"
    assert storage_paths.is_relative_storage_path(rel)
    assert storage_paths.resolve_storage_path(rel) == inside.resolve()

    # Legacy /home/dalab/.biomodstack-dev/... path rebases onto moved data_dir
    legacy_str = "/home/dalab/.biomodstack-dev/bms_results/job_123/manifest.json"
    assert storage_paths.to_relative_storage_path(legacy_str) == "bms_results/job_123/manifest.json"
    assert storage_paths.rebase_legacy_path(legacy_str) == inside.resolve()
    assert storage_paths.resolve_storage_path(legacy_str) == inside.resolve()

    # Another user's .biomodstack-* prefix also rebases cleanly
    other_legacy = "/home/alice/.biomodstack-prod/bms_results/job_123/manifest.json"
    assert storage_paths.rebase_legacy_path(other_legacy) == inside.resolve()

    # External paths pass through when strict=False and fail when strict=True
    external = tmp_path / "outside" / "sample.pdb"
    assert storage_paths.to_relative_storage_path(external, strict=False) == str(external)
    with pytest.raises(ValueError):
        storage_paths.to_relative_storage_path(external, strict=True)

    # Path traversal is always rejected
    assert not storage_paths.is_relative_storage_path("../escape.txt")
    with pytest.raises(ValueError):
        storage_paths.resolve_storage_path("../../etc/passwd")


# ---------------------------------------------------------------------------
# 4. Write-boundary bloat removal across job_submission, conformational_mapping,
#    rfd4_proteina_results, result_ingester, nextflow, gpu_orchestrator
# ---------------------------------------------------------------------------


def test_job_submission_helpers_externalize_msas_requested_params_and_rosters(tmp_path, monkeypatch):
    from services import job_submission
    from services.family_msa.requests import prepare_request

    data_dir = tmp_path / "bms_data"
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))

    big_msa = ">query\nACDEFGHIKLMNPQRSTVWY\n" + ">hit\nACDEFGHIKLMNPQRSTVWY\n" * 50
    tiny_msa = ">query\nACD\n"
    params = {
        "unpairedMsa": big_msa,
        "pairedMsa": "",
        "complex_components": [
            {"type": "protein", "sequence": "ACDEFGHIKLMNPQRSTVWY", "unpairedMsa": big_msa},
            {"type": "protein", "sequence": "ACD", "unpairedMsa": tiny_msa},
        ],
    }
    externalized = job_submission._externalize_inline_msas_in_params(params)
    assert "unpairedMsa" not in externalized
    assert externalized["unpairedMsaPath"].startswith("blobs/sha256/")
    assert externalized["unpairedMsaPath"].endswith(".a3m.gz")
    # Empty and tiny sentinels remain inline
    assert externalized["pairedMsa"] == ""
    assert "unpairedMsa" not in externalized["complex_components"][0]
    assert externalized["complex_components"][0]["unpairedMsaPath"] == externalized["unpairedMsaPath"]
    assert externalized["complex_components"][1]["unpairedMsa"] == tiny_msa

    # Requested params <= 8KB stay inline; > 8KB externalized with compact summary
    small_req = {"model_id": "boltz2", "sequence": "ACDEFG"}
    assert job_submission._compact_requested_params(small_req) == small_req

    bulky_req = {"model_id": "protenix", "msa_provider": "colabfold_api", "blob_data": "X" * 12000}
    compacted_req = job_submission._compact_requested_params(bulky_req)
    assert storage_blobs.is_blob_ref(compacted_req)
    assert compacted_req["summary"]["scalars"]["msa_provider"] == "colabfold_api"
    assert storage_blobs.hydrate_if_blob_ref(compacted_req) == bulky_req

    # Oversized roster (> 16KB) externalized and transparently hydrated by family_msa
    huge_roster = {
        "molecule": "protein",
        "rows": [
            {"row_id": f"seq_{i}", "header": f"Seq {i}", "sequence": "ACDEFGHIKLMNPQRSTVWY" * 3}
            for i in range(300)
        ],
    }
    fam_params = {
        "roster": huge_roster,
        "settings": {"engine": "mafft"},
        "_family_msa_requested": {"roster": huge_roster, "settings": {"engine": "mafft"}},
    }
    compacted_fam = job_submission._externalize_oversized_rosters(fam_params)
    assert storage_blobs.is_blob_ref(compacted_fam["roster"])
    assert compacted_fam["roster"]["summary"]["row_count"] == 300
    assert storage_blobs.is_blob_ref(compacted_fam["_family_msa_requested"])
    model_name, hydrated_fam = prepare_request(compacted_fam)
    assert model_name == "family_msa_protein"
    assert len(hydrated_fam["roster"]["rows"]) == 300
    assert len(hydrated_fam["_family_msa_requested"]["roster"]["rows"]) == 300


def test_conformational_mapping_and_opendde_read_gzipped_relative_and_rebased_a3m(tmp_path, monkeypatch):
    from services.conformational_mapping import opendde as cm_opendde
    from services.conformational_mapping import protenix as cm_protenix

    data_dir = tmp_path / "relocated_data"
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))

    a3m_content = ">query\nACDEFGHIKLMNPQRSTVWY\n>hit1\nACDEFGHIKLMNPQRSTVWY\n"
    ref = storage_blobs.store_blob_text(a3m_content, ext="a3m")
    rel_path = ref["rel_path"]
    legacy_abs = f"/home/dalab/.biomodstack-dev/{rel_path}"

    # Both Protenix and OpenDDE conformational mapping readers read relative & rebased .a3m.gz
    assert cm_protenix._read_a3m_file(rel_path) == a3m_content
    assert cm_protenix._read_a3m_file(legacy_abs) == a3m_content
    assert cm_opendde._read_a3m_file(rel_path) == a3m_content
    assert cm_opendde._read_a3m_file(legacy_abs) == a3m_content

    # Plain .a3m still works too
    plain = data_dir / "inputs" / "plain.a3m"
    plain.parent.mkdir(parents=True, exist_ok=True)
    plain.write_text(a3m_content, encoding="utf-8")
    assert cm_protenix._read_a3m_file("inputs/plain.a3m") == a3m_content
    assert cm_opendde._read_a3m_file("inputs/plain.a3m") == a3m_content

    # prepare_opendde_msa transparently resolves relative .a3m.gz and decompresses to non_pairing.a3m
    repo_root = Path(__file__).resolve().parents[3]
    scripts_dir = str(repo_root / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import prepare_opendde_msa

    payload = [{"sequences": [{"proteinChain": {"sequence": "ACDEFGHIKLMNPQRSTVWY", "unpairedMsaPath": rel_path}}]}]
    assert prepare_opendde_msa.all_protein_chains_have_msa(payload) is True
    out_dir = tmp_path / "precomputed"
    prepare_opendde_msa._materialize_precomputed_dirs(payload, out_dir)
    materialized = Path(payload[0]["sequences"][0]["proteinChain"]["unpairedMsaPath"])
    assert materialized.is_file()
    assert materialized.read_text(encoding="utf-8") == a3m_content


@pytest.mark.asyncio
async def test_rfd4_publish_omits_inline_manifest_and_reads_on_demand_after_relocation(tmp_path, monkeypatch):
    from scripts.bms_rfd4.publication import NativeObserver, publish
    from services import rfd4_proteina_results

    data_dir = tmp_path / "data_v1"
    data_dir.mkdir()
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_DATA", str(data_dir))

    run_dir = data_dir / "bms_results" / "rfd4_job_1"
    native_dir = run_dir / "collected" / "rfd4_proteina"
    native_dir.mkdir(parents=True)
    cif_file = native_dir / "design_0.cif"
    cif_file.write_text("data_design_0\n#\n", encoding="utf-8")
    observer = NativeObserver()
    observer.events = [{
        "event": "native_writer",
        "example_id": "cand_0",
        "path": str(cif_file),
        "population": "generated",
    }]
    publish(native_dir, {"mode": "generate"}, {"execution_status": "completed"}, observer)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'rfd4.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with Session() as session:
            job = Job(
                id="rfd4-job-1",
                name="rfd4 test",
                model_id="rfd4_proteina",
                mode="generate",
                status="running",
                output_dir="bms_results/rfd4_job_1",
                params={},
            )
            session.add(job)
            await session.commit()

            receipt = await rfd4_proteina_results.publish_native_generation(session, job, run_dir)
            await session.commit()
            assert receipt["model_id"] == "rfd4_proteina"

            index = (
                await session.execute(
                    select(JobArtifact).where(
                        JobArtifact.owner_job_id == job.id,
                        JobArtifact.logical_path == "collected/rfd4_proteina/manifest.json",
                    )
                )
            ).scalar_one()
            # Must NOT inline native_generation_manifest in job_artifacts.provenance
            assert "native_generation_manifest" not in (index.provenance or {})
            assert "native_generation_manifest_summary" in (index.provenance or {})
            assert index.storage_path == "bms_results/rfd4_job_1/collected/rfd4_proteina/manifest.json"

            # Relocate data_dir and verify read_published_generation_page still reads on demand
            moved_dir = tmp_path / "data_v2"
            shutil.move(str(data_dir), str(moved_dir))
            monkeypatch.setenv("BMS_DATA_DIR", str(moved_dir))
            monkeypatch.setenv("BMS_DATA", str(moved_dir))

            page = await rfd4_proteina_results.read_published_generation_page(job, session)
            assert page["total"] == 1
            assert page["records"][0]["example_id"] == "cand_0"

            # Also verify legacy /home/dalab/.biomodstack-dev/... storage_path rebases transparently
            index.storage_path = "/home/dalab/.biomodstack-dev/bms_results/rfd4_job_1/collected/rfd4_proteina/manifest.json"
            await session.commit()
            page2 = await rfd4_proteina_results.read_published_generation_page(job, session)
            assert page2["total"] == 1
    finally:
        await engine.dispose()


def test_result_ingester_nextflow_and_orchestrator_strip_selection_designs_and_hydrate(tmp_path, monkeypatch):
    from services import gpu_orchestrator, nextflow, result_ingester

    data_dir = tmp_path / "bms_data"
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_DATA", str(data_dir))

    sel_dir = data_dir / "inputs" / "selections"
    sel_dir.mkdir(parents=True)
    sel_manifest_path = sel_dir / "selection_manifest.json"
    sel_manifest_payload = {
        "schema_version": 1,
        "source_stage_job_id": "parent-job-1",
        "source_stage_family": "boltzgen",
        "source_stage_mode": "protein_binder",
        "selection_count": 50,
        "designs": [{"design_id": f"d_{i}", "sequence": "A" * 80} for i in range(50)],
    }
    sel_manifest_path.write_text(json.dumps(sel_manifest_payload), encoding="utf-8")

    job = SimpleNamespace(
        id="child-job-1",
        name="child",
        model_id="boltz2",
        mode="predict",
        parent_job_id="parent-job-1",
        child_stage="validation",
        lineage_root_job_id="parent-job-1",
        stage_family="validation",
        stage_mode="boltz2",
        source_stage_job_id="parent-job-1",
        source_stage_family="boltzgen",
        source_stage_mode="protein_binder",
        source_selection_manifest_path=str(sel_manifest_path),
        source_selection_count=50,
        selected_input_artifact_class="sequence_designed_complex",
        selected_input_schema_version=1,
        selection_source_type="selected_designs",
        selection_source_job_id="parent-job-1",
        selection_dataset_name=None,
        params={"source_selection_manifest_path": str(sel_manifest_path)},
        provenance={"selection_manifest": sel_manifest_payload},
        output_dir="bms_results/child-job-1",
    )
    ctx = result_ingester._job_stage_context(job)
    prov_sel = ctx["provenance"]["selection_manifest"]
    assert "designs" not in prov_sel
    assert prov_sel["design_count"] == 50
    assert prov_sel["manifest_path"] == "inputs/selections/selection_manifest.json"
    assert ctx["provenance"]["source_selection_manifest_path"] == "inputs/selections/selection_manifest.json"

    # gpu_orchestrator helpers
    assert gpu_orchestrator._resolve_job_output_dir("bms_results/child-job-1") == str(
        (data_dir / "bms_results" / "child-job-1").resolve()
    )
    compact_prov = gpu_orchestrator._compact_child_provenance({"selection_manifest": sel_manifest_payload, "x": 1})
    assert "designs" not in compact_prov["selection_manifest"]
    assert compact_prov["selection_manifest"]["design_count"] == 50

    bulky_req = {"sequence": "A" * 12000, "model_id": "boltz2"}
    ref = storage_blobs.store_blob_json(bulky_req)
    job_with_ref = SimpleNamespace(provenance={"core_protein_requested_params": ref})
    assert gpu_orchestrator._hydrate_job_requested_params(job_with_ref) == bulky_req

    # nextflow._component_native_settings compacts bulky requested params & strips selection_manifest.designs
    fake_invocation = SimpleNamespace(effective_json=json.dumps({"sequence": "ACDEFG"}), effective_sha256="1" * 64)
    _, out_prov = nextflow._component_native_settings(
        fake_invocation,
        bulky_req,
        prior_provenance={"selection_manifest": sel_manifest_payload},
    )
    assert storage_blobs.is_blob_ref(out_prov["core_protein_requested_params"])
    assert "designs" not in out_prov["selection_manifest"]
    assert out_prov["selection_manifest"]["design_count"] == 50


@pytest.mark.asyncio
async def test_remote_submission_allows_omitted_approval_and_stores_compact_refs_and_portable_paths(tmp_path, monkeypatch):
    from datetime import datetime
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from component_runtime import SourceIdentity
    from database import ExecutionTarget, get_session
    from routers import jobs as jobs_router
    from services import job_submission
    from services.remote_execution import bundle

    data_dir = tmp_path / "bms_data"
    results_dir = data_dir / "bms_results"
    results_dir.mkdir(parents=True)
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_DATA", str(data_dir))
    monkeypatch.setattr(job_submission, "get_results_dir", lambda: results_dir)
    monkeypatch.setattr(job_submission, "_raise_if_workflow_launches_disabled", lambda *_: None)
    monkeypatch.setattr(bundle, "current_source_identity", lambda: ("a" * 40, "b" * 40))
    monkeypatch.setattr(SourceIdentity, "from_checkout", classmethod(lambda cls, _root: cls("a" * 40, "b" * 40)))

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'submit.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)

    async with Session() as session:
        session.add(ExecutionTarget(
            id="vast:optin",
            provider="vast",
            provider_instance_id="optin",
            active=True,
            state="ready",
            capabilities={"gpu_memory_gb": 24, "gpu_count": 1, "cpu_cores": 8, "ram_gb": 64},
            provider_metadata={"inventory": {
                "checked_at": datetime.utcnow().isoformat(),
                "status": "complete",
                "present": True,
                "running": True,
            }},
        ))
        await session.commit()

    app = FastAPI()
    app.include_router(jobs_router.router, prefix="/jobs")

    async def _override_session():
        async with Session() as s:
            yield s

    app.dependency_overrides[get_session] = _override_session

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            big_msa = ">query\nACDEFGHIKLMNPQRSTVWY\n" + ">hit\nACDEFGHIKLMNPQRSTVWY\n" * 450
            payload = {
                "name": "optin-remote-job",
                "model_id": "boltz2",
                "mode": "predict",
                "execution_target_id": "vast:optin",
                "params": {
                    "sequence": "ACDEFGHIKLMNPQRSTVWY",
                    "boltz_use_msa": False,
                    "unpairedMsa": big_msa,
                },
            }
            # Opt-in approval: omitting execution_plan_approval succeeds (201) instead of 409
            res = await client.post("/jobs", json=payload)
            assert res.status_code == 201, res.text
            job_id = res.json()["id"]

            # Explicit stale approval digest is still rejected with 409
            stale = await client.post("/jobs", json={**payload, "name": "stale-job", "execution_plan_approval": "0" * 64})
            assert stale.status_code == 409, stale.text

        async with Session() as session:
            row = await session.get(Job, job_id)
            assert row is not None
            # Portable relative output_dir
            assert not Path(row.output_dir).is_absolute()
            assert row.output_dir.startswith("bms_results/")
            # Large inline MSA externalized to .a3m.gz blob
            assert "unpairedMsa" not in row.params
            assert row.params["unpairedMsaPath"].startswith("blobs/sha256/")
            assert row.params["unpairedMsaPath"].endswith(".a3m.gz")
            assert storage_blobs.load_blob_text(row.params["unpairedMsaPath"]) == big_msa
            # Bulky core_protein_requested_params (>8KB) stored as Tier-2 blob ref
            req_slot = row.provenance["core_protein_requested_params"]
            assert storage_blobs.is_blob_ref(req_slot)
            hydrated_req = storage_blobs.hydrate_if_blob_ref(req_slot)
            assert hydrated_req["unpairedMsa"] == big_msa
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 5. Reversible Backfill CLI (scripts/backfill_storage_repair.py)
# ---------------------------------------------------------------------------


def _create_backfill_fixture_db(db_path: Path, data_dir: Path) -> dict:
    """Create a scratch SQLite DB populated with every historical bloat vector."""
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY,
            params TEXT,
            provenance TEXT,
            output_dir TEXT,
            child_output_dir TEXT,
            source_selection_manifest_path TEXT
        );
        CREATE TABLE job_artifacts (
            id TEXT PRIMARY KEY,
            job_id TEXT,
            storage_path TEXT,
            provenance TEXT
        );
        CREATE TABLE designs (
            id TEXT PRIMARY KEY,
            job_id TEXT,
            pdb_path TEXT,
            json_path TEXT,
            source_pdb_path TEXT,
            pae_matrix TEXT,
            provenance TEXT,
            residue_plddt TEXT,
            confidence_metrics TEXT
        );
        """
    )

    big_msa = ">query\nACDEFGHIKLMNPQRSTVWY\n" + ">hit\nACDEFGHIKLMNPQRSTVWY\n" * 120
    big_roster = {
        "molecule": "protein",
        "rows": [{"id": f"r{i}", "sequence": "ACDEFGHIKLMNPQRSTVWY" * 3} for i in range(300)],
    }
    big_plan = {"target": "vast:1", "native_parameters_json": {"blob": "P" * 20000}}
    big_req = {"model_id": "protenix", "msa_provider": "colabfold_api", "extra": "R" * 12000}
    big_sel = {
        "manifest_path": "/home/dalab/.biomodstack-dev/inputs/sel/selection_manifest.json",
        "designs": [{"id": f"d{i}", "seq": "A" * 60} for i in range(40)],
    }
    big_native_manifest = {
        "mode": "unconditional",
        "counts": {"requested": 10, "generated": 10, "rejected": 0, "failed": 0},
        "artifacts": [{"candidate_id": f"c{i}", "sequence": "A" * 40} for i in range(50)],
    }

    job_params = {
        "unpairedMsa": big_msa,
        "complex_components": [{"type": "protein", "unpairedMsa": big_msa}],
        "roster": big_roster,
        "_family_msa_requested": {"roster": big_roster},
        "msa_path": "/home/dalab/.biomodstack-dev/inputs/a.a3m",
    }
    job_prov = {
        "execution_plan_approval": {
            "approval_digest": "1" * 64,
            "plan": big_plan,
            "input_request": {"model_id": "protenix", "mode": "predict", "params": big_req},
        },
        "core_protein_requested_params": big_req,
        "selection_manifest": big_sel,
        "source_selection_manifest_path": "/home/dalab/.biomodstack-dev/inputs/sel/selection_manifest.json",
    }
    conn.execute(
        "INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?)",
        (
            "job-1",
            json.dumps(job_params),
            json.dumps(job_prov),
            "/home/dalab/.biomodstack-dev/bms_results/job-1",
            "/home/dalab/.biomodstack-dev/bms_results/job-1/child",
            "/home/dalab/.biomodstack-dev/inputs/sel/selection_manifest.json",
        ),
    )
    conn.execute(
        "INSERT INTO job_artifacts VALUES (?, ?, ?, ?)",
        (
            "art-1",
            "job-1",
            "/home/dalab/.biomodstack-dev/bms_results/job-1/manifest.json",
            json.dumps({"native_generation_manifest": big_native_manifest}),
        ),
    )
    residue_plddt = [90.0 + (i % 10) * 0.1 for i in range(600)]
    confidence_metrics = {
        "plddt": 91.2,
        "proteinbase": {
            "score": 0.88,
            "raw_evaluations": [{"metric": f"m{i}", "value": i * 0.5} for i in range(400)],
        },
    }
    conn.execute(
        "INSERT INTO designs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "design-1",
            "job-1",
            "/home/dalab/.biomodstack-dev/bms_results/job-1/d1.pdb",
            "/home/dalab/.biomodstack-dev/bms_results/job-1/d1.json",
            "/home/dalab/.biomodstack-dev/inputs/src.pdb",
            json.dumps([[0.1] * 20 for _ in range(20)]),
            json.dumps({"selection_manifest": big_sel}),
            json.dumps(residue_plddt),
            json.dumps(confidence_metrics),
        ),
    )
    conn.commit()
    conn.close()
    return {
        "big_msa": big_msa,
        "big_roster": big_roster,
        "big_plan": big_plan,
        "big_req": big_req,
        "big_native_manifest": big_native_manifest,
        "residue_plddt": residue_plddt,
        "confidence_metrics": confidence_metrics,
    }


def test_backfill_cli_dry_run_apply_idempotent_heavy_arrays_and_restore(tmp_path, monkeypatch):
    repo_root = Path(__file__).resolve().parents[3]
    scripts_dir = str(repo_root / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import backfill_storage_repair as backfill

    data_dir = tmp_path / "bms_data"
    data_dir.mkdir()
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    db_path = data_dir / "biomodstack.db"
    backup_path = tmp_path / "biomodstack.pre-repair.bak"

    fixtures = _create_backfill_fixture_db(db_path, data_dir)
    original_db_bytes = db_path.read_bytes()

    # 1. Dry-run must NOT modify DB or write blobs
    dry_report = backfill.run_backfill(db_path=db_path, data_dir=data_dir, apply=False)
    assert dry_report["dry_run"] is True
    assert dry_report["jobs_updated"] == 1
    assert dry_report["job_artifacts_updated"] == 1
    assert dry_report["designs_updated"] == 1
    assert dry_report["pae_matrices_cleared"] == 1
    assert dry_report["unique_blobs"] >= 5
    assert db_path.read_bytes() == original_db_bytes
    assert not (data_dir / "blobs").exists()

    # 2. CLI --apply without --backup must refuse (exit non-zero)
    with pytest.raises(SystemExit) as exc_info:
        backfill.main(["--db", str(db_path), "--data-dir", str(data_dir), "--apply"])
    assert exc_info.value.code != 0

    # 3. CLI --apply --backup creates backup and rewrites all tables cleanly
    rc = backfill.main([
        "--db", str(db_path),
        "--data-dir", str(data_dir),
        "--apply",
        "--backup", str(backup_path),
        "--json",
    ])
    assert rc == 0
    assert backup_path.is_file()

    conn = sqlite3.connect(str(db_path))
    j_params_raw, j_prov_raw, out_dir, child_out, sel_path = conn.execute(
        "SELECT params, provenance, output_dir, child_output_dir, source_selection_manifest_path FROM jobs WHERE id='job-1'"
    ).fetchone()
    j_params = json.loads(j_params_raw)
    j_prov = json.loads(j_prov_raw)
    assert out_dir == "bms_results/job-1"
    assert child_out == "bms_results/job-1/child"
    assert sel_path == "inputs/sel/selection_manifest.json"
    assert "unpairedMsa" not in j_params
    assert storage_blobs.load_blob_text(j_params["unpairedMsaPath"], data_dir=data_dir) == fixtures["big_msa"]
    assert storage_blobs.is_blob_ref(j_params["roster"])
    assert storage_blobs.hydrate_if_blob_ref(j_params["roster"], data_dir=data_dir) == fixtures["big_roster"]
    assert j_params["msa_path"] == "inputs/a.a3m"

    hydrated_approval = manifest_store.hydrate_execution_plan_approval(
        j_prov["execution_plan_approval"], require_inputs=True, require_plan=True, data_dir=data_dir
    )
    assert hydrated_approval["plan"] == fixtures["big_plan"]
    assert hydrated_approval["input_request"]["params"] == fixtures["big_req"]
    assert storage_blobs.hydrate_if_blob_ref(j_prov["core_protein_requested_params"], data_dir=data_dir) == fixtures["big_req"]
    assert "designs" not in j_prov["selection_manifest"]
    assert j_prov["selection_manifest"]["design_count"] == 40

    art_path, art_prov_raw = conn.execute(
        "SELECT storage_path, provenance FROM job_artifacts WHERE id='art-1'"
    ).fetchone()
    art_prov = json.loads(art_prov_raw)
    assert art_path == "bms_results/job-1/manifest.json"
    assert "native_generation_manifest" not in art_prov
    assert art_prov["native_generation_manifest_summary"]["artifact_count"] == 50
    manifest_blob_sha = art_prov["native_generation_manifest_summary"]["manifest_blob_sha256"]
    assert storage_blobs.load_blob_json(manifest_blob_sha, data_dir=data_dir) == fixtures["big_native_manifest"]

    d_pdb, d_json, d_src, d_pae, d_prov_raw = conn.execute(
        "SELECT pdb_path, json_path, source_pdb_path, pae_matrix, provenance FROM designs WHERE id='design-1'"
    ).fetchone()
    assert d_pdb == "bms_results/job-1/d1.pdb"
    assert d_json == "bms_results/job-1/d1.json"
    assert d_src == "inputs/src.pdb"
    assert d_pae is None
    d_prov = json.loads(d_prov_raw)
    assert "designs" not in d_prov["selection_manifest"]
    assert d_prov["selection_manifest"]["design_count"] == 40
    conn.close()

    # 4. Idempotent second run updates 0 rows
    second = backfill.run_backfill(
        db_path=db_path,
        data_dir=data_dir,
        apply=True,
        backup_path=tmp_path / "backup2.bak",
    )
    assert second["jobs_updated"] == 0
    assert second["job_artifacts_updated"] == 0
    assert second["designs_updated"] == 0

    # 5. --externalize-heavy-arrays externalizes residue_plddt & proteinbase.raw_evaluations
    heavy = backfill.run_backfill(
        db_path=db_path,
        data_dir=data_dir,
        apply=True,
        backup_path=tmp_path / "backup3.bak",
        externalize_heavy_arrays=True,
    )
    assert heavy["residue_plddt_externalized"] == 1
    assert heavy["proteinbase_raw_evals_externalized"] == 1
    conn = sqlite3.connect(str(db_path))
    compact_plddt_raw, compact_cm_raw = conn.execute(
        "SELECT residue_plddt, confidence_metrics FROM designs WHERE id='design-1'"
    ).fetchone()
    conn.close()
    compact_plddt = json.loads(compact_plddt_raw)
    compact_cm = json.loads(compact_cm_raw)
    assert storage_blobs.is_blob_ref(compact_plddt)
    assert storage_blobs.is_blob_ref(compact_cm["proteinbase"]["raw_evaluations"])
    assert storage_blobs.hydrate_if_blob_ref(compact_plddt, data_dir=data_dir) == fixtures["residue_plddt"]
    assert storage_blobs.hydrate_if_blob_ref(compact_cm["proteinbase"]["raw_evaluations"], data_dir=data_dir) == fixtures["confidence_metrics"]["proteinbase"]["raw_evaluations"]

    # 6. --restore reverts DB cleanly to exact pre-repair state
    rc_restore = backfill.main(["--db", str(db_path), "--restore", str(backup_path)])
    assert rc_restore == 0
    conn = sqlite3.connect(str(db_path))
    restored_out, = conn.execute("SELECT output_dir FROM jobs WHERE id='job-1'").fetchone()
    restored_pae, = conn.execute("SELECT pae_matrix FROM designs WHERE id='design-1'").fetchone()
    conn.close()
    assert restored_out == "/home/dalab/.biomodstack-dev/bms_results/job-1"
    assert restored_pae is not None
