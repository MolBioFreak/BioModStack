"""Native CLI and module-command qualification with explicit scientific doubles."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def _require_nextflow_jar() -> str:
    jar = os.environ.get('BMS_TEST_NEXTFLOW_JAR', '').strip()
    if not jar or not Path(jar).is_file():
        pytest.skip('BMS_TEST_NEXTFLOW_JAR not configured to an offline Nextflow JAR')
    return jar


ROOT = Path(__file__).resolve().parents[3]
WRAPPER = ROOT / 'scripts/run_protenix_inference.py'


@pytest.fixture
def native(tmp_path):
    fake = tmp_path / 'fake'
    fake.mkdir()
    (fake / 'torch.py').write_text('''import os
print('TORCH_IMPORT')
mode = os.environ['TORCH_CASE']
if mode == 'import': raise RuntimeError('fixture import failure')
__version__ = 'fixture'
class version: cuda = 'fixture'
class cuda:
    @staticmethod
    def is_available():
        print('CUDA_CHECK')
        return mode != 'cpu'
    @staticmethod
    def get_device_capability(index):
        assert index == 0
        if mode == 'capability': raise RuntimeError('fixture capability failure')
        return (8, 9) if mode == 'ada' else (8, 0)
    @staticmethod
    def get_arch_list():
        return {'supported': ['sm_80', 'sm_75', 'sm_80'],
                'unsupported': ['sm_90', 'sm_75'], 'empty': [],
                'malformed': ['compute_80', 'sm_bad', 'garbage'],
                'mixed': ['sm_bad', 'sm_80suffix'], 'nonstring': [None],
                'ada': ['sm_86']
                }.get(mode, ['sm_80'])
''')
    for package in ['runner', 'configs']:
        (fake / package).mkdir()
        (fake / package / '__init__.py').write_text('')
    (fake / 'configs/configs_inference.py').write_text("print('CONFIG_IMPORT')\ninference_configs = {}\n")
    (fake / 'runner/batch_inference.py').write_text('''import json
import torch
print('RUNNER_IMPORT')
class Config(dict): sorted_by_ranking_score = False
class Runner:
    configs = Config()
    def init_dumper(self, **kw): print('DUMPER', json.dumps(kw, sort_keys=True))
def get_default_runner(**kw):
    print('CONSTRUCT', json.dumps(kw, sort_keys=True))
    return Runner()
def preprocess_input(filename, **kw):
    print('PREPROCESS', json.dumps(kw, sort_keys=True))
    return filename
''')
    (fake / 'runner/inference.py').write_text("def infer_predict(*args): print('PREDICT')\n")
    for package in ['protenix', 'protenix/data', 'protenix/data/inference']:
        (fake / package).mkdir()
        (fake / package / '__init__.py').write_text('')
    (fake / 'protenix/data/inference/json_to_feature.py').write_text(
        'class SampleDictToFeatures:\n'
        '    def build_full_atom_array(self): raise AssertionError("not exercised by startup fixture")\n')
    inputs = tmp_path / 'inputs'
    inputs.mkdir()
    for name in ['a.json', 'b.json']:
        (inputs / name).write_text('[]')
    env = dict(os.environ, PYTHONPATH=str(fake), TORCH_CASE='supported',
               PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ['PATH'])
    return tmp_path, inputs, env


@pytest.mark.parametrize('case', [
    'supported', 'unsupported', 'empty', 'malformed', 'mixed', 'cpu',
    'capability', 'nonstring', 'ada',
])
def test_native_cli_does_not_invent_an_architecture_admission_gate(native, case):
    root, inputs, env = native
    result = subprocess.run([sys.executable, str(WRAPPER), '--input', str(inputs),
        '--out_dir', str(root / 'out')], env=dict(env, TORCH_CASE=case),
        cwd=root, capture_output=True, text=True, timeout=20)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert output.count('TORCH_IMPORT') == 1
    assert 'CUDA_CHECK' not in output
    assert 'GPU architecture' not in output
    assert output.index('CONFIG_IMPORT') < output.index('RUNNER_IMPORT') < output.index('CONSTRUCT') < output.index('DUMPER') < output.index('PREPROCESS') < output.index('PREDICT')
    assert output.count('PREDICT') == 2
    options = json.loads(next(line.removeprefix('CONSTRUCT ') for line in output.splitlines() if line.startswith('CONSTRUCT ')))
    assert options['model_name'] == 'protenix-v2'
    assert options['n_cycle'] == 10 and options['n_step'] == 200
    assert options['dtype'] == 'bf16'
    assert options['trimul_kernel'] == options['triatt_kernel'] == 'cuequivariance'
    assert options['enable_cache'] and options['enable_fusion'] and options['enable_tf32']


def test_native_import_failure_remains_a_native_failure(native):
    root, inputs, env = native
    result = subprocess.run([sys.executable, str(WRAPPER), '--input', str(inputs),
        '--out_dir', str(root / 'out')], env=dict(env, TORCH_CASE='import'),
        cwd=root, capture_output=True, text=True, timeout=20)
    assert result.returncode == 1
    assert 'fixture import failure' in result.stderr
    assert 'CONSTRUCT' not in result.stdout


@pytest.mark.parametrize('args,code', [(['--help'], 0), ([], 2)])
def test_cli_parser_does_not_load_scientific_runtime(native, args, code):
    root, _, env = native
    result = subprocess.run([sys.executable, str(WRAPPER), *args], cwd=root,
        env=dict(env, TORCH_CASE='import'), capture_output=True, text=True, timeout=20)
    assert result.returncode == code
    assert 'TORCH_IMPORT' not in result.stdout


@pytest.mark.parametrize('process', ['ProtenixPredict', 'ProtenixFromComplex'])
@pytest.mark.parametrize('case,code', [('supported', 0), ('unsupported', 0), ('cpu', 0), ('ada', 0)])
def test_actual_module_prediction_command_consumes_wrapper(native, process, case, code):
    root, inputs, env = native
    source = (ROOT / 'modules/protenix.nf').read_text()
    assert 'import torch' not in source
    body = source.split('process ' + process + ' {', 1)[1]
    start = body.index('    python3 ${params.code_root}/scripts/run_protenix_inference.py')
    command = body[start:body.index('\n\n', start)]
    # Evaluate the actual Groovy GString, preserving its shell quoting and flags.
    bindings = dict(params={'code_root': str(ROOT)}, effective_model='protenix-v2',
        seeds='7,9', n_sample=2, n_step=31, n_cycle=4, use_msa=False,
        use_template=False, enable_cache=True, enable_fusion=True, anchor_target=False)
    groovy = root / 'command.groovy'
    groovy.write_text('\n'.join(f'def {k} = new groovy.json.JsonSlurper().parseText({json.dumps(json.dumps(v))})'
        for k, v in bindings.items()) + '\nprint """' + command + '"""\n')
    rendered = subprocess.run(['java', '-cp', _require_nextflow_jar(),
        'groovy.ui.GroovyMain', str(groovy)], cwd=root, capture_output=True, text=True, timeout=30)
    assert rendered.returncode == 0, rendered.stderr
    result = subprocess.run(['bash', '-euo', 'pipefail', '-c', rendered.stdout],
        cwd=root, env=dict(env, TORCH_CASE=case, PROTENIX_INPUT_JSON=str(inputs)),
        capture_output=True, text=True, timeout=20)
    assert result.returncode == code, result.stdout + result.stderr
    assert result.stdout.count('TORCH_IMPORT') == 1
    assert 'CUDA_CHECK' not in result.stdout
    if code == 0:
        options = json.loads(next(line.removeprefix('CONSTRUCT ') for line in result.stdout.splitlines() if line.startswith('CONSTRUCT ')))
        assert options['seeds'] == [7, 9] and options['n_sample'] == 2
        assert options['use_msa'] is False and options['use_template'] is False
        assert options['n_cycle'] == 4 and options['n_step'] == 31
    else:
        assert 'CONSTRUCT' not in result.stdout


def _load_protenix_wrapper_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location('bms_run_protenix_r4_test', WRAPPER)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_configure_layernorm_scopes_single_arch_and_checks_verified_sm120_metadata(tmp_path, monkeypatch):
    from types import SimpleNamespace

    mod = _load_protenix_wrapper_module()

    def _smi(line: str):
        return lambda cmd, **kw: SimpleNamespace(returncode=0, stdout=line + '\n', stderr='')

    # 1. Pre-sm120 sets single-arch TORCH_CUDA_ARCH_LIST when unset, preserves explicit override.
    monkeypatch.delenv('LAYERNORM_TYPE', raising=False)
    monkeypatch.delenv('TORCH_CUDA_ARCH_LIST', raising=False)
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '0')
    monkeypatch.setattr(mod.subprocess, 'run', _smi('0, GPU-aaaa, 8.0'))
    mod._configure_layernorm_for_gpu()
    assert os.environ['TORCH_CUDA_ARCH_LIST'] == '8.0'
    assert 'LAYERNORM_TYPE' not in os.environ

    monkeypatch.setenv('TORCH_CUDA_ARCH_LIST', '8.0;9.0')
    mod._configure_layernorm_for_gpu()
    assert os.environ['TORCH_CUDA_ARCH_LIST'] == '8.0;9.0'

    # 2. sm_120 without metadata -> LAYERNORM_TYPE=torch and TORCH_CUDA_ARCH_LIST=12.0.
    monkeypatch.delenv('LAYERNORM_TYPE', raising=False)
    monkeypatch.delenv('TORCH_CUDA_ARCH_LIST', raising=False)
    monkeypatch.setenv('BMS_PROTENIX_LAYERNORM_METADATA', str(tmp_path / 'missing.json'))
    monkeypatch.setattr(mod.subprocess, 'run', _smi('0, GPU-bbbb, 12.0'))
    mod._configure_layernorm_for_gpu()
    assert os.environ['TORCH_CUDA_ARCH_LIST'] == '12.0'
    assert os.environ['LAYERNORM_TYPE'] == 'torch'

    # 3. sm_120 with metadata lacking verified sm_120 cubin -> STILL LAYERNORM_TYPE=torch.
    meta_unverified = tmp_path / 'unverified.json'
    meta_unverified.write_text(json.dumps({
        'compiled_archs': ['8.0', '8.6', '8.9', '9.0', '10.0'],
        'verified_sm_cubins': ['sm_80', 'sm_86', 'sm_89', 'sm_90', 'sm_100'],
    }), encoding='utf-8')
    monkeypatch.delenv('LAYERNORM_TYPE', raising=False)
    monkeypatch.delenv('TORCH_CUDA_ARCH_LIST', raising=False)
    monkeypatch.setenv('BMS_PROTENIX_LAYERNORM_METADATA', str(meta_unverified))
    mod._configure_layernorm_for_gpu()
    assert os.environ['LAYERNORM_TYPE'] == 'torch'

    # 4. sm_120 with verified sm_120 cubin AND existing .so -> leaves LAYERNORM_TYPE unset.
    fake_so = tmp_path / 'fast_layer_norm_cuda_v2.so'
    fake_so.write_bytes(b'ELF')
    meta_verified = tmp_path / 'verified.json'
    meta_verified.write_text(json.dumps({
        'compiled_archs': ['8.0', '8.6', '8.9', '9.0', '10.0', '12.0'],
        'verified_sm_cubins': ['sm_80', 'sm_86', 'sm_89', 'sm_90', 'sm_100', 'sm_120'],
        'so_path': str(fake_so),
    }), encoding='utf-8')
    monkeypatch.delenv('LAYERNORM_TYPE', raising=False)
    monkeypatch.delenv('TORCH_CUDA_ARCH_LIST', raising=False)
    monkeypatch.setenv('BMS_PROTENIX_LAYERNORM_METADATA', str(meta_verified))
    mod._configure_layernorm_for_gpu()
    assert os.environ['TORCH_CUDA_ARCH_LIST'] == '12.0'
    assert 'LAYERNORM_TYPE' not in os.environ


def test_protenix_wrapper_wires_jit_cache_and_single_arch_before_torch_import(native, tmp_path):
    root, inputs, env = native
    # Replace fake torch.py with one that records cache env vars at import time.
    fake = root / 'fake'
    (fake / 'torch.py').write_text(
        'import json, os\n'
        'print("TORCH_IMPORT")\n'
        'print("TORCH_ENV", json.dumps({\n'
        '    k: os.environ.get(k) for k in (\n'
        '        "TORCH_CUDA_ARCH_LIST", "TORCH_EXTENSIONS_DIR",\n'
        '        "TRITON_CACHE_DIR", "TORCHINDUCTOR_CACHE_DIR", "MPLCONFIGDIR",\n'
        '    )\n'
        '}, sort_keys=True))\n',
        encoding='utf-8',
    )
    fake_bin = tmp_path / 'smi_bin'
    fake_bin.mkdir()
    smi = fake_bin / 'nvidia-smi'
    smi.write_text(
        '#!/bin/sh\n'
        'case "$*" in\n'
        '  *compute_cap,driver_version*) echo "8.0, 560.35.03" ;;\n'
        '  *index,uuid,compute_cap*) echo "0, GPU-a100-0000, 8.0" ;;\n'
        'esac\n',
        encoding='utf-8',
    )
    smi.chmod(0o755)

    shared_root = tmp_path / 'shared_jit'
    run_env = dict(
        env,
        PATH=f'{fake_bin}:{env["PATH"]}',
        BMS_JIT_CACHE_ROOT=str(shared_root),
        BMS_EXECUTING_IMAGE_SHA256='d' * 64,
        CUDA_VISIBLE_DEVICES='0',
        TRITON_CACHE_DIR='/tmp/triton',  # container default should upgrade when BMS_JIT_CACHE_ROOT set
    )
    for k in ('TORCH_CUDA_ARCH_LIST', 'TORCH_EXTENSIONS_DIR', 'TORCHINDUCTOR_CACHE_DIR', 'MPLCONFIGDIR', 'LAYERNORM_TYPE'):
        run_env.pop(k, None)

    result = subprocess.run(
        [sys.executable, str(WRAPPER), '--input', str(inputs), '--out_dir', str(root / 'out')],
        env=run_env,
        cwd=root,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'GPU architecture' not in (result.stdout + result.stderr)
    torch_env_line = next(line for line in result.stdout.splitlines() if line.startswith('TORCH_ENV '))
    seen = json.loads(torch_env_line.removeprefix('TORCH_ENV '))
    assert seen['TORCH_CUDA_ARCH_LIST'] == '8.0'
    for key in ('TORCH_EXTENSIONS_DIR', 'TRITON_CACHE_DIR', 'TORCHINDUCTOR_CACHE_DIR'):
        assert seen[key] and Path(seen[key]).is_relative_to(shared_root)
    assert seen['MPLCONFIGDIR'] and Path(seen['MPLCONFIGDIR']).is_relative_to(root / '.protenix_cache')


def test_protenix_def_embedded_python_and_patched_loader_compile_behavior(tmp_path, monkeypatch):
    import importlib.util
    import re
    import types

    def_text = (ROOT / 'apptainer' / 'protenix.def').read_text(encoding='utf-8')
    # 1. Every embedded Python heredoc block must parse/compile cleanly.
    py_blocks = re.findall(r"<<\s*'PY'\n(.*?)\nPY\b", def_text, flags=re.DOTALL)
    assert len(py_blocks) >= 3, 'Expected %post patch, prebuild, and %test Python blocks in protenix.def'
    for idx, block in enumerate(py_blocks):
        compile(block, f'apptainer/protenix.def#block{idx}', 'exec')

    # Verify %test checks prebuilt .so, arch metadata, and zero-nvcc read-only import.
    assert 'fast_layer_norm_cuda_v2*.so' in py_blocks[-1]
    assert '/opt/protenix/fast_layer_norm_archs.json' in py_blocks[-1]
    assert '_forbid_compile' in py_blocks[-1]

    # 2. Execute the %post patcher block against mock upstream torch_ext_compile.py + layer_norm.py.
    site_dir = tmp_path / 'site'
    layer_dir = site_dir / 'protenix' / 'model' / 'layer_norm'
    (layer_dir / 'kernel').mkdir(parents=True)
    (site_dir / 'protenix' / '__init__.py').write_text('', encoding='utf-8')
    (site_dir / 'protenix' / 'model' / '__init__.py').write_text('', encoding='utf-8')
    (layer_dir / '__init__.py').write_text('', encoding='utf-8')
    (layer_dir / 'torch_ext_compile.py').write_text('# upstream placeholder\n', encoding='utf-8')
    (layer_dir / 'layer_norm.py').write_text(
        'import importlib, os, sys\n'
        'current_dir = os.path.dirname(__file__)\n'
        'build_directory = current_dir if os.access(current_dir, os.W_OK | os.X_OK) else None\n'
        'sys.path.append(current_dir)\n'
        'try:\n'
        '    fast_layer_norm_cuda_v2 = importlib.import_module("fast_layer_norm_cuda_v2")\n'
        'except ImportError:\n'
        '    from protenix.model.layer_norm.torch_ext_compile import compile\n'
        '    fast_layer_norm_cuda_v2 = compile(\n'
        '        name="fast_layer_norm_cuda_v2",\n'
        '        sources=[],\n'
        '        extra_include_paths=[],\n'
        '        build_directory=build_directory,\n'
        '    )\n'
        'class FusedLayerNorm:\n'
        '    pass\n',
        encoding='utf-8',
    )

    import site as site_mod
    with monkeypatch.context() as mp:
        mp.setattr(site_mod, 'getsitepackages', lambda: [str(site_dir)])
        exec(compile(py_blocks[0], 'protenix.def#patch', 'exec'), {})

    patched_ext = layer_dir / 'torch_ext_compile.py'
    patched_ln = layer_dir / 'layer_norm.py'
    assert '# [BMS-PROTENIX-TORCH-EXT-COMPILE]' in patched_ext.read_text(encoding='utf-8')
    assert '# [BMS-PREBUILT-LAYERNORM-LOADER]' in patched_ln.read_text(encoding='utf-8')

    # 3. Verify patched torch_ext_compile honors explicit single-arch TORCH_CUDA_ARCH_LIST.
    load_calls: list[dict] = []
    fake_torch = types.ModuleType('torch')
    fake_utils = types.ModuleType('torch.utils')
    fake_cpp = types.ModuleType('torch.utils.cpp_extension')
    fake_cpp.CUDA_HOME = None
    fake_cpp.load = lambda **kw: (load_calls.append(kw), types.SimpleNamespace(loaded=True))[1]
    fake_cpp._get_build_directory = lambda name, verbose: str(tmp_path / 'ext_cache' / name)
    fake_utils.cpp_extension = fake_cpp
    fake_torch.utils = fake_utils

    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, 'torch', fake_torch)
        mp.setitem(sys.modules, 'torch.utils', fake_utils)
        mp.setitem(sys.modules, 'torch.utils.cpp_extension', fake_cpp)
        spec = importlib.util.spec_from_file_location('bms_patched_ext_test', patched_ext)
        ext_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ext_mod)
        mp.setattr(
            ext_mod.subprocess,
            'check_output',
            lambda *a, **kw: 'compute_80\ncompute_86\ncompute_89\ncompute_90\ncompute_100\ncompute_120\n',
        )

        # Single-arch runtime fallback builds ONLY sm_80!
        mp.setenv('TORCH_CUDA_ARCH_LIST', '8.0')
        ext_mod.compile('fast_layer_norm_cuda_v2', [], [], build_directory=None)
        assert os.environ['TORCH_CUDA_ARCH_LIST'] == '8.0'
        gencodes = [f for f in load_calls[-1]['extra_cuda_cflags'] if f.startswith('arch=')]
        assert gencodes == ['arch=compute_80,code=sm_80']

        # Multi-arch image prebuild builds all requested supported arches including sm_120.
        mp.setenv('TORCH_CUDA_ARCH_LIST', '8.0;8.6;8.9;9.0;10.0;12.0')
        ext_mod.compile('fast_layer_norm_cuda_v2', [], [], build_directory=str(layer_dir))
        assert os.environ['TORCH_CUDA_ARCH_LIST'] == '8.0;8.6;8.9;9.0;10.0;12.0'
        gencodes_all = [f for f in load_calls[-1]['extra_cuda_cflags'] if f.startswith('arch=')]
        assert gencodes_all == [
            'arch=compute_80,code=sm_80',
            'arch=compute_86,code=sm_86',
            'arch=compute_89,code=sm_89',
            'arch=compute_90,code=sm_90',
            'arch=compute_100,code=sm_100',
            'arch=compute_120,code=sm_120',
        ]

    # 4. Verify patched layer_norm.py loads prebuilt sibling module without os.access or compile.
    (layer_dir / 'fast_layer_norm_cuda_v2.py').write_text('PREBUILT = True\n', encoding='utf-8')
    with monkeypatch.context() as mp:
        mp.delitem(sys.modules, 'fast_layer_norm_cuda_v2', raising=False)
        mp.setattr(os, 'access', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('must not probe os.access when prebuilt')))
        spec = importlib.util.spec_from_file_location('bms_patched_ln_prebuilt', patched_ln)
        ln_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ln_mod)
        assert ln_mod.fast_layer_norm_cuda_v2.PREBUILT is True
        mp.delitem(sys.modules, 'fast_layer_norm_cuda_v2', raising=False)

    # 5. When prebuilt sibling is absent and TORCH_EXTENSIONS_DIR is set, even if os.access
    #    returns True (udocker --allow-root), build_directory MUST be None (uses TORCH_EXTENSIONS_DIR).
    (layer_dir / 'fast_layer_norm_cuda_v2.py').unlink()
    compile_dirs: list = []
    fake_protenix = types.ModuleType('protenix')
    fake_model = types.ModuleType('protenix.model')
    fake_ln_pkg = types.ModuleType('protenix.model.layer_norm')
    fake_compile_mod = types.ModuleType('protenix.model.layer_norm.torch_ext_compile')
    fake_compile_mod.compile = lambda **kw: (compile_dirs.append(kw['build_directory']), types.SimpleNamespace(compiled=True))[1]

    with monkeypatch.context() as mp:
        mp.delitem(sys.modules, 'fast_layer_norm_cuda_v2', raising=False)
        mp.setitem(sys.modules, 'torch', fake_torch)
        mp.setitem(sys.modules, 'torch.utils', fake_utils)
        mp.setitem(sys.modules, 'torch.utils.cpp_extension', fake_cpp)
        mp.setitem(sys.modules, 'protenix', fake_protenix)
        mp.setitem(sys.modules, 'protenix.model', fake_model)
        mp.setitem(sys.modules, 'protenix.model.layer_norm', fake_ln_pkg)
        mp.setitem(sys.modules, 'protenix.model.layer_norm.torch_ext_compile', fake_compile_mod)
        mp.setenv('TORCH_EXTENSIONS_DIR', str(tmp_path / 'persistent_ext'))
        mp.setattr(os, 'access', lambda *a, **kw: True)
        spec = importlib.util.spec_from_file_location('bms_patched_ln_fallback', patched_ln)
        ln_mod2 = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ln_mod2)
        assert compile_dirs == [None]
        assert ln_mod2.fast_layer_norm_cuda_v2.compiled is True
