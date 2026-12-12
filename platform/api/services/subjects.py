"""Exact design navigation. No owner payloads are copied or re-computed on GET."""
from collections import defaultdict
from urllib.parse import quote, urlencode

from fastapi import HTTPException
from sqlalchemy import func, literal_column, select

from database import AnalysisRun, Design, Job

FRUSTRATION = 'pytorch_frustratometer'


def source(column, db):
    if db.get_bind().dialect.name == 'sqlite':
        # Keep paths literal so SQLite can use the expression index in migration 58.
        return func.json_extract(Job.params, literal_column("'$." + column + "'"))
    return Job.params[column].as_string()


def exact_jobs(db):
    return (select(Design.id, Design.name, Design.job_id, Job.id.label('analysis_id'),
                   Job.name.label('analysis_name'), Job.status)
            .join(Job, (Design.id == source('source_design_id', db)) &
                  (Design.job_id == source('source_job_id', db)))
            .where(Job.model_id == FRUSTRATION))


def model(d):
    return dict(id='structure:' + d.id, kind='structure', name=d.name, job_id=d.job_id,
                design_id=d.id, href='/designs/' + quote(d.job_id, safe='') + '?' +
                urlencode({'design_id': d.id, 'include_children': 'false'}))


def described_model(row):
    filename = (row.pdb_path or '').replace(chr(92), '/').rsplit('/', 1)[-1]
    return {**model(row), 'producer': row.producer, 'filename': filename}


async def get_model(db, rid):
    d = (await db.execute(select(Design.id, Design.name, Design.job_id, Design.pdb_path,
                                 Job.name.label('producer')).outerjoin(Job, Job.id == Design.job_id).where(
        Design.id == rid.removeprefix('structure:')))).first()
    if not d:
        raise HTTPException(404, 'Exact model unavailable')
    return described_model(d)


async def fr_results(db, design_id):
    jobs = (await db.execute(exact_jobs(db).where(Design.id == design_id).order_by(Job.created_at.desc(), Job.id))).all()
    if not jobs:
        return []
    summaries = defaultdict(list)
    for jid, sid in await db.execute(select(AnalysisRun.subject_id, AnalysisRun.id).where(
            AnalysisRun.subject_kind == 'job', AnalysisRun.subject_id.in_([r.analysis_id for r in jobs]),
            AnalysisRun.analysis_type == 'frustratometer_summary', AnalysisRun.status == 'completed'
    ).order_by(AnalysisRun.queued_at.desc(), AnalysisRun.id)):
        summaries[jid].append(sid)
    return [dict(job_id=r.analysis_id, name=r.analysis_name, status=r.status,
                 summary_ids=summaries[r.analysis_id], href='/designs/'+quote(r.analysis_id, safe='')) for r in jobs]


TABLE = 'protein_cohort_group_compare_v1'
STRUCTURAL = {'structural_surface_v1': ('jobs', 'design_id'),
              'cohort_structural_compare_v1': ('models', 'design_id'),
              'structural_cross_analysis_v1': ('jobs', 'medoid_design_id')}


async def index_published(session, run, payload):
    # Owner commit has already succeeded. Index failure must not alter that outcome.
    import logging
    try:
        await project_participants(session,run,payload)
        await session.commit()
    except Exception:
        logging.getLogger(__name__).exception('Participant lookup pending reconciliation')
        await session.rollback()


async def project_participants(db, run, payload):
    """Use published rows, never the selection's job list, to prove participation."""
    from sqlalchemy import delete, insert
    from database import StructureParticipant as Member
    if run.analysis_type not in {*STRUCTURAL,TABLE} or run.status != 'completed' or not isinstance(payload, dict):
        return None
    if run.analysis_type == TABLE:
        # A source observation is not proof of inclusion in an individual fit.
        rows = []
        collection, field = 'observations','design_id'
        for observation in (run.params_json or {}).get('observations',[]):
            for source in observation.get('source_models') or []:
                if (source['job_id'] in observation['source_job_ids'] and source['row'] in observation['source_rows']
                        and set(source['metrics']) <= set(observation['metrics'])):
                    rows.append(source)
    else:
        collection, field = STRUCTURAL[run.analysis_type]
        rows = payload.get(collection)
    if not isinstance(rows, list):
        return None
    ids = {r.get(field) for r in rows if isinstance(r,dict) and r.get(field)}
    owners = dict((await db.execute(select(Design.id,Design.job_id).where(Design.id.in_(ids)))).all())
    members = set()
    settings = run.params_json or {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        did = row.get(field)
        if did not in owners or owners[did] != row.get('job_id'):
            continue
        if collection == 'observations':
            members.add((did,'table input',f"row {row['row']}"))
            continue
        role = 'medoid' if field == 'medoid_design_id' else ('measured' if collection == 'jobs' else 'participant')
        scope = ':'.join(str(x) for x in [settings.get('receptor_chain') or settings.get('anchor_chain'),
                                         settings.get('partner_chain')] if x)
        members.add((did, role, scope))
        if row.get('is_reference'):
            members.add((did, 'reference', scope))
    before = {tuple(r) for r in await db.execute(select(Member.design_id,Member.role,Member.scope).where(Member.run_id==run.id))}
    if before == members:
        return 0
    await db.execute(delete(Member).where(Member.run_id==run.id))
    if members:
        await db.execute(insert(Member), [dict(run_id=run.id, design_id=d, role=r, scope=s) for d,r,s in sorted(members)])
    return len(before.symmetric_difference(members))


async def analyses(db, design_id):
    from database import StructureParticipant as Member
    stmt = select(AnalysisRun.id, AnalysisRun.analysis_type, AnalysisRun.status, Member.role, Member.scope).join(
        Member, Member.run_id == AnalysisRun.id).where(Member.design_id == design_id).order_by(AnalysisRun.queued_at.desc())
    results = [dict(run_id=r.id, kind=r.analysis_type, status=r.status, role=r.role, scope=r.scope) for r in await db.execute(stmt)]
    direct = select(AnalysisRun.id, AnalysisRun.analysis_type, AnalysisRun.status).where(
        AnalysisRun.subject_kind=='design',AnalysisRun.subject_id==design_id).order_by(AnalysisRun.queued_at.desc())
    results.extend(dict(run_id=r.id,kind=r.analysis_type,status=r.status,role='direct',scope='') for r in await db.execute(direct))
    # Pending work is an input selection only. A published result supersedes that label.
    indexed={x['run_id'] for x in results}
    pending = select(AnalysisRun.id,AnalysisRun.status,AnalysisRun.params_json['design_by_job']).where(
        AnalysisRun.analysis_type=='structural_surface_v1',AnalysisRun.params_json['design_by_job'].as_string().is_not(None))
    for rid,status,models in await db.execute(pending):
        if rid not in indexed and isinstance(models,dict) and design_id in models.values():
            results.append(dict(run_id=rid,kind='structural_surface_v1',status=status,role='selected',scope=''))
    return results


async def reconcile():
    """Admin-only, resumable command: python -m services.subjects. No scientific execution."""
    from database import async_session
    from services.analysis_runs import load_analysis_result
    async with async_session() as db:
        ids = list(await db.scalars(select(AnalysisRun.id).where(AnalysisRun.status=='completed',
            AnalysisRun.analysis_type.in_([*STRUCTURAL,TABLE])).order_by(AnalysisRun.id)))
    changed = 0
    unavailable = []
    for rid in ids:
        async with async_session() as db:
            run = await db.get(AnalysisRun, rid)
            count = await project_participants(db,run,load_analysis_result(run)) if run else None
            if count is None:
                unavailable.append(rid)
            else:
                changed += count
                await db.commit()
    return dict(runs=len(ids), changed=changed, unavailable=unavailable)


if __name__ == '__main__':
    import asyncio
    print(asyncio.run(reconcile()))
