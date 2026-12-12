#!/usr/bin/env python3
"""Canonical BioModStack OpenDDE v2 inference launcher.

Runs inside opendde.sif (both local/Vast Apptainer and Colab udocker) without
duplicating read-only weights:
- Strictly v2-only: accepts `opendde_v2` (default) or `opendde_v2_co`, rejects `opendde_v1`.
- Symlinks pinned read-only weights + common CCD files into a writable task cache root
  so `/opendde_weights` remains strictly read-only and Triton/OpenDDE-Kernel caches
  stay inside writable task/scratch space.
- Supports optional user-supplied templates (`--use-template`) and RNA MSA (`--use-rna-msa`), defaulting false with no local DB search, plus optional `LAYERNORM_TYPE` (`torch` or `fast_layernorm`).
- Supports single-GPU (`opendde pred`) and multi-GPU Context Parallelism
  (`torchrun --standalone --nproc-per-node=N -m runner.batch_inference pred ...`)
  with `OPENDDE_KERNEL`, `OPENDDE_KERNEL_MEMORY_MODE=low_memory`, and
  `OPENDDE_KERNEL_NUMERIC_MODE`.
- Emits `opendde_run_manifest.json` carrying v2 provenance and OpenDDE-v2 Community License.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

CHECKPOINT_FILES: dict[str, str] = {
    "opendde_v2": "checkpoint/opendde_v2.pt",
    "opendde_v2_co": "checkpoint/opendde_v2_co.pt",
}

COMMON_FILES: tuple[str, ...] = (
    "common/components.cif",
    "common/components.cif.rdkit_mol.pkl",
    "common/obsolete_to_successor.json",
    "common/release_date_cache.json",
)

WEIGHTS_LICENSE = "OpenDDE-v2 Community License"
CODE_LICENSE = "Apache-2.0"


def parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise argparse.ArgumentTypeError(f"Invalid boolean value: {value!r}")


def resolve_checkpoint_name(raw: str | None) -> str:
    name = str(raw or "opendde_v2").strip().lower()
    if name in {"opendde_v1", "opendde", "opendde_abag", "opendde.pt", "opendde_abag.pt"} or "v1" in name:
        raise ValueError(
            f"OpenDDE v1 ({raw!r}) is forbidden in BioModStack; use 'opendde_v2' or 'opendde_v2_co'."
        )
    if name not in CHECKPOINT_FILES:
        raise ValueError(
            f"Unknown OpenDDE v2 checkpoint {raw!r}; expected one of {sorted(CHECKPOINT_FILES)}."
        )
    return name


def _safe_symlink(src: Path, dst: Path) -> None:
    if not src.exists():
        raise FileNotFoundError(f"Required OpenDDE v2 weight asset missing: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink() or dst.exists():
        dst.unlink()
    dst.symlink_to(src)


def prepare_writable_cache_root(weights_dir: Path, work_cache: Path, checkpoint_name: str) -> tuple[Path, Path]:
    canonical = resolve_checkpoint_name(checkpoint_name)
    cache_root = work_cache.resolve()
    cache_root.mkdir(parents=True, exist_ok=True)
    ckpt_rel = CHECKPOINT_FILES[canonical]
    _safe_symlink(weights_dir / ckpt_rel, cache_root / ckpt_rel)
    for rel in COMMON_FILES:
        _safe_symlink(weights_dir / rel, cache_root / rel)
    for sub in ("triton", "kernel_cache", "torchinductor", "matplotlib"):
        (cache_root / sub).mkdir(parents=True, exist_ok=True)
    return cache_root, (cache_root / ckpt_rel)


def detect_visible_gpu_count() -> int:
    cvd = os.environ.get("CUDA_VISIBLE_DEVICES")
    if cvd is not None:
        entries = [token.strip() for token in cvd.split(",") if token.strip() and token.strip() not in {"-1", "none", "NoDevFiles"}]
        return len(entries)
    try:
        import torch
        return int(torch.cuda.device_count()) if torch.cuda.is_available() else 0
    except Exception:
        return 0


def detect_visible_gpu_min_compute_capability() -> tuple[int, int] | None:
    try:
        import torch
        if not torch.cuda.is_available():
            return None
        count = int(torch.cuda.device_count())
        if count <= 0:
            return None
        return min(tuple(int(v) for v in torch.cuda.get_device_capability(i)) for i in range(count))
    except Exception:
        return None


def _load_jit_cache_module():
    try:
        from lib import jit_cache as mod
        return mod
    except Exception:
        pass
    candidate = Path(__file__).resolve().parent / "lib" / "jit_cache.py"
    if not candidate.is_file():
        return None
    spec = importlib.util.spec_from_file_location("bms_jit_cache", candidate)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def build_execution_plan(
    args: argparse.Namespace,
    *,
    cache_root: Path,
    checkpoint_path: Path,
    gpu_compute_capability: tuple[int, int] | None = None,
    base_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    checkpoint_name = resolve_checkpoint_name(args.checkpoint)
    cp_size = int(args.cp_size)
    if cp_size < 1 or cp_size > 8:
        raise ValueError(f"opendde_cp_size must be between 1 and 8, got {cp_size}")
    dtype = str(args.dtype or "bf16").strip().lower()
    if dtype not in {"bf16", "fp32"}:
        raise ValueError(f"Unsupported dtype {dtype!r}; expected bf16 or fp32")
    kernel_mode = str(args.kernel_mode or "auto").strip().lower()
    if kernel_mode not in {"auto", "1", "0"}:
        raise ValueError(f"Unsupported kernel_mode {kernel_mode!r}; expected auto, 1, or 0")
    if cp_size > 1 and kernel_mode == "0":
        raise ValueError("Multi-GPU context parallelism (cp_size > 1) requires OPENDDE_KERNEL != 0")
    requested_kernel_mode = kernel_mode
    if cp_size > 1:
        kernel_mode = "1"
    elif kernel_mode == "auto":
        # OpenDDE-Kernel BioIR requires BF16 and rejects FP32. Pre-Ampere GPUs
        # (compute capability < 8.0, e.g. Turing T4 sm_75) also force FP32 inside
        # OpenDDE. Route auto single-GPU FP32 / CC<8 runs to OPENDDE_KERNEL=0
        # so the unmodified OpenDDE FP32 PyTorch path runs cleanly.
        if dtype == "fp32" or (gpu_compute_capability is not None and gpu_compute_capability < (8, 0)):
            kernel_mode = "0"
    numeric_mode = str(args.numeric_mode or "default").strip().lower()
    if numeric_mode not in {"default", "compat"}:
        raise ValueError(f"Unsupported numeric_mode {numeric_mode!r}; expected default or compat")
    triatt = str(args.triatt_kernel or "auto").strip().lower()
    trimul = str(args.trimul_kernel or "auto").strip().lower()
    for label, val in (("triatt_kernel", triatt), ("trimul_kernel", trimul)):
        if val not in {"auto", "cuequivariance", "torch"}:
            raise ValueError(f"Unsupported {label} {val!r}; expected auto, cuequivariance, or torch")

    use_msa = parse_bool(args.use_msa)
    use_template = parse_bool(getattr(args, 'use_template', False))
    use_rna_msa = parse_bool(getattr(args, 'use_rna_msa', False))
    if use_rna_msa and not use_msa:
        raise ValueError('--use-rna-msa true requires --use-msa true (upstream OpenDDE requires global --use_msa true for RNA MSA featurization).')
    layernorm_type = str(getattr(args, 'layernorm_type', 'torch') or 'torch').strip().lower()
    if layernorm_type not in {'torch', 'fast_layernorm'}:
        raise ValueError(f'Unsupported layernorm_type {layernorm_type!r}; expected torch or fast_layernorm')
    enable_cache = parse_bool(args.enable_cache)
    enable_fusion = parse_bool(args.enable_fusion)
    enable_tf32 = parse_bool(args.enable_tf32)
    deterministic = parse_bool(args.deterministic)
    need_atom_conf = parse_bool(args.need_atom_confidence)
    use_tfg = parse_bool(args.use_tfg_guidance)
    low_memory = parse_bool(args.low_memory)

    common_flags = [
        "pred",
        "-i", str(args.input),
        "-o", str(args.out_dir),
        "-n", "opendde_v2",
        "--load_checkpoint_path", str(checkpoint_path),
        "-c", str(int(args.cycle)),
        "-p", str(int(args.step)),
        "-e", str(int(args.sample)),
        "-d", dtype,
        "--device", str(args.device or "auto"),
        "--use_msa", "true" if use_msa else "false",
        "--use_template", "true" if use_template else "false",
        "--use_rna_msa", "true" if use_rna_msa else "false",
        "--trimul_kernel", trimul,
        "--triatt_kernel", triatt,
        "--enable_cache", "true" if enable_cache else "false",
        "--enable_fusion", "true" if enable_fusion else "false",
        "--enable_tf32", "true" if enable_tf32 else "false",
        "--deterministic", "true" if deterministic else "false",
        "--need_atom_confidence", "true" if need_atom_conf else "false",
        "--use_tfg_guidance", "true" if use_tfg else "false",
    ]
    if args.seeds:
        common_flags.extend(["-s", str(args.seeds)])
    for raw_override in (args.tfg_rigid or []):
        token = str(raw_override).strip()
        if token:
            if "=" not in token:
                raise ValueError(f"Invalid --tfg_rigid entry {token!r}; expected KEY=VALUE")
            common_flags.extend(["--tfg_rigid", token])

    if cp_size > 1:
        cmd = [
            str(args.torchrun_bin),
            "--standalone",
            f"--nproc-per-node={cp_size}",
            "-m", "runner.batch_inference",
            *common_flags,
        ]
    else:
        cmd = [str(args.opendde_bin), *common_flags]

    env_source = os.environ if base_env is None else base_env
    jit_effective: dict[str, str] = {}
    jit_report: dict[str, Any] | None = None
    jit_mod = _load_jit_cache_module()
    if jit_mod is not None:
        try:
            _, jit_report = jit_mod.resolve_jit_cache_env(
                env_source,
                private_root=cache_root,
                keys=(
                    "TRITON_CACHE_DIR",
                    "TORCHINDUCTOR_CACHE_DIR",
                    "TORCH_EXTENSIONS_DIR",
                    "MPLCONFIGDIR",
                ),
                ignore_existing_values=("/tmp/triton", "/tmp/bms-torch-extensions"),
            )
            jit_effective = dict(jit_report.get("effective") or {})
        except Exception:
            jit_effective = {}
            jit_report = None

    env_overrides: dict[str, str] = {
        "OPENDDE_ROOT_DIR": str(cache_root),
        "OPENDDE_DATA_ROOT_DIR": str(cache_root),
        "TRITON_CACHE_DIR": jit_effective.get("TRITON_CACHE_DIR", str(cache_root / "triton")),
        "OPENDDE_KERNEL_CACHE_DIR": str(cache_root / "kernel_cache"),
        "OPEN_DDE_KERNEL_CACHE_DIR": str(cache_root / "kernel_cache"),
        "TORCHINDUCTOR_CACHE_DIR": jit_effective.get("TORCHINDUCTOR_CACHE_DIR", str(cache_root / "torchinductor")),
        "TORCH_EXTENSIONS_DIR": jit_effective.get("TORCH_EXTENSIONS_DIR", str(cache_root / "torch_extensions")),
        "MPLCONFIGDIR": jit_effective.get("MPLCONFIGDIR", str(cache_root / "matplotlib")),
        "OPENDDE_KERNEL": kernel_mode,
        "PYTHONNOUSERSITE": "1",
        "LAYERNORM_TYPE": layernorm_type,
    }
    if low_memory:
        env_overrides["OPENDDE_KERNEL_MEMORY_MODE"] = "low_memory"
    if numeric_mode == "compat":
        env_overrides["OPENDDE_KERNEL_NUMERIC_MODE"] = "compat"

    return {
        "schema_name": "opendde_run_manifest",
        "schema_version": 1,
        "model_version": "opendde_v2",
        "v2_only": True,
        "checkpoint_name": checkpoint_name,
        "checkpoint_filename": Path(CHECKPOINT_FILES[checkpoint_name]).name,
        "checkpoint_path": str(checkpoint_path),
        "weights_license": WEIGHTS_LICENSE,
        "code_license": CODE_LICENSE,
        "cp_size": cp_size,
        "dtype": dtype,
        "use_msa": use_msa,
        "use_template": use_template,
        "use_rna_msa": use_rna_msa,
        "layernorm_type": layernorm_type,
        "use_tfg_guidance": use_tfg,
        "kernel_mode": kernel_mode,
        "requested_kernel_mode": requested_kernel_mode,
        "low_memory": low_memory,
        "numeric_mode": numeric_mode,
        "cache_root": str(cache_root),
        "cmd": cmd,
        "env_overrides": env_overrides,
        "jit_cache": jit_report,
    }


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run OpenDDE v2 inference with read-only weights and optional multi-GPU CP.")
    parser.add_argument("--weights-dir", type=Path, default=Path("/opendde_weights"))
    parser.add_argument("--work-cache", type=Path, default=None)
    parser.add_argument("--opendde-bin", default="opendde")
    parser.add_argument("--torchrun-bin", default="torchrun")
    parser.add_argument("--checkpoint", default="opendde_v2", help="opendde_v2 or opendde_v2_co (v1 rejected)")
    parser.add_argument("--input", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--seeds", default="101")
    parser.add_argument("--sample", type=int, default=5)
    parser.add_argument("--step", type=int, default=200)
    parser.add_argument("--cycle", type=int, default=10)
    parser.add_argument("--dtype", default="bf16")
    parser.add_argument("--device", default="auto")
    parser.add_argument("--use-msa", default="true")
    parser.add_argument("--use-template", default="false")
    parser.add_argument("--use-rna-msa", default="false")
    parser.add_argument("--layernorm-type", default="torch", choices=["torch", "fast_layernorm"])
    parser.add_argument("--trimul-kernel", default="auto")
    parser.add_argument("--triatt-kernel", default="auto")
    parser.add_argument("--enable-cache", default="true")
    parser.add_argument("--enable-fusion", default="true")
    parser.add_argument("--enable-tf32", default="true")
    parser.add_argument("--deterministic", default="false")
    parser.add_argument("--need-atom-confidence", default="true")
    parser.add_argument("--use-tfg-guidance", default="false")
    parser.add_argument("--tfg-rigid", action="append", default=[])
    parser.add_argument("--kernel-mode", default="auto")
    parser.add_argument("--low-memory", default="false")
    parser.add_argument("--numeric-mode", default="default")
    parser.add_argument("--cp-size", type=int, default=1)
    parser.add_argument("--timeout-seconds", type=int, default=None)
    parser.add_argument("--manifest-out", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    work_cache = args.work_cache or (out_dir / ".opendde_cache")
    if args.dry_run:
        canonical = resolve_checkpoint_name(args.checkpoint)
        cache_root = work_cache.resolve()
        ckpt_path = cache_root / CHECKPOINT_FILES[canonical]
        if args.weights_dir.exists() and (args.weights_dir / CHECKPOINT_FILES[canonical]).exists():
            cache_root, ckpt_path = prepare_writable_cache_root(args.weights_dir, work_cache, canonical)
    else:
        cache_root, ckpt_path = prepare_writable_cache_root(args.weights_dir, work_cache, args.checkpoint)

    gpu_cc = None
    if (
        not args.dry_run
        and int(args.cp_size) == 1
        and str(args.kernel_mode or "auto").strip().lower() == "auto"
        and str(args.dtype or "bf16").strip().lower() != "fp32"
    ):
        gpu_cc = detect_visible_gpu_min_compute_capability()
    plan = build_execution_plan(
        args,
        cache_root=cache_root,
        checkpoint_path=ckpt_path,
        gpu_compute_capability=gpu_cc,
    )
    plan["started_at"] = datetime.now(timezone.utc).isoformat()

    manifest_path = args.manifest_out or (out_dir / "opendde_run_manifest.json")
    if args.dry_run:
        manifest_path.write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps(plan, indent=2, sort_keys=True))
        return 0

    if plan["cp_size"] > 1:
        visible = detect_visible_gpu_count()
        if visible < plan["cp_size"]:
            raise RuntimeError(
                f"Requested opendde_cp_size={plan['cp_size']}, but only {visible} CUDA GPU(s) are visible."
            )

    if plan.get("jit_cache"):
        print("BMS JIT cache: " + json.dumps(plan["jit_cache"], sort_keys=True), flush=True)
    env = os.environ.copy()
    env.update(plan["env_overrides"])
    proc = subprocess.run(plan["cmd"], env=env, timeout=args.timeout_seconds)
    plan["completed_at"] = datetime.now(timezone.utc).isoformat()
    plan["returncode"] = proc.returncode
    manifest_path.write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return int(proc.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
