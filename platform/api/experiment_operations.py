"""Controlled operations for workspace export, backup, reconciliation, and analytics."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from experiment_migrations import LATEST_MIGRATION_VERSION, attest_schema, health, run_all
from db_dialect import is_sqlite_dialect, json_text
from experiment_models import (
    ExperimentAggregateHead,
    ExperimentArtifact,
    ExperimentArtifactBlob,
    ExperimentAuditEvent,
    ExperimentDatasetRevisionMember,
    ExperimentDispatchOutbox,
    ExperimentDomainAdapterReceipt,
    ExperimentExternalEntityReceipt,
    ExperimentIdempotencyClaim,
    ExperimentLineageEdge,
    ExperimentLaunchContext,
    ExperimentOperationalReceipt,
    ExperimentResource,
    ExperimentResearchRecord,
    ExperimentRevision,
    ExperimentRevisionEdge,
    ExperimentRunAttempt,
    ExperimentRunEvent,
    ExperimentRunGroup,
    ExperimentRunGroupPreparation,
    ExperimentValidation,
    ExperimentWorkflowDraft,
    ExperimentWorkflowPlanAuthority,
    ExperimentWorkflowPreparation,
    ExperimentWorkflowRevisionEdge,
    ExperimentWorkflowRevisionNode,
    ExperimentWorkflowRun,
)
from experiment_services import ExperimentServiceError, IdempotencyConflict, new_id, now, sha256_text
from paths import get_experiment_db_path
from build_identity import deployed_source_identity


class ExperimentOperationError(ExperimentServiceError):
    """A controlled workspace operation failed closed."""


class ExportNotFound(ExperimentOperationError):
    pass


_WORKSPACE_TABLES: tuple[tuple[str, type[Any], str], ...] = (
    ("resources", ExperimentResource, "resource"),
    ("aggregate_heads", ExperimentAggregateHead, "workspace"),
    ("revisions", ExperimentRevision, "resource"),
    ("revision_edges", ExperimentRevisionEdge, "revision"),
    ("workflow_drafts", ExperimentWorkflowDraft, "resource"),
    ("workflow_plan_authority", ExperimentWorkflowPlanAuthority, "workspace"),
    ("dataset_revision_members", ExperimentDatasetRevisionMember, "revision"),
    ("workflow_preparations", ExperimentWorkflowPreparation, "workspace"),
    ("run_groups", ExperimentRunGroup, "workspace"),
    ("run_group_preparations", ExperimentRunGroupPreparation, "run_group"),
    ("workflow_runs", ExperimentWorkflowRun, "workspace"),
    ("run_attempts", ExperimentRunAttempt, "workspace"),
    ("dispatch_outbox", ExperimentDispatchOutbox, "workspace"),
    ("run_events", ExperimentRunEvent, "workspace"),
    ("idempotency_claims", ExperimentIdempotencyClaim, "result_resource"),
    ("external_entity_receipts", ExperimentExternalEntityReceipt, "workspace"),
    ("lineage_edges", ExperimentLineageEdge, "workspace"),
    ("workflow_revision_nodes", ExperimentWorkflowRevisionNode, "revision"),
    ("workflow_revision_edges", ExperimentWorkflowRevisionEdge, "revision"),
    ("artifacts", ExperimentArtifact, "resource"),
    ("validations", ExperimentValidation, "resource"),
    ("audit_events", ExperimentAuditEvent, "workspace"),
    ("research_records", ExperimentResearchRecord, "workspace"),
    ("domain_adapter_receipts", ExperimentDomainAdapterReceipt, "workspace"),
    ("operational_receipts", ExperimentOperationalReceipt, "workspace"),
    ("launch_contexts", ExperimentLaunchContext, "project"),
)


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _consistent_database_digest(source: Path) -> tuple[str, int]:
    descriptor, temporary_name = tempfile.mkstemp(prefix="bms-experiment-snapshot-", suffix=".db")
    os.close(descriptor)
    temporary = Path(temporary_name)
    source_connection = sqlite3.connect(str(source), timeout=30)
    target_connection = sqlite3.connect(str(temporary), timeout=30)
    try:
        source_connection.backup(target_connection)
        target_connection.commit()
    finally:
        target_connection.close()
        source_connection.close()
    try:
        return _sha256_file(temporary)
    finally:
        temporary.unlink(missing_ok=True)


def _controlled_root(env_name: str, default_name: str) -> Path:
    configured = os.getenv(env_name)
    if configured:
        root = Path(configured).expanduser().resolve()
    else:
        root = get_experiment_db_path().parent / default_name
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_child(root: Path, name: str) -> Path:
    candidate = (root / name).resolve()
    if candidate != root and root not in candidate.parents:
        raise ExperimentOperationError("operation path escapes the server-owned root")
    return candidate


def _export_paths(export_id: str) -> tuple[Path, Path]:
    root = _controlled_root("BMS_EXPERIMENT_EXPORT_ROOT", "experiment-exports")
    if not export_id or Path(export_id).name != export_id or export_id != Path(export_id).stem:
        raise ExportNotFound("invalid export identity")
    directory = _safe_child(root, export_id)
    return directory, directory / "manifest.json"


def _object_row(obj: Any) -> dict[str, Any]:
    return {column.name: getattr(obj, column.name) for column in obj.__table__.columns}


async def _workspace_resource_ids(session: AsyncSession, workspace_id: str) -> set[str]:
    resources = (
        await session.execute(
            select(ExperimentResource).where(
                (ExperimentResource.id == workspace_id) | (ExperimentResource.workspace_id == workspace_id)
            )
        )
    ).scalars().all()
    ids = {resource.id for resource in resources}
    workspace = next((resource for resource in resources if resource.id == workspace_id), None)
    if workspace is None or workspace.kind != "workspace":
        raise ExportNotFound(f"workspace not found: {workspace_id}")
    return ids


async def _rows_for_scope(session: AsyncSession, model: type[Any], scope: str, resource_ids: set[str]) -> list[dict[str, Any]]:
    if scope == "none":
        return []
    if scope == "all":
        result = await session.execute(select(model))
    elif scope == "result_resource":
        result = await session.execute(select(model).where(model.result_resource_id.in_(resource_ids)))
    elif scope == "workspace":
        result = await session.execute(select(model).where(model.workspace_id.in_(resource_ids)))
    elif scope == "project":
        result = await session.execute(select(model).where(model.project_id.in_(resource_ids)))
    elif scope == "domain_experiment":
        result = await session.execute(select(model).where(model.domain_experiment_id.in_(resource_ids)))
    elif scope == "resource":
        key = "resource_id" if hasattr(model, "resource_id") else "id"
        result = await session.execute(select(model).where(getattr(model, key).in_(resource_ids)))
    elif scope == "revision":
        result = await session.execute(select(model).where(model.revision_id.in_(resource_ids)))
    elif scope == "run_group":
        result = await session.execute(select(model).where(model.run_group_id.in_(resource_ids)))
    else:
        raise ExperimentOperationError(f"unknown export scope: {scope}")
    return [_object_row(row) for row in result.scalars().all()]


async def build_workspace_export(session: AsyncSession, workspace_id: str) -> dict[str, Any]:
    """Write a deterministic metadata/artifact bundle for one workspace."""
    source_revision, source_tree = deployed_source_identity()
    sqlite_backend = is_sqlite_dialect(session)
    start_data_version: int | None = None
    if sqlite_backend:
        start_data_version = await session.scalar(text("PRAGMA data_version"))
        if not isinstance(start_data_version, int):
            raise ExperimentOperationError("workspace export data-version authority is unavailable")
    resource_ids = await _workspace_resource_ids(session, workspace_id)
    tables: dict[str, list[dict[str, Any]]] = {}
    for table_name, model, scope in _WORKSPACE_TABLES:
        rows = await _rows_for_scope(session, model, scope, resource_ids)
        tables[table_name] = sorted(rows, key=_canonical)
    artifact_rows = tables["artifacts"]
    blob_ids = {row["blob_sha256"] for row in artifact_rows}
    if blob_ids:
        blobs = (
            await session.execute(
                select(ExperimentArtifactBlob).where(ExperimentArtifactBlob.sha256.in_(blob_ids))
            )
        ).scalars().all()
        tables["artifact_blobs"] = sorted((_object_row(row) for row in blobs), key=_canonical)
    else:
        tables["artifact_blobs"] = []
    export_id = f"workspace-{workspace_id}-{uuid.uuid4().hex[:12]}"
    directory, manifest_path = _export_paths(export_id)
    artifact_root = _controlled_root("BMS_EXPERIMENT_ARTIFACT_ROOT", "experiment-artifacts")
    artifact_entries: list[dict[str, Any]] = []
    for blob in tables["artifact_blobs"]:
        if blob["state"] != "present":
            artifact_entries.append({"sha256": blob["sha256"], "state": blob["state"], "available": False})
            continue
        source = _safe_child(artifact_root, str(blob["storage_key"]))
        if not source.is_file():
            artifact_entries.append({"sha256": blob["sha256"], "state": "unavailable", "available": False})
            continue
        digest, size = _sha256_file(source)
        if digest != blob["sha256"] or size != blob["size_bytes"]:
            raise ExperimentOperationError(f"artifact bytes do not match catalog: {blob['sha256']}")
        target = directory / "artifacts" / blob["sha256"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        artifact_entries.append({"sha256": blob["sha256"], "size_bytes": size, "relative_path": f"artifacts/{blob['sha256']}", "available": True})
    if sqlite_backend:
        database_sha256, database_size_bytes = _consistent_database_digest(get_experiment_db_path())
        end_data_version = await session.scalar(text("PRAGMA data_version"))
        if end_data_version != start_data_version:
            if directory.exists():
                shutil.rmtree(directory)
            raise ExperimentOperationError(
                "experiment source changed while the workspace export was captured"
            )
    else:
        serialized_tables = _canonical(tables).encode("utf-8")
        database_sha256 = hashlib.sha256(serialized_tables).hexdigest()
        database_size_bytes = len(serialized_tables)
    object_counts = {table_name: len(rows) for table_name, rows in sorted(tables.items())}
    manifest = {
        "schema": "bms.experiment.workspace-export.v1",
        "schema_version": LATEST_MIGRATION_VERSION,
        "source_revision": source_revision,
        "source_tree": source_tree,
        "database_sha256": database_sha256,
        "database_size_bytes": database_size_bytes,
        "object_counts": object_counts,
        "export_id": export_id,
        "workspace_id": workspace_id,
        "created_at": now(),
        "tables": tables,
        "artifacts": artifact_entries,
        "artifact_bytes_are_optional": True,
    }
    encoded = (_canonical(manifest) + "\n").encode("utf-8")
    directory.mkdir(parents=True, exist_ok=True)
    manifest_path.write_bytes(encoded)
    (directory / "manifest.sha256").write_text(_sha256_bytes(encoded) + "\n", encoding="ascii")
    return {
        "export_id": export_id,
        "workspace_id": workspace_id,
        "manifest_sha256": _sha256_bytes(encoded),
        "artifact_count": len(artifact_entries),
        "artifact_bytes_available": sum(1 for item in artifact_entries if item.get("available")),
        "relative_manifest": str(manifest_path.relative_to(directory.parent)),
    }


async def register_external_entity_receipt(
    session: AsyncSession,
    *,
    workspace_id: str,
    store_id: str,
    entity_kind: str,
    entity_id: str,
    generation_or_revision: str,
    content_digest: str,
    availability: str = "available",
    acknowledgement: dict[str, Any] | None = None,
    verification_authority: str | None = None,
) -> ExperimentExternalEntityReceipt:
    """Register an immutable bridge; only server-verifier receipts are evidence eligible."""
    if (
        len(content_digest) != 64
        or content_digest != content_digest.lower()
        or any(char not in "0123456789abcdef" for char in content_digest)
    ):
        raise ExperimentOperationError("external receipt content_digest must be a lowercase SHA-256")
    if availability not in {"unknown", "available", "unavailable"}:
        raise ExperimentOperationError("external receipt availability is invalid")
    if not store_id or not entity_kind or not entity_id or not generation_or_revision:
        raise ExperimentOperationError("external receipt identity is incomplete")
    claimed_acknowledgement = acknowledgement or {}
    claimed_contract_digest = claimed_acknowledgement.get("contract_digest")
    if claimed_contract_digest is not None and (
        not isinstance(claimed_contract_digest, str)
        or len(claimed_contract_digest) != 64
        or claimed_contract_digest != claimed_contract_digest.lower()
        or any(char not in "0123456789abcdef" for char in claimed_contract_digest)
    ):
        raise ExperimentOperationError("external receipt contract_digest must be a lowercase SHA-256")
    if verification_authority is not None:
        if claimed_contract_digest is None:
            raise ExperimentOperationError(
                "server-verified receipt acknowledgement requires contract_digest"
            )
        if claimed_acknowledgement.get("availability") != availability:
            raise ExperimentOperationError(
                "server-verified receipt acknowledgement availability disagrees with persisted availability"
            )
        if (
            claimed_acknowledgement.get("schema") != "bms.global.external-entity-receipt.v1"
            or claimed_acknowledgement.get("verifier_id") != verification_authority
            or claimed_acknowledgement.get("store_id") != store_id
            or claimed_acknowledgement.get("entity_kind") != entity_kind
            or claimed_acknowledgement.get("entity_id") != entity_id
            or str(claimed_acknowledgement.get("entity_revision_id")) != generation_or_revision
            or claimed_acknowledgement.get("content_digest") != content_digest
            or not claimed_acknowledgement.get("source_build_revision")
            or not claimed_acknowledgement.get("verified_at")
            or not claimed_acknowledgement.get("reopen_uri")
        ):
            raise ExperimentOperationError("server-verified receipt acknowledgement is invalid")
        effective_store_id = store_id
        effective_availability = availability
        effective_verification_authority = verification_authority
        effective_acknowledgement = claimed_acknowledgement
    else:
        effective_store_id = f"unverified:{store_id}"
        effective_availability = "unavailable"
        effective_verification_authority = "caller_unverified"
        effective_acknowledgement = {
            "schema": "bms.global.unverified-external-reference.v1",
            "claimed_store_id": store_id,
            "claimed_entity_kind": entity_kind,
            "claimed_entity_id": entity_id,
            "claimed_generation_or_revision": generation_or_revision,
            "claimed_content_digest": content_digest,
            "claimed_contract_digest": claimed_contract_digest,
            "caller_acknowledgement": claimed_acknowledgement,
            "reason": "caller assertions are not evidence-eligible",
        }
    effective_contract_digest = str(
        effective_acknowledgement.get("contract_digest")
        or effective_acknowledgement.get("claimed_contract_digest")
        or ""
    )
    workspace = await session.get(ExperimentResource, workspace_id)
    if workspace is None or workspace.kind != "workspace":
        raise ExperimentOperationError(f"workspace not found: {workspace_id}")
    existing = (
        await session.execute(
            select(ExperimentExternalEntityReceipt).where(
                ExperimentExternalEntityReceipt.workspace_id == workspace_id,
                ExperimentExternalEntityReceipt.store_id == effective_store_id,
                ExperimentExternalEntityReceipt.entity_kind == entity_kind,
                ExperimentExternalEntityReceipt.entity_id == entity_id,
                ExperimentExternalEntityReceipt.generation_or_revision == generation_or_revision,
                ExperimentExternalEntityReceipt.content_digest == content_digest,
                ExperimentExternalEntityReceipt.availability == effective_availability,
                func.coalesce(
                    json_text(
                        ExperimentExternalEntityReceipt.acknowledgement_json,
                        "contract_digest",
                    ),
                    json_text(
                        ExperimentExternalEntityReceipt.acknowledgement_json,
                        "claimed_contract_digest",
                    ),
                    "",
                )
                == effective_contract_digest,
            ).order_by(
                ExperimentExternalEntityReceipt.created_at.desc(),
                ExperimentExternalEntityReceipt.id.desc(),
            ).limit(1)
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.verification_authority != effective_verification_authority:
            raise IdempotencyConflict("external entity identity already exists under another verification authority")
        if existing.content_digest != content_digest or existing.generation_or_revision != generation_or_revision:
            raise IdempotencyConflict("external entity identity already exists with different content")
        # The receipt identity is immutable. Volatile acknowledgement fields such as
        # verified_at and source_build_revision must not create a duplicate row.
        return existing
    resource_id = new_id("external-receipt")
    session.add(ExperimentResource(id=resource_id, kind="external_entity_receipt", workspace_id=workspace_id, lifecycle_owner_id=workspace_id, created_at=now()))
    await session.flush()
    receipt = ExperimentExternalEntityReceipt(
        id=resource_id,
        workspace_id=workspace_id,
        resource_id=resource_id,
        store_id=effective_store_id,
        entity_kind=entity_kind,
        entity_id=entity_id,
        generation_or_revision=generation_or_revision,
        content_digest=content_digest,
        availability=effective_availability,
        verification_authority=effective_verification_authority,
        acknowledgement_json=_canonical(effective_acknowledgement),
        created_at=now(),
    )
    session.add(receipt)
    session.add(ExperimentLineageEdge(id=new_id("owns"), workspace_id=workspace_id, source_resource_id=workspace_id, target_resource_id=resource_id, edge_mode="owns", edge_key="lifecycle-owner:external_entity_receipt", metadata_json="{}", created_at=now()))
    session.add(ExperimentAuditEvent(id=new_id("audit"), workspace_id=workspace_id, resource_id=resource_id, event_type="external_entity_receipt_registered", generation=0, payload_json=_canonical({"store_id": effective_store_id, "entity_kind": entity_kind, "entity_id": entity_id, "content_digest": content_digest, "server_verified": verification_authority is not None, "verification_authority": effective_verification_authority}), created_at=now()))
    await session.flush()
    return receipt


__all__ = [
    "ExportNotFound",
    "ExperimentOperationError",
    "build_workspace_export",
    "register_external_entity_receipt",
]
