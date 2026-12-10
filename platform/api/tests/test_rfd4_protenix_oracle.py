"""Unit and offline daemon-lifecycle tests for the native Protenix V2 CUDA RFD4 oracle.

Offline: no GPU, no container execution, no network. Tests:
- Contract defaults & retirement of OF3 in favor of Protenix V2
- Metric definitions for oracle_ppi / oracle_dna / oracle_apo / binder scRMSD
- protenix_daemon.augment_summary_confidences (exact AF3-format normalization
  from cf-af3's per-token chain_ids and 0..100 chain_plddt)
- protenix_daemon._select_best_cf_output (single-sample & multi-sample ranking)
- protenix_daemon command builders (:ro weight/CCD binds, --family=protenix2)
- Full Unix-socket ProtenixWarmDaemon lifecycle (ping, async prewarm, pipelined
  multi-design fold batch, release freeing worker + re-warm, clean shutdown)
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts"), str(ROOT / "platform/api")]

from scripts.lib.rfd4_proteina_contract import (  # noqa: E402
    normalize_request,
    parameter_schema,
    selected_dependencies,
)
from bms_rfd4 import metric_definitions, protenix_daemon, run as rfd4_run  # noqa: E402
from services import rfd4_proteina as rfd4_service  # noqa: E402
from services.colabfold_cuda_policy import colabfold_cuda_fallback_reasons  # noqa: E402


def _send_socket(sock_path: Path, payload: dict, timeout: float = 15.0) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect(str(sock_path))
        client.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        buf = bytearray()
        while True:
            chunk = client.recv(65536)
            if not chunk:
                break
            buf.extend(chunk)
            if b"\n" in chunk:
                break
    return json.loads(buf.decode("utf-8"))


def test_contract_defaults_to_protenix_and_retires_of3() -> None:
    schema = parameter_schema("generate")
    assert schema["properties"]["oracle_parameter_family"]["enum"] == ["protenix", "af3"]
    assert schema["x-selected-default-groups"]["metrics/refolding_oracles"] == "protenix"

    req = {
        "input": {
            "kind": "unconditional",
            "name": "sample",
            "chains": [{"chain_id": "A", "min_length": 40, "max_length": 40}],
        },
        "settings": {"metrics_tags": ["ppi_refolding"]},
    }
    deps = selected_dependencies(req)
    assert deps["active_oracle_profiles"] == ["protenix"]
    assert deps["oracle_parameter_family"] == "protenix"
    assert "oracle_ppi" in deps["active_oracle_names"]

    assets = rfd4_service.selected_oracle_assets("generate", {"rfd4_request": req})
    assert {(a["kind"], a["relative_path"], a["environment"]) for a in assets} == {
        ("image", "colabfold_cuda.sif", "PROTENIX_IMAGE"),
        ("weights", "colabfold_cuda/af3am-protenix2", "PROTENIX_MODEL_DIR"),
        ("weights", "protenix/common/components.cif", "PROTENIX_CCD_PATH"),
    }

    # Retired OF3 profile and parameter family must fail closed.
    bad_family = {**req, "oracle_parameter_family": "of3"}
    with pytest.raises(ValueError):
        normalize_request(bad_family)

    bad_profile = {**req, "providers": {"refolding_oracles": {"profile": "of3"}}}
    with pytest.raises(ValueError):
        normalize_request(bad_profile)

    # Active refolding oracle inside rfd4_request must prevent cf-rfd4p fast-path bypass.
    fb = colabfold_cuda_fallback_reasons("rfd4_proteina", {"mode": "generate", "rfd4_request": req})
    assert any("refold_oracle" in r for r in fb)


def test_protenix_metric_extension_activates_protenix_family() -> None:
    req = {
        "input": {
            "kind": "unconditional",
            "name": "sample",
            "chains": [{"chain_id": "A", "min_length": 40, "max_length": 40}],
        },
        "settings": {"metrics_tags": ["custom_px"]},
        "metric_extensions": [
            {
                "name": "custom_protenix",
                "section": "refolding_oracles",
                "implementation": "bms_rfd4.protenix_oracle.ProtenixOracle",
                "kwargs": {
                    "oracle_name": "protenix_custom",
                    "num_recycles": 5,
                    "num_diffusion_samples": 1,
                    "required_tags_any": ["custom_px"],
                },
            }
        ],
    }
    deps = selected_dependencies(req)
    assert "protenix" in deps["active_oracle_profiles"]
    assert "custom_protenix" in deps["active_oracle_names"]
    env = rfd4_run.oracle_environment(
        req,
        {
            "protenix": {
                "PROTENIX_IMAGE": "/img/colabfold_cuda.sif",
                "PROTENIX_MODEL_DIR": "/weights/af3am-protenix2",
                "PROTENIX_CCD_PATH": "/weights/components.cif",
            }
        },
    )
    assert env == {
        "PROTENIX_IMAGE": "/img/colabfold_cuda.sif",
        "PROTENIX_MODEL_DIR": "/weights/af3am-protenix2",
        "PROTENIX_CCD_PATH": "/weights/components.cif",
    }


def test_metric_definitions_cover_ppi_and_binder_scrmsd() -> None:
    desc = metric_definitions.descriptors(
        {
            "oracle_ppi.plddt_coi": 90.0,
            "oracle_ppi.min_ipae_coi": 1.2,
            "oracle_ppi.iptm_coi": 82.0,
            "refolded_target_backbone_aligned_binder_rmsd.rmsd": 1.4,
            "oracle_apo.apo.overall_plddt": 88.0,
        }
    )
    assert desc["oracle_ppi.plddt_coi"]["unit"] == "0-100"
    assert desc["oracle_ppi.min_ipae_coi"]["unit"] == "angstrom"
    assert desc["oracle_ppi.iptm_coi"]["unit"] == "0-100"
    assert desc["refolded_target_backbone_aligned_binder_rmsd.rmsd"]["unit"] == "angstrom"
    assert desc["oracle_apo.apo.overall_plddt"]["unit"] == "0-100"


def test_augment_summary_confidences_normalizes_cf_af3_schema(tmp_path: Path) -> None:
    # cf-af3 writes per-token chain_ids and 0..100 chain_plddt; RFProteina expects
    # per-chain chain_ids, 0..1 chain_plddt/overall_plddt, and PAE aggregates.
    conf_path = tmp_path / "design_confidences.json"
    summ_path = tmp_path / "design_summary_confidences.json"
    out_path = tmp_path / "out_summary_confidences.json"

    conf_path.write_text(
        json.dumps(
            {
                "atom_plddts": [90.0, 80.0, 70.0, 60.0],
                "atom_chain_ids": ["A", "A", "B", "B"],
                "token_chain_ids": ["A", "A", "B"],
                "pae": [
                    [1.0, 3.0, 5.0],
                    [2.0, 4.0, 7.0],
                    [6.0, 8.0, 2.0],
                ],
            }
        ),
        encoding="utf-8",
    )
    summ_path.write_text(
        json.dumps(
            {
                "chain_ids": ["A", "A", "B"],
                "chain_plddt": [85.0, 65.0],
                "chain_ptm": [0.81, 0.72],
                "chain_pair_iptm": [[0.81, 0.65], [0.65, 0.72]],
                "chain_pair_pae_min": [[0.4, 1.5], [1.7, 0.5]],
                "ptm": 0.79,
                "iptm": 0.65,
                "ranking_score": 0.71,
                "fraction_disordered": 0.05,
                "has_clash": 0.0,
            }
        ),
        encoding="utf-8",
    )

    result = protenix_daemon.augment_summary_confidences(
        confidence_path=conf_path,
        summary_path=summ_path,
        output_summary_path=out_path,
    )
    assert result["chain_ids"] == ["A", "B"]
    assert result["chain_plddt"] == [0.85, 0.65]
    assert result["overall_plddt"] == 0.75
    assert result["chain_pae"] == [2.5, 2.0]
    assert result["chain_pair_pae"] == [[2.5, 6.0], [7.0, 2.0]]
    assert result["overall_pae"] == round((1 + 3 + 5 + 2 + 4 + 7 + 6 + 8 + 2) / 9.0, 4)
    # Preserved native summary fields
    assert result["ptm"] == 0.79
    assert result["iptm"] == 0.65
    assert result["chain_pair_pae_min"] == [[0.4, 1.5], [1.7, 0.5]]
    assert json.loads(out_path.read_text(encoding="utf-8")) == result


def test_select_best_cf_output_ranks_multisample_outputs(tmp_path: Path) -> None:
    for idx, score in ((0, 0.42), (1, 0.89), (2, 0.61)):
        (tmp_path / f"job_sample{idx}.cif").write_text(f"data_s{idx}\n", encoding="utf-8")
        (tmp_path / f"job_sample{idx}_confidences.json").write_text("{}", encoding="utf-8")
        (tmp_path / f"job_sample{idx}_summary_confidences.json").write_text(
            json.dumps({"ranking_score": score}), encoding="utf-8"
        )
    cif, conf, summ = protenix_daemon._select_best_cf_output(tmp_path, "job")
    assert cif.name == "job_sample1.cif"
    assert conf.name == "job_sample1_confidences.json"
    assert summ.name == "job_sample1_summary_confidences.json"


def test_command_builders_keep_weights_and_ccd_readonly(tmp_path: Path) -> None:
    image = tmp_path / "colabfold_cuda.sif"
    model_dir = tmp_path / "af3am-protenix2"
    ccd = tmp_path / "common" / "components.cif"
    serve_dir = tmp_path / "serve"
    work_dir = tmp_path / "feat"
    job_json = tmp_path / "job.json"

    serve_cmd = protenix_daemon._build_apptainer_serve_cmd(
        image=image,
        model_dir=model_dir,
        ccd_path=ccd,
        serve_dir=serve_dir,
        gpu_device=0,
    )
    assert "apptainer" == serve_cmd[0] and "--nv" in serve_cmd
    assert f"{model_dir.resolve()}:{model_dir.resolve()}:ro" in serve_cmd
    assert f"{ccd.parent.resolve()}:{ccd.parent.resolve()}:ro" in serve_cmd
    assert "cf-af3" in serve_cmd and "--family=protenix2" in serve_cmd and "--fold" in serve_cmd
    assert f"--serve={serve_dir.resolve()}" in serve_cmd

    feat_cmd = protenix_daemon._build_apptainer_featurise_cmd(
        image=image,
        model_dir=model_dir,
        ccd_path=ccd,
        work_dir=work_dir,
        job_json=job_json,
    )
    assert "--nv" not in feat_cmd
    assert "af3-featurise" in feat_cmd and "--no-weights" in feat_cmd
    assert f"--ccd={ccd.resolve()}" in feat_cmd


def test_protenix_daemon_socket_lifecycle_and_pipelined_batch(tmp_path: Path) -> None:
    """Drive the real Unix-socket daemon with a fake apptainer/cf-af3 --serve shim."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_apptainer = fake_bin / "apptainer"
    fake_apptainer.write_text(
        f"""#!{sys.executable}
import json, pathlib, sys, time
args = sys.argv[1:]
if "af3-featurise" in args:
    idx = args.index("af3-featurise")
    feat_dir = pathlib.Path(args[idx + 1])
    feat_dir.mkdir(parents=True, exist_ok=True)
    job_arg = next(a.split("=", 1)[1] for a in args if a.startswith("--job="))
    job_data = json.loads(pathlib.Path(job_arg).read_text(encoding="utf-8"))
    (feat_dir / "featurised.json").write_text(json.dumps(job_data), encoding="utf-8")
    sys.exit(0)
if "cf-af3" in args:
    serve_arg = next(a.split("=", 1)[1] for a in args if a.startswith("--serve="))
    serve_dir = pathlib.Path(serve_arg)
    serve_dir.mkdir(parents=True, exist_ok=True)
    print(f"protenix2: serving {{serve_dir}}", flush=True)
    while True:
        jobs = sorted(serve_dir.glob("*.job"))
        for job_file in jobs:
            text = job_file.read_text(encoding="utf-8").strip()
            job_file.unlink(missing_ok=True)
            if text == "quit":
                sys.exit(0)
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            feat_dir = pathlib.Path(lines[0])
            out_cif = pathlib.Path(next(ln.split("=", 1)[1] for ln in lines if ln.startswith("--out=")))
            out_cif.parent.mkdir(parents=True, exist_ok=True)
            stem = out_cif.stem
            out_cif.write_text(f"data_{{stem}}\\n", encoding="utf-8")
            (out_cif.parent / f"{{stem}}_confidences.json").write_text(
                json.dumps({{
                    "atom_plddts": [91.0, 89.0],
                    "atom_chain_ids": ["A", "A"],
                    "token_chain_ids": ["A", "A"],
                    "pae": [[1.0, 2.0], [2.0, 1.0]],
                }}),
                encoding="utf-8",
            )
            (out_cif.parent / f"{{stem}}_summary_confidences.json").write_text(
                json.dumps({{
                    "chain_ids": ["A", "A"],
                    "chain_plddt": [90.0],
                    "chain_ptm": [0.85],
                    "chain_pair_iptm": [[0.85]],
                    "chain_pair_pae_min": [[0.5]],
                    "ptm": 0.85,
                    "iptm": 0.0,
                    "ranking_score": 0.85,
                    "fraction_disordered": 0.0,
                    "has_clash": 0.0,
                }}),
                encoding="utf-8",
            )
            (serve_dir / f"{{job_file.stem}}.log").write_text("ok\\n", encoding="utf-8")
            (serve_dir / f"{{job_file.stem}}.done").write_text("0\\n", encoding="utf-8")
        time.sleep(0.01)
sys.exit(2)
""",
        encoding="utf-8",
    )
    fake_apptainer.chmod(0o755)

    img = tmp_path / "colabfold_cuda.sif"
    img.write_bytes(b"fixture")
    bundle = tmp_path / "af3am-protenix2"
    bundle.mkdir()
    ccd = tmp_path / "components.cif"
    ccd.write_text("data_CCD\n", encoding="utf-8")

    # Keep socket under /tmp to stay well below the 107-byte AF_UNIX path limit.
    sock_dir = Path(os.environ.get("TMPDIR", "/tmp")) / f"px_test_{os.getpid()}"
    sock_dir.mkdir(parents=True, exist_ok=True)
    sock = sock_dir / "protenix_daemon_rank0.sock"

    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{fake_bin}{os.pathsep}{env.get('PATH', '')}",
            "PROTENIX_IMAGE": str(img),
            "PROTENIX_MODEL_DIR": str(bundle),
            "PROTENIX_CCD_PATH": str(ccd),
        }
    )

    proc = subprocess.Popen(
        [
            sys.executable,
            str(ROOT / "scripts/bms_rfd4/protenix_daemon.py"),
            "serve",
            "--socket-path",
            str(sock),
            "--gpu-device",
            "0",
            "--lazy-warmup",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        for _ in range(100):
            if sock.exists():
                break
            assert proc.poll() is None, proc.stderr.read()
            time.sleep(0.05)
        assert sock.exists()

        assert _send_socket(sock, {"cmd": "ping"}) == {"status": "ok"}
        # Lazy warmup: release before any fold reports released=False
        assert _send_socket(sock, {"cmd": "release"}) == {"status": "ok", "released": False}
        # Async prewarm returns immediately
        assert _send_socket(sock, {"cmd": "prewarm"}) == {"status": "ok"}

        out1 = tmp_path / "out_1"
        out2 = tmp_path / "out_2"
        manifest = tmp_path / "manifest.json"
        manifest.write_text(
            json.dumps(
                [
                    {
                        "name": "d1",
                        "output_dir": str(out1),
                        "af3_job": {"name": "d1", "dialect": "alphafold3", "version": 1, "modelSeeds": [42], "sequences": []},
                        "recycles": 5,
                        "samples": 1,
                        "steps": 200,
                        "seeds": [42],
                    },
                    {
                        "name": "d2",
                        "output_dir": str(out2),
                        "af3_job": {"name": "d2", "dialect": "alphafold3", "version": 1, "modelSeeds": [43], "sequences": []},
                        "recycles": 5,
                        "samples": 1,
                        "steps": 200,
                        "seeds": [43],
                    },
                ]
            ),
            encoding="utf-8",
        )
        fold_resp = _send_socket(sock, {"cmd": "fold", "manifest": str(manifest), "save_full_outputs": False})
        assert fold_resp == {"status": "ok", "n_ok": 2, "n_total": 2}
        for name, out_dir in (("d1", out1), ("d2", out2)):
            assert (out_dir / f"{name}_model.cif").is_file()
            summ = json.loads((out_dir / f"{name}_summary_confidences.json").read_text(encoding="utf-8"))
            assert summ["chain_ids"] == ["A"]
            assert summ["chain_plddt"] == [0.9]
            assert summ["overall_plddt"] == 0.9
            assert summ["overall_pae"] == 1.5
            assert not (out_dir / f"{name}_confidences.json").exists()

        # Release stops warm worker, next fold seamlessly re-warms
        assert _send_socket(sock, {"cmd": "release"}) == {"status": "ok", "released": True}
        out3 = tmp_path / "out_3"
        manifest2 = tmp_path / "manifest2.json"
        manifest2.write_text(
            json.dumps(
                [
                    {
                        "name": "d3",
                        "output_dir": str(out3),
                        "af3_job": {"name": "d3", "dialect": "alphafold3", "version": 1, "modelSeeds": [44], "sequences": []},
                    }
                ]
            ),
            encoding="utf-8",
        )
        assert _send_socket(sock, {"cmd": "fold", "manifest": str(manifest2), "save_full_outputs": True}) == {
            "status": "ok",
            "n_ok": 1,
            "n_total": 1,
        }
        assert (out3 / "d3_confidences.json").is_file()

        assert _send_socket(sock, {"cmd": "shutdown"}) == {"status": "ok"}
        proc.wait(timeout=10)
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)
        if sock.exists():
            sock.unlink(missing_ok=True)
        try:
            sock_dir.rmdir()
        except OSError:
            pass


def test_augment_summary_confidences_remaps_non_alphabetical_chain_ids(tmp_path):
    conf = tmp_path / "design_confidences.json"
    summ = tmp_path / "design_summary_confidences.json"
    out = tmp_path / "out_summary_confidences.json"
    # cf-af3 always labels outputs A, B, C sequentially even when input chains were B, A, Z.
    conf.write_text(json.dumps({
        "atom_plddts": [90.0, 90.0, 60.0, 60.0, 80.0],
        "atom_chain_ids": ["A", "A", "B", "B", "C"],
        "token_chain_ids": ["A", "B", "C"],
        "pae": [
            [1.0, 4.0, 6.0],
            [5.0, 2.0, 7.0],
            [6.0, 7.0, 1.5],
        ],
    }))
    summ.write_text(json.dumps({
        "chain_ids": ["A", "B", "C"],
        "chain_ptm": [0.91, 0.72, 0.50],
        "chain_iptm": [0.85, 0.85, 0.60],
        "chain_plddt": [90.0, 60.0, 80.0],
        "ptm": 0.88,
        "iptm": 0.85,
        "ranking_score": 0.86,
        "fraction_disordered": 0.0,
        "has_clash": 0.0,
    }))
    augmented = protenix_daemon.augment_summary_confidences(
        confidence_path=conf,
        summary_path=summ,
        output_summary_path=out,
        expected_chain_ids=["B", "A", "Z"],
    )
    assert augmented["chain_ids"] == ["B", "A", "Z"]
    # Index 0 corresponds to chain B (cf-af3 A, pLDDT 0.90), index 1 to chain A (0.60), index 2 to Z (0.80).
    assert augmented["chain_plddt"] == [0.9, 0.6, 0.8]
    assert augmented["chain_pae"] == [1.0, 2.0, 1.5]
    assert augmented["chain_pair_pae"][0][1] == 4.0
    assert augmented["chain_pair_pae"][1][0] == 5.0
    # Fallback derivation from af3_job puts polymers before ligands in order.
    derived = protenix_daemon._expected_cf_chain_ids_from_entry({
        "af3_job": {
            "sequences": [
                {"ligand": {"id": "Z", "ccdCodes": ["MG"]}},
                {"protein": {"id": "B", "sequence": "AAAA"}},
                {"protein": {"id": "A", "sequence": "GGGG"}},
            ]
        }
    })
    assert derived == ["B", "A", "Z"]
