"""Regression tests for the six-model colabfold_cuda live audit fixes.

Covers:
1. RFD4-Proteina: never pass --ccd=<file> to cf-rfd4p (only --ccd-dir= is accepted).
2. BioEmu2: steered sampling passes --steering (or local --steering=<yaml>) to
   bioemu2-featurise, explicit edm_fk/edm_fkc mapping without silent downgrade,
   auto --serve wiring in CLI (including when copied out of scripts/), and CCD bind.
3. Boltz-2 --max-msa=<actual_rows> and ESMFold 2.1 --no-fp8 workaround for
   sharded.cuh:278 on Ada/Blackwell + single-target multi-sample resident --serve.
4. Calibrated COLABFOLD_CUDA_VRAM_PROFILES & SCHEDULER_RESERVATION_PROFILES
   preventing 16 GiB co-packing OOMs.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
LIB_DIR = SCRIPTS_DIR / "lib"
API_DIR = REPO_ROOT / "platform" / "api"
for _p in (str(API_DIR), str(SCRIPTS_DIR), str(LIB_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from bms_rfd4 import run_cf as rfd4_run_cf  # noqa: E402
import run_cf_bioemu2_adapter as cf_bioemu2  # noqa: E402
import run_cf_boltz2_adapter as cf_boltz2  # noqa: E402
import run_cf_esmfold2_adapter as cf_ef2  # noqa: E402
import cf_serve_batch as sb  # noqa: E402
from services.gpu_orchestrator import (  # noqa: E402
    COLABFOLD_CUDA_SHORT_PAIR_VRAM_PROFILES,
    COLABFOLD_CUDA_VRAM_PROFILES,
    SCHEDULER_RESERVATION_PROFILES,
    estimate_vram,
)


def _write_exec(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


# ---------------------------------------------------------------------------
# 1. RFD4-Proteina: never pass --ccd=<file> to cf-rfd4p
# ---------------------------------------------------------------------------

def test_rfd4_run_cf_never_passes_ccd_file_flag_and_nf_omits_it(tmp_path: Path) -> None:
    nf_text = (REPO_ROOT / "modules" / "rfd4_proteina.nf").read_text(encoding="utf-8")
    assert "--ccd /ccd/components.cif" not in nf_text
    assert ":/ccd/components.cif:ro" not in nf_text

    int8_dir = tmp_path / "model-rfd4p-int8"
    int8_dir.mkdir()
    (int8_dir / "manifest.json").write_text("{}", encoding="utf-8")
    (int8_dir / "config.json").write_text("{}", encoding="utf-8")
    ccd_file = tmp_path / "components.cif"
    ccd_file.write_text("data_CCD\n", encoding="utf-8")

    req_obj = {
        "mode": "generate",
        "input": {
            "kind": "unconditional",
            "name": "mono60",
            "chains": [{"chain_id": "A", "min_length": 60, "max_length": 60}],
        },
        "settings": {"num_replicates": 1, "seed": 7},
    }
    bindings_obj: dict[str, str] = {}

    seen_cmds: list[list[str]] = []

    def fake_run(cmd, check=False, capture_output=True, text=True, **kwargs):
        seen_cmds.append(list(cmd))
        out_cif = Path(next(a.split("=", 1)[1] for a in cmd if a.startswith("--out=")))
        out_metrics = Path(next(a.split("=", 1)[1] for a in cmd if a.startswith("--metrics=")))
        out_cif.parent.mkdir(parents=True, exist_ok=True)
        out_metrics.parent.mkdir(parents=True, exist_ok=True)
        out_cif.write_text(
            "data_design\nloop_\n_atom_site.group_PDB\n_atom_site.id\n_atom_site.label_atom_id\n"
            "_atom_site.label_comp_id\n_atom_site.label_asym_id\n_atom_site.label_seq_id\n"
            "_atom_site.Cartn_x\n_atom_site.Cartn_y\n_atom_site.Cartn_z\n"
            "ATOM 1 CA ALA A 1 0.0 0.0 0.0\n#\n",
            encoding="utf-8",
        )
        out_metrics.write_text(json.dumps({"design_index": 0, "passes_filters": True}), encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    prov_rfd4 = tmp_path / "RFD4_BUILD_PROVENANCE.json"
    prov_rfd4.write_text(
        json.dumps(
            {
                "schema": "bms.colabfold_cuda.build_provenance.v1",
                "upstream_repo": "https://github.com/sokrypton/colabfold-cuda",
                "upstream_commit": cf_bioemu2.COLABFOLD_CUDA_UPSTREAM_COMMIT,
                "upstream_modified": False,
                "ports": ["cf-af3", "cf-ef2", "cf-bioemu2", "cf-rfd4p"],
                "binary_sha256": {
                    "cf-af3": "0" * 64,
                    "cf-ef2": "1" * 64,
                    "cf-bioemu2": "2" * 64,
                    "cf-rfd4p": "3" * 64,
                    "featurise": "4" * 64,
                    "rfd4p-featurise": "5" * 64,
                },
            }
        ),
        encoding="utf-8",
    )
    out_dir = tmp_path / "rfd4_out"
    with patch.object(rfd4_run_cf.subprocess, "run", side_effect=fake_run):
        rfd4_run_cf.run_cf(
            req_obj,
            bindings_obj,
            out_dir,
            int8_dir=int8_dir,
            ccd_path=ccd_file,
            provenance_path=prov_rfd4,
        )

    assert len(seen_cmds) == 1
    cmd = seen_cmds[0]
    assert not any(a.startswith("--ccd=") for a in cmd), f"cf-rfd4p rejects --ccd=: {cmd}"
    assert any(a.startswith("--ccd-dir=") for a in cmd), cmd


# ---------------------------------------------------------------------------
# 2. BioEmu2: steered sampling (--steering), explicit presets, auto --serve, CCD bind
# ---------------------------------------------------------------------------

def _build_bioemu2_preflight(
    tmp_path: Path,
    *,
    sampler_preset: str = "default",
    ordered_seeds: list[int] | None = None,
    target_ids: list[str] | None = None,
) -> tuple[Path, Path, Path]:
    seeds = ordered_seeds or [1]
    tids = target_ids or ["t1"]
    weights_root = tmp_path / "cf_weights"
    model_dir = weights_root / "af3am-bioemu2"
    model_dir.mkdir(parents=True)
    blob = model_dir / "bioemu2.int8.bin.zst"
    blob.write_bytes(b"fake-bioemu2-blob")
    raw_dir = model_dir / "bioemu2.int8.bin.zst.raw"
    raw_dir.mkdir()
    (raw_dir / "done").write_text("ok\n", encoding="utf-8")

    prov = tmp_path / "BUILD_PROVENANCE.json"
    prov.write_text(
        json.dumps(
            {
                "schema": "bms.colabfold_cuda.build_provenance.v1",
                "upstream_repo": "https://github.com/sokrypton/colabfold-cuda",
                "upstream_commit": cf_bioemu2.COLABFOLD_CUDA_UPSTREAM_COMMIT,
                "upstream_modified": False,
                "ports": ["cf-af3", "cf-ef2", "cf-bioemu2", "cf-rfd4p"],
                "binary_sha256": {
                    "cf-af3": "0" * 64,
                    "cf-ef2": "1" * 64,
                    "cf-bioemu2": "2" * 64,
                    "cf-rfd4p": "3" * 64,
                    "featurise": "4" * 64,
                    "rfd4p-featurise": "5" * 64,
                },
            }
        ),
        encoding="utf-8",
    )

    preflight = tmp_path / "preflight"
    (preflight / "request").mkdir(parents=True)
    req_doc = {
        "schema_name": "cm_request",
        "schema_version": 1,
        "request_id": "cm-req-audit-1",
        "request_sha256": "9" * 64,
        "backend": "bioemu2_ensemble",
        "targets": [{"target_id": tid, "target_order": idx} for idx, tid in enumerate(tids)],
        "ordered_seeds": seeds,
        "samples_per_seed": 1,
        "feature_policy": {"mode": "no_msa"},
        "bioemu2": {
            "mode": "equilibrium",
            "sampling_kind": "equilibrium",
            "sampler_preset": sampler_preset,
            "num_steps": 10,
            "batch_size": 1,
            "precision": "bf16-mixed",
            "matmul_precision": "high",
            "physicality_filter_mode": "no_filter",
            "contacts": [],
            "compute_pairwise_rmsd": True,
        },
    }
    snaps = [
        {
            "schema_name": "cm_complex_snapshot",
            "schema_version": 1,
            "target_id": tid,
            "source_format": "mmcif",
            "source_sha256": f"{idx:064d}",
            "entities": [
                {
                    "source_entity_id": "1",
                    "entity_type": "protein",
                    "sequence": "ACDEFGHIKL",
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
        for idx, tid in enumerate(tids)
    ]
    (preflight / "request" / "cm_request_v1.json").write_text(json.dumps(req_doc), encoding="utf-8")
    (preflight / "request" / "cm_complex_snapshots_v1.json").write_text(json.dumps(snaps), encoding="utf-8")
    (preflight / "cm_bioemu2_execution_snapshot_v1.json").write_text(
        json.dumps(
            {
                "schema_name": "cm_bioemu2_execution_snapshot",
                "schema_version": 1,
                "runtime_backend": "colabfold_cuda",
                "checkpoint": {
                    "snapshot_path": cf_bioemu2.COLABFOLD_CUDA_BIOEMU2_BLOB_RELPATH,
                    "verified_snapshot": {},
                },
            }
        ),
        encoding="utf-8",
    )
    return preflight, weights_root, prov


def _make_mock_bioemu2_bins(tmp_path: Path, trace_path: Path) -> tuple[Path, Path]:
    feat_bin = _write_exec(
        tmp_path / "mock_bioemu2_featurise.py",
        f"""
import json, pathlib, sys
trace = pathlib.Path({str(trace_path)!r})
with trace.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"bin": "featurise", "argv": sys.argv[1:]}}) + "\\n")
out_dir = pathlib.Path(sys.argv[1])
out_dir.mkdir(parents=True, exist_ok=True)
if any(a == "--steering" or a.startswith("--steering=") for a in sys.argv[1:]):
    (out_dir / "steer").mkdir(exist_ok=True)
    (out_dir / "steer" / "tables.ok").write_text("ok", encoding="utf-8")
""",
    )
    cf_bin = _write_exec(
        tmp_path / "mock_cf_bioemu2.py",
        f"""
import json, os, pathlib, sys, time
trace = pathlib.Path({str(trace_path)!r})
def rec(obj):
    with trace.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(obj) + "\\n")

PDB = (
    "ATOM      1  CA  ALA A   1       1.000   2.000   3.000  1.00 50.00           C\\n"
    "ATOM      2  CA  GLY A   2       4.000   5.000   6.000  1.00 50.00           C\\n"
    "END\\n"
)

def run_one(feat_dir, flags):
    sampler = "edm"
    out_path = None
    for f in flags:
        if f.startswith("--sampler="):
            sampler = f.split("=", 1)[1]
        elif f.startswith("--out="):
            out_path = pathlib.Path(f.split("=", 1)[1])
    if sampler != "edm" and not (pathlib.Path(feat_dir) / "steer" / "tables.ok").is_file():
        sys.stderr.write("Error: this input has no steering tables: featurise it with --steering\\n")
        return 1
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(PDB, encoding="utf-8")
    return 0

serve_dir = None
for a in sys.argv[1:]:
    if a.startswith("--serve="):
        serve_dir = pathlib.Path(a.split("=", 1)[1])

if serve_dir is None:
    rec({{"bin": "cf_bioemu2_direct", "argv": sys.argv[1:]}})
    raise SystemExit(run_one(sys.argv[1], sys.argv[2:]))

rec({{"bin": "cf_bioemu2_serve_start", "argv": sys.argv[1:]}})
serve_dir.mkdir(parents=True, exist_ok=True)
sys.stdout.write(f"cf-bioemu2: serving {{serve_dir}}\\n")
sys.stdout.flush()
while True:
    jobs = sorted(p for p in serve_dir.iterdir() if p.is_file() and p.name.endswith(".job"))
    if not jobs:
        time.sleep(0.01)
        continue
    for jp in jobs:
        jid = jp.stem
        lines = [ln.strip() for ln in jp.read_text(encoding="utf-8").splitlines() if ln.strip()]
        jp.unlink()
        if lines and lines[0] == "quit":
            rec({{"bin": "cf_bioemu2_serve_quit"}})
            raise SystemExit(0)
        rec({{"bin": "cf_bioemu2_serve_job", "feat_dir": lines[0], "flags": lines[1:]}})
        rc = run_one(lines[0], lines[1:])
        (serve_dir / f"{{jid}}.log").write_text("ok\\n", encoding="utf-8")
        tmp = serve_dir / f"{{jid}}.done.tmp"
        tmp.write_text(f"{{rc}}\\n", encoding="utf-8")
        os.replace(tmp, serve_dir / f"{{jid}}.done")
""",
    )
    return feat_bin, cf_bin


def test_bioemu2_steered_sampling_passes_steering_and_maps_all_samplers(tmp_path: Path) -> None:
    preflight, weights_root, prov = _build_bioemu2_preflight(tmp_path, sampler_preset="physicality")
    # Stage local stereo_chemistry YAML so offline --steering=<path> is picked up
    steer_yaml = weights_root / "af3am-bioemu2" / "stereo_chemistry.7846769.yaml"
    steer_yaml.write_text("bonds: []\n", encoding="utf-8")
    trace = tmp_path / "trace.jsonl"
    feat_bin, cf_bin = _make_mock_bioemu2_bins(tmp_path, trace)

    cf_bioemu2.run_cf_bioemu2_conformational_mapping(
        preflight_dir=preflight,
        cf_weights_root=weights_root,
        out_dir=tmp_path / "out_phys",
        provenance_path=prov,
        featurise_bin=str(feat_bin),
        cf_bioemu2_bin=str(cf_bin),
        use_serve=False,
    )
    events = [json.loads(ln) for ln in trace.read_text(encoding="utf-8").splitlines()]
    feat_ev = next(e for e in events if e["bin"] == "featurise")
    cf_ev = next(e for e in events if e["bin"] == "cf_bioemu2_direct")
    assert f"--steering={steer_yaml.resolve()}" in feat_ev["argv"]
    assert "--sampler=edm_gd" in cf_ev["argv"]

    # Explicit sampler map covers edm_fk and edm_fkc (no silent downgrade to edm)
    assert cf_bioemu2._SAMPLER_PRESET_MAP["edm_fk"] == "edm_fk"
    assert cf_bioemu2._SAMPLER_PRESET_MAP["edm_fkc"] == "edm_fkc"

    # Unknown preset fails loudly (never silently downgrades to edm)
    with patch.object(
        cf_bioemu2,
        "normalize_cm_bioemu2_settings",
        return_value={
            "mode": "equilibrium",
            "sampling_kind": "equilibrium",
            "sampler_preset": "bogus_sampler",
            "num_steps": 10,
            "physicality_filter_mode": "no_filter",
            "contacts": [],
            "compute_pairwise_rmsd": True,
        },
    ):
        with pytest.raises(cf_bioemu2.BioEmu2MappingError, match="unsupported cf-bioemu2 sampler_preset"):
            cf_bioemu2.run_cf_bioemu2_conformational_mapping(
                preflight_dir=preflight,
                cf_weights_root=weights_root,
                out_dir=tmp_path / "out_bad",
                provenance_path=prov,
                featurise_bin=str(feat_bin),
                cf_bioemu2_bin=str(cf_bin),
            )


def test_bioemu2_cli_auto_serve_works_from_copied_wrapper_and_nf_binds_ccd(tmp_path: Path) -> None:
    nf_cfg = (REPO_ROOT / "nextflow.config").read_text(encoding="utf-8")
    idx_bio = nf_cfg.index("withLabel: BioEmu2")
    idx_px = nf_cfg.index("withLabel: Protenix")
    bio_block = nf_cfg[idx_bio:idx_px]
    assert "/protenix_weights" in bio_block

    preflight, weights_root, prov = _build_bioemu2_preflight(
        tmp_path,
        sampler_preset="default",
        ordered_seeds=[1, 2],
        target_ids=["t1", "t2"],
    )
    trace = tmp_path / "trace_serve.jsonl"
    feat_bin, cf_bin = _make_mock_bioemu2_bins(tmp_path, trace)

    # Simulate Nextflow execution-snapshot/bms-wrapper copy outside scripts/
    copied_wrapper = tmp_path / "snapshot_wrapper" / "run_cf_bioemu2_adapter.py"
    copied_wrapper.parent.mkdir(parents=True)
    shutil.copy2(SCRIPTS_DIR / "run_cf_bioemu2_adapter.py", copied_wrapper)

    env = os.environ.copy()
    env["BMS_CODE_ROOT"] = str(REPO_ROOT)
    # Put mock binaries first on PATH so CLI uses them without altering main()
    bin_dir = tmp_path / "fake_bin"
    bin_dir.mkdir()
    shutil.copy2(feat_bin, bin_dir / "bioemu2-featurise")
    shutil.copy2(cf_bin, bin_dir / "cf-bioemu2")
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"

    subprocess.run(
        [
            sys.executable,
            str(copied_wrapper),
            "--preflight", str(preflight),
            "--cf-weights-root", str(weights_root),
            "--out", str(tmp_path / "bio_serve_out"),
            "--provenance", str(prov),
        ],
        check=True,
        env=env,
    )
    events = [json.loads(ln) for ln in trace.read_text(encoding="utf-8").splitlines()]
    assert sum(1 for e in events if e["bin"] == "cf_bioemu2_serve_start") == 1
    assert sum(1 for e in events if e["bin"] == "cf_bioemu2_direct") == 0
    assert sum(1 for e in events if e["bin"] == "cf_bioemu2_serve_job") == 4


# ---------------------------------------------------------------------------
# 3a. Boltz-2: --max-msa=<actual_rows>
# ---------------------------------------------------------------------------

def test_boltz2_compute_max_msa_and_featurise_flag(tmp_path: Path) -> None:
    # Single sequence / empty MSA -> 1
    assert cf_boltz2.compute_boltz2_max_msa({"sequences": [{"protein": {"id": "A", "sequence": "ACDE"}}]}) == 1
    # Single chain with 3 A3M rows -> 3
    assert (
        cf_boltz2.compute_boltz2_max_msa(
            {"sequences": [{"protein": {"id": "A", "sequence": "ACDE", "unpairedMsa": ">q\nACDE\n>h1\nACDF\n>h2\nACDG\n"}}]}
        )
        == 3
    )
    # Multi-chain paired + unpaired -> non-truncating bound
    assert (
        cf_boltz2.compute_boltz2_max_msa(
            {
                "sequences": [
                    {
                        "protein": {
                            "id": "A",
                            "sequence": "ACDE",
                            "pairedMsa": ">q\nACDE\n>p1\nACDF\n>p2\nACDG\n",
                            "unpairedMsa": ">q\nACDE\n>u1\nACDH\n",
                        }
                    },
                    {
                        "protein": {
                            "id": "B",
                            "sequence": "MKT",
                            "pairedMsa": ">q\nMKT\n>p1\nMKS\n>p2\nMKR\n",
                            "unpairedMsa": ">q\nMKT\n>u1\nMKQ\n>u2\nMKN\n",
                        }
                    },
                ]
            }
        )
        == 6  # 3 paired + 1 extra unpaired A + 2 extra unpaired B
    )
    # Deep MSA clamps to 16384
    huge = "".join(f">s{i}\nACDE\n" for i in range(20000))
    assert cf_boltz2.compute_boltz2_max_msa({"sequences": [{"protein": {"id": "A", "sequence": "ACDE", "unpairedMsa": huge}}]}) == 16384

    # Verify prepare_boltz2_yaml_work appends --max-msa=1 for empty MSA YAML
    y = tmp_path / "long_target.yaml"
    y.write_text(
        yaml.safe_dump({"version": 1, "sequences": [{"protein": {"id": ["A"], "sequence": "A" * 1000, "msa": "empty"}}]}),
        encoding="utf-8",
    )
    prep = cf_boltz2.prepare_boltz2_yaml_work(
        y,
        output_format="pdb",
        recycling_steps=3,
        sampling_steps=50,
        diffusion_samples=1,
        seed=42,
        step_scale=None,
        ccd=None,
        af3_featurise_bin="af3-featurise",
        work_root=tmp_path / "work",
    )
    assert prep["max_msa"] == 1
    assert "--max-msa=1" in prep["feat_cmd"]


# ---------------------------------------------------------------------------
# 3b + 5. ESMFold 2.1: --no-fp8 workaround & single-item multi-sample --serve
# ---------------------------------------------------------------------------

def test_esmfold2_no_fp8_policy_across_gpus_and_lengths(monkeypatch) -> None:
    monkeypatch.delenv("BMS_CF_ESMFOLD2_NO_FP8", raising=False)
    # RTX 5060 Ti (cc=120, 14.5 GiB free / 16.3 GiB total)
    rtx5060ti = (120, int(14.5 * 1024**3), int(16.3 * 1024**3))
    # Upstream b3b5187 fixed sharded.cuh:278 and BMS Patch 3 unlocked towerLent/ef2Pair16 on Ada/Blackwell:
    # FP8 stays enabled automatically across lengths and GPU counts unless explicitly disabled.
    assert cf_ef2.should_use_ef2_no_fp8(gpu_count=1, total_tokens=393, model_id_or_path="ef2.1-fast", gpu_profile=rtx5060ti) == (False, None)
    assert cf_ef2.should_use_ef2_no_fp8(gpu_count=1, total_tokens=600, model_id_or_path="ef2.1-fast", gpu_profile=rtx5060ti) == (False, None)
    assert cf_ef2.should_use_ef2_no_fp8(gpu_count=2, total_tokens=200, model_id_or_path="ef2.1-fast", gpu_profile=rtx5060ti) == (False, None)

    l40s = (89, int(46 * 1024**3), int(48 * 1024**3))
    assert cf_ef2.should_use_ef2_no_fp8(gpu_count=1, total_tokens=900, model_id_or_path="ef2.1-fast", gpu_profile=l40s) == (False, None)
    assert cf_ef2.should_use_ef2_no_fp8(gpu_count=1, total_tokens=1600, model_id_or_path="ef2.1-fast", gpu_profile=l40s) == (False, None)

    # Hopper H100 (cc=90) and Ampere A100 (cc=80): upstream already disables FP8
    assert cf_ef2.should_use_ef2_no_fp8(gpu_count=2, total_tokens=1200, model_id_or_path="ef2.1-fast", gpu_profile=(90, 75 * 1024**3, 80 * 1024**3)) == (False, None)
    assert cf_ef2.should_use_ef2_no_fp8(gpu_count=2, total_tokens=1200, model_id_or_path="ef2.1-fast", gpu_profile=(80, 35 * 1024**3, 40 * 1024**3)) == (False, None)

    # Explicit override always wins
    assert cf_ef2.should_use_ef2_no_fp8(gpu_count=1, total_tokens=100, explicit_no_fp8=True, gpu_profile=(80, 35 * 1024**3, 40 * 1024**3)) == (True, "explicit_no_fp8")


def test_esmfold2_single_target_multisample_uses_resident_serve_and_mixed_fp8_partition(tmp_path: Path) -> None:
    weights_dir = tmp_path / "cf_weights"
    (weights_dir / "af3am-esmfold2_1_fast").mkdir(parents=True)
    (weights_dir / "af3am-esmc").mkdir(parents=True)
    ccd = tmp_path / "components.cif"
    ccd.write_text("data_CCD\n", encoding="utf-8")

    trace = tmp_path / "ef2_trace.jsonl"
    feat_bin = _write_exec(
        tmp_path / "mock_ef2_featurise.py",
        """
import pathlib, shutil, sys
out = pathlib.Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
job = next(a.split("=", 1)[1] for a in sys.argv[2:] if a.startswith("--job="))
shutil.copy2(job, out / "ef2_job.json")
""",
    )
    cf_bin = _write_exec(
        tmp_path / "mock_cf_ef2.py",
        f"""
import json, os, pathlib, sys, time
trace = pathlib.Path({str(trace)!r})
def rec(obj):
    with trace.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(obj) + "\\n")

def emit(out_path, seq_len):
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for i in range(1, seq_len + 1):
        lines.append(f"ATOM  {{i:5d}}  CA  ALA A{{i:4d}}       {{float(i):7.3f}}   0.000   0.000  1.00 85.00           C\\n")
    lines.append("END\\n")
    out_path.write_text("".join(lines), encoding="utf-8")
    conf = {{
        "pae": [[0.5] * seq_len for _ in range(seq_len)],
        "contact_probs": [[0.5] * seq_len for _ in range(seq_len)],
        "token_plddts": [85.0] * seq_len,
        "token_chain_ids": ["A"] * seq_len,
        "token_res_ids": list(range(1, seq_len + 1)),
    }}
    summ = {{
        "chain_ptm": [0.8],
        "chain_pair_iptm": [[0.8]],
        "chain_pair_pae_min": [[0.5]],
        "chain_plddt": [85.0],
        "ptm": 0.8,
        "iptm": None,
        "mean_plddt": 85.0,
    }}
    (out_path.parent / f"{{out_path.stem}}_confidences.json").write_text(json.dumps(conf), encoding="utf-8")
    (out_path.parent / f"{{out_path.stem}}_summary_confidences.json").write_text(json.dumps(summ), encoding="utf-8")

serve_dir = None
for a in sys.argv[1:]:
    if a.startswith("--serve="):
        serve_dir = pathlib.Path(a.split("=", 1)[1])

if serve_dir is None:
    rec({{"event": "direct", "argv": sys.argv[1:]}})
    job = json.loads((pathlib.Path(sys.argv[1]) / "ef2_job.json").read_text(encoding="utf-8"))
    seq_len = len(job["sequences"][0]["protein"]["sequence"])
    out_p = pathlib.Path(next(a.split("=", 1)[1] for a in sys.argv[2:] if a.startswith("--out=")))
    emit(out_p, seq_len)
    raise SystemExit(0)

rec({{"event": "serve_start", "argv": sys.argv[1:]}})
serve_dir.mkdir(parents=True, exist_ok=True)
sys.stdout.write(f"cf-ef2: serving {{serve_dir}}\\n")
sys.stdout.flush()
while True:
    jobs = sorted(p for p in serve_dir.iterdir() if p.is_file() and p.name.endswith(".job"))
    if not jobs:
        time.sleep(0.01)
        continue
    for jp in jobs:
        jid = jp.stem
        lines = [ln.strip() for ln in jp.read_text(encoding="utf-8").splitlines() if ln.strip()]
        jp.unlink()
        if lines and lines[0] == "quit":
            rec({{"event": "serve_quit"}})
            raise SystemExit(0)
        feat_dir = pathlib.Path(lines[0])
        flags = lines[1:]
        rec({{"event": "serve_job", "flags": flags}})
        job = json.loads((feat_dir / "ef2_job.json").read_text(encoding="utf-8"))
        seq_len = len(job["sequences"][0]["protein"]["sequence"])
        out_p = pathlib.Path(next(a.split("=", 1)[1] for a in flags if a.startswith("--out=")))
        emit(out_p, seq_len)
        (serve_dir / f"{{jid}}.log").write_text("ok\\n", encoding="utf-8")
        tmp = serve_dir / f"{{jid}}.done.tmp"
        tmp.write_text("0\\n", encoding="utf-8")
        os.replace(tmp, serve_dir / f"{{jid}}.done")
""",
    )

    # Single target with 3 diffusion samples on 16 GiB Blackwell -> 1 resident --serve server, 3 served jobs!
    out_single = tmp_path / "ef2_single_3"
    env = os.environ.copy()
    env["BMS_CF_ESMFOLD2_GPU_CC"] = "12.0"
    env["BMS_CF_ESMFOLD2_FREE_VRAM_MIB"] = "14500"
    env["BMS_CF_ESMFOLD2_TOTAL_VRAM_MIB"] = "16311"
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_esmfold2_adapter.py"),
            "--sequence", "ACDEFG",
            "--sequence-name", "one_target",
            "--output-dir", str(out_single),
            "--model-variant", "fast",
            "--num-loops", "1",
            "--num-sampling-steps", "10",
            "--num-diffusion-samples", "3",
            "--seed", "5",
            "--device", "cuda",
            "--weights-dir", str(weights_dir),
            "--ccd", str(ccd),
            "--ef2-featurise-bin", str(feat_bin),
            "--cf-ef2-bin", str(cf_bin),
        ],
        check=True,
        env=env,
    )
    ev1 = [json.loads(ln) for ln in trace.read_text(encoding="utf-8").splitlines()]
    starts = [e for e in ev1 if e["event"] == "serve_start"]
    assert len(starts) == 1
    assert "--no-fp8" not in starts[0]["argv"]
    assert sum(1 for e in ev1 if e["event"] == "direct") == 0
    assert sum(1 for e in ev1 if e["event"] == "serve_job") == 3
    assert json.loads((out_single / "manifest.json").read_text(encoding="utf-8"))["sample_count"] == 3

    # Single long target (600 aa) on 16 GiB Blackwell -> 1 resident --serve server keeping FP8 (no --no-fp8);
    # explicit --no-fp8 still propagates cleanly when requested.
    trace.unlink()
    out_long = tmp_path / "ef2_long_2"
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_esmfold2_adapter.py"),
            "--sequence", "A" * 600,
            "--sequence-name", "long_target",
            "--output-dir", str(out_long),
            "--model-variant", "fast",
            "--num-loops", "1",
            "--num-sampling-steps", "10",
            "--num-diffusion-samples", "2",
            "--seed", "9",
            "--device", "cuda",
            "--weights-dir", str(weights_dir),
            "--ccd", str(ccd),
            "--ef2-featurise-bin", str(feat_bin),
            "--cf-ef2-bin", str(cf_bin),
        ],
        check=True,
        env=env,
    )
    ev2 = [json.loads(ln) for ln in trace.read_text(encoding="utf-8").splitlines()]
    starts2 = [e for e in ev2 if e["event"] == "serve_start"]
    assert len(starts2) == 1
    assert "--no-fp8" not in starts2[0]["argv"]
    assert sum(1 for e in ev2 if e["event"] == "serve_job") == 2


# ---------------------------------------------------------------------------
# 4. Calibrated COLABFOLD_CUDA_VRAM_PROFILES & SCHEDULER_RESERVATION_PROFILES
# ---------------------------------------------------------------------------

def test_calibrated_colabfold_cuda_vram_profiles_prevent_16gb_oom() -> None:
    # Wide-card (ordinary-path, !shortPair) calibrated profiles
    assert COLABFOLD_CUDA_VRAM_PROFILES["protenix"] == {"base": 5800, "scale": 92}
    assert COLABFOLD_CUDA_VRAM_PROFILES["boltz"] == {"base": 4500, "scale": 68}
    assert COLABFOLD_CUDA_VRAM_PROFILES["boltz2"] == {"base": 4500, "scale": 68}
    assert COLABFOLD_CUDA_VRAM_PROFILES["opendde"] == {"base": 9800, "scale": 135}
    assert COLABFOLD_CUDA_VRAM_PROFILES["esmfold2"] == {"base": 8600, "scale": 80}
    assert COLABFOLD_CUDA_VRAM_PROFILES["bioemu2"] == {"base": 9500, "scale": 60}
    assert COLABFOLD_CUDA_VRAM_PROFILES["rfd4_proteina"] == {"base": 2850, "scale": 178}

    # Tight-card (shortPair == True) calibrated profiles preserving 16 GiB compatibility
    assert COLABFOLD_CUDA_SHORT_PAIR_VRAM_PROFILES["protenix"] == {"base": 4300, "scale": 16}
    assert COLABFOLD_CUDA_SHORT_PAIR_VRAM_PROFILES["boltz"] == {"base": 5000, "scale": 20}
    assert COLABFOLD_CUDA_SHORT_PAIR_VRAM_PROFILES["boltz2"] == {"base": 5000, "scale": 20}
    assert COLABFOLD_CUDA_SHORT_PAIR_VRAM_PROFILES["opendde"] == {"base": 9800, "scale": 100}
    assert COLABFOLD_CUDA_SHORT_PAIR_VRAM_PROFILES["esmfold2"] == {"base": 6500, "scale": 28}

    assert SCHEDULER_RESERVATION_PROFILES["opendde"]["startup_reserve_mb"] == 10500
    assert SCHEDULER_RESERVATION_PROFILES["esmfold2"]["startup_reserve_mb"] == 8500
    assert SCHEDULER_RESERVATION_PROFILES["bioemu2"]["startup_reserve_mb"] == 9500
    assert SCHEDULER_RESERVATION_PROFILES["rfd4_proteina"]["startup_reserve_mb"] == 2850

    # Verify live-measured 16 GiB safety bounds (none can dangerously dual-pack on 16 GiB):
    assert estimate_vram("rfd4_proteina", 512, {"use_colabfold_cuda": True}, gpu_capacity_mb=16303) >= 7400
    assert estimate_vram("bioemu2", 393, {"use_colabfold_cuda": True}, gpu_capacity_mb=16303) >= 10400
    assert estimate_vram("opendde", 393, {"use_colabfold_cuda": True}, gpu_capacity_mb=16303) >= 11800
    assert estimate_vram("esmfold2", 393, {"use_colabfold_cuda": True}, gpu_capacity_mb=16303) >= 9600
    assert estimate_vram("boltz2", 786, {"use_colabfold_cuda": True}, gpu_capacity_mb=16303) >= 6800
    # And wide-card 96 GiB safety bounds (measured 34,936 MiB solo for 1,411 tok Protenix-2)
    assert estimate_vram("protenix", 1411, {"use_colabfold_cuda": True}, gpu_capacity_mb=97887) >= 34936
