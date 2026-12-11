"""Resilience tests for compressed, chunked, resumable remote result rsync."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace

import pytest

from database import ExecutionTarget, Job
from services.remote_execution import (
    colab as colab_module,
    colab_proxy_bridge as bridge_module,
    executor as ex,
    result_generation as gen,
    transport as transport_module,
)
from services.remote_execution.contracts import RemoteAttemptStatus, RemoteResultManifest
from _remote_fixtures import store  # noqa: F401 (pytest fixture)


def _colab_conn(endpoint: str = "m-s-rsync1") -> transport_module.RemoteConnection:
    return transport_module.RemoteConnection(
        target_id=f"colab:{endpoint}",
        host="colab-runtime",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
        provider="colab",
        colab_endpoint=endpoint,
    )


def _vast_conn(
    *,
    host_key_sha256: str | None = None,
) -> transport_module.RemoteConnection:
    return transport_module.RemoteConnection(
        target_id="vast:42",
        host="203.0.113.42",
        port=2222,
        username="root",
        remote_root="/opt/biomodstack",
        provider="vast",
        host_key_sha256=host_key_sha256,
    )


def _setup_ssh_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = tmp_path / "id_ed25519"
    key.write_text("dummy-private-key\n", encoding="utf-8")
    known = tmp_path / "known_hosts"
    known.write_text("", encoding="utf-8")
    data_root = tmp_path / "data"
    data_root.mkdir(exist_ok=True)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key))
    monkeypatch.setenv("BMS_REMOTE_KNOWN_HOSTS", str(known))
    monkeypatch.setenv("BMS_COLAB_CONTROL_DIR", str(tmp_path / "colab-ctl"))
    monkeypatch.setattr(transport_module, "get_data_root", lambda: data_root)


@pytest.mark.asyncio
async def test_rsync_selected_from_remote_compression_flags_and_real_loopback_transfer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_ssh_env(tmp_path, monkeypatch)
    fake_sock = tmp_path / "colab-ctl" / "cm-test.sock"
    monkeypatch.setattr(
        bridge_module.colab_control_master,
        "ensure_master",
        lambda _c: asyncio.sleep(0, result=fake_sock),
    )

    recorded_argvs: list[list[str]] = []

    async def fake_run(argv, **_kwargs):
        recorded_argvs.append(list(argv))
        return transport_module.CommandResult(0, "", "")

    monkeypatch.setattr(transport_module, "_run", fake_run)

    for conn in (_colab_conn("m-s-comp1"), _vast_conn()):
        await transport_module.rsync_selected_from_remote(
            conn,
            "/opt/biomodstack/attempts/att/results",
            tmp_path / f"dst-{conn.provider}",
            ["pred.cif", "pae.json", "archive.tar.gz"],
            max_file_bytes=4096,
        )

    assert len(recorded_argvs) == 2
    for argv in recorded_argvs:
        archive_idx = argv.index("--archive")
        assert argv[archive_idx + 1 : archive_idx + 3] == ["--no-owner", "--no-group"]
        assert "--partial" in argv
        assert "--protect-args" in argv
        assert "--compress" in argv
        assert f"--compress-level={transport_module.RSYNC_RESULT_COMPRESS_LEVEL}" in argv
        skip_arg = next(a for a in argv if a.startswith("--skip-compress="))
        skip_exts = set(skip_arg.split("=", 1)[1].split("/"))
        for ext in ("gz", "bz2", "xz", "zst", "zip", "png", "jpg", "jpeg", "webp", "mp4", "sif", "npz", "h5", "parquet"):
            assert ext in skip_exts
        assert "--from0" in argv
        assert any(a.startswith("--files-from=") for a in argv)
        assert "--max-size=4096" in argv

    # Real loopback rsync transfer verifies BigBoy rsync executes the exact compression argv cleanly.
    monkeypatch.undo()
    _setup_ssh_env(tmp_path, monkeypatch)
    shim = tmp_path / "rsh-loopback"
    shim.write_text(
        "#!" + sys.executable + "\n"
        "import os, sys\n"
        'args = sys.argv[sys.argv.index("rsync"):]\n'
        'os.execvp("sh", ["sh", "-c", " ".join(args)])\n',
        encoding="utf-8",
    )
    shim.chmod(0o700)
    monkeypatch.setattr(transport_module, "_ssh_base", lambda _c: [str(shim), "fixture-host"])

    src = tmp_path / "real-src"
    dst = tmp_path / "real-dst"
    (src / "sub").mkdir(parents=True)
    cif_bytes = ("ATOM      1  CA  ALA A   1       1.000   2.000   3.000  1.00 90.00           C\n" * 400).encode("utf-8")
    pae_bytes = json.dumps({"pae": [[0.1] * 64 for _ in range(32)]}).encode("utf-8")
    gz_bytes = b"\x1f\x8b\x08\x00already-compressed-gz"
    parquet_bytes = b"PAR1synthetic-parquet-payloadPAR1"
    (src / "sub" / "model.cif").write_bytes(cif_bytes)
    (src / "sub" / "pae.json").write_bytes(pae_bytes)
    (src / "bundle.tar.gz").write_bytes(gz_bytes)
    (src / "scores.parquet").write_bytes(parquet_bytes)

    await transport_module.rsync_selected_from_remote(
        _vast_conn(),
        str(src),
        dst,
        ["sub/model.cif", "sub/pae.json", "bundle.tar.gz", "scores.parquet"],
        max_file_bytes=max(len(cif_bytes), len(pae_bytes), len(gz_bytes), len(parquet_bytes)),
    )
    assert (dst / "sub" / "model.cif").read_bytes() == cif_bytes
    assert (dst / "sub" / "pae.json").read_bytes() == pae_bytes
    assert (dst / "bundle.tar.gz").read_bytes() == gz_bytes
    assert (dst / "scores.parquet").read_bytes() == parquet_bytes


def test_partition_artifact_chunks_bounds_oversized_and_env_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mib = 1024 * 1024
    monkeypatch.delenv("BMS_REMOTE_RESULT_CHUNK_MAX_BYTES", raising=False)
    monkeypatch.delenv("BMS_REMOTE_RESULT_CHUNK_MAX_FILES", raising=False)

    assert transport_module.partition_artifact_chunks([]) == []

    # 1. Many small files respect the default 80-file limit and preserve order.
    small = [SimpleNamespace(relative_path=f"f_{i:03d}.cif", size_bytes=1024) for i in range(200)]
    small_chunks = transport_module.partition_artifact_chunks(small)
    assert [len(c) for c in small_chunks] == [80, 80, 40]
    assert [a.relative_path for c in small_chunks for a in c] == [a.relative_path for a in small]

    # 2. Mixed file sizes pack deterministically within the 50 MiB byte budget.
    mixed = [
        SimpleNamespace(relative_path="a.cif", size_bytes=20 * mib),
        SimpleNamespace(relative_path="b.cif", size_bytes=20 * mib),
        SimpleNamespace(relative_path="c.cif", size_bytes=20 * mib),
        SimpleNamespace(relative_path="d.cif", size_bytes=10 * mib),
        SimpleNamespace(relative_path="e.cif", size_bytes=50 * mib),
        SimpleNamespace(relative_path="f.cif", size_bytes=1),
    ]
    mixed_chunks = transport_module.partition_artifact_chunks(mixed)
    assert [[a.relative_path for a in c] for c in mixed_chunks] == [
        ["a.cif", "b.cif"],
        ["c.cif", "d.cif"],
        ["e.cif"],
        ["f.cif"],
    ]

    # 3. Oversized single artifacts (> budget) each get their own isolated 1-file chunk.
    oversized = [
        SimpleNamespace(relative_path="small_1.cif", size_bytes=5 * mib),
        SimpleNamespace(relative_path="huge_1.bin", size_bytes=75 * mib),
        SimpleNamespace(relative_path="small_2.cif", size_bytes=5 * mib),
        SimpleNamespace(relative_path="huge_2.bin", size_bytes=120 * mib),
    ]
    over_chunks = transport_module.partition_artifact_chunks(oversized)
    assert [[a.relative_path for a in c] for c in over_chunks] == [
        ["small_1.cif"],
        ["huge_1.bin"],
        ["small_2.cif"],
        ["huge_2.bin"],
    ]

    # 4. Zero-byte artifacts pack cleanly up to max_chunk_files.
    zeros = [SimpleNamespace(relative_path=f"z_{i}.txt", size_bytes=0) for i in range(5)]
    assert [len(c) for c in transport_module.partition_artifact_chunks(zeros, max_chunk_files=2)] == [2, 2, 1]

    # 5. Environment variable overrides & invalid fallback.
    monkeypatch.setenv("BMS_REMOTE_RESULT_CHUNK_MAX_BYTES", str(15 * mib))
    monkeypatch.setenv("BMS_REMOTE_RESULT_CHUNK_MAX_FILES", "2")
    assert transport_module.result_chunk_max_bytes() == 15 * mib
    assert transport_module.result_chunk_max_files() == 2
    env_items = [SimpleNamespace(relative_path=f"m_{i}.cif", size_bytes=6 * mib) for i in range(5)]
    assert [len(c) for c in transport_module.partition_artifact_chunks(env_items)] == [2, 2, 1]

    monkeypatch.setenv("BMS_REMOTE_RESULT_CHUNK_MAX_BYTES", "not-an-int")
    monkeypatch.setenv("BMS_REMOTE_RESULT_CHUNK_MAX_FILES", "0")
    assert transport_module.result_chunk_max_bytes() == transport_module.DEFAULT_RESULT_CHUNK_MAX_BYTES
    assert transport_module.result_chunk_max_files() == transport_module.DEFAULT_RESULT_CHUNK_MAX_FILES


@pytest.mark.asyncio
async def test_colab_midstream_disconnect_on_chunk_2_of_3_resets_master_resumes_with_owned_fence(
    store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_ssh_env(tmp_path, monkeypatch)
    monkeypatch.setenv("BMS_REMOTE_RESULT_CHUNK_MAX_FILES", "2")
    monkeypatch.setenv("BMS_REMOTE_RESULT_CHUNK_MAX_BYTES", str(1024 * 1024))
    monkeypatch.setenv("BMS_REMOTE_RESULT_RSYNC_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setattr(ex, "RESULT_DISK_RESERVE_BYTES", 0)

    # Create remote attempt result tree with 5 artifacts -> 3 chunks: [2, 2, 1].
    remote_root = tmp_path / "remote_root"
    remote_attempt = remote_root / "attempts" / "attempt"
    remote_results = remote_attempt / "results"
    (remote_results / "models").mkdir(parents=True)
    payloads = {
        "models/a1.cif": b"ATOM 1 chunk1-a1\n" * 60,
        "models/a2.cif": b"ATOM 2 chunk1-a2\n" * 60,
        "models/b1.cif": b"ATOM 3 chunk2-b1\n" * 120,
        "models/b2.cif": b"ATOM 4 chunk2-b2\n" * 60,
        "models/c1.cif": b"ATOM 5 chunk3-c1\n" * 60,
    }
    artifacts = []
    for rel, data in sorted(payloads.items()):
        path = remote_results / rel
        path.write_bytes(data)
        artifacts.append(
            {
                "relative_path": rel,
                "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "role": "result",
            }
        )

    now = datetime.now(timezone.utc)
    manifest = RemoteResultManifest(
        schema="bms.remote-result-manifest.v2",
        job_id="job",
        attempt_id="attempt",
        source_revision="a" * 40,
        source_tree="b" * 40,
        execution_envelope_sha256="c" * 64,
        generation=0,
        directories=["models"],
        artifacts=artifacts,
        exit_code=0,
        completed_at=now,
    )
    manifest_raw = manifest.model_dump_json()
    manifest_sha = hashlib.sha256(manifest_raw.encode("utf-8")).hexdigest()
    status = RemoteAttemptStatus(
        job_id="job",
        attempt_id="attempt",
        state="succeeded",
        exit_code=0,
        started_at=now,
        completed_at=now,
        result_manifest_sha256=manifest_sha,
        quiescent=True,
    )

    real_rsync = shutil.which("rsync")
    assert real_rsync is not None

    # Local rsync wrapper that injects a realistic mid-stream Colab disconnect on chunk 2 attempt 1.
    call_log_path = tmp_path / "rsync-calls.jsonl"
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    rsh_shim = bin_dir / "rsh-loopback"
    rsh_shim.write_text(
        "#!" + sys.executable + "\n"
        "import os, sys\n"
        f"REAL_RSYNC = {real_rsync!r}\n"
        'args = sys.argv[sys.argv.index("rsync"):]\n'
        "os.execv(REAL_RSYNC, [REAL_RSYNC, *args[1:]])\n",
        encoding="utf-8",
    )
    rsh_shim.chmod(0o700)

    rsync_wrapper = bin_dir / "rsync"
    rsync_wrapper.write_text(
        "#!" + sys.executable + "\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        f"LOG = Path({str(call_log_path)!r})\n"
        f"REAL_RSYNC = {real_rsync!r}\n"
        "argv = sys.argv[1:]\n"
        "if '--server' in argv:\n"
        "    os.execv(REAL_RSYNC, [REAL_RSYNC, *argv])\n"
        "files_from = next(a.split('=', 1)[1] for a in argv if a.startswith('--files-from='))\n"
        "paths = [p for p in Path(files_from).read_bytes().decode('utf-8').split('\\0') if p]\n"
        "dest = Path(argv[-1])\n"
        "prev = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()] if LOG.exists() else []\n"
        "is_chunk2 = 'models/b1.cif' in paths\n"
        "prior_chunk2 = sum(1 for row in prev if 'models/b1.cif' in row['paths'])\n"
        "partial_present = (dest / 'models' / 'b1.cif').exists()\n"
        "orphan_present = (dest / 'models' / '.b1.cif.Ab12Cd').exists()\n"
        "entry = {\n"
        "    'paths': paths,\n"
        "    'compress': '--compress' in argv,\n"
        "    'compress_level_1': '--compress-level=1' in argv,\n"
        "    'partial_present': partial_present,\n"
        "    'orphan_present': orphan_present,\n"
        "}\n"
        "with LOG.open('a', encoding='utf-8') as h:\n"
        "    h.write(json.dumps(entry) + '\\n')\n"
        "if is_chunk2 and prior_chunk2 == 0:\n"
        "    (dest / 'models').mkdir(parents=True, exist_ok=True)\n"
        "    (dest / 'models' / 'b1.cif').write_bytes(b'ATOM 3 partial-prefix')\n"
        "    (dest / 'models' / '.b1.cif.Ab12Cd').write_bytes(b'orphan-temp')\n"
        "    sys.stderr.write(\n"
        "        'rsync: connection unexpectedly closed (21 bytes received so far) [receiver]\\n'\n"
        "        'rsync error: error in rsync protocol data stream (code 12) at io.c(231)\\n'\n"
        "    )\n"
        "    sys.exit(12)\n"
        "os.execv(REAL_RSYNC, [REAL_RSYNC, *argv])\n",
        encoding="utf-8",
    )
    rsync_wrapper.chmod(0o700)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])

    # Spy on Colab ControlMaster lifecycle & proxy credential refresh while keeping real _run_owned.
    ensure_calls: list[str] = []
    close_calls: list[str] = []
    refresh_calls: list[tuple[str, bool]] = []
    owned_generations: list[str] = []

    async def fake_ensure_master(conn: transport_module.RemoteConnection) -> Path:
        ensure_calls.append(str(conn.colab_endpoint))
        return tmp_path / "colab-ctl" / f"cm-{len(ensure_calls)}.sock"

    async def fake_close_master(endpoint: str) -> None:
        close_calls.append(endpoint)

    async def fake_refresh_creds(endpoint: str, *, min_ttl_seconds: int = 300, force_refresh: bool = False):
        refresh_calls.append((endpoint, force_refresh))
        return {"endpoint": endpoint, "proxy_url": "https://proxy.prod.colab.dev", "token": "TOK", "expires_at": "2099-01-01T00:00:00Z"}

    monkeypatch.setattr(bridge_module.colab_control_master, "ensure_master", fake_ensure_master)
    monkeypatch.setattr(bridge_module.colab_control_master, "close_master", fake_close_master)
    monkeypatch.setattr(colab_module, "ensure_fresh_proxy_credentials", fake_refresh_creds)

    # Route _ssh_base_for_connection through our real ensure_master spy + loopback rsh shim.
    async def loopback_colab_ssh(conn: transport_module.RemoteConnection) -> list[str]:
        await bridge_module.colab_control_master.ensure_master(conn)
        return [str(rsh_shim), "colab-runtime"]

    monkeypatch.setattr(transport_module, "_ssh_base_for_connection", loopback_colab_ssh)

    real_run_owned = transport_module._run_owned

    async def spy_run_owned(argv, destination, *, timeout):
        gen_id = gen.launch_generation(destination)
        assert gen_id is not None
        owned_generations.append(gen_id)
        return await real_run_owned(argv, destination, timeout=timeout)

    monkeypatch.setattr(transport_module, "_run_owned", spy_run_owned)

    async def fake_run_remote(_conn, _argv, **_kwargs):
        return transport_module.CommandResult(0, manifest_raw, "")

    monkeypatch.setattr(ex, "run_remote", fake_run_remote)

    async with store() as session:
        target = await session.get(ExecutionTarget, "target")
        target.provider = "colab"
        target.provider_instance_id = "m-s-resil1"
        target.host = "proxy.prod.colab.dev"
        target.port = 443
        target.username = "root"
        target.remote_root = str(remote_root)

        job = await session.get(Job, "job")
        job.output_dir = str(tmp_path / "published")
        job.provenance = {
            "remote_execution_receipt": {
                "attempt_id": "attempt",
                "execution_target_id": "target",
                "provider": "colab",
                "provider_instance_id": "m-s-resil1",
                "ssh_host": "proxy.prod.colab.dev",
                "ssh_port": 443,
                "ssh_username": "root",
                "remote_root": str(remote_root),
                "remote_attempt_dir": str(remote_attempt),
                "result_manifest_sha256": manifest_sha,
            }
        }
        await session.commit()

        verified_manifest, incoming = await ex.collect_remote_results(session, job, status)

    assert len(verified_manifest.artifacts) == 5
    for rel, expected in payloads.items():
        assert (incoming / rel).read_bytes() == expected

    # No retained ownership marker or orphan temp file remains after completion.
    assert not gen.transfer_marker(incoming).exists()
    assert not (incoming / "models" / ".b1.cif.Ab12Cd").exists()

    # Exact 4 rsync executions: chunk 1 once, chunk 2 failed + retried once, chunk 3 once.
    calls = [json.loads(line) for line in call_log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert [c["paths"] for c in calls] == [
        ["models/a1.cif", "models/a2.cif"],
        ["models/b1.cif", "models/b2.cif"],
        ["models/b1.cif", "models/b2.cif"],
        ["models/c1.cif"],
    ]
    assert all(c["compress"] and c["compress_level_1"] for c in calls)
    # On chunk 2 retry: partial file was preserved for --partial resume, orphan dotfile was cleaned up!
    assert calls[2]["partial_present"] is True
    assert calls[2]["orphan_present"] is False

    # Colab ControlMaster was reset once and credentials refreshed; every owned attempt had a fresh generation.
    assert close_calls == ["m-s-resil1"]
    assert refresh_calls == [("m-s-resil1", False)]
    assert len(ensure_calls) == 4
    assert len(owned_generations) == 4
    assert len(set(owned_generations)) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "returncode,stderr,master_alive",
    [
        (12, "rsync: connection unexpectedly closed\n", True),
        (20, "rsync error: received SIGUSR1 (code 20)\nBroken pipe\n", True),
        (23, "Connection reset by peer\n", True),
        (30, "rsync: [receiver] io timeout after 60 seconds -- exiting\n", True),
        (35, "connection timed out\n", True),
        (255, "mux_client_request_session: session request failed\n", True),
        (23, "colab_proxy_bridge: WebSocket SSH bridge failed\n", True),
        (23, "", False),  # silent Colab ControlMaster death
    ],
)
async def test_colab_transient_codes_and_silent_dead_master_recover(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    returncode: int,
    stderr: str,
    master_alive: bool,
) -> None:
    _setup_ssh_env(tmp_path, monkeypatch)
    monkeypatch.setenv("BMS_REMOTE_RESULT_RSYNC_RETRY_BACKOFF_SECONDS", "0")
    conn = _colab_conn("m-s-trans")
    fake_sock = tmp_path / "colab-ctl" / "cm-trans.sock"

    closed: list[str] = []
    refreshed: list[tuple[str, bool]] = []
    attempts = 0

    monkeypatch.setattr(
        bridge_module.colab_control_master,
        "ensure_master",
        lambda _c: asyncio.sleep(0, result=fake_sock),
    )
    monkeypatch.setattr(
        bridge_module.colab_control_master,
        "is_connection_master_alive",
        lambda _c: asyncio.sleep(0, result=master_alive),
    )

    async def fake_close(endpoint: str) -> None:
        closed.append(endpoint)

    async def fake_refresh(endpoint: str, *, min_ttl_seconds: int = 300, force_refresh: bool = False):
        refreshed.append((endpoint, force_refresh))
        return {"endpoint": endpoint, "proxy_url": "https://proxy.prod.colab.dev", "token": "T", "expires_at": "2099-01-01T00:00:00Z"}

    async def fake_run(_argv, **_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return transport_module.CommandResult(returncode, "", stderr)
        return transport_module.CommandResult(0, "", "")

    monkeypatch.setattr(bridge_module.colab_control_master, "close_master", fake_close)
    monkeypatch.setattr(colab_module, "ensure_fresh_proxy_credentials", fake_refresh)
    monkeypatch.setattr(transport_module, "_run", fake_run)

    await transport_module.rsync_selected_from_remote(
        conn, "/opt/biomodstack/out", tmp_path / "dl", ["a.cif"], max_file_bytes=1024
    )
    assert attempts == 2
    assert closed == ["m-s-trans"]
    assert refreshed == [("m-s-trans", False)]


@pytest.mark.asyncio
async def test_colab_backoff_schedule_force_refresh_escalation_and_exhaustion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_ssh_env(tmp_path, monkeypatch)
    monkeypatch.setenv("BMS_REMOTE_RESULT_RSYNC_MAX_ATTEMPTS", "3")
    monkeypatch.setenv("BMS_REMOTE_RESULT_RSYNC_RETRY_BACKOFF_SECONDS", "1.25")
    conn = _colab_conn("m-s-esc")
    fake_sock = tmp_path / "colab-ctl" / "cm-esc.sock"

    sleeps: list[float] = []
    refreshed: list[bool] = []
    closed: list[str] = []
    attempts = 0

    real_sleep = asyncio.sleep

    async def fake_sleep(delay: float, result=None):
        if delay > 0:
            sleeps.append(delay)
        return await real_sleep(0, result=result)

    monkeypatch.setattr(transport_module.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(
        bridge_module.colab_control_master,
        "ensure_master",
        lambda _c: real_sleep(0, result=fake_sock),
    )

    async def fake_close(ep: str) -> None:
        closed.append(ep)

    async def fake_refresh(ep: str, *, min_ttl_seconds: int = 300, force_refresh: bool = False):
        refreshed.append(force_refresh)
        return {"endpoint": ep, "proxy_url": "https://proxy.prod.colab.dev", "token": "T", "expires_at": "2099-01-01T00:00:00Z"}

    async def succeed_on_third(_argv, **_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            return transport_module.CommandResult(12, "", "Broken pipe\n")
        return transport_module.CommandResult(0, "", "")

    monkeypatch.setattr(bridge_module.colab_control_master, "close_master", fake_close)
    monkeypatch.setattr(colab_module, "ensure_fresh_proxy_credentials", fake_refresh)
    monkeypatch.setattr(transport_module, "_run", succeed_on_third)

    await transport_module.rsync_selected_from_remote(
        conn, "/opt/biomodstack/out", tmp_path / "dl1", ["a.cif"], max_file_bytes=1024
    )
    assert attempts == 3
    assert closed == ["m-s-esc", "m-s-esc"]
    assert refreshed == [False, True]
    assert sleeps == [1.25, 2.5]

    # Exhausting all 3 attempts raises RemoteTransportError without sleeping after attempt 3.
    sleeps.clear()
    closed.clear()
    refreshed.clear()
    attempts = 0

    async def always_drop(_argv, **_kwargs):
        nonlocal attempts
        attempts += 1
        return transport_module.CommandResult(12, "", "colab_proxy_bridge: WebSocket SSH bridge failed (HTTP 401)\n")

    monkeypatch.setattr(transport_module, "_run", always_drop)
    with pytest.raises(transport_module.RemoteTransportError, match="HTTP 401"):
        await transport_module.rsync_selected_from_remote(
            conn, "/opt/biomodstack/out", tmp_path / "dl2", ["a.cif"], max_file_bytes=1024
        )
    assert attempts == 3
    assert closed == ["m-s-esc", "m-s-esc"]
    assert refreshed == [True, True]  # HTTP 401 forces refresh immediately on attempt 0
    assert sleeps == [1.25, 2.5]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["colab", "vast"])
@pytest.mark.parametrize(
    "returncode,stderr",
    [
        (255, "Host key verification failed.\r\nrsync error: unexplained error (code 255)\n"),
        (255, "WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!\nOffending key in known_hosts:1\n"),
        (255, "Permission denied (publickey).\nrsync error: unexplained error (code 255)\n"),
        (23, 'rsync: [receiver] write failed on "/tmp/a.cif": No space left on device (28)\n'),
        (11, 'rsync: [receiver] write failed on "/tmp/a.cif": No space left on device (28)\n'),
        (23, 'rsync: [sender] link_stat "/opt/biomodstack/missing.cif" failed: No such file or directory (2)\n'),
        (125, ""),
        (23, "rsync: unrecognized non-transport failure\n"),
    ],
)
async def test_auth_hostkey_permission_enospc_missing_and_cancel_never_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    returncode: int,
    stderr: str,
) -> None:
    _setup_ssh_env(tmp_path, monkeypatch)
    monkeypatch.setenv("BMS_REMOTE_RESULT_RSYNC_RETRY_BACKOFF_SECONDS", "0")
    conn = _colab_conn("m-s-noretry") if provider == "colab" else _vast_conn(host_key_sha256="a" * 64)
    fake_sock = tmp_path / "colab-ctl" / "cm-nr.sock"

    closed: list[str] = []
    refreshed: list[str] = []
    attempts = 0

    monkeypatch.setattr(
        bridge_module.colab_control_master,
        "ensure_master",
        lambda _c: asyncio.sleep(0, result=fake_sock),
    )
    monkeypatch.setattr(
        bridge_module.colab_control_master,
        "is_connection_master_alive",
        lambda _c: asyncio.sleep(0, result=True),
    )

    async def fake_close(ep: str) -> None:
        closed.append(ep)

    async def fake_refresh(ep: str, **_kwargs):
        refreshed.append(ep)
        return {}

    async def fail_once(_argv, **_kwargs):
        nonlocal attempts
        attempts += 1
        return transport_module.CommandResult(returncode, "", stderr)

    monkeypatch.setattr(bridge_module.colab_control_master, "close_master", fake_close)
    monkeypatch.setattr(colab_module, "ensure_fresh_proxy_credentials", fake_refresh)
    monkeypatch.setattr(transport_module, "_run", fail_once)

    with pytest.raises(transport_module.RemoteTransportError):
        await transport_module.rsync_selected_from_remote(
            conn, "/opt/biomodstack/out", tmp_path / "dl", ["a.cif"], max_file_bytes=1024
        )
    assert attempts == 1
    assert closed == []
    assert refreshed == []


@pytest.mark.asyncio
async def test_owned_retry_refuses_to_relaunch_without_quiescent_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_ssh_env(tmp_path, monkeypatch)
    monkeypatch.setenv("BMS_REMOTE_RESULT_RSYNC_RETRY_BACKOFF_SECONDS", "0")
    conn = _colab_conn("m-s-fence")
    fake_sock = tmp_path / "colab-ctl" / "cm-fence.sock"
    incoming = tmp_path / "incoming"
    incoming.mkdir()

    monkeypatch.setattr(
        bridge_module.colab_control_master,
        "ensure_master",
        lambda _c: asyncio.sleep(0, result=fake_sock),
    )
    monkeypatch.setattr(
        bridge_module.colab_control_master,
        "close_master",
        lambda _ep: asyncio.sleep(0),
    )
    monkeypatch.setattr(
        colab_module,
        "ensure_fresh_proxy_credentials",
        lambda _ep, **_kw: asyncio.sleep(0, result={}),
    )

    owned_calls = 0

    async def crashed_supervisor_owned(_argv, destination: Path, *, timeout: float):
        nonlocal owned_calls
        owned_calls += 1
        # Simulate supervisor crash mid-transfer: marker stays at phase="supervising" (NOT quiescent).
        marker = gen.transfer_marker(destination)
        gen.durable_json(
            marker,
            {
                "schema": "bms.local-result-transport.v1",
                "phase": "supervising",
                "destination": str(destination.resolve()),
                "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            },
        )
        return transport_module.CommandResult(12, "", "rsync: connection unexpectedly closed\n")

    monkeypatch.setattr(transport_module, "_run_owned", crashed_supervisor_owned)

    gen.begin_transfer(incoming)
    with pytest.raises(gen.GenerationError, match="quiescence"):
        await transport_module.rsync_selected_from_remote(
            conn, "/opt/biomodstack/out", incoming, ["a.cif"], max_file_bytes=1024
        )
    assert owned_calls == 1
    # Fence must remain retained on disk!
    assert gen.transfer_marker(incoming).exists()
    assert json.loads(gen.transfer_marker(incoming).read_text())["phase"] == "supervising"


@pytest.mark.asyncio
async def test_owned_retry_aborts_if_authority_changed_during_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_ssh_env(tmp_path, monkeypatch)
    monkeypatch.setenv("BMS_REMOTE_RESULT_RSYNC_RETRY_BACKOFF_SECONDS", "0")
    conn = _colab_conn("m-s-cancel-gap")
    fake_sock = tmp_path / "colab-ctl" / "cm-cg.sock"
    incoming = tmp_path / "incoming"
    incoming.mkdir()

    monkeypatch.setattr(
        bridge_module.colab_control_master,
        "ensure_master",
        lambda _c: asyncio.sleep(0, result=fake_sock),
    )
    monkeypatch.setattr(
        bridge_module.colab_control_master,
        "close_master",
        lambda _ep: asyncio.sleep(0),
    )
    monkeypatch.setattr(
        colab_module,
        "ensure_fresh_proxy_credentials",
        lambda _ep, **_kw: asyncio.sleep(0, result={}),
    )

    owned_calls = 0

    async def fail_first_attempt(_argv, destination: Path, *, timeout: float):
        nonlocal owned_calls
        owned_calls += 1
        # Simulate quiescent exit (no schema -> legacy/mocked or clean supervisor completion).
        return transport_module.CommandResult(12, "", "Broken pipe\n")

    monkeypatch.setattr(transport_module, "_run_owned", fail_first_attempt)

    async def cancelled_authority() -> None:
        raise ex.RemoteExecutionError("Result transfer authority changed before writer launch")

    gen.begin_transfer(incoming)
    with pytest.raises(ex.RemoteExecutionError, match="authority changed"):
        await transport_module.rsync_selected_from_remote(
            conn,
            "/opt/biomodstack/out",
            incoming,
            ["a.cif"],
            max_file_bytes=1024,
            before_retry=cancelled_authority,
        )
    assert owned_calls == 1
    assert not gen.transfer_marker(incoming).exists()


@pytest.mark.asyncio
async def test_vast_owned_stale_mux_recovery_and_unpinned_no_blind_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_ssh_env(tmp_path, monkeypatch)
    monkeypatch.setenv("BMS_REMOTE_RESULT_RSYNC_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.delenv("BMS_REMOTE_SSH_MULTIPLEX", raising=False)

    # 1. Pinned Vast target with stale mux socket recovers cleanly under real _run_owned fencing.
    pinned_vast = _vast_conn(host_key_sha256="d" * 64)
    sock = transport_module.ssh_control_socket_path(pinned_vast, create=True)
    assert sock is not None
    sock.write_text("stale-socket", encoding="utf-8")

    incoming = tmp_path / "vast-incoming"
    incoming.mkdir()
    real_run_owned = transport_module._run_owned
    seen_generations: list[str] = []

    async def fake_owned_via_supervisor(_argv, destination: Path, *, timeout: float):
        gen_id = gen.launch_generation(destination)
        assert gen_id is not None
        seen_generations.append(gen_id)
        if len(seen_generations) == 1:
            return await real_run_owned(
                [sys.executable, "-c", "import sys; sys.stderr.write('mux_client_request_session: failed\\n'); sys.exit(12)"],
                destination,
                timeout=10,
            )
        return await real_run_owned([sys.executable, "-c", "import sys; sys.exit(0)"], destination, timeout=10)

    monkeypatch.setattr(transport_module, "_run_owned", fake_owned_via_supervisor)
    gen.begin_transfer(incoming)
    await transport_module.rsync_selected_from_remote(
        pinned_vast, "/opt/biomodstack/out", incoming, ["model.cif"], max_file_bytes=1024
    )
    gen.end_transfer(incoming)
    assert len(seen_generations) == 2 and len(set(seen_generations)) == 2
    assert not sock.exists()
    assert not gen.transfer_marker(incoming).exists()

    # 2. Unpinned Vast target with empty stderr rc=255 does NOT blindly retry.
    unpinned_vast = _vast_conn(host_key_sha256=None)
    unpinned_attempts = 0

    async def fail_empty(_argv, **_kwargs):
        nonlocal unpinned_attempts
        unpinned_attempts += 1
        return transport_module.CommandResult(255, "", "")

    monkeypatch.setattr(transport_module, "_run", fail_empty)
    with pytest.raises(transport_module.RemoteTransportError):
        await transport_module.rsync_selected_from_remote(
            unpinned_vast, "/opt/biomodstack/out", tmp_path / "vast-dl2", ["model.cif"], max_file_bytes=1024
        )
    assert unpinned_attempts == 1
