"""Mounted active log route with real bounded reader; SSH only is doubled."""
import json
import os
import shlex
import subprocess
import sys

import pytest
import pytest_asyncio

from database import ExecutionTarget, Job
from services.remote_execution import executor as ex, transport
from services.remote_execution.contracts import RemoteAttemptStatus
from services.remote_execution.transport import CommandResult, RemoteTransportError
from tools import bms_remote_log_reader as reader
from _remote_fixtures import mounted, store


@pytest_asyncio.fixture
async def active(store, tmp_path, monkeypatch):
    from tools import bms_remote_worker as worker
    child = subprocess.Popen(
        [sys.executable, '-c', 'import sys; sys.stdin.read()'],
        stdin=subprocess.PIPE,
        env={**os.environ, 'SERVICE_TOKEN': 'envelope-value', 'API_KEY': 'secret-file-value',
             'INHERITED_PASSWORD': 'inherited-value'},
    )
    root = tmp_path / 'remote'
    attempt = root / 'attempts' / 'attempt'
    attempt.mkdir(parents=True)
    status = RemoteAttemptStatus(
        job_id='job', attempt_id='attempt', state='running', generation=1,
        diagnostic_offsets={}, boot_id=worker.boot_id(), continuation_lease_id='continuation',
        workflow_pid=child.pid, workflow_start_ticks=worker.process_start_ticks(child.pid),
        plan_sha256='d' * 64, native_output_directory=str(attempt / 'results' / 'continued'),
    )
    (attempt / 'status.json').write_text(status.model_dump_json())
    (attempt / 'execution-envelope.json').write_text(json.dumps(dict(
        job_id='job', attempt_id='attempt', working_directory=str(attempt), environment={})))
    (attempt / 'nextflow.log').write_text('old\nactive nextflow\n')
    (attempt / 'supervisor.log').write_text('active supervisor\n')
    async with store() as s:
        target = await s.get(ExecutionTarget, 'target')
        target.host, target.port, target.username, target.remote_root = 'worker.invalid', 22, 'user', str(root)
        job = await s.get(Job, 'job')
        job.provenance = {'remote_execution_receipt': dict(
            attempt_id='attempt', execution_target_id='target', provider_instance_id='1',
            ssh_host=target.host, ssh_port=22, ssh_username='user', remote_root=str(root),
            remote_attempt_dir=str(attempt), state='running', generation=1, boot_id=worker.boot_id(),
            continuation_lease_id='continuation')}
        await s.commit()
    calls = []

    async def rpc(connection, argv, **kwargs):
        calls.append(argv)
        assert kwargs['timeout'] == 30
        assert connection.host == 'worker.invalid'
        if argv[-3] == 'status':
            assert argv[1:3] == ['-Xbms_no_activity', '-B']
            return CommandResult(0, (attempt / 'status.json').read_text(), '')
        assert argv[1:3] == ['-B', '-c'], 'log reads must not prepare/start/collect/cancel'
        result = subprocess.run([sys.executable, *argv[1:]], capture_output=True, text=True, timeout=10)
        if result.returncode:
            raise RemoteTransportError(result.stderr)
        return CommandResult(result.returncode, result.stdout, result.stderr)

    monkeypatch.setattr(ex, 'run_remote', rpc)
    try:
        yield attempt, status, calls, rpc
    finally:
        child.stdin.close()
        child.wait(timeout=10)


def native_files(attempt, status):
    native = attempt / 'native'
    native.mkdir()
    (attempt / 'execution-envelope.json').write_text(json.dumps(dict(
        job_id='job', attempt_id='attempt', working_directory=str(native),
        environment={'SERVICE_TOKEN': 'envelope-value'})))
    (attempt / 'secret-env.json').write_text(json.dumps({'API_KEY': 'secret-file-value'}))
    (attempt / 'secret-env.json').chmod(0o600)
    for name in ('nextflow.log', 'supervisor.log'):
        (attempt / name).write_text('')
    (native / '.nextflow.log').write_text('native Nextflow launch\n')
    (native / 'component-root.log').write_text('component launch failure\n')
    return native, {key: getattr(status, key) for key in reader.IDENTITY_FIELDS}


@pytest.mark.asyncio
async def test_active_logs_use_governed_observation_not_terminal_authority(store, active, monkeypatch):
    _, _, calls, _ = active
    async with store() as s:
        job = await s.get(Job, 'job')
        original = (job.status, job.remote_state, job.provenance)
    monkeypatch.setattr(ex, 'retained_result_view', lambda *_, **__: pytest.fail('must not ask terminal authority'))
    async with mounted(store) as client:
        response = await client.get('/api/jobs/job/logs?tail=1')
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['nextflow_log'] == 'active nextflow'
    assert data['command_log'] == 'active supervisor'
    assert data['nextflow_log_source'] == 'remote_live'
    assert data['remote_attempt_identity']['generation'] == 1
    assert data['exit_code'] is None and 'remote_read_error' not in data
    assert len(calls) == 2
    async with store() as s:
        job = await s.get(Job, 'job')
        assert (job.status, job.remote_state, job.provenance) == original


@pytest.mark.asyncio
async def test_real_component_logs_reach_route_redacted(store, active):
    attempt, status, _, _ = active
    native, _ = native_files(attempt, status)
    (attempt / 'secret-env.json').unlink()
    before = (attempt / 'status.json').read_bytes()
    with (native / 'component-root.log').open('a') as log:
        log.write('SERVICE_PASSWORD=assignment-value\nhttps://user:url-value@host/path\n'
                  'bare envelope-value and secret-file-value and inherited-value\n')
    async with mounted(store) as client:
        response = await client.get('/api/jobs/job/logs')
    assert response.status_code == 200
    data = response.json()
    assert data['nextflow_log'] == 'native Nextflow launch'
    assert 'component launch failure' in data['command_log']
    assert data['nextflow_log_source'] == 'remote_live'
    for secret in ('assignment-value', 'url-value', 'envelope-value', 'secret-file-value', 'inherited-value'):
        assert secret not in response.text
    assert '[REDACTED]' in data['command_log']
    assert (attempt / 'status.json').read_bytes() == before


@pytest.mark.asyncio
@pytest.mark.parametrize('timing', ['before', 'during'])
async def test_worker_generation_mismatch_rejected(store, active, monkeypatch, timing):
    attempt, status, calls, rpc = active
    if timing == 'before':
        (attempt / 'status.json').write_text(status.model_copy(update={'generation': 2}).model_dump_json())
    else:
        async def racing(connection, argv, **kwargs):
            if argv[1:3] == ['-B', '-c']:
                (attempt / 'status.json').write_text(status.model_copy(update={'generation': 2}).model_dump_json())
            return await rpc(connection, argv, **kwargs)
        monkeypatch.setattr(ex, 'run_remote', racing)
    async with mounted(store) as client:
        data = (await client.get('/api/jobs/job/logs')).json()
    assert data['remote_read_error']
    assert data['nextflow_log'] is None and data['command_log'] is None
    if timing == 'before':
        assert len(calls) == 1


@pytest.mark.asyncio
async def test_pending_and_missing_jobs_do_not_contact_worker(store, active):
    _, _, calls, _ = active
    async with store() as s:
        job = await s.get(Job, 'job')
        job.remote_state = 'staging'
        job.remote_attempt_id = None
        await s.commit()
    async with mounted(store) as client:
        pending = (await client.get('/api/jobs/job/logs')).json()
        missing = await client.get('/api/jobs/missing/logs')
    assert pending['nextflow_log_source'] == 'remote_pending'
    assert pending['remote_read_error']
    assert pending['nextflow_log'] is None and pending['command_log'] is None
    assert missing.status_code == 404
    assert not calls


@pytest.mark.asyncio
async def test_live_log_bounds_and_missing_optional_log(store, active):
    attempt, _, _, _ = active
    (attempt / 'nextflow.log').write_text('line\n' * 10000)
    (attempt / 'supervisor.log').unlink()
    async with mounted(store) as client:
        bounded = (await client.get('/api/jobs/job/logs', params={'tail': 2})).json()
        clamped = (await client.get('/api/jobs/job/logs', params={'tail': 999999})).json()
    assert len(bounded['nextflow_log'].splitlines()) == 2
    assert bounded['command_log'] is None
    assert len(clamped['nextflow_log'].splitlines()) == 5000
    (attempt / 'nextflow.log').write_bytes(b'x' * (2 * reader.MAX_LOG_BYTES))
    async with mounted(store) as client:
        capped = (await client.get('/api/jobs/job/logs')).json()
    assert len(capped['nextflow_log']) == reader.MAX_LOG_BYTES


@pytest.mark.asyncio
@pytest.mark.parametrize('member', ['nextflow.log', 'ancestor'])
async def test_no_follow_reader_rejects_symlinks(store, active, tmp_path, member):
    attempt, _, _, _ = active
    if member == 'ancestor':
        real = attempt.with_name('real')
        attempt.rename(real)
        attempt.symlink_to(real, target_is_directory=True)
    else:
        outside = tmp_path / 'outside'
        outside.write_text('private unrelated log')
        (attempt / member).unlink()
        (attempt / member).symlink_to(outside)
    async with mounted(store) as client:
        data = (await client.get('/api/jobs/job/logs')).json()
    assert data['remote_read_error']
    assert data['nextflow_log'] is None and data['command_log'] is None
    assert 'private unrelated log' not in str(data)


@pytest.mark.asyncio
async def test_live_logs_keep_strict_ssh_and_pinned_runtime(store, active, monkeypatch, tmp_path):
    _, _, calls, rpc = active
    binding = {'paths': {'python': '/pinned/python', 'runner': '/pinned/worker.py'}}
    async with store() as s:
        job = await s.get(Job, 'job')
        job.provenance = {'remote_execution_receipt': dict(
            job.provenance['remote_execution_receipt'], critical_runtime_binding=binding)}
        target = await s.get(ExecutionTarget, 'target')
        connection, _ = ex._connection_for_attempt(target, job)
        await s.commit()
    monkeypatch.setattr(transport, 'private_key_path', lambda: tmp_path / 'test-key')
    monkeypatch.setattr(transport, 'known_hosts_path', lambda: tmp_path / 'test-known-hosts')

    async def ssh(argv, **kwargs):
        assert argv[0] == 'ssh'
        assert 'StrictHostKeyChecking=yes' in argv and 'BatchMode=yes' in argv
        assert f'UserKnownHostsFile={tmp_path / "test-known-hosts"}' in argv
        assert argv[-2] == 'user@worker.invalid'
        remote = shlex.split(argv[-1])
        assert remote[0] == '/pinned/python'
        return await rpc(connection, remote, **kwargs)

    monkeypatch.setattr(transport, '_run', ssh)
    monkeypatch.setattr(ex, 'run_remote', transport.run_remote)
    async with mounted(store) as client:
        data = (await client.get('/api/jobs/job/logs')).json()
    assert data['nextflow_log'] == 'old\nactive nextflow', data
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_appending_during_read_is_allowed(active, monkeypatch):
    attempt, status, _, _ = active
    native, identity = native_files(attempt, status)
    original = reader.os.open

    def racing(path, flags, *args, **kwargs):
        if path == 'component-root.log':
            with (native / '.nextflow.log').open('a') as log:
                log.write('later append\n')
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(reader.os, 'open', racing)
    assert reader.read_logs(str(attempt), identity, 200)['command_log'] == 'component launch failure'


def test_remote_attempt_status_accepts_staging_state():
    status = RemoteAttemptStatus(job_id='job', attempt_id='attempt', state='staging')
    assert status.state == 'staging'


@pytest.mark.asyncio
@pytest.mark.parametrize(('job_status', 'remote_state'), [
    ('failed', 'staging'),
    ('failed', 'launch_failed'),
    ('cancelled', 'staging'),
])
async def test_logs_route_handles_staging_receipt_without_pydantic_validation_error(
    store, active, job_status, remote_state,
):
    async with store() as s:
        job = await s.get(Job, 'job')
        job.status = job_status
        job.queue_status = job_status
        job.remote_state = remote_state
        receipt = dict(job.provenance['remote_execution_receipt'])
        receipt['state'] = 'staging'
        job.provenance = {'remote_execution_receipt': receipt}
        await s.commit()
    async with mounted(store) as client:
        response = await client.get('/api/jobs/job/logs')
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['nextflow_log'] is None
    assert data['remote_read_error']
    assert 'validation error' not in data['remote_read_error'].lower()
    assert 'input should be' not in data['remote_read_error'].lower()
    assert 'literal_error' not in data['remote_read_error'].lower()


@pytest.mark.asyncio
async def test_logs_route_handles_launch_failed_without_attempt_or_receipt(store, active):
    async with store() as s:
        job = await s.get(Job, 'job')
        job.status = 'failed'
        job.queue_status = 'failed'
        job.remote_state = 'launch_failed'
        job.remote_attempt_id = None
        job.error_message = 'canonical conformational-mapping launch parameters fail closed: test'
        job.provenance = {}
        await s.commit()
    async with mounted(store) as client:
        response = await client.get('/api/jobs/job/logs')
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['nextflow_log'] is None
    assert data['remote_read_error'] == 'Retained terminal control authority is unavailable'
    assert data['parsed_error'] == 'canonical conformational-mapping launch parameters fail closed: test'


@pytest.mark.asyncio
@pytest.mark.parametrize('fallback_member', [
    'component-root.log',
    '_remote/component-root.log',
    '_remote/nextflow-internal.log',
])
async def test_returned_component_logs_fallback_when_nextflow_log_empty(
    store, tmp_path, monkeypatch, fallback_member,
):
    from pathlib import Path
    from types import SimpleNamespace

    archive_root = tmp_path / 'archive'
    (archive_root / '_remote').mkdir(parents=True)
    (archive_root / '_remote' / 'nextflow.log').write_text('', encoding='utf-8')
    (archive_root / '_remote' / 'supervisor.log').write_text('', encoding='utf-8')
    target_file = archive_root / fallback_member
    target_file.parent.mkdir(parents=True, exist_ok=True)
    trace = (
        'ERROR ~ Error executing process > \'PrepareProtenixExecution\'\n'
        'Caused by:\n'
        '  Process `PrepareProtenixExecution` terminated with an error exit status (1)\n'
    )
    target_file.write_text(trace, encoding='utf-8')

    artifacts = [
        SimpleNamespace(relative_path='_remote/nextflow.log'),
        SimpleNamespace(relative_path='_remote/supervisor.log'),
        SimpleNamespace(relative_path=fallback_member),
    ]
    manifest = SimpleNamespace(artifacts=artifacts)
    status = SimpleNamespace(
        exit_code=1,
        attempt_id='attempt-fallback',
        generation=1,
        result_manifest_sha256='a' * 64,
    )

    monkeypatch.setattr(
        ex,
        'retained_result_view',
        lambda job, diagnostics=False: (archive_root, Path('.'), manifest, status),
    )
    monkeypatch.setattr(
        ex,
        'retained_result_file',
        lambda root, _manifest, member: root / member,
    )

    async with store() as s:
        job = await s.get(Job, 'job')
        job.status = 'failed'
        job.queue_status = 'failed'
        job.remote_state = 'failed'
        job.error_message = None
        await s.commit()

    async with mounted(store) as client:
        response = await client.get('/api/jobs/job/logs')
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['nextflow_log_source'] == 'remote_diagnostics'
    assert 'PrepareProtenixExecution' in (data['nextflow_log'] or '')
    assert data['parsed_error'] and 'PrepareProtenixExecution' in data['parsed_error']
