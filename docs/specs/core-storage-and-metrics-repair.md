# BioModStack Core Storage and Metrics Repair Specification

## 1. Executive Summary

BioModStack's core SQLite database (`$BMS_DATA_DIR/biomodstack.db`) accumulated multi-gigabyte row bloat, unportable hardcoded host paths (such as `/home/dalab/.biomodstack-dev/...`), and redundant multi-copy JSON payloads across `jobs`, `designs`, and `job_artifacts`. This caused slow hot-path scans, excessive WAL/checkpoint churn, brittle data-directory relocation, and unnecessary approval ceremony on job submission.

This specification defines the four-lane core storage and metrics repair architecture:

- **Lane 1 (`repair/lane1-blob-paths`)**: Tier-2 content-addressed gzipped blob store (`storage_blobs.py`), portable `$BMS_DATA_DIR`-relative path resolution and legacy rebasing (`storage_paths.py`), write-boundary deduplication and externalization across job submission/execution/ingestion, and reversible historical backfill CLI (`scripts/backfill_storage_repair.py`).
- **Lane 2 (`repair/lane2-metrics`)**: Structured metric extraction, compact numerical readback, elimination of redundant JSON metric blobs, and indexed scalar projections.
- **Lane 3 (`repair/lane3-db-hygiene`)**: SQLite WAL/busy-timeout hygiene, covering/partial indexes, `sqlite_stat1` planner guidance, retention/pruning policies, and maintenance automation.
- **Lane 4 (`repair/lane4-strip-ceremony`)**: Removal of redundant submission/approval ceremony and dead metadata wrappers across submission and orchestration boundaries.

---

## 2. Lane 1 Architecture: Tier-2 Content-Addressed Blob Store

### 2.1 On-Disk Layout

All externalized large payloads live under a single content-addressed, gzip-compressed hierarchy rooted at `$BMS_DATA_DIR`:

```text
$BMS_DATA_DIR/blobs/sha256/<aa>/<sha256>.<ext>.gz
```

- `<sha256>`: lowercase 64-hex SHA-256 digest of the **uncompressed canonical payload bytes** (canonical UTF-8 JSON with `sort_keys=True, separators=(',', ':')` for JSON blobs; UTF-8 bytes for text/A3M blobs; raw bytes for binary blobs).
- `<aa>`: two-character hex shard prefix (`sha256[:2]`) to keep directory fan-out bounded.
- `<ext>`: sanitized lowercase extension (`json`, `a3m`, `txt`, `bin`, etc.).
- Compression: gzip with deterministic `mtime=0` so identical uncompressed content produces identical compressed artifacts.

### 2.2 Write & Read Safety Invariants

- **Atomic writes**: Every write creates a hidden sibling temp file in the destination shard directory (`mkstemp`), flushes, sets `0o600`, and atomically promotes via `os.replace()`. Existing non-symlink regular blobs are deduplicated in place.
- **Read verification**: Every read rejects symlinks, decompresses gzip, and recomputes SHA-256 over the uncompressed bytes against the expected digest. Corrupt gzip streams or mismatched digests fail closed with `ValueError`.
- **Structured reference envelope**:

```json
{
  "__bms_blob_ref__": true,
  "sha256": "<64-hex>",
  "ext": "json",
  "encoding": "gzip",
  "kind": "json",
  "size_bytes": 128400,
  "compressed_bytes": 14210,
  "rel_path": "blobs/sha256/<aa>/<sha256>.json.gz",
  "summary": {}
}
```

### 2.3 Public API (`platform/api/services/storage_blobs.py`)

- `BLOB_REF_KEY = "__bms_blob_ref__"`
- `is_blob_ref(value)`
- `store_blob_json(payload, ...)` / `load_blob_json(ref_or_sha256, ...)`
- `store_blob_text(text, ext="txt", ...)` / `load_blob_text(ref_or_sha256, ...)`
- `compact_large_value(value, threshold_bytes=16384, ...)`
- `hydrate_if_blob_ref(value, ...)`
- `gc_unreferenced_blobs(referenced_sha256s, grace_seconds=604800, dry_run=True)` — protects unreferenced blobs younger than the 7-day grace window (default `604800` seconds) to avoid racing with in-flight submissions or uncommitted transactions.

### 2.4 Integration with `remote_execution/manifest_store.py`

`manifest_store.put_json()` delegates default-root writes to `storage_blobs.store_blob_json()` so remote manifests, artifact rosters, execution-plan approvals, and native generation manifests all share one compressed deduplicated store. `manifest_store.get_json()` checks the unified gzipped blob store first and transparently falls back to legacy uncompressed `$BMS_DATA_DIR/remote-execution/<namespace>/v1/<aa>/<sha256>.json` files with identical symlink and SHA-256 verification.

---

## 3. Portable Relative Path Resolution (`platform/api/services/storage_paths.py`)

### 3.1 Active Data Root Resolution

`get_data_dir()` resolves the active data root in priority order: explicit `data_dir` argument -> `$BMS_DATA_DIR` -> `$BMS_DATA_ROOT` -> `paths.get_data_root()` (which honors `$BMS_DATA`, `install_profile.json`, and `~/.biomodstack`).

### 3.2 Path Helpers

- `to_relative_storage_path(path, *, data_dir=None, legacy_roots=None)`: converts paths under `$BMS_DATA_DIR` or recognized legacy roots into normalized POSIX relative paths (`bms_results/...`, `blobs/sha256/...`, `inputs/...`). Paths outside managed storage are returned unchanged unless `strict=True`.
- `rebase_legacy_path(path, *, data_dir=None, legacy_roots=None)`: maps historical host paths such as `/home/dalab/.biomodstack-dev/...`, `/home/dalab/.biomodstack/...`, `/var/lib/biomodstack/...`, `/srv/biomodstack-dev/...`, or any user home `.biomodstack*` directory onto the active `$BMS_DATA_DIR`.
- `resolve_storage_path(path, *, data_dir=None, legacy_roots=None)`: resolves relative paths against `$BMS_DATA_DIR` (rejecting `..` escapes), prefers an existing rebased path under the active `$BMS_DATA_DIR` over a stale legacy host path, falls back to existing external absolute paths, and rebases missing legacy paths to the active `$BMS_DATA_DIR`.

---

## 4. Write-Boundary Deduplication & Bloat Elimination

| Boundary | Legacy Failure Mode | Repair Behavior |
| --- | --- | --- |
| `job_submission.py` inline MSAs | Multi-MB `unpairedMsa` / `pairedMsa` strings persisted in `jobs.params` and `complex_components` | Externalized to `blobs/sha256/<aa>/<sha256>.a3m.gz`; rewritten to `unpairedMsaPath` / `pairedMsaPath` (empty/tiny sentinel strings preserved) |
| `job_submission.py` `core_protein_requested_params` | Unbounded `deepcopy()` duplicated `params` verbatim in `jobs.provenance` | Payloads `> 8192` bytes stored as `__bms_blob_ref__` + compact scalar summary; transparently hydrated by `nextflow.py`, `gpu_orchestrator.py`, `core_protein_execution_settings.py`, `launch_contexts.py`, `project_job_cards.py` |
| `job_submission.py` family MSA rosters | Oversized `roster` and `_family_msa_requested` stored verbatim in `jobs.params` | Payloads `> 16384` bytes compacted via `compact_large_value()`; hydrated transparently by `family_msa` execution/remote/request adapters |
| `job_submission.py` paths | Hardcoded absolute `output_dir` and `source_selection_manifest_path` written to DB | Stored as portable `$BMS_DATA_DIR`-relative paths where safely under `$BMS_DATA_DIR`; resolved on filesystem access via `resolve_storage_path()` |
| `job_submission.py` `execution_plan_approval` | Mandatory 409 ceremony even when omitted; up to 4x inline copies of request/plan JSON in `jobs.provenance` | Opt-in: omitting `execution_plan_approval` no longer blocks submission; explicit approvals still validate digest and store compact summary + Tier-2 blob refs (`force_externalize=True`) |
| `conformational_mapping/{protenix,opendde}.py` | `_read_a3m_file()` expected raw local `Path` | Resolves paths via `storage_paths.resolve_storage_path()` and reads both plain `.a3m` and gzipped `.a3m.gz` transparently |
| `rfd4_proteina_results.py` | Multi-MB `native_generation_manifest` inlined in `job_artifacts.provenance` | Stores only compact `native_generation_manifest_summary`; reads `manifest.json` from resolved `storage_path` on demand (with Tier-2 blob fallback and legacy inline compatibility) |
| `result_ingester.py`, `nextflow.py`, `gpu_orchestrator.py` | Full parent `selection_manifest.designs` copied onto every child `Design.provenance` | Stores compact reference (`manifest_path` + `design_count` + non-`designs` metadata) on `Design.provenance`; hydrates `core_protein_requested_params` if blob-referenced |

---

## 5. Reversible Historical Backfill (`scripts/backfill_storage_repair.py`)

- **Default Dry-Run**: inspects `biomodstack.db` read-only in bounded batches, computes exact compression/deduplication savings, writes zero blobs and zero DB updates.
- **Safe Apply (`--apply --backup <path>`)**: requires `--backup <path>`, takes a consistent SQLite online backup (`sqlite3.Connection.backup`) before touching the target DB, then transactionally:
  1. Compacts historical `jobs.provenance.execution_plan_approval`, externalizes `jobs.provenance.core_protein_requested_params` (`> 8 KB`), externalizes inline `unpairedMsa`/`pairedMsa` in `jobs.params`, and compacts oversized `roster`/`_family_msa_requested` (`> 16 KB`).
  2. Replaces inline `job_artifacts.provenance.native_generation_manifest` with `native_generation_manifest_summary` + Tier-2 blob.
  3. Deduplicates `designs.provenance.selection_manifest` (dropping repeated `designs` arrays into one shared Tier-2 blob reference).
  4. Clears dead `designs.pae_matrix` (`NULL`).
  5. Rewrites absolute `$BMS_DATA_DIR` / legacy host paths across `jobs`, `designs`, `job_artifacts`, `conformational_mapping_*`, `input_files`, and `external_result_imports` to portable relative paths.
  6. When `--externalize-heavy-arrays` is passed, externalizes `designs.residue_plddt` and `designs.confidence_metrics.proteinbase.raw_evaluations` to Tier-2 blob refs (hydrated transparently on read in `routers/designs.py`).
- **Reversibility**: `--restore <backup_path>` restores the exact pre-backfill SQLite database atomically; `--apply` is strictly idempotent.

---

## 6. Verification & Acceptance Criteria

1. Unit tests verify atomic gzip writes, SHA-256 verification, tamper rejection, symlink refusal, `compact_large_value`/`hydrate_if_blob_ref`, and 7-day grace window GC.
2. Path tests verify relative conversion, legacy `/home/dalab/.biomodstack-dev/...` rebasing across relocated data dirs, and path-traversal rejection.
3. Integration tests verify write-boundary externalization in `job_submission`, `.a3m`/`.a3m.gz` + relative/legacy reads in `protenix` and `opendde`, summary-only `rfd4_proteina_results`, compact child `Design.provenance`, hydrated `core_protein_requested_params` in `nextflow`/`gpu_orchestrator`, and dry-run/apply/idempotency/restore of `scripts/backfill_storage_repair.py`.
4. Existing API test suites (`test_bloat_and_starvation_fixes.py`, `test_db_and_worker_perf_fixes.py`, `test_rfd4_proteina_service.py`, `test_rfd4_native_result_count.py`, `test_conformational_mapping_protenix.py`, `test_opendde_conformational_mapping.py`, `test_gpu_orchestrator_recovery.py`, `test_protenix_chemistry_lifecycle.py`, `test_wp06_requested_provenance.py`, etc.) pass cleanly.
