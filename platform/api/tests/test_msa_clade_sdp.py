"""Unit and route tests for Family MSA Clade-Contrast SDP and Type I/II Divergence."""
from __future__ import annotations

import math
from pathlib import Path

import httpx
import pytest

from services.family_msa.conservation_bridge import (
    _partition_clade_rows,
    compute_clade_contrast,
)
from services.family_msa.read_model import AlignmentRow
from tests.test_msa_conservation_bridge import (
    _make_app,
    _make_experiment_store,
    _seed_job_result_receipt,
)


def _row(row_id: str, label: str, aligned: str) -> AlignmentRow:
    return AlignmentRow(row_id=row_id, label=label, aligned=aligned)


# ---------------------------------------------------------------------------
# 1. Pure math and classification unit tests
# ---------------------------------------------------------------------------

def test_clade_contrast_type_ii_type_i_conserved_variable_and_gaps():
    """Verify JSD, normalized entropy, divergence types, gaps, and ranking."""
    # Columns (1-based ref_pos 1..6):
    # pos 1: Type II switch (Clade A=100% K, Clade B=100% E) -> JSD=1.0
    # pos 2: Conserved shared (Clade A=100% A, Clade B=100% A) -> JSD=0.0
    # pos 3: Type I rate shift (Clade A=100% D, Clade B=C,G,S,T -> freq=0.25) -> JSD=1.0
    # pos 4: Type II switch with gaps ignored (Clade A=R,R,R,-, Clade B=Q,Q,-,Q) -> JSD=1.0
    # pos 5: Variable in both (Clade A=A,C,D,E, Clade B=A,C,D,E) -> JSD=0.0
    # pos 6: Partial Type II switch (Clade A=W,W,W,Y [0.75], Clade B=F,F,F,L [0.75])
    rows = [
        _row('r1', 'cladeA_01', 'KADRAW'),
        _row('r2', 'cladeA_02', 'KADRCW'),
        _row('r3', 'cladeA_03', 'KADRDW'),
        _row('r4', 'cladeA_04', 'KAD-EY'),
        _row('r5', 'cladeB_01', 'EACQAF'),
        _row('r6', 'cladeB_02', 'EAGQCF'),
        _row('r7', 'cladeB_03', 'EAS-DF'),
        _row('r8', 'cladeB_04', 'EATQEL'),
    ]
    normalized_positions = [
        {'aligned_pos': i + 1, 'residue': ch}
        for i, ch in enumerate('KADRAW')
    ]
    pos_idx_to_col = {i: i for i in range(6)}

    contrast = compute_clade_contrast(
        rows,
        normalized_positions=normalized_positions,
        pos_idx_to_col=pos_idx_to_col,
        molecule='protein',
        clade_a_label='Group Alpha',
        clade_b_label='Group Beta',
        clade_a_patterns=['^cladeA_'],
        clade_b_patterns=['^cladeB_'],
        interface_residues=[4, 2],
    )

    assert contrast['status'] == 'ok'
    assert contrast['clade_a_label'] == 'Group Alpha'
    assert contrast['clade_b_label'] == 'Group Beta'
    assert contrast['clade_a_count'] == 4
    assert contrast['clade_b_count'] == 4
    assert contrast['ambiguous_count'] == 0
    assert contrast['stats_toolkit_status'] == 'not_requested'
    assert contrast['stats_run_ref'] is None

    by_pos = {s['ref_pos']: s for s in contrast['sites']}

    # pos 1: Type II switch
    s1 = by_pos[1]
    assert s1['divergence_type'] == 'type_ii_switch'
    assert s1['jsd_score'] == pytest.approx(1.0)
    assert s1['clade_a_consensus'] == 'K'
    assert s1['clade_b_consensus'] == 'E'
    assert s1['clade_a_consensus_freq'] == pytest.approx(1.0)
    assert s1['clade_b_consensus_freq'] == pytest.approx(1.0)
    assert s1['clade_a_entropy'] == pytest.approx(0.0)
    assert s1['clade_b_entropy'] == pytest.approx(0.0)
    assert s1['is_interface'] is False

    # pos 2: Conserved shared (marked interface)
    s2 = by_pos[2]
    assert s2['divergence_type'] == 'conserved_shared'
    assert s2['jsd_score'] == pytest.approx(0.0)
    assert s2['is_interface'] is True

    # pos 3: Type I rate shift
    s3 = by_pos[3]
    assert s3['divergence_type'] == 'type_i_rate_shift'
    assert s3['clade_a_consensus'] == 'D'
    assert s3['clade_a_consensus_freq'] == pytest.approx(1.0)
    assert s3['clade_b_consensus_freq'] == pytest.approx(0.25)
    assert s3['clade_a_entropy'] == pytest.approx(0.0)
    expected_h_b = 2.0 / math.log2(20)
    assert s3['clade_b_entropy'] == pytest.approx(expected_h_b)
    assert s3['jsd_score'] == pytest.approx(1.0)

    # pos 4: Type II switch with gaps ignored, and marked interface -> must be rank 1
    s4 = by_pos[4]
    assert s4['divergence_type'] == 'type_ii_switch'
    assert s4['clade_a_consensus'] == 'R'
    assert s4['clade_b_consensus'] == 'Q'
    assert s4['clade_a_consensus_freq'] == pytest.approx(1.0)
    assert s4['clade_b_consensus_freq'] == pytest.approx(1.0)
    assert s4['jsd_score'] == pytest.approx(1.0)
    assert s4['is_interface'] is True
    assert s4['rank'] == 1

    # pos 5: Variable in both
    s5 = by_pos[5]
    assert s5['divergence_type'] == 'variable'
    assert s5['jsd_score'] == pytest.approx(0.0)

    # pos 6: Partial Type II switch (0.75 vs 0.75, disjoint)
    s6 = by_pos[6]
    assert s6['divergence_type'] == 'type_ii_switch'
    assert s6['clade_a_consensus'] == 'W'
    assert s6['clade_b_consensus'] == 'F'
    assert s6['clade_a_consensus_freq'] == pytest.approx(0.75)
    assert s6['clade_b_consensus_freq'] == pytest.approx(0.75)
    assert s6['jsd_score'] == pytest.approx(1.0)

    # Ranking: pos 4 (interface SDP) first; then non-interface SDPs (1, 6, 3); then interface non-SDP (2); then variable (5)
    ranked_positions = [s['ref_pos'] for s in contrast['sites']]
    assert ranked_positions[0] == 4
    assert set(ranked_positions[1:4]) == {1, 3, 6}
    assert ranked_positions[4] == 2
    assert ranked_positions[5] == 5
    assert [s['rank'] for s in contrast['sites']] == [1, 2, 3, 4, 5, 6]

    # molstar_jsd_values maps str(ref_pos) -> float
    assert set(contrast['molstar_jsd_values'].keys()) == {'1', '2', '3', '4', '5', '6'}
    assert contrast['molstar_jsd_values']['4'] == pytest.approx(1.0)
    assert contrast['molstar_jsd_values']['2'] == pytest.approx(0.0)


def test_type_i_rate_shift_entropy_delta_and_all_gap_column():
    """Verify Type I rate shift via |H_a - H_b| >= 0.35 and all-gap clade column safety."""
    # Clade A: 10 rows with 6x A, 4x C (freq=0.60, not >=0.70, H_a = 0.971 / log2(20) = 0.225)
    # Clade B: 10 rows with 10 distinct AAs (H_b = log2(10) / log2(20) = 0.768; |H_a - H_b| = 0.543 >= 0.35)
    # Col 2: Clade B all gaps -> jsd=0.0, divergence_type=variable, clade_b_entropy=None
    aas_b = 'ACDEFGHIKL'
    rows = []
    for i in range(10):
        res_a = 'A' if i < 6 else 'C'
        rows.append(_row(f'a{i}', f'grpA_{i}', f'{res_a}M'))
        rows.append(_row(f'b{i}', f'grpB_{i}', f'{aas_b[i]}-'))
    positions = [{'aligned_pos': 1, 'residue': 'A'}, {'aligned_pos': 2, 'residue': 'M'}]
    contrast = compute_clade_contrast(
        rows,
        normalized_positions=positions,
        pos_idx_to_col={0: 0, 1: 1},
        clade_a_patterns=['grpA_'],
        clade_b_patterns=['grpB_'],
    )
    by_pos = {s['ref_pos']: s for s in contrast['sites']}
    assert by_pos[1]['divergence_type'] == 'type_i_rate_shift'
    assert abs(by_pos[1]['clade_a_entropy'] - by_pos[1]['clade_b_entropy']) >= 0.35
    assert by_pos[2]['clade_b_entropy'] is None
    assert by_pos[2]['clade_b_consensus'] is None
    assert by_pos[2]['jsd_score'] == pytest.approx(0.0)
    assert by_pos[2]['divergence_type'] == 'variable'


def test_clade_split_regex_explicit_ids_dedup_and_ambiguous():
    """Verify combined regex + explicit ID matching, invalid regex fallback, and ambiguity exclusion."""
    rows = [
        _row('row_1', 'ortholog_alpha_1 [groupA]', 'AAA'),
        _row('row_2', 'ortholog_alpha_2', 'AAA'),
        _row('row_3', 'paralog_beta_1', 'KKK'),
        _row('row_4', 'paralog_beta_2', 'KKK'),
        _row('row_5', 'hybrid_alpha_beta', 'AKK'),
        _row('row_1', 'ortholog_alpha_1 [groupA]', 'AAA'),
        _row('row_6', 'unmatched_seq', 'DDD'),
    ]
    clade_a, clade_b, ambiguous = _partition_clade_rows(
        rows,
        clade_a_patterns=['[groupA', 'alpha'],
        clade_b_patterns=['BETA'],
        clade_a_sequence_ids=['row_2'],
        clade_b_sequence_ids=['paralog_beta_2'],
    )
    assert [r.row_id for r in clade_a] == ['row_1', 'row_2']
    assert [r.row_id for r in clade_b] == ['row_3', 'row_4']
    assert ambiguous == 1


def test_outgroup_polarity_all_states_and_missing_outgroup():
    """Verify ancestral_retained, derived_a, derived_b, divergent_both, and gap/missing outgroup."""
    rows = [
        _row('a1', 'setA_1', 'AKAKK'),
        _row('a2', 'setA_2', 'AKAKK'),
        _row('b1', 'setB_1', 'AAEEE'),
        _row('b2', 'setB_2', 'AAEEE'),
        _row('og', 'outgroup_root', 'AAAA-'),
    ]
    positions = [{'aligned_pos': i + 1, 'residue': ch} for i, ch in enumerate('AKAKK')]
    pos_map = {i: i for i in range(5)}

    contrast = compute_clade_contrast(
        rows,
        normalized_positions=positions,
        pos_idx_to_col=pos_map,
        clade_a_sequence_ids=['a1', 'a2'],
        clade_b_sequence_ids=['b1', 'b2'],
        outgroup_sequence_id='outgroup_root',
    )
    by_pos = {s['ref_pos']: s for s in contrast['sites']}
    assert by_pos[1]['outgroup_residue'] == 'A'
    assert by_pos[1]['outgroup_polarity'] == 'ancestral_retained'
    assert by_pos[2]['outgroup_residue'] == 'A'
    assert by_pos[2]['outgroup_polarity'] == 'derived_a'
    assert by_pos[3]['outgroup_residue'] == 'A'
    assert by_pos[3]['outgroup_polarity'] == 'derived_b'
    assert by_pos[4]['outgroup_residue'] == 'A'
    assert by_pos[4]['outgroup_polarity'] == 'divergent_both'
    assert by_pos[5]['outgroup_residue'] is None
    assert by_pos[5]['outgroup_polarity'] is None

    contrast_missing = compute_clade_contrast(
        rows,
        normalized_positions=positions,
        pos_idx_to_col=pos_map,
        clade_a_sequence_ids=['a1', 'a2'],
        clade_b_sequence_ids=['b1', 'b2'],
        outgroup_sequence_id='nonexistent_seq',
    )
    assert contrast_missing['status'] == 'ok'
    assert all(s['outgroup_residue'] is None and s['outgroup_polarity'] is None for s in contrast_missing['sites'])


def test_insufficient_sequences_degrades_gracefully():
    """Clade with <2 sequences reports cleanly in metadata without raising."""
    rows = [
        _row('a1', 'cladeA_only_one', 'AAAA'),
        _row('b1', 'cladeB_1', 'KKKK'),
        _row('b2', 'cladeB_2', 'KKKK'),
    ]
    positions = [{'aligned_pos': i + 1, 'residue': 'A'} for i in range(4)]
    contrast = compute_clade_contrast(
        rows,
        normalized_positions=positions,
        pos_idx_to_col={i: i for i in range(4)},
        clade_a_patterns=['cladeA'],
        clade_b_patterns=['cladeB'],
    )
    assert contrast['status'] == 'insufficient_sequences'
    assert contrast['clade_a_count'] == 1
    assert contrast['clade_b_count'] == 2
    assert contrast['sites'] == []
    assert contrast['molstar_jsd_values'] == {}
    assert contrast['warning'] is not None


# ---------------------------------------------------------------------------
# 2. FastAPI route integration tests (backward compat, SDP, Stats Toolkit)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_route_clade_contrast_and_stats_toolkit_degradation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    engine, sessions, project_id = await _make_experiment_store(tmp_path, monkeypatch)
    try:
        roster_rows = [
            {'row_id': 'row_a1', 'header': 'lineageA_sp1'},
            {'row_id': 'row_a2', 'header': 'lineageA_sp2'},
            {'row_id': 'row_a3', 'header': 'lineageA_sp3'},
            {'row_id': 'row_a4', 'header': 'lineageA_sp4'},
            {'row_id': 'row_b1', 'header': 'lineageB_sp1'},
            {'row_id': 'row_b2', 'header': 'lineageB_sp2'},
            {'row_id': 'row_b3', 'header': 'lineageB_sp3'},
            {'row_id': 'row_b4', 'header': 'lineageB_sp4'},
            {'row_id': 'row_og', 'header': 'basal_outgroup'},
        ]
        aligned_fasta = chr(10).join([
            '>row_a1', 'MKPLDAAARWFG',
            '>row_a2', 'MKPLDAAARWFG',
            '>row_a3', 'MKPLDAAARWFG',
            '>row_a4', 'MKPLDAAARWFG',
            '>row_b1', 'MEPLCAAAQWFG',
            '>row_b2', 'MEPLGAAAQWFG',
            '>row_b3', 'MEPLSAAAQWFG',
            '>row_b4', 'MEPLTAAAQWFG',
            '>row_og', 'MKPLDAAAQWFG',
            '',
        ])
        async with sessions() as session:
            receipt_id, _ = await _seed_job_result_receipt(
                session,
                project_id,
                receipt_id='rcpt-sdp-1',
                job_id='job-sdp-1',
                molecule='protein',
                roster_rows=roster_rows,
                aligned_fasta=aligned_fasta,
                title='Synthetic Clade SDP MSA',
            )

        app = _make_app(sessions)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as client:
            # 1) Backward compatibility: no clade fields -> clade_contrast is None
            resp_base = await client.post(
                f'/api/family-msa/projects/{project_id}/conservation-projection',
                headers={'x-test-actor': 'operator'},
                json={'receipt_id': receipt_id, 'target_sequence': 'MKPLDAAARWFG'},
            )
            assert resp_base.status_code == 200, resp_base.text
            base_data = resp_base.json()
            assert base_data['clade_contrast'] is None
            assert base_data['mapped_count'] == 12

            # 2) Full clade contrast + offline Stats Toolkit graceful degradation
            monkeypatch.setenv('BMS_STATS_TOOLKIT_URL', 'http://127.0.0.1:1')
            resp_sdp = await client.post(
                f'/api/family-msa/projects/{project_id}/conservation-projection',
                headers={'x-test-actor': 'operator'},
                json={
                    'receipt_id': receipt_id,
                    'target_sequence': 'MKPLDAAARWFG',
                    'clade_a_label': 'Lineage A',
                    'clade_b_label': 'Lineage B',
                    'clade_a_patterns': ['lineageA'],
                    'clade_b_sequence_ids': ['row_b1', 'row_b2', 'lineageB_sp3', 'lineageB_sp4'],
                    'interface_residues': [2, 6],
                    'outgroup_sequence_id': 'basal_outgroup',
                    'persist_to_stats_toolkit': True,
                },
            )
            assert resp_sdp.status_code == 200, resp_sdp.text
            sdp_data = resp_sdp.json()
            cc = sdp_data['clade_contrast']
            assert cc is not None
            assert cc['clade_a_label'] == 'Lineage A'
            assert cc['clade_b_label'] == 'Lineage B'
            assert cc['clade_a_count'] == 4
            assert cc['clade_b_count'] == 4
            assert cc['ambiguous_count'] == 0
            assert cc['stats_toolkit_status'] == 'unavailable'
            assert cc['stats_run_ref'] is None
            assert len(cc['sites']) == 12
            assert len(cc['molstar_jsd_values']) == 12

            # Interface Type II switch at pos 2 must be rank 1
            top_site = cc['sites'][0]
            assert top_site['rank'] == 1
            assert top_site['ref_pos'] == 2
            assert top_site['divergence_type'] == 'type_ii_switch'
            assert top_site['is_interface'] is True
            assert top_site['jsd_score'] == pytest.approx(1.0)
            assert top_site['outgroup_residue'] == 'K'
            assert top_site['outgroup_polarity'] == 'derived_b'

            by_pos = {s['ref_pos']: s for s in cc['sites']}
            assert by_pos[5]['divergence_type'] == 'type_i_rate_shift'
            assert by_pos[9]['divergence_type'] == 'type_ii_switch'
            assert by_pos[9]['outgroup_polarity'] == 'derived_a'

            # 3) Insufficient clade split (<2 sequences) returns 200 with base tracks intact
            resp_small = await client.post(
                f'/api/family-msa/projects/{project_id}/conservation-projection',
                headers={'x-test-actor': 'operator'},
                json={
                    'receipt_id': receipt_id,
                    'target_sequence': 'MKPLDAAARWFG',
                    'clade_a_sequence_ids': ['row_a1'],
                    'clade_b_patterns': ['lineageB'],
                    'persist_to_stats_toolkit': True,
                },
            )
            assert resp_small.status_code == 200, resp_small.text
            small_data = resp_small.json()
            assert small_data['mapped_count'] == 12
            assert small_data['clade_contrast']['status'] == 'insufficient_sequences'
            assert small_data['clade_contrast']['clade_a_count'] == 1
            assert small_data['clade_contrast']['clade_b_count'] == 4
            assert small_data['clade_contrast']['sites'] == []
            assert small_data['clade_contrast']['stats_toolkit_status'] == 'skipped'

            # 4) Online Stats Toolkit persistence path (mocked client)
            class _FakeStatsClient:
                def resolve_workspace_id(self) -> str:
                    return 'ws-test-1'

                def run_tool(self, workspace_id, tool_id, inputs, idempotency_key=None):
                    assert workspace_id == 'ws-test-1'
                    assert tool_id == 'descriptive.summary'
                    assert 'jsd_score' in inputs['columns']
                    assert len(inputs['columns']['jsd_score']) == 12
                    assert idempotency_key and idempotency_key.startswith('bms-msa-sdp-')
                    return (
                        {
                            'run_id': 'run-sdp-123',
                            'workspace_id': workspace_id,
                            'tool_id': tool_id,
                            'tool_version': '1.0.0',
                        },
                        {'ok': True},
                    )

            import services.stats_toolkit_client as stc

            monkeypatch.setattr(stc, 'get_stats_toolkit_client', lambda: _FakeStatsClient())
            resp_persisted = await client.post(
                f'/api/family-msa/projects/{project_id}/conservation-projection',
                headers={'x-test-actor': 'operator'},
                json={
                    'receipt_id': receipt_id,
                    'target_sequence': 'MKPLDAAARWFG',
                    'clade_a_patterns': ['lineageA'],
                    'clade_b_patterns': ['lineageB'],
                    'persist_to_stats_toolkit': True,
                },
            )
            assert resp_persisted.status_code == 200, resp_persisted.text
            p_cc = resp_persisted.json()['clade_contrast']
            assert p_cc['stats_toolkit_status'] == 'persisted'
            assert p_cc['stats_run_ref']['run_id'] == 'run-sdp-123'
            assert p_cc['stats_run_ref']['tool_id'] == 'descriptive.summary'
    finally:
        await engine.dispose()
