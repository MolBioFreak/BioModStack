"""API, schema, x0 staging, portable inputs, persistence, and Stats Toolkit convergence tests for BioEmu2 propagation."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import yaml
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import (
    AnalysisRun,
    Base,
    ConformationalMappingArtifact,
    ConformationalMappingRecord,
    ConformationalMappingSource,
    Job,
)
from routers import conformational_mapping as cm_router
from scripts.lib import portable_inputs
from scripts.lib.runtime_image_lifecycle import commit_release, object_path, transaction
from services.conformational_mapping import bioemu2_convergence
from services.conformational_mapping import persistence as cm_persistence
from services.conformational_mapping import submission as cm_submission
from services.conformational_mapping.bioemu2_contract import (
    BIOEMU2_BACKEND,
    BIOEMU2_CONVERGENCE_MIN_FRAMES,
    BIOEMU2_MODEL_ID,
    BIOEMU2_ROLLOUT_RMSD_FILENAME,
    BIOEMU2_UPSTREAM_COMMIT,
    BIOEMU2_UPSTREAM_TAG,
    default_cm_bioemu2_settings,
)
from services.conformational_mapping.contracts import (
    BioEmu2Coordinates,
    BioEmu2PropagationCoordinates,
    ContractValidationError,
    ResumeDescriptor,
    candidate_id,
    canonical_json_bytes,
    canonical_sha256,
    feature_policy_sha256,
    parse_backend_coordinates,
    request_sha256,
    validate_contract_bundle,
    validate_schema,
)
from services.conformational_mapping.frustratometer_adapter import build_cm_frustratometer_summary
from services.conformational_mapping.request_builder import (
    ConformationalMappingRequestError,
    materialize_trusted_internal_request,
    validate_materialized_coordinate_plan,
)
from services.result_ingester import ingest_job_results
from services.stats_toolkit_client import (
    STATS_TOOLKIT_UNAVAILABLE_REASON,
    StatsToolkitClient,
    clear_workspace_cache,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
NL = chr(10)


def _minimal_mmcif_bytes(label: str = "be2_prop") -> bytes:
    lines = [
        f"data_{label}",
        "_entry.id TEST",
        "_entity.id 1",
        "_entity.type polymer",
        "_struct_asym.id A",
        "_struct_asym.entity_id 1",
        "_entity_poly.entity_id 1",
        "_entity_poly.type polypeptide(L)",
        "_entity_poly.pdbx_seq_one_letter_code_can GA",
        "loop_",
        "_entity_poly_seq.entity_id",
        "_entity_poly_seq.num",
        "_entity_poly_seq.mon_id",
        "_entity_poly_seq.hetero",
        "1 1 GLY n",
        "1 2 ALA n",
        "loop_",
        "_atom_site.group_PDB",
        "_atom_site.id",
        "_atom_site.type_symbol",
        "_atom_site.label_atom_id",
        "_atom_site.label_alt_id",
        "_atom_site.label_comp_id",
        "_atom_site.label_asym_id",
        "_atom_site.label_entity_id",
        "_atom_site.label_seq_id",
        "_atom_site.pdbx_PDB_ins_code",
        "_atom_site.Cartn_x",
        "_atom_site.Cartn_y",
        "_atom_site.Cartn_z",
        "_atom_site.occupancy",
        "_atom_site.B_iso_or_equiv",
        "_atom_site.auth_seq_id",
        "_atom_site.auth_comp_id",
        "_atom_site.auth_asym_id",
        "_atom_site.auth_atom_id",
        "_atom_site.pdbx_PDB_model_num",
        "ATOM 1 N N . GLY A 1 1 ? 0.000 0.000 0.000 1.00 20.00 10 GLY A N 1",
        "ATOM 2 C CA . GLY A 1 1 ? 1.450 0.000 0.000 1.00 20.00 10 GLY A CA 1",
        "ATOM 3 C C . GLY A 1 1 ? 2.000 1.400 0.000 1.00 20.00 10 GLY A C 1",
        "ATOM 4 O O . GLY A 1 1 ? 1.300 2.400 0.000 1.00 20.00 10 GLY A O 1",
        "ATOM 5 N N . ALA A 1 2 ? 3.300 1.400 0.000 1.00 20.00 11 ALA A N 1",
        "ATOM 6 C CA . ALA A 1 2 ? 4.000 2.600 0.000 1.00 20.00 11 ALA A CA 1",
        "ATOM 7 C C . ALA A 1 2 ? 5.500 2.500 0.000 1.00 20.00 11 ALA A C 1",
        "ATOM 8 O O . ALA A 1 2 ? 6.100 1.400 0.000 1.00 20.00 11 ALA A O 1",
        "ATOM 9 C CB . ALA A 1 2 ? 3.500 3.900 0.500 1.00 20.00 11 ALA A CB 1",
        "#",
    ]
    return (NL.join(lines) + NL).encode("utf-8")


def _analysis_policy() -> dict[str, Any]:
    return cm_submission._canonical_analysis_policy()


def _make_complex_snapshot(target_id: str = "target-be2", candidate_ids: list[str] | None = None) -> dict[str, Any]:
    cids = candidate_ids or ["cand-0"]
    raw = {
        "schema_name": "cm_complex_snapshot",
        "schema_version": 1,
        "target_id": target_id,
        "target_order": 0,
        "original_source_path": "registered/source.cif",
        "original_source_sha256": "1" * 64,
        "entities": [
            {
                "entity_type": "protein",
                "source_entity_id": "ent-A",
                "count": 1,
                "ordered_instance_ids": ["A"],
                "sequence": "GA",
            }
        ],
        "bonds": [],
        "instance_mappings": [
            {
                "source_entity_id": "ent-A",
                "source_instance_id": "A",
                "runtime_target_id": target_id,
                "runtime_entity_id": "1",
                "runtime_instance_id": "A",
                "runtime_order": 0,
                "candidate_id": cid,
                "output_entity_id": "1",
                "output_label_asym_id": "A",
                "output_auth_asym_id": "A",
                "output_entity_order": 0,
            }
            for cid in cids
        ],
        "admission": {
            "token_count": 2,
            "atom_count": 9,
            "token_limit": 10000,
            "conversion_omissions": [],
        },
        "unsupported_fields": [],
    }
    raw["normalized_source_sha256"] = canonical_sha256(raw)
    validate_schema("cm_complex_snapshot_v1", raw)
    return raw


def _setup_bioemu2_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, str]:
    store = tmp_path / "image-store"
    sif_bytes = b"fake-bioemu2-sif-image-bytes"
    sif_sha = hashlib.sha256(sif_bytes).hexdigest()
    obj_path = object_path(store, sif_sha)
    obj_path.parent.mkdir(parents=True, exist_ok=True)
    obj_path.write_bytes(sif_bytes)
    obj_path.chmod(0o400)
    obj_path.parent.chmod(0o500)
    with transaction(store):
        commit_release(store, "production", {"BMS_BIOEMU2_CONTAINER_PATH": {"path": str(obj_path), "sha256": sif_sha}})

    weights_root = tmp_path / "weights" / "bioemu2"
    preview_dir = weights_root / BIOEMU2_MODEL_ID
    preview_dir.mkdir(parents=True, exist_ok=True)
    (preview_dir / "checkpoint.ckpt").write_bytes(b"fake-bioemu2-checkpoint")
    (preview_dir / "config.yaml").write_text("model: bioemu2-preview" + NL, encoding="utf-8")

    monkeypatch.setenv("BMS_RUNTIME_IMAGE_STORE", str(store))
    monkeypatch.setenv("BMS_RUNTIME_IMAGE_LANE", "production")
    monkeypatch.setenv("BMS_BIOEMU2_CONTAINER_PATH", str(obj_path))
    monkeypatch.setenv("BMS_BIOEMU2_WEIGHTS", str(weights_root))
    return obj_path, weights_root, sif_sha


def _x0_source_entry(
    idx: int = 0,
    *,
    source_id: str | None = None,
    sha256: str | None = None,
    x0_candidate_id: str | None = None,
    x0_source_request_id: str | None = None,
    label: str | None = None,
) -> dict[str, Any]:
    sid = source_id or f"cm_src_x0_{idx}"
    digest = sha256 or (f"{(idx + 1) % 10}" * 64)
    return {
        "x0_index": idx,
        "source_id": sid,
        "staged_path": f"registered/{sid}.cif",
        "content_sha256": digest,
        "x0_candidate_id": x0_candidate_id,
        "x0_source_request_id": x0_source_request_id,
        "label": label or f"x0-{idx}",
    }


def _propagation_request_params(
    *,
    propagation_mode: str = "rollout",
    lag_time_ns: float = 10.0,
    rollout_steps: int = 14,
    x0_sources: list[dict[str, Any]] | None = None,
    ordered_seeds: list[int] | None = None,
    samples_per_seed: int = 1,
    **overrides: Any,
) -> dict[str, Any]:
    sources = x0_sources if x0_sources is not None else [_x0_source_entry(0, x0_candidate_id="cm_be2_target-be2_" + "a" * 20)]
    params: dict[str, Any] = {
        "backend": BIOEMU2_BACKEND,
        "targets": [{"target_id": "target-be2", "target_order": 0}],
        "ordered_seeds": ordered_seeds if ordered_seeds is not None else [42],
        "samples_per_seed": samples_per_seed,
        "feature_policy": {
            "mode": "features_disabled_control_v1",
            "protein_msa_enabled": False,
            "templates_enabled": False,
            "rna_msa_enabled": False,
        },
        "runtime_policy": {"use_default_params": True},
        "analysis_policy": _analysis_policy(),
        "bioemu2": {
            **default_cm_bioemu2_settings(),
            "sampling_kind": "propagation",
            "propagation": {
                "propagation_mode": propagation_mode,
                "lag_time_ns": lag_time_ns,
                "rollout_steps": rollout_steps,
                "x0_sources": sources,
            },
        },
        "frustratometer_requiredness": "disabled",
    }
    params.update(overrides)
    return params


def _mock_toolkit_client(handler) -> StatsToolkitClient:
    clear_workspace_cache()
    return StatsToolkitClient(
        base_url="http://stats-toolkit.test",
        transport=httpx.MockTransport(handler),
    )


def _require_live_stats_toolkit() -> str:
    """Opt-in runtime gate: never probe localhost during pytest import/collection."""
    if os.environ.get("BMS_LIVE_STATS_TOOLKIT_TESTS") != "1":
        pytest.skip("Set BMS_LIVE_STATS_TOOLKIT_TESTS=1 to run live Stats Toolkit integration tests")
    if os.environ.get("_BIOXP_PYTEST_NETNS") == "1":
        pytest.skip("Live Stats Toolkit service not reachable inside route-free test netns")
    url = (os.environ.get("BMS_STATS_TOOLKIT_URL") or "http://127.0.0.1:18181").rstrip("/")
    try:
        resp = httpx.get(f"{url}/health/ready", timeout=5.0)
        if resp.status_code != 200:
            pytest.skip(f"Live Stats Toolkit at {url} returned HTTP {resp.status_code}")
    except Exception as exc:
        pytest.skip(f"Live Stats Toolkit service not reachable in this test namespace: {exc}")
    return url


def _write_rollout_rmsd_json(
    result_root: Path,
    *,
    lag_time_ns: float = 10.0,
    rollouts: list[dict[str, Any]],
) -> Path:
    native_dir = result_root / "native"
    native_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_name": "bioemu2_rollout_rmsd",
        "schema_version": 1,
        "lag_time_ns": lag_time_ns,
        "atom_selection": "CA",
        "units": "angstrom",
        "time_units": "ns",
        "rollouts": rollouts,
    }
    path = native_dir / BIOEMU2_ROLLOUT_RMSD_FILENAME
    path.write_bytes(canonical_json_bytes(payload))
    return path


def _build_propagation_result_tree(
    result_root: Path,
    *,
    request_doc: dict[str, Any],
    plan_doc: dict[str, Any],
    rollout_rmsd_rollouts: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    result_root.mkdir(parents=True, exist_ok=True)
    (result_root / "native" / "conformers").mkdir(parents=True, exist_ok=True)
    (result_root / "derived").mkdir(parents=True, exist_ok=True)

    coords = plan_doc["coordinates"]
    cids = [candidate_id(c) for c in coords]
    snapshot = _make_complex_snapshot(target_id=request_doc["targets"][0]["target_id"], candidate_ids=cids)
    snapshot_sha = canonical_sha256(snapshot)
    (result_root / "cm_complex_snapshots_v1.json").write_bytes(canonical_json_bytes([snapshot]))

    exec_snapshot_doc = {
        "schema_name": "cm_bioemu2_execution_snapshot",
        "schema_version": 1,
        "status": "verified_before_execution",
        "model_id": BIOEMU2_MODEL_ID,
        "checkpoint": {
            "source_path": "bioemu2-preview/checkpoint.ckpt",
            "snapshot_path": "bioemu2-preview/checkpoint.ckpt",
            "expected_sha256": "3" * 64,
            "observed_source": {"device": 1, "inode": 1001, "mode": 0o444, "size": 2047661181, "mtime_ns": 1, "sha256": "3" * 64, "bytes": 2047661181},
            "verified_snapshot": {"sha256": "3" * 64, "bytes": 2047661181, "mode": 0o444, "logical_reference_only": True},
        },
        "config": {
            "source_path": "bioemu2-preview/config.yaml",
            "snapshot_path": "bioemu2-preview/config.yaml",
            "expected_sha256": "6" * 64,
            "observed_source": {"device": 1, "inode": 1002, "mode": 0o444, "size": 1672, "mtime_ns": 1, "sha256": "6" * 64, "bytes": 1672},
            "verified_snapshot": {"sha256": "6" * 64, "bytes": 1672, "mode": 0o444, "logical_reference_only": True},
        },
        "wrapper": {
            "source_path": "scripts/run_bioemu2_conformational_mapping.py",
            "snapshot_path": "bms-wrapper/run_bioemu2_conformational_mapping.py",
            "expected_sha256": "7" * 64,
            "observed_source": {"device": 1, "inode": 1003, "mode": 0o644, "size": 1234, "mtime_ns": 1, "sha256": "7" * 64, "bytes": 1234},
            "verified_snapshot": {"sha256": "7" * 64, "bytes": 1234, "mode": 0o644, "logical_reference_only": False},
        },
    }
    snap_rel = "native/cm_bioemu2_execution_snapshot_v1.json"
    snap_bytes = canonical_json_bytes(exec_snapshot_doc)
    (result_root / snap_rel).write_bytes(snap_bytes)
    snap_file_sha = hashlib.sha256(snap_bytes).hexdigest()

    attestation_unsigned = {
        "schema_name": "cm_bioemu2_runtime_attestation",
        "schema_version": 1,
        "status": "observed_and_verified",
        "model_id": BIOEMU2_MODEL_ID,
        "backend_version": BIOEMU2_UPSTREAM_TAG,
        "backend_commit": BIOEMU2_UPSTREAM_COMMIT,
        "container_digest": "sha256:" + "4" * 64,
        "checkpoint_sha256": "3" * 64,
        "config_sha256": "6" * 64,
        "execution_snapshot_sha256": snap_file_sha,
        "observed_at": "2026-12-01T18:00:00Z",
    }
    attestation_doc = {**attestation_unsigned, "attestation_sha256": canonical_sha256(attestation_unsigned)}
    att_rel = "native/cm_bioemu2_runtime_attestation_v1.json"
    att_bytes = canonical_json_bytes(attestation_doc)
    (result_root / att_rel).write_bytes(att_bytes)
    att_file_sha = hashlib.sha256(att_bytes).hexdigest()

    native_files: list[dict[str, Any]] = [
        {
            "relative_path": snap_rel,
            "sha256": snap_file_sha,
            "bytes": len(snap_bytes),
            "media_type": "application/json",
            "semantic_role": "execution_snapshot_receipt",
            "candidate_id": None,
            "backend_coordinates": None,
            "provenance_sha256": snap_file_sha,
            "related_paths": [],
        },
        {
            "relative_path": att_rel,
            "sha256": att_file_sha,
            "bytes": len(att_bytes),
            "media_type": "application/json",
            "semantic_role": "runtime_attestation",
            "candidate_id": None,
            "backend_coordinates": None,
            "provenance_sha256": att_file_sha,
            "related_paths": [snap_rel],
        },
    ]

    candidates: list[dict[str, Any]] = []
    for idx, (coord, cid) in enumerate(zip(coords, cids, strict=True)):
        cif_rel = f"native/conformers/{cid}.cif"
        cif_bytes = _minimal_mmcif_bytes(f"prop_{idx}")
        (result_root / cif_rel).write_bytes(cif_bytes)
        cif_sha = hashlib.sha256(cif_bytes).hexdigest()
        native_files.append({
            "relative_path": cif_rel,
            "sha256": cif_sha,
            "bytes": len(cif_bytes),
            "media_type": "chemical/x-mmcif",
            "semantic_role": "authoritative_cif",
            "candidate_id": cid,
            "backend_coordinates": coord,
            "provenance_sha256": cif_sha,
            "related_paths": [],
        })
        candidates.append({
            "candidate_id": cid,
            "backend_coordinates": coord,
            "authoritative_structure_path": cif_rel,
            "authoritative_structure_sha256": cif_sha,
            "sidecar_paths": [],
            "physicality": {"status": "passed", "reason": None, "mode": "high_quality", "checked": True},
        })

    if rollout_rmsd_rollouts is not None:
        rmsd_path = _write_rollout_rmsd_json(
            result_root,
            lag_time_ns=float(request_doc["bioemu2"]["propagation"]["lag_time_ns"]),
            rollouts=rollout_rmsd_rollouts,
        )
        rmsd_bytes = rmsd_path.read_bytes()
        rmsd_sha = hashlib.sha256(rmsd_bytes).hexdigest()
        native_files.append({
            "relative_path": f"native/{BIOEMU2_ROLLOUT_RMSD_FILENAME}",
            "sha256": rmsd_sha,
            "bytes": len(rmsd_bytes),
            "media_type": "application/json",
            "semantic_role": "optional_analytics",
            "candidate_id": None,
            "backend_coordinates": None,
            "provenance_sha256": rmsd_sha,
            "related_paths": [],
        })

    native_doc = {
        "schema_name": "cm_native_artifacts",
        "schema_version": 1,
        "request_id": request_doc["request_id"],
        "backend": BIOEMU2_BACKEND,
        "settings_sha256": canonical_sha256(request_doc["bioemu2"]),
        "files": native_files,
    }
    (result_root / "cm_native_artifacts_v1.json").write_bytes(canonical_json_bytes(native_doc))

    req_prop = request_doc["bioemu2"]["propagation"]
    prop_summary = {
        "propagation_mode": req_prop["propagation_mode"],
        "lag_time_ns": req_prop["lag_time_ns"],
        "rollout_steps": req_prop["rollout_steps"],
        "x0_sources": [
            {
                "x0_index": item["x0_index"],
                "source_id": item["source_id"],
                "content_sha256": item["content_sha256"],
                "x0_candidate_id": item["x0_candidate_id"],
                "x0_source_request_id": item["x0_source_request_id"],
                "label": item["label"],
            }
            for item in req_prop["x0_sources"]
        ],
    }
    ensemble_doc = {
        "schema_name": "cm_ensemble",
        "schema_version": 1,
        "request_id": request_doc["request_id"],
        "request_sha256": request_doc["request_sha256"],
        "source_snapshot_sha256": snapshot_sha,
        "backend": BIOEMU2_BACKEND,
        "sampling_kind": "propagation",
        "propagation": prop_summary,
        "runtime_identity": f"installed-{BIOEMU2_MODEL_ID}",
        "container_digest": "sha256:" + "4" * 64,
        "checkpoint_sha256": "3" * 64,
        "runtime_attestation_sha256": att_file_sha,
        "feature_policy_sha256": feature_policy_sha256(request_doc["feature_policy"]),
        "expected_cardinality": len(coords),
        "expected_coordinates": coords,
        "candidates": candidates,
        "native_manifest_path": "cm_native_artifacts_v1.json",
        "native_manifest_sha256": canonical_sha256(native_doc),
        "warnings": [],
        "omissions": [],
        "terminal_status": "complete",
        "started_at": "2026-12-01T18:00:00Z",
        "completed_at": "2026-12-01T18:01:00Z",
        "command": ["python", "scripts/run_bioemu2_conformational_mapping.py"],
        "resume_key": "0" * 64,
        "resumable": False,
        "resume_descriptor": None,
    }
    (result_root / "cm_ensemble_v1.json").write_bytes(canonical_json_bytes(ensemble_doc))

    frustra_summary = build_cm_frustratometer_summary(
        requiredness="disabled",
        all_candidate_ids=cids,
        selected_candidate_ids=[],
        scored_candidate_ids=[],
        selection=None,
    )
    summary_rel = "derived/cm_frustratometer_summary_v1.json"
    summary_bytes = canonical_json_bytes(frustra_summary)
    (result_root / summary_rel).write_bytes(summary_bytes)
    derived_unsigned = {
        "schema_name": "cm_derived_index",
        "schema_version": 1,
        "request_id": request_doc["request_id"],
        "source_ensemble_sha256": canonical_sha256(ensemble_doc),
        "records": [
            {
                "relative_path": summary_rel,
                "sha256": hashlib.sha256(summary_bytes).hexdigest(),
                "bytes": len(summary_bytes),
                "semantic_role": "frustratometer_summary",
                "candidate_id": None,
            }
        ],
        "analysis": None,
        "lineage": {"request_id": request_doc["request_id"], "backend": BIOEMU2_BACKEND},
        "support": None,
        "missingness": None,
        "resampling": None,
        "structure_maps": [],
        "landscapes": [],
        "frustratometer_summary": frustra_summary,
    }
    derived_doc = {**derived_unsigned, "index_sha256": canonical_sha256(derived_unsigned)}
    (result_root / "cm_derived_index_v1.json").write_bytes(canonical_json_bytes(derived_doc))
    return ensemble_doc, native_doc, frustra_summary


def test_bioemu2_propagation_schemas_and_coordinates_positive_and_negative(tmp_path: Path) -> None:
    # 1. Wave 1 equilibrium remains 100% valid with unchanged 4-field candidate_id.
    eq_coord = {"backend": BIOEMU2_BACKEND, "target_id": "target-be2", "ordered_seed": 42, "sample_index": 0}
    eq_parsed = parse_backend_coordinates(eq_coord)
    assert isinstance(eq_parsed, BioEmu2Coordinates)
    assert set(eq_parsed.model_dump(mode="json").keys()) == {"backend", "target_id", "ordered_seed", "sample_index"}
    eq_cid = candidate_id(eq_coord)
    assert eq_cid == f"cm_be2_target-be2_{canonical_sha256(eq_coord)[:20]}"

    # 2. Endpoints propagation (2 x0 x 2 seeds x 2 samples = 8 candidates).
    ep_req_id = str(uuid.uuid4())
    ep_params = _propagation_request_params(
        propagation_mode="endpoints",
        lag_time_ns=25.0,
        rollout_steps=1,
        x0_sources=[_x0_source_entry(0), _x0_source_entry(1, x0_candidate_id=eq_cid)],
        ordered_seeds=[11, 22],
        samples_per_seed=2,
    )
    ep_mat = materialize_trusted_internal_request(ep_params, output_dir=tmp_path / "ep_req", request_id=ep_req_id)
    ep_req = json.loads(ep_mat.request_path.read_text(encoding="utf-8"))
    ep_plan = json.loads(ep_mat.coordinate_plan_path.read_text(encoding="utf-8"))
    validate_schema("cm_request_v1", ep_req)
    validate_schema("cm_coordinate_plan_v1", ep_plan)
    validate_materialized_coordinate_plan(ep_req, ep_plan)
    assert ep_plan["expected_cardinality"] == 8
    for coord in ep_plan["coordinates"]:
        parsed = parse_backend_coordinates(coord)
        assert isinstance(parsed, BioEmu2PropagationCoordinates)
        assert parsed.propagation_mode == "endpoints"
        assert parsed.step_index == 1
        assert parsed.time_ns == 25.0
        assert candidate_id(coord) == f"cm_be2_target-be2_{canonical_sha256(coord)[:20]}"
        assert candidate_id(coord) != eq_cid

    # ResumeDescriptor accepts propagation coordinates cleanly.
    descriptor = ResumeDescriptor(
        request_sha256=ep_req["request_sha256"],
        source_snapshot_sha256="1" * 64,
        complex_snapshot_sha256="2" * 64,
        backend=BIOEMU2_BACKEND,
        backend_version=BIOEMU2_UPSTREAM_TAG,
        backend_commit=BIOEMU2_UPSTREAM_COMMIT,
        runtime_identity=f"installed-{BIOEMU2_MODEL_ID}",
        container_digest="sha256:" + "3" * 64,
        model_id=BIOEMU2_MODEL_ID,
        checkpoint_sha256="4" * 64,
        feature_policy=ep_req["feature_policy"],
        feature_policy_sha256=feature_policy_sha256(ep_req["feature_policy"]),
        ordered_seeds=ep_req["ordered_seeds"],
        samples_per_seed=ep_req["samples_per_seed"],
        coordinate_plan=ep_plan["coordinates"],
        expected_candidate_cardinality=len(ep_plan["coordinates"]),
        expected_manifest_schema="cm_ensemble",
        expected_manifest_version=1,
        required_artifact_roles=["authoritative_cif"],
        expected_manifest_contract_sha256="5" * 64,
        settings_runtime_policy_sha256="6" * 64,
    )
    assert len(descriptor.resume_key) == 64

    # 3. Rollout propagation (1 x0 x 1 seed x 1 sample x (14+1) = 15 candidates).
    ro_req_id = str(uuid.uuid4())
    ro_params = _propagation_request_params(propagation_mode="rollout", lag_time_ns=10.0, rollout_steps=14)
    ro_mat = materialize_trusted_internal_request(ro_params, output_dir=tmp_path / "ro_req", request_id=ro_req_id)
    ro_req = json.loads(ro_mat.request_path.read_text(encoding="utf-8"))
    ro_plan = json.loads(ro_mat.coordinate_plan_path.read_text(encoding="utf-8"))
    validate_schema("cm_request_v1", ro_req)
    validate_schema("cm_coordinate_plan_v1", ro_plan)
    validate_materialized_coordinate_plan(ro_req, ro_plan)
    assert ro_plan["expected_cardinality"] == 15
    assert [c["step_index"] for c in ro_plan["coordinates"]] == list(range(15))
    assert [c["time_ns"] for c in ro_plan["coordinates"]] == [float(i * 10) for i in range(15)]

    # Build valid rollout ensemble and verify bundle validation.
    ens_doc, nat_doc, sum_doc = _build_propagation_result_tree(
        tmp_path / "ro_tree",
        request_doc=ro_req,
        plan_doc=ro_plan,
    )
    validate_schema("cm_ensemble_v1", ens_doc)
    validate_contract_bundle({
        "cm_request_v1": ro_req,
        "cm_ensemble_v1": ens_doc,
        "cm_native_artifacts_v1": nat_doc,
        "cm_frustratometer_summary_v1": sum_doc,
    })

    # 4. Negative schema & contract rejections.
    # 4a. mode='structure' + propagation
    bad_mode = copy.deepcopy(ro_req)
    bad_mode["bioemu2"]["mode"] = "structure"
    bad_mode["request_sha256"] = request_sha256(bad_mode)
    with pytest.raises(ContractValidationError):
        validate_schema("cm_request_v1", bad_mode)

    # 4b. missing x0_sources
    missing_x0 = copy.deepcopy(ro_req)
    missing_x0["bioemu2"]["propagation"]["x0_sources"] = []
    missing_x0["request_sha256"] = request_sha256(missing_x0)
    with pytest.raises(ContractValidationError):
        validate_schema("cm_request_v1", missing_x0)

    # 4c. host absolute path in staged_path
    host_path = copy.deepcopy(ro_req)
    host_path["bioemu2"]["propagation"]["x0_sources"][0]["staged_path"] = "/etc/passwd"
    host_path["request_sha256"] = request_sha256(host_path)
    with pytest.raises(ContractValidationError):
        validate_schema("cm_request_v1", host_path)

    # 4d. multi-target propagation rejected
    multi_target = copy.deepcopy(ro_req)
    multi_target["targets"].append({"target_id": "target-2", "target_order": 1})
    multi_target["request_sha256"] = request_sha256(multi_target)
    with pytest.raises(ContractValidationError):
        validate_schema("cm_request_v1", multi_target)

    # 4e. endpoints with rollout_steps != 1 rejected
    bad_ep_steps = copy.deepcopy(ep_req)
    bad_ep_steps["bioemu2"]["propagation"]["rollout_steps"] = 3
    bad_ep_steps["request_sha256"] = request_sha256(bad_ep_steps)
    with pytest.raises(ContractValidationError):
        validate_schema("cm_request_v1", bad_ep_steps)

    # 4f. equilibrium request with propagation block rejected
    eq_with_prop = copy.deepcopy(ro_req)
    eq_with_prop["bioemu2"].pop("sampling_kind")
    eq_with_prop["request_sha256"] = request_sha256(eq_with_prop)
    with pytest.raises(ContractValidationError):
        validate_schema("cm_request_v1", eq_with_prop)

    # 4g. ensemble propagation.x0_sources leaking staged_path rejected
    leaked_ens = copy.deepcopy(ens_doc)
    leaked_ens["propagation"]["x0_sources"][0]["staged_path"] = "registered/x0.cif"
    with pytest.raises(ContractValidationError):
        validate_schema("cm_ensemble_v1", leaked_ens)

    # 4h. equilibrium ensemble carrying propagation coordinates rejected
    eq_ens_bad = copy.deepcopy(ens_doc)
    eq_ens_bad.pop("sampling_kind")
    eq_ens_bad.pop("propagation")
    with pytest.raises(ContractValidationError):
        validate_schema("cm_ensemble_v1", eq_ens_bad)

    # 4i. coordinate plan mixing equilibrium and propagation coordinates rejected
    mixed_plan = copy.deepcopy(ro_plan)
    mixed_plan["coordinates"][0] = eq_coord
    mixed_plan.pop("coordinate_plan_sha256")
    mixed_plan["coordinate_plan_sha256"] = canonical_sha256(mixed_plan)
    with pytest.raises(ContractValidationError):
        validate_schema("cm_coordinate_plan_v1", mixed_plan)

    # 4j. template preserves required backend conditions and exposes registered_x0_artifact_ids
    tpl = yaml.safe_load((REPO_ROOT / "platform/api/config/templates/conformational_mapping.yaml").read_text(encoding="utf-8"))
    x0_param = next(p for p in tpl["user_params"] if p["name"] == "registered_x0_artifact_ids")
    assert x0_param["condition"] == {"param": "backend", "values": [BIOEMU2_BACKEND]}


@pytest.mark.asyncio
async def test_bioemu2_propagation_submit_promoted_x0_staging_and_portable_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(tmp_path / "bms_results"))
    monkeypatch.setenv("BMS_CM_AUTHORIZATION_ENABLED", "0")
    monkeypatch.setenv("BMS_CONTAINER_DIR", str(tmp_path / "no-frustra"))
    _setup_bioemu2_runtime(tmp_path, monkeypatch)

    # Negative SubmitRequest validation checks (HTTP 422 semantics).
    # 1. Client-supplied x0_sources (raw host path or arbitrary list) is rejected.
    with pytest.raises(ValidationError, match="server-owned"):
        cm_submission.SubmitRequest.model_validate({
            "name": "bad client x0",
            "backend": BIOEMU2_BACKEND,
            "ordered_seeds": [42],
            "samples_per_seed": 1,
            "registered_snapshot_id": "snap-1",
            "registered_x0_artifact_ids": ["src-x0"],
            "feature_policy": {"mode": "features_disabled_control_v1", "protein_msa_enabled": False},
            "runtime_policy": {"use_default_params": True},
            "analysis_policy": _analysis_policy(),
            "bioemu2": {
                "sampling_kind": "propagation",
                "propagation": {
                    "propagation_mode": "endpoints",
                    "lag_time_ns": 10.0,
                    "rollout_steps": 1,
                    "x0_sources": [_x0_source_entry(0)],
                },
            },
            "frustratometer_requiredness": "disabled",
        })

    # 2. Missing registered_x0_artifact_ids for propagation is rejected.
    with pytest.raises(ValidationError, match="registered_x0_artifact_ids is required"):
        cm_submission.SubmitRequest.model_validate({
            "name": "missing x0",
            "backend": BIOEMU2_BACKEND,
            "ordered_seeds": [42],
            "samples_per_seed": 1,
            "registered_snapshot_id": "snap-1",
            "feature_policy": {"mode": "features_disabled_control_v1", "protein_msa_enabled": False},
            "runtime_policy": {"use_default_params": True},
            "analysis_policy": _analysis_policy(),
            "bioemu2": {
                "sampling_kind": "propagation",
                "propagation": {"propagation_mode": "rollout", "lag_time_ns": 10.0, "rollout_steps": 5},
            },
            "frustratometer_requiredness": "disabled",
        })

    # 3. registered_x0_artifact_ids forbidden on equilibrium BioEmu2 and Protenix.
    with pytest.raises(ValidationError, match="only valid for BioEmu2 propagation"):
        cm_submission.SubmitRequest.model_validate({
            "name": "eq with x0",
            "backend": BIOEMU2_BACKEND,
            "ordered_seeds": [42],
            "samples_per_seed": 1,
            "registered_snapshot_id": "snap-1",
            "registered_x0_artifact_ids": ["src-x0"],
            "feature_policy": {"mode": "features_disabled_control_v1", "protein_msa_enabled": False},
            "runtime_policy": {"use_default_params": True},
            "analysis_policy": _analysis_policy(),
            "frustratometer_requiredness": "disabled",
        })

    with pytest.raises(ValidationError, match="only valid for BioEmu2 propagation"):
        cm_submission.SubmitRequest.model_validate({
            "name": "ptx with x0",
            "backend": "protenix_v2_ensemble",
            "ordered_seeds": [42],
            "samples_per_seed": 1,
            "registered_snapshot_id": "snap-1",
            "registered_x0_artifact_ids": ["src-x0"],
            "feature_policy": {
                "mode": "features_disabled_control_v1",
                "protein_msa_enabled": False,
                "templates_enabled": False,
                "rna_msa_enabled": False,
            },
            "runtime_policy": {"use_default_params": True},
            "analysis_policy": _analysis_policy(),
            "frustratometer_requiredness": "disabled",
        })

    # End-to-end promotion of a completed BioEmu2 equilibrium candidate artifact -> x0 propagation submit.
    storage_root = tmp_path / "bms_data" / "cm_sources"
    storage_root.mkdir(parents=True, exist_ok=True)
    snap_bytes = canonical_json_bytes([_make_complex_snapshot(target_id="t-prop")])
    (storage_root / "snap_prop.json").write_bytes(snap_bytes)
    snap_sha = hashlib.sha256(snap_bytes).hexdigest()

    # Also prepare a bad .pdb source to assert extension rejection.
    pdb_bytes = b"ATOM      1  N   GLY A  10       0.000   0.000   0.000  1.00 20.00           N" + NL.encode()
    (storage_root / "bad_x0.pdb").write_bytes(pdb_bytes)
    pdb_sha = hashlib.sha256(pdb_bytes).hexdigest()

    prior_req_id = str(uuid.uuid4())
    prior_root = tmp_path / "bms_results" / f"conformational_mapping_{prior_req_id}"
    prior_cif_path = prior_root / "native" / "conformers" / "eq_cand_0.cif"
    prior_cif_path.parent.mkdir(parents=True, exist_ok=True)
    x0_cif_bytes = _minimal_mmcif_bytes("prior_eq_x0")
    prior_cif_path.write_bytes(x0_cif_bytes)
    x0_cif_sha = hashlib.sha256(x0_cif_bytes).hexdigest()

    eq_coord = {"backend": BIOEMU2_BACKEND, "target_id": "t-prop", "ordered_seed": 7, "sample_index": 0}
    eq_cid = candidate_id(eq_coord)
    prior_mat = materialize_trusted_internal_request(
        {
            "backend": BIOEMU2_BACKEND,
            "targets": [{"target_id": "t-prop", "target_order": 0}],
            "ordered_seeds": [7],
            "samples_per_seed": 1,
            "feature_policy": {"mode": "features_disabled_control_v1", "protein_msa_enabled": False},
            "runtime_policy": {"use_default_params": True},
            "analysis_policy": _analysis_policy(),
            "bioemu2": default_cm_bioemu2_settings(),
            "frustratometer_requiredness": "disabled",
        },
        output_dir=prior_root,
        request_id=prior_req_id,
    )
    prior_req_doc = json.loads(prior_mat.request_path.read_text(encoding="utf-8"))
    prior_plan_doc = json.loads(prior_mat.coordinate_plan_path.read_text(encoding="utf-8"))

    db_path = tmp_path / "prop_submit.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            session.add(ConformationalMappingSource(
                source_id="cm_src_prop_snap_1",
                principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL,
                source_kind="complex_snapshot",
                storage_root=str(storage_root),
                relative_path="snap_prop.json",
                content_sha256=snap_sha,
                size_bytes=len(snap_bytes),
                metadata_json={"label": "prop-snap"},
                immutable=True,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            ))
            session.add(ConformationalMappingSource(
                source_id="cm_src_bad_pdb",
                principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL,
                source_kind="structure_upload",
                storage_root=str(storage_root),
                relative_path="bad_x0.pdb",
                content_sha256=pdb_sha,
                size_bytes=len(pdb_bytes),
                metadata_json={"name": "bad.pdb"},
                immutable=True,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            ))
            prior_job = Job(
                id=prior_req_id,
                name="Prior BioEmu2 Equilibrium",
                model_id="conformational_mapping",
                mode="map",
                status="completed",
                params=prior_mat.launch_params,
                output_dir=str(prior_root),
                stage_family="conformational_mapping",
                stage_mode=BIOEMU2_BACKEND,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
            prior_cm_req = await cm_persistence.register_prepared_request(
                session,
                job=prior_job,
                principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL,
                request=prior_req_doc,
                coordinate_plan=prior_plan_doc,
                resume_key="0" * 64,
                capability_sha256="a" * 64,
            )
            prior_cm_req.status = "completed"
            prior_artifact_id = f"cm_art_{x0_cif_sha[:24]}"
            session.add(ConformationalMappingArtifact(
                artifact_id=prior_artifact_id,
                request_id=prior_req_id,
                candidate_id=eq_cid,
                role="authoritative_cif",
                relative_path="native/conformers/eq_cand_0.cif",
                storage_path=str(prior_cif_path),
                content_sha256=x0_cif_sha,
                size_bytes=len(x0_cif_bytes),
                media_type="chemical/x-mmcif",
                metadata_json={"backend_coordinates": eq_coord},
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            ))
            await session.commit()

            fake_req = SimpleNamespace(cookies={}, headers={}, url=SimpleNamespace(scheme="http"), state=SimpleNamespace())
            fake_resp = SimpleNamespace(set_cookie=lambda **kwargs: None)

            promoted = await cm_router.register_reusable_run_artifact(
                prior_req_id, prior_artifact_id, fake_req, session
            )
            promoted_sid = promoted["source_id"]
            assert promoted["source_kind"] == "structure_artifact"
            assert promoted["authority_receipt"]["authority_kind"] == "completed_run_artifact"

            # PDB x0 source is rejected with HTTP 422.
            bad_pdb_body = cm_submission.SubmitRequest.model_validate({
                "name": "Reject PDB x0",
                "backend": BIOEMU2_BACKEND,
                "ordered_seeds": [42],
                "samples_per_seed": 1,
                "registered_snapshot_id": "cm_src_prop_snap_1",
                "registered_x0_artifact_ids": ["cm_src_bad_pdb"],
                "feature_policy": {"mode": "features_disabled_control_v1", "protein_msa_enabled": False},
                "runtime_policy": {"use_default_params": True},
                "analysis_policy": _analysis_policy(),
                "bioemu2": {
                    "sampling_kind": "propagation",
                    "propagation": {"propagation_mode": "endpoints", "lag_time_ns": 10.0, "rollout_steps": 1},
                },
                "frustratometer_requiredness": "disabled",
            })
            with pytest.raises(HTTPException) as pdb_exc:
                await cm_router.submit_request(bad_pdb_body, fake_req, fake_resp, session)
            assert pdb_exc.value.status_code == 422

            # Valid propagation rollout submission using promoted equilibrium candidate as x0.
            prop_body = cm_submission.SubmitRequest.model_validate({
                "name": "BioEmu2 Rollout From Equilibrium",
                "backend": BIOEMU2_BACKEND,
                "ordered_seeds": [42],
                "samples_per_seed": 1,
                "registered_snapshot_id": "cm_src_prop_snap_1",
                "registered_x0_artifact_ids": [promoted_sid],
                "feature_policy": {"mode": "features_disabled_control_v1", "protein_msa_enabled": False},
                "runtime_policy": {"use_default_params": True},
                "analysis_policy": _analysis_policy(),
                "bioemu2": {
                    "sampling_kind": "propagation",
                    "propagation": {"propagation_mode": "rollout", "lag_time_ns": 10.0, "rollout_steps": 14, "x0_sources": []},
                },
                "frustratometer_requiredness": "disabled",
            })
            # Provisioning normalization also binds the x0 source.
            prov = await cm_submission.normalize_cm_provision_request(prop_body, fake_req, session)
            assert any(b["source_ref"]["id"] == promoted_sid for b in prov.input_bindings)

            submitted = await cm_router.submit_request(prop_body, fake_req, fake_resp, session)
            assert submitted["backend"] == BIOEMU2_BACKEND
            assert submitted["status"] == "queued"
            assert submitted["expected_cardinality"] == 15

            new_req_id = submitted["request_id"]
            new_root = tmp_path / "bms_results" / f"conformational_mapping_{new_req_id}"
            staged_x0_rel = f"registered/{promoted_sid}.cif"
            staged_x0_path = new_root / staged_x0_rel
            assert staged_x0_path.is_file()
            assert hashlib.sha256(staged_x0_path.read_bytes()).hexdigest() == x0_cif_sha

            req_doc = json.loads((new_root / "cm_request_v1.json").read_text(encoding="utf-8"))
            validate_schema("cm_request_v1", req_doc)
            x0_bound = req_doc["bioemu2"]["propagation"]["x0_sources"]
            assert len(x0_bound) == 1
            assert x0_bound[0] == {
                "x0_index": 0,
                "source_id": promoted_sid,
                "staged_path": staged_x0_rel,
                "content_sha256": x0_cif_sha,
                "x0_candidate_id": eq_cid,
                "x0_source_request_id": prior_req_id,
                "label": f"Prior BioEmu2 Equilibrium: {eq_cid}",
            }

            # Verify retry authority seals staged x0 CIF.
            job_row = await session.get(Job, new_req_id)
            assert job_row is not None
            retry_files = job_row.provenance["cm_retry_authority_v1"]["files"]
            assert staged_x0_rel in retry_files
            assert retry_files[staged_x0_rel]["sha256"] == x0_cif_sha

            # Verify portable_inputs remote bundle discovery includes staged x0 CIF as role='reference'.
            discovered = portable_inputs.discover_native_input_references(
                "conformational_mapping",
                "map",
                job_row.params,
                [],
                output_dir=tmp_path / "remote_out",
                allowed_roots=(tmp_path / "bms_results",),
            )
            x0_refs = [
                item for item in discovered
                if item.get("selector") == ["bioemu2", "propagation", "x0_sources", 0, "staged_path"]
            ]
            assert len(x0_refs) == 1
            assert x0_refs[0]["role"] == "reference"
            assert x0_refs[0]["sha256"] == x0_cif_sha
            assert Path(x0_refs[0]["source_path"]).resolve() == staged_x0_path.resolve()

            # Fail closed if staged x0 CIF disappears before remote bundling.
            staged_x0_path.unlink()
            with pytest.raises((FileNotFoundError, ValueError)):
                portable_inputs.discover_native_input_references(
                    "conformational_mapping",
                    "map",
                    job_row.params,
                    [],
                    output_dir=tmp_path / "remote_out",
                    allowed_roots=(tmp_path / "bms_results",),
                )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_bioemu2_propagation_persistence_results_readback_and_sentinel_convergence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(tmp_path / "bms_results"))
    monkeypatch.setenv("BMS_CM_AUTHORIZATION_ENABLED", "0")

    req_id = str(uuid.uuid4())
    req_root = tmp_path / "req_root"
    mat = materialize_trusted_internal_request(
        _propagation_request_params(propagation_mode="rollout", lag_time_ns=10.0, rollout_steps=14),
        output_dir=req_root,
        request_id=req_id,
    )
    req_doc = json.loads(mat.request_path.read_text(encoding="utf-8"))
    plan_doc = json.loads(mat.coordinate_plan_path.read_text(encoding="utf-8"))
    cids = [candidate_id(c) for c in plan_doc["coordinates"]]
    rmsd_15 = [0.0, 1.1, 1.4, 1.3, 1.5, 1.45, 1.52, 1.48, 1.51, 1.49, 1.50, 1.53, 1.47, 1.50, 1.51]
    times_15 = [float(i * 10) for i in range(15)]

    output_dir = tmp_path / "job_out"
    canonical_root = output_dir / "final" / "conformational_mapping" / "canonical_bioemu2" / "canonical_result"
    _build_propagation_result_tree(
        canonical_root,
        request_doc=req_doc,
        plan_doc=plan_doc,
        rollout_rmsd_rollouts=[
            {
                "rollout_id": "x0_s42_r0",
                "target_id": "target-be2",
                "x0_index": 0,
                "x0_source_sha256": req_doc["bioemu2"]["propagation"]["x0_sources"][0]["content_sha256"],
                "x0_candidate_id": req_doc["bioemu2"]["propagation"]["x0_sources"][0]["x0_candidate_id"],
                "ordered_seed": 42,
                "sample_index": 0,
                "candidate_ids": cids,
                "step_indices": list(range(15)),
                "time_ns": times_15,
                "rmsd_to_x0_angstrom": rmsd_15,
            }
        ],
    )

    # Sentinel Toolkit outputs intentionally distinct from any local reduction.
    toolkit_calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-be2", "name": "BioModStack analyses"}]})
        body = json.loads(request.content.decode("utf-8"))
        toolkit_calls.append(body)
        return httpx.Response(
            200,
            json={
                "run_id": "run-be2-conv-sentinel",
                "workspace_id": "ws-be2",
                "tool_id": "timeseries.convergence_diagnostics",
                "status": "completed",
                "result": {
                    "n": 15,
                    "mean": 9.99,
                    "std": 0.42,
                    "naive_sem": 0.11,
                    "block_sem": 0.9123,
                    "tau_int": 7.77,
                    "statistical_inefficiency": 16.54,
                    "effective_sample_size": 3.33,
                    "acf_lags": [1.0, 0.5, 0.25],
                    "block_curve": [{"block_size": 1, "n_blocks": 15, "block_sem": 0.11, "sem_error": 0.02}],
                    "geweke_z": 0.12,
                    "geweke_p_value": 0.90,
                    "changepoint_index": 3,
                    "changepoint_time": 30.0,
                    "pre_mean": 0.8,
                    "post_mean": 1.5,
                    "equilibrated_after_index": 0,
                    "drift_slope": 0.001,
                    "drift_intercept": 1.4,
                    "drift_r_squared": 0.05,
                    "drift_p_value": 0.72,
                    "converged": True,
                    "alpha": 0.05,
                    "method_version": "1.0.0",
                },
            },
        )

    monkeypatch.setattr(bioemu2_convergence, "get_stats_toolkit_client", lambda: _mock_toolkit_client(handler))

    db_path = tmp_path / "prop_e2e.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            job = Job(
                id=req_id,
                name="BioEmu2 rollout e2e",
                model_id="conformational_mapping",
                mode="map",
                status="running",
                params=mat.launch_params,
                output_dir=str(output_dir),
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
                capability_sha256="b" * 64,
            )
            await session.commit()

            count = await ingest_job_results(req_id, output_dir, session)
            await session.commit()
            assert count == 15

            assert len(toolkit_calls) == 1
            assert toolkit_calls[0]["tool_id"] == "timeseries.convergence_diagnostics"
            assert toolkit_calls[0]["inputs"] == {"values": rmsd_15, "times": times_15}

            run_row = (
                await session.execute(
                    select(AnalysisRun).where(
                        AnalysisRun.subject_kind == "job",
                        AnalysisRun.subject_id == req_id,
                        AnalysisRun.analysis_type == "bioemu2_rollout_convergence",
                    )
                )
            ).scalar_one()
            assert run_row.status == "completed"
            assert run_row.params_json["tool_id"] == "timeseries.convergence_diagnostics"
            assert run_row.summary_json["stats_run"]["run_id"] == "run-be2-conv-sentinel"

            fake_http_req = SimpleNamespace(cookies={}, headers={}, state=SimpleNamespace())
            results = await cm_router.request_results(req_id, fake_http_req, session)
            assert results["result_contract_id"] == "conformational_mapping_bioemu2_v1"
            by_type = {(r["type"], r["key"]): r["payload"] for r in results["records"]}

            ens = by_type[("ensemble", "primary")]
            assert ens["sampling_kind"] == "propagation"
            assert ens["propagation"]["propagation_mode"] == "rollout"
            assert ens["propagation"]["lag_time_ns"] == 10.0
            assert ens["propagation"]["rollout_steps"] == 14
            assert "staged_path" not in ens["propagation"]["x0_sources"][0]
            assert len(ens["candidates"]) == 15

            conv = by_type[("bioemu2_convergence", "cm_bioemu2_convergence_v1")]
            assert conv["schema_name"] == "cm_bioemu2_convergence"
            assert conv["schema_version"] == 1
            assert conv["status"] == "available"
            assert conv["reason"] is None
            assert conv["minimum_frames"] == BIOEMU2_CONVERGENCE_MIN_FRAMES == 12
            assert conv["lag_time_ns"] == 10.0
            assert conv["stats_backend"] == "stats_toolkit"
            assert conv["stats_tool_id"] == "timeseries.convergence_diagnostics"
            assert conv["stats_run"]["run_id"] == "run-be2-conv-sentinel"
            assert conv["analysis_run_id"] == run_row.id
            assert conv["errors"] == []
            assert len(conv["rollouts"]) == 1
            ro = conv["rollouts"][0]
            assert ro["rollout_id"] == "x0_s42_r0"
            assert ro["n_frames"] == 15
            assert ro["status"] == "available"
            assert ro["autocorrelation_time"] == pytest.approx(7.77)
            assert ro["effective_sample_size"] == pytest.approx(3.33)
            assert ro["block_sem"] == pytest.approx(0.9123)
            assert ro["converged"] is True
            assert ro["stats_run"]["run_id"] == "run-be2-conv-sentinel"
            assert ro["diagnostics"]["geweke_z"] == pytest.approx(0.12)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_bioemu2_convergence_insufficient_frames_never_pads_or_pools(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(tmp_path / "bms_results"))

    # Two 8-frame rollouts (sum=16 >= 12): MUST NOT pool and MUST NOT pad!
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append({"path": request.url.path})
        raise AssertionError("Stats Toolkit must never be called when every rollout has < 12 frames")

    monkeypatch.setattr(bioemu2_convergence, "get_stats_toolkit_client", lambda: _mock_toolkit_client(handler))

    req_id = str(uuid.uuid4())
    mat = materialize_trusted_internal_request(
        _propagation_request_params(propagation_mode="rollout", lag_time_ns=5.0, rollout_steps=7, samples_per_seed=2),
        output_dir=tmp_path / "req_short",
        request_id=req_id,
    )
    req_doc = json.loads(mat.request_path.read_text(encoding="utf-8"))
    plan_doc = json.loads(mat.coordinate_plan_path.read_text(encoding="utf-8"))
    cids = [candidate_id(c) for c in plan_doc["coordinates"]]
    x0_src = req_doc["bioemu2"]["propagation"]["x0_sources"][0]

    short_root = tmp_path / "two_short"
    _build_propagation_result_tree(
        short_root,
        request_doc=req_doc,
        plan_doc=plan_doc,
        rollout_rmsd_rollouts=[
            {
                "rollout_id": "x0_s42_r0",
                "target_id": "target-be2",
                "x0_index": 0,
                "x0_source_sha256": x0_src["content_sha256"],
                "x0_candidate_id": x0_src["x0_candidate_id"],
                "ordered_seed": 42,
                "sample_index": 0,
                "candidate_ids": cids[:8],
                "step_indices": list(range(8)),
                "time_ns": [float(i * 5) for i in range(8)],
                "rmsd_to_x0_angstrom": [0.0, 0.5, 0.8, 0.9, 1.0, 0.95, 1.05, 1.0],
            },
            {
                "rollout_id": "x0_s42_r1",
                "target_id": "target-be2",
                "x0_index": 0,
                "x0_source_sha256": x0_src["content_sha256"],
                "x0_candidate_id": x0_src["x0_candidate_id"],
                "ordered_seed": 42,
                "sample_index": 1,
                "candidate_ids": cids[8:16],
                "step_indices": list(range(8)),
                "time_ns": [float(i * 5) for i in range(8)],
                "rmsd_to_x0_angstrom": [0.0, 0.6, 0.7, 0.85, 0.95, 1.0, 0.9, 1.02],
            },
        ],
    )

    db_path = tmp_path / "short.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            job = Job(
                id=req_id, name="Short rollout", model_id="conformational_mapping", mode="map",
                status="running", params=mat.launch_params, output_dir=str(short_root),
                stage_family="conformational_mapping", stage_mode=BIOEMU2_BACKEND,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
            await cm_persistence.register_prepared_request(
                session, job=job, principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL,
                request=req_doc, coordinate_plan=plan_doc, resume_key="0" * 64, capability_sha256="c" * 64,
            )
            payload = await bioemu2_convergence.ingest_bioemu2_convergence_for_job(
                session, job, request_id=req_id, result_root=short_root,
            )
            await session.commit()
            assert calls == []
            assert payload is not None
            assert payload["status"] == "unavailable"
            assert payload["reason"] == "insufficient_frames"
            assert payload["minimum_frames"] == 12
            assert payload["stats_run"] is None
            assert payload["stats_runs"] == []
            assert payload["analysis_run_id"] is None
            assert len(payload["rollouts"]) == 2
            for ro in payload["rollouts"]:
                assert ro["n_frames"] == 8
                assert ro["status"] == "insufficient_frames"
                assert ro["reason"] == "insufficient_frames"
                assert ro["stats_run"] is None
                assert ro["block_sem"] is None

            # No AnalysisRun created for insufficient_frames.
            runs = (await session.execute(select(AnalysisRun))).scalars().all()
            assert runs == []

            # Persisted CM record captures insufficient_frames cleanly.
            cm_rec = (
                await session.execute(
                    select(ConformationalMappingRecord).where(
                        ConformationalMappingRecord.request_id == req_id,
                        ConformationalMappingRecord.record_type == "bioemu2_convergence",
                    )
                )
            ).scalar_one()
            stored = cm_persistence.resolve_json_value(cm_rec.payload_json)
            assert stored["status"] == "unavailable"
            assert stored["reason"] == "insufficient_frames"
    finally:
        await engine.dispose()

    # Mixed rollouts (one 11-frame + one 15-frame): only the 15-frame rollout hits Toolkit.
    mixed_calls: list[dict[str, Any]] = []

    def mixed_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-be2", "name": "BioModStack analyses"}]})
        body = json.loads(request.content.decode("utf-8"))
        mixed_calls.append(body)
        return httpx.Response(200, json={
            "run_id": "run-mixed-15",
            "workspace_id": "ws-be2",
            "tool_id": "timeseries.convergence_diagnostics",
            "status": "completed",
            "result": {"n": 15, "tau_int": 1.2, "effective_sample_size": 9.1, "block_sem": 0.08, "converged": True, "method_version": "1.0.0"},
        })

    monkeypatch.setattr(bioemu2_convergence, "get_stats_toolkit_client", lambda: _mock_toolkit_client(mixed_handler))
    mixed_res = bioemu2_convergence.compute_bioemu2_convergence_via_toolkit(
        [
            {
                "rollout_id": "short_11", "target_id": "t", "x0_index": 0, "x0_source_sha256": "1" * 64,
                "x0_candidate_id": None, "ordered_seed": 1, "sample_index": 0,
                "time_ns": [float(i) for i in range(11)], "rmsd_to_x0_angstrom": [0.1 * i for i in range(11)],
            },
            {
                "rollout_id": "ok_15", "target_id": "t", "x0_index": 0, "x0_source_sha256": "1" * 64,
                "x0_candidate_id": None, "ordered_seed": 1, "sample_index": 1,
                "time_ns": [float(i) for i in range(15)], "rmsd_to_x0_angstrom": [1.0 + 0.02 * (i % 3) for i in range(15)],
            },
        ],
        lag_time_ns=1.0,
    )
    assert len(mixed_calls) == 1
    assert len(mixed_calls[0]["inputs"]["values"]) == 15
    assert mixed_res["status"] == "available"
    assert mixed_res["rollouts"][0]["status"] == "insufficient_frames"
    assert mixed_res["rollouts"][0]["n_frames"] == 11
    assert mixed_res["rollouts"][1]["status"] == "available"
    assert mixed_res["rollouts"][1]["stats_run"]["run_id"] == "run-mixed-15"


@pytest.mark.asyncio
async def test_bioemu2_convergence_unavailable_zero_fallback_partial_errors_and_upgrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(tmp_path / "bms_results"))

    req_id = str(uuid.uuid4())
    mat = materialize_trusted_internal_request(
        _propagation_request_params(propagation_mode="rollout", lag_time_ns=10.0, rollout_steps=14),
        output_dir=tmp_path / "req_off",
        request_id=req_id,
    )
    req_doc = json.loads(mat.request_path.read_text(encoding="utf-8"))
    plan_doc = json.loads(mat.coordinate_plan_path.read_text(encoding="utf-8"))
    cids = [candidate_id(c) for c in plan_doc["coordinates"]]
    x0_src = req_doc["bioemu2"]["propagation"]["x0_sources"][0]
    result_root = tmp_path / "canonical_off"
    _build_propagation_result_tree(
        result_root,
        request_doc=req_doc,
        plan_doc=plan_doc,
        rollout_rmsd_rollouts=[
            {
                "rollout_id": "x0_s42_r0",
                "target_id": "target-be2",
                "x0_index": 0,
                "x0_source_sha256": x0_src["content_sha256"],
                "x0_candidate_id": x0_src["x0_candidate_id"],
                "ordered_seed": 42,
                "sample_index": 0,
                "candidate_ids": cids,
                "step_indices": list(range(15)),
                "time_ns": [float(i * 10) for i in range(15)],
                "rmsd_to_x0_angstrom": [0.0, 1.0, 1.2, 1.1, 1.3, 1.25, 1.2, 1.28, 1.22, 1.24, 1.26, 1.21, 1.23, 1.25, 1.24],
            }
        ],
    )

    # 1. Toolkit disabled/unreachable -> zero local fallback!
    monkeypatch.setattr(bioemu2_convergence, "get_stats_toolkit_client", lambda: StatsToolkitClient(base_url="off"))

    db_path = tmp_path / "conv_off.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            job = Job(
                id=req_id, name="Conv offline", model_id="conformational_mapping", mode="map",
                status="running", params=mat.launch_params, output_dir=str(tmp_path),
                stage_family="conformational_mapping", stage_mode=BIOEMU2_BACKEND,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
            await cm_persistence.register_prepared_request(
                session, job=job, principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL,
                request=req_doc, coordinate_plan=plan_doc, resume_key="0" * 64, capability_sha256="d" * 64,
            )
            off_payload = await bioemu2_convergence.ingest_bioemu2_convergence_for_job(
                session, job, request_id=req_id, result_root=result_root,
            )
            await session.commit()
            assert off_payload is not None
            assert off_payload["status"] == "unavailable"
            assert off_payload["reason"] == STATS_TOOLKIT_UNAVAILABLE_REASON
            assert off_payload["stats_run"] is None
            assert off_payload["stats_runs"] == []
            assert off_payload["rollouts"] == []

            fail_run = (
                await session.execute(
                    select(AnalysisRun).where(
                        AnalysisRun.subject_id == req_id,
                        AnalysisRun.analysis_type == "bioemu2_rollout_convergence",
                    )
                )
            ).scalar_one()
            assert fail_run.status == "failed"
            assert fail_run.error_message == STATS_TOOLKIT_UNAVAILABLE_REASON

            # 2. Upgrade cleanly once Stats Toolkit is back online.
            def online_handler(request: httpx.Request) -> httpx.Response:
                if request.url.path == "/api/v1/workspaces":
                    return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-be2", "name": "BioModStack analyses"}]})
                return httpx.Response(200, json={
                    "run_id": "run-be2-conv-upgraded",
                    "workspace_id": "ws-be2",
                    "tool_id": "timeseries.convergence_diagnostics",
                    "status": "completed",
                    "result": {
                        "n": 15, "tau_int": 2.1, "effective_sample_size": 6.4, "block_sem": 0.05,
                        "converged": True, "method_version": "1.0.0",
                    },
                })

            monkeypatch.setattr(bioemu2_convergence, "get_stats_toolkit_client", lambda: _mock_toolkit_client(online_handler))
            upgraded = await bioemu2_convergence.ingest_bioemu2_convergence_for_job(
                session, job, request_id=req_id, result_root=result_root,
            )
            await session.commit()
            assert upgraded is not None
            assert upgraded["status"] == "available"
            assert upgraded["stats_run"]["run_id"] == "run-be2-conv-upgraded"
            assert upgraded["rollouts"][0]["block_sem"] == pytest.approx(0.05)

            # 3. Absent rollout_rmsd JSON (equilibrium / endpoints) returns None without side effects.
            empty_root = tmp_path / "no_rollout_rmsd"
            empty_root.mkdir()
            assert await bioemu2_convergence.ingest_bioemu2_convergence_for_job(
                session, job, request_id=req_id, result_root=empty_root,
            ) is None
    finally:
        await engine.dispose()

    # 4. Partial per-rollout validation error keeps successful rollout available and records error.
    call_idx = 0

    def partial_handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_idx
        if request.url.path == "/api/v1/workspaces":
            return httpx.Response(200, json={"workspaces": [{"workspace_id": "ws-be2", "name": "BioModStack analyses"}]})
        call_idx += 1
        if call_idx == 2:
            return httpx.Response(422, json={"detail": "synthetic rollout 2 rejected"})
        return httpx.Response(200, json={
            "run_id": "run-partial-ok",
            "workspace_id": "ws-be2",
            "tool_id": "timeseries.convergence_diagnostics",
            "status": "completed",
            "result": {"n": 15, "tau_int": 0.9, "effective_sample_size": 10.2, "block_sem": 0.04, "converged": True, "method_version": "1.0.0"},
        })

    monkeypatch.setattr(bioemu2_convergence, "get_stats_toolkit_client", lambda: _mock_toolkit_client(partial_handler))
    partial = bioemu2_convergence.compute_bioemu2_convergence_via_toolkit(
        [
            {
                "rollout_id": "r_ok", "target_id": "t", "x0_index": 0, "x0_source_sha256": "1" * 64,
                "x0_candidate_id": None, "ordered_seed": 1, "sample_index": 0,
                "time_ns": [float(i) for i in range(15)], "rmsd_to_x0_angstrom": [1.0 + 0.05 * (i % 4) for i in range(15)],
            },
            {
                "rollout_id": "r_err", "target_id": "t", "x0_index": 0, "x0_source_sha256": "1" * 64,
                "x0_candidate_id": None, "ordered_seed": 1, "sample_index": 1,
                "time_ns": [float(i) for i in range(15)], "rmsd_to_x0_angstrom": [1.0 + 0.05 * (i % 4) for i in range(15)],
            },
        ],
        lag_time_ns=1.0,
    )
    assert partial["status"] == "failed"
    assert partial["reason"] == "convergence_computation_failed"
    assert partial["stats_run"] is None
    assert len(partial["stats_runs"]) == 1
    assert partial["rollouts"][0]["status"] == "available"
    assert partial["rollouts"][1]["status"] == "failed"
    assert len(partial["errors"]) == 1
    assert partial["errors"][0]["rollout_id"] == "r_err"


@pytest.mark.asyncio
async def test_live_bioemu2_convergence_stats_toolkit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live_url = _require_live_stats_toolkit()
    monkeypatch.setenv("BMS_STATS_TOOLKIT_URL", live_url)
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "bms_data"))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(tmp_path / "bms_results"))
    monkeypatch.setenv("BMS_CM_AUTHORIZATION_ENABLED", "0")
    clear_workspace_cache()

    req_id = str(uuid.uuid4())
    mat = materialize_trusted_internal_request(
        _propagation_request_params(propagation_mode="rollout", lag_time_ns=10.0, rollout_steps=14),
        output_dir=tmp_path / "live_req",
        request_id=req_id,
    )
    req_doc = json.loads(mat.request_path.read_text(encoding="utf-8"))
    plan_doc = json.loads(mat.coordinate_plan_path.read_text(encoding="utf-8"))
    cids = [candidate_id(c) for c in plan_doc["coordinates"]]
    rmsd_15 = [0.0, 1.1, 1.4, 1.3, 1.5, 1.45, 1.52, 1.48, 1.51, 1.49, 1.50, 1.53, 1.47, 1.50, 1.51]
    times_15 = [float(i * 10) for i in range(15)]

    result_root = tmp_path / "live_result"
    _build_propagation_result_tree(
        result_root,
        request_doc=req_doc,
        plan_doc=plan_doc,
        rollout_rmsd_rollouts=[
            {
                "rollout_id": "x0_s42_r0",
                "target_id": "target-be2",
                "x0_index": 0,
                "x0_source_sha256": req_doc["bioemu2"]["propagation"]["x0_sources"][0]["content_sha256"],
                "x0_candidate_id": req_doc["bioemu2"]["propagation"]["x0_sources"][0]["x0_candidate_id"],
                "ordered_seed": 42,
                "sample_index": 0,
                "candidate_ids": cids,
                "step_indices": list(range(15)),
                "time_ns": times_15,
                "rmsd_to_x0_angstrom": rmsd_15,
            }
        ],
    )

    db_path = tmp_path / "live_conv.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            job = Job(
                id=req_id, name="Live convergence", model_id="conformational_mapping", mode="map",
                status="running", params=mat.launch_params, output_dir=str(result_root),
                stage_family="conformational_mapping", stage_mode=BIOEMU2_BACKEND,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
            await cm_persistence.register_prepared_request(
                session, job=job, principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL,
                request=req_doc, coordinate_plan=plan_doc, resume_key="0" * 64, capability_sha256="e" * 64,
            )
            payload = await bioemu2_convergence.ingest_bioemu2_convergence_for_job(
                session, job, request_id=req_id, result_root=result_root,
            )
            await session.commit()
            assert payload is not None
            assert payload["status"] == "available"
            assert payload["stats_tool_id"] == "timeseries.convergence_diagnostics"
            assert payload["stats_run"] is not None
            live_run_id = payload["stats_run"]["run_id"]
            assert isinstance(live_run_id, str) and live_run_id.startswith("run_")

            # Verify durable AnalysisRun in DB.
            run_row = (
                await session.execute(
                    select(AnalysisRun).where(
                        AnalysisRun.subject_kind == "job",
                        AnalysisRun.subject_id == req_id,
                        AnalysisRun.analysis_type == "bioemu2_rollout_convergence",
                    )
                )
            ).scalar_one()
            assert run_row.status == "completed"
            assert run_row.summary_json["stats_run"]["run_id"] == live_run_id
            assert payload["analysis_run_id"] == run_row.id

            # Re-read the durable run directly from live Stats Toolkit and verify exact parity.
            live_client = StatsToolkitClient(base_url=live_url)
            live_outputs = live_client.read_run_outputs(live_run_id)
            ro = payload["rollouts"][0]
            assert ro["n_frames"] == 15
            assert ro["autocorrelation_time"] == pytest.approx(live_outputs["tau_int"])
            assert ro["effective_sample_size"] == pytest.approx(live_outputs["effective_sample_size"])
            assert ro["block_sem"] == pytest.approx(live_outputs["block_sem"])
            assert ro["converged"] is live_outputs["converged"]

            # Verify API results readback returns the live convergence record.
            fake_http_req = SimpleNamespace(cookies={}, headers={}, state=SimpleNamespace())
            api_res = await cm_router.request_results(req_id, fake_http_req, session)
            by_type = {(r["type"], r["key"]): r["payload"] for r in api_res["records"]}
            assert by_type[("bioemu2_convergence", "cm_bioemu2_convergence_v1")]["stats_run"]["run_id"] == live_run_id
    finally:
        await engine.dispose()
