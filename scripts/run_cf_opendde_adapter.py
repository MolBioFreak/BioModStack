#!/usr/bin/env python3
"""BioModStack OpenDDE v2 single-GPU colabfold-cuda (cf-af3) two-stage inference adapter.

Strictly v2-only and single-GPU only (`opendde_cp_size > 1` routes to `opendde.sif`).
Invokes untouched upstream `af3-featurise` + `cf-af3 --family=opendde_v2 --fold --fast`
(NEVER passing `--gpus`) against read-only pre-decompressed weights at
`/cf_weights/af3am-opendde_v2`, preserves all emitted `.cif`, `_summary_confidences.json`,
`_confidences.json`, and `_ranking_scores.csv` files byte-for-byte in
`<out_dir>/<task>/seed_<seed>/predictions/`, and emits a v2-compliant
`opendde_run_manifest.json`.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
LIB_DIR = SCRIPT_DIR / "lib"
for _p in (str(SCRIPT_DIR), str(LIB_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from cf_af3_common import (  # noqa: E402
    COLABFOLD_CUDA_COMMIT,
    COLABFOLD_CUDA_UPSTREAM_REPO,
    DEFAULT_CF_WEIGHTS_DIR,
    DEFAULT_SCHEDULE,
    DEFAULT_UPDATE,
    DIALECT_AF3,
    cycles_to_recycles,
    load_bms_task_list,
    parse_bool,
    parse_seeds,
    resolve_bundle_dir,
    resolve_ccd_path,
    run_cf_af3_task,
)

WEIGHTS_LICENSE = "OpenDDE-v2 Community License"
CODE_LICENSE = "Apache-2.0"


def validate_opendde_cf_checkpoint(raw: str | None) -> str:
    name = str(raw or "opendde_v2").strip().lower()
    if name in {"opendde_v1", "opendde", "opendde_abag", "opendde.pt", "opendde_abag.pt"} or "v1" in name:
        raise ValueError(f"OpenDDE v1 ({raw!r}) is forbidden in BioModStack; use 'opendde_v2'.")
    if name != "opendde_v2":
        raise ValueError(
            f"OpenDDE colabfold-cuda fast path supports 'opendde_v2' only; got {raw!r} "
            "(route opendde_v2_co to opendde.sif)."
        )
    return "opendde_v2"


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run OpenDDE v2 single-GPU inference via untouched two-stage colabfold-cuda (cf-af3)."
    )
    parser.add_argument("--input", required=True, type=Path, help="Prepared OpenDDE v2 input JSON")
    parser.add_argument("--out-dir", "--out_dir", dest="out_dir", required=True, type=Path)
    parser.add_argument("--work-dir", "--work_dir", dest="work_dir", type=Path, default=None)
    parser.add_argument("--cf-weights-dir", type=Path, default=DEFAULT_CF_WEIGHTS_DIR)
    parser.add_argument("--bundle-dir", type=Path, default=None)
    parser.add_argument("--ccd", type=Path, default=None)
    parser.add_argument("--checkpoint", default="opendde_v2")
    parser.add_argument("--seeds", default=None)
    parser.add_argument("--sample", type=int, default=5)
    parser.add_argument("--step", type=int, default=200)
    parser.add_argument("--cycle", type=int, default=10)
    parser.add_argument("--dtype", default="bf16")
    parser.add_argument("--use-msa", "--use_msa", dest="use_msa", default="true")
    parser.add_argument("--use-template", "--use_template", dest="use_template", default="false")
    parser.add_argument("--use-rna-msa", "--use_rna_msa", dest="use_rna_msa", default="false")
    parser.add_argument("--cp-size", type=int, default=1)
    parser.add_argument("--no-fp8", action="store_true", default=False)
    parser.add_argument("--af3-featurise-bin", default="af3-featurise")
    parser.add_argument("--cf-af3-bin", default="cf-af3")
    parser.add_argument("--timeout-seconds", type=int, default=None)
    parser.add_argument("--manifest-out", type=Path, default=None)
    parser.add_argument("--no-serve", action="store_true", default=False)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def build_opendde_cf_manifest(
    *,
    task_results: list[dict[str, Any]],
    first_fold_cmd: list[str],
    checkpoint: str,
    bundle_dir: Path,
    ccd_path: Path,
    dtype: str,
    no_fp8: bool,
    cli_seeds: Sequence[int] | None,
    n_sample: int,
    n_step: int,
    n_cycle: int,
    use_msa: bool,
    started_at: str,
    completed_at: str | None = None,
) -> dict[str, Any]:
    return {
        "schema_name": "opendde_run_manifest",
        "schema_version": 1,
        "v2_only": True,
        "model_version": "opendde_v2",
        "checkpoint_name": checkpoint,
        "checkpoint_filename": "opendde_v2.int8.bin.zst",
        "checkpoint_path": str(bundle_dir / "opendde_v2.int8.bin.zst"),
        "weights_license": WEIGHTS_LICENSE,
        "code_license": CODE_LICENSE,
        "use_template": False,
        "use_rna_msa": False,
        "use_msa": bool(use_msa),
        "use_tfg_guidance": False,
        "cp_size": 1,
        "dtype": str(dtype or "bf16").strip().lower(),
        "kernel_mode": "auto",
        "requested_kernel_mode": "auto",
        "low_memory": False,
        "numeric_mode": "default",
        "runtime_backend": "colabfold_cuda",
        "producer_dialect": DIALECT_AF3,
        "producer_runtime_commit": COLABFOLD_CUDA_COMMIT,
        "upstream_repo": COLABFOLD_CUDA_UPSTREAM_REPO,
        "upstream_commit": COLABFOLD_CUDA_COMMIT,
        "fp8_enabled": not bool(no_fp8),
        "seeds": ",".join(
            str(s) for s in (cli_seeds if cli_seeds is not None else (task_results[0]["seeds"] if task_results else [101]))
        ),
        "n_sample": int(n_sample),
        "n_step": int(n_step),
        "n_cycle": int(n_cycle),
        "recycles": cycles_to_recycles(int(n_cycle)),
        "update": DEFAULT_UPDATE,
        "schedule": DEFAULT_SCHEDULE,
        "bundle_dir": str(bundle_dir),
        "ccd_path": str(ccd_path),
        "cmd": list(first_fold_cmd),
        "started_at": started_at,
        "completed_at": completed_at or datetime.now(timezone.utc).isoformat(),
        "returncode": 0,
        "tasks": task_results,
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    checkpoint = validate_opendde_cf_checkpoint(args.checkpoint)
    cp_size = int(args.cp_size)
    if cp_size != 1:
        raise ValueError(
            f"OpenDDE v2 colabfold-cuda fast path is single-GPU only (cp_size=1); got cp_size={cp_size}. "
            "Multi-GPU Context Parallelism routes to opendde.sif."
        )
    use_template = parse_bool(args.use_template, default=False)
    use_rna_msa = parse_bool(args.use_rna_msa, default=False)
    if use_template:
        raise ValueError("OpenDDE v2 colabfold-cuda enforces use_template=false")
    if use_rna_msa:
        raise ValueError("OpenDDE v2 colabfold-cuda enforces use_rna_msa=false")

    use_msa = parse_bool(args.use_msa, default=True)
    cli_seeds = parse_seeds(args.seeds, default="101") if args.seeds is not None and str(args.seeds).strip() else None
    input_path = args.input.expanduser().resolve()
    out_dir = args.out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    work_root = (
        args.work_dir.expanduser().resolve()
        if args.work_dir is not None
        else (Path.cwd() / ".cf_opendde_work").resolve()
    )
    work_root.mkdir(parents=True, exist_ok=True)

    bundle_dir = resolve_bundle_dir(
        "opendde_v2",
        cf_weights_dir=args.cf_weights_dir,
        bundle_dir=args.bundle_dir,
        verify_exists=not args.dry_run,
    )
    ccd_path = resolve_ccd_path(args.ccd, family="opendde_v2", verify_exists=not args.dry_run)
    tasks = load_bms_task_list(input_path)

    started_at = datetime.now(timezone.utc).isoformat()
    manifest_path = args.manifest_out or (out_dir / "opendde_run_manifest.json")
    use_serve = False
    if not args.dry_run and not args.no_serve and len(tasks) > 1:
        from cf_serve_batch import SCHEMA_MANIFEST, can_use_serve_batch, run_batch_manifest

        use_serve = can_use_serve_batch(gpu_count=1, item_count=len(tasks), eligible=True)

    if use_serve:
        batch_manifest: dict[str, Any] = {
            "schema_name": SCHEMA_MANIFEST,
            "schema_version": 1,
            "family": "opendde_v2",
            "gpus": 1,
            "cp_size": 1,
            "tasks": tasks,
            "input_base_dir": str(input_path.parent),
            "out_dir": str(out_dir),
            "work_dir": str(work_root),
            "cf_weights_dir": str(args.cf_weights_dir),
            "bundle_dir": str(bundle_dir),
            "ccd": str(ccd_path),
            "checkpoint": checkpoint,
            "seeds": ",".join(str(s) for s in cli_seeds) if cli_seeds is not None else None,
            "sample": int(args.sample),
            "step": int(args.step),
            "cycle": int(args.cycle),
            "dtype": args.dtype,
            "use_msa": use_msa,
            "use_template": False,
            "use_rna_msa": False,
            "no_fp8": bool(args.no_fp8),
            "af3_featurise_bin": args.af3_featurise_bin,
            "cf_af3_bin": args.cf_af3_bin,
            "manifest_out": str(manifest_path),
        }
        run_batch_manifest(
            batch_manifest,
            job_timeout=float(args.timeout_seconds) if args.timeout_seconds is not None else None,
        )
        return 0

    task_results: list[dict[str, Any]] = []
    first_fold_cmd: list[str] = []
    for task in tasks:
        task_seeds = cli_seeds if cli_seeds is not None else parse_seeds(task.get("modelSeeds"), default="101")
        result = run_cf_af3_task(
            task=task,
            family="opendde_v2",
            out_dir=out_dir,
            work_root=work_root,
            bundle_dir=bundle_dir,
            ccd_path=ccd_path,
            seeds=task_seeds,
            n_sample=int(args.sample),
            n_step=int(args.step),
            n_cycle=int(args.cycle),
            use_msa=use_msa,
            gpus=1,
            no_fp8=bool(args.no_fp8),
            featurise_bin=args.af3_featurise_bin,
            cf_af3_bin=args.cf_af3_bin,
            input_base_dir=input_path.parent,
            dry_run=bool(args.dry_run),
            timeout_seconds=args.timeout_seconds,
        )
        if not first_fold_cmd and result.get("fold_cmds"):
            first_fold_cmd = list(result["fold_cmds"][0])
        task_results.append(result)

    manifest = build_opendde_cf_manifest(
        task_results=task_results,
        first_fold_cmd=first_fold_cmd,
        checkpoint=checkpoint,
        bundle_dir=bundle_dir,
        ccd_path=ccd_path,
        dtype=args.dtype,
        no_fp8=bool(args.no_fp8),
        cli_seeds=cli_seeds,
        n_sample=int(args.sample),
        n_step=int(args.step),
        n_cycle=int(args.cycle),
        use_msa=use_msa,
        started_at=started_at,
    )
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.dry_run:
        print(json.dumps(manifest, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
