from __future__ import annotations

from datetime import datetime
import math
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    UniqueConstraint,
    delete as sa_delete,
    func,
    select,
)
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from database import Base

_UPSERT_CHUNK_SIZE = 150
_MAX_TEXT_LEN = 512


class DesignMetric(Base):
    """Normalized per-design scalar/text metric row shared across all models & analyses."""

    __tablename__ = "design_metrics"

    id = Column(Integer, primary_key=True, autoincrement=True)
    design_id = Column(String(36), ForeignKey("designs.id", ondelete="CASCADE"), nullable=False)
    namespace = Column(String(64), nullable=False)
    metric_key = Column(String(128), nullable=False)
    value_num = Column(Float, nullable=True)
    value_text = Column(String(_MAX_TEXT_LEN), nullable=True)
    unit = Column(String(64), nullable=True)
    producer_version = Column(String(128), nullable=True)
    analysis_run_id = Column(String(36), nullable=True, index=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("design_id", "namespace", "metric_key", name="uq_design_metrics_design_ns_key"),
        Index("ix_design_metrics_ns_key_val", "namespace", "metric_key", "value_num"),
        Index("ix_design_metrics_design_ns", "design_id", "namespace"),
    )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "design_id": self.design_id,
            "namespace": self.namespace,
            "metric_key": self.metric_key,
            "value_num": self.value_num,
            "value_text": self.value_text,
            "unit": self.unit,
            "producer_version": self.producer_version,
            "analysis_run_id": self.analysis_run_id,
            "updated_at": self.updated_at.isoformat() if isinstance(self.updated_at, datetime) else self.updated_at,
        }


class JobMetric(Base):
    """Normalized per-job aggregate/summary metric row shared across all models & analyses."""

    __tablename__ = "job_metrics"

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False)
    namespace = Column(String(64), nullable=False)
    metric_key = Column(String(128), nullable=False)
    value_num = Column(Float, nullable=True)
    value_text = Column(String(_MAX_TEXT_LEN), nullable=True)
    summary_json = Column(JSON(none_as_null=True), nullable=True)
    analysis_run_id = Column(String(36), nullable=True, index=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("job_id", "namespace", "metric_key", name="uq_job_metrics_job_ns_key"),
        Index("ix_job_metrics_job_ns", "job_id", "namespace"),
        Index("ix_job_metrics_ns_key_val", "namespace", "metric_key", "value_num"),
    )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "job_id": self.job_id,
            "namespace": self.namespace,
            "metric_key": self.metric_key,
            "value_num": self.value_num,
            "value_text": self.value_text,
            "summary_json": self.summary_json,
            "analysis_run_id": self.analysis_run_id,
            "updated_at": self.updated_at.isoformat() if isinstance(self.updated_at, datetime) else self.updated_at,
        }


METRIC_TABLES = (DesignMetric.__table__, JobMetric.__table__)


def _clean_str(value: Any, *, max_len: int) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:max_len]


def _clean_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _split_metric_value(entry: Mapping[str, Any]) -> tuple[Optional[float], Optional[str]]:
    has_explicit_num = "value_num" in entry and entry.get("value_num") is not None
    has_explicit_text = "value_text" in entry and entry.get("value_text") is not None
    if has_explicit_num or has_explicit_text:
        value_num = _clean_float(entry.get("value_num"))
        value_text = _clean_str(entry.get("value_text"), max_len=_MAX_TEXT_LEN)
        return value_num, value_text

    raw = entry.get("value")
    if raw is None:
        return None, None
    if isinstance(raw, bool):
        return (1.0 if raw else 0.0), ("true" if raw else "false")
    if isinstance(raw, (int, float)):
        return _clean_float(raw), None
    parsed = _clean_float(raw)
    if parsed is not None:
        return parsed, None
    return None, _clean_str(raw, max_len=_MAX_TEXT_LEN)


def _is_missing_metric_table_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return (
        ("no such table" in msg or "does not exist" in msg)
        and ("design_metrics" in msg or "job_metrics" in msg)
    )


async def ensure_metric_tables(bind_or_session: AsyncSession | AsyncEngine | AsyncConnection) -> None:
    """Create design_metrics and job_metrics tables if absent (portable across SQLite/PostgreSQL)."""
    if isinstance(bind_or_session, AsyncSession):
        conn = await bind_or_session.connection()
        await conn.run_sync(lambda sync_conn: Base.metadata.create_all(sync_conn, tables=list(METRIC_TABLES), checkfirst=True))
    elif isinstance(bind_or_session, AsyncEngine):
        async with bind_or_session.begin() as conn:
            await conn.run_sync(lambda sync_conn: Base.metadata.create_all(sync_conn, tables=list(METRIC_TABLES), checkfirst=True))
    elif isinstance(bind_or_session, AsyncConnection):
        await bind_or_session.run_sync(
            lambda sync_conn: Base.metadata.create_all(sync_conn, tables=list(METRIC_TABLES), checkfirst=True)
        )
    else:
        raise TypeError(f"Unsupported bind_or_session type: {type(bind_or_session)!r}")


def _chunked(rows: Sequence[Dict[str, Any]], size: int = _UPSERT_CHUNK_SIZE) -> Iterable[Sequence[Dict[str, Any]]]:
    for idx in range(0, len(rows), size):
        yield rows[idx : idx + size]


async def upsert_design_metrics(
    session: AsyncSession,
    design_id: Optional[str],
    metrics: Iterable[Mapping[str, Any]],
    *,
    default_namespace: Optional[str] = None,
    producer_version: Optional[str] = None,
    analysis_run_id: Optional[str] = None,
    commit: bool = False,
) -> int:
    """Idempotently upsert normalized DesignMetric rows (portable SQLite/PostgreSQL).

    When ``design_id`` is None, each item in ``metrics`` must carry its own ``design_id``.
    Does not commit unless ``commit=True`` so callers stay atomic within an existing transaction.
    """
    now = datetime.utcnow()
    deduped: Dict[tuple[str, str, str], Dict[str, Any]] = {}
    for raw_item in metrics:
        if not isinstance(raw_item, Mapping):
            continue
        row_design_id = _clean_str(raw_item.get("design_id") or design_id, max_len=36)
        namespace = _clean_str(raw_item.get("namespace") or default_namespace, max_len=64)
        metric_key = _clean_str(raw_item.get("metric_key") or raw_item.get("key"), max_len=128)
        if not row_design_id or not namespace or not metric_key:
            continue
        value_num, value_text = _split_metric_value(raw_item)
        if value_num is None and value_text is None:
            continue
        deduped[(row_design_id, namespace, metric_key)] = {
            "design_id": row_design_id,
            "namespace": namespace,
            "metric_key": metric_key,
            "value_num": value_num,
            "value_text": value_text,
            "unit": _clean_str(raw_item.get("unit"), max_len=64),
            "producer_version": _clean_str(raw_item.get("producer_version") or producer_version, max_len=128),
            "analysis_run_id": _clean_str(raw_item.get("analysis_run_id") or analysis_run_id, max_len=36),
            "updated_at": now,
        }

    if not deduped:
        return 0

    rows = list(deduped.values())
    conn = await session.connection()
    dialect_name = (conn.dialect.name or "").lower()

    if dialect_name == "sqlite":
        for chunk in _chunked(rows):
            stmt = sqlite.insert(DesignMetric).values(chunk)
            stmt = stmt.on_conflict_do_update(
                index_elements=["design_id", "namespace", "metric_key"],
                set_={
                    "value_num": stmt.excluded.value_num,
                    "value_text": stmt.excluded.value_text,
                    "unit": func.coalesce(stmt.excluded.unit, DesignMetric.unit),
                    "producer_version": func.coalesce(stmt.excluded.producer_version, DesignMetric.producer_version),
                    "analysis_run_id": func.coalesce(stmt.excluded.analysis_run_id, DesignMetric.analysis_run_id),
                    "updated_at": stmt.excluded.updated_at,
                },
            )
            await session.execute(stmt)
    elif dialect_name == "postgresql":
        for chunk in _chunked(rows):
            stmt = postgresql.insert(DesignMetric).values(chunk)
            stmt = stmt.on_conflict_do_update(
                index_elements=["design_id", "namespace", "metric_key"],
                set_={
                    "value_num": stmt.excluded.value_num,
                    "value_text": stmt.excluded.value_text,
                    "unit": func.coalesce(stmt.excluded.unit, DesignMetric.unit),
                    "producer_version": func.coalesce(stmt.excluded.producer_version, DesignMetric.producer_version),
                    "analysis_run_id": func.coalesce(stmt.excluded.analysis_run_id, DesignMetric.analysis_run_id),
                    "updated_at": stmt.excluded.updated_at,
                },
            )
            await session.execute(stmt)
    else:
        design_ids = sorted({row["design_id"] for row in rows})
        existing_result = await session.execute(
            select(DesignMetric).where(DesignMetric.design_id.in_(design_ids))
        )
        existing_map = {
            (m.design_id, m.namespace, m.metric_key): m
            for m in existing_result.scalars().all()
        }
        for row in rows:
            key = (row["design_id"], row["namespace"], row["metric_key"])
            existing = existing_map.get(key)
            if existing is not None:
                existing.value_num = row["value_num"]
                existing.value_text = row["value_text"]
                if row["unit"] is not None:
                    existing.unit = row["unit"]
                if row["producer_version"] is not None:
                    existing.producer_version = row["producer_version"]
                if row["analysis_run_id"] is not None:
                    existing.analysis_run_id = row["analysis_run_id"]
                existing.updated_at = row["updated_at"]
            else:
                session.add(DesignMetric(**row))
        await session.flush()

    if commit:
        await session.commit()
    return len(rows)


async def upsert_job_metrics(
    session: AsyncSession,
    job_id: Optional[str],
    metrics: Iterable[Mapping[str, Any]],
    *,
    default_namespace: Optional[str] = None,
    analysis_run_id: Optional[str] = None,
    commit: bool = False,
) -> int:
    """Idempotently upsert normalized JobMetric rows (portable SQLite/PostgreSQL).

    When ``job_id`` is None, each item in ``metrics`` must carry its own ``job_id``.
    Does not commit unless ``commit=True``.
    """
    now = datetime.utcnow()
    deduped: Dict[tuple[str, str, str], Dict[str, Any]] = {}
    for raw_item in metrics:
        if not isinstance(raw_item, Mapping):
            continue
        row_job_id = _clean_str(raw_item.get("job_id") or job_id, max_len=36)
        namespace = _clean_str(raw_item.get("namespace") or default_namespace, max_len=64)
        metric_key = _clean_str(raw_item.get("metric_key") or raw_item.get("key"), max_len=128)
        if not row_job_id or not namespace or not metric_key:
            continue
        value_num, value_text = _split_metric_value(raw_item)
        summary_json = raw_item.get("summary_json")
        if value_num is None and value_text is None and summary_json is None:
            continue
        deduped[(row_job_id, namespace, metric_key)] = {
            "job_id": row_job_id,
            "namespace": namespace,
            "metric_key": metric_key,
            "value_num": value_num,
            "value_text": value_text,
            "summary_json": summary_json,
            "analysis_run_id": _clean_str(raw_item.get("analysis_run_id") or analysis_run_id, max_len=36),
            "updated_at": now,
        }

    if not deduped:
        return 0

    rows = list(deduped.values())
    conn = await session.connection()
    dialect_name = (conn.dialect.name or "").lower()

    if dialect_name == "sqlite":
        for chunk in _chunked(rows):
            stmt = sqlite.insert(JobMetric).values(chunk)
            stmt = stmt.on_conflict_do_update(
                index_elements=["job_id", "namespace", "metric_key"],
                set_={
                    "value_num": stmt.excluded.value_num,
                    "value_text": stmt.excluded.value_text,
                    "summary_json": func.coalesce(stmt.excluded.summary_json, JobMetric.summary_json),
                    "analysis_run_id": func.coalesce(stmt.excluded.analysis_run_id, JobMetric.analysis_run_id),
                    "updated_at": stmt.excluded.updated_at,
                },
            )
            await session.execute(stmt)
    elif dialect_name == "postgresql":
        for chunk in _chunked(rows):
            stmt = postgresql.insert(JobMetric).values(chunk)
            stmt = stmt.on_conflict_do_update(
                index_elements=["job_id", "namespace", "metric_key"],
                set_={
                    "value_num": stmt.excluded.value_num,
                    "value_text": stmt.excluded.value_text,
                    "summary_json": func.coalesce(stmt.excluded.summary_json, JobMetric.summary_json),
                    "analysis_run_id": func.coalesce(stmt.excluded.analysis_run_id, JobMetric.analysis_run_id),
                    "updated_at": stmt.excluded.updated_at,
                },
            )
            await session.execute(stmt)
    else:
        job_ids = sorted({row["job_id"] for row in rows})
        existing_result = await session.execute(select(JobMetric).where(JobMetric.job_id.in_(job_ids)))
        existing_map = {
            (m.job_id, m.namespace, m.metric_key): m
            for m in existing_result.scalars().all()
        }
        for row in rows:
            key = (row["job_id"], row["namespace"], row["metric_key"])
            existing = existing_map.get(key)
            if existing is not None:
                existing.value_num = row["value_num"]
                existing.value_text = row["value_text"]
                if row["summary_json"] is not None:
                    existing.summary_json = row["summary_json"]
                if row["analysis_run_id"] is not None:
                    existing.analysis_run_id = row["analysis_run_id"]
                existing.updated_at = row["updated_at"]
            else:
                session.add(JobMetric(**row))
        await session.flush()

    if commit:
        await session.commit()
    return len(rows)


async def query_design_metrics(
    session: AsyncSession,
    *,
    design_id: Optional[str] = None,
    design_ids: Optional[Iterable[str]] = None,
    namespace: Optional[str] = None,
    namespaces: Optional[Iterable[str]] = None,
    metric_key: Optional[str] = None,
    metric_keys: Optional[Iterable[str]] = None,
    analysis_run_id: Optional[str] = None,
    min_value: Optional[float] = None,
    max_value: Optional[float] = None,
    limit: Optional[int] = None,
    tolerate_missing_table: bool = False,
) -> List[DesignMetric]:
    stmt = select(DesignMetric)
    if design_id is not None:
        stmt = stmt.where(DesignMetric.design_id == str(design_id))
    if design_ids is not None:
        id_list = [str(item) for item in design_ids if item]
        if not id_list:
            return []
        stmt = stmt.where(DesignMetric.design_id.in_(id_list))
    if namespace is not None:
        stmt = stmt.where(DesignMetric.namespace == str(namespace))
    if namespaces is not None:
        ns_list = [str(item) for item in namespaces if item]
        if not ns_list:
            return []
        stmt = stmt.where(DesignMetric.namespace.in_(ns_list))
    if metric_key is not None:
        stmt = stmt.where(DesignMetric.metric_key == str(metric_key))
    if metric_keys is not None:
        key_list = [str(item) for item in metric_keys if item]
        if not key_list:
            return []
        stmt = stmt.where(DesignMetric.metric_key.in_(key_list))
    if analysis_run_id is not None:
        stmt = stmt.where(DesignMetric.analysis_run_id == str(analysis_run_id))
    if min_value is not None:
        stmt = stmt.where(DesignMetric.value_num >= float(min_value))
    if max_value is not None:
        stmt = stmt.where(DesignMetric.value_num <= float(max_value))
    stmt = stmt.order_by(DesignMetric.design_id.asc(), DesignMetric.namespace.asc(), DesignMetric.metric_key.asc())
    if limit is not None and limit > 0:
        stmt = stmt.limit(int(limit))
    try:
        result = await session.execute(stmt)
        return list(result.scalars().all())
    except OperationalError as exc:
        if tolerate_missing_table and _is_missing_metric_table_error(exc):
            return []
        raise


async def query_design_metrics_grouped(
    session: AsyncSession,
    design_ids: Iterable[str],
    *,
    namespace: Optional[str] = None,
    include_metadata: bool = False,
    tolerate_missing_table: bool = True,
) -> Dict[str, Dict[str, Dict[str, Any]]]:
    id_list = [str(item) for item in design_ids if item]
    if not id_list:
        return {}
    rows = await query_design_metrics(
        session,
        design_ids=id_list,
        namespace=namespace,
        tolerate_missing_table=tolerate_missing_table,
    )
    grouped: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for row in rows:
        by_ns = grouped.setdefault(row.design_id, {})
        bucket = by_ns.setdefault(row.namespace, {})
        if include_metadata:
            bucket[row.metric_key] = {
                "value_num": row.value_num,
                "value_text": row.value_text,
                "unit": row.unit,
                "producer_version": row.producer_version,
                "analysis_run_id": row.analysis_run_id,
            }
        else:
            bucket[row.metric_key] = row.value_num if row.value_num is not None else row.value_text
    return grouped


async def query_job_metrics(
    session: AsyncSession,
    *,
    job_id: Optional[str] = None,
    job_ids: Optional[Iterable[str]] = None,
    namespace: Optional[str] = None,
    namespaces: Optional[Iterable[str]] = None,
    metric_key: Optional[str] = None,
    metric_keys: Optional[Iterable[str]] = None,
    analysis_run_id: Optional[str] = None,
    limit: Optional[int] = None,
    tolerate_missing_table: bool = False,
) -> List[JobMetric]:
    stmt = select(JobMetric)
    if job_id is not None:
        stmt = stmt.where(JobMetric.job_id == str(job_id))
    if job_ids is not None:
        id_list = [str(item) for item in job_ids if item]
        if not id_list:
            return []
        stmt = stmt.where(JobMetric.job_id.in_(id_list))
    if namespace is not None:
        stmt = stmt.where(JobMetric.namespace == str(namespace))
    if namespaces is not None:
        ns_list = [str(item) for item in namespaces if item]
        if not ns_list:
            return []
        stmt = stmt.where(JobMetric.namespace.in_(ns_list))
    if metric_key is not None:
        stmt = stmt.where(JobMetric.metric_key == str(metric_key))
    if metric_keys is not None:
        key_list = [str(item) for item in metric_keys if item]
        if not key_list:
            return []
        stmt = stmt.where(JobMetric.metric_key.in_(key_list))
    if analysis_run_id is not None:
        stmt = stmt.where(JobMetric.analysis_run_id == str(analysis_run_id))
    stmt = stmt.order_by(JobMetric.job_id.asc(), JobMetric.namespace.asc(), JobMetric.metric_key.asc())
    if limit is not None and limit > 0:
        stmt = stmt.limit(int(limit))
    try:
        result = await session.execute(stmt)
        return list(result.scalars().all())
    except OperationalError as exc:
        if tolerate_missing_table and _is_missing_metric_table_error(exc):
            return []
        raise


async def query_job_metrics_grouped(
    session: AsyncSession,
    job_ids: Iterable[str],
    *,
    namespace: Optional[str] = None,
    tolerate_missing_table: bool = True,
) -> Dict[str, Dict[str, Dict[str, Any]]]:
    id_list = [str(item) for item in job_ids if item]
    if not id_list:
        return {}
    rows = await query_job_metrics(
        session,
        job_ids=id_list,
        namespace=namespace,
        tolerate_missing_table=tolerate_missing_table,
    )
    grouped: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for row in rows:
        by_ns = grouped.setdefault(row.job_id, {})
        bucket = by_ns.setdefault(row.namespace, {})
        entry: Dict[str, Any] = {}
        if row.value_num is not None:
            entry["value_num"] = row.value_num
        if row.value_text is not None:
            entry["value_text"] = row.value_text
        if row.summary_json is not None:
            entry["summary_json"] = row.summary_json
        if row.analysis_run_id is not None:
            entry["analysis_run_id"] = row.analysis_run_id
        bucket[row.metric_key] = entry if len(entry) > 1 or row.summary_json is not None else (
            row.value_num if row.value_num is not None else row.value_text
        )
    return grouped


def _chunk_ids(ids: Sequence[str], size: int = 400) -> Iterable[Sequence[str]]:
    for idx in range(0, len(ids), size):
        yield ids[idx : idx + size]


async def delete_design_metrics_for_design_ids(
    session: AsyncSession,
    design_ids: Iterable[str],
    *,
    tolerate_missing_table: bool = True,
) -> int:
    """Explicitly delete design_metrics rows for the given design IDs (works even if FK pragmas are off)."""
    clean_ids = sorted({str(item).strip() for item in design_ids if item and str(item).strip()})
    if not clean_ids:
        return 0
    total = 0
    try:
        for chunk in _chunk_ids(clean_ids):
            res = await session.execute(
                sa_delete(DesignMetric).where(DesignMetric.design_id.in_(chunk))
            )
            total += int(res.rowcount or 0)
    except OperationalError as exc:
        if tolerate_missing_table and _is_missing_metric_table_error(exc):
            return 0
        raise
    return total


async def delete_design_metrics_for_job_ids(
    session: AsyncSession,
    job_ids: Iterable[str],
    *,
    tolerate_missing_table: bool = True,
) -> int:
    """Explicitly delete design_metrics rows for all designs belonging to the given job IDs."""
    from database import Design

    clean_job_ids = sorted({str(item).strip() for item in job_ids if item and str(item).strip()})
    if not clean_job_ids:
        return 0
    total = 0
    try:
        for chunk in _chunk_ids(clean_job_ids):
            design_subq = select(Design.id).where(Design.job_id.in_(chunk))
            res = await session.execute(
                sa_delete(DesignMetric).where(DesignMetric.design_id.in_(design_subq))
            )
            total += int(res.rowcount or 0)
    except OperationalError as exc:
        if tolerate_missing_table and _is_missing_metric_table_error(exc):
            return 0
        raise
    return total


async def delete_job_metrics_for_job_ids(
    session: AsyncSession,
    job_ids: Iterable[str],
    *,
    tolerate_missing_table: bool = True,
) -> int:
    """Explicitly delete job_metrics rows for the given job IDs (works even if FK pragmas are off)."""
    clean_job_ids = sorted({str(item).strip() for item in job_ids if item and str(item).strip()})
    if not clean_job_ids:
        return 0
    total = 0
    try:
        for chunk in _chunk_ids(clean_job_ids):
            res = await session.execute(
                sa_delete(JobMetric).where(JobMetric.job_id.in_(chunk))
            )
            total += int(res.rowcount or 0)
    except OperationalError as exc:
        if tolerate_missing_table and _is_missing_metric_table_error(exc):
            return 0
        raise
    return total
