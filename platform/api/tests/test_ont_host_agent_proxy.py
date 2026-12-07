from __future__ import annotations

import sys
from pathlib import Path

import pytest

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parent.parent
SCRIPTS_ROOT = REPO_ROOT / "scripts"

for path in (API_ROOT, SCRIPTS_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from services import ont_device_control


def _expected_empty_flow_cell() -> dict:
    return {
        "present": False,
        "is_ctc": False,
        "has_adapter": False,
        "adapter_id": None,
        "flow_cell_id": None,
        "user_specified_flow_cell_id": None,
        "product_code": None,
        "user_specified_product_code": None,
        "sample_rate": None,
        "channel_count": None,
        "wells_per_channel": None,
        "use_count": None,
        "use_count_limit": None,
        "barcode_kit": None,
        "barcodes": [],
        "asic_version": None,
    }


def _expected_projected_device(position: str, *, device_type: str = "mk1d", device_id: str | None = None) -> dict:
    return {
        "position": position,
        "device_type": device_type,
        "device_id": device_id,
        "is_simulated": False,
        "state": None,
        "device_state": None,
        "flow_cell_connector": None,
        "running": False,
        "available_for_run": False,
        "protocol_state": None,
        "flow_cell": _expected_empty_flow_cell(),
        "temperature": None,
        "bias_voltage": None,
        "firmware_version": [],
        "current_protocol": None,
        "last_flow_cell_check": None,
        "last_hardware_check": None,
        "fake_or_demo_device": False,
    }


def test_device_status_delegates_to_host_agent_when_enabled(monkeypatch) -> None:
    monkeypatch.setenv("BMS_ONT_MINKNOW_ENABLED", "1")
    monkeypatch.setenv("BMS_HOST_AGENT_URL", "http://127.0.0.1:8798")
    monkeypatch.setattr(
        ont_device_control,
        "get_ont_status",
        lambda: {
            "implementation_status": "configured",
            "minknow": {"host": "localhost", "manager_port": 9502},
            "live_devices": [{"position": "X1", "device_type": "mk1d"}],
            "fake_or_demo_devices": False,
        },
    )
    monkeypatch.setattr(
        ont_device_control,
        "discover_minknow_devices",
        lambda: (_ for _ in ()).throw(AssertionError("API container direct MinKNOW fallback should not run when host-agent is configured")),
    )

    payload = ont_device_control.get_device_control_status()

    assert payload["owner"] == "bms_service_api"
    assert payload["analysis_owner"] == "nextflow_analysis"
    assert payload["implementation_status"] == "configured"
    assert payload["message"] == "MinKNOW is connected; 1 ONT position detected (including Mk1D)."
    assert payload["host_info"] is None
    assert payload["disk_space"] is None
    assert payload["live_devices"] == [_expected_projected_device("X1", device_type="mk1d", device_id=None)]
    assert payload["fake_or_demo_devices"] is False
    assert "localhost" not in str(payload)
    assert "9502" not in str(payload)


def test_device_status_reports_host_agent_unavailable_without_fake_devices(monkeypatch) -> None:
    monkeypatch.setenv("BMS_ONT_MINKNOW_ENABLED", "1")
    monkeypatch.setenv("BMS_HOST_AGENT_URL", "http://127.0.0.1:8798")
    monkeypatch.setattr(
        ont_device_control,
        "get_ont_status",
        lambda: (_ for _ in ()).throw(RuntimeError("connection refused")),
    )

    payload = ont_device_control.get_device_control_status()

    assert payload["implementation_status"] == "host_agent_unavailable"
    assert payload["live_devices"] == []
    assert payload["fake_or_demo_devices"] is False
    assert payload["message"] == "Local MinKNOW host agent is not reachable on this host."
    assert "connection refused" not in str(payload)


def test_host_agent_ont_run_route_delegates_to_read_only_run_observation(monkeypatch) -> None:
    import bms_host_agent  # noqa: PLC0415

    monkeypatch.setattr(
        bms_host_agent,
        "observe_ont_run",
        lambda run_id: {"status": "completed", "minknow_run_id": run_id, "output_files": {"fastq": [], "pod5": [], "bam": []}, "fake_or_demo_devices": False},
    )

    assert bms_host_agent.ont_route_payload("/ont/runs/MNK-123") == {
        "status": "completed",
        "minknow_run_id": "MNK-123",
        "output_files": {"fastq": [], "pod5": [], "bam": []},
        "fake_or_demo_devices": False,
    }


def test_host_agent_public_device_requires_literal_booleans() -> None:
    import bms_host_agent  # noqa: PLC0415

    projected = bms_host_agent._public_ont_device(
        {
            "position": "X1",
            "device_type": "mk1d",
            "running": "false",
            "available_for_run": 1,
            "flow_cell": {"present": "true"},
        }
    )

    assert projected is not None
    assert projected["running"] is False
    assert projected["available_for_run"] is False
    assert projected["flow_cell"]["present"] is False


def test_host_agent_ont_routes_return_discovery_payload(monkeypatch) -> None:
    import bms_host_agent  # noqa: PLC0415

    monkeypatch.setattr(
        bms_host_agent,
        "discover_ont_status",
        lambda: {
            "implementation_status": "configured",
            "live_devices": [
                {"position": "X1", "device_type": "mk1d"},
                {"position": "X2", "device_type": "mk1d"},
            ],
            "fake_or_demo_devices": False,
        },
    )

    expected_x1 = _expected_projected_device("X1", device_type="mk1d", device_id="X1")
    expected_x2 = _expected_projected_device("X2", device_type="mk1d", device_id="X2")

    assert bms_host_agent.ont_route_payload("/ont/status") == {
        "implementation_status": "configured",
        "host_info": None,
        "disk_space": None,
        "live_devices": [expected_x1, expected_x2],
        "fake_or_demo_devices": False,
        "message": "MinKNOW device discovery is available.",
    }
    assert bms_host_agent.ont_route_payload("/ont/positions") == {
        "positions": [expected_x1, expected_x2],
        "implementation_status": "configured",
        "fake_or_demo_devices": False,
    }
    assert bms_host_agent.ont_route_payload("/ont/positions/X2") == {
        "position": expected_x2,
        "implementation_status": "configured",
        "fake_or_demo_devices": False,
    }
    assert bms_host_agent.ont_route_payload("/ont/positions/missing") is None


def test_host_agent_protocol_options_route_returns_truthful_preflight(monkeypatch) -> None:
    import bms_host_agent  # noqa: PLC0415

    monkeypatch.setattr(
        bms_host_agent,
        "discover_ont_status",
        lambda: {
            "implementation_status": "configured",
            "live_devices": [
                {
                    "position": "X1",
                    "running": False,
                    "flow_cell": {"present": True, "product_code": "FLO-MIN114"},
                }
            ],
            "fake_or_demo_devices": False,
        },
    )
    monkeypatch.setattr(
        bms_host_agent,
        "discover_ont_protocol_options",
        lambda position, kit=None, basecalling_enabled=True, status=None: {
            "position": position,
            "kit": kit,
            "can_start": True,
            "blockers": [],
            "basecalling_enabled": basecalling_enabled,
            "fake_or_demo_devices": False,
        },
    )

    payload = bms_host_agent.ont_route_payload("/ont/positions/X1/protocol-options?kit=SQK-LSK114")

    assert payload == {
        "position": "X1",
        "kit": "SQK-LSK114",
        "can_start": True,
        "blockers": [],
        "basecalling_enabled": True,
        "fake_or_demo_devices": False,
    }


def test_host_agent_start_route_delegates_to_minknow_start(monkeypatch) -> None:
    import bms_host_agent  # noqa: PLC0415

    seen = []
    monkeypatch.setattr(bms_host_agent, "start_ont_protocol",
                        lambda position, payload: seen.append((position, payload)) or (201, {"minknow_run_id": "r1"}))

    assert bms_host_agent.ont_post_route_payload("/ont/positions/MD-105428/protocol-runs", {"confirm_start": True}) == (
        201, {"minknow_run_id": "r1"},
    )
    assert seen == [("MD-105428", {"confirm_start": True})]
    assert bms_host_agent.ont_post_route_payload("/ont/positions/MD-105428/start", {"confirm_start": True}) is None


def test_host_agent_hardware_check_route_fails_closed(monkeypatch) -> None:
    import bms_host_agent  # noqa: PLC0415
    from lib import ont_minknow_host  # noqa: PLC0415

    monkeypatch.setattr(
        ont_minknow_host,
        "build_manager",
        lambda _config: (_ for _ in ()).throw(AssertionError("unconfirmed hardware check must not construct MinKNOW Manager")),
    )

    for invalid_payload in ({}, {"confirm_hardware_check": True}, {"confirm_start": False}, {"confirm_start": "true"}, {"confirm_start": 1}):
        status, payload = bms_host_agent.ont_post_route_payload(
            "/ont/positions/MD-105428/hardware-check",
            invalid_payload,
        )
        assert status == 400, invalid_payload
        assert payload["fake_or_demo_devices"] is False
        assert "confirm_start=true" in payload["detail"]

    seen = []
    monkeypatch.setattr(
        bms_host_agent,
        "begin_ont_hardware_check",
        lambda position, payload: seen.append((position, payload)) or (
            201,
            {"hardware_check_id": "hc-99", "position": position, "status": "running", "fake_or_demo_devices": False},
        ),
    )
    status, payload = bms_host_agent.ont_post_route_payload(
        "/ont/positions/MD-105428/hardware-check",
        {"confirm_start": True},
    )
    assert status == 201
    assert payload == {"hardware_check_id": "hc-99", "position": "MD-105428", "status": "running", "fake_or_demo_devices": False}
    assert seen == [("MD-105428", {"confirm_start": True})]


def test_begin_hardware_check_never_discovers_or_constructs_minknow_manager(monkeypatch) -> None:
    from types import SimpleNamespace
    from lib import ont_minknow_host  # noqa: PLC0415

    monkeypatch.setattr(
        ont_minknow_host,
        "discover_status",
        lambda: (_ for _ in ()).throw(AssertionError("unconfirmed hardware check must not discover live state")),
    )
    monkeypatch.setattr(
        ont_minknow_host,
        "build_manager",
        lambda _config: (_ for _ in ()).throw(AssertionError("unconfirmed hardware check must not construct a manager")),
    )

    for payload in ({}, {"confirm_hardware_check": True}, {"confirm_start": False}, {"confirm_start": "true"}, {"confirm_start": 1}, {"confirm_start": None}):
        status, response = ont_minknow_host.begin_hardware_check("MD-105428", payload)
        assert status == 400, payload
        assert response["fake_or_demo_devices"] is False
        assert "confirm_start=true" in response["detail"]

    started_for: list[list[str]] = []
    fake_manager = SimpleNamespace(
        hardware_check=SimpleNamespace(
            start_hardware_check=lambda *, position_ids: started_for.append(list(position_ids))
            or SimpleNamespace(hardware_check_id="hc-real-1"),
        )
    )
    status, response = ont_minknow_host.begin_hardware_check(
        "MD-105428",
        {"confirm_start": True},
        manager_factory=lambda _cfg: fake_manager,
    )
    assert status == 201
    assert response == {
        "hardware_check_id": "hc-real-1",
        "position": "MD-105428",
        "status": "running",
        "fake_or_demo_devices": False,
    }
    assert started_for == [["MD-105428"]]


def test_normalize_minknow_run_id_histories_and_current_hardware_check() -> None:
    from lib import ont_minknow_host  # noqa: PLC0415

    class History:
        run_ids = ["protocol-1", "protocol-2"]

    class Current:
        run_id = "hardware-run"
        protocol_id = "checks/hardware_validation/hardware_check:CTC-MIN001"
        state = "0"
        phase = "0"

    assert ont_minknow_host.normalize_protocol_runs(History()) == [
        {"run_id": "protocol-1"},
        {"run_id": "protocol-2"},
    ]
    current = ont_minknow_host.normalize_current_protocol(Current())
    assert current["run_id"] == "hardware-run"
    assert current["hardware_check_like"] is True


def test_protocol_run_state_uses_protobuf_enum_name() -> None:
    from lib import ont_minknow_host  # noqa: PLC0415

    class EnumValue:
        name = "PROTOCOL_STATE_RUNNING"

    class EnumType:
        values_by_number = {2: EnumValue()}

    class Field:
        enum_type = EnumType()

    class Descriptor:
        fields_by_name = {"state": Field()}

    class Run:
        DESCRIPTOR = Descriptor()
        run_id = "run-enum"
        state = 2

    normalized = ont_minknow_host.normalize_protocol_run(Run())

    assert normalized["state"] == "PROTOCOL_STATE_RUNNING"


@pytest.mark.parametrize(
    ("raw_state", "expected"),
    [
        ("PROTOCOL_STATE_RUNNING", "active"),
        ("PROTOCOL_STATE_COMPLETED", "completed"),
        ("error_recovery_pending", "unknown"),
    ],
)
def test_observe_run_uses_only_finite_exact_state_mappings(monkeypatch, raw_state: str, expected: str) -> None:
    from lib import ont_minknow_host  # noqa: PLC0415

    monkeypatch.setattr(
        ont_minknow_host,
        "discover_status",
        lambda: {
            "implementation_status": ont_minknow_host.MINKNOW_STATUS_CONFIGURED,
            "live_devices": [
                {
                    "running": False,
                    "current_protocol": {},
                    "protocol_runs": [{"run_id": "run-exact", "state": raw_state}],
                    "acquisition_runs": [],
                }
            ],
        },
    )

    assert ont_minknow_host.observe_run("run-exact")["status"] == expected


@pytest.mark.parametrize(
    ("raw_state", "expected"),
    [
        ("running", "active"),
        ("pending", "unknown"),
        ("error_recovery_pending", "unknown"),
        ("finished", "completed"),
    ],
)
def test_current_protocol_uses_only_finite_exact_state_mappings(
    monkeypatch, raw_state: str, expected: str
) -> None:
    from lib import ont_minknow_host  # noqa: PLC0415

    monkeypatch.setattr(
        ont_minknow_host,
        "discover_status",
        lambda: {
            "implementation_status": ont_minknow_host.MINKNOW_STATUS_CONFIGURED,
            "live_devices": [
                {
                    "running": False,
                    "current_protocol": {"run_id": "run-current", "state": raw_state},
                    "protocol_runs": [],
                    "acquisition_runs": [],
                }
            ],
        },
    )

    assert ont_minknow_host.observe_run("run-current")["status"] == expected


@pytest.mark.parametrize("invalid_confirmation", [False, "false", "true", 0, 1, None])
def test_host_stop_requires_literal_true(invalid_confirmation) -> None:
    from lib import ont_minknow_host  # noqa: PLC0415

    status, _payload = ont_minknow_host.stop_protocol(
        "run-exact", {"confirm_stop": invalid_confirmation}
    )

    assert status == 400


@pytest.mark.parametrize(
    ("acquisition_state", "protocol", "expected_running"),
    [("READY", None, False), ("PROCESSING", None, True),
     ("STARTING", None, True), ("FINISHING", None, True),
     ("UNKNOWN", None, True), ("READY", {"run_id": "active-run", "state": "running"}, True)],
)
def test_host_position_service_running_is_not_acquisition_running(
    acquisition_state, protocol, expected_running,
) -> None:
    from types import SimpleNamespace
    from lib import ont_minknow_host

    def current_protocol():
        if protocol is None:
            raise RuntimeError("No current protocol")
        return protocol

    connection = SimpleNamespace(
        device=SimpleNamespace(
            get_sample_rate=lambda: {"sample_rate": 5000},
            get_flow_cell_info=lambda: {"has_flow_cell": True},
            get_device_info=lambda: {"device_type": "MINION_MK1D"},
            get_device_state=lambda: {},
        ),
        instance=SimpleNamespace(get_output_directories=lambda: {"output": "/reads"}),
        acquisition=SimpleNamespace(current_status=lambda: {"status": acquisition_state}),
        protocol=SimpleNamespace(get_current_protocol_run=current_protocol),
    )
    position = SimpleNamespace(name="MD-test", state="running", running=True, connect=lambda: connection)
    result = ont_minknow_host.normalize_position(position)
    assert result["device_type"] == "mk1d"
    assert result["state"] == acquisition_state
    assert result["running"] is expected_running
    assert result["available_for_run"] is (not expected_running)
