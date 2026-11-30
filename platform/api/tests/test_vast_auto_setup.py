"""Offline automatic attachment lifecycle and provisioning regressions."""
import asyncio
from types import SimpleNamespace

import pytest
import subprocess
import os
from pathlib import Path


@pytest.fixture(autouse=True)
def no_hardware_probe(monkeypatch):
    original = subprocess.run
    def run(argv, *args, **kwargs):
        if isinstance(argv, (list, tuple)) and Path(str(argv[0])).name == 'nvidia-smi':
            return subprocess.CompletedProcess(argv, 1, '', 'offline test')
        return original(argv, *args, **kwargs)
    monkeypatch.setattr(subprocess, 'run', run)


def test_bootstrap_shell_reports_controlled_install_failures(tmp_path):
    script = Path(targets.__file__).with_name('bootstrap_worker.sh').read_text().replace('/etc/os-release', str(tmp_path / 'os-release'))
    (tmp_path / 'os-release').write_text('ID=ubuntu\n')
    prefix = r'''
id() { echo 0; }
chown() { printf '%s\n' "$*" >> "$STATE/chown-log"; }
uname() { echo x86_64; }
unshare() { :; }
nvidia-smi() { :; }
java() { return 1; }
apptainer() { return 1; }
env() { shift; "$@"; }
apt-get() { :; }
curl() { :; }
sha256sum() { /bin/cat >/dev/null; return 1; }
'''
    result = subprocess.run(['bash', '-c', prefix + script, 'bootstrap', 'install', str(tmp_path / 'worker-root')], env={**os.environ, 'STATE': str(tmp_path)}, capture_output=True, text=True)
    assert result.returncode != 0
    assert 'BMS_SETUP_ERROR:' in result.stdout
    assert f"0:0 -- {tmp_path / 'worker-root'}" in (tmp_path / 'chown-log').read_text()
    assert 'Apptainer checksum mismatch' in result.stdout


def test_bootstrap_script_installs_missing_only_and_rejects_namespaces(tmp_path):
    script_path = Path(targets.__file__).with_name('bootstrap_worker.sh')
    assert script_path.exists(), 'automatic VM bootstrap script is missing'
    script = script_path.read_text().replace('/etc/os-release', str(tmp_path / 'os-release'))
    (tmp_path / 'os-release').write_text('ID=ubuntu\n')
    prefix = r'''
set -eu
env() { shift; "$@"; }
id() { echo 0; }
chown() { printf '%s\n' "$*" >> "$STATE/chown-log"; }
uname() { echo x86_64; }
unshare() { test "${BLOCKED:-0}" = 0; }
mount() { :; }
umount() { :; }
nvidia-smi() { :; }
java() { test -f "$STATE/java" && echo 'openjdk version "17.0.1"' >&2; }
apptainer() { test -f "$STATE/apptainer" && echo 'apptainer version 1.3.0'; }
apt-get() {
  printf '%s\n' "$*" >> "$STATE/apt-log"
  case "$*" in *openjdk*) touch "$STATE/java";; esac
  case "$*" in *apptainer.deb*) touch "$STATE/apptainer";; esac
}
curl() { printf '%s\n' "$*" >> "$STATE/download-log"; }
sha256sum() { /bin/cat >/dev/null; }
export -f id uname unshare mount umount nvidia-smi java apptainer apt-get curl sha256sum
'''
    env = {**os.environ, 'STATE': str(tmp_path)}
    missing_root = subprocess.run(['bash', '-c', prefix + script], env=env, capture_output=True, text=True)
    assert missing_root.returncode != 0
    assert 'Explicit absolute worker root is required' in missing_root.stdout
    assert not (tmp_path / 'apt-log').exists()
    first = subprocess.run(['bash', '-c', prefix + script, 'bootstrap', 'install', str(tmp_path / 'worker-root')], env=env, capture_output=True, text=True)
    assert first.returncode == 0, first.stderr
    assert f"0:0 -- {tmp_path / 'worker-root'}" in (tmp_path / 'chown-log').read_text()
    calls = (tmp_path / 'apt-log').read_text()
    assert 'openjdk-17-jre-headless' in calls and 'apptainer.deb' in calls
    assert 'upgrade' not in calls
    second = subprocess.run(['bash', '-c', prefix + script, 'bootstrap', 'install', str(tmp_path / 'worker-root')], env=env, capture_output=True, text=True)
    assert second.returncode == 0, second.stderr
    assert (tmp_path / 'apt-log').read_text() == calls
    (tmp_path / 'java').unlink()
    root = tmp_path / 'nonroot-worker-root'
    nonroot_prefix = prefix + '''\nid() { echo 1000; }\nsudo() { shift; "$@"; }\nchown() { printf '%s\\n' "$*" >> "$STATE/chown-log"; }\n'''
    nonroot = subprocess.run(['bash', '-c', nonroot_prefix + script, 'bootstrap', 'install', str(root)], env=env, capture_output=True, text=True)
    assert nonroot.returncode == 0, nonroot.stderr
    assert root.is_dir() and str(root) in (tmp_path / 'chown-log').read_text()
    calls = (tmp_path / 'apt-log').read_text()
    blocked = subprocess.run(['bash', '-c', prefix + script, 'bootstrap', 'install', str(tmp_path / 'worker-root')], env={**env, 'BLOCKED': '1'}, capture_output=True, text=True)
    # Namespace policy is qualified by the managed backend, not bootstrap.
    assert blocked.returncode == 0, blocked.stderr
    assert (tmp_path / 'apt-log').read_text() == calls

from services.remote_execution import targets
from services.remote_execution.contracts import ExecutionTargetActivateRequest
from test_vast_inventory_reconciliation import store, inventory


def test_bootstrap_failure_whitelist_rejects_untrusted_detail():
    from services.remote_execution.transport import _controlled_remote_failure
    assert _controlled_remote_failure('BMS_SETUP_ERROR:Apptainer checksum mismatch') == 'Apptainer checksum mismatch'
    assert _controlled_remote_failure('BMS_SETUP_ERROR:secret token') is None


from test_managed_runtime_safety import critical_package, load


@pytest.mark.asyncio
@pytest.mark.parametrize('damage', [None, 'cuda', 'leased'])
async def test_full_attach_bootstraps_transfers_and_verifies_before_ready(
        store, monkeypatch, critical_package, damage):
    from services.remote_execution import cache, managed_inventory as mi
    session, factory = store
    _, _, requirements, worker = critical_package
    inventory(monkeypatch, ['49674511'])
    m, c = load('bms_managed_runtime'), load('bms_artifact_cache')
    monkeypatch.setattr(m, 'observed_compatibility', lambda: dict(requirements))
    root = worker / 'managed-assets/v1'
    def qualify(*args):
        # The managed installer, not a controller-side SSH command, owns CUDA
        # and native Nextflow qualification. Keep real byte/install checks.
        if damage == 'cuda':
            raise ValueError('CUDA container verification failed')
        return dict(backend='apptainer', cuda='BMS_CUDA_OK',
                    nextflow='BMS_NEXTFLOW_INTERPRETERS_OK')
    monkeypatch.setattr(m, 'qualify_container', qualify)
    async def noop(*args, **kwargs): pass
    async def capture(*args): return ('fixture key', 'a'*64)
    async def run(conn, argv, **kw):
        await session.refresh(await targets.get_target(session, 'vast:49674511'))
        assert (await targets.get_target(session, 'vast:49674511')).active == (argv[0] != 'sh')
        if argv[0] == 'sh':
            result = subprocess.run(argv, input=kw['input_bytes'], capture_output=True)
            assert result.returncode == 0, result.stderr
            return SimpleNamespace(stdout=result.stdout.decode())
        return SimpleNamespace(stdout='')
    async def helper(conn, request, fence):
        await fence()
        action = request['action']
        if action == 'boot': result = {}
        elif action == 'admit': result = m.admit(root, request['manifest'], request['boot_id'], c)
        elif action == 'install':
            if damage == 'leased':
                async with factory() as other:
                    row = await targets.get_target(other, 'vast:49674511')
                    row.leased_job_id = 'racing'
                    await other.commit()
                await fence()
            result = m.install(root, request['manifest'], request['boot_id'], c)
        elif action == 'observe': result = {'releases': [m.observe(root, v, c) for v in request['manifests']]}
        elif action == 'bounded_check':
            releases = [m.observe(root, v, c) for v in request['manifests']]
            for release in releases:
                release['native_readiness'] = m.bounded_native_check(release)
            result = {'releases': releases}
        else: raise AssertionError(action)
        await fence()
        return result | {'boot_id': m.boot_id()}
    async def push(*, connection, artifacts, operation_id, progress, check_fence):
        storage = c.Cache(worker / 'cache/artifacts/v1')
        for entry in artifacts:
            await check_fence()
            assert not (root / 'active/critical_runtime-worker.json').exists()
            incoming = Path(storage.root) / 'incoming' / entry.sha256
            incoming.write_bytes(entry.source.read_bytes())
            storage.ingest(dict(sha256=entry.sha256, size_bytes=entry.size_bytes), incoming)
    async def probe(*args): return {'gpus': ['fixture gpu']}
    monkeypatch.setattr(targets, 'capture_host_key', capture)
    monkeypatch.setattr(targets, 'persist_host_key', noop)
    monkeypatch.setattr(targets, 'run_remote', run)
    monkeypatch.setattr(targets, 'probe_readiness', probe)
    monkeypatch.setattr(mi, 'helper_call', helper)
    monkeypatch.setattr(cache, '_cache_artifacts', push)
    started = await targets.begin_activation(session, ExecutionTargetActivateRequest(
        provider_instance_id='49674511', remote_root=str(worker)))
    if damage:
        with pytest.raises(targets.ExecutionTargetError):
            await targets.finish_activation(session, started.id)
        row = await targets.get_target(session, started.id)
        assert row.active
        assert not targets.target_eligible(row)
        assert row.leased_job_id == 'racing' if damage == 'leased' else row.state == 'unavailable'
        assert not (root / 'active/critical_runtime-worker.json').exists()
    else:
        result = await targets.finish_activation(session, started.id)
        assert result.setup is not None and result.setup.phase == 'ready'
        binding = result.capabilities['critical_runtime_binding']
        assert binding['environment']['NXF_OFFLINE'] == 'true'
        assert binding['environment']['NXF_VER'] == '25.10.1'
        assert Path(binding['paths']['jar']).is_file()
        assert result.capabilities['critical_runtime']['state'] == 'verified'


@pytest.mark.asyncio
async def test_async_attach_persists_progress_and_rejects_duplicate(store, monkeypatch):
    session, factory = store
    inventory(monkeypatch, ['49674511'])
    entered, release = asyncio.Event(), asyncio.Event()
    async def finish(db, identifier):
        entered.set()
        await release.wait()
        row = await targets.get_target(db, identifier)
        await targets.set_setup(db, row, 'ready', 'Remote worker ready')
        row.state, row.active = 'ready', True
        await db.commit()
    monkeypatch.setattr(targets, 'finish_activation', finish, raising=False)
    controller = targets.AttachmentController(factory)
    request = ExecutionTargetActivateRequest(provider_instance_id='49674511')
    result = await controller.attach(session, request)
    assert result.state == 'probing' and result.setup.phase == 'checking'
    await entered.wait()
    with pytest.raises(targets.ExecutionTargetError, match='in progress'):
        await controller.attach(session, request)
    async with factory() as other:
        assert (await targets.list_targets(other))[0].setup.phase == 'checking'
    release.set()
    await asyncio.gather(*controller.tasks.values())
    async with factory() as other:
        assert (await targets.list_targets(other))[0].setup.phase == 'ready'
    await controller.close()


@pytest.mark.asyncio
async def test_inventory_interruption_finishes_setup_without_replacing_inventory(store, monkeypatch):
    session, factory = store
    inventory(monkeypatch, ['49674511'])
    saved = {}
    async def interrupt(db, identifier):
        row = await targets.get_target(db, identifier)
        await targets.set_setup(db, row, 'installing', 'Installing tools')
        inventory(monkeypatch, ['49674511'], state='stopped', host='203.0.113.10')
        async with factory() as other:
            await targets.refresh_vast_targets(other)
            current = await targets.get_target(other, identifier)
            saved.update(state=current.state, active=current.active, host=current.host,
                         error=current.last_error, inventory=dict(current.provider_metadata['inventory']))
        raise targets.ExecutionTargetError('Vast inventory or endpoint changed during attachment')
    controller = targets.AttachmentController(factory)
    request = ExecutionTargetActivateRequest(provider_instance_id='49674511')
    try:
        monkeypatch.setattr(targets, 'finish_activation', interrupt)
        await controller.attach(session, request)
        await asyncio.gather(*controller.tasks.values())
        async with factory() as other:
            row = await targets.get_target(other, 'vast:49674511')
            assert row.provider_metadata['setup']['phase'] == 'failed'
            assert (row.state, row.active, row.host, row.last_error) == (saved['state'], saved['active'], saved['host'], saved['error'])
            assert row.provider_metadata['inventory'] == saved['inventory']
            assert row.leased_job_id is None
    finally:
        await controller.close()


@pytest.mark.asyncio
async def test_failed_setup_is_sanitized_and_restart_requires_retry(store, monkeypatch):
    session, factory = store
    inventory(monkeypatch, ['49674511'])
    async def fail(*args):
        raise RuntimeError('secret provider token must not escape')
    monkeypatch.setattr(targets, 'finish_activation', fail, raising=False)
    controller = targets.AttachmentController(factory)
    await controller.attach(session, ExecutionTargetActivateRequest(provider_instance_id='49674511'))
    await asyncio.gather(*controller.tasks.values())
    row = await targets.get_target(session, 'vast:49674511')
    assert row.state == 'unavailable'
    assert row.provider_metadata['setup']['phase'] == 'failed'
    assert 'secret' not in row.last_error
    row.state = 'probing'
    await session.commit()
    await controller.recover()
    await session.refresh(row)
    assert row.state == 'unavailable' and 'retry' in row.last_error.lower()
    await controller.close()


def test_bootstrap_worker_replaces_out_of_range_java_and_check_reports_missing(tmp_path):
    import shutil
    import sys

    script_path = Path(targets.__file__).with_name('bootstrap_worker.sh')
    syntax = subprocess.run(['bash', '-n', str(script_path)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr

    tools = tmp_path / 'bin'
    tools.mkdir()
    j17_home = tmp_path / 'jvm/java-17-openjdk-amd64'
    j17_bin = j17_home / 'bin'
    apt_log = tmp_path / 'apt.log'
    alt_log = tmp_path / 'alt.log'

    def make_exec(path: Path, body: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        path.chmod(0o755)

    for cmd in ('nvidia-smi', 'rsync', 'tar', 'sha256sum', 'curl', 'apptainer', 'unsquashfs', 'chown'):
        make_exec(tools / cmd, '#!/bin/sh\nexit 0\n')
    for sys_cmd in ('mkdir', 'grep', 'cat', 'chmod'):
        (tools / sys_cmd).symlink_to(shutil.which(sys_cmd))
    make_exec(tools / 'id', '#!/bin/sh\necho 0\n')
    make_exec(tools / 'uname', '#!/bin/sh\necho x86_64\n')
    make_exec(tools / 'python3', f'#!/bin/sh\nexec {sys.executable} "$@"\n')
    make_exec(tools / 'java', '#!/bin/sh\necho \'openjdk version "11.0.22"\' >&2\n')
    make_exec(tools / 'env', '#!/bin/sh\nwhile [ $# -gt 0 ]; do case "$1" in *=*) shift;; *) break;; esac; done\nexec "$@"\n')
    make_exec(tools / 'update-alternatives', f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{alt_log}'\nexit 0\n")
    make_exec(
        tools / 'apt-get',
        f"""#!/bin/sh
set -e
printf '%s\\n' "$*" >> '{apt_log}'
case "$*" in
  *openjdk-17-jre-headless*)
    mkdir -p '{j17_bin}'
    cat > '{j17_bin}/java' <<'JEOF'
#!/bin/sh
echo 'openjdk version "17.0.15"' >&2
JEOF
    chmod +x '{j17_bin}/java'
    ;;
esac
exit 0
""",
    )

    os_release = tmp_path / 'os-release'
    os_release.write_text('ID=ubuntu\n')
    patched_script = script_path.read_text().replace('/etc/os-release', str(os_release))
    worker_root = tmp_path / 'worker'
    env = {'PATH': str(tools), 'BMS_JAVA17_HOME': str(j17_home)}

    check_res = subprocess.run(
        ['/bin/bash', '-c', patched_script, 'bootstrap', 'check', str(worker_root)],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert check_res.returncode == 0, check_res.stdout + check_res.stderr
    assert 'missing:java' in check_res.stdout.splitlines()
    assert not apt_log.exists()

    install_res = subprocess.run(
        ['/bin/bash', '-c', patched_script, 'bootstrap', 'install', str(worker_root)],
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert install_res.returncode == 0, install_res.stdout + install_res.stderr
    assert 'openjdk-17-jre-headless' in apt_log.read_text()
    assert f'--set java {j17_bin}/java' in alt_log.read_text()
