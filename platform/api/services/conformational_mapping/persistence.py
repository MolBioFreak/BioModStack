"""Transactional persistence and lifecycle authority for canonical CM products."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import secrets
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any, Mapping

import pyarrow as pa
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from database import (
    ConformationalMappingArtifact,
    ConformationalMappingLandscapeRow,
    ConformationalMappingRecord,
    ConformationalMappingRequest,
    ConformationalMappingStateLandscapeAnalysisHeader,
    ConformationalMappingStateLandscapeAnalysisPair,
    ConformationalMappingStateLandscapeAnalysisRow,
    Job,
    ScientificArtifactReceipt,
)
from services.scientific_artifacts import (
    ScientificArtifactError,
    artifact_reference,
    count_rows,
    publish_json_payload,
    publish_table_rows,
    query_rows,
    resolve_json_value,
)

from .bioemu2_contract import BIOEMU2_BACKEND, BioEmu2ContractError, parse_bioemu2_nonfinite_omitted_candidate_ids
from .contracts import (
    ContractValidationError,
    canonical_json_bytes,
    canonical_sha256,
    validate_contract_bundle,
    validate_schema,
)
from .frustratometer_adapter import (
    build_cm_landscape_from_frustratometer_output,
    load_frustratometer_candidate_output_roots,
)
from .state_landscape_analysis import (
    MAX_STATE_LANDSCAPE_COMPARISON_ROWS,
    StateLandscapeAnalysisError,
    validate_state_landscape_analysis_binding,
)


RESULT_CONTRACT_BY_BACKEND = {
    "protenix_v2_ensemble": "conformational_mapping_protenix_v1",
    "opendde_v2_ensemble": "conformational_mapping_opendde_v1",
    BIOEMU2_BACKEND: "conformational_mapping_bioemu2_v1",
    "confornets": "conformational_mapping_confornets_v1",
    "external_import": "conformational_mapping_import_v1",
}


def _ensure_bioemu2_result_contract_registered() -> None:
    from services import result_contracts as _rc

    if any(item.contract_id == "conformational_mapping_bioemu2_v1" for item in _rc._RESULT_CONTRACT_DEFINITIONS):
        return
    _rc._RESULT_CONTRACT_DEFINITIONS.append(
        _rc.ResultContractDefinition(
            contract_id="conformational_mapping_bioemu2_v1",
            model_ids=["conformational_mapping"],
            artifact_classes=["monomer_conformation"],
            result_sets=["cm_bioemu2_ensemble"],
            supported_analyzers=list(_rc._CM_ANALYZERS),
            viewer_capabilities=list(_rc._CM_VIEWER_CAPABILITIES),
            required_fields=["artifact_class", "candidate_id", "backend_coordinates", "manifest_sha256"],
            required_artifacts=["structure", "native_manifest", "ensemble_manifest"],
            notes="Complete-complex BioEmu2 all-atom conformational hypotheses with physicality metadata.",
        )
    )


_ensure_bioemu2_result_contract_registered()
TERMINAL_STATES = frozenset({"completed", "failed", "cancelled"})
RETRYABLE_STATES = frozenset({"failed", "cancelled"})
# A state-analysis artifact cannot materialize more rows than this derivation cap.
# Rejecting larger offsets prevents direct callers from binding unrepresentable
# Python integers into SQLite while retaining every potentially reachable page.
MAX_STATE_LANDSCAPE_ANALYSIS_PAGE_OFFSET = MAX_STATE_LANDSCAPE_COMPARISON_ROWS
_RECORD_TYPES = frozenset(
    {
        "request", "ensemble", "native_manifest", "structure_map", "landscape", "frustratometer_summary",
        "analysis", "state_landscape_analysis", "handoff", "resampling", "lineage", "support",
        "missingness", "failure_receipt", "bioemu2_mds", "bioemu2_convergence",
    }
)
_REPLACEABLE_BIOEMU2_ANALYTICS_STATUSES = frozenset({"unavailable", "failed", "not_computed"})
_CM_LANDSCAPE_PARQUET_SCHEMA = pa.schema([
    pa.field("id", pa.string(), nullable=False),
    pa.field("candidate_id", pa.string(), nullable=False),
    pa.field("entity_instance_id", pa.string(), nullable=False),
    pa.field("auth_asym_id", pa.string(), nullable=False),
    pa.field("auth_seq_id", pa.string(), nullable=False),
    pa.field("insertion_code", pa.string(), nullable=False),
    pa.field("sequence_index", pa.int64(), nullable=False),
    pa.field("wt", pa.string(), nullable=False),
    pa.field("mutation_aa", pa.string(), nullable=False),
    pa.field("score", pa.float64()),
    pa.field("score_class", pa.string()),
    pa.field("scoreable", pa.bool_(), nullable=False),
    pa.field("status", pa.string(), nullable=False),
    pa.field("reason", pa.string()),
    pa.field("provenance_json", pa.string(), nullable=False),
])


class ConformationalPersistenceError(ValueError):
    """Canonical state could not be persisted without partial visibility."""


class StateLandscapeAnalysisProjectionAbsent(ConformationalPersistenceError):
    """The request has no selected immutable state-analysis projection."""


class StateLandscapeAnalysisProjectionAmbiguous(ConformationalPersistenceError):
    """The request has more than one state-analysis projection without a selector."""


def _landscape_provenance(landscape: Mapping[str, Any]) -> dict[str, str]:
    """Preserve legacy v1 truth: retain image identity when present, never invent it."""

    provenance = {
        "raw_csv_sha256": str(landscape["raw_csv_sha256"]),
        "checkpoint_sha256": str(landscape["checkpoint_sha256"]),
        "tool_sha256": str(landscape["tool_sha256"]),
        "threshold_policy_sha256": str(landscape["threshold_policy_sha256"]),
    }
    if landscape.get("container_sha256") is not None:
        provenance["container_sha256"] = str(landscape["container_sha256"])
    return provenance


def issue_request_capability() -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    return token, hashlib.sha256(token.encode("utf-8")).hexdigest()


def capability_matches(token: str | None, expected_digest: str | None) -> bool:
    import hmac

    return bool(
        token and expected_digest and len(expected_digest) == 64
        and hmac.compare_digest(hashlib.sha256(token.encode("utf-8")).hexdigest(), expected_digest)
    )


async def get_request(session: AsyncSession, request_id: str) -> ConformationalMappingRequest | None:
    return (
        await session.execute(
            select(ConformationalMappingRequest).where(
                ConformationalMappingRequest.request_id == request_id
            )
        )
    ).scalar_one_or_none()


async def register_prepared_request(
    session: AsyncSession,
    *,
    job: Job,
    principal_id: str,
    request: Mapping[str, Any],
    coordinate_plan: Mapping[str, Any],
    resume_key: str,
    capability_sha256: str,
) -> ConformationalMappingRequest:
    """Register one job/request/plan identity in the caller's transaction."""

    existing = (
        await session.execute(
            select(ConformationalMappingRequest).where(
                ConformationalMappingRequest.request_sha256 == request["request_sha256"]
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.principal_id != principal_id:
            raise ConformationalPersistenceError("request identity belongs to another principal")
        return existing
    result_contract_id = RESULT_CONTRACT_BY_BACKEND.get(request["backend"])
    if result_contract_id is None:
        raise ConformationalPersistenceError("unknown backend has no result contract")
    progress = {
        "phase": "prepared", "completed_coordinates": 0,
        "expected_coordinates": coordinate_plan["expected_cardinality"],
        "request_capability_sha256": capability_sha256,
    }
    record = ConformationalMappingRequest(
        request_id=request["request_id"], job_id=job.id, principal_id=principal_id,
        backend=request["backend"], status="prepared", request_sha256=request["request_sha256"],
        coordinate_plan_sha256=coordinate_plan["coordinate_plan_sha256"], resume_key=resume_key,
        result_contract_id=result_contract_id, request_json=dict(request),
        coordinate_plan_json=dict(coordinate_plan), progress_json=progress,
    )
    # The request owns a non-deferrable SQLite FK to jobs.  The two models do
    # not have an ORM relationship, so SQLAlchemy's unit of work cannot infer
    # their dependency order; flush the parent before making the request
    # insert visible to the database.
    session.add(job)
    await session.flush()
    session.add(record)
    await session.flush()
    return record


async def transition_request(
    session: AsyncSession,
    record: ConformationalMappingRequest,
    *,
    status: str,
    progress: Mapping[str, Any] | None = None,
    failure_receipt: Mapping[str, Any] | None = None,
    flush: bool = True,
) -> None:
    allowed = {
        "prepared": {"queued", "cancelled", "failed"},
        "queued": {"running", "cancelled", "failed"},
        "running": {"completed", "cancelled", "failed"},
        "failed": {"queued"}, "cancelled": {"queued"}, "completed": set(),
    }
    if status not in allowed.get(record.status, set()):
        raise ConformationalPersistenceError(f"invalid lifecycle transition {record.status}->{status}")
    record.status = status
    record.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    if progress is not None:
        current = dict(record.progress_json or {})
        current.update(progress)
        record.progress_json = current
    if status == "failed":
        if not failure_receipt:
            raise ConformationalPersistenceError("failed state requires an immutable failure receipt")
        record.failure_receipt_json = dict(failure_receipt)
        await _replace_record(
            session, record.request_id, "failure_receipt",
            canonical_sha256(failure_receipt), failure_receipt,
        )
    if status in TERMINAL_STATES:
        record.terminal_at = datetime.now(timezone.utc).replace(tzinfo=None)
    elif status == "queued":
        record.terminal_at = None
        # Failure receipts remain immutable audit records, but they are not the
        # current terminal authority after an admitted retry.
        record.failure_receipt_json = None
    if flush:
        await session.flush()


async def terminalize_failed_request_for_job(
    session: AsyncSession,
    *,
    job_id: str,
) -> bool:
    """Bind a published CM job failure to its still-active request atomically.

    This deliberately does not commit: callers publish the guarded Job terminal
    update and this typed request transition in one transaction.
    """

    job = await session.get(Job, job_id)
    if (
        job is None
        or job.stage_family != "conformational_mapping"
        or job.status != "failed"
    ):
        return False
    record = (
        await session.execute(
            select(ConformationalMappingRequest).where(
                ConformationalMappingRequest.job_id == job_id,
                ConformationalMappingRequest.status.in_(("prepared", "queued", "running")),
            )
        )
    ).scalar_one_or_none()
    if record is None:
        return False
    failure_receipt = {
        "schema_name": "cm_failure_receipt",
        "schema_version": 1,
        "request_id": record.request_id,
        "job_id": job.id,
        "terminal_state": "failed",
        "message": str(job.error_message or "canonical job failed"),
        "recorded_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    await transition_request(
        session,
        record,
        status="failed",
        progress={"phase": "failed"},
        failure_receipt=failure_receipt,
        flush=False,
    )
    return True


async def terminalize_cancelled_request_for_job(
    session: AsyncSession,
    *,
    job_id: str,
) -> bool:
    """Bind a cancelled CM job to its still-active request."""

    job = await session.get(Job, job_id)
    if (
        job is None
        or job.stage_family != "conformational_mapping"
        or job.status != "cancelled"
    ):
        return False
    record = (
        await session.execute(
            select(ConformationalMappingRequest).where(
                ConformationalMappingRequest.job_id == job_id,
                ConformationalMappingRequest.status.in_(("prepared", "queued", "running")),
            )
        )
    ).scalar_one_or_none()
    if record is None:
        return False
    await transition_request(
        session,
        record,
        status="cancelled",
        progress={"phase": "cancelled"},
        flush=False,
    )
    return True


def _contained_file(root: Path, relative_path: str) -> Path:
    pure = PurePosixPath(relative_path)
    if pure.is_absolute() or str(pure) != relative_path or any(part in {"", ".", ".."} for part in pure.parts) or "\\" in relative_path:
        raise ConformationalPersistenceError("manifest contains an unsafe relative path")
    candidate = root / Path(*pure.parts)
    candidate.relative_to(root)
    current = root
    for part in pure.parts:
        current = current / part
        try:
            info = os.lstat(current)
        except OSError as exc:
            raise ConformationalPersistenceError("manifest artifact is unavailable") from exc
        if stat.S_ISLNK(info.st_mode):
            raise ConformationalPersistenceError("manifest artifact path contains a symlink")
    if not stat.S_ISREG(os.lstat(candidate).st_mode):
        raise ConformationalPersistenceError("manifest artifact is not a safe regular file")
    return candidate


def _open_pinned_file(path: Path) -> tuple[int, int, str, os.stat_result, os.stat_result]:
    absolute = Path(os.path.abspath(path))
    parts = absolute.parts
    if len(parts) < 2 or parts[0] != os.sep:
        raise ConformationalPersistenceError("artifact path is not absolute")
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    parent_fd = os.open(os.sep, directory_flags)
    file_fd: int | None = None
    try:
        for component in parts[1:-1]:
            next_fd = os.open(component, directory_flags, dir_fd=parent_fd)
            os.close(parent_fd)
            parent_fd = next_fd
        leaf = parts[-1]
        file_fd = os.open(
            leaf,
            os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=parent_fd,
        )
        opened = os.fstat(file_fd)
        path_before = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
        return file_fd, parent_fd, leaf, opened, path_before
    except Exception:
        if file_fd is not None:
            os.close(file_fd)
        os.close(parent_fd)
        raise


def _same_file_identity(left: os.stat_result, right: os.stat_result) -> bool:
    return all(
        getattr(left, field) == getattr(right, field)
        for field in ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
    )


def _stable_file_measurement(
    path: Path, *, capture_bytes: bool = False,
) -> tuple[str, int, bytes | None]:
    try:
        file_fd, parent_fd, leaf, before, path_before = _open_pinned_file(path)
    except OSError as exc:
        raise ConformationalPersistenceError(f"artifact is unavailable: {path}") from exc
    try:
        if not stat.S_ISREG(before.st_mode):
            raise ConformationalPersistenceError("artifact is not a regular file")
        digest = hashlib.sha256()
        size = 0
        captured = bytearray() if capture_bytes else None
        while True:
            chunk = os.read(file_fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
            if captured is not None:
                captured.extend(chunk)
        after = os.fstat(file_fd)
        path_after = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
        visible_after = os.lstat(path)
        if not _same_file_identity(before, after) or not _same_file_identity(path_before, path_after) or not _same_file_identity(before, visible_after):
            raise ConformationalPersistenceError("artifact path or bytes changed during verification")
        if size != before.st_size:
            raise ConformationalPersistenceError("artifact size changed during verification")
        return digest.hexdigest(), size, bytes(captured) if captured is not None else None
    finally:
        os.close(file_fd)
        os.close(parent_fd)


async def _replace_record(
    session: AsyncSession,
    request_id: str,
    record_type: str,
    record_key: str,
    payload: Mapping[str, Any],
) -> None:
    if record_type not in _RECORD_TYPES:
        raise ConformationalPersistenceError("unknown canonical record type")
    digest = canonical_sha256(payload)
    existing = (
        await session.execute(
            select(ConformationalMappingRecord).where(
                ConformationalMappingRecord.request_id == request_id,
                ConformationalMappingRecord.record_type == record_type,
                ConformationalMappingRecord.record_key == record_key,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.content_sha256 != digest:
            raise ConformationalPersistenceError("record identity conflicts with previously ingested bytes")
        return
    artifact_reference = await publish_json_payload(
        session,
        owner_kind="conformational_mapping_record",
        owner_id=f"{request_id}:{record_type}:{record_key}",
        role="payload",
        schema_id=f"bms.cm.{record_type}.v1",
        payload=payload,
        source_sha256=digest,
    )
    session.add(
        ConformationalMappingRecord(
            id=str(uuid.uuid4()), request_id=request_id, record_type=record_type,
            record_key=record_key, content_sha256=digest, payload_json=artifact_reference,
        )
    )


async def persist_derived_record(
    session: AsyncSession,
    request_id: str,
    *,
    record_type: str,
    record_key: str,
    payload: Mapping[str, Any],
) -> None:
    """Persist one validated server-produced derived authority idempotently."""

    if record_type == "state_landscape_analysis":
        raise ConformationalPersistenceError(
            "state landscape analysis must be persisted through canonical result-bundle ingestion"
        )
    schema_by_type = {
        "structure_map": "cm_structure_map_v1",
        "landscape": "cm_frustration_landscape_v1",
        "frustratometer_summary": "cm_frustratometer_summary_v1",
        "analysis": "cm_analysis_v1",
        "handoff": "cm_mutagenesis_handoff_v1",
    }
    schema = schema_by_type.get(record_type)
    if schema:
        try:
            validate_schema(schema, payload)
        except (ContractValidationError, KeyError, TypeError) as exc:
            raise ConformationalPersistenceError(str(exc)) from exc
    await _replace_record(session, request_id, record_type, record_key, payload)


async def persist_bioemu2_mds_record(
    session: AsyncSession,
    request_id: str,
    payload: Mapping[str, Any],
    *,
    record_key: str = "cm_bioemu2_mds_v1",
) -> None:
    """Persist or upgrade a controller-computed BioEmu2 Stats Toolkit MDS record."""

    digest = canonical_sha256(payload)
    existing = (
        await session.execute(
            select(ConformationalMappingRecord).where(
                ConformationalMappingRecord.request_id == request_id,
                ConformationalMappingRecord.record_type == "bioemu2_mds",
                ConformationalMappingRecord.record_key == record_key,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.content_sha256 == digest:
            return
        existing_payload = resolve_json_value(existing.payload_json)
        if (
            isinstance(existing_payload, Mapping)
            and existing_payload.get("status") in _REPLACEABLE_BIOEMU2_ANALYTICS_STATUSES
        ):
            await session.execute(
                delete(ConformationalMappingRecord).where(
                    ConformationalMappingRecord.id == existing.id,
                )
            )
            await session.flush()
            artifact_ref = await publish_json_payload(
                session,
                owner_kind="conformational_mapping_record",
                owner_id=f"{request_id}:bioemu2_mds:{record_key}:{digest[:16]}",
                role="payload",
                schema_id="bms.cm.bioemu2_mds.v1",
                payload=payload,
                source_sha256=digest,
            )
            session.add(
                ConformationalMappingRecord(
                    id=str(uuid.uuid4()),
                    request_id=request_id,
                    record_type="bioemu2_mds",
                    record_key=record_key,
                    content_sha256=digest,
                    payload_json=artifact_ref,
                )
            )
            await session.flush()
            return
        raise ConformationalPersistenceError("bioemu2_mds record conflicts with previously ingested bytes")
    await _replace_record(session, request_id, "bioemu2_mds", record_key, payload)
    await session.flush()


async def persist_bioemu2_convergence_record(
    session: AsyncSession,
    request_id: str,
    payload: Mapping[str, Any],
    *,
    record_key: str = "cm_bioemu2_convergence_v1",
) -> None:
    """Persist or upgrade a controller-computed BioEmu2 Stats Toolkit convergence record."""

    digest = canonical_sha256(payload)
    existing = (
        await session.execute(
            select(ConformationalMappingRecord).where(
                ConformationalMappingRecord.request_id == request_id,
                ConformationalMappingRecord.record_type == "bioemu2_convergence",
                ConformationalMappingRecord.record_key == record_key,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.content_sha256 == digest:
            return
        existing_payload = resolve_json_value(existing.payload_json)
        if (
            isinstance(existing_payload, Mapping)
            and existing_payload.get("status") in _REPLACEABLE_BIOEMU2_ANALYTICS_STATUSES
        ):
            await session.execute(
                delete(ConformationalMappingRecord).where(
                    ConformationalMappingRecord.id == existing.id,
                )
            )
            await session.flush()
            artifact_ref = await publish_json_payload(
                session,
                owner_kind="conformational_mapping_record",
                owner_id=f"{request_id}:bioemu2_convergence:{record_key}:{digest[:16]}",
                role="payload",
                schema_id="bms.cm.bioemu2_convergence.v1",
                payload=payload,
                source_sha256=digest,
            )
            session.add(
                ConformationalMappingRecord(
                    id=str(uuid.uuid4()),
                    request_id=request_id,
                    record_type="bioemu2_convergence",
                    record_key=record_key,
                    content_sha256=digest,
                    payload_json=artifact_ref,
                )
            )
            await session.flush()
            return
        raise ConformationalPersistenceError("bioemu2_convergence record conflicts with previously ingested bytes")
    await _replace_record(session, request_id, "bioemu2_convergence", record_key, payload)
    await session.flush()


async def supersede_cm_analysis_bundle(
    session: AsyncSession,
    request_id: str,
    *,
    analysis: Mapping[str, Any],
    support: Mapping[str, Any],
    missingness: Mapping[str, Any],
) -> None:
    """Replace persisted analysis/support/missingness records after an explicit controller Stats Toolkit recompute."""
    validate_schema("cm_analysis_v1", analysis)
    await session.execute(
        delete(ConformationalMappingRecord).where(
            ConformationalMappingRecord.request_id == request_id,
            ConformationalMappingRecord.record_type.in_(("analysis", "support", "missingness")),
        )
    )
    await session.flush()
    for record_type, payload in (
        ("analysis", analysis),
        ("support", support),
        ("missingness", missingness),
    ):
        record_key = str(payload.get("analysis_id") or "0")
        digest = canonical_sha256(payload)
        artifact_ref = await publish_json_payload(
            session,
            owner_kind="conformational_mapping_record",
            owner_id=f"{request_id}:{record_type}:{record_key}:{digest[:16]}",
            role="payload",
            schema_id=f"bms.cm.{record_type}.v1",
            payload=payload,
            source_sha256=digest,
        )
        session.add(
            ConformationalMappingRecord(
                id=str(uuid.uuid4()),
                request_id=request_id,
                record_type=record_type,
                record_key=record_key,
                content_sha256=digest,
                payload_json=artifact_ref,
            )
        )
    await session.flush()


def _cm_landscape_artifact_rows(
    request_id: str, landscape: Mapping[str, Any]
) -> list[dict[str, Any]]:
    candidate_id = str(landscape["candidate_id"])
    provenance_json = canonical_json_bytes(_landscape_provenance(landscape)).decode("utf-8")
    rows: list[dict[str, Any]] = []
    for residue in landscape["residues"]:
        for slot in residue["slots"]:
            identity = [
                request_id,
                candidate_id,
                residue["entity_instance_id"],
                residue["auth_asym_id"],
                str(residue["auth_seq_id"]),
                residue["insertion_code"],
                residue["sequence_index"],
                residue["wt"],
                slot["mutation_aa"],
            ]
            rows.append({
                "id": "cm_landscape_row_" + canonical_sha256(identity)[:64],
                "candidate_id": candidate_id,
                "entity_instance_id": str(residue["entity_instance_id"]),
                "auth_asym_id": str(residue["auth_asym_id"]),
                "auth_seq_id": str(residue["auth_seq_id"]),
                "insertion_code": str(residue["insertion_code"]),
                "sequence_index": int(residue["sequence_index"]),
                "wt": str(residue["wt"]),
                "mutation_aa": str(slot["mutation_aa"]),
                "score": None if slot["score"] is None else float(slot["score"]),
                "score_class": None if slot["class"] is None else str(slot["class"]),
                "scoreable": bool(slot["scoreable"]),
                "status": str(slot["status"]),
                "reason": None if slot["reason"] is None else str(slot["reason"]),
                "provenance_json": provenance_json,
            })
    return rows


def _artifact_reference_from_receipt(
    receipt: ScientificArtifactReceipt,
) -> dict[str, Any]:
    return artifact_reference(
        artifact_id=receipt.artifact_id,
        owner_kind=receipt.owner_kind,
        owner_id=receipt.owner_id,
        role=receipt.role,
        schema_id=receipt.schema_id,
        schema_version=receipt.artifact_schema_version,
        content_sha256=receipt.content_sha256,
        size_bytes=receipt.size_bytes,
        row_count=receipt.row_count,
        relative_path=receipt.relative_path,
    )


async def persist_landscape_matrix(
    session: AsyncSession,
    request_id: str,
    landscape: Mapping[str, Any],
) -> None:
    """Persist exactly one candidate matrix, with hash-idempotent retry."""

    validate_schema("cm_frustration_landscape_v1", landscape)
    candidate_id = str(landscape["candidate_id"])
    existing = (
        await session.execute(
            select(ConformationalMappingRecord).where(
                ConformationalMappingRecord.request_id == request_id,
                ConformationalMappingRecord.record_type == "landscape",
                ConformationalMappingRecord.record_key == candidate_id,
            )
        )
    ).scalar_one_or_none()
    digest = canonical_sha256(landscape)
    if existing is not None and existing.content_sha256 != digest:
        raise ConformationalPersistenceError("candidate landscape conflicts with persisted matrix")
    if existing is None:
        await _replace_record(session, request_id, "landscape", candidate_id, landscape)
    artifact_rows = _cm_landscape_artifact_rows(request_id, landscape)
    await publish_table_rows(
        session,
        owner_kind="conformational_mapping_landscape",
        owner_id=f"{request_id}:{candidate_id}",
        role="rows",
        schema_id="bms.cm-landscape.v1",
        source_sha256=digest,
        rows=artifact_rows,
        schema=_CM_LANDSCAPE_PARQUET_SCHEMA,
    )


async def _preflight_state_landscape_analysis_projection(
    session: AsyncSession,
    request_id: str,
    analysis: Mapping[str, Any] | None,
) -> Mapping[str, Any] | None:
    """Reject projection identity conflicts before any canonical write is visible."""

    if analysis is None:
        return None
    analysis_id = str(analysis["analysis_id"])
    content_sha256 = canonical_sha256(analysis)
    existing = (
        await session.execute(
            select(ConformationalMappingStateLandscapeAnalysisHeader).where(
                ConformationalMappingStateLandscapeAnalysisHeader.request_id == request_id,
                ConformationalMappingStateLandscapeAnalysisHeader.analysis_id == analysis_id,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.content_sha256 != content_sha256:
            raise ConformationalPersistenceError(
                "state landscape analysis projection identity conflicts with persisted payload"
            )
        return None
    return analysis


def _state_analysis_availability(metrics: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Copy artifact availability into a compact query field; never recompute metrics."""

    return {
        str(name): {"status": metric["status"], "reason": metric["reason"]}
        for name, metric in metrics.items()
    }


async def _persist_preflighted_state_landscape_analysis_projection(
    session: AsyncSession,
    request_id: str,
    analysis: Mapping[str, Any] | None,
) -> None:
    """Write one already-bound projection before canonical record visibility."""

    if analysis is None:
        return
    analysis_id = str(analysis["analysis_id"])
    session.add(
        ConformationalMappingStateLandscapeAnalysisHeader(
            request_id=request_id,
            analysis_id=analysis_id,
            content_sha256=canonical_sha256(analysis),
            source_ensemble_sha256=str(analysis["source_ensemble_sha256"]),
            source_landscape_sha256=str(analysis["source_landscape_sha256"]),
            source_structure_map_sha256=str(analysis["source_structure_map_sha256"]),
            comparison_sha256=str(analysis["comparison_sha256"]),
            formula_version=str(analysis["formula_version"]),
            formula_sha256=str(analysis["formula_sha256"]),
            policy_sha256=str(analysis["policy_sha256"]),
            comparison_mode=str(analysis["comparison_mode"]),
            comparison_target_id=str(analysis["comparison_target_id"]),
            comparison_scope=str(analysis["comparison_scope"]),
            reference_backend_coordinates_json=(
                dict(analysis["reference_backend_coordinates"])
                if analysis["reference_backend_coordinates"] is not None else None
            ),
            reference_candidate_id=analysis["reference_candidate_id"],
            pair_count=len(analysis["resolved_pairs"]),
            row_count=len(analysis["rows"]),
            exclusion_count=len(analysis["exclusion_ledger"]),
        )
    )
    for pair in analysis["resolved_pairs"]:
        session.add(
            ConformationalMappingStateLandscapeAnalysisPair(
                request_id=request_id,
                analysis_id=analysis_id,
                pair_id=str(pair["pair_id"]),
                candidate_a_id=str(pair["candidate_a_id"]),
                candidate_b_id=str(pair["candidate_b_id"]),
            )
        )
    for row in analysis["rows"]:
        identity = row["identity"]
        metrics = row["metrics"]
        session.add(
            ConformationalMappingStateLandscapeAnalysisRow(
                id="cm_state_analysis_row_" + canonical_sha256(
                    {"request_id": request_id, "analysis_id": analysis_id, "row": row}
                )[:64],
                request_id=request_id,
                analysis_id=analysis_id,
                pair_id=str(row["pair_id"]),
                candidate_a_id=str(row["candidate_a_id"]),
                candidate_b_id=str(row["candidate_b_id"]),
                target_id=str(identity["target_id"]),
                entity_instance_id=str(identity["entity_instance_id"]),
                auth_asym_id=str(identity["auth_asym_id"]),
                auth_seq_id=int(identity["auth_seq_id"]),
                insertion_code=str(identity["insertion_code"]),
                sequence_index=int(identity["sequence_index"]),
                validated_wt=str(identity["validated_wt"]),
                metrics_json=dict(metrics),
                availability_json=_state_analysis_availability(metrics),
            )
        )
    # Force projection writes before canonical records and terminal visibility.
    await session.flush()


async def ingest_result_bundle(
    session: AsyncSession,
    record: ConformationalMappingRequest,
    *,
    bundle: Mapping[str, Any],
    result_root: Path | str,
) -> None:
    """Validate every manifest/hash/cardinality relation before DB visibility."""

    try:
        core_bundle_keys = {
            'cm_request_v1', 'cm_complex_snapshot_v1', 'cm_native_artifacts_v1',
            'cm_ensemble_v1', 'cm_structure_map_v1',
            'cm_frustration_landscape_v1', 'cm_frustratometer_summary_v1',
            'cm_analysis_v1', 'cm_mutagenesis_handoff_v1',
            'cm_runtime_image_receipt_v1', 'cm_protenix_execution_snapshot_v1',
            'cm_protenix_runtime_attestation_v1', 'cm_bioemu2_execution_snapshot_v1',
            'cm_bioemu2_runtime_attestation_v1',
            'cm_opendde_execution_snapshot_v1', 'cm_opendde_runtime_attestation_v1',
        }
        core_bundle = {
            key: value for key, value in bundle.items()
            if key in core_bundle_keys and value is not None
        }
        allowed_extensions = {
            'cm_structure_maps', 'cm_frustration_landscapes', 'cm_mutagenesis_handoffs',
            'cm_resampling_v1', 'cm_lineage', 'cm_support', 'cm_missingness',
            'cm_state_landscape_analyses', 'cm_derived_files',
            'cm_complex_snapshots',
        }
        unknown = set(bundle) - core_bundle_keys - allowed_extensions
        if unknown:
            raise ConformationalPersistenceError(
                f"unknown canonical result bundle members: {sorted(unknown)}"
            )
        requested_state_analysis = "state_landscape_comparison" in record.request_json
        state_analysis_value = bundle.get("cm_state_landscape_analyses")
        request_requiredness_precheck = str(
            (record.request_json or {}).get("frustratometer_requiredness") or "required"
        )
        raw_summary_precheck = bundle.get("cm_frustratometer_summary_v1")
        optional_frustratometer_skipped = (
            request_requiredness_precheck == "optional"
            and isinstance(raw_summary_precheck, Mapping)
            and raw_summary_precheck.get("status") == "skipped"
        )
        if requested_state_analysis and not optional_frustratometer_skipped and (
            state_analysis_value is None
            or (isinstance(state_analysis_value, list) and not state_analysis_value)
        ):
            raise ConformationalPersistenceError("requested state landscape analysis is missing")
        validate_contract_bundle(core_bundle)
    except (ContractValidationError, KeyError, TypeError) as exc:
        raise ConformationalPersistenceError(str(exc)) from exc
    ensemble = bundle["cm_ensemble_v1"]
    native = bundle["cm_native_artifacts_v1"]
    if ensemble["request_id"] != record.request_id or ensemble["request_sha256"] != record.request_sha256:
        raise ConformationalPersistenceError("result bundle request identity mismatch")
    if ensemble["backend"] != record.backend:
        raise ConformationalPersistenceError("result bundle backend identity mismatch")
    if native["request_id"] != record.request_id or native["backend"] != record.backend:
        raise ConformationalPersistenceError("native manifest request/backend identity mismatch")
    if ensemble["terminal_status"] != "complete":
        raise ConformationalPersistenceError("only complete canonical ensembles may be ingested")
    plan = record.coordinate_plan_json
    omitted_nonfinite_count = 0
    if record.backend == BIOEMU2_BACKEND:
        try:
            omitted_nonfinite_count = len(parse_bioemu2_nonfinite_omitted_candidate_ids(ensemble.get("omissions") or []))
        except BioEmu2ContractError as exc:
            raise ConformationalPersistenceError(str(exc)) from exc
    if (
        ensemble["expected_cardinality"] != plan["expected_cardinality"]
        or ensemble["expected_coordinates"] != plan["coordinates"]
        or not ensemble["candidates"]
        or (len(ensemble["candidates"]) + omitted_nonfinite_count) != plan["expected_cardinality"]
    ):
        raise ConformationalPersistenceError("result coordinates do not equal stored request authority")
    if ensemble["native_manifest_path"] != "cm_native_artifacts_v1.json":
        raise ConformationalPersistenceError("native manifest path is not canonical")
    if record.backend in {"protenix_v2_ensemble", "opendde_v2_ensemble", BIOEMU2_BACKEND}:
        runtime_attestations = [
            item for item in native["files"]
            if item.get("candidate_id") is None and item.get("semantic_role") == "runtime_attestation"
        ]
        if len(runtime_attestations) != 1 or ensemble.get("runtime_attestation_sha256") != runtime_attestations[0]["sha256"]:
            label = "Protenix" if record.backend == "protenix_v2_ensemble" else ("OpenDDE v2" if record.backend == "opendde_v2_ensemble" else "BioEmu2")
            raise ConformationalPersistenceError(f"{label} runtime attestation is not bound to the ensemble")
    descriptor = ensemble.get("resume_descriptor")
    if ensemble.get("resumable") is True and ensemble.get("resume_key") == "0" * 64:
        raise ConformationalPersistenceError("resumable canonical result has no immutable resume identity")
    if ensemble.get("resumable") is True and not isinstance(descriptor, Mapping):
        raise ConformationalPersistenceError("resumable canonical result has no validated descriptor")
    if ensemble.get("resumable") is False and descriptor is not None:
        raise ConformationalPersistenceError("nonresumable canonical result has an invalid descriptor")
    resume_key_to_persist: str | None = None
    if record.resume_key == "0" * 64 and ensemble.get("resumable") is True:
        resume_key_to_persist = ensemble["resume_key"]
    elif ensemble["resume_key"] != record.resume_key:
        raise ConformationalPersistenceError("result bundle resume identity mismatch")
    root_input = Path(result_root)
    try:
        root_info = os.lstat(root_input)
    except OSError as exc:
        raise ConformationalPersistenceError("result root is unavailable") from exc
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        raise ConformationalPersistenceError("result root is not a real directory")
    root = root_input.resolve(strict=True)
    verified_artifacts: list[tuple[Mapping[str, Any], Path]] = []
    seen_paths: set[str] = set()
    for item in native["files"]:
        relative_path = item["relative_path"]
        if relative_path in seen_paths:
            raise ConformationalPersistenceError("native manifest contains a duplicate path")
        seen_paths.add(relative_path)
        path = _contained_file(root, relative_path)
        digest, byte_count, _captured_bytes = _stable_file_measurement(path)
        if digest != item["sha256"] or byte_count != item["bytes"]:
            raise ConformationalPersistenceError("native artifact hash or size mismatch")
        verified_artifacts.append((item, path))
    for item in bundle.get("cm_derived_files", []):
        if not isinstance(item, Mapping):
            raise ConformationalPersistenceError("derived artifact index contains a non-object")
        relative_path = str(item.get("relative_path") or "")
        if relative_path in seen_paths:
            raise ConformationalPersistenceError("derived artifact duplicates a native path")
        seen_paths.add(relative_path)
        path = _contained_file(root, relative_path)
        digest, byte_count, _captured_bytes = _stable_file_measurement(path)
        if digest != item.get("sha256") or byte_count != item.get("bytes"):
            raise ConformationalPersistenceError("derived artifact hash or size mismatch")
        verified_artifacts.append((item, path))

    optional_records = {
        'cm_structure_maps': 'structure_map', 'cm_frustration_landscapes': 'landscape',
        'cm_frustratometer_summary_v1': 'frustratometer_summary',
        'cm_analysis_v1': 'analysis', 'cm_state_landscape_analyses': 'state_landscape_analysis',
        'cm_mutagenesis_handoffs': 'handoff', 'cm_resampling_v1': 'resampling', 'cm_lineage': 'lineage',
        'cm_support': 'support', 'cm_missingness': 'missingness',
    }
    optional_schema = {
        'structure_map': 'cm_structure_map_v1',
        'landscape': 'cm_frustration_landscape_v1',
        'frustratometer_summary': 'cm_frustratometer_summary_v1',
        'analysis': 'cm_analysis_v1',
        'state_landscape_analysis': 'cm_state_landscape_analysis_v1',
        'handoff': 'cm_mutagenesis_handoff_v1',
    }
    ensemble_candidate_ids = {item['candidate_id'] for item in ensemble['candidates']}
    structure_maps = bundle.get('cm_structure_maps') or []
    landscapes = bundle.get('cm_frustration_landscapes') or []
    cm_structure_maps_for_persistence = structure_maps
    structure_map_ids = {
        str(value.get('candidate_id')) for value in structure_maps
        if isinstance(value, Mapping)
    }
    landscape_ids = {
        str(value.get('candidate_id')) for value in landscapes
        if isinstance(value, Mapping)
    }
    request_requiredness = str(
        (record.request_json or {}).get('frustratometer_requiredness') or 'required'
    )
    raw_summary = bundle.get('cm_frustratometer_summary_v1')
    frustra_summary: Mapping[str, Any] | None = None
    if raw_summary is not None:
        if not isinstance(raw_summary, Mapping):
            raise ConformationalPersistenceError('cm_frustratometer_summary_v1 must be an object')
        try:
            validate_schema('cm_frustratometer_summary_v1', raw_summary)
        except (ContractValidationError, KeyError, TypeError) as exc:
            raise ConformationalPersistenceError(str(exc)) from exc
        if raw_summary['requiredness'] != request_requiredness:
            raise ConformationalPersistenceError(
                'frustratometer_summary requiredness does not match stored request'
            )
        if raw_summary['total_candidates'] != len(ensemble_candidate_ids):
            raise ConformationalPersistenceError(
                'frustratometer_summary total_candidates does not match ensemble'
            )
        partition = set(raw_summary['scored_candidate_ids']) | set(raw_summary['skipped_candidate_ids'])
        if partition != ensemble_candidate_ids:
            raise ConformationalPersistenceError(
                'frustratometer_summary candidate partition does not match ensemble'
            )
        frustra_summary = raw_summary
    elif request_requiredness == 'disabled':
        raise ConformationalPersistenceError(
            'disabled Frustratometer result bundle requires cm_frustratometer_summary_v1'
        )
    if frustra_summary is not None and frustra_summary['status'] == 'skipped':
        if landscapes:
            raise ConformationalPersistenceError(
                'skipped Frustratometer run must not include frustration landscapes'
            )
        if bundle.get('cm_analysis_v1') is not None:
            raise ConformationalPersistenceError(
                'skipped Frustratometer run must not include canonical analysis'
            )
        raw_state_for_skipped = bundle.get('cm_state_landscape_analyses')
        if raw_state_for_skipped is not None and (
            not isinstance(raw_state_for_skipped, list) or raw_state_for_skipped
        ):
            raise ConformationalPersistenceError(
                'skipped Frustratometer run must not include state landscape analysis'
            )
        if structure_map_ids and structure_map_ids != ensemble_candidate_ids:
            raise ConformationalPersistenceError(
                'derived structure-map candidate set must match the ensemble when materialized'
            )
    elif frustra_summary is not None and frustra_summary['status'] == 'partial':
        expected_scored_ids = set(frustra_summary['scored_candidate_ids'])
        if landscape_ids != expected_scored_ids:
            raise ConformationalPersistenceError(
                'partial Frustratometer landscape candidate set must exactly equal scored_candidate_ids'
            )
        if not expected_scored_ids.issubset(structure_map_ids) or not structure_map_ids.issubset(ensemble_candidate_ids):
            raise ConformationalPersistenceError(
                'partial Frustratometer structure maps must cover every scored ensemble candidate'
            )
        if not isinstance(bundle.get('cm_analysis_v1'), Mapping):
            raise ConformationalPersistenceError('canonical analysis authority is missing')
    else:
        if structure_map_ids != ensemble_candidate_ids or landscape_ids != ensemble_candidate_ids:
            raise ConformationalPersistenceError(
                'derived structure-map and landscape candidate sets must exactly equal the ensemble'
            )
        if not isinstance(bundle.get('cm_analysis_v1'), Mapping):
            raise ConformationalPersistenceError('canonical analysis authority is missing')
    state_analysis_value = bundle.get("cm_state_landscape_analyses")
    proposed_state_analysis: Mapping[str, Any] | None = None
    state_analysis_requested = "state_landscape_comparison" in record.request_json
    if not state_analysis_requested:
        if state_analysis_value is not None and (
            not isinstance(state_analysis_value, list) or state_analysis_value
        ):
            raise ConformationalPersistenceError(
                "state landscape analysis is not authorized without comparison authority"
            )
    elif state_analysis_value is None or (
        isinstance(state_analysis_value, list) and not state_analysis_value
    ):
        if not (
            request_requiredness == "optional"
            and frustra_summary is not None
            and frustra_summary["status"] == "skipped"
        ):
            raise ConformationalPersistenceError("requested state landscape analysis is missing")
    else:
        state_analyses = state_analysis_value if isinstance(state_analysis_value, list) else [state_analysis_value]
        if len(state_analyses) != 1:
            raise ConformationalPersistenceError("state landscape analysis must materialize exactly once")
        try:
            proposed_state_analysis = state_analyses[0]
            if not isinstance(proposed_state_analysis, Mapping):
                raise TypeError("state landscape analysis is not an object")
            validate_schema("cm_state_landscape_analysis_v1", proposed_state_analysis)
            validate_state_landscape_analysis_binding(
                record.request_json,
                ensemble,
                landscapes,
                structure_maps,
                proposed_state_analysis,
            )
        except (ContractValidationError, StateLandscapeAnalysisError, KeyError, TypeError) as exc:
            raise ConformationalPersistenceError("state landscape analysis binding validation failed") from exc
    # The inline index payload is useful for one-pass validation, but it is not
    # the immutable export. A requested state analysis must bind exactly to the
    # canonical bytes of its registered derived artifact before any record or
    # projection write is permitted.
    if proposed_state_analysis is not None:
        expected_bytes = canonical_json_bytes(proposed_state_analysis)
        expected_path = "derived/cm_state_landscape_analysis_v1.json"
        state_artifacts = [
            item for item, _path in verified_artifacts
            if item.get("semantic_role") == "state_landscape_analysis"
        ]
        if len(state_artifacts) != 1:
            raise ConformationalPersistenceError(
                "state landscape analysis requires exactly one registered immutable artifact"
            )
        state_artifact = state_artifacts[0]
        if (
            state_artifact.get("candidate_id") is not None
            or state_artifact.get("relative_path") != expected_path
            or state_artifact.get("sha256") != canonical_sha256(proposed_state_analysis)
            or state_artifact.get("bytes") != len(expected_bytes)
        ):
            raise ConformationalPersistenceError(
                "state landscape analysis artifact does not bind canonical analysis bytes"
            )

    validated_optional_records: list[tuple[str, str, Mapping[str, Any]]] = []
    for bundle_key, record_type in optional_records.items():
        value = (
            cm_structure_maps_for_persistence
            if bundle_key == "cm_structure_maps"
            else bundle.get(bundle_key)
        )
        if value is None:
            continue
        records = value if isinstance(value, list) else [value]
        for index, payload in enumerate(records):
            if not isinstance(payload, Mapping):
                raise ConformationalPersistenceError(f"{bundle_key} contains a non-object record")
            schema = optional_schema.get(record_type)
            if schema is not None:
                validate_schema(schema, payload)
            if record_type in {"structure_map", "landscape"} and payload.get("candidate_id") not in ensemble_candidate_ids:
                raise ConformationalPersistenceError(
                    f"{record_type} candidate is not authorized by the ensemble"
                )
            record_key = (
                'cm_frustratometer_summary_v1'
                if record_type == 'frustratometer_summary'
                else str(payload.get('candidate_id') or payload.get('analysis_id') or index)
            )
            validated_optional_records.append((
                record_type,
                record_key,
                payload,
            ))

    request_record_payload = (
        dict(record.request_json)
        if isinstance(record.request_json, Mapping) and record.request_json
        else None
    )
    record_writes = [
        *((
            ("request", "primary", request_record_payload),
        ) if request_record_payload is not None else ()),
        ("ensemble", "primary", ensemble),
        ("native_manifest", "primary", native),
        *validated_optional_records,
    ]
    for record_type, record_key, payload in record_writes:
        existing = (
            await session.execute(
                select(ConformationalMappingRecord).where(
                    ConformationalMappingRecord.request_id == record.request_id,
                    ConformationalMappingRecord.record_type == record_type,
                    ConformationalMappingRecord.record_key == record_key,
                )
            )
        ).scalar_one_or_none()
        if existing is not None and existing.content_sha256 != canonical_sha256(payload):
            raise ConformationalPersistenceError("record identity conflicts with previously ingested bytes")

    artifacts_to_create: list[tuple[str, Mapping[str, Any], Path]] = []
    for item, path in verified_artifacts:
        binding = canonical_sha256(
            {"request_id": record.request_id, "relative_path": item["relative_path"]}
        )[:16]
        artifact_id = f"cm_art_{item['sha256']}_{binding}"
        existing = await session.get(ConformationalMappingArtifact, artifact_id)
        if existing is not None:
            if existing.storage_path != str(path):
                raise ConformationalPersistenceError("content artifact identity conflicts with storage")
            continue
        artifacts_to_create.append((artifact_id, item, path))

    landscapes_to_insert = bundle.get("cm_frustration_landscapes") or []
    if landscapes_to_insert:
        stored_records = (
            await session.execute(
                select(ConformationalMappingRecord).where(
                    ConformationalMappingRecord.request_id == record.request_id,
                    ConformationalMappingRecord.record_type == "landscape",
                )
            )
        ).scalars().all()
        if stored_records:
            stored = {row.record_key: row.content_sha256 for row in stored_records}
            incoming = {
                str(value.get("candidate_id") or index): canonical_sha256(value)
                for index, value in enumerate(landscapes_to_insert)
            }
            if incoming != stored:
                raise ConformationalPersistenceError(
                    "landscape retry conflicts with persisted matrix"
                )

    state_analysis_projection = await _preflight_state_landscape_analysis_projection(
        session, record.request_id, proposed_state_analysis,
    )
    await _persist_preflighted_state_landscape_analysis_projection(
        session, record.request_id, state_analysis_projection,
    )
    if resume_key_to_persist is not None:
        record.resume_key = resume_key_to_persist
    if request_record_payload is not None:
        await _replace_record(session, record.request_id, "request", "primary", request_record_payload)
    await _replace_record(session, record.request_id, "ensemble", "primary", ensemble)
    await _replace_record(session, record.request_id, "native_manifest", "primary", native)
    for record_type, record_key, payload in validated_optional_records:
        await _replace_record(session, record.request_id, record_type, record_key, payload)

    for artifact_id, item, path in artifacts_to_create:
        session.add(
            ConformationalMappingArtifact(
                artifact_id=artifact_id, request_id=record.request_id,
                candidate_id=item.get("candidate_id"), role=item["semantic_role"],
                relative_path=item["relative_path"], storage_path=str(path),
                content_sha256=item["sha256"], size_bytes=item["bytes"],
                media_type=item.get("media_type") or mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                metadata_json={
                    "backend_coordinates": item.get("backend_coordinates"),
                    "provenance_sha256": item.get("provenance_sha256"),
                },
            )
        )

    for landscape in landscapes_to_insert:
        await persist_landscape_matrix(session, record.request_id, landscape)
    record.status = "completed"
    record.terminal_at = datetime.now(timezone.utc).replace(tzinfo=None)
    record.updated_at = record.terminal_at
    record.progress_json = {
        **dict(record.progress_json or {}), "phase": "completed",
        "completed_coordinates": ensemble["expected_cardinality"],
    }
    await session.flush()


async def resolve_state_landscape_analysis_projection(
    session: AsyncSession,
    request_id: str,
    *,
    analysis_id: str | None = None,
) -> ConformationalMappingStateLandscapeAnalysisHeader:
    """Resolve exactly one request-local state-analysis projection without reading canonical JSON."""

    statement = select(ConformationalMappingStateLandscapeAnalysisHeader).where(
        ConformationalMappingStateLandscapeAnalysisHeader.request_id == request_id
    )
    if analysis_id is not None:
        statement = statement.where(
            ConformationalMappingStateLandscapeAnalysisHeader.analysis_id == analysis_id
        )
    headers = list((await session.execute(
        statement.order_by(ConformationalMappingStateLandscapeAnalysisHeader.analysis_id)
    )).scalars().all())
    if not headers:
        raise StateLandscapeAnalysisProjectionAbsent("state landscape analysis is absent for request")
    if len(headers) != 1:
        raise StateLandscapeAnalysisProjectionAmbiguous(
            "state landscape analysis selection is ambiguous; analysis_id is required"
        )
    return headers[0]


async def state_landscape_analysis_pair_summaries(
    session: AsyncSession,
    header: ConformationalMappingStateLandscapeAnalysisHeader,
) -> list[ConformationalMappingStateLandscapeAnalysisPair]:
    """Return compact canonical-order pair identities from the normalized projection."""

    statement = select(ConformationalMappingStateLandscapeAnalysisPair).where(
        ConformationalMappingStateLandscapeAnalysisPair.request_id == header.request_id,
        ConformationalMappingStateLandscapeAnalysisPair.analysis_id == header.analysis_id,
    ).order_by(ConformationalMappingStateLandscapeAnalysisPair.pair_id)
    return list((await session.execute(statement)).scalars().all())


async def state_landscape_analysis_artifact(
    session: AsyncSession,
    header: ConformationalMappingStateLandscapeAnalysisHeader,
) -> ConformationalMappingArtifact | None:
    """Return the single request-local immutable state-analysis export."""

    artifacts = list((await session.execute(
        select(ConformationalMappingArtifact).where(
            ConformationalMappingArtifact.request_id == header.request_id,
            ConformationalMappingArtifact.role == "state_landscape_analysis",
            ConformationalMappingArtifact.content_sha256 == header.content_sha256,
        ).order_by(ConformationalMappingArtifact.artifact_id)
    )).scalars().all())
    return artifacts[0] if len(artifacts) == 1 else None


async def paged_state_landscape_analysis_rows(
    session: AsyncSession,
    request_id: str,
    *,
    analysis_id: str | None = None,
    pair_id: str | None = None,
    candidate_id: str | None = None,
    entity_instance_id: str | None = None,
    auth_asym_id: str | None = None,
    sequence_start: int | None = None,
    sequence_end: int | None = None,
    offset: int = 0,
    limit: int = 200,
) -> tuple[
    ConformationalMappingStateLandscapeAnalysisHeader,
    list[ConformationalMappingStateLandscapeAnalysisRow],
    bool,
]:
    """Page stored state-analysis rows with a same-query lookahead for terminal pagination."""

    if (
        offset < 0
        or offset > MAX_STATE_LANDSCAPE_ANALYSIS_PAGE_OFFSET
        or limit < 1
        or limit > 1000
    ):
        raise ConformationalPersistenceError("invalid state landscape analysis page")
    if sequence_start is not None and sequence_start < 1:
        raise ConformationalPersistenceError("invalid state landscape analysis sequence range")
    if sequence_end is not None and (
        sequence_end < 1 or (sequence_start is not None and sequence_end < sequence_start)
    ):
        raise ConformationalPersistenceError("invalid state landscape analysis sequence range")
    header = await resolve_state_landscape_analysis_projection(
        session, request_id, analysis_id=analysis_id,
    )
    statement = select(ConformationalMappingStateLandscapeAnalysisRow).where(
        ConformationalMappingStateLandscapeAnalysisRow.request_id == request_id,
        ConformationalMappingStateLandscapeAnalysisRow.analysis_id == header.analysis_id,
    )
    if pair_id is not None:
        statement = statement.where(ConformationalMappingStateLandscapeAnalysisRow.pair_id == pair_id)
    if candidate_id is not None:
        statement = statement.where(or_(
            ConformationalMappingStateLandscapeAnalysisRow.candidate_a_id == candidate_id,
            ConformationalMappingStateLandscapeAnalysisRow.candidate_b_id == candidate_id,
        ))
    if entity_instance_id is not None:
        statement = statement.where(
            ConformationalMappingStateLandscapeAnalysisRow.entity_instance_id == entity_instance_id
        )
    if auth_asym_id is not None:
        statement = statement.where(ConformationalMappingStateLandscapeAnalysisRow.auth_asym_id == auth_asym_id)
    if sequence_start is not None:
        statement = statement.where(ConformationalMappingStateLandscapeAnalysisRow.sequence_index >= sequence_start)
    if sequence_end is not None:
        statement = statement.where(ConformationalMappingStateLandscapeAnalysisRow.sequence_index <= sequence_end)
    statement = statement.order_by(
        ConformationalMappingStateLandscapeAnalysisRow.pair_id,
        ConformationalMappingStateLandscapeAnalysisRow.target_id,
        ConformationalMappingStateLandscapeAnalysisRow.entity_instance_id,
        ConformationalMappingStateLandscapeAnalysisRow.auth_asym_id,
        ConformationalMappingStateLandscapeAnalysisRow.auth_seq_id,
        ConformationalMappingStateLandscapeAnalysisRow.insertion_code,
        ConformationalMappingStateLandscapeAnalysisRow.sequence_index,
        ConformationalMappingStateLandscapeAnalysisRow.validated_wt,
        ConformationalMappingStateLandscapeAnalysisRow.id,
    ).offset(offset).limit(limit + 1)
    rows = list((await session.execute(statement)).scalars().all())
    has_more = len(rows) > limit
    return header, rows[:limit], has_more


async def paged_landscape(
    session: AsyncSession,
    request_id: str,
    *,
    candidate_id: str | None = None,
    entity_instance_id: str | None = None,
    sequence_start: int | None = None,
    sequence_end: int | None = None,
    offset: int = 0,
    limit: int = 200,
) -> list[Any]:
    if offset < 0 or limit < 1 or limit > 1000:
        raise ConformationalPersistenceError("invalid landscape page")
    if sequence_start is not None and sequence_start < 1:
        raise ConformationalPersistenceError("invalid landscape sequence range")
    if sequence_end is not None and (
        sequence_end < 1 or (sequence_start is not None and sequence_end < sequence_start)
    ):
        raise ConformationalPersistenceError("invalid landscape sequence range")

    receipt_statement = select(ScientificArtifactReceipt).where(
        ScientificArtifactReceipt.owner_kind == "conformational_mapping_landscape",
        ScientificArtifactReceipt.role == "rows",
        ScientificArtifactReceipt.schema_id == "bms.cm-landscape.v1",
        ScientificArtifactReceipt.availability == "available",
    )
    if candidate_id:
        receipt_statement = receipt_statement.where(
            ScientificArtifactReceipt.owner_id == f"{request_id}:{candidate_id}"
        )
    else:
        receipt_statement = receipt_statement.where(
            ScientificArtifactReceipt.owner_id.like(f"{request_id}:%")
        )
    receipts = list((await session.scalars(
        receipt_statement.order_by(ScientificArtifactReceipt.owner_id)
    )).all())
    if receipts:
        exact_filters = (
            {"entity_instance_id": entity_instance_id}
            if entity_instance_id is not None else {}
        )
        range_filters = (
            {"sequence_index": (sequence_start, sequence_end)}
            if sequence_start is not None or sequence_end is not None else {}
        )
        columns = (
            "id", "candidate_id", "entity_instance_id", "auth_asym_id",
            "auth_seq_id", "insertion_code", "sequence_index", "wt",
            "mutation_aa", "score", "score_class", "scoreable", "status",
            "reason", "provenance_json",
        )
        remaining_offset = offset
        remaining_limit = limit
        result: list[Any] = []
        try:
            for receipt in receipts:
                reference = _artifact_reference_from_receipt(receipt)
                candidate_total = count_rows(
                    reference,
                    filters=exact_filters,
                    range_filters=range_filters,
                )
                if remaining_offset >= candidate_total:
                    remaining_offset -= candidate_total
                    continue
                page_rows = query_rows(
                    reference,
                    columns=columns,
                    limit=remaining_limit,
                    offset=remaining_offset,
                    max_limit=1000,
                    filters=exact_filters,
                    range_filters=range_filters,
                    order_by=(
                        "candidate_id", "entity_instance_id", "sequence_index",
                        "mutation_aa", "id",
                    ),
                )
                result.extend(
                    SimpleNamespace(
                        **{
                            **row,
                            "provenance_json": json.loads(row["provenance_json"]),
                        }
                    )
                    for row in page_rows
                )
                remaining_limit -= len(page_rows)
                remaining_offset = 0
                if remaining_limit == 0:
                    break
        except ScientificArtifactError as exc:
            raise ConformationalPersistenceError(
                f"persisted CM landscape artifact is unavailable: {exc}"
            ) from exc
        return result

    request_record = await session.get(ConformationalMappingRequest, request_id)
    if request_record is not None:
        native_landscapes = await load_cm_landscapes_from_job_artifacts(
            session,
            request_record,
            candidate_id=candidate_id,
            include_persisted_records=False,
        )
        if native_landscapes:
            all_rows: list[dict[str, Any]] = []
            for cid in sorted(native_landscapes):
                for row in _cm_landscape_artifact_rows(request_id, native_landscapes[cid]):
                    if entity_instance_id is not None and row["entity_instance_id"] != entity_instance_id:
                        continue
                    if sequence_start is not None and int(row["sequence_index"]) < sequence_start:
                        continue
                    if sequence_end is not None and int(row["sequence_index"]) > sequence_end:
                        continue
                    all_rows.append(row)
            all_rows.sort(
                key=lambda item: (
                    item["candidate_id"],
                    item["entity_instance_id"],
                    int(item["sequence_index"]),
                    item["mutation_aa"],
                    item["id"],
                )
            )
            page_rows = all_rows[offset : offset + limit]
            return [
                SimpleNamespace(
                    **{
                        **row,
                        "provenance_json": json.loads(row["provenance_json"]),
                    }
                )
                for row in page_rows
            ]

    has_landscape_record = await session.scalar(
        select(ConformationalMappingRecord.id).where(
            ConformationalMappingRecord.request_id == request_id,
            ConformationalMappingRecord.record_type == "landscape",
        ).limit(1)
    )
    if has_landscape_record is not None:
        raise ConformationalPersistenceError(
            "persisted CM landscape artifact receipt is missing"
        )
    return []


async def rollback_request_records(session: AsyncSession, request_id: str) -> None:
    """Test/failure seam for request-local rows only; never a broad rollback."""

    await session.execute(
        delete(ConformationalMappingStateLandscapeAnalysisRow).where(
            ConformationalMappingStateLandscapeAnalysisRow.request_id == request_id
        )
    )
    await session.execute(
        delete(ConformationalMappingStateLandscapeAnalysisPair).where(
            ConformationalMappingStateLandscapeAnalysisPair.request_id == request_id
        )
    )
    await session.execute(
        delete(ConformationalMappingStateLandscapeAnalysisHeader).where(
            ConformationalMappingStateLandscapeAnalysisHeader.request_id == request_id
        )
    )
    await session.execute(delete(ConformationalMappingLandscapeRow).where(ConformationalMappingLandscapeRow.request_id == request_id))
    await session.execute(delete(ConformationalMappingArtifact).where(ConformationalMappingArtifact.request_id == request_id))
    await session.execute(delete(ConformationalMappingRecord).where(ConformationalMappingRecord.request_id == request_id))


async def load_cm_landscapes_from_job_artifacts(
    session: AsyncSession,
    request_record: ConformationalMappingRequest,
    *,
    candidate_id: str | None = None,
    include_persisted_records: bool = True,
) -> dict[str, dict[str, Any]]:
    """Load canonical CM frustration landscapes via persisted neutral records or services.frustratometer.reader."""

    if (request_record.request_json or {}).get('frustratometer_requiredness') == 'disabled':
        return {}
    landscapes: dict[str, dict[str, Any]] = {}
    if include_persisted_records:
        stmt = select(ConformationalMappingRecord).where(
            ConformationalMappingRecord.request_id == request_record.request_id,
            ConformationalMappingRecord.record_type == "landscape",
        )
        if candidate_id:
            stmt = stmt.where(ConformationalMappingRecord.record_key == candidate_id)
        for row in (await session.execute(stmt)).scalars().all():
            payload = resolve_json_value(row.payload_json)
            if isinstance(payload, dict) and payload.get("candidate_id"):
                landscapes[str(payload["candidate_id"])] = payload
        if landscapes:
            return landscapes

    if not request_record.job_id:
        return {}
    parent_job = await session.get(Job, str(request_record.job_id))
    child_jobs = list((
        await session.execute(
            select(Job).where(
                Job.parent_job_id == str(request_record.job_id),
                Job.model_id == "pytorch_frustratometer",
            )
        )
    ).scalars().all())
    output_roots = load_frustratometer_candidate_output_roots(
        parent_job.output_dir if parent_job is not None else None,
        child_jobs,
    )
    if not output_roots:
        return {}
    map_stmt = select(ConformationalMappingRecord).where(
        ConformationalMappingRecord.request_id == request_record.request_id,
        ConformationalMappingRecord.record_type == "structure_map",
    )
    if candidate_id:
        map_stmt = map_stmt.where(ConformationalMappingRecord.record_key == candidate_id)
    structure_maps: dict[str, dict[str, Any]] = {}
    for row in (await session.execute(map_stmt)).scalars().all():
        payload = resolve_json_value(row.payload_json)
        if isinstance(payload, dict) and payload.get("candidate_id"):
            structure_maps[str(payload["candidate_id"])] = payload
    req_settings = (request_record.request_json or {}).get("frustratometer_settings")
    for cid, smap in sorted(structure_maps.items()):
        root = output_roots.get(cid)
        if root is None:
            continue
        landscapes[cid] = build_cm_landscape_from_frustratometer_output(
            root,
            smap,
            target_id=str(smap["target_id"]),
            candidate_id=cid,
            settings=req_settings if isinstance(req_settings, Mapping) else None,
        )
    return landscapes
