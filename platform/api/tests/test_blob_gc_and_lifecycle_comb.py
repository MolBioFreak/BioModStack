"""Deep-comb regression tests for Lane F: blob GC, bms/cli_db env precedence, and lifecycle mutations."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parent.parent
for _p in (str(REPO_ROOT), str(API_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cli_db
import database as db
from db_dialect import create_bms_async_engine
import experiment_database
import experiment_migrations
from experiment_models import ExperimentIdempotencyClaim, ExperimentResource
from experiment_services import canonical_json
import metric_models
from routers import analytics as analytics_router
from routers import designs as designs_router
from routers import jobs as jobs_router
from services import cohort_structural_analytics as cohort_analytics
from services import job_submission
from services.storage_blobs import (
    BLOB_REF_KEY,
    blob_path,
    gc_unreferenced_blobs,
    load_blob_json,
    load_blob_text,
    store_blob_json,
    store_blob_text,
)
import worker as bms_worker


def _backdate(path: Path, age_seconds: int = 86_400 * 30) -> None:
    old = time.time() - age_seconds
    os.utime(path, (old, old))


# ---------------------------------------------------------------------------
# 1. Blob GC completeness across biomodstack.db + experiments.db + transitive
# ---------------------------------------------------------------------------

def test_blob_gc_protects_all_core_and_experiments_references_and_transitive_blobs(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    init_res = cli_db.init_database(data_dir=data_dir, include_experiments=True)
    assert init_res["ok"] is True
    core_db = data_dir / "biomodstack.db"
    exp_db = data_dir / "experiments.db"
    assert core_db.is_file()
    assert exp_db.is_file()

    live_refs: list[tuple[dict, str]] = []  # (ref, kind)

    def _blob_file(ref: dict) -> Path:
        return blob_path(ref["sha256"], ext=ref["ext"], data_dir=data_dir)

    def _mk_json_blob(tag: str, extra: dict | None = None) -> dict:
        payload = {"tag": tag, "pad": "x" * 64, **(extra or {})}
        ref = store_blob_json(payload, data_dir=data_dir)
        _backdate(_blob_file(ref))
        live_refs.append((ref, "json"))
        return ref

    def _mk_a3m_blob(tag: str) -> dict:
        ref = store_blob_text(f">q_{tag}\nMKTVRQERLKSIVRILERSKEPVSGAQLAEELSVSRQVIVQDIAYLRSLGYNIVATPRGYVLAGG\n", ext="a3m", data_dir=data_dir)
        _backdate(_blob_file(ref))
        live_refs.append((ref, "text"))
        return ref

    # Core DB references across every critical table
    ref_job_roster = _mk_json_blob("job_roster")
    ref_job_unpaired_msa = _mk_a3m_blob("job_unpaired")
    ref_job_paired_msa = _mk_a3m_blob("job_paired")
    # Transitive chain: jobs.provenance -> requested_params.json.gz -> nested .a3m.gz + nested .json.gz
    ref_transitive_a3m = _mk_a3m_blob("transitive_a3m")
    ref_transitive_inner = _mk_json_blob("transitive_inner")
    ref_job_requested = _mk_json_blob(
        "job_requested_outer",
        extra={
            "unpairedMsaPath": ref_transitive_a3m["rel_path"],
            "nested_payload": ref_transitive_inner,
        },
    )
    ref_design_plddt = _mk_json_blob("design_residue_plddt")
    ref_design_conf = _mk_json_blob("design_raw_eval")
    ref_design_prov = _mk_json_blob("design_prov")
    ref_artifact_path = _mk_a3m_blob("job_artifact_path")
    ref_cm_record = _mk_json_blob("cm_record_payload")
    ref_analysis_run = _mk_json_blob("analysis_run_inline")
    ref_card_payload = _mk_json_blob("project_job_card_payload")
    ref_snapshot = _mk_json_blob("viewer_snapshot_payload")
    ref_exec_target = _mk_json_blob("exec_target_meta")
    ref_dynamic_blob = _mk_json_blob("dynamic_fallback_ref")
    ref_dynamic_path = _mk_a3m_blob("dynamic_fallback_path")

    def _insert_row(c: sqlite3.Connection, table: str, values: dict) -> None:
        info = c.execute(f"PRAGMA table_info({table})").fetchall()
        row = dict(values)
        for _, col_name, col_type, notnull, dflt_val, _ in info:
            if col_name in row:
                continue
            if notnull and dflt_val is None:
                up = str(col_type or "").upper()
                if "INT" in up or "BOOL" in up:
                    row[col_name] = 1
                elif "REAL" in up or "FLOA" in up:
                    row[col_name] = 0.0
                elif "sha256" in col_name.lower() or "digest" in col_name.lower():
                    row[col_name] = "a" * 64
                else:
                    row[col_name] = "stub"
        cols = list(row.keys())
        placeholders = ", ".join("?" for _ in cols)
        col_sql = ", ".join(cols)
        c.execute(f"INSERT INTO {table} ({col_sql}) VALUES ({placeholders})", [row[k] for k in cols])

    now_iso = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(str(core_db))
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        _insert_row(conn, "jobs", {
            "id": "job-live-1",
            "name": "live-job",
            "status": "completed",
            "queue_status": "completed",
            "model_id": "protenix",
            "mode": "predict",
            "params": json.dumps({
                "roster": ref_job_roster,
                "unpairedMsaPath": ref_job_unpaired_msa["rel_path"],
                "complex_components": [{"pairedMsaPath": ref_job_paired_msa["rel_path"]}],
            }),
            "provenance": json.dumps({"core_protein_requested_params": ref_job_requested}),
            "output_dir": "bms_results/job-live-1",
        })
        _insert_row(conn, "designs", {
            "id": "des-live-1",
            "job_id": "job-live-1",
            "name": "design_1",
            "pdb_path": "bms_results/job-live-1/design_1.cif",
            "residue_plddt": json.dumps(ref_design_plddt),
            "confidence_metrics": json.dumps({"proteinbase": {"raw_evaluations": ref_design_conf}}),
            "provenance": json.dumps({"raw": ref_design_prov}),
        })
        _insert_row(conn, "job_artifacts", {
            "id": "art-live-1",
            "owner_job_id": "job-live-1",
            "attempt": 0,
            "logical_path": "msa/chain_a.a3m.gz",
            "storage_path": ref_artifact_path["rel_path"],
            "sha256": "0" * 64,
            "bytes": 128,
            "media_type": "application/gzip",
            "provenance": json.dumps({}),
            "created_at": now_iso,
        })
        _insert_row(conn, "conformational_mapping_requests", {
            "request_id": "cm-req-1",
            "job_id": "job-live-1",
            "request_sha256": "1" * 64,
            "coordinate_plan_sha256": "2" * 64,
            "request_json": "{}",
            "coordinate_plan_json": "{}",
            "progress_json": "{}",
            "created_at": now_iso,
            "updated_at": now_iso,
        })
        _insert_row(conn, "conformational_mapping_records", {
            "id": "cm-rec-1",
            "request_id": "cm-req-1",
            "content_sha256": "2" * 64,
            "payload_json": json.dumps(ref_cm_record),
            "created_at": now_iso,
        })
        _insert_row(conn, "analysis_runs", {
            "id": "ar-1",
            "subject_kind": "job",
            "subject_id": "job-live-1",
            "params_json": "{}",
            "params_hash": "3" * 64,
            "cache_key": "ck-1",
            "result_inline_json": json.dumps(ref_analysis_run),
            "queued_at": now_iso,
        })
        _insert_row(conn, "project_job_cards", {
            "id": "card-1",
            "project_id": "proj-1",
            "card_state": "draft",
            "payload_kind": "core_job",
            "editor_state": "{}",
            "submission_payload": json.dumps(ref_card_payload),
            "settings_summary": "[]",
            "execution_policy": "{}",
            "run_history_job_ids": "[]",
            "created_at": now_iso,
            "updated_at": now_iso,
        })
        _insert_row(conn, "viewer_snapshots", {
            "id": "snap-1",
            "job_id": "job-live-1",
            "schema_version": 2,
            "snapshot_sha256": "4" * 64,
            "snapshot_json": json.dumps(ref_snapshot),
            "created_at": now_iso,
        })
        _insert_row(conn, "execution_targets", {
            "id": "et-1",
            "provider_metadata": json.dumps({"blob": ref_exec_target["sha256"]}),
            "capabilities": "{}",
            "pricing": "{}",
            "created_at": now_iso,
            "updated_at": now_iso,
        })
        # Dynamic fallback safety-net table NOT in CORE_DB_BLOB_SCAN_COLUMNS
        conn.execute("CREATE TABLE custom_future_table (id TEXT PRIMARY KEY, payload TEXT, path_col TEXT)")
        conn.execute(
            "INSERT INTO custom_future_table (id, payload, path_col) VALUES (?, ?, ?)",
            ("f1", json.dumps(ref_dynamic_blob), ref_dynamic_path["rel_path"]),
        )
        conn.commit()
    finally:
        conn.close()

    # Experiments DB: populate ALL 13 compacted JSON tables + artifacts/artifact_blobs
    exp_refs = {
        name: _mk_json_blob(f"exp_{name}")
        for name in (
            "workflow_setup_contexts",
            "idempotency_claims",
            "workflow_drafts",
            "revisions",
            "workflow_plan_authority",
            "workflow_preparations",
            "run_events",
            "run_attempts",
            "validations",
            "dispatch_outbox",
            "launch_contexts",
            "domain_adapter_receipts",
            "audit_events",
            "artifacts_prov",
            "artifact_blob",
        )
    }
    later_iso = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    econn = sqlite3.connect(str(exp_db))
    try:
        econn.execute("PRAGMA foreign_keys=OFF")
        _insert_row(econn, "workflow_setup_contexts", {"setup_context_id": "sc1", "relationship_kind": "primary", "setup_destination": "/submit?model=protenix", "capability_contract_json": json.dumps(exp_refs["workflow_setup_contexts"]), "draft_json": "{}", "created_at": now_iso, "updated_at": now_iso})
        _insert_row(econn, "idempotency_claims", {"scope": "s1", "idempotency_key": "k1", "response_json": json.dumps(exp_refs["idempotency_claims"]), "created_at": now_iso})
        _insert_row(econn, "workflow_drafts", {"resource_id": "wd1", "canonical_payload": json.dumps(exp_refs["workflow_drafts"]), "created_at": now_iso, "updated_at": now_iso})
        _insert_row(econn, "revisions", {"resource_id": "rev1", "revision_number": 1, "canonical_payload": json.dumps(exp_refs["revisions"]), "provenance_json": "{}", "created_at": now_iso})
        _insert_row(econn, "workflow_plan_authority", {"workflow_id": "wpa1", "capability_contract_json": json.dumps(exp_refs["workflow_plan_authority"]), "created_at": now_iso})
        _insert_row(econn, "workflow_preparations", {"resource_id": "wp1", "validation_status": "valid", "normalized_request_json": json.dumps(exp_refs["workflow_preparations"]), "validation_receipt_json": "{}", "created_at": now_iso})
        _insert_row(econn, "run_events", {"workflow_run_id": "run1", "sequence_number": 1, "payload_json": json.dumps(exp_refs["run_events"]), "created_at": now_iso})
        _insert_row(econn, "run_attempts", {"resource_id": "ra1", "attempt_number": 1, "state": "completed", "external_binding_receipt_json": json.dumps(exp_refs["run_attempts"]), "created_at": now_iso})
        _insert_row(econn, "validations", {"resource_id": "val1", "outcome": "valid", "receipt_json": json.dumps(exp_refs["validations"]), "created_at": now_iso})
        _insert_row(econn, "dispatch_outbox", {"id": "do1", "status": "acknowledged", "payload_json": json.dumps(exp_refs["dispatch_outbox"]), "created_at": now_iso, "updated_at": now_iso})
        _insert_row(econn, "launch_contexts", {"launch_context_id": "lc1", "contract_version": "1", "state": "consumed", "claim_token": "tok-1", "claimed_at": now_iso, "canonical_job_id": "job-live-1", "binding_receipt_json": json.dumps(exp_refs["launch_contexts"]), "consumed_at": now_iso, "issued_at": now_iso, "expires_at": later_iso})
        _insert_row(econn, "domain_adapter_receipts", {"resource_id": "dar1", "receipt_json": json.dumps(exp_refs["domain_adapter_receipts"]), "created_at": now_iso})
        _insert_row(econn, "audit_events", {"id": "ae1", "payload_json": json.dumps(exp_refs["audit_events"]), "created_at": now_iso})
        _insert_row(econn, "artifacts", {"resource_id": "art1", "blob_sha256": exp_refs["artifact_blob"]["sha256"], "provenance_json": json.dumps(exp_refs["artifacts_prov"]), "created_at": now_iso})
        econn.commit()
    finally:
        econn.close()

    # Unreferenced orphans: 2 old storage_blobs + 1 fresh grace-protected + 1 old legacy manifest
    orphan_old_json = store_blob_json({"orphan": "old_json"}, data_dir=data_dir)
    orphan_old_json_path = _blob_file(orphan_old_json)
    _backdate(orphan_old_json_path)

    orphan_old_a3m = store_blob_text(">orphan\nACDEFGHIKLMNPQRSTVWY\n", ext="a3m", data_dir=data_dir)
    orphan_old_a3m_path = _blob_file(orphan_old_a3m)
    _backdate(orphan_old_a3m_path)

    orphan_fresh = store_blob_json({"orphan": "fresh_in_flight"}, data_dir=data_dir)
    orphan_fresh_path = _blob_file(orphan_fresh)

    legacy_orphan_sha = "f" * 64
    legacy_orphan_path = data_dir / "remote-execution" / "manifest-store" / "v1" / "ff" / f"{legacy_orphan_sha}.json"
    legacy_orphan_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_orphan_path.write_text("{}", encoding="utf-8")
    _backdate(legacy_orphan_path)

    # 1) storage_blobs.gc_unreferenced_blobs() auto-scans BOTH DBs + transitive
    sb_dry = gc_unreferenced_blobs(grace_seconds=3600, dry_run=True, data_dir=data_dir)
    assert sb_dry["referenced_files"] == len(live_refs)
    assert sb_dry["grace_protected_files"] == 1
    assert sb_dry["candidate_files"] == 2
    assert set(sb_dry["candidates"]) == {orphan_old_json["rel_path"], orphan_old_a3m["rel_path"]}

    # 2) cli_db.gc_blobs() dry-run covers storage_blobs + legacy manifest-store
    cli_dry = cli_db.gc_blobs(data_dir=data_dir, apply=False, min_age_seconds=3600)
    assert cli_dry["ok"] is True
    assert cli_dry["stores"]["storage_blobs"]["referenced"] == len(live_refs)
    assert cli_dry["stores"]["storage_blobs"]["orphans"] == 2
    assert cli_dry["stores"]["manifest-store"]["orphans"] == 1
    assert cli_dry["skipped_recent_count"] == 1
    assert cli_dry["deleted_count"] == 0

    # 3) cli_db.gc_blobs() apply deletes ONLY the 3 old orphans, ZERO live data loss!
    cli_apply = cli_db.gc_blobs(data_dir=data_dir, apply=True, min_age_seconds=3600)
    assert cli_apply["deleted_count"] == 3
    assert not orphan_old_json_path.exists()
    assert not orphan_old_a3m_path.exists()
    assert not legacy_orphan_path.exists()
    assert orphan_fresh_path.is_file()  # grace-protected!

    for ref, kind in live_refs:
        p = _blob_file(ref)
        assert p.is_file(), f"Live blob lost during GC: {ref}"
        if kind == "json":
            assert load_blob_json(ref, data_dir=data_dir)["tag"]
        else:
            assert ">q_" in load_blob_text(ref, data_dir=data_dir)

    # 4) Fail-closed when experiments.db is corrupt/unreadable
    exp_db.write_bytes(b"not-a-valid-sqlite-database")
    with pytest.raises(sqlite3.DatabaseError):
        gc_unreferenced_blobs(grace_seconds=0, dry_run=False, data_dir=data_dir)
    with pytest.raises(sqlite3.DatabaseError):
        cli_db.gc_blobs(data_dir=data_dir, apply=True, min_age_seconds=0)
    assert orphan_fresh_path.is_file()


# ---------------------------------------------------------------------------
# 2. scripts/bms & cli_db.py env/flag precedence over core-runtime.env
# ---------------------------------------------------------------------------

def test_scripts_bms_and_cli_db_env_and_flag_precedence(tmp_path: Path, monkeypatch) -> None:
    fake_home = tmp_path / "home"
    cfg_dir = fake_home / ".config" / "biomodstack"
    cfg_dir.mkdir(parents=True)
    decoy_dir = tmp_path / "decoy_profile_root"

    # Decoy core-runtime.env AND decoy install_profile.json pointing at /tmp/.../decoy_profile_root
    (cfg_dir / "core-runtime.env").write_text(
        f"BMS_DATA={decoy_dir}\n"
        f"BMS_DB_PATH={decoy_dir / 'biomodstack.db'}\n"
        f"BMS_EXPERIMENT_DB_PATH={decoy_dir / 'experiments.db'}\n"
        f"BMS_DATABASE_URL=sqlite:///{decoy_dir / 'biomodstack.db'}\n"
        f"BMS_RESULTS_DIR={decoy_dir / 'bms_results'}\n",
        encoding="utf-8",
    )
    (cfg_dir / "install_profile.json").write_text(
        json.dumps({"data_root": str(decoy_dir), "db_path": str(decoy_dir / "biomodstack.db")}),
        encoding="utf-8",
    )

    bms_script = str(REPO_ROOT / "scripts" / "bms")
    base_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(fake_home),
        "XDG_CONFIG_HOME": str(fake_home / ".config"),
        "BMS_API_PYTHON": sys.executable,
    }

    def _run_bms(args: list[str], extra_env: dict[str, str]) -> dict:
        env = {**base_env, **extra_env}
        proc = subprocess.run([bms_script, *args], env=env, capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"bms {args} failed ({proc.returncode}):\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
        return json.loads(proc.stdout)

    # Case A: BMS_DATA_DIR overrides core-runtime.env & install_profile.json across all 4 subcommands
    target_a = tmp_path / "target_a"
    init_a = _run_bms(["db", "init", "--json"], {"BMS_DATA_DIR": str(target_a)})
    assert Path(init_a["target"]) == (target_a / "biomodstack.db").resolve()
    assert (target_a / "experiments.db").is_file()

    doc_a = _run_bms(["db", "doctor", "--json"], {"BMS_DATA_DIR": str(target_a)})
    assert doc_a["ok"] is True
    assert Path(doc_a["target"]) == (target_a / "biomodstack.db").resolve()

    bak_a = _run_bms(["db", "backup", "--json"], {"BMS_DATA_DIR": str(target_a)})
    assert bak_a["ok"] is True
    assert Path(bak_a["source"]) == (target_a / "biomodstack.db").resolve()
    assert Path(bak_a["destination"]).parent == (target_a / "backups").resolve()

    gc_a = _run_bms(["db", "gc-blobs", "--json"], {"BMS_DATA_DIR": str(target_a)})
    assert gc_a["ok"] is True
    assert Path(gc_a["data_root"]) == target_a.resolve()
    assert not decoy_dir.exists()

    # Case B: BMS_DATA_DIR beats ambient BMS_DATA
    target_b = tmp_path / "target_b"
    init_b = _run_bms(["db", "init", "--json"], {"BMS_DATA": str(decoy_dir), "BMS_DATA_DIR": str(target_b)})
    assert Path(init_b["target"]) == (target_b / "biomodstack.db").resolve()
    assert not decoy_dir.exists()

    # Case C: BMS_DB_PATH overrides core-runtime.env
    target_c = tmp_path / "target_c" / "custom.db"
    init_c = _run_bms(["db", "init", "--json"], {"BMS_DB_PATH": str(target_c)})
    assert Path(init_c["target"]) == target_c.resolve()
    assert (target_c.parent / "experiments.db").is_file()
    assert not decoy_dir.exists()

    # Case D: explicit CLI --data-dir overrides ambient BMS_DATA_DIR + BMS_DB_PATH + BMS_DATABASE_URL
    target_d = tmp_path / "target_d"
    init_d = _run_bms(
        ["db", "init", "--data-dir", str(target_d), "--json"],
        {
            "BMS_DATA_DIR": str(target_a),
            "BMS_DB_PATH": str(target_c),
            "BMS_DATABASE_URL": f"sqlite:///{decoy_dir / 'biomodstack.db'}",
        },
    )
    assert Path(init_d["target"]) == (target_d / "biomodstack.db").resolve()
    assert (target_d / "experiments.db").is_file()
    assert not decoy_dir.exists()

    # Case E: in-process cli_db.main() does not leak env mutations
    monkeypatch.setenv("BMS_DATA_DIR", str(target_a))
    monkeypatch.delenv("BMS_DB_PATH", raising=False)
    rc = cli_db.main(["doctor", "--data-dir", str(target_d), "--json"])
    assert rc == 0
    assert os.environ.get("BMS_DATA_DIR") == str(target_a)
    assert "BMS_DB_PATH" not in os.environ


# ---------------------------------------------------------------------------
# 3. Job/Design deletion cascades: zero orphaned metrics & zero FK violations
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("enable_fk_pragma", [True, False])
async def test_delete_job_permanently_cascades_metrics_and_dependent_tables(
    tmp_path: Path, enable_fk_pragma: bool
) -> None:
    db_path = tmp_path / f"cascade_fk_{int(enable_fk_pragma)}.db"
    eng = create_bms_async_engine(f"sqlite+aiosqlite:///{db_path}")
    sf = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)
            await metric_models.ensure_metric_tables(conn)
            await db.ensure_project_job_cards_tables(conn)

        out_parent = tmp_path / "bms_results" / "parent_out"
        out_child = tmp_path / "bms_results" / "child_out"
        out_parent.mkdir(parents=True)
        out_child.mkdir(parents=True)

        async with sf() as session:
            session.add_all([
                db.Job(id="j-parent", name="parent", status="completed", model_id="protenix", mode="predict", output_dir=str(out_parent), params={}),
                db.Job(id="j-child", name="child", status="completed", model_id="protenix", mode="predict", parent_job_id="j-parent", output_dir=str(out_child), params={}),
                db.Job(id="j-keep", name="keep", status="completed", model_id="protenix", mode="predict", output_dir=str(tmp_path / "keep"), params={}),
            ])
            await session.flush()
            session.add_all([
                db.Design(id="d-parent", job_id="j-parent", name="dp", pdb_path="p.cif"),
                db.Design(id="d-child", job_id="j-child", name="dc", pdb_path="c.cif"),
                db.Design(id="d-keep", job_id="j-keep", name="dk", pdb_path="k.cif"),
            ])
            await session.flush()
            await metric_models.upsert_design_metrics(session, "d-parent", [{"namespace": "core", "metric_key": "ipsae_min", "value": 0.71}])
            await metric_models.upsert_design_metrics(session, "d-child", [{"namespace": "core", "metric_key": "pdockq2", "value": 0.82}])
            await metric_models.upsert_design_metrics(session, "d-keep", [{"namespace": "core", "metric_key": "lis", "value": 0.91}])
            await metric_models.upsert_job_metrics(session, "j-parent", [{"namespace": "summary", "metric_key": "best_ipsae", "value": 0.71}])
            await metric_models.upsert_job_metrics(session, "j-child", [{"namespace": "summary", "metric_key": "best_pdockq2", "value": 0.82}])
            await metric_models.upsert_job_metrics(session, "j-keep", [{"namespace": "summary", "metric_key": "best_lis", "value": 0.91}])

            session.add(db.ViewerSnapshotRecord(id="vs-1", job_id="j-parent", label="snap", created_by="u1", snapshot_sha256="a" * 64, snapshot_json={"k": 1}))
            session.add(db.ExternalResultImport(id="ext-1", provider_id="p", resource_type="r", provider_job_id="pj1", source_path="s", source_fingerprint="a" * 64, run_metadata_sha256="b" * 64, bms_job_id="j-parent", dataset_name="ds"))
            session.add(db.JobArtifact(id="ja-1", owner_job_id="j-parent", attempt=0, logical_path="a.cif", storage_path="bms_results/a.cif", sha256="c" * 64, bytes=10, media_type="text/plain", provenance={}))
            session.add(db.ProjectJobCard(id="pjc-1", project_id="proj1", name="c", model_id="protenix", mode="predict", native_route="/protein/protenix", active_job_id="j-parent", source_job_id="j-child"))
            session.add(db.ConformationalMappingRequest(request_id="cmr-1", job_id="j-parent", principal_id="u1", backend="protenix_v2_ensemble", status="completed", request_sha256="d" * 64, coordinate_plan_sha256="e" * 64, resume_key="rk-1", result_contract_id="conformational_mapping_protenix_v1", request_json={}, coordinate_plan_json={}))
            await session.flush()
            session.add(db.ConformationalMappingRecord(id="cmrec-1", request_id="cmr-1", record_type="t", record_key="k", content_sha256="e" * 64, payload_json={}))
            session.add(db.ConformationalMappingArtifact(artifact_id="cmart-1", request_id="cmr-1", role="structure", relative_path="a.cif", storage_path="bms_results/a.cif", content_sha256="f" * 64, size_bytes=10, media_type="chemical/x-mmcif", metadata_json={}))
            session.add(db.ConformationalMappingLandscapeRow(id="cmlr-1", request_id="cmr-1", candidate_id="c1", entity_instance_id="e1", auth_asym_id="A", auth_seq_id="1", insertion_code="", sequence_index=0, wt="M", mutation_aa="A", scoreable=True, status="ok", provenance_json={}))
            session.add(db.ConformationalMappingStateLandscapeAnalysisHeader(request_id="cmr-1", analysis_id="an-1", content_sha256="1" * 64, source_ensemble_sha256="2" * 64, source_landscape_sha256="3" * 64, source_structure_map_sha256="4" * 64, comparison_sha256="5" * 64, formula_version="v1", formula_sha256="6" * 64, policy_sha256="7" * 64, comparison_mode="pairwise", comparison_target_id="t1", comparison_scope="all", pair_count=1, row_count=1, exclusion_count=0, reference_backend_coordinates_json={}))
            await session.flush()
            session.add(db.ConformationalMappingStateLandscapeAnalysisPair(request_id="cmr-1", analysis_id="an-1", pair_id="pair-1", candidate_a_id="c1", candidate_b_id="c2"))
            await session.flush()
            session.add(db.ConformationalMappingStateLandscapeAnalysisRow(id="cmar-1", request_id="cmr-1", analysis_id="an-1", pair_id="pair-1", target_id="t1", candidate_a_id="c1", candidate_b_id="c2", entity_instance_id="e1", auth_asym_id="A", auth_seq_id=1, insertion_code="", sequence_index=0, validated_wt="M", metrics_json={}, availability_json={}))
            await session.commit()

        async with sf() as session:
            if not enable_fk_pragma:
                await session.execute(text("PRAGMA foreign_keys=OFF"))
            resp = await jobs_router.delete_job_permanently("j-parent", session=session)
            assert resp["job_id"] == "j-parent"
            assert resp["children_deleted"] == 1

        # Verify zero orphans and zero FK violations
        raw_conn = sqlite3.connect(str(db_path))
        try:
            assert raw_conn.execute("PRAGMA foreign_key_check").fetchall() == []
            assert raw_conn.execute("SELECT id FROM jobs").fetchall() == [("j-keep",)]
            assert raw_conn.execute("SELECT id FROM designs").fetchall() == [("d-keep",)]
            assert raw_conn.execute("SELECT design_id FROM design_metrics").fetchall() == [("d-keep",)]
            assert raw_conn.execute("SELECT job_id FROM job_metrics").fetchall() == [("j-keep",)]
            assert raw_conn.execute("SELECT COUNT(*) FROM viewer_snapshots").fetchone()[0] == 0
            assert raw_conn.execute("SELECT COUNT(*) FROM job_artifacts").fetchone()[0] == 0
            assert raw_conn.execute("SELECT COUNT(*) FROM conformational_mapping_requests").fetchone()[0] == 0
            assert raw_conn.execute("SELECT COUNT(*) FROM conformational_mapping_state_landscape_analysis_rows").fetchone()[0] == 0
            assert raw_conn.execute("SELECT bms_job_id FROM external_result_imports WHERE id='ext-1'").fetchone() == (None,)
            assert raw_conn.execute("SELECT active_job_id, source_job_id FROM project_job_cards WHERE id='pjc-1'").fetchone() == (None, None)
        finally:
            raw_conn.close()
    finally:
        await eng.dispose()


# ---------------------------------------------------------------------------
# 4. Job clone / resubmit / resume with externalized MSAs & __bms_blob_ref__
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_resubmit_and_resume_with_externalized_msas_and_blob_refs(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("BMS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BMS_DATA", str(tmp_path))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(tmp_path / "bms_results"))
    monkeypatch.setenv("BMS_WEIGHTS_ROOT", str(tmp_path / "weights"))
    ckpt = tmp_path / "weights" / "protenix" / "checkpoint" / "protenix-v2.pt"
    ckpt.parent.mkdir(parents=True, exist_ok=True)
    ckpt.write_bytes(b"stub")

    db_path = tmp_path / "biomodstack.db"
    eng = create_bms_async_engine(f"sqlite+aiosqlite:///{db_path}")
    sf = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)

        msa_ref = store_blob_text(">q\nMKTVRQERLKSIVRILERSKEPVSGAQLAEELSVSRQVIVQDIAYLRSLGYNIVATPRGYVLAGG\n", ext="a3m", data_dir=tmp_path)
        large_roster = {"molecule": "protein", "rows": [{"id": f"r{i}", "sequence": "MKTVRQERLKSIVRILERSKEPVS" * 8} for i in range(120)]}
        roster_ref = store_blob_json(large_roster, data_dir=tmp_path)
        req_params_payload = {"sequence": "MKTVRQERLKSIVRILERSKEPVS", "unpairedMsaPath": msa_ref["rel_path"], "pad": "Z" * 10_000}
        req_params_ref = store_blob_json(req_params_payload, data_dir=tmp_path)

        src_out = tmp_path / "bms_results" / "src_job"
        src_out.mkdir(parents=True)

        async with sf() as session:
            src_job = db.Job(
                id="job-src-1",
                name="protenix_src",
                status="cancelled",
                model_id="protenix",
                mode="predict",
                output_dir="bms_results/src_job",
                params={
                    "sequence": "MKTVRQERLKSIVRILERSKEPVSGAQLAEELSVSRQVIVQDIAYLRSLGYNIVATPRGYVLAGG",
                    "unpairedMsaPath": msa_ref["rel_path"],
                    "roster": roster_ref,
                    "permanent_delete_cleanup": {"state": "pending"},
                    "cancellation_receipt": {"reason": "old"},
                },
                provenance={
                    "core_protein_requested_params": req_params_ref,
                },
            )
            session.add(src_job)
            await session.commit()

        # 1) Resubmit preserves externalized .a3m.gz path, dedups roster blob, strips stale markers
        async with sf() as session:
            orig = await session.get(db.Job, "job-src-1")
            res = await job_submission.create_resubmitted_job(
                orig, "job-src-1", session, placement=None, grant_access=lambda _id, prov: prov
            )
            new_job = await session.get(db.Job, res["new_job_id"])
            assert new_job is not None
            assert new_job.params["unpairedMsaPath"] == msa_ref["rel_path"]
            assert new_job.params["roster"][BLOB_REF_KEY] is True
            assert new_job.params["roster"]["sha256"] == roster_ref["sha256"]
            assert "permanent_delete_cleanup" not in new_job.params
            assert "cancellation_receipt" not in new_job.params
            assert new_job.provenance["core_protein_requested_params"]["sha256"] == req_params_ref["sha256"]

        # 2) Resume with inline unpairedMsa override clears stale unpairedMsaPath (no conflicting pair!)
        async with sf() as session:
            orig = await session.get(db.Job, "job-src-1")
            resumed = await job_submission.create_resumed_job(
                orig,
                "job-src-1",
                session,
                requested_name_suffix="_fork",
                param_overrides={"unpairedMsa": ">override\nMKTVRQERLKSIVRILERSKEPVS\n"},
                effective_from_stage=None,
                fresh_execution=True,
                target_changed=False,
                source_changed=False,
                execution_target_id=None,
                execution_source_revision=None,
                execution_source_tree=None,
                grant_access=lambda _id, prov: prov,
            )
            forked = await session.get(db.Job, resumed["new_job_id"])
            assert forked is not None
            assert "unpairedMsaPath" not in forked.params
            assert ">override" in forked.params["unpairedMsa"]
            assert forked.params["roster"]["sha256"] == roster_ref["sha256"]
            assert "permanent_delete_cleanup" not in forked.params

        # 3) Missing referenced blob fails cleanly with 422 (not 500 FileNotFoundError)
        blob_path(roster_ref["sha256"], ext=roster_ref["ext"], data_dir=tmp_path).unlink()
        async with sf() as session:
            orig = await session.get(db.Job, "job-src-1")
            with pytest.raises(HTTPException) as exc_info:
                await job_submission.create_resubmitted_job(
                    orig, "job-src-1", session, placement=None, grant_access=lambda _id, prov: prov
                )
            assert exc_info.value.status_code == 422
    finally:
        await eng.dispose()


# ---------------------------------------------------------------------------
# 5. Export & serialization hygiene: no __bms_blob_ref__ leaks + 7 universal metrics
# ---------------------------------------------------------------------------

def test_exports_strip_blob_refs_and_include_all_seven_universal_metrics(tmp_path: Path) -> None:
    blob_ref = store_blob_json({"raw": [1, 2, 3]}, data_dir=tmp_path)
    design = db.Design(
        id="d-exp-1",
        job_id="j-exp-1",
        name="binder_001",
        pdb_path="bms_results/j-exp-1/binder_001.cif",
        plddt_overall=88.5,
        ptm=0.84,
        iptm=0.79,
        ipsae=0.75,
        ipsae_min=0.71,
        pdockq=0.68,
        pdockq2=0.72,
        lis=0.64,
        ranking_score=0.89,
        buried_sasa=1420.5,
        interface_ddg=-18.4,
        residue_plddt=blob_ref,
        confidence_metrics={
            "raw_evaluations": blob_ref,
            "proteinbase": {"eval_count": 5, "raw_evaluations": blob_ref},
        },
        provenance={"source": "protenix", "archived_blob": blob_ref},
    )
    universal_expected = {
        "ipsae_min": 0.71,
        "pdockq": 0.68,
        "pdockq2": 0.72,
        "lis": 0.64,
        "ranking_score": 0.89,
        "buried_sasa": 1420.5,
        "interface_ddg": -18.4,
    }

    # 1) DesignResponse JSON contains zero __bms_blob_ref__ and exposes all 7 universal metrics
    resp = designs_router._design_to_response(design)
    dumped = resp.model_dump(mode="json")
    assert BLOB_REF_KEY not in json.dumps(dumped)
    assert dumped["residue_plddt"] is None
    assert dumped["confidence_metrics"]["raw_evaluations"] is None
    assert dumped["confidence_metrics"]["proteinbase"]["eval_count"] == 5
    assert dumped["confidence_metrics"]["proteinbase"]["raw_evaluations"] is None
    assert dumped["provenance"]["archived_blob"] is None
    for k, expected in universal_expected.items():
        assert dumped[k] == pytest.approx(expected)

    # 2) Plotly metrics & analytics.extract_metrics include all 7 universal metrics
    plotly_m = designs_router._build_plotly_metrics(design)
    extracted_m = analytics_router.extract_metrics([design])
    for k, expected in universal_expected.items():
        assert plotly_m[k] == pytest.approx(expected)
        assert extracted_m[k] == [pytest.approx(expected)]
        assert k in designs_router._BASE_PLOTLY_METADATA

    # 3) Cohort TSV export includes all 7 universal metrics and never stringifies blob refs
    tsv = cohort_analytics.render_cohort_tsv({
        "models": [{
            "job_id": "j-exp-1",
            "job_name": "job",
            "design_id": "d-exp-1",
            "design_name": "binder_001",
            "display_label": "S1",
            "iptm": 0.79,
            "ptm": 0.84,
            "ipsae": 0.75,
            **universal_expected,
            "conf_score": blob_ref,
        }]
    })
    assert BLOB_REF_KEY not in tsv
    header, row = [ln.split("\t") for ln in tsv.splitlines() if ln.strip()]
    row_map = dict(zip(header, row))
    for k, expected in universal_expected.items():
        assert k in header
        assert float(row_map[k]) == pytest.approx(expected)
    assert row_map["conf_score"] == ""


# ---------------------------------------------------------------------------
# 6. worker.py maintenance loop: WAL, optimize, idempotency prune, error retry
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_worker_sqlite_maintenance_prunes_claims_and_recovers_from_errors(
    tmp_path: Path, monkeypatch
) -> None:
    core_path = tmp_path / "core.db"
    exp_path = tmp_path / "experiments.db"
    experiment_migrations.run_all(exp_path)

    core_eng = create_bms_async_engine(f"sqlite+aiosqlite:///{core_path}")
    exp_eng = experiment_database.create_experiment_engine(f"sqlite+aiosqlite:///{exp_path}")
    core_sf = async_sessionmaker(core_eng, class_=AsyncSession, expire_on_commit=False)
    exp_sf = experiment_database.create_experiment_session_factory(exp_eng)

    now_dt = datetime(2026, 12, 11, 0, 0, 0, tzinfo=timezone.utc)
    old_ts = (now_dt - timedelta(days=30)).isoformat()
    fresh_ts = (now_dt - timedelta(hours=1)).isoformat()
    try:
        async with core_eng.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)
        async with exp_sf() as es:
            es.add_all([
                ExperimentResource(id="ws-m", kind="workspace", workspace_id=None, lifecycle_owner_id=None, created_at=old_ts),
                ExperimentResource(id="r-old", kind="workflow_setup_context", workspace_id="ws-m", lifecycle_owner_id="ws-m", created_at=old_ts),
                ExperimentResource(id="r-new", kind="workflow_setup_context", workspace_id="ws-m", lifecycle_owner_id="ws-m", created_at=fresh_ts),
                ExperimentResource(id="r-cancel", kind="run_group", workspace_id="ws-m", lifecycle_owner_id="ws-m", created_at=old_ts),
            ])
            await es.flush()
            es.add_all([
                ExperimentIdempotencyClaim(scope="setup:old", idempotency_key="k1", request_sha256="a" * 64, result_resource_id="r-old", response_json=canonical_json({"ok": 1}), created_at=old_ts),
                ExperimentIdempotencyClaim(scope="setup:fresh", idempotency_key="k2", request_sha256="b" * 64, result_resource_id="r-new", response_json=canonical_json({"ok": 1}), created_at=fresh_ts),
                ExperimentIdempotencyClaim(scope="run-group-cancel:1", idempotency_key="k3", request_sha256="c" * 64, result_resource_id="r-cancel", response_json=canonical_json({"cancelled": 1}), created_at=old_ts),
            ])
            await es.commit()

        # 1) Transient failure during optimize pass MUST NOT advance last_optimize_mono
        real_maint = bms_worker.run_sqlite_maintenance

        async def _boom(engine, **kwargs):
            if engine is core_eng:
                raise RuntimeError("database is locked")
            return await real_maint(engine, **kwargs)

        monkeypatch.setattr(bms_worker, "run_sqlite_maintenance", _boom)
        rep_fail, ts_fail = await bms_worker.run_sqlite_maintenance_once(
            db_engine=core_eng,
            exp_engine=exp_eng,
            session_factory=core_sf,
            last_optimize_mono=None,
            now_mono=5000.0,
            optimize_interval_seconds=86_400.0,
            prune_idempotency=False,
        )
        assert "error" in rep_fail["core"]
        assert ts_fail <= 5000.0 - 86_400.0

        # 2) Next tick retries optimize AND prunes expired idempotency claims (keeping fresh + cancel)
        monkeypatch.setattr(bms_worker, "run_sqlite_maintenance", real_maint)
        rep_ok, ts_ok = await bms_worker.run_sqlite_maintenance_once(
            db_engine=core_eng,
            exp_engine=exp_eng,
            session_factory=core_sf,
            last_optimize_mono=ts_fail,
            now_mono=5300.0,
            optimize_interval_seconds=86_400.0,
            idempotency_ttl_seconds=7 * 86_400,
            now_dt=now_dt,
        )
        assert rep_ok["idle"] is True
        assert rep_ok["optimized"] is True
        assert rep_ok["core"]["checkpoint_mode"] == "TRUNCATE"
        assert rep_ok["idempotency_claims_pruned"] == 1
        assert ts_ok == 5300.0

        async with exp_sf() as es:
            remaining_scopes = {
                row.scope for row in (await es.scalars(select(ExperimentIdempotencyClaim))).all()
            }
            assert remaining_scopes == {"setup:fresh", "run-group-cancel:1"}
    finally:
        await core_eng.dispose()
        await exp_eng.dispose()


def test_blob_gc_protects_analysis_runs_and_analysis_cache_scientific_parquets(tmp_path: Path) -> None:
    """gc_blobs must preserve cohort/surface/cross parquet tables referenced by analysis_runs or analysis_cache."""
    data_root = tmp_path / "bms-data"
    data_root.mkdir(parents=True, exist_ok=True)
    db_path = data_root / "biomodstack.db"
    old_mtime = time.time() - 7200

    cohort_pq = data_root / "scientific_artifacts/by-id/cohort-aaa111/contacts.parquet"
    surface_pq = data_root / "scientific_artifacts/by-id/surface-bbb222/residue_surface.parquet"
    cross_pq = data_root / "scientific_artifacts/by-id/cross-ccc333/rmsf.parquet"
    cached_pq = data_root / "scientific_artifacts/by-id/cohort-ddd444/models.parquet"
    orphan_pq = data_root / "scientific_artifacts/by-id/sci_orphan_999.parquet"
    for p in (cohort_pq, surface_pq, cross_pq, cached_pq, orphan_pq):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"PAR1dummy")
        os.utime(p, (old_mtime, old_mtime))

    cache_file = data_root / "analysis_cache/selection/x/cohort_structural_compare_v1/ddd444/result.json"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps({"parquet": str(cached_pq)}), encoding="utf-8")

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE scientific_artifact_receipts (artifact_id TEXT PRIMARY KEY, relative_path TEXT)")
        conn.execute("CREATE TABLE analysis_runs (id TEXT PRIMARY KEY, analysis_type TEXT, cache_key TEXT, summary_json TEXT, result_inline_json TEXT, artifact_manifest TEXT)")
        conn.execute(
            "INSERT INTO analysis_runs VALUES (?, ?, ?, ?, ?, ?)",
            ("r1", "cohort_structural_compare_v1", "aaa111", json.dumps({"p": str(cohort_pq)}), None, None),
        )
        conn.execute(
            "INSERT INTO analysis_runs VALUES (?, ?, ?, ?, ?, ?)",
            ("r2", "structural_surface_v1", "bbb222", json.dumps({"p": "by-id/surface-bbb222/residue_surface.parquet"}), None, None),
        )
        conn.execute(
            "INSERT INTO analysis_runs VALUES (?, ?, ?, ?, ?, ?)",
            ("r3", "structural_cross_analysis_v1", "ccc333", None, None, None),
        )
        conn.commit()
    finally:
        conn.close()

    res = cli_db.gc_blobs(db_path=db_path, data_dir=data_root, apply=True, min_age_seconds=3600)
    assert res["ok"] is True
    assert res["deleted_count"] == 1
    assert cohort_pq.exists()
    assert surface_pq.exists()
    assert cross_pq.exists()
    assert cached_pq.exists()
    assert not orphan_pq.exists()
