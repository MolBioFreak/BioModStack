"""Literal native-profile resource projection and deferred Nextflow closure tests; no scientific execution."""
import json
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from component_runtime import SourceIdentity
from native_profile_resources import named_profile_overrides
from paths import get_code_root
from services.nextflow import build_selected_execution_plan
from services.remote_execution.targets import selected_plan_target_resources


@pytest.mark.parametrize('profile,name,time', [
    ('bindcraft2', 'RunBindCraft2', '72h'),
    ('esmfold2', 'ESMFold2Predict', '6h'),
    ('esmfold2', 'BatchESMFold2Validation', '12h'),
    ('ligandmpnn_interface_context', 'RunLigandMPNNInterfaceContext', '12h'),
])
def test_named_native_profiles_preserve_exact_source_requests(profile, name, time):
    config = (get_code_root() / 'nextflow.config').read_text()
    overrides = named_profile_overrides(config, (profile, 'workstation_ryzen7960x'), name)
    # cpus and memory are deferred closures so smaller remote hosts (e.g. Colab T4)
    # can lower them via params; time remains a literal source override.
    assert {key: row[0] for key, row in overrides.items()} == {'time': time}
    assert all(f'profiles.{profile}.process.withName.' in authority
               for _, authority in overrides.values())


def test_selected_bc2_profile_drives_the_actual_target_envelope():
    root = get_code_root()
    settings = {'bindcraft2_settings': {'modality': 'VHH', 'number_of_final_designs': 25,
        'max_trajectories': 100, 'kept_sequences': 1}}
    plan = build_selected_execution_plan(model_id='bindcraft2', mode='campaign',
        entrypoint='workflows/bindcraft2.nf', requested=settings, effective=settings,
        native_parameters={}, source_identity=SourceIdentity.from_checkout(root),
        profiles=('bindcraft2', 'workstation_ryzen7960x'))
    resource_json = plan.metadata.static_components[0].resources_json
    assert resource_json is not None
    resource = json.loads(resource_json)
    assert resource['cpus']['value'] == 4
    assert resource['memory']['value'] == '12GB'
    assert resource['time'] == '72h'
    target = selected_plan_target_resources(SimpleNamespace(id='fixture'), plan,
        gpu_ids=[0], scratch_bytes=0)
    assert target['required']['memory_bytes'] == 12 * 1024 ** 3
    assert target['required']['cpus'] == 4
    assert json.loads(plan.requested_json) == settings
    assert json.loads(plan.effective_json) == settings
    from scripts.lib.component_adapter import native_resource_config
    config = native_resource_config(plan.to_dict(), target, '/fixture/compute.lock', root)
    assert f"executor.memory = '{12 * 1024 ** 3} B'" in config
    assert 'executor.cpus = 4' in config


def test_named_selector_projection_is_shared_and_does_not_invent_dynamic_values():
    config = '''
    profiles {
        unused { process { withName: NativeLeaf { cpus = 99 } } }
        fixture {
            process {
                // A brace in a comment { must not change selector scope.
                withName: 'Native(Leaf|Other)' {
                    cpus = 7
                    memory = '18 GB'
                    time = '2h'
                    maxForks = 2
                }
                withName: DynamicLeaf {
                    cpus = params.some_existing_dynamic_cpu_request
                }
            }
        }
    }
    '''
    assert {k: v[0] for k, v in named_profile_overrides(config, ('fixture',), 'NativeLeaf').items()} == {
        'cpus': 7, 'memory': '18 GB', 'time': '2h', 'maxForks': 2,
    }
    assert not named_profile_overrides(config, ('fixture',), 'UnselectedLeaf')
    assert not named_profile_overrides(config, ('fixture',), 'DynamicLeaf')


def test_dynamic_profile_cpus_defer_until_workstation_profile_merges():
    # Profiles declared before workstation_ryzen7960x must resolve to 4 CPUs in
    # the compiled plan and native_resource_config rather than freezing top-level defaults.
    root = get_code_root()
    from scripts.lib.component_adapter import native_resource_config
    for model_id, mode, entrypoint, profile in (
        ('protonpottsmpnn', 'redesign', 'workflows/protonpottsmpnn_design.nf', 'protonpottsmpnn_design'),
        ('pytorch_frustratometer', 'analyze', 'workflows/frustratometer_analysis.nf', 'frustratometer_analysis'),
    ):
        plan = build_selected_execution_plan(
            model_id=model_id, mode=mode, entrypoint=entrypoint,
            requested={}, effective={}, native_parameters={},
            source_identity=SourceIdentity.from_checkout(root),
            profiles=(profile, 'workstation_ryzen7960x'),
        )
        target = selected_plan_target_resources(SimpleNamespace(id='fixture'), plan, gpu_ids=[0], scratch_bytes=0)
        assert target['required']['cpus'] == 4
        rendered = native_resource_config(plan.to_dict(), target, '/fixture/compute.lock', root)
        assert 'executor.cpus = 4' in rendered


@pytest.mark.skipif(not shutil.which('nextflow'), reason='nextflow not installed')
def test_nextflow_config_deferred_closures_honor_lowered_and_default_resources(tmp_path):
    root = get_code_root()
    md_cfg = tmp_path / 'md.json'
    md_cfg.write_text(json.dumps({'execution': {'ntmpi': 1, 'ntomp': 8}}))
    shutil.copyfile(root / 'nextflow.config', tmp_path / 'nextflow.config')
    pipeline = tmp_path / 'check.nf'
    pipeline.write_text(
        """nextflow.enable.dsl = 2
process ESMFold2Predict { label 'ESMFold2'; label 'gpu'; output: stdout; script: "echo esmfold2:${task.cpus}:${task.memory}" }
process BatchESMFold2Validation { label 'ESMFold2'; output: stdout; script: "echo batch_esmfold2:${task.cpus}:${task.memory}" }
process RunBindCraft2 { label 'gpu'; output: stdout; script: "echo bindcraft2:${task.cpus}:${task.memory}" }
process RunProtonPottsMPNNDesign { output: stdout; script: "echo protonpotts:${task.cpus}:${task.memory}" }
process RunPyTorchFrustratometer { label 'gpu'; output: stdout; script: "echo frustra:${task.cpus}:${task.memory}" }
process RunLigandMPNNInterfaceContext { label 'gpu'; output: stdout; script: "echo ligandmpnn:${task.cpus}:${task.memory}" }
process PooledAssign { label 'pooled_assignment_cpu'; output: stdout; script: "echo pooled:${task.cpus}:${task.memory}" }
process LocalCpuTask { label 'local_cpu'; output: stdout; script: "echo local_cpu:${task.cpus}:${task.memory}" }
process FamilyMSATask { label 'FamilyMSA'; output: stdout; script: "echo familymsa:${task.cpus}:${task.memory}" }
process GpuLightTask { label 'gpu_light'; output: stdout; script: "echo gpu_light:${task.cpus}:${task.memory}" }
process MdAnalysisTask { label 'MolecularDynamicsAnalysis'; output: stdout; script: "echo md_analysis:${task.cpus}:${task.memory}" }
process MdGromacsTask { label 'MolecularDynamicsGromacs'; output: stdout; script: "echo md_gromacs:${task.cpus}:${task.memory}" }
workflow {
    ESMFold2Predict() | view
    BatchESMFold2Validation() | view
    RunBindCraft2() | view
    RunProtonPottsMPNNDesign() | view
    RunPyTorchFrustratometer() | view
    RunLigandMPNNInterfaceContext() | view
    PooledAssign() | view
    LocalCpuTask() | view
    FamilyMSATask() | view
    GpuLightTask() | view
    MdAnalysisTask() | view
    MdGromacsTask() | view
}
"""
    )
    override = tmp_path / 'low.config'
    override.write_text(
        "apptainer.enabled = false\nsingularity.enabled = false\ndocker.enabled = false\n"
        "executor.cpus = 2\nexecutor.memory = '8 GB'\n"
    )
    env = {**os.environ, 'NXF_OFFLINE': 'true', 'NXF_ANSI_LOG': 'false', 'NXF_VER': '25.10.1'}
    proc = subprocess.run(
        [
            'nextflow', '-log', str(tmp_path / 'low.log'),
            'run', str(pipeline), '-c', str(override), '-w', str(tmp_path / 'work-low'),
            '-profile', 'esmfold2,bindcraft2,protonpottsmpnn_design,frustratometer_analysis,ligandmpnn_interface_context,molecular_dynamics_analysis,workstation_ryzen7960x',
            '--cpus', '2', '--cpus_per_gpu', '2', '--memory_cpu', '8GB', '--memory_gpu', '8GB',
            '--md_job_config', str(md_cfg),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + '\n' + proc.stderr
    observed = dict(
        line.split(':', 1)
        for line in proc.stdout.splitlines()
        if ':' in line and line.split(':', 1)[0] in {
            'esmfold2', 'batch_esmfold2', 'bindcraft2', 'protonpotts', 'frustra',
            'ligandmpnn', 'pooled', 'local_cpu', 'familymsa', 'gpu_light',
            'md_analysis', 'md_gromacs',
        }
    )
    assert len(observed) == 12
    assert all(val == '2:8 GB' for val in observed.values()), observed
