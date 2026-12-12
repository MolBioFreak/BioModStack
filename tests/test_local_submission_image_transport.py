"""LOCAL transport acceptance, not inference: real compiler/workflows, fake Apptainer.

Run from root, separately from API pytest (its BioXP guard blocks subprocesses).
No images are mounted and no scientific outputs are fabricated. The recorder
exits 73 at the first container command; Nextflow failure is the expected boundary.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def local_install(tmp_path, monkeypatch):
    for key in tuple(os.environ):
        if key.startswith(('BMS_', 'NXF_', 'APPTAINER_', 'SINGULARITY_')) or key in ('DATABASE_URL', 'BIOXP_LIVE_TESTS'):
            monkeypatch.delenv(key)
    for key, value in {
        'BMS_HOME': REPO, 'BMS_DATA': tmp_path / 'data',
        'BMS_RESULTS_DIR': tmp_path,
        'BMS_CONTAINER_DIR': tmp_path / 'containers',
        'BMS_WORK_DIR': tmp_path / 'work',
        'BMS_RUNTIME_IMAGE_STORE': tmp_path / 'store',
        'BMS_SCIENTIFIC_ARTIFACT_ROOT': tmp_path / 'artifacts',
        'XDG_CONFIG_HOME': tmp_path / 'config', 'XDG_CACHE_HOME': tmp_path / 'cache',
        'XDG_STATE_HOME': tmp_path / 'state', 'NXF_HOME': tmp_path / 'nxf',
        'NXF_OFFLINE': 'true', 'NXF_ANSI_LOG': 'false',
    }.items():
        monkeypatch.setenv(key, str(value))
    for path in (REPO, REPO / 'platform/api', REPO / 'scripts'):
        monkeypatch.syspath_prepend(str(path))
    from lib.shared_runtime_images import publish_image, verify_image
    source = tmp_path / 'synthetic-source.sif'
    source.write_bytes(b'SYNTHETIC IMAGE TRANSPORT FIXTURE; NOT A SCIENTIFIC IMAGE')
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    image = publish_image(source, tmp_path / 'store', digest)
    source.unlink()
    verify_image(image, digest)
    binary = tmp_path / 'bin'
    binary.mkdir()
    recorder = binary / 'apptainer'
    recorder.write_text(f'''#!{sys.executable}
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if '--version' in args or 'version' in args:
    print('apptainer version 1.4.0')
    raise SystemExit(0)
image = next(a for a in args if a.endswith('.sif') or a.startswith('/proc/self/fd/'))
s = os.stat(image)
record = dict(argv=args, image=image, resolved=os.path.realpath(image), device=s.st_dev,
              inode=s.st_ino, cwd=os.getcwd())
with open({str(tmp_path / 'invocations.jsonl')!r}, 'a') as f:
    f.write(json.dumps(record) + '\\n')
print('LOCAL_TRANSPORT_STOP: no scientific command executed', file=sys.stderr)
raise SystemExit(73)
''')
    recorder.chmod(0o755)
    monkeypatch.setenv('PATH', str(binary) + os.pathsep + os.environ['PATH'])
    return image, digest, recorder


@pytest.mark.parametrize('lane', ['protenix', 'confornets'])
def test_job_compiler_to_production_nextflow_apptainer(tmp_path, monkeypatch, local_install, lane):
    image, digest, recorder = local_install
    jars = sorted((Path.home() / '.nextflow/framework').glob('*/nextflow-*-one.jar'))
    if not jars or not shutil.which('java'):
        pytest.skip('installed Nextflow JAR and Java required; no downloads')
    from services import nextflow
    monkeypatch.setattr(nextflow, 'get_work_dir', lambda: tmp_path / 'work')
    # The executable shim only selects the installed offline JAR. Compiler argv,
    # registered entrypoint, production modules and image selectors are unchanged.
    launcher = recorder.with_name('nextflow')
    launcher.write_text('#!/bin/sh\nexec java -jar ' + str(jars[-1]) + ' "$@"\n')
    launcher.chmod(0o755)
    monkeypatch.setattr(nextflow, 'resolve_nextflow_executable', lambda: str(launcher))
    if lane == 'protenix':
        monkeypatch.setenv('BMS_PROTENIX_CONTAINER_PATH', str(image))
        from services.frustratometer.settings import default_settings
        settings = default_settings()
        params = dict(sequence='ACDE', sequence_name='transport', gpu_id=0,
                      protenix_use_msa=False, run_frustratometer=True,
                      frustratometer_settings=settings)
        model, mode, entrypoint, process_name = ('protenix', 'predict', 'structure_prediction.nf', 'ProtenixPredict')
    else:
        from lib.shared_runtime_images import publish_image
        weights = tmp_path / 'weights'
        weights.mkdir()
        monkeypatch.setenv('BMS_WEIGHTS', str(weights))
        monkeypatch.setenv('BMS_INPUTS', str(tmp_path / 'request'))
        ckpt_src = tmp_path / 'inert-confornets.pt'
        ckpt_src.write_bytes(b'INERT CONFORNETS CHECKPOINT FIXTURE; NOT MODEL WEIGHTS')
        ckpt_sha = hashlib.sha256(ckpt_src.read_bytes()).hexdigest()
        ckpt = publish_image(ckpt_src, weights, ckpt_sha)
        ckpt_src.unlink()
        monkeypatch.setenv('BMS_CM_CONFORNETS_CONTAINER_PATH', str(image))
        request = tmp_path / 'request/cm_request_v1.json'
        request.parent.mkdir()
        # Minimal routing input: not claimed to be a scientifically valid request.
        # The first canonical container (request prep) is stopped before reading it.
        request.write_text(json.dumps(dict(schema_name='cm_request', schema_version=1,
            request_id='transport', backend='confornets', frustratometer_requiredness='required',
            feature_policy={'mode': 'features_disabled_control_v1'}, confornets={'confornet_count': 1, 'checkpoint': {'path': str(ckpt), 'sha256': ckpt_sha}},
            frustratometer_settings={}, targets=[dict(target_id='transport', target_order=0)], ordered_seeds=[42])))
        params = dict(cm_request_path=str(request), gpu_id=0, run_frustratometer=True)
        model, mode, entrypoint, process_name = ('conformational_mapping', 'map', 'conformational_mapping.nf', 'PrepCanonicalConforNetsRequest')
    job = SimpleNamespace(id='local-transport', model_id=model, mode=mode, params=params, provenance={})
    command = nextflow.build_job_nextflow_command(job, params, str(tmp_path / 'output'))
    assert command[2] == 'workflows/' + entrypoint
    # No selector flag is manually injected. Local inheritance is supported;
    # if the compiler later makes selection explicit it must preserve authority.
    for flag in ('--protenix_container_path', '--cm_confornets_container_path'):
        if flag in command:
            assert command[command.index(flag) + 1] == str(image)
    # Preserve the compiler's relative entrypoint using unmodified source symlinks.
    (tmp_path / 'workflows').symlink_to(REPO / 'workflows', target_is_directory=True)
    (tmp_path / 'modules').symlink_to(REPO / 'modules', target_is_directory=True)
    (tmp_path / 'conf').symlink_to(REPO / 'conf', target_is_directory=True)
    (tmp_path / 'nextflow.config').write_text((REPO / 'nextflow.config').read_text() + '''
process.executor = 'local'
process.cpus = 1
process.memory = '256 MB'
process.errorStrategy = 'terminate'
process.maxRetries = 0
apptainer.enabled = true
apptainer.autoMounts = true
''')
    result = subprocess.run(command + ['-offline'], cwd=tmp_path, capture_output=True, text=True, timeout=150)
    diagnostic = result.stdout + result.stderr
    log = tmp_path / 'invocations.jsonl'
    assert log.exists(), diagnostic
    records = [json.loads(line) for line in log.read_text().splitlines()]
    assert result.returncode != 0, diagnostic
    assert 'LOCAL_TRANSPORT_STOP' in diagnostic, diagnostic
    assert process_name in diagnostic, diagnostic
    assert len(records) == 1, records
    assert records[0]['image'] == str(image)
    assert (records[0]['device'], records[0]['inode']) == (image.stat().st_dev, image.stat().st_ino)
    task = Path(records[0]['cwd'])
    assert task.is_relative_to(tmp_path / 'work')
    assert not list((tmp_path / 'work').rglob('*.sif'))
    assert not (tmp_path / 'containers/protenix.sif').exists()
    assert not (tmp_path / 'containers/confornets-canonical.sif').exists()
    from lib.shared_runtime_images import verify_image
    verify_image(image, digest)
    print(f'{lane}: actual Job compiler -> {entrypoint} -> {process_name} -> fake Apptainer; canonical inode={image.stat().st_ino}; task SIFs=0; intentionally stopped before science')


def test_standalone_frustratometer_to_pinned_apptainer_and_digest_rejection(tmp_path, monkeypatch, local_install):
    """Standalone PyTorch Frustratometer -> real compiler/workflow -> pinned CAS image."""
    image, digest, recorder = local_install
    jars = sorted((Path.home() / '.nextflow/framework').glob('*/nextflow-*-one.jar'))
    if not jars or not shutil.which('java'):
        pytest.skip('installed Nextflow JAR and Java required; no downloads')
    from lib.runtime_image_lifecycle import commit_release, transaction
    from lib.shared_runtime_images import verify_image
    from services import nextflow
    from services.frustratometer.jobs import prepare_for_job
    from services.remote_execution import images
    store = tmp_path / 'store'
    selector = 'BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF'
    with transaction(store):
        commit_release(store, 'production', {selector: dict(path=str(image), sha256=digest)})
    monkeypatch.setenv(selector, str(image))
    monkeypatch.setenv('BMS_RUNTIME_IMAGE_LANE', 'production')
    monkeypatch.setenv('BMS_CONTAINER_EXECUTABLE', str(recorder))
    monkeypatch.setenv('BMS_INPUTS', str(tmp_path / 'inputs'))
    monkeypatch.setattr(nextflow, 'get_work_dir', lambda: tmp_path / 'work')
    launcher = recorder.with_name('nextflow')
    launcher.write_text('#!/bin/sh\nexec java -jar ' + str(jars[-1]) + ' "$@"\n')
    launcher.chmod(0o755)
    monkeypatch.setattr(nextflow, 'resolve_nextflow_executable', lambda: str(launcher))
    inputs = tmp_path / 'inputs'
    inputs.mkdir(parents=True, exist_ok=True)
    pdb = inputs / 'synthetic.pdb'
    pdb.write_bytes((REPO / 'platform/api/assets/md/admitted_structures/1AKI.pdb').read_bytes())
    output_dir = tmp_path / 'output'
    output_dir.mkdir(parents=True, exist_ok=True)
    prepared = prepare_for_job('analyze', {'target_pdb': str(pdb)}, output_dir / 'prepared', allowed_roots=(tmp_path,))
    params = {'target_pdb': str(pdb), 'gpu_id': 0, **prepared}
    job = SimpleNamespace(id='local-frustra', model_id='pytorch_frustratometer', mode='analyze', params=params, provenance={})
    command = nextflow.build_job_nextflow_command(job, params, str(output_dir))
    assert command[2] == 'workflows/frustratometer_analysis.nf'
    assert command[command.index('--pytorch_frustratometer_container_path') + 1] == str(image)
    (tmp_path / 'workflows').symlink_to(REPO / 'workflows', target_is_directory=True)
    (tmp_path / 'modules').symlink_to(REPO / 'modules', target_is_directory=True)
    (tmp_path / 'conf').symlink_to(REPO / 'conf', target_is_directory=True)
    (tmp_path / 'nextflow.config').write_text((REPO / 'nextflow.config').read_text() + '\nprocess.executor = "local"\nprocess.cpus = 1\nprocess.memory = "256 MB"\nprocess.errorStrategy = "terminate"\nprocess.maxRetries = 0\n')
    result = subprocess.run(command + ['-offline'], cwd=tmp_path, capture_output=True, text=True, timeout=150)
    diagnostic = result.stdout + result.stderr
    log = tmp_path / 'invocations.jsonl'
    assert log.exists(), diagnostic
    records = [json.loads(line) for line in log.read_text().splitlines()]
    assert result.returncode != 0 and 'LOCAL_TRANSPORT_STOP' in diagnostic, diagnostic
    assert 'RunPyTorchFrustratometer' in diagnostic, diagnostic
    assert len(records) == 1, records
    assert records[0]['image'] == str(image)
    assert (records[0]['device'], records[0]['inode']) == (image.stat().st_dev, image.stat().st_ino)
    assert not list((tmp_path / 'work').rglob('*.sif'))
    assert not (tmp_path / 'containers/pytorch_frustratometer.sif').exists()
    verify_image(image, digest)
    image.chmod(0o600)
    image.write_bytes(b'tampered scientific image bytes')
    image.chmod(0o400)
    with pytest.raises((OSError, RuntimeError, ValueError)):
        images.resolve_image('pytorch_frustratometer.sif', tmp_path / 'containers')
