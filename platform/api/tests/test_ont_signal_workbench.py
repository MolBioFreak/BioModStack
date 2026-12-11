"""Lean SQLite trigger, two-session CAS, symlink-confinement, and sanitization tests for ont_signal_workbench."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import (
    Base, InputFile, Job, OntInstrumentRun, OntInstrumentRunEvent, OntMoveTableSource,
    OntRawSignalRepresentation, OntSignalCalibrationArtifact, OntSignalCalibrationJob,
    OntSignalMappingArtifact, OntSignalMappingEvent, OntSignalMappingJob,
    OntSignalViewerSession, OntSquigualiserViewJob,
)
from migrations.add_ont_signal_workbench import migrate
from molbio_ngs_models import MolBioNGSDomainState, MolBioNGSDomainStateRevision
from services import ont_signal_workbench as service
from services import ont_signal_worker as worker_service
from services.ont_signal_worker import RetainedParentSet

MODEL_ID = "dna_r10.4.1_e8.2_400bps_sup@v4.3.0"
READ_IDS = ["read-1", "read-2"]
READ_INVENTORY_SHA256 = hashlib.sha256(b"read-1\nread-2\n").hexdigest()


@dataclass(frozen=True)
class WorkbenchStore:
    factory: async_sessionmaker[AsyncSession]
    root: Path


@pytest.fixture(scope="module")
def _wb_template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from sqlalchemy import event
    db_path = tmp_path_factory.mktemp("ont_wb_tpl") / "template.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    @event.listens_for(engine.sync_engine, "connect")
    def _fast(dbapi_conn, _rec): dbapi_conn.execute("PRAGMA synchronous=OFF")
    async def _build():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await engine.dispose()
    asyncio.run(_build())
    return db_path


@pytest.fixture()
def workbench_store(_wb_template_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(worker_service, "get_allowed_roots", lambda: {"test": tmp_path})
    db_path = tmp_path / "workbench.db"
    shutil.copy2(_wb_template_db, db_path)
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def _seed():
        now = datetime.utcnow()
        blow5 = tmp_path / "reads.blow5"
        blow5.write_bytes(b"governed-blow5")
        Path(f"{blow5}.idx").write_bytes(b"governed-index")
        move_root = tmp_path / "seed-move-source"
        move_root.mkdir()
        move_bam = move_root / "moves.bam"
        move_bam.write_bytes(b"governed-move-bam")
        filtered_bam = tmp_path / "filtered-moves.bam"
        filtered_bam.write_bytes(b"governed-filtered-move-bam")
        inventory = tmp_path / "read-inventory.txt"
        inventory.write_text("read-1\nread-2\n", encoding="utf-8")
        raw_manifest = {"artifacts": [
            {"kind": "blow5", "path": str(blow5), "sha256": hashlib.sha256(blow5.read_bytes()).hexdigest(), "bytes": blow5.stat().st_size},
            {"kind": "blow5_index", "path": f"{blow5}.idx", "sha256": hashlib.sha256(Path(f"{blow5}.idx").read_bytes()).hexdigest(), "bytes": Path(f"{blow5}.idx").stat().st_size},
        ]}
        raw_sha = hashlib.sha256(json.dumps(raw_manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
        async with factory() as session:
            session.add_all([
                OntInstrumentRun(id="run-1", position_id="pos-1", minknow_run_id="mk-1", state="completed", observed_at=now, observed_generation=1, output_directories={"reads": str(tmp_path)}, output_files={}),
                InputFile(id="move-input-1", filename=move_bam.name, file_type="bam", directory=str(move_root), size_bytes=move_bam.stat().st_size),
                Job(id="seed-move-source-job", name="seed", status="completed", model_id="dorado", mode="basecall", params={}, output_dir=str(move_root)),
            ])
            await session.flush()
            session.add_all([
                OntInstrumentRunEvent(id="ev-1", run_id="run-1", event_type="completed", state="completed", observed_at=now, observed_generation=1, output_files={}),
                OntRawSignalRepresentation(id="raw-blow5-1", run_id="run-1", observed_generation=1, role="derived", source_kind="pod5_conversion", format="blow5", source_fidelity="lossless_signal", state="ready", reason_code="validated_indexed_blow5_ready", artifact_manifest=raw_manifest, manifest_sha256=raw_sha, parent_representation_ids=[], parent_manifest_sha256s=[], compression={}, runtime_identity={"tool": "slow5tools"}, validation_receipts={"adjacent_index": True}, read_count=2, published_at=now, retention_pinned_at=now),
            ])
            await session.flush()
            session.add(OntMoveTableSource(
                id="ont-moves-ready", run_id="run-1", observed_generation=1, raw_representation_id="raw-blow5-1",
                input_file_id="move-input-1", source_job_id="seed-move-source-job", external_registration_receipt_id=None,
                artifact_sha256=hashlib.sha256(move_bam.read_bytes()).hexdigest(), artifact_size_bytes=move_bam.stat().st_size,
                bam_header_sha256="b" * 64, record_count=2, unique_read_count=2, mv_tag_count=2, ts_tag_count=2, ns_tag_count=2,
                basecall_model_id=MODEL_ID, molecule_type="dna", source_runtime_identity={"tool": "dorado"},
                read_inventory_sha256=READ_INVENTORY_SHA256, validation_state="ready", reason_code="move_source_exact_read_set_ready",
                validation_receipt={"managed_outputs": {"filtered_move_bam": str(filtered_bam), "read_inventory": str(inventory)}, "managed_output_sha256s": {"filtered_move_bam_sha256": hashlib.sha256(filtered_bam.read_bytes()).hexdigest(), "filtered_move_bam_size_bytes": filtered_bam.stat().st_size, "read_inventory_sha256": hashlib.sha256(inventory.read_bytes()).hexdigest(), "read_inventory_size_bytes": inventory.stat().st_size}},
                created_at=now, validated_at=now,
            ))
            await session.commit()

    asyncio.run(_seed())
    yield WorkbenchStore(factory=factory, root=tmp_path)
    asyncio.run(engine.dispose())


async def _create_calibrated_profile(session: AsyncSession) -> dict[str, Any]:
    job_pub = await service.create_calibration_job(session, run_id="run-1", observed_generation=1, raw_representation_id="raw-blow5-1", move_source_id="ont-moves-ready", sample_count=2)
    job = await session.get(OntSignalCalibrationJob, job_pub["calibration_job_id"])
    assert job is not None
    art = OntSignalCalibrationArtifact(
        id="ont-cal-art-2", raw_representation_id=job.raw_representation_id, move_source_id=job.move_source_id,
        basecall_model_id=MODEL_ID,
        sample_selection={"method": "sha256_read_id_rank_v1", "requested_count": 2, "selected_count": 2, "intersection_count": 2, "read_ids": READ_IDS, "selection_sha256": hashlib.sha256(json.dumps(READ_IDS, separators=(",", ":")).encode()).hexdigest()},
        recommended_kmer_length=5, recommended_signal_move_offset=4, score_evidence=[{"candidate_signal_move_offset": v} for v in range(9)],
        runtime_identity={"image_digest": "c" * 64},
        parent_sha256s={"raw_manifest_sha256": job.resource_snapshot["parents"]["raw_manifest_sha256"], "move_bam_sha256": (await session.get(OntMoveTableSource, job.move_source_id)).artifact_sha256, "move_read_inventory_sha256": READ_INVENTORY_SHA256},
        artifact_sha256=hashlib.sha256(b"cal-2").hexdigest(), created_at=datetime.utcnow(),
    )
    session.add(art)
    await session.flush()
    job.calibration_artifact_id, job.state, job.reason_code, job.completed_at = art.id, "ready", "validated_calibration_ready", datetime.utcnow()
    await session.commit()
    return await service.create_mapping_profile(
        session, name="Calibrated", molecule_type="dna", basecall_model_id=MODEL_ID,
        kmer_length=art.recommended_kmer_length, signal_move_offset=art.recommended_signal_move_offset,
        parameter_source="approved_calibration", calibration_artifact_id=art.id, minimum_mapq=0,
        read_set_selection="immutable_full_set", approval_receipt={"approved": True, "calibration_artifact_sha256": art.artifact_sha256}, approved_by="op@example.test",
    )


def test_migration_triggers_enforce_immutable_profiles_and_terminal_jobs(tmp_path: Path) -> None:
    db_path = tmp_path / "immutability.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE ont_instrument_runs (id VARCHAR(80) PRIMARY KEY NOT NULL);
            CREATE TABLE ont_raw_signal_representations (id VARCHAR(96) PRIMARY KEY NOT NULL);
            CREATE TABLE input_files (id VARCHAR(36) PRIMARY KEY NOT NULL);
            CREATE TABLE jobs (id VARCHAR(36) PRIMARY KEY NOT NULL);
        """)
    migrate(str(db_path))
    now = datetime.utcnow().isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("INSERT INTO ont_instrument_runs(id) VALUES ('run-1')")
        conn.execute("INSERT INTO ont_raw_signal_representations(id) VALUES ('raw-1')")
        conn.execute("INSERT INTO input_files(id) VALUES ('input-1')")
        conn.execute("INSERT INTO ont_move_table_sources(id,run_id,observed_generation,raw_representation_id,input_file_id,artifact_sha256,artifact_size_bytes,molecule_type,source_runtime_identity,validation_state,reason_code,validation_receipt,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", ("move-1", "run-1", 1, "raw-1", "input-1", "a" * 64, 10, "dna", "{}", "ready", "ready", "{}", now))
        conn.execute("INSERT INTO ont_signal_calibration_artifacts(id,raw_representation_id,move_source_id,basecall_model_id,sample_selection,recommended_kmer_length,recommended_signal_move_offset,score_evidence,runtime_identity,parent_sha256s,artifact_sha256,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", ("cal-1", "raw-1", "move-1", MODEL_ID, "{}", 5, 4, "[]", "{}", "{}", "b" * 64, now))
        conn.execute("INSERT INTO ont_signal_mapping_profiles(id,name,molecule_type,basecall_model_id,kmer_length,signal_move_offset,parameter_source,calibration_artifact_id,primary_alignment_policy,minimum_mapq,include_supplementary,read_set_selection,approval_receipt,approved_at,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", ("profile-1", "p", "dna", MODEL_ID, 5, 4, "approved_calibration", "cal-1", "primary_only", 0, 0, "immutable_full_set", '{"approved":true}', now, now))
        for bad in ("UPDATE ont_signal_mapping_profiles SET name='x' WHERE id='profile-1'", "DELETE FROM ont_signal_mapping_profiles WHERE id='profile-1'"):
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                conn.execute(bad)
        conn.execute("INSERT INTO ont_signal_mapping_jobs(id,mode,run_id,observed_generation,raw_representation_id,move_source_id,mapping_profile_id,request_fingerprint,state,reason_code,attempt,resource_snapshot,stage_receipts,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", ("map-1", "signal_to_read", "run-1", 1, "raw-1", "move-1", "profile-1", "c" * 64, "requested", "requested", 0, "{}", '{"request_identity_sha256":"c"}', now, now))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE ont_signal_mapping_jobs SET stage_receipts=? WHERE id='map-1'", ('{"request_identity_sha256":"d"}',))
        conn.execute("UPDATE ont_signal_mapping_jobs SET state='ready',reason_code='ready',completed_at=? WHERE id='map-1'", (now,))
        with pytest.raises(sqlite3.IntegrityError, match="terminal"):
            conn.execute("UPDATE ont_signal_mapping_jobs SET stage_receipts='{}' WHERE id='map-1'")


@pytest.mark.asyncio
async def test_viewer_session_concurrent_update_is_rowcount_fenced_cas(workbench_store: WorkbenchStore) -> None:
    now = datetime.utcnow()
    async with workbench_store.factory() as session:
        session.add(OntSignalViewerSession(
            id="viewer-cas", dataset_id="ds-1", run_id="run-1", observed_generation=1,
            raw_representation_id="raw-blow5-1", move_source_id="ont-moves-ready",
            contig="chr1", locus_start=1, locus_end=10, selected_read_id="read-1",
            igv_state={}, signal_state={"selected_read_id": "read-1"}, revision=1, created_at=now, updated_at=now,
        ))
        await session.commit()

    async def _contend(start: int, rid: str) -> str:
        async with workbench_store.factory() as s:
            try:
                await service.update_viewer_session(s, "viewer-cas", expected_revision=1, contig="chr1", locus_start=start, locus_end=start + 9, selected_read_id=rid, igv_state={"locus": f"chr1:{start}-{start + 9}"}, signal_state={"selected_read_id": rid})
                await s.commit()
                return "won"
            except service.OntSignalError:
                await s.rollback()
                return "lost"

    assert sorted(await asyncio.gather(_contend(20, "read-1"), _contend(40, "read-2"))) == ["lost", "won"]
    async with workbench_store.factory() as session:
        row = await session.get(OntSignalViewerSession, "viewer-cas")
        assert row is not None and row.revision == 2 and (row.locus_start, row.selected_read_id) in {(20, "read-1"), (40, "read-2")}


@pytest.mark.asyncio
async def test_concurrent_mapping_and_view_creation_replay_one_fingerprint(workbench_store: WorkbenchStore) -> None:
    async with workbench_store.factory() as session:
        profile = await _create_calibrated_profile(session)
        await session.commit()

    async def _create_map():
        async with workbench_store.factory() as s:
            res = await service.create_mapping_job(s, s, mode="signal_to_read", run_id="run-1", observed_generation=1, raw_representation_id="raw-blow5-1", move_source_id="ont-moves-ready", mapping_profile_id=profile["mapping_profile_id"], reference_revision_id=None, alignment_job_id=None, alignment_session_id=None)
            await s.commit()
            return res

    m_a, m_b = await asyncio.gather(_create_map(), _create_map())
    assert m_a["mapping_job_id"] == m_b["mapping_job_id"] and re.fullmatch(r"[0-9a-f]{64}", m_a["request_fingerprint"])
    async with workbench_store.factory() as session:
        assert await session.scalar(select(func.count()).select_from(OntSignalMappingJob)) == 1
        mapping = await session.get(OntSignalMappingJob, m_a["mapping_job_id"])
        mapping.state, mapping.reason_code, mapping.completed_at = "ready", "validated_signal_to_read_mapping_ready", datetime.utcnow()
        session.add(OntSignalMappingArtifact(id="map-art-1", mapping_job_id=mapping.id, kind="reform_paf", managed_relative_path="ont_signal_workbench/m/reform.paf.gz", media_type="application/gzip", sha256="9" * 64, size_bytes=10, parent_identities={}, runtime_identity={}, validation_receipt={"record_count": 2}, created_at=datetime.utcnow()))
        await session.commit()

    async def _create_view():
        async with workbench_store.factory() as s:
            res = await service.create_view_job(s, mapping_artifact_id="map-art-1", mode="read", read_id="read-1", reference_contig=None, reference_start=None, reference_end=None, render_params={})
            await s.commit()
            return res

    v_a, v_b = await asyncio.gather(_create_view(), _create_view())
    assert v_a["view_job_id"] == v_b["view_job_id"]
    async with workbench_store.factory() as session:
        assert await session.scalar(select(func.count()).select_from(OntSquigualiserViewJob)) == 1


@pytest.mark.asyncio
async def test_retained_parent_pin_rejects_symlinks_and_sanitization_redacts_paths(tmp_path: Path) -> None:
    governed, outside = tmp_path / "governed", tmp_path / "outside"
    (governed / "regular").mkdir(parents=True)
    outside.mkdir()
    reg = governed / "regular" / "parent.bin"
    reg.write_bytes(b"ok")
    esc = outside / "escaped.bin"
    esc.write_bytes(b"nope")
    (governed / "linked").symlink_to(outside, target_is_directory=True)
    with RetainedParentSet((governed,)) as parents:
        pinned = await parents.pin_async(reg, alias="r.bin", expected_sha256=hashlib.sha256(b"ok").hexdigest(), expected_size=2)
        assert pinned.sha256 == hashlib.sha256(b"ok").hexdigest()
    with RetainedParentSet((governed,)) as parents:
        with pytest.raises(RuntimeError, match="governed root|symbolic links"):
            await parents.pin_async(governed / "linked" / "escaped.bin", alias="e.bin", expected_sha256=hashlib.sha256(b"nope").hexdigest(), expected_size=4)

    # Domain revision authority & recursive host-path redaction
    state_rev = SimpleNamespace(id="sr-2", global_domain_experiment_id="d1", binding_receipt_id="br-2", payload_sha256="a" * 64, membership_graph_sha256="b" * 64, global_domain_experiment_revision_id="gr-2")
    dom_state = SimpleNamespace(global_domain_experiment_id="d1", current_state_revision_id="sr-2", global_domain_experiment_revision_id="gr-2", binding_receipt_id="br-2", binding_receipt_json=json.dumps({"domain_experiment": {"digest": "c" * 64}}), head_generation=7)
    class _DomSession:
        async def get(self, model, ident):
            return dom_state if model is MolBioNGSDomainState and ident == "d1" else state_rev if model is MolBioNGSDomainStateRevision and ident == "sr-2" else None
    auth = await service._resolve_domain_revision_authority(_DomSession(), "d1")
    assert auth["head_generation"] == 7 and auth["binding_revision_digest"] == "c" * 64
    sanitized = service._public_json({"msg": "failed opening /var/lib/bms/secret.bam", "media_type": "text/html"})
    assert "/var/lib/bms" not in json.dumps(sanitized) and sanitized["media_type"] == "text/html"
