"""Unified Tier-2 content-addressed gzipped blob store under $BMS_DATA_DIR/blobs/sha256.

Layout:
    $BMS_DATA_DIR/blobs/sha256/<aa>/<sha256>.<ext>.gz

Invariants:
- SHA-256 is computed over the uncompressed canonical payload bytes.
- Writes are atomic (temp file in target shard directory -> chmod 0o600 -> os.replace).
- Reads refuse symlinks, decompress gzip, and verify SHA-256 (fail closed on tamper/corruption).
- Structured blob references use ``BLOB_REF_KEY = '__bms_blob_ref__'`` so JSON columns
  remain compact and self-describing while supporting transparent hydration.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from typing import Any
import zlib

from services.storage_paths import get_data_dir

BLOB_REF_KEY = "__bms_blob_ref__"
DEFAULT_COMPACT_THRESHOLD_BYTES = 16_384
DEFAULT_GC_GRACE_SECONDS = 604_800  # 7 days

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_EXT_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
_BLOB_FILENAME_RE = re.compile(r"^([0-9a-f]{64})\.([a-z0-9][a-z0-9._-]{0,31})\.gz$")


def is_sha256_hex(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.fullmatch(value))


def _sanitize_ext(ext: str) -> str:
    cleaned = str(ext or "").strip().lstrip(".").lower()
    if cleaned.endswith(".gz"):
        cleaned = cleaned[:-3]
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned or not _EXT_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid blob extension: {ext!r}")
    return cleaned


def is_blob_ref(value: Any) -> bool:
    """Return True if ``value`` is a valid Tier-2 storage blob reference dict."""
    return (
        isinstance(value, Mapping)
        and value.get(BLOB_REF_KEY) is True
        and is_sha256_hex(value.get("sha256"))
    )


def canonical_json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def blob_store_root(data_dir: str | Path | None = None) -> Path:
    return get_data_dir(data_dir) / "blobs" / "sha256"


def blob_rel_path(sha256: str, *, ext: str = "json") -> str:
    if not is_sha256_hex(sha256):
        raise ValueError(f"Invalid content-addressed blob digest: {sha256!r}")
    safe_ext = _sanitize_ext(ext)
    return f"blobs/sha256/{sha256[:2]}/{sha256}.{safe_ext}.gz"


def blob_path(
    sha256: str,
    *,
    ext: str = "json",
    data_dir: str | Path | None = None,
) -> Path:
    if not is_sha256_hex(sha256):
        raise ValueError(f"Invalid content-addressed blob digest: {sha256!r}")
    safe_ext = _sanitize_ext(ext)
    return blob_store_root(data_dir) / sha256[:2] / f"{sha256}.{safe_ext}.gz"


_BLOB_REL_PATH_RE = re.compile(r"^blobs/sha256/([0-9a-f]{2})/([0-9a-f]{64})\.([a-z0-9][a-z0-9._-]{0,31})\.gz$")


def _resolve_ref_args(
    ref_or_sha256: Mapping[str, Any] | str,
    *,
    default_ext: str,
) -> tuple[str, str]:
    if isinstance(ref_or_sha256, Mapping):
        if not is_blob_ref(ref_or_sha256):
            raise ValueError("Invalid blob reference object")
        sha = str(ref_or_sha256["sha256"])
        ext = _sanitize_ext(str(ref_or_sha256.get("ext") or default_ext))
        return sha, ext
    if isinstance(ref_or_sha256, str):
        raw = ref_or_sha256.strip()
        if is_sha256_hex(raw):
            return raw, _sanitize_ext(default_ext)
        rel_match = _BLOB_REL_PATH_RE.fullmatch(raw)
        if rel_match is not None and rel_match.group(1) == rel_match.group(2)[:2]:
            return rel_match.group(2), _sanitize_ext(rel_match.group(3))
    raise ValueError(f"Invalid content-addressed blob digest: {ref_or_sha256!r}")


def store_blob_bytes(
    data: bytes,
    *,
    ext: str = "bin",
    kind: str = "bytes",
    data_dir: str | Path | None = None,
    summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Atomically persist gzipped bytes content-addressed by uncompressed SHA-256."""
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("store_blob_bytes requires bytes")
    raw = bytes(data)
    safe_ext = _sanitize_ext(ext)
    digest = hashlib.sha256(raw).hexdigest()
    dest = blob_path(digest, ext=safe_ext, data_dir=data_dir)
    rel = blob_rel_path(digest, ext=safe_ext)

    compressed_size: int | None = None
    if dest.is_symlink():
        raise ValueError("Refusing symlink in content-addressed blob store")
    if dest.is_file():
        try:
            st_size = dest.stat().st_size
            if st_size > 0:
                compressed_size = st_size
        except OSError:
            compressed_size = None

    if compressed_size is None:
        compressed = gzip.compress(raw, compresslevel=6, mtime=0)
        compressed_size = len(compressed)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{digest[:12]}-", dir=dest.parent)
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(compressed)
                handle.flush()
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, dest)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    ref: dict[str, Any] = {
        BLOB_REF_KEY: True,
        "sha256": digest,
        "ext": safe_ext,
        "encoding": "gzip",
        "kind": kind,
        "size_bytes": len(raw),
        "compressed_bytes": compressed_size,
        "rel_path": rel,
    }
    if summary is not None:
        ref["summary"] = dict(summary)
    return ref


def load_blob_bytes(
    ref_or_sha256: Mapping[str, Any] | str,
    *,
    ext: str = "bin",
    data_dir: str | Path | None = None,
) -> bytes:
    """Load, decompress, and SHA-256-verify a content-addressed blob."""
    digest, safe_ext = _resolve_ref_args(ref_or_sha256, default_ext=ext)
    path = blob_path(digest, ext=safe_ext, data_dir=data_dir)
    if path.is_symlink():
        raise ValueError("Refusing symlink in content-addressed blob store")
    if not path.is_file():
        raise FileNotFoundError(f"Content-addressed blob not found: {digest}.{safe_ext}.gz")
    compressed = path.read_bytes()
    try:
        raw = gzip.decompress(compressed)
    except (gzip.BadGzipFile, OSError, EOFError, zlib.error) as exc:
        raise ValueError("Content-addressed blob digest mismatch (corrupt gzip stream)") from exc
    actual = hashlib.sha256(raw).hexdigest()
    if actual != digest:
        raise ValueError(f"Content-addressed blob digest mismatch: expected {digest}, got {actual}")
    return raw


def store_blob_json(
    payload: Any,
    *,
    ext: str = "json",
    data_dir: str | Path | None = None,
    summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist a JSON-serializable payload as a gzipped content-addressed blob."""
    raw = canonical_json_bytes(payload)
    return store_blob_bytes(raw, ext=ext, kind="json", data_dir=data_dir, summary=summary)


def load_blob_json(
    ref_or_sha256: Mapping[str, Any] | str,
    *,
    ext: str = "json",
    data_dir: str | Path | None = None,
) -> Any:
    """Load and SHA-256-verify a JSON blob."""
    raw = load_blob_bytes(ref_or_sha256, ext=ext, data_dir=data_dir)
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Content-addressed JSON blob is malformed") from exc


def store_blob_text(
    text: str,
    *,
    ext: str = "txt",
    data_dir: str | Path | None = None,
    summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist UTF-8 text (e.g. A3M alignments) as a gzipped content-addressed blob."""
    if not isinstance(text, str):
        raise TypeError("store_blob_text requires str")
    raw = text.encode("utf-8")
    return store_blob_bytes(raw, ext=ext, kind="text", data_dir=data_dir, summary=summary)


def load_blob_text(
    ref_or_sha256: Mapping[str, Any] | str,
    *,
    ext: str = "txt",
    data_dir: str | Path | None = None,
) -> str:
    """Load and SHA-256-verify a UTF-8 text blob."""
    raw = load_blob_bytes(ref_or_sha256, ext=ext, data_dir=data_dir)
    return raw.decode("utf-8")


def compact_large_value(
    value: Any,
    threshold_bytes: int = DEFAULT_COMPACT_THRESHOLD_BYTES,
    *,
    ext: str | None = None,
    data_dir: str | Path | None = None,
    summary: Mapping[str, Any] | None = None,
) -> Any:
    """Externalize ``value`` to a Tier-2 blob ref if its serialized size exceeds ``threshold_bytes``.

    Small values, ``None``, and existing blob references are returned unchanged.
    """
    if value is None or is_blob_ref(value):
        return value
    if isinstance(value, str):
        raw = value.encode("utf-8")
        if len(raw) <= threshold_bytes:
            return value
        return store_blob_text(value, ext=ext or "txt", data_dir=data_dir, summary=summary)
    raw = canonical_json_bytes(value)
    if len(raw) <= threshold_bytes:
        return value
    return store_blob_json(value, ext=ext or "json", data_dir=data_dir, summary=summary)


def hydrate_if_blob_ref(
    value: Any,
    *,
    data_dir: str | Path | None = None,
) -> Any:
    """Transparently hydrate ``value`` if it is a Tier-2 blob ref; otherwise return unchanged."""
    if not is_blob_ref(value):
        return value
    kind = value.get("kind")
    ext = str(value.get("ext") or "json")
    if kind == "text" or (kind is None and ext != "json"):
        return load_blob_text(value, ext=ext, data_dir=data_dir)
    if kind == "bytes":
        return load_blob_bytes(value, ext=ext, data_dir=data_dir)
    return load_blob_json(value, ext=ext, data_dir=data_dir)


_SHA256_EXTRACT_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])")
_DYNAMIC_SKIP_TYPE_TOKENS = ("INT", "REAL", "FLOA", "DOUB", "NUM", "BOOL", "DATE", "TIME")
_MAX_TRANSITIVE_BLOB_BYTES = 64 * 1024 * 1024
_MAX_TRANSITIVE_ARTIFACT_BYTES = 4 * 1024 * 1024
_LEGACY_MANIFEST_NAMESPACES = (
    "manifest-store",
    "provenance-store",
    "native-generation-manifests",
)

# Complete audited catalog of core biomodstack.db tables/columns that can store
# __bms_blob_ref__ dicts, bare 64-hex blob digests, or blobs/sha256/... paths.
CORE_DB_BLOB_SCAN_COLUMNS: dict[str, tuple[str, ...]] = {
    "jobs": (
        "params",
        "provenance",
        "selected_loop_scope",
        "saved_selection_sets",
        "msa_sequences",
        "msa_manifest_path",
        "source_selection_manifest_path",
        "completed_stages",
        "stage_outputs",
        "awaiting_payload",
        "decision_history",
        "output_dir",
        "child_output_dir",
        "execution_bundle_sha256",
    ),
    "designs": (
        "residue_plddt",
        "confidence_metrics",
        "provenance",
        "pae_matrix",
        "chain_metrics",
        "stability_data",
        "review_artifact_manifest",
        "review_role_map",
        "selected_loop_scope",
        "rfa_loop_metrics",
        "rfa_hotspot_metrics",
        "ppiflow_loop_metrics",
        "developability_flags",
        "frustration_residues",
        "metric_provenance",
        "metric_completeness",
        "pdb_path",
        "json_path",
        "source_pdb_path",
        "aligned_error_path",
        "antifold_logits_path",
        "frustration_csv_path",
    ),
    "job_artifacts": ("sha256", "storage_path", "logical_path", "provenance"),
    "execution_targets": ("provider_metadata", "capabilities", "pricing"),
    "conformational_mapping_records": ("payload_json", "content_sha256"),
    "conformational_mapping_requests": (
        "request_json",
        "coordinate_plan_json",
        "progress_json",
        "failure_receipt_json",
        "request_sha256",
        "coordinate_plan_sha256",
    ),
    "conformational_mapping_artifacts": (
        "storage_path",
        "relative_path",
        "content_sha256",
        "metadata_json",
    ),
    "conformational_mapping_sources": (
        "storage_root",
        "relative_path",
        "content_sha256",
        "metadata_json",
    ),
    "conformational_mapping_landscape_rows": ("provenance_json",),
    "conformational_mapping_state_landscape_analysis_headers": (
        "reference_backend_coordinates_json",
        "content_sha256",
    ),
    "conformational_mapping_state_landscape_analysis_rows": (
        "metrics_json",
        "availability_json",
    ),
    "analysis_runs": ("params_json", "summary_json", "result_inline_json", "artifact_manifest"),
    "project_job_cards": (
        "editor_state",
        "submission_payload",
        "settings_summary",
        "execution_policy",
    ),
    "project_job_card_dispatch_claims": ("response_json",),
    "external_result_imports": (
        "source_path",
        "normalized_manifest_path",
        "provider_metadata",
        "run_metadata_sha256",
        "archive_sha256",
    ),
    "viewer_snapshots": ("snapshot_json", "snapshot_sha256"),
    "job_metrics": ("summary_json", "value_text"),
    "design_metrics": ("value_text",),
    "user_templates": ("params",),
    "user_template_revisions": ("snapshot",),
    "input_files": ("directory", "filename"),
    "scientific_artifact_receipts": ("relative_path", "content_sha256", "source_receipts_json"),
    "scientific_payload_migrations": ("source_sha256", "artifact_sha256"),
    "approved_ngs_comparison_panels": ("manifest_path", "snapshot_sha256", "provenance"),
    "ngs_reference_set_manifests": ("manifest_path", "manifest_sha256", "manifest_json"),
    "md_runs": ("normalized_request", "request_sha256"),
    "md_events": ("payload",),
    "md_checkpoints": ("relative_path", "sha256"),
    "md_attempt_segments": ("launch_identity",),
    "md_replica_runs": ("failure",),
    "ont_instrument_runs": (
        "output_directories",
        "output_files",
        "last_minknow_payload",
        "terminal_artifact_manifest",
        "terminal_artifact_manifest_sha256",
    ),
    "ont_raw_signal_representations": (
        "artifact_manifest",
        "manifest_sha256",
        "validation_receipts",
    ),
}

# Complete audited catalog of experiments.db tables/columns (all 13 compacted
# JSON tables plus artifacts, artifact_blobs, lineage/revision/receipt tables).
EXPERIMENTS_DB_BLOB_SCAN_COLUMNS: dict[str, tuple[str, ...]] = {
    "workflow_setup_contexts": ("capability_contract_json", "draft_json"),
    "idempotency_claims": ("response_json",),
    "workflow_drafts": ("canonical_payload",),
    "revisions": ("canonical_payload", "provenance_json"),
    "workflow_plan_authority": ("capability_contract_json",),
    "workflow_preparations": (
        "normalized_request_json",
        "scheduler_payload_json",
        "validation_receipt_json",
    ),
    "run_events": ("payload_json",),
    "run_attempts": (
        "external_binding_receipt_json",
        "runtime_identity_json",
        "terminal_receipt_json",
    ),
    "validations": ("receipt_json", "artifact_blob_sha256"),
    "dispatch_outbox": ("payload_json", "acknowledgement_json"),
    "launch_contexts": ("binding_receipt_json",),
    "domain_adapter_receipts": ("receipt_json",),
    "audit_events": ("payload_json",),
    "artifacts": ("blob_sha256", "provenance_json"),
    "artifact_blobs": ("sha256", "storage_key"),
    "dataset_revision_members": ("value_json", "content_sha256"),
    "external_entity_receipts": ("acknowledgement_json", "content_digest"),
    "lineage_edges": ("metadata_json",),
    "operational_receipts": ("receipt_json",),
    "research_records": ("body", "source_receipt_ids_json"),
    "revision_edges": ("metadata_json",),
    "workflow_revision_nodes": ("node_json",),
    "workflow_revision_edges": ("edge_json",),
}


def extract_sha256_digests_from_text(value: Any) -> set[str]:
    """Extract all canonical lowercase 64-hex SHA-256 digests from ``value``."""
    if value is None:
        return set()
    if isinstance(value, (bytes, bytearray, memoryview)):
        text = bytes(value).decode("utf-8", errors="ignore")
    elif isinstance(value, Mapping):
        text = json.dumps(value, separators=(",", ":"), default=str)
    else:
        text = str(value)
    return {match.lower() for match in _SHA256_EXTRACT_RE.findall(text)}


def _quote_ident(name: str) -> str:
    return chr(34) + str(name).replace(chr(34), chr(34) * 2) + chr(34)


def _is_text_like_sqlite_type(col_type: str) -> bool:
    upper = str(col_type or "").strip().upper()
    if not upper:
        return True
    if any(tok in upper for tok in ("TEXT", "CHAR", "CLOB", "JSON", "BLOB", "STR")):
        return True
    return not any(tok in upper for tok in _DYNAMIC_SKIP_TYPE_TOKENS)


def collect_sqlite_referenced_blob_digests(
    conn: sqlite3.Connection,
    scan_columns: Mapping[str, Iterable[str]],
    *,
    include_dynamic_fallback: bool = True,
) -> set[str]:
    """Scan every catalogued column (plus dynamic safety-net) in a SQLite connection."""
    digests: set[str] = set()
    tables = {
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    scanned_by_table: dict[str, set[str]] = {}
    for table, cols in scan_columns.items():
        if table not in tables:
            continue
        table_q = _quote_ident(table)
        existing = {
            str(r[1]) for r in conn.execute(f"PRAGMA table_info({table_q})").fetchall()
        }
        active_cols = [c for c in cols if c in existing]
        if not active_cols:
            continue
        scanned_by_table.setdefault(table, set()).update(active_cols)
        select_sql = ", ".join(_quote_ident(c) for c in active_cols)
        where_sql = " OR ".join(f"{_quote_ident(c)} IS NOT NULL" for c in active_cols)
        for row in conn.execute(f"SELECT {select_sql} FROM {table_q} WHERE {where_sql}"):
            for val in row:
                if val is not None:
                    digests.update(extract_sha256_digests_from_text(val))

    if include_dynamic_fallback:
        blob_marker = f"%{BLOB_REF_KEY}%"
        path_marker = "%blobs/sha256/%"
        for table in sorted(tables):
            table_q = _quote_ident(table)
            already = scanned_by_table.get(table, set())
            for row_info in conn.execute(f"PRAGMA table_info({table_q})").fetchall():
                col_name = str(row_info[1])
                col_type = str(row_info[2] or "")
                if col_name in already or not _is_text_like_sqlite_type(col_type):
                    continue
                col_q = _quote_ident(col_name)
                sql = (
                    f"SELECT {col_q} FROM {table_q} "
                    f"WHERE {col_q} IS NOT NULL AND ("
                    f"CAST({col_q} AS TEXT) LIKE ? OR CAST({col_q} AS TEXT) LIKE ?)"
                )
                for (val,) in conn.execute(sql, (blob_marker, path_marker)):
                    if val is not None:
                        digests.update(extract_sha256_digests_from_text(val))

    return digests


def expand_transitive_blob_references(
    referenced_sha256s: Iterable[str],
    *,
    data_dir: str | Path | None = None,
    max_blob_bytes: int = _MAX_TRANSITIVE_BLOB_BYTES,
) -> set[str]:
    """Follow nested blob refs / blobs/sha256/ paths inside referenced JSON blobs."""
    base = get_data_dir(data_dir)
    known: set[str] = set()
    for item in referenced_sha256s:
        known.update(extract_sha256_digests_from_text(item))
    queue = list(known)

    while queue:
        digest = queue.pop()
        candidates: list[tuple[Path, bool, int]] = [
            (base / "blobs" / "sha256" / digest[:2] / f"{digest}.json.gz", True, max_blob_bytes),
        ]
        for ns in _LEGACY_MANIFEST_NAMESPACES:
            candidates.append((
                base / "remote-execution" / ns / "v1" / digest[:2] / f"{digest}.json",
                False,
                max_blob_bytes,
            ))
        exp_art = base / "experiment-artifacts" / "sha256" / digest[:2] / digest
        candidates.append((exp_art, False, min(max_blob_bytes, _MAX_TRANSITIVE_ARTIFACT_BYTES)))
        for candidate, is_gzip, size_cap in candidates:
            if candidate.is_symlink() or not candidate.is_file():
                continue
            try:
                if not is_gzip and candidate.stat().st_size > size_cap:
                    continue
                raw_bytes = candidate.read_bytes()
                if is_gzip:
                    raw_bytes = gzip.decompress(raw_bytes)
                if len(raw_bytes) > size_cap:
                    continue
                if candidate == exp_art:
                    stripped = raw_bytes.lstrip()
                    if not stripped or stripped[:1] not in (b"{", b"["):
                        continue
                text_payload = raw_bytes.decode("utf-8", errors="ignore")
            except (OSError, gzip.BadGzipFile, EOFError, zlib.error):
                continue
            for nested in extract_sha256_digests_from_text(text_payload):
                if nested not in known:
                    known.add(nested)
                    queue.append(nested)

    return known


def _scan_sqlite_db_file(
    db_path: Path,
    scan_columns: Mapping[str, Iterable[str]],
    *,
    label: str,
    include_dynamic_fallback: bool = True,
) -> set[str]:
    if db_path.is_symlink() and not db_path.exists():
        raise FileNotFoundError(f"Broken {label} database symlink: {db_path}")
    if not db_path.exists():
        return set()
    if not db_path.is_file():
        raise OSError(f"{label} database path is not a regular file: {db_path}")
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        return collect_sqlite_referenced_blob_digests(
            conn,
            scan_columns,
            include_dynamic_fallback=include_dynamic_fallback,
        )
    finally:
        conn.close()


def collect_referenced_blob_digests(
    data_dir: str | Path | None = None,
    *,
    core_db_path: str | Path | None = None,
    experiments_db_path: str | Path | None = None,
    include_transitive: bool = True,
    include_dynamic_fallback: bool = True,
) -> set[str]:
    """Collect EVERY referenced SHA-256 blob digest across biomodstack.db and experiments.db.

    Fails closed (raises) if an existing database file cannot be opened or queried,
    so unreadable state can never trigger destructive garbage collection.
    """
    base = get_data_dir(data_dir)
    core_path = (
        Path(core_db_path).expanduser().resolve()
        if core_db_path is not None
        else (base / "biomodstack.db")
    )
    exp_path = (
        Path(experiments_db_path).expanduser().resolve()
        if experiments_db_path is not None
        else (base / "experiments.db")
    )

    combined_catalog: dict[str, tuple[str, ...]] = dict(CORE_DB_BLOB_SCAN_COLUMNS)
    for tbl, cols in EXPERIMENTS_DB_BLOB_SCAN_COLUMNS.items():
        if tbl in combined_catalog:
            combined_catalog[tbl] = tuple(dict.fromkeys((*combined_catalog[tbl], *cols)))
        else:
            combined_catalog[tbl] = cols

    digests: set[str] = set()
    digests.update(
        _scan_sqlite_db_file(
            core_path,
            combined_catalog,
            label="core",
            include_dynamic_fallback=include_dynamic_fallback,
        )
    )
    if exp_path != core_path:
        digests.update(
            _scan_sqlite_db_file(
                exp_path,
                EXPERIMENTS_DB_BLOB_SCAN_COLUMNS,
                label="experiments",
                include_dynamic_fallback=include_dynamic_fallback,
            )
        )
    for aux_name in ("molbio.db", "molbio_ngs.db"):
        aux_path = base / aux_name
        if aux_path != core_path and aux_path != exp_path and aux_path.exists():
            digests.update(
                _scan_sqlite_db_file(
                    aux_path,
                    {},
                    label=aux_name,
                    include_dynamic_fallback=True,
                )
            )

    if include_transitive and digests:
        digests = expand_transitive_blob_references(digests, data_dir=base)
    return digests


def gc_unreferenced_blobs(
    referenced_sha256s: Iterable[str] | None = None,
    grace_seconds: int = DEFAULT_GC_GRACE_SECONDS,
    dry_run: bool = True,
    *,
    data_dir: str | Path | None = None,
    now: float | None = None,
    core_db_path: str | Path | None = None,
    experiments_db_path: str | Path | None = None,
    scan_databases: bool = True,
    include_transitive: bool = True,
) -> dict[str, Any]:
    """Identify (and when ``dry_run=False``, delete) unreferenced blobs older than ``grace_seconds``.

    Blobs modified within ``grace_seconds`` of ``now`` are always protected so
    in-flight job submissions cannot have newly written blobs reaped before commit.
    When ``referenced_sha256s`` is None or ``scan_databases=True``, both
    ``biomodstack.db`` and ``experiments.db`` under ``data_dir`` are scanned
    automatically so zero live data in either database can ever be GC'd.
    """
    base = get_data_dir(data_dir)
    root = blob_store_root(base)
    referenced: set[str] = set()
    if referenced_sha256s is not None:
        for item in referenced_sha256s:
            if isinstance(item, Mapping) and is_blob_ref(item):
                referenced.add(str(item["sha256"]).strip().lower())
            elif isinstance(item, str):
                raw = item.strip()
                if is_sha256_hex(raw.lower()):
                    referenced.add(raw.lower())
                else:
                    referenced.update(extract_sha256_digests_from_text(raw))
    if referenced_sha256s is None or scan_databases:
        referenced.update(
            collect_referenced_blob_digests(
                data_dir=base,
                core_db_path=core_db_path,
                experiments_db_path=experiments_db_path,
                include_transitive=False,
            )
        )
    if include_transitive and referenced:
        referenced = expand_transitive_blob_references(referenced, data_dir=base)

    current_time = time.time() if now is None else float(now)
    cutoff = current_time - max(0, int(grace_seconds))

    scanned_files = 0
    scanned_bytes = 0
    referenced_files = 0
    grace_protected_files = 0
    candidate_files = 0
    candidate_bytes = 0
    deleted_files = 0
    deleted_bytes = 0
    candidates: list[str] = []

    if root.is_dir():
        for shard_dir in sorted(root.iterdir()):
            if shard_dir.is_symlink() or not shard_dir.is_dir():
                continue
            for entry in sorted(shard_dir.iterdir()):
                if entry.name.startswith(".") or entry.is_symlink() or not entry.is_file():
                    continue
                match = _BLOB_FILENAME_RE.fullmatch(entry.name)
                if match is None:
                    continue
                digest = match.group(1).lower()
                if shard_dir.name.lower() != digest[:2]:
                    continue
                try:
                    st = entry.stat()
                except OSError:
                    continue
                scanned_files += 1
                scanned_bytes += st.st_size
                if digest in referenced:
                    referenced_files += 1
                    continue
                if st.st_mtime > cutoff:
                    grace_protected_files += 1
                    continue
                candidate_files += 1
                candidate_bytes += st.st_size
                rel = f"blobs/sha256/{shard_dir.name}/{entry.name}"
                candidates.append(rel)
                if not dry_run:
                    try:
                        entry.unlink()
                        deleted_files += 1
                        deleted_bytes += st.st_size
                    except OSError:
                        pass
            if not dry_run:
                try:
                    if not any(shard_dir.iterdir()):
                        shard_dir.rmdir()
                except OSError:
                    pass

    return {
        "dry_run": bool(dry_run),
        "grace_seconds": int(grace_seconds),
        "scanned_files": scanned_files,
        "scanned_bytes": scanned_bytes,
        "referenced_files": referenced_files,
        "grace_protected_files": grace_protected_files,
        "candidate_files": candidate_files,
        "candidate_bytes": candidate_bytes,
        "deleted_files": deleted_files,
        "deleted_bytes": deleted_bytes,
        "candidates": candidates,
    }
