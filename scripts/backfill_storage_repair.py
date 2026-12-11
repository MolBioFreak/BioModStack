#!/usr/bin/env python3
"""Reversible storage repair backfill CLI for BioModStack biomodstack.db.

Externalizes historical SQLite JSON bloat into the unified gzipped Tier-2 blob
store ($BMS_DATA_DIR/blobs/sha256/<aa>/<sha256>.<ext>.gz), rewrites absolute
data-dir paths to portable $BMS_DATA_DIR-relative paths, clears dead
designs.pae_matrix blobs, and optionally externalizes heavy per-residue /
Proteinbase arrays (--externalize-heavy-arrays).

Usage:
  Dry-run (default, read-only):
    python scripts/backfill_storage_repair.py --db /path/to/biomodstack.db

  Apply with mandatory SQLite backup:
    python scripts/backfill_storage_repair.py --db /path/to/biomodstack.db \
        --apply --backup /path/to/biomodstack.db.pre-repair.bak

  Restore backup:
    python scripts/backfill_storage_repair.py --db /path/to/biomodstack.db \
        --restore /path/to/biomodstack.db.pre-repair.bak
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "platform" / "api"
for _path in (str(API_ROOT), str(REPO_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from services import storage_blobs  # noqa: E402
from services.storage_paths import get_data_dir, to_relative_storage_path  # noqa: E402

INLINE_MSA_THRESHOLD_BYTES = 128
REQUESTED_PARAMS_THRESHOLD_BYTES = 8_192
ROSTER_THRESHOLD_BYTES = 16_384
APPROVAL_NATIVE_PARAM_INLINE_LIMIT = 1_024

_JOB_PARAM_PATH_KEYS = (
    "source_selection_manifest_path",
    "selected_input_manifest",
    "selected_input_dir",
    "iteration_selection_dir",
    "output_dir",
    "out_dir",
    "resume_source_dir",
    "unpairedMsaPath",
    "pairedMsaPath",
    "msa_path",
    "pdb_path",
    "input_pdb",
)

_PROVENANCE_PATH_KEYS = (
    "source_selection_manifest_path",
    "selected_input_manifest",
    "selected_input_dir",
    "component_context_path",
    "output_dir",
    "source_pdb_path",
)

_REQUESTED_SUMMARY_SCALAR_KEYS = (
    "model_id",
    "mode",
    "sequence_name",
    "msa_provider",
    "protenix_msa_backend",
    "opendde_msa_backend",
    "opendde_checkpoint",
    "protenix_model_weights",
    "boltz_use_msa",
    "esmf_seed",
    "esmf_use_msa",
    "num_diffusion_samples",
    "num_designs",
    "rfd_mode",
    "parallel_mode",
    "ont_workflow_id",
)


class _BlobSink:
    """Writes Tier-2 blobs when apply=True; simulates deterministically in dry-run."""

    def __init__(self, *, data_dir: Path, apply: bool) -> None:
        self.data_dir = data_dir
        self.apply = apply
        self.seen_blobs: dict[tuple[str, str], int] = {}
        self.store_calls = 0

    def store_json(self, payload: Any, *, summary: Mapping[str, Any] | None = None) -> dict[str, Any]:
        self.store_calls += 1
        if self.apply:
            ref = storage_blobs.store_blob_json(payload, data_dir=self.data_dir, summary=summary)
            self.seen_blobs[(ref["sha256"], ref["ext"])] = int(ref["compressed_bytes"])
            return ref
        raw = storage_blobs.canonical_json_bytes(payload)
        digest = hashlib.sha256(raw).hexdigest()
        compressed = gzip.compress(raw, compresslevel=6, mtime=0)
        self.seen_blobs[(digest, "json")] = len(compressed)
        ref: dict[str, Any] = {
            storage_blobs.BLOB_REF_KEY: True,
            "sha256": digest,
            "ext": "json",
            "encoding": "gzip",
            "kind": "json",
            "size_bytes": len(raw),
            "compressed_bytes": len(compressed),
            "rel_path": storage_blobs.blob_rel_path(digest, ext="json"),
        }
        if summary is not None:
            ref["summary"] = dict(summary)
        return ref

    def store_text(
        self,
        text: str,
        *,
        ext: str = "txt",
        summary: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.store_calls += 1
        if self.apply:
            ref = storage_blobs.store_blob_text(text, ext=ext, data_dir=self.data_dir, summary=summary)
            self.seen_blobs[(ref["sha256"], ref["ext"])] = int(ref["compressed_bytes"])
            return ref
        raw = text.encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()
        compressed = gzip.compress(raw, compresslevel=6, mtime=0)
        self.seen_blobs[(digest, ext)] = len(compressed)
        ref = {
            storage_blobs.BLOB_REF_KEY: True,
            "sha256": digest,
            "ext": ext,
            "encoding": "gzip",
            "kind": "text",
            "size_bytes": len(raw),
            "compressed_bytes": len(compressed),
            "rel_path": storage_blobs.blob_rel_path(digest, ext=ext),
        }
        if summary is not None:
            ref["summary"] = dict(summary)
        return ref


def _safe_json_loads(raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, (str, bytes)):
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


def _json_dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _relativize(
    value: Any,
    *,
    data_dir: Path,
    legacy_roots: Sequence[str | Path] | None,
) -> tuple[Any, bool]:
    if not isinstance(value, str) or not value.strip():
        return value, False
    if not os.path.isabs(os.path.expanduser(value.strip())):
        return value, False
    try:
        rel = to_relative_storage_path(value, data_dir=data_dir, legacy_roots=legacy_roots)
    except ValueError:
        return value, False
    return (rel, rel != value)


def _summarize_requested(requested: Any) -> dict[str, Any]:
    if not isinstance(requested, dict):
        return {"type": type(requested).__name__}
    scalars: dict[str, Any] = {}
    for key in _REQUESTED_SUMMARY_SCALAR_KEYS:
        if key in requested:
            val = requested[key]
            if val is None or isinstance(val, (bool, int, float)):
                scalars[key] = val
            elif isinstance(val, str) and len(val) <= 256:
                scalars[key] = val
    return {
        "key_count": len(requested),
        "keys": sorted(str(k) for k in requested.keys())[:64],
        "scalars": scalars,
    }


def _externalize_msa_container(container: dict[str, Any], sink: _BlobSink) -> tuple[dict[str, Any], int]:
    updated = dict(container)
    count = 0
    for inline_key, path_key in (("unpairedMsa", "unpairedMsaPath"), ("pairedMsa", "pairedMsaPath")):
        raw = updated.get(inline_key)
        if isinstance(raw, str) and raw.strip() and len(raw.encode("utf-8")) > INLINE_MSA_THRESHOLD_BYTES:
            ref = sink.store_text(raw, ext="a3m")
            updated.pop(inline_key, None)
            updated[path_key] = ref["rel_path"]
            count += 1
    return updated, count


def _transform_job_params(
    params: dict[str, Any],
    *,
    sink: _BlobSink,
    data_dir: Path,
    legacy_roots: Sequence[str | Path] | None,
) -> tuple[dict[str, Any], dict[str, int]]:
    stats = {"inline_msas": 0, "rosters": 0, "paths": 0}
    out, n_top = _externalize_msa_container(params, sink)
    stats["inline_msas"] += n_top

    for list_key in ("complex_components", "esmf_complex_components"):
        items = out.get(list_key)
        if isinstance(items, list):
            new_items = []
            for item in items:
                if isinstance(item, dict):
                    item_new, n_c = _externalize_msa_container(item, sink)
                    stats["inline_msas"] += n_c
                    for pk in ("unpairedMsaPath", "pairedMsaPath", "msa_path"):
                        if pk in item_new:
                            rel, changed = _relativize(item_new[pk], data_dir=data_dir, legacy_roots=legacy_roots)
                            if changed:
                                item_new[pk] = rel
                                stats["paths"] += 1
                    new_items.append(item_new)
                else:
                    new_items.append(item)
            out[list_key] = new_items

    if isinstance(out.get("sequences"), list):
        new_seqs = []
        for entry in out["sequences"]:
            if isinstance(entry, dict):
                entry_copy = dict(entry)
                for ck in ("proteinChain", "rnaSequence", "protein", "rna"):
                    if isinstance(entry_copy.get(ck), dict):
                        c_new, n_c = _externalize_msa_container(entry_copy[ck], sink)
                        stats["inline_msas"] += n_c
                        entry_copy[ck] = c_new
                new_seqs.append(entry_copy)
            else:
                new_seqs.append(entry)
        out["sequences"] = new_seqs

    if isinstance(out.get("tasks"), list):
        new_tasks = []
        for task in out["tasks"]:
            if isinstance(task, dict) and isinstance(task.get("sequences"), list):
                task_copy = dict(task)
                new_t_seqs = []
                for entry in task["sequences"]:
                    if isinstance(entry, dict):
                        e_copy = dict(entry)
                        for ck in ("proteinChain", "rnaSequence", "protein", "rna"):
                            if isinstance(e_copy.get(ck), dict):
                                c_new, n_c = _externalize_msa_container(e_copy[ck], sink)
                                stats["inline_msas"] += n_c
                                e_copy[ck] = c_new
                        new_t_seqs.append(e_copy)
                    else:
                        new_t_seqs.append(entry)
                task_copy["sequences"] = new_t_seqs
                new_tasks.append(task_copy)
            else:
                new_tasks.append(task)
        out["tasks"] = new_tasks

    for roster_key in ("roster", "_family_msa_requested", "_frustrampnn_child_v1"):
        val = out.get(roster_key)
        if val is None or storage_blobs.is_blob_ref(val):
            continue
        if len(storage_blobs.canonical_json_bytes(val)) > ROSTER_THRESHOLD_BYTES:
            summary: dict[str, Any] | None = None
            if isinstance(val, dict):
                rows = val.get("rows") if isinstance(val.get("rows"), list) else None
                nested = val.get("roster") if isinstance(val.get("roster"), dict) else None
                if rows is None and isinstance(nested, dict) and isinstance(nested.get("rows"), list):
                    rows = nested["rows"]
                summary = {
                    "keys": sorted(str(k) for k in val.keys())[:16],
                    **({"molecule": val.get("molecule")} if val.get("molecule") else {}),
                    **({"row_count": len(rows)} if rows is not None else {}),
                }
            elif isinstance(val, list):
                summary = {"row_count": len(val)}
            out[roster_key] = sink.store_json(val, summary=summary)
            stats["rosters"] += 1

    for pk in _JOB_PARAM_PATH_KEYS:
        if pk in out:
            rel, changed = _relativize(out[pk], data_dir=data_dir, legacy_roots=legacy_roots)
            if changed:
                out[pk] = rel
                stats["paths"] += 1

    return out, stats


def _compact_approval_via_sink(approval: Any, sink: _BlobSink) -> tuple[Any, bool]:
    if not isinstance(approval, dict) or storage_blobs.is_blob_ref(approval):
        return approval, False
    out = dict(approval)
    changed = False

    identities = out.get("input_identities")
    if isinstance(identities, list) and len(identities) > 0:
        ref = sink.store_json(identities)
        out.pop("input_identities", None)
        out["input_identities_sha256"] = ref["sha256"]
        out["input_identities_count"] = len(identities)
        out["input_identities_total_bytes"] = sum(
            int(r.get("size_bytes") or 0) for r in identities if isinstance(r, dict)
        )
        changed = True

    req = out.get("input_request")
    if isinstance(req, dict) and not isinstance(req.get("input_request_sha256"), str):
        ref = sink.store_json(req)
        params_sha = hashlib.sha256(storage_blobs.canonical_json_bytes(req.get("params"))).hexdigest()
        out["input_request"] = {
            "schema": "bms.compact-input-request-ref.v1",
            "model_id": req.get("model_id"),
            "mode": req.get("mode"),
            "output_dir": req.get("output_dir"),
            "params_sha256": params_sha,
            "input_request_sha256": ref["sha256"],
        }
        changed = True

    plan = out.get("plan")
    if isinstance(plan, dict) and not isinstance(plan.get("plan_blob_sha256"), str):
        plan_ref = sink.store_json(plan)
        raw_meta = plan.get("metadata") if isinstance(plan.get("metadata"), dict) else {}
        compact_meta: dict[str, Any] = {}
        for key in ("static_components", "dynamic_templates", "complete", "dependency_closure_complete", "blockers"):
            if key in raw_meta:
                compact_meta[key] = raw_meta[key]
        if isinstance(raw_meta.get("dependencies"), list):
            compact_meta["dependencies_count"] = len(raw_meta["dependencies"])
        raw_native = plan.get("native_parameters_json")
        compact_native: dict[str, Any] = {}
        if isinstance(raw_native, dict):
            for key, value in raw_native.items():
                if key in {"out_dir", "expected_plasmid_size", "gpu_id", "workflow_id", "ont_workflow_id"}:
                    compact_native[key] = value
                elif len(storage_blobs.canonical_json_bytes(value)) <= APPROVAL_NATIVE_PARAM_INLINE_LIMIT:
                    compact_native[key] = value
        compact_plan: dict[str, Any] = {
            "schema": "bms.compact-plan-ref.v1",
            "plan_blob_sha256": plan_ref["sha256"],
            "metadata": compact_meta,
            "native_parameters_json": compact_native,
        }
        for key in (
            "schema_name", "schema_version", "workflow", "model_id", "mode", "entrypoint",
            "plan_sha256", "requested_sha256", "effective_sha256", "source_identity",
            "complete", "dependency_closure_complete", "blockers", "resources",
        ):
            if key in plan:
                compact_plan[key] = plan[key]
        out["plan"] = compact_plan
        changed = True

    # Handle non-standard oversized legacy approvals
    if not changed and len(storage_blobs.canonical_json_bytes(out)) > REQUESTED_PARAMS_THRESHOLD_BYTES:
        summary = {
            k: out[k]
            for k in ("schema", "approval_digest", "plan_sha256")
            if k in out
        }
        return sink.store_json(out, summary=summary), True

    return out, changed


def _transform_job_provenance(
    prov: dict[str, Any],
    *,
    sink: _BlobSink,
    data_dir: Path,
    legacy_roots: Sequence[str | Path] | None,
) -> tuple[dict[str, Any], dict[str, int]]:
    stats = {"approvals": 0, "requested": 0, "rosters": 0, "selection_manifests": 0, "paths": 0}
    out = dict(prov)

    if "execution_plan_approval" in out and out["execution_plan_approval"] is not None:
        compacted, changed = _compact_approval_via_sink(out["execution_plan_approval"], sink)
        if changed:
            out["execution_plan_approval"] = compacted
            stats["approvals"] += 1

    req = out.get("core_protein_requested_params")
    if req is not None and not storage_blobs.is_blob_ref(req):
        if len(storage_blobs.canonical_json_bytes(req)) > REQUESTED_PARAMS_THRESHOLD_BYTES:
            out["core_protein_requested_params"] = sink.store_json(req, summary=_summarize_requested(req))
            stats["requested"] += 1

    for roster_key in ("roster", "_family_msa_requested"):
        val = out.get(roster_key)
        if val is not None and not storage_blobs.is_blob_ref(val):
            if len(storage_blobs.canonical_json_bytes(val)) > ROSTER_THRESHOLD_BYTES:
                out[roster_key] = sink.store_json(val)
                stats["rosters"] += 1
    for bulk_key in ("binder_round_progress", "bindcraft2_native_publication", "frustrampnn_child", "core_protein_candidate_publication"):
        val = out.get(bulk_key)
        if val is not None and not storage_blobs.is_blob_ref(val):
            if len(storage_blobs.canonical_json_bytes(val)) > 32768:
                out[bulk_key] = sink.store_json(val)
                stats["rosters"] += 1

    sel = out.get("selection_manifest")
    if isinstance(sel, dict) and "designs" in sel:
        sel_ref = sink.store_json(sel)
        compact_sel = {k: v for k, v in sel.items() if k != "designs"}
        if isinstance(sel.get("designs"), list):
            compact_sel["design_count"] = len(sel["designs"])
        compact_sel["manifest_blob_sha256"] = sel_ref["sha256"]
        if "manifest_path" in compact_sel:
            rel_mp, mp_changed = _relativize(compact_sel["manifest_path"], data_dir=data_dir, legacy_roots=legacy_roots)
            if mp_changed:
                compact_sel["manifest_path"] = rel_mp
                stats["paths"] += 1
        out["selection_manifest"] = compact_sel
        stats["selection_manifests"] += 1

    for pk in _PROVENANCE_PATH_KEYS:
        if pk in out:
            rel, changed = _relativize(out[pk], data_dir=data_dir, legacy_roots=legacy_roots)
            if changed:
                out[pk] = rel
                stats["paths"] += 1

    return out, stats


def _existing_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {str(r[0]) for r in rows}


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(r[1]) for r in rows}


def _create_sqlite_backup(db_path: Path, backup_path: Path) -> None:
    if backup_path.resolve() == db_path.resolve():
        raise ValueError("Backup path must differ from target database path")
    if backup_path.exists() and backup_path.stat().st_size > 0:
        raise FileExistsError(f"Refusing to overwrite existing backup: {backup_path}")
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(db_path))
    dst = sqlite3.connect(str(backup_path))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    try:
        os.chmod(backup_path, 0o600)
    except OSError:
        pass


def restore_backup(db_path: str | Path, backup_path: str | Path) -> dict[str, Any]:
    """Restore a pre-backfill SQLite backup atomically onto ``db_path``."""
    target = Path(db_path).expanduser().resolve()
    backup = Path(backup_path).expanduser().resolve()
    if not backup.is_file():
        raise FileNotFoundError(f"Backup file does not exist: {backup}")
    if backup == target:
        raise ValueError("Backup path and target path are identical")
    tmp_target = target.with_name(f".{target.name}.restore.tmp")
    try:
        shutil.copy2(backup, tmp_target)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(target) + suffix)
            if sidecar.exists():
                sidecar.unlink()
        os.replace(tmp_target, target)
    finally:
        if tmp_target.exists():
            try:
                tmp_target.unlink()
            except OSError:
                pass
    return {
        "restored": True,
        "db_path": str(target),
        "backup_path": str(backup),
        "db_bytes": target.stat().st_size,
    }


def run_backfill(
    db_path: str | Path,
    *,
    data_dir: str | Path | None = None,
    apply: bool = False,
    backup_path: str | Path | None = None,
    externalize_heavy_arrays: bool = False,
    legacy_roots: Sequence[str | Path] | None = None,
    batch_size: int = 500,
    vacuum: bool = False,
) -> dict[str, Any]:
    """Scan (dry-run) or apply storage repairs to ``biomodstack.db``."""
    target_db = Path(db_path).expanduser().resolve()
    if not target_db.is_file():
        raise FileNotFoundError(f"Database not found: {target_db}")

    if data_dir is not None:
        resolved_data_dir = Path(os.path.expanduser(str(data_dir))).resolve()
    else:
        env_override = os.getenv("BMS_DATA_DIR") or os.getenv("BMS_DATA_ROOT") or os.getenv("BMS_DATA")
        resolved_data_dir = (
            Path(os.path.expanduser(env_override)).resolve()
            if env_override and env_override.strip()
            else target_db.parent
        )

    resolved_backup: Path | None = None
    if apply:
        if backup_path is None:
            raise ValueError("--apply requires --backup <path> to preserve reversibility")
        resolved_backup = Path(backup_path).expanduser().resolve()
        _create_sqlite_backup(target_db, resolved_backup)

    db_bytes_before = target_db.stat().st_size
    sink = _BlobSink(data_dir=resolved_data_dir, apply=apply)

    report: dict[str, Any] = {
        "dry_run": not apply,
        "db_path": str(target_db),
        "data_dir": str(resolved_data_dir),
        "backup_path": str(resolved_backup) if resolved_backup else None,
        "externalize_heavy_arrays": bool(externalize_heavy_arrays),
        "jobs_scanned": 0,
        "jobs_updated": 0,
        "approvals_compacted": 0,
        "requested_params_externalized": 0,
        "inline_msas_externalized": 0,
        "rosters_externalized": 0,
        "stage_outputs_externalized": 0,
        "job_artifacts_scanned": 0,
        "job_artifacts_updated": 0,
        "native_manifests_externalized": 0,
        "designs_scanned": 0,
        "designs_updated": 0,
        "selection_manifests_compacted": 0,
        "pae_matrices_cleared": 0,
        "residue_plddt_externalized": 0,
        "proteinbase_raw_evals_externalized": 0,
        "other_rows_updated": 0,
        "paths_relativized": 0,
        "payload_bytes_before": 0,
        "payload_bytes_after": 0,
        "db_bytes_before": db_bytes_before,
        "db_bytes_after": db_bytes_before,
    }

    if apply:
        conn = sqlite3.connect(str(target_db), timeout=60.0)
    else:
        conn = sqlite3.connect(f"file:{target_db}?mode=ro", uri=True, timeout=60.0)
        conn.execute("PRAGMA query_only = ON")
    conn.row_factory = sqlite3.Row
    try:
        tables = _existing_tables(conn)

        # 1. jobs table
        if "jobs" in tables:
            cols = _table_columns(conn, "jobs")
            path_cols = [
                c for c in ("output_dir", "child_output_dir", "source_selection_manifest_path", "msa_manifest_path", "stage_work_dir")
                if c in cols
            ]
            select_cols = ["rowid", *[c for c in ("params", "provenance", "stage_outputs") if c in cols], *path_cols]
            last_rowid = 0
            while True:
                rows = conn.execute(
                    f"SELECT {', '.join(select_cols)} FROM jobs WHERE rowid > ? ORDER BY rowid LIMIT ?",
                    (last_rowid, batch_size),
                ).fetchall()
                if not rows:
                    break
                updates: list[tuple[list[str], list[Any], int]] = []
                for row in rows:
                    last_rowid = int(row["rowid"])
                    report["jobs_scanned"] += 1
                    set_cols: list[str] = []
                    set_vals: list[Any] = []

                    if "params" in cols and row["params"] is not None:
                        raw_params = row["params"]
                        parsed_params = _safe_json_loads(raw_params)
                        if isinstance(parsed_params, dict):
                            new_params, p_stats = _transform_job_params(
                                parsed_params, sink=sink, data_dir=resolved_data_dir, legacy_roots=legacy_roots
                            )
                            if any(p_stats.values()):
                                old_s = raw_params if isinstance(raw_params, str) else _json_dumps(parsed_params)
                                new_s = _json_dumps(new_params)
                                report["payload_bytes_before"] += len(old_s.encode("utf-8"))
                                report["payload_bytes_after"] += len(new_s.encode("utf-8"))
                                report["inline_msas_externalized"] += p_stats["inline_msas"]
                                report["rosters_externalized"] += p_stats["rosters"]
                                report["paths_relativized"] += p_stats["paths"]
                                set_cols.append("params = ?")
                                set_vals.append(new_s)

                    if "provenance" in cols and row["provenance"] is not None:
                        raw_prov = row["provenance"]
                        parsed_prov = _safe_json_loads(raw_prov)
                        if isinstance(parsed_prov, dict):
                            new_prov, pv_stats = _transform_job_provenance(
                                parsed_prov, sink=sink, data_dir=resolved_data_dir, legacy_roots=legacy_roots
                            )
                            if any(pv_stats.values()):
                                old_s = raw_prov if isinstance(raw_prov, str) else _json_dumps(parsed_prov)
                                new_s = _json_dumps(new_prov)
                                report["payload_bytes_before"] += len(old_s.encode("utf-8"))
                                report["payload_bytes_after"] += len(new_s.encode("utf-8"))
                                report["approvals_compacted"] += pv_stats["approvals"]
                                report["requested_params_externalized"] += pv_stats["requested"]
                                report["rosters_externalized"] += pv_stats["rosters"]
                                report["selection_manifests_compacted"] += pv_stats["selection_manifests"]
                                report["paths_relativized"] += pv_stats["paths"]
                                set_cols.append("provenance = ?")
                                set_vals.append(new_s)

                    if "stage_outputs" in cols and row["stage_outputs"] is not None:
                        raw_so = row["stage_outputs"]
                        parsed_so = _safe_json_loads(raw_so)
                        if isinstance(parsed_so, dict):
                            new_so = dict(parsed_so)
                            so_changed = False
                            for sk, sv in list(new_so.items()):
                                if sv is None or storage_blobs.is_blob_ref(sv):
                                    continue
                                if len(storage_blobs.canonical_json_bytes(sv)) > 32768:
                                    so_summary = (
                                        {"key": str(sk), "count": len(sv)}
                                        if isinstance(sv, (list, dict))
                                        else {"key": str(sk)}
                                    )
                                    new_so[sk] = sink.store_json(sv, summary=so_summary)
                                    report["stage_outputs_externalized"] += 1
                                    so_changed = True
                            if so_changed:
                                old_s = raw_so if isinstance(raw_so, str) else _json_dumps(parsed_so)
                                new_s = _json_dumps(new_so)
                                report["payload_bytes_before"] += len(old_s.encode("utf-8"))
                                report["payload_bytes_after"] += len(new_s.encode("utf-8"))
                                set_cols.append("stage_outputs = ?")
                                set_vals.append(new_s)

                    for pc in path_cols:
                        rel, changed = _relativize(row[pc], data_dir=resolved_data_dir, legacy_roots=legacy_roots)
                        if changed:
                            report["paths_relativized"] += 1
                            set_cols.append(f"{pc} = ?")
                            set_vals.append(rel)

                    if set_cols:
                        report["jobs_updated"] += 1
                        updates.append((set_cols, set_vals, last_rowid))

                if apply and updates:
                    with conn:
                        for set_cols, set_vals, rid in updates:
                            conn.execute(
                                f"UPDATE jobs SET {', '.join(set_cols)} WHERE rowid = ?",
                                (*set_vals, rid),
                            )

        # 2. job_artifacts table
        if "job_artifacts" in tables:
            cols = _table_columns(conn, "job_artifacts")
            select_cols = ["rowid", *[c for c in ("storage_path", "sha256", "provenance") if c in cols]]
            last_rowid = 0
            while True:
                rows = conn.execute(
                    f"SELECT {', '.join(select_cols)} FROM job_artifacts WHERE rowid > ? ORDER BY rowid LIMIT ?",
                    (last_rowid, batch_size),
                ).fetchall()
                if not rows:
                    break
                updates = []
                for row in rows:
                    last_rowid = int(row["rowid"])
                    report["job_artifacts_scanned"] += 1
                    set_cols = []
                    set_vals = []

                    if "provenance" in cols and row["provenance"] is not None:
                        raw_prov = row["provenance"]
                        parsed_prov = _safe_json_loads(raw_prov)
                        if isinstance(parsed_prov, dict):
                            new_prov = dict(parsed_prov)
                            ja_prov_changed = False
                            if isinstance(new_prov.get("native_generation_manifest"), dict):
                                manifest = new_prov["native_generation_manifest"]
                                if not storage_blobs.is_blob_ref(manifest):
                                    m_ref = sink.store_json(manifest)
                                    new_prov.pop("native_generation_manifest", None)
                                    existing_summary = new_prov.get("native_generation_manifest_summary")
                                    summary = dict(existing_summary) if isinstance(existing_summary, dict) else {}
                                    summary.setdefault("schema", "bms.native-generation-manifest-summary.v1")
                                    if "contract" in manifest:
                                        summary.setdefault("contract", manifest.get("contract"))
                                    if "model_id" in manifest:
                                        summary.setdefault("model_id", manifest.get("model_id"))
                                    if "sha256" in cols and row["sha256"]:
                                        summary.setdefault("manifest_sha256", row["sha256"])
                                    summary["manifest_blob_sha256"] = m_ref["sha256"]
                                    if isinstance(manifest.get("records"), list):
                                        summary["record_count"] = len(manifest["records"])
                                    if isinstance(manifest.get("artifacts"), list):
                                        summary["artifact_count"] = len(manifest["artifacts"])
                                    if "execution_status" in manifest:
                                        summary.setdefault("execution_status", manifest.get("execution_status"))
                                    if "population_completeness" in manifest:
                                        summary.setdefault("population_completeness", manifest.get("population_completeness"))
                                    new_prov["native_generation_manifest_summary"] = summary
                                    report["native_manifests_externalized"] += 1
                                    ja_prov_changed = True
                            native_seqs = new_prov.get("native_sequences")
                            if native_seqs is not None and not storage_blobs.is_blob_ref(native_seqs):
                                if len(storage_blobs.canonical_json_bytes(native_seqs)) > 32768:
                                    ns_summary = {"count": len(native_seqs)} if isinstance(native_seqs, (list, dict)) else None
                                    new_prov["native_sequences"] = sink.store_json(native_seqs, summary=ns_summary)
                                    report["rosters_externalized"] += 1
                                    ja_prov_changed = True
                            if ja_prov_changed:
                                old_s = raw_prov if isinstance(raw_prov, str) else _json_dumps(parsed_prov)
                                new_s = _json_dumps(new_prov)
                                report["payload_bytes_before"] += len(old_s.encode("utf-8"))
                                report["payload_bytes_after"] += len(new_s.encode("utf-8"))
                                set_cols.append("provenance = ?")
                                set_vals.append(new_s)

                    if "storage_path" in cols:
                        rel, changed = _relativize(row["storage_path"], data_dir=resolved_data_dir, legacy_roots=legacy_roots)
                        if changed:
                            report["paths_relativized"] += 1
                            set_cols.append("storage_path = ?")
                            set_vals.append(rel)

                    if set_cols:
                        report["job_artifacts_updated"] += 1
                        updates.append((set_cols, set_vals, last_rowid))

                if apply and updates:
                    with conn:
                        for set_cols, set_vals, rid in updates:
                            conn.execute(
                                f"UPDATE job_artifacts SET {', '.join(set_cols)} WHERE rowid = ?",
                                (*set_vals, rid),
                            )

        # 3. designs table
        if "designs" in tables:
            cols = _table_columns(conn, "designs")
            path_cols = [c for c in ("pdb_path", "json_path", "source_pdb_path", "aligned_error_path", "frustration_csv_path", "antifold_logits_path") if c in cols]
            extra_cols = [
                c for c in ("provenance", "pae_matrix", "residue_plddt", "confidence_metrics")
                if c in cols
            ]
            select_cols = ["rowid", *extra_cols, *path_cols]
            last_rowid = 0
            while True:
                rows = conn.execute(
                    f"SELECT {', '.join(select_cols)} FROM designs WHERE rowid > ? ORDER BY rowid LIMIT ?",
                    (last_rowid, batch_size),
                ).fetchall()
                if not rows:
                    break
                updates = []
                for row in rows:
                    last_rowid = int(row["rowid"])
                    report["designs_scanned"] += 1
                    set_cols = []
                    set_vals = []

                    if "provenance" in cols and row["provenance"] is not None:
                        raw_prov = row["provenance"]
                        parsed_prov = _safe_json_loads(raw_prov)
                        if isinstance(parsed_prov, dict):
                            new_prov = dict(parsed_prov)
                            prov_changed = False
                            sel = new_prov.get("selection_manifest")
                            if isinstance(sel, dict) and "designs" in sel:
                                sel_ref = sink.store_json(sel)
                                compact_sel = {k: v for k, v in sel.items() if k != "designs"}
                                if isinstance(sel.get("designs"), list):
                                    compact_sel["design_count"] = len(sel["designs"])
                                compact_sel["manifest_blob_sha256"] = sel_ref["sha256"]
                                compact_sel["manifest_blob_rel_path"] = sel_ref["rel_path"]
                                raw_mp = new_prov.get("source_selection_manifest_path")
                                if isinstance(raw_mp, str) and raw_mp.strip():
                                    rel_mp, _ = _relativize(raw_mp, data_dir=resolved_data_dir, legacy_roots=legacy_roots)
                                    compact_sel["manifest_path"] = rel_mp
                                new_prov["selection_manifest"] = compact_sel
                                report["selection_manifests_compacted"] += 1
                                prov_changed = True
                            ppiflow_val = new_prov.get("ppiflow")
                            if ppiflow_val is not None and not storage_blobs.is_blob_ref(ppiflow_val):
                                if len(storage_blobs.canonical_json_bytes(ppiflow_val)) > 32768:
                                    pf_summary = {"keys": sorted(str(k) for k in ppiflow_val.keys())[:16]} if isinstance(ppiflow_val, dict) else None
                                    new_prov["ppiflow"] = sink.store_json(ppiflow_val, summary=pf_summary)
                                    report["rosters_externalized"] += 1
                                    prov_changed = True
                            for pk in _PROVENANCE_PATH_KEYS:
                                if pk in new_prov:
                                    rel, changed = _relativize(new_prov[pk], data_dir=resolved_data_dir, legacy_roots=legacy_roots)
                                    if changed:
                                        new_prov[pk] = rel
                                        report["paths_relativized"] += 1
                                        prov_changed = True
                            if prov_changed:
                                old_s = raw_prov if isinstance(raw_prov, str) else _json_dumps(parsed_prov)
                                new_s = _json_dumps(new_prov)
                                report["payload_bytes_before"] += len(old_s.encode("utf-8"))
                                report["payload_bytes_after"] += len(new_s.encode("utf-8"))
                                set_cols.append("provenance = ?")
                                set_vals.append(new_s)

                    if "pae_matrix" in cols and row["pae_matrix"] is not None:
                        raw_pae = row["pae_matrix"]
                        old_len = len(raw_pae.encode("utf-8")) if isinstance(raw_pae, str) else len(str(raw_pae).encode("utf-8"))
                        report["payload_bytes_before"] += old_len
                        report["pae_matrices_cleared"] += 1
                        set_cols.append("pae_matrix = NULL")

                    if externalize_heavy_arrays:
                        if "residue_plddt" in cols and row["residue_plddt"] is not None:
                            raw_plddt = row["residue_plddt"]
                            parsed_plddt = _safe_json_loads(raw_plddt)
                            if parsed_plddt is not None and not storage_blobs.is_blob_ref(parsed_plddt):
                                summary = {"length": len(parsed_plddt)} if isinstance(parsed_plddt, list) else None
                                ref = sink.store_json(parsed_plddt, summary=summary)
                                old_s = raw_plddt if isinstance(raw_plddt, str) else _json_dumps(parsed_plddt)
                                new_s = _json_dumps(ref)
                                report["payload_bytes_before"] += len(old_s.encode("utf-8"))
                                report["payload_bytes_after"] += len(new_s.encode("utf-8"))
                                report["residue_plddt_externalized"] += 1
                                set_cols.append("residue_plddt = ?")
                                set_vals.append(new_s)

                        if "confidence_metrics" in cols and row["confidence_metrics"] is not None:
                            raw_cm = row["confidence_metrics"]
                            parsed_cm = _safe_json_loads(raw_cm)
                            if isinstance(parsed_cm, dict):
                                new_cm = dict(parsed_cm)
                                cm_changed = False
                                pb = new_cm.get("proteinbase")
                                if isinstance(pb, dict):
                                    raw_evals = pb.get("raw_evaluations")
                                    if isinstance(raw_evals, list) and len(raw_evals) > 0:
                                        pb_copy = dict(pb)
                                        pb_copy["raw_evaluations"] = sink.store_json(
                                            raw_evals, summary={"count": len(raw_evals)}
                                        )
                                        new_cm["proteinbase"] = pb_copy
                                        report["proteinbase_raw_evals_externalized"] += 1
                                        cm_changed = True
                                top_evals = new_cm.get("raw_evaluations")
                                if isinstance(top_evals, list) and len(top_evals) > 0:
                                    new_cm["raw_evaluations"] = sink.store_json(
                                        top_evals, summary={"count": len(top_evals)}
                                    )
                                    report["proteinbase_raw_evals_externalized"] += 1
                                    cm_changed = True
                                if cm_changed:
                                    old_s = raw_cm if isinstance(raw_cm, str) else _json_dumps(parsed_cm)
                                    new_s = _json_dumps(new_cm)
                                    report["payload_bytes_before"] += len(old_s.encode("utf-8"))
                                    report["payload_bytes_after"] += len(new_s.encode("utf-8"))
                                    set_cols.append("confidence_metrics = ?")
                                    set_vals.append(new_s)

                    for pc in path_cols:
                        rel, changed = _relativize(row[pc], data_dir=resolved_data_dir, legacy_roots=legacy_roots)
                        if changed:
                            report["paths_relativized"] += 1
                            set_cols.append(f"{pc} = ?")
                            set_vals.append(rel)

                    if set_cols:
                        report["designs_updated"] += 1
                        updates.append((set_cols, set_vals, last_rowid))

                if apply and updates:
                    with conn:
                        for set_cols, set_vals, rid in updates:
                            conn.execute(
                                f"UPDATE designs SET {', '.join(set_cols)} WHERE rowid = ?",
                                (*set_vals, rid),
                            )

        # 4. Additional path-bearing tables
        for table, candidate_cols in (
            ("conformational_mapping_artifacts", ("storage_path",)),
            ("conformational_mapping_sources", ("storage_root",)),
            ("input_files", ("directory",)),
            ("external_result_imports", ("source_path", "normalized_manifest_path")),
            ("molbio_ngs_receipts", ("reference_snapshot_path",)),
            ("ngs_reference_set_manifests", ("manifest_path",)),
            ("ont_signal_mapping_artifacts", ("managed_relative_path",)),
        ):
            if table not in tables:
                continue
            tcols = _table_columns(conn, table)
            pcols = [c for c in candidate_cols if c in tcols]
            if not pcols:
                continue
            last_rowid = 0
            while True:
                rows = conn.execute(
                    f"SELECT rowid, {', '.join(pcols)} FROM {table} WHERE rowid > ? ORDER BY rowid LIMIT ?",
                    (last_rowid, batch_size),
                ).fetchall()
                if not rows:
                    break
                updates = []
                for row in rows:
                    last_rowid = int(row["rowid"])
                    set_cols = []
                    set_vals = []
                    for pc in pcols:
                        rel, changed = _relativize(row[pc], data_dir=resolved_data_dir, legacy_roots=legacy_roots)
                        if changed:
                            report["paths_relativized"] += 1
                            set_cols.append(f"{pc} = ?")
                            set_vals.append(rel)
                    if set_cols:
                        report["other_rows_updated"] += 1
                        updates.append((set_cols, set_vals, last_rowid))
                if apply and updates:
                    with conn:
                        for set_cols, set_vals, rid in updates:
                            conn.execute(
                                f"UPDATE {table} SET {', '.join(set_cols)} WHERE rowid = ?",
                                (*set_vals, rid),
                            )

        if apply and vacuum:
            conn.execute("VACUUM")
    finally:
        conn.close()

    report["unique_blobs"] = len(sink.seen_blobs)
    report["blob_store_calls"] = sink.store_calls
    report["blob_compressed_bytes"] = sum(sink.seen_blobs.values())
    report["estimated_bytes_reclaimed"] = max(
        0, report["payload_bytes_before"] - report["payload_bytes_after"]
    )
    report["db_bytes_after"] = target_db.stat().st_size
    return report


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Reversible storage repair backfill for BioModStack biomodstack.db."
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="Path to biomodstack.db (defaults to $BMS_DATA_DIR/biomodstack.db).",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Active $BMS_DATA_DIR root for Tier-2 blobs and relative paths.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply repairs to the database and write Tier-2 blobs (requires --backup).",
    )
    parser.add_argument(
        "--backup",
        type=Path,
        default=None,
        help="Destination path for pre-apply SQLite online backup (required with --apply).",
    )
    parser.add_argument(
        "--restore",
        type=Path,
        default=None,
        help="Restore a previously created SQLite backup onto --db and exit.",
    )
    parser.add_argument(
        "--externalize-heavy-arrays",
        action="store_true",
        help="Also externalize designs.residue_plddt and proteinbase.raw_evaluations to Tier-2 blobs.",
    )
    parser.add_argument(
        "--legacy-root",
        action="append",
        default=[],
        help="Additional legacy absolute data-dir root to rebase (repeatable).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=500,
        help="Rows processed per transaction batch (default: 500).",
    )
    parser.add_argument(
        "--vacuum",
        action="store_true",
        help="Run SQLite VACUUM after --apply to compact file size on disk.",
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
    db_path = args.db if args.db is not None else (get_data_dir(args.data_dir) / "biomodstack.db")

    if args.restore is not None:
        if args.apply:
            parser.error("--restore cannot be combined with --apply")
        result = restore_backup(db_path, args.restore)
        if args.json:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            print(f"Restored {result['backup_path']} -> {result['db_path']} ({result['db_bytes']} bytes)")
        return 0

    if args.apply and args.backup is None:
        parser.error("--apply requires --backup <path>")

    report = run_backfill(
        db_path,
        data_dir=args.data_dir,
        apply=bool(args.apply),
        backup_path=args.backup,
        externalize_heavy_arrays=bool(args.externalize_heavy_arrays),
        legacy_roots=args.legacy_root or None,
        batch_size=max(1, int(args.batch_size)),
        vacuum=bool(args.vacuum),
    )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        mode = "APPLY" if args.apply else "DRY-RUN"
        print(
            f"[{mode}] db={report['db_path']} data_dir={report['data_dir']}\n"
            f"  jobs: {report['jobs_updated']}/{report['jobs_scanned']} updated "
            f"(approvals={report['approvals_compacted']}, requested={report['requested_params_externalized']}, "
            f"msas={report['inline_msas_externalized']}, rosters={report['rosters_externalized']})\n"
            f"  job_artifacts: {report['job_artifacts_updated']}/{report['job_artifacts_scanned']} updated "
            f"(native_manifests={report['native_manifests_externalized']})\n"
            f"  designs: {report['designs_updated']}/{report['designs_scanned']} updated "
            f"(selection_manifests={report['selection_manifests_compacted']}, "
            f"pae_cleared={report['pae_matrices_cleared']}, "
            f"residue_plddt={report['residue_plddt_externalized']}, "
            f"raw_evals={report['proteinbase_raw_evals_externalized']})\n"
            f"  paths_relativized={report['paths_relativized']} "
            f"unique_blobs={report['unique_blobs']} "
            f"blob_compressed_bytes={report['blob_compressed_bytes']} "
            f"estimated_bytes_reclaimed={report['estimated_bytes_reclaimed']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
