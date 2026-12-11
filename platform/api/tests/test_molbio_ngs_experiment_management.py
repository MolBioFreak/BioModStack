from __future__ import annotations

from tests.molbio_ngs_managed_fixture import initialize_managed_domain

import asyncio
import hashlib
import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import select


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _state_payload() -> dict[str, object]:
    return {
        "schema": "bms.molbio-ngs.domain-state-revision.v1",
        "design": {
            "sample_revision_ids": [],
            "conditions": [],
            "replicates": [],
            "expected_molecule_roles": ["molecular_expected_construct"],
        },
        "reference_policy": {
            "required_roles": ["molecular_expected_construct"],
            "coordinate_policy": "exact_revision",
        },
        "acquisition_policy": {
            "platform": "ont",
            "required_terminal_manifest": True,
        },
        "analysis_policy": {
            "allowed_workflow_ids": ["ont_plasmid_qc"],
            "required_manifest_schemas": ["biomodstack.construct_verification.v2"],
        },
        "assessment_policy": {
            "rule_id": "server-owned-rule",
            "completion_is_scientific_pass": False,
        },
        "notes": "Exact immutable state for the focused fixture.",
    }


def test_domain_store_migration_installs_pragmas_digest_guards_and_immutability(
    tmp_path: Path,
):
    from migrations.sqlite_sha256 import register_sqlite_sha256
    from molbio_ngs_migrations import health, run_all

    db_path = tmp_path / "molbio_ngs.db"
    run_all(db_path)
    report = health(db_path)
    assert report["journal_mode"].lower() == "wal"
    assert report["foreign_keys"] is True
    assert report["synchronous"] == 2
    assert report["attestation"]["ok"] is True

    connection = sqlite3.connect(db_path)
    register_sqlite_sha256(connection)
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        from tests.molbio_ngs_managed_fixture import seed_migrated_domain
        seed_migrated_domain(connection, "domain-1", "global-domain-rev-1")
        payload = _canonical(
            {
                "schema": "bms.molbio-ngs.domain-state-revision.v1",
                "design": {"sample_revision_ids": []},
            }
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO molbio_ngs_domain_state_revisions(
                    id, global_domain_experiment_id,
                    global_domain_experiment_revision_id, project_id, global_experiment_id,
                    revision_number, binding_receipt_id,
                    schema_name, schema_version, canonical_payload, payload_sha256,
                    membership_graph_sha256, created_at
                ) VALUES (
                    'state-rev-bad', 'domain-1', 'global-domain-rev-1', 'project-1', 'global-experiment-1',
                    1, 'domain-1-binding',
                    'bms.molbio-ngs.domain-state-revision', '1', ?, ?, ?,
                    '2026-08-08T00:00:00Z'
                )
                """,
                (payload, "bad-sha", _sha("[]")),
            )
        connection.execute(
            """
            INSERT INTO molbio_ngs_domain_state_revisions(
                id, global_domain_experiment_id,
                global_domain_experiment_revision_id, project_id, global_experiment_id,
                revision_number, binding_receipt_id,
                schema_name, schema_version, canonical_payload, payload_sha256,
                membership_graph_sha256, created_at
            ) VALUES (
                'state-rev-1', 'domain-1', 'global-domain-rev-1', 'project-1', 'global-experiment-1',
                1, 'domain-1-binding',
                'bms.molbio-ngs.domain-state-revision', '1', ?, ?, ?,
                '2026-08-08T00:00:00Z'
            )
            """,
            (payload, _sha(payload), _sha("[]")),
        )
        connection.execute(
            """
            UPDATE molbio_ngs_domain_states
               SET current_state_revision_id='state-rev-1', head_generation=1
             WHERE global_domain_experiment_id='domain-1'
            """
        )
        connection.commit()

        with pytest.raises(sqlite3.IntegrityError, match="state revision is immutable"):
            connection.execute(
                "UPDATE molbio_ngs_domain_state_revisions SET canonical_payload='{}' WHERE id='state-rev-1'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="state revision is immutable"):
            connection.execute("DELETE FROM molbio_ngs_domain_state_revisions WHERE id='state-rev-1'")

        with pytest.raises(sqlite3.IntegrityError, match="domain state current revision"):
            connection.execute(
                """
                UPDATE molbio_ngs_domain_states
                   SET current_state_revision_id='state-rev-1', head_generation=2
                 WHERE global_domain_experiment_id='domain-1'
                """
            )

        sample_payload = _canonical({"schema": "bms.molbio-ngs.sample-revision.v1", "name": "sample-a"})
        connection.execute(
            """
            INSERT INTO molbio_ngs_samples(id, global_domain_experiment_id, head_generation, created_at, updated_at)
            VALUES ('sample-a', 'domain-1', 0, '2026-08-08T00:00:00Z', '2026-08-08T00:00:00Z'),
                   ('sample-b', 'domain-1', 0, '2026-08-08T00:00:00Z', '2026-08-08T00:00:00Z')
            """
        )
        connection.execute(
            """
            INSERT INTO molbio_ngs_sample_revisions(
                id, sample_id, global_domain_experiment_id, revision_number,
                schema_name, schema_version, canonical_payload, payload_sha256, created_at
            ) VALUES ('sample-rev-a', 'sample-a', 'domain-1', 1,
                      'bms.molbio-ngs.sample-revision', '1', ?, ?, '2026-08-08T00:00:00Z')
            """,
            (sample_payload, _sha(sample_payload)),
        )
        with pytest.raises(sqlite3.IntegrityError, match="sample current revision"):
            connection.execute(
                "UPDATE molbio_ngs_samples SET current_revision_id='sample-rev-a', head_generation=1 WHERE id='sample-b'"
            )

        reference_payload = _canonical(
            {
                "schema": "bms.molbio-ngs.reference-revision.v1",
                "reference_id": "reference-a",
                "revision_number": 1,
                "canonical_fasta": {"sha256": "4" * 64, "size_bytes": 1},
                "contig_manifest_sha256": "5" * 64,
            }
        )
        connection.execute(
            """
            INSERT INTO molbio_ngs_reference_resources(
                id, global_domain_experiment_id, name, head_generation, created_at, updated_at
            ) VALUES ('reference-a', 'domain-1', 'Reference A', 0, '2026-08-08T00:00:00Z', '2026-08-08T00:00:00Z'),
                     ('reference-b', 'domain-1', 'Reference B', 0, '2026-08-08T00:00:00Z', '2026-08-08T00:00:00Z')
            """
        )
        connection.execute(
            """
            INSERT INTO molbio_ngs_reference_artifacts(
                id, reference_id, sha256, size_bytes, media_type,
                managed_relative_path, created_at
            ) VALUES ('artifact-a', 'reference-a', ?, 1, 'text/x-fasta; charset=us-ascii',
                      'sha256/aa/artifact-a.fasta', '2026-08-08T00:00:00Z')
            """,
            ("4" * 64,),
        )
        connection.execute(
            """
            INSERT INTO molbio_ngs_reference_revisions(
                id, reference_id, global_domain_experiment_id, revision_number,
                schema_name, schema_version, canonical_payload, payload_sha256,
                artifact_id, canonical_fasta_sha256, canonical_fasta_size_bytes,
                contig_manifest_sha256, molecule_type, topology, coordinate_contract,
                source_provenance, created_at
            ) VALUES ('reference-rev-a', 'reference-a', 'domain-1', 1,
                      'bms.molbio-ngs.reference-revision', '1', ?, ?, 'artifact-a', ?, 1,
                      ?, 'dna', 'linear', 'zero-based-half-open', '{}', '2026-08-08T00:00:00Z')
            """,
            (reference_payload, _sha(reference_payload), "4" * 64, "5" * 64),
        )
        with pytest.raises(sqlite3.IntegrityError, match="reference current revision"):
            connection.execute(
                "UPDATE molbio_ngs_reference_resources SET current_revision_id='reference-rev-a', head_generation=1 WHERE id='reference-b'"
            )

        canonical_receipt = _canonical(
            {
                "schema": "bms.molbio-ngs.external-member-receipt.v1",
                "receipt_id": "receipt-trigger-proof",
                "source_store_id": "molbio",
                "entity_kind": "molecular_revision",
                "entity_id": "canonical-revision",
                "source_generation_or_revision": "1",
                "content_digest": "d" * 64,
                "source_schema": "bms.molbio.molecular-revision.v1",
                "availability": "available",
                "reopen_destination": {
                    "params": {"revision_id": "canonical-revision", "sequence_id": "sequence-1"},
                    "surface": "molbio-sequence-revision",
                },
                "created_at": "2026-08-08T00:00:00Z",
            }
        )
        with pytest.raises(sqlite3.IntegrityError, match="member receipt authority mismatch"):
            connection.execute(
                """
                INSERT INTO molbio_ngs_member_receipts(
                    receipt_id, source_store_id, entity_kind, entity_id,
                    source_generation_or_revision, content_digest, schema_name,
                    schema_version, availability, reopen_destination,
                    canonical_receipt, receipt_sha256, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "receipt-trigger-proof", "molbio", "molecular_revision",
                    "divergent-revision", "1", "d" * 64,
                    "bms.molbio-ngs.external-member-receipt", "1", "available",
                    _canonical(
                        {
                            "params": {
                                "revision_id": "canonical-revision",
                                "sequence_id": "sequence-1",
                            },
                            "surface": "molbio-sequence-revision",
                        }
                    ),
                    canonical_receipt, _sha(canonical_receipt),
                    "2026-08-08T00:00:00Z",
                ),
            )

        connection.execute(
            """
            INSERT INTO molbio_ngs_idempotency_claims(
                scope, idempotency_key, status, request_sha256,
                result_resource_id, response_json, created_at, completed_at
            ) VALUES ('proof', 'claim-1', 'pending', ?, 'result-1', NULL, ?, NULL)
            """,
            ("e" * 64, "2026-08-08T00:00:00Z"),
        )
        with pytest.raises(sqlite3.IntegrityError, match="idempotency claim identity is immutable"):
            connection.execute(
                "UPDATE molbio_ngs_idempotency_claims SET request_sha256=? WHERE scope='proof'",
                ("f" * 64,),
            )
        connection.execute(
            """
            UPDATE molbio_ngs_idempotency_claims
               SET status='completed', response_json='{"result_resource_id":"result-1"}',
                   completed_at='2026-08-08T00:00:01Z'
             WHERE scope='proof' AND idempotency_key='claim-1'
            """
        )
        with pytest.raises(sqlite3.IntegrityError, match="completed idempotency claim is immutable"):
            connection.execute(
                "UPDATE molbio_ngs_idempotency_claims SET response_json='{}' WHERE scope='proof'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="idempotency claim deletion is forbidden"):
            connection.execute(
                "DELETE FROM molbio_ngs_idempotency_claims WHERE scope='proof'"
            )

        pointer_trigger_name = "trg_molbio_ngs_sample_current_revision_validate_update"
        pointer_trigger_sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' AND name=?",
            (pointer_trigger_name,),
        ).fetchone()[0]
        connection.execute(f'DROP TRIGGER "{pointer_trigger_name}"')
        connection.execute(
            "UPDATE molbio_ngs_samples SET current_revision_id='sample-rev-a', head_generation=1 WHERE id='sample-b'"
        )
        connection.execute(pointer_trigger_sql)
        connection.commit()
    finally:
        connection.close()

    degraded = health(db_path)
    degraded_attestation = degraded["attestation"]
    assert isinstance(degraded_attestation, dict)
    assert degraded["status"] == "degraded"
    assert degraded_attestation["authority_coherence_errors"]


@pytest_asyncio.fixture
async def domain_store(tmp_path: Path):
    from molbio_ngs_database import create_molbio_ngs_engine, create_molbio_ngs_session_factory
    from molbio_ngs_migrations import run_all

    db_path = tmp_path / "molbio_ngs.db"
    run_all(db_path)
    engine = create_molbio_ngs_engine(f"sqlite+aiosqlite:///{db_path}")
    factory = create_molbio_ngs_session_factory(engine)
    try:
        yield db_path, engine, factory
    finally:
        await engine.dispose()


def _binding():
    from molbio_ngs_services import InternalVerifiedGlobalBinding

    return InternalVerifiedGlobalBinding(
        global_domain_experiment_id="domain-1",
        global_domain_experiment_revision_id="global-domain-rev-1",
        global_domain_experiment_revision_digest="a" * 64,
        project_id="project-1",
        project_generation="3",
        project_digest="b" * 64,
        project_receipt_id="project-receipt-1",
        project_reopen_destination={
            "surface": "project",
            "params": {"project_id": "project-1"},
        },
        global_experiment_id="global-experiment-1",
        global_experiment_generation="2",
        global_experiment_digest="c" * 64,
        global_experiment_receipt_id="experiment-receipt-1",
        global_experiment_reopen_destination={
            "surface": "global-experiment",
            "params": {
                "project_id": "project-1",
                "experiment_id": "global-experiment-1",
            },
        },
        verified_at="2026-08-08T00:00:00Z",
    )


@pytest.mark.asyncio
async def test_state_service_is_global_keyed_revisioned_idempotent_and_audited(domain_store):
    from molbio_ngs_models import (
        MolBioNGSAuditEvent,
        MolBioNGSDomainStateMember,
    )
    from molbio_ngs_services import (
        IdempotencyConflict,
        RevisionConflict,
        StateMember,
        get_domain_state,
        list_state_revisions,
        save_state_revision,
    )
    from services.molbio_ngs_member_receipts import (
        build_external_member_receipt,
        persist_member_receipt,
    )

    _db_path, _engine, factory = domain_store
    async with factory() as session:
        initialized = await initialize_managed_domain(
            session,
            _binding(),
            idempotency_key="initialize-domain-1",
            created_by="tester",
        )
        await session.commit()
        assert initialized.global_domain_experiment_id == "domain-1"
        assert initialized.head_generation == 0

        member_receipt = await persist_member_receipt(
            session,
            build_external_member_receipt(
                source_store_id="molbio",
                entity_kind="molecular_revision",
                entity_id="molecular-rev-1",
                source_generation_or_revision="1",
                content_digest="d" * 64,
                source_schema="bms.molbio.molecular-revision.v1",
                availability="available",
                reopen_destination={
                    "surface": "molbio-sequence-revision",
                    "params": {
                        "sequence_id": "sequence-1",
                        "revision_id": "molecular-rev-1",
                    },
                },
            ),
        )

        payload = _state_payload()
        members = [
            StateMember(
                receipt_id=member_receipt.receipt_id,
                role="molecular_expected_construct",
                ordinal=0,
            )
        ]
        revision = await save_state_revision(
            session,
            global_domain_experiment_id="domain-1",
            global_domain_experiment_revision_id="global-domain-rev-1",
            payload=payload,
            members=members,
            expected_head_generation=0,
            parent_revision_id=None,
            idempotency_key="save-state-1",
            created_by="tester",
        )
        await session.commit()
        replay = await save_state_revision(
            session,
            global_domain_experiment_id="domain-1",
            global_domain_experiment_revision_id="global-domain-rev-1",
            payload=payload,
            members=members,
            expected_head_generation=0,
            parent_revision_id=None,
            idempotency_key="save-state-1",
            created_by="tester",
        )
        assert replay.id == revision.id

        head = await get_domain_state(session, "domain-1")
        assert head.current_state_revision_id == revision.id
        assert head.head_generation == 1
        assert (await list_state_revisions(session, "domain-1"))[0].id == revision.id
        stored_members = (
            await session.execute(
                select(MolBioNGSDomainStateMember).where(
                    MolBioNGSDomainStateMember.state_revision_id == revision.id
                )
            )
        ).scalars().all()
        assert len(stored_members) == 1
        assert stored_members[0].receipt_id == member_receipt.receipt_id
        assert len((await session.execute(select(MolBioNGSAuditEvent))).scalars().all()) == 2

        with pytest.raises(IdempotencyConflict):
            await save_state_revision(
                session,
                global_domain_experiment_id="domain-1",
                global_domain_experiment_revision_id="global-domain-rev-1",
                payload={**payload, "notes": "different immutable request"},
                members=members,
                expected_head_generation=0,
                parent_revision_id=None,
                idempotency_key="save-state-1",
                created_by="tester",
            )
        with pytest.raises(RevisionConflict):
            await save_state_revision(
                session,
                global_domain_experiment_id="domain-1",
                global_domain_experiment_revision_id="global-domain-rev-1",
                payload=payload,
                members=members,
                expected_head_generation=0,
                parent_revision_id=None,
                idempotency_key="save-state-stale",
                created_by="tester",
            )

    concurrent_binding = replace(
        _binding(),
        global_domain_experiment_id="domain-concurrent",
        global_domain_experiment_revision_id="global-domain-rev-concurrent",
    )

    async with factory() as seed_session:
        await initialize_managed_domain(
            seed_session, concurrent_binding, idempotency_key="managed-concurrent-fixture"
        )
        await seed_session.commit()

    async def initialize_concurrently() -> str:
        from molbio_ngs_services import initialize_domain_state as initialize_existing_state
        async with factory() as concurrent_session:
            state = await initialize_existing_state(
                concurrent_session,
                concurrent_binding,
                idempotency_key="same-concurrent-request",
                created_by="tester",
            )
            await concurrent_session.commit()
            return state.global_domain_experiment_id

    concurrent_results = await asyncio.gather(
        initialize_concurrently(), initialize_concurrently()
    )
    assert concurrent_results == ["domain-concurrent", "domain-concurrent"]
    async with factory() as verification_session:
        from molbio_ngs_models import MolBioNGSIdempotencyClaim
        claims = (await verification_session.execute(select(MolBioNGSIdempotencyClaim).where(
            MolBioNGSIdempotencyClaim.scope == "initialize:domain-concurrent",
            MolBioNGSIdempotencyClaim.idempotency_key == "same-concurrent-request",
        ))).scalars().all()
        assert len(claims) == 1
        assert claims[0].status == "completed"


@pytest.mark.asyncio
async def test_state_save_rejects_cross_domain_reference_and_evidence_receipts(
    domain_store, tmp_path: Path, monkeypatch
):
    from molbio_ngs_models import MolBioNGSEvidenceAssessment
    from molbio_ngs_services import (
        StateMember,
        StateValidationError,
        save_state_revision,
    )
    from services.molbio_ngs_evidence import resolve_evidence_assessment_receipt
    from services.molbio_ngs_member_receipts import (
        build_external_member_receipt,
        persist_member_receipt,
    )
    from services.molbio_ngs_references import (
        create_reference,
        resolve_ngs_reference_revision_receipt,
    )

    monkeypatch.setenv("BMS_MOLBIO_NGS_REFERENCE_ROOT", str(tmp_path / "references"))
    _db_path, _engine, factory = domain_store
    async with factory() as session:
        domain_1 = _binding()
        domain_2 = replace(
            domain_1,
            global_domain_experiment_id="domain-2",
            global_domain_experiment_revision_id="global-domain-rev-2",
        )
        await initialize_managed_domain(
            session, domain_1, idempotency_key="initialize-domain-1-ownership"
        )
        await initialize_managed_domain(
            session, domain_2, idempotency_key="initialize-domain-2-ownership"
        )
        external = await persist_member_receipt(
            session,
            build_external_member_receipt(
                source_store_id="molbio",
                entity_kind="molecular_revision",
                entity_id="external-revision-domain-2",
                source_generation_or_revision="1",
                content_digest="a" * 64,
                source_schema="bms.molbio.molecular-revision.v1",
                availability="available",
                reopen_destination={
                    "surface": "molbio-sequence-revision",
                    "params": {
                        "sequence_id": "external-sequence-domain-2",
                        "revision_id": "external-revision-domain-2",
                    },
                },
            ),
        )
        domain_2_state = await save_state_revision(
            session,
            global_domain_experiment_id="domain-2",
            global_domain_experiment_revision_id="global-domain-rev-2",
            payload=_state_payload(),
            members=[
                StateMember(
                    receipt_id=external.receipt_id,
                    role="molecular_expected_construct",
                    ordinal=0,
                )
            ],
            expected_head_generation=0,
            parent_revision_id=None,
            idempotency_key="domain-2-base-state",
        )
        reference, reference_revision = await create_reference(
            session,
            global_domain_experiment_id="domain-2",
            name="Domain 2 reference",
            raw_fasta=b">reference\nACGT\n",
            molecule_type="dna",
            topology="linear",
            coordinate_contract="exact",
            source_provenance={"kind": "test"},
            idempotency_key="domain-2-reference",
        )
        reference_receipt = await persist_member_receipt(
            session,
            await resolve_ngs_reference_revision_receipt(
                session,
                global_domain_experiment_id="domain-2",
                reference_id=reference.id,
                revision_id=reference_revision.id,
            ),
        )

        created_at = "2026-08-09T00:00:00+00:00"
        receipt_ids = {
            "ngs_job": external.receipt_id,
            "ngs_result_manifest": external.receipt_id,
            "ngs_reference_revision": reference_receipt.receipt_id,
            "ont_instrument_run": None,
            "molecular_revision": None,
            "ngs_comparison_panel": None,
        }
        wrapper = {
            "schema": "bms.molbio-ngs.ngs-evidence-receipt.v1",
            "evidence_id": "evidence-domain-2",
            "global_domain_experiment_id": "domain-2",
            "state_revision_id": domain_2_state.id,
            "sample_revision_id": None,
            "receipt_ids": receipt_ids,
            "assessment_rule_id": "server-owned-rule",
            "requested_assessment": "REVIEW",
            "scientific_assessment": "REVIEW",
            "job_lifecycle_state": "completed",
            "manifest_integrity": "valid",
            "raw_manifest_sha256": "b" * 64,
            "notes": None,
            "created_at": created_at,
            "created_by": "tester",
        }
        canonical_wrapper = _canonical(wrapper)
        session.add(
            MolBioNGSEvidenceAssessment(
                evidence_id="evidence-domain-2",
                global_domain_experiment_id="domain-2",
                state_revision_id=domain_2_state.id,
                sample_revision_id=None,
                ngs_job_receipt_id=external.receipt_id,
                ngs_result_manifest_receipt_id=external.receipt_id,
                ngs_reference_revision_receipt_id=reference_receipt.receipt_id,
                ont_instrument_run_receipt_id=None,
                molecular_revision_receipt_id=None,
                ngs_comparison_panel_receipt_id=None,
                assessment_rule_id="server-owned-rule",
                requested_assessment="REVIEW",
                scientific_assessment="REVIEW",
                job_lifecycle_state="completed",
                manifest_integrity="valid",
                raw_manifest_sha256="b" * 64,
                notes=None,
                canonical_wrapper=canonical_wrapper,
                wrapper_sha256=_sha(canonical_wrapper),
                created_at=created_at,
                created_by="tester",
            )
        )
        await session.flush()
        evidence_receipt = await persist_member_receipt(
            session,
            await resolve_evidence_assessment_receipt(
                session,
                global_domain_experiment_id="domain-2",
                evidence_id="evidence-domain-2",
            ),
        )
        reference_receipt_id = reference_receipt.receipt_id
        evidence_receipt_id = evidence_receipt.receipt_id
        domain_2_state_id = domain_2_state.id
        await session.commit()

        cross_domain = (
            (reference_receipt_id, "ngs_reference"),
            (evidence_receipt_id, "ngs_verification_assessment"),
        )
        for index, (receipt_id, role) in enumerate(cross_domain):
            with pytest.raises(StateValidationError, match="Domain Experiment"):
                await save_state_revision(
                    session,
                    global_domain_experiment_id="domain-1",
                    global_domain_experiment_revision_id="global-domain-rev-1",
                    payload=_state_payload(),
                    members=[StateMember(receipt_id=receipt_id, role=role, ordinal=0)],
                    expected_head_generation=0,
                    parent_revision_id=None,
                    idempotency_key=f"reject-cross-domain-{index}",
                )
            await session.rollback()

        accepted = await save_state_revision(
            session,
            global_domain_experiment_id="domain-2",
            global_domain_experiment_revision_id="global-domain-rev-2",
            payload=_state_payload(),
            members=[
                StateMember(
                    receipt_id=reference_receipt_id,
                    role="ngs_reference",
                    ordinal=0,
                ),
                StateMember(
                    receipt_id=evidence_receipt_id,
                    role="ngs_verification_assessment",
                    ordinal=1,
                ),
            ],
            expected_head_generation=1,
            parent_revision_id=domain_2_state_id,
            idempotency_key="accept-domain-2-authority",
        )
        assert accepted.global_domain_experiment_id == "domain-2"
