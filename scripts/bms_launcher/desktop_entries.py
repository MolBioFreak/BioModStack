"""Deterministic FreeDesktop `.desktop` shortcut installer & verifier for BioModStack."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

APP_ID = "org.biomodstack.launcher"
DESKTOP_APP_ID = "org.biomodstack.desktop"
DESKTOP_APP_BINARY = "biomodstack-desktop"
DESKTOP_FILENAME = "biomodstack.desktop"
DESKTOP_APP_FILENAME = "biomodstack-desktop.desktop"
DESKTOP_APP_ID_FILENAME = f"{DESKTOP_APP_ID}.desktop"
ICON_THEME_NAMES = (APP_ID, "biomodstack", DESKTOP_APP_ID, DESKTOP_APP_BINARY)
STALE_PATH_MARKERS = (
    "biomodstack_panel.py",
    "cachyos-bootstrap",
    "dev-python-uv-",
    "start_ui_electron.sh",
)


def repo_root_from_module() -> Path:
    return Path(__file__).resolve().parents[2]


def render_desktop_entry(project_root: Path, *, compact: bool = False) -> str:
    root = project_root.resolve()
    launcher = root / "scripts" / "launch_biomodstack_ui.py"
    start_ui = root / "start_ui.sh"
    icon = root / "platform" / "assets" / "icons" / "biomodstack_256.png"
    extra = " --compact" if compact else ""
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=BioModStack\n"
        "Comment=BioModStack Lightweight Launcher & Runtime Control\n"
        f"Exec=/usr/bin/python3 -B {launcher} --panel{extra}\n"
        f"Icon={icon}\n"
        "Terminal=false\n"
        "Categories=Science;Biology;\n"
        "Keywords=protein;biology;science;biomodstack;design;launcher;\n"
        f"StartupWMClass={APP_ID}\n"
        "StartupNotify=true\n"
        f"Path={root}\n"
        "Actions=OpenDesktop;\n"
        "\n"
        "[Desktop Action OpenDesktop]\n"
        "Name=Open BioModStack Desktop App\n"
        f"Exec={start_ui} desktop\n"
    )


def render_desktop_app_entry(
    project_root: Path,
    *,
    wm_class: str = DESKTOP_APP_BINARY,
    no_display: bool = False,
) -> str:
    """Render FreeDesktop entry matching the Tauri v2 desktop window on Wayland/COSMIC."""
    root = project_root.resolve()
    start_ui = root / "start_ui.sh"
    icon = root / "platform" / "assets" / "icons" / "biomodstack_256.png"
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=BioModStack Desktop",
        "Comment=BioModStack Native Desktop Application (Tauri v2)",
        f"Exec={start_ui} desktop",
        f"Icon={icon}",
        "Terminal=false",
        "Categories=Science;Biology;",
        "Keywords=protein;biology;science;biomodstack;design;desktop;",
        f"StartupWMClass={wm_class}",
        "StartupNotify=true",
        f"Path={root}",
    ]
    if no_display:
        lines.append("NoDisplay=true")
    return "\n".join(lines) + "\n"


def default_shortcut_targets(home: Path | None = None) -> list[Path]:
    base = (home or Path.home()).expanduser().resolve()
    targets = [base / ".local" / "share" / "applications" / DESKTOP_FILENAME]
    desktop_dir = base / "Desktop"
    if desktop_dir.is_dir():
        targets.append(desktop_dir / DESKTOP_FILENAME)
    return targets


def _atomic_write_bytes(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _atomic_write(path: Path, content: str, mode: int) -> None:
    _atomic_write_bytes(path, content.encode("utf-8"), mode)


def install_theme_icons(project_root: Path, *, home: Path | None = None) -> list[str]:
    """Install genuine PNGs into writable user icon-theme paths for Wayland/COSMIC."""
    icons_root = project_root.resolve() / "platform" / "assets" / "icons"
    src_256 = icons_root / "biomodstack_256.png"
    src_128 = icons_root / "biomodstack_tray.png"
    if not src_256.is_file():
        return []
    raw_256 = src_256.read_bytes()
    raw_128 = src_128.read_bytes() if src_128.is_file() else raw_256
    base = (home or Path.home()).expanduser().resolve()
    user_icons = base / ".local" / "share" / "icons"
    hicolor_dir = user_icons / "hicolor"
    installed: list[str] = []

    def _try_write_set(target_dir: Path, data: bytes) -> bool:
        wrote_any = False
        for name in ICON_THEME_NAMES:
            dest = target_dir / f"{name}.png"
            try:
                _atomic_write_bytes(dest, data, 0o644)
                installed.append(str(dest))
                wrote_any = True
            except OSError:
                continue
        return wrote_any

    wrote_256 = _try_write_set(hicolor_dir / "256x256" / "apps", raw_256)
    _try_write_set(hicolor_dir / "128x128" / "apps", raw_128)
    if not wrote_256:
        _try_write_set(user_icons, raw_256)

    cache_tool = shutil.which("gtk-update-icon-cache")
    if cache_tool and hicolor_dir.is_dir():
        try:
            subprocess.run(
                [cache_tool, "-f", "-t", str(hicolor_dir)],
                check=False,
                capture_output=True,
                timeout=5.0,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    return installed


def check_desktop_entries(
    project_root: Path,
    *,
    targets: Sequence[Path] | None = None,
    compact: bool = False,
) -> dict[str, object]:
    expected = render_desktop_entry(project_root, compact=compact)
    resolved_targets = list(targets) if targets is not None else default_shortcut_targets()
    entries: list[dict[str, object]] = []
    all_ok = True
    for target in resolved_targets:
        if not target.exists():
            all_ok = False
            entries.append({"path": str(target), "ok": False, "status": "missing", "issues": ["file missing"]})
            continue
        try:
            text = target.read_text(encoding="utf-8")
        except OSError as exc:
            all_ok = False
            entries.append({"path": str(target), "ok": False, "status": "unreadable", "issues": [str(exc)]})
            continue
        issues = [f"stale marker: {marker}" for marker in STALE_PATH_MARKERS if marker in text]
        exact = text == expected
        if not exact and not issues:
            issues.append("differs from canonical desktop entry")
        ok = exact and not issues
        if not ok:
            all_ok = False
        entries.append({"path": str(target), "ok": ok, "status": "ok" if ok else "drift", "issues": issues})
    return {"ok": all_ok, "project_root": str(project_root.resolve()), "entries": entries}


def install_desktop_entries(
    project_root: Path,
    *,
    targets: Sequence[Path] | None = None,
    compact: bool = False,
    home: Path | None = None,
) -> dict[str, object]:
    content = render_desktop_entry(project_root, compact=compact)
    resolved_targets = list(targets) if targets is not None else default_shortcut_targets(home=home)
    written: list[str] = []
    for target in resolved_targets:
        mode = 0o755 if target.parent.name == "Desktop" else 0o644
        _atomic_write(target, content, mode)
        written.append(str(target))
    icons_written: list[str] = []
    if targets is None or home is not None:
        base = (home or Path.home()).expanduser().resolve()
        apps_dir = base / ".local" / "share" / "applications"
        # Install companion Tauri desktop entries so Wayland/COSMIC docks match both
        # binary name (biomodstack-desktop) and reverse-DNS identifier (org.biomodstack.desktop)
        # to the real BioModStack icon instead of falling back to a generic gear icon.
        desktop_app_entries = (
            (apps_dir / DESKTOP_APP_FILENAME, render_desktop_app_entry(project_root, wm_class=DESKTOP_APP_BINARY, no_display=False)),
            (apps_dir / DESKTOP_APP_ID_FILENAME, render_desktop_app_entry(project_root, wm_class=DESKTOP_APP_ID, no_display=True)),
        )
        for entry_path, entry_content in desktop_app_entries:
            _atomic_write(entry_path, entry_content, 0o644)
            written.append(str(entry_path))
        icons_written = install_theme_icons(project_root, home=home)
        db_tool = shutil.which("update-desktop-database")
        if db_tool and apps_dir.is_dir():
            try:
                subprocess.run(
                    [db_tool, str(apps_dir)],
                    check=False,
                    capture_output=True,
                    timeout=5.0,
                )
            except (OSError, subprocess.SubprocessError):
                pass
    status = check_desktop_entries(project_root, targets=resolved_targets, compact=compact)
    return {**status, "written": written, "icons_written": icons_written}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install or verify BioModStack .desktop shortcuts")
    parser.add_argument("action", choices=["install", "repair", "status"], default="status", nargs="?")
    parser.add_argument("--project-root", type=Path, default=repo_root_from_module())
    parser.add_argument("--compact", action="store_true", help="Launch in compact 375x300 card mode")
    parser.add_argument("--json", action="store_true", dest="json_output")
    args = parser.parse_args(argv)

    if args.action in {"install", "repair"}:
        report = install_desktop_entries(args.project_root, compact=bool(args.compact))
    else:
        report = check_desktop_entries(args.project_root, compact=bool(args.compact))

    if args.json_output:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        for entry in report["entries"]:
            state = "OK" if entry["ok"] else f"NEEDS REPAIR ({', '.join(entry['issues'])})"
            print(f"{entry['path']}: {state}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
