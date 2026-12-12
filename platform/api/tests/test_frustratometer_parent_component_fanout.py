'''Regression tests for local component-runtime PyTorch Frustratometer parent fanout
and relative bms_results owned-structure path resolution.'''
from __future__ import annotations

import base64
import hashlib
import json
import shutil
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import BackgroundTasks, FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from component_runtime import ComponentRequest, SourceIdentity
from database import AnalysisRun, Base, Job, get_session
from experiment_database import get_experiment_session
from routers import frustratometer as frustratometer_router
from schemas import JobCreate
from scripts.lib.frustratometer_contract import CONTRACT, DIRECTORY, MODEL_ID
from services import analysis_runs, analysis_subprocess, canonical_json, nextflow, stats_toolkit_client
from services.frustratometer import jobs as frustra_jobs
from services.job_requests import normalize_job_request
from services.remote_execution.targets import selected_plan_target_resources
from test_frustratometer_backend import _stage_fixture_publication
from test_frustratometer_cutover_acceptance import (
    CUSTOM_SETTINGS,
    GAPPED_MULTICHAIN_DIR,
    _assert_custom_settings,
    _cli_flag_value,
    _make_fake_submit,
    _setup_isolated_env,
)


def _build_parent_component_context(
    env: dict[str, Path],
    artifact_root: Path,
    parent_id: str,
):
    req = JobCreate(
        name='Parent Structure Prediction + Frustra',
        model_id='boltz2',
        mode='predict',
        params={
            'sequence': 'MKTAYIAKQRQISFVKSHFSRQLEERLGLIEVQAPILSRVGDGTQDNLSGAEKAVQVKVKALP',
            'run_frustratometer': True,
            'frustratometer_settings': CUSTOM_SETTINGS,
        },
    )
    norm = normalize_job_request(req)
    artifact_root.mkdir(parents=True, exist_ok=True)
    parent_inv = nextflow.compile_nextflow_invocation(
        norm.model_id,
        norm.mode,
        dict(norm.params),
        str(artifact_root),
        job_id=parent_id,
        source_identity=SourceIdentity('a' * 40, 'b' * 40),
        execution_context=nextflow.NativeCompilerExecutionContext(
            gpu_id=0, gpu_ids=(0,), anarcii_execution_mode='cpu'
        ),
    )
    assert parent_inv.execution_plan is not None
    assert parent_inv.execution_plan.complete, parent_inv.execution_plan.blockers
    resources = selected_plan_target_resources(
        SimpleNamespace(id='local'), parent_inv.execution_plan, gpu_ids=[0], scratch_bytes=0
    )
    resources.update(gpu_id=0, admission_required=False)
    parent_job = SimpleNamespace(
        id=parent_id,
        root_job_id=None,
        model_id=norm.model_id,
        mode=norm.mode,
        params=dict(norm.params),
        provenance={},
        status='running',
        assigned_gpu=0,
        execution_target_id=None,
        child_output_dir=None,
    )
    context = nextflow.component_launch_context(
        parent_inv,
        parent_job,
        command=parent_inv.command,
        context_path=artifact_root / 'context.json',
        artifact_root=artifact_root,
        working_directory=artifact_root,
        attempt_id='frustra-attempt',
        target_id='local',
        lease_id='frustra-lease',
        resources=resources,
    )
    return parent_inv, context


def test_local_fanout_payload_validates_against_strict_job_create(tmp_path: Path, monkeypatch):
    env = _setup_isolated_env(tmp_path, monkeypatch)
    out_dir = env['results'] / 'parent-fanout'
    out_dir.mkdir(parents=True)
    fixture_pdb = GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb'
    staged_dir = tmp_path / 'candidate_cand_01'
    staged_dir.mkdir()
    shutil.copy2(fixture_pdb, staged_dir / 'gapped_multichain.pdb')
    (staged_dir / 'candidate_meta.json').write_text(
        json.dumps({'candidate_id': 'cand_01', 'parent_job_id': 'parent-job-1'}),
        encoding='utf-8',
    )
    settings_b64 = base64.b64encode(canonical_json.canonical_json_bytes(CUSTOM_SETTINGS)).decode('ascii')

    import child_job_utils
    import run_frustratometer_parent_fanout as fanout_mod

    submitted_payloads: list[dict] = []
    monkeypatch.setattr(
        fanout_mod,
        '_submit_local_child',
        lambda payload, **kw: (submitted_payloads.append(payload), 'component:abc123def456')[1],
    )
    monkeypatch.setattr(child_job_utils, 'component_runtime_enabled', lambda: False)
    monkeypatch.setattr(
        child_job_utils,
        'fetch_children_status',
        lambda parent_id, stage, api_url='': {
            'children': [{'id': 'component:abc123def456', 'status': 'completed', 'output_dir': str(out_dir)}]
        },
    )
    receipt_out = tmp_path / 'frustratometer_parent_receipt.json'
    rc = fanout_mod.main([
        '--mode', 'local',
        '--parent-job-id', 'parent-job-1',
        '--parent-workflow-id', 'structure_prediction',
        '--parent-out-dir', str(out_dir),
        '--settings-base64', settings_b64,
        '--receipt-out', str(receipt_out),
        '--candidate-dirs', str(staged_dir),
    ])
    assert rc == 0
    assert len(submitted_payloads) == 1
    payload = submitted_payloads[0]
    assert 'stage_family' not in payload

    validated = JobCreate.model_validate(payload)
    normalized = normalize_job_request(validated)
    assert normalized.model_id == MODEL_ID
    assert normalized.mode == 'analyze'
    assert normalized.parent_job_id == 'parent-job-1'
    assert normalized.child_stage == MODEL_ID
    _assert_custom_settings(normalized.params)

    with pytest.raises(ValidationError):
        JobCreate.model_validate({**payload, 'stage_family': MODEL_ID})


def test_compile_component_nextflow_invocation_materializes_frustratometer_and_is_idempotent(
    tmp_path: Path,
    monkeypatch,
):
    env = _setup_isolated_env(tmp_path, monkeypatch, set_sif_env=False)
    parent_id = 'parent-comp-1'
    # Attempt artifact_root intentionally lives outside get_results_dir()
    artifact_root = tmp_path / 'attempt-outside-results'
    _parent_inv, context = _build_parent_component_context(env, artifact_root, parent_id)

    child_input_dir = (
        artifact_root / 'frustratometer' / 'child_inputs'
        / hashlib.sha256(parent_id.encode('utf-8')).hexdigest()
        / 'cand_01'
    )
    child_input_dir.mkdir(parents=True)
    src_pdb = child_input_dir / 'gapped_multichain.pdb'
    shutil.copy2(GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb', src_pdb)
    expected_sha = hashlib.sha256(src_pdb.read_bytes()).hexdigest()

    payload = {
        'name': 'PyTorch Frustratometer (cand_01)',
        'model_id': MODEL_ID,
        'mode': 'analyze',
        'params': {
            'target_pdb': str(src_pdb),
            **CUSTOM_SETTINGS,
            'source_kind': 'workflow_candidate',
            'source_job_id': parent_id,
            'source_metadata': {'candidate_id': 'cand_01', 'source_sha256': expected_sha},
        },
        'parent_job_id': parent_id,
        'child_stage': MODEL_ID,
    }
    request = ComponentRequest.capture(
        parent_job_id=parent_id,
        stage=MODEL_ID,
        child_key='cand_01',
        payload=payload,
    )
    child_out = artifact_root / 'components' / request.component_id.replace(':', '-')
    child_ctx = {
        **context,
        'child_id': request.component_id,
        'child_output_dir': str(child_out),
    }

    inv1 = nextflow.compile_component_nextflow_invocation(request, child_ctx)
    assert inv1.entrypoint == 'workflows/frustratometer_analysis.nf'
    assert inv1.execution_plan is not None and inv1.execution_plan.complete, inv1.execution_plan.blockers
    req_path = Path(inv1.native_parameters['frustratometer_request'])
    inp_path = Path(inv1.native_parameters['frustratometer_input'])
    prep_dir = child_out / 'inputs' / 'frustratometer-analysis'
    assert req_path == (prep_dir / 'request.json').resolve()
    assert inp_path.parent == prep_dir.resolve()
    assert req_path.is_file() and inp_path.is_file()
    assert _cli_flag_value(list(inv1.command), '--frustratometer_request') == str(req_path)
    assert _cli_flag_value(list(inv1.command), '--frustratometer_input') == str(inp_path)
    req_doc = json.loads(req_path.read_text(encoding='utf-8'))
    assert req_doc['contract'] == CONTRACT
    _assert_custom_settings(req_doc['settings'])
    assert req_doc['source']['sha256'] == expected_sha
    assert req_doc['source']['requested_path'] == str(src_pdb)

    # Second compile against the same component prep_dir must be idempotent
    inv2 = nextflow.compile_component_nextflow_invocation(request, child_ctx)
    assert inv2.native_parameters['frustratometer_request'] == str(req_path)
    assert inv2.native_parameters['frustratometer_input'] == str(inp_path)
    assert inv2.command == inv1.command

    # Mutating source bytes on disk must fail closed on re-compile
    src_pdb.write_bytes(src_pdb.read_bytes() + bytes([10]) + b'REMARK tampered' + bytes([10]))
    with pytest.raises(ValueError, match='changed since preparation'):
        nextflow.compile_component_nextflow_invocation(request, child_ctx)

    # target_pdb outside allowed roots must be rejected
    outside_pdb = tmp_path / 'outside_forbidden.pdb'
    shutil.copy2(GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb', outside_pdb)
    bad_payload = {**payload, 'params': {**payload['params'], 'target_pdb': str(outside_pdb)}}
    bad_req = ComponentRequest.capture(
        parent_job_id=parent_id, stage=MODEL_ID, child_key='cand_outside', payload=bad_payload
    )
    bad_out = artifact_root / 'components' / bad_req.component_id.replace(':', '-')
    with pytest.raises(ValueError, match='outside approved roots'):
        nextflow.compile_component_nextflow_invocation(
            bad_req, {**context, 'child_id': bad_req.component_id, 'child_output_dir': str(bad_out)}
        )

    # Symlink target_pdb escaping allowed roots must also be rejected
    symlink_pdb = child_input_dir / 'escape_link.pdb'
    symlink_pdb.symlink_to(outside_pdb)
    sym_payload = {**payload, 'params': {**payload['params'], 'target_pdb': str(symlink_pdb)}}
    sym_req = ComponentRequest.capture(
        parent_job_id=parent_id, stage=MODEL_ID, child_key='cand_symlink', payload=sym_payload
    )
    sym_out = artifact_root / 'components' / sym_req.component_id.replace(':', '-')
    with pytest.raises(ValueError, match='outside approved roots'):
        nextflow.compile_component_nextflow_invocation(
            sym_req, {**context, 'child_id': sym_req.component_id, 'child_output_dir': str(sym_out)}
        )

    # Symlinked prep_dir must be rejected
    sym_prep_req = ComponentRequest.capture(
        parent_job_id=parent_id, stage=MODEL_ID, child_key='cand_sym_prep',
        payload={**payload, 'params': {**payload['params'], 'target_pdb': str(env['inputs'] / 'valid_for_sym.pdb')}},
    )
    shutil.copy2(GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb', env['inputs'] / 'valid_for_sym.pdb')
    sym_prep_out = artifact_root / 'components' / sym_prep_req.component_id.replace(':', '-')
    (sym_prep_out / 'inputs').mkdir(parents=True)
    (sym_prep_out / 'inputs' / 'frustratometer-analysis').symlink_to(tmp_path)
    with pytest.raises(ValueError, match='symlink'):
        nextflow.compile_component_nextflow_invocation(
            sym_prep_req, {**context, 'child_id': sym_prep_req.component_id, 'child_output_dir': str(sym_prep_out)}
        )


@pytest.mark.asyncio
async def test_component_runtime_local_child_results_lookup_summary_recompute_and_security(
    tmp_path: Path,
    monkeypatch,
):
    data_root = tmp_path / 'data'
    results_dir = data_root / 'bms_results'
    results_dir.mkdir(parents=True)
    monkeypatch.setenv('BMS_DATA', str(data_root))

    db_uri = f'sqlite+aiosqlite:///{tmp_path / f"comp_{uuid.uuid4().hex[:8]}.db"}'
    engine = create_async_engine(db_uri)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, expire_on_commit=False)

    parent_id = str(uuid.uuid4())
    parent_root = results_dir / parent_id
    parent_root.mkdir(parents=True)

    comp_hash = 'a1b2c3d4e5f60718293a4b5c6d7e8f90'
    comp_child_id = f'component:{comp_hash}'
    comp_dir = parent_root / 'components' / comp_child_id.replace(':', '-')
    pub_dir = _stage_fixture_publication(comp_dir, 'pdb')

    # Outside publication used to verify symlink escape rejection
    outside_pub_parent = tmp_path / 'outside_component'
    _stage_fixture_publication(outside_pub_parent, 'pdb')
    (parent_root / 'components' / 'component-symlinked').symlink_to(outside_pub_parent)

    # Component dir missing run_receipt.json
    no_receipt_dir = parent_root / 'components' / 'component-noreceipt' / DIRECTORY
    no_receipt_dir.mkdir(parents=True)

    # Component dir with symlinked run_receipt.json
    sym_receipt_comp = parent_root / 'components' / 'component-symreceipt'
    sym_receipt_pub = _stage_fixture_publication(sym_receipt_comp, 'pdb')
    (sym_receipt_pub / 'run_receipt.json').unlink()
    (sym_receipt_pub / 'run_receipt.json').symlink_to(pub_dir / 'run_receipt.json')

    rows = [
        {
            'candidate_id': 'cand_comp_1',
            'status': 'completed',
            'source_filename': '1UBQ.pdb',
            'execution_mode': 'local',
            'child_job_id': comp_child_id,
        },
        {
            'candidate_id': 'bad_traversal',
            'status': 'completed',
            'source_filename': '1UBQ.pdb',
            'execution_mode': 'local',
            'child_job_id': 'component:../../outside_component',
        },
        {
            'candidate_id': 'bad_slash',
            'status': 'completed',
            'source_filename': '1UBQ.pdb',
            'execution_mode': 'local',
            'child_job_id': 'component:foo/bar',
        },
        {
            'candidate_id': 'bad_backslash',
            'status': 'completed',
            'source_filename': '1UBQ.pdb',
            'execution_mode': 'local',
            'child_job_id': 'component:foo' + chr(92) + 'bar',
        },
        {
            'candidate_id': 'bad_empty',
            'status': 'completed',
            'source_filename': '1UBQ.pdb',
            'execution_mode': 'local',
            'child_job_id': 'component:',
        },
        {
            'candidate_id': 'bad_symlink',
            'status': 'completed',
            'source_filename': '1UBQ.pdb',
            'execution_mode': 'local',
            'child_job_id': 'component:symlinked',
        },
        {
            'candidate_id': 'bad_noreceipt',
            'status': 'completed',
            'source_filename': '1UBQ.pdb',
            'execution_mode': 'local',
            'child_job_id': 'component:noreceipt',
        },
        {
            'candidate_id': 'bad_symreceipt',
            'status': 'completed',
            'source_filename': '1UBQ.pdb',
            'execution_mode': 'local',
            'child_job_id': 'component:symreceipt',
        },
    ]
    receipt = {
        'schema_name': 'bms_frustratometer_parent_receipt',
        'model_id': MODEL_ID,
        'parent_job_id': parent_id,
        'candidates': rows,
    }
    (parent_root / 'frustratometer_parent_receipt.json').write_text(json.dumps(receipt), encoding='utf-8')

    stored_stats = {
        'run-comp-1': {
            'columns': {
                'singleresidue': {
                    'mean': 0.15,
                    'median': 0.555555,
                    'std': 0.31,
                    'min': -2.1,
                    'max': 2.2,
                    'q1': -0.4,
                    'q3': 0.9,
                    'iqr': 1.3,
                    'histogram': {'bin_edges': [-2.1, 0.0, 2.2], 'counts': [30, 46]},
                }
            }
        }
    }
    rt_calls: list[dict] = []

    class FakeStatsClient:
        def resolve_workspace_id(self):
            return 'ws-comp'

        def run_tool(self, workspace_id, tool_name, inputs, *, idempotency_key=None):
            rt_calls.append({'ws': workspace_id, 'tool': tool_name, 'inputs': inputs, 'idem': idempotency_key})
            return ({'run_id': 'run-comp-1', 'workspace_id': workspace_id, 'tool_name': tool_name}, stored_stats['run-comp-1'])

        def read_run_outputs(self, rid):
            return stored_stats[rid]

    monkeypatch.setattr(stats_toolkit_client, 'get_stats_toolkit_client', lambda: FakeStatsClient())
    monkeypatch.setattr(analysis_subprocess, 'async_session', sf)
    monkeypatch.setattr(analysis_subprocess, 'resolve_allowed_path', lambda p: Path(p))
    monkeypatch.setattr(
        analysis_runs,
        'build_artifact_manifest_for_run',
        lambda run: {
            'root': str(tmp_path / 'acache' / str(run.id)),
            'summary_json': str(tmp_path / 'acache' / str(run.id) / 'summary.json'),
            'result_json': str(tmp_path / 'acache' / str(run.id) / 'result.json'),
        },
    )

    app = FastAPI()
    app.include_router(frustratometer_router.router)

    async def _session_dep():
        async with sf() as s:
            yield s

    app.dependency_overrides[get_session] = _session_dep

    try:
        async with sf() as s:
            s.add(Job(
                id=parent_id,
                name='Parent Boltz2 + Component Frustra',
                model_id='boltz2',
                mode='predict',
                params={},
                status='completed',
                queue_status='completed',
                output_dir=str(parent_root),
            ))
            await s.commit()

            # Direct service check: returns (parent_job, component_dir / DIRECTORY)
            resolved_job, resolved_dir = await frustra_jobs.load_frustratometer_job_output_root(
                s, parent_id, 'cand_comp_1'
            )
            assert resolved_job.id == parent_id
            assert resolved_dir.resolve() == pub_dir.resolve()

        url = f'/api/frustratometer/jobs/{parent_id}'
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as c:
            listed = (await c.get(url + '/fanout')).json()['candidates']
            assert listed[0]['candidate_id'] == 'cand_comp_1'

            params = {'candidate_id': 'cand_comp_1'}
            summary_resp = await c.get(url + '/summary', params=params)
            assert summary_resp.status_code == 200, summary_resp.text
            summary = summary_resp.json()
            assert summary['job_id'] == parent_id
            assert summary['prefix'] == '1UBQ.pdb'
            assert summary['stats_status'] == 'not_computed'

            residues_resp = await c.get(url + '/residues', params=params)
            assert residues_resp.status_code == 200
            assert len(residues_resp.json()['residues']) == 76

            struct_resp = await c.get(url + '/structure', params=params)
            assert struct_resp.status_code == 200
            assert struct_resp.content == (pub_dir / '1UBQ.done' / 'FrustrationData' / '1UBQ.pdb').read_bytes()

            art_resp = await c.get(url + '/artifacts/run_receipt.json', params=params)
            assert art_resp.status_code == 200
            assert art_resp.content == (pub_dir / 'run_receipt.json').read_bytes()

            # Recompute summary scopes AnalysisRun to (parent_job, candidate_id='cand_comp_1')
            recomp_resp = await c.post(
                url + '/summary/recompute',
                params=params,
                json={'histogram_bins': 12, 'shared_bins': False},
            )
            assert recomp_resp.status_code == 200, recomp_resp.text
            recomp = recomp_resp.json()
            run_id = recomp['run_id']
            assert recomp['subject_id'] == parent_id
            assert recomp['params']['candidate_id'] == 'cand_comp_1'

            async with sf() as s2:
                erc = await analysis_subprocess.execute_analysis_run_in_session(s2, run_id)
            assert erc == 0 and len(rt_calls) == 1

            async with sf() as s3:
                ar = await s3.get(AnalysisRun, run_id)
                assert ar is not None and ar.status == 'completed'
                assert (ar.params_json or {}).get('candidate_id') == 'cand_comp_1'

            ready_summary = (await c.get(url + '/summary', params=params)).json()
            assert ready_summary['stats_status'] == 'ready'
            assert ready_summary['mode_summaries']['singleresidue']['median_frst_index'] == 0.555555

            # All unsafe or incomplete component-child references must return 404
            for bad_cand in (
                'bad_traversal',
                'bad_slash',
                'bad_backslash',
                'bad_empty',
                'bad_symlink',
                'bad_noreceipt',
                'bad_symreceipt',
            ):
                resp = await c.get(url + '/summary', params={'candidate_id': bad_cand})
                assert resp.status_code == 404, f'Expected 404 for {bad_cand}, got {resp.status_code}'
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_inspect_owned_structure_resolves_relative_bms_results_and_rejects_traversal(
    tmp_path: Path,
    monkeypatch,
):
    data_root = tmp_path / 'data'
    results_dir = data_root / 'bms_results'
    job_dir = results_dir / 'job-rel-1'
    job_dir.mkdir(parents=True)
    rel_pdb = job_dir / 'model_0.pdb'
    shutil.copy2(GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb', rel_pdb)

    # Simulate process CWD being platform/api containing a decoy file with a matching relative path
    fake_cwd = tmp_path / 'fake_api_cwd'
    decoy_dir = fake_cwd / 'bms_results' / 'job-rel-1'
    decoy_dir.mkdir(parents=True)
    decoy_pdb = decoy_dir / 'cwd_only.pdb'
    shutil.copy2(GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb', decoy_pdb)

    outside_pdb = tmp_path / 'outside.pdb'
    shutil.copy2(GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb', outside_pdb)

    escape_link = job_dir / 'escape.pdb'
    escape_link.symlink_to(outside_pdb)

    monkeypatch.setenv('BMS_DATA', str(data_root))
    monkeypatch.delenv('BMS_RESULTS_DIR', raising=False)
    monkeypatch.delenv('BMS_RESULTS_ROOT', raising=False)
    monkeypatch.chdir(fake_cwd)

    # Relative bms_results/... resolves against get_data_root(), never process CWD
    info = frustra_jobs.inspect_owned_structure('bms_results/job-rel-1/model_0.pdb')
    assert info['path'] == str(rel_pdb.resolve())
    assert info['filename'] == 'model_0.pdb'
    assert info['residue_count'] > 0

    # A file existing only under process CWD must NOT be found
    with pytest.raises((FileNotFoundError, ValueError)):
        frustra_jobs.inspect_owned_structure('bms_results/job-rel-1/cwd_only.pdb')

    # Parent traversal and symlink escapes must be rejected
    with pytest.raises(ValueError):
        frustra_jobs.inspect_owned_structure('../outside.pdb')
    with pytest.raises(ValueError):
        frustra_jobs.inspect_owned_structure('bms_results/../../outside.pdb')
    with pytest.raises(ValueError):
        frustra_jobs.inspect_owned_structure('bms_results/job-rel-1/escape.pdb')
    with pytest.raises(ValueError):
        frustra_jobs.inspect_owned_structure(str(outside_pdb))

    # Separate BMS_RESULTS_DIR override also resolves bms_results/... cleanly
    alt_results = tmp_path / 'custom_results'
    alt_job = alt_results / 'job-rel-2'
    alt_job.mkdir(parents=True)
    alt_pdb = alt_job / 'alt_model.pdb'
    shutil.copy2(GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb', alt_pdb)
    monkeypatch.setenv('BMS_RESULTS_DIR', str(alt_results))
    alt_info = frustra_jobs.inspect_owned_structure('bms_results/job-rel-2/alt_model.pdb')
    assert alt_info['path'] == str(alt_pdb.resolve())
    monkeypatch.delenv('BMS_RESULTS_DIR', raising=False)

    # handoff_candidate and POST /api/frustratometer/jobs/owned both pass resolved absolute path
    submit_mock = AsyncMock(return_value={'id': 'job-handoff-1'})
    monkeypatch.setattr(frustra_jobs, 'submit_standalone_analysis', submit_mock)
    await frustra_jobs.handoff_candidate(
        None,
        BackgroundTasks(),
        source_job_id='job-rel-1',
        structure_path='bms_results/job-rel-1/model_0.pdb',
    )
    assert submit_mock.await_args.kwargs['target_pdb'] == str(rel_pdb.resolve())

    captured: list[JobCreate] = []
    monkeypatch.undo()
    env = _setup_isolated_env(tmp_path / 'submit_owned_env', monkeypatch)
    owned_results = env['data'] / 'bms_results' / 'job-owned-1'
    owned_results.mkdir(parents=True)
    owned_rel_pdb = owned_results / 'candidate.pdb'
    shutil.copy2(GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb', owned_rel_pdb)
    monkeypatch.chdir(fake_cwd)
    monkeypatch.setattr('services.job_submission.submit_job', _make_fake_submit(captured))

    app = FastAPI()
    app.include_router(frustratometer_router.router)
    app.dependency_overrides[get_session] = lambda: None
    app.dependency_overrides[get_experiment_session] = lambda: None
    client = TestClient(app)
    resp = client.post(
        '/api/frustratometer/jobs/owned',
        json={'target_pdb': 'bms_results/job-owned-1/candidate.pdb', 'settings': CUSTOM_SETTINGS},
    )
    assert resp.status_code == 200, resp.text
    assert len(captured) == 1
    assert captured[0].params['target_pdb'] == str(owned_rel_pdb.resolve())


def test_pytorch_frustratometer_child_fits_parent_resource_subdivision(tmp_path):
    from types import SimpleNamespace
    from services.nextflow import compile_nextflow_invocation
    from services.remote_execution.targets import selected_plan_target_resources

    cif = tmp_path / 'candidate.cif'
    cif.write_text('data_x' + chr(10) + '#' + chr(10), encoding='utf-8')
    foldcp_yaml = tmp_path / 'foldcp.yaml'
    foldcp_yaml.write_text('version: 1' + chr(10) + 'sequences: []' + chr(10), encoding='utf-8')

    child_inv = compile_nextflow_invocation(
        model_id='pytorch_frustratometer',
        mode='analyze',
        params={
            'source_kind': 'workflow_candidate',
            'target_pdb': str(cif),
            'modes': ['singleresidue'],
        },
        output_dir=str(tmp_path / 'child_out'),
        job_id='child-frustra',
        _preview_only=True,
    )
    child_res = selected_plan_target_resources(
        SimpleNamespace(id='local'), child_inv.execution_plan, gpu_ids=[0], scratch_bytes=0
    )

    parents = [
        ('boltz_cp_experimental', 'design', {
            'input_format': 'config_files',
            'input_path': str(foldcp_yaml),
            'size_cp': 1,
            'cp_topology': '1d',
            'boltz_use_msa': False,
            'run_frustratometer': True,
        }),
        ('boltz2', 'predict', {
            'sequence': 'MQIFVKTLTGKTITLEVEPSDTIEN',
            'boltz_use_msa': False,
            'run_frustratometer': True,
        }),
        ('protenix', 'predict', {
            'sequence': 'MQIFVKTLTGKTITLEVEPSDTIEN',
            'protenix_use_msa': False,
            'protenix_use_template': False,
            'run_frustratometer': True,
        }),
    ]
    for mid, mode, params in parents:
        parent_inv = compile_nextflow_invocation(
            model_id=mid, mode=mode, params=params,
            output_dir=str(tmp_path / ('parent_' + mid)),
            job_id='parent-' + mid,
            _preview_only=True,
        )
        parent_res = selected_plan_target_resources(
            SimpleNamespace(id='local'), parent_inv.execution_plan, gpu_ids=[0], scratch_bytes=0
        )
        for key in ('cpus', 'memory_bytes'):
            assert child_res['required'][key] <= parent_res['required'][key], (mid, key)
            for budget in ('compute', 'coordinator_overlap'):
                assert child_res[budget][key] <= parent_res[budget][key], (mid, budget, key)


def test_structure_prediction_workflow_defines_canonical_json_bytes():
    from pathlib import Path
    wf = (Path(__file__).resolve().parents[3] / 'workflows' / 'structure_prediction.nf').read_text(encoding='utf-8')
    assert 'def canonicalJsonValue(value)' in wf
    assert 'def canonicalJsonBytes(value)' in wf
    assert wf.index('def canonicalJsonBytes(value)') < wf.index('def producerIdentitySha256(producerMeta)')


def test_cm_finalize_modules_prefer_managed_api_python():
    from pathlib import Path
    root = Path(__file__).resolve().parents[3]
    imp = (root / 'modules' / 'conformational_mapping_import.nf').read_text(encoding='utf-8')
    assert 'python3 ${params.code_root}/scripts/finalize_import_conformational_mapping.py' not in imp
    assert "params.get('api_python', null)" in imp
    conf = (root / 'modules' / 'conformational_mapping_confornets.nf').read_text(encoding='utf-8')
    assert 'python3 ${params.code_root}/scripts/finalize_confornets_conformational_mapping.py' not in conf
    assert "params.get('api_python', null)" in conf


def test_cm_parent_component_launch_context_compiles_frustratometer_child(tmp_path: Path, monkeypatch):
    env = _setup_isolated_env(tmp_path, monkeypatch, set_sif_env=False)
    artifact_root = env['results'] / 'cm-parent-fanout'
    artifact_root.mkdir(parents=True)
    cm_request = {
        'schema_name': 'cm_request',
        'schema_version': 1,
        'request_id': 'req-cm-frustra',
        'backend': 'external_import',
        'ordered_seeds': [0],
        'targets': [{'target_id': 't1', 'name': 'T1', 'sequence': 'MQIFVKTLTG'}],
        'feature_policy': {'msa_mode': 'none'},
    }
    cm_req_path = artifact_root / 'cm_request_v1.json'
    cm_req_path.write_text(json.dumps(cm_request), encoding='utf-8')
    parent_params = {
        'cm_request_path': str(cm_req_path),
        'gpu_id': 0,
        'run_frustratometer': True,
    }
    parent_inv = nextflow.compile_nextflow_invocation(
        'conformational_mapping',
        'map',
        dict(parent_params),
        str(artifact_root),
        job_id='cm-parent-1',
        source_identity=SourceIdentity('a' * 40, 'b' * 40),
    )
    assert 'anarcii_execution_mode' not in parent_inv.native_parameters
    assert parent_inv.execution_plan is not None
    assert parent_inv.execution_plan.complete, parent_inv.execution_plan.blockers
    resources = selected_plan_target_resources(
        SimpleNamespace(id='local'), parent_inv.execution_plan, gpu_ids=[0], scratch_bytes=0
    )
    resources.update(gpu_id=0, admission_required=False)
    parent_job = SimpleNamespace(
        id='cm-parent-1',
        root_job_id=None,
        model_id='conformational_mapping',
        mode='map',
        params=dict(parent_params),
        provenance={},
        status='running',
        assigned_gpu=0,
        execution_target_id=None,
        child_output_dir=None,
    )
    context = nextflow.component_launch_context(
        parent_inv,
        parent_job,
        command=parent_inv.command,
        context_path=artifact_root / 'context.json',
        artifact_root=artifact_root,
        working_directory=artifact_root,
        attempt_id='cm-frustra-attempt',
        target_id='local',
        lease_id='cm-frustra-lease',
        resources=resources,
    )
    assert context['native_runtime'] == {'anarcii_execution_mode': 'cpu', 'anarcii_gpu_id': None}
    src_pdb = artifact_root / 'canonical_source.pdb'
    shutil.copy2(GAPPED_MULTICHAIN_DIR / 'source_structures' / 'gapped_multichain.pdb', src_pdb)
    child_req = ComponentRequest.capture(
        parent_job_id='cm-parent-1',
        stage='pytorch_frustratometer',
        child_key='cm_imp_t1_000000',
        payload={
            'name': 'PyTorch Frustratometer (cm_imp_t1_000000)',
            'model_id': MODEL_ID,
            'mode': 'analyze',
            'parent_job_id': 'cm-parent-1',
            'child_stage': 'pytorch_frustratometer',
            'params': {
                'target_pdb': str(src_pdb),
                'source_kind': 'workflow_candidate',
                'source_job_id': 'cm-parent-1',
                'modes': ['singleresidue', 'mutational'],
                'singleresidue_scan': True,
                'mutational_contact_scan': False,
            },
        },
    )
    child_inv = nextflow.compile_component_nextflow_invocation(child_req, context)
    assert child_inv.entrypoint == 'workflows/frustratometer_analysis.nf'
    assert child_inv.execution_plan is not None
    assert child_inv.execution_plan.complete, child_inv.execution_plan.blockers
