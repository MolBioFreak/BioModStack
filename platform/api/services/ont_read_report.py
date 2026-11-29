"""Read-level report for any ONT job that published a reads BAM.

Basecall-only and DNA-analysis runs have no FASTQ-QC verification package,
but their BAM still carries what an operator needs first: yield, read-length
distribution, basecall quality, mapping, and per-read modification calls.
This is display evidence computed from the job's own published artifact.
"""

from __future__ import annotations

import array
import hashlib
import json
import logging
import math
import os
import re
import stat
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Sequence

import paths

logger = logging.getLogger(__name__)

REPORT_SCHEMA = "bms.ngs.read-report.v1"
REPORT_VERSION = 2
QSCORE_METHOD = "base_weighted_error_probability"
POLY_A_BIN_NT = 10
REFERENCE_LIST_LIMIT = 50
HISTOGRAM_BINS = 60
MOD_PROBABILITY_THRESHOLD = 0.5
MAX_PRECOMPUTED_REPORT_BYTES = 16 * 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

# SAM MM base-modification codes (SAMtags §1.7) plus ChEBI ids Dorado emits.
MOD_CODE_NAMES = {
    "m": "5mC", "h": "5hmC", "f": "5fC", "c": "5caC", "a": "6mA", "o": "8oxoG",
    "21839": "4mC", "17596": "inosine", "17802": "pseU", "19227": "2OmeU",
    "19228": "2OmeC", "19229": "2OmeG", "69426": "2OmeA",
}

# RNA names for the codes that DNA calls 6mA and 5mC.
RNA_MOD_CODE_NAMES = {**MOD_CODE_NAMES, "a": "m6A", "m": "m5C"}
_BAM_KINDS = ("alignment_bam", "basecall_bam", "calls_bam")
_SOURCE_ARTIFACT_KEYS = ("artifact_id", "kind", "filename", "sha256", "size_bytes", "url")


class OntReadReportError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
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


_COMPLEMENT = str.maketrans("ACGTN", "TGCAN")
_DCM = {"CCAGG", "CCTGG"}


def _motif_context(code_name: str, canonical: str, strand: int, sequence: str, index: int) -> str | None:
    """Methylase motif at a called base, from the read's own forward sequence.

    Dam methylates the A of GATC (forward A at index 1, or opposite-strand T
    at index 2 paired with the other strand's target A). Dcm methylates the
    second C of CCWGG (forward C at index 1, or opposite-strand G at index 3
    paired with the other strand's target C). 5hmC is not Dcm.
    """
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


def _implicit_modes_from_mm(tag: str) -> set[tuple[str, int, str]]:
    """(canonical, strand, code) tuples whose MM mode is implicit ('.' or omitted).

    In implicit mode a canonical base absent from the MM list was called
    unmodified (SAMtags 1.7); only explicit '?' leaves unlisted bases uncalled.
    """
    implicit: set[tuple[str, int, str]] = set()
    for entry in tag.split(";"):
        head = entry.split(",", 1)[0]
        if len(head) < 3:
            continue
        canonical = "T" if head[0].upper() == "U" else head[0].upper()
        strand_char = head[1]
        if strand_char not in ("+", "-"):
            continue
        strand = 1 if strand_char == "-" else 0
        codes = head[2:]
        mode = codes[-1] if codes and codes[-1] in ".?" else "."
        codes = codes[:-1] if codes and codes[-1] in ".?" else codes
        if mode != "." or not codes:
            continue
        for code in ([codes] if codes.isdigit() else list(codes)):
            implicit.add((canonical, strand, code))
    return implicit


def _implicit_modes(read: Any) -> set[tuple[str, int, str]]:
    if not read.has_tag("MM") and not read.has_tag("Mm"):
        return set()
    tag = str(read.get_tag("MM") if read.has_tag("MM") else read.get_tag("Mm"))
    return _implicit_modes_from_mm(tag)


def _modification_tallies(read: Any, totals: dict[str, dict[str, int]],
                          motifs: dict[str, dict[str, int]] | None = None, *, rna: bool = False) -> None:
    """Count called sites and sites with P(mod) >= 0.5, overall and at Dam/Dcm motifs."""
    try:
        mods = read.modified_bases_forward or read.modified_bases
    except (ValueError, KeyError):
        return
    if not mods:
        return
    sequence = (read.get_forward_sequence() or "").upper()
    implicit = _implicit_modes(read)
    for (canonical, _strand, code), calls in mods.items():
        strand = int(_strand)
        sign = "-" if strand == 1 else "+"
        name = (RNA_MOD_CODE_NAMES if rna else MOD_CODE_NAMES).get(str(code), str(code))
        key = f"{canonical}{sign}{name}"
        probability = {position: (quality + 0.5) / 256 for position, quality in calls}
        if (canonical, strand, str(code)) in implicit and sequence:
            if canonical == "N":
                sites = list(range(len(sequence)))
            else:
                sites = [index for index, base in enumerate(sequence) if base == canonical]
        else:
            sites = sorted(probability)
        entry = totals[key]
        entry["called_sites"] += len(sites)
        entry["modified_sites"] += sum(1 for index in sites if probability.get(index, 0.0) >= MOD_PROBABILITY_THRESHOLD)
        entry["reads"] += 1
        # Dam and Dcm are bacterial DNA methylases; an RNA run has no such motif.
        if motifs is None or not sequence or rna:
            continue
        for index in sites:
            motif = _motif_context(name, canonical, strand, sequence, index)
            if motif is None:
                continue
            bucket = motifs[f"{key}@{motif}"]
            bucket["called_sites"] += 1
            bucket["modified_sites"] += int(probability.get(index, 0.0) >= MOD_PROBABILITY_THRESHOLD)


def _poly_a_summary(estimated_counts: Counter[int], tagged_reads: int, reads: int) -> dict[str, Any] | None:
    """Dorado's pt tag: a tail length per read, -1 where it made no estimate."""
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
        # Kept apart: no estimate (-1) is not a tail of length zero, and neither is a read with no tag.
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


def poly_a_tsv_text(bam_path: Path) -> str:
    """Every primary read with the exact value Dorado wrote."""
    try:
        import pysam
    except ImportError as exc:  # pragma: no cover - pinned dependency
        raise OntReadReportError("pysam is unavailable") from exc
    lines = ["read_id\tpoly_a_tail_nt\testimate"]
    try:
        with pysam.AlignmentFile(str(bam_path), "rb", check_sq=False) as handle:
            for read in handle.fetch(until_eof=True):
                if read.is_secondary or read.is_supplementary:
                    continue
                if not read.has_tag("pt"):
                    lines.append(f"{read.query_name}\t\tnot_tagged")
                    continue
                value = int(read.get_tag("pt"))
                lines.append(f"{read.query_name}\t{value}\t{'estimated' if value >= 0 else 'no_estimate'}")
    except (OSError, ValueError) as exc:
        raise OntReadReportError(f"reads BAM could not be read: {exc}") from exc
    return "\n".join(lines) + "\n"


def build_read_report(bam_path: Path, *, artifact: dict[str, Any], molecule_type: str | None = None) -> dict[str, Any]:
    try:
        import pysam
    except ImportError as exc:  # pragma: no cover - pinned dependency
        raise OntReadReportError("pysam is unavailable") from exc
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
    modifications: dict[str, dict[str, int]] = defaultdict(lambda: {"called_sites": 0, "modified_sites": 0, "reads": 0})
    motif_calls: dict[str, dict[str, int]] = defaultdict(lambda: {"called_sites": 0, "modified_sites": 0})
    move_tagged = 0
    poly_a_estimated: Counter[int] = Counter()
    poly_a_tagged = 0
    try:
        with pysam.AlignmentFile(str(bam_path), "rb", check_sq=False) as handle:
            header = handle.header.to_dict()
            # The job's molecule type wins; without it the basecall model name decides.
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
                    if not math.isnan(candidate_q):
                        read_q = candidate_q
                elif read.query_qualities is not None and len(read.query_qualities):
                    # Mean Phred via error probabilities, the convention Dorado uses for qs.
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
                _modification_tallies(read, modifications, motif_calls, rna=rna)
    except (OSError, ValueError) as exc:
        raise OntReadReportError(f"reads BAM could not be read: {exc}") from exc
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
    if q_read_count > 0:
        unweighted_mean_qscore = round(_qscore_from_error_probability(unweighted_error_sum / q_read_count), 3)
        if weighted_base_count > 0:
            mean_qscore = round(_qscore_from_error_probability(weighted_error_sum / weighted_base_count), 3)
        else:
            mean_qscore = unweighted_mean_qscore
    else:
        mean_qscore = None
        unweighted_mean_qscore = None
    source_sha = artifact.get("sha256")
    normalized_sha = str(source_sha).strip().lower() if isinstance(source_sha, str) and source_sha.strip() else None
    source_artifact = {key: artifact.get(key) for key in _SOURCE_ARTIFACT_KEYS}
    if normalized_sha is not None:
        source_artifact["sha256"] = normalized_sha
    return {
        "schema": REPORT_SCHEMA,
        "report_version": REPORT_VERSION,
        "source_bam_sha256": normalized_sha,
        "source_artifact": source_artifact,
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
            # How these tallies are made, so they are not read as modkit's per-site estimates.
            "method": {
                "source": "read MM/ML tags",
                "population": "primary reads",
                "denominator": "called bases of the modified base type",
                "filter": "none",
            },
            "by_code": [
                {"code": key, **value,
                 "modified_fraction": round(value["modified_sites"] / value["called_sites"], 6) if value["called_sites"] else 0.0}
                for key, value in sorted(modifications.items())
            ],
            # Dam (6mA@GATC) and Dcm (5mC@CCWGG) status is read at its motif:
            # whole-read fractions dilute a fully methylated GATC set to ~1%.
            "by_motif": [
                {"code": key.split("@")[0], "motif": key.split("@")[1], **value,
                 "modified_fraction": round(value["modified_sites"] / value["called_sites"], 6) if value["called_sites"] else 0.0}
                for key, value in sorted(motif_calls.items())
            ],
        },
        "programs": programs,
        "read_groups": read_groups,
    }


def _read_json_nofollow(path: Path) -> dict[str, Any] | None:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > MAX_PRECOMPUTED_REPORT_BYTES:
            return None
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            payload = json.loads(handle.read().decode("utf-8"))
        return payload if isinstance(payload, dict) else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None
    finally:
        if fd >= 0:
            os.close(fd)


def _validate_persisted_report(
    document: Any,
    *,
    expected_bam_sha256: str,
    molecule_type: str | None = None,
) -> dict[str, Any] | None:
    if not isinstance(document, dict):
        return None
    if document.get("schema") != REPORT_SCHEMA:
        return None
    if document.get("report_version") != REPORT_VERSION:
        return None
    if document.get("truncated_at_reads") is not None:
        return None
    if document.get("qscore_method") != QSCORE_METHOD:
        return None
    source_artifact = document.get("source_artifact")
    if not isinstance(source_artifact, dict):
        return None
    artifact_sha = str(source_artifact.get("sha256") or "").strip().lower()
    top_sha = str(document.get("source_bam_sha256") or "").strip().lower()
    if artifact_sha != expected_bam_sha256:
        return None
    if top_sha and top_sha != expected_bam_sha256:
        return None
    if molecule_type:
        if str(document.get("molecule_type") or "").strip().lower() != molecule_type.strip().lower():
            return None
    if not isinstance(document.get("reads"), int):
        return None
    if not isinstance(document.get("alignment"), dict) or not isinstance(document.get("modifications"), dict):
        return None
    if not isinstance(document.get("read_length_histogram"), dict):
        return None
    return document


def _overlay_artifact(report: dict[str, Any], artifact: dict[str, Any], bam_sha256: str) -> dict[str, Any]:
    merged = dict(report)
    merged.pop("quick_squiggle", None)
    merged["source_bam_sha256"] = bam_sha256
    source_artifact = {key: artifact.get(key) for key in _SOURCE_ARTIFACT_KEYS}
    source_artifact["sha256"] = bam_sha256
    merged["source_artifact"] = source_artifact
    return merged


def _cache_file_path(cache_dir: Path, *, bam_sha256: str, molecule_type: str | None) -> Path:
    if not _SHA256_RE.fullmatch(bam_sha256):
        raise OntReadReportError("BAM sha256 identity is invalid")
    normalized_molecule = (molecule_type or "").strip().lower()
    mol_key = normalized_molecule if normalized_molecule in {"dna", "rna"} else "auto"
    return cache_dir / f"v{REPORT_VERSION}_{bam_sha256}_{mol_key}.json"


def _write_immutable_cache(cache_path: Path, report: dict[str, Any], bam_sha256: str) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    storable = dict(report)
    storable.pop("quick_squiggle", None)
    storable["source_bam_sha256"] = bam_sha256
    source_artifact = dict(storable.get("source_artifact") or {})
    source_artifact["artifact_id"] = None
    source_artifact["url"] = None
    source_artifact["sha256"] = bam_sha256
    storable["source_artifact"] = {key: source_artifact.get(key) for key in _SOURCE_ARTIFACT_KEYS}
    encoded = json.dumps(storable, sort_keys=True, separators=(",", ":")) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=cache_path.parent,
            prefix=f".{cache_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o444)
        os.replace(tmp_path, cache_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def load_or_build_read_report(
    bam_path: Path,
    *,
    artifact: dict[str, Any],
    molecule_type: str | None = None,
    precomputed_paths: Sequence[Path] = (),
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    """Load a SHA-256-verified precomputed or cached report, or compute and cache once."""
    raw_sha = str(artifact.get("sha256") or "").strip().lower()
    bam_sha256 = raw_sha if _SHA256_RE.fullmatch(raw_sha) else sha256_file(bam_path)
    effective_artifact = {**artifact, "sha256": bam_sha256}
    normalized_molecule = str(molecule_type).strip().lower() if molecule_type else None

    seen_paths: set[str] = set()
    for candidate in precomputed_paths:
        key = str(candidate)
        if key in seen_paths:
            continue
        seen_paths.add(key)
        document = _read_json_nofollow(candidate)
        validated = _validate_persisted_report(
            document,
            expected_bam_sha256=bam_sha256,
            molecule_type=normalized_molecule,
        )
        if validated is not None:
            return _overlay_artifact(validated, effective_artifact, bam_sha256)

    resolved_cache_dir = cache_dir if cache_dir is not None else (paths.get_analysis_cache_dir() / "ont_read_reports")
    cache_path = _cache_file_path(resolved_cache_dir, bam_sha256=bam_sha256, molecule_type=normalized_molecule)
    cached_doc = _read_json_nofollow(cache_path)
    validated_cache = _validate_persisted_report(
        cached_doc,
        expected_bam_sha256=bam_sha256,
        molecule_type=normalized_molecule,
    )
    if validated_cache is not None:
        return _overlay_artifact(validated_cache, effective_artifact, bam_sha256)

    report = build_read_report(bam_path, artifact=effective_artifact, molecule_type=normalized_molecule)
    try:
        _write_immutable_cache(cache_path, report, bam_sha256)
    except OSError as exc:
        logger.warning("Could not persist ONT read report cache %s: %s", cache_path, exc)
    return report


def select_reads_bam(artifacts: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Prefer the aligned BAM, then raw calls; skip BAM indexes and dimer subsets."""
    present = [
        item for item in artifacts
        if item.get("state") == "present" and str(item.get("filename") or item.get("relative_path") or "").endswith(".bam")
        and "dimer" not in str(item.get("relative_path") or item.get("filename") or "")
    ]
    # Native publication labels every .bam "alignment_bam"; the aligned reads live under align/.
    for item in present:
        if str(item.get("relative_path") or "").startswith("align/"):
            return item
    for kind in _BAM_KINDS:
        for item in present:
            if item.get("kind") == kind:
                return item
    return present[0] if present else None
