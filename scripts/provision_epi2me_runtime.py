#!/usr/bin/env python3
"""Provision or uninstall a lock-driven EPI2ME Labs workflow runtime using the shared NGS cache."""

from __future__ import annotations

import argparse
import errno
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from validate_epi2me_runtime import (  # noqa: E402
    _submodules_initialized,
    resolve_java17_env,
    resolve_lock_path,
    resolve_nextflow_home,
    selected_images,
    validate_lock_structure,
)

SHARED_CACHE_SCHEMA = "bms.ngs.shared_cache.v1"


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
    res = subprocess.run(
        args, cwd=cwd, env=merged_env, text=True, capture_output=True, check=False
    )
    if res.returncode != 0:
        if res.stdout:
            sys.stderr.write(res.stdout[-4000:])
        if res.stderr:
            sys.stderr.write(res.stderr[-4000:])
        raise subprocess.CalledProcessError(res.returncode, args, output=res.stdout, stderr=res.stderr)
    return res.stdout.strip()


def resolve_shared_cache_dir(lock_path: Path) -> Path:
    explicit = os.environ.get("BMS_NGS_SHARED_CACHE", "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()
    return resolve_lock_path(lock_path, "${BMS_CONTAINER_DIR}/ngs/shared_cache")


def owner_key(lock: dict[str, Any]) -> str:
    return f"epi2me:{lock['slug']}:{lock['upstream']['tag']}"


@contextmanager
def _shared_cache_refs_lock(shared_cache: Path) -> Iterator[Path]:
    shared_cache.mkdir(parents=True, exist_ok=True)
    lock_file = shared_cache / ".refs.lock"
    with open(lock_file, "a+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield shared_cache / "refs.json"
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _load_refs(refs_path: Path) -> dict[str, Any]:
    try:
        data = json.loads(refs_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("images"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"schema": SHARED_CACHE_SCHEMA, "images": {}}


def _save_refs(refs_path: Path, data: dict[str, Any]) -> None:
    refs_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = refs_path.with_name(f".{refs_path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, refs_path)


def _link_or_copy(src: Path, dst: Path) -> None:
    """Place a regular (non-symlink) hardlink to src at dst; fall back to atomic copy on EXDEV."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() or dst.is_symlink():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError as exc:
        if exc.errno not in (errno.EXDEV, errno.EPERM, errno.EACCES, errno.ENOTSUP):
            raise
        fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", dir=dst.parent)
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            shutil.copyfile(src, tmp)
            os.replace(tmp, dst)
        finally:
            tmp.unlink(missing_ok=True)


def source_is_exact(source: Path, expected_commit: str) -> bool:
    if not source.is_dir():
        return False
    try:
        return (
            run("git", "-C", str(source), "rev-parse", "HEAD") == expected_commit
            and run("git", "-C", str(source), "status", "--porcelain", "--untracked-files=all") == ""
            and _submodules_initialized(source)
        )
    except (OSError, subprocess.SubprocessError):
        return False


def provision_source(lock_path: Path, lock: dict[str, Any], *, replace: bool = False) -> None:
    upstream = lock["upstream"]
    source_cfg = lock["source"]
    destination = resolve_lock_path(lock_path, source_cfg["path"])
    expected_commit = source_cfg["commit"]
    if destination.exists():
        if not replace and source_is_exact(destination, expected_commit):
            return
        if not replace and (destination / '.gitmodules').is_file():
            try:
                if run("git", "-C", str(destination), "rev-parse", "HEAD") == expected_commit and run("git", "-C", str(destination), "status", "--porcelain", "--untracked-files=all") == "":
                    run("git", "-C", str(destination), "submodule", "update", "--init", "--recursive", "--depth", "1")
                    if source_is_exact(destination, expected_commit):
                        return
            except (OSError, subprocess.SubprocessError):
                pass
        if not replace:
            raise RuntimeError(f"refusing to mutate existing mismatched source: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{destination.name}.provision-", dir=destination.parent))
    try:
        run("git", "clone", "--no-checkout", upstream["repository"], str(temporary))
        run("git", "-C", str(temporary), "switch", "--detach", expected_commit)
        if (temporary / ".gitmodules").is_file():
            run("git", "-C", str(temporary), "submodule", "update", "--init", "--recursive", "--depth", "1")
        if not source_is_exact(temporary, expected_commit):
            raise RuntimeError("materialized EPI2ME source failed commit/cleanliness check")
        if replace and destination.exists():
            shutil.rmtree(destination)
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
    replace: bool = False,
) -> None:
    cache_dir = resolve_lock_path(lock_path, lock["containers"]["cache_dir"])
    shared_cache = resolve_shared_cache_dir(lock_path)
    cache_dir.mkdir(parents=True, exist_ok=True)
    shared_cache.mkdir(parents=True, exist_ok=True)
    owner = owner_key(lock)
    for image in selected_images(lock, include_optional=include_optional, optional_labels=optional_labels):
        cache_file = image["cache_file"]
        destination = cache_dir / cache_file
        shared_path = shared_cache / cache_file
        if destination.is_symlink():
            raise RuntimeError(f"existing image path is not a regular file: {destination}")
        with _shared_cache_refs_lock(shared_cache) as refs_path:
            refs = _load_refs(refs_path)
            if destination.is_file() and not replace:
                if not shared_path.exists():
                    _link_or_copy(destination, shared_path)
            else:
                if not shared_path.is_file() or replace:
                    fd, temporary_name = tempfile.mkstemp(prefix=f".{cache_file}.", dir=shared_cache)
                    os.close(fd)
                    temporary = Path(temporary_name)
                    temporary.unlink()
                    try:
                        if image_source_dir is not None:
                            released = image_source_dir / cache_file
                            if not released.is_file() or released.is_symlink():
                                raise RuntimeError(f"released image is missing or unsafe: {released}")
                            shutil.copyfile(released, temporary)
                        else:
                            run(apptainer, "pull", "--disable-cache", str(temporary), image["uri"])
                        os.replace(temporary, shared_path)
                    finally:
                        temporary.unlink(missing_ok=True)
                _link_or_copy(shared_path, destination)
            entry = refs["images"].setdefault(cache_file, {"uri": image.get("uri", ""), "owners": []})
            entry["owners"] = sorted(set(entry.get("owners", [])) | {owner})
            if image.get("uri"):
                entry["uri"] = image["uri"]
            _save_refs(refs_path, refs)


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


def _prune_empty_parents(path: Path, *, stop_at: Path) -> None:
    cur = path
    stop = stop_at.resolve()
    while cur.exists() and cur.is_dir():
        try:
            if cur.resolve() == stop or not cur.resolve().is_relative_to(stop):
                break
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


def uninstall_runtime(lock_path: Path, lock: dict[str, Any], *, purge_cache: bool = False) -> dict[str, Any]:
    """Remove EPI2ME workflow checkout and image links; GC unreferenced shared_cache objects."""
    cache_dir = resolve_lock_path(lock_path, lock["containers"]["cache_dir"])
    shared_cache = resolve_shared_cache_dir(lock_path)
    source_dir = resolve_lock_path(lock_path, lock["source"]["path"])
    container_root = resolve_lock_path(lock_path, "${BMS_CONTAINER_DIR}")
    owner = owner_key(lock)

    removed_files: list[str] = []
    removed_shared: list[str] = []
    kept_shared: list[str] = []

    if shared_cache.exists():
        with _shared_cache_refs_lock(shared_cache) as refs_path:
            refs = _load_refs(refs_path)
            for image in lock["containers"]["images"]:
                cache_file = image["cache_file"]
                dest = cache_dir / cache_file
                if dest.exists() or dest.is_symlink():
                    dest.unlink()
                    removed_files.append(str(dest))
                entry = refs["images"].get(cache_file)
                remaining: list[str] = []
                if isinstance(entry, dict):
                    remaining = [o for o in entry.get("owners", []) if o != owner]
                shared_path = shared_cache / cache_file
                if not remaining:
                    refs["images"].pop(cache_file, None)
                    if shared_path.exists():
                        try:
                            nlink = shared_path.stat().st_nlink
                        except OSError:
                            nlink = 1
                        if nlink <= 1 or purge_cache:
                            shared_path.unlink(missing_ok=True)
                            removed_shared.append(str(shared_path))
                        else:
                            kept_shared.append(str(shared_path))
                else:
                    entry["owners"] = remaining
                    kept_shared.append(str(shared_path))
            _save_refs(refs_path, refs)
    else:
        for image in lock["containers"]["images"]:
            dest = cache_dir / image["cache_file"]
            if dest.exists() or dest.is_symlink():
                dest.unlink()
                removed_files.append(str(dest))

    if source_dir.exists():
        shutil.rmtree(source_dir)
        removed_files.append(str(source_dir))

    _prune_empty_parents(cache_dir, stop_at=container_root)
    return {
        "owner": owner,
        "removed": removed_files,
        "removed_shared_cache": removed_shared,
        "kept_shared_cache": kept_shared,
        "shared_cache_dir": str(shared_cache),
    }


def smoke_runtime(
    lock_path: Path,
    lock: dict[str, Any],
    apptainer: str,
    *,
    include_optional: bool = False,
    optional_labels: Iterable[str] = (),
) -> dict[str, Any]:
    """Run a real offline container exec smoke check on every selected workflow image."""
    cache_dir = resolve_lock_path(lock_path, lock["containers"]["cache_dir"])
    checked: list[str] = []
    for image in selected_images(lock, include_optional=include_optional, optional_labels=optional_labels):
        img_path = cache_dir / image["cache_file"]
        if not img_path.is_file() or img_path.is_symlink():
            raise RuntimeError(f"missing EPI2ME image for smoke check: {img_path}")
        run(apptainer, "exec", str(img_path), "/bin/sh", "-c", "true")
        checked.append(image["cache_file"])
    return {"checked": checked, "cache_dir": str(cache_dir)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", required=True, type=Path)
    parser.add_argument("--apptainer", default="apptainer")
    parser.add_argument("--include-optional", action="store_true")
    parser.add_argument("--optional-label", action="append", default=[])
    parser.add_argument("--image-source-dir", type=Path, default=None)
    parser.add_argument("--replace", action="store_true", help="Rebuild/re-pull existing images and workflow checkout")
    parser.add_argument("--uninstall", action="store_true", help="Remove workflow checkout, links, and unreferenced shared_cache images")
    parser.add_argument("--purge-cache", action="store_true", help="With --uninstall, force-remove unowned shared_cache objects")
    parser.add_argument("--smoke", action="store_true", help="Run offline container smoke check on provisioned images")
    parser.add_argument("--json", action="store_true", dest="json_output")
    args = parser.parse_args()
    lock_path = args.lock.resolve()
    lock = validate_lock_structure(lock_path)

    if args.uninstall:
        summary = uninstall_runtime(lock_path, lock, purge_cache=args.purge_cache)
        if args.json_output:
            print(json.dumps(summary, indent=2, sort_keys=True))
        else:
            print(f"Uninstalled {summary['owner']}: removed {len(summary['removed'])} paths, pruned {len(summary['removed_shared_cache'])} shared cache images")
        return 0

    if args.smoke:
        summary = smoke_runtime(
            lock_path,
            lock,
            args.apptainer,
            include_optional=args.include_optional,
            optional_labels=args.optional_label,
        )
        if args.json_output:
            print(json.dumps(summary, indent=2, sort_keys=True))
        else:
            print(f"Smoke check passed for {len(summary['checked'])} {lock['slug']} images")
        return 0

    provision_images(
        lock_path,
        lock,
        args.apptainer,
        include_optional=args.include_optional,
        optional_labels=args.optional_label,
        image_source_dir=args.image_source_dir,
        replace=args.replace,
    )
    provision_source(lock_path, lock, replace=args.replace)
    provision_nextflow(lock_path, lock)
    validator = Path(__file__).with_name("validate_epi2me_runtime.py")
    cmd = [sys.executable, str(validator), "--lock", str(lock_path), "--output", "-"]
    if args.include_optional:
        cmd.append("--include-optional")
    for lbl in args.optional_label:
        cmd.extend(["--optional-label", lbl])
    run(*cmd, env=resolve_java17_env())
    print(f"{lock['slug']} ({lock['upstream']['tag']}) runtime is provisioned and matches the lock")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
