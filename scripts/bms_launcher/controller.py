"""Non-blocking background controller for the lightweight BioModStack launcher.

All subprocess and filesystem operations run on a single serialized worker thread
so the GTK4 main loop never blocks.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from .desktop_entries import check_desktop_entries, install_desktop_entries
from .state import (
    LauncherSnapshot,
    LogEntry,
    parse_prerequisite_blocked_snapshot,
    parse_runtime_snapshot,
    summarize_tools_status,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from biomodstack_services import (  # noqa: E402
    desktop_app_status,
    launch_desktop_app,
)


def _config_dir() -> Path:
    base = Path(os.getenv("XDG_CONFIG_HOME", str(Path.home() / ".config"))).expanduser().resolve()
    return base / "biomodstack"


def _prefs_path() -> Path:
    return _config_dir() / "launcher_prefs.json"


class LauncherController:
    """Thin subprocess bridge to canonical BioModStack CLI scripts."""

    def __init__(self, project_root: Path) -> None:
        self.project_root = project_root.resolve()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bms-launcher")
        self._manager_script = self.project_root / "scripts" / "manage_desktop_services.py"
        self._tools_script = self.project_root / "biomodstack_tools.py"
        self._backup_script = self.project_root / "scripts" / "bms_backup.py"

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    def submit(
        self,
        fn: Callable[[], Any],
        on_done: Callable[[Any, Exception | None], None],
    ) -> None:
        def _runner() -> None:
            try:
                result = fn()
            except Exception as exc:
                on_done(None, exc)
            else:
                on_done(result, None)

        self._executor.submit(_runner)

    def _run_python_script(
        self,
        script: Path,
        args: list[str],
        *,
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(script), *args],
            cwd=str(self.project_root),
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )

    def fetch_status(self, runtime_mode: str) -> LauncherSnapshot:
        completed = self._run_python_script(
            self._manager_script,
            ["status", "--runtime", runtime_mode, "--json"],
            timeout=15.0,
        )
        raw_out = (completed.stdout or "").strip()
        if completed.returncode != 0:
            if raw_out.startswith("{"):
                try:
                    blocked = json.loads(raw_out)
                except json.JSONDecodeError:
                    blocked = None
                if isinstance(blocked, dict) and blocked.get("status") == "blocked":
                    return parse_prerequisite_blocked_snapshot(blocked, runtime_mode=runtime_mode)
            detail = (completed.stderr or raw_out or f"exit {completed.returncode}").strip()
            raise RuntimeError(f"Status probe failed: {detail}")
        payload = json.loads(raw_out)
        if not isinstance(payload, dict):
            raise RuntimeError("Status probe returned invalid JSON payload")
        return parse_runtime_snapshot(payload)

    def run_service_action(self, action: str, runtime_mode: str) -> tuple[bool, str]:
        timeout = 185.0 if action in {"start", "restart", "restart-api"} else 45.0
        completed = self._run_python_script(
            self._manager_script,
            [action, "--runtime", runtime_mode],
            timeout=timeout,
        )
        output = (completed.stderr if completed.returncode != 0 else completed.stdout).strip()
        first_line = output.splitlines()[0] if output else f"{action} finished (exit {completed.returncode})"
        return completed.returncode == 0, first_line

    def open_web_ui(self, runtime_mode: str, snapshot: LauncherSnapshot | None) -> tuple[bool, str]:
        current = snapshot
        if current is None or current.overall_state != "ok":
            ok, msg = self.run_service_action("start", runtime_mode)
            if not ok:
                return False, msg
            current = self.fetch_status(runtime_mode)
        url = current.browser_url or ("http://127.0.0.1:18082/" if runtime_mode == "dev" else "http://127.0.0.1:18080/bms/")
        self.open_url(url)
        return True, f"Opened {url}"

    def desktop_app_info(self) -> dict[str, object]:
        return desktop_app_status(self.project_root)

    def desktop_app_available(self) -> bool:
        return bool(self.desktop_app_info().get("available"))

    def rebuild_desktop_app(self) -> tuple[bool, str]:
        start_script = self.project_root / "start_ui.sh"
        if not start_script.is_file():
            return False, "start_ui.sh is missing"
        try:
            completed = subprocess.run(
                ["bash", str(start_script), "desktop-build"],
                cwd=str(self.project_root),
                capture_output=True,
                text=True,
                check=False,
                timeout=600.0,
            )
        except subprocess.TimeoutExpired:
            return False, "Desktop app rebuild timed out after 600s"
        except OSError as exc:
            return False, f"Desktop app rebuild failed: {exc}"
        if completed.returncode == 0:
            text = (completed.stdout or completed.stderr or "").strip()
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            summary = lines[-1] if lines else "Desktop app rebuilt"
        else:
            text = (completed.stderr or completed.stdout or "").strip()
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            summary = lines[-1] if lines else f"Desktop app rebuild failed (exit {completed.returncode})"
        if len(summary) > 160:
            summary = summary[:157] + "..."
        return completed.returncode == 0, summary

    def open_desktop_app(self, runtime_mode: str, snapshot: LauncherSnapshot | None) -> tuple[bool, str]:
        current = snapshot
        if current is None or current.overall_state != "ok":
            ok, msg = self.run_service_action("start", runtime_mode)
            if not ok:
                return False, msg
            current = self.fetch_status(runtime_mode)
        url = current.browser_url or (
            "http://127.0.0.1:18082/" if runtime_mode == "dev" else "http://127.0.0.1:18080/bms/"
        )
        try:
            result = launch_desktop_app(
                self.project_root,
                runtime_mode=runtime_mode,
                url=url,
            )
        except FileNotFoundError:
            return False, "Desktop app not built yet; run ./start_ui.sh desktop-build"
        except OSError as exc:
            return False, f"Failed to launch Desktop App: {exc}"
        pid = result.get("pid")
        return True, f"Launched Desktop App (pid {pid}) → {url}" if pid else f"Launched Desktop App → {url}"

    def read_log_tail(self, entry: LogEntry, *, max_lines: int = 160) -> str:
        if entry.path.startswith("docker:"):
            container = entry.path.removeprefix("docker:")
            try:
                completed = subprocess.run(
                    ["docker", "logs", "--tail", str(max_lines), container],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=5.0,
                )
                if completed.returncode == 0:
                    return (completed.stdout + completed.stderr).strip() or "(log is empty)"
            except (OSError, subprocess.SubprocessError):
                pass
            if entry.fallback_path:
                return self._tail_file(Path(entry.fallback_path), max_lines=max_lines)
            return f"Container log unavailable for {container}"
        return self._tail_file(Path(entry.path), max_lines=max_lines)

    @staticmethod
    def _tail_file(path: Path, *, max_lines: int = 160) -> str:
        if not path.is_file():
            return f"(Log file not created yet: {path})"
        try:
            with path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                read_bytes = min(size, 65536)
                handle.seek(max(0, size - read_bytes))
                chunk = handle.read().decode("utf-8", errors="replace")
        except OSError as exc:
            return f"(Unable to read {path}: {exc})"
        lines = chunk.splitlines()
        return "\n".join(lines[-max_lines:]) if lines else "(log is empty)"

    def fetch_tools_summary(self) -> str:
        if not self._tools_script.is_file():
            return "biomodstack_tools.py not found"
        try:
            completed = self._run_python_script(self._tools_script, ["list", "--json"], timeout=8.0)
            if completed.returncode == 0 and completed.stdout.strip():
                return summarize_tools_status(json.loads(completed.stdout))
        except Exception:
            pass
        return "Managed via ./start_ui.sh tools"

    def run_backup(self, action: str) -> tuple[bool, str]:
        if not self._backup_script.is_file():
            return False, "scripts/bms_backup.py is missing"
        if action not in {"backup", "verify"}:
            return False, f"Unsupported backup action: {action}"
        completed = self._run_python_script(self._backup_script, [action], timeout=180.0)
        text = (completed.stdout or completed.stderr or "").strip()
        summary = text.splitlines()[-1] if text else f"Backup {action} exit {completed.returncode}"
        return completed.returncode == 0, summary

    def toggle_user_unit(self, unit: str, enable: bool) -> tuple[bool, str]:
        verb = "enable" if enable else "disable"
        completed = subprocess.run(
            ["systemctl", "--user", verb, "--now", unit],
            capture_output=True,
            text=True,
            check=False,
            timeout=15.0,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or f"exit {completed.returncode}").strip()
            return False, detail
        return True, f"{unit}: {'enabled' if enable else 'paused'}"

    def set_dev_auto_deploy(self, enable: bool) -> tuple[bool, str]:
        installed_sync = Path.home() / ".local" / "libexec" / "biomodstack" / "biomodstack_dev_sync.py"
        repo_sync = self.project_root / "scripts" / "biomodstack_dev_sync.py"
        sync_script = installed_sync if installed_sync.is_file() else repo_sync
        if not sync_script.is_file():
            return self.toggle_user_unit("biomodstack-dev-sync.timer", enable)
        if enable and not self.is_user_unit_enabled("biomodstack-dev-sync.timer"):
            self.toggle_user_unit("biomodstack-dev-sync.timer", True)
        flag = "--resume-deploy" if enable else "--pause-deploy"
        completed = self._run_python_script(sync_script, [flag], timeout=20.0)
        text = (completed.stdout or completed.stderr or "").strip()
        summary = text.splitlines()[-1] if text else f"Dev auto-deploy {'resumed' if enable else 'paused'}"
        return completed.returncode == 0, summary

    def is_user_unit_enabled(self, unit: str) -> bool:
        try:
            completed = subprocess.run(
                ["systemctl", "--user", "is-enabled", unit],
                capture_output=True,
                text=True,
                check=False,
                timeout=3.0,
            )
            return completed.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def shortcuts_status(self) -> dict[str, object]:
        return check_desktop_entries(self.project_root)

    def repair_shortcuts(self) -> tuple[bool, str]:
        report = install_desktop_entries(self.project_root)
        count = len(report.get("written", []))
        return bool(report["ok"]), f"Synced {count} desktop shortcut(s)"

    @staticmethod
    def open_url(url: str) -> None:
        if not url:
            return
        try:
            webbrowser.open_new_tab(url)
        except Exception:
            subprocess.Popen(["xdg-open", url], start_new_session=True)

    @staticmethod
    def open_path(path: str) -> None:
        if not path:
            return
        target = Path(path).expanduser()
        if target.exists():
            subprocess.Popen(["xdg-open", str(target)], start_new_session=True)

    def open_tools_terminal(self) -> tuple[bool, str]:
        cmd = f"cd '{self.project_root}' && ./start_ui.sh tools list; exec bash"
        for term, argv in (
            ("cosmic-term", ["cosmic-term", "--", "bash", "-lc", cmd]),
            ("kitty", ["kitty", "bash", "-lc", cmd]),
            ("alacritty", ["alacritty", "-e", "bash", "-lc", cmd]),
            ("gnome-terminal", ["gnome-terminal", "--", "bash", "-lc", cmd]),
            ("konsole", ["konsole", "-e", "bash", "-lc", cmd]),
            ("xterm", ["xterm", "-e", "bash", "-lc", cmd]),
        ):
            if shutil.which(term):
                subprocess.Popen(argv, start_new_session=True)
                return True, f"Opened tools CLI in {term}"
        return False, "No terminal emulator found; run ./start_ui.sh tools list"

    def notify(self, title: str, message: str) -> None:
        prefs = self.load_prefs()
        if not prefs.get("notifications", True):
            return
        if not shutil.which("notify-send"):
            return
        icon = self.project_root / "platform" / "assets" / "icons" / "biomodstack_256.png"
        try:
            subprocess.run(
                [
                    "notify-send",
                    "-i",
                    str(icon) if icon.is_file() else "applications-science",
                    f"BioModStack: {title}",
                    message,
                ],
                check=False,
                capture_output=True,
                timeout=3.0,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    @staticmethod
    def load_prefs() -> dict[str, Any]:
        path = _prefs_path()
        defaults: dict[str, Any] = {"notifications": True, "default_lane": "dev"}
        if not path.is_file():
            return defaults
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return defaults
        if not isinstance(raw, dict):
            return defaults
        return {**defaults, **raw}

    @staticmethod
    def save_prefs(updates: dict[str, Any]) -> dict[str, Any]:
        merged = {**LauncherController.load_prefs(), **updates}
        path = _prefs_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(merged, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return merged
