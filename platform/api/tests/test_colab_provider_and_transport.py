"""Offline unit tests for Lane 1A: Migration 53, contracts, Colab client, proxy bridge, transport, and provider registry."""
from __future__ import annotations

import ast
import asyncio
import base64
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import stat
import subprocess
import sys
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
    monkeypatch.delenv("BMS_COLAB_ADC_PATH", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.delenv("BMS_COLAB_OAUTH_TOKEN_PATH", raising=False)
    monkeypatch.delenv("BMS_COLAB_AUTH_MODE", raising=False)
    monkeypatch.delenv("BMS_COLAB_DOMAIN", raising=False)
    monkeypatch.delenv("BMS_COLAB_CLIENT_ID", raising=False)
    monkeypatch.delenv("BMS_COLAB_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("BMS_COLAB_REFRESH_TOKEN", raising=False)
    monkeypatch.delenv("BMS_COLAB_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("VAST_API_KEY", raising=False)
    monkeypatch.setenv("BMS_COLAB_PROXY_STATE_PATH", str(tmp_path / "state" / "colab-proxy-tokens.json"))
    monkeypatch.setenv("BMS_COLAB_CONTROL_DIR", str(tmp_path / "colab-ssh"))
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


# ---------------------------------------------------------------------------
# 1. Database & Migration 53
# ---------------------------------------------------------------------------


def test_migration_53_rebuilds_vast_only_table_preserving_rows_indexes_and_fks(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_pre53.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE jobs (id TEXT PRIMARY KEY)")
    migration_45.migrate(db_path)
    migration_46.migrate(db_path)

    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            """
            CREATE TABLE target_notes (
                id INTEGER PRIMARY KEY,
                target_id VARCHAR(160) NOT NULL REFERENCES execution_targets(id)
            )
            """
        )
        conn.execute(
            """
            INSERT INTO execution_targets (
                id, provider, provider_instance_id, name, state, active,
                host, port, username, remote_root, host_key_sha256,
                capabilities, pricing, provider_metadata, leased_job_id, lease_acquired_at
            ) VALUES (
                'vast:42', 'vast', '42', 'Vast Box', 'ready', 1,
                '203.0.113.5', 2222, 'root', '/opt/biomodstack', 'a' || '0',
                '{"gpu":"RTX4090"}', '{"dph":0.5}', '{"keep":true}', 'job-7', '2026-10-01 00:00:00'
            )
            """
        )
        conn.execute("INSERT INTO target_notes (id, target_id) VALUES (1, 'vast:42')")
        conn.commit()
        before_row = conn.execute("SELECT * FROM execution_targets WHERE id='vast:42'").fetchone()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO execution_targets (id, provider, provider_instance_id)
                VALUES ('colab:m-s-1', 'colab', 'm-s-1')
                """
            )

    migration_53.migrate(db_path)
    migration_53.migrate(db_path)

    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        after_row = conn.execute("SELECT * FROM execution_targets WHERE id='vast:42'").fetchone()
        assert after_row == before_row
        table_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='execution_targets'"
        ).fetchone()[0]
        assert "length(trim(provider)) > 0" in table_sql.lower()
        assert "provider in ('vast')" not in table_sql.lower()
        index_names = {
            row[1] for row in conn.execute("PRAGMA index_list('execution_targets')").fetchall()
        }
        assert "ix_execution_targets_provider_state" in index_names
        assert "ix_execution_targets_leased_job_id" in index_names

        # Uniqueness of (provider, provider_instance_id) preserved
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO execution_targets (id, provider, provider_instance_id) VALUES ('vast:dup', 'vast', '42')"
            )
        # Colab provider now allowed
        conn.execute(
            "INSERT INTO execution_targets (id, provider, provider_instance_id, name, state, active) VALUES ('colab:m-s-1', 'colab', 'm-s-1', 'Colab L4', 'discovered', 0)"
        )
        # Empty / whitespace-only provider rejected
        for bad_provider in ("", "   "):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO execution_targets (id, provider, provider_instance_id) VALUES (?, ?, 'x')",
                    (f"bad:{bad_provider}", bad_provider),
                )
        assert conn.execute("SELECT target_id FROM target_notes WHERE id=1").fetchone() == ("vast:42",)
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_migration_53_registered_in_runner_and_sqlalchemy_schema_open(tmp_path: Path) -> None:
    mig_53 = [m for m in migration_runner.MIGRATIONS if m.version == 53]
    assert len(mig_53) == 1
    assert mig_53[0].name == "enable_colab_execution_targets"
    assert mig_53[0].fn is migration_53.migrate

    db_path = tmp_path / "fresh.db"
    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            ExecutionTarget(
                id="colab:m-s-fresh",
                provider="colab",
                provider_instance_id="m-s-fresh",
                state="discovered",
                active=False,
            )
        )
        session.commit()
    with Session(engine) as session:
        session.add(
            ExecutionTarget(
                id="blank:1",
                provider="   ",
                provider_instance_id="1",
                state="discovered",
                active=False,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
    engine.dispose()

    with sqlite3.connect(db_path) as conn:
        before_schema = conn.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE tbl_name='execution_targets' ORDER BY type, name"
        ).fetchall()
    migration_53.migrate(db_path)
    with sqlite3.connect(db_path) as conn:
        after_schema = conn.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE tbl_name='execution_targets' ORDER BY type, name"
        ).fetchall()
    assert after_schema == before_schema


# ---------------------------------------------------------------------------
# 2. Contracts
# ---------------------------------------------------------------------------


def test_contracts_provider_union_and_new_strict_models() -> None:
    assert REGISTERED_PROVIDERS == ("vast", "colab")

    default_req = ExecutionTargetActivateRequest(provider_instance_id="123")
    assert default_req.provider == "vast"
    colab_req = ExecutionTargetActivateRequest(provider="colab", provider_instance_id="m-s-1")
    assert colab_req.provider == "colab"
    with pytest.raises(ValidationError):
        ExecutionTargetActivateRequest(provider="gcp", provider_instance_id="1")

    vast_discovered = DiscoveredExecutionTarget(
        provider="vast", provider_instance_id="1", provider_state="running"
    )
    assert vast_discovered.accelerator is None
    assert vast_discovered.machine_shape is None
    assert vast_discovered.notebook_url is None

    colab_discovered = DiscoveredExecutionTarget(
        provider="colab",
        provider_instance_id="m-s-abc",
        provider_state="running",
        accelerator="L4",
        machine_shape="hm",
        notebook_url="https://colab.research.google.com/#create=true",
    )
    inv = ExecutionTargetInventoryResponse(
        provider="colab",
        available=True,
        credential_configured=True,
        message="ok",
        instances=[colab_discovered],
    )
    assert inv.provider == "colab"

    now = datetime.now(timezone.utc)
    base_target = dict(
        id="colab:m-s-abc",
        provider="colab",
        provider_instance_id="m-s-abc",
        name="Colab L4",
        state="ready",
        active=True,
        host="proxy.colab.dev",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
        host_key_sha256=None,
        capabilities={},
        pricing={},
        last_error=None,
        last_seen_at=now,
        activated_at=now,
        created_at=now,
        updated_at=now,
    )
    assert ExecutionTargetResponse(**base_target).provider == "colab"
    assert ExecutionTargetDetails(**base_target).provider == "colab"

    usage = ColabAccountUsage(
        available=True,
        credential_configured=True,
        auth_mode="adc",
        current_balance=50.5,
        consumption_rate_hourly=1.96,
        assignments_count=1,
        message="ok",
    )
    assert usage.current_balance == 50.5
    with pytest.raises(ValidationError):
        ColabAccountUsage(available=True, credential_configured=True, auth_mode="adc", extra_field=1)

    create_req = ColabCreateRuntimeRequest(gpu="L4")
    assert create_req.high_mem is False
    assert create_req.confirm is False
    for gpu in ("T4", "L4", "G4", "A100", "H100"):
        assert ColabCreateRuntimeRequest(gpu=gpu, confirm=True).gpu == gpu
    for bad_gpu in ("V5E1", "V6E1", "TPU"):
        with pytest.raises(ValidationError):
            ColabCreateRuntimeRequest(gpu=bad_gpu, confirm=True)

    stop_req = ColabStopRuntimeRequest()
    assert stop_req.confirm is False

    policy = TargetPartitionPolicy(
        max_vram_mb=12288,
        reserved_vram_mb=2048,
        max_concurrent_jobs=2,
        target_vram_fill=0.85,
    )
    patch_req = TargetPartitionPatchRequest(**policy.model_dump())
    assert patch_req.max_vram_mb == 12288
    with pytest.raises(ValidationError):
        TargetPartitionPolicy(max_vram_mb=256)
    with pytest.raises(ValidationError):
        TargetPartitionPolicy(max_concurrent_jobs=65)
    with pytest.raises(ValidationError):
        TargetPartitionPolicy(target_vram_fill=1.0)


# ---------------------------------------------------------------------------
# 3. Colab Client (colab.py)
# ---------------------------------------------------------------------------


def test_colab_modules_never_import_google_auth_or_colab_cli() -> None:
    for module_path in (Path(colab_module.__file__), Path(bridge_module.__file__)):
        tree = ast.parse(module_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(("google", "colab_cli"))
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(("google", "colab_cli"))


@pytest.mark.asyncio
async def test_colab_unconfigured_and_auth_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing_adc = tmp_path / "missing-adc.json"
    monkeypatch.setenv("BMS_COLAB_ADC_PATH", str(missing_adc))
    assert colab_module.is_configured() is False

    inv = await colab_module.list_owned_instances()
    assert inv.provider == "colab"
    assert inv.available is False
    assert inv.credential_configured is False
    assert inv.instances == []

    usage = await colab_module.get_account_usage()
    assert usage.available is False
    assert usage.credential_configured is False
    assert usage.auth_mode == "adc"

    # GOOGLE_APPLICATION_CREDENTIALS fallback
    monkeypatch.delenv("BMS_COLAB_ADC_PATH")
    gac_path = tmp_path / "gac.json"
    gac_path.write_text(
        json.dumps({"type": "authorized_user", "client_id": "c", "client_secret": "s", "refresh_token": "r"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(gac_path))
    assert colab_module.is_configured() is True

    # oauth2 env mode
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS")
    monkeypatch.setenv("BMS_COLAB_ADC_PATH", str(missing_adc))
    monkeypatch.setenv("BMS_COLAB_AUTH_MODE", "oauth2")
    assert colab_module.is_configured() is False
    monkeypatch.setenv("BMS_COLAB_ACCESS_TOKEN", "oauth-direct-token")
    assert colab_module.is_configured() is True

    monkeypatch.setenv("BMS_COLAB_AUTH_MODE", "unsupported")
    assert colab_module.is_configured() is False


def test_colab_domain_strict_https_validation(monkeypatch: pytest.MonkeyPatch) -> None:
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


@pytest.mark.asyncio
async def test_colab_oauth_refresh_xssi_usage_and_error_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_adc(tmp_path, monkeypatch)
    seen_requests: list[tuple[str, str, dict[str, str], bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((request.method, str(request.url), dict(request.headers), request.content))
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(
                200,
                json={"access_token": "SUPER_SECRET_ACCESS_TOKEN", "expires_in": 3600},
            )
        if str(request.url) == "https://colab.research.google.com/tun/m/ccu-info?authuser=0":
            assert request.headers["authorization"] == "Bearer SUPER_SECRET_ACCESS_TOKEN"
            assert request.headers["x-colab-client-agent"] == "colab-cli"
            return httpx.Response(
                200,
                content=b")]}'\n" + json.dumps({"currentBalance": 95.25, "consumptionRateHourly": 1.96, "assignmentsCount": 2}).encode("utf-8"),
            )
        raise AssertionError(f"unexpected URL: {request.url}")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False),
    )

    usage = await colab_module.get_account_usage()
    assert usage.available is True
    assert usage.credential_configured is True
    assert usage.auth_mode == "adc"
    assert usage.current_balance == pytest.approx(95.25)
    assert usage.consumption_rate_hourly == pytest.approx(1.96)
    assert usage.assignments_count == 2
    serialized = usage.model_dump_json()
    for secret in ("SUPER_SECRET_ACCESS_TOKEN", "SUPER_SECRET_REFRESH_TOKEN", "SUPER_SECRET_CLIENT_SECRET"):
        assert secret not in serialized

    # Second call reuses cached OAuth access token (only 1 token refresh total)
    await colab_module.get_account_usage()
    oauth_calls = [req for req in seen_requests if req[1] == colab_module.OAUTH2_TOKEN_URL]
    assert len(oauth_calls) == 1
    form = urllib.parse.parse_qs(oauth_calls[0][3].decode("utf-8"))
    assert form["grant_type"] == ["refresh_token"]
    assert form["client_id"] == ["client-id-123"]
    assert form["client_secret"] == ["SUPER_SECRET_CLIENT_SECRET"]
    assert form["refresh_token"] == ["SUPER_SECRET_REFRESH_TOKEN"]

    # OAuth failure must never leak secrets in exception text
    colab_module.clear_access_token_cache()
    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(
                    401,
                    text="invalid_grant SUPER_SECRET_REFRESH_TOKEN SUPER_SECRET_CLIENT_SECRET",
                )
            ),
            follow_redirects=False,
        ),
    )
    with pytest.raises(colab_module.ColabInventoryError) as exc_info:
        await colab_module.get_account_usage()
    assert "SUPER_SECRET" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_colab_rejects_redirects_and_oversize_responses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_adc(tmp_path, monkeypatch)

    def redirect_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok-1", "expires_in": 3600})
        return httpx.Response(302, headers={"Location": "https://evil.example.com/steal"})

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(redirect_handler), follow_redirects=False),
    )
    with pytest.raises(colab_module.ColabInventoryError, match="redirect"):
        await colab_module.list_owned_instances()

    # Oversize response rejected
    def oversize_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok-1", "expires_in": 3600})
        return httpx.Response(200, content=b"x" * (colab_module.MAX_RESPONSE_BYTES + 128))

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(oversize_handler), follow_redirects=False),
    )
    with pytest.raises(colab_module.ColabInventoryError, match="size limit"):
        await colab_module.list_owned_instances()


@pytest.mark.asyncio
async def test_colab_list_owned_instances_filters_tpus_maps_vram_and_persists_0600_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_adc(tmp_path, monkeypatch)
    assignments_payload = {
        "assignments": [
            {
                "endpoint": "m-s-t4",
                "accelerator": "T4",
                "variant": "GPU",
                "machineShape": "DEFAULT",
                "runtimeProxyInfo": {
                    "url": "https://t4-proxy.prod.colab.dev",
                    "token": "PROXY_SECRET_T4",
                    "tokenExpiresInSeconds": 3600,
                },
            },
            {
                "endpoint": "m-s-l4",
                "accelerator": "L4",
                "variant": "GPU",
                "machineShape": "HM",
                "runtimeProxyInfo": {
                    "url": "https://l4-proxy.prod.colab.dev:8443",
                    "token": "PROXY_SECRET_L4",
                    "tokenExpiresInSeconds": 1800,
                },
            },
            {
                "endpoint": "m-s-g4",
                "accelerator": "G4",
                "variant": "GPU",
                "runtimeProxyInfo": {
                    "url": "https://g4-proxy.prod.colab.dev",
                    "token": "PROXY_SECRET_G4",
                    "tokenTtl": "3600s",
                },
            },
            {
                "endpoint": "m-s-a100",
                "accelerator": "A100",
                "variant": "GPU",
                "runtimeProxyInfo": {
                    "url": "https://a100-proxy.prod.colab.dev",
                    "token": "PROXY_SECRET_A100",
                    "tokenExpiresInSeconds": 3600,
                },
            },
            {
                "endpoint": "m-s-h100",
                "accelerator": "H100",
                "variant": "GPU",
                "runtimeProxyInfo": {
                    "url": "https://h100-proxy.prod.colab.dev",
                    "token": "PROXY_SECRET_H100",
                    "tokenExpiresInSeconds": 3600,
                },
            },
            # TPUs that MUST be filtered out
            {
                "endpoint": "m-s-v5e1",
                "accelerator": "V5E1",
                "variant": "TPU",
                "runtimeProxyInfo": {"url": "https://tpu1.prod.colab.dev", "token": "TPU_TOK_1"},
            },
            {
                "endpoint": "m-s-v6e1",
                "accelerator": "V6E1",
                "variant": 2,
                "runtimeProxyInfo": {"url": "https://tpu2.prod.colab.dev", "token": "TPU_TOK_2"},
            },
            {
                "endpoint": "m-s-tpu",
                "accelerator": "TPU",
                "variant": "GPU",
                "runtimeProxyInfo": {"url": "https://tpu3.prod.colab.dev", "token": "TPU_TOK_3"},
            },
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "ACCESS_SECRET", "expires_in": 3600})
        if str(request.url) == "https://colab.research.google.com/tun/m/assignments?authuser=0":
            return httpx.Response(
                200,
                content=b")]}'\n" + json.dumps(assignments_payload).encode("utf-8"),
            )
        raise AssertionError(f"unexpected URL: {request.url}")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False),
    )

    inventory = await colab_module.list_owned_instances()
    assert inventory.provider == "colab"
    assert inventory.available is True
    assert inventory.credential_configured is True
    by_id = {item.provider_instance_id: item for item in inventory.instances}
    assert set(by_id) == {"m-s-t4", "m-s-l4", "m-s-g4", "m-s-a100", "m-s-h100"}
    assert by_id["m-s-t4"].gpu_vram_mb == 15360
    assert by_id["m-s-t4"].host == "t4-proxy.prod.colab.dev"
    assert by_id["m-s-t4"].port == 443
    assert by_id["m-s-t4"].username == "root"
    assert by_id["m-s-t4"].provider_state == "running"
    assert by_id["m-s-t4"].gpu_name == "T4"
    assert by_id["m-s-t4"].gpu_count == 1
    assert by_id["m-s-t4"].accelerator == "T4"
    assert by_id["m-s-t4"].machine_shape == "standard"
    assert by_id["m-s-t4"].notebook_url == "https://colab.research.google.com/#create=true"
    assert by_id["m-s-t4"].raw == {}

    assert by_id["m-s-l4"].gpu_vram_mb == 23034
    assert by_id["m-s-l4"].port == 8443
    assert by_id["m-s-l4"].machine_shape == "hm"
    assert by_id["m-s-g4"].gpu_vram_mb == 24576
    assert by_id["m-s-a100"].gpu_vram_mb == 40960
    assert by_id["m-s-h100"].gpu_vram_mb == 81920

    # No secret tokens appear anywhere in returned inventory model
    dumped = inventory.model_dump_json()
    for secret in ("PROXY_SECRET", "ACCESS_SECRET", "SUPER_SECRET", "TPU_TOK"):
        assert secret not in dumped

    # Proxy tokens persisted atomically with mode 0600, TPUs excluded
    state_path = colab_module.proxy_state_path()
    assert stat.S_IMODE(state_path.stat().st_mode) == 0o600
    assert colab_module.load_proxy_credentials("m-s-l4")["token"] == "PROXY_SECRET_L4"
    assert colab_module.load_proxy_credentials("m-s-l4")["proxy_url"] == "https://l4-proxy.prod.colab.dev:8443"
    assert colab_module.load_proxy_credentials("m-s-v5e1") is None
    assert colab_module.load_proxy_credentials("m-s-v6e1") is None
    assert colab_module.load_proxy_credentials("m-s-tpu") is None

    single = await colab_module.get_owned_instance("m-s-a100")
    assert single.provider_instance_id == "m-s-a100"
    with pytest.raises(colab_module.ColabInventoryError):
        await colab_module.get_owned_instance("m-s-v5e1")


@pytest.mark.asyncio
async def test_colab_create_runtime_rejects_tpu_and_omits_shape_hm_for_l4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_adc(tmp_path, monkeypatch)
    assign_calls: list[tuple[str, dict[str, str], dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        if request.url.path == "/tun/m/assign":
            params = dict(request.url.params)
            assign_calls.append((request.method, params, dict(request.headers)))
            if request.method == "GET":
                return httpx.Response(200, content=b")]}'\n" + json.dumps({"token": "xsrf-create-1"}).encode("utf-8"))
            assert request.headers.get("x-goog-colab-token") == "xsrf-create-1"
            accel = params["accelerator"]
            ep = f"m-s-new-{accel.lower()}"
            return httpx.Response(
                200,
                content=b")]}'\n"
                + json.dumps(
                    {
                        "endpoint": ep,
                        "accelerator": accel,
                        "variant": "GPU",
                        "runtimeProxyInfo": {
                            "url": f"https://{ep}.prod.colab.dev",
                            "token": f"SECRET_PROXY_{accel}",
                            "tokenExpiresInSeconds": 3600,
                        },
                    }
                ).encode("utf-8"),
            )
        raise AssertionError(f"unexpected URL: {request.url}")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False),
    )

    # TPU accelerators rejected before any network call
    for bad_gpu in ("V5E1", "V6E1", "TPU", "tpu", "RTX4090"):
        with pytest.raises(colab_module.ColabInventoryError):
            await colab_module.create_runtime(gpu=bad_gpu, high_mem=True)
    assert assign_calls == []

    # L4 is high-mem-only: shape=hm MUST be omitted even when high_mem=True
    l4 = await colab_module.create_runtime(gpu="L4", high_mem=True, name="L4 Worker")
    assert l4.provider_instance_id == "m-s-new-l4"
    assert l4.gpu_vram_mb == 23034
    assert l4.name == "L4 Worker"
    assert l4.raw == {}
    assert "SECRET_PROXY_L4" not in l4.model_dump_json()
    assert len(assign_calls) == 2
    for method, params, _headers in assign_calls:
        assert params["accelerator"] == "L4"
        assert params["variant"] == "GPU"
        assert "shape" not in params
    assert colab_module.load_proxy_credentials("m-s-new-l4")["token"] == "SECRET_PROXY_L4"

    # A100 with high_mem=True MUST include shape=hm
    assign_calls.clear()
    a100 = await colab_module.create_runtime(gpu="A100", high_mem=True)
    assert a100.gpu_vram_mb == 40960
    assert len(assign_calls) == 2
    for _method, params, _headers in assign_calls:
        assert params["accelerator"] == "A100"
        assert params.get("shape") == "hm"

    # T4 with high_mem=False omits shape
    assign_calls.clear()
    t4 = await colab_module.create_runtime(gpu="T4", high_mem=False)
    assert t4.gpu_vram_mb == 15360
    for _method, params, _headers in assign_calls:
        assert "shape" not in params


@pytest.mark.asyncio
async def test_colab_stop_runtime_and_ensure_fresh_proxy_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_adc(tmp_path, monkeypatch)
    future_exp = (datetime.now(timezone.utc) + timedelta(seconds=900)).isoformat()
    soon_exp = (datetime.now(timezone.utc) + timedelta(seconds=120)).isoformat()
    colab_module.save_proxy_credentials(
        "m-s-fresh",
        proxy_url="https://fresh.prod.colab.dev",
        token="FRESH_TOK",
        expires_at=future_exp,
    )
    colab_module.save_proxy_credentials(
        "m-s-stale",
        proxy_url="https://stale.prod.colab.dev",
        token="OLD_STALE_TOK",
        expires_at=soon_exp,
    )

    calls: list[tuple[str, str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, dict(request.headers)))
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        if request.url.path == "/tun/m/assignments":
            return httpx.Response(
                200,
                content=b")]}'\n"
                + json.dumps(
                    {
                        "assignments": [
                            {
                                "endpoint": "m-s-stale",
                                "accelerator": "T4",
                                "variant": "GPU",
                                "runtimeProxyInfo": {
                                    "url": "https://stale.prod.colab.dev",
                                    "token": "REFRESHED_TOK",
                                    "tokenExpiresInSeconds": 3600,
                                },
                            }
                        ]
                    }
                ).encode("utf-8"),
            )
        if request.url.path == "/tun/m/unassign/m-s-stale":
            if request.method == "GET":
                return httpx.Response(200, content=b")]}'\n" + json.dumps({"token": "xsrf-stop-9"}).encode("utf-8"))
            assert request.headers.get("x-goog-colab-token") == "xsrf-stop-9"
            return httpx.Response(200, content=b")]}'\n{}")
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    monkeypatch.setattr(
        colab_module,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False),
    )

    # Fresh token returned without any HTTP calls
    cached = await colab_module.ensure_fresh_proxy_credentials("m-s-fresh", min_ttl_seconds=300)
    assert cached["token"] == "FRESH_TOK"
    assert calls == []

    # Expiring token triggers refresh and persists updated 0600 store
    refreshed = await colab_module.ensure_fresh_proxy_credentials("m-s-stale", min_ttl_seconds=300)
    assert refreshed["token"] == "REFRESHED_TOK"
    assert colab_module.load_proxy_credentials("m-s-stale")["token"] == "REFRESHED_TOK"

    # stop_runtime does GET -> POST with X-Goog-Colab-Token and removes credentials
    calls.clear()
    await colab_module.stop_runtime("m-s-stale")
    assert [(m, p) for m, p, _ in calls] == [
        ("GET", "/tun/m/unassign/m-s-stale"),
        ("POST", "/tun/m/unassign/m-s-stale"),
    ]
    assert colab_module.load_proxy_credentials("m-s-stale") is None
    assert colab_module.load_proxy_credentials("m-s-fresh")["token"] == "FRESH_TOK"


def test_proxy_token_store_validation_and_file_permissions(tmp_path: Path) -> None:
    state_path = colab_module.proxy_state_path()
    exp = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    with pytest.raises(colab_module.ColabInventoryError):
        colab_module.save_proxy_credentials("../escape", proxy_url="https://p.colab.dev", token="t", expires_at=exp)
    with pytest.raises(colab_module.ColabInventoryError):
        colab_module.save_proxy_credentials("m-s-1", proxy_url="http://insecure.colab.dev", token="t", expires_at=exp)
    colab_module.save_proxy_credentials("m-s-1", proxy_url="https://p.colab.dev", token="tok-1", expires_at=exp)
    assert stat.S_IMODE(state_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(state_path.with_name(state_path.name + ".lock").stat().st_mode) == 0o600


# ---------------------------------------------------------------------------
# 4. Colab Proxy Bridge, ControlMaster & Loopback Host Key Scan
# ---------------------------------------------------------------------------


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


def test_ws_url_headers_pubkey_derivation_and_no_token_in_argv(tmp_path: Path) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    pubkey_from_file = bridge_module.read_ssh_public_key(key_path)
    assert pubkey_from_file.startswith("ssh-ed25519 ")

    # Remove .pub and ensure ssh-keygen -y derives the same key material
    Path(f"{key_path}.pub").unlink()
    pubkey_derived = bridge_module.read_ssh_public_key(key_path)
    assert pubkey_derived.split()[:2] == pubkey_from_file.split()[:2]

    ws_url = bridge_module.build_ssh_websocket_url("https://proxy.prod.colab.dev:443", "tok+a/b=c")
    assert ws_url == (
        "wss://proxy.prod.colab.dev:443/colab/ssh"
        "?colab-runtime-proxy-token=tok%2Ba%2Fb%3Dc"
        "&colab-client-agent=colab-cli&colab-client-agent=ssh-mode-proxy"
    )
    headers = bridge_module.build_ssh_websocket_headers(pubkey_derived)
    assert headers == {
        "X-Colab-Ssh-Pubkey": pubkey_derived,
        "X-Colab-Client-Agent": "colab-cli",
    }

    mgr = bridge_module.ColabControlMasterManager()
    proxy_cmd = mgr.build_proxy_command(
        "m-s-abc",
        state_file=tmp_path / "tokens.json",
        identity=key_path,
    )
    assert "services.remote_execution.colab_proxy_bridge" in proxy_cmd
    assert "--endpoint" in proxy_cmd
    assert "--state-file" in proxy_cmd
    assert "--identity" in proxy_cmd
    assert "--token" not in proxy_cmd

    # Argparse rejects any --token flag
    with pytest.raises(SystemExit):
        bridge_module._build_arg_parser().parse_args(
            ["--endpoint", "m-s-abc", "--state-file", "x", "--identity", "y", "--token", "secret"]
        )


@pytest.mark.asyncio
async def test_run_proxy_bridge_binary_framing_over_unix_socketpair_and_secret_safe_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    state_path = colab_module.proxy_state_path()
    exp = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    colab_module.save_proxy_credentials(
        "m-s-bridge",
        proxy_url="https://bridge.prod.colab.dev",
        token="TOP_SECRET_WS_TOKEN",
        expires_at=exp,
        state_path=state_path,
    )

    captured: dict[str, Any] = {}
    fake_ws = _FakeWebSocket(
        [
            aiohttp.WSMessage(aiohttp.WSMsgType.BINARY, b"SSH-2.0-OpenSSH_9.6\r\n", None),
            aiohttp.WSMessage(aiohttp.WSMsgType.BINARY, b"\x00\x01\xffbinary", None),
            aiohttp.WSMessage(aiohttp.WSMsgType.CLOSE, 1000, None),
        ]
    )

    @asynccontextmanager
    async def fake_connector(ws_url: str, headers: dict[str, str]):
        captured["ws_url"] = ws_url
        captured["headers"] = headers
        yield fake_ws

    # OpenSSH ProxyCommand passes a bidirectional AF_UNIX socketpair as stdin & stdout
    peer_sock, bridge_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        peer_sock.sendall(b"SSH-2.0-Client\r\n")
        peer_sock.shutdown(socket.SHUT_WR)
        rc = await bridge_module.run_proxy_bridge(
            endpoint="m-s-bridge",
            state_file=state_path,
            identity=key_path,
            stdin_fd=bridge_sock.fileno(),
            stdout_fd=bridge_sock.fileno(),
            install_signals=False,
            ws_connector=fake_connector,
        )
        assert rc == 0
        bridge_sock.close()
        received = b""
        while True:
            chunk = peer_sock.recv(4096)
            if not chunk:
                break
            received += chunk
    finally:
        peer_sock.close()
        bridge_sock.close()

    assert b"".join(fake_ws.sent) == b"SSH-2.0-Client\r\n"
    assert received == b"SSH-2.0-OpenSSH_9.6\r\n\x00\x01\xffbinary"
    assert captured["ws_url"].startswith("wss://bridge.prod.colab.dev/colab/ssh?")
    assert "TOP_SECRET_WS_TOKEN" in captured["ws_url"]
    assert captured["headers"]["X-Colab-Client-Agent"] == "colab-cli"
    assert captured["headers"]["X-Colab-Ssh-Pubkey"].startswith("ssh-ed25519 ")

    # Connection errors containing the URL/token must NEVER leak to stderr
    @asynccontextmanager
    async def failing_connector(ws_url: str, _headers: dict[str, str]):
        raise RuntimeError(f"handshake failed for {ws_url}")
        yield  # pragma: no cover

    r_fd, w_fd = os.pipe()
    try:
        rc = await bridge_module.run_proxy_bridge(
            endpoint="m-s-bridge",
            state_file=state_path,
            identity=key_path,
            stdin_fd=r_fd,
            stdout_fd=w_fd,
            install_signals=False,
            ws_connector=failing_connector,
        )
    finally:
        os.close(r_fd)
        os.close(w_fd)
    assert rc == 1
    err = capsys.readouterr().err
    assert "TOP_SECRET_WS_TOKEN" not in err


def test_proxy_bridge_cli_subprocess_fails_cleanly_without_credentials(tmp_path: Path) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    api_root = Path(bridge_module.__file__).resolve().parents[2]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(api_root)
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "services.remote_execution.colab_proxy_bridge",
            "--endpoint",
            "m-s-missing",
            "--state-file",
            str(tmp_path / "missing.json"),
            "--identity",
            str(key_path),
        ],
        capture_output=True,
        text=True,
        timeout=10,
        env=env,
    )
    assert completed.returncode == 1
    assert "missing" in completed.stderr.lower()


@pytest.mark.asyncio
async def test_control_master_manager_locking_reuse_refresh_reconnect_and_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))
    mgr = bridge_module.ColabControlMasterManager()
    conn = RemoteConnection(
        target_id="colab:m-s-cm1",
        host="proxy.prod.colab.dev",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
        provider="colab",
        colab_endpoint="m-s-cm1",
    )

    # Token refresh mock
    token_exp_state = {
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        "token": "CM_SECRET_TOKEN_1",
    }
    refresh_calls = 0

    async def fake_ensure_fresh(endpoint: str, *, min_ttl_seconds: int = 300) -> dict[str, Any]:
        nonlocal refresh_calls
        refresh_calls += 1
        return {
            "endpoint": endpoint,
            "proxy_url": "https://proxy.prod.colab.dev",
            "token": token_exp_state["token"],
            "expires_at": token_exp_state["expires_at"],
        }

    monkeypatch.setattr(bridge_module, "ensure_fresh_proxy_credentials", fake_ensure_fresh)

    class _FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid
            self.returncode: int | None = None
            self.stdout = None
            self.stderr = None

        async def wait(self) -> int:
            self.returncode = 0
            return 0

    spawned_argvs: list[list[str]] = []
    alive_flag = {"alive": False}
    exited_sockets: list[Path] = []

    async def fake_spawn(argv, _env):
        spawned_argvs.append(list(argv))
        await asyncio.sleep(0.02)
        sock_arg = next(a for a in argv if a.startswith("ControlPath=")).split("=", 1)[1]
        Path(sock_arg).write_text("sock", encoding="utf-8")
        alive_flag["alive"] = True
        return _FakeProc(pid=10000 + len(spawned_argvs))

    async def fake_control_cmd(socket_path: Path, action: str, *, username: str = "root", timeout: float = 5.0) -> int:
        if action == "check":
            return 0 if (alive_flag["alive"] and socket_path.exists()) else 255
        if action == "exit":
            exited_sockets.append(socket_path)
            alive_flag["alive"] = False
            return 0
        return 255

    monkeypatch.setattr(mgr, "_spawn_master", fake_spawn)
    monkeypatch.setattr(mgr, "_run_control_command", fake_control_cmd)

    # Concurrent callers share 1 live ControlMaster via per-endpoint asyncio.Lock
    sock1, sock2 = await asyncio.gather(mgr.ensure_master(conn), mgr.ensure_master(conn))
    assert sock1 == sock2
    assert len(spawned_argvs) == 1
    assert stat.S_IMODE(bridge_module.control_socket_dir().stat().st_mode) == 0o700
    argv_joined = " ".join(spawned_argvs[0])
    assert "ControlMaster=yes" in argv_joined
    assert "HostKeyAlias=colab.m-s-cm1" in argv_joined
    assert "root@colab-runtime" in spawned_argvs[0]
    assert "CM_SECRET_TOKEN_1" not in argv_joined

    # Subsequent call reuses live master
    sock3 = await mgr.ensure_master(conn)
    assert sock3 == sock1
    assert len(spawned_argvs) == 1

    # Dead master triggers transparent reconnect
    alive_flag["alive"] = False
    sock4 = await mgr.ensure_master(conn)
    assert sock4 == sock1
    assert len(spawned_argvs) == 2

    # Expired recorded token with refreshed credential triggers clean recycle
    mgr._masters["m-s-cm1"].token_expires_at = (
        datetime.now(timezone.utc) - timedelta(seconds=10)
    ).isoformat()
    token_exp_state["token"] = "CM_SECRET_TOKEN_2"
    token_exp_state["expires_at"] = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    sock5 = await mgr.ensure_master(conn)
    assert sock5 == sock1
    assert len(spawned_argvs) == 3

    # close_all terminates master cleanly and removes socket
    await mgr.close_all()
    assert not sock1.exists()
    assert mgr._masters == {}
    assert len(exited_sockets) >= 1
    assert refresh_calls >= 4


@pytest.mark.asyncio
async def test_capture_colab_host_key_rewrites_host_token_and_pins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))
    host_key_path = _generate_ed25519_keypair(tmp_path, name="host_ed25519")
    host_pub_parts = Path(f"{host_key_path}.pub").read_text(encoding="utf-8").strip().split()
    key_type, key_b64 = host_pub_parts[0], host_pub_parts[1]
    expected_fp = hashlib.sha256(base64.b64decode(key_b64)).hexdigest()

    async def fake_ensure_fresh(endpoint: str, *, min_ttl_seconds: int = 300):
        return {
            "endpoint": endpoint,
            "proxy_url": "https://scan.prod.colab.dev",
            "token": "SCAN_SECRET_TOKEN",
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        }

    monkeypatch.setattr(bridge_module, "ensure_fresh_proxy_credentials", fake_ensure_fresh)

    server_info: dict[str, Any] = {"closed": False}

    class _FakeServer:
        sockets = [SimpleNamespace(getsockname=lambda: ("127.0.0.1", 43210))]

        def close(self) -> None:
            server_info["closed"] = True

        async def wait_closed(self) -> None:
            return None

    async def fake_start_server(callback, host=None, port=None):
        server_info["callback"] = callback
        server_info["host"] = host
        server_info["port"] = port
        return _FakeServer()

    scan_argvs: list[list[str]] = []

    async def fake_run(argv, *, timeout=60, **_kwargs):
        scan_argvs.append(list(argv))
        return CommandResult(0, f"[127.0.0.1]:43210 {key_type} {key_b64}\n", "")

    monkeypatch.setattr(asyncio, "start_server", fake_start_server)
    monkeypatch.setattr(transport_module, "_run", fake_run)

    line, fingerprint = await bridge_module.capture_colab_host_key("m-s-scan1")
    assert server_info["host"] == "127.0.0.1"
    assert server_info["port"] == 0
    assert server_info["closed"] is True
    assert scan_argvs == [["ssh-keyscan", "-t", "ed25519", "-p", "43210", "-T", "25", "127.0.0.1"]]
    assert line == f"colab.m-s-scan1 {key_type} {key_b64}"
    assert fingerprint == expected_fp

    # Exercise one-shot handle_tcp callback directly: 1st conn bridges, 2nd conn rejected
    ws_opened: list[str] = []

    @asynccontextmanager
    async def fake_ws_conn(ws_url: str, _headers: dict[str, str]):
        ws_opened.append(ws_url)
        yield _FakeWebSocket([aiohttp.WSMessage(aiohttp.WSMsgType.CLOSE, 1000, None)])

    # Re-run with fake ws_connector so handle_tcp uses it
    await bridge_module.capture_colab_host_key("m-s-scan1", ws_connector=fake_ws_conn)
    cb = server_info["callback"]

    class _DummyReader:
        async def read(self, _n: int) -> bytes:
            return b""

    class _DummyWriter:
        def __init__(self) -> None:
            self.closed = False

        def write(self, _data: bytes) -> None:
            return None

        async def drain(self) -> None:
            return None

        def close(self) -> None:
            self.closed = True

        async def wait_closed(self) -> None:
            return None

    w1, w2 = _DummyWriter(), _DummyWriter()
    await cb(_DummyReader(), w1)
    await cb(_DummyReader(), w2)
    assert len(ws_opened) == 1
    assert w1.closed and w2.closed

    # Persist host key and verify target_host_key_is_pinned uses real ssh-keygen -F
    monkeypatch.undo()  # restore real transport._run and asyncio.start_server
    monkeypatch.setenv("BMS_REMOTE_KNOWN_HOSTS", str(tmp_path / "known_hosts"))
    colab_conn = RemoteConnection(
        target_id="colab:m-s-scan1",
        host="scan.prod.colab.dev",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
        provider="colab",
        colab_endpoint="m-s-scan1",
    )
    assert await transport_module.target_host_key_is_pinned(colab_conn) is False
    await transport_module.persist_host_key(line, fingerprint)
    assert await transport_module.target_host_key_is_pinned(colab_conn) is True


# ---------------------------------------------------------------------------
# 5. Transport Colab Dispatch & Vast Preservation
# ---------------------------------------------------------------------------


def test_remote_connection_from_target_vast_and_colab() -> None:
    vast_target = SimpleNamespace(
        id="vast:9",
        provider="vast",
        provider_instance_id="9",
        host="203.0.113.10",
        port=2200,
        username="root",
        remote_root="/opt/biomodstack",
    )
    vast_conn = RemoteConnection.from_target(vast_target)
    assert vast_conn.provider == "vast"
    assert vast_conn.colab_endpoint is None

    colab_target = SimpleNamespace(
        id="colab:m-s-rt1",
        provider="colab",
        provider_instance_id="m-s-rt1",
        host="proxy.prod.colab.dev",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
    )
    colab_conn = RemoteConnection.from_target(colab_target)
    assert colab_conn.provider == "colab"
    assert colab_conn.colab_endpoint == "m-s-rt1"

    bad_colab = SimpleNamespace(
        id="colab:bad",
        provider="colab",
        provider_instance_id="../bad",
        host="proxy.prod.colab.dev",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
    )
    with pytest.raises(RemoteTransportError):
        RemoteConnection.from_target(bad_colab)


@pytest.mark.asyncio
async def test_transport_routes_colab_through_control_master_and_keeps_vast_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))
    fake_sock = tmp_path / "colab-ssh" / "cm-test.sock"
    ensure_calls: list[RemoteConnection] = []

    async def fake_ensure_master(connection: RemoteConnection) -> Path:
        ensure_calls.append(connection)
        return fake_sock

    monkeypatch.setattr(bridge_module.colab_control_master, "ensure_master", fake_ensure_master)

    run_calls: list[list[str]] = []

    async def fake_run(argv, **_kwargs):
        run_calls.append(list(argv))
        if any("quiesce" in part for part in argv):
            return CommandResult(
                0,
                json.dumps({"schema": "bms.provision-transport.v1", "operation_id": "op-1", "quiescent": True}),
                "",
            )
        return CommandResult(0, "ok", "")

    monkeypatch.setattr(transport_module, "_run", fake_run)

    # Vast path uses _ssh_base unchanged and NEVER touches colab_control_master
    vast_conn = RemoteConnection(
        target_id="vast:1",
        host="203.0.113.10",
        port=2222,
        username="root",
        remote_root="/opt/biomodstack",
    )
    await transport_module.run_remote(vast_conn, ["echo", "hi"])
    assert ensure_calls == []
    assert "ControlPath=none" in run_calls[-1]
    assert "root@203.0.113.10" in run_calls[-1]

    # Colab path multiplexes over ControlMaster for all 5 transport operations
    colab_conn = RemoteConnection(
        target_id="colab:m-s-tr1",
        host="proxy.prod.colab.dev",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
        provider="colab",
        colab_endpoint="m-s-tr1",
    )
    run_calls.clear()

    await transport_module.run_remote(colab_conn, ["echo", "hello"])
    assert "ControlMaster=no" in run_calls[-1]
    assert f"ControlPath={fake_sock}" in run_calls[-1]
    assert "HostKeyAlias=colab.m-s-tr1" in run_calls[-1]
    assert "root@colab-runtime" in run_calls[-1]

    src_file = tmp_path / "upload.txt"
    src_file.write_text("data", encoding="utf-8")
    await transport_module.rsync_to_remote(colab_conn, src_file, "/opt/biomodstack/in")
    rsh_idx = run_calls[-1].index("--rsh")
    assert f"ControlPath={fake_sock}" in run_calls[-1][rsh_idx + 1]
    assert "HostKeyAlias=colab.m-s-tr1" in run_calls[-1][rsh_idx + 1]
    assert run_calls[-1][-1] == "root@colab-runtime:/opt/biomodstack/in"

    await transport_module.rsync_from_remote(colab_conn, "/opt/biomodstack/out", tmp_path / "dl1")
    rsh_idx = run_calls[-1].index("--rsh")
    assert f"ControlPath={fake_sock}" in run_calls[-1][rsh_idx + 1]
    assert run_calls[-1][-2] == "root@colab-runtime:/opt/biomodstack/out/"

    await transport_module.rsync_selected_from_remote(
        colab_conn,
        "/opt/biomodstack/out",
        tmp_path / "dl2",
        ["a.txt"],
        max_file_bytes=1024,
    )
    rsh_idx = run_calls[-1].index("--rsh")
    assert f"ControlPath={fake_sock}" in run_calls[-1][rsh_idx + 1]
    assert run_calls[-1][-2] == "root@colab-runtime:/opt/biomodstack/out/"

    assert await transport_module.quiesce_provision(colab_conn, "op-1") is True
    assert f"ControlPath={fake_sock}" in run_calls[-1]
    assert "HostKeyAlias=colab.m-s-tr1" in run_calls[-1]
    assert "root@colab-runtime" in run_calls[-1]
    assert len(ensure_calls) == 5


# ---------------------------------------------------------------------------
# 6. Provider Registry (providers.py)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_provider_registry_adapters_configured_and_deactivation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert providers_module.registered_providers() == ("vast", "colab")
    vast_adapter = providers_module.get_provider("vast")
    colab_adapter = providers_module.get_provider("colab")
    assert isinstance(vast_adapter, providers_module.RemoteProviderAdapter)
    assert isinstance(colab_adapter, providers_module.RemoteProviderAdapter)

    with pytest.raises(ValueError):
        providers_module.get_provider("nonexistent")

    # Neither configured
    monkeypatch.setenv("BMS_COLAB_ADC_PATH", str(tmp_path / "missing.json"))
    assert providers_module.configured_providers() == []

    # Vast configured only
    monkeypatch.setenv("VAST_API_KEY", "vast-key")
    assert [p.name for p in providers_module.configured_providers()] == ["vast"]

    # Both configured
    _write_adc(tmp_path, monkeypatch)
    assert [p.name for p in providers_module.configured_providers()] == ["vast", "colab"]

    # Vast adapter delegates to vast.py untouched
    expected_vast = ExecutionTargetInventoryResponse(
        provider="vast", available=True, credential_configured=True, message="ok", instances=[]
    )
    async def fake_vast_list():
        return expected_vast
    monkeypatch.setattr(vast_module, "list_owned_instances", fake_vast_list)
    assert await vast_adapter.list_owned_instances() == expected_vast
    await vast_adapter.on_target_deactivated(SimpleNamespace(id="vast:1", provider_instance_id="1"))

    # Colab adapter builds Colab connection & closes ControlMaster on deactivation
    colab_target = SimpleNamespace(
        id="colab:m-s-deact",
        provider="colab",
        provider_instance_id="m-s-deact",
        host="proxy.prod.colab.dev",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
    )
    conn = colab_adapter.build_connection(colab_target)
    assert conn.provider == "colab"
    assert conn.colab_endpoint == "m-s-deact"

    closed: list[str] = []

    async def fake_close_master(endpoint: str) -> None:
        closed.append(endpoint)

    monkeypatch.setattr(bridge_module.colab_control_master, "close_master", fake_close_master)
    await colab_adapter.on_target_deactivated(colab_target)
    assert closed == ["m-s-deact"]


@pytest.mark.asyncio
async def test_ensure_fresh_proxy_credentials_falls_back_to_runtime_proxy_token_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_adc(tmp_path, monkeypatch)
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        if request.url.path == "/tun/m/assignments":
            return httpx.Response(
                200,
                content=b")]}'\n"
                + json.dumps(
                    {
                        "assignments": [
                            {
                                "endpoint": "m-s-fallback",
                                "accelerator": "T4",
                                "variant": "GPU",
                            }
                        ]
                    }
                ).encode("utf-8"),
            )
        if request.url.path == "/tun/m/runtime-proxy-token":
            assert request.url.params.get("endpoint") == "m-s-fallback"
            return httpx.Response(
                200,
                content=b")]}'\n"
                + json.dumps(
                    {
                        "url": "https://fb-proxy.prod.colab.dev",
                        "token": "FALLBACK_FRESH_TOKEN",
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
    creds = await colab_module.ensure_fresh_proxy_credentials("m-s-fallback")
    assert creds["token"] == "FALLBACK_FRESH_TOKEN"
    assert creds["proxy_url"] == "https://fb-proxy.prod.colab.dev"
    assert "/tun/m/runtime-proxy-token" in seen_paths


def test_proxy_token_store_concurrent_writes_are_atomic_and_0600(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    exp = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()

    def write_one(idx: int) -> None:
        colab_module.save_proxy_credentials(
            f"m-s-conc-{idx}",
            proxy_url=f"https://p{idx}.prod.colab.dev",
            token=f"CONC_TOK_{idx}",
            expires_at=exp,
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(write_one, range(12)))

    state_path = colab_module.proxy_state_path()
    assert stat.S_IMODE(state_path.stat().st_mode) == 0o600
    for idx in range(12):
        loaded = colab_module.load_proxy_credentials(f"m-s-conc-{idx}")
        assert loaded is not None
        assert loaded["token"] == f"CONC_TOK_{idx}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scan_result", "expected_exc"),
    [
        (CommandResult(0, "# comment only\n", ""), RemoteHostKeyUnavailable),
        (CommandResult(1, "[127.0.0.1]:9999 ssh-ed25519 AAAA\n", "err"), RemoteTransportError),
        ("timeout", RemoteHostKeyUnavailable),
    ],
)
async def test_capture_colab_host_key_error_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scan_result: Any,
    expected_exc: type[Exception],
) -> None:
    key_path = _generate_ed25519_keypair(tmp_path)
    monkeypatch.setenv("BMS_REMOTE_SSH_KEY", str(key_path))

    async def fake_ensure_fresh(endpoint: str, *, min_ttl_seconds: int = 300):
        return {
            "endpoint": endpoint,
            "proxy_url": "https://scan.prod.colab.dev",
            "token": "SCAN_ERR_TOKEN",
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        }

    class _FakeServer:
        sockets = [SimpleNamespace(getsockname=lambda: ("127.0.0.1", 43211))]

        def close(self) -> None:
            return None

        async def wait_closed(self) -> None:
            return None

    async def fake_start_server(_cb, host=None, port=None):
        return _FakeServer()

    async def fake_run(_argv, **_kwargs):
        if scan_result == "timeout":
            raise RemoteTransportError("Remote transport timed out")
        return scan_result

    monkeypatch.setattr(bridge_module, "ensure_fresh_proxy_credentials", fake_ensure_fresh)
    monkeypatch.setattr(asyncio, "start_server", fake_start_server)
    monkeypatch.setattr(transport_module, "_run", fake_run)

    with pytest.raises(expected_exc):
        await bridge_module.capture_colab_host_key("m-s-err")


@pytest.mark.asyncio
async def test_colab_prepare_host_runtime_writes_escaped_ldconfig_line():
    from services.remote_execution.providers import ColabProviderAdapter
    captured = []
    async def fake_runner(conn, argv, *, input_bytes=None, timeout=30):
        captured.append((argv, input_bytes))
    conn = RemoteConnection(target_id="colab:ep1", host="h1.colab.dev", port=443, username="root", remote_root="/opt/biomodstack", provider="colab", colab_endpoint="ep1")
    await ColabProviderAdapter().prepare_host_runtime(conn, runner=fake_runner)
    assert len(captured) == 1
    script = captured[0][1]
    assert b"printf '/usr/lib64-nvidia\\n' > /etc/ld.so.conf.d/00-colab-nvidia.conf\n" in script


@pytest.mark.asyncio
async def test_ssh_semaphore_isolates_colab_endpoints():
    from services.remote_execution.transport import _ssh_semaphore
    c1 = RemoteConnection(target_id="colab:ep-a", host="shared.colab.dev", port=443, username="root", remote_root="/opt/biomodstack", provider="colab", colab_endpoint="ep-a")
    c2 = RemoteConnection(target_id="colab:ep-b", host="shared.colab.dev", port=443, username="root", remote_root="/opt/biomodstack", provider="colab", colab_endpoint="ep-b")
    assert _ssh_semaphore(c1) is not _ssh_semaphore(c2)
    assert _ssh_semaphore(c1) is _ssh_semaphore(c1)


@pytest.mark.asyncio
async def test_colab_create_runtime_reconciles_and_retries_503_and_rejects_412(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_adc(tmp_path, monkeypatch)
    monkeypatch.setattr(colab_module, "_ASSIGN_RETRY_BACKOFF_SECONDS", 0.0)
    prefix = ")]}'\n"

    # Case 1: POST returns 503, GET reconcile discovers already-assigned runtime (no second POST)
    calls: list[tuple[str, str]] = []
    def handler_reconcile(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        if request.url.path == "/tun/m/assign":
            calls.append((request.method, request.headers.get("X-Goog-Colab-Token", "")))
            if request.method == "GET" and len(calls) == 1:
                return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-1"}))
            if request.method == "POST":
                return httpx.Response(503, text="Service Unavailable")
            return httpx.Response(200, text=prefix + json.dumps({
                "endpoint": "m-s-reconciled",
                "accelerator": "T4",
                "runtimeProxyInfo": {"url": "https://rec.colab.dev", "token": "ptok", "tokenExpiresInSeconds": 3600},
            }))
        raise AssertionError(f"unexpected {request.url}")

    monkeypatch.setattr(
        colab_module, "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_reconcile), follow_redirects=False),
    )
    rec = await colab_module.create_runtime(gpu="T4", high_mem=True)
    assert rec.provider_instance_id == "m-s-reconciled"
    assert calls == [("GET", ""), ("POST", "xsrf-1"), ("GET", "")]

    # Case 2: POST returns 503, GET returns fresh xsrf-b, second POST succeeds
    calls2: list[tuple[str, str]] = []
    def handler_retry(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        if request.url.path == "/tun/m/assign":
            calls2.append((request.method, request.headers.get("X-Goog-Colab-Token", "")))
            if request.method == "GET" and len(calls2) == 1:
                return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-a"}))
            if request.method == "POST" and len(calls2) == 2:
                return httpx.Response(503, text="Service Unavailable")
            if request.method == "GET" and len(calls2) == 3:
                return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-b"}))
            return httpx.Response(200, text=prefix + json.dumps({
                "endpoint": "m-s-retried",
                "accelerator": "T4",
                "runtimeProxyInfo": {"url": "https://ret.colab.dev", "token": "ptok2", "tokenExpiresInSeconds": 3600},
            }))
        raise AssertionError(f"unexpected {request.url}")

    monkeypatch.setattr(
        colab_module, "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_retry), follow_redirects=False),
    )
    ret = await colab_module.create_runtime(gpu="T4", high_mem=True)
    assert ret.provider_instance_id == "m-s-retried"
    assert calls2 == [("GET", ""), ("POST", "xsrf-a"), ("GET", ""), ("POST", "xsrf-b")]

    # Case 3: POST returns 412 -> immediate error without retry
    calls3: list[str] = []
    def handler_412(request: httpx.Request) -> httpx.Response:
        if str(request.url) == colab_module.OAUTH2_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        if request.url.path == "/tun/m/assign":
            calls3.append(request.method)
            if request.method == "GET":
                return httpx.Response(200, text=prefix + json.dumps({"token": "xsrf-412"}))
            return httpx.Response(412, text="Precondition Failed")
        raise AssertionError(f"unexpected {request.url}")

    monkeypatch.setattr(
        colab_module, "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler_412), follow_redirects=False),
    )
    with pytest.raises(colab_module.ColabInventoryError, match="too many active assignments"):
        await colab_module.create_runtime(gpu="T4", high_mem=False)
    assert calls3 == ["GET", "POST"]


def test_connection_for_attempt_preserves_colab_provider_and_endpoint() -> None:
    from types import SimpleNamespace
    from services.remote_execution.executor import _connection_for_attempt

    target = SimpleNamespace(
        id="colab:gpu-t4-hm-test",
        provider="colab",
        provider_instance_id="gpu-t4-hm-test",
        host="8080-gpu-t4-hm-test.prod.r.colab.dev",
        port=443,
        username="root",
        remote_root="/opt/biomodstack",
        capabilities={},
    )
    job = SimpleNamespace(
        remote_attempt_id="att-123",
        provenance={
            "remote_execution_receipt": {
                "attempt_id": "att-123",
                "execution_target_id": "colab:gpu-t4-hm-test",
                "provider_instance_id": "gpu-t4-hm-test",
                "ssh_host": "8080-gpu-t4-hm-test.prod.r.colab.dev",
                "ssh_port": 443,
                "ssh_username": "root",
                "remote_root": "/opt/biomodstack",
                "remote_attempt_dir": "/opt/biomodstack/attempts/att-123",
                "critical_runtime_binding": {"paths": {"runner": "/opt/r", "python": "/opt/p"}},
            }
        },
    )
    conn, attempt_dir = _connection_for_attempt(target, job)
    assert attempt_dir == "/opt/biomodstack/attempts/att-123"
    assert conn.provider == "colab"
    assert conn.colab_endpoint == "gpu-t4-hm-test"
    assert conn.runtime_binding == {"paths": {"runner": "/opt/r", "python": "/opt/p"}}
