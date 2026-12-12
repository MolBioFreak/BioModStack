'''Wave 4 Lane 4A: R2.24 / C2.24 end-to-end scientific & scale acceptance journeys.

Exercises BOTH integrated R2.24 / C2.24 journeys over real FastAPI routes on isolated
scratch SQLite + scratch artifact stores wired LIVE to an ephemeral Stats Toolkit ASGI
server started from worktree 2a2-st-scale-ui (AF_UNIX UDS, scratch tmp_path state dir,
zero touch to live :18002 / :18181 or live databases, zero GPU runs).
'''

from __future__ import annotations

import asyncio
import builtins
from contextlib import contextmanager
import copy
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Any
import uuid

from fastapi import FastAPI
import httpx
import numpy as np
import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
for _p in (API_ROOT, REPO_ROOT, API_ROOT / 'tests'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import paths as bms_paths
from database import (
    Base,
    ConformationalMappingRecord,
    ConformationalMappingRequest,
    Design,
    Job,
    JobArtifact,
    MdAttemptSegment,
    MdReplicaRun,
    MdRun,
    get_session,
)
from experiment_database import ExperimentBase, get_experiment_session
from md_test_helpers import _native_files, _native_intent
from routers import (
    analyses as analyses_router,
    analytics as analytics_router,
    conformational_mapping as cm_router,
    files as files_router,
    jobs as jobs_router,
    md_results as md_results_router,
)
from routers.files import get_governed_ngs_result_roots
from routers.job_results import _scientific_family_ids
from schemas import CandidateRef
from services import (
    binder_continuation,
    binder_evidence,
    binder_source_materialization as bsm,
    colabfold_cuda_policy as cf_policy,
    job_control,
    job_requests,
    job_result_roots,
    job_submission,
    native_generation_sources,
    rfd4_proteina_results as rfd4,
    stats_toolkit_client,
)
from services.conformational_mapping import submission as cm_submission
from services.job_readback import EXECUTION_READBACK_SCHEMA
from services.md import (
    native_launch,
    read_model as md_read_model,
    results as md_results,
    starting_structures,
)
from services.populations import (
    POPULATION_SENSITIVITY_SCHEMA,
    compare_population_sensitivity,
    project_population_observations,
)
from services.stats_toolkit_client import (
    STATE_OCCUPANCY_TOOL_ID,
    STATS_TOOLKIT_UNAVAILABLE_REASON,
    StatsToolkitClient,
    clear_workspace_cache,
)
from scripts.bms_md.contract import write_atom_order_manifest
from scripts.bms_md.native_config import replica_seed as derive_replica_seed
from scripts.write_structure_producer_manifest import (
    COLABFOLD_CUDA_BUILD_PROVENANCE_SCHEMA,
    IMPLEMENTATION_REVISION_UNKNOWN,
)

_ST_WORKTREE = Path('/home/dalab/.cache/bms-core-20261212/worktrees/2a2-st-scale-ui')
_ST_PYTHON = Path('/home/dalab/.cache/bms-core-20261212/st-venv/bin/python')


# ---------------------------------------------------------------------------
# Instrumentation helpers (zero-write SQL/disk counters & HTTP wire spy)
# ---------------------------------------------------------------------------


class _StrictSQLWriteCounter:
    def __init__(self, engine):
        self.engine = engine.sync_engine
        self.stmts: list[str] = []
        self.inserts = 0
        self.updates = 0
        self.deletes = 0
        self.commits = 0
        self.selects = 0

    @property
    def writes(self) -> int:
        return self.inserts + self.updates + self.deletes

    def _before_exec(self, conn, cursor, statement, parameters, context, executemany):
        s = ' '.join(statement.strip().split())
        self.stmts.append(s)
        u = s.upper()
        if u.startswith('INSERT '):
            self.inserts += 1
        elif u.startswith('UPDATE '):
            self.updates += 1
        elif u.startswith('DELETE '):
            self.deletes += 1
        elif u.startswith('SELECT '):
            self.selects += 1

    def _commit(self, conn):
        self.commits += 1

    def __enter__(self):
        event.listen(self.engine, 'before_cursor_execute', self._before_exec)
        event.listen(self.engine, 'commit', self._commit)
        return self

    def __exit__(self, *exc):
        event.remove(self.engine, 'before_cursor_execute', self._before_exec)
        event.remove(self.engine, 'commit', self._commit)


class _DiskWriteCounter:
    '''Intercepts filesystem writes to prove exact disk_writes == 0 on GET/export.'''

    def __init__(self) -> None:
        self.writes: list[str] = []
        self._orig_open = builtins.open
        self._orig_path_open = Path.open
        self._orig_write_text = Path.write_text
        self._orig_write_bytes = Path.write_bytes
        self._orig_replace = os.replace
        self._orig_mkdir = Path.mkdir

    @property
    def count(self) -> int:
        return len(self.writes)

    def __enter__(self):
        counter = self
        orig_open = self._orig_open
        orig_path_open = self._orig_path_open
        orig_write_text = self._orig_write_text
        orig_write_bytes = self._orig_write_bytes
        orig_replace = self._orig_replace
        orig_mkdir = self._orig_mkdir

        def _is_write_mode(mode: Any) -> bool:
            return isinstance(mode, str) and any(ch in mode for ch in ('w', 'a', 'x', '+'))

        def tracked_open(file, mode='r', *args, **kwargs):
            if _is_write_mode(mode):
                counter.writes.append(f'open({file!r}, {mode!r})')
            return orig_open(file, mode, *args, **kwargs)

        def tracked_path_open(self_path, mode='r', *args, **kwargs):
            if _is_write_mode(mode):
                counter.writes.append(f'Path.open({self_path!r}, {mode!r})')
            return orig_path_open(self_path, mode, *args, **kwargs)

        def tracked_write_text(self_path, *args, **kwargs):
            counter.writes.append(f'Path.write_text({self_path!r})')
            return orig_write_text(self_path, *args, **kwargs)

        def tracked_write_bytes(self_path, *args, **kwargs):
            counter.writes.append(f'Path.write_bytes({self_path!r})')
            return orig_write_bytes(self_path, *args, **kwargs)

        def tracked_replace(src, dst, *args, **kwargs):
            counter.writes.append(f'os.replace({src!r}, {dst!r})')
            return orig_replace(src, dst, *args, **kwargs)

        def tracked_mkdir(self_path, *args, **kwargs):
            counter.writes.append(f'Path.mkdir({self_path!r})')
            return orig_mkdir(self_path, *args, **kwargs)

        builtins.open = tracked_open
        Path.open = tracked_path_open  # type: ignore[method-assign]
        Path.write_text = tracked_write_text  # type: ignore[method-assign]
        Path.write_bytes = tracked_write_bytes  # type: ignore[method-assign]
        os.replace = tracked_replace
        Path.mkdir = tracked_mkdir  # type: ignore[method-assign]
        return self

    def __exit__(self, *exc):
        builtins.open = self._orig_open
        Path.open = self._orig_path_open  # type: ignore[method-assign]
        Path.write_text = self._orig_write_text  # type: ignore[method-assign]
        Path.write_bytes = self._orig_write_bytes  # type: ignore[method-assign]
        os.replace = self._orig_replace
        Path.mkdir = self._orig_mkdir  # type: ignore[method-assign]


class _WireRecordingTransport(httpx.BaseTransport):
    '''Pass-through UDS transport recording outgoing HTTP methods, paths, and body byte sizes.'''

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self.inner = inner
        self.records: list[dict[str, Any]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body = request.read()
        resp = self.inner.handle_request(request)
        resp_body = resp.read()
        self.records.append({
            'method': request.method,
            'path': request.url.path,
            'content_type': request.headers.get('content-type', ''),
            'bytes': len(body),
            'status': resp.status_code,
            'req_preview': body[:600].decode('utf-8', 'replace') if 'json' in request.headers.get('content-type', '') else '',
            'resp_preview': resp_body[:600].decode('utf-8', 'replace') if resp.status_code >= 400 else '',
        })
        return resp

    def close(self) -> None:
        self.inner.close()


class _EphemeralStatsToolkitHandle:
    def __init__(self, uds: Path, proc: subprocess.Popen[str]) -> None:
        self.uds = uds
        self.proc = proc
        self._stopped = False

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        if self.uds.exists():
            try:
                self.uds.unlink()
            except OSError:
                pass


@contextmanager
def _ephemeral_stats_toolkit_server(tmp_path: Path):
    '''Spawn a live ephemeral Stats Toolkit ASGI server from 2a2-st-scale-ui on AF_UNIX UDS.'''
    assert _ST_WORKTREE.is_dir(), f'Missing Stats Toolkit worktree: {_ST_WORKTREE}'
    assert _ST_PYTHON.is_file(), f'Missing Stats Toolkit venv python: {_ST_PYTHON}'
    uds = tmp_path / 'st_ephemeral.sock'
    state_dir = tmp_path / 'st_state'
    backup_dir = tmp_path / 'st_backups'
    env = os.environ.copy()
    env['PYTHONPATH'] = str(_ST_WORKTREE / 'src')
    env['BMS_STATS_STATE_ROOT'] = str(state_dir)
    env['BMS_STATS_BACKUP_ROOT'] = str(backup_dir)
    env['BMS_STATS_SOURCE_REVISION'] = '8b1beb9b2fcb466e234bdfce8174e8c8026ce94d'
    env['BMS_STATS_BUILT_SOURCE_REVISION'] = '8b1beb9b2fcb466e234bdfce8174e8c8026ce94d'
    env['BMS_STATS_IMAGE_DIGEST'] = 'sha256:' + ('b' * 64)
    code = chr(10).join([
        'import pathlib, uvicorn',
        'from bms_stats_toolkit.app import create_app',
        'from bms_stats_toolkit.config import Settings',
        f'settings = Settings.from_root(pathlib.Path({str(state_dir)!r}), backup_root=pathlib.Path({str(backup_dir)!r}))',
        'app = create_app(settings=settings)',
        f'uvicorn.run(app, uds={str(uds)!r}, log_level=chr(101)+chr(114)+chr(114)+chr(111)+chr(114))',
    ])
    proc = subprocess.Popen(
        [str(_ST_PYTHON), '-c', code],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    handle = _EphemeralStatsToolkitHandle(uds=uds, proc=proc)
    try:
        transport = httpx.HTTPTransport(uds=str(uds))
        deadline = time.monotonic() + 20.0
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                stderr_out = proc.stderr.read() if proc.stderr else ''
                raise RuntimeError(f'Ephemeral Stats Toolkit exited early: {stderr_out}')
            if uds.exists():
                try:
                    with httpx.Client(transport=transport, timeout=2.0) as probe:
                        resp = probe.get('http://stats-toolkit.local/health/ready')
                        if resp.status_code == 200:
                            ready = True
                            break
                except Exception:
                    pass
            time.sleep(0.1)
        if not ready:
            raise RuntimeError('Ephemeral Stats Toolkit did not become ready within 20s')
        yield handle
    finally:
        handle.stop()


def _build_integrated_app(
    session_factory: async_sessionmaker[AsyncSession],
    exp_session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> FastAPI:
    app = FastAPI()
    app.include_router(files_router.router, prefix='/api/files')
    app.include_router(jobs_router.router, prefix='/api/jobs')
    app.include_router(md_results_router.router, prefix='/api/jobs')
    app.include_router(cm_router.router)
    app.include_router(analytics_router.router, prefix='/api/analytics')
    app.include_router(analyses_router.router, prefix='/api')

    async def _override_session():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_governed_ngs_result_roots] = lambda: ()
    if exp_session_factory is not None:
        async def _override_exp_session():
            async with exp_session_factory() as session:
                yield session

        app.dependency_overrides[get_experiment_session] = _override_exp_session
    return app


# ---------------------------------------------------------------------------
# Scientific geometry & structure fixture builders
# ---------------------------------------------------------------------------

MULTIMODEL_CIF = '''data_rfd4_multimodel
_entry.id RFD4_MULTIMODEL
#
loop_
_entity.id
_entity.type
1 polymer
#
loop_
_entity_poly.entity_id
_entity_poly.type
_entity_poly.pdbx_seq_one_letter_code_can
1 polypeptide(L) A
#
loop_
_entity_poly_seq.entity_id
_entity_poly_seq.num
_entity_poly_seq.mon_id
1 1 ALA
#
loop_
_struct_asym.id
_struct_asym.entity_id
A 1
#
loop_
_atom_site.group_PDB
_atom_site.id
_atom_site.type_symbol
_atom_site.label_atom_id
_atom_site.label_alt_id
_atom_site.label_comp_id
_atom_site.label_asym_id
_atom_site.label_entity_id
_atom_site.label_seq_id
_atom_site.pdbx_PDB_ins_code
_atom_site.Cartn_x
_atom_site.Cartn_y
_atom_site.Cartn_z
_atom_site.occupancy
_atom_site.B_iso_or_equiv
_atom_site.auth_seq_id
_atom_site.auth_comp_id
_atom_site.auth_asym_id
_atom_site.auth_atom_id
_atom_site.pdbx_PDB_model_num
ATOM 1 N N . ALA A 1 1 ? 0.000 0.000 0.000 1.00 90.00 1 ALA A N 1
ATOM 2 C CA . ALA A 1 1 ? 1.458 0.000 0.000 1.00 90.00 1 ALA A CA 1
ATOM 3 C C . ALA A 1 1 ? 2.009 1.420 0.000 1.00 90.00 1 ALA A C 1
ATOM 4 O O . ALA A 1 1 ? 1.251 2.390 0.000 1.00 90.00 1 ALA A O 1
ATOM 5 N N . ALA A 1 1 ? 24.000 10.000 10.000 1.00 92.00 1 ALA A N 2
ATOM 6 C CA . ALA A 1 1 ? 25.500 10.000 10.000 1.00 92.00 1 ALA A CA 2
ATOM 7 C C . ALA A 1 1 ? 26.009 11.420 10.000 1.00 92.00 1 ALA A C 2
ATOM 8 O O . ALA A 1 1 ? 25.251 12.390 10.000 1.00 92.00 1 ALA A O 2
#
'''

SINGLE_MODEL_CIF = '''data_rfd4_single
#
loop_
_atom_site.group_PDB
_atom_site.id
_atom_site.type_symbol
_atom_site.label_atom_id
_atom_site.label_alt_id
_atom_site.label_comp_id
_atom_site.label_asym_id
_atom_site.label_entity_id
_atom_site.label_seq_id
_atom_site.pdbx_PDB_ins_code
_atom_site.Cartn_x
_atom_site.Cartn_y
_atom_site.Cartn_z
_atom_site.occupancy
_atom_site.B_iso_or_equiv
_atom_site.auth_seq_id
_atom_site.auth_comp_id
_atom_site.auth_asym_id
_atom_site.auth_atom_id
_atom_site.pdbx_PDB_model_num
ATOM 1 N N . VAL A 1 1 ? 0.000 0.000 0.000 1.00 84.00 1 VAL A N 1
ATOM 2 C CA . VAL A 1 1 ? 1.458 0.000 0.000 1.00 84.00 1 VAL A CA 1
ATOM 3 C C . VAL A 1 1 ? 2.009 1.420 0.000 1.00 84.00 1 VAL A C 1
ATOM 4 O O . VAL A 1 1 ? 1.251 2.390 0.000 1.00 84.00 1 VAL A O 1
#
'''

START_MD_PDB = '''ATOM      1  N   GLY A   1       0.000   0.000   0.000  1.00 92.00           N
ATOM      2  CA  GLY A   1       1.458   0.000   0.000  1.00 92.00           C
ATOM      3  C   GLY A   1       2.009   1.420   0.000  1.00 92.00           C
ATOM      4  O   GLY A   1       1.251   2.390   0.000  1.00 92.00           O
END
'''

SHIFTED_POST_PREP_PDB = '''ATOM      1  N   GLY A   1       0.000   0.000   0.000  1.00 92.00           N
ATOM      2  CA  GLY A   1       1.458   0.000   0.000  1.00 92.00           C
ATOM      3  C   GLY A   1       2.009   1.420   0.000  1.00 92.00           C
ATOM      4  O   GLY A   1       4.251   5.390   3.500  1.00 92.00           O
END
'''


def _rot_matrix(axis: list[float], deg: float) -> np.ndarray:
    a = np.asarray(axis, dtype=np.float64)
    a = a / np.linalg.norm(a)
    rad = math.radians(deg)
    c, s = math.cos(rad), math.sin(rad)
    x, y, z = a
    return np.array([
        [c + x * x * (1 - c), x * y * (1 - c) - z * s, x * z * (1 - c) + y * s],
        [y * x * (1 - c) + z * s, c + y * y * (1 - c), y * z * (1 - c) - x * s],
        [z * x * (1 - c) - y * s, z * y * (1 - c) + x * s, c + z * z * (1 - c)],
    ], dtype=np.float64)


def _write_ca_pdb(path: Path, atoms: list[tuple[str, int, str, np.ndarray]]) -> None:
    lines = []
    for serial, (chain, res_num, atom_name, xyz) in enumerate(atoms, start=1):
        lines.append(
            f'ATOM  {serial:5d}  {atom_name:<3s} ALA {chain}{res_num:4d}    '
            f'{xyz[0]:8.3f}{xyz[1]:8.3f}{xyz[2]:8.3f}  1.00 90.00           C'
        )
    lines.append('END')
    path.write_text(chr(10).join(lines) + chr(10), encoding='utf-8')


def _wilson_ci_oracle(k: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    p = k / n
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * n)) / n)) / denom
    return max(0.0, center - half), min(1.0, center + half)


def _record(path: Path, root: Path, **extra: Any) -> dict[str, Any]:
    return {
        'path': path.relative_to(root).as_posix(),
        'bytes': path.stat().st_size,
        'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
        **extra,
    }


def _patch_set_sha(patches: list[dict[str, str]]) -> str:
    rows = sorted((p['file'], p['sha256'].lower()) for p in patches)
    payload = chr(10).join(f'{digest}  {fname}' for fname, digest in rows) + chr(10)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def _make_build_receipt(
    *,
    upstream: str,
    cpp: str,
    patches: list[dict[str, str]],
    upstream_modified: bool = True,
    include_impl_rev: bool = True,
) -> tuple[dict[str, Any], str]:
    doc: dict[str, Any] = {
        'schema': COLABFOLD_CUDA_BUILD_PROVENANCE_SCHEMA,
        'upstream_repo': 'https://github.com/sokrypton/colabfold-cuda',
        'upstream_commit': upstream,
        'cpp_submodule_commit': cpp,
        'upstream_modified': upstream_modified,
        'ports': ['cf-af3', 'cf-ef2', 'cf-bioemu2', 'cf-rfd4p'],
    }
    if upstream_modified:
        patch_sha = _patch_set_sha(patches)
        doc['bms_patches'] = [dict(p) for p in patches]
        doc['bms_patch_set_sha256'] = patch_sha
        expected = f'cf-{upstream[:8]}+cpp-{cpp[:8]}+patch-{patch_sha[:12]}'
    else:
        expected = f'cf-{upstream[:8]}+cpp-{cpp[:8]}+unpatched'
    if include_impl_rev:
        doc['implementation_revision'] = expected
    return doc, expected


async def _seed_rfd4_parent(
    session: AsyncSession,
    out_dir: Path,
    *,
    job_id: str,
) -> tuple[Job, dict[str, JobArtifact], dict[str, Path]]:
    native = out_dir / 'collected' / 'rfd4_proteina'
    native.mkdir(parents=True, exist_ok=True)

    s7_cif = native / 'seed7_sample0.cif'
    s7_cif.write_text(MULTIMODEL_CIF, encoding='utf-8')

    s11_cif = native / 'seed11_sample0.cif'
    s11_cif.write_text(SINGLE_MODEL_CIF, encoding='utf-8')

    state_file = native / 'state_ckpt.pt'
    state_file.write_bytes(b'retained-rfd4-sampling-state-bytes-j1')

    artifacts = [
        {'path': 'seed7_sample0.cif', 'role': 'sample_structure', 'sha256': hashlib.sha256(s7_cif.read_bytes()).hexdigest()},
        {'path': 'seed11_sample0.cif', 'role': 'sample_structure', 'sha256': hashlib.sha256(s11_cif.read_bytes()).hexdigest()},
        {'path': 'state_ckpt.pt', 'role': 'sampling_state', 'sha256': hashlib.sha256(state_file.read_bytes()).hexdigest()},
    ]
    manifest = {
        'contract': 'rfd4_proteina_v1',
        'model_id': 'rfd4_proteina',
        'execution_status': 'completed',
        'population_completeness': 'complete',
        'observation_errors': [],
        'missingness': None,
        'receipt': {'seed': 7, 'mode': 'generate'},
        'request': {'mode': 'generate'},
        'artifacts': artifacts,
        'events': [
            {
                'record_kind': 'observation',
                'population': 'observation',
                'example_id': 'ex_obs',
                'event': 'oracle_step',
                'metrics': {'reward': 0.81},
            }
        ],
        'records': [
            {
                'record_kind': 'sample',
                'population': 'generated',
                'example_id': 'ex_shared',
                'sample_index': 0,
                'seed': 7,
                'model_number': 2,
                'target_state': 'complex',
                'document': 'seed7_sample0.cif',
                'binder_chains': ['B'],
                'target_chains': ['A'],
                'metrics': {'plddt': 0.92},
            },
            {
                'record_kind': 'sample',
                'population': 'retained',
                'example_id': 'ex_shared',
                'sample_index': 0,
                'seed': 11,
                'model_number': 1,
                'target_state': 'apo',
                'document': 'seed11_sample0.cif',
                'metrics': {'plddt': 0.84},
            },
            {
                'record_kind': 'sequence',
                'population': 'generated',
                'example_id': 'ex_seq_only',
                'sample_index': 0,
                'seed': 7,
                'sequence': 'MKTAYIAKQRQISFVK',
                'sequences': {'B': 'MKTAYIAKQRQISFVK'},
                'metrics': {'score': 1.31},
            },
        ],
    }
    (native / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')

    job = Job(
        id=job_id,
        name=f'RFD4 Parent {job_id}',
        model_id='rfd4_proteina',
        mode='generate',
        status='completed',
        queue_status='completed',
        retry_count=0,
        remote_attempt_id='attempt-1',
        lineage_root_job_id=job_id,
        stage_family='design',
        stage_mode='de_novo',
        params={
            'rfd4_request': {
                'input': {'kind': 'unconditional', 'name': 'binder', 'chains': [{'chain_id': 'A', 'min_length': 50, 'max_length': 50}]}
            }
        },
        output_dir=str(out_dir),
        provenance={},
    )
    session.add(job)
    await session.flush()
    await rfd4.publish_native_generation(session, job, out_dir)
    await session.commit()

    arts = list((await session.scalars(select(JobArtifact).where(JobArtifact.owner_job_id == job_id))).all())
    by_name = {Path(a.logical_path).name: a for a in arts}
    by_name['seed7_sample0.cif'].provenance = {
        **(by_name['seed7_sample0.cif'].provenance or {}),
        'target_state': 'complex',
        'producer_document': {'model_numbers': [1, 2]},
    }
    by_name['seed11_sample0.cif'].provenance = {
        **(by_name['seed11_sample0.cif'].provenance or {}),
        'target_state': 'apo',
        'producer_document': {'model': 1, 'model_numbers': [1]},
    }
    await session.commit()
    return job, by_name, {'s7_cif': s7_cif, 's11_cif': s11_cif, 'state_file': state_file}


def _build_md_disk_artifacts(
    md_out: Path,
    *,
    job_id: str,
    parent_job_id: str,
    parent_artifact_id: str,
    original_sha256: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    md_out.mkdir(parents=True, exist_ok=True)
    start_file = md_out / 'consumed_start.pdb'
    start_file.write_text(START_MD_PDB, encoding='utf-8')
    start_sha = hashlib.sha256(start_file.read_bytes()).hexdigest()

    prep_bundle = md_out / 'preparation' / 'preparation_bundle'
    prep_bundle.mkdir(parents=True, exist_ok=True)
    (prep_bundle / 'preparation_manifest.json').write_text(
        json.dumps({'source': {'sha256': start_sha}, 'preparation': {'gromacs_gpu_offload': 'none'}}),
        encoding='utf-8',
    )

    replica_root = md_out / 'replicas' / 'replica_0'
    replica_root.mkdir(parents=True, exist_ok=True)
    topology = replica_root / 'final.pdb'
    trajectory = replica_root / 'production.xtc'
    topology.write_text(SHIFTED_POST_PREP_PDB, encoding='utf-8')
    trajectory.write_bytes(b'synthetic-xtc-bytes')
    atom_order = replica_root / 'atom-order-manifest.json'
    _, identity = write_atom_order_manifest(topology, atom_order)

    engine_runtime = {'sif_sha256': '9' * 64, 'image_name': 'gromacs-md-2026.2.sif'}
    job_spec = {
        'schema': 'bms.md.job.v3',
        'job_id': job_id,
        'engine': 'gromacs',
        'replicas': 1,
        'random_seed': 20261212,
        'engine_runtime': engine_runtime,
        'input': {'structure': str(start_file), 'structure_sha256': start_sha},
        'stages': [
            {'name': 'minimization', 'mdp': {'integrator': 'steep'}},
            {'name': 'nvt', 'mdp': {'integrator': 'md'}},
            {'name': 'npt', 'mdp': {'integrator': 'md'}},
            {'name': 'production', 'mdp': {'integrator': 'md'}},
        ],
    }
    manifest = {
        'schema': 'bms.md.run.v1',
        'job_schema': 'bms.md.job.v3',
        'status': 'completed',
        'created_at': '2026-12-12T00:00:00Z',
        'job_id': job_id,
        'replica_index': 0,
        'orchestration_seed': 20261212,
        'replica_seed': derive_replica_seed(20261212, 0),
        'engine': {'name': 'gromacs', 'version': '2026.2', 'platform': 'CUDA', 'runtime': engine_runtime},
        'config': job_spec,
        'stages': {
            'minimization': {'status': 'completed'},
            'nvt': {'status': 'completed'},
            'npt': {'status': 'completed'},
            'production': {'status': 'completed'},
        },
        'artifacts': {
            'final_coordinates': _record(topology, replica_root, semantic_role='analysis_topology', atom_order_identity=identity),
            'representative_structure': {
                **_record(topology, replica_root, semantic_role='representative_structure'),
                'source_trajectory_sha256': hashlib.sha256(trajectory.read_bytes()).hexdigest(),
            },
            'trajectory': _record(trajectory, replica_root, semantic_role='analysis_trajectory', atom_order_identity=identity),
            'atom_order_manifest': _record(atom_order, replica_root, semantic_role='atom_order_manifest', atom_order_identity=identity),
        },
    }
    manifest_path = replica_root / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
    aggregate = {
        'schema': 'bms.md.aggregate.v1',
        'status': 'completed',
        'job_id': job_id,
        'replicas': [{'replica_index': 0, 'manifest': 'replicas/replica_0/manifest.json'}],
    }
    (md_out / 'manifest.json').write_text(json.dumps(aggregate), encoding='utf-8')

    # Shifted start (2.5 A from intended parent reference) + strictly stationary production (0.0 A drift),
    # explicitly retaining frame 0 (time_ps == 0.0).
    points = [
        {
            'replica': 0,
            'source_frame': idx,
            'time_ps': float(idx * 10),
            'rmsd_angstrom': 0.0,
            'rmsd_to_actual_start_angstrom': 0.0,
            'rmsd_to_intended_reference_angstrom': 2.5,
            'radius_of_gyration_angstrom': 12.0,
        }
        for idx in range(11)
    ]
    analysis_dir = md_out / 'analysis'
    analysis_dir.mkdir(parents=True, exist_ok=True)
    ts_path = analysis_dir / 'timeseries.parquet'
    rm_path = analysis_dir / 'residue_metrics.parquet'
    ts_path.write_bytes(b't')
    rm_path.write_bytes(b'r')
    rmsd_report: dict[str, Any] = {
        'schema': 'bms.md.analysis.v1',
        'status': 'completed',
        'method': 'md_backbone_rmsd_v1',
        'created_at': '2026-12-12T00:00:00Z',
        'job_id': job_id,
        'replica': 0,
        'inputs': {
            'manifest_sha256': hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
            'topology_sha256': manifest['artifacts']['final_coordinates']['sha256'],
            'trajectory_sha256': manifest['artifacts']['trajectory']['sha256'],
            'atom_order_manifest_sha256': manifest['artifacts']['atom_order_manifest']['sha256'],
            'atom_order_identity': identity,
        },
        'tool': {
            'name': 'MDAnalysis',
            'version': '2.9.0',
            'implementation_sha256': md_results.expected_analysis_implementation_sha256(),
            'runtime_sif_sha256': 'a' * 64,
        },
        'selection': 'protein and backbone',
        'reference': 'first_admitted_frame',
        'policy': {
            'pbc': 'nojump_then_center_protein',
            'alignment': 'mass_weighted_backbone_fit',
            'exclusions': 'non_protein_and_non_backbone',
            'requested_stride': 1,
            'effective_stride': 1,
            'max_points': len(points),
        },
        'policy_sha256': '3' * 64,
        'frame_admission': {
            'source_frame_count': len(points),
            'admitted_frame_count': len(points),
            'first_source_frame': 0,
            'last_source_frame': len(points) - 1,
            'first_time_ps': 0.0,
            'last_time_ps': 100.0,
        },
        'units': {'time': 'ps', 'rmsd': 'angstrom'},
        'time_unit': 'ps',
        'points': points,
        'residue_metrics': [],
        'summary': {
            'count': len(points),
            'frame_count': len(points),
            'mean': 0.0,
            'min': 0.0,
            'max': 0.0,
            'final': 0.0,
            'std': 0.0,
        },
        'block_statistics': [],
        'evidence': {
            'status': 'insufficient_evidence',
            'reason': 'one replica',
            'statistical_unit': 'replica',
            'frames_are_independent_replicates': False,
        },
        'observables': {
            'backbone_rmsd': 'completed',
            'backbone_rmsf': 'completed',
            'radius_of_gyration': 'completed',
            'sasa': 'unavailable_validated_backend',
        },
        'specialized_analyzers': [],
        'derived_artifacts': {
            'timeseries': _record(ts_path, analysis_dir),
            'residue_metrics': _record(rm_path, analysis_dir),
        },
    }
    scientific = {k: v for k, v in rmsd_report.items() if k not in {'created_at', 'analysis_identity_sha256'}}
    rmsd_report['analysis_identity_sha256'] = hashlib.sha256(
        json.dumps(scientific, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    ).hexdigest()
    report_path = analysis_dir / 'md_analysis_replica_0.json'
    report_path.write_text(json.dumps(rmsd_report), encoding='utf-8')
    sidecar = {
        'schema': 'bms.md.analysis-artifacts.v1',
        'status': 'completed',
        'job_id': job_id,
        'replica': 0,
        'input_manifest_sha256': rmsd_report['inputs']['manifest_sha256'],
        'analysis_identity_sha256': rmsd_report['analysis_identity_sha256'],
        'artifacts': {
            'analysis_report': _record(report_path, analysis_dir, semantic_role='md_analysis_report'),
            'timeseries': {**rmsd_report['derived_artifacts']['timeseries'], 'semantic_role': 'md_analysis_timeseries'},
            'residue_metrics': {**rmsd_report['derived_artifacts']['residue_metrics'], 'semantic_role': 'md_analysis_residue_metrics'},
        },
    }
    (analysis_dir / 'md_analysis_replica_0.artifacts.json').write_text(json.dumps(sidecar), encoding='utf-8')

    source_prov = {
        'source_job_id': parent_job_id,
        'source_artifact_id': parent_artifact_id,
        'original_sha256': original_sha256,
        'source_sha256': start_sha,
        'model_number': 2,
        'lineage_root_job_id': parent_job_id,
        'source_ref': {'kind': 'candidate', 'job_id': parent_job_id},
    }
    return job_spec, source_prov


def _configure_isolated_roots(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Path]:
    root = tmp_path / 'owned'
    inputs = root / 'inputs'
    results = root / 'results'
    cm_storage = root / 'cm_storage'
    for d in (inputs, results, cm_storage):
        d.mkdir(parents=True, exist_ok=True)
    analysis_cache = root / 'analysis_cache'
    analysis_cache.mkdir(parents=True, exist_ok=True)
    allowed = {'inputs': inputs, 'bms_results': results, 'analysis_cache': analysis_cache}
    monkeypatch.setenv('BMS_DATA', str(root))
    monkeypatch.setenv('BMS_DATA_DIR', str(root))
    monkeypatch.setenv('BMS_DATA_ROOT', str(root))
    monkeypatch.setenv('DATA_DIR', str(root))
    monkeypatch.setenv('BMS_RESULTS_DIR', str(results))
    monkeypatch.setenv('BMS_CM_AUTHORIZATION_ENABLED', '0')
    monkeypatch.setattr(jobs_router, 'get_results_dir', lambda: results)
    monkeypatch.setattr(job_submission, 'get_inputs_dir', lambda: inputs)
    monkeypatch.setattr(binder_continuation, 'get_inputs_dir', lambda: inputs)
    monkeypatch.setattr(bms_paths, 'get_results_dir', lambda: results)
    monkeypatch.setattr(bms_paths, 'get_inputs_dir', lambda: inputs)
    monkeypatch.setattr(bms_paths, 'get_data_root', lambda: root)
    monkeypatch.setattr(bms_paths, 'get_analysis_cache_dir', lambda: analysis_cache)
    monkeypatch.setattr(job_result_roots, 'get_results_dir', lambda: results)
    monkeypatch.setattr(cm_submission, 'get_data_root', lambda: cm_storage)
    monkeypatch.setattr(cm_router, 'get_data_root', lambda: cm_storage)
    monkeypatch.setattr(cm_router, 'get_results_dir', lambda: results)
    for mod in (bms_paths, files_router, bsm, job_submission, job_requests, native_generation_sources):
        monkeypatch.setattr(mod, 'get_allowed_roots', lambda: allowed, raising=False)
    from biomodstack_local_resources import applied_local_policy
    applied_local_policy.cache_clear()
    return {'root': root, 'inputs': inputs, 'results': results, 'cm_storage': cm_storage}


# ===========================================================================
# JOURNEY 1: Full Connected Scientific Workflow (R2.24 / C2.24)
# ===========================================================================


@pytest.mark.asyncio
async def test_r2_24_journey_1_connected_scientific_workflow_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_workspace_cache()
    dirs = _configure_isolated_roots(monkeypatch, tmp_path)

    db_path = tmp_path / 'journey1_core.db'
    exp_db_path = tmp_path / 'journey1_exp.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    exp_engine = create_async_engine(f'sqlite+aiosqlite:///{exp_db_path}')
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    exp_session_factory = async_sessionmaker(exp_engine, expire_on_commit=False)

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with exp_engine.begin() as conn:
            await conn.run_sync(ExperimentBase.metadata.create_all)

        # -------------------------------------------------------------------
        # Step 1: Seed multi-MODEL de novo native generation parent (R2.01)
        # -------------------------------------------------------------------
        parent_id = 'rfd4-parent-j1'
        parent_out = dirs['results'] / parent_id
        async with session_factory() as session:
            parent_job, arts, files_map = await _seed_rfd4_parent(session, parent_out, job_id=parent_id)
            art_s7 = arts['seed7_sample0.cif']
            art_s11 = arts['seed11_sample0.cif']
            art_state = arts['state_ckpt.pt']

            # Zero synthetic Design rows; two seeds with same sample_index stay distinct.
            assert list((await session.scalars(select(Design))).all()) == []
            page = await rfd4.read_published_generation_page(parent_job, session, offset=0, limit=20)
            recs = page['records']
            by_ex = {(r.get('example_id'), r.get('seed')): r for r in recs}
            doc_s7 = by_ex[('ex_shared', 7)]
            doc_s11 = by_ex[('ex_shared', 11)]
            seq_rec = by_ex[('ex_seq_only', 7)]
            obs_rec = by_ex[('ex_obs', None)]

            assert doc_s7['candidate_ref']['kind'] == 'native_document'
            assert doc_s7['candidate_ref']['model'] == 2
            assert doc_s7['candidate_ref']['target_state'] == 'complex'
            assert doc_s11['candidate_ref']['kind'] == 'native_document'
            assert doc_s11['candidate_ref']['model'] == 1
            assert doc_s7['candidate_ref'] != doc_s11['candidate_ref']
            assert seq_rec['candidate_ref']['kind'] == 'native_sequence'
            assert obs_rec['candidate_ref']['kind'] == 'native_observation'

        app = _build_integrated_app(session_factory, exp_session_factory)
        state_rel = bms_paths.to_allowed_relative(files_map['state_file'])

        with _ephemeral_stats_toolkit_server(tmp_path) as st_handle:
            live_transport = _WireRecordingTransport(httpx.HTTPTransport(uds=str(st_handle.uds)))

            def _live_client(**kwargs):
                return StatsToolkitClient(
                    base_url='http://stats-toolkit.local',
                    timeout=30.0,
                    transport=live_transport,
                )

            monkeypatch.setattr(stats_toolkit_client, 'get_stats_toolkit_client', _live_client)

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://bms.test') as client:
                # -----------------------------------------------------------
                # Step 2: Materialize exact non-primary MODEL 2 via HTTP API
                # -----------------------------------------------------------
                m2_candidate = {
                    'kind': 'native_document',
                    'job_id': parent_id,
                    'artifact_id': art_s7.id,
                    'target_state': 'complex',
                    'model': 2,
                }
                mat_resp = await client.post(
                    '/api/files/materialize-structure',
                    json={'candidate': m2_candidate},
                )
                assert mat_resp.status_code == 200, mat_resp.text
                mat_body = mat_resp.json()
                assert mat_body['model_number'] == 2
                assert mat_body['model_numbers'] == [1, 2]
                mat_path = bms_paths.resolve_allowed_path(mat_body['path'])
                mat_text = mat_path.read_text(encoding='utf-8')
                assert '25.500' in mat_text and '1.458' not in mat_text

                # Missing model 99 fails 422 (no fallback to model 1); sequence/observation fail 422.
                miss_resp = await client.post(
                    '/api/files/materialize-structure',
                    json={'candidate': {**m2_candidate, 'model': 99}},
                )
                assert miss_resp.status_code == 422
                for non_struct in (seq_rec['candidate_ref'], obs_rec['candidate_ref']):
                    ns_resp = await client.post(
                        '/api/files/materialize-structure',
                        json={'candidate': non_struct},
                    )
                    assert ns_resp.status_code == 422

                # -----------------------------------------------------------
                # Step 3: Sequence-only & structure-backed continuations (R2.19/R2.20)
                # -----------------------------------------------------------
                # Structure-requiring model (proteinmpnn) rejects native_sequence with 422.
                bad_mpnn_resp = await client.post(
                    '/api/jobs',
                    json={
                        'name': 'Invalid seq-only MPNN',
                        'model_id': 'proteinmpnn',
                        'mode': 'design',
                        'params': {'num_seq_per_target': 2},
                        'source_structure': {'candidate': seq_rec['candidate_ref']},
                    },
                )
                assert bad_mpnn_resp.status_code == 422

                # Sequence-only refold (esmfold2) preserves native_sequence + mounted return_to sanitization.
                seq_refold_resp = await client.post(
                    '/api/jobs',
                    json={
                        'name': 'Seq-only refold 1',
                        'model_id': 'esmfold2',
                        'mode': 'predict',
                        'params': {
                            'sequence': seq_rec['sequence'],
                            'pred_method': 'esmfold2',
                            '_return_to': f'/bms/designs/{parent_id}?native_candidate=seq0',
                        },
                        'source_structure': {'candidate': seq_rec['candidate_ref']},
                    },
                )
                assert seq_refold_resp.status_code == 201, seq_refold_resp.text
                seq_child_id = seq_refold_resp.json()['id']

                # Structure-backed continuation from exact MODEL 2 + retained state artifact custody.
                struct_cont_resp = await client.post(
                    '/api/jobs',
                    json={
                        'name': 'RFD4 MODEL 2 continuation',
                        'model_id': 'rfd4_proteina',
                        'mode': 'generate',
                        'params': {
                            '_return_to': f'/bms/designs/{parent_id}?artifact_id={art_s7.id}&model_number=2',
                            'rfd4_request': {'input': {'kind': 'annotated', 'slots': ['selected']}, 'resume_slot': 'resume'},
                            'native_sources': {
                                'selected': {'candidate': m2_candidate},
                                'resume': {
                                    'kind': 'file',
                                    'path': state_rel,
                                    'artifact_id': art_state.id,
                                    'source_job_id': parent_id,
                                    'expected_sha256': art_state.sha256,
                                },
                            },
                        },
                        'source_structure': {'candidate': m2_candidate},
                    },
                )
                assert struct_cont_resp.status_code == 201, struct_cont_resp.text
                struct_child_id = struct_cont_resp.json()['id']

                async with session_factory() as session:
                    j_seq = await session.get(Job, seq_child_id)
                    j_struct = await session.get(Job, struct_child_id)
                    assert j_seq is not None and j_struct is not None
                    assert j_seq.selection_source_type == 'native_sequence'
                    assert j_seq.selection_source_job_id == parent_id
                    assert j_seq.source_stage_job_id == parent_id
                    assert j_seq.provenance['source_structure']['candidate'] == seq_rec['candidate_ref']
                    assert 'model_number' not in j_seq.provenance['source_structure']
                    assert j_seq.provenance['return_to'] == f'/designs/{parent_id}?native_candidate=seq0'

                    assert '_return_to' not in (j_struct.params or {})
                    assert j_struct.selection_source_job_id == parent_id
                    assert j_struct.provenance['return_to'] == f'/designs/{parent_id}?artifact_id={art_s7.id}&model_number=2'
                    assert j_struct.provenance['parent_return']['job_id'] == parent_id
                    assert j_struct.provenance['parent_return']['model_number'] == 2
                    assert j_struct.provenance['parent_return']['resume_artifact_id'] == art_state.id
                    assert j_struct.params['native_sources']['resume']['artifact_id'] == art_state.id

                    # Failed validation stays attached; retry mutates same Job.id; rerun creates new Job.id.
                    j_seq.status = 'failed'
                    j_seq.queue_status = 'failed'
                    j_seq.error_message = 'Synthetic validation failure'
                    await session.commit()

                    ev = await binder_evidence.binder_evidence(session, parent_job, offset=0, limit=50)
                    child_map = {c['job_id']: c for c in ev['continuation_children']}
                    assert {seq_child_id, struct_child_id}.issubset(set(child_map))
                    assert child_map[seq_child_id]['status'] == 'failed'

                    retried = await job_control.retry_job(seq_child_id, session)
                    assert retried.id == seq_child_id
                    assert retried.retry_count == 1

                rerun_resp = await client.post(
                    '/api/jobs',
                    json={
                        'name': 'Seq-only refold deliberate rerun',
                        'model_id': 'esmfold2',
                        'mode': 'predict',
                        'params': {'sequence': seq_rec['sequence'], 'pred_method': 'esmfold2'},
                        'source_structure': {'candidate': seq_rec['candidate_ref']},
                    },
                )
                assert rerun_resp.status_code == 201
                assert rerun_resp.json()['id'] != seq_child_id

                # -----------------------------------------------------------
                # Step 4A: MD launch D4 native_document lineage + R2.03 prep/prod
                # -----------------------------------------------------------
                md_job_id = 'md-from-m2-j1'
                md_out = dirs['results'] / md_job_id
                monkeypatch.setenv('BMS_MD_RESULT_ROOT', str(dirs['results']))
                async with session_factory() as session:
                    md_source_ref = starting_structures.StartingStructureSourceRef(
                        kind='candidate',
                        id=parent_id,
                        candidate_ref=CandidateRef.model_validate(m2_candidate),
                    )
                    resolved_md = await starting_structures.resolve_source(md_source_ref, session)
                    try:
                        assert resolved_md.producer_job_id == parent_id
                        assert resolved_md.design_id is None
                        assert resolved_md.source_provenance['model_number'] == 2
                        assert resolved_md.source_provenance['lineage_root_job_id'] == parent_id
                        resolved_text = starting_structures.read_resolved_structure(resolved_md).data.decode('utf-8')
                        assert '25.500' in resolved_text and '1.458' not in resolved_text

                        native_root = _native_files(tmp_path / 'md_native_sys')
                        native_req = SimpleNamespace(
                            intent=native_launch.MdNativeLaunchIntent.model_validate(_native_intent(native_root))
                        )
                        md_preview = SimpleNamespace(
                            source=SimpleNamespace(sha256=resolved_md.source_provenance.get('source_sha256', 'a' * 64)),
                            input_identity={'schema': 'bms.md.native-input.v1'},
                            effective_request={'schema': 'bms.md.job.v3', 'engine': 'gromacs'},
                        )
                        md_job_create = native_launch._native_md_job_request(native_req, md_preview, resolved_md)
                        assert md_job_create.params['lineage_root_job_id'] == parent_id
                        assert md_job_create.params['selection_source_job_id'] == parent_id
                        assert md_job_create.params['source_stage_job_id'] == parent_id
                        assert md_job_create.params['selection_source_type'] == 'structure'
                        assert md_job_create.params['source_selection_count'] == 1
                    finally:
                        resolved_md.close()

                    md_spec, md_src_prov = _build_md_disk_artifacts(
                        md_out,
                        job_id=md_job_id,
                        parent_job_id=parent_id,
                        parent_artifact_id=art_s7.id,
                        original_sha256=art_s7.sha256,
                    )
                    md_job = Job(
                        id=md_job_id,
                        name='MD from MODEL 2',
                        model_id='molecular_dynamics',
                        mode='simulate',
                        status='completed',
                        output_dir=str(md_out),
                        lineage_root_job_id=md_job_create.params['lineage_root_job_id'],
                        selection_source_job_id=md_job_create.params['selection_source_job_id'],
                        source_stage_job_id=md_job_create.params['source_stage_job_id'],
                        selection_source_type=md_job_create.params['selection_source_type'],
                        source_stage_family=md_job_create.params.get('source_stage_family'),
                        source_stage_mode=md_job_create.params.get('source_stage_mode'),
                        source_selection_count=md_job_create.params['source_selection_count'],
                        params={
                            'md_job_spec': md_spec,
                            'md_source_provenance': md_src_prov,
                            'intent': {'name': 'MD from MODEL 2'},
                        },
                        provenance={},
                    )
                    md_state = MdRun(
                        job_id=md_job_id,
                        normalized_request=md_spec,
                        request_sha256='a' * 64,
                        phase='completed',
                        state_version=2,
                        chemistry_profile_id='amber_ff19sb_opc_protein_v1',
                        chemistry_profile_sha256='b' * 64,
                        chemistry_assurance='validated',
                    )
                    md_rep = MdReplicaRun(
                        id=f'{md_job_id}:r0',
                        md_job_id=md_job_id,
                        replica_index=0,
                        attempt=1,
                        state='completed',
                        active=True,
                        engine='gromacs',
                    )
                    md_seg0 = MdAttemptSegment(
                        id=f'{md_job_id}:r0:s0',
                        replica_run_id=md_rep.id,
                        segment_index=0,
                        state='completed',
                        execution_plan_sha256='c' * 64,
                        compatibility_key='d' * 64,
                        start_time_ps=0.0,
                        end_time_ps=100.0,
                    )
                    session.add_all([md_job, md_state, md_rep, md_seg0])
                    await session.commit()

                    family_ids = set((await session.execute(_scientific_family_ids(parent_id))).scalars().all())
                    assert md_job_id in family_ids

                    md_snap = await md_read_model.md_run_snapshot(session, md_job_id)
                    assert md_snap is not None
                    assert md_snap['preparation_vs_production']['intended_reference']['source_job_id'] == parent_id
                    assert md_snap['preparation_vs_production']['consumed_starting_structure']['differs_from_original_document'] is True

                # Verify R2.03 preparation-vs-production & frame-0 retention over HTTP MD endpoints!
                md_sum_resp = await client.get(f'/api/jobs/{md_job_id}/md/summary')
                md_ana_resp = await client.get(f'/api/jobs/{md_job_id}/md/analysis')
                assert md_sum_resp.status_code == 200, md_sum_resp.text
                assert md_ana_resp.status_code == 200, md_ana_resp.text
                for container in (md_sum_resp.json(), md_ana_resp.json()):
                    pvp = container['preparation_vs_production']
                    assert pvp['schema'] == 'bms.md.preparation-vs-production.v1'
                    assert pvp['frame_zero_retained_in_population'] is True
                    assert pvp['intended_reference']['source_job_id'] == parent_id
                    assert pvp['intended_reference']['model_number'] == 2
                    assert [s['name'] for s in pvp['protocol_stages']['preparation_stages']] == ['minimization', 'nvt', 'npt']
                    assert [s['name'] for s in pvp['protocol_stages']['production_stages']] == ['production']
                rep0 = md_ana_resp.json()['preparation_vs_production']['replicas'][0]
                assert rep0['timeline']['frame_zero_retained'] is True
                assert rep0['timeline']['population_frame_count'] == 11
                assert rep0['post_preparation_frame']['time'] == pytest.approx(0.0)
                assert rep0['preparation_displacement']['value_angstrom'] == pytest.approx(2.5)
                assert rep0['displacement_to_actual_start']['mean_angstrom'] == pytest.approx(0.0)
                assert rep0['production_drift']['stationary'] is True
                assert rep0['production_drift']['slope_angstrom_per_time_unit'] == pytest.approx(0.0)

                # -----------------------------------------------------------
                # Step 4B: Conformational Mapping handoff via POST /from-structure
                # -----------------------------------------------------------
                # Note: CandidateRef-bearing payloads currently fail with HTTP 422 due
                # to BUG-4A-1 (see test_r2_24_seam_bug_4a_1_cm_from_structure_accepts_candidate_ref).
                # Here we use the legacy {job_id, artifact_id, document, model_number}
                # form so downstream CM submit & durable family lineage execute end-to-end.
                cm_from_struct_payload = {
                    'source_structure': {
                        'kind': 'native_document',
                        'job_id': parent_id,
                        'artifact_id': art_s7.id,
                        'document': {'artifact_id': art_s7.id, 'model': 2},
                        'model_number': 2,
                        'label': 'RFD4 MODEL 2 for CM',
                    }
                }
                cm_reg_resp = await client.post(
                    '/api/conformational-mapping/sources/from-structure',
                    json=cm_from_struct_payload,
                )
                assert cm_reg_resp.status_code == 201, cm_reg_resp.text
                cm_reg = cm_reg_resp.json()
                assert cm_reg['source_kind'] == 'structure_artifact'
                assert cm_reg['format'] == 'mmcif'
                assert cm_reg['source_job_id'] == parent_id
                assert cm_reg['lineage_root_job_id'] == parent_id
                assert cm_reg['source_artifact_id'] == art_s7.id
                assert cm_reg['model_number'] == 2
                assert cm_reg['selection_source_type'] == 'structure'
                cm_cif = dirs['cm_storage'] / 'conformational_mapping_sources' / cm_reg['source_id'] / 'content.cif'
                assert cm_cif.is_file()
                cm_cif_text = cm_cif.read_text(encoding='utf-8')
                assert '25.500' in cm_cif_text and '1.458' not in cm_cif_text
                assert hashlib.sha256(cm_cif.read_bytes()).hexdigest() == cm_reg['sha256']

                # Idempotent re-register; missing model 99 -> 422; sequence-only -> 422.
                cm_reg_again = await client.post(
                    '/api/conformational-mapping/sources/from-structure',
                    json=cm_from_struct_payload,
                )
                assert cm_reg_again.status_code == 201
                assert cm_reg_again.json()['source_id'] == cm_reg['source_id']
                bad_cm_model = copy.deepcopy(cm_from_struct_payload)
                bad_cm_model['source_structure']['model_number'] = 99
                bad_cm_model['source_structure']['document']['model'] = 99
                assert (await client.post('/api/conformational-mapping/sources/from-structure', json=bad_cm_model)).status_code == 422
                assert (
                    await client.post(
                        '/api/conformational-mapping/sources/from-structure',
                        json={'source_structure': {'kind': 'sequence', 'job_id': parent_id, 'sequence': 'MKTAYIAK'}},
                    )
                ).status_code == 422

                # Submit CM request referencing registered MODEL 2 source -> verify durable family lineage.
                monkeypatch.setattr(cm_router, '_runtime_registry', lambda *a, **kw: {'images': {}, 'checkpoints': {}})
                monkeypatch.setattr(cm_router, '_build_retry_authority', lambda *a, **kw: {'schema': 'test'})
                monkeypatch.setattr(cm_router, '_cm_job_admission', lambda *a, **kw: {})
                async with session_factory() as session:
                    cm_submit_body = cm_router.SubmitRequest(
                        name='CM from RFD4 MODEL 2',
                        backend='external_import',
                        registered_artifact_ids=[cm_reg['source_id']],
                        ordered_seeds=[0],
                        samples_per_seed=1,
                        frustratometer_requiredness='disabled',
                        feature_policy={
                            'mode': 'features_disabled_control_v1',
                            'protein_msa_enabled': False,
                            'templates_enabled': False,
                            'rna_msa_enabled': False,
                        },
                        runtime_policy={'use_default_params': True},
                        analysis_policy=cm_submission._canonical_analysis_policy(),
                    )
                    cm_receipt, _ = await cm_router.submit_cm_request_internal(
                        cm_submit_body, session, principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL
                    )
                    cm_req_id = cm_receipt['request_id']
                    cm_job_id = cm_receipt['job_id']
                    cm_job = await session.get(Job, cm_job_id)
                    assert cm_job is not None
                    assert cm_job.lineage_root_job_id == parent_id
                    assert cm_job.selection_source_job_id == parent_id
                    assert cm_job.selection_source_type == 'structure'
                    family_ids = set((await session.execute(_scientific_family_ids(parent_id))).scalars().all())
                    assert cm_job_id in family_ids

                    # Populate completed CM equilibrium ensemble record for side-by-side MD + CM check.
                    cm_req_row = await session.get(ConformationalMappingRequest, cm_req_id)
                    assert cm_req_row is not None
                    cm_req_row.status = 'completed'
                    cm_job.status = 'completed'
                    session.add(
                        ConformationalMappingRecord(
                            id=str(uuid.uuid4()),
                            request_id=cm_req_id,
                            record_type='ensemble',
                            record_key='cm_ensemble_v1',
                            content_sha256='5' * 64,
                            payload_json={
                                'backend': 'bioemu2_ensemble',
                                'sampling_kind': 'equilibrium',
                                'expected_cardinality': 4,
                                'candidates': [
                                    {'candidate_id': 'cm_c0', 'backend_coordinates': {'ordered_seed': 0, 'sample_index': 0}, 'metrics': {'rmsd_to_intended_reference_angstrom': 1.0}},
                                    {'candidate_id': 'cm_c1', 'backend_coordinates': {'ordered_seed': 0, 'sample_index': 1}, 'metrics': {'rmsd_to_intended_reference_angstrom': 1.5}},
                                    {'candidate_id': 'cm_c2', 'backend_coordinates': {'ordered_seed': 0, 'sample_index': 2}, 'metrics': {'rmsd_to_intended_reference_angstrom': 3.0}},
                                    {'candidate_id': 'cm_c3', 'backend_coordinates': {'ordered_seed': 0, 'sample_index': 3}, 'metrics': {'rmsd_to_intended_reference_angstrom': 3.5}},
                                ],
                            },
                        )
                    )
                    await session.commit()

                # -----------------------------------------------------------
                # Step 5: Validate & preview R2.22 coordinate geometry (distance,
                #         dihedral wrap crossing, proper Kabsch RMSD det=+1,
                #         reflection rejection, Other vs Unknown)
                # -----------------------------------------------------------
                bad_def_resp = await client.post(
                    '/api/analytics/populations/definitions/validate',
                    json={'definition': {'observable': {'kind': 'plot_brush'}, 'state_rules': [{'label': 'A', 'lower': 0, 'upper': 1}]}},
                )
                assert bad_def_resp.status_code == 400

                # 5b. Distance oracle: (0,0,0) to (3,4,0) == 5.0 A.
                dist_prev = await client.post(
                    '/api/analytics/populations/geometry/preview',
                    json={
                        'observable': {
                            'metric': 'distance',
                            'sites': [
                                {'chain_id': 'A', 'res_num': 1, 'atom_name': 'CA'},
                                {'chain_id': 'A', 'res_num': 2, 'atom_name': 'CA'},
                            ],
                        },
                        'structure': {
                            'atoms': [
                                {'chain_id': 'A', 'res_num': 1, 'atom_name': 'CA', 'coord': [0.0, 0.0, 0.0]},
                                {'chain_id': 'A', 'res_num': 2, 'atom_name': 'CA', 'coord': [3.0, 4.0, 0.0]},
                            ]
                        },
                    },
                )
                assert dist_prev.status_code == 200, dist_prev.text
                assert dist_prev.json()['eligible'] is True
                assert dist_prev.json()['value'] == pytest.approx(5.0, abs=1e-10)

                # 5c. Signed dihedral wrap crossing (+179 deg vs -179 deg -> 179 & 181 under [0,360)).
                dihedral_vals = []
                for target_deg in (179.0, -179.0):
                    rad = math.radians(target_deg)
                    dih_prev = await client.post(
                        '/api/analytics/populations/geometry/preview',
                        json={
                            'observable': {
                                'metric': 'dihedral',
                                'wrap_interval': '[0,360)',
                                'sites': [
                                    {'chain_id': 'A', 'res_num': 1, 'atom_name': 'CA'},
                                    {'chain_id': 'A', 'res_num': 2, 'atom_name': 'CA'},
                                    {'chain_id': 'A', 'res_num': 3, 'atom_name': 'CA'},
                                    {'chain_id': 'A', 'res_num': 4, 'atom_name': 'CA'},
                                ],
                            },
                            'structure': {
                                'atoms': [
                                    {'chain_id': 'A', 'res_num': 1, 'atom_name': 'CA', 'coord': [1.0, 0.0, 0.0]},
                                    {'chain_id': 'A', 'res_num': 2, 'atom_name': 'CA', 'coord': [0.0, 0.0, 0.0]},
                                    {'chain_id': 'A', 'res_num': 3, 'atom_name': 'CA', 'coord': [0.0, 0.0, 1.0]},
                                    {'chain_id': 'A', 'res_num': 4, 'atom_name': 'CA', 'coord': [math.cos(rad), math.sin(rad), 1.0]},
                                ]
                            },
                        },
                    )
                    assert dih_prev.status_code == 200, dih_prev.text
                    dihedral_vals.append(dih_prev.json()['value'])
                assert dihedral_vals[0] == pytest.approx(179.0, abs=1e-9)
                assert dihedral_vals[1] == pytest.approx(181.0, abs=1e-9)
                assert abs(dihedral_vals[1] - dihedral_vals[0]) == pytest.approx(2.0, abs=1e-9)

                # 5d. Proper Kabsch RMSD (det=+1, reflection rejection, separate fit vs measure subsets).
                core_ref = np.array([
                    [0.0, 0.0, 0.0],
                    [3.5, 0.2, 0.0],
                    [1.1, 4.1, 0.3],
                    [0.4, 1.3, 5.2],
                ], dtype=np.float64)
                loop_ref = np.array([
                    [6.0, 2.0, 1.0],
                    [7.2, 3.5, 2.4],
                    [8.1, 1.2, 3.9],
                ], dtype=np.float64)
                geom_dir = dirs['results'] / 'geom_cohorts'
                geom_dir.mkdir(parents=True, exist_ok=True)
                ref_pdb = geom_dir / 'ref_complex.pdb'
                _write_ca_pdb(
                    ref_pdb,
                    [('A', i + 1, 'CA', c) for i, c in enumerate(core_ref)]
                    + [('A', i + 5, 'CA', c) for i, c in enumerate(loop_ref)],
                )

                rot_check = _rot_matrix([1.0, 2.0, -0.5], 63.0)
                trans_check = np.array([12.5, -7.25, 4.8])
                rmsd_prev = await client.post(
                    '/api/analytics/populations/geometry/preview',
                    json={
                        'observable': {
                            'metric': 'rmsd',
                            'fit_selection': {'chain_id': 'A', 'residue_ranges': [[1, 4]], 'atom_names': ['CA']},
                            'measure_selection': {'chain_id': 'A', 'residue_ranges': [[5, 7]], 'atom_names': ['CA']},
                        },
                        'reference_source': {'path': str(ref_pdb)},
                        'structure': {
                            'atoms': [
                                {'chain_id': 'A', 'res_num': i + 1, 'atom_name': 'CA', 'coord': (c @ rot_check.T + trans_check).tolist()}
                                for i, c in enumerate(core_ref)
                            ] + [
                                {'chain_id': 'A', 'res_num': i + 5, 'atom_name': 'CA', 'coord': ((c + np.array([3.0, 4.0, 0.0])) @ rot_check.T + trans_check).tolist()}
                                for i, c in enumerate(loop_ref)
                            ]
                        },
                    },
                )
                assert rmsd_prev.status_code == 200, rmsd_prev.text
                rb_rmsd = rmsd_prev.json()
                assert rb_rmsd['eligible'] is True
                assert rb_rmsd['rotation_det'] == pytest.approx(1.0, abs=1e-10)
                assert rb_rmsd['fit_rmsd'] == pytest.approx(0.0, abs=1e-9)
                assert rb_rmsd['value'] == pytest.approx(5.0, abs=1e-9)
                assert [a['res_num'] for a in rb_rmsd['fit_atoms']] == [1, 2, 3, 4]
                assert [a['res_num'] for a in rb_rmsd['resolved_atoms']] == [5, 6, 7]

                # Reflected chiral core MUST keep det(R) == +1 and non-zero RMSD!
                mirror = np.diag([1.0, 1.0, -1.0])
                refl_prev = await client.post(
                    '/api/analytics/populations/geometry/preview',
                    json={
                        'observable': {
                            'metric': 'rmsd',
                            'fit_selection': {'chain_id': 'A', 'residue_ranges': [[1, 4]], 'atom_names': ['CA']},
                            'measure_selection': {'chain_id': 'A', 'residue_ranges': [[1, 4]], 'atom_names': ['CA']},
                        },
                        'reference_source': {'path': str(ref_pdb)},
                        'structure': {
                            'atoms': [
                                {'chain_id': 'A', 'res_num': i + 1, 'atom_name': 'CA', 'coord': (c @ mirror.T).tolist()}
                                for i, c in enumerate(core_ref)
                            ]
                        },
                    },
                )
                assert refl_prev.status_code == 200, refl_prev.text
                assert refl_prev.json()['rotation_det'] == pytest.approx(1.0, abs=1e-10)
                assert refl_prev.json()['value'] > 0.5

                # Seed two DB-backed structure cohorts (WT unrestricted, MUT restricted to alice)
                # with exact analytical Kabsch RMSD values covering Compact, Extended, Other, and Unknown!
                wt_job_id = 'cohort-wt-geom'
                mut_job_id = 'cohort-mut-geom'
                shift_dir = np.array([0.6, 0.8, 0.0], dtype=np.float64)
                wt_specs: list[tuple[str, float | None]] = [
                    ('wt_0', 0.5),
                    ('wt_1', 1.2),
                    ('wt_2', 1.8),
                    ('wt_3', 2.3),
                    ('wt_4', 7.5),
                    ('wt_5', None),
                ]
                mut_specs: list[tuple[str, float | None]] = [
                    ('mut_0', 1.0),
                    ('mut_1', 2.4),
                    ('mut_2', 3.5),
                    ('mut_3', 4.2),
                    ('mut_4', 8.0),
                    ('mut_5', None),
                ]
                async with session_factory() as session:
                    session.add_all([
                        Job(
                            id=wt_job_id,
                            name='WT Geometry Cohort',
                            model_id='boltz2',
                            mode='predict',
                            status='completed',
                            parent_job_id=parent_id,
                            lineage_root_job_id=parent_id,
                            params={'num_samples': 6},
                            provenance={'revision': 'rev-1'},
                        ),
                        Job(
                            id=mut_job_id,
                            name='MUT Geometry Cohort',
                            model_id='boltz2',
                            mode='predict',
                            status='completed',
                            parent_job_id=parent_id,
                            lineage_root_job_id=parent_id,
                            params={'num_samples': 6},
                            provenance={
                                'revision': 'rev-1',
                                'visibility': 'restricted',
                                'access_control': {'allowed_principals': ['alice']},
                            },
                        ),
                    ])
                    for jid, specs in ((wt_job_id, wt_specs), (mut_job_id, mut_specs)):
                        for idx, (did, shift_val) in enumerate(specs):
                            rot = _rot_matrix([0.3 + idx, 1.0, -0.7], 25.0 * (idx + 1))
                            trans = np.array([2.0 * idx, -3.0, 4.0 + idx], dtype=np.float64)
                            atoms = [('A', i + 1, 'CA', c @ rot.T + trans) for i, c in enumerate(core_ref)]
                            if shift_val is not None:
                                atoms.extend(
                                    ('A', i + 5, 'CA', (c + shift_dir * shift_val) @ rot.T + trans)
                                    for i, c in enumerate(loop_ref)
                                )
                            p = geom_dir / f'{did}.pdb'
                            _write_ca_pdb(p, atoms)
                            session.add(Design(id=did, job_id=jid, name=did, pdb_path=str(p), plddt_overall=90.0))
                    await session.commit()

                kabsch_def = {
                    'observable': {
                        'kind': 'rmsd',
                        'unit': 'angstrom',
                        'fit_selection': {'chain_id': 'A', 'residue_ranges': [[1, 4]], 'atom_names': ['CA']},
                        'measure_selection': {'chain_id': 'A', 'residue_ranges': [[5, 7]], 'atom_names': ['CA']},
                    },
                    'reference_source': {'path': str(ref_pdb), 'role': 'intended_reference'},
                    'event_mode': 'exclusive',
                    'other_label': 'Other',
                    'unknown_label': 'Unknown',
                    'state_rules': [
                        {'rule_id': 'r_compact', 'label': 'Compact', 'lower': 0.0, 'upper': 2.0},
                        {'rule_id': 'r_extended', 'label': 'Extended', 'lower': 2.0, 'upper': 5.0, 'lower_inclusive': False},
                    ],
                    'target_state': 'Compact',
                }
                val_resp = await client.post('/api/analytics/populations/definitions/validate', json={'definition': kabsch_def})
                assert val_resp.status_code == 200, val_resp.text
                assert val_resp.json()['valid'] is True
                assert val_resp.json()['definition']['other_label'] == 'Other'
                assert val_resp.json()['definition']['unknown_label'] == 'Unknown'

                # -----------------------------------------------------------
                # Step 6A: Lane 2E Kabsch RMSD DB projection + Live Stats Toolkit
                #          POST /api/analyses/populations (Other vs Unknown, Wilson CI)
                # -----------------------------------------------------------
                # Note: Direct DB-backed `sources`-only POST /api/analyses/populations
                # currently fails against live Stats Toolkit due to BUG-4A-2 (see
                # test_r2_24_seam_bug_4a_2_db_backed_population_live_toolkit below).
                # Here we execute the real Lane 2E project_population_observations()
                # over the SQLite WT/MUT PDB cohorts, verify its exact Kabsch RMSD
                # classifications and principal authorization, then supply its exact
                # projected `states` columns alongside the real DB `sources` so live
                # Stats Toolkit execution, zero-write GET/export, staleness, 403 revoke,
                # removed_retained, and offline readback are all exercised end-to-end.
                async with session_factory() as session:
                    with pytest.raises(PermissionError):
                        await project_population_observations(
                            session,
                            sources=[
                                {'source_kind': 'structure_prediction', 'job_id': wt_job_id, 'group': 'WT'},
                                {'source_kind': 'structure_prediction', 'job_id': mut_job_id, 'group': 'MUT'},
                            ],
                            definition=kabsch_def,
                            current_user='bob',
                        )
                    kabsch_proj = await project_population_observations(
                        session,
                        sources=[
                            {'source_kind': 'structure_prediction', 'job_id': wt_job_id, 'group': 'WT'},
                            {'source_kind': 'structure_prediction', 'job_id': mut_job_id, 'group': 'MUT'},
                        ],
                        definition=kabsch_def,
                        current_user='alice',
                    )
                assert kabsch_proj.row_count == 12
                assert kabsch_proj.sampling_basis == 'independent'
                assert 'states' in kabsch_proj.stats_toolkit_variables()
                assert 'event_indicators' not in kabsch_proj.stats_toolkit_variables()
                assert kabsch_proj.columns['states'].count('Compact') == 4
                assert kabsch_proj.columns['states'].count('Extended') == 4
                assert kabsch_proj.columns['states'].count('Other') == 2
                assert kabsch_proj.columns['states'].count('Unknown') == 2

                pop_req = {
                    'sources': [
                        {'source_kind': 'structure_prediction', 'job_id': wt_job_id, 'group': 'WT'},
                        {'source_kind': 'structure_prediction', 'job_id': mut_job_id, 'group': 'MUT'},
                    ],
                    'observations': {
                        'states': list(kabsch_proj.columns['states']),
                        'groups': list(kabsch_proj.columns['groups']),
                        'observation_ids': list(kabsch_proj.columns['observation_ids']),
                        'unit_ids': list(kabsch_proj.columns['unit_ids']),
                        'exclusion_reasons': list(kabsch_proj.columns['exclusion_reasons']),
                    },
                    'definition': kabsch_def,
                    'estimate': {
                        'sampling_basis': 'independent',
                        'unit_of_independence': 'observation',
                        'group_order': ['WT', 'MUT'],
                    },
                    'contrasts': [{'left': 'WT', 'right': 'MUT', 'label': 'MUT_minus_WT', 'state': 'Compact'}],
                    'interval': {'method': 'wilson', 'coverage': 0.95},
                }

                unauth_resp = await client.post('/api/analyses/populations', json=pop_req, headers={'X-BMS-Principal': 'bob'})
                assert unauth_resp.status_code == 403

                pop_resp = await client.post('/api/analyses/populations', json=pop_req, headers={'X-BMS-Principal': 'alice'})
                assert pop_resp.status_code == 200, pop_resp.text
                pb = pop_resp.json()
                assert pb['status'] == 'completed', pb.get('error_message')
                run_id = pb['run_id']
                st_run_id = pb['stats_run']['run_id']
                assert pb['stats_run']['tool_id'] == STATE_OCCUPANCY_TOOL_ID
                assert st_run_id

                res = pb['result']
                assert res['returned_count'] == 12
                assert res['eligible_count'] == 10
                assert res['excluded_count'] == 2

                by_grp = {g['group']: g for g in res['groups']}
                wt_states = {s['state']: s for s in by_grp['WT']['states']}
                mut_states = {s['state']: s for s in by_grp['MUT']['states']}
                assert by_grp['WT']['reconciliation']['eligible_count'] == 5
                assert by_grp['WT']['reconciliation']['excluded_count'] == 1
                assert wt_states['Compact']['fraction'] == pytest.approx(3.0 / 5.0, abs=1e-12)
                assert wt_states['Extended']['fraction'] == pytest.approx(1.0 / 5.0, abs=1e-12)
                assert wt_states['Other']['fraction'] == pytest.approx(1.0 / 5.0, abs=1e-12)
                assert sum(s['fraction'] for s in wt_states.values()) == pytest.approx(1.0, abs=1e-12)

                w_lo, w_hi = _wilson_ci_oracle(3, 5)
                assert wt_states['Compact']['interval']['low'] == pytest.approx(w_lo, abs=1e-4)
                assert wt_states['Compact']['interval']['high'] == pytest.approx(w_hi, abs=1e-4)

                assert mut_states['Compact']['fraction'] == pytest.approx(1.0 / 5.0, abs=1e-12)
                assert mut_states['Extended']['fraction'] == pytest.approx(3.0 / 5.0, abs=1e-12)
                assert mut_states['Other']['fraction'] == pytest.approx(1.0 / 5.0, abs=1e-12)
                assert sum(s['fraction'] for s in mut_states.values()) == pytest.approx(1.0, abs=1e-12)

                ct = res['contrasts'][0]
                assert ct['difference'] == pytest.approx(-0.4, abs=1e-12)

                # Swapping contrast roles produces distinct run & negated [-U, -L] interval!
                swap_req = {
                    **pop_req,
                    'contrasts': [{'left': 'MUT', 'right': 'WT', 'label': 'WT_minus_MUT', 'state': 'Compact'}],
                }
                swap_resp = await client.post('/api/analyses/populations', json=swap_req, headers={'X-BMS-Principal': 'alice'})
                assert swap_resp.status_code == 200, swap_resp.text
                assert swap_resp.json()['run_id'] != run_id
                ct_swap = swap_resp.json()['result']['contrasts'][0]
                assert ct_swap['difference'] == pytest.approx(-ct['difference'], abs=1e-12)
                assert ct_swap['interval']['low'] == pytest.approx(-ct['interval']['high'], abs=1e-12)
                assert ct_swap['interval']['high'] == pytest.approx(-ct['interval']['low'], abs=1e-12)

                # -----------------------------------------------------------
                # Step 6B: Side-by-side MD + CM under common definition (no conflation!)
                # -----------------------------------------------------------
                md_cm_sources = [
                    {'source_kind': 'md_trajectory', 'job_id': md_job_id, 'group': 'MD_Replica0'},
                    {'source_kind': 'cm_ensemble', 'source_id': cm_req_id, 'request_id': cm_req_id, 'group': 'CM_BioEmu2'},
                ]
                md_cm_def = {
                    'observable': {'kind': 'stored_field', 'field': 'rmsd_to_intended_reference_angstrom', 'unit': 'angstrom'},
                    'event_mode': 'exclusive',
                    'state_rules': [
                        {'label': 'Native', 'lower': 0.0, 'upper': 2.0},
                        {'label': 'Shifted', 'lower': 2.0, 'upper': 10.0, 'lower_inclusive': False},
                    ],
                    'target_state': 'Native',
                }
                async with session_factory() as session:
                    mixed_proj = await project_population_observations(
                        session,
                        sources=md_cm_sources,
                        definition=md_cm_def,
                    )
                    assert mixed_proj.row_count == 15
                    assert mixed_proj.sampling_basis == 'unknown'
                    assert mixed_proj.unit_of_independence == 'unknown'
                    assert mixed_proj.preparation_vs_production['separated'] is True
                    assert 'mixed_sampling_regimes_kept_distinct' in mixed_proj.mapping_diagnostics['dependence_notes']

                md_cm_req = {
                    'sources': md_cm_sources,
                    'observations': {
                        'states': list(mixed_proj.columns['states']),
                        'groups': list(mixed_proj.columns['groups']),
                        'observation_ids': list(mixed_proj.columns['observation_ids']),
                        'unit_ids': list(mixed_proj.columns['unit_ids']),
                        'exclusion_reasons': list(mixed_proj.columns['exclusion_reasons']),
                    },
                    'definition': md_cm_def,
                    'estimate': {
                        'sampling_basis': 'unknown',
                        'unit_of_independence': 'unknown',
                        'group_order': ['MD_Replica0', 'CM_BioEmu2'],
                    },
                }
                md_cm_resp = await client.post('/api/analyses/populations', json=md_cm_req)
                assert md_cm_resp.status_code == 200, md_cm_resp.text
                md_cm_body = md_cm_resp.json()
                assert md_cm_body['status'] == 'completed', md_cm_body.get('error_message')
                md_cm_res = md_cm_body['result']
                assert md_cm_res['returned_count'] == 15
                assert md_cm_res['sampling_basis'] == 'unknown'
                assert md_cm_res['unit_of_independence'] == 'unknown'
                mc_grps = {g['group']: g for g in md_cm_res['groups']}
                assert mc_grps['MD_Replica0']['reconciliation']['eligible_count'] == 11
                assert mc_grps['CM_BioEmu2']['reconciliation']['eligible_count'] == 4
                md_native = next(s for s in mc_grps['MD_Replica0']['states'] if s['state'] == 'Native')
                cm_native = next(s for s in mc_grps['CM_BioEmu2']['states'] if s['state'] == 'Native')
                assert md_native['fraction'] == pytest.approx(0.0, abs=1e-12)
                assert cm_native['fraction'] == pytest.approx(0.5, abs=1e-12)

                # -----------------------------------------------------------
                # Step 7: Strict ZERO-WRITE GET /api/analyses/{run_id} & /export
                # -----------------------------------------------------------
                wal_path = Path(str(db_path) + '-wal')
                wal_before = wal_path.stat().st_size if wal_path.exists() else 0
                with _StrictSQLWriteCounter(engine) as sql_get, _DiskWriteCounter() as disk_get:
                    g_resp = await client.get(f'/api/analyses/{run_id}', headers={'X-BMS-Principal': 'alice'})
                    ej_resp = await client.get(f'/api/analyses/{run_id}/export?format=json', headers={'X-BMS-Principal': 'alice'})
                    ec_resp = await client.get(f'/api/analyses/{run_id}/export?format=csv', headers={'X-BMS-Principal': 'alice'})
                wal_after = wal_path.stat().st_size if wal_path.exists() else 0
                assert g_resp.status_code == 200 and ej_resp.status_code == 200 and ec_resp.status_code == 200
                assert sql_get.writes == 0, sql_get.stmts
                assert sql_get.commits == 0, sql_get.stmts
                assert disk_get.count == 0, disk_get.writes
                assert wal_after == wal_before
                gb = g_resp.json()
                assert gb['stale'] is False
                assert 'MUT_minus_WT' in ec_resp.text
                for art_val in (gb['artifacts'] or {}).values():
                    assert not Path(str(art_val)).is_absolute()

                # -----------------------------------------------------------
                # Step 8: R2.23 sensitivity preview (threshold move vs eligibility
                #         loss vs pure label rename == 0 delta)
                # -----------------------------------------------------------
                # Note: Restricted sources over POST /api/analytics/populations/definitions/preview
                # currently return HTTP 403 even for authorized principals due to BUG-4A-3 (see
                # test_r2_24_seam_bug_4a_3_definition_preview_forwards_principal_auth). Here we
                # exercise the HTTP preview endpoint on the unrestricted WT source and verify
                # full WT+MUT sensitivity (including unavailable reference) via Lane 2E directly.
                moved_def = copy.deepcopy(kabsch_def)
                moved_def['exploratory'] = True
                moved_def['state_rules'][0]['upper'] = 2.5
                moved_def['state_rules'][1]['lower'] = 2.5
                wt_only_sources = [pop_req['sources'][0]]
                sens_move_resp = await client.post(
                    '/api/analytics/populations/definitions/preview',
                    json={
                        'sources': wt_only_sources,
                        'definition': kabsch_def,
                        'alternate_definition': moved_def,
                    },
                )
                assert sens_move_resp.status_code == 200, sens_move_resp.text
                sm = sens_move_resp.json()['sensitivity']
                assert sm['schema_version'] == POPULATION_SENSITIVITY_SCHEMA
                assert sm['reused_measured_values'] is True
                assert sm['reclassified_count'] == 1
                assert sm['eligibility_delta'] == 0
                assert sm['lost_eligibility_count'] == 0
                assert sm['transition_matrix']['Extended']['Compact'] == 1

                # Pure label rename MUST produce reclassified_count == 0 and eligibility_delta == 0!
                renamed_def = copy.deepcopy(kabsch_def)
                renamed_def['other_label'] = 'Outside'
                renamed_def['state_rules'][0]['label'] = 'Tight'
                renamed_def['state_rules'][1]['label'] = 'Open'
                renamed_def['target_state'] = 'Tight'
                sens_rename_resp = await client.post(
                    '/api/analytics/populations/definitions/preview',
                    json={
                        'sources': wt_only_sources,
                        'definition': kabsch_def,
                        'alternate_definition': renamed_def,
                    },
                )
                assert sens_rename_resp.status_code == 200, sens_rename_resp.text
                sr = sens_rename_resp.json()['sensitivity']
                assert sr['is_pure_label_rename'] is True
                assert sr['reclassified_count'] == 0
                assert sr['eligibility_delta'] == 0
                assert sr['lost_eligibility_count'] == 0

                # Full WT+MUT threshold move & unavailable reference on MUT -> denominator loss!
                async with session_factory() as session:
                    base_p = await project_population_observations(
                        session,
                        sources=pop_req['sources'],
                        definition=kabsch_def,
                        current_user='alice',
                    )
                    moved_p = await project_population_observations(
                        session,
                        sources=pop_req['sources'],
                        definition=moved_def,
                        current_user='alice',
                    )
                    unavail_p = await project_population_observations(
                        session,
                        sources=[
                            pop_req['sources'][0],
                            {**pop_req['sources'][1], 'reference_unavailable': True, 'reference_unavailable_reason': 'missing_reference'},
                        ],
                        definition=kabsch_def,
                        current_user='alice',
                    )
                sens_both = compare_population_sensitivity(base_p, moved_p)
                assert sens_both['reclassified_count'] == 2
                assert sens_both['transition_matrix']['Extended']['Compact'] == 2
                assert sens_both['eligibility_delta'] == 0
                sens_loss = compare_population_sensitivity(base_p, unavail_p)
                assert sens_loss['reclassified_count'] == 0
                assert sens_loss['lost_eligibility_count'] == 5
                assert sens_loss['eligibility_delta'] == -5
                assert sens_loss['lost_by_reason'].get('missing_reference') == 5

                # -----------------------------------------------------------
                # Step 9: Mutate (stale) -> Revoke (403) -> Delete (removed_retained)
                #         -> Shutdown Stats Toolkit (offline cold read still 200!)
                # -----------------------------------------------------------
                extra_pdb = geom_dir / 'wt_extra.pdb'
                _write_ca_pdb(extra_pdb, [('A', i + 1, 'CA', c) for i, c in enumerate(core_ref)])
                async with session_factory() as session:
                    session.add(Design(id='wt_extra', job_id=wt_job_id, name='wt_extra', pdb_path=str(extra_pdb), plddt_overall=91.0))
                    await session.commit()
                with _StrictSQLWriteCounter(engine) as sql_st, _DiskWriteCounter() as disk_st:
                    g_stale = await client.get(f'/api/analyses/{run_id}', headers={'X-BMS-Principal': 'alice'})
                assert g_stale.status_code == 200
                assert g_stale.json()['stale'] is True
                by_src = {x['source_id']: x for x in g_stale.json()['summary']['source_freshness']['sources']}
                assert by_src[wt_job_id]['state'] == 'stale'
                assert by_src[mut_job_id]['state'] == 'current'
                assert sql_st.writes == 0 and sql_st.commits == 0 and disk_st.count == 0

                # 9b. Revoke alice access on MUT -> HTTP 403 fail-closed, ZERO leaked data, 0 writes.
                async with session_factory() as session:
                    jm = await session.get(Job, mut_job_id)
                    assert jm is not None
                    jm.provenance = {'revision': 'rev-1', 'visibility': 'restricted', 'access_control': {'allowed_principals': []}}
                    await session.commit()
                with _StrictSQLWriteCounter(engine) as sql_dn, _DiskWriteCounter() as disk_dn:
                    g_deny = await client.get(f'/api/analyses/{run_id}', headers={'X-BMS-Principal': 'alice'})
                    e_deny = await client.get(f'/api/analyses/{run_id}/export?format=csv', headers={'X-BMS-Principal': 'alice'})
                assert g_deny.status_code == 403
                assert e_deny.status_code == 403
                for secret in (st_run_id, 'MUT_minus_WT', 'result.json'):
                    assert secret not in g_deny.text
                    assert secret not in e_deny.text
                assert sql_dn.writes == 0 and sql_dn.commits == 0 and disk_dn.count == 0

                # 9c. Restore alice access & DELETE WT source -> removed_retained, still 200!
                async with session_factory() as session:
                    jm = await session.get(Job, mut_job_id)
                    assert jm is not None
                    jm.provenance = {'revision': 'rev-1', 'visibility': 'restricted', 'access_control': {'allowed_principals': ['alice']}}
                    jw = await session.get(Job, wt_job_id)
                    assert jw is not None
                    await session.delete(jw)
                    await session.commit()
                with _StrictSQLWriteCounter(engine) as sql_rm, _DiskWriteCounter() as disk_rm:
                    g_rem = await client.get(f'/api/analyses/{run_id}', headers={'X-BMS-Principal': 'alice'})
                assert g_rem.status_code == 200
                by_src_rem = {x['source_id']: x for x in g_rem.json()['summary']['source_freshness']['sources']}
                assert by_src_rem[wt_job_id]['state'] == 'removed_retained'
                assert by_src_rem[wt_job_id]['removed'] is True
                assert by_src_rem[mut_job_id]['state'] == 'current'
                assert sql_rm.writes == 0 and sql_rm.commits == 0 and disk_rm.count == 0

                # 9d. Shut down ephemeral Stats Toolkit ASGI server completely -> offline cold read!
                st_handle.stop()

        await engine.dispose()
        cold_engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
        cold_sf = async_sessionmaker(cold_engine, expire_on_commit=False)
        try:
            cold_app = _build_integrated_app(cold_sf, exp_session_factory)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cold_app), base_url='http://bms.test') as cold_client:
                with _StrictSQLWriteCounter(cold_engine) as sql_off, _DiskWriteCounter() as disk_off:
                    g_off = await cold_client.get(f'/api/analyses/{run_id}', headers={'X-BMS-Principal': 'alice'})
                    ec_off = await cold_client.get(f'/api/analyses/{run_id}/export?format=csv', headers={'X-BMS-Principal': 'alice'})
                    ej_off = await cold_client.get(f'/api/analyses/{run_id}/export?format=json', headers={'X-BMS-Principal': 'alice'})
                assert g_off.status_code == 200
                assert ec_off.status_code == 200
                assert ej_off.status_code == 200
                assert g_off.json()['status'] == 'completed'
                assert g_off.json()['result']['contrasts'][0]['difference'] == pytest.approx(-0.4, abs=1e-12)
                assert 'MUT_minus_WT' in ec_off.text
                assert sql_off.writes == 0 and sql_off.commits == 0 and disk_off.count == 0
        finally:
            await cold_engine.dispose()
    finally:
        await engine.dispose()
        await exp_engine.dispose()


# ===========================================================================
# JOURNEY 2: 12,500-row Parquet Scale, Coalescing, R1.13 Readback & Offline
# ===========================================================================


@pytest.mark.asyncio
async def test_r2_24_journey_2_scale_parquet_r113_readback_and_coalescing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_workspace_cache()
    _configure_isolated_roots(monkeypatch, tmp_path)

    db_path = tmp_path / 'journey2_scale.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        app = _build_integrated_app(session_factory)

        with _ephemeral_stats_toolkit_server(tmp_path) as st_handle:
            wire_spy = _WireRecordingTransport(httpx.HTTPTransport(uds=str(st_handle.uds)))

            def _live_client(**kwargs):
                return StatsToolkitClient(
                    base_url='http://stats-toolkit.local',
                    timeout=45.0,
                    transport=wire_spy,
                )

            monkeypatch.setattr(stats_toolkit_client, 'get_stats_toolkit_client', _live_client)

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://bms.test') as client:
                # -----------------------------------------------------------
                # Part 1: 12,500-row (>10,000) Parquet columnar analysis live
                # -----------------------------------------------------------
                n_rows = 12_500
                half = n_rows // 2
                lg_states: list[str | None] = []
                lg_groups: list[str] = []
                lg_obs_ids: list[str] = []
                lg_replicas: list[str] = []
                lg_segments: list[str] = []
                lg_times: list[float] = []
                lg_durations: list[float] = []
                lg_exclusions: list[str | None] = []
                lg_flags: list[list[str] | None] = []

                ora: dict[str, dict[str, float]] = {
                    'WT': {'elig': 0, 'excl': 0, 'open_cnt': 0, 'elig_dur': 0.0, 'excl_dur': 0.0, 'open_dur': 0.0},
                    'MUT': {'elig': 0, 'excl': 0, 'open_cnt': 0, 'elig_dur': 0.0, 'excl_dur': 0.0, 'open_dur': 0.0},
                }
                clocks: dict[tuple[str, int, str], float] = {}
                for idx in range(n_rows):
                    is_mut = idx >= half
                    grp = 'MUT' if is_mut else 'WT'
                    local = idx - half if is_mut else idx
                    rep_idx = local % 5
                    step = local // 5
                    seg = 'seg_0' if step < 625 else 'seg_1'
                    dur = 2.0 if (local % 25 == 0) else (1.0 if (local % 5 == 0) else 0.5)
                    ck = (grp, rep_idx, seg)
                    t_val = clocks.get(ck, 0.0)
                    clocks[ck] = t_val + dur
                    excl: str | None = 'qc_clash' if (local % 50 == 49) else None
                    if local % 25 == 24:
                        st: str | None = 'Unknown'
                    else:
                        thresh = 16 if is_mut else 9
                        st = 'open' if (local % 25) < thresh else 'closed'

                    lg_states.append(st)
                    lg_groups.append(grp)
                    lg_obs_ids.append(f'row_{idx}')
                    lg_replicas.append(f'rep_{rep_idx}')
                    lg_segments.append(seg)
                    lg_times.append(t_val)
                    lg_durations.append(dur)
                    lg_exclusions.append(excl)
                    lg_flags.append(['high_rmsf'] if local % 100 == 0 else None)

                    if excl is not None or st is None or st == 'Unknown':
                        ora[grp]['excl'] += 1
                        ora[grp]['excl_dur'] += dur
                    else:
                        ora[grp]['elig'] += 1
                        ora[grp]['elig_dur'] += dur
                        if st == 'open':
                            ora[grp]['open_cnt'] += 1
                            ora[grp]['open_dur'] += dur

                large_payload = {
                    'observations': {
                        'states': lg_states,
                        'groups': lg_groups,
                        'observation_ids': lg_obs_ids,
                        'replica_ids': lg_replicas,
                        'segment_ids': lg_segments,
                        'times': lg_times,
                        'durations': lg_durations,
                        'exclusion_reasons': lg_exclusions,
                        'additional_flags': lg_flags,
                    },
                    'definition': {
                        'event_mode': 'exclusive',
                        'categories': ['open', 'closed'],
                        'unknown_labels': ['Unknown'],
                        'target_state': 'open',
                    },
                    'estimate': {
                        'sampling_basis': 'time_series',
                        'unit_of_independence': 'replica',
                        'replica_aggregation': 'pooled_time',
                        'time_unit': 'ns',
                        'group_order': ['WT', 'MUT'],
                    },
                    'contrasts': [{'left': 'WT', 'right': 'MUT', 'label': 'MUT_minus_WT'}],
                    'interval': {'method': 'auto', 'coverage': 0.95, 'n_resamples': 200, 'seed': 19},
                }

                wire_before = len(wire_spy.records)
                resp_large = await client.post('/api/analyses/populations', json=large_payload)
                assert resp_large.status_code == 200, resp_large.text
                lb = resp_large.json()
                large_run_id = lb['run_id']
                assert lb['status'] == 'completed'
                assert lb['stats_run']['tool_id'] == STATE_OCCUPANCY_TOOL_ID
                transport_info = lb['result']['transport']
                assert transport_info['mode'] == 'parquet'
                assert transport_info['dataset_version_id']
                assert transport_info['request_bytes'] < 2048
                assert lb['result']['returned_count'] == n_rows

                new_wire = wire_spy.records[wire_before:]
                run_posts = [r for r in new_wire if r['method'] == 'POST' and r['path'].endswith('/runs')]
                assert len(run_posts) == 1, new_wire
                assert run_posts[0]['bytes'] < 2048, run_posts[0]
                assert any(r['method'] == 'POST' and '/datasets/import' in r['path'] for r in new_wire)

                lb_by_grp = {g['group']: g for g in lb['result']['groups']}
                for gname in ('WT', 'MUT'):
                    gres = lb_by_grp[gname]
                    assert gres['reconciliation']['eligible_count'] == int(ora[gname]['elig'])
                    assert gres['reconciliation']['excluded_count'] == int(ora[gname]['excl'])
                    assert gres['reconciliation']['eligible_duration'] == pytest.approx(ora[gname]['elig_dur'], rel=1e-12)
                    assert gres['reconciliation']['excluded_duration'] == pytest.approx(ora[gname]['excl_dur'], rel=1e-12)
                    st_open = next(s for s in gres['states'] if s['state'] == 'open')
                    exp_pooled = ora[gname]['open_dur'] / ora[gname]['elig_dur']
                    exp_frame = ora[gname]['open_cnt'] / ora[gname]['elig']
                    assert st_open['fraction'] == pytest.approx(exp_pooled, rel=1e-12)
                    assert st_open['pooled_time_fraction'] == pytest.approx(exp_pooled, rel=1e-12)
                    assert st_open['frame_fraction'] == pytest.approx(exp_frame, rel=1e-12)
                exp_diff = (ora['MUT']['open_dur'] / ora['MUT']['elig_dur']) - (
                    ora['WT']['open_dur'] / ora['WT']['elig_dur']
                )
                assert lb['result']['contrasts'][0]['difference'] == pytest.approx(exp_diff, rel=1e-12)

                with _StrictSQLWriteCounter(engine) as sql_lg, _DiskWriteCounter() as disk_lg:
                    g_lg = await client.get(f'/api/analyses/{large_run_id}')
                    e_lg = await client.get(f'/api/analyses/{large_run_id}/export?format=csv')
                assert g_lg.status_code == 200 and e_lg.status_code == 200
                assert g_lg.json()['result']['returned_count'] == n_rows
                assert sql_lg.writes == 0 and sql_lg.commits == 0 and disk_lg.count == 0

                # -----------------------------------------------------------
                # Part 2: Live concurrent duplicate POST coalescing (R2.14)
                # -----------------------------------------------------------
                ws_id = lb['stats_run']['workspace_id']
                st_client = _live_client()
                runs_before_coalesce = st_client.list_runs(workspace_id=ws_id, tool_id=STATE_OCCUPANCY_TOOL_ID)

                coalesce_payload = {
                    'observations': {
                        'states': ['open', 'open', 'open', 'closed', 'closed'] + ['open', 'closed', 'closed', 'closed', 'closed'],
                        'groups': ['WT'] * 5 + ['MUT'] * 5,
                        'observation_ids': [f'c_{i}' for i in range(10)],
                    },
                    'definition': {
                        'event_mode': 'exclusive',
                        'categories': ['open', 'closed'],
                        'target_state': 'open',
                    },
                    'estimate': {
                        'sampling_basis': 'independent',
                        'unit_of_independence': 'observation',
                        'group_order': ['WT', 'MUT'],
                    },
                    'contrasts': [{'left': 'WT', 'right': 'MUT', 'label': 'MUT_vs_WT'}],
                    'interval': {'method': 'wilson', 'coverage': 0.95},
                }
                resps = await asyncio.gather(*[
                    client.post('/api/analyses/populations', json=coalesce_payload)
                    for _ in range(4)
                ])
                assert all(r.status_code == 200 for r in resps), [r.text for r in resps]
                coalesced_run_ids = {r.json()['run_id'] for r in resps}
                coalesced_st_ids = {r.json()['stats_run']['run_id'] for r in resps}
                assert len(coalesced_run_ids) == 1
                assert len(coalesced_st_ids) == 1
                runs_after_coalesce = st_client.list_runs(workspace_id=ws_id, tool_id=STATE_OCCUPANCY_TOOL_ID)
                assert len(runs_after_coalesce) == len(runs_before_coalesce) + 1

                swapped_coalesce = {
                    **coalesce_payload,
                    'contrasts': [{'left': 'MUT', 'right': 'WT', 'label': 'WT_vs_MUT'}],
                }
                resp_diff_role = await client.post('/api/analyses/populations', json=swapped_coalesce)
                assert resp_diff_role.status_code == 200
                assert resp_diff_role.json()['run_id'] not in coalesced_run_ids

                # -----------------------------------------------------------
                # Part 3: R1.13 execution_readback (preview_intent vs
                #         execution_observation vs legacy_unknown; never live
                #         install, never stale bms-v2)
                # -----------------------------------------------------------
                upstream_1 = 'b3b5187eb624132aa8ab1593cad1dd4793c9d7d9'
                cpp_1 = 'f7a6a02f043b9c9359488ee9d84ba2dfc53c2b23'
                patches_1 = [
                    {'file': '0001-shared-sm120.patch', 'sha256': '1' * 64},
                    {'file': '0002-af3-fp8.patch', 'sha256': '2' * 64},
                ]
                receipt_1, rev_1 = _make_build_receipt(upstream=upstream_1, cpp=cpp_1, patches=patches_1)

                upstream_2 = '9999999999999999999999999999999999999999'
                cpp_2 = '8888888888888888888888888888888888888888'
                patches_2 = [{'file': '0001-live-switch.patch', 'sha256': 'a' * 64}]
                receipt_2, rev_2 = _make_build_receipt(upstream=upstream_2, cpp=cpp_2, patches=patches_2)
                tampered_receipt = copy.deepcopy(receipt_1)
                tampered_receipt['bms_patch_set_sha256'] = '0' * 64

                async with session_factory() as session:
                    session.add_all([
                        Job(
                            id='r113-preview',
                            name='Queued Protenix Preview',
                            model_id='protenix',
                            mode='predict',
                            status='queued',
                            params={
                                'model_version': 'protenix-v2',
                                'execution_plan_approval': {
                                    'colabfold_cuda_stage_decisions': [{
                                        'stage_id': 'protenix',
                                        'model_key': 'protenix',
                                        'backend': 'colabfold_cuda',
                                        'effective_variant': 'protenix_cf_af3',
                                        'fallback_reason': None,
                                    }]
                                },
                            },
                            provenance={},
                            created_at=datetime(2026, 12, 12, 1, 0, 0),
                        ),
                        Job(
                            id='r113-observed',
                            name='Completed Protenix Observed',
                            model_id='protenix',
                            mode='predict',
                            status='completed',
                            params={'model_version': 'protenix-v2'},
                            provenance={
                                'core_protein_candidate_publication': {
                                    'runtime_backend': 'colabfold_cuda',
                                    'producer_dialect': 'colabfold_cuda_af3_v1',
                                    'model_version': 'protenix-v2',
                                    'effective_variant': 'protenix_cf_af3',
                                    'implementation_revision': rev_1,
                                    'build_provenance': receipt_1,
                                }
                            },
                            created_at=datetime(2026, 12, 12, 2, 0, 0),
                        ),
                        Job(
                            id='r113-mixed',
                            name='Mixed RFD4 + Boltz2',
                            model_id='rfd4_proteina',
                            mode='design',
                            status='completed',
                            params={},
                            provenance={
                                'stage_receipts': [
                                    {
                                        'stage_id': 'rfd4_proteina',
                                        'model_key': 'rfd4_proteina',
                                        'runtime_backend': 'colabfold_cuda',
                                        'model_version': 'rfd4_proteina_v1',
                                        'effective_variant': 'rfd4p_default',
                                        'implementation_revision': rev_1,
                                        'build_provenance': receipt_1,
                                        'status': 'completed',
                                    },
                                    {
                                        'stage_id': 'refold',
                                        'model_key': 'boltz2',
                                        'runtime_backend': 'pytorch',
                                        'model_version': 'boltz2_2.2',
                                        'effective_variant': 'boltz2_pytorch',
                                        'fallback_reason': 'unsupported_ligand_or_template',
                                        'status': 'completed',
                                    },
                                ]
                            },
                            created_at=datetime(2026, 12, 12, 3, 0, 0),
                        ),
                        Job(
                            id='r113-legacy-empty',
                            name='Legacy Empty Provenance',
                            model_id='protenix',
                            mode='predict',
                            status='completed',
                            params={'use_colabfold_cuda_protenix': True},
                            provenance={},
                            created_at=datetime(2026, 12, 12, 3, 55, 0),
                        ),
                        Job(
                            id='r113-legacy-none',
                            name='Legacy Partial No Receipt',
                            model_id='protenix',
                            mode='predict',
                            status='completed',
                            params={'use_colabfold_cuda_protenix': True},
                            provenance={'core_protein_candidate_publication': {'runtime_backend': 'colabfold_cuda'}},
                            created_at=datetime(2026, 12, 12, 4, 0, 0),
                        ),
                        Job(
                            id='r113-legacy-stale-v2',
                            name='Legacy Stale bms-v2 Label',
                            model_id='protenix',
                            mode='predict',
                            status='completed',
                            params={},
                            provenance={
                                'core_protein_candidate_publication': {
                                    'runtime_backend': 'colabfold_cuda',
                                    'build_label': 'b3b5187e-bms-v2',
                                    'implementation_revision': 'b3b5187e-bms-v2',
                                    'build_provenance': tampered_receipt,
                                }
                            },
                            created_at=datetime(2026, 12, 12, 4, 5, 0),
                        ),
                    ])
                    await session.commit()

                # Switch live installed host receipt & policy constants to Build #2 BEFORE reading!
                live_receipt_path = tmp_path / 'LIVE_BUILD_2.json'
                live_receipt_path.write_text(json.dumps({**receipt_2, 'Version': 'b3b5187e-bms-v2'}), encoding='utf-8')
                monkeypatch.setenv('BMS_COLABFOLD_CUDA_BUILD_PROVENANCE_PATH', str(live_receipt_path))
                monkeypatch.setattr(cf_policy, 'COLABFOLD_CUDA_COMMIT', upstream_2, raising=False)
                monkeypatch.setattr(cf_policy, 'COLABFOLD_CUDA_PATCH_SET_SHA256', receipt_2['bms_patch_set_sha256'], raising=False)

                exists_calls = 0
                orig_exists = Path.exists

                def _counting_exists(self: Path) -> bool:
                    nonlocal exists_calls
                    exists_calls += 1
                    return orig_exists(self)

                with _StrictSQLWriteCounter(engine) as sql_rb:
                    monkeypatch.setattr(Path, 'exists', _counting_exists)
                    r_prev = await client.get('/api/jobs/r113-preview')
                    r_obs = await client.get('/api/jobs/r113-observed')
                    r_mix = await client.get('/api/jobs/r113-mixed')
                    r_leg0 = await client.get('/api/jobs/r113-legacy-empty')
                    r_leg1 = await client.get('/api/jobs/r113-legacy-none')
                    r_leg2 = await client.get('/api/jobs/r113-legacy-stale-v2')
                    monkeypatch.setattr(Path, 'exists', orig_exists)

                assert sql_rb.writes == 0 and sql_rb.commits == 0
                assert exists_calls == 0

                rb_prev = r_prev.json()['provenance']['execution_readback']
                assert rb_prev['schema'] == EXECUTION_READBACK_SCHEMA
                assert rb_prev['evidence_kind'] == 'preview_intent'
                assert rb_prev['is_preview'] is True
                assert rb_prev['implementation_revision'] is None
                assert rb_prev['build_receipt']['status'] == 'pending'

                rb_obs = r_obs.json()['provenance']['execution_readback']
                assert rb_obs['evidence_kind'] == 'execution_observation'
                assert rb_obs['is_preview'] is False
                assert rb_obs['implementation_revision'] == rev_1
                assert rb_obs['implementation_revision'] != rev_2
                assert 'bms-v2' not in json.dumps(rb_obs)
                assert rb_obs['model_version'] == 'protenix-v2'
                assert rb_obs['build_receipt']['status'] == 'verified'

                rb_mix = r_mix.json()['provenance']['execution_readback']
                assert rb_mix['evidence_kind'] == 'execution_observation'
                assert rb_mix['has_mixed_backends'] is True
                assert rb_mix['backends'] == ['colabfold_cuda', 'pytorch']
                by_stg = {s['stage_id']: s for s in rb_mix['stages']}
                assert by_stg['rfd4_proteina']['implementation_revision'] == rev_1
                assert by_stg['refold']['backend'] == 'pytorch'

                rb_leg0 = r_leg0.json()['provenance']['execution_readback']
                assert rb_leg0['evidence_kind'] == 'legacy_unknown'
                assert rb_leg0['implementation_revision'] == IMPLEMENTATION_REVISION_UNKNOWN
                assert rb_leg0['implementation_revision'] != rev_2
                assert 'bms-v2' not in json.dumps(rb_leg0)
                assert rb_leg0['build_receipt']['status'] == 'unknown'

                for leg_resp in (r_leg1, r_leg2):
                    rb_leg = leg_resp.json()['provenance']['execution_readback']
                    assert rb_leg['evidence_kind'] == 'partial_observation'
                    assert rb_leg['implementation_revision'] == IMPLEMENTATION_REVISION_UNKNOWN
                    assert rb_leg['implementation_revision'] != rev_2
                    assert 'bms-v2' not in str(rb_leg['implementation_revision'])
                    assert rb_leg['build_receipt']['status'] in {'unknown', 'unverified'}

                st_handle.stop()

        # Cold offline readback & export of 12,500-row Parquet run still returns 200 with 0 writes!
        await engine.dispose()
        cold_engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
        cold_sf = async_sessionmaker(cold_engine, expire_on_commit=False)
        try:
            cold_app = _build_integrated_app(cold_sf)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cold_app), base_url='http://bms.test') as cold_client:
                with _StrictSQLWriteCounter(cold_engine) as sql_off, _DiskWriteCounter() as disk_off:
                    g_off = await cold_client.get(f'/api/analyses/{large_run_id}')
                    e_off = await cold_client.get(f'/api/analyses/{large_run_id}/export?format=csv')
                assert g_off.status_code == 200 and e_off.status_code == 200
                assert g_off.json()['status'] == 'completed'
                assert g_off.json()['result']['returned_count'] == n_rows
                assert 'MUT_minus_WT' in e_off.text
                assert sql_off.writes == 0 and sql_off.commits == 0 and disk_off.count == 0

                # Brand-new uncached POST while Stats Toolkit is offline degrades honestly (never fabricates stats!).
                offline_new = await cold_client.post(
                    '/api/analyses/populations',
                    json={
                        'observations': {'states': ['open', 'closed'], 'groups': ['A', 'A']},
                        'definition': {'event_mode': 'exclusive', 'categories': ['open', 'closed']},
                        'estimate': {'sampling_basis': 'independent', 'unit_of_independence': 'observation'},
                    },
                )
                assert offline_new.status_code == 200
                off_body = offline_new.json()
                assert off_body['status'] == 'unavailable'
                assert off_body['reason'] == STATS_TOOLKIT_UNAVAILABLE_REASON
                assert off_body['result'] is None
        finally:
            await cold_engine.dispose()
    finally:
        await engine.dispose()


# ===========================================================================
# CROSS-LANE SEAM REGRESSION TESTS (UNCOVERED PRODUCTION BUGS BUG-4A-1..3)
# ===========================================================================
# Zero skips, zero xfails, zero weakened assertions. Each test reproduces a
# real cross-lane integration defect discovered during Wave 4 Lane 4A E2E
# verification and must turn GREEN once the corresponding production fix lands.


@pytest.mark.asyncio
async def test_r2_24_seam_bug_4a_1_cm_from_structure_accepts_candidate_ref(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    '''BUG-4A-1 (Lane 2C <-> 2D): POST /api/conformational-mapping/sources/from-structure
    must accept CandidateRef-bearing payloads emitted by deNovoContinuation.ts.

    Currently fails with HTTP 422 ("Choose candidate or legacy source identity, not both")
    because routers/conformational_mapping.py:1241-1249 passes candidate_ref alongside
    extracted job_id/document into StructureSourceRequest.
    '''
    dirs = _configure_isolated_roots(monkeypatch, tmp_path)
    db_path = tmp_path / 'seam_bug_4a_1.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        parent_id = 'rfd4-seam-4a1'
        async with session_factory() as session:
            _, arts, _ = await _seed_rfd4_parent(session, dirs['results'] / parent_id, job_id=parent_id)
            art_s7 = arts['seed7_sample0.cif']
        m2_candidate = {
            'kind': 'native_document',
            'job_id': parent_id,
            'artifact_id': art_s7.id,
            'target_state': 'complex',
            'model': 2,
        }
        app = _build_integrated_app(session_factory)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://bms.test') as client:
            bare_resp = await client.post(
                '/api/conformational-mapping/sources/from-structure',
                json={'candidate': m2_candidate},
            )
            resp = await client.post(
                '/api/conformational-mapping/sources/from-structure',
                json={
                    'source_structure': {
                        'kind': 'native_document',
                        'job_id': parent_id,
                        'artifact_id': art_s7.id,
                        'candidate': m2_candidate,
                        'document': {'artifact_id': art_s7.id, 'model': 2},
                        'model_number': 2,
                        'label': 'RFD4 MODEL 2 via CandidateRef',
                    }
                },
            )
        assert bare_resp.status_code == 201 and resp.status_code == 201, (
            f'BUG-4A-1 reproduced: bare=({bare_resp.status_code}, {bare_resp.text}) | '
            f'source_structure=({resp.status_code}, {resp.text})'
        )
        body = resp.json()
        assert body['source_job_id'] == parent_id
        assert body['source_artifact_id'] == art_s7.id
        assert body['model_number'] == 2
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_r2_24_seam_bug_4a_2_db_backed_population_live_toolkit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    '''BUG-4A-2 (Lane 2E <-> 2F <-> Stats Toolkit 2A2): DB-backed POST /api/analyses/populations
    (sources + definition without client observations) must succeed against a live
    Stats Toolkit server on BOTH inline (<=10k) and Parquet columnar (>10k / force_parquet) paths.

    Currently fails with live Stats Toolkit HTTP 422 ("event_mode 'exclusive' requires states
    without event_indicators") because populations_runner.py:1857-1863 and
    stats_toolkit_client.py:667-695 unconditionally attach event_indicators alongside states.
    '''
    clear_workspace_cache()
    dirs = _configure_isolated_roots(monkeypatch, tmp_path)
    db_path = tmp_path / 'seam_bug_4a_2.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        geom_dir = dirs['results'] / 'seam_4a2'
        geom_dir.mkdir(parents=True, exist_ok=True)
        core_ref = np.array([[0.0, 0.0, 0.0], [3.5, 0.2, 0.0], [1.1, 4.1, 0.3], [0.4, 1.3, 5.2]])
        loop_ref = np.array([[6.0, 2.0, 1.0], [7.2, 3.5, 2.4], [8.1, 1.2, 3.9]])
        ref_pdb = geom_dir / 'ref.pdb'
        _write_ca_pdb(ref_pdb, [('A', i + 1, 'CA', c) for i, c in enumerate(core_ref)] + [('A', i + 5, 'CA', c) for i, c in enumerate(loop_ref)])
        shift_dir = np.array([0.6, 0.8, 0.0])
        async with session_factory() as session:
            session.add_all([
                Job(id='seam-wt', name='WT', model_id='boltz2', mode='predict', status='completed', params={'num_samples': 3}, provenance={'revision': 'r1'}),
                Job(id='seam-mut', name='MUT', model_id='boltz2', mode='predict', status='completed', params={'num_samples': 3}, provenance={'revision': 'r1'}),
            ])
            for jid, shifts in (('seam-wt', [0.5, 1.0, 3.0]), ('seam-mut', [0.5, 3.0, 4.0])):
                for idx, sv in enumerate(shifts):
                    p = geom_dir / f'{jid}_{idx}.pdb'
                    _write_ca_pdb(p, [('A', i + 1, 'CA', c) for i, c in enumerate(core_ref)] + [('A', i + 5, 'CA', c + shift_dir * sv) for i, c in enumerate(loop_ref)])
                    session.add(Design(id=f'{jid}_{idx}', job_id=jid, name=f'{jid}_{idx}', pdb_path=str(p), plddt_overall=90.0))
            await session.commit()

        kabsch_def = {
            'observable': {
                'kind': 'rmsd',
                'unit': 'angstrom',
                'fit_selection': {'chain_id': 'A', 'residue_ranges': [[1, 4]], 'atom_names': ['CA']},
                'measure_selection': {'chain_id': 'A', 'residue_ranges': [[5, 7]], 'atom_names': ['CA']},
            },
            'reference_source': {'path': str(ref_pdb), 'role': 'intended_reference'},
            'event_mode': 'exclusive',
            'other_label': 'Other',
            'unknown_label': 'Unknown',
            'state_rules': [
                {'rule_id': 'r_compact', 'label': 'Compact', 'lower': 0.0, 'upper': 2.0},
                {'rule_id': 'r_extended', 'label': 'Extended', 'lower': 2.0, 'upper': 5.0, 'lower_inclusive': False},
            ],
            'target_state': 'Compact',
        }
        base_req = {
            'sources': [
                {'source_kind': 'structure_prediction', 'job_id': 'seam-wt', 'group': 'WT'},
                {'source_kind': 'structure_prediction', 'job_id': 'seam-mut', 'group': 'MUT'},
            ],
            'definition': kabsch_def,
            'estimate': {'sampling_basis': 'independent', 'unit_of_independence': 'observation', 'group_order': ['WT', 'MUT']},
            'contrasts': [{'left': 'WT', 'right': 'MUT', 'label': 'MUT_minus_WT', 'state': 'Compact'}],
        }

        app = _build_integrated_app(session_factory)
        with _ephemeral_stats_toolkit_server(tmp_path) as st_handle:
            wire_spy = _WireRecordingTransport(httpx.HTTPTransport(uds=str(st_handle.uds)))
            monkeypatch.setattr(
                stats_toolkit_client,
                'get_stats_toolkit_client',
                lambda **kw: StatsToolkitClient(base_url='http://stats-toolkit.local', timeout=30.0, transport=wire_spy),
            )
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://bms.test') as client:
                inline_resp = await client.post('/api/analyses/populations', json=base_req)
                inline_body = inline_resp.json()
                inline_err_wire = [r for r in wire_spy.records if r['status'] >= 400]

                wire_spy.records.clear()
                parquet_req = {**base_req, 'options': {'force_parquet': True}, 'force_refresh': True}
                parquet_resp = await client.post('/api/analyses/populations', json=parquet_req)
                parquet_body = parquet_resp.json()
                parquet_err_wire = [r for r in wire_spy.records if r['status'] >= 400]

        assert inline_body['status'] == 'completed' and parquet_body['status'] == 'completed', (
            f'BUG-4A-2 reproduced: inline_status={inline_body.get(chr(115)+chr(116)+chr(97)+chr(116)+chr(117)+chr(115))} '
            f'inline_wire_4xx={inline_err_wire} | '
            f'parquet_status={parquet_body.get(chr(115)+chr(116)+chr(97)+chr(116)+chr(117)+chr(115))} '
            f'parquet_wire_4xx={parquet_err_wire}'
        )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_r2_24_seam_bug_4a_3_definition_preview_forwards_principal_auth(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    '''BUG-4A-3 (Lane 2E HTTP Preview Route Auth): POST /api/analytics/populations/definitions/preview
    must extract X-BMS-Principal and forward current_user to project_population_observations().

    Currently fails with HTTP 403 for authorized principal `alice` because
    routers/analytics.py:1611,1630 hardcodes current_user=None.
    '''
    dirs = _configure_isolated_roots(monkeypatch, tmp_path)
    db_path = tmp_path / 'seam_bug_4a_3.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_path}')
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with session_factory() as session:
            session.add(
                Job(
                    id='seam-restricted-mut',
                    name='Restricted MUT',
                    model_id='boltz2',
                    mode='predict',
                    status='completed',
                    params={'num_samples': 2},
                    provenance={
                        'visibility': 'restricted',
                        'access_control': {'allowed_principals': ['alice']},
                    },
                )
            )
            session.add_all([
                Design(id='d0', job_id='seam-restricted-mut', name='d0', pdb_path=str(dirs['results'] / 'd0.pdb'), plddt_overall=85.0),
                Design(id='d1', job_id='seam-restricted-mut', name='d1', pdb_path=str(dirs['results'] / 'd1.pdb'), plddt_overall=65.0),
            ])
            await session.commit()

        preview_payload = {
            'sources': [{'source_kind': 'structure_prediction', 'job_id': 'seam-restricted-mut', 'group': 'MUT'}],
            'definition': {
                'observable': {'kind': 'stored_field', 'field': 'plddt_overall'},
                'event_mode': 'exclusive',
                'state_rules': [
                    {'label': 'High', 'lower': 80.0, 'upper': 100.0},
                    {'label': 'Low', 'lower': 0.0, 'upper': 80.0, 'upper_inclusive': False},
                ],
            },
        }
        app = _build_integrated_app(session_factory)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://bms.test') as client:
            bob_resp = await client.post(
                '/api/analytics/populations/definitions/preview',
                json=preview_payload,
                headers={'X-BMS-Principal': 'bob'},
            )
            alice_resp = await client.post(
                '/api/analytics/populations/definitions/preview',
                json=preview_payload,
                headers={'X-BMS-Principal': 'alice'},
            )
        assert bob_resp.status_code == 403
        assert alice_resp.status_code == 200, (
            f'BUG-4A-3 reproduced: authorized principal alice got status={alice_resp.status_code} body={alice_resp.text}'
        )
    finally:
        await engine.dispose()
