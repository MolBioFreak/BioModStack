from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import statistics
from types import SimpleNamespace
from typing import Any
import uuid

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import (
    AnalysisRun,
    Base,
    ConformationalMappingRecord,
    Job,
)
from routers import conformational_mapping as cm_router
from services import analysis_autorun
from services.conformational_mapping import (
    analysis as cm_analysis,
    bioemu2_convergence,
    bioemu2_mds,
    persistence as cm_persistence,
    submission as cm_submission,
)
from services.conformational_mapping.bioemu2_contract import (
    BIOEMU2_BACKEND,
    BIOEMU2_BACKEND_DIR,
    BIOEMU2_PAIRWISE_RMSD_FILENAME,
    BIOEMU2_ROLLOUT_RMSD_FILENAME,
    build_bioemu2_coordinates,
)
from services.conformational_mapping.contracts import (
    AA_ORDER,
    canonical_json_bytes,
    canonical_sha256,
    candidate_id,
    validate_schema,
)
from services.conformational_mapping.frustratometer_adapter import (
    default_cm_frustratometer_settings,
)
from services.conformational_mapping.persistence import (
    ConformationalPersistenceError,
    ingest_result_bundle,
    persist_bioemu2_convergence_record,
    persist_bioemu2_mds_record,
)
from services.conformational_mapping.request_builder import (
    materialize_trusted_internal_request,
)
from services.result_ingester import ingest_job_results
from services.stats_toolkit_client import (
    STATS_TOOLKIT_UNAVAILABLE_REASON,
    StatsToolkitClient,
)
from tests.test_conformational_mapping_bioemu2_api import (
    _bioemu2_request_params,
    _build_bioemu2_result_tree,
    _make_complex_snapshot,
    _minimal_mmcif_bytes,
    _mock_toolkit_client,
)
from tests.test_conformational_mapping_bioemu2_propagation_api import (
    _build_propagation_result_tree,
    _propagation_request_params,
)
from tests.test_conformational_mapping_optional_frustratometer import (
    _canonical_analysis_policy,
    _write_native_frustratometer_output,
)


def _load_script_module(rel_path: str, module_name: str):
    repo_root = Path(__file__).resolve().parents[3]
    script_path = repo_root / rel_path
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_hierarchical_summary(inputs: dict[str, Any]) -> dict[str, Any]:
    expected: dict[str, list[str]] = inputs["expected"]
    series: dict[str, dict[str, dict[str, Any]]] = inputs["series"]
    value_mode = inputs.get("value_mode", "numeric")
    expected_outer_count = len(expected)
    expected_coordinate_count = sum(len(inners) for inners in expected.values())
    out: dict[str, Any] = {}
    for key, grid in series.items():
        strata: dict[str, Any] = {}
        stratum_means: list[float] = []
        valid_coords = 0
        for outer, expected_inners in expected.items():
            row = grid.get(outer) or {}
            vals: list[float] = []
            valid_inners: list[str] = []
            for inner in expected_inners:
                if inner in row and row[inner] is not None:
                    valid_inners.append(inner)
                    v = row[inner]
                    vals.append((1.0 if v else 0.0) if value_mode == "boolean_fraction" else float(v))
            valid_coords += len(valid_inners)
            if vals:
                smean = statistics.mean(vals)
                stratum_means.append(smean)
                strata[outer] = {"mean": smean, "valid_inner": valid_inners, "expected_inner": list(expected_inners)}
            else:
                strata[outer] = {"mean": None, "valid_inner": [], "expected_inner": list(expected_inners)}
        if not stratum_means:
            out[key] = {"has_valid_data": False, "mean": None}
            continue
        mean = statistics.mean(stratum_means)
        out[key] = {
            "has_valid_data": True,
            "mean": mean,
            "outer_support_fraction": len(stratum_means) / expected_outer_count if expected_outer_count else 0.0,
            "coordinate_support_fraction": valid_coords / expected_coordinate_count if expected_coordinate_count else 0.0,
            "valid_outer_count": len(stratum_means),
            "expected_outer_count": expected_outer_count,
            "valid_coordinate_count": valid_coords,
            "expected_coordinate_count": expected_coordinate_count,
            "between_variance": statistics.pvariance(stratum_means) if len(stratum_means) > 1 else 0.0,
            "between_range": max(stratum_means) - min(stratum_means),
            "stratum_mean_median": statistics.median(stratum_means),
            "stratum_mean_iqr": 0.0,
            "strata": strata,
        }
    return {"series_results": out}


def _install_hierarchical_toolkit(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-hier", "name": "BioModStack analyses"}]})
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        tool_id = body["tool_id"]
        if tool_id == "descriptive.hierarchical_summary":
            result = _fake_hierarchical_summary(body["inputs"])
        elif tool_id == "inference.correlation_matrix":
            cols = list(body["inputs"]["columns"].keys())
            pairs = []
            for i, left in enumerate(cols):
                for right in cols[i + 1 :]:
                    pairs.append({"var_a": left, "var_b": right, "statistic": 0.9, "p_value": 0.01, "adjusted_p_value": 0.01})
            result = {"pairs": pairs}
        elif tool_id == "descriptive.summary":
            vals = body["inputs"]["columns"]["spearman"]
            result = {"columns": {"spearman": {"median": statistics.median(vals)}}}
        else:
            return httpx.Response(404, json={"detail": f"unexpected tool {tool_id}"})
        return httpx.Response(200, json={
            "run_id": f"run-{tool_id}-{len(calls)}",
            "workspace_id": "ws-hier",
            "tool_id": tool_id,
            "status": "completed",
            "result": result,
        })

    monkeypatch.setattr(
        "services.stats_toolkit_client.get_stats_toolkit_client",
        lambda **_: StatsToolkitClient(base_url="http://stats.test", transport=httpx.MockTransport(handler)),
    )
    return calls


def _minimal_landscape(cid: str, target_id: str, base: float) -> dict[str, Any]:
    residues = []
    for seq_idx, (auth_seq, wt) in enumerate([(10, "G"), (11, "A")], start=1):
        slots = []
        for aa in AA_ORDER:
            score = base + (0.25 if aa != wt else 0.0)
            slots.append({
                "mutation_aa": aa,
                "score": round(score, 4),
                "class": "neutral",
                "scoreable": True,
                "status": "ok",
                "reason": None,
            })
        residues.append({
            "entity_instance_id": "ent-A",
            "auth_asym_id": "A",
            "auth_seq_id": auth_seq,
            "insertion_code": "",
            "sequence_index": seq_idx,
            "wt": wt,
            "slots": slots,
        })
    return {
        "schema_name": "cm_frustration_landscape",
        "schema_version": 1,
        "target_id": target_id,
        "candidate_id": cid,
        "raw_csv_sha256": "1" * 64,
        "checkpoint_sha256": "2" * 64,
        "tool_sha256": "3" * 64,
        "threshold_policy_sha256": "4" * 64,
        "residues": residues,
    }


# ---------------------------------------------------------------------------
# Defect 1a: BioEmu2 propagation coordinate axes (multi-x0 endpoints & rollouts)
# ---------------------------------------------------------------------------

def test_bioemu2_propagation_endpoints_and_rollout_coordinate_axes_and_scoring(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_hierarchical_toolkit(monkeypatch)
    policy = _canonical_analysis_policy()

    # Equilibrium BioEmu2 coordinate axes remain unchanged ([target_id, ordered_seed], str(sample_index)).
    eq_coord = {"backend": BIOEMU2_BACKEND, "target_id": "t1", "ordered_seed": 42, "sample_index": 3}
    assert cm_analysis._coordinate_axes(eq_coord) == (
        canonical_json_bytes(["t1", 42]).decode("utf-8"),
        "3",
    )
    assert cm_analysis._pair_coordinate_axes(eq_coord) == ("42", "3")

    # Multi-x0 BioEmu2 endpoints: 2 x0 sources x 1 seed x 2 samples = 4 candidates.
    x0_sources = [
        {
            "x0_index": 0, "source_id": "x0-a", "staged_path": "inputs/x0/a.cif",
            "content_sha256": "a" * 64, "x0_candidate_id": None, "x0_source_request_id": None, "label": "A",
        },
        {
            "x0_index": 1, "source_id": "x0-b", "staged_path": "inputs/x0/b.cif",
            "content_sha256": "b" * 64, "x0_candidate_id": None, "x0_source_request_id": None, "label": "B",
        },
    ]
    ep_coords = build_bioemu2_coordinates(
        [{"target_id": "t1", "target_order": 0}],
        [42],
        2,
        bioemu2_settings={
            "sampling_kind": "propagation",
            "propagation": {
                "propagation_mode": "endpoints",
                "lag_time_ns": 10.0,
                "rollout_steps": 1,
                "x0_sources": x0_sources,
            },
        },
    )
    assert len(ep_coords) == 4
    ep_cands = [{"candidate_id": candidate_id(c), "backend_coordinates": c} for c in ep_coords]
    ep_ensemble = {"backend": BIOEMU2_BACKEND, "candidates": ep_cands}
    ep_landscapes = {
        c["candidate_id"]: _minimal_landscape(c["candidate_id"], "t1", 0.2 + 0.1 * i)
        for i, c in enumerate(ep_cands)
    }
    ep_analysis = cm_analysis.analyze_landscapes(ep_ensemble, ep_landscapes, policy=policy)
    assert ep_analysis["stats_status"] == "available"
    assert ep_analysis["exclusions"] == []
    assert ep_analysis["results"]
    assert all(row["expected_coordinate_count"] == 4 and row["valid_coordinate_count"] == 4 for row in ep_analysis["results"])
    # Pair axes distinguish x0_index too.
    assert len({cm_analysis._pair_coordinate_axes(c) for c in ep_coords}) == 4

    # Multi-step BioEmu2 rollout: 2 x0 sources x 1 seed x 2 samples x 3 steps = 12 candidates.
    ro_coords = build_bioemu2_coordinates(
        [{"target_id": "t1", "target_order": 0}],
        [42],
        2,
        bioemu2_settings={
            "sampling_kind": "propagation",
            "propagation": {
                "propagation_mode": "rollout",
                "lag_time_ns": 5.0,
                "rollout_steps": 2,
                "x0_sources": x0_sources,
            },
        },
    )
    assert len(ro_coords) == 12
    ro_cands = [{"candidate_id": candidate_id(c), "backend_coordinates": c} for c in ro_coords]
    ro_ensemble = {"backend": BIOEMU2_BACKEND, "candidates": ro_cands}
    ro_landscapes = {
        c["candidate_id"]: _minimal_landscape(c["candidate_id"], "t1", 0.1 + 0.05 * i)
        for i, c in enumerate(ro_cands)
    }
    ro_analysis = cm_analysis.analyze_landscapes(ro_ensemble, ro_landscapes, policy=policy)
    assert ro_analysis["stats_status"] == "available"
    assert ro_analysis["exclusions"] == []
    assert all(row["expected_coordinate_count"] == 12 and row["valid_coordinate_count"] == 12 for row in ro_analysis["results"])
    # Capped subset of rollout frames also scores cleanly with exact scored denominator.
    subset_ids = [ro_cands[0]["candidate_id"], ro_cands[5]["candidate_id"], ro_cands[11]["candidate_id"]]
    sub_analysis = cm_analysis.analyze_landscapes(
        ro_ensemble,
        {cid: ro_landscapes[cid] for cid in subset_ids},
        policy=policy,
        scored_candidate_ids=subset_ids,
    )
    assert sub_analysis["stats_status"] == "available"
    assert sub_analysis["exclusions"] == []
    assert all(row["expected_coordinate_count"] == 3 and row["valid_coordinate_count"] == 3 for row in sub_analysis["results"])
    assert len({cm_analysis._pair_coordinate_axes(c) for c in ro_coords}) == 12


# ---------------------------------------------------------------------------
# Defect 1b: Capped refresh denominator preserved in result_ingester.py
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_result_ingester_capped_refresh_preserves_scored_denominator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(tmp_path / "bms_results"))
    monkeypatch.setenv("BMS_CM_AUTHORIZATION_ENABLED", "0")

    preparer = _load_script_module(
        "scripts/prepare_conformational_mapping_frustratometer.py",
        "prepare_cm_frustra_capped_refresh",
    )
    postprocessor = _load_script_module(
        "scripts/postprocess_conformational_mapping_frustratometer.py",
        "postprocess_cm_frustra_capped_refresh",
    )

    req_id = str(uuid.uuid4())
    req_root = tmp_path / "bms_results" / f"conformational_mapping_{req_id}"
    params = _bioemu2_request_params(
        samples_per_seed=4,
        frustratometer_requiredness="optional",
    )
    params["frustratometer_settings"] = default_cm_frustratometer_settings()
    params["frustratometer_selection"] = {
        "max_candidates": 2,
        "selection_mode": "evenly_spaced",
        "exclude_physicality_rejected": False,
    }
    mat = materialize_trusted_internal_request(params, output_dir=req_root, request_id=req_id)
    req_doc = json.loads(mat.request_path.read_text(encoding="utf-8"))
    plan_doc = json.loads(mat.coordinate_plan_path.read_text(encoding="utf-8"))
    cids = [candidate_id(c) for c in plan_doc["coordinates"]]

    physicalities = [
        {"status": "passed", "reason": None, "mode": "high_quality", "checked": True}
        for _ in range(4)
    ]
    raw_canonical = tmp_path / "raw_canonical"
    _build_bioemu2_result_tree(
        raw_canonical,
        request_doc=req_doc,
        plan_doc=plan_doc,
        physicalities=physicalities,
        include_pairwise_rmsd=False,
    )
    snap_doc = _make_complex_snapshot(target_id=req_doc["targets"][0]["target_id"], candidate_ids=cids)
    (raw_canonical / "cm_complex_snapshots_v1.json").write_bytes(canonical_json_bytes([snap_doc]))

    # Prepare selects exactly 2 of 4 candidates (cids[0], cids[3]) and exposes both skipped & excluded keys.
    prepared_dir = tmp_path / "prepared"
    prep_manifest_path = tmp_path / "prep_manifest.json"
    prep_manifest = preparer.prepare_ensemble_candidates(
        parent_job_id=req_id,
        request_path=mat.request_path,
        snapshots_path=raw_canonical / "cm_complex_snapshots_v1.json",
        canonical_dir=raw_canonical,
        output_dir=prepared_dir,
        manifest_path=prep_manifest_path,
    )
    assert prep_manifest["selected_candidate_ids"] == [cids[0], cids[3]]
    assert prep_manifest["skipped_candidate_ids"] == [cids[1], cids[2]]
    assert prep_manifest["excluded_candidate_ids"] == [cids[1], cids[2]]

    # Write native Frustratometer outputs ONLY for the 2 selected candidates.
    candidate_outputs: dict[str, Path] = {}
    for idx, scored_cid in enumerate([cids[0], cids[3]]):
        out_root = tmp_path / "frustra_out" / scored_cid
        scores = {
            ("A", 10, "G"): {aa: 0.3 + 0.2 * idx + (0.15 if aa != "G" else 0.0) for aa in AA_ORDER},
            ("A", 11, "A"): {aa: -0.5 + 0.1 * idx + (0.2 if aa != "A" else 0.0) for aa in AA_ORDER},
        }
        _write_native_frustratometer_output(out_root, residue_scores=scores)
        candidate_outputs[scored_cid] = out_root

    # Postprocess with Stats Toolkit OFFLINE so worker produces stats_status='unavailable'.
    monkeypatch.setattr(
        "services.stats_toolkit_client.get_stats_toolkit_client",
        lambda **_: StatsToolkitClient(base_url="off"),
    )
    final_result = req_root / "final" / "conformational_mapping" / BIOEMU2_BACKEND_DIR / "canonical_result"
    final_result.parent.mkdir(parents=True, exist_ok=True)
    index = postprocessor.postprocess_frustratometer_results(
        request_path=mat.request_path,
        canonical_dir=raw_canonical,
        prepared_dir=prepared_dir,
        preparation_manifest_path=prep_manifest_path,
        candidate_outputs=candidate_outputs,
        output_dir=final_result,
    )
    assert index["analysis"]["stats_status"] == "unavailable"
    assert index["frustratometer_summary"]["status"] == "partial"
    assert index["frustratometer_summary"]["scored_candidate_ids"] == [cids[0], cids[3]]

    # Now Stats Toolkit is ONLINE on controller when result_ingester refreshes analysis.
    _install_hierarchical_toolkit(monkeypatch)

    db_path = tmp_path / "capped_refresh.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            job = Job(
                id=req_id,
                name="Capped BioEmu2 refresh",
                model_id="conformational_mapping",
                mode="map",
                status="running",
                params=mat.launch_params,
                output_dir=str(req_root),
                stage_family="conformational_mapping",
                stage_mode=BIOEMU2_BACKEND,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
            await cm_persistence.register_prepared_request(
                session,
                job=job,
                principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL,
                request=req_doc,
                coordinate_plan=plan_doc,
                resume_key="0" * 64,
                capability_sha256="a" * 64,
            )
            await session.commit()

            count = await ingest_job_results(req_id, req_root, session)
            await session.commit()
            assert count == 4

            analysis_row = (
                await session.execute(
                    select(ConformationalMappingRecord).where(
                        ConformationalMappingRecord.request_id == req_id,
                        ConformationalMappingRecord.record_type == "analysis",
                    )
                )
            ).scalar_one()
            analysis_payload = cm_persistence.resolve_json_value(analysis_row.payload_json)
            assert analysis_payload["stats_status"] == "available"
            assert analysis_payload["exclusions"] == []
            assert analysis_payload["results"]
            # Denominator MUST remain 2 (scored subset), NEVER 4!
            assert all(
                row["expected_coordinate_count"] == 2 and row["valid_coordinate_count"] == 2
                for row in analysis_payload["results"]
            )

            missingness_row = (
                await session.execute(
                    select(ConformationalMappingRecord).where(
                        ConformationalMappingRecord.request_id == req_id,
                        ConformationalMappingRecord.record_type == "missingness",
                    )
                )
            ).scalar_one()
            missingness_payload = cm_persistence.resolve_json_value(missingness_row.payload_json)
            assert missingness_payload["coordinate_exclusions"] == []
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Defect 1c: Optional all-excluded state comparison commits cleanly; required fails
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_optional_all_excluded_state_landscape_comparison_persists_cleanly_and_required_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(tmp_path / "bms_results"))
    monkeypatch.setenv("BMS_CM_AUTHORIZATION_ENABLED", "0")

    postprocessor = _load_script_module(
        "scripts/postprocess_conformational_mapping_frustratometer.py",
        "postprocess_cm_optional_state_skip",
    )

    req_id = str(uuid.uuid4())
    req_root = tmp_path / "req_opt_state"
    params = _bioemu2_request_params(
        samples_per_seed=2,
        frustratometer_requiredness="optional",
    )
    params["frustratometer_settings"] = default_cm_frustratometer_settings()
    params["frustratometer_selection"] = {
        "max_candidates": None,
        "selection_mode": "all",
        "exclude_physicality_rejected": True,
    }
    params["state_landscape_comparison"] = {
        "mode": "pairwise",
        "target_id": "target-be2",
        "scope": "all_within_target",
    }
    mat = materialize_trusted_internal_request(params, output_dir=req_root, request_id=req_id)
    req_doc = json.loads(mat.request_path.read_text(encoding="utf-8"))
    plan_doc = json.loads(mat.coordinate_plan_path.read_text(encoding="utf-8"))
    assert "state_landscape_comparison" in req_doc

    # All candidates rejected by physicality -> 0 selected -> finalize_ensemble_only skips Frustratometer.
    rejected_phys = [
        {"status": "rejected", "reason": "steric_clash", "mode": "high_quality", "checked": True},
        {"status": "rejected", "reason": "chain_break", "mode": "high_quality", "checked": True},
    ]
    raw_canonical = tmp_path / "canonical_all_rejected"
    _build_bioemu2_result_tree(
        raw_canonical,
        request_doc=req_doc,
        plan_doc=plan_doc,
        physicalities=rejected_phys,
        include_pairwise_rmsd=False,
    )
    final_result = tmp_path / "final_all_rejected"
    index = postprocessor.finalize_ensemble_only(
        request_path=mat.request_path,
        canonical_dir=raw_canonical,
        output_dir=final_result,
    )
    assert index["frustratometer_summary"]["requiredness"] == "optional"
    assert index["frustratometer_summary"]["status"] == "skipped"
    assert index["landscapes"] == []
    assert index["analysis"] is None

    ensemble_doc = json.loads((final_result / "cm_ensemble_v1.json").read_text(encoding="utf-8"))
    native_doc = json.loads((final_result / "cm_native_artifacts_v1.json").read_text(encoding="utf-8"))
    bundle = {
        "cm_ensemble_v1": ensemble_doc,
        "cm_native_artifacts_v1": native_doc,
        "cm_structure_maps": index["structure_maps"],
        "cm_frustration_landscapes": [],
        "cm_frustratometer_summary_v1": index["frustratometer_summary"],
        "cm_lineage": index["lineage"],
        "cm_derived_files": index["records"],
    }

    db_path = tmp_path / "opt_state.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            record = await cm_persistence.register_prepared_request(
                session,
                job=Job(
                    id=req_id, name="opt-skip-state", model_id="conformational_mapping",
                    mode="map", status="running", params=mat.launch_params, output_dir=str(req_root),
                    created_at=datetime.now(timezone.utc).replace(tzinfo=None),
                ),
                principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL,
                request=req_doc,
                coordinate_plan=plan_doc,
                resume_key="0" * 64,
                capability_sha256="b" * 64,
            )
            # Negative control 1: skipped optional run illegally carrying state_landscape_analyses fails closed.
            bad_state_bundle = {**bundle, "cm_state_landscape_analyses": [{"schema_name": "fake"}]}
            with pytest.raises(ConformationalPersistenceError, match="must not include state landscape analysis"):
                await ingest_result_bundle(session, record, bundle=bad_state_bundle, result_root=final_result)

            # Positive case: optional skipped run with requested state_landscape_comparison commits cleanly!
            await ingest_result_bundle(session, record, bundle=bundle, result_root=final_result)
            await session.commit()

            fake_http_req = SimpleNamespace(cookies={}, headers={}, state=SimpleNamespace())
            results = await cm_router.request_results(req_id, fake_http_req, session)
            by_type = {(r["type"], r["key"]): r["payload"] for r in results["records"]}
            assert ("request", "primary") in by_type
            assert ("ensemble", "primary") in by_type
            assert by_type[(
                "frustratometer_summary", "cm_frustratometer_summary_v1"
            )]["status"] == "skipped"
            assert all(r["type"] != "state_landscape_analysis" for r in results["records"])

            # Negative control 2: required run with requested state comparison still fails when missing!
            req_required_id = str(uuid.uuid4())
            req_required = copy.deepcopy(req_doc)
            req_required["request_id"] = req_required_id
            req_required["frustratometer_requiredness"] = "required"
            req_required.pop("request_sha256", None)
            req_required["request_sha256"] = canonical_sha256(req_required)
            rec_required = await cm_persistence.register_prepared_request(
                session,
                job=Job(
                    id=req_required_id, name="req-state", model_id="conformational_mapping",
                    mode="map", status="running", params={}, output_dir=str(req_root),
                    created_at=datetime.now(timezone.utc).replace(tzinfo=None),
                ),
                principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL,
                request=req_required,
                coordinate_plan=plan_doc,
                resume_key="0" * 64,
                capability_sha256="c" * 64,
            )
            with pytest.raises(ConformationalPersistenceError, match="requested state landscape analysis is missing"):
                await ingest_result_bundle(session, rec_required, bundle=bundle, result_root=final_result)

            # Negative control 3: optional run with status='partial' (scored landscapes) missing state analysis fails!
            partial_summary = {
                **index["frustratometer_summary"],
                "status": "partial",
                "selected_candidate_ids": [ensemble_doc["candidates"][0]["candidate_id"]],
                "scored_candidate_ids": [ensemble_doc["candidates"][0]["candidate_id"]],
                "skipped_candidate_ids": [ensemble_doc["candidates"][1]["candidate_id"]],
            }
            partial_bundle = {**bundle, "cm_frustratometer_summary_v1": partial_summary}
            with pytest.raises(ConformationalPersistenceError, match="requested state landscape analysis is missing"):
                await ingest_result_bundle(session, record, bundle=partial_bundle, result_root=final_result)
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Defect 2a: BioEmu2 MDS bounds (n=0, 1, 2, 1001), StatsToolkitError, canonical cluster_summary
# ---------------------------------------------------------------------------

def test_bioemu2_mds_bounds_zero_fallback_toolkit_error_and_canonical_cluster_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def forbid_handler(request: httpx.Request) -> httpx.Response:
        calls.append({"path": request.url.path})
        raise AssertionError("Stats Toolkit must not be invoked outside [3, 1000]")

    monkeypatch.setattr(bioemu2_mds, "get_stats_toolkit_client", lambda: _mock_toolkit_client(forbid_handler))

    # n == 0
    res0 = bioemu2_mds.compute_bioemu2_mds_via_toolkit([], candidate_ids=[])
    assert res0["status"] == "not_computed"
    assert res0["reason"] == "empty_distance_matrix"
    assert res0["stats_run"] is None
    assert res0["coordinates"] == []

    # n == 1 (ZERO local coordinate fabrication!)
    res1 = bioemu2_mds.compute_bioemu2_mds_via_toolkit([[0.0]], candidate_ids=["c0"])
    assert res1["status"] == "unavailable"
    assert res1["reason"] == "insufficient_candidates"
    assert res1["minimum_candidates"] == 3
    assert res1["stats_backend"] == "stats_toolkit"
    assert res1["stats_tool_id"] == "multivariate.distance_clustering"
    assert res1["stats_run"] is None
    assert res1["candidate_ids"] == ["c0"]
    assert res1["coordinates"] == []

    # n == 2 (ZERO local coordinate fabrication!)
    res2 = bioemu2_mds.compute_bioemu2_mds_via_toolkit([[0.0, 2.5], [2.5, 0.0]], candidate_ids=["c0", "c1"])
    assert res2["status"] == "unavailable"
    assert res2["reason"] == "insufficient_candidates"
    assert res2["minimum_candidates"] == 3
    assert res2["stats_backend"] == "stats_toolkit"
    assert res2["stats_tool_id"] == "multivariate.distance_clustering"
    assert res2["stats_run"] is None
    assert res2["candidate_ids"] == ["c0", "c1"]
    assert res2["coordinates"] == []

    # n == 1001 (> 1000 Toolkit limit -> unavailable, never raises or calls Toolkit!)
    n_big = 1001
    big_ids = [f"c{i}" for i in range(n_big)]
    big_matrix = [[0.0 if i == j else 1.0 for j in range(n_big)] for i in range(n_big)]
    res1001 = bioemu2_mds.compute_bioemu2_mds_via_toolkit(big_matrix, candidate_ids=big_ids)
    assert res1001["status"] == "unavailable"
    assert res1001["reason"] == "exceeds_toolkit_limit"
    assert res1001["maximum_candidates"] == 1000
    assert res1001["stats_backend"] == "stats_toolkit"
    assert res1001["stats_tool_id"] == "multivariate.distance_clustering"
    assert res1001["stats_run"] is None
    assert res1001["candidate_ids"] == big_ids
    assert res1001["coordinates"] == []
    assert calls == []

    # StatsToolkitError (e.g. HTTP 422 tool error) returns status='failed' cleanly instead of raising.
    def err_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-err", "name": "BioModStack analyses"}]})
        return httpx.Response(422, json={"detail": "synthetic toolkit error"})

    monkeypatch.setattr(bioemu2_mds, "get_stats_toolkit_client", lambda: _mock_toolkit_client(err_handler))
    dm3 = [[0.0, 1.0, 2.0], [1.0, 0.0, 1.5], [2.0, 1.5, 0.0]]
    res_err = bioemu2_mds.compute_bioemu2_mds_via_toolkit(dm3, candidate_ids=["a", "b", "c"])
    assert res_err["status"] == "failed"
    assert res_err["reason"] == "mds_computation_failed"
    assert "synthetic toolkit error" in res_err["error"]
    assert res_err["stats_run"] is None
    assert res_err["coordinates"] == []

    # Available n=3 emits canonical cluster_summary and top-level keys.
    def ok_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-ok", "name": "BioModStack analyses"}]})
        return httpx.Response(200, json={
            "run_id": "run-mds-canon",
            "workspace_id": "ws-ok",
            "tool_id": "multivariate.distance_clustering",
            "status": "completed",
            "result": {
                "method": "hierarchical",
                "linkage": "average",
                "mds_coordinates": [[0.0, 0.0], [3.0, 0.0], [0.0, 4.0]],
                "labels": [1, 1, 2],
                "n_clusters": 2,
                "noise_count": 0,
                "clusters": [
                    {"cluster_id": 1, "size": 2, "medoid_index": 0, "member_indices": [0, 1]},
                    {"cluster_id": 2, "size": 1, "medoid_index": 2, "member_indices": [2]},
                ],
                "silhouette_mean": 0.68,
                "method_version": "1.0.0",
            },
        })

    monkeypatch.setattr(bioemu2_mds, "get_stats_toolkit_client", lambda: _mock_toolkit_client(ok_handler))
    res_ok = bioemu2_mds.compute_bioemu2_mds_via_toolkit(dm3, candidate_ids=["cid-0", "cid-1", "cid-2"])
    assert res_ok["status"] == "available"
    assert res_ok["medoid_indices"] == [0, 2]
    assert res_ok["medoid_candidate_ids"] == ["cid-0", "cid-2"]
    assert res_ok["silhouette_score"] == pytest.approx(0.68)
    cs = res_ok["cluster_summary"]
    assert cs["n_clusters"] == 2
    assert cs["cluster_count"] == 2
    assert cs["silhouette_score"] == pytest.approx(0.68)
    assert cs["silhouette_mean"] == pytest.approx(0.68)
    assert cs["medoid_indices"] == [0, 2]
    assert cs["medoid_candidate_ids"] == ["cid-0", "cid-2"]
    assert cs["cluster_sizes"] == {"1": 2, "2": 1}
    assert cs["method"] == "hierarchical"
    assert cs["linkage"] == "average"
    assert cs["noise_count"] == 0
    assert len(cs["clusters"]) == 2


# ---------------------------------------------------------------------------
# Defect 2b: Strict manifest-only lookup rejects stale, tampered & foreign files
# ---------------------------------------------------------------------------

def test_bioemu2_strict_manifest_only_lookup_rejects_stale_tampered_and_foreign_files(
    tmp_path: Path,
) -> None:
    # 1. Equilibrium run WITHOUT pairwise RMSD declared in manifest + stale file planted in result_root and output_path.
    req_id = str(uuid.uuid4())
    mat = materialize_trusted_internal_request(
        _bioemu2_request_params(samples_per_seed=3, frustratometer_requiredness="disabled"),
        output_dir=tmp_path / "req_stale_mds",
        request_id=req_id,
    )
    req_doc = json.loads(mat.request_path.read_text(encoding="utf-8"))
    plan_doc = json.loads(mat.coordinate_plan_path.read_text(encoding="utf-8"))
    cids = [candidate_id(c) for c in plan_doc["coordinates"]]
    phys = [{"status": "passed", "reason": None, "mode": "high_quality", "checked": True} for _ in range(3)]
    res_root = tmp_path / "res_no_rmsd"
    _build_bioemu2_result_tree(
        res_root, request_doc=req_doc, plan_doc=plan_doc, physicalities=phys, include_pairwise_rmsd=False,
    )
    stale_rmsd = {
        "schema_name": "bioemu2_pairwise_rmsd", "schema_version": 1,
        "candidate_ids": cids, "atom_selection": "CA", "units": "angstrom",
        "distance_matrix": [[0.0, 1.0, 1.0], [1.0, 0.0, 1.0], [1.0, 1.0, 0.0]],
    }
    # Plant unmanifested file BOTH directly in result_root/native and in secondary output_path.
    (res_root / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME).write_bytes(canonical_json_bytes(stale_rmsd))
    secondary_out = tmp_path / "neighbor_run"
    (secondary_out / "native").mkdir(parents=True)
    (secondary_out / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME).write_bytes(canonical_json_bytes(stale_rmsd))
    assert bioemu2_mds.find_bioemu2_pairwise_rmsd_json(res_root, output_path=secondary_out) is None

    # 2. Tampered SHA-256 on manifest-declared pairwise RMSD raises ValueError.
    tampered_root = tmp_path / "res_tampered_mds"
    _build_bioemu2_result_tree(
        tampered_root, request_doc=req_doc, plan_doc=plan_doc, physicalities=phys, include_pairwise_rmsd=True,
    )
    (tampered_root / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256"):
        bioemu2_mds.find_bioemu2_pairwise_rmsd_json(tampered_root)

    # 3. Manifest-declared pairwise RMSD with valid SHA-256 but foreign candidate_ids raises ValueError.
    foreign_root = tmp_path / "res_foreign_mds"
    _build_bioemu2_result_tree(
        foreign_root, request_doc=req_doc, plan_doc=plan_doc, physicalities=phys, include_pairwise_rmsd=True,
    )
    foreign_payload = {
        "schema_name": "bioemu2_pairwise_rmsd", "schema_version": 1,
        "candidate_ids": ["foreign-0", "foreign-1", "foreign-2"],
        "atom_selection": "CA", "units": "angstrom",
        "distance_matrix": [[0.0, 1.0, 1.0], [1.0, 0.0, 1.0], [1.0, 1.0, 0.0]],
    }
    foreign_bytes = canonical_json_bytes(foreign_payload)
    (foreign_root / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME).write_bytes(foreign_bytes)
    nat = json.loads((foreign_root / "cm_native_artifacts_v1.json").read_text(encoding="utf-8"))
    for item in nat["files"]:
        if item["relative_path"] == f"native/{BIOEMU2_PAIRWISE_RMSD_FILENAME}":
            item["sha256"] = hashlib.sha256(foreign_bytes).hexdigest()
            item["bytes"] = len(foreign_bytes)
    (foreign_root / "cm_native_artifacts_v1.json").write_bytes(canonical_json_bytes(nat))
    ens = json.loads((foreign_root / "cm_ensemble_v1.json").read_text(encoding="utf-8"))
    ens["native_manifest_sha256"] = canonical_sha256(nat)
    (foreign_root / "cm_ensemble_v1.json").write_bytes(canonical_json_bytes(ens))
    with pytest.raises(ValueError, match="do not belong to cm_ensemble_v1.json"):
        bioemu2_mds.ingest_bioemu2_mds_for_result_root(foreign_root)

    # 4. Rollout convergence: unmanifested / secondary file ignored; tampered SHA rejected; foreign candidate_ids rejected.
    ro_req_id = str(uuid.uuid4())
    ro_mat = materialize_trusted_internal_request(
        _propagation_request_params(propagation_mode="rollout", lag_time_ns=10.0, rollout_steps=14),
        output_dir=tmp_path / "req_ro_manifest",
        request_id=ro_req_id,
    )
    ro_req = json.loads(ro_mat.request_path.read_text(encoding="utf-8"))
    ro_plan = json.loads(ro_mat.coordinate_plan_path.read_text(encoding="utf-8"))
    ro_cids = [candidate_id(c) for c in ro_plan["coordinates"]]
    x0_src = ro_req["bioemu2"]["propagation"]["x0_sources"][0]
    rollout_entry = {
        "rollout_id": "x0_s42_r0", "target_id": "target-be2", "x0_index": 0,
        "x0_source_sha256": x0_src["content_sha256"], "x0_candidate_id": x0_src["x0_candidate_id"],
        "ordered_seed": 42, "sample_index": 0,
        "candidate_ids": ro_cids, "step_indices": list(range(15)),
        "time_ns": [float(i * 10) for i in range(15)],
        "rmsd_to_x0_angstrom": [0.0] + [1.2] * 14,
    }

    # Unmanifested rollout RMSD ignored even if present in result_root/native and secondary output_path.
    no_ro_root = tmp_path / "ro_no_rmsd"
    _build_propagation_result_tree(
        no_ro_root, request_doc=ro_req, plan_doc=ro_plan, rollout_rmsd_rollouts=None,
    )
    stale_ro = {
        "schema_name": "bioemu2_rollout_rmsd", "schema_version": 1, "lag_time_ns": 10.0,
        "atom_selection": "CA", "units": "angstrom", "time_units": "ns", "rollouts": [rollout_entry],
    }
    (no_ro_root / "native" / BIOEMU2_ROLLOUT_RMSD_FILENAME).write_bytes(canonical_json_bytes(stale_ro))
    (secondary_out / "native" / BIOEMU2_ROLLOUT_RMSD_FILENAME).write_bytes(canonical_json_bytes(stale_ro))
    assert bioemu2_convergence.find_bioemu2_rollout_rmsd_json(no_ro_root, output_path=secondary_out) is None

    # Tampered SHA on manifest-declared rollout RMSD raises ValueError.
    tampered_ro_root = tmp_path / "ro_tampered"
    _build_propagation_result_tree(
        tampered_ro_root, request_doc=ro_req, plan_doc=ro_plan, rollout_rmsd_rollouts=[rollout_entry],
    )
    (tampered_ro_root / "native" / BIOEMU2_ROLLOUT_RMSD_FILENAME).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256"):
        bioemu2_convergence.find_bioemu2_rollout_rmsd_json(tampered_ro_root)

    # Foreign candidate_ids in rollout RMSD raises ValueError.
    foreign_ro_root = tmp_path / "ro_foreign"
    foreign_entry = {**rollout_entry, "candidate_ids": [f"other-run-{i}" for i in range(15)]}
    _build_propagation_result_tree(
        foreign_ro_root, request_doc=ro_req, plan_doc=ro_plan, rollout_rmsd_rollouts=[foreign_entry],
    )
    with pytest.raises(ValueError, match="do not belong to cm_ensemble_v1.json"):
        bioemu2_convergence.ingest_bioemu2_convergence_for_result_root(foreign_ro_root)


# ---------------------------------------------------------------------------
# Defect 2c: Endpoints & equilibrium skip convergence even with stale secondary file
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_bioemu2_endpoints_never_run_convergence_and_2pt_mds_is_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(tmp_path / "bms_results"))
    monkeypatch.setenv("BMS_CM_AUTHORIZATION_ENABLED", "0")

    req_id = str(uuid.uuid4())
    mat = materialize_trusted_internal_request(
        _propagation_request_params(
            propagation_mode="endpoints", lag_time_ns=10.0, rollout_steps=1, samples_per_seed=2,
        ),
        output_dir=tmp_path / "ep_req",
        request_id=req_id,
    )
    req_doc = json.loads(mat.request_path.read_text(encoding="utf-8"))
    plan_doc = json.loads(mat.coordinate_plan_path.read_text(encoding="utf-8"))
    cids = [candidate_id(c) for c in plan_doc["coordinates"]]

    output_dir = tmp_path / "ep_out"
    canonical_root = output_dir / "final" / "conformational_mapping" / BIOEMU2_BACKEND_DIR / "canonical_result"
    _build_propagation_result_tree(
        canonical_root, request_doc=req_doc, plan_doc=plan_doc, rollout_rmsd_rollouts=None,
    )
    # Add a 2-point pairwise RMSD to the verified manifest (tests n=2 -> unavailable, zero fallback!).
    rmsd2 = {
        "schema_name": "bioemu2_pairwise_rmsd", "schema_version": 1,
        "candidate_ids": cids, "atom_selection": "CA", "units": "angstrom",
        "distance_matrix": [[0.0, 1.8], [1.8, 0.0]],
    }
    rmsd2_bytes = canonical_json_bytes(rmsd2)
    (canonical_root / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME).write_bytes(rmsd2_bytes)
    nat = json.loads((canonical_root / "cm_native_artifacts_v1.json").read_text(encoding="utf-8"))
    nat["files"].append({
        "relative_path": f"native/{BIOEMU2_PAIRWISE_RMSD_FILENAME}",
        "sha256": hashlib.sha256(rmsd2_bytes).hexdigest(),
        "bytes": len(rmsd2_bytes),
        "media_type": "application/json",
        "semantic_role": "optional_analytics",
        "candidate_id": None,
        "backend_coordinates": None,
        "provenance_sha256": req_doc["request_sha256"],
        "related_paths": [],
    })
    (canonical_root / "cm_native_artifacts_v1.json").write_bytes(canonical_json_bytes(nat))
    ens = json.loads((canonical_root / "cm_ensemble_v1.json").read_text(encoding="utf-8"))
    ens["native_manifest_sha256"] = canonical_sha256(nat)
    (canonical_root / "cm_ensemble_v1.json").write_bytes(canonical_json_bytes(ens))
    # Also refresh cm_derived_index_v1.json source_ensemble_sha256 after updating native_manifest_sha256.
    derived_idx = json.loads((canonical_root / "cm_derived_index_v1.json").read_text(encoding="utf-8"))
    derived_idx.pop("index_sha256", None)
    derived_idx["source_ensemble_sha256"] = canonical_sha256(ens)
    derived_idx["index_sha256"] = canonical_sha256(derived_idx)
    (canonical_root / "cm_derived_index_v1.json").write_bytes(canonical_json_bytes(derived_idx))

    # Plant a stale neighboring rollout RMSD file in output_dir/native AND canonical_root/native!
    stale_rollout = {
        "schema_name": "bioemu2_rollout_rmsd", "schema_version": 1, "lag_time_ns": 10.0,
        "atom_selection": "CA", "units": "angstrom", "time_units": "ns",
        "rollouts": [{
            "rollout_id": "foreign_ro", "target_id": "target-be2", "x0_index": 0,
            "x0_source_sha256": "1" * 64, "x0_candidate_id": None, "ordered_seed": 42, "sample_index": 0,
            "candidate_ids": [f"f{i}" for i in range(15)],
            "time_ns": [float(i * 10) for i in range(15)],
            "rmsd_to_x0_angstrom": [0.0] + [1.1] * 14,
        }],
    }
    (output_dir / "native").mkdir(parents=True, exist_ok=True)
    (output_dir / "native" / BIOEMU2_ROLLOUT_RMSD_FILENAME).write_bytes(canonical_json_bytes(stale_rollout))
    (canonical_root / "native" / BIOEMU2_ROLLOUT_RMSD_FILENAME).write_bytes(canonical_json_bytes(stale_rollout))

    def forbid(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("Stats Toolkit must NOT be called for n=2 MDS or endpoints convergence")

    monkeypatch.setattr(bioemu2_mds, "get_stats_toolkit_client", lambda: _mock_toolkit_client(forbid))
    monkeypatch.setattr(bioemu2_convergence, "get_stats_toolkit_client", lambda: _mock_toolkit_client(forbid))

    db_path = tmp_path / "ep_skip.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            job = Job(
                id=req_id, name="BioEmu2 endpoints", model_id="conformational_mapping", mode="map",
                status="running", params=mat.launch_params, output_dir=str(output_dir),
                stage_family="conformational_mapping", stage_mode=BIOEMU2_BACKEND,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
            await cm_persistence.register_prepared_request(
                session, job=job, principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL,
                request=req_doc, coordinate_plan=plan_doc, resume_key="0" * 64, capability_sha256="e" * 64,
            )
            await session.commit()

            count = await ingest_job_results(req_id, output_dir, session)
            await session.commit()
            assert count == 2

            # Direct convergence hook also returns None for endpoints.
            assert await bioemu2_convergence.ingest_bioemu2_convergence_for_job(
                session, job, request_id=req_id, result_root=canonical_root, output_path=output_dir,
            ) is None

            fake_http_req = SimpleNamespace(cookies={}, headers={}, state=SimpleNamespace())
            results = await cm_router.request_results(req_id, fake_http_req, session)
            by_type = {(r["type"], r["key"]): r["payload"] for r in results["records"]}
            assert ("bioemu2_convergence", "cm_bioemu2_convergence_v1") not in by_type
            mds_rec = by_type[(
                "bioemu2_mds", "cm_bioemu2_mds_v1"
            )]
            assert mds_rec["status"] == "unavailable"
            assert mds_rec["reason"] == "insufficient_candidates"
            assert mds_rec["minimum_candidates"] == 3
            assert mds_rec["stats_run"] is None
            assert mds_rec["coordinates"] == []
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Defect 2d: Isolation of optional BioEmu2 analytics in result_ingester.py
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_result_ingester_isolates_mds_crash_and_preserves_canonical_and_convergence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(tmp_path / "bms_results"))
    monkeypatch.setenv("BMS_CM_AUTHORIZATION_ENABLED", "0")

    req_id = str(uuid.uuid4())
    mat = materialize_trusted_internal_request(
        _propagation_request_params(propagation_mode="rollout", lag_time_ns=10.0, rollout_steps=14),
        output_dir=tmp_path / "iso_req",
        request_id=req_id,
    )
    req_doc = json.loads(mat.request_path.read_text(encoding="utf-8"))
    plan_doc = json.loads(mat.coordinate_plan_path.read_text(encoding="utf-8"))
    cids = [candidate_id(c) for c in plan_doc["coordinates"]]
    x0_src = req_doc["bioemu2"]["propagation"]["x0_sources"][0]

    output_dir = tmp_path / "iso_out"
    canonical_root = output_dir / "final" / "conformational_mapping" / BIOEMU2_BACKEND_DIR / "canonical_result"
    _build_propagation_result_tree(
        canonical_root,
        request_doc=req_doc,
        plan_doc=plan_doc,
        rollout_rmsd_rollouts=[{
            "rollout_id": "x0_s42_r0", "target_id": "target-be2", "x0_index": 0,
            "x0_source_sha256": x0_src["content_sha256"], "x0_candidate_id": x0_src["x0_candidate_id"],
            "ordered_seed": 42, "sample_index": 0,
            "candidate_ids": cids, "step_indices": list(range(15)),
            "time_ns": [float(i * 10) for i in range(15)],
            "rmsd_to_x0_angstrom": [0.0, 1.1, 1.4, 1.3, 1.5, 1.45, 1.52, 1.48, 1.51, 1.49, 1.50, 1.53, 1.47, 1.50, 1.51],
        }],
    )

    # Inject an unexpected hard exception inside MDS ingestion!
    async def exploding_mds(*args, **kwargs):
        raise RuntimeError("simulated unexpected MDS crash")

    def conv_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-iso", "name": "BioModStack analyses"}]})
        return httpx.Response(200, json={
            "run_id": "run-conv-survived",
            "workspace_id": "ws-iso",
            "tool_id": "timeseries.convergence_diagnostics",
            "status": "completed",
            "result": {
                "n": 15, "tau_int": 2.5, "effective_sample_size": 6.0,
                "block_sem": 0.05, "converged": True, "method_version": "1.0.0",
            },
        })

    monkeypatch.setattr(bioemu2_mds, "ingest_bioemu2_mds_for_job", exploding_mds)
    monkeypatch.setattr(bioemu2_convergence, "get_stats_toolkit_client", lambda: _mock_toolkit_client(conv_handler))

    db_path = tmp_path / "iso.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            job = Job(
                id=req_id, name="Isolated analytics", model_id="conformational_mapping", mode="map",
                status="running", params=mat.launch_params, output_dir=str(output_dir),
                stage_family="conformational_mapping", stage_mode=BIOEMU2_BACKEND,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
            await cm_persistence.register_prepared_request(
                session, job=job, principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL,
                request=req_doc, coordinate_plan=plan_doc, resume_key="0" * 64, capability_sha256="f" * 64,
            )
            await session.commit()

            count = await ingest_job_results(req_id, output_dir, session)
            await session.commit()
            assert count == 15

            fake_http_req = SimpleNamespace(cookies={}, headers={}, state=SimpleNamespace())
            results = await cm_router.request_results(req_id, fake_http_req, session)
            by_type = {(r["type"], r["key"]): r["payload"] for r in results["records"]}
            # Canonical ensemble + request + sibling rollout convergence ALL persisted cleanly!
            assert len(by_type[(
                "ensemble", "primary"
            )]["candidates"]) == 15
            assert ("request", "primary") in by_type
            assert by_type[(
                "bioemu2_convergence", "cm_bioemu2_convergence_v1"
            )]["status"] == "available"
            assert by_type[(
                "bioemu2_convergence", "cm_bioemu2_convergence_v1"
            )]["stats_run"]["run_id"] == "run-conv-survived"
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Defect 3: Partial convergence failure + replaceable non-available + immutability + autorun recovery
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_partial_convergence_failure_persistence_immutability_and_autorun_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(tmp_path / "bms_results"))
    monkeypatch.setenv("BMS_CM_AUTHORIZATION_ENABLED", "0")

    req_id = str(uuid.uuid4())
    mat = materialize_trusted_internal_request(
        _propagation_request_params(
            propagation_mode="rollout", lag_time_ns=10.0, rollout_steps=14, samples_per_seed=2,
        ),
        output_dir=tmp_path / "rec_req",
        request_id=req_id,
    )
    req_doc = json.loads(mat.request_path.read_text(encoding="utf-8"))
    plan_doc = json.loads(mat.coordinate_plan_path.read_text(encoding="utf-8"))
    cids = [candidate_id(c) for c in plan_doc["coordinates"]]
    assert len(cids) == 30
    x0_src = req_doc["bioemu2"]["propagation"]["x0_sources"][0]

    output_dir = tmp_path / "rec_out"
    canonical_root = output_dir / "final" / "conformational_mapping" / BIOEMU2_BACKEND_DIR / "canonical_result"
    _build_propagation_result_tree(
        canonical_root,
        request_doc=req_doc,
        plan_doc=plan_doc,
        rollout_rmsd_rollouts=[
            {
                "rollout_id": "x0_s42_r0", "target_id": "target-be2", "x0_index": 0,
                "x0_source_sha256": x0_src["content_sha256"], "x0_candidate_id": x0_src["x0_candidate_id"],
                "ordered_seed": 42, "sample_index": 0,
                "candidate_ids": cids[:15], "step_indices": list(range(15)),
                "time_ns": [float(i * 10) for i in range(15)],
                "rmsd_to_x0_angstrom": [0.0] + [1.1 + 0.02 * (i % 3) for i in range(14)],
            },
            {
                "rollout_id": "x0_s42_r1", "target_id": "target-be2", "x0_index": 0,
                "x0_source_sha256": x0_src["content_sha256"], "x0_candidate_id": x0_src["x0_candidate_id"],
                "ordered_seed": 42, "sample_index": 1,
                "candidate_ids": cids[15:30], "step_indices": list(range(15)),
                "time_ns": [float(i * 10) for i in range(15)],
                "rmsd_to_x0_angstrom": [0.0] + [1.3 + 0.03 * (i % 4) for i in range(14)],
            },
        ],
    )
    # Also attach a verified 30x30 pairwise RMSD matrix into the manifest so both MDS & convergence recover.
    dm30 = [[0.0 if i == j else 1.5 for j in range(30)] for i in range(30)]
    rmsd30_doc = {
        "schema_name": "bioemu2_pairwise_rmsd", "schema_version": 1,
        "candidate_ids": cids, "atom_selection": "CA", "units": "angstrom",
        "distance_matrix": dm30,
    }
    rmsd30_bytes = canonical_json_bytes(rmsd30_doc)
    (canonical_root / "native" / BIOEMU2_PAIRWISE_RMSD_FILENAME).write_bytes(rmsd30_bytes)
    nat = json.loads((canonical_root / "cm_native_artifacts_v1.json").read_text(encoding="utf-8"))
    nat["files"].append({
        "relative_path": f"native/{BIOEMU2_PAIRWISE_RMSD_FILENAME}",
        "sha256": hashlib.sha256(rmsd30_bytes).hexdigest(),
        "bytes": len(rmsd30_bytes),
        "media_type": "application/json",
        "semantic_role": "optional_analytics",
        "candidate_id": None,
        "backend_coordinates": None,
        "provenance_sha256": req_doc["request_sha256"],
        "related_paths": [],
    })
    (canonical_root / "cm_native_artifacts_v1.json").write_bytes(canonical_json_bytes(nat))
    ens = json.loads((canonical_root / "cm_ensemble_v1.json").read_text(encoding="utf-8"))
    ens["native_manifest_sha256"] = canonical_sha256(nat)
    (canonical_root / "cm_ensemble_v1.json").write_bytes(canonical_json_bytes(ens))
    derived_idx = json.loads((canonical_root / "cm_derived_index_v1.json").read_text(encoding="utf-8"))
    derived_idx.pop("index_sha256", None)
    derived_idx["source_ensemble_sha256"] = canonical_sha256(ens)
    derived_idx["index_sha256"] = canonical_sha256(derived_idx)
    (canonical_root / "cm_derived_index_v1.json").write_bytes(canonical_json_bytes(derived_idx))

    # Phase 1: MDS hits StatsToolkitError; convergence succeeds on rollout 0 and fails transiently on rollout 1.
    conv_call_idx = 0

    def phase1_mds_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-rec", "name": "BioModStack analyses"}]})
        return httpx.Response(422, json={"detail": "synthetic MDS tool error"})

    def phase1_conv_handler(request: httpx.Request) -> httpx.Response:
        nonlocal conv_call_idx
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-rec", "name": "BioModStack analyses"}]})
        conv_call_idx += 1
        if conv_call_idx == 2:
            return httpx.Response(422, json={"detail": "synthetic rollout 2 error"})
        return httpx.Response(200, json={
            "run_id": "run-conv-r0-phase1",
            "workspace_id": "ws-rec",
            "tool_id": "timeseries.convergence_diagnostics",
            "status": "completed",
            "result": {"n": 15, "tau_int": 1.8, "effective_sample_size": 7.5, "block_sem": 0.06, "converged": True, "method_version": "1.0.0"},
        })

    monkeypatch.setattr(bioemu2_mds, "get_stats_toolkit_client", lambda: _mock_toolkit_client(phase1_mds_handler))
    monkeypatch.setattr(bioemu2_convergence, "get_stats_toolkit_client", lambda: _mock_toolkit_client(phase1_conv_handler))

    db_path = tmp_path / "recovery.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(analysis_autorun, "async_session", sessions)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            job = Job(
                id=req_id, name="Recovery rollout", model_id="conformational_mapping", mode="map",
                status="running", params=mat.launch_params, output_dir=str(output_dir),
                stage_family="conformational_mapping", stage_mode=BIOEMU2_BACKEND,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
            await cm_persistence.register_prepared_request(
                session, job=job, principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL,
                request=req_doc, coordinate_plan=plan_doc, resume_key="0" * 64, capability_sha256="1" * 64,
            )
            await session.commit()

            count = await ingest_job_results(req_id, output_dir, session)
            job.status = "completed"
            await session.commit()
            assert count == 30

            fake_http_req = SimpleNamespace(cookies={}, headers={}, state=SimpleNamespace())
            res1 = await cm_router.request_results(req_id, fake_http_req, session)
            by1 = {(r["type"], r["key"]): r["payload"] for r in res1["records"]}

            # MDS failed cleanly without aborting canonical ensemble or convergence.
            assert by1[(
                "bioemu2_mds", "cm_bioemu2_mds_v1"
            )]["status"] == "failed"
            assert by1[(
                "bioemu2_mds", "cm_bioemu2_mds_v1"
            )]["reason"] == "mds_computation_failed"

            # Partial convergence MUST be status='failed' (NOT 'available'!), preserving per-rollout statuses & errors.
            conv1 = by1[(
                "bioemu2_convergence", "cm_bioemu2_convergence_v1"
            )]
            assert conv1["status"] == "failed"
            assert conv1["reason"] == "convergence_computation_failed"
            assert conv1["stats_run"] is None
            assert conv1["rollouts"][0]["status"] == "available"
            assert conv1["rollouts"][1]["status"] == "failed"
            assert len(conv1["errors"]) == 1
            assert conv1["errors"][0]["rollout_id"] == "x0_s42_r1"

            # Both AnalysisRuns are failed (never falsely completed).
            runs1 = list((await session.execute(
                select(AnalysisRun).where(AnalysisRun.subject_id == req_id)
            )).scalars().all())
            assert {r.analysis_type: r.status for r in runs1} == {
                "bioemu2_ensemble_mds": "failed",
                "bioemu2_rollout_convergence": "failed",
            }

        # Phase 2: Stats Toolkit recovers online -> analysis_autorun upgrades BOTH cleanly!
        mds_ok_calls = 0
        conv_ok_calls = 0

        def phase2_mds_handler(request: httpx.Request) -> httpx.Response:
            nonlocal mds_ok_calls
            if request.url.path == "/api/v1/workspaces":
                return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-rec", "name": "BioModStack analyses"}]})
            mds_ok_calls += 1
            return httpx.Response(200, json={
                "run_id": "run-mds-recovered",
                "workspace_id": "ws-rec",
                "tool_id": "multivariate.distance_clustering",
                "status": "completed",
                "result": {
                    "mds_coordinates": [[float(i), float(i % 5)] for i in range(30)],
                    "labels": [1] * 15 + [2] * 15,
                    "n_clusters": 2,
                    "noise_count": 0,
                    "clusters": [
                        {"cluster_id": 1, "size": 15, "medoid_index": 0, "member_indices": list(range(15))},
                        {"cluster_id": 2, "size": 15, "medoid_index": 15, "member_indices": list(range(15, 30))},
                    ],
                    "silhouette_mean": 0.77,
                    "method_version": "1.0.0",
                },
            })

        def phase2_conv_handler(request: httpx.Request) -> httpx.Response:
            nonlocal conv_ok_calls
            if request.url.path == "/api/v1/workspaces":
                return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-rec", "name": "BioModStack analyses"}]})
            conv_ok_calls += 1
            return httpx.Response(200, json={
                "run_id": f"run-conv-recovered-{conv_ok_calls}",
                "workspace_id": "ws-rec",
                "tool_id": "timeseries.convergence_diagnostics",
                "status": "completed",
                "result": {
                    "n": 15, "tau_int": 1.9, "effective_sample_size": 7.8,
                    "block_sem": 0.04, "converged": True, "method_version": "1.0.0",
                },
            })

        monkeypatch.setattr(bioemu2_mds, "get_stats_toolkit_client", lambda: _mock_toolkit_client(phase2_mds_handler))
        monkeypatch.setattr(bioemu2_convergence, "get_stats_toolkit_client", lambda: _mock_toolkit_client(phase2_conv_handler))

        await analysis_autorun.ensure_viewer_minimum_analyses_for_job(req_id)
        assert mds_ok_calls == 1
        assert conv_ok_calls == 2

        # Reopen fresh session to prove durability across commit!
        async with sessions() as session:
            fake_http_req = SimpleNamespace(cookies={}, headers={}, state=SimpleNamespace())
            res2 = await cm_router.request_results(req_id, fake_http_req, session)
            by2 = {(r["type"], r["key"]): r["payload"] for r in res2["records"]}
            mds2 = by2[(
                "bioemu2_mds", "cm_bioemu2_mds_v1"
            )]
            assert mds2["status"] == "available"
            assert mds2["stats_run"]["run_id"] == "run-mds-recovered"
            assert mds2["cluster_summary"]["cluster_count"] == 2
            assert mds2["medoid_candidate_ids"] == [cids[0], cids[15]]

            conv2 = by2[(
                "bioemu2_convergence", "cm_bioemu2_convergence_v1"
            )]
            assert conv2["status"] == "available"
            assert conv2["reason"] is None
            assert conv2["errors"] == []
            assert all(ro["status"] == "available" for ro in conv2["rollouts"])
            assert len(conv2["stats_runs"]) == 2

            # Subsequent autorun reuses both settled records without calling Toolkit again.
            job_row = await session.get(Job, req_id)
            assert job_row is not None
            stats_counts = await analysis_autorun._ensure_job_stats_analyses(session, job_row)
            assert stats_counts["queued"] == 0
            assert stats_counts["reused"] >= 2
            assert mds_ok_calls == 1
            assert conv_ok_calls == 2

            # Completed 'available' records remain strictly immutable against conflicting writes!
            with pytest.raises(ConformationalPersistenceError, match="conflicts with previously ingested bytes"):
                await persist_bioemu2_mds_record(
                    session, req_id, {**mds2, "silhouette_score": 0.01},
                )
            with pytest.raises(ConformationalPersistenceError, match="conflicts with previously ingested bytes"):
                await persist_bioemu2_convergence_record(
                    session, req_id, {**conv2, "lag_time_ns": 999.0},
                )

            # Non-available 'not_computed' record is also replaceable cleanly without conflict.
            await persist_bioemu2_mds_record(
                session, req_id, {"status": "not_computed", "reason": "empty_distance_matrix"},
                record_key="cm_bioemu2_mds_not_computed_test",
            )
            await persist_bioemu2_mds_record(
                session, req_id, {"status": "available", "stats_run": {"run_id": "run-nc-upgrade"}},
                record_key="cm_bioemu2_mds_not_computed_test",
            )
            await persist_bioemu2_convergence_record(
                session, req_id, {"status": "not_computed", "reason": "rollout_rmsd_missing"},
                record_key="cm_bioemu2_conv_not_computed_test",
            )
            await persist_bioemu2_convergence_record(
                session, req_id, {"status": "available", "stats_run": {"run_id": "run-nc-conv-upgrade"}},
                record_key="cm_bioemu2_conv_not_computed_test",
            )
    finally:
        await engine.dispose()
