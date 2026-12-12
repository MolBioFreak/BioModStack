#!/usr/bin/env python3
"""Attest BioEmu2 container runtime, CUDA arch coverage, weights, and offline GPU sampling."""

from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timezone
import gc
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import stat
import sys
import sysconfig
import tempfile
import time
from typing import Any, Iterator, Mapping, Sequence

SCHEMA_NAME = "bms_bioemu2_runtime_attestation"
SCHEMA_VERSION = 1
PROVENANCE_SCHEMA_NAME = "bms_bioemu2_build_provenance"
DEFAULT_PROVENANCE_PATH = Path("/opt/bioemu2/BUILD_PROVENANCE.json")

UPSTREAM_REPO = "https://github.com/microsoft/bioemu2"
UPSTREAM_TAG = "v0.1.0rc0"
UPSTREAM_COMMIT = "0d58383376d717fa0192ac02629256f8aeda095a"
UPSTREAM_VERSION = "0.1.0rc0"
HF_WEIGHTS_REPO = "microsoft/bioemu2"
HF_WEIGHTS_REVISION = "dd4b0c1b69984b68edcb6200a544213be4d75242"
PINNED_CUEQ_VERSION = "0.11.1"

REQUIRED_CUDA_ARCHES: tuple[str, ...] = (
    "sm_75",
    "sm_80",
    "sm_86",
    "sm_90",
    "sm_100",
    "sm_120",
)

FORBIDDEN_DEV_VIZ_PACKAGES: tuple[str, ...] = (
    "pytest",
    "matplotlib",
    "playwright",
    "py3Dmol",
    "ipykernel",
    "pre-commit",
)

EXPECTED_WEIGHT_FILES: dict[str, dict[str, Any]] = {
    "checkpoint.ckpt": {
        "bytes": 2047661181,
        "sha256": "3b4ba9236b7b458f47b40b694847b6bb4110c744becd6d2c53de7b1d04c07a81",
    },
    "config.yaml": {
        "bytes": 1672,
        "sha256": "90326e3b77e524420f5aad68a777355ecbbbe07bc006ddf88f7ee921b0f772e3",
    },
}

SMOKE_TARGETS: dict[str, dict[str, Any]] = {
    "1ubq_76": {
        "name": "1ubq_76",
        "label": "Human ubiquitin (1UBQ, 76 aa)",
        "sequence": "MQIFVKTLTGKTITLEVEPSDTIENVKAKIQDKEGIPPDQQRLIFAGKQLEDGRTLSDYNIQKESTLHLVLRLRGG",
    },
    "tim_247": {
        "name": "tim_247",
        "label": "Triosephosphate isomerase (1YPI, 247 aa)",
        "sequence": (
            "ARTFFVGGNFKLNGSKQSIKEIVERLNTASIPENVEVVICPPATYLDYSVSLVKKPQVTVGAQNAYLKASGAFTGENSVDQIKD"
            "VGAKWVILGHSERRSYFHEDDKFIADKTKFALGQGVGVILCIGETLEEKKAGKTLDVVERQLNAVLEEVKDWTNVVVAYEPVWA"
            "IGTGLAATPEDAQDIHASIRKFLASKLGDKAASELRILYGGSANGSNAVTFKDKADVDGFLVGGASLKPEFVDIINSRN"
        ),
    },
}

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
VALID_PHYSICALITY_STATUSES = frozenset({"passed", "rejected", "not_checked"})


def parse_arch_flags(raw: str | Sequence[str] | None) -> list[str]:
    """Normalize torch._C._cuda_getArchFlags() output into an ordered deduplicated token list."""
    if raw is None:
        return []
    if isinstance(raw, str):
        tokens = [tok.strip() for tok in raw.replace(",", " ").split() if tok.strip()]
    else:
        tokens = []
        for item in raw:
            for tok in str(item).replace(",", " ").split():
                if tok.strip():
                    tokens.append(tok.strip())
    seen: set[str] = set()
    ordered: list[str] = []
    for token in tokens:
        if token not in seen:
            seen.add(token)
            ordered.append(token)
    return ordered


def check_arch_coverage(
    arch_flags: str | Sequence[str] | None,
    required: Sequence[str] = REQUIRED_CUDA_ARCHES,
) -> dict[str, Any]:
    """Verify that compiled CUDA arch flags cover every required SM target."""
    observed = parse_arch_flags(arch_flags)
    observed_set = set(observed)
    required_list = list(required)
    missing = [arch for arch in required_list if arch not in observed_set]
    return {
        "ok": len(missing) == 0,
        "observed": observed,
        "required": required_list,
        "missing": missing,
    }


def check_offline_env(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Verify Hugging Face offline enforcement flags are set in the container environment."""
    env = os.environ if environ is None else environ
    hf_offline = str(env.get("HF_HUB_OFFLINE", "")).strip()
    tf_offline = str(env.get("TRANSFORMERS_OFFLINE", "")).strip()
    ok = hf_offline == "1" and tf_offline == "1"
    return {
        "ok": ok,
        "HF_HUB_OFFLINE": hf_offline,
        "TRANSFORMERS_OFFLINE": tf_offline,
    }


def validate_build_provenance(
    provenance: Mapping[str, Any],
    *,
    expected_commit: str = UPSTREAM_COMMIT,
    expected_version: str = UPSTREAM_VERSION,
    required_arches: Sequence[str] = REQUIRED_CUDA_ARCHES,
) -> dict[str, Any]:
    """Validate parsed /opt/bioemu2/BUILD_PROVENANCE.json structure and pinned values."""
    errors: list[str] = []
    if not isinstance(provenance, Mapping):
        return {"ok": False, "errors": ["provenance payload must be a JSON object"]}
    if provenance.get("schema_name") != PROVENANCE_SCHEMA_NAME:
        errors.append(f"unexpected schema_name: {provenance.get('schema_name')!r}")
    if provenance.get("schema_version") != 1:
        errors.append(f"unexpected schema_version: {provenance.get('schema_version')!r}")
    commit = str(provenance.get("upstream_commit", ""))
    if not COMMIT_RE.fullmatch(commit) or commit != expected_commit:
        errors.append(f"upstream_commit mismatch: got {commit!r}, expected {expected_commit!r}")
    if provenance.get("upstream_repo") != UPSTREAM_REPO:
        errors.append(f"unexpected upstream_repo: {provenance.get('upstream_repo')!r}")
    if provenance.get("upstream_tag") != UPSTREAM_TAG:
        errors.append(f"unexpected upstream_tag: {provenance.get('upstream_tag')!r}")
    if provenance.get("hf_weights_revision") != HF_WEIGHTS_REVISION:
        errors.append("hf_weights_revision mismatch")
    if provenance.get("extras_installed") != []:
        errors.append(f"expected no optional extras installed, got {provenance.get('extras_installed')!r}")
    packages = provenance.get("packages")
    if not isinstance(packages, Mapping):
        errors.append("packages map is missing")
    else:
        if packages.get("bioemu2") != expected_version:
            errors.append(
                f"bioemu2 package version mismatch: got {packages.get('bioemu2')!r}, expected {expected_version!r}"
            )
        for pkg in (
            "cuequivariance",
            "cuequivariance-torch",
            "cuequivariance-ops-cu12",
            "cuequivariance-ops-torch-cu12",
        ):
            if packages.get(pkg) != PINNED_CUEQ_VERSION:
                errors.append(f"{pkg} mismatch: got {packages.get(pkg)!r}, expected {PINNED_CUEQ_VERSION!r}")
    lock_sha = str(provenance.get("requirements_lock_sha256", ""))
    if not SHA256_RE.fullmatch(lock_sha):
        errors.append("requirements_lock_sha256 is missing or malformed")
    arch_check = check_arch_coverage(provenance.get("cuda_arch_flags"), required=required_arches)
    if not arch_check["ok"]:
        errors.append(f"provenance cuda_arch_flags missing: {arch_check['missing']}")
    if provenance.get("cuequivariance_packages_installed") is not True and provenance.get("cuequivariance_enabled") is not True:
        errors.append("cuequivariance_packages_installed must be true")
    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "arch_coverage": arch_check,
    }


def sha256_file(path: Path) -> tuple[str, int]:
    """Compute SHA256 hex digest and exact byte length of a regular file."""
    resolved = path.resolve(strict=True)
    st = os.stat(resolved)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"Not a regular file: {path}")
    digest = hashlib.sha256()
    total = 0
    with open(resolved, "rb") as handle:
        while True:
            chunk = handle.read(4 * 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def verify_weight_files(
    checkpoint_dir: Path,
    expected: Mapping[str, Mapping[str, Any]] = EXPECTED_WEIGHT_FILES,
    *,
    check_hash: bool = True,
) -> dict[str, Any]:
    """Verify staged BioEmu2 weight files against expected byte sizes and SHA256 digests."""
    root = Path(checkpoint_dir)
    files_report: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    for filename, spec in expected.items():
        target = root / filename
        entry: dict[str, Any] = {
            "path": str(target),
            "exists": target.is_file(),
            "expected_bytes": int(spec["bytes"]),
            "expected_sha256": str(spec["sha256"]),
        }
        if not target.is_file():
            entry["ok"] = False
            entry["error"] = "file_missing"
            errors.append(f"missing weight file: {filename}")
            files_report[filename] = entry
            continue
        st = target.stat()
        mode_bits = stat.S_IMODE(st.st_mode)
        entry["mode_octal"] = oct(mode_bits)
        entry["read_only"] = (mode_bits & 0o222) == 0
        if check_hash:
            actual_sha, actual_bytes = sha256_file(target)
            entry["actual_bytes"] = actual_bytes
            entry["actual_sha256"] = actual_sha
            size_ok = actual_bytes == entry["expected_bytes"]
            sha_ok = actual_sha == entry["expected_sha256"]
            entry["size_ok"] = size_ok
            entry["sha256_ok"] = sha_ok
            entry["ok"] = size_ok and sha_ok
            if not size_ok:
                errors.append(f"{filename}: size {actual_bytes} != expected {entry['expected_bytes']}")
            if not sha_ok:
                errors.append(f"{filename}: sha256 {actual_sha} != expected {entry['expected_sha256']}")
        else:
            actual_bytes = st.st_size
            entry["actual_bytes"] = actual_bytes
            entry["actual_sha256"] = None
            size_ok = actual_bytes == entry["expected_bytes"]
            entry["size_ok"] = size_ok
            entry["sha256_ok"] = None
            entry["ok"] = size_ok
            if not size_ok:
                errors.append(f"{filename}: size {actual_bytes} != expected {entry['expected_bytes']}")
        files_report[filename] = entry
    return {
        "ok": len(errors) == 0,
        "checkpoint_dir": str(root),
        "hash_verified": check_hash,
        "files": files_report,
        "errors": errors,
    }


def parse_physicality_json(path: Path) -> dict[str, Any]:
    """Parse and validate BioEmu2 physicality.json without synthetic summaries."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("physicality.json must be a JSON array")
    status_counts = {"passed": 0, "rejected": 0, "not_checked": 0}
    records: list[dict[str, Any]] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise ValueError(f"physicality.json entry {idx} must be an object")
        frame = item.get("frame")
        status = item.get("status")
        reason = item.get("reason")
        if not isinstance(frame, int) or frame != idx:
            raise ValueError(f"physicality.json entry {idx} has unexpected frame index {frame!r}")
        if status not in VALID_PHYSICALITY_STATUSES:
            raise ValueError(f"physicality.json entry {idx} has invalid status {status!r}")
        if reason is not None and not isinstance(reason, str):
            raise ValueError(f"physicality.json entry {idx} has non-string reason {reason!r}")
        status_counts[status] += 1
        records.append({"frame": frame, "status": status, "reason": reason})
    return {
        "frame_count": len(records),
        "status_counts": status_counts,
        "records": records,
    }


def validate_smoke_outputs(out_dir: Path, expected_frames: int) -> dict[str, Any]:
    """Validate topology.cif, samples.xtc, physicality.json, and system.yaml on disk."""
    root = Path(out_dir)
    required_files = ("topology.cif", "samples.xtc", "physicality.json", "system.yaml")
    artifacts: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    for name in required_files:
        target = root / name
        exists = target.is_file()
        size = target.stat().st_size if exists else 0
        artifacts[name] = {"path": str(target), "exists": exists, "bytes": size}
        if not exists:
            errors.append(f"missing artifact: {name}")
        elif size <= 0:
            errors.append(f"empty artifact: {name}")
    physicality_summary: dict[str, Any] | None = None
    phys_path = root / "physicality.json"
    if phys_path.is_file() and phys_path.stat().st_size > 0:
        try:
            physicality_summary = parse_physicality_json(phys_path)
            if physicality_summary["frame_count"] != expected_frames:
                errors.append(
                    f"physicality frame_count {physicality_summary['frame_count']} != expected {expected_frames}"
                )
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            errors.append(f"invalid physicality.json: {exc}")
    return {
        "ok": len(errors) == 0,
        "artifacts": artifacts,
        "physicality": physicality_summary,
        "errors": errors,
    }


def evaluate_attestation(
    report: Mapping[str, Any],
    *,
    require_gpu: bool = True,
    require_weights: bool = False,
    require_smoke: bool = False,
) -> tuple[bool, list[str]]:
    """Evaluate an attestation report dict and return (ok, failures)."""
    failures: list[str] = []
    prov = report.get("build_provenance_check")
    if not isinstance(prov, Mapping) or not prov.get("ok"):
        failures.append("build_provenance_check failed")
    offline = report.get("offline_env")
    if not isinstance(offline, Mapping) or not offline.get("ok"):
        failures.append("offline_env failed (HF_HUB_OFFLINE and TRANSFORMERS_OFFLINE must be 1)")
    runtime = report.get("runtime")
    if not isinstance(runtime, Mapping):
        failures.append("runtime section missing")
    else:
        arch_cov = runtime.get("arch_coverage")
        if not isinstance(arch_cov, Mapping) or not arch_cov.get("ok"):
            failures.append(f"cuda arch coverage failed: {arch_cov}")
        if runtime.get("bioemu2_version") != UPSTREAM_VERSION:
            failures.append(f"unexpected bioemu2_version: {runtime.get('bioemu2_version')!r}")
        pkgs = runtime.get("packages") or {}
        for cueq_pkg in (
            "cuequivariance",
            "cuequivariance-torch",
            "cuequivariance-ops-cu12",
            "cuequivariance-ops-torch-cu12",
        ):
            if pkgs.get(cueq_pkg) != PINNED_CUEQ_VERSION:
                failures.append(f"{cueq_pkg} version mismatch: {pkgs.get(cueq_pkg)!r} != {PINNED_CUEQ_VERSION!r}")
        if require_gpu and runtime.get("has_cueq") is not True:
            failures.append("BioEmu2 HAS_CUEQ is not True (requires --nv CUDA driver)")
        forbidden = runtime.get("forbidden_packages_found") or []
        if forbidden:
            failures.append(f"forbidden dev/viz packages present: {forbidden}")
        triton_prereqs = runtime.get("triton_jit_prerequisites")
        if not isinstance(triton_prereqs, Mapping) or not triton_prereqs.get("ok"):
            failures.append("triton_jit_prerequisites failed (Python.h or gcc missing)")
    if require_gpu:
        gpu = report.get("gpu_cueq_smoke")
        if not isinstance(gpu, Mapping) or not gpu.get("ok"):
            failures.append("gpu_cueq_smoke failed")
    if require_weights:
        weights = report.get("weights")
        if not isinstance(weights, Mapping) or not weights.get("ok"):
            failures.append("weights verification failed")
    if require_smoke:
        smoke = report.get("offline_equilibrium_smoke")
        if not isinstance(smoke, Mapping) or not smoke.get("ok"):
            failures.append("offline_equilibrium_smoke failed")
    return len(failures) == 0, failures


@contextlib.contextmanager
def _block_inet_sockets() -> Iterator[list[str]]:
    """Block outbound AF_INET/AF_INET6 socket connections during offline attestation."""
    blocked: list[str] = []
    orig_connect = socket.socket.connect
    orig_connect_ex = socket.socket.connect_ex

    def _guarded_connect(self: socket.socket, address: Any) -> Any:
        if self.family in (socket.AF_INET, socket.AF_INET6):
            blocked.append(f"connect:{address!r}")
            raise RuntimeError(f"Outbound network blocked during offline BioEmu2 attestation: {address!r}")
        return orig_connect(self, address)

    def _guarded_connect_ex(self: socket.socket, address: Any) -> Any:
        if self.family in (socket.AF_INET, socket.AF_INET6):
            blocked.append(f"connect_ex:{address!r}")
            raise RuntimeError(f"Outbound network blocked during offline BioEmu2 attestation: {address!r}")
        return orig_connect_ex(self, address)

    socket.socket.connect = _guarded_connect  # type: ignore[method-assign]
    socket.socket.connect_ex = _guarded_connect_ex  # type: ignore[method-assign]
    try:
        yield blocked
    finally:
        socket.socket.connect = orig_connect  # type: ignore[method-assign]
        socket.socket.connect_ex = orig_connect_ex  # type: ignore[method-assign]


def collect_runtime_info(
    provenance_path: Path = DEFAULT_PROVENANCE_PATH,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Inspect installed BioEmu2, PyTorch, CUDA arch flags, cuEquivariance, and build provenance."""
    import torch
    import bioemu2
    from bioemu2.biomoa.ops.triangle_multiplication import HAS_CUEQ

    prov_data: dict[str, Any] = {}
    prov_check: dict[str, Any]
    if provenance_path.is_file():
        try:
            prov_data = json.loads(provenance_path.read_text(encoding="utf-8"))
            prov_check = validate_build_provenance(prov_data)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            prov_check = {"ok": False, "errors": [f"failed to read provenance: {exc}"]}
    else:
        prov_check = {"ok": False, "errors": [f"missing provenance file: {provenance_path}"]}

    raw_arch_flags = torch._C._cuda_getArchFlags() if hasattr(torch._C, "_cuda_getArchFlags") else ""
    arch_coverage = check_arch_coverage(raw_arch_flags)
    arch_list = list(torch.cuda.get_arch_list()) if hasattr(torch.cuda, "get_arch_list") else []

    package_versions: dict[str, str] = {}
    for name in (
        "bioemu2",
        "torch",
        "triton",
        "cuequivariance",
        "cuequivariance-torch",
        "cuequivariance-ops-cu12",
        "cuequivariance-ops-torch-cu12",
        "nvidia-cuda-runtime-cu12",
        "nvidia-cublas-cu12",
        "nvidia-cudnn-cu12",
        "nvidia-nvjitlink-cu12",
        "numpy",
        "scipy",
        "mdtraj",
        "openmm",
        "biopython",
        "biotite",
        "rdkit",
        "huggingface-hub",
    ):
        try:
            package_versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            pass

    forbidden_found: list[str] = []
    for name in FORBIDDEN_DEV_VIZ_PACKAGES:
        try:
            importlib.metadata.version(name)
            forbidden_found.append(name)
        except importlib.metadata.PackageNotFoundError:
            continue

    include_dir = sysconfig.get_path("include")
    python_h = Path(include_dir) / "Python.h" if include_dir else None
    gcc_path = shutil.which("gcc")
    triton_prereqs = {
        "ok": bool(python_h and python_h.is_file() and gcc_path),
        "python_h": str(python_h) if python_h else None,
        "python_h_exists": bool(python_h and python_h.is_file()),
        "gcc": gcc_path,
    }

    runtime_info = {
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
        "bioemu2_version": package_versions.get("bioemu2"),
        "bioemu2_file": str(Path(bioemu2.__file__).resolve()),
        "torch_version": torch.__version__,
        "torch_cuda_version": torch.version.cuda,
        "cudnn_version": torch.backends.cudnn.version(),
        "cuda_is_built": bool(torch.backends.cuda.is_built()),
        "raw_arch_flags": raw_arch_flags,
        "arch_list": arch_list,
        "arch_coverage": arch_coverage,
        "has_cueq": bool(HAS_CUEQ),
        "packages": package_versions,
        "forbidden_packages_found": forbidden_found,
        "triton_jit_prerequisites": triton_prereqs,
        "provenance_path": str(provenance_path),
    }
    return runtime_info, prov_data, prov_check


def run_cueq_gpu_smoke() -> dict[str, Any]:
    """Execute cuEquivariance triangle multiplication kernels on the active CUDA device."""
    import torch
    import cuequivariance_torch as cueq_torch
    from bioemu2.biomoa.ops.triangle_multiplication import TriangleMultiplicationCueq

    if not torch.cuda.is_available():
        return {"ok": False, "error": "CUDA device not available"}
    device = torch.device("cuda:0")
    props = torch.cuda.get_device_properties(device)
    major, minor = torch.cuda.get_device_capability(device)
    results: dict[str, Any] = {
        "ok": False,
        "device_name": props.name,
        "compute_capability": f"{major}.{minor}",
        "sm": f"sm_{10 * major + minor}",
        "total_vram_mib": round(props.total_memory / (1024 * 1024), 2),
        "kernels": [],
    }
    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats(device)
    for direction in ("outgoing", "incoming"):
        for dtype_name, dtype in (("bfloat16", torch.bfloat16), ("float32", torch.float32)):
            t0 = time.perf_counter()
            x = torch.randn(1, 64, 64, 128, device=device, dtype=dtype)
            mask = torch.ones(1, 64, 64, device=device, dtype=torch.bool)
            layer = TriangleMultiplicationCueq(dim=128, mode=direction, matmul_precision="ieee").to(
                device=device, dtype=dtype
            )
            with torch.no_grad():
                out = layer(x, mask)
            torch.cuda.synchronize(device)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            finite = bool(torch.isfinite(out).all().item())
            results["kernels"].append(
                {
                    "op": "TriangleMultiplicationCueq",
                    "direction": direction,
                    "dtype": dtype_name,
                    "shape": list(out.shape),
                    "finite": finite,
                    "elapsed_ms": elapsed_ms,
                }
            )
            if not finite or tuple(out.shape) != (1, 64, 64, 128):
                results["error"] = f"invalid output for {direction}/{dtype_name}"
                return results
            del x, mask, layer, out
    t0 = time.perf_counter()
    x = torch.randn(1, 32, 32, 128, device=device, dtype=torch.bfloat16)
    m = torch.ones(1, 32, 32, device=device, dtype=torch.bool)
    ones = torch.ones(128, device=device, dtype=torch.bfloat16)
    zeros = torch.zeros(128, device=device, dtype=torch.bfloat16)
    w_in = torch.randn(256, 128, device=device, dtype=torch.bfloat16) * 0.02
    w_out = torch.randn(128, 128, device=device, dtype=torch.bfloat16) * 0.02
    with torch.no_grad():
        direct = cueq_torch.triangle_multiplicative_update(
            x,
            direction="outgoing",
            mask=m,
            norm_in_weight=ones,
            norm_in_bias=zeros,
            p_in_weight=w_in,
            g_in_weight=w_in,
            norm_out_weight=ones,
            norm_out_bias=zeros,
            p_out_weight=w_out,
            g_out_weight=w_out,
            precision="ieee",
        )
    torch.cuda.synchronize(device)
    results["kernels"].append(
        {
            "op": "cueq_torch.triangle_multiplicative_update",
            "direction": "outgoing",
            "dtype": "bfloat16",
            "shape": list(direct.shape),
            "finite": bool(torch.isfinite(direct).all().item()),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    )
    results["peak_vram_allocated_mib"] = round(torch.cuda.max_memory_allocated(device) / (1024 * 1024), 2)
    results["peak_vram_reserved_mib"] = round(torch.cuda.max_memory_reserved(device) / (1024 * 1024), 2)
    del x, m, ones, zeros, w_in, w_out, direct
    gc.collect()
    torch.cuda.empty_cache()
    results["ok"] = all(item["finite"] for item in results["kernels"])
    return results


def run_offline_equilibrium_smoke(
    *,
    checkpoint_path: Path,
    targets: Sequence[str],
    precisions: Sequence[str],
    num_samples: int = 2,
    batch_size: int | None = None,
    num_steps: int | None = None,
    seed: int = 42,
    matmul_precision: str = "high",
    out_root: Path | None = None,
) -> dict[str, Any]:
    """Run offline BioEmu2 equilibrium sampling across targets and precisions, measuring peak VRAM."""
    import mdtraj
    import numpy as np
    import torch
    from bioemu2 import EmuSession, MSA, System, load_model
    from bioemu2.data_interface import Protein
    from bioemu2.physicality import PhysicalityFilterMode
    from bioemu2.sampling import sampler_from_preset, write_sampling_output, write_sampling_system

    if not torch.cuda.is_available():
        return {"ok": False, "error": "CUDA device not available", "runs": []}
    device = torch.device("cuda:0")
    resolved_batch_size = num_samples if batch_size is None else batch_size
    runs: list[dict[str, Any]] = []
    overall_ok = True

    temp_ctx: contextlib.AbstractContextManager[Any]
    if out_root is None:
        temp_ctx = tempfile.TemporaryDirectory(prefix="bioemu2-attest-smoke-")
    else:
        Path(out_root).mkdir(parents=True, exist_ok=True)
        temp_ctx = contextlib.nullcontext(str(out_root))

    with temp_ctx as base_dir_str:
        base_dir = Path(base_dir_str)
        with _block_inet_sockets() as blocked_attempts:
            for precision in precisions:
                gc.collect()
                torch.cuda.empty_cache()
                torch.cuda.reset_peak_memory_stats(device)
                t_load0 = time.perf_counter()
                model = load_model(
                    checkpoint_path=checkpoint_path,
                    device=device,
                    precision=precision,
                    matmul_precision=matmul_precision,
                )
                torch.cuda.synchronize(device)
                load_time_s = round(time.perf_counter() - t_load0, 3)
                model_vram_allocated_mib = round(
                    torch.cuda.memory_allocated(device) / (1024 * 1024), 2
                )
                for target_key in targets:
                    if target_key not in SMOKE_TARGETS:
                        raise ValueError(
                            f"Unknown smoke target {target_key!r}; choose from {sorted(SMOKE_TARGETS)}"
                        )
                    spec = SMOKE_TARGETS[target_key]
                    seq = str(spec["sequence"])
                    run_dir = base_dir / f"{target_key}_{precision.replace('-', '_')}"
                    run_dir.mkdir(parents=True, exist_ok=True)
                    system = System(entities=[Protein(sequence=seq, asym_ids=["A"])])
                    msa = MSA({"A": f">query\n{seq}\n"})
                    sampler = sampler_from_preset(
                        "edm",
                        mode="equilibrium",
                        num_steps=num_steps,
                    )
                    actual_steps = getattr(sampler, "num_steps", num_steps)
                    gc.collect()
                    torch.cuda.empty_cache()
                    torch.cuda.reset_peak_memory_stats(device)
                    t0 = time.perf_counter()
                    session = EmuSession(system, model=model, mode="equilibrium", msa=msa)
                    t_embed0 = time.perf_counter()
                    _ = session._get_embedding()
                    torch.cuda.synchronize(device)
                    embed_time_s = round(time.perf_counter() - t_embed0, 3)
                    embed_peak_alloc_mib = round(
                        torch.cuda.max_memory_allocated(device) / (1024 * 1024), 2
                    )
                    embed_peak_res_mib = round(
                        torch.cuda.max_memory_reserved(device) / (1024 * 1024), 2
                    )
                    t_sample0 = time.perf_counter()
                    traj = session.sample(
                        num_samples=num_samples,
                        batch_size=resolved_batch_size,
                        sampler=sampler,
                        seed=seed,
                        progress=False,
                    )
                    torch.cuda.synchronize(device)
                    sample_time_s = round(time.perf_counter() - t_sample0, 3)
                    write_sampling_system(system, mode="equilibrium", contacts=None, out=run_dir)
                    write_sampling_output(
                        traj,
                        system=system,
                        mode="equilibrium",
                        contacts=None,
                        out=run_dir,
                        physicality_filter=PhysicalityFilterMode.HIGH_QUALITY,
                    )
                    wall_time_s = round(time.perf_counter() - t0, 3)
                    peak_alloc_mib = round(
                        torch.cuda.max_memory_allocated(device) / (1024 * 1024), 2
                    )
                    peak_res_mib = round(
                        torch.cuda.max_memory_reserved(device) / (1024 * 1024), 2
                    )
                    output_check = validate_smoke_outputs(run_dir, expected_frames=num_samples)
                    reloaded = mdtraj.load(
                        str(run_dir / "samples.xtc"),
                        top=str(run_dir / "topology.cif"),
                    )
                    coords_finite = bool(np.isfinite(reloaded.xyz).all())
                    frame_match = reloaded.n_frames == num_samples
                    run_ok = bool(output_check["ok"] and coords_finite and frame_match and not blocked_attempts)
                    if not run_ok:
                        overall_ok = False
                    runs.append(
                        {
                            "ok": run_ok,
                            "target": target_key,
                            "target_label": spec["label"],
                            "sequence_length": len(seq),
                            "precision": precision,
                            "matmul_precision": matmul_precision,
                            "num_samples": num_samples,
                            "batch_size": resolved_batch_size,
                            "num_steps": actual_steps,
                            "seed": seed,
                            "load_time_s": load_time_s,
                            "embed_time_s": embed_time_s,
                            "sample_time_s": sample_time_s,
                            "wall_time_s": wall_time_s,
                            "model_vram_allocated_mib": model_vram_allocated_mib,
                            "embed_peak_vram_allocated_mib": embed_peak_alloc_mib,
                            "embed_peak_vram_reserved_mib": embed_peak_res_mib,
                            "peak_vram_allocated_mib": peak_alloc_mib,
                            "peak_vram_reserved_mib": peak_res_mib,
                            "reloaded_frames": reloaded.n_frames,
                            "reloaded_atoms": reloaded.n_atoms,
                            "coords_finite": coords_finite,
                            "artifacts": output_check["artifacts"],
                            "physicality": output_check["physicality"],
                            "errors": output_check["errors"],
                        }
                    )
                    del session, traj, reloaded
                    gc.collect()
                    torch.cuda.empty_cache()
                del model
                gc.collect()
                torch.cuda.empty_cache()
        blocked_snapshot = list(blocked_attempts)
    return {
        "ok": overall_ok and len(blocked_snapshot) == 0,
        "network_guard_active": True,
        "blocked_network_attempts": blocked_snapshot,
        "runs": runs,
    }


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}"
    with open(tmp, "wb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Emit JSON report to stdout.")
    parser.add_argument("--output", type=Path, default=None, help="Optional path to write JSON report atomically.")
    parser.add_argument(
        "--provenance-path",
        type=Path,
        default=DEFAULT_PROVENANCE_PATH,
        help="Path to baked BUILD_PROVENANCE.json inside the container.",
    )
    parser.add_argument(
        "--checkpoint-dir",
        type=Path,
        default=None,
        help="Path to mounted bioemu2-preview weight directory (contains checkpoint.ckpt and config.yaml).",
    )
    parser.add_argument(
        "--skip-weight-hash",
        action="store_true",
        help="Verify weight byte sizes only instead of rehashing checkpoint.ckpt.",
    )
    parser.add_argument("--skip-gpu", action="store_true", help="Skip live CUDA/cuEquivariance GPU smoke checks.")
    parser.add_argument(
        "--run-smoke",
        action="store_true",
        help="Run offline bioemu2-preview equilibrium sampling smoke checks (requires --checkpoint-dir and GPU).",
    )
    parser.add_argument(
        "--smoke-targets",
        default="1ubq_76,tim_247",
        help=f"Comma-separated smoke targets from {sorted(SMOKE_TARGETS)}.",
    )
    parser.add_argument(
        "--smoke-precisions",
        default="bf16-mixed,32-true",
        help="Comma-separated trunk precisions to benchmark (bf16-mixed,32-true).",
    )
    parser.add_argument("--smoke-num-samples", type=int, default=2, help="Samples per smoke run.")
    parser.add_argument("--smoke-batch-size", type=int, default=None, help="Optional batch size override.")
    parser.add_argument("--smoke-num-steps", type=int, default=None, help="Optional denoising step count override.")
    parser.add_argument("--smoke-seed", type=int, default=42, help="Deterministic RNG seed for smoke runs.")
    parser.add_argument(
        "--smoke-matmul-precision",
        choices=("highest", "high", "medium"),
        default="high",
        help="Float32 matmul precision during denoising.",
    )
    parser.add_argument(
        "--smoke-out-dir",
        type=Path,
        default=None,
        help="Optional directory to keep smoke output artifacts (topology.cif, samples.xtc, physicality.json).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.run_smoke and args.checkpoint_dir is None:
        parser.error("--run-smoke requires --checkpoint-dir")
    if args.run_smoke and args.skip_gpu:
        parser.error("--run-smoke cannot be combined with --skip-gpu")

    offline_env = check_offline_env()
    runtime_info, prov_data, prov_check = collect_runtime_info(args.provenance_path)

    report: dict[str, Any] = {
        "schema_name": SCHEMA_NAME,
        "schema_version": SCHEMA_VERSION,
        "attested_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "offline_env": offline_env,
        "build_provenance": prov_data,
        "build_provenance_check": prov_check,
        "runtime": runtime_info,
        "weights": None,
        "gpu_cueq_smoke": None,
        "offline_equilibrium_smoke": None,
    }

    if args.checkpoint_dir is not None:
        report["weights"] = verify_weight_files(
            args.checkpoint_dir,
            check_hash=not args.skip_weight_hash,
        )

    if not args.skip_gpu:
        report["gpu_cueq_smoke"] = run_cueq_gpu_smoke()

    if args.run_smoke:
        targets = [t.strip() for t in args.smoke_targets.split(",") if t.strip()]
        precisions = [p.strip() for p in args.smoke_precisions.split(",") if p.strip()]
        report["offline_equilibrium_smoke"] = run_offline_equilibrium_smoke(
            checkpoint_path=args.checkpoint_dir / "checkpoint.ckpt",
            targets=targets,
            precisions=precisions,
            num_samples=args.smoke_num_samples,
            batch_size=args.smoke_batch_size,
            num_steps=args.smoke_num_steps,
            seed=args.smoke_seed,
            matmul_precision=args.smoke_matmul_precision,
            out_root=args.smoke_out_dir,
        )

    ok, failures = evaluate_attestation(
        report,
        require_gpu=not args.skip_gpu,
        require_weights=args.checkpoint_dir is not None,
        require_smoke=args.run_smoke,
    )
    report["ok"] = ok
    report["failures"] = failures

    if args.output is not None:
        _write_json_atomic(args.output, report)

    if args.json:
        sys.stdout.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    else:
        status = "PASS" if ok else "FAIL"
        sys.stdout.write(f"BioEmu2 runtime attestation: {status}\n")
        if failures:
            for item in failures:
                sys.stdout.write(f"  - {item}\n")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
