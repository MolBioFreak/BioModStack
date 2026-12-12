"""Database dialect abstraction, SQLite WAL hygiene, and row-size guardrails.

Supports zero-ops local SQLite (default) and optional PostgreSQL via BMS_DATABASE_URL.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
import json
import logging
import os
from pathlib import Path
import re
from typing import Any, AsyncIterator, Callable, Collection

from sqlalchemy import BigInteger, Boolean, JSON, String, event, inspect as sa_inspect, text
from sqlalchemy.engine import Connection, Dialect, Engine
from sqlalchemy.engine.url import make_url
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    create_async_engine,
)
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.visitors import InternalTraversal

logger = logging.getLogger("bms.db.dialect")
row_budget_logger = logging.getLogger("bms.db.row_budget")

SQLITE_DEFAULT_SYNCHRONOUS = "NORMAL"
SQLITE_ALLOWED_SYNCHRONOUS = frozenset({"OFF", "NORMAL", "FULL", "EXTRA", "0", "1", "2", "3"})
SQLITE_BUSY_TIMEOUT_MS = 30_000
SQLITE_JOURNAL_SIZE_LIMIT_BYTES = 67_108_864  # 64 MiB
SQLITE_CACHE_SIZE_KIB = -64_000  # 64 MiB
SQLITE_TEMP_STORE = "MEMORY"
SQLITE_MMAP_SIZE_BYTES = 268_435_456  # 256 MiB
SQLITE_ANALYSIS_LIMIT = 400

ROW_SIZE_WARN_BYTES = 64 * 1024
ROW_SIZE_ERROR_BYTES = 256 * 1024
HOT_ROW_BUDGET_TABLES = frozenset({
    "jobs",
    "designs",
    "job_artifacts",
    "execution_targets",
    "audit_events",
})
STRICT_ROW_BUDGET_ENV = "BMS_STRICT_ROW_BUDGET"
_SIMPLE_JSON_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def resolve_database_url(
    url: str | None = None,
    *,
    async_driver: bool = True,
    data_dir: str | Path | None = None,
) -> str:
    """Resolve the core database URL for SQLite (default) or PostgreSQL (BMS_DATABASE_URL)."""
    raw = (
        (url or "").strip()
        or os.environ.get("BMS_DATABASE_URL", "").strip()
        or os.environ.get("DATABASE_URL", "").strip()
    )
    if not raw:
        if data_dir is not None:
            db_path = Path(data_dir).expanduser().resolve() / "biomodstack.db"
        else:
            from paths import get_db_path
            db_path = get_db_path()
        scheme = "sqlite+aiosqlite" if async_driver else "sqlite"
        return f"{scheme}:///{db_path}"

    if raw.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://"):]

    if async_driver:
        if raw.startswith("postgresql://"):
            return "postgresql+asyncpg://" + raw[len("postgresql://"):]
        if raw.startswith("postgresql+psycopg://"):
            return "postgresql+asyncpg://" + raw[len("postgresql+psycopg://"):]
        if raw.startswith("postgresql+psycopg2://"):
            return "postgresql+asyncpg://" + raw[len("postgresql+psycopg2://"):]
        if raw.startswith("sqlite://") and not raw.startswith("sqlite+aiosqlite://"):
            return "sqlite+aiosqlite://" + raw[len("sqlite://"):]
        return raw

    # Sync driver URL (e.g., Alembic or synchronous maintenance/backup)
    if raw.startswith("postgresql+asyncpg://"):
        return "postgresql+psycopg://" + raw[len("postgresql+asyncpg://"):]
    if raw.startswith("postgresql://"):
        return "postgresql+psycopg://" + raw[len("postgresql://"):]
    if raw.startswith("sqlite+aiosqlite://"):
        return "sqlite://" + raw[len("sqlite+aiosqlite://"):]
    return raw


def resolve_sync_database_url(
    url: str | None = None,
    *,
    data_dir: str | Path | None = None,
) -> str:
    """Resolve a synchronous SQLAlchemy database URL suitable for Alembic/CLI."""
    return resolve_database_url(url, async_driver=False, data_dir=data_dir)


def dialect_name_from_url(url: str) -> str:
    """Return canonical SQLAlchemy backend name (e.g. 'sqlite' or 'postgresql')."""
    return make_url(url).get_backend_name()


def is_sqlite_url(url: str) -> bool:
    return dialect_name_from_url(url) == "sqlite"


def is_postgresql_url(url: str) -> bool:
    return dialect_name_from_url(url) == "postgresql"


def _extract_dialect_name(target: Any) -> str:
    if isinstance(target, str):
        return dialect_name_from_url(target)
    if isinstance(target, Dialect):
        return target.name
    if isinstance(target, (AsyncEngine, Engine, AsyncConnection, Connection)):
        return target.dialect.name
    if isinstance(target, (AsyncSession, Session)):
        bind = target.bind
        if bind is None:
            bind = target.get_bind()
        return bind.dialect.name
    dialect = getattr(target, "dialect", None)
    if dialect is not None and hasattr(dialect, "name"):
        return str(dialect.name)
    bind = getattr(target, "bind", None)
    if bind is not None:
        bind_dialect = getattr(bind, "dialect", None)
        if bind_dialect is not None and hasattr(bind_dialect, "name"):
            return str(bind_dialect.name)
    raise TypeError(f"Cannot determine SQL dialect from {type(target).__name__}")


def is_sqlite_dialect(target: Any) -> bool:
    return _extract_dialect_name(target) == "sqlite"


def is_postgresql_dialect(target: Any) -> bool:
    return _extract_dialect_name(target) == "postgresql"


def sqlite_path_from_url(url: str) -> Path | None:
    """Return the resolved filesystem Path for a file-backed SQLite URL, or None."""
    parsed = make_url(url)
    if parsed.get_backend_name() != "sqlite":
        return None
    database = parsed.database
    if not database or database == ":memory:":
        return None
    return Path(database).expanduser().resolve()


def redact_database_url(url: str) -> str:
    """Return URL string with any password redacted for safe logging."""
    try:
        return make_url(url).render_as_string(hide_password=True)
    except Exception:
        return "<invalid-database-url>"


def resolve_sqlite_synchronous(override: str | None = None) -> str:
    """Resolve SQLite synchronous pragma value from override or BMS_SQLITE_SYNCHRONOUS."""
    raw = (
        override
        if override is not None
        else os.environ.get("BMS_SQLITE_SYNCHRONOUS", SQLITE_DEFAULT_SYNCHRONOUS)
    )
    normalized = str(raw or SQLITE_DEFAULT_SYNCHRONOUS).strip().upper()
    if normalized not in SQLITE_ALLOWED_SYNCHRONOUS:
        raise ValueError(
            f"Invalid BMS_SQLITE_SYNCHRONOUS value {raw!r}; "
            f"expected one of {sorted(SQLITE_ALLOWED_SYNCHRONOUS)}"
        )
    return normalized


def sqlite_connection_pragmas(*, synchronous: str | None = None) -> tuple[str, ...]:
    """Return the canonical ordered PRAGMA statements applied to every SQLite connection."""
    sync_mode = resolve_sqlite_synchronous(synchronous)
    return (
        f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}",
        "PRAGMA journal_mode=WAL",
        f"PRAGMA synchronous={sync_mode}",
        "PRAGMA foreign_keys=ON",
        f"PRAGMA journal_size_limit={SQLITE_JOURNAL_SIZE_LIMIT_BYTES}",
        f"PRAGMA cache_size={SQLITE_CACHE_SIZE_KIB}",
        f"PRAGMA temp_store={SQLITE_TEMP_STORE}",
        f"PRAGMA mmap_size={SQLITE_MMAP_SIZE_BYTES}",
    )


def apply_sqlite_pragmas(
    dbapi_connection: Any,
    *,
    synchronous: str | None = None,
    register_sha256: bool = True,
) -> None:
    """Apply standard BioModStack SQLite WAL & performance pragmas on a DBAPI connection."""
    if register_sha256:
        from migrations.sqlite_sha256 import register_sqlite_sha256
        register_sqlite_sha256(dbapi_connection)
    pragmas = sqlite_connection_pragmas(synchronous=synchronous)
    cursor = dbapi_connection.cursor()
    try:
        for stmt in pragmas:
            try:
                cursor.execute(stmt)
            except Exception as exc:
                if stmt == "PRAGMA journal_mode=WAL" and "readonly" in str(exc).lower():
                    continue
                raise
    finally:
        cursor.close()


def configure_engine_dialect(
    engine: AsyncEngine | Engine,
    *,
    synchronous: str | None = None,
    register_sha256: bool = True,
    explicit_begin: bool = False,
) -> AsyncEngine | Engine:
    """Attach dialect-specific connection listeners (SQLite WAL pragmas) idempotently."""
    sync_engine = engine.sync_engine if isinstance(engine, AsyncEngine) else engine
    if sync_engine.dialect.name != "sqlite":
        return engine
    if getattr(sync_engine, "_bms_sqlite_pragmas_installed", False):
        return engine

    @event.listens_for(sync_engine, "connect")
    def _on_sqlite_connect(dbapi_connection, _connection_record):
        if explicit_begin:
            dbapi_connection.isolation_level = None
        apply_sqlite_pragmas(
            dbapi_connection,
            synchronous=synchronous,
            register_sha256=register_sha256,
        )

    if explicit_begin:
        @event.listens_for(sync_engine, "begin")
        def _on_sqlite_begin(conn):
            conn.exec_driver_sql("BEGIN")

    setattr(sync_engine, "_bms_sqlite_pragmas_installed", True)
    return engine


def create_bms_async_engine(
    url: str | None = None,
    *,
    json_serializer: Callable[[Any], str] | None = None,
    register_sha256: bool = True,
    synchronous: str | None = None,
    explicit_begin: bool = False,
    data_dir: str | Path | None = None,
    **extra_kwargs: Any,
) -> AsyncEngine:
    """Create a configured AsyncEngine for either SQLite (WAL) or PostgreSQL."""
    resolved_url = resolve_database_url(url, async_driver=True, data_dir=data_dir)
    kwargs: dict[str, Any] = {"echo": False}
    kwargs.update(extra_kwargs)

    if is_sqlite_url(resolved_url):
        connect_args = dict(kwargs.get("connect_args") or {})
        connect_args.setdefault("timeout", SQLITE_BUSY_TIMEOUT_MS / 1000.0)
        kwargs["connect_args"] = connect_args
        if json_serializer is not None:
            kwargs.setdefault("json_serializer", json_serializer)
    elif is_postgresql_url(resolved_url):
        kwargs.setdefault("pool_pre_ping", True)
        if json_serializer is not None:
            kwargs.setdefault("json_serializer", json_serializer)
    else:
        if json_serializer is not None:
            kwargs.setdefault("json_serializer", json_serializer)

    engine = create_async_engine(resolved_url, **kwargs)
    configure_engine_dialect(
        engine,
        synchronous=synchronous,
        register_sha256=register_sha256,
        explicit_begin=explicit_begin,
    )
    return engine


def _sqlite_driver_in_transaction(conn: AsyncConnection) -> bool:
    try:
        sync_conn = conn._proxied  # type: ignore[attr-defined]
        dbapi_conn = sync_conn.connection.driver_connection
        return bool(getattr(dbapi_conn, "in_transaction", False))
    except Exception:
        return False


@asynccontextmanager
async def write_transaction(session: AsyncSession) -> AsyncIterator[AsyncSession]:
    """Portable write transaction context manager.

    Uses BEGIN IMMEDIATE on SQLite (preventing read->write upgrade deadlocks) and
    a standard transaction on PostgreSQL. Falls back to a SAVEPOINT (begin_nested)
    when the session already owns an open transaction.
    """
    if session.in_transaction():
        async with session.begin_nested():
            yield session
        return

    bind = session.bind or session.get_bind()
    if bind.dialect.name == "sqlite":
        conn = await session.connection()
        if not _sqlite_driver_in_transaction(conn):
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise
        return

    async with session.begin():
        yield session


def _normalize_json_keys(keys: tuple[str, ...]) -> tuple[str, ...]:
    if not keys:
        raise ValueError("json_text requires at least one key")
    if len(keys) == 1 and isinstance(keys[0], str) and keys[0].startswith("$."):
        parts = tuple(p for p in keys[0][2:].split(".") if p)
        if not parts:
            raise ValueError(f"Invalid JSON path: {keys[0]!r}")
        return parts
    normalized: list[str] = []
    for key in keys:
        if not isinstance(key, str) or not key:
            raise ValueError(f"JSON path keys must be non-empty strings, got {key!r}")
        normalized.append(key)
    return tuple(normalized)


def _escape_sql_literal(value: str) -> str:
    return value.replace("'", "''")


def _sqlite_json_path(keys: tuple[str, ...]) -> str:
    segments: list[str] = []
    for key in keys:
        if _SIMPLE_JSON_KEY_RE.fullmatch(key):
            segments.append(f".{key}")
        else:
            quoted = json.dumps(key)
            segments.append(f".{quoted}")
    return "$" + "".join(segments)


class JsonText(ColumnElement[str]):
    """Portable SQLAlchemy expression extracting a JSON text field across SQLite and PostgreSQL."""

    type = String()
    inherit_cache = True
    _traverse_internals = [
        ("element", InternalTraversal.dp_clauseelement),
        ("keys", InternalTraversal.dp_plain_obj),
    ]

    def __init__(self, column: Any, *keys: str) -> None:
        self.element = column
        self.keys = _normalize_json_keys(keys)


@compiles(JsonText)
@compiles(JsonText, "sqlite")
def _compile_json_text_sqlite(element: JsonText, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    path = _escape_sql_literal(_sqlite_json_path(element.keys))
    return f"json_extract({col_sql}, '{path}')"


def _pg_json_base(element_expr: Any, col_sql: str, *, force_jsonb: bool = False) -> str:
    if force_jsonb:
        return f"({col_sql})::jsonb"
    col_type = getattr(element_expr, "type", None)
    if isinstance(col_type, JSON):
        return col_sql
    return f"({col_sql})::jsonb"


def _pg_json_path_expr(element_expr: Any, col_sql: str, keys: tuple[str, ...], *, force_jsonb: bool = False) -> str:
    chain = _pg_json_base(element_expr, col_sql, force_jsonb=force_jsonb)
    for key in keys:
        escaped = _escape_sql_literal(key)
        chain = f"{chain} -> '{escaped}'"
    return chain


def _pg_json_text_expr(element_expr: Any, col_sql: str, keys: tuple[str, ...]) -> str:
    base = _pg_json_base(element_expr, col_sql, force_jsonb=False)
    if len(keys) == 1:
        leaf = _escape_sql_literal(keys[0])
        return f"({base} ->> '{leaf}')"
    chain = base
    for intermediate in keys[:-1]:
        escaped = _escape_sql_literal(intermediate)
        chain = f"{chain} -> '{escaped}'"
    leaf = _escape_sql_literal(keys[-1])
    return f"({chain} ->> '{leaf}')"


@compiles(JsonText, "postgresql")
def _compile_json_text_postgresql(element: JsonText, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    return _pg_json_text_expr(element.element, col_sql, element.keys)


def json_text(column: Any, *keys: str) -> JsonText:
    """Build a portable JSON text extraction SQL expression for SQLite and PostgreSQL.

    Examples:
        json_text(Job.provenance, 'remote_execution_assignment', 'policy')
        json_text(Job.params, 'permanent_delete_cleanup')
        json_text(Job.provenance, '$.remote_diagnostics.state')
    """
    return JsonText(column, *keys)


class JsonType(ColumnElement[str]):
    """Portable SQLAlchemy expression returning JSON value type across SQLite and PostgreSQL."""

    type = String()
    inherit_cache = True
    _traverse_internals = [
        ("element", InternalTraversal.dp_clauseelement),
        ("keys", InternalTraversal.dp_plain_obj),
    ]

    def __init__(self, column: Any, *keys: str) -> None:
        self.element = column
        self.keys = _normalize_json_keys(keys) if keys else ()


@compiles(JsonType)
@compiles(JsonType, "sqlite")
def _compile_json_type_sqlite(element: JsonType, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    if not element.keys:
        return f"json_type({col_sql})"
    path = _escape_sql_literal(_sqlite_json_path(element.keys))
    return f"json_type({col_sql}, '{path}')"


@compiles(JsonType, "postgresql")
def _compile_json_type_postgresql(element: JsonType, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    target = _pg_json_path_expr(element.element, col_sql, element.keys, force_jsonb=True)
    return f"jsonb_typeof({target})"


def json_type(column: Any, *keys: str) -> JsonType:
    """Build a portable JSON type expression (SQLite json_type / PostgreSQL jsonb_typeof)."""
    return JsonType(column, *keys)


class JsonInt(ColumnElement[int]):
    """Portable SQLAlchemy expression extracting an integer JSON field."""

    type = BigInteger()
    inherit_cache = True
    _traverse_internals = [
        ("element", InternalTraversal.dp_clauseelement),
        ("keys", InternalTraversal.dp_plain_obj),
    ]

    def __init__(self, column: Any, *keys: str) -> None:
        self.element = column
        self.keys = _normalize_json_keys(keys)


@compiles(JsonInt)
@compiles(JsonInt, "sqlite")
def _compile_json_int_sqlite(element: JsonInt, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    path = _escape_sql_literal(_sqlite_json_path(element.keys))
    return f"json_extract({col_sql}, '{path}')"


@compiles(JsonInt, "postgresql")
def _compile_json_int_postgresql(element: JsonInt, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    text_expr = _pg_json_text_expr(element.element, col_sql, element.keys)
    return f"NULLIF({text_expr}, '')::bigint"


def json_int(column: Any, *keys: str) -> JsonInt:
    """Build a portable JSON integer extraction expression."""
    return JsonInt(column, *keys)


class JsonArrayLength(ColumnElement[int]):
    """Portable SQLAlchemy expression returning JSON array length across SQLite and PostgreSQL."""

    type = BigInteger()
    inherit_cache = True
    _traverse_internals = [
        ("element", InternalTraversal.dp_clauseelement),
        ("keys", InternalTraversal.dp_plain_obj),
    ]

    def __init__(self, column: Any, *keys: str) -> None:
        self.element = column
        self.keys = _normalize_json_keys(keys) if keys else ()


@compiles(JsonArrayLength)
@compiles(JsonArrayLength, "sqlite")
def _compile_json_array_length_sqlite(element: JsonArrayLength, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    if not element.keys:
        return f"json_array_length({col_sql})"
    path = _escape_sql_literal(_sqlite_json_path(element.keys))
    return f"json_array_length({col_sql}, '{path}')"


@compiles(JsonArrayLength, "postgresql")
def _compile_json_array_length_postgresql(element: JsonArrayLength, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    arr = _pg_json_path_expr(element.element, col_sql, element.keys, force_jsonb=True)
    return f"CASE WHEN jsonb_typeof({arr}) = 'array' THEN jsonb_array_length({arr})::bigint ELSE NULL END"


def json_array_length(column: Any, *keys: str) -> JsonArrayLength:
    """Build a portable JSON array-length SQL expression."""
    return JsonArrayLength(column, *keys)


class JsonBoolIsTrue(ColumnElement[bool]):
    """Portable boolean-true JSON predicate preserving SQLite partial-index syntax (`= 1`)."""

    type = Boolean()
    inherit_cache = True
    _is_implicitly_boolean = True
    _traverse_internals = [
        ("element", InternalTraversal.dp_clauseelement),
        ("keys", InternalTraversal.dp_plain_obj),
    ]

    def __init__(self, column: Any, *keys: str) -> None:
        self.element = column
        self.keys = _normalize_json_keys(keys)


@compiles(JsonBoolIsTrue)
@compiles(JsonBoolIsTrue, "sqlite")
def _compile_json_bool_is_true_sqlite(element: JsonBoolIsTrue, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    path = _escape_sql_literal(_sqlite_json_path(element.keys))
    return f"json_extract({col_sql}, '{path}') = 1"


@compiles(JsonBoolIsTrue, "postgresql")
def _compile_json_bool_is_true_postgresql(element: JsonBoolIsTrue, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    text_expr = _pg_json_text_expr(element.element, col_sql, element.keys)
    return f"({text_expr} IN ('true', '1'))"


def json_bool_is_true(column: Any, *keys: str) -> JsonBoolIsTrue:
    """Build a portable predicate matching JSON true/1 (preserves SQLite `= 1` partial indexes)."""
    return JsonBoolIsTrue(column, *keys)


class JsonBoolIsFalseOrMissing(ColumnElement[bool]):
    """Portable boolean-false-or-missing JSON predicate across SQLite and PostgreSQL."""

    type = Boolean()
    inherit_cache = True
    _is_implicitly_boolean = True
    _traverse_internals = [
        ("element", InternalTraversal.dp_clauseelement),
        ("keys", InternalTraversal.dp_plain_obj),
    ]

    def __init__(self, column: Any, *keys: str) -> None:
        self.element = column
        self.keys = _normalize_json_keys(keys)


@compiles(JsonBoolIsFalseOrMissing)
@compiles(JsonBoolIsFalseOrMissing, "sqlite")
def _compile_json_bool_false_or_missing_sqlite(element: JsonBoolIsFalseOrMissing, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    path = _escape_sql_literal(_sqlite_json_path(element.keys))
    return f"coalesce(json_extract({col_sql}, '{path}'), 0) = 0"


@compiles(JsonBoolIsFalseOrMissing, "postgresql")
def _compile_json_bool_false_or_missing_postgresql(element: JsonBoolIsFalseOrMissing, compiler, **kw) -> str:
    col_sql = compiler.process(element.element, **kw)
    text_expr = _pg_json_text_expr(element.element, col_sql, element.keys)
    return f"(COALESCE({text_expr}, 'false') IN ('false', '0', ''))"


def json_bool_is_false_or_missing(column: Any, *keys: str) -> JsonBoolIsFalseOrMissing:
    """Build a portable predicate matching JSON false/0/null/missing."""
    return JsonBoolIsFalseOrMissing(column, *keys)


def insert_ignore(table: Any, values: dict[str, Any], *, target: Any = "sqlite") -> Any:
    """Build a portable INSERT ... ON CONFLICT DO NOTHING statement for SQLite or PostgreSQL."""
    dialect_name = target if isinstance(target, str) and target in {"sqlite", "postgresql"} else _extract_dialect_name(target)
    if dialect_name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        return pg_insert(table).values(**values).on_conflict_do_nothing()
    if dialect_name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert
        return sqlite_insert(table).values(**values).on_conflict_do_nothing()
    raise ValueError(f"insert_ignore does not support dialect {dialect_name!r}")


async def run_sqlite_maintenance(
    engine: AsyncEngine,
    idle: bool = False,
    *,
    optimize: bool = True,
    analysis_limit: int = SQLITE_ANALYSIS_LIMIT,
) -> dict[str, Any]:
    """Run non-destructive SQLite WAL checkpoint and bounded PRAGMA optimize.

    When idle=False: PRAGMA wal_checkpoint(PASSIVE).
    When idle=True:  PRAGMA wal_checkpoint(TRUNCATE).
    When optimize=True: PRAGMA analysis_limit=<analysis_limit>; PRAGMA optimize.
    No-op on non-SQLite dialects.
    """
    dialect_name = engine.dialect.name
    if dialect_name != "sqlite":
        return {
            "dialect": dialect_name,
            "skipped": True,
            "idle": bool(idle),
        }

    mode = "TRUNCATE" if idle else "PASSIVE"
    limit = max(1, int(analysis_limit))
    async with engine.connect() as conn:
        autocommit_conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        row = (await autocommit_conn.execute(text(f"PRAGMA wal_checkpoint({mode})"))).fetchone()
        busy = int(row[0]) if row is not None and len(row) >= 3 else -1
        log_frames = int(row[1]) if row is not None and len(row) >= 3 else -1
        checkpointed_frames = int(row[2]) if row is not None and len(row) >= 3 else -1
        if optimize:
            await autocommit_conn.execute(text(f"PRAGMA analysis_limit={limit}"))
            await autocommit_conn.execute(text("PRAGMA optimize"))

    return {
        "dialect": "sqlite",
        "skipped": False,
        "idle": bool(idle),
        "checkpoint_mode": mode,
        "busy": busy,
        "log_frames": log_frames,
        "checkpointed_frames": checkpointed_frames,
        "optimized": bool(optimize),
        "analysis_limit": limit if optimize else None,
    }


class RowPayloadBudgetError(ValueError):
    """Raised in strict mode when an ORM row exceeds the hot-table byte budget."""

    def __init__(
        self,
        *,
        table_name: str,
        row_bytes: int,
        limit_bytes: int,
        primary_key: Any = None,
        largest_columns: list[tuple[str, int]] | None = None,
    ) -> None:
        self.table_name = table_name
        self.row_bytes = int(row_bytes)
        self.limit_bytes = int(limit_bytes)
        self.primary_key = primary_key
        self.largest_columns = list(largest_columns or [])
        top = ", ".join(f"{col}={size}B" for col, size in self.largest_columns[:3])
        super().__init__(
            f"Row payload budget exceeded for table {table_name!r} (pk={primary_key!r}): "
            f"{self.row_bytes} bytes > limit {self.limit_bytes} bytes"
            + (f" [{top}]" if top else "")
        )


def strict_row_budget_enabled() -> bool:
    """Return True when BMS_STRICT_ROW_BUDGET requests hard rejection above 256KB."""
    return os.environ.get(STRICT_ROW_BUDGET_ENV, "").strip().lower() in {
        "1", "true", "yes", "on",
    }


def _estimate_value_bytes(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, (bytes, bytearray, memoryview)):
        return len(value)
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, (dict, list, tuple)):
        return len(json.dumps(value, separators=(",", ":"), default=str).encode("utf-8"))
    if isinstance(value, (bool, int, float)):
        return 8
    return len(str(value).encode("utf-8"))


def estimate_row_payload_bytes(instance: Any) -> tuple[int, list[tuple[str, int]]]:
    """Estimate serialized payload size of an ORM instance without triggering lazy loads."""
    state = sa_inspect(instance)
    column_keys = {attr.key for attr in state.mapper.column_attrs}
    loaded_dict = state.dict
    total = 0
    column_sizes: list[tuple[str, int]] = []
    for key in column_keys:
        if key not in loaded_dict:
            continue
        size = _estimate_value_bytes(loaded_dict[key])
        total += size
        if size > 0:
            column_sizes.append((key, size))
    column_sizes.sort(key=lambda item: (-item[1], item[0]))
    return total, column_sizes


def _primary_key_preview(instance: Any) -> Any:
    try:
        state = sa_inspect(instance)
        pk_vals = [state.dict.get(col.key) for col in state.mapper.primary_key]
        if len(pk_vals) == 1:
            return pk_vals[0]
        return tuple(pk_vals)
    except Exception:
        return None


def _build_before_flush_guard(
    *,
    warn_bytes: int,
    error_bytes: int,
    tables: frozenset[str],
    strict: bool | None,
):
    def _check_row_budgets(session: Session, _flush_context: Any, _instances: Any) -> None:
        candidates: list[Any] = list(session.new)
        for obj in session.dirty:
            if session.is_modified(obj, include_collections=False):
                candidates.append(obj)
        if not candidates:
            return

        enforce_strict = strict_row_budget_enabled() if strict is None else bool(strict)
        for obj in candidates:
            try:
                state = sa_inspect(obj)
            except Exception:
                continue
            table_name = getattr(state.mapper.persist_selectable, "name", None)
            if table_name not in tables:
                continue
            row_bytes, largest = estimate_row_payload_bytes(obj)
            if row_bytes <= warn_bytes:
                continue
            pk = _primary_key_preview(obj)
            top = ", ".join(f"{col}={size}B" for col, size in largest[:3])
            if row_bytes > error_bytes:
                row_budget_logger.warning(
                    "[ROW-BUDGET] Oversized row in %s (pk=%r): %d bytes > %d bytes (%s)",
                    table_name,
                    pk,
                    row_bytes,
                    error_bytes,
                    top,
                )
                if enforce_strict:
                    raise RowPayloadBudgetError(
                        table_name=table_name,
                        row_bytes=row_bytes,
                        limit_bytes=error_bytes,
                        primary_key=pk,
                        largest_columns=largest,
                    )
            else:
                row_budget_logger.warning(
                    "[ROW-BUDGET] Large row in %s (pk=%r): %d bytes > %d bytes warn threshold (%s)",
                    table_name,
                    pk,
                    row_bytes,
                    warn_bytes,
                    top,
                )

    return _check_row_budgets


def install_row_size_guard(
    session_factory_or_class: Any,
    *,
    warn_bytes: int = ROW_SIZE_WARN_BYTES,
    error_bytes: int = ROW_SIZE_ERROR_BYTES,
    tables: Collection[str] = HOT_ROW_BUDGET_TABLES,
    strict: bool | None = None,
) -> Any:
    """Install SQLAlchemy before_flush row-size guardrail on a session factory or class.

    Supports sessionmaker (sync or AsyncSession), async_sessionmaker, AsyncSession,
    and Session subclasses. Idempotent per target.
    """
    if getattr(session_factory_or_class, "_bms_row_size_guard_installed", False):
        return session_factory_or_class

    listener = _build_before_flush_guard(
        warn_bytes=int(warn_bytes),
        error_bytes=int(error_bytes),
        tables=frozenset(tables),
        strict=strict,
    )

    # Case 1: sync Session class
    if isinstance(session_factory_or_class, type) and issubclass(session_factory_or_class, Session):
        event.listen(session_factory_or_class, "before_flush", listener)
        setattr(session_factory_or_class, "_bms_row_size_guard_installed", True)
        return session_factory_or_class

    # Case 2: AsyncSession class
    if isinstance(session_factory_or_class, type) and issubclass(session_factory_or_class, AsyncSession):
        event.listen(session_factory_or_class.sync_session_class, "before_flush", listener)
        setattr(session_factory_or_class, "_bms_row_size_guard_installed", True)
        return session_factory_or_class

    # Case 3: async_sessionmaker or sessionmaker(..., class_=AsyncSession)
    factory_cls = getattr(session_factory_or_class, "class_", None)
    if isinstance(factory_cls, type) and issubclass(factory_cls, AsyncSession):
        base_sync_cls = session_factory_or_class.kw.get(
            "sync_session_class",
            factory_cls.sync_session_class,
        )
        guarded_sync_cls = type(
            f"_BmsGuarded{base_sync_cls.__name__}",
            (base_sync_cls,),
            {},
        )
        event.listen(guarded_sync_cls, "before_flush", listener)
        session_factory_or_class.kw["sync_session_class"] = guarded_sync_cls
        setattr(session_factory_or_class, "_bms_row_size_guard_installed", True)
        return session_factory_or_class

    # Case 4: sync sessionmaker
    if isinstance(session_factory_or_class, sessionmaker):
        event.listen(session_factory_or_class, "before_flush", listener)
        setattr(session_factory_or_class, "_bms_row_size_guard_installed", True)
        return session_factory_or_class

    raise TypeError(
        f"Unsupported target for install_row_size_guard: {type(session_factory_or_class).__name__}"
    )


__all__ = [
    "HOT_ROW_BUDGET_TABLES",
    "JsonArrayLength",
    "JsonBoolIsFalseOrMissing",
    "JsonBoolIsTrue",
    "JsonInt",
    "JsonText",
    "JsonType",
    "ROW_SIZE_ERROR_BYTES",
    "ROW_SIZE_WARN_BYTES",
    "RowPayloadBudgetError",
    "SQLITE_ANALYSIS_LIMIT",
    "SQLITE_BUSY_TIMEOUT_MS",
    "SQLITE_CACHE_SIZE_KIB",
    "SQLITE_DEFAULT_SYNCHRONOUS",
    "SQLITE_JOURNAL_SIZE_LIMIT_BYTES",
    "SQLITE_MMAP_SIZE_BYTES",
    "SQLITE_TEMP_STORE",
    "STRICT_ROW_BUDGET_ENV",
    "apply_sqlite_pragmas",
    "configure_engine_dialect",
    "create_bms_async_engine",
    "dialect_name_from_url",
    "estimate_row_payload_bytes",
    "insert_ignore",
    "install_row_size_guard",
    "is_postgresql_dialect",
    "is_postgresql_url",
    "is_sqlite_dialect",
    "is_sqlite_url",
    "json_array_length",
    "json_bool_is_false_or_missing",
    "json_bool_is_true",
    "json_int",
    "json_text",
    "json_type",
    "redact_database_url",
    "resolve_database_url",
    "resolve_sqlite_synchronous",
    "resolve_sync_database_url",
    "row_budget_logger",
    "run_sqlite_maintenance",
    "sqlite_connection_pragmas",
    "sqlite_path_from_url",
    "strict_row_budget_enabled",
    "write_transaction",
]
