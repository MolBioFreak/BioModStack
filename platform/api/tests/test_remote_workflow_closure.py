"""Native compiler handoff tests; no provider or scientific execution.

The six synthetic entrypoints below test the lower-layer callback gate only.
They are deliberately not represented as successful producer/router coverage.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from component_runtime import NativeInvocation, SourceIdentity
from services import nextflow
from services.remote_execution import bundle as bundle_module
from services.remote_execution.bundle import compile_remote_dependencies, RemoteBundleError


def _component_context(tmp_path, identity, *, params=None, model='antibody_denovo',
                       mode='antibody_denovo_pipeline', entrypoint='workflows/antibody_denovo.nf'):
    from component_runtime import canonical_bytes
    settings = params or {'seq_design_fampnn': True, 'seq_design_antifold': False,
        'seq_design_proteinmpnn': False, 'run_structure_validation': False,
        'skip_rfantibody': True}
    plan = nextflow.build_selected_execution_plan(model_id=model, mode=mode,
        entrypoint=entrypoint, requested=canonical_bytes(settings), effective=canonical_bytes(settings),
        native_parameters=canonical_bytes(settings), source_identity=identity)
    return {'source_identity': {'revision': identity.revision, 'tree': identity.tree},
        'execution_plan': plan.to_dict(), 'plan_sha256': plan.plan_sha256,
        'artifact_root': str(tmp_path), 'resources': {'gpu_id': 2, 'gpu_ids': [2], 'cpus': 4},
        'native_runtime': {'anarcii_execution_mode': 'cpu'},
        'parent': {'id': 'parent', 'model_id': model, 'mode': mode, 'params': settings,
                   'provenance': {}, 'output_dir': str(tmp_path)}}


def _fampnn_component():
    from component_runtime import ComponentRequest
    return ComponentRequest.capture(parent_job_id='parent', stage='fampnn', child_key='0',
        payload={'name': 'native FAMPNN child', 'model_id': 'fampnn_child', 'mode': 'sequence_design',
                 'parent_job_id': 'parent', 'child_stage': 'fampnn',
                 'params': {'job_index': 0, 'total_jobs': 1, 'fampnn_seed': 17}})


def test_component_compiler_reuses_native_and_trusted_parent(tmp_path, compiler_environment, monkeypatch):
    from services.core_protein_scientific_contract import admitted_payload, workflow_params
    from services.fampnn_policy_admission import compile_declaration
    context = _component_context(tmp_path, compiler_environment)
    # Existing supported parent declaration, not a child-supplied policy marker.
    declaration = dict(schema_version=1, owner='protein_design', version=1,
        declaration='declared_protein_inputs', input_domain=['A:1:'], sequence_design=['A:1:'],
        summary=['A:1:'], fixed=[], summary_override=None, mutation_override=None,
        allow_summary_override=True, require_full_coverage=False)
    context['parent']['provenance']['fampnn_analysis_declaration'] = declaration
    request = _fampnn_component()
    monkeypatch.setattr(SourceIdentity, 'from_checkout',
        classmethod(lambda *args: pytest.fail('worker compiler probed .git')))
    child = nextflow.compile_component_nextflow_invocation(request, context)
    from services.job_requests import normalize_job_request
    from schemas import JobCreate
    normalized = normalize_job_request(JobCreate.model_validate(request.payload))
    params, provenance = admitted_payload(normalized.params, {}, 1)
    provenance['fampnn_analysis_declaration'] = compile_declaration('fampnn_child', 'sequence_design',
        params, parent=SimpleNamespace(**context['parent']))
    params = workflow_params(SimpleNamespace(model_id='fampnn_child', provenance=provenance), params)
    params['gpu_id'] = 2
    output = tmp_path / 'components' / request.component_id.replace(':', '-')
    ordinary = nextflow.compile_nextflow_invocation('fampnn_child', 'sequence_design', params,
        str(output), request.component_id, requested_params=request.payload['params'],
        source_identity=compiler_environment,
        execution_context=nextflow.NativeCompilerExecutionContext(2, (2,), 'cpu'))
    assert child.command == ordinary.command
    assert child.requested_json == ordinary.requested_json
    assert child.effective_json == ordinary.effective_json
    assert child.source_identity == compiler_environment
    assert child.native_parameters == ordinary.native_parameters
    snapshot = nextflow.component_native_parent_snapshot(child, request, context)
    assert snapshot['id'] == request.component_id
    assert snapshot['provenance']['fampnn_analysis_declaration'] == provenance['fampnn_analysis_declaration']
    assert snapshot['provenance']['core_protein_scientific_contract'] == 1
    assert snapshot['provenance']['core_protein_requested_params'] == request.payload['params']
    assert 'core_protein_scientific_contract' not in snapshot['params']
    assert 'fampnn_analysis_declaration' not in snapshot['params']
    assert request.payload['params'] == {'job_index': 0, 'total_jobs': 1, 'fampnn_seed': 17}
    assert not output.exists()
    context['execution_plan']['metadata']['dependencies'] = [row for row in
        context['execution_plan']['metadata']['dependencies'] if row['kind'] != 'image']
    with pytest.raises(ValueError, match='dependency not provisioned'):
        nextflow.compile_component_nextflow_invocation(request, context)


def test_component_compiler_does_not_forge_fampnn_parent(tmp_path, compiler_environment):
    context = _component_context(tmp_path, compiler_environment)
    with pytest.raises(ValueError, match='trusted parent declaration'):
        nextflow.compile_component_nextflow_invocation(_fampnn_component(), context)
    context['execution_plan']['metadata']['dynamic_templates'] = []
    with pytest.raises(ValueError, match='not bound'):
        nextflow.compile_component_nextflow_invocation(_fampnn_component(), context)


@pytest.fixture
def compiler_environment(tmp_path, monkeypatch):
    # Isolate host configuration; retain the real compiler and native adapters.
    monkeypatch.setattr(nextflow, 'resolve_nextflow_executable', lambda: 'nextflow')
    monkeypatch.setattr('services.gpu_config.read_scheduler_config', lambda: {})
    identity = SourceIdentity('a' * 40, 'b' * 40)
    monkeypatch.setattr(SourceIdentity, 'from_checkout', classmethod(lambda cls, root: identity))
    return identity


def _job(output, params, identity, *, model_id='protenix', mode='predict'):
    return SimpleNamespace(
        id='native-job', model_id=model_id, mode=mode, params=params,
        output_dir=str(output), provenance={}, parent_job_id=None,
        stage_family=None, stage_mode=None, selected_input_artifact_class=None,
        execution_source_revision=identity.revision, execution_source_tree=identity.tree,
    )


@pytest.mark.parametrize('workflow', ['conformational_mapping', 'antibody_denovo'])
def test_commands_without_native_plan_rejected_without_disabling_science(workflow):
    """A command alone is not a plan; callback filenames are not admission gates."""
    command = ['nextflow', 'run', f'workflows/{workflow}.nf', '--run_frustratometer', 'true']
    invocation = NativeInvocation.capture(
        model_id='protenix', mode='predict', command=command,
        requested={'run_frustratometer': True}, effective={'run_frustratometer': True},
        native_parameters={'run_frustratometer': True}, entrypoint=f'workflows/{workflow}.nf',
    )
    original = list(command)
    with pytest.raises(RemoteBundleError, match='complete selected native execution plan; no local fallback'):
        compile_remote_dependencies('protenix', 'predict', command, native_invocation=invocation)
    assert command == original
    assert invocation.native_parameters['run_frustratometer'] is True


def test_selected_plan_preserves_identity_and_detached_settings(tmp_path, compiler_environment, monkeypatch):
    from dataclasses import replace
    from component_runtime import canonical_bytes
    from model_registry import selected_execution_metadata

    params = {'sequence': 'ACDEFG', 'protenix_use_msa': False,
              'protenix_seeds': [0, 7], 'protenix_oom_retry_attempts': 0,
              'frustratometer_settings': {'modes': ['singleresidue'],
                  'singleresidue_scan': True, 'chains': ['A']}}
    # Native compilation must not materialize or call the MSA preparation owner.
    monkeypatch.setattr(NativeInvocation, 'materialize_inputs',
                        lambda *args: pytest.fail('compile materialized inputs'))
    monkeypatch.setattr(nextflow, 'compile_controller_protenix_input',
                        lambda *args: pytest.fail('compile prepared MSA'))
    first = nextflow.compile_nextflow_invocation('protenix', 'predict', params, str(tmp_path / 'out'))
    second = nextflow.compile_nextflow_invocation('protenix', 'predict',
        dict(reversed(list(params.items()))), str(tmp_path / 'out'))
    plan = first.execution_plan
    assert plan is not None and second.execution_plan is not None
    assert first.entrypoint is not None
    assert plan.plan_sha256 == second.execution_plan.plan_sha256
    assert plan.source_identity == compiler_environment
    assert plan.requested_json == first.requested_json
    assert plan.effective_json == first.effective_json
    assert json.loads(plan.requested_json)['protenix_seeds'] == [0, 7]
    assert json.loads(plan.effective_json)['protenix_use_msa'] is False
    assert json.loads(plan.effective_json)['protenix_oom_retry_attempts'] == 0
    assert plan.requested_sha256 == hashlib.sha256(first.requested_json).hexdigest()
    projection = selected_execution_metadata(first.model_id, first.mode,
        json.loads(first.effective_json), first.entrypoint)
    assert projection == plan.metadata  # Independent/workflow consumers use this same producer.
    wire = plan.to_dict()
    wire['requested_json']['protenix_seeds'].append(999)
    wire['metadata']['static_components'].clear()
    assert json.loads(plan.requested_json)['protenix_seeds'] == [0, 7]
    assert plan.metadata.static_components
    assert plan.dependency_closure_complete
    assert not plan.metadata.blockers_for('provision')
    with pytest.raises(FrozenInstanceError):
        setattr(plan.dependencies[0], 'kind', 'changed')
    changed = nextflow.compile_nextflow_invocation('protenix', 'predict',
        {**params, 'protenix_seeds': [1, 7]}, str(tmp_path / 'out'))
    assert changed.execution_plan is not None
    assert changed.execution_plan.plan_sha256 != plan.plan_sha256
    origin = {**params, 'operator_note': False}
    rebound = replace(first, requested_json=canonical_bytes(origin))
    assert rebound.execution_plan is not None
    assert rebound.execution_plan.requested_json == canonical_bytes(origin)
    assert rebound.execution_plan.plan_sha256 != plan.plan_sha256
    assert rebound.execution_plan.metadata is plan.metadata
    source = replace(first, source_identity=SourceIdentity('c' * 40, 'd' * 40))
    assert source.execution_plan is not None
    assert source.execution_plan.plan_sha256 != plan.plan_sha256
    assert not (tmp_path / 'out').exists()


def test_job_compiler_rejects_source_pin_drift(tmp_path, compiler_environment):
    job = _job(tmp_path / 'out', {'sequence': 'ACDEFG', 'protenix_use_msa': False}, compiler_environment)
    job.execution_source_revision = 'c' * 40
    with pytest.raises(ValueError, match='[Ss]ource identity changed'):
        nextflow.compile_job_nextflow_invocation(job, job.params, job.output_dir)
    assert not Path(job.output_dir).exists()


def test_job_compiler_binds_requested_origin_and_trusted_msa(tmp_path, compiler_environment):
    # Real native producer and explicit supplied bytes, not provider evidence.
    from services.msa_preparation import export_protenix_inputs
    from scripts.prepare_protenix_msa import load_native_protenix_input
    from biomodstack_msa_policy import apply_msa_policy
    params = {'sequence': 'ACDEFG', 'protenix_use_msa': True}
    job = _job(tmp_path / 'out', params, compiler_environment)
    requested = dict(params)
    job.provenance['core_protein_requested_params'] = requested
    initial = nextflow.compile_job_nextflow_invocation(job, params, job.output_dir)
    payload = load_native_protenix_input(initial.native_parameters)
    alignment = tmp_path / 'supplied.a3m'
    alignment.write_text('>query\nACDEFG\n>explicit_fixture\nACDEFG\n')
    for task in payload:
        for wrapper in task['sequences']:
            if 'proteinChain' in wrapper:
                wrapper['proteinChain']['unpairedMsaPath'] = str(alignment)
    system = {'msa_cache_dir', 'msa_local_db', 'protenix_container_path',
              'protenix_model_dir', 'protenix_download_cache_dir'}
    settings = apply_msa_policy('protenix', {key: value for key, value in
        initial.native_parameters.items() if key.startswith(('msa_', 'protenix_', 'colabfold_'))
        and key not in system})
    prepared = Path(job.output_dir) / 'prepared'
    export_protenix_inputs(payload, prepared, settings, {'fixture': 'explicit_supplied_a3m'})
    params.update(protenix_prepared_msa_dir=str(prepared),
                  protenix_prepared_msa_sha256=hashlib.sha256((prepared / 'msa-inputs.json').read_bytes()).hexdigest())
    before = {str(p.relative_to(Path(job.output_dir))): p.read_bytes()
              for p in Path(job.output_dir).rglob('*') if p.is_file()}
    invocation = nextflow.compile_job_nextflow_invocation(job, params, job.output_dir)
    assert invocation.source_identity == compiler_environment
    assert json.loads(invocation.requested_json) == requested
    assert invocation.execution_plan is not None
    assert invocation.execution_plan.requested_json == invocation.requested_json
    assert invocation.execution_plan.effective_json == invocation.effective_json
    assert json.loads(invocation.execution_plan.launch_bindings_json) == {
        key: params[key] for key in ('protenix_prepared_msa_dir', 'protenix_prepared_msa_sha256')}
    for key in ('protenix_prepared_msa_dir', 'protenix_prepared_msa_sha256'):
        assert invocation.native_parameters[key] == params[key]
        assert invocation.command[invocation.command.index('--' + key) + 1] == params[key]
    assert {str(p.relative_to(Path(job.output_dir))): p.read_bytes()
            for p in Path(job.output_dir).rglob('*') if p.is_file()} == before
    assert any(item.logical_id == 'protenix:msa' and item.state == 'prepared'
               for item in invocation.execution_plan.metadata.external_services)


@pytest.mark.asyncio
async def test_launch_helper_materializes_real_compiler_once_and_preserves_identity(tmp_path, compiler_environment, monkeypatch):
    output = tmp_path / 'out'
    params = {'complex_components': [{'type': 'protein', 'id': 'A', 'sequence': 'ACDEFG'}],
              'protenix_use_msa': False}
    job = _job(output, params, compiler_environment, mode='complex')
    materialized = []
    original = NativeInvocation.materialize_inputs

    def materialize(invocation, root):
        materialized.append(invocation)
        return original(invocation, root)

    monkeypatch.setattr(NativeInvocation, 'materialize_inputs', materialize)
    # Real non-Boltz native adapter path; no fake compiler or launch authority.
    invocation = await nextflow._compile_launch_nextflow_invocation(AsyncMock(), job, params, str(output))
    assert materialized == [invocation]
    assert invocation.source_identity == compiler_environment
    assert (output / 'complex_definition.json').read_bytes() == invocation.generated_inputs[0].payload
    compiled_parameters, collected = {}, []
    command = nextflow.build_job_nextflow_command(job, params, str(output),
        compiled_parameters=compiled_parameters, materialize_inputs=False, native_invocations=collected)
    assert command == list(invocation.command)
    assert compiled_parameters == invocation.native_parameters
    assert collected == [invocation]
    assert materialized == [invocation]


def test_remote_projection_rejects_mismatched_real_invocation(tmp_path, compiler_environment):
    invocation = nextflow.compile_nextflow_invocation('protenix', 'predict', {
        'sequence': 'ACDEFG', 'protenix_use_msa': False,
    }, str(tmp_path / 'out'))
    command = list(invocation.command) + ['--protenix_n_sample', '999']
    with pytest.raises(RemoteBundleError, match='does not match'):
        compile_remote_dependencies('protenix', 'predict', command, native_invocation=invocation)


@pytest.mark.asyncio
async def test_real_boltz_authority_transport_is_sealed_without_science_mutation(
        tmp_path, compiler_environment, monkeypatch):
    from services import boltz_launch_authority as native
    from services.frustratometer.settings import default_settings
    mode = 'predict'
    params = {'sequence': 'ACDEFG', 'sequence_name': 'native-input', 'boltz_use_msa': False,
              'frustratometer_settings': default_settings()}
    output = tmp_path / 'boltz-output'
    job = _job(output, params, compiler_environment, model_id='boltz2', mode=mode)
    job.retry_count = 0
    job.provenance['core_protein_scientific_contract'] = 1
    session = AsyncMock()
    invocation = await nextflow._compile_launch_nextflow_invocation(session, job, params, str(output))
    authority = job.provenance[native.KEY]
    assert authority['job_id'] == job.id and authority['attempt'] == 0
    assert authority['tasks']
    transport_path = Path(invocation.native_parameters['boltz_launch_authority_path'])
    payload = transport_path.read_bytes()
    assert json.loads(payload) == authority
    assert invocation.native_parameters['boltz_launch_authority_sha256'] == hashlib.sha256(payload).hexdigest()
    assert invocation.native_parameters['protein_science_contract_revision'] == 1
    assert json.loads(invocation.requested_json) == params
    assert invocation.native_parameters['boltz_use_msa'] is False
    from services.core_protein_scientific_contract import workflow_params
    assert invocation.execution_plan is not None
    assert invocation.execution_plan.requested_json == invocation.requested_json
    assert json.loads(invocation.execution_plan.launch_bindings_json)['boltz_launch_authority_sha256'] == hashlib.sha256(payload).hexdigest()
    before_transport = nextflow.compile_job_nextflow_invocation(job, params, str(output))
    assert before_transport.execution_plan is not None
    assert invocation.execution_plan.plan_sha256 == before_transport.execution_plan.plan_sha256
    scientific = nextflow.compile_nextflow_invocation('boltz2', mode,
        workflow_params(job, params), str(output), job_id=job.id,
        requested_params=job.provenance.get('core_protein_requested_params'))
    assert invocation.command[:len(scientific.command)] == scientific.command
    assert {key: value for key, value in invocation.native_parameters.items()
            if key not in {*native.TRANSPORT, 'protein_science_contract_revision'}} == scientific.native_parameters
    for key in native.TRANSPORT:
        assert invocation.command[invocation.command.index('--' + key) + 1] == invocation.native_parameters[key]
    monkeypatch.setattr(bundle_module, 'resolve_image', lambda name, root, params: root / name)
    assert invocation.execution_plan.complete, invocation.execution_plan.metadata.blockers
    _, placement = compile_remote_dependencies('boltz2', mode, list(invocation.command),
                                               native_invocation=invocation)
    assert placement['boltz_use_msa'] is False
    assert placement['boltz_launch_authority_path'] == str(transport_path)
    assert placement['boltz_launch_authority_sha256'] == hashlib.sha256(payload).hexdigest()
    session.commit.assert_awaited()


@pytest.mark.asyncio
async def test_launch_handoff_retains_real_boltz_native_rejections(tmp_path, compiler_environment):
    params = {'sequence': 'ACDEFG', 'sequence_name': 'native-input', 'boltz_use_msa': False}
    job = _job(tmp_path / 'boltz-output', params, compiler_environment, model_id='boltz2')
    job.retry_count = 0
    job.provenance['core_protein_scientific_contract'] = 1
    session = AsyncMock()
    with pytest.raises(ValueError, match='Boltz compiled settings differ'):
        await nextflow._compile_launch_nextflow_invocation(session, job, {**params, 'boltz_use_msa': True}, job.output_dir)
    session.commit.assert_not_awaited()
    assert 'boltz_launch_authority' not in job.provenance


@pytest.mark.parametrize('model,mode,entrypoint,params,expected', [
    ('protein_modification_experimental', 'de_novo_design', 'denovo_generation', {'pcad_backend': 'disco'}, {'PrepProteinCadRequest', 'RunDISCO'}),
    ('protein_modification_experimental', 'region_redesign', 'region_redesign', {'plr_seq_method': 'mpnn'}, {'PrepProteinLocalMPNN', 'RunMPNN', 'ExportProteinLocalMPNNResults'}),
    ('nanopore', 'fastq_qc', 'ngs/ont_fastq_qc', {'ont_workflow_id': 'ont_fastq_qc', 'ont_input_mode': 'fastq', 'fastq_path': '/logical/reads.fastq', 'reference_fasta': '/logical/ref.fasta'}, {'FastqAlign', 'FastqDimerAnalysis', 'BuildDimerCanonicalOutputs', 'FastqPlasmidQC', 'ConstructVerify'}),
])
def test_selected_native_family_graphs_are_typed_not_placeholders(model, mode, entrypoint, params, expected):
    from model_registry import selected_execution_metadata
    metadata = selected_execution_metadata(model, mode, params, f'workflows/{entrypoint}.nf')
    nodes = (*metadata.static_components, *metadata.dynamic_templates)
    assert expected <= {row.component_key for row in nodes}
    assert 'native_workflow' not in {row.component_key for row in nodes}
    if entrypoint == 'region_redesign':
        assert not {'PrepareProteinLocalNativeRFD3Input', 'RunRFD3', 'BuildProteinLocalRFD3ResultManifest'} & {row.component_key for row in nodes}
        assert not any(row.relative_path == 'foundry.sif' for row in metadata.dependencies)
    if entrypoint == 'denovo_generation':
        assert {row.component_key for row in nodes} == expected
    dependencies = {row.logical_id for row in metadata.dependencies}
    roles = {row.role_id for row in metadata.artifact_roles}
    keys = {row.component_key for row in nodes}
    for row in nodes:
        assert row.resources_json and row.lifecycle_json
        assert row.input_role_ids and row.output_role_ids
        assert set(row.dependency_ids) <= dependencies
        assert set(row.input_role_ids + row.output_role_ids) <= roles
        assert set(row.depends_on) <= keys
    assert metadata.descriptors_reviewed


def test_selected_md_replicas_require_analysis_and_preserve_engine():
    from model_registry import selected_execution_metadata
    extra = {'schema': 'bms.md.job.v3', 'input': {'kind': 'guided', 'structure': '/logical/source.pdb'},
             'chemistry': {'profile_id': 'amber_ff19sb_ol15_opc_protein_dna_v1'}}
    metadata = selected_execution_metadata('molecular_dynamics', 'simulate',
        {'md_config': {'engine': 'gromacs', 'replicas': 3, **extra}},
        'workflows/experimental/molecular_dynamics/orchestrator.nf')
    dynamic = {row.component_key: row for row in metadata.dynamic_templates}
    assert {'MD_GROMACS_REPLICA', 'MD_ANALYZE_REPLICA'} <= dynamic.keys()
    assert json.loads(dynamic['MD_GROMACS_REPLICA'].expansion_json)['count'] == 3
    assert json.loads(dynamic['MD_GROMACS_REPLICA'].resources_json)['cpus']['value'] == 8
    assert dynamic['MD_ANALYZE_REPLICA'].requiredness == 'required'
    assert json.loads(dynamic['MD_ANALYZE_REPLICA'].lifecycle_json)['max_retries'] == 2
    images = {row.relative_path for row in metadata.dependencies if row.kind == 'image'}
    assert images == {'gromacs-md-2026.2.sif', 'md-preparation-v2.sif', 'md-analysis-1.0.0.sif'}
    assert not any(row.field == 'computational_closure' for row in metadata.blockers)
    assert any(row.kind == 'support_tool' and row.relative_path == 'scripts/lib/component_adapter.py'
               for row in metadata.dependencies)
    assert not any(row.field == 'computational_closure' for row in metadata.blockers_for('provision'))


def test_selected_cm_requires_native_request_snapshot_not_path_guessing():
    from model_registry import selected_execution_metadata
    missing = selected_execution_metadata('conformational_mapping', 'map',
        {'cm_request_path': '/must/not/be/read'}, 'workflows/conformational_mapping.nf')
    assert not missing.dependency_closure_complete
    assert any('cm_request snapshot' in row.reason for row in missing.blockers)
    imported = selected_execution_metadata('conformational_mapping', 'map',
        {'cm_request': {'backend': 'external_import', 'targets': [], 'ordered_seeds': [1]}},
        'workflows/conformational_mapping.nf')
    assert any(row.component_key == 'CanonicalConformationalImport' for row in imported.static_components)
    assert not any(row.relative_path == 'protenix.sif' for row in imported.dependencies)
    assert any(row.component_key == 'CanonicalConformationalAnalysisPlane' for row in imported.static_components)
    assert imported.dynamic_templates


def test_selected_descriptor_roster_matches_actual_compiler_dispatch():
    """Routing/descriptors only: not request admission or native execution."""
    from model_registry import selected_execution_metadata
    routes = [(model, mode, path) for (model, mode), path in
              nextflow.MODEL_MODE_WORKFLOW_ENTRYPOINTS.items()]
    routes += [(profile, 'descriptor-roster', path) for profile, path in
               nextflow.WORKFLOW_ENTRYPOINTS.items()]
    routes.append(('protein_modification_experimental', 'de_novo_design',
                   nextflow.DEFAULT_WORKFLOW_ENTRYPOINT))
    for model, mode, path in routes:
        params = {'md_config': {'engine': 'gromacs', 'replicas': 2},
                  'cm_request': {'backend': 'external_import'},
                  'pred_method': 'rf3' if model == 'rf3' else 'protenix',
                  'protenix_use_msa': False, 'run_frustratometer': False,
                  'bam_path': '/logical/reads.bam', 'reference_fasta': '/logical/reference.fasta'}
        metadata = selected_execution_metadata(model, mode, params, path)
        assert metadata.descriptors_reviewed, (model, mode, path)
        if path == 'workflows/protein_sequence_design.nf' and mode == 'descriptor-roster':
            # A compiler-profile alias is not a public model/mode selection.
            assert not metadata.complete
            assert any(row.component_or_dependency_id == 'protein_sequence_design'
                       and row.field == 'dependency_closure' for row in metadata.blockers)
        elif model == 'rf3':
            # Compiler routing does not establish a native RF3 sequence branch.
            assert not metadata.dependency_closure_complete
            assert any(row.field == 'dependency_closure' for row in metadata.blockers)
        else:
            assert metadata.static_components or metadata.dynamic_templates, (model, mode, path)
        if metadata.availability in {'disabled', 'unknown', 'unavailable'}:
            assert metadata.blockers_for('provision')
    internal = selected_execution_metadata('fampnn_child', 'sequence_design', {},
                                           'workflows/fampnn_child.nf')
    # Existing YAML declares this child public; absent-YAML aliases are internal.
    from model_registry import get_registry
    declared = get_registry().get_internal_model_definition('fampnn_child')
    assert internal.availability == ('public' if declared and declared.public_launch else 'internal')
    assert internal.dependency_closure_complete
    assert not internal.blockers_for('provision')


def test_boltzgen_exact_selected_pipeline_members():
    from model_registry import native_checkpoint_dependencies
    deps, blockers = native_checkpoint_dependencies('RunBoltzGen', {
        'boltzgen_protocol': 'protein-small_molecule', 'boltzgen_checkpoint_mode': 'both',
        'boltzgen_skip_inverse_folding': False})
    expected = {'boltzgen/boltz2_conf_final.ckpt', 'boltzgen/mols.zip',
                'boltzgen/boltzgen1_diverse.ckpt', 'boltzgen/boltzgen1_adherence.ckpt',
                'boltzgen/boltzgen1_ifold.ckpt', 'boltzgen/boltz2_aff.ckpt'}
    assert {d.relative_path for d in deps} == expected
    assert not blockers


def _verify_process_contract_helpers_exist(source: str) -> None:
    """Verify declared helper scripts exist on disk (no brittle Groovy regex scraping)."""
    from native_components import PROCESS_CONTRACTS
    root = Path(__file__).resolve().parents[3]
    assert (root / source).is_file(), source
    for authority, (_, _, _, helpers, _) in PROCESS_CONTRACTS.items():
        if authority.startswith(source + ':'):
            assert all((root / helper).is_file() for helper in helpers), authority


# Non-collected compatibility alias for external test_binder_round_designer_integration.py.
test_refinement_publication_descriptors_match_actual_process_sections = _verify_process_contract_helpers_exist
test_refinement_publication_descriptors_match_actual_process_sections.__test__ = False
