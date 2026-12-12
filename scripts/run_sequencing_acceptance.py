#!/usr/bin/env python3
"""Portable real-data, real-tool sequencing acceptance runner (Tiers A, B, C).

Zero mocks, zero hardcoded host paths. Discovers local toolchains via CLI flags,
environment variables (BMS_DATA, BMS_APPTAINER_DIR, BMS_CONTAINER_DIR, BMS_WEIGHTS,
BMS_DORADO_SIF, BMS_DORADO_WEIGHTS_DIR, BMS_API_PYTHON), optional XDG/repo env files,
and standard PATH/home locations.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
API_ROOT = REPO_ROOT / "platform" / "api"
SCRIPTS_ROOT = REPO_ROOT / "scripts"


@dataclass
class CheckResult:
    name: str
    tier: str
    status: str  # passed | failed | skipped_unprovisioned
    duration_s: float
    metrics: dict[str, Any] = field(default_factory=dict)
    detail: str = ""


def _load_optional_env_files() -> dict[str, str]:
    """Load optional key=value hints from ~/.config/biomodstack/env or <repo>/.env."""
    hints: dict[str, str] = {}
    xdg = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    for env_file in (xdg / "biomodstack" / "env", REPO_ROOT / ".env"):
        if not env_file.is_file():
            continue
        for raw in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            k, v = line.split("=", 1)
            hints.setdefault(k.strip(), v.strip().strip("'\""))
    return hints


def _env_or_hint(key: str, hints: dict[str, str], default: str = "") -> str:
    return os.environ.get(key) or hints.get(key) or default


def _discover_python(explicit: str | None, hints: dict[str, str]) -> str:
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    if env_py := _env_or_hint("BMS_API_PYTHON", hints):
        candidates.append(env_py)
    venv_py = API_ROOT / ".venv" / "bin" / "python"
    if venv_py.is_file():
        candidates.append(str(venv_py))
    candidates.append(sys.executable)
    for cand in candidates:
        if cand and Path(cand).is_file():
            return cand
    return sys.executable


def _discover_apptainer(explicit: str | None) -> str | None:
    if explicit and Path(explicit).is_file():
        return explicit
    for name in ("apptainer", "singularity"):
        found = shutil.which(name)
        if found:
            return found
    local_bin = Path.home() / ".local" / "bin"
    for name in ("apptainer", "singularity"):
        cand = local_bin / name
        if cand.is_file():
            return str(cand)
    return None


def _discover_container_cli(explicit: str | None) -> str | None:
    if explicit:
        return shutil.which(explicit) or (explicit if Path(explicit).is_file() else None)
    for name in ("docker", "podman"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _discover_dorado_sif(explicit: str | None, hints: dict[str, str]) -> Path | None:
    cands: list[Path] = []
    if explicit:
        cands.append(Path(explicit))
    if env_sif := _env_or_hint("BMS_DORADO_SIF", hints):
        cands.append(Path(env_sif))
    for var in ("BMS_APPTAINER_DIR", "BMS_CONTAINER_DIR"):
        if base := _env_or_hint(var, hints):
            cands.append(Path(base) / "dorado.sif")
    bms_data = Path(_env_or_hint("BMS_DATA", hints, str(Path.home() / ".biomodstack")))
    cands.extend([
        bms_data / "apptainer" / "dorado.sif",
        bms_data / "containers" / "dorado.sif",
        REPO_ROOT / "containers" / "dorado.sif",
    ])
    for p in cands:
        if p.is_file():
            return p.resolve()
    return None


def _discover_dorado_weights(explicit: str | None, hints: dict[str, str]) -> Path | None:
    cands: list[Path] = []
    if explicit:
        cands.append(Path(explicit))
    if env_w := _env_or_hint("BMS_DORADO_WEIGHTS_DIR", hints):
        cands.append(Path(env_w))
    if w_root := _env_or_hint("BMS_WEIGHTS", hints):
        cands.extend([Path(w_root) / "dorado" / "2.1.2", Path(w_root)])
    bms_data = Path(_env_or_hint("BMS_DATA", hints, str(Path.home() / ".biomodstack")))
    cands.append(bms_data / "weights" / "dorado" / "2.1.2")
    for p in cands:
        if p.is_dir() and any(p.glob("dna_r10.4.1_*")):
            return p.resolve()
    return None


def _has_cuda_gpu() -> bool:
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return False
    res = subprocess.run([nvidia_smi, "-L"], capture_output=True, text=True, timeout=10)
    return res.returncode == 0 and "GPU " in res.stdout


def _run(cmd: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, capture_output=True, text=True, timeout=timeout)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _docker_image_exists(cli: str, image: str) -> bool:
    res = _run([cli, "image", "inspect", image], timeout=20)
    return res.returncode == 0


def _run_check(name: str, tier: str, fn) -> CheckResult:
    t0 = time.monotonic()
    try:
        status, metrics, detail = fn()
        return CheckResult(name=name, tier=tier, status=status, duration_s=round(time.monotonic() - t0, 3), metrics=metrics, detail=detail)
    except Exception as exc:
        return CheckResult(name=name, tier=tier, status="failed", duration_s=round(time.monotonic() - t0, 3), detail=f"{type(exc).__name__}: {exc}")


def _apptainer_bind_args(*paths: Path) -> list[str]:
    seen: set[str] = set()
    args: list[str] = []
    for p in paths:
        parent = str((p if p.is_dir() else p.parent).resolve())
        if parent not in seen:
            seen.add(parent)
            args.extend(["--bind", f"{parent}:{parent}"])
    return args


# ---------------------------------------------------------------------------
# Tier A checks
# ---------------------------------------------------------------------------
def _check_tier_a_corpus(corpus: Path) -> tuple[str, dict[str, Any], str]:
    syn = corpus / "synthetic"
    gt_path = syn / "ground_truth.json"
    manifest = syn / "manifest.sha256"
    if not gt_path.is_file():
        raise FileNotFoundError(f"Missing synthetic ground_truth.json under {syn}")
    verified = 0
    if manifest.is_file():
        for line in manifest.read_text(encoding="utf-8").splitlines():
            parts = line.strip().split()
            if len(parts) < 2:
                continue
            expected, rel = parts[0], parts[1].lstrip("*")
            target = syn / rel
            if not target.is_file():
                raise FileNotFoundError(f"Missing synthetic corpus file: {rel}")
            actual = _sha256_file(target)
            if actual != expected:
                raise AssertionError(f"SHA-256 mismatch for {rel}: {actual} != {expected}")
            verified += 1
    gt = json.loads(gt_path.read_text(encoding="utf-8"))
    return "passed", {"synthetic_manifest_verified_files": verified, "schema": gt.get("schema")}, f"Verified {verified} synthetic corpus SHA-256 entries"


def _check_tier_a_read_report_and_mods(corpus: Path, work: Path, py_bin: str) -> tuple[str, dict[str, Any], str]:
    syn = corpus / "synthetic"
    gt = json.loads((syn / "ground_truth.json").read_text(encoding="utf-8"))
    out_dir = work / "tier_a_read_reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    report_script = SCRIPTS_ROOT / "build_ont_read_report.py"

    def run_report(bam_name: str, molecule: str = "dna") -> dict[str, Any]:
        out_json = out_dir / f"{bam_name}.report.json"
        cmd = [py_bin, str(report_script), "--bam", str(syn / bam_name), "--output", str(out_json), "--molecule-type", molecule, "--backend", "pysam"]
        res = _run(cmd, timeout=60)
        if res.returncode != 0:
            raise RuntimeError(f"build_ont_read_report failed on {bam_name}: {res.stderr}")
        return json.loads(out_json.read_text(encoding="utf-8"))

    dna_code_map = {"A+a": "A+6mA", "C+h": "C+5hmC", "C+m": "C+5mC"}
    rna_code_map = {"A+a": "A+m6A", "A+17596": "A+inosine", "C+m": "C+m5C", "T+17802": "U+pseU"}

    # 1. Explicit '?' mode DNA mods
    qmark_gt = gt["fixture_c_mm_ml_modifications"]["dna_explicit_qmark"]
    qmark_rep = run_report(qmark_gt["bam"], "dna")
    qmark_by_code = {row["code"]: row for row in qmark_rep["modifications"]["by_code"]}
    for raw_code, expected in qmark_gt["codes"].items():
        code = dna_code_map.get(raw_code, raw_code)
        obs = qmark_by_code[code]["modified_fraction"]
        assert abs(obs - expected["true_fraction_over_canonical"]) < 1e-4, f"{code} qmark {obs} != {expected['true_fraction_over_canonical']}"
        assert abs(obs - expected["inflated_fraction_over_emitted_bug_baseline"]) > 0.25

    # 2. Implicit '.' mode DNA mods (including unmethylated reads)
    dot_gt = gt["fixture_c_mm_ml_modifications"]["dna_implicit_dot"]
    dot_rep = run_report(dot_gt["bam"], "dna")
    dot_by_code = {row["code"]: row for row in dot_rep["modifications"]["by_code"]}
    for raw_code, expected in dot_gt["codes"].items():
        code = dna_code_map.get(raw_code, raw_code)
        obs = dot_by_code[code]["modified_fraction"]
        assert abs(obs - expected["true_fraction_all_reads"]) < 1e-4, f"{code} dot {obs} != {expected['true_fraction_all_reads']}"

    # 3. RNA mods (ChEBI + code)
    rna_gt = gt["fixture_c_mm_ml_modifications"]["rna_m6a_pseu"]
    rna_rep = run_report(rna_gt["bam"], "rna")
    assert rna_rep["molecule_type"] == "rna"
    rna_by_code = {row["code"]: row for row in rna_rep["modifications"]["by_code"]}
    for raw_code, expected in rna_gt["codes"].items():
        code = rna_code_map.get(raw_code, raw_code)
        obs = rna_by_code[code]["modified_fraction"]
        assert abs(obs - expected["true_fraction_over_canonical"]) < 1e-4, f"{code} rna {obs} != {expected['true_fraction_over_canonical']}"

    # 4. Reverse-strand error-space Q + primary/sec/supp/unmapped counts
    rev_gt = gt["fixture_a_alignment_and_cigar"]["reverse_strand_bam"]
    rev_rep = run_report(rev_gt["bam"], "dna")
    mean_q = rev_rep["mean_qscore"]
    # build_ont_read_report includes all primary reads (16 mapped + 2 unmapped = 18 -> 12.455 vs mapped-only 12.398),
    # far from the buggy arithmetic mean of 20.0.
    assert abs(mean_q - rev_gt["primary_error_space_mean_q_base_weighted"]) < 0.1, f"mean_q={mean_q}"
    assert abs(mean_q - rev_gt["primary_arithmetic_mean_q"]) > 5.0
    assert rev_rep["alignment"]["mapped_reads"] == rev_gt["primary_reads"]
    assert rev_rep["alignment"]["unmapped_reads"] == rev_gt["unmapped_reads"]
    assert rev_rep["alignment"]["secondary_records"] == rev_gt["secondary_reads"]
    assert rev_rep["alignment"]["supplementary_records"] == rev_gt["supplementary_reads"]
    assert rev_rep["reads"] == rev_gt["primary_reads"] + rev_gt["unmapped_reads"]
    assert rev_rep["n50_read_length_bp"] == rev_gt["primary_n50"]

    # 5. Spliced RNA poly(A)
    spl_gt = gt["fixture_a_alignment_and_cigar"]["spliced_rna_cigar_n"]
    spl_rep = run_report(spl_gt["bam"], "rna")
    assert spl_rep["reads"] == spl_gt["read_count"]
    assert abs(spl_rep["poly_a"]["mean_tail_nt"] - spl_gt["polya_mean_bp"]) < 0.05

    return "passed", {
        "qmark_C_5mC_fraction": qmark_by_code["C+5mC"]["modified_fraction"],
        "dot_C_5mC_fraction": dot_by_code["C+5mC"]["modified_fraction"],
        "rna_U_pseU_fraction": rna_by_code["U+pseU"]["modified_fraction"],
        "reverse_bam_error_space_mean_q": mean_q,
        "spliced_rna_polya_mean_nt": spl_rep["poly_a"]["mean_tail_nt"],
    }, "All 5 synthetic read-report/mod/error-space-Q/poly(A) controls matched ground_truth.json"


def _check_tier_a_dimer_support_ab1_igv(
    corpus: Path, work: Path, py_bin: str, apptainer: str | None, dorado_sif: Path | None,
) -> tuple[str, dict[str, Any], str]:
    syn = corpus / "synthetic"
    gt = json.loads((syn / "ground_truth.json").read_text(encoding="utf-8"))
    out_dir = work / "tier_a_dimer_igv"
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Single-ref origin-wrap canonicalization + dimer split canonical outputs (4/14 = 0.285714)
    dimer_gt = gt["fixture_b_circular_dimer_and_wrap"]
    awk_script = SCRIPTS_ROOT / "dimer_single_ref_split_events.awk"
    dump_code = """
import pysam, sys
rows = []
with pysam.AlignmentFile(sys.argv[1], 'rb') as af:
    for r in af.fetch(until_eof=True):
        if not (r.flag & 260):
            rows.append((r.query_name, r.reference_start, r.to_string()))
rows.sort(key=lambda x: (x[0], x[1]))
with open(sys.argv[2], 'w', encoding='utf-8') as out:
    for _, _, line in rows:
        out.write(line + chr(10))
"""
    def _run_dimer_awk(bam_path: Path, tag: str) -> list[str]:
        sam_out = out_dir / f"{tag}.sam"
        r_d = _run([py_bin, "-c", dump_code, str(bam_path), str(sam_out)], timeout=60)
        if r_d.returncode != 0:
            raise RuntimeError(f"SAM dump failed ({tag}): {r_d.stderr}")
        r_a = _run([
            "awk", "-v", f"ref_len={dimer_gt['monomer_length_bp']}", "-v", "min_mapq=10",
            "-v", "min_seg_bp=80", "-v", "max_gap=500", "-f", str(awk_script), str(sam_out),
        ], timeout=60)
        if r_a.returncode != 0:
            raise RuntimeError(f"dimer awk failed ({tag}): {r_a.stderr}")
        return [ln for ln in r_a.stdout.splitlines() if ln.strip()]

    wrap_lines = _run_dimer_awk(syn / dimer_gt["single_ref_bam"], "single_ref_wrap")
    wrap_reads = {ln.split("\t")[0] for ln in wrap_lines}
    wrap_pos = {int(ln.split("\t")[4]) for ln in wrap_lines}
    assert len(wrap_reads) == dimer_gt["origin_wrap_total_reads"] and wrap_pos == {1}, f"wrap={len(wrap_reads)} pos={wrap_pos}"

    dimer_lines = _run_dimer_awk(syn / dimer_gt["dimer_ref_bam"], "dimer_ref_splits")
    unique_split_reads = {ln.split("\t")[0] for ln in dimer_lines}
    assert len(unique_split_reads) == dimer_gt["unique_non_boundary_split_reads"], f"split reads={unique_split_reads}"

    # Feed both seam-boundary wraps and non-boundary dimer splits into build_dimer_canonical_outputs.py
    summary_tsv = out_dir / "dimer_summary.tsv"
    summary_tsv.write_text(
        "metric\tvalue\n"
        f"reference_length\t{dimer_gt['monomer_length_bp']}\n"
        "boundary_window_bp\t50\n"
        f"dimer_candidates\t{dimer_gt['dimer_cohort_aligned_reads']}\n"
        f"aligned_dimer_reads\t{dimer_gt['dimer_cohort_aligned_reads']}\n"
        f"split_event_reads\t{len(unique_split_reads)}\n"
        f"single_ref_split_event_reads\t{len(unique_split_reads)}\n"
        "dominant_junction_pos\t1801\n"
        f"dominant_junction_support\t{len(unique_split_reads)}\n",
        encoding="utf-8",
    )
    events_tsv = out_dir / "dimer_events.tsv"
    events_tsv.write_text("read_id\tref_pos\tevent_type\tsupport_bp\n", encoding="utf-8")
    sr_events_tsv = out_dir / "single_ref_events.tsv"
    sr_events_tsv.write_text(
        "read_id\tsegment_count\tleft_ref\tright_ref\tposition_mod_ref\tquery_gap_bp\tsupport_bp\torientation_pair\tmethod\n"
        + "\n".join(dimer_lines + wrap_lines) + "\n",
        encoding="utf-8",
    )
    sec_summary = out_dir / "dimer_secondary_summary.tsv"
    r_dimer = _run([
        py_bin, str(SCRIPTS_ROOT / "build_dimer_canonical_outputs.py"),
        "--summary", str(summary_tsv), "--events", str(events_tsv),
        "--single-ref-events", str(sr_events_tsv),
        "--reference-fasta", str(syn / gt["fixture_a_alignment_and_cigar"]["plasmid"]["fasta"]),
        "--out-call", str(out_dir / "dimer_call.tsv"),
        "--out-evidence", str(out_dir / "dimer_evidence.tsv"),
        "--out-read-events", str(out_dir / "dimer_read_events.tsv"),
        "--out-secondary-anomalies", str(out_dir / "dimer_secondary_anomalies.tsv"),
        "--out-secondary-summary", str(sec_summary),
    ], timeout=60)
    if r_dimer.returncode != 0:
        raise RuntimeError(f"build_dimer_canonical_outputs failed: {r_dimer.stderr}")
    with sec_summary.open("r", encoding="utf-8", newline="") as fh:
        sec_rows = list(csv.DictReader(fh, delimiter="\t"))
    assert sec_rows, "dimer_secondary_summary.tsv has no data row"
    sec_kv = sec_rows[0]
    nb_split = int(sec_kv["non_boundary_split_reads"])
    assert nb_split == dimer_gt["unique_non_boundary_split_reads"], f"sec_kv={sec_kv}"
    assert int(sec_kv["aligned_dimer_reads"]) == dimer_gt["dimer_cohort_aligned_reads"]
    assert int(sec_kv["non_boundary_candidate_count"]) == 1
    split_frac = round(nb_split / dimer_gt["dimer_cohort_aligned_reads"], 6)
    assert abs(split_frac - dimer_gt["expected_dimer_split_fraction"]) < 1e-5

    # 2. Support tables + AB1 chromatogram + IGV tracks (using samtools wrapper around dorado.sif if host lacks samtools)
    samtools_cmd: list[str] = []
    if shutil.which("samtools"):
        samtools_cmd = ["samtools"]
    elif apptainer and dorado_sif:
        wrap = out_dir / "samtools_wrap.sh"
        bind_args = " ".join(f'"{a}"' for a in _apptainer_bind_args(syn, out_dir))
        wrap.write_text(
            f"#!/usr/bin/env bash\nexec \"{apptainer}\" exec {bind_args} \"{dorado_sif}\" samtools \"$@\"\n",
            encoding="utf-8",
        )
        wrap.chmod(0o755)
        samtools_cmd = [str(wrap)]
    else:
        raise RuntimeError("No samtools found on PATH or inside dorado.sif")

    ref_fa = syn / gt["fixture_a_alignment_and_cigar"]["plasmid"]["fasta"]
    rev_bam = syn / gt["fixture_a_alignment_and_cigar"]["reverse_strand_bam"]["bam"]
    support_tsv = out_dir / "per_base_support.tsv"
    r_sup = _run([
        py_bin, str(SCRIPTS_ROOT / "build_fastq_support_tables.py"),
        "--bam", str(rev_bam), "--reference-fasta", str(ref_fa),
        "--out-per-base-support", str(support_tsv),
        "--samtools-cmd", *samtools_cmd,
    ], timeout=90)
    if r_sup.returncode != 0:
        raise RuntimeError(f"build_fastq_support_tables failed: {r_sup.stderr}")
    sup_lines = support_tsv.read_text(encoding="utf-8").splitlines()
    assert len(sup_lines) > 3500, f"Expected ~3600 support rows, got {len(sup_lines)}"
    # Verify reverse-strand SNP positions (620, 2210) carry non-zero G support
    hdr = sup_lines[0].split("\t")
    pos_i, g_i = hdr.index("position_1based"), hdr.index("g_count")
    snp_g = {}
    for ln in sup_lines[1:]:
        cols = ln.split("\t")
        p = int(cols[pos_i])
        if p in (620, 2210):
            snp_g[p] = int(cols[g_i])
    assert snp_g.get(620, 0) > 0 and snp_g.get(2210, 0) > 0, f"Reverse-strand SNPs missing G counts: {snp_g}"

    ab1_out = out_dir / "consensus_pileup.ab1"
    r_ab1 = _run([
        py_bin, str(SCRIPTS_ROOT / "write_pileup_ab1.py"),
        "--per-base-support", str(support_tsv), "--consensus-fasta", str(ref_fa),
        "--out", str(ab1_out), "--sample", "pBMS_Control_3600",
    ], timeout=60)
    if r_ab1.returncode != 0:
        raise RuntimeError(f"write_pileup_ab1 failed: {r_ab1.stderr}")
    ab1_bytes = ab1_out.read_bytes()
    assert ab1_bytes[:4] == b"ABIF" and len(ab1_bytes) > 1000

    # IGV tracks on CIGAR =/X BAM
    eqx_bam = syn / gt["fixture_a_alignment_and_cigar"]["cigar_eqx_bam"]["bam"]
    r_igv = _run([
        py_bin, str(SCRIPTS_ROOT / "build_fastq_igv_tracks.py"),
        "--bam", str(eqx_bam), "--reference-fasta", str(ref_fa),
        "--out-coverage-depth", str(out_dir / "cov.bedgraph"),
        "--out-position-gradient", str(out_dir / "grad.bedgraph"),
        "--out-gc-content", str(out_dir / "gc.bedgraph"),
        "--out-gc-zscore", str(out_dir / "gcz.bedgraph"),
        "--out-split-read-density", str(out_dir / "split.bedgraph"),
        "--out-softclip-density", str(out_dir / "clip.bedgraph"),
        "--out-junction-hotspots-bed", str(out_dir / "hotspots.bed"),
        "--out-report-sites-bed", str(out_dir / "sites.bed"),
        "--out-report-sites-tsv", str(out_dir / "sites.tsv"),
        "--samtools-cmd", *samtools_cmd,
    ], timeout=90)
    if r_igv.returncode != 0:
        raise RuntimeError(f"build_fastq_igv_tracks failed: {r_igv.stderr}")
    assert (out_dir / "cov.bedgraph").stat().st_size > 0

    # 3. API alignment-sessions service checks (CIGAR =/X, CIGAR N, -F 2308, multi-contig)
    svc_check = """
import hashlib, json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from services import ngs_alignment_sessions as svc
syn = Path(sys.argv[2])
gt = json.loads((syn / 'ground_truth.json').read_text())
eqx_page = svc.read_bam_page(syn / 'cigar_eqx_aligned.bam', index=syn / 'cigar_eqx_aligned.bam.bai', limit=20)
assert len(eqx_page['reads']) == 10
r0 = eqx_page['reads'][0]
assert r0['aligned_query_bases'] == 1001 and r0['aligned_reference_bases'] == 1000 and r0['deleted_bases'] == 2 and r0['inserted_bases'] == 3 and r0['clipped_bases'] == 20 and r0['edit_distance'] == 7 and r0['reference_substitution_count'] == 2
assert abs((1.0 - r0['reference_disagreement_rate']) - gt['fixture_a_alignment_and_cigar']['cigar_eqx_bam']['aligned_identity_fraction']) < 1e-5
spl_page = svc.read_bam_page(syn / 'spliced_rna_cigar_n.bam', index=syn / 'spliced_rna_cigar_n.bam.bai', limit=20)
assert len(spl_page['reads']) == 12 and all(r['alignment_end_1based'] == 1900 for r in spl_page['reads'])
rev_page = svc.read_bam_page(syn / 'reverse_strand_aligned.bam', index=syn / 'reverse_strand_aligned.bam.bai', limit=30)
assert len(rev_page['reads']) == 16 and all((r['flags'] & 2308) == 0 for r in rev_page['reads'])
mean_qs = [r['mean_quality'] for r in rev_page['reads']]
import math
err_q = -10.0 * math.log10(sum(10.0 ** (-q / 10.0) for q in mean_qs) / len(mean_qs))
assert abs(err_q - gt['fixture_a_alignment_and_cigar']['reverse_strand_bam']['primary_error_space_mean_q_unweighted']) < 0.05
assert svc._mean_quality([5, 30]) < 10.0
# Multi-contig bacterial BAM
bact_page = svc.read_bam_page(syn / 'bacterial_multi_contig.bam', index=syn / 'bacterial_multi_contig.bam.bai', limit=30)
assert len(bact_page['reads']) == 18 and len({r['contig'] for r in bact_page['reads']}) == 3
print(json.dumps({'eqx_reads': len(eqx_page['reads']), 'spliced_end': spl_page['reads'][0]['alignment_end_1based'], 'rev_primary': len(rev_page['reads']), 'bacterial_contigs': 3}))
"""
    r_svc = _run([py_bin, "-c", svc_check, str(API_ROOT), str(syn)], timeout=60)
    if r_svc.returncode != 0:
        raise RuntimeError(f"ngs_alignment_sessions check failed: {r_svc.stderr}")
    svc_metrics = json.loads(r_svc.stdout.strip().splitlines()[-1])

    return "passed", {
        "origin_wrap_filtered_unique_split_reads": len(unique_split_reads),
        "dimer_split_fraction": split_frac,
        "reverse_strand_snp_G_counts": snp_g,
        "ab1_bytes": len(ab1_bytes),
        "igv_cov_bedgraph_bytes": (out_dir / "cov.bedgraph").stat().st_size,
        **svc_metrics,
    }, "Synthetic dimer wrap filter, support tables, AB1 chromatogram, IGV tracks, and pysam alignment contracts passed"


def _check_tier_a_dorado_dna_mod_and_squiggle(
    corpus: Path, work: Path, py_bin: str, apptainer: str | None, dorado_sif: Path | None,
    weights_dir: Path | None, device: str,
) -> tuple[str, dict[str, Any], str]:
    if not apptainer or not dorado_sif or not weights_dir:
        return "skipped_unprovisioned", {}, "Missing apptainer, dorado.sif, or Dorado weights directory"
    pod5_file = corpus / "dna_r1041_5khz" / "modbase_5mc_subset.pod5"
    if not pod5_file.is_file():
        raise FileNotFoundError(f"Missing corpus POD5: {pod5_file}")
    base_model = weights_dir / "dna_r10.4.1_e8.2_400bps_hac@v6.0.0"
    mod_5mc = weights_dir / "dna_r10.4.1_e8.2_400bps_hac@v6.0.0_5mC_5hmC@v1"
    mod_6ma = weights_dir / "dna_r10.4.1_e8.2_400bps_hac@v6.0.0_6mA@v1"
    if not (base_model.is_dir() and mod_5mc.is_dir() and mod_6ma.is_dir()):
        return "skipped_unprovisioned", {}, f"Required DNA HAC/mod models missing under {weights_dir}"
    out_dir = work / "tier_a_dorado_dna"
    out_dir.mkdir(parents=True, exist_ok=True)
    bam_out = out_dir / "dna_hac_mod_moves.bam"
    nv_flag = ["--nv"] if device.startswith("cuda") else []
    cmd = [
        apptainer, "exec", *nv_flag, *_apptainer_bind_args(pod5_file, weights_dir, out_dir),
        str(dorado_sif), "dorado", "basecaller", "--device", device,
        "--emit-moves", "--modified-bases-models", f"{mod_5mc},{mod_6ma}",
        str(base_model), str(pod5_file),
    ]
    with bam_out.open("wb") as out_fh:
        proc = subprocess.run(cmd, stdout=out_fh, stderr=subprocess.PIPE, timeout=240)
    if proc.returncode != 0:
        raise RuntimeError(f"dorado DNA basecaller failed (rc={proc.returncode}): {proc.stderr.decode(errors='ignore')[-1200:]}")
    # Verify BAM tags, read report, and ont_read_squiggle on a real basecalled read
    rep_json = out_dir / "dna_report.json"
    r_rep = _run([py_bin, str(SCRIPTS_ROOT / "build_ont_read_report.py"), "--bam", str(bam_out), "--output", str(rep_json), "--molecule-type", "dna", "--backend", "pysam"], timeout=60)
    if r_rep.returncode != 0:
        raise RuntimeError(f"read report on Dorado DNA BAM failed: {r_rep.stderr}")
    rep = json.loads(rep_json.read_text(encoding="utf-8"))
    assert rep["reads"] > 0 and rep["move_tagged_reads"] > 0, f"Unexpected Dorado DNA report: {rep}"
    sq_code = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from services import ont_read_squiggle as sq
bam, pod5_dir = Path(sys.argv[2]), Path(sys.argv[3])
listing = sq.list_reads(bam, limit=5)
assert listing['reads'], 'no reads with move tables'
rid = listing['reads'][0]['read_id']
res = sq.read_squiggle(bam, pod5_dir, rid, start_base=0, bases=40, molecule_type='dna')
assert res['schema'] == 'bms.ngs.read-squiggle.v1' and res['signal_order'] == '5_prime_first'
assert len(res['signal_pa']) > 0 and len(res['bases']) > 0
print(json.dumps({'read_id': rid, 'signal_samples': len(res['signal_pa']), 'bases_window': len(res['bases'])}))
"""
    r_sq = _run([py_bin, "-c", sq_code, str(API_ROOT), str(bam_out), str(pod5_file.parent)], timeout=60)
    if r_sq.returncode != 0:
        raise RuntimeError(f"ont_read_squiggle DNA check failed: {r_sq.stderr}")
    sq_m = json.loads(r_sq.stdout.strip().splitlines()[-1])
    return "passed", {
        "device": device,
        "read_count": rep["reads"],
        "move_tagged_reads": rep["move_tagged_reads"],
        "mean_qscore": rep["mean_qscore"],
        "mod_codes": [m["code"] for m in rep["modifications"]["by_code"]],
        "squiggle_signal_samples": sq_m["signal_samples"],
    }, f"Real Dorado DNA HAC+5mC/6mA+moves basecalling & squiggle passed ({rep['reads']} reads)"


def _check_tier_a_dorado_duplex(
    corpus: Path, work: Path, py_bin: str, apptainer: str | None, dorado_sif: Path | None,
    weights_dir: Path | None, device: str,
) -> tuple[str, dict[str, Any], str]:
    if not apptainer or not dorado_sif or not weights_dir:
        return "skipped_unprovisioned", {}, "Missing apptainer, dorado.sif, or Dorado weights directory"
    pod5_file = corpus / "dna_duplex" / "dorado_r1041_5khz_duplex.pod5"
    if not pod5_file.is_file():
        raise FileNotFoundError(f"Missing duplex POD5: {pod5_file}")
    base_model = weights_dir / "dna_r10.4.1_e8.2_400bps_hac@v6.0.0"
    if not base_model.is_dir():
        base_model = weights_dir / "dna_r10.4.1_e8.2_400bps_sup@v5.2.0"
    stereo = weights_dir / "dna_r10.4.1_e8.2_5khz_stereo@v1.4"
    if not (base_model.is_dir() and stereo.is_dir()):
        return "skipped_unprovisioned", {}, f"Missing DNA base/stereo models under {weights_dir}"
    out_dir = work / "tier_a_dorado_duplex"
    out_dir.mkdir(parents=True, exist_ok=True)
    bam_out = out_dir / "dna_duplex.bam"
    nv_flag = ["--nv"] if device.startswith("cuda") else []
    cmd = [
        apptainer, "exec", *nv_flag, *_apptainer_bind_args(pod5_file, weights_dir, out_dir),
        str(dorado_sif), "dorado", "duplex", "--device", device,
        "--models-directory", str(weights_dir), str(base_model), str(pod5_file),
    ]
    with bam_out.open("wb") as out_fh:
        proc = subprocess.run(cmd, stdout=out_fh, stderr=subprocess.PIPE, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(f"dorado duplex failed (rc={proc.returncode}): {proc.stderr.decode(errors='ignore')[-1200:]}")
    inspect_code = """
import json, pysam, sys
total = duplex = simplex = 0
with pysam.AlignmentFile(sys.argv[1], 'rb', check_sq=False) as af:
    for r in af.fetch(until_eof=True):
        total += 1
        dx = r.get_tag('dx') if r.has_tag('dx') else 0
        if dx == 1:
            duplex += 1
        else:
            simplex += 1
assert total > 0 and duplex > 0, f'Expected duplex reads (dx=1), got total={total} duplex={duplex}'
print(json.dumps({'total_reads': total, 'duplex_reads': duplex, 'simplex_reads': simplex}))
"""
    r_ins = _run([py_bin, "-c", inspect_code, str(bam_out)], timeout=60)
    if r_ins.returncode != 0:
        raise RuntimeError(f"duplex BAM inspection failed: {r_ins.stderr}")
    m = json.loads(r_ins.stdout.strip().splitlines()[-1])
    return "passed", {"device": device, **m}, f"Real Dorado duplex produced {m['duplex_reads']} dx=1 duplex reads out of {m['total_reads']}"


def _check_tier_a_dorado_rna004(
    corpus: Path, work: Path, py_bin: str, apptainer: str | None, dorado_sif: Path | None,
    weights_dir: Path | None, device: str,
) -> tuple[str, dict[str, Any], str]:
    if not apptainer or not dorado_sif or not weights_dir:
        return "skipped_unprovisioned", {}, "Missing apptainer, dorado.sif, or Dorado weights directory"
    pod5_file = corpus / "rna004_4khz" / "rna004_m6a_drach_subset.pod5"
    if not pod5_file.is_file():
        raise FileNotFoundError(f"Missing RNA004 POD5: {pod5_file}")
    base_model = weights_dir / "rna004_hac@v6.0.0"
    mod_m6a = weights_dir / "rna004_hac@v6.0.0_m6A_DRACH@v1"
    mod_pseu = weights_dir / "rna004_hac@v6.0.0_pseU@v1"
    if not (base_model.is_dir() and mod_m6a.is_dir() and mod_pseu.is_dir()):
        return "skipped_unprovisioned", {}, f"Missing RNA004 HAC/m6A/pseU models under {weights_dir}"
    out_dir = work / "tier_a_dorado_rna004"
    out_dir.mkdir(parents=True, exist_ok=True)
    bam_out = out_dir / "rna004_hac_mod_moves.bam"
    nv_flag = ["--nv"] if device.startswith("cuda") else []
    cmd = [
        apptainer, "exec", *nv_flag, *_apptainer_bind_args(pod5_file, weights_dir, out_dir),
        str(dorado_sif), "dorado", "basecaller", "--device", device,
        "--emit-moves", "--modified-bases-models", f"{mod_m6a},{mod_pseu}",
        str(base_model), str(pod5_file),
    ]
    with bam_out.open("wb") as out_fh:
        proc = subprocess.run(cmd, stdout=out_fh, stderr=subprocess.PIPE, timeout=240)
    if proc.returncode != 0:
        raise RuntimeError(f"dorado RNA004 failed (rc={proc.returncode}): {proc.stderr.decode(errors='ignore')[-1200:]}")
    rep_json = out_dir / "rna_report.json"
    r_rep = _run([py_bin, str(SCRIPTS_ROOT / "build_ont_read_report.py"), "--bam", str(bam_out), "--output", str(rep_json), "--molecule-type", "rna", "--backend", "pysam"], timeout=60)
    if r_rep.returncode != 0:
        raise RuntimeError(f"read report on RNA004 BAM failed: {r_rep.stderr}")
    rep = json.loads(rep_json.read_text(encoding="utf-8"))
    assert rep["reads"] > 0 and rep["molecule_type"] == "rna" and rep["move_tagged_reads"] > 0
    sq_code = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from services import ont_read_squiggle as sq
bam, pod5_dir = Path(sys.argv[2]), Path(sys.argv[3])
listing = sq.list_reads(bam, limit=5)
assert listing['reads'], 'no RNA move reads'
rid = listing['reads'][0]['read_id']
res = sq.read_squiggle(bam, pod5_dir, rid, start_base=0, bases=40, molecule_type='rna')
assert res['signal_order'] == '3_prime_first' and len(res['signal_pa']) > 0
print(json.dumps({'read_id': rid, 'signal_samples': len(res['signal_pa']), 'signal_order': res['signal_order']}))
"""
    r_sq = _run([py_bin, "-c", sq_code, str(API_ROOT), str(bam_out), str(pod5_file.parent)], timeout=60)
    if r_sq.returncode != 0:
        raise RuntimeError(f"ont_read_squiggle RNA check failed: {r_sq.stderr}")
    sq_m = json.loads(r_sq.stdout.strip().splitlines()[-1])
    return "passed", {
        "device": device,
        "read_count": rep["reads"],
        "move_tagged_reads": rep["move_tagged_reads"],
        "mean_qscore": rep["mean_qscore"],
        "mod_codes": [m["code"] for m in rep["modifications"]["by_code"]],
        "signal_order": sq_m["signal_order"],
    }, f"Real Dorado RNA004 HAC+m6A/pseU+moves & 3'->5' squiggle passed ({rep['reads']} reads)"


def _check_tier_a_fast5_to_pod5(corpus: Path, work: Path, py_bin: str) -> tuple[str, dict[str, Any], str]:
    f5 = corpus / "legacy_fast5" / "single_read.fast5"
    if not f5.is_file():
        raise FileNotFoundError(f"Missing FAST5 control: {f5}")
    out_dir = work / "tier_a_fast5_to_pod5"
    out_dir.mkdir(parents=True, exist_ok=True)
    pod5_bin = Path(py_bin).parent / "pod5"
    pod5_cmd = [str(pod5_bin)] if pod5_bin.is_file() else ([shutil.which("pod5") or "pod5"])
    prov = out_dir / "provenance.json"
    r_conv = _run([
        py_bin, str(SCRIPTS_ROOT / "convert_fast5_to_pod5.py"),
        "--input", str(f5), "--output-dir", str(out_dir),
        "--pod5-cmd", *pod5_cmd, "--provenance", str(prov),
    ], timeout=120)
    if r_conv.returncode != 0:
        raise RuntimeError(f"convert_fast5_to_pod5 failed: {r_conv.stderr}")
    pod5_out = out_dir / "converted.pod5"
    assert pod5_out.is_file() and prov.is_file()
    chk = _run([py_bin, "-c", "import pod5, sys; r = list(pod5.Reader(sys.argv[1]).reads()); assert len(r) >= 1; print(len(r))", str(pod5_out)], timeout=30)
    if chk.returncode != 0:
        raise RuntimeError(f"converted.pod5 unreadable: {chk.stderr}")
    return "passed", {"converted_reads": int(chk.stdout.strip()), "pod5_bytes": pod5_out.stat().st_size}, "Real FAST5->POD5 conversion & readback passed"


def _check_tier_a_raw_signal_and_squigulator(corpus: Path, work: Path, container_cli: str | None) -> tuple[str, dict[str, Any], str]:
    raw_img = os.environ.get("BMS_RAW_SIGNAL_IMAGE", "biomodstack/ont-raw-signal:blue-crab-0.6.0-slow5tools-1.5.0")
    sqg_img = os.environ.get("BMS_SQUIGULATOR_IMAGE", "biomodstack/ont-squigulator:0.5.0")
    if not container_cli or not _docker_image_exists(container_cli, raw_img) or not _docker_image_exists(container_cli, sqg_img):
        return "skipped_unprovisioned", {"raw_img": raw_img, "squigulator_img": sqg_img}, "Container runtime or raw-signal/squigulator images unavailable"
    pod5_in = corpus / "dna_r1041_5khz" / "modbase_5mc_subset.pod5"
    ref_fa = corpus / "synthetic" / "non_palindromic_plasmid.fa"
    out_dir = work / "tier_a_raw_signal"
    out_dir.mkdir(parents=True, exist_ok=True)
    uid_gid = f"{os.getuid()}:{os.getgid()}"
    # 1. Real POD5 -> BLOW5 conversion + quickcheck + index
    r_bc = _run([
        container_cli, "run", "--rm", "--user", uid_gid,
        "-v", f"{pod5_in.parent.resolve()}:/in:ro", "-v", f"{out_dir.resolve()}:/out:rw",
        raw_img, "bash", "-lc",
        f"blue-crab p2s /in/{pod5_in.name} -o /out/reads.blow5 && slow5tools quickcheck /out/reads.blow5 && slow5tools index /out/reads.blow5 && slow5tools stats /out/reads.blow5",
    ], timeout=120)
    if r_bc.returncode != 0:
        raise RuntimeError(f"blue-crab/slow5tools failed: {r_bc.stderr}")
    blow5 = out_dir / "reads.blow5"
    blow5_idx = out_dir / "reads.blow5.idx"
    assert blow5.is_file() and blow5_idx.is_file() and blow5.stat().st_size > 0

    # 2. Real squigulator signal simulation on synthetic control plasmid
    r_sqg = _run([
        container_cli, "run", "--rm", "--user", uid_gid,
        "-v", f"{ref_fa.parent.resolve()}:/ref:ro", "-v", f"{out_dir.resolve()}:/out:rw",
        sqg_img, "squigulator", "-x", "dna-r10-prom", "-n", "5", "--seed", "42",
        f"/ref/{ref_fa.name}", "-o", "/out/simulated.blow5",
    ], timeout=120)
    if r_sqg.returncode != 0:
        raise RuntimeError(f"squigulator failed: {r_sqg.stderr}")
    sim_blow5 = out_dir / "simulated.blow5"
    assert sim_blow5.is_file() and sim_blow5.stat().st_size > 0
    return "passed", {
        "blow5_bytes": blow5.stat().st_size,
        "blow5_idx_bytes": blow5_idx.stat().st_size,
        "squigulator_blow5_bytes": sim_blow5.stat().st_size,
    }, "Real blue-crab POD5->BLOW5 + slow5tools quickcheck/index + squigulator simulation passed"


def _check_tier_a_minknow_sim(py_bin: str) -> tuple[str, dict[str, Any], str]:
    probe = SCRIPTS_ROOT / "probe_minknow_sim.py"
    r = _run([py_bin, str(probe), "--position", "MS00000", "--timeout", "30"], timeout=60)
    if r.returncode != 0:
        stderr_tail = (r.stderr or r.stdout)[-800:]
        if "UNAVAILABLE" in stderr_tail or "Connection refused" in stderr_tail or "failed to connect" in stderr_tail.lower():
            return "skipped_unprovisioned", {}, f"MinKNOW daemon unreachable: {stderr_tail.strip()}"
        raise RuntimeError(f"probe_minknow_sim.py failed (rc={r.returncode}): {stderr_tail}")
    payload = json.loads(r.stdout.strip()) if r.stdout.strip().startswith("{") else {"raw": r.stdout.strip()}
    return "passed", payload, "Live MinKNOW simulated flow-cell attach/detach probe passed (MS00000 only)"


# ---------------------------------------------------------------------------
# Tier B checks (EPI2ME real execution or honest skipped_unprovisioned)
# ---------------------------------------------------------------------------
def _tier_b_e2e_args(wf_id: str, corpus: Path) -> tuple[list[str], list[Path]]:
    epi = corpus / 'epi2me'
    if wf_id == 'wf_amplicon':
        fq = epi / 'wf-amplicon/wf-amplicon-demo/fastq'
        ref = epi / 'wf-amplicon/wf-amplicon-demo/reference.fa'
        return ['--fastq_path', str(fq), '--reference_fasta', str(ref)], [fq, ref]
    if wf_id == 'wf_aav_qc':
        base = epi / 'wf-aav-qc/wf-aav-qc-demo'
        fq = base / 'fastq'
        tr = base / 'transgene.fasta'
        host = base / 'cell_line.fasta.gz'
        hlp = base / 'helper.fasta'
        rc = base / 'repcap.fasta'
        return [
            '--fastq_path', str(fq), '--reference_fasta', str(tr),
            '--epi2me_ref_host', str(host), '--epi2me_ref_helper', str(hlp),
            '--epi2me_ref_rep_cap', str(rc),
            '--epi2me_itr1_start', '11', '--epi2me_itr1_end', '156',
            '--epi2me_itr2_start', '2156', '--epi2me_itr2_end', '2286',
        ], [fq, tr, host, hlp, rc]
    if wf_id == 'wf_16s':
        fq = epi / 'wf-16s/wf-16s-demo/test_data'
        db = epi / 'ncbi_16s_18s'
        ref = db / 'ncbi_targeted_loci_16s_18s.fna'
        r2t = db / 'ref2taxid.targloci.tsv'
        tax = db / 'new_taxdump_2025-01-01.zip'
        return [
            '--fastq_path', str(fq), '--epi2me_classifier', 'minimap2',
            '--reference_fasta', str(ref), '--epi2me_ref2taxid', str(r2t),
            '--epi2me_taxonomy', str(tax), '--epi2me_minimap2_by_reference', 'true',
        ], [fq, ref, r2t, tax]
    if wf_id == 'wf_metagenomics':
        base = epi / 'wf-metagenomics/wf-metagenomics-demo'
        fq = base / 'test_data'
        ref = base / 'reference/genomes.fna.gz'
        r2t = base / 'reference/ref2taxid.tsv'
        tax = epi / 'ncbi_16s_18s/new_taxdump_2025-01-01.zip'
        return [
            '--fastq_path', str(fq), '--epi2me_classifier', 'minimap2',
            '--reference_fasta', str(ref), '--epi2me_ref2taxid', str(r2t),
            '--epi2me_taxonomy', str(tax),
        ], [fq, ref, r2t, tax]
    if wf_id == 'wf_bacterial_genomes':
        fq = epi / 'wf-bacterial-genomes/wf-bacterial-genomes-demo/isolates_fastq/barcode01'
        return ['--fastq_path', str(fq), '--epi2me_sample', 'barcode01', '--epi2me_isolate', 'true'], [fq]
    if wf_id == 'wf_transcriptomes':
        base = epi / 'wf-transcriptomes/wf-transcriptomes-demo'
        bam_dir = base / 'samples/barcode01'
        ref = base / 'hg38_chr20.fa'
        gtf = base / 'gencode.v22.annotation.chr20.gtf'
        return [
            '--bam_path', str(bam_dir), '--epi2me_sample', 'barcode01',
            '--reference_fasta', str(ref), '--epi2me_ref_annotation', str(gtf),
            '--epi2me_direct_rna', 'true',
        ], [bam_dir, ref, gtf]
    if wf_id == 'wf_single_cell':
        base = epi / 'wf-single-cell/wf-single-cell-demo'
        fq = base / 'chr17.fq.gz'
        ref = base / 'fasta/genome.fa'
        gtf = base / 'genes/genes.gtf'
        goi = base / 'umap_plot_genes.csv'
        return [
            '--fastq_path', str(fq), '--epi2me_database_dir', str(base),
            '--epi2me_kit_name', '3prime', '--epi2me_kit_version', 'v3',
            '--epi2me_expected_cells', '100', '--epi2me_genes_of_interest', str(goi),
            '--epi2me_sample', 'demo',
        ], [fq, ref, gtf, goi]
    if wf_id == 'wf_human_variation':
        base = epi / 'wf-human-variation/wf-human-variation-demo'
        bam = base / 'demo.bam'
        ref = base / 'demo.fasta'
        bed = base / 'demo.bed'
        return [
            '--bam_path', str(bam), '--reference_fasta', str(ref),
            '--epi2me_bed', str(bed), '--epi2me_sample', 'DEMO',
            '--epi2me_snp', 'true', '--epi2me_sv', 'true', '--epi2me_mod', 'true',
        ], [bam, ref, bed]
    if wf_id == 'wf_somatic_variation':
        base = epi / 'wf-somatic-variation/wf-somatic-variation-demo'
        tbam = base / 'demo_tumor.bam'
        nbam = base / 'demo_normal.bam'
        ref = base / 'GCA_000001405.15_GRCh38_no_alt_analysis_set_chr20.fna'
        bed = base / 'demo.bed'
        return [
            '--bam_path', str(tbam), '--epi2me_bam_normal', str(nbam),
            '--reference_fasta', str(ref), '--epi2me_bed', str(bed),
            '--epi2me_override_basecaller_cfg', 'dna_r10.4.1_e8.2_400bps_sup@v3.5.2',
            '--epi2me_sample', 'MYSAMPLE', '--epi2me_snv', 'true', '--epi2me_sv', 'true',
            '--epi2me_mod', 'true', '--epi2me_normal_min_coverage', '0',
            '--epi2me_tumor_min_coverage', '0',
        ], [tbam, nbam, ref, bed]
    return [], []


def _run_tier_b(
    corpus: Path,
    work: Path,
    hints: dict[str, str],
    apptainer: str | None,
    py_bin: str,
    mode: str = 'e2e',
    selected_workflows: set[str] | None = None,
) -> list[CheckResult]:
    if str(SCRIPTS_ROOT) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_ROOT))
    import validate_epi2me_runtime as ver

    results: list[CheckResult] = []
    locks_dir = REPO_ROOT / 'config' / 'ngs' / 'epi2me'
    base_env = dict(os.environ)
    for k in ('BMS_DATA', 'BMS_CONTAINER_DIR', 'BMS_APPTAINER_DIR', 'BMS_RUNTIME_HOME'):
        v = _env_or_hint(k, hints)
        if v and not base_env.get(k):
            base_env[k] = v
    base_env = ver.resolve_java17_env(base_env)
    base_env['BMS_API_PYTHON'] = py_bin
    prev_env = {k: os.environ.get(k) for k in ('BMS_DATA', 'BMS_CONTAINER_DIR', 'BMS_APPTAINER_DIR', 'BMS_RUNTIME_HOME')}
    for k in prev_env:
        if base_env.get(k):
            os.environ[k] = base_env[k]

    try:
        for lock_file in sorted(locks_dir.glob('*.lock.json')):
            lock_preview = json.loads(lock_file.read_text(encoding='utf-8'))
            if selected_workflows and lock_preview.get('workflow_id') not in selected_workflows:
                continue

            def _one(lf: Path = lock_file) -> tuple[str, dict[str, Any], str]:
                lock = json.loads(lf.read_text(encoding='utf-8'))
                wf_id = lock['workflow_id']
                slug = lock['slug']
                missing: list[str] = []
                if not apptainer:
                    missing.append('apptainer/singularity binary')
                src_path = ver.resolve_lock_path(lf, lock['source']['path'])
                cache_dir = ver.resolve_lock_path(lf, lock['containers']['cache_dir'])
                shared_cache = ver.resolve_lock_path(lf, '${BMS_CONTAINER_DIR}/ngs/shared_cache')
                if not (src_path / 'main.nf').is_file():
                    missing.append(f'workflow source {src_path.name}')
                elif not ver._submodules_initialized(src_path):
                    missing.append(f'git submodules in {src_path.name}')
                for img in lock['containers']['images']:
                    if img.get('optional'):
                        continue
                    fname = img['cache_file']
                    if not ((cache_dir / fname).is_file() or (shared_cache / fname).is_file()):
                        missing.append(f'image {fname}')
                nxf_bin = ver.resolve_lock_path(lf, lock['nextflow']['executable'])
                nxf_home = ver.resolve_nextflow_home()
                if not nxf_bin.is_file():
                    missing.append('pinned nextflow executable')
                demo_dir = corpus / 'epi2me' / slug
                if not demo_dir.is_dir():
                    missing.append(f'corpus demo dir epi2me/{slug}')
                extra_args, req_paths = _tier_b_e2e_args(wf_id, corpus)
                if mode == 'e2e':
                    for rp in req_paths:
                        if not rp.exists():
                            missing.append(f'demo input {rp.name}')
                if missing:
                    return 'skipped_unprovisioned', {'workflow_id': wf_id, 'missing_assets': missing}, f'Unprovisioned EPI2ME assets: {chr(44).join(missing)}'

                wf_work = work / 'tier_b' / wf_id
                wf_work.mkdir(parents=True, exist_ok=True)
                env = dict(base_env)
                env['NXF_HOME'] = str(nxf_home)
                env['NXF_OFFLINE'] = 'true'
                env['NXF_DISABLE_CHECK_LATEST'] = 'true'

                if mode == 'preview':
                    prov = ver.validate_runtime(lf, include_optional=False)
                    cfg_path = wf_work / 'singularity.config'
                    cfg_path.write_text(ver.build_container_config(lf, include_optional=False, max_cpus=2), encoding='utf-8')
                    res = _run(
                        [str(nxf_bin), 'run', str(src_path / 'main.nf'), '-c', str(cfg_path), '-offline', '--help', '-w', str(wf_work / 'work')],
                        cwd=wf_work, env=env, timeout=180,
                    )
                    if res.returncode != 0:
                        raise RuntimeError(f'EPI2ME {wf_id} preview failed: {(res.stderr or res.stdout)[-800:]}')
                    return 'passed', {'workflow_id': wf_id, 'mode': 'preview', 'source': str(src_path), 'validation_status': prov.get('validation_status')}, f'EPI2ME {wf_id} offline runtime provenance & CLI preview passed'

                out_dir = wf_work / 'out'
                out_dir.mkdir(parents=True, exist_ok=True)
                cmd = [
                    str(nxf_bin), 'run', str(REPO_ROOT / 'workflows/ngs/epi2me_workflow.nf'),
                    '-c', str(REPO_ROOT / 'nextflow.config'),
                    '-offline', '-w', str(wf_work / 'work'),
                    '--code_root', str(REPO_ROOT),
                    '--out_dir', str(out_dir),
                    '--epi2me_workflow_id', wf_id,
                    '--epi2me_nxf_home', str(nxf_home),
                    *extra_args,
                ]
                res = _run(cmd, cwd=wf_work, env=env, timeout=480)
                if res.returncode != 0:
                    raise RuntimeError(f'EPI2ME {wf_id} e2e failed (rc={res.returncode}): {(res.stderr or res.stdout)[-900:]}')
                adapter_path = out_dir / 'epi2me/adapter/epi2me_adapter_summary.json'
                qc_path = out_dir / 'epi2me/adapter/sequence_qc_manifest.json'
                epi_dir = out_dir / 'epi2me/epi2me_out'
                htmls = sorted(str(p.relative_to(epi_dir)) for p in epi_dir.rglob('*.html') if p.is_file() and 'execution' not in p.relative_to(epi_dir).parts) if epi_dir.is_dir() else []
                if not (adapter_path.is_file() and qc_path.is_file() and htmls):
                    raise RuntimeError(f'EPI2ME {wf_id} missing adapter/HTML outputs: adapter={adapter_path.is_file()} qc={qc_path.is_file()} htmls={htmls}')
                summary = json.loads(adapter_path.read_text(encoding='utf-8'))
                return 'passed', {
                    'workflow_id': wf_id,
                    'mode': 'e2e',
                    'html_reports': htmls,
                    'alignments': len(summary.get('alignments') or []),
                    'assemblies': len(summary.get('assemblies') or []),
                    'variants': len(summary.get('variants') or []),
                    'reports': len(summary.get('reports') or []),
                }, f'EPI2ME {wf_id} live E2E passed ({len(htmls)} HTML report(s))'

            results.append(_run_check(f'tier_b_{lock_file.stem.replace(chr(46)+chr(108)+chr(111)+chr(99)+chr(107), chr(0)[:0])}', 'B', _one))
    finally:
        for k, prev in prev_env.items():
            if prev is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = prev
    return results


# ---------------------------------------------------------------------------
# Tier C checks (Clean-clone cold portability)
# ---------------------------------------------------------------------------
def _run_tier_c(work: Path) -> list[CheckResult]:
    results: list[CheckResult] = []

    def _portability_scan() -> tuple[str, dict[str, Any], str]:
        script = SCRIPTS_ROOT / "check_portability_paths.sh"
        if not script.is_file():
            raise FileNotFoundError(f"Missing {script}")
        r = _run(["bash", str(script)], cwd=REPO_ROOT, timeout=120)
        seq_hits: list[str] = []
        other_hits: list[str] = []
        seq_markers = ("ont", "ngs", "dorado", "minknow", "dimer", "fastq", "pileup", "squiggle", "slow5", "pod5", "epi2me", "run_sequencing_acceptance")
        for line in (r.stdout + "\n" + r.stderr).splitlines():
            if ":" in line and not line.startswith(("FAIL:", "Portability")):
                path_part = line.split(":", 1)[0].lower()
                if any(m in path_part for m in seq_markers):
                    seq_hits.append(line)
                elif "/" in path_part:
                    other_hits.append(line)
        if seq_hits:
            raise RuntimeError("Sequencing portability path leaks detected:\n" + "\n".join(seq_hits))
        return "passed", {
            "repo_scan_rc": r.returncode,
            "sequencing_leaks": 0,
            "non_sequencing_repo_findings": len(other_hits),
        }, f"Zero hardcoded host paths across sequencing surface (repo-wide non-sequencing findings: {len(other_hits)})"

    def _clean_clone_cold_discover() -> tuple[str, dict[str, Any], str]:
        clone_dir = work / "tier_c_clean_clone"
        clean_home = work / "tier_c_clean_home"
        clean_data = work / "tier_c_clean_data"
        if clone_dir.exists():
            shutil.rmtree(clone_dir)
        clean_home.mkdir(parents=True, exist_ok=True)
        clean_data.mkdir(parents=True, exist_ok=True)
        r_clone = _run(["git", "clone", "--no-hardlinks", "--depth", "1", f"file://{REPO_ROOT}", str(clone_dir)], timeout=120)
        if r_clone.returncode != 0:
            raise RuntimeError(f"git clone failed: {r_clone.stderr}")
        clean_env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(clean_home),
            "BMS_DATA": str(clean_data),
            "BMS_INPUTS": str(clean_data / "inputs"),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
        }
        r_disc = _run(["bash", "./start_ui.sh", "discover"], cwd=clone_dir, env=clean_env, timeout=120)
        r_plan = _run(["bash", "./start_ui.sh", "plan"], cwd=clone_dir, env=clean_env, timeout=120)
        if r_disc.returncode != 0 or r_plan.returncode != 0:
            raise RuntimeError(f"start_ui.sh discover/plan failed: disc={r_disc.returncode} plan={r_plan.returncode} out={(r_disc.stdout + r_plan.stdout)[-600:]}")
        return "passed", {"discover_rc": r_disc.returncode, "plan_rc": r_plan.returncode}, "Clean-clone env -i start_ui.sh discover & plan succeeded"

    results.append(_run_check("tier_c_portability_path_scan", "C", _portability_scan))
    results.append(_run_check("tier_c_clean_clone_cold_discover_plan", "C", _clean_clone_cold_discover))
    return results


def main(argv: list[str] | None = None) -> int:
    hints = _load_optional_env_files()
    default_bms_data = _env_or_hint("BMS_DATA", hints, str(Path.home() / ".biomodstack"))
    parser = argparse.ArgumentParser(description="Portable real-data, real-tool BMS sequencing acceptance runner (Tiers A/B/C).")
    parser.add_argument("--tier", choices=["A", "B", "C", "all"], default="A")
    parser.add_argument("--corpus-dir", type=Path, default=Path(default_bms_data) / "test_corpus" / "sequencing")
    parser.add_argument("--work-dir", type=Path, default=None)
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--dorado-sif", type=str, default=None)
    parser.add_argument("--dorado-weights-dir", type=str, default=None)
    parser.add_argument("--dorado-device", choices=["auto", "cuda:0", "cpu"], default="auto")
    parser.add_argument("--apptainer-bin", type=str, default=None)
    parser.add_argument("--container-runtime", type=str, default=None)
    parser.add_argument("--python", type=str, default=None)
    parser.add_argument("--skip-minknow", action="store_true")
    parser.add_argument("--tier-b-mode", choices=["e2e", "preview"], default="e2e")
    parser.add_argument("--tier-b-workflow", action="append", default=[])
    args = parser.parse_args(argv)

    work_dir = args.work_dir.resolve() if args.work_dir else Path(tempfile.mkdtemp(prefix="bms-seq-accept-"))
    work_dir.mkdir(parents=True, exist_ok=True)
    corpus_dir = args.corpus_dir.resolve()
    py_bin = _discover_python(args.python, hints)
    apptainer = _discover_apptainer(args.apptainer_bin)
    container_cli = _discover_container_cli(args.container_runtime)
    dorado_sif = _discover_dorado_sif(args.dorado_sif, hints)
    weights_dir = _discover_dorado_weights(args.dorado_weights_dir, hints)
    device = ("cuda:0" if _has_cuda_gpu() else "cpu") if args.dorado_device == "auto" else args.dorado_device

    tiers = ["A", "B", "C"] if args.tier == "all" else [args.tier]
    results: list[CheckResult] = []
    t_start = time.monotonic()

    if "A" in tiers:
        results.append(_run_check("tier_a_corpus_integrity", "A", lambda: _check_tier_a_corpus(corpus_dir)))
        results.append(_run_check("tier_a_synthetic_read_report_and_mods", "A", lambda: _check_tier_a_read_report_and_mods(corpus_dir, work_dir, py_bin)))
        results.append(_run_check("tier_a_synthetic_dimer_support_ab1_igv", "A", lambda: _check_tier_a_dimer_support_ab1_igv(corpus_dir, work_dir, py_bin, apptainer, dorado_sif)))
        results.append(_run_check("tier_a_real_dorado_dna_mod_and_squiggle", "A", lambda: _check_tier_a_dorado_dna_mod_and_squiggle(corpus_dir, work_dir, py_bin, apptainer, dorado_sif, weights_dir, device)))
        results.append(_run_check("tier_a_real_dorado_dna_duplex", "A", lambda: _check_tier_a_dorado_duplex(corpus_dir, work_dir, py_bin, apptainer, dorado_sif, weights_dir, device)))
        results.append(_run_check("tier_a_real_dorado_rna004_mod_and_squiggle", "A", lambda: _check_tier_a_dorado_rna004(corpus_dir, work_dir, py_bin, apptainer, dorado_sif, weights_dir, device)))
        results.append(_run_check("tier_a_real_fast5_to_pod5", "A", lambda: _check_tier_a_fast5_to_pod5(corpus_dir, work_dir, py_bin)))
        results.append(_run_check("tier_a_real_raw_signal_blow5_and_squigulator", "A", lambda: _check_tier_a_raw_signal_and_squigulator(corpus_dir, work_dir, container_cli)))
        if args.skip_minknow:
            results.append(CheckResult(name="tier_a_real_minknow_sim_probe", tier="A", status="skipped_unprovisioned", duration_s=0.0, detail="Skipped via --skip-minknow"))
        else:
            results.append(_run_check("tier_a_real_minknow_sim_probe", "A", lambda: _check_tier_a_minknow_sim(py_bin)))

    if "B" in tiers:
        results.extend(_run_tier_b(corpus_dir, work_dir, hints, apptainer, py_bin, mode=args.tier_b_mode, selected_workflows=set(args.tier_b_workflow) or None))

    if "C" in tiers:
        results.extend(_run_tier_c(work_dir))

    summary = {
        "schema": "bms.sequencing_acceptance.v1",
        "tier": args.tier,
        "total_duration_s": round(time.monotonic() - t_start, 3),
        "counts": {
            "passed": sum(1 for r in results if r.status == "passed"),
            "failed": sum(1 for r in results if r.status == "failed"),
            "skipped_unprovisioned": sum(1 for r in results if r.status == "skipped_unprovisioned"),
        },
        "toolchain": {
            "python": py_bin,
            "apptainer": apptainer,
            "container_cli": container_cli,
            "dorado_sif_found": dorado_sif is not None,
            "dorado_weights_found": weights_dir is not None,
            "dorado_device": device,
        },
        "checks": [asdict(r) for r in results],
    }
    json_out = args.json_out.resolve() if args.json_out else (work_dir / "results.json")
    json_out.parent.mkdir(parents=True, exist_ok=True)
    json_out.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    for r in results:
        print(f"[{r.status.upper():21s}] ({r.duration_s:6.2f}s) {r.name}: {r.detail}")
    print(f"Summary: {summary['counts']} in {summary['total_duration_s']}s -> {json_out}")
    return 1 if summary["counts"]["failed"] > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
