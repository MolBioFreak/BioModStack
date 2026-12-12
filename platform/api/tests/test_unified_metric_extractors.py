from __future__ import annotations

import gzip
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

REPO_ROOT = Path(__file__).resolve().parents[3]
API_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(API_ROOT), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from database import AnalysisRun, Base, Design, Job
import metric_models
from metric_models import (
    DesignMetric,
    JobMetric,
    ensure_metric_tables,
    query_design_metrics,
    query_design_metrics_grouped,
    query_job_metrics,
    upsert_design_metrics,
    upsert_job_metrics,
)
from services.analysis_runs import complete_analysis_run, sync_completed_analysis_run
from services.design_metrics import (
    build_unified_metric_summary,
    extract_and_apply_design_metrics,
    load_normalized_design_metrics,
    sync_design_metrics_to_db,
    sync_job_metrics_to_db,
)
from services.metric_extractors import (
    EXTENDED_DESIGN_SCALAR_COLUMNS,
    SUPPORTED_ANALYSIS_TYPES,
    SUPPORTED_MODEL_IDS,
    apply_core_design_scalars,
    extract_analysis_run_metrics,
    extract_design_metrics,
    extract_job_metrics,
    get_job_arrays_sidecar_path,
    load_interface_residues,
    load_ppiflow_stage_dumps,
    load_proteinbase_raw_evaluations,
    load_residue_plddt,
    offload_design_heavy_arrays,
    save_design_arrays,
)


async def _make_db(tmp_path: Path, *, enable_fk: bool = True):
    db_file = tmp_path / "test_metrics.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}", echo=False)
    if enable_fk:
        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_conn, _conn_record):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return factory, engine, db_file


def _write_two_chain_pdb(path: Path, bfactors: tuple[float, ...] = (91.2, 88.5, 84.0, 92.1)) -> Path:
    lines = [
        f"ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00{bfactors[0]:6.2f}           C",
        f"ATOM      2  CA  GLY A   2       3.800   0.000   0.000  1.00{bfactors[1]:6.2f}           C",
        f"ATOM      3  CA  VAL B   1       0.000   5.000   0.000  1.00{bfactors[2]:6.2f}           C",
        f"ATOM      4  CA  LEU B   2       3.800   5.000   0.000  1.00{bfactors[3]:6.2f}           C",
        "END",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _write_monomer_pdb(path: Path) -> Path:
    lines = [
        "ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00 90.00           C",
        "ATOM      2  CA  GLY A   2       3.800   0.000   0.000  1.00 85.00           C",
        "END",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# ─────────────────────────────────────────────────────────────────────────────
# 1. ORM Schema, Cascade, Indexes & Portable Async Upsert/Query Helpers
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_metric_models_schema_upsert_query_and_cascade(tmp_path: Path) -> None:
    factory, engine, _ = await _make_db(tmp_path, enable_fk=True)
    try:
        # Verify table constraints and indexes exist in SQLAlchemy metadata
        dm_indexes = {idx.name: [c.name for c in idx.columns] for idx in DesignMetric.__table__.indexes}
        assert ["namespace", "metric_key", "value_num"] in dm_indexes.values()
        assert ["design_id", "namespace"] in dm_indexes.values()
        dm_uniques = [tuple(c.name for c in con.columns) for con in DesignMetric.__table__.constraints if con.__class__.__name__ == "UniqueConstraint"]
        assert ("design_id", "namespace", "metric_key") in dm_uniques
        jm_uniques = [tuple(c.name for c in con.columns) for con in JobMetric.__table__.constraints if con.__class__.__name__ == "UniqueConstraint"]
        assert ("job_id", "namespace", "metric_key") in jm_uniques

        async with factory() as session:
            job = Job(id="job-orm", name="orm", model_id="protenix", mode="complex", params={})
            design = Design(id="des-orm", job_id="job-orm", name="d0", pdb_path=str(tmp_path / "x.pdb"))
            session.add_all([job, design])
            await session.commit()

            # Batch > 150 rows + duplicate key + NaN sanitization
            rows = [{"namespace": "bulk", "metric_key": f"m_{i}", "value": float(i)} for i in range(180)]
            rows.append({"namespace": "bulk", "metric_key": "m_0", "value": 999.5, "unit": "score"})
            rows.append({"namespace": "bulk", "metric_key": "bad_nan", "value": float("nan")})
            rows.append({"namespace": "bulk", "metric_key": "bad_inf", "value": float("inf")})
            rows.append({"namespace": "bulk", "metric_key": "label", "value": "pass"})
            count = await upsert_design_metrics(session, "des-orm", rows, producer_version="v1", commit=True)
            assert count == 181  # 180 numeric (m_0 deduped) + 1 text, NaN/Inf dropped

            # Idempotent conflict update
            await upsert_design_metrics(
                session,
                "des-orm",
                [{"namespace": "bulk", "metric_key": "m_0", "value_num": 42.25}],
                commit=True,
            )
            m0 = await query_design_metrics(session, design_id="des-orm", namespace="bulk", metric_key="m_0")
            assert len(m0) == 1
            assert m0[0].value_num == pytest.approx(42.25)
            assert m0[0].unit == "score"  # preserved via coalesce
            assert m0[0].producer_version == "v1"

            filtered = await query_design_metrics(session, design_id="des-orm", namespace="bulk", min_value=175.0, max_value=179.0)
            assert len(filtered) == 5

            # Job metrics upsert + update
            jm_cnt = await upsert_job_metrics(
                session,
                "job-orm",
                [
                    {"namespace": "protenix", "metric_key": "mean_iptm", "value_num": 0.72, "summary_json": {"n": 5}},
                    {"namespace": "protenix", "metric_key": "status", "value_text": "ok"},
                ],
                commit=True,
            )
            assert jm_cnt == 2
            await upsert_job_metrics(
                session,
                "job-orm",
                [{"namespace": "protenix", "metric_key": "mean_iptm", "value_num": 0.81}],
                commit=True,
            )
            j_rows = await query_job_metrics(session, job_id="job-orm", namespace="protenix", metric_key="mean_iptm")
            assert len(j_rows) == 1
            assert j_rows[0].value_num == pytest.approx(0.81)
            assert j_rows[0].summary_json == {"n": 5}

            # ON DELETE CASCADE verifies FK integrity
            await session.execute(text("DELETE FROM designs WHERE id = 'des-orm'"))
            await session.commit()
            assert await query_design_metrics(session, design_id="des-orm") == []

            await session.execute(text("DELETE FROM jobs WHERE id = 'job-orm'"))
            await session.commit()
            assert await query_job_metrics(session, job_id="job-orm") == []
    finally:
        await engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# 2. Unified Model Extractors (All 23 Models + Live Gap Fixes + hasattr Guards)
# ─────────────────────────────────────────────────────────────────────────────


def test_protenix_extractor_fixes_live_gaps() -> None:
    design = SimpleNamespace(
        id="d-ptx",
        job_id="j-ptx",
        producer_model_id="protenix",
        review_role_map={"binder_chains": ["B"], "target_chains": ["A"]},
        confidence_metrics={
            "chain_ids": ["A", "B"],
            "mean_plddt": 84.6,
            "ptm": 0.82,
            "iptm": 0.77,
            "ranking_score": 0.78,
            "fraction_disordered": 0.04,
            "has_clash": 0.0,
            "chain_pair_pae_min": [[0.35, 3.12], [2.88, 0.41]],
            "chain_pair_max_contact": [[1.0, 0.94], [0.91, 1.0]],
            "chain_pair_iptm": [[0.85, 0.77], [0.77, 0.81]],
        },
    )
    res = extract_design_metrics(design, model_id="protenix")
    assert res.core_scalars["pae_interaction"] == pytest.approx(2.88)
    assert res.core_scalars["ranking_score"] == pytest.approx(0.78)
    assert res.core_scalars["disorder"] == pytest.approx(0.04)
    assert res.core_scalars["plddt_overall"] == pytest.approx(84.6)
    assert res.core_scalars["has_clash"] is False
    by_key = {(m["namespace"], m["metric_key"]): m for m in res.design_metrics}
    assert by_key[("protenix", "pae_interaction")]["value_num"] == pytest.approx(2.88)
    assert by_key[("protenix", "ranking_score")]["value_num"] == pytest.approx(0.78)
    assert by_key[("protenix", "fraction_disordered")]["value_num"] == pytest.approx(0.04)
    assert by_key[("protenix", "chain_pair_max_contact_max")]["value_num"] == pytest.approx(0.94)


def test_boltz2_boltz_cp_opendde_extractors_and_contract_immutability() -> None:
    # Legacy Boltz2 with complex_ipae/complex_ipde/pdockq/lis
    b2 = SimpleNamespace(
        id="d-b2",
        confidence_metrics={
            "complex_plddt": 0.86,
            "confidence_score": 0.84,
            "ptm": 0.83,
            "iptm": 0.79,
            "complex_ipae": 4.15,
            "complex_pae": 6.2,
            "complex_ipde": 1.12,
            "complex_pde": 1.35,
            "pdockq": 0.62,
            "pdockq2": 0.54,
            "lis": 0.48,
            "bonds_checked": 120,
            "bonds_out_of_range": 0,
        },
    )
    res = extract_design_metrics(b2, model_id="boltz2")
    assert res.core_scalars["plddt_overall"] == pytest.approx(86.0)
    assert res.core_scalars["pae_interaction"] == pytest.approx(4.15)
    assert res.core_scalars["complex_ipde"] == pytest.approx(1.12)
    assert res.core_scalars["pdockq"] == pytest.approx(0.62)
    assert res.core_scalars["pdockq2"] == pytest.approx(0.54)
    assert res.core_scalars["lis"] == pytest.approx(0.48)

    # Native contract v1 Boltz2 — read-only, never mutates core_protein_scientific
    cps_orig = {
        "metrics": [
            {"metric_key": "ptm", "value": 0.91, "unit": "dimensionless", "state": "ok", "producer_version": "boltz-v1"},
            {"metric_key": "complex_plddt", "value": 0.88, "unit": "fraction", "state": "ok", "producer_version": "boltz-v1"},
        ]
    }
    b2_v1 = SimpleNamespace(id="d-b2v1", confidence_metrics={"core_protein_scientific_contract": 1, "core_protein_scientific": json.loads(json.dumps(cps_orig))})
    res_v1 = extract_design_metrics(b2_v1, model_id="boltz2")
    assert res_v1.core_scalars["ptm"] == pytest.approx(0.91)
    assert res_v1.core_scalars["plddt_overall"] == pytest.approx(88.0)
    assert res_v1.producer_version == "boltz-v1"
    assert b2_v1.confidence_metrics["core_protein_scientific"] == cps_orig

    # OpenDDE with gpde & chain_pair_gpde
    odde = SimpleNamespace(
        id="d-odde",
        confidence_metrics={
            "plddt": 89.0,
            "ptm": 0.86,
            "iptm": 0.78,
            "gpde": 0.39,
            "chain_pair_gpde": [[0.0, 1.19], [1.19, 0.0]],
            "ranking_score": 0.80,
            "disorder": 0.0,
            "num_recycles": 3,
        },
    )
    res_odde = extract_design_metrics(odde, model_id="opendde")
    assert res_odde.core_scalars["complex_ipde"] == pytest.approx(0.39)
    assert res_odde.core_scalars["ranking_score"] == pytest.approx(0.80)
    odde_keys = {m["metric_key"] for m in res_odde.design_metrics if m["namespace"] == "opendde"}
    assert {"gpde", "chain_pair_gpde_min", "ranking_score"} <= odde_keys

    # Boltz-CP
    bcp = SimpleNamespace(id="d-bcp", confidence_metrics={"complex_plddt": 0.92, "complex_ipde": 0.88, "ptm": 0.90, "iptm": 0.61})
    res_bcp = extract_design_metrics(bcp, model_id="boltz_cp_experimental")
    assert res_bcp.core_scalars["complex_ipde"] == pytest.approx(0.88)
    assert any(m["namespace"] == "boltz_cp_experimental" for m in res_bcp.design_metrics)


def test_bindcraft2_and_ppiflow_extractors_from_disk_and_maturation(tmp_path: Path) -> None:
    # BindCraft2 campaign directory with 3_Ranked/!_Ranked.csv & summary.csv
    bc2_dir = tmp_path / "bc2_job"
    ranked_dir = bc2_dir / "bindcraft2" / "campaign" / "3_Ranked"
    ranked_dir.mkdir(parents=True)
    (ranked_dir / "!_Ranked.csv").write_text(
        "rank,design,length,Binder_Sequence,Interface_Binder_Residues,Interface_Target_Residues,i_pDAE,i_pTM,pLDDT,pTM,i_pAE,Unbound_Binder_pLDDT,Target_pLDDT,Binder_RMSD,Target_RMSD,Interface_BuriedArea,Backbone_Clashes,bindcraft_version\n"
        "1,design_l58_seq0,58,ACDE,A1,B2,0.41,0.86,0.88,0.89,0.17,0.93,0.95,1.1,0.69,1281.1,0.0,BindCraft 2 v1.0.1\n",
        encoding="utf-8",
    )
    (bc2_dir / "bindcraft2" / "campaign" / "summary.csv").write_text(
        "campaign,scope,metric,samples,mean,std,min,max\ncampaign,campaign,trajectories,1,100.0,0.0,100.0,100.0\n",
        encoding="utf-8",
    )
    cif_path = ranked_dir / "design_l58_seq0.cif"
    cif_path.write_text("data_x\n", encoding="utf-8")
    bc2_job = SimpleNamespace(id="j-bc2", model_id="bindcraft2", output_dir=str(bc2_dir), provenance={"bindcraft2_native_publication": {"arms": [{"claimed_attempts": 10, "retained_sequences": 1}]}})
    bc2_design = SimpleNamespace(id="d-bc2", job_id="j-bc2", name="design_l58_seq0", pdb_path=str(cif_path), confidence_metrics=None, provenance={"retained_design": "design_l58_seq0"})
    res_bc2 = extract_design_metrics(bc2_design, job=bc2_job)
    assert res_bc2.core_scalars["plddt_overall"] == pytest.approx(88.0)
    assert res_bc2.core_scalars["iptm"] == pytest.approx(0.86)
    assert res_bc2.core_scalars["ptm"] == pytest.approx(0.89)
    assert res_bc2.core_scalars["pae_interaction"] == pytest.approx(0.17)
    assert res_bc2.core_scalars["ipsae"] == pytest.approx(0.41)
    assert res_bc2.core_scalars["rmsd_overall"] == pytest.approx(1.1)
    assert res_bc2.core_scalars["buried_sasa"] == pytest.approx(1281.1)
    assert res_bc2.core_scalars["conf_score"] == pytest.approx(0.41)
    job_res_bc2 = extract_job_metrics(bc2_job)
    jm_keys = {m["metric_key"] for m in job_res_bc2.job_metrics}
    assert {"claimed_attempts", "retained_sequences", "campaign.trajectories"} <= jm_keys

    # PPIFlow generation + maturation
    ppi_dir = tmp_path / "ppi_job" / "ppiflow_generation"
    cand_dir = ppi_dir / "candidates" / "source-0"
    cand_dir.mkdir(parents=True)
    sample_pdb = cand_dir / "sample-0.pdb"
    sample_pdb.write_text("END\n", encoding="utf-8")
    sample_json = cand_dir / "sample-0.pdb.sample.json"
    sample_json.write_text(json.dumps({"native_path": "bms_target_0.pdb"}), encoding="utf-8")
    (ppi_dir / "sample_metrics.csv").write_text(
        "pdb_name,non_coil_percent,coil_percent,helix_percent,strand_percent,radius_of_gyration,rog_div_by_len,seq_length,ca_ca_deviation,ca_ca_valid_percent,num_ca_ca_clashes,has_clash,dsasa\n"
        "bms_target_0.pdb,0.60,0.40,0.24,0.36,10.45,0.209,50,0.279,0.781,0,False,715.82\n",
        encoding="utf-8",
    )
    ppi_design = SimpleNamespace(
        id="d-ppi",
        job_id="j-ppi",
        name="source:0/sample:0",
        pdb_path=str(sample_pdb),
        json_path=str(sample_json),
        iptm=0.82,
        maturation_interface_score=-35.0,
        maturation_delta_interface=-6.5,
        maturation_rmsd=0.92,
        ppiflow_objective_score=-2.4,
        ppiflow_loop_metrics={"H3": {"rmsd": 0.75, "contact_delta": 3}},
        confidence_metrics={"rosetta_interface_score": -40.0, "pae_interaction": 3.1, "plddt": 0.89},
        provenance={"ppiflow": {"maturation_score": {"rosetta_interface_packstat": 0.68}}},
    )
    res_ppi = extract_design_metrics(ppi_design, job=SimpleNamespace(id="j-ppi", model_id="ppiflow", output_dir=str(tmp_path / "ppi_job")))
    assert res_ppi.core_scalars["rog"] == pytest.approx(10.45)
    assert res_ppi.core_scalars["buried_sasa"] == pytest.approx(715.82)
    assert res_ppi.core_scalars["interface_ddg"] == pytest.approx(-40.0)
    assert res_ppi.core_scalars["ranking_score"] == pytest.approx(122.0)  # 100 * 0.82 - (-40.0)
    assert res_ppi.core_scalars["pae_interaction"] == pytest.approx(3.1)
    ppi_keys = {m["metric_key"] for m in res_ppi.design_metrics if m["namespace"] == "ppiflow"}
    assert {"paper_rank_score", "maturation_delta_interface", "loop.H3.rmsd", "dsasa"} <= ppi_keys


def test_proteinbase_rfantibody_antifold_and_remaining_models(tmp_path: Path) -> None:
    # ProteinBase with list-valued boltz2_* fields
    pb = SimpleNamespace(
        id="d-pb",
        confidence_metrics={
            "boltz2_pdockq": [0.01, 0.42],
            "boltz2_pdockq2": [0.005, 0.31],
            "boltz2_lis": [0.55, 0.61],
            "boltz2_ipsae": [0.66, 0.72],
            "boltz2_min_ipsae": [0.60, 0.65],
            "boltz2_iptm": [0.89],
            "boltz2_ptm": [0.92],
            "boltz2_complex_plddt": [0.85],
            "proteinbase": {"length_aa": 110, "design_method": "BindCraft", "raw_evaluations": [{"metric": "solubility", "value": 0.77}]},
        },
    )
    res_pb = extract_design_metrics(pb, model_id="proteinbase")
    assert res_pb.core_scalars["pdockq"] == pytest.approx(0.42)
    assert res_pb.core_scalars["pdockq2"] == pytest.approx(0.31)
    assert res_pb.core_scalars["lis"] == pytest.approx(0.61)
    assert res_pb.core_scalars["ipsae"] == pytest.approx(0.72)
    assert res_pb.core_scalars["ipsae_min"] == pytest.approx(0.65)

    # RFantibody + AntiFold CSV + stability_data
    af_csv = tmp_path / "probabilities.csv"
    af_csv.write_text("pos,A,C,D\n1,0.8,0.1,0.1\n2,0.5,0.25,0.25\n", encoding="utf-8")
    rfa = SimpleNamespace(
        id="d-rfa",
        rfa_loop_metrics={"H3": {"plddt": 86.4, "rmsd": 1.2}},
        rfa_hotspot_metrics={"A45": {"min_distance": 4.1}},
        rfa_hotspot_covered_count=3,
        cdr_h1="GFTFSSYA",
        cdr_h3="ARDYGMDV",
        cdr_h3_length=8,
        humanness_score=0.84,
        developability_flags={"deamidation": True, "patches": ["p1", "p2"]},
        antifold_logits_path=str(af_csv),
        stability_data={"A12G": -1.4, "A15V": 0.6},
        confidence_metrics={},
    )
    res_rfa = extract_design_metrics(rfa, model_id="rfantibody_child")
    rfa_keys = {m["metric_key"] for m in res_rfa.design_metrics if m["namespace"] == "rfantibody"}
    assert {"loop.H3.plddt", "rfa_hotspot_min_distance", "rfa_hotspot_covered_count", "cdr_h3_length", "developability.flag_count", "humanness_score"} <= rfa_keys
    assert not any(k.startswith("hotspot.") for k in rfa_keys), "per-residue hotspots must not explode EAV rows"
    af_keys = {m["metric_key"] for m in res_rfa.design_metrics if m["namespace"] == "antifold"}
    assert {"mean_perplexity", "mean_entropy", "stability_ddg_mean", "stability_stabilizing_count"} <= af_keys

    # All other supported models smoke-tested cleanly
    other_samples = [
        ("boltzgen", {"affinity_probability": 0.74, "bb_rmsd": 1.4, "plddt": 0.87, "ALA_fraction": 0.12}),
        ("chai", {"aggregate_score": 0.81, "ptm": 0.83, "iptm": 0.76, "per_chain_pair_pae": [[0.5, 4.2], [4.1, 0.6]], "has_inter_chain_clashes": False}),
        ("esmfold2", {"esmfold2": {"component_count": 2}, "plddt": 91.5, "ptm": 0.88}),
        ("bindcraft", {"Average_pLDDT": 0.89, "Average_i_pTM": 0.79, "Average_dG": -28.4, "Average_dSASA": 1420.0}),
        ("template_antibody_denovo", {"chain_pair_pae_min": [[0.3, 5.5], [5.1, 0.3]], "ranking_score": 0.72}),
        ("antibody_child", {"gpde": 1.2, "iptm": 0.64, "ptm": 0.71, "plddt": 78.2}),
        ("fampnn", {"fampnn": {"fampnn_avg_psce": 0.52, "chain_avg_psce": {"A": 0.52}}}),
        ("fampnn_child", {"fampnn": {"fampnn_avg_psce": 0.61, "fampnn_max_residue_psce": 1.9}}),
        ("caliby_binder", {"caliby": {"caliby_score": 1.32, "sequence_recovery": 0.67, "caliby_model": "soluble_caliby_v1"}}),
        ("rfd4_proteina", {"sc_rmsd": 1.15, "plddt": 87.0, "ptm": 0.81}),
        ("proteinmpnn", {"proteinmpnn": {"score": 1.44, "seq_recovery": 0.52}}),
        ("ligandmpnn", {"ligandmpnn": {"overall_confidence": 0.73, "ligand_confidence": 0.82}}),
        ("molecular_dynamics", {"molecular_dynamics": {"mean_rmsd_angstrom": 1.65, "mean_radius_of_gyration_angstrom": 14.2}}),
        ("pytorch_frustratometer", {}),
        ("frustrampnn", {"complete_landscape_counts": {"high": 10, "minimal": 30, "neutral": 60}, "native_slot_counts": {"high": 2, "minimal": 8, "neutral": 10}, "native_slot_fractions": {"high": 0.1}}),
    ]
    for model_id, cm in other_samples:
        d = SimpleNamespace(id=f"d-{model_id}", frustration_high_count=5, frustration_min_count=20, frustration_pct_high=12.5, confidence_metrics=cm)
        res = extract_design_metrics(d, model_id=model_id)
        assert res.design_metrics, f"Expected normalized metrics for {model_id}"
    assert set(SUPPORTED_MODEL_IDS) >= {m for m, _ in other_samples} | {"protenix", "boltz2", "boltz_cp_experimental", "opendde", "bindcraft2", "ppiflow", "rfantibody_child", "proteinbase"}


def test_job_extractors_for_rfd4_frustrampnn_frustratometer_and_md(tmp_path: Path) -> None:
    # RFD4-Proteina
    rfd4_dir = tmp_path / "rfd4"
    (rfd4_dir / "collected/rfd4_proteina/native/inference_metrics").mkdir(parents=True)
    (rfd4_dir / "collected/rfd4_proteina/native/inference_metrics/aggregated_metrics.csv").write_text(
        "dataset,metric,reduction,value,n\nd,sc_rmsd,mean,1.12,4\n", encoding="utf-8"
    )
    rfd4_res = extract_job_metrics(SimpleNamespace(id="j-rfd4", model_id="rfd4_proteina", output_dir=str(rfd4_dir), provenance={}))
    assert any(m["metric_key"] == "sc_rmsd.mean" and m["value_num"] == pytest.approx(1.12) for m in rfd4_res.job_metrics)

    # FrustraMPNN
    fmp_dir = tmp_path / "fmp" / "frustrampnn/results/u1"
    fmp_dir.mkdir(parents=True)
    (fmp_dir / "frustrampnn_summary_v3.json").write_text(
        json.dumps({
            "candidate_id": "u1",
            "complete_landscape_counts": {"high": 20, "minimal": 40, "neutral": 40},
            "native_slot_fractions": {"high": 0.15, "minimal": 0.35, "neutral": 0.50},
        }),
        encoding="utf-8",
    )
    fmp_res = extract_job_metrics(SimpleNamespace(id="j-fmp", model_id="frustrampnn", output_dir=str(tmp_path / "fmp"), provenance={}))
    assert any(m["metric_key"] == "native_slot_fractions.high" and m["value_num"] == pytest.approx(0.15) for m in fmp_res.job_metrics)

    # PyTorch Frustratometer
    pf_dir = tmp_path / "pf" / "pytorch_frustratometer/d.done/FrustrationData"
    pf_dir.mkdir(parents=True)
    (pf_dir / "sample.cif_singleresidue").write_text(
        "Res ChainRes FrstIndex FrstState\n1 A -1.5 highly\n2 A 1.2 minimally\n3 A 0.1 neutral\n",
        encoding="utf-8",
    )
    pf_res = extract_job_metrics(SimpleNamespace(id="j-pf", model_id="pytorch_frustratometer", output_dir=str(tmp_path / "pf"), provenance={}))
    assert any(m["metric_key"] == "singleresidue.high_count" and m["value_num"] == pytest.approx(1.0) for m in pf_res.job_metrics)

    # Molecular Dynamics
    md_dir = tmp_path / "md" / "analysis"
    md_dir.mkdir(parents=True)
    (md_dir / "md_analysis_replica_1.json").write_text(
        json.dumps({"block_statistics": [{"count": 10, "mean_rmsd_angstrom": 1.2, "mean_radius_of_gyration_angstrom": 13.8}, {"count": 10, "mean_rmsd_angstrom": 1.8, "mean_radius_of_gyration_angstrom": 14.0}]}),
        encoding="utf-8",
    )
    md_res = extract_job_metrics(SimpleNamespace(id="j-md", model_id="molecular_dynamics", output_dir=str(tmp_path / "md"), provenance={}))
    assert any(m["metric_key"] == "mean_rmsd_angstrom" and m["value_num"] == pytest.approx(1.5) for m in md_res.job_metrics)


def test_hasattr_guards_for_seven_lane3_columns() -> None:
    scalars = {
        "plddt_overall": 85.0,
        "ipsae_min": 0.55,
        "pdockq": 0.61,
        "pdockq2": 0.49,
        "lis": 0.58,
        "ranking_score": 0.82,
        "buried_sasa": 1350.0,
        "interface_ddg": -32.5,
    }
    # Real Design (without Lane 3 columns yet) must not raise AttributeError
    d_current = Design(id="d-1", job_id="j-1", name="n", pdb_path="x.pdb")
    applied_current = apply_core_design_scalars(d_current, scalars)
    assert applied_current["plddt_overall"] == 85.0
    assert d_current.plddt_overall == 85.0

    # Extended object WITH all 7 Lane-3 columns populates every single one
    d_lane3 = SimpleNamespace(plddt_overall=None, **{col: None for col in EXTENDED_DESIGN_SCALAR_COLUMNS})
    applied_lane3 = apply_core_design_scalars(d_lane3, scalars)
    assert set(applied_lane3.keys()) == set(scalars.keys())
    for col in EXTENDED_DESIGN_SCALAR_COLUMNS:
        assert getattr(d_lane3, col) == pytest.approx(scalars[col])


# ─────────────────────────────────────────────────────────────────────────────
# 3. Heavy Arrays Per-Job Sidecar (.json.gz, NEVER Parquet) & Direct Disk Reads
# ─────────────────────────────────────────────────────────────────────────────


def test_heavy_arrays_sidecar_and_direct_disk_fallbacks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BMS_DATA_DIR", str(tmp_path))
    # Sidecar write & read
    path = save_design_arrays(
        "job-ha",
        "des-1",
        {
            "residue_plddt": [0.91, 0.85, 0.72],
            "interface_residues": {"binder": ["A1", "A2"], "target": ["B5"]},
            "proteinbase_raw_evaluations": [{"metric": "x", "value": 1.2}],
            "ppiflow_stage_dumps": {"maturation_score": {"objective_score": -1.5}},
        },
    )
    assert path == get_job_arrays_sidecar_path("job-ha")
    assert path.name == "_design_arrays.json.gz"
    assert list(tmp_path.rglob("*.parquet")) == []

    design_null = SimpleNamespace(id="des-1", job_id="job-ha", residue_plddt=None, confidence_metrics=None, provenance=None, pdb_path=None, json_path=None)
    assert load_residue_plddt(design_null) == [91.0, 85.0, 72.0]
    assert load_interface_residues(design_null) == {"binder": ["A1", "A2"], "target": ["B5"]}
    assert load_proteinbase_raw_evaluations(design_null) == [{"metric": "x", "value": 1.2}]
    assert load_ppiflow_stage_dumps(design_null) == {"maturation_score": {"objective_score": -1.5}}

    # Direct PDB fallback when residue_plddt is NULL and no sidecar exists
    pdb_path = _write_two_chain_pdb(tmp_path / "direct.pdb", (91.2, 88.5, 84.0, 92.1))
    design_pdb = SimpleNamespace(id="des-2", job_id="job-no-sidecar", residue_plddt=None, confidence_metrics=None, pdb_path=str(pdb_path), json_path=None)
    assert load_residue_plddt(design_pdb) == [91.2, 88.5, 84.0, 92.1]

    # Direct NPZ fallback
    npz_path = tmp_path / "plddt_direct.npz"
    np.savez(npz_path, plddt=np.array([0.80, 0.90, 0.95]))
    design_npz = SimpleNamespace(
        id="des-3",
        job_id="job-no-sidecar",
        residue_plddt=None,
        confidence_metrics={"core_protein_candidate_artifacts": {"plddt": {"path": str(npz_path)}}},
        pdb_path=None,
        json_path=None,
    )
    assert load_residue_plddt(design_npz) == [80.0, 90.0, 95.0]

    # Offload + strip round-trip
    design_off = SimpleNamespace(
        id="des-off",
        job_id="job-off",
        residue_plddt=[90.0, 85.0],
        confidence_metrics={"proteinbase": {"id": "pb1", "raw_evaluations": [{"metric": "m", "value": 2.0}]}},
        provenance={"ppiflow": {"stage": 1}},
        pdb_path=None,
        json_path=None,
    )
    off = offload_design_heavy_arrays(design_off, strip_from_design=True)
    assert off["written"] is True
    assert design_off.residue_plddt is None
    assert "raw_evaluations" not in design_off.confidence_metrics["proteinbase"]
    assert load_residue_plddt(design_off) == [90.0, 85.0]
    assert load_proteinbase_raw_evaluations(design_off) == [{"metric": "m", "value": 2.0}]


# ─────────────────────────────────────────────────────────────────────────────
# 4. AnalysisRun Automatic Same-Transaction Writeback (All 12 Analysis Types)
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_all_twelve_analysis_runs_sync_atomically(tmp_path: Path) -> None:
    factory, engine, _ = await _make_db(tmp_path)
    try:
        async with factory() as session:
            j1 = Job(id="job-a1", name="a1", model_id="protenix", mode="complex", params={})
            j2 = Job(id="job-a2", name="a2", model_id="pytorch_frustratometer", mode="analyze", params={})
            d1 = Design(id="des-a1", job_id="job-a1", name="d1", pdb_path=str(tmp_path / "d1.pdb"))
            session.add_all([j1, j2, d1])
            await session.commit()

            cases = [
                ("ipsae_interface", "design", "des-a1", {"summary": {"ipsae": 0.74, "pair_count": 1, "pae_cutoff": 10.0, "dist_cutoff": 10.0}}, {"ipsae": 0.74, "ipsae_binder_to_target": 0.70, "ipsae_target_to_binder": 0.74, "ipsae_d0chn": 0.68, "ipsae_d0dom": 0.71, "ipsae_chain_pair": "B-A", "pae_cutoff": 10.0, "dist_cutoff": 10.0}),
                ("structure_summary", "design", "des-a1", {"summary": {"gyration_radius": 18.4, "residue_count": 140, "chain_count": 2}}, {"gyration_radius": 18.4, "residue_count": 140, "chain_ids": ["A", "B"], "secondary_structure": {"helix": 45.0, "sheet": 20.0, "coil": 35.0}}),
                ("chain_metrics", "design", "des-a1", {"summary": {"chain_count": 2, "polymer_chain_count": 2, "residue_count": 140}}, {"A": {"length": 80, "plddt": 88.0}, "B": {"length": 60, "plddt": 82.0}}),
                ("antibody_annotation_pack", "design", "des-a1", {"summary": {"antibody_type": "vhh", "binder_length": 120, "overlay_count": 3}}, {"antibody_type": "vhh", "binder_length": 120, "detected_antibody_chains": "H", "cdrs": {"H3": "ARDY"}, "cdr_lengths": {"H3": 4}, "framework_regions": {"fr2_contacts": "YRGW"}}),
                ("fampnn_psce_profile", "design", "des-a1", {"summary": {"avg_psce": 0.58, "min_psce": 0.14, "max_psce": 1.88, "residue_count": 120, "chain_count": 1}}, {"chains": {"H": {"avg_psce": 0.58}}}),
                ("binder_pose_comparison", "design", "des-a1", {"summary": {"status": "ok", "binder_fitted_ca_rmsd": 1.25, "target_fit_ca_rmsd": 0.85, "target_fitted_binder_ca_rmsd": 2.1}}, {"status": "ok", "binder_fitted_ca_rmsd": 1.25, "target_fit_ca_rmsd": 0.85, "target_fitted_binder_ca_rmsd": 2.1, "reference_design_id": "ref-1"}),
                ("frustratometer_summary", "job", "job-a2", {"summary": {"job_id": "job-a2", "mode_count": 2, "column_count": 418, "modes": ["mutational", "singleresidue"]}}, None),
                ("job_metric_summary", "job", "job-a1", {"summary": {"job_id": "job-a1", "design_count": 10, "metric_count": 4}}, {"metrics": {"iptm": {"mean": 0.77, "max": 0.91}}}),
                ("job_correlation_matrix", "job", "job-a1", {"summary": {"job_id": "job-a1", "design_count": 10, "metric_count": 2, "method": "spearman", "metrics": ["iptm", "ipsae"]}}, {"metrics": ["iptm", "ipsae"], "matrix": [[1.0, 0.88], [0.88, 1.0]]}),
                ("structural_cross_analysis_v1", "selection", "sel-1", {"summary": {"job_ids": ["job-a1"], "n_jobs": 1, "n_pairs": 3, "n_pockets": 2}}, None),
                ("structural_surface_v1", "selection", "sel-1", {"summary": {"job_ids": ["job-a1"], "debye_length_angstrom": 7.85, "n_patches": 5}}, None),
                ("bioemu2_ensemble_mds", "job", "job-a1", {"summary": {"status": "ok", "silhouette_score": 0.62, "candidate_ids": ["c1", "c2", "c3"], "medoid_candidate_ids": ["c1"], "cluster_summary": [{"cluster": 0}]}}, None),
            ]

            for idx, (atype, skind, sid, summ, res_payload) in enumerate(cases):
                run = AnalysisRun(
                    id=f"run-{idx}",
                    subject_kind=skind,
                    subject_id=sid,
                    analysis_type=atype,
                    status="running",
                    params_json={},
                    params_hash=f"ph-{idx}",
                    input_signature=f"sig-{idx}",
                    code_version="v1",
                    cache_key=f"ck-{idx}",
                )
                session.add(run)
                await session.flush()
                await complete_analysis_run(
                    session,
                    run,
                    summary_record=summ,
                    result_payload=res_payload,
                    inline_payload=res_payload,
                    commit=True,
                )

            refreshed = await session.get(Design, "des-a1")
            assert refreshed.ipsae == pytest.approx(0.74)
            assert refreshed.ipsae_binder_to_target == pytest.approx(0.70)
            assert refreshed.rog == pytest.approx(18.4)
            assert refreshed.fampnn_psce == pytest.approx(0.58)
            assert refreshed.cdr_h3 == "ARDY"
            assert refreshed.cdr_h3_length == 4
            assert refreshed.rmsd_binder == pytest.approx(1.25)
            assert refreshed.chain_metrics["A"]["length"] == 80

            dm_grouped = await query_design_metrics_grouped(session, ["des-a1"])
            dm_ns = set(dm_grouped["des-a1"].keys())
            assert {"ipsae_interface", "structure_summary", "chain_metrics", "antibody_annotation_pack", "fampnn_psce_profile", "binder_pose_comparison", "rfantibody"} <= dm_ns
            assert dm_grouped["des-a1"]["ipsae_interface"]["ipsae_min"] == pytest.approx(0.70)

            j1_metrics = await query_job_metrics(session, job_id="job-a1")
            j1_ns = {m.namespace for m in j1_metrics}
            assert {"job_metric_summary", "job_correlation_matrix", "structural_cross_analysis_v1", "structural_surface_v1", "bioemu2_ensemble_mds"} <= j1_ns
            j2_metrics = await query_job_metrics(session, job_id="job-a2")
            assert {m.namespace for m in j2_metrics} == {"frustratometer_summary"}
    finally:
        await engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# 5. Router Wiring: Lazy residue_plddt Fallback & Normalized Metrics Endpoints
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_router_residue_plddt_lazy_fallback_and_normalized_metrics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BMS_DATA_DIR", str(tmp_path))
    factory, engine, _ = await _make_db(tmp_path)
    try:
        from routers.designs import (
            get_design,
            get_design_normalized_metrics,
            get_job_normalized_metrics,
            get_residue_metrics,
        )

        pdb_path = _write_two_chain_pdb(tmp_path / "lazy.pdb", (93.0, 87.5, 81.0, 79.5))
        async with factory() as session:
            job = Job(id="job-r", name="router-test", model_id="proteinbase", mode="external_import", params={})
            d_sidecar = Design(id="des-sc", job_id="job-r", name="sc", pdb_path=str(tmp_path / "missing.pdb"), residue_plddt=None)
            d_pdb = Design(
                id="des-pdb",
                job_id="job-r",
                name="pdb",
                pdb_path=str(pdb_path),
                residue_plddt=None,
                confidence_metrics={"boltz2_pdockq": 0.55, "boltz2_lis": 0.62, "boltz2_min_ipsae": 0.58},
            )
            session.add_all([job, d_sidecar, d_pdb])
            await session.commit()

            save_design_arrays("job-r", "des-sc", {"residue_plddt": [95.1, 89.2, 77.3]})
            await sync_design_metrics_to_db(session, d_pdb, job=job, commit=True)
            await sync_job_metrics_to_db(session, job, designs=[d_sidecar, d_pdb], commit=True)

            # Sidecar lazy fallback
            res_sc = await get_residue_metrics("des-sc", session=session)
            assert res_sc.plddt == [95.1, 89.2, 77.3]
            assert res_sc.length == 3

            # Direct PDB lazy fallback
            res_pdb = await get_residue_metrics("des-pdb", session=session)
            assert res_pdb.plddt == [93.0, 87.5, 81.0, 79.5]

            # get_design exposes normalized_metrics and hydrates extended scalars
            resp = await get_design("des-pdb", session=session)
            assert resp.normalized_metrics is not None
            assert resp.normalized_metrics["proteinbase"]["pdockq"] == pytest.approx(0.55)
            assert resp.pdockq == pytest.approx(0.55)
            assert resp.lis == pytest.approx(0.62)
            assert resp.ipsae_min == pytest.approx(0.58)

            # Dedicated metrics endpoints
            dm_ep = await get_design_normalized_metrics("des-pdb", namespace="proteinbase", session=session)
            assert dm_ep["namespaces"]["proteinbase"]["lis"] == pytest.approx(0.62)
            jm_ep = await get_job_normalized_metrics("job-r", namespace=None, session=session)
            assert jm_ep["namespaces"]["proteinbase"]["design_count"]["value_num"] == pytest.approx(2.0)

            # design_metrics.py unified summary helper
            norm = await load_normalized_design_metrics(session, "des-pdb")
            summary = build_unified_metric_summary(d_pdb, job=job, normalized_metrics=norm)
            assert summary["core_scalars"]["pdockq"] == pytest.approx(0.55)
    finally:
        await engine.dispose()


# ─────────────────────────────────────────────────────────────────────────────
# 6. Backfill Script End-to-End (Dry-Run + Apply + Idempotency + Missing ipSAE)
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_backfill_script_dry_run_apply_and_idempotency(tmp_path: Path) -> None:
    from scripts.backfill_design_metrics import run_backfill

    factory, engine, db_file = await _make_db(tmp_path)
    try:
        # Create real 2-chain complex PDB + Protenix PAE JSON for missing ipSAE recomputation
        complex_pdb = _write_two_chain_pdb(tmp_path / "complex.pdb")
        pae_json = tmp_path / "complex_full_data.json"
        pae_matrix = [
            [0.5, 1.0, 2.0, 2.5],
            [1.0, 0.5, 2.2, 2.4],
            [2.1, 2.3, 0.5, 1.0],
            [2.4, 2.6, 1.0, 0.5],
        ]
        pae_json.write_text(json.dumps({"token_pair_pae": pae_matrix}), encoding="utf-8")
        mono_pdb = _write_monomer_pdb(tmp_path / "mono.pdb")
        mono_pae = tmp_path / "mono_full_data.json"
        mono_pae.write_text(json.dumps({"token_pair_pae": [[0.5, 1.0], [1.0, 0.5]]}), encoding="utf-8")

        # BindCraft2 CSV fixture
        bc2_root = tmp_path / "bc2_bf"
        (bc2_root / "3_Ranked").mkdir(parents=True)
        (bc2_root / "3_Ranked/!_Ranked.csv").write_text(
            "rank,design,length,i_pDAE,i_pTM,pLDDT,pTM,i_pAE,Binder_RMSD,Interface_BuriedArea\n"
            "1,bc2_cand,55,0.45,0.84,0.87,0.88,0.19,1.05,1310.5\n",
            encoding="utf-8",
        )

        async with factory() as session:
            j_ptx = Job(id="j-bf-ptx", name="ptx", model_id="protenix", mode="complex", params={})
            j_pb = Job(id="j-bf-pb", name="pb", model_id="proteinbase", mode="external_import", params={})
            j_bc2 = Job(id="j-bf-bc2", name="bc2", model_id="bindcraft2", mode="campaign", params={}, output_dir=str(bc2_root))
            d_ptx = Design(
                id="d-bf-ptx",
                job_id="j-bf-ptx",
                name="ptx_complex",
                pdb_path=str(complex_pdb),
                aligned_error_path=str(pae_json),
                aligned_error_format="protenix_full_json",
                aligned_error_key="token_pair_pae",
                review_role_map={"binder_chains": ["B"], "target_chains": ["A"]},
                confidence_metrics={
                    "chain_ids": ["A", "B"],
                    "mean_plddt": 85.0,
                    "ptm": 0.80,
                    "iptm": 0.76,
                    "ranking_score": 0.77,
                    "fraction_disordered": 0.02,
                    "chain_pair_pae_min": [[0.4, 2.0], [2.1, 0.4]],
                    "chain_pair_max_contact": [[1.0, 0.92], [0.92, 1.0]],
                },
            )
            d_mono = Design(
                id="d-bf-mono",
                job_id="j-bf-ptx",
                name="ptx_mono",
                pdb_path=str(mono_pdb),
                aligned_error_path=str(mono_pae),
                aligned_error_format="protenix_full_json",
                aligned_error_key="token_pair_pae",
                confidence_metrics={"mean_plddt": 90.0, "ptm": 0.91},
            )
            d_pb = Design(
                id="d-bf-pb",
                job_id="j-bf-pb",
                name="pb_1",
                pdb_path=str(mono_pdb),
                confidence_metrics={"boltz2_pdockq": [0.51], "boltz2_pdockq2": [0.41], "boltz2_lis": [0.64], "boltz2_ipsae": [0.71], "boltz2_min_ipsae": [0.66]},
            )
            d_bc2 = Design(
                id="d-bf-bc2",
                job_id="j-bf-bc2",
                name="bc2_cand",
                pdb_path=str(bc2_root / "3_Ranked/bc2_cand.cif"),
            )
            ar_struct = AnalysisRun(
                id="ar-bf-1",
                subject_kind="design",
                subject_id="d-bf-ptx",
                analysis_type="structure_summary",
                status="completed",
                params_json={},
                params_hash="p",
                input_signature="s",
                code_version="v1",
                cache_key="c",
                summary_json={"summary": {"gyration_radius": 16.25, "residue_count": 4, "chain_count": 2}},
            )
            session.add_all([j_ptx, j_pb, j_bc2, d_ptx, d_mono, d_pb, d_bc2, ar_struct])
            await session.commit()

        # 1. Dry-run leaves DB untouched
        dry = await run_backfill(db_path=db_file, apply=False)
        assert dry["mode"] == "dry_run"
        assert dry["pae_interaction_filled"] >= 2
        assert dry["ipsae_recomputed_from_disk"] == 1
        assert dry["ipsae_monomer_skipped"] == 1
        assert dry["bindcraft2_ppiflow_updated"] == 1
        async with factory() as session:
            check_ptx = await session.get(Design, "d-bf-ptx")
            assert check_ptx.pae_interaction is None
            assert check_ptx.ipsae is None
            assert await query_design_metrics(session, design_id="d-bf-ptx") == []

        # 2. Apply populates core columns + design_metrics + job_metrics
        applied = await run_backfill(db_path=db_file, apply=True)
        assert applied["mode"] == "apply"
        assert applied["ipsae_recomputed_from_disk"] == 1
        assert applied["errors"] == 0
        async with factory() as session:
            ref_ptx = await session.get(Design, "d-bf-ptx")
            assert ref_ptx.pae_interaction == pytest.approx(2.0)
            assert ref_ptx.ipsae is not None and ref_ptx.ipsae > 0
            assert ref_ptx.rog == pytest.approx(16.25)
            ref_bc2 = await session.get(Design, "d-bf-bc2")
            assert ref_bc2.plddt_overall == pytest.approx(87.0)
            assert ref_bc2.iptm == pytest.approx(0.84)
            assert ref_bc2.pae_interaction == pytest.approx(0.19)
            ref_pb = await session.get(Design, "d-bf-pb")
            assert ref_pb.ipsae == pytest.approx(0.71)

            dm_pb = await query_design_metrics_grouped(session, ["d-bf-pb"])
            assert dm_pb["d-bf-pb"]["proteinbase"]["pdockq"] == pytest.approx(0.51)
            assert dm_pb["d-bf-pb"]["proteinbase"]["lis"] == pytest.approx(0.64)
            assert dm_pb["d-bf-pb"]["proteinbase"]["ipsae_min"] == pytest.approx(0.66)
            dm_mono = await query_design_metrics_grouped(session, ["d-bf-mono"])
            assert dm_mono["d-bf-mono"]["ipsae_interface"]["status"] == "not_applicable_monomer"
            total_dm_first = len(await query_design_metrics(session))
            total_jm_first = len(await query_job_metrics(session))
            assert total_dm_first > 20
            assert total_jm_first > 5

        # 3. Second apply is idempotent
        applied2 = await run_backfill(db_path=db_file, apply=True)
        assert applied2["designs_updated"] == 0
        assert applied2["ipsae_recomputed_from_disk"] == 0
        async with factory() as session:
            assert len(await query_design_metrics(session)) == total_dm_first
            assert len(await query_job_metrics(session)) == total_jm_first
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_analysis_subprocess_writes_back_design_metrics_same_transaction(tmp_path: Path, monkeypatch) -> None:
    import services.analysis_runs as analysis_runs_mod
    import services.analysis_subprocess as analysis_subprocess

    factory, engine, _ = await _make_db(tmp_path)
    try:
        pdb = _write_two_chain_pdb(tmp_path / "subproc_complex.pdb")
        pae_file = tmp_path / "subproc_pae.json"
        pae_file.write_text(
            json.dumps({"token_pair_pae": [[0.5, 0.8, 2.0, 2.1], [0.8, 0.4, 2.2, 1.9], [2.0, 2.2, 0.5, 0.7], [2.1, 1.9, 0.7, 0.4]]}),
            encoding="utf-8",
        )
        async with factory() as session:
            session.add(Job(id="j-sub", name="sub", model_id="protenix", mode="predict", params={}))
            session.add(
                Design(
                    id="d-sub",
                    job_id="j-sub",
                    name="sub_complex",
                    pdb_path=str(pdb),
                    aligned_error_path=str(pae_file),
                    aligned_error_format="protenix_full_json",
                    aligned_error_key="token_pair_pae",
                    review_role_map={"binder_chains": ["B"], "target_chains": ["A"]},
                )
            )
            session.add(
                AnalysisRun(
                    id="ar-sub-ipsae",
                    subject_kind="design",
                    subject_id="d-sub",
                    analysis_type="ipsae_interface",
                    status="queued",
                    params_json={"pae_cutoff": 10.0, "dist_cutoff": 10.0},
                    params_hash="ph1",
                    input_signature="sig1",
                    code_version="v1",
                    cache_key="ck1",
                )
            )
            await session.commit()

        monkeypatch.setattr(
            analysis_runs_mod,
            "build_artifact_manifest_for_run",
            lambda run: {
                "cache_dir": str(tmp_path / "cache" / run.id),
                "result_json": str(tmp_path / "cache" / run.id / "result.json"),
                "summary_json": str(tmp_path / "cache" / run.id / "summary.json"),
            },
        )
        monkeypatch.setattr(analysis_subprocess, "resolve_allowed_path", lambda raw: Path(str(raw)))
        monkeypatch.setattr(analysis_subprocess, "_resolve_design_structure_path", lambda d: Path(str(d.pdb_path)))
        monkeypatch.setattr(analysis_subprocess, "_resolve_design_aligned_error_path", lambda d: Path(str(d.aligned_error_path)))

        async def _no_contract_err(*_a, **_kw):
            return None

        async def _same_sig(*_a, **_kw):
            return "sig1"

        monkeypatch.setattr(analysis_subprocess, "validate_owned_design_analysis_request", _no_contract_err)
        monkeypatch.setattr(analysis_subprocess, "build_analysis_input_signature", _same_sig)

        async with factory() as session:
            rc = await analysis_subprocess._run_analysis_with_session(session, "ar-sub-ipsae")
            assert rc == 0

        async with factory() as session:
            run = await session.get(AnalysisRun, "ar-sub-ipsae")
            design = await session.get(Design, "d-sub")
            assert run.status == "completed"
            assert design.ipsae is not None and design.ipsae > 0.0
            grouped = await query_design_metrics_grouped(session, ["d-sub"])
            assert grouped["d-sub"]["ipsae_interface"]["ipsae"] == pytest.approx(design.ipsae)
            assert "ipsae_min" in grouped["d-sub"]["ipsae_interface"]
    finally:
        await engine.dispose()
