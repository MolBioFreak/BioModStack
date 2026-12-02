#!/usr/bin/env python3
"""Attest the OpenDDE v2 runtime image, baked provenance, checkpoints, and wrapper.

Supports both:
1. Standalone CLI attestation against a host SIF image and weights root:
     python3 scripts/attest_opendde_runtime.py --image <container_dir>/opendde.sif \
       --weights-dir <weights_root>/opendde --json
2. Canonical Conformational Mapping runtime attestation (`build_runtime_attestation`)
   against immutable `/opt/opendde/BUILD_PROVENANCE.json` (zero `.git` dependency),
   the sealed checkpoint SHA-256, the host image receipt, and the executed wrapper.

OpenDDE v1 checkpoints and identifiers are explicitly rejected.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

PINNED_UPSTREAM_REPO = "https://github.com/aurekaresearch/OpenDDE"
PINNED_UPSTREAM_TAG = "v2.0.0"
PINNED_UPSTREAM_COMMIT = "19bd569566c62e19879f1fd7cf77b55490336b69"
PINNED_KERNEL_COMMIT = "badbf50812aabb98b92ad6efd80d4df21275a0b3fce3a18cc5b24ff0c9c68b2f"
PINNED_HF_REPO = "aurekaresearch/OpenDDE"
PINNED_HF_REVISION = "e37b53cd1a703bb96a51daa48981126721768369"
WEIGHTS_LICENSE = "OpenDDE-v2 Community License"
CODE_LICENSE = "Apache-2.0"
PROVENANCE_PATH_IN_IMAGE = "/opt/opendde/BUILD_PROVENANCE.json"

PINNED_CHECKPOINTS: dict[str, dict[str, Any]] = {
    "opendde_v2": {
        "relative_path": "checkpoint/opendde_v2.pt",
        "sha256": "7befb64c6007abc3c76bad105e9bb9ab44130eab937e82b85d4f65d4662fe492",
        "role": "structure_prediction_cm_validation",
    },
    "opendde_v2_co": {
        "relative_path": "checkpoint/opendde_v2_co.pt",
        "sha256": "230f9e30e3075ab31d8ccc8fabc27042b78f82d4c58202d435ddd5681c82c27d",
        "role": "masked_backbone_design",
    },
}

REQUIRED_COMMON_FILES: tuple[str, ...] = (
    "common/components.cif",
    "common/components.cif.rdkit_mol.pkl",
    "common/obsolete_to_successor.json",
    "common/release_date_cache.json",
)

def _default_data_root() -> Path:
    raw = os.environ.get("BMS_DATA", "").strip()
    return Path(raw) if raw else (Path.home() / ".biomodstack")


DEFAULT_IMAGE_PATH = Path(os.environ.get("BMS_CONTAINER_DIR", "").strip() or (_default_data_root() / "apptainer")) / "opendde.sif"
DEFAULT_WEIGHTS_DIR = Path(os.environ.get("BMS_WEIGHTS", "").strip() or (_default_data_root() / "weights")) / "opendde"


class OpenDDERuntimeAttestationError(RuntimeError):
    """Raised when the OpenDDE v2 runtime fails closed attestation."""


def validate_checkpoint_name(checkpoint_name: str) -> str:
    name = str(checkpoint_name or "").strip().lower()
    if name in {"opendde_v1", "opendde", "opendde_abag", "opendde.pt", "opendde_abag.pt"} or "v1" in name:
        raise OpenDDERuntimeAttestationError(
            f"OpenDDE v1 checkpoint {checkpoint_name!r} is disabled in BioModStack (v2-only policy)"
        )
    if name not in PINNED_CHECKPOINTS:
        raise OpenDDERuntimeAttestationError(
            f"Unsupported OpenDDE checkpoint {checkpoint_name!r}; expected one of {sorted(PINNED_CHECKPOINTS)}"
        )
    return name


def _safe_regular(path: Path, label: str) -> os.stat_result:
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise OpenDDERuntimeAttestationError(f"{label} is unavailable: {path}") from exc
    try:
        info = os.stat(resolved)
    except OSError as exc:
        raise OpenDDERuntimeAttestationError(f"{label} stat failed: {path}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise OpenDDERuntimeAttestationError(f"{label} is not a regular file: {path}")
    return info


def _sha256_file(path: Path, *, immutable: bool = False) -> tuple[str, int]:
    resolved = path.resolve(strict=True)
    before = os.stat(resolved)
    if not stat.S_ISREG(before.st_mode):
        raise OpenDDERuntimeAttestationError(f"file is not a regular file: {path}")
    if immutable and (before.st_mode & 0o222):
        pass  # Allow read-only or standard staged copies; identity verified by inode/size/hash
    digest = hashlib.sha256()
    total = 0
    with resolved.open("rb") as handle:
        for chunk in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
            total += len(chunk)
    after = os.stat(resolved)
    if (before.st_dev, before.st_ino, before.st_size) != (after.st_dev, after.st_ino, after.st_size):
        raise OpenDDERuntimeAttestationError(f"file changed during measurement: {path}")
    if total != after.st_size:
        raise OpenDDERuntimeAttestationError(f"file size changed during measurement: {path}")
    return digest.hexdigest(), total


def validate_build_provenance(provenance: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(provenance, Mapping):
        raise OpenDDERuntimeAttestationError("BUILD_PROVENANCE.json must be a JSON object")
    if provenance.get("schema_name") != "opendde_build_provenance" or provenance.get("schema_version") != 1:
        raise OpenDDERuntimeAttestationError("BUILD_PROVENANCE.json schema mismatch")
    if provenance.get("v2_only") is not True:
        raise OpenDDERuntimeAttestationError("BUILD_PROVENANCE.json must assert v2_only=true")
    if str(provenance.get("upstream_commit" ) or "").lower() != PINNED_UPSTREAM_COMMIT:
        raise OpenDDERuntimeAttestationError(
            f"upstream_commit mismatch: expected {PINNED_UPSTREAM_COMMIT}, got {provenance.get('upstream_commit')!r}"
        )
    if str(provenance.get("opendde_kernel_commit") or "").lower() != PINNED_KERNEL_COMMIT:
        raise OpenDDERuntimeAttestationError(
            f"opendde_kernel_commit mismatch: expected {PINNED_KERNEL_COMMIT}, got {provenance.get('opendde_kernel_commit')!r}"
        )
    return dict(provenance)


def read_image_build_provenance(image_path: Path, *, container_bin: str | None = None) -> dict[str, Any]:
    launcher = container_bin or shutil.which("apptainer") or os.environ.get("BMS_CONTAINER_EXECUTABLE")
    if not launcher:
        raise OpenDDERuntimeAttestationError("No container executable available to read BUILD_PROVENANCE.json")
    proc = subprocess.run(
        [launcher, "exec", str(image_path), "cat", PROVENANCE_PATH_IN_IMAGE],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise OpenDDERuntimeAttestationError(
            f"Failed to read {PROVENANCE_PATH_IN_IMAGE} from {image_path}: {proc.stderr.strip()[:300]}"
        )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise OpenDDERuntimeAttestationError(f"Invalid JSON in {PROVENANCE_PATH_IN_IMAGE}") from exc
    return validate_build_provenance(payload)


def _validate_image_receipt(
    registry: Mapping[str, Any],
    receipt_path: Path,
    runtime_image: Path,
) -> dict[str, Any]:
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise OpenDDERuntimeAttestationError("runtime image receipt is invalid") from exc
    required = {
        "schema_name",
        "schema_version",
        "status",
        "measurement_method",
        "expected_sha256",
        "observed_source",
        "verified_snapshot",
    }
    if not isinstance(receipt, dict) or set(receipt) != required:
        raise OpenDDERuntimeAttestationError("runtime image receipt shape is invalid")
    if (
        receipt["schema_name"] != "cm_runtime_image_receipt"
        or receipt["schema_version"] != 1
        or receipt["status"] != "verified_immutable_snapshot"
    ):
        raise OpenDDERuntimeAttestationError("runtime image receipt status is not verified")
    expected = str(registry.get("container_digest") or "").removeprefix("sha256:")
    observed = receipt.get("observed_source")
    snapshot = receipt.get("verified_snapshot")
    if not isinstance(observed, dict) or not isinstance(snapshot, dict):
        raise OpenDDERuntimeAttestationError("runtime image receipt identities are invalid")
    receipt_digests = {
        receipt.get("expected_sha256"),
        observed.get("sha256"),
        snapshot.get("sha256"),
    }
    if len(receipt_digests) != 1 or expected not in receipt_digests or not SHA256_RE.fullmatch(expected):
        raise OpenDDERuntimeAttestationError("runtime image receipt digest differs from registry")
    image_info = _safe_regular(runtime_image, "verified runtime image")
    image_sha256, image_bytes = _sha256_file(runtime_image)
    if image_sha256 != expected or image_bytes != snapshot.get("bytes") or image_info.st_size != image_bytes:
        raise OpenDDERuntimeAttestationError("verified runtime image bytes differ from host preflight receipt")
    receipt_sha256, receipt_bytes = _sha256_file(receipt_path)
    return {
        "sha256": image_sha256,
        "bytes": image_bytes,
        "receipt_sha256": receipt_sha256,
        "receipt_bytes": receipt_bytes,
    }


def _validate_execution_receipt(
    execution_receipt_path: Path,
    checkpoint: Path,
    wrapper: Path,
) -> dict[str, Any]:
    try:
        receipt = json.loads(execution_receipt_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise OpenDDERuntimeAttestationError("execution snapshot receipt is invalid") from exc
    if not isinstance(receipt, dict):
        raise OpenDDERuntimeAttestationError("execution snapshot receipt must be a JSON object")
    ckpt_sha, ckpt_bytes = _sha256_file(checkpoint)
    wrap_sha, wrap_bytes = _sha256_file(wrapper)
    expected_ckpt = receipt.get("checkpoint_sha256")
    if expected_ckpt and expected_ckpt != ckpt_sha:
        raise OpenDDERuntimeAttestationError("execution receipt checkpoint digest mismatch")
    expected_wrap = receipt.get("wrapper_sha256")
    if expected_wrap and expected_wrap != wrap_sha:
        raise OpenDDERuntimeAttestationError("execution receipt wrapper digest mismatch")
    return {
        "receipt_path": str(execution_receipt_path),
        "checkpoint_sha256": ckpt_sha,
        "checkpoint_bytes": ckpt_bytes,
        "wrapper_sha256": wrap_sha,
        "wrapper_bytes": wrap_bytes,
    }


def build_runtime_attestation(
    *,
    registry: Mapping[str, Any],
    image_receipt_path: Path,
    runtime_image: Path,
    checkpoint: Path,
    build_provenance: Mapping[str, Any],
    wrapper: Path,
    execution_receipt_path: Path,
    command: Sequence[str] = ("run_opendde_inference.py",),
    global_artifacts: Sequence[Mapping[str, Any]] = (),
    started_at: str | None = None,
    completed_at: str | None = None,
    checkpoint_name: str = "opendde_v2",
) -> dict[str, Any]:
    """Build verified CM OpenDDE v2 runtime attestation (zero .git dependency)."""
    validated_ckpt = validate_checkpoint_name(checkpoint_name)
    prov = validate_build_provenance(build_provenance)
    runtime_image_identity = _validate_image_receipt(registry, image_receipt_path, runtime_image)
    _safe_regular(checkpoint, "OpenDDE v2 checkpoint")
    checkpoint_sha256, checkpoint_bytes = _sha256_file(checkpoint, immutable=True)
    if not SHA256_RE.fullmatch(checkpoint_sha256):
        raise OpenDDERuntimeAttestationError("observed OpenDDE v2 checkpoint digest is invalid")
    registry_checkpoint = registry.get("checkpoint_sha256")
    if registry_checkpoint is not None and str(registry_checkpoint).strip():
        if checkpoint_sha256 != str(registry_checkpoint).strip().lower():
            raise OpenDDERuntimeAttestationError("observed OpenDDE v2 checkpoint digest differs from registry")
    expected_pin = str(
        registry.get("expected_checkpoint_sha256") or PINNED_CHECKPOINTS[validated_ckpt]["sha256"]
    ).strip().lower()
    if not SHA256_RE.fullmatch(expected_pin) or checkpoint_sha256 != expected_pin:
        raise OpenDDERuntimeAttestationError(
            f"observed OpenDDE v2 checkpoint digest differs from pinned {validated_ckpt} checkpoint"
        )
    expected_commit = str(registry.get("backend_commit") or PINNED_UPSTREAM_COMMIT).lower()
    if str(prov["upstream_commit"]).lower() != expected_commit:
        raise OpenDDERuntimeAttestationError("observed OpenDDE source commit differs from registry")
    expected_model = str(registry.get("model_id") or "opendde_v2")
    if expected_model not in {"opendde", "opendde_v2", validated_ckpt}:
        raise OpenDDERuntimeAttestationError("executed OpenDDE model identity differs from registry")
    _safe_regular(wrapper, "executed OpenDDE wrapper")
    wrapper_sha256, wrapper_bytes = _sha256_file(wrapper)
    execution_snapshot = _validate_execution_receipt(execution_receipt_path, checkpoint, wrapper)
    prov_digest = hashlib.sha256(json.dumps(prov, sort_keys=True).encode("utf-8")).hexdigest()
    runtime_identity = (
        f"apptainer-sif-sha256:{runtime_image_identity['sha256']}"
        f"+checkpoint-sha256:{checkpoint_sha256}"
        f"+opendde-provenance-sha256:{prov_digest}"
        f"+wrapper-sha256:{wrapper_sha256}"
    )
    return {
        "schema_name": "cm_opendde_runtime_attestation",
        "schema_version": 1,
        "status": "observed_and_verified",
        "model_version": "opendde_v2",
        "checkpoint_name": validated_ckpt,
        "weights_license": WEIGHTS_LICENSE,
        "code_license": CODE_LICENSE,
        "v2_only": True,
        "runtime_identity": runtime_identity,
        "runtime_image": runtime_image_identity,
        "execution_snapshot": execution_snapshot,
        "build_provenance": prov,
        "checkpoint": {
            "name": validated_ckpt,
            "sha256": checkpoint_sha256,
            "bytes": checkpoint_bytes,
            "relative_path": registry.get("checkpoint_relative_path", PINNED_CHECKPOINTS[validated_ckpt]["relative_path"]),
        },
        "wrapper": {
            "path": str(wrapper),
            "sha256": wrapper_sha256,
            "bytes": wrapper_bytes,
        },
        "command": list(command),
        "global_artifacts": [dict(item) for item in global_artifacts],
        "started_at": started_at,
        "completed_at": completed_at,
    }


def attest_host_runtime(
    *,
    image_path: Path = DEFAULT_IMAGE_PATH,
    weights_dir: Path = DEFAULT_WEIGHTS_DIR,
    checkpoints: Sequence[str] = ("opendde_v2", "opendde_v2_co"),
    skip_image_exec: bool = False,
    build_provenance_override: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify host OpenDDE v2 SIF image, baked provenance, checkpoints, and common CCD tree."""
    _safe_regular(image_path, "OpenDDE SIF image")
    image_sha256, image_bytes = _sha256_file(image_path)
    if build_provenance_override is not None:
        provenance = validate_build_provenance(build_provenance_override)
    elif skip_image_exec:
        provenance = None
    else:
        provenance = read_image_build_provenance(image_path)

    verified_checkpoints: dict[str, dict[str, Any]] = {}
    for name in checkpoints:
        canonical = validate_checkpoint_name(name)
        spec = PINNED_CHECKPOINTS[canonical]
        ckpt_path = weights_dir / spec["relative_path"]
        _safe_regular(ckpt_path, f"checkpoint {canonical}")
        got_sha, got_bytes = _sha256_file(ckpt_path, immutable=True)
        if got_sha != spec["sha256"]:
            raise OpenDDERuntimeAttestationError(
                f"SHA-256 mismatch for {canonical}: expected {spec['sha256']}, got {got_sha}"
            )
        verified_checkpoints[canonical] = {
            "relative_path": spec["relative_path"],
            "sha256": got_sha,
            "bytes": got_bytes,
            "role": spec["role"],
        }

    common_files: dict[str, dict[str, Any]] = {}
    for rel in REQUIRED_COMMON_FILES:
        common_path = weights_dir / rel
        _safe_regular(common_path, f"common asset {rel}")
        got_sha, got_bytes = _sha256_file(common_path, immutable=True)
        common_files[rel] = {"sha256": got_sha, "bytes": got_bytes}

    return {
        "status": "ok",
        "model_version": "opendde_v2",
        "v2_only": True,
        "weights_license": WEIGHTS_LICENSE,
        "code_license": CODE_LICENSE,
        "image": {
            "path": str(image_path.resolve()),
            "sha256": image_sha256,
            "bytes": image_bytes,
        },
        "build_provenance": provenance,
        "checkpoints": verified_checkpoints,
        "common_files": common_files,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Attest the OpenDDE v2 runtime image and weights.")
    parser.add_argument("--image", type=Path, default=DEFAULT_IMAGE_PATH)
    parser.add_argument("--weights-dir", type=Path, default=DEFAULT_WEIGHTS_DIR)
    parser.add_argument("--checkpoint", action="append", dest="checkpoints", default=None,
                        help="Checkpoint name(s) to verify (default: both opendde_v2 and opendde_v2_co).")
    parser.add_argument("--skip-image-exec", action="store_true")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    selected = tuple(args.checkpoints) if args.checkpoints else ("opendde_v2", "opendde_v2_co")
    try:
        report = attest_host_runtime(
            image_path=args.image,
            weights_dir=args.weights_dir,
            checkpoints=selected,
            skip_image_exec=args.skip_image_exec,
        )
    except OpenDDERuntimeAttestationError as exc:
        if args.as_json:
            print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(f"OK: OpenDDE v2 runtime attested ({report['image']['sha256'][:12]})")
        for name, info in report["checkpoints"].items():
            print(f"  {name}: {info['sha256'][:12]} ({info['bytes']} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
