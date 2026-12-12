"""Core one-copy remote runtime, PRoot views, source archive, mode safety, and cancel reaping suite."""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tarfile
from types import SimpleNamespace

import pytest

import model_registry
import paths
from services.remote_execution import bundle, cache as remote_cache, transport
from tools import (
    bms_artifact_cache as artifact_cache,
    bms_container as container_tool,
    bms_remote_worker as remote_worker,
)


REPO_ROOT = Path(__file__).resolve().parents[3]


def pinned(tmp_path, monkeypatch):
    weights = tmp_path / "weights"
    payload = b"pinned tiny checkpoint"
    sha = hashlib.sha256(payload).hexdigest()
    dependency = {"kind": "weights", "relative_path": "tiny"}
    entries = [{"member_path": "native/checkpoint.bin", "manifest": {"sha256": sha, "size_bytes": len(payload)}}]
    layout_sha = hashlib.sha256(
        json.dumps({"dependency": dependency, "members": entries}, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    obj = weights / "objects/sha256" / sha / "runtime.sif"
    obj.parent.mkdir(parents=True)
    obj.write_bytes(payload)
    obj.chmod(0o400)
    obj.parent.chmod(0o500)
    layout = weights / "layouts/tiny" / layout_sha
    native = layout / "native/checkpoint.bin"
    native.parent.mkdir(parents=True)
    native.symlink_to(os.path.relpath(obj, native.parent))
    native.parent.chmod(0o500)
    layout.chmod(0o500)
    monkeypatch.setattr(bundle, "get_weights_root", lambda: weights)
    monkeypatch.setattr(
        model_registry,
        "model_acquisition_plan",
        lambda _, *, include_optional=False: {
            "artifacts": [
                dict(dependency=dependency, member_path=e["member_path"], manifest=e["manifest"]) for e in entries
            ]
        },
    )
    return layout, native, obj


def _init_mini_repo(repo: Path, files: dict[str, bytes]) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "commit", "-qm", "fixture"],
        check=True,
    )
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()


def test_readonly_input_links_keep_identity_and_writable_guard(tmp_path):
    source = tmp_path / "structure.pdb"
    source.write_bytes(b"ATOM tiny\n")
    source.chmod(0o444)
    selected = tmp_path / "selected.pdb"
    os.link(source, selected)
    observed = {}
    record = bundle._record_file(selected, "inputs/selected.pdb", "input", input_inventory=observed)
    assert record.sha256 == hashlib.sha256(source.read_bytes()).hexdigest()
    assert observed[str(selected)][0] == record.sha256
    source.chmod(0o644)
    with pytest.raises(bundle.RemoteBundleError, match="writable input"):
        bundle._record_file(selected, "inputs/selected.pdb", "input")
    link = tmp_path / "redirect"
    link.symlink_to(source)
    with pytest.raises(bundle.RemoteBundleError, match="regular file"):
        bundle._record_file(link, "inputs/redirect", "input")


def test_selected_pinned_alias_transports_concrete_bytes_under_native_name(tmp_path, monkeypatch):
    layout, native, obj = pinned(tmp_path, monkeypatch)
    records = bundle._runtime_records(layout, "runtime/weights/tiny", model_id="tiny")
    assert len(records) == 1
    record = records[0]
    assert record.relative_path == "runtime/weights/tiny/native/checkpoint.bin"
    assert record.link_target is None and record.sha256 == obj.parent.name
    assert bundle._runtime_records(native, "runtime/weights/tiny/native/checkpoint.bin", model_id="tiny") == records
    active = layout.parents[2] / "tiny"
    active.symlink_to(layout)
    monkeypatch.setattr(paths, "get_weights_root", lambda: layout.parents[2])
    transferred = remote_cache.independent_plan(
        SimpleNamespace(kind="model", model_id="tiny"),
        dependencies=[SimpleNamespace(kind="weights", relative_path="tiny")],
        publication={},
    )
    assert len(transferred) == 1 and transferred[0].source == obj
    assert transferred[0].remote_destination == "weights/tiny/native/checkpoint.bin"
    storage = artifact_cache.Cache(tmp_path / "worker/cache")
    item = dict(sha256=record.sha256, size_bytes=record.size_bytes)
    incoming = tmp_path / "worker/cache/incoming" / record.sha256
    incoming.write_bytes(obj.read_bytes())
    storage.ingest(item, incoming)
    roots = [tmp_path / "worker" / n for n in ("attempt-a", "attempt-b")]
    storage.materialize(item, roots[0] / "native/checkpoint.bin", roots[0], 0o644)
    storage.materialize(item, roots[1] / "native/checkpoint.bin", roots[1], 0o444)
    assert (roots[0] / "native/checkpoint.bin").stat().st_ino != (roots[1] / "native/checkpoint.bin").stat().st_ino
    (roots[0] / "native/checkpoint.bin").write_bytes(b"changed")
    assert (roots[1] / "native/checkpoint.bin").read_bytes() == obj.read_bytes()
    assert obj.stat().st_nlink == 1 and obj.stat().st_mode & 0o777 == 0o400


def test_pinned_proot_writable_cache_all_aliases_without_payload_clone(tmp_path):
    source = tmp_path / "weights"
    cache_dir = source / "native-cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / "existing").write_bytes(b"never cloned")
    inputs = tmp_path / "views"
    inputs.mkdir()
    selected = [(str(source), "/weights", "ro"), (str(source), str(source), "ro")]
    writable = [(str(cache_dir), "/weights/native-cache", "rw")]
    requested = [
        (str(tmp_path), "/broad", "rw"),
        (str(tmp_path), "/home/fixture", "rw"),
        (str(source), "/auto", "rw"),
        *writable,
        *selected,
    ]
    volumes, guarded = container_tool.project_bindings(requested, inputs, [], writable_overrides=writable)
    mapped = {guest: Path(host) for host, guest in volumes}
    assert mapped["/weights"] == mapped["/auto"] == mapped[str(source)]
    for alias in ("/weights/native-cache", "/auto/native-cache", "/broad/weights/native-cache",
                  "/home/fixture/weights/native-cache", str(cache_dir)):
        assert mapped[alias] == cache_dir
    assert not (mapped["/weights"] / "native-cache/existing").exists()
    from services.remote_execution.critical_runtime import resolve_proot_binary
    try:
        proot = resolve_proot_binary(REPO_ROOT)
    except FileNotFoundError as exc:
        pytest.skip(f"PRoot binary not pre-built in local runtime cache: {exc}")
    command = [str(proot), "-0", "-r", "/"]
    for host, guest in volumes:
        command.extend(["-b", host + ":" + guest])
    script = "import pathlib; pathlib.Path('/home/fixture/weights/native-cache/result').write_bytes(b'native cache')"
    result = subprocess.run([*command, sys.executable, "-B", "-c", script], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert (cache_dir / "result").read_bytes() == b"native cache"
    for original, before, projected, original_view in guarded:
        assert container_tool.snapshot(original, ["native-cache"]) == before
        assert container_tool.snapshot(projected, ["native-cache"]) == original_view


def test_source_archive_reuse_private_trees_and_rebuild_corruption(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    revision = _init_mini_repo(repo, {"workflow.nf": b'process RUN { script: "echo ok" }\n'})
    real_run = bundle.subprocess.run
    archives = []

    def counted_run(argv, **kwargs):
        if argv[:2] == ["git", "archive"]:
            archives.append(1)
        return real_run(argv, **kwargs)

    monkeypatch.setattr(bundle.subprocess, "run", counted_run)
    data = tmp_path / "data"
    first, second = tmp_path / "attempt1", tmp_path / "attempt2"
    digest = bundle._staged_source_archive(repo, data, revision, first)
    with monkeypatch.context() as patcher:
        patcher.setattr(bundle, "_safe_extract", lambda *a: pytest.fail("prewarm must not extract source"))
        assert bundle._staged_source_archive(repo, data, revision, second, extract=False) == digest
    assert len(archives) == 1
    assert first.joinpath(".bms-source.tar.gz").read_bytes() == second.joinpath(".bms-source.tar.gz").read_bytes()
    first.joinpath("workflow.nf").write_text("changed")
    assert not second.joinpath("workflow.nf").exists()
    cached = data / "remote-execution/source-archives" / (revision + ".tar.gz")
    cached.chmod(0o600)
    cached.write_bytes(b"corrupt")
    cached.chmod(0o444)
    third = tmp_path / "attempt3"
    with pytest.raises(bundle.RemoteBundleError, match="Cached source archive changed"):
        bundle._staged_source_archive(repo, data, revision, third)
    assert not third.joinpath("workflow.nf").exists()
    recovered = tmp_path / "attempt4"
    assert bundle._staged_source_archive(repo, data, revision, recovered) == digest
    assert len(archives) == 2
    assert recovered.joinpath("workflow.nf").read_text() != first.joinpath("workflow.nf").read_text()


def test_materialize_hashes_copy_once_and_refuses_corrupt_object(tmp_path, monkeypatch):
    store = artifact_cache.Cache(tmp_path / "cache/artifacts/v1")
    payload = b"fixture" * 4096
    item = {"sha256": hashlib.sha256(payload).hexdigest(), "size_bytes": len(payload)}
    source = Path(store.root / "incoming" / "source")
    source.write_bytes(payload)
    store.ingest(item, source)
    calls = []
    original = artifact_cache.verified
    monkeypatch.setattr(artifact_cache, "verified", lambda *a, **kw: (calls.append(1), original(*a, **kw))[1])
    destination = tmp_path / "attempt/runtime/model.bin"
    store.materialize(item, destination, tmp_path / "attempt")
    assert not calls and destination.read_bytes() == payload
    object_file = Path(store.root / "objects/sha256" / item["sha256"][:2] / item["sha256"])
    object_file.chmod(0o600)
    object_file.write_bytes(b"wrong" + payload[5:])
    with pytest.raises(ValueError, match="hash_mismatch"):
        store.materialize(item, destination, tmp_path / "attempt")
    assert destination.read_bytes() == payload


@pytest.mark.parametrize("compressed,name,kind", [(True, "../escape", tarfile.REGTYPE), (False, "link", tarfile.SYMTYPE)])
def test_archive_safety_preserved(tmp_path, compressed, name, kind):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        member = tarfile.TarInfo(name)
        member.type = kind
        member.linkname = "../escape"
        archive.addfile(member)
    payload = gzip.compress(data.getvalue(), mtime=0) if compressed else data.getvalue()
    path = tmp_path / "source.archive"
    path.write_bytes(payload)
    with pytest.raises(bundle.RemoteBundleError):
        bundle._safe_extract(path, tmp_path / "controller")
    store = artifact_cache.Cache(tmp_path / "cache")
    item = {"sha256": hashlib.sha256(payload).hexdigest(), "size_bytes": len(payload)}
    incoming = tmp_path / "cache/incoming/upload"
    incoming.write_bytes(payload)
    store.ingest(item, incoming)
    with pytest.raises(ValueError, match="unsafe_archive_member"):
        store.extract_source(item, tmp_path / "worker")
    assert not (tmp_path / "escape").exists()


@pytest.mark.asyncio
async def test_real_local_rsync_preserves_executable_metadata(tmp_path):
    source, destination = tmp_path / "source", tmp_path / "destination"
    source.mkdir()
    destination.mkdir()
    executable = source / "helper"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o775)
    before = bundle._record_file(executable, "runtime/helper", "runtime")
    assert before.model_dump()["mode"] == 0o555
    assert executable.stat().st_mode & 0o777 == 0o775
    result = await transport._run(["rsync", "--archive", str(source) + "/", str(destination) + "/"])
    assert result.returncode == 0
    assert bundle._record_file(destination / "helper", "runtime/helper", "runtime") == before
    special = tmp_path / "special"
    special.write_bytes(b"helper")
    special.chmod(0o4755)
    with pytest.raises(bundle.RemoteBundleError, match="mode"):
        bundle._record_file(special, "runtime/special", "runtime")


def test_worker_rejects_mode_tamper(tmp_path):
    source = tmp_path / "bundle/source"
    source.mkdir(parents=True)
    archive = source / ".bms-source.tar"
    archive.write_bytes(b"archive")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    record = dict(relative_path="source/.bms-source.tar", size_bytes=7, sha256=digest, role="source", mode=0o755)
    envelope = dict(
        schema="bms.remote-execution.v1",
        command=["python3"],
        files=[record],
        source_archive_sha256=digest,
        working_directory=str(source),
        output_directory=str(tmp_path / "results"),
    )
    (tmp_path / remote_worker.ENVELOPE_FILE).write_text(json.dumps(envelope))
    archive.chmod(0o755)
    remote_worker.verify_bundle(tmp_path)
    archive.chmod(0o644)
    with pytest.raises(RuntimeError, match="mode"):
        remote_worker.verify_bundle(tmp_path)


@pytest.mark.asyncio
async def test_cancel_transport_reaps_process_group(tmp_path):
    marker = tmp_path / "pids"
    script = (
        "import os,subprocess,sys,time,signal; "
        'child=subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"]); '
        "signal.signal(signal.SIGTERM,lambda *a:(child.wait(),sys.exit(0))); "
        'open(sys.argv[1],"w").write(str(os.getpid())+" "+str(child.pid)); '
        "time.sleep(60)"
    )
    task = asyncio.create_task(transport._run([sys.executable, "-c", script, str(marker)]))
    pids = []
    try:
        for _ in range(200):
            if marker.exists() and len(marker.read_text().split()) == 2:
                break
            await asyncio.sleep(0.01)
        pids = [int(value) for value in marker.read_text().split()]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert all(not Path(f"/proc/{pid}").exists() for pid in pids)
    finally:
        for pid in reversed(pids):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        if not task.done():
            task.cancel()
