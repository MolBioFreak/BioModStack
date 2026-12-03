"""Core remote worker runtime, transport supervisor, qualification, setup, and template tests.

Offline local processes and fixtures only; no provider API, SSH host, or scientific execution.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from types import SimpleNamespace

from fastapi import BackgroundTasks
import pytest

from database import ExecutionTarget, Job
from services import msa_provider_setup as msa_setup
from services.remote_execution import executor as ex, result_generation as gen, transport
from services.remote_execution.cache_template import render_vm_cache_template_fields
from tools import bms_managed_runtime as managed, bms_remote_worker as worker
from _remote_fixtures import attempt, mounted, store  # noqa: F401 (pytest fixture)

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]
BOOTSTRAP_SH = API_ROOT / "services/remote_execution/bootstrap_worker.sh"
CACHE_TOOL = API_ROOT / "tools/bms_artifact_cache.py"
CACHE_HELPER_URL = (
    "https://raw.githubusercontent.com/MolBioFreak/BioModStack/"
    + "1" * 40
    + "/platform/api/tools/bms_artifact_cache.py"
)

# --- 1. Local transfer supervisor: cancel/timeout reap & failed exec cleanup ---

WRITER = """
import os, sys, time
from pathlib import Path
root = Path(sys.argv[1])
if len(sys.argv) > 2 and os.fork() == 0:
    while True:
        with (root / 'partial').open('ab') as f:
            f.write(b'x'); f.flush(); os.fsync(f.fileno())
        time.sleep(.01)
(root / 'ready').write_text(str(os.getpid()))
time.sleep(60)
"""


def _transfer_record(incoming: Path) -> dict:
    marker = gen.transfer_marker(incoming)
    return json.loads(marker.read_text()) if marker.exists() else {}


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_timeout_and_cancellation_reap_descendants(tmp_path, cancel):
    gen.begin_transfer(tmp_path)
    task = asyncio.create_task(
        transport._run_owned([sys.executable, "-c", WRITER, str(tmp_path), "fork"], tmp_path, timeout=20 if cancel else 0.3)
    )
    if cancel:
        for _ in range(200):
            if (tmp_path / "ready").exists():
                break
            await asyncio.sleep(0.01)
        assert (tmp_path / "ready").exists()
        task.cancel()
    with pytest.raises(asyncio.CancelledError if cancel else transport.RemoteTransportError):
        await task
    assert _transfer_record(tmp_path)["phase"] == "quiescent"
    gen.end_transfer(tmp_path)


@pytest.mark.asyncio
async def test_failed_writer_exec_releases_no_writer_fence_for_retry(tmp_path):
    gen.begin_transfer(tmp_path)
    bad = await transport._run_owned([str(tmp_path / "missing-executable")], tmp_path, timeout=5)
    assert bad.returncode != 0
    record = _transfer_record(tmp_path)
    assert record["phase"] == "quiescent" and record["quiescence"] == "no-writer" and "writer" not in record
    gen.end_transfer(tmp_path)
    gen.begin_transfer(tmp_path)
    good = await transport._run_owned(
        [sys.executable, "-c", "from pathlib import Path; import sys; Path(sys.argv[1]).write_text('ok')", str(tmp_path / "result")],
        tmp_path, timeout=5,
    )
    assert good.returncode == 0
    gen.end_transfer(tmp_path)
    assert (tmp_path / "result").read_text() == "ok"


# --- 2. Worker portable bindings, writer fencing, status race & terminal return ---


def test_worker_launch_restores_only_authenticated_portable_bindings(tmp_path, monkeypatch):
    keys = ("BMS_PORTABLE_INPUT_BINDINGS", "APPTAINERENV_BMS_PORTABLE_INPUT_BINDINGS")
    for bound in (True, False):
        attempt_dir = tmp_path / str(bound)
        source_bundle, source, inputs = attempt_dir / "bundle/source", attempt_dir / "materialized/source", attempt_dir / "bundle/inputs"
        source_bundle.mkdir(parents=True)
        inputs.mkdir()
        archive = source_bundle / ".bms-source.tar"
        with tarfile.open(archive, "w") as tar:
            for rel in ("scripts/lib/portable_inputs.py", "scripts/lib/native_diagnostics.py"):
                tar.add(REPO_ROOT / rel, arcname=rel)
        source.mkdir(parents=True)
        with tarfile.open(archive) as tar:
            tar.extractall(source, filter="data")
        artifact = inputs / "native.txt"
        artifact.write_text("verified native input")
        bindings = inputs / "bindings.json"
        bindings.write_text(json.dumps({
            "schema": "bms.portable-input-bindings.v1",
            "roots": [str(inputs)],
            "bindings": [{"path": str(artifact), "reference": {
                "source_path": "/controller/native.txt", "sha256": worker.sha256_file(artifact), "size_bytes": artifact.stat().st_size,
            }}],
        }))
        output = attempt_dir / "results"
        script = (
            "import json,os; from pathlib import Path; from scripts.lib.portable_inputs import resolve_input_path; "
            f"values={{k:os.environ.get(k) for k in {keys!r}}}; "
            "values['native']=resolve_input_path('/controller/native.txt').read_text() if values['BMS_PORTABLE_INPUT_BINDINGS'] else None; "
            f"Path({str(output / 'consumed.json')!r}).write_text(json.dumps(values))"
        )
        files = [
            dict(relative_path=str(p.relative_to(attempt_dir / "bundle")), sha256=worker.sha256_file(p),
                 size_bytes=p.stat().st_size, mode=p.stat().st_mode & 0o777)
            for p in (archive, artifact, bindings)
        ]
        envelope = {
            "schema": "bms.remote-execution.v1", "job_id": "job", "attempt_id": str(bound),
            "source_revision": "a" * 40, "source_tree": "b" * 40, "source_archive_sha256": worker.sha256_file(archive),
            "files": files, "command": [sys.executable, "-c", script], "working_directory": str(source),
            "output_directory": str(output), "environment": {k: str(bindings) for k in keys} if bound else {},
        }
        worker.atomic_json(attempt_dir / worker.ENVELOPE_FILE, envelope)
        secret = attempt_dir / "secret-env.json"
        worker.atomic_json(secret, {k: str(attempt_dir / "unverified.json") for k in keys})
        secret.chmod(0o600)
        for key in keys:
            monkeypatch.setenv(key, str(attempt_dir / "ambient.json"))
        worker.prepare(attempt_dir)
        result = subprocess.run(
            [sys.executable, worker.__file__, "supervise", "--attempt-dir", str(attempt_dir)],
            capture_output=True, text=True, timeout=20,
        )
        assert result.returncode == 0, (result.stdout, result.stderr)
        consumed = json.loads((output / "consumed.json").read_text())
        assert {k: consumed[k] for k in keys} == {k: str(bindings) if bound else None for k in keys}
        assert consumed["native"] == ("verified native input" if bound else None)
        assert worker.status(attempt_dir)["state"] == "succeeded" and not secret.exists()


def test_writer_fence_setsid_orphan(tmp_path):
    from scripts.lib.component_adapter import _owned_group_writers, _stop_processes

    scope = dict(BMS_COMPONENT_CONTEXT=str(tmp_path / "context.json"), BMS_COMPONENT_JOB_ID="isolated-child", BMS_COMPONENT_OUTPUT_DIR=str(tmp_path))
    writer_code = (
        "import os,time; from pathlib import Path; os.setsid(); p=Path('writes'); "
        "p.touch(); print(os.getpid(),flush=True)\nwhile True:\n with p.open('a') as f: f.write('x')\n time.sleep(0.02)"
    )
    leader = subprocess.Popen(
        [sys.executable, "-c", 'import subprocess,sys; subprocess.Popen([sys.executable,"-c",sys.argv[1]]); sys.stdin.readline()', writer_code],
        cwd=tmp_path, env=dict(os.environ, **scope), process_group=0, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    fd = None
    try:
        leader._bms_writer_identity = dict(
            boot_id=worker.boot_id(), supervisor_pid=leader.pid,
            supervisor_start_ticks=worker.process_start_ticks(leader.pid), component_scope=scope,
        )
        assert select.select([leader.stdout], [], [], 5)[0]
        pid = int(leader.stdout.readline())
        fd = worker._pidfd_call("pidfd_open", pid, 0)
        assert os.getpgid(pid) != leader.pid
        leader.stdin.write("exit\n")
        leader.stdin.flush()
        leader.wait(timeout=5)
        assert pid in _owned_group_writers(leader)
        before = (tmp_path / "writes").stat().st_size
        deadline = time.monotonic() + 5
        while (tmp_path / "writes").stat().st_size == before and time.monotonic() < deadline:
            time.sleep(0.02)
        assert (tmp_path / "writes").stat().st_size > before
        assert _stop_processes([leader], timeout=0.1) and not _owned_group_writers(leader)
        stopped = (tmp_path / "writes").stat().st_size
        time.sleep(0.1)
        assert (tmp_path / "writes").stat().st_size == stopped
    finally:
        if fd is not None:
            try:
                worker._pidfd_call("pidfd_send_signal", fd, signal.SIGKILL, 0, 0)
            except ProcessLookupError:
                pass
            os.close(fd)
        if leader.poll() is None:
            leader.kill()
        leader.wait(timeout=5)
        leader.stdin.close()
        leader.stdout.close()


def test_stale_process_cannot_replace_terminal_status(tmp_path):
    path = tmp_path / worker.STATUS_FILE
    running = {"job_id": "job", "attempt_id": "attempt", "state": "running"}
    worker.atomic_json(path, running)
    script = (
        "import sys; from pathlib import Path; from tools import bms_remote_worker as w; "
        "p = Path(sys.argv[1]); v = w.load_json(p); print('snapshot', flush=True); sys.stdin.readline(); w.atomic_json(p, v)"
    )
    process = subprocess.Popen([sys.executable, "-c", script, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert process.stdout.readline().strip() == "snapshot"
    terminal = dict(running, state="succeeded", result_manifest_sha256="a" * 64)
    worker.atomic_json(path, terminal)
    process.communicate("publish\n", timeout=10)
    assert process.returncode == 0 and worker.load_json(path) == terminal


@pytest.mark.asyncio
async def test_recovered_terminal_explicit_return_and_native_download(store, tmp_path, monkeypatch):
    directory = tmp_path / "worker-attempt"
    envelope = attempt(directory, "running", reboot=True)
    calls = []

    async def rpc(_, argv, **kwargs):
        calls.append(argv[0])
        if argv[0] == "status":
            return SimpleNamespace(stdout=json.dumps(worker.status(directory)))
        if argv[:2] == ["python3", "-c"]:
            path = Path(argv[3])
            assert path == directory / "results/result-manifest.json"
            raw = path.read_bytes()
            assert len(raw) <= int(argv[4])
            return SimpleNamespace(stdout=raw.decode())
        pytest.fail(f"unexpected operation {argv[0]}")

    async def transfer(_, source, destination, paths, **kwargs):
        calls.append("transfer")
        assert source.rstrip("/") == str(directory / "results")
        for rel in paths:
            target = destination / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((directory / "results" / rel).read_bytes())

    async def proof(*_a, **kw):
        assert kw == {"diagnostics": True}

    monkeypatch.setattr(ex, "_connection_for_attempt", lambda *_: (None, str(directory)))
    monkeypatch.setattr(ex, "_worker_argv", lambda _, op, *args: [op])
    monkeypatch.setattr(ex, "run_remote", rpc)
    monkeypatch.setattr(ex, "rsync_selected_from_remote", transfer)
    monkeypatch.setattr(ex, "_prove_pull_endpoint", proof)
    monkeypatch.setattr(ex, "RESULT_DISK_RESERVE_BYTES", 0)
    async with store() as session:
        job, target = await session.get(Job, "job"), await session.get(ExecutionTarget, "target")
        job.execution_bundle_sha256 = worker.sha256_file(worker.envelope_path(directory))
        job.output_dir = str(tmp_path / "untouched-science")
        Path(job.output_dir).mkdir()
        (Path(job.output_dir) / "prior-good").write_text("keep native science")
        job.provenance = dict(remote_execution_receipt=dict(
            remote_attempt_dir=str(directory), lease_acquired_at=target.lease_acquired_at.isoformat(),
            boot_id=envelope.get("boot_id", "previous-boot"), generation=0,
        ))
        await session.commit()
        assert await ex.reconcile_remote_job(session, job)
    assert calls == ["status"]
    async with store() as session:
        job, target = await session.get(Job, "job"), await session.get(ExecutionTarget, "target")
        assert job.status == "failed" and job.remote_state != "failed_integrity"
        rec = job.provenance["remote_execution_receipt"]
        assert rec["state"] == "lost" and rec["result_manifest_sha256"] and target.leased_job_id is None
        original = (job.status, job.error_message, job.completed_at)
        target.leased_job_id = "successor"
        await session.commit()
        tasks = BackgroundTasks()
        await ex.request_remote_diagnostic_pull(session, job, tasks)
    await tasks()
    async with store() as session:
        job = await session.get(Job, "job")
        assert job.provenance["remote_diagnostics"]["state"] == "returned"
        assert (job.status, job.error_message, job.completed_at) == original
        assert (await session.get(ExecutionTarget, "target")).leased_job_id == "successor"
        assert (Path(job.output_dir) / "prior-good").read_text() == "keep native science"
        dup = BackgroundTasks()
        await ex.request_remote_diagnostic_pull(session, job, dup)
        assert not dup.tasks
    before = list(calls)
    async with mounted(store) as client:
        listed = await client.get("/api/jobs/job/remote-artifacts", params={"diagnostics": True})
        assert listed.status_code == 200, listed.text
        log = next(row for row in listed.json()["artifacts"] if row["relative_path"] == "_remote/recovery/nextflow.log")
        downloaded = await client.get(log["download_url"])
        assert downloaded.status_code == 200 and downloaded.text == "failure API_TOKEN=[REDACTED]\n"
    assert calls == before


# --- 3. Userspace Nextflow qualification (apptainer + udocker) ---


@pytest.mark.parametrize("backend,fault", [("apptainer", None), ("udocker", None), ("udocker", "host")])
def test_nextflow_qualification_requires_interpreted_container_outputs(tmp_path, monkeypatch, backend, fault):
    root = tmp_path / "managed-assets/v1"
    release = root / "releases/generation"
    helper = release / "lib/scripts/lib/container_runtime.py"
    helper.parent.mkdir(parents=True)
    shutil.copyfile(REPO_ROOT / "scripts/lib/container_runtime.py", helper)
    image = tmp_path / "canonical.sif"
    env = dict(managed.container_environment(tmp_path, release, backend), NXF_OFFLINE="true", NXF_VER="25.10.1", NXF_HOME=str(release / "nextflow/home"))
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        temp = kwargs["cwd"]
        assert temp.is_relative_to(root) and not temp.is_relative_to(release) and argv[0] == str(release / "bin/bms-nextflow")
        assert all(kwargs["env"][k] == v for k, v in env.items())
        pipeline, config = (temp / "main.nf").read_text(), (temp / "nextflow.config").read_text()
        assert ("BMS_EXECUTING_IMAGE" in pipeline) == (backend == "udocker")
        assert f'{"singularity" if backend == "udocker" else "apptainer"}.enabled = true' in config
        assert "docker://" not in pipeline + config
        engine = "singularity" if backend == "udocker" else "apptainer"
        for name in ("BASH", "PYTHON", "HEADERLESS"):
            task = temp / "work/00" / name
            task.mkdir(parents=True)
            (task / ".command.run").write_text("/bin/bash .command.sh" if fault == "host" else f"{engine} exec --nv {image} /bin/bash .command.sh")
            (task / "result.txt").write_text(f"BMS_NEXTFLOW_{name}_OK\nBMS_CUDA_OK\n{image}")
        return SimpleNamespace(pid=123, returncode=0, stdout=None, communicate=lambda timeout: ("probe diagnostic", None), wait=lambda timeout: 0)

    monkeypatch.setattr(worker, "process_start_ticks", lambda pid: 456)
    monkeypatch.setattr(worker, "attempt_writers", lambda identity: [])
    monkeypatch.setattr(worker, "quiesce_writers", lambda identity, timeout_seconds: True)
    monkeypatch.setattr(subprocess, "Popen", run)
    if fault:
        with pytest.raises((ValueError, subprocess.CalledProcessError)):
            managed.qualify_nextflow(root, release, image, env)
    else:
        assert managed.qualify_nextflow(root, release, image, env) == "BMS_NEXTFLOW_INTERPRETERS_OK"
    assert len(calls) == 1 and not list(root.glob(".nextflow-probe-*"))


# --- 4. Bootstrap Python 3.11+ check & ColabFold outer-state safety ---


def _write_executable(path: Path, source: str) -> None:
    path.write_text(source)
    path.chmod(0o755)


@pytest.mark.parametrize("version,mode", [((3, 10), "install"), ((3, 12), "install")])
def test_bootstrap_qualifies_python_before_any_setup(tmp_path, version, mode):
    tools, actions = tmp_path / "bin", tmp_path / "actions"
    tools.mkdir()
    env = {**os.environ, "PATH": str(tools), "ACTIONS": str(actions)}
    for name in ("nvidia-smi", "rsync", "tar", "sha256sum", "curl", "apptainer", "unsquashfs"):
        _write_executable(tools / name, "#!/bin/sh\nexit 0\n")
    _write_executable(tools / "id", '#!/bin/sh\nprintf "0\\n"\n')
    _write_executable(tools / "uname", '#!/bin/sh\nprintf "x86_64\\n"\n')
    _write_executable(tools / "java", '#!/bin/sh\nprintf \'openjdk version "17.0.1"\\n\'\n')
    (tools / "grep").symlink_to(shutil.which("grep") or "/usr/bin/grep")
    for name in ("apt-get", "mkdir", "chown"):
        _write_executable(tools / name, '#!/bin/sh\nprintf "mutation\\n" >> "$ACTIONS"\nexit 99\n')
    _write_executable(
        tools / "python3",
        f"#!{sys.executable}\nimport sys\nsys.version_info = {version!r}\nif sys.argv[1] == \"-c\": exec(sys.argv[2])\n",
    )
    compatible = version >= (3, 11)
    worker_dir = tmp_path / "worker"
    if compatible:
        worker_dir.mkdir()
    shell = '.() { [ "$1" = /etc/os-release ] || exit 99; ID=ubuntu; }; source "$@"'
    result = subprocess.run(
        ["/bin/bash", "-c", shell, "bootstrap-fixture", str(BOOTSTRAP_SH), mode, str(worker_dir)],
        env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == (0 if compatible else 20), result.stdout + result.stderr
    if not compatible:
        msg = transport._controlled_remote_failure(result.stdout)
        assert msg and "System python3 3.11 or newer is required" in msg
    assert not actions.exists()


@pytest.mark.parametrize(
    "kind,blocker",
    [("valid", None), ("symlink", "must not traverse symlinks"), ("unwritable", "not writable")],
)
def test_colabfold_checks_actual_outer_state_without_mutation(tmp_path, monkeypatch, kind, blocker):
    state = tmp_path / "outer-state"
    state.symlink_to(tmp_path) if kind == "symlink" else state.mkdir(mode=0o700)
    if kind == "unwritable":
        original = os.access
        monkeypatch.setattr(os, "access", lambda path, mode: False if Path(path) == state else original(path, mode))
    cache_dir, inner = tmp_path / "cache", tmp_path / "inner"
    cache_dir.mkdir(mode=0o700)
    inner.mkdir(mode=0o700)
    monkeypatch.setattr(msa_setup, "cache_root", lambda: cache_dir)
    monkeypatch.setenv("BMS_MSA_API_STATE_ROOT", str(inner))
    config = tmp_path / "controller.json"
    config.write_text(json.dumps(dict(
        machine_id=Path("/etc/machine-id").read_text().strip(), qualified_single_egress=True,
        egress_identity="private-fixture-egress", role="msa_controller", state_dir=str(state),
    )))
    monkeypatch.setenv("BMS_MSA_CONTROLLER_CONFIG", str(config))
    key = tmp_path / "key"
    key.write_text("private-fixture-key")
    key.chmod(0o600)
    monkeypatch.setenv("BMS_NEUROSNAP_API_KEY_FILE", str(key))
    original_open = Path.open

    def readonly(path, mode="r", *args, **kwargs):
        assert path != key and not any(flag in mode for flag in "wax+"), "readiness attempted mutation/secret read"
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", readonly)
    monkeypatch.setattr(Path, "mkdir", lambda *a, **k: pytest.fail("readiness created a directory"))
    before = set(tmp_path.rglob("*"))
    result = msa_setup.provider_readiness()
    provider = result["providers"]["colabfold_api"]
    assert provider["configured"] is (blocker is None)
    if blocker:
        assert any("ColabFold controller state" in item and blocker in item for item in provider["blockers"])
    assert set(tmp_path.rglob("*")) == before
    assert not any(v in json.dumps(result) for v in (str(state), "private-fixture-egress", "private-fixture-key"))


# --- 5. Vast VM cache startup template (offline verification & tamper fail-closed) ---


def test_bounded_template_initializes_verified_helper_offline(tmp_path):
    payload = CACHE_TOOL.read_bytes()
    payload_path = tmp_path / "http-body"
    payload_path.write_bytes(payload)
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(
        "import io,pathlib,urllib.request\nclass Offline:\n def open(self,url,timeout):\n"
        f"  assert url=={CACHE_HELPER_URL!r}\n  return io.BytesIO(pathlib.Path({str(payload_path)!r}).read_bytes())\n"
        "urllib.request.build_opener=lambda *args: Offline()\n"
    )
    base_env = {"PATH": str(Path(sys.executable).parent) + ":" + os.environ["PATH"], "PYTHONPATH": str(hooks)}
    root = tmp_path / "worker"
    rendered = render_vm_cache_template_fields(helper_bytes=payload, helper_url=CACHE_HELPER_URL, worker_root=str(root))
    assert len(rendered["onstart"]) <= 4048 and len(rendered["env"]) <= 4096
    for _ in range(2):
        res = subprocess.run(["bash"], input=rendered["onstart"], text=True, capture_output=True, env={**base_env, **rendered["environment"]})
        assert res.returncode == 0 and json.loads(res.stdout)["state"] == "ready", res.stderr
    assert (root / "runner" / f"cache-{hashlib.sha256(payload).hexdigest()}.py").read_bytes() == payload
    assert (root / "cache/artifacts/v1/objects/sha256").is_dir()

    tampered_root = tmp_path / "tampered"
    tampered = render_vm_cache_template_fields(helper_bytes=payload, helper_url=CACHE_HELPER_URL, worker_root=str(tampered_root))
    tampered["environment"]["BMS_CACHE_HELPER_SHA256"] = "0" * 64
    bad = subprocess.run(["bash"], input=tampered["onstart"], text=True, capture_output=True, env={**base_env, **tampered["environment"]})
    assert bad.returncode != 0 and "cache bootstrap hash mismatch" in bad.stderr and not tampered_root.exists()
