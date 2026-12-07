"""Regression tests for Slice A control-plane and launcher repairs (R1-R10)."""
from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[3]
API_ROOT = Path(__file__).resolve().parents[1]
for p in (REPO_ROOT, API_ROOT, REPO_ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import biomodstack_configuration
import biomodstack_runtime_profile as profile_mod
import biomodstack_services as services
import biomodstack_tailnet as tailnet
from scripts import biomodstack_core_runtime_controller as controller
from scripts import biomodstack_dev_sync as dev_sync
from scripts import rotate_biomodstack_logs as rotator


def test_r1_core_runtime_controller_accepts_no_deps_for_up(monkeypatch) -> None:
    parsed = controller.build_parser().parse_args(["up", "--no-deps", "bms-api"])
    assert parsed.action == "up"
    assert parsed.no_deps is True
    assert parsed.services == ["bms-api"]

    commands: list[list[str]] = []
    monkeypatch.setattr(controller, "run_preflight", lambda: {"ok": True})
    monkeypatch.setattr(controller, "compose_command", lambda *args: ["docker", "compose", *args])
    monkeypatch.setattr(
        controller,
        "run_command",
        lambda cmd, **kwargs: commands.append(list(cmd)) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )

    rc = controller.perform_once("up", ["bms-api"], no_deps=True)
    assert rc == 0
    assert commands == [["docker", "compose", "up", "-d", "--no-deps", "bms-api"]]


def test_r2_host_systemd_minknow_agent_is_accepted_on_18798(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(services, "pid_is_biomodstack_runtime_container", lambda *args, **kwargs: False)
    monkeypatch.setattr(services, "read_pid_cgroup", lambda pid: "0::/system.slice/bms-minknow-host-agent.service\n")
    monkeypatch.setattr(
        services,
        "read_pid_cmdline",
        lambda pid: "/opt/ont/minknow/ont-python/bin/python /srv/bms/scripts/bms_host_agent.py --port 18798",
    )

    matched, owner, chain = services._listener_matches_expected_owner(869691, "host-agent", tmp_path)
    assert matched is True
    assert owner == "host-systemd-minknow-agent"
    assert chain == []


def test_r2_host_agent_drops_docker_socket_and_service_routes() -> None:
    import yaml

    compose = yaml.safe_load((REPO_ROOT / "compose.core-runtime.yml").read_text(encoding="utf-8"))
    host_agent = compose["services"]["bms-host-agent"]
    sources = [v.get("source") for v in host_agent.get("volumes", []) if isinstance(v, dict)]
    assert "/var/run/docker.sock" not in sources

    template = (REPO_ROOT / "config/mk1d-reconnect/bms-reconnect-mk1d.template").read_text(encoding="utf-8")
    assert "http://127.0.0.1:18798" in template
    assert "127.0.0.1:8798" not in template

    agent_mod = importlib.import_module("bms_host_agent")
    assert not hasattr(agent_mod, "SERVICES")
    assert not hasattr(agent_mod, "run_docker")


def test_r3_fast_tailnet_route_summary_parses_serve_without_docker(monkeypatch) -> None:
    serve_json = '{"Web": {"node.example.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:18082"}}}}}'
    monkeypatch.setattr(
        tailnet.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=serve_json, stderr=""),
    )
    monkeypatch.setattr(tailnet, "runtime_frontend_port", lambda mode, project_root=None: 18082)

    summary = tailnet.fast_tailnet_route_summary()
    assert summary["available"] is True
    assert summary["selected_environment"] == "development"
    assert summary["tailnet_origin"] == "https://node.example.ts.net"


def test_r4_system_router_returns_409_on_configuration_blocked_and_guards_admin(monkeypatch) -> None:
    from routers import system as system_router

    app = FastAPI()
    app.include_router(system_router.router, prefix="/api")

    def raise_blocked(*args, **kwargs):
        raise biomodstack_configuration.ConfigurationBlocked("managed_configuration_read_only")

    monkeypatch.setattr(system_router, "save_install_profile", raise_blocked)
    monkeypatch.setattr(system_router, "save_runtime_port_settings", raise_blocked)

    client = TestClient(app)
    r1 = client.put("/api/system/install-profile", json={"data_root": "/srv/data"})
    r2 = client.put("/api/system/runtime-ports", json={"dev_web_host_port": 18082, "prod_web_host_port": 18080})
    r3 = client.put("/api/system/features", json={"features": {"bioxp": True}})

    assert r1.status_code == 409
    assert r2.status_code == 409
    assert r3.status_code == 409

    # Verify non-local admin check rejects remote callers on cleanup-work / disk-usage / db-info
    monkeypatch.setattr(system_router, "LOCAL_ADMIN_HOSTS", set())
    assert client.get("/api/system/disk-usage").status_code == 403
    assert client.post("/api/system/cleanup-work?days=30").status_code == 403
    assert client.get("/api/system/db-info").status_code == 403


def test_r5_restart_api_dev_never_touches_production_container(monkeypatch, tmp_path: Path) -> None:
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(services, "assert_runtime_listener_preflight", lambda *a, **k: calls.append(("preflight", a)))
    monkeypatch.setattr(services, "ensure_user_units", lambda *a, **k: None)
    monkeypatch.setattr(services, "service_is_active", lambda name, project_root=None: name == services.CORE_RUNTIME_SERVICE)
    monkeypatch.setattr(services, "cleanup_legacy_listener", lambda kind, *a, **k: calls.append(("cleanup", kind)))
    monkeypatch.setattr(
        services,
        "run_systemctl",
        lambda *args, **kwargs: calls.append(("systemctl", args)) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        services,
        "run_core_runtime_script",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("dev restart_api must never restart container")),
    )
    waited: list[tuple[str, float]] = []
    monkeypatch.setattr(
        services,
        "wait_for_http",
        lambda url, timeout_seconds=30.0: waited.append((url, timeout_seconds)),
    )

    services.restart_api(project_root=tmp_path, runtime_mode="dev")
    assert ("systemctl", ("start", services.API_SERVICE)) in calls
    assert waited and waited[0][1] == services.DEV_HTTP_WAIT_TIMEOUT_SECONDS


def test_r6_stop_all_proceeds_when_ensure_user_units_fails(monkeypatch, tmp_path: Path) -> None:
    stopped: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        services,
        "ensure_user_units",
        lambda *a, **k: (_ for _ in ()).throw(services.ServiceManagerError("damaged config")),
    )
    monkeypatch.setattr(services, "service_is_active", lambda *a, **k: False)
    monkeypatch.setattr(services, "listener_pids", lambda *a, **k: [])
    monkeypatch.setattr(services, "cleanup_legacy_listener", lambda *a, **k: None)
    monkeypatch.setattr(
        services,
        "run_systemctl",
        lambda *args, **kwargs: stopped.append(args) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )

    services.stop_all(project_root=tmp_path, runtime_mode="dev")
    assert ("stop", services.DEV_TARGET_UNIT, services.FRONTEND_SERVICE, services.WORKER_SERVICE) in stopped


def test_r7_dev_sync_reads_resolved_dev_db_path(monkeypatch, tmp_path: Path) -> None:
    custom_db = tmp_path / "custom-dev" / "biomodstack.db"
    monkeypatch.setattr(
        services,
        "install_profile_snapshot",
        lambda project_root=None: {"profile": {}, "resolved": {"dev_db_path": str(custom_db)}},
    )

    assert dev_sync._development_database(REPO_ROOT) == custom_db.resolve()


def test_r8_canonical_log_rotator_and_descriptor_remove_phantom_and_zombie() -> None:
    names = {p.name for p in rotator.LOG_PATHS}
    assert "workflow-adapter.log" not in names
    assert {
        "api.log",
        "worker.log",
        "frontend.log",
        "development-workflow-adapter.log",
        "production-workflow-adapter.log",
        "telemetry.log",
        "mobile-update-publisher.log",
        "core-runtime.log",
    }.issubset(names)
    assert len(services.all_runtime_log_descriptors()) == 8


def test_r10_atomworks_port_reserved_and_dev_adapter_indent_clean(monkeypatch, tmp_path: Path) -> None:
    assert profile_mod.BMS_PORT_REGISTRY["atomworks_studio"] == 18092
    assert profile_mod.RESERVED_AUXILIARY_PORTS[18092] == "AtomWorks Studio"
    assert profile_mod._escape_compat_shell_default('/tmp/$weird"path`') == '/tmp/\\$weird\\"path\\`'

    monkeypatch.setattr(
        services,
        "install_profile_snapshot",
        lambda project_root=None: {"resolved": {"data_root": str(tmp_path / "data"), "dev_data_root": str(tmp_path / "dev")}},
    )
    units = services.render_user_units(tmp_path, runtime_mode="dev")
    dev_adapter = units[services.DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE]
    for line in dev_adapter.splitlines():
        if line.strip().startswith(("MemoryHigh=", "MemoryMax=", "TasksMax=", "LimitNOFILE=")):
            assert not line.startswith(" "), f"Unexpected leading indentation: {line!r}"

