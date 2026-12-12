from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base, ExecutionTarget, get_session
from main import app
from services.remote_execution.contracts import ColabAccountUsage, GcpProviderConfigStatus, GcpQuotaSummary, HFAssetLinkStatus


@asynccontextmanager
async def _tailnet_client(tmp_path: Path, client_ip: str = "100.87.175.60"):
    db_path = tmp_path / "tailnet-targets.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as seed:
        seed.add(ExecutionTarget(
            id="vast:ro-1", provider="vast", provider_instance_id="ro-1",
            name="ReadOnly Worker", state="ready", active=True, host="203.0.113.10",
            port=22, username="root", remote_root="/opt/bms", capabilities={}, pricing={},
        ))
        await seed.commit()

    async def override_get_session():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app, client=(client_ip, 54321)),
            base_url="http://test",
        ) as http_client:
            yield http_client
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_tailnet_authorized_user_gets_readonly_status_and_telemetry_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("BMS_MOBILE_APK_ALLOWED_TAILSCALE_USERS", "operator@example.com")
    monkeypatch.setenv("BMS_MOBILE_APK_TRUSTED_PROXY_HOSTS", "127.0.0.1,::1,100.64.0.0/10")
    monkeypatch.delenv("BMS_TAILNET_CONTROL_ALLOWED_TAILSCALE_USERS", raising=False)
    monkeypatch.delenv("BMS_TAILNET_CONTROL_TRUSTED_PROXY_HOSTS", raising=False)

    tailnet_headers = {"Tailscale-User-Login": "operator@example.com"}

    async with _tailnet_client(tmp_path) as tailnet_client:
        res_list = await tailnet_client.get("/api/execution-targets", headers=tailnet_headers)
        assert res_list.status_code == 200
        assert [item["id"] for item in res_list.json()] == ["vast:ro-1"]

        res_one = await tailnet_client.get("/api/execution-targets/vast:ro-1", headers=tailnet_headers)
        assert res_one.status_code == 200
        assert res_one.json()["id"] == "vast:ro-1"

        with patch("routers.execution_targets.active_remote_telemetry", new=AsyncMock(return_value={"points": [], "current": None})):
            res_tel = await tailnet_client.get("/api/execution-targets/active/telemetry", headers=tailnet_headers)
            assert res_tel.status_code == 200

        with patch("services.remote_execution.hf_assets.readiness", return_value=HFAssetLinkStatus(configured=False, available=False, mode="ssh", credential_configured=False, allow_publish=False, message="Not configured")):
            res_hf = await tailnet_client.get("/api/execution-targets/providers/huggingface", headers=tailnet_headers)
            assert res_hf.status_code == 200

        with patch("routers.execution_targets.get_colab_usage", new=AsyncMock(return_value=ColabAccountUsage(available=False, credential_configured=False, auth_mode="none", message="Not configured"))):
            res_colab = await tailnet_client.get("/api/execution-targets/providers/colab/usage", headers=tailnet_headers)
            assert res_colab.status_code == 200

        with patch("routers.execution_targets.get_gcp_config", new=AsyncMock(return_value=GcpProviderConfigStatus(configured=False, available=False, quotas=GcpQuotaSummary(quotas_available=False), message="Not configured"))):
            res_gcp = await tailnet_client.get("/api/execution-targets/providers/gcp/config", headers=tailnet_headers)
            assert res_gcp.status_code == 200

        res_cat = await tailnet_client.get("/api/execution-targets/provision/catalog", headers=tailnet_headers)
        assert res_cat.status_code == 200

        for method, url, payload in (
            ("POST", "/api/execution-targets/providers/vast/refresh", None),
            ("POST", "/api/execution-targets/providers/colab/refresh", None),
            ("POST", "/api/execution-targets/providers/gcp/refresh", None),
            ("POST", "/api/execution-targets/providers/huggingface/check", {}),
            ("POST", "/api/execution-targets/activate", {"provider_instance_id": "123"}),
            ("POST", "/api/execution-targets/vast:ro-1/deactivate", None),
            ("POST", "/api/execution-targets/vast:ro-1/dismiss", None),
            ("PATCH", "/api/execution-targets/vast:ro-1/partition", {"max_vram_mb": 8000}),
            ("POST", "/api/execution-targets/providers/colab/runtimes", {"gpu": "T4", "confirm": True}),
            ("POST", "/api/execution-targets/providers/gcp/instances", {"machine_type": "n1-standard-4"}),
        ):
            res = await tailnet_client.request(method, url, json=payload, headers=tailnet_headers)
            assert res.status_code == 403, f"{method} {url} got {res.status_code}"
            assert "local requests" in res.json()["detail"]


@pytest.mark.asyncio
async def test_tailnet_unauthorized_missing_or_unconfigured_user_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("BMS_MOBILE_APK_ALLOWED_TAILSCALE_USERS", "operator@example.com")
    monkeypatch.setenv("BMS_MOBILE_APK_TRUSTED_PROXY_HOSTS", "127.0.0.1,::1,100.64.0.0/10")
    monkeypatch.delenv("BMS_TAILNET_CONTROL_ALLOWED_TAILSCALE_USERS", raising=False)
    monkeypatch.delenv("BMS_TAILNET_CONTROL_TRUSTED_PROXY_HOSTS", raising=False)

    async with _tailnet_client(tmp_path) as tailnet_client:
        r_missing = await tailnet_client.get("/api/execution-targets")
        assert r_missing.status_code == 403
        assert "local requests" in r_missing.json()["detail"]

        r_wrong = await tailnet_client.get("/api/execution-targets", headers={"Tailscale-User-Login": "other@example.com"})
        assert r_wrong.status_code == 403

        monkeypatch.delenv("BMS_MOBILE_APK_ALLOWED_TAILSCALE_USERS", raising=False)
        r_unconf = await tailnet_client.get("/api/execution-targets", headers={"Tailscale-User-Login": "operator@example.com"})
        assert r_unconf.status_code == 403

        monkeypatch.setenv("BMS_MOBILE_APK_ALLOWED_TAILSCALE_USERS", "operator@example.com")
        monkeypatch.setenv("BMS_MOBILE_APK_TRUSTED_PROXY_HOSTS", "192.0.2.1")
        r_untrusted = await tailnet_client.get("/api/execution-targets", headers={"Tailscale-User-Login": "operator@example.com"})
        assert r_untrusted.status_code == 403
