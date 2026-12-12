"""Regression tests for Lane 1 BioEmu2 worker/preflight/MSA/identity/seeding/resume/NaN/attestation/contact repairs."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import uuid

import pytest

from services.conformational_mapping.bioemu2 import (
    BioEmu2MappingError,
    bioemu2_candidate_id,
    build_bioemu2_runtime_bundle,
    canonical_json_bytes,
    canonical_sha256,
    finalize_bioemu2_ensemble,
    stage_bioemu2_msas,
)
from services.conformational_mapping.bioemu2_contract import (
    BIOEMU2_BACKEND,
    BioEmu2ContractError,
    bioemu2_protein_msa_enabled,
    bioemu2_target_storage_slug,
    default_cm_bioemu2_settings,
    normalize_bioemu2_contacts,
)
from services.conformational_mapping.submission import _canonical_analysis_policy
from services.conformational_mapping.contracts import (
    ContractValidationError,
    validate_ensemble,
)
from services.conformational_mapping.request_builder import (
    ConformationalMappingRequestError,
    canonical_msa_params,
    validate_request_controls,
)

from paths import get_container_dir

REPO_ROOT = Path(__file__).resolve().parents[3]
BIOEMU2_SIF = Path(
    os.environ.get("BMS_BIOEMU2_CONTAINER_PATH")
    or os.environ.get("BMS_SELECTED_IMAGE_BIOEMU2_SIF")
    or (get_container_dir() / "bioemu2.sif")
)


def _load_runner_module():
    spec = importlib.util.spec_from_file_location(
        "run_bioemu2_cm_worker_repair",
        REPO_ROOT / "scripts" / "run_bioemu2_conformational_mapping.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_snapshot(target_id: str, entities: list[dict], *, instance_mappings: list[dict] | None = None, target_order: int = 0) -> dict:
    if instance_mappings is None:
        instance_mappings = []
        ent_idx = 0
        for ent in entities:
            ent_idx += 1
            for inst_id in ent["ordered_instance_ids"]:
                instance_mappings.append(
                    {
                        "source_entity_id": ent["source_entity_id"],
                        "source_instance_id": inst_id,
                        "runtime_target_id": target_id,
                        "runtime_entity_id": str(ent_idx),
                        "runtime_instance_id": inst_id,
                        "runtime_order": len(instance_mappings),
                        "candidate_id": "cand",
                        "output_entity_id": str(ent_idx),
                        "output_label_asym_id": inst_id,
                        "output_auth_asym_id": inst_id,
                        "output_entity_order": ent_idx - 1,
                    }
                )
    return {
        "schema_name": "cm_complex_snapshot",
        "schema_version": 1,
        "target_id": target_id,
        "target_order": target_order,
        "original_source_path": "src.cif",
        "original_source_sha256": "1" * 64,
        "normalized_source_sha256": "2" * 64,
        "entities": entities,
        "bonds": [],
        "instance_mappings": instance_mappings,
        "admission": {
            "token_count": 10,
            "atom_count": 80,
            "token_limit": 4096,
            "conversion_omissions": [],
        },
        "unsupported_fields": [],
    }


def _make_request(
    targets: list[dict],
    *,
    ordered_seeds: list[int] | None = None,
    samples_per_seed: int = 2,
    feature_policy: dict | None = None,
    bioemu2: dict | None = None,
) -> dict:
    body = {
        "schema_name": "cm_request",
        "schema_version": 1,
        "request_id": str(uuid.uuid4()),
        "backend": BIOEMU2_BACKEND,
        "targets": targets,
        "ordered_seeds": ordered_seeds or [42],
        "samples_per_seed": samples_per_seed,
        "feature_policy": feature_policy
        if feature_policy is not None
        else {
            "mode": "features_disabled_control_v1",
            "protein_msa_enabled": False,
            "templates_enabled": False,
            "rna_msa_enabled": False,
        },
        "runtime_policy": {"use_default_params": True},
        "analysis_policy": {
            "clash_detector_id": "bms_heavy_atom_clash",
            "clash_detector_version": "1",
        },
        "frustratometer_requiredness": "disabled",
        "frustratometer_settings": None,
        "bioemu2": bioemu2 or default_cm_bioemu2_settings(),
        "source": {"kind": "registered_snapshot", "sha256": "3" * 64},
        "created_by": {"principal_id": "tester"},
    }
    body["request_sha256"] = canonical_sha256(body)
    return body


# ===========================================================================
# 1. Contact bounds (Narrower Finding #1 / Frozen Contract #3)
# ===========================================================================
def test_contact_distance_bounds_and_min_distance_rejection() -> None:
    valid = normalize_bioemu2_contacts([
        {"chain_a": "A", "residue_a": 1, "chain_b": "B", "residue_b": 2, "max_distance_angstrom": 4.0},
        {"chain_a": "A", "residue_a": 2, "chain_b": "B", "residue_b": 3, "max_distance_angstrom": 20.0, "min_distance_angstrom": 0.0},
    ])
    assert len(valid) == 2
    assert "min_distance_angstrom" not in valid[1]

    for bad_max in (3.99, 0.0, 20.01, 50.0, float("nan")):
        with pytest.raises(BioEmu2ContractError, match="supported range"):
            normalize_bioemu2_contacts([
                {"chain_a": "A", "residue_a": 1, "chain_b": "B", "residue_b": 2, "max_distance_angstrom": bad_max}
            ])

    with pytest.raises(BioEmu2ContractError, match="min_distance_angstrom"):
        normalize_bioemu2_contacts([
            {"chain_a": "A", "residue_a": 1, "chain_b": "B", "residue_b": 2, "max_distance_angstrom": 8.0, "min_distance_angstrom": 3.0}
        ])


# ===========================================================================
# 2. MSA policy unification & portable/shared-cache handoff (Finding #1)
# ===========================================================================
def test_msa_policy_omitted_protein_msa_enabled_and_templates_rejection(tmp_path: Path) -> None:
    # Omitted protein_msa_enabled under non-disabled mode defaults to True consistently
    policy = {"mode": "regenerate_mutated_protein_v1", "templates_enabled": False, "rna_msa_enabled": False}
    assert bioemu2_protein_msa_enabled(policy) is True

    req = _make_request([{"target_id": "t1", "target_order": 0}], feature_policy=policy)
    msa_params = canonical_msa_params(req)
    assert msa_params.get("msa_provider") not in (None, "", "none", "disabled")

    validated = validate_request_controls(
        {
            "backend": BIOEMU2_BACKEND,
            "targets": [{"target_id": "t1", "target_order": 0}],
            "ordered_seeds": [42],
            "samples_per_seed": 1,
            "feature_policy": dict(policy),
            "runtime_policy": {"use_default_params": True},
            "analysis_policy": _canonical_analysis_policy(),
            "frustratometer_requiredness": "disabled",
            "bioemu2": default_cm_bioemu2_settings(),
        }
    )
    assert validated.request_fields["feature_policy"]["protein_msa_enabled"] is True

    # Worker staging also treats omitted protein_msa_enabled under non-disabled mode as enabled (fails if A3M missing instead of silently going msa_free!)
    snap = _make_snapshot("t1", [{"entity_type": "protein", "source_entity_id": "e1", "count": 1, "ordered_instance_ids": ["A"], "sequence": "ACDEF"}])
    bundle = build_bioemu2_runtime_bundle(req, [snap])
    with pytest.raises(BioEmu2MappingError, match="Precomputed BMS A3M missing"):
        stage_bioemu2_msas(req, bundle, out_dir=tmp_path / "missing_msa")

    # templates_enabled=True must fail closed
    with pytest.raises(ConformationalMappingRequestError, match="templates_enabled=false"):
        validate_request_controls(
            {
                "backend": BIOEMU2_BACKEND,
                "targets": [{"target_id": "t1", "target_order": 0}],
                "ordered_seeds": [42],
                "samples_per_seed": 1,
                "feature_policy": {"mode": "regenerate_mutated_protein_v1", "protein_msa_enabled": False, "templates_enabled": True, "rna_msa_enabled": False},
                "runtime_policy": {"use_default_params": True},
                "analysis_policy": _canonical_analysis_policy(),
                "frustratometer_requiredness": "disabled",
                "bioemu2": default_cm_bioemu2_settings(),
            }
        )


def test_portable_msa_manifest_and_shared_cache_paired_heteromer_staging(tmp_path: Path) -> None:
    snap = _make_snapshot(
        "het",
        [
            {"entity_type": "protein", "source_entity_id": "e1", "count": 1, "ordered_instance_ids": ["A"], "sequence": "ACDEF"},
            {"entity_type": "protein", "source_entity_id": "e2", "count": 1, "ordered_instance_ids": ["B"], "sequence": "GHIKL"},
        ],
    )
    req = _make_request(
        [{"target_id": "het", "target_order": 0}],
        feature_policy={"mode": "regenerate_mutated_protein_v1", "protein_msa_enabled": True, "templates_enabled": False, "rna_msa_enabled": False},
    )
    bundle = build_bioemu2_runtime_bundle(req, [snap])

    # 1) BMS portable msa-inputs.json manifest with both unpaired and paired A3Ms
    portable_root = tmp_path / "portable"
    (portable_root / "msas").mkdir(parents=True)
    ua = b">q\nACDEF\n>h1\nACDEY\n"
    ub = b">q\nGHIKL\n>h2\nGHIKM\n"
    pa = b">q\nACDEF\n>p1\nACDEW\n"
    pb = b">q\nGHIKL\n>p1\nGHIKV\n"
    (portable_root / "msas/0_unpaired.a3m").write_bytes(ua)
    (portable_root / "msas/1_unpaired.a3m").write_bytes(ub)
    (portable_root / "msas/0_paired.a3m").write_bytes(pa)
    (portable_root / "msas/1_paired.a3m").write_bytes(pb)
    manifest = {
        "schema": "bms.msa-inputs.v1",
        "artifacts": [
            {"kind": "msa_a3m", "role": "unpaired", "chain_id": "A", "path": "msas/0_unpaired.a3m", "sha256": hashlib.sha256(ua).hexdigest(), "sequence_sha256": hashlib.sha256(b"ACDEF").hexdigest()},
            {"kind": "msa_a3m", "role": "unpaired", "chain_id": "B", "path": "msas/1_unpaired.a3m", "sha256": hashlib.sha256(ub).hexdigest(), "sequence_sha256": hashlib.sha256(b"GHIKL").hexdigest()},
            {"kind": "msa_a3m", "role": "paired", "chain_id": "A", "path": "msas/0_paired.a3m", "sha256": hashlib.sha256(pa).hexdigest(), "sequence_sha256": hashlib.sha256(b"ACDEF").hexdigest()},
            {"kind": "msa_a3m", "role": "paired", "chain_id": "B", "path": "msas/1_paired.a3m", "sha256": hashlib.sha256(pb).hexdigest(), "sequence_sha256": hashlib.sha256(b"GHIKL").hexdigest()},
        ],
    }
    (portable_root / "msa-inputs.json").write_text(json.dumps(manifest), encoding="utf-8")
    plan = stage_bioemu2_msas(req, bundle, out_dir=tmp_path / "out_portable", msa_dir=portable_root)
    assert plan["mode"] == "precomputed_bms_a3m"
    assert plan["staged_count"] == 2
    assert plan["paired_staged_count"] == 2
    assert plan["targets"]["het"]["chains"]["A"]["source"] == "bms_portable_msa_inputs"
    assert plan["targets"]["het"]["chains"]["A"]["paired_a3m_relative_path"].endswith("/A.paired.a3m")

    # Tampered portable SHA256 must fail closed
    (portable_root / "msas/0_unpaired.a3m").write_bytes(b">q\nACDEF\n>h1\nACDEW\n")
    with pytest.raises(BioEmu2MappingError, match="SHA256 mismatch"):
        stage_bioemu2_msas(req, bundle, out_dir=tmp_path / "out_bad_sha", msa_dir=portable_root)

    # 2) Shared BMS MSA cache provider/digest/manifest.json layout
    cache_entry = tmp_path / "cache" / "neurosnap_api" / ("a" * 64)
    cache_entry.mkdir(parents=True)
    (cache_entry / "0_unpaired.a3m").write_bytes(ua)
    (cache_entry / "1_unpaired.a3m").write_bytes(ub)
    (cache_entry / "0_paired.a3m").write_bytes(pa)
    (cache_entry / "1_paired.a3m").write_bytes(pb)
    (cache_entry / "manifest.json").write_text(
        json.dumps({
            "identity": {"provider": "neurosnap_api", "sequences": ["ACDEF", "GHIKL"]},
            "artifacts": [
                {"chain_index": 0, "role": "unpaired", "name": "0_unpaired.a3m", "sha256": hashlib.sha256(ua).hexdigest()},
                {"chain_index": 1, "role": "unpaired", "name": "1_unpaired.a3m", "sha256": hashlib.sha256(ub).hexdigest()},
                {"chain_index": 0, "role": "paired", "name": "0_paired.a3m", "sha256": hashlib.sha256(pa).hexdigest()},
                {"chain_index": 1, "role": "paired", "name": "1_paired.a3m", "sha256": hashlib.sha256(pb).hexdigest()},
            ],
        }),
        encoding="utf-8",
    )
    plan_cache = stage_bioemu2_msas(req, bundle, out_dir=tmp_path / "out_cache", msa_cache_dir=tmp_path / "cache")
    assert plan_cache["staged_count"] == 2
    assert plan_cache["paired_staged_count"] == 2
    assert plan_cache["targets"]["het"]["chains"]["B"]["source"] == "bms_shared_msa_cache:neurosnap_api"
    assert plan_cache["targets"]["het"]["chains"]["B"]["paired_source"] == "bms_shared_msa_cache:neurosnap_api"


# ===========================================================================
# 3. Colliding target IDs & deterministic batch seed derivation (Findings #2 & #4)
# ===========================================================================
def test_colliding_target_ids_have_distinct_storage_paths(tmp_path: Path) -> None:
    slug_dash = bioemu2_target_storage_slug("case-A")
    slug_under = bioemu2_target_storage_slug("case_A")
    assert slug_dash != slug_under

    s1 = _make_snapshot("case-A", [{"entity_type": "protein", "source_entity_id": "e1", "count": 1, "ordered_instance_ids": ["A"], "sequence": "ACDEF"}], target_order=0)
    s2 = _make_snapshot("case_A", [{"entity_type": "protein", "source_entity_id": "e1", "count": 1, "ordered_instance_ids": ["A"], "sequence": "GHIKL"}], target_order=1)
    req = _make_request([{"target_id": "case-A", "target_order": 0}, {"target_id": "case_A", "target_order": 1}])
    bundle = build_bioemu2_runtime_bundle(req, [s1, s2])
    storage_slugs = [t["target_storage_slug"] for t in bundle["targets"]]
    assert len(set(storage_slugs)) == 2


def test_batch_seed_derivation_eliminates_adjacent_seed_collision() -> None:
    mod = _load_runner_module()
    # Previously seed + batch_idx gave [42, 43, 43, 44] for seeds=[42, 43], samples=2, batch_size=1
    derived = [
        mod._derive_bioemu2_batch_seed(
            request_id="req-1",
            target_id="t1",
            mode="endpoints",
            x0_source_sha256="a" * 64,
            ordered_seed=seed,
            batch_idx=bidx,
        )
        for seed in (42, 43)
        for bidx in (0, 1)
    ]
    assert len(set(derived)) == 4
    assert all(1 <= s <= (2**31 - 1) for s in derived)
    # Deterministic across calls
    assert derived[0] == mod._derive_bioemu2_batch_seed(
        request_id="req-1", target_id="t1", mode="endpoints", x0_source_sha256="a" * 64, ordered_seed=42, batch_idx=0
    )


# ===========================================================================
# 4. Honest runtime image attestation (Delivery #3)
# ===========================================================================
def test_runtime_image_attestation_keeps_provenance_declaration_and_sif_bytes_distinct(tmp_path: Path) -> None:
    mod = _load_runner_module()
    prov = {"upstream_commit": "0" * 40, "packages": {"bioemu2": "0.1.0rc0"}}

    # Case A: registry-less direct smoke -> sha256=None, bytes=None, build_provenance_sha256 set, NOT bioemu2-sif-sha256
    rec_prov, digest_prov, id_prefix_prov = mod._resolve_runtime_image_record(
        image_receipt_path=None,
        runtime_image_path=None,
        build_provenance=prov,
        registry=None,
    )
    assert rec_prov["sha256"] is None
    assert rec_prov["bytes"] is None
    assert rec_prov["declared_digest"] is None
    assert rec_prov["build_provenance_sha256"] == canonical_sha256(prov)
    assert rec_prov["measurement"] == "in_container_build_provenance_only"
    assert digest_prov == "sha256:" + ("0" * 64)
    assert id_prefix_prov.startswith("bioemu2-build-provenance-sha256:")
    assert not id_prefix_prov.startswith("bioemu2-sif-sha256:")

    # Case B: registry-declared-only -> sha256=None, bytes=None, declared_digest set
    reg_hex = "b" * 64
    rec_reg, digest_reg, id_prefix_reg = mod._resolve_runtime_image_record(
        image_receipt_path=None,
        runtime_image_path=None,
        build_provenance=prov,
        registry={"container_digest": f"sha256:{reg_hex}"},
    )
    assert rec_reg["sha256"] is None
    assert rec_reg["bytes"] is None
    assert rec_reg["declared_digest"] == reg_hex
    assert rec_reg["measurement"] == "registry_declared_container_digest_unmeasured"
    assert digest_reg == f"sha256:{reg_hex}"
    assert id_prefix_reg == f"bioemu2-declared-digest-sha256:{reg_hex}"

    # Case C: host preflight receipt -> real sha256 and bytes > 0
    receipt_path = tmp_path / "runtime-image-receipt.json"
    img_hex = "c" * 64
    receipt_path.write_text(
        json.dumps({
            "schema_name": "cm_runtime_image_receipt",
            "schema_version": 1,
            "status": "verified_immutable_snapshot",
            "observed_source": {"sha256": img_hex},
            "verified_snapshot": {"sha256": img_hex, "bytes": 123456},
        }),
        encoding="utf-8",
    )
    rec_host, digest_host, id_prefix_host = mod._resolve_runtime_image_record(
        image_receipt_path=receipt_path,
        runtime_image_path=None,
        build_provenance=prov,
        registry={"container_digest": f"sha256:{img_hex}"},
    )
    assert rec_host["sha256"] == img_hex
    assert rec_host["bytes"] == 123456
    assert rec_host["measurement"] == "verified_host_preflight_receipt"
    assert digest_host == f"sha256:{img_hex}"
    assert id_prefix_host == f"bioemu2-sif-sha256:{img_hex}"


# ===========================================================================
# 5. Nonfinite frame omission contract & finalization (Finding #6)
# ===========================================================================
def test_nonfinite_omission_preserves_unaffected_candidates_and_rejects_unaccounted_missing(tmp_path: Path) -> None:
    snap = _make_snapshot(
        "ubq",
        [{"entity_type": "protein", "source_entity_id": "e1", "count": 1, "ordered_instance_ids": ["A"], "sequence": "ACDEF"}],
    )
    req = _make_request([{"target_id": "ubq", "target_order": 0}], ordered_seeds=[42], samples_per_seed=2)
    native_root = tmp_path / "native"
    run_rel = "runs/ubq-test/seed_42"
    run_dir = native_root / run_rel
    run_dir.mkdir(parents=True)
    runtime_dir = native_root / "runtime"
    runtime_dir.mkdir(parents=True)
    (native_root / "conformers").mkdir(parents=True)

    c0 = {"backend": BIOEMU2_BACKEND, "target_id": "ubq", "ordered_seed": 42, "sample_index": 0}
    c1 = {"backend": BIOEMU2_BACKEND, "target_id": "ubq", "ordered_seed": 42, "sample_index": 1}
    cid0 = bioemu2_candidate_id(c0)
    cid1 = bioemu2_candidate_id(c1)

    cif0 = native_root / "conformers" / f"{cid0}.cif"
    cif0.write_text("data_0\n#\n", encoding="utf-8")
    cif0_sha = hashlib.sha256(cif0.read_bytes()).hexdigest()

    (run_dir / "topology.cif").write_text("data_top\n#\n", encoding="utf-8")
    (run_dir / "samples.xtc").write_bytes(b"FINITE_XTC")
    (run_dir / "system.yaml").write_text("entities: []\n", encoding="utf-8")
    (run_dir / "physicality.json").write_text(
        json.dumps([
            {"frame": 0, "status": "passed", "reason": None},
            {"frame": 1, "status": "rejected", "reason": "non_finite_atoms"},
        ]),
        encoding="utf-8",
    )

    ledger_rows = [
        {
            "coordinates": c0,
            "candidate_id": cid0,
            "run_dir": run_rel,
            "frame_index": 0,
            "physicality": {"status": "passed", "reason": None, "mode": "high_quality", "checked": True},
            "artifacts": [{"semantic_role": "authoritative_cif", "relative_path": f"conformers/{cid0}.cif", "sha256": cif0_sha, "bytes": len(cif0.read_bytes())}],
        },
        {
            "coordinates": c1,
            "candidate_id": cid1,
            "run_dir": run_rel,
            "frame_index": 1,
            "nonfinite_omitted": True,
            "physicality": {"status": "rejected", "reason": "non_finite_atoms", "mode": "high_quality", "checked": True},
            "artifacts": [],
        },
    ]
    (native_root / "cm_bioemu2_coordinate_ledger_v1.jsonl").write_text(
        "\n".join(json.dumps(r) for r in ledger_rows) + "\n",
        encoding="utf-8",
    )
    for name in (
        "feature-policy.json",
        "config.json",
        "composition-audit.json",
        "coordinate-context.json",
        "msa-record.json",
        "execution-snapshot-receipt.json",
    ):
        (runtime_dir / name).write_text("{}", encoding="utf-8")

    ckpt_sha = "a" * 64
    cfg_sha = "b" * 64
    wrap_sha = "c" * 64
    exec_snap = {
        "schema_name": "cm_bioemu2_execution_snapshot",
        "schema_version": 1,
        "status": "verified_before_execution",
        "model_id": "bioemu2-preview",
        "checkpoint": {
            "source_path": "checkpoint.ckpt",
            "snapshot_path": "logical-ref/checkpoint.ckpt",
            "expected_sha256": ckpt_sha,
            "observed_source": {"device": 1, "inode": 10, "mode": 0o444, "size": 10, "mtime_ns": 1, "sha256": ckpt_sha, "bytes": 10},
            "verified_snapshot": {"sha256": ckpt_sha, "bytes": 10, "mode": 0o444, "logical_reference_only": True},
        },
        "config": {
            "source_path": "config.yaml",
            "snapshot_path": "logical-ref/config.yaml",
            "expected_sha256": cfg_sha,
            "observed_source": {"device": 1, "inode": 11, "mode": 0o444, "size": 10, "mtime_ns": 1, "sha256": cfg_sha, "bytes": 10},
            "verified_snapshot": {"sha256": cfg_sha, "bytes": 10, "mode": 0o444, "logical_reference_only": True},
        },
        "wrapper": {
            "source_path": "run.py",
            "snapshot_path": "bms-wrapper/run.py",
            "expected_sha256": None,
            "observed_source": {"device": 1, "inode": 12, "mode": 0o444, "size": 10, "mtime_ns": 1, "sha256": wrap_sha, "bytes": 10},
            "verified_snapshot": {"sha256": wrap_sha, "bytes": 10, "mode": 0o444, "logical_reference_only": False},
        },
    }
    att_body = {
        "schema_name": "cm_bioemu2_runtime_attestation",
        "schema_version": 1,
        "status": "observed_and_verified",
        "runtime_image": {
            "sha256": None,
            "bytes": None,
            "declared_digest": None,
            "build_provenance_sha256": "d" * 64,
            "measurement": "in_container_build_provenance_only",
            "host_observed_source": None,
            "host_verified_snapshot": None,
            "receipt": None,
        },
        "execution_snapshot": {"receipt": exec_snap, "sha256": "e" * 64, "bytes": 10},
        "checkpoint": {"sha256": ckpt_sha, "bytes": 10, "relative_path": "checkpoint.ckpt", "logical_reference_only": True},
        "config": {"sha256": cfg_sha, "bytes": 10, "relative_path": "config.yaml", "logical_reference_only": True},
        "backend_source": {
            "distribution": "bioemu2",
            "distribution_version": "0.1.0rc0",
            "commit": "0" * 40,
            "upstream_repo": "https://github.com/microsoft/bioemu2",
            "upstream_tag": "v0.1.0rc0",
            "hf_repo": "microsoft/bioemu2",
            "hf_revision": "0" * 40,
            "measurement": "test",
            "manifest_sha256": None,
        },
        "executed_wrapper": {"relative_path": "run.py", "sha256": wrap_sha, "bytes": 10},
        "backend_version": "0.1.0rc0",
        "backend_commit": "0" * 40,
        "runtime_identity": f"bioemu2-build-provenance-sha256:{"d" * 64}+checkpoint-sha256:{ckpt_sha}",
        "container_digest": "sha256:" + ("0" * 64),
        "checkpoint_sha256": ckpt_sha,
        "config_sha256": cfg_sha,
        "model_id": "bioemu2-preview",
        "offline_enforcement": {
            "hf_hub_offline": True,
            "transformers_offline": True,
            "network_guard_active": True,
            "blocked_network_attempts": [],
        },
        "build_provenance": None,
        "started_at": "2026-12-02T00:00:00Z",
        "completed_at": "2026-12-02T00:01:00Z",
        "command": ["python3", "run.py"],
        "global_artifacts": [
            {"semantic_role": "feature_policy", "relative_path": "runtime/feature-policy.json"},
            {"semantic_role": "runtime_config", "relative_path": "runtime/config.json"},
            {"semantic_role": "composition_audit", "relative_path": "runtime/composition-audit.json"},
            {"semantic_role": "coordinate_context", "relative_path": "runtime/coordinate-context.json"},
            {"semantic_role": "msa_record", "relative_path": "runtime/msa-record.json"},
            {"semantic_role": "execution_snapshot_receipt", "relative_path": "runtime/execution-snapshot-receipt.json"},
            {"semantic_role": "coordinate_ledger", "relative_path": "cm_bioemu2_coordinate_ledger_v1.jsonl"},
            {"semantic_role": "runtime_attestation", "relative_path": "runtime/bioemu2-runtime-attestation.json"},
        ],
    }
    att = {**att_body, "attestation_sha256": canonical_sha256(att_body)}
    (runtime_dir / "bioemu2-runtime-attestation.json").write_text(json.dumps(att), encoding="utf-8")

    native_manifest, ensemble_manifest = finalize_bioemu2_ensemble(
        req, [snap], native_root, tmp_path / "canonical", att
    )
    assert len(ensemble_manifest["candidates"]) == 1
    assert ensemble_manifest["candidates"][0]["candidate_id"] == cid0
    assert ensemble_manifest["expected_cardinality"] == 2
    assert ensemble_manifest["omissions"] == [f"nonfinite_coordinates:{cid1}:frame=1:reason=non_finite_atoms"]
    assert len(ensemble_manifest["warnings"]) == 1
    # Canonical schema + contract validator accepts explicitly accounted nonfinite omission
    validate_ensemble(ensemble_manifest)

    # Stripping the omission must STILL fail closed on missing candidate cardinality
    bad_ensemble = {**ensemble_manifest, "omissions": []}
    with pytest.raises(ContractValidationError, match="candidate cardinality mismatch"):
        validate_ensemble(bad_ensemble)


# ===========================================================================
# 6. Real in-SIF CPU proofs: paired MSA, mmCIF consistency + x0 reopen, NaN XTC, CA correspondence, partial fingerprint
# ===========================================================================
def test_in_sif_worker_repairs_paired_msa_cif_x0_nan_ca_and_partial(tmp_path: Path) -> None:
    if not BIOEMU2_SIF.is_file() or shutil.which("apptainer") is None:
        pytest.skip("Requires bioemu2.sif and apptainer")

    probe = tmp_path / "probe_l1_repairs.py"
    probe.write_text(
        rf"""
import hashlib, importlib.util, json, sys, types, uuid
from pathlib import Path
import biotite.structure.io.pdbx as pdbx
import mdtraj, numpy as np, torch

sys.path.insert(0, '{REPO_ROOT}/scripts')
sys.path.insert(0, '{REPO_ROOT}/platform/api')
spec = importlib.util.spec_from_file_location('rb', '{REPO_ROOT}/scripts/run_bioemu2_conformational_mapping.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

import bioemu2, bioemu2.propagation as bp
from bioemu2 import System, Protein, MSA
from bioemu2.physicality import PhysicalityFilterMode
from bioemu2.structure import AllAtomStructure
from bioemu2.structure.preparation import prepare_structure
from prepare_bioemu2_conformational_mapping import prepare_bioemu2_preflight
from services.conformational_mapping.bioemu2 import BioEmu2MappingError, canonical_json_bytes, canonical_sha256, finalize_bioemu2_ensemble
from services.conformational_mapping.bioemu2_contract import BIOEMU2_BACKEND, default_cm_bioemu2_settings

tmp = Path('{tmp_path}')

# (A) Consistent mmCIF hierarchy rewrite on homomer A/B -> X/Y entities 1/2 AND x0 reopening
sys_hom = System(entities=[Protein(sequence='ACDEF', asym_ids=['A', 'B'])])
st_hom = AllAtomStructure.from_system(sys_hom, mode='equilibrium')
coords_ang = np.arange(st_hom.coords.shape[0] * 3, dtype=np.float32).reshape(-1, 3) * 0.1
chain_out_map = {{
    'A': {{'source_entity_id': 'e1', 'source_instance_id': 'X', 'output_entity_id': '1', 'output_label_asym_id': 'X', 'output_auth_asym_id': 'X'}},
    'B': {{'source_entity_id': 'e2', 'source_instance_id': 'Y', 'output_entity_id': '2', 'output_label_asym_id': 'Y', 'output_auth_asym_id': 'Y'}},
}}
cif_out = tmp / 'homomer_xy.cif'
mod._write_canonical_candidate_mmcif(
    template_structure=st_hom,
    system=sys_hom,
    coords_angstrom=coords_ang,
    chain_output_map=chain_out_map,
    out_path=cif_out,
)
cf = pdbx.CIFFile.read(str(cif_out))
blk = cf.block
assert sorted(set(blk['atom_site']['label_asym_id'].as_array().tolist())) == ['X', 'Y']
assert sorted(set(blk['atom_site']['label_entity_id'].as_array().tolist())) == ['1', '2']
assert blk['struct_asym']['id'].as_array().tolist() == ['X', 'Y']
assert blk['struct_asym']['entity_id'].as_array().tolist() == ['1', '2']
assert blk['entity']['id'].as_array().tolist() == ['1', '2']
assert blk['entity_poly']['entity_id'].as_array().tolist() == ['1', '2']

# Reopen emitted X/Y CIF as x0 for the same A/B BioEmu2 System
from bioemu2.trajectory_io import ensure_loaded_ref_struct, map_cif_atom_order
ref_arr = ensure_loaded_ref_struct(cif_out).copy()
remapped = mod._remap_x0_atom_array_to_system(ref_arr, sys_hom, {{'chain_output_map': chain_out_map, 'source_to_asym': {{'X': 'A', 'Y': 'B'}}}})
x0_reopened = map_cif_atom_order(sys_hom, remapped)
assert x0_reopened.n_frames == 1 and x0_reopened.topology == sys_hom.topology
assert np.isfinite(x0_reopened.xyz).all()
print('CHECK_A_CIF_AND_X0_REOPEN_OK')

# (B) Paired heteromer MSA consumed by _build_target_msa -> prepare_structure sees paired rows
sys_het = System(entities=[Protein(sequence='ACDEF', asym_ids=['A']), Protein(sequence='GHIKL', asym_ids=['B'])])
pf_msa = tmp / 'pf_msa'
(pf_msa / 'msa/het-123').mkdir(parents=True)
(pf_msa / 'msa/het-123/A.a3m').write_text('>q\nACDEF\n>h1\nACDEY\n')
(pf_msa / 'msa/het-123/B.a3m').write_text('>q\nGHIKL\n>h2\nGHIKM\n')
(pf_msa / 'msa/het-123/A.paired.a3m').write_text('>q\nACDEF\n>p1\nACDEW\n')
(pf_msa / 'msa/het-123/B.paired.a3m').write_text('>q\nGHIKL\n>p1\nGHIKV\n')
msa_plan = {{
    'mode': 'precomputed_bms_a3m',
    'targets': {{
        'het': {{
            'target_slug': 'het',
            'target_storage_slug': 'het-123',
            'chains': {{
                'A': {{
                    'a3m_relative_path': 'msa/het-123/A.a3m',
                    'a3m_sha256': hashlib.sha256((pf_msa / 'msa/het-123/A.a3m').read_bytes()).hexdigest(),
                    'paired_a3m_relative_path': 'msa/het-123/A.paired.a3m',
                    'paired_a3m_sha256': hashlib.sha256((pf_msa / 'msa/het-123/A.paired.a3m').read_bytes()).hexdigest(),
                }},
                'B': {{
                    'a3m_relative_path': 'msa/het-123/B.a3m',
                    'a3m_sha256': hashlib.sha256((pf_msa / 'msa/het-123/B.a3m').read_bytes()).hexdigest(),
                    'paired_a3m_relative_path': 'msa/het-123/B.paired.a3m',
                    'paired_a3m_sha256': hashlib.sha256((pf_msa / 'msa/het-123/B.paired.a3m').read_bytes()).hexdigest(),
                }},
            }},
        }}
    }},
}}
loaded_msa, copied = mod._build_target_msa(
    system=sys_het,
    target_id='het',
    translation={{'target_slug': 'het', 'target_storage_slug': 'het-123', 'protein_chains': [{{'asym_id': 'A', 'sequence': 'ACDEF'}}, {{'asym_id': 'B', 'sequence': 'GHIKL'}}]}},
    msa_plan=msa_plan,
    preflight_dir=pf_msa,
    staged_runtime_msa_dir=tmp / 'rt_msa',
)
assert loaded_msa.paired_a3m is not None and set(loaded_msa.paired_a3m) == {{'A', 'B'}}
prep_paired = prepare_structure(sys_het, msa=loaded_msa, mode='equilibrium', contacts=[])
prep_unpaired = prepare_structure(sys_het, msa=MSA(unpaired_a3m=dict(loaded_msa.unpaired_a3m)), mode='equilibrium', contacts=[])
assert int(prep_paired.msa_paired.sum()) > int(prep_unpaired.msa_paired.sum())
print('CHECK_B_PAIRED_MSA_CONSUMED_OK')

# (C) Nonfinite frame isolation under BOTH high_quality and no_filter (zero XTC crash)
n_atoms = sys_het.topology.n_atoms
xyz = np.arange(2 * n_atoms * 3, dtype=np.float32).reshape(2, n_atoms, 3) * 0.05
xyz[1, 0, 0] = np.nan
traj_nan = mdtraj.Trajectory(xyz=xyz, topology=sys_het.topology)
st_het = AllAtomStructure.from_system(sys_het, mode='equilibrium')
for pmode in (PhysicalityFilterMode.HIGH_QUALITY, PhysicalityFilterMode.NO_FILTER):
    rdir = tmp / f'nan_run_{{pmode.value}}'
    rdir.mkdir(parents=True)
    phys_recs, fmask, reloaded, fmap = mod._save_and_reload_run_trajectory(
        traj=traj_nan,
        expected_frames=2,
        system=sys_het,
        template_structure=st_het,
        mode='equilibrium',
        contacts=[],
        phys_mode=pmode,
        run_dir=rdir,
        xtc_filename='samples.xtc',
    )
    assert fmask == [True, False]
    assert reloaded is not None and reloaded.n_frames == 1
    assert fmap == {{0: 0}}
    assert phys_recs[1]['status'] == 'rejected' and phys_recs[1]['reason']
    assert (rdir / 'xtc_frame_map.json').is_file()
print('CHECK_C_NONFINITE_XTC_ISOLATION_OK')

# (D) Multi-target CA correspondence signature distinguishes same-length different proteins
sys_p1 = System(entities=[Protein(sequence='ACDEF', asym_ids=['A'])])
sys_p2 = System(entities=[Protein(sequence='GHIKL', asym_ids=['A'])])
_, sig1 = mod._ca_correspondence_signature(sys_p1.topology, {{}})
_, sig2 = mod._ca_correspondence_signature(sys_p2.topology, {{}})
assert len(sig1) == len(sig2) == 5
assert sig1 != sig2
print('CHECK_D_CA_CORRESPONDENCE_OK')

# (E) Endpoints adjacent-seed distinctness + full partial fingerprint rejection on changed inputs
weights = tmp / 'w'; (weights / 'bioemu2-preview').mkdir(parents=True)
ckpt_b = b'CKPT_TEST'; cfg_b = b'cfg: 1\n'
(weights / 'bioemu2-preview/checkpoint.ckpt').write_bytes(ckpt_b)
(weights / 'bioemu2-preview/config.yaml').write_bytes(cfg_b)
req_root = tmp / 'rr'; (req_root / 'registered').mkdir(parents=True)
# Write a valid 1-chain CIF for x0
sys_1 = System(entities=[Protein(sequence='ACDEF', asym_ids=['A'])])
st_1 = AllAtomStructure.from_system(sys_1, mode='equilibrium')
coords_1 = np.arange(st_1.coords.shape[0] * 3, dtype=np.float32).reshape(-1, 3) * 0.1
mod._write_canonical_candidate_mmcif(template_structure=st_1, system=sys_1, coords_angstrom=coords_1, chain_output_map={{}}, out_path=req_root / 'registered/x0.cif')
x0_bytes = (req_root / 'registered/x0.cif').read_bytes()
snap1 = {{'schema_name':'cm_complex_snapshot','schema_version':1,'target_id':'t1','target_order':0,'original_source_path':'s.cif','original_source_sha256':'1'*64,'normalized_source_sha256':'2'*64,'entities':[{{'entity_type':'protein','source_entity_id':'e1','count':1,'ordered_instance_ids':['A'],'sequence':'ACDEF'}}],'bonds':[],'instance_mappings':[{{'source_entity_id':'e1','source_instance_id':'A','runtime_target_id':'t1','runtime_entity_id':'1','runtime_instance_id':'A','runtime_order':0,'candidate_id':'c','output_entity_id':'1','output_label_asym_id':'A','output_auth_asym_id':'A','output_entity_order':0}}],'admission':{{'token_count':5,'atom_count':40,'token_limit':4096,'conversion_omissions':[]}},'unsupported_fields':[]}}
x0s = [{{'x0_index':0,'source_id':'s0','staged_path':'registered/x0.cif','content_sha256':hashlib.sha256(x0_bytes).hexdigest(),'x0_candidate_id':None,'x0_source_request_id':None,'label':None}}]
body1 = {{'schema_name':'cm_request','schema_version':1,'request_id':str(uuid.uuid4()),'backend':BIOEMU2_BACKEND,'targets':[{{'target_id':'t1','target_order':0}}],'ordered_seeds':[42,43],'samples_per_seed':2,'feature_policy':{{'mode':'features_disabled_control_v1','protein_msa_enabled':False,'templates_enabled':False,'rna_msa_enabled':False}},'runtime_policy':{{'use_default_params':True}},'analysis_policy':{{'clash_detector_id':'bms_heavy_atom_clash','clash_detector_version':'1'}},'frustratometer_requiredness':'disabled','frustratometer_settings':None,'bioemu2':{{**default_cm_bioemu2_settings(),'batch_size':1,'sampling_kind':'propagation','compute_pairwise_rmsd':False,'propagation':{{'propagation_mode':'endpoints','lag_time_ns':5.0,'rollout_steps':1,'x0_sources':x0s}}}},'source':{{'kind':'registered_snapshot','sha256':'3'*64}},'created_by':{{'principal_id':'t'}}}}
body1['request_sha256'] = canonical_sha256(body1)
(req_root / 'cm_request_v1.json').write_bytes(canonical_json_bytes(body1))
(req_root / 'cm_complex_snapshots_v1.json').write_bytes(canonical_json_bytes([snap1]))
pf1 = tmp / 'pf1'
prepare_bioemu2_preflight(request_path=req_root/'cm_request_v1.json', snapshots_path=req_root/'cm_complex_snapshots_v1.json', weights_root=weights, out_dir=pf1, expected_checkpoint_sha256=hashlib.sha256(ckpt_b).hexdigest(), expected_checkpoint_bytes=len(ckpt_b), expected_config_sha256=hashlib.sha256(cfg_b).hexdigest(), expected_config_bytes=len(cfg_b))
seen_seeds = []
class FakePropModel:
    supports_propagation = True
    device = torch.device('cpu')
    def embed(self, system, msa=None, mode=None, contacts=None):
        return object()
bioemu2.load_model = lambda **kw: FakePropModel()
def fake_prop(system, emb, *, x0, lag_time_ns, model, batch_size, sampler, seed, progress):
    seen_seeds.append(seed)
    return mdtraj.Trajectory(xyz=x0.xyz + float(seed % 1000) * 1e-4, topology=x0.topology)
bp.propagate_with_embeddings = fake_prop
pdir_shared = tmp / 'shared_partial'
mod.run_bioemu2_conformational_mapping(preflight_dir=pf1, weights_root=weights, out_dir=tmp / 'ep_out1', partial_dir=pdir_shared, device='cpu')
assert len(seen_seeds) == 4 and len(set(seen_seeds)) == 4, seen_seeds

# Reusing same partial_dir with changed matmul_precision must raise fingerprint mismatch (zero silent stale reuse!)
body2 = json.loads(json.dumps(body1))
body2['bioemu2']['matmul_precision'] = 'medium'
body2.pop('request_sha256')
body2['request_sha256'] = canonical_sha256(body2)
req_root2 = tmp / 'rr2'; (req_root2 / 'registered').mkdir(parents=True)
(req_root2 / 'registered/x0.cif').write_bytes(x0_bytes)
(req_root2 / 'cm_request_v1.json').write_bytes(canonical_json_bytes(body2))
(req_root2 / 'cm_complex_snapshots_v1.json').write_bytes(canonical_json_bytes([snap1]))
pf2 = tmp / 'pf2'
prepare_bioemu2_preflight(request_path=req_root2/'cm_request_v1.json', snapshots_path=req_root2/'cm_complex_snapshots_v1.json', weights_root=weights, out_dir=pf2, expected_checkpoint_sha256=hashlib.sha256(ckpt_b).hexdigest(), expected_checkpoint_bytes=len(ckpt_b), expected_config_sha256=hashlib.sha256(cfg_b).hexdigest(), expected_config_bytes=len(cfg_b))
try:
    mod.run_bioemu2_conformational_mapping(preflight_dir=pf2, weights_root=weights, out_dir=tmp / 'ep_out2', partial_dir=pdir_shared, device='cpu')
    raise AssertionError('expected partial fingerprint mismatch on changed matmul_precision')
except BioEmu2MappingError as exc:
    assert 'fingerprint mismatch' in str(exc)
print('CHECK_E_SEEDS_AND_PARTIAL_FP_OK')
""",
        encoding="utf-8",
    )
    res = subprocess.run(
        [
            "apptainer",
            "exec",
            "--env",
            "HF_HUB_OFFLINE=1,TRANSFORMERS_OFFLINE=1",
            "-B",
            f"{REPO_ROOT}:{REPO_ROOT}:ro",
            "-B",
            f"{tmp_path}:{tmp_path}",
            str(BIOEMU2_SIF),
            "python3",
            str(probe),
        ],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert res.returncode == 0, f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    for marker in (
        "CHECK_A_CIF_AND_X0_REOPEN_OK",
        "CHECK_B_PAIRED_MSA_CONSUMED_OK",
        "CHECK_C_NONFINITE_XTC_ISOLATION_OK",
        "CHECK_D_CA_CORRESPONDENCE_OK",
        "CHECK_E_SEEDS_AND_PARTIAL_FP_OK",
    ):
        assert marker in res.stdout, f"missing {marker}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"


def test_nextflow_module_declares_persistent_partial_anchor_handoff() -> None:
    module_text = (REPO_ROOT / "modules" / "conformational_mapping_bioemu2.nf").read_text(encoding="utf-8")
    assert "stageInMode 'symlink'" in module_text
    assert "path(partial_anchor, stageAs: 'bioemu2_partial_anchor')" in module_text
    assert "readlink -f bioemu2_partial_anchor" in module_text
    assert r'--partial-dir "\$PARTIAL_DIR"' in module_text
    assert "bioemu2_partial/${request_id}" in module_text
