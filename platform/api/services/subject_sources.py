"""Project-receipt and molecular revision selectors for the named library."""
from urllib.parse import urlencode
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from experiment_models import ExperimentExternalEntityReceipt as Receipt
from experiment_services import ExperimentServiceError
from molbio_models import MolecularDocument as Doc, MolecularRevision as Rev
from services.global_experiments.result_surfaces import result_surface_for_receipt


KINDS = {
    'alignment': ('family_msa_job_result', 'family_msa_import'),
    'sequencing': ('ngs_molbio_sample_revision','ngs_molbio_reference_revision','ngs_molbio_member_receipt','sample_revision','ngs_reference_revision','ngs_result_manifest','ngs_job',
                   'ngs_analysis_job','ngs_alignment_job','ngs_evidence_assessment',
                   'ngs_pooled_assignment_release','ont_observation','ont_instrument_run'),
    'statistics': ('stats_toolkit_run','analysis_run'),
    'molecular_evidence': ('molecular_revision','molbio_revision','molecular_operation',
                           'molbio_operation','ngs_molbio_member_receipt'),
}


def require_molecular():
    from molbio_database import get_molbio_path
    if not get_molbio_path().is_file():
        raise HTTPException(503,'Molecular source unavailable')


def dna_query():
    return select(Doc.name,Doc.id.label('document_id'),Rev.id,Rev.revision_number,Rev.content_sha256,Rev.content_length).join(
        Doc,Doc.id==Rev.document_id).where(Doc.deleted_at.is_(None))


def dna_entry(row):
    return dict(id=f'dna:{row.id}:{row.content_sha256}', name=f'{row.name} · revision {row.revision_number}',
                kind='molecular sequence',length=row.content_length,
                href='/designer?'+urlencode(dict(molbio_sequence_id=row.document_id,molbio_revision_id=row.id)))


def receipt_entry(row):
    key=f'receipt:{row.id}:{row.content_digest}'
    from services.global_experiments.result_surfaces import _acknowledgement
    label=row.entity_kind.replace('_',' ')
    try:
        meta=_acknowledgement(row).get('metadata') or {}
        label=str(meta.get('title') or meta.get('name') or meta.get('receipt_kind') or label)[:255]
    except (ExperimentServiceError,ValueError):
        pass
    return dict(id=key,kind=label,name=f'{label} · {row.created_at[:16]} · {row.entity_id[-8:]}',
                project_id=row.workspace_id, receipt_id=row.id, source_revision=row.generation_or_revision)


async def options(kind, project_id, q, offset, limit, projects, molecular):
    if kind=='molecular':
        require_molecular()
        query = dna_query().where(Doc.name.icontains(q,autoescape=True)).order_by(Doc.name,Doc.id,Rev.revision_number.desc())
        reader, build = molecular, dna_entry
    else:
        kinds = KINDS.get(kind) or sum(KINDS.values(),())
        query = select(Receipt).where(Receipt.workspace_id==project_id,Receipt.entity_kind.in_(kinds))
        if q:
            query=query.where(Receipt.entity_kind.icontains(q.replace(' ','_'),autoescape=True) |
                              Receipt.entity_id.icontains(q,autoescape=True))
        query=query.order_by(Receipt.created_at.desc(),Receipt.id)
        reader, build = projects, receipt_entry
    total = await reader.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    rows = await reader.execute(query.offset(offset).limit(limit))
    return dict(total=total,items=[build(r) for r in (rows if kind=='molecular' else rows.scalars())])


async def revision_destination(row, projects):
    """The generic comparison surface cannot encode long composite revision IDs."""
    from experiment_models import ExperimentAggregateHead as Head
    from services.global_experiments.result_surfaces import _acknowledgement, _validate_persisted_authority
    from urllib.parse import parse_qsl
    payload=_acknowledgement(row)
    _validate_persisted_authority(row,payload)
    fields = ('sample_id','sample_revision_id') if row.entity_kind=='sample_revision' else ('reference_id','revision_id')
    identifiers=parse_qsl(row.entity_id,strict_parsing=True,keep_blank_values=True)
    identity=dict(identifiers)
    if len(identifiers)!=3 or set(identity)!={'global_domain_experiment_id',*fields}:
        return None
    meta=payload.get('metadata') or {}
    if not all(v and meta.get(k)==v for k,v in identifiers):
        return None
    domain=await projects.get(Head,identity['global_domain_experiment_id'])
    if not domain or domain.aggregate_kind!='domain_experiment' or domain.workspace_id!=row.workspace_id or not domain.parent_id:
        return None
    return '/ngs?'+urlencode(dict(section='instrument',workspace_id=row.workspace_id,global_experiment_id=domain.parent_id,
        domain_experiment_id=domain.aggregate_id,**{fields[0]:identity[fields[0]],
        ('reference_revision_id' if fields[1]=='revision_id' else fields[1]):identity[fields[1]]}))


async def external(key, projects, molecular, check_owner):
    parts=key.split(':')
    if len(parts)!=3:
        raise HTTPException(404,'Unknown source')
    if parts[0]=='dna':
        require_molecular()
        try:
            row=(await molecular.execute(dna_query().where(Rev.id==parts[1],Rev.content_sha256==parts[2]))).first()
        except SQLAlchemyError as exc:
            raise HTTPException(503,'Molecular source unavailable') from exc
        if not row:
            raise HTTPException(404,'Molecular revision unavailable')
        return dna_entry(row)
    row=await projects.get(Receipt,parts[1])
    if not row or row.content_digest!=parts[2] or not any(row.entity_kind in kinds for kinds in KINDS.values()):
        raise HTTPException(404,'Project evidence unavailable')
    await check_owner(row.workspace_id)
    source=receipt_entry(row)
    if row.entity_kind in ('sample_revision','ngs_reference_revision'):
        try:
            source['href']=await revision_destination(row,projects)
        except (ExperimentServiceError,ValueError):
            source['href']=None
        return source
    if row.entity_kind=='family_msa_import':
        source['href']='/alignments/results/'+row.id+'?'+urlencode({'project_id':row.workspace_id})
        return source
    if row.entity_kind=='stats_toolkit_run':
        source['href']='/stats?'+urlencode({'run_id':row.entity_id,'project':row.workspace_id})
        return source
    if row.entity_kind=='analysis_run':
        from services.project_hub import analytics_open_href_for_run
        source['href']=analytics_open_href_for_run(row.workspace_id,row.entity_id)
        return source
    try:
        surface=await result_surface_for_receipt(projects, project_id=row.workspace_id, receipt_id=row.id)
        route=surface.get('route')
        if route and route['path'].startswith('/') and not route['path'].startswith('//') and chr(92) not in route['path']:
            source['href']=route['path']+'?'+urlencode(route['query'])
    except (ExperimentServiceError,ValueError,OSError):
        # Legacy receipts retain their original identity even without an openable surface.
        pass
    return source
