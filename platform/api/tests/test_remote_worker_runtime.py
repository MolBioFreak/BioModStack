"""Consolidated remote worker runtime, transport supervisor, activity, setup, and userspace install suite.

Offline local processes and fixtures only; no provider API, SSH host, or scientific execution.
"""
from __future__ import annotations

import asyncio
import ctypes
from dataclasses import replace
import fcntl
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath
import platform
import select
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import textwrap
import time
from types import SimpleNamespace
import urllib.request
import uuid

from fastapi import BackgroundTasks
import pytest

from database import ExecutionTarget, Job
from services import msa_provider_setup as msa_setup
from services.remote_execution import executor as ex, result_generation as gen, transport
from services.remote_execution.cache_template import render_vm_cache_template_fields
from services.remote_execution.transfer_supervisor import SCHEMA, process_identity
from tools import bms_managed_runtime as managed, bms_remote_worker as worker
from _remote_fixtures import attempt, mounted, store
from test_managed_runtime_safety import critical_package, install_critical_fixture


API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]
BOOTSTRAP_SH = API_ROOT / "services/remote_execution/bootstrap_worker.sh"
CACHE_TOOL = API_ROOT / "tools/bms_artifact_cache.py"
CACHE_HELPER_URL = (
    "https://raw.githubusercontent.com/MolBioFreak/BioModStack/"
    + "1" * 40
    + "/platform/api/tools/bms_artifact_cache.py"
)


# ---------------------------------------------------------------------------
# 1. Local transfer supervisor & PID/quiescence recovery
# ---------------------------------------------------------------------------

WRITER = """
import os, sys, time
from pathlib import Path
root = Path(sys.argv[1])
if len(sys.argv) > 2:
    if os.fork() == 0:
        while True:
            with (root / 'partial').open('ab') as f:
                f.write(b'x'); f.flush(); os.fsync(f.fileno())
            time.sleep(.01)
(root / 'ready').write_text(str(os.getpid()))
time.sleep(60)
"""


def _wait_for(predicate, seconds=8):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for local process evidence")


def _transfer_record(incoming):
    marker = gen.transfer_marker(incoming)
    return json.loads(marker.read_text()) if marker.exists() else {}


def _api_process(incoming, descendants=True):
    pid = os.fork()
    if pid == 0:
        try:
            gen.begin_transfer(incoming)
            asyncio.run(
                transport._run_owned(
                    [sys.executable, "-c", WRITER, str(incoming), *(["fork"] if descendants else [])],
                    incoming,
                    timeout=60,
                )
            )
        finally:
            os._exit(0)
    _wait_for(lambda: (incoming / "ready").exists() and "writer" in _transfer_record(incoming))
    return pid


@pytest.mark.parametrize("descendants", [False, True])
def test_api_sigkill_receipt_restart_and_retry(tmp_path, descendants):
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    prior = tmp_path / "previous-results"
    prior.write_bytes(b"previous-good")
    pid = _api_process(incoming, descendants)
    active = _transfer_record(incoming)
    assert active["supervisor"] == process_identity(active["supervisor"]["pid"])
    assert active["writer"]["pid"] == active["writer"]["process_group"]
    with pytest.raises(gen.GenerationError, match="writer-quiescence"):
        gen.prepare_transfer(incoming)
    os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)
    _wait_for(lambda: _transfer_record(incoming).get("phase") == "quiescent")
    before = (incoming / "partial").read_bytes() if descendants else b""
    # A separate restarted controller consumes the durable receipt.
    restarted = os.fork()
    if restarted == 0:
        try:
            gen.prepare_transfer(incoming)
            os._exit(0)
        except Exception:
            os._exit(1)
    assert os.waitstatus_to_exitcode(os.waitpid(restarted, 0)[1]) == 0
    assert not gen.transfer_marker(incoming).exists()
    time.sleep(0.1)
    if descendants:
        assert (incoming / "partial").read_bytes() == before
    gen.begin_transfer(incoming)
    result = asyncio.run(
        transport._run_owned(
            [
                sys.executable,
                "-c",
                "from pathlib import Path; import sys; Path(sys.argv[1]).write_text('complete')",
                str(incoming / "result"),
            ],
            incoming,
            timeout=5,
        )
    )
    assert result.returncode == 0
    gen.end_transfer(incoming)
    assert (incoming / "result").read_text() == "complete"
    assert prior.read_bytes() == b"previous-good"


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_timeout_and_cancellation_reap_descendants(tmp_path, cancel):
    gen.begin_transfer(tmp_path)
    task = asyncio.create_task(
        transport._run_owned(
            [sys.executable, "-c", WRITER, str(tmp_path), "fork"],
            tmp_path,
            timeout=20 if cancel else 0.3,
        )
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


@pytest.mark.parametrize("phase", ["starting", "supervising"])
def test_reused_pid_never_signalled_or_accepted_as_quiescence(tmp_path, phase):
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"]) as unrelated:
        try:
            stale = process_identity(unrelated.pid)
            stale["start_ticks"] -= 1
            gen.durable_json(
                gen.transfer_marker(tmp_path),
                dict(
                    schema=SCHEMA,
                    destination=str(tmp_path.resolve()),
                    phase=phase,
                    boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                    supervisor=stale,
                    writer=stale,
                ),
            )
            for operation in (gen.prepare_transfer, gen.end_transfer):
                with pytest.raises(gen.GenerationError, match="writer-quiescence"):
                    operation(tmp_path)
            assert unrelated.poll() is None
            assert gen.transfer_marker(tmp_path).exists()
        finally:
            unrelated.terminate()


def test_incomplete_quiescent_receipt_cannot_release_fence(tmp_path):
    gen.durable_json(
        gen.transfer_marker(tmp_path),
        dict(
            schema=SCHEMA,
            destination=str(tmp_path.resolve()),
            phase="quiescent",
            boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        ),
    )
    with pytest.raises(gen.GenerationError, match="quiescence proof"):
        gen.prepare_transfer(tmp_path)
    assert gen.transfer_marker(tmp_path).exists()


def test_dead_supervisor_is_not_writer_death_proof(tmp_path):
    pid = _api_process(tmp_path, descendants=False)
    active = _transfer_record(tmp_path)
    assert platform.machine() in ("x86_64", "aarch64")
    libc = ctypes.CDLL(None, use_errno=True)
    supervisor_fd = libc.syscall(434, active["supervisor"]["pid"], 0)
    writer_fd = libc.syscall(434, active["writer"]["pid"], 0)
    assert supervisor_fd >= 0 and writer_fd >= 0
    try:
        assert libc.syscall(424, supervisor_fd, signal.SIGKILL, 0, 0) == 0
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        with pytest.raises(gen.GenerationError, match="writer-quiescence"):
            gen.prepare_transfer(tmp_path)
        assert _transfer_record(tmp_path)["phase"] == "supervising"
    finally:
        libc.syscall(424, writer_fd, signal.SIGKILL, 0, 0)
        os.close(writer_fd)
        os.close(supervisor_fd)


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_code", [0, 23])
async def test_leader_exit_reaps_still_writing_grandchild(tmp_path, exit_code):
    gen.begin_transfer(tmp_path)
    script = WRITER.replace("time.sleep(60)", f"os._exit({exit_code})")
    result = await transport._run_owned(
        [sys.executable, "-c", script, str(tmp_path), "fork"], tmp_path, timeout=5
    )
    assert result.returncode == exit_code
    assert _transfer_record(tmp_path)["phase"] == "quiescent"
    gen.end_transfer(tmp_path)


def test_controller_dies_before_supervisor_launch_never_starts_writer(tmp_path):
    gen.begin_transfer(tmp_path)
    marker = gen.transfer_marker(tmp_path)
    with gen.transfer_handoff(tmp_path) as handoff_fd:
        gen.durable_json(
            marker,
            dict(
                schema=SCHEMA,
                phase="starting",
                handoff="kernel-lock-v1",
                generation=gen.launch_generation(tmp_path),
                destination=str(tmp_path.resolve()),
                boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                controller=process_identity(os.getpid()),
            ),
        )
        read_fd, write_fd = os.pipe()
        os.close(write_fd)
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    str(Path(transport.__file__).with_name("transfer_supervisor.py")),
                    str(marker),
                    str(read_fd),
                    str(handoff_fd),
                    sys.executable,
                    "-c",
                    WRITER,
                    str(tmp_path),
                ],
                pass_fds=(read_fd, handoff_fd),
                timeout=5,
                capture_output=True,
            )
        finally:
            os.close(read_fd)
    assert result.returncode == 125, result.stderr
    assert not (tmp_path / "ready").exists()
    assert _transfer_record(tmp_path)["phase"] == "quiescent"
    gen.prepare_transfer(tmp_path)


@pytest.mark.asyncio
async def test_failed_writer_exec_releases_no_writer_fence_for_retry(tmp_path):
    gen.begin_transfer(tmp_path)
    bad = await transport._run_owned([str(tmp_path / "missing-executable")], tmp_path, timeout=5)
    assert bad.returncode != 0
    assert _transfer_record(tmp_path)["phase"] == "quiescent"
    assert _transfer_record(tmp_path)["quiescence"] == "no-writer"
    assert "writer" not in _transfer_record(tmp_path)
    gen.end_transfer(tmp_path)
    gen.begin_transfer(tmp_path)
    good = await transport._run_owned(
        [
            sys.executable,
            "-c",
            "from pathlib import Path; import sys; Path(sys.argv[1]).write_text('ok')",
            str(tmp_path / "result"),
        ],
        tmp_path,
        timeout=5,
    )
    assert good.returncode == 0
    gen.end_transfer(tmp_path)
    assert (tmp_path / "result").read_text() == "ok"


def test_pre_spawn_crash_and_late_launcher_cannot_spawn(tmp_path):
    gen.begin_transfer(tmp_path)
    assert _transfer_record(tmp_path)["handoff"] == "kernel-lock-v1"
    gen.prepare_transfer(tmp_path)
    gen.begin_transfer(tmp_path)
    ready_r, ready_w = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(ready_r)
        try:
            with gen.transfer_handoff(tmp_path):
                gen.durable_json(
                    gen.transfer_marker(tmp_path),
                    dict(
                        schema=SCHEMA,
                        phase="starting",
                        handoff="kernel-lock-v1",
                        generation=gen.launch_generation(tmp_path),
                        destination=str(tmp_path.resolve()),
                        boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                        controller=process_identity(os.getpid()),
                    ),
                )
                os.write(ready_w, b"1")
                time.sleep(60)
        finally:
            os._exit(0)
    os.close(ready_w)
    try:
        assert os.read(ready_r, 1) == b"1"
        with pytest.raises(gen.GenerationError, match="handoff"):
            gen.prepare_transfer(tmp_path)
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        gen.prepare_transfer(tmp_path)
        assert not gen.transfer_marker(tmp_path).exists()
        with pytest.raises(transport.RemoteTransportError, match="freshly prepared"):
            asyncio.run(transport._run_owned([sys.executable, "-c", WRITER, str(tmp_path)], tmp_path, timeout=2))
        assert not (tmp_path / "ready").exists()
    finally:
        os.close(ready_r)


def test_delayed_launcher_cannot_consume_successor_generation(tmp_path):
    gen.begin_transfer(tmp_path)
    waiting_r, waiting_w = os.pipe()
    reply_r, reply_w = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(waiting_w)
        os.close(reply_r)
        os.read(waiting_r, 1)
        try:
            asyncio.run(transport._run_owned([sys.executable, "-c", WRITER, str(tmp_path)], tmp_path, timeout=2))
            os.write(reply_w, b"bad")
        except transport.RemoteTransportError:
            os.write(reply_w, b"refused")
        finally:
            os._exit(0)
    os.close(waiting_r)
    os.close(reply_w)
    try:
        gen.prepare_transfer(tmp_path)
        gen.begin_transfer(tmp_path)
        os.write(waiting_w, b"1")
        assert os.read(reply_r, 7) == b"refused"
        assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0
        assert _transfer_record(tmp_path)["generation"] == gen.launch_generation(tmp_path)
        assert not (tmp_path / "ready").exists()
    finally:
        os.close(waiting_w)
        os.close(reply_r)


def test_supervisor_before_spawn_remains_authority(tmp_path):
    gen.begin_transfer(tmp_path)
    pid = _api_process(tmp_path, descendants=False)
    try:
        with gen.transfer_handoff(tmp_path):
            pass
        with pytest.raises(gen.GenerationError, match="writer-quiescence"):
            gen.prepare_transfer(tmp_path)
        assert _transfer_record(tmp_path)["phase"] == "supervising"
    finally:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        _wait_for(lambda: _transfer_record(tmp_path).get("phase") == "quiescent")
        gen.prepare_transfer(tmp_path)


@pytest.mark.asyncio
async def test_delayed_selected_download_never_falls_back_to_unowned_spawn(tmp_path, monkeypatch):
    gen.begin_transfer(tmp_path)
    gen.prepare_transfer(tmp_path)

    async def unowned(*args, **kwargs):
        pytest.fail("selected download escaped its retired generation")

    monkeypatch.setattr(transport, "_run", unowned)
    monkeypatch.setattr(transport, "_ssh_base", lambda _: ["ssh", "fixture"])
    with pytest.raises(transport.RemoteTransportError, match="freshly prepared"):
        await transport.rsync_selected_from_remote(
            transport.RemoteConnection("target", "localhost", 22, "user", "/remote"),
            "/remote/results",
            tmp_path,
            ["payload"],
            max_file_bytes=100,
        )


@pytest.mark.asyncio
async def test_selected_result_download_uses_supervisor(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    executable = bin_dir / "rsync"
    executable.write_text(
        "#!" + sys.executable + '\nimport sys\nfrom pathlib import Path\nPath(sys.argv[-1], "payload").write_text("received")\n'
    )
    executable.chmod(0o700)
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    gen.begin_transfer(incoming)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(transport, "_ssh_base", lambda _: ["ssh", "fixture"])
    await transport.rsync_selected_from_remote(
        transport.RemoteConnection("target", "localhost", 22, "user", "/remote"),
        "/remote/results",
        incoming,
        ["payload"],
        max_file_bytes=100,
    )
    assert _transfer_record(incoming)["phase"] == "quiescent"
    gen.end_transfer(incoming)
    assert (incoming / "payload").read_text() == "received"


# ---------------------------------------------------------------------------
# 2. Worker status publication, writer fencing, and terminal recovery
# ---------------------------------------------------------------------------


def test_unchanged_status_poll_does_not_republish(tmp_path, monkeypatch):
    envelope = {"job_id": "job", "attempt_id": "attempt", "output_directory": str(tmp_path / "results")}
    worker.atomic_json(tmp_path / worker.ENVELOPE_FILE, envelope)
    worker.atomic_json(tmp_path / worker.STATUS_FILE, worker.base_status(envelope, "running"))
    monkeypatch.setattr(worker, "process_matches", lambda *_: True)
    writes = []
    original = worker._write_atomic_json

    def record(path, value):
        if path.name == worker.STATUS_FILE:
            writes.append(dict(value))
        original(path, value)

    monkeypatch.setattr(worker, "_write_atomic_json", record)
    assert worker.status(tmp_path)["state"] == "running"
    assert worker.status(tmp_path)["state"] == "running"
    assert writes == []
    worker.atomic_json(tmp_path / worker.CANCEL_REQUEST_FILE, {"attempt_id": "attempt"})
    assert worker.status(tmp_path)["state"] == "cancelling"
    assert worker.status(tmp_path)["state"] == "cancelling"
    assert [value["state"] for value in writes] == ["cancelling"]
    assert worker.load_json(tmp_path / worker.STATUS_FILE)["state"] == "cancelling"


def test_quiescence_scans_once_per_pass_and_retains_pid_fence(monkeypatch):
    scans, signals, checked = [], [], []
    identity = {"known_writers": {101: 1, 102: 2}}

    def writers(value):
        scans.append(value)
        return [101, 102] if len(scans) == 1 else []

    def pidfd(name, *args):
        if name == "pidfd_open":
            return os.open(os.devnull, os.O_RDONLY)
        signals.append(args)
        return 0

    def matches(pid, ticks):
        checked.append((pid, ticks))
        return pid == 101

    monkeypatch.setattr(worker, "attempt_writers", writers)
    monkeypatch.setattr(worker, "_pidfd_call", pidfd)
    monkeypatch.setattr(worker, "process_matches", matches)
    monkeypatch.setattr(worker.time, "sleep", lambda _: None)
    assert worker.quiesce_writers(identity)
    assert len(scans) == 2 and len(signals) == 1
    assert checked == [(101, 1), (102, 2)]


def test_worker_launch_restores_only_authenticated_portable_bindings(tmp_path, monkeypatch):
    keys = ("BMS_PORTABLE_INPUT_BINDINGS", "APPTAINERENV_BMS_PORTABLE_INPUT_BINDINGS")
    for bound in (True, False):
        attempt_dir = tmp_path / str(bound)
        source_bundle = attempt_dir / "bundle/source"
        source = attempt_dir / "materialized/source"
        inputs = attempt_dir / "bundle/inputs"
        source_bundle.mkdir(parents=True)
        inputs.mkdir()
        archive = source_bundle / ".bms-source.tar"
        source_files = {
            "scripts/lib/portable_inputs.py": REPO_ROOT / "scripts/lib/portable_inputs.py",
            "scripts/lib/native_diagnostics.py": REPO_ROOT / "scripts/lib/native_diagnostics.py",
        }
        with tarfile.open(archive, "w") as source_archive:
            for arcname, source_file in source_files.items():
                source_archive.add(source_file, arcname=arcname)
        source.mkdir(parents=True)
        with tarfile.open(archive) as source_archive:
            source_archive.extractall(source, filter="data")
        artifact = inputs / "native.txt"
        artifact.write_text("verified native input")
        bindings = inputs / "bindings.json"
        bindings.write_text(
            json.dumps(
                {
                    "schema": "bms.portable-input-bindings.v1",
                    "roots": [str(inputs)],
                    "bindings": [
                        {
                            "path": str(artifact),
                            "reference": {
                                "source_path": "/controller/native.txt",
                                "sha256": worker.sha256_file(artifact),
                                "size_bytes": artifact.stat().st_size,
                            },
                        }
                    ],
                }
            )
        )
        output = attempt_dir / "results"
        script = (
            "import json,os; from pathlib import Path; "
            "from scripts.lib.portable_inputs import resolve_input_path; "
            "values={k:os.environ.get(k) for k in " + repr(keys) + "}; "
            "values['native']=resolve_input_path('/controller/native.txt').read_text() "
            "if values['BMS_PORTABLE_INPUT_BINDINGS'] else None; "
            "Path(" + repr(str(output / "consumed.json")) + ").write_text(json.dumps(values))"
        )
        files = [
            dict(
                relative_path=str(path.relative_to(attempt_dir / "bundle")),
                sha256=worker.sha256_file(path),
                size_bytes=path.stat().st_size,
                mode=path.stat().st_mode & 0o777,
            )
            for path in (archive, artifact, bindings)
        ]
        envelope = {
            "schema": "bms.remote-execution.v1",
            "job_id": "job",
            "attempt_id": str(bound),
            "source_revision": "a" * 40,
            "source_tree": "b" * 40,
            "source_archive_sha256": worker.sha256_file(archive),
            "files": files,
            "command": [sys.executable, "-c", script],
            "working_directory": str(source),
            "output_directory": str(output),
            "environment": {k: str(bindings) for k in keys} if bound else {},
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
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert result.returncode == 0, (result.stdout, result.stderr)
        consumed = json.loads((output / "consumed.json").read_text())
        assert {k: consumed[k] for k in keys} == {k: str(bindings) if bound else None for k in keys}
        assert consumed["native"] == ("verified native input" if bound else None)
        assert worker.status(attempt_dir)["state"] == "succeeded"
        assert not secret.exists()


def test_writer_fence_setsid_orphan(tmp_path):
    from scripts.lib.component_adapter import _owned_group_writers, _stop_processes

    scope = dict(
        BMS_COMPONENT_CONTEXT=str(tmp_path / "context.json"),
        BMS_COMPONENT_JOB_ID="isolated-child",
        BMS_COMPONENT_OUTPUT_DIR=str(tmp_path),
    )
    writer_code = (
        "import os,time; from pathlib import Path; os.setsid(); p=Path('writes'); "
        "p.touch(); print(os.getpid(),flush=True)\n"
        "while True:\n with p.open('a') as f: f.write('x')\n time.sleep(0.02)"
    )
    leader = subprocess.Popen(
        [
            sys.executable,
            "-c",
            'import subprocess,sys; subprocess.Popen([sys.executable,"-c",sys.argv[1]]); sys.stdin.readline()',
            writer_code,
        ],
        cwd=tmp_path,
        env=dict(os.environ, **scope),
        process_group=0,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    fd = None
    try:
        leader._bms_writer_identity = dict(
            boot_id=worker.boot_id(),
            supervisor_pid=leader.pid,
            supervisor_start_ticks=worker.process_start_ticks(leader.pid),
            component_scope=scope,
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
        assert _stop_processes([leader], timeout=0.1)
        assert not _owned_group_writers(leader)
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


def test_writer_fence_reused_owner_pid(tmp_path):
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    try:
        identity = dict(
            boot_id=worker.boot_id(),
            supervisor_pid=process.pid,
            supervisor_start_ticks=worker.process_start_ticks(process.pid) + 1,
        )
        with pytest.raises(RuntimeError, match="identity changed"):
            worker.quiesce_writers(identity, timeout_seconds=0)
        assert process.poll() is None
        identity["component_scope"] = dict(
            BMS_COMPONENT_CONTEXT=str(tmp_path / "context"),
            BMS_COMPONENT_JOB_ID="child",
            BMS_COMPONENT_OUTPUT_DIR=str(tmp_path),
        )
        with pytest.raises(RuntimeError, match="identity changed"):
            worker.quiesce_writers(identity, timeout_seconds=0)
        assert process.poll() is None
        identity["boot_id"] = "prior-boot"
        assert worker.attempt_writers(identity) == []
        assert process.poll() is None
    finally:
        process.kill()
        process.wait(timeout=5)


def test_stale_process_cannot_replace_terminal_status(tmp_path):
    path = tmp_path / worker.STATUS_FILE
    running = {"job_id": "job", "attempt_id": "attempt", "state": "running"}
    worker.atomic_json(path, running)
    script = """
import json, sys
from pathlib import Path
from tools import bms_remote_worker as w
p = Path(sys.argv[1])
v = w.load_json(p)
print("snapshot", flush=True)
sys.stdin.readline()
w.atomic_json(p, v)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert process.stdout.readline().strip() == "snapshot"
    terminal = dict(running, state="succeeded", result_manifest_sha256="a" * 64)
    worker.atomic_json(path, terminal)
    process.communicate("publish\n", timeout=10)
    assert process.returncode == 0
    assert worker.load_json(path) == terminal


def test_status_read_modify_write_is_serialized_across_processes(tmp_path):
    path = tmp_path / worker.STATUS_FILE
    worker.atomic_json(
        tmp_path / worker.ENVELOPE_FILE,
        {"job_id": "job", "attempt_id": "attempt", "output_directory": str(tmp_path / "results")},
    )
    worker.atomic_json(path, {"job_id": "job", "attempt_id": "attempt", "state": "running"})
    poll = """
import sys
from pathlib import Path
from tools import bms_remote_worker as w
first = True
def alive(*_):
    global first
    if first:
        first = False
        print("reading", flush=True)
        sys.stdin.readline()
    return True
w.process_matches = alive
w.status(Path(sys.argv[1]))
"""
    writer_code = """
import sys
from pathlib import Path
from tools import bms_remote_worker as w
print("started", flush=True)
w.atomic_json(Path(sys.argv[1]), {"job_id": "job", "attempt_id": "attempt", "state": "succeeded"})
print("published", flush=True)
"""
    p = subprocess.Popen(
        [sys.executable, "-c", poll, str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert p.stdout.readline().strip() == "reading"
    w = subprocess.Popen([sys.executable, "-c", writer_code, str(path)], stdout=subprocess.PIPE, text=True)
    assert w.stdout.readline().strip() == "started"
    try:
        assert not select.select([w.stdout], [], [], 0.2)[0]
    finally:
        p.communicate("release\n", timeout=10)
        w.communicate(timeout=10)
    assert p.returncode == w.returncode == 0
    assert worker.load_json(path)["state"] == "succeeded"


def test_stale_running_publication_preserves_cancelling_and_owner(tmp_path):
    path = tmp_path / worker.STATUS_FILE
    current = {"job_id": "job", "attempt_id": "attempt", "state": "cancelling", "workflow_pid": 42}
    worker.atomic_json(path, current)
    worker.atomic_json(path, dict(current, state="running", workflow_pid=None))
    assert worker.load_json(path) == current


def test_result_manifest_publication_does_not_add_unmanifested_lock_artifacts(tmp_path):
    worker.atomic_json(tmp_path / worker.RESULT_MANIFEST_FILE, {"artifacts": []})
    assert sorted(p.name for p in tmp_path.iterdir()) == [worker.RESULT_MANIFEST_FILE]


def test_competing_process_writers_use_distinct_temporary_files(tmp_path):
    script = """
import sys
from pathlib import Path
from tools import bms_remote_worker as w
p = Path(sys.argv[1])
for i in range(100):
    w.atomic_json(p, {"writer": sys.argv[2], "n": i})
"""
    path = tmp_path / "receipt.json"
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", script, str(path), str(i)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for i in range(4)
    ]
    results = [(p, p.communicate(timeout=20)) for p in processes]
    assert all(p.returncode == 0 for p, _ in results), results
    assert worker.load_json(path)["n"] == 99
    assert not list(tmp_path.glob("*.tmp"))


def test_reboot_loses_attempt_without_signalling_reused_pid(tmp_path, monkeypatch):
    envelope = {
        "job_id": "job",
        "attempt_id": "attempt",
        "output_directory": str(tmp_path / "results"),
        "schema": "bms.remote-execution.v1",
        "source_revision": "a" * 40,
        "source_tree": "b" * 40,
        "working_directory": str(REPO_ROOT),
    }
    worker.atomic_json(tmp_path / worker.ENVELOPE_FILE, envelope)
    worker.atomic_json(
        tmp_path / worker.STATUS_FILE,
        dict(worker.base_status(envelope, "running"), boot_id="previous-boot", supervisor_pid=123),
    )
    monkeypatch.setattr(
        worker, "process_matches", lambda *_: (_ for _ in ()).throw(AssertionError("old boot PID checked"))
    )
    value = worker.status(tmp_path)
    assert value["state"] == "lost" and value["quiescent"] is True
    assert worker.start(tmp_path) == value


def test_same_boot_owner_loss_retains_uncertain_writers(tmp_path):
    envelope = {"job_id": "job", "attempt_id": "attempt", "output_directory": str(tmp_path / "results")}
    worker.atomic_json(tmp_path / worker.ENVELOPE_FILE, envelope)
    worker.atomic_json(tmp_path / worker.STATUS_FILE, worker.base_status(envelope, "running"))
    value = worker.status(tmp_path)
    assert value["state"] == "lost" and value["quiescent"] is False


def test_abandoned_launch_claim_fails_without_replay(tmp_path, monkeypatch):
    envelope = {
        "schema": "bms.remote-execution.v1",
        "job_id": "job",
        "attempt_id": "attempt",
        "source_revision": "a" * 40,
        "source_tree": "b" * 40,
        "working_directory": str(REPO_ROOT),
        "output_directory": str(tmp_path / "results"),
    }
    (tmp_path / "results").mkdir()
    worker.atomic_json(tmp_path / worker.ENVELOPE_FILE, envelope)
    worker.atomic_json(tmp_path / worker.STATUS_FILE, worker.base_status(envelope, "prepared"))
    worker.atomic_json(tmp_path / "launch-claim.json", {"attempt_id": "attempt", "boot_id": worker.boot_id()})
    monkeypatch.setattr(
        worker.subprocess, "Popen", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("replayed"))
    )
    with (tmp_path / "start.lock").open("a+b") as active_handoff:
        fcntl.flock(active_handoff.fileno(), fcntl.LOCK_EX)
        assert worker.status(tmp_path)["state"] == "prepared"
    value = worker.status(tmp_path)
    assert value["state"] == "failed" and value["quiescent"] is True
    assert value["result_manifest_sha256"] == worker.sha256_file(tmp_path / "results" / worker.RESULT_MANIFEST_FILE)
    assert worker.start(tmp_path)["state"] == "failed"


def test_prestart_diagnostic_failure_does_not_pin_dead_attempt(tmp_path, monkeypatch):
    envelope = {"job_id": "job", "attempt_id": "attempt", "output_directory": str(tmp_path / "results")}
    worker.atomic_json(tmp_path / worker.ENVELOPE_FILE, envelope)
    worker.atomic_json(
        tmp_path / worker.STATUS_FILE,
        dict(worker.base_status(envelope, "failed"), quiescent=True, exit_code=1),
    )
    monkeypatch.setattr(
        worker,
        "_recover_terminal_manifest",
        lambda *_: (_ for _ in ()).throw(RuntimeError("diagnostics unavailable")),
    )
    assert worker.status(tmp_path)["state"] == "failed"
    assert worker.status(tmp_path)["quiescent"] is True


def test_supervisor_joins_detached_grandchild_before_terminal(tmp_path):
    child = tmp_path / "child.json"
    script = (
        "import subprocess,time,json; from pathlib import Path; "
        "p=subprocess.Popen(['sleep','60'], start_new_session=True); "
        "Path(%r).write_text(json.dumps(p.pid)); time.sleep(60)" % str(child)
    )
    envelope = {
        "job_id": "job",
        "attempt_id": "attempt",
        "command": [sys.executable, "-c", script],
        "schema": "bms.remote-execution.v1",
        "source_revision": "a" * 40,
        "source_tree": "b" * 40,
        "working_directory": str(tmp_path),
        "output_directory": str(tmp_path / "results"),
    }
    worker.atomic_json(tmp_path / worker.ENVELOPE_FILE, envelope)
    worker.atomic_json(tmp_path / worker.STATUS_FILE, worker.base_status(envelope, "prepared"))
    owner = subprocess.Popen(
        [sys.executable, worker.__file__, "supervise", "--attempt-dir", str(tmp_path)],
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 10
        while not child.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert child.exists()
        pid = json.loads(child.read_text())
        ticks = worker.process_start_ticks(pid)
        assert ticks is not None
        result = worker.cancel(tmp_path, 30)
        owner.wait(timeout=10)
        assert result["state"] == "cancelled" and result["quiescent"] is True
        assert not worker.process_matches(pid, ticks)
    finally:
        if owner.poll() is None:
            worker.atomic_json(tmp_path / worker.CANCEL_REQUEST_FILE, {"requested_at": worker.utc_now()})
            owner.wait(timeout=45)


@pytest.mark.parametrize("new_bytes", [b"old", b"new"])
def test_cleanup_hashes_only_distinct_files(tmp_path, monkeypatch, new_bytes):
    backup, output = tmp_path / "old", tmp_path / "current"
    for directory in (backup, output):
        directory.mkdir()
    (backup / "shared").write_bytes(b"shared")
    os.link(backup / "shared", output / "shared")
    (backup / "private").write_bytes(b"old")
    (output / "private").write_bytes(new_bytes)
    hashed = []
    digest = hashlib.file_digest

    def count(handle, algorithm):
        hashed.append(Path(handle.name))
        return digest(handle, algorithm)

    monkeypatch.setattr(hashlib, "file_digest", count)
    gen._retire_redundant_previous(backup, output)
    assert hashed == [backup / "private", output / "private"]
    assert backup.exists() == (new_bytes != b"old")
    if backup.exists():
        assert (backup / "shared").samefile(output / "shared")


@pytest.mark.asyncio
@pytest.mark.parametrize("state,reboot", [("running", True), ("prepared", False)])
async def test_recovered_terminal_explicit_return_and_native_download(store, tmp_path, monkeypatch, state, reboot):
    directory = tmp_path / "worker-attempt"
    envelope = attempt(directory, state, reboot=reboot)
    if not reboot:
        worker.atomic_json(directory / worker.CANCEL_REQUEST_FILE, {"attempt_id": "attempt"})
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
        for relative in paths:
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((directory / "results" / relative).read_bytes())

    async def proof(*args, **kwargs):
        assert kwargs == {"diagnostics": True}

    monkeypatch.setattr(ex, "_connection_for_attempt", lambda *_: (None, str(directory)))
    monkeypatch.setattr(ex, "_worker_argv", lambda _, op, *args: [op])
    monkeypatch.setattr(ex, "run_remote", rpc)
    monkeypatch.setattr(ex, "rsync_selected_from_remote", transfer)
    monkeypatch.setattr(ex, "_prove_pull_endpoint", proof)
    monkeypatch.setattr(ex, "RESULT_DISK_RESERVE_BYTES", 0)
    async with store() as session:
        job = await session.get(Job, "job")
        target = await session.get(ExecutionTarget, "target")
        job.execution_bundle_sha256 = worker.sha256_file(worker.envelope_path(directory))
        job.output_dir = str(tmp_path / "untouched-science")
        Path(job.output_dir).mkdir()
        (Path(job.output_dir) / "prior-good").write_text("keep native science")
        job.provenance = dict(
            remote_execution_receipt=dict(
                remote_attempt_dir=str(directory),
                lease_acquired_at=target.lease_acquired_at.isoformat(),
                boot_id=envelope.get("boot_id", "previous-boot"),
                generation=0,
            )
        )
        await session.commit()
        assert await ex.reconcile_remote_job(session, job)
    assert calls == ["status"]
    async with store() as session:
        job = await session.get(Job, "job")
        assert job.status == "failed" and job.remote_state != "failed_integrity"
        rec = job.provenance["remote_execution_receipt"]
        assert rec["state"] == ("lost" if reboot else "cancelled")
        assert rec["result_manifest_sha256"]
        original = (job.status, job.error_message, job.completed_at)
        assert (await session.get(ExecutionTarget, "target")).leased_job_id is None
        (await session.get(ExecutionTarget, "target")).leased_job_id = "successor"
        await session.commit()
        tasks = BackgroundTasks()
        await ex.request_remote_diagnostic_pull(session, job, tasks)
    await tasks()
    async with store() as session:
        job = await session.get(Job, "job")
        assert job.provenance["remote_diagnostics"]["state"] == "returned", job.provenance
        assert (job.status, job.error_message, job.completed_at) == original
        assert (await session.get(ExecutionTarget, "target")).leased_job_id == "successor"
        assert (Path(job.output_dir) / "prior-good").read_text() == "keep native science"
        duplicate = BackgroundTasks()
        await ex.request_remote_diagnostic_pull(session, job, duplicate)
        assert not duplicate.tasks
    before = list(calls)
    async with mounted(store) as client:
        listed = await client.get("/api/jobs/job/remote-artifacts", params={"diagnostics": True})
        assert listed.status_code == 200, listed.text
        rows = listed.json()["artifacts"]
        log = next(row for row in rows if row["relative_path"] == "_remote/recovery/nextflow.log")
        downloaded = await client.get(log["download_url"])
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.text == "failure API_TOKEN=[REDACTED]\n"
    assert calls == before


# ---------------------------------------------------------------------------
# 3. Worker resource observation
# ---------------------------------------------------------------------------

OBSERVER_DRIVER = textwrap.dedent(
    r"""
    import json, os, sys
    from pathlib import Path
    from tools import bms_remote_worker as worker
    from services import resource_usage_evidence as resources
    attempt, fault = Path(sys.argv[1]), sys.argv[2]
    events = []
    class Monitor:
        @classmethod
        def from_remote_execution(cls, **kwargs):
            events.append('construct')
            if fault == 'construct': raise OSError('fixture monitor unavailable')
            return cls()
        def start(self):
            events.append('start')
            if fault == 'start': raise OSError('fixture start failed')
        def stop_sampling(self):
            events.append('stop')
            if fault == 'stop': raise OSError('fixture stop failed')
        def finish(self, **kwargs):
            events.append('finish')
            self.stop_sampling()
            if fault == 'finish': raise OSError('fixture finish failed')
            value = {'complete': fault != 'incomplete', 'fixture_only': True}
            if fault == 'serialize': value['invalid'] = object()
            return value
    resources.WorkflowResourceMonitor = Monitor
    original_open = Path.open
    def opened(path, *args, **kwargs):
        if path.name == '.bms-resource-usage.json' and args and args[0] == 'xb' and fault == 'open':
            events.append('open-failed')
            raise PermissionError('fixture optional receipt unavailable')
        return original_open(path, *args, **kwargs)
    Path.open = opened
    original_fsync = os.fsync
    def sync(fd):
        if fault == 'fsync' and os.readlink('/proc/self/fd/' + str(fd)).endswith('/.bms-resource-usage.json'):
            events.append('fsync-failed')
            raise OSError('fixture optional receipt fsync unavailable')
        return original_fsync(fd)
    os.fsync = sync
    if fault == 'unquiescent': worker.quiesce_writers = lambda *_: False
    try:
        code = worker.supervise(attempt)
    except Exception:
        if fault != 'unquiescent': raise
        code = 90
    finally:
        (attempt / 'observer-events.json').write_text(json.dumps(events))
    raise SystemExit(code)
"""
)


def _prepared_observer_attempt(tmp_path, *, fault, native_exit):
    attempt_dir = tmp_path / "attempt"
    source = attempt_dir / "bundle/source"
    source.mkdir(parents=True)
    archive = source / ".bms-source.tar"
    with tarfile.open(archive, "w"):
        pass
    output = attempt_dir / "results"
    envelope = {
        "schema": "bms.remote-execution.v1",
        "job_id": "fixture-job",
        "attempt_id": str(uuid.uuid4()),
        "source_revision": "a" * 40,
        "source_tree": "b" * 40,
        "source_archive_sha256": worker.sha256_file(archive),
        "files": [
            {
                "relative_path": "source/.bms-source.tar",
                "sha256": worker.sha256_file(archive),
                "size_bytes": archive.stat().st_size,
                "mode": archive.stat().st_mode & 0o777,
            }
        ],
        "command": [
            sys.executable,
            "-c",
            "from pathlib import Path; import sys; "
            + "Path("
            + repr(str(output / "native-fixture.txt"))
            + ').write_text("offline fixture bytes"); '
            + "sys.exit("
            + str(native_exit)
            + ")",
        ],
        "working_directory": str(source),
        "output_directory": str(output),
        "environment": {},
    }
    if fault != "absent":
        envelope["resource_monitor"] = {
            "params": {
                "_global_resource_admission": {
                    "source_revision": envelope["source_revision"],
                    "source_tree": envelope["source_tree"],
                }
            },
            "execution": {
                "generation": 0,
                "attempt": 1,
                "attempt_id": "foreign" if fault == "foreign" else envelope["attempt_id"],
            },
        }
    worker.atomic_json(attempt_dir / worker.ENVELOPE_FILE, envelope)
    worker.prepare(attempt_dir)
    return attempt_dir, output


@pytest.mark.parametrize(
    "fault,native_exit",
    [
        ("absent", 0),
        ("foreign", 0),
        ("start", 0),
        ("finish", 0),
        ("fsync", 0),
        ("valid", 0),
        ("finish", 23),
        ("valid", 23),
    ],
)
def test_optional_observer_failures_preserve_native_exit_and_sealed_results(tmp_path, fault, native_exit):
    attempt_dir, output = _prepared_observer_attempt(tmp_path, fault=fault, native_exit=native_exit)
    result = subprocess.run(
        [sys.executable, "-c", OBSERVER_DRIVER, str(attempt_dir), fault],
        capture_output=True,
        text=True,
        timeout=40,
        start_new_session=True,
    )
    assert result.returncode == native_exit, (result.stdout, result.stderr)
    assert (output / "native-fixture.txt").read_text() == "offline fixture bytes"
    status = worker.load_json(attempt_dir / worker.STATUS_FILE)
    manifest = worker.load_json(output / worker.RESULT_MANIFEST_FILE)
    assert status["state"] == ("succeeded" if native_exit == 0 else "failed")
    assert status["quiescent"] is True
    assert status["exit_code"] == manifest["exit_code"] == native_exit
    assert status["result_manifest_sha256"] == worker.sha256_file(output / worker.RESULT_MANIFEST_FILE)
    assert any(row["relative_path"] == "native-fixture.txt" for row in manifest["artifacts"])
    events = json.loads((attempt_dir / "observer-events.json").read_text())
    if fault in {"absent", "foreign"}:
        assert events == []
    else:
        assert events[0] == "construct"
        if fault != "construct":
            assert "start" in events
        if fault not in {"construct", "start"}:
            assert "finish" in events
    if fault == "open":
        assert "open-failed" in events
    if fault == "fsync":
        assert "fsync-failed" in events
    assert (output / ".bms-resource-usage.json").exists() == (fault == "valid")


def test_optional_observer_does_not_waive_writer_quiescence(tmp_path):
    attempt_dir, output = _prepared_observer_attempt(tmp_path, fault="unquiescent", native_exit=0)
    result = subprocess.run(
        [sys.executable, "-c", OBSERVER_DRIVER, str(attempt_dir), "unquiescent"],
        capture_output=True,
        text=True,
        timeout=40,
        start_new_session=True,
    )
    assert result.returncode == 90, (result.stdout, result.stderr)
    status = worker.load_json(attempt_dir / worker.STATUS_FILE)
    assert status["state"] == "running"
    assert not status["quiescent"]
    assert not (output / worker.RESULT_MANIFEST_FILE).exists()


# ---------------------------------------------------------------------------
# 4. Worker launch environment & checkpoint path mapping
# ---------------------------------------------------------------------------


def _bound_launcher(tmp_path: Path) -> Path:
    launcher = tmp_path / "bound" / "bms-nextflow"
    launcher.parent.mkdir()
    launcher.write_text("#!/bin/sh\n")
    launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR)
    return launcher


def test_launch_environment_applies_and_restores(tmp_path, monkeypatch):
    monkeypatch.delenv("BMS_FIXTURE_NEW", raising=False)
    monkeypatch.setenv("BMS_FIXTURE_OLD", "shell")
    envelope = {"environment": {"BMS_FIXTURE_NEW": "bound", "BMS_FIXTURE_OLD": "bound"}}
    with worker._launch_environment(envelope):
        assert os.environ["BMS_FIXTURE_NEW"] == "bound" and os.environ["BMS_FIXTURE_OLD"] == "bound"
    assert "BMS_FIXTURE_NEW" not in os.environ and os.environ["BMS_FIXTURE_OLD"] == "shell"
    with pytest.raises(RuntimeError):
        with worker._launch_environment({"environment": {"BMS_FIXTURE_NEW": "bad\x00value"}}):
            pass


def test_checkpoint_resume_compiles_with_the_bound_nextflow_launcher(tmp_path, monkeypatch):
    from component_runtime import (
        ComponentRuntime,
        GeneratedInput,
        NativeComponent,
        NativeInvocation,
        SelectedExecutionMetadata,
        SelectedExecutionPlan,
        SourceIdentity,
        canonical_bytes,
    )
    from services import nextflow

    monkeypatch.syspath_prepend(str(REPO_ROOT))
    from scripts.open_stage_gate import open_component_gate

    launcher = _bound_launcher(tmp_path)
    monkeypatch.delenv("BMS_NEXTFLOW_BIN", raising=False)
    monkeypatch.delenv("BMS_NEXTFLOW_EXECUTABLE", raising=False)
    identity = SourceIdentity(revision="a" * 40, tree="b" * 40)
    runtime = ComponentRuntime(
        tmp_path / "ledger.sqlite",
        artifact_root=tmp_path,
        attempt_id="attempt",
        root_job_id="root",
        target_id="worker",
        lease_id="lease",
        source_identity=identity.__dict__,
    )
    candidates = tmp_path / "candidates"
    candidates.mkdir()
    (candidates / "one.pdb").write_text("native fixture")
    checkpoint = open_component_gate(
        runtime, job_id="root", stage="review", payload={}, directories={"candidate": candidates}
    )
    runtime.claim_root(owner_id="owner", boot_id="boot")
    runtime.set_root_state("paused", owner_id="owner", boot_id="boot", quiescent=True)
    devices = [dict(gpu_index=3, gpu_uuid="GPU-worker")]
    previous = dict(
        gpu_ids=[3], required=dict(cpus=1, memory_bytes=1, scratch_bytes=999999), admission=dict(devices=devices)
    )
    runtime.context = dict(
        target_id="worker",
        resources=previous,
        artifact_root=str(tmp_path),
        parent=dict(id="root", model_id="fixture", mode="run", params={}, output_dir=str(tmp_path)),
    )
    component = NativeComponent(
        component_key="native",
        authority="fixture:native",
        selection_json=b"{}",
        resources_json=canonical_bytes(dict(cpus=dict(value=4), memory=dict(value="12 GB"), gpu=dict(count=1))),
    )
    metadata = SelectedExecutionMetadata("fixture", "fixture", (component,), (), (), (), (), b"{}", None, None, ())
    plan = SelectedExecutionPlan(
        identity, "fixture", "fixture", "run", "fixture.nf", b"{}", b"{}", canonical_bytes({"out_dir": str(tmp_path)}), metadata
    )
    admission = dict(
        schema="bms.target-resource-admission.v1",
        execution_target_id="worker",
        devices=devices,
        required=dict(cpus=1, memory_bytes=1, scratch_bytes=0),
        available=dict(cpus=8, memory_bytes=16 * 1024**3, scratch_bytes=3),
    )
    worker.atomic_json(worker.envelope_path(tmp_path), {"environment": {"BMS_NEXTFLOW_EXECUTABLE": str(launcher)}})
    status = dict(attempt_id="attempt", boot_id="boot", state="awaiting_input", quiescent=True)
    worker.atomic_json(worker.status_path(tmp_path), status)
    monkeypatch.setattr(worker, "status", lambda _, **kwargs: status)
    monkeypatch.setattr(worker, "boot_id", lambda: "boot")
    monkeypatch.setattr(worker, "_component_checkpoint_runtime", lambda _: runtime)
    monkeypatch.setattr(worker.subprocess, "Popen", lambda *a, **kw: None)
    resolved = []

    def compile_edge(context, checkpoint_, decision):
        resolved.append(nextflow.resolve_nextflow_executable())
        return replace(
            NativeInvocation.capture(
                model_id="fixture",
                mode="run",
                command=["never-science"],
                requested={},
                effective={},
                native_parameters={"out_dir": str(tmp_path)},
                entrypoint="fixture.nf",
                generated_inputs=[GeneratedInput("new.json", b"new")],
            ),
            source_identity=identity,
            execution_plan=plan,
        )

    monkeypatch.setattr(nextflow, "compile_component_checkpoint_continuation", compile_edge)
    worker.checkpoint_control(
        tmp_path,
        attempt_id="attempt",
        expected_boot_id="boot",
        lease_id="lease",
        operation_id="review-op",
        checkpoint_id="root:review",
        checkpoint_sha256=checkpoint["checkpoint_sha256"],
        decision={"continue": True},
        continuation_lease_id="new-lease",
        resource_admission=admission,
    )
    assert resolved == [str(launcher.resolve())]
    assert "BMS_NEXTFLOW_EXECUTABLE" not in os.environ


def test_checkpoint_context_is_placed_with_the_launch_path_map():
    envelope = {
        "path_map": {
            "/home/example/.biomodstack-dev": "/root/bms/attempts/a/data",
            "/home/example/.biomodstack-dev/bms_results/job": "/root/bms/attempts/a/results",
            "/home/example/code": "/root/bms/attempts/a/materialized/source",
        }
    }
    context = {
        "artifact_root": "/root/bms/attempts/a/results",
        "parent": {
            "id": "job",
            "output_dir": "/root/bms/attempts/a/results",
            "params": {
                "out_dir": "/home/example/.biomodstack-dev/bms_results/job",
                "code_root": "/home/example/code",
                "data_root": "/home/example/.biomodstack-dev",
                "msa_cache_dir": "/home/example/.biomodstack-dev/msa_cache",
                "plr_designable_positions": "A30-40",
                "gpus": 1,
                "paths": ["/home/example/code/x", "relative/y", "/elsewhere/../z"],
            },
        },
    }
    placed = worker._placed_checkpoint_context(envelope, context)
    params = placed["parent"]["params"]
    assert params["out_dir"] == "/root/bms/attempts/a/results"
    assert params["code_root"] == "/root/bms/attempts/a/materialized/source"
    assert params["data_root"] == "/root/bms/attempts/a/data"
    assert params["msa_cache_dir"] == "/root/bms/attempts/a/data/msa_cache"
    assert params["plr_designable_positions"] == "A30-40" and params["gpus"] == 1
    assert params["paths"] == ["/root/bms/attempts/a/materialized/source/x", "relative/y", "/elsewhere/../z"]
    assert context["parent"]["params"]["out_dir"].startswith("/home/example")
    assert placed["parent"]["output_dir"] == context["parent"]["output_dir"]
    assert placed["artifact_root"] == context["artifact_root"]


# ---------------------------------------------------------------------------
# 5. Metadata-only worker activity projection
# ---------------------------------------------------------------------------


@pytest.fixture
def activity(tmp_path):
    root = tmp_path / "results" / ".bms-stage-receipts"
    root.mkdir(parents=True)
    identity = dict(job_id="job-one", attempt_id=str(uuid.uuid4()))
    (tmp_path / "execution-envelope.json").write_text(json.dumps({**identity, "output_directory": str(root.parent)}))
    payload = dict(schema="bms.remote-stage-receipt.v1", **identity, stage="protenix", status="start", outputs=[])
    path = root / "protenix.start.json"
    path.write_text(json.dumps(payload))
    return tmp_path, identity, path, payload


def test_activity_projects_no_payload_or_scientific_results(activity):
    root, identity, path, payload = activity
    result = worker.workflow_activity(root, identity)
    assert result["stage"] == "protenix"
    assert result["state"] == "started"
    assert set(result) == {"stage", "state", "updated_at"}
    payload.update(status="complete", outputs=["secret-biological-result.cif"])
    path.unlink()
    path.with_name("protenix.terminal.json").write_text(json.dumps(payload))
    result = worker.workflow_activity(root, identity)
    assert result["state"] == "completed"
    assert "secret-biological" not in json.dumps(result)


@pytest.mark.parametrize(
    "key,value",
    [
        ("job_id", "wrong"),
        ("attempt_id", "wrong"),
        ("stage", "../secret"),
        ("status", "invented"),
        ("extra", True),
        ("outputs", "wrong"),
    ],
)
def test_activity_rejects_stale_or_invalid_receipts(activity, key, value):
    root, identity, path, payload = activity
    payload[key] = value
    path.write_text(json.dumps(payload))
    assert worker.workflow_activity(root, identity) is None


def test_activity_rejects_symlinks_and_oversized_receipts(activity, tmp_path):
    root, identity, path, payload = activity
    target = tmp_path / "external.json"
    target.write_text(json.dumps(payload))
    path.unlink()
    path.symlink_to(target)
    assert worker.workflow_activity(root, identity) is None
    path.unlink()
    path.write_bytes(b" " * 65537)
    assert worker.workflow_activity(root, identity) is None


@pytest.mark.parametrize("fault", ["missing", "invalid_json", "not_object", "missing_root", "relative_root"])
def test_unknown_activity_authority_is_unavailable_not_execution_failure(activity, fault):
    root, identity, _, _ = activity
    envelope = root / "execution-envelope.json"
    if fault == "missing":
        envelope.unlink()
    elif fault == "invalid_json":
        envelope.write_text("{")
    elif fault == "not_object":
        envelope.write_text("[]")
    else:
        value = dict(identity)
        if fault == "relative_root":
            value["output_directory"] = "."
        envelope.write_text(json.dumps(value))
    assert worker.workflow_activity(root, identity) is None


@pytest.mark.parametrize("foreign", ["outside", "relative", "symlink"])
def test_activity_never_borrows_another_root(activity, foreign):
    root, identity, path, payload = activity
    target = root / "foreign"
    receipts = target / ".bms-stage-receipts"
    receipts.mkdir(parents=True)
    (receipts / path.name).write_text(json.dumps(payload))
    selected = str(target)
    if foreign == "relative":
        selected = "foreign"
    elif foreign == "symlink":
        alias = root / "results" / "aliased"
        alias.symlink_to(target, target_is_directory=True)
        selected = str(alias)
    assert worker.workflow_activity(root, dict(identity, native_output_directory=selected)) is None


def test_current_generation_activity_does_not_reuse_original_stage(activity):
    root, identity, path, payload = activity
    current = root / "results/generations/2"
    receipts = current / ".bms-stage-receipts"
    receipts.mkdir(parents=True)
    (receipts / "current.start.json").write_text(json.dumps(dict(payload, stage="current")))
    result = worker.workflow_activity(root, dict(identity, native_output_directory=str(current)))
    assert result["stage"] == "current"
    assert path.exists()


def test_status_reuses_its_envelope_without_redundant_observation_reads(activity, monkeypatch):
    root, _, _, _ = activity
    envelope = worker.load_json(root / worker.ENVELOPE_FILE)
    worker.atomic_json(root / worker.STATUS_FILE, worker.base_status(envelope, "running"))
    original = worker.load_json
    reads = []

    def read(path):
        reads.append(path)
        return original(path)

    monkeypatch.setattr(worker, "load_json", read)
    monkeypatch.setattr(worker, "process_matches", lambda *_: True)
    value = worker.status(root)
    assert value["state"] == "running" and value["quiescent"] is False
    assert value["activity"]["stage"] == "protenix"
    assert reads.count(root / worker.ENVELOPE_FILE) == 1


def test_unavailable_activity_never_waives_control_identity(activity):
    root, identity, _, _ = activity
    envelope = worker.load_json(root / worker.ENVELOPE_FILE)
    worker.atomic_json(root / worker.STATUS_FILE, worker.base_status(envelope, "running"))
    (root / worker.ENVELOPE_FILE).write_text(json.dumps(dict(identity, attempt_id="foreign")))
    with pytest.raises(RuntimeError, match="identity mismatch"):
        worker.status(root)


def test_terminal_status_never_carries_stale_activity(activity):
    root, identity, _, _ = activity
    value = {**identity, "state": "failed", "activity": {"stage": "stale"}}
    (root / "execution-envelope.json").write_text(json.dumps(identity))
    (root / "status.json").write_text(json.dumps(value))
    assert "activity" not in worker.status(root)


def test_log_status_hint_only_omits_activity(activity):
    root, _, _, _ = activity
    state = worker.base_status(worker.load_json(root / worker.ENVELOPE_FILE), "running")
    state.update(supervisor_pid=os.getpid(), supervisor_start_ticks=worker.process_start_ticks(os.getpid()))
    worker.atomic_json(root / worker.STATUS_FILE, state)
    command = [worker.__file__, "status", "--attempt-dir", str(root)]

    def observe(*options):
        return json.loads(subprocess.check_output([sys.executable, *options, *command]))

    ordinary = observe()
    assert ordinary.pop("activity")["stage"] == "protenix"
    assert ordinary["state"] == "running" and not ordinary["quiescent"]
    assert observe("-Xbms_no_activity") == ordinary


# ---------------------------------------------------------------------------
# 6. Userspace container backend qualification & bootstrap install safety
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("apptainer_ok", [True, False])
def test_selected_backend_executes_only_canonical_sif(tmp_path, monkeypatch, apptainer_ok):
    root = tmp_path / "managed-assets/v1"
    release = root / "releases/generation"
    image = tmp_path / "cache/runtime-images/objects/sha256/digest/runtime.sif"
    calls = []
    installs = []
    monkeypatch.setattr(managed, "canonical_probe_image", lambda *args: image)
    probes = []

    def qualify(*args):
        probes.append(args)
        return "BMS_NEXTFLOW_INTERPRETERS_OK"

    monkeypatch.setattr(managed, "qualify_nextflow", qualify)

    def run(argv, **kwargs):
        if argv[0] == "bash":
            installs.append(argv)
            return SimpleNamespace(returncode=0)
        calls.append((argv, kwargs))
        ok = apptainer_ok or argv[0] == str(release / "bin/bms-container")
        return SimpleNamespace(returncode=0 if ok else 1, stdout="BMS_CUDA_OK\n" if ok else "", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    result = managed.qualify_container(root, release, {})
    assert result["backend"] == ("apptainer" if apptainer_ok else "udocker")
    assert result["nextflow"] == "BMS_NEXTFLOW_INTERPRETERS_OK"
    assert len(probes) == 1 and probes[0][2] == image
    assert len(calls) == (1 if apptainer_ok else 2)
    assert len(installs) == (0 if apptainer_ok else 1)
    if installs:
        assert installs[0] == ["bash", str(release / "lib/bootstrap_worker.sh"), "udocker", str(tmp_path)]
    for argv, _ in calls:
        assert argv[1:4] == ["exec", "--nv", str(image)]
        assert not any(value.startswith("docker://") for value in argv)
    if not apptainer_ok:
        env = calls[-1][1]["env"]
        assert env["BMS_UDOCKER"] == str(tmp_path / "tools/udocker-1.3.17-bms3/bin/udocker")
        assert env["UDOCKER_BIN"] == str(tmp_path / "tools/udocker-1.3.17-bms3/engines/bin")
        assert env["UDOCKER_LIB"] == str(tmp_path / "tools/udocker-1.3.17-bms3/engines/lib")
        assert env["BMS_CONTAINER_WORK_ROOT"] == str(tmp_path / "container-workspaces")
        assert env["BMS_RUNTIME_IMAGE_STORE"] == str(tmp_path / "cache/runtime-images")
        assert env["BMS_NEXTFLOW_EXECUTABLE"] == str(release / "bin/bms-nextflow")
        assert "PATH" not in env


def test_no_backend_success_is_not_qualification(tmp_path, monkeypatch):
    monkeypatch.setattr(managed, "canonical_probe_image", lambda *args: tmp_path / "canonical.sif")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout=""))
    with pytest.raises(ValueError, match="CUDA container verification failed"):
        managed.qualify_container(tmp_path / "managed-assets/v1", tmp_path / "generation", {})


@pytest.mark.parametrize(
    "backend,fault",
    [
        ("apptainer", None),
        ("udocker", None),
        ("udocker", "host"),
        ("udocker", "cuda"),
        ("apptainer", "marker"),
        ("udocker", "missing_task"),
        ("apptainer", "interpreter"),
        ("udocker", "exit"),
    ],
)
def test_nextflow_qualification_requires_interpreted_container_outputs(tmp_path, monkeypatch, backend, fault):
    root = tmp_path / "managed-assets/v1"
    release = root / "releases/generation"
    helper = release / "lib/scripts/lib/container_runtime.py"
    helper.parent.mkdir(parents=True)
    shutil.copyfile(REPO_ROOT / "scripts/lib/container_runtime.py", helper)
    image = tmp_path / "canonical.sif"
    env = dict(
        managed.container_environment(tmp_path, release, backend),
        NXF_OFFLINE="true",
        NXF_VER="25.10.1",
        NXF_HOME=str(release / "nextflow/home"),
    )
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        temp = kwargs["cwd"]
        assert temp.is_relative_to(root) and not temp.is_relative_to(release)
        assert argv[0] == str(release / "bin/bms-nextflow")
        assert argv[argv.index("-C") + 1] == str(temp / "nextflow.config")
        assert all(kwargs["env"][key] == value for key, value in env.items())
        assert kwargs["env"]["BMS_COMPONENT_OUTPUT_DIR"] == str(temp)
        assert kwargs["env"]["BMS_COMPONENT_CONTEXT"] == "critical-nextflow-probe"
        assert kwargs["start_new_session"] and kwargs["stdout"] == subprocess.PIPE
        pipeline = (temp / "main.nf").read_text()
        assert "#!/bin/bash" in pipeline and "#!/usr/bin/env python" in pipeline
        assert "PROBE_HEADERLESS" in pipeline and "libcuda.so.1" in pipeline
        assert ("BMS_EXECUTING_IMAGE" in pipeline) == (backend == "udocker")
        config = (temp / "nextflow.config").read_text()
        assert f'{"singularity" if backend == "udocker" else "apptainer"}.enabled = true' in config
        assert "process.containerOptions = '--nv'" in config
        assert "task-shell" not in config and "docker://" not in pipeline + config
        assert "-with-trace" not in argv
        for name in ("BASH", "PYTHON", "HEADERLESS"):
            if fault == "missing_task" and name == "PYTHON":
                continue
            task = temp / "work/00" / name
            task.mkdir(parents=True)
            engine = "singularity" if backend == "udocker" else "apptainer"
            command = (
                "/bin/bash .command.sh"
                if fault == "host"
                else f"{engine} exec --nv {image} /bin/bash .command.sh"
            )
            (task / ".command.run").write_text(command)
            lines = [
                f'BMS_NEXTFLOW_{name if fault != "interpreter" else "BASH"}_OK',
                "BMS_CUDA_OK" if fault != "cuda" else "NO_CUDA",
                str(image) if fault != "marker" else "host",
            ]
            (task / "result.txt").write_text("\n".join(lines))
        return SimpleNamespace(
            pid=123,
            returncode=1 if fault == "exit" else 0,
            stdout=None,
            communicate=lambda timeout: ("probe diagnostic", None),
            wait=lambda timeout: 0,
        )

    monkeypatch.setattr(worker, "process_start_ticks", lambda pid: 456)
    monkeypatch.setattr(worker, "attempt_writers", lambda identity: [])

    def quiesce(identity, timeout_seconds):
        assert identity["supervisor_pid"] == 123
        assert identity["supervisor_start_ticks"] == 456
        assert identity["boot_id"] == worker.boot_id()
        assert Path(identity["component_scope"]["BMS_COMPONENT_OUTPUT_DIR"]).is_dir()
        return True

    monkeypatch.setattr(worker, "quiesce_writers", quiesce)
    monkeypatch.setattr(subprocess, "Popen", run)
    if fault:
        with pytest.raises((ValueError, subprocess.CalledProcessError)):
            managed.qualify_nextflow(root, release, image, env)
    else:
        assert managed.qualify_nextflow(root, release, image, env) == "BMS_NEXTFLOW_INTERPRETERS_OK"
    assert len(calls) == 1
    assert list(root.glob(".nextflow-probe-*")) == []
    assert not list(release.rglob(".command.run"))
    assert not list(release.rglob("__pycache__"))


@pytest.fixture
def nextflow_probe_inputs(tmp_path):
    root = tmp_path / "managed-assets/v1"
    release = root / "releases/generation"
    helper = release / "lib/scripts/lib/container_runtime.py"
    helper.parent.mkdir(parents=True)
    shutil.copyfile(REPO_ROOT / "scripts/lib/container_runtime.py", helper)
    return root, release, tmp_path / "canonical.sif", {"BMS_CONTAINER_BACKEND": "apptainer"}


def test_standalone_probe_loads_published_writer_without_bytecode(nextflow_probe_inputs):
    root, release, image, env = nextflow_probe_inputs
    runner = release / "runner/bms_remote_worker.py"
    runner.parent.mkdir()
    shutil.copyfile(Path(managed.__file__).with_name("bms_remote_worker.py"), runner)
    spec = importlib.util.spec_from_file_location("standalone_managed_probe", managed.__file__)
    assert spec is not None and spec.loader is not None
    standalone = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(standalone)
    with pytest.raises(ValueError, match="critical_nextflow_execution_error"):
        standalone.qualify_nextflow(PurePosixPath(root), PurePosixPath(release), image, env)
    assert not list(root.glob(".nextflow-probe-*"))
    assert not list(release.rglob("__pycache__"))


@pytest.mark.parametrize(
    "fault,cleanup",
    [
        ("timeout", "ok"),
        ("timeout", "false"),
        ("io", "unknown"),
        ("exit", "reap"),
        ("spawn", "unknown"),
    ],
)
def test_nextflow_probe_retains_unknown_writers(nextflow_probe_inputs, monkeypatch, fault, cleanup):
    root, release, image, env = nextflow_probe_inputs
    events = []

    def communicate(timeout):
        assert timeout == 300
        events.append("communicate")
        if fault == "timeout":
            raise subprocess.TimeoutExpired("probe", timeout, output=b"x" * 10000 + b"actionable tail")
        if fault == "io":
            raise OSError("communicate failed")
        return "x" * 10000 + "actionable tail", None

    def wait(timeout):
        events.append("reap")
        if cleanup == "reap":
            raise subprocess.TimeoutExpired("reap", timeout)

    def popen(*args, **kwargs):
        if fault == "spawn":
            raise OSError("launcher missing")
        return SimpleNamespace(pid=123, returncode=1, stdout=None, communicate=communicate, wait=wait)

    def quiesce(identity, timeout_seconds):
        events.append("quiesce")
        assert Path(identity["component_scope"]["BMS_COMPONENT_OUTPUT_DIR"]).exists()
        if cleanup == "unknown":
            raise RuntimeError("owner identity unknown")
        return cleanup != "false"

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(worker, "process_start_ticks", lambda pid: 456)
    monkeypatch.setattr(worker, "attempt_writers", lambda identity: [])
    monkeypatch.setattr(worker, "quiesce_writers", quiesce)
    with pytest.raises(ValueError) as caught:
        managed.qualify_nextflow(root, release, image, env)
    retained = list(root.glob(".nextflow-probe-*"))
    if fault != "spawn" and cleanup != "ok":
        assert len(retained) == 1 and (retained[0] / "main.nf").exists()
        assert "quiescence_unknown" in str(caught.value) and str(retained[0]) in str(caught.value)
    else:
        assert not retained
        if fault in {"timeout", "exit"}:
            assert "actionable tail" in str(caught.value) and len(str(caught.value)) < 4300
    if fault != "spawn":
        assert events[:2] == ["communicate", "quiesce"]
        assert ("reap" in events) == (cleanup in {"ok", "reap"})
    else:
        assert events == []


@pytest.mark.parametrize("fault", ["timeout", "io", "orphan"])
def test_nextflow_probe_real_scoped_children_stop_before_cleanup(nextflow_probe_inputs, monkeypatch, fault):
    root, release, image, env = nextflow_probe_inputs
    real_popen, real_remove = subprocess.Popen, shutil.rmtree
    processes, identities = [], []
    real_quiesce = worker.quiesce_writers

    def quiesce(identity, timeout_seconds):
        identities.append(identity)
        assert len(worker.attempt_writers(identity)) >= (1 if fault == "orphan" else 2)
        return real_quiesce(identity, timeout_seconds=timeout_seconds)

    def popen(command, **kwargs):
        script = (
            "import subprocess,sys,time\n"
            'p=subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"], '
            "start_new_session=True)\n"
            "print(p.pid, flush=True)\n"
            f'time.sleep({0.1 if fault == "orphan" else 60})\n'
        )
        proc = real_popen([sys.executable, "-c", script], **kwargs)
        processes.append(proc)
        real_communicate = proc.communicate

        def communicate(timeout):
            assert timeout == 300
            if fault == "io":
                assert proc.stdout.readline().strip().isdigit()
                raise OSError("injected pipe failure")
            return real_communicate(timeout=0.5)

        proc.communicate = communicate
        return proc

    def remove(path, *args, **kwargs):
        if Path(path).name.startswith(".nextflow-probe-"):
            assert identities and worker.attempt_writers(identities[-1]) == []
            assert processes[0].returncode is not None
        return real_remove(path, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(worker, "quiesce_writers", quiesce)
    monkeypatch.setattr(shutil, "rmtree", remove)
    try:
        with pytest.raises(ValueError, match="critical_nextflow_(timeout|execution_error)"):
            managed.qualify_nextflow(root, release, image, env)
        assert len(identities) == 1 and not list(root.glob(".nextflow-probe-*"))
    finally:
        if identities:
            real_quiesce(identities[-1], timeout_seconds=0)
        for proc in processes:
            proc.wait(timeout=5)


def test_nextflow_failure_after_direct_cuda_is_not_backend_qualification(tmp_path, monkeypatch):
    monkeypatch.setattr(managed, "canonical_probe_image", lambda *args: tmp_path / "canonical.sif")
    monkeypatch.setattr(
        subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="BMS_CUDA_OK\n")
    )

    def fail(*args):
        raise ValueError("critical_nextflow_host_interpreter")

    monkeypatch.setattr(managed, "qualify_nextflow", fail)
    with pytest.raises(ValueError, match="critical_nextflow_host_interpreter"):
        managed.qualify_container(tmp_path / "managed-assets/v1", tmp_path / "generation", {})


def test_bootstrap_does_not_gate_namespace_policy():
    source = BOOTSTRAP_SH.read_text()
    assert "unshare" not in source
    embedded = source.split("<<'PY_INSTALL'\n", 1)[1].split("\nPY_INSTALL", 1)[0]
    compile(embedded, "bootstrap-upstream-installer", "exec")


def test_upstream_checksum_failure_publishes_nothing(tmp_path, monkeypatch):
    source = BOOTSTRAP_SH.read_text()
    embedded = source.split("<<'PY_INSTALL'\n", 1)[1].split("\nPY_INSTALL", 1)[0]
    artifact = REPO_ROOT / "containers/transport/proot/proot-x86_64-4_8_0"
    monkeypatch.setattr(sys, "argv", ["installer", str(tmp_path), str(artifact)])
    monkeypatch.setattr(urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(b"wrong upstream bytes"))
    with pytest.raises(ValueError, match="upstream checksum mismatch"):
        exec(compile(embedded, "bootstrap-upstream-installer", "exec"), {})
    assert not (tmp_path / "tools/udocker-1.3.17-bms3").exists()
    assert not list((tmp_path / "tools").iterdir())


def test_probe_publication_uses_canonical_lease_and_recovers_receipt(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(REPO_ROOT))
    root = tmp_path / "managed-assets/v1"
    root.mkdir(parents=True)
    calls = []

    def pull(argv, **kwargs):
        calls.append(argv)
        assert argv[:3] == ["apptainer", "pull", "--disable-cache"]
        assert argv[-1] == managed.PROBE_OCI
        Path(argv[3]).write_bytes(b"opaque pinned image acquisition fixture")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", pull)
    release = root / "releases/generation"
    image = managed.canonical_probe_image(root, release)
    assert image.is_relative_to(tmp_path / "cache/runtime-images/objects/sha256")
    assert managed.canonical_probe_image(root, release) == image
    (root / "probe-image.json").unlink()
    assert managed.canonical_probe_image(root, release) == image
    assert len(calls) == 1
    assert list(root.rglob("*.sif")) == []
    from scripts.lib.runtime_image_lifecycle import load_state

    assert len(load_state(tmp_path / "cache/runtime-images")["leases"]) == 1


# ---------------------------------------------------------------------------
# 7. Bootstrap setup qualification & MSA provider state checks
# ---------------------------------------------------------------------------


def _write_executable(path, source):
    path.write_text(source)
    path.chmod(0o755)


@pytest.mark.parametrize(
    "version,mode",
    [
        ((3, 8), "check"),
        ((3, 10), "install"),
        ((3, 11), "check"),
        ((3, 12), "install"),
        (None, "check"),
    ],
)
def test_bootstrap_qualifies_python_before_any_setup(tmp_path, version, mode):
    tools = tmp_path / "bin"
    tools.mkdir()
    actions = tmp_path / "actions"
    env = {**os.environ, "PATH": str(tools), "ACTIONS": str(actions)}
    for name in ("nvidia-smi", "rsync", "tar", "sha256sum", "curl", "apptainer", "unsquashfs"):
        _write_executable(tools / name, "#!/bin/sh\nexit 0\n")
    _write_executable(tools / "id", '#!/bin/sh\nprintf "0\\n"\n')
    _write_executable(tools / "uname", '#!/bin/sh\nprintf "x86_64\\n"\n')
    _write_executable(tools / "java", '#!/bin/sh\nprintf \'openjdk version "17.0.1"\\n\'\n')
    (tools / "grep").symlink_to("/usr/bin/grep")
    for name in ("apt-get", "mkdir", "chown"):
        _write_executable(tools / name, '#!/bin/sh\nprintf "mutation\\n" >> "$ACTIONS"\nexit 99\n')
    if version is not None:
        _write_executable(
            tools / "python3",
            f"#!{sys.executable}\nimport sys\n"
            f"sys.version_info = {version!r}\nif sys.argv[1] == \"-c\": exec(sys.argv[2])\n",
        )
    compatible = version is not None and version >= (3, 11)
    worker_dir = tmp_path / "worker"
    if compatible:
        worker_dir.mkdir()
    shell = '.() { [ "$1" = /etc/os-release ] || exit 99; ID=ubuntu; }; source "$@"'
    result = subprocess.run(
        ["/bin/bash", "-c", shell, "bootstrap-fixture", str(BOOTSTRAP_SH), mode, str(worker_dir)],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == (0 if compatible else 20), result.stdout + result.stderr
    if not compatible:
        from services.remote_execution.transport import _controlled_remote_failure

        message = _controlled_remote_failure(result.stdout)
        assert message and "System python3 3.11 or newer is required" in message
    assert not actions.exists()


def test_supported_python_runs_helper_admission_and_transport(critical_package, monkeypatch, tmp_path):
    python = os.environ.get("BMS_TEST_HELPER_PYTHON", sys.executable)
    version = subprocess.check_output([python, "-c", "import sys; print(sys.version_info[:2])"], text=True)
    assert version.strip() in ("(3, 11)", "(3, 12)", "(3, 13)", "(3, 14)")
    manifest, _, _, worker_root = critical_package
    _, _, root = install_critical_fixture(critical_package, monkeypatch)
    env = os.environ.copy()
    command = [
        python,
        str(API_ROOT / "tools/bms_managed_runtime.py"),
        "--root",
        str(root),
        "--cache-helper",
        str(API_ROOT / "tools/bms_artifact_cache.py"),
    ]

    def call(action, **fields):
        result = subprocess.run(
            command, input=json.dumps(dict(action=action, **fields)), text=True, capture_output=True, env=env, timeout=20
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout)

    boot = call("boot")["boot_id"]
    assert call("admit", manifest=manifest, boot_id=boot)["boot_id"] == boot
    connection = transport.RemoteConnection(
        target_id="fixture", host="fixture.invalid", port=22, username="fixture", remote_root=str(worker_root)
    )
    for mode in ("run", "quiesce"):
        argv = transport._provision_argv(
            connection,
            "setup-qualification",
            mode,
            [python, "-c", 'print("fixture-payload")'] if mode == "run" else [],
        )
        assert argv[0] == "python3"
        result = subprocess.run([python, *argv[1:]], capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stdout + result.stderr
        if mode == "run":
            assert result.stdout.strip() == "fixture-payload"
        else:
            assert json.loads(result.stdout)["quiescent"] is True


@pytest.mark.parametrize(
    "kind,blocker",
    [
        ("valid", None),
        ("missing_parents", None),
        ("file", "must be a directory"),
        ("symlink", "must not traverse symlinks"),
        ("parent_symlink", "must not traverse symlinks"),
        ("public", "service-owned"),
        ("wrong_uid", "service-owned"),
        ("unwritable", "not writable"),
        ("parent_unwritable", "not writable"),
        ("parent_file", "not writable"),
    ],
)
def test_colabfold_checks_actual_outer_state_without_mutation(tmp_path, monkeypatch, kind, blocker):
    state = tmp_path / "outer-state"
    if kind in ("valid", "public", "unwritable", "wrong_uid"):
        state.mkdir(mode=0o700)
    elif kind == "file":
        state.write_text("not a directory")
    elif kind == "symlink":
        state.symlink_to(tmp_path)
    elif kind == "parent_symlink":
        state.symlink_to(tmp_path)
        state = state / "not-created"
    elif kind == "parent_file":
        state.write_text("not a directory")
        state = state / "not-created"
    else:
        state = state / "missing-parent" / "state"
    if kind == "public":
        state.chmod(0o777)
    if kind == "wrong_uid":
        original = Path.stat

        def wrong_uid(path, *args, **kwargs):
            info = original(path, *args, **kwargs)
            if path == state:
                fields = list(info)
                fields[4] += 1
                return os.stat_result(fields)
            return info

        monkeypatch.setattr(Path, "stat", wrong_uid)
    if kind in ("unwritable", "parent_unwritable"):
        original = os.access
        blocked = state if kind == "unwritable" else tmp_path
        monkeypatch.setattr(os, "access", lambda path, mode: False if Path(path) == blocked else original(path, mode))
    cache_dir, inner = tmp_path / "cache", tmp_path / "inner"
    cache_dir.mkdir(mode=0o700)
    inner.mkdir(mode=0o700)
    monkeypatch.setattr(msa_setup, "cache_root", lambda: cache_dir)
    monkeypatch.setenv("BMS_MSA_API_STATE_ROOT", str(inner))
    config = tmp_path / "controller.json"
    config.write_text(
        json.dumps(
            dict(
                machine_id=Path("/etc/machine-id").read_text().strip(),
                qualified_single_egress=True,
                egress_identity="private-fixture-egress",
                role="msa_controller",
                state_dir=str(state),
            )
        )
    )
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
    assert provider["authentication"] == "not_required"
    assert provider["live_acceptance"] == "not_checked_by_setup"
    assert set(tmp_path.rglob("*")) == before
    assert not any(
        value in json.dumps(result) for value in (str(state), "private-fixture-egress", "private-fixture-key")
    )


# ---------------------------------------------------------------------------
# 8. Vast VM cache startup template
# ---------------------------------------------------------------------------


def _template_fields(**kwargs):
    return render_vm_cache_template_fields(helper_bytes=CACHE_TOOL.read_bytes(), helper_url=CACHE_HELPER_URL, **kwargs)


def _template_transport(tmp_path, payload=None):
    payload_path = tmp_path / "http-body"
    payload_path.write_bytes(CACHE_TOOL.read_bytes() if payload is None else payload)
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(
        "import io,pathlib,urllib.request\n"
        "class Offline:\n"
        " def open(self,url,timeout):\n"
        f'  assert url=={CACHE_HELPER_URL!r}, "unexpected download"\n'
        f"  return io.BytesIO(pathlib.Path({str(payload_path)!r}).read_bytes())\n"
        "urllib.request.build_opener=lambda *args: Offline()\n"
    )
    return {"PATH": str(Path(sys.executable).parent) + ":" + os.environ["PATH"], "PYTHONPATH": str(hooks)}


@pytest.mark.parametrize("from_environment_file", [False, True])
def test_bounded_template_initializes_verified_helper_offline(tmp_path, from_environment_file):
    root = tmp_path / "worker"
    rendered = _template_fields(worker_root=str(root))
    assert len(rendered["onstart"]) <= 4048
    assert len(rendered["env"]) <= 4096
    assert rendered["onstart"].startswith("#!/bin/bash\n")
    environment = _template_transport(tmp_path)
    script = rendered["onstart"]
    if from_environment_file:
        env_file = tmp_path / "environment"
        env_file.write_text(
            "\n".join(f'{k}="{v}"' for k, v in rendered["environment"].items())
            + '\nUNRELATED="$(touch never-executed)"\n'
        )
        script = script.replace("pathlib.Path('/etc/environment')", f"pathlib.Path({str(env_file)!r})")
    else:
        environment.update(rendered["environment"])
    for _ in range(2):
        result = subprocess.run(["bash"], input=script, text=True, capture_output=True, env=environment, cwd=tmp_path)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["state"] == "ready"
    payload = CACHE_TOOL.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    assert (root / "runner" / f"cache-{digest}.py").read_bytes() == payload
    assert (root / "cache/artifacts/v1/objects/sha256").is_dir()
    assert not list((root / "cache/artifacts/v1/objects/sha256").iterdir())
    assert not (tmp_path / "never-executed").exists()


@pytest.mark.parametrize("kind", ["digest", "body", "oversize"])
def test_tampered_helper_never_executes(tmp_path, kind):
    root = tmp_path / "worker"
    rendered = _template_fields(worker_root=str(root))
    body = {"digest": None, "body": b'raise RuntimeError("should not execute")', "oversize": b"x" * (2097152 + 1)}[
        kind
    ]
    if kind == "digest":
        rendered["environment"]["BMS_CACHE_HELPER_SHA256"] = "0" * 64
    result = subprocess.run(
        ["bash"],
        input=rendered["onstart"],
        text=True,
        capture_output=True,
        env={**_template_transport(tmp_path, body), **rendered["environment"]},
    )
    assert result.returncode != 0
    assert "cache bootstrap hash mismatch" in result.stderr
    assert not root.exists()


def test_existing_template_env_is_preserved_and_bounded():
    assert _template_fields(existing_env="-p 22:22 -e EXAMPLE=kept")["env"].startswith("-p 22:22 -e EXAMPLE=kept ")
    with pytest.raises(ValueError, match="env field"):
        _template_fields(existing_env="-e LONG=" + "x" * 4096)
    for key in ["BMS_CACHE_WORKER_ROOT", "BMS_CACHE_HELPER_GZ_B64"]:
        with pytest.raises(ValueError, match="reconciliation"):
            _template_fields(existing_env=f"-e {key}=/other")


@pytest.mark.parametrize("root", ["/", "/tmp/../escape", "/tmp/x;command", "relative"])
def test_invalid_template_root_rejected(root):
    with pytest.raises(ValueError, match="root"):
        _template_fields(worker_root=root)


@pytest.mark.parametrize(
    "url",
    [
        CACHE_HELPER_URL.replace("1" * 40, "test"),
        CACHE_HELPER_URL.replace("https:", "http:"),
        CACHE_HELPER_URL + "?download=1",
        CACHE_HELPER_URL.replace("raw.githubusercontent.com", "example.com"),
    ],
)
def test_mutable_or_untrusted_helper_urls_rejected(url):
    with pytest.raises(ValueError, match="immutable"):
        render_vm_cache_template_fields(helper_bytes=CACHE_TOOL.read_bytes(), helper_url=url)


def test_symlink_root_is_rejected_before_publication(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "worker"
    root.symlink_to(outside, target_is_directory=True)
    rendered = _template_fields(worker_root=str(root))
    result = subprocess.run(
        ["bash"],
        input=rendered["onstart"],
        text=True,
        capture_output=True,
        env={**_template_transport(tmp_path), **rendered["environment"]},
    )
    assert result.returncode != 0
    assert "unsafe cache bootstrap path" in result.stderr
    assert not list(outside.iterdir())


def test_helper_growth_does_not_consume_provider_fields():
    small = render_vm_cache_template_fields(helper_bytes=b"x", helper_url=CACHE_HELPER_URL)
    large = render_vm_cache_template_fields(helper_bytes=b"x" * 2097152, helper_url=CACHE_HELPER_URL)
    assert len(small["onstart"]) == len(large["onstart"]) <= 4048
    assert len(small["env"]) == len(large["env"]) <= 4096
    with pytest.raises(ValueError, match="size"):
        render_vm_cache_template_fields(helper_bytes=b"x" * 2097153, helper_url=CACHE_HELPER_URL)
