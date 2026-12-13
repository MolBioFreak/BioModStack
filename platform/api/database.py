"""
Database models and initialization for BioModStack Control Platform.

Uses SQLAlchemy with async SQLite.
"""

from sqlalchemy import CheckConstraint, Column, String, Text, Integer, Float, Boolean, DateTime, Index, JSON, LargeBinary, ForeignKey, ForeignKeyConstraint, UniqueConstraint, column, desc, text, event, func, inspect, select
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import Session, sessionmaker, declarative_base, relationship
from sqlalchemy.types import TypeDecorator
from datetime import datetime, timezone
from contextvars import ContextVar
import asyncio
import json
import os
import sqlite3
import uuid
from paths import get_db_path, get_db_url
from db_dialect import (
    apply_sqlite_pragmas,
    create_bms_async_engine,
    install_row_size_guard,
    json_text,
    resolve_database_url,
    run_sqlite_maintenance,
    write_transaction,
)


# Database path - resolved via db_dialect / paths helper (honors BMS_DATABASE_URL)
DEFAULT_DB_PATH = get_db_path()
DATABASE_URL = resolve_database_url()
current_launch_context_id: ContextVar[str | None] = ContextVar("bms_launch_context_id", default=None)
LAUNCH_CONTEXT_BINDING_PROVENANCE_KEY = "launch_context_binding"
LAUNCH_CONTEXT_BINDING_PROVENANCE_SCHEMA = "bms.launch-context-core-binding.v1"
_SCIENTIFIC_JSON_INLINE_LIMIT = 256 * 1024


def launch_context_binding_ready(job: object) -> bool:
    provenance_value = getattr(job, "provenance", None)
    provenance = provenance_value if isinstance(provenance_value, dict) else {}
    launch_context_id = provenance.get("launch_context_id")
    if not isinstance(launch_context_id, str) or not launch_context_id:
        return True
    marker = provenance.get(LAUNCH_CONTEXT_BINDING_PROVENANCE_KEY)
    if not isinstance(marker, dict) or set(marker) != {
        "schema", "launch_context_id", "run_attempt_id", "canonical_job_id",
        "binding_receipt_sha256",
    }:
        return False
    digest = marker.get("binding_receipt_sha256")
    return bool(
        marker.get("schema") == LAUNCH_CONTEXT_BINDING_PROVENANCE_SCHEMA
        and marker.get("launch_context_id") == launch_context_id
        and isinstance(marker.get("run_attempt_id"), str)
        and marker.get("run_attempt_id")
        and marker.get("canonical_job_id") == str(getattr(job, "id", ""))
        and isinstance(digest, str)
        and len(digest) == 64
        and digest == digest.lower()
        and all(character in "0123456789abcdef" for character in digest)
    )

def _canonical_sqlite_json(value: object) -> str:
    """Serialize JSON evidence exactly as the SHA-256 persistence contract requires."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


engine = create_bms_async_engine(
    DATABASE_URL,
    json_serializer=_canonical_sqlite_json,
    register_sha256=False,
)

# Opt-in statement statistics. Statement work runs on aiosqlite worker threads,
# so a Python profile shows an idle event loop and cannot name the query.
# BMS_SQL_STATS_SECONDS=N logs, every N seconds, the ten statements with the
# most total time, with their count and slowest single run. Off unless set.
_sql_stats_seconds = float(os.environ.get("BMS_SQL_STATS_SECONDS") or 0)
if _sql_stats_seconds > 0:
    import logging
    import threading
    import time as _time

    _sql_stats: dict[str, list[float]] = {}
    _sql_stats_lock = threading.Lock()

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _sql_stats_before(conn, cursor, statement, params, context, executemany):
        context._bms_sql_started = _time.perf_counter()

    @event.listens_for(engine.sync_engine, "after_cursor_execute")
    def _sql_stats_after(conn, cursor, statement, params, context, executemany):
        elapsed_ms = (_time.perf_counter() - context._bms_sql_started) * 1000
        key = " ".join(statement.split())[:200]
        with _sql_stats_lock:
            total_count_max = _sql_stats.setdefault(key, [0.0, 0, 0.0])
            total_count_max[0] += elapsed_ms
            total_count_max[1] += 1
            total_count_max[2] = max(total_count_max[2], elapsed_ms)

    def _sql_stats_report():
        logger = logging.getLogger("bms.sql")
        while True:
            _time.sleep(_sql_stats_seconds)
            with _sql_stats_lock:
                top = sorted(_sql_stats.items(), key=lambda item: -item[1][0])[:10]
                _sql_stats.clear()
            for key, (total, count, slowest) in top:
                logger.warning("sql-stats total=%.0fms n=%d max=%.1fms %s", total, count, slowest, key)

    threading.Thread(target=_sql_stats_report, daemon=True, name="bms-sql-stats").start()

async_session = sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)
install_row_size_guard(async_session)

Base = declarative_base()


class LenientSQLiteDateTime(TypeDecorator):
    """SQLite datetime adapter tolerant of legacy RFC3339 ``Z`` strings.

    SQLAlchemy's SQLite ``DateTime`` processor accepts its own emitted
    ``YYYY-MM-DD HH:MM:SS.ffffff`` form but rejects rows imported as
    ``YYYY-MM-DDTHH:MM:SS.ffffffZ``. One such imported job row must not brick
    the whole jobs list. On PostgreSQL (and other non-SQLite dialects) this
    compiles to native ``DateTime`` (``TIMESTAMP WITHOUT TIME ZONE``).
    """

    impl = String
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "sqlite":
            return dialect.type_descriptor(String())
        return dialect.type_descriptor(DateTime())

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if dialect.name == "sqlite":
            if isinstance(value, datetime):
                return value.isoformat(sep=" ")
            return str(value)
        if isinstance(value, datetime):
            dt = value
        else:
            raw = str(value)
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                dt = datetime.fromisoformat(raw)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt

    def process_result_value(self, value, dialect):
        if value is None or isinstance(value, datetime):
            return value
        raw = str(value)
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return datetime.fromisoformat(raw)


class Job(Base):
    """Pipeline job record."""
    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_queue_status", "queue_status"),
        Index("ix_jobs_model_status", "model_id", "status"),
        Index("ix_jobs_queue_sched", "queue_status", "paused", desc("priority"), "created_at"),
        Index("ix_jobs_status_awaiting", "status", "awaiting_input"),
        Index(
            "ix_jobs_awaiting_true",
            "id",
            sqlite_where=text("awaiting_input = 1"),
            postgresql_where=text("awaiting_input IS TRUE"),
        ),
        Index(
            "ix_jobs_remote_state_active",
            "remote_state",
            sqlite_where=text("remote_state IN ('results_available', 'returning')"),
            postgresql_where=text("remote_state IN ('results_available', 'returning')"),
        ),
        Index(
            "ix_jobs_target_started_at",
            "execution_target_id",
            "started_at",
            sqlite_where=text("execution_target_id IS NOT NULL"),
            postgresql_where=text("execution_target_id IS NOT NULL"),
        ),
        Index(
            "ix_frustration_source",
            json_text(column("params"), "source_design_id"),
            json_text(column("params"), "source_job_id"),
            sqlite_where=text("model_id = 'pytorch_frustratometer'"),
            postgresql_where=text("model_id = 'pytorch_frustratometer'"),
        ),
    )
    
    id = Column(String(36), primary_key=True)
    name = Column(String(255), nullable=False)
    status = Column(String(50), nullable=False, default="queued")
    model_id = Column(String(50), nullable=False)
    mode = Column(String(100), nullable=False)  # monomer_denovo, binder_denovo, etc.
    params = Column(JSON, nullable=False)
    
    created_at = Column(LenientSQLiteDateTime, default=datetime.utcnow)
    started_at = Column(LenientSQLiteDateTime, nullable=True)
    completed_at = Column(LenientSQLiteDateTime, nullable=True)
    
    output_dir = Column(String(500), nullable=True)
    nextflow_run_id = Column(String(100), nullable=True)
    error_message = Column(Text, nullable=True)
    execution_target_id = Column(String(160), nullable=True, index=True)
    execution_source_revision = Column(String(64), nullable=True)
    execution_source_tree = Column(String(64), nullable=True)
    execution_bundle_sha256 = Column(String(64), nullable=True)
    remote_attempt_id = Column(String(64), nullable=True, index=True)
    remote_state = Column(String(32), nullable=True)
    
    # ═══════════════════════════════════════════════════════════════════════════
    # GPU ORCHESTRATOR: Queue Management
    # ═══════════════════════════════════════════════════════════════════════════
    batch_id = Column(String(36), nullable=True, index=True)  # Groups related jobs (UUID)
    batch_name = Column(String(255), nullable=True)  # Human-readable, auto-generated or user-set
    lineage_root_job_id = Column(String(36), nullable=True, index=True)  # Root job for this lineage branch
    stage_family = Column(String(64), nullable=True, index=True)  # e.g. rfantibody, fampnn, ppiflow
    stage_mode = Column(String(64), nullable=True, index=True)  # e.g. backbone_refine, maturation
    source_stage_job_id = Column(String(36), nullable=True, index=True)
    source_stage_family = Column(String(64), nullable=True, index=True)
    source_stage_mode = Column(String(64), nullable=True, index=True)
    source_selection_manifest_path = Column(String(500), nullable=True)
    source_selection_count = Column(Integer, nullable=True)
    selected_input_artifact_class = Column(String(64), nullable=True, index=True)
    selected_input_schema_version = Column(Integer, nullable=True)
    selection_source_type = Column(String(64), nullable=True)  # saved_dataset, selected_designs, etc.
    selection_source_job_id = Column(String(36), nullable=True, index=True)
    selection_dataset_name = Column(String(255), nullable=True)
    selected_loop_scope = Column(JSON, nullable=True)  # Selected loops / stage scope for re-orchestration
    provenance = Column(JSON, nullable=True)  # Optional lineage/provenance snapshot for the job
    saved_selection_sets = Column(JSON, default=list)
    queue_status = Column(String(20), nullable=False, default="queued")  # queued|running|completed|failed|paused
    paused = Column(Boolean, default=False)  # User manually paused this job
    pinned_gpu = Column(Integer, nullable=True)  # User override: force job to specific GPU (0-3)
    assigned_gpu = Column(Integer, nullable=True)  # Actual GPU when running
    assigned_gpus = Column(JSON, nullable=True)  # Ordered list of assigned GPU indices when running (multi-GPU sharding/CP)
    priority = Column(Integer, default=0)  # Higher = runs first
    
    # ═══════════════════════════════════════════════════════════════════════════
    # GPU ORCHESTRATOR: VRAM Estimation
    # ═══════════════════════════════════════════════════════════════════════════
    vram_estimate_mb = Column(Integer, nullable=True)  # Predicted VRAM need based on model + sequence
    sequence_length = Column(Integer, nullable=True)  # For VRAM calculation (longest chain)
    
    # ═══════════════════════════════════════════════════════════════════════════
    # GPU ORCHESTRATOR: OOM Recovery
    # ═══════════════════════════════════════════════════════════════════════════
    retry_count = Column(Integer, default=0)  # How many times this job has been retried
    max_retries = Column(Integer, default=2)  # User-configurable retry limit
    oom_tolerance = Column(String(20), default="allow")  # 'allow' = auto-retry, 'approve' = wait for user
    
    # ═══════════════════════════════════════════════════════════════════════════
    # MSA BATCH: Parent-Child Job Linking
    # ═══════════════════════════════════════════════════════════════════════════
    parent_job_id = Column(String(36), nullable=True, index=True)  # MSA job that spawned this inference job
    job_phase = Column(String(20), default="inference")  # 'msa_generation' or 'inference'
    msa_sequences = Column(JSON, nullable=True)  # For MSA batch jobs: list of sequences to process
    msa_manifest_path = Column(String(500), nullable=True)  # Path to MSA outputs manifest
    
    # ═══════════════════════════════════════════════════════════════════════════
    # ORCHESTRATOR CHILD JOBS: Spawn-Wait-Aggregate Pattern
    # ═══════════════════════════════════════════════════════════════════════════
    child_stage = Column(String(50), nullable=True)  # Stage this child handles: 'rfantibody', 'fampnn', 'boltz2'
    child_output_dir = Column(String(500), nullable=True)  # Absolute path to child's outputs for aggregation
    aggregated_by_parent = Column(Boolean, default=False)  # Flag to prevent double-collection
    child_design_count = Column(Integer, nullable=True)  # Number of designs/sequences this child processed
    
    # ═══════════════════════════════════════════════════════════════════════════
    # STAGE CHECKPOINTING: Multi-stage pipeline tracking
    # ═══════════════════════════════════════════════════════════════════════════
    current_stage = Column(String(50), nullable=True)  # Currently running stage: 'rfantibody', 'fampnn', etc.
    stage_progress = Column(String(20), nullable=True)  # Granular progress: '5/30', '12/100', etc.
    stage_work_dir = Column(String(500), nullable=True)  # Current Nextflow work directory for log parsing
    completed_stages = Column(JSON, default=list)  # List of completed stages: ['rfantibody', 'fampnn']
    stage_outputs = Column(JSON, default=dict)  # Stage output paths: {'rfantibody': ['path/to/design_0.pdb', ...]}
    awaiting_input = Column(Boolean, default=False)
    awaiting_stage = Column(String(50), nullable=True)
    awaiting_payload = Column(JSON, default=dict)
    decision_history = Column(JSON, default=list)
    
    # Relationship to designs
    designs = relationship("Design", back_populates="job", cascade="all, delete-orphan")


class ExecutionTarget(Base):
    """One operator-activated execution-only worker target."""

    __tablename__ = "execution_targets"
    __table_args__ = (
        UniqueConstraint(
            "provider",
            "provider_instance_id",
            name="uq_execution_target_provider_instance",
        ),
        CheckConstraint("length(trim(provider)) > 0", name="ck_execution_target_provider"),
        Index("ix_execution_targets_provider_state", "provider", "state"),
        Index("ix_execution_targets_active", "active", "state"),
        Index(
            "ix_execution_targets_leased_nonnull",
            "leased_job_id",
            sqlite_where=text("leased_job_id IS NOT NULL"),
            postgresql_where=text("leased_job_id IS NOT NULL"),
        ),
    )

    id = Column(String(160), primary_key=True)
    provider = Column(String(32), nullable=False)
    provider_instance_id = Column(String(128), nullable=False)
    name = Column(String(255), nullable=True)
    state = Column(String(32), nullable=False, default="discovered")
    active = Column(Boolean, nullable=False, default=False)
    host = Column(String(255), nullable=True)
    port = Column(Integer, nullable=True)
    username = Column(String(64), nullable=True)
    remote_root = Column(String(500), nullable=False, default="/opt/biomodstack")
    host_key_sha256 = Column(String(64), nullable=True)
    capabilities = Column(JSON, nullable=False, default=dict)
    pricing = Column(JSON, nullable=False, default=dict)
    provider_metadata = Column(JSON, nullable=False, default=dict)
    leased_job_id = Column(String(64), nullable=True, index=True)
    lease_acquired_at = Column(LenientSQLiteDateTime, nullable=True)
    last_error = Column(Text, nullable=True)
    last_seen_at = Column(LenientSQLiteDateTime, nullable=True)
    activated_at = Column(LenientSQLiteDateTime, nullable=True)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(
        LenientSQLiteDateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )


class OntInstrumentRun(Base):
    """Current BMS-owned projection of one Mk1D/MinKNOW acquisition run."""

    __tablename__ = "ont_instrument_runs"
    __table_args__ = (
        CheckConstraint(
            "(terminal_artifact_manifest IS NULL) = (terminal_artifact_manifest_sha256 IS NULL)",
            name="ck_ont_run_terminal_manifest_pair",
        ),
        Index("uq_ont_run_external_registration_key", "external_registration_key", unique=True),
    )

    id = Column(String(80), primary_key=True)
    position_id = Column(String(255), nullable=False, index=True)
    minknow_run_id = Column(String(255), nullable=True, unique=True, index=True)
    state = Column(String(32), nullable=False)
    observed_at = Column(LenientSQLiteDateTime, nullable=False)
    observed_generation = Column(Integer, nullable=False)
    sample_id = Column(String(255), nullable=True)
    experiment_group = Column(String(255), nullable=True)
    external_registration_key = Column(String(64), nullable=True)
    external_source_device = Column(Integer, nullable=True)
    external_source_inode = Column(Integer, nullable=True)
    external_source_bytes = Column(Integer, nullable=True)
    external_source_mtime_ns = Column(Integer, nullable=True)
    external_source_ctime_ns = Column(Integer, nullable=True)
    external_source_root_device = Column(Integer, nullable=True)
    external_source_root_inode = Column(Integer, nullable=True)
    external_source_relative_path = Column(String(1024), nullable=True)
    kit = Column(String(255), nullable=True)
    output_directories = Column(JSON, nullable=False, default=dict)
    output_files = Column(JSON, nullable=False, default=dict)
    handoff_ready = Column(Boolean, nullable=False, default=False)
    last_minknow_payload = Column(JSON, nullable=True)
    terminal_artifact_manifest = Column(JSON, nullable=True)
    terminal_artifact_manifest_sha256 = Column(String(64), nullable=True, index=True)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class OntInstrumentRunEvent(Base):
    """Append-only observation history for a BMS-owned ONT instrument run."""

    __tablename__ = "ont_instrument_run_events"
    __table_args__ = (
        UniqueConstraint("run_id", "observed_generation", name="uq_ont_run_event_generation"),
        Index("ix_ont_run_events_run_generation", "run_id", "observed_generation"),
    )

    id = Column(String(96), primary_key=True)
    run_id = Column(String(80), ForeignKey("ont_instrument_runs.id", ondelete="RESTRICT"), nullable=False, index=True)
    event_type = Column(String(32), nullable=False)
    state = Column(String(32), nullable=False)
    observed_at = Column(LenientSQLiteDateTime, nullable=False)
    observed_generation = Column(Integer, nullable=False)
    minknow_payload = Column(JSON, nullable=True)
    output_files = Column(JSON, nullable=False, default=dict)


class OntRawSignalRepresentation(Base):
    """Immutable-format representation bound to one exact ONT run generation."""

    __tablename__ = "ont_raw_signal_representations"
    __table_args__ = (
        UniqueConstraint("run_id", "observed_generation", "manifest_sha256", name="uq_ont_raw_signal_rep_manifest"),
        CheckConstraint("format IN ('pod5','slow5','blow5')", name="ck_ont_raw_signal_rep_format"),
        CheckConstraint("role IN ('source','derived')", name="ck_ont_raw_signal_rep_role"),
    )

    id = Column(String(96), primary_key=True)
    run_id = Column(String(80), ForeignKey("ont_instrument_runs.id", ondelete="RESTRICT"), nullable=False, index=True)
    observed_generation = Column(Integer, nullable=False, index=True)
    role = Column(String(16), nullable=False)
    source_kind = Column(String(32), nullable=False)
    format = Column(String(16), nullable=False, index=True)
    source_fidelity = Column(String(64), nullable=False, default="unknown")
    state = Column(String(32), nullable=False, index=True)
    reason_code = Column(String(96), nullable=False)
    artifact_manifest = Column(JSON, nullable=False)
    manifest_sha256 = Column(String(64), nullable=False, index=True)
    parent_representation_ids = Column(JSON, nullable=False, default=list)
    parent_manifest_sha256s = Column(JSON, nullable=False, default=list)
    compression = Column(JSON, nullable=False, default=dict)
    runtime_identity = Column(JSON, nullable=False, default=dict)
    validation_receipts = Column(JSON, nullable=False, default=dict)
    profile_id = Column(String(128), nullable=True)
    acquisition_id = Column(String(255), nullable=True)
    read_count = Column(Integer, nullable=True)
    published_at = Column(LenientSQLiteDateTime, nullable=True)
    retention_pinned_at = Column(LenientSQLiteDateTime, nullable=True)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class OntRawSignalDerivationJob(Base):
    """Durable leased request for one governed raw-signal derivation."""

    __tablename__ = "ont_raw_signal_derivation_jobs"
    __table_args__ = (
        UniqueConstraint("run_id", "observed_generation", "source_representation_id", "profile_id", name="uq_ont_raw_signal_derivation"),
    )

    id = Column(String(96), primary_key=True)
    run_id = Column(String(80), ForeignKey("ont_instrument_runs.id", ondelete="RESTRICT"), nullable=False, index=True)
    observed_generation = Column(Integer, nullable=False, index=True)
    source_representation_id = Column(String(96), ForeignKey("ont_raw_signal_representations.id", ondelete="RESTRICT"), nullable=False)
    output_representation_id = Column(String(96), ForeignKey("ont_raw_signal_representations.id", ondelete="RESTRICT"), nullable=True)
    requested_preference = Column(String(16), nullable=False)
    consumer_id = Column(String(128), nullable=False)
    profile_id = Column(String(128), nullable=False)
    state = Column(String(32), nullable=False, default="requested", index=True)
    reason_code = Column(String(96), nullable=False, default="conversion_requested")
    resource_snapshot = Column(JSON, nullable=False, default=dict)
    attempt = Column(Integer, nullable=False, default=0)
    claim_token = Column(String(96), nullable=True, unique=True)
    lease_expires_at = Column(LenientSQLiteDateTime, nullable=True, index=True)
    cancel_requested_at = Column(LenientSQLiteDateTime, nullable=True)
    stage_receipts = Column(JSON, nullable=False, default=dict)
    failure_code = Column(String(96), nullable=True)
    failure_message = Column(Text, nullable=True)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    completed_at = Column(LenientSQLiteDateTime, nullable=True)


class OntRawSignalDerivationEvent(Base):
    """Append-only transition receipt for one raw-signal derivation request."""

    __tablename__ = "ont_raw_signal_derivation_events"

    id = Column(String(96), primary_key=True)
    job_id = Column(String(96), ForeignKey("ont_raw_signal_derivation_jobs.id", ondelete="RESTRICT"), nullable=False, index=True)
    state = Column(String(32), nullable=False)
    reason_code = Column(String(96), nullable=False)
    receipt = Column(JSON, nullable=False, default=dict)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class OntRawSignalLookup(Base):
    """Bounded selected-read waveform lookup outside HTTP execution."""

    __tablename__ = "ont_raw_signal_lookups"
    __table_args__ = (
        UniqueConstraint("representation_id", "read_id", name="uq_ont_raw_signal_lookup_read"),
        Index("ix_ont_raw_signal_lookups_state", "state"),
    )

    id = Column(String(96), primary_key=True)
    run_id = Column(String(80), ForeignKey("ont_instrument_runs.id", ondelete="RESTRICT"), nullable=False, index=True)
    observed_generation = Column(Integer, nullable=False, index=True)
    representation_id = Column(String(96), ForeignKey("ont_raw_signal_representations.id", ondelete="RESTRICT"), nullable=False)
    read_id = Column(String(128), nullable=False)
    state = Column(String(32), nullable=False, default="requested")
    reason_code = Column(String(96), nullable=False, default="requested")
    claim_token = Column(String(96), unique=True, nullable=True)
    lease_expires_at = Column(LenientSQLiteDateTime, nullable=True)
    sample_count = Column(Integer, nullable=True)
    samples = Column(JSON, nullable=True)
    receipt = Column(JSON, nullable=False, default=dict)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    completed_at = Column(LenientSQLiteDateTime, nullable=True)


class OntExternalMoveBamRegistrationReceipt(Base):
    """Immutable server-only locator and byte authority for one external BAM intake."""

    __tablename__ = "ont_external_move_bam_registration_receipts"
    __table_args__ = (
        UniqueConstraint(
            "run_id", "observed_generation", "raw_representation_id", "candidate_id", "molecule_type",
            name="uq_ont_external_move_bam_registration",
        ),
        CheckConstraint("artifact_size_bytes > 0", name="ck_ont_external_move_bam_nonempty"),
        CheckConstraint("molecule_type IN ('dna','rna')", name="ck_ont_external_move_bam_molecule"),
    )

    id = Column(String(128), primary_key=True)
    candidate_id = Column(String(64), nullable=False)
    run_id = Column(String(80), ForeignKey("ont_instrument_runs.id", ondelete="RESTRICT"), nullable=False, index=True)
    observed_generation = Column(Integer, nullable=False, index=True)
    raw_representation_id = Column(String(96), ForeignKey("ont_raw_signal_representations.id", ondelete="RESTRICT"), nullable=False)
    server_relative_path = Column(Text, nullable=False)
    root_device = Column(Integer, nullable=False)
    root_inode = Column(Integer, nullable=False)
    file_device = Column(Integer, nullable=False)
    file_inode = Column(Integer, nullable=False)
    file_mtime_ns = Column(Integer, nullable=False)
    file_ctime_ns = Column(Integer, nullable=False)
    artifact_sha256 = Column(String(64), nullable=False)
    artifact_size_bytes = Column(Integer, nullable=False)
    molecule_type = Column(String(16), nullable=False)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class OntMoveTableSource(Base):
    """Immutable, fully validated move-tag BAM authority for one run generation."""

    __tablename__ = "ont_move_table_sources"
    __table_args__ = (
        UniqueConstraint(
            "run_id",
            "observed_generation",
            "artifact_sha256",
            "attempt_number",
            name="uq_ont_move_source_artifact_attempt",
        ),
        UniqueConstraint(
            "predecessor_move_source_id",
            name="uq_ont_move_source_predecessor",
        ),
        CheckConstraint("molecule_type IN ('dna','rna')", name="ck_ont_move_source_molecule"),
        CheckConstraint("validation_state IN ('requested','running','ready','failed')", name="ck_ont_move_source_state"),
        CheckConstraint("attempt_number >= 1", name="ck_ont_move_source_attempt_positive"),
        CheckConstraint(
            "(attempt_number = 1 AND predecessor_move_source_id IS NULL) OR "
            "(attempt_number > 1 AND predecessor_move_source_id IS NOT NULL)",
            name="ck_ont_move_source_attempt_lineage",
        ),
        CheckConstraint(
            "(source_job_id IS NULL) != (external_registration_receipt_id IS NULL)",
            name="ck_ont_move_source_exact_producer_authority",
        ),
    )

    id = Column(String(96), primary_key=True)
    run_id = Column(String(80), ForeignKey("ont_instrument_runs.id", ondelete="RESTRICT"), nullable=False, index=True)
    observed_generation = Column(Integer, nullable=False, index=True)
    raw_representation_id = Column(String(96), ForeignKey("ont_raw_signal_representations.id", ondelete="RESTRICT"), nullable=False)
    input_file_id = Column(String(36), ForeignKey("input_files.id", ondelete="RESTRICT"), nullable=False)
    source_job_id = Column(String(36), ForeignKey("jobs.id", ondelete="RESTRICT"), nullable=True)
    external_registration_receipt_id = Column(String(128), nullable=True)
    artifact_sha256 = Column(String(64), nullable=False)
    artifact_size_bytes = Column(Integer, nullable=False)
    bam_header_sha256 = Column(String(64), nullable=True)
    record_count = Column(Integer, nullable=True)
    unique_read_count = Column(Integer, nullable=True)
    mv_tag_count = Column(Integer, nullable=True)
    ts_tag_count = Column(Integer, nullable=True)
    ns_tag_count = Column(Integer, nullable=True)
    basecall_model_id = Column(String(255), nullable=True)
    molecule_type = Column(String(16), nullable=False)
    source_runtime_identity = Column(JSON, nullable=False, default=dict)
    read_inventory_sha256 = Column(String(64), nullable=True)
    validation_state = Column(String(32), nullable=False, default="requested", index=True)
    reason_code = Column(String(96), nullable=False, default="move_source_validation_requested")
    validation_receipt = Column(JSON, nullable=False, default=dict)
    claim_token = Column(String(96), nullable=True, unique=True)
    lease_expires_at = Column(LenientSQLiteDateTime, nullable=True)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    validated_at = Column(LenientSQLiteDateTime, nullable=True)
    attempt_number = Column(Integer, nullable=False, default=1)
    predecessor_move_source_id = Column(
        String(96),
        ForeignKey("ont_move_table_sources.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )


class OntSignalCalibrationArtifact(Base):
    __tablename__ = "ont_signal_calibration_artifacts"

    id = Column(String(96), primary_key=True)
    raw_representation_id = Column(String(96), ForeignKey("ont_raw_signal_representations.id", ondelete="RESTRICT"), nullable=False)
    move_source_id = Column(String(96), ForeignKey("ont_move_table_sources.id", ondelete="RESTRICT"), nullable=False)
    basecall_model_id = Column(String(255), nullable=False)
    sample_selection = Column(JSON, nullable=False)
    recommended_kmer_length = Column(Integer, nullable=False)
    recommended_signal_move_offset = Column(Integer, nullable=False)
    score_evidence = Column(JSON, nullable=False)
    runtime_identity = Column(JSON, nullable=False)
    parent_sha256s = Column(JSON, nullable=False)
    artifact_sha256 = Column(String(64), nullable=False, unique=True)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class OntSignalCalibrationJob(Base):
    """Leased deterministic calibration request for one exact signal/move authority."""

    __tablename__ = "ont_signal_calibration_jobs"
    __table_args__ = (
        UniqueConstraint("request_fingerprint", name="uq_ont_signal_calibration_request"),
        CheckConstraint("state IN ('requested','running','ready','failed','cancelled')", name="ck_ont_signal_calibration_state"),
        CheckConstraint("sample_count >= 1 AND sample_count <= 100", name="ck_ont_signal_calibration_sample_count"),
        CheckConstraint("failure_message IS NULL OR length(failure_message) <= 4000", name="ck_ont_signal_calibration_failure_message"),
    )

    id = Column(String(96), primary_key=True)
    run_id = Column(String(80), ForeignKey("ont_instrument_runs.id", ondelete="RESTRICT"), nullable=False, index=True)
    observed_generation = Column(Integer, nullable=False, index=True)
    raw_representation_id = Column(String(96), ForeignKey("ont_raw_signal_representations.id", ondelete="RESTRICT"), nullable=False)
    move_source_id = Column(String(96), ForeignKey("ont_move_table_sources.id", ondelete="RESTRICT"), nullable=False)
    sample_count = Column(Integer, nullable=False)
    request_fingerprint = Column(String(64), nullable=False, unique=True)
    state = Column(String(32), nullable=False, default="requested", index=True)
    reason_code = Column(String(96), nullable=False, default="calibration_requested")
    attempt = Column(Integer, nullable=False, default=0)
    claim_token = Column(String(96), nullable=True, unique=True)
    lease_expires_at = Column(LenientSQLiteDateTime, nullable=True, index=True)
    cancel_requested_at = Column(LenientSQLiteDateTime, nullable=True)
    resource_snapshot = Column(JSON, nullable=False, default=dict)
    stage_receipts = Column(JSON, nullable=False, default=dict)
    calibration_artifact_id = Column(String(96), ForeignKey("ont_signal_calibration_artifacts.id", ondelete="RESTRICT"), nullable=True, unique=True)
    failure_code = Column(String(96), nullable=True)
    failure_message = Column(Text, nullable=True)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    completed_at = Column(LenientSQLiteDateTime, nullable=True)


class OntSignalMappingProfile(Base):
    """Operator-approved, model-exact reform and alignment policy."""

    __tablename__ = "ont_signal_mapping_profiles"
    __table_args__ = (
        CheckConstraint("molecule_type IN ('dna','rna')", name="ck_ont_signal_profile_molecule"),
        CheckConstraint("parameter_source = 'approved_calibration'", name="ck_ont_signal_profile_calibrated_only"),
        CheckConstraint("calibration_artifact_id IS NOT NULL", name="ck_ont_signal_profile_calibration_required"),
        CheckConstraint("primary_alignment_policy = 'primary_only'", name="ck_ont_signal_profile_primary_only"),
        CheckConstraint("minimum_mapq = 0", name="ck_ont_signal_profile_mapq_zero"),
        CheckConstraint("NOT include_supplementary", name="ck_ont_signal_profile_no_supplementary"),
        CheckConstraint("read_set_selection = 'immutable_full_set'", name="ck_ont_signal_profile_full_set"),
        UniqueConstraint(
            "basecall_model_id", "molecule_type", "kmer_length", "signal_move_offset",
            "calibration_artifact_id", "minimum_mapq", "read_set_selection",
            name="uq_ont_signal_profile_calibration",
        ),
    )

    id = Column(String(96), primary_key=True)
    name = Column(String(255), nullable=False)
    molecule_type = Column(String(16), nullable=False)
    basecall_model_id = Column(String(255), nullable=False)
    kmer_length = Column(Integer, nullable=False)
    signal_move_offset = Column(Integer, nullable=False)
    parameter_source = Column(String(32), nullable=False)
    calibration_artifact_id = Column(String(96), ForeignKey("ont_signal_calibration_artifacts.id", ondelete="RESTRICT"), nullable=False)
    primary_alignment_policy = Column(String(32), nullable=False, default="primary_only")
    minimum_mapq = Column(Integer, nullable=False, default=0)
    include_supplementary = Column(Boolean, nullable=False, default=False)
    read_set_selection = Column(String(32), nullable=False, default="immutable_full_set")
    approval_receipt = Column(JSON, nullable=False)
    approved_at = Column(LenientSQLiteDateTime, nullable=False)
    approved_by = Column(String(255), nullable=True)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class OntSignalMappingJob(Base):
    """Leased reusable reform/realign derivation with exact governed parents."""

    __tablename__ = "ont_signal_mapping_jobs"
    __table_args__ = (
        UniqueConstraint("request_fingerprint", name="uq_ont_signal_mapping_request"),
        CheckConstraint("state IN ('requested','running','ready','failed','cancelled')", name="ck_ont_signal_mapping_state"),
        CheckConstraint("mode IN ('signal_to_read','signal_to_reference')", name="ck_ont_signal_mapping_mode"),
    )

    id = Column(String(96), primary_key=True)
    mode = Column(String(32), nullable=False)
    run_id = Column(String(80), ForeignKey("ont_instrument_runs.id", ondelete="RESTRICT"), nullable=False, index=True)
    observed_generation = Column(Integer, nullable=False, index=True)
    raw_representation_id = Column(String(96), ForeignKey("ont_raw_signal_representations.id", ondelete="RESTRICT"), nullable=False)
    move_source_id = Column(String(96), ForeignKey("ont_move_table_sources.id", ondelete="RESTRICT"), nullable=False)
    mapping_profile_id = Column(String(96), ForeignKey("ont_signal_mapping_profiles.id", ondelete="RESTRICT"), nullable=False)
    reference_revision_id = Column(String(128), nullable=True)
    alignment_job_id = Column(String(36), ForeignKey("jobs.id", ondelete="RESTRICT"), nullable=True)
    alignment_session_id = Column(String(96), nullable=True)
    parent_mapping_job_id = Column(String(96), ForeignKey("ont_signal_mapping_jobs.id", ondelete="RESTRICT"), nullable=True)
    request_fingerprint = Column(String(64), nullable=False, unique=True)
    state = Column(String(32), nullable=False, default="requested", index=True)
    reason_code = Column(String(96), nullable=False)
    attempt = Column(Integer, nullable=False, default=0)
    claim_token = Column(String(96), nullable=True, unique=True)
    lease_expires_at = Column(LenientSQLiteDateTime, nullable=True)
    cancel_requested_at = Column(LenientSQLiteDateTime, nullable=True)
    resource_snapshot = Column(JSON, nullable=False, default=dict)
    stage_receipts = Column(JSON, nullable=False, default=dict)
    failure_code = Column(String(96), nullable=True)
    failure_message = Column(Text, nullable=True)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    completed_at = Column(LenientSQLiteDateTime, nullable=True)


class OntSignalMappingEvent(Base):
    __tablename__ = "ont_signal_mapping_events"

    id = Column(String(96), primary_key=True)
    job_id = Column(String(96), ForeignKey("ont_signal_mapping_jobs.id", ondelete="RESTRICT"), nullable=False, index=True)
    state = Column(String(32), nullable=False)
    reason_code = Column(String(96), nullable=False)
    receipt = Column(JSON, nullable=False, default=dict)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class OntSignalMappingArtifact(Base):
    __tablename__ = "ont_signal_mapping_artifacts"

    id = Column(String(96), primary_key=True)
    mapping_job_id = Column(String(96), ForeignKey("ont_signal_mapping_jobs.id", ondelete="RESTRICT"), nullable=False, index=True)
    kind = Column(String(64), nullable=False)
    managed_relative_path = Column(Text, nullable=False, unique=True)
    media_type = Column(String(255), nullable=False)
    sha256 = Column(String(64), nullable=False)
    size_bytes = Column(Integer, nullable=False)
    parent_identities = Column(JSON, nullable=False)
    runtime_identity = Column(JSON, nullable=False)
    validation_receipt = Column(JSON, nullable=False)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class OntSquigualiserViewJob(Base):
    __tablename__ = "ont_squigualiser_view_jobs"

    id = Column(String(96), primary_key=True)
    mapping_artifact_id = Column(String(96), ForeignKey("ont_signal_mapping_artifacts.id", ondelete="RESTRICT"), nullable=False)
    mode = Column(String(32), nullable=False)
    read_id = Column(String(128), nullable=True)
    reference_contig = Column(String(255), nullable=True)
    reference_start = Column(Integer, nullable=True)
    reference_end = Column(Integer, nullable=True)
    render_params = Column(JSON, nullable=False)
    request_fingerprint = Column(String(64), nullable=False, unique=True)
    state = Column(String(32), nullable=False, default="requested", index=True)
    reason_code = Column(String(96), nullable=False)
    attempt = Column(Integer, nullable=False, default=0)
    claim_token = Column(String(96), nullable=True, unique=True)
    lease_expires_at = Column(LenientSQLiteDateTime, nullable=True)
    cancel_requested_at = Column(LenientSQLiteDateTime, nullable=True)
    output_manifest = Column(JSON, nullable=False, default=dict)
    render_receipt = Column(JSON, nullable=False, default=dict)
    failure_code = Column(String(96), nullable=True)
    failure_message = Column(Text, nullable=True)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    completed_at = Column(LenientSQLiteDateTime, nullable=True)


class OntSignalViewerSession(Base):
    __tablename__ = "ont_signal_viewer_sessions"

    id = Column(String(96), primary_key=True)
    dataset_id = Column(String(128), nullable=False)
    run_id = Column(String(80), ForeignKey("ont_instrument_runs.id", ondelete="RESTRICT"), nullable=False, index=True)
    observed_generation = Column(Integer, nullable=False)
    alignment_job_id = Column(String(36), ForeignKey("jobs.id", ondelete="RESTRICT"), nullable=True)
    alignment_session_id = Column(String(96), nullable=True)
    reference_revision_id = Column(String(128), nullable=True)
    raw_representation_id = Column(String(96), ForeignKey("ont_raw_signal_representations.id", ondelete="RESTRICT"), nullable=True)
    move_source_id = Column(String(96), ForeignKey("ont_move_table_sources.id", ondelete="RESTRICT"), nullable=True)
    mapping_profile_id = Column(String(96), ForeignKey("ont_signal_mapping_profiles.id", ondelete="RESTRICT"), nullable=True)
    contig = Column(String(255), nullable=True)
    locus_start = Column(Integer, nullable=True)
    locus_end = Column(Integer, nullable=True)
    selected_read_id = Column(String(128), nullable=True)
    igv_state = Column(JSON, nullable=False, default=dict)
    signal_state = Column(JSON, nullable=False, default=dict)
    revision = Column(Integer, nullable=False, default=1)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class OntSignalComparisonJob(Base):
    __tablename__ = "ont_signal_comparison_jobs"
    __table_args__ = (
        UniqueConstraint("request_fingerprint", "attempt_number", name="uq_ont_signal_comparison_attempt"),
        CheckConstraint("state IN ('requested','running','ready','failed','cancelled')", name="ck_ont_signal_comparison_state"),
        CheckConstraint("attempt_number BETWEEN 1 AND 3", name="ck_ont_signal_comparison_attempt"),
    )

    id = Column(String(96), primary_key=True)
    viewer_session_id = Column(String(96), ForeignKey("ont_signal_viewer_sessions.id", ondelete="RESTRICT"), nullable=False, index=True)
    viewer_session_revision = Column(Integer, nullable=False)
    run_id = Column(String(80), ForeignKey("ont_instrument_runs.id", ondelete="RESTRICT"), nullable=False)
    observed_generation = Column(Integer, nullable=False)
    raw_representation_id = Column(String(96), ForeignKey("ont_raw_signal_representations.id", ondelete="RESTRICT"), nullable=False)
    mapping_artifact_id = Column(String(96), ForeignKey("ont_signal_mapping_artifacts.id", ondelete="RESTRICT"), nullable=False)
    reference_revision_id = Column(String(128), nullable=False)
    selected_read_id = Column(String(128), nullable=False)
    reference_contig = Column(String(255), nullable=False)
    reference_start = Column(Integer, nullable=False)
    reference_end = Column(Integer, nullable=False)
    simulation_orientation = Column(String(16), nullable=False)
    simulation_settings = Column(JSON, nullable=False)
    sequence_basis = Column(String(32), nullable=False, default="managed_reference")
    generated_read_id = Column(String(128), nullable=True)
    render_params = Column(JSON, nullable=False)
    preview_digest = Column(String(64), nullable=False)
    request_fingerprint = Column(String(64), nullable=False, index=True)
    attempt_number = Column(Integer, nullable=False, default=1)
    predecessor_job_id = Column(String(96), ForeignKey("ont_signal_comparison_jobs.id", ondelete="RESTRICT"), nullable=True, unique=True)
    state = Column(String(32), nullable=False, default="requested", index=True)
    reason_code = Column(String(96), nullable=False, default="comparison_requested")
    claim_token = Column(String(96), nullable=True, unique=True)
    lease_expires_at = Column(LenientSQLiteDateTime, nullable=True)
    cancel_requested_at = Column(LenientSQLiteDateTime, nullable=True)
    resource_snapshot = Column(JSON, nullable=False, default=dict)
    stage_receipts = Column(JSON, nullable=False, default=dict)
    output_manifest = Column(JSON, nullable=False, default=dict)
    failure_code = Column(String(96), nullable=True)
    failure_message = Column(Text, nullable=True)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    completed_at = Column(LenientSQLiteDateTime, nullable=True)


class OntSignalComparisonEvent(Base):
    __tablename__ = "ont_signal_comparison_events"
    id = Column(String(96), primary_key=True)
    comparison_job_id = Column(String(96), ForeignKey("ont_signal_comparison_jobs.id", ondelete="RESTRICT"), nullable=False, index=True)
    state = Column(String(32), nullable=False)
    reason_code = Column(String(96), nullable=False)
    receipt = Column(JSON, nullable=False, default=dict)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class OntSignalComparisonArtifact(Base):
    __tablename__ = "ont_signal_comparison_artifacts"
    __table_args__ = (UniqueConstraint("comparison_job_id", "kind", name="uq_ont_signal_comparison_artifact_kind"),)
    id = Column(String(96), primary_key=True)
    comparison_job_id = Column(String(96), ForeignKey("ont_signal_comparison_jobs.id", ondelete="RESTRICT"), nullable=False, index=True)
    kind = Column(String(64), nullable=False)
    authority_class = Column(String(32), nullable=False)
    managed_relative_path = Column(Text, nullable=False, unique=True)
    media_type = Column(String(255), nullable=False)
    sha256 = Column(String(64), nullable=False)
    size_bytes = Column(Integer, nullable=False)
    parent_identities = Column(JSON, nullable=False)
    squigulator_runtime_identity = Column(JSON, nullable=True)
    squigualiser_runtime_identity = Column(JSON, nullable=True)
    validation_receipt = Column(JSON, nullable=False)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class OntSignalManualReview(Base):
    __tablename__ = "ont_signal_manual_reviews"
    __table_args__ = (
        Index("uq_ont_signal_manual_review_root", "comparison_job_id", unique=True,
              sqlite_where=text("predecessor_review_id IS NULL"),
              postgresql_where=text("predecessor_review_id IS NULL")),
    )
    id = Column(String(96), primary_key=True)
    comparison_job_id = Column(String(96), ForeignKey("ont_signal_comparison_jobs.id", ondelete="RESTRICT"), nullable=False, index=True)
    predecessor_review_id = Column(String(96), ForeignKey("ont_signal_manual_reviews.id", ondelete="RESTRICT"), nullable=True, unique=True)
    review_question = Column(Text, nullable=False)
    required_outcome = Column(String(16), nullable=False)
    note = Column(Text, nullable=False)
    reviewed_start = Column(Integer, nullable=False)
    reviewed_end = Column(Integer, nullable=False)
    comparison_html_artifact_id = Column(String(96), ForeignKey("ont_signal_comparison_artifacts.id", ondelete="RESTRICT"), nullable=False)
    comparison_html_sha256 = Column(String(64), nullable=False)
    comparison_request_fingerprint = Column(String(64), nullable=False)
    reviewer_identity = Column(String(255), nullable=False)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class OntProtocolOptionReceipt(Base):
    """Expiring server-owned receipt for one normalized MinKNOW protocol option."""

    __tablename__ = "ont_protocol_option_receipts"

    id = Column(String(80), primary_key=True)
    option_id = Column(String(80), nullable=False, unique=True)
    position_id = Column(String(255), nullable=False, index=True)
    flow_cell_identity_sha256 = Column(String(64), nullable=False)
    source_digest = Column(String(64), nullable=False)
    capability_digest = Column(String(64), nullable=False)
    source_snapshot = Column(JSON, nullable=False)
    expires_at = Column(LenientSQLiteDateTime, nullable=False, index=True)
    consumed_at = Column(LenientSQLiteDateTime, nullable=True)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class OntInstrumentRunPreflight(Base):
    """Immutable protocol/flow-cell preflight bound to one durable ONT ledger row."""

    __tablename__ = "ont_instrument_run_preflights"

    id = Column(String(80), primary_key=True)
    run_id = Column(String(80), ForeignKey("ont_instrument_runs.id", ondelete="RESTRICT"), nullable=False, unique=True, index=True)
    option_receipt_id = Column(String(80), ForeignKey("ont_protocol_option_receipts.id", ondelete="RESTRICT"), nullable=False, unique=True)
    selected_option_id = Column(String(80), nullable=False)
    flow_cell_identity_sha256 = Column(String(64), nullable=False)
    source_digest = Column(String(64), nullable=False)
    capability_digest = Column(String(64), nullable=False)
    source_snapshot = Column(JSON, nullable=False)
    expires_at = Column(LenientSQLiteDateTime, nullable=False)
    invalidated_at = Column(LenientSQLiteDateTime, nullable=True)
    invalidation_reason = Column(String(255), nullable=True)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class MolBioNgsReceipt(Base):
    """One-time server-issued binding from an immutable MolBio revision to ONT input."""

    __tablename__ = "molbio_ngs_receipts"

    id = Column(String(36), primary_key=True)
    sequence_id = Column(String(36), nullable=False, index=True)
    revision_id = Column(String(36), nullable=False, index=True)
    revision_sha256 = Column(String(64), nullable=False)
    reference_snapshot_path = Column(String(1000), nullable=False)
    reference_snapshot_sha256 = Column(String(64), nullable=False)
    expires_at = Column(LenientSQLiteDateTime, nullable=False, index=True)
    consumed_at = Column(LenientSQLiteDateTime, nullable=True)
    consumed_job_id = Column(String(36), ForeignKey("jobs.id"), nullable=True, unique=True)
    created_at = Column(LenientSQLiteDateTime, default=datetime.utcnow, nullable=False)


class ApprovedNgsComparisonPanel(Base):
    """Server-owned immutable comparison reference panel version."""

    __tablename__ = "approved_ngs_comparison_panels"

    id = Column(String(36), primary_key=True)
    version = Column(Integer, nullable=False)
    status = Column(String(16), nullable=False, default="APPROVED")
    label = Column(String(255), nullable=False)
    manifest_path = Column(String(1000), nullable=False)
    snapshot_sha256 = Column(String(64), nullable=False)
    provenance = Column(JSON, nullable=False, default=dict)
    created_at = Column(LenientSQLiteDateTime, default=datetime.utcnow, nullable=False)
    created_by = Column(String(255), nullable=False)


class NgsComparisonPanelReceipt(Base):
    """One-time server receipt for an APPROVED panel snapshot."""

    __tablename__ = "ngs_comparison_panel_receipts"

    id = Column(String(36), primary_key=True)
    panel_id = Column(String(36), ForeignKey("approved_ngs_comparison_panels.id"), nullable=False, index=True)
    panel_version = Column(Integer, nullable=False)
    panel_snapshot_path = Column(String(1000), nullable=False)
    panel_snapshot_sha256 = Column(String(64), nullable=False)
    expected_receipt_id = Column(String(36), ForeignKey("molbio_ngs_receipts.id"), nullable=False)
    expires_at = Column(LenientSQLiteDateTime, nullable=False, index=True)
    consumed_at = Column(LenientSQLiteDateTime, nullable=True)
    consumed_job_id = Column(String(36), ForeignKey("jobs.id"), nullable=True, unique=True)
    created_at = Column(LenientSQLiteDateTime, default=datetime.utcnow, nullable=False)


class NgsReferenceSetManifest(Base):
    """Immutable server-owned reference-set launch authority for one barcode batch."""

    __tablename__ = "ngs_reference_set_manifests"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_ngs_reference_set_idempotency"),
        Index("ix_ngs_reference_set_manifests_source_job_id", "source_job_id"),
        Index("ix_ngs_reference_set_manifests_manifest_sha256", "manifest_sha256"),
    )

    id = Column(String(36), primary_key=True)
    manifest_schema = Column(String(80), nullable=False)
    mode = Column(String(32), nullable=False)
    source_job_id = Column(
        String(36), ForeignKey("jobs.id", ondelete="RESTRICT"), nullable=False
    )
    target_workflow = Column(String(64), nullable=False)
    idempotency_key = Column(String(255), nullable=False)
    request_fingerprint = Column(String(64), nullable=False)
    manifest_path = Column(String(1000), nullable=False)
    manifest_sha256 = Column(String(64), nullable=False)
    manifest_json = Column(JSON, nullable=False)
    created_at = Column(LenientSQLiteDateTime, default=datetime.utcnow, nullable=False)


class NgsReferenceSetMapping(Base):
    """Immutable barcode-to-revision binding within one NGS reference set."""

    __tablename__ = "ngs_reference_set_mappings"
    __table_args__ = (
        UniqueConstraint(
            "reference_set_id",
            "unit_id",
            name="uq_ngs_reference_set_mapping_unit",
        ),
        UniqueConstraint("receipt_id", name="uq_ngs_reference_set_mapping_receipt"),
        UniqueConstraint("child_job_id", name="uq_ngs_reference_set_mapping_child_job"),
        Index("ix_ngs_reference_set_mappings_reference_set_id", "reference_set_id"),
        Index("ix_ngs_reference_set_mappings_unit_id", "unit_id"),
    )

    id = Column(String(36), primary_key=True)
    reference_set_id = Column(
        String(36),
        ForeignKey("ngs_reference_set_manifests.id", ondelete="RESTRICT"),
        nullable=False,
    )
    child_job_id = Column(
        String(36), ForeignKey("jobs.id", ondelete="RESTRICT"), nullable=False
    )
    unit_id = Column(String(32), nullable=False)
    sample_alias = Column(String(255), nullable=True)
    sequence_id = Column(String(36), nullable=False)
    revision_id = Column(String(36), nullable=False)
    revision_sha256 = Column(String(64), nullable=False)
    receipt_id = Column(
        String(36), ForeignKey("molbio_ngs_receipts.id", ondelete="RESTRICT"), nullable=False
    )
    fasta_snapshot_sha256 = Column(String(64), nullable=False)
    source_bam_path = Column(String(1000), nullable=False)
    source_bam_sha256 = Column(String(64), nullable=False)
    source_calls_sha256 = Column(String(64), nullable=False)
    preflight_sha256 = Column(String(64), nullable=False)
    demux_manifest_sha256 = Column(String(64), nullable=False)
    unit_manifest_sha256 = Column(String(64), nullable=False)
    created_at = Column(LenientSQLiteDateTime, default=datetime.utcnow, nullable=False)


class NgsPooledReferenceTarget(Base):
    """Immutable target identity within a pooled reference-set manifest."""

    __tablename__ = "ngs_pooled_reference_targets"
    __table_args__ = (
        UniqueConstraint(
            "reference_set_id",
            "target_id",
            name="uq_ngs_pooled_reference_target_id",
        ),
        UniqueConstraint("receipt_id", name="uq_ngs_pooled_reference_target_receipt"),
        Index("ix_ngs_pooled_reference_targets_reference_set_id", "reference_set_id"),
        Index("ix_ngs_pooled_reference_targets_target_id", "target_id"),
    )

    id = Column(String(36), primary_key=True)
    reference_set_id = Column(
        String(36),
        ForeignKey("ngs_reference_set_manifests.id", ondelete="RESTRICT"),
        nullable=False,
    )
    target_id = Column(String(128), nullable=False)
    label = Column(String(255), nullable=False)
    indistinguishable_group = Column(String(128), nullable=True)
    sequence_id = Column(String(128), nullable=False)
    revision_id = Column(String(128), nullable=False)
    revision_sha256 = Column(String(64), nullable=False)
    receipt_id = Column(
        String(36), ForeignKey("molbio_ngs_receipts.id", ondelete="RESTRICT"), nullable=False
    )
    fasta_path = Column(String(512), nullable=False)
    fasta_sha256 = Column(String(64), nullable=False)
    created_at = Column(LenientSQLiteDateTime, default=datetime.utcnow, nullable=False)


class NgsPooledAssignmentRelease(Base):
    """Append-only operator release of reviewed pooled-assignment evidence."""

    __tablename__ = "ngs_pooled_assignment_releases"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_ngs_pooled_assignment_release_idempotency"),
        Index("ix_ngs_pooled_assignment_releases_assignment_job_id", "assignment_job_id"),
        Index("ix_ngs_pooled_assignment_releases_reference_set_id", "reference_set_id"),
    )

    id = Column(String(36), primary_key=True)
    assignment_job_id = Column(
        String(36), ForeignKey("jobs.id", ondelete="RESTRICT"), nullable=False
    )
    reference_set_id = Column(
        String(36),
        ForeignKey("ngs_reference_set_manifests.id", ondelete="RESTRICT"),
        nullable=False,
    )
    idempotency_key = Column(String(255), nullable=False)
    request_fingerprint = Column(String(64), nullable=False)
    target_workflow = Column(String(64), nullable=False)
    assignment_summary_path = Column(String(1000), nullable=False)
    assignment_summary_sha256 = Column(String(64), nullable=False)
    created_at = Column(LenientSQLiteDateTime, default=datetime.utcnow, nullable=False)


class NgsPooledAssignmentReleaseTarget(Base):
    """Immutable target-to-child binding within one pooled assignment release."""

    __tablename__ = "ngs_pooled_assignment_release_targets"
    __table_args__ = (
        UniqueConstraint(
            "release_id",
            "target_id",
            name="uq_ngs_pooled_assignment_release_target",
        ),
        UniqueConstraint("child_job_id", name="uq_ngs_pooled_assignment_release_child"),
        Index("ix_ngs_pooled_assignment_release_targets_release_id", "release_id"),
        Index("ix_ngs_pooled_assignment_release_targets_assignment_job_id", "assignment_job_id"),
    )

    id = Column(String(36), primary_key=True)
    release_id = Column(
        String(36),
        ForeignKey("ngs_pooled_assignment_releases.id", ondelete="RESTRICT"),
        nullable=False,
    )
    assignment_job_id = Column(
        String(36), ForeignKey("jobs.id", ondelete="RESTRICT"), nullable=False
    )
    reference_set_id = Column(
        String(36),
        ForeignKey("ngs_reference_set_manifests.id", ondelete="RESTRICT"),
        nullable=False,
    )
    target_id = Column(String(128), nullable=False)
    child_job_id = Column(
        String(36), ForeignKey("jobs.id", ondelete="RESTRICT"), nullable=False
    )
    sequence_id = Column(String(128), nullable=False)
    revision_id = Column(String(128), nullable=False)
    revision_sha256 = Column(String(64), nullable=False)
    receipt_id = Column(
        String(36), ForeignKey("molbio_ngs_receipts.id", ondelete="RESTRICT"), nullable=False
    )
    fasta_path = Column(String(1000), nullable=False)
    fasta_sha256 = Column(String(64), nullable=False)
    assigned_fastq_path = Column(String(1000), nullable=False)
    assigned_fastq_sha256 = Column(String(64), nullable=False)
    assigned_read_count = Column(Integer, nullable=False)
    created_at = Column(LenientSQLiteDateTime, default=datetime.utcnow, nullable=False)


class ViewerSnapshotRecord(Base):
    """Immutable, job-owned M6A viewer snapshot metadata and canonical JSON."""

    __tablename__ = "viewer_snapshots"

    id = Column(String(36), primary_key=True)
    job_id = Column(String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    label = Column(String(120), nullable=False)
    created_by = Column(String(128), nullable=False)
    schema_version = Column(Integer, nullable=False, default=2)
    snapshot_sha256 = Column(String(64), nullable=False, index=True)
    snapshot_json = Column(JSON, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class ExternalResultImport(Base):
    """Durable state for importing one immutable external-provider result."""

    __tablename__ = "external_result_imports"
    __table_args__ = (
        UniqueConstraint(
            "provider_id",
            "resource_type",
            "provider_job_id",
            name="uq_external_result_import_identity",
        ),
    )

    id = Column(String(36), primary_key=True)
    provider_id = Column(String(64), nullable=False, index=True)
    resource_type = Column(String(128), nullable=False, index=True)
    provider_job_id = Column(String(128), nullable=False, index=True)
    state = Column(String(32), nullable=False, default="discovered", index=True)
    source_path = Column(String(1000), nullable=False)
    source_fingerprint = Column(String(64), nullable=False)
    run_metadata_sha256 = Column(String(64), nullable=False)
    archive_sha256 = Column(String(64), nullable=True)
    normalized_manifest_path = Column(String(1000), nullable=True)
    bms_job_id = Column(String(36), ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True, index=True)
    dataset_name = Column(String(255), nullable=False)
    job_name = Column(String(255), nullable=True)
    failure_code = Column(String(64), nullable=True)
    failure_message = Column(Text, nullable=True)
    provider_metadata = Column(JSON, nullable=False, default=dict)
    schema_version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    imported_at = Column(DateTime, nullable=True)


@event.listens_for(Session, "before_flush")
def _bind_new_jobs_to_launch_context(session: Session, _flush_context, _instances) -> None:
    for record in session.dirty:
        if not isinstance(record, Job):
            continue
        history = inspect(record).attrs.provenance.history
        if not history.has_changes() or not history.deleted:
            continue
        previous = dict(history.deleted[0] or {})
        current = dict(record.provenance or {})
        previous_context = previous.get("launch_context_id")
        if previous_context is not None and current.get("launch_context_id") != previous_context:
            raise ValueError("Job launch-context provenance cannot change")
        previous_binding = previous.get(LAUNCH_CONTEXT_BINDING_PROVENANCE_KEY)
        if (
            previous_binding is not None
            and current.get(LAUNCH_CONTEXT_BINDING_PROVENANCE_KEY) != previous_binding
        ):
            raise ValueError("Job launch-context binding cannot change")

    launch_context_id = current_launch_context_id.get()
    if launch_context_id is None:
        return
    for record in session.new:
        if isinstance(record, Job):
            provenance = dict(record.provenance or {})
            existing = provenance.get("launch_context_id")
            if existing is not None and existing != launch_context_id:
                raise ValueError("Job launch-context provenance cannot change")
            existing_job_id = session.execute(
                select(Job.id)
                .where(json_text(Job.provenance, "launch_context_id") == launch_context_id)
                .limit(1)
            ).scalar_one_or_none()
            if existing_job_id is not None and existing_job_id != record.id:
                raise ValueError("launch context is already bound to a canonical Job")
            provenance["launch_context_id"] = launch_context_id
            record.provenance = provenance


# Retired Parquet TypeDecorator fallback; retained as a plain JSON alias for import compatibility.
ScientificArtifactJSON = JSON


class Design(Base):
    """Individual protein design result."""
    __tablename__ = "designs"
    __table_args__ = (
        Index("ix_designs_job_id_ipsae", "job_id", "ipsae"),
        Index("ix_designs_job_id_iptm", "job_id", "iptm"),
        Index("ix_designs_job_id_plddt_overall", "job_id", "plddt_overall"),
        Index("ix_designs_job_id_pae_interaction", "job_id", "pae_interaction"),
        Index("ix_designs_job_id_ranking_score", "job_id", "ranking_score"),
        Index("ix_designs_producer_model_passed_screen", "producer_model_id", "passed_screen"),
    )
    
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    job_id = Column(String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    # Native producer authority, independent of offloaded provenance and workflow stages.
    producer_model_id = Column(String(64), nullable=True)
    pdb_path = Column(String(500), nullable=False)
    json_path = Column(String(500), nullable=True)
    lineage_root_job_id = Column(String(36), nullable=True, index=True)
    parent_design_id = Column(String(36), nullable=True, index=True)
    origin_design_id = Column(String(36), nullable=True, index=True)
    origin_job_id = Column(String(36), nullable=True, index=True)
    origin_backbone_design_id = Column(String(36), nullable=True, index=True)
    stage_family = Column(String(64), nullable=True, index=True)
    stage_mode = Column(String(64), nullable=True, index=True)
    source_stage_job_id = Column(String(36), nullable=True, index=True)
    source_stage_family = Column(String(64), nullable=True, index=True)
    source_stage_mode = Column(String(64), nullable=True, index=True)
    source_pdb_path = Column(String(500), nullable=True)
    source_design_name = Column(String(255), nullable=True)
    artifact_class = Column(String(64), nullable=True, index=True)
    artifact_schema_version = Column(Integer, nullable=True)

    # Authoritative Data Review identity and typed artifact/role envelope.
    # Producer-declared values win; legacy rows are explicitly marked as
    # ingestion/backfill rather than silently reinterpreted by the frontend.
    review_profile_id = Column(String(64), nullable=True, index=True)
    review_contract_version = Column(Integer, nullable=True)
    review_contract_source = Column(String(32), nullable=True)
    review_artifact_manifest = Column(JSON, nullable=True)
    review_role_map = Column(JSON, nullable=True)
    selected_loop_scope = Column(JSON, nullable=True)
    provenance = Column(JSON, nullable=True)
    
    # Structural metrics (predicted structures)
    num_helices = Column(Integer, nullable=True)
    num_strands = Column(Integer, nullable=True)
    rog = Column(Float, nullable=True)  # Radius of gyration (predicted)

    # RFdiffusion backbone metrics
    rfd_rog = Column(Float, nullable=True)  # Radius of gyration (backbone)
    
    # Sequence design metrics
    mpnn_score = Column(Float, nullable=True)
    fampnn_psce = Column(Float, nullable=True)
    
    # Structure prediction metrics
    plddt_overall = Column(Float, nullable=True)
    plddt_binder = Column(Float, nullable=True)
    plddt_target = Column(Float, nullable=True)
    pae_interaction = Column(Float, nullable=True)
    pae_overall = Column(Float, nullable=True)
    rmsd_overall = Column(Float, nullable=True)
    rmsd_binder = Column(Float, nullable=True)
    rmsd_target = Column(Float, nullable=True)
    
    # Boltz-2 specific
    conf_score = Column(Float, nullable=True)
    ptm = Column(Float, nullable=True)
    ligand_iptm = Column(Float, nullable=True)
    
    # Interface metrics (critical for complexes)
    iptm = Column(Float, nullable=True)  # Interface pTM score
    protein_iptm = Column(Float, nullable=True)  # Protein-protein interface
    complex_iplddt = Column(Float, nullable=True)  # Interface pLDDT
    complex_ipde = Column(Float, nullable=True)  # Interface PDE
    chains_ptm = Column(JSON, nullable=True)  # {"0": 0.76, "1": 0.51} per-chain pTM
    pair_chains_iptm = Column(JSON, nullable=True)  # NxN chain matrix for heatmap
    disorder = Column(Float, nullable=True)  # Protenix disorder score/probability
    num_recycles = Column(Integer, nullable=True)  # Recycling iterations reported by model
    has_clash = Column(Boolean, nullable=True)  # Steric clash flag from confidence output
    confidence_metrics = Column(JSON, nullable=True)  # Raw model confidence JSON payload
    aligned_error_path = Column(String(500), nullable=True)
    aligned_error_format = Column(String(64), nullable=True)
    aligned_error_key = Column(String(128), nullable=True)
    ipsae = Column(Float, nullable=True)
    ipsae_binder_to_target = Column(Float, nullable=True)
    ipsae_target_to_binder = Column(Float, nullable=True)
    ipsae_d0chn = Column(Float, nullable=True)
    ipsae_d0dom = Column(Float, nullable=True)
    ipsae_chain_pair = Column(String(64), nullable=True)
    ipsae_pae_cutoff = Column(Float, nullable=True)
    ipsae_dist_cutoff = Column(Float, nullable=True)

    # Universal cross-model interface / ranking metrics (indexed for fast screening)
    ipsae_min = Column(Float, nullable=True)
    pdockq = Column(Float, nullable=True)
    pdockq2 = Column(Float, nullable=True)
    lis = Column(Float, nullable=True)
    ranking_score = Column(Float, nullable=True)
    buried_sasa = Column(Float, nullable=True)
    interface_ddg = Column(Float, nullable=True)
    
    # Binding Affinity (Boltz-2)
    affinity_score = Column(Float, nullable=True)  # log(IC50)
    binder_probability = Column(Float, nullable=True)  # 0-1
    
    # Per-residue metrics (stored as JSON arrays)
    # Analytics
    chain_metrics = Column(JSON, nullable=True)  # {"A": {"type": "protein", ...}}
    residue_plddt = Column(JSON, nullable=True)  # [85.2, 91.3, ...] per residue
    pae_matrix = Column(JSON, nullable=True)     # [[0.2, ...], ...]
    
    # User annotations
    is_favorite = Column(Boolean, default=False)
    notes = Column(Text, nullable=True)

    # ═══════════════════════════════════════════════════════════════════════════
    # BACKBONE GROUPING & EPITOPE ANALYSIS
    # ═══════════════════════════════════════════════════════════════════════════
    backbone_id = Column(Integer, nullable=True, index=True)  # Job number from design name (antibody_job_X)
    epitope_contact_count = Column(Integer, nullable=True)    # CDR residues within 8Å of epitope
    epitope_min_distance = Column(Float, nullable=True)       # Closest CDR-epitope distance (Å)
    epitope_min_atom_distance = Column(Float, nullable=True)  # Closest atom-atom antibody-epitope distance (Å)
    epitope_nearest_antibody_residue = Column(String(64), nullable=True)
    epitope_nearest_target_residue = Column(String(64), nullable=True)
    epitope_nearest_antibody_atom = Column(String(64), nullable=True)
    epitope_nearest_target_atom = Column(String(64), nullable=True)
    epitope_mapping_mode = Column(String(64), nullable=True)
    epitope_centroid_distance = Column(Float, nullable=True)
    target_contact_count = Column(Integer, nullable=True)     # Total target-contact count from RFA screening
    target_min_distance = Column(Float, nullable=True)        # Closest CDR-to-any-target-residue CA distance (Å)
    target_min_atom_distance = Column(Float, nullable=True)   # Closest atom-atom antibody-target distance (Å)
    target_nearest_antibody_residue = Column(String(64), nullable=True)
    target_nearest_target_residue = Column(String(64), nullable=True)
    target_nearest_antibody_atom = Column(String(64), nullable=True)
    target_nearest_target_atom = Column(String(64), nullable=True)
    target_centroid_distance = Column(Float, nullable=True)
    detected_antibody_chains = Column(String(64), nullable=True)
    detected_target_chain = Column(String(16), nullable=True)
    antibody_residue_count = Column(Integer, nullable=True)
    target_residue_count = Column(Integer, nullable=True)
    epitope_residue_count = Column(Integer, nullable=True)
    passed_screen = Column(Boolean, nullable=True)
    screening_reason = Column(String(255), nullable=True)     # RFantibody screening pass/fail summary
    source_stage = Column(String(64), nullable=True, index=True)   # review-stage rows (e.g. post_rfantibody)
    artifact_group = Column(String(64), nullable=True)             # candidate/raw/filtered/final
    rfa_loop_metrics = Column(JSON, nullable=True)
    rfa_hotspot_metrics = Column(JSON, nullable=True)
    rfa_hotspot_covered_count = Column(Integer, nullable=True)
    rfa_hotspot_min_distance = Column(Float, nullable=True)
    rfa_hotspot_avg_min_distance = Column(Float, nullable=True)
    rfa_runtime_seconds = Column(Float, nullable=True)
    rfa_device = Column(String(128), nullable=True)
    rfa_diffusion_steps = Column(Integer, nullable=True)
    rfa_noise_scale_ca = Column(Float, nullable=True)
    rfa_noise_scale_frame = Column(Float, nullable=True)
    rfa_guide_scale = Column(Float, nullable=True)
    rfa_plddt_initial = Column(Float, nullable=True)
    rfa_plddt_final = Column(Float, nullable=True)
    rfa_plddt_delta = Column(Float, nullable=True)
    rfa_plddt_selected = Column(Float, nullable=True)
    rfa_plddt_nonselected = Column(Float, nullable=True)
    rfa_design_loops = Column(JSON, nullable=True)
    rfa_hotspots = Column(JSON, nullable=True)

    # ═══════════════════════════════════════════════════════════════════════════
    # ANTIBODY / DISCOVERY METRICS
    # ═══════════════════════════════════════════════════════════════════════════
    # CDR Sequences (IMGT numbering by default)
    cdr_h1 = Column(String(100), nullable=True)
    cdr_h2 = Column(String(100), nullable=True)
    cdr_h3 = Column(String(100), nullable=True)
    cdr_l1 = Column(String(100), nullable=True)
    cdr_l2 = Column(String(100), nullable=True)
    cdr_l3 = Column(String(100), nullable=True)
    numbering_scheme = Column(String(20), default="imgt")
    
    # CDR Loop Lengths (for sorting/filtering)
    binder_length = Column(Integer, nullable=True)  # Total AA count of designed binder
    cdr_h1_length = Column(Integer, nullable=True)
    cdr_h2_length = Column(Integer, nullable=True)
    cdr_h3_length = Column(Integer, nullable=True)
    cdr_l1_length = Column(Integer, nullable=True)  # NULL for VHH/nanobodies
    cdr_l2_length = Column(Integer, nullable=True)
    cdr_l3_length = Column(Integer, nullable=True)
    antibody_type = Column(String(20), nullable=True)  # vhh, fab, scfv, or NULL
    
    # Framework Contact Hotspots (IMGT positions, Zavrtanik et al. 2018)
    # These FR positions mediate antigen contacts in nanobodies
    fr2_contacts = Column(String(20), nullable=True)   # IMGT 37, 42, 44, 45, 47
    de_loop = Column(String(10), nullable=True)        # IMGT 72-75
    fr3_contacts = Column(String(15), nullable=True)   # IMGT 82-87
    fr4_contacts = Column(String(10), nullable=True)   # IMGT 101-103
    
    # Antibody Properties
    humanness_score = Column(Float, nullable=True)  # OAS/ANARCII derived
    developability_flags = Column(JSON, nullable=True)  # TAP-like warnings
    
    # Stability / Inverse Folding Data
    stability_data = Column(JSON, nullable=True)  # ThermoMPNN ddG matrix
    antifold_logits_path = Column(String(500), nullable=True)  # Path to probabilities.csv for heatmap
    
    # ═══════════════════════════════════════════════════════════════════════════
    # FRUSTRATION ANALYSIS (Historical summary columns)
    # ═══════════════════════════════════════════════════════════════════════════
    frustration_high_count = Column(Integer, nullable=True)
    frustration_min_count = Column(Integer, nullable=True)
    frustration_pct_high = Column(Float, nullable=True)        # 0..100 percentage
    frustration_residues = Column(JSON, nullable=True)         # Historical read-only per-residue projection
    frustration_csv_path = Column(String(500), nullable=True)  # Historical read-only CSV path
    
    # ═══════════════════════════════════════════════════════════════════════════
    # PPIFLOW MATURATION METRICS
    # ═══════════════════════════════════════════════════════════════════════════
    maturation_delta_interface = Column(Float, nullable=True)   # delta_interface_score (REU, more negative = better)
    maturation_interface_score = Column(Float, nullable=True)   # interface_score_matured (REU)
    maturation_rmsd = Column(Float, nullable=True)              # rmsd_backbone (Å, matured vs original)
    maturation_selected_delta_interface = Column(Float, nullable=True)   # selected_delta_interface_score (REU)
    maturation_selected_interface_score = Column(Float, nullable=True)   # selected_interface_score_matured (REU)
    maturation_selected_rmsd = Column(Float, nullable=True)              # selected_rmsd_backbone (Å)
    maturation_nonselected_rmsd = Column(Float, nullable=True)           # nonselected_rmsd_backbone (Å)
    ppiflow_primary_loop = Column(String(32), nullable=True)
    ppiflow_primary_loop_rmsd = Column(Float, nullable=True)
    ppiflow_primary_loop_target_contact_delta = Column(Integer, nullable=True)
    ppiflow_primary_loop_target_distance_delta = Column(Float, nullable=True)
    ppiflow_primary_loop_epitope_contact_delta = Column(Integer, nullable=True)
    ppiflow_primary_loop_epitope_distance_delta = Column(Float, nullable=True)
    ppiflow_objective_mode = Column(String(64), nullable=True)
    ppiflow_objective_score = Column(Float, nullable=True)
    ppiflow_filter_passed = Column(Boolean, nullable=True)
    ppiflow_filter_reason = Column(String(255), nullable=True)
    ppiflow_loop_metrics = Column(JSON, nullable=True)

    # Metric provenance/completeness: explicit source/formula/direction for model and BMS-derived scores.
    metric_provenance = Column(JSON, nullable=True)
    metric_completeness = Column(JSON, nullable=True)
        
    created_at = Column(DateTime, default=datetime.utcnow)
    
    # Relationship to job
    job = relationship("Job", back_populates="designs")


@event.listens_for(Design, "before_insert")
def _finalize_design_review_contract_before_insert(_mapper, _connection, target):
    from services.result_contracts import apply_review_contract_to_design

    apply_review_contract_to_design(target)


@event.listens_for(Design, "before_update")
def _refresh_inferred_design_review_contract_before_update(_mapper, _connection, target):
    from services.result_contracts import apply_review_contract_to_design

    if getattr(target, "review_contract_source", None) != "producer":
        target.review_artifact_manifest = None
    apply_review_contract_to_design(target)


class AnalysisRun(Base):
    """Persisted on-demand analysis run for a design or job subject."""
    __tablename__ = "analysis_runs"
    __table_args__ = (
        Index("ix_analysis_runs_dispatch", "status", "resource_class", "queued_at", "id"),
    )

    id = Column(String(36), primary_key=True)
    subject_kind = Column(String(32), nullable=False, index=True)
    subject_id = Column(String(64), nullable=False, index=True)
    analysis_type = Column(String(64), nullable=False, index=True)
    status = Column(String(32), nullable=False, default="queued", index=True)
    resource_class = Column(String(32), nullable=False, default="cpu_heavy", index=True)

    params_json = Column(JSON, nullable=False, default=dict)
    params_hash = Column(String(64), nullable=False, index=True)
    input_signature = Column(String(128), nullable=False)
    code_version = Column(String(64), nullable=False)
    cache_key = Column(String(128), nullable=False, index=True)

    summary_json = Column(JSON, nullable=True)
    result_inline_json = Column(JSON, nullable=True)
    artifact_manifest = Column(JSON, nullable=True)
    error_message = Column(Text, nullable=True)

    title = Column(String(255), nullable=True)
    caption = Column(Text, nullable=True)

    requested_by = Column(String(64), nullable=True)
    reuse_count = Column(Integer, default=0)
    supersedes_run_id = Column(String(36), nullable=True, index=True)

    queued_at = Column(DateTime, default=datetime.utcnow, index=True)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    last_accessed_at = Column(DateTime, nullable=True)


class ScientificArtifactReceipt(Base):
    """Receipt for one immutable Parquet artifact in the shared data plane."""

    __tablename__ = "scientific_artifact_receipts"
    __table_args__ = (
        UniqueConstraint(
            "storage_root", "relative_path", name="uq_scientific_artifact_path"
        ),
        UniqueConstraint(
            "owner_kind", "owner_id", "role", "content_sha256",
            name="uq_scientific_artifact_content",
        ),
        Index("ix_scientific_artifact_owner", "owner_kind", "owner_id", "role"),
        Index("ix_scientific_artifact_hash", "content_sha256"),
    )

    artifact_id = Column(String(128), primary_key=True)
    owner_kind = Column(String(96), nullable=False)
    owner_id = Column(String(255), nullable=False)
    role = Column(String(128), nullable=False)
    schema_id = Column(String(160), nullable=False)
    artifact_schema_version = Column(Integer, nullable=False)
    content_sha256 = Column(String(64), nullable=False)
    size_bytes = Column(Integer, nullable=False)
    row_count = Column(Integer, nullable=False)
    column_schema_sha256 = Column(String(64), nullable=False)
    storage_root = Column(String(96), nullable=False)
    relative_path = Column(String(2000), nullable=False)
    media_type = Column(String(160), nullable=False)
    availability = Column(String(32), nullable=False, default="available", index=True)
    source_receipts_json = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class ScientificPayloadMigration(Base):
    """Idempotent source-to-artifact equivalence ledger."""

    __tablename__ = "scientific_payload_migrations"
    __table_args__ = (
        UniqueConstraint(
            "source_store", "source_table", "source_column", "source_key", "source_sha256",
            name="uq_scientific_payload_migration_source",
        ),
        Index("ix_scientific_payload_migration_state", "state", "updated_at"),
        ForeignKeyConstraint(
            ["artifact_id"], ["scientific_artifact_receipts.artifact_id"],
        ),
    )

    migration_id = Column(String(160), primary_key=True)
    source_store = Column(String(96), nullable=False)
    source_table = Column(String(160), nullable=False)
    source_column = Column(String(160), nullable=False)
    source_key = Column(String(512), nullable=False)
    source_sha256 = Column(String(64), nullable=False)
    artifact_id = Column(String(128), nullable=True)
    artifact_sha256 = Column(String(64), nullable=True)
    equivalence_sha256 = Column(String(64), nullable=True)
    state = Column(String(32), nullable=False, default="planned", index=True)
    diagnostic = Column(Text, nullable=True)
    attempt_count = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class ConformationalMappingRequest(Base):
    """Durable canonical request and lifecycle authority."""

    __tablename__ = "conformational_mapping_requests"

    request_id = Column(String(36), primary_key=True)
    job_id = Column(String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    principal_id = Column(String(255), nullable=False, index=True)
    backend = Column(String(64), nullable=False, index=True)
    status = Column(String(32), nullable=False, default="prepared", index=True)
    request_sha256 = Column(String(64), nullable=False, unique=True, index=True)
    coordinate_plan_sha256 = Column(String(64), nullable=False)
    resume_key = Column(String(64), nullable=False, index=True)
    result_contract_id = Column(String(64), nullable=False)
    request_json = Column(JSON, nullable=False)
    coordinate_plan_json = Column(JSON, nullable=False)
    progress_json = Column(JSON, nullable=False, default=dict)
    failure_receipt_json = Column(JSON, nullable=True)
    retry_of_request_id = Column(String(36), nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    terminal_at = Column(DateTime, nullable=True)


class ConformationalMappingSource(Base):
    """Server-owned source registry for snapshots, uploads and references."""

    __tablename__ = "conformational_mapping_sources"

    source_id = Column(String(80), primary_key=True)
    principal_id = Column(String(255), nullable=False, index=True)
    source_kind = Column(String(64), nullable=False, index=True)
    storage_root = Column(String(2000), nullable=False)
    relative_path = Column(String(1000), nullable=False)
    content_sha256 = Column(String(64), nullable=False, index=True)
    size_bytes = Column(Integer, nullable=False)
    metadata_json = Column(JSON, nullable=False, default=dict)
    immutable = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class ConformationalMappingRecord(Base):
    """Content-addressed canonical records for every CM product plane."""

    __tablename__ = "conformational_mapping_records"
    __table_args__ = (
        UniqueConstraint("request_id", "record_type", "record_key", name="uq_cm_record_identity"),
    )

    id = Column(String(36), primary_key=True)
    request_id = Column(
        String(36),
        ForeignKey("conformational_mapping_requests.request_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    record_type = Column(String(64), nullable=False, index=True)
    record_key = Column(String(255), nullable=False)
    content_sha256 = Column(String(64), nullable=False, index=True)
    payload_json = Column(ScientificArtifactJSON, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class ConformationalMappingArtifact(Base):
    """Registered native/canonical file identity; paths are never public authority."""

    __tablename__ = "conformational_mapping_artifacts"
    __table_args__ = (
        UniqueConstraint("request_id", "relative_path", name="uq_cm_artifact_path"),
    )

    artifact_id = Column(String(96), primary_key=True)
    request_id = Column(
        String(36),
        ForeignKey("conformational_mapping_requests.request_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    candidate_id = Column(String(128), nullable=True, index=True)
    role = Column(String(64), nullable=False, index=True)
    relative_path = Column(String(1000), nullable=False)
    storage_path = Column(String(2000), nullable=False)
    content_sha256 = Column(String(64), nullable=False, index=True)
    size_bytes = Column(Integer, nullable=False)
    media_type = Column(String(128), nullable=False)
    metadata_json = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class ConformationalMappingLandscapeRow(Base):
    """Range/page-backed exact substitution row storage."""

    __tablename__ = "conformational_mapping_landscape_rows"
    __table_args__ = (
        UniqueConstraint(
            "request_id", "candidate_id", "entity_instance_id", "auth_asym_id",
            "auth_seq_id", "insertion_code", "sequence_index", "mutation_aa",
            name="uq_cm_landscape_slot",
        ),
    )

    id = Column(String(36), primary_key=True)
    request_id = Column(
        String(36),
        ForeignKey("conformational_mapping_requests.request_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    candidate_id = Column(String(128), nullable=False, index=True)
    entity_instance_id = Column(String(128), nullable=False, index=True)
    auth_asym_id = Column(String(128), nullable=False)
    auth_seq_id = Column(String(64), nullable=False)
    insertion_code = Column(String(16), nullable=False, default="")
    sequence_index = Column(Integer, nullable=False)
    wt = Column(String(1), nullable=False)
    mutation_aa = Column(String(1), nullable=False)
    score = Column(Float, nullable=True)
    score_class = Column(String(32), nullable=True)
    scoreable = Column(Boolean, nullable=False)
    status = Column(String(32), nullable=False, index=True)
    reason = Column(Text, nullable=True)
    provenance_json = Column(ScientificArtifactJSON, nullable=False, default=dict)


class ConformationalMappingStateLandscapeAnalysisHeader(Base):
    """Immutable query projection header; canonical artifact bytes remain authority."""

    __tablename__ = "conformational_mapping_state_landscape_analysis_headers"

    request_id = Column(
        String(36),
        ForeignKey("conformational_mapping_requests.request_id", ondelete="CASCADE"),
        primary_key=True,
    )
    analysis_id = Column(String(80), primary_key=True)
    content_sha256 = Column(String(64), nullable=False, index=True)
    source_ensemble_sha256 = Column(String(64), nullable=False)
    source_landscape_sha256 = Column(String(64), nullable=False)
    source_structure_map_sha256 = Column(String(64), nullable=False)
    comparison_sha256 = Column(String(64), nullable=False)
    formula_version = Column(String(80), nullable=False)
    formula_sha256 = Column(String(64), nullable=False)
    policy_sha256 = Column(String(64), nullable=False)
    comparison_mode = Column(String(32), nullable=False)
    comparison_target_id = Column(String(128), nullable=False)
    comparison_scope = Column(String(64), nullable=False)
    reference_backend_coordinates_json = Column(JSON, nullable=True)
    reference_candidate_id = Column(String(128), nullable=True)
    pair_count = Column(Integer, nullable=False)
    row_count = Column(Integer, nullable=False)
    exclusion_count = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class ConformationalMappingStateLandscapeAnalysisPair(Base):
    """Resolved candidate pair from one immutable state-analysis artifact."""

    __tablename__ = "conformational_mapping_state_landscape_analysis_pairs"
    __table_args__ = (
        UniqueConstraint(
            "request_id", "analysis_id", "pair_id", "candidate_a_id", "candidate_b_id",
            name="uq_cm_state_analysis_pair_candidates",
        ),
        ForeignKeyConstraint(
            ("request_id", "analysis_id"),
            (
                "conformational_mapping_state_landscape_analysis_headers.request_id",
                "conformational_mapping_state_landscape_analysis_headers.analysis_id",
            ),
            ondelete="CASCADE",
        ),
    )

    request_id = Column(String(36), primary_key=True)
    analysis_id = Column(String(80), primary_key=True)
    pair_id = Column(String(300), primary_key=True)
    candidate_a_id = Column(String(128), nullable=False)
    candidate_b_id = Column(String(128), nullable=False)


class ConformationalMappingStateLandscapeAnalysisRow(Base):
    """Exact artifact row payload and availability, never recomputed from source data."""

    __tablename__ = "conformational_mapping_state_landscape_analysis_rows"
    __table_args__ = (
        Index(
            "ix_cm_state_analysis_rows_page_order",
            "request_id", "analysis_id", "pair_id", "target_id", "entity_instance_id",
            "auth_asym_id", "auth_seq_id", "insertion_code", "sequence_index", "validated_wt", "id",
        ),
        UniqueConstraint(
            "request_id", "analysis_id", "pair_id", "entity_instance_id", "auth_asym_id",
            "auth_seq_id", "insertion_code", "sequence_index", "validated_wt",
            name="uq_cm_state_analysis_row_identity",
        ),
        ForeignKeyConstraint(
            ("request_id", "analysis_id"),
            (
                "conformational_mapping_state_landscape_analysis_headers.request_id",
                "conformational_mapping_state_landscape_analysis_headers.analysis_id",
            ),
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ("request_id", "analysis_id", "pair_id"),
            (
                "conformational_mapping_state_landscape_analysis_pairs.request_id",
                "conformational_mapping_state_landscape_analysis_pairs.analysis_id",
                "conformational_mapping_state_landscape_analysis_pairs.pair_id",
            ),
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ("request_id", "analysis_id", "pair_id", "candidate_a_id", "candidate_b_id"),
            (
                "conformational_mapping_state_landscape_analysis_pairs.request_id",
                "conformational_mapping_state_landscape_analysis_pairs.analysis_id",
                "conformational_mapping_state_landscape_analysis_pairs.pair_id",
                "conformational_mapping_state_landscape_analysis_pairs.candidate_a_id",
                "conformational_mapping_state_landscape_analysis_pairs.candidate_b_id",
            ),
            ondelete="CASCADE",
        ),
    )

    id = Column(String(96), primary_key=True)
    request_id = Column(String(36), nullable=False, index=True)
    analysis_id = Column(String(80), nullable=False, index=True)
    pair_id = Column(String(300), nullable=False, index=True)
    candidate_a_id = Column(String(128), nullable=False)
    candidate_b_id = Column(String(128), nullable=False)
    target_id = Column(String(128), nullable=False)
    entity_instance_id = Column(String(128), nullable=False)
    auth_asym_id = Column(String(128), nullable=False)
    auth_seq_id = Column(Integer, nullable=False)
    insertion_code = Column(String(16), nullable=False)
    sequence_index = Column(Integer, nullable=False)
    validated_wt = Column(String(1), nullable=False)
    metrics_json = Column(JSON, nullable=False)
    availability_json = Column(JSON, nullable=False)


class InputFile(Base):
    """Tracked input file (PDB, FASTA, etc.)."""
    __tablename__ = "input_files"
    
    id = Column(String(36), primary_key=True)
    filename = Column(String(255), nullable=False)
    file_type = Column(String(50), nullable=False)  # pdb, fasta, yaml, pt
    directory = Column(String(500), nullable=False)
    size_bytes = Column(Integer, nullable=True)
    uploaded_at = Column(DateTime, default=datetime.utcnow)


class StructureParticipant(Base):
    """Disposable reverse index. Source AnalysisRun and its artifacts stay authoritative."""
    __tablename__ = 'structure_participants'
    run_id = Column(String(36), ForeignKey('analysis_runs.id', ondelete='CASCADE'), primary_key=True)
    design_id = Column(String(36), ForeignKey('designs.id', ondelete='CASCADE'), primary_key=True, index=True)
    role = Column(String(32), primary_key=True)
    scope = Column(String(255), primary_key=True)


class StructuralPart(Base):
    """Frozen selection; a lost child must not silently reduce coverage."""
    __tablename__ = 'structural_parts'
    batch_id = Column(String(36), primary_key=True)
    ordinal = Column(Integer, primary_key=True)
    run_id = Column(String(36), nullable=False, index=True)
    selection = Column(JSON, nullable=False)


class ProjectRunLabel(Base):
    """Mutable user-defined display title and caption for a project's saved analytics or stats run."""
    __tablename__ = 'project_run_labels'
    project_id = Column(String(128), primary_key=True, index=True)
    entity_kind = Column(String(64), primary_key=True)
    run_id = Column(String(255), primary_key=True)
    title = Column(String(255), nullable=True)
    caption = Column(Text, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class SubjectSequenceSnapshot(Base):
    """Versioned capture of a mutable UserSequence at the time of pinning."""
    __tablename__ = 'subject_sequence_snapshots'
    owner = Column(String(255), primary_key=True)
    ref = Column(String(255), primary_key=True)
    name = Column(String(255), nullable=False)
    sequence = Column(Text, nullable=False)


class SubjectLink(Base):
    """Curated assertion history, including reversals. Never the source's lifecycle."""
    __tablename__ = 'subject_links'
    __table_args__ = (
        Index('ix_subject_links_out', 'owner', 'subject_id', 'latest'),
        Index('ix_subject_links_in', 'owner', 'ref', 'latest'),
    )
    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    owner = Column(String(255), nullable=False)
    subject_id = Column(String(128), nullable=False)
    ref = Column(String(255), nullable=False)
    role = Column(String(64), nullable=False)
    scope = Column(String(255), nullable=False)
    latest = Column(String(64), unique=True)
    withdrawn = Column(Boolean, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class SubjectRevision(Base):
    """Append-only, operator-owned scientific names. Native owners retain the data."""
    __tablename__ = 'subject_revisions'
    __table_args__ = (
        UniqueConstraint('owner', 'creation_key'),
        Index('ix_subject_owner', 'owner', 'id', 'revision'),
    )
    id = Column(String(36), primary_key=True)
    revision = Column(Integer, primary_key=True)
    owner = Column(String(255), nullable=False)
    creation_key = Column(String(255))
    kind = Column(String(24), nullable=False)
    name = Column(String(255), nullable=False)
    details = Column(JSON, nullable=False)
    search_key = Column(Text, nullable=False)
    archived = Column(Boolean, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class UserSequence(Base):
    """User-defined amino acid sequence."""
    __tablename__ = "user_sequences"
    
    id = Column(String(36), primary_key=True)
    name = Column(String(255), nullable=False, unique=True)
    sequence = Column(Text, nullable=False)
    description = Column(String(500), nullable=True)
    length = Column(Integer, nullable=False)
    organism = Column(String(255), nullable=True)  # Optional organism info
    uniprot_id = Column(String(50), nullable=True)  # Optional UniProt reference
    ncbi_id = Column(String(50), nullable=True)  # Optional NCBI reference (gene ID or accession)
    is_preset = Column(Boolean, default=False)  # True if migrated from YAML presets
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=True, onupdate=datetime.utcnow)


class UserTemplate(Base):
    """User-defined run template (job configuration snapshot)."""
    __tablename__ = "user_templates"
    
    id = Column(String(36), primary_key=True)
    name = Column(String(255), nullable=False, unique=True)
    description = Column(String(500), nullable=True)
    icon = Column(String(50), default="bookmark")
    color = Column(String(20), default="#6B7280")
    base_template_id = Column(String(100), nullable=True)  # Original system template ID if cloned
    model_id = Column(String(50), nullable=True)  # Associated model (rfdiffusion, boltz2, etc.)
    mode = Column(String(100), nullable=True)  # Workflow mode (binder_denovo, predict, etc.)
    params = Column(JSON, nullable=False)  # Full parameter snapshot
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=True, onupdate=datetime.utcnow)


class UserTemplateRevision(Base):
    """Append-only raw snapshots; composite key provides concurrent-writer CAS."""
    __tablename__ = "user_template_revisions"
    template_id = Column(String(36), primary_key=True)
    revision = Column(Integer, primary_key=True)
    snapshot = Column(JSON, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class MdRun(Base):
    """Authoritative MD parent state; generic Job remains the scheduler projection."""
    __tablename__ = "md_runs"
    job_id = Column(String(36), ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True)
    normalized_request = Column(JSON, nullable=False)
    request_sha256 = Column(String(64), nullable=False, index=True)
    phase = Column(String(32), nullable=False, default="validating", index=True)
    state_version = Column(Integer, nullable=False, default=0)
    chemistry_profile_id = Column(String(128), nullable=False, index=True)
    chemistry_profile_sha256 = Column(String(64), nullable=False)
    chemistry_assurance = Column(String(32), nullable=False)
    verification_status = Column(String(32), nullable=False, default="not_run")
    controls_blocked = Column(Boolean, nullable=False, default=False)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class MdReplicaRun(Base):
    __tablename__ = "md_replica_runs"
    __table_args__ = (
        UniqueConstraint("md_job_id", "replica_index", "attempt", name="uq_md_replica_attempt"),
        Index(
            "uq_md_replica_active",
            "md_job_id",
            "replica_index",
            unique=True,
            sqlite_where=text("active = 1"),
            postgresql_where=text("active IS TRUE"),
        ),
    )
    id = Column(String(36), primary_key=True)
    child_job_id = Column(String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=True, unique=True)
    md_job_id = Column(String(36), ForeignKey("md_runs.job_id", ondelete="CASCADE"), nullable=False, index=True)
    replica_index = Column(Integer, nullable=False)
    attempt = Column(Integer, nullable=False)
    state = Column(String(32), nullable=False, default="queued", index=True)
    active = Column(Boolean, nullable=False, default=True)
    engine = Column(String(32), nullable=False)
    failure = Column(JSON, nullable=True)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    completed_at = Column(LenientSQLiteDateTime, nullable=True)


class MdAttemptSegment(Base):
    __tablename__ = "md_attempt_segments"
    __table_args__ = (UniqueConstraint("replica_run_id", "segment_index", name="uq_md_attempt_segment"),)
    id = Column(String(36), primary_key=True)
    replica_run_id = Column(String(36), ForeignKey("md_replica_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    segment_index = Column(Integer, nullable=False)
    state = Column(String(32), nullable=False, default="queued", index=True)
    source_segment_id = Column(String(36), ForeignKey("md_attempt_segments.id"), nullable=True)
    source_checkpoint_id = Column(String(36), ForeignKey("md_checkpoints.id"), nullable=True)
    execution_plan_sha256 = Column(String(64), nullable=False)
    compatibility_key = Column(String(64), nullable=False, index=True)
    launch_identity = Column(JSON, nullable=True)
    reservation_token = Column(String(128), nullable=True, unique=True)
    start_step = Column(Integer, nullable=True)
    end_step = Column(Integer, nullable=True)
    start_time_ps = Column(Float, nullable=True)
    end_time_ps = Column(Float, nullable=True)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    completed_at = Column(LenientSQLiteDateTime, nullable=True)


class MdCheckpoint(Base):
    __tablename__ = "md_checkpoints"
    __table_args__ = (UniqueConstraint("segment_id", "logical_role", "relative_path", name="uq_md_checkpoint_path"),)
    id = Column(String(36), primary_key=True)
    segment_id = Column(String(36), ForeignKey("md_attempt_segments.id", ondelete="CASCADE"), nullable=False, index=True)
    logical_role = Column(String(32), nullable=False)
    relative_path = Column(String(1000), nullable=False)
    sha256 = Column(String(64), nullable=False)
    bytes = Column(Integer, nullable=False)
    step = Column(Integer, nullable=False)
    time_ps = Column(Float, nullable=False)
    compatibility_key = Column(String(64), nullable=False, index=True)
    accepted = Column(Boolean, nullable=False, default=False)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class JobArtifact(Base):
    __tablename__ = "job_artifacts"
    __table_args__ = (UniqueConstraint("owner_job_id", "attempt", "logical_path", name="uq_job_artifact_logical"),)
    id = Column(String(36), primary_key=True)
    owner_job_id = Column(String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    attempt = Column(Integer, nullable=False, default=0)
    logical_path = Column(String(1000), nullable=False)
    storage_path = Column(String(1000), nullable=False)
    sha256 = Column(String(64), nullable=False)
    bytes = Column(Integer, nullable=False)
    media_type = Column(String(128), nullable=False)
    provenance = Column(JSON, nullable=False, default=dict)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class MdEvent(Base):
    __tablename__ = "md_events"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_md_event_idempotency"),)
    id = Column(String(36), primary_key=True)
    md_job_id = Column(String(36), ForeignKey("md_runs.job_id", ondelete="CASCADE"), nullable=False, index=True)
    idempotency_key = Column(String(128), nullable=False)
    event_type = Column(String(64), nullable=False, index=True)
    expected_state_version = Column(Integer, nullable=False)
    resulting_state_version = Column(Integer, nullable=False)
    payload = Column(JSON, nullable=False, default=dict)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class MdReconcilerLease(Base):
    __tablename__ = "md_reconciler_leases"
    name = Column(String(64), primary_key=True)
    owner_id = Column(String(128), nullable=False)
    expires_at = Column(LenientSQLiteDateTime, nullable=False)
    updated_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


class ProjectJobCard(Base):
    """Unified Project Job Card, Template, and On-Command Queue item."""

    __tablename__ = "project_job_cards"
    __table_args__ = (
        CheckConstraint(
            "card_state IN ('draft', 'staged', 'template')",
            name="ck_project_job_cards_card_state",
        ),
        CheckConstraint(
            "payload_kind IN ('core_job', 'md_intent', 'cm_request')",
            name="ck_project_job_cards_payload_kind",
        ),
        CheckConstraint(
            "project_id IS NOT NULL OR card_state = 'template'",
            name="ck_project_job_cards_global_template_only",
        ),
        Index(
            "ix_project_job_cards_project_state_pos",
            "project_id",
            "card_state",
            "queue_position",
        ),
        Index("ix_project_job_cards_active_job", "active_job_id"),
        Index(
            "ux_project_job_cards_setup_context",
            "source_setup_context_id",
            unique=True,
            sqlite_where=text("source_setup_context_id IS NOT NULL"),
            postgresql_where=text("source_setup_context_id IS NOT NULL"),
        ),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id = Column(String(128), nullable=True, index=True)
    experiment_id = Column(String(128), nullable=True, index=True)
    name = Column(String(255), nullable=False)
    description = Column(String(500), nullable=True)
    card_state = Column(String(24), nullable=False, default="draft")
    is_ready = Column(Boolean, nullable=False, default=True)
    payload_kind = Column(String(24), nullable=False, default="core_job")
    model_id = Column(String(64), nullable=False)
    mode = Column(String(100), nullable=False)
    native_route = Column(String(500), nullable=False)
    editor_state = Column(JSON, nullable=False, default=dict)
    submission_payload = Column(JSON, nullable=False, default=dict)
    settings_summary = Column(JSON, nullable=False, default=list)
    execution_target_id = Column(String(160), nullable=True)
    execution_policy = Column(JSON, nullable=False, default=lambda: {"remote_result_policy": "manual"})
    pinned_gpu = Column(Integer, nullable=True)
    queue_position = Column(Integer, nullable=True)
    source_template_id = Column(String(36), ForeignKey("project_job_cards.id", ondelete="SET NULL"), nullable=True)
    source_job_id = Column(String(36), ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    source_setup_context_id = Column(String(128), nullable=True)
    active_job_id = Column(String(36), ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    run_history_job_ids = Column(JSON, nullable=False, default=list)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class ProjectJobCardDispatchClaim(Base):
    """Idempotency ledger for Project Job Card batch dispatches."""

    __tablename__ = "project_job_card_dispatch_claims"

    idempotency_key = Column(String(128), primary_key=True)
    request_sha256 = Column(String(64), nullable=False)
    response_json = Column(JSON, nullable=False)
    created_at = Column(LenientSQLiteDateTime, nullable=False, default=datetime.utcnow)


# MSACache removed - now using file-based caching (see BMS_MSA_CACHE).


_ONT_RECEIPT_COLUMN_CONTRACT = (
    ("id", "VARCHAR(128)", 1, None, 1),
    ("candidate_id", "VARCHAR(64)", 1, None, 0),
    ("run_id", "VARCHAR(80)", 1, None, 0),
    ("observed_generation", "INTEGER", 1, None, 0),
    ("raw_representation_id", "VARCHAR(96)", 1, None, 0),
    ("server_relative_path", "TEXT", 1, None, 0),
    ("root_device", "INTEGER", 1, None, 0),
    ("root_inode", "INTEGER", 1, None, 0),
    ("file_device", "INTEGER", 1, None, 0),
    ("file_inode", "INTEGER", 1, None, 0),
    ("file_mtime_ns", "INTEGER", 1, None, 0),
    ("file_ctime_ns", "INTEGER", 1, None, 0),
    ("artifact_sha256", "VARCHAR(64)", 1, None, 0),
    ("artifact_size_bytes", "INTEGER", 1, None, 0),
    ("molecule_type", "VARCHAR(16)", 1, None, 0),
    ("created_at", "VARCHAR", 1, None, 0),
)
_ONT_RECEIPT_INDEX_CONTRACT = frozenset(
    {
        ("sqlite_autoindex_ont_external_move_bam_registration_receipts_1", "pk", False, True, ("id",)),
        ("sqlite_autoindex_ont_external_move_bam_registration_receipts_2", "u", False, True, ("run_id", "observed_generation", "raw_representation_id", "candidate_id", "molecule_type")),
        ("ix_ont_external_move_bam_registration_generation", "c", False, False, ("run_id", "observed_generation")),
    }
)
_ONT_RECEIPT_FOREIGN_KEY_CONTRACT = frozenset(
    {
        ("raw_representation_id", "ont_raw_signal_representations", "id", "NO ACTION", "RESTRICT", "NONE"),
        ("run_id", "ont_instrument_runs", "id", "NO ACTION", "RESTRICT", "NONE"),
    }
)
_ONT_RECEIPT_SQL_FRAGMENTS = (
    "CHECK (artifact_size_bytes > 0)",
    "CHECK (molecule_type IN ('dna','rna'))",
)


def _attest_sqlite_migration_ledger(db_path: str, *, connection: sqlite3.Connection | None = None) -> None:
    """Require an exact applied migration prefix and all available byte checksums."""
    from migrations.runner import MIGRATIONS, _migration_content_sha256

    try:
        if connection is not None:
            rows = connection.execute(
                "SELECT version, name, content_sha256 FROM schema_migrations ORDER BY version"
            ).fetchall()
        else:
            with sqlite3.connect(db_path) as own_connection:
                rows = own_connection.execute(
                    "SELECT version, name, content_sha256 FROM schema_migrations ORDER BY version"
                ).fetchall()
    except sqlite3.Error as exc:
        if "no such table: schema_migrations" in str(exc):
            raise RuntimeError("migration 33 authority is absent: migration ledger is unavailable") from exc
        raise RuntimeError("migration ledger is unavailable") from exc
    expected_prefix = MIGRATIONS[: len(rows)]
    if len(rows) != len(expected_prefix) or [
        (int(version), str(name)) for version, name, _checksum in rows
    ] != [(migration.version, migration.name) for migration in expected_prefix]:
        raise RuntimeError("migration ledger is not a contiguous exact prefix")
    if len(rows) != len(MIGRATIONS):
        raise RuntimeError("migration ledger is incomplete for startup")
    for (version, _name, recorded_checksum), migration in zip(rows, expected_prefix, strict=True):
        recorded = None if recorded_checksum is None else str(recorded_checksum)
        if recorded in {None, "legacy_unknown"}:
            if int(version) >= 33:
                raise RuntimeError(
                    f"migration ledger checksum is missing for version {int(version)}"
                )
            continue
        if recorded != _migration_content_sha256(migration):
            raise RuntimeError(
                f"migration ledger checksum diverged for version {int(version)}"
            )


def _attest_sqlite_migration_33(db_path: str, *, connection: sqlite3.Connection | None = None) -> None:
    """Verify migration 33 ledger and portable ONT receipt/source table/column schema."""
    from migrations import runner as migration_runner
    from services.sqlite_schema_attestation import verify_portable_schema

    def _run(conn: sqlite3.Connection) -> None:
        ledger_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
        ledger_has_history = ledger_exists and conn.execute(
            "SELECT 1 FROM schema_migrations LIMIT 1"
        ).fetchone()
        if not ledger_has_history:
            raise RuntimeError(
                "migration 33 authority is absent; metadata bootstrap cannot substitute for migration history"
            )

        expected_checksum = migration_runner._migration_content_sha256(
            next(migration for migration in migration_runner.MIGRATIONS if migration.version == 33)
        )
        ledger = conn.execute(
            "SELECT name, content_sha256 FROM schema_migrations WHERE version=33"
        ).fetchone()
        schema = verify_portable_schema(
            conn,
            required_tables={
                "ont_external_move_bam_registration_receipts": {
                    "id",
                    "candidate_id",
                    "run_id",
                    "observed_generation",
                    "raw_representation_id",
                    "server_relative_path",
                    "artifact_sha256",
                    "artifact_size_bytes",
                    "molecule_type",
                },
                "ont_move_table_sources": {
                    "id",
                    "run_id",
                    "observed_generation",
                    "raw_representation_id",
                    "source_job_id",
                    "external_registration_receipt_id",
                    "artifact_sha256",
                    "artifact_size_bytes",
                },
            },
            required_indexes={"ix_ont_external_move_bam_registration_generation"},
        )
        if ledger != ("add_ont_external_move_bam_receipts", expected_checksum) or not schema["ok"]:
            raise RuntimeError("migration 33 startup attestation failed")

    if connection is not None:
        _run(connection)
    else:
        with sqlite3.connect(db_path) as own_connection:
            _run(own_connection)


def _attest_sqlite_migration_34(db_path: str, *, connection: sqlite3.Connection | None = None) -> None:
    """Verify migration 34 ledger and portable move-source attempt-lineage columns."""
    from migrations import runner as migration_runner
    from services.sqlite_schema_attestation import verify_portable_schema

    expected_checksum = migration_runner._migration_content_sha256(
        next(migration for migration in migration_runner.MIGRATIONS if migration.version == 34)
    )

    def _run(conn: sqlite3.Connection) -> None:
        ledger = conn.execute(
            "SELECT name, content_sha256 FROM schema_migrations WHERE version=34"
        ).fetchone()
        schema = verify_portable_schema(
            conn,
            required_tables={
                "ont_move_table_sources": {
                    "id",
                    "attempt_number",
                    "predecessor_move_source_id",
                    "source_job_id",
                    "external_registration_receipt_id",
                    "validation_state",
                },
            },
            required_indexes={
                "ix_ont_move_sources_generation",
                "ix_ont_move_sources_state",
                "ix_ont_move_sources_predecessor",
            },
        )
        if ledger != ("add_ont_move_source_attempt_lineage", expected_checksum) or not schema["ok"]:
            raise RuntimeError("migration 34 startup attestation failed")

    if connection is not None:
        _run(connection)
    else:
        with sqlite3.connect(db_path) as own_connection:
            _run(own_connection)


def _attest_sqlite_migration_38(db_path: str, *, connection: sqlite3.Connection | None = None) -> None:
    """Verify migration 38 ledger identity."""
    from migrations import runner as migration_runner

    expected_checksum = migration_runner._migration_content_sha256(
        next(migration for migration in migration_runner.MIGRATIONS if migration.version == 38)
    )

    def _run(conn: sqlite3.Connection) -> None:
        ledger = conn.execute(
            "SELECT name, content_sha256 FROM schema_migrations WHERE version=38"
        ).fetchone()
        if ledger != ("seal_ont_move_source_terminal_immutability", expected_checksum):
            raise RuntimeError("migration 38 startup attestation failed")

    if connection is not None:
        _run(connection)
    else:
        with sqlite3.connect(db_path) as own_connection:
            _run(own_connection)


def _attest_sqlite_migration_39(db_path: str, *, connection: sqlite3.Connection | None = None) -> None:
    """Verify migration 39 ledger identity and portable external receipt columns."""
    from migrations import runner as migration_runner
    from services.sqlite_schema_attestation import verify_portable_schema

    expected_checksum = migration_runner._migration_content_sha256(
        next(migration for migration in migration_runner.MIGRATIONS if migration.version == 39)
    )

    def _run(conn: sqlite3.Connection) -> None:
        ledger = conn.execute(
            "SELECT name, content_sha256 FROM schema_migrations WHERE version=39"
        ).fetchone()
        schema = verify_portable_schema(
            conn,
            required_tables={
                "ont_move_table_sources": {"id", "external_registration_receipt_id"},
                "ont_external_move_bam_registration_receipts": {"id", "artifact_sha256"},
            },
        )
        if ledger != ("seal_ont_external_move_bam_receipt_binding", expected_checksum) or not schema["ok"]:
            raise RuntimeError("migration 39 startup attestation failed")

    if connection is not None:
        _run(connection)
    else:
        with sqlite3.connect(db_path) as own_connection:
            _run(own_connection)


def _attest_sqlite_migration_40(db_path: str, *, connection: sqlite3.Connection | None = None) -> None:
    """Verify migration 40 ledger identity and portable ONT raw-signal lookup table."""
    from migrations import runner as migration_runner
    from services.sqlite_schema_attestation import verify_portable_schema

    expected_checksum = migration_runner._migration_content_sha256(
        next(migration for migration in migration_runner.MIGRATIONS if migration.version == 40)
    )

    def _run(conn: sqlite3.Connection) -> None:
        ledger = conn.execute(
            "SELECT name, content_sha256 FROM schema_migrations WHERE version=40"
        ).fetchone()
        schema = verify_portable_schema(
            conn,
            required_tables={
                "ont_raw_signal_lookups": {"id", "state"},
            },
        )
        if (
            ledger != ("seal_ont_raw_signal_lookup_terminal_immutability", expected_checksum)
            or not schema["ok"]
        ):
            raise RuntimeError("migration 40 startup attestation failed")

    if connection is not None:
        _run(connection)
    else:
        with sqlite3.connect(db_path) as own_connection:
            _run(own_connection)


def _attest_sqlite_startup(db_path: str) -> None:
    """Run portable core SQLite startup attestations over a single connection."""
    from services.sqlite_schema_attestation import verify_portable_schema

    with sqlite3.connect(db_path) as connection:
        _attest_sqlite_migration_ledger(db_path, connection=connection)
        _attest_sqlite_migration_33(db_path, connection=connection)
        _attest_sqlite_migration_34(db_path, connection=connection)
        _attest_sqlite_migration_38(db_path, connection=connection)
        _attest_sqlite_migration_39(db_path, connection=connection)
        _attest_sqlite_migration_40(db_path, connection=connection)
        metrics_schema = verify_portable_schema(
            connection,
            required_tables={
                "design_metrics": {"id", "design_id", "namespace", "metric_key", "value_num", "value_text"},
                "job_metrics": {"id", "job_id", "namespace", "metric_key", "value_num", "value_text"},
            },
        )
        if not metrics_schema["ok"]:
            raise RuntimeError(f"migration 57 metric tables attestation failed: {metrics_schema!r}")


try:
    import metric_models as _metric_models  # noqa: F401 - register DesignMetric/JobMetric on Base.metadata
except Exception:
    _metric_models = None


async def init_db():
    """Require an already migrated authoritative core database before startup."""
    if engine.dialect.name == "sqlite":
        db_path = engine.url.database
        if not db_path or db_path == ":memory:":
            raise RuntimeError(
                "SQLite startup migrations require a durable filesystem database path"
            )
    else:
        db_path = None

    async with engine.begin() as conn:
        if engine.dialect.name == "sqlite":
            await conn.execute(text("PRAGMA journal_mode=WAL"))
            await conn.execute(text("PRAGMA busy_timeout=30000"))

    if db_path is not None:
        await asyncio.to_thread(_attest_sqlite_startup, str(db_path))

    async with engine.begin() as conn:
        await ensure_project_job_cards_tables(conn)
        await _ensure_design_universal_metric_indexes(conn)
        if engine.dialect.name == "sqlite":
            await _ensure_remote_hotpath_indexes(conn)


async def _ensure_design_universal_metric_indexes(conn):
    """Install portable composite indexes on designs for both SQLite and PostgreSQL."""
    for stmt in (
        "CREATE INDEX IF NOT EXISTS ix_designs_job_id_ipsae ON designs (job_id, ipsae)",
        "CREATE INDEX IF NOT EXISTS ix_designs_job_id_iptm ON designs (job_id, iptm)",
        "CREATE INDEX IF NOT EXISTS ix_designs_job_id_plddt_overall ON designs (job_id, plddt_overall)",
        "CREATE INDEX IF NOT EXISTS ix_designs_job_id_pae_interaction ON designs (job_id, pae_interaction)",
        "CREATE INDEX IF NOT EXISTS ix_designs_job_id_ranking_score ON designs (job_id, ranking_score)",
        "CREATE INDEX IF NOT EXISTS ix_designs_producer_model_passed_screen ON designs (producer_model_id, passed_screen)",
    ):
        await conn.execute(text(stmt))


async def _ensure_remote_hotpath_indexes(conn):
    """Install SQLite partial expression indexes for 3s worker remote-claim/prestage polls."""
    statements = (
        ("CREATE INDEX IF NOT EXISTS ix_jobs_active_remote_claim "
         "ON jobs (execution_target_id) "
         "WHERE execution_target_id IS NOT NULL "
         "AND json_extract(provenance, '$.remote_execution_assignment.policy') = 'vram_packing' "
         "AND json_extract(provenance, '$.remote_execution_assignment.lease_id') IS NOT NULL "
         "AND json_extract(provenance, '$.remote_execution_assignment.released_at') IS NULL"),
        ("CREATE INDEX IF NOT EXISTS ix_jobs_prestaged_target_id "
         "ON jobs (json_extract(provenance, '$.remote_prestaged_attempt.execution_target_id')) "
         "WHERE json_extract(provenance, '$.remote_prestaged_attempt.execution_target_id') IS NOT NULL"),
        ("CREATE INDEX IF NOT EXISTS ix_jobs_permanent_delete_cleanup "
         "ON jobs (execution_target_id) "
         "WHERE execution_target_id IS NOT NULL "
         "AND json_extract(params, '$.permanent_delete_cleanup') = 1"),
        ("CREATE INDEX IF NOT EXISTS ix_jobs_remote_state_active "
         "ON jobs (remote_state) "
         "WHERE remote_state IN ('results_available', 'returning')"),
        ("CREATE INDEX IF NOT EXISTS ix_jobs_remote_diag_returning "
         "ON jobs (status) "
         "WHERE execution_target_id IS NOT NULL "
         "AND status IN ('failed', 'cancelled') "
         "AND json_extract(provenance, '$.remote_diagnostics.state') = 'returning'"),
        ("CREATE INDEX IF NOT EXISTS ix_execution_targets_active "
         "ON execution_targets (active, state)"),
        ("CREATE INDEX IF NOT EXISTS ix_execution_targets_leased_nonnull "
         "ON execution_targets (leased_job_id) "
         "WHERE leased_job_id IS NOT NULL"),
        ("CREATE INDEX IF NOT EXISTS ix_jobs_model_status "
         "ON jobs (model_id, status)"),
        ("CREATE INDEX IF NOT EXISTS ix_jobs_queue_sched "
         "ON jobs (queue_status, paused, priority DESC, created_at)"),
        ("CREATE INDEX IF NOT EXISTS ix_jobs_status_awaiting "
         "ON jobs (status, awaiting_input)"),
        ("CREATE INDEX IF NOT EXISTS ix_jobs_awaiting_true "
         "ON jobs (id) WHERE awaiting_input = 1"),
        ("CREATE INDEX IF NOT EXISTS ix_jobs_mutation_seed_pending "
         "ON jobs (batch_id) "
         "WHERE batch_id IS NOT NULL "
         "AND json_extract(params, '$.mutation_seed_refinement_trigger') IS NOT NULL"),
        ("CREATE INDEX IF NOT EXISTS ix_jobs_target_started_at "
         "ON jobs (execution_target_id, started_at) "
         "WHERE execution_target_id IS NOT NULL"),
        ("CREATE INDEX IF NOT EXISTS ix_jobs_target_claimed_at "
         "ON jobs (execution_target_id, json_extract(provenance, '$.remote_execution_assignment.claimed_at')) "
         "WHERE execution_target_id IS NOT NULL "
         "AND json_extract(provenance, '$.remote_execution_assignment.claimed_at') IS NOT NULL"),
        ("CREATE INDEX IF NOT EXISTS ix_analysis_runs_dispatch "
         "ON analysis_runs (status, resource_class, queued_at, id)"),
        ("CREATE INDEX IF NOT EXISTS ix_jobs_binder_recovery_roots "
         "ON jobs (status) "
         "WHERE status = 'completed' "
         "AND (json_extract(provenance, '$.binder_round_request.enabled') = 1 "
         "OR json_extract(provenance, '$.sequence_design_request.enabled') = 1)"),
        ("CREATE INDEX IF NOT EXISTS ix_jobs_binder_recovery_predictions "
         "ON jobs (status) "
         "WHERE status = 'completed' "
         "AND json_extract(provenance, '$.binder_round_step.stage') = 'prediction'"),
        ("CREATE INDEX IF NOT EXISTS ix_jobs_binder_recovery_selected "
         "ON jobs (id) "
         "WHERE json_extract(provenance, '$.binder_round_progress.selected_rounds') IS NOT NULL"),
    )
    for stmt in statements:
        await conn.execute(text(stmt))
    # Populate sqlite_stat1 so SQLite picks tiny partial indexes (e.g.
    # ix_jobs_active_remote_claim) over broader indexes on the same leading column.
    stat_tbl = (await conn.execute(text(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_stat1'"
    ))).scalar_one_or_none()
    needs_analyze = stat_tbl is None
    if not needs_analyze:
        has_claim_stat = (await conn.execute(text(
            "SELECT 1 FROM sqlite_stat1 WHERE idx='ix_jobs_active_remote_claim' LIMIT 1"
        ))).scalar_one_or_none()
        has_started_stat = (await conn.execute(text(
            "SELECT 1 FROM sqlite_stat1 WHERE idx='ix_jobs_target_started_at' LIMIT 1"
        ))).scalar_one_or_none()
        needs_analyze = (has_claim_stat is None or has_started_stat is None)
    if needs_analyze:
        await conn.execute(text("PRAGMA analysis_limit=400"))
        await conn.execute(text("ANALYZE"))


async def _ensure_sqlite_indexes(conn):
    """Install indexes required by high-volume list/count paths on legacy DBs."""
    await conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ngs_reference_set_manifests_source_job_id "
            "ON ngs_reference_set_manifests (source_job_id)"
        )
    )
    await conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ngs_reference_set_manifests_manifest_sha256 "
            "ON ngs_reference_set_manifests (manifest_sha256)"
        )
    )
    await conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ngs_reference_set_mappings_reference_set_id "
            "ON ngs_reference_set_mappings (reference_set_id)"
        )
    )
    await conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ngs_reference_set_mappings_unit_id "
            "ON ngs_reference_set_mappings (unit_id)"
        )
    )
    await conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ngs_pooled_reference_targets_reference_set_id "
            "ON ngs_pooled_reference_targets (reference_set_id)"
        )
    )
    await conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ngs_pooled_reference_targets_target_id "
            "ON ngs_pooled_reference_targets (target_id)"
        )
    )
    await conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ngs_pooled_assignment_releases_assignment_job_id "
            "ON ngs_pooled_assignment_releases (assignment_job_id)"
        )
    )
    await conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ngs_pooled_assignment_releases_reference_set_id "
            "ON ngs_pooled_assignment_releases (reference_set_id)"
        )
    )
    await conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ngs_pooled_assignment_release_targets_release_id "
            "ON ngs_pooled_assignment_release_targets (release_id)"
        )
    )
    await conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ngs_pooled_assignment_release_targets_assignment_job_id "
            "ON ngs_pooled_assignment_release_targets (assignment_job_id)"
        )
    )
    await _ensure_project_job_cards_indexes(conn)


async def _ensure_project_job_cards_indexes(conn):
    """Install idempotent indexes for project_job_cards on legacy and fresh DBs."""
    await conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_project_job_cards_project_state_pos "
            "ON project_job_cards (project_id, card_state, queue_position)"
        )
    )
    await conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_project_job_cards_active_job "
            "ON project_job_cards (active_job_id)"
        )
    )
    await conn.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_project_job_cards_setup_context "
            "ON project_job_cards (source_setup_context_id) "
            "WHERE source_setup_context_id IS NOT NULL"
        )
    )


async def ensure_project_job_cards_tables(conn):
    """Idempotently create project_job_cards tables and indexes on migrated core DBs."""
    await conn.run_sync(
        lambda sync_conn: Base.metadata.create_all(
            sync_conn,
            tables=[ProjectJobCard.__table__, ProjectJobCardDispatchClaim.__table__],
            checkfirst=True,
        )
    )
    if conn.dialect.name == "sqlite":
        await _ensure_project_job_cards_indexes(conn)


async def _ensure_ngs_reference_set_immutability(conn):
    """No-op compatibility stub: legacy SQLite triggers were retired in Migration 57."""
    del conn
    return None


async def get_session() -> AsyncSession:
    """Dependency for getting database session."""
    async with async_session() as session:
        yield session
