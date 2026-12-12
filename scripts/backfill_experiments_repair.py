#!/usr/bin/env python3
"""Reversible storage repair backfill CLI for BioModStack experiments.db.

Upgrades experiments.db through Migration 29 (dropping all 58 legacy SQLite
triggers), externalizes oversized JSON payloads across all experiment tables
into the unified Tier-2 gzip blob store ($BMS_DATA_DIR/blobs/sha256/...),
optionally prunes expired idempotency_claims, optionally VACUUMs, and verifies
both PRAGMA integrity_check and portable schema attestation.

Usage:
  Dry-run (default, read-only):
    python scripts/backfill_experiments_repair.py --db /path/to/experiments.db

  Apply with mandatory SQLite backup:
    python scripts/backfill_experiments_repair.py --db /path/to/experiments.db \
        --apply --backup /path/to/experiments.db.pre-repair.bak --vacuum

  Restore backup:
    python scripts/backfill_experiments_repair.py --db /path/to/experiments.db \
        --restore /path/to/experiments.db.pre-repair.bak
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from typing import Any, Sequence
from urllib.parse import quote

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "platform" / "api"
for _path in (str(API_ROOT), str(REPO_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import experiment_migrations  # noqa: E402
from experiment_services import (  # noqa: E402
    EXPERIMENT_COMPACT_THRESHOLD_BYTES,
    _INLINE_PRESERVE_KEYS,
    canonical_json,
    sha256_text,
)
from services import storage_blobs  # noqa: E402
from services.storage_paths import get_data_dir  # noqa: E402

# (table_name, (json_columns...), digest_column_for_first_col_or_none)
# Note: idempotency_claims.response_sha256 is updated to match compacted response_json
# because ExperimentIdempotencyClaim enforces response_sha256 == sha256(response_json)
# and no external table foreign-keys to response_sha256. All other tables preserve
# their original *_sha256 digests so cross-table digest references remain valid and
# verify_experiment_json_digest() transparently validates hydrated digests.
EXPERIMENT_JSON_TABLES: tuple[tuple[str, tuple[str, ...], str | None], ...] = (
    ("workflow_setup_contexts", ("capability_contract_json", "draft_json"), None),
    ("idempotency_claims", ("response_json",), "response_sha256"),
    ("workflow_drafts", ("canonical_payload",), None),
    ("revisions", ("canonical_payload", "provenance_json"), None),
    ("workflow_plan_authority", ("capability_contract_json",), None),
    ("workflow_preparations", ("normalized_request_json", "scheduler_payload_json", "validation_receipt_json"), None),
    ("run_events", ("payload_json",), None),
    ("run_attempts", ("external_binding_receipt_json", "runtime_identity_json", "terminal_receipt_json"), None),
    ("validations", ("receipt_json",), None),
    ("dispatch_outbox", ("payload_json", "acknowledgement_json"), None),
    ("launch_contexts", ("binding_receipt_json",), None),
    ("domain_adapter_receipts", ("receipt_json",), None),
    ("audit_events", ("payload_json",), None),
)


class _BlobSink:
    """Tracks blobs written (apply) or simulated (dry-run) without disk writes on dry-run."""

    def __init__(self, *, apply: bool, data_dir: Path) -> None:
        self.apply = bool(apply)
        self.data_dir = data_dir
        self.seen_blobs: dict[tuple[str, str], int] = {}
        self.store_calls = 0

    def store_value(self, value: Any, *, ext: str) -> dict[str, Any]:
        self.store_calls += 1
        if isinstance(value, str) and ext == "txt":
            raw = value.encode("utf-8")
            kind = "text"
        else:
            raw = storage_blobs.canonical_json_bytes(value)
            kind = "json"
            ext = "json"
        if self.apply:
            if kind == "text":
                ref = storage_blobs.store_blob_text(value, ext=ext, data_dir=self.data_dir)
            else:
                ref = storage_blobs.store_blob_json(value, ext=ext, data_dir=self.data_dir)
            self.seen_blobs[(str(ref["sha256"]), str(ref["ext"]))] = int(ref["compressed_bytes"])
            return ref
        digest = hashlib.sha256(raw).hexdigest()
        key = (digest, ext)
        compressed_len = self.seen_blobs.get(key)
        if compressed_len is None:
            compressed_len = len(gzip.compress(raw, compresslevel=6, mtime=0))
            self.seen_blobs[key] = compressed_len
        return {
            storage_blobs.BLOB_REF_KEY: True,
            "sha256": digest,
            "ext": ext,
            "encoding": "gzip",
            "kind": kind,
            "size_bytes": len(raw),
            "compressed_bytes": compressed_len,
            "rel_path": storage_blobs.blob_rel_path(digest, ext=ext),
        }


def _compact_value_with_sink(
    value: Any,
    *,
    threshold_bytes: int,
    sink: _BlobSink,
) -> Any:
    if value is None or isinstance(value, (bool, int, float)) or storage_blobs.is_blob_ref(value):
        return value
    encoded_len = len(canonical_json(value).encode("utf-8"))
    if encoded_len <= threshold_bytes:
        return value
    if isinstance(value, str):
        return sink.store_value(value, ext="txt")
    if isinstance(value, list):
        if len(value) <= 64 and any(isinstance(item, (dict, list, str)) for item in value):
            compacted_list = [
                _compact_value_with_sink(item, threshold_bytes=threshold_bytes, sink=sink)
                for item in value
            ]
            if len(canonical_json(compacted_list).encode("utf-8")) <= threshold_bytes:
                return compacted_list
        return sink.store_value(value, ext="json")
    if isinstance(value, dict):
        compacted = {
            key: _compact_value_with_sink(child, threshold_bytes=threshold_bytes, sink=sink)
            for key, child in value.items()
        }
        if len(canonical_json(compacted).encode("utf-8")) <= threshold_bytes:
            return compacted
        candidates: list[tuple[int, str]] = []
        for key, child in compacted.items():
            if str(key) in _INLINE_PRESERVE_KEYS or storage_blobs.is_blob_ref(child):
                continue
            if isinstance(child, (dict, list, str)):
                child_size = len(canonical_json(child).encode("utf-8"))
                if child_size > 512:
                    candidates.append((child_size, key))
        candidates.sort(reverse=True)
        for _, key in candidates:
            child = compacted[key]
            compacted[key] = sink.store_value(
                child,
                ext="txt" if isinstance(child, str) else "json",
            )
            if len(canonical_json(compacted).encode("utf-8")) <= threshold_bytes:
                return compacted
        return sink.store_value(value, ext="json")
    return value


def _sqlite_integrity_check(db_path: Path) -> str:
    conn = sqlite3.connect(str(db_path), timeout=30)
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        return str(row[0]) if row else "unknown"
    finally:
        conn.close()


def create_online_backup(db_path: Path, backup_path: Path) -> dict[str, Any]:
    """Create an atomic online SQLite backup and verify its integrity."""
    src = db_path.expanduser().resolve()
    dst = backup_path.expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Database not found: {src}")
    if src == dst:
        raise ValueError("--backup path must differ from --db path")
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=dst.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        src_conn = sqlite3.connect(f"file:{quote(str(src), safe='/')}?mode=ro", uri=True, timeout=30)
        try:
            dst_conn = sqlite3.connect(str(tmp_path), timeout=30)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
        finally:
            src_conn.close()
        integrity = _sqlite_integrity_check(tmp_path)
        if integrity.lower() != "ok":
            raise RuntimeError(f"Backup integrity_check failed: {integrity}")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, dst)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return {
        "db_path": str(src),
        "backup_path": str(dst),
        "backup_bytes": dst.stat().st_size,
        "integrity_check": "ok",
    }


def restore_backup(db_path: Path, backup_path: Path) -> dict[str, Any]:
    """Verify and atomically restore a SQLite backup onto db_path."""
    dst = db_path.expanduser().resolve()
    src = backup_path.expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Backup file not found: {src}")
    integrity = _sqlite_integrity_check(src)
    if integrity.lower() != "ok":
        raise RuntimeError(f"Refusing to restore corrupt backup: {integrity}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".restore", dir=dst.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copy2(src, tmp_path)
        os.replace(tmp_path, dst)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{dst}{suffix}")
            if sidecar.exists():
                sidecar.unlink()
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return {
        "db_path": str(dst),
        "backup_path": str(src),
        "db_bytes": dst.stat().st_size,
        "integrity_check": _sqlite_integrity_check(dst),
    }


def _count_triggers(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'trigger'").fetchone()
    return int(row[0] or 0) if row else 0


def _existing_tables(conn: sqlite3.Connection) -> set[str]:
    return {
        str(r[0])
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def run_backfill(
    db_path: str | Path,
    *,
    data_dir: str | Path | None = None,
    apply: bool = False,
    backup_path: str | Path | None = None,
    threshold_bytes: int = EXPERIMENT_COMPACT_THRESHOLD_BYTES,
    batch_size: int = 250,
    vacuum: bool = False,
    prune_idempotency_ttl_days: int | None = None,
) -> dict[str, Any]:
    target_db = Path(db_path).expanduser().resolve()
    if not target_db.is_file():
        raise FileNotFoundError(f"Database not found: {target_db}")
    active_data_dir = get_data_dir(data_dir)
    if apply and backup_path is None:
        raise ValueError("--apply requires --backup <path>")

    db_bytes_before = target_db.stat().st_size
    backup_info: dict[str, Any] | None = None
    if apply:
        backup_info = create_online_backup(target_db, Path(backup_path))

    # Inspect pre-repair trigger count before migration
    ro_conn = sqlite3.connect(f"file:{quote(str(target_db), safe='/')}?mode=ro", uri=True, timeout=30)
    try:
        triggers_before = _count_triggers(ro_conn)
    finally:
        ro_conn.close()

    if apply:
        experiment_migrations.run_all(target_db, verify_data=False)
        conn = sqlite3.connect(str(target_db), timeout=30)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
    else:
        conn = sqlite3.connect(f"file:{quote(str(target_db), safe='/')}?mode=ro", uri=True, timeout=30)

    sink = _BlobSink(apply=apply, data_dir=active_data_dir)
    per_table: dict[str, dict[str, int]] = {}
    total_bytes_before = 0
    total_bytes_after = 0
    total_rows_scanned = 0
    total_rows_updated = 0
    idempotency_claims_pruned = 0
    integrity_check: str | None = None
    attestation_ok: bool | None = None

    try:
        present_tables = _existing_tables(conn)
        for table, json_cols, digest_col in EXPERIMENT_JSON_TABLES:
            stats = {
                "rows_scanned": 0,
                "rows_updated": 0,
                "bytes_before": 0,
                "bytes_after": 0,
            }
            per_table[table] = stats
            if table not in present_tables:
                continue
            actual_cols = _table_columns(conn, table)
            active_cols = [c for c in json_cols if c in actual_cols]
            if not active_cols:
                continue
            has_digest_col = bool(digest_col and digest_col in actual_cols)

            # Scan in deterministic rowid batches
            last_rowid = -1
            select_cols = ", ".join(["rowid", *active_cols])
            while True:
                rows = conn.execute(
                    f"SELECT {select_cols} FROM {table} WHERE rowid > ? ORDER BY rowid LIMIT ?",
                    (last_rowid, max(1, int(batch_size))),
                ).fetchall()
                if not rows:
                    break
                updates: list[tuple[list[str], list[Any], int]] = []
                for row in rows:
                    rid = int(row[0])
                    last_rowid = rid
                    stats["rows_scanned"] += 1
                    total_rows_scanned += 1
                    set_cols: list[str] = []
                    set_vals: list[Any] = []
                    row_changed = False

                    for idx, col in enumerate(active_cols):
                        raw_val = row[idx + 1]
                        if not isinstance(raw_val, str) or not raw_val:
                            continue
                        raw_bytes = len(raw_val.encode("utf-8"))
                        stats["bytes_before"] += raw_bytes
                        total_bytes_before += raw_bytes
                        if raw_bytes <= threshold_bytes:
                            stats["bytes_after"] += raw_bytes
                            total_bytes_after += raw_bytes
                            continue
                        try:
                            decoded = json.loads(raw_val)
                        except (TypeError, ValueError):
                            stats["bytes_after"] += raw_bytes
                            total_bytes_after += raw_bytes
                            continue
                        compacted = _compact_value_with_sink(
                            decoded,
                            threshold_bytes=threshold_bytes,
                            sink=sink,
                        )
                        compacted_json = canonical_json(compacted)
                        new_bytes = len(compacted_json.encode("utf-8"))
                        if compacted_json != raw_val and new_bytes < raw_bytes:
                            row_changed = True
                            stats["bytes_after"] += new_bytes
                            total_bytes_after += new_bytes
                            set_cols.append(f"{col} = ?")
                            set_vals.append(compacted_json)
                            if idx == 0 and has_digest_col and digest_col is not None:
                                set_cols.append(f"{digest_col} = ?")
                                set_vals.append(sha256_text(compacted_json))
                        else:
                            stats["bytes_after"] += raw_bytes
                            total_bytes_after += raw_bytes

                    if row_changed:
                        stats["rows_updated"] += 1
                        total_rows_updated += 1
                        updates.append((set_cols, set_vals, rid))

                if apply and updates:
                    with conn:
                        for set_cols, set_vals, rid in updates:
                            conn.execute(
                                f"UPDATE {table} SET {', '.join(set_cols)} WHERE rowid = ?",
                                (*set_vals, rid),
                            )

        if prune_idempotency_ttl_days is not None and "idempotency_claims" in present_tables:
            cutoff = (
                datetime.now(timezone.utc) - timedelta(days=int(prune_idempotency_ttl_days))
            ).isoformat()
            if apply:
                with conn:
                    cur = conn.execute(
                        "DELETE FROM idempotency_claims "
                        "WHERE created_at < ? AND scope NOT LIKE 'run-group-cancel:%'",
                        (cutoff,),
                    )
                    idempotency_claims_pruned = int(cur.rowcount or 0)
            else:
                row = conn.execute(
                    "SELECT COUNT(*) FROM idempotency_claims "
                    "WHERE created_at < ? AND scope NOT LIKE 'run-group-cancel:%'",
                    (cutoff,),
                ).fetchone()
                idempotency_claims_pruned = int(row[0] or 0) if row else 0

        triggers_after = _count_triggers(conn) if apply else 0

        if apply:
            if vacuum:
                conn.execute("VACUUM")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            ic_row = conn.execute("PRAGMA integrity_check").fetchone()
            integrity_check = str(ic_row[0]) if ic_row else "unknown"
            if integrity_check.lower() != "ok":
                raise RuntimeError(f"Post-repair PRAGMA integrity_check failed: {integrity_check}")
            attestation = experiment_migrations.attest_schema(
                conn, verify_data=True, verify_definitions=True
            )
            attestation_ok = bool(attestation.get("ok"))
            if not attestation_ok:
                raise RuntimeError(f"Post-repair schema attestation failed: {attestation!r}")
    finally:
        conn.close()

    db_bytes_after = target_db.stat().st_size
    return {
        "mode": "apply" if apply else "dry_run",
        "db_path": str(target_db),
        "data_dir": str(active_data_dir),
        "backup": backup_info,
        "threshold_bytes": int(threshold_bytes),
        "triggers_before": triggers_before,
        "triggers_after": triggers_after if apply else triggers_before,
        "triggers_planned_drop": triggers_before,
        "rows_scanned": total_rows_scanned,
        "rows_updated": total_rows_updated,
        "idempotency_claims_pruned": idempotency_claims_pruned,
        "payload_bytes_before": total_bytes_before,
        "payload_bytes_after": total_bytes_after,
        "estimated_bytes_reclaimed": max(0, total_bytes_before - total_bytes_after),
        "unique_blobs": len(sink.seen_blobs),
        "blob_store_calls": sink.store_calls,
        "blob_compressed_bytes": sum(sink.seen_blobs.values()),
        "db_bytes_before": db_bytes_before,
        "db_bytes_after": db_bytes_after,
        "db_mb_before": round(db_bytes_before / (1024 * 1024), 3),
        "db_mb_after": round(db_bytes_after / (1024 * 1024), 3),
        "integrity_check": integrity_check,
        "schema_attestation_ok": attestation_ok,
        "tables": per_table,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Reversible storage repair backfill for BioModStack experiments.db."
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="Path to experiments.db (defaults to $BMS_DATA_DIR/experiments.db).",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Active $BMS_DATA_DIR root for Tier-2 blobs.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply repairs and write Tier-2 blobs (requires --backup).",
    )
    parser.add_argument(
        "--backup",
        type=Path,
        default=None,
        help="Destination path for pre-apply online SQLite backup (required with --apply).",
    )
    parser.add_argument(
        "--restore",
        type=Path,
        default=None,
        help="Restore a previously created SQLite backup onto --db and exit.",
    )
    parser.add_argument(
        "--threshold-bytes",
        type=int,
        default=EXPERIMENT_COMPACT_THRESHOLD_BYTES,
        help=f"Inline JSON threshold in bytes before spilling to Tier-2 blobs (default: {EXPERIMENT_COMPACT_THRESHOLD_BYTES}).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=250,
        help="Rows processed per transaction batch (default: 250).",
    )
    parser.add_argument(
        "--prune-idempotency-ttl-days",
        type=int,
        default=None,
        help="Optional TTL in days to prune old idempotency_claims (preserves run-group-cancel:*).",
    )
    parser.add_argument(
        "--vacuum",
        action="store_true",
        help="Run SQLite VACUUM after --apply to reclaim disk space.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON summary to stdout.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    db_path = args.db if args.db is not None else (get_data_dir(args.data_dir) / "experiments.db")

    if args.restore is not None:
        if args.apply:
            parser.error("--restore cannot be combined with --apply")
        result = restore_backup(db_path, args.restore)
        if args.json:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            print(
                f"Restored {result['backup_path']} -> {result['db_path']} "
                f"({result['db_bytes']} bytes, integrity={result['integrity_check']})"
            )
        return 0

    if args.apply and args.backup is None:
        parser.error("--apply requires --backup <path>")

    report = run_backfill(
        db_path,
        data_dir=args.data_dir,
        apply=bool(args.apply),
        backup_path=args.backup,
        threshold_bytes=max(256, int(args.threshold_bytes)),
        batch_size=max(1, int(args.batch_size)),
        vacuum=bool(args.vacuum),
        prune_idempotency_ttl_days=args.prune_idempotency_ttl_days,
    )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        mode = "APPLY" if args.apply else "DRY-RUN"
        print(
            f"[{mode}] db={report['db_path']} data_dir={report['data_dir']}\n"
            f"  triggers: {report['triggers_before']} -> {report['triggers_after']} "
            f"(planned_drop={report['triggers_planned_drop']})\n"
            f"  db_size_mb: {report['db_mb_before']:.3f} -> {report['db_mb_after']:.3f}\n"
            f"  rows_updated={report['rows_updated']}/{report['rows_scanned']} "
            f"payload_bytes: {report['payload_bytes_before']} -> {report['payload_bytes_after']} "
            f"(reclaimed={report['estimated_bytes_reclaimed']})\n"
            f"  unique_blobs={report['unique_blobs']} "
            f"blob_compressed_bytes={report['blob_compressed_bytes']} "
            f"integrity={report['integrity_check']} "
            f"attestation_ok={report['schema_attestation_ok']}"
        )
        for table, tstats in report["tables"].items():
            if tstats["rows_scanned"] or tstats["bytes_before"]:
                print(
                    f"    {table}: {tstats['rows_updated']}/{tstats['rows_scanned']} rows, "
                    f"{tstats['bytes_before'] / (1024 * 1024):.3f} MB -> "
                    f"{tstats['bytes_after'] / (1024 * 1024):.3f} MB"
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
