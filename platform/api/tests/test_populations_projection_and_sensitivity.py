"""Comprehensive tests for R2.05/C2.05 projection, R2.23/C2.23 sensitivity, DB/API integrations."""

from __future__ import annotations

from datetime import datetime, timezone
import io
import json
from pathlib import Path
from typing import Any
import uuid

from fastapi import FastAPI
import httpx
import pyarrow.parquet as pq
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from database import (
    Base,
    ConformationalMappingRecord,
    ConformationalMappingRequest,
    Design,
    Job,
    MdAttemptSegment,
    MdReplicaRun,
    MdRun,
    get_session,
)
from routers import analytics as analytics_router
from services.cohort_structural_analytics import project_cohort_population
from services.conformational_mapping.analysis import build_cm_population_source_payload
from services.conformational_mapping.bioemu2_convergence import extract_bioemu2_rollout_population_source
from services.conformational_mapping.bioemu2_mds import (
    bioemu2_cluster_fit_id,
    extract_bioemu2_cluster_population_source,
)
from services.conformational_mapping.state_landscape_analysis import build_state_landscape_population_source
from services.populations import (
    POPULATION_PROJECTION_SCHEMA,
    POPULATION_SENSITIVITY_SCHEMA,
    compare_population_sensitivity,
    compute_source_fingerprints,
    project_population_observations,
    reclassify_projection,
    validate_population_definition,
)
from services.structural_cross_analysis import project_cross_analysis_population


async def _make_session() -> tuple[Any, Any]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return engine, factory


def _write_two_atom_pdb(path: Path, dist: float, *, model_dists: list[float] | None = None) -> None:
    models = model_dists if model_dists is not None else [dist]
    lines: list[str] = []
    multi = len(models) > 1
    for idx, d in enumerate(models, start=1):
        if multi:
            lines.append(f"MODEL     {idx:4d}")
        lines.append("ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00 90.00           C")
        lines.append(f"ATOM      2  CA  ALA A   2    {d:8.3f}   0.000   0.000  1.00 90.00           C")
        if multi:
            lines.append("ENDMDL")
    lines.append("END")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# =============================================================================
# C2.05 Unified Observation Projection Invariants
# =============================================================================


@pytest.mark.asyncio
async def test_c205_reorder_repeat_paginate_representative_cap_and_cross_group_dependence(tmp_path: Path):
    engine, factory = await _make_session()
    try:
        async with factory() as session:
            job_a = Job(
                id="job-a",
                name="CohortA",
                status="completed",
                model_id="boltz2",
                mode="predict",
                params={"num_samples": 25},
                provenance={"boltz2_sample_accounting": {"requested_count": 25}},
            )
            job_b = Job(
                id="job-b",
                name="CohortB",
                status="completed",
                model_id="boltz2",
                mode="predict",
                params={"num_samples": 12},
            )
            session.add_all([job_a, job_b])
            # Create 25 designs in job_a (>10 representative cap!) and 12 in job_b
            for i in range(25):
                pdb = tmp_path / f"a_{i:02d}.pdb"
                _write_two_atom_pdb(pdb, dist=2.0 + 0.3 * i)
                session.add(Design(
                    id=f"des-a-{i:02d}",
                    job_id="job-a",
                    name=f"model_{i:02d}",
                    pdb_path=str(pdb),
                    iptm=0.50 + 0.02 * i,
                    plddt_overall=85.0,
                ))
            for i in range(12):
                pdb = tmp_path / f"b_{i:02d}.pdb"
                _write_two_atom_pdb(pdb, dist=6.0 + 0.2 * i)
                session.add(Design(
                    id=f"des-b-{i:02d}",
                    job_id="job-b",
                    name=f"model_{i:02d}",
                    pdb_path=str(pdb),
                    iptm=0.40 + 0.03 * i,
                    plddt_overall=82.0,
                ))
            await session.commit()

            defn = {
                "observable": {"kind": "stored_field", "field": "iptm"},
                "event_mode": "exclusive",
                "state_rules": [
                    {"label": "High", "lower": 0.70, "upper": 1.0},
                    {"label": "Low", "lower": 0.0, "upper": 0.70, "upper_inclusive": False},
                ],
            }

            # 1. Baseline complete projection
            base = await project_population_observations(
                session,
                sources=[
                    {"source_kind": "structure_prediction", "job_id": "job-a", "group": "G1"},
                    {"source_kind": "structure_prediction", "job_id": "job-b", "group": "G2"},
                ],
                definition=defn,
            )
            assert base.schema_version == POPULATION_PROJECTION_SCHEMA
            assert base.row_count == 37
            assert base.group_order == ["G1", "G2"]
            assert base.requested_counts_by_group == {"G1": 25, "G2": 12}
            assert base.sampling_basis == "independent"
            assert base.unit_of_independence == "observation"
            assert all(ref["kind"] == "design" for ref in base.columns["candidate_refs"])

            # 2. Reordered sources + repeated reference within G1 + representative cap (10) + pagination (limit=5, page=2)
            messy = await project_population_observations(
                session,
                sources=[
                    {"source_kind": "structure_prediction", "job_id": "job-b", "group": "G2", "limit": 5, "offset": 2},
                    {"source_kind": "structure_prediction", "job_id": "job-a", "group": "G1", "max_models_per_job": 10, "page": 1},
                    {"source_kind": "structure_prediction", "job_id": "job-a", "group": "G1", "representative_cap": 3},  # duplicate in G1
                ],
                definition=defn,
            )
            assert messy.row_count == 37  # NEVER truncated to 10 or double-counted!
            assert messy.columns["observation_ids"] == base.columns["observation_ids"]
            assert messy.columns["states"] == base.columns["states"]
            assert messy.columns["values"] == base.columns["values"]
            assert messy.mapping_diagnostics["representative_cap_ignored"] is True
            assert len(messy.mapping_diagnostics["deduplicated_source_refs"]) == 1

            # 3. Same source on BOTH sides (G1 and G2 both include job-a) -> NEVER claim independence!
            shared = await project_population_observations(
                session,
                sources=[
                    {"source_kind": "structure_prediction", "job_id": "job-a", "group": "Left"},
                    {"source_kind": "structure_prediction", "job_id": "job-a", "group": "Right"},
                ],
                definition={**defn, "sampling_basis": "independent"},  # even if caller wrongly asks for independent!
            )
            assert shared.row_count == 50  # 25 in Left + 25 in Right
            assert len(set(shared.columns["observation_ids"])) == 50  # unique obs_ids so Toolkit keeps both sides
            assert shared.sampling_basis == "paired"
            assert shared.unit_of_independence == "paired_unit"
            assert all(pid is not None for pid in shared.columns["pair_ids"])
            assert "shared_source_across_groups_not_independent" in shared.mapping_diagnostics["dependence_notes"]
            assert "shared_source_across_groups_overrides_independent" in shared.mapping_diagnostics["dependence_notes"]

            # 4. Geometry observable on same DB jobs via cohort & cross-analysis helpers
            geom_def = {
                "observable": {
                    "kind": "distance",
                    "sites": [
                        {"chain_id": "A", "res_num": 1, "atom_name": "CA"},
                        {"chain_id": "A", "res_num": 2, "atom_name": "CA"},
                    ],
                },
                "event_mode": "exclusive",
                "state_rules": [
                    {"label": "Tight", "lower": 0.0, "upper": 5.0},
                    {"label": "Extended", "lower": 5.0, "upper": 15.0, "lower_inclusive": False},
                ],
            }
            cohort_proj = await project_cohort_population(session, job_ids=["job-a", "job-b"], definition=geom_def)
            cross_proj = await project_cross_analysis_population(session, job_ids=["job-a", "job-b"], definition=geom_def)
            assert cohort_proj.row_count == 37
            assert cross_proj.row_count == 37
            assert cohort_proj.columns["states"] == cross_proj.columns["states"]

            # 5. PyArrow / Parquet round-trip matches Stats Toolkit columnar schema
            table = cohort_proj.to_pyarrow_table()
            assert table.num_rows == 37
            buf = io.BytesIO()
            pq.write_table(table, buf)
            buf.seek(0)
            rt = pq.read_table(buf)
            assert rt.num_rows == 37
            assert "event_indicators.Tight" in rt.column_names
            assert "event_indicators.Extended" in rt.column_names
            variables = cohort_proj.stats_toolkit_variables()
            assert variables["states"] == ["states"]
            assert "event_indicators" not in variables  # exclusive mode must not bind event_indicators
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_c205_md_cm_auth_fingerprints_and_preparation_separation(tmp_path: Path):
    engine, factory = await _make_session()
    try:
        async with factory() as session:
            # MD Job with 2 replicas, frame 0 included, and preparation manifest
            md_root = tmp_path / "md_out"
            (md_root / "preparation" / "preparation_bundle").mkdir(parents=True)
            (md_root / "preparation" / "preparation_bundle" / "preparation_manifest.json").write_text(
                json.dumps({"source": {"sha256": "a" * 64}, "preparation": {"gromacs_gpu_offload": "none"}}),
                encoding="utf-8",
            )
            (md_root / "replicas" / "replica_0").mkdir(parents=True)
            (md_root / "replicas" / "replica_1").mkdir(parents=True)
            (md_root / "analysis").mkdir(parents=True)
            (md_root / "manifest.json").write_text(
                json.dumps({"replicas": [{"replica_index": 0}, {"replica_index": 1}]}),
                encoding="utf-8",
            )
            for idx in (0, 1):
                (md_root / "replicas" / f"replica_{idx}" / "manifest.json").write_text(
                    json.dumps({"status": "completed", "artifacts": []}),
                    encoding="utf-8",
                )
                (md_root / "analysis" / f"md_analysis_replica_{idx}.json").write_text(
                    json.dumps({
                        "points": [
                            {"time_ps": 0.0, "rmsd_angstrom": 0.0},
                            {"time_ps": 10.0, "rmsd_angstrom": 1.5 + idx},
                            {"time_ps": 20.0, "rmsd_angstrom": 3.0 + idx},
                        ]
                    }),
                    encoding="utf-8",
                )
            md_job = Job(
                id="md-job-1",
                name="MD_WT",
                status="completed",
                model_id="gromacs",
                mode="md",
                output_dir=str(md_root),
                params={"md_job_spec": {"input": {"structure": "start.pdb", "structure_sha256": "b" * 64}}},
            )
            md_run = MdRun(
                job_id="md-job-1",
                normalized_request={},
                request_sha256="c" * 64,
                phase="completed",
                state_version=4,
                chemistry_profile_id="prof1",
                chemistry_profile_sha256="d" * 64,
                chemistry_assurance="validated",
            )
            session.add_all([md_job, md_run])

            # CM Request owned by principal 'alice' (requires parent Job FK)
            cm_job = Job(
                id="cm-job-1",
                name="CMJob",
                status="completed",
                model_id="bioemu2",
                mode="conformational_mapping",
                params={},
                provenance={},
            )
            cm_req_id = str(uuid.uuid4())
            cm_req = ConformationalMappingRequest(
                request_id=cm_req_id,
                job_id="cm-job-1",
                principal_id="alice",
                backend="bioemu2_ensemble",
                status="completed",
                request_sha256="1" * 64,
                coordinate_plan_sha256="2" * 64,
                resume_key="3" * 64,
                result_contract_id="cm_v1",
                request_json={},
                coordinate_plan_json={},
            )
            cm_ens = ConformationalMappingRecord(
                id=str(uuid.uuid4()),
                request_id=cm_req_id,
                record_type="ensemble",
                record_key="cm_ensemble_v1",
                content_sha256="4" * 64,
                payload_json={
                    "backend": "bioemu2_ensemble",
                    "sampling_kind": "equilibrium",
                    "expected_cardinality": 3,
                    "candidates": [
                        {"candidate_id": "c0", "backend_coordinates": {"ordered_seed": 1, "sample_index": 0}, "authoritative_structure_path": "c0.pdb", "metrics": {"rmsd_angstrom": 1.2}},
                        {"candidate_id": "c1", "backend_coordinates": {"ordered_seed": 1, "sample_index": 1}, "authoritative_structure_path": "c1.pdb", "metrics": {"rmsd_angstrom": 2.8}},
                        {"candidate_id": "c2", "backend_coordinates": {"ordered_seed": 1, "sample_index": 2}, "authoritative_structure_path": "c2.pdb", "metrics": {"rmsd_angstrom": 0.9}},
                    ],
                },
            )
            session.add_all([cm_job, cm_req, cm_ens])
            await session.commit()

            # MD projection preserves frame 0 (time_ps == 0.0) and separates preparation_vs_production
            md_def = {
                "observable": {"kind": "stored_field", "field": "rmsd_angstrom", "unit": "angstrom"},
                "event_mode": "exclusive",
                "state_rules": [
                    {"label": "Native", "lower": 0.0, "upper": 2.0},
                    {"label": "Shifted", "lower": 2.0, "upper": 10.0, "lower_inclusive": False},
                ],
            }
            md_proj = await project_population_observations(
                session,
                sources=[{"source_kind": "md_trajectory", "job_id": "md-job-1", "group": "WT"}],
                definition=md_def,
            )
            assert md_proj.row_count == 6  # 2 replicas x 3 frames INCLUDING frame 0!
            assert md_proj.sampling_basis == "time_series"
            assert md_proj.unit_of_independence == "replica"
            assert md_proj.time_unit == "ps"
            assert md_proj.columns["times"].count(0.0) == 2
            assert md_proj.preparation_vs_production["separated"] is True
            assert md_proj.preparation_vs_production["sources"][0]["intended_reference"]["structure"] == "start.pdb"

            # Read-only source fingerprints + authorization check
            fp_alice = await compute_source_fingerprints(
                session,
                sources=[{"source_kind": "cm_ensemble", "request_id": cm_req_id}],
                current_user="alice",
            )
            assert len(fp_alice) == 1
            assert fp_alice[0]["accessible"] is True
            assert fp_alice[0]["status"] == "available"
            assert fp_alice[0]["row_count"] == 3
            assert fp_alice[0]["fingerprint"] is not None

            fp_bob = await compute_source_fingerprints(
                session,
                sources=[{"source_kind": "cm_ensemble", "request_id": cm_req_id}],
                current_user="bob",
            )
            assert fp_bob[0]["accessible"] is False
            assert fp_bob[0]["status"] == "unauthorized"
            assert fp_bob[0]["fingerprint"] is None

            # Unauthorized projection fails closed
            with pytest.raises(PermissionError, match="Unauthorized"):
                await project_population_observations(
                    session,
                    sources=[{"source_kind": "cm_ensemble", "request_id": cm_req_id}],
                    definition=md_def,
                    current_user="bob",
                )

            # Authorized CM projection succeeds
            cm_proj = await project_population_observations(
                session,
                sources=[{"source_kind": "cm_ensemble", "request_id": cm_req_id, "group": "BioEmu"}],
                definition=md_def,
                current_user="alice",
            )
            assert cm_proj.row_count == 3
            assert cm_proj.sampling_basis == "independent"
            assert cm_proj.requested_counts_by_group == {"BioEmu": 3}
    finally:
        await engine.dispose()


# =============================================================================
# C2.23 Definition Sensitivity Comparison
# =============================================================================


@pytest.mark.asyncio
async def test_c223_threshold_move_vs_unavailable_reference_vs_label_rename():
    sources = [
        {
            "source_kind": "inline_observations",
            "source_id": "src_1",
            "group": "WT",
            "condition": "300K",
            "observations": [
                {"observation_id": "o1", "rmsd": 1.0, "replica_id": "r0"},
                {"observation_id": "o2", "rmsd": 2.2, "replica_id": "r0"},
                {"observation_id": "o3", "rmsd": 3.8, "replica_id": "r1"},
            ],
        },
        {
            "source_kind": "inline_observations",
            "source_id": "src_2",
            "group": "Mutant",
            "condition": "310K",
            "observations": [
                {"observation_id": "o4", "rmsd": 1.5, "replica_id": "r0"},
                {"observation_id": "o5", "rmsd": 4.5, "replica_id": "r1"},
            ],
        },
    ]
    base_def = {
        "observable": {"kind": "stored_field", "field": "rmsd", "unit": "angstrom"},
        "event_mode": "exclusive",
        "state_rules": [
            {"rule_id": "r_closed", "label": "Closed", "lower": 0.0, "upper": 2.0},
            {"rule_id": "r_open", "label": "Open", "lower": 2.0, "upper": 5.0, "lower_inclusive": False},
        ],
    }
    base_proj = await project_population_observations(None, sources=sources, definition=base_def)
    assert base_proj.row_count == 5

    # 1. Move one edge from 2.0 -> 2.5 over known value 2.2 (o2 moves Open -> Closed), reusing measured values!
    moved_def = {
        "exploratory": True,
        "observable": {"kind": "stored_field", "field": "rmsd", "unit": "angstrom"},
        "event_mode": "exclusive",
        "state_rules": [
            {"rule_id": "r_closed", "label": "Closed", "lower": 0.0, "upper": 2.5},
            {"rule_id": "r_open", "label": "Open", "lower": 2.5, "upper": 5.0, "lower_inclusive": False},
        ],
    }
    moved_proj = reclassify_projection(base_proj, moved_def)
    sens_moved = compare_population_sensitivity(base_proj, moved_proj)
    assert sens_moved["schema_version"] == POPULATION_SENSITIVITY_SCHEMA
    assert sens_moved["reused_measured_values"] is True
    assert sens_moved["exploratory"] is True
    assert sens_moved["reclassified_count"] == 1
    assert sens_moved["reclassified_observation_ids"] == ["o2"]
    assert sens_moved["eligibility_delta"] == 0
    assert sens_moved["lost_eligibility_count"] == 0
    assert sens_moved["gained_eligibility_count"] == 0
    assert sens_moved["transition_matrix"]["Open"]["Closed"] == 1
    assert sens_moved["pooled_across_conditions"] is False
    assert sens_moved["automatic_recommendation"] is None
    assert "distinct_conditions_preserved_not_pooled" in sens_moved["warnings"]
    assert sens_moved["stats_comparison"] is None  # Never invents local stats!

    # 2. Make reference unavailable for src_2 -> denominator loss, NOT reclassification!
    sources_missing_ref = [
        sources[0],
        {**sources[1], "reference_unavailable": True, "reference_unavailable_reason": "missing_reference"},
    ]
    unavail_proj = await project_population_observations(None, sources=sources_missing_ref, definition=base_def)
    sens_unavail = compare_population_sensitivity(base_proj, unavail_proj)
    assert sens_unavail["reclassified_count"] == 0
    assert sens_unavail["common_eligible_count"] == 3
    assert sens_unavail["lost_eligibility_count"] == 2
    assert sens_unavail["eligibility_delta"] == -2
    assert sens_unavail["lost_observation_ids"] == ["o4", "o5"]
    assert sens_unavail["lost_by_reason"] == {"missing_reference": 2}
    assert sens_unavail["by_source"]["src_2"]["lost_eligibility_count"] == 2
    assert sens_unavail["by_source"]["src_1"]["lost_eligibility_count"] == 0

    # 3. Pure label rename alone MUST produce reclassified_count == 0 and eligibility_delta == 0!
    renamed_def = {
        "observable": {"kind": "stored_field", "field": "rmsd", "unit": "angstrom"},
        "event_mode": "exclusive",
        "other_label": "Outside",
        "state_rules": [
            {"rule_id": "r_closed", "label": "Compact", "lower": 0.0, "upper": 2.0},
            {"rule_id": "r_open", "label": "Extended", "lower": 2.0, "upper": 5.0, "lower_inclusive": False},
        ],
    }
    renamed_proj = reclassify_projection(base_proj, renamed_def)
    sens_rename = compare_population_sensitivity(base_proj, renamed_proj)
    assert sens_rename["is_pure_label_rename"] is True
    assert sens_rename["reclassified_count"] == 0
    assert sens_rename["eligibility_delta"] == 0
    assert sens_rename["lost_eligibility_count"] == 0
    assert sens_rename["gained_eligibility_count"] == 0
    assert sens_rename["renamed_only_count"] == 5
    assert sens_rename["label_renames"]["Closed"] == "Compact"
    assert sens_rename["label_renames"]["Open"] == "Extended"

    # 4. Pure label rename even WITHOUT explicit rule_ids (matched by predicate_digest!)
    renamed_no_ids = {
        "observable": {"kind": "stored_field", "field": "rmsd", "unit": "angstrom"},
        "event_mode": "exclusive",
        "state_rules": [
            {"label": "StateAlpha", "lower": 0.0, "upper": 2.0},
            {"label": "StateBeta", "lower": 2.0, "upper": 5.0, "lower_inclusive": False},
        ],
    }
    renamed_no_ids_proj = reclassify_projection(base_proj, renamed_no_ids)
    sens_rename2 = compare_population_sensitivity(base_proj, renamed_no_ids_proj)
    assert sens_rename2["reclassified_count"] == 0
    assert sens_rename2["eligibility_delta"] == 0
    assert sens_rename2["is_pure_label_rename"] is True

    # 5. Stats Toolkit side-by-side comparison when stats results are supplied
    mock_base_stats = {
        "groups": [{"group": "WT", "states": [{"state": "Closed", "fraction": 1.0 / 3.0, "interval": {"lower": 0.06, "upper": 0.79}}]}],
        "contrasts": [{"left_group": "WT", "right_group": "Mutant", "state": "Closed", "difference": 0.1666667}],
    }
    mock_alt_stats = {
        "groups": [{"group": "WT", "states": [{"state": "Closed", "fraction": 2.0 / 3.0, "interval": {"lower": 0.21, "upper": 0.94}}]}],
        "contrasts": [{"left_group": "WT", "right_group": "Mutant", "state": "Closed", "difference": -0.1666667}],
    }
    sens_with_stats = compare_population_sensitivity(
        base_proj, moved_proj, base_stats=mock_base_stats, alternate_stats=mock_alt_stats
    )
    assert sens_with_stats["stats_comparison_status"] == "available"
    assert sens_with_stats["stats_comparison"]["source"] == "stats_toolkit"
    wt_delta = sens_with_stats["stats_comparison"]["by_group"]["WT"]["states"]["Closed"]["delta_fraction"]
    assert wt_delta == pytest.approx(1.0 / 3.0, abs=1e-9)


@pytest.mark.asyncio
async def test_cm_module_adapters_and_separate_cluster_fit_warning():
    # BioEmu2 MDS cluster fit warning when comparing unmapped fits
    mds_a = {
        "source_pairwise_rmsd_sha256": "a" * 64,
        "stats_run": {"run_id": "run-a"},
        "candidate_ids": ["c0", "c1", "c2"],
        "cluster_labels": [0, 0, 1],
    }
    mds_b = {
        "source_pairwise_rmsd_sha256": "b" * 64,
        "stats_run": {"run_id": "run-b"},
        "candidate_ids": ["c0", "c1", "c2"],
        "cluster_labels": [1, 1, 0],
    }
    src_a = extract_bioemu2_cluster_population_source(mds_a, request_id="req1", group="G")
    src_b = extract_bioemu2_cluster_population_source(mds_b, request_id="req1", group="G")
    assert bioemu2_cluster_fit_id(mds_a, request_id="req1") != bioemu2_cluster_fit_id(mds_b, request_id="req1")
    p_a = await project_population_observations(
        None,
        sources=[src_a],
        definition={
            "observable": {"kind": "cluster_assignment", "cluster_fit_id": src_a["cluster_fit_id"]},
            "state_rules": [{"label": "C0", "equals": 0}, {"label": "C1", "equals": 1}],
        },
    )
    p_b = await project_population_observations(
        None,
        sources=[src_b],
        definition={
            "observable": {"kind": "cluster_assignment", "cluster_fit_id": src_b["cluster_fit_id"]},
            "state_rules": [{"label": "C0", "equals": 0}, {"label": "C1", "equals": 1}],
        },
    )
    sens = compare_population_sensitivity(p_a, p_b)
    assert "cluster_labels_from_separate_fits_unmapped" in sens["warnings"]

    # BioEmu2 convergence rollout adapter preserves frame 0 (time_ns == 0.0)
    rollout_src = extract_bioemu2_rollout_population_source(
        [{"rollout_id": "r0", "time_ns": [0.0, 1.0, 2.0], "rmsd_to_x0_angstrom": [0.0, 1.5, 2.8], "x0_index": 0}],
        {"time_units": "ns"},
        request_id="req-roll",
    )
    r_proj = await project_population_observations(
        None,
        sources=[rollout_src],
        definition={
            "observable": {"kind": "stored_field", "field": "rmsd_to_x0_angstrom"},
            "state_rules": [{"label": "Near", "lower": 0.0, "upper": 2.0}],
        },
    )
    assert r_proj.row_count == 3
    assert r_proj.columns["times"][0] == 0.0
    assert r_proj.sampling_basis == "time_series"
    assert r_proj.unit_of_independence == "replica"

    # CM ensemble + state landscape adapters
    cm_src = build_cm_population_source_payload({
        "request_id": "req-cm",
        "backend": "bioemu2_ensemble",
        "sampling_kind": "equilibrium",
        "expected_cardinality": 2,
        "candidates": [
            {"candidate_id": "k0", "backend_coordinates": {"ordered_seed": 1, "sample_index": 0}},
            {"candidate_id": "k1", "backend_coordinates": {"ordered_seed": 1, "sample_index": 1}},
        ],
    }, mds=mds_a)
    assert len(cm_src["observations"]) == 2
    sl_src = build_state_landscape_population_source({
        "request_id": "req-sl",
        "analysis_id": "an-1",
        "rows": [{
            "pair_id": "c0__c1",
            "candidate_a_id": "c0",
            "candidate_b_id": "c1",
            "target_id": "T1",
            "entity_instance_id": "E1",
            "auth_asym_id": "A",
            "auth_seq_id": 10,
            "metrics": {"native_score": -1.2},
            "availability": {"native_score": "available"},
        }],
    })
    assert sl_src["observations"][0]["pair_id"] == "c0__c1"


# =============================================================================
# Router Endpoints under /api/analytics/populations/*
# =============================================================================


@pytest.mark.asyncio
async def test_analytics_populations_preview_and_validation_endpoints():
    engine, factory = await _make_session()
    app = FastAPI()
    app.include_router(analytics_router.router, prefix="/api/analytics")

    async def _override_session():
        async with factory() as s:
            yield s

    app.dependency_overrides[get_session] = _override_session
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Validate definition
            r_val = await client.post("/api/analytics/populations/definitions/validate", json={
                "definition": {
                    "observable": {"kind": "stored_field", "field": "iptm"},
                    "state_rules": [{"label": "High", "lower": 0.8, "upper": 1.0}],
                },
            })
            assert r_val.status_code == 200
            assert r_val.json()["valid"] is True
            assert len(r_val.json()["definition_digest"]) == 64

            # Invalid brush definition -> 400
            r_bad = await client.post("/api/analytics/populations/definitions/validate", json={
                "definition": {
                    "observable": {"kind": "plot_brush"},
                    "state_rules": [{"label": "A", "equals": 1}],
                },
            })
            assert r_bad.status_code == 400

            # 2. Geometry preview endpoint (distance + atom identities)
            r_geom = await client.post("/api/analytics/populations/geometry/preview", json={
                "observable": {
                    "metric": "distance",
                    "sites": [
                        {"chain_id": "A", "res_num": 1, "atom_name": "CA"},
                        {"chain_id": "A", "res_num": 2, "atom_name": "CA"},
                    ],
                },
                "structure": {
                    "atoms": [
                        {"chain_id": "A", "res_num": 1, "atom_name": "CA", "coord": [0, 0, 0]},
                        {"chain_id": "A", "res_num": 2, "atom_name": "CA", "coord": [3, 4, 0]},
                    ],
                },
            })
            assert r_geom.status_code == 200
            gbody = r_geom.json()
            assert gbody["eligible"] is True
            assert gbody["value"] == pytest.approx(5.0, abs=1e-12)
            assert len(gbody["resolved_atoms"]) == 2

            # 3. Definition preview + alternate definition sensitivity
            r_prev = await client.post("/api/analytics/populations/definitions/preview", json={
                "sources": [{
                    "source_kind": "inline_observations",
                    "source_id": "s1",
                    "group": "WT",
                    "observations": [
                        {"observation_id": "m1", "score": 0.72},
                        {"observation_id": "m2", "score": 0.85},
                        {"observation_id": "m3", "score": None},
                    ],
                }],
                "definition": {
                    "observable": {"kind": "stored_field", "field": "score"},
                    "state_rules": [{"label": "Pass", "lower": 0.80, "upper": 1.0}],
                },
                "alternate_definition": {
                    "observable": {"kind": "stored_field", "field": "score"},
                    "state_rules": [{"label": "Pass", "lower": 0.70, "upper": 1.0}],
                },
            })
            assert r_prev.status_code == 200
            pbody = r_prev.json()
            assert pbody["row_count"] == 3
            assert pbody["stats_authority"] == "stats_toolkit_required"
            assert pbody["mapping_diagnostics"]["excluded_by_reason"] == {"missing_value": 1}
            assert pbody["sensitivity"]["reclassified_count"] == 1
            assert pbody["sensitivity"]["eligibility_delta"] == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_c205_native_rfd4_inventory_retained_vs_all_and_overlapping_parquet(tmp_path: Path, monkeypatch):
    from scripts.bms_rfd4.publication import NativeObserver, publish
    from scripts.lib.rfd4_proteina_contract import normalize_request
    from services.rfd4_proteina_results import publish_native_generation
    from test_denovo_canonical_return import cif_ensemble

    monkeypatch.setenv("BMS_DATA", str(tmp_path))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(tmp_path))
    output = tmp_path / "output"
    root = output / "collected/rfd4_proteina"
    root.mkdir(parents=True)
    observer = NativeObserver()
    sequence = {"chain_id": "B", "chain_type": "PROTEIN", "sequence": "AA"}
    for name, population, rew in [("final1", "final_beam", 0.9), ("roll1", "completed_rollout", 0.4)]:
        p = root / f"{name}.cif"
        p.write_bytes(cif_ensemble())
        observer.events.append({
            "event": "native_writer",
            "example_id": name,
            "path": str(p),
            "population": population,
            "sequences": [sequence],
            "reward": rew,
        })
    observer.events.append({"event": "search_scoring", "population": "ranking_intermediate", "reward": 0.2})
    publish(
        root,
        normalize_request({"input": {"kind": "unconditional", "name": "spec", "chains": [{"chain_id": "B", "min_length": 2, "max_length": 2}]}}),
        {"execution_status": "completed"},
        observer,
    )

    engine, factory = await _make_session()
    try:
        async with factory() as session:
            job = Job(
                id="rfd4-job-1",
                name="RFD4_Gen",
                status="completed",
                model_id="rfd4_proteina",
                mode="generate",
                params={},
                output_dir=str(output),
            )
            session.add(job)
            await session.commit()
            await publish_native_generation(session, job, output)
            await session.commit()

            # All returned records (full inventory, never paginated!)
            defn = {
                "observable": {"kind": "stored_field", "field": "reward"},
                "event_mode": "overlapping",
                "state_rules": [
                    {"label": "AboveHalf", "lower": 0.5, "upper": 1.0},
                    {"label": "Positive", "lower": 0.0, "upper": 1.0, "lower_inclusive": False},
                ],
            }
            proj_all = await project_population_observations(
                session,
                sources=[{"source_kind": "native_generation", "job_id": "rfd4-job-1", "group": "All", "limit": 1}],
                definition=defn,
            )
            assert proj_all.row_count == 3
            assert proj_all.mapping_diagnostics["representative_cap_ignored"] is True
            assert proj_all.mapping_diagnostics["source_coverage"][0]["selection_scope"] == "all_returned"
            kinds = {ref["kind"] for ref in proj_all.columns["candidate_refs"] if ref}
            assert "native_document" in kinds
            assert "native_observation" in kinds

            # Overlapping event_indicators Arrow/Parquet bindings match Stats Toolkit
            tbl = proj_all.to_pyarrow_table()
            assert "event_indicators.AboveHalf" in tbl.column_names
            assert "event_indicators.Positive" in tbl.column_names
            vars_bind = proj_all.stats_toolkit_variables()
            assert "states" not in vars_bind
            assert sorted(vars_bind["event_indicators"]) == [
                "event_indicators.AboveHalf",
                "event_indicators.Positive",
            ]

            # Retained subset explicitly tagged distinct from all_returned
            proj_ret = await project_population_observations(
                session,
                sources=[{
                    "source_kind": "native_generation",
                    "job_id": "rfd4-job-1",
                    "group": "Retained",
                    "population_filter": ["final_beam"],
                }],
                definition=defn,
            )
            assert proj_ret.row_count == 1
            assert proj_ret.mapping_diagnostics["source_coverage"][0]["selection_scope"] == "retained_subset"
            assert "selection_scope:retained_subset" in proj_ret.columns["additional_flags"][0]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_c205_fingerprint_staleness_unwrap_xtc_nested_and_binary_mode(tmp_path: Path):
    import numpy as np
    import biotite.structure as struc
    from biotite.structure.io import gro as biotite_gro, xtc as biotite_xtc

    # 1. Verify read-only compute_source_fingerprints detects staleness on Design mutation
    engine, factory = await _make_session()
    try:
        async with factory() as session:
            job = Job(
                id="job-fp",
                name="FPJob",
                status="completed",
                model_id="boltz2",
                mode="predict",
                params={},
                provenance={},
            )
            d1 = Design(id="fp-d1", job_id="job-fp", name="m1", pdb_path=str(tmp_path / "m1.pdb"), iptm=0.80)
            session.add_all([job, d1])
            await session.commit()

            fp_before = await compute_source_fingerprints(
                session,
                sources=[{"source_kind": "structure_prediction", "job_id": "job-fp"}],
            )
            assert fp_before[0]["status"] == "available"
            assert fp_before[0]["row_count"] == 1

            # Add a second design -> fingerprint must change (staleness detection)
            session.add(Design(id="fp-d2", job_id="job-fp", name="m2", pdb_path=str(tmp_path / "m2.pdb"), iptm=0.90))
            await session.commit()
            fp_after = await compute_source_fingerprints(
                session,
                sources=[{"source_kind": "structure_prediction", "job_id": "job-fp"}],
            )
            assert fp_after[0]["row_count"] == 2
            assert fp_after[0]["fingerprint"] != fp_before[0]["fingerprint"]

            # 2. Verify pbc_policy='unwrap' on XTC trajectory + binary mode + nested parent_id
            gro_path = tmp_path / "top.gro"
            xtc_path = tmp_path / "traj.xtc"
            arr = struc.AtomArray(2)
            arr.chain_id = np.array(["A", "A"])
            arr.res_id = np.array([1, 2])
            arr.res_name = np.array(["ALA", "GLY"])
            arr.atom_name = np.array(["CA", "CA"])
            arr.element = np.array(["C", "C"])
            arr.coord = np.array([[1.0, 0.0, 0.0], [3.0, 0.0, 0.0]], dtype=np.float32)
            arr.box = np.diag([20.0, 20.0, 20.0]).astype(np.float32)
            gf = biotite_gro.GROFile()
            gf.set_structure(arr)
            gf.write(str(gro_path))

            # Atom 1 stays near x=1; Atom 2 moves +2 A/frame, wrapping across 20 A box at frame 2
            coords_xtc = np.array([
                [[1.0, 0.0, 0.0], [18.0, 0.0, 0.0]],
                [[1.0, 0.0, 0.0], [19.5, 0.0, 0.0]],
                [[1.0, 0.0, 0.0], [1.0, 0.0, 0.0]],  # wrapped +1.5 A -> unwrapped x=21.0 => dist from 1.0 is 20.0
            ], dtype=np.float32)
            boxes = np.repeat(np.diag([20.0, 20.0, 20.0]).astype(np.float32)[None, :, :], 3, axis=0)
            xf = biotite_xtc.XTCFile()
            xf.set_coord(coords_xtc)
            xf.set_time(np.array([0.0, 10.0, 20.0], dtype=np.float32))
            xf.set_box(boxes)
            xf.write(str(xtc_path))

            proj_unwrap = await project_population_observations(
                session,
                sources=[{
                    "source_kind": "structure_file",
                    "path": str(xtc_path),
                    "topology_path": str(gro_path),
                    "group": "WT",
                    "replica_id": "rep1",
                    "parent_id": "parent_run_1",
                }],
                definition={
                    "observable": {
                        "kind": "distance",
                        "pbc_policy": "unwrap",
                        "sites": [
                            {"res_num": 1, "atom_name": "CA"},
                            {"res_num": 2, "atom_name": "CA"},
                        ],
                    },
                    "event_mode": "binary",
                    "target_state": "Extended",
                    "state_rules": [{"label": "Extended", "lower": 19.0, "upper": 30.0}],
                },
            )
            assert proj_unwrap.row_count == 3
            assert proj_unwrap.event_mode == "binary"
            assert proj_unwrap.sampling_basis == "time_series"
            assert proj_unwrap.columns["values"][0] == pytest.approx(17.0, abs=1e-2)
            assert proj_unwrap.columns["values"][1] == pytest.approx(18.5, abs=1e-2)
            assert proj_unwrap.columns["values"][2] == pytest.approx(20.0, abs=1e-2)
            assert proj_unwrap.columns["event_indicators"]["Extended"] == [0, 0, 1]
            assert proj_unwrap.columns["unit_ids"] == ["parent_run_1"] * 3
            assert proj_unwrap.mapping_diagnostics["pbc_applied_count"] == 3
            assert proj_unwrap.stats_toolkit_variables()["states"] == ["states"]
            assert proj_unwrap.to_stats_toolkit_params()["target_state"] == "Extended"
    finally:
        await engine.dispose()
