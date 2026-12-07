"""CLI entrypoint for `python3 -B -m scripts.bms_launcher`."""
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.bms_launcher.window import gtk_available, launch_panel  # noqa: E402


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BioModStack Lightweight External Launcher")
    parser.add_argument("--runtime", choices=["dev", "container"], default=None)
    parser.add_argument("--compact", action="store_true", help="Open in compact 375x300 card mode")
    args = parser.parse_args(argv)

    if not gtk_available():
        print("GTK4/Libadwaita not available; falling back to headless browser launcher.", file=sys.stderr)
        from scripts.launch_biomodstack_ui import launch_ui

        launch_ui(runtime_mode=args.runtime, surface="browser")
        return 0
    return launch_panel(REPO_ROOT, runtime_mode=args.runtime, compact=bool(args.compact))


if __name__ == "__main__":
    raise SystemExit(main())

