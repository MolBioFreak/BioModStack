from __future__ import annotations

import math
from typing import Any

import httpx
import pytest

from services.md.results import (
    MAX_CONVERGENCE_ACF_LAGS,
    MAX_CONVERGENCE_BLOCK_CURVE_POINTS,
    _compute_replica_convergence_diagnostics,
    _format_convergence_replica,
    read_persisted_md_convergence_diagnostics,
)
from services.stats_toolkit_client import StatsToolkitClient


def _base_diag(**extra: Any) -> dict[str, Any]:
    return {
        'n': 64,
        'mean': 1.45,
        'std': 0.12,
        'naive_sem': 0.015,
        'block_sem': 0.031,
        'tau_int': 1.8,
        'statistical_inefficiency': 4.6,
        'effective_sample_size': 13.9,
        'geweke_z': 0.35,
        'geweke_p_value': 0.72,
        'changepoint_time': 40.0,
        'equilibrated_after_index': 0,
        'drift_slope': 0.0002,
        'drift_p_value': 0.81,
        'converged': True,
        'method_version': '1.0.0',
        **extra,
    }


def test_format_convergence_replica_passes_through_block_curve_and_acf_lags() -> None:
    block_curve = [
        {'block_size': 1, 'n_blocks': 64, 'block_sem': 0.015, 'sem_error': 0.0013},
        {'block_size': 2, 'n_blocks': 32, 'block_sem': 0.021, 'sem_error': 0.0027},
        {'block_size': 4, 'n_blocks': 16, 'block_sem': 0.029, 'sem_error': 0.0053},
        {'block_size': 8, 'n_blocks': 8, 'block_sem': 0.031, 'sem_error': 0.0083},
    ]
    acf_lags = [1.0, 0.62, 0.31, 0.14, 0.02, -0.05]
    run_ref = {'run_id': 'sr-conv-1', 'tool_id': 'timeseries.convergence_diagnostics'}

    rep = _format_convergence_replica(0, _base_diag(block_curve=block_curve, acf_lags=acf_lags), run_ref)

    assert rep['replica'] == 0
    assert rep['n_frames'] == 64
    assert rep['converged'] is True
    assert rep['stats_run'] == run_ref
    assert rep['block_curve'] == block_curve
    assert rep['acf_lags'] == acf_lags


def test_format_convergence_replica_omits_curves_for_legacy_payloads() -> None:
    run_ref = {'run_id': 'sr-legacy-1', 'tool_id': 'timeseries.convergence_diagnostics'}

    legacy = _format_convergence_replica(0, _base_diag(), run_ref)
    assert 'block_curve' not in legacy
    assert 'acf_lags' not in legacy
    assert legacy['block_sem'] == pytest.approx(0.031)
    assert legacy['naive_sem'] == pytest.approx(0.015)

    explicit_empty = _format_convergence_replica(
        1, _base_diag(block_curve=[], acf_lags=None), run_ref
    )
    assert 'block_curve' not in explicit_empty
    assert 'acf_lags' not in explicit_empty


def test_format_convergence_replica_sanitizes_and_bounds_curves() -> None:
    bad_curve = [
        {'block_size': 1, 'n_blocks': 64, 'block_sem': 0.015, 'sem_error': 0.001},
        {'block_size': 0, 'n_blocks': 64, 'block_sem': 0.015, 'sem_error': 0.001},
        {'block_size': True, 'n_blocks': 32, 'block_sem': 0.02, 'sem_error': 0.002},
        {'block_size': 2, 'n_blocks': 32, 'block_sem': math.nan, 'sem_error': 0.002},
        {'block_size': 4, 'n_blocks': 16, 'block_sem': 0.028, 'sem_error': math.inf},
        {'block_size': 8, 'n_blocks': 8, 'block_sem': -0.01, 'sem_error': 0.003},
        {'block_size': 16, 'block_sem': 0.032},
        'not-a-dict',
    ]
    # acf_lags stops before non-finite entries so lag index semantics stay intact
    bad_acf = [1.0, 0.5, math.nan, 0.2]

    rep = _format_convergence_replica(0, _base_diag(block_curve=bad_curve, acf_lags=bad_acf), None)
    assert rep['block_curve'] == [
        {'block_size': 1, 'n_blocks': 64, 'block_sem': 0.015, 'sem_error': 0.001},
        {'block_size': 16, 'block_sem': 0.032},
    ]
    assert rep['acf_lags'] == [1.0, 0.5]

    overlong_curve = [
        {'block_size': i + 1, 'n_blocks': 200 - i, 'block_sem': 0.01 + 0.001 * i, 'sem_error': 0.001}
        for i in range(MAX_CONVERGENCE_BLOCK_CURVE_POINTS + 20)
    ]
    overlong_acf = [1.0 / (i + 1) for i in range(MAX_CONVERGENCE_ACF_LAGS + 20)]
    bounded = _format_convergence_replica(
        0, _base_diag(block_curve=overlong_curve, acf_lags=overlong_acf), None
    )
    assert len(bounded['block_curve']) == MAX_CONVERGENCE_BLOCK_CURVE_POINTS
    assert len(bounded['acf_lags']) == MAX_CONVERGENCE_ACF_LAGS


def test_compute_and_persisted_convergence_preserve_curves(monkeypatch: pytest.MonkeyPatch) -> None:
    curve_payload = [
        {'block_size': 1, 'n_blocks': 20, 'block_sem': 0.018, 'sem_error': 0.0029},
        {'block_size': 2, 'n_blocks': 10, 'block_sem': 0.024, 'sem_error': 0.0056},
        {'block_size': 4, 'n_blocks': 5, 'block_sem': 0.027, 'sem_error': 0.0095},
    ]
    acf_payload = [1.0, 0.45, 0.18, 0.04, -0.02]
    stored_diag = _base_diag(n=20, block_curve=curve_payload, acf_lags=acf_payload)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == '/api/v1/workspaces':
            return httpx.Response(200, json={'workspaces': [{'workspace_id': 'ws-conv', 'name': 'BioModStack analyses'}]})
        if request.method == 'POST' and request.url.path == '/api/v1/runs':
            return httpx.Response(
                200,
                json={
                    'run_id': 'run-curve-1',
                    'workspace_id': 'ws-conv',
                    'tool_id': 'timeseries.convergence_diagnostics',
                    'status': 'completed',
                    'result': stored_diag,
                },
            )
        if request.method == 'GET' and request.url.path == '/api/v1/runs/run-curve-1':
            return httpx.Response(
                200,
                json={
                    'run_id': 'run-curve-1',
                    'workspace_id': 'ws-conv',
                    'tool_id': 'timeseries.convergence_diagnostics',
                    'status': 'completed',
                    'result': stored_diag,
                },
            )
        return httpx.Response(404)

    client = StatsToolkitClient(base_url='http://stats.test', transport=httpx.MockTransport(handler))
    monkeypatch.setattr('services.stats_toolkit_client.get_stats_toolkit_client', lambda **_: client)

    points = [
        {'time_ps': float((i + 1) * 10), 'rmsd_angstrom': 1.2 + 0.04 * (i % 4)}
        for i in range(20)
    ]
    computed = _compute_replica_convergence_diagnostics([{'replica': 0, 'points': points}])
    assert computed is not None
    assert computed['status'] == 'available'
    assert computed['replicas'][0]['block_curve'] == curve_payload
    assert computed['replicas'][0]['acf_lags'] == acf_payload

    persisted = read_persisted_md_convergence_diagnostics(
        {
            'stats_run': computed['stats_run'],
            'stats_runs': computed['stats_runs'],
            'replica_runs': [{'replica': 0, 'stats_run': computed['stats_run']}],
        }
    )
    assert persisted['status'] == 'available'
    assert persisted['replicas'][0]['block_curve'] == curve_payload
    assert persisted['replicas'][0]['acf_lags'] == acf_payload
