#!/usr/bin/env python3
"""Backfill unified Design core scalars, missing ipSAE, and normalized design_metrics/job_metrics.

Dry-run by default; pass --apply to persist changes.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "platform" / "api"
for _p in (str(API_ROOT), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from db_dialect import create_bms_async_engine
from sqlalchemy.orm import sessionmaker

from database import AnalysisRun, Design, Job
from metric_models import (
    ensure_metric_tables,
    upsert_design_metrics,
    upsert_job_metrics,
)
from paths import get_db_path, resolve_runtime_data_path
from services.metric_extractors.registry import (
    ExtractionResult,
    _design_roles,
    apply_core_design_scalars,
    extract_analysis_run_metrics,
    extract_design_metrics,
    extract_job_metrics,
)


def _resolve_existing_file(raw_path: Optional[str]) -> Optional[Path]:
    if not raw_path:
        return None
    try:
        candidate = resolve_runtime_data_path(str(raw_path))
        if candidate.is_file():
            return candidate
    except Exception:
        pass
    try:
        fallback = Path(str(raw_path)).expanduser()
        if fallback.is_file():
            return fallback
    except Exception:
        pass
    return None


def _recompute_ipsae_from_disk(design: Design) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], str]:
    """Compute ipSAE from on-disk aligned-error + structure artifacts when design.ipsae is NULL.

    Returns ``(core_updates, metric_rows, outcome_tag)``.
    """
    pdb_path = _resolve_existing_file(design.pdb_path)
    ae_path = _resolve_existing_file(design.aligned_error_path)
    if pdb_path is None or ae_path is None:
        return None, [], "missing_files"
    try:
        from services.aligned_error_utils import load_aligned_error_artifact
        from services.ipsae import compute_ipsae_interface

        artifact = load_aligned_error_artifact(
            aligned_error_path=str(ae_path),
            aligned_error_format=design.aligned_error_format,
            matrix_key=design.aligned_error_key,
            structure_path=str(pdb_path),
        )
        distinct_chains = sorted({r.chain_id for r in artifact.residues if r.chain_id})
        if len(distinct_chains) < 2:
            return (
                None,
                [
                    {
                        "design_id": str(design.id),
                        "namespace": "ipsae_interface",
                        "metric_key": "status",
                        "value_text": "not_applicable_monomer",
                    }
                ],
                "monomer",
            )
        binder_chains, target_chains = _design_roles(design)
        available = set(distinct_chains)
        use_binder = [c for c in binder_chains if c in available] or None
        use_target = [c for c in target_chains if c in available] or None
        if use_binder and use_target and (set(use_binder) & set(use_target)):
            use_binder, use_target = None, None
        result = compute_ipsae_interface(
            artifact,
            pae_cutoff=10.0,
            dist_cutoff=10.0,
            binder_chains=use_binder,
            target_chains=use_target,
        )
        ipsae_val = result.get("ipsae")
        if ipsae_val is None:
            return None, [], "no_interface"
        b2t = result.get("ipsae_binder_to_target")
        t2b = result.get("ipsae_target_to_binder")
        ipsae_min = min(b2t, t2b) if (b2t is not None and t2b is not None) else None
        core_updates: Dict[str, Any] = {
            "ipsae": ipsae_val,
            "ipsae_min": ipsae_min,
            "ipsae_binder_to_target": b2t,
            "ipsae_target_to_binder": t2b,
            "ipsae_d0chn": result.get("ipsae_d0chn"),
            "ipsae_d0dom": result.get("ipsae_d0dom"),
            "ipsae_chain_pair": result.get("ipsae_chain_pair"),
            "ipsae_pae_cutoff": result.get("pae_cutoff"),
            "ipsae_dist_cutoff": result.get("dist_cutoff"),
        }
        metric_rows: List[Dict[str, Any]] = [
            {"design_id": str(design.id), "namespace": "ipsae_interface", "metric_key": "ipsae", "value_num": float(ipsae_val)},
            {"design_id": str(design.id), "namespace": "ipsae_interface", "metric_key": "status", "value_text": "ok"},
        ]
        if ipsae_min is not None:
            metric_rows.append({"design_id": str(design.id), "namespace": "ipsae_interface", "metric_key": "ipsae_min", "value_num": float(ipsae_min)})
        if b2t is not None:
            metric_rows.append({"design_id": str(design.id), "namespace": "ipsae_interface", "metric_key": "ipsae_binder_to_target", "value_num": float(b2t)})
        if t2b is not None:
            metric_rows.append({"design_id": str(design.id), "namespace": "ipsae_interface", "metric_key": "ipsae_target_to_binder", "value_num": float(t2b)})
        if result.get("ipsae_d0chn") is not None:
            metric_rows.append({"design_id": str(design.id), "namespace": "ipsae_interface", "metric_key": "ipsae_d0chn", "value_num": float(result["ipsae_d0chn"])})
        if result.get("ipsae_d0dom") is not None:
            metric_rows.append({"design_id": str(design.id), "namespace": "ipsae_interface", "metric_key": "ipsae_d0dom", "value_num": float(result["ipsae_d0dom"])})
        if result.get("ipsae_chain_pair"):
            metric_rows.append({"design_id": str(design.id), "namespace": "ipsae_interface", "metric_key": "ipsae_chain_pair", "value_text": str(result["ipsae_chain_pair"])})
        return core_updates, metric_rows, "computed"
    except Exception:
        return None, [], "error"


def _preview_core_changes(design: Design, core_scalars: Mapping[str, Any]) -> Dict[str, Any]:
    changes: Dict[str, Any] = {}
    for col, val in core_scalars.items():
        if val is None or not hasattr(design, col):
            continue
        if getattr(design, col, None) is None:
            changes[col] = val
    return changes


async def run_backfill(
    *,
    db_url: Optional[str] = None,
    db_path: Optional[str | Path] = None,
    apply: bool = False,
    batch_size: int = 200,
    limit: Optional[int] = None,
    model_filter: Optional[str] = None,
    recompute_ipsae: bool = True,
    session_factory: Any = None,
) -> Dict[str, Any]:
    """Run backfill across analysis_runs, designs, and jobs.

    When ``apply=False`` (dry-run), no database writes or DDL are executed.
    """
    owned_engine = None
    if session_factory is None:
        if db_url:
            url = db_url
        else:
            resolved_db = Path(db_path).expanduser().resolve() if db_path else get_db_path()
            url = f"sqlite+aiosqlite:///{resolved_db}"
        owned_engine = create_bms_async_engine(url, echo=False)
        if apply:
            await ensure_metric_tables(owned_engine)
        session_factory = sessionmaker(owned_engine, class_=AsyncSession, expire_on_commit=False)
    elif apply:
        async with session_factory() as init_session:
            await ensure_metric_tables(init_session)
            await init_session.commit()

    stats: Dict[str, Any] = {
        "mode": "apply" if apply else "dry_run",
        "analysis_runs_scanned": 0,
        "analysis_runs_synced": 0,
        "designs_scanned": 0,
        "designs_updated": 0,
        "ipsae_filled_from_runs": 0,
        "ipsae_filled_from_extractors": 0,
        "ipsae_recomputed_from_disk": 0,
        "ipsae_monomer_skipped": 0,
        "pae_interaction_filled": 0,
        "bindcraft2_ppiflow_updated": 0,
        "proteinbase_updated": 0,
        "rfantibody_designs_indexed": 0,
        "design_metrics_rows": 0,
        "job_metrics_rows": 0,
        "jobs_scanned": 0,
        "errors": 0,
    }

    try:
        async with session_factory() as session:
            jobs_result = await session.execute(select(Job))
            jobs = list(jobs_result.scalars().all())
            jobs_by_id: Dict[str, Job] = {str(j.id): j for j in jobs}
            valid_job_ids = set(jobs_by_id.keys())

            # ── Phase 1: Completed AnalysisRuns ──────────────────────────────────
            ar_stmt = (
                select(AnalysisRun)
                .where(AnalysisRun.status == "completed")
                .order_by(AnalysisRun.completed_at.asc(), AnalysisRun.id.asc())
            )
            if limit is not None and limit > 0:
                ar_stmt = ar_stmt.limit(int(limit))
            runs = list((await session.execute(ar_stmt)).scalars().all())
            stats["analysis_runs_scanned"] = len(runs)

            design_ids_from_runs = sorted({str(r.subject_id) for r in runs if r.subject_kind == "design" and r.subject_id})
            run_designs_by_id: Dict[str, Design] = {}
            for idx in range(0, len(design_ids_from_runs), batch_size):
                chunk_ids = design_ids_from_runs[idx : idx + batch_size]
                d_res = await session.execute(select(Design).where(Design.id.in_(chunk_ids)))
                for d in d_res.scalars().all():
                    run_designs_by_id[str(d.id)] = d

            pending_dm: List[Dict[str, Any]] = []
            pending_jm: List[Dict[str, Any]] = []
            for run in runs:
                try:
                    extracted = extract_analysis_run_metrics(run)
                except Exception:
                    stats["errors"] += 1
                    continue
                touched = False
                if run.subject_kind == "design":
                    design = run_designs_by_id.get(str(run.subject_id))
                    if design is not None:
                        if model_filter and (jobs_by_id.get(str(design.job_id)) is None or str(jobs_by_id[str(design.job_id)].model_id).lower() != model_filter.lower()):
                            continue
                        changes = (
                            apply_core_design_scalars(design, extracted.core_scalars, overwrite=False)
                            if apply
                            else _preview_core_changes(design, extracted.core_scalars)
                        )
                        if "ipsae" in changes:
                            stats["ipsae_filled_from_runs"] += 1
                        if changes:
                            touched = True
                        for row in extracted.design_metrics:
                            pending_dm.append({**row, "design_id": str(design.id), "analysis_run_id": str(run.id)})
                        if extracted.design_metrics:
                            touched = True
                if extracted.job_metrics:
                    for row in extracted.job_metrics:
                        target_jid = str(row.get("job_id") or run.subject_id)
                        if target_jid in valid_job_ids:
                            pending_jm.append({**row, "job_id": target_jid, "analysis_run_id": str(run.id)})
                            touched = True
                if touched:
                    stats["analysis_runs_synced"] += 1

                if len(pending_dm) >= batch_size * 4:
                    stats["design_metrics_rows"] += len(pending_dm)
                    if apply:
                        await upsert_design_metrics(session, None, pending_dm, commit=False)
                    pending_dm.clear()
                if len(pending_jm) >= batch_size * 4:
                    stats["job_metrics_rows"] += len(pending_jm)
                    if apply:
                        await upsert_job_metrics(session, None, pending_jm, commit=False)
                    pending_jm.clear()

            if pending_dm:
                stats["design_metrics_rows"] += len(pending_dm)
                if apply:
                    await upsert_design_metrics(session, None, pending_dm, commit=False)
                pending_dm.clear()
            if pending_jm:
                stats["job_metrics_rows"] += len(pending_jm)
                if apply:
                    await upsert_job_metrics(session, None, pending_jm, commit=False)
                pending_jm.clear()
            if apply:
                await session.commit()

            # ── Phase 2: Designs Unified Model Extraction + Missing ipSAE ────────
            d_stmt = select(Design).order_by(Design.created_at.asc(), Design.id.asc())
            if model_filter:
                matching_jids = [jid for jid, j in jobs_by_id.items() if str(j.model_id or "").lower() == model_filter.lower()]
                if matching_jids:
                    d_stmt = d_stmt.where(Design.job_id.in_(matching_jids))
                else:
                    d_stmt = d_stmt.where(Design.id == "__none__")
            if limit is not None and limit > 0:
                d_stmt = d_stmt.limit(int(limit))

            designs = list((await session.execute(d_stmt)).scalars().all())
            stats["designs_scanned"] = len(designs)

            designs_by_job: Dict[str, List[Design]] = {}
            for idx in range(0, len(designs), batch_size):
                batch = designs[idx : idx + batch_size]
                batch_dm: List[Dict[str, Any]] = []
                for design in batch:
                    job = jobs_by_id.get(str(design.job_id))
                    designs_by_job.setdefault(str(design.job_id), []).append(design)
                    model_id = str(getattr(job, "model_id", None) or design.producer_model_id or "unknown").lower()
                    try:
                        extracted = extract_design_metrics(design, job=job)
                    except Exception:
                        stats["errors"] += 1
                        continue

                    # Recompute missing ipSAE from on-disk PAE + structure when still NULL
                    extra_ipsae_metrics: List[Dict[str, Any]] = []
                    if recompute_ipsae and design.ipsae is None and extracted.core_scalars.get("ipsae") is None:
                        if design.aligned_error_path and design.pdb_path:
                            ipsae_core, ipsae_rows, outcome = _recompute_ipsae_from_disk(design)
                            if outcome == "computed" and ipsae_core:
                                for k, v in ipsae_core.items():
                                    extracted.add_core(k, v)
                                extra_ipsae_metrics.extend(ipsae_rows)
                                stats["ipsae_recomputed_from_disk"] += 1
                            elif outcome == "monomer":
                                extra_ipsae_metrics.extend(ipsae_rows)
                                stats["ipsae_monomer_skipped"] += 1

                    changes = (
                        apply_core_design_scalars(design, extracted.core_scalars, overwrite=False)
                        if apply
                        else _preview_core_changes(design, extracted.core_scalars)
                    )
                    if changes:
                        stats["designs_updated"] += 1
                        if "pae_interaction" in changes:
                            stats["pae_interaction_filled"] += 1
                        if "ipsae" in changes and not extra_ipsae_metrics:
                            stats["ipsae_filled_from_extractors"] += 1
                        if model_id in {"bindcraft2", "ppiflow"}:
                            stats["bindcraft2_ppiflow_updated"] += 1
                        if model_id == "proteinbase":
                            stats["proteinbase_updated"] += 1

                    all_dm = [
                        {**row, "design_id": str(design.id)}
                        for row in extracted.design_metrics
                    ]
                    all_dm.extend(extra_ipsae_metrics)
                    if any(row.get("namespace") == "rfantibody" for row in all_dm):
                        stats["rfantibody_designs_indexed"] += 1
                    if model_id == "proteinbase" and not changes and any(row.get("metric_key") in {"pdockq", "lis", "ipsae_min"} for row in all_dm):
                        stats["proteinbase_updated"] += 1
                    batch_dm.extend(all_dm)

                if batch_dm:
                    stats["design_metrics_rows"] += len(batch_dm)
                    if apply:
                        await upsert_design_metrics(session, None, batch_dm, commit=False)
                if apply:
                    await session.commit()

            # ── Phase 3: Job-Level Model Metrics ─────────────────────────────────
            filtered_jobs = [
                j for j in jobs
                if not model_filter or str(j.model_id or "").lower() == model_filter.lower()
            ]
            if limit is not None and limit > 0:
                filtered_jobs = filtered_jobs[: int(limit)]
            stats["jobs_scanned"] = len(filtered_jobs)
            batch_jm: List[Dict[str, Any]] = []
            for job in filtered_jobs:
                try:
                    extracted = extract_job_metrics(job, designs=designs_by_job.get(str(job.id)))
                except Exception:
                    stats["errors"] += 1
                    continue
                for row in extracted.job_metrics:
                    batch_jm.append({**row, "job_id": str(job.id)})
                if len(batch_jm) >= batch_size * 4:
                    stats["job_metrics_rows"] += len(batch_jm)
                    if apply:
                        await upsert_job_metrics(session, None, batch_jm, commit=False)
                    batch_jm.clear()
            if batch_jm:
                stats["job_metrics_rows"] += len(batch_jm)
                if apply:
                    await upsert_job_metrics(session, None, batch_jm, commit=False)
            if apply:
                await session.commit()
    finally:
        if owned_engine is not None:
            await owned_engine.dispose()

    return stats


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Backfill Design core scalar metrics, missing ipSAE, and normalized design_metrics/job_metrics tables."
    )
    parser.add_argument("--db", dest="db_path", default=None, help="Path to SQLite biomodstack.db (defaults to active BMS data root)")
    parser.add_argument("--db-url", dest="db_url", default=None, help="Full async SQLAlchemy database URL (overrides --db)")
    parser.add_argument("--apply", action="store_true", help="Persist changes to the database (default is dry-run)")
    parser.add_argument("--batch-size", type=int, default=200, help="Batch size for DB scans & upserts")
    parser.add_argument("--limit", type=int, default=None, help="Optional cap on records per phase for smoke runs")
    parser.add_argument("--model", dest="model_filter", default=None, help="Optional model_id filter")
    parser.add_argument("--skip-ipsae-recompute", action="store_true", help="Skip recomputing missing ipSAE from on-disk PAE/structure files")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Print report as compact JSON")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    report = asyncio.run(
        run_backfill(
            db_url=args.db_url,
            db_path=args.db_path,
            apply=bool(args.apply),
            batch_size=max(1, int(args.batch_size)),
            limit=args.limit,
            model_filter=args.model_filter,
            recompute_ipsae=not bool(args.skip_ipsae_recompute),
        )
    )
    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        mode_label = "APPLIED" if report["mode"] == "apply" else "DRY-RUN"
        print(f"[backfill_design_metrics] {mode_label} complete")
        for key, value in report.items():
            if key == "mode":
                continue
            print(f"  {key}: {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
