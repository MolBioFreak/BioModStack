"""Forward migration 52: re-inline per-Design Parquet JSON references into SQLite."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import sqlite3
from typing import TYPE_CHECKING, Any, Mapping

if TYPE_CHECKING:
    import pyarrow as pa

from services.scientific_artifacts.contracts import (
    ARTIFACT_REFERENCE_SCHEMA,
    ARTIFACT_ROW_REFERENCE_SCHEMA,
    reconstruct_envelope,
    require_artifact_reference,
    require_row_reference,
)
from services.scientific_artifacts.writer import (
    artifact_root,
    verified_artifact_snapshot,
)

_COMPACT_ROW_KEYS = frozenset({"schema", "v", "artifact_id", "p", "h", "z", "n", "i", "f"})
_EXPANDED_ROW_KEYS = frozenset(
    {
        "schema",
        "schema_version",
        "artifact_id",
        "relative_path",
        "content_sha256",
        "size_bytes",
        "row_count",
        "row_locator",
        "value_field",
    }
)
_ARTIFACT_SCHEMAS = frozenset({ARTIFACT_REFERENCE_SCHEMA, ARTIFACT_ROW_REFERENCE_SCHEMA})
_BINDER_ROLE_TOKENS = frozenset(
    {"binder", "antibody", "antibody_heavy", "antibody_light", "heavy", "light"}
)
_BINDER_PROFILES = frozenset({"antibody_backbone_v1", "ppiflow_maturation_v1"})


def _resolve_artifact_root(db_path: str | Path) -> Path:
    configured = os.getenv("BMS_SCIENTIFIC_ARTIFACT_ROOT", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    sibling = (Path(db_path).expanduser().resolve().parent / "scientific_artifacts").resolve()
    if sibling.is_dir():
        return sibling
    return artifact_root()


def _role_values(role_map: Mapping[str, Any]) -> list[str]:
    values: list[str] = []
    for key, value in role_map.items():
        values.append(str(key).strip().lower())
        if isinstance(value, Mapping):
            values.extend(_role_values(value))
        elif isinstance(value, (list, tuple, set)):
            values.extend(str(item).strip().lower() for item in value)
        elif value is not None:
            values.append(str(value).strip().lower())
    return values


def _compute_has_binder(role_map: Mapping[str, Any], review_profile_id: str | None) -> bool:
    role_tokens = set(_role_values(role_map))
    profile = str(review_profile_id or "").strip().lower()
    return bool((role_tokens & _BINDER_ROLE_TOKENS) or (profile in _BINDER_PROFILES))


class _CachedArtifactStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._tables: dict[tuple[str, str, str, int, int], tuple[pa.Table, dict[str, pa.ChunkedArray]]] = {}
        self._envelopes: dict[tuple[str, str, str, int, int], Any] = {}

    def _load(self, reference: Mapping[str, Any]) -> tuple[pa.Table, dict[str, pa.ChunkedArray], tuple[str, str, str, int, int]]:
        key = (
            str(reference["artifact_id"]),
            str(reference["relative_path"]),
            str(reference["content_sha256"]),
            int(reference["size_bytes"]),
            int(reference["row_count"]),
        )
        cached = self._tables.get(key)
        if cached is None:
            import pyarrow.parquet as pq

            with verified_artifact_snapshot(reference, root=self.root) as snapshot_path:
                table = pq.read_table(snapshot_path)
            if table.num_rows != int(reference["row_count"]):
                aid = reference["artifact_id"]
                exp = reference["row_count"]
                raise RuntimeError(
                    f"scientific artifact {aid} row_count mismatch: expected {exp}, got {table.num_rows}"
                )
            columns = {name: table.column(name) for name in table.column_names}
            cached = (table, columns)
            self._tables[key] = cached
        return cached[0], cached[1], key

    def _normalize_reference(self, mapping: Mapping[str, Any]) -> Mapping[str, Any]:
        if mapping.get("schema") == ARTIFACT_ROW_REFERENCE_SCHEMA:
            return require_row_reference(dict(mapping))
        return require_artifact_reference(mapping)

    def read_raw_row_field(self, mapping: Mapping[str, Any]) -> tuple[str, Any]:
        ref = self._normalize_reference(mapping)
        field = ref.get("value_field")
        if not isinstance(field, str) or not field:
            raise ValueError("row-bound artifact reference lacks value_field")
        table, columns, _ = self._load(ref)
        aid = ref["artifact_id"]
        if field not in columns:
            raise ValueError(f"row-bound artifact column {field!r} missing from {aid}")
        locator = int(ref["row_locator"])
        if locator < 0 or locator >= table.num_rows:
            raise ValueError(f"row-bound artifact reference points outside {aid}")
        return field, columns[field][locator].as_py()

    def resolve_reference(self, mapping: Mapping[str, Any]) -> Any:
        ref = self._normalize_reference(mapping)
        if "row_locator" not in ref:
            table, _, key = self._load(ref)
            if key not in self._envelopes:
                self._envelopes[key] = reconstruct_envelope([dict(row) for row in table.to_pylist()])
            return copy.deepcopy(self._envelopes[key])
        field, raw = self.read_raw_row_field(ref)
        if field.endswith("_json"):
            return json.loads(str(raw))
        return raw


def _resolve_nested(
    node: Any,
    *,
    store: _CachedArtifactStore,
    review_profile_id: str | None,
    depth: int = 0,
) -> Any:
    if depth > 8:
        raise RuntimeError("nested scientific artifact reference exceeded maximum resolution depth")
    if isinstance(node, dict):
        schema = node.get("schema")
        if schema in _ARTIFACT_SCHEMAS:
            has_extra_binder = (
                schema == ARTIFACT_ROW_REFERENCE_SCHEMA
                and "has_binder" in node
                and (frozenset(node.keys()) - {"has_binder"}) in (_COMPACT_ROW_KEYS, _EXPANDED_ROW_KEYS)
            )
            ref_dict = {k: v for k, v in node.items() if k != "has_binder"} if has_extra_binder else dict(node)
            materialized = store.resolve_reference(ref_dict)
            materialized = _resolve_nested(
                materialized,
                store=store,
                review_profile_id=review_profile_id,
                depth=depth + 1,
            )
            if has_extra_binder and isinstance(materialized, dict):
                return {
                    **materialized,
                    "has_binder": _compute_has_binder(materialized, review_profile_id),
                }
            return materialized
        return {
            key: _resolve_nested(
                val,
                store=store,
                review_profile_id=review_profile_id,
                depth=depth + 1,
            )
            for key, val in node.items()
        }
    if isinstance(node, list):
        return [
            _resolve_nested(
                item,
                store=store,
                review_profile_id=review_profile_id,
                depth=depth + 1,
            )
            for item in node
        ]
    return node


def _resolve_cell_json_text(
    raw_text: str,
    *,
    store: _CachedArtifactStore,
    review_profile_id: str | None,
) -> str:
    parsed = json.loads(raw_text)
    if (
        isinstance(parsed, dict)
        and parsed.get("schema") == ARTIFACT_ROW_REFERENCE_SCHEMA
        and frozenset(parsed.keys()) in (_COMPACT_ROW_KEYS, _EXPANDED_ROW_KEYS)
    ):
        field, raw_val = store.read_raw_row_field(parsed)
        if field.endswith("_json"):
            payload_text = str(raw_val)
            decoded = json.loads(payload_text)
            if "scientific-artifact-" not in payload_text:
                return payload_text
            resolved = _resolve_nested(
                decoded,
                store=store,
                review_profile_id=review_profile_id,
                depth=1,
            )
            return json.dumps(resolved, ensure_ascii=False, separators=(",", ":"), allow_nan=True)
    resolved = _resolve_nested(
        parsed,
        store=store,
        review_profile_id=review_profile_id,
        depth=0,
    )
    return json.dumps(resolved, ensure_ascii=False, separators=(",", ":"), allow_nan=True)


def _cleanup_retired_artifact_files(root: Path, relative_paths: list[str]) -> None:
    if not relative_paths or not root.is_dir():
        return
    resolved_root = root.resolve()
    leaf_dirs: set[Path] = set()
    for rel in set(relative_paths):
        candidate = resolved_root / rel
        try:
            resolved = candidate.resolve(strict=False)
            resolved.relative_to(resolved_root)
        except ValueError:
            continue
        if candidate.is_symlink():
            continue
        try:
            if candidate.is_file():
                os.chmod(candidate, 0o600)
                candidate.unlink()
                leaf_dirs.add(candidate.parent)
        except OSError:
            continue
    for leaf_dir in leaf_dirs:
        try:
            leaf_dir.resolve(strict=False).relative_to(resolved_root)
        except ValueError:
            continue
        if not any(leaf_dir.glob("*.parquet")):
            for sidecar in (".publication.lock", ".publication-ownership.json"):
                sp = leaf_dir / sidecar
                try:
                    if not sp.is_symlink() and sp.is_file():
                        sp.unlink()
                except OSError:
                    pass
        cur = leaf_dir
        while cur != resolved_root:
            try:
                cur.rmdir()
            except OSError:
                break
            cur = cur.parent


def _quote_ident(name: str) -> str:
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def migrate(db_path: str | Path) -> None:
    root = _resolve_artifact_root(db_path)
    store = _CachedArtifactStore(root)
    connection = sqlite3.connect(str(db_path), timeout=60)
    retired_paths: list[str] = []
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=60000")
        tables = {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "designs" not in tables:
            return
        design_cols = [
            str(row[1])
            for row in connection.execute("PRAGMA table_info('designs')").fetchall()
        ]
        if "id" not in design_cols:
            return
        has_profile = "review_profile_id" in design_cols
        candidate_cols = [col for col in design_cols if col != "id"]
        if not candidate_cols:
            return

        like_predicates = " OR ".join(
            f"{_quote_ident(col)} LIKE '%scientific-artifact-%'" for col in candidate_cols
        )
        where_ids_sql = f"SELECT id FROM designs WHERE {like_predicates} ORDER BY id"

        connection.execute("BEGIN IMMEDIATE")
        matching_ids = [str(row[0]) for row in connection.execute(where_ids_sql).fetchall()]
        select_cols = ["id"] + (["review_profile_id"] if has_profile else []) + [
            col for col in candidate_cols if col != "review_profile_id"
        ]
        quoted_select = ", ".join(_quote_ident(col) for col in select_cols)

        batch_size = 1000
        for offset in range(0, len(matching_ids), batch_size):
            batch_ids = matching_ids[offset : offset + batch_size]
            placeholders = ", ".join("?" for _ in batch_ids)
            rows = connection.execute(
                f"SELECT {quoted_select} FROM designs WHERE id IN ({placeholders})",
                batch_ids,
            ).fetchall()
            updates_by_cols: dict[tuple[str, ...], list[tuple[Any, ...]]] = {}
            for row in rows:
                row_map = dict(zip(select_cols, row))
                design_id = str(row_map["id"])
                raw_prof = row_map.get("review_profile_id") if has_profile else None
                profile_id = str(raw_prof) if raw_prof is not None else None
                changed_cols: list[str] = []
                changed_vals: list[Any] = []
                for col in candidate_cols:
                    val = row_map.get(col)
                    if isinstance(val, str) and "scientific-artifact-" in val:
                        resolved_text = _resolve_cell_json_text(
                            val,
                            store=store,
                            review_profile_id=profile_id,
                        )
                        if "scientific-artifact-" in resolved_text:
                            raise RuntimeError(
                                f"Design {design_id}.{col} retained nested scientific-artifact reference"
                            )
                        changed_cols.append(col)
                        changed_vals.append(resolved_text)
                if changed_cols:
                    col_key = tuple(changed_cols)
                    updates_by_cols.setdefault(col_key, []).append((*changed_vals, design_id))

            for col_key, param_rows in updates_by_cols.items():
                set_clause = ", ".join(f"{_quote_ident(col)} = ?" for col in col_key)
                connection.executemany(
                    f"UPDATE designs SET {set_clause} WHERE id = ?",
                    param_rows,
                )

        remaining = connection.execute(f"{where_ids_sql} LIMIT 1").fetchone()
        if remaining is not None:
            raise RuntimeError(
                f"designs row {remaining[0]!r} still contains a scientific-artifact reference"
            )

        if "scientific_payload_migrations" in tables:
            connection.execute(
                "DELETE FROM scientific_payload_migrations WHERE source_table = 'designs'"
            )
        if "scientific_artifact_receipts" in tables:
            if "scientific_payload_migrations" in tables:
                retired_rows = connection.execute(
                    """
                    SELECT artifact_id, relative_path
                    FROM scientific_artifact_receipts
                    WHERE owner_kind IN ('design_field', 'design_json_field')
                      AND (
                          relative_path IS NULL
                          OR relative_path NOT IN (
                              SELECT relative_path
                              FROM scientific_artifact_receipts
                              WHERE owner_kind NOT IN ('design_field', 'design_json_field')
                                AND relative_path IS NOT NULL
                          )
                      )
                      AND artifact_id NOT IN (
                          SELECT artifact_id
                          FROM scientific_payload_migrations
                          WHERE artifact_id IS NOT NULL
                      )
                    """
                ).fetchall()
            else:
                retired_rows = connection.execute(
                    """
                    SELECT artifact_id, relative_path
                    FROM scientific_artifact_receipts
                    WHERE owner_kind IN ('design_field', 'design_json_field')
                      AND (
                          relative_path IS NULL
                          OR relative_path NOT IN (
                              SELECT relative_path
                              FROM scientific_artifact_receipts
                              WHERE owner_kind NOT IN ('design_field', 'design_json_field')
                                AND relative_path IS NOT NULL
                          )
                      )
                    """
                ).fetchall()
            retired_ids = [(str(r[0]),) for r in retired_rows]
            retired_paths = [str(r[1]) for r in retired_rows if r[1]]
            if retired_ids:
                connection.executemany(
                    "DELETE FROM scientific_artifact_receipts WHERE artifact_id = ?",
                    retired_ids,
                )

        violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise sqlite3.IntegrityError(
                f"inline_design_json_artifacts foreign-key violations: {violations!r}"
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

    _cleanup_retired_artifact_files(root, retired_paths)


__all__ = ["migrate"]
