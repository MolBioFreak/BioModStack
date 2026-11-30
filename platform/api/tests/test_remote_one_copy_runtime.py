"""Consolidated one-copy remote runtime, PRoot views, support packaging, warm cache, and archive safety suite.

All fixtures use tiny local bytes and mini-repos; no full-repo archiving, SSH hosts, or model science.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import copy
import errno
import fcntl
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
import time
from types import SimpleNamespace
import uuid

import pytest

import model_registry
import paths
from services.remote_execution import bundle, cache as remote_cache, critical_runtime, transport
from tools import (
    bms_artifact_cache as artifact_cache,
    bms_container as container_tool,
    bms_managed_runtime as managed_runtime,
    bms_remote_worker as remote_worker,
)
from _remote_fixtures import receipt_payload
from test_managed_runtime_safety import critical_package, install_critical_fixture, load as load_managed_tool
from test_remote_cache_integration import local_transport


REPO_ROOT = Path(__file__).resolve().parents[3]


# ---------------------------------------------------------------------------
# 1. One-copy pinned weight aliases & immutable input reads
# ---------------------------------------------------------------------------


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


def test_selected_pinned_alias_transports_concrete_bytes_under_native_name(tmp_path, monkeypatch):
    layout, native, obj = pinned(tmp_path, monkeypatch)
    records = bundle._runtime_records(layout, "runtime/weights/tiny", model_id="tiny")
    assert len(records) == 1
    record = records[0]
    assert record.relative_path == "runtime/weights/tiny/native/checkpoint.bin"
    assert record.link_target is None and record.sha256 == obj.parent.name
    single = bundle._runtime_records(native, "runtime/weights/tiny/native/checkpoint.bin", model_id="tiny")
    assert single == records
    assert bundle._selected_weight_members(layout, "tiny")["native/checkpoint.bin"][0] == obj
    active = layout.parents[2] / "tiny"
    active.symlink_to(layout)
    monkeypatch.setattr(paths, "get_weights_root", lambda: layout.parents[2])
    transferred = remote_cache.independent_plan(
        SimpleNamespace(kind="model", model_id="tiny"),
        dependencies=[SimpleNamespace(kind="weights", relative_path="tiny")],
        publication={},
    )
    assert len(transferred) == 1
    assert transferred[0].source == obj
    assert transferred[0].remote_destination == "weights/tiny/native/checkpoint.bin"
    assert transferred[0].link_target is None
    storage = artifact_cache.Cache(tmp_path / "worker/cache")
    item = dict(sha256=record.sha256, size_bytes=record.size_bytes)
    incoming = tmp_path / "worker/cache/incoming" / record.sha256
    incoming.write_bytes(obj.read_bytes())
    storage.ingest(item, incoming)
    roots = [tmp_path / "worker" / n for n in ("attempt-a", "attempt-b")]
    for root in roots:
        storage.materialize(item, root / "native/checkpoint.bin", root, record.mode)
    assert (roots[0] / "native/checkpoint.bin").stat().st_ino != (roots[1] / "native/checkpoint.bin").stat().st_ino
    assert not (roots[0] / "native/checkpoint.bin").is_symlink()
    assert obj.stat().st_nlink == 1 and obj.stat().st_mode & 0o777 == 0o400


def test_pinned_alias_cannot_redirect_outside_its_manifest(tmp_path, monkeypatch):
    layout, native, obj = pinned(tmp_path, monkeypatch)
    native.parent.chmod(0o700)
    native.unlink()
    alien = tmp_path / "alien"
    alien.write_bytes(obj.read_bytes())
    alien.chmod(0o400)
    native.symlink_to(alien)
    native.parent.chmod(0o500)
    from scripts.lib.pinned_acquisition import AcquisitionError

    with pytest.raises(AcquisitionError, match="selected acquisition object"):
        bundle._runtime_records(layout, "runtime/weights/tiny", model_id="tiny")


def test_worker_writable_destination_does_not_link_to_immutable_donor(tmp_path):
    storage = artifact_cache.Cache(tmp_path / "cache")
    data = b"checkpoint"
    item = dict(sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))
    incoming = tmp_path / "cache/incoming" / item["sha256"]
    incoming.write_bytes(data)
    storage.ingest(item, incoming)
    root = tmp_path / "dest"
    storage.materialize(item, root / "mutable", root, 0o644)
    storage.materialize(item, root / "readonly", root, 0o444)
    assert (root / "mutable").stat().st_ino != (root / "readonly").stat().st_ino
    (root / "mutable").write_bytes(b"changed")
    assert (root / "readonly").read_bytes() == data


def test_native_weight_aliases_inventory_content_not_absolute_link_targets(tmp_path):
    selected = tmp_path / "selected"
    selected.mkdir()
    payload = selected / "native.bin"
    payload.write_bytes(b"weight bytes")
    payload.chmod(0o444)
    (selected / "absolute.bin").symlink_to(payload)
    (selected / "relative.bin").symlink_to("native.bin")
    records = bundle._records_for_source(selected, "runtime/weights/example", "runtime")
    assert {r.relative_path for r in records} == {
        "runtime/weights/example/" + n for n in ("native.bin", "absolute.bin", "relative.bin")
    }
    assert all(r.link_target is None and r.sha256 == hashlib.sha256(b"weight bytes").hexdigest() for r in records)
    outside = tmp_path / "outside"
    outside.write_bytes(b"weight bytes")
    (selected / "escape").symlink_to(outside)
    with pytest.raises(bundle.RemoteBundleError, match="escapes"):
        bundle._records_for_source(selected, "runtime/weights/example", "runtime")


@pytest.mark.asyncio
async def test_weight_acquisition_transport_never_borrows_a_hardlink(tmp_path, monkeypatch, local_transport):
    layout, _, obj = pinned(tmp_path, monkeypatch)
    record = bundle._runtime_records(layout, "runtime/weights/tiny", model_id="tiny")[0]
    entry = bundle.CacheTransferArtifact(
        obj, "weights/tiny/native/checkpoint.bin", record.sha256, record.size_bytes, record.mode, "weights"
    )
    real_link = os.link

    def link(source, *args, **kwargs):
        assert Path(source) != obj, "single-link acquisition cannot be a batch hardlink donor"
        return real_link(source, *args, **kwargs)

    monkeypatch.setattr(os, "link", link)
    transfer = remote_cache.rsync_to_remote

    async def upload(connection, source, destination, **kwargs):
        assert obj.stat().st_nlink == 1
        await transfer(connection, source, destination, **kwargs)
        assert obj.stat().st_nlink == 1

    monkeypatch.setattr(remote_cache, "rsync_to_remote", upload)
    await remote_cache._cache_artifacts(
        connection=SimpleNamespace(remote_root=str(tmp_path / "receiver")),
        artifacts=[entry],
        operation_id=str(uuid.uuid4()),
        progress=remote_cache._noop,
        check_fence=remote_cache._noop,
        materialize=False,
    )
    assert local_transport[1] == [str(obj)]
    assert obj.stat().st_nlink == 1


def test_remote_publication_metadata_does_not_require_local_weight_body(tmp_path, monkeypatch):
    weights = tmp_path / "absent-controller-weights"
    monkeypatch.setattr(bundle, "get_weights_root", lambda: weights)
    monkeypatch.setattr(paths, "get_weights_root", lambda: weights)
    sha = hashlib.sha256(b"worker-published-body").hexdigest()
    publication = dict(
        dependencies=["weights/tiny"],
        artifacts=[dict(name="weights/tiny/native.bin", sha256=sha, size_bytes=len(b"worker-published-body"), mode=0o444)],
    )
    entries = remote_cache.independent_plan(
        SimpleNamespace(kind="model", model_id="tiny"),
        dependencies=[SimpleNamespace(kind="weights", relative_path="tiny")],
        publication=publication,
    )
    assert len(entries) == 1 and entries[0].sha256 == sha
    assert entries[0].source == weights / "tiny/native.bin"
    assert not weights.exists()


def test_selected_weight_inventory_is_reused_within_preparation(tmp_path, monkeypatch):
    layout, native, obj = pinned(tmp_path, monkeypatch)
    resolved = {}
    first = bundle._runtime_records(layout, "runtime/weights/tiny", model_id="tiny", resolved=resolved)
    import scripts.lib.pinned_weight_layout as layouts

    monkeypatch.setattr(layouts, "_verify_tree", lambda *a, **kw: pytest.fail("selected layout rehashed"))
    second = bundle._runtime_records(
        native, "runtime/weights/tiny/native/checkpoint.bin", model_id="tiny", resolved=resolved
    )
    assert first == second
    assert resolved[("runtime-source", first[0].relative_path)] == obj


# ---------------------------------------------------------------------------
# 2. One-copy CAS views, source members, and code-only critical releases
# ---------------------------------------------------------------------------


def _ingest(storage, payload):
    row = dict(sha256=hashlib.sha256(payload).hexdigest(), size_bytes=len(payload))
    path = Path(storage.root) / "incoming" / row["sha256"]
    path.write_bytes(payload)
    storage.ingest(row, path)
    return row


def _packed_source(revision):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, payload, mode in [
            ("lib.py", b"unchanged library\n", 0o644),
            ("bin/tool", b"#!/bin/sh\nexit 0\n", 0o755),
            ("revision.txt", revision, 0o644),
            ("containers/transport/proot/resource", b"resource", 0o644),
        ]:
            member = tarfile.TarInfo(name)
            member.size, member.mode = len(payload), mode
            archive.addfile(member, io.BytesIO(payload))
    return stream.getvalue()


def test_cache_immutable_modes_cold_warm_concurrent_and_private(tmp_path, monkeypatch):
    storage = artifact_cache.Cache(tmp_path / "cache")
    item = _ingest(storage, b"payload")
    calls = []
    original = storage._publish_copy

    def copied(*args):
        calls.append((args[3]["sha256"], args[4]))
        return original(*args)

    monkeypatch.setattr(storage, "_publish_copy", copied)
    views = tmp_path / "views"

    def materialize(index):
        return storage.materialize(item, views / str(index), views, 0o555)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(materialize, range(2)))
    materialize(2)
    assert calls == []
    assert len({(views / str(i)).stat().st_ino for i in range(3)}) == 3
    cas = tmp_path / "cache/objects/sha256" / item["sha256"][:2] / item["sha256"]
    storage.materialize(item, views / "read", views, 0o444)
    assert (views / "read").stat().st_ino != cas.stat().st_ino
    assert cas.stat().st_mode & 0o777 == 0o444
    storage.materialize(item, views / "private", views, 0o644)
    (views / "private").write_bytes(b"changed")
    assert cas.read_bytes() == (views / "0").read_bytes() == b"payload"


def test_source_members_once_across_attempts_and_revisions(tmp_path, monkeypatch):
    storage = artifact_cache.Cache(tmp_path / "cache")
    one, two = [_ingest(storage, _packed_source(revision)) for revision in (b"one", b"two")]
    copies = []
    original = os.replace

    def published(source, destination, **kwargs):
        result = original(source, destination, **kwargs)
        if str(source).startswith(".source-member-"):
            path = Path(os.readlink("/proc/self/fd/" + str(kwargs["dst_dir_fd"]))) / destination
            copies.append((str(destination), path.stat().st_mode & 0o777))
        return result

    monkeypatch.setattr(os, "replace", published)
    a, b, c = [tmp_path / name for name in ("a", "b", "c")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda dest: storage.extract_source(one, dest, immutable=True), (a, b)))
    first = list(copies)
    assert len(first) == 4
    storage.extract_source(one, b, immutable=True)
    assert copies == first
    storage.extract_source(two, c, immutable=True)
    assert copies[len(first) :] == [(hashlib.sha256(b"two").hexdigest(), 0o444)]
    for name in ("lib.py", "bin/tool", "containers/transport/proot/resource"):
        assert len({(p / name).stat().st_ino for p in (a, b, c)}) == 3
    assert (a / "bin/tool").stat().st_mode & 0o777 == 0o555
    (a / ".nextflow").mkdir()
    (a / ".nextflow/log").write_text("private log")
    assert not (b / ".nextflow").exists()
    assert (a / "revision.txt").read_bytes() == b"one"
    assert (c / "revision.txt").read_bytes() == b"two"


def test_cancelled_source_stage_has_no_completion_and_recovers(tmp_path, monkeypatch):
    storage = artifact_cache.Cache(tmp_path / "cache")
    item = _ingest(storage, _packed_source(b"one"))

    def cancel(item, state, **kwargs):
        if state == "publishing":
            raise KeyboardInterrupt("cancelled")

    monkeypatch.setattr(storage, "emit", cancel)
    with pytest.raises(KeyboardInterrupt):
        storage.extract_source(item, tmp_path / "attempt", immutable=True)
    assert not list((tmp_path / "cache/archives").glob("source-*"))
    assert not list((tmp_path / "cache").rglob(".partial-*"))
    assert not list((tmp_path / "cache/archives").glob(".source-member-*"))
    monkeypatch.setattr(storage, "emit", lambda *a, **kw: None)
    storage.extract_source(item, tmp_path / "retry", immutable=True)
    assert (tmp_path / "retry/lib.py").read_bytes() == b"unchanged library\n"


def test_streaming_controller_inventory_matches_worker_modes(tmp_path, monkeypatch):
    storage = artifact_cache.Cache(tmp_path / "cache")
    payload = _packed_source(b"one")
    item = _ingest(storage, payload)
    attempt = tmp_path / "attempt"
    source = attempt / "materialized/source"
    source.mkdir(parents=True)
    archive = source / ".bms-source.tar.gz"
    storage.materialize(item, archive, source, 0o444)
    monkeypatch.setattr(tarfile.TarFile, "extractall", lambda *a, **kw: pytest.fail("hash-only extraction"))
    records = bundle._source_archive_records(archive, item["sha256"])
    storage.extract_source(item, source, immutable=True)
    (attempt / "bundle").mkdir()
    (attempt / "bundle/source").symlink_to(source, target_is_directory=True)
    envelope = dict(
        schema="bms.remote-execution.v1",
        command=["not-executed"],
        files=[r.model_dump() for r in records],
        source_archive_sha256=item["sha256"],
        working_directory=str(source),
        output_directory=str(attempt / "results"),
    )
    (attempt / remote_worker.ENVELOPE_FILE).write_text(json.dumps(envelope))
    assert remote_worker.verify_bundle(attempt) == envelope
    assert [r.mode for r in records if r.relative_path == "source/bin/tool"] == [0o555]
    assert (source / "lib.py").stat().st_nlink == 1
    assert not (source / "__pycache__").exists()


def test_relocation_shares_immutable_leaves_never_chmods_or_rewrites_donor(tmp_path, monkeypatch):
    source = tmp_path / "payload"
    (source / "venv/bin").mkdir(parents=True)
    (source / "base").mkdir()
    library = source / "venv/library.so"
    library.write_bytes(b"native library")
    config = source / "venv/pyvenv.cfg"
    config.write_text("home = " + str(source / "base") + "\n")
    script = source / "venv/bin/tool"
    script.write_text("#!" + str(source / "venv/bin/python") + "\nprint(1)\n")
    for path in (library, config, script):
        path.chmod(0o555 if path == script else 0o444)
    before = {p: (p.read_bytes(), p.stat().st_mode) for p in (library, config, script)}
    monkeypatch.setattr(bundle.shutil, "copy2", lambda *a, **kw: pytest.fail("immutable relocation copy"))
    a = bundle._relocate_python_runtime(source, tmp_path / "a", "/worker/releases/a")
    b = bundle._relocate_python_runtime(source, tmp_path / "b", "/worker/releases/b")
    assert library.stat().st_ino == (a / "venv/library.so").stat().st_ino == (b / "venv/library.so").stat().st_ino
    assert config.stat().st_ino != (a / "venv/pyvenv.cfg").stat().st_ino
    assert (a / "venv/pyvenv.cfg").read_bytes() != (b / "venv/pyvenv.cfg").read_bytes()
    assert (a / "venv/bin/tool").stat().st_ino != script.stat().st_ino
    assert before == {p: (p.read_bytes(), p.stat().st_mode) for p in before}


def test_installed_critical_source_only_release_shares_actual_payload(critical_package, monkeypatch, tmp_path):
    first, _, _, host = critical_package
    managed, module, install_root = install_critical_fixture(critical_package, monkeypatch)
    managed.install(install_root, first, managed.boot_id(), module)
    source = (Path(os.environ["BMS_CM_API_RUNTIME_DIR"]) / "current").resolve()
    for path in source.rglob("*"):
        if path.is_file() and not path.is_symlink():
            path.chmod(path.stat().st_mode & 0o555)
    monkeypatch.setattr(bundle, "current_source_identity", lambda root: ("c" * 40, "d" * 40))
    monkeypatch.setattr(bundle.shutil, "copy2", lambda *a, **kw: pytest.fail("immutable body recopied"))
    second, transfers = critical_runtime.project_runtime(str(host), tmp_path / "second")
    assert first["critical"]["installation_id"] != second["critical"]["installation_id"]
    storage = module.Cache(host / "cache/artifacts/v1")
    copied = []
    original = module.Cache._publish_copy

    def copy_body(self, *args):
        copied.append(args[3]["sha256"])
        return original(self, *args)

    monkeypatch.setattr(module.Cache, "_publish_copy", copy_body)
    for entry in transfers:
        if storage.probe(dict(sha256=entry.sha256, size_bytes=entry.size_bytes))["state"] != "cache_hit":
            _ingest(storage, entry.source.read_bytes())

    def install(manifest):
        for _ in range(100):
            try:
                return managed.install(install_root, manifest, managed.boot_id(), module)
            except BlockingIOError:
                time.sleep(0.01)
        pytest.fail("admission lock did not converge")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(install, (first, second)))
    assert all(r["release"]["state"] == "verified" for r in results)
    old, new = [managed.release_path(install_root, m) for m in (first, second)]
    for name in (
        "support-python/venv/bin/python",
        "support-python/venv/lib/python3.11/site-packages/example.py",
        "support-python/base/lib/python3.11/encodings/__init__.py",
    ):
        assert (old / name).stat().st_ino == (new / name).stat().st_ino
        digest = hashlib.sha256((old / name).read_bytes()).hexdigest()
        assert digest not in copied
    assert (old / "support-python/venv/pyvenv.cfg").read_bytes() != (
        new / "support-python/venv/pyvenv.cfg"
    ).read_bytes()
    managed.install(install_root, second, managed.boot_id(), module)
    assert managed.observe(install_root, second, module)["state"] == "verified"


def test_local_completed_receipt_selects_concrete_payload_and_reuses_hashes(critical_package, monkeypatch, tmp_path):
    _, _, _, host = critical_package
    selected = (Path(os.environ["BMS_CM_API_RUNTIME_DIR"]) / "current").resolve()
    members = []
    for name, path, target in critical_runtime._support_members(selected):
        if target is None:
            path.chmod(path.stat().st_mode & 0o555)
            members.append(
                dict(
                    path=name,
                    kind="file",
                    size=path.stat().st_size,
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    mode=path.stat().st_mode & 0o777,
                )
            )
    receipt = dict(
        payload_root=str(selected),
        payload_id="fixture-selected",
        members=members,
        published_member_manifest_sha256=hashlib.sha256(
            json.dumps(members, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
    )
    receipt_path = selected / "support-payload.json"
    receipt_path.write_text(json.dumps(receipt))
    receipt_path.chmod(0o444)
    monkeypatch.setenv("BMS_SUPPORT_PAYLOAD_RECEIPT", str(receipt_path))
    current = Path(os.environ["BMS_CM_API_RUNTIME_DIR"]) / "current"
    current.unlink()
    current.symlink_to(tmp_path / "retained-unselected")
    original = critical_runtime._digest

    def digest(path):
        if "support-python" in str(path) or path.is_relative_to(selected) or "/relocated/" in str(path):
            pytest.fail("receipt-bound support leaf rehashed")
        return original(path)

    monkeypatch.setattr(critical_runtime, "_digest", digest)
    manifest, artifacts = critical_runtime.project_runtime(str(host), tmp_path / "with-receipt")
    assert critical_runtime.selected_support_root() == selected
    support = [entry for entry in artifacts if entry.remote_destination.startswith("support-python/")]
    assert support and not any(entry.remote_destination.endswith("support-payload.json") for entry in support)
    library = next(entry for entry in support if entry.remote_destination.endswith("example.py"))
    assert library.source.stat().st_ino == (selected / "venv/lib/python3.11/site-packages/example.py").stat().st_ino
    assert manifest["critical"]["schema"] == "bms.critical-runtime.v2"


@pytest.mark.asyncio
async def test_controller_real_cache_helper_then_managed_code_only_releases(
    critical_package, local_transport, monkeypatch, tmp_path
):
    first, artifacts, requirements, host = critical_package
    managed, module = load_managed_tool("bms_managed_runtime"), load_managed_tool("bms_artifact_cache")
    monkeypatch.setattr(managed, "observed_compatibility", lambda: dict(requirements))
    monkeypatch.setattr(
        managed,
        "qualify_container",
        lambda *a: dict(backend="apptainer", cuda="BMS_CUDA_OK", nextflow="BMS_NEXTFLOW_INTERPRETERS_OK"),
    )
    connection = SimpleNamespace(remote_root=str(host))

    async def stage(entries):
        await remote_cache._cache_artifacts(
            connection=connection,
            artifacts=entries,
            operation_id=str(uuid.uuid4()),
            progress=remote_cache._noop,
            check_fence=remote_cache._noop,
            materialize=False,
        )

    await stage(artifacts)
    root = host / "managed-assets/v1"
    managed.install(root, first, managed.boot_id(), module)
    original = managed.release_path(root, first)
    support = (Path(os.environ["BMS_CM_API_RUNTIME_DIR"]) / "current").resolve()
    for path in support.rglob("*"):
        if path.is_file() and not path.is_symlink():
            path.chmod(path.stat().st_mode & 0o555)
    monkeypatch.setattr(bundle, "current_source_identity", lambda _: ("c" * 40, "d" * 40))
    second, entries = critical_runtime.project_runtime(str(host), tmp_path / "next-source")
    await asyncio.gather(stage(entries), stage(entries))
    managed.install(root, second, managed.boot_id(), module)
    newer = managed.release_path(root, second)
    for name in (
        "venv/bin/python",
        "venv/lib/python3.11/site-packages/example.py",
        "base/lib/python3.11/encodings/__init__.py",
    ):
        assert (original / "support-python" / name).stat().st_ino == (newer / "support-python" / name).stat().st_ino
    retained = managed.observe(root, first, module)
    assert retained["state"] == "unverified"
    assert all(row["state"] == "verified" for row in retained["artifacts"])
    assert managed.observe(root, second, module)["state"] == "verified"
    calls, uploads = local_transport
    assert calls and uploads
    assert all("bms-cache-batch-" in source or Path(source).is_file() for source in uploads)
    assert not any("support-python" in source for source in uploads)


# ---------------------------------------------------------------------------
# 3. PRoot private reflink views & directory-scaled object aliases
# ---------------------------------------------------------------------------


def test_private_reflink_views_shadow_broad_and_canonical_aliases(tmp_path):
    authority = tmp_path / "worker/cache/artifacts/v1"
    shared = authority / "weights/selected"
    shared.mkdir(parents=True)
    payload = b"original weight"
    digest = hashlib.sha256(payload).hexdigest()
    member = shared / "weight.bin"
    member.write_bytes(payload)
    member.chmod(0o444)
    obj = authority / "objects/sha256" / digest[:2] / digest
    obj.parent.mkdir(parents=True)
    os.link(member, obj)
    (shared / ".bms-weights.json").write_text(
        json.dumps([dict(name="weight.bin", sha256=digest, size_bytes=len(payload), mode=0o444)])
    )
    mutable = tmp_path / "worker/output"
    mutable.mkdir()
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    requested = [
        (str(tmp_path / "worker"), "/broad", "rw"),
        (str(shared), "/weights", "ro"),
        (str(shared), "/auto", "rw"),
    ]
    try:
        volumes, guarded = container_tool.project_bindings(requested, inputs, [], shared=shared)
    except OSError as error:
        if error.errno in {errno.EOPNOTSUPP, errno.EXDEV, errno.ENOTTY}:
            pytest.skip("Fixture filesystem lacks required FICLONE; no byte-copy fallback")
        raise
    mapped = dict((guest, Path(host)) for host, guest in volumes)
    view = mapped["/weights"]
    assert view == mapped["/auto"] == mapped[str(shared)]
    assert mapped["/broad/cache/artifacts/v1/weights/selected"] == view
    broad = mapped["/broad/cache/artifacts/v1/objects/sha256/" + digest[:2]]
    assert (broad / digest).samefile(view / "weight.bin")
    assert mapped[str(obj.parent)] == broad
    assert (mapped[str(obj.parent)] / obj.name).samefile(view / "weight.bin")
    assert mapped["/broad"] == tmp_path / "worker"
    assert member.stat().st_ino != (view / "weight.bin").stat().st_ino
    proot = REPO_ROOT / "containers/transport/proot/proot-x86_64-4_8_0"
    command = [str(proot), "-0", "-r", "/"]
    for host, guest in volumes:
        command.extend(["-b", host + ":" + guest])
    aliases = [
        "/weights/weight.bin",
        "/auto/weight.bin",
        "/broad/cache/artifacts/v1/weights/selected/weight.bin",
        str(member),
        str(obj),
        "/broad/cache/artifacts/v1/objects/sha256/" + digest[:2] + "/" + digest,
    ]
    script = """import pathlib,sys
for name in sys.argv[1:]:
 p=pathlib.Path(name)
 p.write_bytes(b'private change')
pathlib.Path('/broad/output/result').write_bytes(b'native writable output')
"""
    result = subprocess.run(
        [*command, sys.executable, "-B", "-c", script, *aliases], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    assert member.read_bytes() == obj.read_bytes() == payload
    assert (mutable / "result").read_bytes() == b"native writable output"
    assert (view / "weight.bin").read_bytes() == b"private change"
    assert container_tool.snapshot(guarded[0][2]) != guarded[0][3]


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
    for alias in (
        "/weights/native-cache",
        "/auto/native-cache",
        "/broad/weights/native-cache",
        "/home/fixture/weights/native-cache",
        str(cache_dir),
    ):
        assert mapped[alias] == cache_dir
    assert not (mapped["/weights"] / "native-cache/existing").exists()
    proot = REPO_ROOT / "containers/transport/proot/proot-x86_64-4_8_0"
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


def test_object_aliases_scale_by_directory_not_by_file(tmp_path):
    authority = tmp_path / "worker/cache/artifacts/v1"
    shared = authority / "weights/selected"
    shared.mkdir(parents=True)
    rows, expected = [], {}
    for number in range(1500):
        payload = ("weight %d" % number).encode()
        digest = hashlib.sha256(payload).hexdigest()
        name = "part-%04d.bin" % number
        (shared / name).write_bytes(payload)
        (shared / name).chmod(0o444)
        obj = authority / "objects/sha256" / digest[:2] / digest
        obj.parent.mkdir(parents=True, exist_ok=True)
        os.link(shared / name, obj)
        rows.append(dict(name=name, sha256=digest, size_bytes=len(payload), mode=0o444))
        expected[obj] = name
    (shared / ".bms-weights.json").write_text(json.dumps(rows))
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    try:
        volumes, guarded = container_tool.project_bindings([(str(shared), str(shared), "ro")], inputs, [], shared=shared)
    except OSError as error:
        if error.errno in {errno.EOPNOTSUPP, errno.EXDEV, errno.ENOTTY}:
            pytest.skip("Fixture filesystem lacks required FICLONE; no byte-copy fallback")
        raise
    assert len(volumes) < 600, len(volumes)
    assert guarded[0][3] is not None and container_tool.snapshot(guarded[0][2]) == guarded[0][3]
    assert sum(len(host) + len(guest) + 12 for host, guest in volumes) < 200_000
    mapped = dict((guest, Path(host)) for host, guest in volumes)
    view = mapped[str(shared)]
    for obj, name in expected.items():
        assert (mapped[str(obj.parent)] / obj.name).samefile(view / name)
        assert (view / name).stat().st_ino != (shared / name).stat().st_ino


# ---------------------------------------------------------------------------
# 4. Support runtime packaging & symlink safety
# ---------------------------------------------------------------------------


def test_physical_members_do_not_expand_directory_or_binary_aliases(tmp_path):
    root = tmp_path / "support"
    lib = root / "venv/lib/python3.12/site-packages"
    lib.mkdir(parents=True)
    (lib / "example.py").write_text("value=1\n")
    (root / "venv/lib64").symlink_to("lib")
    (lib / "__pycache__").mkdir()
    (lib / "__pycache__/example.cpython-312.pyc").write_bytes(b"regenerable")
    (lib / "sourceless.pyc").write_bytes(b"required-bytecode-only-module")
    (root / "venv/.venv").symlink_to("/not-a-worker-dependency")
    names = [n for n, _ in critical_runtime._leaves(root)]
    assert names == [
        "venv/lib/python3.12/site-packages/example.py",
        "venv/lib/python3.12/site-packages/sourceless.pyc",
    ]
    links = list(critical_runtime._links(root))
    assert len(links) == 1 and links[0]["name"] == "support-python/venv/lib64"
    assert links[0]["target"] == "lib"
    assert (lib / "__pycache__/example.cpython-312.pyc").exists()


def test_receipt_relocation_omits_only_host_alias_and_preserves_donor(receipt_payload, tmp_path):
    source = receipt_payload
    before = (source / "support-payload.json").read_bytes()
    original = critical_runtime.support_receipt(source)
    assert next(r for r in original["members"] if r["path"] == "venv/.venv") == dict(
        path="venv/.venv", kind="symlink", mode=0o777, size=0, target="."
    )
    destination = bundle._relocate_python_runtime(source, tmp_path / "relocated", "/worker/support")
    receipt = critical_runtime.support_receipt(destination)
    assert receipt is not None
    rows = {r["path"]: r for r in receipt["members"]}
    assert set(rows) == {r["path"] for r in original["members"]} - {"venv/.venv"}
    assert not (destination / "venv/.venv").is_symlink()
    assert rows["venv/bin/python"]["target"] == os.readlink(destination / "venv/bin/python")
    assert (destination / "venv/bin/python").resolve() == destination / "python-runtime/bin/python"
    assert (destination / "python-runtime/bin/python").stat().st_ino == (
        source / "python-runtime/bin/python"
    ).stat().st_ino
    assert (source / "support-payload.json").read_bytes() == before
    assert os.readlink(source / "venv/.venv") == "."
    assert (source / "python-runtime/bin/python").stat().st_mode & 0o777 == 0o555


def test_receipt_relocation_still_fails_for_absent_genuine_member(receipt_payload, tmp_path):
    source = receipt_payload
    (source / "venv/bin/python").unlink()
    with pytest.raises(FileNotFoundError, match="venv/bin/python"):
        bundle._relocate_python_runtime(source, tmp_path / "relocated", "/worker/support")


@pytest.mark.parametrize("target", ["/etc", ".", "absent"])
def test_support_alias_escape_cycle_and_missing_target_rejected(tmp_path, target):
    (tmp_path / "alias").symlink_to(target)
    with pytest.raises((ValueError, RuntimeError, OSError)):
        list(critical_runtime._support_members(tmp_path))


@pytest.fixture
def linked_package(critical_package, tmp_path):
    _, _, requirements, worker = critical_package
    support = (Path(os.environ["BMS_CM_API_RUNTIME_DIR"]) / "current").resolve()
    real = support / "base/bin/python"
    real.parent.mkdir(parents=True)
    (support / "venv/bin/python").replace(real)
    (support / "venv/bin/python").symlink_to("../../base/bin/python")
    (support / "venv/lib64").symlink_to("lib")
    staging = tmp_path / "linked-staging"
    manifest, artifacts = critical_runtime.project_runtime(str(worker), staging)
    return manifest, artifacts, requirements, worker


def test_real_projection_and_actor_preserve_aliases_without_object_copies(linked_package, monkeypatch):
    manifest, artifacts, _, worker = linked_package
    rows = {r["name"]: r for r in manifest["artifacts"]}
    assert rows["support-python/venv/bin/python"]["kind"] == "runtime_link"
    assert rows["support-python/venv/lib64"]["kind"] == "runtime_link"
    assert all("/lib64/" not in r["name"] for r in manifest["artifacts"])
    assert all(rows[a.remote_destination].get("kind") != "runtime_link" for a in artifacts)
    m, storage, root = install_critical_fixture(linked_package, monkeypatch)
    assert m.install(root, manifest, m.boot_id(), storage)["release"]["state"] == "verified"
    release = m.release_path(root, manifest)
    assert (release / "support-python/venv/lib64").is_symlink()
    python = release / "support-python/venv/bin/python"
    assert python.is_symlink() and python.resolve() == release / "support-python/base/bin/python"
    binding = critical_runtime.runtime_binding(str(worker), manifest)
    assert binding["sha256"]["python"] == hashlib.sha256(python.read_bytes()).hexdigest()
    udocker_binding = critical_runtime.runtime_binding(str(worker), manifest, backend="udocker")
    for key in ("nextflow", "nextflow_container"):
        path = Path(udocker_binding["paths"][key])
        assert udocker_binding["sha256"][key] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert udocker_binding["environment"]["BMS_NEXTFLOW_EXECUTABLE"] == str(release / "bin/bms-nextflow")
    assert "PATH" not in udocker_binding["environment"]
    assert "BMS_NEXTFLOW_EXECUTABLE" not in binding["environment"]
    assert m.install(root, manifest, m.boot_id(), storage)["admission"]["additional_copy_bytes"] == 0
    python.unlink()
    python.symlink_to("/bin/sh")
    assert m.observe(root, manifest, storage)["state"] == "corrupt"
    with pytest.raises(ValueError, match="active_generation_damaged"):
        m.install(root, manifest, m.boot_id(), storage)


@pytest.mark.parametrize("target", ["/etc/passwd", "../../../../escape", ".", "missing", "../../.."])
def test_link_manifest_rejects_escape_cycle_or_undeclared_target(linked_package, target):
    manifest = copy.deepcopy(linked_package[0])
    row = next(r for r in manifest["artifacts"] if r["name"] == "support-python/venv/lib64")
    row.update(target=target, size_bytes=len(target.encode()), sha256=hashlib.sha256(target.encode()).hexdigest())
    with pytest.raises(ValueError, match="invalid_runtime_link"):
        managed_runtime.validate_manifest(manifest, artifact_cache)


def test_link_digest_is_not_trusted_without_exact_target_text(linked_package):
    manifest = copy.deepcopy(linked_package[0])
    next(r for r in manifest["artifacts"] if r.get("kind") == "runtime_link")["sha256"] = "a" * 64
    with pytest.raises(ValueError, match="invalid_runtime_link"):
        managed_runtime.validate_manifest(manifest, artifact_cache)


# ---------------------------------------------------------------------------
# 5. Warm work, source archive caching, compression, and archive safety
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_helper_reuses_verified_bytes_and_repairs_corruption(tmp_path, monkeypatch):
    uploads = []

    async def local_run(connection, argv, input_bytes=None, **kwargs):
        if input_bytes is not None:
            uploads.append(len(input_bytes))
        return subprocess.run(argv, input=input_bytes, capture_output=True, check=True)

    monkeypatch.setattr(remote_cache, "run_remote", local_run)
    connection = SimpleNamespace(remote_root=str(tmp_path / "worker"))
    first = Path(await remote_cache._install_helper(connection, remote_cache._noop))
    cold = len(uploads)
    await remote_cache._install_helper(connection, remote_cache._noop)
    assert cold > 0 and len(uploads) == cold
    original = first.read_bytes()
    first.write_bytes(b"corrupt")
    await remote_cache._install_helper(connection, remote_cache._noop)
    assert len(uploads) == cold + 1
    assert first.read_bytes() == original


@pytest.mark.asyncio
async def test_warm_helper_refuses_symlink_ancestor_before_skip(tmp_path, monkeypatch):
    uploads = []

    async def local_run(connection, argv, input_bytes=None, **kwargs):
        if input_bytes is not None:
            uploads.append(1)
        return subprocess.run(argv, input=input_bytes, capture_output=True, check=True)

    monkeypatch.setattr(remote_cache, "run_remote", local_run)
    real = tmp_path / "worker"
    await remote_cache._install_helper(SimpleNamespace(remote_root=str(real)), remote_cache._noop)
    cold = len(uploads)
    (tmp_path / "alias").symlink_to(real, target_is_directory=True)
    with pytest.raises(subprocess.CalledProcessError):
        await remote_cache._install_helper(SimpleNamespace(remote_root=str(tmp_path / "alias")), remote_cache._noop)
    assert len(uploads) == cold
    await remote_cache._install_helper(SimpleNamespace(remote_root=str(real)), remote_cache._noop)
    assert len(uploads) == cold


def _init_mini_repo(repo: Path, files: dict[str, bytes]) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()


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
    first = tmp_path / "attempt1"
    second = tmp_path / "attempt2"
    digest = bundle._staged_source_archive(repo, data, revision, first)

    def no_extract(*args):
        raise AssertionError("prewarm must not extract source")

    with monkeypatch.context() as patcher:
        patcher.setattr(bundle, "_safe_extract", no_extract)
        assert bundle._staged_source_archive(repo, data, revision, second, extract=False) == digest
    assert len(archives) == 1
    assert first.joinpath(".bms-source.tar.gz").read_bytes() == second.joinpath(".bms-source.tar.gz").read_bytes()
    assert [p.name for p in second.iterdir()] == [".bms-source.tar.gz"]
    first.joinpath("workflow.nf").write_text("changed")
    assert not second.joinpath("workflow.nf").exists()
    cached = data / "remote-execution/source-archives" / (revision + ".tar.gz")
    cached.write_bytes(b"corrupt")
    third = tmp_path / "attempt3"
    with pytest.raises(bundle.RemoteBundleError, match="Cached source archive changed"):
        bundle._staged_source_archive(repo, data, revision, third)
    assert not third.joinpath("workflow.nf").exists()
    recovered = tmp_path / "attempt4"
    assert bundle._staged_source_archive(repo, data, revision, recovered) == digest
    assert len(archives) == 2
    assert recovered.joinpath("workflow.nf").read_text() != first.joinpath("workflow.nf").read_text()


def test_source_extraction_does_not_hold_shared_revision_lock(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    revision = _init_mini_repo(repo, {"workflow.nf": b'process RUN { script: "echo ok" }\n'})
    data = tmp_path / "data"
    actual_extract = bundle._safe_extract

    def extract_without_serializing_attempts(archive, destination):
        lock_path = data / "remote-execution/source-archives" / (revision + ".lock")
        with lock_path.open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(lock, fcntl.LOCK_UN)
        actual_extract(archive, destination)

    monkeypatch.setattr(bundle, "_safe_extract", extract_without_serializing_attempts)
    bundle._staged_source_archive(repo, data, revision, tmp_path / "attempt1")
    bundle._staged_source_archive(repo, data, revision, tmp_path / "attempt2")
    assert (tmp_path / "attempt1/workflow.nf").read_bytes() == (tmp_path / "attempt2/workflow.nf").read_bytes()


def test_source_archive_retention_skips_in_use_revision(tmp_path):
    revisions = [f"{number:040x}" for number in range(4)]
    archives = [tmp_path / (revision + ".tar.gz") for revision in revisions]
    for number, archive in enumerate(archives):
        archive.write_bytes(b"archive")
        os.utime(archive, ns=(number + 1, number + 1))
    with (tmp_path / (revisions[1] + ".lock")).open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        bundle._prune_source_archives(tmp_path)
        assert not archives[0].exists()
        assert all(path.exists() for path in archives[1:])
    bundle._prune_source_archives(tmp_path)
    assert [path.exists() for path in archives] == [False, False, True, True]


def test_materialize_hashes_copy_once_and_refuses_corrupt_object(tmp_path, monkeypatch):
    store = artifact_cache.Cache(tmp_path / "cache/artifacts/v1")
    payload = b"fixture" * 4096
    item = {"sha256": hashlib.sha256(payload).hexdigest(), "size_bytes": len(payload)}
    source = Path(store.root / "incoming" / "source")
    source.write_bytes(payload)
    store.ingest(item, source)
    calls = []
    original = artifact_cache.verified

    def count_verify(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(artifact_cache, "verified", count_verify)
    destination = tmp_path / "attempt/runtime/model.bin"
    store.materialize(item, destination, tmp_path / "attempt")
    assert not calls
    assert destination.read_bytes() == payload
    object_file = Path(store.root / "objects/sha256" / item["sha256"][:2] / item["sha256"])
    object_file.chmod(0o600)
    object_file.write_bytes(b"wrong" + payload[5:])
    with pytest.raises(ValueError, match="hash_mismatch"):
        store.materialize(item, destination, tmp_path / "attempt")
    assert destination.read_bytes() == payload


@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize(
    "name,kind",
    [("../escape", tarfile.REGTYPE), ("/absolute", tarfile.REGTYPE), ("link", tarfile.SYMTYPE), ("link", tarfile.LNKTYPE)],
)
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


@pytest.mark.parametrize("suffix", [".tar", ".tar.gz"])
def test_worker_archive_authority_and_legacy_reads(tmp_path, suffix):
    source = tmp_path / "bundle/source"
    source.mkdir(parents=True)
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w"):
        pass
    payload = gzip.compress(data.getvalue(), mtime=0) if suffix.endswith("gz") else data.getvalue()
    path = source / (".bms-source" + suffix)
    path.write_bytes(payload)
    record = bundle._record_file(path, "source/" + path.name, "source").model_dump()
    envelope = dict(
        schema="bms.remote-execution.v1",
        command=["not-executed"],
        files=[record],
        source_archive_sha256=record["sha256"],
        working_directory=str(source),
        output_directory=str(tmp_path / "results"),
    )

    def save():
        (tmp_path / remote_worker.ENVELOPE_FILE).write_text(json.dumps(envelope))

    save()
    assert remote_worker.verify_bundle(tmp_path) == envelope
    envelope["source_archive_sha256"] = "0" * 64
    save()
    with pytest.raises(RuntimeError, match="source archive identity"):
        remote_worker.verify_bundle(tmp_path)
    envelope["source_archive_sha256"] = record["sha256"]
    other = source / (".bms-source.tar" if suffix.endswith("gz") else ".bms-source.tar.gz")
    other.write_bytes(payload)
    envelope["files"].append(bundle._record_file(other, "source/" + other.name, "source").model_dump())
    save()
    with pytest.raises(RuntimeError, match="source archive identity"):
        remote_worker.verify_bundle(tmp_path)
    envelope["files"] = [record]
    save()
    path.write_bytes(b"x" * len(payload))
    with pytest.raises(RuntimeError, match="bundle file hash mismatch"):
        remote_worker.verify_bundle(tmp_path)


def test_compressed_cache_digest_checked_before_extract(tmp_path):
    payload = gzip.compress(b"not even a tar", mtime=0)
    item = {"sha256": hashlib.sha256(payload).hexdigest(), "size_bytes": len(payload)}
    store = artifact_cache.Cache(tmp_path / "cache")
    incoming = tmp_path / "cache/incoming/upload"
    incoming.write_bytes(payload)
    store.ingest(item, incoming)
    obj = tmp_path / "cache/objects/sha256" / item["sha256"][:2] / item["sha256"]
    obj.chmod(0o600)
    obj.write_bytes(b"x" * len(payload))
    with pytest.raises(ValueError, match="corrupt_source_archive"):
        store.extract_source(item, tmp_path / "extracted")
    assert not (tmp_path / "extracted").exists()


def test_revision_inventory_reuse_excludes_only_android_distribution(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    payloads = {
        "workflow.nf": b"workflow {}",
        "artifacts/android/phone.apk": b"inert distribution",
        "tests/native_fixture.apk": b"not a distribution payload",
        "platform/frontend/src/App.tsx": b"export default 1",
    }
    revision = _init_mini_repo(repo, payloads)
    reads = []
    actual = bundle._source_archive_members

    def counted(path):
        reads.append(str(path))
        return actual(path)

    monkeypatch.setattr(bundle, "_source_archive_members", counted)
    data = tmp_path / "data"
    first, second = tmp_path / "first", tmp_path / "second"
    digest = bundle._staged_source_archive(repo, data, revision, first, extract=False)
    records = bundle._source_archive_records(first / ".bms-source.tar.gz", digest)
    expected = {"source/" + name for name in payloads if name != "artifacts/android/phone.apk"}
    assert {row.relative_path for row in records} == expected | {"source/.bms-source.tar.gz"}
    assert len(reads) == 1
    assert bundle._staged_source_archive(repo, data, revision, second, extract=False) == digest
    warm = bundle._source_archive_records(second / ".bms-source.tar.gz", digest)
    assert [row.model_dump() for row in warm] == [row.model_dump() for row in records]
    assert len(reads) == 1
    assert first.joinpath(".bms-source.tar.gz").stat().st_ino != second.joinpath(".bms-source.tar.gz").stat().st_ino
    records[1].relative_path = "caller-local-change"
    assert bundle._source_archive_records(second / ".bms-source.tar.gz", digest)[1].relative_path != "caller-local-change"
    cached = data / "remote-execution/source-archives" / (revision + ".tar.gz")
    bundle._SOURCE_ARCHIVE_DIGESTS.pop(str(cached))
    assert bundle._staged_source_archive(repo, data, revision, tmp_path / "restart", extract=False) == digest
    assert len(reads) == 2


def test_cold_worker_members_stream_once_and_warm_reuses_inventory(tmp_path, monkeypatch):
    payloads = {"main.nf": b"workflow {}", "scripts/run.py": b"print(1)\n" * 100}
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as archive:
        for name, payload in payloads.items():
            member = tarfile.TarInfo(name)
            member.size, member.mode = len(payload), 0o755 if name.endswith(".py") else 0o644
            archive.addfile(member, io.BytesIO(payload))
    data = raw.getvalue()
    item = {"sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}
    store = artifact_cache.Cache(tmp_path / "cache")
    incoming = Path(store.root) / "incoming/source"
    incoming.write_bytes(data)
    store.ingest(item, incoming)
    stale = Path(store.root) / "archives" / (".source-member-" + item["sha256"] + "-old")
    stale.write_bytes(b"interrupted member")
    unrelated = Path(store.root) / "archives" / (".source-member-" + "f" * 64 + "-other")
    unrelated.write_bytes(b"other archive owner")
    reads = []
    actual = tarfile.TarFile.extractfile

    def counted(archive, member):
        reads.append(member.name)
        return actual(archive, member)

    monkeypatch.setattr(tarfile.TarFile, "extractfile", counted)
    first, second = tmp_path / "first", tmp_path / "second"
    store.extract_source(item, first, immutable=True)
    assert reads == list(payloads)
    assert not stale.exists() and unrelated.read_bytes() == b"other archive owner"
    assert list((Path(store.root) / "archives").glob(".source-member-" + item["sha256"] + "-*")) == []
    store.extract_source(item, second, immutable=True)
    assert reads == list(payloads)
    for name, payload in payloads.items():
        assert (first / name).read_bytes() == (second / name).read_bytes() == payload
        assert (first / name).stat().st_mode & 0o777 == (0o555 if name.endswith(".py") else 0o444)
        assert (first / name).stat().st_ino != (second / name).stat().st_ino


# ---------------------------------------------------------------------------
# 6. Bundle transfer mode preservation & cancellation reaping
# ---------------------------------------------------------------------------


def test_package_binds_executable_mode(tmp_path):
    executable = tmp_path / "python"
    executable.write_bytes(b"executable")
    executable.chmod(0o755)
    record = bundle._record_file(executable, "runtime/python", "runtime")
    assert record.model_dump()["mode"] == 0o555
    assert executable.stat().st_mode & 0o777 == 0o755


@pytest.mark.parametrize("mode", [0o4755, 0o2755, 0o1755])
def test_packaging_rejects_unapproved_special_modes(tmp_path, mode):
    path = tmp_path / "helper"
    path.write_bytes(b"helper")
    path.chmod(mode)
    with pytest.raises(bundle.RemoteBundleError, match="mode"):
        bundle._record_file(path, "runtime/helper", "runtime")


@pytest.mark.asyncio
async def test_real_local_rsync_preserves_executable_metadata(tmp_path):
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    source.mkdir()
    destination.mkdir()
    executable = source / "helper"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o775)
    before = bundle._record_file(executable, "runtime/helper", "runtime")
    result = await transport._run(["rsync", "--archive", str(source) + "/", str(destination) + "/"])
    assert result.returncode == 0
    assert bundle._record_file(destination / "helper", "runtime/helper", "runtime") == before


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
async def test_upload_preserves_approved_modes(tmp_path, monkeypatch):
    captured = []

    async def run(argv, **kwargs):
        captured.extend(argv)
        return transport.CommandResult(0, "", "")

    monkeypatch.setattr(transport, "_run", run)
    monkeypatch.setattr(transport, "_ssh_base", lambda connection: ["ssh", "worker"])
    connection = transport.RemoteConnection("test", "unused", 22, "user", "/remote")
    await transport.rsync_to_remote(connection, tmp_path, "/remote")
    assert "--archive" in captured
    assert not any(arg.startswith("--chmod=") for arg in captured)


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
