from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
START_UI = REPO_ROOT / "start_ui.sh"


def test_start_ui_sh_forwards_directly_to_manage_desktop_services(tmp_path: Path) -> None:
    fake_home = tmp_path / "fake-home"
    manager = fake_home / "scripts" / "manage_desktop_services.py"
    manager.parent.mkdir(parents=True, exist_ok=True)
    manager.write_text(
        "import json, sys\nprint(json.dumps({'argv': sys.argv[1:]}))\n",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["BMS_HOME"] = str(fake_home)

    result = subprocess.run(
        ["bash", str(START_UI), "start", "--runtime", "container"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )

    assert result.returncode == 0
    assert json.loads(result.stdout) == {"argv": ["start", "--runtime", "container"]}


def test_start_ui_sh_launcher_forwards_panel_flag(tmp_path: Path) -> None:
    fake_home = tmp_path / "fake-home"
    launcher = fake_home / "scripts" / "launch_biomodstack_ui.py"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text(
        "import json, sys\nprint(json.dumps({'argv': sys.argv[1:]}))\n",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["BMS_HOME"] = str(fake_home)

    result = subprocess.run(
        ["bash", str(START_UI), "launcher", "--compact", "--runtime", "dev"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )

    assert result.returncode == 0
    assert json.loads(result.stdout) == {"argv": ["--panel", "--compact", "--runtime", "dev"]}


def test_start_ui_sh_desktop_entry_status_runs_cleanly(tmp_path: Path) -> None:
    env = os.environ.copy()
    env["HOME"] = str(tmp_path)
    (tmp_path / "Desktop").mkdir()

    install = subprocess.run(
        ["bash", str(START_UI), "desktop-entry", "install", "--json"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
    )
    assert install.returncode == 0, install.stderr
    payload = json.loads(install.stdout)
    assert payload["ok"] is True
    assert len(payload["written"]) == 2

    status = subprocess.run(
        ["bash", str(START_UI), "desktop-entry", "status", "--json"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
    )
    assert status.returncode == 0, status.stderr
    assert json.loads(status.stdout)["ok"] is True


def test_start_ui_sh_desktop_and_tauri_aliases_forward_desktop_flag(tmp_path: Path) -> None:
    fake_home = tmp_path / "fake-home"
    launcher = fake_home / "scripts" / "launch_biomodstack_ui.py"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text(
        "import json, sys\nprint(json.dumps({'argv': sys.argv[1:]}))\n",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["BMS_HOME"] = str(fake_home)

    for action, extra in (("desktop", ["--runtime", "dev"]), ("tauri", ["--runtime", "container"])):
        result = subprocess.run(
            ["bash", str(START_UI), action, *extra],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == {"argv": ["--desktop", *extra]}


def test_start_ui_sh_desktop_build_invokes_cargo_release_build(tmp_path: Path) -> None:
    fake_home = tmp_path / "fake-home"
    fake_home.mkdir(parents=True)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(parents=True)
    fake_cargo = fake_bin / "cargo"
    fake_cargo.write_text(
        "#!/usr/bin/env python3\nimport json, sys\nprint(json.dumps({'argv': sys.argv[1:]}))\n",
        encoding="utf-8",
    )
    fake_cargo.chmod(0o755)

    env = os.environ.copy()
    env["BMS_HOME"] = str(fake_home)
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"

    result = subprocess.run(
        ["bash", str(START_UI), "desktop-build", "--locked"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "argv": [
            "build",
            "--release",
            "--manifest-path",
            str(fake_home / "platform" / "desktop-tauri" / "src-tauri" / "Cargo.toml"),
            "--locked",
        ]
    }


def test_start_ui_sh_usage_lists_desktop_commands() -> None:
    result = subprocess.run(
        ["bash", str(START_UI), "not-a-valid-action"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "desktop|tauri|desktop-build" in result.stdout
