"""Exact, owner-scoped reverse links from retained NGS receipts."""
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from experiment_models import ExperimentAggregateHead as Head, ExperimentExternalEntityReceipt as Receipt
from services.subject_sources import external


def receipt(kind, entity, uri, **metadata):
    payload = dict(schema='bms.global.external-entity-receipt.v1', store_id='store',
                   entity_kind=kind, entity_id=entity, entity_revision_id='1',
                   source_build_revision='build', verifier_id='adapter', content_digest='a' * 64, reopen_uri=uri,
                   metadata=dict(global_domain_experiment_id='domain', **metadata))
    return Receipt(id=kind, workspace_id='project', resource_id='resource', store_id='store',
                   entity_kind=kind, entity_id=entity, generation_or_revision='1',
                   verification_authority='adapter', availability='available',
                   content_digest=payload['content_digest'], acknowledgement_json=json.dumps(payload))


@pytest.mark.asyncio
async def test_retained_revision_routes(tmp_path):
    engine = create_async_engine('sqlite+aiosqlite:///' + str(tmp_path / 'receipts.db'))
    async with engine.begin() as conn:
        for table in (Head.__table__, Receipt.__table__):
            await conn.run_sync(table.create)

    async def owner(project):
        assert project == 'project'

    async with async_sessionmaker(engine)() as db:
        db.add(Head(aggregate_id='domain', workspace_id='project', parent_id='experiment',
                    aggregate_kind='domain_experiment', display_name='Domain'))

        async def resolve(row):
            db.add(row)
            await db.flush()
            source = await external(f'receipt:{row.id}:{row.content_digest}', db, None, owner)
            assert source['receipt_id'] == row.id
            return source['href']

        base = dict(section='instrument', workspace_id='project', global_experiment_id='experiment',
                    domain_experiment_id='domain')

        def exact(href, **expected):
            url = urlsplit(href)
            assert url.path == '/ngs'
            assert parse_qs(url.query) == {k: [v] for k, v in {**base, **expected}.items()}

        sample = receipt('ngs_molbio_sample_revision', 's1',
                         '/api/molbio-ngs/experiments/domain/samples/sample/revisions/s1',
                         barcode_id='barcode01')
        exact(await resolve(sample), sample_id='sample', sample_revision_id='s1', barcode_id='barcode01')
        sample.acknowledgement_json = sample.acknowledgement_json.replace('/s1"', '/s2"')
        assert await resolve(sample) is None

        ref = receipt('ngs_molbio_reference_revision', 'r1',
                      '/api/molbio-ngs/references/ref/revisions/r1')
        exact(await resolve(ref), reference_id='ref', reference_revision_id='r1')
        composite = receipt('ngs_reference_revision',
                            'global_domain_experiment_id=domain&reference_id=ref&revision_id=r1',
                            '/molbio-ngs/domain-experiments/domain?reference_id=ref&revision_id=r1',
                            reference_id='ref', revision_id='r1', native_entity_id='r1',
                            native_revision_or_generation='1')
        exact(await resolve(composite), reference_id='ref', reference_revision_id='r1')
        member = receipt('ngs_molbio_member_receipt', 'member',
                         '/molbio-ngs/domain-experiments/domain?member_receipt_id=member',
                         receipt_kind='ngs_reference_revision', native_entity_id='r1', native_generation=1)
        exact(await resolve(member), reference_id='ref', reference_revision_id='r1')
        member.acknowledgement_json = member.acknowledgement_json.replace('"r1"', '"r2"')
        assert await resolve(member) is None

        sibling = receipt('sample_revision',
                          'global_domain_experiment_id=domain&sample_id=sample&sample_revision_id=s1',
                          '/molbio-ngs/domain-experiments/domain?sample_id=sample&sample_revision_id=s1&barcode_id=barcode02',
                          sample_id='sample', sample_revision_id='s1', barcode_id='barcode01')
        assert await resolve(sibling) is None
    await engine.dispose()
