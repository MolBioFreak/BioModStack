"""Find the ONT signal tool images that exist on this machine.

Tier 2 consolidates the four ONT signal workloads onto two portable OCI/SIF
images (`bms-ont-raw-signal` and `bms-ont-squiggle`) usable across Docker,
Podman, or Apptainer/Singularity without hardcoded machine-local sha256: pins.
The image built locally gets its own digest, which jobs run and record.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from services.container_cli_environment import container_cli_environment

RAW_SIGNAL_IMAGE_TAG = "biomodstack/bms-ont-raw-signal:1.5.0"
SQUIGGLE_IMAGE_TAG = "biomodstack/bms-ont-squiggle:0.7.0"

DEFAULT_TAGS = {
    "BMS_ONT_SLOW5TOOLS_IMAGE": RAW_SIGNAL_IMAGE_TAG,
    "BMS_ONT_SQUIGUALISER_IMAGE": SQUIGGLE_IMAGE_TAG,
    "BMS_ONT_SQUIGUALISER_COMPARISON_IMAGE": SQUIGGLE_IMAGE_TAG,
    "BMS_ONT_SQUIGULATOR_IMAGE": SQUIGGLE_IMAGE_TAG,
}

LEGACY_FALLBACK_TAGS = {
    "BMS_ONT_SLOW5TOOLS_IMAGE": "biomodstack/ont-raw-signal:blue-crab-0.6.0-slow5tools-1.5.0",
    "BMS_ONT_SQUIGUALISER_IMAGE": "biomodstack/ont-squigualiser:0.7.0",
    "BMS_ONT_SQUIGUALISER_COMPARISON_IMAGE": "biomodstack/ont-squigualiser-comparison:0.7.0",
    "BMS_ONT_SQUIGULATOR_IMAGE": "biomodstack/ont-squigulator:0.5.0",
}

APPTAINER_SIF_FILENAMES = {
    "BMS_ONT_SLOW5TOOLS_IMAGE": "bms-ont-raw-signal.sif",
    "BMS_ONT_SQUIGUALISER_IMAGE": "bms-ont-squiggle.sif",
    "BMS_ONT_SQUIGUALISER_COMPARISON_IMAGE": "bms-ont-squiggle.sif",
    "BMS_ONT_SQUIGULATOR_IMAGE": "bms-ont-squiggle.sif",
}

OCI_RUNTIMES = frozenset({"docker", "podman"})
APPTAINER_RUNTIMES = frozenset({"apptainer", "singularity"})
SUPPORTED_RUNTIMES = OCI_RUNTIMES | APPTAINER_RUNTIMES


def configured_container_runtime() -> str:
    """The one container runtime every ONT signal tool uses.

    BMS_ONT_CONTAINER_RUNTIME wins, then BMS_CONTAINER_RUNTIME. With neither set,
    Docker is preferred when installed, then Podman, then Apptainer/Singularity,
    defaulting to 'docker' when none are present.
    """
    for name in ("BMS_ONT_CONTAINER_RUNTIME", "BMS_CONTAINER_RUNTIME"):
        chosen = os.environ.get(name, "").strip()
        if chosen:
            return chosen
    for candidate in ("docker", "podman", "apptainer", "singularity"):
        if shutil.which(candidate) is not None:
            return candidate
    return "docker"


def inspect_image_id(runtime: str, reference: str) -> str | None:
    """Return the immutable id of a local Docker/Podman image, or None when absent."""
    try:
        result = subprocess.run(
            [runtime, "image", "inspect", "--format", "{{.Id}}", reference],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=30,
            env=container_cli_environment(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    observed = result.stdout.strip()
    if re.fullmatch(r"[0-9a-f]{64}", observed):
        observed = f"sha256:{observed}"
    if result.returncode != 0 or re.fullmatch(r"sha256:[0-9a-f]{64}", observed) is None:
        return None
    return observed


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_container_dir() -> Path:
    configured = os.environ.get("BMS_CONTAINER_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    try:
        import biomodstack_runtime_profile as profiles
        return Path(str(profiles.resolve_runtime_paths(project_root=repo_root)["container_dir"]))
    except Exception:
        return (Path.home() / ".biomodstack" / "apptainer").resolve()


def _resolve_apptainer_sif(env_name: str) -> tuple[str, str]:
    configured = os.environ.get(env_name, "").strip()
    sif_name = APPTAINER_SIF_FILENAMES[env_name]
    candidates: list[Path] = []
    if configured and not configured.startswith("sha256:"):
        candidates.append(Path(configured).expanduser())
    candidates.append(_resolve_container_dir() / sif_name)
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.is_file():
            digest = _sha256_file(resolved)
            return str(resolved), digest
    raise RuntimeError(
        f"no local image for {env_name}: build {sif_name} ({DEFAULT_TAGS[env_name]}) from the Tools screen"
    )


def local_image_identity(env_name: str, runtime: str) -> tuple[str, str]:
    """Resolve one ONT tool image to (reference, hex_digest).

    For Docker/Podman, returns (``sha256:<id>``, ``<id>``).
    For Apptainer/Singularity, returns (``/path/to/<tier2>.sif``, ``<sha256>``).

    An explicit environment variable wins when present; otherwise the consolidated
    build tag (or ``<env_name>_TAG`` override) is inspected, with fallback to the
    pre-consolidation legacy tag when no custom tag override is configured.
    """
    if runtime not in SUPPORTED_RUNTIMES or shutil.which(runtime) is None:
        raise RuntimeError("container runtime is unavailable")
    if runtime in APPTAINER_RUNTIMES:
        return _resolve_apptainer_sif(env_name)
    configured = os.environ.get(env_name, "").strip()
    tag_override = os.environ.get(env_name + "_TAG", "").strip()
    tag = tag_override or DEFAULT_TAGS[env_name]
    candidates: list[str] = []
    for reference in (configured, tag):
        if reference and reference not in candidates:
            candidates.append(reference)
    if not tag_override:
        legacy = LEGACY_FALLBACK_TAGS.get(env_name, "")
        if legacy and legacy not in candidates:
            candidates.append(legacy)
    for reference in candidates:
        image = inspect_image_id(runtime, reference)
        if image is not None:
            return image, image.removeprefix("sha256:")
    raise RuntimeError(f"no local image for {env_name}: build {tag} from the Tools screen")
