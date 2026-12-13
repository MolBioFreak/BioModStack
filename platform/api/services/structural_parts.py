"""Reopen a committed batch from any of its children without queueing work."""
from collections import defaultdict
from itertools import combinations, islice

from fastapi import HTTPException
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from database import AnalysisRun, Design, StructuralPart
from services.analysis_runs import load_analysis_result
from services.analysis_registry import STRUCTURAL_CROSS_ANALYSIS_V1, STRUCTURAL_SURFACE_V1


async def from_child(session, run_id):
    groups = select(StructuralPart.batch_id).where(StructuralPart.run_id == run_id)
    query = (select(StructuralPart, AnalysisRun.status)
             .outerjoin(AnalysisRun, AnalysisRun.id == StructuralPart.run_id)
             .where(StructuralPart.batch_id.in_(groups))
             .order_by(StructuralPart.batch_id, StructuralPart.ordinal))
    batches = defaultdict(list)
    for part, status in await session.execute(query):
        batches[part.batch_id].append(dict(run_id=part.run_id, status=status or 'unavailable',
                                           reference_design_id=part.selection.get('reference_design_id')))
    return {'batches': [dict(batch_id=bid, parts=parts) for bid, parts in batches.items()]}


async def combined(session, batch_id):
    records = (await session.execute(select(StructuralPart, AnalysisRun)
               .outerjoin(AnalysisRun, AnalysisRun.id == StructuralPart.run_id)
               .where(StructuralPart.batch_id == batch_id).order_by(StructuralPart.ordinal))).all()
    if not records:
        raise HTTPException(404, 'Structural selection not found')
    selected, seen, pairs = set(), set(), set()
    rows, comparisons, unavailable, parts = [], [], [], []
    for part, run in records:
        spec = part.selection
        explicit = spec['design_by_job']
        selected.update((jid, explicit.get(jid)) for jid in spec['job_ids'])
        parts.append(dict(**spec, run_id=part.run_id, ordinal=part.ordinal,
                          status=run.status if run else 'unavailable'))
        surface = spec['kind'] == 'surface'
        expected = STRUCTURAL_SURFACE_V1 if surface else STRUCTURAL_CROSS_ANALYSIS_V1
        if not run or run.analysis_type != expected or run.status != 'completed':
            unavailable.append(part.run_id)
            continue
        result = await run_in_threadpool(load_analysis_result, run)
        if not isinstance(result, dict) or not isinstance(result.get('jobs'), list):
            unavailable.append(part.run_id)
            continue
        field = 'design_id' if surface else 'medoid_design_id'
        candidates = [r for r in result['jobs'] if isinstance(r, dict) and r.get(field)]
        owners = dict((await session.execute(select(Design.id, Design.job_id).where(
            Design.id.in_([r[field] for r in candidates])))).all())
        local = {}
        for row in candidates:
            jid, did = row.get('job_id'), row[field]
            if jid not in spec['job_ids'] or owners.get(did) != jid or explicit.get(jid, did) != did:
                continue
            seen.add(did)
            local[jid] = did
            rows.append(dict(run_id=part.run_id, ordinal=part.ordinal, design_id=did, reference=jid == spec['reference_job_id'], data=row))
        key = 'pairwise_charge_diffs' if surface else 'pairwise_comparisons'
        for pair in result.get(key) or []:
            if not isinstance(pair, dict):
                continue
            a, b = local.get(pair.get('job_a_id')), local.get(pair.get('job_b_id'))
            if a and b and a != b:
                pairs.add(tuple(sorted((a,b))))
                comparisons.append(dict(run_id=part.run_id, design_a=a, design_b=b, data=pair))
    requested = {d for _, d in selected if d}
    # Count distinct models, never repeated reference roles. No matrix allocation.
    universe = seen | requested
    total = len(universe) * (len(universe) - 1) // 2
    effective = max(len(universe), len(selected))
    total_selected = effective * (effective - 1) // 2
    missing = (p for p in combinations(sorted(universe), 2) if p not in pairs)
    return dict(batch_id=batch_id, parts=parts, rows=rows, comparisons=comparisons,
                models=len(seen), selected=len(selected), pairs=len(pairs), missing_pairs=total-len(pairs),
                minimum_missing_pairs=total_selected-len(pairs),
                missing_examples=list(islice(missing, 5)), unavailable=unavailable)
