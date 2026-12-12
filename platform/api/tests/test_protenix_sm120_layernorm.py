# Tests for sm_120+ LAYERNORM_TYPE=torch auto-selection in scripts/run_protenix_inference.py.
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
WRAPPER = ROOT / 'scripts' / 'run_protenix_inference.py'


def _load_wrapper():
    spec = importlib.util.spec_from_file_location('run_protenix_inference_sm120_test', WRAPPER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_nvidia_smi(stdout: str, returncode: int = 0):
    def _run(cmd, **kwargs):
        assert cmd[0] == 'nvidia-smi'
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr='')
    return _run


@pytest.mark.parametrize(
    'smi_out,visible,expected_log',
    [
        ('0, GPU-aaaa1111-0000, 12.0' + chr(10), None, 'sm_120'),
        ('0, GPU-aaaa1111-0000, 8.6' + chr(10) + '1, GPU-bbbb2222-0000, 12.1' + chr(10), '1', 'sm_121'),
        ('0, GPU-aaaa1111-0000, 8.6' + chr(10) + '1, GPU-bbbb2222-0000, 12.0' + chr(10), 'GPU-bbbb2222-0000', 'sm_120'),
    ],
)
def test_sm120_plus_sets_torch_layernorm(monkeypatch, capsys, smi_out, visible, expected_log):
    mod = _load_wrapper()
    monkeypatch.delenv('LAYERNORM_TYPE', raising=False)
    if visible is None:
        monkeypatch.delenv('CUDA_VISIBLE_DEVICES', raising=False)
    else:
        monkeypatch.setenv('CUDA_VISIBLE_DEVICES', visible)
    monkeypatch.setattr(mod.subprocess, 'run', _fake_nvidia_smi(smi_out))

    mod._configure_layernorm_for_gpu()

    assert os.environ.get('LAYERNORM_TYPE') == 'torch'
    out = capsys.readouterr().out
    assert expected_log in out
    assert 'LAYERNORM_TYPE=torch' in out


@pytest.mark.parametrize('cap', ['8.0', '8.6', '8.9', '9.0', '10.0'])
def test_pre_sm120_leaves_layernorm_unset(monkeypatch, capsys, cap):
    mod = _load_wrapper()
    monkeypatch.delenv('LAYERNORM_TYPE', raising=False)
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '0')
    monkeypatch.setattr(mod.subprocess, 'run', _fake_nvidia_smi(f'0, GPU-1111, {cap}' + chr(10)))

    mod._configure_layernorm_for_gpu()

    assert 'LAYERNORM_TYPE' not in os.environ
    assert capsys.readouterr().out == ''


def test_explicit_layernorm_type_is_preserved(monkeypatch, capsys):
    mod = _load_wrapper()
    monkeypatch.setenv('LAYERNORM_TYPE', 'fast_layernorm')
    monkeypatch.setattr(mod.subprocess, 'run', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('must not run nvidia-smi')))

    mod._configure_layernorm_for_gpu()

    assert os.environ.get('LAYERNORM_TYPE') == 'fast_layernorm'
    assert capsys.readouterr().out == ''


@pytest.mark.parametrize('visible', ['', '-1', 'NoDevFiles'])
def test_cpu_only_visible_devices_leaves_layernorm_unset(monkeypatch, visible):
    mod = _load_wrapper()
    monkeypatch.delenv('LAYERNORM_TYPE', raising=False)
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', visible)
    monkeypatch.setattr(mod.subprocess, 'run', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('must not run nvidia-smi')))

    mod._configure_layernorm_for_gpu()

    assert 'LAYERNORM_TYPE' not in os.environ


def test_missing_or_failing_nvidia_smi_leaves_layernorm_unset(monkeypatch):
    mod = _load_wrapper()
    monkeypatch.delenv('LAYERNORM_TYPE', raising=False)
    monkeypatch.delenv('CUDA_VISIBLE_DEVICES', raising=False)
    monkeypatch.setattr(mod.subprocess, 'run', _fake_nvidia_smi('', returncode=1))
    mod._configure_layernorm_for_gpu()
    assert 'LAYERNORM_TYPE' not in os.environ

    def _missing(*a, **kw):
        raise FileNotFoundError('nvidia-smi')
    monkeypatch.setattr(mod.subprocess, 'run', _missing)
    mod._configure_layernorm_for_gpu()
    assert 'LAYERNORM_TYPE' not in os.environ


def test_main_sets_layernorm_before_first_protenix_import_and_without_torch_probe(tmp_path):
    fake = tmp_path / 'fake'
    fake.mkdir()
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    smi = fake_bin / 'nvidia-smi'
    smi.write_text('#!/bin/sh' + chr(10) + 'echo 0, GPU-test-120, 12.0' + chr(10))
    smi.chmod(0o755)

    (fake / 'torch.py').write_text(
        'print(chr(84)+chr(79)+chr(82)+chr(67)+chr(72)+chr(95)+chr(73)+chr(77)+chr(80)+chr(79)+chr(82)+chr(84))' + chr(10)
        + 'class cuda:' + chr(10)
        + '    @staticmethod' + chr(10)
        + '    def is_available(): print(chr(67)+chr(85)+chr(68)+chr(65)+chr(95)+chr(67)+chr(72)+chr(69)+chr(67)+chr(75)); return True' + chr(10)
    )
    for pkg in ['runner', 'configs', 'protenix', 'protenix/data', 'protenix/data/inference']:
        (fake / pkg).mkdir(parents=True, exist_ok=True)
        (fake / pkg / '__init__.py').write_text('import os' + chr(10))
    (fake / 'configs' / 'configs_inference.py').write_text(
        'import os' + chr(10)
        + 'print(chr(67)+chr(79)+chr(78)+chr(70)+chr(73)+chr(71)+chr(95)+chr(76)+chr(78), os.environ.get(chr(76)+chr(65)+chr(89)+chr(69)+chr(82)+chr(78)+chr(79)+chr(82)+chr(77)+chr(95)+chr(84)+chr(89)+chr(80)+chr(69)))' + chr(10)
        + 'inference_configs = {}' + chr(10)
    )
    (fake / 'runner' / 'batch_inference.py').write_text(
        'import os, torch' + chr(10)
        + 'print(chr(82)+chr(85)+chr(78)+chr(78)+chr(69)+chr(82)+chr(95)+chr(76)+chr(78), os.environ.get(chr(76)+chr(65)+chr(89)+chr(69)+chr(82)+chr(78)+chr(79)+chr(82)+chr(77)+chr(95)+chr(84)+chr(89)+chr(80)+chr(69)))' + chr(10)
        + 'class Config(dict): sorted_by_ranking_score = False' + chr(10)
        + 'class Runner:' + chr(10)
        + '    configs = Config()' + chr(10)
        + '    def init_dumper(self, **kw): pass' + chr(10)
        + 'def get_default_runner(**kw): return Runner()' + chr(10)
        + 'def preprocess_input(filename, **kw): return filename' + chr(10)
    )
    (fake / 'runner' / 'inference.py').write_text('def infer_predict(*args): pass' + chr(10))
    (fake / 'protenix' / 'data' / 'inference' / 'json_to_feature.py').write_text('class SampleDictToFeatures:' + chr(10) + '    def build_full_atom_array(self): pass' + chr(10))
    inp = tmp_path / 'in.json'
    inp.write_text('[]')

    orig_path = os.environ.get('PATH', '')
    env = dict(
        os.environ,
        PYTHONPATH=str(fake),
        PATH=f'{fake_bin}:{Path(sys.executable).parent}:{orig_path}',
        CUDA_VISIBLE_DEVICES='0',
    )
    env.pop('LAYERNORM_TYPE', None)
    res = subprocess.run(
        [sys.executable, str(WRAPPER), '--input', str(inp), '--out_dir', str(tmp_path / 'out')],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    out = res.stdout + res.stderr
    assert res.returncode == 0, out
    assert 'CUDA_CHECK' not in out
    assert out.count('TORCH_IMPORT') == 1
    assert 'CONFIG_LN torch' in out
    assert 'RUNNER_LN torch' in out
