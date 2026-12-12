#!/usr/bin/env python3
"""Validate the immutable wf-clone-validation runtime lock and emit provenance."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, NoReturn


LOCK_SCHEMA = "biomodstack.wf_clone_validation_lock.v1"
PROVENANCE_SCHEMA = "biomodstack.wf_clone_validation_runtime_provenance.v1"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
GIT_RE = re.compile(r"^[0-9a-f]{40}$")


class ValidationFailure(Exception):
    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


def fail(reason_code: str, message: str) -> NoReturn:
    raise ValidationFailure(reason_code, message)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        fail("LOCK_MISSING", f"runtime lock does not exist: {path}")
    except (OSError, json.JSONDecodeError) as exc:
        fail("LOCK_MALFORMED", f"runtime lock cannot be read as JSON: {exc}")
    if not isinstance(value, dict):
        fail("LOCK_MALFORMED", "runtime lock must be a JSON object")
    return value


def require_object(parent: dict[str, Any], key: str) -> dict[str, Any]:
    value = parent.get(key)
    if not isinstance(value, dict):
        fail("LOCK_MALFORMED", f"lock field {key!r} must be an object")
    return value


def require_string(parent: dict[str, Any], key: str) -> str:
    value = parent.get(key)
    if not isinstance(value, str) or not value:
        fail("LOCK_MALFORMED", f"lock field {key!r} must be a non-empty string")
    return value


def _shared_data_root() -> Path:
    """Shared (production) data root: BMS_HOST_DATA, else the install profile, else ~/.biomodstack."""
    configured = os.environ.get("BMS_HOST_DATA", "").strip()
    if configured:
        return Path(configured)
    repo = str(Path(__file__).resolve().parents[1])
    if repo not in sys.path:
        sys.path.insert(0, repo)
    from biomodstack_runtime_profile import configured_data_root_candidates
    candidates = configured_data_root_candidates()
    return candidates[0] if candidates else Path.home() / ".biomodstack"


def _runtime_home() -> Path:
    base = os.environ.get("XDG_DATA_HOME", "").strip() or str(Path.home() / ".local" / "share")
    return Path(base) / "biomodstack" / "runtime"


def _container_dir() -> Path:
    """Managed container dir: BMS_CONTAINER_DIR, else the install profile, else <data root>/apptainer.

    Same resolver as the API's get_container_dir, so remote transport sees these
    files inside managed storage.
    """
    repo = str(Path(__file__).resolve().parents[1])
    if repo not in sys.path:
        sys.path.insert(0, repo)
    from biomodstack_runtime_profile import resolve_runtime_paths
    return Path(str(resolve_runtime_paths()["container_dir"]))


def expand_lock_location(raw: str) -> str:
    """A lock names installation locations symbolically; identities (digests) stay in the lock."""
    for token, root in (("${BMS_SHARED_DATA}", _shared_data_root), ("${BMS_RUNTIME_HOME}", _runtime_home),
                        ("${BMS_CONTAINER_DIR}", _container_dir)):
        if raw == token or raw.startswith(token + "/"):
            return str(root() / raw[len(token):].lstrip("/"))
    return raw


def resolve_lock_path(lock_path: Path, raw: str) -> Path:
    candidate = Path(expand_lock_location(raw))
    return candidate if candidate.is_absolute() else (lock_path.parent / candidate).resolve()


def git(source: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(source), *args],
            text=True,
            capture_output=True,
            check=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        fail("SOURCE_GIT_INVALID", f"cannot inspect patched source repository: {exc}")
    return result.stdout.strip()


def resolve_nextflow_home(selected: str | Path | None = None) -> Path:
    """Use the installed engine home, shared by inventory and native compilation.

    Clone-specific/retained placement wins; otherwise inherit the managed
    launcher home. Cache roots do not select an independently installed engine.
    This resolves a path only: native launch retains its existing error behavior.
    """
    explicit = (selected or os.environ.get("BMS_WF_CLONE_NXF_HOME")
                or os.environ.get("NXF_HOME") or os.environ.get("BMS_NEXTFLOW_HOME"))
    if explicit:
        return Path(explicit)
    data = os.environ.get("BMS_DATA")
    return Path(data) / "nextflow" if data else Path.home() / ".nextflow"


def selected_images(lock: dict[str, Any], assembly_tool: str = "flye") -> list[dict[str, Any]]:
    """Only Canu is conditional; annotation and reporting always execute."""
    return [image for image in lock["containers"]["images"]
            if image.get("assembly_tool") in (None, assembly_tool)]


def validate_runtime(
    lock_path: Path,
    selected_model: str,
    assembly_tool: str = "flye",
    *,
    hash_images: bool = True,
) -> dict[str, Any]:
    lock_path = lock_path.resolve()
    lock = load_object(lock_path)
    if lock.get("schema") != LOCK_SCHEMA or lock.get("lock_version") != 1:
        fail("LOCK_SCHEMA_UNSUPPORTED", f"expected {LOCK_SCHEMA} lock_version 1")
    policy = require_object(lock, "runtime_policy")
    if policy != {"network": "forbidden", "nxf_offline": True}:
        fail("NETWORK_POLICY_INVALID", "runtime policy must forbid network and require NXF offline mode")

    upstream = require_object(lock, "upstream")
    for field in ("commit", "tree"):
        if not GIT_RE.fullmatch(require_string(upstream, field)):
            fail("LOCK_MALFORMED", f"upstream {field} must be a lowercase Git object ID")

    patched = require_object(lock, "patched_source")
    source = resolve_lock_path(lock_path, require_string(patched, "path"))
    if not source.is_dir():
        fail("SOURCE_MISSING", f"patched source directory does not exist: {source}")
    actual_commit = git(source, "rev-parse", "HEAD")
    expected_commit = require_string(patched, "commit")
    if actual_commit != expected_commit:
        fail("SOURCE_COMMIT_MISMATCH", f"patched source HEAD is {actual_commit}, expected {expected_commit}")
    actual_tree = git(source, "rev-parse", "HEAD^{tree}")
    expected_tree = require_string(patched, "tree")
    if actual_tree != expected_tree:
        fail("SOURCE_TREE_MISMATCH", f"patched source tree is {actual_tree}, expected {expected_tree}")
    dirty = git(source, "status", "--porcelain", "--untracked-files=all")
    if dirty:
        fail("SOURCE_DIRTY", "patched source has tracked or untracked changes")

    compatibility = require_object(lock, "compatibility_patch")
    patch_path = resolve_lock_path(lock_path, require_string(compatibility, "path"))
    if not patch_path.is_file() or patch_path.is_symlink():
        fail("PATCH_MISSING", f"compatibility patch is missing or is a symlink: {patch_path}")
    actual_patch_sha = sha256_file(patch_path)
    expected_patch_sha = require_string(compatibility, "sha256")
    if actual_patch_sha != expected_patch_sha:
        fail("PATCH_SHA256_MISMATCH", f"compatibility patch SHA-256 is {actual_patch_sha}, expected {expected_patch_sha}")
    if compatibility.get("base_commit") != upstream.get("commit"):
        fail("PATCH_IDENTITY_MISMATCH", "compatibility patch base does not match locked upstream commit")
    if compatibility.get("result_commit") != expected_commit or compatibility.get("result_tree") != expected_tree:
        fail("PATCH_IDENTITY_MISMATCH", "compatibility patch result identity does not match patched source identity")

    runtime = require_object(lock, "nextflow")
    executable = resolve_lock_path(lock_path, os.environ.get('BMS_NEXTFLOW_EXECUTABLE') or require_string(runtime, "executable"))
    if not executable.is_file():
        fail("NEXTFLOW_MISSING", f"Nextflow executable does not exist: {executable}")
    try:
        version_result = subprocess.run(
            [str(executable), "-version"], text=True, capture_output=True, check=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError) as exc:
        fail("NEXTFLOW_RUNTIME_INVALID", f"Nextflow version probe failed: {exc}")
    version_text = f"{version_result.stdout}\n{version_result.stderr}"
    expected_version = require_string(runtime, "version")
    expected_build = require_string(runtime, "build")
    match = re.search(r"version\s+([0-9.]+)\s+build\s+([0-9]+)", version_text, re.IGNORECASE)
    if match is None or match.group(1) != expected_version:
        found = match.groups() if match else ("unparseable", "unparseable")
        fail(
            "NEXTFLOW_VERSION_MISMATCH",
            f"Nextflow identity is version {found[0]} build {found[1]}, expected {expected_version} build {expected_build}",
        )
    observed_build = match.group(2)

    containers = require_object(lock, "containers")
    cache_dir = resolve_lock_path(lock_path, require_string(containers, "cache_dir"))
    images = selected_images(lock, assembly_tool)
    if not images:
        fail("LOCK_MALFORMED", "selected container inventory is empty")
    validated_images: list[dict[str, Any]] = []
    for index, image in enumerate(images):
        if not isinstance(image, dict):
            fail("LOCK_MALFORMED", f"container image {index} must be an object")
        uri = require_string(image, "uri")
        cache_file = require_string(image, "cache_file")
        if Path(cache_file).name != cache_file:
            fail("LOCK_MALFORMED", f"container cache_file must be a basename: {cache_file}")
        expected_sha = require_string(image, "sha256")
        if not SHA256_RE.fullmatch(expected_sha):
            fail("LOCK_MALFORMED", f"container SHA-256 is malformed for {uri}")
        image_path = cache_dir / cache_file
        if not image_path.is_file() or image_path.is_symlink():
            fail("IMAGE_MISSING", f"locked image is missing or is a symlink: {image_path}")
        stat_info = image_path.stat()
        if hash_images:
            # A pulled or locally built image never reproduces the reference file hash
            # (the image format embeds build times), so the hash found is recorded, not compared.
            actual_sha = sha256_file(image_path)
            validated_images.append({
                "uri": uri, "path": str(image_path), "sha256": actual_sha,
                "size_bytes": stat_info.st_size, "mtime_ns": stat_info.st_mtime_ns,
                "matches_reference_build": actual_sha == expected_sha,
            })
        else:
            validated_images.append({
                "uri": uri, "path": str(image_path), "sha256": None,
                "size_bytes": stat_info.st_size, "mtime_ns": stat_info.st_mtime_ns,
                "hash_skipped": True, "matches_reference_build": None,
            })

    models = require_object(lock, "models")
    accepted = models.get("accepted_upstream_ids")
    if not isinstance(accepted, list) or not accepted or not all(isinstance(item, str) for item in accepted):
        fail("LOCK_MALFORMED", "accepted_upstream_ids must be a non-empty string array")
    if selected_model not in accepted:
        fail("MODEL_ID_UNSUPPORTED", f"selected exact upstream model identity is unsupported: {selected_model}")


    return {
        "schema": PROVENANCE_SCHEMA,
        "validation_status": "valid",
        "lock": {"path": str(lock_path), "sha256": sha256_file(lock_path)},
        "upstream": upstream,
        "patched_source": {"path": str(source), "commit": actual_commit, "tree": actual_tree, "status": "clean"},
        "compatibility_patch": {"path": str(patch_path), "sha256": actual_patch_sha},
        "nextflow": {"executable": str(executable), "version": expected_version, "build": observed_build},
        "containers": {"cache_dir": str(cache_dir)},
        "images": validated_images,
        "selected_model_id": selected_model,
        "selected_consensus_model": models.get("consensus_models", {}).get(selected_model),
        "model_selection_basis": "declared_native_override",
        "network_policy": "forbidden",
        "nxf_offline": True,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", required=True, type=Path)
    parser.add_argument("--model")
    parser.add_argument("--assembly-tool", choices=("flye", "canu"), default="flye")
    parser.add_argument("--output")
    parser.add_argument("--skip-image-hash", action="store_true",
                        help="record image stat metadata instead of hashing multi-GB container files")
    parser.add_argument("--emit-container-config", type=Path,
                        help="write Nextflow container config in the same invocation")
    parser.add_argument("--max-cpus", type=int, default=None)
    parser.add_argument("--max-memory", type=str, default=None)
    parser.add_argument("--resolve", choices=("patched_source.path", "containers.cache_dir", "nextflow.executable"),
                        help="print this lock location resolved for this installation and exit")
    args = parser.parse_args()
    if not args.resolve and not args.emit_container_config and not (args.model and args.output):
        parser.error("--model and --output are required unless --resolve or --emit-container-config is given")
    return args


def main() -> int:
    args = parse_args()
    if args.resolve:
        section, key = args.resolve.split(".")
        print(resolve_lock_path(args.lock, str(load_object(args.lock)[section][key])))
        return 0
    if args.output:
        skip_hash = bool(args.skip_image_hash or os.environ.get("BMS_VALIDATE_SKIP_IMAGE_HASH", "").strip().lower() in {"1", "true", "yes"})
        try:
            provenance = validate_runtime(args.lock, args.model, args.assembly_tool, hash_images=not skip_hash)
        except ValidationFailure as exc:
            print(
                json.dumps(
                    {"schema": PROVENANCE_SCHEMA, "validation_status": "invalid", "reason_code": exc.reason_code, "reason": str(exc)},
                    sort_keys=True,
                ),
                file=sys.stderr,
            )
            return 2
        payload = json.dumps(provenance, indent=2, sort_keys=True, allow_nan=False) + "\n"
        if args.output == "-":
            sys.stdout.write(payload)
        else:
            output = Path(args.output)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(payload, encoding="utf-8")
    if args.emit_container_config:
        repo = str(Path(__file__).resolve().parents[1])
        if repo not in sys.path:
            sys.path.insert(0, repo)
        from scripts.lib.component_adapter import wf_clone_container_config
        max_mem = args.max_memory.strip() if isinstance(args.max_memory, str) and args.max_memory.strip() else None
        cfg = wf_clone_container_config(
            str(args.lock),
            args.assembly_tool,
            max_cpus=args.max_cpus,
            max_memory=max_mem,
        )
        args.emit_container_config.parent.mkdir(parents=True, exist_ok=True)
        args.emit_container_config.write_text(cfg, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
