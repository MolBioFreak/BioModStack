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
        "tailnet_summary": {"available": True, "selected_environment": "development", "tailnet_origin": "https://host.example.ts.net"},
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

