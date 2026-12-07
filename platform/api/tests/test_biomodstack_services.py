from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import biomodstack_services as services  # noqa: E402


def owned_listener_preflight(runtime_mode: str) -> dict[str, Any]:
    specs = services._runtime_listener_specs(runtime_mode=runtime_mode)
    return {
        "ok": True,
        "status": "ok",
        "conflicts": [],
        "components": {
            str(spec["id"]): {
                "port": spec["port"],
                "checked": True,
                "ok": True,
                "status": "owned",
                "listeners": [],
            }
            for spec in specs
        },
    }


@pytest.fixture(autouse=True)
def _no_recorded_host_installation(tmp_path, monkeypatch):
    """Keep this machine's own BMS configuration out of the tests.

    Rendering units fills unset selectors from the host selectors file. On a provisioned
    machine that put the real BMS_PYTHON_ROOT into os.environ, and the temp project (which
    has no uv.lock) then failed against that managed environment. The config folder also
    holds optional service descriptors that add units.
    """
    import biomodstack_runtime_profile as runtime_profile
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "host-config"))
    monkeypatch.setattr(runtime_profile, "load_host_selectors", lambda: {})
    for key in runtime_profile.HOST_SELECTOR_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_launch_preferences_default_to_browser_and_auto_open(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    prefs = services.load_launch_preferences()

    assert prefs == {
        "default_surface": services.BROWSER_LAUNCH_SURFACE,
        "auto_open_hosted_web_on_start": True,
    }


def test_launch_preferences_normalize_invalid_surface_to_browser(tmp_path: Path, monkeypatch) -> None:
    config_home = tmp_path / "config"
    prefs_path = config_home / "biomodstack" / "launch_preferences.json"
    prefs_path.parent.mkdir(parents=True, exist_ok=True)
    prefs_path.write_text(
        '{"default_surface": "sideways", "auto_open_hosted_web_on_start": false}',
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))

    prefs = services.load_launch_preferences()

    assert prefs == {
        "default_surface": services.BROWSER_LAUNCH_SURFACE,
        "auto_open_hosted_web_on_start": False,
    }


def test_resolve_runtime_mode_defaults_to_container_when_unset(monkeypatch) -> None:
    monkeypatch.delenv("BMS_RUNTIME_MODE", raising=False)

    assert services.resolve_runtime_mode() == services.CONTAINER_RUNTIME_MODE


def test_runtime_descriptor_for_dev_mode(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "repo"
    monkeypatch.setattr(
        services,
        "service_is_active",
        lambda name, project_root=None: name in {
            services.TELEMETRY_SERVICE,
            services.DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE,
            services.API_SERVICE,
            services.WORKER_SERVICE,
            services.FRONTEND_SERVICE,
        },
    )
    monkeypatch.setattr(services, "url_is_ready", lambda url, timeout_seconds=2.0: True)
    monkeypatch.setattr(
        services,
        "runtime_listener_preflight",
        lambda *args, **kwargs: owned_listener_preflight("dev"),
    )
    monkeypatch.setattr(
        services,
        "runtime_api_listener_ownership",
        lambda *args, **kwargs: {
            "port": services.DEV_API_PORT,
            "checked": True,
            "ok": True,
            "status": "owned",
            "listeners": [],
        },
    )
    monkeypatch.setattr(
        services,
        "load_launch_preferences",
        lambda: {
            "default_surface": services.BROWSER_LAUNCH_SURFACE,
            "auto_open_hosted_web_on_start": True,
        },
    )

    descriptor = services.runtime_descriptor(project_root=project_root, runtime_mode="dev")

    assert descriptor["runtime_mode"] == "dev"
    assert descriptor["runtime_active"] is True
    assert descriptor["runtime_ready"] is True
    expected_api_port = services.runtime_api_port("dev", project_root=project_root)
    assert descriptor["api_url"] == f"http://127.0.0.1:{expected_api_port}"
    assert descriptor["frontend_url"] == "http://127.0.0.1:18082/"
    assert descriptor["browser_url"] == "http://127.0.0.1:18082/"
    assert descriptor["router_basename"] == "/"
    assert descriptor["supported_launch_surfaces"] == ["browser", "desktop", "panel", "none"]
    assert descriptor["services"] == [
        {"name": services.DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE, "active": True},
        {"name": services.API_SERVICE, "active": True},
        {"name": services.WORKER_SERVICE, "active": True},
        {"name": services.FRONTEND_SERVICE, "active": True},
    ]


def test_runtime_descriptor_for_container_mode(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "repo"
    monkeypatch.setattr(services, "docker_compose_service_is_running", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        services,
        "service_is_active",
        lambda name, project_root=None: name in {services.TELEMETRY_SERVICE, services.WORKFLOW_ADAPTER_SERVICE, services.CORE_RUNTIME_SERVICE},
    )
    monkeypatch.setattr(services, "url_is_ready", lambda url, timeout_seconds=2.0: True)
    monkeypatch.setattr(
        services,
        "load_launch_preferences",
        lambda: {
            "default_surface": services.BROWSER_LAUNCH_SURFACE,
            "auto_open_hosted_web_on_start": True,
        },
    )
    monkeypatch.setattr(
        services,
        "install_profile_snapshot",
        lambda profile=None, project_root=None: {
            "profile_path": "/home/example/.config/biomodstack/install_profile.json",
            "compat_env_path": "/home/example/.biomodstack/env.sh",
            "core_runtime_env_path": "/home/example/.config/biomodstack/core-runtime.env",
            "profile": {"data_root": "/srv/biomodstack"},
            "resolved": {
                "data_root": "/srv/biomodstack",
                "db_path": "/srv/biomodstack/biomodstack.db",
            },
        },
        raising=False,
    )
    monkeypatch.setattr(services, "launcher_panel_available", lambda project_root=None: True, raising=False)
    monkeypatch.setattr(
        services,
        "runtime_listener_preflight",
        lambda *args, **kwargs: owned_listener_preflight("container"),
    )
    monkeypatch.setattr(
        services,
        "runtime_api_listener_ownership",
        lambda project_root, runtime_mode: owned_listener_preflight("container")["components"]["api"],
        raising=False,
    )

    descriptor = services.runtime_descriptor(project_root=project_root, runtime_mode="container")

    assert descriptor["runtime_mode"] == "container"
    assert descriptor["runtime_active"] is True
    assert descriptor["runtime_ready"] is True
    assert descriptor["frontend_url"] == "http://127.0.0.1:18080/bms/"
    assert descriptor["browser_url"] == "http://127.0.0.1:18080/bms/"
    assert descriptor["router_basename"] == "/bms/"
    assert descriptor["services"] == [
        {"name": services.WORKFLOW_ADAPTER_SERVICE, "active": True},
        {"name": services.CORE_RUNTIME_SERVICE, "active": True},
    ]
    assert descriptor["health"] == {
        "adapter_ready": True,
        "api_ready": True,
        "frontend_ready": True,
    }
    assert descriptor["logs"] == [
        {
            "id": "api",
            "label": "API backend log",
            "path": "docker:biomodstack-api",
            "fallback_path": str(services.API_LOG),
        },
        {
            "id": "worker",
            "label": "Background worker log",
            "path": "docker:biomodstack-worker",
            "fallback_path": str(services.WORKER_LOG),
        },
        {
            "id": "frontend",
            "label": "Frontend/web log",
            "path": "docker:biomodstack-web",
            "fallback_path": str(services.FRONTEND_LOG),
        },
        {
            "id": "workflow-adapter",
            "label": "Production workflow adapter log",
            "path": str(services.WORKFLOW_ADAPTER_LOG),
        },
        {
            "id": "core-runtime",
            "label": "Container runtime log",
            "path": str(services.CORE_RUNTIME_LOG),
        }
    ]
    assert descriptor["install_profile"]["profile"]["data_root"] == "/srv/biomodstack"
    assert descriptor["paths"]["data_root"] == "/srv/biomodstack"
    assert descriptor["paths"]["db_path"] == "/srv/biomodstack/biomodstack.db"
    assert descriptor["launcher_panel_available"] is True


def test_runtime_descriptor_container_rejects_legacy_api_listener(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "repo"
    monkeypatch.setattr(services, "docker_compose_service_is_running", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        services,
        "service_is_active",
        lambda name, project_root=None: name in {services.TELEMETRY_SERVICE, services.WORKFLOW_ADAPTER_SERVICE, services.CORE_RUNTIME_SERVICE},
    )
    monkeypatch.setattr(services, "url_is_ready", lambda url, timeout_seconds=2.0: True)
    monkeypatch.setattr(
        services,
        "runtime_api_listener_ownership",
        lambda project_root=None, runtime_mode=None: {
            "port": services.API_PORT,
            "checked": True,
            "ok": False,
            "status": "wrong-owner",
            "listeners": [{"pid": 9100, "owner": "legacy-dev-api", "matched_chain": [9101, 9102]}],
        },
    )

    descriptor = services.runtime_descriptor(project_root=project_root, runtime_mode="container")

    assert descriptor["health"]["api_ready"] is False
    assert descriptor["runtime_ready"] is False
    assert descriptor["runtime_active"] is True
    assert descriptor["runtime_ownership"]["api"]["status"] == "wrong-owner"
    assert descriptor["runtime_ownership"]["api"]["listeners"][0]["owner"] == "legacy-dev-api"


def test_runtime_descriptor_does_not_report_ready_without_verified_listener_owner(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project_root = tmp_path / "repo"
    monkeypatch.setattr(services, "docker_compose_service_is_running", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        services,
        "service_is_active",
        lambda name, project_root=None: name in {services.TELEMETRY_SERVICE, services.WORKFLOW_ADAPTER_SERVICE, services.CORE_RUNTIME_SERVICE},
    )
    monkeypatch.setattr(services, "url_is_ready", lambda url, timeout_seconds=2.0: True)
    monkeypatch.setattr(
        services,
        "runtime_listener_preflight",
        lambda *args, **kwargs: owned_listener_preflight("container"),
    )
    monkeypatch.setattr(
        services,
        "runtime_api_listener_ownership",
        lambda *args, **kwargs: {
            "port": services.API_PORT,
            "checked": False,
            "ok": None,
            "status": "no-listener",
            "listeners": [],
        },
    )

    descriptor = services.runtime_descriptor(project_root=project_root, runtime_mode="container")

    assert descriptor["health"]["api_ready"] is False
    api_component = descriptor["component_readiness"]["api"]
    assert api_component["required"] is True
    assert api_component["ready"] is False
    assert api_component["http_ready"] is True
    assert api_component["owner_verified"] is False
    assert api_component["state"] == "inactive"
    assert api_component["diagnostic"]["code"] == "no-listener"
    assert api_component["port"] == services.API_PORT
    assert api_component["listeners"] == []
    assert descriptor["runtime_ready"] is False
    assert descriptor["runtime_active"] is True


def test_container_frontend_url_honors_install_profile_web_host_port(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "repo"
    monkeypatch.setattr(
        services,
        "install_profile_snapshot",
        lambda profile=None, project_root=None: {"resolved": {"web_host_port": 18880}},
        raising=False,
    )

    assert services.runtime_frontend_url("container", project_root=project_root) == "http://127.0.0.1:18880/bms/"
    assert services.runtime_frontend_url("dev", project_root=project_root) == "http://127.0.0.1:18082/"


def test_runtime_frontend_urls_honor_configured_dev_and_prod_ports(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "repo"
    monkeypatch.setattr(
        services,
        "install_profile_snapshot",
        lambda profile=None, project_root=None: {"resolved": {"dev_web_host_port": 18882, "web_host_port": 18880}},
        raising=False,
    )

    assert services.runtime_frontend_url("dev", project_root=project_root) == "http://127.0.0.1:18882/"
    assert services.runtime_frontend_url("container", project_root=project_root) == "http://127.0.0.1:18880/bms/"


def test_runtime_api_urls_keep_container_port_fixed_and_allow_dev_override(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "repo"
    monkeypatch.setattr(
        services,
        "install_profile_snapshot",
        lambda profile=None, project_root=None: {"resolved": {"api_host_port": 18800, "dev_api_host_port": 18802}},
        raising=False,
    )

    assert services.runtime_api_url("dev", project_root=project_root) == "http://127.0.0.1:18802"
    assert services.runtime_api_health_url("dev", project_root=project_root) == "http://127.0.0.1:18802/api/health"
    assert services.runtime_api_url("container", project_root=project_root) == "http://127.0.0.1:18000"


def test_runtime_port_settings_preserve_profile_and_save_dev_and_prod_ports(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "repo"
    saved: list[dict[str, object]] = []
    monkeypatch.setattr(
        services,
        "load_install_profile",
        lambda: {"data_root": "/srv/biomodstack", "web_host_port": 18080},
        raising=False,
    )
    monkeypatch.setattr(
        services,
        "save_install_profile",
        lambda payload, project_root=None: saved.append(dict(payload)) or dict(payload),
        raising=False,
    )
    monkeypatch.setattr(
        services,
        "install_profile_snapshot",
        lambda profile=None, project_root=None: {"resolved": {"dev_web_host_port": 18882, "web_host_port": 18880}},
        raising=False,
    )

    settings = services.save_runtime_port_settings(dev_web_host_port=18882, prod_web_host_port=18880, project_root=project_root)

    assert saved == [{"data_root": "/srv/biomodstack", "web_host_port": 18880, "dev_web_host_port": 18882}]
    assert settings == {
        "dev_api_host_port": services.DEV_API_PORT,
        "prod_api_host_port": services.API_PORT,
        "dev_web_host_port": 18882,
        "prod_web_host_port": 18880,
        "dev_api_url": "http://127.0.0.1:18002",
        "prod_api_url": "http://127.0.0.1:18000",
        "dev_url": "http://127.0.0.1:18882/",
        "prod_url": "http://127.0.0.1:18880/bms/",
    }


def test_render_user_units_exports_configured_dev_frontend_port(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "biomodstack"
    policy_root = project_root / "platform/api/config/ont_signal_workbench"
    policy_root.mkdir(parents=True)
    policies = {
        "SQUIGUALISER": ("runtime_policy_v1.json", "a" * 64),
        "SLOW5TOOLS": ("raw_signal_runtime_policy_v1.json", "b" * 64),
        "SQUIGULATOR": ("squigulator_runtime_policy_v1.json", "c" * 64),
        "SQUIGUALISER_COMPARISON": ("comparison_render_runtime_policy_v1.json", "d" * 64),
    }
    for key, (filename, digest) in policies.items():
        (policy_root / filename).write_text(
            '{"runtime_id":"sha256:' + digest + '","oci_digest":"sha256:' + digest + '"}',
            encoding="utf-8",
        )
        # A service refresh uses the release policy, not stale caller selectors.
        monkeypatch.setenv(f"BMS_ONT_{key}_IMAGE", f"sha256:{'e' * 64}")
    monkeypatch.setattr(
        services,
        "install_profile_snapshot",
        lambda profile=None, project_root=None: {"resolved": {
            "dev_api_host_port": 18279,
            "dev_web_host_port": 18278,
            "web_host_port": 18080,
            "dev_data_root": "/srv/biomodstack-dev",
            "dev_inputs_dir": "/srv/biomodstack-dev/inputs",
            "dev_db_path": "/srv/biomodstack-dev/biomodstack.db",
            "dev_work_dir": "/srv/biomodstack-dev/work",
            "weights_root": "/srv/biomodstack/weights",
            "colabfold_db": "/srv/biomodstack/colabfold_db",
            "dev_weights_root": "/srv/biomodstack-dev/weights",
            "dev_colabfold_db": "/srv/biomodstack-dev/colabfold_db",
            "dev_msa_cache_dir": "/srv/biomodstack-dev/msa_cache",
            "dev_sabdab_cache_dir": "/srv/biomodstack-dev/sabdab_cache",
        }},
        raising=False,
    )

    monkeypatch.setenv("BMS_MICROMAMBA_BIN", "/installed/annotation/bin/micromamba")
    monkeypatch.setenv("BMS_MICROMAMBA_ROOT_PREFIX", "/installed/annotation/envs")
    monkeypatch.setenv("BMS_PLANNOTATE_ENV", "plannotate")
    monkeypatch.setenv("BMS_CONTAINER_RUNTIME", "podman")
    monkeypatch.setenv("BMS_ONT_CONTAINER_RUNTIME", "podman")
    units = services.render_user_units(project_root, runtime_mode="dev")
    for assignment in (
        "BMS_MICROMAMBA_BIN=/installed/annotation/bin/micromamba",
        "BMS_MICROMAMBA_ROOT_PREFIX=/installed/annotation/envs",
        "BMS_PLANNOTATE_ENV=plannotate",
    ):
        assert "Environment=" + assignment in units[services.API_SERVICE]


    assert "Environment=BMS_API_BIND_PORT=18279" in units[services.API_SERVICE]
    assert "Environment=BMS_DATA=/srv/biomodstack-dev" in units[services.API_SERVICE]
    assert "Environment=BMS_DB_PATH=/srv/biomodstack-dev/biomodstack.db" in units[services.API_SERVICE]
    assert "Environment=BMS_WEIGHTS=/srv/biomodstack/weights" in units[services.API_SERVICE]
    assert "Environment=BMS_COLABFOLD_DB=/srv/biomodstack/colabfold_db" in units[services.API_SERVICE]
    assert "Environment=BMS_WEIGHTS=/srv/biomodstack-dev/weights" not in units[services.API_SERVICE]
    assert "Environment=BMS_COLABFOLD_DB=/srv/biomodstack-dev/colabfold_db" not in units[services.API_SERVICE]
    assert "BMS_ONT_BLOW5_CONVERSION_QUALIFIED" not in units[services.API_SERVICE]
    assert "Environment=BMS_ONT_LIVE_CONVERSION_ENABLED=1" in units[services.API_SERVICE]
    assert "Environment=BMS_ONT_RAW_SIGNAL_RETENTION_POLICY=pod5_and_blow5" in units[services.API_SERVICE]
    for owner in (services.API_SERVICE, services.DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE):
        assert "Environment=BMS_CONTAINER_RUNTIME=podman" in units[owner]
        assert "Environment=BMS_ONT_CONTAINER_RUNTIME=podman" in units[owner]
        for key, (_, digest) in policies.items():
            assert f"Environment=BMS_ONT_{key}_IMAGE=sha256:{digest}" in units[owner]
    assert "ExecStartPre=/usr/bin/mkdir -p /srv/biomodstack-dev" in units[services.API_SERVICE]
    assert "Environment=BMS_DEV_API_PROXY_TARGET=http://127.0.0.1:18279" in units[services.FRONTEND_SERVICE]
    assert "Environment=BMS_DEV_WEB_HOST_PORT=18278" in units[services.FRONTEND_SERVICE]


def test_start_rejects_an_invalid_port_contract_before_touching_systemd(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "repo"
    monkeypatch.setattr(
        services,
        "install_profile_snapshot",
        lambda profile=None, project_root=None: {"resolved": {
            "api_host_port": 18000,
            "dev_api_host_port": 18002,
            "dev_web_host_port": 18002,
            "web_host_port": 18080,
        }},
    )
    monkeypatch.setattr(services, "ensure_user_units", lambda *args, **kwargs: pytest.fail("must not render units"))

    with pytest.raises(services.ServiceManagerError, match="must be distinct"):
        services.start_all(project_root=project_root, runtime_mode="dev")


def test_start_runtime_target_supports_dev_prod_and_both_without_collapsing_channels(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    calls: list[tuple[str, bool, bool]] = []
    monkeypatch.setattr(
        services,
        "start_all",
        lambda project_root=None, runtime_mode=None, skip_api_wait=False, skip_workflow_adapter_wait=False: calls.append(
            (runtime_mode or "missing", skip_api_wait, skip_workflow_adapter_wait)
        ),
    )

    services.start_runtime_target("dev", project_root=project_root)
    services.start_runtime_target("prod", project_root=project_root)
    services.start_runtime_target("both", project_root=project_root, skip_api_wait=True, skip_workflow_adapter_wait=True)

    assert calls == [
        ("dev", False, False),
        ("container", False, False),
        ("container", True, True),
        ("dev", True, True),
    ]


def test_runtime_descriptor_requires_all_expected_runtime_services_for_runtime_active(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "repo"
    monkeypatch.setattr(services, "docker_compose_service_is_running", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        services,
        "service_is_active",
        lambda name, project_root=None: name == services.WORKFLOW_ADAPTER_SERVICE,
    )
    monkeypatch.setattr(services, "url_is_ready", lambda url, timeout_seconds=2.0: False)
    monkeypatch.setattr(
        services,
        "load_launch_preferences",
        lambda: {
            "default_surface": services.BROWSER_LAUNCH_SURFACE,
            "auto_open_hosted_web_on_start": True,
        },
    )
    monkeypatch.setattr(services, "install_profile_snapshot", lambda profile=None, project_root=None: {}, raising=False)
    monkeypatch.setattr(services, "launcher_panel_available", lambda project_root=None: False, raising=False)

    descriptor = services.runtime_descriptor(project_root=project_root, runtime_mode="container")

    assert descriptor["services"] == [
        {"name": services.WORKFLOW_ADAPTER_SERVICE, "active": True},
        {"name": services.CORE_RUNTIME_SERVICE, "active": False},
    ]
    assert descriptor["runtime_active"] is False


def test_runtime_descriptor_requires_http_readiness_for_runtime_active(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "repo"
    monkeypatch.setattr(services, "docker_compose_service_is_running", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        services,
        "service_is_active",
        lambda name, project_root=None: name in {services.TELEMETRY_SERVICE, services.WORKFLOW_ADAPTER_SERVICE, services.CORE_RUNTIME_SERVICE},
    )
    monkeypatch.setattr(
        services,
        "url_is_ready",
        lambda url, timeout_seconds=2.0: url != services.runtime_frontend_url("container", project_root=project_root),
    )
    monkeypatch.setattr(
        services,
        "load_launch_preferences",
        lambda: {
            "default_surface": services.BROWSER_LAUNCH_SURFACE,
            "auto_open_hosted_web_on_start": True,
        },
    )
    monkeypatch.setattr(services, "install_profile_snapshot", lambda profile=None, project_root=None: {}, raising=False)
    monkeypatch.setattr(services, "launcher_panel_available", lambda project_root=None: False, raising=False)
    monkeypatch.setattr(
        services,
        "runtime_listener_preflight",
        lambda *args, **kwargs: owned_listener_preflight("container"),
    )
    monkeypatch.setattr(
        services,
        "runtime_api_listener_ownership",
        lambda project_root, runtime_mode: owned_listener_preflight("container")["components"]["api"],
        raising=False,
    )

    descriptor = services.runtime_descriptor(project_root=project_root, runtime_mode="container")

    assert descriptor["services"] == [
        {"name": services.WORKFLOW_ADAPTER_SERVICE, "active": True},
        {"name": services.CORE_RUNTIME_SERVICE, "active": True},
    ]
    assert descriptor["health"] == {"adapter_ready": True, "api_ready": True, "frontend_ready": False}
    assert descriptor["runtime_ready"] is False
    assert descriptor["runtime_active"] is True


def test_service_is_active_degrades_to_false_when_systemctl_is_unavailable(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "repo"

    def raise_missing_systemctl(*args, **kwargs):
        raise FileNotFoundError("systemctl")

    monkeypatch.setattr(services, "run_systemctl", raise_missing_systemctl)

    assert services.service_is_active(services.CORE_RUNTIME_SERVICE, project_root=project_root) is False



def test_git_build_identity_normalizes_commit_time_to_utc_z(monkeypatch, tmp_path: Path) -> None:
    values = {
        ("rev-parse", "HEAD"): "9be20f7774a56e5067011e6748b2a6a989095cbc\n",
        ("symbolic-ref", "--quiet", "--short", "HEAD"): "test\n",
        ("show", "-s", "--format=%cI", "HEAD"): "2026-07-27T16:08:27-05:00\n",
    }

    def fake_run(command, **_kwargs):
        return services.subprocess.CompletedProcess(command, 0, values[tuple(command[3:])], "")

    monkeypatch.setattr(services.subprocess, "run", fake_run)
    identity = services.git_build_identity(tmp_path)

    assert identity == {
        "revision": "9be20f7774a56e5067011e6748b2a6a989095cbc",
        "build_id": "test-9be20f7774a5",
        "build_time": "2026-07-27T21:08:27Z",
    }


def test_render_user_units_include_repo_owned_execstart_paths(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "biomodstack"
    telemetry_db = tmp_path / "telemetry.sqlite3"
    monkeypatch.setenv("BMS_TELEMETRY_DB_PATH", str(telemetry_db))
    # Model an installed reference, not whatever image store the host has today.
    image_store = tmp_path / ".image-store"
    reference = image_store / "references" / "development.env"
    reference.parent.mkdir(parents=True)
    reference.write_text("# fixture runtime reference\n")
    monkeypatch.setenv("BMS_RUNTIME_IMAGE_STORE", str(image_store))
    monkeypatch.delenv("BMS_DEVELOPMENT_RUNTIME_IMAGE_REFERENCE_FILE", raising=False)
    monkeypatch.setattr(
        services,
        "git_build_identity",
        lambda root: {
            "revision": "0123456789abcdef0123456789abcdef01234567",
            "build_id": "test-0123456789ab",
            "build_time": "2026-07-27T15:00:00Z",
        },
        raising=False,
    )
    units = services.render_user_units(project_root, runtime_mode="dev")

    assert set(units) == {
        services.DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE,
        services.WORKFLOW_PARENT_SLICE,
        services.WORKFLOW_ROOT_SLICE,
        services.DEVELOPMENT_WORKFLOW_SLICE,
        services.API_SERVICE,
        services.WORKER_SERVICE,
        services.FRONTEND_SERVICE,
        services.TELEMETRY_SERVICE,
        services.MOBILE_UPDATE_PUBLISHER_SERVICE,
        services.TAILNET_GLOBAL_SERVICE,
        services.DEV_TARGET_UNIT,
    }

    api_unit = units[services.API_SERVICE]
    assert f"Environment=BMS_HOME={project_root}" in api_unit
    assert "Environment=BMS_RUNTIME_MODE=dev" in api_unit
    assert "Environment=BMS_API_MODE=dev" in api_unit
    expected_dev_api_port = services.runtime_api_port("dev", project_root=project_root)
    assert f"Environment=BMS_API_BIND_PORT={expected_dev_api_port}" in api_unit
    assert "Environment=BMS_CPU_POWER_STRICT=0" in api_unit
    assert "Environment=BMS_BUILD_SHA=0123456789abcdef0123456789abcdef01234567" in api_unit
    assert "Environment=BMS_BUILD_ID=test-0123456789ab" in api_unit
    assert "Environment=BMS_BUILD_TIME=2026-07-27T15:00:00Z" in api_unit
    assert f"ExecStartPre=/usr/bin/env python3 {project_root / 'scripts' / 'rotate_biomodstack_logs.py'}" in api_unit
    assert f"ExecStart={project_root / 'scripts' / 'run_biomodstack_api.sh'}" in api_unit
    assert f"StandardOutput=append:{services.API_LOG}" in api_unit
    assert "Restart=on-failure" in api_unit
    assert "RestartSec=10" in api_unit
    assert "StartLimitIntervalSec=300" in api_unit
    assert "StartLimitBurst=3" in api_unit
    assert f"PartOf={services.DEV_TARGET_UNIT}" in api_unit
    assert 'BMS_RUNTIME_IMAGE_STORE=' in api_unit
    assert '/.image-store/references/development.env' in api_unit
    adapter_unit = units[services.DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE]
    assert 'BMS_RUNTIME_IMAGE_STORE=' in adapter_unit
    assert '/.image-store/references/development.env' in adapter_unit

    telemetry_unit = units[services.TELEMETRY_SERVICE]
    assert f"ExecStart={project_root / 'scripts' / 'run_biomodstack_telemetry.sh'}" in telemetry_unit
    assert f"Environment=BMS_TELEMETRY_DB_PATH={telemetry_db}" in telemetry_unit
    assert f"WorkingDirectory={project_root / 'platform' / 'api'}" in telemetry_unit
    assert f"ExecStartPre=/usr/bin/env python3 {project_root / 'scripts' / 'rotate_biomodstack_logs.py'}" in telemetry_unit
    assert f"StandardOutput=append:{services.TELEMETRY_LOG}" in telemetry_unit
    assert "Restart=on-failure" in telemetry_unit
    assert "MemoryMax=512M" in telemetry_unit

    frontend_unit = units[services.FRONTEND_SERVICE]
    assert "Environment=BMS_RUNTIME_MODE=dev" in frontend_unit
    assert "Environment=BMS_FRONTEND_MODE=dev" in frontend_unit
    assert "Environment=NODE_ENV=production" in frontend_unit
    assert "Environment=NODE_ENV=production" not in api_unit
    assert f"Environment=BMS_DEV_API_PROXY_TARGET=http://127.0.0.1:{expected_dev_api_port}" in frontend_unit
    assert "Environment=VITE_BMS_BUILD_SHA=0123456789abcdef0123456789abcdef01234567" in frontend_unit
    assert "Environment=VITE_BMS_BUILD_ID=test-0123456789ab" in frontend_unit
    assert "Environment=VITE_BMS_BUILD_TIME=2026-07-27T15:00:00Z" in frontend_unit
    assert f"ExecStartPre=/usr/bin/env python3 {project_root / 'scripts' / 'rotate_biomodstack_logs.py'}" in frontend_unit
    assert f"ExecStart={project_root / 'scripts' / 'run_biomodstack_frontend.sh'}" in frontend_unit
    assert f"StandardOutput=append:{services.FRONTEND_LOG}" in frontend_unit
    assert "Restart=on-failure" in frontend_unit
    assert "RestartSec=10" in frontend_unit
    assert "StartLimitIntervalSec=300" in frontend_unit
    assert "StartLimitBurst=3" in frontend_unit
    assert f"PartOf={services.DEV_TARGET_UNIT}" in frontend_unit
    assert f"Requires={services.TAILNET_GLOBAL_SERVICE}" not in frontend_unit
    assert f"After=network-online.target {services.TAILNET_GLOBAL_SERVICE}" not in frontend_unit
    assert f"Wants={services.API_SERVICE}" not in frontend_unit

    tailnet_unit = units[services.TAILNET_GLOBAL_SERVICE]
    assert "Type=oneshot" in tailnet_unit
    assert f"Before={services.FRONTEND_SERVICE}" not in tailnet_unit
    assert f"ExecStart=/usr/bin/env python3 {project_root}/scripts/install_tailnet_global_routes.py" in tailnet_unit
    # The unit must exceed the adapter policy convergence bound (90s).
    assert "TimeoutStartSec=120" in tailnet_unit

    target_unit = units[services.DEV_TARGET_UNIT]
    assert (
        f"Wants={services.TELEMETRY_SERVICE} {services.DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE} {services.WORKFLOW_ROOT_SLICE} "
        f"{services.DEVELOPMENT_WORKFLOW_SLICE} {services.API_SERVICE} {services.WORKER_SERVICE} {services.FRONTEND_SERVICE}"
        in target_unit
    )
    assert services.TAILNET_GLOBAL_SERVICE not in target_unit
    assert "WantedBy=default.target" in target_unit


def test_mobile_update_publisher_unit_is_outside_both_runtime_targets(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "biomodstack"
    monkeypatch.delenv("BMS_TELEMETRY_DB_PATH", raising=False)
    monkeypatch.setattr(
        services,
        "install_profile_snapshot",
        lambda project_root=None: {
            "resolved": {
                "data_root": "/data/bms",
                "db_path": "/data/bms/biomodstack.db",
            }
        },
    )
    monkeypatch.setattr(
        services,
        "git_build_identity",
        lambda root: {
            "revision": "0123456789abcdef0123456789abcdef01234567",
            "build_id": "test-0123456789ab",
            "build_time": "2026-08-26T12:00:00Z",
        },
        raising=False,
    )

    service_name = getattr(services, "MOBILE_UPDATE_PUBLISHER_SERVICE", None)
    assert service_name == "biomodstack-mobile-update-publisher.service"
    assert getattr(services, "MOBILE_UPDATE_PUBLISHER_PORT", None) == 18003

    development_units = services.render_user_units(project_root, runtime_mode="dev")
    production_units = services.render_user_units(project_root, runtime_mode="container")
    assert service_name in development_units
    assert service_name not in production_units

    unit = development_units[service_name]
    assert "WantedBy=default.target" in unit
    assert f"EnvironmentFile=-{Path.home() / '.config' / 'biomodstack' / 'mobile-update-publisher.env'}" in unit
    assert "core-runtime.env" not in unit
    assert f"Wants=network-online.target {services.TAILNET_GLOBAL_SERVICE}" in unit
    assert f"Before={services.TAILNET_GLOBAL_SERVICE}" in unit
    assert f"PartOf={services.DEV_TARGET_UNIT}" not in unit
    assert f"PartOf={services.TARGET_UNIT}" not in unit
    assert "Environment=BMS_MOBILE_UI_UPDATES_DIR=/data/bms/mobile-ui-updates" in unit
    assert "Environment=BMS_MOBILE_APK_UPDATES_DIR=/data/bms/mobile-apk-updates" in unit
    assert "Environment=BMS_MOBILE_UPDATE_PUBLISHER_PORT=18003" in unit
    assert f"ExecStart={project_root / 'scripts' / 'run_biomodstack_mobile_update_publisher.sh'}" in unit
    assert service_name not in development_units[services.DEV_TARGET_UNIT]


def test_start_all_dev_enables_global_publisher_without_runtime_ownership(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(services, "install_profile_snapshot", lambda project_root=None: {"resolved": {}})
    monkeypatch.setattr(services, "assert_runtime_listener_preflight", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        services,
        "ensure_user_units",
        lambda root, runtime_mode=None: calls.append(("ensure", runtime_mode)),
    )
    monkeypatch.setattr(
        services,
        "service_is_active",
        lambda service_name, project_root=None: service_name
        in {services.TELEMETRY_SERVICE, services.API_SERVICE, services.WORKER_SERVICE, services.FRONTEND_SERVICE, services.DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE},
    )
    monkeypatch.setattr(services, "url_is_ready", lambda *args, **kwargs: True)
    monkeypatch.setattr(
        services,
        "run_systemctl",
        lambda *args, **kwargs: calls.append(("systemctl", args))
        or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        services,
        "wait_for_http",
        lambda url, timeout_seconds=30.0: calls.append(("wait", url)),
    )

    services.start_all(
        project_root=project_root,
        runtime_mode="dev",
        skip_api_wait=True,
        skip_workflow_adapter_wait=True,
    )

    assert calls == [
        ("ensure", "dev"),
        ("wait", "http://127.0.0.1:18082/"),
        ("systemctl", ("enable", services.MOBILE_UPDATE_PUBLISHER_SERVICE)),
        ("systemctl", ("start", services.MOBILE_UPDATE_PUBLISHER_SERVICE)),
        ("wait", services.MOBILE_UPDATE_PUBLISHER_HEALTH_URL),
    ]


def test_stop_all_dev_never_stops_global_mobile_update_publisher(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    systemctl_calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(services, "ensure_user_units", lambda *args, **kwargs: None)
    monkeypatch.setattr(services, "service_is_active", lambda *args, **kwargs: False)
    monkeypatch.setattr(services, "cleanup_legacy_listener", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        services,
        "run_systemctl",
        lambda *args, **kwargs: systemctl_calls.append(args)
        or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )

    services.stop_all(project_root=project_root, runtime_mode="dev")

    assert systemctl_calls == [("stop", services.DEV_TARGET_UNIT, services.FRONTEND_SERVICE, services.WORKER_SERVICE)]
    assert all(services.MOBILE_UPDATE_PUBLISHER_SERVICE not in call for call in systemctl_calls)


def test_container_telemetry_path_tracks_resolved_data_root(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "biomodstack"
    data_root = tmp_path / "production-data"
    monkeypatch.setattr(
        services,
        "install_profile_snapshot",
        lambda project_root=None: {"resolved": {"data_root": str(data_root)}},
    )

    units = services.render_user_units(project_root, runtime_mode="container")
    telemetry_unit = units[services.TELEMETRY_SERVICE]
    expected = data_root / "telemetry" / "telemetry.sqlite3"
    assert f"Environment=BMS_TELEMETRY_DB_PATH={expected}" in telemetry_unit
    assert "Environment=BMS_TELEMETRY_DB_PATH=/var/lib/biomodstack/telemetry/telemetry.sqlite3" in units[services.CORE_RUNTIME_SERVICE]


def test_container_telemetry_path_rejects_divergent_override(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "biomodstack"
    data_root = tmp_path / "production-data"
    monkeypatch.setattr(
        services,
        "install_profile_snapshot",
        lambda project_root=None: {"resolved": {"data_root": str(data_root)}},
    )
    monkeypatch.setenv("BMS_TELEMETRY_DB_PATH", str(tmp_path / "wrong.sqlite3"))

    with pytest.raises(services.ServiceManagerError, match="resolved data root"):
        services.render_user_units(project_root, runtime_mode="container")


def test_telemetry_path_rejects_resolved_jobs_database(tmp_path: Path, monkeypatch) -> None:
    project_root = tmp_path / "biomodstack"
    jobs_db = tmp_path / "custom" / "jobs.sqlite3"
    monkeypatch.setattr(
        services,
        "install_profile_snapshot",
        lambda project_root=None: {
            "resolved": {"data_root": str(jobs_db.parent), "db_path": str(jobs_db)}
        },
    )
    monkeypatch.setenv("BMS_TELEMETRY_DB_PATH", str(jobs_db))

    with pytest.raises(services.ServiceManagerError, match="resolved jobs database"):
        services.render_user_units(project_root, runtime_mode="dev")


def test_render_user_units_support_container_runtime_mode(tmp_path: Path) -> None:
    project_root = tmp_path / "biomodstack"
    units = services.render_user_units(project_root, runtime_mode="container")

    assert set(units) == {
        services.WORKFLOW_ADAPTER_SERVICE,
        services.WORKFLOW_PARENT_SLICE,
        services.WORKFLOW_ROOT_SLICE,
        services.PRODUCTION_WORKFLOW_SLICE,
        services.TELEMETRY_SERVICE,
        services.CORE_RUNTIME_SERVICE,
        services.TARGET_UNIT,
    }

    adapter_unit = units[services.WORKFLOW_ADAPTER_SERVICE]
    assert f"Environment=BMS_HOME={project_root}" in adapter_unit
    assert "Environment=BMS_RUNTIME_MODE=container" in adapter_unit
    assert "Environment=BMS_WORKFLOW_ADAPTER_BIND_HOST=127.0.0.1" in adapter_unit
    assert "Environment=BMS_WORKFLOW_ADAPTER_PORT=18101" in adapter_unit
    assert f"ExecStartPre=/usr/bin/env python3 {project_root / 'scripts' / 'rotate_biomodstack_logs.py'}" in adapter_unit
    assert f"ExecStart={project_root / 'scripts' / 'run_biomodstack_workflow_adapter.sh'}" in adapter_unit
    assert f"StandardOutput=append:{services.WORKFLOW_ADAPTER_LOG}" in adapter_unit
    assert "Restart=on-failure" in adapter_unit
    assert "RestartSec=10" in adapter_unit
    assert "StartLimitIntervalSec=300" in adapter_unit
    assert "StartLimitBurst=3" in adapter_unit
    assert f"PartOf={services.TARGET_UNIT}" in adapter_unit

    runtime_unit = units[services.CORE_RUNTIME_SERVICE]
    assert f"Environment=BMS_HOME={project_root}" in runtime_unit
    assert "Environment=BMS_RUNTIME_MODE=container" in runtime_unit
    assert "Type=simple" in runtime_unit
    assert "RemainAfterExit=yes" not in runtime_unit
    assert f"ExecStartPre={project_root / 'scripts' / 'run_biomodstack_core_runtime.sh'} preflight" in runtime_unit
    assert f"ExecStart={project_root / 'scripts' / 'run_biomodstack_core_runtime.sh'} supervise" in runtime_unit
    assert f"ExecStop={project_root / 'scripts' / 'run_biomodstack_core_runtime.sh'} down" in runtime_unit
    assert f"StandardOutput=append:{services.CORE_RUNTIME_LOG}" in runtime_unit
    assert "Restart=no" in runtime_unit
    assert "Restart=on-failure" not in runtime_unit
    assert "TimeoutStartSec=180" in runtime_unit
    assert "StartLimitIntervalSec=300" in runtime_unit
    assert "StartLimitBurst=3" in runtime_unit
    assert f"PartOf={services.TARGET_UNIT}" in runtime_unit

    target_unit = units[services.TARGET_UNIT]
    assert (
        f"Wants={services.TELEMETRY_SERVICE} {services.WORKFLOW_ADAPTER_SERVICE} {services.WORKFLOW_ROOT_SLICE} "
        f"{services.PRODUCTION_WORKFLOW_SLICE} {services.CORE_RUNTIME_SERVICE}"
        in target_unit
    )
    assert services.API_SERVICE not in target_unit
    assert services.FRONTEND_SERVICE not in target_unit


@pytest.mark.parametrize("runtime_mode", ["dev", "container"])
def test_install_retains_candidate_settings_but_retires_dev_raw_image_pins(tmp_path: Path, monkeypatch, runtime_mode: str) -> None:
    user_dir = tmp_path / "systemd"
    dropin = user_dir / f"{services.API_SERVICE}.d" / "zzzzzzzz-ont-exact-candidate.conf"
    dropin.parent.mkdir(parents=True)
    retained = "[Service]\nEnvironment=BMS_ONT_EXTERNAL_MOVE_BAM_ROOT=/retained/bam\nEnvironment=BMS_ONT_RAW_SIGNAL_RETENTION_POLICY=pod5_and_blow5\n"
    original = retained + "Environment=BMS_ONT_SLOW5TOOLS_IMAGE=sha256:old\nEnvironment=BMS_ONT_SLOW5TOOLS_IMAGE_DIGEST=old\n"
    dropin.write_text(original)
    monkeypatch.setattr(services, "ensure_development_proxy_identity", lambda: None)
    monkeypatch.setattr(services, "render_user_units", lambda *args, **kwargs: {services.API_SERVICE: "[Service]\n"})
    for _ in range(2):
        services.install_user_units(project_root=tmp_path, systemd_dir=user_dir, runtime_mode=runtime_mode)
        assert dropin.read_text() == (retained if runtime_mode == "dev" else original)


def test_install_user_units_writes_expected_files(tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    user_dir = tmp_path / "user-systemd"

    written = services.install_user_units(project_root=project_root, systemd_dir=user_dir)

    assert {path.name for path in written} == {
        services.WORKFLOW_ADAPTER_SERVICE,
        services.WORKFLOW_PARENT_SLICE,
        services.WORKFLOW_ROOT_SLICE,
        services.PRODUCTION_WORKFLOW_SLICE,
        services.TELEMETRY_SERVICE,
        services.CORE_RUNTIME_SERVICE,
        services.TARGET_UNIT,
    }
    for path in written:
        assert path.exists()
        assert path.read_text(encoding="utf-8") == services.render_user_units(project_root)[path.name]


def test_render_dev_units_load_shared_project_proxy_identity(tmp_path: Path, monkeypatch) -> None:
    config_dir = tmp_path / "config"
    monkeypatch.setattr(services, "runtime_profile_config_dir", lambda: config_dir)

    units = services.render_user_units(tmp_path / "repo", runtime_mode="dev")
    expected = f"EnvironmentFile={config_dir / services.DEV_PROXY_IDENTITY_ENV_NAME}"

    assert expected in units[services.API_SERVICE]
    assert expected in units[services.FRONTEND_SERVICE]
    assert expected not in units[services.DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE]


def test_render_dev_units_load_optional_controller_hf_and_vast_env(tmp_path: Path, monkeypatch) -> None:
    config_dir = tmp_path / "config"
    monkeypatch.setattr(services, "runtime_profile_config_dir", lambda: config_dir)

    assert services.controller_gcp_env_path() == config_dir / "gcp.env"
    units = services.render_user_units(tmp_path / "repo", runtime_mode="dev")
    expected_hf = f"EnvironmentFile=-{config_dir / 'hf-assets.env'}"
    expected_vast = f"EnvironmentFile=-{config_dir / 'vast-ai.env'}"
    expected_gcp = f"EnvironmentFile=-{config_dir / 'gcp.env'}"

    for expected in (expected_hf, expected_vast, expected_gcp):
        assert expected in units[services.API_SERVICE]
        assert expected in units[services.WORKER_SERVICE]
        assert expected not in units[services.DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE]
        assert expected not in units[services.FRONTEND_SERVICE]


def test_install_dev_units_creates_and_preserves_project_proxy_identity(tmp_path: Path, monkeypatch) -> None:
    config_dir = tmp_path / "config"
    systemd_dir = tmp_path / "systemd"
    monkeypatch.setattr(services, "runtime_profile_config_dir", lambda: config_dir)

    services.install_user_units(
        project_root=tmp_path / "repo",
        systemd_dir=systemd_dir,
        runtime_mode="dev",
    )
    identity_path = config_dir / services.DEV_PROXY_IDENTITY_ENV_NAME
    first = identity_path.read_bytes()
    values = dict(
        line.split("=", 1)
        for line in first.decode("utf-8").splitlines()
        if line
    )

    assert identity_path.stat().st_mode & 0o777 == 0o600
    assert len(values["BMS_CM_TRUSTED_PROXY_SECRET"]) >= 43
    assert values["BMS_DEV_API_PROXY_SECRET"] == values["BMS_CM_TRUSTED_PROXY_SECRET"]

    retained = first + b"# Local input settings\nBMS_ONT_EXTERNAL_POD5_ROOT=/retained/pod5\nBMS_ONT_RAW_SIGNAL_STAGING_ROOT=/retained/staging\n"
    identity_path.write_bytes(retained + b"BMS_ONT_SLOW5TOOLS_IMAGE=sha256:old\nBMS_ONT_SLOW5TOOLS_IMAGE_DIGEST=old\nBMS_ONT_BLOW5_CONVERSION_QUALIFIED=1\n")
    for _ in range(2):
        services.install_user_units(
            project_root=tmp_path / "repo",
            systemd_dir=systemd_dir,
            runtime_mode="dev",
        )
        assert identity_path.read_bytes() == retained
        assert identity_path.stat().st_mode & 0o777 == 0o600


def test_rotate_log_file_bounds_append_only_service_logs(tmp_path: Path) -> None:
    log_path = tmp_path / "service.log"
    log_path.write_text("a" * 32, encoding="utf-8")
    (tmp_path / "service.log.1").write_text("old", encoding="utf-8")

    assert services.rotate_log_file(log_path, max_bytes=10, backup_count=2) is True

    assert log_path.read_text(encoding="utf-8") == ""
    assert (tmp_path / "service.log.1").read_text(encoding="utf-8") == "a" * 32
    assert (tmp_path / "service.log.2").read_text(encoding="utf-8") == "old"


def test_biomodstack_api_process_detection_uses_cmdline_or_cwd(tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    api_dir = project_root / "platform" / "api"
    expected_dev_port = services.runtime_api_port("dev", project_root=project_root)

    assert services.is_biomodstack_api_process(
        cmdline=f"/usr/bin/python3 /home/example/.local/bin/uvicorn main:app --port {expected_dev_port} --host 127.0.0.1",
        cwd=str(api_dir),
        project_root=project_root,
    )
    assert services.is_biomodstack_api_process(
        cmdline=f"uv run uvicorn main:app --port {services.API_PORT} --host 127.0.0.1 --reload-dir {api_dir}",
        cwd=None,
        project_root=project_root,
    )
    assert not services.is_biomodstack_api_process(
        cmdline="uvicorn other:app --port 8000 --host 127.0.0.1",
        cwd=str(api_dir),
        project_root=project_root,
    )


def test_biomodstack_frontend_process_detection_uses_cmdline_or_cwd(tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    frontend_dir = project_root / "platform" / "frontend"

    assert services.is_biomodstack_frontend_process(
        cmdline=f"node {frontend_dir}/node_modules/vite/bin/vite.js --host 127.0.0.1 --port {services.FRONTEND_PORT}",
        cwd=None,
        project_root=project_root,
    )
    assert services.is_biomodstack_frontend_process(
        cmdline=f"npm run dev -- --host 127.0.0.1 --port {services.FRONTEND_PORT}",
        cwd=str(frontend_dir),
        project_root=project_root,
    )
    assert not services.is_biomodstack_frontend_process(
        cmdline="python -m http.server 5173",
        cwd=str(frontend_dir),
        project_root=project_root,
    )


def test_listener_pids_prefers_lsof_listeners_over_fuser_matches(monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args, **kwargs):
        calls.append(args)
        if args[:2] == ["lsof", "-ti"]:
            return SimpleNamespace(stdout="", stderr="", returncode=1)
        if args == ["fuser", "-n", "tcp", str(services.API_PORT)]:
            return SimpleNamespace(stdout=f"{services.API_PORT}/tcp: 9100\n", stderr="", returncode=0)
        raise AssertionError(f"unexpected command: {args}")

    monkeypatch.setattr(services.subprocess, "run", fake_run)

    assert services.listener_pids(services.API_PORT) == []
    assert calls[0] == ["lsof", "-ti", f"tcp:{services.API_PORT}", "-sTCP:LISTEN"]



def test_listener_pids_falls_back_to_fuser_when_lsof_missing(monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args, **kwargs):
        calls.append(args)
        if args[:2] == ["lsof", "-ti"]:
            raise FileNotFoundError("lsof")
        if args == ["fuser", "-n", "tcp", str(services.API_PORT)]:
            return SimpleNamespace(stdout=f"{services.API_PORT}/tcp: 9100 9101\n", stderr="", returncode=0)
        raise AssertionError(f"unexpected command: {args}")

    monkeypatch.setattr(services.subprocess, "run", fake_run)

    assert services.listener_pids(services.API_PORT) == [9100, 9101]
    assert calls == [
        ["lsof", "-ti", f"tcp:{services.API_PORT}", "-sTCP:LISTEN"],
        ["fuser", "-n", "tcp", str(services.API_PORT)],
    ]


def test_runtime_api_listener_ownership_classifies_legacy_dev_api_as_wrong_owner(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    monkeypatch.setattr(services, "listener_pids", lambda port: [9100])
    monkeypatch.setattr(services, "pid_is_biomodstack_runtime_container", lambda pid, kind, project_root=None: False)
    monkeypatch.setattr(services, "matching_process_chain", lambda pid, matcher, project_root=None: [9101, 9102])
    monkeypatch.setattr(services, "read_pid_cmdline", lambda pid: (_ for _ in ()).throw(FileNotFoundError(pid)))

    ownership = services.runtime_api_listener_ownership(project_root=project_root, runtime_mode="container")

    assert ownership["ok"] is False
    assert ownership["status"] == "wrong-owner"
    assert ownership["listeners"] == [
        {"pid": 9100, "owner": "legacy-dev-api", "matched_chain": [9101, 9102], "command": "(cmdline unavailable)"}
    ]


def test_runtime_api_listener_ownership_accepts_current_core_runtime_api(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    monkeypatch.setenv("BMS_CORE_RUNTIME_MODE", "1")
    monkeypatch.setattr(services, "listener_pids", lambda port: [services.os.getpid()])

    ownership = services.runtime_api_listener_ownership(project_root=project_root, runtime_mode="container")

    assert ownership["ok"] is True
    assert ownership["status"] == "ok"
    assert ownership["listeners"][0]["owner"] == "managed-container-api"


def test_runtime_listener_ownership_accepts_exact_running_compose_service_when_pid_is_hidden(
    monkeypatch,
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "repo"
    monkeypatch.setattr(services, "listener_pids", lambda port: [])
    seen: list[tuple[str, Path]] = []

    def running(service: str, project_root: Path | None = None) -> bool:
        seen.append((service, Path(project_root or ".")))
        return service == "bms-web"

    monkeypatch.setattr(services, "docker_compose_service_is_running", running, raising=False)

    ownership = services.runtime_listener_ownership(
        "frontend",
        services.STABLE_FRONTEND_PORT,
        "frontend",
        project_root,
    )

    assert seen == [("bms-web", project_root)]
    assert ownership["ok"] is True
    assert ownership["status"] == "ok"
    assert ownership["listeners"] == [
        {
            "pid": None,
            "owner": "managed-container-frontend",
            "matched_chain": [],
            "command": "docker compose service bms-web (listener PID hidden)",
        }
    ]


def test_runtime_listener_preflight_checks_all_stable_dependencies(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    seen: list[int] = []

    def fake_listener_pids(port: int) -> list[int]:
        seen.append(port)
        return []

    monkeypatch.setattr(services, "listener_pids", fake_listener_pids)
    monkeypatch.setattr(services, "docker_compose_service_is_running", lambda *args, **kwargs: False)

    result = services.runtime_listener_preflight(project_root=project_root, runtime_mode="container")

    assert result["ok"] is True
    assert result["status"] == "ok"
    assert set(result["components"]) == {
        "workflow-adapter",
        "api",
        "frontend",
        "cpu-power",
        "host-agent",
    }
    assert set(seen) == {18101, 18000, 18080, 18797, 18798}
    assert all(component["status"] == "no-listener" for component in result["components"].values())


def test_runtime_listener_preflight_blocks_foreign_dependency_owner(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    monkeypatch.setattr(services, "listener_pids", lambda port: [9012] if port == services.HOST_AGENT_PORT else [])
    monkeypatch.setattr(services, "docker_compose_service_is_running", lambda *args, **kwargs: False)
    monkeypatch.setattr(services, "pid_is_biomodstack_runtime_container", lambda *args, **kwargs: False)
    monkeypatch.setattr(services, "read_pid_cmdline", lambda pid: "python foreign_host_agent.py")

    result = services.runtime_listener_preflight(project_root=project_root, runtime_mode="container")

    assert result["ok"] is False
    assert result["status"] == "blocked"
    assert result["conflicts"] == ["host-agent"]
    assert result["components"]["host-agent"]["listeners"] == [
        {
            "pid": 9012,
            "owner": "foreign",
            "matched_chain": [],
            "command": "python foreign_host_agent.py",
        }
    ]


def test_assert_runtime_listener_preflight_reports_conflicting_component(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        services,
        "runtime_listener_preflight",
        lambda *args, **kwargs: {
            "ok": False,
            "components": {
                "api": {
                    "port": 18000,
                    "ok": False,
                    "listeners": [{"pid": 321, "owner": "foreign"}],
                }
            },
        },
    )

    with pytest.raises(services.ServiceManagerError, match="api port 18000"):
        services.assert_runtime_listener_preflight(project_root=tmp_path, runtime_mode="container")


def test_cleanup_legacy_listener_kills_matching_ancestor_chain(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    api_dir = project_root / "platform" / "api"

    monkeypatch.setattr(services, "listener_pids", lambda port: [9100])
    monkeypatch.setattr(services, "pid_is_biomodstack_runtime_container", lambda pid, kind, project_root=None: False)

    cmdlines = {
        9100: "python -c 'from multiprocessing.spawn import spawn_main'",
        9101: f"/usr/bin/python3 /home/example/.local/bin/uvicorn main:app --port {services.API_PORT} --host 127.0.0.1 --reload-dir {api_dir}",
        9102: f"uv run uvicorn main:app --port {services.API_PORT} --host 127.0.0.1 --reload-dir {api_dir}",
    }
    cwd = {9100: None, 9101: None, 9102: None}
    ppids = {9100: 9101, 9101: 9102, 9102: 1}
    killed: list[int] = []

    monkeypatch.setattr(services, "read_pid_cmdline", lambda pid: cmdlines[pid])
    monkeypatch.setattr(services, "read_pid_cwd", lambda pid: cwd[pid])
    monkeypatch.setattr(services, "read_pid_ppid", lambda pid: ppids.get(pid))
    monkeypatch.setattr(services, "_terminate_pid", lambda pid, grace_seconds=8.0: killed.append(pid))

    services.cleanup_legacy_listener("api", project_root=project_root)

    assert killed == [9102, 9101]


def test_cleanup_legacy_listener_skips_core_runtime_container_listener(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    killed: list[int] = []

    monkeypatch.setattr(services, "listener_pids", lambda port: [4175129])
    monkeypatch.setattr(
        services,
        "pid_is_biomodstack_runtime_container",
        lambda pid, kind, project_root=None: pid == 4175129 and kind == "api",
    )
    monkeypatch.setattr(
        services,
        "matching_process_chain",
        lambda pid, matcher, project_root=None: (_ for _ in ()).throw(AssertionError("container listener should not be chain-matched")),
    )
    monkeypatch.setattr(services, "_terminate_pid", lambda pid, grace_seconds=8.0: killed.append(pid))

    services.cleanup_legacy_listener("api", project_root=project_root)

    assert killed == []


def test_pid_is_biomodstack_runtime_container_matches_compose_labels(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    container_id = "306c092ef0e95b29e872926d620d79b0aed489c1544ed70b4e1b0f0d3d815869"
    labels_json = (
        '{'
        '"com.docker.compose.project.working_dir": "' + str(project_root) + '",'
        '"com.docker.compose.project.config_files": "' + str(project_root / "compose.core-runtime.yml") + '",'
        '"com.docker.compose.service": "bms-api"'
        '}'
    )

    monkeypatch.setattr(
        services,
        "read_pid_cgroup",
        lambda pid: f"1:net_cls:/\n0::/system.slice/docker-{container_id}.scope\n",
    )

    def fake_run(args, **kwargs):
        assert args == ["docker", "inspect", container_id, "--format", "{{json .Config.Labels}}"]
        return SimpleNamespace(stdout=labels_json, stderr="", returncode=0)

    monkeypatch.setattr(services.subprocess, "run", fake_run)

    assert services.pid_is_biomodstack_runtime_container(4175129, "api", project_root=project_root)
    assert not services.pid_is_biomodstack_runtime_container(4175129, "frontend", project_root=project_root)


def test_start_all_container_mode_skips_legacy_cleanup_when_runtime_container_listener_already_present(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(services, "docker_compose_service_is_running", lambda *args, **kwargs: False)

    monkeypatch.setattr(
        services,
        "ensure_user_units",
        lambda root, runtime_mode=None: calls.append(("ensure", runtime_mode)),
    )
    monkeypatch.setattr(services, "service_is_active", lambda service_name, project_root=None: False)
    monkeypatch.setattr(
        services,
        "listener_pids",
        lambda port: [4175129] if port == services.API_PORT else [],
    )
    monkeypatch.setattr(
        services,
        "pid_is_biomodstack_runtime_container",
        lambda pid, kind, project_root=None: pid == 4175129 and kind == "api",
    )
    monkeypatch.setattr(
        services,
        "cleanup_legacy_listener",
        lambda kind, project_root=None, runtime_mode=None: (_ for _ in ()).throw(AssertionError(f"cleanup should be skipped for {kind}")),
    )
    monkeypatch.setattr(
        services,
        "run_systemctl",
        lambda *args, **kwargs: calls.append(("systemctl", args)) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        services,
        "wait_for_http",
        lambda url, timeout_seconds=30.0: calls.append(("wait", (url, timeout_seconds))),
    )

    services.start_all(project_root=project_root, runtime_mode="container")

    assert calls == [
        ("ensure", "container"),
        ("systemctl", ("enable", services.TARGET_UNIT)),
        ("systemctl", ("start", services.TELEMETRY_SERVICE, services.WORKFLOW_ADAPTER_SERVICE, services.CORE_RUNTIME_SERVICE, services.TARGET_UNIT)),
        ("wait", (services.WORKFLOW_ADAPTER_HEALTH_URL, services.CONTAINER_HTTP_WAIT_TIMEOUT_SECONDS)),
        ("wait", (services.runtime_api_health_url("container", project_root=project_root), services.CONTAINER_HTTP_WAIT_TIMEOUT_SECONDS)),
        ("wait", (services.FRONTEND_URL, services.CONTAINER_HTTP_WAIT_TIMEOUT_SECONDS)),
    ]


def test_start_all_dev_mode_keeps_container_runtime_and_starts_only_dev_frontend_when_api_is_ready(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(services, "assert_runtime_listener_preflight", lambda *args, **kwargs: {})

    monkeypatch.setattr(services, "ensure_user_units", lambda root, runtime_mode=None: calls.append(("ensure", runtime_mode)))
    monkeypatch.setattr(services, "cleanup_legacy_listener", lambda kind, project_root=None, runtime_mode=None: calls.append(("cleanup", kind)))
    monkeypatch.setattr(
        services,
        "url_is_ready",
        lambda url, timeout_seconds=2.0: url == services.runtime_api_health_url("dev", project_root=project_root),
    )
    monkeypatch.setattr(services, "service_is_active", lambda service_name, project_root=None: False)
    monkeypatch.setattr(
        services,
        "run_systemctl",
        lambda *args, **kwargs: calls.append(("systemctl", args)) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(services, "wait_for_http", lambda url, timeout_seconds=30.0: calls.append(("wait", url)))

    services.start_all(project_root=project_root, runtime_mode="dev")

    assert calls == [
        ("ensure", "dev"),
        ("systemctl", ("start", services.DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE, services.TELEMETRY_SERVICE, services.WORKER_SERVICE, services.FRONTEND_SERVICE, services.DEV_TARGET_UNIT)),
        ("wait", services.workflow_adapter_health_url_for_lane(services.DEVELOPMENT_LANE)),
        ("wait", services.runtime_api_health_url("dev", project_root=project_root)),
        ("wait", "http://127.0.0.1:18082/"),
        ("systemctl", ("enable", services.MOBILE_UPDATE_PUBLISHER_SERVICE)),
        ("systemctl", ("start", services.MOBILE_UPDATE_PUBLISHER_SERVICE)),
        ("wait", services.MOBILE_UPDATE_PUBLISHER_HEALTH_URL),
    ]


def test_start_all_dev_mode_starts_missing_telemetry_when_api_and_frontend_are_active(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(services, "assert_runtime_listener_preflight", lambda *args, **kwargs: {})

    monkeypatch.setattr(services, "ensure_user_units", lambda root, runtime_mode=None: calls.append(("ensure", runtime_mode)))
    monkeypatch.setattr(
        services,
        "service_is_active",
        lambda service_name, project_root=None: service_name in {services.API_SERVICE, services.WORKER_SERVICE, services.FRONTEND_SERVICE},
    )
    monkeypatch.setattr(
        services,
        "cleanup_legacy_listener",
        lambda kind, project_root=None, runtime_mode=None: (_ for _ in ()).throw(AssertionError(f"cleanup should be skipped for {kind}")),
    )
    monkeypatch.setattr(
        services,
        "run_systemctl",
        lambda *args, **kwargs: calls.append(("systemctl", args)) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(services, "wait_for_http", lambda url, timeout_seconds=30.0: calls.append(("wait", url)))

    services.start_all(project_root=project_root, runtime_mode="dev")

    assert calls == [
        ("ensure", "dev"),
        ("systemctl", ("start", services.DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE, services.TELEMETRY_SERVICE, services.DEV_TARGET_UNIT)),
        ("wait", services.workflow_adapter_health_url_for_lane(services.DEVELOPMENT_LANE)),
        ("wait", services.runtime_api_health_url("dev", project_root=project_root)),
        ("wait", services.runtime_frontend_url("dev")),
        ("systemctl", ("enable", services.MOBILE_UPDATE_PUBLISHER_SERVICE)),
        ("systemctl", ("start", services.MOBILE_UPDATE_PUBLISHER_SERVICE)),
        ("wait", services.MOBILE_UPDATE_PUBLISHER_HEALTH_URL),
    ]


def test_start_all_dev_rejects_unready_adapter_even_when_ui_and_api_are_active(monkeypatch, tmp_path: Path) -> None:
    calls = []
    monkeypatch.setattr(services, "assert_runtime_listener_preflight", lambda *args, **kwargs: {})
    monkeypatch.setattr(services, "ensure_user_units", lambda *args, **kwargs: None)
    monkeypatch.setattr(services, "service_is_active", lambda *args, **kwargs: True)
    monkeypatch.setattr(services, "run_systemctl", lambda *args, **kwargs: calls.append(args))
    def wait(url, **kwargs):
        calls.append(url)
        raise services.ServiceManagerError("adapter unavailable")
    monkeypatch.setattr(services, "wait_for_http", wait)
    with pytest.raises(services.ServiceManagerError, match="adapter unavailable"):
        services.start_all(project_root=tmp_path / "repo", runtime_mode="dev")
    assert calls == [services.workflow_adapter_health_url_for_lane(services.DEVELOPMENT_LANE)]


def test_status_lines_keep_existing_container_human_output(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    monkeypatch.setattr(services, "ensure_user_units", lambda root, runtime_mode=None: None)
    monkeypatch.setattr(
        services,
        "runtime_descriptor",
        lambda project_root=None, runtime_mode=None: {
            "runtime_mode": "container",
            "runtime_active": False,
            "runtime_ready": False,
            "api_url": "http://127.0.0.1:8000",
            "frontend_url": "http://127.0.0.1:18080/bms/",
            "health": {"adapter_ready": True, "api_ready": True, "frontend_ready": False},
            "logs": [
                {"id": "workflow-adapter", "label": "Workflow adapter log", "path": str(services.WORKFLOW_ADAPTER_LOG)},
                {"id": "runtime", "label": "Core runtime log", "path": str(services.CORE_RUNTIME_LOG)},
            ],
        },
    )

    lines = services.status_lines(project_root=project_root, runtime_mode="container")

    assert lines == [
        f"Runtime: inactive ({services.CORE_RUNTIME_SERVICE})",
        f"Workflow adapter: ready ({services.WORKFLOW_ADAPTER_HEALTH_URL})",
        f"API: ready ({services.API_HEALTH_URL})",
        "Frontend: not ready (http://127.0.0.1:18080/bms/)",
        f"Workflow adapter log: {services.WORKFLOW_ADAPTER_LOG}",
        f"Runtime log: {services.CORE_RUNTIME_LOG}",
    ]


def test_status_lines_do_not_mutate_runtime_state(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    monkeypatch.setattr(
        services,
        "ensure_user_units",
        lambda root, runtime_mode=None: (_ for _ in ()).throw(AssertionError("ensure_user_units should not run during status")),
    )
    monkeypatch.setattr(
        services,
        "runtime_descriptor",
        lambda project_root=None, runtime_mode=None: {
            "runtime_mode": "dev",
            "services": [
                {"name": services.API_SERVICE, "active": True},
                {"name": services.WORKER_SERVICE, "active": True},
                {"name": services.FRONTEND_SERVICE, "active": False},
            ],
            "health": {"api_ready": True, "frontend_ready": False},
            "frontend_url": "http://127.0.0.1:5173/",
            "logs": [
                {"id": "api", "label": "API log", "path": str(services.API_LOG)},
                {"id": "worker", "label": "Background worker log", "path": str(services.WORKER_LOG)},
                {"id": "frontend", "label": "Frontend log", "path": str(services.FRONTEND_LOG)},
            ],
        },
    )

    lines = services.status_lines(project_root=project_root, runtime_mode="dev")

    assert lines == [
        f"API: ready ({services.runtime_api_health_url('dev', project_root=project_root)})",
        f"Worker: active ({services.WORKER_SERVICE})",
        f"Frontend: not ready ({services.FRONTEND_SERVICE} unit inactive; http://127.0.0.1:5173/)",
        f"API log: {services.API_LOG}",
        f"Worker log: {services.WORKER_LOG}",
        f"Frontend log: {services.FRONTEND_LOG}",
    ]


def test_start_all_container_mode_skips_legacy_cleanup_when_runtime_already_active(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(services, "assert_runtime_listener_preflight", lambda *args, **kwargs: {})

    monkeypatch.setattr(
        services,
        "ensure_user_units",
        lambda root, runtime_mode=None: calls.append(("ensure", runtime_mode)),
    )
    monkeypatch.setattr(
        services,
        "service_is_active",
        lambda service_name, project_root=None: service_name in {services.TELEMETRY_SERVICE, services.WORKFLOW_ADAPTER_SERVICE, services.CORE_RUNTIME_SERVICE},
    )
    monkeypatch.setattr(services, "url_is_ready", lambda url, timeout_seconds=2.0: True)
    monkeypatch.setattr(
        services,
        "cleanup_legacy_listener",
        lambda kind, project_root=None, runtime_mode=None: (_ for _ in ()).throw(AssertionError(f"cleanup should be skipped for {kind}")),
    )
    monkeypatch.setattr(
        services,
        "run_systemctl",
        lambda *args, **kwargs: calls.append(("systemctl", args)) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        services,
        "wait_for_http",
        lambda url, timeout_seconds=30.0: calls.append(("wait", (url, timeout_seconds))),
    )

    services.start_all(project_root=project_root, runtime_mode="container")

    assert calls == [
        ("ensure", "container"),
        ("systemctl", ("enable", services.TARGET_UNIT)),
        ("systemctl", ("start", services.TELEMETRY_SERVICE, services.WORKFLOW_ADAPTER_SERVICE, services.CORE_RUNTIME_SERVICE, services.TARGET_UNIT)),
        ("wait", (services.WORKFLOW_ADAPTER_HEALTH_URL, services.CONTAINER_HTTP_WAIT_TIMEOUT_SECONDS)),
        ("wait", (services.runtime_api_health_url("container", project_root=project_root), services.CONTAINER_HTTP_WAIT_TIMEOUT_SECONDS)),
        ("wait", (services.FRONTEND_URL, services.CONTAINER_HTTP_WAIT_TIMEOUT_SECONDS)),
    ]


def test_start_all_container_mode_blocks_when_supervisor_active_but_http_down(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(services, "assert_runtime_listener_preflight", lambda *args, **kwargs: {})

    monkeypatch.setattr(services, "ensure_user_units", lambda root, runtime_mode=None: calls.append(("ensure", runtime_mode)))
    monkeypatch.setattr(services, "ensure_target_enabled", lambda root, runtime_mode=None: calls.append(("enable", runtime_mode)))
    monkeypatch.setattr(
        services,
        "service_is_active",
        lambda service_name, project_root=None: service_name in {services.TELEMETRY_SERVICE, services.WORKFLOW_ADAPTER_SERVICE, services.CORE_RUNTIME_SERVICE},
    )
    monkeypatch.setattr(services, "url_is_ready", lambda url, timeout_seconds=2.0: False)
    monkeypatch.setattr(
        services,
        "run_core_runtime_script",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not bypass supervisor recovery budget")),
    )

    with pytest.raises(services.ServiceManagerError, match="Automatic lifecycle restart is disabled"):
        services.start_all(project_root=project_root, runtime_mode="container")

    assert calls == [("ensure", "container"), ("enable", "container")]


def test_start_all_container_mode_never_kills_existing_listeners_before_first_start(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(services, "assert_runtime_listener_preflight", lambda *args, **kwargs: {})

    monkeypatch.setattr(
        services,
        "ensure_user_units",
        lambda root, runtime_mode=None: calls.append(("ensure", runtime_mode)),
    )
    monkeypatch.setattr(services, "service_is_active", lambda service_name, project_root=None: False)
    monkeypatch.setattr(
        services,
        "cleanup_legacy_listener",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("launch must never kill a listener")),
    )
    monkeypatch.setattr(
        services,
        "run_systemctl",
        lambda *args, **kwargs: calls.append(("systemctl", args)) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        services,
        "wait_for_http",
        lambda url, timeout_seconds=30.0: calls.append(("wait", (url, timeout_seconds))),
    )

    services.start_all(project_root=project_root, runtime_mode="container")

    assert calls == [
        ("ensure", "container"),
        ("systemctl", ("enable", services.TARGET_UNIT)),
        ("systemctl", ("start", services.TELEMETRY_SERVICE, services.WORKFLOW_ADAPTER_SERVICE, services.CORE_RUNTIME_SERVICE, services.TARGET_UNIT)),
        ("wait", (services.WORKFLOW_ADAPTER_HEALTH_URL, services.CONTAINER_HTTP_WAIT_TIMEOUT_SECONDS)),
        ("wait", (services.runtime_api_health_url("container", project_root=project_root), services.CONTAINER_HTTP_WAIT_TIMEOUT_SECONDS)),
        ("wait", (services.FRONTEND_URL, services.CONTAINER_HTTP_WAIT_TIMEOUT_SECONDS)),
    ]


def test_restart_all_container_mode_enables_target_before_restart(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(services, "assert_runtime_listener_preflight", lambda *args, **kwargs: {})

    monkeypatch.setattr(
        services,
        "ensure_user_units",
        lambda root, runtime_mode=None: calls.append(("ensure", runtime_mode)),
    )
    monkeypatch.setattr(
        services,
        "run_systemctl",
        lambda *args, **kwargs: calls.append(("systemctl", args)) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        services,
        "cleanup_legacy_listener",
        lambda kind, project_root=None, runtime_mode=None: calls.append(("cleanup", kind)),
    )
    monkeypatch.setattr(
        services,
        "wait_for_http",
        lambda url, timeout_seconds=30.0: calls.append(("wait", (url, timeout_seconds))),
    )

    services.restart_all(project_root=project_root, runtime_mode="container")

    assert calls == [
        ("ensure", "container"),
        ("systemctl", ("enable", services.TARGET_UNIT)),
        ("systemctl", ("stop", services.TARGET_UNIT)),
        (
            "systemctl",
            (
                "stop",
                services.WORKFLOW_ADAPTER_SERVICE,
                services.CORE_RUNTIME_SERVICE,
            ),
        ),
        ("systemctl", ("reset-failed", services.WORKFLOW_ADAPTER_SERVICE, services.CORE_RUNTIME_SERVICE)),
        ("systemctl", ("start", services.TELEMETRY_SERVICE, services.WORKFLOW_ADAPTER_SERVICE, services.CORE_RUNTIME_SERVICE, services.TARGET_UNIT)),
        ("wait", (services.WORKFLOW_ADAPTER_HEALTH_URL, services.CONTAINER_HTTP_WAIT_TIMEOUT_SECONDS)),
        ("wait", (services.runtime_api_health_url("container", project_root=project_root), services.CONTAINER_HTTP_WAIT_TIMEOUT_SECONDS)),
        ("wait", (services.FRONTEND_URL, services.CONTAINER_HTTP_WAIT_TIMEOUT_SECONDS)),
    ]


def test_restart_all_dev_waits_for_adapter_before_api_and_frontend(
    monkeypatch,
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "repo"
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(services, "assert_runtime_listener_preflight", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        services,
        "ensure_user_units",
        lambda root, runtime_mode=None: calls.append(("ensure", runtime_mode)),
    )
    monkeypatch.setattr(
        services,
        "service_is_active",
        lambda service_name, project_root=None: service_name == services.API_SERVICE,
    )
    monkeypatch.setattr(
        services,
        "run_systemctl",
        lambda *args, **kwargs: calls.append(("systemctl", args)) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        services,
        "cleanup_legacy_listener",
        lambda kind, project_root=None, runtime_mode=None: calls.append(("cleanup", kind)),
    )
    monkeypatch.setattr(
        services,
        "wait_for_http",
        lambda url, timeout_seconds=30.0: calls.append(("wait", (url, timeout_seconds))),
    )
    monkeypatch.setattr(services, "_mobile_update_publisher_revision", lambda: None)
    monkeypatch.setattr(services, "git_build_identity", lambda root: {"revision": "a" * 40})

    services.restart_all(project_root=project_root, runtime_mode="dev")

    assert ("systemctl", ("restart", services.TELEMETRY_SERVICE)) in calls
    assert calls.index(("systemctl", ("restart", services.TELEMETRY_SERVICE))) < calls.index(
        ("systemctl", ("stop", services.DEV_TARGET_UNIT, services.FRONTEND_SERVICE, services.WORKER_SERVICE))
    )
    reset = calls.index(("systemctl", ("reset-failed", services.DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE, services.API_SERVICE, services.WORKER_SERVICE, services.FRONTEND_SERVICE)))
    assert reset < next(i for i, call in enumerate(calls) if call[0] == "systemctl" and call[1][0] == "start")
    wait_calls = [call for call in calls if call[0] == "wait"]
    assert wait_calls == [
        (
            "wait",
            (
                services.workflow_adapter_health_url_for_lane(services.DEVELOPMENT_LANE),
                services.DEV_HTTP_WAIT_TIMEOUT_SECONDS,
            ),
        ),
        (
            "wait",
            (
                services.runtime_api_health_url("dev", project_root=project_root),
                services.DEV_HTTP_WAIT_TIMEOUT_SECONDS,
            ),
        ),
        (
            "wait",
            (
                services.runtime_frontend_url("dev", project_root=project_root),
                services.DEV_HTTP_WAIT_TIMEOUT_SECONDS,
            ),
        ),
        (
            "wait",
            (
                services.MOBILE_UPDATE_PUBLISHER_HEALTH_URL,
                services.DEFAULT_HTTP_WAIT_TIMEOUT_SECONDS,
            ),
        ),
    ]


def test_core_runtime_script_delegates_to_bounded_supervisor() -> None:
    script = (services.get_project_root() / "scripts" / "run_biomodstack_core_runtime.sh").read_text(encoding="utf-8")

    assert "biomodstack_core_runtime_controller.py" in script
    assert "BMS_STATE_DIR must be explicitly configured" in script
    assert "no fallback state root is permitted" in script
    assert "remove-orphans" not in script
    assert "cleanup_legacy_api_listener_if_needed" not in script
    assert "supervise|preflight|status|up|stop|down" in script
    assert "rebuild|build)" in script


def test_api_runtime_image_contains_ssh_client_for_bioxp_lifecycle_actions() -> None:
    dockerfile = (services.get_project_root() / "docker" / "api.Dockerfile").read_text(encoding="utf-8")

    assert "openssh-client" in dockerfile


def test_core_runtime_compose_bounds_docker_json_logs() -> None:
    compose = (services.get_project_root() / "compose.core-runtime.yml").read_text(encoding="utf-8")

    assert "x-bms-json-logging: &bms-json-logging" in compose
    assert "max-size: ${BMS_DOCKER_LOG_MAX_SIZE:-10m}" in compose
    assert "max-file: \"${BMS_DOCKER_LOG_MAX_FILE:-5}\"" in compose
    assert compose.count("logging: *bms-json-logging") == 5


def test_core_runtime_compose_disables_docker_restart_policy() -> None:
    compose = (services.get_project_root() / "compose.core-runtime.yml").read_text(encoding="utf-8")

    assert "restart: unless-stopped" not in compose
    assert compose.count('restart: "no"') == 5


def test_stop_all_container_mode_is_prod_scoped(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    calls: list[tuple[str, object]] = []

    monkeypatch.setattr(
        services,
        "ensure_user_units",
        lambda root, runtime_mode=None: calls.append(("ensure", runtime_mode)),
    )
    monkeypatch.setattr(
        services,
        "run_systemctl",
        lambda *args, **kwargs: calls.append(("systemctl", args)) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        services,
        "cleanup_legacy_listener",
        lambda kind, project_root=None, runtime_mode=None: (_ for _ in ()).throw(AssertionError(f"container stop should not clean dev {kind}")),
    )

    services.stop_all(project_root=project_root, runtime_mode="container")

    assert calls == [
        ("ensure", "container"),
        ("systemctl", ("stop", services.TARGET_UNIT)),
        (
            "systemctl",
            (
                "stop",
                services.WORKFLOW_ADAPTER_SERVICE,
                services.CORE_RUNTIME_SERVICE,
            ),
        ),
    ]


def test_stop_all_dev_mode_stops_dev_frontend_without_touching_container_api(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    calls: list[tuple[str, object]] = []

    monkeypatch.setattr(services, "ensure_user_units", lambda root, runtime_mode=None: calls.append(("ensure", runtime_mode)))
    monkeypatch.setattr(
        services,
        "run_systemctl",
        lambda *args, **kwargs: calls.append(("systemctl", args)) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(services, "cleanup_legacy_listener", lambda kind, project_root=None, runtime_mode=None: calls.append(("cleanup", kind)))
    monkeypatch.setattr(services, "service_is_active", lambda name, project_root=None: False)

    services.stop_all(project_root=project_root, runtime_mode="dev")

    assert calls == [
        ("ensure", "dev"),
        ("systemctl", ("stop", services.DEV_TARGET_UNIT, services.FRONTEND_SERVICE, services.WORKER_SERVICE)),
        ("cleanup", "frontend"),
    ]


def test_start_api_container_mode_blocks_foreign_api_listener_without_killing_it(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(services, "docker_compose_service_is_running", lambda *args, **kwargs: False)

    monkeypatch.setattr(
        services,
        "listener_pids",
        lambda port: [9012] if port == services.API_PORT else [],
    )
    monkeypatch.setattr(services, "pid_is_biomodstack_runtime_container", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        services,
        "cleanup_legacy_listener",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not kill a foreign listener")),
    )
    monkeypatch.setattr(
        services,
        "run_core_runtime_script",
        lambda *args, **kwargs: calls.append(("compose", args)),
    )

    with pytest.raises(services.ServiceManagerError, match="api port 18000"):
        services.start_api(project_root=project_root, runtime_mode="container")

    assert calls == []


def test_stop_api_container_mode_stops_only_container_api_service(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    calls: list[tuple[str, object]] = []

    monkeypatch.setattr(services, "ensure_user_units", lambda root, runtime_mode=None: calls.append(("ensure", runtime_mode)))
    monkeypatch.setattr(
        services,
        "run_core_runtime_script",
        lambda *args, **kwargs: calls.append(("compose", args)) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )

    services.stop_api(project_root=project_root, runtime_mode="container")

    assert calls == [
        ("ensure", "container"),
        ("compose", ("stop", "bms-api")),
    ]


def test_start_api_dev_mode_can_coexist_with_container_api_on_prod_port(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    calls: list[tuple[str, object]] = []

    monkeypatch.setattr(
        services,
        "ensure_user_units",
        lambda root, runtime_mode=None: calls.append(("ensure", runtime_mode)),
    )
    monkeypatch.setattr(services, "listener_pids", lambda port: [9012] if port == services.API_PORT else [])
    monkeypatch.setattr(services, "service_is_active", lambda name, project_root=None: False)
    monkeypatch.setattr(
        services,
        "cleanup_legacy_listener",
        lambda kind, project_root=None, runtime_mode=None: calls.append(
            ("cleanup", (kind, runtime_mode))
        ),
    )
    monkeypatch.setattr(
        services,
        "run_systemctl",
        lambda *args, **kwargs: calls.append(("systemctl", args))
        or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        services,
        "wait_for_http",
        lambda url, timeout_seconds=30.0: calls.append(("wait", url)),
    )

    services.start_api(project_root=project_root, runtime_mode="dev")

    assert calls == [
        ("ensure", "dev"),
        (
            "systemctl",
            ("start", services.DEVELOPMENT_WORKFLOW_ADAPTER_SERVICE, services.API_SERVICE),
        ),
        ("wait", services.DEVELOPMENT_WORKFLOW_ADAPTER_HEALTH_URL),
        ("wait", services.runtime_api_health_url("dev", project_root=project_root)),
    ]


def test_stop_api_dev_mode_stops_systemd_service_and_cleans_listener(monkeypatch, tmp_path: Path) -> None:
    project_root = tmp_path / "repo"
    calls: list[tuple[str, object]] = []

    monkeypatch.setattr(services, "ensure_user_units", lambda root, runtime_mode=None: calls.append(("ensure", runtime_mode)))
    monkeypatch.setattr(
        services,
        "run_systemctl",
        lambda *args, **kwargs: calls.append(("systemctl", args)) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        services,
        "cleanup_legacy_listener",
        lambda kind, project_root=None, runtime_mode=None: calls.append(("cleanup", kind)),
    )

    services.stop_api(project_root=project_root, runtime_mode="dev")

    assert calls == [
        ("ensure", "dev"),
        ("systemctl", ("stop", services.API_SERVICE)),
        ("cleanup", "api"),
    ]


class _HttpResponse:
    def __init__(self, status: int) -> None:
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None


@pytest.mark.parametrize(
    ("status", "expected"),
    [(200, True), (204, False), (404, False), (500, False)],
)
def test_url_is_ready_requires_exact_http_200(monkeypatch, status: int, expected: bool) -> None:
    monkeypatch.setattr(services.urllib.request, "urlopen", lambda *args, **kwargs: _HttpResponse(status))

    assert services.url_is_ready("http://operator-surface.test/health") is expected


@pytest.mark.parametrize(("served", "expected_restart"), [("a" * 40, False), ("b" * 40, True), (None, True)])
def test_restart_all_dev_restarts_publisher_only_for_another_revision(
    monkeypatch, tmp_path: Path, served, expected_restart,
) -> None:
    calls: list[tuple] = []
    monkeypatch.setattr(services, "assert_runtime_listener_preflight", lambda *args, **kwargs: {})
    monkeypatch.setattr(services, "ensure_user_units", lambda root, runtime_mode=None: None)
    monkeypatch.setattr(services, "service_is_active", lambda name, project_root=None: True)
    monkeypatch.setattr(services, "url_is_ready", lambda url, timeout_seconds=2.0: True)
    monkeypatch.setattr(services, "cleanup_legacy_listener", lambda *args, **kwargs: None)
    monkeypatch.setattr(services, "wait_for_http", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        services, "run_systemctl",
        lambda *args, **kwargs: calls.append(args) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(services, "_mobile_update_publisher_revision", lambda: served)
    monkeypatch.setattr(services, "git_build_identity", lambda root: {"revision": "a" * 40})

    services.restart_all(project_root=tmp_path / "repo", runtime_mode="dev")

    assert (("restart", services.MOBILE_UPDATE_PUBLISHER_SERVICE) in calls) is expected_restart


@pytest.mark.parametrize(
    ("stdout", "returncode", "expected"),
    [
        ("Id=a.service\nLoadState=loaded\nNeedDaemonReload=no\n", 0, False),
        ("Id=a.service\nLoadState=loaded\nNeedDaemonReload=yes\n", 0, True),
        ("Id=a.service\nLoadState=not-found\nNeedDaemonReload=no\n", 0, True),
        ("", 1, True),
    ],
)
def test_units_need_daemon_reload_follows_systemd(monkeypatch, stdout, returncode, expected) -> None:
    monkeypatch.setattr(
        services, "run_systemctl",
        lambda *args, **kwargs: SimpleNamespace(returncode=returncode, stdout=stdout, stderr=""),
    )
    assert services.units_need_daemon_reload(["a.service"]) is expected


def test_ensure_user_units_skips_reload_when_systemd_is_current(monkeypatch, tmp_path: Path) -> None:
    reloads: list[object] = []
    monkeypatch.setattr(services, "LOG_DIR", tmp_path)
    for name in ("API_LOG", "FRONTEND_LOG", "MOBILE_UPDATE_PUBLISHER_LOG", "WORKFLOW_ADAPTER_LOG",
                 "DEVELOPMENT_WORKFLOW_ADAPTER_LOG", "PRODUCTION_WORKFLOW_ADAPTER_LOG", "CORE_RUNTIME_LOG"):
        monkeypatch.setattr(services, name, tmp_path / f"{name}.log")
    monkeypatch.setattr(services, "rotate_runtime_logs", lambda: None)
    monkeypatch.setattr(services, "install_user_units", lambda **kwargs: [tmp_path / "x.service"])
    monkeypatch.setattr(services, "daemon_reload", lambda project_root=None: reloads.append(project_root))
    monkeypatch.setattr(services, "units_need_daemon_reload", lambda names, project_root=None: False)
    services.ensure_user_units(tmp_path)
    assert reloads == []
    monkeypatch.setattr(services, "units_need_daemon_reload", lambda names, project_root=None: True)
    services.ensure_user_units(tmp_path)
    assert reloads == [tmp_path]


def _make_fake_executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_launch_preferences_accept_desktop_and_normalize_tauri_alias(tmp_path: Path, monkeypatch) -> None:
    config_home = tmp_path / "config"
    prefs_path = config_home / "biomodstack" / "launch_preferences.json"
    prefs_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))

    prefs_path.write_text('{"default_surface": " TAURI ", "auto_open_hosted_web_on_start": false}', encoding="utf-8")
    assert services.load_launch_preferences() == {
        "default_surface": services.DESKTOP_LAUNCH_SURFACE,
        "auto_open_hosted_web_on_start": False,
    }

    prefs_path.write_text('{"default_surface": "desktop", "auto_open_hosted_web_on_start": true}', encoding="utf-8")
    assert services.load_launch_preferences() == {
        "default_surface": services.DESKTOP_LAUNCH_SURFACE,
        "auto_open_hosted_web_on_start": True,
    }


def test_find_desktop_tauri_binary_resolution_precedence(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.delenv("BMS_DESKTOP_BIN", raising=False)
    monkeypatch.setattr(services.shutil, "which", lambda name: None)

    assert services.find_desktop_tauri_binary(repo) is None
    assert services.desktop_app_status(repo) == {
        "available": False,
        "binary_path": None,
        "build_command": "./start_ui.sh desktop-build",
        "shell": "tauri-v2",
        "stale": False,
        "binary_mtime": None,
        "newest_source_mtime": None,
    }

    # PATH fallback when no in-tree binary exists
    path_bin = _make_fake_executable(tmp_path / "bin" / "biomodstack-desktop")
    monkeypatch.setattr(services.shutil, "which", lambda name: str(path_bin) if name == "biomodstack-desktop" else None)
    assert services.find_desktop_tauri_binary(repo) == path_bin.resolve()

    # In-tree debug binary beats PATH
    debug_bin = _make_fake_executable(
        repo / "platform" / "desktop-tauri" / "src-tauri" / "target" / "debug" / "biomodstack-desktop"
    )
    assert services.find_desktop_tauri_binary(repo) == debug_bin.resolve()

    # In-tree release binary beats debug
    release_bin = _make_fake_executable(
        repo / "platform" / "desktop-tauri" / "src-tauri" / "target" / "release" / "biomodstack-desktop"
    )
    assert services.find_desktop_tauri_binary(repo) == release_bin.resolve()

    # Explicit BMS_DESKTOP_BIN overrides release
    override_bin = _make_fake_executable(tmp_path / "custom" / "biomodstack-desktop")
    monkeypatch.setenv("BMS_DESKTOP_BIN", str(override_bin))
    assert services.find_desktop_tauri_binary(repo) == override_bin.resolve()
    assert services.desktop_app_status(repo) == {
        "available": True,
        "binary_path": str(override_bin.resolve()),
        "build_command": "./start_ui.sh desktop-build",
        "shell": "tauri-v2",
        "stale": False,
        "binary_mtime": override_bin.stat().st_mtime,
        "newest_source_mtime": None,
    }

    # Non-executable file in BMS_DESKTOP_BIN is skipped in favor of release binary
    non_exec = tmp_path / "custom" / "not-executable"
    non_exec.write_text("not executable", encoding="utf-8")
    non_exec.chmod(0o644)
    monkeypatch.setenv("BMS_DESKTOP_BIN", str(non_exec))
    assert services.find_desktop_tauri_binary(repo) == release_bin.resolve()


def test_launch_desktop_app_raises_with_build_hint_when_missing(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.delenv("BMS_DESKTOP_BIN", raising=False)
    monkeypatch.setattr(services.shutil, "which", lambda name: None)

    with pytest.raises(FileNotFoundError, match=r"\./start_ui\.sh desktop-build"):
        services.launch_desktop_app(repo, runtime_mode="dev", url="http://127.0.0.1:18082/")


def test_launch_desktop_app_spawns_detached_process_with_expected_args(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    binary = _make_fake_executable(
        repo / "platform" / "desktop-tauri" / "src-tauri" / "target" / "release" / "biomodstack-desktop"
    )
    monkeypatch.delenv("BMS_DESKTOP_BIN", raising=False)
    spawned: list[tuple[list[str], dict[str, Any]]] = []

    def fake_popen(argv, **kwargs):
        spawned.append((list(argv), kwargs))
        return SimpleNamespace(pid=42424)

    monkeypatch.setattr(services.subprocess, "Popen", fake_popen)

    result = services.launch_desktop_app(
        repo,
        runtime_mode="dev",
        url="http://127.0.0.1:18082/",
    )

    assert result == {
        "launched": True,
        "pid": 42424,
        "binary_path": str(binary.resolve()),
        "runtime_mode": "dev",
        "shell": "tauri-v2",
    }
    assert len(spawned) == 1
    argv, kwargs = spawned[0]
    assert argv == [
        str(binary.resolve()),
        "--bms-home",
        str(repo.resolve()),
        "--runtime",
        "dev",
        "--url",
        "http://127.0.0.1:18082/",
    ]
    assert kwargs["start_new_session"] is True
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL
    assert kwargs["env"]["BMS_HOME"] == str(repo.resolve())
    assert kwargs["env"]["BMS_RUNTIME_MODE"] == "dev"

    # Optional flags omitted when runtime_mode and url are None
    spawned.clear()
    minimal = services.launch_desktop_app(repo)
    assert minimal["runtime_mode"] is None
    assert spawned[0][0] == [str(binary.resolve()), "--bms-home", str(repo.resolve())]


def test_system_router_desktop_app_status_and_launch_routes(monkeypatch) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    api_root = REPO_ROOT / "platform" / "api"
    if str(api_root) not in sys.path:
        sys.path.insert(0, str(api_root))
    from routers import system  # noqa: E402

    def _client(host: str = "127.0.0.1") -> TestClient:
        app = FastAPI()
        app.include_router(system.router, prefix="/api")
        return TestClient(app, client=(host, 50000))

    monkeypatch.delenv("BMS_CORE_RUNTIME_MODE", raising=False)
    expected_status = {
        "available": True,
        "binary_path": "/opt/bms/biomodstack-desktop",
        "build_command": "./start_ui.sh desktop-build",
        "shell": "tauri-v2",
    }
    monkeypatch.setattr(system, "desktop_app_status", lambda: expected_status)

    # Local admin guard enforced on GET and POST
    with _client("100.64.0.9") as remote_client:
        assert remote_client.get("/api/system/desktop-app/status").status_code == 403
        assert remote_client.post("/api/system/launch-desktop-app", json={"runtime": "dev"}).status_code == 403

    with _client() as client:
        status_resp = client.get("/api/system/desktop-app/status")
        assert status_resp.status_code == 200
        assert status_resp.json() == expected_status

        launch_calls: list[tuple[str | None, str | None]] = []

        def fake_launch(*, runtime_mode=None, url=None):
            launch_calls.append((runtime_mode, url))
            return {
                "launched": True,
                "pid": 5150,
                "binary_path": "/opt/bms/biomodstack-desktop",
                "runtime_mode": runtime_mode,
                "shell": "tauri-v2",
            }

        monkeypatch.setattr(system, "launch_desktop_app", fake_launch)

        # Valid launch with loopback URL + runtime
        ok_resp = client.post(
            "/api/system/launch-desktop-app",
            json={"runtime": "dev", "url": "http://127.0.0.1:18082/projects"},
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json() == {
            "launched": True,
            "pid": 5150,
            "binary_path": "/opt/bms/biomodstack-desktop",
            "runtime_mode": "dev",
            "shell": "tauri-v2",
        }

        # Valid launch with no JSON body and with IPv6 / localhost loopback URLs
        assert client.post("/api/system/launch-desktop-app").status_code == 200
        assert client.post(
            "/api/system/launch-desktop-app",
            json={"runtime": "container", "url": "http://localhost:18080/bms/"},
        ).status_code == 200
        assert client.post(
            "/api/system/launch-desktop-app",
            json={"url": "http://[::1]:18082/"},
        ).status_code == 200
        assert launch_calls == [
            ("dev", "http://127.0.0.1:18082/projects"),
            (None, None),
            ("container", "http://localhost:18080/bms/"),
            (None, "http://[::1]:18082/"),
        ]

        # Reject non-loopback or unsafe URLs and invalid runtime mode
        for bad_url in (
            "https://evil.example.com/",
            "http://127.0.0.1.evil.com/",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "http://user:pass@127.0.0.1:18082/",
        ):
            bad_resp = client.post("/api/system/launch-desktop-app", json={"url": bad_url})
            assert bad_resp.status_code == 400, f"expected 400 for {bad_url}"

        bad_rt = client.post("/api/system/launch-desktop-app", json={"runtime": "invalid"})
        assert bad_rt.status_code == 400

        # Missing binary -> HTTP 409 with build hint
        monkeypatch.setattr(
            system,
            "launch_desktop_app",
            lambda **kwargs: (_ for _ in ()).throw(
                FileNotFoundError("binary missing; run ./start_ui.sh desktop-build")
            ),
        )
        missing_resp = client.post("/api/system/launch-desktop-app", json={"runtime": "dev"})
        assert missing_resp.status_code == 409
        assert "./start_ui.sh desktop-build" in missing_resp.json()["detail"]

        # Running inside containerized API (BMS_CORE_RUNTIME_MODE=1) -> HTTP 409 with host launch hint
        monkeypatch.setenv("BMS_CORE_RUNTIME_MODE", "1")
        container_resp = client.post("/api/system/launch-desktop-app", json={"runtime": "container"})
        assert container_resp.status_code == 409
        detail = container_resp.json()["detail"]
        assert "GTK4" in detail
        assert "./start_ui.sh desktop" in detail


def _touch_with_mtime(path: Path, mtime: float, content: str = "x") -> Path:
    import os

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


def test_desktop_tauri_source_mtime_scans_expected_sources_and_skips_target_and_gen(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    assert services.desktop_tauri_source_mtime(repo) is None

    tauri_root = repo / "platform" / "desktop-tauri"
    src_tauri = tauri_root / "src-tauri"
    _touch_with_mtime(tauri_root / "fallback-dist" / "index.html", 1_700_000_010.0)
    _touch_with_mtime(src_tauri / "Cargo.toml", 1_700_000_020.0)
    _touch_with_mtime(src_tauri / "Cargo.lock", 1_700_000_025.0)
    _touch_with_mtime(src_tauri / "tauri.conf.json", 1_700_000_030.0)
    _touch_with_mtime(src_tauri / "build.rs", 1_700_000_035.0)
    _touch_with_mtime(src_tauri / "src" / "main.rs", 1_700_000_040.0)
    _touch_with_mtime(src_tauri / "capabilities" / "default.json", 1_700_000_045.0)
    _touch_with_mtime(src_tauri / "icons" / "icon.png", 1_700_000_050.0)

    # Ignored directories and non-source docs with much newer mtimes must NOT affect the result
    _touch_with_mtime(src_tauri / "target" / "release" / "artifact.o", 1_900_000_000.0)
    _touch_with_mtime(src_tauri / "gen" / "schemas" / "schema.json", 1_900_000_100.0)
    _touch_with_mtime(src_tauri / "src" / "target" / "scratch.rs", 1_900_000_200.0)
    _touch_with_mtime(src_tauri / "src" / "gen" / "generated.rs", 1_900_000_300.0)
    _touch_with_mtime(tauri_root / "README.md", 1_900_000_400.0)

    assert services.desktop_tauri_source_mtime(repo) == pytest.approx(1_700_000_050.0)

    # Updating fallback-dist advances newest mtime
    _touch_with_mtime(tauri_root / "fallback-dist" / "nested" / "app.js", 1_700_000_099.0)
    assert services.desktop_tauri_source_mtime(repo) == pytest.approx(1_700_000_099.0)


def test_desktop_app_status_stale_detection(tmp_path: Path, monkeypatch) -> None:
    import os

    repo = tmp_path / "repo"
    src_file = _touch_with_mtime(
        repo / "platform" / "desktop-tauri" / "src-tauri" / "src" / "lib.rs",
        1_700_001_000.0,
    )
    monkeypatch.delenv("BMS_DESKTOP_BIN", raising=False)
    monkeypatch.setattr(services.shutil, "which", lambda name: None)

    # Missing binary -> available=False, stale=False, newest_source_mtime still reported
    missing_status = services.desktop_app_status(repo)
    assert missing_status["available"] is False
    assert missing_status["stale"] is False
    assert missing_status["binary_mtime"] is None
    assert missing_status["newest_source_mtime"] == pytest.approx(1_700_001_000.0)

    # Binary newer than source -> stale=False
    binary = _make_fake_executable(
        repo / "platform" / "desktop-tauri" / "src-tauri" / "target" / "release" / "biomodstack-desktop"
    )
    os.utime(binary, (1_700_001_050.0, 1_700_001_050.0))
    # Newer files inside target/ must NOT mark binary stale
    _touch_with_mtime(
        repo / "platform" / "desktop-tauri" / "src-tauri" / "target" / "release" / "deps" / "foo.d",
        1_700_009_000.0,
    )
    fresh_status = services.desktop_app_status(repo)
    assert fresh_status["available"] is True
    assert fresh_status["binary_path"] == str(binary.resolve())
    assert fresh_status["build_command"] == "./start_ui.sh desktop-build"
    assert fresh_status["shell"] == "tauri-v2"
    assert fresh_status["stale"] is False
    assert fresh_status["binary_mtime"] == pytest.approx(1_700_001_050.0)
    assert fresh_status["newest_source_mtime"] == pytest.approx(1_700_001_000.0)

    # Source within +1.0s tolerance of binary -> still not stale
    os.utime(src_file, (1_700_001_050.8, 1_700_001_050.8))
    tolerance_status = services.desktop_app_status(repo)
    assert tolerance_status["stale"] is False

    # Source strictly newer than binary + 1.0s -> stale=True
    os.utime(src_file, (1_700_001_055.0, 1_700_001_055.0))
    stale_status = services.desktop_app_status(repo)
    assert stale_status["available"] is True
    assert stale_status["stale"] is True
    assert stale_status["binary_mtime"] == pytest.approx(1_700_001_050.0)
    assert stale_status["newest_source_mtime"] == pytest.approx(1_700_001_055.0)





