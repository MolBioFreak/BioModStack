"""Subject library: names and assertions, not copies of producer-owned results."""
import json
from hashlib import sha256
from urllib.parse import quote, urlencode
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from database import UserSequence, SubjectSequenceSnapshot as Snapshot, Design, Job, SubjectLink, SubjectRevision as Record, get_session
from services import subject_inputs as inputs
from services.subjects import analyses, described_model, exact_jobs, fr_results, get_model, model
from routers._project_auth import _mutation_principal, _require_mutation_owner
from molbio_database import get_molbio_session
from services.subject_sources import options, external, require_molecular, dna_query, dna_entry, receipt_entry, Rev
from experiment_database import get_experiment_session
from experiment_models import ExperimentResearchRecord as Note, ExperimentResource, ExperimentExternalEntityReceipt as Receipt

router = APIRouter(prefix='/subjects', tags=['subjects'])
Session = Annotated[AsyncSession, Depends(get_session)]
Actor = Annotated[str, Depends(_mutation_principal)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
Kind = Literal['protein', 'construct', 'variant', 'complex', 'structure', 'ensemble']


Molecular = Annotated[AsyncSession, Depends(get_molbio_session)]
Projects = Annotated[AsyncSession, Depends(get_experiment_session)]
MEMBERSHIP = 'bms.subject-membership.v1'


class Membership(BaseModel):
    model_config = ConfigDict(extra='forbid')
    project_id: Label
    include: bool


async def membership_heads(projects, project_id, request):
    actor = await _require_mutation_owner(request, projects, resource_id=project_id)
    resource = await projects.get(ExperimentResource,project_id)
    if resource.kind != 'workspace':
        raise HTTPException(404, 'Project not found')
    rows = await projects.execute(select(Note.resource_id,Note.body).where(
        Note.subject_resource_id==project_id, Note.author==actor, Note.record_kind=='decision',
        Note.body.contains(MEMBERSHIP)).order_by(Note.created_at.desc(),Note.resource_id.desc()))
    result = {}
    for key, raw in rows:
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if (isinstance(entry,dict) and entry.get('schema') == MEMBERSHIP and
                isinstance(entry.get('record'),str) and isinstance(entry.get('include'),bool)):
            result.setdefault(entry['record'], (key,entry['include']))
    return result


@router.get('/{rid}/memberships')
async def memberships(rid: str, db: Session, actor: Actor, request: Request, projects: Projects):
    await reference(db,actor,rid)
    candidates = await projects.scalars(select(Note.workspace_id).where(Note.author==actor,
        Note.subject_resource_id==Note.workspace_id,Note.record_kind=='decision',
        Note.body.contains(MEMBERSHIP), Note.body.contains(rid,autoescape=True)).distinct())
    included=[]
    for pid in candidates:
        try:
            members=await membership_heads(projects,pid,request)
        except HTTPException as exc:
            if exc.status_code in (403,404):
                continue
            raise
        if members.get(rid,(None,False))[1]:
            included.append(pid)
    return dict(project_ids=sorted(included))


@router.post('/{rid}/membership')
async def membership(rid: str, body: Membership, db: Session, actor: Actor, request: Request, projects: Projects):
    from experiment_services import append_research_record
    project = body.project_id
    if rid.startswith('job:'):
        raise HTTPException(422, 'Use project job attachments for jobs')
    before = await membership_heads(projects, project, request)
    prior, included = before.get(rid, (None,False))
    if included == body.include:
        return dict(id=prior, included=included)
    record = await reference(db, actor, rid) if body.include else {}
    decision = dict(schema=MEMBERSHIP, record=rid, revision=record.get('revision'), include=body.include)
    note = await append_research_record(projects, workspace_id=project, subject_resource_id=project,
        record_kind='decision', author=actor, body=json.dumps(decision,sort_keys=True,separators=(',',':')),
        supersedes_record_id=prior)
    receipt = note.resource_id
    await projects.commit()
    return dict(id=receipt, included=body.include)


class Metadata(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    name: Label
    aliases: list[Label] = Field(default_factory=list, max_length=100)
    organism: str = Field(default='', max_length=255)
    accession: str = Field(default='', max_length=255)
    notes: str = Field(default='', max_length=8000)


class Create(Metadata):
    kind: Kind


class Edit(Metadata):
    expected_revision: int = Field(ge=1)
    archived: bool = False


def display(row):
    return dict(id=row.id, kind=row.kind, revision=row.revision, name=row.name,
                archived=row.archived, created_at=row.created_at.isoformat(), **row.details)


async def current(db, actor, rid, revision=None):
    query = select(Record).where(Record.owner == actor, Record.id == rid)
    if revision is not None:
        query = query.where(Record.revision == revision)
    row = await db.scalar(query.order_by(Record.revision.desc()).limit(1))
    if row is None:
        raise HTTPException(404, 'Record not found')
    return row


def revision_row(actor, body, old=None, key=None):
    details = body.model_dump(include={'aliases', 'organism', 'accession', 'notes'})
    if old:
        for k in details:
            if k not in body.model_fields_set:
                details[k] = old.details[k]
        aliases = list(details['aliases'])
        if old.name != body.name:
            aliases.append(old.name)
        details['aliases'] = list(dict.fromkeys(a for a in aliases if a != body.name))
    search = '|'.join([body.name, *details['aliases'], details['organism'], details['accession']])
    return Record(id=old.id if old else str(uuid4()), owner=actor, creation_key=key,
                  revision=old.revision + 1 if old else 1, name=body.name, details=details,
                  search_key=search.casefold(), kind=old.kind if old else body.kind,
                  archived=(body.archived if 'archived' in body.model_fields_set else old.archived) if old else False)


@router.post('')
async def create(body: Create, db: Session, actor: Actor, idempotency_key: Annotated[Label, Header()]):
    if idempotency_key.startswith(inputs.PREFIX):
        raise HTTPException(409,'Reserved source key')
    row = revision_row(actor, body, key=idempotency_key)
    db.add(row)
    try:
        await db.commit()
        await db.refresh(row)
    except IntegrityError:
        await db.rollback()
        other = await db.scalar(select(Record).where(Record.owner == actor, Record.creation_key == idempotency_key))
        if not other or (other.name, other.kind, other.details) != (body.name, body.kind, body.model_dump(exclude={'name','kind'})):
            raise HTTPException(409, 'Creation key already used for a different record')
        row = other
    return display(row)


@router.post('/{rid}/revisions')
async def revise(rid: str, body: Edit, db: Session, actor: Actor):
    old = await current(db, actor, rid)
    if old.revision != body.expected_revision:
        raise HTTPException(409, display(old))
    row = revision_row(actor, body, old)
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, display(await current(db, actor, rid)))
    await db.refresh(row)
    return display(row)


def heads(actor):
    latest = select(Record.id, func.max(Record.revision).label('rev')).where(
        Record.owner == actor).group_by(Record.id).subquery()
    return select(Record).join(latest, (Record.id == latest.c.id) & (Record.revision == latest.c.rev))


async def project_producers(projects, project_id):
    return set(await projects.scalars(select(Receipt.entity_id).where(
        Receipt.workspace_id==project_id, Receipt.store_id=='core',
        Receipt.entity_kind=='typed_core_job_result')))


async def derived_records(db, actor, producers):
    if not producers:
        return set()
    # Resolved source keys only. No inference from neighboring records, labels,
    # sequence hashes, or project membership of a different attempt.
    candidates = (await db.execute(select(SubjectLink.subject_id,SubjectLink.ref).where(
        SubjectLink.owner==actor,SubjectLink.latest.is_not(None),SubjectLink.withdrawn.is_(False),
        SubjectLink.role=='component',SubjectLink.ref.startswith(inputs.PREFIX)))).all()
    refs = {key for _,key in candidates if key.split(':',2)[1] in producers}
    valid = await inputs.resolve_inputs(db,refs)
    return {rid for rid,key in candidates if key in valid}


@router.get('')
async def search(db: Session, actor: Actor, request: Request, projects: Projects, project_id: str | None = None, q: str = '', kind: Kind | None = None,
                 archived: bool = False, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)):
    query = heads(actor).where(Record.archived == archived)
    if project_id:
        members = await membership_heads(projects,project_id,request)
        direct = {key for key,(_,active) in members.items() if active}
        inferred = await derived_records(db, actor, await project_producers(projects,project_id))
        query = query.where(Record.id.in_(direct | inferred))
    if q.strip():
        seq_match = select(SubjectLink.subject_id).join(Snapshot, (SubjectLink.ref == Snapshot.ref) &
            (SubjectLink.owner == Snapshot.owner)).where(SubjectLink.owner==actor, SubjectLink.latest.is_not(None),
            SubjectLink.withdrawn.is_(False), Snapshot.sequence.icontains(q.strip(),autoescape=True))
        query = query.where(Record.search_key.contains(q.strip().casefold(), autoescape=True) | Record.id.in_(seq_match))
    if kind:
        query = query.where(Record.kind == kind)
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    page = await db.scalars(query.order_by(Record.name, Record.id).offset(offset).limit(limit))
    items = [display(r) for r in page]
    if items:
        component_links = (await db.execute(select(SubjectLink.subject_id,SubjectLink.ref).where(
            SubjectLink.owner==actor,SubjectLink.latest.is_not(None),SubjectLink.withdrawn.is_(False),
            SubjectLink.subject_id.in_([item['id'] for item in items]),SubjectLink.role=='component',
            SubjectLink.ref.startswith(inputs.PREFIX)).order_by(SubjectLink.created_at,SubjectLink.id))).all()
        resolved = await inputs.resolve_inputs(db,[key for _,key in component_links])
        by_id = {item['id']:item for item in items}
        for rid,key in component_links:
            if key in resolved:
                entry = by_id[rid]
                entry.setdefault('producer',resolved[key]['producer'])
                entry.setdefault('copies',resolved[key]['copies'])
                entry['input_count'] = entry.get('input_count',0)+1
    if project_id:
        for item in items:
            item['membership'] = 'direct' if item['id'] in direct else 'from prediction'
    return dict(items=items, total=total, offset=offset)


def sequence_key(row):
    return 'aa:' + row.id + ':' + sha256(row.sequence.encode()).hexdigest()


async def freeze_sequence(db, actor, key):
    if await db.get(Snapshot,(actor,key)):
        return
    parts = key.split(':')
    row = await db.get(UserSequence,parts[1]) if len(parts)==3 else None
    if row is None or sequence_key(row) != key:
        raise HTTPException(409,'Sequence changed. Choose the intended version again.')
    db.add(Snapshot(owner=actor,ref=key,name=row.name,sequence=row.sequence))


@router.get('/sources')
async def sources(db: Session, actor: Actor, projects: Projects, molecular: Molecular, request: Request,
                  kind: Literal['job','protein_sequence','molecular','project_evidence','alignment','sequencing','statistics','molecular_evidence'],
                  project_id: str | None=None, q: str='',
                  offset: int=Query(0,ge=0),limit: int=Query(25,ge=1,le=100)):
    if kind == 'job':
        query = select(Job.id, Job.name, Job.model_id, Job.status)
        if q.strip():
            query = query.where((Job.id == q.strip()) | Job.name.icontains(q.strip(), autoescape=True))
        total = await db.scalar(select(func.count()).select_from(query.subquery()))
        rows = await db.execute(query.order_by(Job.created_at.desc(), Job.id).offset(offset).limit(limit))
        return dict(total=total, items=[dict(id='job:'+r.id, name=r.name, kind='job',
                    producer=r.model_id, status=r.status) for r in rows])
    if kind != 'protein_sequence':
        if kind != 'molecular':
            if not project_id:
                raise HTTPException(422,'Choose a project')
            await _require_mutation_owner(request, projects, resource_id=project_id)
        return await options(kind, project_id, q.strip(), offset, limit, projects, molecular)
    query = select(UserSequence)
    if q.strip():
        query = query.where(UserSequence.name.icontains(q.strip(),autoescape=True) |
                            UserSequence.sequence.icontains(q.strip(),autoescape=True))
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.scalars(query.order_by(UserSequence.name, UserSequence.id).offset(offset).limit(limit))
    return dict(total=total,items=[dict(id=sequence_key(r),name=r.name,kind=kind,organism=r.organism,
                                     accession=r.uniprot_id or r.ncbi_id,length=r.length) for r in rows])


class Link(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    ref: Label
    role: Literal['model', 'component', 'variant', 'derived', 'reference', 'related', 'sequence', 'input', 'output', 'alignment', 'sample', 'observation', 'analysis', 'encoding', 'comparison']
    scope: str = Field(default='', max_length=255)
    withdraw: bool = False


async def reference(db, actor, key):
    if key.startswith(inputs.PREFIX):
        return await inputs.get_input(db, key)
    if key.startswith('aa:'):
        row = await db.get(Snapshot,(actor,key))
        if not row:
            raise HTTPException(404,'Sequence snapshot unavailable')
        return dict(id=key,name=row.name,kind='protein sequence',sequence=row.sequence)
    if key.startswith('structure:'):
        return await get_model(db, key)
    if key.startswith('job:'):
        jid = key[4:]
        name = await db.scalar(select(Job.name).where(Job.id == jid))
        if name is None:
            raise HTTPException(404,'Job unavailable')
        return dict(id=key, name=name, kind='job', href='/jobs/'+quote(jid, safe=''))
    return display(await current(db, actor, key))


def row_scope(scope):
    if scope.startswith('row:'):
        try:
            pair = json.loads(scope[4:])
        except ValueError:
            return None
        if isinstance(pair,list) and len(pair)==2 and all(isinstance(x,str) and x for x in pair):
            return pair
    return None


@router.post('/{rid}/links')
async def associate(rid: str, body: Link, db: Session, actor: Actor, request: Request, projects: Projects, molecular: Molecular):
    if rid == body.ref or rid.startswith('job:'):
        raise HTTPException(422, 'Choose a distinct source')
    await reference(db, actor, rid)
    if not body.withdraw:
        if body.ref.startswith('aa:'):
            await freeze_sequence(db, actor, body.ref)
        elif body.ref.startswith(('receipt:','dna:')):
            selected = await external(body.ref, projects, molecular, lambda pid: _require_mutation_owner(request,projects,resource_id=pid))
            if body.role=='alignment' and body.scope.startswith('row:'):
                from services.family_msa.results import project_result_data, document
                pair = row_scope(body.scope)
                if not pair or not selected.get('receipt_id'):
                    raise HTTPException(422,'Choose the alignment member and exact row')
                entries, read = await project_result_data(projects,selected['project_id'],selected['receipt_id'])
                if not any(x['id']==pair[0] and x['role']=='alignment' for x in entries):
                    raise HTTPException(422,'Alignment member not found')
                data = await document(entries,read,pair[0])
                if sum(row['row_id']==pair[1] for row in data['rows'])!=1:
                    raise HTTPException(422,'Exact alignment row unavailable')
        else:
            await reference(db, actor, body.ref)
    data = dict(owner=actor, subject_id=rid, ref=body.ref, role=body.role, scope=body.scope)
    key = sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    for attempt in range(2):
        existing = await db.scalar(select(SubjectLink).where(SubjectLink.latest == key))
        if existing and existing.withdrawn == body.withdraw:
            return {'id': existing.id, 'withdrawn': body.withdraw}
        if not existing and body.withdraw:
            raise HTTPException(404, 'Link not found')
        try:
            if existing:
                existing.latest = None
                await db.flush()
            row = SubjectLink(**data, latest=key, withdrawn=body.withdraw)
            db.add(row)
            await db.flush()
            link_id = row.id
            await db.commit()
            return {'id': link_id, 'withdrawn': body.withdraw}
        except IntegrityError:
            await db.rollback()
    raise HTTPException(409, 'Relationship changed, refresh to review')


async def linked(db, actor, rid, projects, molecular, request, offset, limit):
    query = select(SubjectLink).where(SubjectLink.owner == actor,
        SubjectLink.latest.is_not(None), SubjectLink.withdrawn.is_(False),
        (SubjectLink.subject_id == rid) | (SubjectLink.ref == rid))
    labels, meta = {}, {}
    hidden=set(await db.scalars(query.with_only_columns(SubjectLink.ref).where(SubjectLink.ref.startswith('receipt:'))))
    source_keys={key.split(':')[1] for key in hidden}
    authorized={}
    alignments={}
    if source_keys:
        try:
            for row in await projects.scalars(select(Receipt).where(Receipt.id.in_(source_keys))):
                if row.workspace_id not in authorized:
                    try:
                        await _require_mutation_owner(request,projects,resource_id=row.workspace_id)
                        authorized[row.workspace_id]=True
                    except HTTPException:
                        authorized[row.workspace_id]=False
                if authorized[row.workspace_id]:
                    item=receipt_entry(row)
                    hidden.discard(item['id'])
                    labels[item['id']]=item['name']
                    meta[item['id']]=(item['kind'], None)
                    if row.entity_kind in ('family_msa_import','family_msa_job_result'):
                        alignments[item['id']]=item
        except SQLAlchemyError:
            await projects.rollback()
        if hidden:
            query=query.where(SubjectLink.ref.not_in(hidden))
    links=(await db.scalars(query.order_by(SubjectLink.created_at,SubjectLink.id).offset(offset).limit(limit+1))).all()
    keys = {x.ref if x.subject_id == rid else x.subject_id for x in links}
    if keys:
        for k, v in (await inputs.resolve_inputs(db, keys)).items():
            labels[k] = v['name']
            copies_lbl = f"Input {', '.join(v['copies'])}" if v.get('copies') else None
            ctx = ' · '.join(p for p in (v.get('producer'), copies_lbl) if p) or None
            meta[k] = ('protein input', ctx)
        for key,name in await db.execute(select(Snapshot.ref,Snapshot.name).where(Snapshot.owner==actor,Snapshot.ref.in_(keys))):
            labels[key]=name
            meta[key]=('protein sequence', None)
        for x in await db.scalars(heads(actor).where(Record.id.in_(keys))):
            labels[x.id] = x.name
            ctx = ' · '.join(p for p in (x.details.get('organism'), x.details.get('accession')) if p) or None
            meta[x.id] = (x.kind, ctx)
        structure_ids = [key[10:] for key in keys if key.startswith('structure:')]
        if structure_ids:
            for key, name, pdb_path, producer in await db.execute(
                select(Design.id, Design.name, Design.pdb_path, Job.name.label('producer'))
                .outerjoin(Job, Job.id == Design.job_id)
                .where(Design.id.in_(structure_ids))
            ):
                labels['structure:' + key] = name
                filename = (pdb_path or '').replace(chr(92), '/').rsplit('/', 1)[-1]
                ctx = ' · '.join(p for p in (producer, filename) if p) or None
                meta['structure:' + key] = ('structure', ctx)
        job_ids = [key[4:] for key in keys if key.startswith('job:')]
        if job_ids:
            for key, name, model_id in await db.execute(select(Job.id, Job.name, Job.model_id).where(Job.id.in_(job_ids))):
                labels['job:' + key] = name
                meta['job:' + key] = ('job', model_id)
    dna_ids=[key.split(':')[1] for key in keys if key.startswith('dna:')]
    if dna_ids:
        try:
            require_molecular()
            for row in await molecular.execute(dna_query().where(Rev.id.in_(dna_ids))):
                item=dna_entry(row)
                labels[item['id']]=item['name']
                meta[item['id']]=(item['kind'], None)
        except (HTTPException,SQLAlchemyError):
            await molecular.rollback()
    # Only the visible page, in bulk. Numbers describe the linked model, never the parent.
    coverage = {}
    model_ids = [k.removeprefix('structure:') for k in keys if k.startswith('structure:')]
    if model_ids:
        resolved = await resolve_models(db, model_ids)
        for item in resolved['items']:
            coverage[item['id']] = dict(
                frustration=sum(bool(ids) for ids in item['summaries'].values()),
                surface=len({a['run_id'] for a in item['analyses'] if a['role'] == 'measured'}),
                comparison=len({a['run_id'] for a in item['analyses'] if a['role'] == 'participant'}),
            )
    result = []
    for x in links[:limit]:
        key = x.ref if x.subject_id == rid else x.subject_id
        row_href = None
        pair = row_scope(x.scope) if x.role=='alignment' and key in alignments else None
        if pair:
            item=alignments[key]
            row_href='/alignments?'+urlencode(dict(project_id=item['project_id'],receipt_id=item['receipt_id'],
                                                  artifact_id=pair[0],row_id=pair[1]))
        other_kind, other_context = meta.get(key, (None, None))
        result.append(dict(id=x.id, subject_id=x.subject_id, ref=x.ref, role=x.role, scope=x.scope,row_href=row_href,
                           other_id=key, name=labels.get(key), other_kind=other_kind, other_context=other_context,
                           model_coverage=coverage.get(key), outgoing=x.subject_id==rid))
    return result,len(links)>limit


class Adopt(BaseModel):
    model_config = ConfigDict(extra='forbid')
    inputs: list[Label] = Field(min_length=1,max_length=200)


async def attached_records(db, actor, components):
    if not components:
        return
    by_key = {r['id']:r for r in components}
    for r in components:
        r['records'] = []
    current_rows = heads(actor).subquery()
    refs = select(SubjectLink.ref,current_rows.c.name,current_rows.c.id,SubjectLink.scope).join(
        current_rows,current_rows.c.id==SubjectLink.subject_id).where(
        SubjectLink.owner==actor,SubjectLink.latest.is_not(None),SubjectLink.withdrawn.is_(False),
        SubjectLink.role=='component',SubjectLink.ref.in_(by_key),current_rows.c.archived.is_(False))
    for ref,name,rid,scope in await db.execute(refs):
        by_key[ref]['records'].append(dict(id=rid,name=name,scope=scope))


@router.post('/adopt')
async def adopt(body: Adopt, db: Session, actor: Actor):
    """Name selected input occurrences without claiming identical sequences are one protein."""
    keys = list(dict.fromkeys(body.inputs))
    rows = await inputs.resolve_inputs(db,keys)
    if len(rows)!=len(keys):
        raise HTTPException(409,'One or more selected inputs changed. Refresh to review.')
    for attempt in range(2):
        existing = dict((await db.execute(select(Record.creation_key,Record.id).where(
            Record.owner==actor,Record.creation_key.in_(keys)))).all())
        items = []
        for key in keys:
            if key not in existing:
                row = revision_row(actor,Create(name=rows[key]['name'][:255],kind='construct'),key=key)
                db.add(row)
                data = dict(owner=actor,subject_id=row.id,ref=key,role='component',scope='')
                identity = sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()
                db.add(SubjectLink(**data,latest=identity,withdrawn=False))
                rid = row.id
            else:
                # Never resurrect an intentionally withdrawn relationship on replay.
                rid = existing[key]
            items.append(dict(id=rid,ref=key))
        try:
            await db.commit()
            return dict(items=items,created=len(keys)-len(existing))
        except IntegrityError:
            await db.rollback()
    raise HTTPException(409,'Concurrent edit. Refresh the inputs.')


@router.get('/inputs')
async def named_inputs(db: Session, actor: Actor, request: Request, projects: Projects,
                       project_id: str | None = None, q: str = '', offset: int=Query(0,ge=0),
                       limit: int=Query(50,ge=1,le=200)):
    producers = None
    if project_id:
        await _require_mutation_owner(request,projects,resource_id=project_id)
        producers = await project_producers(projects,project_id)
    page = await inputs.page_inputs(db,producers,q,offset,limit)
    await attached_records(db,actor,page['items'])
    return page


@router.get('/models')
async def models(db: Session, actor: Actor, request: Request, projects: Projects, project_id: str | None = None, q: str = '', job_id: str | None = None,
                 subject_id: Label | None = None,
                 coverage: Literal['unlinked','frustration','no_frustration','surface','no_surface','comparison','direct']|None=None,
                 offset: int = Query(0,ge=0), limit: int = Query(50,ge=1,le=200)):
    statement = select(Design.id, Design.name, Design.job_id, Design.pdb_path, Job.name.label('producer')).join(Job, Job.id == Design.job_id)
    if q.strip():
        term = q.strip()
        matches = ((Design.id == term) | Design.name.icontains(term,autoescape=True) |
                   Job.name.icontains(term,autoescape=True))
        if '/' not in term and chr(92) not in term:
            path = func.replace(Design.pdb_path, chr(92), '/')
            matches = matches | (path == term) | path.endswith('/' + term, autoescape=True)
        statement = statement.where(matches)
    if project_id:
        members = await membership_heads(projects, project_id, request)
        selected = [k[10:] for k,(_,active) in members.items() if active and k.startswith('structure:')]
        native = await projects.execute(select(Receipt.entity_kind,Receipt.entity_id).where(
            Receipt.workspace_id==project_id, Receipt.store_id=='core',
            Receipt.entity_kind.in_(['design','typed_core_job_result','native_binder_job_result'])))
        producers = []
        for category, key in native:
            (selected if category=='design' else producers).append(key)
        statement = statement.where(Design.job_id.in_(producers) | Design.id.in_(selected))
    if subject_id and subject_id.startswith(inputs.PREFIX):
        source_input = await inputs.get_input(db,subject_id)
        statement = statement.where(await inputs.selected_outputs(db,[source_input]))
    elif subject_id is not None:
        await current(db, actor, subject_id)
        active = (SubjectLink.owner==actor,SubjectLink.latest.is_not(None),SubjectLink.withdrawn.is_(False))
        outbound = select(func.substr(SubjectLink.ref,11)).where(
            *active,SubjectLink.subject_id==subject_id,SubjectLink.ref.startswith('structure:'))
        inbound = select(func.substr(SubjectLink.subject_id,11)).where(
            *active,SubjectLink.ref==subject_id,SubjectLink.subject_id.startswith('structure:'))
        job_inputs = await inputs.curated_jobs(db,actor,subject_id)
        statement = statement.where(Design.id.in_(outbound.union_all(inbound)) | job_inputs)
    if coverage=='direct':
        if not project_id:
            raise HTTPException(422,'Choose a project for direct membership')
        statement=statement.where(Design.id.in_([k[10:] for k,(_,active) in members.items() if active and k.startswith('structure:')]))
    elif coverage=='unlinked':
        current_records = heads(actor).subquery()
        active_records = select(current_records.c.id).where(current_records.c.archived.is_(False))
        active = (SubjectLink.owner==actor,SubjectLink.latest.is_not(None),SubjectLink.withdrawn.is_(False))
        outbound = select(func.substr(SubjectLink.ref,11)).where(
            *active,SubjectLink.subject_id.in_(active_records),SubjectLink.ref.startswith('structure:'))
        inbound = select(func.substr(SubjectLink.subject_id,11)).where(
            *active,SubjectLink.ref.in_(active_records),SubjectLink.subject_id.startswith('structure:'))
        keys = await db.scalars(select(SubjectLink.ref).where(*active,
            SubjectLink.subject_id.in_(active_records),SubjectLink.role=='component',SubjectLink.ref.startswith(inputs.PREFIX)))
        linked_outputs = await inputs.selected_outputs(db,(await inputs.resolve_inputs(db,keys)).values())
        statement = statement.where(Design.id.not_in(outbound.union_all(inbound)), ~linked_outputs)
    elif coverage:
        from database import StructureParticipant as Member, AnalysisRun as Run
        if coverage.endswith('frustration'):
            matches=exact_jobs(db).with_only_columns(Design.id).join(Run,(Run.subject_id==Job.id)&(Run.subject_kind=='job')).where(
                Run.analysis_type=='frustratometer_summary',Run.status=='completed')
        else:
            matches=select(Member.design_id).where(Member.role==('participant' if coverage=='comparison' else 'measured'))
        found=Design.id.in_(matches)
        statement=statement.where(~found if coverage.startswith('no_') else found)
    if job_id:
        statement = statement.where(Design.job_id == job_id)
    total = await db.scalar(select(func.count()).select_from(statement.subquery()))
    page = await db.execute(statement.order_by(Design.created_at.desc(),Design.id).offset(offset).limit(limit))
    return dict(total=total, offset=offset, items=[described_model(d) for d in page])


@router.get('/participants/{run_id}')
async def participants(run_id: str, db: Session, actor: Actor, offset: int=Query(0, ge=0), limit: int=Query(25,ge=1,le=200)):
    from database import StructureParticipant as Member
    stmt = select(Design.id,Design.name,Design.job_id,Member.role,Member.scope).join(
        Member,Member.design_id==Design.id).where(Member.run_id==run_id)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    n = await db.scalar(stmt.with_only_columns(func.count(func.distinct(Design.id))))
    page = await db.execute(stmt.order_by(Design.id,Member.role,Member.scope).offset(offset).limit(limit))
    return dict(total=total, distinct=n, items=[dict(model(row),role=row.role,scope=row.scope) for row in page])


async def resolve_models(db, ids):
    from collections import defaultdict
    from database import AnalysisRun as Run, StructureParticipant as Member
    valid = {d.id:model(d) for d in await db.execute(select(Design.id, Design.name, Design.job_id).where(Design.id.in_(ids)))}
    jobs, summaries, analysis = defaultdict(list), defaultdict(list), defaultdict(list)
    for row in await db.execute(exact_jobs(db).where(Design.id.in_(ids)).order_by(Job.id)):
        jobs[row.id].append(row.analysis_id)
    owners = [jid for values in jobs.values() for jid in values]
    if owners:
        for jid, rid in await db.execute(select(Run.subject_id, Run.id).where(Run.subject_kind=='job',
                Run.analysis_type=='frustratometer_summary', Run.subject_id.in_(owners), Run.status=='completed').order_by(Run.id)):
            summaries[jid].append(rid)
    for d,r,role,scope in await db.execute(select(Member.design_id,Member.run_id,Member.role,Member.scope).where(
            Member.design_id.in_(ids)).order_by(Member.run_id,Member.role,Member.scope)):
        analysis[d].append(dict(run_id=r,role=role,scope=scope))
    return dict(items=[dict(valid[d],frustration_job_ids=jobs[d],summaries={j:summaries[j] for j in jobs[d]},
                            analyses=analysis[d]) for d in ids if d in valid],unresolved=[d for d in ids if d not in valid])


class Resolve(BaseModel):
    model_config = ConfigDict(extra='forbid')
    job_ids: list[Label] = Field(default_factory=list,max_length=500)
    design_ids: list[Label] = Field(default_factory=list,max_length=500)


@router.post('/resolve')
async def resolve(body: Resolve, db: Session, actor: Actor):
    if body.design_ids:
        if body.job_ids:
            raise HTTPException(422,'Choose job IDs or model IDs, not both')
        return await resolve_models(db,body.design_ids)
    rows = await db.execute(exact_jobs(db).where(Job.id.in_(body.job_ids)))
    by_job = {r.analysis_id: model(r) for r in rows}
    return {'items': [dict(by_job[j], source_job_id=j) for j in body.job_ids if j in by_job],
            'unresolved': [j for j in body.job_ids if j not in by_job]}


@router.get('/{rid}/evidence')
async def evidence(rid: str, db: Session, actor: Actor, request: Request, projects: Projects, molecular: Molecular,
                   offset: int=Query(0,ge=0),limit: int=Query(25,ge=1,le=200)):
    if rid.startswith(('receipt:','dna:')):
        source=await external(rid,projects,molecular,lambda pid:_require_mutation_owner(request,projects,resource_id=pid))
    else:
        source = await reference(db, actor, rid)
    if rid.startswith(inputs.PREFIX):
        source['has_component_link'] = bool(await db.scalar(select(SubjectLink.id).where(
            SubjectLink.owner==actor, SubjectLink.latest.is_not(None), SubjectLink.withdrawn.is_(False),
            SubjectLink.role=='component', SubjectLink.ref==rid).limit(1)))
        adopted_id = await db.scalar(select(Record.id).where(Record.owner==actor, Record.creation_key==rid).limit(1))
        if adopted_id:
            adopted_head = await current(db, actor, adopted_id)
            source['adopted_record'] = dict(id=adopted_head.id, name=adopted_head.name, archived=adopted_head.archived)
    if source['kind'] == 'job':
        jid = rid.removeprefix('job:')
        source['output_count'] = await db.scalar(select(func.count()).select_from(Design).where(Design.job_id == jid))
        source['status'] = await db.scalar(select(Job.status).where(Job.id == jid))
        origin = (await db.execute(exact_jobs(db).where(Job.id == jid))).first()
        source['input_model'] = model(origin) if origin else None
    fr = await fr_results(db, source['design_id']) if 'design_id' in source else []
    results = await analyses(db, source['design_id']) if 'design_id' in source else []
    links,more=await linked(db,actor,rid,projects,molecular,request,offset,limit)
    owner = rid[4:] if rid.startswith('job:') else source.get('job_id') if source.get('design_id') else None
    components = (await inputs.for_jobs(db,[owner])).get(owner,[]) if owner else []
    if source.get('design_id') and any(x.get('batch_target') for x in components):
        path = await db.scalar(select(Design.pdb_path).where(Design.id==source['design_id']))
        components = [x for x in components if inputs.contains(x,path)]
    await attached_records(db,actor,components)
    return dict(source=source, inputs=components, frustration=fr, links=links, has_more_links=more, analyses=results)


@router.get('/{rid}')
async def detail(rid: str, db: Session, actor: Actor, revision: int | None = None):
    if rid.startswith(('structure:', 'aa:', inputs.PREFIX)):
        return await reference(db, actor, rid)
    return display(await current(db, actor, rid, revision))
