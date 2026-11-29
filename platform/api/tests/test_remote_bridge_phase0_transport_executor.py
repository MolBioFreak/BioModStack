"""Phase 0 Step 3 regression tests for Vast, SSH transport, executor, and job_control fixes."""
import asyncio
import base64
import hashlib
import io
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import ExecutionTarget, Job, MdRun
from services import job_control
from services.remote_execution import executor, transport, vast


@pytest_asyncio.fixture
async def db_session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/step3.db")
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: ExecutionTarget.__table__.create(c))
        await conn.run_sync(lambda c: Job.__table__.create(c))
        await conn.run_sync(lambda c: MdRun.__table__.create(c))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session, factory
    await engine.dispose()


def test_vast_verification_finite_numbers_and_endpoint_selection():
    assert vast._verified("verified") is True
    assert vast._verified("unverified") is False
    assert vast._verified("deverified") is False
    assert vast._verified(True) is True
    assert vast._verified(False) is False
    assert vast._verified(None) is None

    assert vast._number(float("nan")) is None
    assert vast._number(float("inf")) is None
    assert vast._number("-inf", integer=True) is None
    assert vast._number("42", integer=True) == 42

    # When ports dict is present without 22/tcp, must NOT blindly fall back to direct_port_start
    host, port = vast._ssh_endpoint(
        {
            "public_ipaddr": "203.0.113.10",
            "ports": {"8080/tcp": [{"HostPort": "40000"}]},
            "direct_port_start": 40000,
            "ssh_host": "ssh5.vast.ai",
            "ssh_port": 15000,
        }
    )
    assert (host, port) == ("ssh5.vast.ai", 15000)


def test_vast_base_url_strict_validation_and_transient_retry(monkeypatch):
    monkeypatch.setenv("VAST_API_KEY", "test-secret")
    for bad_url in (
        "https://console.vast.ai:8443/api/v1",
        "https://user:pass@console.vast.ai/api/v1",
        "https://console.vast.ai/api/v1?extra=1",
        "https://console.vast.ai/api/v1#frag",
    ):
        monkeypatch.setenv("BMS_VAST_API_BASE_URL", bad_url)
        with pytest.raises(vast.VastInventoryError, match="approved HTTPS origin"):
            vast._fetch_owned_instances()

    monkeypatch.setenv("BMS_VAST_API_BASE_URL", vast.DEFAULT_API_BASE)
    monkeypatch.setattr(vast.time, "sleep", lambda _s: None)

    calls = {"count": 0}

    class _FakeResp:
        headers = SimpleNamespace(get_content_type=lambda: "application/json")

        def read(self, _n=-1):
            return json.dumps({"success": True, "instances": []}).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _RetryOpener:
        def open(self, _req, timeout=15):
            calls["count"] += 1
            if calls["count"] == 1:
                raise urllib.error.HTTPError("https://console.vast.ai", 503, "Service Unavailable", {}, io.BytesIO())
            return _FakeResp()

    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: _RetryOpener())
    res = vast._fetch_owned_instances()
    assert res.available is True
    assert calls["count"] == 2

    # 401 must NOT retry
    calls["count"] = 0

    class _AuthFailOpener:
        def open(self, _req, timeout=15):
            calls["count"] += 1
            raise urllib.error.HTTPError("https://console.vast.ai", 401, "Unauthorized", {}, io.BytesIO())

    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: _AuthFailOpener())
    with pytest.raises(vast.VastInventoryError):
        vast._fetch_owned_instances()
    assert calls["count"] == 1


@pytest.mark.asyncio
async def test_transport_known_hosts_blank_lines_prune_ipv6_and_large_stdin(tmp_path, monkeypatch):
    known = tmp_path / "known_hosts"
    known.write_text("\n# comment line\n\n[other.test]:2222 ssh-ed25519 YQ==\n", encoding="utf-8")
    monkeypatch.setenv("BMS_REMOTE_KNOWN_HOSTS", str(known))

    key = base64.b64encode(b"host-key-bytes").decode("ascii")
    fp = hashlib.sha256(b"host-key-bytes").hexdigest()
    await transport.persist_host_key(f"[example.test]:2222 ssh-ed25519 {key}", fp)
    assert "[example.test]:2222" in known.read_text(encoding="utf-8")

    removed = await transport.prune_host_key("example.test", 2222)
    assert removed is True
    remaining = known.read_text(encoding="utf-8")
    assert "[example.test]:2222" not in remaining
    assert "[other.test]:2222" in remaining

    assert transport._rsync_host("2001:db8::1") == "[2001:db8::1]"
    assert transport._rsync_host("[2001:db8::1]") == "[2001:db8::1]"
    assert transport._rsync_host("example.test") == "example.test"

    # Large stdin (>128 KiB) + large stdout concurrently under establishment_timeout must not deadlock
    payload = b"x" * (160 * 1024)
    script = (
        "import sys; print('BMS_COMMAND_READY', flush=True); "
        "data = sys.stdin.buffer.read(); "
        "sys.stdout.buffer.write(data); sys.stdout.buffer.flush()"
    )
    res = await transport._run(
        [sys.executable, "-c", script],
        input_bytes=payload,
        establishment_timeout=5.0,
        timeout=10.0,
    )
    assert res.returncode == 0
    assert len(res.stdout) == len(payload)


def test_executor_preparation_expired_handles_aware_datetime():
    job = SimpleNamespace(
        provenance={},
        started_at=datetime.now(timezone.utc),
        created_at=datetime.now(timezone.utc),
    )
    assert executor._preparation_expired(job) is False


@pytest.mark.asyncio
async def test_executor_remote_status_accepts_expected_generation_for_md_resume(db_session, monkeypatch):
    session, _ = db_session
    now = datetime.utcnow()
    session.add(
        ExecutionTarget(
            id="vast:1",
            provider="vast",
            provider_instance_id="1",
            state="ready",
            active=True,
            host="203.0.113.1",
            port=22,
            username="root",
            remote_root="/opt/biomodstack",
            provider_metadata={},
            capabilities={},
            pricing={},
            created_at=now,
            updated_at=now,
        )
    )
    job = Job(
        id="job-md",
        name="job-md",
        model_id="molecular_dynamics",
        mode="simulate",
        params={},
        status="running",
        queue_status="running",
        execution_target_id="vast:1",
        remote_attempt_id="att-1",
        nextflow_run_id="remote:att-1",
        remote_state="md_resume_requested",
        provenance={"remote_execution_receipt": {"generation": 0, "boot_id": "boot-1"}},
    )
    session.add(job)
    await session.commit()

    payload = {
        "job_id": "job-md",
        "attempt_id": "att-1",
        "state": "running",
        "boot_id": "boot-1",
        "generation": 1,
        "continuation_lease_id": "lease-gen-1",
        "quiescent": False,
    }

    async def _fake_run_remote(*args, **kwargs):
        return transport.CommandResult(0, json.dumps(payload), "")

    monkeypatch.setattr(executor, "run_remote", _fake_run_remote)

    # Without expected_generation, generation 1 vs receipt generation 0 fails closed
    with pytest.raises(executor.RemoteExecutionError, match="generation observation is stale"):
        await executor.remote_status(session, job, include_activity=False)

    # With expected_generation=1 and expected_continuation_lease_id, remote_status succeeds
    observed = await executor.remote_status(
        session,
        job,
        include_activity=False,
        expected_generation=1,
        expected_continuation_lease_id="lease-gen-1",
    )
    assert observed.generation == 1
    assert observed.continuation_lease_id == "lease-gen-1"


@pytest.mark.asyncio
async def test_executor_cancelled_staging_releases_claim_on_staging_incomplete(db_session, monkeypatch):
    session, _ = db_session
    now = datetime.utcnow()
    target = ExecutionTarget(
        id="vast:2",
        provider="vast",
        provider_instance_id="2",
        state="ready",
        active=True,
        host="203.0.113.2",
        port=22,
        username="root",
        remote_root="/opt/biomodstack",
        provider_metadata={},
        capabilities={},
        pricing={},
        created_at=now,
        updated_at=now,
    )
    job = Job(
        id="job-stage-cancel",
        name="job-stage-cancel",
        model_id="boltz2",
        mode="monomer",
        params={"pinned_gpus": [0]},
        status="cancelled",
        queue_status="cancelled",
        execution_target_id="vast:2",
        remote_attempt_id="att-2",
        nextflow_run_id="remote:att-2",
        remote_state="staging",
        provenance={
            "remote_execution_assignment": {
                "policy": "vram_packing",
                "lease_id": "lease-2",
                "execution_target_id": "vast:2",
                "root_job_id": "job-stage-cancel",
                "gpu_indices": [0],
                "released_at": None,
            }
        },
    )
    session.add(target)
    session.add(job)
    await session.commit()

    async def _incomplete(*args, **kwargs):
        raise executor.RemoteStagingIncomplete("never prepared")

    async def _quiescent(*args, **kwargs):
        return True

    monkeypatch.setattr(executor, "remote_status", _incomplete)
    monkeypatch.setattr(executor, "cancel_local_result_transfer", _quiescent)

    changed = await executor._reconcile_remote_job_owned(session, job)
    assert changed is True
    await session.refresh(job)
    assert job.remote_state == "cancelled"
    assert job.provenance["remote_execution_assignment"]["released_at"] is not None


@pytest.mark.asyncio
async def test_retry_job_blocks_remote_claim_or_returning_diagnostics(db_session):
    session, _ = db_session
    now = datetime.utcnow()
    target = ExecutionTarget(
        id="vast:3",
        provider="vast",
        provider_instance_id="3",
        state="ready",
        active=True,
        host="203.0.113.3",
        port=22,
        username="root",
        remote_root="/opt/biomodstack",
        provider_metadata={},
        capabilities={},
        pricing={},
        created_at=now,
        updated_at=now,
    )
    job = Job(
        id="job-retry-remote",
        name="job-retry-remote",
        model_id="boltz2",
        mode="monomer",
        params={},
        status="failed",
        queue_status="failed",
        retry_count=0,
        max_retries=3,
        execution_target_id="vast:3",
        remote_attempt_id="att-3",
        nextflow_run_id="remote:att-3",
        remote_state="failed",
        provenance={
            "remote_execution_assignment": {
                "policy": "vram_packing",
                "lease_id": "lease-3",
                "execution_target_id": "vast:3",
                "root_job_id": "job-retry-remote",
                "released_at": None,
            }
        },
    )
    session.add(target)
    session.add(job)
    await session.commit()

    # Active GPU claim blocks retry with 409
    with pytest.raises(HTTPException) as exc1:
        await job_control.retry_job("job-retry-remote", session)
    assert exc1.value.status_code == 409

    # Release claim, set diagnostic pull returning -> still blocked with 409
    job.provenance = {
        "remote_execution_assignment": {
            "policy": "vram_packing",
            "lease_id": "lease-3",
            "execution_target_id": "vast:3",
            "root_job_id": "job-retry-remote",
            "released_at": "2026-11-28T00:00:00Z",
        },
        "remote_diagnostics": {"state": "returning"},
    }
    await session.commit()
    with pytest.raises(HTTPException) as exc2:
        await job_control.retry_job("job-retry-remote", session)
    assert exc2.value.status_code == 409

    # Finish diagnostic pull -> retry succeeds cleanly
    job.provenance = {**job.provenance, "remote_diagnostics": {"state": "returned"}}
    await session.commit()
    retried = await job_control.retry_job("job-retry-remote", session)
    assert retried.status == "queued"
    assert retried.remote_attempt_id is None
    assert retried.remote_state == "queued"

