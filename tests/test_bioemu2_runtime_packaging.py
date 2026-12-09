"""Offline packaging, recipe schema, and attestation tests for BioEmu2 runtime."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_attest_module():
    spec = importlib.util.spec_from_file_location(
        "attest_bioemu2_runtime_under_test",
        ROOT / "scripts" / "attest_bioemu2_runtime.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _valid_provenance() -> dict:
    return {
        "schema_name": "bms_bioemu2_build_provenance",
        "schema_version": 1,
        "upstream_repo": "https://github.com/microsoft/bioemu2",
        "upstream_tag": "v0.1.0rc0",
        "upstream_commit": "0d58383376d717fa0192ac02629256f8aeda095a",
        "upstream_license": "MIT",
        "hf_weights_repo": "microsoft/bioemu2",
        "hf_weights_revision": "dd4b0c1b69984b68edcb6200a544213be4d75242",
        "base_image": "nvidia/cuda:12.9.1-cudnn-devel-ubuntu24.04",
        "uv_version": "0.13.10",
        "python_version": "3.12.3",
        "torch_version": "2.13.0+cu129",
        "torch_cuda_version": "12.9",
        "cudnn_version": 92000,
        "triton_version": "3.7.1",
        "cuda_arch_flags": ["sm_75", "sm_80", "sm_86", "sm_90", "sm_100", "sm_120"],
        "cuequivariance_packages_installed": True,
        "extras_installed": [],
        "packages": {
            "bioemu2": "0.1.0rc0",
            "torch": "2.13.0+cu129",
            "triton": "3.7.1",
            "cuequivariance": "0.11.1",
            "cuequivariance-torch": "0.11.1",
            "cuequivariance-ops-cu12": "0.11.1",
            "cuequivariance-ops-torch-cu12": "0.11.1",
        },
        "requirements_lock_path": "/opt/venv/requirements.lock",
        "requirements_lock_sha256": "a" * 64,
        "built_at_utc": "2026-12-01T20:00:00Z",
    }


def test_bioemu2_def_pins_cuda12_stack_uv_provenance_and_offline_env():
    recipe = (ROOT / "apptainer" / "bioemu2.def").read_text(encoding="utf-8")

    assert "From: nvidia/cuda:12.9.1-cudnn-devel-ubuntu24.04" in recipe
    assert "python3.12-dev" in recipe
    assert "build-essential" in recipe
    assert 'UV_VERSION="0.13.10"' in recipe
    assert "bf65ac1a0af10f92c522d91ac096c7c0a39657647b155577e7836c2cbbb4526c" in recipe
    assert "14590f644805a6234ffe071154340669e38137f38e60aa9629690119704107d2" in recipe
    assert "sha256sum -c -" in recipe
    assert "torch==2.13.0+cu129" in recipe
    assert "triton==3.7.1" in recipe
    assert "whl/nightly" not in recipe
    for pkg in (
        "cuequivariance==0.11.1",
        "cuequivariance-torch==0.11.1",
        "cuequivariance-ops-cu12==0.11.1",
        "cuequivariance-ops-torch-cu12==0.11.1",
    ):
        assert pkg in recipe
    assert "0d58383376d717fa0192ac02629256f8aeda095a" in recipe
    assert "git -C /opt/bioemu2/src checkout --detach" in recipe
    assert "rm -rf /opt/bioemu2/src" in recipe
    assert "/opt/bioemu2/BUILD_PROVENANCE.json" in recipe
    assert "UV_CONSTRAINT=/opt/bms-gpu-constraints.txt" in recipe
    assert "UV_LINK_MODE=copy" in recipe
    assert "--no-config" in recipe
    assert "uv pip check" in recipe
    assert "export HF_HUB_OFFLINE=1" in recipe
    assert "export TRANSFORMERS_OFFLINE=1" in recipe
    # Keep weights separate from the container image (no HF weight fetch inside %post).
    assert "huggingface.co/microsoft/bioemu2/resolve" not in recipe
    # Do not install dev or viz extras.
    assert "[dev]" not in recipe and "[viz]" not in recipe


def test_bioemu2_recipe_json_validates_and_pins_weights():
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import biomodstack_tools

    recipe = biomodstack_tools.get_recipe("bioemu2", ROOT)
    assert recipe["schema"] == "bms.tool-recipe.v1"
    assert recipe["id"] == "bioemu2"
    assert recipe["label"] == "builds-from-clean"
    assert recipe["license"]["id"] == "MIT"
    assert recipe["upstream"]["homepage"] == "https://github.com/microsoft/bioemu2"

    assert len(recipe["images"]) == 1
    image = recipe["images"][0]
    assert image["filename"] == "bioemu2.sif"
    assert image["def"] == "apptainer/bioemu2.def"
    assert (ROOT / image["def"]).is_file()
    assert image.get("run_definition_test") is True
    assert any(check.get("gpu") for check in image.get("smoke", []))

    assert len(recipe["weights"]) == 1
    weight = recipe["weights"][0]
    assert weight["id"] == "bioemu2-preview"
    assert weight["required"] is True
    assert weight["present_if"] == [
        "bioemu2/bioemu2-preview/checkpoint.ckpt",
        "bioemu2/bioemu2-preview/config.yaml",
    ]
    fetch = weight["fetch"]
    assert fetch["type"] == "url"
    by_dest = {item["dest"]: item for item in fetch["files"]}
    ckpt = by_dest["bioemu2/bioemu2-preview/checkpoint.ckpt"]
    cfg = by_dest["bioemu2/bioemu2-preview/config.yaml"]
    assert "dd4b0c1b69984b68edcb6200a544213be4d75242" in ckpt["url"]
    assert "dd4b0c1b69984b68edcb6200a544213be4d75242" in cfg["url"]
    assert ckpt["sha256"] == "3b4ba9236b7b458f47b40b694847b6bb4110c744becd6d2c53de7b1d04c07a81"
    assert cfg["sha256"] == "90326e3b77e524420f5aad68a777355ecbbbe07bc006ddf88f7ee921b0f772e3"


def test_attest_arch_flag_parsing_and_coverage():
    attest = _load_attest_module()

    assert attest.parse_arch_flags("sm_75 sm_80, sm_86 sm_80") == ["sm_75", "sm_80", "sm_86"]
    assert attest.parse_arch_flags(None) == []

    good = attest.check_arch_coverage("sm_75 sm_80 sm_86 sm_90 sm_100 sm_120")
    assert good["ok"] is True
    assert good["missing"] == []

    missing_turing = attest.check_arch_coverage(["sm_80", "sm_86", "sm_90", "sm_100", "sm_120"])
    assert missing_turing["ok"] is False
    assert missing_turing["missing"] == ["sm_75"]

    missing_blackwell = attest.check_arch_coverage("sm_75 sm_80 sm_86 sm_90")
    assert missing_blackwell["ok"] is False
    assert missing_blackwell["missing"] == ["sm_100", "sm_120"]


def test_attest_offline_env_and_build_provenance_checks():
    attest = _load_attest_module()

    assert attest.check_offline_env({"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"})["ok"] is True
    assert attest.check_offline_env({"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "0"})["ok"] is False
    assert attest.check_offline_env({})["ok"] is False

    prov = _valid_provenance()
    assert attest.validate_build_provenance(prov)["ok"] is True

    bad_commit = dict(prov, upstream_commit="0" * 40)
    res = attest.validate_build_provenance(bad_commit)
    assert res["ok"] is False
    assert any("upstream_commit" in err for err in res["errors"])

    bad_extras = dict(prov, extras_installed=["dev"])
    assert attest.validate_build_provenance(bad_extras)["ok"] is False

    bad_cueq = dict(prov, packages={**prov["packages"], "cuequivariance-ops-cu12": "0.10.0"})
    res = attest.validate_build_provenance(bad_cueq)
    assert res["ok"] is False
    assert any("cuequivariance-ops-cu12" in err for err in res["errors"])


def test_attest_weight_verification_handles_match_corruption_and_missing(tmp_path):
    attest = _load_attest_module()

    ckpt_bytes = b"fake-bioemu2-checkpoint-payload"
    cfg_bytes = b"score_model: {}\n"
    (tmp_path / "checkpoint.ckpt").write_bytes(ckpt_bytes)
    (tmp_path / "config.yaml").write_bytes(cfg_bytes)
    (tmp_path / "checkpoint.ckpt").chmod(0o444)
    (tmp_path / "config.yaml").chmod(0o444)

    expected = {
        "checkpoint.ckpt": {
            "bytes": len(ckpt_bytes),
            "sha256": hashlib.sha256(ckpt_bytes).hexdigest(),
        },
        "config.yaml": {
            "bytes": len(cfg_bytes),
            "sha256": hashlib.sha256(cfg_bytes).hexdigest(),
        },
    }

    ok_res = attest.verify_weight_files(tmp_path, expected=expected, check_hash=True)
    assert ok_res["ok"] is True
    assert ok_res["files"]["checkpoint.ckpt"]["read_only"] is True
    assert ok_res["files"]["checkpoint.ckpt"]["sha256_ok"] is True

    fast_res = attest.verify_weight_files(tmp_path, expected=expected, check_hash=False)
    assert fast_res["ok"] is True
    assert fast_res["files"]["checkpoint.ckpt"]["sha256_ok"] is None

    # Corrupt one byte preserving length
    (tmp_path / "config.yaml").chmod(0o644)
    (tmp_path / "config.yaml").write_bytes(b"score_model: []\n"[: len(cfg_bytes)])
    bad_res = attest.verify_weight_files(tmp_path, expected=expected, check_hash=True)
    assert bad_res["ok"] is False
    assert bad_res["files"]["config.yaml"]["sha256_ok"] is False

    # Missing file
    (tmp_path / "config.yaml").unlink()
    missing_res = attest.verify_weight_files(tmp_path, expected=expected, check_hash=True)
    assert missing_res["ok"] is False
    assert missing_res["files"]["config.yaml"]["error"] == "file_missing"


def test_attest_physicality_and_smoke_output_validation(tmp_path):
    attest = _load_attest_module()

    (tmp_path / "topology.cif").write_text("data_test\n", encoding="utf-8")
    (tmp_path / "samples.xtc").write_bytes(b"xtc-bytes")
    (tmp_path / "system.yaml").write_text("entities: []\n", encoding="utf-8")
    (tmp_path / "physicality.json").write_text(
        json.dumps(
            [
                {"frame": 0, "status": "passed", "reason": None},
                {"frame": 1, "status": "rejected", "reason": "bad_bonds_sidechain"},
            ]
        ),
        encoding="utf-8",
    )

    out = attest.validate_smoke_outputs(tmp_path, expected_frames=2)
    assert out["ok"] is True
    assert out["physicality"]["frame_count"] == 2
    assert out["physicality"]["status_counts"] == {"passed": 1, "rejected": 1, "not_checked": 0}

    mismatch = attest.validate_smoke_outputs(tmp_path, expected_frames=3)
    assert mismatch["ok"] is False
    assert any("frame_count" in err for err in mismatch["errors"])

    (tmp_path / "physicality.json").write_text(
        json.dumps([{"frame": 0, "status": "bogus", "reason": None}]),
        encoding="utf-8",
    )
    bad_status = attest.validate_smoke_outputs(tmp_path, expected_frames=1)
    assert bad_status["ok"] is False
    assert any("invalid status" in err for err in bad_status["errors"])


def test_attest_cli_json_offline_mock_and_evaluation(tmp_path, monkeypatch, capsys):
    attest = _load_attest_module()

    prov = _valid_provenance()
    prov_path = tmp_path / "BUILD_PROVENANCE.json"
    prov_path.write_text(json.dumps(prov), encoding="utf-8")

    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    runtime_info = {
        "python_version": "3.12.3",
        "python_executable": "/opt/venv/bin/python",
        "bioemu2_version": "0.1.0rc0",
        "bioemu2_file": "/opt/venv/lib/python3.12/site-packages/bioemu2/__init__.py",
        "torch_version": "2.13.0+cu129",
        "torch_cuda_version": "12.9",
        "cudnn_version": 92000,
        "cuda_is_built": True,
        "raw_arch_flags": "sm_75 sm_80 sm_86 sm_90 sm_100 sm_120",
        "arch_list": ["sm_75", "sm_80", "sm_86", "sm_90", "sm_100", "sm_120"],
        "arch_coverage": attest.check_arch_coverage("sm_75 sm_80 sm_86 sm_90 sm_100 sm_120"),
        "has_cueq": True,
        "packages": prov["packages"],
        "forbidden_packages_found": [],
        "triton_jit_prerequisites": {"ok": True, "python_h": "/usr/include/python3.12/Python.h", "python_h_exists": True, "gcc": "/usr/bin/gcc"},
        "provenance_path": str(prov_path),
    }
    monkeypatch.setattr(
        attest,
        "collect_runtime_info",
        lambda path: (runtime_info, prov, attest.validate_build_provenance(prov)),
    )

    out_json = tmp_path / "attestation.json"
    rc = attest.main(["--json", "--skip-gpu", "--provenance-path", str(prov_path), "--output", str(out_json)])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["failures"] == []
    assert json.loads(out_json.read_text(encoding="utf-8"))["ok"] is True

    # Without --nv (has_cueq=False), CPU-only --skip-gpu passes while require_gpu fails.
    runtime_no_driver = dict(runtime_info, has_cueq=False)
    ok_cpu, cpu_failures = attest.evaluate_attestation(
        {
            "build_provenance_check": attest.validate_build_provenance(prov),
            "offline_env": attest.check_offline_env({"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}),
            "runtime": runtime_no_driver,
            "gpu_cueq_smoke": {"ok": True},
        },
        require_gpu=False,
    )
    assert ok_cpu is True and cpu_failures == []
    ok_gpu, gpu_failures = attest.evaluate_attestation(
        {
            "build_provenance_check": attest.validate_build_provenance(prov),
            "offline_env": attest.check_offline_env({"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}),
            "runtime": runtime_no_driver,
            "gpu_cueq_smoke": {"ok": True},
        },
        require_gpu=True,
    )
    assert ok_gpu is False and any("HAS_CUEQ" in msg for msg in gpu_failures)

    # Missing HF_HUB_OFFLINE causes non-zero exit
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    rc_fail = attest.main(["--json", "--skip-gpu", "--provenance-path", str(prov_path)])
    assert rc_fail == 2
    payload_fail = json.loads(capsys.readouterr().out)
    assert payload_fail["ok"] is False
    assert any("offline_env" in msg for msg in payload_fail["failures"])


def test_smoke_target_sequences_are_valid_standard_proteins():
    attest = _load_attest_module()
    standard_aa = re.compile(r"^[ACDEFGHIKLMNPQRSTVWY]+$")
    ubq = attest.SMOKE_TARGETS["1ubq_76"]["sequence"]
    tim = attest.SMOKE_TARGETS["tim_247"]["sequence"]
    assert len(ubq) == 76 and standard_aa.fullmatch(ubq)
    assert 240 <= len(tim) <= 260 and standard_aa.fullmatch(tim)


def test_finalize_bioemu2_bootstraps_from_bms_code_root_when_staged(tmp_path):
    """Staged preflight copies of finalize_bioemu2_conformational_mapping.py must resolve BMS_CODE_ROOT."""
    import os
    import shutil
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parents[1]
    staged = tmp_path / "execution-snapshot" / "bms-wrapper" / "finalize_bioemu2_conformational_mapping.py"
    staged.parent.mkdir(parents=True)
    shutil.copyfile(repo_root / "scripts" / "finalize_bioemu2_conformational_mapping.py", staged)

    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["BMS_CODE_ROOT"] = str(repo_root)
    proc = subprocess.run(
        [sys.executable, str(staged), "--help"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "--native-root" in proc.stdout


def test_cf_bioemu2_pdb_to_canonical_mmcif_passes_cm_structure_normalizer(tmp_path):
    """cf-bioemu2 PDB frames converted to canonical mmCIF must pass strict CM normalizer + snapshot binding."""
    import importlib.util
    import sys

    repo_root = Path(__file__).resolve().parents[1]
    api_root = str(repo_root / "platform" / "api")
    if api_root not in sys.path:
        sys.path.insert(0, api_root)

    spec = importlib.util.spec_from_file_location(
        "run_cf_bioemu2_adapter",
        repo_root / "scripts" / "run_cf_bioemu2_adapter.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    from services.conformational_mapping.frustratometer_adapter import bind_cm_candidate_snapshot_bytes
    from services.conformational_mapping.structure_normalizer import normalize_conformational_mapping_structure

    # Minimal 2-residue valid PDB matching cf-bioemu2 output format
    pdb_path = tmp_path / "cf_bioemu2.pdb"
    pdb_path.write_text(
        "REMARK   1 BioEmu2 (bioemu2-preview)\n"
        "ATOM      1  N   MET A   1       0.000   0.000   0.000  1.00  0.00           N\n"
        "ATOM      2  CA  MET A   1       1.458   0.000   0.000  1.00  0.00           C\n"
        "ATOM      3  C   MET A   1       2.009   1.420   0.000  1.00  0.00           C\n"
        "ATOM      4  O   MET A   1       1.251   2.390   0.000  1.00  0.00           O\n"
        "ATOM      5  N   GLY A   2       3.320   1.550   0.000  1.00  0.00           N\n"
        "ATOM      6  CA  GLY A   2       3.960   2.860   0.000  1.00  0.00           C\n"
        "ATOM      7  C   GLY A   2       5.470   2.780   0.000  1.00  0.00           C\n"
        "ATOM      8  O   GLY A   2       6.050   1.700   0.000  1.00  0.00           O\n"
        "TER\nEND\n",
        encoding="utf-8",
    )
    snapshot = {
        "schema_name": "cm_complex_snapshot",
        "schema_version": 1,
        "target_id": "TEST2",
        "target_order": 0,
        "original_source_path": "registered_import/structures/test.cif",
        "original_source_sha256": "0" * 64,
        "normalized_source_sha256": "1" * 64,
        "admission": {"atom_count": 8, "conversion_omissions": [], "token_count": 2, "token_limit": 20000},
        "entities": [
            {
                "source_entity_id": "1",
                "entity_type": "protein",
                "sequence": "MG",
                "count": 1,
                "ordered_instance_ids": ["A"],
            }
        ],
        "bonds": [],
        "unsupported_fields": [],
        "instance_mappings": [
            {
                "candidate_id": "cm_imp_test2",
                "source_entity_id": "1",
                "source_instance_id": "A",
                "runtime_target_id": "TEST2",
                "runtime_entity_id": "1",
                "runtime_instance_id": "A",
                "runtime_order": 0,
                "output_entity_id": "1",
                "output_label_asym_id": "A",
                "output_auth_asym_id": "A",
                "output_entity_order": 0,
            }
        ],
    }

    chain_output_map, entity_type_by_asym = mod._build_snapshot_output_context(
        snapshot, bioemu2_settings={"mode": "structure", "num_steps": 20, "batch_size": 1}
    )
    cif_path = mod._write_canonical_mmcif_from_cf_pdb(
        pdb_path,
        tmp_path / "cf_bioemu2.cif",
        chain_output_map=chain_output_map,
        entity_type_by_asym=entity_type_by_asym,
        block_name="test2_s42_i0",
    )
    assert cif_path.is_file()

    bound = bind_cm_candidate_snapshot_bytes(
        snapshot,
        candidate_id="cm_be2_test2_sample0",
        source_bytes=cif_path.read_bytes(),
        source_suffix=cif_path.suffix,
        source_relative_path="native/runs/test2/seed_42/cf_bioemu2.cif",
    )
    smap = normalize_conformational_mapping_structure(
        input_path=cif_path,
        output_pdb_path=tmp_path / "normalized.pdb",
        map_path=tmp_path / "cm_structure_map_v1.json",
        target_id="TEST2",
        candidate_id="cm_be2_test2_sample0",
        complex_snapshot=bound,
    )
    assert smap["source_format"] == "mmcif"
    assert len(smap["rows"]) == 2
