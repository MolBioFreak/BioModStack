"""Cross-lane end-to-end integration tests for BMS storage repair, unified metrics, and DB portability.

Covers Lanes 1, 2, 3, and 5 together:
- Lane 1: Tier-2 gzip blob store deduplication, 1MB inline MSA + 300KB roster compaction,
  strict 64KB/256KB row budget enforcement, portable relative paths, and $BMS_DATA_DIR relocation.
- Lane 2: Automatic unified metric extraction + design_metrics/job_metrics sync on ingestion
  (Protenix, Boltz2, BindCraft2, RFAntibody), lazy residue_plddt sidecar serving via heavy_arrays
  and designs router, and same-transaction AnalysisRun writeback (ipsae_interface & job_metric_summary).
- Lane 3: WAL hygiene, bms db doctor & bms db backup CLI checks, and PostgreSQL DDL + hot query compilation.
- Lane 5: ConformationalMappingRecord storage_blobs persistence and full cross-lane glue.
"""
from __future__ import annotations

import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
from types import SimpleNamespace

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.schema import CreateIndex, CreateTable

import cli_db
from database import (
    AnalysisRun,
    Base,
    ConformationalMappingRecord,
    Design,
    ExecutionTarget,
    Job,
    get_session,
)
from db_dialect import create_bms_async_engine, json_text
import metric_models
from metric_models import (
    DesignMetric,
    JobMetric,
    query_design_metrics_grouped,
    query_job_metrics_grouped,
)
from routers import designs as designs_router
from routers import jobs as jobs_router
from services import binder_round, job_submission, storage_blobs, storage_paths
from services.analysis_runs import complete_analysis_run
from services.conformational_mapping import persistence as cm_persistence
from services.metric_extractors import heavy_arrays
from services.remote_execution import claims, targets
from services.result_ingester import ingest_job_results


def _write_two_chain_pdb(path: Path, bfactors: tuple[float, ...] = (91.4, 88.2, 84.6, 92.8)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    chains = ("A", "A", "B", "B")
    resseqs = (1, 2, 1, 2)
    lines = []
    for idx, (chain, resseq, bf) in enumerate(zip(chains, resseqs, bfactors), start=1):
        lines.append(
            f"ATOM  {idx:5d}  CA  ALA {chain}{resseq:4d}    "
            f"{idx * 2.0:8.3f}{0.0:8.3f}{0.0:8.3f}  1.00{bf:6.2f}           C"
        )
    lines.append("END")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _write_two_chain_cif(path: Path, bfactors: tuple[float, ...] = (93.1, 89.7, 82.4, 90.5)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "data_model",
        "loop_",
        "_atom_site.group_PDB",
        "_atom_site.id",
        "_atom_site.type_symbol",
        "_atom_site.label_atom_id",
        "_atom_site.label_comp_id",
        "_atom_site.label_asym_id",
        "_atom_site.label_seq_id",
        "_atom_site.Cartn_x",
        "_atom_site.Cartn_y",
        "_atom_site.Cartn_z",
        "_atom_site.occupancy",
        "_atom_site.B_iso_or_equiv",
        "_atom_site.auth_seq_id",
        "_atom_site.auth_asym_id",
        "_atom_site.pdbx_PDB_model_num",
    ]
    chains = ("A", "A", "B", "B")
    seqs = (1, 2, 1, 2)
    for idx, (chain, seq, bf) in enumerate(zip(chains, seqs, bfactors), start=1):
        lines.append(
            f"ATOM {idx} C CA ALA {chain} {seq} {idx * 2.0:.3f} 0.000 0.000 1.00 {bf:.2f} {seq} {chain} 1"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.mark.asyncio
async def test_e2e_submit_1mb_msa_and_300kb_roster_strict_row_budget_and_dedup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "bms_data"
    results_dir = data_dir / "results"
    results_dir.mkdir(parents=True)
    db_path = data_dir / "biomodstack.db"

    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_DATA", str(data_dir))
    monkeypatch.setenv("BMS_STRICT_ROW_BUDGET", "1")
    monkeypatch.setattr(job_submission, "get_results_dir", lambda: results_dir)
    monkeypatch.setattr(job_submission, "_raise_if_workflow_launches_disabled", lambda *_: None)

    engine = create_bms_async_engine(f"sqlite+aiosqlite:///{db_path}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(engine, expire_on_commit=False)

        app = FastAPI()
        app.include_router(jobs_router.router, prefix="/jobs")

        async def _override_session():
            async with Session() as s:
                yield s

        app.dependency_overrides[get_session] = _override_session

        # Construct >1 MiB inline unpairedMsa and >300 KiB roster
        msa_row = "ACDEFGHIKLMNPQRSTVWY" * 5
        big_msa = ">query\n" + msa_row + "\n" + "".join(
            f">hit_{i:05d}\n{msa_row}\n" for i in range(9500)
        )
        assert len(big_msa.encode("utf-8")) > 1_000_000

        big_roster = {
            "molecule": "protein",
            "rows": [
                {
                    "row_id": f"seq_{i:04d}",
                    "header": f"Candidate Sequence {i:04d}",
                    "sequence": "ACDEFGHIKLMNPQRSTVWY" * 8,
                    "notes": "integration_dedup_payload" * 3,
                }
                for i in range(1200)
            ],
        }
        assert len(json.dumps(big_roster).encode("utf-8")) > 300_000

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            job_ids = []
            for idx in (1, 2):
                resp = await client.post(
                    "/jobs",
                    json={
                        "name": f"e2e_large_inputs_{idx}",
                        "model_id": "boltz2",
                        "mode": "predict",
                        "params": {
                            "sequence": "ACDEFGHIKLMNPQRSTVWY",
                            "boltz_use_msa": False,
                            "run_frustratometer": False,
                            "unpairedMsa": big_msa,
                            "roster": big_roster,
                        },
                    },
                    headers={"X-BMS-Skip-Launch-Context": "1"},
                )
                assert resp.status_code == 201, resp.text
                job_ids.append(resp.json()["id"])

        # Verify every DB row stays strictly < 64 KB
        conn = sqlite3.connect(str(db_path))
        try:
            rows = conn.execute(
                "SELECT id, length(params), length(provenance), output_dir FROM jobs"
            ).fetchall()
            assert len(rows) == 2
            for row_id, params_len, prov_len, out_dir in rows:
                assert (params_len or 0) + (prov_len or 0) < 64 * 1024, (
                    f"Job {row_id} exceeded 64KB row budget: params={params_len}, prov={prov_len}"
                )
                assert out_dir and not Path(out_dir).is_absolute()
        finally:
            conn.close()

        # Verify content-addressed deduplication under blobs/sha256/
        blob_root = data_dir / "blobs" / "sha256"
        a3m_blobs = list(blob_root.rglob("*.a3m.gz"))
        json_blobs = list(blob_root.rglob("*.json.gz"))
        assert len(a3m_blobs) == 1, f"Expected deduplicated single .a3m.gz blob, got {a3m_blobs}"
        # Roster + requested_params blobs are deduplicated across the two identical submissions
        assert len(json_blobs) >= 1

        async with Session() as session:
            j1 = await session.get(Job, job_ids[0])
            j2 = await session.get(Job, job_ids[1])
            assert j1 is not None and j2 is not None
            assert "unpairedMsa" not in (j1.params or {})
            assert j1.params["unpairedMsaPath"] == j2.params["unpairedMsaPath"]
            assert j1.params["unpairedMsaPath"].startswith("blobs/sha256/")
            assert storage_blobs.load_blob_text(j1.params["unpairedMsaPath"]) == big_msa
            assert storage_blobs.is_blob_ref(j1.params["roster"])
            assert j1.params["roster"]["sha256"] == j2.params["roster"]["sha256"]
            assert storage_blobs.hydrate_if_blob_ref(j1.params["roster"]) == big_roster
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_e2e_ingest_protenix_boltz2_bindcraft2_rfantibody_metrics_and_lazy_plddt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_bindcraft2_publication import campaign, table

    data_dir = tmp_path / "bms_data"
    results_dir = data_dir / "results"
    results_dir.mkdir(parents=True)
    db_path = data_dir / "biomodstack.db"

    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_DATA", str(data_dir))
    monkeypatch.setenv("BMS_STRICT_ROW_BUDGET", "1")
    monkeypatch.setattr("paths.get_allowed_roots", lambda: {"bms_results": results_dir, "data": data_dir})

    engine = create_bms_async_engine(f"sqlite+aiosqlite:///{db_path}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(engine, expire_on_commit=False)

        # 1. Protenix loose-files output
        ptx_dir = results_dir / "job-ptx"
        ptx_preds = ptx_dir / "pdb_files" / "predictions"
        _write_two_chain_cif(ptx_preds / "ptx_cand_sample_0.cif", (94.0, 91.5, 86.0, 89.5))
        (ptx_preds / "ptx_cand_summary_confidence_sample_0.json").write_text(
            json.dumps({
                "mean_plddt": 90.25,
                "ptm": 0.88,
                "iptm": 0.81,
                "ranking_score": 0.845,
                "fraction_disordered": 0.05,
                "chain_ids": ["A", "B"],
                "chain_pair_pae_min": [[0.9, 4.1], [4.5, 1.0]],
                "pdockq": 0.67,
                "pdockq2": 0.61,
                "lis": 0.54,
                "ipsae_min": 0.72,
                "ipsae": 0.75,
            }),
            encoding="utf-8",
        )

        # 2. Boltz2 loose-files output
        b2_dir = results_dir / "job-b2"
        b2_preds = b2_dir / "pdb_files" / "predictions"
        _write_two_chain_pdb(b2_preds / "boltz_design_0.pdb", (92.0, 87.5, 83.0, 90.0))
        (b2_preds / "confidence_boltz_design_0.json").write_text(
            json.dumps({
                "complex_plddt": 0.881,
                "ptm": 0.86,
                "iptm": 0.79,
                "complex_ipae": 5.2,
                "complex_pae": 6.4,
                "confidence_score": 0.83,
                "ranking_score": 0.83,
                "pdockq": 0.63,
                "pdockq2": 0.58,
                "lis": 0.49,
                "ipsae": 0.71,
                "ipsae_min": 0.68,
            }),
            encoding="utf-8",
        )

        # 3. BindCraft2 native campaign output (with full !_Ranked.csv metrics)
        bc2_dir = results_dir / "job-bc2"
        campaign(bc2_dir, zero=False)
        ranked_csv = bc2_dir / "3_Ranked" / "!_Ranked.csv"
        with ranked_csv.open("r", newline="", encoding="utf-8") as fh:
            ranked_rows = list(csv.DictReader(fh))
        ranked_rows[0].update({
            "pLDDT": "0.91",
            "Target_pLDDT": "0.87",
            "i_pTM": "0.84",
            "pTM": "0.86",
            "i_pAE": "0.22",
            "i_pDAE": "0.79",
            "Interface_BuriedArea": "1640.5",
            "Interface_dG": "-41.2",
            "Binder_RMSD": "0.85",
            "Target_RMSD": "0.62",
            "Backbone_Clashes": "0",
        })
        table(ranked_csv, ranked_rows)

        # 4. RFAntibody all_designs.csv output
        rfa_dir = results_dir / "job-rfa"
        _write_two_chain_pdb(rfa_dir / "pdb_files" / "rfa_ab_0.pdb", (88.0, 89.0, 90.0, 91.0))
        rfa_csv = rfa_dir / "results" / "all_designs.csv"
        rfa_csv.parent.mkdir(parents=True, exist_ok=True)
        with rfa_csv.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(
                fh,
                fieldnames=[
                    "description", "pr_plddt", "pr_pae_interaction", "pr_pae",
                    "rfd_RoG", "ptm", "conf_score",
                ],
            )
            writer.writeheader()
            writer.writerow({
                "description": "rfa_ab_0",
                "pr_plddt": "89.5",
                "pr_pae_interaction": "6.15",
                "pr_pae": "7.2",
                "rfd_RoG": "15.4",
                "ptm": "0.82",
                "conf_score": "0.78",
            })

        async with Session() as session:
            session.add_all([
                Job(
                    id="job-ptx", name="ptx", model_id="protenix", mode="complex",
                    status="completed", params={}, output_dir="results/job-ptx",
                ),
                Job(
                    id="job-b2", name="b2", model_id="boltz2", mode="predict",
                    status="completed", params={}, output_dir="results/job-b2",
                ),
                Job(
                    id="job-bc2", name="bc2", model_id="bindcraft2", mode="campaign",
                    status="completed", params={}, output_dir=str(bc2_dir),
                ),
                Job(
                    id="job-rfa", name="rfa", model_id="template_antibody_denovo", mode="design",
                    status="completed", params={}, output_dir="results/job-rfa",
                ),
            ])
            await session.commit()

            assert await ingest_job_results("job-ptx", str(ptx_dir), session) == 1
            assert await ingest_job_results("job-b2", str(b2_dir), session) == 1
            assert await ingest_job_results("job-bc2", str(bc2_dir), session) == 1
            assert await ingest_job_results("job-rfa", str(rfa_dir), session) == 1

        async with Session() as session:
            ptx_design = (await session.execute(select(Design).where(Design.job_id == "job-ptx"))).scalar_one()
            b2_design = (await session.execute(select(Design).where(Design.job_id == "job-b2"))).scalar_one()
            bc2_design = (await session.execute(select(Design).where(Design.job_id == "job-bc2"))).scalar_one()
            rfa_design = (await session.execute(select(Design).where(Design.job_id == "job-rfa"))).scalar_one()

            # Protenix universal scalars + portable paths + lazy residue_plddt
            assert ptx_design.pae_interaction == pytest.approx(4.1)
            assert ptx_design.ranking_score == pytest.approx(0.845)
            assert ptx_design.pdockq == pytest.approx(0.67)
            assert ptx_design.pdockq2 == pytest.approx(0.61)
            assert ptx_design.lis == pytest.approx(0.54)
            assert ptx_design.ipsae_min == pytest.approx(0.72)
            assert ptx_design.residue_plddt is None
            assert not Path(ptx_design.pdb_path).is_absolute()
            assert not Path(ptx_design.json_path).is_absolute()
            assert heavy_arrays.get_job_arrays_sidecar_path("job-ptx").is_file()
            assert heavy_arrays.load_residue_plddt(ptx_design) == [94.0, 91.5, 86.0, 89.5]

            # Boltz2 universal scalars + portable paths + lazy residue_plddt
            assert b2_design.pae_interaction == pytest.approx(5.2)
            assert b2_design.ranking_score == pytest.approx(0.83)
            assert b2_design.pdockq == pytest.approx(0.63)
            assert b2_design.pdockq2 == pytest.approx(0.58)
            assert b2_design.lis == pytest.approx(0.49)
            assert b2_design.ipsae == pytest.approx(0.71)
            assert b2_design.ipsae_min == pytest.approx(0.68)
            assert b2_design.residue_plddt is None
            assert not Path(b2_design.pdb_path).is_absolute()
            assert not Path(b2_design.json_path).is_absolute()
            assert heavy_arrays.load_residue_plddt(b2_design) == [92.0, 87.5, 83.0, 90.0]

            # BindCraft2 universal scalars populated from !_Ranked.csv
            assert bc2_design.plddt_overall == pytest.approx(91.0)
            assert bc2_design.iptm == pytest.approx(0.84)
            assert bc2_design.ptm == pytest.approx(0.86)
            assert bc2_design.pae_interaction == pytest.approx(0.22)
            assert bc2_design.ranking_score == pytest.approx(0.79)
            assert bc2_design.buried_sasa == pytest.approx(1640.5)
            assert bc2_design.interface_ddg == pytest.approx(-41.2)

            # RFAntibody universal scalars + portable path
            assert rfa_design.plddt_overall == pytest.approx(89.5)
            assert rfa_design.pae_interaction == pytest.approx(6.15)
            assert rfa_design.rfd_rog == pytest.approx(15.4)
            assert not Path(rfa_design.pdb_path).is_absolute()

            # Normalized design_metrics rows populated for ALL 4 models
            grouped = await query_design_metrics_grouped(
                session,
                [ptx_design.id, b2_design.id, bc2_design.id, rfa_design.id],
            )
            assert grouped[ptx_design.id]["protenix"]["pae_interaction"] == pytest.approx(4.1)
            assert grouped[ptx_design.id]["protenix"]["ranking_score"] == pytest.approx(0.845)
            assert grouped[b2_design.id]["boltz2"]["pdockq"] == pytest.approx(0.63)
            assert grouped[b2_design.id]["boltz2"]["lis"] == pytest.approx(0.49)
            assert grouped[bc2_design.id]["bindcraft2"]["buried_sasa"] == pytest.approx(1640.5)
            assert grouped[bc2_design.id]["bindcraft2"]["interface_ddg"] == pytest.approx(-41.2)
            assert grouped[rfa_design.id]["rfantibody"]["rfd_rog"] == pytest.approx(15.4)

            # Verify designs router lazy-loads residue_plddt even when DB column is NULL
            res_resp = await designs_router.get_residue_metrics(ptx_design.id, session=session)
            assert res_resp.plddt == [94.0, 91.5, 86.0, 89.5]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_e2e_analysis_run_writeback_same_transaction(tmp_path: Path) -> None:
    db_path = tmp_path / "analysis_sync.db"
    engine = create_bms_async_engine(f"sqlite+aiosqlite:///{db_path}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(engine, expire_on_commit=False)

        async with Session() as session:
            job = Job(id="job-an", name="an", model_id="protenix", mode="complex", params={})
            design = Design(id="des-an", job_id="job-an", name="cand-1", pdb_path="results/job-an/cand.cif")
            session.add_all([job, design])
            await session.commit()

            # 1. Verify atomicity: commit=False + rollback leaves Design & design_metrics untouched
            run_rb = AnalysisRun(
                id="run-rb", subject_kind="design", subject_id="des-an",
                analysis_type="ipsae_interface", status="running",
                params_json={}, params_hash="p0", input_signature="s0", code_version="v1", cache_key="k0",
            )
            session.add(run_rb)
            await session.flush()
            await complete_analysis_run(
                session, run_rb,
                summary_record={"summary": {"ipsae": 0.66}},
                result_payload={"ipsae": 0.66, "ipsae_binder_to_target": 0.61, "ipsae_target_to_binder": 0.66},
                commit=False,
            )
            assert (await session.get(Design, "des-an")).ipsae == pytest.approx(0.66)
            await session.rollback()

        async with Session() as session:
            assert (await session.get(Design, "des-an")).ipsae is None
            assert await query_design_metrics_grouped(session, ["des-an"]) == {}

            # 2. Complete ipsae_interface & job_metric_summary atomically with commit=True
            ipsae_run = AnalysisRun(
                id="run-ipsae", subject_kind="design", subject_id="des-an",
                analysis_type="ipsae_interface", status="running",
                params_json={}, params_hash="p1", input_signature="s1", code_version="v1", cache_key="k1",
            )
            summary_run = AnalysisRun(
                id="run-jms", subject_kind="job", subject_id="job-an",
                analysis_type="job_metric_summary", status="running",
                params_json={}, params_hash="p2", input_signature="s2", code_version="v1", cache_key="k2",
            )
            session.add_all([ipsae_run, summary_run])
            await session.flush()
            await complete_analysis_run(
                session, ipsae_run,
                summary_record={"summary": {"ipsae": 0.78, "pair_count": 1}},
                result_payload={
                    "ipsae": 0.78,
                    "ipsae_binder_to_target": 0.73,
                    "ipsae_target_to_binder": 0.78,
                    "ipsae_d0chn": 0.71,
                    "ipsae_d0dom": 0.75,
                    "ipsae_chain_pair": "B-A",
                },
                commit=False,
            )
            await complete_analysis_run(
                session, summary_run,
                summary_record={"summary": {"job_id": "job-an", "design_count": 12, "metric_count": 5}},
                result_payload={"metrics": {"iptm": {"mean": 0.81, "max": 0.93}, "ipsae": {"mean": 0.74, "max": 0.85}}},
                commit=True,
            )

        async with Session() as reader:
            refreshed = await reader.get(Design, "des-an")
            assert refreshed.ipsae == pytest.approx(0.78)
            assert refreshed.ipsae_min == pytest.approx(0.73)
            assert refreshed.ipsae_binder_to_target == pytest.approx(0.73)
            assert refreshed.ipsae_target_to_binder == pytest.approx(0.78)
            dm = await query_design_metrics_grouped(reader, ["des-an"])
            assert dm["des-an"]["ipsae_interface"]["ipsae"] == pytest.approx(0.78)
            assert dm["des-an"]["ipsae_interface"]["ipsae_min"] == pytest.approx(0.73)
            jm = await query_job_metrics_grouped(reader, ["job-an"])
            jms = jm["job-an"]["job_metric_summary"]
            assert jms["design_count"]["value_num"] == pytest.approx(12.0)
            assert jms["design_count"]["analysis_run_id"] == "run-jms"
            assert jms["iptm.mean"]["value_num"] == pytest.approx(0.81)
            assert jms["ipsae.max"]["value_num"] == pytest.approx(0.85)
    finally:
        await engine.dispose()


def test_e2e_relocate_bms_data_dir_resolves_relative_and_legacy_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_dir = tmp_path / "old_machine" / ".biomodstack-dev"
    old_results = old_dir / "results" / "job-reloc"
    old_pdb = _write_two_chain_pdb(old_results / "cand_0.pdb", (95.0, 90.0, 85.0, 80.0))
    monkeypatch.setenv("BMS_DATA_DIR", str(old_dir))
    monkeypatch.setenv("BMS_DATA", str(old_dir))

    rel_pdb = storage_paths.to_relative_storage_path(old_pdb)
    assert rel_pdb == "results/job-reloc/cand_0.pdb"
    legacy_abs_pdb = str(old_pdb)

    blob_ref = storage_blobs.store_blob_json({"payload": "portable-across-hosts", "n": 42})
    heavy_arrays.save_design_arrays("job-reloc", "des-reloc", {"residue_plddt": [95.0, 90.0, 85.0, 80.0]})

    # Move entire data directory to a brand-new path and switch $BMS_DATA_DIR
    new_dir = tmp_path / "new_storage_volume" / "bms_data"
    shutil.move(str(old_dir), str(new_dir))
    assert not old_dir.exists()
    monkeypatch.setenv("BMS_DATA_DIR", str(new_dir))
    monkeypatch.setenv("BMS_DATA", str(new_dir))

    expected_pdb = (new_dir / "results" / "job-reloc" / "cand_0.pdb").resolve()
    assert storage_paths.resolve_storage_path(rel_pdb) == expected_pdb
    # Default legacy host prefix (/home/dalab/.biomodstack-dev/...) resolves seamlessly
    assert storage_paths.resolve_storage_path(
        "/home/dalab/.biomodstack-dev/results/job-reloc/cand_0.pdb"
    ) == expected_pdb
    # Custom relocated root also resolves via legacy_roots
    assert storage_paths.resolve_storage_path(legacy_abs_pdb, legacy_roots=[old_dir]) == expected_pdb
    assert storage_paths.resolve_storage_path(rel_pdb).is_file()
    assert storage_blobs.hydrate_if_blob_ref(blob_ref) == {"payload": "portable-across-hosts", "n": 42}
    design_stub = SimpleNamespace(
        id="des-reloc", job_id="job-reloc", residue_plddt=None,
        confidence_metrics=None, provenance=None, pdb_path=rel_pdb, json_path=None,
    )
    assert heavy_arrays.load_residue_plddt(design_stub) == [95.0, 90.0, 85.0, 80.0]


def test_e2e_bms_db_doctor_and_backup_cli_healthy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import asyncio

    data_dir = tmp_path / "bms_cli_data"
    db_file = data_dir / "biomodstack.db"
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_DATA", str(data_dir))

    init_rc = cli_db.main(["init", "--db-path", str(db_file), "--data-dir", str(data_dir), "--json"])
    assert init_rc == 0
    init_out = json.loads(capsys.readouterr().out)
    assert init_out["ok"] is True

    async def _seed_rows() -> None:
        engine = create_bms_async_engine(f"sqlite+aiosqlite:///{db_file}")
        try:
            Session = async_sessionmaker(engine, expire_on_commit=False)
            async with Session() as session:
                job = Job(
                    id="job-cli-1", name="cli-check", model_id="protenix", mode="complex",
                    status="completed", params={"ok": True}, provenance={}, output_dir="results/job-cli-1",
                )
                design = Design(
                    id="des-cli-1", job_id="job-cli-1", name="d1",
                    pdb_path="results/job-cli-1/d1.cif", ipsae=0.81, ranking_score=0.88,
                )
                session.add_all([job, design])
                await session.flush()
                await metric_models.upsert_design_metrics(
                    session, "des-cli-1",
                    [{"namespace": "protenix", "metric_key": "ranking_score", "value_num": 0.88}],
                    commit=False,
                )
                await metric_models.upsert_job_metrics(
                    session, "job-cli-1",
                    [{"namespace": "job_metric_summary", "metric_key": "design_count", "value_num": 1.0}],
                    commit=False,
                )
                await session.commit()
        finally:
            await engine.dispose()

    asyncio.run(_seed_rows())

    # Run bms db doctor
    doc_rc = cli_db.main(["doctor", "--db-path", str(db_file), "--data-dir", str(data_dir), "--json"])
    assert doc_rc == 0
    doc_json = json.loads(capsys.readouterr().out)
    assert doc_json["ok"] is True
    assert doc_json["pragmas"]["journal_mode"] == "wal"
    assert doc_json["integrity"]["quick_check"] == "ok"
    assert doc_json["integrity"]["foreign_key_violations"] == 0
    assert doc_json["indexes"]["missing_required_indexes"] == []
    assert doc_json["path_portability"]["non_portable_count"] == 0

    # Run bms db backup
    backup_path = tmp_path / "backup_e2e.db"
    bak_rc = cli_db.main(["backup", "--db-path", str(db_file), "--output", str(backup_path), "--json"])
    assert bak_rc == 0
    bak_json = json.loads(capsys.readouterr().out)
    assert bak_json["ok"] is True
    assert bak_json["integrity_check"] == "ok"
    assert bak_json["foreign_key_violations"] == 0
    assert backup_path.is_file()

    bconn = sqlite3.connect(str(backup_path))
    try:
        assert bconn.execute("SELECT COUNT(*) FROM jobs WHERE id='job-cli-1'").fetchone()[0] == 1
        assert bconn.execute("SELECT COUNT(*) FROM designs WHERE id='des-cli-1'").fetchone()[0] == 1
        assert bconn.execute("SELECT COUNT(*) FROM design_metrics WHERE design_id='des-cli-1'").fetchone()[0] == 1
        assert bconn.execute("SELECT COUNT(*) FROM job_metrics WHERE job_id='job-cli-1'").fetchone()[0] == 1
    finally:
        bconn.close()


@pytest.mark.asyncio
async def test_e2e_cm_record_uses_storage_blobs_and_passes_strict_row_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.conformational_mapping.persistence import persist_derived_record, register_prepared_request

    data_dir = tmp_path / "cm_data"
    data_dir.mkdir(parents=True)
    db_path = data_dir / "cm.db"
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_STRICT_ROW_BUDGET", "1")

    engine = create_bms_async_engine(f"sqlite+aiosqlite:///{db_path}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(engine, expire_on_commit=False)
        async with Session() as session:
            job = Job(id="cm-job-1", name="cm", model_id="conformational_mapping", mode="protenix", params={})
            session.add(job)
            await session.flush()
            req = {
                "request_id": "cm-req-1",
                "request_sha256": "a" * 64,
                "backend": "protenix_v2_ensemble",
            }
            plan = {
                "coordinate_plan_sha256": "b" * 64,
                "expected_cardinality": 1,
                "coordinates": [{"target_id": "t1"}],
            }
            await register_prepared_request(
                session, job=job, principal_id="alice", request=req,
                coordinate_plan=plan, resume_key="0" * 64, capability_sha256="c" * 64,
            )
            small_lineage = {"parent": "src-1", "sha256": "d" * 64}
            await persist_derived_record(
                session, "cm-req-1", record_type="lineage", record_key="primary", payload=small_lineage,
            )
            large_lineage = {"parent": "src-2", "entries": [{"idx": i, "val": "X" * 80} for i in range(400)]}
            await persist_derived_record(
                session, "cm-req-1", record_type="lineage", record_key="large", payload=large_lineage,
            )
            await session.commit()

            small_row = (await session.execute(
                select(ConformationalMappingRecord).where(
                    ConformationalMappingRecord.request_id == "cm-req-1",
                    ConformationalMappingRecord.record_type == "lineage",
                    ConformationalMappingRecord.record_key == "primary",
                )
            )).scalar_one()
            large_row = (await session.execute(
                select(ConformationalMappingRecord).where(
                    ConformationalMappingRecord.request_id == "cm-req-1",
                    ConformationalMappingRecord.record_type == "lineage",
                    ConformationalMappingRecord.record_key == "large",
                )
            )).scalar_one()
            # Compact payloads stay inline (no legacy Parquet reference envelope)
            assert small_row.payload_json == small_lineage
            assert "schema" not in small_row.payload_json
            # Large payloads (>16KB) externalize cleanly via Tier-2 storage_blobs and pass strict row budget
            assert storage_blobs.is_blob_ref(large_row.payload_json)
            assert cm_persistence.resolve_json_value(large_row.payload_json) == large_lineage
    finally:
        await engine.dispose()


def test_e2e_postgresql_ddl_and_hot_queries_compile_zero_errors() -> None:
    pg = postgresql.dialect()

    # 1. Compile EVERY table & index in Base.metadata (including design_metrics & job_metrics)
    assert "design_metrics" in Base.metadata.tables
    assert "job_metrics" in Base.metadata.tables
    compiled_tables = {}
    compiled_indexes = {}
    for table_name, table in Base.metadata.tables.items():
        compiled_tables[table_name] = str(CreateTable(table).compile(dialect=pg))
        for idx in table.indexes:
            compiled_indexes[idx.name] = str(CreateIndex(idx).compile(dialect=pg))
    assert "CREATE TABLE design_metrics" in compiled_tables["design_metrics"]
    assert "CREATE TABLE job_metrics" in compiled_tables["job_metrics"]
    assert "ix_designs_job_id_pae_interaction" in compiled_indexes
    assert "ix_designs_job_id_ranking_score" in compiled_indexes

    # 2. Compile ALL hot queries across claims, binder_round, targets, and metric_models
    fake_job = SimpleNamespace(
        id="job-pg-1",
        execution_target_id="vast:pg-1",
        provenance={
            "remote_execution_assignment": {
                "policy": claims.POLICY,
                "lease_id": "lease-pg-1",
                "execution_target_id": "vast:pg-1",
                "root_job_id": "job-pg-1",
            }
        },
    )
    hot_queries = {
        "claims_shared": select(Job.id).where(claims.shared_claim_clause()),
        "claims_outstanding": select(Job.id).where(claims.outstanding_claim_clause()),
        "claims_target_idle": select(ExecutionTarget.id).where(claims.target_idle_clause()),
        "claims_target_auth": select(ExecutionTarget.id).where(claims.target_claim_authority(fake_job)),
        "claims_job_auth": select(Job.id).where(claims.job_claim_authority(fake_job)),
        "binder_roots": binder_round.binder_recovery_roots_query(),
        "binder_predictions": binder_round.binder_recovery_predictions_query(),
        "binder_selected": binder_round.binder_recovery_selected_query(),
        "targets_settled_absent": select(ExecutionTarget.id).where(targets._settled_inactive_absent_clause()),
        "targets_status_obs": targets.status_query(include_observations=True),
        "targets_status_light": targets.status_query(include_observations=False),
        "targets_runtime": targets.runtime_target_query(),
        "designs_universal_rank": (
            select(Design.id, Design.ranking_score, Design.pae_interaction, Design.ipsae_min)
            .where(Design.job_id == "job-pg-1", Design.pae_interaction <= 10.0)
            .order_by(Design.ranking_score.desc())
        ),
        "design_metrics_lookup": (
            select(DesignMetric.design_id, DesignMetric.namespace, DesignMetric.metric_key, DesignMetric.value_num)
            .where(DesignMetric.namespace == "protenix", DesignMetric.metric_key == "ranking_score")
        ),
        "job_metrics_lookup": (
            select(JobMetric.job_id, JobMetric.namespace, JobMetric.metric_key, JobMetric.value_num)
            .where(JobMetric.namespace == "job_metric_summary")
        ),
        "portable_json_text": (
            select(Job.id).where(json_text(Job.provenance, "remote_diagnostics", "state") == "returning")
        ),
    }
    sqlite_only_tokens = (
        "json_extract",
        "json_object",
        "json_type",
        "json_group_array",
        "json_array_length",
        "json_each",
    )
    for name, stmt in hot_queries.items():
        sql = str(stmt.compile(dialect=pg))
        assert "SELECT " in sql, f"{name} did not compile to SELECT: {sql}"
        for token in sqlite_only_tokens:
            assert token not in sql, f"{name} leaked SQLite-only {token} in PG SQL: {sql}"


def test_viewer_relative_paths_blob_residue_plddt_and_stats_metrics(tmp_path: Path, monkeypatch) -> None:
    from paths import resolve_runtime_data_path
    from routers.designs import _design_to_response
    from services import protein_advanced_stats as pas
    from database import Design, Job

    monkeypatch.setenv("BMS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BMS_DATA", str(tmp_path))
    cif = tmp_path / "bms_results" / "job_rel" / "sample.cif"
    cif.parent.mkdir(parents=True, exist_ok=True)
    cif.write_text("data_test", encoding="utf-8")
    resolved = resolve_runtime_data_path("bms_results/job_rel/sample.cif")
    assert resolved == cif.resolve()

    # Blob-ref residue_plddt must NOT trigger DesignResponse ValidationError
    job = Job(id="j-rel", name="j-rel", model_id="protenix", mode="complex", params={}, output_dir="bms_results/job_rel")
    des = Design(
        id="d-rel", job_id="j-rel", name="s0", pdb_path="bms_results/job_rel/sample.cif",
        plddt_overall=88.5, iptm=0.79, ipsae=0.72, ipsae_min=0.68, pdockq=0.51, lis=0.62, ranking_score=0.84,
        residue_plddt={"__bms_blob_ref__": True, "sha256": "a" * 64, "summary": {"length": 120}},
    )
    resp = _design_to_response(des, job=job)
    assert resp.residue_plddt is None
    assert resp.ranking_score == pytest.approx(0.84)
    assert resp.ipsae_min == pytest.approx(0.68)

    # Centralized protein_advanced_stats exposes all newly promoted universal Design metrics
    for m in ("ipsae_min", "pdockq", "pdockq2", "lis", "ranking_score", "buried_sasa", "interface_ddg"):
        assert m in pas.METRIC_METADATA
        assert m in pas._METRIC_CANDIDATES
