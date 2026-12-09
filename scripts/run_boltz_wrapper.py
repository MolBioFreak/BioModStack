#!/usr/bin/env python3
"""Use the installed Boltz CLI with BMS pinned chemistry grouping repair."""
import importlib.util
import os
from pathlib import Path
import tempfile

from lib.boltz_fidelity import install_native_chemistry_fix


def _load_jit_cache_module():
    try:
        from lib import jit_cache as mod
        return mod
    except Exception:
        pass
    candidate = Path(__file__).resolve().parent / 'lib' / 'jit_cache.py'
    if not candidate.is_file():
        return None
    spec = importlib.util.spec_from_file_location('bms_jit_cache', candidate)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _dir_is_writable(candidate: Path) -> bool:
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=candidate):
            return True
    except OSError:
        return False


def _ensure_writable_cache_env() -> dict[str, str]:
    """Ensure cuequivariance/Triton/Numba/XDG cache vars use absolute writable dirs.

    Inside read-only-home containers, platformdirs falls back to ~/.cache when
    XDG_CACHE_HOME or CUEQ_TRITON_CACHE_DIR are unset or relative, causing
    cuequivariance_ops.triton.cache_manager to fail with EROFS. When a qualified
    worker-wide BMS_JIT_CACHE_ROOT is configured, prefer shared persistent paths
    for TRITON_CACHE_DIR and NUMBA_CACHE_DIR while keeping CUEQ_TRITON_CACHE_DIR
    strictly task-private.
    """
    cwd_tmp = Path.cwd().resolve() / 'tmp'
    if _dir_is_writable(cwd_tmp):
        base_dir = cwd_tmp
    else:
        base_dir = Path(tempfile.gettempdir()) / f'bms-boltz-cache-{os.getuid()}'
        base_dir.mkdir(parents=True, exist_ok=True)

    private_defaults = {
        'HOME': base_dir,
        'XDG_CACHE_HOME': base_dir / 'cache',
        'XDG_CONFIG_HOME': base_dir / 'config',
    }
    updated: dict[str, str] = {}
    for env_key, fallback in private_defaults.items():
        raw = (os.environ.get(env_key) or '').strip()
        writable = False
        if raw:
            cand = Path(raw)
            if cand.is_absolute():
                probe = (cand / '.cache') if env_key == 'HOME' else cand
                writable = _dir_is_writable(probe)
        if not writable:
            fallback.mkdir(parents=True, exist_ok=True)
            os.environ[env_key] = str(fallback)
            updated[env_key] = str(fallback)

    jit_keys = ('TRITON_CACHE_DIR', 'NUMBA_CACHE_DIR', 'CUEQ_TRITON_CACHE_DIR')
    jit_fallbacks = {
        'TRITON_CACHE_DIR': base_dir / 'triton',
        'NUMBA_CACHE_DIR': base_dir / 'numba',
        'CUEQ_TRITON_CACHE_DIR': base_dir / 'cueq_triton',
    }
    jit_mod = _load_jit_cache_module()
    if jit_mod is not None:
        try:
            report = jit_mod.apply_jit_cache_env(
                os.environ,
                private_root=base_dir,
                keys=jit_keys,
                require_writable_existing=True,
                emit_diagnostic=(__name__ == '__main__'),
            )
            for key in report.get('updated', ()):
                if key in os.environ:
                    updated[key] = os.environ[key]
        except Exception:
            pass

    for env_key, fallback in jit_fallbacks.items():
        raw = (os.environ.get(env_key) or '').strip()
        writable = False
        if raw:
            cand = Path(raw)
            if cand.is_absolute():
                writable = _dir_is_writable(cand)
        if not writable:
            fallback.mkdir(parents=True, exist_ok=True)
            os.environ[env_key] = str(fallback)
            updated[env_key] = str(fallback)
    return updated


# Top-level installation is intentional: multiprocessing spawn imports this
# entrypoint before loading native parser workers.
_ensure_writable_cache_env()
install_native_chemistry_fix()

if __name__ == '__main__':
    from boltz.main import cli
    cli()
