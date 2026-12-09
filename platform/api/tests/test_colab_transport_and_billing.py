"""Consolidated offline Colab transport, proxy bridge, billing safety, and host-key pinning tests."""
from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Any
import urllib.parse

import aiohttp
import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import Base, ExecutionTarget
from migrations import add_remote_execution as migration_45
from migrations import enable_colab_execution_targets as migration_53
from migrations import enable_multiple_execution_targets as migration_46
from migrations import runner as migration_runner
from services.remote_execution import colab as colab_module
from services.remote_execution import colab_proxy_bridge as bridge_module
from services.remote_execution import providers as providers_module
from services.remote_execution import transport as transport_module
from services.remote_execution import vast as vast_module
from services.remote_execution.contracts import (
    REGISTERED_PROVIDERS,
    ColabAccountUsage,
    ColabCreateRuntimeRequest,
    ColabStopRuntimeRequest,
    DiscoveredExecutionTarget,
    ExecutionTargetActivateRequest,
    ExecutionTargetDetails,
    ExecutionTargetInventoryResponse,
    ExecutionTargetResponse,
    TargetPartitionPatchRequest,
    TargetPartitionPolicy,
)
from services.remote_execution.transport import (
    CommandResult,
    RemoteConnection,
    RemoteConnectionError,
    RemoteHostKeyUnavailable,
    RemoteTransportError,
)


@pytest.fixture(autouse=True)
def _isolate_colab_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    colab_module.clear_access_token_cache()
    for env_key in (
        "BMS_COLAB_ADC_PATH",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "BMS_COLAB_OAUTH_TOKEN_PATH",
        "BMS_COLAB_AUTH_MODE",
        "BMS_COLAB_DOMAIN",
        "BMS_COLAB_CLIENT_ID",
        "BMS_COLAB_CLIENT_SECRET",
        "BMS_COLAB_REFRESH_TOKEN",
        "BMS_COLAB_ACCESS_TOKEN",
        "BMS_COLAB_ALLOW_LOCAL_PROXY",
        "BMS_COLAB_SSH_MAX_CONCURRENT",
        "BMS_COLAB_429_COOLDOWN_SECONDS",
        "BMS_REMOTE_SSH_MAX_CONCURRENT",
        "VAST_API_KEY",
    ):
        monkeypatch.delenv(env_key, raising=False)
    monkeypatch.setenv("BMS_COLAB_PROXY_STATE_PATH", str(tmp_path / "state" / "colab-proxy-tokens.json"))
    monkeypatch.setenv("BMS_COLAB_CONTROL_DIR", str(tmp_path / "c"))
    monkeypatch.setenv("BMS_REMOTE_KNOWN_HOSTS", str(tmp_path / "known_hosts"))
    yield
    colab_module.clear_access_token_cache()


def _write_adc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    adc_path = tmp_path / "adc.json"
    adc_path.write_text(
        json.dumps(
            {
                "type": "authorized_user",
                "client_id": "client-id-123",
                "client_secret": "SUPER_SECRET_CLIENT_SECRET",
                "refresh_token": "SUPER_SECRET_REFRESH_TOKEN",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("BMS_COLAB_ADC_PATH", str(adc_path))
    return adc_path


def _generate_ed25519_keypair(tmp_path: Path, name: str = "id_ed25519") -> Path:
    key_path = tmp_path / name
    completed = subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert completed.returncode == 0
    return key_path


def _colab_conn(endpoint: str, *, host: str = "proxy.prod.colab.dev") -> RemoteConnection:
    return RemoteConnection(
        target_id=f"colab:{endpoint}",
        host=host,
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
        provider="colab",
        colab_endpoint=endpoint,
    )


class _FakeWebSocket:
    def __init__(self, incoming: list[aiohttp.WSMessage]) -> None:
        self.sent: list[bytes] = []
        self._incoming: asyncio.Queue[aiohttp.WSMessage] = asyncio.Queue()
        for msg in incoming:
            self._incoming.put_nowait(msg)
        self.closed = False

    async def send_bytes(self, data: bytes) -> None:
        self.sent.append(bytes(data))

    async def receive(self) -> aiohttp.WSMessage:
        return await self._incoming.get()

    async def close(self) -> None:
        self.closed = True


class _FakeProc:
    def __init__(
        self,
        pid: int,
        *,
        returncode: int | None = None,
        stdout_bytes: bytes = b"",
        stderr_bytes: bytes = b"",
    ) -> None:
        self.pid = pid
        self.returncode = returncode
        self.stdout: asyncio.StreamReader | None = None
        self.stderr: asyncio.StreamReader | None = None
        if stdout_bytes:
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_data(stdout_bytes)
            self.stdout.feed_eof()
        if stderr_bytes:
            self.stderr = asyncio.StreamReader()
            self.stderr.feed_data(stderr_bytes)
            self.stderr.feed_eof()

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


# ---------------------------------------------------------------------------
# 1. Migration 53 & Strict Contracts
# ---------------------------------------------------------------------------


def test_migration_53_rebuilds_vast_only_table_and_sqlalchemy_schema_open(tmp_path: Path) -> None:
    mig_53 = [m for m in migration_runner.MIGRATIONS if m.version == 53]
    assert len(mig_53) == 1
    assert mig_53[0].name == "enable_colab_execution_targets"
    assert mig_53[0].fn is migration_53.migrate

    db_path = tmp_path / "legacy_pre53.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE jobs (id TEXT PRIMARY KEY)")
    migration_45.migrate(db_path)
    migration_46.migrate(db_path)

    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "CREATE TABLE target_notes (id INTEGER PRIMARY KEY, target_id VARCHAR(160) NOT NULL REFERENCES execution_targets(id))"
        )
        conn.execute(
            """
            INSERT INTO execution_targets (
                id, provider, provider_instance_id, name, state, active,
                host, port, username, remote_root, host_key_sha256,
                capabilities, pricing, provider_metadata, leased_job_id, lease_acquired_at
            ) VALUES (
                'vast:42', 'vast', '42', 'Vast Box', 'ready', 1,
                '203.0.113.5', 2222, 'root', '/opt/biomodstack', 'a0',
                '{"gpu":"RTX4090"}', '{"dph":0.5}', '{"keep":true}', 'job-7', '2026-10-01 00:00:00'
            )
            """
        )
        conn.execute("INSERT INTO target_notes (id, target_id) VALUES (1, 'vast:42')")
        conn.commit()
        before_row = conn.execute("SELECT * FROM execution_targets WHERE id='vast:42'").fetchone()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO execution_targets (id, provider, provider_instance_id) VALUES ('colab:m-s-1', 'colab', 'm-s-1')"
            )

    migration_53.migrate(db_path)
    migration_53.migrate(db_path)

    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        assert conn.execute("SELECT * FROM execution_targets WHERE id='vast:42'").fetchone() == before_row
        index_names = {row[1] for row in conn.execute("PRAGMA index_list('execution_targets')").fetchall()}
        assert {"ix_execution_targets_provider_state", "ix_execution_targets_leased_job_id"} <= index_names
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO execution_targets (id, provider, provider_instance_id) VALUES ('vast:dup', 'vast', '42')")
        conn.execute(
            "INSERT INTO execution_targets (id, provider, provider_instance_id, name, state, active) VALUES ('colab:m-s-1', 'colab', 'm-s-1', 'Colab L4', 'discovered', 0)"
        )
        for bad_provider in ("", "   "):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO execution_targets (id, provider, provider_instance_id) VALUES (?, ?, 'x')",
                    (f"bad:{bad_provider}", bad_provider),
                )
        assert conn.execute("SELECT target_id FROM target_notes WHERE id=1").fetchone() == ("vast:42",)
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    # Fresh SQLAlchemy schema matches post-migration constraints and is a no-op under migrate().
    fresh_path = tmp_path / "fresh.db"
    engine = create_engine(f"sqlite:///{fresh_path}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(ExecutionTarget(id="colab:m-s-fresh", provider="colab", provider_instance_id="m-s-fresh", state="discovered", active=False))
        session.commit()
    with Session(engine) as session:
        session.add(ExecutionTarget(id="blank:1", provider="   ", provider_instance_id="1", state="discovered", active=False))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
    engine.dispose()
    with sqlite3.connect(fresh_path) as conn:
        before_schema = conn.execute("SELECT type, name, sql FROM sqlite_master WHERE tbl_name='execution_targets' ORDER BY type, name").fetchall()
    migration_53.migrate(fresh_path)
    with sqlite3.connect(fresh_path) as conn:
        after_schema = conn.execute("SELECT type, name, sql FROM sqlite_master WHERE tbl_name='execution_targets' ORDER BY type, name").fetchall()
    assert after_schema == before_schema


def test_contracts_provider_union_and_strict_models() -> None:
    assert REGISTERED_PROVIDERS == ("vast", "colab", "gcp")
    assert ExecutionTargetActivateRequest(provider_instance_id="123").provider == "vast"
    assert ExecutionTargetActivateRequest(provider="colab", provider_instance_id="m-s-1").provider == "colab"
    assert ExecutionTargetActivateRequest(provider="gcp", provider_instance_id="us-central1-b:bms-g4-1").provider == "gcp"
    with pytest.raises(ValidationError):
        ExecutionTargetActivateRequest(provider="aws", provider_instance_id="1")

    colab_discovered = DiscoveredExecutionTarget(
        provider="colab",
        provider_instance_id="m-s-abc",
        provider_state="running",
        accelerator="L4",
        machine_shape="hm",
        notebook_url="https://colab.research.google.com/#create=true",
    )
    assert ExecutionTargetInventoryResponse(
        provider="colab", available=True, credential_configured=True, message="ok", instances=[colab_discovered]
    ).provider == "colab"

    now = datetime.now(timezone.utc)
    base_target = dict(
        id="colab:m-s-abc", provider="colab", provider_instance_id="m-s-abc", name="Colab L4",
        state="ready", active=True, host="proxy.colab.dev", port=443, username="root",
        remote_root="/opt/biomodstack", host_key_sha256=None, capabilities={}, pricing={},
        last_error=None, last_seen_at=now, activated_at=now, created_at=now, updated_at=now,
    )
    assert ExecutionTargetResponse(**base_target).provider == "colab"
    assert ExecutionTargetDetails(**base_target).provider == "colab"

    with pytest.raises(ValidationError):
        ColabAccountUsage(available=True, credential_configured=True, auth_mode="adc", extra_field=1)

    assert ColabCreateRuntimeRequest(gpu="L4").confirm is False
    assert ColabStopRuntimeRequest().confirm is False
    for gpu in ("T4", "L4", "G4", "A100", "H100"):
        assert ColabCreateRuntimeRequest(gpu=gpu, confirm=True).gpu == gpu
    for bad_gpu in ("V5E1", "V6E1", "TPU"):
        with pytest.raises(ValidationError):
            ColabCreateRuntimeRequest(gpu=bad_gpu, confirm=True)

    policy = TargetPartitionPolicy(max_vram_mb=12288, reserved_vram_mb=2048, max_concurrent_jobs=2, target_vram_fill=0.85)
    assert TargetPartitionPatchRequest(**policy.model_dump()).max_vram_mb == 12288
    for bad_kwargs in ({"max_vram_mb": 256}, {"max_concurrent_jobs": 65}, {"target_vram_fill": 1.0}):
        with pytest.raises(ValidationError):
            TargetPartitionPolicy(**bad_kwargs)


# ---------------------------------------------------------------------------
# 2. Colab OAuth, Domain/Proxy Validation, Inventory, Billing Rollback & Stop
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_colab_auth_modes_domain_validation_and_proxy_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing_adc = tmp_path / "missing-adc.json"
    monkeypatch.setenv("BMS_COLAB_ADC_PATH", str(missing_adc))
    assert colab_module.is_configured() is False

    inv = await colab_module.list_owned_instances()
    assert inv.provider == "colab" and not inv.available and not inv.credential_configured and inv.instances == []
    usage = await colab_module.get_account_usage()
    assert not usage.available and not usage.credential_configured and usage.auth_mode == "adc"

    monkeypatch.delenv("BMS_COLAB_ADC_PATH")
    gac_path = tmp_path / "gac.json"
    gac_path.write_text(json.dumps({"type": "authorized_user", "client_id": "c", "client_secret": "s", "refresh_token": "r"}))
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(gac_path))
    assert colab_module.is_configured() is True

    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS")
    monkeypatch.setenv("BMS_COLAB_ADC_PATH", str(missing_adc))
    monkeypatch.setenv("BMS_COLAB_AUTH_MODE", "oauth2")
    assert colab_module.is_configured() is False
    monkeypatch.setenv("BMS_COLAB_ACCESS_TOKEN", "oauth-direct-token")
    assert colab_module.is_configured() is True
    monkeypatch.setenv("BMS_COLAB_AUTH_MODE", "unsupported")
    assert colab_module.is_configured() is False

    assert colab_module.colab_domain() == "https://colab.research.google.com"
    monkeypatch.setenv("BMS_COLAB_DOMAIN", "https://alt.colab.research.google.com/")
    assert colab_module.colab_domain() == "https://alt.colab.research.google.com"
    for bad in (
        "http://colab.research.google.com",
        "https://evil.example.com",
        "https://user:pass@colab.research.google.com",
        "https://colab.research.google.com/extra",
        "https://colab.research.google.com?x=1",
        "https://colab.research.google.com#frag",
    ):
        monkeypatch.setenv("BMS_COLAB_DOMAIN", bad)
        with pytest.raises(colab_module.ColabInventoryError):
            colab_module.colab_domain()

    assert colab_module._validate_proxy_url("https://abc.prod.colab.googleusercontent.com").hostname == "abc.prod.colab.googleusercontent.com"
    assert colab_module._validate_proxy_url("https://colab.research.google.com").hostname == "colab.research.google.com"
    assert colab_module._validate_proxy_url("https://p.prod.colab.dev").hostname == "p.prod.colab.dev"
    for bad_url in ("https://evil.example.com", "https://colab.dev", "https://notcolab.dev", "https://127.0.0.1:8443", "https://localhost:8443"):
        with pytest.raises(colab_module.ColabInventoryError):
            colab_module._validate_proxy_url(bad_url)
    monkeypatch.setenv("BMS_COLAB_ALLOW_LOCAL_PROXY", "1")
    assert colab_module._validate_proxy_url("https://127.0.0.1:8443").hostname == "127.0.0.1"
    assert colab_module._validate_proxy_url("https://localhost:8443").hostname == "localhost"
    with pytest.raises(colab_module.ColabInventoryError):
        colab_module._validate_proxy_url("https://evil.example.com")


@pytest.mark.asyncio
async def test_colab_oauth_refresh_401_retry_xssi_usage_guards_and_secret_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_adc(tmp_path, monkeypatch)
    seen_requests: list[tuple[str, str, bytes]] = []
    ccu_calls = 0
    oauth_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal ccu_calls, oauth_calls
        seen_requests.append((request.method, str(request.url), request.content))
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            oauth_calls += 1
            return httpx.Response(200, json={"access_token": f"SUPER_SECRET_ACCESS_{oauth_calls}", "expires_in": 3600})
        if request.url.path == "/tun/m/ccu-info":
            ccu_calls += 1
            if ccu_calls == 3:
                # Simulate cached token expiry -> 401 triggers refresh & retry once.
                return httpx.Response(401, text="expired")
            assert request.headers["x-colab-client-agent"] == "colab-cli"
            body = (
                {"currentBalance": 95.25, "consumptionRateHourly": 1.96, "assignmentsCount": 2}
                if ccu_calls <= 2
                else {
                    "currentBalance": None,
                    "paidComputeUnitsBalance": 73.5,
                    "consumptionRateHourly": None,
                    "consumption_rate_hourly": 2.25,
                    "assignmentsCount": None,
                    "assignments_count": 3,
                }
            )
            return httpx.Response(200, content=b")]}'\n" + json.dumps(body).encode("utf-8"))
        raise AssertionError(f"unexpected URL: {request.url}")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False),
    )

    usage = await colab_module.get_account_usage()
    assert usage.available and usage.current_balance == pytest.approx(95.25) and usage.assignments_count == 2
    assert "SUPER_SECRET" not in usage.model_dump_json()

    # Second call reuses cached OAuth token.
    await colab_module.get_account_usage()
    assert oauth_calls == 1
    form = urllib.parse.parse_qs(seen_requests[0][2].decode("utf-8"))
    assert form["grant_type"] == ["refresh_token"] and form["client_id"] == ["client-id-123"]

    # Third call hits 401 -> invalidates cache, refreshes OAuth, retries once, parses explicit JSON null fallbacks.
    usage_null_fallback = await colab_module.get_account_usage()
    assert oauth_calls == 2 and ccu_calls == 4
    assert usage_null_fallback.current_balance == pytest.approx(73.5)
    assert usage_null_fallback.consumption_rate_hourly == pytest.approx(2.25)
    assert usage_null_fallback.assignments_count == 3

    # Redirect, oversize, OAuth failure redaction, and _bounded_request __cause__ stripping.
    for resp_fn, match in (
        (lambda req: httpx.Response(302, headers={"Location": "https://evil.example.com/steal"}), "redirect"),
        (lambda req: httpx.Response(200, content=b"x" * (colab_module.MAX_RESPONSE_BYTES + 128)), "size limit"),
    ):
        monkeypatch.setattr(
            colab_module,
            "_build_http_client",
            lambda rf=resp_fn: httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda req: httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
                    if str(req.url) == colab_module.OAUTH2_TOKEN_URL
                    else rf(req)
                ),
                follow_redirects=False,
            ),
        )
        with pytest.raises(colab_module.ColabInventoryError, match=match):
            await colab_module.list_owned_instances()

    colab_module.clear_access_token_cache()
    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(401, text="invalid_grant SUPER_SECRET_REFRESH_TOKEN SUPER_SECRET_CLIENT_SECRET")
            ),
            follow_redirects=False,
        ),
    )
    with pytest.raises(colab_module.ColabInventoryError) as exc_info:
        await colab_module.get_account_usage()
    assert "SUPER_SECRET" not in str(exc_info.value)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: (_ for _ in ()).throw(httpx.ReadError("boom", request=req)))
    ) as client:
        with pytest.raises(colab_module.ColabTransportError) as transport_exc:
            await colab_module._bounded_request(
                client,
                "GET",
                "https://colab.research.google.com/tun/m/assignments",
                headers={"Authorization": "Bearer TOP_SECRET_BEARER"},
            )
    assert transport_exc.value.__cause__ is None
    assert "TOP_SECRET_BEARER" not in str(transport_exc.value)


@pytest.mark.asyncio
async def test_colab_list_owned_instances_tpu_filtering_external_fallback_and_0600_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_adc(tmp_path, monkeypatch)
    monkeypatch.setattr(colab_module, "_ASSIGNMENTS_RETRY_BACKOFF_SECONDS", 0.0)
    assign_attempts = 0
    assignments_payload = {
        "assignments": [
            {
                "endpoint": "m-s-t4",
                "accelerator": "T4",
                "variant": "GPU",
                "machineShape": "DEFAULT",
                "runtimeProxyInfo": {"url": "https://t4-proxy.prod.colab.dev", "token": "PROXY_SECRET_T4", "tokenExpiresInSeconds": 3600},
            },
            {
                "endpoint": "m-s-l4",
                "accelerator": "L4",
                "variant": "GPU",
                "machineShape": "HM",
                "runtimeProxyInfo": {"url": "https://l4-proxy.prod.colab.dev:8443", "token": "PROXY_SECRET_L4", "tokenExpiresInSeconds": 1800},
            },
            {
                "endpoint": "m-s-g4",
                "accelerator": "G4",
                "variant": "GPU",
                "runtimeProxyInfo": {"url": "https://g4-proxy.prod.colab.dev", "token": "PROXY_SECRET_G4", "tokenTtl": "3600s"},
            },
            {
                "endpoint": "m-s-a100",
                "accelerator": "A100",
                "variant": "GPU",
                "runtimeProxyInfo": {"url": "https://a100-proxy.prod.colab.dev", "token": "PROXY_SECRET_A100", "tokenExpiresInSeconds": 3600},
            },
            {
                "endpoint": "m-s-h100",
                "accelerator": "H100",
                "variant": "GPU",
                "runtimeProxyInfo": {"url": "https://h100-proxy.prod.colab.dev", "token": "PROXY_SECRET_H100", "tokenExpiresInSeconds": 3600},
            },
            # External browser-allocated GPU missing runtimeProxyInfo -> fetched via /tun/m/runtime-proxy-token
            {"endpoint": "m-s-ext-browser", "accelerator": "L4", "variant": "GPU"},
            # TPUs filtered out across all variant/accelerator encodings
            {"endpoint": "m-s-v5e1", "accelerator": "V5E1", "variant": "TPU", "runtimeProxyInfo": {"url": "https://tpu1.prod.colab.dev", "token": "TPU_TOK_1"}},
            {"endpoint": "m-s-v6e1", "accelerator": "V6E1", "variant": 2, "runtimeProxyInfo": {"url": "https://tpu2.prod.colab.dev", "token": "TPU_TOK_2"}},
            {"endpoint": "m-s-v5p1", "accelerator": "V5P1", "variant": "2"},
            {"endpoint": "m-s-v4", "accelerator": "V4_8", "variant": "GPU"},
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal assign_attempts
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "ACCESS_SECRET", "expires_in": 3600})
        if request.url.path == "/tun/m/assignments":
            assign_attempts += 1
            if assign_attempts <= 2:
                return httpx.Response(503, text="transient blip")
            return httpx.Response(200, content=b")]}'\n" + json.dumps(assignments_payload).encode("utf-8"))
        if request.url.path == "/tun/m/runtime-proxy-token":
            assert request.url.params.get("endpoint") == "m-s-ext-browser"
            return httpx.Response(
                200,
                content=b")]}'\n"
                + json.dumps(
                    {
                        "url": "https://ext-browser.prod.colab.googleusercontent.com",
                        "token": "EXT_PROXY_TOKEN",
                        "tokenExpiresInSeconds": 3600,
                    }
                ).encode("utf-8"),
            )
        raise AssertionError(f"unexpected URL: {request.url}")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False),
    )

    inventory = await colab_module.list_owned_instances()
    assert assign_attempts == 3
    by_id = {item.provider_instance_id: item for item in inventory.instances}
    assert set(by_id) == {"m-s-t4", "m-s-l4", "m-s-g4", "m-s-a100", "m-s-h100", "m-s-ext-browser"}
    assert by_id["m-s-t4"].gpu_vram_mb == 15360 and by_id["m-s-t4"].machine_shape == "standard"
    assert by_id["m-s-l4"].gpu_vram_mb == 23034 and by_id["m-s-l4"].port == 8443 and by_id["m-s-l4"].machine_shape == "hm"
    assert by_id["m-s-g4"].gpu_vram_mb == 98304
    assert by_id["m-s-a100"].gpu_vram_mb == 40960
    assert by_id["m-s-h100"].gpu_vram_mb == 81920
    assert by_id["m-s-ext-browser"].host == "ext-browser.prod.colab.googleusercontent.com"
    assert colab_module.load_proxy_credentials("m-s-ext-browser")["token"] == "EXT_PROXY_TOKEN"

    for secret in ("PROXY_SECRET", "EXT_PROXY_TOKEN", "ACCESS_SECRET", "SUPER_SECRET", "TPU_TOK"):
        assert secret not in inventory.model_dump_json()

    state_path = colab_module.proxy_state_path()
    assert stat.S_IMODE(state_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(state_path.with_name(state_path.name + ".lock").stat().st_mode) == 0o600
    assert colab_module.load_proxy_credentials("m-s-v5e1") is None
    assert (await colab_module.get_owned_instance("m-s-a100")).provider_instance_id == "m-s-a100"
    with pytest.raises(colab_module.ColabInventoryError):
        await colab_module.get_owned_instance("m-s-v5e1")

    # Token store validation + concurrent atomic writes preserve 0600 and zero lost updates.
    exp = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    with pytest.raises(colab_module.ColabInventoryError):
        colab_module.save_proxy_credentials("../escape", proxy_url="https://p.colab.dev", token="t", expires_at=exp)
    with pytest.raises(colab_module.ColabInventoryError):
        colab_module.save_proxy_credentials("m-s-1", proxy_url="http://insecure.colab.dev", token="t", expires_at=exp)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(
            pool.map(
                lambda idx: colab_module.save_proxy_credentials(
                    f"m-s-conc-{idx}", proxy_url=f"https://p{idx}.prod.colab.dev", token=f"CONC_TOK_{idx}", expires_at=exp
                ),
                range(12),
            )
        )
    assert stat.S_IMODE(state_path.stat().st_mode) == 0o600
    assert all(colab_module.load_proxy_credentials(f"m-s-conc-{idx}")["token"] == f"CONC_TOK_{idx}" for idx in range(12))


@pytest.mark.asyncio
async def test_colab_create_runtime_shape_reconcile_retries_rollback_and_cancel_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Billing-safety invariants: TPU reject, L4 shape omission, reconcile before retry, 412, indeterminate refusal, rollback & cancel."""
    _write_adc(tmp_path, monkeypatch)
    monkeypatch.setattr(colab_module, "_ASSIGN_RETRY_BACKOFF_SECONDS", 0.0)
    monkeypatch.setattr(colab_module, "_RECONCILE_RETRY_BACKOFF_SECONDS", 0.0)
    monkeypatch.setattr(colab_module, "_ASSIGNMENTS_RETRY_BACKOFF_SECONDS", 0.0)
    prefix = ")]}'\n"

    # 1. TPU accelerators rejected before any network call; L4 omits shape=hm while A100 includes shape=hm.
    assign_calls: list[tuple[str, dict[str, str]]] = []

    def handler_shapes(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        params = dict(request.url.params)
        assign_calls.append((request.method, params))
        if request.method == "GET":
            return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-shape"}))
        assert request.headers.get("x-goog-colab-token") == "xsrf-shape"
        accel = params["accelerator"]
        ep = f"m-s-new-{accel.lower()}"
        return httpx.Response(
            200,
            text=prefix
            + json.dumps(
                {
                    "endpoint": ep,
                    "accelerator": accel,
                    "variant": "GPU",
                    "runtimeProxyInfo": {"url": f"https://{ep}.prod.colab.dev", "token": f"SECRET_{accel}", "tokenExpiresInSeconds": 3600},
                }
            ),
        )

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_shapes), follow_redirects=False),
    )
    for bad_gpu in ("V5E1", "V6E1", "TPU", "RTX4090"):
        with pytest.raises(colab_module.ColabInventoryError):
            await colab_module.create_runtime(gpu=bad_gpu, high_mem=True)
    assert assign_calls == []

    l4 = await colab_module.create_runtime(gpu="L4", high_mem=True, name="L4 Worker")
    assert l4.gpu_vram_mb == 23034 and l4.machine_shape == "hm" and "SECRET_L4" not in l4.model_dump_json()
    assert all("shape" not in params for _, params in assign_calls)

    assign_calls.clear()
    g4 = await colab_module.create_runtime(gpu="G4", high_mem=True, name="G4 Worker")
    assert g4.gpu_vram_mb == 98304 and g4.machine_shape == "hm" and "SECRET_G4" not in g4.model_dump_json()
    assert all("shape" not in params for _, params in assign_calls)

    assign_calls.clear()
    g4_default = await colab_module.create_runtime(gpu="G4", high_mem=False)
    assert g4_default.gpu_vram_mb == 98304 and g4_default.machine_shape == "hm"
    assert all("shape" not in params for _, params in assign_calls)

    assign_calls.clear()
    a100 = await colab_module.create_runtime(gpu="A100", high_mem=True)
    assert a100.gpu_vram_mb == 40960 and all(params.get("shape") == "hm" for _, params in assign_calls)

    # 2. POST 503 -> GET reconcile discovers already-assigned runtime (no duplicate POST).
    calls_rec: list[tuple[str, str]] = []

    def handler_reconcile(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        calls_rec.append((request.method, request.headers.get("X-Goog-Colab-Token", "")))
        if request.method == "GET" and len(calls_rec) == 1:
            return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-1"}))
        if request.method == "POST":
            return httpx.Response(503, text="Service Unavailable")
        return httpx.Response(
            200,
            text=prefix
            + json.dumps(
                {
                    "endpoint": "m-s-reconciled",
                    "accelerator": "T4",
                    "runtimeProxyInfo": {"url": "https://rec.colab.dev", "token": "ptok", "tokenExpiresInSeconds": 3600},
                }
            ),
        )

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_reconcile), follow_redirects=False),
    )
    assert (await colab_module.create_runtime(gpu="T4", high_mem=True)).provider_instance_id == "m-s-reconciled"
    assert calls_rec == [("GET", ""), ("POST", "xsrf-1"), ("GET", "")]

    # 3. POST 503 -> GET unallocated -> retry refreshes expired OAuth token mid-loop -> second POST succeeds.
    colab_module.clear_access_token_cache()
    oauth_count = 0
    seen_post_auths: list[str] = []

    def handler_retry_oauth(request: httpx.Request) -> httpx.Response:
        nonlocal oauth_count
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            oauth_count += 1
            return httpx.Response(200, json={"access_token": f"iter-token-{oauth_count}", "expires_in": 1})
        if request.method == "GET":
            return httpx.Response(200, text=prefix + json.dumps({"token": f"xsrf-{oauth_count}"}))
        seen_post_auths.append(request.headers["authorization"])
        if len(seen_post_auths) == 1:
            return httpx.Response(503, text="retry")
        return httpx.Response(
            200,
            text=prefix
            + json.dumps(
                {
                    "endpoint": "m-s-reauth",
                    "accelerator": "T4",
                    "variant": "GPU",
                    "runtimeProxyInfo": {"url": "https://reauth.prod.colab.dev", "token": "REAUTH_PROXY", "tokenExpiresInSeconds": 3600},
                }
            ),
        )

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_retry_oauth), follow_redirects=False),
    )
    assert (await colab_module.create_runtime(gpu="T4")).provider_instance_id == "m-s-reauth"
    assert len(seen_post_auths) == 2 and seen_post_auths[0] != seen_post_auths[1]

    # 4. POST RemoteProtocolError -> reconcile returns endpoint WITHOUT runtimeProxyInfo -> fetches proxy token.
    seen_proto: list[tuple[str, str]] = []

    def handler_remote_proto(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok-a", "expires_in": 3600})
        seen_proto.append((request.method, request.url.path))
        if request.url.path == "/tun/m/assign":
            if request.method == "GET" and len(seen_proto) == 1:
                return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-a"}))
            if request.method == "POST":
                raise httpx.RemoteProtocolError("server disconnected mid-assign", request=request)
            return httpx.Response(200, text=prefix + json.dumps({"endpoint": "m-s-proto", "accelerator": "T4", "variant": "GPU"}))
        if request.url.path == "/tun/m/runtime-proxy-token":
            return httpx.Response(
                200,
                text=prefix + json.dumps({"url": "https://proto.prod.colab.googleusercontent.com", "token": "PROTO_TOK", "tokenExpiresInSeconds": 3600}),
            )
        raise AssertionError(f"unexpected {request.url}")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_remote_proto), follow_redirects=False),
    )
    proto_target = await colab_module.create_runtime(gpu="T4")
    assert proto_target.provider_instance_id == "m-s-proto" and colab_module.load_proxy_credentials("m-s-proto")["token"] == "PROTO_TOK"

    # 5. Immediate 412 rejects without retry; 412 after prior 503 reconciles and recovers allocated runtime.
    seen_412_imm: list[str] = []

    def handler_412_immediate(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        seen_412_imm.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-412"}))
        return httpx.Response(412, text="Precondition Failed")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_412_immediate), follow_redirects=False),
    )
    with pytest.raises(colab_module.ColabInventoryError, match="too many active assignments"):
        await colab_module.create_runtime(gpu="T4", high_mem=False)
    assert seen_412_imm == ["GET", "POST"]

    seen_412_rec: list[str] = []

    def handler_412_reconcile(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok-b", "expires_in": 3600})
        seen_412_rec.append(request.method)
        if len(seen_412_rec) == 1:
            return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-1"}))
        if len(seen_412_rec) == 2:
            return httpx.Response(503, text="err")
        if len(seen_412_rec) == 3:
            return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-2"}))
        if len(seen_412_rec) == 4:
            return httpx.Response(412, text="too many")
        return httpx.Response(
            200,
            text=prefix
            + json.dumps(
                {
                    "endpoint": "m-s-412-saved",
                    "accelerator": "L4",
                    "variant": "GPU",
                    "runtimeProxyInfo": {"url": "https://saved412.prod.colab.dev", "token": "TOK_412", "tokenExpiresInSeconds": 3600},
                }
            ),
        )

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_412_reconcile), follow_redirects=False),
    )
    assert (await colab_module.create_runtime(gpu="L4")).provider_instance_id == "m-s-412-saved"
    assert seen_412_rec == ["GET", "POST", "GET", "POST", "GET"]

    # 6. Indeterminate reconcile failure MUST refuse duplicate POST.
    seen_indet: list[str] = []

    def handler_indeterminate(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok-c", "expires_in": 3600})
        seen_indet.append(request.method)
        if len(seen_indet) == 1:
            return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-c"}))
        return httpx.Response(503, text="err")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_indeterminate), follow_redirects=False),
    )
    with pytest.raises(colab_module.ColabInventoryError, match="refusing duplicate allocation"):
        await colab_module.create_runtime(gpu="T4")
    assert seen_indet.count("POST") == 1

    # 7. Post-assign save failure & mid-POST CancelledError both trigger rollback stop_runtime.
    rolled_back: list[str] = []

    async def fake_stop_runtime(ep: str) -> None:
        rolled_back.append(ep)

    monkeypatch.setattr(colab_module, "stop_runtime", fake_stop_runtime)
    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
                if str(req.url) == colab_module.OAUTH2_TOKEN_URL
                else (
                    httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-rb"}))
                    if req.method == "GET"
                    else httpx.Response(
                        200,
                        text=prefix
                        + json.dumps(
                            {
                                "endpoint": "m-s-rollback",
                                "accelerator": "T4",
                                "variant": "GPU",
                                "runtimeProxyInfo": {"url": "https://rb.prod.colab.dev", "token": "RB_TOK", "tokenExpiresInSeconds": 3600},
                            }
                        ),
                    )
                )
            ),
            follow_redirects=False,
        ),
    )
    monkeypatch.setattr(colab_module, "save_proxy_credentials", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        await colab_module.create_runtime(gpu="T4")
    assert rolled_back == ["m-s-rollback"]

    rolled_back.clear()
    post_started = asyncio.Event()

    async def async_cancel_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        if request.method == "GET" and not post_started.is_set():
            return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-can"}))
        if request.method == "POST":
            post_started.set()
            await asyncio.sleep(10)
            return httpx.Response(500)
        return httpx.Response(200, text=prefix + json.dumps({"endpoint": "m-s-cancelled-ep", "accelerator": "T4"}))

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(async_cancel_handler), follow_redirects=False),
    )
    task = asyncio.create_task(colab_module.create_runtime(gpu="T4"))
    await asyncio.wait_for(post_started.wait(), timeout=2.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=3.0)
    assert rolled_back == ["m-s-cancelled-ep"]


@pytest.mark.asyncio
async def test_colab_stop_runtime_idempotency_and_fresh_proxy_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_adc(tmp_path, monkeypatch)
    monkeypatch.setattr(colab_module, "_STOP_RETRY_BACKOFF_SECONDS", 0.0)
    prefix = ")]}'\n"
    future_exp = (datetime.now(timezone.utc) + timedelta(seconds=900)).isoformat()
    soon_exp = (datetime.now(timezone.utc) + timedelta(seconds=120)).isoformat()
    colab_module.save_proxy_credentials("m-s-fresh", proxy_url="https://fresh.prod.colab.dev", token="FRESH_TOK", expires_at=future_exp)
    colab_module.save_proxy_credentials("m-s-stale", proxy_url="https://stale.prod.colab.dev", token="OLD_STALE_TOK", expires_at=soon_exp)
    colab_module.save_proxy_credentials("m-s-force", proxy_url="https://force.prod.colab.dev", token="REJECTED_401_TOK", expires_at=future_exp)

    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        if request.url.path == "/tun/m/assignments":
            return httpx.Response(
                200,
                text=prefix
                + json.dumps(
                    {
                        "assignments": [
                            {
                                "endpoint": "m-s-stale",
                                "accelerator": "T4",
                                "variant": "GPU",
                                "runtimeProxyInfo": {"url": "https://stale.prod.colab.dev", "token": "REFRESHED_TOK", "tokenExpiresInSeconds": 3600},
                            },
                            {
                                "endpoint": "m-s-force",
                                "accelerator": "T4",
                                "variant": "GPU",
                                "runtimeProxyInfo": {"url": "https://force.prod.colab.dev", "token": "REJECTED_401_TOK", "tokenExpiresInSeconds": 3600},
                            },
                            {"endpoint": "m-s-fallback", "accelerator": "T4", "variant": "GPU"},
                        ]
                    }
                ),
            )
        if request.url.path == "/tun/m/runtime-proxy-token":
            ep = request.url.params.get("endpoint")
            tok = "BRAND_NEW_TOK" if ep == "m-s-force" else "FALLBACK_FRESH_TOKEN"
            return httpx.Response(
                200,
                text=prefix + json.dumps({"url": f"https://{ep}.prod.colab.dev", "token": tok, "tokenExpiresInSeconds": 3600}),
            )
        if request.url.path == "/tun/m/unassign/m-s-stale":
            if request.method == "GET":
                return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-stop-9"}))
            assert request.headers.get("x-goog-colab-token") == "xsrf-stop-9"
            return httpx.Response(200, text=prefix + "{}")
        if request.url.path == "/tun/m/unassign/m-s-gone":
            return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf"})) if request.method == "GET" else httpx.Response(404)
        if request.url.path == "/tun/m/unassign/m-s-stop503":
            return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf"})) if request.method == "GET" else httpx.Response(503)
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False),
    )

    # Fresh cached token returns without network.
    assert (await colab_module.ensure_fresh_proxy_credentials("m-s-fresh", min_ttl_seconds=300))["token"] == "FRESH_TOK"
    assert calls == []

    # Expiring token refreshes from assignments; force_refresh=True & missing proxyInfo fall back to runtime-proxy-token.
    assert (await colab_module.ensure_fresh_proxy_credentials("m-s-stale", min_ttl_seconds=300))["token"] == "REFRESHED_TOK"
    assert (await colab_module.ensure_fresh_proxy_credentials("m-s-force", force_refresh=True))["token"] == "BRAND_NEW_TOK"
    assert (await colab_module.ensure_fresh_proxy_credentials("m-s-fallback"))["token"] == "FALLBACK_FRESH_TOKEN"

    # stop_runtime: 200 removes only stopped credentials; 404 is idempotent; 503 reconciles against absent assignments.
    calls.clear()
    await colab_module.stop_runtime("m-s-stale")
    assert calls == [("GET", "/tun/m/unassign/m-s-stale"), ("POST", "/tun/m/unassign/m-s-stale")]
    assert colab_module.load_proxy_credentials("m-s-stale") is None
    assert colab_module.load_proxy_credentials("m-s-fresh")["token"] == "FRESH_TOK"

    colab_module.save_proxy_credentials("m-s-gone", proxy_url="https://gone.prod.colab.dev", token="G_TOK", expires_at=future_exp)
    await colab_module.stop_runtime("m-s-gone")
    assert colab_module.load_proxy_credentials("m-s-gone") is None

    colab_module.save_proxy_credentials("m-s-stop503", proxy_url="https://s503.prod.colab.dev", token="S_TOK", expires_at=future_exp)
    await colab_module.stop_runtime("m-s-stop503")
    assert colab_module.load_proxy_credentials("m-s-stop503") is None


# ---------------------------------------------------------------------------
# 3. Proxy Bridge, Flock, Host Key Pinning, ControlMaster & Transport Caps
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_proxy_bridge_url_framing_half_close_bounded_drain_cli_and_sigterm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    pubkey_from_file = bridge_module.read_ssh_public_key(key_path)
    Path(f"{key_path}.pub").unlink()
    pubkey_derived = bridge_module.read_ssh_public_key(key_path)
    assert pubkey_derived.split()[:2] == pubkey_from_file.split()[:2]

    ws_url = bridge_module.build_ssh_websocket_url("https://proxy.prod.colab.dev:443", "tok+a/b=c")
    assert ws_url == (
        "wss://proxy.prod.colab.dev:443/colab/ssh"
        "?colab-runtime-proxy-token=tok%2Ba%2Fb%3Dc"
        "&colab-client-agent=colab-cli&colab-client-agent=ssh-mode-proxy"
    )
    assert bridge_module.build_ssh_websocket_headers(pubkey_derived) == {
        "X-Colab-Ssh-Pubkey": pubkey_derived,
        "X-Colab-Client-Agent": "colab-cli",
    }

    proxy_cmd = bridge_module.ColabControlMasterManager().build_proxy_command("m-s-abc", state_file=tmp_path / "tokens.json", identity=key_path)
    assert "--token" not in proxy_cmd and "--endpoint" in proxy_cmd and "--state-file" in proxy_cmd
    with pytest.raises(SystemExit):
        bridge_module._build_arg_parser().parse_args(["--endpoint", "m-s-abc", "--state-file", "x", "--identity", "y", "--token", "secret"])

    # Binary framing over bidirectional AF_UNIX socketpair + secret-safe error redaction.
    state_path = colab_module.proxy_state_path()
    colab_module.save_proxy_credentials(
        "m-s-bridge",
        proxy_url="https://bridge.prod.colab.dev",
        token="TOP_SECRET_WS_TOKEN",
        expires_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        state_path=state_path,
    )
    fake_ws = _FakeWebSocket(
        [
            aiohttp.WSMessage(aiohttp.WSMsgType.BINARY, b"SSH-2.0-OpenSSH_9.6\r\n", None),
            aiohttp.WSMessage(aiohttp.WSMsgType.BINARY, b"\x00\x01\xffbinary", None),
            aiohttp.WSMessage(aiohttp.WSMsgType.CLOSE, 1000, None),
        ]
    )

    @asynccontextmanager
    async def fake_connector(_ws_url: str, _headers: dict[str, str]):
        yield fake_ws

    peer_sock, bridge_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        peer_sock.sendall(b"SSH-2.0-Client\r\n")
        peer_sock.shutdown(socket.SHUT_WR)
        rc = await bridge_module.run_proxy_bridge(
            endpoint="m-s-bridge", state_file=state_path, identity=key_path,
            stdin_fd=bridge_sock.fileno(), stdout_fd=bridge_sock.fileno(),
            install_signals=False, ws_connector=fake_connector,
        )
        assert rc == 0
        bridge_sock.close()
        received = b""
        while chunk := peer_sock.recv(4096):
            received += chunk
    finally:
        peer_sock.close()
        bridge_sock.close()
    assert b"".join(fake_ws.sent) == b"SSH-2.0-Client\r\n"
    assert received == b"SSH-2.0-OpenSSH_9.6\r\n\x00\x01\xffbinary"

    @asynccontextmanager
    async def failing_connector(url: str, _headers: dict[str, str]):
        raise RuntimeError(f"handshake failed for {url}")
        yield  # pragma: no cover

    r_fd, w_fd = os.pipe()
    try:
        rc = await bridge_module.run_proxy_bridge(
            endpoint="m-s-bridge", state_file=state_path, identity=key_path,
            stdin_fd=r_fd, stdout_fd=w_fd, install_signals=False, ws_connector=failing_connector,
        )
    finally:
        os.close(r_fd)
        os.close(w_fd)
    assert rc == 1 and "TOP_SECRET_WS_TOKEN" not in capsys.readouterr().err

    # CLI subprocess fails cleanly when credentials file is absent.
    api_root = Path(bridge_module.__file__).resolve().parents[2]
    completed = subprocess.run(
        [sys.executable, "-m", "services.remote_execution.colab_proxy_bridge", "--endpoint", "m-s-missing", "--state-file", str(tmp_path / "missing.json"), "--identity", str(key_path)],
        capture_output=True, text=True, timeout=10, env={**os.environ, "PYTHONPATH": str(api_root)},
    )
    assert completed.returncode == 1 and "missing" in completed.stderr.lower()

    # Bounded drain keeps only tail 8 KiB; half-close grace receives delayed downstream reply.
    reader = asyncio.StreamReader()
    reader.feed_data(b"A" * 50000 + b"B" * 8192)
    reader.feed_eof()
    assert await bridge_module._drain_stream_bounded(reader, max_tail_bytes=8192) == b"B" * 8192

    class _DelayedWS:
        def __init__(self) -> None:
            self.sent: list[bytes] = []
            self.closed = False
            self._idx = 0

        async def send_bytes(self, data: bytes) -> None:
            self.sent.append(data)

        async def receive(self) -> aiohttp.WSMessage:
            self._idx += 1
            if self._idx == 1:
                await asyncio.sleep(0.05)
                return aiohttp.WSMessage(aiohttp.WSMsgType.BINARY, b"delayed-reply-1", None)
            if self._idx == 2:
                return aiohttp.WSMessage(aiohttp.WSMsgType.CLOSE, 1000, None)
            return aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None)

        async def close(self) -> None:
            self.closed = True

    reads = iter([b"hello", b""])
    written: list[bytes] = []
    delayed_ws = _DelayedWS()

    async def fast_eof_read() -> bytes:
        return next(reads, b"")

    async def capture_write(data: bytes) -> None:
        written.append(data)

    await bridge_module.bridge_streams_to_websocket(fast_eof_read, capture_write, delayed_ws, half_close_grace=1.0)
    assert delayed_ws.sent == [b"hello"] and written == [b"delayed-reply-1"] and delayed_ws.closed

    # stop_event interrupts 429 retry sleep & hung ws_connect immediately; SIGTERM interrupts run_proxy_bridge immediately.
    attempts = 0

    class _FakeSession:
        def __init__(self, mode: str) -> None:
            self._mode = mode

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def ws_connect(self, *_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            if self._mode == "429":
                raise aiohttp.WSServerHandshakeError(SimpleNamespace(real_url="https://p.colab.dev/colab/ssh"), (), status=429, message="Too Many Requests")
            await asyncio.sleep(60)

    for mode in ("429", "hang"):
        monkeypatch.setattr(aiohttp, "ClientSession", lambda _m=mode, **_kw: _FakeSession(_m))
        stop_event = asyncio.Event()

        async def _stop(ev=stop_event):
            await asyncio.sleep(0.04)
            ev.set()

        stopper = asyncio.create_task(_stop())
        t0 = time.monotonic()
        with pytest.raises(bridge_module._BridgeStopped):
            async with bridge_module._open_colab_websocket("wss://proxy.prod.colab.dev/colab/ssh", {}, stop_event=stop_event):
                pass
        await stopper
        assert time.monotonic() - t0 < 0.5
    assert attempts == 2

    entered = asyncio.Event()

    @asynccontextmanager
    async def hanging_connector(_ws_url: str, _headers: dict[str, str]):
        entered.set()
        await asyncio.sleep(60)
        yield None

    r_fd, w_fd = os.pipe()
    try:
        bridge_task = asyncio.create_task(
            bridge_module.run_proxy_bridge(
                endpoint="m-s-bridge", state_file=state_path, identity=key_path,
                stdin_fd=r_fd, stdout_fd=w_fd, install_signals=True, ws_connector=hanging_connector,
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        t0 = time.monotonic()
        os.kill(os.getpid(), signal.SIGTERM)
        assert await asyncio.wait_for(bridge_task, timeout=1.5) == 0
        assert time.monotonic() - t0 < 0.5
    finally:
        os.close(r_fd)
        os.close(w_fd)


@pytest.mark.asyncio
async def test_flock_acquire_cancellation_leaks_no_fd_and_never_deadlocks(tmp_path: Path) -> None:
    lock_path = tmp_path / "endpoint.sock.lock"
    holder_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(holder_fd, fcntl.LOCK_EX)
        baseline_fds = len(os.listdir("/proc/self/fd"))
        waiter = asyncio.create_task(bridge_module._acquire_file_lock_async(lock_path, poll_interval=0.01))
        await asyncio.sleep(0.05)
        assert not waiter.done()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert len(os.listdir("/proc/self/fd")) == baseline_fds
    finally:
        fcntl.flock(holder_fd, fcntl.LOCK_UN)
        os.close(holder_fd)

    acquired_fd = await asyncio.wait_for(bridge_module._acquire_file_lock_async(lock_path, poll_interval=0.01), timeout=1.0)
    bridge_module._release_file_lock_sync(acquired_fd)


@pytest.mark.asyncio
async def test_capture_colab_host_key_pins_errors_and_cancels_tasks_before_wait_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))
    host_key_path = _generate_ed25519_keypair(tmp_path, name="host_ed25519")
    key_type, key_b64 = Path(f"{host_key_path}.pub").read_text(encoding="utf-8").strip().split()[:2]
    expected_fp = hashlib.sha256(base64.b64decode(key_b64)).hexdigest()

    async def fake_ensure_fresh(endpoint: str, *, min_ttl_seconds: int = 300, force_refresh: bool = False):
        return {
            "endpoint": endpoint,
            "proxy_url": "https://scan.prod.colab.dev",
            "token": "SCAN_TOK",
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        }

    monkeypatch.setattr(bridge_module, "ensure_fresh_proxy_credentials", fake_ensure_fresh)

    # 1. Happy path + one-shot TCP callback + real ssh-keygen -F pin check.
    server_info: dict[str, Any] = {"closed": False}

    class _SimpleServer:
        sockets = [SimpleNamespace(getsockname=lambda: ("127.0.0.1", 43210))]

        def close(self) -> None:
            server_info["closed"] = True

        async def wait_closed(self) -> None:
            return None

    async def fake_start_simple(callback, host=None, port=None):
        server_info.update(callback=callback, host=host, port=port)
        return _SimpleServer()

    async def fake_run_ok(argv, **_kwargs):
        server_info["argv"] = list(argv)
        return CommandResult(0, f"[127.0.0.1]:43210 {key_type} {key_b64}\n", "")

    monkeypatch.setattr(asyncio, "start_server", fake_start_simple)
    monkeypatch.setattr(transport_module, "_run", fake_run_ok)

    ws_opened: list[str] = []

    @asynccontextmanager
    async def one_shot_ws(ws_url: str, _headers: dict[str, str]):
        ws_opened.append(ws_url)
        yield _FakeWebSocket([aiohttp.WSMessage(aiohttp.WSMsgType.CLOSE, 1000, None)])

    line, fingerprint = await bridge_module.capture_colab_host_key("m-s-scan1", ws_connector=one_shot_ws)
    assert server_info["host"] == "127.0.0.1" and server_info["port"] == 0 and server_info["closed"]
    assert server_info["argv"] == ["ssh-keyscan", "-t", "ed25519", "-p", "43210", "-T", "25", "127.0.0.1"]
    assert line == f"colab.m-s-scan1 {key_type} {key_b64}" and fingerprint == expected_fp

    class _DummyReader:
        async def read(self, _n: int) -> bytes:
            return b""

    class _DummyWriter:
        def __init__(self) -> None:
            self.closed = False

        def write(self, _data: bytes) -> None:
            pass

        async def drain(self) -> None:
            pass

        def close(self) -> None:
            self.closed = True

        async def wait_closed(self) -> None:
            pass

    w1, w2 = _DummyWriter(), _DummyWriter()
    await server_info["callback"](_DummyReader(), w1)
    await server_info["callback"](_DummyReader(), w2)
    assert len(ws_opened) == 1 and w1.closed and w2.closed

    # Error paths: comment-only -> RemoteHostKeyUnavailable, nonzero -> RemoteTransportError.
    for scan_res, expected_exc in (
        (CommandResult(0, "# comment only\n", ""), RemoteHostKeyUnavailable),
        (CommandResult(1, "[127.0.0.1]:43210 ssh-ed25519 AAAA\n", "err"), RemoteTransportError),
    ):
        monkeypatch.setattr(transport_module, "_run", lambda _a, r=scan_res, **_k: asyncio.sleep(0, result=r))
        with pytest.raises(expected_exc):
            await bridge_module.capture_colab_host_key("m-s-err")

    # 2. Python 3.12+ wait_closed safety: active handle_tcp task cancelled BEFORE server.close/wait_closed,
    #    endpoint flock held during ssh-keyscan, and task cancellation itself never deadlocks.
    events: list[str] = []
    spawned_tasks: list[asyncio.Task[Any]] = []
    ws_entered = asyncio.Event()

    class _Py312Server:
        sockets = [SimpleNamespace(getsockname=lambda: ("127.0.0.1", 44444))]

        def close(self) -> None:
            events.append("server.close")

        async def wait_closed(self) -> None:
            events.append("server.wait_closed.enter")
            for t in spawned_tasks:
                await asyncio.gather(t, return_exceptions=True)
            events.append("server.wait_closed.exit")

    @asynccontextmanager
    async def hanging_ws(_ws_url: str, _headers: dict[str, str]):
        ws_entered.set()
        try:
            await asyncio.sleep(60)
            yield None
        except asyncio.CancelledError:
            events.append("handler.cancelled")
            raise

    async def fake_start_py312(callback, host=None, port=None):
        spawned_tasks.append(asyncio.create_task(callback(_DummyReader(), _DummyWriter())))
        return _Py312Server()

    lock_held = {"locked": False}

    async def fake_run_timeout(_argv, **_kwargs):
        await asyncio.wait_for(ws_entered.wait(), timeout=1.0)
        sock_path = bridge_module.colab_control_master.socket_path_for("m-s-py312")
        probe_fd = os.open(str(sock_path.with_name(f"{sock_path.name}.lock")), os.O_RDWR)
        try:
            try:
                fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(probe_fd, fcntl.LOCK_UN)
            except BlockingIOError:
                lock_held["locked"] = True
        finally:
            os.close(probe_fd)
        raise RemoteTransportError("Remote transport timed out")

    monkeypatch.setattr(asyncio, "start_server", fake_start_py312)
    monkeypatch.setattr(transport_module, "_run", fake_run_timeout)

    with pytest.raises(RemoteHostKeyUnavailable):
        await asyncio.wait_for(bridge_module.capture_colab_host_key("m-s-py312", ws_connector=hanging_ws), timeout=2.0)
    assert lock_held["locked"] is True
    assert events.index("handler.cancelled") < events.index("server.close") < events.index("server.wait_closed.enter")

    events.clear()
    spawned_tasks.clear()
    ws_entered.clear()
    scan_started = asyncio.Event()

    async def fake_run_slow(_argv, **_kwargs):
        await asyncio.wait_for(ws_entered.wait(), timeout=1.0)
        scan_started.set()
        await asyncio.sleep(60)
        return CommandResult(0, "", "")

    monkeypatch.setattr(transport_module, "_run", fake_run_slow)
    scan_task = asyncio.create_task(bridge_module.capture_colab_host_key("m-s-py312", ws_connector=hanging_ws))
    await asyncio.wait_for(scan_started.wait(), timeout=1.0)
    scan_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(scan_task, timeout=2.0)
    assert events.index("handler.cancelled") < events.index("server.wait_closed.enter")

    # 3. Restore real transport._run and verify persist_host_key + target_host_key_is_pinned via ssh-keygen -F.
    monkeypatch.undo()
    monkeypatch.setenv("BMS_REMOTE_KNOWN_HOSTS", str(tmp_path / "known_hosts"))
    colab_conn = _colab_conn("m-s-scan1", host="scan.prod.colab.dev")
    assert await transport_module.target_host_key_is_pinned(colab_conn) is False
    await transport_module.persist_host_key(line, fingerprint)
    assert await transport_module.target_host_key_is_pinned(colab_conn) is True


@pytest.mark.asyncio
async def test_known_hosts_atomic_persist_trailing_newline_and_prune_colab_host_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    known = tmp_path / "known_hosts"
    known.write_text("[other.test]:2222 ssh-ed25519 YQ==", encoding="utf-8")
    os.chmod(known, 0o600)
    monkeypatch.setenv("BMS_REMOTE_KNOWN_HOSTS", str(known))

    key_b64 = base64.b64encode(b"colab-host-key-bytes").decode("ascii")
    fp = hashlib.sha256(b"colab-host-key-bytes").hexdigest()
    await transport_module.persist_host_key(f"colab.m-s-pin1 ssh-ed25519 {key_b64}", fp)
    assert known.read_text(encoding="utf-8").splitlines() == [
        "[other.test]:2222 ssh-ed25519 YQ==",
        f"colab.m-s-pin1 ssh-ed25519 {key_b64}",
    ]
    assert stat.S_IMODE(known.stat().st_mode) == 0o600
    assert stat.S_IMODE(known.with_name(known.name + ".lock").stat().st_mode) == 0o600
    assert not list(tmp_path.glob("*.tmp"))

    assert await transport_module.prune_colab_host_key("m-s-pin1") is True
    assert known.read_text(encoding="utf-8").splitlines() == ["[other.test]:2222 ssh-ed25519 YQ=="]
    assert await transport_module.prune_colab_host_key("m-s-pin1") is False

    monkeypatch.setattr(os, "replace", lambda _s, _d: (_ for _ in ()).throw(OSError("simulated replace failure")))
    with pytest.raises(OSError, match="simulated replace failure"):
        await transport_module.persist_host_key(f"colab.m-s-pin2 ssh-ed25519 {key_b64}", fp)
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.asyncio
async def test_control_master_locking_non_disruptive_token_rotation_and_cross_process_meta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))

    mgr_api = bridge_module.ColabControlMasterManager()
    mgr_worker = bridge_module.ColabControlMasterManager()
    conn = _colab_conn("m-s-rot1")

    cred_state = {"token": "TOK_V1", "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}

    async def fake_ensure_fresh(endpoint: str, *, min_ttl_seconds: int = 300, force_refresh: bool = False):
        return {"endpoint": endpoint, "proxy_url": "https://proxy.prod.colab.dev", "token": cred_state["token"], "expires_at": cred_state["expires_at"]}

    monkeypatch.setattr(bridge_module, "ensure_fresh_proxy_credentials", fake_ensure_fresh)

    state = {"alive": False, "spawns": 0, "exits": 0, "argvs": []}

    async def fake_spawn(argv, _env):
        state["spawns"] += 1
        state["argvs"].append(list(argv))
        await asyncio.sleep(0.02)
        sock_arg = next(a for a in argv if a.startswith("ControlPath=")).split("=", 1)[1]
        Path(sock_arg).write_text("sock", encoding="utf-8")
        state["alive"] = True
        return _FakeProc(pid=40000 + state["spawns"])

    async def fake_control_cmd(socket_path: Path, action: str, **_kw) -> int:
        if action == "check":
            return 0 if (state["alive"] and socket_path.exists()) else 255
        if action == "exit":
            state["exits"] += 1
            state["alive"] = False
            return 0
        return 255

    for mgr in (mgr_api, mgr_worker):
        monkeypatch.setattr(mgr, "_spawn_master", fake_spawn)
        monkeypatch.setattr(mgr, "_run_control_command", fake_control_cmd)

    # Concurrent callers share 1 ControlMaster; secret never enters argv; meta.json is 0600.
    sock1, sock2 = await asyncio.gather(mgr_api.ensure_master(conn), mgr_api.ensure_master(conn))
    assert sock1 == sock2 and state["spawns"] == 1
    assert stat.S_IMODE(bridge_module.control_socket_dir().stat().st_mode) == 0o700
    assert "TOK_V1" not in " ".join(state["argvs"][0])
    assert "ControlMaster=yes" in " ".join(state["argvs"][0]) and "HostKeyAlias=colab.m-s-rot1" in " ".join(state["argvs"][0])
    meta_path = mgr_api._meta_path_for(sock1)
    assert stat.S_IMODE(meta_path.stat().st_mode) == 0o600
    meta_v1 = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta_v1["pid"] == 40001 and meta_v1["pgid"] == 40001

    # Dead master triggers transparent reconnect.
    state["alive"] = False
    assert await mgr_api.ensure_master(conn) == sock1 and state["spawns"] == 2

    # Simulate token expiry: active slot holders MUST NOT be killed; recycle runs once idle.
    exits_before_rotation = state["exits"]
    expired_iso = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
    meta_v2 = json.loads(meta_path.read_text(encoding="utf-8"))
    meta_v2["token_expires_at"] = expired_iso
    meta_path.write_text(json.dumps(meta_v2), encoding="utf-8")
    mgr_api._masters["m-s-rot1"].token_expires_at = expired_iso
    cred_state["token"] = "TOK_V2"
    cred_state["expires_at"] = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()

    async with bridge_module.acquire_colab_channel_slot("m-s-rot1"):
        async with bridge_module.acquire_colab_channel_slot("m-s-rot1"):
            assert await mgr_worker.ensure_master(conn) == sock1
            assert state["spawns"] == 2 and state["exits"] == exits_before_rotation

    async with bridge_module.acquire_colab_channel_slot("m-s-rot1"):
        assert await mgr_worker.ensure_master(conn) == sock1
    assert state["exits"] == exits_before_rotation + 1 and state["spawns"] == 3
    assert json.loads(meta_path.read_text(encoding="utf-8"))["pid"] == 40003

    # API picks up Worker's new PID from meta.json without respawning.
    assert await mgr_api.ensure_master(conn) == sock1 and state["spawns"] == 3

    await mgr_worker.close_all()
    assert not sock1.exists() and not meta_path.exists()


@pytest.mark.asyncio
async def test_control_master_wedged_pgid_kill_and_spawn_readiness_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Cross-process wedged master terminated via pgid recorded in meta.json.
    mgr = bridge_module.ColabControlMasterManager()
    endpoint = "m-s-wedged"
    sock = mgr.socket_path_for(endpoint)
    sock.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    sock.write_text("stale", encoding="utf-8")
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import time; time.sleep(60)", f"ControlPath={sock}", "root@colab-runtime",
        start_new_session=True, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        stat_info = bridge_module._proc_stat_fields(proc.pid)
        assert stat_info is not None
        meta_path = mgr._meta_path_for(sock)
        bridge_module._write_private_json_atomic(
            meta_path,
            {
                "version": 1, "endpoint": endpoint, "pid": proc.pid, "pgid": proc.pid,
                "starttime": stat_info[1], "username": "root",
                "token_expires_at": datetime.now(timezone.utc).isoformat(),
                "created_at": datetime.now(timezone.utc).isoformat(), "socket_path": str(sock),
            },
        )
        monkeypatch.setattr(mgr, "_run_control_command", lambda *_a, **_kw: asyncio.sleep(0, result=255))
        await mgr.close_master(endpoint)
        assert await asyncio.wait_for(proc.wait(), timeout=3.0) != 0
        assert not sock.exists() and not meta_path.exists()
    finally:
        if proc.returncode is None:
            os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()

    # 2. Cancelling ensure_master during spawn readiness kills the spawned process group.
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))
    mgr2 = bridge_module.ColabControlMasterManager()
    monkeypatch.setattr(
        bridge_module,
        "ensure_fresh_proxy_credentials",
        lambda ep, **_kw: asyncio.sleep(
            0,
            result={"endpoint": ep, "proxy_url": "https://proxy.prod.colab.dev", "token": "TOK", "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()},
        ),
    )
    spawned_procs: list[asyncio.subprocess.Process] = []
    spawned_evt = asyncio.Event()

    async def spawn_real_sleeper(_argv, _env):
        p = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "import time; time.sleep(60)",
            start_new_session=True, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        spawned_procs.append(p)
        spawned_evt.set()
        return p

    monkeypatch.setattr(mgr2, "_spawn_master", spawn_real_sleeper)
    task = asyncio.create_task(mgr2.ensure_master(_colab_conn("m-s-cancel"), connect_timeout=30.0))
    await asyncio.wait_for(spawned_evt.wait(), timeout=2.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=3.0)
    assert len(spawned_procs) == 1 and spawned_procs[0].returncode is not None and "m-s-cancel" not in mgr2._masters


@pytest.mark.asyncio
async def test_colab_max_sessions_slot_cap_across_ssh_rsync_cross_process_and_vast_semaphore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))
    monkeypatch.setenv("BMS_COLAB_SSH_MAX_CONCURRENT", "2")
    monkeypatch.setenv("BMS_REMOTE_SSH_MAX_CONCURRENT", "1")

    # Per-endpoint semaphore isolates distinct Colab endpoints sharing a host.
    c_a = _colab_conn("ep-a", host="shared.colab.dev")
    c_b = _colab_conn("ep-b", host="shared.colab.dev")
    assert transport_module._ssh_semaphore(c_a) is not transport_module._ssh_semaphore(c_b)
    assert transport_module._ssh_semaphore(c_a) is transport_module._ssh_semaphore(c_a)

    conn = _colab_conn("m-s-cap1")
    fake_sock = tmp_path / "c" / "cm-cap.sock"
    active = max_active = ensure_active = max_ensure_active = 0

    async def fake_ensure_master(_conn: RemoteConnection) -> Path:
        nonlocal ensure_active, max_ensure_active
        ensure_active += 1
        max_ensure_active = max(max_ensure_active, ensure_active)
        await asyncio.sleep(0.02)
        ensure_active -= 1
        return fake_sock

    async def fake_run(argv, **_kwargs):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.06)
        active -= 1
        if any("quiesce" in str(p) for p in argv):
            return CommandResult(0, json.dumps({"schema": "bms.provision-transport.v1", "operation_id": "op-cap", "quiescent": True}), "")
        return CommandResult(0, "ok", "")

    monkeypatch.setattr(bridge_module.colab_control_master, "ensure_master", fake_ensure_master)
    monkeypatch.setattr(transport_module, "_run", fake_run)

    upload_file = tmp_path / "f.txt"
    upload_file.write_text("hi", encoding="utf-8")
    await asyncio.gather(
        transport_module.run_remote(conn, ["echo", "1"]),
        transport_module.rsync_to_remote(conn, upload_file, "/opt/biomodstack/in"),
        transport_module.rsync_from_remote(conn, "/opt/biomodstack/out", tmp_path / "dl1"),
        transport_module.rsync_selected_from_remote(conn, "/opt/biomodstack/out", tmp_path / "dl2", ["a.txt"], max_file_bytes=64),
        transport_module.quiesce_provision(conn, "op-cap"),
    )
    assert max_active == 2 and max_ensure_active <= 2

    # Cross-process enforcement via real child holding both slot-*.lock files.
    slot_dir = bridge_module.colab_slot_dir("m-s-cap1")
    ready_file = tmp_path / "slots-locked"
    holder_script = (
        "import fcntl, os, time\nfrom pathlib import Path\n"
        f"d = Path({str(slot_dir)!r})\n"
        "fds = [os.open(str(d / f'slot-{i}.lock'), os.O_CREAT | os.O_RDWR, 0o600) for i in range(2)]\n"
        "for fd in fds: fcntl.flock(fd, fcntl.LOCK_EX)\n"
        f"Path({str(ready_file)!r}).write_text('locked')\n"
        "time.sleep(0.25)\n"
        "for fd in fds: fcntl.flock(fd, fcntl.LOCK_UN); os.close(fd)\n"
    )
    child = await asyncio.create_subprocess_exec(sys.executable, "-c", holder_script)
    try:
        while not ready_file.exists():
            await asyncio.sleep(0.01)
        t0 = time.monotonic()
        await transport_module.run_remote(conn, ["echo", "after-child"])
        assert time.monotonic() - t0 >= 0.15
    finally:
        await child.wait()

    # Vast rsync/quiesce also respect BMS_REMOTE_SSH_MAX_CONCURRENT=1.
    vast_conn = RemoteConnection(target_id="vast:77", host="203.0.113.77", port=2222, username="root", remote_root="/opt/biomodstack")
    active = max_active = 0
    await asyncio.gather(
        transport_module.rsync_to_remote(vast_conn, upload_file, "/opt/biomodstack/x"),
        transport_module.rsync_from_remote(vast_conn, "/opt/biomodstack/x", tmp_path / "out"),
        transport_module.quiesce_provision(vast_conn, "op-cap"),
    )
    assert max_active == 1


@pytest.mark.asyncio
async def test_ensure_master_429_cooldown_401_refresh_and_transport_retry_on_master_death(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))
    monkeypatch.setenv("BMS_COLAB_429_COOLDOWN_SECONDS", "30")

    conn = _colab_conn("m-s-cd1")
    mgr = bridge_module.ColabControlMasterManager()
    refresh_log: list[bool] = []

    async def fake_ensure_fresh(endpoint: str, *, min_ttl_seconds: int = 300, force_refresh: bool = False):
        refresh_log.append(force_refresh)
        return {"endpoint": endpoint, "proxy_url": "https://proxy.prod.colab.dev", "token": f"TOK_{len(refresh_log)}", "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}

    monkeypatch.setattr(bridge_module, "ensure_fresh_proxy_credentials", fake_ensure_fresh)

    spawn_calls = 0

    async def spawn_429(_argv, _env):
        nonlocal spawn_calls
        spawn_calls += 1
        return _FakeProc(pid=51000 + spawn_calls, returncode=255, stderr_bytes=b"colab_proxy_bridge: WebSocket SSH bridge failed (HTTP 429)\n")

    monkeypatch.setattr(mgr, "_spawn_master", spawn_429)
    with pytest.raises(RemoteConnectionError, match="429"):
        await mgr.ensure_master(conn)
    with pytest.raises(RemoteConnectionError, match="429"):
        await mgr.ensure_master(conn)
    assert spawn_calls == 1  # Cooldown blocked redundant spawn.

    await mgr.close_master("m-s-cd1")
    refresh_log.clear()
    spawn_calls = 0
    alive = {"ok": False}

    async def spawn_401_then_ok(argv, _env):
        nonlocal spawn_calls
        spawn_calls += 1
        if spawn_calls == 1:
            return _FakeProc(pid=52001, returncode=255, stderr_bytes=b"colab_proxy_bridge: WebSocket SSH bridge failed (HTTP 401)\n")
        Path(next(a for a in argv if a.startswith("ControlPath=")).split("=", 1)[1]).write_text("sock", encoding="utf-8")
        alive["ok"] = True
        return _FakeProc(pid=52002)

    async def fake_ctrl(socket_path: Path, action: str, **_kw) -> int:
        if action == "check":
            return 0 if (alive["ok"] and socket_path.exists()) else 255
        alive["ok"] = False
        return 0

    monkeypatch.setattr(mgr, "_spawn_master", spawn_401_then_ok)
    monkeypatch.setattr(mgr, "_run_control_command", fake_ctrl)
    assert (await mgr.ensure_master(conn)).exists()
    assert spawn_calls == 2 and refresh_log == [False, True]
    await mgr.close_all()

    # Transport retries once if ControlMaster dies right after ensure_master.
    ensure_count = 0
    run_argvs: list[list[str]] = []

    async def fake_ensure_retry(_conn: RemoteConnection) -> Path:
        nonlocal ensure_count
        ensure_count += 1
        return tmp_path / "c" / "cm-retry.sock"

    async def fake_run_once_dead(argv, **_kwargs):
        run_argvs.append(list(argv))
        if len(run_argvs) == 1:
            return CommandResult(255, "", "Connection closed by UNKNOWN port 65535\r\n")
        return CommandResult(0, "recovered\n", "")

    monkeypatch.setattr(bridge_module.colab_control_master, "ensure_master", fake_ensure_retry)
    monkeypatch.setattr(transport_module, "_run", fake_run_once_dead)
    res = await transport_module.run_remote(conn, ["echo", "hi"])
    assert res.stdout == "recovered\n" and ensure_count == 2 and len(run_argvs) == 2
    assert "ProxyCommand=false" in run_argvs[0] and "ConnectTimeout=30" in run_argvs[0]


@pytest.mark.asyncio
async def test_long_home_control_path_within_sun_path_limit_and_percent_escaping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BMS_COLAB_CONTROL_DIR", raising=False)
    long_home = tmp_path / ("very_long_home_segment_" * 4)
    long_home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(long_home))

    short_xdg = Path("/tmp") / f"bms-xdg-{os.getpid()}"
    short_xdg.mkdir(mode=0o700, exist_ok=True)
    try:
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(short_xdg))
        mgr = bridge_module.ColabControlMasterManager()
        sock_xdg = mgr.socket_path_for("m-s-longhome")
        assert str(sock_xdg).startswith(str(short_xdg / "bms-colab"))
        assert len(str(sock_xdg).encode("utf-8")) + 18 <= 104
        assert stat.S_IMODE(sock_xdg.parent.stat().st_mode) == 0o700

        monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
        sock_tmp = mgr.socket_path_for("m-s-longhome")
        assert str(sock_tmp).startswith(f"/tmp/bms-colab-{os.getuid()}/")
        assert len(str(sock_tmp).encode("utf-8")) + 18 <= 104
        assert stat.S_IMODE(sock_tmp.parent.stat().st_mode) == 0o700
    finally:
        for p in sorted(short_xdg.rglob("*"), reverse=True):
            p.rmdir() if p.is_dir() else p.unlink(missing_ok=True)
        short_xdg.rmdir()

    pct_dir = tmp_path / "dir%25pct"
    pct_dir.mkdir(parents=True)
    key_path = _generate_ed25519_keypair(pct_dir)
    kh_path = pct_dir / "known%hosts"
    kh_path.write_text("", encoding="utf-8")
    state_path = pct_dir / "state%1.json"
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))
    monkeypatch.setenv("BMS_REMOTE_KNOWN_HOSTS", str(kh_path))

    conn = _colab_conn("m-s-pct")
    fake_pct_sock = pct_dir / "cm%1.sock"
    master_argv = bridge_module.ColabControlMasterManager().build_master_argv(
        conn, socket_path=fake_pct_sock, state_file=state_path, identity=key_path
    )
    assert "ConnectTimeout=30" in master_argv
    assert f"ControlPath={str(fake_pct_sock).replace('%', '%%')}" in master_argv
    assert f"UserKnownHostsFile={str(kh_path).replace('%', '%%')}" in master_argv
    proxy_opt = next(a for a in master_argv if a.startswith("ProxyCommand="))
    assert "dir%%25pct" in proxy_opt and "state%%1.json" in proxy_opt

    monkeypatch.setattr(bridge_module.colab_control_master, "ensure_master", lambda _c: asyncio.sleep(0, result=fake_pct_sock))
    client_argv = await transport_module._ssh_base_for_connection(conn)
    assert "ConnectTimeout=30" in client_argv and "ProxyCommand=false" in client_argv
    assert f"ControlPath={str(fake_pct_sock).replace('%', '%%')}" in client_argv
    assert f"UserKnownHostsFile={str(kh_path).replace('%', '%%')}" in client_argv


@pytest.mark.asyncio
async def test_transport_provider_registry_and_attempt_connection_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.remote_execution.executor import _connection_for_attempt

    # 1. RemoteConnection.from_target for Vast, Colab, and invalid endpoint.
    vast_target = SimpleNamespace(id="vast:9", provider="vast", provider_instance_id="9", host="203.0.113.10", port=2200, username="root", remote_root="/opt/biomodstack")
    colab_target = SimpleNamespace(id="colab:m-s-rt1", provider="colab", provider_instance_id="m-s-rt1", host="proxy.prod.colab.dev", port=443, username="root", remote_root="/opt/biomodstack")
    assert RemoteConnection.from_target(vast_target).colab_endpoint is None
    assert RemoteConnection.from_target(colab_target).colab_endpoint == "m-s-rt1"
    with pytest.raises(RemoteTransportError):
        RemoteConnection.from_target(SimpleNamespace(**{**vars(colab_target), "provider_instance_id": "../bad"}))

    # 2. Transport routes all 5 Colab ops through ControlMaster while leaving Vast untouched.
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))
    fake_sock = tmp_path / "c" / "cm-test.sock"
    ensure_calls: list[RemoteConnection] = []
    run_calls: list[list[str]] = []

    async def fake_ensure_master(connection: RemoteConnection) -> Path:
        ensure_calls.append(connection)
        return fake_sock

    async def fake_run(argv, **_kwargs):
        run_calls.append(list(argv))
        if any("quiesce" in part for part in argv):
            return CommandResult(0, json.dumps({"schema": "bms.provision-transport.v1", "operation_id": "op-1", "quiescent": True}), "")
        return CommandResult(0, "ok", "")

    monkeypatch.setattr(bridge_module.colab_control_master, "ensure_master", fake_ensure_master)
    monkeypatch.setattr(transport_module, "_run", fake_run)

    await transport_module.run_remote(RemoteConnection.from_target(vast_target), ["echo", "hi"])
    assert ensure_calls == [] and "ControlPath=none" in run_calls[-1]

    colab_conn = _colab_conn("m-s-tr1")
    src_file = tmp_path / "upload.txt"
    src_file.write_text("data", encoding="utf-8")
    await transport_module.run_remote(colab_conn, ["echo", "hello"])
    assert f"ControlPath={fake_sock}" in run_calls[-1] and "HostKeyAlias=colab.m-s-tr1" in run_calls[-1]
    await transport_module.rsync_to_remote(colab_conn, src_file, "/opt/biomodstack/in")
    assert run_calls[-1][-1] == "root@colab-runtime:/opt/biomodstack/in"
    await transport_module.rsync_from_remote(colab_conn, "/opt/biomodstack/out", tmp_path / "dl1")
    assert run_calls[-1][-2] == "root@colab-runtime:/opt/biomodstack/out/"
    await transport_module.rsync_selected_from_remote(colab_conn, "/opt/biomodstack/out", tmp_path / "dl2", ["a.txt"], max_file_bytes=1024)
    assert await transport_module.quiesce_provision(colab_conn, "op-1") is True
    assert len(ensure_calls) == 5

    # 3. Provider registry configuration, deactivation close_master, and valid shell syntax in prepare_host_runtime.
    assert providers_module.registered_providers() == ("vast", "colab", "gcp")
    with pytest.raises(ValueError):
        providers_module.get_provider("nonexistent")
    monkeypatch.setenv("BMS_COLAB_ADC_PATH", str(tmp_path / "missing.json"))
    monkeypatch.delenv("BMS_GCP_PROJECT", raising=False)
    monkeypatch.delenv("BMS_GCP_CREDENTIALS_PATH", raising=False)
    assert providers_module.configured_providers() == []
    monkeypatch.setenv("VAST_API_KEY", "vast-key")
    assert [p.name for p in providers_module.configured_providers()] == ["vast"]
    _write_adc(tmp_path, monkeypatch)
    assert [p.name for p in providers_module.configured_providers()] == ["vast", "colab"]

    expected_vast = ExecutionTargetInventoryResponse(provider="vast", available=True, credential_configured=True, message="ok", instances=[])
    monkeypatch.setattr(vast_module, "list_owned_instances", lambda: asyncio.sleep(0, result=expected_vast))
    assert await providers_module.get_provider("vast").list_owned_instances() == expected_vast

    closed: list[str] = []
    monkeypatch.setattr(bridge_module.colab_control_master, "close_master", lambda ep: (closed.append(ep), asyncio.sleep(0))[1])
    await providers_module.get_provider("colab").on_target_deactivated(colab_target)
    assert closed == ["m-s-rt1"]

    scripts: list[bytes] = []
    await providers_module.ColabProviderAdapter().prepare_host_runtime(
        colab_conn, runner=lambda _c, _a, *, input_bytes=None, timeout=30: (scripts.append(input_bytes), asyncio.sleep(0))[1]
    )
    assert len(scripts) == 1 and subprocess.run(["sh", "-n"], input=scripts[0], capture_output=True).returncode == 0

    # 4. _connection_for_attempt preserves Colab provider, endpoint, and critical runtime binding.
    job = SimpleNamespace(
        remote_attempt_id="att-123",
        provenance={
            "remote_execution_receipt": {
                "attempt_id": "att-123",
                "execution_target_id": "colab:m-s-rt1",
                "provider_instance_id": "m-s-rt1",
                "ssh_host": "proxy.prod.colab.dev",
                "ssh_port": 443,
                "ssh_username": "root",
                "remote_root": "/opt/biomodstack",
                "remote_attempt_dir": "/opt/biomodstack/attempts/att-123",
                "critical_runtime_binding": {"paths": {"runner": "/opt/r", "python": "/opt/p"}},
            }
        },
    )
    conn_att, attempt_dir = _connection_for_attempt(colab_target, job)
    assert attempt_dir == "/opt/biomodstack/attempts/att-123"
    assert conn_att.provider == "colab" and conn_att.colab_endpoint == "m-s-rt1"
    assert conn_att.runtime_binding == {"paths": {"runner": "/opt/r", "python": "/opt/p"}}


def test_colab_g4_blackwell_tier_specs_and_missing_nextflow_classification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.remote_execution import bundle, critical_runtime

    assert colab_module.COLAB_GPU_VRAM_MB["G4"] == 98304
    g4_target = SimpleNamespace(
        provider="colab",
        capabilities={"accelerator": "G4", "machine_shape": "hm"},
        provider_metadata={"colab": {"accelerator": "G4", "machine_shape": "hm"}},
    )
    monkeypatch.setattr("services.remote_execution.telemetry.remote_telemetry.read", lambda *_a, **_kw: None)
    assert bundle._target_resource_ceiling(g4_target) == (48, 160 * (1024 ** 3))

    monkeypatch.setenv("BMS_NEXTFLOW_BIN", str(tmp_path / "missing-nextflow"))
    with pytest.raises(critical_runtime.CriticalRuntimeBlocked, match="not an executable file"):
        critical_runtime.project_runtime("/opt/biomodstack", tmp_path / "staging")


@pytest.mark.asyncio
async def test_capture_colab_host_key_refreshes_proxy_token_on_429(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))
    host_key_path = _generate_ed25519_keypair(tmp_path, name="host_ed25519_429")
    key_type, key_b64 = Path(f"{host_key_path}.pub").read_text(encoding="utf-8").strip().split()[:2]
    expected_fp = hashlib.sha256(base64.b64decode(key_b64)).hexdigest()

    refresh_calls: list[bool] = []

    async def fake_ensure_fresh(endpoint: str, *, min_ttl_seconds: int = 300, force_refresh: bool = False):
        refresh_calls.append(force_refresh)
        return {
            "endpoint": endpoint,
            "proxy_url": "https://scan429.prod.colab.dev",
            "token": "FRESH_TOK" if force_refresh else "STALE_TOK",
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        }

    monkeypatch.setattr(bridge_module, "ensure_fresh_proxy_credentials", fake_ensure_fresh)

    ws_calls: list[tuple[str, bool]] = []

    @asynccontextmanager
    async def fake_open_ws(
        ws_url: str,
        _headers: dict[str, str],
        *,
        connect_timeout: float = 20.0,
        stop_event: asyncio.Event | None = None,
        retry_on_429: bool = True,
    ):
        ws_calls.append((ws_url, retry_on_429))
        if "STALE_TOK" in ws_url:
            raise aiohttp.WSServerHandshakeError(
                SimpleNamespace(real_url=ws_url),
                (),
                status=429,
                message="Too Many Requests",
            )
        yield _FakeWebSocket([aiohttp.WSMessage(aiohttp.WSMsgType.CLOSE, 1000, None)])

    monkeypatch.setattr(bridge_module, "_open_colab_websocket", fake_open_ws)

    class _DummyReader:
        async def read(self, _n: int) -> bytes:
            return b""

    class _DummyWriter:
        def write(self, _data: bytes) -> None:
            pass

        async def drain(self) -> None:
            pass

        def close(self) -> None:
            pass

        async def wait_closed(self) -> None:
            pass

    active_callback: dict[str, Any] = {}

    class _StubServer:
        sockets = [SimpleNamespace(getsockname=lambda: ("127.0.0.1", 45678))]

        def close(self) -> None:
            pass

        async def wait_closed(self) -> None:
            pass

    async def fake_start(callback, host=None, port=None):
        active_callback["fn"] = callback
        return _StubServer()

    async def fake_run(_argv, **_kwargs):
        await asyncio.create_task(active_callback["fn"](_DummyReader(), _DummyWriter()))
        if len(ws_calls) == 1:
            return CommandResult(0, "", "")
        return CommandResult(0, f"[127.0.0.1]:45678 {key_type} {key_b64}\n", "")

    monkeypatch.setattr(asyncio, "start_server", fake_start)
    monkeypatch.setattr(transport_module, "_run", fake_run)

    line, fingerprint = await bridge_module.capture_colab_host_key("m-s-scan429")
    assert line == f"colab.m-s-scan429 {key_type} {key_b64}"
    assert fingerprint == expected_fp
    assert refresh_calls == [False, True]
    assert len(ws_calls) == 2
    assert "STALE_TOK" in ws_calls[0][0] and ws_calls[0][1] is False
    assert "FRESH_TOK" in ws_calls[1][0] and ws_calls[1][1] is True


@pytest.mark.asyncio
async def test_ensure_master_force_refreshes_token_after_429_cooldown_expires(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))
    monkeypatch.setenv("BMS_COLAB_429_COOLDOWN_SECONDS", "30")

    conn = _colab_conn("m-s-cd429-refresh")
    mgr = bridge_module.ColabControlMasterManager()
    refresh_log: list[bool] = []

    async def fake_ensure_fresh(endpoint: str, *, min_ttl_seconds: int = 300, force_refresh: bool = False):
        refresh_log.append(force_refresh)
        return {
            "endpoint": endpoint,
            "proxy_url": "https://proxy.prod.colab.dev",
            "token": "FRESH_TOK" if force_refresh else "STALE_TOK",
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        }

    monkeypatch.setattr(bridge_module, "ensure_fresh_proxy_credentials", fake_ensure_fresh)

    spawn_calls = 0
    alive = {"ok": False}

    async def fake_spawn(argv, _env):
        nonlocal spawn_calls
        spawn_calls += 1
        if spawn_calls == 1:
            return _FakeProc(
                pid=53001,
                returncode=255,
                stderr_bytes=b"colab_proxy_bridge: WebSocket SSH bridge failed (HTTP 429)\n",
            )
        Path(next(a for a in argv if a.startswith("ControlPath=")).split("=", 1)[1]).write_text("sock", encoding="utf-8")
        alive["ok"] = True
        return _FakeProc(pid=53002)

    async def fake_ctrl(socket_path: Path, action: str, **_kw) -> int:
        if action == "check":
            return 0 if (alive["ok"] and socket_path.exists()) else 255
        alive["ok"] = False
        return 0

    monkeypatch.setattr(mgr, "_spawn_master", fake_spawn)
    monkeypatch.setattr(mgr, "_run_control_command", fake_ctrl)

    with pytest.raises(RemoteConnectionError, match="429"):
        await mgr.ensure_master(conn)
    assert spawn_calls == 1
    assert refresh_log == [False]

    # Expire the recorded 429 cooldown (both in-memory and persisted file) and retry.
    sock = mgr.socket_path_for("m-s-cd429-refresh")
    expired_until = time.time() - 1.0
    mgr._cooldowns["m-s-cd429-refresh"] = expired_until
    bridge_module._write_private_json_atomic(
        mgr._cooldown_path_for(sock),
        {"endpoint": "m-s-cd429-refresh", "until": expired_until, "reason": "http_429"},
    )

    result_sock = await mgr.ensure_master(conn)
    assert result_sock == sock
    assert spawn_calls == 2
    assert refresh_log == [False, False, True]
    await mgr.close_all()
