"""Regression tests for Lane 1 OpenDDE v2-CO backend repairs (R1-R7 + R10)."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
SCRIPTS_DIR = REPO_ROOT / 'scripts'
for _p in (str(API_ROOT), str(SCRIPTS_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import opendde_backbone_design as design_engine
from model_registry import ModelRegistry
from routers import models as models_router
from services import job_submission, nextflow, opendde_design_service
from services import protein_project_capabilities as ppc
from services import workflow_adapter_registry as war
from services.remote_execution import bundle as remote_bundle
from services.remote_execution import workflow_contract


def _stage_weights(root: Path, *checkpoints: str) -> Path:
    weights = root / 'weights' / 'opendde'
    (weights / 'checkpoint').mkdir(parents=True, exist_ok=True)
    for ckpt in checkpoints:
        (weights / 'checkpoint' / ckpt).write_bytes(b'stub-ckpt')
    return weights


# ---------------------------------------------------------------------------
# R1: Nextflow compiler rules for templates, RNA MSA, layernorm, CO checkpoint
# ---------------------------------------------------------------------------

def test_r1_nextflow_allows_templates_rna_msa_and_fast_layernorm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    out_pred = tmp_path / 'out_pred'
    out_pred.mkdir()
    inv_pred = nextflow.compile_nextflow_invocation(
        'opendde',
        'predict',
        {
            'sequence': 'MKTAYIAK',
            'opendde_use_template': True,
            'opendde_use_rna_msa': True,
            'opendde_layernorm_type': 'fast_layernorm',
        },
        str(out_pred),
    )
    assert inv_pred.native_parameters['opendde_checkpoint'] == 'opendde_v2'
    assert inv_pred.native_parameters['opendde_use_template'] is True
    assert inv_pred.native_parameters['opendde_use_rna_msa'] is True
    assert inv_pred.native_parameters['opendde_layernorm_type'] == 'fast_layernorm'

    out_co = tmp_path / 'out_co'
    out_co.mkdir()
    inv_co = nextflow.compile_nextflow_invocation(
        'opendde',
        'design_backbone',
        {
            'opendde_target_lengths': '60',
            'opendde_use_template': True,
            'opendde_layernorm_type': 'fast_layernorm',
            'pcad_opendde_co_settings_json': {
                'opendde_use_msa': True,
                'opendde_msa_backend': 'colabfold_api',
                'opendde_use_rna_msa': True,
            },
        },
        str(out_co),
    )
    assert inv_co.native_parameters['opendde_checkpoint'] == 'opendde_v2_co'
    dep_rels = {dep.relative_path for dep in inv_co.execution_plan.dependencies}
    assert 'opendde/checkpoint/opendde_v2_co.pt' in dep_rels
    assert 'opendde/checkpoint/opendde_v2.pt' not in dep_rels


@pytest.mark.parametrize(
    ('model_id', 'mode', 'params', 'match'),
    [
        ('opendde', 'predict', {'sequence': 'MKT', 'opendde_layernorm_type': 'bogus'}, 'opendde_layernorm_type'),
        ('opendde', 'predict', {'sequence': 'MKT', 'opendde_use_msa': False, 'opendde_use_rna_msa': True}, 'RNA MSA'),
        ('opendde', 'predict', {'sequence': 'MKT', 'opendde_msa_backend': 'none', 'opendde_use_rna_msa': True}, 'RNA MSA'),
        ('opendde', 'design_backbone', {'opendde_target_lengths': '60', 'opendde_use_rna_msa': True}, 'RNA MSA'),
        (
            'opendde',
            'design_backbone',
            {'opendde_target_lengths': '60', 'pcad_opendde_co_settings_json': {'opendde_use_rna_msa': True}},
            'RNA MSA',
        ),
        (
            'opendde',
            'design_backbone',
            {
                'opendde_target_lengths': '60',
                'pcad_opendde_co_settings_json': {
                    'opendde_use_msa': True,
                    'opendde_msa_backend': 'none',
                    'opendde_use_rna_msa': True,
                },
            },
            'RNA MSA',
        ),
        (
            'opendde',
            'design_backbone',
            {'opendde_target_lengths': '60', 'pcad_opendde_co_settings_json': {'opendde_layernorm_type': 'bad'}},
            'opendde_layernorm_type',
        ),
        ('opendde', 'design_backbone', {'opendde_target_lengths': '60', 'opendde_checkpoint': 'opendde_v2'}, 'opendde_v2_co'),
        ('opendde', 'design_backbone', {'opendde_target_lengths': '60', 'opendde_checkpoint': 'opendde_v1'}, 'v1'),
        (
            'protein_modification_experimental',
            'de_novo_design',
            {'generator': 'opendde_co', 'target_lengths': '60', 'opendde_checkpoint': 'opendde_v2'},
            'opendde_v2_co',
        ),
        (
            'protein_modification_experimental',
            'de_novo_design',
            {
                'generator': 'opendde_co',
                'target_lengths': '60',
                'pcad_opendde_co_settings_json': json.dumps({'opendde_checkpoint': 'opendde_v2'}),
            },
            'opendde_v2_co',
        ),
    ],
)
def test_r1_nextflow_rejects_invalid_co_and_feature_combos(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    model_id: str,
    mode: str,
    params: dict,
    match: str,
) -> None:
    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    out_dir = tmp_path / 'out'
    out_dir.mkdir()
    with pytest.raises(ValueError, match=match):
        nextflow.compile_nextflow_invocation(model_id, mode, params, str(out_dir))


# ---------------------------------------------------------------------------
# R2: CLI --masked-chains-json parsing & nested overlay alias
# ---------------------------------------------------------------------------

def test_r2_cli_masked_chains_null_does_not_shadow_nested_overlay(tmp_path: Path) -> None:
    nested_chains = [
        {'sequence': 'EVQLXXXXWGQG', 'polymer_type': 'protein', 'count': 1, 'name': 'VH'},
        {'sequence': 'DIQMXXXXFGGG', 'polymer_type': 'protein', 'count': 1, 'name': 'VL'},
    ]
    settings = {
        'opendde_masked_chains': nested_chains,
        'opendde_target_sequence': 'MKTAYIAKQRQISFVK',
    }
    out_req = tmp_path / 'protein_cad_request.json'
    in_dir = tmp_path / 'protein_cad_inputs'
    args = design_engine.parse_args([
        '--prepare-only',
        '--task', 'binder_design',
        '--masked-chains-json', 'null',
        '--opendde-settings-json', json.dumps(settings),
        '--output', str(out_req),
        '--input-dir', str(in_dir),
    ])
    assert args.masked_chains_json is None
    doc = design_engine.prepare_request_bundle(args)
    tasks = json.loads(Path(doc['compiled_input_json']).read_text(encoding='utf-8'))
    assert len(tasks) == 1
    seqs = [entry['proteinChain']['sequence'] for entry in tasks[0]['sequences']]
    assert seqs == ['MKTAYIAKQRQISFVK', 'EVQLXXXXWGQG', 'DIQMXXXXFGGG']

    # Direct --masked-chains-json list also parses cleanly via json.loads
    args_direct = design_engine.parse_args([
        '--prepare-only',
        '--task', 'unconditional',
        '--masked-chains-json', json.dumps([{'sequence': 'EVQLXXXXWGQG', 'polymer_type': 'protein', 'count': 1}]),
        '--output', str(tmp_path / 'direct.json'),
        '--input-dir', str(tmp_path / 'direct_in'),
    ])
    assert isinstance(args_direct.masked_chains_json, list)
    doc_direct = design_engine.prepare_request_bundle(args_direct)
    tasks_direct = json.loads(Path(doc_direct['compiled_input_json']).read_text(encoding='utf-8'))
    assert tasks_direct[0]['sequences'][0]['proteinChain']['sequence'] == 'EVQLXXXXWGQG'


# ---------------------------------------------------------------------------
# R3: Job submission validation parity for CO design on both routes
# ---------------------------------------------------------------------------

def test_r3_submission_validation_co_defaults_and_both_routes(tmp_path: Path) -> None:
    co_only_weights = _stage_weights(tmp_path / 'co_only', 'opendde_v2_co.pt')
    v2_only_weights = _stage_weights(tmp_path / 'v2_only', 'opendde_v2.pt')

    # Passes on opendde/design_backbone with only opendde_v2_co.pt staged and MSA omitted (defaults False)
    job_submission._validate_opendde_checkpoint_requirements(
        'opendde',
        {'opendde_weights': str(co_only_weights), 'opendde_design_task': 'unconditional', 'opendde_target_lengths': '60'},
        mode='design_backbone',
    )

    # Passes on protein_modification_experimental/de_novo_design via generator='opendde_co'
    job_submission._validate_opendde_checkpoint_requirements(
        'protein_modification_experimental',
        {
            'generator': 'opendde_co',
            'opendde_weights': str(co_only_weights),
            'design_task': 'unconditional',
            'target_lengths': '60',
        },
        mode='de_novo_design',
    )

    # Passes with nested JSON string settings + binder_design constraint referencing appended entity 3
    job_submission._validate_opendde_checkpoint_requirements(
        'protein_modification_experimental',
        {
            'pcad_backend': 'opendde_co',
            'opendde_weights': str(co_only_weights),
            'pcad_opendde_co_settings_json': json.dumps({
                'opendde_design_task': 'binder_design',
                'opendde_target_lengths': '40',
                'opendde_layernorm_type': 'fast_layernorm',
                'complex_components': [
                    {'id': 't1', 'type': 'protein', 'sequence': 'MKTAYIAKQRQ', 'count': 1},
                    {'id': 'i1', 'type': 'ion', 'ion': 'ZN', 'count': 1},
                ],
                'distance_constraint': {
                    'site': [{'source': [{'entity': 3}], 'site': [{'entity': 1, 'positions': [1, 2]}], 'max_distance': 12.0}]
                },
            }),
        },
        mode='de_novo_design',
    )

    # Fails with 422 when only opendde_v2.pt is staged (opendde_v2_co.pt missing)
    for model_id, mode, params in [
        ('opendde', 'design_backbone', {'opendde_weights': str(v2_only_weights), 'opendde_target_lengths': '60'}),
        (
            'protein_modification_experimental',
            'de_novo_design',
            {'generator': 'opendde_co', 'opendde_weights': str(v2_only_weights), 'target_lengths': '60'},
        ),
    ]:
        with pytest.raises(HTTPException) as exc_info:
            job_submission._validate_opendde_checkpoint_requirements(model_id, params, mode=mode)
        assert exc_info.value.status_code == 422
        assert 'opendde_v2_co.pt' in json.dumps(exc_info.value.detail)

    # Non-CO generator on protein_modification_experimental is unaffected
    job_submission._validate_opendde_checkpoint_requirements(
        'protein_modification_experimental',
        {'generator': 'rfd4_proteina', 'opendde_weights': str(tmp_path / 'empty_weights')},
        mode='de_novo_design',
    )


@pytest.mark.parametrize(
    ('model_id', 'mode', 'override'),
    [
        ('opendde', 'design_backbone', {'opendde_checkpoint': 'opendde_v2'}),
        ('opendde', 'design_backbone', {'opendde_checkpoint': 'opendde_v1'}),
        ('protein_modification_experimental', 'de_novo_design', {'generator': 'opendde_co', 'opendde_checkpoint': 'opendde_v2'}),
        (
            'protein_modification_experimental',
            'de_novo_design',
            {'generator': 'opendde_co', 'pcad_opendde_co_settings_json': {'opendde_checkpoint': 'opendde_v2'}},
        ),
        (
            'protein_modification_experimental',
            'de_novo_design',
            {'generator': 'opendde_co', 'pcad_opendde_co_settings_json': {'opendde_use_rna_msa': True}},
        ),
        (
            'protein_modification_experimental',
            'de_novo_design',
            {'generator': 'opendde_co', 'pcad_opendde_co_settings_json': {'opendde_layernorm_type': 'bad'}},
        ),
        ('opendde', 'design_backbone', {'opendde_design_task': 'binder_design'}),
        ('opendde', 'design_backbone', {'opendde_design_task': 'motif_scaffolding', 'opendde_masked_sequence': 'XXXXXXXX'}),
        ('protein_modification_experimental', 'de_novo_design', {'generator': 'opendde_co', 'design_task': 'binder_design'}),
    ],
)
def test_r3_submission_validation_fails_fast_422_on_invalid_co_requests(
    tmp_path: Path,
    model_id: str,
    mode: str,
    override: dict,
) -> None:
    weights = _stage_weights(tmp_path, 'opendde_v2.pt', 'opendde_v2_co.pt')
    params = {'opendde_weights': str(weights), **override}
    with pytest.raises(HTTPException) as exc_info:
        job_submission._validate_opendde_checkpoint_requirements(model_id, params, mode=mode)
    assert exc_info.value.status_code == 422


# ---------------------------------------------------------------------------
# R4 & R5: Remote bundling CO contract, nested path rewrite, workflow adapter
# ---------------------------------------------------------------------------

def test_r4_remote_opendde_contract_co_msa_default_and_checkpoint(tmp_path: Path) -> None:
    co_plan = SimpleNamespace(
        metadata=SimpleNamespace(
            static_components=(SimpleNamespace(component_key='OpenDDEDesignBackbone', authority='modules/opendde_design.nf:OpenDDEDesignBackbone'),),
            dynamic_templates=(),
            external_services=(),
        ),
        dependencies=(SimpleNamespace(relative_path='opendde/checkpoint/opendde_v2_co.pt'),),
    )
    # CO design with MSA omitted passes without opendde_prepared_msa_dir
    remote_bundle._validate_remote_opendde_contract(
        SimpleNamespace(model_id='opendde', mode='design_backbone'),
        {},
        co_plan,
    )
    remote_bundle._validate_remote_opendde_contract(
        SimpleNamespace(model_id='protein_modification_experimental', mode='de_novo_design'),
        {'generator': 'opendde_co', 'pcad_opendde_co_settings_json': {'opendde_layernorm_type': 'fast_layernorm'}},
        co_plan,
    )

    # Enabling MSA inside nested settings requires opendde_prepared_msa_dir
    with pytest.raises(remote_bundle.RemoteBundleError, match='Controller-prepared OpenDDE MSA'):
        remote_bundle._validate_remote_opendde_contract(
            SimpleNamespace(model_id='protein_modification_experimental', mode='de_novo_design'),
            {
                'generator': 'opendde_co',
                'pcad_opendde_co_settings_json': {
                    'opendde_use_msa': True,
                    'opendde_msa_backend': 'colabfold_api',
                },
            },
            co_plan,
        )
    # Supplying opendde_prepared_msa_dir discharges the requirement
    remote_bundle._validate_remote_opendde_contract(
        SimpleNamespace(model_id='protein_modification_experimental', mode='de_novo_design'),
        {
            'generator': 'opendde_co',
            'opendde_prepared_msa_dir': str(tmp_path),
            'pcad_opendde_co_settings_json': {
                'opendde_use_msa': True,
                'opendde_msa_backend': 'colabfold_api',
                'opendde_use_rna_msa': True,
            },
        },
        co_plan,
    )

    # Rejects opendde_v2, v1, nested local MSA, nested bogus layernorm, nested RNA MSA without MSA
    for bad_params, pattern in [
        ({'generator': 'opendde_co', 'opendde_checkpoint': 'opendde_v2'}, 'opendde_v2_co'),
        ({'generator': 'opendde_co', 'pcad_opendde_co_settings_json': {'opendde_checkpoint': 'opendde_v2'}}, 'opendde_v2_co'),
        ({'generator': 'opendde_co', 'pcad_opendde_co_settings_json': {'opendde_checkpoint': 'opendde_v1'}}, 'opendde_v2_co'),
        ({'generator': 'opendde_co', 'pcad_opendde_co_settings_json': {'opendde_msa_backend': 'local'}}, 'local MSA'),
        ({'generator': 'opendde_co', 'pcad_opendde_co_settings_json': {'opendde_layernorm_type': 'bogus'}}, 'opendde_layernorm_type'),
        ({'generator': 'opendde_co', 'pcad_opendde_co_settings_json': {'opendde_use_rna_msa': True}}, 'RNA MSA'),
    ]:
        with pytest.raises(remote_bundle.RemoteBundleError, match=pattern):
            remote_bundle._validate_remote_opendde_contract(
                SimpleNamespace(model_id='protein_modification_experimental', mode='de_novo_design'),
                bad_params,
                co_plan,
            )

    # Rejects opendde_v2.pt dependency on CO design plan
    bad_dep_plan = SimpleNamespace(
        metadata=co_plan.metadata,
        dependencies=(SimpleNamespace(relative_path='opendde/checkpoint/opendde_v2.pt'),),
    )
    with pytest.raises(remote_bundle.RemoteBundleError, match='opendde_v2_co.pt'):
        remote_bundle._validate_remote_opendde_contract(
            SimpleNamespace(model_id='opendde', mode='design_backbone'),
            {},
            bad_dep_plan,
        )


def test_r4_rewrite_nested_opendde_co_settings_and_stage_inputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    inputs_root = tmp_path / 'inputs'
    inputs_root.mkdir(parents=True)
    motif = inputs_root / 'motif.pdb'
    target = inputs_root / 'target.cif'
    lig_top = inputs_root / 'top_lig.sdf'
    lig_comp = inputs_root / 'comp_lig.sdf'
    for f in (motif, target, lig_top, lig_comp):
        f.write_text('stub', encoding='utf-8')

    nested_doc = {
        'opendde_design_task': 'binder_design',
        'opendde_motif_structure_path': str(motif),
        'opendde_target_structure_path': str(target),
        'opendde_target_ligand_sdf': str(lig_top),
        'complex_components': [
            {'id': 't', 'type': 'protein', 'sequence': 'MKTAYIAK'},
            {'id': 'l', 'type': 'ligand', 'ligand_file': str(lig_comp)},
        ],
    }
    path_map = {
        str(motif): '/remote/attempt/bundle/inputs/aaa/motif.pdb',
        str(target): '/remote/attempt/bundle/inputs/bbb/target.cif',
        str(lig_top): '/remote/attempt/bundle/inputs/ccc/top_lig.sdf',
        str(lig_comp): '/remote/attempt/bundle/inputs/ddd/comp_lig.sdf',
    }
    cmd = [
        'nextflow',
        'run',
        'workflows/denovo_generation.nf',
        '--pcad_opendde_co_settings_json',
        json.dumps(nested_doc, separators=(',', ':')),
        '--complex_components',
        json.dumps(nested_doc['complex_components'], separators=(',', ':')),
    ]
    adapter = workflow_contract.get_workflow_adapter(
        'protein_modification_experimental',
        'de_novo_design',
        {'generator': 'opendde_co'},
    )
    assert adapter.name == 'opendde'
    rewritten = adapter.rewrite_remote_command(
        SimpleNamespace(model_id='protein_modification_experimental', mode='de_novo_design'),
        list(cmd),
        list(cmd),
        path_map,
    )
    rewritten_settings = json.loads(rewritten[rewritten.index('--pcad_opendde_co_settings_json') + 1])
    assert rewritten_settings['opendde_motif_structure_path'] == '/remote/attempt/bundle/inputs/aaa/motif.pdb'
    assert rewritten_settings['opendde_target_structure_path'] == '/remote/attempt/bundle/inputs/bbb/target.cif'
    assert rewritten_settings['opendde_target_ligand_sdf'] == '/remote/attempt/bundle/inputs/ccc/top_lig.sdf'
    assert rewritten_settings['complex_components'][1]['ligand_file'] == '/remote/attempt/bundle/inputs/ddd/comp_lig.sdf'
    rewritten_comps = json.loads(rewritten[rewritten.index('--complex_components') + 1])
    assert rewritten_comps[1]['ligand_file'] == '/remote/attempt/bundle/inputs/ddd/comp_lig.sdf'

    # Also verify _input_assets stages all nested files from pcad_opendde_co_settings_json
    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    import paths as bms_paths
    monkeypatch.setattr(bms_paths, 'get_data_root', lambda: tmp_path)
    monkeypatch.setattr(bms_paths, 'get_inputs_dir', lambda: inputs_root)
    monkeypatch.setattr(remote_bundle, 'get_data_root', lambda: tmp_path)
    monkeypatch.setattr(remote_bundle, 'get_inputs_dir', lambda: inputs_root)
    monkeypatch.setattr(remote_bundle, 'get_results_dir', lambda: tmp_path / 'results')
    out_dir = tmp_path / 'results' / 'job_co'
    out_dir.mkdir(parents=True)
    fake_inv = SimpleNamespace(
        model_id='protein_modification_experimental',
        mode='de_novo_design',
        execution_plan=SimpleNamespace(
            metadata=SimpleNamespace(
                static_components=(SimpleNamespace(component_key='OpenDDEDesignBackbone', authority='modules/opendde_design.nf:OpenDDEDesignBackbone'),),
                dynamic_templates=(),
                dependencies=(),
            ),
            dependencies=(),
        ),
        generated_inputs=(),
    )
    staged_assets = remote_bundle._input_assets(
        {'generator': 'opendde_co', 'pcad_opendde_co_settings_json': nested_doc},
        native_invocation=fake_inv,
        repo_root=REPO_ROOT,
        runtime_paths=set(),
        output_dir=out_dir,
    )
    staged_paths = {path.resolve() for path, _ in staged_assets}
    for expected_file in (motif, target, lig_top, lig_comp):
        assert expected_file.resolve() in staged_paths


def test_r5_workflow_adapter_routing_for_denovo_opendde_co_and_backward_compat() -> None:
    # 2-arg backward compatibility preserved
    assert workflow_contract.get_workflow_adapter('protein_modification_experimental', 'de_novo_design').name == 'rfd4_proteina'
    assert workflow_contract.get_workflow_adapter('protein_modification_experimental', 'de_novo_design', {'generator': 'rfd4_proteina'}).name == 'rfd4_proteina'
    assert workflow_contract.get_workflow_adapter('opendde', 'design_backbone').name == 'opendde'

    # Params-aware routing sends opendde_co de_novo_design to OpenDDEWorkflowAdapter
    assert workflow_contract.get_workflow_adapter('protein_modification_experimental', 'de_novo_design', {'generator': 'opendde_co'}).name == 'opendde'
    assert workflow_contract.get_workflow_adapter('protein_modification_experimental', 'de_novo_design', {'pcad_backend': 'opendde_co'}).name == 'opendde'

    co_job = SimpleNamespace(
        model_id='protein_modification_experimental',
        mode='de_novo_design',
        stage_family=None,
        stage_mode=None,
        selected_input_artifact_class=None,
        provenance={'execution_plan_result_contract': {'schema': 'opendde_co.v1'}},
        params={'generator': 'opendde_co'},
    )
    plan = workflow_contract.build_workflow_execution_plan(co_job)
    assert plan.adapter_name == 'opendde'
    assert any(item.param_key == 'opendde_target_structure_path' for item in plan.staged_inputs)


# ---------------------------------------------------------------------------
# R6: Generation-settings discovery routes & YAML metadata parity
# ---------------------------------------------------------------------------

def test_r6_generation_settings_routes_and_yaml_metadata() -> None:
    app = FastAPI()
    app.include_router(models_router.router, prefix='/api/models')
    client = TestClient(app)

    resp_opendde = client.get('/api/models/opendde/generation-settings', params={'mode': 'design_backbone'})
    assert resp_opendde.status_code == 200, resp_opendde.text
    body_opendde = resp_opendde.json()

    resp_denovo = client.get(
        '/api/models/protein_modification_experimental/generation-settings',
        params={'mode': 'de_novo_design', 'generator': 'opendde_co'},
    )
    assert resp_denovo.status_code == 200, resp_denovo.text
    body_denovo = resp_denovo.json()

    assert body_opendde == body_denovo
    assert body_opendde['model_id'] == 'opendde'
    assert body_opendde['mode'] == 'design_backbone'
    assert body_opendde['backend'] == 'opendde_co'
    assert body_opendde['v2_only'] is True
    assert body_opendde['request_field'] == 'pcad_opendde_co_settings_json'
    assert body_opendde['tasks'] == ['unconditional', 'motif_scaffolding', 'binder_design']
    assert body_opendde['parameter_schema'] == opendde_design_service.parameter_schema()

    resp_task = client.get(
        '/api/models/opendde/generation-settings',
        params={'mode': 'design_backbone', 'task': 'binder_design'},
    )
    assert resp_task.status_code == 200
    assert resp_task.json()['task'] == 'binder_design'

    assert client.get('/api/models/opendde/generation-settings', params={'mode': 'design_backbone', 'task': 'bogus'}).status_code == 422
    assert client.get('/api/models/opendde/generation-settings', params={'mode': 'predict'}).status_code == 404

    reg = ModelRegistry()
    pme = reg.get_model('protein_modification_experimental')
    assert pme is not None
    assert 'opendde_co' in pme.engine_references
    assert pme.engine_references['opendde_co'].github == 'https://github.com/aurekaresearch/OpenDDE'
    dn_mode = next(m for m in pme.modes if m.id == 'de_novo_design')
    for required_key in (
        'pcad_opendde_co_settings_json',
        'opendde_design_task',
        'opendde_masked_chains',
        'opendde_checkpoint',
        'opendde_layernorm_type',
        'opendde_use_template',
        'opendde_use_rna_msa',
        'distance_constraint',
        'constraint',
    ):
        assert required_key in dn_mode.params
    errs = reg.validate_job_params(
        'protein_modification_experimental',
        'de_novo_design',
        {
            'generator': 'opendde_co',
            'design_task': 'binder_design',
            'opendde_checkpoint': 'opendde_v2_co',
            'opendde_layernorm_type': 'fast_layernorm',
            'opendde_use_template': True,
            'opendde_use_msa': False,
            'opendde_msa_backend': 'none',
            'pcad_opendde_co_settings_json': {'opendde_n_step': 50},
        },
    )
    assert errs == []


# ---------------------------------------------------------------------------
# R7 + R10: Project capabilities & workflow adapter registry
# ---------------------------------------------------------------------------

def test_r7_r10_project_capabilities_and_workflow_adapter_registry() -> None:
    ready_caps = {
        row['capability_id']: row
        for row in ppc.protein_capability_inventory(project_ready_only=True)['capabilities']
    }
    assert 'protein.de_novo.opendde_co' in ready_caps
    assert 'protein.native.opendde.design_backbone' in ready_caps

    denovo_cap = ppc.protein_capability_record('protein.de_novo.opendde_co')
    assert denovo_cap['project_setup_state'] == 'ready'
    assert denovo_cap['allowed_model_modes'] == [
        {'model_id': 'protein_modification_experimental', 'mode': 'de_novo_design'}
    ]
    denovo_schema = ppc.protein_setup_parameter_schema('protein.de_novo.opendde_co')
    assert denovo_schema['properties']['editor_state']['default']['generator'] == 'opendde_co'

    binder_cap = ppc.protein_capability_record('protein.native.opendde.design_backbone')
    assert binder_cap['project_setup_state'] == 'ready'
    assert binder_cap['workflow_adapter_id'] == 'bms.core-job.opendde.adapter.v1'
    assert binder_cap['allowed_model_modes'] == [{'model_id': 'opendde', 'mode': 'design_backbone'}]
    assert binder_cap['project_setup_destination'] == '/submit?template=binder_design'

    assert 'opendde:design_backbone' in war.PROJECT_NATIVE_OWNER_REGISTRY
    assert war.is_project_native_owner_registered('opendde:design_backbone') is True
    assert war.is_project_native_destination_registered(
        'opendde:design_backbone', '/submit?model=opendde&mode=design_backbone'
    ) is True


def test_epitope_tfg_constraint_auto_populates_movable_chains_and_multichain_targets(tmp_path) -> None:
    from scripts import opendde_backbone_design as obd
    pdb_path = tmp_path / 'target_ab.pdb'
    pdb_lines = [
        'ATOM      1  CA  ALA A 101       1.000   2.000   3.000  1.00 20.00           C',
        'ATOM      2  CA  GLY A 102       2.000   2.000   3.000  1.00 20.00           C',
        'ATOM      3  CA  SER A 103       3.000   2.000   3.000  1.00 20.00           C',
        'ATOM      4  CA  VAL B 201       4.000   2.000   3.000  1.00 20.00           C',
        'ATOM      5  CA  LEU B 202       5.000   2.000   3.000  1.00 20.00           C',
        'END',
    ]
    pdb_path.write_text(chr(10).join(pdb_lines) + chr(10), encoding='utf-8')
    tasks, metas = obd.compile_backbone_design_tasks(
        {
            'opendde_checkpoint': 'opendde_v2_co',
            'design_task': 'binder_design',
            'target_structure_path': str(pdb_path),
            'target_chains': 'A,B',
            'target_lengths': '60',
            'opendde_use_tfg_guidance': True,
            'distance_constraint': {
                'site': [{
                    'source': [{'entity': 3}],
                    'site': [
                        {'entity': 1, 'positions': [1, 3]},
                        {'entity': 2, 'positions': [2]},
                    ],
                    'max_distance': 8.0,
                }],
            },
            'constraint': {
                'epitope': {
                    'residues': [
                        {'entity': 1, 'copy_index': 1, 'position': 1},
                        {'entity': 2, 'copy': 1, 'position': 2},
                    ],
                    'paratope': 'all',
                    'min_fraction': 0.3,
                },
            },
        }
    )
    assert len(tasks) == 1
    assert metas[0]['target_component_count'] == 2
    assert tasks[0]['constraint']['movable_chains'] == ['C']
    assert tasks[0]['constraint']['epitope']['residues'] == [
        {'entity': 1, 'copy': 1, 'position': 1},
        {'entity': 2, 'copy': 1, 'position': 2},
    ]
    assert len(tasks[0]['distance_constraint']['site'][0]['site']) == 2


def test_epitope_tfg_constraint_expands_symbolic_binder_and_rejects_explicit_empty(tmp_path) -> None:
    from scripts import opendde_backbone_design as obd
    pdb_path = tmp_path / 'target_a.pdb'
    pdb_lines = [
        'ATOM      1  CA  ALA A   1       1.000   2.000   3.000  1.00 20.00           C',
        'ATOM      2  CA  GLY A   2       2.000   2.000   3.000  1.00 20.00           C',
        'END',
    ]
    pdb_path.write_text(chr(10).join(pdb_lines) + chr(10), encoding='utf-8')
    tasks, _ = obd.compile_backbone_design_tasks(
        {
            'opendde_checkpoint': 'opendde_v2_co',
            'design_task': 'binder_design',
            'target_structure_path': str(pdb_path),
            'target_chains': 'A',
            'binder_count': 2,
            'target_lengths': '40',
            'opendde_use_tfg_guidance': True,
            'constraint': {
                'movable_chains': ['binder'],
                'epitope': {
                    'residues': [{'entity': 1, 'copy': 1, 'position': 1}],
                    'paratope': 'all',
                    'min_fraction': 0.5,
                },
            },
        }
    )
    assert tasks[0]['constraint']['movable_chains'] == ['B', 'C']

    with pytest.raises(ValueError, match='movable_chains'):
        obd.compile_backbone_design_tasks(
            {
                'opendde_checkpoint': 'opendde_v2_co',
                'design_task': 'binder_design',
                'target_structure_path': str(pdb_path),
                'target_chains': 'A',
                'target_lengths': '40',
                'opendde_use_tfg_guidance': True,
                'constraint': {
                    'movable_chains': [],
                    'epitope': {
                        'residues': [{'entity': 1, 'copy': 1, 'position': 1}],
                        'paratope': 'all',
                        'min_fraction': 0.5,
                    },
                },
            }
        )
