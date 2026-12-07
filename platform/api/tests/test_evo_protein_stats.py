'''Tests for R4 (calibration bands & seed spread), R6 (agnostic factor auto-suggest),
and R3-metric (outgroup polarity on paired compare) in BMS Protein Advanced Stats.
'''

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, Design, Job, ProjectJobCard, get_session
from experiment_database import get_experiment_session
from experiment_models import (
    ExperimentBase,
    ExperimentExternalEntityReceipt,
    ExperimentLaunchContext,
)
from routers.protein_stats import get_toolkit_client, router as protein_stats_router
from services.protein_advanced_stats import (
    FactorialCellSpec,
    FactorialMatrixRequest,
    PairedCompareEntry,
    PairedCompareRequest,
    SuggestFactorTableRequest,
    is_lower_is_better_metric,
    run_factorial_matrix,
    run_paired_compare,
    suggest_factor_table,
)
from tests.test_protein_advanced_stats import SchemaStrictFakeStatsToolkitClient


@pytest_asyncio.fixture
async def db_session():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


@pytest_asyncio.fixture
async def exp_session():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as conn:
        await conn.run_sync(ExperimentBase.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


def _build_test_app(
    session: AsyncSession,
    toolkit_client: Any,
    experiment_session: AsyncSession | None = None,
) -> FastAPI:
    app = FastAPI()
    app.include_router(protein_stats_router)

    async def _override_session():
        yield session

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_toolkit_client] = lambda: toolkit_client
    if experiment_session is not None:
        async def _override_exp_session():
            yield experiment_session

        app.dependency_overrides[get_experiment_session] = _override_exp_session
    return app


def _make_job(
    job_id: str,
    name: str,
    *,
    status: str = 'completed',
    params: dict[str, Any] | None = None,
    batch_name: str | None = None,
    parent_job_id: str | None = None,
) -> Job:
    return Job(
        id=job_id,
        name=name,
        status=status,
        model_id='boltz2',
        mode='complex_predict',
        params=params or {},
        batch_name=batch_name,
        parent_job_id=parent_job_id,
    )


def _make_seeded_designs(
    job_id: str,
    seed_values: list[float],
    *,
    metric_col: str = 'ipsae',
) -> list[Design]:
    designs: list[Design] = []
    for s_idx, val in enumerate(seed_values, start=1):
        kwargs: dict[str, Any] = {
            'id': f'{job_id}-s{s_idx}',
            'job_id': job_id,
            'name': f'{job_id}_seed{s_idx}_sample0',
            'pdb_path': f'/tmp/{job_id}_s{s_idx}.pdb',
            'confidence_metrics': {metric_col: val},
        }
        if hasattr(Design, metric_col):
            kwargs[metric_col] = val
        designs.append(Design(**kwargs))
    return designs


# ===========================================================================
# 0. Agnosticism Invariant Guard
# ===========================================================================


def test_production_code_is_protein_family_agnostic() -> None:
    api_root = Path(__file__).resolve().parents[1]
    forbidden_terms = ('myosin', 'gtd', 'rab11a', '4lx0', 'zebrafish')
    for rel in (
        'services/protein_advanced_stats.py',
        'routers/protein_stats.py',
    ):
        lowered = (api_root / rel).read_text(encoding='utf-8').lower()
        for term in forbidden_terms:
            assert term not in lowered, f'Forbidden protein-specific term {term!r} found in {rel}'


# ===========================================================================
# 1. R4: Calibration-Threshold & 5-Seed Spread Overlays on Factorial Matrix
# ===========================================================================


@pytest.mark.asyncio
async def test_r4_factorial_matrix_higher_is_better_bands_and_seed_spread(
    db_session: AsyncSession,
) -> None:
    cell_specs_data = [
        ('j-hi-1', 'EGFR_WT', 'VHH_01', [0.70, 0.75, 0.80, 0.85, 0.90]),
        ('j-mid-1', 'EGFR_WT', 'VHH_02', [0.56, 0.58, 0.60, 0.62, 0.64]),
        ('j-low-1', 'EGFR_Mut1', 'VHH_01', [0.20, 0.25, 0.30, 0.35, 0.40]),
        ('j-edge-1', 'EGFR_Mut1', 'VHH_02', [0.55, 0.55, 0.55, 0.55, 0.55]),
    ]
    for jid, r, c, svals in cell_specs_data:
        db_session.add(_make_job(jid, f'{r}__{c}'))
        db_session.add_all(_make_seeded_designs(jid, svals, metric_col='ipsae'))
    await db_session.commit()

    client = SchemaStrictFakeStatsToolkitClient()
    req = FactorialMatrixRequest(
        factor_rows=[
            FactorialCellSpec(job_id=jid, row_factor=r, col_factor=c)
            for jid, r, c, _ in cell_specs_data
        ],
        metric='ipsae',
        aggregation_unit='seed_mean',
        calibration_threshold=0.60,
    )
    res = await run_factorial_matrix(db_session, req, client=client)
    assert res.stats_toolkit_status in ('ready', 'partial')
    by_key = {(cell.row_factor, cell.col_factor): cell for cell in res.matrix_cells}

    c_hi = by_key[('EGFR_WT', 'VHH_01')]
    assert c_hi.calibration_band == 'above'
    assert c_hi.seed_values == [0.70, 0.75, 0.80, 0.85, 0.90]
    assert c_hi.seed_min == pytest.approx(0.70)
    assert c_hi.seed_max == pytest.approx(0.90)
    assert c_hi.seed_iqr == pytest.approx(0.10)

    c_mid = by_key[('EGFR_WT', 'VHH_02')]
    assert c_mid.calibration_band == 'gray_zone'
    assert c_mid.seed_min == pytest.approx(0.56)
    assert c_mid.seed_max == pytest.approx(0.64)
    assert c_mid.seed_iqr == pytest.approx(0.04)

    c_low = by_key[('EGFR_Mut1', 'VHH_01')]
    assert c_low.calibration_band == 'below'
    assert c_low.seed_min == pytest.approx(0.20)
    assert c_low.seed_max == pytest.approx(0.40)
    assert c_low.seed_iqr == pytest.approx(0.10)

    c_edge = by_key[('EGFR_Mut1', 'VHH_02')]
    assert c_edge.calibration_band == 'gray_zone'
    assert c_edge.seed_iqr == pytest.approx(0.0)

    # Without calibration_threshold -> calibration_band is None, seed spread still populated
    req_no_cal = FactorialMatrixRequest(
        factor_rows=req.factor_rows,
        metric='ipsae',
        aggregation_unit='design_sample',
    )
    res_no_cal = await run_factorial_matrix(db_session, req_no_cal, client=client)
    for cell in res_no_cal.matrix_cells:
        assert cell.calibration_band is None
        assert cell.seed_values is not None and len(cell.seed_values) == 5
        assert cell.seed_min is not None
        assert cell.seed_max is not None
        assert cell.seed_iqr is not None


@pytest.mark.asyncio
async def test_r4_factorial_matrix_lower_is_better_flips_calibration_bands(
    db_session: AsyncSession,
) -> None:
    assert is_lower_is_better_metric('pae') is True
    assert is_lower_is_better_metric('complex_ipde') is True
    assert is_lower_is_better_metric('rmsd') is True

    cell_specs_data = [
        ('j-pae-good', 'KinaseA', 'Inhibitor1', [3.0, 3.2, 3.5, 3.8, 4.0]),
        ('j-pae-gray', 'KinaseA', 'Inhibitor2', [4.6, 4.8, 5.0, 5.2, 5.4]),
        ('j-pae-bad', 'KinaseB', 'Inhibitor1', [6.0, 6.5, 7.0, 7.5, 8.0]),
        ('j-pae-bound', 'KinaseB', 'Inhibitor2', [4.5, 4.5, 4.5, 4.5, 4.5]),
    ]
    for jid, r, c, svals in cell_specs_data:
        db_session.add(_make_job(jid, f'{r}__{c}'))
        db_session.add_all(_make_seeded_designs(jid, svals, metric_col='pae'))
    await db_session.commit()

    client = SchemaStrictFakeStatsToolkitClient()
    app = _build_test_app(db_session, client)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url='http://test'
    ) as ac:
        resp = await ac.post(
            '/api/analytics/protein-stats/factorial-matrix',
            json={
                'factor_rows': [
                    {'job_id': jid, 'row_factor': r, 'col_factor': c}
                    for jid, r, c, _ in cell_specs_data
                ],
                'metric': 'pae',
                'calibration_threshold': 5.0,
                'calibration_gray_margin': 0.5,
            },
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    by_key = {(c['row_factor'], c['col_factor']): c for c in body['matrix_cells']}

    assert by_key[('KinaseA', 'Inhibitor1')]['calibration_band'] == 'above'
    assert by_key[('KinaseA', 'Inhibitor1')]['seed_min'] == pytest.approx(3.0)
    assert by_key[('KinaseA', 'Inhibitor1')]['seed_max'] == pytest.approx(4.0)
    assert by_key[('KinaseA', 'Inhibitor1')]['seed_iqr'] == pytest.approx(0.6)
    assert by_key[('KinaseA', 'Inhibitor2')]['calibration_band'] == 'gray_zone'
    assert by_key[('KinaseB', 'Inhibitor1')]['calibration_band'] == 'below'
    assert by_key[('KinaseB', 'Inhibitor2')]['calibration_band'] == 'above'


# ===========================================================================
# 2. R6: Agnostic Auto-Suggest Factor Table (Read-Only)
# ===========================================================================


@pytest.mark.asyncio
async def test_r6_suggest_factor_table_double_underscore_and_readonly(
    db_session: AsyncSession,
    exp_session: AsyncSession,
) -> None:
    project_id = 'proj-egfr-screen'
    jobs = [
        _make_job('j1', 'EGFR_WT__VHH_01'),
        _make_job('j2', 'EGFR_WT__VHH_02'),
        _make_job('j3', 'EGFR_Mut1__VHH_01'),
        _make_job('j4', 'EGFR_Mut1__VHH_02'),
        _make_job('j5', 'EGFR_Mut1__VHH_03', status='queued'),
    ]
    db_session.add_all(jobs)
    for idx, job in enumerate(jobs):
        db_session.add(
            ProjectJobCard(
                id=f'card-{idx}',
                project_id=project_id,
                name=job.name,
                model_id='boltz2',
                mode='complex_predict',
                native_route='/predict',
                active_job_id=job.id,
                run_history_job_ids=[job.id],
            )
        )
    await db_session.commit()

    exp_session.add(
        ExperimentLaunchContext(
            launch_context_id='lc-1',
            project_id=project_id,
            global_experiment_id='gexp-1',
            domain_experiment_id='dexp-1',
            source_receipt_id='src-1',
            return_uri='/projects/proj-egfr-screen',
            canonical_job_id='j1',
            workflow_id='wf-1',
            expires_at='2099-01-01T00:00:00Z',
        )
    )
    await exp_session.commit()

    jobs_before = (await db_session.execute(select(func.count(Job.id)))).scalar_one()
    cards_before = (await db_session.execute(select(func.count(ProjectJobCard.id)))).scalar_one()
    lc_before = (
        await exp_session.execute(select(func.count(ExperimentLaunchContext.launch_context_id)))
    ).scalar_one()

    client = SchemaStrictFakeStatsToolkitClient()
    app = _build_test_app(db_session, client, experiment_session=exp_session)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url='http://test'
    ) as ac:
        resp = await ac.post(
            '/api/analytics/protein-stats/suggest-factor-table',
            json={'project_id': project_id, 'include_completed_only': True},
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data['project_id'] == project_id
    assert data['strategy'] == 'name_separator:__'
    assert data['row_factors'] == ['EGFR_WT', 'EGFR_Mut1']
    assert data['col_factors'] == ['VHH_01', 'VHH_02']
    assert data['unmatched_job_ids'] == []
    assert len(data['suggested_rows']) == 4
    assert all(row['expected_positive'] is None for row in data['suggested_rows'])
    assert '2x2' in data['confidence_note']

    # Strictly read-only: zero DB writes
    assert (await db_session.execute(select(func.count(Job.id)))).scalar_one() == jobs_before
    assert (await db_session.execute(select(func.count(ProjectJobCard.id)))).scalar_one() == cards_before
    assert (
        await exp_session.execute(select(func.count(ExperimentLaunchContext.launch_context_id)))
    ).scalar_one() == lc_before

    # With include_completed_only=False, queued j5 is included
    res_all = await suggest_factor_table(
        db_session,
        SuggestFactorTableRequest(project_id=project_id, include_completed_only=False),
        experiment_session=exp_session,
    )
    assert len(res_all.suggested_rows) == 5
    assert 'VHH_03' in res_all.col_factors


@pytest.mark.asyncio
async def test_r6_suggest_factor_table_cross_separator_and_unmatched(
    db_session: AsyncSession,
) -> None:
    project_id = 'proj-kinase-panel'
    jobs = [
        _make_job('k1', 'KinaseA_x_Inhibitor1'),
        _make_job('k2', 'KinaseA_x_Inhibitor2'),
        _make_job('k3', 'KinaseB_x_Inhibitor1'),
        _make_job('k4', 'KinaseB_x_Inhibitor2'),
        _make_job('k5', 'StandaloneControlMonomer'),
    ]
    db_session.add_all(jobs)
    await db_session.commit()

    res = await suggest_factor_table(
        db_session,
        SuggestFactorTableRequest(
            project_id=project_id,
            job_ids=['k1', 'k2', 'k3', 'k4', 'k5'],
        ),
    )
    assert res.strategy == 'name_separator:_x_'
    assert res.row_factors == ['KinaseA', 'KinaseB']
    assert res.col_factors == ['Inhibitor1', 'Inhibitor2']
    assert len(res.suggested_rows) == 4
    assert res.unmatched_job_ids == ['k5']


@pytest.mark.asyncio
async def test_r6_suggest_factor_table_chain_entities_from_params(
    db_session: AsyncSession,
    exp_session: AsyncSession,
) -> None:
    project_id = 'proj-chain-entities'
    pairs = [
        ('c1', 'run-alpha', 'ReceptorAlpha', 'NanobodyX'),
        ('c2', 'run-beta', 'ReceptorAlpha', 'NanobodyY'),
        ('c3', 'run-gamma', 'ReceptorBeta', 'NanobodyX'),
        ('c4', 'run-delta', 'ReceptorBeta', 'NanobodyY'),
    ]
    for jid, jname, chain_a, chain_b in pairs:
        db_session.add(
            _make_job(
                jid,
                jname,
                params={
                    'sequences': [
                        {'protein': {'id': 'A', 'name': chain_a, 'sequence': 'M' * 40}},
                        {'protein': {'id': 'B', 'name': chain_b, 'sequence': 'A' * 40}},
                    ]
                },
            )
        )
        exp_session.add(
            ExperimentExternalEntityReceipt(
                id=f'rec-{jid}',
                resource_id=f'res-{jid}',
                workspace_id=project_id,
                store_id='core',
                entity_kind='job',
                entity_id=jid,
                generation_or_revision='1',
                content_digest='0' * 64,
            )
        )
    await db_session.commit()
    await exp_session.commit()

    res = await suggest_factor_table(
        db_session,
        SuggestFactorTableRequest(project_id=project_id),
        experiment_session=exp_session,
    )
    assert res.strategy == 'chain_entities'
    assert res.row_factors == ['ReceptorAlpha', 'ReceptorBeta']
    assert res.col_factors == ['NanobodyX', 'NanobodyY']
    assert len(res.suggested_rows) == 4
    assert res.unmatched_job_ids == []


# ===========================================================================
# 3. R3-metric: Optional Outgroup Polarity on Paired Compare
# ===========================================================================


@pytest.mark.asyncio
async def test_r3_paired_compare_outgroup_job_polarity_all_four_states(
    db_session: AsyncSession,
) -> None:
    db_session.add(_make_job('og-job', 'Outgroup_Ref'))
    db_session.add_all(_make_seeded_designs('og-job', [0.48, 0.50, 0.52], metric_col='iptm'))
    await db_session.commit()

    client = SchemaStrictFakeStatsToolkitClient()
    req = PairedCompareRequest(
        label_a='Ortholog A',
        label_b='Ortholog B',
        metric='iptm',
        outgroup_tolerance=0.05,
        pairs=[
            PairedCompareEntry(pair_id='p1', value_a=0.51, value_b=0.49, outgroup_job_id='og-job'),
            PairedCompareEntry(pair_id='p2', value_a=0.80, value_b=0.52, outgroup_job_id='og-job'),
            PairedCompareEntry(pair_id='p3', value_a=0.48, value_b=0.85, outgroup_job_id='og-job'),
            PairedCompareEntry(pair_id='p4', value_a=0.20, value_b=0.90, outgroup_job_id='og-job'),
        ],
    )
    res = await run_paired_compare(db_session, req, client=client)
    assert res.stats_toolkit_status == 'ready'
    assert 'descriptive.summary' in res.tools_invoked
    by_id = {p.pair_id: p for p in res.pairs}

    assert by_id['p1'].outgroup_value == pytest.approx(0.50)
    assert by_id['p1'].delta_a_vs_outgroup == pytest.approx(0.01)
    assert by_id['p1'].delta_b_vs_outgroup == pytest.approx(-0.01)
    assert by_id['p1'].polarity == 'ancestral_retained'

    assert by_id['p2'].delta_a_vs_outgroup == pytest.approx(0.30)
    assert by_id['p2'].delta_b_vs_outgroup == pytest.approx(0.02)
    assert by_id['p2'].polarity == 'derived_a'

    assert by_id['p3'].delta_a_vs_outgroup == pytest.approx(-0.02)
    assert by_id['p3'].delta_b_vs_outgroup == pytest.approx(0.35)
    assert by_id['p3'].polarity == 'derived_b'

    assert by_id['p4'].delta_a_vs_outgroup == pytest.approx(-0.30)
    assert by_id['p4'].delta_b_vs_outgroup == pytest.approx(0.40)
    assert by_id['p4'].polarity == 'divergent_both'


@pytest.mark.asyncio
async def test_r3_paired_compare_top_level_outgroup_reference_and_backward_compat(
    db_session: AsyncSession,
) -> None:
    client = SchemaStrictFakeStatsToolkitClient()
    app = _build_test_app(db_session, client)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url='http://test'
    ) as ac:
        resp = await ac.post(
            '/api/analytics/protein-stats/paired-compare',
            json={
                'label_a': 'State A',
                'label_b': 'State B',
                'metric': 'ipsae',
                'outgroup_reference_value': 0.40,
                'pairs': [
                    {'pair_id': 'x1', 'value_a': 0.42, 'value_b': 0.72},
                    {'pair_id': 'x2', 'value_a': 0.41, 'value_b': 0.39},
                ],
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        pts = {p['pair_id']: p for p in body['pairs']}
        assert pts['x1']['outgroup_value'] == pytest.approx(0.40)
        assert pts['x1']['polarity'] == 'derived_b'
        assert pts['x2']['polarity'] == 'ancestral_retained'

        resp_legacy = await ac.post(
            '/api/analytics/protein-stats/paired-compare',
            json={
                'pairs': [
                    {'pair_id': 'l1', 'value_a': 0.42, 'value_b': 0.72},
                    {'pair_id': 'l2', 'value_a': 0.50, 'value_b': 0.65},
                ],
            },
        )
        assert resp_legacy.status_code == 200, resp_legacy.text
        for pt in resp_legacy.json()['pairs']:
            assert pt['outgroup_value'] is None
            assert pt['delta_a_vs_outgroup'] is None
            assert pt['delta_b_vs_outgroup'] is None
            assert pt['polarity'] is None
