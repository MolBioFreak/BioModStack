"""Tests for Family MSA column conservation and the read-only conservation bridge."""
from __future__ import annotations

import hashlib
import io
import json
import math
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, Request
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from bms_alignment.formats import column_conservation, parse, summary
from bms_alignment.models import Row, SequenceSet
from experiment_database import get_experiment_session
from experiment_migrations import run_all
from experiment_models import ExperimentArtifact, ExperimentExternalEntityReceipt
from experiment_services import _resource, add_audit_event, canonical_json, create_project
from migrations.sqlite_sha256 import register_sqlite_sha256
from routers import family_msa_results as routes
from services.family_msa import conservation_bridge as bridge
from services.family_msa.conservation_bridge import (
    list_linkable_project_msas,
    project_msa_conservation_onto_sequence,
)
from services.family_msa.publication import retain_artifact, retained_path


# ---------------------------------------------------------------------------
# Helpers for real persisted experiments.db receipts (job_result + import)
# ---------------------------------------------------------------------------

def _project_payload(name: str = 'Conservation Bridge Test Project') -> dict:
    return {
        'schema': 'bms.project.v1',
        'name': name,
        'description': 'Slice 5 MSA conservation bridge tests',
        'research_objective': 'Verify Family MSA conservation bridge',
        'owner': 'operator',
        'contributors': [],
        'tags': [],
        'status': 'active',
        'start_date': None,
        'target_end_date': None,
        'external_references': [],
        'created_by': 'operator',
        'change_summary': 'created',
    }


async def _make_experiment_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('BMS_EXPERIMENT_ARTIFACT_ROOT', str(tmp_path / 'blobs'))
    db_path = tmp_path / 'experiments.db'
    run_all(db_path)
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')

    @event.listens_for(engine.sync_engine, 'connect')
    def _configure(connection, _):
        register_sqlite_sha256(connection)
        connection.execute('PRAGMA foreign_keys=ON')

    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        project = await create_project(session, _project_payload())
        add_audit_event(
            session,
            workspace_id=project.id,
            resource_id=project.id,
            event_type='workspace_owner_bound',
            generation=project.head_generation,
            payload={'principal_id': 'operator'},
        )
        await session.commit()
        project_id = project.id
    return engine, sessions, project_id


async def _seed_job_result_receipt(
    session: AsyncSession,
    project_id: str,
    *,
    receipt_id: str,
    job_id: str,
    molecule: str,
    roster_rows: list[dict],
    aligned_fasta: str,
    title: str | None = None,
) -> tuple[str, dict[str, bytes]]:
    """Create a genuine verified ``family_msa_job_result`` receipt with retained blobs."""
    await _resource(
        session,
        kind='external_entity_receipt',
        workspace_id=project_id,
        lifecycle_owner_id=project_id,
        resource_id=receipt_id,
    )

    alignment_bytes = aligned_fasta.encode('utf-8')
    native_receipt_obj: dict = {
        'requested': {
            'roster': {'molecule': molecule, 'rows': roster_rows},
            'settings': {'engine': 'mafft', 'threads': 1},
        },
        'effective_settings': {'engine': 'mafft', 'threads': 1},
    }
    if title is not None:
        native_receipt_obj['title'] = title
    receipt_bytes = json.dumps(native_receipt_obj).encode('utf-8')

    src_alignment_id = f'{job_id}-src-aln'
    src_receipt_id = f'{job_id}-src-rcpt'
    manifest_src_id = f'{job_id}-src-manifest'

    alignment_sha = hashlib.sha256(alignment_bytes).hexdigest()
    receipt_sha = hashlib.sha256(receipt_bytes).hexdigest()

    manifest_payload = {
        'schema': 'bms.family-msa.result-manifest.v1',
        'job_id': job_id,
        'attempt': 0,
        'run_identity': f'run-{job_id}',
        'publication_id': f'pub-{job_id}',
        'artifacts': [
            {
                'id': src_alignment_id,
                'role': 'alignment',
                'logical_path': 'alignment.fasta',
                'sha256': alignment_sha,
                'bytes': len(alignment_bytes),
                'media_type': 'text/x-fasta',
            },
            {
                'id': src_receipt_id,
                'role': 'receipt',
                'logical_path': 'receipt.json',
                'sha256': receipt_sha,
                'bytes': len(receipt_bytes),
                'media_type': 'application/json',
            },
        ],
    }
    manifest_bytes = json.dumps(manifest_payload).encode('utf-8')
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()

    ret_aln_id = f'{receipt_id}-aln'
    ret_rcpt_id = f'{receipt_id}-rcpt'
    ret_manifest_id = f'{receipt_id}-manifest'

    for res_id, role, logical_path, raw_bytes, sha in (
        (ret_aln_id, 'alignment', 'alignment.fasta', alignment_bytes, alignment_sha),
        (ret_rcpt_id, 'receipt', 'receipt.json', receipt_bytes, receipt_sha),
        (ret_manifest_id, 'result_manifest', 'result-manifest.json', manifest_bytes, manifest_sha),
    ):
        await retain_artifact(
            session,
            source=io.BytesIO(raw_bytes),
            workspace_id=project_id,
            lifecycle_owner_id=receipt_id,
            resource_id=res_id,
            logical_role=role,
            logical_key=logical_path,
            schema_name='bms.family-msa.retained',
            schema_version='1',
            media_type='application/octet-stream',
            expected_sha256=sha,
            expected_size=len(raw_bytes),
            provenance={'producer': 'test'},
        )

    model_id = 'family_msa_protein' if molecule == 'protein' else 'family_msa_nucleic'
    verifier_id = f'bms.family-msa.{model_id}.adapter.v1'
    ack = {
        'schema': 'bms.global.external-entity-receipt.v1',
        'store_id': 'core',
        'entity_kind': 'family_msa_job_result',
        'entity_id': job_id,
        'entity_revision_id': manifest_src_id,
        'content_digest': manifest_sha,
        'verifier_id': verifier_id,
        'availability': 'available',
        'reopen_uri': f'/alignments?job_id={job_id}',
        'metadata': {
            'model_id': model_id,
            'mode': 'family_msa',
            'job_status': 'completed',
            'canonical_state': 'completed',
            'manifest_artifact_id': manifest_src_id,
            'publication_id': f'pub-{job_id}',
            'attempt': 0,
            'artifacts': manifest_payload['artifacts'],
            'retained_artifacts': [
                {'resource_id': ret_aln_id, 'source_artifact_id': src_alignment_id, 'role': 'alignment'},
                {'resource_id': ret_rcpt_id, 'source_artifact_id': src_receipt_id, 'role': 'receipt'},
                {'resource_id': ret_manifest_id, 'source_artifact_id': manifest_src_id, 'role': 'result_manifest'},
            ],
        },
    }
    session.add(
        ExperimentExternalEntityReceipt(
            id=receipt_id,
            workspace_id=project_id,
            resource_id=receipt_id,
            store_id='core',
            entity_kind='family_msa_job_result',
            entity_id=job_id,
            generation_or_revision=manifest_src_id,
            content_digest=manifest_sha,
            availability='available',
            verification_authority=verifier_id,
            acknowledgement_json=canonical_json(ack),
        )
    )
    await session.commit()
    return receipt_id, {
        ret_aln_id: alignment_bytes,
        ret_rcpt_id: receipt_bytes,
        ret_manifest_id: manifest_bytes,
    }


def _make_app(sessions) -> FastAPI:
    app = FastAPI()
    app.include_router(routes.router)

    @app.middleware('http')
    async def _auth(request: Request, call_next):
        actor = request.headers.get('x-test-actor')
        if actor:
            request.state.authenticated_principal = {'id': actor, 'roles': ['operator']}
        return await call_next(request)

    async def _exp_dep():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_experiment_session] = _exp_dep
    return app


# ---------------------------------------------------------------------------
# 1. Unit tests for bms_alignment.formats.column_conservation & summary
# ---------------------------------------------------------------------------

def test_column_conservation_protein_edge_cases():
    # 100 rows so we can test an exact 99%-gapped column alongside conserved,
    # variable, ambiguous (mixed & all-ambiguous), and all-gap columns.
    canonical_20 = 'ACDEFGHIKLMNPQRSTVWY'
    rows = []
    for i in range(100):
        col1 = 'K'                                # 100% conserved
        col2 = canonical_20[i % 20]               # maximally variable (uniform over 20 AAs)
        col3 = 'A' if i < 50 else 'G'             # 2-state variable (1 bit)
        col4 = 'W' if i == 0 else '-'             # 99%-gapped single residue
        col5 = 'D' if i < 60 else ('X' if i < 90 else 'B')  # canonical + ambiguous X/B
        col6 = 'X' if i < 50 else '-'             # all-ambiguous non-gap
        col7 = '-' if i < 80 else '.'             # all-gap
        rows.append(Row(row_id=f'r{i:03d}', header=f'seq_{i}', sequence=col1 + col2 + col3 + col4 + col5 + col6 + col7))

    roster = SequenceSet(molecule='protein', rows=rows)
    cols = column_conservation(roster, molecule='protein')
    assert len(cols) == 7
    assert [c['column_index'] for c in cols] == [1, 2, 3, 4, 5, 6, 7]

    # Column 1: conserved
    c1 = cols[0]
    assert c1['consensus'] == 'K'
    assert c1['modal_fraction'] == pytest.approx(1.0)
    assert c1['occupancy'] == pytest.approx(1.0)
    assert c1['shannon_entropy'] == pytest.approx(0.0)
    assert c1['conservation_entropy'] == pytest.approx(1.0)
    assert c1['gap_weighted_conservation'] == pytest.approx(1.0)
    assert c1['ambiguous_count'] == 0
    assert (c1['non_gap'], c1['total_rows']) == (100, 100)

    # Column 2: maximally variable over 20 AAs
    c2 = cols[1]
    assert c2['shannon_entropy'] == pytest.approx(math.log2(20))
    assert c2['conservation_entropy'] == pytest.approx(0.0)
    assert c2['gap_weighted_conservation'] == pytest.approx(0.0)
    assert c2['occupancy'] == pytest.approx(1.0)
    assert c2['ambiguous_count'] == 0

    # Column 3: 50/50 two-state variable
    c3 = cols[2]
    assert c3['consensus'] == 'A'  # deterministic alphabetical tiebreak
    assert c3['modal_fraction'] == pytest.approx(0.5)
    assert c3['shannon_entropy'] == pytest.approx(1.0)
    expected_cons3 = 1.0 - (1.0 / math.log2(20))
    assert c3['conservation_entropy'] == pytest.approx(expected_cons3)
    assert c3['gap_weighted_conservation'] == pytest.approx(expected_cons3)

    # Column 4: 99%-gapped column
    c4 = cols[3]
    assert c4['consensus'] == 'W'
    assert c4['non_gap'] == 1
    assert c4['occupancy'] == pytest.approx(0.01)
    assert c4['shannon_entropy'] == pytest.approx(0.0)
    assert c4['conservation_entropy'] == pytest.approx(1.0)
    assert c4['gap_weighted_conservation'] == pytest.approx(0.01)

    # Column 5: canonical 'D' (60) + ambiguous 'X' (30) + 'B' (10)
    c5 = cols[4]
    assert c5['consensus'] == 'D'
    assert c5['non_gap'] == 100
    assert c5['occupancy'] == pytest.approx(1.0)
    assert c5['ambiguous_count'] == 40
    assert c5['modal_fraction'] == pytest.approx(0.6)
    # Canonical entropy computed strictly over canonical residues ({'D': 60}) -> 0 bits!
    assert c5['shannon_entropy'] == pytest.approx(0.0)
    assert c5['conservation_entropy'] == pytest.approx(1.0)
    assert c5['gap_weighted_conservation'] == pytest.approx(1.0)

    # Column 6: all-ambiguous ('X' + '-') -> no canonical residues => None
    c6 = cols[5]
    assert c6['non_gap'] == 50
    assert c6['occupancy'] == pytest.approx(0.5)
    assert c6['ambiguous_count'] == 50
    assert c6['consensus'] is None
    assert c6['modal_fraction'] is None
    assert c6['shannon_entropy'] is None
    assert c6['conservation_entropy'] is None
    assert c6['gap_weighted_conservation'] is None

    # Column 7: all-gap -> None
    c7 = cols[6]
    assert c7['non_gap'] == 0
    assert c7['occupancy'] == pytest.approx(0.0)
    assert c7['ambiguous_count'] == 0
    assert c7['consensus'] is None
    assert c7['modal_fraction'] is None
    assert c7['shannon_entropy'] is None
    assert c7['conservation_entropy'] is None
    assert c7['gap_weighted_conservation'] is None


def test_column_conservation_nucleic_and_a3m_and_summary_backwards_compat():
    # Nucleic 4-base entropy
    dna = parse('>a\nAC-N\n>b\nAG-N\n>c\nAT-A\n>d\nAA-A\n', 'fasta', 'dna')
    dna_cols = column_conservation(dna, molecule='dna')
    assert dna_cols[0]['shannon_entropy'] == pytest.approx(0.0)
    assert dna_cols[0]['conservation_entropy'] == pytest.approx(1.0)
    assert dna_cols[1]['shannon_entropy'] == pytest.approx(2.0)  # log2(4)
    assert dna_cols[1]['conservation_entropy'] == pytest.approx(0.0)
    assert dna_cols[2]['shannon_entropy'] is None
    assert dna_cols[3]['ambiguous_count'] == 2
    assert dna_cols[3]['shannon_entropy'] == pytest.approx(0.0)

    # summary() preserves all legacy keys AND includes new conservation keys
    sum_cols = summary(dna)
    assert len(sum_cols) == 4
    for idx, item in enumerate(sum_cols, start=1):
        for legacy_key in ('counts', 'rows', 'non_gap', 'occupancy', 'consensus', 'conservation', 'policy'):
            assert legacy_key in item
        assert item['column_index'] == idx
        assert 'shannon_entropy' in item
        assert 'conservation_entropy' in item
        assert 'gap_weighted_conservation' in item
        assert 'ambiguous_count' in item
        assert 'modal_fraction' in item

    # Projected A3M roster support
    a3m = parse('>a\nxxA.cC-\n>b\nA-C\n', 'a3m', 'protein')
    a3m_cols = column_conservation(a3m, molecule='protein')
    assert [c['column_index'] for c in a3m_cols] == [1, 2, 3]
    assert a3m_cols[0]['consensus'] == 'A' and a3m_cols[0]['occupancy'] == pytest.approx(1.0)
    assert a3m_cols[1]['consensus'] == 'C' and a3m_cols[1]['occupancy'] == pytest.approx(0.5)
    assert a3m_cols[2]['consensus'] == 'C' and a3m_cols[2]['occupancy'] == pytest.approx(0.5)


# ---------------------------------------------------------------------------
# 2. Semi-global projection, priority rules, job_result & import receipts
# ---------------------------------------------------------------------------

FULL_LENGTH_120 = (
    'MKTAYIAKQRQISFVKSHFSRQLEERLGLIEVQAPILSRVGDGTQDNLSG'
    'AEKAVQVKVKALPDAQFEVVHSLAKWKRQTLGQHDFSAGEGLYTHMKALR'
    'PDEDRLSPLHSVYVDQWDWE'
)
assert len(FULL_LENGTH_120) == 120


def _build_family_rows_120() -> tuple[list[dict], str]:
    # Introduce a few gaps into the alignment so column_index != ungapped residue offset.
    # Insert 2 gap columns after index 55 in row 1 while homolog 3 carries a 2-aa insertion there.
    seq1_raw = FULL_LENGTH_120
    # Homolog 2: conserved at most positions, mutated at index 52 ('K'->'R') and 53 ('A'->'S')
    seq2_raw = FULL_LENGTH_120[:52] + 'RS' + FULL_LENGTH_120[54:90] + 'NNNN' + FULL_LENGTH_120[94:]
    # Homolog 3: carries a 2-aa insertion 'GG' after residue 55 (alignment cols 56..57)
    seq3_raw = FULL_LENGTH_120[:55] + 'GG' + FULL_LENGTH_120[55:70] + 'EEEE' + FULL_LENGTH_120[74:]
    # Homolog 4: divergent homolog
    seq4_raw = FULL_LENGTH_120[:50] + 'AEKTVQIKIKALPDTQFEIVHSLAKWKRQT' + FULL_LENGTH_120[80:]

    aln1 = seq1_raw[:55] + '--' + seq1_raw[55:]
    aln2 = seq2_raw[:55] + '--' + seq2_raw[55:]
    aln3 = seq3_raw
    aln4 = seq4_raw[:55] + '--' + seq4_raw[55:]
    assert len({len(aln1), len(aln2), len(aln3), len(aln4)}) == 1

    roster_rows = [
        {
            'row_id': 'row_00000001',
            'header': 'TargetFullLength_120aa',
            'sequence': seq1_raw,
        },
        {
            'row_id': 'row_00000002',
            'header': 'Homolog_B',
            'sequence': seq2_raw,
            'transformation_provenance': json.dumps({
                'source_identity': 'design-prov-99',
                'source_digest': 'a' * 64,
                'chain': 'B',
            }),
        },
        {
            'row_id': 'row_00000003',
            'header': 'Homolog_C_Insert',
            'sequence': seq3_raw,
        },
        {
            'row_id': 'row_00000004',
            'header': 'Homolog_D',
            'sequence': seq4_raw,
        },
    ]
    fasta = (
        f'>row_00000001\n{aln1}\n'
        f'>row_00000002\n{aln2}\n'
        f'>row_00000003\n{aln3}\n'
        f'>row_00000004\n{aln4}\n'
    )
    return roster_rows, fasta


@pytest.mark.asyncio
async def test_domain_truncation_with_insertion_and_both_receipt_types(tmp_path, monkeypatch):
    engine, sessions, project_id = await _make_experiment_store(tmp_path, monkeypatch)
    try:
        roster_rows, aligned_fasta = _build_family_rows_120()

        # 1) Seed a verified `family_msa_job_result` receipt in experiments.db
        async with sessions() as session:
            job_receipt_id, original_blobs = await _seed_job_result_receipt(
                session,
                project_id,
                receipt_id='msa-job-rcpt-1',
                job_id='job-msa-120',
                molecule='protein',
                roster_rows=roster_rows,
                aligned_fasta=aligned_fasta,
                title='Full-Length 120aa Family MSA',
            )

        app = _make_app(sessions)

        # 2) Also import a real `family_msa_import` receipt (FASTA) AND an A3M import via HTTP
        import_fasta_text = (
            '>TargetFullLength_120aa\n' + aligned_fasta.splitlines()[1] + '\n'
            '>Homolog_B\n' + aligned_fasta.splitlines()[3] + '\n'
            '>Homolog_C_Insert\n' + aligned_fasta.splitlines()[5] + '\n'
            '>Homolog_D\n' + aligned_fasta.splitlines()[7] + '\n'
        )
        # A3M with lowercase insertion 'qq' in row 1 that gets stripped into match columns
        a3m_text = (
            '>A3M_Ref\n'
            'AEKAVQVKVKqqALPDAQFEVVHSLAKWKRQT\n'
            '>A3M_Homolog\n'
            'AEKAVQVKVKALPDAQFEVVHSLAKWKRQT\n'
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url='http://test',
            headers={'x-test-actor': 'operator'},
        ) as client:
            resp_imp = await client.post(
                f'/api/family-msa/projects/{project_id}/imports/alignment',
                params={'format': 'fasta', 'replay_key': 'import-fasta-1', 'molecule': 'protein'},
                content=import_fasta_text.encode('utf-8'),
            )
            assert resp_imp.status_code == 200, resp_imp.text
            import_receipt_id = resp_imp.json()['receipt_id']

            resp_a3m = await client.post(
                f'/api/family-msa/projects/{project_id}/imports/alignment',
                params={'format': 'a3m', 'replay_key': 'import-a3m-1', 'molecule': 'protein'},
                content=a3m_text.encode('utf-8'),
            )
            assert resp_a3m.status_code == 200, resp_a3m.text
            a3m_receipt_id = resp_a3m.json()['receipt_id']

            # Verify list_linkable_project_msas via service AND GET route
            resp_list = await client.get(f'/api/family-msa/projects/{project_id}/linkable-msas')
            assert resp_list.status_code == 200, resp_list.text
            listed_items = resp_list.json()['items']
            by_id = {item['receipt_id']: item for item in listed_items}
            assert {job_receipt_id, import_receipt_id, a3m_receipt_id} <= set(by_id)
            assert by_id[job_receipt_id]['entity_kind'] == 'family_msa_job_result'
            assert by_id[job_receipt_id]['title'] == 'Full-Length 120aa Family MSA'
            assert by_id[job_receipt_id]['molecule'] == 'protein'
            assert by_id[job_receipt_id]['sequence_count'] == 4
            assert by_id[job_receipt_id]['alignment_length'] == 122
            assert by_id[job_receipt_id]['created_at']

            assert by_id[import_receipt_id]['entity_kind'] == 'family_msa_import'
            assert by_id[import_receipt_id]['sequence_count'] == 4
            assert by_id[import_receipt_id]['alignment_length'] == 122
            assert by_id[a3m_receipt_id]['entity_kind'] == 'family_msa_import'
            assert by_id[a3m_receipt_id]['alignment_length'] == 30

            # Build a 31-aa domain truncation (30 aa from indices 50..80 of FULL_LENGTH_120
            # with a 1-aa insertion 'W' inserted cleanly between 'A' and 'Q' at local offset 15!)
            domain_prefix = FULL_LENGTH_120[50:65]  # 'AEKAVQVKVKALPDA'
            domain_suffix = FULL_LENGTH_120[65:80]  # 'QFEVVHSLAKWKRQT'
            domain_with_ins = domain_prefix + 'W' + domain_suffix  # length 31
            assert len(domain_with_ins) == 31
            positions_payload = [
                {'aligned_pos': 200 + idx, 'residue': ch}
                for idx, ch in enumerate(domain_with_ins)
            ]

            # Test projection on BOTH `family_msa_job_result` AND `family_msa_import`
            for rid, expected_kind in (
                (job_receipt_id, 'family_msa_job_result'),
                (import_receipt_id, 'family_msa_import'),
            ):
                resp_proj = await client.post(
                    f'/api/family-msa/projects/{project_id}/conservation-projection',
                    json={'receipt_id': rid, 'positions': positions_payload},
                )
                assert resp_proj.status_code == 200, resp_proj.text
                data = resp_proj.json()
                assert data['receipt_id'] == rid
                assert data['entity_kind'] == expected_kind
                assert data['matched_row_id'] == 'row_00000001'
                assert data['matched_row_label'] == 'TargetFullLength_120aa'
                assert data['match_method'] == 'semi_global_alignment'
                assert data['sequence_identity'] == pytest.approx(30 / 31)
                assert data['sequence_identity'] > 0.95
                assert data['coverage'] == pytest.approx(30 / 31)
                assert data['n_taxa'] == 4
                assert data['n_columns'] == 122
                assert data['mapped_count'] == 30
                assert data['total_positions'] == 31
                assert len(data['tracks']) == 31

                # Verify the inserted 'W' at local index 15 (aligned_pos=215) is explicitly None, NEVER 0.0!
                ins_track = data['tracks'][15]
                assert ins_track['aligned_pos'] == 215
                assert ins_track['residue'] == 'W'
                assert ins_track['column_index'] is None
                assert ins_track['consensus'] is None
                assert ins_track['occupancy'] is None
                assert ins_track['shannon_entropy'] is None
                assert ins_track['conservation_entropy'] is None
                assert ins_track['gap_weighted_conservation'] is None

                # Verify flanking residues map to exact 1-based MSA columns across the 2-gap shift!
                # domain_prefix[0] = residue index 50 -> 1-based column 51 (before the 2-gap insertion after col 55)
                assert data['tracks'][0]['column_index'] == 51
                assert data['tracks'][0]['consensus'] == 'A'
                assert data['tracks'][0]['conservation_entropy'] == pytest.approx(1.0)
                # domain_prefix[4] = residue index 54 -> column 55; domain_prefix[5] = residue index 55 -> column 58 (+2 gaps!)
                assert data['tracks'][4]['column_index'] == 55
                assert data['tracks'][5]['column_index'] == 58
                # domain_suffix[0] (local idx 16, 'Q') -> residue index 65 -> column 68
                assert data['tracks'][16]['column_index'] == 68
                assert data['tracks'][16]['consensus'] == 'Q'
                assert data['tracks'][16]['conservation_entropy'] == pytest.approx(1.0)

            # Test A3M-stripped insertion columns stay None (never 0.0) when projecting full target sequence
            resp_a3m_proj = await client.post(
                f'/api/family-msa/projects/{project_id}/conservation-projection',
                json={
                    'receipt_id': a3m_receipt_id,
                    'target_sequence': 'AEKAVQVKVKQQALPDAQFEVVHSLAKWKRQT',
                },
            )
            assert resp_a3m_proj.status_code == 200, resp_a3m_proj.text
            a3m_data = resp_a3m_proj.json()
            assert a3m_data['n_columns'] == 30
            assert a3m_data['mapped_count'] == 30
            assert a3m_data['total_positions'] == 32
            unmapped_tracks = [t for t in a3m_data['tracks'] if t['column_index'] is None]
            assert len(unmapped_tracks) == 2
            for ut in unmapped_tracks:
                assert ut['residue'] == 'Q'
                assert ut['conservation_entropy'] is None
                assert ut['shannon_entropy'] is None
                assert ut['gap_weighted_conservation'] is None
                assert ut['occupancy'] is None

            # Test Priority 1: explicit reference_row_id overrides semi-global best match
            resp_ref = await client.post(
                f'/api/family-msa/projects/{project_id}/conservation-projection',
                json={
                    'receipt_id': job_receipt_id,
                    'target_sequence': domain_prefix + domain_suffix,
                    'reference_row_id': 'row_00000004',
                },
            )
            assert resp_ref.status_code == 200, resp_ref.text
            ref_data = resp_ref.json()
            assert ref_data['matched_row_id'] == 'row_00000004'
            assert ref_data['match_method'] == 'explicit_row_id'

            # Missing reference_row_id returns 404
            resp_missing = await client.post(
                f'/api/family-msa/projects/{project_id}/conservation-projection',
                json={
                    'receipt_id': job_receipt_id,
                    'target_sequence': domain_prefix + domain_suffix,
                    'reference_row_id': 'does_not_exist',
                },
            )
            assert resp_missing.status_code == 404

            # Test Priority 2: exact transformation_provenance match (`source_identity`/`source_digest`/`chain`)
            resp_prov = await client.post(
                f'/api/family-msa/projects/{project_id}/conservation-projection',
                json={
                    'receipt_id': job_receipt_id,
                    'target_sequence': domain_prefix + domain_suffix,
                    'design_id': 'design-prov-99',
                    'structure_digest': 'a' * 64,
                    'chain': 'B',
                },
            )
            assert resp_prov.status_code == 200, resp_prov.text
            prov_data = resp_prov.json()
            assert prov_data['matched_row_id'] == 'row_00000002'
            assert prov_data['match_method'] == 'transformation_provenance'

            # Test min_identity rejection on unrelated sequence (422)
            resp_unrel = await client.post(
                f'/api/family-msa/projects/{project_id}/conservation-projection',
                json={
                    'receipt_id': job_receipt_id,
                    'target_sequence': 'CCCCCCCCCCCCCCCCCCCCCCCCCCCCCC',
                    'min_identity': 0.25,
                },
            )
            assert resp_unrel.status_code == 422

            # Test unmapped terminal overhangs stay None (never 0.0)
            overhang_seq = 'MMMMM' + 'AEKAVQVKVKALPDAQFEVVHSLAKWKRQT' + 'YYYYY'
            resp_oh = await client.post(
                f'/api/family-msa/projects/{project_id}/conservation-projection',
                json={'receipt_id': a3m_receipt_id, 'target_sequence': overhang_seq},
            )
            assert resp_oh.status_code == 200, resp_oh.text
            oh_data = resp_oh.json()
            assert oh_data['mapped_count'] == 30
            assert oh_data['total_positions'] == 40
            for t in oh_data['tracks'][:5] + oh_data['tracks'][-5:]:
                assert t['column_index'] is None
                assert t['conservation_entropy'] is None
                assert t['gap_weighted_conservation'] is None

            # Test unauthorized access is rejected
            resp_other = await client.get(
                f'/api/family-msa/projects/{project_id}/linkable-msas',
                headers={'x-test-actor': 'other-user'},
            )
            assert resp_other.status_code == 404

        # Verify read-only guarantee: original retained artifact blobs are byte-identical
        async with sessions() as session:
            for artifact_id, expected_bytes in original_blobs.items():
                artifact = await session.get(ExperimentArtifact, artifact_id)
                assert artifact is not None
                actual_bytes = (await retained_path(session, artifact)).read_bytes()
                assert actual_bytes == expected_bytes

            # Also verify service functions directly
            direct_list = await list_linkable_project_msas(session, project_id)
            assert len(direct_list) == 3
            direct_proj = await project_msa_conservation_onto_sequence(
                session,
                project_id,
                job_receipt_id,
                target_sequence=domain_with_ins,
            )
            assert direct_proj['matched_row_id'] == 'row_00000001'
            assert direct_proj['tracks'][15]['conservation_entropy'] is None
    finally:
        await engine.dispose()


def test_conservation_bridge_fallback_loader(monkeypatch):
    """Verify safe source-path importlib fallback when installed wheel lacks column_conservation."""
    monkeypatch.setattr(bridge, '_formats_module', object())
    monkeypatch.setattr(bridge, '_FALLBACK_FORMATS_MODULE', None)
    fn = bridge._get_column_conservation()
    roster = parse('>a\nAC-X\n>b\nAC-A\n', 'fasta', 'protein')
    cols = fn(roster, molecule='protein')
    assert len(cols) == 4
    assert cols[0]['conservation_entropy'] == pytest.approx(1.0)
    assert cols[2]['conservation_entropy'] is None
    assert cols[3]['ambiguous_count'] == 1
    assert cols[3]['conservation_entropy'] == pytest.approx(1.0)
