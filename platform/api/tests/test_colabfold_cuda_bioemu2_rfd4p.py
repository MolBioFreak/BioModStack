"""Tests for colabfold-cuda BioEmu2 (Step 5B), RFD4-Proteina (Step 6A), and CM attestations."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import uuid
import pytest
from fastapi import HTTPException

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from services.colabfold_cuda_policy import (  # noqa: E402
    COLABFOLD_CUDA_COMMIT,
    COLABFOLD_CUDA_CPP_COMMIT,
)
from services.conformational_mapping import bioemu2 as cm_bioemu2  # noqa: E402
from services.conformational_mapping import opendde as cm_opendde  # noqa: E402
from services.conformational_mapping import protenix as cm_protenix  # noqa: E402
from services.conformational_mapping import submission as cm_submission  # noqa: E402
from services.conformational_mapping.bioemu2_contract import BIOEMU2_BACKEND, BIOEMU2_MODEL_ID  # noqa: E402
from services.conformational_mapping.contracts import canonical_sha256  # noqa: E402
from services import rfd4_proteina_results  # noqa: E402


def _load_script(name: str):
    path = SCRIPTS_DIR / name
    spec = importlib.util.spec_from_file_location(f"test_mod_{path.stem}", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _valid_cf_provenance() -> dict:
    return {
        "schema": "bms.colabfold_cuda.build_provenance.v1",
        "upstream_repo": "https://github.com/sokrypton/colabfold-cuda",
        "upstream_commit": COLABFOLD_CUDA_COMMIT,
        "cpp_submodule_commit": COLABFOLD_CUDA_CPP_COMMIT,
        "upstream_modified": False,
        "cuda_archs": ["sm_75", "sm_80", "sm_86", "sm_89", "sm_90a", "sm_120"],
        "ports": ["cf-af3", "cf-ef2", "cf-bioemu2", "cf-rfd4p"],
        "featurisers": ["af3-featurise", "ef2-featurise", "bioemu2-featurise", "rfd4p-featurise", "fetch-weights"],
        "nvcc_version": "Build cuda_12.9",
        "binary_sha256": {
            "cf-af3": "1" * 64,
            "cf-bioemu2": "2" * 64,
            "cf-ef2": "3" * 64,
            "cf-rfd4p": "4" * 64,
            "featurise": "5" * 64,
            "rfd4p-featurise": "6" * 64,
        },
    }


def _sample_pdb_text(offset_x: float = 0.0) -> str:
    return (
        "REMARK   1 BioEmu2 (bioemu2-preview): no confidence head\n"
        f"ATOM      1  N   MET A   1    {1.0 + offset_x:8.3f}   0.000   0.000  1.00  0.00           N\n"
        f"ATOM      2  CA  MET A   1    {2.0 + offset_x:8.3f}   0.000   0.000  1.00  0.00           C\n"
        f"ATOM      3  N   ALA A   2    {3.0 + offset_x:8.3f}   1.000   0.000  1.00  0.00           N\n"
        f"ATOM      4  CA  ALA A   2    {4.0 + offset_x:8.3f}   1.000   0.000  1.00  0.00           C\n"
        f"ATOM      5  N   GLY A   3    {5.0 + offset_x:8.3f}   0.000   1.000  1.00  0.00           N\n"
        f"ATOM      6  CA  GLY A   3    {6.0 + offset_x:8.3f}   0.000   1.000  1.00  0.00           C\n"
        "END\n"
    )


def _sample_mmcif_text(chain: str = "A", res_codes: tuple[str, ...] = ("MET", "ALA", "GLY")) -> str:
    lines = [
        "data_test_model",
        "#",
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
        "_atom_site.auth_seq_id",
        "_atom_site.auth_comp_id",
        "_atom_site.auth_asym_id",
        "_atom_site.auth_atom_id",
        "_atom_site.B_iso_or_equiv",
        "_atom_site.occupancy",
        "_atom_site.Cartn_x",
        "_atom_site.Cartn_y",
        "_atom_site.Cartn_z",
        "_atom_site.pdbx_PDB_model_num",
    ]
    atom_id = 1
    for res_idx, comp in enumerate(res_codes, start=1):
        lines.append(
            f"ATOM {atom_id} N N . {comp} {chain} 1 {res_idx} . {res_idx} {comp} {chain} N 90.0 1.0 {res_idx * 1.5:.3f} 0.000 0.000 1"
        )
        atom_id += 1
        lines.append(
            f"ATOM {atom_id} C CA . {comp} {chain} 1 {res_idx} . {res_idx} {comp} {chain} CA 90.0 1.0 {res_idx * 1.5 + 0.5:.3f} 1.000 0.000 1"
        )
        atom_id += 1
    lines.append("#")
    return "\n".join(lines) + "\n"


def _sample_snapshot(target_id: str = "target_pep", seq: str = "MAG") -> dict:
    return {
        "schema_name": "cm_complex_snapshot",
        "schema_version": 1,
        "target_id": target_id,
        "source_format": "mmcif",
        "source_sha256": "a" * 64,
        "entities": [
            {
                "source_entity_id": "1",
                "entity_type": "protein",
                "sequence": seq,
                "count": 1,
                "ordered_instance_ids": ["A"],
                "modifications": [],
            }
        ],
        "bonds": [],
        "instance_mappings": [
            {
                "source_entity_id": "1",
                "source_instance_id": "A",
                "output_entity_id": "1",
                "output_label_asym_id": "A",
                "output_auth_asym_id": "A",
            }
        ],
    }


def _stage_cf_weights(tmp_path: Path, model_key: str, subdir: str, blob_name: str) -> tuple[Path, Path, str]:
    weights_root = tmp_path / "weights"
    cf_dir = weights_root / "colabfold_cuda" / subdir
    cf_dir.mkdir(parents=True, exist_ok=True)
    blob = cf_dir / blob_name
    payload = f"fake-cf-blob-{model_key}".encode("utf-8")
    blob.write_bytes(payload)
    raw_dir = Path(f"{blob}.raw")
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / "done").write_text("ok\n", encoding="utf-8")
    return weights_root, blob, hashlib.sha256(payload).hexdigest()


# =====================================================================
# 1. submission.py colabfold_cuda runtime_registry & retry sealing
# =====================================================================


def test_submission_runtime_registry_colabfold_cuda_all_three_backends(tmp_path: Path, monkeypatch) -> None:
    container_dir = tmp_path / "containers"
    container_dir.mkdir()
    cf_sif = container_dir / "colabfold_cuda.sif"
    cf_sif.write_bytes(b"fake-colabfold-cuda-sif")
    cf_sif_sha = hashlib.sha256(cf_sif.read_bytes()).hexdigest()

    weights_root, _, bio_sha = _stage_cf_weights(tmp_path, "bioemu2", "af3am-bioemu2", "bioemu2.int8.bin.zst")
    _, _, ptx_sha = _stage_cf_weights(tmp_path, "protenix2", "af3am-protenix2", "protenix2.int8.bin.zst")
    _, _, od_sha = _stage_cf_weights(tmp_path, "opendde_v2", "af3am-opendde_v2", "opendde_v2.int8.bin.zst")

    monkeypatch.setattr(cm_submission, "get_container_dir", lambda: container_dir)
    monkeypatch.setattr(cm_submission, "get_weights_root", lambda: weights_root)
    monkeypatch.setenv("BMS_COLABFOLD_CUDA_CONTAINER_PATH", str(cf_sif))

    # BioEmu2 with physicality_filter_mode="no_filter" -> colabfold_cuda (no PyTorch .ckpt needed!)
    bio_req = {"backend": BIOEMU2_BACKEND, "bioemu2": {"physicality_filter_mode": "no_filter"}}
    bio_reg = cm_submission.runtime_registry(BIOEMU2_BACKEND, run_frustratometer=False, request_payload=bio_req)
    assert bio_reg["runtime_backend"] == "colabfold_cuda"
    assert bio_reg["container_digest"] == f"sha256:{cf_sif_sha}"
    assert bio_reg["checkpoint_sha256"] == bio_sha
    assert bio_reg["checkpoint_relative_path"] == "af3am-bioemu2/bioemu2.int8.bin.zst"
    assert bio_reg["backend_commit"] == COLABFOLD_CUDA_COMMIT

    # BioEmu2 with physicality_filter_mode="high_quality" -> falls back to PyTorch (503 since PyTorch SIF absent)
    bio_phys_req = {"backend": BIOEMU2_BACKEND, "bioemu2": {"physicality_filter_mode": "high_quality"}}
    with pytest.raises(HTTPException) as exc:
        cm_submission.runtime_registry(BIOEMU2_BACKEND, run_frustratometer=False, request_payload=bio_phys_req)
    assert exc.value.status_code == 503

    # Protenix unconstrained -> colabfold_cuda (no PyTorch .pt needed!)
    ptx_req = {"backend": "protenix_v2_ensemble", "feature_policy": {"templates_enabled": False}}
    ptx_reg = cm_submission.runtime_registry("protenix_v2_ensemble", run_frustratometer=False, request_payload=ptx_req)
    assert ptx_reg["runtime_backend"] == "colabfold_cuda"
    assert ptx_reg["checkpoint_sha256"] == ptx_sha
    assert ptx_reg["checkpoint_relative_path"] == "af3am-protenix2/protenix2.int8.bin.zst"

    # Protenix with templates_enabled=True -> falls back to PyTorch
    with pytest.raises(HTTPException) as exc:
        cm_submission.runtime_registry(
            "protenix_v2_ensemble",
            run_frustratometer=False,
            request_payload={"backend": "protenix_v2_ensemble", "feature_policy": {"templates_enabled": True}},
        )
    assert exc.value.status_code == 503

    # OpenDDE v2 cp_size=1 -> colabfold_cuda
    od_req = {"backend": "opendde_v2_ensemble", "opendde": {"cp_size": 1, "checkpoint": "opendde_v2"}}
    od_reg = cm_submission.runtime_registry("opendde_v2_ensemble", run_frustratometer=False, request_payload=od_req)
    assert od_reg["runtime_backend"] == "colabfold_cuda"
    assert od_reg["checkpoint_sha256"] == od_sha
    assert od_reg["checkpoint_relative_path"] == "af3am-opendde_v2/opendde_v2.int8.bin.zst"
    assert od_reg["weights_license"] == "OpenDDE-v2 Community License"

    # OpenDDE v2 cp_size=2 -> falls back to PyTorch
    with pytest.raises(HTTPException) as exc:
        cm_submission.runtime_registry(
            "opendde_v2_ensemble",
            run_frustratometer=False,
            request_payload={"backend": "opendde_v2_ensemble", "opendde": {"cp_size": 2}},
        )
    assert exc.value.status_code == 503

    # seal_cm_submission_runtime_and_retry_authority reads cm_request_v1.json and seals registry
    seal_root = tmp_path / "seal_root"
    seal_root.mkdir()
    (seal_root / "cm_request_v1.json").write_text(json.dumps(bio_req), encoding="utf-8")
    (seal_root / "cm_complex_snapshots_v1.json").write_text(json.dumps([_sample_snapshot()]), encoding="utf-8")
    reg_out, retry_auth = cm_submission.seal_cm_submission_runtime_and_retry_authority(
        root=seal_root,
        backend=BIOEMU2_BACKEND,
        run_frustratometer=False,
    )
    assert reg_out["runtime_backend"] == "colabfold_cuda"
    assert "cm_runtime_registry_v1.json" in retry_auth["files"]


# =====================================================================
# 2. BioEmu2 colabfold-cuda adapter + bioemu2.py finalization
# =====================================================================


def test_bioemu2_cf_a3m_sanitization_ephemeral_only() -> None:
    adapter = _load_script("run_cf_bioemu2_adapter.py")
    raw = ">\nM.A..G\x00\n>hit_1\nM-A.G\x00\n"
    cleaned = adapter.sanitize_a3m_text(raw)
    assert "\x00" not in cleaned
    assert "." not in cleaned
    assert ">seq_0\nMAG\n>hit_1\nM-AG\n" == cleaned


def _make_fake_bioemu2_bins(bin_dir: Path) -> tuple[Path, Path]:
    bin_dir.mkdir(parents=True, exist_ok=True)
    feat = bin_dir / "bioemu2-featurise"
    feat.write_text(
        """#!/usr/bin/env python3
import json, pathlib, sys
work = pathlib.Path(sys.argv[1])
work.mkdir(parents=True, exist_ok=True)
assert "--no-weights" in sys.argv, f"missing --no-weights: {sys.argv}"
(work / "argv.json").write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
""",
        encoding="utf-8",
    )
    feat.chmod(0o755)

    cf = bin_dir / "cf-bioemu2"
    cf.write_text(
        """#!/usr/bin/env python3
import json, pathlib, sys
args = sys.argv[1:]
work = pathlib.Path(args[0])
feat_argv = json.loads((work / "argv.json").read_text(encoding="utf-8"))
assert not any(a.startswith("--mode=") for a in args), f"direct mode must not pass --mode: {args}"
samples = int([a.split("=", 1)[1] for a in args if a.startswith("--samples=")][0])
out_pdb = pathlib.Path([a.split("=", 1)[1] for a in args if a.startswith("--out=")][0])
prop_steps = 1
for fa in feat_argv:
    if fa.startswith("--propagation-steps="):
        prop_steps = int(fa.split("=", 1)[1])
total = samples * prop_steps
for i in range(total):
    p = out_pdb if i == 0 else out_pdb.with_name(f"{out_pdb.stem}_sample-{i}{out_pdb.suffix}")
    dx = float(i + 1) * 0.25
    p.write_text(
        "REMARK   1 BioEmu2 (bioemu2-preview): no confidence head\\n"
        f"ATOM      1  N   MET A   1    {1.0 + dx:8.3f}   0.000   0.000  1.00  0.00           N\\n"
        f"ATOM      2  CA  MET A   1    {2.0 + dx:8.3f}   0.000   0.000  1.00  0.00           C\\n"
        f"ATOM      3  N   ALA A   2    {3.0 + dx:8.3f}   1.000   0.000  1.00  0.00           N\\n"
        f"ATOM      4  CA  ALA A   2    {4.0 + dx:8.3f}   1.000   0.000  1.00  0.00           C\\n"
        f"ATOM      5  N   GLY A   3    {5.0 + dx:8.3f}   0.000   1.000  1.00  0.00           N\\n"
        f"ATOM      6  CA  GLY A   3    {6.0 + dx:8.3f}   0.000   1.000  1.00  0.00           C\\n"
        "END\\n",
        encoding="utf-8",
    )
out_pdb.with_name(f"{out_pdb.stem}_confidences.json").write_text('{"contact_probs": [[1.0]]}', encoding="utf-8")
out_pdb.with_name(f"{out_pdb.stem}_summary_confidences.json").write_text('{"ptm": null}', encoding="utf-8")
""",
        encoding="utf-8",
    )
    cf.chmod(0o755)
    return feat, cf


@pytest.mark.parametrize("mode_kind", ["equilibrium", "rollout"])
def test_bioemu2_cf_adapter_and_finalizer_end_to_end(tmp_path: Path, mode_kind: str) -> None:
    adapter = _load_script("run_cf_bioemu2_adapter.py")
    weights_root, _blob, blob_sha = _stage_cf_weights(tmp_path, "bioemu2", "af3am-bioemu2", "bioemu2.int8.bin.zst")
    cf_weights_dir = weights_root / "colabfold_cuda"
    prov_path = tmp_path / "BUILD_PROVENANCE.json"
    prov_path.write_text(json.dumps(_valid_cf_provenance()), encoding="utf-8")

    preflight = tmp_path / "preflight"
    req_dir = preflight / "request"
    req_dir.mkdir(parents=True)
    req_id = str(uuid.uuid4())
    snapshot = _sample_snapshot()
    snapshots = [snapshot]

    bio_cfg: dict = {
        "mode": "equilibrium",
        "sampler_preset": "default",
        "num_steps": 20,
        "physicality_filter_mode": "no_filter",
        "compute_pairwise_rmsd": True,
        "contacts": [
            {"chain_a": "A", "residue_a": 1, "chain_b": "A", "residue_b": 3, "max_distance_angstrom": 10.0}
        ],
    }
    x0_summary = None
    if mode_kind == "rollout":
        x0_src = req_dir / "registered" / "x0_0.cif"
        x0_src.parent.mkdir(parents=True, exist_ok=True)
        x0_bytes = _sample_mmcif_text().encode("utf-8")
        x0_src.write_bytes(x0_bytes)
        x0_sha = hashlib.sha256(x0_bytes).hexdigest()
        bio_cfg["sampling_kind"] = "propagation"
        bio_cfg["propagation"] = {
            "propagation_mode": "rollout",
            "lag_time_ns": 1.0,
            "rollout_steps": 2,
            "x0_sources": [
                {
                    "x0_index": 0,
                    "source_id": "src-x0",
                    "staged_path": "registered/x0_0.cif",
                    "content_sha256": x0_sha,
                    "x0_candidate_id": None,
                    "x0_source_request_id": None,
                    "label": "x0_init",
                }
            ],
        }
        staged_x0 = cm_bioemu2.stage_bioemu2_x0_sources(req_dir, bio_cfg, out_dir=preflight)
        assert staged_x0 is not None
        x0_doc, x0_summary = staged_x0
        (preflight / "x0_plan.json").write_text(json.dumps(x0_doc), encoding="utf-8")

    request = {
        "schema_name": "cm_request",
        "schema_version": 1,
        "request_id": req_id,
        "request_sha256": "b" * 64,
        "backend": BIOEMU2_BACKEND,
        "targets": [{"target_id": "target_pep", "target_order": 0}],
        "ordered_seeds": [42],
        "samples_per_seed": 2,
        "feature_policy": {"mode": "features_disabled_control_v1", "protein_msa_enabled": False, "templates_enabled": False, "rna_msa_enabled": False},
        "bioemu2": bio_cfg,
    }
    (req_dir / "cm_request_v1.json").write_text(json.dumps(request), encoding="utf-8")
    (req_dir / "cm_complex_snapshots_v1.json").write_text(json.dumps(snapshots), encoding="utf-8")

    cm_bioemu2.prepare_bioemu2_execution_snapshot(
        weights_root=cf_weights_dir,
        runner_script=SCRIPTS_DIR / "run_cf_bioemu2_adapter.py",
        runtime_root=preflight / "execution-snapshot",
        receipt_path=preflight / "cm_bioemu2_execution_snapshot_v1.json",
        expected_checkpoint_sha256=blob_sha,
        x0_plan=x0_summary,
        runtime_backend="colabfold_cuda",
    )

    feat_bin, cf_bin = _make_fake_bioemu2_bins(tmp_path / "fake_bin")
    native_out = tmp_path / "native_bioemu2"
    att = adapter.run_cf_bioemu2_conformational_mapping(
        preflight_dir=preflight,
        cf_weights_root=cf_weights_dir,
        out_dir=native_out,
        provenance_path=prov_path,
        featurise_bin=str(feat_bin),
        cf_bioemu2_bin=str(cf_bin),
    )
    assert att["runtime_backend"] == "colabfold_cuda"
    assert att["backend_commit"] == COLABFOLD_CUDA_COMMIT
    # Confirm no samples.xtc or physicality.json was required or fabricated
    assert not list(native_out.rglob("samples.xtc"))
    assert not list(native_out.rglob("physicality.json"))

    canonical_out = tmp_path / "canonical_bioemu2"
    native_manifest, ensemble_manifest = cm_bioemu2.finalize_bioemu2_ensemble(
        request, snapshots, native_out, canonical_out, att
    )
    expected_count = 2 if mode_kind == "equilibrium" else 6  # 2 trajectories x (step 0 + 2 steps)
    assert len(ensemble_manifest["candidates"]) == expected_count
    assert ensemble_manifest["terminal_status"] == "complete"
    pdb_files = [f for f in native_manifest["files"] if f["media_type"] == "chemical/x-pdb"]
    assert len(pdb_files) >= (2 if mode_kind == "equilibrium" else 4)
    if mode_kind == "rollout":
        assert (native_out / "bioemu2_rollout_rmsd_v1.json").is_file()

    # Tampered BUILD_PROVENANCE (upstream_modified=True) must fail closed
    tampered = dict(att)
    tampered["build_provenance"] = {**att["build_provenance"], "upstream_modified": True}
    tampered_body = {k: v for k, v in tampered.items() if k != "attestation_sha256"}
    tampered["attestation_sha256"] = canonical_sha256(tampered_body)
    with pytest.raises(cm_bioemu2.BioEmu2MappingError, match="upstream_modified=False"):
        cm_bioemu2.finalize_bioemu2_ensemble(request, snapshots, native_out, tmp_path / "canon_bad", tampered)


# =====================================================================
# 3. Protenix & OpenDDE colabfold_cuda CM attestation + finalization
# =====================================================================


def _make_fake_cf_af3(bin_dir: Path) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    cf = bin_dir / "cf-af3"
    cf.write_text(
        f"""#!/usr/bin/env python3
import pathlib, sys
args = sys.argv[1:]
samples = int([a.split("=", 1)[1] for a in args if a.startswith("--samples=")][0])
out_cif = pathlib.Path([a.split("=", 1)[1] for a in args if a.startswith("--out=")][0])
cif_text = {_sample_mmcif_text()!r}
for k in range(samples):
    if samples == 1:
        p_cif = out_cif
        p_sum = out_cif.with_name(f"{{out_cif.stem}}_summary_confidences.json")
        p_full = out_cif.with_name(f"{{out_cif.stem}}_confidences.json")
    else:
        p_cif = out_cif.with_name(f"{{out_cif.stem}}_sample{{k}}.cif")
        p_sum = out_cif.with_name(f"{{out_cif.stem}}_sample{{k}}_summary_confidences.json")
        p_full = out_cif.with_name(f"{{out_cif.stem}}_sample{{k}}_confidences.json")
    p_cif.write_text(cif_text, encoding="utf-8")
    p_sum.write_text('{{"ptm": 0.75, "iptm": 0.0, "ranking_score": 0.5}}', encoding="utf-8")
    p_full.write_text('{{"atom_plddts": [90.0, 90.0]}}', encoding="utf-8")
""",
        encoding="utf-8",
    )
    cf.chmod(0o755)
    return cf


def test_protenix_and_opendde_cf_cm_attestation_and_finalization(tmp_path: Path) -> None:
    cf_af3 = _make_fake_cf_af3(tmp_path / "cf_bin")
    sif = tmp_path / "colabfold_cuda.sif"
    sif.write_bytes(b"fake-cf-sif")
    sif_sha = hashlib.sha256(sif.read_bytes()).hexdigest()
    img_receipt = tmp_path / "runtime-image-receipt.json"
    img_receipt.write_text(
        json.dumps(
            {
                "schema_name": "cm_runtime_image_receipt",
                "schema_version": 1,
                "status": "verified_immutable_snapshot",
                "observed_source": {"sha256": sif_sha},
                "verified_snapshot": {"sha256": sif_sha, "bytes": sif.stat().st_size},
            }
        ),
        encoding="utf-8",
    )
    prov = _valid_cf_provenance()
    snapshots = [_sample_snapshot()]
    req_id = str(uuid.uuid4())

    # --- Protenix v2 colabfold_cuda ---
    w_ptx, blob_ptx, sha_ptx = _stage_cf_weights(tmp_path / "p", "protenix2", "af3am-protenix2", "protenix2.int8.bin.zst")
    ptx_reg = {
        "runtime_backend": "colabfold_cuda",
        "container_digest": f"sha256:{sif_sha}",
        "checkpoint_sha256": sha_ptx,
        "checkpoint_relative_path": "af3am-protenix2/protenix2.int8.bin.zst",
        "backend_version": "protenix-v2",
        "model_id": "protenix-v2",
    }
    ptx_reg_path = tmp_path / "p" / "reg.json"
    ptx_reg_path.write_text(json.dumps(ptx_reg), encoding="utf-8")
    ptx_exec_receipt = tmp_path / "p" / "exec-receipt.json"
    cm_protenix.prepare_colabfold_cuda_execution_snapshot(
        registry_path=ptx_reg_path,
        weights_root=w_ptx / "colabfold_cuda",
        wrapper=SCRIPTS_DIR / "finalize_protenix_conformational_mapping.py",
        runtime_root=tmp_path / "p" / "exec-snap",
        receipt_path=ptx_exec_receipt,
    )
    ptx_req = {
        "schema_name": "cm_request",
        "schema_version": 1,
        "request_id": req_id,
        "request_sha256": "c" * 64,
        "backend": "protenix_v2_ensemble",
        "targets": [{"target_id": "target_pep", "target_order": 0}],
        "ordered_seeds": [7],
        "samples_per_seed": 2,
        "feature_policy": {"mode": "features_disabled_control_v1", "protein_msa_enabled": False, "templates_enabled": False, "rna_msa_enabled": False},
        "runtime_policy": {"use_default_params": False, "n_cycle": 3, "n_step": 20},
    }
    ptx_bundle = cm_protenix.build_protenix_runtime_bundle(ptx_req, snapshots)
    ptx_native = tmp_path / "p" / "native_protenix"
    (ptx_native / "runtime").mkdir(parents=True)
    ptx_in = tmp_path / "p" / "in.json"
    ptx_in.write_text(json.dumps(ptx_bundle["input"]), encoding="utf-8")
    cm_protenix.run_colabfold_cuda_protenix_ensemble(
        request=ptx_req,
        input_json_path=ptx_in,
        native_root=ptx_native,
        cf_weights_dir=w_ptx / "colabfold_cuda",
        cf_af3_bin=str(cf_af3),
    )
    for rel, content in {
        "runtime/input.json": ptx_bundle["input"],
        "runtime/feature-policy.json": ptx_req["feature_policy"],
        "runtime/config.json": ptx_req["runtime_policy"],
        "runtime/composition-audit.json": ptx_bundle["composition_audits"],
        "runtime/coordinate-context.json": ptx_bundle["coordinate_context"],
        "runtime/preprocessing-record.json": {"kind": "preprocessing"},
        "runtime/msa-record.json": {"kind": "msa_features"},
        "runtime/template-record.json": {"kind": "template_features"},
    }.items():
        (ptx_native / rel).write_text(json.dumps(content), encoding="utf-8")
    (ptx_native / "runtime/process.log").write_text("ok\n", encoding="utf-8")
    (ptx_native / "runtime/runtime-image-receipt.json").write_bytes(img_receipt.read_bytes())
    (ptx_native / "runtime/execution-snapshot-receipt.json").write_bytes(ptx_exec_receipt.read_bytes())

    ptx_globals = [
        {"semantic_role": role, "relative_path": rel}
        for role, rel in (
            ("runtime_input", "runtime/input.json"),
            ("feature_policy", "runtime/feature-policy.json"),
            ("log", "runtime/process.log"),
            ("runtime_config", "runtime/config.json"),
            ("composition_audit", "runtime/composition-audit.json"),
            ("coordinate_ledger", "cm_protenix_coordinate_ledger_v1.jsonl"),
            ("coordinate_context", "runtime/coordinate-context.json"),
            ("preprocessing_record", "runtime/preprocessing-record.json"),
            ("msa_record", "runtime/msa-record.json"),
            ("template_record", "runtime/template-record.json"),
            ("runtime_attestation", "runtime/protenix-runtime-attestation.json"),
            ("runtime_image_receipt", "runtime/runtime-image-receipt.json"),
            ("execution_snapshot_receipt", "runtime/execution-snapshot-receipt.json"),
        )
    ]
    ptx_att = cm_protenix.build_colabfold_cuda_protenix_runtime_attestation(
        registry=ptx_reg,
        image_receipt_path=img_receipt,
        runtime_image=sif,
        checkpoint=blob_ptx,
        build_provenance=prov,
        wrapper=tmp_path / "p" / "exec-snap" / "bms-wrapper" / "finalize_protenix_conformational_mapping.py",
        execution_receipt_path=ptx_exec_receipt,
        command=["cf-af3", "--model=protenix2"],
        global_artifacts=ptx_globals,
        started_at="2026-12-09T00:00:00Z",
    )
    (ptx_native / "runtime/protenix-runtime-attestation.json").write_text(json.dumps(ptx_att), encoding="utf-8")
    _ptx_nat, ptx_ens = cm_protenix.finalize_protenix(ptx_req, snapshots, ptx_native, tmp_path / "p" / "canon", ptx_att)
    assert len(ptx_ens["candidates"]) == 2
    assert ptx_ens["resume_descriptor"]["backend_commit"] == COLABFOLD_CUDA_COMMIT

    # Tampered upstream_commit must fail closed
    with pytest.raises(cm_protenix.ProtenixMappingError, match="upstream_commit"):
        cm_protenix.build_colabfold_cuda_protenix_runtime_attestation(
            registry=ptx_reg,
            image_receipt_path=img_receipt,
            runtime_image=sif,
            checkpoint=blob_ptx,
            build_provenance={**prov, "upstream_commit": "0" * 40},
            wrapper=tmp_path / "p" / "exec-snap" / "bms-wrapper" / "finalize_protenix_conformational_mapping.py",
            execution_receipt_path=ptx_exec_receipt,
            command=["cf-af3"],
            global_artifacts=ptx_globals,
            started_at="2026-12-09T00:00:00Z",
        )

    # --- OpenDDE v2 colabfold_cuda ---
    w_od, blob_od, sha_od = _stage_cf_weights(tmp_path / "o", "opendde_v2", "af3am-opendde_v2", "opendde_v2.int8.bin.zst")
    od_reg = {
        "runtime_backend": "colabfold_cuda",
        "container_digest": f"sha256:{sif_sha}",
        "checkpoint_sha256": sha_od,
        "checkpoint_relative_path": "af3am-opendde_v2/opendde_v2.int8.bin.zst",
        "backend_version": "2.0.0",
        "model_id": "opendde_v2",
    }
    od_reg_path = tmp_path / "o" / "reg.json"
    od_reg_path.write_text(json.dumps(od_reg), encoding="utf-8")
    od_exec_receipt = tmp_path / "o" / "exec-receipt.json"
    cm_opendde.prepare_colabfold_cuda_execution_snapshot(
        registry_path=od_reg_path,
        weights_root=w_od / "colabfold_cuda",
        wrapper=SCRIPTS_DIR / "finalize_opendde_conformational_mapping.py",
        runtime_root=tmp_path / "o" / "exec-snap",
        receipt_path=od_exec_receipt,
    )
    od_req = {
        "schema_name": "cm_request",
        "schema_version": 1,
        "request_id": str(uuid.uuid4()),
        "request_sha256": "d" * 64,
        "backend": "opendde_v2_ensemble",
        "targets": [{"target_id": "target_pep", "target_order": 0}],
        "ordered_seeds": [11],
        "samples_per_seed": 2,
        "feature_policy": {"mode": "features_disabled_control_v1", "protein_msa_enabled": False, "templates_enabled": False, "rna_msa_enabled": False},
        "runtime_policy": {"use_default_params": False, "n_cycle": 3, "n_step": 20},
        "opendde": {"checkpoint": "opendde_v2", "cp_size": 1},
    }
    od_bundle = cm_opendde.build_opendde_runtime_bundle(od_req, snapshots)
    od_native = tmp_path / "o" / "native_opendde"
    (od_native / "runtime").mkdir(parents=True)
    od_in = tmp_path / "o" / "in.json"
    od_in.write_text(json.dumps(od_bundle["input"]), encoding="utf-8")
    cm_opendde.run_colabfold_cuda_opendde_ensemble(
        request=od_req,
        input_json_path=od_in,
        native_root=od_native,
        cf_weights_dir=w_od / "colabfold_cuda",
        cf_af3_bin=str(cf_af3),
    )
    cm_opendde.emit_opendde_coordinate_ledger(
        od_req, od_bundle["coordinate_context"], od_native, od_native / "cm_opendde_coordinate_ledger_v1.jsonl"
    )
    for rel, content in {
        "runtime/input.json": od_bundle["input"],
        "runtime/feature-policy.json": od_req["feature_policy"],
        "runtime/config.json": {"runtime_policy": od_req["runtime_policy"], "opendde": od_req["opendde"]},
        "runtime/composition-audit.json": od_bundle["composition_audits"],
        "runtime/coordinate-context.json": od_bundle["coordinate_context"],
        "runtime/preprocessing-record.json": {"kind": "preprocessing"},
        "runtime/msa-record.json": {"kind": "msa_features"},
        "runtime/template-record.json": {"kind": "template_features"},
    }.items():
        (od_native / rel).write_text(json.dumps(content), encoding="utf-8")
    (od_native / "runtime/process.log").write_text("ok\n", encoding="utf-8")
    (od_native / "runtime/runtime-image-receipt.json").write_bytes(img_receipt.read_bytes())
    (od_native / "runtime/execution-snapshot-receipt.json").write_bytes(od_exec_receipt.read_bytes())

    od_globals = [
        {"semantic_role": role, "relative_path": rel}
        for role, rel in (
            ("runtime_input", "runtime/input.json"),
            ("feature_policy", "runtime/feature-policy.json"),
            ("log", "runtime/process.log"),
            ("runtime_config", "runtime/config.json"),
            ("composition_audit", "runtime/composition-audit.json"),
            ("coordinate_ledger", "cm_opendde_coordinate_ledger_v1.jsonl"),
            ("coordinate_context", "runtime/coordinate-context.json"),
            ("preprocessing_record", "runtime/preprocessing-record.json"),
            ("msa_record", "runtime/msa-record.json"),
            ("template_record", "runtime/template-record.json"),
            ("runtime_attestation", "runtime/opendde-runtime-attestation.json"),
            ("runtime_image_receipt", "runtime/runtime-image-receipt.json"),
            ("execution_snapshot_receipt", "runtime/execution-snapshot-receipt.json"),
        )
    ]
    od_att = cm_opendde.build_colabfold_cuda_opendde_runtime_attestation(
        registry=od_reg,
        image_receipt_path=img_receipt,
        runtime_image=sif,
        checkpoint=blob_od,
        build_provenance=prov,
        wrapper=tmp_path / "o" / "exec-snap" / "bms-wrapper" / "finalize_opendde_conformational_mapping.py",
        execution_receipt_path=od_exec_receipt,
        command=["cf-af3", "--model=opendde_v2"],
        global_artifacts=od_globals,
        started_at="2026-12-09T00:00:00Z",
    )
    (od_native / "runtime/opendde-runtime-attestation.json").write_text(json.dumps(od_att), encoding="utf-8")
    _od_nat, od_ens = cm_opendde.finalize_opendde(od_req, snapshots, od_native, tmp_path / "o" / "canon", od_att)
    assert len(od_ens["candidates"]) == 2
    assert od_ens["resume_descriptor"]["backend_commit"] == COLABFOLD_CUDA_COMMIT


# =====================================================================
# 4. RFD4-Proteina colabfold-cuda fast path + rfd4_proteina_v1 manifest
# =====================================================================


def test_rfd4_cf_fallback_reasons() -> None:
    from bms_rfd4.run_cf import rfd4_cf_fallback_reasons

    base_req = {
        "mode": "generate",
        "input": {
            "kind": "unconditional",
            "name": "mono50",
            "chains": [{"chain_id": "A", "min_length": 50, "max_length": 50}],
        },
        "settings": {"num_replicates": 2, "seed": 42},
    }
    assert rfd4_cf_fallback_reasons(base_req) == []

    # evaluate mode -> PyTorch
    eval_req = {
        "mode": "evaluate",
        "input": {"kind": "annotated", "slots": ["s0"]},
    }
    assert any("mode" in r for r in rfd4_cf_fallback_reasons(eval_req))

    # CFG guidance_w != 1.0 -> PyTorch
    cfg_req = {
        **base_req,
        "settings": {"generation": {"args": {"guidance_w": 2.5}}},
    }
    assert any("cfg_guidance" in r for r in rfd4_cf_fallback_reasons(cfg_req))

    # Protenix V2 CUDA oracle -> runs inside rfd4_proteina.sif + host protenix_daemon
    px_req = {**base_req, "oracle_parameter_family": "protenix"}
    assert any("protenix" in r for r in rfd4_cf_fallback_reasons(px_req))

    # Guidance model / contract_ca -> PyTorch
    guide_req = {**base_req, "groups": {"guidance": "contract_ca"}}
    assert any("guidance" in r for r in rfd4_cf_fallback_reasons(guide_req))

    # Beam search checkpoints -> PyTorch
    search_req = {
        **base_req,
        "settings": {"search": {"checkpoints": {"step_10": {"metrics": ["m1"]}}}},
    }
    assert any("beam_search" in r for r in rfd4_cf_fallback_reasons(search_req))

    # Foldseek/CATH/Rosetta tag -> PyTorch
    ext_req = {**base_req, "settings": {"metrics_tags": ["rosetta_developability"]}}
    assert any("external_evaluator" in r for r in rfd4_cf_fallback_reasons(ext_req))


def test_rfd4_run_cf_emits_exact_rfd4_proteina_v1_manifest(tmp_path: Path) -> None:
    from bms_rfd4.run_cf import run_cf

    int8_dir = tmp_path / "model-rfd4p-int8"
    int8_dir.mkdir()
    (int8_dir / "manifest.json").write_text('{"shards": []}', encoding="utf-8")
    (int8_dir / "config.json").write_text('{"layers": 14}', encoding="utf-8")
    prov_path = tmp_path / "BUILD_PROVENANCE.json"
    prov_path.write_text(json.dumps(_valid_cf_provenance()), encoding="utf-8")

    fake_cf = tmp_path / "cf-rfd4p"
    fake_cf.write_text(
        f"""#!/usr/bin/env python3
import json, pathlib, sys
args = sys.argv[1:]
assert any(a.startswith("--int8=") for a in args), f"missing --int8=: {{args}}"
designs = int([a.split("=", 1)[1] for a in args if a.startswith("--designs=")][0])
out_cif = pathlib.Path([a.split("=", 1)[1] for a in args if a.startswith("--out=")][0])
out_met = pathlib.Path([a.split("=", 1)[1] for a in args if a.startswith("--metrics=")][0])
cif_text = {_sample_mmcif_text()!r}
for k in range(1, designs + 1):
    p_cif = out_cif if k == 1 else out_cif.with_name(f"{{out_cif.stem}}_{{k}}{{out_cif.suffix}}")
    p_met = out_met if k == 1 else out_met.with_name(f"{{out_met.stem}}_{{k}}{{out_met.suffix}}")
    p_cif.write_text(cif_text, encoding="utf-8")
    p_met.write_text(json.dumps({{
        "metrics": {{
            "amino_acid_composition.n_generated_unknown_residues": 0,
            "amino_acid_composition.n_standard_residues": 3,
            "amino_acid_composition.ala_fraction": 0.3333,
        }},
        "preOracle": {{"pass": True, "filters": {{"unknown_residue_filter": {{"pass": True}}}}}},
    }}), encoding="utf-8")
""",
        encoding="utf-8",
    )
    fake_cf.chmod(0o755)

    req = {
        "mode": "generate",
        "input": {
            "kind": "unconditional",
            "name": "mono50",
            "chains": [{"chain_id": "A", "min_length": 50, "max_length": 50}],
        },
        "settings": {"num_replicates": 2, "seed": 42, "generation": {"args": {"nsteps": 20}}},
    }
    out_dir = tmp_path / "collected" / "rfd4_proteina"
    receipt = run_cf(
        req,
        {},
        out_dir,
        int8_dir=int8_dir,
        provenance_path=prov_path,
        cf_rfd4p_bin=str(fake_cf),
    )
    assert receipt["execution_status"] == "completed"
    assert receipt["runtime_backend"] == "colabfold_cuda"

    # Verify exact compatibility with rfd4_proteina_results.py (zero changes!)
    manifest = rfd4_proteina_results.read_manifest(out_dir / "manifest.json")
    assert manifest["contract"] == "rfd4_proteina_v1"
    assert manifest["model_id"] == "rfd4_proteina"
    assert manifest["receipt"]["runtime_backend"] == "colabfold_cuda"
    assert manifest["receipt"]["build_provenance"]["upstream_commit"] == COLABFOLD_CUDA_COMMIT
    page = rfd4_proteina_results.page_records(manifest)
    assert page["total"] == 2
    assert [r["example_id"] for r in page["records"]] == ["mono50_1", "mono50_2"]
    assert page["records"][0]["sequences"][0]["sequence"] == "MAG"
    assert page["records"][0]["metrics"]["amino_acid_composition.n_standard_residues"] == 3
    assert "amino_acid_composition.n_standard_residues" in page["records"][0]["metric_descriptors"]

    # Every artifact member has exact SHA-256 and byte length matching disk
    members = list(rfd4_proteina_results.artifact_members(manifest))
    assert len(members) >= 4
    for member in members:
        p = out_dir / member["path"]
        data = p.read_bytes()
        assert member["sha256"] == hashlib.sha256(data).hexdigest()
        assert member["size_bytes"] == len(data)


def test_nf_modules_wire_colabfold_cuda_fast_path_with_ro_mounts() -> None:
    bio_nf = (REPO_ROOT / "modules" / "conformational_mapping_bioemu2.nf").read_text(encoding="utf-8")
    assert "params.use_colabfold_cuda" in bio_nf
    assert "run_cf_bioemu2_adapter.py" in bio_nf
    assert "--cf-weights-root /cf_weights" in bio_nf

    ptx_nf = (REPO_ROOT / "modules" / "conformational_mapping_protenix.nf").read_text(encoding="utf-8")
    assert "params.use_colabfold_cuda" in ptx_nf
    assert "run_colabfold_cuda_protenix_ensemble" in ptx_nf

    od_nf = (REPO_ROOT / "modules" / "conformational_mapping_opendde.nf").read_text(encoding="utf-8")
    assert "params.use_colabfold_cuda" in od_nf
    assert "run_colabfold_cuda_opendde_ensemble" in od_nf

    rfd4_nf = (REPO_ROOT / "modules" / "rfd4_proteina.nf").read_text(encoding="utf-8")
    assert "params.use_colabfold_cuda" in rfd4_nf
    assert "bms_rfd4.run_cf" in rfd4_nf
    assert ":/cf_weights:ro" in rfd4_nf
    assert "--int8-dir /cf_weights/model-rfd4p-int8" in rfd4_nf


def test_pinned_bms_patch_set_provenance_accepted_and_tampered_rejected():
    from services.colabfold_cuda_policy import COLABFOLD_CUDA_PATCH_SET_SHA256
    from services.conformational_mapping import bioemu2 as cm_be2, opendde as cm_odde, protenix as cm_ptx
    from bms_rfd4 import run_cf as rfd4_cf

    valid_patched = {
        "schema": "bms.colabfold_cuda.build_provenance.v1",
        "upstream_repo": "https://github.com/sokrypton/colabfold-cuda",
        "upstream_commit": cm_be2.COLABFOLD_CUDA_UPSTREAM_COMMIT,
        "cpp_submodule_commit": cm_be2.COLABFOLD_CUDA_CPP_COMMIT,
        "upstream_modified": True,
        "bms_patch_set_sha256": COLABFOLD_CUDA_PATCH_SET_SHA256,
        "binary_sha256": {
            "cf-af3": "0" * 64,
            "cf-ef2": "1" * 64,
            "cf-bioemu2": "2" * 64,
            "cf-rfd4p": "3" * 64,
            "featurise": "4" * 64,
            "rfd4p-featurise": "5" * 64,
        },
    }
    cm_be2.validate_colabfold_cuda_build_provenance(valid_patched)
    cm_odde.validate_colabfold_cuda_build_provenance(valid_patched)
    cm_ptx.validate_colabfold_cuda_build_provenance(valid_patched)
    rfd4_cf.validate_colabfold_cuda_rfd4p_provenance(valid_patched)

    bad_patched = {**valid_patched, "bms_patch_set_sha256": "f" * 64}
    for fn, err in [
        (cm_be2.validate_colabfold_cuda_build_provenance, cm_be2.BioEmu2MappingError),
        (cm_odde.validate_colabfold_cuda_build_provenance, cm_odde.OpenDDEMappingError),
        (cm_ptx.validate_colabfold_cuda_build_provenance, cm_ptx.ProtenixMappingError),
        (rfd4_cf.validate_colabfold_cuda_rfd4p_provenance, ValueError),
    ]:
        with pytest.raises(err, match="upstream_modified=False"):
            fn(bad_patched)

# =====================================================================
# 5. R1.07 BioEmu2 contract/policy/adapter regressions
# =====================================================================


def test_r107_bioemu2_mode_does_not_mask_sampling_kind_and_defaults_are_not_opt_out() -> None:
    from services.colabfold_cuda_policy import colabfold_cuda_fallback_reasons

    # 1. Both mode='equilibrium' and sampling_kind='propagation' present with steered sampler:
    #    mode MUST NOT mask sampling_kind.
    steered_prop_params = {
        'cm_request': {
            'backend': BIOEMU2_BACKEND,
            'bioemu2': {
                'mode': 'equilibrium',
                'sampling_kind': 'propagation',
                'sampler_preset': 'physicality',
                'physicality_filter_mode': 'no_filter',
                'propagation': {
                    'propagation_mode': 'endpoints',
                    'lag_time_ns': 1.0,
                    'rollout_steps': 1,
                },
            },
        }
    }
    reasons = colabfold_cuda_fallback_reasons('conformational_mapping', steered_prop_params)
    assert any('steered_propagation' in r for r in reasons), f'expected steered propagation fallback, got {reasons}'

    # 2. Sparse/default BioEmu2 request (omitted physicality_filter_mode) normalizes to 'high_quality'
    #    and MUST NOT look like an explicit 'no_filter' opt-out.
    sparse_default = {'cm_request': {'backend': BIOEMU2_BACKEND, 'bioemu2': {'mode': 'equilibrium'}}}
    sparse_reasons = colabfold_cuda_fallback_reasons('conformational_mapping', sparse_default)
    assert any('physicality_filter' in r and 'high_quality' in r for r in sparse_reasons), sparse_reasons

    omitted_bio = {'cm_request': {'backend': BIOEMU2_BACKEND}}
    omitted_reasons = colabfold_cuda_fallback_reasons('conformational_mapping', omitted_bio)
    assert any('physicality_filter' in r and 'high_quality' in r for r in omitted_reasons), omitted_reasons

    # 3. Steering in equilibrium mode remains distinct from final physicality inspection.
    steered_eq_unchecked = {
        'cm_request': {
            'backend': BIOEMU2_BACKEND,
            'bioemu2': {
                'mode': 'equilibrium',
                'sampler_preset': 'physicality',
                'physicality_filter_mode': 'no_filter',
            },
        }
    }
    assert colabfold_cuda_fallback_reasons('conformational_mapping', steered_eq_unchecked) == []

    # 4. Single-step denoising (num_steps=1) is valid in contract but unsupported by cf-bioemu2 -> PyTorch.
    one_step_params = {
        'cm_request': {
            'backend': BIOEMU2_BACKEND,
            'bioemu2': {
                'mode': 'equilibrium',
                'num_steps': 1,
                'physicality_filter_mode': 'no_filter',
            },
        }
    }
    one_step_reasons = colabfold_cuda_fallback_reasons('conformational_mapping', one_step_params)
    assert any('num_steps' in r for r in one_step_reasons), one_step_reasons


def test_r107_bioemu2_adapter_never_coerces_one_step_to_two(tmp_path: Path) -> None:
    adapter = _load_script('run_cf_bioemu2_adapter.py')
    weights_root, _blob, blob_sha = _stage_cf_weights(tmp_path, 'bioemu2', 'af3am-bioemu2', 'bioemu2.int8.bin.zst')
    cf_weights_dir = weights_root / 'colabfold_cuda'
    prov_path = tmp_path / 'BUILD_PROVENANCE.json'
    prov_path.write_text(json.dumps(_valid_cf_provenance()), encoding='utf-8')

    preflight = tmp_path / 'preflight'
    req_dir = preflight / 'request'
    req_dir.mkdir(parents=True)
    snapshot = _sample_snapshot()
    request = {
        'schema_name': 'cm_request',
        'schema_version': 1,
        'request_id': str(uuid.uuid4()),
        'request_sha256': 'c' * 64,
        'backend': BIOEMU2_BACKEND,
        'targets': [{'target_id': 'target_pep', 'target_order': 0}],
        'ordered_seeds': [42],
        'samples_per_seed': 1,
        'feature_policy': {'mode': 'features_disabled_control_v1', 'protein_msa_enabled': False, 'templates_enabled': False, 'rna_msa_enabled': False},
        'bioemu2': {
            'mode': 'equilibrium',
            'sampler_preset': 'default',
            'num_steps': 1,
            'batch_size': 1,
            'precision': 'bf16-mixed',
            'matmul_precision': 'high',
            'physicality_filter_mode': 'no_filter',
            'contacts': [],
            'compute_pairwise_rmsd': False,
        },
    }
    (req_dir / 'cm_request_v1.json').write_text(json.dumps(request), encoding='utf-8')
    (req_dir / 'cm_complex_snapshots_v1.json').write_text(json.dumps([snapshot]), encoding='utf-8')
    cm_bioemu2.prepare_bioemu2_execution_snapshot(
        weights_root=cf_weights_dir,
        runner_script=SCRIPTS_DIR / 'run_cf_bioemu2_adapter.py',
        runtime_root=preflight / 'execution-snapshot',
        receipt_path=preflight / 'cm_bioemu2_execution_snapshot_v1.json',
        expected_checkpoint_sha256=blob_sha,
        runtime_backend='colabfold_cuda',
    )
    feat_bin, cf_bin = _make_fake_bioemu2_bins(tmp_path / 'fake_bin')
    with pytest.raises(adapter.BioEmu2MappingError, match='num_steps'):
        adapter.run_cf_bioemu2_conformational_mapping(
            preflight_dir=preflight,
            cf_weights_root=cf_weights_dir,
            out_dir=tmp_path / 'native_out',
            provenance_path=prov_path,
            featurise_bin=str(feat_bin),
            cf_bioemu2_bin=str(cf_bin),
        )

def test_r107_replay_both_entry_points_default_unchecked_steered_onestep_batch_resumed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C1.07: Replay default, explicit unchecked, steered, one-step, chunked batch, and resumed
    BioEmu2 cases through BOTH cm_submission.runtime_registry and nextflow compilation.
    """
    from types import SimpleNamespace
    from services import nextflow as nf_service
    from services.colabfold_cuda_policy import resolve_workflow_colabfold_cuda_flags
    from services.conformational_mapping import submission as cm_submission

    containers = tmp_path / "containers"
    containers.mkdir()
    (containers / "colabfold_cuda.sif").write_bytes(b"FAKE-CF-SIF")
    weights_root, _blob, _blob_sha = _stage_cf_weights(tmp_path, "bioemu2", "af3am-bioemu2", "bioemu2.int8.bin.zst")
    # Also install fake PyTorch BioEmu2 container & checkpoint so PyTorch fallback produces a valid registry
    pt_sif = containers / "bioemu2.sif"
    pt_sif.write_bytes(b"FAKE-BIOEMU2-PYTORCH-SIF")
    from services.conformational_mapping.bioemu2_contract import BIOEMU2_MODEL_ID
    pt_w = weights_root / "bioemu2" / BIOEMU2_MODEL_ID
    pt_w.mkdir(parents=True, exist_ok=True)
    (pt_w / "checkpoint.ckpt").write_bytes(b"FAKE-BIOEMU2-PT-CKPT")
    (pt_w / "config.yaml").write_text("model: bioemu2\n", encoding="utf-8")

    monkeypatch.setattr("paths.get_container_dir", lambda: containers)
    monkeypatch.setattr("paths.get_weights_root", lambda: weights_root)
    monkeypatch.setattr("paths.get_results_dir", lambda: tmp_path)
    monkeypatch.setattr(cm_submission, "get_container_dir", lambda: containers)
    monkeypatch.setattr(cm_submission, "get_weights_root", lambda: weights_root)
    monkeypatch.setenv("BMS_COLABFOLD_CUDA_CONTAINER_PATH", str(containers / "colabfold_cuda.sif"))
    monkeypatch.setenv("BMS_BIOEMU2_CONTAINER_PATH", str(pt_sif))
    monkeypatch.setenv("BMS_BIOEMU2_WEIGHTS", str(weights_root / "bioemu2"))
    monkeypatch.setattr(cm_submission, "_registered_image_digest", lambda _sel: "a" * 64)

    feat_pol = {
        "mode": "features_disabled_control_v1",
        "protein_msa_enabled": False,
        "templates_enabled": False,
        "rna_msa_enabled": False,
    }
    cases = [
        (
            "default_high_quality",
            {"backend": BIOEMU2_BACKEND, "samples_per_seed": 2, "bioemu2": {}},
            "pytorch",
            "bioemu2_physicality_filter_requires_pytorch",
        ),
        (
            "explicit_unchecked",
            {
                "backend": BIOEMU2_BACKEND,
                "samples_per_seed": 2,
                "bioemu2": {"physicality_filter_mode": "no_filter", "batch_size": 4},
            },
            "colabfold_cuda",
            None,
        ),
        (
            "steered_equilibrium_unchecked",
            {
                "backend": BIOEMU2_BACKEND,
                "samples_per_seed": 2,
                "bioemu2": {
                    "mode": "equilibrium",
                    "sampling_kind": "equilibrium",
                    "sampler_preset": "physicality",
                    "physicality_filter_mode": "no_filter",
                    "batch_size": 4,
                },
            },
            "colabfold_cuda",
            None,
        ),
        (
            "steered_propagation_mode_not_alias",
            {
                "backend": BIOEMU2_BACKEND,
                "samples_per_seed": 2,
                "bioemu2": {
                    "mode": "equilibrium",
                    "sampling_kind": "propagation",
                    "sampler_preset": "physicality",
                    "physicality_filter_mode": "no_filter",
                    "batch_size": 4,
                    "propagation": {"propagation_mode": "endpoints", "lag_time_ns": 1.0, "rollout_steps": 1},
                },
            },
            "pytorch",
            "bioemu2_steered_propagation_requires_pytorch",
        ),
        (
            "one_step",
            {
                "backend": BIOEMU2_BACKEND,
                "samples_per_seed": 2,
                "bioemu2": {"physicality_filter_mode": "no_filter", "num_steps": 1, "batch_size": 4},
            },
            "pytorch",
            "bioemu2_num_steps_requires_pytorch:1",
        ),
        (
            "chunked_batch_size",
            {
                "backend": BIOEMU2_BACKEND,
                "samples_per_seed": 4,
                "bioemu2": {"physicality_filter_mode": "no_filter", "batch_size": 2},
            },
            "pytorch",
            "bioemu2_batch_size_chunking_requires_pytorch:2<4",
        ),
        (
            "resumed_run",
            {
                "backend": BIOEMU2_BACKEND,
                "samples_per_seed": 2,
                "resume_work_dir": str(Path(nf_service.get_work_dir()).resolve()),
                "bioemu2": {"physicality_filter_mode": "no_filter", "batch_size": 4},
            },
            "pytorch",
            "bioemu2_partial_rng_resume_requires_pytorch",
        ),
    ]

    for name, req_payload, expected_backend, expected_reason in cases:
        # Entry point 1: submission runtime_registry
        reg = cm_submission.runtime_registry(
            BIOEMU2_BACKEND, run_frustratometer=False, request_payload=req_payload
        )
        reg_backend = str(reg.get("runtime_backend") or "pytorch")
        assert reg_backend == expected_backend, (name, reg)

        # Entry point 2: Nextflow compile_job_nextflow_invocation
        out_dir = tmp_path / f"nf_{name}"
        out_dir.mkdir()
        req_path = out_dir / "cm_request_v1.json"
        full_req = {**req_payload, "feature_policy": feat_pol, "sequence": "MKTAYIAKQRQISFVK", "sequence_name": name}
        req_path.write_text(json.dumps(full_req), encoding="utf-8")
        job_params = {"cm_request_path": str(req_path), "gpu_id": 0}
        if "resume_work_dir" in req_payload:
            job_params["resume_work_dir"] = req_payload["resume_work_dir"]
        job = SimpleNamespace(
            id=f"job-{name}",
            model_id="conformational_mapping",
            mode="map",
            execution_target_id=None,
            params=dict(job_params),
            provenance={},
        )
        inv = nf_service.compile_job_nextflow_invocation(job, dict(job_params), str(out_dir))
        want_cf = expected_backend == "colabfold_cuda"
        assert inv.native_parameters.get("use_colabfold_cuda_bioemu2") is want_cf, (name, inv.native_parameters)
        dep_paths = {
            d.relative_path
            for d in inv.execution_plan.metadata.dependencies
        }
        if want_cf:
            assert "colabfold_cuda.sif" in dep_paths, (name, dep_paths)
            assert "colabfold_cuda/af3am-bioemu2" in dep_paths, (name, dep_paths)
        else:
            assert "bioemu2.sif" in dep_paths, (name, dep_paths)
            assert "colabfold_cuda/af3am-bioemu2" not in dep_paths, (name, dep_paths)

        # Direct policy stage_decision agrees and reports exact reason
        pol = resolve_workflow_colabfold_cuda_flags(
            "conformational_mapping",
            job_params,
            mode="map",
            container_root=containers,
            weights_root=weights_root,
            require_installed=True,
        )
        stage_dec = pol["stage_decisions"]["CanonicalBioEmu2Ensemble"]
        assert stage_dec["backend"] == expected_backend, (name, stage_dec)
        if expected_reason:
            assert any(expected_reason in r for r in stage_dec["reason"]), (name, stage_dec["reason"])


def test_r107_bioemu2_adapter_precision_matmul_batch_checkpoint_and_partial_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify cf-bioemu2 adapter honors precision/matmul (--exact / --no-fp8 + allow_resident=False),
    rejects chunked batch_size, validates registry checkpoint/backend, rejects PyTorch partial_dir
    artifacts, and resumes native partial_dir per-seed with strict fingerprint validation.
    """
    import subprocess
    adapter = _load_script("run_cf_bioemu2_adapter.py")

    # 1. Server cmd builder honors --exact and --no-fp8
    wdir = tmp_path / "w"
    sdir = tmp_path / "s"
    assert "--exact" in adapter.build_cf_bioemu2_serve_server_cmd(
        cf_bioemu2_bin="cf-bioemu2", weights_model_dir=wdir, serve_dir=sdir, exact=True
    )
    assert "--no-fp8" in adapter.build_cf_bioemu2_serve_server_cmd(
        cf_bioemu2_bin="cf-bioemu2", weights_model_dir=wdir, serve_dir=sdir, no_fp8=True
    )
    exact_wins = adapter.build_cf_bioemu2_serve_server_cmd(
        cf_bioemu2_bin="cf-bioemu2", weights_model_dir=wdir, serve_dir=sdir, exact=True, no_fp8=True
    )
    assert "--exact" in exact_wins and "--no-fp8" not in exact_wins

    prov_path = tmp_path / "BUILD_PROVENANCE.json"
    prov_path.write_text(json.dumps(_valid_cf_provenance()), encoding="utf-8")

    def _setup_run(
        name: str,
        *,
        precision: str = "bf16-mixed",
        matmul_precision: str = "high",
        batch_size: int = 4,
        samples_per_seed: int = 2,
        num_steps: int = 10,
        ordered_seeds: list[int] | None = None,
        sampler_preset: str = "default",
        registry_override: dict | None = None,
    ) -> tuple[Path, Path, Path, list[list[str]]]:
        run_root = tmp_path / name
        run_root.mkdir(parents=True, exist_ok=True)
        weights_root, _blob, blob_sha = _stage_cf_weights(
            run_root, "bioemu2", "af3am-bioemu2", "bioemu2.int8.bin.zst"
        )
        cf_weights_dir = weights_root / "colabfold_cuda"
        preflight = run_root / "preflight"
        req_dir = preflight / "request"
        req_dir.mkdir(parents=True)
        snapshot = _sample_snapshot()
        request = {
            "schema_name": "cm_request",
            "schema_version": 1,
            "request_id": str(uuid.uuid4()),
            "request_sha256": "e" * 64,
            "backend": BIOEMU2_BACKEND,
            "targets": [{"target_id": "target_pep", "target_order": 0}],
            "ordered_seeds": list(ordered_seeds or [0]),
            "samples_per_seed": samples_per_seed,
            "feature_policy": {
                "mode": "features_disabled_control_v1",
                "protein_msa_enabled": False,
                "templates_enabled": False,
                "rna_msa_enabled": False,
            },
            "bioemu2": {
                "mode": "equilibrium",
                "sampler_preset": sampler_preset,
                "num_steps": num_steps,
                "batch_size": batch_size,
                "precision": precision,
                "matmul_precision": matmul_precision,
                "physicality_filter_mode": "no_filter",
                "contacts": [],
                "compute_pairwise_rmsd": False,
            },
        }
        (req_dir / "cm_request_v1.json").write_text(json.dumps(request), encoding="utf-8")
        (req_dir / "cm_complex_snapshots_v1.json").write_text(json.dumps([snapshot]), encoding="utf-8")
        if registry_override is not None:
            (req_dir / "cm_runtime_registry_v1.json").write_text(
                json.dumps(registry_override), encoding="utf-8"
            )
        cm_bioemu2.prepare_bioemu2_execution_snapshot(
            weights_root=cf_weights_dir,
            runner_script=SCRIPTS_DIR / "run_cf_bioemu2_adapter.py",
            runtime_root=preflight / "execution-snapshot",
            receipt_path=preflight / "cm_bioemu2_execution_snapshot_v1.json",
            expected_checkpoint_sha256=blob_sha,
            runtime_backend="colabfold_cuda",
        )
        captured_cmds: list[list[str]] = []

        def fake_subprocess_run(cmd, **_kwargs):
            captured_cmds.append(list(cmd))
            exe = Path(cmd[0]).name
            if exe == "bioemu2-featurise":
                work_dir = Path(cmd[1])
                work_dir.mkdir(parents=True, exist_ok=True)
                (work_dir / "features.bin").write_bytes(b"FEAT")
                return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")
            if exe == "cf-bioemu2":
                out_flag = next(a for a in cmd if a.startswith("--out="))
                samples_flag = next(a for a in cmd if a.startswith("--samples="))
                seed_flag = next(a for a in cmd if a.startswith("--seed="))
                out_pdb = Path(out_flag.split("=", 1)[1])
                n_samples = int(samples_flag.split("=", 1)[1])
                seed_val = int(seed_flag.split("=", 1)[1])
                for s_idx in range(n_samples):
                    sample_path = adapter._sample_pdb_path(out_pdb, s_idx)
                    sample_path.parent.mkdir(parents=True, exist_ok=True)
                    sample_path.write_text(_sample_pdb_text(offset_x=0.25 * (seed_val + s_idx + 1)), encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")
            raise AssertionError(f"unexpected command {cmd}")

        monkeypatch.setattr(adapter.subprocess, "run", fake_subprocess_run)
        out_dir = run_root / "out"
        return preflight, cf_weights_dir, out_dir, captured_cmds

    # 2. precision=32-true passes --exact directly
    pf_ex, w_ex, out_ex, cmds_ex = _setup_run("exact_run", precision="32-true", matmul_precision="high")
    adapter.run_cf_bioemu2_conformational_mapping(
        preflight_dir=pf_ex, cf_weights_root=w_ex, out_dir=out_ex, provenance_path=prov_path,
        featurise_bin="bioemu2-featurise", cf_bioemu2_bin="cf-bioemu2", use_serve=False,
    )
    cf_cmds_ex = [c for c in cmds_ex if Path(c[0]).name == "cf-bioemu2"]
    assert len(cf_cmds_ex) == 1 and "--exact" in cf_cmds_ex[0] and "--no-fp8" not in cf_cmds_ex[0]

    # 3. precision=bf16-mixed + matmul_precision=highest passes --no-fp8
    pf_fp8, w_fp8, out_fp8, cmds_fp8 = _setup_run("nofp8_run", precision="bf16-mixed", matmul_precision="highest")
    adapter.run_cf_bioemu2_conformational_mapping(
        preflight_dir=pf_fp8, cf_weights_root=w_fp8, out_dir=out_fp8, provenance_path=prov_path,
        featurise_bin="bioemu2-featurise", cf_bioemu2_bin="cf-bioemu2", use_serve=False,
    )
    cf_cmds_fp8 = [c for c in cmds_fp8 if Path(c[0]).name == "cf-bioemu2"]
    assert len(cf_cmds_fp8) == 1 and "--no-fp8" in cf_cmds_fp8[0] and "--exact" not in cf_cmds_fp8[0]

    # 4. Chunked batch_size < samples_per_seed fails closed
    pf_bs, w_bs, out_bs, _ = _setup_run("chunked_bs", batch_size=1, samples_per_seed=3)
    with pytest.raises(adapter.BioEmu2MappingError, match="chunked batch_size"):
        adapter.run_cf_bioemu2_conformational_mapping(
            preflight_dir=pf_bs, cf_weights_root=w_bs, out_dir=out_bs, provenance_path=prov_path,
            featurise_bin="bioemu2-featurise", cf_bioemu2_bin="cf-bioemu2", use_serve=False,
        )

    # 5. Mismatched registry checkpoint SHA or non-CF registry backend fails closed
    pf_badsha, w_badsha, out_badsha, _ = _setup_run(
        "bad_reg_sha",
        registry_override={
            "runtime_backend": "colabfold_cuda",
            "expected_checkpoint_sha256": "0" * 64,
            "checkpoint_relative_path": "af3am-bioemu2/bioemu2.int8.bin.zst",
        },
    )
    with pytest.raises(adapter.BioEmu2MappingError, match="registry checkpoint SHA256 mismatch"):
        adapter.run_cf_bioemu2_conformational_mapping(
            preflight_dir=pf_badsha, cf_weights_root=w_badsha, out_dir=out_badsha, provenance_path=prov_path,
            featurise_bin="bioemu2-featurise", cf_bioemu2_bin="cf-bioemu2", use_serve=False,
        )

    pf_ptreg, w_ptreg, out_ptreg, _ = _setup_run(
        "pt_reg",
        registry_override={"backend_version": "v0.1.0", "checkpoint_relative_path": "bioemu2-p-1.2b/checkpoint.ckpt"},
    )
    with pytest.raises(adapter.BioEmu2MappingError, match="non-colabfold_cuda registry"):
        adapter.run_cf_bioemu2_conformational_mapping(
            preflight_dir=pf_ptreg, cf_weights_root=w_ptreg, out_dir=out_ptreg, provenance_path=prov_path,
            featurise_bin="bioemu2-featurise", cf_bioemu2_bin="cf-bioemu2", use_serve=False,
        )

    # 6. partial_dir containing PyTorch .rng.pt artifact fails closed
    pf_ptr, w_ptr, out_ptr, _ = _setup_run("pt_partial")
    bad_partial = tmp_path / "bad_partial_dir"
    bad_partial.mkdir()
    (bad_partial / "seed_0.rng.pt").write_bytes(b"TORCH-RNG")
    with pytest.raises(adapter.BioEmu2MappingError, match="PyTorch partial/RNG resume artifact"):
        adapter.run_cf_bioemu2_conformational_mapping(
            preflight_dir=pf_ptr, cf_weights_root=w_ptr, out_dir=out_ptr, provenance_path=prov_path,
            partial_dir=bad_partial,
            featurise_bin="bioemu2-featurise", cf_bioemu2_bin="cf-bioemu2", use_serve=False,
        )

    # 7. Native partial_dir caches seed outputs, resumes without re-running cf-bioemu2,
    #    preserves identical published candidate frame identities, and rejects fingerprint drift!
    pf_res, w_res, out_res1, cmds_res1 = _setup_run("native_partial", ordered_seeds=[0, 1], samples_per_seed=2)
    partial_cache = tmp_path / "native_partial_cache"
    att1 = adapter.run_cf_bioemu2_conformational_mapping(
        preflight_dir=pf_res, cf_weights_root=w_res, out_dir=out_res1, provenance_path=prov_path,
        partial_dir=partial_cache,
        featurise_bin="bioemu2-featurise", cf_bioemu2_bin="cf-bioemu2", use_serve=False,
    )
    assert len([c for c in cmds_res1 if Path(c[0]).name == "cf-bioemu2"]) == 2
    cmds_res1.clear()

    out_res2 = tmp_path / "native_partial" / "out2"
    att2 = adapter.run_cf_bioemu2_conformational_mapping(
        preflight_dir=pf_res, cf_weights_root=w_res, out_dir=out_res2, provenance_path=prov_path,
        partial_dir=partial_cache,
        featurise_bin="bioemu2-featurise", cf_bioemu2_bin="cf-bioemu2", use_serve=False,
    )
    assert len([c for c in cmds_res1 if Path(c[0]).name == "cf-bioemu2"]) == 0
    req_obj = json.loads((pf_res / "request" / "cm_request_v1.json").read_text(encoding="utf-8"))
    snaps_obj = json.loads((pf_res / "request" / "cm_complex_snapshots_v1.json").read_text(encoding="utf-8"))
    _, ens1 = cm_bioemu2.finalize_bioemu2_ensemble(req_obj, snaps_obj, out_res1, tmp_path / "canon1", att1)
    _, ens2 = cm_bioemu2.finalize_bioemu2_ensemble(req_obj, snaps_obj, out_res2, tmp_path / "canon2", att2)
    assert len(ens1["candidates"]) == 4
    assert ens1["candidates"] == ens2["candidates"]

    req_res = pf_res / "request" / "cm_request_v1.json"
    rd = json.loads(req_res.read_text(encoding="utf-8"))
    rd["bioemu2"]["matmul_precision"] = "highest"
    req_res.write_text(json.dumps(rd), encoding="utf-8")
    with pytest.raises(adapter.BioEmu2MappingError, match="fingerprint mismatch"):
        adapter.run_cf_bioemu2_conformational_mapping(
            preflight_dir=pf_res, cf_weights_root=w_res, out_dir=tmp_path / "native_partial" / "out3",
            provenance_path=prov_path, partial_dir=partial_cache,
            featurise_bin="bioemu2-featurise", cf_bioemu2_bin="cf-bioemu2", use_serve=False,
        )

    # 8. CLI main() forwards --partial-dir to run_cf_bioemu2_conformational_mapping
    captured_partial: list[Path | None] = []

    def fake_run_cf(**kwargs):
        captured_partial.append(kwargs.get("partial_dir"))
        return {"ok": True}

    monkeypatch.setattr(adapter, "run_cf_bioemu2_conformational_mapping", fake_run_cf)
    rc = adapter.main([
        "--preflight", str(pf_res),
        "--cf-weights-root", str(w_res),
        "--out", str(out_res1),
        "--partial-dir", str(partial_cache),
    ])
    assert rc == 0
    assert captured_partial == [partial_cache]

    # 9. Nextflow module keeps explicit fail-closed registry guard
    nf_src = (REPO_ROOT / "modules" / "conformational_mapping_bioemu2.nf").read_text(encoding="utf-8")
    assert "refusing colabfold_cuda BioEmu2 execution against non-colabfold_cuda registry" in nf_src
    assert "system.yaml" in nf_src


# =====================================================================
# 6. C1.08 BioEmu2 physicality check boundary, controls, and packaging
# =====================================================================


def _nan_pdb_text() -> str:
    return (
        "REMARK   1 BioEmu2 (bioemu2-preview): synthetic nonfinite middle frame\n"
        "ATOM      1  N   MET A   1       1.000   0.000   0.000  1.00  0.00           N\n"
        "ATOM      2  CA  MET A   1         nan   0.000   0.000  1.00  0.00           C\n"
        "ATOM      3  N   ALA A   2       3.000   1.000   0.000  1.00  0.00           N\n"
        "ATOM      4  CA  ALA A   2       4.000   1.000   0.000  1.00  0.00           C\n"
        "ATOM      5  N   GLY A   3       5.000   0.000   1.000  1.00  0.00           N\n"
        "ATOM      6  CA  GLY A   3       6.000   0.000   1.000  1.00  0.00           C\n"
        "END\n"
    )


def test_c108_bioemu2_trajectory_boundary_equivalence_and_missing_nonfinite_middle_frame(
    tmp_path: Path,
) -> None:
    """C1.08: Compare PyTorch reference and native adapter physicality boundaries on identical
    logical 3-frame inputs with a nonfinite middle frame, a physicality-rejected frame,
    and a missing middle frame fail-closed control.
    """
    from types import SimpleNamespace
    import numpy as np

    ref_runner = _load_script("run_bioemu2_conformational_mapping.py")
    cf_adapter = _load_script("run_cf_bioemu2_adapter.py")

    # Build 3 PDB frames: frame 0 finite+pass, frame 1 nonfinite (NaN middle), frame 2 finite+clash
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    f0 = frames_dir / "cf_bioemu2.pdb"
    f1 = frames_dir / "cf_bioemu2_sample-1.pdb"
    f2 = frames_dir / "cf_bioemu2_sample-2.pdb"
    f0.write_text(_sample_pdb_text(offset_x=0.0), encoding="utf-8")
    f1.write_text(_nan_pdb_text(), encoding="utf-8")
    f2.write_text(_sample_pdb_text(offset_x=1.5), encoding="utf-8")

    sys_yaml = tmp_path / "system.yaml"
    sys_yaml.write_text("chains: []\n", encoding="utf-8")

    # Construct exact matching logical 3-frame trajectory in nm units for PyTorch reference helper
    _, a0, _ = cf_adapter._parse_pdb_all_atom_coords(f0)
    _, a1, _ = cf_adapter._parse_pdb_all_atom_coords(f1)
    _, a2, _ = cf_adapter._parse_pdb_all_atom_coords(f2)
    xyz_nm = np.stack([a0, a1, a2], axis=0) / np.float32(10.0)
    fake_ref_traj = SimpleNamespace(n_frames=3, xyz=xyz_nm)

    seen_calls: list[dict] = []

    def _shared_checker(traj, mode, *, system=None):
        # Verify logical 3-frame input before any finite-only slicing
        n_frames = int(traj.n_frames)
        assert n_frames == 3
        if hasattr(traj, "units"):
            assert traj.units == "nm"
            assert len(traj.xyz_nm) == 3
            assert np.allclose(traj.xyz_nm[0], xyz_nm[0])
            assert not np.isfinite(traj.xyz_nm[1]).all()
            assert np.allclose(traj.xyz_nm[2], xyz_nm[2])
        seen_calls.append({"n_frames": n_frames, "mode": str(mode), "system": system})
        # Upstream PhysicalityReport shape: frame 0 passed, frame 1 non_finite_atoms, frame 2 steric_clash
        return SimpleNamespace(
            passed=np.asarray([True, False, False], dtype=bool),
            reasons=[None, "non_finite_atoms", "steric_clash"],
            mode=str(mode),
            checked=True,
        )

    ref_boundary, ref_s = ref_runner.check_trajectory_physicality_boundary(
        traj=fake_ref_traj,
        expected_frames=3,
        system=sys_yaml,
        phys_mode="high_quality",
        check_physicality_fn=_shared_checker,
    )
    cf_boundary, cf_cas, cf_s = cf_adapter.evaluate_cf_bioemu2_trajectory_physicality(
        frame_paths=[f0, f1, f2],
        expected_frames=3,
        phys_mode="high_quality",
        run_dir=tmp_path / "cf_run",
        system_yaml_path=sys_yaml,
        check_physicality_fn=_shared_checker,
    )
    assert ref_s >= 0.0 and cf_s >= 0.0
    assert len(seen_calls) == 2
    assert seen_calls[0]["system"] == sys_yaml and seen_calls[1]["system"] == sys_yaml

    # Exact 1:1 parity across every per-frame decision, reason, omission, and index mapping
    assert cf_boundary == ref_boundary
    assert cf_boundary["physicality_records"] == [
        {"frame": 0, "status": "passed", "reason": None},
        {"frame": 1, "status": "rejected", "reason": "non_finite_atoms"},
        {"frame": 2, "status": "rejected", "reason": "steric_clash"},
    ]
    assert cf_boundary["finite_mask"] == [True, False, True]
    assert cf_boundary["finite_frame_indices"] == [0, 2]
    assert cf_boundary["nonfinite_frame_indices"] == [1]
    assert cf_boundary["physicality_rejected_frame_indices"] == [2]
    assert cf_boundary["original_to_finite_storage"] == {0: 0, 2: 1}
    assert cf_boundary["xtc_frame_map"]["original_to_finite_storage"] == {"0": 0, "2": 1}

    # Distinguish nonfinite coordinate omission (frame 1) from physicality-check rejection (frame 2)
    fc = cf_boundary["frame_classifications"]
    assert fc[0]["rejection_source"] is None and fc[0]["finite_storage_index"] == 0 and fc[0]["retained_row_index"] == 0
    assert fc[1]["rejection_source"] == "nonfinite_coordinates" and fc[1]["nonfinite_omitted"] is True and fc[1]["finite_storage_index"] is None
    assert fc[2]["rejection_source"] == "physicality_check" and fc[2]["nonfinite_omitted"] is False and fc[2]["finite_storage_index"] == 1 and fc[2]["retained_row_index"] == 1
    assert cf_cas[0] is not None and cf_cas[1] is None and cf_cas[2] is not None

    # Persisted physicality.json & xtc_frame_map.json match on reload
    assert json.loads((tmp_path / "cf_run" / "physicality.json").read_text(encoding="utf-8")) == cf_boundary["physicality_records"]
    assert json.loads((tmp_path / "cf_run" / "xtc_frame_map.json").read_text(encoding="utf-8")) == cf_boundary["xtc_frame_map"]

    # Missing middle frame MUST fail closed on BOTH paths (never shift indices!)
    f1.unlink()
    with pytest.raises(cf_adapter.BioEmu2MappingError, match="did not write expected frame 1"):
        cf_adapter.evaluate_cf_bioemu2_trajectory_physicality(
            frame_paths=[f0, f1, f2],
            expected_frames=3,
            phys_mode="high_quality",
            run_dir=tmp_path / "cf_missing",
            system_yaml_path=sys_yaml,
            check_physicality_fn=_shared_checker,
        )
    with pytest.raises(ref_runner.BioEmu2MappingError, match="sampled frame count 2 != expected 3"):
        ref_runner.check_trajectory_physicality_boundary(
            traj=SimpleNamespace(n_frames=2, xyz=xyz_nm[[0, 2]]),
            expected_frames=3,
            system=sys_yaml,
            phys_mode="high_quality",
            check_physicality_fn=_shared_checker,
        )


def test_c108_bioemu2_default_high_quality_controls_overhead_and_policy_packaging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C1.08: End-to-end native sampling + physicality boundary for default high_quality,
    unchecked control (no_filter), checker-error control, independent timing overhead,
    and honest policy postprocessor_roles reporting when compact image lacks checker deps.
    """
    from types import SimpleNamespace
    import numpy as np
    from services.colabfold_cuda_policy import (
        BIOEMU2_PHYSICALITY_CHECKER_PACKAGED_IN_CF_SIF,
        resolve_workflow_colabfold_cuda_flags,
    )
    from services.conformational_mapping.bioemu2_contract import (
        BIOEMU2_PHYSICALITY_CHECKER_MISSING_ROLE,
        BIOEMU2_PHYSICALITY_CHECKER_PACKAGED_ROLE,
    )

    adapter = _load_script("run_cf_bioemu2_adapter.py")
    prov_path = tmp_path / "BUILD_PROVENANCE.json"
    prov_path.write_text(json.dumps(_valid_cf_provenance()), encoding="utf-8")

    def _setup_case(name: str, *, phys_mode: str, emit_nan_middle: bool = True):
        case_dir = tmp_path / name
        w_root, _blob, blob_sha = _stage_cf_weights(case_dir, "bioemu2", "af3am-bioemu2", "bioemu2.int8.bin.zst")
        cf_w = w_root / "colabfold_cuda"
        pf = case_dir / "preflight"
        (pf / "request").mkdir(parents=True)
        (pf / "targets" / "target-pep").mkdir(parents=True)
        (pf / "targets" / "target-pep" / "system.yaml").write_text("chains: []\n", encoding="utf-8")
        req = {
            "schema_name": "cm_request",
            "schema_version": 1,
            "request_id": str(uuid.uuid4()),
            "request_sha256": "e" * 64,
            "backend": BIOEMU2_BACKEND,
            "targets": [{"target_id": "target_pep", "target_order": 0}],
            "ordered_seeds": [7],
            "samples_per_seed": 3,
            "feature_policy": {
                "mode": "features_disabled_control_v1",
                "protein_msa_enabled": False,
                "templates_enabled": False,
                "rna_msa_enabled": False,
            },
            "bioemu2": {
                "mode": "equilibrium",
                "sampler_preset": "default",
                "num_steps": 8,
                "batch_size": 4,
                "precision": "bf16-mixed",
                "matmul_precision": "high",
                "physicality_filter_mode": phys_mode,
                "contacts": [],
                "compute_pairwise_rmsd": True,
            },
        }
        snaps = [_sample_snapshot()]
        (pf / "request" / "cm_request_v1.json").write_text(json.dumps(req), encoding="utf-8")
        (pf / "request" / "cm_complex_snapshots_v1.json").write_text(json.dumps(snaps), encoding="utf-8")
        cm_bioemu2.prepare_bioemu2_execution_snapshot(
            weights_root=cf_w,
            runner_script=SCRIPTS_DIR / "run_cf_bioemu2_adapter.py",
            runtime_root=pf / "execution-snapshot",
            receipt_path=pf / "cm_bioemu2_execution_snapshot_v1.json",
            expected_checkpoint_sha256=blob_sha,
            runtime_backend="colabfold_cuda",
        )
        sampler_calls: list[list[str]] = []

        def _fake_subproc(cmd, check=False, capture_output=True, text=True, **kwargs):
            if Path(cmd[0]).name == "cf-bioemu2":
                sampler_calls.append(list(cmd))
                out_arg = next(a.split("=", 1)[1] for a in cmd if a.startswith("--out="))
                out_p = Path(out_arg)
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_text(_sample_pdb_text(offset_x=0.0), encoding="utf-8")
                s1 = out_p.with_name(f"{out_p.stem}_sample-1{out_p.suffix}")
                s1.write_text(_nan_pdb_text() if emit_nan_middle else _sample_pdb_text(offset_x=0.5), encoding="utf-8")
                s2 = out_p.with_name(f"{out_p.stem}_sample-2{out_p.suffix}")
                s2.write_text(_sample_pdb_text(offset_x=1.5), encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        return pf, cf_w, case_dir / "out", req, snaps, sampler_calls, _fake_subproc

    # 1. Default high_quality with compact-worker checker hook: native sampler runs ONCE, report persists, reload survives
    pf_hq, w_hq, out_hq, req_hq, _snaps_hq, samp_hq, sub_hq = _setup_case("hq_default", phys_mode="high_quality")
    monkeypatch.setattr(adapter.subprocess, "run", sub_hq)
    checker_calls: list[str] = []

    def _ok_checker(traj, mode, *, system=None):
        checker_calls.append(str(mode))
        return SimpleNamespace(
            passed=np.asarray([True, False, False], dtype=bool),
            reasons=[None, "non_finite_atoms", "bond_length_violation"],
            mode=str(mode),
            checked=True,
        )

    att_hq = adapter.run_cf_bioemu2_conformational_mapping(
        preflight_dir=pf_hq, cf_weights_root=w_hq, out_dir=out_hq, provenance_path=prov_path,
        featurise_bin="bioemu2-featurise", cf_bioemu2_bin="cf-bioemu2", use_serve=False,
        check_physicality_fn=_ok_checker,
    )
    assert len(samp_hq) == 1  # Native sampler ran once; no alternate or second sampler ran
    assert checker_calls == ["high_quality"]
    assert "timings" in att_hq
    assert set(att_hq["timings"].keys()) == {"sampling_seconds", "physicality_check_seconds"}
    assert att_hq["timings"]["sampling_seconds"] >= 0.0
    assert att_hq["timings"]["physicality_check_seconds"] >= 0.0

    # Reload ledger, physicality.json, and xtc_frame_map.json from disk and verify counts & identities
    ledger_lines = (out_hq / "cm_bioemu2_coordinate_ledger_v1.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in ledger_lines if line.strip()]
    assert len(rows) == 3
    assert [r["frame_index"] for r in rows] == [0, 1, 2]
    assert rows[0]["physicality"] == {"status": "passed", "reason": None, "mode": "high_quality", "checked": True}
    assert rows[0]["nonfinite_omitted"] is False and len(rows[0]["artifacts"]) == 1
    assert rows[1]["physicality"] == {"status": "rejected", "reason": "non_finite_atoms", "mode": "high_quality", "checked": True}
    assert rows[1]["nonfinite_omitted"] is True and rows[1]["artifacts"] == []
    assert rows[2]["physicality"] == {"status": "rejected", "reason": "bond_length_violation", "mode": "high_quality", "checked": True}
    assert rows[2]["nonfinite_omitted"] is False and len(rows[2]["artifacts"]) == 1
    run_dir_hq = out_hq / rows[0]["run_dir"]
    assert (run_dir_hq / "physicality.json").is_file()
    assert (run_dir_hq / "xtc_frame_map.json").is_file()

    # 2. Explicit unchecked control (no_filter): checker never called; nonfinite middle frame still omitted & finalizes cleanly
    pf_nf, w_nf, out_nf, req_nf, snaps_nf, samp_nf, sub_nf = _setup_case("unchecked_ctrl", phys_mode="no_filter")
    monkeypatch.setattr(adapter.subprocess, "run", sub_nf)
    unchecked_checker_calls: list[str] = []

    def _must_not_run(*a, **kw):
        unchecked_checker_calls.append("called")
        raise AssertionError("checker must not run in no_filter mode")

    att_nf = adapter.run_cf_bioemu2_conformational_mapping(
        preflight_dir=pf_nf, cf_weights_root=w_nf, out_dir=out_nf, provenance_path=prov_path,
        featurise_bin="bioemu2-featurise", cf_bioemu2_bin="cf-bioemu2", use_serve=False,
        check_physicality_fn=_must_not_run,
    )
    assert len(samp_nf) == 1
    assert unchecked_checker_calls == []
    assert att_nf["timings"]["physicality_check_seconds"] == 0.0
    _nat_nf, ens_nf = cm_bioemu2.finalize_bioemu2_ensemble(req_nf, snaps_nf, out_nf, tmp_path / "canon_nf", att_nf)
    assert len(ens_nf["candidates"]) == 2  # frames 0 and 2 retained; frame 1 nonfinite omitted
    assert [c["backend_coordinates"]["sample_index"] for c in ens_nf["candidates"]] == [0, 2]
    assert all(c["physicality"]["status"] == "not_checked" and c["physicality"]["checked"] is False for c in ens_nf["candidates"])
    assert any("frame=1:reason=non_finite_atoms" in om for om in ens_nf["omissions"])

    # 3. Checker-error control: exception fails closed and never triggers a second sampler
    pf_err, w_err, out_err, _req_err, _snaps_err, samp_err, sub_err = _setup_case("checker_err", phys_mode="high_quality")
    monkeypatch.setattr(adapter.subprocess, "run", sub_err)

    def _boom_checker(*a, **kw):
        raise RuntimeError("upstream checker crashed")

    with pytest.raises(adapter.BioEmu2MappingError, match="BioEmu2 physicality checker failed: upstream checker crashed"):
        adapter.run_cf_bioemu2_conformational_mapping(
            preflight_dir=pf_err, cf_weights_root=w_err, out_dir=out_err, provenance_path=prov_path,
            featurise_bin="bioemu2-featurise", cf_bioemu2_bin="cf-bioemu2", use_serve=False,
            check_physicality_fn=_boom_checker,
        )
    assert len(samp_err) == 1  # Never retried or ran an alternate sampler
    assert not (out_err / "runtime" / "bioemu2-runtime-attestation.json").exists()

    # 4. Policy packaging boundary: compact image without checker keeps reference fallback & names exact missing role
    assert BIOEMU2_PHYSICALITY_CHECKER_PACKAGED_IN_CF_SIF is False
    default_hq_params = {"cm_request": {"backend": BIOEMU2_BACKEND}}
    pol_unpacked = resolve_workflow_colabfold_cuda_flags(
        "conformational_mapping",
        default_hq_params,
        mode="map",
        target_kind="remote",
        target_availability={"has_container": True, "available_weight_keys": ["bioemu2"]},
    )
    dec_unpacked = pol_unpacked["stage_decisions"]["CanonicalBioEmu2Ensemble"]
    assert dec_unpacked["backend"] == "pytorch"
    assert dec_unpacked["eligibility_status"] == "not_supported"
    assert dec_unpacked["image_role"] == "bioemu2.sif"
    assert "bioemu2_physicality_filter_requires_pytorch:high_quality" in dec_unpacked["reason"]
    assert BIOEMU2_PHYSICALITY_CHECKER_MISSING_ROLE in dec_unpacked["postprocessor_roles"]
    assert dec_unpacked["effective_options"]["physicality_checker_packaged"] is False
    assert dec_unpacked["effective_options"]["physicality_checker_missing_packages"] == ["bioemu2", "mdtraj", "scipy"]

    # When target declares packaged checker, default high_quality routes natively with packaged postprocessor role
    pol_packaged = resolve_workflow_colabfold_cuda_flags(
        "conformational_mapping",
        default_hq_params,
        mode="map",
        target_kind="remote",
        target_availability={
            "has_container": True,
            "available_weight_keys": ["bioemu2"],
            "bioemu2_physicality_checker_available": True,
        },
    )
    dec_packaged = pol_packaged["stage_decisions"]["CanonicalBioEmu2Ensemble"]
    assert dec_packaged["backend"] == "colabfold_cuda"
    assert dec_packaged["eligibility_status"] == "supported"
    assert dec_packaged["weight_keys"] == ["bioemu2"]
    assert BIOEMU2_PHYSICALITY_CHECKER_PACKAGED_ROLE in dec_packaged["postprocessor_roles"]

    # Unchecked no_filter omits physicality checker from postprocessor_roles
    pol_unchecked = resolve_workflow_colabfold_cuda_flags(
        "conformational_mapping",
        {"cm_request": {"backend": BIOEMU2_BACKEND, "bioemu2": {"physicality_filter_mode": "no_filter"}}},
        mode="map",
        target_kind="remote",
        target_availability={"has_container": True, "available_weight_keys": ["bioemu2"]},
    )
    assert pol_unchecked["stage_decisions"]["CanonicalBioEmu2Ensemble"]["postprocessor_roles"] == []
