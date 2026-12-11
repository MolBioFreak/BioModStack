"""Comprehensive offline tests for GCP Compute Engine remote execution targets (C1-C6).

Zero real sockets, zero live GCP API calls, zero real project IDs or host paths.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, ExecutionTarget, Job, get_session
from routers.execution_targets import router as execution_targets_router
from services.remote_execution import (
    cache,
    critical_runtime,
    gcp,
    managed_inventory,
    preloading,
    providers,
    targets,
    transport,
)
from services.remote_execution.contracts import (
    REGISTERED_PROVIDERS,
    DiscoveredExecutionTarget,
    ExecutionTargetActivateRequest,
    ExecutionTargetInventoryResponse,
    GcpCreateInstanceRequest,
    GcpInstanceActionRequest,
    GcpProviderConfigStatus,
    GcpQuotaSummary,
    SSHEndpoint,
)

TEST_PROJECT = "bms-example-proj"
TEST_QUOTA_PROJECT = "bms-quota-proj"
TEST_PUBKEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestGcpWorkerPublicKeyExample0001 bms@example"


def _generate_sa_json(
    path: Path,
    *,
    project_id: str = TEST_PROJECT,
    quota_project_id: str | None = None,
) -> Path:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    payload: dict[str, Any] = {
        "type": "service_account",
        "project_id": project_id,
        "private_key_id": "test-key-id-0001",
        "private_key": pem,
        "client_email": f"bms-worker@{project_id}.iam.gserviceaccount.com",
        "client_id": "100000000000000000001",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    if quota_project_id is not None:
        payload["quota_project_id"] = quota_project_id
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _generate_user_adc_json(
    path: Path,
    *,
    quota_project_id: str | None = TEST_PROJECT,
    refresh_token: str = "1//test-refresh-token-secret-xyz",
) -> Path:
    payload: dict[str, Any] = {
        "type": "authorized_user",
        "client_id": "1234567890-example.apps.googleusercontent.com",
        "client_secret": "GOCSPX-test-client-secret-xyz",
        "refresh_token": refresh_token,
    }
    if quota_project_id is not None:
        payload["quota_project_id"] = quota_project_id
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _gce_instance_json(
    *,
    zone: str = "us-central1-b",
    name: str = "bms-g4-1",
    gcp_id: str = "1000000000001",
    machine_type: str = "g4-standard-48",
    status: str = "RUNNING",
    nat_ip: str | None = "203.0.113.42",
    provisioning_model: str = "SPOT",
    disk_size_gb: int = 200,
    labels: dict[str, str] | None = None,
    guest_accelerators: list[dict[str, Any]] | None = None,
    status_message: str | None = None,
    metadata_items: list[dict[str, str]] | None = None,
    extra_disks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    iface: dict[str, Any] = {"network": "global/networks/default"}
    if nat_ip is not None:
        iface["accessConfigs"] = [{"name": "External NAT", "type": "ONE_TO_ONE_NAT", "natIP": nat_ip}]
    disks: list[dict[str, Any]] = [{"boot": True, "diskSizeGb": str(disk_size_gb)}]
    if extra_disks:
        disks.extend(extra_disks)
    item: dict[str, Any] = {
        "id": gcp_id,
        "name": name,
        "zone": f"https://www.googleapis.com/compute/v1/projects/{TEST_PROJECT}/zones/{zone}",
        "machineType": f"https://www.googleapis.com/compute/v1/projects/{TEST_PROJECT}/zones/{zone}/machineTypes/{machine_type}",
        "status": status,
        "creationTimestamp": "2026-12-06T10:00:00.000-08:00",
        "lastStartTimestamp": "2026-12-06T10:01:00.000-08:00",
        "networkInterfaces": [iface],
        "disks": disks,
        "scheduling": {"provisioningModel": provisioning_model},
        "labels": {"bms-worker": "true"} if labels is None else labels,
    }
    if metadata_items is not None:
        item["metadata"] = {"items": metadata_items}
    if guest_accelerators is not None:
        item["guestAccelerators"] = guest_accelerators
    if status_message is not None:
        item["statusMessage"] = status_message
    return item


def _discovered_gcp(
    *,
    zone: str = "us-central1-b",
    name: str = "bms-g4-1",
    host: str | None = "203.0.113.42",
    port: int | None = 22,
    provider_state: str = "running",
    gcp_status: str = "RUNNING",
    machine_type: str = "g4-standard-48",
    provisioning_model: str = "SPOT",
    gcp_instance_id: str = "1000000000001",
    disk_size_gb: int = 200,
    preempted: bool = False,
    worker_role: str | None = None,
    intended_packs: list[str] | None = None,
    local_ssd_count: int | None = None,
) -> DiscoveredExecutionTarget:
    endpoints = [SSHEndpoint(host=host, port=port)] if host and port else []
    return DiscoveredExecutionTarget(
        provider="gcp",
        provider_instance_id=f"{zone}:{name}",
        ssh_endpoints=endpoints,
        name=name,
        provider_state=provider_state,
        host=host,
        port=port,
        username="bmsworker",
        gpu_name="NVIDIA RTX PRO 6000 Blackwell",
        gpu_count=1,
        gpu_vram_mb=98304,
        hourly_rate_usd=1.738,
        started_at=datetime(2026, 12, 6, 18, 1, tzinfo=timezone.utc),
        verified=True,
        zone=zone,
        machine_type=machine_type,
        provisioning_model=provisioning_model,
        gcp_status=gcp_status,
        preempted=preempted,
        rate_source="estimate",
        disk_size_gb=disk_size_gb,
        gcp_instance_id=gcp_instance_id,
        worker_role=worker_role,
        intended_packs=intended_packs,
        local_ssd_count=local_ssd_count,
    )


def _make_gcp_target(
    *,
    zone: str = "us-central1-b",
    name: str = "bms-g4-1",
    state: str = "ready",
    active: bool = True,
    host: str | None = "203.0.113.42",
    port: int | None = 22,
    host_key_sha256: str | None = "a" * 64,
    gcp_instance_id: str = "1000000000001",
    partition: dict[str, Any] | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> ExecutionTarget:
    now = datetime.utcnow()
    instance_id = f"{zone}:{name}"
    gcp_meta = {
        "zone": zone,
        "machine_type": "g4-standard-48",
        "provisioning_model": "SPOT",
        "gcp_status": "RUNNING",
        "preempted": False,
        "rate_source": "estimate",
        "disk_size_gb": 200,
        "gcp_instance_id": gcp_instance_id,
    }
    metadata: dict[str, Any] = {
        "inventory": {
            "status": "complete",
            "present": True,
            "running": True,
            "checked_at": now.isoformat(),
            "ssh_endpoints": [{"host": host, "port": port}] if host and port else [],
        },
        "gcp": gcp_meta,
    }
    if active and host and port and host_key_sha256:
        metadata["attachment"] = {
            "started_at": now.isoformat(),
            "host": host,
            "port": port,
            "username": "bmsworker",
            "remote_root": "/opt/biomodstack",
            "fingerprint": host_key_sha256,
            "telemetry": True,
        }
        metadata["setup"] = {
            "phase": "ready",
            "message": "Remote worker ready; analytics available",
            "started_at": now.isoformat(),
            "updated_at": now.isoformat(),
        }
    if partition is not None:
        metadata["partition"] = partition
    if extra_metadata:
        metadata.update(extra_metadata)
    return ExecutionTarget(
        id=f"gcp:{instance_id}",
        provider="gcp",
        provider_instance_id=instance_id,
        name=name,
        state=state,
        active=active,
        host=host,
        port=port,
        username="bmsworker",
        remote_root="/opt/biomodstack",
        host_key_sha256=host_key_sha256,
        capabilities={
            "gpu_name": "NVIDIA RTX PRO 6000 Blackwell",
            "gpu_count": 1,
            "gpu_vram_mb": 98304,
            "provider_verified": True,
            **gcp_meta,
        },
        pricing={"currency": "USD", "hourly_rate": 1.738, "billing_continues_after_deactivation": True},
        provider_metadata=metadata,
        last_seen_at=now,
        activated_at=now if active else None,
        created_at=now,
        updated_at=now,
    )


def _make_job(
    job_id: str,
    *,
    target_id: str,
    status: str = "running",
    queue_status: str = "running",
    remote_state: str | None = "running",
    awaiting_stage: str | None = None,
    provenance: dict[str, Any] | None = None,
) -> Job:
    return Job(
        id=job_id,
        name=job_id,
        model_id="boltz2",
        mode="predict",
        params={},
        status=status,
        queue_status=queue_status,
        execution_target_id=target_id,
        remote_state=remote_state,
        awaiting_stage=awaiting_stage,
        provenance=provenance or {},
    )


@pytest.fixture(autouse=True)
def _isolate_gcp_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_root = tmp_path / "data_root"
    data_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(targets, "_inventory_state_path", lambda: data_root / "remote_inventory_state.json")
    monkeypatch.setattr(gcp, "_default_adc_path", lambda: tmp_path / "missing-ambient-adc.json")
    monkeypatch.setenv("BMS_DATA_ROOT", str(data_root))
    monkeypatch.setenv("BMS_REMOTE_KNOWN_HOSTS", str(tmp_path / "remote_known_hosts"))
    monkeypatch.setenv("BMS_COLAB_ADC_PATH", str(tmp_path / "missing-colab-adc.json"))
    for key in (
        "VAST_API_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "BMS_GCP_PROJECT",
        "BMS_GCP_CREDENTIALS_PATH",
        "BMS_GCP_QUOTA_PROJECT",
        "BMS_GCP_DEFAULT_ZONES",
        "BMS_GCP_DEFAULT_G2_ZONES",
        "BMS_GCP_SSH_USER",
        "BMS_GCP_IMAGE_URI",
        "BMS_GCP_LABEL_KEY",
        "BMS_GCP_DISCOVER_ALL_GPU",
        "BMS_REMOTE_SSH_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    gcp.clear_access_token_cache()
    prev_vast = targets._empty_inventory_checked_at
    prev_colab = targets._colab_empty_inventory_checked_at
    prev_gcp = targets._gcp_empty_inventory_checked_at
    targets._empty_inventory_checked_at = None
    targets._colab_empty_inventory_checked_at = None
    targets._gcp_empty_inventory_checked_at = None
    try:
        yield data_root
    finally:
        gcp.clear_access_token_cache()
        targets._empty_inventory_checked_at = prev_vast
        targets._colab_empty_inventory_checked_at = prev_colab
        targets._gcp_empty_inventory_checked_at = prev_gcp


@pytest_asyncio.fixture
async def db_factory(tmp_path: Path):
    db_path = tmp_path / "gcp-targets.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}", connect_args={"timeout": 30})
    async with engine.begin() as conn:
        await conn.execute(text("PRAGMA journal_mode=WAL"))
        await conn.execute(text("PRAGMA busy_timeout=30000"))
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield factory, tmp_path
    finally:
        await engine.dispose()


def _make_app(factory) -> FastAPI:
    app = FastAPI()
    app.include_router(execution_targets_router, prefix="/api/execution-targets")

    async def _sessions():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _sessions
    return app


# ---------------------------------------------------------------------------
# C1: Provider Registry, Protocol, SQLite Projection & 3-Provider Generalization
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c1_provider_registry_protocol_and_sqlite_projection(db_factory, monkeypatch: pytest.MonkeyPatch):
    factory, _ = db_factory

    assert REGISTERED_PROVIDERS == ("vast", "colab", "gcp")
    assert providers.registered_providers() == ("vast", "colab", "gcp")

    adapter = providers.get_provider("gcp")
    assert isinstance(adapter, providers.RemoteProviderAdapter)
    assert adapter.name == "gcp"
    assert getattr(adapter, "ssh_ready_timeout_seconds", 0.0) == 60.0
    assert getattr(providers.get_provider("vast"), "ssh_ready_timeout_seconds", 0.0) == 0.0
    assert getattr(providers.get_provider("colab"), "ssh_ready_timeout_seconds", 0.0) == 0.0

    # build_connection defaults username to configured BMS_GCP_SSH_USER / DEFAULT_SSH_USER when absent.
    monkeypatch.setenv("BMS_GCP_SSH_USER", "customworker")
    conn = adapter.build_connection(
        SimpleNamespace(
            id="gcp:us-central1-b:bms-g4-1",
            provider="gcp",
            provider_instance_id="us-central1-b:bms-g4-1",
            host="203.0.113.42",
            port=None,
            username="",
            remote_root="/opt/biomodstack",
            capabilities={},
        )
    )
    assert conn.provider == "gcp"
    assert conn.host == "203.0.113.42"
    assert conn.port == 22
    assert conn.username == "customworker"
    assert conn.colab_endpoint is None

    # get_owned_instance raises GcpApiError when absent (None) so pull verification never crashes.
    monkeypatch.setattr(gcp, "get_owned_instance", lambda _iid: asyncio.sleep(0, result=None))
    with pytest.raises(gcp.GcpApiError, match="absent"):
        await adapter.get_owned_instance("us-central1-b:bms-g4-missing")

    # Zero-migration SQLite persistence + compact status_query projection (both include_observations modes).
    async with factory() as session:
        session.add(_make_gcp_target())
        await session.commit()

    def _forbid_full_load(*_args, **_kwargs):
        pytest.fail("status_query loaded full ExecutionTarget ORM row")

    event.listen(ExecutionTarget, "load", _forbid_full_load)
    try:
        async with factory() as session:
            for include_obs in (True, False):
                rows = (
                    await session.execute(
                        targets.status_query(include_observations=include_obs).where(
                            ExecutionTarget.id == "gcp:us-central1-b:bms-g4-1"
                        )
                    )
                ).mappings().all()
                assert len(rows) == 1
                projected = targets._status_row(rows[0])
                assert projected.provider == "gcp"
                assert projected.provider_metadata["gcp"]["zone"] == "us-central1-b"
                assert projected.provider_metadata["gcp"]["gcp_instance_id"] == "1000000000001"
                resp = targets._target_response(projected)
                for key in (
                    "zone",
                    "machine_type",
                    "provisioning_model",
                    "gcp_status",
                    "preempted",
                    "rate_source",
                    "disk_size_gb",
                    "gcp_instance_id",
                ):
                    assert key in resp.capabilities, f"Missing capability key {key}"
                assert resp.capabilities["zone"] == "us-central1-b"
                assert resp.capabilities["machine_type"] == "g4-standard-48"
                assert resp.capabilities["provisioning_model"] == "SPOT"
                assert resp.capabilities["gcp_status"] == "RUNNING"
                assert resp.capabilities["preempted"] is False
                assert resp.capabilities["rate_source"] == "estimate"
                assert resp.capabilities["disk_size_gb"] == 200
                assert resp.capabilities["gcp_instance_id"] == "1000000000001"
    finally:
        event.remove(ExecutionTarget, "load", _forbid_full_load)

    # Preloading TargetSnapshot preserves provider="gcp" & provider_instance_id cleanly.
    async with factory() as session:
        row = await session.get(ExecutionTarget, "gcp:us-central1-b:bms-g4-1")
        snap = preloading.TargetSnapshot.capture(row)
        assert snap.provider == "gcp"
        assert snap.provider_instance_id == "us-central1-b:bms-g4-1"
        inferred = preloading.TargetSnapshot(
            "gcp:us-central1-b:bms-g4-1", "203.0.113.42", 22, "bmsworker", "/opt/biomodstack", "a" * 64
        )
        assert inferred.provider == "gcp"
        assert inferred.provider_instance_id == "us-central1-b:bms-g4-1"


@pytest.mark.asyncio
async def test_c1_targets_three_provider_generalization(db_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    factory, _ = db_factory

    # 1. GCP-only empty-inventory list_targets error message names GCP, not Vast.
    monkeypatch.setenv("BMS_GCP_PROJECT", TEST_PROJECT)
    async with factory() as session:
        with pytest.raises(targets.ExecutionTargetError, match="GCP inventory is unknown or expired"):
            await targets.list_targets(session)

    # Refresh empty GCP inventory -> list_targets returns [] even across process restart (cleared globals).
    monkeypatch.setattr(
        gcp,
        "list_owned_inventory",
        lambda: asyncio.sleep(
            0,
            result=ExecutionTargetInventoryResponse(
                provider="gcp", available=True, credential_configured=True, message="empty", instances=[]
            ),
        ),
    )
    async with factory() as session:
        await targets.refresh_gcp_targets(session)
        targets._gcp_empty_inventory_checked_at = None
        assert await targets.list_targets(session) == []
        # Cross-process invalidation blocks stale in-memory fallback.
        stale_ts = datetime.utcnow()
        await targets.invalidate_gcp_inventory(session)
        targets._gcp_empty_inventory_checked_at = stale_ts
        with pytest.raises(targets.ExecutionTargetError, match="unknown or expired"):
            await targets.list_targets(session)
    targets._gcp_empty_inventory_checked_at = None

    # 2. begin_activation dispatches refresh_gcp_targets (not Vast/Colab) & uses "GCP" label.
    monkeypatch.setattr(targets, "list_owned_instances", lambda: pytest.fail("must not call Vast"))
    stopped_inst = _discovered_gcp(provider_state="terminated", gcp_status="TERMINATED", host=None, port=None)
    monkeypatch.setattr(
        gcp,
        "list_owned_inventory",
        lambda: asyncio.sleep(
            0,
            result=ExecutionTargetInventoryResponse(
                provider="gcp", available=True, credential_configured=True, message="ok", instances=[stopped_inst]
            ),
        ),
    )
    async with factory() as session:
        with pytest.raises(targets.ExecutionTargetError, match="GCP instance must be running"):
            await targets.begin_activation(
                session, ExecutionTargetActivateRequest(provider="gcp", provider_instance_id="us-central1-b:bms-g4-1")
            )

    # 3. finish_activation proactive 90s GCP refresh fires at BOTH check_current (L1915) and final publish (L2109).
    running_inst = _discovered_gcp()
    refresh_calls = 0

    async def _list_running():
        nonlocal refresh_calls
        refresh_calls += 1
        return ExecutionTargetInventoryResponse(
            provider="gcp", available=True, credential_configured=True, message="ok", instances=[running_inst]
        )

    monkeypatch.setattr(gcp, "list_owned_inventory", _list_running)
    monkeypatch.setattr(
        providers,
        "capture_target_host_key",
        lambda _c: asyncio.sleep(0, result=("203.0.113.42 ssh-ed25519 AAAAC3Test", "b" * 64)),
    )
    monkeypatch.setattr(targets, "persist_host_key", lambda *_a: asyncio.sleep(0))

    async def _age_inventory():
        async with factory() as other:
            row = await other.get(ExecutionTarget, "gcp:us-central1-b:bms-g4-1")
            row.provider_metadata = {
                **row.provider_metadata,
                "inventory": {
                    **row.provider_metadata["inventory"],
                    "checked_at": (datetime.utcnow() - timedelta(seconds=105)).isoformat(),
                },
            }
            await other.commit()

    async def _fake_run_remote(conn, command, **_kwargs):
        assert conn.provider == "gcp" and conn.username == "bmsworker"
        if command[:3] == ["sh", "-s", "--"]:
            script_bytes = _kwargs.get("input_bytes") or b""
            if b"BMS_GCP_HOST_READY" in script_bytes:
                return SimpleNamespace(stdout="BMS_GCP_HOST_READY\n")
            return SimpleNamespace(stdout="BMS_ATTACHED\nBMS_TELEMETRY\n")
        if command[:4] == ["bash", "-s", "--", "install"]:
            await _age_inventory()  # Triggers proactive refresh inside check_current (L1915)
        return SimpleNamespace(stdout="")

    manifest = {"selection": {"kind": "critical_runtime", "model_id": "worker"}}

    async def _fake_observe(_conn, _manifests, _fence):
        await _age_inventory()  # Triggers proactive refresh right before final ready publication (L2109)
        return SimpleNamespace(
            boot_id="gcp-boot-1",
            critical_runtime_ready=True,
            model_dump=lambda **_k: {"boot_id": "gcp-boot-1"},
        )

    monkeypatch.setattr(targets, "run_remote", _fake_run_remote)
    monkeypatch.setattr(
        targets,
        "probe_readiness",
        lambda _c: asyncio.sleep(0, result={"architecture": "x86_64", "free_bytes": 100 * 1024**3, "gpus": ["0, GPU-0, RTX PRO 6000, 98304"]}),
    )
    monkeypatch.setattr(critical_runtime, "project_runtime", lambda *_a: (manifest, []))
    monkeypatch.setattr(critical_runtime, "runtime_binding", lambda *_a: {"release_sha256": "e" * 64})
    monkeypatch.setattr(cache, "_cache_artifacts", lambda *_a, **_k: asyncio.sleep(0))
    monkeypatch.setattr(managed_inventory, "helper_call", lambda _c, _r, _f: asyncio.sleep(0, result={"boot_id": "gcp-boot-1"}))
    monkeypatch.setattr(
        managed_inventory,
        "activate_release",
        lambda *_a: asyncio.sleep(
            0,
            result=SimpleNamespace(
                critical=SimpleNamespace(observed={"backend": "apptainer", "cuda": "ok"}),
                model_dump=lambda **_k: {"state": "verified"},
            ),
        ),
    )
    monkeypatch.setattr(managed_inventory, "observe_releases", _fake_observe)

    async with factory() as session:
        started = await targets.begin_activation(
            session, ExecutionTargetActivateRequest(provider="gcp", provider_instance_id="us-central1-b:bms-g4-1")
        )
        assert started.state == "probing" and started.username == "bmsworker"
        assert refresh_calls == 1
        ready = await targets.finish_activation(session, "gcp:us-central1-b:bms-g4-1")
        assert ready.state == "ready" and ready.active is True
        assert ready.capabilities["readiness"]["container_backend"] == "apptainer"
        assert refresh_calls >= 3  # begin_activation + L1915 + L2109!

    # 4. Direct-SSH unowned host-key pruning spans BOTH Vast and GCP on dismiss_target.
    known_hosts = Path(tmp_path / "remote_known_hosts")
    gcp_line = "203.0.113.42 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGcpKeyOne"
    other_line = "203.0.113.99 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOtherKeyTwo"
    known_hosts.write_text(f"{gcp_line}\n{other_line}\n", encoding="utf-8")

    # Deactivate preserves host key pin on normal detach (re-attach checks key stability).
    async with factory() as session:
        deact = await targets.deactivate_target(session, "gcp:us-central1-b:bms-g4-1")
        assert deact.active is False and deact.state == "inactive"
    assert gcp_line in known_hosts.read_text(encoding="utf-8").splitlines()

    # Mark GCP absent; add an active Vast target on SAME IP:22 -> dismiss must NOT prune shared host key.
    now_iso = datetime.utcnow().isoformat()
    async with factory() as session:
        row = await session.get(ExecutionTarget, "gcp:us-central1-b:bms-g4-1")
        row.provider_metadata = {**row.provider_metadata, "inventory": {"status": "complete", "present": False, "running": False, "checked_at": now_iso}}
        session.add(
            ExecutionTarget(
                id="vast:shared-1",
                provider="vast",
                provider_instance_id="shared-1",
                active=True,
                state="ready",
                host="203.0.113.42",
                port=22,
                username="root",
                host_key_sha256="c" * 64,
                provider_metadata={"inventory": {"status": "complete", "present": True, "running": True, "checked_at": now_iso}},
            )
        )
        await session.commit()
    async with factory() as session:
        await targets.dismiss_target(session, "gcp:us-central1-b:bms-g4-1")
    assert gcp_line in known_hosts.read_text(encoding="utf-8").splitlines()

    # Remove Vast owner -> dismiss GCP target now prunes 203.0.113.42 while preserving unrelated key.
    async with factory() as session:
        vast_row = await session.get(ExecutionTarget, "vast:shared-1")
        vast_row.active = False
        vast_row.host_key_sha256 = None
        gcp_row = await session.get(ExecutionTarget, "gcp:us-central1-b:bms-g4-1")
        gcp_row.provider_metadata = {k: v for k, v in gcp_row.provider_metadata.items() if k != "dismissed_from_list"}
        await session.commit()
    async with factory() as session:
        await targets.dismiss_target(session, "gcp:us-central1-b:bms-g4-1")
    lines_after = known_hosts.read_text(encoding="utf-8").splitlines()
    assert gcp_line not in lines_after
    assert other_line in lines_after

    # 5. Polymorphic on_target_deactivated called on finish_activation error, AttachmentController._run & recover.
    deact_calls: list[str] = []
    gcp_adapter = providers.get_provider("gcp")

    async def _track_deactivated(target_obj):
        deact_calls.append(str(getattr(target_obj, "id", "")))

    monkeypatch.setattr(gcp_adapter, "on_target_deactivated", _track_deactivated)

    async with factory() as session:
        session.add(
            _make_gcp_target(
                name="bms-g4-fail",
                state="probing",
                active=False,
                extra_metadata={"setup": {"phase": "checking", "message": "checking", "started_at": now_iso, "updated_at": now_iso}},
            )
        )
        await session.commit()

    monkeypatch.setattr(
        providers,
        "capture_target_host_key",
        lambda _c: (_ for _ in ()).throw(transport.RemoteTransportError("Remote SSH host key changed")),
    )
    async with factory() as session:
        with pytest.raises(targets.ExecutionTargetError):
            await targets.finish_activation(session, "gcp:us-central1-b:bms-g4-fail")
    assert "gcp:us-central1-b:bms-g4-fail" in deact_calls

    deact_calls.clear()
    async with factory() as session:
        row = await session.get(ExecutionTarget, "gcp:us-central1-b:bms-g4-fail")
        row.state = "probing"
        row.provider_metadata = {**row.provider_metadata, "setup": {"phase": "checking", "message": "ok", "started_at": now_iso, "updated_at": now_iso}}
        await session.commit()
    controller = targets.AttachmentController(factory)
    try:
        await controller.recover()
        assert "gcp:us-central1-b:bms-g4-fail" in deact_calls
    finally:
        await controller.close()


@pytest.mark.asyncio
async def test_c1_worker_runtime_gcp_inventory_loop(db_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import worker as bms_worker

    factory, _ = db_factory

    for configured in (True, False):
        gcp_started = asyncio.Event()
        gcp_cancelled = asyncio.Event()
        invalidated_gcp: list[bool] = []

        class _DummyWorker:
            async def start(self):
                pass

            async def stop(self):
                pass

        async def _slow_poll(_sf, _stop):
            await asyncio.sleep(60)

        async def _tracked_gcp_poll(_sf, stop_event):
            gcp_started.set()
            try:
                await stop_event.wait()
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                gcp_cancelled.set()
                raise

        monkeypatch.setattr(bms_worker, "_worker_lock_path", lambda c=configured: tmp_path / f".worker-gcp-{c}.lock")
        monkeypatch.setattr(bms_worker.catalog_authority, "require", lambda: None)
        monkeypatch.setattr(bms_worker, "init_db", lambda: asyncio.sleep(0))
        monkeypatch.setattr(bms_worker, "init_experiment_db", lambda: asyncio.sleep(0))
        monkeypatch.setattr(bms_worker, "async_session", factory)
        monkeypatch.setattr(bms_worker, "install_feature_enabled", lambda _k: False)
        monkeypatch.setattr(bms_worker, "workflow_launches_allowed", lambda: False)
        monkeypatch.setattr(bms_worker, "invalidate_vast_inventory", lambda _s: asyncio.sleep(0))
        monkeypatch.setattr(bms_worker, "invalidate_colab_inventory", lambda _s: asyncio.sleep(0))
        monkeypatch.setattr(bms_worker, "invalidate_gcp_inventory", lambda _s: (invalidated_gcp.append(True), asyncio.sleep(0))[1])
        monkeypatch.setattr(bms_worker, "run_vast_inventory_refresh", _slow_poll)
        monkeypatch.setattr(bms_worker, "run_colab_inventory_refresh", _slow_poll)
        monkeypatch.setattr(bms_worker, "run_gcp_inventory_refresh", _tracked_gcp_poll)
        monkeypatch.setattr(bms_worker.remote_telemetry, "run", _slow_poll)
        monkeypatch.setattr(bms_worker.colab_client, "is_configured", lambda: False)
        monkeypatch.setattr(bms_worker.gcp_client, "is_configured", lambda c=configured: c)
        monkeypatch.setattr(bms_worker.colab_control_master, "close_all", lambda: asyncio.sleep(0))
        monkeypatch.setattr(bms_worker, "ExternalImportWorker", lambda *a, **k: _DummyWorker())
        monkeypatch.setattr(bms_worker, "AnalysisWorker", lambda *a, **k: _DummyWorker())

        rt = bms_worker.WorkerRuntime(acquire_lock=True)
        await rt.start()
        try:
            assert rt._gcp_inventory_task is not None and rt._gcp_inventory_task.get_name() == "gcp-inventory-refresh"
            await asyncio.wait_for(gcp_started.wait(), timeout=2.0)
            assert bool(invalidated_gcp) is configured
        finally:
            await asyncio.wait_for(rt.stop(), timeout=2.0)
        assert rt._gcp_inventory_task is None and gcp_cancelled.is_set()

    # run_gcp_inventory_refresh skips when unconfigured, picks up late credentials, invalidates on error, recovers.
    async with factory() as session:
        session.add(_make_gcp_target(partition={"max_vram_mb": 48000, "reserved_vram_mb": 2048, "max_concurrent_jobs": 2, "target_vram_fill": 0.85}))
        await session.commit()

    configured_flag = [False]
    calls = 0

    async def _fake_list():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise gcp.GcpTransportError("temporary outage")
        return ExecutionTargetInventoryResponse(
            provider="gcp", available=True, credential_configured=True, message="ok", instances=[_discovered_gcp()]
        )

    monkeypatch.setattr(gcp, "is_configured", lambda: configured_flag[0])
    monkeypatch.setattr(gcp, "list_owned_inventory", _fake_list)
    stop = asyncio.Event()
    delays: list[int] = []

    async def _fake_wait(seconds: int):
        delays.append(seconds)
        if len(delays) == 1:
            assert calls == 0
            configured_flag[0] = True
        elif len(delays) == 2:
            async with factory() as check:
                row = await check.get(ExecutionTarget, "gcp:us-central1-b:bms-g4-1")
                assert row.provider_metadata["inventory"]["status"] == "unknown"
                assert row.provider_metadata["partition"]["max_vram_mb"] == 48000
        elif len(delays) == 3:
            stop.set()

    await targets.run_gcp_inventory_refresh(factory, stop, wait=_fake_wait)
    assert delays == [60, 60, 60] and calls == 2
    async with factory() as check:
        row = await check.get(ExecutionTarget, "gcp:us-central1-b:bms-g4-1")
        assert row.provider_metadata["inventory"]["status"] == "complete"
        assert row.provider_metadata["partition"]["max_vram_mb"] == 48000


# ---------------------------------------------------------------------------
# C2: Auth, x-goog-user-project, Security Validation, Caps & Cloud Quotas
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c2_auth_modes_user_project_header_and_ambient_adc_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # 1. Ambient ADC file alone MUST NOT activate gcp.is_configured() when BMS_GCP_PROJECT is unset.
    ambient_adc = _generate_user_adc_json(tmp_path / "ambient_adc.json")
    monkeypatch.setattr(gcp, "_default_adc_path", lambda: ambient_adc)
    assert gcp.is_configured() is False

    # 2. Service Account JSON without quota_project_id -> OMITS x-goog-user-project header!
    sa_path = _generate_sa_json(tmp_path / "sa.json", project_id=TEST_PROJECT, quota_project_id=None)
    monkeypatch.setenv("BMS_GCP_CREDENTIALS_PATH", str(sa_path))
    assert gcp.is_configured() is True

    oauth_hosts: list[str] = []
    api_headers_seen: list[dict[str, str]] = []
    sa_token = "ya29.test-sa-secret-token-value"

    def _oauth_handler(request: httpx.Request) -> httpx.Response:
        oauth_hosts.append(request.url.host)
        return httpx.Response(200, json={"access_token": sa_token, "expires_in": 3600, "token_type": "Bearer"})

    def _api_handler(request: httpx.Request) -> httpx.Response:
        api_headers_seen.append({k.lower(): v for k, v in request.headers.items()})
        return httpx.Response(200, json={"items": {}})

    oauth_transport = httpx.MockTransport(_oauth_handler)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_api_handler)) as client:
        instances = await gcp.list_owned_instances(http_client=client, oauth_transport=oauth_transport)
    assert instances == []
    assert oauth_hosts == ["oauth2.googleapis.com"]
    assert api_headers_seen[-1]["authorization"] == f"Bearer {sa_token}"
    assert "x-goog-user-project" not in api_headers_seen[-1]

    # Explicit BMS_GCP_QUOTA_PROJECT override adds x-goog-user-project even for SA.
    monkeypatch.setenv("BMS_GCP_QUOTA_PROJECT", TEST_QUOTA_PROJECT)
    gcp.clear_access_token_cache()
    async with httpx.AsyncClient(transport=httpx.MockTransport(_api_handler)) as client:
        await gcp.list_owned_instances(http_client=client, oauth_transport=oauth_transport)
    assert api_headers_seen[-1]["x-goog-user-project"] == TEST_QUOTA_PROJECT

    # 3. Authorized User ADC -> SENDS x-goog-user-project and reports auth_mode == "adc_user".
    monkeypatch.delenv("BMS_GCP_QUOTA_PROJECT", raising=False)
    monkeypatch.delenv("BMS_GCP_CREDENTIALS_PATH", raising=False)
    monkeypatch.setenv("BMS_GCP_PROJECT", TEST_PROJECT)
    gcp.clear_access_token_cache()
    adc_token = "ya29.test-adc-secret-token-value"

    def _adc_oauth_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"access_token": adc_token, "expires_in": 3600, "token_type": "Bearer"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_api_handler)) as client:
        await gcp.list_owned_instances(http_client=client, oauth_transport=httpx.MockTransport(_adc_oauth_handler))
    assert api_headers_seen[-1]["authorization"] == f"Bearer {adc_token}"
    assert api_headers_seen[-1]["x-goog-user-project"] == TEST_PROJECT

    # 4. Zero secret leakage in exceptions on transport failure.
    def _failing_api_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed sending Bearer {adc_token}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_failing_api_handler)) as client:
        with pytest.raises(gcp.GcpTransportError) as exc_info:
            await gcp.list_owned_instances(http_client=client, oauth_transport=httpx.MockTransport(_adc_oauth_handler))
    assert adc_token not in str(exc_info.value)
    assert exc_info.value.__cause__ is None


@pytest.mark.asyncio
async def test_c2_strict_validation_origin_redirect_and_response_caps():
    # Regex validation rejects invalid identifiers & root SSH user.
    for bad_project in ("BAD", "123456", "../etc", "ab", "proj_underscore"):
        with pytest.raises(ValueError):
            gcp.validate_project(bad_project)
    for bad_zone in ("us-central1", "US-CENTRAL1-B", "us-central1-b/../../x", "auto"):
        with pytest.raises(ValueError):
            gcp.validate_zone(bad_zone)
    for bad_name in ("-bad", "BadName", "a" * 64, "bad_name", "name-"):
        with pytest.raises(ValueError):
            gcp.validate_instance_name(bad_name)
    for bad_machine in ("G4-standard-48", "g4_standard", "a"):
        with pytest.raises(ValueError):
            gcp.validate_machine_type(bad_machine)
    for bad_image in (
        "https://evil.example.com/image",
        "projects/bad/zones/us-central1-b/images/foo",
        "projects/../global/images/foo",
    ):
        with pytest.raises(ValueError):
            gcp.validate_image_uri(bad_image)
    for bad_user in ("root", "Root", "bad user", "../root"):
        with pytest.raises(ValueError):
            gcp.validate_ssh_user(bad_user)
    with pytest.raises(ValueError):
        gcp.parse_instance_id("missing-colon")

    # Non-Google origins refused on API and OAuth validators.
    for bad_url in (
        "http://compute.googleapis.com/compute/v1/projects/p",
        "https://evil.example.com/compute/v1/projects/p",
        "https://compute.googleapis.com:8443/compute/v1/projects/p",
        "https://user:pass@compute.googleapis.com/compute/v1/projects/p",
        "https://compute.googleapis.com/compute/v1/projects/p#frag",
    ):
        with pytest.raises(gcp.GcpTransportError, match="Refused"):
            gcp.validate_api_url(bad_url)
        with pytest.raises(gcp.GcpTransportError, match="Refused"):
            gcp.validate_oauth_url(bad_url)

    # 302 redirect refused on OAuth and API clients.
    redirect_oauth = gcp.StrictHttpxOAuthRequest(
        transport=httpx.MockTransport(lambda _req: httpx.Response(302, headers={"Location": "https://evil.example.com"}))
    )
    with pytest.raises(gcp.GcpTransportError, match="redirect refused"):
        redirect_oauth("https://oauth2.googleapis.com/token", method="POST", body=b"grant_type=refresh_token")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(302, headers={"Location": "https://evil.example.com"}))
    ) as client:
        with pytest.raises(gcp.GcpTransportError, match="redirect refused"):
            await gcp._bounded_api_request(client, "GET", f"{gcp.COMPUTE_API_BASE}/projects/{TEST_PROJECT}/aggregated/instances")

    # 256 KiB OAuth cap and 2 MiB API cap enforced.
    oversize_oauth = gcp.StrictHttpxOAuthRequest(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, content=b"x" * (gcp.MAX_OAUTH_RESPONSE_BYTES + 1)))
    )
    with pytest.raises(gcp.GcpTransportError, match="size limit"):
        oversize_oauth("https://oauth2.googleapis.com/token", method="POST")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, content=b"x" * (gcp.MAX_API_RESPONSE_BYTES + 1)))
    ) as client:
        with pytest.raises(gcp.GcpTransportError, match="size limit"):
            await gcp._bounded_api_request(client, "GET", f"{gcp.COMPUTE_API_BASE}/projects/{TEST_PROJECT}/aggregated/instances")


@pytest.mark.asyncio
async def test_c2_cloud_quotas_direct_get_dimensions_and_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sa_path = _generate_sa_json(tmp_path / "sa-quotas.json", project_id=TEST_PROJECT)
    monkeypatch.setenv("BMS_GCP_CREDENTIALS_PATH", str(sa_path))
    monkeypatch.setenv("BMS_GCP_DEFAULT_ZONES", "us-central1-b,us-east5-a")
    monkeypatch.setenv("BMS_GCP_DEFAULT_G2_ZONES", "us-central1-a,us-central1-b")

    oauth_transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, json={"access_token": "ya29.quota-test", "expires_in": 3600})
    )
    requested_paths: list[str] = []

    def _quota_handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        qid = request.url.path.rsplit("/", 1)[-1]
        if qid == "GPUS-ALL-REGIONS-per-project":
            return httpx.Response(200, json={"dimensionsInfos": [{"dimensions": {}, "details": {"value": "2"}}]})
        if qid == "PREEMPTIBLE-NVIDIA-RTX-PRO-6000-GPUS-per-project-region":
            return httpx.Response(
                200,
                json={
                    "dimensionsInfos": [
                        # Wildcard fallback for us-east5, exact override for us-central1.
                        {"dimensions": {}, "applicableLocations": ["us-central1", "us-east5"], "details": {"value": "1"}},
                        {"dimensions": {"region": "us-central1"}, "details": {"value": "4"}},
                    ]
                },
            )
        if qid == "GPUS-PER-GPU-FAMILY-per-project-region":
            return httpx.Response(
                200,
                json={
                    "dimensionsInfos": [
                        # Proto3 omitted value => 0 for G4 Standard; L4 Standard => 1.
                        {"dimensions": {"gpu_family": "NVIDIA_RTX_PRO_6000", "region": "us-central1"}, "details": {}},
                        {"dimensions": {"gpu_family": "NVIDIA_L4", "region": "us-central1"}, "details": {"value": "1"}},
                    ]
                },
            )
        if qid == "NVIDIA-L4-GPUS-per-project-region":
            # 404 on an individual quotaId degrades cleanly to 0 (merged with GPUS-PER-GPU-FAMILY above!).
            return httpx.Response(404, json={"error": {"message": "not found"}})
        if qid == "PREEMPTIBLE-NVIDIA-L4-GPUS-per-project-region":
            return httpx.Response(400, json={"error": {"message": "bad quota"}})
        if qid == "HDB-TOTAL-GB-per-project-region":
            return httpx.Response(
                200,
                json={"dimensionsInfos": [{"dimensions": {}, "applicableLocations": ["global"], "details": {"value": "500"}}]},
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_quota_handler)) as client:
        status = await gcp.get_provider_config(http_client=client, oauth_transport=oauth_transport)

    assert status.configured is True and status.available is True and status.auth_mode == "service_account"
    assert any("quotaInfos/GPUS-PER-GPU-FAMILY-per-project-region" in p for p in requested_paths)
    assert status.all_us_g4_zones == list(gcp.ALL_US_G4_ZONES)
    assert status.all_us_g2_zones == list(gcp.ALL_US_G2_ZONES)
    assert status.quotas.quotas_available is True
    assert status.quotas.gpus_all_regions == 2
    expected_g4_regions = {"us-central1", "us-south1", "us-east5", "us-east1", "us-east4", "us-west1", "us-west3", "us-west4"}
    expected_g2_regions = {"us-central1", "us-east1", "us-east4", "us-west1", "us-west4"}
    assert set(status.quotas.rtx_pro_6000_preemptible) == expected_g4_regions
    assert status.quotas.rtx_pro_6000_preemptible["us-central1"] == 4
    assert status.quotas.rtx_pro_6000_preemptible["us-east5"] == 1
    assert all(status.quotas.rtx_pro_6000_preemptible[r] == 0 for r in expected_g4_regions - {"us-central1", "us-east5"})
    assert status.quotas.rtx_pro_6000_standard == {r: 0 for r in expected_g4_regions}
    assert set(status.quotas.l4_standard) == expected_g2_regions
    assert status.quotas.l4_standard["us-central1"] == 1
    assert all(status.quotas.l4_standard[r] == 0 for r in expected_g2_regions - {"us-central1"})
    assert status.quotas.l4_preemptible == {r: 0 for r in expected_g2_regions}
    assert status.quotas.hyperdisk_balanced_gb == {r: 500 for r in expected_g4_regions}
    assert status.quotas.local_ssd_g4_gb == {}
    assert status.quotas.local_ssd_g2_gb == {}
    # Flex-start maps to PREEMPTIBLE quota, not Standard quota!
    assert status.quotas.provisioning_availability["g4"] == {"SPOT": True, "FLEX_START": True, "STANDARD": False}
    assert status.quotas.provisioning_availability["g2"] == {"SPOT": False, "FLEX_START": False, "STANDARD": True}

    # HTTP 403 on Cloud Quotas -> graceful fallback (available=True, quotas_available=False, notice populated).
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(403, json={"error": {"message": "forbidden"}}))
    ) as client:
        degraded = await gcp.get_provider_config(http_client=client, oauth_transport=oauth_transport)
    assert degraded.configured is True and degraded.available is True
    assert degraded.quotas.quotas_available is False
    assert degraded.quotas.notice and "403" in degraded.quotas.notice


# ---------------------------------------------------------------------------
# C3: Insert Payload, Hyperdisk, Flex-Start, G2 Zones, Fallback & VRAM/Rates
# ---------------------------------------------------------------------------


def test_c3_insert_payload_g4_flex_start_g2_fractional_and_normalization():
    # 1. G4-standard-48 SPOT with Hyperdisk Balanced free baseline.
    spot_req = GcpCreateInstanceRequest(
        machine_type="g4-standard-48",
        provisioning_model="SPOT",
        termination_action="DELETE",
        zone="auto",
        boot_disk_gb=200,
        confirm=True,
    )
    spot_body = gcp.build_insert_payload(
        spot_req,
        zone="us-central1-b",
        instance_name="bms-g4-test1",
        ssh_user="bmsworker",
        ssh_public_key=TEST_PUBKEY,
        image_uri=gcp.DEFAULT_IMAGE_URI,
    )
    disk = spot_body["disks"][0]
    assert disk["autoDelete"] is True and disk["boot"] is True
    assert disk["initializeParams"]["diskType"] == "zones/us-central1-b/diskTypes/hyperdisk-balanced"
    assert disk["initializeParams"]["diskSizeGb"] == "200"
    assert disk["initializeParams"]["provisionedIops"] == "3000"
    assert disk["initializeParams"]["provisionedThroughput"] == "140"
    assert spot_body["scheduling"] == {
        "onHostMaintenance": "TERMINATE",
        "provisioningModel": "SPOT",
        "automaticRestart": False,
        "instanceTerminationAction": "DELETE",
    }
    iface = spot_body["networkInterfaces"][0]
    assert iface["network"] == "global/networks/default"
    assert iface["nicType"] == "GVNIC"
    assert iface["accessConfigs"] == [{"name": "External NAT", "type": "ONE_TO_ONE_NAT"}]
    assert "guestAccelerators" not in spot_body
    meta = {item["key"]: item["value"] for item in spot_body["metadata"]["items"]}
    assert meta["enable-oslogin"] == "FALSE"
    assert meta["block-project-ssh-keys"] == "true"
    assert meta["ssh-keys"] == f"bmsworker:{TEST_PUBKEY}"
    assert "bms-intended-packs" not in meta
    assert spot_body["labels"] == {"bms-worker": "true", "bms-role": "compute-worker"}

    # Boot disk range 50..450 GB validated on contract.
    with pytest.raises(ValueError):
        GcpCreateInstanceRequest(boot_disk_gb=49, confirm=True)
    with pytest.raises(ValueError):
        GcpCreateInstanceRequest(boot_disk_gb=451, confirm=True)

    # 2. FLEX_START with zone="auto" forces requestValidForDuration=0 even if caller passed 1800.
    flex_auto = GcpCreateInstanceRequest(
        machine_type="g4-standard-48",
        provisioning_model="FLEX_START",
        zone="auto",
        max_run_duration_seconds=7200,
        request_valid_for_seconds=1800,
        confirm=True,
    )
    flex_auto_body = gcp.build_insert_payload(
        flex_auto,
        zone="us-central1-b",
        instance_name="bms-g4-flex1",
        ssh_user="bmsworker",
        ssh_public_key=TEST_PUBKEY,
        image_uri=gcp.DEFAULT_IMAGE_URI,
    )
    assert flex_auto_body["scheduling"]["maxRunDuration"] == {"seconds": "7200"}
    assert flex_auto_body["reservationAffinity"] == {"consumeReservationType": "NO_RESERVATION"}
    assert flex_auto_body["params"] == {"requestValidForDuration": {"seconds": "0"}}

    # Single-zone FLEX_START keeps explicit request_valid_for_seconds=1800.
    flex_single = GcpCreateInstanceRequest(
        machine_type="g4-standard-48",
        provisioning_model="FLEX_START",
        zone="us-central1-b",
        request_valid_for_seconds=1800,
        confirm=True,
    )
    flex_single_body = gcp.build_insert_payload(
        flex_single,
        zone="us-central1-b",
        instance_name="bms-g4-flex2",
        ssh_user="bmsworker",
        ssh_public_key=TEST_PUBKEY,
        image_uri=gcp.DEFAULT_IMAGE_URI,
    )
    assert flex_single_body["params"] == {"requestValidForDuration": {"seconds": "1800"}}
    with pytest.raises(ValueError):
        GcpCreateInstanceRequest(request_valid_for_seconds=30, confirm=True)

    # 3. Fractional G4 preserves default SA & normalizes VRAM/GPU by machine type (not guestAccelerators).
    for frac_type, expected_vram, expected_spot in (
        ("g4-standard-24", 49152, 0.999),
        ("g4-standard-12", 24576, 0.500),
    ):
        frac_body = gcp.build_insert_payload(
            GcpCreateInstanceRequest(machine_type=frac_type, confirm=True),
            zone="us-central1-b",
            instance_name="bms-frac-1",
            ssh_user="bmsworker",
            ssh_public_key=TEST_PUBKEY,
            image_uri=gcp.DEFAULT_IMAGE_URI,
        )
        assert frac_body["serviceAccounts"] and frac_body["serviceAccounts"][0]["email"] == "default"
        norm = gcp._normalize_instance(
            _gce_instance_json(
                machine_type=frac_type,
                guest_accelerators=[{"acceleratorType": "zones/us-central1-b/acceleratorTypes/nvidia-rtx-pro-6000", "acceleratorCount": 1}],
            ),
            ssh_user="bmsworker",
        )
        assert norm.gpu_count == 1
        assert norm.gpu_vram_mb == expected_vram
        assert norm.hourly_rate_usd == expected_spot
        assert norm.rate_source == "estimate"

    # 4. G2 uses pd-balanced (no Hyperdisk IOPS/throughput) and G2 zones us-central1-a/b/c.
    g2_body = gcp.build_insert_payload(
        GcpCreateInstanceRequest(machine_type="g2-standard-8", confirm=True),
        zone="us-central1-a",
        instance_name="bms-g2-1",
        ssh_user="bmsworker",
        ssh_public_key=TEST_PUBKEY,
        image_uri=gcp.DEFAULT_IMAGE_URI,
    )
    assert g2_body["disks"][0]["initializeParams"]["diskType"] == "zones/us-central1-a/diskTypes/pd-balanced"
    assert "provisionedIops" not in g2_body["disks"][0]["initializeParams"]
    assert "provisionedThroughput" not in g2_body["disks"][0]["initializeParams"]
    assert gcp.candidate_zones_for_machine("g2-standard-8") == ["us-central1-a", "us-central1-b", "us-central1-c"]
    assert gcp.estimate_hourly_rate_usd("g2-standard-8", "SPOT") == 0.511
    assert gcp.estimate_hourly_rate_usd("g2-standard-8", "FLEX_START") == 0.854


@pytest.mark.asyncio
async def test_c3_create_instance_multizone_fallback_on_async_exhaustion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    sa_path = _generate_sa_json(tmp_path / "sa-create.json", project_id=TEST_PROJECT)
    monkeypatch.setenv("BMS_GCP_CREDENTIALS_PATH", str(sa_path))
    monkeypatch.setenv("BMS_GCP_DEFAULT_ZONES", "us-central1-b,us-central1-c")

    oauth_transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, json={"access_token": "ya29.create-test", "expires_in": 3600})
    )
    insert_zones: list[str] = []

    def _compute_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path.endswith("/instances"):
            zone = path.split("/zones/")[1].split("/")[0]
            insert_zones.append(zone)
            return httpx.Response(200, json={"name": f"op-{zone}", "status": "RUNNING"})
        if request.method == "POST" and path.endswith("/operations/op-us-central1-b/wait"):
            return httpx.Response(
                200,
                json={
                    "name": "op-us-central1-b",
                    "status": "DONE",
                    "httpErrorStatusCode": 404,
                    "error": {
                        "errors": [
                            {"code": "ZONE_RESOURCE_POOL_EXHAUSTED", "message": "Zone us-central1-b exhausted"}
                        ]
                    },
                },
            )
        if request.method == "POST" and path.endswith("/operations/op-us-central1-c/wait"):
            return httpx.Response(200, json={"name": "op-us-central1-c", "status": "DONE"})
        if request.method == "GET" and "/zones/us-central1-c/instances/bms-fallback-1" in path:
            return httpx.Response(
                200, json=_gce_instance_json(zone="us-central1-c", name="bms-fallback-1", gcp_id="2000000000002")
            )
        return httpx.Response(404, json={"error": {"message": f"unexpected {request.method} {path}"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_compute_handler)) as client:
        created = await gcp.create_instance(
            GcpCreateInstanceRequest(machine_type="g4-standard-48", zone="auto", name="bms-fallback-1", confirm=True),
            http_client=client,
            oauth_transport=oauth_transport,
            ssh_public_key=TEST_PUBKEY,
            poll_interval_seconds=0.0,
        )
    assert insert_zones == ["us-central1-b", "us-central1-c"]
    assert created.provider_instance_id == "us-central1-c:bms-fallback-1"
    assert created.zone == "us-central1-c"
    assert created.gcp_instance_id == "2000000000002"


# ---------------------------------------------------------------------------
# C4: Label Filter, Pagination Cap, Atomic Upsert, Host-Key Prune & Recreate Reset
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c4_aggregated_list_label_filter_pagination_and_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sa_path = _generate_sa_json(tmp_path / "sa-page.json", project_id=TEST_PROJECT)
    monkeypatch.setenv("BMS_GCP_CREDENTIALS_PATH", str(sa_path))
    oauth_transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, json={"access_token": "ya29.page-test", "expires_in": 3600})
    )

    def _paged_handler(request: httpx.Request) -> httpx.Response:
        token = request.url.params.get("pageToken")
        if token is None:
            return httpx.Response(
                200,
                json={
                    "nextPageToken": "page-2",
                    "items": {
                        "zones/us-central1-b": {
                            "instances": [
                                _gce_instance_json(zone="us-central1-b", name="bms-owned-1", labels={"bms-worker": "true"}),
                                _gce_instance_json(zone="us-central1-b", name="unowned-vm", labels={"env": "other"}),
                            ]
                        }
                    },
                },
            )
        assert token == "page-2"
        return httpx.Response(
            200,
            json={
                "items": {
                    "zones/us-central1-c": {
                        "instances": [
                            _gce_instance_json(zone="us-central1-c", name="bms-owned-2", gcp_id="1000000000002", labels={"bms-worker": "true"}),
                        ]
                    }
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_paged_handler)) as client:
        found = await gcp.list_owned_instances(http_client=client, oauth_transport=oauth_transport)
    assert [i.provider_instance_id for i in found] == ["us-central1-b:bms-owned-1", "us-central1-c:bms-owned-2"]

    # Exceeding MAX_AGGREGATED_LIST_PAGES fails closed (never accepts truncated inventory).
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"nextPageToken": "forever", "items": {}}))
    ) as client:
        with pytest.raises(gcp.GcpTransportError, match="refusing truncated inventory"):
            await gcp.list_owned_instances(http_client=client, oauth_transport=oauth_transport)


@pytest.mark.asyncio
async def test_c4_refresh_atomic_preserve_host_key_prune_recreate_reset_and_immediate_refresh(
    db_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    factory, _ = db_factory
    known_hosts = Path(tmp_path / "remote_known_hosts")
    old_ip_line = "203.0.113.42 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOldGcpKey1"
    other_ip_line = "203.0.113.88 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOtherKey2"
    known_hosts.write_text(f"{old_ip_line}\n{other_ip_line}\n", encoding="utf-8")

    # Seed an attached GCP worker with partition/setup/preload/managed_inventory.
    preserved_partition = {"max_vram_mb": 64000, "reserved_vram_mb": 4096, "max_concurrent_jobs": 2, "target_vram_fill": 0.9}
    async with factory() as session:
        session.add(
            _make_gcp_target(
                host="203.0.113.42",
                gcp_instance_id="1111111111111",
                partition=preserved_partition,
                extra_metadata={
                    "preload": {"operation_id": "op-keep", "phase": "source_download_ready"},
                    "managed_boot_id": "boot-old",
                    "managed_inventory": {"manifests": [{"x": 1}]},
                },
            )
        )
        await session.commit()

    # 1. Routine refresh preserves partition, setup, preload, active=True, and host_key_sha256.
    monkeypatch.setattr(
        gcp,
        "list_owned_inventory",
        lambda: asyncio.sleep(
            0,
            result=ExecutionTargetInventoryResponse(
                provider="gcp",
                available=True,
                credential_configured=True,
                message="ok",
                instances=[_discovered_gcp(host="203.0.113.42", gcp_instance_id="1111111111111")],
            ),
        ),
    )
    async with factory() as session:
        await targets.refresh_gcp_targets(session)
        row = await session.get(ExecutionTarget, "gcp:us-central1-b:bms-g4-1")
        assert row.active is True and row.state == "ready" and row.host_key_sha256 == "a" * 64
        assert row.provider_metadata["partition"] == preserved_partition
        assert row.provider_metadata["preload"]["operation_id"] == "op-keep"
        assert row.provider_metadata["setup"]["phase"] == "ready"

    # 2. IP change on idle VM prunes old host:22, clears attachment, sets active=False.
    monkeypatch.setattr(
        gcp,
        "list_owned_inventory",
        lambda: asyncio.sleep(
            0,
            result=ExecutionTargetInventoryResponse(
                provider="gcp",
                available=True,
                credential_configured=True,
                message="ok",
                instances=[_discovered_gcp(host="203.0.113.55", gcp_instance_id="1111111111111")],
            ),
        ),
    )
    async with factory() as session:
        await targets.refresh_gcp_targets(session)
        row = await session.get(ExecutionTarget, "gcp:us-central1-b:bms-g4-1")
        assert row.active is False and row.host == "203.0.113.55"
        assert "attachment" not in row.provider_metadata
        assert row.provider_metadata["partition"] == preserved_partition
    assert old_ip_line not in known_hosts.read_text(encoding="utf-8").splitlines()
    assert other_ip_line in known_hosts.read_text(encoding="utf-8").splitlines()

    # 3. Delete + Recreate with SAME {zone}:{name} AND even SAME IP ("203.0.113.55") but NEW gcp_instance_id!
    reused_ip_line = "203.0.113.55 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIReusedIpOldDiskKey"
    known_hosts.write_text(f"{reused_ip_line}\n{other_ip_line}\n", encoding="utf-8")
    monkeypatch.setattr(
        gcp,
        "list_owned_inventory",
        lambda: asyncio.sleep(
            0,
            result=ExecutionTargetInventoryResponse(
                provider="gcp",
                available=True,
                credential_configured=True,
                message="ok",
                instances=[_discovered_gcp(host="203.0.113.55", gcp_instance_id="2222222222222")],
            ),
        ),
    )
    async with factory() as session:
        await targets.refresh_gcp_targets(session)
        row = await session.get(ExecutionTarget, "gcp:us-central1-b:bms-g4-1")
        assert row.host_key_sha256 is None
        assert row.state == "discovered" and row.active is False
        assert row.provider_metadata["gcp"]["gcp_instance_id"] == "2222222222222"
        assert "attachment" not in row.provider_metadata
        assert "setup" not in row.provider_metadata
        assert "managed_boot_id" not in row.provider_metadata
        assert "managed_inventory" not in row.provider_metadata
        assert row.provider_metadata["partition"] == preserved_partition
    remaining = known_hosts.read_text(encoding="utf-8").splitlines()
    assert reused_ip_line not in remaining
    assert other_ip_line in remaining

    # 4. Absent/deleted target prunes its unowned host key.
    async with factory() as session:
        row = await session.get(ExecutionTarget, "gcp:us-central1-b:bms-g4-1")
        row.host_key_sha256 = "f" * 64
        await session.commit()
    known_hosts.write_text(f"{reused_ip_line}\n{other_ip_line}\n", encoding="utf-8")
    monkeypatch.setattr(
        gcp,
        "list_owned_inventory",
        lambda: asyncio.sleep(
            0,
            result=ExecutionTargetInventoryResponse(
                provider="gcp", available=True, credential_configured=True, message="empty", instances=[]
            ),
        ),
    )
    async with factory() as session:
        await targets.refresh_gcp_targets(session)
        row = await session.get(ExecutionTarget, "gcp:us-central1-b:bms-g4-1")
        assert row.state == "inactive" and row.active is False
        assert row.provider_metadata["inventory"]["present"] is False
    assert reused_ip_line not in known_hosts.read_text(encoding="utf-8").splitlines()
    assert other_ip_line in known_hosts.read_text(encoding="utf-8").splitlines()

    # 5. create_gcp_instance & start_gcp_instance immediately call refresh_gcp_targets.
    refresh_count = 0
    created_inst = _discovered_gcp(name="bms-g4-new", host="203.0.113.77", gcp_instance_id="3333333333333")
    monkeypatch.setattr(gcp, "create_instance", lambda _req: asyncio.sleep(0, result=created_inst))
    monkeypatch.setattr(gcp, "start_instance", lambda _iid: asyncio.sleep(0))

    async def _counting_inventory():
        nonlocal refresh_count
        refresh_count += 1
        return ExecutionTargetInventoryResponse(
            provider="gcp", available=True, credential_configured=True, message="ok", instances=[created_inst]
        )

    monkeypatch.setattr(gcp, "list_owned_inventory", _counting_inventory)
    async with factory() as session:
        created_resp = await targets.create_gcp_instance(session, GcpCreateInstanceRequest(confirm=True))
        assert created_resp.id == "gcp:us-central1-b:bms-g4-new"
        assert refresh_count == 1
        start_resp = await targets.start_gcp_instance(session, "us-central1-b:bms-g4-new", confirm=True)
        assert start_resp.requires_reattach is True
        assert refresh_count == 2


# ---------------------------------------------------------------------------
# C5: All 6 GCP HTTP Routes & 7-Step Atomic DB Fence
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c5_router_gcp_routes_and_atomic_stop_delete_fences(
    db_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    factory, _ = db_factory
    app = _make_app(factory)
    known_hosts = Path(tmp_path / "remote_known_hosts")

    # 1. GET /providers/gcp/config & POST /providers/gcp/refresh.
    mock_cfg = GcpProviderConfigStatus(
        configured=True,
        available=True,
        project=TEST_PROJECT,
        auth_mode="service_account",
        default_zones=["us-central1-b"],
        default_g2_zones=["us-central1-a"],
        ssh_user="bmsworker",
        image_uri=gcp.DEFAULT_IMAGE_URI,
        quotas=GcpQuotaSummary(quotas_available=True, gpus_all_regions=1),
        presets=gcp.list_machine_presets(),
        message="GCP Compute Engine configured",
    )
    monkeypatch.setattr(gcp, "get_provider_config", lambda: asyncio.sleep(0, result=mock_cfg))
    inst = _discovered_gcp(host="203.0.113.42", gcp_instance_id="9000000000001")
    monkeypatch.setattr(
        gcp,
        "list_owned_inventory",
        lambda: asyncio.sleep(
            0,
            result=ExecutionTargetInventoryResponse(
                provider="gcp", available=True, credential_configured=True, message="ok", instances=[inst]
            ),
        ),
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        cfg_resp = await client.get("/api/execution-targets/providers/gcp/config")
        assert cfg_resp.status_code == 200 and cfg_resp.json()["project"] == TEST_PROJECT

        ref_resp = await client.post("/api/execution-targets/providers/gcp/refresh")
        assert ref_resp.status_code == 200 and len(ref_resp.json()["instances"]) == 1

        # 2. Confirm gates (confirm=false -> HTTP 400; never calls provider API).
        monkeypatch.setattr(gcp, "create_instance", lambda _r: pytest.fail("must not create without confirm=true"))
        assert (await client.post("/api/execution-targets/providers/gcp/instances", json={"confirm": False})).status_code == 400
        assert (await client.post("/api/execution-targets/providers/gcp/instances", json={})).status_code == 400

        # Valid create -> 201 Created.
        monkeypatch.setattr(gcp, "create_instance", lambda _r: asyncio.sleep(0, result=inst))
        created = await client.post("/api/execution-targets/providers/gcp/instances", json={"confirm": True})
        assert created.status_code == 201 and created.json()["id"] == "gcp:us-central1-b:bms-g4-1"

        # Zone exhaustion maps to 503.
        async def _exhausted(_r):
            raise gcp.GcpZoneExhaustedError("GCP GPU capacity exhausted across attempted zone(s): us-central1-b")

        monkeypatch.setattr(gcp, "create_instance", _exhausted)
        assert (await client.post("/api/execution-targets/providers/gcp/instances", json={"confirm": True})).status_code == 503

        # 3. Start: confirm=false -> 400, bad instance_id -> 400, confirm=true -> 200 with requires_reattach=True & pruned old key.
        assert (await client.post("/api/execution-targets/providers/gcp/instances/us-central1-b:bms-g4-1/start", json={"confirm": False})).status_code == 400
        assert (await client.post("/api/execution-targets/providers/gcp/instances/bad-id/start", json={"confirm": True})).status_code == 400

        start_old_line = "203.0.113.42 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIStartOldIp"
        known_hosts.write_text(f"{start_old_line}\n", encoding="utf-8")
        started_inst = _discovered_gcp(host="203.0.113.91", gcp_instance_id="9000000000001")
        monkeypatch.setattr(gcp, "start_instance", lambda _iid: asyncio.sleep(0))
        monkeypatch.setattr(
            gcp,
            "list_owned_inventory",
            lambda: asyncio.sleep(
                0,
                result=ExecutionTargetInventoryResponse(
                    provider="gcp", available=True, credential_configured=True, message="ok", instances=[started_inst]
                ),
            ),
        )
        start_resp = await client.post("/api/execution-targets/providers/gcp/instances/us-central1-b:bms-g4-1/start", json={"confirm": True})
        assert start_resp.status_code == 200
        assert start_resp.json()["action"] == "start"
        assert start_resp.json()["requires_reattach"] is True
        assert start_old_line not in known_hosts.read_text(encoding="utf-8").splitlines()
        async with factory() as session:
            row = await session.get(ExecutionTarget, "gcp:us-central1-b:bms-g4-1")
            assert row.active is False and row.host == "203.0.113.91"

        # 4. Stop & Delete: 7-step atomic fence tests!
        for action in ("stop", "delete"):
            tid = f"gcp:us-central1-b:bms-{action}-1"
            iid = f"us-central1-b:bms-{action}-1"
            async with factory() as session:
                session.add(_make_gcp_target(name=f"bms-{action}-1", host="203.0.113.60"))
                await session.commit()

            # confirm=false -> 400; invalid id -> 400.
            assert (await client.post(f"/api/execution-targets/providers/gcp/instances/{iid}/{action}", json={"confirm": False})).status_code == 400
            assert (await client.post(f"/api/execution-targets/providers/gcp/instances/not-valid/{action}", json={"confirm": True})).status_code == 400

            # Active nonterminal job -> 409 (even with force=true).
            async with factory() as session:
                session.add(_make_job(f"job-run-{action}", target_id=tid, status="running", remote_state="running"))
                await session.commit()
            assert (await client.post(f"/api/execution-targets/providers/gcp/instances/{iid}/{action}", json={"confirm": True, "force": True})).status_code == 409

            # Cancelled job with unreleased shared VRAM claim -> 409.
            async with factory() as session:
                j = await session.get(Job, f"job-run-{action}")
                j.status = j.queue_status = "cancelled"
                j.remote_state = "cancelled"
                j.provenance = {
                    "remote_execution_assignment": {
                        "policy": "vram_packing",
                        "lease_id": f"lease-{action}",
                        "execution_target_id": tid,
                        "root_job_id": j.id,
                    }
                }
                await session.commit()
            assert (await client.post(f"/api/execution-targets/providers/gcp/instances/{iid}/{action}", json={"confirm": True, "force": True})).status_code == 409

            # remote_state == "returning" -> ALWAYS 409 even with force=true!
            async with factory() as session:
                j = await session.get(Job, f"job-run-{action}")
                j.status = j.queue_status = "running"
                j.awaiting_stage = "remote_results"
                j.remote_state = "returning"
                j.provenance = {}
                await session.commit()
            assert (await client.post(f"/api/execution-targets/providers/gcp/instances/{iid}/{action}", json={"confirm": True, "force": True})).status_code == 409

            # Unpulled remote results ("results_available") -> 409 when force=false, 200 when force=true!
            async with factory() as session:
                j = await session.get(Job, f"job-run-{action}")
                j.remote_state = "results_available"
                await session.commit()
            assert (await client.post(f"/api/execution-targets/providers/gcp/instances/{iid}/{action}", json={"confirm": True, "force": False})).status_code == 409

            # Verify DB deactivation + known_hosts prune happen BEFORE GCE mutation!
            target_line = "203.0.113.60 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFenceCheckKey"
            known_hosts.write_text(f"{target_line}\n", encoding="utf-8")
            observed_before_gce: dict[str, Any] = {}

            async def _checked_gce_mutate(called_iid: str, _tid=tid, _line=target_line):
                async with factory() as check_s:
                    r = await check_s.get(ExecutionTarget, _tid)
                    observed_before_gce["active"] = r.active
                    observed_before_gce["state"] = r.state
                    observed_before_gce["has_attachment"] = "attachment" in (r.provider_metadata or {})
                observed_before_gce["key_present"] = _line in known_hosts.read_text(encoding="utf-8").splitlines()
                observed_before_gce["iid"] = called_iid

            monkeypatch.setattr(gcp, f"{action}_instance", _checked_gce_mutate)
            ok = await client.post(f"/api/execution-targets/providers/gcp/instances/{iid}/{action}", json={"confirm": True, "force": True})
            assert ok.status_code == 200, ok.text
            assert ok.json()["action"] == action and ok.json()["ok"] is True
            assert observed_before_gce == {
                "active": False,
                "state": "inactive",
                "has_attachment": False,
                "key_present": False,
                "iid": iid,
            }


# ---------------------------------------------------------------------------
# C6: Pre-Keyscan Wait, Early-Boot SSH Retry & Host Runtime Prep (AppArmor/Apptainer)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c6_capture_host_key_retry_early_boot_ssh_retry_and_host_runtime_prep(
    db_factory, monkeypatch: pytest.MonkeyPatch
):
    factory, _ = db_factory
    adapter = providers.GcpProviderAdapter()
    conn = transport.RemoteConnection(
        target_id="gcp:us-central1-b:bms-g4-boot",
        host="203.0.113.70",
        port=22,
        username="bmsworker",
        remote_root="/opt/biomodstack",
        provider="gcp",
    )

    # 1. capture_host_key retries ONLY RemoteHostKeyUnavailable within bounded budget.
    clock = [0.0]
    sleeps: list[float] = []
    attempts = 0

    async def _fake_sleep(delay: float):
        sleeps.append(delay)
        clock[0] += delay

    async def _flaky_keyscan(_conn):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise transport.RemoteHostKeyUnavailable("Unable to read the remote SSH host key")
        return "203.0.113.70 ssh-ed25519 AAAAC3BootKey", "d" * 64

    monkeypatch.setattr(providers, "capture_target_host_key", _flaky_keyscan)
    line, fp = await adapter.capture_host_key(
        conn, timeout_seconds=10.0, poll_interval_seconds=2.0, sleep_fn=_fake_sleep, monotonic_fn=lambda: clock[0]
    )
    assert attempts == 3 and sleeps == [2.0, 2.0] and fp == "d" * 64 and "203.0.113.70" in line

    # Host-key format/mismatch error MUST NOT retry!
    mismatch_attempts = 0

    async def _bad_keyscan(_conn):
        nonlocal mismatch_attempts
        mismatch_attempts += 1
        raise transport.RemoteTransportError("Remote SSH host key changed")

    monkeypatch.setattr(providers, "capture_target_host_key", _bad_keyscan)
    with pytest.raises(transport.RemoteTransportError, match="host key changed"):
        await adapter.capture_host_key(
            conn, timeout_seconds=10.0, poll_interval_seconds=2.0, sleep_fn=_fake_sleep, monotonic_fn=lambda: clock[0]
        )
    assert mismatch_attempts == 1

    # 2. prepare_host_runtime script checks sudo, root, nvidia-smi, Ubuntu 24.04 AppArmor userns, uidmap/fuse3/squashfuse.
    captured_scripts: list[bytes] = []

    async def _ok_runner(_conn, argv, *, input_bytes=None, timeout=120):
        assert argv == ["sh", "-s", "--", "/opt/biomodstack"]
        assert timeout == 120
        assert input_bytes is not None
        captured_scripts.append(input_bytes)
        return SimpleNamespace(stdout="BMS_GCP_HOST_READY\n")

    await adapter.prepare_host_runtime(conn, runner=_ok_runner)
    assert len(captured_scripts) == 1
    script_text = captured_scripts[0].decode("utf-8")
    assert subprocess.run(["sh", "-n"], input=captured_scripts[0], capture_output=True).returncode == 0
    assert "sudo -n true" in script_text
    assert "nvidia-smi" in script_text
    assert "/proc/sys/kernel/apparmor_restrict_unprivileged_userns" in script_text
    assert "/etc/sysctl.d/60-bms-apptainer-userns.conf" in script_text
    assert "sysctl -w kernel.apparmor_restrict_unprivileged_userns=0" in script_text
    assert "newuidmap" in script_text and "uidmap" in script_text
    assert "squashfuse" in script_text and "fuse3" in script_text
    assert "BMS_GCP_HOST_READY" in script_text

    # Missing BMS_GCP_HOST_READY fails clearly.
    with pytest.raises(transport.RemoteTransportError, match="GCP host runtime preparation failed"):
        await adapter.prepare_host_runtime(
            conn, runner=lambda *_a, **_k: asyncio.sleep(0, result=SimpleNamespace(stdout=""))
        )

    # 3. finish_activation early-boot SSH retry loop retries transient RemoteConnectionError, NEVER retries host-key mismatch,
    #    and surfaces safe GCP_HOST_PREP_ERRORS messages!
    now_iso = datetime.utcnow().isoformat()
    tid = "gcp:us-central1-b:bms-g4-boot"
    async with factory() as session:
        session.add(
            _make_gcp_target(
                name="bms-g4-boot",
                host="203.0.113.70",
                state="probing",
                active=False,
                host_key_sha256=None,
                extra_metadata={"setup": {"phase": "checking", "message": "checking", "started_at": now_iso, "updated_at": now_iso}},
            )
        )
        await session.commit()

    boot_clock = [0.0]
    boot_sleeps: list[float] = []

    async def _boot_sleep(delay: float):
        boot_sleeps.append(delay)
        boot_clock[0] += delay

    monkeypatch.setattr(targets, "_ssh_ready_sleep", _boot_sleep)
    monkeypatch.setattr(targets, "_ssh_ready_monotonic", lambda: boot_clock[0])
    monkeypatch.setattr(
        providers,
        "capture_target_host_key",
        lambda _c: asyncio.sleep(0, result=("203.0.113.70 ssh-ed25519 AAAAC3BootKey", "d" * 64)),
    )
    monkeypatch.setattr(targets, "persist_host_key", lambda *_a: asyncio.sleep(0))

    attach_attempts = 0

    async def _early_boot_run_remote(_conn, command, **kwargs):
        nonlocal attach_attempts
        script_in = kwargs.get("input_bytes") or b""
        if command[:3] == ["sh", "-s", "--"] and b"BMS_ATTACHED" in script_in:
            attach_attempts += 1
            if attach_attempts < 3:
                raise transport.RemoteConnectionError("Remote SSH connection or authentication failed")
            return SimpleNamespace(stdout="BMS_ATTACHED\nBMS_TELEMETRY\n")
        if command[:3] == ["sh", "-s", "--"] and b"BMS_GCP_HOST_READY" in script_in:
            raise transport.RemoteTransportError(
                "GCP host runtime preparation failed: NVIDIA GPU driver (nvidia-smi) unavailable"
            )
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(targets, "run_remote", _early_boot_run_remote)

    async with factory() as session:
        with pytest.raises(
            targets.ExecutionTargetError,
            match="GCP host runtime preparation failed: NVIDIA GPU driver \\(nvidia-smi\\) unavailable",
        ):
            await targets.finish_activation(session, tid)
    assert attach_attempts == 3
    assert boot_sleeps == [2.0, 2.0]

    # Host-key mismatch during root check NEVER retries.
    async with factory() as session:
        row = await session.get(ExecutionTarget, tid)
        row.state = "probing"
        row.active = False
        row.host_key_sha256 = None
        row.provider_metadata = {
            **row.provider_metadata,
            "setup": {"phase": "checking", "message": "checking", "started_at": now_iso, "updated_at": now_iso},
        }
        await session.commit()

    mismatch_calls = 0

    async def _host_key_mismatch_run_remote(_conn, _command, **_kwargs):
        nonlocal mismatch_calls
        mismatch_calls += 1
        raise transport.RemoteTransportError("Remote SSH host key changed")

    monkeypatch.setattr(targets, "run_remote", _host_key_mismatch_run_remote)
    async with factory() as session:
        with pytest.raises(targets.ExecutionTargetError, match="Remote SSH host key changed"):
            await targets.finish_activation(session, tid)
    assert mismatch_calls == 1


# ---------------------------------------------------------------------------
# C7: Multi-Region Sweep, Worker Roles, Intended Packs, Local SSDs & Quotas
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c7_multiregion_sweep_validation_and_preset_catalog(
    db_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    factory, _ = db_factory
    app = _make_app(factory)

    # 1. Request contract validates GCP_REGION_PATTERN, deduplicates preserving order, and enforces zone in regions.
    dedup_req = GcpCreateInstanceRequest(
        zone="auto",
        regions=["us-south1", "us-east5", "us-south1"],
        confirm=True,
    )
    assert dedup_req.regions == ["us-south1", "us-east5"]

    for bad_regions in (["us-central1-b"], ["US-SOUTH1"], ["bad_region"], [""]):
        with pytest.raises(ValueError):
            GcpCreateInstanceRequest(zone="auto", regions=bad_regions, confirm=True)

    with pytest.raises(ValueError, match="not in requested regions"):
        GcpCreateInstanceRequest(
            zone="us-central1-b",
            regions=["us-south1", "us-east5"],
            confirm=True,
        )

    valid_pinned = GcpCreateInstanceRequest(
        zone="us-south1-a",
        regions=["us-south1", "us-east5"],
        confirm=True,
    )
    assert valid_pinned.zone == "us-south1-a" and valid_pinned.regions == ["us-south1", "us-east5"]

    # 2. candidate_zones_for_machine multi-region filtering & G2 rejection.
    assert gcp.candidate_zones_for_machine(
        "g4-standard-48",
        default_zones=("us-central1-b",),
        regions=["us-south1", "us-east5"],
    ) == ["us-south1-a", "us-south1-b", "us-east5-a", "us-east5-b", "us-east5-c"]

    assert gcp.candidate_zones_for_machine(
        "g2-standard-8",
        regions=["us-east4", "us-west1"],
    ) == ["us-east4-a", "us-east4-c", "us-west1-a", "us-west1-b"]

    with pytest.raises(ValueError, match="support machine type g2-standard-8"):
        gcp.candidate_zones_for_machine("g2-standard-8", regions=["us-south1"])

    # 3. list_machine_presets exposes all verified US zones (defaults first, fractional G4 keeps us-central1-b first) & max_local_ssds.
    presets = {
        p.machine_type: p
        for p in gcp.list_machine_presets(
            default_zones=("us-east5-a", "us-central1-c"),
            default_g2_zones=("us-west1-a",),
        )
    }
    assert presets["g4-standard-48"].candidate_zones[:2] == ["us-east5-a", "us-central1-c"]
    assert len(presets["g4-standard-48"].candidate_zones) == len(gcp.ALL_US_G4_ZONES)
    assert set(presets["g4-standard-48"].candidate_zones) == set(gcp.ALL_US_G4_ZONES)
    assert presets["g4-standard-24"].candidate_zones[0] == "us-central1-b"
    assert presets["g4-standard-12"].candidate_zones[0] == "us-central1-b"
    assert presets["g2-standard-8"].candidate_zones[0] == "us-west1-a"
    assert len(presets["g2-standard-8"].candidate_zones) == len(gcp.ALL_US_G2_ZONES)
    assert set(presets["g2-standard-8"].candidate_zones) == set(gcp.ALL_US_G2_ZONES)
    assert {k: v.max_local_ssds for k, v in presets.items()} == {
        "g4-standard-48": 4,
        "g4-standard-24": 2,
        "g4-standard-12": 1,
        "g4-standard-96": 8,
        "g2-standard-8": 1,
        "g2-standard-12": 1,
    }

    # 4. Live-mocked create_instance sweeps ONLY us-south1-a/b then us-east5-a/b/c (never default us-central1-*).
    sa_path = _generate_sa_json(tmp_path / "sa-multiregion.json", project_id=TEST_PROJECT)
    monkeypatch.setenv("BMS_GCP_CREDENTIALS_PATH", str(sa_path))
    monkeypatch.setenv("BMS_GCP_DEFAULT_ZONES", "us-central1-b,us-central1-c")
    oauth_transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, json={"access_token": "ya29.mr-test", "expires_in": 3600})
    )
    attempted_insert_zones: list[str] = []

    def _mr_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path.endswith("/instances"):
            zone = path.split("/zones/")[1].split("/")[0]
            attempted_insert_zones.append(zone)
            if zone != "us-east5-c":
                return httpx.Response(
                    404,
                    json={
                        "error": {
                            "message": f"Zone {zone} resource pool exhausted",
                            "errors": [{"reason": "ZONE_RESOURCE_POOL_EXHAUSTED"}],
                        }
                    },
                )
            return httpx.Response(200, json={"name": f"op-{zone}", "status": "DONE"})
        if request.method == "GET" and "/zones/us-east5-c/instances/bms-mr-1" in path:
            return httpx.Response(
                200,
                json=_gce_instance_json(zone="us-east5-c", name="bms-mr-1", gcp_id="5000000000001"),
            )
        return httpx.Response(404, json={"error": {"message": f"unexpected {request.method} {path}"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_mr_handler)) as client:
        created = await gcp.create_instance(
            GcpCreateInstanceRequest(
                machine_type="g4-standard-48",
                zone="auto",
                regions=["us-south1", "us-east5"],
                name="bms-mr-1",
                confirm=True,
            ),
            http_client=client,
            oauth_transport=oauth_transport,
            ssh_public_key=TEST_PUBKEY,
            poll_interval_seconds=0.0,
        )
    assert attempted_insert_zones == [
        "us-south1-a",
        "us-south1-b",
        "us-east5-a",
        "us-east5-b",
        "us-east5-c",
    ]
    assert created.zone == "us-east5-c"
    assert created.provider_instance_id == "us-east5-c:bms-mr-1"

    # Unsupported G2 region raises ValueError without calling Compute API.
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: pytest.fail("must not call GCE API for unsupported region"))
    ) as client:
        with pytest.raises(ValueError, match="support machine type g2-standard-8"):
            await gcp.create_instance(
                GcpCreateInstanceRequest(
                    machine_type="g2-standard-8",
                    zone="auto",
                    regions=["us-south1"],
                    confirm=True,
                ),
                http_client=client,
                oauth_transport=oauth_transport,
                ssh_public_key=TEST_PUBKEY,
            )

    # HTTP route surfaces ValueError for unsupported region as 400 and zone/region mismatch as 422.
    monkeypatch.setattr(gcp, "resolve_controller_ssh_public_key", lambda: TEST_PUBKEY)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http_client:
        resp_bad_region = await http_client.post(
            "/api/execution-targets/providers/gcp/instances",
            json={"machine_type": "g2-standard-8", "zone": "auto", "regions": ["us-south1"], "confirm": True},
        )
        assert resp_bad_region.status_code == 400
        resp_mismatch = await http_client.post(
            "/api/execution-targets/providers/gcp/instances",
            json={"machine_type": "g4-standard-48", "zone": "us-central1-b", "regions": ["us-south1"], "confirm": True},
        )
        assert resp_mismatch.status_code == 422


@pytest.mark.asyncio
async def test_c7_msa_server_role_and_local_ssd_payload_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # 1. Exact per-machine Local SSD limits across G4 and G2 shapes.
    expected_limits = {
        "g4-standard-6": 0,
        "g4-standard-12": 1,
        "g4-standard-24": 2,
        "g4-standard-48": 4,
        "g4-standard-96": 8,
        "g4-standard-192": 16,
        "g4-standard-384": 32,
        "g2-standard-4": 0,
        "g2-standard-8": 1,
        "g2-standard-12": 1,
        "g2-standard-16": 1,
        "g2-standard-24": 2,
        "g2-standard-32": 2,
        "g2-standard-48": 4,
        "g2-standard-96": 8,
        "n2-standard-16": 0,
    }
    for mtype, limit in expected_limits.items():
        assert gcp.max_local_ssds_for_machine(mtype) == limit

    # 2. role="msa_server" + local_ssd_count=4 on g4-standard-48 with termination_action="STOP".
    msa_req = GcpCreateInstanceRequest(
        machine_type="g4-standard-48",
        provisioning_model="SPOT",
        termination_action="STOP",
        zone="us-central1-b",
        role="msa_server",
        local_ssd_count=4,
        confirm=True,
    )
    msa_body = gcp.build_insert_payload(
        msa_req,
        zone="us-central1-b",
        instance_name="bms-msa-1",
        ssh_user="bmsworker",
        ssh_public_key=TEST_PUBKEY,
        image_uri=gcp.DEFAULT_IMAGE_URI,
    )
    assert msa_body["labels"] == {
        "bms-worker": "true",
        "bms-role": "msa-server",
        "bms-msa-profile": "full",
    }
    msa_meta = {item["key"]: item["value"] for item in msa_body["metadata"]["items"]}
    assert msa_meta["bms-msa-profile"] == "full"
    assert msa_meta["bms-msa-use-env"] == "true"
    assert msa_meta["hf-bucket"] == "Professionalcatlover/colabfold-gpu-dbs"

    # 2b. role="msa_server" + msa_server_profile="fast" (half-card g4-standard-24, no EnvDB)
    fast_msa_req = GcpCreateInstanceRequest(
        machine_type="g4-standard-24",
        provisioning_model="SPOT",
        termination_action="DELETE",
        zone="us-central1-b",
        role="msa_server",
        msa_server_profile="fast",
        local_ssd_count=2,
        confirm=True,
    )
    fast_body = gcp.build_insert_payload(
        fast_msa_req,
        zone="us-central1-b",
        instance_name="bms-msa-fast",
        ssh_user="bmsworker",
        ssh_public_key=TEST_PUBKEY,
        image_uri=gcp.DEFAULT_IMAGE_URI,
    )
    assert fast_body["labels"] == {
        "bms-worker": "true",
        "bms-role": "msa-server",
        "bms-msa-profile": "fast",
    }
    fast_meta = {item["key"]: item["value"] for item in fast_body["metadata"]["items"]}
    assert fast_meta["bms-msa-profile"] == "fast"
    assert fast_meta["bms-msa-use-env"] == "false"

    # 2c. Rejects msa_server_profile when role="compute_worker"
    with pytest.raises(ValueError, match="msa_server_profile"):
        GcpCreateInstanceRequest(
            machine_type="g4-standard-48",
            role="compute_worker",
            msa_server_profile="fast",
            confirm=True,
        )

    # 2d. Normalizing an MSA server instance extracts msa_server_profile & msa_use_env
    norm_fast = gcp._normalize_instance(
        {
            "id": "99001122",
            "name": "bms-msa-fast",
            "zone": "projects/p/zones/us-central1-b",
            "machineType": "projects/p/zones/us-central1-b/machineTypes/g4-standard-24",
            "status": "RUNNING",
            "labels": {"bms-worker": "true", "bms-role": "msa-server", "bms-msa-profile": "fast"},
            "scheduling": {"provisioningModel": "SPOT"},
            "networkInterfaces": [{"accessConfigs": [{"natIP": "34.1.2.3"}]}],
            "disks": [{"boot": True, "diskSizeGb": "200"}, {"type": "SCRATCH"}, {"type": "SCRATCH"}],
        },
        ssh_user="bmsworker",
    )
    assert norm_fast.worker_role == "msa_server"
    assert norm_fast.msa_server_profile == "fast"
    assert norm_fast.msa_use_env is False
    assert len(msa_body["disks"]) == 5
    assert msa_body["disks"][0]["type"] == "PERSISTENT" and msa_body["disks"][0]["boot"] is True
    expected_ssd = {
        "type": "SCRATCH",
        "autoDelete": True,
        "interface": "NVME",
        "initializeParams": {"diskType": "zones/us-central1-b/diskTypes/local-ssd"},
    }
    assert msa_body["disks"][1:] == [expected_ssd] * 4
    assert msa_body["scheduling"]["instanceTerminationAction"] == "STOP"
    assert msa_body["scheduling"]["onInstanceStopAction"] == {"discardLocalSsd": True}

    # FLEX_START + STOP + local_ssd_count>0 also includes onInstanceStopAction.discardLocalSsd=True.
    flex_stop_body = gcp.build_insert_payload(
        GcpCreateInstanceRequest(
            machine_type="g4-standard-48",
            provisioning_model="FLEX_START",
            termination_action="STOP",
            zone="us-central1-b",
            local_ssd_count=2,
            confirm=True,
        ),
        zone="us-central1-b",
        instance_name="bms-msa-flex",
        ssh_user="bmsworker",
        ssh_public_key=TEST_PUBKEY,
        image_uri=gcp.DEFAULT_IMAGE_URI,
    )
    assert flex_stop_body["scheduling"]["onInstanceStopAction"] == {"discardLocalSsd": True}

    # DELETE termination or local_ssd_count=0 omits onInstanceStopAction.
    del_body = gcp.build_insert_payload(
        GcpCreateInstanceRequest(
            machine_type="g4-standard-48",
            provisioning_model="SPOT",
            termination_action="DELETE",
            local_ssd_count=4,
            confirm=True,
        ),
        zone="us-central1-b",
        instance_name="bms-msa-del",
        ssh_user="bmsworker",
        ssh_public_key=TEST_PUBKEY,
        image_uri=gcp.DEFAULT_IMAGE_URI,
    )
    assert "onInstanceStopAction" not in del_body["scheduling"]

    no_ssd_stop_body = gcp.build_insert_payload(
        GcpCreateInstanceRequest(
            machine_type="g4-standard-48",
            provisioning_model="SPOT",
            termination_action="STOP",
            local_ssd_count=0,
            confirm=True,
        ),
        zone="us-central1-b",
        instance_name="bms-nossd-stop",
        ssh_user="bmsworker",
        ssh_public_key=TEST_PUBKEY,
        image_uri=gcp.DEFAULT_IMAGE_URI,
    )
    assert "onInstanceStopAction" not in no_ssd_stop_body["scheduling"]

    # 3. Rejects local_ssd_count exceeding machine limit in BOTH build_insert_payload and create_instance.
    over_48 = GcpCreateInstanceRequest(machine_type="g4-standard-48", local_ssd_count=5, confirm=True)
    with pytest.raises(ValueError, match="exceeds maximum 4"):
        gcp.build_insert_payload(
            over_48,
            zone="us-central1-b",
            instance_name="bms-bad-ssd1",
            ssh_user="bmsworker",
            ssh_public_key=TEST_PUBKEY,
            image_uri=gcp.DEFAULT_IMAGE_URI,
        )
    with pytest.raises(ValueError, match="exceeds maximum 4"):
        await gcp.create_instance(over_48, ssh_public_key=TEST_PUBKEY)

    over_6 = GcpCreateInstanceRequest(machine_type="g4-standard-6", local_ssd_count=1, confirm=True)
    with pytest.raises(ValueError, match="exceeds maximum 0"):
        gcp.build_insert_payload(
            over_6,
            zone="us-central1-b",
            instance_name="bms-bad-ssd2",
            ssh_user="bmsworker",
            ssh_public_key=TEST_PUBKEY,
            image_uri=gcp.DEFAULT_IMAGE_URI,
        )
    with pytest.raises(ValueError, match="exceeds maximum 0"):
        await gcp.create_instance(over_6, ssh_public_key=TEST_PUBKEY)

    # 4. Normalize MSA server GCE instance JSON back onto DiscoveredExecutionTarget.
    normalized = gcp._normalize_instance(
        _gce_instance_json(
            name="bms-msa-1",
            labels={"bms-worker": "true", "bms-role": "msa-server"},
            extra_disks=[
                {"type": "SCRATCH", "interface": "NVME", "deviceName": f"local-ssd-{i}", "diskSizeGb": "375"}
                for i in range(4)
            ],
        ),
        ssh_user="bmsworker",
    )
    assert normalized.worker_role == "msa_server"
    assert normalized.intended_packs is None
    assert normalized.local_ssd_count == 4


@pytest.mark.asyncio
async def test_c7_compute_worker_workflow_packs_normalization_and_sqlite_projection(
    db_factory, monkeypatch: pytest.MonkeyPatch
):
    factory, _ = db_factory
    app = _make_app(factory)

    # 1. Deduplication of workflow_packs + compute_worker label & metadata emission.
    req = GcpCreateInstanceRequest(
        machine_type="g4-standard-48",
        role="compute_worker",
        workflow_packs=["structure_prediction", "de_novo_design", "structure_prediction"],
        local_ssd_count=2,
        confirm=True,
    )
    assert req.workflow_packs == ["structure_prediction", "de_novo_design"]

    body = gcp.build_insert_payload(
        req,
        zone="us-central1-b",
        instance_name="bms-cw-1",
        ssh_user="bmsworker",
        ssh_public_key=TEST_PUBKEY,
        image_uri=gcp.DEFAULT_IMAGE_URI,
    )
    assert body["labels"] == {"bms-worker": "true", "bms-role": "compute-worker"}
    meta_map = {item["key"]: item["value"] for item in body["metadata"]["items"]}
    assert meta_map["bms-intended-packs"] == "structure_prediction,de_novo_design"

    # 2. Normalization filters valid pack IDs & counts SCRATCH + local-ssd source/diskType disks.
    raw_instance = _gce_instance_json(
        zone="us-central1-b",
        name="bms-cw-1",
        gcp_id="6000000000001",
        labels={"bms-worker": "true", "bms-role": "compute-worker"},
        metadata_items=[
            {"key": "bms-intended-packs", "value": "structure_prediction, bogus_pack, de_novo_design, structure_prediction"},
        ],
        extra_disks=[
            {"type": "SCRATCH", "interface": "NVME"},
            {"diskType": "zones/us-central1-b/diskTypes/local-ssd"},
        ],
    )
    discovered = gcp._normalize_instance(raw_instance, ssh_user="bmsworker")
    assert discovered.worker_role == "compute_worker"
    assert discovered.intended_packs == ["structure_prediction", "de_novo_design"]
    assert discovered.local_ssd_count == 2

    # 3. Persisted via refresh_gcp_targets and projected via SQLite status_query & GET /api/execution-targets.
    monkeypatch.setattr(
        gcp,
        "list_owned_inventory",
        lambda: asyncio.sleep(
            0,
            result=ExecutionTargetInventoryResponse(
                provider="gcp",
                available=True,
                credential_configured=True,
                message="ok",
                instances=[discovered],
            ),
        ),
    )
    async with factory() as session:
        await targets.refresh_gcp_targets(session)

    def _forbid_full_load(*_args, **_kwargs):
        pytest.fail("status_query loaded full ExecutionTarget ORM row")

    event.listen(ExecutionTarget, "load", _forbid_full_load)
    try:
        async with factory() as session:
            for include_obs in (True, False):
                rows = (
                    await session.execute(
                        targets.status_query(include_observations=include_obs).where(
                            ExecutionTarget.id == "gcp:us-central1-b:bms-cw-1"
                        )
                    )
                ).mappings().all()
                assert len(rows) == 1
                projected = targets._status_row(rows[0])
                assert projected.provider_metadata["gcp"]["worker_role"] == "compute_worker"
                assert projected.provider_metadata["gcp"]["intended_packs"] == [
                    "structure_prediction",
                    "de_novo_design",
                ]
                assert projected.provider_metadata["gcp"]["local_ssd_count"] == 2
                resp = targets._target_response(projected)
                assert resp.capabilities["worker_role"] == "compute_worker"
                assert resp.capabilities["intended_packs"] == ["structure_prediction", "de_novo_design"]
                assert resp.capabilities["local_ssd_count"] == 2

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http_client:
            list_resp = await http_client.get("/api/execution-targets")
            assert list_resp.status_code == 200
            items = [it for it in list_resp.json() if it["id"] == "gcp:us-central1-b:bms-cw-1"]
            assert len(items) == 1
            caps = items[0]["capabilities"]
            assert caps["worker_role"] == "compute_worker"
            assert caps["intended_packs"] == ["structure_prediction", "de_novo_design"]
            assert caps["local_ssd_count"] == 2
    finally:
        event.remove(ExecutionTarget, "load", _forbid_full_load)

    # 4. Recreating the VM with a new gcp_instance_id and msa_server role (no packs) clears stale intended_packs.
    recreated = gcp._normalize_instance(
        _gce_instance_json(
            zone="us-central1-b",
            name="bms-cw-1",
            gcp_id="6000000000002",
            labels={"bms-worker": "true", "bms-role": "msa-server"},
            extra_disks=[{"type": "SCRATCH", "interface": "NVME"} for _ in range(4)],
        ),
        ssh_user="bmsworker",
    )
    monkeypatch.setattr(
        gcp,
        "list_owned_inventory",
        lambda: asyncio.sleep(
            0,
            result=ExecutionTargetInventoryResponse(
                provider="gcp",
                available=True,
                credential_configured=True,
                message="ok",
                instances=[recreated],
            ),
        ),
    )
    async with factory() as session:
        await targets.refresh_gcp_targets(session)
        status_resp = await targets.target_status(session, "gcp:us-central1-b:bms-cw-1")
        assert status_resp.capabilities["worker_role"] == "msa_server"
        assert "intended_packs" not in status_resp.capabilities
        assert status_resp.capabilities["local_ssd_count"] == 4


@pytest.mark.asyncio
async def test_c7_cloud_quotas_local_ssd_and_all_us_regions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    sa_path = _generate_sa_json(tmp_path / "sa-ssd-quotas.json", project_id=TEST_PROJECT)
    monkeypatch.setenv("BMS_GCP_CREDENTIALS_PATH", str(sa_path))
    oauth_transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, json={"access_token": "ya29.ssd-quota-test", "expires_in": 3600})
    )

    expected_g4_regions = [
        "us-central1",
        "us-south1",
        "us-east5",
        "us-east1",
        "us-east4",
        "us-west1",
        "us-west3",
        "us-west4",
    ]
    expected_g2_regions = [
        "us-central1",
        "us-east1",
        "us-east4",
        "us-west1",
        "us-west4",
    ]

    requested_qids: list[str] = []

    def _quota_handler(request: httpx.Request) -> httpx.Response:
        qid = request.url.path.rsplit("/", 1)[-1]
        requested_qids.append(qid)
        if qid == "GPUS-ALL-REGIONS-per-project":
            return httpx.Response(200, json={"dimensionsInfos": [{"dimensions": {}, "details": {"value": "4"}}]})
        if qid == "PREEMPTIBLE-NVIDIA-RTX-PRO-6000-GPUS-per-project-region":
            return httpx.Response(
                200,
                json={
                    "dimensionsInfos": [
                        {"dimensions": {}, "applicableLocations": ["global"], "details": {"value": "2"}},
                        {"dimensions": {"region": "us-west4"}, "details": {"value": "8"}},
                    ]
                },
            )
        if qid == "GPUS-PER-GPU-FAMILY-per-project-region":
            return httpx.Response(
                200,
                json={
                    "dimensionsInfos": [
                        {"dimensions": {"gpu_family": "NVIDIA_RTX_PRO_6000", "region": "us-west1"}, "details": {"value": "1"}},
                        {"dimensions": {"gpu_family": "NVIDIA_L4"}, "applicableLocations": ["global"], "details": {"value": "2"}},
                    ]
                },
            )
        if qid == "NVIDIA-L4-GPUS-per-project-region":
            return httpx.Response(200, json={"dimensionsInfos": []})
        if qid == "PREEMPTIBLE-NVIDIA-L4-GPUS-per-project-region":
            return httpx.Response(
                200,
                json={"dimensionsInfos": [{"dimensions": {"region": "us-east4"}, "details": {"value": "4"}}]},
            )
        if qid == "HDB-TOTAL-GB-per-project-region":
            return httpx.Response(
                200,
                json={"dimensionsInfos": [{"dimensions": {}, "applicableLocations": ["global"], "details": {"value": "4096"}}]},
            )
        if qid == "LOCAL-SSD-TOTAL-GB-PER-VM-FAMILY-per-project-region":
            return httpx.Response(
                200,
                json={
                    "dimensionsInfos": [
                        {
                            "dimensions": {"vm_family": "G4"},
                            "applicableLocations": expected_g4_regions,
                            "details": {"value": "12000"},
                        },
                        {
                            "dimensions": {"vm_family": "G4", "region": "us-central1"},
                            "details": {"value": "24000"},
                        },
                        {
                            "dimensions": {"vm_family": "G2"},
                            "applicableLocations": ["global"],
                            "details": {"value": "9000"},
                        },
                        {
                            "dimensions": {"vm_family": "G2", "region": "us-west1"},
                            "details": {"value": "3000"},
                        },
                    ]
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_quota_handler)) as client:
        status = await gcp.get_provider_config(http_client=client, oauth_transport=oauth_transport)

    assert len(requested_qids) == 7
    assert "LOCAL-SSD-TOTAL-GB-PER-VM-FAMILY-per-project-region" in requested_qids
    assert status.all_us_g4_zones == list(gcp.ALL_US_G4_ZONES)
    assert status.all_us_g2_zones == list(gcp.ALL_US_G2_ZONES)
    assert list(status.quotas.rtx_pro_6000_preemptible.keys()) == expected_g4_regions
    assert list(status.quotas.rtx_pro_6000_standard.keys()) == expected_g4_regions
    assert list(status.quotas.hyperdisk_balanced_gb.keys()) == expected_g4_regions
    assert list(status.quotas.local_ssd_g4_gb.keys()) == expected_g4_regions
    assert list(status.quotas.l4_preemptible.keys()) == expected_g2_regions
    assert list(status.quotas.l4_standard.keys()) == expected_g2_regions
    assert list(status.quotas.local_ssd_g2_gb.keys()) == expected_g2_regions

    assert status.quotas.rtx_pro_6000_preemptible["us-west4"] == 8
    assert status.quotas.rtx_pro_6000_preemptible["us-west3"] == 2
    assert status.quotas.rtx_pro_6000_standard["us-west1"] == 1
    assert status.quotas.rtx_pro_6000_standard["us-south1"] == 0
    assert status.quotas.l4_preemptible["us-east4"] == 4
    assert status.quotas.l4_preemptible["us-west4"] == 0
    assert status.quotas.local_ssd_g4_gb["us-central1"] == 24000
    assert status.quotas.local_ssd_g4_gb["us-south1"] == 12000
    assert status.quotas.local_ssd_g4_gb["us-west4"] == 12000
    assert status.quotas.local_ssd_g2_gb["us-west1"] == 3000
    assert status.quotas.local_ssd_g2_gb["us-central1"] == 9000

    # 400 / 404 / 403 on LOCAL-SSD-TOTAL-GB-PER-VM-FAMILY-per-project-region degrades gracefully to empty dicts.
    for code in (400, 404, 403):
        def _degraded_local_ssd_handler(request: httpx.Request, _code: int = code) -> httpx.Response:
            qid = request.url.path.rsplit("/", 1)[-1]
            if qid == "LOCAL-SSD-TOTAL-GB-PER-VM-FAMILY-per-project-region":
                return httpx.Response(_code, json={"error": {"message": f"http {_code}"}})
            return _quota_handler(request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(_degraded_local_ssd_handler)) as client:
            res = await gcp.get_provider_config(http_client=client, oauth_transport=oauth_transport)
        assert res.quotas.quotas_available is True
        assert res.quotas.local_ssd_g4_gb == {}
        assert res.quotas.local_ssd_g2_gb == {}
        assert res.quotas.rtx_pro_6000_preemptible["us-west4"] == 8
