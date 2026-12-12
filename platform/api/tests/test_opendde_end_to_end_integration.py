"""End-to-end integration tests verifying all OpenDDE v2 slices (0-5) wired together."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
for _p in (str(API_ROOT), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from model_registry import ModelRegistry
from native_components import append_native_workflow_metadata
from routers.binder_continuation import SelectedOperationRequest
from services.binder_continuation import MODEL_OPERATIONS
from services.job_requests import _normalize_antibody_job_params
from services.job_submission import _validate_plr_validator_availability
from services.nextflow import (
    PLR_STRUCTURE_VALIDATORS,
    compile_nextflow_invocation,
    normalize_plr_structure_validators,
    resolve_nextflow_entrypoint,
)
from services.result_contracts import resolve_result_contract


def _run_native_meta(model_id: str, mode: str, entrypoint: str, params: dict):
    components, dynamic, deps, roles, services, unresolved = [], [], {}, [], [], []
    handled = append_native_workflow_metadata(
        model_id, mode, params, entrypoint,
        components, dynamic, deps, roles, services,
        lambda *a, **kw: unresolved.append((a, kw)),
    )
    return handled, components, deps, roles, services, unresolved


def test_opendde_all_modes_entrypoint_and_result_contract():
    assert resolve_nextflow_entrypoint(effective_profile='opendde', model_id='opendde', mode='predict', params={}) == 'workflows/structure_prediction.nf'
    assert resolve_nextflow_entrypoint(effective_profile='opendde', model_id='opendde', mode='complex', params={}) == 'workflows/complex_prediction.nf'
    assert resolve_nextflow_entrypoint(effective_profile='opendde', model_id='opendde', mode='design_backbone', params={}) == 'workflows/denovo_generation.nf'
    assert resolve_nextflow_entrypoint(effective_profile='opendde', model_id='protein_modification_experimental', mode='de_novo_design', params={'generator': 'opendde_co'}) == 'workflows/denovo_generation.nf'
    contract = resolve_result_contract(model_type='opendde')
    assert contract is not None and contract.analysis_contract_id == 'structure_prediction_v1'
    cm_contract = resolve_result_contract(result_set='cm_opendde_ensemble')
    assert cm_contract is not None and cm_contract.analysis_contract_id == 'conformational_mapping_opendde_v1'
    co_contract = resolve_result_contract(
        model_type='opendde',
        stage_mode='design_backbone',
        stage_family='protein_cad_experimental',
    )
    assert co_contract is not None and co_contract.analysis_contract_id == 'de_novo_generation_v1'
    assert resolve_result_contract(
        model_type='opendde',
        stage_mode='design_backbone',
        stage_family='unrelated_family',
    ).analysis_contract_id is None


def test_opendde_native_components_across_validators_and_backbone_design_and_cp_gpus():
    # 1. Backbone design with CP=4
    handled, comps, _, _, _, unresolved = _run_native_meta(
        'opendde', 'design_backbone', 'workflows/denovo_generation.nf',
        {'pcad_backend': 'opendde_co', 'opendde_checkpoint': 'opendde_v2_co', 'opendde_cp_size': 4, 'opendde_use_msa': False},
    )
    assert handled and not unresolved
    by_name = {c.component_key: c for c in comps}
    assert 'PrepOpenDDEDesignRequest' in by_name
    assert 'OpenDDEDesignBackbone' in by_name
    assert json.loads(by_name['OpenDDEDesignBackbone'].resources_json)['gpu']['count'] == 4

    # 2. Antibody child validator with OpenDDE v2 + CP=2
    handled, comps, _, _, services, unresolved = _run_native_meta(
        'antibody_child', 'validation_batch', 'workflows/antibody_child.nf',
        {'structure_validator': 'opendde', 'opendde_use_msa': True, 'opendde_cp_size': 2},
    )
    assert handled and not unresolved
    by_name = {c.component_key: c for c in comps}
    assert 'BatchOpenDDEValidation' in by_name
    assert json.loads(by_name['BatchOpenDDEValidation'].resources_json)['gpu']['count'] == 2
    assert any(s.logical_id == 'opendde:generated_msa' for s in services)

    # 3. Region redesign peer validator suite with opendde_v2 + protenix_v2
    handled, comps, _, _, services, unresolved = _run_native_meta(
        'protein_modification_experimental', 'region_redesign', 'workflows/region_redesign.nf',
        {
            'plr_structure_validators': ['protenix_v2', 'opendde_v2'],
            'plr_validator_suite_active': True,
            'opendde_use_msa': True,
            'opendde_cp_size': 2,
            'backbone_input_pdbs': '/tmp/in',
        },
    )
    assert handled and not unresolved
    by_name = {c.component_key: c for c in comps}
    assert 'OpenDDEFromComplex' in by_name
    assert 'ExportProteinLocalOpenDDEPredictions' in by_name
    assert json.loads(by_name['OpenDDEFromComplex'].resources_json)['gpu']['count'] == 2
    assert any(s.logical_id == 'opendde:generated_msa' for s in services)


def test_binder_continuation_and_job_requests_and_plr_availability_for_opendde():
    assert MODEL_OPERATIONS['predict_opendde'] == ('opendde', 'complex')
    req = SelectedOperationRequest(source_job_id='j1', design_ids=['d1'], operation='predict_opendde')
    assert req.operation == 'predict_opendde'

    norm = _normalize_antibody_job_params({'structure_validator': 'opendde_v2'})
    assert norm['structure_validator'] == 'opendde'
    with pytest.raises(HTTPException):
        _normalize_antibody_job_params({'structure_validator': 'opendde_v1'})

    assert 'opendde_v2' in PLR_STRUCTURE_VALIDATORS
    plr_norm = normalize_plr_structure_validators({'structure_validators': ['protenix_v2', 'opendde_v2', 'boltz2', 'esmfold2']})
    assert plr_norm['structure_validators'] == ['protenix_v2', 'opendde_v2', 'boltz2', 'esmfold2']
    reg = ModelRegistry()
    _validate_plr_validator_availability(reg, {'structure_validators': ['opendde_v2', 'protenix_v2']})


def test_opendde_design_backbone_with_complex_components_routes_to_denovo_generation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import paths as bms_paths

    monkeypatch.setenv('BMS_DATA', str(tmp_path))
    monkeypatch.setattr(bms_paths, 'get_inputs_dir', lambda: tmp_path / 'inputs')
    inputs_dir = tmp_path / 'inputs'
    inputs_dir.mkdir(parents=True, exist_ok=True)
    sdf = inputs_dir / 'cofactor.sdf'
    sdf.write_text('cofactor\n  OpenDDE\n\n  0  0  0  0  0  0            999 V2000\nM  END\n$$$$\n', encoding='utf-8')

    components = [
        {'id': 'target_a', 'type': 'protein', 'sequence': 'NLYIQWLKDGGPSSGRPPPS', 'count': 1},
        {'id': 'lig_a', 'type': 'ligand', 'ligand_file': 'inputs/cofactor.sdf', 'count': 1},
    ]
    params_with_components = {
        'opendde_design_task': 'binder_design',
        'opendde_target_lengths': '60',
        'complex_components': components,
        'distance_constraint': {
            'site': [{'source': [{'entity': 3}], 'site': [{'entity': 1, 'positions': [1, 2]}], 'max_distance': 10.0}],
        },
        'constraint': {'movable_chains': ['C']},
        'pcad_opendde_co_settings_json': {'opendde_n_step': 50},
    }

    assert resolve_nextflow_entrypoint(
        effective_profile='opendde',
        model_id='opendde',
        mode='design_backbone',
        params=params_with_components,
    ) == 'workflows/denovo_generation.nf'
    assert resolve_nextflow_entrypoint(
        effective_profile='opendde',
        model_id='opendde',
        mode='design_backbone',
        params={'opendde_complex_components_file': str(tmp_path / 'c.json')},
    ) == 'workflows/denovo_generation.nf'
    assert resolve_nextflow_entrypoint(
        effective_profile='opendde',
        model_id='opendde',
        mode='complex',
        params={'complex_components': components},
    ) == 'workflows/complex_prediction.nf'

    out_dir = tmp_path / 'out_design'
    out_dir.mkdir()
    inv = compile_nextflow_invocation(
        model_id='opendde',
        mode='design_backbone',
        params=params_with_components,
        output_dir=str(out_dir),
        job_id='job-co-complex',
    )
    assert inv.entrypoint == 'workflows/denovo_generation.nf'
    assert inv.native_parameters['pcad_backend'] == 'opendde_co'
    assert inv.native_parameters['opendde_checkpoint'] == 'opendde_v2_co'
    assert '--complex_components' in inv.command
    assert '--complex_json_path' not in inv.command
    assert '--pcad_opendde_co_settings_json' in inv.command
    staged = inv.native_parameters['complex_components']
    assert staged[1]['ligand_file'].endswith('opendde_ligands/2.sdf')

    out_denovo = tmp_path / 'out_denovo_co'
    out_denovo.mkdir()
    inv_denovo = compile_nextflow_invocation(
        model_id='protein_modification_experimental',
        mode='de_novo_design',
        params={
            'generator': 'opendde_co',
            'design_task': 'unconditional',
            'num_designs': 3,
            'target_lengths': '80',
            'pcad_opendde_co_settings_json': {'opendde_n_step': 25},
        },
        output_dir=str(out_denovo),
        job_id='job-denovo-co',
    )
    assert inv_denovo.entrypoint == 'workflows/denovo_generation.nf'
    assert inv_denovo.native_parameters['pcad_backend'] == 'opendde_co'
    assert inv_denovo.native_parameters['opendde_checkpoint'] == 'opendde_v2_co'
    assert inv_denovo.native_parameters['pcad_task'] == 'unconditional'
    assert inv_denovo.native_parameters['pcad_target_lengths'] == '80'
    assert '--pcad_opendde_co_settings_json' in inv_denovo.command


@pytest.mark.parametrize('provider', ['neurosnap_api', 'colabfold_api'])
def test_opendde_msa_preview_defers_controller_preparation(provider):
    from schemas import JobCreate
    from services.job_requests import _execution_plan_preview

    seq_a = 'MQIFVKTLTGKTITLEVEPSDTIENVKAKIQDKEGIPPDQQRLIFAGKQLEDGRTLSDYNIQKESTLHLVLRLRGG'
    seq_b = 'MQYKLILNGKTLKGETTTEAVDAATAEKVFKQYANDNGVDGEWTYDDATKTFTVTE'
    for mode, params in [
        ('predict', {
            'sequence': seq_a,
            'opendde_checkpoint': 'opendde_v2',
            'opendde_use_msa': True,
            'msa_provider': provider,
            'opendde_msa_backend': provider,
            'opendde_use_template': False,
        }),
        ('complex', {
            'sequence': seq_a,
            'complex_components': [
                {'type': 'protein', 'sequence': seq_a},
                {'type': 'protein', 'sequence': seq_b},
            ],
            'opendde_checkpoint': 'opendde_v2',
            'opendde_use_msa': True,
            'msa_provider': provider,
            'opendde_msa_backend': provider,
            'opendde_use_template': False,
        }),
    ]:
        preview = _execution_plan_preview(JobCreate(
            name=f'test-opendde-{mode}-{provider}',
            model_id='opendde',
            mode=mode,
            params=params,
        ))
        assert preview['admissible'] is True, preview['blockers']
        assert preview['blockers'] == []
        assert preview['deferred_preparation'] == ['opendde:msa']


def test_batch_opendde_validation_generated_msa_roundtrip(tmp_path: Path, monkeypatch):
    import hashlib, shutil
    from component_runtime import ComponentRuntime, digest as runtime_digest
    from services import model_msa_handoff, msa_preparation

    service = {
        'logical_id': 'opendde:generated_msa',
        'provider': 'neurosnap_api',
        'authority': 'platform/api/services/model_msa_handoff.py; platform/api/services/msa_preparation.py; modules/antibody_batch.nf:BatchOpenDDEValidation',
        'state': 'planned_from_generated_candidates',
        'settings_json': {
            'msa_provider': 'neurosnap_api',
            'opendde_msa_backend': 'neurosnap_api',
            'opendde_use_msa': True,
            'opendde_checkpoint': 'opendde_v2',
            'opendde_dtype': 'bf16',
            'opendde_n_cycle': 2,
        },
        'input_role_ids': [],
        'output_role_ids': ['opendde:generated_msa'],
        'operation_identity': None,
    }
    assert model_msa_handoff.generated_msa_service_supported(service) is True
    assert model_msa_handoff.generated_msa_service_supported({**service, 'provider': 'local'}) is False
    assert model_msa_handoff.generated_msa_service_supported({**service, 'authority': 'modules/other.nf:Unknown'}) is False

    a3m_dir = tmp_path / 'cache_a3m'
    a3m_dir.mkdir()
    def fake_prepare(*, sequences, params):
        arts = []
        for idx, seq in enumerate(sequences):
            p = a3m_dir / f'ns_{idx}.a3m'
            raw = f'>query\n{seq}\n>hit1\n{seq}\n'.encode('ascii')
            p.write_bytes(raw)
            arts.append({'chain_index': idx, 'role': 'unpaired', 'path': str(p), 'sha256': hashlib.sha256(raw).hexdigest(), 'size_bytes': len(raw)})
        return {'provider': 'neurosnap_api', 'request_digest': 'b' * 64, 'cache_hit': False, 'provenance': {'provider': 'neurosnap_api'}, 'artifacts': arts}
    monkeypatch.setattr(msa_preparation, 'prepare_model_msa', fake_prepare)

    native_input = [{'name': 'design_0', 'modelSeeds': [42], 'sequences': [{'proteinChain': {'sequence': 'MQIFVKTLTGKTITLEVEPSDTIENVKAKIQDKEGIPPDQQRLIF', 'count': 1}}]}]
    req_body = {'service': service, 'native_input': native_input, 'attempt_id': 'att1', 'root_job_id': 'job1', 'target_id': 'colab:g4', 'lease_id': 'lease1', 'source_identity': {'revision': 'rev1'}, 'plan_sha256': 'p' * 64}
    request_id = runtime_digest(req_body)
    request = {**req_body, 'request_id': request_id}

    artifact_root = tmp_path / 'artifacts'
    stage_dir = tmp_path / 'prepared'
    sha = model_msa_handoff.prepare_generated_msa(request, stage_dir)
    delivered_dir = artifact_root / 'external-services' / request_id / sha
    delivered_dir.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(stage_dir, delivered_dir)

    class _FakeRuntime:
        def __init__(self, root, req):
            self.artifact_root = root
            self._req = dict(req)
            self._result = None
        def external_service(self, rid):
            assert rid == self._req['request_id']
            return {**self._req, 'result': self._result}
        def complete_external_service(self, rid, ref):
            assert rid == self._req['request_id']
            self._result = {'state': 'completed', 'sha256': ref.sha256, 'relative_path': ref.relative_path}

    rt = _FakeRuntime(artifact_root, request)
    accepted = model_msa_handoff.accept_generated_msa(rt, request_id, sha)
    assert accepted['state'] == 'completed'
    assert accepted['sha256'] == sha

    # Tampered settings must still fail closed
    tampered_path = delivered_dir / 'msa-inputs.json'
    tampered = json.loads(tampered_path.read_text(encoding='utf-8'))
    tampered['settings']['msa_neurosnap_identity_percent'] = 99
    tampered_bytes = json.dumps(tampered, sort_keys=True, indent=2).encode('utf-8')
    tampered_sha = hashlib.sha256(tampered_bytes).hexdigest()
    tampered_dir = artifact_root / 'external-services' / request_id / tampered_sha
    shutil.copytree(stage_dir, tampered_dir)
    (tampered_dir / 'msa-inputs.json').write_bytes(tampered_bytes)
    with pytest.raises(ValueError, match='binding conflicts'):
        model_msa_handoff.accept_generated_msa(_FakeRuntime(artifact_root, request), request_id, tampered_sha)


def test_supports_api_msa_launch_allows_opendde_generated_msa_and_rejects_unsupported():
    from services.job_submission import _supports_api_msa_launch

    preview_with_gen_msa = {
        'plan': {
            'metadata': {
                'external_services': [{
                    'logical_id': 'opendde:generated_msa',
                    'provider': 'neurosnap_api',
                    'state': 'planned_from_generated_candidates',
                    'authority': 'platform/api/services/model_msa_handoff.py; modules/antibody_batch.nf:BatchOpenDDEValidation',
                }],
            },
        },
    }
    assert _supports_api_msa_launch('antibody_child', 'validation_batch', {'structure_validator': 'opendde'}, preview_with_gen_msa) is True
    assert _supports_api_msa_launch('antibody_child', 'validation_batch', {'structure_validator': 'opendde'}, None) is True
    assert _supports_api_msa_launch('opendde', 'design_backbone', {}, None) is True
    assert _supports_api_msa_launch('protein_modification_experimental', 'de_novo_design', {'generator': 'opendde_co'}, None) is True
    assert _supports_api_msa_launch('rfdiffusion', 'design', {}, None) is False
    assert _supports_api_msa_launch('antibody_child', 'validation_batch', {'structure_validator': 'boltz2'}, None) is False
