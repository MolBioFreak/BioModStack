import subprocess
import tarfile
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from component_runtime import SourceIdentity
from database import Base, ExecutionTarget, Job
from services import gpu_orchestrator as scheduler
from services import nextflow
from services.remote_execution import bundle


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ['git', *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _make_git_repo(tmp_path: Path) -> tuple[Path, tuple[str, str], tuple[str, str]]:
    repo = tmp_path / 'repo'
    repo.mkdir()
    _git(repo, 'init')
    _git(repo, 'config', 'user.email', 'fixture@example.invalid')
    _git(repo, 'config', 'user.name', 'Offline fixture')
    (repo / 'unrelated_ui.txt').write_text('v1')
    _git(repo, 'add', 'unrelated_ui.txt')
    _git(repo, 'commit', '-m', 'initial commit')
    rev1 = bundle.current_source_identity(repo)
    (repo / 'unrelated_ui.txt').write_text('v2')
    _git(repo, 'add', 'unrelated_ui.txt')
    _git(repo, 'commit', '-m', 'unrelated deploy while job queued')
    rev2 = bundle.current_source_identity(repo)
    assert rev1 != rev2
    return repo, rev1, rev2


async def _make_store(tmp_path: Path):
    db_file = tmp_path / 'queue.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_file}')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.utcnow()
    async with factory() as s:
        s.add(ExecutionTarget(
            id='vast:101',
            provider='vast',
            provider_instance_id='101',
            name='Vast 101',
            host='127.0.0.1',
            port=22,
            username='root',
            remote_root='/opt/biomodstack',
            host_key_sha256='f' * 64,
            state='ready',
            active=True,
            capabilities={'gpu_count': 1, 'gpu_vram_mb': 96000, 'cpu_count': 24, 'ram_bytes': 128 * 1024**3},
            provider_metadata={'inventory': {'status': 'complete', 'present': True, 'running': True, 'checked_at': now.isoformat()}},
            activated_at=now,
            last_seen_at=now,
        ))
        await s.commit()
    return engine, factory


def _telemetry_snapshot():
    return {
        'available': True,
        'gpus': [{'index': 0, 'uuid': 'GPU-0', 'memory_total_mb': 96000, 'memory_used_mb': 0, 'utilization': 0}],
        'memory_total_bytes': 128 * 1024**3,
        'memory_used_bytes': 4 * 1024**3,
        'cpu_count': 24,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize('target_id', ['vast:101', 'pool:any_remote'])
async def test_queued_remote_root_job_rebinds_source_on_claim_and_passes_compile_and_bundle(
    tmp_path, monkeypatch, target_id
):
    repo, old_src, new_src = _make_git_repo(tmp_path)
    engine, factory = await _make_store(tmp_path)
    try:
        monkeypatch.setattr(bundle, 'get_code_root', lambda: repo)
        orig_from_checkout = SourceIdentity.from_checkout.__func__
        monkeypatch.setattr(SourceIdentity, 'from_checkout', classmethod(lambda cls, _root: orig_from_checkout(cls, repo)))
        monkeypatch.setattr(nextflow, 'resolve_nextflow_executable', lambda: 'nextflow')
        monkeypatch.setattr('services.gpu_config.read_scheduler_config', lambda: {})
        for name, path in [
            ('get_data_root', tmp_path / 'data'),
            ('get_results_dir', tmp_path / 'results'),
            ('get_container_dir', tmp_path / 'containers'),
            ('get_weights_root', tmp_path / 'weights'),
        ]:
            path.mkdir(parents=True, exist_ok=True)
            monkeypatch.setattr(bundle, name, lambda p=path: p)

        out_dir = tmp_path / 'results' / 'job-rebind'
        async with factory() as s:
            s.add(Job(
                id='job-rebind',
                name='job-rebind',
                model_id='protenix',
                mode='predict',
                params={'sequence': 'ACDEFG', 'protenix_use_msa': False},
                output_dir=str(out_dir),
                status='queued',
                queue_status='queued',
                paused=False,
                vram_estimate_mb=12000,
                execution_target_id=target_id,
                execution_source_revision=old_src[0],
                execution_source_tree=old_src[1],
                provenance={'launch_context_id': 'lc-1'},
            ))
            await s.commit()

        async with factory() as s:
            job = await s.get(Job, 'job-rebind')
            claimed = await scheduler._claim_remote_job(
                s,
                job,
                gpu_id=0,
                vram_estimate_mb=12000,
                admission_snapshot={'telemetry': _telemetry_snapshot()},
                target_id_override='vast:101' if target_id.startswith('pool:') else None,
            )
            assert claimed is not None

        async with factory() as s:
            job = await s.get(Job, 'job-rebind')
            target = await s.get(ExecutionTarget, 'vast:101')
            assert (job.execution_source_revision, job.execution_source_tree) == new_src
            assert job.execution_target_id == 'vast:101'
            assert job.queue_status == 'preparing'
            assert job.remote_state == 'preparing'
            assert job.provenance['submitted_execution_source'] == {
                'revision': old_src[0], 'tree': old_src[1],
            }
            assert job.provenance['queued_source_rebind'] == {
                'from_revision': old_src[0], 'from_tree': old_src[1],
                'to_revision': new_src[0], 'to_tree': new_src[1],
            }

            # Must pass BOTH real compiler and real remote bundle source fences.
            invocation = nextflow.compile_job_nextflow_invocation(job, dict(job.params), job.output_dir)
            assert invocation.source_identity == SourceIdentity(*new_src)
            invocation.materialize_inputs(Path(job.output_dir))

            class ArchiveBoundaryReached(Exception):
                pass

            def stop_after_archive(model_id, mode, command, *, native_invocation):
                assert native_invocation is invocation
                raise ArchiveBoundaryReached()

            monkeypatch.setattr(bundle, 'compile_remote_dependencies', stop_after_archive)
            with pytest.raises(ArchiveBoundaryReached):
                bundle.prepare_remote_bundle(
                    job=job,
                    target=target,
                    command=list(invocation.command),
                    native_invocation=invocation,
                )
            archives = list((tmp_path / 'data' / 'remote-execution' / 'staging').glob('*/source/.bms-source.tar.gz'))
            assert len(archives) == 1
            with tarfile.open(archives[0]) as arc:
                assert arc.extractfile('unrelated_ui.txt').read() == b'v2'
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_dirty_checkout_defers_remote_claim_without_failing_job(tmp_path, monkeypatch):
    repo, old_src, _ = _make_git_repo(tmp_path)
    (repo / 'unrelated_ui.txt').write_text('dirty uncommitted edit')
    engine, factory = await _make_store(tmp_path)
    try:
        monkeypatch.setattr(bundle, 'get_code_root', lambda: repo)
        async with factory() as s:
            s.add(Job(
                id='job-dirty',
                name='job-dirty',
                model_id='protenix',
                mode='predict',
                params={'sequence': 'ACDEFG'},
                output_dir=str(tmp_path / 'out-dirty'),
                status='queued',
                queue_status='queued',
                paused=False,
                vram_estimate_mb=12000,
                execution_target_id='vast:101',
                execution_source_revision=old_src[0],
                execution_source_tree=old_src[1],
            ))
            await s.commit()

        async with factory() as s:
            job = await s.get(Job, 'job-dirty')
            claimed = await scheduler._claim_remote_job(
                s,
                job,
                gpu_id=0,
                vram_estimate_mb=12000,
                admission_snapshot={'telemetry': _telemetry_snapshot()},
            )
            assert claimed is None

        async with factory() as s:
            job = await s.get(Job, 'job-dirty')
            assert job.status == 'queued'
            assert job.queue_status == 'queued'
            assert (job.execution_source_revision, job.execution_source_tree) == old_src
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_protected_jobs_retain_pinned_source_identity(tmp_path, monkeypatch):
    repo, old_src, _ = _make_git_repo(tmp_path)
    engine, factory = await _make_store(tmp_path)
    cases = [
        ('child_job', {'parent_job_id': 'parent-1'}),
        ('ont_retained_resume', {'model_id': 'nanopore', 'params': {'resume_work_dir': '/work/old'}}),
        ('legacy_resume_source_dir', {'params': {'resume_source_dir': '/results/old'}}),
        ('legacy_resume_from_job', {'params': {'resume_from_job_id': 'prev-1'}}),
        ('mutation_expansion_trigger', {'params': {'mutation_seed_refinement_trigger': True}}),
        ('component_retry', {'provenance': {'component_retry': {'operation_id': 'op-1'}}}),
        ('checkpoint_resume', {'provenance': {'component_checkpoint_resume': {'checkpoint_id': 'cp-1'}}}),
        ('md_resume', {'provenance': {'component_md_resume': {'stage': 'equil'}}}),
        ('declared_expansion_prov', {'provenance': {'declared_job_expansion': {'coordinator_id': 'job-1'}}}),
        ('declared_expansion_approval', {'provenance': {'execution_plan_approval': {'declared_expansions': [{'child_model': 'antibody'}]}}}),
        ('md_reorchestrated', {'provenance': {'reorchestrated_from_job_id': 'old-md'}}),
        ('existing_receipt', {'provenance': {'remote_execution_receipt': {'attempt_id': 'att-1'}}}),
    ]
    try:
        monkeypatch.setattr(bundle, 'get_code_root', lambda: repo)
        for label, overrides in cases:
            job_fields = dict(
                id=f'job-{label}',
                name=f'job-{label}',
                model_id='protenix',
                mode='predict',
                params={'sequence': 'ACDEFG'},
                output_dir=str(tmp_path / f'out-{label}'),
                status='queued',
                queue_status='queued',
                paused=False,
                vram_estimate_mb=1000,
                execution_target_id='vast:101',
                execution_source_revision=old_src[0],
                execution_source_tree=old_src[1],
                provenance={},
            )
            job_fields.update(overrides)
            async with factory() as s:
                s.add(Job(**job_fields))
                await s.commit()

            async with factory() as s:
                job = await s.get(Job, f'job-{label}')
                assert scheduler._can_rebind_queued_remote_source(job) is False, label
                claimed = await scheduler._claim_remote_job(
                    s,
                    job,
                    gpu_id=0,
                    vram_estimate_mb=1000,
                    admission_snapshot={'telemetry': _telemetry_snapshot()},
                )
                assert claimed is not None, label

            async with factory() as s:
                job = await s.get(Job, f'job-{label}')
                assert (job.execution_source_revision, job.execution_source_tree) == old_src, label
                assert 'queued_source_rebind' not in (job.provenance or {}), label
                await s.delete(job)
                await s.execute(update(ExecutionTarget).where(ExecutionTarget.id == 'vast:101').values(leased_job_id=None, lease_acquired_at=None))
                await s.commit()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_cas_rejects_concurrent_source_or_attempt_mutation_during_rebind(tmp_path, monkeypatch):
    repo, old_src, new_src = _make_git_repo(tmp_path)
    engine, factory = await _make_store(tmp_path)
    try:
        monkeypatch.setattr(bundle, 'get_code_root', lambda: repo)
        async with factory() as s:
            s.add(Job(
                id='job-race',
                name='job-race',
                model_id='protenix',
                mode='predict',
                params={'sequence': 'ACDEFG'},
                output_dir=str(tmp_path / 'out-race'),
                status='queued',
                queue_status='queued',
                paused=False,
                vram_estimate_mb=12000,
                execution_target_id='vast:101',
                execution_source_revision=old_src[0],
                execution_source_tree=old_src[1],
            ))
            await s.commit()

        async with factory() as s:
            stale_job = await s.get(Job, 'job-race')
            async with factory() as w:
                await w.execute(update(Job).where(Job.id == 'job-race').values(remote_attempt_id='att-other'))
                await w.commit()
            claimed = await scheduler._claim_remote_job(
                s,
                stale_job,
                gpu_id=0,
                vram_estimate_mb=12000,
                admission_snapshot={'telemetry': _telemetry_snapshot()},
            )
            assert claimed is None

        async with factory() as s:
            job = await s.get(Job, 'job-race')
            assert (job.execution_source_revision, job.execution_source_tree) == old_src
            assert job.remote_attempt_id == 'att-other'
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_pool_any_worker_local_overflow_clears_stale_remote_source_pin(tmp_path, monkeypatch):
    repo, old_src, new_src = _make_git_repo(tmp_path)
    engine, factory = await _make_store(tmp_path)
    try:
        orig_from_checkout = SourceIdentity.from_checkout.__func__
        monkeypatch.setattr(SourceIdentity, 'from_checkout', classmethod(lambda cls, _root: orig_from_checkout(cls, repo)))
        monkeypatch.setattr(nextflow, 'resolve_nextflow_executable', lambda: 'nextflow')
        monkeypatch.setattr('services.gpu_config.read_scheduler_config', lambda: {})
        async with factory() as s:
            s.add(Job(
                id='job-overflow',
                name='job-overflow',
                model_id='protenix',
                mode='predict',
                params={'sequence': 'ACDEFG', 'protenix_use_msa': False},
                output_dir=str(tmp_path / 'out-overflow'),
                status='queued',
                queue_status='queued',
                paused=False,
                vram_estimate_mb=12000,
                execution_target_id='pool:any_worker',
                execution_source_revision=old_src[0],
                execution_source_tree=old_src[1],
                provenance={},
            ))
            await s.commit()

        async with factory() as s:
            job = await s.get(Job, 'job-overflow')
            claimed = await scheduler._claim_local_job(s, job, 0, 12000, dict(job.params, gpu_id=0))
            assert claimed is not None
            await s.commit()

        async with factory() as s:
            job = await s.get(Job, 'job-overflow')
            assert job.execution_target_id is None
            assert job.execution_source_revision is None
            assert job.execution_source_tree is None
            assert job.provenance['submitted_execution_source'] == {
                'revision': old_src[0], 'tree': old_src[1],
            }
            invocation = nextflow.compile_job_nextflow_invocation(job, dict(job.params), job.output_dir)
            assert invocation.source_identity == SourceIdentity(*new_src)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_process_cycle_caches_source_identity_once_per_cycle(tmp_path, monkeypatch):
    repo, old_src, new_src = _make_git_repo(tmp_path)
    engine, factory = await _make_store(tmp_path)
    try:
        calls = []
        def fake_source_identity(root=None):
            calls.append(root)
            return new_src

        monkeypatch.setattr(bundle, 'current_source_identity', fake_source_identity)
        monkeypatch.setattr(scheduler, 'read_scheduler_config', lambda: {'global': {'enabled': True}})
        from services.remote_execution import targets as target_service
        async def fake_telemetry(target):
            return _telemetry_snapshot()
        monkeypatch.setattr(target_service, 'remote_target_telemetry', fake_telemetry)

        async with factory() as s:
            for idx in range(3):
                s.add(Job(
                    id=f'batch-{idx}',
                    name=f'batch-{idx}',
                    model_id='protenix',
                    mode='predict',
                    params={'sequence': 'ACDEFG'},
                    output_dir=str(tmp_path / f'out-batch-{idx}'),
                    status='queued',
                    queue_status='queued',
                    paused=False,
                    vram_estimate_mb=12000,
                    execution_target_id='pool:any_remote',
                    execution_source_revision=old_src[0],
                    execution_source_tree=old_src[1],
                    provenance={},
                ))
            await s.commit()

        launched = []
        async def fake_launch(**kwargs):
            launched.append(kwargs['job_id'])

        orch = scheduler.GPUOrchestrator(factory, lambda: [], fake_launch)
        await orch._process_cycle()
        assert len(calls) == 1
        assert sorted(launched) == ['batch-0', 'batch-1', 'batch-2']
        async with factory() as s:
            rows = (await s.scalars(select(Job).order_by(Job.id))).all()
            assert all((r.execution_source_revision, r.execution_source_tree) == new_src for r in rows)
    finally:
        await engine.dispose()
