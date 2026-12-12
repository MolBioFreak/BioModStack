"""Read-only binder-round lineage projection; native readers own numerical evidence.

Only persisted round-step IDs join jobs to candidates. Names, rank, filenames and
sequence similarity are deliberately not lineage mechanisms.
"""
from collections import defaultdict
from urllib.parse import quote

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database import AnalysisRun, Design, Job
from services.analysis_runs import serialize_analysis_run


def _step(job):
    value = (job.provenance or {}).get("binder_round_step")
    return value if isinstance(value, dict) else {}


def _sequence(design, job):
    return {
        "job_id": job.id, "design_id": design.id if design else None,
        "status": job.status, "model_id": job.model_id,
        # Retain producer identity, rather than inventing a sequence ordinal.
        "native_identity": design.provenance if design else None,
        "name": design.name if design else None,
        "predictions": [],
    }


def _prediction(job, design, analyses):
    step = _step(job)
    base = f"/api/designs/{quote(design.id, safe='')}" if design else None
    runs = [serialize_analysis_run(run, analysis_type=run.analysis_type,
                subject_kind=run.subject_kind, subject_id=run.subject_id)
            for run in analyses]
    return {
        "job_id": job.id, "design_id": design.id if design else None,
        "name": design.name if design else None,
        "status": job.status, "model_id": job.model_id,
        "target_state": step.get("target_state"),
        "binder_chains": step.get("binder_chains", []),
        "target_chains": step.get("target_chains", []),
        "step": step, "native_identity": design.provenance if design else None,
        # Native Protenix/Boltz PAE lives in producer artifacts, not legacy columns.
        # A readback URL advertises access, not the presence of a measurement.
        "pae_url": f"{base}/pae" if base else None,
        "chain_metrics_url": f"{base}/chain-metrics" if base else None,
        "design_url": base,
        "analyses": runs,
        "ipsae": [run for run in runs if run["analysis_type"] == "ipsae_interface"],
        # All native wrappers remain accessible, including comparison revisions.
        "error_message": getattr(job, "error_message", None),
    }


async def binder_evidence(session: AsyncSession, job: Job, *, offset: int, limit: int,
                          source_design_id: str | None = None):
    """Read one source page or an exact root-owned source and its descendants."""
    with session.no_autoflush:
        total = await session.scalar(select(func.count()).select_from(Design).where(Design.job_id == job.id))
        source_query = select(Design).where(Design.job_id == job.id)
        if source_design_id is not None:
            sources = list((await session.scalars(source_query.where(Design.id == source_design_id))).all())
            if not sources:
                raise LookupError("Source Design not found in requested Job")
        else:
            sources = list((await session.scalars(source_query.order_by(Design.id).offset(offset).limit(limit))).all())
        envelope = {"schema_version": 1, "job_id": job.id, "offset": offset,
                    "limit": limit, "total": total, "records": []}
        from services.binder_selected_round import read_selected
        envelope["selected_rounds"] = await read_selected(session, job)
        direct_children = list((await session.scalars(select(Job).where(
            (Job.selection_source_job_id == job.id) | (Job.source_stage_job_id == job.id),
            Job.id != job.id,
        ).order_by(Job.created_at, Job.id))).all())
        continuation_children = []
        for child in direct_children:
            child_prov = child.provenance if isinstance(child.provenance, dict) else {}
            src_struct = child_prov.get("source_structure")
            parent_ret = child_prov.get("parent_return")
            if src_struct is None and parent_ret is None and child.selection_source_type not in {"structure", "native_sequence"}:
                continue
            if source_design_id is not None:
                src_design = (
                    (src_struct.get("design_id") if isinstance(src_struct, dict) else None)
                    or (src_struct.get("candidate", {}).get("design_id") if isinstance(src_struct, dict) and isinstance(src_struct.get("candidate"), dict) else None)
                    or (parent_ret.get("design_id") if isinstance(parent_ret, dict) else None)
                )
                if src_design != source_design_id:
                    continue
            continuation_children.append({
                "job_id": child.id,
                "name": child.name,
                "status": child.status,
                "model_id": child.model_id,
                "mode": child.mode,
                "retry_count": child.retry_count,
                "error_message": getattr(child, "error_message", None),
                "selection_source_type": child.selection_source_type,
                "source_structure": src_struct,
                "parent_return": parent_ret,
            })
        envelope["continuation_children"] = continuation_children
        if source_design_id is not None:
            envelope["source_design_id"] = source_design_id
        if not sources:
            return envelope
        ids = [source.id for source in sources]
        step = Job.provenance["binder_round_step"]
        children = list((await session.scalars(select(Job).where(
            step["root_job_id"].as_string() == job.id,
            (step["backbone_design_id"].as_string().in_(ids)) |
            (step["source_design_id"].as_string().in_(ids)),
        ).order_by(Job.created_at, Job.id))).all())
        child_ids = [child.id for child in children]
        designs = list((await session.scalars(select(Design).where(Design.job_id.in_(child_ids))
            .order_by(Design.id))).all()) if child_ids else []
        by_job = defaultdict(list)
        for design in designs:
            by_job[design.job_id].append(design)
        design_ids = [design.id for design in designs]
        runs = list((await session.scalars(select(AnalysisRun).where(
            AnalysisRun.subject_kind == "design", AnalysisRun.subject_id.in_(design_ids)
        ).order_by(AnalysisRun.queued_at, AnalysisRun.id))).all()) if design_ids else []
        by_design = defaultdict(list)
        for run in runs:
            by_design[run.subject_id].append(run)
        for source in sources:
            provenance = source.provenance or {}
            record = {"source_design_id": source.id, "candidate_key": provenance.get("candidate_key", provenance.get("producer_candidate_key")), "sequences": []}
            sequences = {}
            for child in children:
                binding = _step(child)
                if binding.get("stage") != "sequence_design" or binding.get("source_design_id") != source.id:
                    continue
                for design in by_job[child.id] or [None]:
                    entry = _sequence(design, child)
                    record["sequences"].append(entry)
                    if design:
                        sequences[design.id] = entry
            for child in children:
                binding = _step(child)
                if binding.get("stage") != "prediction":
                    continue
                source_id = binding.get("source_design_id")
                if source_id == source.id and source_id not in sequences:
                    sequences[source_id] = _sequence(source, job)
                    record["sequences"].append(sequences[source_id])
                sequence = sequences.get(source_id)
                if sequence is None:
                    continue
                for design in by_job[child.id] or [None]:
                    sequence["predictions"].append(_prediction(child, design, by_design[design.id] if design else []))
            envelope["records"].append(record)
        return envelope
