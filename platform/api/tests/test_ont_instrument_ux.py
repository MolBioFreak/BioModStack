from __future__ import annotations

import asyncio
import hashlib
import json
import socket
import sys
import urllib.error
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parent.parent
SCRIPTS_ROOT = REPO_ROOT / "scripts"

for path in (API_ROOT, SCRIPTS_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import database  # noqa: E402
from database import Base, OntProtocolOptionReceipt  # noqa: E402
from lib import ont_minknow_host  # noqa: E402
from services import host_agent_client, ont_device_control, ont_run_control  # noqa: E402


class _DummyResponse:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def __enter__(self) -> _DummyResponse:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def read(self) -> bytes:
        return self._raw


def test_ont_status_and_position_calls_use_at_least_10s_timeout(monkeypatch) -> None:
    seen: list[tuple[str, float]] = []

    def fake_urlopen(req, timeout=None):
        seen.append((req.full_url, float(timeout)))
        return _DummyResponse({"implementation_status": "configured", "live_devices": []})

    monkeypatch.setenv("BMS_HOST_AGENT_URL", "http://127.0.0.1:18798")
    monkeypatch.delenv("BMS_HOST_AGENT_TIMEOUT_SECONDS", raising=False)
    monkeypatch.setattr(host_agent_client.urllib.request, "urlopen", fake_urlopen)

    host_agent_client.get_ont_status()
    host_agent_client.get_ont_positions()
    host_agent_client.get_ont_position("MD-105428")

    assert seen == [
        ("http://127.0.0.1:18798/ont/status", 10.0),
        ("http://127.0.0.1:18798/ont/positions", 10.0),
        ("http://127.0.0.1:18798/ont/positions/MD-105428", 10.0),
    ]

    # Higher configured host-agent timeout is preserved.
    seen.clear()
    monkeypatch.setenv("BMS_HOST_AGENT_TIMEOUT_SECONDS", "18.5")
    host_agent_client.get_ont_status()
    assert seen == [("http://127.0.0.1:18798/ont/status", 18.5)]


def test_request_host_agent_distinguishes_timeout_from_connection_refused(monkeypatch) -> None:
    monkeypatch.setenv("BMS_HOST_AGENT_URL", "http://127.0.0.1:18798")

    # Direct socket.timeout / TimeoutError
    monkeypatch.setattr(
        host_agent_client.urllib.request,
        "urlopen",
        lambda req, timeout=None: (_ for _ in ()).throw(socket.timeout("timed out")),
    )
    with pytest.raises(host_agent_client.HostAgentTimeoutError):
        host_agent_client.get_ont_status()

    # URLError wrapping TimeoutError
    monkeypatch.setattr(
        host_agent_client.urllib.request,
        "urlopen",
        lambda req, timeout=None: (_ for _ in ()).throw(urllib.error.URLError(TimeoutError("read timed out"))),
    )
    with pytest.raises(host_agent_client.HostAgentTimeoutError):
        host_agent_client.get_ont_status()

    # URLError wrapping ConnectionRefusedError remains RuntimeError (not timeout)
    monkeypatch.setattr(
        host_agent_client.urllib.request,
        "urlopen",
        lambda req, timeout=None: (_ for _ in ()).throw(urllib.error.URLError(ConnectionRefusedError("refused"))),
    )
    with pytest.raises(RuntimeError) as exc_info:
        host_agent_client.get_ont_status()
    assert not isinstance(exc_info.value, TimeoutError)


def test_device_control_status_diagnostics_distinguish_timeout_unavailable_unreachable_and_configured(
    monkeypatch,
) -> None:
    monkeypatch.setenv("BMS_ONT_MINKNOW_ENABLED", "1")
    monkeypatch.setenv("BMS_HOST_AGENT_URL", "http://127.0.0.1:18798")

    expected_keys = {
        "owner",
        "analysis_owner",
        "supported_device_types",
        "implementation_status",
        "host_info",
        "disk_space",
        "live_devices",
        "fake_or_demo_devices",
        "message",
    }

    # 1. Host agent timeout
    monkeypatch.setattr(
        ont_device_control,
        "get_ont_status",
        lambda: (_ for _ in ()).throw(
            host_agent_client.HostAgentTimeoutError(url="http://127.0.0.1:18798/ont/status", timeout=10.0)
        ),
    )
    timeout_payload = ont_device_control.get_device_control_status()
    assert expected_keys.issubset(timeout_payload.keys())
    assert timeout_payload["implementation_status"] == "host_agent_timeout"
    assert timeout_payload["message"] == "MinKNOW host agent timed out while querying device status."
    assert timeout_payload["live_devices"] == []
    assert timeout_payload["fake_or_demo_devices"] is False
    assert "18798" not in str(timeout_payload)

    # 2. Host agent unavailable (connection refused)
    monkeypatch.setattr(
        ont_device_control,
        "get_ont_status",
        lambda: (_ for _ in ()).throw(RuntimeError("Connection refused")),
    )
    unavail_payload = ont_device_control.get_device_control_status()
    assert expected_keys.issubset(unavail_payload.keys())
    assert unavail_payload["implementation_status"] == "host_agent_unavailable"
    assert unavail_payload["message"] == "Local MinKNOW host agent is not reachable on this host."
    assert "Connection refused" not in str(unavail_payload)

    # 3. MinKNOW service unreachable (reported by host agent)
    monkeypatch.setattr(
        ont_device_control,
        "get_ont_status",
        lambda: {
            "implementation_status": "unreachable",
            "live_devices": [],
            "fake_or_demo_devices": False,
        },
    )
    unreachable_payload = ont_device_control.get_device_control_status()
    assert expected_keys.issubset(unreachable_payload.keys())
    assert unreachable_payload["implementation_status"] == "unreachable"
    assert unreachable_payload["message"] == "MinKNOW service is not responding."

    # 4. Configured with no positions detected
    monkeypatch.setattr(
        ont_device_control,
        "get_ont_status",
        lambda: {
            "implementation_status": "configured",
            "live_devices": [],
            "fake_or_demo_devices": False,
        },
    )
    empty_payload = ont_device_control.get_device_control_status()
    assert empty_payload["implementation_status"] == "configured"
    assert "no Mk1D or ONT positions" in empty_payload["message"]

    # 5. Configured with Mk1D detected
    monkeypatch.setattr(
        ont_device_control,
        "get_ont_status",
        lambda: {
            "implementation_status": "configured",
            "live_devices": [{"position": "MD-105428", "device_type": "mk1d"}],
            "fake_or_demo_devices": False,
        },
    )
    mk1d_payload = ont_device_control.get_device_control_status()
    assert mk1d_payload["implementation_status"] == "configured"
    assert "1 ONT position detected" in mk1d_payload["message"]
    assert "Mk1D" in mk1d_payload["message"]


def test_latest_hardware_checks_caps_stream_timeout_below_2s() -> None:
    seen_timeouts: list[float] = []
    hw_msg = NS(
        hardware_check_result=NS(
            hardware_check_id="hc-fast-1",
            state="HARDWARE_CHECK_COMPLETED",
            start_time=NS(seconds=100),
            end_time=NS(seconds=120),
            hardware_check_script_data=NS(
                overall_result=True,
                progress_percent=100,
                progress_eta_seconds=0,
                position_check_results=[
                    NS(
                        position_id="MD-105428",
                        device_type="MINION_MK1D",
                        hardware_check_result=NS(status="PASSED", failure_reason="NoError"),
                        adapter_id="",
                    )
                ],
            ),
        )
    )

    def fake_stream(count=10, _timeout=2.0):
        seen_timeouts.append(float(_timeout))
        return iter([hw_msg])

    fake_manager = NS(hardware_check=NS(stream_hardware_check_results=fake_stream))
    result = ont_minknow_host._latest_hardware_checks_by_position(fake_manager)

    assert seen_timeouts == [ont_minknow_host._HARDWARE_CHECK_STATUS_STREAM_TIMEOUT_SECONDS]
    assert seen_timeouts[0] <= 0.25
    assert result["MD-105428"]["run_id"] == "hc-fast-1"
    assert result["MD-105428"]["overall_result"] is True


def test_standalone_run_intent_and_listing_with_experiment_group_none(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "ont_standalone.db"

    async def _run() -> None:
        engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}", poolclass=NullPool)
        session_factory = sessionmaker(engine, class_=database.AsyncSession, expire_on_commit=False)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        monkeypatch.setattr(ont_run_control, "async_session", session_factory)

        now = ont_run_control._utc_now()
        snapshot = {
            "kit": "SQK-LSK114",
            "protocol_id": "sequencing/sequencing_MIN114_DNA:FLO-MIN114:SQK-LSK114",
            "output_directories": {"reads": "/tmp/ont-standalone-reads"},
            "basecalling": {"available": True, "models": []},
        }
        digest = hashlib.sha256(b"standalone-source").hexdigest()
        cap_digest = hashlib.sha256(b"standalone-cap").hexdigest()
        fc_digest = hashlib.sha256(b"standalone-fc").hexdigest()

        async with session_factory() as session:
            session.add(
                OntProtocolOptionReceipt(
                    id="rcpt-standalone-1",
                    option_id="opt-standalone-1",
                    position_id="MD-105428",
                    flow_cell_identity_sha256=fc_digest,
                    source_digest=digest,
                    capability_digest=cap_digest,
                    source_snapshot=snapshot,
                    created_at=now,
                    expires_at=now + timedelta(minutes=10),
                )
            )
            session.add(
                OntProtocolOptionReceipt(
                    id="rcpt-project-1",
                    option_id="opt-project-1",
                    position_id="MD-105428",
                    flow_cell_identity_sha256=fc_digest,
                    source_digest=digest,
                    capability_digest=cap_digest,
                    source_snapshot=snapshot,
                    created_at=now,
                    expires_at=now + timedelta(minutes=10),
                )
            )
            await session.commit()

        standalone = await ont_run_control.create_run_intent(
            "MD-105428",
            {
                "option_id": "opt-standalone-1",
                "option_receipt_id": "rcpt-standalone-1",
                "sample_id": "standalone-sample-1",
                "experiment_group": None,
            },
        )
        assert standalone["experiment_group"] is None
        assert standalone["sample_id"] == "standalone-sample-1"
        assert standalone["status"] == "armed"

        grouped = await ont_run_control.create_run_intent(
            "MD-105428",
            {
                "option_id": "opt-project-1",
                "option_receipt_id": "rcpt-project-1",
                "sample_id": "project-sample-1",
                "experiment_group": "proj-alpha",
            },
        )
        assert grouped["experiment_group"] == "proj-alpha"

        standalone_id = standalone.get("run_id") or standalone["id"]
        grouped_id = grouped.get("run_id") or grouped["id"]
        all_runs = await ont_run_control.list_instrument_runs(experiment_group=None)
        by_id = {(row.get("run_id") or row["id"]): row for row in all_runs}
        assert standalone_id in by_id
        assert by_id[standalone_id]["experiment_group"] is None
        assert grouped_id in by_id

        filtered_runs = await ont_run_control.list_instrument_runs(experiment_group="proj-alpha")
        assert [(row.get("run_id") or row["id"]) for row in filtered_runs] == [grouped_id]

        await engine.dispose()

    asyncio.run(_run())
