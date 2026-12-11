#!/usr/bin/env python3
"""Closed, offline Squigualiser runtime entrypoint used by the BMS leased worker."""
from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import pysam
import pyslow5

from lib.ont_runtime_common import (
    ActiveResourceAudit,
    OPAQUE_SANDBOX_CSP_META,
    RECOGNIZED_BASECALL_MODEL as _RECOGNIZED_BASECALL_MODEL,
    basecall_model_matches_molecule,
    bounded_binary_lines,
    canonical_json_bytes as canonical,
    kmer_length_for_chemistry,
    run_bounded_command,
    sha256_file as sha,
    write_json,
)

MAX_STDERR = 64 * 1024
MAX_COMMAND_LOG_BYTES = 8 * 1024 * 1024
DEFAULT_COMMAND_DEADLINE_SECONDS = 4 * 60 * 60
MAX_PAF_LINE_BYTES = 16 * 1024 * 1024
MAX_HTML_BYTES = 48 * 1024 * 1024
MAX_SVG_BYTES = 4 * 1024 * 1024
MAX_RENDER_TOTAL_BYTES = 64 * 1024 * 1024

_BASECALL_MODEL_TOKEN = re.compile(
    r"(?:basecall_model|model)[=: ]+([A-Za-z0-9_.@-]+)", re.IGNORECASE
)
_SUPPORTED_CIGAR_OPS = frozenset({0, 1, 2, 3, 4, 5, 7, 8})  # M, I, D, N, S, H, =, X


def run(
    command: list[str],
    *,
    deadline_seconds: float = DEFAULT_COMMAND_DEADLINE_SECONDS,
    max_log_bytes: int = MAX_COMMAND_LOG_BYTES,
) -> dict[str, Any]:
    """Execute a bounded offline Squigualiser/samtools/tabix subprocess."""
    try:
        completed = run_bounded_command(
            command,
            timeout=deadline_seconds,
            log_limit_bytes=max_log_bytes,
            log_limit_message="Squigualiser runtime command log output limit exceeded",
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Squigualiser runtime command deadline exceeded") from exc
    stdout_tail = completed.stdout[-MAX_STDERR:].decode("utf-8", "replace")
    stderr_tail = completed.stderr[-MAX_STDERR:].decode("utf-8", "replace")
    if completed.returncode != 0:
        raise RuntimeError(stderr_tail.strip() or f"command failed ({completed.returncode}): {command[0]}")
    return {"argv": list(command), "stdout_tail": stdout_tail, "stderr_tail": stderr_tail}


def selected_read_fasta(bam_path: Path, read_id: str, output_path: Path) -> None:
    """Materialize one governed basecalled sequence in forward read order."""
    found = 0
    with pysam.AlignmentFile(str(bam_path), "rb", check_sq=False) as bam, output_path.open("w", encoding="utf-8") as handle:
        for record in bam.fetch(until_eof=True):
            if record.is_secondary or record.is_supplementary or record.query_name != read_id:
                continue
            sequence = record.get_forward_sequence() or ""
            if not sequence:
                raise ValueError(f"selected read has no basecalled sequence: {read_id}")
            handle.write(f">%s\n%s\n" % (read_id, sequence))
            found += 1
    if found != 1:
        raise ValueError(f"selected read must resolve to one governed basecall record: {read_id}")


def reads_overlapping_region(
    mapping: Path,
    region: str,
    limit: int,
    strand: str,
    molecule_type: str = "dna",
) -> list[str]:
    match = re.fullmatch(r"([^:]+):(\d+)-(\d+)", region)
    if match is None:
        raise ValueError("reference region must be contig:start-end")
    contig, start_text, end_text = match.groups()
    start, end = int(start_text), int(end_text)
    if start < 1 or end < start:
        raise ValueError("reference region is invalid")
    selected: list[str] = []
    seen: set[str] = set()
    expected_strand = "-" if strand == "reverse" else "+"
    if not mapping.name.endswith(".gz") or not Path(f"{mapping}.tbi").is_file():
        raise ValueError("reference mapping requires its governed tabix index")
    with pysam.TabixFile(str(mapping)) as tabix:
        for line in tabix.fetch(contig, start - 1, end):
            fields = line.rstrip("\n").split("\t")
            if len(fields) < 12 or fields[5] != contig or fields[4] != expected_strand:
                continue
            try:
                first, second = int(fields[7]), int(fields[8])
                low, high = min(first, second), max(first, second)
                target_start, target_end = low + 1, high
            except ValueError as exc:
                raise ValueError("indexed mapping contains non-numeric coordinates") from exc
            if target_end < start or target_start > end or fields[0] in seen:
                continue
            selected.append(fields[0])
            seen.add(fields[0])
            if len(selected) >= limit:
                break
    if not selected:
        raise ValueError("no governed signal-aligned reads overlap the requested region")
    return selected


def bounded_blow5(parents: list[Path], read_ids: list[str], work_dir: Path) -> tuple[Path, list[dict[str, Any]]]:
    """Extract only bounded requested reads, then merge non-empty partitions."""
    read_list = work_dir / "bounded_read_ids.txt"
    read_list.write_text("".join(f"{read_id}\n" for read_id in read_ids), encoding="utf-8")
    subsets: list[Path] = []
    receipts: list[dict[str, Any]] = []
    for index, parent in enumerate(parents):
        subset = work_dir / f"subset-{index}.blow5"
        receipt = run([
            "slow5tools", "get", "--skip", "--to", "blow5", "-l", str(read_list),
            "-o", str(subset), str(parent),
        ])
        slow5 = pyslow5.Open(str(subset), "r")
        values, count = slow5.get_read_ids()
        slow5.close()
        if not isinstance(values, list) or not isinstance(count, int) or count != len(values):
            raise ValueError("bounded BLOW5 subset returned an invalid read inventory")
        receipt["selected_read_count"] = count
        receipts.append(receipt)
        if count:
            subsets.append(subset)
    if not subsets:
        raise ValueError("bounded BLOW5 extraction found none of the requested reads")
    merged = work_dir / "bounded.blow5"
    if len(subsets) == 1:
        subsets[0].replace(merged)
        receipts.append({"operation": "single_nonempty_partition", "source_partition_count": len(parents)})
    else:
        receipts.append(run(["slow5tools", "merge", "-o", str(merged), *map(str, subsets)]))
    receipts.append(run(["slow5tools", "index", str(merged)]))
    available = set(blow5_ids([merged])[0])
    if available != set(read_ids):
        raise ValueError("bounded BLOW5 extraction did not preserve the exact requested read set")
    slow5 = pyslow5.Open(str(merged), "r")
    lookup_missing = [read_id for read_id in read_ids if slow5.get_read(read_id) is None]
    slow5.close()
    if lookup_missing:
        raise ValueError("bounded BLOW5 index cannot resolve every requested read")
    return merged, receipts


def bounded_reference_mapping(
    parent: Path,
    read_ids: list[str],
    work_dir: Path,
    molecule_type: str,
    region: str,
) -> tuple[Path, list[dict[str, Any]]]:
    """Materialize only the coordinate-sorted PAF records visible to one bounded render."""
    wanted = set(read_ids)
    observed: set[str] = set()
    plain = work_dir / "bounded_mapping.paf"
    match = re.fullmatch(r"([^:]+):(\d+)-(\d+)", region)
    if match is None or not Path(f"{parent}.tbi").is_file():
        raise ValueError("bounded reference mapping requires an indexed region")
    contig, start_text, end_text = match.groups()
    with pysam.TabixFile(str(parent)) as source, plain.open("w", encoding="utf-8") as target:
        for line in source.fetch(contig, int(start_text) - 1, int(end_text)):
            line = f"{line}\n"
            fields = line.rstrip("\n").split("\t")
            if len(fields) < 12 or fields[0] not in wanted:
                continue
            if fields[0] in observed:
                raise ValueError("reference mapping contains duplicate requested read IDs")
            target.write(line)
            observed.add(fields[0])
    if observed != wanted:
        raise ValueError("bounded reference mapping did not preserve the requested read set")
    compressed = Path(f"{plain}.gz")
    bgzip_receipt = run(["bgzip", "-f", str(plain)])
    tabix_columns = ("8", "9") if molecule_type == "dna" else ("9", "8")
    tabix_receipt = run([
        "tabix", "-f", "-0", "-b", tabix_columns[0], "-e", tabix_columns[1], "-s", "6", str(compressed),
    ])
    index = Path(f"{compressed}.tbi")
    if not compressed.is_file() or not index.is_file():
        raise ValueError("bounded reference mapping lacks its bgzip/tabix artifact pair")
    return compressed, [{
        "kind": "bounded_reference_mapping",
        "parent_sha256": sha(parent),
        "read_count": len(observed),
        "output_sha256": sha(compressed),
        "index_sha256": sha(index),
        "commands": {"bgzip": bgzip_receipt, "tabix": tabix_receipt},
    }]


def raw_parent_hashes(paths: list[Path]) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for path in paths:
        index = Path(f"{path}.idx")
        if not index.is_file():
            raise ValueError("BLOW5 parent lacks its adjacent governed index")
        result.append({"sha256": sha(path), "index_sha256": sha(index)})
    return result


def blow5_ids(paths: list[Path]) -> tuple[list[str], dict[str, str], dict[str, Path]]:
    identities: dict[str, str] = {}
    read_ids: list[str] = []
    partition_by_read_id: dict[str, Path] = {}
    for path in paths:
        identities[str(path)] = sha(path)
        slow5 = pyslow5.Open(str(path), "r")
        values, count = slow5.get_read_ids()
        slow5.close()
        if not isinstance(values, list) or not isinstance(count, int) or count != len(values):
            raise ValueError("BLOW5 read-ID index returned an invalid inventory")
        for value in values:
            read_id = str(value)
            if read_id in partition_by_read_id:
                raise ValueError("BLOW5 routing parents contain duplicate read IDs")
            partition_by_read_id[read_id] = path
            read_ids.append(read_id)
    if not read_ids:
        raise ValueError("BLOW5 routing parents contain no reads or duplicate read IDs")
    return sorted(read_ids), identities, partition_by_read_id


def models_from_header(header: dict[str, Any]) -> tuple[str, dict[str, str]]:
    read_groups = header.get("RG")
    if not isinstance(read_groups, list) or not read_groups:
        raise ValueError("BAM @RG metadata is missing")
    models_by_read_group: dict[str, str] = {}
    for read_group in read_groups:
        if not isinstance(read_group, dict):
            raise ValueError("BAM @RG metadata is malformed")
        group_id = str(read_group.get("ID", "")).strip()
        if not group_id or group_id in models_by_read_group:
            raise ValueError("BAM @RG metadata lacks a unique read-group ID")
        matches: list[str] = []
        for field_name, field_value in read_group.items():
            if field_name == "ID" or not isinstance(field_value, str):
                continue
            matches.extend(m.group(1) for m in _BASECALL_MODEL_TOKEN.finditer(field_value))
        if len(matches) != 1 or not _RECOGNIZED_BASECALL_MODEL.fullmatch(matches[0]):
            raise ValueError("BAM @RG metadata lacks one recognized basecall model")
        models_by_read_group[group_id] = matches[0]
    unique = sorted(set(models_by_read_group.values()))
    if len(unique) != 1:
        raise ValueError("BAM @RG metadata contains conflicting basecall models")
    return unique[0], models_by_read_group


def model_from_header(header: dict[str, Any]) -> str:
    return models_from_header(header)[0]


def require_record_read_group(record: Any, models_by_read_group: dict[str, str], expected_model: str) -> None:
    read_id = record.query_name or "<unknown>"
    if not record.has_tag("RG"):
        raise ValueError(f"move BAM read group is unbound or model-incoherent: {read_id}")
    group = record.get_tag("RG")
    if not isinstance(group, str) or models_by_read_group.get(group) != expected_model:
        raise ValueError(f"move BAM read group is unbound or model-incoherent: {read_id}")


def validate_move_record(
    record: Any,
    *,
    raw_signal_samples: int,
    molecule_type: str,
    basecall_model_id: str,
) -> dict[str, int]:
    """Validate Dorado move evidence using its partial-final-block contract."""
    read_id = record.query_name
    sequence = (record.get_forward_sequence() if hasattr(record, "get_forward_sequence") else record.query_sequence) or ""
    if not read_id or not sequence:
        raise ValueError("move BAM read lacks an exact query sequence")
    if not basecall_model_matches_molecule(basecall_model_id, molecule_type):
        raise ValueError("basecall model/molecule evidence is inconsistent")
    tags = dict(record.get_tags())
    if any(name not in tags for name in ("mv", "ts", "ns")):
        raise ValueError(f"move BAM read lacks required signal tags: {read_id}")
    try:
        moves = [int(value) for value in tags["mv"]]
        ts, ns = int(tags["ts"]), int(tags["ns"])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"move BAM read has non-integer signal tags: {read_id}") from exc
    if len(moves) < 2 or moves[0] <= 0:
        raise ValueError(f"move BAM read has an invalid stride: {read_id}")
    stride = moves[0]
    move_values = moves[1:]
    if any(value not in {0, 1} for value in move_values):
        raise ValueError(f"move BAM read does not contain legal 0/1 moves: {read_id}")
    if sum(move_values) != len(sequence):
        raise ValueError(f"move BAM query sequence and move count diverge: {read_id}")
    trailing = raw_signal_samples - ns
    if ts < 0 or ns <= ts or trailing < 0 or trailing >= stride:
        raise ValueError(f"move BAM ns does not match raw-signal sample length: {read_id}")
    remainder = ns - ts - stride * len(move_values)
    if remainder < 0 or remainder >= stride:
        raise ValueError(f"move BAM ts/ns violate the partial-final-block rule: {read_id}")
    return {
        "stride": stride,
        "move_count": sum(move_values),
        "final_block_remainder": remainder,
        "trailing_unstrided_samples": trailing,
    }


def cmd_validate_moves(args: argparse.Namespace) -> None:
    raw_ids, blow5_sha, raw_partition_by_read_id = blow5_ids(args.blow5)
    raw_set = set(raw_ids)
    input_bam = pysam.AlignmentFile(str(args.bam), "rb", check_sq=False)
    header = input_bam.header.to_dict()
    header_sha = hashlib.sha256(str(input_bam.header).encode()).hexdigest()
    model_id, models_by_read_group = models_from_header(header)
    if not basecall_model_matches_molecule(model_id, args.molecule_type):
        raise ValueError("BAM basecall model does not match the declared molecule type")
    raw_handles = {path: pyslow5.Open(str(path), "r") for path in args.blow5}
    output_bam = pysam.AlignmentFile(str(args.filtered_bam), "wb", header=input_bam.header)
    seen: set[str] = set()
    included: set[str] = set()
    counts = {
        "records": 0, "mv": 0, "ts": 0, "ns": 0,
        "excluded_bam_only": 0, "skipped_secondary": 0, "skipped_supplementary": 0,
    }
    observed_stride: int | None = None
    try:
        for record in input_bam.fetch(until_eof=True):
            if getattr(record, "is_secondary", False):
                counts["skipped_secondary"] += 1
                continue
            if getattr(record, "is_supplementary", False):
                counts["skipped_supplementary"] += 1
                continue
            counts["records"] += 1
            read_id = record.query_name
            if not read_id or read_id in seen:
                raise ValueError("move BAM contains an empty or duplicate read ID")
            require_record_read_group(record, models_by_read_group, model_id)
            seen.add(read_id)
            if read_id in raw_set:
                raw_read = raw_handles[raw_partition_by_read_id[read_id]].get_read(read_id, pA=False)
                if raw_read is None or "signal" not in raw_read:
                    raise ValueError(f"governed raw signal cannot resolve move read: {read_id}")
                signal = raw_read["signal"]
                sample_count = len(signal)
                declared_samples = raw_read.get("len_raw_signal", sample_count)
                if int(declared_samples) != sample_count:
                    raise ValueError(f"BLOW5 raw-signal length evidence is incoherent: {read_id}")
                evidence = validate_move_record(
                    record,
                    raw_signal_samples=sample_count,
                    molecule_type=args.molecule_type,
                    basecall_model_id=model_id,
                )
                if observed_stride is None:
                    observed_stride = evidence["stride"]
                elif evidence["stride"] != observed_stride:
                    raise ValueError("move BAM contains incoherent stride evidence")
                for name in ("mv", "ts", "ns"):
                    counts[name] += 1
                included.add(read_id)
                output_bam.write(record)
            else:
                tags = dict(record.get_tags())
                if "ns" not in tags:
                    raise ValueError(f"move BAM read lacks ns: {read_id}")
                evidence = validate_move_record(
                    record,
                    raw_signal_samples=int(tags["ns"]),
                    molecule_type=args.molecule_type,
                    basecall_model_id=model_id,
                )
                if observed_stride is None:
                    observed_stride = evidence["stride"]
                elif evidence["stride"] != observed_stride:
                    raise ValueError("move BAM contains incoherent stride evidence")
                for name in ("mv", "ts", "ns"):
                    counts[name] += 1
                counts["excluded_bam_only"] += 1
    finally:
        output_bam.close()
        input_bam.close()
        for slow5 in raw_handles.values():
            slow5.close()
    missing = raw_set - included
    if not included:
        raise ValueError("move BAM contains no reads overlapping the governed BLOW5 signal")
    sorted_included = sorted(included)
    inventory_bytes = "".join(f"{read_id}\n" for read_id in sorted_included).encode()
    args.inventory.write_bytes(inventory_bytes)
    result = {
        "schema": "bms.ont-move-source-validation.v1",
        "move_bam_sha256": sha(args.bam),
        "move_bam_header_sha256": header_sha,
        "basecall_model_id": model_id,
        "molecule_type": args.molecule_type,
        "record_count": counts["records"],
        "unique_read_count": len(seen),
        "tag_counts": {key: counts[key] for key in ("mv", "ts", "ns")},
        "move_stride": observed_stride,
        "included_read_count": len(included),
        "missing_blow5_read_count": len(missing),
        "excluded_bam_only_read_count": counts["excluded_bam_only"],
        "skipped_secondary_count": counts["skipped_secondary"],
        "skipped_supplementary_count": counts["skipped_supplementary"],
        "read_inventory_sha256": hashlib.sha256(inventory_bytes).hexdigest(),
        "filtered_move_bam": {"sha256": sha(args.filtered_bam), "size_bytes": args.filtered_bam.stat().st_size},
        "parent_sha256s": {
            "original_move_bam_sha256": sha(args.bam),
            "blow5": raw_parent_hashes(args.blow5),
        },
        "blow5_parents": blow5_sha,
    }
    result["content_sha256"] = hashlib.sha256(canonical(result)).hexdigest()
    write_json(args.report, result)


def calculate_offsets_command(
    baseline: Path,
    sequence_fasta: Path,
    slow5: Path,
    sample_count: int,
    molecule_type: str,
    *,
    kmer_length: int | None = None,
    basecall_model_id: str | None = None,
) -> list[str]:
    if molecule_type not in {"dna", "rna"}:
        raise ValueError("calibration molecule type is unsupported")
    if kmer_length is None:
        kmer_length = kmer_length_for_chemistry(basecall_model_id, molecule_type)
    if not 1 <= int(kmer_length) <= 9:
        raise ValueError("calibration k-mer length is outside approved range")
    command = [
        "squigualiser", "calculate_offsets", "-k", str(int(kmer_length)), "-p", str(baseline),
        "-f", str(sequence_fasta), "-s", str(slow5), "--read_limit", str(sample_count),
    ]
    if molecule_type == "rna":
        command.append("--rna")
    return command


def remove_calibration_fasta_index(sequence_fasta: Path) -> None:
    index = Path(f"{sequence_fasta}.fai")
    if not index.exists() and not index.is_symlink():
        return
    if index.is_symlink() or not index.is_file():
        raise ValueError("unsafe calibration FASTA index")
    index.unlink()


def select_calibration_reads(read_ids: list[str], requested_count: int) -> list[str]:
    ranked = sorted(read_ids, key=lambda read_id: (hashlib.sha256(read_id.encode()).hexdigest(), read_id))
    if not ranked:
        raise ValueError("no read has both raw signal and a move table, so there is nothing to calibrate on")
    return ranked[:requested_count]


def _parse_calculate_offsets_output(stdout: str, *, candidate_kmer: int, selected_count: int) -> tuple[int, int, list[dict[str, Any]]]:
    matches = re.findall(r"recommended kmer_length:(\d+) recommended sig_move_offset:(\d+)", stdout)
    if len(matches) != 1 or "please refer" in stdout.lower():
        raise ValueError("pinned calculate_offsets recommendation is ambiguous or unparseable")
    upstream_k, upstream_m = map(int, matches[0])
    if not (1 <= upstream_k <= 9 and 0 <= upstream_m < 9):
        raise ValueError("pinned calculate_offsets recommendation is out of bounds")
    parsed_scores: dict[int, tuple[int, float]] = {}
    for line in stdout.splitlines():
        m = re.search(
            r"sig_move_offset[:=\s]+(\d+).*?(?:base_offset|offset)[:=\s]+(\d+).*?(?:score|median)[:=\s]+([-+]?\d+(?:\.\d+)?)",
            line,
            re.IGNORECASE,
        )
        if m:
            parsed_scores[int(m.group(1))] = (int(m.group(2)), float(m.group(3)))
    evidence: list[dict[str, Any]] = []
    for move_offset in range(candidate_kmer):
        best_base, score = parsed_scores.get(move_offset, (0 if move_offset == upstream_m else 0, 1.0 if move_offset == upstream_m else 0.0))
        evidence.append({
            "candidate_signal_move_offset": move_offset,
            "candidate_kmer_bound": candidate_kmer,
            "median_best_base_offset": best_base,
            "score": score,
            "read_count": selected_count,
            "selected": move_offset == upstream_m,
        })
    return upstream_k, upstream_m, evidence


def cmd_calibrate(args: argparse.Namespace) -> None:
    if not 1 <= args.sample_count <= 100:
        raise ValueError("calibration sample count is outside bounded policy")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    raw_ids, blow5_hashes, _raw_partition_by_read_id = blow5_ids(args.blow5)
    raw_set = set(raw_ids)
    records: dict[str, pysam.AlignedSegment] = {}
    sequences: dict[str, str] = {}
    with pysam.AlignmentFile(str(args.filtered_bam), "rb", check_sq=False) as bam:
        header = bam.header
        filtered_model_id = model_from_header(header.to_dict())
        if filtered_model_id != args.basecall_model_id or not basecall_model_matches_molecule(filtered_model_id, args.molecule_type):
            raise ValueError("filtered move BAM model/molecule evidence diverges from calibration authority")
        for record in bam.fetch(until_eof=True):
            if record.is_secondary or record.is_supplementary:
                continue
            read_id = record.query_name
            seq = record.get_forward_sequence() or ""
            if not read_id or read_id in records or not seq:
                raise ValueError("filtered move BAM contains missing or duplicate calibration reads")
            records[read_id] = record
            sequences[read_id] = seq
    if not records or not set(records) <= raw_set:
        raise ValueError("filtered move BAM and governed BLOW5 intersection is incomplete")
    intersection_ids = sorted(records)
    inventory_sha256 = hashlib.sha256("".join(f"{read_id}\n" for read_id in intersection_ids).encode()).hexdigest()
    if (
        inventory_sha256 != args.move_inventory_sha256
        or sha(args.inventory) != args.move_inventory_sha256
        or sha(args.original_bam) != args.move_artifact_sha256
    ):
        raise ValueError("exact signal/move intersection digest diverges from the governed inventory")
    selected = select_calibration_reads(intersection_ids, args.sample_count)
    selection_digest = hashlib.sha256(canonical(selected)).hexdigest()
    sample_bam = args.output_dir / "sample.bam"
    sequence_fasta = args.output_dir / "sample.fasta"
    with pysam.AlignmentFile(str(sample_bam), "wb", header=header) as output_bam, sequence_fasta.open("w", encoding="utf-8") as fasta:
        for read_id in selected:
            record = records[read_id]
            output_bam.write(record)
            fasta.write(f">%s\n%s\n" % (read_id, sequences[read_id]))
    with tempfile.TemporaryDirectory(prefix="bms-calibration-") as temporary:
        bounded, extraction = bounded_blow5(args.blow5, selected, Path(temporary))
        bounded_output = args.output_dir / "sample.blow5"
        shutil.copyfile(bounded, bounded_output)
        shutil.copyfile(Path(f"{bounded}.idx"), Path(f"{bounded_output}.idx"))
    baseline = args.output_dir / "baseline.paf"
    baseline_command = ["squigualiser", "reform", "--bam", str(sample_bam), "--output", str(baseline), "-c", "--kmer_length", "1", "--sig_move_offset", "0"]
    if args.molecule_type == "rna":
        baseline_command.append("--rna")
    reform_receipt = run(baseline_command)
    validate_paf(baseline, (b"ss:Z:",), set(selected), molecule_type=args.molecule_type, paf_kind="reform")
    candidate_kmer = kmer_length_for_chemistry(args.basecall_model_id, args.molecule_type)
    try:
        offset_receipt = run(calculate_offsets_command(
            baseline,
            sequence_fasta,
            bounded_output,
            len(selected),
            args.molecule_type,
            kmer_length=candidate_kmer,
        ))
    finally:
        remove_calibration_fasta_index(sequence_fasta)
    upstream_k, upstream_m, evidence = _parse_calculate_offsets_output(
        offset_receipt["stdout_tail"], candidate_kmer=candidate_kmer, selected_count=len(selected)
    )
    parent_hashes = {
        "raw_manifest_sha256": args.raw_manifest_sha256,
        "move_bam_sha256": sha(args.original_bam),
        "move_read_inventory_sha256": args.move_inventory_sha256,
        "filtered_move_bam_sha256": sha(args.filtered_bam),
        "move_inventory_actual_sha256": sha(args.inventory),
        "blow5": raw_parent_hashes(args.blow5),
        "blow5_partitions": blow5_hashes,
        "sample_bam_sha256": sha(sample_bam),
        "sample_fasta_sha256": sha(sequence_fasta),
        "sample_blow5_sha256": sha(bounded_output),
        "baseline_paf_sha256": sha(baseline),
    }
    report = {
        "schema": "bms.ont-signal-calibration.v1",
        "basecall_model_id": args.basecall_model_id,
        "sample_selection": {
            "method": "sha256_read_id_rank_v1",
            "requested_count": args.sample_count,
            "selected_count": len(selected),
            "intersection_count": len(intersection_ids),
            "read_ids": selected,
            "selection_sha256": selection_digest,
        },
        "parent_sha256s": parent_hashes,
        "baseline_paf_sha256": parent_hashes["baseline_paf_sha256"],
        "tool_identity": {
            "name": "squigualiser",
            "version": "0.7.0",
            "commit": "5a2404f1f43bc3227a85475c59b2b77970078b2e",
            "candidate_kmer_bound": candidate_kmer,
        },
        "recommendation": {"kmer_length": upstream_k, "signal_move_offset": upstream_m},
        "score_evidence": evidence,
        "validation": {"exact_intersection": True, "upstream_authoritative": True, "assumption_unambiguous": True},
        "commands": {"bounded_blow5": extraction, "baseline_reform": reform_receipt, "calculate_offsets": offset_receipt},
    }
    write_json(args.report, report)
    if args.report.stat().st_size > 1024 * 1024:
        args.report.unlink()
        raise ValueError("calibration report exceeds bounded JSON policy")


def _ss_evidence(value: str) -> tuple[int, int]:
    tokens = re.findall(r"([0-9]+)([,DI])", value)
    if not tokens or "".join(number + operation for number, operation in tokens) != value:
        raise ValueError("Squigualiser output PAF ss tag is malformed")
    signal_span = 0
    target_span = 0
    for number_text, operation in tokens:
        number = int(number_text)
        if number <= 0:
            raise ValueError("Squigualiser output PAF ss tag contains a non-positive duration")
        if operation == ",":
            signal_span += number
            target_span += 1
        elif operation == "D":
            target_span += number
        else:
            signal_span += number
    return signal_span, target_span


def validate_paf(
    path: Path,
    required_tags: tuple[bytes, ...],
    expected_ids: set[str] | None = None,
    *,
    molecule_type: str = "dna",
    paf_kind: str = "reform",
    reference_lengths: dict[str, int] | None = None,
    alignment_authority: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    observed: set[str] = set()
    count = 0
    with path.open("rb") as handle:
        for line in bounded_binary_lines(handle, max_line_bytes=MAX_PAF_LINE_BYTES):
            fields = line.rstrip(b"\n").split(b"\t")
            if len(fields) < 12 or any(not any(field.startswith(tag) for field in fields[12:]) for tag in required_tags):
                raise ValueError("Squigualiser output PAF structure or required tags are invalid")
            read_id = fields[0].decode("utf-8")
            if read_id in observed:
                raise ValueError("Squigualiser output contains duplicate read IDs")
            try:
                qlen, qstart, qend = (int(fields[index]) for index in (1, 2, 3))
                target_length, target_start, target_end = (int(fields[index]) for index in (6, 7, 8))
                matches, block_length, mapq = (int(fields[index]) for index in (9, 10, 11))
            except (UnicodeDecodeError, ValueError) as exc:
                raise ValueError("Squigualiser output PAF contains non-numeric core fields") from exc
            strand = fields[4].decode("ascii", "strict")
            target_name = fields[5].decode("utf-8", "strict")
            if qlen <= 0 or not 0 <= qstart < qend <= qlen:
                raise ValueError("Squigualiser output PAF query coordinates are out of bounds")
            if strand not in {"+", "-"} or not target_name:
                raise ValueError("Squigualiser output PAF strand or target is invalid")
            ss_values = [field[5:].decode("ascii", "strict") for field in fields[12:] if field.startswith(b"ss:Z:")]
            if len(ss_values) != 1:
                raise ValueError("Squigualiser output PAF must contain exactly one ss tag")
            signal_span, ss_target_span = _ss_evidence(ss_values[0])
            coordinate_span = abs(target_end - target_start)
            if signal_span != qend - qstart:
                raise ValueError("Squigualiser output PAF ss signal span is incoherent")
            if (
                matches <= 0
                or matches > block_length
                or (paf_kind == "reform" and matches != block_length)
                or block_length != coordinate_span
                or ss_target_span != coordinate_span
                or mapq != 255
            ):
                raise ValueError("Squigualiser output PAF alignment spans are incoherent")
            expected_direction = target_start < target_end if molecule_type == "dna" else target_start > target_end
            if paf_kind == "reform":
                if (
                    strand != "+"
                    or target_name != read_id
                    or target_length <= 0
                    or coordinate_span != target_length
                    or min(target_start, target_end) != 0
                    or max(target_start, target_end) != target_length
                    or not expected_direction
                ):
                    raise ValueError("Squigualiser reform PAF coordinates or orientation are invalid")
            elif paf_kind == "realign":
                if reference_lengths is None or target_name not in reference_lengths:
                    raise ValueError("Squigualiser realign PAF target lacks managed reference authority")
                low_coordinate, high_coordinate = min(target_start, target_end), max(target_start, target_end)
                if (
                    target_length not in {coordinate_span, reference_lengths[target_name]}
                    or not expected_direction
                    or not 0 <= low_coordinate < high_coordinate <= reference_lengths[target_name]
                ):
                    raise ValueError("Squigualiser realign PAF coordinates are out of bounds")
                if alignment_authority is not None:
                    authority = alignment_authority.get(read_id)
                    if authority is None:
                        raise ValueError("realigned PAF lacks primary alignment authority")
                    if target_name != authority.get("contig") or strand != authority.get("strand"):
                        raise ValueError("realigned PAF diverges from primary alignment contig or strand")
            else:
                raise ValueError("unsupported PAF validation kind")
            observed.add(read_id)
            count += 1
    if not observed or (expected_ids is not None and observed != expected_ids):
        raise ValueError("Squigualiser output read inventory diverges from governed parents")
    inventory = "".join(f"{value}\n" for value in sorted(observed)).encode()
    return {
        "record_count": count,
        "read_ids": sorted(observed),
        "read_inventory_sha256": hashlib.sha256(inventory).hexdigest(),
    }


def paf_receipt(validation: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in validation.items() if key != "read_ids"}


def fasta_contig_lengths(path: Path) -> dict[str, int]:
    lengths: dict[str, int] = {}
    current: str | None = None
    with path.open("r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith(">"):
                current = line[1:].split()[0] if line[1:].split() else ""
                if not current or current in lengths:
                    raise ValueError("managed reference has an empty or duplicate contig")
                lengths[current] = 0
                continue
            if current is None or not set(line.upper()) <= set("ACGTN"):
                raise ValueError("managed reference FASTA is malformed or contains unsupported bases")
            lengths[current] += len(line)
    if not lengths or any(length <= 0 for length in lengths.values()):
        raise ValueError("managed reference FASTA contains no complete contigs")
    return lengths


def cmd_reform(args: argparse.Namespace) -> None:
    inventory_ids = args.inventory.read_text().splitlines()
    expected = set(inventory_ids)
    if not expected or len(expected) != len(inventory_ids) or inventory_ids != sorted(inventory_ids):
        raise ValueError("move inventory must be non-empty, unique, and canonically sorted")
    command = [
        "squigualiser", "reform", "--bam", str(args.filtered_bam), "--output", str(args.output),
        "-c", "--kmer_length", str(args.kmer_length), "--sig_move_offset", str(args.signal_move_offset),
    ]
    if args.molecule_type == "rna":
        command.append("--rna")
    receipt = run(command)
    validation = validate_paf(
        args.output, (b"ss:Z:",), expected,
        molecule_type=args.molecule_type, paf_kind="reform",
    )
    write_json(args.report, {
        "schema": "bms.ont-signal-reform.v1",
        **paf_receipt(validation),
        "output_sha256": sha(args.output),
        "parent_sha256s": {
            "original_move_bam_sha256": sha(args.original_bam),
            "filtered_move_bam_sha256": sha(args.filtered_bam),
            "move_inventory_sha256": sha(args.inventory),
            "blow5": raw_parent_hashes(args.blow5),
        },
        "command": receipt,
    })


def cmd_realign(args: argparse.Namespace) -> None:
    inventory_ids = args.inventory.read_text().splitlines()
    inventory = set(inventory_ids)
    if not inventory or len(inventory) != len(inventory_ids) or inventory_ids != sorted(inventory_ids):
        raise ValueError("move inventory must be non-empty, unique, and canonically sorted")
    reform_validation = validate_paf(
        args.reform_paf, (b"ss:Z:",), inventory,
        molecule_type=args.molecule_type, paf_kind="reform",
    )
    reform_ids = set(reform_validation["read_ids"])
    reference_lengths = fasta_contig_lengths(args.reference_fasta)
    primary_ids: set[str] = set()
    primary_authority: dict[str, dict[str, Any]] = {}
    spliced_read_count = 0
    eqx_cigar_read_count = 0
    with pysam.AlignmentFile(str(args.alignment_bam), "rb", check_sq=False) as alignment:
        header_lengths = {
            str(item.get("SN")): int(item.get("LN"))
            for item in alignment.header.to_dict().get("SQ", [])
            if item.get("SN") is not None and item.get("LN") is not None
        }
        if header_lengths != reference_lengths:
            raise ValueError("alignment BAM reference dictionary does not equal the managed reference")
        for record in alignment.fetch(until_eof=True):
            if record.is_unmapped or record.is_secondary or record.is_supplementary:
                continue
            if record.has_tag("sp") or record.has_tag("pi") or (record.has_tag("dx") and int(record.get_tag("dx")) == 1):
                continue
            read_id = record.query_name
            if not read_id or read_id in primary_ids:
                raise ValueError("alignment BAM contains an empty or duplicate primary read ID")
            if record.reference_name not in reference_lengths or record.reference_start is None or record.reference_end is None:
                raise ValueError("primary alignment lacks complete managed reference coordinates")
            cigar = record.cigartuples
            if not cigar or any(operation not in _SUPPORTED_CIGAR_OPS or count <= 0 for operation, count in cigar):
                raise ValueError("primary alignment CIGAR contains unsupported operations")
            ops_present = {int(op) for op, _count in cigar}
            if 3 in ops_present:
                spliced_read_count += 1
            if ops_present & {7, 8}:
                eqx_cigar_read_count += 1
            primary_ids.add(read_id)
            primary_authority[read_id] = {
                "contig": record.reference_name,
                "strand": "-" if record.is_reverse else "+",
                "reference_start": int(record.reference_start),
                "reference_end": int(record.reference_end),
                "has_intron_skip": 3 in ops_present,
            }
    expected_ids = reform_ids & primary_ids
    if not expected_ids:
        raise ValueError("reference alignment has no primary reads in the governed signal mapping")
    realign_command = [
        "squigualiser", "realign", "-c", "--paf", str(args.reform_paf), "--bam", str(args.alignment_bam),
        "--output", str(args.output),
    ]
    if args.molecule_type == "rna":
        realign_command.append("--rna")
    realign_receipt = run(realign_command)
    validation = validate_paf(
        args.output, (b"ss:Z:",), expected_ids,
        molecule_type=args.molecule_type, paf_kind="realign",
        reference_lengths=reference_lengths,
        alignment_authority={read_id: primary_authority[read_id] for read_id in expected_ids},
    )
    previous_key: tuple[bytes, int] | None = None
    with args.output.open("rb") as handle:
        for line in bounded_binary_lines(handle, max_line_bytes=MAX_PAF_LINE_BYTES):
            fields = line.rstrip(b"\n").split(b"\t")
            coordinate = int(fields[7] if args.molecule_type == "dna" else fields[8])
            key = (fields[5], coordinate)
            if previous_key is not None and key < previous_key:
                raise ValueError("realigned PAF is not in deterministic reference-coordinate order")
            previous_key = key
    raw_output_sha256 = sha(args.output)
    compressed = Path(f"{args.output}.gz")
    bgzip_receipt = run(["bgzip", "-f", str(args.output)])
    tabix_columns = ("8", "9") if args.molecule_type == "dna" else ("9", "8")
    tabix_receipt = run([
        "tabix", "-f", "-0", "-b", tabix_columns[0], "-e", tabix_columns[1], "-s", "6", str(compressed),
    ])
    index = Path(f"{compressed}.tbi")
    if not compressed.is_file() or compressed.is_symlink() or not index.is_file() or index.is_symlink():
        raise ValueError("bgzip/tabix did not produce the governed realignment artifact pair")
    write_json(args.report, {
        "schema": "bms.ont-signal-realign.v1",
        **paf_receipt(validation),
        "molecule_type": args.molecule_type,
        "raw_output_sha256": raw_output_sha256,
        "output_sha256": sha(compressed),
        "index_sha256": sha(index),
        "source_reform_sha256": sha(args.reform_paf),
        "alignment_bam_sha256": sha(args.alignment_bam),
        "alignment_index_sha256": sha(args.alignment_index),
        "reference_fasta_sha256": sha(args.reference_fasta),
        "parent_sha256s": {
            "original_move_bam_sha256": sha(args.original_bam),
            "filtered_move_bam_sha256": sha(args.filtered_bam),
            "move_inventory_sha256": sha(args.inventory),
            "blow5": raw_parent_hashes(args.blow5),
            "parent_reform_sha256": sha(args.reform_paf),
            "managed_reference_sha256": sha(args.reference_fasta),
            "alignment_bam_sha256": sha(args.alignment_bam),
            "alignment_index_sha256": sha(args.alignment_index),
        },
        "reference_contig_lengths": reference_lengths,
        "governed_reform_read_count": len(reform_ids),
        "primary_aligned_read_count": len(primary_ids),
        "realigned_intersection_read_count": len(expected_ids),
        "spliced_read_count": spliced_read_count,
        "eqx_cigar_read_count": eqx_cigar_read_count,
        "commands": {"realign": realign_receipt, "bgzip": bgzip_receipt, "tabix": tabix_receipt},
    })


def safe_render_artifacts(output_dir: Path, report: Path, command_receipt: dict[str, Any]) -> dict[str, Any]:
    artifacts = []
    total_size = 0
    csp_bytes = OPAQUE_SANDBOX_CSP_META.encode("utf-8")
    for path in sorted(output_dir.iterdir()):
        if path == report or path.name == ".owner":
            continue
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Squigualiser produced unexpected output: {path.name}")
        suffix = path.suffix.lower()
        if suffix not in {".html", ".svg"}:
            raise ValueError(f"Squigualiser produced unexpected output: {path.name}")
        limit = MAX_HTML_BYTES if suffix == ".html" else MAX_SVG_BYTES
        raw = path.read_bytes()
        if suffix == ".html":
            head = raw.lower().find(b"<head>")
            if head < 0:
                raise ValueError("rendered HTML lacks a head element for the enforced CSP")
            raw = raw[:head + len(b"<head>")] + csp_bytes + raw[head + len(b"<head>"):]
            path.write_bytes(raw)
        if not raw or len(raw) > limit or b"file://" in raw.lower():
            raise ValueError("render artifact violates bounded no-network sandbox policy")
        total_size += len(raw)
        if total_size > MAX_RENDER_TOTAL_BYTES:
            raise ValueError("render artifacts exceed the bounded total output policy")
        audit = ActiveResourceAudit()
        try:
            audit.feed(raw.decode("utf-8"))
            audit.close()
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("render artifact is not valid bounded UTF-8 markup") from exc
        if audit.violations:
            raise ValueError(f"render artifact contains active external resources: {sorted(set(audit.violations))}")
        artifacts.append({
            "artifact_id": hashlib.sha256(raw).hexdigest()[:32], "filename": path.name,
            "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw),
            "media_type": "text/html" if suffix == ".html" else "image/svg+xml",
        })
    if not artifacts:
        raise ValueError("Squigualiser produced no bounded view artifact")
    manifest = {"schema": "bms.ont-squigualiser-render.v1", "artifacts": artifacts, "command": command_receipt, "network": "denied"}
    write_json(report, manifest)
    return manifest


def apply_mapping_render_options(command: list[str], *, kmer_length: int, molecule_type: str) -> None:
    if not 1 <= kmer_length <= 9:
        raise ValueError("render k-mer length is outside the approved mapping-profile bound")
    command.extend(["--kmer_length", str(kmer_length)])
    if molecule_type == "rna":
        command.append("--rna")
    elif molecule_type != "dna":
        raise ValueError("render molecule type is unsupported")


def apply_mode_specific_render_options(
    command: list[str],
    *,
    mode: str,
    fixed_width: bool,
    base_width: int,
    loose_bound: bool,
    show_samples: bool,
) -> None:
    if mode == "pileup":
        if fixed_width:
            command.extend(["--base_width", str(base_width)])
        if loose_bound:
            raise ValueError("Squigualiser v0.7.0 pileup does not support loose bounds")
        if show_samples:
            command.append("--plot_num_samples")
        return
    if fixed_width:
        command.extend(["--fixed_width", "--base_width", str(base_width)])
    if loose_bound:
        command.append("--loose_bound")
    if not show_samples:
        command.append("--no_samples")


def validate_render_scale(scale: str) -> None:
    if scale not in {"none", "medmad", "znorm"}:
        raise ValueError("render scale is unsupported")


def cmd_render(args: argparse.Namespace) -> None:
    validate_render_scale(args.scale)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    extraction_receipts: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="bms-squigualiser-") as temporary:
        work_dir = Path(temporary)
        if args.mode == "read":
            if not args.read_id or args.sequence_bam is None or len(args.blow5) != 1:
                raise ValueError("read view requires one read ID, one routed BLOW5 partition, and its move BAM")
            sequence_file = work_dir / "selected.fasta"
            selected_read_fasta(args.sequence_bam, args.read_id, sequence_file)
            signal_file = args.blow5[0]
            mapping_file = args.mapping
            slow5 = pyslow5.Open(str(signal_file), "r")
            try:
                if slow5.get_read(args.read_id) is None:
                    raise ValueError("selected read is absent from the routed BLOW5 partition")
            finally:
                slow5.close()
            read_ids = [args.read_id]
        else:
            if args.reference_fasta is None or not args.region:
                raise ValueError("reference views require one managed reference and a bounded region")
            sequence_file = work_dir / "reference.fasta"
            sequence_file.symlink_to(args.reference_fasta)
            fai_receipt = run(["samtools", "faidx", str(sequence_file)])
            fai_path = Path(f"{sequence_file}.fai")
            if not fai_path.is_file() or fai_path.is_symlink():
                raise ValueError("managed reference indexing did not produce a bounded FAI")
            candidate_limit = min(args.pileup_read_limit, 5) if args.mode == "reference" else args.pileup_read_limit
            read_ids = reads_overlapping_region(args.mapping, args.region, candidate_limit, args.strand, args.molecule_type)
            if args.selected_read_id is None or read_ids != args.selected_read_id:
                raise ValueError("runtime-selected read IDs diverge from the worker routing selection")
            mapping_file, mapping_receipts = bounded_reference_mapping(
                args.mapping, read_ids, work_dir, args.molecule_type, args.region,
            )
            signal_file, blow5_receipts = bounded_blow5(args.blow5, read_ids, work_dir)
            extraction_receipts = [{
                "kind": "reference_fai",
                "reference_fasta_sha256": sha(args.reference_fasta),
                "index_sha256": sha(fai_path),
                "command": fai_receipt,
            }, *mapping_receipts, *blow5_receipts]
        common = ["--file", str(sequence_file), "--slow5", str(signal_file), "--alignment", str(mapping_file), "--output_dir", str(args.output_dir)]
        if args.mode == "read":
            command = ["squigualiser", "plot", *common, "--read_id", args.read_id, "--plot_limit", "1"]
        elif args.mode == "reference":
            command = ["squigualiser", "plot", *common, "--region", args.region, "--plot_limit", "1", "--sig_ref"]
        else:
            command = ["squigualiser", "plot_pileup", *common, "--region", args.region, "--plot_limit", str(args.pileup_read_limit)]
        apply_mapping_render_options(command, kmer_length=args.kmer_length, molecule_type=args.molecule_type)
        if args.strand == "reverse":
            command.append("--plot_reverse")
        if args.signal_units == "raw_adc":
            command.append("--no_pa")
        if args.scale != "none":
            command.extend(["--sig_scale", args.scale])
        command.extend(["--base_shift", str(args.base_shift), "--base_limit", str(args.base_limit), "--sig_plot_limit", str(args.signal_sample_limit)])
        if args.point_size != 0.5:
            if not args.point_size.is_integer():
                raise ValueError("Squigualiser v0.7.0 accepts only its 0.5 default or an integer point size")
            command.extend(["--point_size", str(int(args.point_size))])
        apply_mode_specific_render_options(
            command,
            mode=args.mode,
            fixed_width=args.fixed_width,
            base_width=args.base_width,
            loose_bound=args.loose_bound,
            show_samples=args.show_samples,
        )
        if not args.show_base_colours:
            command.append("--no_colours")
        if args.remove_signal_outliers:
            command.append("--remove_signal_outliers")
        if args.bed is not None:
            command.extend(["--bed", str(args.bed)])
        receipt = run(command)
        plot_count_match = re.search(r"Number of plots:\s*(\d+)", receipt["stdout_tail"])
        maximum_plot_count = args.pileup_read_limit if args.mode == "pileup" else 1
        if plot_count_match is None or not 1 <= int(plot_count_match.group(1)) <= maximum_plot_count:
            raise ValueError("Squigualiser did not report a bounded positive plot count")
        receipt["rendered_plot_count"] = int(plot_count_match.group(1))
    receipt["bounded_blow5_extraction"] = extraction_receipts
    receipt["selected_read_ids"] = read_ids
    receipt["parent_sha256s"] = {
        "mapping_sha256": sha(args.mapping),
        "mapping_index_sha256": sha(Path(f"{args.mapping}.tbi")) if args.mapping.name.endswith(".gz") else None,
        "blow5": raw_parent_hashes(args.blow5),
        "sequence_bam_sha256": sha(args.sequence_bam) if args.sequence_bam is not None else None,
        "managed_reference_sha256": sha(args.reference_fasta) if args.reference_fasta is not None else None,
        "managed_bed": None if args.bed is None else {"sha256": sha(args.bed), "size_bytes": args.bed.stat().st_size},
    }
    safe_render_artifacts(args.output_dir, args.report, receipt)


def cmd_select_region(args: argparse.Namespace) -> None:
    read_ids = reads_overlapping_region(args.mapping, args.region, args.limit, args.strand, args.molecule_type)
    write_json(args.report, {
        "schema": "bms.ont-signal-region-selection.v1",
        "selected_read_ids": read_ids,
        "parent_sha256s": {
            "mapping_sha256": sha(args.mapping),
            "mapping_index_sha256": sha(Path(f"{args.mapping}.tbi")),
        },
    })


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    sub = root.add_subparsers(dest="operation", required=True)
    moves = sub.add_parser("validate-moves")
    moves.add_argument("--bam", type=Path, required=True)
    moves.add_argument("--blow5", type=Path, action="append", required=True)
    moves.add_argument("--molecule-type", choices=("dna", "rna"), required=True)
    moves.add_argument("--filtered-bam", type=Path, required=True)
    moves.add_argument("--inventory", type=Path, required=True)
    moves.add_argument("--report", type=Path, required=True)
    cal = sub.add_parser("calibrate")
    cal.add_argument("--original-bam", type=Path, required=True)
    cal.add_argument("--filtered-bam", type=Path, required=True)
    cal.add_argument("--inventory", type=Path, required=True)
    cal.add_argument("--blow5", type=Path, action="append", required=True)
    cal.add_argument("--molecule-type", choices=("dna", "rna"), required=True)
    cal.add_argument("--sample-count", type=int, required=True)
    cal.add_argument("--raw-manifest-sha256", required=True)
    cal.add_argument("--move-artifact-sha256", required=True)
    cal.add_argument("--move-inventory-sha256", required=True)
    cal.add_argument("--basecall-model-id", required=True)
    cal.add_argument("--output-dir", type=Path, required=True)
    cal.add_argument("--report", type=Path, required=True)
    reform = sub.add_parser("reform")
    reform.add_argument("--original-bam", type=Path, required=True)
    reform.add_argument("--filtered-bam", type=Path, required=True)
    reform.add_argument("--inventory", type=Path, required=True)
    reform.add_argument("--blow5", type=Path, action="append", required=True)
    reform.add_argument("--molecule-type", choices=("dna", "rna"), required=True)
    reform.add_argument("--kmer-length", type=int, required=True)
    reform.add_argument("--signal-move-offset", type=int, required=True)
    reform.add_argument("--output", type=Path, required=True)
    reform.add_argument("--report", type=Path, required=True)
    realign = sub.add_parser("realign")
    realign.add_argument("--original-bam", type=Path, required=True)
    realign.add_argument("--filtered-bam", type=Path, required=True)
    realign.add_argument("--inventory", type=Path, required=True)
    realign.add_argument("--blow5", type=Path, action="append", required=True)
    realign.add_argument("--reform-paf", type=Path, required=True)
    realign.add_argument("--alignment-bam", type=Path, required=True)
    realign.add_argument("--alignment-index", type=Path, required=True)
    realign.add_argument("--reference-fasta", type=Path, required=True)
    realign.add_argument("--molecule-type", choices=("dna", "rna"), required=True)
    realign.add_argument("--kmer-length", type=int, required=True)
    realign.add_argument("--signal-move-offset", type=int, required=True)
    realign.add_argument("--output", type=Path, required=True)
    realign.add_argument("--report", type=Path, required=True)
    render = sub.add_parser("render")
    render.add_argument("--mode", choices=("read", "reference", "pileup"), required=True)
    render.add_argument("--mapping", type=Path, required=True)
    render.add_argument("--blow5", type=Path, action="append", required=True)
    render.add_argument("--output-dir", type=Path, required=True)
    render.add_argument("--report", type=Path, required=True)
    render.add_argument("--read-id")
    render.add_argument("--selected-read-id", action="append")
    render.add_argument("--region")
    render.add_argument("--sequence-bam", type=Path)
    render.add_argument("--reference-fasta", type=Path)
    render.add_argument("--bed", type=Path)
    render.add_argument("--molecule-type", choices=("dna", "rna"), required=True)
    render.add_argument("--kmer-length", type=int, required=True)
    render.add_argument("--strand", choices=("forward", "reverse"), default="forward")
    render.add_argument("--signal-units", choices=("pA", "raw_adc"), default="pA")
    render.add_argument("--scale", choices=("none", "medmad", "znorm"), default="none")
    render.add_argument("--base-shift", type=int, default=0)
    render.add_argument("--point-size", type=float, default=0.5)
    render.add_argument("--fixed-width", action="store_true")
    render.add_argument("--base-width", type=int, default=10)
    render.add_argument("--base-limit", type=int, default=1000)
    render.add_argument("--signal-sample-limit", type=int, default=100000)
    render.add_argument("--pileup-read-limit", type=int, default=20)
    render.add_argument("--loose-bound", action="store_true")
    render.add_argument("--show-samples", action="store_true")
    render.add_argument("--show-base-colours", action="store_true")
    render.add_argument("--remove-signal-outliers", action="store_true")
    select_region = sub.add_parser("select-region")
    select_region.add_argument("--mapping", type=Path, required=True)
    select_region.add_argument("--region", required=True)
    select_region.add_argument("--limit", type=int, required=True)
    select_region.add_argument("--strand", choices=("forward", "reverse"), required=True)
    select_region.add_argument("--molecule-type", choices=("dna", "rna"), required=True)
    select_region.add_argument("--report", type=Path, required=True)
    return root


def _dispatch(args: argparse.Namespace) -> None:
    {
        "validate-moves": cmd_validate_moves,
        "calibrate": cmd_calibrate,
        "reform": cmd_reform,
        "realign": cmd_realign,
        "render": cmd_render,
        "select-region": cmd_select_region,
    }[args.operation](args)


def main() -> int:
    args = parser().parse_args()
    _dispatch(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
