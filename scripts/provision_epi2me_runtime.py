#!/usr/bin/env python3
"""Provision a lock-driven EPI2ME Labs workflow runtime for offline execution."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Iterable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from validate_epi2me_runtime import (  # noqa: E402
    resolve_lock_path,
    resolve_nextflow_home,
    selected_images,
    validate_lock_structure,
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(*args: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        args, cwd=cwd, env=merged_env, text=True, capture_output=True, check=True
    ).stdout.strip()


def source_is_exact(source: Path, expected_commit: str) -> bool:
    if not source.is_dir():
        return False
    try:
        return (
            run("git", "-C", str(source), "rev-parse", "HEAD") == expected_commit
            and run("git", "-C", str(source), "status", "--porcelain", "--untracked-files=all") == ""
        )
    except (OSError, subprocess.SubprocessError):
        return False


def provision_source(lock_path: Path, lock: dict[str, Any]) -> None:
    upstream = lock["upstream"]
    source_cfg = lock["source"]
    destination = resolve_lock_path(lock_path, source_cfg["path"])
    expected_commit = source_cfg["commit"]
    if destination.exists():
        if source_is_exact(destination, expected_commit):
            return
        raise RuntimeError(f"refusing to mutate existing mismatched source: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{destination.name}.provision-", dir=destination.parent))
    try:
        run("git", "clone", "--no-checkout", upstream["repository"], str(temporary))
        run("git", "-C", str(temporary), "switch", "--detach", expected_commit)
        if not source_is_exact(temporary, expected_commit):
            raise RuntimeError("materialized EPI2ME source failed commit/cleanliness check")
        os.rename(temporary, destination)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)


def provision_images(
    lock_path: Path,
    lock: dict[str, Any],
    apptainer: str,
    *,
    include_optional: bool = False,
    optional_labels: Iterable[str] = (),
    image_source_dir: Path | None = None,
) -> None:
    cache_dir = resolve_lock_path(lock_path, lock["containers"]["cache_dir"])
    cache_dir.mkdir(parents=True, exist_ok=True)
    for image in selected_images(lock, include_optional=include_optional, optional_labels=optional_labels):
        destination = cache_dir / image["cache_file"]
        if destination.exists():
            if destination.is_file() and not destination.is_symlink():
                continue
            raise RuntimeError(f"existing image path is not a regular file: {destination}")
        fd, temporary_name = tempfile.mkstemp(prefix=f".{destination.name}.", dir=cache_dir)
        os.close(fd)
        temporary = Path(temporary_name)
        temporary.unlink()
        try:
            if image_source_dir is not None:
                released = image_source_dir / image["cache_file"]
                if not released.is_file() or released.is_symlink():
                    raise RuntimeError(f"released image is missing or unsafe: {released}")
                shutil.copyfile(released, temporary)
            else:
                run(apptainer, "pull", "--disable-cache", str(temporary), image["uri"])
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)


def _fetch(url: str, destination: Path, expected_sha256: str, *, executable: bool = False) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{destination.name}.", dir=destination.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as handle, urllib.request.urlopen(url, timeout=120) as response:
            shutil.copyfileobj(response, handle)
        found = sha256_file(temporary)
        if found != expected_sha256:
            raise RuntimeError(f"{url} has SHA-256 {found}, lock expects {expected_sha256}")
        temporary.chmod(0o755 if executable else 0o644)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def provision_nextflow(lock_path: Path, lock: dict[str, Any]) -> None:
    runtime = lock["nextflow"]
    launcher, framework = runtime.get("launcher"), runtime.get("framework")
    if launcher and not os.environ.get("BMS_NEXTFLOW_EXECUTABLE", "").strip():
        target = resolve_lock_path(lock_path, runtime["executable"])
        if not target.exists():
            _fetch(launcher["url"], target, launcher["sha256"], executable=True)
    if framework:
        version = runtime["version"]
        jar = resolve_nextflow_home() / "framework" / version / f"nextflow-{version}-one.jar"
        if not jar.exists():
            _fetch(framework["url"], jar, framework["sha256"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", required=True, type=Path)
    parser.add_argument("--apptainer", default="apptainer")
    parser.add_argument("--include-optional", action="store_true")
    parser.add_argument("--optional-label", action="append", default=[])
    parser.add_argument("--image-source-dir", type=Path, default=None)
    args = parser.parse_args()
    lock_path = args.lock.resolve()
    lock = validate_lock_structure(lock_path)
    provision_images(
        lock_path,
        lock,
        args.apptainer,
        include_optional=args.include_optional,
        optional_labels=args.optional_label,
        image_source_dir=args.image_source_dir,
    )
    provision_source(lock_path, lock)
    provision_nextflow(lock_path, lock)
    validator = Path(__file__).with_name("validate_epi2me_runtime.py")
    cmd = [sys.executable, str(validator), "--lock", str(lock_path), "--output", "-"]
    if args.include_optional:
        cmd.append("--include-optional")
    for lbl in args.optional_label:
        cmd.extend(["--optional-label", lbl])
    run(*cmd)
    print(f"{lock['slug']} ({lock['upstream']['tag']}) runtime is provisioned and matches the lock")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
