"""Read-level report for any ONT job that published a reads BAM.

Delegates BAM scanning and MM/ML modification accounting to the single shared
implementation in scripts/build_ont_read_report.py so CLI and API outputs stay
bit-for-bit aligned.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

import paths

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts import build_ont_read_report as _core

logger = logging.getLogger(__name__)

REPORT_SCHEMA = _core.REPORT_SCHEMA
REPORT_VERSION = _core.REPORT_VERSION
QSCORE_METHOD = _core.QSCORE_METHOD
POLY_A_BIN_NT = _core.POLY_A_BIN_NT
REFERENCE_LIST_LIMIT = _core.REFERENCE_LIST_LIMIT
HISTOGRAM_BINS = _core.HISTOGRAM_BINS
MOD_PROBABILITY_THRESHOLD = _core.MOD_PROBABILITY_THRESHOLD
MOD_CODE_NAMES = _core.MOD_CODE_NAMES
RNA_MOD_CODE_NAMES = _core.RNA_MOD_CODE_NAMES
MAX_PRECOMPUTED_REPORT_BYTES = 16 * 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_BAM_KINDS = ("alignment_bam", "basecall_bam", "calls_bam")
_SOURCE_ARTIFACT_KEYS = ("artifact_id", "kind", "filename", "sha256", "size_bytes", "url")
_INTERNAL_DIMER_KINDS = frozenset({
    "dimer_alignment_bam",
    "dimer_single_ref_alignment_bam",
})
_INTERNAL_DIMER_PREFIXES = ("multimer_qc/", "qc/dimer/")
_INTERNAL_DIMER_EXACT_NAMES = frozenset({"dimer_reads.bam"})


class OntReadReportError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    return _core._sha256_file(path)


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
        import pysam  # noqa: F401
    except ImportError as exc:  # pragma: no cover - pinned dependency
        raise OntReadReportError("pysam is unavailable") from exc
    source_sha = artifact.get("sha256")
    normalized_sha = str(source_sha).strip().lower() if isinstance(source_sha, str) and source_sha.strip() else None
    valid_sha = normalized_sha if (normalized_sha and _SHA256_RE.fullmatch(normalized_sha)) else None
    try:
        report = _core.build_report_from_bam(
            bam_path,
            bam_sha256=valid_sha,
            artifact_kind=str(artifact.get("kind") or "alignment_bam"),
            molecule_type=molecule_type,
            backend="pysam",
            compute_sha256_if_missing=False,
        )
    except (OSError, ValueError) as exc:
        raise OntReadReportError(f"reads BAM could not be read: {exc}") from exc
    source_artifact = {key: artifact.get(key) for key in _SOURCE_ARTIFACT_KEYS}
    if normalized_sha is not None:
        source_artifact["sha256"] = normalized_sha
    report["source_bam_sha256"] = normalized_sha
    report["source_artifact"] = source_artifact
    return report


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


def _is_internal_dimer_bam(item: dict[str, Any]) -> bool:
    kind = str(item.get("kind") or "").strip().lower()
    if kind in _INTERNAL_DIMER_KINDS:
        return True
    rel = str(item.get("relative_path") or "").strip().replace("\\", "/").lstrip("/")
    rel_lower = rel.lower()
    for prefix in _INTERNAL_DIMER_PREFIXES:
        if rel_lower.startswith(prefix) or f"/{prefix}" in rel_lower:
            return True
    filename = str(item.get("filename") or (Path(rel).name if rel else "")).strip().lower()
    if filename.startswith("dimer_candidates.") or filename in _INTERNAL_DIMER_EXACT_NAMES:
        return True
    return False


def select_reads_bam(artifacts: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Prefer the aligned BAM, then raw calls; skip BAM indexes and internal dimer subsets."""
    present = [
        item for item in artifacts
        if item.get("state") == "present"
        and str(item.get("filename") or item.get("relative_path") or "").endswith(".bam")
        and not _is_internal_dimer_bam(item)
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
