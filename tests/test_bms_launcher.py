"""Behavioral unit tests for the lightweight native BioModStack launcher."""
from __future__ import annotations

import stat
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.bms_launcher.controller import LauncherController
from scripts.bms_launcher.desktop_entries import (
    check_desktop_entries,
    install_desktop_entries,
    render_desktop_entry,
)
from scripts.bms_launcher.state import (
    filter_log_lines,
    parse_prerequisite_blocked_snapshot,
    parse_runtime_snapshot,
    summarize_tools_status,
)


def _sample_dev_payload(*, worker_active: bool = True, conflict: bool = False) -> dict:
    return {
        "runtime_mode": "dev",
        "runtime_ready": not conflict,
        "telemetry_active": True,
        "api_url": "http://127.0.0.1:18002",
        "browser_url": "http://127.0.0.1:18082/",
        "components": {
            "api": {"ready": True, "state": "ready", "port": 18002, "listeners": [{"pid": 1001, "command": "uvicorn"}]},
            "frontend": {"ready": True, "state": "ready", "port": 18082, "listeners": [{"pid": 1002, "command": "vite"}]},
            "workflow-adapter": {"ready": True, "state": "ready", "port": 18001, "listeners": [{"pid": 1003, "command": "adapter"}]},
        },
        "worker_status": {"id": "worker", "unit": "biomodstack-worker.service", "active": worker_active, "ready": worker_active},
        "companion_services": {
            "stats-toolkit": {"label": "Stats Toolkit", "active": True, "ready": True, "port": ":18180 / :18181", "url": "http://127.0.0.1:18180/stats/"},
            "atomworks-studio": {"label": "AtomWorks Studio", "active": True, "ready": True, "port": ":18092"},
            "mobile-publisher": {"label": "Mobile Publisher", "active": True, "ready": True, "port": ":18003", "log_id": "mobile-publisher"},
            "minknow-host-agent": {"label": "MinKNOW Host Agent", "active": True, "ready": True, "port": ":18798"},
        },
        "tailnet_summary": {"available": True, "selected_environment": "development", "tailnet_origin": "https://node.example.ts.net"},
        "dev_auto_deploy": {"timer": "biomodstack-dev-sync.timer", "active": True, "enabled": True},
        "listener_preflight": {
            "ok": not conflict,
            "conflicts": ["host-agent"] if conflict else [],
            "components": {
                "host-agent": {
                    "port": 18798,
                    "ok": not conflict,
                    "listeners": [{"pid": 869691, "command": "python scripts/bms_host_agent.py --port 18798"}],
                }
            } if conflict else {},
        },
        "paths": {
            "project_root": "/srv/bms",
            "dev_data_root": "/srv/bms-dev",
            "dev_results_dir": "/srv/bms-dev/results",
        },
        "all_logs": [
            {"id": "api", "label": "API Backend (api.log)", "path": "/tmp/api.log"},
            {"id": "worker", "label": "Background Worker (worker.log)", "path": "/tmp/worker.log"},
            {"id": "telemetry", "label": "Telemetry Collector (telemetry.log)", "path": "/tmp/telemetry.log"},
        ],
    }


def test_parse_runtime_snapshot_healthy_dev() -> None:
    snap = parse_runtime_snapshot(_sample_dev_payload())

    assert snap.runtime_mode == "dev"
    assert snap.overall_state == "ok"
    assert snap.overall_label == "Ready"
    assert snap.tailnet_label == "Tailnet → Dev"
    assert snap.banner is None
    assert len(snap.core_services) == 5
    assert [s.id for s in snap.core_services] == ["api", "worker", "frontend", "workflow-adapter", "telemetry"]
    assert all(s.state == "ok" for s in snap.core_services)
    assert len(snap.companions) == 4
    assert snap.dev_auto_deploy_active is True
    assert snap.results_dir == "/srv/bms-dev/results"


def test_parse_runtime_snapshot_worker_degraded_surfaces_warning_banner() -> None:
    snap = parse_runtime_snapshot(_sample_dev_payload(worker_active=False))

    assert snap.overall_state == "warn"
    assert snap.overall_label == "Degraded"
    assert snap.banner is not None
    assert snap.banner.kind == "warn"
    assert snap.banner.log_id == "worker"
    worker_row = next(s for s in snap.core_services if s.id == "worker")
    assert worker_row.state == "warn"


def test_parse_runtime_snapshot_port_conflict_surfaces_error_banner() -> None:
    snap = parse_runtime_snapshot(_sample_dev_payload(conflict=True))

    assert snap.overall_state == "err"
    assert snap.overall_label == "Port Conflict"
    assert snap.banner is not None
    assert snap.banner.kind == "err"
    assert "18798" in snap.banner.title
    assert "869691" in snap.banner.code
    minknow = next(c for c in snap.companions if c.id == "minknow-host-agent")
    assert minknow.state == "err"


def test_parse_runtime_snapshot_stopped_state() -> None:
    snap = parse_runtime_snapshot(
        {
            "runtime_mode": "dev",
            "runtime_ready": False,
            "telemetry_active": False,
            "components": {},
            "worker_status": {"active": False},
            "listener_preflight": {"ok": True, "conflicts": [], "components": {}},
        }
    )

    assert snap.overall_state == "off"
    assert snap.overall_label == "Stopped"
    assert snap.banner is None
    assert snap.tailnet_label == "Tailnet → Local"


def test_filter_log_lines_and_tools_summary() -> None:
    raw = "INFO started\nWARN slow query\nERROR boom\nTraceback (most recent call last)\nINFO done"
    assert filter_log_lines(raw, level="all").splitlines() == raw.splitlines()
    assert filter_log_lines(raw, level="warn").splitlines() == [
        "WARN slow query",
        "ERROR boom",
        "Traceback (most recent call last)",
    ]
    assert filter_log_lines(raw, level="err").splitlines() == [
        "ERROR boom",
        "Traceback (most recent call last)",
    ]
    assert filter_log_lines(raw, level="all", query="query") == "WARN slow query"

    assert summarize_tools_status(
        {"tools": [{"status": "ready"}, {"status": "ready"}, {"status": "building"}]}
    ) == "2 / 3 ready · 1 building · managed via tools-v1/"
    assert "unavailable" in summarize_tools_status(None).lower()


def test_desktop_entries_detect_stale_markers_and_install_cleanly(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    app_entry = tmp_path / ".local" / "share" / "applications" / "biomodstack.desktop"
    desk_entry = tmp_path / "Desktop" / "biomodstack.desktop"
    app_entry.parent.mkdir(parents=True)
    desk_entry.parent.mkdir(parents=True)

    desk_entry.write_text("Exec=/usr/bin/python3 /opt/old/biomodstack_panel.py\n", encoding="utf-8")
    app_entry.write_text("Exec=/opt/dev-python-uv-0.13.10/bin/python3.12 launch.py\n", encoding="utf-8")

    before = check_desktop_entries(repo, targets=[app_entry, desk_entry])
    assert before["ok"] is False
    assert any("biomodstack_panel.py" in issue for issue in before["entries"][1]["issues"])
    assert any("dev-python-uv-" in issue for issue in before["entries"][0]["issues"])

    installed = install_desktop_entries(repo, targets=[app_entry, desk_entry])
    assert installed["ok"] is True
    assert stat.S_IMODE(desk_entry.stat().st_mode) == 0o755
    assert stat.S_IMODE(app_entry.stat().st_mode) == 0o644
    rendered = render_desktop_entry(repo)
    assert "/usr/bin/python3 -B" in rendered
    assert "--panel" in rendered
    assert "Actions=OpenDesktop;" in rendered
    assert "[Desktop Action OpenDesktop]" in rendered
    assert f"Exec={repo.resolve() / 'start_ui.sh'} desktop" in rendered
    assert app_entry.read_text(encoding="utf-8") == rendered
    assert desk_entry.read_text(encoding="utf-8") == rendered

    after = check_desktop_entries(repo, targets=[app_entry, desk_entry])
    assert after["ok"] is True


def test_controller_tail_file_handles_missing_and_large_files(tmp_path: Path) -> None:
    missing = tmp_path / "absent.log"
    assert "not created yet" in LauncherController._tail_file(missing)

    log_file = tmp_path / "api.log"
    log_file.write_text("\n".join(f"line {i}" for i in range(50)) + "\n", encoding="utf-8")
    tailed = LauncherController._tail_file(log_file, max_lines=5)
    assert tailed.splitlines() == ["line 45", "line 46", "line 47", "line 48", "line 49"]


def test_parse_prerequisite_blocked_snapshot_renders_clear_banner() -> None:
    snap = parse_prerequisite_blocked_snapshot(
        {
            "schema_version": "bms.python-prerequisites.v1",
            "status": "blocked",
            "errors": [{"code": "identity_mismatch", "message": "Select a new BMS_PYTHON_ROOT"}],
        },
        runtime_mode="dev",
    )
    assert snap.overall_state == "err"
    assert snap.overall_label == "Setup Blocked"
    assert snap.banner is not None
    assert "identity_mismatch" in snap.banner.title
    assert "BMS_PYTHON_ROOT" in snap.banner.body


def test_launcher_icons_are_real_pngs_and_installed_to_hicolor(tmp_path: Path) -> None:
    png_magic = b"\x89PNG\r\n\x1a\n"
    for filename in ("biomodstack_256.png", "biomodstack_tray.png"):
        icon_path = REPO_ROOT / "platform" / "assets" / "icons" / filename
        assert icon_path.is_file(), f"missing {icon_path}"
        assert icon_path.read_bytes().startswith(png_magic), f"{filename} must be genuine PNG data"

    fake_home = tmp_path / "home"
    (fake_home / "Desktop").mkdir(parents=True)
    installed = install_desktop_entries(REPO_ROOT, home=fake_home)
    assert installed["ok"] is True
    assert "Categories=Science;Biology;\n" in render_desktop_entry(REPO_ROOT)
    assert (fake_home / ".local" / "share" / "icons" / "hicolor" / "256x256" / "apps" / "org.biomodstack.launcher.png").is_file()
    assert (fake_home / ".local" / "share" / "icons" / "hicolor" / "256x256" / "apps" / "biomodstack.png").is_file()
    assert (fake_home / ".local" / "share" / "icons" / "hicolor" / "256x256" / "apps" / "org.biomodstack.desktop.png").is_file()
    assert (fake_home / ".local" / "share" / "icons" / "hicolor" / "256x256" / "apps" / "biomodstack-desktop.png").is_file()
    assert (fake_home / ".local" / "share" / "icons" / "hicolor" / "128x128" / "apps" / "org.biomodstack.launcher.png").is_file()
    assert (fake_home / ".local" / "share" / "applications" / "biomodstack-desktop.desktop").is_file()
    assert (fake_home / ".local" / "share" / "applications" / "org.biomodstack.desktop.desktop").is_file()
    desktop_app_entry = (fake_home / ".local" / "share" / "applications" / "biomodstack-desktop.desktop").read_text(encoding="utf-8")
    assert "StartupWMClass=biomodstack-desktop" in desktop_app_entry
    assert "NoDisplay=true" not in desktop_app_entry
    desktop_id_entry = (fake_home / ".local" / "share" / "applications" / "org.biomodstack.desktop.desktop").read_text(encoding="utf-8")
    assert "StartupWMClass=org.biomodstack.desktop" in desktop_id_entry
    assert "NoDisplay=true" in desktop_id_entry

    # Read-only 256x256 dir must fall back cleanly to 128x128 + ~/.local/share/icons/
    ro_home = tmp_path / "ro_home"
    ro_256 = ro_home / ".local" / "share" / "icons" / "hicolor" / "256x256" / "apps"
    ro_256.mkdir(parents=True)
    ro_256.chmod(0o555)
    try:
        ro_installed = install_desktop_entries(REPO_ROOT, home=ro_home)
        assert ro_installed["ok"] is True
        assert (ro_home / ".local" / "share" / "icons" / "hicolor" / "128x128" / "apps" / "org.biomodstack.launcher.png").is_file()
        assert (ro_home / ".local" / "share" / "icons" / "org.biomodstack.launcher.png").is_file()
    finally:
        ro_256.chmod(0o755)


def test_window_tab_specs_have_non_empty_symbolic_icons() -> None:
    from scripts.bms_launcher.window import TAB_SPECS

    assert [tab_id for tab_id, _, _ in TAB_SPECS] == ["overview", "logs", "maintenance"]
    for tab_id, title, icon_name in TAB_SPECS:
        assert title.strip(), f"empty title for {tab_id}"
        assert icon_name.endswith("-symbolic"), f"expected symbolic icon for {tab_id}, got {icon_name!r}"


def test_dev_auto_deploy_status_respects_pause_control(tmp_path: Path, monkeypatch) -> None:
    import json
    import biomodstack_services as services

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(services, "service_is_active", lambda unit, project_root=None: True)
    monkeypatch.setattr(services, "_user_unit_is_enabled", lambda unit, project_root=None: True)

    state_dir = tmp_path / "biomodstack"
    state_dir.mkdir(parents=True)
    control = state_dir / "dev-sync-control.json"

    control.write_text(json.dumps({"deployment_paused": True}), encoding="utf-8")
    paused_status = services._dev_auto_deploy_status(REPO_ROOT)
    assert paused_status["timer_active"] is True
    assert paused_status["paused"] is True
    assert paused_status["active"] is False

    control.write_text(json.dumps({"deployment_paused": False}), encoding="utf-8")
    active_status = services._dev_auto_deploy_status(REPO_ROOT)
    assert active_status["paused"] is False
    assert active_status["active"] is True


def test_controller_desktop_app_available_and_open_desktop_app(tmp_path: Path, monkeypatch) -> None:
    import scripts.bms_launcher.controller as ctrl_mod

    repo = tmp_path / "repo"
    repo.mkdir()
    ctrl = LauncherController(repo)
    try:
        monkeypatch.setattr(ctrl_mod, "desktop_app_status", lambda root: {"available": True})
        assert ctrl.desktop_app_available() is True

        monkeypatch.setattr(ctrl_mod, "desktop_app_status", lambda root: {"available": False})
        assert ctrl.desktop_app_available() is False

        # Healthy snapshot launches directly without calling start
        healthy = parse_runtime_snapshot(_sample_dev_payload())
        started: list[tuple[str, str]] = []
        launched: list[tuple[Path, str | None, str | None]] = []
        monkeypatch.setattr(ctrl, "run_service_action", lambda action, mode: started.append((action, mode)) or (True, "ok"))
        monkeypatch.setattr(
            ctrl_mod,
            "launch_desktop_app",
            lambda root, *, runtime_mode=None, url=None: launched.append((root, runtime_mode, url))
            or {"launched": True, "pid": 7777, "binary_path": "/bin/bms", "runtime_mode": runtime_mode, "shell": "tauri-v2"},
        )

        ok, msg = ctrl.open_desktop_app("dev", healthy)
        assert ok is True
        assert "7777" in msg
        assert started == []
        assert launched == [(repo.resolve(), "dev", "http://127.0.0.1:18082/")]

        # Stopped / missing snapshot starts the lane first, refreshes status, then launches
        launched.clear()
        monkeypatch.setattr(ctrl, "fetch_status", lambda mode: healthy)
        ok, msg = ctrl.open_desktop_app("dev", None)
        assert ok is True
        assert started == [("start", "dev")]
        assert launched == [(repo.resolve(), "dev", "http://127.0.0.1:18082/")]

        # Missing binary returns actionable build hint
        monkeypatch.setattr(
            ctrl_mod,
            "launch_desktop_app",
            lambda *args, **kwargs: (_ for _ in ()).throw(FileNotFoundError("missing")),
        )
        ok, msg = ctrl.open_desktop_app("dev", healthy)
        assert ok is False
        assert msg == "Desktop app not built yet; run ./start_ui.sh desktop-build"

        # Failed lane start aborts before launching desktop binary
        monkeypatch.setattr(ctrl, "run_service_action", lambda action, mode: (False, "systemd failed"))
        ok, msg = ctrl.open_desktop_app("dev", None)
        assert ok is False
        assert msg == "systemd failed"
    finally:
        ctrl.shutdown()


def test_launcher_window_exposes_desktop_app_button_wiring() -> None:
    window_src = (REPO_ROOT / "scripts" / "bms_launcher" / "window.py").read_text(encoding="utf-8")
    assert 'self.btn_open_desktop = Gtk.Button(label="Desktop App")' in window_src
    assert "def _run_open_desktop(self)" in window_src
    assert "self.controller.open_desktop_app(" in window_src
    assert "self.btn_open_desktop" in window_src
    assert "self.desktop_app_row = Adw.ActionRow(" in window_src
    assert 'title="Desktop App (Tauri v2)"' in window_src
    assert 'b_rebuild_desktop = Gtk.Button(label="Rebuild"' in window_src
    assert "def _run_rebuild_desktop(self)" in window_src
    assert "self.controller.rebuild_desktop_app" in window_src
    assert "self.controller.desktop_app_info()" in window_src
    assert "format_desktop_app_ui(desktop_info)" in window_src
    assert "self.desktop_app_row.set_subtitle(" in window_src
    assert "self.btn_open_desktop.set_label(" in window_src
    assert "self.btn_open_desktop.set_tooltip_text(" in window_src


def test_controller_desktop_app_info_and_rebuild_desktop_app(tmp_path: Path, monkeypatch) -> None:
    import subprocess
    import scripts.bms_launcher.controller as ctrl_mod

    repo = tmp_path / "repo"
    repo.mkdir()
    ctrl = LauncherController(repo)
    try:
        expected_info = {
            "available": True,
            "binary_path": "/opt/bms/biomodstack-desktop",
            "build_command": "./start_ui.sh desktop-build",
            "shell": "tauri-v2",
            "stale": True,
            "binary_mtime": 100.0,
            "newest_source_mtime": 200.0,
        }
        monkeypatch.setattr(ctrl_mod, "desktop_app_status", lambda root: expected_info if root == repo.resolve() else {})
        assert ctrl.desktop_app_info() == expected_info

        # Missing start_ui.sh returns clear failure without invoking subprocess
        ok, msg = ctrl.rebuild_desktop_app()
        assert ok is False
        assert "start_ui.sh" in msg

        start_script = repo / "start_ui.sh"
        start_script.write_text("#!/bin/bash\n", encoding="utf-8")

        calls: list[tuple[list[str], dict]] = []

        def fake_run_ok(argv, **kwargs):
            calls.append((list(argv), kwargs))
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout="",
                stderr="   Compiling biomodstack-desktop v0.1.0\n    Finished `release` profile target(s) in 4.2s\n",
            )

        monkeypatch.setattr(ctrl_mod.subprocess, "run", fake_run_ok)
        ok, msg = ctrl.rebuild_desktop_app()
        assert ok is True
        assert "Finished `release` profile target(s) in 4.2s" in msg
        assert len(calls) == 1
        argv, kwargs = calls[0]
        assert argv == ["bash", str(start_script.resolve()), "desktop-build"]
        assert kwargs["cwd"] == str(repo.resolve())
        assert kwargs["timeout"] == 600.0
        assert kwargs["capture_output"] is True
        assert kwargs["text"] is True
        assert kwargs["check"] is False

        # Non-zero build failure surfaces concise last error line
        monkeypatch.setattr(
            ctrl_mod.subprocess,
            "run",
            lambda argv, **kwargs: subprocess.CompletedProcess(
                argv,
                101,
                stdout="",
                stderr="error[E0425]: cannot find value\nerror: could not compile `biomodstack-desktop`\n",
            ),
        )
        ok, msg = ctrl.rebuild_desktop_app()
        assert ok is False
        assert "could not compile" in msg

        # Timeout handled gracefully
        def fake_timeout(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

        monkeypatch.setattr(ctrl_mod.subprocess, "run", fake_timeout)
        ok, msg = ctrl.rebuild_desktop_app()
        assert ok is False
        assert "timed out" in msg.lower()
    finally:
        ctrl.shutdown()


def test_format_desktop_app_ui_states_and_stale_badge() -> None:
    from scripts.bms_launcher.window import format_desktop_app_ui

    sub, label, tip = format_desktop_app_ui({"available": True, "stale": False})
    assert sub == "Ready"
    assert label == "Desktop App"
    assert "native Tauri desktop app" in tip

    sub, label, tip = format_desktop_app_ui({"available": True, "stale": True})
    assert sub == "Rebuild recommended (source newer than binary)"
    assert label == "Desktop App •"
    assert "rebuild" in tip.lower()
    assert "./start_ui.sh desktop-build" in tip

    sub, label, tip = format_desktop_app_ui({"available": False, "stale": False})
    assert sub == "Not built yet"
    assert label == "Desktop App"
    assert "not built" in tip.lower()

    sub, label, tip = format_desktop_app_ui(None)
    assert sub == "Not built yet"
    assert label == "Desktop App"
