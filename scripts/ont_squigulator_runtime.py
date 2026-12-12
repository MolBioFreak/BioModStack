#!/usr/bin/env python3
"""Bounded one-record Squigulator ideal-signal producer."""
from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from lib.ont_runtime_common import (
    HEX64,
    canonical_json_bytes as canonical,
    run_bounded_command as _run_bounded,
    sha256_file as sha,
    write_json,
)

MAX_INPUT_BYTES = 64 * 1024 * 1024
MAX_OUTPUT_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_OUTPUT_BYTES = 32 * 1024 * 1024
MAX_COMBINED_LOG_BYTES = 4 * 1024 * 1024

PROFILE_KMER_LENGTH = {
    "dna-r9-min": 6, "dna-r9-prom": 6,
    "rna-r9-min": 5, "rna-r9-prom": 5,
    "dna-r10-min": 9, "dna-r10-prom": 9,
    "rna004-min": 9, "rna004-prom": 9,
}
PROFILE_CALIBRATION = {
    "dna-r9-min": (8192, 13.7222605, 1443.030273, 4000),
    "dna-r9-prom": (2048, -237.4102, 748.5801, 4000),
    "rna-r9-min": (8192, 4.65491888, 1126.47, 3012),
    "rna-r9-prom": (2048, -231.9440589, 548.788269, 3000),
    "dna-r10-min": (8192, 13.380569389019, 1536.598389, 5000),
    "dna-r10-prom": (2048, -127.5655735, 281.345551, 5000),
    "rna004-min": (8192, 12.47686423863, 1437.976685, 4000),
    "rna004-prom": (2048, -259.421128, 299.432068, 4000),
}
OUTPUT_NAMES = frozenset({
    "simulation_input.fasta", "simulation_coordinate_map.json",
    "simulated.blow5", "simulated.blow5.idx", "simulated_reads.fasta",
    "simulated_source.paf", "simulated_normalized.paf", "simulated_source.sam",
    "simulated_normalized.sam", "simulated_read_id_map.json", "producer_manifest.json",
})
OWNER_MARKER_NAME = ".owner"
MAX_OWNER_MARKER_BYTES = 128
KIND_BY_NAME = {
    "simulation_input.fasta": "simulation_input_fasta",
    "simulation_coordinate_map.json": "simulation_coordinate_map",
    "simulated.blow5": "simulated_blow5",
    "simulated.blow5.idx": "simulated_blow5_index",
    "simulated_reads.fasta": "simulated_read_fasta",
    "simulated_read_id_map.json": "simulated_read_id_map",
    "simulated_source.paf": "simulated_source_paf",
    "simulated_normalized.paf": "simulated_normalized_paf",
    "simulated_source.sam": "simulated_source_sam",
    "simulated_normalized.sam": "simulated_normalized_sam",
    "producer_manifest.json": "producer_manifest",
}
MEDIA_BY_NAME = {
    ".fasta": "text/x-fasta", ".paf": "text/plain", ".sam": "text/x-sam",
    ".blow5": "application/octet-stream", ".idx": "application/octet-stream",
    ".json": "application/json",
}


def reverse_complement(sequence: str) -> str:
    sequence = sequence.upper()
    if not sequence or re.fullmatch(r"[ACGTN]+", sequence) is None:
        raise ValueError("simulation sequence must contain only A, C, G, T, or N")
    return sequence.translate(str.maketrans("ACGTN", "TGCAN"))[::-1]


def virtual_sequence_id(reference_digest: str, contig: str, start: int, end: int, orientation: str) -> str:
    if HEX64.fullmatch(reference_digest) is None or not 1 <= start <= end or orientation not in {"forward", "reverse"}:
        raise ValueError("simulation coordinate authority is invalid")
    payload = f"{reference_digest}\0{contig}\0{start}\0{end}\0{orientation}".encode()
    return f"bms-sim-{hashlib.sha256(payload).hexdigest()[:32]}"


def build_squigulator_argv(
    *, profile_id: str, seed: int, input_fasta: str = "/parents/simulation_input.fasta",
    output_root: str = "/output",
) -> list[str]:
    if not re.fullmatch(r"(?:dna-r9-(?:min|prom)|rna-r9-(?:min|prom)|dna-r10-(?:min|prom)|rna004-(?:min|prom))", profile_id):
        raise ValueError("unsupported Squigulator profile")
    if isinstance(seed, bool) or not 1 <= seed <= 2_147_483_647:
        raise ValueError("seed must be between 1 and 2147483647")
    return [
        "squigulator", "-x", profile_id, "--full-contigs", "--ideal",
        "--seed", str(seed), "-t", "1", "-K", "1",
        "-o", f"{output_root}/simulated.blow5",
        "-q", f"{output_root}/simulated_reads.fasta",
        "-c", f"{output_root}/simulated_source.paf",
        "-a", f"{output_root}/simulated_source.sam",
        input_fasta,
    ]


def _read_reference_window(reference_fasta: Path, contig: str, start: int, end: int) -> tuple[str, int]:
    if start < 1 or end < start or end - start + 1 > 2048:
        raise ValueError("simulation reference window exceeds bounded policy")
    info = reference_fasta.lstat()
    if reference_fasta.is_symlink() or not reference_fasta.is_file() or not 1 <= info.st_size <= MAX_INPUT_BYTES:
        raise ValueError("managed reference FASTA violates bounded regular-file policy")
    current: str | None = None
    length = 0
    chunks: list[str] = []
    with reference_fasta.open("r", encoding="ascii") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith(">"):
                current = line[1:].split()[0] if line[1:].split() else ""
                continue
            if current != contig:
                continue
            if re.fullmatch(r"[ACGTNacgtn]+", line) is None:
                raise ValueError("managed reference FASTA contains unsupported bases")
            line_start = length + 1
            line_end = length + len(line)
            if line_end >= start and line_start <= end:
                chunks.append(line[max(0, start - line_start):min(len(line), end - line_start + 1)].upper())
            length = line_end
    sequence = "".join(chunks)
    if length <= 0 or end > length or len(sequence) != end - start + 1:
        raise ValueError("simulation reference window is outside contig bounds")
    return sequence, length


def _single_fasta(path: Path) -> tuple[str, str]:
    lines = [line.strip() for line in path.read_text(encoding="ascii").splitlines() if line.strip()]
    if len(lines) < 2 or not lines[0].startswith(">") or any(line.startswith(">") for line in lines[1:]):
        raise ValueError("simulated FASTA must contain exactly one read")
    read_id = lines[0][1:].split()[0]
    sequence = "".join(lines[1:]).upper()
    if not read_id or not sequence:
        raise ValueError("simulated FASTA read identity or sequence is empty")
    return read_id, sequence


def _parse_paf(
    path: Path, generated_id: str, input_id: str, length: int, kmer_length: int,
    *, rna: bool = False,
) -> list[str]:
    lines = path.read_text(encoding="ascii").splitlines()
    if len(lines) != 1:
        raise ValueError("Squigulator PAF must contain exactly one record")
    fields = lines[0].split("\t")
    if len(fields) < 12 or fields[0] != generated_id or fields[5] != input_id:
        raise ValueError("Squigulator PAF identity binding is invalid")
    signal_length, query_start, query_end = map(int, fields[1:4])
    target_length, target_start, target_end = map(int, fields[6:9])
    expected_target_length = length - kmer_length + 1
    expected_interval = (expected_target_length, 0) if rna else (0, expected_target_length)
    if (
        signal_length <= 0 or query_start != 0 or query_end != signal_length
        or expected_target_length <= 0
        or target_length != expected_target_length
        or (target_start, target_end) != expected_interval
        or tuple(map(int, fields[9:11])) != (expected_target_length, expected_target_length)
    ):
        raise ValueError("Squigulator PAF coordinate span is invalid")
    tags = {value[:2]: value for value in fields[12:] if len(value) >= 5 and value[2] == ":"}
    if not {"ss", "sc", "sh"} <= set(tags):
        raise ValueError("Squigulator PAF lacks ss, sc, or sh truth")
    dwell = tags["ss"].removeprefix("ss:Z:").rstrip(",").split(",")
    if len(dwell) != expected_target_length or sum(map(int, dwell)) != signal_length:
        raise ValueError("Squigulator PAF dwell truth diverges from signal coordinates")
    return fields


def _normalize_paf(fields: list[str], *, contig: str, contig_length: int, start: int, end: int, orientation: str) -> str:
    """Lift virtual-window PAF into reference coordinates, anchoring reverse-strand k-mers at end."""
    normalized = list(fields)
    normalized[4] = "+" if orientation == "forward" else "-"
    target_span = abs(int(fields[8]) - int(fields[7]))
    window_length = end - start + 1
    if target_span <= 0 or target_span > window_length or end > contig_length:
        raise ValueError("Squigulator normalized PAF span is invalid")
    # On forward strand, k-mers start at ref[start-1 .. start-1+target_span).
    # On reverse strand, revcomp(ref[start-1:end]) shifts k-mer 5'-anchors by k-1
    # so the k-mer reference span is [end - target_span, end) == [start - 1 + (k - 1), end).
    if orientation == "reverse":
        low, high = end - target_span, end
    else:
        low, high = start - 1, start - 1 + target_span
    target_start, target_end = (high, low) if int(fields[7]) > int(fields[8]) else (low, high)
    normalized[5:9] = [contig, str(contig_length), str(target_start), str(target_end)]
    normalized.extend([f"or:Z:{orientation}", f"vw:i:{start - 1}"])
    return "\t".join(normalized) + "\n"


def _normalize_sam(
    source: Path, destination: Path, *, generated_id: str, contig: str,
    contig_length: int, start: int, orientation: str, sequence: str,
    paf_fields: list[str] | None = None,
    kmer_length: int | None = None,
) -> None:
    lines = [line for line in source.read_text(encoding="ascii").splitlines() if line]
    sequence_headers = [line.split("\t") for line in lines if line.startswith("@SQ\t")]
    records = [line for line in lines if not line.startswith("@")]
    if len(records) != 1:
        raise ValueError("Squigulator SAM must contain exactly one alignment record")
    fields = records[0].split("\t")
    if len(sequence_headers) != 1 or len(sequence_headers[0]) != 3:
        raise ValueError("Squigulator SAM header identity is invalid")
    header = {item[:2]: item[3:] for item in sequence_headers[0][1:] if len(item) > 3 and item[2] == ":"}
    if header.get("LN") != str(len(sequence)) or not header.get("SN"):
        raise ValueError("Squigulator SAM header identity is invalid")
    if len(fields) < 13 or fields[0] != generated_id or fields[9].upper() != sequence:
        raise ValueError("Squigulator SAM sequence identity is invalid")
    try:
        flag, position, mapq, mate_position, template_length = map(
            int, (fields[1], fields[3], fields[4], fields[7], fields[8])
        )
    except ValueError as exc:
        raise ValueError("Squigulator SAM alignment shape is invalid") from exc
    if (
        flag != 0 or fields[2] != header["SN"] or position != 1 or mapq != 255
        or fields[5] != f"{len(sequence)}M" or fields[6] != "*"
        or mate_position != 0 or template_length != 0 or fields[10] != "*"
    ):
        raise ValueError("Squigulator SAM alignment shape is invalid")
    tags: dict[str, str] = {}
    si_index: int | None = None
    for idx, tag in enumerate(fields[11:], start=11):
        parts = tag.split(":", 2)
        if len(parts) != 3 or parts[0] in tags:
            raise ValueError("Squigulator SAM truth tags are invalid")
        tags[parts[0]] = f"{parts[1]}:{parts[2]}"
        if parts[0] == "si":
            si_index = idx
    if set(tags) != {"si", "ss"} or not tags["si"].startswith("Z:") or not tags["ss"].startswith("Z:") or si_index is None:
        raise ValueError("Squigulator SAM truth tags are invalid")
    try:
        signal_interval = [int(value) for value in tags["si"][2:].split(",")]
        dwell = [int(value) for value in tags["ss"][2:].rstrip(",").split(",")]
    except ValueError as exc:
        raise ValueError("Squigulator SAM truth tags are invalid") from exc
    if len(signal_interval) != 4 or any(value < 0 for value in signal_interval) or not dwell or any(value <= 0 for value in dwell):
        raise ValueError("Squigulator SAM truth tags are invalid")
    if paf_fields is not None:
        paf_tags = {tag[:2]: tag[5:] for tag in paf_fields[12:] if len(tag) > 5 and tag[2:5] == ":Z:"}
        expected_interval = [int(paf_fields[2]), int(paf_fields[3]), int(paf_fields[7]), int(paf_fields[8])]
        if signal_interval != expected_interval or tags["ss"] != f"Z:{paf_tags.get('ss', '')}":
            raise ValueError("Squigulator SAM truth diverges from validated PAF")
    target_span = abs(signal_interval[3] - signal_interval[2])
    k_minus_1 = (kmer_length - 1) if kmer_length is not None else (len(sequence) - target_span)
    ref_offset = (start - 1 + k_minus_1) if orientation == "reverse" else (start - 1)
    fields[si_index] = f"si:Z:{signal_interval[0]},{signal_interval[1]},{signal_interval[2] + ref_offset},{signal_interval[3] + ref_offset}"
    fields[1] = str((flag | 16) if orientation == "reverse" else (flag & ~16))
    if orientation == "reverse":
        fields[9] = reverse_complement(sequence)
    fields[2], fields[3] = contig, str(start)
    destination.write_text(
        f"@HD\tVN:1.6\n@SQ\tSN:{contig}\tLN:{contig_length}\n" + "\t".join(fields) + "\n",
        encoding="ascii",
    )


def validate_blow5(path: Path, index: Path, generated_id: str) -> dict[str, Any]:
    try:
        import pyslow5  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("pyslow5 is required for governed BLOW5 validation") from exc
    if not index.is_file() or index.is_symlink() or index.stat().st_size <= 0:
        raise ValueError("simulated BLOW5 adjacent index is unavailable")
    handle = pyslow5.Open(str(path), "r")
    try:
        read_ids, count = handle.get_read_ids()
        record = handle.get_read(generated_id, pA=True, aux="all")
        header = handle.get_all_headers()
    finally:
        handle.close()
    if count != 1 or read_ids != [generated_id] or not isinstance(record, dict):
        raise ValueError("simulated BLOW5 must contain exactly the generated read")
    signal = record.get("signal")
    if signal is None or len(signal) <= 0 or record.get("len_raw_signal") != len(signal):
        raise ValueError("simulated BLOW5 signal is empty or length-divergent")
    required = {"digitisation", "offset", "range", "sampling_rate"}
    if not required <= set(record) or not isinstance(header, dict):
        raise ValueError("simulated BLOW5 calibration or run header identity is incomplete")
    if str(header.get("sample_frequency")) != str(int(float(record["sampling_rate"]))):
        raise ValueError("simulated BLOW5 sample-frequency authority diverges")
    return {
        "record_count": 1,
        "read_id": generated_id,
        "signal_length": len(signal),
        "calibration_fields": {name: record[name] for name in sorted(required)},
        "header_fields": header,
    }


def validate_profile_signal_receipt(blow5_receipt: dict[str, Any], paf_fields: list[str], profile_id: str) -> None:
    try:
        expected_digitisation, expected_offset, expected_range, expected_rate = PROFILE_CALIBRATION[profile_id]
    except KeyError as exc:
        raise ValueError("unsupported Squigulator profile") from exc
    if int(blow5_receipt.get("signal_length", -1)) != int(paf_fields[1]):
        raise ValueError("simulated BLOW5 signal length diverges from Squigulator PAF")
    calibration = blow5_receipt.get("calibration_fields")
    if not isinstance(calibration, dict):
        raise ValueError("simulated BLOW5 calibration fields are missing")
    for name, expected, tolerance in (
        ("digitisation", expected_digitisation, 1e-6),
        ("offset", expected_offset, 1e-3),
        ("range", expected_range, 1e-3),
        ("sampling_rate", expected_rate, 1e-6),
    ):
        try:
            observed = float(calibration[name])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"simulated BLOW5 lacks calibration field {name}") from exc
        if abs(observed - float(expected)) > tolerance:
            raise ValueError(f"simulated BLOW5 {name} calibration diverges from profile {profile_id}")


def validate_output_tree(output: Path) -> None:
    total = 0
    for entry in sorted(output.iterdir()):
        if entry.name == OWNER_MARKER_NAME:
            info = entry.lstat()
            if entry.is_symlink() or not entry.is_file() or not 1 <= info.st_size <= MAX_OWNER_MARKER_BYTES:
                raise ValueError("producer owner marker violates bounded regular-file policy")
            continue
        if entry.is_symlink() or not entry.is_file() or entry.name not in OUTPUT_NAMES:
            raise ValueError(f"unexpected producer output entry: {entry.name}")
        size = entry.stat().st_size
        if size <= 0 or size > MAX_OUTPUT_FILE_BYTES:
            raise ValueError(f"producer output violates file size policy: {entry.name}")
        total += size
        if total > MAX_TOTAL_OUTPUT_BYTES:
            raise ValueError("producer total output violates bounded size policy")


def _artifact(path: Path, kind: str, receipt: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": kind, "filename": path.name, "media_type": MEDIA_BY_NAME[path.suffix],
        "sha256": sha(path), "size_bytes": path.stat().st_size, "validation_receipt": receipt,
    }


def run_bounded_command(command: list[str], *, timeout: float, log_limit_bytes: int) -> subprocess.CompletedProcess[bytes]:
    return _run_bounded(
        command,
        timeout=timeout,
        log_limit_bytes=log_limit_bytes,
        log_limit_message="Squigulator combined log limit exceeded",
    )


def produce_comparison(
    *, reference_fasta: Path, output: Path, reference_sha256: str, contig: str,
    window_start: int, window_end: int, orientation: str, profile_id: str, seed: int,
) -> dict[str, Any]:
    if sha(reference_fasta) != reference_sha256:
        raise ValueError("managed reference FASTA digest diverged")
    if profile_id not in PROFILE_KMER_LENGTH:
        raise ValueError("unsupported Squigulator profile")
    forward_sequence, contig_length = _read_reference_window(reference_fasta, contig, window_start, window_end)
    sequence = forward_sequence if orientation == "forward" else reverse_complement(forward_sequence)
    input_id = virtual_sequence_id(reference_sha256, contig, window_start, window_end, orientation)
    output.mkdir(parents=True, exist_ok=True)
    input_path = output / "simulation_input.fasta"
    input_path.write_text(f">%s\n%s\n" % (input_id, sequence), encoding="ascii")
    coordinate = {
        "schema": "bms.ont-simulation-coordinate-map.v1",
        "virtual": {"sequence_id": input_id, "start": 1, "end": len(sequence)},
        "source": {
            "contig": contig,
            "start": window_start,
            "end": window_end,
            "orientation": orientation,
            "reference_sha256": reference_sha256,
        },
    }
    write_json(output / "simulation_coordinate_map.json", coordinate)
    command = build_squigulator_argv(profile_id=profile_id, seed=seed, input_fasta=str(input_path), output_root=str(output))
    completed = run_bounded_command(command, timeout=300, log_limit_bytes=MAX_COMBINED_LOG_BYTES)
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr[-4096:].decode("utf-8", "replace") or "Squigulator failed")
    blow5 = output / "simulated.blow5"
    index = output / "simulated.blow5.idx"
    if index.exists():
        index_receipt: dict[str, Any] = {"created_by": "squigulator", "returncode": 0}
    else:
        index_command = ["bms-slow5-index", str(blow5)]
        indexed = run_bounded_command(
            index_command,
            timeout=60,
            log_limit_bytes=MAX_COMBINED_LOG_BYTES - len(completed.stdout) - len(completed.stderr),
        )
        if indexed.returncode != 0:
            raise RuntimeError(indexed.stderr[-4096:].decode("utf-8", "replace") or "BLOW5 index creation failed")
        index_receipt = {
            "created_by": "bms-slow5-index",
            "argv": index_command,
            "returncode": indexed.returncode,
            "stdout_sha256": hashlib.sha256(indexed.stdout).hexdigest(),
            "stderr_sha256": hashlib.sha256(indexed.stderr).hexdigest(),
        }
    generated_id, simulated_sequence = _single_fasta(output / "simulated_reads.fasta")
    if simulated_sequence != sequence:
        raise ValueError("Squigulator simulated sequence diverges from governed window")
    paf_fields = _parse_paf(
        output / "simulated_source.paf", generated_id, input_id, len(sequence),
        PROFILE_KMER_LENGTH[profile_id], rna=profile_id.startswith("rna"),
    )
    (output / "simulated_normalized.paf").write_text(
        _normalize_paf(
            paf_fields, contig=contig, contig_length=contig_length,
            start=window_start, end=window_end, orientation=orientation,
        ),
        encoding="ascii",
    )
    _normalize_sam(
        output / "simulated_source.sam", output / "simulated_normalized.sam",
        generated_id=generated_id, contig=contig, contig_length=contig_length,
        start=window_start, orientation=orientation, sequence=sequence,
        paf_fields=paf_fields,
    )
    relation = {"input_sequence_id": input_id, "generated_read_id": generated_id}
    write_json(output / "simulated_read_id_map.json", {"schema": "bms.ont-simulated-read-id-map.v1", **relation})
    blow5_receipt = validate_blow5(blow5, index, generated_id)
    validate_profile_signal_receipt(blow5_receipt, paf_fields, profile_id)
    artifacts = [
        _artifact(input_path, "simulation_input_fasta", {"reference_sha256": reference_sha256}),
        _artifact(output / "simulation_coordinate_map.json", "simulation_coordinate_map", coordinate),
        _artifact(blow5, "simulated_blow5", blow5_receipt),
        _artifact(index, "simulated_blow5_index", {"adjacent_to": "simulated.blow5"}),
        _artifact(output / "simulated_reads.fasta", "simulated_read_fasta", relation),
        _artifact(output / "simulated_read_id_map.json", "simulated_read_id_map", relation),
        _artifact(output / "simulated_source.paf", "simulated_source_paf", {"preserved": True}),
        _artifact(output / "simulated_normalized.paf", "simulated_normalized_paf", coordinate),
        _artifact(output / "simulated_source.sam", "simulated_source_sam", {"preserved": True}),
        _artifact(output / "simulated_normalized.sam", "simulated_normalized_sam", coordinate),
    ]
    manifest = {
        "schema": "bms.ont-squigulator-producer-manifest.v1", "virtual_sequence_id": input_id,
        "generated_read_id_relation": relation, "coordinate_map": coordinate,
        "command": {"argv": command, "profile_id": profile_id, "seed": seed,
                    "mode": "ideal", "full_contigs": True, "threads": 1, "batch_size": 1,
                    "index": index_receipt},
        "parents": {"reference_fasta_sha256": reference_sha256}, "artifacts": artifacts,
    }
    write_json(output / "producer_manifest.json", manifest)
    validate_output_tree(output)
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation")
    produce = sub.add_parser("produce")
    produce.add_argument("--reference-fasta", type=Path, required=True)
    produce.add_argument("--reference-sha256", required=True)
    produce.add_argument("--contig", required=True)
    produce.add_argument("--window-start", type=int, required=True)
    produce.add_argument("--window-end", type=int, required=True)
    produce.add_argument("--orientation", choices=("forward", "reverse"), required=True)
    produce.add_argument("--profile-id", required=True)
    produce.add_argument("--seed", type=int, required=True)
    args = parser.parse_args(argv)
    if args.operation == "produce":
        produce_comparison(
            reference_fasta=args.reference_fasta, output=Path("/output"),
            reference_sha256=args.reference_sha256, contig=args.contig,
            window_start=args.window_start, window_end=args.window_end,
            orientation=args.orientation, profile_id=args.profile_id, seed=args.seed,
        )
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
