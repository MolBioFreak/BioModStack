"""Literal native-profile resource projection; no scientific execution."""
import json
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

    # Lowered remote host caps (e.g. Colab Standard T4: 2 vCPU / 12.7 GB RAM)
    # adapt the target envelope and native_resource_config without mutating science.
    from services.remote_execution.bundle import _adapt_remote_target_resources
    colab_t4 = SimpleNamespace(
        id='colab-t4',
        capabilities={'cpu_count': 2, 'ram_mb': 13000, 'gpu_name': 'Tesla T4'},
        readiness=None,
    )
    cmd = ['nextflow', 'run', 'workflows/bindcraft2.nf', '-profile', 'bindcraft2,workstation_ryzen7960x']
    adapted_target, adapted_plan, adapted_cmd = _adapt_remote_target_resources(
        colab_t4, target, plan.to_dict(), cmd,
        is_nextflow_command=True, original_command=cmd,
    )
    assert adapted_target['required']['cpus'] == 2
    assert adapted_target['required']['memory_bytes'] <= 10 * 1024 ** 3
    capped_config = native_resource_config(adapted_plan, adapted_target, '/fixture/compute.lock', root)
    assert f"executor.memory = '{adapted_target['required']['memory_bytes']} B'" in capped_config
    assert 'executor.cpus = 2' in capped_config
    assert '--cpus_per_gpu' in adapted_cmd and adapted_cmd[adapted_cmd.index('--cpus_per_gpu') + 1] == '2'
    assert '--memory_gpu' in adapted_cmd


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
    # Profiles declared before workstation_ryzen7960x must evaluate params.cpus
    # and params.cpus_per_gpu lazily; eager reads freeze top-level 24/8 defaults
    # and break executor.cpus=4 remote local monitors.
    root = get_code_root()
    config = (root / 'nextflow.config').read_text()
    assert 'cpus = { (params.cpus ?: 4) as int }' in config
    assert 'cpus = { (params.cpus_per_gpu ?: 4) as int }' in config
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
        from scripts.lib.component_adapter import native_resource_config
        rendered = native_resource_config(plan.to_dict(), target, '/fixture/compute.lock', root)
        assert 'executor.cpus = 4' in rendered
