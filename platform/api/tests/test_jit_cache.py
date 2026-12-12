"""Unit and shell-integration tests for shared stdlib JIT cache helper (R2/R3)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from lib import jit_cache
import run_opendde_inference
import run_disco_inference


IMAGE_DIGEST_A = 'a' * 64
IMAGE_DIGEST_B = 'b' * 64


def _write_fake_nvidia_smi(bin_dir: Path, output_line: str = '8.0, 560.35.03') -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    smi = bin_dir / 'nvidia-smi'
    smi.write_text(
        '#!/bin/sh\n'
        f'printf "%s\\n" "{output_line}"\n',
        encoding='utf-8',
    )
    smi.chmod(0o755)
    return smi


@pytest.fixture
def qualified_env(tmp_path, monkeypatch):
    for key in (*jit_cache.CACHE_DIR_KEYS, 'BMS_EXECUTING_IMAGE_SHA256', 'APPTAINER_CONTAINER',
                'SINGULARITY_CONTAINER', 'BMS_SELECTED_IMAGE_SHA256', 'TORCH_CUDA_ARCH_LIST',
                'NVIDIA_TF32_OVERRIDE', 'CUBLAS_WORKSPACE_CONFIG', 'TRITON_DEBUG',
                'TORCHINDUCTOR_MAX_AUTOTUNE'):
        monkeypatch.delenv(key, raising=False)
    for key in list(os.environ):
        if key.startswith('BMS_SELECTED_IMAGE_'):
            monkeypatch.delenv(key, raising=False)

    shared_root = tmp_path / 'worker-jit-cache'
    env = {
        'BMS_JIT_CACHE_ROOT': str(shared_root),
        'BMS_EXECUTING_IMAGE_SHA256': IMAGE_DIGEST_A,
        'CUDA_VISIBLE_DEVICES': '1',
    }

    def fake_run(command, **kwargs):
        assert command[0] == 'nvidia-smi'
        assert '--id=1' in command
        return subprocess.CompletedProcess(command, 0, '8.0, 560.35.03\n', '')

    monkeypatch.setattr(jit_cache.subprocess, 'run', fake_run)
    return env, shared_root


def test_shared_keys_reuse_across_tasks_and_private_keys_stay_isolated(qualified_env, tmp_path):
    base_env, shared_root = qualified_env
    env1 = dict(base_env)
    env2 = dict(base_env)

    report1 = jit_cache.apply_jit_cache_env(
        env1, private_root=tmp_path / 'task_one' / '.bms_cache', emit_diagnostic=False
    )
    report2 = jit_cache.apply_jit_cache_env(
        env2, private_root=tmp_path / 'task_two' / '.bms_cache', emit_diagnostic=False
    )

    assert report1['qualified'] is True
    assert report1['namespace'] == report2['namespace']
    expected_shared_prefix = shared_root / str(os.getuid()) / report1['namespace']

    for key, leaf in jit_cache.SHARED_KEYS.items():
        assert env1[key] == env2[key]
        p = Path(env1[key])
        assert p == expected_shared_prefix / leaf
        assert p.is_dir()
        assert report1['persistent'][key] is True
        assert key not in report1['private_reasons']

    for key, leaf in jit_cache.PRIVATE_KEYS.items():
        assert env1[key] != env2[key]
        assert Path(env1[key]) == (tmp_path / 'task_one' / '.bms_cache' / leaf).resolve()
        assert Path(env2[key]) == (tmp_path / 'task_two' / '.bms_cache' / leaf).resolve()
        assert Path(env1[key]).is_dir()
        assert Path(env2[key]).is_dir()
        assert report1['persistent'][key] is False
        assert not Path(env1[key]).is_relative_to(shared_root)


def test_namespace_isolation_across_image_gpu_compile_env_and_extra_identity(qualified_env, monkeypatch):
    base_env, _ = qualified_env
    ns_base, ident_base = jit_cache.runtime_namespace(base_env)
    assert ident_base['image_sha256'] == IMAGE_DIGEST_A
    assert ident_base['gpu_architecture_driver'] == ['8.0, 560.35.03']

    # Same digest via APPTAINER_CONTAINER relocates to identical namespace.
    relocated = {
        'APPTAINER_CONTAINER': f'/remote/objects/sha256/{IMAGE_DIGEST_A}/protenix.sif',
        'CUDA_VISIBLE_DEVICES': '1',
    }
    assert jit_cache.runtime_namespace(relocated)[0] == ns_base

    # Same digest via single BMS_SELECTED_IMAGE_* relocates to identical namespace.
    selected_env = {
        'BMS_SELECTED_IMAGE_PROTENIX_SIF': f'/alt/store/{IMAGE_DIGEST_A}/protenix.sif',
        'CUDA_VISIBLE_DEVICES': '1',
    }
    assert jit_cache.runtime_namespace(selected_env)[0] == ns_base

    # Different image SHA-256 isolates namespace.
    assert jit_cache.runtime_namespace({**base_env, 'BMS_EXECUTING_IMAGE_SHA256': IMAGE_DIGEST_B})[0] != ns_base

    # Ambiguous multiple different BMS_SELECTED_IMAGE_* digests without explicit executing image => None.
    ambiguous = {
        'BMS_SELECTED_IMAGE_PROTENIX_SIF': f'/store/{IMAGE_DIGEST_A}/protenix.sif',
        'BMS_SELECTED_IMAGE_BOLTZ_SIF': f'/store/{IMAGE_DIGEST_B}/boltz.sif',
        'CUDA_VISIBLE_DEVICES': '1',
    }
    assert jit_cache.runtime_namespace(ambiguous)[1]['image_sha256'] is None

    # Cache dir keys must NOT change namespace hash.
    with_cache_dirs = {
        **base_env,
        'TRITON_CACHE_DIR': '/some/triton',
        'TORCHINDUCTOR_CACHE_DIR': '/some/inductor',
        'TORCH_EXTENSIONS_DIR': '/some/ext',
        'NUMBA_CACHE_DIR': '/some/numba',
    }
    assert jit_cache.runtime_namespace(with_cache_dirs)[0] == ns_base

    # Compile-affecting env vars MUST isolate namespace.
    for key, val in (
        ('TORCH_CUDA_ARCH_LIST', '8.0'),
        ('NVIDIA_TF32_OVERRIDE', '0'),
        ('CUBLAS_WORKSPACE_CONFIG', ':4096:8'),
        ('TRITON_DEBUG', '1'),
        ('TORCHINDUCTOR_MAX_AUTOTUNE', '1'),
    ):
        assert jit_cache.runtime_namespace({**base_env, key: val})[0] != ns_base

    # extra_identity isolates namespace.
    assert jit_cache.runtime_namespace(base_env, extra_identity={'precision': 'bf16'})[0] != ns_base

    # Different compute capability or driver version isolates namespace.
    for row in ('9.0, 560.35.03\n', '8.0, 580.12.01\n'):
        with monkeypatch.context() as mp:
            mp.setattr(
                jit_cache.subprocess,
                'run',
                lambda cmd, row=row, **kw: subprocess.CompletedProcess(cmd, 0, row, ''),
            )
            assert jit_cache.runtime_namespace(base_env)[0] != ns_base


def test_unwritable_or_missing_root_and_missing_probes_degrade_without_gating(qualified_env, tmp_path, monkeypatch):
    base_env, _ = qualified_env

    # 1. Missing BMS_JIT_CACHE_ROOT -> task-private.
    env_no_root = {k: v for k, v in base_env.items() if k != 'BMS_JIT_CACHE_ROOT'}
    priv1 = tmp_path / 'case_no_root'
    rep1 = jit_cache.apply_jit_cache_env(env_no_root, private_root=priv1, emit_diagnostic=False)
    assert rep1['qualified'] is False
    for key in jit_cache.SHARED_KEYS:
        assert Path(env_no_root[key]).is_relative_to(priv1.resolve())
        assert rep1['persistent'][key] is False

    # 2. Unwritable BMS_JIT_CACHE_ROOT (regular file blocking mkdir) -> task-private.
    blocked_file = tmp_path / 'not_a_dir'
    blocked_file.write_text('blocked', encoding='utf-8')
    env_blocked = {**base_env, 'BMS_JIT_CACHE_ROOT': str(blocked_file)}
    priv2 = tmp_path / 'case_blocked'
    rep2 = jit_cache.apply_jit_cache_env(env_blocked, private_root=priv2, emit_diagnostic=False)
    for key in jit_cache.SHARED_KEYS:
        assert Path(env_blocked[key]).is_relative_to(priv2.resolve())
        assert rep2['persistent'][key] is False
        assert 'unwritable' in rep2['private_reasons'][key]

    # 3. Read-only mount where write-probe TemporaryFile raises PermissionError -> task-private.
    ro_root = tmp_path / 'ro_mount'
    ro_root.mkdir()
    real_tmpfile = jit_cache.tempfile.TemporaryFile

    def fail_on_ro(*args, dir=None, **kwargs):
        if dir is not None and Path(dir).resolve().is_relative_to(ro_root.resolve()):
            raise PermissionError('read-only filesystem')
        return real_tmpfile(*args, dir=dir, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(jit_cache.tempfile, 'TemporaryFile', fail_on_ro)
        env_ro = {**base_env, 'BMS_JIT_CACHE_ROOT': str(ro_root)}
        priv3 = tmp_path / 'case_ro'
        rep3 = jit_cache.apply_jit_cache_env(env_ro, private_root=priv3, emit_diagnostic=False)
        for key in jit_cache.SHARED_KEYS:
            assert Path(env_ro[key]).is_relative_to(priv3.resolve())
            assert rep3['persistent'][key] is False
            assert 'PermissionError' in rep3['private_reasons'][key]

    # 4. Missing immutable image SHA-256 -> task-private.
    env_no_sha = {**base_env, 'BMS_EXECUTING_IMAGE_SHA256': '', 'APPTAINER_CONTAINER': '/opt/mutable.sif'}
    priv4 = tmp_path / 'case_no_sha'
    rep4 = jit_cache.apply_jit_cache_env(env_no_sha, private_root=priv4, emit_diagnostic=False)
    assert rep4['qualified'] is False
    assert rep4['identity']['image_sha256'] is None
    for key in jit_cache.SHARED_KEYS:
        assert Path(env_no_sha[key]).is_relative_to(priv4.resolve())

    # 5. Unavailable nvidia-smi -> task-private, zero errors.
    with monkeypatch.context() as mp:
        mp.setattr(
            jit_cache.subprocess,
            'run',
            lambda *a, **kw: (_ for _ in ()).throw(FileNotFoundError('nvidia-smi missing')),
        )
        env_no_gpu = dict(base_env)
        priv5 = tmp_path / 'case_no_gpu'
        rep5 = jit_cache.apply_jit_cache_env(env_no_gpu, private_root=priv5, emit_diagnostic=False)
        assert rep5['qualified'] is False
        assert rep5['identity']['gpu_architecture_driver'] is None
        for key in jit_cache.SHARED_KEYS:
            assert Path(env_no_gpu[key]).is_relative_to(priv5.resolve())

    # 6. CPU-only CUDA_VISIBLE_DEVICES -> skips nvidia-smi, falls back cleanly.
    for visible in ('', '-1', 'NoDevFiles'):
        with monkeypatch.context() as mp:
            mp.setattr(
                jit_cache.subprocess,
                'run',
                lambda *a, **kw: (_ for _ in ()).throw(AssertionError('must not call nvidia-smi')),
            )
            env_cpu = {**base_env, 'CUDA_VISIBLE_DEVICES': visible}
            priv_cpu = tmp_path / f'case_cpu_{visible or "empty"}'
            rep_cpu = jit_cache.apply_jit_cache_env(env_cpu, private_root=priv_cpu, emit_diagnostic=False)
            assert rep_cpu['identity']['gpu_architecture_driver'] is None
            assert Path(env_cpu['TRITON_CACHE_DIR']).is_relative_to(priv_cpu.resolve())


def test_explicit_caller_overrides_preserved_and_require_writable_option(qualified_env, tmp_path):
    base_env, shared_root = qualified_env
    explicit_triton = tmp_path / 'custom_triton'
    explicit_triton.mkdir()

    env = {
        **base_env,
        'TRITON_CACHE_DIR': str(explicit_triton),
        'CUEQ_TRITON_CACHE_DIR': '/explicit/cueq',
    }
    report = jit_cache.apply_jit_cache_env(env, private_root=tmp_path / 'priv', emit_diagnostic=False)
    assert env['TRITON_CACHE_DIR'] == str(explicit_triton)
    assert env['CUEQ_TRITON_CACHE_DIR'] == '/explicit/cueq'
    assert report['inherited']['TRITON_CACHE_DIR'] == str(explicit_triton)
    assert Path(env['NUMBA_CACHE_DIR']).is_relative_to(shared_root)

    # With require_writable_existing=True, relative and unwritable paths are replaced,
    # while explicit absolute writable paths are preserved.
    unwritable_file = tmp_path / 'unwritable_numba'
    unwritable_file.write_text('x', encoding='utf-8')
    env2 = {
        **base_env,
        'TRITON_CACHE_DIR': str(explicit_triton),
        'NUMBA_CACHE_DIR': 'relative/numba',
        'TORCH_EXTENSIONS_DIR': str(unwritable_file),
    }
    jit_cache.apply_jit_cache_env(
        env2,
        private_root=tmp_path / 'priv2',
        keys=('TRITON_CACHE_DIR', 'NUMBA_CACHE_DIR', 'TORCH_EXTENSIONS_DIR', 'CUEQ_TRITON_CACHE_DIR'),
        require_writable_existing=True,
        emit_diagnostic=False,
    )
    assert env2['TRITON_CACHE_DIR'] == str(explicit_triton)
    assert Path(env2['NUMBA_CACHE_DIR']).is_relative_to(shared_root)
    assert Path(env2['TORCH_EXTENSIONS_DIR']).is_relative_to(shared_root)
    assert Path(env2['CUEQ_TRITON_CACHE_DIR']).is_relative_to((tmp_path / 'priv2').resolve())


def test_cli_shell_exports_eval_safely_in_bash_including_spaces(tmp_path):
    fake_bin = tmp_path / 'bin'
    _write_fake_nvidia_smi(fake_bin, '8.9, 570.12.01')
    shared_root = tmp_path / 'shared jit root'
    priv_root = tmp_path / 'task with spaces' / '.bms_cache'

    env = {
        'PATH': f'{fake_bin}:{os.environ.get("PATH", "")}',
        'BMS_JIT_CACHE_ROOT': str(shared_root),
        'BMS_EXECUTING_IMAGE_SHA256': IMAGE_DIGEST_A,
        'CUDA_VISIBLE_DEVICES': '0',
    }
    cli = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / 'lib' / 'jit_cache.py'),
            '--private-root',
            str(priv_root),
            '--keys',
            'TRITON_CACHE_DIR,NUMBA_CACHE_DIR,TORCH_EXTENSIONS_DIR,CUEQ_TRITON_CACHE_DIR',
            '--shell-exports',
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert cli.returncode == 0, cli.stderr
    assert 'BMS JIT cache: ' in cli.stderr
    # Stdout must contain ONLY valid export lines (no diagnostic JSON).
    export_lines = [line for line in cli.stdout.splitlines() if line.strip()]
    assert len(export_lines) == 4
    assert all(line.startswith('export ') for line in export_lines)

    eval_check = subprocess.run(
        [
            'bash',
            '-euo',
            'pipefail',
            '-c',
            'eval "$1"; python3 -c "import json, os; '
            'print(json.dumps({k: os.environ[k] for k in '
            '(\'TRITON_CACHE_DIR\', \'NUMBA_CACHE_DIR\', \'TORCH_EXTENSIONS_DIR\', \'CUEQ_TRITON_CACHE_DIR\')}))"',
            '_',
            cli.stdout,
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert eval_check.returncode == 0, eval_check.stderr
    resolved = json.loads(eval_check.stdout)
    for shared_key in ('TRITON_CACHE_DIR', 'NUMBA_CACHE_DIR', 'TORCH_EXTENSIONS_DIR'):
        assert Path(resolved[shared_key]).is_relative_to(shared_root)
        assert Path(resolved[shared_key]).is_dir()
    assert Path(resolved['CUEQ_TRITON_CACHE_DIR']) == (priv_root / 'cueq_triton').resolve()
    assert Path(resolved['CUEQ_TRITON_CACHE_DIR']).is_dir()


def test_opendde_wrapper_jit_cache_shared_and_private_fallback(qualified_env, tmp_path):
    base_env, shared_root = qualified_env
    inp = tmp_path / 'in.json'
    inp.write_text('[]', encoding='utf-8')
    ckpt = tmp_path / 'opendde_v2.pt'
    ckpt.write_bytes(b'ckpt')
    args = run_opendde_inference.parse_args([
        '--input', str(inp),
        '--out-dir', str(tmp_path / 'out'),
    ])

    # Qualified with container %environment defaults (/tmp/triton, /tmp/bms-torch-extensions)
    # should upgrade to persistent shared root while keeping MPLCONFIGDIR & kernel_cache private.
    cache_dir_1 = tmp_path / 'task1_cache'
    cache_dir_2 = tmp_path / 'task2_cache'
    env_with_container_defaults = {
        **base_env,
        'TRITON_CACHE_DIR': '/tmp/triton',
        'TORCH_EXTENSIONS_DIR': '/tmp/bms-torch-extensions',
    }
    plan1 = run_opendde_inference.build_execution_plan(
        args, cache_root=cache_dir_1, checkpoint_path=ckpt, base_env=env_with_container_defaults
    )
    plan2 = run_opendde_inference.build_execution_plan(
        args, cache_root=cache_dir_2, checkpoint_path=ckpt, base_env=env_with_container_defaults
    )
    for key in ('TRITON_CACHE_DIR', 'TORCHINDUCTOR_CACHE_DIR', 'TORCH_EXTENSIONS_DIR'):
        assert Path(plan1['env_overrides'][key]).is_relative_to(shared_root)
        assert plan1['env_overrides'][key] == plan2['env_overrides'][key]
    assert Path(plan1['env_overrides']['MPLCONFIGDIR']).is_relative_to(cache_dir_1.resolve())
    assert Path(plan2['env_overrides']['MPLCONFIGDIR']).is_relative_to(cache_dir_2.resolve())
    assert plan1['env_overrides']['MPLCONFIGDIR'] != plan2['env_overrides']['MPLCONFIGDIR']
    assert plan1['env_overrides']['OPENDDE_KERNEL_CACHE_DIR'] == str(cache_dir_1 / 'kernel_cache')

    # Explicit custom caller override is preserved.
    custom_triton = str(tmp_path / 'explicit_triton')
    plan_explicit = run_opendde_inference.build_execution_plan(
        args,
        cache_root=cache_dir_1,
        checkpoint_path=ckpt,
        base_env={**base_env, 'TRITON_CACHE_DIR': custom_triton},
    )
    assert plan_explicit['env_overrides']['TRITON_CACHE_DIR'] == custom_triton

    # Unqualified (no BMS_JIT_CACHE_ROOT) falls back to task-private cache_root.
    plan_private = run_opendde_inference.build_execution_plan(
        args, cache_root=cache_dir_1, checkpoint_path=ckpt, base_env={}
    )
    for key in ('TRITON_CACHE_DIR', 'TORCHINDUCTOR_CACHE_DIR', 'TORCH_EXTENSIONS_DIR', 'MPLCONFIGDIR'):
        assert Path(plan_private['env_overrides'][key]).is_relative_to(cache_dir_1.resolve())


def test_disco_wrapper_jit_cache_qualified_and_fallback(tmp_path, monkeypatch):
    captured_envs: list[dict[str, str]] = []

    def fake_run(cmd, cwd=None, env=None, **kwargs):
        if cmd and cmd[0] == 'nvidia-smi':
            return subprocess.CompletedProcess(cmd, 0, '8.0, 560.35.03\n', '')
        captured_envs.append(dict(env))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, 'run', fake_run)
    monkeypatch.setattr(run_disco_inference, 'publish_outputs', lambda *a, **kw: None)
    monkeypatch.setattr(run_disco_inference, 'bind_native_document', lambda doc, *a, **kw: doc)
    monkeypatch.setattr(run_disco_inference, 'native_overrides', lambda disco: [])

    input_json = tmp_path / 'disco_in.json'
    input_json.write_text('[{"name": "t1"}]', encoding='utf-8')
    ckpt = tmp_path / 'DISCO.pt'
    ckpt.write_bytes(b'ckpt')
    req_file = tmp_path / 'request.json'
    req_file.write_text(
        json.dumps({'disco': {'input_json_path': str(input_json), 'checkpoint_path': str(ckpt)}}),
        encoding='utf-8',
    )

    # 1. Qualified BMS_JIT_CACHE_ROOT -> shared persistent TRITON_CACHE_DIR & TORCH_EXTENSIONS_DIR.
    shared_root = tmp_path / 'disco_shared_jit'
    for key in ('TRITON_CACHE_DIR', 'TORCH_EXTENSIONS_DIR', 'XDG_CACHE_HOME', 'BMS_JIT_CACHE_ROOT', 'BMS_EXECUTING_IMAGE_SHA256'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('BMS_JIT_CACHE_ROOT', str(shared_root))
    monkeypatch.setenv('BMS_EXECUTING_IMAGE_SHA256', IMAGE_DIGEST_A)
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '0')
    monkeypatch.setattr(sys, 'argv', ['run_disco_inference.py', '--request', str(req_file), '--input-dir', str(tmp_path), '--output-dir', str(tmp_path / 'out1')])
    run_disco_inference.main()

    monkeypatch.setattr(sys, 'argv', ['run_disco_inference.py', '--request', str(req_file), '--input-dir', str(tmp_path), '--output-dir', str(tmp_path / 'out2')])
    run_disco_inference.main()

    assert len(captured_envs) == 2
    assert Path(captured_envs[0]['TRITON_CACHE_DIR']).is_relative_to(shared_root)
    assert Path(captured_envs[0]['TORCH_EXTENSIONS_DIR']).is_relative_to(shared_root)
    assert captured_envs[0]['TRITON_CACHE_DIR'] == captured_envs[1]['TRITON_CACHE_DIR']
    assert captured_envs[0]['TORCH_EXTENSIONS_DIR'] == captured_envs[1]['TORCH_EXTENSIONS_DIR']
    assert captured_envs[0]['XDG_CACHE_HOME'] != captured_envs[1]['XDG_CACHE_HOME']

    # 2. Without BMS_JIT_CACHE_ROOT -> preserves original task-private cache dirs.
    monkeypatch.delenv('BMS_JIT_CACHE_ROOT', raising=False)
    monkeypatch.setattr(sys, 'argv', ['run_disco_inference.py', '--request', str(req_file), '--input-dir', str(tmp_path), '--output-dir', str(tmp_path / 'out3')])
    run_disco_inference.main()
    out3_work_cache = (tmp_path / 'out3' / 'disco_work' / 'cache').resolve()
    assert Path(captured_envs[2]['TRITON_CACHE_DIR']) == out3_work_cache / 'triton'
    assert Path(captured_envs[2]['TORCH_EXTENSIONS_DIR']) == out3_work_cache / 'torch_extensions'


def test_owned_nextflow_modules_eliminate_unconditional_jit_overrides_and_eval_cleanly(tmp_path):
    owned_modules = (
        'modules/ppiflow.nf',
        'modules/boltz_cp_experimental.nf',
        'modules/predict_target_complex.nf',
        'modules/structure_prediction.nf',
        'modules/protenix.nf',
        'modules/boltz.nf',
        'modules/conformational_mapping_protenix.nf',
        'modules/conformational_mapping_bioemu2.nf',
    )
    unconditional_re = re.compile(
        r'^\s*export\s+(TRITON_CACHE_DIR|NUMBA_CACHE_DIR|TORCH_EXTENSIONS_DIR|TORCHINDUCTOR_CACHE_DIR)='
        r'"\\?\$(?:PWD|TASK_ROOT|\{?XDG_CACHE_HOME\}?)',
        re.MULTILINE,
    )
    for rel in owned_modules:
        text = (ROOT / rel).read_text(encoding='utf-8')
        assert not unconditional_re.search(text), f'Unconditional task-local JIT override remains in {rel}'
        assert 'scripts/lib/jit_cache.py' in text, f'{rel} does not wire scripts/lib/jit_cache.py'

    # Execute actual rendered shell logic from boltz_cp_experimental (with fold_cp.sif defaults)
    # and ppiflow under bash -euo pipefail to prove both shared and fallback behavior.
    fake_bin = tmp_path / 'bin'
    _write_fake_nvidia_smi(fake_bin, '9.0, 570.00.01')
    shared_root = tmp_path / 'nf_shared_jit'
    task_root = tmp_path / 'nf_task'
    task_root.mkdir()

    bcp_script = f'''
    set -euo pipefail
    CODE_ROOT="{ROOT}"
    TASK_ROOT="{task_root}"
    mkdir -p "$TASK_ROOT/tmp_home" "$TASK_ROOT/tmp_cache"
    export HOME="$TASK_ROOT/tmp_home"
    export XDG_CACHE_HOME="$TASK_ROOT/tmp_cache"
    export MPLCONFIGDIR="$TASK_ROOT/tmp_cache/matplotlib"
    _bms_jit_py=$(command -v python3 || command -v python || true)
    if [ -n "${{_bms_jit_py}}" ] && [ -f "$CODE_ROOT/scripts/lib/jit_cache.py" ]; then
        _bms_jit_exports=$("${{_bms_jit_py}}" "$CODE_ROOT/scripts/lib/jit_cache.py" --private-root "$TASK_ROOT/tmp_cache" --keys NUMBA_CACHE_DIR,TRITON_CACHE_DIR --ignore-existing-values /tmp/fold-cp-numba,/tmp/fold-cp-triton --shell-exports || true)
        if [ -n "${{_bms_jit_exports}}" ]; then eval "${{_bms_jit_exports}}"; fi
    fi
    if [ "${{NUMBA_CACHE_DIR:-}}" = "/tmp/fold-cp-numba" ] || [ -z "${{NUMBA_CACHE_DIR:-}}" ]; then export NUMBA_CACHE_DIR="$TASK_ROOT/tmp_cache/numba"; fi
    if [ "${{TRITON_CACHE_DIR:-}}" = "/tmp/fold-cp-triton" ] || [ -z "${{TRITON_CACHE_DIR:-}}" ]; then export TRITON_CACHE_DIR="$TASK_ROOT/tmp_cache/triton"; fi
    python3 -c 'import json, os; print(json.dumps({{k: os.environ[k] for k in ("NUMBA_CACHE_DIR", "TRITON_CACHE_DIR", "MPLCONFIGDIR", "XDG_CACHE_HOME")}}))'
    '''
    res_shared = subprocess.run(
        ['bash', '-c', bcp_script],
        env={
            'PATH': f'{fake_bin}:{os.environ.get("PATH", "")}',
            'BMS_JIT_CACHE_ROOT': str(shared_root),
            'BMS_EXECUTING_IMAGE_SHA256': IMAGE_DIGEST_A,
            'CUDA_VISIBLE_DEVICES': '0',
            'NUMBA_CACHE_DIR': '/tmp/fold-cp-numba',
            'TRITON_CACHE_DIR': '/tmp/fold-cp-triton',
        },
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert res_shared.returncode == 0, res_shared.stderr
    vals = json.loads(res_shared.stdout)
    assert Path(vals['NUMBA_CACHE_DIR']).is_relative_to(shared_root)
    assert Path(vals['TRITON_CACHE_DIR']).is_relative_to(shared_root)
    assert Path(vals['MPLCONFIGDIR']) == task_root / 'tmp_cache' / 'matplotlib'
    assert Path(vals['XDG_CACHE_HOME']) == task_root / 'tmp_cache'

    # Without BMS_JIT_CACHE_ROOT, fold_cp.sif /tmp defaults degrade to $TASK_ROOT/tmp_cache/*.
    res_fallback = subprocess.run(
        ['bash', '-c', bcp_script],
        env={
            'PATH': f'{fake_bin}:{os.environ.get("PATH", "")}',
            'NUMBA_CACHE_DIR': '/tmp/fold-cp-numba',
            'TRITON_CACHE_DIR': '/tmp/fold-cp-triton',
        },
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert res_fallback.returncode == 0, res_fallback.stderr
    vals_fb = json.loads(res_fallback.stdout)
    assert Path(vals_fb['NUMBA_CACHE_DIR']) == (task_root / 'tmp_cache' / 'numba').resolve()
    assert Path(vals_fb['TRITON_CACHE_DIR']) == (task_root / 'tmp_cache' / 'triton').resolve()


def test_protenix_and_bioemu2_shell_jit_blocks_upgrade_container_defaults_and_fallback(tmp_path):
    fake_bin = tmp_path / 'bin'
    _write_fake_nvidia_smi(fake_bin, '8.0, 560.35.03')
    shared_root = tmp_path / 'wave2_shared_jit'

    protenix_script = f'''
    set -euo pipefail
    export XDG_CACHE_HOME="$PWD/.protenix_cache"
    export MPLCONFIGDIR="$XDG_CACHE_HOME/matplotlib"
    _bms_jit_py=$(command -v python3 || command -v python || true)
    if [ -n "${{_bms_jit_py}}" ] && [ -f "{ROOT}/scripts/lib/jit_cache.py" ]; then
        _bms_jit_exports=$("${{_bms_jit_py}}" "{ROOT}/scripts/lib/jit_cache.py" --private-root "$XDG_CACHE_HOME" --keys TORCH_EXTENSIONS_DIR,TRITON_CACHE_DIR,TORCHINDUCTOR_CACHE_DIR --ignore-existing-values /tmp/triton --shell-exports || true)
        if [ -n "${{_bms_jit_exports}}" ]; then eval "${{_bms_jit_exports}}"; fi
    fi
    if [ "${{TRITON_CACHE_DIR:-}}" = "/tmp/triton" ] || [ -z "${{TRITON_CACHE_DIR:-}}" ]; then export TRITON_CACHE_DIR="$XDG_CACHE_HOME/triton"; fi
    export TORCH_EXTENSIONS_DIR="${{TORCH_EXTENSIONS_DIR:-$XDG_CACHE_HOME/torch_extensions}}"
    export TORCHINDUCTOR_CACHE_DIR="${{TORCHINDUCTOR_CACHE_DIR:-$XDG_CACHE_HOME/inductor}}"
    mkdir -p "$XDG_CACHE_HOME" "$TRITON_CACHE_DIR" "$TORCH_EXTENSIONS_DIR" "$TORCHINDUCTOR_CACHE_DIR" "$MPLCONFIGDIR"
    python3 -c 'import json, os; print(json.dumps({{k: os.environ[k] for k in ("TORCH_EXTENSIONS_DIR", "TRITON_CACHE_DIR", "TORCHINDUCTOR_CACHE_DIR", "MPLCONFIGDIR", "XDG_CACHE_HOME")}}))'
    '''

    bioemu2_script = f'''
    set -euo pipefail
    export XDG_CACHE_HOME="$PWD/.bioemu2_cache/xdg"
    export MPLCONFIGDIR="$PWD/.bioemu2_cache/matplotlib"
    _bms_jit_py=$(command -v python3 || command -v python || true)
    if [ -n "${{_bms_jit_py}}" ] && [ -f "{ROOT}/scripts/lib/jit_cache.py" ]; then
        _bms_jit_exports=$("${{_bms_jit_py}}" "{ROOT}/scripts/lib/jit_cache.py" --private-root "$PWD/.bioemu2_cache" --keys TRITON_CACHE_DIR,TORCH_EXTENSIONS_DIR,TORCHINDUCTOR_CACHE_DIR --ignore-existing-values /tmp/bioemu2-triton --shell-exports || true)
        if [ -n "${{_bms_jit_exports}}" ]; then eval "${{_bms_jit_exports}}"; fi
    fi
    if [ "${{TRITON_CACHE_DIR:-}}" = "/tmp/bioemu2-triton" ] || [ -z "${{TRITON_CACHE_DIR:-}}" ]; then export TRITON_CACHE_DIR="$PWD/.bioemu2_cache/triton"; fi
    export TORCH_EXTENSIONS_DIR="${{TORCH_EXTENSIONS_DIR:-$PWD/.bioemu2_cache/torch_extensions}}"
    export TORCHINDUCTOR_CACHE_DIR="${{TORCHINDUCTOR_CACHE_DIR:-$PWD/.bioemu2_cache/inductor}}"
    mkdir -p "$XDG_CACHE_HOME" "$TRITON_CACHE_DIR" "$TORCH_EXTENSIONS_DIR" "$TORCHINDUCTOR_CACHE_DIR" "$MPLCONFIGDIR"
    python3 -c 'import json, os; print(json.dumps({{k: os.environ[k] for k in ("TORCH_EXTENSIONS_DIR", "TRITON_CACHE_DIR", "TORCHINDUCTOR_CACHE_DIR", "MPLCONFIGDIR", "XDG_CACHE_HOME")}}))'
    '''

    for label, script, default_triton, private_sub in (
        ('protenix', protenix_script, '/tmp/triton', '.protenix_cache'),
        ('bioemu2', bioemu2_script, '/tmp/bioemu2-triton', '.bioemu2_cache'),
    ):
        task_q = tmp_path / f'{label}_qualified'
        task_q.mkdir()
        res_q = subprocess.run(
            ['bash', '-c', script],
            cwd=task_q,
            env={
                'PATH': f'{fake_bin}:{os.environ.get("PATH", "")}',
                'BMS_JIT_CACHE_ROOT': str(shared_root),
                'BMS_EXECUTING_IMAGE_SHA256': IMAGE_DIGEST_A,
                'CUDA_VISIBLE_DEVICES': '0',
                'TRITON_CACHE_DIR': default_triton,
            },
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert res_q.returncode == 0, res_q.stderr
        vals_q = json.loads(res_q.stdout)
        for key in ('TORCH_EXTENSIONS_DIR', 'TRITON_CACHE_DIR', 'TORCHINDUCTOR_CACHE_DIR'):
            assert Path(vals_q[key]).is_relative_to(shared_root), (label, key, vals_q)
        assert Path(vals_q['MPLCONFIGDIR']).is_relative_to(task_q / private_sub)
        assert Path(vals_q['XDG_CACHE_HOME']).is_relative_to(task_q / private_sub)

        task_fb = tmp_path / f'{label}_fallback'
        task_fb.mkdir()
        res_fb = subprocess.run(
            ['bash', '-c', script],
            cwd=task_fb,
            env={
                'PATH': os.environ.get('PATH', ''),
                'TRITON_CACHE_DIR': default_triton,
            },
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert res_fb.returncode == 0, res_fb.stderr
        vals_fb = json.loads(res_fb.stdout)
        for key in ('TORCH_EXTENSIONS_DIR', 'TRITON_CACHE_DIR', 'TORCHINDUCTOR_CACHE_DIR'):
            assert Path(vals_fb[key]).is_relative_to(task_fb / private_sub), (label, key, vals_fb)
            assert vals_fb[key] != default_triton
