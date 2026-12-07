#!/usr/bin/env python3
"""Start BioModStack services or open the lightweight native external launcher."""
from __future__ import annotations

import argparse
import subprocess
import sys
import webbrowser
from collections.abc import Mapping, Sequence
from pathlib import Path

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from biomodstack_runtime_profile import apply_host_selectors  # noqa: E402
from biomodstack_services import (  # noqa: E402
    BROWSER_LAUNCH_SURFACE,
    DESKTOP_LAUNCH_SURFACE,
    NONE_LAUNCH_SURFACE,
    PANEL_LAUNCH_SURFACE,
    SUPPORTED_LAUNCH_SURFACES,
    ServiceManagerError,
    launch_desktop_app,
    load_launch_preferences,
    runtime_descriptor,
    start_all,
)


def resolve_surface_choice(requested: str | None, preferences: Mapping[str, object]) -> str:
    candidate = str(requested or preferences.get("default_surface") or BROWSER_LAUNCH_SURFACE).strip().lower()
    if candidate == "tauri":
        candidate = DESKTOP_LAUNCH_SURFACE
    if candidate not in SUPPORTED_LAUNCH_SURFACES:
        return BROWSER_LAUNCH_SURFACE
    return candidate


def should_open_browser(
    chosen_surface: str,
    requested_surface: str | None,
    preferences: Mapping[str, object],
) -> bool:
    if chosen_surface in {NONE_LAUNCH_SURFACE, PANEL_LAUNCH_SURFACE, DESKTOP_LAUNCH_SURFACE}:
        return False
    if requested_surface == BROWSER_LAUNCH_SURFACE:
        return True
    return bool(preferences.get("auto_open_hosted_web_on_start", True))


def launch_panel_ui(runtime_mode: str | None = None, *, compact: bool = False) -> bool:
    """Open the lightweight GTK4/Libadwaita panel if available; return False to fall back."""
    from scripts.bms_launcher.window import gtk_available, launch_panel

    if not gtk_available():
        return False
    launch_panel(REPO_ROOT, runtime_mode=runtime_mode, compact=compact)
    return True


def launch_ui(
    runtime_mode: str | None = None,
    surface: str | None = None,
    *,
    compact: bool = False,
) -> dict[str, object]:
    apply_host_selectors()
    prefs = load_launch_preferences()
    chosen_surface = resolve_surface_choice(surface, prefs)
    explicit_desktop = (
        surface is not None
        and resolve_surface_choice(surface, {}) == DESKTOP_LAUNCH_SURFACE
    )

    if chosen_surface == PANEL_LAUNCH_SURFACE:
        if launch_panel_ui(runtime_mode=runtime_mode, compact=compact):
            return {"surface": PANEL_LAUNCH_SURFACE, "runtime_mode": runtime_mode or "dev"}
        chosen_surface = BROWSER_LAUNCH_SURFACE

    start_all(runtime_mode=runtime_mode)
    descriptor = runtime_descriptor(runtime_mode=runtime_mode)
    prefs = descriptor["launch_preferences"]

    if chosen_surface == DESKTOP_LAUNCH_SURFACE:
        target_mode = runtime_mode or (
            str(descriptor["runtime_mode"]) if descriptor.get("runtime_mode") else None
        )
        try:
            desktop_result = launch_desktop_app(
                REPO_ROOT,
                runtime_mode=target_mode,
                url=str(descriptor["browser_url"]),
            )
        except FileNotFoundError:
            if explicit_desktop:
                raise
            chosen_surface = BROWSER_LAUNCH_SURFACE
        else:
            return {
                **descriptor,
                "surface": DESKTOP_LAUNCH_SURFACE,
                "desktop_app": desktop_result,
            }

    if should_open_browser(chosen_surface, surface, prefs):
        webbrowser.open_new_tab(str(descriptor["browser_url"]))
    return descriptor


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start BioModStack or open the lightweight external launcher")
    parser.add_argument("--runtime", choices=["dev", "container"], default=None)
    parser.add_argument("--surface", choices=[*SUPPORTED_LAUNCH_SURFACES, "tauri"], default=None)
    parser.add_argument("--panel", action="store_true", help="Open the lightweight GTK4/Adw launcher window")
    parser.add_argument("--desktop", action="store_true", help="Start services and open the native Tauri desktop app")
    parser.add_argument("--compact", action="store_true", help="Open the launcher in compact 375x300 card mode")
    parser.add_argument("--headless", action="store_true", help="Start services and open browser directly without the launcher panel")
    args = parser.parse_args(argv)

    requested_surface = args.surface
    if requested_surface == "tauri":
        requested_surface = DESKTOP_LAUNCH_SURFACE
    if args.desktop:
        requested_surface = DESKTOP_LAUNCH_SURFACE
    elif args.panel:
        requested_surface = PANEL_LAUNCH_SURFACE
    elif args.headless and requested_surface is None:
        requested_surface = BROWSER_LAUNCH_SURFACE

    try:
        launch_ui(runtime_mode=args.runtime, surface=requested_surface, compact=bool(args.compact))
    except (ServiceManagerError, FileNotFoundError, OSError, subprocess.CalledProcessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
