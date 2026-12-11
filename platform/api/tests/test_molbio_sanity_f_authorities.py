# Lane F: isolated authority regressions and work counters; no live stores.
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from services import ngs_molbio_capabilities as caps
from services import ngs_molbio_n5 as n5


def test_metadata_biological_labels_and_closed_constraints():
    value = {'display_label': 'Sequence alignment and restriction digest', 'tags': ['reads', 'structure', 'signal']}
    assert n5._metadata(value) == value
    for invalid in (
        {'sequence': 'ACGT'},
        {'tags': [{}]},
        {'tags': ['x', 'x']},
        {'display_label': 'x' * 256},
        {'group_label': {}},
        {'tags': ['x' * 2049]},
    ):
        with pytest.raises(n5.ValidationFailure):
            n5._metadata(invalid)


def test_warm_schema_authority_reuses_checks_and_defensive_copies(monkeypatch, tmp_path):
    schema_registry, _ = caps._read(caps._CONFIG_ROOT / caps._REGISTRY_FILES['schema'])
    (tmp_path / caps._REGISTRY_FILES['schema']).write_text(json.dumps(schema_registry))
    (tmp_path / caps._REGISTRY_FILES['dataset']).write_bytes((caps._CONFIG_ROOT / caps._REGISTRY_FILES['dataset']).read_bytes())
    monkeypatch.setattr(caps, '_CONFIG_ROOT', tmp_path)
    for name in ('_schema_context_version', '_contract_document_version', '_verified_schema_version', '_compiled_validator', '_checked_schema'):
        getattr(caps, name).cache_clear()
    checks = []
    original = caps.Draft202012Validator.check_schema
    monkeypatch.setattr(caps.Draft202012Validator, 'check_schema', lambda schema: (checks.append(schema), original(schema))[1])
    first = caps.contract_registry('dataset')
    cold = len(checks)
    assert cold > 0
    first['entries'].clear()
    for _ in range(20):
        assert caps.contract_registry('dataset')['entries']
    assert len(checks) == cold


def test_schema_closure_warns_on_hash_drift_and_rejects_bad_id(tmp_path, monkeypatch, caplog):
    schema = {'$schema': 'https://json-schema.org/draft/2020-12/schema', '$id': 'urn:lane:f', 'type': 'string'}
    path = tmp_path / 'selected.json'
    raw = json.dumps(schema).encode()
    path.write_bytes(raw)
    monkeypatch.setattr(caps, '_REPO_ROOT', tmp_path)
    rows = [{'schema_id': schema['$id'], 'path': path.name, 'schema_sha256': caps._raw_digest(raw), 'schema_canonical_sha256': caps._raw_digest(caps.rfc8785.dumps(schema))}]
    scoped, _ = caps._schema_closure(rows)
    assert scoped[schema['$id']] == schema
    path.write_bytes(raw + b' ')
    with caplog.at_level('WARNING'):
        assert scoped[schema['$id']] == schema
    bad_schema = {'$schema': 'https://json-schema.org/draft/2020-12/schema', '$id': 'urn:lane:wrong', 'type': 'string'}
    path.write_text(json.dumps(bad_schema))
    with pytest.raises(caps.NgsMolBioCapabilityError):
        scoped[schema['$id']]


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', ['create', 'revision', 'archive', 'restore'])
async def test_successful_dataset_replay_precedes_mutable_catalog(monkeypatch, operation):
    monkeypatch.setattr(n5, 'require_domain_hierarchy', AsyncMock())
    monkeypatch.setattr(n5, 'require_dataset_read', AsyncMock(return_value=SimpleNamespace(dataset_kind='retired-kind')))
    catalog = lambda *args: pytest.fail('replay consulted current catalog')
    monkeypatch.setattr(n5, '_enabled_dataset_kind', catalog)
    common = dict(project_id='p', experiment_id='e', domain_id='d', actor='actor', idempotency_key='key', change_summary='change')
    normalized = dict(project_id='p', experiment_id='e', domain_id='d', change_summary='change')
    if operation == 'create':
        normalized.update(operation='dataset_create', name='name', dataset_kind='kind')
        function, kwargs = n5.create_project_dataset, dict(name='name', dataset_kind='kind')
    elif operation == 'revision':
        normalized.update(operation='dataset_revision_create', dataset_id='dataset', expected_head_generation=1, members=[])
        function, kwargs = n5.revise_project_dataset, dict(core_session=None, dataset_id='dataset', expected_head_generation=1, members=[])
    else:
        normalized.update(operation='dataset_' + operation, dataset_id='dataset', expected_head_generation=1)
        function, kwargs = n5.set_project_dataset_lifecycle, dict(dataset_id='dataset', expected_head_generation=1, operation=operation)
    claim = SimpleNamespace(request_sha256=n5.sha256_text(n5.canonical_json(normalized)), response_json=json.dumps({'retained': True}))
    session = SimpleNamespace(get=AsyncMock(return_value=claim))
    assert await function(session, **common, **kwargs) == {'retained': True}
    claim.request_sha256 = 'different'
    with pytest.raises(n5.IdempotencyConflict):
        await function(session, **common, **kwargs)
    assert n5.require_domain_hierarchy.await_count == 2
    session.get.return_value = None
    current_catalog = Mock(side_effect=n5.ValidationFailure('catalog disabled'))
    monkeypatch.setattr(n5, '_enabled_dataset_kind', current_catalog)
    with pytest.raises(n5.ValidationFailure, match='catalog disabled'):
        await function(session, **common, **kwargs)
    current_catalog.assert_called_once()
