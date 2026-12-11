#!/usr/bin/env python3
"""BioModStack Protenix v2 colabfold-cuda (cf-af3) two-stage inference adapter.

Invokes untouched upstream `af3-featurise` + `cf-af3 --family=protenix2 --fold --fast`
against read-only pre-decompressed weights at `/cf_weights/af3am-protenix2`, preserving
all emitted `.cif`, `_summary_confidences.json`, `_confidences.json`, and
`_ranking_scores.csv` files byte-for-byte in `<out_dir>/<task>/seed_<seed>/predictions/`.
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


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run Protenix v2 via untouched two-stage colabfold-cuda (cf-af3)."
    )
    parser.add_argument("--input", required=True, type=Path, help="Prepared Protenix input JSON")
    parser.add_argument("--out-dir", "--out_dir", dest="out_dir", required=True, type=Path)
    parser.add_argument("--work-dir", "--work_dir", dest="work_dir", type=Path, default=None)
    parser.add_argument("--cf-weights-dir", type=Path, default=DEFAULT_CF_WEIGHTS_DIR)
    parser.add_argument("--bundle-dir", type=Path, default=None)
    parser.add_argument("--ccd", type=Path, default=None)
    parser.add_argument("--model-name", "--model_name", dest="model_name", default="protenix-v2")
    parser.add_argument("--seeds", default=None)
    parser.add_argument("--sample", type=int, default=5)
    parser.add_argument("--step", type=int, default=200)
    parser.add_argument("--cycle", type=int, default=10)
    parser.add_argument("--use-msa", "--use_msa", dest="use_msa", default="true")
    parser.add_argument("--gpus", type=int, default=1)
    parser.add_argument("--no-fp8", action="store_true", default=False)
    parser.add_argument("--af3-featurise-bin", default="af3-featurise")
    parser.add_argument("--cf-af3-bin", default="cf-af3")
    parser.add_argument("--timeout-seconds", type=int, default=None)
    parser.add_argument("--manifest-out", type=Path, default=None)
    parser.add_argument("--no-serve", action="store_true", default=False)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def build_protenix_cf_manifest(
    *,
    task_results: list[dict[str, Any]],
    bundle_dir: Path,
    ccd_path: Path,
    gpus: int,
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
        "schema_name": "protenix_cf_run_manifest",
        "schema_version": 1,
        "model_version": "protenix-v2",
        "family": "protenix2",
        "runtime_backend": "colabfold_cuda",
        "producer_dialect": DIALECT_AF3,
        "producer_runtime_commit": COLABFOLD_CUDA_COMMIT,
        "upstream_repo": COLABFOLD_CUDA_UPSTREAM_REPO,
        "upstream_commit": COLABFOLD_CUDA_COMMIT,
        "fp8_enabled": not bool(no_fp8),
        "gpus": int(gpus),
        "seeds": ",".join(
            str(s) for s in (cli_seeds if cli_seeds is not None else (task_results[0]["seeds"] if task_results else [42]))
        ),
        "n_sample": int(n_sample),
        "n_step": int(n_step),
        "n_cycle": int(n_cycle),
        "recycles": cycles_to_recycles(int(n_cycle)),
        "update": DEFAULT_UPDATE,
        "schedule": DEFAULT_SCHEDULE,
        "use_msa": bool(use_msa),
        "use_template": False,
        "bundle_dir": str(bundle_dir),
        "ccd_path": str(ccd_path),
        "started_at": started_at,
        "completed_at": completed_at or datetime.now(timezone.utc).isoformat(),
        "returncode": 0,
        "tasks": task_results,
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    model_norm = str(args.model_name or "protenix-v2").strip().lower()
    if model_norm not in {"protenix-v2", "protenix_v2", "protenix2"}:
        raise ValueError(f"Protenix colabfold-cuda fast path supports protenix-v2 only; got {args.model_name!r}")
    gpus = int(args.gpus)
    if gpus < 1:
        raise ValueError(f"--gpus must be >= 1, got {gpus}")

    use_msa = parse_bool(args.use_msa, default=True)
    cli_seeds = parse_seeds(args.seeds, default="42") if args.seeds is not None and str(args.seeds).strip() else None
    input_path = args.input.expanduser().resolve()
    out_dir = args.out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    work_root = (
        args.work_dir.expanduser().resolve()
        if args.work_dir is not None
        else (Path.cwd() / ".cf_protenix_work").resolve()
    )
    work_root.mkdir(parents=True, exist_ok=True)

    bundle_dir = resolve_bundle_dir(
        "protenix2",
        cf_weights_dir=args.cf_weights_dir,
        bundle_dir=args.bundle_dir,
        verify_exists=not args.dry_run,
    )
    ccd_path = resolve_ccd_path(args.ccd, family="protenix2", verify_exists=not args.dry_run)
    tasks = load_bms_task_list(input_path)

    started_at = datetime.now(timezone.utc).isoformat()
    use_serve = False
    if not args.dry_run and not args.no_serve and gpus <= 1 and len(tasks) >= 1:
        from cf_serve_batch import SCHEMA_MANIFEST, can_use_serve_batch, run_batch_manifest

        use_serve = can_use_serve_batch(
            gpu_count=gpus,
            item_count=len(tasks),
            eligible=True,
            family="protenix2",
            weights_bundle_id=bundle_dir.name,
            no_fp8=bool(args.no_fp8),
        )

    if use_serve:
        from cf_resident_pool import ResidentServerUnavailableError

        batch_manifest: dict[str, Any] = {
            "schema_name": SCHEMA_MANIFEST,
            "schema_version": 1,
            "family": "protenix2",
            "gpus": gpus,
            "tasks": tasks,
            "input_base_dir": str(input_path.parent),
            "out_dir": str(out_dir),
            "work_dir": str(work_root),
            "cf_weights_dir": str(args.cf_weights_dir),
            "bundle_dir": str(bundle_dir),
            "ccd": str(ccd_path),
            "model_name": args.model_name,
            "seeds": ",".join(str(s) for s in cli_seeds) if cli_seeds is not None else None,
            "sample": int(args.sample),
            "step": int(args.step),
            "cycle": int(args.cycle),
            "use_msa": use_msa,
            "no_fp8": bool(args.no_fp8),
            "af3_featurise_bin": args.af3_featurise_bin,
            "cf_af3_bin": args.cf_af3_bin,
            "manifest_out": str(args.manifest_out) if args.manifest_out is not None else None,
            "fallback_to_local_server": len(tasks) > 1,
        }
        try:
            run_batch_manifest(
                batch_manifest,
                job_timeout=float(args.timeout_seconds) if args.timeout_seconds is not None else None,
            )
            return 0
        except ResidentServerUnavailableError as exc:
            print(
                f"[cf-protenix] Resident --serve unavailable ({exc}); falling back cleanly to direct execution",
                file=sys.stderr,
                flush=True,
            )

    task_results: list[dict[str, Any]] = []
    for task in tasks:
        task_seeds = cli_seeds if cli_seeds is not None else parse_seeds(task.get("modelSeeds"), default="42")
        result = run_cf_af3_task(
            task=task,
            family="protenix2",
            out_dir=out_dir,
            work_root=work_root,
            bundle_dir=bundle_dir,
            ccd_path=ccd_path,
            seeds=task_seeds,
            n_sample=int(args.sample),
            n_step=int(args.step),
            n_cycle=int(args.cycle),
            use_msa=use_msa,
            gpus=gpus,
            no_fp8=bool(args.no_fp8),
            featurise_bin=args.af3_featurise_bin,
            cf_af3_bin=args.cf_af3_bin,
            input_base_dir=input_path.parent,
            dry_run=bool(args.dry_run),
            timeout_seconds=args.timeout_seconds,
        )
        task_results.append(result)

    manifest = build_protenix_cf_manifest(
        task_results=task_results,
        bundle_dir=bundle_dir,
        ccd_path=ccd_path,
        gpus=gpus,
        no_fp8=bool(args.no_fp8),
        cli_seeds=cli_seeds,
        n_sample=int(args.sample),
        n_step=int(args.step),
        n_cycle=int(args.cycle),
        use_msa=use_msa,
        started_at=started_at,
    )
    if args.manifest_out is not None:
        args.manifest_out.parent.mkdir(parents=True, exist_ok=True)
        args.manifest_out.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.dry_run:
        print(json.dumps(manifest, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
