#!/usr/bin/env python3
"""Use the installed Boltz CLI with BMS pinned chemistry grouping repair."""
import os
from pathlib import Path
import tempfile

from lib.boltz_fidelity import install_native_chemistry_fix


def _dir_is_writable(candidate: Path) -> bool:
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=candidate):
            return True
    except OSError:
        return False


def _ensure_writable_cache_env() -> dict[str, str]:
    """Ensure cuequivariance/Triton/XDG cache vars use absolute writable dirs.

    Inside read-only-home containers, platformdirs falls back to ~/.cache when
    XDG_CACHE_HOME or CUEQ_TRITON_CACHE_DIR are unset or relative, causing
    cuequivariance_ops.triton.cache_manager to fail with EROFS.
    """
    cwd_tmp = Path.cwd().resolve() / 'tmp'
    if _dir_is_writable(cwd_tmp):
        base_dir = cwd_tmp
    else:
        base_dir = Path(tempfile.gettempdir()) / f'bms-boltz-cache-{os.getuid()}'
        base_dir.mkdir(parents=True, exist_ok=True)

    defaults = {
        'HOME': base_dir,
        'XDG_CACHE_HOME': base_dir / 'cache',
        'XDG_CONFIG_HOME': base_dir / 'config',
        'TRITON_CACHE_DIR': base_dir / 'triton',
        'CUEQ_TRITON_CACHE_DIR': base_dir / 'cueq_triton',
        'NUMBA_CACHE_DIR': base_dir / 'numba',
    }
    updated: dict[str, str] = {}
    for env_key, fallback in defaults.items():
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
    return updated


# Top-level installation is intentional: multiprocessing spawn imports this
# entrypoint before loading native parser workers.
_ensure_writable_cache_env()
install_native_chemistry_fix()

if __name__ == '__main__':
    from boltz.main import cli
    cli()
