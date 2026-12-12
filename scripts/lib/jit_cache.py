#!/usr/bin/env python3
"""Shared stdlib placement adapter for persistent worker-wide JIT compile caches.

Modeled on ``scripts/bms_rfd4/cache.py``. Designed to run before importing
PyTorch/Triton/Numba/JAX/cuEquivariance and also usable from Nextflow shell
blocks via ``--shell-exports``.

Standing invariant: missing GPU probes, missing image digests, or unwritable
shared cache mounts NEVER gate or fail execution; they degrade cleanly to
task-private directories and emit a single structured diagnostic line.
"""
from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping, MutableMapping
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
from typing import Any, TextIO


SHARED_KEYS: dict[str, str] = {
    'TORCH_EXTENSIONS_DIR': 'torch_extensions',
    'TRITON_CACHE_DIR': 'triton',
    'TORCHINDUCTOR_CACHE_DIR': 'inductor',
    'NUMBA_CACHE_DIR': 'numba',
    'JAX_COMPILATION_CACHE_DIR': 'jax',
}

# Kept strictly process/task-private to avoid concurrent lock or write races on
# un-locked tuning/config databases across parallel GPU tasks.
PRIVATE_KEYS: dict[str, str] = {
    'CUEQ_TRITON_CACHE_DIR': 'cueq_triton',
    'MPLCONFIGDIR': 'matplotlib',
}

EXTRA_PRIVATE_LEAVES: dict[str, str] = {
    'XDG_CACHE_HOME': 'xdg',
    'XDG_CONFIG_HOME': 'config',
}

DEFAULT_KEYS: tuple[str, ...] = (*SHARED_KEYS, *PRIVATE_KEYS)

CACHE_DIR_KEYS: frozenset[str] = frozenset({
    *SHARED_KEYS,
    *PRIVATE_KEYS,
    *EXTRA_PRIVATE_LEAVES,
    'BMS_JIT_CACHE_ROOT',
    'CUDA_CACHE_PATH',
    'TORCH_COMPILE_CACHE_BLOB',
    'TRITON_HOME',
    'TRITON_DUMP_DIR',
    'TRITON_OVERRIDE_DIR',
    'OPENDDE_KERNEL_CACHE_DIR',
    'OPEN_DDE_KERNEL_CACHE_DIR',
})

COMPILE_EXACT_KEYS: frozenset[str] = frozenset({
    'TORCH_CUDA_ARCH_LIST',
    'NVIDIA_TF32_OVERRIDE',
    'CUBLAS_WORKSPACE_CONFIG',
})

COMPILE_PREFIXES: tuple[str, ...] = (
    'TRITON_',
    'TORCHINDUCTOR_',
)

_SHA256_RE = re.compile(r'(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])')
_GPU_ROW_RE = re.compile(r'\d+\.\d+,\s*[\d.]+')
_ENV_NAME_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')


def _parse_sha256(raw: str | None) -> str | None:
    if not raw:
        return None
    match = _SHA256_RE.search(str(raw))
    return match.group(0).lower() if match else None


def extract_image_sha256(
    environment: Mapping[str, str],
    *,
    image_hint: str | None = None,
) -> str | None:
    """Extract an immutable 64-hex container image digest from env or hint."""
    for candidate in (
        environment.get('BMS_EXECUTING_IMAGE_SHA256'),
        image_hint,
        environment.get('APPTAINER_CONTAINER'),
        environment.get('SINGULARITY_CONTAINER'),
        environment.get('BMS_SELECTED_IMAGE_SHA256'),
    ):
        digest = _parse_sha256(candidate)
        if digest:
            return digest

    selected_digests: set[str] = set()
    for key in sorted(environment):
        if key.startswith('BMS_SELECTED_IMAGE_'):
            digest = _parse_sha256(environment.get(key))
            if digest:
                selected_digests.add(digest)
    if len(selected_digests) == 1:
        return next(iter(selected_digests))
    return None


def detect_gpu_architecture_driver(environment: Mapping[str, str]) -> list[str] | None:
    """Query visible GPU (compute_cap, driver_version) via nvidia-smi."""
    visible: str | None = None
    if 'CUDA_VISIBLE_DEVICES' in environment:
        raw_visible = (environment.get('CUDA_VISIBLE_DEVICES') or '').strip()
        tokens = [tok.strip() for tok in raw_visible.split(',') if tok.strip()]
        if not tokens or tokens[0].lower() in {'-1', 'nodevfiles', 'none'}:
            return None
        visible = ','.join(tokens)

    try:
        command = [
            'nvidia-smi',
            '--query-gpu=compute_cap,driver_version',
            '--format=csv,noheader',
        ]
        if visible:
            command.append('--id=' + visible)
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        rows = sorted({row.strip() for row in result.stdout.splitlines() if row.strip()})
        if rows and all(_GPU_ROW_RE.fullmatch(row) for row in rows):
            return rows
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def runtime_namespace(
    environment: Mapping[str, str],
    *,
    extra_identity: Any = None,
    image_hint: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Compute a deterministic SHA-256 compile cache namespace and its identity."""
    compile_env = {
        key: str(value)
        for key, value in environment.items()
        if (key in COMPILE_EXACT_KEYS or key.startswith(COMPILE_PREFIXES))
        and key not in CACHE_DIR_KEYS
        and not key.endswith('_CACHE_DIR')
    }
    identity: dict[str, Any] = {
        'image_sha256': extract_image_sha256(environment, image_hint=image_hint),
        'gpu_architecture_driver': detect_gpu_architecture_driver(environment),
        'python': list(sys.version_info[:3]),
        'uid': os.getuid(),
        'compile_environment': compile_env,
    }
    if extra_identity is not None:
        identity['extra_identity'] = extra_identity
    payload = json.dumps(identity, sort_keys=True, separators=(',', ':'), default=str).encode('utf-8')
    namespace = hashlib.sha256(payload).hexdigest()
    return namespace, identity


def writable_directory(path: Path | str) -> str:
    """Create ``path`` if needed and verify real writability via TemporaryFile."""
    target = Path(path)
    target.mkdir(parents=True, exist_ok=True)
    # Real tiny write probe; never trust os.access alone on container/PRoot mounts.
    with tempfile.TemporaryFile(dir=target):
        pass
    return str(target)


def _leaf_for_key(key: str) -> str:
    return (
        SHARED_KEYS.get(key)
        or PRIVATE_KEYS.get(key)
        or EXTRA_PRIVATE_LEAVES.get(key)
        or key.lower()
    )


def _normalize_keys(keys: Iterable[str] | None) -> list[str]:
    source = DEFAULT_KEYS if keys is None else keys
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in source:
        token = str(raw).strip()
        if not token or token in seen:
            continue
        seen.add(token)
        ordered.append(token)
    return ordered


def resolve_jit_cache_env(
    environment: Mapping[str, str],
    *,
    private_root: Path | str,
    keys: Iterable[str] | None = None,
    image_hint: str | None = None,
    extra_identity: Any = None,
    require_writable_existing: bool = False,
    ignore_existing_values: Iterable[str] | None = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    """Resolve JIT cache env vars without mutating ``environment``.

    Returns ``(updates, report)`` where ``updates`` contains only keys that
    should be set/changed and ``report['effective']`` contains every resolved
    key (including preserved explicit caller overrides).
    """
    selected_keys = _normalize_keys(keys)
    namespace, identity = runtime_namespace(
        environment,
        extra_identity=extra_identity,
        image_hint=image_hint,
    )
    raw_root = (environment.get('BMS_JIT_CACHE_ROOT') or '').strip()
    shared_base = (Path(raw_root) / str(os.getuid()) / namespace) if raw_root else None
    qualified = bool(
        raw_root
        and identity['image_sha256']
        and identity['gpu_architecture_driver']
    )

    try:
        private_base = Path(private_root).expanduser().resolve()
    except OSError:
        private_base = Path(private_root)

    ignore_set = {str(item).strip() for item in (ignore_existing_values or ()) if str(item).strip()}

    updates: dict[str, str] = {}
    report: dict[str, Any] = {
        'namespace': namespace,
        'identity': identity,
        'qualified': qualified,
        'shared_root': str(shared_base) if shared_base is not None else None,
        'private_root': str(private_base),
        'inherited': {},
        'effective': {},
        'persistent': {},
        'private_reasons': {},
    }

    for key in selected_keys:
        raw_existing = (environment.get(key) or '').strip()
        if raw_existing and raw_existing not in ignore_set:
            keep_existing = True
            if require_writable_existing:
                cand = Path(raw_existing)
                if not cand.is_absolute():
                    keep_existing = False
                else:
                    try:
                        writable_directory(cand)
                    except OSError:
                        keep_existing = False
            if keep_existing:
                report['inherited'][key] = raw_existing
                report['effective'][key] = raw_existing
                report['persistent'][key] = False
                continue

        leaf = _leaf_for_key(key)
        want_persistent = (key in SHARED_KEYS) and qualified and (shared_base is not None)
        value: str | None = None

        if want_persistent and shared_base is not None:
            try:
                value = writable_directory(shared_base / leaf)
            except OSError as exc:
                report['private_reasons'][key] = f'shared cache unwritable ({type(exc).__name__}: {exc})'
                want_persistent = False

        if value is None:
            try:
                value = writable_directory(private_base / leaf)
            except OSError as exc:
                fallback_root = Path(tempfile.gettempdir()) / f'bms-jit-private-{os.getuid()}-{os.getpid()}'
                try:
                    value = writable_directory(fallback_root / leaf)
                    report['private_reasons'].setdefault(
                        key,
                        f'private root unwritable ({type(exc).__name__}: {exc}); using temp fallback',
                    )
                except OSError as tmp_exc:
                    report['private_reasons'][key] = (
                        f'cache directories unwritable ({type(tmp_exc).__name__}: {tmp_exc}); '
                        'leaving unset for native fallback'
                    )
                    continue
            if not want_persistent:
                report['private_reasons'].setdefault(
                    key,
                    'process/task-private cache key kept out of shared persistent root'
                    if key not in SHARED_KEYS
                    else 'worker JIT cache root, immutable image digest, or visible GPU capability unavailable; using task-private cache',
                )

        updates[key] = value
        report['effective'][key] = value
        report['persistent'][key] = want_persistent

    report['updated'] = sorted(updates)
    return updates, report


def apply_jit_cache_env(
    env: MutableMapping[str, str] | None = None,
    *,
    private_root: Path | str,
    keys: Iterable[str] | None = None,
    image_hint: str | None = None,
    extra_identity: Any = None,
    require_writable_existing: bool = False,
    ignore_existing_values: Iterable[str] | None = None,
    emit_diagnostic: bool = True,
    diagnostic_stream: TextIO | None = None,
) -> dict[str, Any]:
    """Resolve and apply JIT cache env vars into ``env`` (default ``os.environ``)."""
    target: MutableMapping[str, str] = os.environ if env is None else env
    updates, report = resolve_jit_cache_env(
        target,
        private_root=private_root,
        keys=keys,
        image_hint=image_hint,
        extra_identity=extra_identity,
        require_writable_existing=require_writable_existing,
        ignore_existing_values=ignore_existing_values,
    )
    target.update(updates)
    if emit_diagnostic:
        stream = sys.stdout if diagnostic_stream is None else diagnostic_stream
        try:
            stream.write('BMS JIT cache: ' + json.dumps(report, sort_keys=True) + '\n')
            stream.flush()
        except OSError:
            pass
    return report


def format_shell_exports(effective: Mapping[str, str]) -> str:
    """Format safe shlex-quoted ``export KEY=VAL`` lines for bash ``eval``."""
    lines: list[str] = []
    for key, value in effective.items():
        if not _ENV_NAME_RE.match(key):
            continue
        lines.append(f'export {key}={shlex.quote(str(value))}')
    return '\n'.join(lines) + ('\n' if lines else '')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='Resolve shared persistent or task-private JIT cache directories.',
    )
    parser.add_argument(
        '--private-root',
        default=str(Path.cwd() / '.bms_cache'),
        help='Task-private fallback directory root.',
    )
    parser.add_argument(
        '--keys',
        default=None,
        help='Comma-separated list of cache environment variable names to resolve.',
    )
    parser.add_argument(
        '--image-hint',
        default=None,
        help='Optional container image path or digest hint.',
    )
    parser.add_argument(
        '--ignore-existing-values',
        default=None,
        help='Comma-separated container default values to treat as unset.',
    )
    parser.add_argument(
        '--require-writable-existing',
        action='store_true',
        help='Verify existing env values are absolute and writable before preserving.',
    )
    parser.add_argument(
        '--shell-exports',
        '--emit-exports',
        dest='shell_exports',
        action='store_true',
        help='Emit shlex-quoted shell export lines to stdout (diagnostic JSON to stderr).',
    )
    parser.add_argument(
        '--json',
        dest='emit_json',
        action='store_true',
        help='Emit the full resolution report JSON to stdout.',
    )
    args = parser.parse_args(argv)

    keys = [tok.strip() for tok in args.keys.split(',') if tok.strip()] if args.keys else None
    ignore_vals = (
        [tok.strip() for tok in args.ignore_existing_values.split(',') if tok.strip()]
        if args.ignore_existing_values
        else None
    )

    try:
        _, report = resolve_jit_cache_env(
            os.environ,
            private_root=args.private_root,
            keys=keys,
            image_hint=args.image_hint,
            require_writable_existing=args.require_writable_existing,
            ignore_existing_values=ignore_vals,
        )
    except Exception as exc:
        # Never block or gate a scientific run due to cache resolution issues.
        sys.stderr.write(f'BMS JIT cache warning: {type(exc).__name__}: {exc}\n')
        return 0

    if args.shell_exports:
        sys.stdout.write(format_shell_exports(report['effective']))
        sys.stdout.flush()
        sys.stderr.write('BMS JIT cache: ' + json.dumps(report, sort_keys=True) + '\n')
        sys.stderr.flush()
    elif args.emit_json:
        sys.stdout.write(json.dumps(report, sort_keys=True) + '\n')
        sys.stdout.flush()
    else:
        sys.stdout.write('BMS JIT cache: ' + json.dumps(report, sort_keys=True) + '\n')
        sys.stdout.flush()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
