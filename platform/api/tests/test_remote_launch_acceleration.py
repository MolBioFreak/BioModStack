"""Unit and integration tests for Workstream 3 remote launch acceleration (R10, R11, R12, R14, R21)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from types import SimpleNamespace
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, ExecutionTarget, Job
from services.remote_execution import (
    bundle as bundle_module,
    cache as cache_module,
    claims as claims_module,
    executor as executor_module,
    transport as transport_module,
)
from lib import shared_runtime_images as sri
from services.remote_execution.contracts import RemoteAttemptStatus
from tools import (
    bms_artifact_cache as artifact_cache_tool,
    bms_container as container_tool,
    bms_remote_worker as worker_tool,
)


def _no_reflink(*_args, **_kwargs):
    raise OSError(errno.EOPNOTSUPP, "reflink unavailable")


def _make_source_tarball(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in sorted(members.items()):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = 0o644
            info.mtime = 0
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# ---------------------------------------------------------------------------
# R10: Process-level verified stamp caches for immutable SIFs & weights
# ---------------------------------------------------------------------------


def test_r10_image_stamp_cache_hits_and_rehashes_on_stat_change_or_tamper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle_module.clear_verified_stamp_caches()
    try:
        donor = tmp_path / "donor.sif"
        payload = b"SIF-IMMUTABLE-IMAGE-BODY-v1" * 128
        donor.write_bytes(payload)
        expected_sha = hashlib.sha256(payload).hexdigest()

        store = tmp_path / ".image-store"
        published = sri.publish_image(donor, store, expected_sha)

        hash_calls = 0
        real_hash = sri._hash

        def counted_hash(fd: int) -> str:
            nonlocal hash_calls
            hash_calls += 1
            return real_hash(fd)

        monkeypatch.setattr(sri, "_hash", counted_hash)

        # First call performs full SHA-256 verification and populates stamp cache.
        rec1 = bundle_module._record_file(published, "runtime/containers/protenix.sif", "runtime")
        assert rec1.sha256 == expected_sha
        assert hash_calls == 1

        # Subsequent calls hit the stamp cache (0 full body reads) while still
        # enforcing no-follow 0400/0500 checks.
        rec2 = bundle_module._record_file(published, "runtime/containers/protenix.sif", "runtime")
        rec3 = bundle_module._record_file(published, "runtime/containers/protenix.sif", "runtime")
        assert rec2.sha256 == expected_sha
        assert rec3.sha256 == expected_sha
        assert hash_calls == 1

        # Writable file mode (0600) must still fail closed even on a warm cache hit.
        os.chmod(published.parent, 0o700)
        os.chmod(published, 0o600)
        os.chmod(published.parent, 0o500)
        with pytest.raises(sri.SharedRuntimeImageError, match="single-link readonly"):
            bundle_module._record_file(published, "runtime/containers/protenix.sif", "runtime")

        # Restoring 0400 changed ctime_ns -> stamp mismatch forces full re-hash!
        os.chmod(published.parent, 0o700)
        os.chmod(published, 0o400)
        os.chmod(published.parent, 0o500)
        rec4 = bundle_module._record_file(published, "runtime/containers/protenix.sif", "runtime")
        assert rec4.sha256 == expected_sha
        assert hash_calls == 2

        # Tampering with bytes (same size) and restoring 0400/0500 must fail closed via re-hash!
        os.chmod(published.parent, 0o700)
        os.chmod(published, 0o600)
        tampered = b"X" + payload[1:]
        assert len(tampered) == len(payload)
        published.write_bytes(tampered)
        os.chmod(published, 0o400)
        os.chmod(published.parent, 0o500)
        with pytest.raises(sri.SharedRuntimeImageError, match="SHA-256 differs"):
            bundle_module._record_file(published, "runtime/containers/protenix.sif", "runtime")
        assert hash_calls == 3

        # Restore original bytes and verify eviction bound is honored.
        os.chmod(published.parent, 0o700)
        os.chmod(published, 0o600)
        published.write_bytes(payload)
        os.chmod(published, 0o400)
        os.chmod(published.parent, 0o500)
        with sri._VERIFIED_IMAGE_STAMPS_LOCK:
            sri._VERIFIED_IMAGE_STAMPS.clear()
            for idx in range(sri._VERIFIED_IMAGE_STAMPS_MAX + 10):
                sri._VERIFIED_IMAGE_STAMPS[(f"/fake/{idx}", expected_sha)] = (0, idx, 1, 1, 1)
        rec5 = bundle_module._record_file(published, "runtime/containers/protenix.sif", "runtime")
        assert rec5.sha256 == expected_sha
        assert len(sri._VERIFIED_IMAGE_STAMPS) <= sri._VERIFIED_IMAGE_STAMPS_MAX
    finally:
        bundle_module.clear_verified_stamp_caches()


def test_r10_weight_stamp_cache_hits_and_never_caches_writable_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle_module.clear_verified_stamp_caches()
    try:
        weights_dir = tmp_path / "weights" / "colabfold_cuda" / "af3am-protenix2"
        weights_dir.mkdir(parents=True)
        weight_file = weights_dir / "model.bin"
        weight_file.write_bytes(b"WEIGHT-BYTES-V1")
        weight_file.chmod(0o444)

        input_file = tmp_path / "inputs" / "query.fasta"
        input_file.parent.mkdir(parents=True)
        input_file.write_bytes(b">q\nACDEFGHIK\n")

        hashed_paths: list[Path] = []
        real_sha = bundle_module._sha256_file

        def counted_sha(path: Path) -> str:
            hashed_paths.append(path.resolve())
            return real_sha(path)

        monkeypatch.setattr(bundle_module, "_sha256_file", counted_sha)

        # First call hashes the weight file.
        first = bundle_module._records_for_source(
            weights_dir, "runtime/weights/colabfold_cuda/af3am-protenix2", "runtime"
        )
        assert len(first) == 1
        assert hashed_paths == [weight_file.resolve()]

        # Second call (new launch, no shared invocation dict) reuses process stamp cache.
        second = bundle_module._records_for_source(
            weights_dir, "runtime/weights/colabfold_cuda/af3am-protenix2", "runtime"
        )
        assert second[0].sha256 == first[0].sha256
        assert hashed_paths == [weight_file.resolve()]

        # Mutating the weight file (same byte length) changes file_stamp -> immediate re-hash.
        weight_file.chmod(0o644)
        weight_file.write_bytes(b"WEIGHT-BYTES-V2")
        weight_file.chmod(0o444)
        third = bundle_module._records_for_source(
            weights_dir, "runtime/weights/colabfold_cuda/af3am-protenix2", "runtime"
        )
        assert third[0].sha256 == hashlib.sha256(b"WEIGHT-BYTES-V2").hexdigest()
        assert third[0].sha256 != first[0].sha256
        assert len(hashed_paths) == 2

        # Writable inputs (role == 'input') must NEVER use the process stamp cache.
        hashed_paths.clear()
        in1 = bundle_module._records_for_source(input_file, "inputs/query.fasta", "input")
        in2 = bundle_module._records_for_source(input_file, "inputs/query.fasta", "input")
        assert in1[0].sha256 == in2[0].sha256
        assert len(hashed_paths) == 2
    finally:
        bundle_module.clear_verified_stamp_caches()


# ---------------------------------------------------------------------------
# R11: Scoped per-target SSH ControlMaster reuse for Vast & GCP
# ---------------------------------------------------------------------------


def test_r11_vast_gcp_controlmaster_scoping_openssh_security_and_opt_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key1 = tmp_path / "id_ed25519_a"
    key2 = tmp_path / "id_ed25519_b"
    key1.write_text("dummy-key-a", encoding="utf-8")
    key2.write_text("dummy-key-b", encoding="utf-8")
    known = tmp_path / "known_hosts"
    known.write_text("", encoding="utf-8")

    # Use a short data_root first, then a deeply nested one to test the /tmp fallback.
    short_data = tmp_path / "d"
    short_data.mkdir()
    monkeypatch.setattr(transport_module, "get_data_root", lambda: short_data)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key1))
    monkeypatch.setenv("BMS_REMOTE_KNOWN_HOSTS", str(known))
    monkeypatch.delenv("BMS_REMOTE_SSH_MULTIPLEX", raising=False)

    vast_target = SimpleNamespace(
        id="vast:42",
        provider="vast",
        host="203.0.113.42",
        port=2242,
        username="root",
        remote_root="/opt/biomodstack",
        host_key_sha256="a" * 64,
    )
    gcp_target = SimpleNamespace(
        id="gcp:g4-1",
        provider="gcp",
        host="203.0.113.42",
        port=2242,
        username="root",
        remote_root="/opt/biomodstack",
        host_key_sha256="a" * 64,
    )
    vast_conn = transport_module.RemoteConnection.from_target(vast_target)
    gcp_conn = transport_module.RemoteConnection.from_target(gcp_target)
    assert vast_conn.host_key_sha256 == "a" * 64
    assert gcp_conn.host_key_sha256 == "a" * 64

    # Vast & GCP pinned connections get distinct scoped ControlMaster sockets.
    vast_sock = transport_module.ssh_control_socket_path(vast_conn, create=True)
    gcp_sock = transport_module.ssh_control_socket_path(gcp_conn, create=True)
    assert vast_sock is not None and gcp_sock is not None
    assert vast_sock != gcp_sock
    assert len(str(vast_sock).encode("utf-8")) < 95
    assert (vast_sock.parent.stat().st_mode & 0o777) == 0o700

    # Changing host_key_sha256 or private_key_path yields a distinct socket path.
    rotated_key_conn = transport_module.RemoteConnection.from_target(
        SimpleNamespace(**{**vars(vast_target), "host_key_sha256": "b" * 64})
    )
    assert transport_module.ssh_control_socket_path(rotated_key_conn) != vast_sock
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key2))
    assert transport_module.ssh_control_socket_path(vast_conn) != vast_sock
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key1))

    # Validate effective OpenSSH config via real `ssh -G`.
    argv = transport_module._ssh_base(vast_conn)
    assert "ControlMaster=auto" in argv
    assert "ControlPersist=120s" in argv
    assert any(arg.startswith("ControlPath=") and str(vast_sock) in arg for arg in argv)
    rendered = subprocess.run([*argv[:-1], "-G", argv[-1]], capture_output=True, text=True, check=True)
    cfg = dict(line.split(" ", 1) for line in rendered.stdout.splitlines() if " " in line)
    assert cfg["controlmaster"] == "auto"
    assert cfg["controlpersist"] == "120"
    assert cfg["controlpath"] == str(vast_sock)
    assert cfg["stricthostkeychecking"] == "true"
    assert cfg["identitiesonly"] == "yes"
    assert cfg["identityagent"] == "none"
    assert cfg["batchmode"] == "yes"
    assert cfg["serveraliveinterval"] == "30"
    assert cfg["userknownhostsfile"] == str(known)

    # Long data_root falls back to /tmp/bms-ssh-mux-<uid> to stay under AF_UNIX limit.
    long_data = tmp_path / ("x" * 70) / "deep-data-root"
    long_data.mkdir(parents=True)
    monkeypatch.setattr(transport_module, "get_data_root", lambda: long_data)
    fallback_sock = transport_module.ssh_control_socket_path(vast_conn, create=True)
    assert fallback_sock is not None
    assert fallback_sock.parent == Path(f"/tmp/bms-ssh-mux-{os.getuid()}")
    assert len(str(fallback_sock).encode("utf-8")) < 90
    monkeypatch.setattr(transport_module, "get_data_root", lambda: short_data)

    # Unpinned connections (no host_key_sha256) never multiplex.
    unpinned_conn = transport_module.RemoteConnection("fixture", "203.0.113.42", 2242, "root", "/opt/biomodstack")
    assert "ControlMaster=no" in transport_module._ssh_base(unpinned_conn)
    assert "ControlPath=none" in transport_module._ssh_base(unpinned_conn)

    # Opt-out kill switch BMS_REMOTE_SSH_MULTIPLEX=0 disables multiplexing.
    monkeypatch.setenv("BMS_REMOTE_SSH_MULTIPLEX", "0")
    disabled_argv = transport_module._ssh_base(vast_conn)
    assert "ControlMaster=no" in disabled_argv
    assert "ControlPath=none" in disabled_argv

    # Colab connections never receive Vast/GCP mux sockets.
    monkeypatch.delenv("BMS_REMOTE_SSH_MULTIPLEX", raising=False)
    colab_conn = transport_module.RemoteConnection(
        "colab:ep1", "colab-runtime", 443, "root", "/opt/biomodstack",
        provider="colab", colab_endpoint="ep1", host_key_sha256="c" * 64,
    )
    assert transport_module.ssh_control_socket_path(colab_conn) is None


@pytest.mark.asyncio
async def test_r11_stale_control_socket_recovery_and_auth_failure_no_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = tmp_path / "id_ed25519"
    key.write_text("dummy-key", encoding="utf-8")
    data_root = tmp_path / "d"
    data_root.mkdir()
    monkeypatch.setattr(transport_module, "get_data_root", lambda: data_root)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key))
    monkeypatch.setenv("BMS_REMOTE_KNOWN_HOSTS", str(tmp_path / "known_hosts"))
    monkeypatch.delenv("BMS_REMOTE_SSH_MULTIPLEX", raising=False)

    conn = transport_module.RemoteConnection(
        "vast:99", "203.0.113.99", 2299, "root", "/opt/biomodstack",
        provider="vast", host_key_sha256="d" * 64,
    )
    sock = transport_module.ssh_control_socket_path(conn, create=True)
    assert sock is not None

    # 1. Stale/corrupt socket causes rc=255 -> unlinked cleanly and retried once!
    sock.write_text("stale-corrupt-socket", encoding="utf-8")
    attempts: list[list[str]] = []

    async def fake_run_recover(argv, **_kwargs):
        attempts.append(list(argv))
        if len(attempts) == 1:
            return transport_module.CommandResult(
                255, "", "Control socket connect(/tmp/dead.sock): Connection refused\n"
            )
        return transport_module.CommandResult(0, "recovered\n", "")

    monkeypatch.setattr(transport_module, "_run", fake_run_recover)
    res = await transport_module.run_remote(conn, ["echo", "hi"])
    assert res.stdout == "recovered\n"
    assert len(attempts) == 2
    assert not sock.exists()

    # 2. Stale socket during rsync_to_remote (rc=12) also cleans up and retries once.
    sock.write_text("stale-corrupt-socket", encoding="utf-8")
    src = tmp_path / "payload.txt"
    src.write_text("hello", encoding="utf-8")
    rsync_attempts = 0

    async def fake_rsync_recover(argv, **_kwargs):
        nonlocal rsync_attempts
        rsync_attempts += 1
        if rsync_attempts == 1:
            return transport_module.CommandResult(
                12, "", "mux_client_request_session: session request failed\n"
            )
        return transport_module.CommandResult(0, "", "")

    monkeypatch.setattr(transport_module, "_run", fake_rsync_recover)
    await transport_module.rsync_to_remote(conn, src, "/opt/biomodstack/in")
    assert rsync_attempts == 2
    assert not sock.exists()

    # 3. Host key verification failure must NEVER trigger mux cleanup/retry.
    auth_attempts = 0

    async def fake_host_key_fail(argv, **_kwargs):
        nonlocal auth_attempts
        auth_attempts += 1
        return transport_module.CommandResult(
            255, "", "Host key verification failed.\r\n"
        )

    monkeypatch.setattr(transport_module, "_run", fake_host_key_fail)
    with pytest.raises(transport_module.RemoteConnectionError):
        await transport_module.run_remote(conn, ["true"])
    assert auth_attempts == 1

    # 4. close_target_connections cleans up any leftover socket file.
    sock.write_text("leftover", encoding="utf-8")
    assert await transport_module.close_target_connections(conn) is True
    assert not sock.exists()


# ---------------------------------------------------------------------------
# R12 + R21: Coalesced staging, nv_compute_cache, verify_bundle fast path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_r12_r21_stage_bundle_coalesces_mkdir_creates_nv_cache_and_parallelizes_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local_attempt = tmp_path / "attempt"
    local_attempt.mkdir()
    in1 = tmp_path / "seq.fasta"
    in1.write_text(">A\nAAA\n", encoding="utf-8")
    in2_dir = tmp_path / "msa_dir"
    in2_dir.mkdir()
    (in2_dir / "a.a3m").write_text(">A\nAAA\n", encoding="utf-8")

    bundle = SimpleNamespace(
        remote_runtime_dir="/opt/biomodstack/attempts/att-1/materialized/runtime",
        remote_attempt_dir="/opt/biomodstack/attempts/att-1",
        remote_source_dir="/opt/biomodstack/attempts/att-1/materialized/source",
        local_attempt_dir=local_attempt,
        input_transfers=(
            bundle_module.TransferPlan(in1, "/opt/biomodstack/attempts/att-1/bundle/inputs/seq.fasta"),
            bundle_module.TransferPlan(in2_dir, "/opt/biomodstack/attempts/att-1/bundle/inputs/msa_dir"),
        ),
    )

    commands: list[list[str]] = []
    ln_started = 0
    both_ln_concurrent = asyncio.Event()

    async def fake_stage_cached(**_kwargs):
        return []

    async def fake_run_remote(_conn, argv, **_kwargs):
        nonlocal ln_started
        commands.append(list(argv))
        if argv[:2] == ["ln", "-sfn"]:
            ln_started += 1
            if ln_started == 2:
                both_ln_concurrent.set()
            await asyncio.wait_for(both_ln_concurrent.wait(), timeout=2.0)
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    async def fake_rsync(*_args, **_kwargs):
        return None

    monkeypatch.setattr(cache_module, "stage_cached_bundle", fake_stage_cached)
    monkeypatch.setattr(executor_module, "run_remote", fake_run_remote)
    monkeypatch.setattr(executor_module, "rsync_to_remote", fake_rsync)

    await executor_module._stage_bundle(None, bundle)

    # Exactly ONE mkdir -p call covering runtime, attempt, jit, nv_compute_cache, and all input parents.
    mkdir_calls = [cmd for cmd in commands if cmd[:2] == ["mkdir", "-p"]]
    assert len(mkdir_calls) == 1
    created = set(mkdir_calls[0][2:])
    assert "/opt/biomodstack/attempts/att-1/materialized/runtime/containers" in created
    assert "/opt/biomodstack/attempts/att-1/work" in created
    assert "/opt/biomodstack/cache/jit" in created
    assert "/opt/biomodstack/cache/jit/nv_compute_cache" in created
    assert "/opt/biomodstack/attempts/att-1/bundle/inputs" in created
    assert "/opt/biomodstack/attempts/att-1/bundle/inputs/msa_dir" in created

    # Both ln -sfn commands ran concurrently in 1 parallel wave.
    assert both_ln_concurrent.is_set()
    ln_calls = [cmd for cmd in commands if cmd[:2] == ["ln", "-sfn"]]
    assert len(ln_calls) == 2


def test_r21_bundle_environment_sets_cuda_compute_cache_and_lazy_loading() -> None:
    src = Path(bundle_module.__file__).read_text(encoding="utf-8")
    assert '"CUDA_CACHE_PATH": f"{remote_root}/cache/jit/nv_compute_cache"' in src
    assert '"CUDA_CACHE_MAXSIZE": "2147483648"' in src
    assert '"CUDA_MODULE_LOADING": "LAZY"' in src


@pytest.mark.asyncio
async def test_r12_cache_stage_coalesces_uncached_runtime_mkdirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote_root = tmp_path / "remote"
    remote_root.mkdir()
    attempt_id = str(uuid.uuid4())
    generation = remote_root / "attempts" / attempt_id / "materialized"
    local_rt = tmp_path / "local-runtime"
    (local_rt / "support-python" / "venv" / "bin").mkdir(parents=True)
    cfg = local_rt / "support-python" / "venv" / "pyvenv.cfg"
    cfg.write_text("home = /usr/bin\n", encoding="utf-8")
    cfg.chmod(0o644)
    listing = local_rt / ".bms-runtime-images.json"
    listing.write_text('{"schema":"bms.runtime-image-references.v1","images":[]}', encoding="utf-8")
    listing.chmod(0o644)

    bundle = SimpleNamespace(
        attempt_id=attempt_id,
        remote_source_dir=str(generation / "source"),
        remote_runtime_dir=str(generation / "runtime"),
        weight_layout=(),
        runtime_weights=(),
        source_transfer=bundle_module.TransferPlan(tmp_path / "src", str(generation / "source")),
        runtime_transfers=(bundle_module.TransferPlan(local_rt, str(generation / "runtime")),),
        runtime_images=(),
        envelope=SimpleNamespace(
            files=[
                bundle_module._record_file(cfg, "runtime/support-python/venv/pyvenv.cfg", "runtime"),
                bundle_module._record_file(listing, "runtime/.bms-runtime-images.json", "runtime"),
            ]
        ),
    )

    remote_cmds: list[list[str]] = []

    async def fake_run_remote(_conn, argv, input_bytes=None, **_kwargs):
        remote_cmds.append(list(argv))
        return subprocess.run(argv, input=input_bytes, capture_output=True, check=True)

    async def fake_rsync(_conn, src, dst, **_kwargs):
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    monkeypatch.setattr(cache_module, "run_remote", fake_run_remote)
    monkeypatch.setattr(cache_module, "rsync_to_remote", fake_rsync)

    conn = SimpleNamespace(remote_root=str(remote_root))
    await cache_module.stage_cached_bundle(connection=conn, bundle=bundle)

    # Zero separate mkdir -p calls were needed for the uncached runtime files.
    assert not any(cmd[:2] == ["mkdir", "-p"] for cmd in remote_cmds)
    assert (generation / "runtime" / "support-python" / "venv" / "pyvenv.cfg").is_file()
    assert (generation / "runtime" / ".bms-runtime-images.json").is_file()


def test_r12_verify_bundle_cas_source_marker_fast_path_and_tamper_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_root = tmp_path / "cache"
    store = artifact_cache_tool.Cache(cache_root)
    members = {
        "main.nf": b"workflow { }\n",
        "scripts/a.py": b"print('a')\n",
        "scripts/b.py": b"print('b')\n",
        "modules/fold.nf": b"process Fold {}\n",
    }
    archive_bytes = _make_source_tarball(members)
    archive_sha = hashlib.sha256(archive_bytes).hexdigest()
    archive_item = {"sha256": archive_sha, "size_bytes": len(archive_bytes)}

    op_id = str(uuid.uuid4())
    batch_id = uuid.uuid4().hex
    incoming = Path(str(store.incoming_batch(op_id, batch_id, create=True))) / archive_sha
    incoming.write_bytes(archive_bytes)
    store.ingest(archive_item, incoming)

    attempt_dir = tmp_path / "attempts" / "att-fast"
    mat_source = attempt_dir / "materialized" / "source"
    mat_source.mkdir(parents=True)
    store.materialize(archive_item, mat_source / ".bms-source.tar.gz", mat_source, 0o444)
    res = store.extract_source(archive_item, str(mat_source), immutable=True)
    assert res["state"] == "ready"

    marker_path = mat_source / ".bms-source-verified.json"
    assert marker_path.is_file() and (marker_path.stat().st_mode & 0o777) == 0o444

    (attempt_dir / "bundle" / "inputs").mkdir(parents=True)
    (attempt_dir / "bundle" / "source").symlink_to(mat_source)
    input_file = attempt_dir / "bundle" / "inputs" / "query.fasta"
    input_file.write_bytes(b">q\nACDEF\n")
    input_file.chmod(0o644)

    file_records = [
        {
            "relative_path": "source/.bms-source.tar.gz",
            "size_bytes": len(archive_bytes),
            "sha256": archive_sha,
            "role": "source",
            "mode": 0o444,
        },
        *[
            {
                "relative_path": f"source/{name}",
                "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "role": "source",
                "mode": 0o444,
            }
            for name, data in sorted(members.items())
        ],
        {
            "relative_path": "inputs/query.fasta",
            "size_bytes": len(b">q\nACDEF\n"),
            "sha256": hashlib.sha256(b">q\nACDEF\n").hexdigest(),
            "role": "input",
            "mode": 0o644,
        },
    ]
    envelope = {
        "schema": "bms.remote-execution.v1",
        "job_id": "job-fast",
        "attempt_id": "att-fast",
        "source_revision": "a" * 40,
        "source_tree": "b" * 40,
        "source_archive_sha256": archive_sha,
        "command": ["true"],
        "working_directory": str(mat_source),
        "output_directory": str(attempt_dir / "results"),
        "environment": {},
        "files": file_records,
    }
    (attempt_dir / worker_tool.ENVELOPE_FILE).write_text(json.dumps(envelope), encoding="utf-8")

    # 1. Warm CAS marker path: archive + private input hashed, source leaves stat-verified!
    hashed_files: list[str] = []
    real_sha = worker_tool.sha256_file

    def tracked_sha(path: Path) -> str:
        hashed_files.append(path.name)
        return real_sha(path)

    monkeypatch.setattr(worker_tool, "sha256_file", tracked_sha)
    worker_tool.verify_bundle(attempt_dir)
    assert ".bms-source.tar.gz" in hashed_files
    assert "query.fasta" in hashed_files
    for source_name in ("main.nf", "a.py", "b.py", "fold.nf"):
        assert source_name not in hashed_files

    # 2. Tampering with a source member (even same size) changes ctime_ns -> falls back to sha256_file -> fails closed!
    tampered = mat_source / "scripts" / "a.py"
    tampered.chmod(0o644)
    tampered.write_bytes(b"print('X')\n")
    tampered.chmod(0o444)
    hashed_files.clear()
    with pytest.raises(RuntimeError, match="bundle file hash mismatch: source/scripts/a.py"):
        worker_tool.verify_bundle(attempt_dir)
    assert "a.py" in hashed_files

    # Restore exact original bytes -> still passes via fallback without any new refusal gate.
    tampered.chmod(0o644)
    tampered.write_bytes(members["scripts/a.py"])
    tampered.chmod(0o444)
    hashed_files.clear()
    worker_tool.verify_bundle(attempt_dir)
    assert "a.py" in hashed_files
    assert "b.py" not in hashed_files  # untouched sibling stays on fast path

    # 3. Missing marker degrades cleanly to full SHA-256 verification of all source members.
    marker_path.chmod(0o644)
    marker_path.unlink()
    hashed_files.clear()
    worker_tool.verify_bundle(attempt_dir)
    assert {"main.nf", "a.py", "b.py", "fold.nf", "query.fasta", ".bms-source.tar.gz"} <= set(hashed_files)


def test_r12_worker_prepare_and_run_verifies_once_not_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempt_dir = tmp_path / "attempt"
    source_dir = attempt_dir / "bundle" / "source"
    source_dir.mkdir(parents=True)
    archive = source_dir / ".bms-source.tar"
    archive.write_bytes(b"archive-bytes")
    archive.chmod(0o444)
    archive_sha = hashlib.sha256(b"archive-bytes").hexdigest()

    envelope = {
        "schema": "bms.remote-execution.v1",
        "job_id": "job-1",
        "attempt_id": "att-1",
        "source_revision": "a" * 40,
        "source_tree": "b" * 40,
        "source_archive_sha256": archive_sha,
        "command": ["true"],
        "working_directory": str(source_dir),
        "output_directory": str(attempt_dir / "results"),
        "environment": {},
        "files": [
            {
                "relative_path": "source/.bms-source.tar",
                "size_bytes": len(b"archive-bytes"),
                "sha256": archive_sha,
                "role": "source",
                "mode": 0o444,
            }
        ],
    }
    (attempt_dir / worker_tool.ENVELOPE_FILE).write_text(json.dumps(envelope), encoding="utf-8")

    # Parser accepts both `prepare-and-run` and `run --prepare`.
    parsed1 = worker_tool.parser().parse_args(["prepare-and-run", "--attempt-dir", str(attempt_dir)])
    assert parsed1.command == "prepare-and-run"
    parsed2 = worker_tool.parser().parse_args(["run", "--attempt-dir", str(attempt_dir), "--prepare"])
    assert parsed2.command == "run" and parsed2.prepare is True

    verify_calls = 0
    real_verify = worker_tool.verify_bundle

    def counted_verify(path: Path) -> dict:
        nonlocal verify_calls
        verify_calls += 1
        return real_verify(path)

    class _FakeProc:
        pid = 424242

        def poll(self):
            return None

    def fake_popen(*_args, **_kwargs):
        st = worker_tool.load_json(worker_tool.status_path(attempt_dir))
        st.update(
            state="running",
            supervisor_pid=424242,
            supervisor_start_ticks=12345,
            workflow_pid=424243,
            workflow_start_ticks=12346,
            started_at=worker_tool.utc_now(),
        )
        worker_tool.atomic_json(worker_tool.status_path(attempt_dir), st)
        return _FakeProc()

    monkeypatch.setattr(worker_tool, "verify_bundle", counted_verify)
    monkeypatch.setattr(worker_tool.subprocess, "Popen", fake_popen)

    started = worker_tool.start(attempt_dir)
    assert started["state"] == "running"
    assert verify_calls == 1


# ---------------------------------------------------------------------------
# R14: Colab cow weight projection scoping & post-run GPU lease release
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "active_weights,expected_copy_names",
    [
        (
            ["colabfold_cuda/af3am-protenix2", "protenix/common/components.cif"],
            ["colabfold_cuda/af3am-protenix2/weights.bin", "protenix/common/components.cif"],
        ),
        (
            ["colabfold_cuda/af3am-boltz2", "protenix/common/components.cif"],
            ["colabfold_cuda/af3am-boltz2/weights.bin", "protenix/common/components.cif"],
        ),
        (
            ["colabfold_cuda/af3am-opendde_v2", "opendde/common/components.cif"],
            ["colabfold_cuda/af3am-opendde_v2/weights.bin", "opendde/common/components.cif"],
        ),
        (
            ["colabfold_cuda/af3am-bioemu2"],
            ["colabfold_cuda/af3am-bioemu2/weights.bin"],
        ),
    ],
)
def test_r14_colab_cow_weight_projection_excludes_sibling_colabfold_cuda_bundles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    active_weights: list[str],
    expected_copy_names: list[str],
) -> None:
    worker = tmp_path / "worker"
    objects = worker / "cache" / "artifacts" / "v1" / "objects" / "sha256"
    shared = worker / "cache" / "artifacts" / "v1" / "views" / "weights"
    shared.mkdir(parents=True)

    payloads = {
        "colabfold_cuda/af3am-protenix2/weights.bin": b"P" * 4096,
        "colabfold_cuda/af3am-boltz2/weights.bin": b"B" * 8192,
        "colabfold_cuda/af3am-opendde_v2/weights.bin": b"O" * 6144,
        "colabfold_cuda/af3am-bioemu2/weights.bin": b"E" * 3072,
        # Unrelated large sibling (simulating 12 GB af3am-esmc) that must NEVER be copied
        # on Protenix / Boltz-2 / OpenDDE / BioEmu2 runs.
        "colabfold_cuda/af3am-esmc/esmc_large.bin": b"X" * 65536,
        "protenix/common/components.cif": b"C" * 1024,
        "protenix/checkpoint/protenix_v2.pt": b"T" * 32768,
        "opendde/common/components.cif": b"D" * 1536,
        "opendde/checkpoint/opendde_v2.pt": b"U" * 24576,
    }
    rows = []
    for rel, data in payloads.items():
        digest = hashlib.sha256(data).hexdigest()
        obj = objects / digest[:2] / digest
        obj.parent.mkdir(parents=True, exist_ok=True)
        if not obj.exists():
            obj.write_bytes(data)
            obj.chmod(0o444)
        dest = shared / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.link(obj, dest)
        rows.append({"name": rel, "sha256": digest, "size_bytes": len(data), "mode": 0o444})
    (shared / ".bms-weights.json").write_text(json.dumps(rows), encoding="utf-8")

    # Simulate exact broad nextflow.config binds for colabfold_cuda runs.
    requested = [
        (str(shared / "colabfold_cuda"), "/cf_weights", "ro"),
    ]
    if any(w.startswith("protenix/") for w in active_weights):
        requested.append((str(shared / "protenix"), "/protenix_weights", "ro"))
    if any(w.startswith("opendde/") for w in active_weights):
        requested.append((str(shared / "opendde"), "/opendde_weights", "ro"))

    inputs = tmp_path / "private-inputs"
    inputs.mkdir()
    allocation: dict[str, int] = {}
    monkeypatch.setattr(container_tool.views.fcntl, "ioctl", _no_reflink)

    volumes, guarded = container_tool.project_bindings(
        requested,
        inputs,
        [],
        shared=shared,
        writable_overrides=requested,
        weight_paths=active_weights,
        allocation=allocation,
    )

    expected_bytes = sum(len(payloads[name]) for name in expected_copy_names)
    assert allocation == {"copy_bytes": expected_bytes}

    mapped = {guest: Path(host) for host, guest in volumes}
    cf_view = mapped["/cf_weights"]
    assert not (cf_view / "af3am-esmc").exists()
    projected_cf_files = sorted(
        "colabfold_cuda/" + p.relative_to(cf_view).as_posix()
        for p in cf_view.rglob("*")
        if p.is_file()
    )
    assert projected_cf_files == [n for n in expected_copy_names if n.startswith("colabfold_cuda/")]

    # Guarded postcheck snapshots must stay clean.
    for source, before, projected, original_view in guarded:
        assert container_tool._source_snapshot(source, []) == before
        if original_view is not None:
            assert container_tool.snapshot(projected, []) == original_view


@pytest.mark.asyncio
async def test_r14_post_run_gpu_lease_released_on_results_available_before_result_pull(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services import gpu_orchestrator as scheduler

    db_path = tmp_path / "r14_lease_release.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    monkeypatch.setattr(executor_module, "get_data_root", lambda: tmp_path / "data")
    monkeypatch.setattr(executor_module, "async_session", session_factory)

    now = datetime.utcnow()
    lease_a = "lease-job-a"
    try:
        async with session_factory() as session:
            target = ExecutionTarget(
                id="vast:1",
                provider="vast",
                provider_instance_id="1",
                active=True,
                state="ready",
                host="203.0.113.10",
                port=2210,
                username="root",
                remote_root="/opt/biomodstack",
                host_key_sha256="a" * 64,
                activated_at=now,
                leased_job_id=None,
                lease_acquired_at=None,
                capabilities={
                    "runner_sha256": "1" * 64,
                    "nextflow_launcher_sha256": "2" * 64,
                    "gpu_count": 1,
                    "gpu_vram_mb": 16384,
                },
                provider_metadata={
                    "setup": {"started_at": now.isoformat()},
                    "inventory": {"status": "complete", "present": True, "running": True, "checked_at": now.isoformat()},
                    "attachment": {
                        "started_at": now.isoformat(),
                        "telemetry": True,
                        "host": "203.0.113.10",
                        "port": 2210,
                        "username": "root",
                        "remote_root": "/opt/biomodstack",
                        "fingerprint": "a" * 64,
                    },
                },
            )
            job_a = Job(
                id="job-a",
                name="completed-predecessor",
                model_id="protenix",
                mode="predict",
                params={"remote_result_policy": "manual", "gpu_id": 0},
                status="running",
                queue_status="running",
                assigned_gpu=0,
                execution_target_id="vast:1",
                nextflow_run_id="remote:att-a",
                remote_attempt_id="att-a",
                remote_state="running",
                execution_source_revision="a" * 40,
                execution_source_tree="b" * 40,
                execution_bundle_sha256="c" * 64,
                provenance={
                    "remote_execution_assignment": {
                        "policy": "vram_packing",
                        "lease_id": lease_a,
                        "execution_target_id": "vast:1",
                        "root_job_id": "job-a",
                        "gpu_id": 0,
                        "vram_estimate_mb": 12000,
                        "claimed_at": now.isoformat() + "Z",
                        "released_at": None,
                    },
                    "remote_execution_receipt": {
                        "attempt_id": "att-a",
                        "execution_target_id": "vast:1",
                        "provider_instance_id": "1",
                        "ssh_host": "203.0.113.10",
                        "ssh_port": 2210,
                        "ssh_username": "root",
                        "remote_root": "/opt/biomodstack",
                        "remote_attempt_dir": "/opt/biomodstack/attempts/att-a",
                        "local_result_root": str(tmp_path / "results" / "job-a"),
                        "generation": 0,
                        "boot_id": "boot-1",
                        "claim_lease_id": lease_a,
                    },
                },
            )
            job_b = Job(
                id="job-b",
                name="queued-successor",
                model_id="protenix",
                mode="predict",
                params={"remote_result_policy": "manual"},
                status="queued",
                queue_status="queued",
                execution_target_id="vast:1",
                provenance={},
            )
            session.add_all([target, job_a, job_b])
            await session.commit()

        # Precondition: Job A holds the active GPU claim before terminal reconciliation.
        async with session_factory() as session:
            target = await session.get(ExecutionTarget, "vast:1")
            job_a = await session.get(Job, "job-a")
            assert claims_module.job_has_claim(target, job_a) is True

        # Remote worker reports Job A succeeded with a sealed result manifest.
        terminal_status = RemoteAttemptStatus(
            attempt_id="att-a",
            job_id="job-a",
            state="succeeded",
            boot_id="boot-1",
            quiescent=True,
            exit_code=0,
            started_at=now,
            completed_at=now,
            result_manifest_sha256="f" * 64,
            generation=0,
            native_output_directory="/opt/biomodstack/attempts/att-a/results",
        )

        async def fake_remote_status(*_args, **_kwargs):
            return terminal_status

        monkeypatch.setattr(executor_module, "remote_status", fake_remote_status)

        async with session_factory() as session:
            job_a = await session.get(Job, "job-a")
            changed = await executor_module.reconcile_remote_job(session, job_a)
            assert changed is True

        # Verify Job A is in results_available (unpulled!) AND its GPU claim/lease is ALREADY released.
        async with session_factory() as session:
            target = await session.get(ExecutionTarget, "vast:1")
            job_a = await session.get(Job, "job-a")
            assert job_a.status == "awaiting_input"
            assert job_a.queue_status == "completed"
            assert job_a.remote_state == "results_available"
            assert job_a.awaiting_stage == "remote_results"
            assert job_a.assigned_gpu is None
            assert job_a.provenance["remote_execution_assignment"]["released_at"] is not None
            assert claims_module.job_has_claim(target, job_a) is False
            assert target.leased_job_id is None

        # Verify queued Job B can immediately claim GPU 0 on vast:1 while Job A is still unpulled!
        async with session_factory() as session:
            job_b = await session.get(Job, "job-b")
            assert await claims_module.has_target_claims(session, "vast:1") is False
            claimed_b = await scheduler._claim_remote_job(
                session,
                job_b,
                gpu_id=0,
                vram_estimate_mb=12000,
                current_source=("a" * 40, "b" * 40),
                admission_snapshot={
                    "telemetry": {
                        "available": True,
                        "gpus": [{"index": 0, "uuid": "GPU-0", "memory_total_mb": 16384, "memory_used_mb": 0}],
                    }
                },
            )
            assert claimed_b is not None
            target = await session.get(ExecutionTarget, "vast:1")
            job_a = await session.get(Job, "job-a")
            job_b = await session.get(Job, "job-b")
            assert job_a.remote_state == "results_available"
            assert job_b.queue_status == "preparing"
            assert job_b.assigned_gpu == 0
            assert claims_module.job_has_claim(target, job_b) is True
            assert claims_module.job_has_claim(target, job_a) is False
    finally:
        await engine.dispose()
