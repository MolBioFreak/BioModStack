"""Tests for R6 (multi-entry --serve inside run_cf_*_adapter.py) and R9 (run_binder_blind_pose.py --use-colabfold-cuda)."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import textwrap
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
LIB_DIR = SCRIPTS_DIR / "lib"
API_DIR = REPO_ROOT / "platform" / "api"
for _p in (str(SCRIPTS_DIR), str(LIB_DIR), str(API_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cf_af3_common as cf_common  # noqa: E402
import prep_complex_yaml  # noqa: E402
import run_binder_blind_pose as blind_pose_script  # noqa: E402
from services import binder_blind_pose_selected as selected_svc  # noqa: E402
from services.core_protein_execution_settings import resolve_opendde_execution_settings  # noqa: E402


def _write_executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env python3\n" + textwrap.dedent(body), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _read_trace(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _snapshot_tree_hashes(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _make_pdb(chain: str, residues: list[str], offset: int = 0) -> str:
    lines: list[str] = []
    aid = 1
    for r_idx, res in enumerate(residues, start=1):
        x = float(offset + r_idx * 3.8)
        for an, dx, el in (("N", -0.5, "N"), ("CA", 0.0, "C"), ("C", 0.5, "C"), ("O", 0.8, "O")):
            lines.append(
                f"ATOM  {aid:5d}  {an:<3s} {res:>3s} {chain}{r_idx:4d}    "
                f"{x + dx:8.3f}   1.000   0.000  1.00 85.00           {el}"
            )
            aid += 1
    lines.extend(["TER", "END"])
    return "\n".join(lines) + "\n"


def _make_cif(chains: list[tuple[str, list[str]]], offset: int = 0) -> str:
    lines = [
        "data_fixture",
        "#",
        "loop_",
        "_entity.id",
        "_entity.type",
        "1 polymer",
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
    ]
    aid = 1
    for ent_idx, (chain, residues) in enumerate(chains, start=1):
        for r_idx, res in enumerate(residues, start=1):
            x = float(offset + r_idx * 3.8)
            lines.append(
                f"ATOM {aid} C CA . {res} {chain} {ent_idx} {r_idx} ? "
                f"{x:.3f} {ent_idx * 5.0:.3f} 0.000 1.00 88.00 {r_idx} {res} {chain} CA 1"
            )
            aid += 1
    lines.append("#")
    return "\n".join(lines) + "\n"


def _make_mock_af3_toolchain(tmp_path: Path, *, tag: str, trace_file: Path) -> tuple[Path, Path]:
    """Mock af3-featurise + cf-af3 recording direct launches, --serve launches, and every job."""
    feat_bin = _write_executable(
        tmp_path / f"mock_af3_featurise_{tag}.py",
        f"""
        import json, shutil, sys
        from pathlib import Path

        TRACE = Path({str(trace_file)!r})
        work_dir = Path(sys.argv[1])
        job_path = None
        for a in sys.argv[2:]:
            if a.startswith("--job="):
                job_path = Path(a.split("=", 1)[1])
        assert job_path is not None and job_path.is_file(), f"missing --job in {{sys.argv}}"
        work_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(job_path, work_dir / "featurised_job.json")
        job_doc = json.loads(job_path.read_text(encoding="utf-8"))
        with TRACE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({{
                "event": "af3_featurise",
                "name": job_doc.get("name"),
                "sequence_kinds": [next(iter(s.keys())) for s in job_doc.get("sequences", [])],
                "sequences": job_doc.get("sequences", []),
                "argv": sys.argv[1:],
            }}) + "\\n")
        """,
    )
    fold_bin = _write_executable(
        tmp_path / f"mock_cf_af3_{tag}.py",
        f"""
        import csv, json, os, sys, time
        from pathlib import Path

        TRACE = Path({str(trace_file)!r})

        def _record(obj):
            with TRACE.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(obj) + "\\n")

        def _chain_tokens(job):
            chains = []
            for entry in job.get("sequences", []):
                kind, body = next(iter(entry.items()))
                raw_id = body.get("id", "A")
                ids = raw_id if isinstance(raw_id, list) else [raw_id]
                seq = body.get("sequence", "ALA")
                for cid in ids:
                    if kind == "protein":
                        chains.append((cid, len(seq)))
                    elif kind in ("dna", "rna"):
                        chains.append((cid, len(seq)))
                    else:
                        chains.append((cid, 1))
            return chains

        def _write_outputs(feat_dir: Path, flags: list[str]) -> None:
            job = json.loads((feat_dir / "featurised_job.json").read_text(encoding="utf-8"))
            out_path = None
            samples = 1
            seeds = [42]
            recycles = 3
            steps = 50
            for fl in flags:
                if fl.startswith("--out="):
                    out_path = Path(fl.split("=", 1)[1])
                elif fl.startswith("--samples="):
                    samples = int(fl.split("=", 1)[1])
                elif fl.startswith("--seeds="):
                    seeds = [int(x) for x in fl.split("=", 1)[1].split(",") if x.strip()]
                elif fl.startswith("--recycles="):
                    recycles = int(fl.split("=", 1)[1])
                elif fl.startswith("--steps="):
                    steps = int(fl.split("=", 1)[1])
            assert out_path is not None
            out_path.parent.mkdir(parents=True, exist_ok=True)
            stem = out_path.stem
            ext = out_path.suffix.lstrip(".")
            chains = _chain_tokens(job)
            total_tok = sum(n for _, n in chains)
            tok_chains = [cid for cid, n in chains for _ in range(n)]
            tok_res = [r for _, n in chains for r in range(1, n + 1)]
            atom_chains = [cid for cid in tok_chains for _ in range(4)]

            def _emit_one(prefix: str, seed_val: int, sample_idx: int) -> float:
                score = round(0.76 + 0.04 * sample_idx + (seed_val % 7) * 0.01, 4)
                plddt = 86.0 + sample_idx
                if ext == "pdb":
                    pdb_lines = []
                    aid = 1
                    for c_i, (cid, n) in enumerate(chains):
                        for r in range(1, n + 1):
                            for an, dx, el in (("N", -0.5, "N"), ("CA", 0.0, "C"), ("C", 0.5, "C"), ("O", 0.8, "O")):
                                pdb_lines.append(
                                    f"ATOM  {{aid:5d}}  {{an:<3s}} ALA {{cid:1s}}{{r:4d}}    "
                                    f"{{r * 3.8 + dx:8.3f}}{{c_i * 8.0 + 1.0:8.3f}}{{0.0:8.3f}}  1.00{{plddt:6.2f}}           {{el}}"
                                )
                                aid += 1
                        pdb_lines.append("TER")
                    pdb_lines.append("END")
                    (out_path.parent / f"{{prefix}}.pdb").write_text("\\n".join(pdb_lines) + "\\n", encoding="utf-8")
                else:
                    (out_path.parent / f"{{prefix}}.cif").write_text(
                        f"data_{{prefix}}\\n# name={{job['name']}} seed={{seed_val}} sample={{sample_idx}} rec={{recycles}} steps={{steps}}\\n",
                        encoding="utf-8",
                    )
                conf = {{
                    "atom_chain_ids": atom_chains,
                    "atom_plddts": [plddt] * len(atom_chains),
                    "token_chain_ids": tok_chains,
                    "token_res_ids": tok_res,
                    "pae": [[0.5 if i == j else 2.5 for j in range(total_tok)] for i in range(total_tok)],
                    "contact_probs": [[0.2] * total_tok for _ in range(total_tok)],
                }}
                k = len(chains)
                summ = {{
                    "chain_ids": tok_chains,
                    "chain_ptm": [0.84] * k,
                    "chain_pair_iptm": [[0.84 if i == j else 0.65 for j in range(k)] for i in range(k)],
                    "chain_pair_max_contact": [[0.2] * k for _ in range(k)],
                    "chain_pair_pae_min": [[0.5 if i == j else 2.5 for j in range(k)] for i in range(k)],
                    "chain_plddt": [plddt] * k,
                    "ptm": 0.84,
                    "iptm": 0.65 if k > 1 else 0.0,
                    "mean_plddt": plddt,
                    "ranking_score": score,
                    "fraction_disordered": 0.0,
                    "has_clash": 0.0,
                }}
                (out_path.parent / f"{{prefix}}_confidences.json").write_text(
                    json.dumps(conf, sort_keys=True), encoding="utf-8"
                )
                (out_path.parent / f"{{prefix}}_summary_confidences.json").write_text(
                    json.dumps(summ, sort_keys=True), encoding="utf-8"
                )
                return score

            rows = []
            if len(seeds) == 1:
                if samples == 1:
                    sc = _emit_one(stem, seeds[0], 0)
                    rows.append((seeds[0], 0, sc))
                else:
                    for k in range(samples):
                        sc = _emit_one(f"{{stem}}_sample{{k}}", seeds[0], k)
                        rows.append((seeds[0], k, sc))
                    _emit_one(stem, seeds[0], samples - 1)
            else:
                for sv in seeds:
                    for k in range(samples):
                        sc = _emit_one(f"{{stem}}_seed{{sv}}_sample{{k}}", sv, k)
                        rows.append((sv, k, sc))

            with (out_path.parent / f"{{stem}}_ranking_scores.csv").open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["seed", "sample", "ranking_score"])
                for sv, k, sc in rows:
                    w.writerow([sv, k, sc])

        serve_dir = None
        for a in sys.argv[1:]:
            if a.startswith("--serve="):
                serve_dir = Path(a.split("=", 1)[1])

        if serve_dir is None:
            _record({{"event": "cf_af3_direct", "argv": sys.argv[1:]}})
            _write_outputs(Path(sys.argv[1]), sys.argv[2:])
            sys.exit(0)

        _record({{"event": "cf_af3_serve_start", "argv": sys.argv[1:]}})
        serve_dir.mkdir(parents=True, exist_ok=True)
        sys.stdout.write(f"cf-af3: serving {{serve_dir}}\\n")
        sys.stdout.flush()
        while True:
            jobs = sorted(p for p in serve_dir.iterdir() if p.is_file() and p.name.endswith(".job"))
            if not jobs:
                time.sleep(0.01)
                continue
            jp = jobs[0]
            jid = jp.name[:-4]
            lines = [ln.strip() for ln in jp.read_text(encoding="utf-8").splitlines() if ln.strip()]
            jp.unlink(missing_ok=True)
            if lines and lines[0] == "quit":
                _record({{"event": "cf_af3_serve_quit"}})
                sys.exit(0)
            _record({{"event": "cf_af3_serve_job", "job_id": jid, "feat_dir": lines[0], "flags": lines[1:]}})
            _write_outputs(Path(lines[0]), lines[1:])
            (serve_dir / f"{{jid}}.log").write_text(f"ok {{jid}}\\n", encoding="utf-8")
            tmp_done = serve_dir / f"{{jid}}.done.tmp"
            tmp_done.write_text("0\\n", encoding="utf-8")
            os.replace(tmp_done, serve_dir / f"{{jid}}.done")
        """,
    )
    return feat_bin, fold_bin


def _make_mock_ef2_toolchain(tmp_path: Path, *, tag: str, trace_file: Path) -> tuple[Path, Path]:
    """Mock ef2-featurise + cf-ef2 supporting BOTH .pdb and .cif outputs in direct and --serve modes."""
    feat_bin = _write_executable(
        tmp_path / f"mock_ef2_featurise_{tag}.py",
        f"""
        import json, shutil, sys
        from pathlib import Path

        TRACE = Path({str(trace_file)!r})
        work_dir = Path(sys.argv[1])
        job = None
        for a in sys.argv[2:]:
            if a.startswith("--job="):
                job = Path(a.split("=", 1)[1])
        assert job is not None and job.is_file(), f"missing --job in {{sys.argv}}"
        work_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(job, work_dir / "ef2_job.json")
        job_doc = json.loads(job.read_text(encoding="utf-8"))
        with TRACE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({{
                "event": "ef2_featurise",
                "name": job_doc.get("name"),
                "sequences": job_doc.get("sequences", []),
                "argv": sys.argv[1:],
            }}) + "\\n")
        """,
    )
    fold_bin = _write_executable(
        tmp_path / f"mock_cf_ef2_{tag}.py",
        f"""
        import json, os, sys, time
        from pathlib import Path

        TRACE = Path({str(trace_file)!r})

        def _record(obj):
            with TRACE.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(obj) + "\\n")

        def _emit(feat_dir: Path, flags: list[str]) -> None:
            job = json.loads((feat_dir / "ef2_job.json").read_text(encoding="utf-8"))
            out_path = None
            seed = 0
            for fl in flags:
                if fl.startswith("--out="):
                    out_path = Path(fl.split("=", 1)[1])
                elif fl.startswith("--seed="):
                    seed = int(fl.split("=", 1)[1])
            assert out_path is not None
            out_path.parent.mkdir(parents=True, exist_ok=True)
            chains = []
            for entry in job["sequences"]:
                kind, body = next(iter(entry.items()))
                if kind == "protein":
                    raw_id = body["id"]
                    ids = raw_id if isinstance(raw_id, list) else [raw_id]
                    for cid in ids:
                        chains.append((cid, body["sequence"]))
            tok_chains = [cid for cid, seq in chains for _ in seq]
            tok_res = [r for _, seq in chains for r in range(1, len(seq) + 1)]
            n = len(tok_chains)
            plddt = 84.0 + (seed % 5)

            if out_path.suffix.lower() == ".cif":
                cif_lines = [
                    f"data_{{out_path.stem}}",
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
                    "_atom_site.auth_asym_id",
                    "_atom_site.pdbx_PDB_model_num",
                ]
                aid = 1
                for e_idx, (cid, seq) in enumerate(chains, start=1):
                    for r_idx in range(1, len(seq) + 1):
                        cif_lines.append(
                            f"ATOM {{aid}} C CA . ALA {{cid}} {{e_idx}} {{r_idx}} ? "
                            f"{{r_idx * 3.8:.3f}} {{e_idx * 4.0:.3f}} 0.000 1.00 {{plddt:.2f}} {{r_idx}} {{cid}} 1"
                        )
                        aid += 1
                cif_lines.append("#")
                out_path.write_text("\\n".join(cif_lines) + "\\n", encoding="utf-8")
            else:
                pdb_lines = []
                aid = 1
                for c_idx, (cid, seq) in enumerate(chains):
                    for r_idx in range(1, len(seq) + 1):
                        pdb_lines.append(
                            f"ATOM  {{aid:5d}}  CA  ALA {{cid:1s}}{{r_idx:4d}}    "
                            f"{{r_idx * 3.8:8.3f}}{{c_idx * 5.0 + 1.0:8.3f}}   0.000  1.00{{plddt:6.2f}}           C"
                        )
                        aid += 1
                    pdb_lines.append("TER")
                pdb_lines.append("END")
                out_path.write_text("\\n".join(pdb_lines) + "\\n", encoding="utf-8")

            stem = out_path.stem
            k = len(chains)
            conf = {{
                "token_plddts": [plddt] * n,
                "pae": [[0.4 if i == j else 2.2 for j in range(n)] for i in range(n)],
                "token_res_ids": tok_res,
                "token_chain_ids": tok_chains,
            }}
            summ = {{
                "mean_plddt": plddt,
                "ptm": 0.79,
                "iptm": 0.62 if k > 1 else None,
                "chain_pair_iptm": [[0.79 if i == j else 0.62 for j in range(k)] for i in range(k)],
            }}
            (out_path.parent / f"{{stem}}_confidences.json").write_text(json.dumps(conf, sort_keys=True), encoding="utf-8")
            (out_path.parent / f"{{stem}}_summary_confidences.json").write_text(json.dumps(summ, sort_keys=True), encoding="utf-8")

        serve_dir = None
        for a in sys.argv[1:]:
            if a.startswith("--serve="):
                serve_dir = Path(a.split("=", 1)[1])
        if serve_dir is None:
            _record({{"event": "cf_ef2_direct", "argv": sys.argv[1:]}})
            _emit(Path(sys.argv[1]), sys.argv[2:])
            sys.exit(0)

        _record({{"event": "cf_ef2_serve_start", "argv": sys.argv[1:]}})
        serve_dir.mkdir(parents=True, exist_ok=True)
        sys.stdout.write(f"cf-ef2: serving {{serve_dir}}\\n")
        sys.stdout.flush()
        while True:
            jobs = sorted(p for p in serve_dir.iterdir() if p.is_file() and p.name.endswith(".job"))
            if not jobs:
                time.sleep(0.01)
                continue
            jp = jobs[0]
            jid = jp.name[:-4]
            lines = [ln.strip() for ln in jp.read_text(encoding="utf-8").splitlines() if ln.strip()]
            jp.unlink(missing_ok=True)
            if lines and lines[0] == "quit":
                _record({{"event": "cf_ef2_serve_quit"}})
                sys.exit(0)
            _record({{"event": "cf_ef2_serve_job", "job_id": jid, "feat_dir": lines[0], "flags": lines[1:]}})
            _emit(Path(lines[0]), lines[1:])
            (serve_dir / f"{{jid}}.log").write_text(f"ok {{jid}}\\n", encoding="utf-8")
            tmp_done = serve_dir / f"{{jid}}.done.tmp"
            tmp_done.write_text("0\\n", encoding="utf-8")
            os.replace(tmp_done, serve_dir / f"{{jid}}.done")
        """,
    )
    return feat_bin, fold_bin


def _prepare_af3_weights(tmp_path: Path, family: str) -> tuple[Path, Path]:
    weights_dir = tmp_path / "cf_weights"
    sub_dir, blob_name = cf_common.FAMILY_BUNDLES[family]
    done = weights_dir / sub_dir / f"{blob_name}.raw" / "done"
    done.parent.mkdir(parents=True, exist_ok=True)
    done.write_text("ok\n", encoding="utf-8")
    ccd = tmp_path / "components.cif"
    ccd.write_text("data_CCD\n", encoding="utf-8")
    return weights_dir, ccd


def _prepare_ef2_weights(tmp_path: Path) -> tuple[Path, Path]:
    weights_dir = tmp_path / "cf_weights"
    (weights_dir / "af3am-esmfold2_1_fast").mkdir(parents=True, exist_ok=True)
    (weights_dir / "af3am-esmfold2_1").mkdir(parents=True, exist_ok=True)
    (weights_dir / "af3am-esmc").mkdir(parents=True, exist_ok=True)
    ccd = tmp_path / "components.cif"
    ccd.write_text("data_CCD\n", encoding="utf-8")
    return weights_dir, ccd


# ---------------------------------------------------------------------------
# R6.1 — run_cf_protenix_adapter.py multi-task --serve + N=1 / multi-GPU direct
# ---------------------------------------------------------------------------

def test_protenix_adapter_multitask_uses_single_serve_and_matches_direct(tmp_path: Path) -> None:
    weights_dir, ccd = _prepare_af3_weights(tmp_path, "protenix2")
    tasks = [
        {"name": "px_alpha", "modelSeeds": [42, 43], "sequences": [{"proteinChain": {"sequence": "ACDEFGHIKL", "count": 1}}]},
        {"name": "px_beta", "modelSeeds": [44], "sequences": [{"proteinChain": {"sequence": "MKTAYIAKQR", "count": 1}}]},
        {"name": "px_gamma", "modelSeeds": [45, 46], "sequences": [{"proteinChain": {"sequence": "GAVLIFWPST", "count": 1}}]},
    ]
    input_json = tmp_path / "protenix_tasks.json"
    input_json.write_text(json.dumps(tasks, indent=2), encoding="utf-8")

    serve_trace = tmp_path / "px_serve_trace.jsonl"
    feat_bin, fold_bin = _make_mock_af3_toolchain(tmp_path, tag="px_serve", trace_file=serve_trace)
    serve_out = tmp_path / "serve_out"
    serve_manifest = tmp_path / "serve_manifest.json"

    # Default multi-task single-GPU call (omitting --seeds to also verify per-task modelSeeds forwarding!)
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_protenix_adapter.py"),
            "--input", str(input_json),
            "--out-dir", str(serve_out),
            "--work-dir", str(tmp_path / "serve_work"),
            "--cf-weights-dir", str(weights_dir),
            "--ccd", str(ccd),
            "--sample", "2",
            "--step", "25",
            "--cycle", "4",
            "--af3-featurise-bin", str(feat_bin),
            "--cf-af3-bin", str(fold_bin),
            "--manifest-out", str(serve_manifest),
        ],
        check=True,
    )

    events = _read_trace(serve_trace)
    assert sum(1 for e in events if e["event"] == "cf_af3_serve_start") == 1
    assert sum(1 for e in events if e["event"] == "cf_af3_direct") == 0
    jobs = [e for e in events if e["event"] == "cf_af3_serve_job"]
    assert len(jobs) == 3
    assert [e["job_id"] for e in jobs] == ["000001", "000002", "000003"]
    assert "--seeds=42,43" in jobs[0]["flags"]
    assert "--seeds=44" in jobs[1]["flags"]
    assert "--seeds=45,46" in jobs[2]["flags"]
    assert any(e["event"] == "cf_af3_serve_quit" for e in events)

    # Compare byte-for-byte against --no-serve direct baseline
    direct_trace = tmp_path / "px_direct_trace.jsonl"
    feat_d, fold_d = _make_mock_af3_toolchain(tmp_path, tag="px_direct", trace_file=direct_trace)
    direct_out = tmp_path / "direct_out"
    direct_manifest = tmp_path / "direct_manifest.json"
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_protenix_adapter.py"),
            "--input", str(input_json),
            "--out-dir", str(direct_out),
            "--work-dir", str(tmp_path / "direct_work"),
            "--cf-weights-dir", str(weights_dir),
            "--ccd", str(ccd),
            "--sample", "2",
            "--step", "25",
            "--cycle", "4",
            "--af3-featurise-bin", str(feat_d),
            "--cf-af3-bin", str(fold_d),
            "--manifest-out", str(direct_manifest),
            "--no-serve",
        ],
        check=True,
    )
    d_events = _read_trace(direct_trace)
    assert sum(1 for e in d_events if e["event"] == "cf_af3_serve_start") == 0
    assert sum(1 for e in d_events if e["event"] == "cf_af3_direct") == 3
    assert _snapshot_tree_hashes(serve_out) == _snapshot_tree_hashes(direct_out)

    ms = json.loads(serve_manifest.read_text(encoding="utf-8"))
    md = json.loads(direct_manifest.read_text(encoding="utf-8"))
    assert ms["schema_name"] == "protenix_cf_run_manifest"
    assert len(ms["tasks"]) == 3
    assert set(ms.keys()) == set(md.keys())
    for k in ("family", "runtime_backend", "producer_dialect", "seeds", "n_sample", "n_step", "n_cycle", "recycles"):
        assert ms[k] == md[k]


def test_protenix_adapter_single_task_and_multigpu_stay_direct(tmp_path: Path) -> None:
    weights_dir, ccd = _prepare_af3_weights(tmp_path, "protenix2")

    # Single task (N=1) stays direct (0 --serve spawns)
    one_json = tmp_path / "one.json"
    one_json.write_text(
        json.dumps([{"name": "px_single", "modelSeeds": [42], "sequences": [{"proteinChain": {"sequence": "ACDEFGH", "count": 1}}]}]),
        encoding="utf-8",
    )
    t1 = tmp_path / "t1.jsonl"
    f1, b1 = _make_mock_af3_toolchain(tmp_path, tag="px_one", trace_file=t1)
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_protenix_adapter.py"),
            "--input", str(one_json),
            "--out-dir", str(tmp_path / "out_one"),
            "--work-dir", str(tmp_path / "work_one"),
            "--cf-weights-dir", str(weights_dir),
            "--ccd", str(ccd),
            "--sample", "1",
            "--step", "10",
            "--cycle", "2",
            "--af3-featurise-bin", str(f1),
            "--cf-af3-bin", str(b1),
        ],
        check=True,
    )
    e1 = _read_trace(t1)
    assert sum(1 for e in e1 if e["event"] == "cf_af3_serve_start") == 0
    assert sum(1 for e in e1 if e["event"] == "cf_af3_direct") == 1

    # Multi-GPU (--gpus 2) with 3 tasks stays direct (never --serve)
    three_json = tmp_path / "three.json"
    three_json.write_text(
        json.dumps([
            {"name": f"px_{i}", "modelSeeds": [42], "sequences": [{"proteinChain": {"sequence": "ACDEFGH", "count": 1}}]}
            for i in range(3)
        ]),
        encoding="utf-8",
    )
    t2 = tmp_path / "t2.jsonl"
    f2, b2 = _make_mock_af3_toolchain(tmp_path, tag="px_mgpu", trace_file=t2)
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_protenix_adapter.py"),
            "--input", str(three_json),
            "--out-dir", str(tmp_path / "out_mgpu"),
            "--work-dir", str(tmp_path / "work_mgpu"),
            "--cf-weights-dir", str(weights_dir),
            "--ccd", str(ccd),
            "--gpus", "2",
            "--sample", "1",
            "--step", "10",
            "--cycle", "2",
            "--af3-featurise-bin", str(f2),
            "--cf-af3-bin", str(b2),
        ],
        check=True,
    )
    e2 = _read_trace(t2)
    assert sum(1 for e in e2 if e["event"] == "cf_af3_serve_start") == 0
    direct_calls = [e for e in e2 if e["event"] == "cf_af3_direct"]
    assert len(direct_calls) == 3
    assert all("--gpus=2" in c["argv"] for c in direct_calls)


# ---------------------------------------------------------------------------
# R6.2 — run_cf_opendde_adapter.py multi-task --serve + N=1 direct
# ---------------------------------------------------------------------------

def test_opendde_adapter_multitask_uses_single_serve_and_single_task_stays_direct(tmp_path: Path) -> None:
    weights_dir, ccd = _prepare_af3_weights(tmp_path, "opendde_v2")
    tasks = [
        {"name": "od_1", "modelSeeds": [101, 102], "sequences": [{"proteinChain": {"sequence": "ACDEFGHIKL", "count": 1}}]},
        {"name": "od_2", "modelSeeds": [101, 102], "sequences": [{"proteinChain": {"sequence": "MKTAYIAKQR", "count": 1}}]},
        {"name": "od_3", "modelSeeds": [101, 102], "sequences": [{"proteinChain": {"sequence": "GAVLIFWPST", "count": 1}}]},
    ]
    input_json = tmp_path / "od_tasks.json"
    input_json.write_text(json.dumps(tasks, indent=2), encoding="utf-8")

    serve_trace = tmp_path / "od_serve_trace.jsonl"
    feat_bin, fold_bin = _make_mock_af3_toolchain(tmp_path, tag="od_serve", trace_file=serve_trace)
    serve_out = tmp_path / "od_serve_out"
    serve_manifest = tmp_path / "od_serve_manifest.json"

    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_opendde_adapter.py"),
            "--input", str(input_json),
            "--out-dir", str(serve_out),
            "--work-dir", str(tmp_path / "od_serve_work"),
            "--cf-weights-dir", str(weights_dir),
            "--ccd", str(ccd),
            "--seeds", "101,102",
            "--sample", "2",
            "--step", "25",
            "--cycle", "4",
            "--af3-featurise-bin", str(feat_bin),
            "--cf-af3-bin", str(fold_bin),
            "--manifest-out", str(serve_manifest),
        ],
        check=True,
    )

    events = _read_trace(serve_trace)
    starts = [e for e in events if e["event"] == "cf_af3_serve_start"]
    assert len(starts) == 1
    assert not any(tok.startswith("--gpus") for tok in starts[0]["argv"])
    assert sum(1 for e in events if e["event"] == "cf_af3_direct") == 0
    jobs = [e for e in events if e["event"] == "cf_af3_serve_job"]
    assert len(jobs) == 3

    # Direct --no-serve parity comparison
    direct_trace = tmp_path / "od_direct_trace.jsonl"
    feat_d, fold_d = _make_mock_af3_toolchain(tmp_path, tag="od_direct", trace_file=direct_trace)
    direct_out = tmp_path / "od_direct_out"
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_opendde_adapter.py"),
            "--input", str(input_json),
            "--out-dir", str(direct_out),
            "--work-dir", str(tmp_path / "od_direct_work"),
            "--cf-weights-dir", str(weights_dir),
            "--ccd", str(ccd),
            "--seeds", "101,102",
            "--sample", "2",
            "--step", "25",
            "--cycle", "4",
            "--af3-featurise-bin", str(feat_d),
            "--cf-af3-bin", str(fold_d),
            "--manifest-out", str(tmp_path / "od_direct_manifest.json"),
            "--no-serve",
        ],
        check=True,
    )
    assert _snapshot_tree_hashes(serve_out) == _snapshot_tree_hashes(direct_out)
    manifest = json.loads(serve_manifest.read_text(encoding="utf-8"))
    assert manifest["schema_name"] == "opendde_run_manifest"
    assert manifest["v2_only"] is True
    assert len(manifest["tasks"]) == 3
    receipt = resolve_opendde_execution_settings({"opendde_checkpoint": "opendde_v2"}, manifest)
    assert receipt["model"] == "opendde"

    # Single-task (N=1) stays direct (0 --serve spawns)
    one_json = tmp_path / "od_one.json"
    one_json.write_text(json.dumps(tasks[:1]), encoding="utf-8")
    t1 = tmp_path / "od_one_trace.jsonl"
    f1, b1 = _make_mock_af3_toolchain(tmp_path, tag="od_one", trace_file=t1)
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_opendde_adapter.py"),
            "--input", str(one_json),
            "--out-dir", str(tmp_path / "od_one_out"),
            "--work-dir", str(tmp_path / "od_one_work"),
            "--cf-weights-dir", str(weights_dir),
            "--ccd", str(ccd),
            "--seeds", "101",
            "--sample", "1",
            "--step", "10",
            "--cycle", "2",
            "--af3-featurise-bin", str(f1),
            "--cf-af3-bin", str(b1),
        ],
        check=True,
    )
    e1 = _read_trace(t1)
    assert sum(1 for e in e1 if e["event"] == "cf_af3_serve_start") == 0
    assert sum(1 for e in e1 if e["event"] == "cf_af3_direct") == 1


# ---------------------------------------------------------------------------
# R6.3 — run_cf_boltz2_adapter.py multi-YAML --serve + PredictTargetComplex YAML
# ---------------------------------------------------------------------------

def test_boltz2_adapter_multiyaml_dir_and_predict_target_complex_serve(tmp_path: Path) -> None:
    import yaml

    bundle = tmp_path / "cf_weights" / "af3am-boltz2"
    bundle.mkdir(parents=True)
    ccd = tmp_path / "components.cif"
    ccd.write_text("data_CCD\n", encoding="utf-8")

    # Gzipped A3M for cand_a
    msa_gz = tmp_path / "cand_a.a3m.gz"
    with gzip.open(msa_gz, "wb") as gz:
        gz.write(b"# meta\n>query\nACDEFGHIKL\n>hit1\nACDEFGHIKM\n")

    yamls_dir = tmp_path / "yamls"
    yamls_dir.mkdir()
    (yamls_dir / "cand_a.yaml").write_text(
        yaml.safe_dump({
            "version": 1,
            "sequences": [{"protein": {"id": ["A"], "sequence": "ACDEFGHIKL", "msa": str(msa_gz)}}],
        }),
        encoding="utf-8",
    )
    # Include a .yml file to confirm both .yaml and .yml discovery!
    (yamls_dir / "cand_b.yml").write_text(
        yaml.safe_dump({
            "version": 1,
            "sequences": [{"protein": {"id": ["A"], "sequence": "MKTAYIAKQR", "msa": "empty"}}],
        }),
        encoding="utf-8",
    )
    # Include a PredictTargetComplex-style protein + DNA + RNA complex YAML via prep_complex_yaml
    complex_cfg = prep_complex_yaml.generate_complex_yaml(
        protein_seq="MQNSHSGVNQ",
        dna_seq="GAATTC",
        rna_seq="AUGCUG",
        protein_id="A",
        dna_id="B",
        rna_id="C",
        use_msa=False,
    )
    complex_yaml = yamls_dir / "target_complex.yaml"
    complex_yaml.write_text(yaml.safe_dump(complex_cfg, sort_keys=False), encoding="utf-8")

    serve_trace = tmp_path / "b2_serve_trace.jsonl"
    feat_bin, fold_bin = _make_mock_af3_toolchain(tmp_path, tag="b2_serve", trace_file=serve_trace)
    serve_out = tmp_path / "boltz_results_yamls" / "predictions"
    serve_flat = tmp_path / "serve_flat"
    serve_manifest = tmp_path / "serve_prod.json"

    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_boltz2_adapter.py"),
            "--input-dir", str(yamls_dir),
            "--output-dir", str(serve_out),
            "--flat-output-dir", str(serve_flat),
            "--output_format", "pdb",
            "--recycling_steps", "2",
            "--sampling_steps", "15",
            "--diffusion_samples", "2",
            "--seed", "19",
            "--bundle", str(bundle),
            "--ccd", str(ccd),
            "--af3-featurise-bin", str(feat_bin),
            "--cf-af3-bin", str(fold_bin),
            "--manifest-output", str(serve_manifest),
            "--manifest-mode", "complex",
            "--producer-sample", "multi_yaml_test",
            "--protein-science-contract-revision", "1",
        ],
        check=True,
    )

    events = _read_trace(serve_trace)
    assert sum(1 for e in events if e["event"] == "cf_af3_serve_start") == 1
    assert sum(1 for e in events if e["event"] == "cf_af3_direct") == 0
    jobs = [e for e in events if e["event"] == "cf_af3_serve_job"]
    assert len(jobs) == 3

    # Verify PredictTargetComplex YAML translated protein + DNA + RNA chains cleanly, and .a3m.gz decoded
    feat_by_name = {e["name"]: e for e in events if e["event"] == "af3_featurise"}
    assert set(feat_by_name.keys()) == {"cand_a", "cand_b", "target_complex"}
    assert feat_by_name["target_complex"]["sequence_kinds"] == ["protein", "dna", "rna"]
    assert feat_by_name["target_complex"]["sequences"][1] == {"dna": {"id": "B", "sequence": "GAATTC"}}
    assert feat_by_name["target_complex"]["sequences"][2] == {"rna": {"id": "C", "sequence": "AUGCUG"}}
    assert ">hit1\nACDEFGHIKM\n" in feat_by_name["cand_a"]["sequences"][0]["protein"]["unpairedMsa"]

    # Expected boltz_results_yamls/predictions/<stem>/* layout
    for stem in ("cand_a", "cand_b", "target_complex"):
        assert (serve_out / stem / f"{stem}_model_0.pdb").is_file()
        assert (serve_out / stem / f"{stem}_model_0_confidences.json").is_file()
        assert (serve_out / stem / f"{stem}_model_0_summary_confidences.json").is_file()
        assert (serve_out / stem / f"{stem}_model_1.pdb").is_file()

    # Byte-for-byte parity vs --no-serve direct baseline
    direct_trace = tmp_path / "b2_direct_trace.jsonl"
    feat_d, fold_d = _make_mock_af3_toolchain(tmp_path, tag="b2_direct", trace_file=direct_trace)
    direct_out = tmp_path / "direct_predictions"
    direct_flat = tmp_path / "direct_flat"
    direct_manifest = tmp_path / "direct_prod.json"
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_boltz2_adapter.py"),
            "--input-dir", str(yamls_dir),
            "--output-dir", str(direct_out),
            "--flat-output-dir", str(direct_flat),
            "--output-format", "pdb",
            "--recycling-steps", "2",
            "--sampling-steps", "15",
            "--diffusion-samples", "2",
            "--seed", "19",
            "--bundle", str(bundle),
            "--ccd", str(ccd),
            "--af3-featurise-bin", str(feat_d),
            "--cf-af3-bin", str(fold_d),
            "--manifest-output", str(direct_manifest),
            "--manifest-mode", "complex",
            "--producer-sample", "multi_yaml_test",
            "--protein-science-contract-revision", "1",
            "--no-serve",
        ],
        check=True,
    )
    assert _snapshot_tree_hashes(serve_out) == _snapshot_tree_hashes(direct_out)
    assert _snapshot_tree_hashes(serve_flat) == _snapshot_tree_hashes(direct_flat)
    assert serve_manifest.read_bytes() == direct_manifest.read_bytes()

    # Single-YAML (N=1) stays direct (0 --serve spawns)
    one_trace = tmp_path / "b2_one_trace.jsonl"
    f1, b1 = _make_mock_af3_toolchain(tmp_path, tag="b2_one", trace_file=one_trace)
    one_out = tmp_path / "boltz_results_complex" / "predictions"
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_boltz2_adapter.py"),
            "--yaml", str(complex_yaml),
            "--output-dir", str(one_out),
            "--output_format", "pdb",
            "--recycling_steps", "2",
            "--sampling_steps", "10",
            "--diffusion_samples", "1",
            "--bundle", str(bundle),
            "--ccd", str(ccd),
            "--af3-featurise-bin", str(f1),
            "--cf-af3-bin", str(b1),
        ],
        check=True,
    )
    e1 = _read_trace(one_trace)
    assert sum(1 for e in e1 if e["event"] == "cf_af3_serve_start") == 0
    assert sum(1 for e in e1 if e["event"] == "cf_af3_direct") == 1
    assert (one_out / "target_complex" / "target_complex_model_0.pdb").is_file()

    # Multi-GPU (--gpu-count 2) on 3 YAMLs stays on direct path (0 --serve spawns)
    mgpu_trace = tmp_path / "b2_mgpu_trace.jsonl"
    fm, bm = _make_mock_af3_toolchain(tmp_path, tag="b2_mgpu", trace_file=mgpu_trace)
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_boltz2_adapter.py"),
            "--input-dir", str(yamls_dir),
            "--output-dir", str(tmp_path / "mgpu_preds"),
            "--output-format", "pdb",
            "--recycling-steps", "1",
            "--sampling-steps", "5",
            "--diffusion-samples", "1",
            "--gpu-count", "2",
            "--bundle", str(bundle),
            "--ccd", str(ccd),
            "--af3-featurise-bin", str(fm),
            "--cf-af3-bin", str(bm),
        ],
        check=True,
    )
    em = _read_trace(mgpu_trace)
    assert sum(1 for e in em if e["event"] == "cf_af3_serve_start") == 0
    mgpu_direct = [e for e in em if e["event"] == "cf_af3_direct"]
    assert len(mgpu_direct) == 3
    assert all("--gpus=2" in e["argv"] for e in mgpu_direct)


# ---------------------------------------------------------------------------
# R6.4 — run_cf_esmfold2_adapter.py multi-entry --serve + N=1 direct
# ---------------------------------------------------------------------------

def test_esmfold2_adapter_multientry_fasta_and_manifest_serve_vs_single(tmp_path: Path) -> None:
    weights_dir, ccd = _prepare_ef2_weights(tmp_path)

    fasta = tmp_path / "multi.fasta"
    fasta.write_text(
        ">entry_alpha desc\nACDEFG\n"
        ">entry_beta\nMKTAYI\n"
        ">entry_gamma\nGAVLIF\n",
        encoding="utf-8",
    )

    serve_trace = tmp_path / "ef2_serve_trace.jsonl"
    feat_bin, fold_bin = _make_mock_ef2_toolchain(tmp_path, tag="ef2_serve", trace_file=serve_trace)
    serve_out = tmp_path / "ef2_serve_out"

    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_esmfold2_adapter.py"),
            "--fasta", str(fasta),
            "--output-dir", str(serve_out),
            "--model-variant", "fast",
            "--num-loops", "1",
            "--num-sampling-steps", "10",
            "--num-diffusion-samples", "2",
            "--seed", "7",
            "--device", "cuda",
            "--weights-dir", str(weights_dir),
            "--ccd", str(ccd),
            "--ef2-featurise-bin", str(feat_bin),
            "--cf-ef2-bin", str(fold_bin),
        ],
        check=True,
    )

    events = _read_trace(serve_trace)
    assert sum(1 for e in events if e["event"] == "cf_ef2_serve_start") == 1
    assert sum(1 for e in events if e["event"] == "cf_ef2_direct") == 0
    jobs = [e for e in events if e["event"] == "cf_ef2_serve_job"]
    assert len(jobs) == 6  # 3 entries x 2 diffusion samples
    assert any(e["event"] == "cf_ef2_serve_quit" for e in events)

    # Compare outputs against --no-serve direct baseline
    direct_trace = tmp_path / "ef2_direct_trace.jsonl"
    feat_d, fold_d = _make_mock_ef2_toolchain(tmp_path, tag="ef2_direct", trace_file=direct_trace)
    direct_out = tmp_path / "ef2_direct_out"
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_esmfold2_adapter.py"),
            "--fasta", str(fasta),
            "--output-dir", str(direct_out),
            "--model-variant", "fast",
            "--num-loops", "1",
            "--num-sampling-steps", "10",
            "--num-diffusion-samples", "2",
            "--seed", "7",
            "--device", "cuda",
            "--weights-dir", str(weights_dir),
            "--ccd", str(ccd),
            "--ef2-featurise-bin", str(feat_d),
            "--cf-ef2-bin", str(fold_d),
            "--no-serve",
        ],
        check=True,
    )
    d_events = _read_trace(direct_trace)
    assert sum(1 for e in d_events if e["event"] == "cf_ef2_serve_start") == 0
    assert sum(1 for e in d_events if e["event"] == "cf_ef2_direct") == 6

    for name in ("entry_alpha", "entry_beta", "entry_gamma"):
        for fname in (
            f"{name}_000.pdb",
            f"{name}_001.pdb",
            f"{name}_000.metrics.json",
            f"{name}_001.metrics.json",
            "summary.tsv",
            "manifest.json",
        ):
            assert (serve_out / name / fname).read_bytes() == (direct_out / name / fname).read_bytes()

    # Single-entry (N=1 via 1-record FASTA and via --sequence) stays direct (0 --serve spawns)
    single_fasta = tmp_path / "single.fasta"
    single_fasta.write_text(">only_one\nACDEFG\n", encoding="utf-8")
    one_trace = tmp_path / "ef2_one_trace.jsonl"
    f1, b1 = _make_mock_ef2_toolchain(tmp_path, tag="ef2_one", trace_file=one_trace)
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_esmfold2_adapter.py"),
            "--fasta", str(single_fasta),
            "--output-dir", str(tmp_path / "ef2_one_out"),
            "--model-variant", "fast",
            "--num-loops", "1",
            "--num-sampling-steps", "10",
            "--num-diffusion-samples", "1",
            "--seed", "7",
            "--device", "cuda",
            "--weights-dir", str(weights_dir),
            "--ccd", str(ccd),
            "--ef2-featurise-bin", str(f1),
            "--cf-ef2-bin", str(b1),
        ],
        check=True,
    )
    e1 = _read_trace(one_trace)
    assert sum(1 for e in e1 if e["event"] == "cf_ef2_serve_start") == 0
    assert sum(1 for e in e1 if e["event"] == "cf_ef2_direct") == 1
    assert (tmp_path / "ef2_one_out" / "only_one_000.pdb").is_file()

    # 3-entry --batch-manifest spawns cf-ef2 --serve exactly once
    bm_json = tmp_path / "ef2_batch_manifest.json"
    bm_json.write_text(
        json.dumps({
            "entries": [
                {"sequence_name": "bm_1", "sequence": "ACDEFG"},
                {"sequence_name": "bm_2", "sequence": "MKTAYI"},
                {"sequence_name": "bm_3", "sequence": "GAVLIF"},
            ]
        }),
        encoding="utf-8",
    )
    bm_trace = tmp_path / "ef2_bm_trace.jsonl"
    fbm, bbm = _make_mock_ef2_toolchain(tmp_path, tag="ef2_bm", trace_file=bm_trace)
    bm_out = tmp_path / "ef2_bm_out"
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_esmfold2_adapter.py"),
            "--batch-manifest", str(bm_json),
            "--output-dir", str(bm_out),
            "--model-variant", "fast",
            "--num-loops", "1",
            "--num-sampling-steps", "10",
            "--num-diffusion-samples", "1",
            "--seed", "3",
            "--device", "cuda",
            "--weights-dir", str(weights_dir),
            "--ccd", str(ccd),
            "--ef2-featurise-bin", str(fbm),
            "--cf-ef2-bin", str(bbm),
        ],
        check=True,
    )
    ebm = _read_trace(bm_trace)
    assert sum(1 for e in ebm if e["event"] == "cf_ef2_serve_start") == 1
    assert sum(1 for e in ebm if e["event"] == "cf_ef2_direct") == 0
    assert sum(1 for e in ebm if e["event"] == "cf_ef2_serve_job") == 3
    for name in ("bm_1", "bm_2", "bm_3"):
        assert (bm_out / name / f"{name}_000.pdb").is_file()
        assert (bm_out / name / f"{name}_000.metrics.json").is_file()

    # Direct single --sequence (N=1) stays single-shot (0 --serve spawns)
    seq_trace = tmp_path / "ef2_seq_trace.jsonl"
    fs, bs = _make_mock_ef2_toolchain(tmp_path, tag="ef2_seq", trace_file=seq_trace)
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_cf_esmfold2_adapter.py"),
            "--sequence", "ACDEFG",
            "--sequence-name", "solo_seq",
            "--output-dir", str(tmp_path / "ef2_solo_out"),
            "--model-variant", "fast",
            "--num-loops", "1",
            "--num-sampling-steps", "10",
            "--num-diffusion-samples", "1",
            "--seed", "3",
            "--device", "cuda",
            "--weights-dir", str(weights_dir),
            "--ccd", str(ccd),
            "--ef2-featurise-bin", str(fs),
            "--cf-ef2-bin", str(bs),
        ],
        check=True,
    )
    es = _read_trace(seq_trace)
    assert sum(1 for e in es if e["event"] == "cf_ef2_serve_start") == 0
    assert sum(1 for e in es if e["event"] == "cf_ef2_direct") == 1


# ---------------------------------------------------------------------------
# R9 — run_binder_blind_pose.py --use-colabfold-cuda (stdlib-only + contract)
# ---------------------------------------------------------------------------

def test_binder_blind_pose_colabfold_cuda_stdlib_only_serve(tmp_path: Path) -> None:
    """Prove run_binder_blind_pose.py --use-colabfold-cuda runs inside pure stdlib-only Python,
    spawns cf-ef2 --serve ONCE for 3 selected candidates (both PDB & mmCIF), and writes exact
    blind_pose_results contract."""
    weights_dir, ccd = _prepare_ef2_weights(tmp_path)

    # Create an import-blocker sitecustomize.py that forbids Bio, numpy, yaml, torch, esm
    blocker_dir = tmp_path / "stdlib_only_site"
    blocker_dir.mkdir()
    (blocker_dir / "sitecustomize.py").write_text(
        textwrap.dedent("""
        import sys

        _BLOCKED = {"Bio", "numpy", "yaml", "torch", "esm"}

        class _StdlibOnlyBlocker:
            def find_spec(self, fullname, path=None, target=None):
                root = fullname.split(".", 1)[0]
                if root in _BLOCKED:
                    raise ImportError(f"Blocked non-stdlib import in stdlib-only test: {fullname}")
                return None

        sys.meta_path.insert(0, _StdlibOnlyBlocker())
        """),
        encoding="utf-8",
    )

    staged = tmp_path / "staged"
    staged.mkdir()
    # 2 PDB candidates + 1 mmCIF candidate (each also carrying an unrelated target chain T that MUST NOT leak!)
    (staged / "candidate-0000.pdb").write_text(
        _make_pdb("B", ["ALA", "GLY", "VAL"], offset=100) + _make_pdb("T", ["TRP"], offset=900),
        encoding="utf-8",
    )
    (staged / "candidate-0001.pdb").write_text(
        _make_pdb("B", ["LEU", "ILE", "SER"], offset=200) + _make_pdb("T", ["TRP"], offset=900),
        encoding="utf-8",
    )
    (staged / "candidate-0002.cif").write_text(
        _make_cif([("B", ["PHE", "TYR", "ALA"]), ("T", ["TRP"])], offset=300),
        encoding="utf-8",
    )
    target_cif = tmp_path / "target.cif"
    target_cif.write_text(_make_cif([("T", ["TYR", "PRO"])], offset=10), encoding="utf-8")

    selection_manifest = tmp_path / "selection.json"
    selection_manifest.write_text(
        json.dumps({
            "schema_version": 1,
            "target_chains": ["T"],
            "candidates": [
                {"candidate_key": "candidate-0000", "source_pdb": "candidate-0000.pdb", "binder_chains": ["B"]},
                {"candidate_key": "candidate-0001", "source_pdb": "candidate-0001.pdb", "binder_chains": ["B"]},
                {"candidate_key": "candidate-0002", "source_pdb": "candidate-0002.cif", "binder_chains": ["B"]},
            ],
        }),
        encoding="utf-8",
    )

    trace_file = tmp_path / "bp_stdlib_trace.jsonl"
    feat_bin, fold_bin = _make_mock_ef2_toolchain(tmp_path, tag="bp_stdlib", trace_file=trace_file)
    out_dir = tmp_path / "blind_pose_results"

    env = os.environ.copy()
    env["PYTHONPATH"] = str(blocker_dir)
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_binder_blind_pose.py"),
            "--selection-manifest", str(selection_manifest),
            "--candidate-dir", str(staged),
            "--target-pdb", str(target_cif),
            "--output-dir", str(out_dir),
            "--model-variant", "fast",
            "--num-loops", "1",
            "--num-sampling-steps", "15",
            "--num-diffusion-samples", "2",
            "--seed", "11",
            "--device", "cuda",
            "--use-colabfold-cuda",
            "--cf-weights-dir", str(weights_dir),
            "--cf-ccd", str(ccd),
            "--ef2-featurise-bin", str(feat_bin),
            "--cf-ef2-bin", str(fold_bin),
        ],
        check=True,
        env=env,
    )

    events = _read_trace(trace_file)
    assert sum(1 for e in events if e["event"] == "cf_ef2_serve_start") == 1
    assert sum(1 for e in events if e["event"] == "cf_ef2_direct") == 0
    jobs = [e for e in events if e["event"] == "cf_ef2_serve_job"]
    assert len(jobs) == 6  # 3 candidates x 2 diffusion samples
    assert any(e["event"] == "cf_ef2_serve_quit" for e in events)

    # Confirm exact sequence-only compilation (declared target YP, never candidate's W!)
    featurised = {e["name"]: e["sequences"] for e in events if e["event"] == "ef2_featurise"}
    assert featurised["candidate-0000"] == [
        {"protein": {"id": "B", "sequence": "AGV"}},
        {"protein": {"id": "T", "sequence": "YP"}},
    ]
    assert featurised["candidate-0001"] == [
        {"protein": {"id": "B", "sequence": "LIS"}},
        {"protein": {"id": "T", "sequence": "YP"}},
    ]
    assert featurised["candidate-0002"] == [
        {"protein": {"id": "B", "sequence": "FYA"}},
        {"protein": {"id": "T", "sequence": "YP"}},
    ]

    # Exact blind_pose_results directory layout with ZERO stray temp/serve folders
    assert sorted(p.name for p in out_dir.iterdir()) == [
        "blind_pose_receipt.json",
        "candidate-0000",
        "candidate-0001",
        "candidate-0002",
    ]
    receipt = json.loads((out_dir / "blind_pose_receipt.json").read_text(encoding="utf-8"))
    assert receipt["schema_version"] == 1
    assert receipt["assessment"] == "blind_pose_sequence_only_complex_cofold"
    assert receipt["predictor"] == "esmfold2"
    assert receipt["target_pdb"] == "target.cif"
    assert len(receipt["records"]) == 6
    for rec in receipt["records"]:
        assert rec["cif"].endswith(".cif")
        assert rec["metrics"].endswith(".metrics.json")
        assert rec["classification"] == "unclassified"
        assert (out_dir / rec["cif"]).is_file()
        assert (out_dir / rec["metrics"]).is_file()
        assert rec["raw_metrics"]["scalar_dialect"] == "colabfold_cuda_ef2_v1"
        assert rec["raw_metrics"]["cif"] == f"{rec['sample_id']}.cif"


@pytest.mark.asyncio
async def test_binder_blind_pose_colabfold_cuda_publish_and_readback_plus_single_direct(tmp_path: Path, monkeypatch) -> None:
    """End-to-end verification through services.binder_blind_pose_selected (prepare -> run -> publish -> readback)
    plus single-candidate N=1 direct check."""
    weights_dir, ccd = _prepare_ef2_weights(tmp_path)
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    monkeypatch.setattr(selected_svc, "get_inputs_dir", lambda: inputs)
    monkeypatch.setattr(selected_svc, "get_allowed_roots", lambda: {"inputs": inputs})
    monkeypatch.setattr(selected_svc, "resolve_runtime_data_path", lambda p: Path(p).resolve())

    designs = []
    for idx, res in enumerate((["ALA", "GLY"], ["VAL", "LEU"], ["SER", "THR"])):
        pdb_p = inputs / f"design-{idx}.pdb"
        pdb_p.write_text(_make_pdb("B", res, offset=idx * 100) + _make_pdb("T", ["TRP"], offset=900), encoding="utf-8")
        designs.append(SimpleNamespace(id=f"design-{idx}", job_id="source", pdb_path=str(pdb_p)))
    target = inputs / "target.pdb"
    target.write_text(_make_pdb("T", ["TYR", "PHE"], offset=10), encoding="utf-8")
    source_job = SimpleNamespace(id="source", model_id="proteinmpnn", params={"target_pdb": str(target)}, lineage_root_job_id=None)

    snapshot_dir = inputs / "selected_3"
    binding = selected_svc.prepare_selected(
        source_job,
        designs,
        target_pdb=str(target),
        binder_chains={d.id: ["B"] for d in designs},
        target_chains=["T"],
        directory=snapshot_dir,
    )
    launch = selected_svc.launch_params(
        snapshot_dir,
        variant="fast",
        model_id_or_path="",
        num_loops=1,
        num_sampling_steps=20,
        num_diffusion_samples=1,
        seed=5,
    )

    trace_3 = tmp_path / "bp_pub_trace.jsonl"
    feat_3, fold_3 = _make_mock_ef2_toolchain(tmp_path, tag="bp_pub", trace_file=trace_3)
    output_root = tmp_path / "results_3"

    blind_pose_script.run(
        snapshot_dir / "selection.json",
        snapshot_dir,
        snapshot_dir / "target.pdb",
        output_root / "blind_pose_results",
        model_variant="fast",
        model_id_or_path="",
        num_loops=1,
        num_sampling_steps=20,
        num_diffusion_samples=1,
        seed=5,
        device="cuda",
        runner=SCRIPTS_DIR / "run_esmfold2_inference.py",
        use_colabfold_cuda=True,
        cf_weights_dir=weights_dir,
        cf_ccd=ccd,
        ef2_featurise_bin=str(feat_3),
        cf_ef2_bin=str(fold_3),
    )

    events_3 = _read_trace(trace_3)
    assert sum(1 for e in events_3 if e["event"] == "cf_ef2_serve_start") == 1
    assert sum(1 for e in events_3 if e["event"] == "cf_ef2_direct") == 0
    assert sum(1 for e in events_3 if e["event"] == "cf_ef2_serve_job") == 3

    class _Result:
        def __init__(self, rows):
            self._rows = rows
        def all(self):
            return self._rows

    class _Session:
        def __init__(self):
            self.artifacts = []
        def add(self, row):
            self.artifacts.append(row)
        async def flush(self):
            pass
        async def scalars(self, _query):
            return _Result(self.artifacts)

    child = SimpleNamespace(
        id="child-cf",
        params={selected_svc.KEY: binding, **launch},
        provenance={},
        retry_count=0,
        remote_attempt_id=None,
        output_dir=str(output_root),
    )
    session = _Session()
    published = await selected_svc.publish_selected(child, output_root, session)
    assert len(published["records"]) == 3
    reopened = await selected_svc.read_selected(child, session)
    assert [row["design_id"] for row in reopened["records"]] == ["design-0", "design-1", "design-2"]
    assert all(row["raw_metrics"]["scalar_dialect"] == "colabfold_cuda_ef2_v1" for row in reopened["records"])
    assert len(session.artifacts) == 3 * 4 + 1

    # Single-candidate (N=1, samples=1) uses direct single-shot invocation (0 --serve spawns!)
    snap_1 = inputs / "selected_1"
    selected_svc.prepare_selected(
        source_job,
        designs[:1],
        target_pdb=str(target),
        binder_chains={designs[0].id: ["B"]},
        target_chains=["T"],
        directory=snap_1,
    )
    trace_1 = tmp_path / "bp_one_trace.jsonl"
    feat_1, fold_1 = _make_mock_ef2_toolchain(tmp_path, tag="bp_one", trace_file=trace_1)
    blind_pose_script.run(
        snap_1 / "selection.json",
        snap_1,
        snap_1 / "target.pdb",
        tmp_path / "results_1" / "blind_pose_results",
        model_variant="fast",
        model_id_or_path="",
        num_loops=1,
        num_sampling_steps=10,
        num_diffusion_samples=1,
        seed=5,
        device="cuda",
        runner=SCRIPTS_DIR / "run_esmfold2_inference.py",
        use_colabfold_cuda=True,
        cf_weights_dir=weights_dir,
        cf_ccd=ccd,
        ef2_featurise_bin=str(feat_1),
        cf_ef2_bin=str(fold_1),
    )
    e1 = _read_trace(trace_1)
    assert sum(1 for e in e1 if e["event"] == "cf_ef2_serve_start") == 0
    assert sum(1 for e in e1 if e["event"] == "cf_ef2_direct") == 1
