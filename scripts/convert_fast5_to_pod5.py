#!/usr/bin/env python3
"""Convert legacy ONT FAST5 files to POD5 using the pod5 CLI or Python package.

Portable helper with no machine-local paths: discovers `pod5` via explicit
`--pod5-cmd`, `BMS_POD5_CMD`, PATH (`pod5`), or `python -m pod5`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

SCHEMA = "bms.ngs.fast5-to-pod5.v1"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def discover_fast5_files(source: Path) -> list[Path]:
    source = Path(source)
    if source.is_symlink():
        raise ValueError(f"FAST5 input may not be a symlink: {source}")
    resolved = source.resolve(strict=True)
    if resolved.is_file():
        if resolved.suffix.lower() != ".fast5":
            raise ValueError(f"expected a .fast5 file: {resolved}")
        return [resolved]
    if not resolved.is_dir():
        raise ValueError(f"FAST5 input must be a regular file or directory: {resolved}")
    found: list[Path] = []
    for current, dirs, names in os.walk(resolved, followlinks=False):
        cur = Path(current)
        for d in dirs:
            if (cur / d).is_symlink():
                raise ValueError(f"FAST5 inventory contains symlink directory: {cur / d}")
        for name in names:
            item = cur / name
            if item.is_symlink():
                raise ValueError(f"FAST5 inventory contains symlink: {item}")
            if item.suffix.lower() == ".fast5":
                found.append(item.resolve(strict=True))
    found.sort()
    if not found:
        raise ValueError(f"no .fast5 files found beneath {resolved}")
    return found


def resolve_pod5_command(explicit: Sequence[str] | None = None) -> list[str]:
    if explicit:
        return [str(part) for part in explicit if str(part).strip()]
    env_cmd = os.environ.get("BMS_POD5_CMD", "").strip()
    if env_cmd:
        return shlex.split(env_cmd)
    pod5_bin = shutil.which("pod5")
    if pod5_bin:
        return [pod5_bin]
    # Check whether the current Python interpreter has the pod5 package installed.
    probe = subprocess.run(
        [sys.executable, "-c", "import pod5.tools.main"],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode == 0:
        return [sys.executable, "-m", "pod5.tools.main"]
    raise RuntimeError("pod5 CLI is unavailable on PATH and pod5 Python package is not installed; install pod5 or pass --pod5-cmd")


def convert_fast5_to_pod5(
    source: Path,
    output_dir: Path,
    *,
    pod5_cmd: Sequence[str] | None = None,
    threads: int = 1,
    provenance_path: Path | None = None,
) -> dict[str, Any]:
    fast5_files = discover_fast5_files(source)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    output_pod5 = output_dir / "converted.pod5"
    cmd_prefix = resolve_pod5_command(pod5_cmd)
    command = [
        *cmd_prefix,
        "convert",
        "fast5",
        "--output",
        str(output_pod5),
        "--threads",
        str(max(1, int(threads))),
        "--force-overwrite",
        *[str(item) for item in fast5_files],
    ]
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "pod5 convert fast5 failed").strip()
        raise RuntimeError(f"pod5 convert fast5 failed (exit {completed.returncode}): {detail}")
    if not output_pod5.is_file() or output_pod5.stat().st_size == 0:
        raise RuntimeError(f"pod5 convert fast5 did not produce a non-empty POD5 file: {output_pod5}")
    source_resolved = Path(source).resolve()
    provenance = {
        "schema": SCHEMA,
        "source_root": str(source_resolved),
        "fast5_file_count": len(fast5_files),
        "fast5_files": [
            {
                "name": item.name,
                "relative_path": item.relative_to(source_resolved).as_posix() if source_resolved.is_dir() else item.name,
                "bytes": item.stat().st_size,
                "sha256": sha256_file(item),
            }
            for item in fast5_files
        ],
        "output_pod5": str(output_pod5.resolve()),
        "output_pod5_bytes": output_pod5.stat().st_size,
        "output_pod5_sha256": sha256_file(output_pod5),
        "converter_command": cmd_prefix,
    }
    if provenance_path is not None:
        provenance_path = Path(provenance_path)
        provenance_path.parent.mkdir(parents=True, exist_ok=True)
        provenance_path.write_text(json.dumps(provenance, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return provenance


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Convert ONT FAST5 inputs to POD5 with provenance")
    parser.add_argument("--input", "--input-dir", dest="input", required=True, type=Path, help="FAST5 file or directory")
    parser.add_argument("--output-dir", required=True, type=Path, help="Directory to write converted.pod5")
    parser.add_argument("--threads", type=int, default=1)
    parser.add_argument("--pod5-cmd", nargs="+", default=None)
    parser.add_argument("--provenance", "--manifest", dest="provenance", type=Path, default=None)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        provenance = convert_fast5_to_pod5(
            args.input,
            args.output_dir,
            pod5_cmd=args.pod5_cmd,
            threads=args.threads,
            provenance_path=args.provenance,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"FAST5-to-POD5 conversion failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(provenance, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
