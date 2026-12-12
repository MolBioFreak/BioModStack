#!/usr/bin/env python3
"""Bounded network-silent Squigualiser two-track comparison renderer with quantitative metrics."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import html
import json
import math
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from lib.ont_runtime_common import (
    ActiveResourceAudit,
    OPAQUE_SANDBOX_CSP_META,
    run_bounded_command as _run_bounded,
    sha256_file as sha,
    write_json,
)

MAX_HTML_BYTES = 48 * 1024 * 1024
MAX_TOTAL_OUTPUT_BYTES = 64 * 1024 * 1024
MAX_COMBINED_LOG_BYTES = 8 * 1024 * 1024


def build_plot_tracks_argv(commands_file: str, output_dir: str) -> list[str]:
    for value in (commands_file, output_dir):
        if value != "/output" and not value.startswith("/output/") and not value.startswith("/tmp/"):
            raise ValueError("comparison artifact path is outside governed runtime roots")
        if ".." in Path(value).parts:
            raise ValueError("comparison artifact path contains traversal")
    return [
        "squigualiser", "plot_tracks", "--shared_x", "--auto_height",
        "--tag_name", "comparison", "-f", commands_file, "-o", output_dir,
    ]


def write_plot_tracks_commands(path: Path, commands: list[list[str]]) -> dict[str, Any]:
    if len(commands) != 2:
        raise ValueError("comparison requires exactly two plot tracks")
    lines = ["num_commands=2", "plot_heights=*,*"]
    command_hashes: list[str] = []
    for index, command in enumerate(commands, start=1):
        if command[:2] != ["squigualiser", "plot_pileup"]:
            raise ValueError("comparison track command must use plot_pileup")
        tokens = command[1:]
        if any(not token or any(character.isspace() for character in token) for token in tokens):
            raise ValueError("comparison track command contains unsupported whitespace")
        lines.append(f"{index} " + " ".join(tokens))
        command_hashes.append(hashlib.sha256("\0".join(command).encode()).hexdigest())
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"schema": "bms.ont-comparison-track-commands.v1", "argv_sha256s": command_hashes}


def bounded_real_reference_mapping(
    parent: Path,
    read_id: str,
    work_dir: Path,
    contig: str,
    start: int,
    end: int,
    molecule_type: str = "dna",
) -> tuple[Path, dict[str, Any]]:
    """Materialize the one governed real-read PAF record used by this render."""
    try:
        import pysam  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("pysam is required to bound the real reference mapping") from exc
    if start < 1 or end < start or not Path(f"{parent}.tbi").is_file():
        raise ValueError("real reference mapping requires an indexed bounded region")
    plain = work_dir / "real_selected.paf"
    matches = 0
    with pysam.TabixFile(str(parent)) as source, plain.open("w", encoding="utf-8") as target:
        for line in source.fetch(contig, start - 1, end):
            fields = line.split("\t")
            if len(fields) < 12 or fields[0] != read_id:
                continue
            target.write(f"{line}\n")
            matches += 1
    if matches != 1:
        raise ValueError("real reference mapping must resolve the selected read exactly once")
    compressed = work_dir / "real_selected.paf.gz"
    pysam.tabix_compress(str(plain), str(compressed), force=True)
    start_col, end_col = (8, 7) if molecule_type == "rna" else (7, 8)
    pysam.tabix_index(
        str(compressed), seq_col=5, start_col=start_col, end_col=end_col,
        zerobased=True, force=True,
    )
    index = Path(f"{compressed}.tbi")
    if not compressed.is_file() or not index.is_file():
        raise RuntimeError("bounded real reference mapping lacks its exact index")
    return compressed, {
        "selected_read_id": read_id,
        "region": f"{contig}:{start}-{end}",
        "parent_sha256": sha(parent),
        "output_sha256": sha(compressed),
        "index_sha256": sha(index),
    }


def indexed_simulated_reference_mapping(
    parent: Path, work_dir: Path, molecule_type: str = "dna",
) -> tuple[Path, dict[str, Any]]:
    """Create the renderer-required indexed working form of simulator truth PAF."""
    try:
        import pysam  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("pysam is required to index simulated reference truth") from exc
    lines = parent.read_text(encoding="ascii").splitlines()
    if len(lines) != 1 or len(lines[0].split("\t")) < 12:
        raise ValueError("simulated normalized PAF must contain exactly one record")
    plain = work_dir / "simulated_selected.paf"
    plain.write_text(f"{lines[0]}\n", encoding="ascii")
    compressed = work_dir / "simulated_selected.paf.gz"
    pysam.tabix_compress(str(plain), str(compressed), force=True)
    start_col, end_col = (8, 7) if molecule_type == "rna" else (7, 8)
    pysam.tabix_index(
        str(compressed), seq_col=5, start_col=start_col, end_col=end_col,
        zerobased=True, force=True,
    )
    index = Path(f"{compressed}.tbi")
    if not compressed.is_file() or not index.is_file():
        raise RuntimeError("indexed simulated reference mapping is incomplete")
    return compressed, {
        "parent_sha256": sha(parent),
        "output_sha256": sha(compressed),
        "index_sha256": sha(index),
    }


def _fasta_id(path: Path) -> str:
    lines = path.read_text(encoding="ascii").splitlines()
    if len(lines) < 2 or not lines[0].startswith(">") or any(line.startswith(">") for line in lines[1:]):
        raise ValueError("simulated FASTA must contain exactly one record")
    read_id = lines[0][1:].split()[0]
    if not read_id:
        raise ValueError("simulated FASTA read identity is empty")
    return read_id


def _read_single_paf_line(path: Path) -> list[str] | None:
    try:
        if path.suffix == ".gz":
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                lines = [ln.strip() for ln in handle if ln.strip()]
        else:
            lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except OSError:
        return None
    if len(lines) != 1:
        return None
    fields = lines[0].split("\t")
    return fields if len(fields) >= 12 else None


def _extract_event_medians_from_paf(
    paf_fields: list[str],
    signal_pa: Sequence[float],
    *,
    start_1based: int,
    end_1based: int,
    base_shift: int = 0,
) -> dict[int, float]:
    """Map aligned ss:Z: events onto 0-based reference coordinates within [start-1, end)."""
    ss_tags = [f[5:] for f in paf_fields[12:] if f.startswith("ss:Z:")]
    if len(ss_tags) != 1:
        return {}
    strand = paf_fields[4]
    qstart = int(paf_fields[2])
    tstart = int(paf_fields[7])
    tend = int(paf_fields[8])
    tokens = re.findall(r"([0-9]+)([,DI])", ss_tags[0])
    if not tokens:
        return {}
    # Ascending target coords (DNA): '+' walks tstart -> tend-1; '-' walks tend-1 -> tstart.
    # Descending target coords (RNA): '+' walks tstart-1 -> tend; '-' walks tend -> tstart-1.
    if tstart < tend:
        ref_pos, step = (tstart, 1) if strand == "+" else (tend - 1, -1)
    else:
        ref_pos, step = (tstart - 1, -1) if strand == "+" else (tend, 1)
    sig_pos = qstart
    sig_len = len(signal_pa)
    lo_0, hi_0 = start_1based - 1, end_1based
    events: dict[int, float] = {}
    for num_text, op in tokens:
        val = int(num_text)
        if op == ",":
            seg_end = sig_pos + val
            if 0 <= sig_pos < seg_end <= sig_len:
                aligned_pos = ref_pos + base_shift
                if lo_0 <= aligned_pos < hi_0:
                    seg = sorted(float(signal_pa[i]) for i in range(sig_pos, seg_end) if math.isfinite(float(signal_pa[i])))
                    if seg:
                        mid = len(seg) // 2
                        events[aligned_pos] = seg[mid] if len(seg) % 2 == 1 else 0.5 * (seg[mid - 1] + seg[mid])
            sig_pos = seg_end
            ref_pos += step
        elif op == "D":
            ref_pos += val * step
        else:  # 'I'
            sig_pos += val
    return events


def _rank_average(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i + 1
        while j < len(order) and values[order[j]] == values[order[i]]:
            j += 1
        avg = 0.5 * (i + j - 1) + 1.0
        for k in range(i, j):
            ranks[order[k]] = avg
        i = j
    return ranks


def _pearson_r(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 2:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if vx <= 0.0 or vy <= 0.0:
        return None
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    r = cov / math.sqrt(vx * vy)
    return float(max(-1.0, min(1.0, r))) if math.isfinite(r) else None


def compute_comparison_metrics(
    *,
    real_blow5: Path,
    real_read_id: str,
    real_paf: Path,
    simulated_blow5: Path,
    simulated_read_id: str,
    simulated_paf: Path,
    start: int,
    end: int,
    orientation: str,
    scale_mode: str,
    base_shift: int = 0,
) -> dict[str, Any]:
    """Compute Contract B quantitative metrics over aligned ss events in [start, end]."""
    strand = "-" if orientation == "reverse" else "+"
    empty: dict[str, Any] = {
        "aligned_events": 0,
        "pearson_r": None,
        "spearman_r": None,
        "rmse_pa": None,
        "mad_pa": None,
        "mean_offset_pa": None,
        "scale_mode": str(scale_mode or "none"),
        "strand": strand,
    }
    real_fields = _read_single_paf_line(real_paf)
    sim_fields = _read_single_paf_line(simulated_paf)
    if real_fields is None or sim_fields is None:
        return empty
    try:
        import pyslow5  # type: ignore[import-not-found]
    except ImportError:
        return empty
    real_sig: Any = None
    sim_sig: Any = None
    try:
        rh = pyslow5.Open(str(real_blow5), "r")
        try:
            rec = rh.get_read(real_read_id, pA=True)
            if isinstance(rec, dict) and rec.get("signal") is not None:
                real_sig = rec["signal"]
        finally:
            rh.close()
        sh = pyslow5.Open(str(simulated_blow5), "r")
        try:
            rec = sh.get_read(simulated_read_id, pA=True)
            if isinstance(rec, dict) and rec.get("signal") is not None:
                sim_sig = rec["signal"]
        finally:
            sh.close()
    except Exception:
        return empty
    if real_sig is None or sim_sig is None:
        return empty
    real_events = _extract_event_medians_from_paf(
        real_fields, real_sig, start_1based=start, end_1based=end, base_shift=base_shift
    )
    sim_events = _extract_event_medians_from_paf(
        sim_fields, sim_sig, start_1based=start, end_1based=end, base_shift=0
    )
    common = sorted(set(real_events) & set(sim_events))
    if not common:
        return empty
    real_vec = [real_events[pos] for pos in common]
    sim_vec = [sim_events[pos] for pos in common]
    diffs = [r - s for r, s in zip(real_vec, sim_vec)]
    abs_diffs = sorted(abs(d) for d in diffs)
    n = len(diffs)
    rmse_pa = math.sqrt(sum(d * d for d in diffs) / n)
    mid = n // 2
    mad_pa = abs_diffs[mid] if n % 2 == 1 else 0.5 * (abs_diffs[mid - 1] + abs_diffs[mid])
    mean_offset_pa = sum(diffs) / n
    pearson_r = _pearson_r(real_vec, sim_vec)
    spearman_r = _pearson_r(_rank_average(real_vec), _rank_average(sim_vec)) if n >= 2 else None
    return {
        "aligned_events": n,
        "pearson_r": round(pearson_r, 6) if pearson_r is not None else None,
        "spearman_r": round(spearman_r, 6) if spearman_r is not None else None,
        "rmse_pa": round(rmse_pa, 4) if math.isfinite(rmse_pa) else None,
        "mad_pa": round(mad_pa, 4) if math.isfinite(mad_pa) else None,
        "mean_offset_pa": round(mean_offset_pa, 4) if math.isfinite(mean_offset_pa) else None,
        "scale_mode": str(scale_mode or "none"),
        "strand": strand,
    }


def run_bounded_command(command: list[str], *, timeout: float, log_limit_bytes: int) -> subprocess.CompletedProcess[bytes]:
    return _run_bounded(
        command,
        timeout=timeout,
        log_limit_bytes=log_limit_bytes,
        log_limit_message="comparison renderer command log ceiling exceeded",
    )


def _run(command: list[str], timeout: int = 600) -> dict[str, Any]:
    completed = run_bounded_command(command, timeout=timeout, log_limit_bytes=MAX_COMBINED_LOG_BYTES)
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr[-4096:].decode("utf-8", "replace") or "Squigualiser comparison command failed")
    return {
        "argv_sha256": hashlib.sha256("\0".join(command).encode()).hexdigest(),
        "returncode": completed.returncode,
        "stdout_sha256": hashlib.sha256(completed.stdout).hexdigest(),
        "stderr_sha256": hashlib.sha256(completed.stderr).hexdigest(),
    }


def _render_options(command: list[str], *, orientation: str, molecule_type: str,
                    kmer_length: int, base_shift: int, params: dict[str, Any]) -> None:
    command.extend(["--kmer_length", str(kmer_length), "--base_shift", str(base_shift),
                    "--base_limit", str(params["base_limit"]),
                    "--sig_plot_limit", str(params["signal_sample_limit"])])
    if molecule_type == "rna":
        command.append("--rna")
    elif molecule_type != "dna":
        raise ValueError("comparison molecule type is invalid")
    if orientation == "reverse":
        command.append("--plot_reverse")
    elif orientation != "forward":
        raise ValueError("comparison orientation is invalid")
    scale = params.get("scale", "none")
    if scale != "none":
        if scale not in {"medmad", "znorm"}:
            raise ValueError("comparison scale is unsupported")
        command.extend(["--sig_scale", scale])
    point_size = float(params.get("point_size", 0.5))
    if point_size != 0.5:
        if not point_size.is_integer():
            raise ValueError("Squigualiser accepts only 0.5 or integer point size")
        command.extend(["--point_size", str(int(point_size))])
    if params.get("fixed_width"):
        command.extend(["--base_width", str(params["base_width"])])
    if params.get("show_samples", True):
        command.append("--plot_num_samples")
    if not params.get("show_base_colours", True):
        command.append("--no_colours")
    if params.get("remove_signal_outliers"):
        command.append("--remove_signal_outliers")


def _inject_labels(
    path: Path,
    *,
    real_label: str,
    simulated_label: str,
    comparison_metrics: dict[str, Any] | None = None,
) -> None:
    text = path.read_text(encoding="utf-8")
    head_idx = text.lower().find("<head>")
    if head_idx >= 0 and "Content-Security-Policy" not in text[:head_idx + 1024]:
        text = text[:head_idx + len("<head>")] + OPAQUE_SANDBOX_CSP_META + text[head_idx + len("<head>"):]
    metrics_html = ""
    if isinstance(comparison_metrics, dict) and int(comparison_metrics.get("aligned_events", 0)) > 0:
        parts = [f"Aligned events: {comparison_metrics['aligned_events']}"]
        if comparison_metrics.get("pearson_r") is not None:
            parts.append(f"Pearson r: {comparison_metrics['pearson_r']:.3f}")
        if comparison_metrics.get("spearman_r") is not None:
            parts.append(f"Spearman r: {comparison_metrics['spearman_r']:.3f}")
        if comparison_metrics.get("rmse_pa") is not None:
            parts.append(f"RMSE: {comparison_metrics['rmse_pa']:.2f} pA")
        if comparison_metrics.get("mad_pa") is not None:
            parts.append(f"MAD: {comparison_metrics['mad_pa']:.2f} pA")
        if comparison_metrics.get("mean_offset_pa") is not None:
            parts.append(f"Mean offset: {comparison_metrics['mean_offset_pa']:+.2f} pA")
        metrics_html = f'<div style="font-weight:500;margin-top:4px">{html.escape(" | ".join(parts))}</div>'
    banner = (
        '<div id="bms-comparison-authority" style="font:600 14px sans-serif;padding:10px;'
        'border:2px solid #8a5b00;background:#fff4d6;color:#2d2100">'
        f'<div>{html.escape(real_label)}</div><div>{html.escape(simulated_label)}</div>'
        '<div>Simulated signal is model-derived from the selected reference and profile. '
        'It is not instrument-acquired evidence.</div>'
        f'{metrics_html}</div>'
    )
    insertion = text.lower().find("<body")
    if insertion >= 0:
        close = text.find(">", insertion)
        text = text[:close + 1] + banner + text[close + 1:]
    else:
        text = banner + text
    path.write_text(text, encoding="utf-8")


def validate_comparison_html(path: Path, *, real_read_id: str, profile_id: str) -> dict[str, int | str]:
    info = path.lstat()
    if path.is_symlink() or not path.is_file() or not 1 <= info.st_size <= MAX_HTML_BYTES:
        raise RuntimeError("comparison HTML violates bounded regular-file policy")
    raw = path.read_bytes()
    text = raw.decode("utf-8", "strict")
    audit = ActiveResourceAudit()
    try:
        audit.feed(text)
        audit.close()
    except Exception as exc:
        raise RuntimeError("comparison HTML markup is malformed") from exc
    if audit.violations or "file://" in text.lower():
        raise RuntimeError("comparison HTML contains an external active resource")
    required = (
        f"REAL · INSTRUMENT ACQUIRED · {real_read_id}",
        f"SIMULATED IDEAL · SQUIGULATOR 0.5.0 · {profile_id}",
        "Simulated signal is model-derived from the selected reference and profile. It is not instrument-acquired evidence.",
    )
    if not all(label in text for label in required) or "Bokeh" not in text:
        raise RuntimeError("comparison HTML lacks visible governed plot labels")
    return {"sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": info.st_size}


def render_comparison(
    *, output: Path, real_blow5: Path, real_mapping: Path, real_moves: Path,
    reference_fasta: Path, simulated_blow5: Path, simulated_fasta: Path,
    simulated_mapping: Path, real_read_id: str, profile_id: str, contig: str,
    start: int, end: int, orientation: str, molecule_type: str,
    real_kmer_length: int, simulated_kmer_length: int,
    base_shift: int, render_params: dict[str, Any],
) -> dict[str, Any]:
    reference_sha256 = sha(reference_fasta)
    if not real_mapping.name.endswith(".gz") or not Path(f"{real_mapping}.tbi").is_file():
        raise ValueError("real mapping requires its exact adjacent tabix index")
    for blow5 in (real_blow5, simulated_blow5):
        if not Path(f"{blow5}.idx").is_file():
            raise ValueError("comparison BLOW5 requires its exact adjacent index")
    simulated_read_id = _fasta_id(simulated_fasta)
    output.mkdir(parents=True, exist_ok=True)
    receipts: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="bms-comparison-render-") as temporary:
        work = Path(temporary)
        bounded_real_mapping, bounded_mapping_receipt = bounded_real_reference_mapping(
            real_mapping, real_read_id, work, contig, start, end, molecule_type
        )
        receipts["real_mapping_subset"] = bounded_mapping_receipt
        indexed_simulated_mapping, simulated_mapping_receipt = indexed_simulated_reference_mapping(
            simulated_mapping, work, molecule_type
        )
        receipts["simulated_mapping_index"] = simulated_mapping_receipt
        comparison_metrics = compute_comparison_metrics(
            real_blow5=real_blow5,
            real_read_id=real_read_id,
            real_paf=bounded_real_mapping,
            simulated_blow5=simulated_blow5,
            simulated_read_id=simulated_read_id,
            simulated_paf=simulated_mapping,
            start=start,
            end=end,
            orientation=orientation,
            scale_mode=str(render_params.get("scale", "none")),
            base_shift=base_shift,
        )
        real_command = ["squigualiser", "plot_pileup", "--file", str(reference_fasta),
                        "--slow5", str(real_blow5), "--alignment", str(bounded_real_mapping),
                        "--region", f"{contig}:{start}-{end}", "--plot_limit", "1"]
        _render_options(real_command, orientation=orientation, molecule_type=molecule_type,
                        kmer_length=real_kmer_length, base_shift=base_shift, params=render_params)
        simulated_command = ["squigualiser", "plot_pileup", "--file", str(reference_fasta),
                             "--slow5", str(simulated_blow5), "--alignment", str(indexed_simulated_mapping),
                             "--region", f"{contig}:{start}-{end}", "--plot_limit", "1"]
        _render_options(simulated_command, orientation=orientation, molecule_type=molecule_type,
                        kmer_length=simulated_kmer_length, base_shift=0, params=render_params)
        commands_file = work / "plot_tracks.commands"
        command_receipt = write_plot_tracks_commands(commands_file, [real_command, simulated_command])
        receipts["real_track"] = {"execution": "embedded_in_plot_tracks", "argv_sha256": command_receipt["argv_sha256s"][0], "kmer_length": real_kmer_length}
        receipts["simulated_track"] = {"execution": "embedded_in_plot_tracks", "argv_sha256": command_receipt["argv_sha256s"][1], "kmer_length": simulated_kmer_length}
        track_command = build_plot_tracks_argv(str(commands_file), str(output))
        receipts["plot_tracks"] = {**_run(track_command), "track_commands": command_receipt}
    real_label = f"REAL · INSTRUMENT ACQUIRED · {real_read_id}"
    simulated_label = f"SIMULATED IDEAL · SQUIGULATOR 0.5.0 · {profile_id}"
    final = output / "comparison.html"
    _inject_labels(final, real_label=real_label, simulated_label=simulated_label, comparison_metrics=comparison_metrics)
    html_receipt = validate_comparison_html(final, real_read_id=real_read_id, profile_id=profile_id)
    total = sum(path.stat().st_size for path in output.iterdir() if path.is_file())
    if total > MAX_TOTAL_OUTPUT_BYTES:
        raise RuntimeError("comparison renderer total output exceeds bounded policy")
    return {
        "schema": "bms.ont-comparison-render-receipt.v1",
        "stage_order": ["real_track", "simulated_track", "plot_tracks"],
        "commands": receipts, "comparison_html": html_receipt,
        "comparison_metrics": comparison_metrics,
        "selected_read_id": real_read_id, "generated_read_id": simulated_read_id,
        "region": {"contig": contig, "start": start, "end": end},
        "parent_sha256s": {
            "real_blow5_sha256": sha(real_blow5), "real_blow5_index_sha256": sha(Path(f"{real_blow5}.idx")),
            "real_mapping_sha256": sha(real_mapping), "real_mapping_index_sha256": sha(Path(f"{real_mapping}.tbi")),
            "real_moves_sha256": sha(real_moves), "simulated_blow5_sha256": sha(simulated_blow5),
            "reference_fasta_sha256": reference_sha256,
            "simulated_blow5_index_sha256": sha(Path(f"{simulated_blow5}.idx")),
            "simulated_fasta_sha256": sha(simulated_fasta), "simulated_mapping_sha256": sha(simulated_mapping),
        },
    }


def _parse_render_params(raw: str) -> dict[str, Any]:
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("render parameters must be an object")
    allowed = {"scale", "point_size", "fixed_width", "base_width", "base_limit",
               "signal_sample_limit", "show_samples", "show_base_colours", "remove_signal_outliers"}
    if set(value) - allowed:
        raise ValueError("render parameters contain unsupported fields")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation")
    render = sub.add_parser("render")
    for name in ("real-blow5", "real-mapping", "real-moves", "reference-fasta", "simulated-blow5", "simulated-fasta", "simulated-mapping"):
        render.add_argument(f"--{name}", type=Path, required=True)
    render.add_argument("--producer-manifest", type=Path, required=True)
    render.add_argument("--real-read-id", required=True)
    render.add_argument("--profile-id", required=True)
    render.add_argument("--contig", required=True)
    render.add_argument("--start", type=int, required=True)
    render.add_argument("--end", type=int, required=True)
    render.add_argument("--orientation", choices=("forward", "reverse"), required=True)
    render.add_argument("--molecule-type", choices=("dna", "rna"), required=True)
    render.add_argument("--real-kmer-length", type=int, required=True)
    render.add_argument("--simulated-kmer-length", type=int, required=True)
    render.add_argument("--base-shift", type=int, required=True)
    render.add_argument("--render-params-json", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.operation == "render":
        receipt = render_comparison(
            output=Path("/output"), real_blow5=args.real_blow5,
            real_mapping=args.real_mapping, real_moves=args.real_moves, reference_fasta=args.reference_fasta,
            simulated_blow5=args.simulated_blow5, simulated_fasta=args.simulated_fasta,
            simulated_mapping=args.simulated_mapping, real_read_id=args.real_read_id,
            profile_id=args.profile_id, contig=args.contig, start=args.start, end=args.end,
            orientation=args.orientation, molecule_type=args.molecule_type,
            real_kmer_length=args.real_kmer_length,
            simulated_kmer_length=args.simulated_kmer_length,
            base_shift=args.base_shift, render_params=_parse_render_params(args.render_params_json),
        )
        producer_manifest = json.loads(args.producer_manifest.read_text(encoding="utf-8"))
        artifacts = [item for item in producer_manifest.get("artifacts", []) if item.get("kind") != "producer_manifest"]
        artifacts.append({"kind": "comparison_html", "filename": "comparison.html", "media_type": "text/html",
                          **receipt["comparison_html"], "validation_receipt": receipt})
        manifest = {
            "schema": "bms.ont-signal-comparison-manifest.v1",
            "artifacts": artifacts,
            "parents": receipt["parent_sha256s"],
            "producer": producer_manifest,
            "renderer": receipt,
            "comparison_metrics": receipt["comparison_metrics"],
        }
        write_json(Path("/output/comparison_manifest.json"), manifest)
        return 0
    _parser().print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
