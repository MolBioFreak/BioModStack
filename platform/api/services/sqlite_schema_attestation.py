"""Portable database schema verification helpers (SQLite + PostgreSQL).

Replaces brittle sqlite_master trigger-existence and DDL-byte-matching checks
with portable table, column, and index verification so trigger-free schemas
work identically across SQLite and PostgreSQL.
"""
from __future__ import annotations

from collections.abc import Collection, Mapping
import sqlite3
from typing import Any

from sqlalchemy import inspect as sa_inspect


def sqlite_master_sql_identity(sql: object) -> str:
    """Preserve stored SQL text except outer whitespace and one trailing semicolon."""
    normalized = str(sql or "").strip()
    if normalized.endswith(";"):
        normalized = normalized[:-1].rstrip()
    return normalized


def _is_raw_sqlite_connection(connection: Any) -> bool:
    return isinstance(connection, sqlite3.Connection)


def _quote_sqlite_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def list_schema_tables(connection: Any) -> set[str]:
    """Return non-internal user table names portably across SQLite and SQLAlchemy."""
    if _is_raw_sqlite_connection(connection):
        return {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
    inspector = sa_inspect(connection)
    return {str(name) for name in inspector.get_table_names() if not str(name).startswith("sqlite_")}


def list_table_columns(connection: Any, table_name: str) -> set[str]:
    """Return column names for ``table_name`` portably across SQLite and SQLAlchemy."""
    if _is_raw_sqlite_connection(connection):
        quoted = _quote_sqlite_ident(table_name)
        return {
            str(row[1])
            for row in connection.execute(f"PRAGMA table_xinfo({quoted})").fetchall()
        }
    inspector = sa_inspect(connection)
    return {str(col["name"]) for col in inspector.get_columns(table_name)}


def list_table_indexes(connection: Any, table_name: str) -> set[str]:
    """Return non-autoindex index names for ``table_name`` portably."""
    if _is_raw_sqlite_connection(connection):
        quoted = _quote_sqlite_ident(table_name)
        return {
            str(row[1])
            for row in connection.execute(f"PRAGMA index_list({quoted})").fetchall()
            if row[1] and not str(row[1]).startswith("sqlite_autoindex_")
        }
    inspector = sa_inspect(connection)
    return {
        str(idx["name"])
        for idx in inspector.get_indexes(table_name)
        if idx.get("name")
    }


def list_sqlite_triggers(connection: Any) -> list[str]:
    """Return sorted trigger names on SQLite, or an empty list on non-SQLite backends."""
    if _is_raw_sqlite_connection(connection):
        return [
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' ORDER BY name"
            ).fetchall()
        ]
    dialect = getattr(connection, "dialect", None)
    if getattr(dialect, "name", None) == "sqlite":
        from sqlalchemy import text

        return [
            str(row[0])
            for row in connection.execute(
                text("SELECT name FROM sqlite_master WHERE type = 'trigger' ORDER BY name")
            ).fetchall()
        ]
    return []


def verify_portable_schema(
    connection: Any,
    *,
    required_tables: Mapping[str, Collection[str]],
    required_indexes: Collection[str] = (),
    check_unexpected_tables: bool = False,
    allowed_extra_tables: Collection[str] = (),
) -> dict[str, Any]:
    """Verify required tables, columns, and indexes without asserting SQLite triggers or DDL text."""
    actual_tables = list_schema_tables(connection)
    missing_tables: list[str] = []
    missing_columns: dict[str, list[str]] = {}
    observed_indexes: set[str] = set()

    for table_name, expected_cols in required_tables.items():
        if table_name not in actual_tables:
            missing_tables.append(str(table_name))
            continue
        actual_cols = list_table_columns(connection, table_name)
        missing = sorted(set(expected_cols) - actual_cols)
        if missing:
            missing_columns[str(table_name)] = missing
        if required_indexes:
            observed_indexes.update(list_table_indexes(connection, table_name))

    missing_tables.sort()
    missing_indexes = sorted(set(required_indexes) - observed_indexes) if required_indexes else []

    unexpected_tables: list[str] = []
    if check_unexpected_tables:
        allowed = set(required_tables) | set(allowed_extra_tables)
        unexpected_tables = sorted(actual_tables - allowed)

    triggers = list_sqlite_triggers(connection)
    ok = not (missing_tables or missing_columns or missing_indexes or unexpected_tables)
    return {
        "ok": ok,
        "missing_tables": missing_tables,
        "missing_columns": missing_columns,
        "missing_indexes": missing_indexes,
        "unexpected_tables": unexpected_tables,
        "trigger_count": len(triggers),
    }


__all__ = [
    "list_schema_tables",
    "list_sqlite_triggers",
    "list_table_columns",
    "list_table_indexes",
    "sqlite_master_sql_identity",
    "verify_portable_schema",
]
