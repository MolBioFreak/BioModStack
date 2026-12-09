#!/usr/bin/env python3
"""Finalize observed BioEmu2 coordinates and physicality metadata into canonical manifests."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

def _bootstrap_repo_imports() -> None:
    import types

    here = Path(__file__).resolve()
    candidates = [here.parent, here.parents[1] / "platform" / "api"]
    env_code_root = os.environ.get("BMS_CODE_ROOT")
    if env_code_root:
        candidates.insert(0, Path(env_code_root) / "platform" / "api")
    for cand in candidates:
        cm_dir = cand / "services" / "conformational_mapping"
        if (cm_dir / "bioemu2.py").is_file():
            if str(cand) not in sys.path:
                sys.path.insert(0, str(cand))
            if "services" not in sys.modules:
                svc_pkg = types.ModuleType("services")
                svc_pkg.__path__ = [str(cand / "services")]
                sys.modules["services"] = svc_pkg
            if "services.conformational_mapping" not in sys.modules:
                cm_pkg = types.ModuleType("services.conformational_mapping")
                cm_pkg.__path__ = [str(cm_dir)]
                sys.modules["services.conformational_mapping"] = cm_pkg
            return


_bootstrap_repo_imports()

from services.conformational_mapping.bioemu2 import (  # noqa: E402
    BioEmu2MappingError,
    finalize_bioemu2_ensemble,
)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--snapshots", type=Path, required=True)
    parser.add_argument("--native-root", type=Path, required=True)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        request = json.loads(args.request.read_text(encoding="utf-8"))
        snapshots = json.loads(args.snapshots.read_text(encoding="utf-8"))
        runtime = json.loads(args.runtime.read_text(encoding="utf-8"))
        finalize_bioemu2_ensemble(request, snapshots, args.native_root, args.out, runtime)
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError, BioEmu2MappingError) as exc:
        parser.exit(2, f"BioEmu2 CM finalization failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
