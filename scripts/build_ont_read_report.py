#!/usr/bin/env python3
"""Build a full-BAM bms.ngs.read-report.v1 JSON summary.

Uses pysam when installed, otherwise streams through `samtools view` using
Python's standard library so no additional container binaries are required.
"""

from __future__ import annotations

import argparse
import array
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Sequence

REPORT_SCHEMA = "bms.ngs.read-report.v1"
REPORT_VERSION = 3
QSCORE_METHOD = "base_weighted_error_probability"
POLY_A_BIN_NT = 10
REFERENCE_LIST_LIMIT = 50
HISTOGRAM_BINS = 60
MOD_PROBABILITY_THRESHOLD = 0.5
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CIGAR_RE = re.compile(r"(\d+)([MIDNSHP=X])")
_COMPLEMENT = str.maketrans("ACGTNacgtn", "TGCANtgcan")
_DCM = {"CCAGG", "CCTGG"}

MOD_CODE_NAMES = {
    "m": "5mC", "h": "5hmC", "f": "5fC", "c": "5caC", "a": "6mA", "o": "8oxoG",
    "21839": "4mC", "17596": "inosine", "17802": "pseU", "19227": "2OmeU",
    "19228": "2OmeC", "19229": "2OmeG", "69426": "2OmeA",
}
RNA_MOD_CODE_NAMES = {**MOD_CODE_NAMES, "a": "m6A", "m": "m5C"}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _n50(length_counts: Counter[int]) -> int:
    total = sum(length * count for length, count in length_counts.items())
    running = 0
    for length in sorted(length_counts, reverse=True):
        running += length * length_counts[length]
        if running * 2 >= total:
            return length
    return 0


def _histogram(length_counts: Counter[int]) -> dict[str, Any]:
    if not length_counts:
        return {"bin_width_bp": 1, "bins": []}
    high = max(length_counts)
    width = max(1, math.ceil((high + 1) / HISTOGRAM_BINS))
    counts: Counter[int] = Counter()
    bases: Counter[int] = Counter()
    for length, count in length_counts.items():
        bucket = length // width
        counts[bucket] += count
        bases[bucket] += length * count
    return {
        "bin_width_bp": width,
        "bins": [
            {"start_bp": index * width, "end_bp_exclusive": (index + 1) * width,
             "read_count": counts.get(index, 0), "base_count": bases.get(index, 0)}
            for index in range(max(counts) + 1)
        ],
    }


def _qscore_from_error_probability(p_err: float) -> float:
    if p_err <= 0.0:
        return 120.0
    return -10.0 * math.log10(p_err)


def _median_qscore(qualities: Sequence[float]) -> float | None:
    if not qualities:
        return None
    ordered = sorted(qualities)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return round(ordered[middle], 3)
    return round((ordered[middle - 1] + ordered[middle]) / 2.0, 3)


def _motif_context(code_name: str, canonical: str, strand: int, sequence: str, index: int) -> str | None:
    if code_name == "6mA":
        if canonical == "A" and strand == 0 and index >= 1 and sequence[index - 1:index + 3] == "GATC":
            return "GATC"
        if canonical == "T" and strand == 1 and index >= 2 and sequence[index - 2:index + 2] == "GATC":
            return "GATC"
    if code_name == "5mC":
        if canonical == "C" and strand == 0 and index >= 1 and sequence[index - 1:index + 4] in _DCM:
            return "CCWGG"
        if canonical == "G" and strand == 1 and index >= 3 and sequence[index - 3:index + 2] in _DCM:
            return "CCWGG"
    return None


def _new_mod_bucket() -> dict[str, int]:
    return {
        "called_sites": 0,
        "canonical_base_sites": 0,
        "threshold_emitted_sites": 0,
        "modified_sites": 0,
        "reads": 0,
        "implicit_reads": 0,
        "explicit_reads": 0,
    }


def _new_motif_bucket() -> dict[str, int]:
    return {
        "called_sites": 0,
        "canonical_base_sites": 0,
        "threshold_emitted_sites": 0,
        "modified_sites": 0,
    }


def _parse_mm_ml(
    forward_sequence: str,
    mm_tag: str,
    ml_values: Sequence[int] | None,
) -> tuple[dict[tuple[str, int, str], list[tuple[int, int]]], dict[tuple[str, int, str], str]]:
    """Parse SAMtags 1.7 MM/Mm + ML/Ml in original forward-read orientation.

    Retains every declared (canonical, strand, code) header including zero-delta
    entries so unmethylated reads are never dropped from canonical denominators.
    Per SAMtags 1.7, an absent ML tag implies modification probability 1.0 (255).
    """
    seq = forward_sequence.upper()
    if not mm_tag:
        return {}, {}
    pos_cache: dict[str, list[int]] = {}
    all_positions: list[int] | None = None
    mods: dict[tuple[str, int, str], list[tuple[int, int]]] = {}
    header_modes: dict[tuple[str, int, str], str] = {}
    ml_idx = 0
    ml_len = len(ml_values) if ml_values is not None else 0

    for entry in mm_tag.split(";"):
        if not entry:
            continue
        parts = entry.split(",")
        head = parts[0]
        if len(head) < 3:
            continue
        raw_canonical = head[0].upper()
        canonical = "T" if raw_canonical == "U" else raw_canonical
        strand_char = head[1]
        if strand_char not in ("+", "-"):
            continue
        strand = 1 if strand_char == "-" else 0
        codes_raw = head[2:]
        mode = codes_raw[-1] if codes_raw and codes_raw[-1] in ".?" else "."
        if codes_raw and codes_raw[-1] in ".?":
            codes_raw = codes_raw[:-1]
        if not codes_raw:
            continue
        codes = [codes_raw] if codes_raw.isdigit() else list(codes_raw)
        for code in codes:
            key = (canonical, strand, code)
            # Keep '.' if seen alongside '?' for the same tuple on one read.
            if key not in header_modes or mode == ".":
                header_modes[key] = mode
            mods.setdefault(key, [])

        deltas = [int(token) for token in parts[1:] if token != ""]
        if not deltas or not seq:
            continue

        if canonical == "N":
            if all_positions is None:
                all_positions = list(range(len(seq)))
            positions = all_positions
        else:
            positions = pos_cache.get(canonical)
            if positions is None:
                positions = [index for index, base in enumerate(seq) if base == canonical]
                pos_cache[canonical] = positions

        cursor = 0
        for delta in deltas:
            cursor += delta
            if cursor >= len(positions):
                ml_idx += len(codes)
                cursor += 1
                continue
            seq_pos = positions[cursor]
            cursor += 1
            for code in codes:
                if ml_values is None:
                    quality = 255
                elif ml_idx < ml_len:
                    quality = int(ml_values[ml_idx])
                else:
                    quality = 0
                ml_idx += 1
                mods[(canonical, strand, code)].append((seq_pos, quality))

    return mods, header_modes


def _tally_modifications(
    mods: dict[tuple[str, int, str], list[tuple[int, int]]],
    forward_sequence: str,
    header_modes: dict[tuple[str, int, str], str],
    totals: dict[str, dict[str, int]],
    motifs: dict[str, dict[str, int]],
    *,
    rna: bool,
) -> None:
    if not header_modes:
        return
    sequence = forward_sequence.upper()
    pos_cache: dict[str, list[int]] = {}
    all_positions: list[int] | None = None
    for (canonical, _strand, code), mode in header_modes.items():
        strand = int(_strand)
        sign = "-" if strand == 1 else "+"
        code_str = str(code)
        name = (RNA_MOD_CODE_NAMES if rna else MOD_CODE_NAMES).get(code_str, code_str)
        display_canonical = "U" if (rna and canonical == "T") else canonical
        key = f"{display_canonical}{sign}{name}"
        calls = mods.get((canonical, strand, code_str), [])
        probability = {position: (quality + 0.5) / 256.0 for position, quality in calls}
        if sequence:
            if canonical == "N":
                if all_positions is None:
                    all_positions = list(range(len(sequence)))
                canonical_sites = all_positions
            else:
                canonical_sites = pos_cache.get(canonical)
                if canonical_sites is None:
                    canonical_sites = [index for index, base in enumerate(sequence) if base == canonical]
                    pos_cache[canonical] = canonical_sites
        else:
            canonical_sites = sorted(probability)
        entry = totals[key]
        entry["canonical_base_sites"] += len(canonical_sites)
        entry["threshold_emitted_sites"] += len(probability)
        entry["called_sites"] += len(canonical_sites)
        entry["modified_sites"] += sum(1 for prob in probability.values() if prob >= MOD_PROBABILITY_THRESHOLD)
        entry["reads"] += 1
        if mode == ".":
            entry["implicit_reads"] += 1
        else:
            entry["explicit_reads"] += 1
        if not sequence or rna:
            continue
        for index in canonical_sites:
            motif = _motif_context(name, canonical, strand, sequence, index)
            if motif is None:
                continue
            bucket = motifs[f"{key}@{motif}"]
            bucket["canonical_base_sites"] += 1
            bucket["called_sites"] += 1
            if index in probability:
                bucket["threshold_emitted_sites"] += 1
                if probability[index] >= MOD_PROBABILITY_THRESHOLD:
                    bucket["modified_sites"] += 1


def _poly_a_summary(estimated_counts: Counter[int], tagged_reads: int, reads: int) -> dict[str, Any] | None:
    if tagged_reads == 0:
        return None
    estimated_reads = sum(estimated_counts.values())
    median: float | int | None = None
    mean_tail: float | None = None
    longest_tail: int | None = None
    if estimated_reads:
        sorted_items = sorted(estimated_counts.items())
        longest_tail = sorted_items[-1][0]
        total_tail = sum(value * count for value, count in sorted_items)
        mean_tail = round(total_tail / estimated_reads, 2)

        def _nth(target: int) -> int:
            seen = 0
            for value, count in sorted_items:
                seen += count
                if seen > target:
                    return value
            return sorted_items[-1][0]

        middle = estimated_reads // 2
        median = _nth(middle) if estimated_reads % 2 else (_nth(middle - 1) + _nth(middle)) / 2
    bins: Counter[int] = Counter()
    for value, count in estimated_counts.items():
        bins[value // POLY_A_BIN_NT] += count
    return {
        "source": "Dorado pt tag, one value per read",
        "reads": reads,
        "estimated_reads": estimated_reads,
        "no_estimate_reads": tagged_reads - estimated_reads,
        "zero_length_reads": estimated_counts.get(0, 0),
        "reads_without_tag": reads - tagged_reads,
        "median_tail_nt": median,
        "mean_tail_nt": mean_tail,
        "longest_tail_nt": longest_tail,
        "histogram": {
            "bin_width_nt": POLY_A_BIN_NT,
            "bins": [{"start_nt": index * POLY_A_BIN_NT, "end_nt_exclusive": (index + 1) * POLY_A_BIN_NT, "read_count": count}
                     for index, count in sorted(bins.items())],
        },
    }


def _assemble_report(
    *,
    bam_path: Path,
    bam_sha256: str | None,
    artifact_kind: str,
    rna: bool,
    programs: list[dict[str, Any]],
    read_groups: list[dict[str, Any]],
    references: list[dict[str, Any]],
    length_counts: Counter[int],
    read_count: int,
    total_bases: int,
    longest_read_bp: int,
    qualities: array.array,
    weighted_error_sum: float,
    weighted_base_count: int,
    unweighted_error_sum: float,
    q_read_count: int,
    reads_q10: int,
    reads_q20: int,
    mapped: int,
    unmapped: int,
    secondary: int,
    supplementary: int,
    contigs: Counter[str],
    move_tagged: int,
    poly_a_estimated: Counter[int],
    poly_a_tagged: int,
    modifications: dict[str, dict[str, int]],
    motif_calls: dict[str, dict[str, int]],
) -> dict[str, Any]:
    if q_read_count > 0:
        unweighted_mean_qscore = round(_qscore_from_error_probability(unweighted_error_sum / q_read_count), 3)
        if weighted_base_count > 0:
            mean_qscore = round(_qscore_from_error_probability(weighted_error_sum / weighted_base_count), 3)
        else:
            mean_qscore = unweighted_mean_qscore
    else:
        mean_qscore = None
        unweighted_mean_qscore = None
    return {
        "schema": REPORT_SCHEMA,
        "report_version": REPORT_VERSION,
        "source_bam_sha256": bam_sha256,
        "source_artifact": {
            "artifact_id": None,
            "kind": artifact_kind,
            "filename": bam_path.name,
            "sha256": bam_sha256,
            "size_bytes": bam_path.stat().st_size,
            "url": None,
        },
        "truncated_at_reads": None,
        "reads": read_count,
        "total_bases": total_bases,
        "mean_read_length_bp": round(total_bases / read_count, 2) if read_count else 0,
        "n50_read_length_bp": _n50(length_counts),
        "longest_read_bp": longest_read_bp,
        "mean_qscore": mean_qscore,
        "unweighted_mean_qscore": unweighted_mean_qscore,
        "qscore_method": QSCORE_METHOD,
        "median_qscore": _median_qscore(qualities),
        "reads_q10_or_better": reads_q10,
        "reads_q20_or_better": reads_q20,
        "read_length_histogram": _histogram(length_counts),
        "alignment": {
            "aligned": bool(references),
            "mapped_reads": mapped,
            "unmapped_reads": unmapped,
            "secondary_records": secondary,
            "supplementary_records": supplementary,
            "references": references[:REFERENCE_LIST_LIMIT],
            "reference_count": len(references),
            "reads_per_reference": dict(contigs.most_common(REFERENCE_LIST_LIMIT)),
            "references_with_reads": len(contigs),
            "reference_list_limit": REFERENCE_LIST_LIMIT,
        },
        "move_tagged_reads": move_tagged,
        "poly_a": _poly_a_summary(poly_a_estimated, poly_a_tagged, read_count),
        "molecule_type": "rna" if rna else "dna",
        "modifications": {
            "probability_threshold": MOD_PROBABILITY_THRESHOLD,
            "method": {
                "source": "read MM/ML tags",
                "population": "primary reads",
                "denominator": "canonical bases of the modified base type on MM-tagged reads (threshold_emitted_sites reported separately)",
                "filter": "none",
            },
            "by_code": [
                {"code": key, **value,
                 "modified_fraction": round(value["modified_sites"] / value["called_sites"], 6) if value["called_sites"] else 0.0,
                 "emitted_modified_fraction": round(value["modified_sites"] / value["threshold_emitted_sites"], 6) if value["threshold_emitted_sites"] else 0.0}
                for key, value in sorted(modifications.items())
            ],
            "by_motif": [
                {"code": key.split("@")[0], "motif": key.split("@")[1], **value,
                 "modified_fraction": round(value["modified_sites"] / value["called_sites"], 6) if value["called_sites"] else 0.0,
                 "emitted_modified_fraction": round(value["modified_sites"] / value["threshold_emitted_sites"], 6) if value["threshold_emitted_sites"] else 0.0}
                for key, value in sorted(motif_calls.items())
            ],
        },
        "programs": programs,
        "read_groups": read_groups,
    }


def _build_with_pysam(
    bam_path: Path,
    *,
    bam_sha256: str | None,
    artifact_kind: str,
    molecule_type: str | None,
) -> dict[str, Any]:
    import pysam

    length_counts: Counter[int] = Counter()
    qualities = array.array("d")
    weighted_error_sum = 0.0
    weighted_base_count = 0
    unweighted_error_sum = 0.0
    q_read_count = 0
    reads_q10 = 0
    reads_q20 = 0
    read_count = 0
    total_bases = 0
    longest_read_bp = 0
    mapped = unmapped = secondary = supplementary = 0
    contigs: Counter[str] = Counter()
    modifications: dict[str, dict[str, int]] = defaultdict(_new_mod_bucket)
    motif_calls: dict[str, dict[str, int]] = defaultdict(_new_motif_bucket)
    move_tagged = 0
    poly_a_estimated: Counter[int] = Counter()
    poly_a_tagged = 0

    with pysam.AlignmentFile(str(bam_path), "rb", check_sq=False) as handle:
        header = handle.header.to_dict()
        rna = (molecule_type or "").lower() == "rna" if molecule_type else any(
            "basecall_model=rna" in str(item.get("DS") or "") for item in header.get("RG", []))
        for read in handle.fetch(until_eof=True):
            if read.is_secondary:
                secondary += 1
                continue
            if read.is_supplementary:
                supplementary += 1
                continue
            length = read.query_length or (len(read.query_sequence) if read.query_sequence else 0)
            length_counts[length] += 1
            read_count += 1
            total_bases += length
            if length > longest_read_bp:
                longest_read_bp = length
            read_q: float | None = None
            if read.has_tag("qs"):
                candidate_q = float(read.get_tag("qs"))
                if math.isfinite(candidate_q):
                    read_q = candidate_q
            if read_q is None and read.query_qualities is not None and len(read.query_qualities):
                errors = sum(10.0 ** (-q / 10.0) for q in read.query_qualities) / len(read.query_qualities)
                read_q = _qscore_from_error_probability(max(errors, 1e-12))
            if read_q is not None:
                qualities.append(read_q)
                read_err = 10.0 ** (-read_q / 10.0)
                unweighted_error_sum += read_err
                q_read_count += 1
                if length > 0:
                    weighted_error_sum += length * read_err
                    weighted_base_count += length
                if read_q >= 10:
                    reads_q10 += 1
                if read_q >= 20:
                    reads_q20 += 1
            if read.is_unmapped:
                unmapped += 1
            else:
                mapped += 1
                contigs[read.reference_name] += 1
            if read.has_tag("mv"):
                move_tagged += 1
            if read.has_tag("pt"):
                poly_a_tagged += 1
                pt_value = int(read.get_tag("pt"))
                if pt_value >= 0:
                    poly_a_estimated[pt_value] += 1
            mm_tag = ""
            if read.has_tag("MM"):
                mm_tag = str(read.get_tag("MM"))
            elif read.has_tag("Mm"):
                mm_tag = str(read.get_tag("Mm"))
            forward_seq = read.get_forward_sequence() or ""
            if mm_tag and forward_seq:
                ml_values: Sequence[int] | None = None
                if read.has_tag("ML"):
                    ml_values = read.get_tag("ML")
                elif read.has_tag("Ml"):
                    ml_values = read.get_tag("Ml")
                mods, header_modes = _parse_mm_ml(forward_seq, mm_tag, ml_values)
                _tally_modifications(mods, forward_seq, header_modes, modifications, motif_calls, rna=rna)

    programs = [
        {"id": item.get("ID"), "program": item.get("PN"), "version": item.get("VN"),
         "command": (item.get("CL") or "")[:400]}
        for item in header.get("PG", [])
    ]
    read_groups = [
        {"id": item.get("ID"), "basecall_model": item.get("DS", "")[:400]}
        for item in header.get("RG", [])
    ]
    references = [{"name": item.get("SN"), "length": item.get("LN")} for item in header.get("SQ", [])]
    return _assemble_report(
        bam_path=bam_path,
        bam_sha256=bam_sha256,
        artifact_kind=artifact_kind,
        rna=rna,
        programs=programs,
        read_groups=read_groups,
        references=references,
        length_counts=length_counts,
        read_count=read_count,
        total_bases=total_bases,
        longest_read_bp=longest_read_bp,
        qualities=qualities,
        weighted_error_sum=weighted_error_sum,
        weighted_base_count=weighted_base_count,
        unweighted_error_sum=unweighted_error_sum,
        q_read_count=q_read_count,
        reads_q10=reads_q10,
        reads_q20=reads_q20,
        mapped=mapped,
        unmapped=unmapped,
        secondary=secondary,
        supplementary=supplementary,
        contigs=contigs,
        move_tagged=move_tagged,
        poly_a_estimated=poly_a_estimated,
        poly_a_tagged=poly_a_tagged,
        modifications=modifications,
        motif_calls=motif_calls,
    )


def _query_length_from_cigar(cigar: str) -> int:
    if not cigar or cigar == "*":
        return 0
    return sum(int(length) for length, op in _CIGAR_RE.findall(cigar) if op in {"M", "I", "S", "=", "X"})


def _parse_sam_header(header_text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    programs: list[dict[str, Any]] = []
    read_groups: list[dict[str, Any]] = []
    references: list[dict[str, Any]] = []
    saw_header = False
    for raw_line in header_text.splitlines():
        if not raw_line:
            continue
        if not raw_line.startswith("@"):
            raise RuntimeError("samtools view -H returned non-header content")
        saw_header = True
        parts = raw_line.split("\t")
        record_type = parts[0]
        fields: dict[str, str] = {}
        for token in parts[1:]:
            if ":" in token:
                tag, value = token.split(":", 1)
                fields[tag] = value
        if record_type == "@PG":
            programs.append({
                "id": fields.get("ID"),
                "program": fields.get("PN"),
                "version": fields.get("VN"),
                "command": (fields.get("CL") or "")[:400],
            })
        elif record_type == "@RG":
            read_groups.append({
                "id": fields.get("ID"),
                "basecall_model": fields.get("DS", "")[:400],
            })
        elif record_type == "@SQ":
            ln_raw = fields.get("LN")
            ln_value = int(ln_raw) if ln_raw is not None and ln_raw.isdigit() else None
            references.append({"name": fields.get("SN"), "length": ln_value})
    if not saw_header:
        raise RuntimeError("BAM header is empty")
    return programs, read_groups, references


def _build_with_samtools(
    bam_path: Path,
    *,
    bam_sha256: str | None,
    artifact_kind: str,
    molecule_type: str | None,
    samtools_cmd: Sequence[str],
) -> dict[str, Any]:
    with bam_path.open("rb") as probe:
        magic = probe.read(2)
    if magic != b"\x1f\x8b":
        raise RuntimeError("input file does not have BGZF/BAM magic bytes")

    header_proc = subprocess.run(
        [*samtools_cmd, "view", "-H", str(bam_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if header_proc.returncode != 0:
        raise RuntimeError(f"samtools view -H failed ({header_proc.returncode}): {header_proc.stderr.strip()}")
    programs, read_groups, references = _parse_sam_header(header_proc.stdout)
    rna = (molecule_type or "").lower() == "rna" if molecule_type else any(
        "basecall_model=rna" in str(item.get("basecall_model") or "") for item in read_groups)

    length_counts: Counter[int] = Counter()
    qualities = array.array("d")
    weighted_error_sum = 0.0
    weighted_base_count = 0
    unweighted_error_sum = 0.0
    q_read_count = 0
    reads_q10 = 0
    reads_q20 = 0
    read_count = 0
    total_bases = 0
    longest_read_bp = 0
    mapped = unmapped = secondary = supplementary = 0
    contigs: Counter[str] = Counter()
    modifications: dict[str, dict[str, int]] = defaultdict(_new_mod_bucket)
    motif_calls: dict[str, dict[str, int]] = defaultdict(_new_motif_bucket)
    move_tagged = 0
    poly_a_estimated: Counter[int] = Counter()
    poly_a_tagged = 0

    proc = subprocess.Popen(
        [*samtools_cmd, "view", str(bam_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    assert proc.stdout is not None
    try:
        for raw_line in proc.stdout:
            line = raw_line.rstrip("\r\n")
            if not line:
                continue
            cols = line.split("\t")
            if len(cols) < 11:
                raise RuntimeError("malformed SAM record from samtools view")
            flag = int(cols[1])
            if flag & 0x100:
                secondary += 1
                continue
            if flag & 0x800:
                supplementary += 1
                continue
            rname = cols[2]
            cigar = cols[5]
            seq = cols[9]
            qual = cols[10]
            length = 0 if seq == "*" else len(seq)
            if length == 0:
                length = _query_length_from_cigar(cigar)
            length_counts[length] += 1
            read_count += 1
            total_bases += length
            if length > longest_read_bp:
                longest_read_bp = length

            qs_val: float | None = None
            has_mv = False
            pt_val: int | None = None
            mm_upper: str | None = None
            mm_lower: str | None = None
            ml_upper: list[int] | None = None
            ml_lower: list[int] | None = None

            for tag in cols[11:]:
                prefix = tag[:5]
                if prefix == "qs:f:" or prefix == "qs:i:":
                    candidate_q = float(tag[5:])
                    if math.isfinite(candidate_q):
                        qs_val = candidate_q
                elif prefix == "mv:B:":
                    has_mv = True
                elif prefix == "pt:i:":
                    pt_val = int(tag[5:])
                elif prefix == "MM:Z:":
                    mm_upper = tag[5:]
                elif prefix == "Mm:Z:":
                    mm_lower = tag[5:]
                elif tag.startswith("ML:B:C"):
                    rest = tag[7:] if len(tag) > 7 and tag[6] == "," else ""
                    ml_upper = [int(item) for item in rest.split(",") if item] if rest else []
                elif tag.startswith("Ml:B:C"):
                    rest = tag[7:] if len(tag) > 7 and tag[6] == "," else ""
                    ml_lower = [int(item) for item in rest.split(",") if item] if rest else []

            read_q: float | None = qs_val
            if read_q is None and qual != "*" and len(qual) > 0:
                errors = sum(10.0 ** (-(ord(ch) - 33) / 10.0) for ch in qual) / len(qual)
                read_q = _qscore_from_error_probability(max(errors, 1e-12))
            if read_q is not None:
                qualities.append(read_q)
                read_err = 10.0 ** (-read_q / 10.0)
                unweighted_error_sum += read_err
                q_read_count += 1
                if length > 0:
                    weighted_error_sum += length * read_err
                    weighted_base_count += length
                if read_q >= 10:
                    reads_q10 += 1
                if read_q >= 20:
                    reads_q20 += 1

            if (flag & 0x4) or rname == "*":
                unmapped += 1
            else:
                mapped += 1
                contigs[rname] += 1
            if has_mv:
                move_tagged += 1
            if pt_val is not None:
                poly_a_tagged += 1
                if pt_val >= 0:
                    poly_a_estimated[pt_val] += 1

            mm_tag = mm_upper if mm_upper is not None else mm_lower
            if mm_tag and seq != "*":
                forward_seq = seq.translate(_COMPLEMENT)[::-1] if (flag & 0x10) else seq
                ml_values = ml_upper if ml_upper is not None else ml_lower
                mods, header_modes = _parse_mm_ml(forward_seq, mm_tag, ml_values)
                _tally_modifications(mods, forward_seq, header_modes, modifications, motif_calls, rna=rna)
    except BaseException:
        proc.kill()
        proc.wait()
        raise

    stderr_text = proc.stderr.read() if proc.stderr is not None else ""
    return_code = proc.wait()
    if return_code != 0:
        raise RuntimeError(f"samtools view failed ({return_code}): {stderr_text.strip()}")

    return _assemble_report(
        bam_path=bam_path,
        bam_sha256=bam_sha256,
        artifact_kind=artifact_kind,
        rna=rna,
        programs=programs,
        read_groups=read_groups,
        references=references,
        length_counts=length_counts,
        read_count=read_count,
        total_bases=total_bases,
        longest_read_bp=longest_read_bp,
        qualities=qualities,
        weighted_error_sum=weighted_error_sum,
        weighted_base_count=weighted_base_count,
        unweighted_error_sum=unweighted_error_sum,
        q_read_count=q_read_count,
        reads_q10=reads_q10,
        reads_q20=reads_q20,
        mapped=mapped,
        unmapped=unmapped,
        secondary=secondary,
        supplementary=supplementary,
        contigs=contigs,
        move_tagged=move_tagged,
        poly_a_estimated=poly_a_estimated,
        poly_a_tagged=poly_a_tagged,
        modifications=modifications,
        motif_calls=motif_calls,
    )


def build_report_from_bam(
    bam_path: Path,
    *,
    bam_sha256: str | None = None,
    artifact_kind: str = "alignment_bam",
    molecule_type: str | None = None,
    samtools_cmd: Sequence[str] = ("samtools",),
    backend: str = "auto",
    compute_sha256_if_missing: bool = True,
) -> dict[str, Any]:
    if not bam_path.is_file():
        raise FileNotFoundError(f"BAM file not found: {bam_path}")
    normalized_sha: str | None
    if bam_sha256:
        normalized_sha = bam_sha256.strip().lower()
        if not _SHA256_RE.fullmatch(normalized_sha):
            raise ValueError("bam_sha256 must be 64 lowercase hexadecimal characters")
    elif compute_sha256_if_missing:
        normalized_sha = _sha256_file(bam_path)
    else:
        normalized_sha = None
    normalized_molecule = (molecule_type or "").strip().lower() or None

    use_pysam = False
    if backend == "pysam":
        use_pysam = True
    elif backend == "auto":
        try:
            import pysam  # noqa: F401
            use_pysam = True
        except ImportError:
            use_pysam = False

    if use_pysam:
        return _build_with_pysam(
            bam_path,
            bam_sha256=normalized_sha,
            artifact_kind=artifact_kind,
            molecule_type=normalized_molecule,
        )
    return _build_with_samtools(
        bam_path,
        bam_sha256=normalized_sha,
        artifact_kind=artifact_kind,
        molecule_type=normalized_molecule,
        samtools_cmd=samtools_cmd,
    )


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build immutable bms.ngs.read-report.v1 JSON over a full BAM")
    parser.add_argument("--bam", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--bam-sha256", required=False, default=None)
    parser.add_argument("--artifact-kind", required=False, default="alignment_bam")
    parser.add_argument("--molecule-type", required=False, default="")
    parser.add_argument("--samtools-cmd", required=False, nargs="+", default=["samtools"])
    parser.add_argument("--backend", required=False, choices=["auto", "pysam", "samtools"], default="auto")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    report = build_report_from_bam(
        args.bam,
        bam_sha256=args.bam_sha256,
        artifact_kind=args.artifact_kind,
        molecule_type=args.molecule_type or None,
        samtools_cmd=args.samtools_cmd,
        backend=args.backend,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(report, indent=2, sort_keys=True) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=args.output.parent,
            prefix=f".{args.output.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, args.output)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
