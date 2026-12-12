#!/usr/bin/env python3
"""Share of the whole read population that is host genomic DNA.

Reads are counted once each. A read that aligns to both the plasmid and the
host goes to whichever achieves the higher alignment score (AS:i:, summed
across non-overlapping primary+supplementary query intervals when available on
both targets), falling back to non-overlapping reference-aligned bases (M/=/X)
when AS tags are absent. A tie is reported as ambiguous and a read that aligns
to neither as unclassified. Nothing is dropped: the categories add up to the
total, and every share states its denominator.

The molar and mass shares are estimates from aligned bases divided by molecule
length. They are labelled as estimates and have not been checked against a
mixture of known composition.

Inputs are SAM text (samtools view -h). Standard library only.
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
from pathlib import Path

SCHEMA = "bms.ngs.host-composition.v1"
CATEGORIES = ("plasmid", "host", "ambiguous", "unclassified")
_CIGAR = re.compile(r"(\d+)([MIDNSHP=X])")


def population(path: Path) -> list[tuple[str, int]]:
    """List of (read_name, length) for every read in the run's FASTQ (preserving duplicate QNAMEs)."""
    opener = gzip.open if path.name.endswith(".gz") else open
    reads: list[tuple[str, int]] = []
    with opener(path, "rt", encoding="utf-8", errors="replace") as handle:
        name = ""
        for index, line in enumerate(handle):
            mod = index % 4
            if mod == 0:
                name = line[1:].split()[0] if len(line) > 1 else ""
            elif mod == 1:
                reads.append((name, len(line.rstrip("\r\n"))))
    return reads


def _merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not intervals:
        return []
    ordered = sorted(intervals)
    merged = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            if end > prev_end:
                merged[-1] = (prev_start, end)
        else:
            merged.append((start, end))
    return merged


def _interval_overlap(a: list[tuple[int, int]], b: list[tuple[int, int]]) -> int:
    i = j = overlap = 0
    while i < len(a) and j < len(b):
        lo = max(a[i][0], b[j][0])
        hi = min(a[i][1], b[j][1])
        if hi > lo:
            overlap += hi - lo
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return overlap


def _segment_match_intervals(cigar: str, reverse: bool) -> list[tuple[int, int]]:
    """Forward-read half-open query intervals [start, end) for M/=/X operations only (excluding I)."""
    ops = [(int(count), op) for count, op in _CIGAR.findall(cigar)]
    if not ops:
        return []
    query_len = sum(count for count, op in ops if op in "MIS=XH")
    cursor = 0
    intervals: list[tuple[int, int]] = []
    for count, op in ops:
        if op in "M=X":
            if reverse:
                intervals.append((query_len - (cursor + count), query_len - cursor))
            else:
                intervals.append((cursor, cursor + count))
            cursor += count
        elif op in "ISH":
            cursor += count
    return _merge_intervals(intervals)


def _parse_as_tag(tags: list[str]) -> int | None:
    for tag in tags:
        if tag.startswith("AS:i:"):
            try:
                return int(tag[5:])
            except ValueError:
                return None
    return None


def _summarize_segments(segments: list[tuple[list[tuple[int, int]], int | None]]) -> tuple[int, float | None]:
    """Compute non-overlapping M/=/X bases and non-overlapping AS score across primary+supplementary records."""
    if not segments:
        return 0, None
    all_intervals: list[tuple[int, int]] = []
    for seg_intervals, _ in segments:
        all_intervals.extend(seg_intervals)
    merged_all = _merge_intervals(all_intervals)
    total_bases = sum(end - start for start, end in merged_all)

    scored = [(seg_intervals, score) for seg_intervals, score in segments if score is not None]
    if not scored:
        return total_bases, None

    # Order segments by score descending so higher-scoring segments claim overlapping query bases first.
    scored.sort(key=lambda item: (item[1], sum(e - s for s, e in item[0])), reverse=True)
    claimed: list[tuple[int, int]] = []
    total_score = 0.0
    for seg_intervals, score in scored:
        seg_len = sum(end - start for start, end in seg_intervals)
        if seg_len <= 0:
            continue
        overlap = _interval_overlap(claimed, seg_intervals)
        novel = max(0, seg_len - overlap)
        if novel > 0:
            total_score += float(score) * (novel / seg_len)
            claimed = _merge_intervals(claimed + seg_intervals)
    return total_bases, total_score


def alignment_evidence(path: Path) -> tuple[dict[str, tuple[int, float | None]], dict[str, int]]:
    """Per read, (non-overlapping M/=/X aligned bases, combined AS score or None); and reference lengths."""
    per_read_segments: dict[str, list[tuple[list[tuple[int, int]], int | None]]] = {}
    references: dict[str, int] = {}
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if line.startswith("@"):
                if line.startswith("@SQ"):
                    fields = dict(item.split(":", 1) for item in line.rstrip("\n").split("\t")[1:] if ":" in item)
                    if "SN" in fields and fields.get("LN", "").isdigit():
                        references[fields["SN"]] = int(fields["LN"])
                continue
            cells = line.rstrip("\r\n").split("\t")
            if len(cells) < 6 or not cells[1].isdigit():
                continue
            flag = int(cells[1])
            if flag & 0x704 or cells[5] == "*":
                continue
            intervals = _segment_match_intervals(cells[5], reverse=bool(flag & 0x10))
            if not intervals:
                continue
            as_score = _parse_as_tag(cells[11:]) if len(cells) > 11 else None
            per_read_segments.setdefault(cells[0], []).append((intervals, as_score))
    summary = {qname: _summarize_segments(segs) for qname, segs in per_read_segments.items()}
    return summary, references


def aligned_bases(path: Path) -> tuple[dict[str, int], dict[str, int]]:
    """Per read, non-overlapping M/=/X query bases placed by primary+supplementary records; and reference lengths."""
    evidence, references = alignment_evidence(path)
    return {qname: bases for qname, (bases, _score) in evidence.items()}, references


def _unpack_evidence(entry: int | tuple[int, float | None] | None, length: int) -> tuple[int, float | None]:
    if entry is None:
        return 0, None
    if isinstance(entry, tuple):
        return min(length, entry[0]), entry[1]
    return min(length, int(entry)), None


def classify(
    reads: dict[str, int] | list[tuple[str, int]],
    plasmid: dict[str, int] | dict[str, tuple[int, float | None]],
    host: dict[str, int] | dict[str, tuple[int, float | None]],
) -> dict:
    counts = {name: {"reads": 0, "bases": 0} for name in CATEGORIES}
    aligned = {"plasmid": 0, "host": 0}
    both = 0
    read_items = list(reads.items()) if isinstance(reads, dict) else list(reads)
    for name, length in read_items:
        on_plasmid, plasmid_as = _unpack_evidence(plasmid.get(name), length)
        on_host, host_as = _unpack_evidence(host.get(name), length)
        if on_plasmid and on_host:
            both += 1
        if on_plasmid and on_host and plasmid_as is not None and host_as is not None:
            p_key, h_key = (plasmid_as, on_plasmid), (host_as, on_host)
        else:
            p_key, h_key = (float(on_plasmid), on_plasmid), (float(on_host), on_host)
        if on_plasmid and (not on_host or p_key > h_key):
            category = "plasmid"
            aligned["plasmid"] += on_plasmid
        elif on_host and (not on_plasmid or h_key > p_key):
            category = "host"
            aligned["host"] += on_host
        elif on_plasmid and on_host:
            category = "ambiguous"
        else:
            category = "unclassified"
        counts[category]["reads"] += 1
        counts[category]["bases"] += length
    return {"counts": counts, "aligned_bases": aligned, "reads_aligning_to_both": both}


def build(args: argparse.Namespace) -> dict:
    reads = population(args.reads_fastq)
    plasmid, plasmid_references = alignment_evidence(args.plasmid_sam)
    host, host_references = alignment_evidence(args.host_sam)
    result = classify(reads, plasmid, host)
    total_reads = len(reads)
    total_bases = sum(length for _, length in reads)
    share = lambda value, total: value / total if total else None
    categories = {
        name: {**result["counts"][name],
               "read_fraction": share(result["counts"][name]["reads"], total_reads),
               "base_fraction": share(result["counts"][name]["bases"], total_bases)}
        for name in CATEGORIES
    }
    plasmid_length = args.plasmid_length or sum(plasmid_references.values())
    host_length = sum(host_references.values())
    plasmid_aligned, host_aligned = result["aligned_bases"]["plasmid"], result["aligned_bases"]["host"]
    estimate = None
    if plasmid_length and host_length and plasmid_aligned + host_aligned:
        plasmid_molecules = plasmid_aligned / plasmid_length
        host_molecules = host_aligned / host_length
        estimate = {
            "host_mass_fraction": host_aligned / (plasmid_aligned + host_aligned),
            "host_molar_fraction": host_molecules / (plasmid_molecules + host_molecules),
            "plasmid_length_bp": plasmid_length,
            "host_length_bp": host_length,
            "method": "aligned bases divided by molecule length",
            "assumptions": [
                "Every base of plasmid and host DNA is equally likely to be sequenced.",
                "Mass is proportional to aligned bases; the number of molecules is aligned bases divided by molecule length.",
                "Ambiguous and unclassified reads are left out of the estimate.",
            ],
            "checked_against_known_mixture": False,
        }
    return {
        "schema": SCHEMA,
        "sample": args.sample,
        "host_reference": {"records": len(host_references), "length_bp": host_length,
                           "names": sorted(host_references)[:8]},
        "denominator": {"total_reads": total_reads, "total_bases": total_bases, "source": args.reads_fastq.name},
        "categories": categories,
        "reads_aligning_to_both": result["reads_aligning_to_both"],
        "rule": "A read goes to the plasmid or the host, whichever has the higher non-overlapping alignment score (AS:i:) or aligned bases (M/=/X) when AS is absent. Equal is ambiguous; neither is unclassified.",
        "estimate": estimate,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", required=True)
    parser.add_argument("--reads-fastq", required=True, type=Path)
    parser.add_argument("--plasmid-sam", required=True, type=Path)
    parser.add_argument("--host-sam", required=True, type=Path)
    parser.add_argument("--plasmid-length", type=int, default=0)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    document = build(args)
    args.out.write_text(json.dumps(document, sort_keys=True) + "\n", encoding="utf-8")
    host = document["categories"]["host"]
    print(f"Host genomic DNA: {host['reads']} of {document['denominator']['total_reads']} reads")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
