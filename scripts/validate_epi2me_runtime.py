#!/usr/bin/env python3
"""Validate a lock-driven EPI2ME Labs workflow runtime and emit provenance."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable, NoReturn


import shutil

_UPSTREAM_NEXTFLOW_LABEL_ALIASES: dict[str, tuple[str, ...]] = {
    "wf_16s": ("wfmetagenomics",),
    "wf_metagenomics": ("wfmetagenomics",),
    "abricate": ("amr",),
    "wf_aav_qc": ("wf_aav",),
    "wf_amplicon": ("wfamplicon",),
    "wf_bacterial_genomes": ("wfbacterialgenomes",),
    "mob_suite": ("mobsuite",),
    "resfinder": ("amr",),
    "seqsero": ("seqsero2",),
    "wf_single_cell": ("singlecell",),
    "wf_transcriptomes_core": ("wf_transcriptomes",),
    "sqanti": ("wf_transcriptomes_sqanti",),
    "wf_somatic_mod": ("wf_somatic_methyl",),
    "clairs_to": ("wf_somatic_snv_to",),
}


def _java_major_version(java_bin: str) -> int | None:
    try:
        res = subprocess.run([java_bin, "-version"], text=True, capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    text = (res.stdout or "") + " " + (res.stderr or "")
    m = re.search(r"version \"([0-9]+)", text)
    if not m:
        return None
    try:
        major = int(m.group(1))
        return major
    except ValueError:
        return None


def resolve_java17_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Ensure JAVA_HOME/JAVA_CMD points to Java 17-25 for Nextflow 25.10.0 on hosts whose default java is older."""
    env = dict(os.environ if base_env is None else base_env)
    cur_home = env.get("JAVA_HOME", "").strip()
    cur_bin = str(Path(cur_home) / "bin" / "java") if cur_home else (env.get("JAVA_CMD", "").strip() or shutil.which("java") or "")
    cur_ver = _java_major_version(cur_bin) if cur_bin else None
    if cur_ver is not None and 17 <= cur_ver <= 25:
        return env
    candidates: list[Path] = []
    for root in (Path("/usr/lib/jvm"), Path.home() / ".local/share/biomodstack/runtime"):
        if not root.is_dir():
            continue
        for ver in (25, 24, 23, 22, 21, 17):
            for pat in (f"java-{ver}*", f"jdk-{ver}*", f"temurin-{ver}*", f"openjdk-{ver}*"):
                for item in sorted(root.glob(pat)):
                    if (item / "bin" / "java").is_file():
                        candidates.append(item)
    for cand in candidates:
        jbin = str(cand / "bin" / "java")
        ver = _java_major_version(jbin)
        if ver is not None and 17 <= ver <= 25:
            env["JAVA_HOME"] = str(cand)
            env["JAVA_CMD"] = jbin
            return env
    return env


def _submodules_initialized(source_dir: Path) -> bool:
    if not (source_dir / ".gitmodules").is_file():
        return True
    try:
        res = subprocess.run(["git", "-C", str(source_dir), "submodule", "status"], text=True, capture_output=True, check=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return False
    for line in res.stdout.splitlines():
        if line.startswith("-"):
            return False
    for entry in source_dir.iterdir():
        if entry.is_symlink() and not entry.exists():
            return False
    return True


def _default_host_memory_limit() -> str | None:
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        total_gb = (pages * page_size) / (1024 ** 3)
        usable_gb = max(4, int(total_gb * 0.80))
        return f"{usable_gb}.GB"
    except (AttributeError, OSError, ValueError):
        return None


LOCK_SCHEMA = "biomodstack.epi2me_workflow_lock.v1"
PROVENANCE_SCHEMA = "biomodstack.epi2me_workflow_runtime_provenance.v1"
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
    configured = os.environ.get("BMS_CONTAINER_DIR", "").strip()
    if configured:
        return Path(configured)
    repo = str(Path(__file__).resolve().parents[1])
    if repo not in sys.path:
        sys.path.insert(0, repo)
    from biomodstack_runtime_profile import resolve_runtime_paths
    return Path(str(resolve_runtime_paths()["container_dir"]))


def expand_lock_location(raw: str) -> str:
    for token, root in (
        ("${BMS_SHARED_DATA}", _shared_data_root),
        ("${BMS_RUNTIME_HOME}", _runtime_home),
        ("${BMS_CONTAINER_DIR}", _container_dir),
    ):
        if raw == token or raw.startswith(token + "/"):
            return str(root() / raw[len(token):].lstrip("/"))
    return raw


def resolve_lock_path(lock_path: Path, raw: str) -> Path:
    candidate = Path(expand_lock_location(raw))
    return candidate if candidate.is_absolute() else (lock_path.parent / candidate).resolve()


def resolve_nextflow_home(selected: str | Path | None = None) -> Path:
    explicit = (
        selected
        or os.environ.get("BMS_EPI2ME_NXF_HOME")
        or os.environ.get("BMS_WF_CLONE_NXF_HOME")
        or os.environ.get("NXF_HOME")
        or os.environ.get("BMS_NEXTFLOW_HOME")
    )
    if explicit:
        return Path(explicit)
    data = os.environ.get("BMS_DATA")
    return Path(data) / "nextflow" if data else Path.home() / ".nextflow"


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
        fail("SOURCE_GIT_INVALID", f"cannot inspect EPI2ME source repository: {exc}")
    return result.stdout.strip()


def selected_images(
    lock: dict[str, Any],
    *,
    include_optional: bool = False,
    optional_labels: Iterable[str] = (),
) -> list[dict[str, Any]]:
    wanted_optional = {str(lbl).strip() for lbl in optional_labels if str(lbl).strip()}
    images = lock.get("containers", {}).get("images", [])
    result: list[dict[str, Any]] = []
    for image in images:
        is_optional = bool(image.get("optional", False))
        if not is_optional or include_optional or image.get("label") in wanted_optional:
            result.append(image)
    return result


def validate_lock_structure(lock_path: Path) -> dict[str, Any]:
    lock_path = lock_path.resolve()
    lock = load_object(lock_path)
    if lock.get("schema") != LOCK_SCHEMA or lock.get("lock_version") != 1:
        fail("LOCK_SCHEMA_UNSUPPORTED", f"expected {LOCK_SCHEMA} lock_version 1")
    require_string(lock, "workflow_id")
    require_string(lock, "slug")
    policy = require_object(lock, "runtime_policy")
    if policy != {"network": "forbidden", "nxf_offline": True}:
        fail("NETWORK_POLICY_INVALID", "runtime policy must forbid network and require NXF offline mode")

    upstream = require_object(lock, "upstream")
    repo_url = require_string(upstream, "repository")
    if not repo_url.startswith("https://"):
        fail("LOCK_MALFORMED", "upstream.repository must be an https URL")
    require_string(upstream, "tag")
    upstream_commit = require_string(upstream, "commit")
    if not GIT_RE.fullmatch(upstream_commit):
        fail("LOCK_MALFORMED", "upstream.commit must be a lowercase 40-char Git SHA")

    source = require_object(lock, "source")
    require_string(source, "path")
    source_commit = require_string(source, "commit")
    if source_commit != upstream_commit:
        fail("LOCK_MALFORMED", "source.commit must match upstream.commit")

    nf = require_object(lock, "nextflow")
    require_string(nf, "version")
    require_string(nf, "build")
    require_string(nf, "executable")
    for section in ("launcher", "framework"):
        item = require_object(nf, section)
        if not require_string(item, "url").startswith("https://"):
            fail("LOCK_MALFORMED", f"nextflow.{section}.url must be https")
        if not SHA256_RE.fullmatch(require_string(item, "sha256")):
            fail("LOCK_MALFORMED", f"nextflow.{section}.sha256 is malformed")

    containers = require_object(lock, "containers")
    require_string(containers, "cache_dir")
    images = containers.get("images")
    if not isinstance(images, list) or not images:
        fail("LOCK_MALFORMED", "containers.images must be a non-empty array")
    seen_labels: set[str] = set()
    required_count = 0
    for index, image in enumerate(images):
        if not isinstance(image, dict):
            fail("LOCK_MALFORMED", f"container image {index} must be an object")
        label = require_string(image, "label")
        if label in seen_labels:
            fail("LOCK_MALFORMED", f"duplicate container label: {label}")
        seen_labels.add(label)
        uri = require_string(image, "uri")
        if not uri.startswith("docker://"):
            fail("LOCK_MALFORMED", f"container uri must start with docker://: {uri}")
        cache_file = require_string(image, "cache_file")
        if Path(cache_file).name != cache_file:
            fail("LOCK_MALFORMED", f"container cache_file must be a plain basename: {cache_file}")
        opt = image.get("optional", False)
        if not isinstance(opt, bool):
            fail("LOCK_MALFORMED", f"container optional must be boolean for {label}")
        if not opt:
            required_count += 1
        if "sha256" in image and image["sha256"] is not None:
            if not isinstance(image["sha256"], str) or not SHA256_RE.fullmatch(image["sha256"]):
                fail("LOCK_MALFORMED", f"container sha256 is malformed for {label}")
    if required_count == 0:
        fail("LOCK_MALFORMED", "lock must declare at least one required container image")
    return lock


def validate_runtime(
    lock_path: Path,
    *,
    include_optional: bool = False,
    optional_labels: Iterable[str] = (),
    verify_image_sha256: bool = False,
) -> dict[str, Any]:
    lock_path = lock_path.resolve()
    lock = validate_lock_structure(lock_path)

    upstream = lock["upstream"]
    source_cfg = lock["source"]
    source_dir = resolve_lock_path(lock_path, source_cfg["path"])
    if not source_dir.is_dir():
        fail("SOURCE_MISSING", f"EPI2ME source directory does not exist: {source_dir}")
    actual_commit = git(source_dir, "rev-parse", "HEAD")
    expected_commit = source_cfg["commit"]
    if actual_commit != expected_commit:
        fail("SOURCE_COMMIT_MISMATCH", f"source HEAD is {actual_commit}, expected {expected_commit}")
    dirty = git(source_dir, "status", "--porcelain", "--untracked-files=all")
    if dirty:
        fail("SOURCE_DIRTY", "EPI2ME source repository has tracked or untracked changes")
    if not _submodules_initialized(source_dir):
        fail("SOURCE_SUBMODULE_MISSING", f"EPI2ME source submodules are not initialized: {source_dir}")

    runtime = lock["nextflow"]
    executable = resolve_lock_path(
        lock_path,
        os.environ.get("BMS_NEXTFLOW_EXECUTABLE") or runtime["executable"],
    )
    if not executable.is_file():
        fail("NEXTFLOW_MISSING", f"Nextflow executable does not exist: {executable}")
    try:
        version_result = subprocess.run(
            [str(executable), "-version"],
            env=resolve_java17_env(),
            text=True,
            capture_output=True,
            check=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        fail("NEXTFLOW_RUNTIME_INVALID", f"Nextflow version probe failed: {exc}")
    version_text = f"{version_result.stdout}\n{version_result.stderr}"
    expected_version = runtime["version"]
    expected_build = runtime["build"]
    match = re.search(r"version\s+([0-9.]+)\s+build\s+([0-9]+)", version_text, re.IGNORECASE)
    if match is None or match.group(1) != expected_version:
        found = match.groups() if match else ("unparseable", "unparseable")
        fail(
            "NEXTFLOW_VERSION_MISMATCH",
            f"Nextflow identity is version {found[0]} build {found[1]}, expected {expected_version} build {expected_build}",
        )
    observed_build = match.group(2)

    cache_dir = resolve_lock_path(lock_path, lock["containers"]["cache_dir"])
    required_selection = selected_images(lock, include_optional=include_optional, optional_labels=optional_labels)
    required_labels = {img["label"] for img in required_selection}

    validated_images: list[dict[str, Any]] = []
    for image in lock["containers"]["images"]:
        label = image["label"]
        image_path = cache_dir / image["cache_file"]
        is_selected = label in required_labels
        if image_path.is_symlink():
            fail("IMAGE_SYMLINK_FORBIDDEN", f"locked image must not be a symlink: {image_path}")
        if not image_path.is_file():
            if is_selected:
                fail("IMAGE_MISSING", f"locked image is missing: {image_path}")
            validated_images.append({
                "label": label,
                "uri": image["uri"],
                "path": str(image_path),
                "optional": bool(image.get("optional", False)),
                "present": False,
            })
            continue
        stat_info = image_path.stat()
        actual_sha = sha256_file(image_path) if verify_image_sha256 else None
        validated_images.append({
            "label": label,
            "uri": image["uri"],
            "path": str(image_path),
            "optional": bool(image.get("optional", False)),
            "present": True,
            "size_bytes": stat_info.st_size,
            "mtime_ns": stat_info.st_mtime_ns,
            "sha256": actual_sha,
        })

    return {
        "schema": PROVENANCE_SCHEMA,
        "validation_status": "valid",
        "workflow_id": lock["workflow_id"],
        "slug": lock["slug"],
        "lock": {"path": str(lock_path), "sha256": sha256_file(lock_path)},
        "upstream": upstream,
        "source": {"path": str(source_dir), "commit": actual_commit, "status": "clean"},
        "containers": {"cache_dir": str(cache_dir)},
        "nextflow": {"executable": str(executable), "version": expected_version, "build": observed_build},
        "images": validated_images,
        "network_policy": "forbidden",
        "nxf_offline": True,
    }


def check_installed(lock_path: Path, *, include_optional: bool = False) -> bool:
    try:
        lock = validate_lock_structure(lock_path)
    except ValidationFailure:
        return False
    source_dir = resolve_lock_path(lock_path, lock["source"]["path"])
    if not source_dir.is_dir() or not _submodules_initialized(source_dir):
        return False
    cache_dir = resolve_lock_path(lock_path, lock["containers"]["cache_dir"])
    for image in selected_images(lock, include_optional=include_optional):
        candidate = cache_dir / image["cache_file"]
        if not candidate.is_file() or candidate.is_symlink():
            return False
    nf = lock["nextflow"]
    exe = resolve_lock_path(lock_path, os.environ.get("BMS_NEXTFLOW_EXECUTABLE") or nf["executable"])
    jar = resolve_nextflow_home() / "framework" / nf["version"] / f"nextflow-{nf['version']}-one.jar"
    return exe.is_file() and jar.is_file()


def build_container_config(
    lock_path: Path,
    *,
    include_optional: bool = False,
    optional_labels: Iterable[str] = (),
    max_cpus: int | None = None,
    max_memory: str | None = None,
) -> str:
    lock_path = lock_path.resolve()
    lock = validate_lock_structure(lock_path)
    cache_dir = resolve_lock_path(lock_path, lock["containers"]["cache_dir"])

    def groovy(value: Any) -> str:
        return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"

    repo = str(Path(__file__).resolve().parents[1])
    if repo not in sys.path:
        sys.path.insert(0, repo)
    try:
        from scripts.lib.container_runtime import nextflow_container_config
        header = nextflow_container_config(shell_options=("-euo", "pipefail"))
    except Exception:
        header = "singularity.enabled = true\nsingularity.autoMounts = true\n"

    lines = [header, "process {"]
    limits: list[str] = []
    if max_cpus is not None and int(max_cpus) > 0:
        limits.append(f"cpus: {int(max_cpus)}")
    effective_memory = str(max_memory).strip() if (max_memory is not None and str(max_memory).strip()) else _default_host_memory_limit()
    if effective_memory:
        limits.append(f"memory: {groovy(effective_memory)}")
    if limits:
        lines.append(f"    resourceLimits = [ {', '.join(limits)} ]")
    selected_set = {img["label"] for img in selected_images(lock, include_optional=include_optional, optional_labels=optional_labels)}
    emitted_labels: set[str] = set()
    for image in lock["containers"]["images"]:
        img_path = cache_dir / image["cache_file"]
        if image["label"] not in selected_set and not (img_path.is_file() and not img_path.is_symlink()):
            continue
        labels_to_emit = [image["label"], *_UPSTREAM_NEXTFLOW_LABEL_ALIASES.get(image["label"], ())]
        for lbl in labels_to_emit:
            if lbl in emitted_labels:
                continue
            emitted_labels.add(lbl)
            lines.append(
                f"    withLabel: {groovy(lbl)} {{ container = {groovy(img_path)} }}"
            )
    lines.append("}")
    lines.append("")
    return "\n".join(lines)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", required=True, type=Path)
    parser.add_argument("--include-optional", action="store_true")
    parser.add_argument("--optional-label", action="append", default=[])
    parser.add_argument("--output", help="Write runtime provenance JSON to path or '-' for stdout")
    parser.add_argument(
        "--resolve",
        choices=("source.path", "containers.cache_dir", "nextflow.executable"),
        help="Print this resolved lock location and exit",
    )
    parser.add_argument("--check-installed", action="store_true", help="Exit 0 if required runtime assets exist")
    parser.add_argument("--emit-container-config", type=Path, help="Write Nextflow container config to path")
    parser.add_argument("--verify-image-sha256", action="store_true", help="Hash container images instead of fast stat metadata")
    parser.add_argument("--max-cpus", type=int, default=None)
    parser.add_argument("--max-memory", type=str, default=None)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.resolve:
        section, key = args.resolve.split(".")
        lock = validate_lock_structure(args.lock)
        print(resolve_lock_path(args.lock, str(lock[section][key])))
        return 0
    if args.check_installed:
        return 0 if check_installed(args.lock, include_optional=args.include_optional) else 1
    if not args.output and not args.emit_container_config:
        print("error: --output is required unless --resolve, --check-installed, or --emit-container-config is given", file=sys.stderr)
        return 2
    if args.output:
        try:
            provenance = validate_runtime(
                args.lock,
                include_optional=args.include_optional,
                optional_labels=args.optional_label,
                verify_image_sha256=args.verify_image_sha256,
            )
        except ValidationFailure as exc:
            print(
                json.dumps(
                    {
                        "schema": PROVENANCE_SCHEMA,
                        "validation_status": "invalid",
                        "reason_code": exc.reason_code,
                        "reason": str(exc),
                    },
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
        cfg = build_container_config(
            args.lock,
            include_optional=args.include_optional,
            optional_labels=args.optional_label,
            max_cpus=args.max_cpus,
            max_memory=args.max_memory,
        )
        args.emit_container_config.parent.mkdir(parents=True, exist_ok=True)
        args.emit_container_config.write_text(cfg, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
