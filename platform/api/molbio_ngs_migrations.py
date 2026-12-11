"""Versioned migrations for the dedicated MolBio/NGS domain-state store."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import uuid
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from migrations.sqlite_sha256 import register_sqlite_sha256
from paths import get_molbio_ngs_reference_root


MIGRATION_VERSION = 1
MIGRATION_NAME = "molbio_ngs_domain_state_v1"
MIGRATION_V2_VERSION = 2
MIGRATION_V2_NAME = "molbio_ngs_samples_references_v2"
MIGRATION_V3_VERSION = 3
MIGRATION_V3_NAME = "molbio_ngs_immutable_evidence_assessments_v3"
MIGRATION_V4_VERSION = 4
MIGRATION_V4_NAME = "molbio_ngs_versioned_bindings_ordered_outbox_v4"
MIGRATION_V5_VERSION = 5
MIGRATION_V5_NAME = "molbio_ngs_remove_hash_udfs_v5"
MIGRATION_V6_VERSION = 6
MIGRATION_V6_NAME = "molbio_ngs_retire_connector_v6"
LATEST_MIGRATION_VERSION = MIGRATION_V6_VERSION

LEDGER_SQL = """
CREATE TABLE IF NOT EXISTS molbio_ngs_schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    checksum TEXT NOT NULL,
    description TEXT NOT NULL,
    applied_at TEXT NOT NULL
)
"""

MIGRATION_SQL = r'''
CREATE TABLE IF NOT EXISTS molbio_ngs_domain_states (
    global_domain_experiment_id TEXT PRIMARY KEY,
    current_state_revision_id TEXT REFERENCES molbio_ngs_domain_state_revisions(id) ON DELETE RESTRICT,
    head_generation INTEGER NOT NULL DEFAULT 0 CHECK (head_generation >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS molbio_ngs_global_bindings (
    global_domain_experiment_id TEXT PRIMARY KEY
        REFERENCES molbio_ngs_domain_states(global_domain_experiment_id) ON DELETE RESTRICT,
    global_domain_experiment_revision_id TEXT NOT NULL,
    global_domain_experiment_revision_digest TEXT NOT NULL CHECK(length(global_domain_experiment_revision_digest) = 64),
    project_id TEXT NOT NULL,
    project_generation TEXT NOT NULL,
    project_digest TEXT NOT NULL CHECK(length(project_digest) = 64),
    project_receipt_id TEXT NOT NULL,
    project_reopen_destination TEXT NOT NULL,
    project_acknowledgement TEXT NOT NULL DEFAULT '{}',
    global_experiment_id TEXT NOT NULL,
    global_experiment_generation TEXT NOT NULL,
    global_experiment_digest TEXT NOT NULL CHECK(length(global_experiment_digest) = 64),
    global_experiment_receipt_id TEXT NOT NULL,
    global_experiment_reopen_destination TEXT NOT NULL,
    global_experiment_acknowledgement TEXT NOT NULL DEFAULT '{}',
    binding_state TEXT NOT NULL CHECK(binding_state IN (
        'unbound', 'acknowledged', 'stale', 'digest_mismatch', 'missing', 'unavailable',
        'degraded'
    )),
    last_verified_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS molbio_ngs_domain_state_revisions (
    id TEXT PRIMARY KEY,
    global_domain_experiment_id TEXT NOT NULL
        REFERENCES molbio_ngs_domain_states(global_domain_experiment_id) ON DELETE RESTRICT,
    global_domain_experiment_revision_id TEXT NOT NULL,
    revision_number INTEGER NOT NULL CHECK(revision_number > 0),
    parent_revision_id TEXT REFERENCES molbio_ngs_domain_state_revisions(id) ON DELETE RESTRICT,
    schema_name TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    canonical_payload TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256) = 64),
    membership_graph_sha256 TEXT NOT NULL CHECK(length(membership_graph_sha256) = 64),
    created_at TEXT NOT NULL,
    created_by TEXT,
    UNIQUE(global_domain_experiment_id, revision_number),
    UNIQUE(global_domain_experiment_id, payload_sha256, membership_graph_sha256)
);

CREATE INDEX IF NOT EXISTS ix_molbio_ngs_state_revisions_domain_created
    ON molbio_ngs_domain_state_revisions(global_domain_experiment_id, created_at);

CREATE TABLE IF NOT EXISTS molbio_ngs_member_receipts (
    receipt_id TEXT PRIMARY KEY,
    source_store_id TEXT NOT NULL CHECK(source_store_id IN (
        'molbio', 'core-ngs', 'molbio-ngs-domain'
    )),
    entity_kind TEXT NOT NULL CHECK(entity_kind IN (
        'molecular_revision', 'primer_revision', 'pcr_experiment_revision',
        'molecular_operation', 'ont_instrument_run', 'ngs_job',
        'ngs_result_manifest', 'ngs_comparison_panel',
        'ngs_reference_revision', 'ngs_evidence_assessment'
    )),
    entity_id TEXT NOT NULL,
    source_generation_or_revision TEXT NOT NULL,
    content_digest TEXT NOT NULL CHECK(length(content_digest) = 64),
    schema_name TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    availability TEXT NOT NULL CHECK(availability IN ('available', 'unavailable', 'unknown')),
    reopen_destination TEXT NOT NULL,
    canonical_receipt TEXT NOT NULL,
    receipt_sha256 TEXT NOT NULL CHECK(length(receipt_sha256) = 64),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_molbio_ngs_member_receipts_source_identity
    ON molbio_ngs_member_receipts(
        source_store_id, entity_kind, entity_id, source_generation_or_revision
    );

CREATE TABLE IF NOT EXISTS molbio_ngs_domain_state_members (
    state_revision_id TEXT NOT NULL
        REFERENCES molbio_ngs_domain_state_revisions(id) ON DELETE RESTRICT,
    receipt_id TEXT NOT NULL
        REFERENCES molbio_ngs_member_receipts(receipt_id) ON DELETE RESTRICT,
    role TEXT NOT NULL,
    ordinal INTEGER NOT NULL CHECK(ordinal >= 0),
    sample_revision_id TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY(state_revision_id, receipt_id, role),
    UNIQUE(state_revision_id, ordinal)
);

CREATE INDEX IF NOT EXISTS ix_molbio_ngs_state_members_identity
    ON molbio_ngs_domain_state_members(receipt_id);

CREATE TABLE IF NOT EXISTS molbio_ngs_idempotency_claims (
    scope TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending', 'completed')),
    request_sha256 TEXT NOT NULL CHECK(length(request_sha256) = 64),
    result_resource_id TEXT NOT NULL,
    response_json TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    CHECK(
        (status = 'pending' AND response_json IS NULL AND completed_at IS NULL)
        OR (status = 'completed' AND response_json IS NOT NULL AND completed_at IS NOT NULL)
    ),
    PRIMARY KEY(scope, idempotency_key)
);

CREATE TABLE IF NOT EXISTS molbio_ngs_audit_events (
    id TEXT PRIMARY KEY,
    global_domain_experiment_id TEXT NOT NULL
        REFERENCES molbio_ngs_domain_states(global_domain_experiment_id) ON DELETE RESTRICT,
    resource_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    generation INTEGER NOT NULL CHECK(generation >= 0),
    payload_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256) = 64),
    created_at TEXT NOT NULL,
    created_by TEXT
);

CREATE INDEX IF NOT EXISTS ix_molbio_ngs_audit_domain_created
    ON molbio_ngs_audit_events(global_domain_experiment_id, created_at);

CREATE TABLE IF NOT EXISTS molbio_ngs_outbox_events (
    id TEXT PRIMARY KEY,
    global_domain_experiment_id TEXT NOT NULL
        REFERENCES molbio_ngs_domain_states(global_domain_experiment_id) ON DELETE RESTRICT,
    state_revision_id TEXT REFERENCES molbio_ngs_domain_state_revisions(id) ON DELETE RESTRICT,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256) = 64),
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN (
        'pending', 'leased', 'acknowledged', 'retryable_error', 'conflict'
    )),
    lease_owner TEXT,
    lease_token TEXT,
    lease_expires_at TEXT,
    next_retry_at TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0 CHECK(retry_count >= 0),
    last_error TEXT,
    acknowledgement_json TEXT,
    acknowledgement_sha256 TEXT CHECK(
        acknowledgement_sha256 IS NULL OR length(acknowledgement_sha256) = 64
    ),
    conflict_json TEXT,
    conflict_sha256 TEXT CHECK(conflict_sha256 IS NULL OR length(conflict_sha256) = 64),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_molbio_ngs_outbox_status_created
    ON molbio_ngs_outbox_events(status, created_at);

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_state_revision_digest_insert
BEFORE INSERT ON molbio_ngs_domain_state_revisions
WHEN NEW.payload_sha256 != sha256(NEW.canonical_payload)
BEGIN
    SELECT RAISE(ABORT, 'state revision payload digest mismatch');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_state_revision_immutable_update
BEFORE UPDATE ON molbio_ngs_domain_state_revisions
BEGIN
    SELECT RAISE(ABORT, 'state revision is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_state_revision_immutable_delete
BEFORE DELETE ON molbio_ngs_domain_state_revisions
BEGIN
    SELECT RAISE(ABORT, 'state revision is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_member_receipt_digest_insert
BEFORE INSERT ON molbio_ngs_member_receipts
WHEN NEW.receipt_sha256 != sha256(NEW.canonical_receipt)
BEGIN
    SELECT RAISE(ABORT, 'member receipt digest mismatch');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_member_receipt_authority_insert
BEFORE INSERT ON molbio_ngs_member_receipts
WHEN json_valid(NEW.canonical_receipt) != 1
  OR json_extract(NEW.canonical_receipt, '$.schema') != 'bms.molbio-ngs.external-member-receipt.v1'
  OR json_extract(NEW.canonical_receipt, '$.receipt_id') IS NOT NEW.receipt_id
  OR json_extract(NEW.canonical_receipt, '$.source_store_id') IS NOT NEW.source_store_id
  OR json_extract(NEW.canonical_receipt, '$.entity_kind') IS NOT NEW.entity_kind
  OR json_extract(NEW.canonical_receipt, '$.entity_id') IS NOT NEW.entity_id
  OR CAST(json_extract(NEW.canonical_receipt, '$.source_generation_or_revision') AS TEXT)
       IS NOT NEW.source_generation_or_revision
  OR json_extract(NEW.canonical_receipt, '$.content_digest') IS NOT NEW.content_digest
  OR json_extract(NEW.canonical_receipt, '$.availability') IS NOT NEW.availability
  OR json(json_extract(NEW.canonical_receipt, '$.reopen_destination'))
       IS NOT json(NEW.reopen_destination)
  OR json_extract(NEW.canonical_receipt, '$.created_at') IS NOT NEW.created_at
  OR NEW.schema_name != 'bms.molbio-ngs.external-member-receipt'
  OR NEW.schema_version != '1'
BEGIN
    SELECT RAISE(ABORT, 'member receipt authority mismatch');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_member_receipt_immutable_update
BEFORE UPDATE ON molbio_ngs_member_receipts
BEGIN
    SELECT RAISE(ABORT, 'member receipt is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_member_receipt_immutable_delete
BEFORE DELETE ON molbio_ngs_member_receipts
BEGIN
    SELECT RAISE(ABORT, 'member receipt is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_state_member_immutable_update
BEFORE UPDATE ON molbio_ngs_domain_state_members
BEGIN
    SELECT RAISE(ABORT, 'state revision member is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_state_member_immutable_delete
BEFORE DELETE ON molbio_ngs_domain_state_members
BEGIN
    SELECT RAISE(ABORT, 'state revision member is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_binding_authority_immutable_update
BEFORE UPDATE ON molbio_ngs_global_bindings
WHEN OLD.global_domain_experiment_id IS NOT NEW.global_domain_experiment_id
  OR OLD.global_domain_experiment_revision_id IS NOT NEW.global_domain_experiment_revision_id
  OR OLD.global_domain_experiment_revision_digest IS NOT NEW.global_domain_experiment_revision_digest
  OR OLD.project_id IS NOT NEW.project_id
  OR OLD.project_generation IS NOT NEW.project_generation
  OR OLD.project_digest IS NOT NEW.project_digest
  OR OLD.project_receipt_id IS NOT NEW.project_receipt_id
  OR OLD.project_reopen_destination IS NOT NEW.project_reopen_destination
  OR OLD.project_acknowledgement IS NOT NEW.project_acknowledgement
  OR OLD.global_experiment_id IS NOT NEW.global_experiment_id
  OR OLD.global_experiment_generation IS NOT NEW.global_experiment_generation
  OR OLD.global_experiment_digest IS NOT NEW.global_experiment_digest
  OR OLD.global_experiment_receipt_id IS NOT NEW.global_experiment_receipt_id
  OR OLD.global_experiment_reopen_destination IS NOT NEW.global_experiment_reopen_destination
  OR OLD.global_experiment_acknowledgement IS NOT NEW.global_experiment_acknowledgement
  OR OLD.created_at IS NOT NEW.created_at
BEGIN
    SELECT RAISE(ABORT, 'global binding authority is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_domain_current_revision_validate_insert
BEFORE INSERT ON molbio_ngs_domain_states
WHEN (NEW.current_state_revision_id IS NULL AND NEW.head_generation != 0)
  OR (NEW.current_state_revision_id IS NOT NULL AND NOT EXISTS (
      SELECT 1 FROM molbio_ngs_domain_state_revisions AS revision
       WHERE revision.id = NEW.current_state_revision_id
         AND revision.global_domain_experiment_id = NEW.global_domain_experiment_id
         AND revision.revision_number = NEW.head_generation
  ))
BEGIN
    SELECT RAISE(ABORT, 'domain state current revision authority mismatch');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_domain_current_revision_validate_update
BEFORE UPDATE OF current_state_revision_id, head_generation, global_domain_experiment_id
ON molbio_ngs_domain_states
WHEN (NEW.current_state_revision_id IS NULL AND NEW.head_generation != 0)
  OR (NEW.current_state_revision_id IS NOT NULL AND NOT EXISTS (
      SELECT 1 FROM molbio_ngs_domain_state_revisions AS revision
       WHERE revision.id = NEW.current_state_revision_id
         AND revision.global_domain_experiment_id = NEW.global_domain_experiment_id
         AND revision.revision_number = NEW.head_generation
  ))
BEGIN
    SELECT RAISE(ABORT, 'domain state current revision authority mismatch');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_idempotency_state_insert
BEFORE INSERT ON molbio_ngs_idempotency_claims
WHEN (NEW.status = 'pending' AND (NEW.response_json IS NOT NULL OR NEW.completed_at IS NOT NULL))
  OR (NEW.status = 'completed' AND (NEW.response_json IS NULL OR NEW.completed_at IS NULL))
BEGIN
    SELECT RAISE(ABORT, 'idempotency claim state is invalid');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_idempotency_identity_immutable_update
BEFORE UPDATE ON molbio_ngs_idempotency_claims
WHEN OLD.scope IS NOT NEW.scope
  OR OLD.idempotency_key IS NOT NEW.idempotency_key
  OR OLD.request_sha256 IS NOT NEW.request_sha256
  OR OLD.result_resource_id IS NOT NEW.result_resource_id
  OR OLD.created_at IS NOT NEW.created_at
BEGIN
    SELECT RAISE(ABORT, 'idempotency claim identity is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_idempotency_complete_once_update
BEFORE UPDATE ON molbio_ngs_idempotency_claims
WHEN OLD.scope IS NEW.scope
  AND OLD.idempotency_key IS NEW.idempotency_key
  AND OLD.request_sha256 IS NEW.request_sha256
  AND OLD.result_resource_id IS NEW.result_resource_id
  AND OLD.created_at IS NEW.created_at
  AND (
      OLD.status = 'completed'
      OR OLD.status != 'pending'
      OR NEW.status != 'completed'
      OR OLD.response_json IS NOT NULL
      OR NEW.response_json IS NULL
      OR OLD.completed_at IS NOT NULL
      OR NEW.completed_at IS NULL
  )
BEGIN
    SELECT RAISE(ABORT, 'completed idempotency claim is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_idempotency_immutable_delete
BEFORE DELETE ON molbio_ngs_idempotency_claims
BEGIN
    SELECT RAISE(ABORT, 'idempotency claim deletion is forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_audit_digest_insert
BEFORE INSERT ON molbio_ngs_audit_events
WHEN NEW.payload_sha256 != sha256(NEW.payload_json)
BEGIN
    SELECT RAISE(ABORT, 'audit event payload digest mismatch');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_audit_immutable_update
BEFORE UPDATE ON molbio_ngs_audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit event is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_audit_immutable_delete
BEFORE DELETE ON molbio_ngs_audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit event is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_outbox_digest_insert
BEFORE INSERT ON molbio_ngs_outbox_events
WHEN NEW.payload_sha256 != sha256(NEW.payload_json)
BEGIN
    SELECT RAISE(ABORT, 'outbox event payload digest mismatch');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_outbox_evidence_digest_insert
BEFORE INSERT ON molbio_ngs_outbox_events
WHEN (NEW.acknowledgement_json IS NULL) != (NEW.acknowledgement_sha256 IS NULL)
  OR (NEW.acknowledgement_json IS NOT NULL
      AND NEW.acknowledgement_sha256 != sha256(NEW.acknowledgement_json))
  OR (NEW.conflict_json IS NULL) != (NEW.conflict_sha256 IS NULL)
  OR (NEW.conflict_json IS NOT NULL AND NEW.conflict_sha256 != sha256(NEW.conflict_json))
BEGIN
    SELECT RAISE(ABORT, 'outbox evidence digest mismatch');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_outbox_evidence_digest_update
BEFORE UPDATE ON molbio_ngs_outbox_events
WHEN (NEW.acknowledgement_json IS NULL) != (NEW.acknowledgement_sha256 IS NULL)
  OR (NEW.acknowledgement_json IS NOT NULL
      AND NEW.acknowledgement_sha256 != sha256(NEW.acknowledgement_json))
  OR (NEW.conflict_json IS NULL) != (NEW.conflict_sha256 IS NULL)
  OR (NEW.conflict_json IS NOT NULL AND NEW.conflict_sha256 != sha256(NEW.conflict_json))
BEGIN
    SELECT RAISE(ABORT, 'outbox evidence digest mismatch');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_outbox_payload_immutable_update
BEFORE UPDATE ON molbio_ngs_outbox_events
WHEN OLD.id IS NOT NEW.id
  OR OLD.global_domain_experiment_id IS NOT NEW.global_domain_experiment_id
  OR OLD.state_revision_id IS NOT NEW.state_revision_id
  OR OLD.event_type IS NOT NEW.event_type
  OR OLD.payload_json IS NOT NEW.payload_json
  OR OLD.payload_sha256 IS NOT NEW.payload_sha256
  OR OLD.created_at IS NOT NEW.created_at
BEGIN
    SELECT RAISE(ABORT, 'outbox event payload is immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_molbio_ngs_outbox_immutable_delete
BEFORE DELETE ON molbio_ngs_outbox_events
BEGIN
    SELECT RAISE(ABORT, 'outbox event is immutable');
END;
'''

MIGRATION_V2_SQL = r'''
CREATE TABLE molbio_ngs_samples (
    id TEXT PRIMARY KEY,
    global_domain_experiment_id TEXT NOT NULL
        REFERENCES molbio_ngs_domain_states(global_domain_experiment_id) ON DELETE RESTRICT,
    current_revision_id TEXT REFERENCES molbio_ngs_sample_revisions(id) ON DELETE RESTRICT,
    head_generation INTEGER NOT NULL DEFAULT 0 CHECK(head_generation >= 0),
    archived_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(global_domain_experiment_id, id)
);

CREATE INDEX ix_molbio_ngs_samples_domain_created
    ON molbio_ngs_samples(global_domain_experiment_id, created_at);

CREATE TABLE molbio_ngs_sample_revisions (
    id TEXT PRIMARY KEY,
    sample_id TEXT NOT NULL REFERENCES molbio_ngs_samples(id) ON DELETE RESTRICT,
    global_domain_experiment_id TEXT NOT NULL
        REFERENCES molbio_ngs_domain_states(global_domain_experiment_id) ON DELETE RESTRICT,
    revision_number INTEGER NOT NULL CHECK(revision_number > 0),
    parent_revision_id TEXT REFERENCES molbio_ngs_sample_revisions(id) ON DELETE RESTRICT,
    schema_name TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    canonical_payload TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256) = 64),
    created_at TEXT NOT NULL,
    created_by TEXT,
    UNIQUE(sample_id, revision_number),
    UNIQUE(sample_id, payload_sha256),
    FOREIGN KEY(global_domain_experiment_id, sample_id)
        REFERENCES molbio_ngs_samples(global_domain_experiment_id, id) ON DELETE RESTRICT
);

CREATE INDEX ix_molbio_ngs_sample_revisions_sample_created
    ON molbio_ngs_sample_revisions(sample_id, created_at);

CREATE TABLE molbio_ngs_reference_resources (
    id TEXT PRIMARY KEY,
    global_domain_experiment_id TEXT NOT NULL
        REFERENCES molbio_ngs_domain_states(global_domain_experiment_id) ON DELETE RESTRICT,
    name TEXT NOT NULL,
    current_revision_id TEXT
        REFERENCES molbio_ngs_reference_revisions(id) ON DELETE RESTRICT,
    head_generation INTEGER NOT NULL DEFAULT 0 CHECK(head_generation >= 0),
    archived_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(global_domain_experiment_id, id)
);

CREATE INDEX ix_molbio_ngs_reference_resources_domain_created
    ON molbio_ngs_reference_resources(global_domain_experiment_id, created_at);

CREATE TABLE molbio_ngs_reference_artifacts (
    id TEXT PRIMARY KEY,
    reference_id TEXT NOT NULL
        REFERENCES molbio_ngs_reference_resources(id) ON DELETE RESTRICT,
    managed_relative_path TEXT NOT NULL UNIQUE CHECK(
        managed_relative_path NOT LIKE '/%'
        AND managed_relative_path NOT LIKE '%..%'
    ),
    media_type TEXT NOT NULL,
    sha256 TEXT NOT NULL CHECK(length(sha256) = 64),
    size_bytes INTEGER NOT NULL CHECK(size_bytes > 0),
    created_at TEXT NOT NULL
);

CREATE TABLE molbio_ngs_reference_revisions (
    id TEXT PRIMARY KEY,
    reference_id TEXT NOT NULL
        REFERENCES molbio_ngs_reference_resources(id) ON DELETE RESTRICT,
    global_domain_experiment_id TEXT NOT NULL
        REFERENCES molbio_ngs_domain_states(global_domain_experiment_id) ON DELETE RESTRICT,
    revision_number INTEGER NOT NULL CHECK(revision_number > 0),
    parent_revision_id TEXT
        REFERENCES molbio_ngs_reference_revisions(id) ON DELETE RESTRICT,
    artifact_id TEXT NOT NULL
        REFERENCES molbio_ngs_reference_artifacts(id) ON DELETE RESTRICT,
    schema_name TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    canonical_payload TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256) = 64),
    canonical_fasta_sha256 TEXT NOT NULL CHECK(length(canonical_fasta_sha256) = 64),
    canonical_fasta_size_bytes INTEGER NOT NULL CHECK(canonical_fasta_size_bytes > 0),
    contig_manifest_sha256 TEXT NOT NULL CHECK(length(contig_manifest_sha256) = 64),
    normalized_sequence_sha256 TEXT CHECK(
        normalized_sequence_sha256 IS NULL OR length(normalized_sequence_sha256) = 64
    ),
    molecule_type TEXT NOT NULL CHECK(molecule_type IN ('dna', 'rna')),
    topology TEXT NOT NULL CHECK(topology IN ('linear', 'circular', 'mixed', 'unknown')),
    coordinate_contract TEXT NOT NULL,
    source_provenance TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT,
    UNIQUE(reference_id, revision_number),
    UNIQUE(reference_id, payload_sha256),
    FOREIGN KEY(global_domain_experiment_id, reference_id)
        REFERENCES molbio_ngs_reference_resources(global_domain_experiment_id, id)
        ON DELETE RESTRICT
);

CREATE INDEX ix_molbio_ngs_reference_revisions_resource_created
    ON molbio_ngs_reference_revisions(reference_id, created_at);

ALTER TABLE molbio_ngs_domain_state_members RENAME TO molbio_ngs_domain_state_members_v1;

CREATE TABLE molbio_ngs_domain_state_members (
    state_revision_id TEXT NOT NULL
        REFERENCES molbio_ngs_domain_state_revisions(id) ON DELETE RESTRICT,
    receipt_id TEXT NOT NULL
        REFERENCES molbio_ngs_member_receipts(receipt_id) ON DELETE RESTRICT,
    role TEXT NOT NULL,
    ordinal INTEGER NOT NULL CHECK(ordinal >= 0),
    sample_revision_id TEXT
        REFERENCES molbio_ngs_sample_revisions(id) ON DELETE RESTRICT,
    created_at TEXT NOT NULL,
    PRIMARY KEY(state_revision_id, receipt_id, role),
    UNIQUE(state_revision_id, ordinal)
);

INSERT INTO molbio_ngs_domain_state_members(
    state_revision_id, receipt_id, role, ordinal, sample_revision_id, created_at
)
SELECT state_revision_id, receipt_id, role, ordinal, sample_revision_id, created_at
  FROM molbio_ngs_domain_state_members_v1;

DROP TABLE molbio_ngs_domain_state_members_v1;

CREATE INDEX ix_molbio_ngs_state_members_identity
    ON molbio_ngs_domain_state_members(receipt_id);

CREATE TRIGGER trg_molbio_ngs_state_member_immutable_update
BEFORE UPDATE ON molbio_ngs_domain_state_members
BEGIN
    SELECT RAISE(ABORT, 'state revision member is immutable');
END;

CREATE TRIGGER trg_molbio_ngs_state_member_immutable_delete
BEFORE DELETE ON molbio_ngs_domain_state_members
BEGIN
    SELECT RAISE(ABORT, 'state revision member is immutable');
END;

CREATE TRIGGER trg_molbio_ngs_sample_revision_digest_insert
BEFORE INSERT ON molbio_ngs_sample_revisions
WHEN NEW.payload_sha256 != sha256(NEW.canonical_payload)
BEGIN
    SELECT RAISE(ABORT, 'sample revision payload digest mismatch');
END;

CREATE TRIGGER trg_molbio_ngs_sample_revision_immutable_update
BEFORE UPDATE ON molbio_ngs_sample_revisions
BEGIN
    SELECT RAISE(ABORT, 'sample revision is immutable');
END;

CREATE TRIGGER trg_molbio_ngs_sample_revision_immutable_delete
BEFORE DELETE ON molbio_ngs_sample_revisions
BEGIN
    SELECT RAISE(ABORT, 'sample revision is immutable');
END;

CREATE TRIGGER trg_molbio_ngs_sample_current_revision_validate_insert
BEFORE INSERT ON molbio_ngs_samples
WHEN (NEW.current_revision_id IS NULL AND NEW.head_generation != 0)
  OR (NEW.current_revision_id IS NOT NULL AND NOT EXISTS (
      SELECT 1 FROM molbio_ngs_sample_revisions AS revision
       WHERE revision.id = NEW.current_revision_id
         AND revision.sample_id = NEW.id
         AND revision.global_domain_experiment_id = NEW.global_domain_experiment_id
         AND revision.revision_number = NEW.head_generation
  ))
BEGIN
    SELECT RAISE(ABORT, 'sample current revision authority mismatch');
END;

CREATE TRIGGER trg_molbio_ngs_sample_current_revision_validate_update
BEFORE UPDATE OF current_revision_id, head_generation, id, global_domain_experiment_id
ON molbio_ngs_samples
WHEN (NEW.current_revision_id IS NULL AND NEW.head_generation != 0)
  OR (NEW.current_revision_id IS NOT NULL AND NOT EXISTS (
      SELECT 1 FROM molbio_ngs_sample_revisions AS revision
       WHERE revision.id = NEW.current_revision_id
         AND revision.sample_id = NEW.id
         AND revision.global_domain_experiment_id = NEW.global_domain_experiment_id
         AND revision.revision_number = NEW.head_generation
  ))
BEGIN
    SELECT RAISE(ABORT, 'sample current revision authority mismatch');
END;

CREATE TRIGGER trg_molbio_ngs_reference_artifact_immutable_update
BEFORE UPDATE ON molbio_ngs_reference_artifacts
BEGIN
    SELECT RAISE(ABORT, 'reference artifact is immutable');
END;

CREATE TRIGGER trg_molbio_ngs_reference_artifact_immutable_delete
BEFORE DELETE ON molbio_ngs_reference_artifacts
BEGIN
    SELECT RAISE(ABORT, 'reference artifact is immutable');
END;

CREATE TRIGGER trg_molbio_ngs_reference_revision_digest_insert
BEFORE INSERT ON molbio_ngs_reference_revisions
WHEN NEW.payload_sha256 != sha256(NEW.canonical_payload)
  OR json_valid(NEW.canonical_payload) != 1
  OR json_extract(NEW.canonical_payload, '$.canonical_fasta.sha256') IS NOT NEW.canonical_fasta_sha256
  OR json_extract(NEW.canonical_payload, '$.canonical_fasta.size_bytes') IS NOT NEW.canonical_fasta_size_bytes
  OR json_extract(NEW.canonical_payload, '$.contig_manifest_sha256') IS NOT NEW.contig_manifest_sha256
BEGIN
    SELECT RAISE(ABORT, 'reference revision authority mismatch');
END;

CREATE TRIGGER trg_molbio_ngs_reference_revision_immutable_update
BEFORE UPDATE ON molbio_ngs_reference_revisions
BEGIN
    SELECT RAISE(ABORT, 'reference revision is immutable');
END;

CREATE TRIGGER trg_molbio_ngs_reference_revision_immutable_delete
BEFORE DELETE ON molbio_ngs_reference_revisions
BEGIN
    SELECT RAISE(ABORT, 'reference revision is immutable');
END;

CREATE TRIGGER trg_molbio_ngs_reference_current_revision_validate_insert
BEFORE INSERT ON molbio_ngs_reference_resources
WHEN (NEW.current_revision_id IS NULL AND NEW.head_generation != 0)
  OR (NEW.current_revision_id IS NOT NULL AND NOT EXISTS (
      SELECT 1 FROM molbio_ngs_reference_revisions AS revision
       WHERE revision.id = NEW.current_revision_id
         AND revision.reference_id = NEW.id
         AND revision.global_domain_experiment_id = NEW.global_domain_experiment_id
         AND revision.revision_number = NEW.head_generation
  ))
BEGIN
    SELECT RAISE(ABORT, 'reference current revision authority mismatch');
END;

CREATE TRIGGER trg_molbio_ngs_reference_current_revision_validate_update
BEFORE UPDATE OF current_revision_id, head_generation, id, global_domain_experiment_id
ON molbio_ngs_reference_resources
WHEN (NEW.current_revision_id IS NULL AND NEW.head_generation != 0)
  OR (NEW.current_revision_id IS NOT NULL AND NOT EXISTS (
      SELECT 1 FROM molbio_ngs_reference_revisions AS revision
       WHERE revision.id = NEW.current_revision_id
         AND revision.reference_id = NEW.id
         AND revision.global_domain_experiment_id = NEW.global_domain_experiment_id
         AND revision.revision_number = NEW.head_generation
  ))
BEGIN
    SELECT RAISE(ABORT, 'reference current revision authority mismatch');
END;
'''

MIGRATION_V3_SQL = r'''
CREATE UNIQUE INDEX uq_molbio_ngs_state_revision_domain_identity
    ON molbio_ngs_domain_state_revisions(global_domain_experiment_id, id);

CREATE UNIQUE INDEX uq_molbio_ngs_sample_revision_domain_identity
    ON molbio_ngs_sample_revisions(global_domain_experiment_id, id);

CREATE TABLE molbio_ngs_evidence_assessments (
    evidence_id TEXT PRIMARY KEY,
    global_domain_experiment_id TEXT NOT NULL
        REFERENCES molbio_ngs_domain_states(global_domain_experiment_id) ON DELETE RESTRICT,
    state_revision_id TEXT NOT NULL,
    sample_revision_id TEXT,
    ngs_job_receipt_id TEXT NOT NULL
        REFERENCES molbio_ngs_member_receipts(receipt_id) ON DELETE RESTRICT,
    ngs_result_manifest_receipt_id TEXT NOT NULL
        REFERENCES molbio_ngs_member_receipts(receipt_id) ON DELETE RESTRICT,
    ngs_reference_revision_receipt_id TEXT NOT NULL
        REFERENCES molbio_ngs_member_receipts(receipt_id) ON DELETE RESTRICT,
    ont_instrument_run_receipt_id TEXT
        REFERENCES molbio_ngs_member_receipts(receipt_id) ON DELETE RESTRICT,
    molecular_revision_receipt_id TEXT
        REFERENCES molbio_ngs_member_receipts(receipt_id) ON DELETE RESTRICT,
    ngs_comparison_panel_receipt_id TEXT
        REFERENCES molbio_ngs_member_receipts(receipt_id) ON DELETE RESTRICT,
    assessment_rule_id TEXT NOT NULL,
    requested_assessment TEXT NOT NULL
        CHECK(requested_assessment IN ('PASS', 'FAIL', 'REVIEW')),
    scientific_assessment TEXT NOT NULL
        CHECK(scientific_assessment IN ('PASS', 'FAIL', 'REVIEW')),
    job_lifecycle_state TEXT NOT NULL
        CHECK(job_lifecycle_state IN ('queued', 'running', 'completed', 'failed', 'cancelled')),
    manifest_integrity TEXT NOT NULL
        CHECK(manifest_integrity IN ('valid', 'invalid', 'unavailable')),
    raw_manifest_sha256 TEXT NOT NULL CHECK(
        length(raw_manifest_sha256) = 64
        AND raw_manifest_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    notes TEXT,
    canonical_wrapper TEXT NOT NULL CHECK(json_valid(canonical_wrapper) = 1),
    wrapper_sha256 TEXT NOT NULL CHECK(
        length(wrapper_sha256) = 64
        AND wrapper_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    created_at TEXT NOT NULL,
    created_by TEXT,
    FOREIGN KEY(global_domain_experiment_id, state_revision_id)
        REFERENCES molbio_ngs_domain_state_revisions(global_domain_experiment_id, id)
        ON DELETE RESTRICT,
    FOREIGN KEY(global_domain_experiment_id, sample_revision_id)
        REFERENCES molbio_ngs_sample_revisions(global_domain_experiment_id, id)
        ON DELETE RESTRICT
);

CREATE INDEX ix_molbio_ngs_evidence_domain_created
    ON molbio_ngs_evidence_assessments(global_domain_experiment_id, created_at, evidence_id);
CREATE INDEX ix_molbio_ngs_evidence_state_revision
    ON molbio_ngs_evidence_assessments(state_revision_id);
CREATE INDEX ix_molbio_ngs_evidence_sample_revision
    ON molbio_ngs_evidence_assessments(sample_revision_id);

CREATE TRIGGER trg_molbio_ngs_evidence_digest_insert
BEFORE INSERT ON molbio_ngs_evidence_assessments
WHEN NEW.wrapper_sha256 != sha256(NEW.canonical_wrapper)
BEGIN
    SELECT RAISE(ABORT, 'evidence assessment wrapper digest mismatch');
END;

CREATE TRIGGER trg_molbio_ngs_evidence_authority_insert
BEFORE INSERT ON molbio_ngs_evidence_assessments
WHEN json_extract(NEW.canonical_wrapper, '$.schema') IS NOT 'bms.molbio-ngs.ngs-evidence-receipt.v1'
  OR json_extract(NEW.canonical_wrapper, '$.evidence_id') IS NOT NEW.evidence_id
  OR json_extract(NEW.canonical_wrapper, '$.global_domain_experiment_id') IS NOT NEW.global_domain_experiment_id
  OR json_extract(NEW.canonical_wrapper, '$.state_revision_id') IS NOT NEW.state_revision_id
  OR json_extract(NEW.canonical_wrapper, '$.sample_revision_id') IS NOT NEW.sample_revision_id
  OR json_extract(NEW.canonical_wrapper, '$.receipt_ids.ngs_job') IS NOT NEW.ngs_job_receipt_id
  OR json_extract(NEW.canonical_wrapper, '$.receipt_ids.ngs_result_manifest') IS NOT NEW.ngs_result_manifest_receipt_id
  OR json_extract(NEW.canonical_wrapper, '$.receipt_ids.ngs_reference_revision') IS NOT NEW.ngs_reference_revision_receipt_id
  OR json_extract(NEW.canonical_wrapper, '$.receipt_ids.ont_instrument_run') IS NOT NEW.ont_instrument_run_receipt_id
  OR json_extract(NEW.canonical_wrapper, '$.receipt_ids.molecular_revision') IS NOT NEW.molecular_revision_receipt_id
  OR json_extract(NEW.canonical_wrapper, '$.receipt_ids.ngs_comparison_panel') IS NOT NEW.ngs_comparison_panel_receipt_id
  OR json_extract(NEW.canonical_wrapper, '$.assessment_rule_id') IS NOT NEW.assessment_rule_id
  OR json_extract(NEW.canonical_wrapper, '$.requested_assessment') IS NOT NEW.requested_assessment
  OR json_extract(NEW.canonical_wrapper, '$.scientific_assessment') IS NOT NEW.scientific_assessment
  OR json_extract(NEW.canonical_wrapper, '$.job_lifecycle_state') IS NOT NEW.job_lifecycle_state
  OR json_extract(NEW.canonical_wrapper, '$.manifest_integrity') IS NOT NEW.manifest_integrity
  OR json_extract(NEW.canonical_wrapper, '$.raw_manifest_sha256') IS NOT NEW.raw_manifest_sha256
  OR json_extract(NEW.canonical_wrapper, '$.notes') IS NOT NEW.notes
  OR json_extract(NEW.canonical_wrapper, '$.created_at') IS NOT NEW.created_at
  OR json_extract(NEW.canonical_wrapper, '$.created_by') IS NOT NEW.created_by
BEGIN
    SELECT RAISE(ABORT, 'evidence assessment wrapper authority mismatch');
END;

CREATE TRIGGER trg_molbio_ngs_evidence_immutable_update
BEFORE UPDATE ON molbio_ngs_evidence_assessments
BEGIN
    SELECT RAISE(ABORT, 'evidence assessment is immutable');
END;

CREATE TRIGGER trg_molbio_ngs_evidence_immutable_delete
BEFORE DELETE ON molbio_ngs_evidence_assessments
BEGIN
    SELECT RAISE(ABORT, 'evidence assessment is immutable');
END;
'''

MIGRATION_V4_SQL = r'''
DROP TRIGGER trg_molbio_ngs_evidence_digest_insert;
DROP TRIGGER trg_molbio_ngs_evidence_authority_insert;
DROP TRIGGER trg_molbio_ngs_evidence_immutable_update;
DROP TRIGGER trg_molbio_ngs_evidence_immutable_delete;
DROP TRIGGER trg_molbio_ngs_state_member_immutable_update;
DROP TRIGGER trg_molbio_ngs_state_member_immutable_delete;
DROP TRIGGER trg_molbio_ngs_member_receipt_digest_insert;
DROP TRIGGER trg_molbio_ngs_member_receipt_authority_insert;
DROP TRIGGER trg_molbio_ngs_member_receipt_immutable_update;
DROP TRIGGER trg_molbio_ngs_member_receipt_immutable_delete;
DROP INDEX ix_molbio_ngs_evidence_domain_created;
DROP INDEX ix_molbio_ngs_evidence_state_revision;
DROP INDEX ix_molbio_ngs_evidence_sample_revision;
DROP INDEX ix_molbio_ngs_state_members_identity;
DROP INDEX ix_molbio_ngs_member_receipts_source_identity;
ALTER TABLE molbio_ngs_evidence_assessments RENAME TO molbio_ngs_evidence_assessments_v3;
ALTER TABLE molbio_ngs_domain_state_members RENAME TO molbio_ngs_domain_state_members_v3;
ALTER TABLE molbio_ngs_member_receipts RENAME TO molbio_ngs_member_receipts_v3;
CREATE TABLE molbio_ngs_member_receipts (
    receipt_id TEXT PRIMARY KEY,
    source_store_id TEXT NOT NULL CHECK(source_store_id IN ('molbio','core-ngs','molbio-ngs-domain')),
    entity_kind TEXT NOT NULL CHECK(entity_kind IN (
        'molecular_revision','primer_revision','pcr_experiment_revision',
        'molecular_operation','ont_instrument_run','ngs_job','ngs_result_manifest',
        'ngs_comparison_panel','ngs_reference_revision','ngs_evidence_assessment',
        'sample_revision','ngs_molbio_state_revision'
    )),
    entity_id TEXT NOT NULL,
    source_generation_or_revision TEXT NOT NULL,
    content_digest TEXT NOT NULL CHECK(length(content_digest) = 64),
    schema_name TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    availability TEXT NOT NULL CHECK(availability IN ('available','unavailable','unknown')),
    reopen_destination TEXT NOT NULL,
    canonical_receipt TEXT NOT NULL,
    receipt_sha256 TEXT NOT NULL CHECK(length(receipt_sha256) = 64),
    created_at TEXT NOT NULL
);
INSERT INTO molbio_ngs_member_receipts
SELECT * FROM molbio_ngs_member_receipts_v3;
CREATE TABLE molbio_ngs_domain_state_members (
    state_revision_id TEXT NOT NULL REFERENCES molbio_ngs_domain_state_revisions(id) ON DELETE RESTRICT,
    receipt_id TEXT NOT NULL REFERENCES molbio_ngs_member_receipts(receipt_id) ON DELETE RESTRICT,
    role TEXT NOT NULL,
    ordinal INTEGER NOT NULL CHECK(ordinal >= 0),
    sample_revision_id TEXT REFERENCES molbio_ngs_sample_revisions(id) ON DELETE RESTRICT,
    created_at TEXT NOT NULL,
    PRIMARY KEY(state_revision_id, receipt_id, role),
    UNIQUE(state_revision_id, ordinal)
);
INSERT INTO molbio_ngs_domain_state_members
SELECT * FROM molbio_ngs_domain_state_members_v3;
CREATE TABLE molbio_ngs_evidence_assessments (
    evidence_id TEXT PRIMARY KEY,
    global_domain_experiment_id TEXT NOT NULL REFERENCES molbio_ngs_domain_states(global_domain_experiment_id) ON DELETE RESTRICT,
    state_revision_id TEXT NOT NULL,
    sample_revision_id TEXT,
    ngs_job_receipt_id TEXT NOT NULL REFERENCES molbio_ngs_member_receipts(receipt_id) ON DELETE RESTRICT,
    ngs_result_manifest_receipt_id TEXT NOT NULL REFERENCES molbio_ngs_member_receipts(receipt_id) ON DELETE RESTRICT,
    ngs_reference_revision_receipt_id TEXT NOT NULL REFERENCES molbio_ngs_member_receipts(receipt_id) ON DELETE RESTRICT,
    ont_instrument_run_receipt_id TEXT REFERENCES molbio_ngs_member_receipts(receipt_id) ON DELETE RESTRICT,
    molecular_revision_receipt_id TEXT REFERENCES molbio_ngs_member_receipts(receipt_id) ON DELETE RESTRICT,
    ngs_comparison_panel_receipt_id TEXT REFERENCES molbio_ngs_member_receipts(receipt_id) ON DELETE RESTRICT,
    assessment_rule_id TEXT NOT NULL,
    requested_assessment TEXT NOT NULL CHECK(requested_assessment IN ('PASS','FAIL','REVIEW')),
    scientific_assessment TEXT NOT NULL CHECK(scientific_assessment IN ('PASS','FAIL','REVIEW')),
    job_lifecycle_state TEXT NOT NULL CHECK(job_lifecycle_state IN ('queued','running','completed','failed','cancelled')),
    manifest_integrity TEXT NOT NULL CHECK(manifest_integrity IN ('valid','invalid','unavailable')),
    raw_manifest_sha256 TEXT NOT NULL CHECK(length(raw_manifest_sha256) = 64 AND raw_manifest_sha256 NOT GLOB '*[^0-9a-f]*'),
    notes TEXT,
    canonical_wrapper TEXT NOT NULL CHECK(json_valid(canonical_wrapper) = 1),
    wrapper_sha256 TEXT NOT NULL CHECK(length(wrapper_sha256) = 64 AND wrapper_sha256 NOT GLOB '*[^0-9a-f]*'),
    created_at TEXT NOT NULL,
    created_by TEXT,
    FOREIGN KEY(global_domain_experiment_id, state_revision_id)
        REFERENCES molbio_ngs_domain_state_revisions(global_domain_experiment_id, id) ON DELETE RESTRICT,
    FOREIGN KEY(global_domain_experiment_id, sample_revision_id)
        REFERENCES molbio_ngs_sample_revisions(global_domain_experiment_id, id) ON DELETE RESTRICT
);
INSERT INTO molbio_ngs_evidence_assessments
SELECT * FROM molbio_ngs_evidence_assessments_v3;
DROP TABLE molbio_ngs_evidence_assessments_v3;
DROP TABLE molbio_ngs_domain_state_members_v3;
DROP TABLE molbio_ngs_member_receipts_v3;
CREATE INDEX ix_molbio_ngs_member_receipts_source_identity
    ON molbio_ngs_member_receipts(source_store_id, entity_kind, entity_id, source_generation_or_revision);
CREATE INDEX ix_molbio_ngs_state_members_identity ON molbio_ngs_domain_state_members(receipt_id);
CREATE INDEX ix_molbio_ngs_evidence_domain_created
    ON molbio_ngs_evidence_assessments(global_domain_experiment_id, created_at, evidence_id);
CREATE INDEX ix_molbio_ngs_evidence_state_revision ON molbio_ngs_evidence_assessments(state_revision_id);
CREATE INDEX ix_molbio_ngs_evidence_sample_revision ON molbio_ngs_evidence_assessments(sample_revision_id);
CREATE TRIGGER trg_molbio_ngs_member_receipt_digest_insert
BEFORE INSERT ON molbio_ngs_member_receipts
WHEN NEW.receipt_sha256 != sha256(NEW.canonical_receipt)
BEGIN SELECT RAISE(ABORT, 'member receipt digest mismatch'); END;
CREATE TRIGGER trg_molbio_ngs_member_receipt_authority_insert
BEFORE INSERT ON molbio_ngs_member_receipts
WHEN json_valid(NEW.canonical_receipt) != 1
  OR json_extract(NEW.canonical_receipt, '$.schema') != 'bms.molbio-ngs.external-member-receipt.v1'
  OR json_extract(NEW.canonical_receipt, '$.receipt_id') IS NOT NEW.receipt_id
  OR json_extract(NEW.canonical_receipt, '$.source_store_id') IS NOT NEW.source_store_id
  OR json_extract(NEW.canonical_receipt, '$.entity_kind') IS NOT NEW.entity_kind
  OR json_extract(NEW.canonical_receipt, '$.entity_id') IS NOT NEW.entity_id
  OR CAST(json_extract(NEW.canonical_receipt, '$.source_generation_or_revision') AS TEXT) IS NOT NEW.source_generation_or_revision
  OR json_extract(NEW.canonical_receipt, '$.content_digest') IS NOT NEW.content_digest
  OR json_extract(NEW.canonical_receipt, '$.availability') IS NOT NEW.availability
  OR json(json_extract(NEW.canonical_receipt, '$.reopen_destination')) IS NOT json(NEW.reopen_destination)
  OR json_extract(NEW.canonical_receipt, '$.created_at') IS NOT NEW.created_at
  OR NEW.schema_name != 'bms.molbio-ngs.external-member-receipt' OR NEW.schema_version != '1'
BEGIN SELECT RAISE(ABORT, 'member receipt authority mismatch'); END;
CREATE TRIGGER trg_molbio_ngs_member_receipt_immutable_update BEFORE UPDATE ON molbio_ngs_member_receipts
BEGIN SELECT RAISE(ABORT, 'member receipt is immutable'); END;
CREATE TRIGGER trg_molbio_ngs_member_receipt_immutable_delete BEFORE DELETE ON molbio_ngs_member_receipts
BEGIN SELECT RAISE(ABORT, 'member receipt is immutable'); END;
CREATE TRIGGER trg_molbio_ngs_state_member_immutable_update BEFORE UPDATE ON molbio_ngs_domain_state_members
BEGIN SELECT RAISE(ABORT, 'state revision member is immutable'); END;
CREATE TRIGGER trg_molbio_ngs_state_member_immutable_delete BEFORE DELETE ON molbio_ngs_domain_state_members
BEGIN SELECT RAISE(ABORT, 'state revision member is immutable'); END;
CREATE TRIGGER trg_molbio_ngs_evidence_digest_insert
BEFORE INSERT ON molbio_ngs_evidence_assessments
WHEN NEW.wrapper_sha256 != sha256(NEW.canonical_wrapper)
BEGIN SELECT RAISE(ABORT, 'evidence assessment wrapper digest mismatch'); END;
CREATE TRIGGER trg_molbio_ngs_evidence_authority_insert
BEFORE INSERT ON molbio_ngs_evidence_assessments
WHEN json_extract(NEW.canonical_wrapper, '$.schema') IS NOT 'bms.molbio-ngs.ngs-evidence-receipt.v1'
  OR json_extract(NEW.canonical_wrapper, '$.evidence_id') IS NOT NEW.evidence_id
  OR json_extract(NEW.canonical_wrapper, '$.global_domain_experiment_id') IS NOT NEW.global_domain_experiment_id
  OR json_extract(NEW.canonical_wrapper, '$.state_revision_id') IS NOT NEW.state_revision_id
  OR json_extract(NEW.canonical_wrapper, '$.sample_revision_id') IS NOT NEW.sample_revision_id
  OR json_extract(NEW.canonical_wrapper, '$.receipt_ids.ngs_job') IS NOT NEW.ngs_job_receipt_id
  OR json_extract(NEW.canonical_wrapper, '$.receipt_ids.ngs_result_manifest') IS NOT NEW.ngs_result_manifest_receipt_id
  OR json_extract(NEW.canonical_wrapper, '$.receipt_ids.ngs_reference_revision') IS NOT NEW.ngs_reference_revision_receipt_id
  OR json_extract(NEW.canonical_wrapper, '$.receipt_ids.ont_instrument_run') IS NOT NEW.ont_instrument_run_receipt_id
  OR json_extract(NEW.canonical_wrapper, '$.receipt_ids.molecular_revision') IS NOT NEW.molecular_revision_receipt_id
  OR json_extract(NEW.canonical_wrapper, '$.receipt_ids.ngs_comparison_panel') IS NOT NEW.ngs_comparison_panel_receipt_id
  OR json_extract(NEW.canonical_wrapper, '$.assessment_rule_id') IS NOT NEW.assessment_rule_id
  OR json_extract(NEW.canonical_wrapper, '$.requested_assessment') IS NOT NEW.requested_assessment
  OR json_extract(NEW.canonical_wrapper, '$.scientific_assessment') IS NOT NEW.scientific_assessment
  OR json_extract(NEW.canonical_wrapper, '$.job_lifecycle_state') IS NOT NEW.job_lifecycle_state
  OR json_extract(NEW.canonical_wrapper, '$.manifest_integrity') IS NOT NEW.manifest_integrity
  OR json_extract(NEW.canonical_wrapper, '$.raw_manifest_sha256') IS NOT NEW.raw_manifest_sha256
  OR json_extract(NEW.canonical_wrapper, '$.notes') IS NOT NEW.notes
  OR json_extract(NEW.canonical_wrapper, '$.created_at') IS NOT NEW.created_at
  OR json_extract(NEW.canonical_wrapper, '$.created_by') IS NOT NEW.created_by
BEGIN SELECT RAISE(ABORT, 'evidence assessment wrapper authority mismatch'); END;
CREATE TRIGGER trg_molbio_ngs_evidence_immutable_update BEFORE UPDATE ON molbio_ngs_evidence_assessments
BEGIN SELECT RAISE(ABORT, 'evidence assessment is immutable'); END;
CREATE TRIGGER trg_molbio_ngs_evidence_immutable_delete BEFORE DELETE ON molbio_ngs_evidence_assessments
BEGIN SELECT RAISE(ABORT, 'evidence assessment is immutable'); END;

CREATE TABLE molbio_ngs_global_binding_revisions (
    binding_revision_id TEXT PRIMARY KEY NOT NULL,
    global_domain_experiment_id TEXT NOT NULL REFERENCES molbio_ngs_domain_states(global_domain_experiment_id) DEFERRABLE INITIALLY DEFERRED,
    revision_number INTEGER NOT NULL CHECK(revision_number > 0),
    supersedes_binding_revision_id TEXT REFERENCES molbio_ngs_global_binding_revisions(binding_revision_id),
    global_domain_experiment_revision_id TEXT NOT NULL,
    global_domain_experiment_revision_digest TEXT NOT NULL CHECK(length(global_domain_experiment_revision_digest) = 64),
    project_id TEXT NOT NULL, project_generation TEXT NOT NULL,
    project_digest TEXT NOT NULL CHECK(length(project_digest) = 64),
    project_receipt_id TEXT NOT NULL, project_reopen_destination TEXT NOT NULL,
    project_acknowledgement TEXT NOT NULL,
    global_experiment_id TEXT NOT NULL, global_experiment_generation TEXT NOT NULL,
    global_experiment_digest TEXT NOT NULL CHECK(length(global_experiment_digest) = 64),
    global_experiment_receipt_id TEXT NOT NULL,
    global_experiment_reopen_destination TEXT NOT NULL,
    global_experiment_acknowledgement TEXT NOT NULL,
    global_binding_receipt_id TEXT,
    global_binding_receipt_json TEXT,
    global_binding_receipt_sha256 TEXT,
    connector_command_id TEXT UNIQUE,
    binding_state TEXT NOT NULL CHECK(binding_state IN ('needs_reverification','acknowledged','stale','conflicted')),
    last_verified_at TEXT, last_error TEXT, created_at TEXT NOT NULL, updated_at TEXT,
    UNIQUE(global_domain_experiment_id, revision_number),
    CHECK((global_binding_receipt_id IS NULL AND global_binding_receipt_json IS NULL AND global_binding_receipt_sha256 IS NULL)
       OR (global_binding_receipt_id IS NOT NULL AND global_binding_receipt_json IS NOT NULL
           AND global_binding_receipt_sha256 IS NOT NULL
           AND sha256(global_binding_receipt_json) = lower(global_binding_receipt_sha256)))
);
ALTER TABLE molbio_ngs_domain_states ADD COLUMN current_binding_revision_id TEXT REFERENCES molbio_ngs_global_binding_revisions(binding_revision_id) DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE molbio_ngs_domain_state_revisions ADD COLUMN binding_revision_id TEXT REFERENCES molbio_ngs_global_binding_revisions(binding_revision_id);
DROP TRIGGER trg_molbio_ngs_state_revision_immutable_update;
CREATE TRIGGER trg_molbio_ngs_state_revision_immutable_update
BEFORE UPDATE ON molbio_ngs_domain_state_revisions
WHEN OLD.binding_revision_id IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'state revision is immutable'); END;
ALTER TABLE molbio_ngs_outbox_events ADD COLUMN binding_revision_id TEXT REFERENCES molbio_ngs_global_binding_revisions(binding_revision_id);
ALTER TABLE molbio_ngs_outbox_events ADD COLUMN event_stream TEXT;
ALTER TABLE molbio_ngs_outbox_events ADD COLUMN stream_generation INTEGER;
ALTER TABLE molbio_ngs_outbox_events ADD COLUMN source_generation INTEGER;
CREATE UNIQUE INDEX ux_molbio_ngs_outbox_stream_generation
    ON molbio_ngs_outbox_events(global_domain_experiment_id, binding_revision_id, event_stream, stream_generation);
CREATE INDEX ix_molbio_ngs_outbox_delivery
    ON molbio_ngs_outbox_events(status, next_retry_at, created_at);
CREATE TABLE molbio_ngs_outbox_streams (
    global_domain_experiment_id TEXT NOT NULL REFERENCES molbio_ngs_domain_states(global_domain_experiment_id),
    binding_revision_id TEXT NOT NULL REFERENCES molbio_ngs_global_binding_revisions(binding_revision_id),
    event_stream TEXT NOT NULL,
    next_stream_generation INTEGER NOT NULL CHECK(next_stream_generation > 0),
    updated_at TEXT NOT NULL,
    PRIMARY KEY(global_domain_experiment_id, binding_revision_id, event_stream)
);
CREATE TABLE molbio_ngs_connector_acknowledgements (
    acknowledgement_id TEXT PRIMARY KEY NOT NULL,
    command_id TEXT NOT NULL UNIQUE,
    binding_revision_id TEXT NOT NULL REFERENCES molbio_ngs_global_binding_revisions(binding_revision_id),
    disposition TEXT NOT NULL CHECK(disposition IN ('applied','duplicate','retryable','conflicted','deferred_gap')),
    acknowledgement_json TEXT NOT NULL,
    acknowledgement_sha256 TEXT NOT NULL CHECK(length(acknowledgement_sha256) = 64),
    created_at TEXT NOT NULL,
    CHECK(sha256(acknowledgement_json) = lower(acknowledgement_sha256))
);
CREATE TRIGGER trg_molbio_ngs_binding_revision_immutable_update
BEFORE UPDATE OF binding_revision_id, global_domain_experiment_id, revision_number,
 supersedes_binding_revision_id, global_domain_experiment_revision_id,
 global_domain_experiment_revision_digest, project_id, project_generation, project_digest,
 project_receipt_id, project_reopen_destination, project_acknowledgement,
 global_experiment_id, global_experiment_generation, global_experiment_digest,
 global_experiment_receipt_id, global_experiment_reopen_destination,
 global_experiment_acknowledgement, global_binding_receipt_id,
 global_binding_receipt_json, global_binding_receipt_sha256, connector_command_id, created_at
ON molbio_ngs_global_binding_revisions
BEGIN SELECT RAISE(ABORT, 'binding revision authority is immutable'); END;
CREATE TRIGGER trg_molbio_ngs_binding_revision_delete_forbidden
BEFORE DELETE ON molbio_ngs_global_binding_revisions
BEGIN SELECT RAISE(ABORT, 'binding revisions are append-only'); END;
CREATE TRIGGER trg_molbio_ngs_state_binding_required_insert
BEFORE INSERT ON molbio_ngs_domain_states WHEN NEW.current_binding_revision_id IS NULL
BEGIN SELECT RAISE(ABORT, 'Domain state requires a current binding revision'); END;
CREATE TRIGGER trg_molbio_ngs_state_binding_required_update
BEFORE UPDATE OF current_binding_revision_id ON molbio_ngs_domain_states
WHEN NEW.current_binding_revision_id IS NULL
BEGIN SELECT RAISE(ABORT, 'Domain state requires a current binding revision'); END;
CREATE TRIGGER trg_molbio_ngs_state_revision_binding_required_insert
BEFORE INSERT ON molbio_ngs_domain_state_revisions WHEN NEW.binding_revision_id IS NULL
BEGIN SELECT RAISE(ABORT, 'state revision requires a binding revision'); END;
CREATE TRIGGER trg_molbio_ngs_state_revision_binding_immutable
BEFORE UPDATE OF binding_revision_id ON molbio_ngs_domain_state_revisions
BEGIN SELECT RAISE(ABORT, 'state revision binding is immutable'); END;
CREATE TRIGGER trg_molbio_ngs_outbox_ordering_required_insert
BEFORE INSERT ON molbio_ngs_outbox_events
WHEN NEW.binding_revision_id IS NULL OR NEW.event_stream IS NULL OR NEW.stream_generation IS NULL OR NEW.stream_generation < 1
BEGIN SELECT RAISE(ABORT, 'ordered outbox authority is required'); END;
CREATE TRIGGER trg_molbio_ngs_outbox_ordering_immutable
BEFORE UPDATE OF binding_revision_id, event_stream, stream_generation, source_generation ON molbio_ngs_outbox_events
WHEN OLD.binding_revision_id IS NOT NULL OR OLD.event_stream IS NOT NULL OR OLD.stream_generation IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'outbox ordering authority is immutable'); END;
CREATE TRIGGER trg_molbio_ngs_outbox_lease_fence
BEFORE UPDATE OF status, acknowledgement_json, acknowledgement_sha256, conflict_json, conflict_sha256 ON molbio_ngs_outbox_events
WHEN (NEW.status = 'leased' AND (
        NEW.lease_owner IS NULL OR NEW.lease_token IS NULL OR NEW.lease_expires_at IS NULL
     ))
  OR (NEW.status <> 'leased' AND (
        NEW.lease_owner IS NOT NULL OR NEW.lease_token IS NOT NULL OR NEW.lease_expires_at IS NOT NULL
     ))
  OR (NEW.status = 'acknowledged' AND (
        NEW.acknowledgement_json IS NULL OR NEW.acknowledgement_sha256 IS NULL
        OR NEW.conflict_json IS NOT NULL OR NEW.conflict_sha256 IS NOT NULL
     ))
  OR (NEW.status = 'conflict' AND (
        NEW.conflict_json IS NULL OR NEW.conflict_sha256 IS NULL
        OR NEW.acknowledgement_json IS NOT NULL OR NEW.acknowledgement_sha256 IS NOT NULL
     ))
BEGIN SELECT RAISE(ABORT, 'invalid token-fenced outbox delivery state'); END;
CREATE TRIGGER trg_molbio_ngs_outbox_delivery_state_insert
BEFORE INSERT ON molbio_ngs_outbox_events
WHEN (NEW.status = 'leased' AND (
        NEW.lease_owner IS NULL OR NEW.lease_token IS NULL OR NEW.lease_expires_at IS NULL
     ))
  OR (NEW.status <> 'leased' AND (
        NEW.lease_owner IS NOT NULL OR NEW.lease_token IS NOT NULL OR NEW.lease_expires_at IS NOT NULL
     ))
  OR (NEW.status = 'acknowledged' AND (
        NEW.acknowledgement_json IS NULL OR NEW.acknowledgement_sha256 IS NULL
        OR NEW.conflict_json IS NOT NULL OR NEW.conflict_sha256 IS NOT NULL
     ))
  OR (NEW.status = 'conflict' AND (
        NEW.conflict_json IS NULL OR NEW.conflict_sha256 IS NULL
        OR NEW.acknowledgement_json IS NOT NULL OR NEW.acknowledgement_sha256 IS NOT NULL
     ))
BEGIN SELECT RAISE(ABORT, 'invalid outbox delivery state'); END;
CREATE TRIGGER trg_molbio_ngs_connector_ack_immutable_update BEFORE UPDATE ON molbio_ngs_connector_acknowledgements
BEGIN SELECT RAISE(ABORT, 'connector acknowledgement is immutable'); END;
CREATE TRIGGER trg_molbio_ngs_connector_ack_immutable_delete BEFORE DELETE ON molbio_ngs_connector_acknowledgements
BEGIN SELECT RAISE(ABORT, 'connector acknowledgement is immutable'); END;
'''

MIGRATION_V4_FINALIZE_SQL = r'''
DROP TRIGGER trg_molbio_ngs_binding_authority_immutable_update;
DROP TABLE molbio_ngs_global_bindings;
DROP TRIGGER trg_molbio_ngs_outbox_digest_insert;
DROP TRIGGER trg_molbio_ngs_outbox_evidence_digest_insert;
DROP TRIGGER trg_molbio_ngs_outbox_evidence_digest_update;
DROP TRIGGER trg_molbio_ngs_outbox_payload_immutable_update;
DROP TRIGGER trg_molbio_ngs_outbox_immutable_delete;
DROP TRIGGER trg_molbio_ngs_outbox_ordering_required_insert;
DROP TRIGGER trg_molbio_ngs_outbox_ordering_immutable;
DROP TRIGGER trg_molbio_ngs_outbox_lease_fence;
DROP TRIGGER trg_molbio_ngs_outbox_delivery_state_insert;
DROP INDEX ix_molbio_ngs_outbox_status_created;
DROP INDEX ux_molbio_ngs_outbox_stream_generation;
DROP INDEX ix_molbio_ngs_outbox_delivery;
ALTER TABLE molbio_ngs_outbox_events RENAME TO molbio_ngs_outbox_events_v4_stage;
CREATE TABLE molbio_ngs_outbox_events (
    id TEXT PRIMARY KEY,
    global_domain_experiment_id TEXT NOT NULL REFERENCES molbio_ngs_domain_states(global_domain_experiment_id) ON DELETE RESTRICT,
    state_revision_id TEXT REFERENCES molbio_ngs_domain_state_revisions(id) ON DELETE RESTRICT,
    binding_revision_id TEXT NOT NULL REFERENCES molbio_ngs_global_binding_revisions(binding_revision_id),
    event_type TEXT NOT NULL,
    event_stream TEXT NOT NULL,
    stream_generation INTEGER NOT NULL CHECK(stream_generation > 0),
    source_generation INTEGER,
    payload_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256) = 64),
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','leased','acknowledged','retryable_error','conflict')),
    lease_owner TEXT,
    lease_token TEXT,
    lease_expires_at TEXT,
    next_retry_at TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0 CHECK(retry_count >= 0),
    last_error TEXT,
    acknowledgement_json TEXT,
    acknowledgement_sha256 TEXT CHECK(acknowledgement_sha256 IS NULL OR length(acknowledgement_sha256) = 64),
    conflict_json TEXT,
    conflict_sha256 TEXT CHECK(conflict_sha256 IS NULL OR length(conflict_sha256) = 64),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(global_domain_experiment_id, binding_revision_id, event_stream, stream_generation),
    CHECK((status = 'leased') = (lease_owner IS NOT NULL AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)),
    CHECK((acknowledgement_json IS NULL) = (acknowledgement_sha256 IS NULL)),
    CHECK((conflict_json IS NULL) = (conflict_sha256 IS NULL)),
    CHECK(status <> 'acknowledged' OR (acknowledgement_json IS NOT NULL AND conflict_json IS NULL)),
    CHECK(status <> 'conflict' OR (conflict_json IS NOT NULL AND acknowledgement_json IS NULL))
);
INSERT INTO molbio_ngs_outbox_events(
    id, global_domain_experiment_id, state_revision_id, binding_revision_id,
    event_type, event_stream, stream_generation, source_generation, payload_json,
    payload_sha256, status, lease_owner, lease_token, lease_expires_at,
    next_retry_at, retry_count, last_error, acknowledgement_json,
    acknowledgement_sha256, conflict_json, conflict_sha256, created_at, updated_at
)
SELECT id, global_domain_experiment_id, state_revision_id, binding_revision_id,
       event_type, event_stream, stream_generation, source_generation, payload_json,
       payload_sha256, status, lease_owner, lease_token, lease_expires_at,
       next_retry_at, retry_count, last_error, acknowledgement_json,
       acknowledgement_sha256, conflict_json, conflict_sha256, created_at, updated_at
  FROM molbio_ngs_outbox_events_v4_stage;
DROP TABLE molbio_ngs_outbox_events_v4_stage;
CREATE INDEX ix_molbio_ngs_outbox_status_created ON molbio_ngs_outbox_events(status, created_at);
CREATE UNIQUE INDEX ux_molbio_ngs_outbox_stream_generation
    ON molbio_ngs_outbox_events(global_domain_experiment_id, binding_revision_id, event_stream, stream_generation);
CREATE INDEX ix_molbio_ngs_outbox_delivery ON molbio_ngs_outbox_events(status, next_retry_at, created_at);
CREATE TRIGGER trg_molbio_ngs_outbox_digest_insert BEFORE INSERT ON molbio_ngs_outbox_events
WHEN NEW.payload_sha256 != sha256(NEW.payload_json)
BEGIN SELECT RAISE(ABORT, 'outbox event payload digest mismatch'); END;
CREATE TRIGGER trg_molbio_ngs_outbox_evidence_digest_insert BEFORE INSERT ON molbio_ngs_outbox_events
WHEN (NEW.acknowledgement_json IS NULL) != (NEW.acknowledgement_sha256 IS NULL)
  OR (NEW.acknowledgement_json IS NOT NULL AND NEW.acknowledgement_sha256 != sha256(NEW.acknowledgement_json))
  OR (NEW.conflict_json IS NULL) != (NEW.conflict_sha256 IS NULL)
  OR (NEW.conflict_json IS NOT NULL AND NEW.conflict_sha256 != sha256(NEW.conflict_json))
BEGIN SELECT RAISE(ABORT, 'outbox evidence digest mismatch'); END;
CREATE TRIGGER trg_molbio_ngs_outbox_evidence_digest_update BEFORE UPDATE ON molbio_ngs_outbox_events
WHEN (NEW.acknowledgement_json IS NULL) != (NEW.acknowledgement_sha256 IS NULL)
  OR (NEW.acknowledgement_json IS NOT NULL AND NEW.acknowledgement_sha256 != sha256(NEW.acknowledgement_json))
  OR (NEW.conflict_json IS NULL) != (NEW.conflict_sha256 IS NULL)
  OR (NEW.conflict_json IS NOT NULL AND NEW.conflict_sha256 != sha256(NEW.conflict_json))
BEGIN SELECT RAISE(ABORT, 'outbox evidence digest mismatch'); END;
CREATE TRIGGER trg_molbio_ngs_outbox_payload_immutable_update BEFORE UPDATE ON molbio_ngs_outbox_events
WHEN OLD.id IS NOT NEW.id OR OLD.global_domain_experiment_id IS NOT NEW.global_domain_experiment_id
  OR OLD.state_revision_id IS NOT NEW.state_revision_id OR OLD.binding_revision_id IS NOT NEW.binding_revision_id
  OR OLD.event_type IS NOT NEW.event_type OR OLD.event_stream IS NOT NEW.event_stream
  OR OLD.stream_generation IS NOT NEW.stream_generation OR OLD.source_generation IS NOT NEW.source_generation
  OR OLD.payload_json IS NOT NEW.payload_json OR OLD.payload_sha256 IS NOT NEW.payload_sha256
  OR OLD.created_at IS NOT NEW.created_at
BEGIN SELECT RAISE(ABORT, 'outbox event payload is immutable'); END;
CREATE TRIGGER trg_molbio_ngs_outbox_immutable_delete BEFORE DELETE ON molbio_ngs_outbox_events
BEGIN SELECT RAISE(ABORT, 'outbox event is immutable'); END;
CREATE TRIGGER trg_molbio_ngs_outbox_ordering_required_insert BEFORE INSERT ON molbio_ngs_outbox_events
WHEN NEW.binding_revision_id IS NULL OR NEW.event_stream IS NULL OR NEW.stream_generation IS NULL OR NEW.stream_generation < 1
BEGIN SELECT RAISE(ABORT, 'ordered outbox authority is required'); END;
CREATE TRIGGER trg_molbio_ngs_outbox_ordering_immutable
BEFORE UPDATE OF binding_revision_id, event_stream, stream_generation, source_generation ON molbio_ngs_outbox_events
BEGIN SELECT RAISE(ABORT, 'outbox ordering authority is immutable'); END;
CREATE TRIGGER trg_molbio_ngs_outbox_lease_fence
BEFORE UPDATE OF status, acknowledgement_json, acknowledgement_sha256, conflict_json, conflict_sha256 ON molbio_ngs_outbox_events
WHEN (NEW.status = 'leased' AND (NEW.lease_owner IS NULL OR NEW.lease_token IS NULL OR NEW.lease_expires_at IS NULL))
  OR (NEW.status <> 'leased' AND (NEW.lease_owner IS NOT NULL OR NEW.lease_token IS NOT NULL OR NEW.lease_expires_at IS NOT NULL))
  OR (NEW.status = 'acknowledged' AND (NEW.acknowledgement_json IS NULL OR NEW.acknowledgement_sha256 IS NULL OR NEW.conflict_json IS NOT NULL))
  OR (NEW.status = 'conflict' AND (NEW.conflict_json IS NULL OR NEW.conflict_sha256 IS NULL OR NEW.acknowledgement_json IS NOT NULL))
BEGIN SELECT RAISE(ABORT, 'invalid token-fenced outbox delivery state'); END;
CREATE TRIGGER trg_molbio_ngs_outbox_delivery_state_insert BEFORE INSERT ON molbio_ngs_outbox_events
WHEN (NEW.status = 'leased' AND (NEW.lease_owner IS NULL OR NEW.lease_token IS NULL OR NEW.lease_expires_at IS NULL))
  OR (NEW.status <> 'leased' AND (NEW.lease_owner IS NOT NULL OR NEW.lease_token IS NOT NULL OR NEW.lease_expires_at IS NOT NULL))
  OR (NEW.status = 'acknowledged' AND (NEW.acknowledgement_json IS NULL OR NEW.acknowledgement_sha256 IS NULL OR NEW.conflict_json IS NOT NULL))
  OR (NEW.status = 'conflict' AND (NEW.conflict_json IS NULL OR NEW.conflict_sha256 IS NULL OR NEW.acknowledgement_json IS NOT NULL))
BEGIN SELECT RAISE(ABORT, 'invalid outbox delivery state'); END;
'''

MIGRATION_V5_SQL = '''
DROP TRIGGER IF EXISTS trg_molbio_ngs_audit_digest_insert;
DROP TRIGGER IF EXISTS trg_molbio_ngs_evidence_digest_insert;
DROP TRIGGER IF EXISTS trg_molbio_ngs_member_receipt_digest_insert;
DROP TRIGGER IF EXISTS trg_molbio_ngs_outbox_digest_insert;
DROP TRIGGER IF EXISTS trg_molbio_ngs_sample_revision_digest_insert;
DROP TRIGGER IF EXISTS trg_molbio_ngs_state_revision_digest_insert;

DROP TRIGGER IF EXISTS trg_molbio_ngs_outbox_evidence_digest_insert;
CREATE TRIGGER trg_molbio_ngs_outbox_evidence_digest_insert BEFORE INSERT ON molbio_ngs_outbox_events
WHEN (NEW.acknowledgement_json IS NULL) != (NEW.acknowledgement_sha256 IS NULL)
  OR (NEW.conflict_json IS NULL) != (NEW.conflict_sha256 IS NULL)
BEGIN SELECT RAISE(ABORT, 'outbox evidence digest mismatch'); END;

DROP TRIGGER IF EXISTS trg_molbio_ngs_outbox_evidence_digest_update;
CREATE TRIGGER trg_molbio_ngs_outbox_evidence_digest_update BEFORE UPDATE ON molbio_ngs_outbox_events
WHEN (NEW.acknowledgement_json IS NULL) != (NEW.acknowledgement_sha256 IS NULL)
  OR (NEW.conflict_json IS NULL) != (NEW.conflict_sha256 IS NULL)
BEGIN SELECT RAISE(ABORT, 'outbox evidence digest mismatch'); END;

DROP TRIGGER IF EXISTS trg_molbio_ngs_reference_revision_digest_insert;
CREATE TRIGGER trg_molbio_ngs_reference_revision_digest_insert
BEFORE INSERT ON molbio_ngs_reference_revisions
WHEN json_valid(NEW.canonical_payload) != 1
  OR json_extract(NEW.canonical_payload, '$.canonical_fasta.sha256') IS NOT NEW.canonical_fasta_sha256
  OR json_extract(NEW.canonical_payload, '$.canonical_fasta.size_bytes') IS NOT NEW.canonical_fasta_size_bytes
  OR json_extract(NEW.canonical_payload, '$.contig_manifest_sha256') IS NOT NEW.contig_manifest_sha256
BEGIN
    SELECT RAISE(ABORT, 'reference revision authority mismatch');
END;

CREATE TABLE molbio_ngs_connector_acknowledgements__v5 (
    acknowledgement_id TEXT PRIMARY KEY NOT NULL,
    command_id TEXT NOT NULL UNIQUE,
    binding_revision_id TEXT NOT NULL REFERENCES molbio_ngs_global_binding_revisions(binding_revision_id),
    disposition TEXT NOT NULL CHECK(disposition IN ('applied','duplicate','retryable','conflicted','deferred_gap')),
    acknowledgement_json TEXT NOT NULL,
    acknowledgement_sha256 TEXT NOT NULL CHECK(length(acknowledgement_sha256) = 64),
    created_at TEXT NOT NULL
);
INSERT INTO molbio_ngs_connector_acknowledgements__v5
SELECT acknowledgement_id, command_id, binding_revision_id, disposition, acknowledgement_json, acknowledgement_sha256, created_at
  FROM molbio_ngs_connector_acknowledgements;
DROP TABLE molbio_ngs_connector_acknowledgements;
ALTER TABLE molbio_ngs_connector_acknowledgements__v5 RENAME TO molbio_ngs_connector_acknowledgements;
CREATE TRIGGER trg_molbio_ngs_connector_ack_immutable_delete BEFORE DELETE ON molbio_ngs_connector_acknowledgements
BEGIN SELECT RAISE(ABORT, 'connector acknowledgement is immutable'); END;
CREATE TRIGGER trg_molbio_ngs_connector_ack_immutable_update BEFORE UPDATE ON molbio_ngs_connector_acknowledgements
BEGIN SELECT RAISE(ABORT, 'connector acknowledgement is immutable'); END;

CREATE TABLE molbio_ngs_global_binding_revisions__v5 (
    binding_revision_id TEXT PRIMARY KEY NOT NULL,
    global_domain_experiment_id TEXT NOT NULL REFERENCES molbio_ngs_domain_states(global_domain_experiment_id) DEFERRABLE INITIALLY DEFERRED,
    revision_number INTEGER NOT NULL CHECK(revision_number > 0),
    supersedes_binding_revision_id TEXT REFERENCES molbio_ngs_global_binding_revisions(binding_revision_id),
    global_domain_experiment_revision_id TEXT NOT NULL,
    global_domain_experiment_revision_digest TEXT NOT NULL CHECK(length(global_domain_experiment_revision_digest) = 64),
    project_id TEXT NOT NULL, project_generation TEXT NOT NULL,
    project_digest TEXT NOT NULL CHECK(length(project_digest) = 64),
    project_receipt_id TEXT NOT NULL, project_reopen_destination TEXT NOT NULL,
    project_acknowledgement TEXT NOT NULL,
    global_experiment_id TEXT NOT NULL, global_experiment_generation TEXT NOT NULL,
    global_experiment_digest TEXT NOT NULL CHECK(length(global_experiment_digest) = 64),
    global_experiment_receipt_id TEXT NOT NULL,
    global_experiment_reopen_destination TEXT NOT NULL,
    global_experiment_acknowledgement TEXT NOT NULL,
    global_binding_receipt_id TEXT,
    global_binding_receipt_json TEXT,
    global_binding_receipt_sha256 TEXT,
    connector_command_id TEXT UNIQUE,
    binding_state TEXT NOT NULL CHECK(binding_state IN ('needs_reverification','acknowledged','stale','conflicted')),
    last_verified_at TEXT, last_error TEXT, created_at TEXT NOT NULL, updated_at TEXT,
    UNIQUE(global_domain_experiment_id, revision_number),
    CHECK((global_binding_receipt_id IS NULL AND global_binding_receipt_json IS NULL AND global_binding_receipt_sha256 IS NULL)
       OR (global_binding_receipt_id IS NOT NULL AND global_binding_receipt_json IS NOT NULL
           AND global_binding_receipt_sha256 IS NOT NULL))
);
INSERT INTO molbio_ngs_global_binding_revisions__v5
SELECT binding_revision_id, global_domain_experiment_id, revision_number, supersedes_binding_revision_id,
       global_domain_experiment_revision_id, global_domain_experiment_revision_digest,
       project_id, project_generation, project_digest, project_receipt_id, project_reopen_destination, project_acknowledgement,
       global_experiment_id, global_experiment_generation, global_experiment_digest, global_experiment_receipt_id, global_experiment_reopen_destination, global_experiment_acknowledgement,
       global_binding_receipt_id, global_binding_receipt_json, global_binding_receipt_sha256,
       connector_command_id, binding_state, last_verified_at, last_error, created_at, updated_at
  FROM molbio_ngs_global_binding_revisions;
DROP TABLE molbio_ngs_global_binding_revisions;
ALTER TABLE molbio_ngs_global_binding_revisions__v5 RENAME TO molbio_ngs_global_binding_revisions;
CREATE TRIGGER trg_molbio_ngs_binding_revision_delete_forbidden
BEFORE DELETE ON molbio_ngs_global_binding_revisions
BEGIN SELECT RAISE(ABORT, 'binding revisions are append-only'); END;
CREATE TRIGGER trg_molbio_ngs_binding_revision_immutable_update
BEFORE UPDATE OF binding_revision_id, global_domain_experiment_id, revision_number,
 supersedes_binding_revision_id, global_domain_experiment_revision_id,
 global_domain_experiment_revision_digest, project_id, project_generation, project_digest,
 project_receipt_id, project_reopen_destination, project_acknowledgement,
 global_experiment_id, global_experiment_generation, global_experiment_digest,
 global_experiment_receipt_id, global_experiment_reopen_destination,
 global_experiment_acknowledgement, global_binding_receipt_id,
 global_binding_receipt_json, global_binding_receipt_sha256, connector_command_id, created_at
ON molbio_ngs_global_binding_revisions
BEGIN SELECT RAISE(ABORT, 'binding revision authority is immutable'); END;
'''

MIGRATION_V6_SQL = r'''
DROP TRIGGER IF EXISTS trg_molbio_ngs_outbox_digest_insert;
DROP TRIGGER IF EXISTS trg_molbio_ngs_outbox_evidence_digest_insert;
DROP TRIGGER IF EXISTS trg_molbio_ngs_outbox_evidence_digest_update;
DROP TRIGGER IF EXISTS trg_molbio_ngs_outbox_payload_immutable_update;
DROP TRIGGER IF EXISTS trg_molbio_ngs_outbox_immutable_delete;
DROP TRIGGER IF EXISTS trg_molbio_ngs_outbox_ordering_required_insert;
DROP TRIGGER IF EXISTS trg_molbio_ngs_outbox_ordering_immutable;
DROP TRIGGER IF EXISTS trg_molbio_ngs_outbox_lease_fence;
DROP TRIGGER IF EXISTS trg_molbio_ngs_outbox_delivery_state_insert;
DROP TABLE IF EXISTS molbio_ngs_outbox_events;
DROP TABLE IF EXISTS molbio_ngs_outbox_streams;
DROP TRIGGER IF EXISTS trg_molbio_ngs_connector_ack_immutable_delete;
DROP TRIGGER IF EXISTS trg_molbio_ngs_connector_ack_immutable_update;
DROP TABLE IF EXISTS molbio_ngs_connector_acknowledgements;

DROP TRIGGER IF EXISTS trg_molbio_ngs_state_binding_required_insert;
DROP TRIGGER IF EXISTS trg_molbio_ngs_state_binding_required_update;
DROP TRIGGER IF EXISTS trg_molbio_ngs_domain_current_revision_validate_insert;
DROP TRIGGER IF EXISTS trg_molbio_ngs_domain_current_revision_validate_update;

CREATE TABLE molbio_ngs_domain_states__v6 (
    global_domain_experiment_id TEXT PRIMARY KEY,
    current_state_revision_id TEXT REFERENCES molbio_ngs_domain_state_revisions(id) ON DELETE RESTRICT,
    project_id TEXT NOT NULL,
    global_experiment_id TEXT NOT NULL,
    global_domain_experiment_revision_id TEXT NOT NULL,
    binding_receipt_id TEXT,
    binding_receipt_json TEXT,
    binding_receipt_sha256 TEXT CHECK(binding_receipt_sha256 IS NULL OR length(binding_receipt_sha256) = 64),
    head_generation INTEGER NOT NULL DEFAULT 0 CHECK (head_generation >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
INSERT INTO molbio_ngs_domain_states__v6(
    global_domain_experiment_id, current_state_revision_id,
    project_id, global_experiment_id, global_domain_experiment_revision_id,
    binding_receipt_id, binding_receipt_json, binding_receipt_sha256,
    head_generation, created_at, updated_at
)
SELECT s.global_domain_experiment_id, s.current_state_revision_id,
       COALESCE(b.project_id, ''),
       COALESCE(b.global_experiment_id, ''),
       COALESCE(b.global_domain_experiment_revision_id, ''),
       b.global_binding_receipt_id, b.global_binding_receipt_json, b.global_binding_receipt_sha256,
       s.head_generation, s.created_at, s.updated_at
  FROM molbio_ngs_domain_states AS s
  LEFT JOIN molbio_ngs_global_binding_revisions AS b
    ON b.binding_revision_id = s.current_binding_revision_id;
DROP TABLE molbio_ngs_domain_states;
ALTER TABLE molbio_ngs_domain_states__v6 RENAME TO molbio_ngs_domain_states;
CREATE INDEX ix_molbio_ngs_domain_states_project ON molbio_ngs_domain_states(project_id, created_at);

DROP TRIGGER IF EXISTS trg_molbio_ngs_state_revision_binding_required_insert;
DROP TRIGGER IF EXISTS trg_molbio_ngs_state_revision_binding_immutable;
DROP TRIGGER IF EXISTS trg_molbio_ngs_state_revision_immutable_update;
DROP TRIGGER IF EXISTS trg_molbio_ngs_state_revision_immutable_delete;

CREATE TABLE molbio_ngs_domain_state_revisions__v6 (
    id TEXT PRIMARY KEY,
    global_domain_experiment_id TEXT NOT NULL
        REFERENCES molbio_ngs_domain_states(global_domain_experiment_id) ON DELETE RESTRICT,
    global_domain_experiment_revision_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    global_experiment_id TEXT NOT NULL,
    binding_receipt_id TEXT,
    binding_receipt_json TEXT,
    binding_receipt_sha256 TEXT CHECK(binding_receipt_sha256 IS NULL OR length(binding_receipt_sha256) = 64),
    revision_number INTEGER NOT NULL CHECK(revision_number > 0),
    parent_revision_id TEXT REFERENCES molbio_ngs_domain_state_revisions(id) ON DELETE RESTRICT,
    schema_name TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    canonical_payload TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256) = 64),
    membership_graph_sha256 TEXT NOT NULL CHECK(length(membership_graph_sha256) = 64),
    created_at TEXT NOT NULL,
    created_by TEXT,
    UNIQUE(global_domain_experiment_id, revision_number),
    UNIQUE(global_domain_experiment_id, payload_sha256, membership_graph_sha256)
);
INSERT INTO molbio_ngs_domain_state_revisions__v6(
    id, global_domain_experiment_id, global_domain_experiment_revision_id,
    project_id, global_experiment_id,
    binding_receipt_id, binding_receipt_json, binding_receipt_sha256,
    revision_number, parent_revision_id, schema_name, schema_version,
    canonical_payload, payload_sha256, membership_graph_sha256, created_at, created_by
)
SELECT r.id, r.global_domain_experiment_id, r.global_domain_experiment_revision_id,
       COALESCE(b.project_id, ''),
       COALESCE(b.global_experiment_id, ''),
       b.global_binding_receipt_id, b.global_binding_receipt_json, b.global_binding_receipt_sha256,
       r.revision_number, r.parent_revision_id, r.schema_name, r.schema_version,
       r.canonical_payload, r.payload_sha256, r.membership_graph_sha256, r.created_at, r.created_by
  FROM molbio_ngs_domain_state_revisions AS r
  LEFT JOIN molbio_ngs_global_binding_revisions AS b
    ON b.binding_revision_id = r.binding_revision_id;
DROP TABLE molbio_ngs_domain_state_revisions;
ALTER TABLE molbio_ngs_domain_state_revisions__v6 RENAME TO molbio_ngs_domain_state_revisions;
CREATE INDEX ix_molbio_ngs_state_revisions_domain_created
    ON molbio_ngs_domain_state_revisions(global_domain_experiment_id, created_at);
CREATE UNIQUE INDEX uq_molbio_ngs_state_revision_domain_identity
    ON molbio_ngs_domain_state_revisions(global_domain_experiment_id, id);

DROP TRIGGER IF EXISTS trg_molbio_ngs_binding_revision_delete_forbidden;
DROP TRIGGER IF EXISTS trg_molbio_ngs_binding_revision_immutable_update;
DROP TABLE IF EXISTS molbio_ngs_global_binding_revisions;

CREATE TRIGGER trg_molbio_ngs_domain_current_revision_validate_insert
BEFORE INSERT ON molbio_ngs_domain_states
WHEN (NEW.current_state_revision_id IS NULL AND NEW.head_generation != 0)
  OR (NEW.current_state_revision_id IS NOT NULL AND NOT EXISTS (
      SELECT 1 FROM molbio_ngs_domain_state_revisions AS revision
       WHERE revision.id = NEW.current_state_revision_id
         AND revision.global_domain_experiment_id = NEW.global_domain_experiment_id
         AND revision.revision_number = NEW.head_generation
  ))
BEGIN
    SELECT RAISE(ABORT, 'domain state current revision authority mismatch');
END;

CREATE TRIGGER trg_molbio_ngs_domain_current_revision_validate_update
BEFORE UPDATE OF current_state_revision_id, head_generation, global_domain_experiment_id
ON molbio_ngs_domain_states
WHEN (NEW.current_state_revision_id IS NULL AND NEW.head_generation != 0)
  OR (NEW.current_state_revision_id IS NOT NULL AND NOT EXISTS (
      SELECT 1 FROM molbio_ngs_domain_state_revisions AS revision
       WHERE revision.id = NEW.current_state_revision_id
         AND revision.global_domain_experiment_id = NEW.global_domain_experiment_id
         AND revision.revision_number = NEW.head_generation
  ))
BEGIN
    SELECT RAISE(ABORT, 'domain state current revision authority mismatch');
END;

CREATE TRIGGER trg_molbio_ngs_state_revision_immutable_update
BEFORE UPDATE ON molbio_ngs_domain_state_revisions
BEGIN
    SELECT RAISE(ABORT, 'state revision is immutable');
END;

CREATE TRIGGER trg_molbio_ngs_state_revision_immutable_delete
BEFORE DELETE ON molbio_ngs_domain_state_revisions
BEGIN
    SELECT RAISE(ABORT, 'state revision is immutable');
END;
'''


def migration_checksum() -> str:
    return hashlib.sha256(MIGRATION_SQL.encode("utf-8")).hexdigest()


def migration_v2_checksum() -> str:
    return hashlib.sha256(MIGRATION_V2_SQL.encode("utf-8")).hexdigest()


def migration_v3_checksum() -> str:
    return hashlib.sha256(MIGRATION_V3_SQL.encode("utf-8")).hexdigest()


def migration_v4_checksum() -> str:
    return hashlib.sha256(
        (MIGRATION_V4_SQL + MIGRATION_V4_FINALIZE_SQL).encode("utf-8")
    ).hexdigest()


def migration_v5_checksum() -> str:
    return hashlib.sha256(MIGRATION_V5_SQL.encode("utf-8")).hexdigest()


def migration_v6_checksum() -> str:
    return hashlib.sha256(MIGRATION_V6_SQL.encode("utf-8")).hexdigest()


def _migration_registry() -> list[tuple[int, str, str, str, str]]:
    """Return ordered immutable migrations as version, name, checksum, description, SQL."""
    return [
        (
            MIGRATION_VERSION,
            MIGRATION_NAME,
            migration_checksum(),
            "Global-keyed MolBio/NGS scientific state foundation",
            MIGRATION_SQL,
        ),
        (
            MIGRATION_V2_VERSION,
            MIGRATION_V2_NAME,
            migration_v2_checksum(),
            "Stable sample revisions and managed immutable NGS references",
            MIGRATION_V2_SQL,
        ),
        (
            MIGRATION_V3_VERSION,
            MIGRATION_V3_NAME,
            migration_v3_checksum(),
            "Immutable exact NGS evidence assessments and typed receipts",
            MIGRATION_V3_SQL,
        ),
        (
            MIGRATION_V4_VERSION,
            MIGRATION_V4_NAME,
            migration_v4_checksum(),
            "Append-only binding revisions and ordered token-fenced outbox authority",
            MIGRATION_V4_SQL + MIGRATION_V4_FINALIZE_SQL,
        ),
        (
            MIGRATION_V5_VERSION,
            MIGRATION_V5_NAME,
            migration_v5_checksum(),
            "Remove Python hash UDF calls from MolBio/NGS SQLite constraints and triggers",
            MIGRATION_V5_SQL,
        ),
        (
            MIGRATION_V6_VERSION,
            MIGRATION_V6_NAME,
            migration_v6_checksum(),
            "Retire NGS connector outbox/ack/binding-revision tables (R17)",
            MIGRATION_V6_SQL,
        ),
    ]


def _expected_ledger_rows() -> list[tuple[int, str, str]]:
    return [(version, name, checksum) for version, name, checksum, _, _ in _migration_registry()]


def _legacy_binding_revision_id(row: sqlite3.Row | tuple[object, ...]) -> str:
    seed = (
        "bms:molbio-ngs:legacy-binding-v1:"
        + ":".join(str(value) for value in (row[0], row[1], row[2], row[5], row[11]))
    )
    return str(uuid.uuid5(uuid.NAMESPACE_URL, seed))


def _legacy_event_authority(
    connection: sqlite3.Connection, domain_id: str, event_type: str, payload: dict[str, object]
) -> tuple[str, int | None]:
    expected_schemas = {
        "molbio_ngs.domain_state.initialized": "bms.molbio-ngs.domain-state-initialized.v1",
        "molbio_ngs.domain_state.revision_saved": "bms.molbio-ngs.domain-state-revision-saved.v1",
        "molbio_ngs.sample.created": "bms.molbio-ngs.sample-created.v1",
        "molbio_ngs.sample.revision_saved": "bms.molbio-ngs.sample-revision-saved.v1",
        "molbio_ngs.reference.created": "bms.molbio-ngs.reference-created.v1",
        "molbio_ngs.reference.revision_saved": "bms.molbio-ngs.reference-revision-saved.v1",
        "molbio_ngs.reference.archived": "bms.molbio-ngs.reference-archived.v1",
        "molbio_ngs.instrument_run_evidence.attached": "bms.molbio-ngs.instrument-run-evidence-attached.v1",
        "molbio_ngs.evidence.assessed": "bms.molbio-ngs.evidence-assessed.v1",
    }
    if payload.get("schema") != expected_schemas.get(event_type):
        raise sqlite3.IntegrityError(f"v4_event_attestation_error:event_schema:{event_type}")

    def required_text(name: str) -> str:
        value = payload.get(name)
        if not isinstance(value, str) or not value:
            raise sqlite3.IntegrityError(f"v4_event_attestation_error:{event_type}:{name}")
        return value

    if event_type == "molbio_ngs.domain_state.initialized":
        binding = connection.execute(
            "SELECT global_domain_experiment_revision_id, global_domain_experiment_revision_digest, project_id, project_generation, project_digest, global_experiment_id, global_experiment_generation, global_experiment_digest FROM molbio_ngs_global_bindings WHERE global_domain_experiment_id=?",
            (domain_id,),
        ).fetchone()
        expected = (
            payload.get("global_domain_experiment_revision_id"),
            payload.get("global_domain_experiment_revision_digest"),
            payload.get("project_id"), str(payload.get("project_generation")),
            payload.get("project_digest"), payload.get("global_experiment_id"),
            str(payload.get("global_experiment_generation")), payload.get("global_experiment_digest"),
        )
        if binding is None or tuple(str(value) for value in binding) != tuple(str(value) for value in expected):
            raise sqlite3.IntegrityError("v4_event_attestation_error:initialization_binding")
        return "binding", 0
    if event_type == "molbio_ngs.domain_state.revision_saved":
        revision_id = required_text("state_revision_id")
        row = connection.execute(
            "SELECT revision_number, payload_sha256, membership_graph_sha256 FROM molbio_ngs_domain_state_revisions WHERE id=? AND global_domain_experiment_id=?",
            (revision_id, domain_id),
        ).fetchone()
        if row is None or payload.get("state_revision_number") != row[0] or payload.get("payload_sha256") != row[1] or payload.get("membership_graph_sha256") != row[2]:
            raise sqlite3.IntegrityError("v4_event_attestation_error:state_revision")
        return "state", int(row[0])
    if event_type in {"molbio_ngs.sample.created", "molbio_ngs.sample.revision_saved"}:
        sample_id = required_text("sample_id")
        revision_id = required_text("sample_revision_id")
        row = connection.execute(
            "SELECT revision_number, payload_sha256 FROM molbio_ngs_sample_revisions WHERE id=? AND sample_id=? AND global_domain_experiment_id=?",
            (revision_id, sample_id, domain_id),
        ).fetchone()
        if row is None or payload.get("sample_revision_number") != row[0] or payload.get("payload_sha256") != row[1]:
            raise sqlite3.IntegrityError("v4_event_attestation_error:sample_revision")
        return f"sample:{sample_id}", int(row[0])
    if event_type in {"molbio_ngs.reference.created", "molbio_ngs.reference.revision_saved"}:
        reference_id = required_text("reference_id")
        revision_id = required_text("reference_revision_id")
        row = connection.execute(
            "SELECT revision_number, canonical_fasta_sha256 FROM molbio_ngs_reference_revisions WHERE id=? AND reference_id=? AND global_domain_experiment_id=?",
            (revision_id, reference_id, domain_id),
        ).fetchone()
        if row is None or payload.get("reference_revision_number") != row[0] or payload.get("canonical_fasta_sha256") != row[1]:
            raise sqlite3.IntegrityError("v4_event_attestation_error:reference_revision")
        return f"reference:{reference_id}", int(row[0])
    if event_type == "molbio_ngs.reference.archived":
        reference_id = required_text("reference_id")
        row = connection.execute(
            "SELECT head_generation, archived_at FROM molbio_ngs_reference_resources WHERE id=? AND global_domain_experiment_id=?",
            (reference_id, domain_id),
        ).fetchone()
        if row is None or payload.get("head_generation") != row[0] or payload.get("archived_at") != row[1]:
            raise sqlite3.IntegrityError("v4_event_attestation_error:reference_archive")
        return f"reference:{reference_id}", int(row[0])
    if event_type == "molbio_ngs.instrument_run_evidence.attached":
        run_id = required_text("run_id")
        receipt_id = required_text("receipt_id")
        row = connection.execute(
            "SELECT entity_kind, entity_id, source_generation_or_revision, content_digest FROM molbio_ngs_member_receipts WHERE receipt_id=?",
            (receipt_id,),
        ).fetchone()
        observed = payload.get("observed_generation")
        if row is None or row[0] != "ont_instrument_run" or row[1] != run_id or str(row[2]) != str(observed) or row[3] != payload.get("observation_sha256"):
            raise sqlite3.IntegrityError("v4_event_attestation_error:instrument_evidence")
        return f"member:ont_instrument_run:{run_id}", int(observed)
    if event_type == "molbio_ngs.evidence.assessed":
        evidence_id = required_text("evidence_id")
        row = connection.execute(
            "SELECT wrapper_sha256, scientific_assessment FROM molbio_ngs_evidence_assessments WHERE evidence_id=? AND global_domain_experiment_id=?",
            (evidence_id, domain_id),
        ).fetchone()
        if row is None or row[0] != payload.get("wrapper_sha256") or row[1] != payload.get("scientific_assessment"):
            raise sqlite3.IntegrityError("v4_event_attestation_error:evidence")
        return f"evidence:{evidence_id}", None
    raise sqlite3.IntegrityError(f"v4_event_attestation_error:unknown_event_type:{event_type}")


def _v4_upgrade_plan(connection: sqlite3.Connection) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    bindings = connection.execute(
        "SELECT global_domain_experiment_id, global_domain_experiment_revision_id, global_domain_experiment_revision_digest, project_id, project_generation, project_digest, project_receipt_id, project_reopen_destination, project_acknowledgement, global_experiment_id, global_experiment_generation, global_experiment_digest, global_experiment_receipt_id, global_experiment_reopen_destination, global_experiment_acknowledgement, last_verified_at, last_error, created_at, updated_at FROM molbio_ngs_global_bindings ORDER BY global_domain_experiment_id"
    ).fetchall()
    binding_plan = [( _legacy_binding_revision_id(row), *row) for row in bindings]
    binding_by_domain = {str(row[1]): str(row[0]) for row in binding_plan}
    events = connection.execute(
        "SELECT id, global_domain_experiment_id, event_type, payload_json, payload_sha256, status, lease_owner, lease_token, lease_expires_at, next_retry_at, retry_count, last_error, acknowledgement_json, acknowledgement_sha256, conflict_json, conflict_sha256, created_at FROM molbio_ngs_outbox_events ORDER BY created_at, id"
    ).fetchall()
    counters: dict[tuple[str, str, str], int] = {}
    event_plan: list[tuple[object, ...]] = []
    for row in events:
        if row[5] != "pending" or any(row[index] is not None for index in (6, 7, 8, 9, 11, 12, 13, 14, 15)) or row[10] != 0:
            raise sqlite3.IntegrityError("untrusted_legacy_delivery_state")
        try:
            payload = json.loads(str(row[3]))
        except json.JSONDecodeError as exc:
            raise sqlite3.IntegrityError("v4_event_attestation_error:invalid_json") from exc
        if not isinstance(payload, dict) or hashlib.sha256(str(row[3]).encode("utf-8")).hexdigest() != row[4]:
            raise sqlite3.IntegrityError("v4_event_attestation_error:payload_digest")
        domain_id = str(row[1])
        binding_id = binding_by_domain.get(domain_id)
        if binding_id is None:
            raise sqlite3.IntegrityError("v4_event_attestation_error:missing_binding")
        stream, source_generation = _legacy_event_authority(connection, domain_id, str(row[2]), payload)
        key = (domain_id, binding_id, stream)
        generation = counters.get(key, 0) + 1
        counters[key] = generation
        event_plan.append((str(row[0]), binding_id, stream, generation, source_generation))
    return binding_plan, event_plan


def _execute_transactional_script(connection: sqlite3.Connection, script: str) -> None:
    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            sql = statement.strip()
            statement = ""
            if sql:
                connection.execute(sql)
    if statement.strip():
        raise sqlite3.IntegrityError("incomplete migration SQL statement")


def _materialize_v4_upgrade(
    connection: sqlite3.Connection,
    bindings: list[tuple[object, ...]],
    events: list[tuple[object, ...]],
) -> None:
    _execute_transactional_script(connection, MIGRATION_V4_SQL)
    for item in bindings:
        binding_id, domain_id, domain_revision_id, domain_digest, project_id, project_generation, project_digest, project_receipt_id, project_reopen, project_ack, global_id, global_generation, global_digest, global_receipt_id, global_reopen, global_ack, last_verified, last_error, created_at, updated_at = item
        connection.execute(
            "INSERT INTO molbio_ngs_global_binding_revisions(binding_revision_id, global_domain_experiment_id, revision_number, supersedes_binding_revision_id, global_domain_experiment_revision_id, global_domain_experiment_revision_digest, project_id, project_generation, project_digest, project_receipt_id, project_reopen_destination, project_acknowledgement, global_experiment_id, global_experiment_generation, global_experiment_digest, global_experiment_receipt_id, global_experiment_reopen_destination, global_experiment_acknowledgement, global_binding_receipt_id, global_binding_receipt_json, global_binding_receipt_sha256, connector_command_id, binding_state, last_verified_at, last_error, created_at, updated_at) VALUES (?,?,1,NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,NULL,NULL,'needs_reverification',?,?,?,?)",
            (binding_id, domain_id, domain_revision_id, domain_digest, project_id, project_generation, project_digest, project_receipt_id, project_reopen, project_ack, global_id, global_generation, global_digest, global_receipt_id, global_reopen, global_ack, last_verified, last_error, created_at, updated_at),
        )
        connection.execute("UPDATE molbio_ngs_domain_states SET current_binding_revision_id=? WHERE global_domain_experiment_id=?", (binding_id, domain_id))
        connection.execute("UPDATE molbio_ngs_domain_state_revisions SET binding_revision_id=? WHERE global_domain_experiment_id=?", (binding_id, domain_id))
    for event_id, binding_id, stream, generation, source_generation in events:
        connection.execute("UPDATE molbio_ngs_outbox_events SET binding_revision_id=?, event_stream=?, stream_generation=?, source_generation=? WHERE id=?", (binding_id, stream, generation, source_generation, event_id))
    connection.execute(
        "INSERT INTO molbio_ngs_outbox_streams(global_domain_experiment_id, binding_revision_id, event_stream, next_stream_generation, updated_at) SELECT global_domain_experiment_id, binding_revision_id, event_stream, max(stream_generation)+1, max(updated_at) FROM molbio_ngs_outbox_events GROUP BY global_domain_experiment_id, binding_revision_id, event_stream"
    )
    _execute_transactional_script(connection, MIGRATION_V4_FINALIZE_SQL)


def _v4_materialized_mapping(connection: sqlite3.Connection) -> bytes:
    mapping = {
        "bindings": connection.execute(
            "SELECT global_domain_experiment_id, binding_revision_id, revision_number, binding_state FROM molbio_ngs_global_binding_revisions ORDER BY global_domain_experiment_id, revision_number"
        ).fetchall(),
        "events": connection.execute(
            "SELECT id, global_domain_experiment_id, binding_revision_id, event_stream, stream_generation, source_generation FROM molbio_ngs_outbox_events ORDER BY id"
        ).fetchall(),
        "streams": connection.execute(
            "SELECT global_domain_experiment_id, binding_revision_id, event_stream, next_stream_generation FROM molbio_ngs_outbox_streams ORDER BY global_domain_experiment_id, binding_revision_id, event_stream"
        ).fetchall(),
    }
    return json.dumps(mapping, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _v4_rolled_back_dry_run(connection: sqlite3.Connection) -> bytes:
    connection.execute("BEGIN IMMEDIATE")
    try:
        bindings, events = _v4_upgrade_plan(connection)
        _materialize_v4_upgrade(connection, bindings, events)
        return _v4_materialized_mapping(connection)
    finally:
        connection.rollback()


def _apply_v4_upgrade(connection: sqlite3.Connection) -> None:
    first = _v4_rolled_back_dry_run(connection)
    second = _v4_rolled_back_dry_run(connection)
    if first != second:
        raise sqlite3.IntegrityError("v4_nondeterministic_rolled_back_mapping")
    try:
        connection.execute("BEGIN IMMEDIATE")
        bindings, events = _v4_upgrade_plan(connection)
        _materialize_v4_upgrade(connection, bindings, events)
        if _v4_materialized_mapping(connection) != first:
            raise sqlite3.IntegrityError("v4_committing_mapping_diverged_from_dry_run")
        checksum = migration_v4_checksum()
        connection.execute(
            "INSERT INTO molbio_ngs_schema_migrations(version,name,checksum,description,applied_at) VALUES (?,?,?,?,?)",
            (MIGRATION_V4_VERSION, MIGRATION_V4_NAME, checksum, "Append-only binding revisions and ordered token-fenced outbox authority", datetime.now(timezone.utc).isoformat()),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _connect(
    path: Path,
    *,
    read_only: bool = False,
    register_sha256: bool = False,
) -> sqlite3.Connection:
    if read_only:
        connection = sqlite3.connect(
            f"file:{quote(str(path), safe=chr(47))}?mode=ro", uri=True, timeout=30
        )
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, timeout=30)
    if register_sha256:
        register_sqlite_sha256(connection)
    connection.execute("PRAGMA foreign_keys=ON")
    if not read_only:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=FULL")
    connection.execute("PRAGMA busy_timeout=30000")
    return connection


_REQUIRED_SCHEMA_COLUMNS: dict[str, set[str]] = {
    "molbio_ngs_schema_migrations": {"version", "name", "checksum", "description", "applied_at"},
    "molbio_ngs_domain_states": {
        "global_domain_experiment_id", "current_state_revision_id", "project_id",
        "global_experiment_id", "global_domain_experiment_revision_id", "binding_receipt_id",
        "binding_receipt_json", "binding_receipt_sha256", "head_generation",
        "created_at", "updated_at",
    },
    "molbio_ngs_domain_state_revisions": {
        "id", "global_domain_experiment_id", "global_domain_experiment_revision_id",
        "project_id", "global_experiment_id", "binding_receipt_id",
        "binding_receipt_json", "binding_receipt_sha256", "revision_number",
        "parent_revision_id", "schema_name", "schema_version", "canonical_payload",
        "payload_sha256", "membership_graph_sha256", "created_at", "created_by",
    },
    "molbio_ngs_member_receipts": {
        "receipt_id", "source_store_id", "entity_kind", "entity_id",
        "source_generation_or_revision", "content_digest", "schema_name",
        "schema_version", "availability", "reopen_destination", "canonical_receipt",
        "receipt_sha256", "created_at",
    },
    "molbio_ngs_domain_state_members": {
        "state_revision_id", "receipt_id", "role", "ordinal",
        "sample_revision_id", "created_at",
    },
    "molbio_ngs_idempotency_claims": {
        "scope", "idempotency_key", "status", "request_sha256",
        "result_resource_id", "response_json", "created_at", "completed_at",
    },
    "molbio_ngs_audit_events": {
        "id", "global_domain_experiment_id", "resource_id", "event_type",
        "generation", "payload_json", "payload_sha256", "created_at", "created_by",
    },
    "molbio_ngs_samples": {
        "id", "global_domain_experiment_id", "current_revision_id",
        "head_generation", "archived_at", "created_at", "updated_at",
    },
    "molbio_ngs_sample_revisions": {
        "id", "sample_id", "global_domain_experiment_id", "revision_number",
        "parent_revision_id", "schema_name", "schema_version", "canonical_payload",
        "payload_sha256", "created_at", "created_by",
    },
    "molbio_ngs_reference_artifacts": {
        "id", "reference_id", "managed_relative_path", "media_type",
        "sha256", "size_bytes", "created_at",
    },
    "molbio_ngs_reference_resources": {
        "id", "global_domain_experiment_id", "name", "current_revision_id",
        "head_generation", "archived_at", "created_at", "updated_at",
    },
    "molbio_ngs_reference_revisions": {
        "id", "reference_id", "global_domain_experiment_id", "revision_number",
        "parent_revision_id", "artifact_id", "schema_name", "schema_version",
        "canonical_payload", "payload_sha256", "canonical_fasta_sha256",
        "canonical_fasta_size_bytes", "contig_manifest_sha256",
        "normalized_sequence_sha256", "molecule_type", "topology",
        "coordinate_contract", "source_provenance", "created_at", "created_by",
    },
    "molbio_ngs_evidence_assessments": {
        "evidence_id", "global_domain_experiment_id", "state_revision_id",
        "sample_revision_id", "ngs_job_receipt_id", "ngs_result_manifest_receipt_id",
        "ngs_reference_revision_receipt_id", "ont_instrument_run_receipt_id",
        "molecular_revision_receipt_id", "ngs_comparison_panel_receipt_id",
        "assessment_rule_id", "requested_assessment", "scientific_assessment",
        "job_lifecycle_state", "manifest_integrity", "raw_manifest_sha256",
        "notes", "canonical_wrapper", "wrapper_sha256", "created_at", "created_by",
    },
}

_REQUIRED_INDEXES: set[str] = {
    "ix_molbio_ngs_audit_domain_created",
    "ix_molbio_ngs_domain_states_project",
    "ix_molbio_ngs_evidence_domain_created",
    "ix_molbio_ngs_evidence_sample_revision",
    "ix_molbio_ngs_evidence_state_revision",
    "ix_molbio_ngs_member_receipts_source_identity",
    "ix_molbio_ngs_reference_resources_domain_created",
    "ix_molbio_ngs_reference_revisions_resource_created",
    "ix_molbio_ngs_sample_revisions_sample_created",
    "ix_molbio_ngs_samples_domain_created",
    "ix_molbio_ngs_state_members_identity",
    "ix_molbio_ngs_state_revisions_domain_created",
    "uq_molbio_ngs_sample_revision_domain_identity",
    "uq_molbio_ngs_state_revision_domain_identity",
}


def _authority_coherence_errors(connection: sqlite3.Connection) -> list[dict[str, object]]:
    checks = (
        (
            "domain_state_binding_identity",
            """
            SELECT state.global_domain_experiment_id, state.project_id, state.global_experiment_id
              FROM molbio_ngs_domain_states AS state
             WHERE state.project_id = '' OR state.global_experiment_id = ''
                OR state.global_domain_experiment_revision_id = ''
             ORDER BY state.global_domain_experiment_id
            """,
        ),
        (
            "domain_state_current_revision",
            """
            SELECT state.global_domain_experiment_id, state.current_state_revision_id,
                   state.head_generation
              FROM molbio_ngs_domain_states AS state
              LEFT JOIN molbio_ngs_domain_state_revisions AS revision
                ON revision.id = state.current_state_revision_id
               AND revision.global_domain_experiment_id = state.global_domain_experiment_id
               AND revision.revision_number = state.head_generation
             WHERE (state.current_state_revision_id IS NULL AND state.head_generation != 0)
                OR (state.current_state_revision_id IS NOT NULL AND revision.id IS NULL)
             ORDER BY state.global_domain_experiment_id
            """,
        ),
        (
            "sample_current_revision",
            """
            SELECT sample.id, sample.current_revision_id, sample.head_generation
              FROM molbio_ngs_samples AS sample
              LEFT JOIN molbio_ngs_sample_revisions AS revision
                ON revision.id = sample.current_revision_id
               AND revision.sample_id = sample.id
               AND revision.global_domain_experiment_id = sample.global_domain_experiment_id
               AND revision.revision_number = sample.head_generation
             WHERE (sample.current_revision_id IS NULL AND sample.head_generation != 0)
                OR (sample.current_revision_id IS NOT NULL AND revision.id IS NULL)
             ORDER BY sample.id
            """,
        ),
        (
            "reference_current_revision",
            """
            SELECT resource.id, resource.current_revision_id, resource.head_generation
              FROM molbio_ngs_reference_resources AS resource
              LEFT JOIN molbio_ngs_reference_revisions AS revision
                ON revision.id = resource.current_revision_id
               AND revision.reference_id = resource.id
               AND revision.global_domain_experiment_id = resource.global_domain_experiment_id
               AND revision.revision_number = resource.head_generation
             WHERE (resource.current_revision_id IS NULL AND resource.head_generation != 0)
                OR (resource.current_revision_id IS NOT NULL AND revision.id IS NULL)
             ORDER BY resource.id
            """,
        ),
    )
    errors: list[dict[str, object]] = []
    for check, sql in checks:
        try:
            rows = connection.execute(sql).fetchall()
        except sqlite3.Error as exc:
            errors.append({"check": check, "error": f"{exc.__class__.__name__}: {exc}"})
            continue
        errors.extend({"check": check, "row": list(row)} for row in rows)
    return errors


def _managed_artifact_inventory(connection: sqlite3.Connection) -> list[dict[str, object]]:
    return [
        {
            "artifact_id": str(artifact_id),
            "managed_relative_path": str(relative),
            "size_bytes": int(size_bytes),
            "sha256": str(sha256),
        }
        for artifact_id, relative, size_bytes, sha256 in connection.execute(
            """
            SELECT id, managed_relative_path, size_bytes, sha256
              FROM molbio_ngs_reference_artifacts
             ORDER BY id
            """
        )
    ]


def _validate_managed_relative_path(value: object) -> Path:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError("managed reference artifact path is not canonical and relative")
    relative = Path(value)
    if (
        relative.is_absolute()
        or relative.as_posix() != value
        or any(part in {"", ".", ".."} for part in relative.parts)
    ):
        raise ValueError("managed reference artifact path is not canonical and relative")
    return relative


def _artifact_errors(
    connection: sqlite3.Connection, artifact_root: Path | None = None
) -> list[dict[str, object]]:
    try:
        inventory = _managed_artifact_inventory(connection)
    except sqlite3.Error as exc:
        return [{"error": f"{exc.__class__.__name__}: {exc}"}]
    root = (artifact_root or get_molbio_ngs_reference_root()).expanduser().absolute()
    errors: list[dict[str, object]] = []
    for item in inventory:
        try:
            relative = _validate_managed_relative_path(item["managed_relative_path"])
            candidate = root / relative
            _assert_regular_file(candidate)
            size = os.lstat(candidate).st_size
            if size != item["size_bytes"]:
                raise ValueError(
                    f"size mismatch: expected {item['size_bytes']}, observed {size}"
                )
            digest = _sha256_file(candidate)
            if digest != item["sha256"]:
                raise ValueError(
                    f"digest mismatch: expected {item['sha256']}, observed {digest}"
                )
        except (OSError, ValueError) as exc:
            errors.append(
                {
                    "artifact_id": item["artifact_id"],
                    "managed_relative_path": item["managed_relative_path"],
                    "error": str(exc),
                }
            )
    return errors


def attest_schema(
    connection: sqlite3.Connection,
    *,
    artifact_root: Path | None = None,
    verify_data: bool = True,
    verify_definitions: bool = True,
) -> dict[str, object]:
    """Attest MolBio/NGS schema via portable table/column/index and ledger checks."""
    from services.sqlite_schema_attestation import verify_portable_schema

    if verify_definitions:
        schema_check = verify_portable_schema(
            connection,
            required_tables=_REQUIRED_SCHEMA_COLUMNS,
            required_indexes=_REQUIRED_INDEXES,
            check_unexpected_tables=True,
        )
        missing_objects: list[dict[str, object]] | None = [
            {"type": "table", "name": table, "table": table}
            for table in schema_check["missing_tables"]
        ] + [
            {"type": "column", "name": col, "table": table}
            for table, cols in sorted(schema_check["missing_columns"].items())
            for col in cols
        ] + [
            {"type": "index", "name": idx, "table": ""}
            for idx in schema_check["missing_indexes"]
        ]
        extra_objects: list[dict[str, object]] | None = [
            {"type": "table", "name": table, "table": table}
            for table in schema_check["unexpected_tables"]
        ]
        changed_objects: list[dict[str, object]] | None = []
    else:
        missing_objects = extra_objects = changed_objects = None
    try:
        ledger_rows = connection.execute(
            "SELECT version, name, checksum FROM molbio_ngs_schema_migrations ORDER BY version"
        ).fetchall()
    except sqlite3.Error as exc:
        ledger_rows = []
        ledger_error = f"{exc.__class__.__name__}: {exc}"
    else:
        ledger_error = None
    expected_ledger = _expected_ledger_rows()
    foreign_key_errors = (
        [list(row) for row in connection.execute("PRAGMA foreign_key_check")]
        if verify_data else None
    )
    authority_coherence_errors = _authority_coherence_errors(connection) if verify_data else None
    artifact_errors = _artifact_errors(connection, artifact_root) if verify_data else None
    ledger_matches = ledger_rows == expected_ledger and ledger_error is None
    return {
        "ok": not (
            missing_objects
            or extra_objects
            or changed_objects
            or foreign_key_errors
            or authority_coherence_errors
            or artifact_errors
            or not ledger_matches
        ),
        "data_integrity_checked": verify_data,
        "definitions_checked": verify_definitions,
        "expected_migration_ledger": [list(row) for row in expected_ledger],
        "actual_migration_ledger": [list(row) for row in ledger_rows],
        "migration_ledger_error": ledger_error,
        "missing_objects": missing_objects,
        "extra_objects": extra_objects,
        "changed_objects": changed_objects,
        "foreign_key_errors": foreign_key_errors,
        "authority_coherence_errors": authority_coherence_errors,
        "artifact_errors": artifact_errors,
    }


def _apply_v5_upgrade(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA foreign_keys=OFF")
    try:
        connection.execute("BEGIN IMMEDIATE")
        _execute_transactional_script(connection, MIGRATION_V5_SQL)
        connection.execute(
            "INSERT INTO molbio_ngs_schema_migrations(version,name,checksum,description,applied_at) VALUES (?,?,?,?,?)",
            (
                MIGRATION_V5_VERSION,
                MIGRATION_V5_NAME,
                migration_v5_checksum(),
                "Remove Python hash UDF calls from MolBio/NGS SQLite constraints and triggers",
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.execute("PRAGMA foreign_keys=ON")


def _apply_v6_upgrade(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA foreign_keys=OFF")
    try:
        connection.execute("BEGIN IMMEDIATE")
        _execute_transactional_script(connection, MIGRATION_V6_SQL)
        connection.execute(
            "INSERT INTO molbio_ngs_schema_migrations(version,name,checksum,description,applied_at) VALUES (?,?,?,?,?)",
            (
                MIGRATION_V6_VERSION,
                MIGRATION_V6_NAME,
                migration_v6_checksum(),
                "Retire NGS connector outbox/ack/binding-revision tables (R17)",
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.execute("PRAGMA foreign_keys=ON")


def run_all(db_path: str | Path, *, verify_data: bool = True) -> None:
    """Migrate and attest; schema-only reopen still fully audits actual upgrades."""
    path = Path(db_path).expanduser().resolve()
    connection = _connect(path)
    try:
        connection.execute(LEDGER_SQL)
        rows = connection.execute(
            "SELECT version, name, checksum FROM molbio_ngs_schema_migrations ORDER BY version"
        ).fetchall()
        registry = _migration_registry()
        expected_rows = _expected_ledger_rows()
        if rows != expected_rows[: len(rows)]:
            raise RuntimeError(f"MolBio/NGS migration ledger mismatch: {rows!r}")
        migrated = rows != expected_rows
        if migrated and len(rows) < MIGRATION_V5_VERSION:
            register_sqlite_sha256(connection)
        for version, name, checksum, description, migration_sql in registry[len(rows) :]:
            if version == MIGRATION_V4_VERSION:
                _apply_v4_upgrade(connection)
                continue
            if version == MIGRATION_V5_VERSION:
                _apply_v5_upgrade(connection)
                continue
            if version == MIGRATION_V6_VERSION:
                _apply_v6_upgrade(connection)
                continue
            applied_at = datetime.now(timezone.utc).isoformat()
            connection.executescript(
                "BEGIN IMMEDIATE;\n"
                + migration_sql
                + "\nINSERT INTO molbio_ngs_schema_migrations("
                "version, name, checksum, description, applied_at) VALUES ("
                f"{version}, {_sql_literal(name)}, {_sql_literal(checksum)}, "
                f"{_sql_literal(description)}, {_sql_literal(applied_at)});\nCOMMIT;"
            )
        rows = connection.execute(
            "SELECT version, name, checksum FROM molbio_ngs_schema_migrations ORDER BY version"
        ).fetchall()
        if rows != expected_rows:
            raise RuntimeError(f"MolBio/NGS migration ledger mismatch: {rows!r}")
        attestation = attest_schema(
            connection,
            verify_data=verify_data or migrated,
            verify_definitions=True,
        )
        if not attestation["ok"]:
            raise sqlite3.IntegrityError(f"MolBio/NGS schema attestation failed: {attestation!r}")
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def health(db_path: str | Path, *, deep: bool = True) -> dict[str, object]:
    """Report schema readiness, with an explicit optional retained-data audit."""

    path = Path(db_path).expanduser().resolve()
    base: dict[str, object] = {"path": str(path), "exists": path.exists()}
    if not path.exists():
        return {
            **base,
            "status": "error",
            "error": "database does not exist",
            "attestation": {"ok": False, "error": "database does not exist"},
            "migration": None,
        }
    connection: sqlite3.Connection | None = None
    try:
        connection = _connect(path, read_only=True)
        attestation = attest_schema(connection, verify_data=deep, verify_definitions=deep)
        migration = connection.execute(
            "SELECT version, name, checksum, description, applied_at "
            "FROM molbio_ngs_schema_migrations ORDER BY version DESC LIMIT 1"
        ).fetchone()
        return {
            **base,
            "status": "healthy" if attestation["ok"] else "degraded",
            "journal_mode": str(connection.execute("PRAGMA journal_mode").fetchone()[0]),
            "foreign_keys": connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1,
            "synchronous": int(connection.execute("PRAGMA synchronous").fetchone()[0]),
            "attestation": attestation,
            "migration": (
                {
                    "version": migration[0],
                    "name": migration[1],
                    "checksum": migration[2],
                    "description": migration[3],
                    "applied_at": migration[4],
                }
                if migration
                else None
            ),
        }
    except Exception as exc:  # noqa: BLE001 - health must degrade, not crash callers.
        return {
            **base,
            "status": "error",
            "error": f"{exc.__class__.__name__}: {exc}",
            "attestation": {
                "ok": False,
                "error": f"{exc.__class__.__name__}: {exc}",
            },
            "migration": None,
        }
    finally:
        if connection is not None:
            connection.close()


def _absolute_unresolved(path: str | Path) -> Path:
    return Path(path).expanduser().absolute()


def _assert_no_symlinks(path: Path, *, allow_missing_leaf: bool) -> None:
    absolute = _absolute_unresolved(path)
    current = Path(absolute.anchor)
    parts = absolute.parts[1:] if absolute.anchor else absolute.parts
    for index, part in enumerate(parts):
        current /= part
        try:
            metadata = os.lstat(current)
        except FileNotFoundError:
            if allow_missing_leaf:
                return
            raise
        if stat.S_ISLNK(metadata.st_mode):
            raise ValueError(f"symlink paths are forbidden: {current}")
        if index == len(parts) - 1:
            return


def _assert_regular_file(path: Path) -> None:
    _assert_no_symlinks(path, allow_missing_leaf=False)
    metadata = os.lstat(path)
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f"regular file required: {path}")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    finally:
        os.close(descriptor)
    return digest.hexdigest()


__all__ = [
    "MIGRATION_NAME",
    "MIGRATION_SQL",
    "MIGRATION_VERSION",
    "attest_schema",
    "health",
    "migration_checksum",
    "run_all",
]
