from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys
import types

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_wrapper_module(monkeypatch):
    scripts_dir = str(REPO_ROOT / 'scripts')
    if scripts_dir not in sys.path:
        monkeypatch.syspath_prepend(scripts_dir)
    fake_lib = types.ModuleType('lib')
    fake_bf = types.ModuleType('lib.boltz_fidelity')
    called = []
    fake_bf.install_native_chemistry_fix = lambda: called.append(True)
    fake_lib.boltz_fidelity = fake_bf
    monkeypatch.setitem(sys.modules, 'lib', fake_lib)
    monkeypatch.setitem(sys.modules, 'lib.boltz_fidelity', fake_bf)
    spec = importlib.util.spec_from_file_location(
        'bms_run_boltz_wrapper_test',
        REPO_ROOT / 'scripts' / 'run_boltz_wrapper.py',
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert called == [True]
    return mod


def test_ensure_writable_cache_env_overrides_unset_relative_and_unwritable(tmp_path, monkeypatch):
    work = tmp_path / 'task_work'
    work.mkdir()
    monkeypatch.chdir(work)
    unwritable_home = tmp_path / 'unwritable_home_file'
    unwritable_home.write_text('not-a-dir', encoding='utf-8')
    writable_triton = tmp_path / 'explicit_triton'
    writable_triton.mkdir()

    monkeypatch.setenv('HOME', str(unwritable_home))
    monkeypatch.delenv('XDG_CACHE_HOME', raising=False)
    monkeypatch.delenv('CUEQ_TRITON_CACHE_DIR', raising=False)
    monkeypatch.setenv('XDG_CONFIG_HOME', 'tmp')
    monkeypatch.setenv('NUMBA_CACHE_DIR', 'tmp')
    monkeypatch.setenv('TRITON_CACHE_DIR', str(writable_triton))

    mod = _load_wrapper_module(monkeypatch)
    for key in ('HOME', 'XDG_CACHE_HOME', 'XDG_CONFIG_HOME', 'CUEQ_TRITON_CACHE_DIR', 'NUMBA_CACHE_DIR'):
        val = Path(os.environ[key])
        assert val.is_absolute()
        assert val.is_dir()
        assert val.is_relative_to(work / 'tmp')
    assert os.environ['TRITON_CACHE_DIR'] == str(writable_triton)
    assert callable(mod._ensure_writable_cache_env)


def test_boltz_wrapper_uses_shared_jit_cache_and_keeps_cueq_private(tmp_path, monkeypatch):
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    smi = fake_bin / 'nvidia-smi'
    smi.write_text('#!/bin/sh\necho "8.0, 560.35.03"\n', encoding='utf-8')
    smi.chmod(0o755)

    shared_root = tmp_path / 'shared_jit'
    work1 = tmp_path / 'work1'
    work2 = tmp_path / 'work2'
    work1.mkdir()
    work2.mkdir()

    monkeypatch.setenv('PATH', f'{fake_bin}:{os.environ.get("PATH", "")}')
    monkeypatch.setenv('BMS_JIT_CACHE_ROOT', str(shared_root))
    monkeypatch.setenv('BMS_EXECUTING_IMAGE_SHA256', 'c' * 64)
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '0')

    snapshots = []
    for work in (work1, work2):
        monkeypatch.chdir(work)
        monkeypatch.delenv('TRITON_CACHE_DIR', raising=False)
        monkeypatch.setenv('NUMBA_CACHE_DIR', 'tmp')
        monkeypatch.delenv('CUEQ_TRITON_CACHE_DIR', raising=False)
        monkeypatch.delenv('XDG_CACHE_HOME', raising=False)
        monkeypatch.delenv('XDG_CONFIG_HOME', raising=False)
        monkeypatch.delenv('HOME', raising=False)
        _load_wrapper_module(monkeypatch)
        snapshots.append({
            'TRITON_CACHE_DIR': os.environ['TRITON_CACHE_DIR'],
            'NUMBA_CACHE_DIR': os.environ['NUMBA_CACHE_DIR'],
            'CUEQ_TRITON_CACHE_DIR': os.environ['CUEQ_TRITON_CACHE_DIR'],
            'XDG_CACHE_HOME': os.environ['XDG_CACHE_HOME'],
        })

    assert snapshots[0]['TRITON_CACHE_DIR'] == snapshots[1]['TRITON_CACHE_DIR']
    assert snapshots[0]['NUMBA_CACHE_DIR'] == snapshots[1]['NUMBA_CACHE_DIR']
    assert Path(snapshots[0]['TRITON_CACHE_DIR']).is_relative_to(shared_root)
    assert Path(snapshots[0]['NUMBA_CACHE_DIR']).is_relative_to(shared_root)
    assert Path(snapshots[0]['CUEQ_TRITON_CACHE_DIR']).is_relative_to(work1 / 'tmp')
    assert Path(snapshots[1]['CUEQ_TRITON_CACHE_DIR']).is_relative_to(work2 / 'tmp')
    assert snapshots[0]['CUEQ_TRITON_CACHE_DIR'] != snapshots[1]['CUEQ_TRITON_CACHE_DIR']

    # Explicit writable TRITON_CACHE_DIR override must still win over BMS_JIT_CACHE_ROOT.
    explicit_triton = tmp_path / 'caller_triton'
    explicit_triton.mkdir()
    monkeypatch.chdir(work1)
    monkeypatch.setenv('TRITON_CACHE_DIR', str(explicit_triton))
    _load_wrapper_module(monkeypatch)
    assert os.environ['TRITON_CACHE_DIR'] == str(explicit_triton)
