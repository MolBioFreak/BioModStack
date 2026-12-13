"""Named input occurrences, resolved from the committed producer, not from labels.

The Job owns its immutable submission and Designs own their output keys. A new
attempt therefore appears after commit, including attempts with no output. There
is no second publication transaction or attachment to undo when a job vanishes.
"""
from collections import defaultdict
from hashlib import sha256
import json

from fastapi import HTTPException
from sqlalchemy import case, cast, func, literal, select, true, union_all
from sqlalchemy.dialects.postgresql import JSONB
from database import Design, Job, SubjectLink


PREFIX = 'input:'
# Only native protein-prediction submissions. Other domains have different access
# controls and differently interpreted payloads (especially family alignments).
PREDICTORS = ('protenix', 'boltz2', 'boltz_cp_experimental', 'esmfold2')


def _components(params,parts):
    batch=params.get('sequence_batch_entries')
    if not batch:
        for i,part in enumerate(parts):
            yield i,part,None
        return
    from services.nextflow import sequence_batch_roster
    replace=str(params.get('sequence_batch_component_id') or '').strip()
    chosen=None
    protein_parts=[p for p in parts if isinstance(p,dict) and p.get('type')=='protein']
    implicit_receptor=(not replace and len(protein_parts)==1
                       and not params.get('binder_chains') and not params.get('primary_chain_id'))
    for i,part in enumerate(parts):
        if not isinstance(part,dict):
            continue
        if replace and part.get('id')==replace:
            chosen=part
        elif isinstance(part.get('id'),str) and (
            (replace and replace not in (part.get('copy_ids') or []))
            or implicit_receptor
        ):
            yield i,part,None
    for entry in sequence_batch_roster(params):
        index=int(entry['batch_index'])
        target=dict(chosen or {},type='protein',sequence=entry['sequence'],name=entry['label'])
        yield -index,target,entry['name']


def output_target(path):
    # Match the producing Job's canonical batch key in retained output paths:
    # nested seed layout (.../<target>/seed_*/predictions/<target>_(sample|model)*)
    # and flat predictions layout (.../pdb_files/predictions/<target>_(sample|model)*).
    # A mismatched parent directory or arbitrary filename is not ownership.
    parts=str(path or '').replace(chr(92),'/').split('/')
    if len(parts)<3 or parts[-2]!='predictions':
        return None
    stem=parts[-1].rsplit('.',1)[0]
    target=None
    for marker in ('_sample','_model'):
        head,sep,suffix=stem.rpartition(marker)
        if sep and head and suffix.lstrip('_').isdigit():
            target=head
            break
    if not target:
        return None
    if parts[-3].startswith('seed_'):
        return target if len(parts)>=4 and target==parts[-4] else None
    if parts[-3]=='pdb_files':
        return target
    return None


def contains(row,path):
    return not row.get('batch_target') or row['batch_target']==output_target(path)


async def selected_outputs(db,rows):
    owners=set()
    targets=defaultdict(set)
    for row in rows:
        if row.get('batch_target'):
            targets[row['job_id']].add(row['batch_target'])
        else:
            owners.add(row['job_id'])
    exact=set()
    if targets:
        query=select(Design.id,Design.job_id,Design.pdb_path).where(Design.job_id.in_(targets))
        for key,jid,path in await db.execute(query):
            if output_target(path) in targets[jid]:
                exact.add(key)
    return Design.job_id.in_(owners) | Design.id.in_(exact)


def _occurrences(job, *, sequence=False):
    if job.model_id not in PREDICTORS or not isinstance(job.params, dict):
        return []
    params = job.params
    parts = params.get('complex_components')
    if not parts:
        parts = [dict(type='protein', name=params.get('sequence_name'), sequence=params.get('sequence'))]
    if not isinstance(parts, list):
        return []
    rows = []
    for i, part, target in _components(params,parts):
        if not isinstance(part, dict) or part.get('type') != 'protein':
            continue
        seq = part.get('sequence')
        if not isinstance(seq, str) or not seq.strip():
            continue
        # No cross-job deduplication. An edited source cannot retarget a link.
        digest = sha256(json.dumps([target,part] if target else part, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        primary = str(part.get('id') or '')
        copies = part.get('copy_ids')
        if not isinstance(copies, list):
            copies = [primary] if primary and part.get('count', 1) == 1 else []
        row = dict(id=f'{PREFIX}{job.id}:{i}:{digest}', name=str(part.get('name') or job.name),
                   kind='protein input', component=primary, ordinal=i, job_id=job.id,
                   copies=copies, copy_count=part.get('count', 1), length=len(seq),
                   producer=job.name, status=job.status, source_digest=digest)
        if target:
            row.update(batch_index=-i,batch_target=target)
        if sequence:
            row['sequence'] = seq
            row['msa_provider'] = params.get('msa_provider')
            row['msa_setting'] = params.get(job.model_id + '_use_msa')
        rows.append(row)
    return rows


def _job(key):
    return key.split(':', 2)[1]


async def for_jobs(db, ids, *, sequence=False):
    result = defaultdict(list)
    if ids:
        query = select(Job.id, Job.name, Job.model_id, Job.params, Job.status).where(
            Job.id.in_(ids), Job.model_id.in_(PREDICTORS))
        for job in await db.execute(query):
            result[job.id] = _occurrences(job, sequence=sequence)
    return result


async def resolve_inputs(db, keys, *, sequence=False):
    refs = {k for k in keys if k.startswith(PREFIX)}
    jobs = await for_jobs(db, {_job(k) for k in refs}, sequence=sequence)
    return {x['id']:x for rows in jobs.values() for x in rows if x['id'] in refs}


async def get_input(db, key):
    item = (await resolve_inputs(db, [key], sequence=True)).get(key)
    if not item:
        raise HTTPException(404, 'This exact input is no longer available')
    item['output_count'] = await db.scalar(select(func.count()).select_from(Design).where(
        await selected_outputs(db,[item])))
    return item


async def curated_jobs(db, actor, rid):
    # Only deliberate component assertions. Reference, related and comparison
    # links must not widen the selection of models for a named record.
    keys = await db.scalars(select(SubjectLink.ref).where(
        SubjectLink.owner==actor, SubjectLink.subject_id==rid,
        SubjectLink.latest.is_not(None), SubjectLink.withdrawn.is_(False),
        SubjectLink.role=='component', SubjectLink.ref.startswith(PREFIX)))
    return await selected_outputs(db,(await resolve_inputs(db, keys)).values())


def _index(db, job_ids, term):
    # Page the native JSON relation, not Python copies of all submissions. The
    # component ordinal is the original array position, including skipped ligands.
    component = Job.params['complex_components']
    if db.get_bind().dialect.name == 'sqlite':
        array = func.json_extract(Job.params, '$.complex_components')
        parts = func.json_each(array).table_valued('key', 'value', 'type', joins_implicitly=True)
        obj = case((parts.c.type == 'object', parts.c.value), else_='{}')
        def field(key):
            return func.json_extract(obj, '$.' + key)
        ordinal = parts.c.key
        single = func.coalesce(func.json_array_length(array),0) == 0
        batch = func.json_extract(Job.params, '$.sequence_batch_entries')
        entries = func.json_each(batch).table_valued('key','value','type',joins_implicitly=True)
        value = case((entries.c.type=='object',entries.c.value),else_='{}')
        bname,bseq,bpos = func.json_extract(value,'$.name'),func.json_extract(value,'$.sequence'),-entries.c.key-1
        no_batch = func.coalesce(func.json_array_length(batch),0)==0
    else:
        array = cast(component, JSONB)
        valid = func.jsonb_typeof(array) == 'array'
        array = case((valid, array), else_=cast(literal('[]'), JSONB))
        parts = func.jsonb_array_elements(array).table_valued('value', with_ordinality='ord').render_derived()
        def field(key):
            return cast(parts.c.value, JSONB)[key].astext
        ordinal = parts.c.ord - 1
        single = func.jsonb_array_length(array) == 0
        batch = cast(Job.params['sequence_batch_entries'],JSONB)
        batch = case((func.jsonb_typeof(batch)=='array',batch),else_=cast(literal('[]'),JSONB))
        entries = func.jsonb_array_elements(batch).table_valued('value',with_ordinality='ord').render_derived()
        value = cast(entries.c.value, JSONB)
        bname,bseq,bpos = value['name'].astext,value['sequence'].astext,-entries.c.ord
        no_batch = func.jsonb_array_length(batch)==0
    base = [Job.model_id.in_(PREDICTORS)]
    if job_ids is not None:
        base.append(Job.id.in_(job_ids))
    def projection(position, name, seq):
        label = func.coalesce(func.nullif(name, ''), Job.name)
        query = select(Job.id.label('jid'),position.label('position'),label.label('label')).where(
            *base, func.length(func.trim(seq)) > 0)
        if term:
            query = query.where(label.icontains(term, autoescape=True) | Job.name.icontains(term, autoescape=True)
                                | (Job.id == term) | seq.icontains(term, autoescape=True))
        return query
    batch_comp = func.coalesce(Job.params['sequence_batch_component_id'].as_string(), '')
    multiple = projection(ordinal,field('name'),field('sequence')).select_from(Job).join(parts,true()).where(
        field('type') == 'protein',no_batch | (field('id') != batch_comp))
    only = projection(literal(0),Job.params['sequence_name'].as_string(),Job.params['sequence'].as_string()).where(single,no_batch)
    targets = projection(bpos,bname,bseq).select_from(Job).join(entries,true())
    return union_all(multiple,only,targets).subquery()


async def page_inputs(db, job_ids, q, offset, limit):
    index = _index(db,job_ids,q.strip())
    page = (await db.execute(select(index,func.count().over().label('total')).order_by(
        index.c.label,index.c.jid,index.c.position).limit(limit).offset(offset))).all()
    if not page:
        total = await db.scalar(select(func.count()).select_from(index)) if offset else 0
        return dict(items=[],total=total,offset=offset)
    ids = {r.jid for r in page}
    owners = await for_jobs(db,ids)
    rows = {(jid,r['ordinal']):r for jid,items in owners.items() for r in items}
    counts = dict((await db.execute(select(Design.job_id,func.count()).where(
        Design.job_id.in_(ids)).group_by(Design.job_id))).all())
    from collections import Counter
    targets = {row['job_id'] for row in rows.values() if row.get('batch_target')}
    separate = Counter()
    if targets:
        outputs = await db.execute(select(Design.job_id,Design.pdb_path).where(Design.job_id.in_(targets)))
        separate.update((jid,output_target(path)) for jid,path in outputs)
    def total(row):
        return separate[row['job_id'],row['batch_target']] if 'batch_target' in row else counts.get(row['job_id'],0)
    items = [dict(rows[r.jid,r.position],output_count=total(rows[r.jid,r.position]))
             for r in page if (r.jid,r.position) in rows]
    return dict(items=items,total=page[0].total,offset=offset)
