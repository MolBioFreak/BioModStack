"""Indexed RFD4 readback; never reparse coordinates for scalar pages."""
from __future__ import annotations
import copy
import json
from pathlib import Path
from typing import NamedTuple

# One registration/readback seam; native leaves keep their distinct schemas.
PUBLICATIONS = {
    'rfd4_proteina': ('collected/rfd4_proteina', 'manifest.json', 'rfd4_proteina_v1'),
    'complexa': ('collected/complexa', 'complexa-results.json', 'complexa_v1'),
    'laproteina': ('collected/protein_cad_native', 'design_manifest.json', 'laproteina_native_v1'),
    'disco': ('collected/protein_cad_native', 'design_manifest.json', 'disco_native_v1'),
    'opendde_co': ('collected/protein_cad_native', 'design_manifest.json', 'opendde_co_native_v1'),
}
_CAD_NATIVE_MODELS = frozenset({'laproteina', 'disco', 'opendde_co'})
_RELATION_STRUCTURE_ROLES = frozenset({'input', 'refold', 'trajectory'})
_COMPRESSED_STRUCTURE_SUFFIXES = ('.cif.gz', '.mmcif.gz', '.cif.zst', '.mmcif.zst', '.bcif.gz', '.bcif.zst')
_STRUCTURE_SUFFIXES = frozenset({
    '.pdb', '.cif', '.mmcif', '.bcif',
    '.cif.gz', '.mmcif.gz', '.cif.zst', '.mmcif.zst',
})


def _structure_suffix(path: Path) -> str:
    name = path.name.lower()
    for suffix in _COMPRESSED_STRUCTURE_SUFFIXES:
        if name.endswith(suffix):
            return suffix
    return path.suffix.lower()
PUBLICATION_KEY = 'native_generation_publication'
RESULT_CONTRACT='rfd4_proteina_v1'
MANIFEST_RELATIVE_PATH='collected/rfd4_proteina/manifest.json'


class _ArtifactHandle(NamedTuple):
    id: str
    logical_path: str
    storage_path: str
    sha256: str
    bytes: int


def read_manifest(path):
    from services.ligandmpnn_interface_publication import regular_bytes
    document=json.loads(regular_bytes(Path(path)))
    if document.get('contract')!=RESULT_CONTRACT:raise ValueError('Not an RFD4 native publication')
    return document


def page_records(manifest,*,offset=0,limit=100,population=None):
    if offset<0 or limit<1:raise ValueError('Invalid result page')
    records=[r for r in manifest['records'] if population is None or r['population']==population]
    return {'contract':RESULT_CONTRACT,'records':copy.deepcopy(records[offset:offset+limit]),
            'offset':offset,'limit':limit,'total':len(records),'has_more':offset+limit<len(records),
            'population':population,'population_completeness':manifest['population_completeness'],
            'execution_status':manifest['execution_status'],'observation_errors':manifest.get('observation_errors',[])}


def artifact_members(manifest):
    """Existing ingester registers these exact relative paths with JobArtifact once."""
    for member in manifest['artifacts']:
        path=Path(member['path'])
        if path.is_absolute() or '..' in path.parts:raise ValueError('Publication member escapes native root')
        yield copy.deepcopy(member)


def exact_document_record(manifest,example_id,document):
    matches=[r for r in manifest['records'] if r['example_id']==example_id and r['document']==document]
    if len(matches)!=1:raise ValueError('Native example/document does not identify exactly one record')
    return copy.deepcopy(matches[0])


def _relative(value):
    path = Path(value)
    if path.is_absolute() or '..' in path.parts or '\\' in value or path.as_posix() != value:
        raise ValueError('Invalid native publication member')
    return path


def publication_model(job):
    """Resolve producer identity independently of the parent workflow identity."""
    params = job.params or {}
    if job.model_id == 'opendde' and job.mode == 'design_backbone':
        return 'opendde_co'
    if job.model_id == 'protein_modification_experimental' and job.mode == 'de_novo_design':
        return params.get('generator_model_id') or params.get('generator') or job.model_id
    if job.model_id == 'protein_cad_experimental':
        return params.get('backend') or params.get('pcad_backend') or 'disco'
    return job.model_id


def publication_spec(job):
    if publication_model(job) == 'laproteina' and job.mode == 'evaluate':
        return ('collected/laproteina_evaluation', 'manifest.json', 'laproteina_evaluation_v1')
    return PUBLICATIONS[publication_model(job)]


def has_native_publication(job, output_path=None):
    model = publication_model(job)
    if model not in PUBLICATIONS:
        return False
    if model == 'laproteina' and job.mode == 'evaluate':
        return True
    if model in _CAD_NATIVE_MODELS:
        # Old Jobs retain their historical PDB/Design receiving path. Presence
        # of the canonical producer index, not a version guess, selects migration.
        return bool((job.provenance or {}).get(PUBLICATION_KEY)) or (
            output_path is not None and (Path(output_path) / PUBLICATIONS[model][0] / PUBLICATIONS[model][1]).is_file())
    return True


def _cad_manifest(native, raw, model):
    """Adapt native CAD rows without projecting CIF/sequence outputs to PDBs."""
    from services.bindcraft2_publication import _regular
    rows = json.loads(raw)
    status_name = f'{model}_publication.json'
    _, status_raw = _regular(native, status_name)
    status = json.loads(status_raw)
    if status.get('schema') != PUBLICATIONS[model][2]:
        raise ValueError('Native CAD publication producer disagrees')
    if model == 'opendde_co' and (
        status.get('v2_only') is False
        or status.get('checkpoint_name') not in (None, 'opendde_v2_co')
    ):
        raise ValueError('Native CAD publication producer disagrees')
    records = []
    for row in rows:
        metadata = {}
        if row.get('metadata_path'):
            _, metadata_raw = _regular(native, _relative(row['metadata_path']).as_posix())
            metadata = json.loads(metadata_raw)
        document_path = row.get('structure_path')
        if (
            model == 'opendde_co'
            and document_path
            and not (native / _relative(document_path)).is_file()
            and row.get('original_cif_path')
            and (native / _relative(row['original_cif_path'])).is_file()
        ):
            document_path = row['original_cif_path']
        rec = {**{k: copy.deepcopy(v) for k, v in row.items() if k != 'design_id'},
            'native_output_id': row.get('design_id') or row.get('native_output_id') or metadata.get('design_id') or metadata.get('native_output_id'),
            'document': document_path,
            'population': 'sample', 'native_record': metadata,
            'metrics': metadata.get('native_summary_confidence') or {},
            'sequence': row.get('sequence') or metadata.get('designed_sequence')}
        if model == 'opendde_co':
            binder_c = row.get('binder_chains') or row.get('designed_chains') or metadata.get('designed_chains')
            target_c = row.get('target_chains') or row.get('fixed_chains') or metadata.get('fixed_chains')
            fixed_pos = row.get('fixed_positions') if row.get('fixed_positions') is not None else metadata.get('fixed_positions')
            design_pos = row.get('designable_positions') if row.get('designable_positions') is not None else metadata.get('designable_positions')
            if binder_c:
                rec['binder_chains'] = list(binder_c)
            if target_c:
                rec['target_chains'] = list(target_c)
            if isinstance(fixed_pos, dict):
                rec['fixed_positions'] = copy.deepcopy(fixed_pos)
            if isinstance(design_pos, dict):
                rec['designable_positions'] = copy.deepcopy(design_pos)
        records.append(rec)
    # The canonical directory is the native retained tree, including observations,
    # trajectories and partial/unpaired documents; never scan the historical PDB projection.
    artifacts = [{'path': p.relative_to(native).as_posix()} for p in sorted(native.rglob('*'))
                 if (p.is_file() or p.is_symlink()) and p != native / 'design_manifest.json']
    observation_errors = (
        [*status.get('diagnostics', []), *status.get('errors', [])]
        if model == 'opendde_co'
        else status.get('diagnostics', [])
    )
    return {'contract': PUBLICATIONS[model][2], 'model_id': model, 'records': records,
            'artifacts': artifacts, 'receipt': status,
            'execution_status': 'failed' if status.get('execution_failed') else 'completed',
            'population_completeness': 'partial' if status.get('execution_failed') else None,
            'observation_errors': observation_errors,
            'emitted_sample_count': status.get('emitted_sample_count')}


def _records(manifest, model):
    """Iterate immutable snapshot rows; copy only at the returned-page boundary."""
    if model in _CAD_NATIVE_MODELS:
        yield from manifest['records']
    elif model == 'rfd4_proteina':
        yield from manifest['records']
        for event in manifest.get('events', []):
            if event.get('event') != 'native_writer':
                yield {**event, 'population': event.get('population', 'event')}
    else:
        for row in manifest['documents']:
            yield dict(row, document=row['path'], population=row['role'])
        for row in manifest['observations']:
            yield dict(row, population='observation', metrics=row['values'])


def _record_at_from_manifest(manifest, model, ordinal):
    """Direct O(1)/bounded lookup from a full legacy/inline manifest without sibling dict copies."""
    if ordinal < 0:
        return None
    if model in _CAD_NATIVE_MODELS:
        rows = manifest['records']
        return rows[ordinal] if ordinal < len(rows) else None
    if model == 'rfd4_proteina':
        rows = manifest['records']
        if ordinal < len(rows):
            return rows[ordinal]
        pos = len(rows)
        for event in manifest.get('events', []):
            if event.get('event') == 'native_writer':
                continue
            if pos == ordinal:
                return {**event, 'population': event.get('population', 'event')}
            pos += 1
        return None
    docs = manifest['documents']
    if ordinal < len(docs):
        row = docs[ordinal]
        return dict(row, document=row['path'], population=row['role'])
    obs_idx = ordinal - len(docs)
    observations = manifest['observations']
    if obs_idx < len(observations):
        row = observations[obs_idx]
        return dict(row, population='observation', metrics=row['values'])
    return None


def _document_ordinals_from_manifest(manifest, model, relative_document):
    """Scan a full legacy/inline manifest for document ordinals without copying sibling rows."""
    ordinals = []
    if model in _CAD_NATIVE_MODELS:
        for pos, row in enumerate(manifest['records']):
            if row.get('document') == relative_document:
                ordinals.append(pos)
        return ordinals
    if model == 'rfd4_proteina':
        rows = manifest['records']
        for pos, row in enumerate(rows):
            if row.get('document') == relative_document:
                ordinals.append(pos)
        pos = len(rows)
        for event in manifest.get('events', []):
            if event.get('event') == 'native_writer':
                continue
            if event.get('document') == relative_document:
                ordinals.append(pos)
            pos += 1
        return ordinals
    for pos, row in enumerate(manifest['documents']):
        if row.get('path') == relative_document:
            ordinals.append(pos)
    offset = len(manifest['documents'])
    for idx, row in enumerate(manifest['observations']):
        if row.get('document') == relative_document:
            ordinals.append(offset + idx)
    return ordinals


def _slice_and_count_from_manifest(manifest, model, offset, limit):
    """Count populations and slice [offset:offset+limit) from a legacy manifest without copying off-page rows."""
    end = offset + limit if limit is not None else None
    selected = []
    total = 0
    observations = 0
    populations = {}

    def _record_meta(population, has_molecular):
        nonlocal total, observations
        total += 1
        populations[population] = populations.get(population, 0) + 1
        if not has_molecular:
            observations += 1

    if model in _CAD_NATIVE_MODELS:
        for pos, row in enumerate(manifest['records']):
            _record_meta(row.get('population', 'unreported'),
                         bool(row.get('document') or row.get('sequence') or row.get('sequences')))
            if pos >= offset and (end is None or pos < end):
                selected.append((pos, row))
    elif model == 'rfd4_proteina':
        rows = manifest['records']
        for pos, row in enumerate(rows):
            _record_meta(row.get('population', 'unreported'),
                         bool(row.get('document') or row.get('sequence') or row.get('sequences')))
            if pos >= offset and (end is None or pos < end):
                selected.append((pos, row))
        pos = len(rows)
        for event in manifest.get('events', []):
            if event.get('event') == 'native_writer':
                continue
            pop = event.get('population', 'event')
            _record_meta(pop, bool(event.get('document') or event.get('sequence') or event.get('sequences')))
            if pos >= offset and (end is None or pos < end):
                selected.append((pos, {**event, 'population': pop}))
            pos += 1
    else:
        docs = manifest['documents']
        for pos, row in enumerate(docs):
            pop = row['role']
            _record_meta(pop, bool(row.get('path') or row.get('sequence') or row.get('sequences')))
            if pos >= offset and (end is None or pos < end):
                selected.append((pos, dict(row, document=row['path'], population=pop)))
        pos = len(docs)
        for row in manifest['observations']:
            _record_meta('observation', bool(row.get('document') or row.get('sequence') or row.get('sequences')))
            if pos >= offset and (end is None or pos < end):
                selected.append((pos, dict(row, population='observation', metrics=row['values'])))
            pos += 1

    counts = {
        'total': total,
        'observations': observations,
        'molecular_records': total - observations,
        'populations': populations,
    }
    return selected, counts


def _extract_member_metadata(manifest):
    result = {}
    for member in manifest.get('artifacts', []):
        if not isinstance(member, dict):
            continue
        member_path = member.get('path')
        if not isinstance(member_path, str) or not member_path:
            continue
        role = member.get('role')
        relations = member.get('relations')
        if role is not None or relations:
            entry = {}
            if role is not None:
                entry['role'] = role
            if relations:
                entry['relations'] = relations
            result[member_path] = entry
    return result


class _ManifestSource:
    """Unified reader over indexed blob, pre-1C blob, inline, and verified legacy file manifests."""

    def __init__(self, *, mode, model, contract, shared_inline, index_doc=None, manifest=None, blob_sha=None):
        self.mode = mode
        self.model = model
        self.contract = contract
        self.shared_inline = shared_inline
        self.index_doc = index_doc
        self.manifest = manifest
        self.blob_sha = blob_sha
        self._ambiguous_docs = frozenset(index_doc.get('ambiguous_documents', ())) if index_doc is not None else None

    @property
    def execution_status(self):
        if self.index_doc is not None:
            return self.index_doc.get('execution_status')
        return self.manifest.get('execution_status')

    @property
    def population_completeness(self):
        if self.index_doc is not None:
            return self.index_doc.get('population_completeness')
        return self.manifest.get('population_completeness')

    def observation_errors(self):
        if self.index_doc is not None:
            return list(self.index_doc.get('observation_errors', []))
        errors = self.manifest.get('observation_errors', [])
        return copy.deepcopy(errors) if self.shared_inline else errors

    def missingness(self):
        if self.index_doc is not None:
            return self.index_doc.get('missingness')
        val = self.manifest.get('missingness')
        return copy.deepcopy(val) if self.shared_inline else val

    def receipt(self):
        if self.index_doc is not None:
            from services.remote_execution.manifest_store import NATIVE_GENERATION_NAMESPACE, read_indexed_section
            return read_indexed_section(
                self.index_doc, 'receipt_blob_sha256', default={}, namespace=NATIVE_GENERATION_NAMESPACE
            )
        raw = self.manifest.get('receipt', {})
        return copy.deepcopy(raw) if self.shared_inline else raw

    def native_request(self):
        if self.index_doc is not None:
            from services.remote_execution.manifest_store import NATIVE_GENERATION_NAMESPACE, read_indexed_section
            return read_indexed_section(
                self.index_doc, 'request_blob_sha256', default=None, namespace=NATIVE_GENERATION_NAMESPACE
            )
        raw = self.manifest.get('request')
        return copy.deepcopy(raw) if self.shared_inline else raw

    def member_metadata(self):
        if self.index_doc is not None:
            from services.remote_execution.manifest_store import NATIVE_GENERATION_NAMESPACE, read_indexed_section
            return read_indexed_section(
                self.index_doc, 'artifacts_blob_sha256', default={}, namespace=NATIVE_GENERATION_NAMESPACE
            )
        return _extract_member_metadata(self.manifest)

    def record_at(self, ordinal):
        if self.index_doc is not None:
            from services.remote_execution.manifest_store import NATIVE_GENERATION_NAMESPACE, read_indexed_record
            return read_indexed_record(self.index_doc, ordinal, namespace=NATIVE_GENERATION_NAMESPACE)
        return _record_at_from_manifest(self.manifest, self.model, ordinal)

    def record_slice_with_counts(self, offset, limit):
        if self.index_doc is not None:
            from services.remote_execution.manifest_store import NATIVE_GENERATION_NAMESPACE, read_indexed_record_slice
            rows = read_indexed_record_slice(self.index_doc, offset, limit, namespace=NATIVE_GENERATION_NAMESPACE)
            counts = self.index_doc['record_counts']
            return rows, {
                'total': int(counts['total']),
                'observations': int(counts['observations']),
                'molecular_records': int(counts['molecular_records']),
                'populations': dict(counts['populations']),
            }
        return _slice_and_count_from_manifest(self.manifest, self.model, offset, limit)

    def is_known_ambiguous_document(self, relative_document):
        return self._ambiguous_docs is not None and relative_document in self._ambiguous_docs

    def document_ordinals(self, relative_document):
        if self.index_doc is not None:
            from services.remote_execution.manifest_store import (
                NATIVE_GENERATION_NAMESPACE,
                lookup_indexed_document_ordinals,
            )
            return lookup_indexed_document_ordinals(
                self.index_doc, relative_document, namespace=NATIVE_GENERATION_NAMESPACE
            )
        return _document_ordinals_from_manifest(self.manifest, self.model, relative_document)


async def publish_native_generation(session, job, output_path):
    """Register sealed native inventory once, without Design creation or writers.

    The registration snapshot supports scalar paging without reopening any
    coordinate. Selected acquisition still verifies the exact native bytes.
    """
    import hashlib
    import uuid
    from sqlalchemy import select
    from database import JobArtifact
    from services.bindcraft2_publication import _regular
    from services.binder_publication_roots import publication_root
    from services.binder_source_materialization import structure_suffix

    model = publication_model(job)
    prefix, name, contract = publication_spec(job)
    root = publication_root(job, output_path)
    native = root / prefix
    _, raw = _regular(native, name)
    manifest = (_cad_manifest(native, raw, model) if model in _CAD_NATIVE_MODELS
                and contract != 'laproteina_evaluation_v1' else json.loads(raw))
    if manifest.get('contract') != contract or manifest.get('model_id') != model:
        raise ValueError('Native publication producer disagrees')
    attempt = job.retry_count or 0
    inventory = {}
    for member in [*manifest['artifacts'], {'path': name}]:
        relative = _relative(member['path']).as_posix()
        if relative in inventory:
            raise ValueError('Duplicate native publication member')
        _, data = _regular(native, relative) if relative != name else (None, raw)
        digest = hashlib.sha256(data).hexdigest()
        if member.get('sha256', digest) != digest or member.get('size', member.get('size_bytes', len(data))) != len(data):
            raise ValueError('Native publication member changed')
        inventory[relative] = {'sha256': digest, 'bytes': len(data)}
    receipt = {'schema': 'bms.native-generation-publication.v1', 'model_id': job.model_id,
               'contract': contract, 'attempt': attempt, 'remote_attempt_id': job.remote_attempt_id,
               'manifest_sha256': inventory[name]['sha256'], 'files': inventory}
    previous = (job.provenance or {}).get(PUBLICATION_KEY)
    if previous is not None and previous != receipt:
        raise ValueError('Native generation replay changed')
    existing = list((await session.scalars(select(JobArtifact).where(
        JobArtifact.owner_job_id == job.id, JobArtifact.attempt == attempt,
        JobArtifact.logical_path.startswith(prefix + '/')))).all())
    owned = {a.logical_path.removeprefix(prefix + '/'): a for a in existing}
    if previous is not None and set(owned) != set(inventory):
        raise ValueError('Native publication artifact inventory changed')
    artifacts = {}
    all_records = list(_records(manifest, model))
    records_by_document = {}
    for position, row in enumerate(all_records):
        records_by_document.setdefault(row.get('document'), []).append((position, row))
    from services.storage_paths import to_relative_storage_path
    for relative, info in inventory.items():
        identity = str(uuid.uuid5(uuid.NAMESPACE_URL, f'bms:native:{job.id}:{attempt}:{prefix}/{relative}'))
        matching_records = records_by_document.get(relative, [])
        declared_roles = {key: matching_records[0][1][key] for key in ('binder_chains', 'target_chains', 'target_state', 'model', 'model_number', 'model_numbers', 'fixed_positions', 'designable_positions')
                          if len(matching_records) == 1 and key in matching_records[0][1]}
        base_native_doc = {**declared_roles, 'path': relative, 'sha256': info['sha256'], 'producer_model_id': model}
        legacy_doc_provenance = {'model_id': job.model_id, 'native_document': base_native_doc}
        if len(matching_records) == 1:
            provenance = {'model_id': job.model_id, 'native_document': {
                **base_native_doc, 'record_ordinal': matching_records[0][0]}}
        else:
            provenance = {'model_id': job.model_id, 'native_document': dict(base_native_doc)}
        accepted_provenances = [provenance]
        if len(matching_records) == 1:
            accepted_provenances.append(legacy_doc_provenance)
        if relative == name:
            from services.remote_execution.manifest_store import (
                NATIVE_GENERATION_NAMESPACE,
                put_indexed_native_manifest,
                put_json,
            )
            manifest_blob_sha, _ = put_json(manifest, namespace=NATIVE_GENERATION_NAMESPACE)
            manifest_index_sha, index_doc = put_indexed_native_manifest(
                manifest,
                all_records,
                contract=contract,
                model_id=model,
                manifest_blob_sha256=manifest_blob_sha,
                namespace=NATIVE_GENERATION_NAMESPACE,
            )
            summary_v1 = {
                'schema': 'bms.native-generation-manifest-summary.v1',
                'contract': contract,
                'model_id': model,
                'manifest_sha256': info['sha256'],
                'manifest_blob_sha256': manifest_blob_sha,
                'record_count': len(manifest['records']) if isinstance(manifest.get('records'), list) else None,
                'artifact_count': len(manifest.get('artifacts', [])),
                'execution_status': manifest.get('execution_status'),
                'population_completeness': manifest.get('population_completeness'),
            }
            legacy_provenance = {**legacy_doc_provenance, 'native_generation_manifest': manifest, 'publication': receipt}
            legacy_summary_provenance = {
                **legacy_doc_provenance,
                'native_generation_manifest_summary': summary_v1,
                'publication': receipt,
            }
            provenance['native_generation_manifest_summary'] = {
                **summary_v1,
                'manifest_index_blob_sha256': manifest_index_sha,
                'total_records': index_doc['record_counts']['total'],
            }
            provenance['publication'] = receipt
            accepted_provenances = [provenance, legacy_summary_provenance, legacy_provenance]
        suffix = structure_suffix(Path(relative))
        media_type = 'chemical/x-pdb' if suffix == '.pdb' else 'chemical/x-mmcif' if '.cif' in suffix or '.mmcif' in suffix else 'application/octet-stream'
        abs_storage = str(native / relative)
        rel_storage = to_relative_storage_path(abs_storage)
        expected = (rel_storage, info['sha256'], info['bytes'], provenance)
        artifact = owned.get(relative)
        if artifact is not None:
            same_path = artifact.storage_path in {rel_storage, abs_storage}
            same_meta = same_path and (artifact.sha256, artifact.bytes) == expected[1:3]
            same_prov = any(artifact.provenance == candidate for candidate in accepted_provenances)
            if not (same_meta and same_prov):
                raise ValueError('Registered native artifact changed')
        else:
            artifact = JobArtifact(id=identity, owner_job_id=job.id, attempt=attempt,
                logical_path=f'{prefix}/{relative}', storage_path=expected[0], sha256=info['sha256'],
                bytes=info['bytes'], media_type=media_type, provenance=provenance)
            session.add(artifact)
        artifacts[relative] = artifact
    job.provenance = {**(job.provenance or {}), PUBLICATION_KEY: receipt}
    await session.flush()
    return receipt


async def _load_verified_publication_header(job, session, *, extra_artifact_id=None):
    """Load and validate the sealed publication index (and optional target artifact) in 1 SQL query."""
    from sqlalchemy import or_, select
    from database import JobArtifact

    model = publication_model(job)
    prefix, name, contract = publication_spec(job)
    attempt = job.retry_count or 0
    owner = (
        JobArtifact.owner_job_id == job.id,
        JobArtifact.attempt == attempt,
        JobArtifact.logical_path.startswith(prefix + '/'),
    )
    index_logical_path = prefix + '/' + name
    target_artifact = None
    if extra_artifact_id is None:
        index = await session.scalar(select(JobArtifact).where(*owner, JobArtifact.logical_path == index_logical_path))
    else:
        rows = list((await session.scalars(
            select(JobArtifact).where(
                *owner,
                or_(JobArtifact.logical_path == index_logical_path, JobArtifact.id == extra_artifact_id),
            )
        )).all())
        index = None
        for row in rows:
            if row.logical_path == index_logical_path:
                index = row
            if row.id == extra_artifact_id:
                target_artifact = row
    receipt = (job.provenance or {}).get(PUBLICATION_KEY)
    if index is None or receipt is None:
        raise ValueError('Native publication is not registered')
    if (receipt != (index.provenance or {}).get('publication')
            or receipt['remote_attempt_id'] != job.remote_attempt_id
            or receipt['attempt'] != attempt
            or receipt['manifest_sha256'] != index.sha256):
        raise ValueError('Native publication identity changed')
    return model, prefix, name, contract, owner, index, receipt, target_artifact


def _open_manifest_source(index, model, contract, *, prefer_full=False):
    """Resolve inline, indexed blob, pre-1C full blob, or verified legacy file manifest."""
    from services.storage_blobs import hydrate_if_blob_ref, is_blob_ref
    from services.storage_paths import resolve_storage_path

    index_prov = index.provenance or {}
    if 'native_generation_manifest' in index_prov:
        raw_val = index_prov['native_generation_manifest']
        is_blob = is_blob_ref(raw_val)
        manifest = hydrate_if_blob_ref(raw_val)
        if not isinstance(manifest, dict) or manifest.get('contract') != contract or manifest.get('model_id') != model:
            raise ValueError('Native publication manifest is invalid')
        return _ManifestSource(
            mode='blob_ref_legacy' if is_blob else 'inline_legacy',
            model=model,
            contract=contract,
            shared_inline=not is_blob,
            manifest=manifest,
        )

    summary = index_prov.get('native_generation_manifest_summary')
    blob_sha = summary.get('manifest_blob_sha256') if isinstance(summary, dict) else None
    index_sha = summary.get('manifest_index_blob_sha256') if isinstance(summary, dict) else None

    if not prefer_full and isinstance(index_sha, str) and index_sha:
        from services.remote_execution.manifest_store import (
            NATIVE_GENERATION_NAMESPACE,
            get_indexed_native_manifest,
        )
        index_doc = get_indexed_native_manifest(
            index_sha,
            expected_manifest_blob_sha256=blob_sha if isinstance(blob_sha, str) and blob_sha else None,
            expected_contract=contract,
            expected_model_id=model,
            namespace=NATIVE_GENERATION_NAMESPACE,
        )
        if index_doc is not None:
            return _ManifestSource(
                mode='indexed_blob',
                model=model,
                contract=contract,
                shared_inline=False,
                index_doc=index_doc,
                blob_sha=blob_sha if isinstance(blob_sha, str) else None,
            )

    manifest = None
    mode = None
    if isinstance(blob_sha, str) and blob_sha:
        from services.remote_execution.manifest_store import NATIVE_GENERATION_NAMESPACE, get_json
        manifest = get_json(blob_sha, namespace=NATIVE_GENERATION_NAMESPACE)
        if manifest is not None:
            mode = 'full_blob_legacy'
    if manifest is None and prefer_full and isinstance(index_sha, str) and index_sha:
        from services.remote_execution.manifest_store import (
            NATIVE_GENERATION_NAMESPACE,
            get_indexed_native_manifest,
        )
        index_doc = get_indexed_native_manifest(
            index_sha,
            expected_manifest_blob_sha256=blob_sha if isinstance(blob_sha, str) and blob_sha else None,
            expected_contract=contract,
            expected_model_id=model,
            namespace=NATIVE_GENERATION_NAMESPACE,
        )
        if index_doc is not None:
            return _ManifestSource(
                mode='indexed_blob',
                model=model,
                contract=contract,
                shared_inline=False,
                index_doc=index_doc,
                blob_sha=blob_sha if isinstance(blob_sha, str) else None,
            )
    if manifest is None:
        storage_file = resolve_storage_path(index.storage_path)
        if storage_file.is_file():
            import hashlib
            from services.bindcraft2_publication import _regular
            _, raw = _regular(storage_file.parent, storage_file.name)
            if hashlib.sha256(raw).hexdigest() != index.sha256:
                raise ValueError('Native publication manifest bytes changed')
            manifest = (_cad_manifest(storage_file.parent, raw, model)
                        if model in _CAD_NATIVE_MODELS and contract != 'laproteina_evaluation_v1'
                        else json.loads(raw))
            mode = 'verified_file_legacy'
    if not isinstance(manifest, dict) or manifest.get('contract') != contract or manifest.get('model_id') != model:
        raise ValueError('Native publication manifest is invalid')
    return _ManifestSource(
        mode=mode or 'full_blob_legacy',
        model=model,
        contract=contract,
        shared_inline=False,
        manifest=manifest,
        blob_sha=blob_sha if isinstance(blob_sha, str) else None,
    )


def _needed_relatives(records):
    needed = set()
    for _, row in records:
        doc = row.get('document')
        if isinstance(doc, str) and doc:
            needed.add(doc)
        for relation in row.get('relations', []):
            rel_doc = relation.get('document')
            if isinstance(rel_doc, str) and rel_doc:
                needed.add(rel_doc)
    return needed


def _copy_publication(receipt):
    return {**receipt, 'files': {rel: dict(info) for rel, info in receipt['files'].items()}}


def _narrow_publication(receipt, relevant_files):
    files = receipt['files']
    return {
        **receipt,
        'files': {rel: dict(files[rel]) for rel in relevant_files if rel in files},
    }


def _resolve_download_url(storage_path, data_dir, allowed_roots, resolve_storage_path_fn, to_allowed_relative_fn, quote_fn):
    try:
        resolved_art = resolve_storage_path_fn(storage_path, data_dir=data_dir)
    except TypeError:
        resolved_art = resolve_storage_path_fn(storage_path)
    try:
        rel_allowed = (
            to_allowed_relative_fn(resolved_art, allowed_roots=allowed_roots)
            if allowed_roots is not None
            else to_allowed_relative_fn(resolved_art)
        )
    except TypeError:
        try:
            rel_allowed = to_allowed_relative_fn(resolved_art)
        except ValueError:
            return None, None
    except ValueError:
        return None, None
    return rel_allowed, '/api/files/download/' + quote_fn(rel_allowed, safe='/')


async def _verify_inventory_and_collect(
    session,
    owner,
    prefix,
    receipt_files,
    *,
    needed_relatives=None,
    collect_all_artifacts=False,
    member_metadata=None,
    copy_member_relations=False,
):
    """Verify full custody inventory (Decision D1 conservative) over narrow scalar rows.

    Retains off-page sibling mutation detection while avoiding sibling dict
    allocations, relation deep-copies, and path/root resolutions when not
    materializing full artifact inventory.
    """
    from sqlalchemy import select
    from database import JobArtifact

    prefix_slash = prefix + '/'
    prefix_len = len(prefix_slash)
    needed = needed_relatives if needed_relatives else ()
    need_urls = bool(collect_all_artifacts or needed)
    data_dir = None
    allowed_roots = None
    resolve_storage_path_fn = None
    to_allowed_relative_fn = None
    quote_fn = None
    if need_urls:
        from urllib.parse import quote
        from paths import get_allowed_roots, to_allowed_relative
        from services.storage_paths import get_data_dir, resolve_storage_path
        data_dir = get_data_dir()
        allowed_roots = {k: Path(v).resolve() for k, v in get_allowed_roots().items()}
        resolve_storage_path_fn = resolve_storage_path
        to_allowed_relative_fn = to_allowed_relative
        quote_fn = quote

    owned = {}
    downloads = {}
    artifacts = [] if collect_all_artifacts else None
    seen = set()
    inventory = await session.stream(
        select(
            JobArtifact.id,
            JobArtifact.logical_path,
            JobArtifact.storage_path,
            JobArtifact.sha256,
            JobArtifact.bytes,
        )
        .where(*owner)
        .execution_options(yield_per=500)
    )
    async for batch in inventory.partitions(500):
        for art_id, logical_path, storage_path, art_sha, art_bytes in batch:
            relative = logical_path[prefix_len:] if logical_path.startswith(prefix_slash) else logical_path
            info = receipt_files.get(relative)
            if relative in seen or info is None or art_sha != info['sha256'] or art_bytes != info['bytes']:
                raise ValueError('Native artifact identity changed')
            seen.add(relative)
            is_needed = bool(needed and relative in needed)
            if collect_all_artifacts or is_needed:
                rel_allowed, download = _resolve_download_url(
                    storage_path,
                    data_dir,
                    allowed_roots,
                    resolve_storage_path_fn,
                    to_allowed_relative_fn,
                    quote_fn,
                )
                if collect_all_artifacts:
                    meta = member_metadata.get(relative) if member_metadata else None
                    rels = meta.get('relations', []) if meta else []
                    artifacts.append({
                        'path': logical_path,
                        'bytes': art_bytes,
                        'download_url': download,
                        'artifact_id': art_id,
                        'sha256': art_sha,
                        'source_path': rel_allowed,
                        'role': meta.get('role') if meta else None,
                        'relations': copy.deepcopy(rels) if (copy_member_relations and rels) else list(rels),
                    })
                if is_needed:
                    owned[relative] = _ArtifactHandle(art_id, logical_path, storage_path, art_sha, art_bytes)
                    downloads[art_id] = download
    if len(seen) != len(receipt_files):
        raise ValueError('Native publication identity changed')
    return owned, downloads, artifacts


_EXCLUDED_POPULATIONS = frozenset({
    'excluded', 'rejected', 'filtered_out', 'pruned', 'failed', 'failed_pre_oracle', 'dropped',
})
_RETAINED_POPULATIONS = frozenset({
    'final_beam', 'retained', 'selected', 'passed', 'final', 'accepted',
})
_EVALUATED_POPULATIONS = frozenset({'evaluated', 'evaluation', 'scored'})


def _has_sequence_payload(row) -> bool:
    if isinstance(row.get('sequence'), str) and row['sequence'].strip():
        return True
    seqs = row.get('sequences')
    if isinstance(seqs, list):
        for entry in seqs:
            if isinstance(entry, str) and entry.strip():
                return True
            if isinstance(entry, dict) and isinstance(entry.get('sequence'), str) and entry['sequence'].strip():
                return True
    return False


def _record_target_state(raw) -> str | None:
    value = raw.get('target_state')
    return value if isinstance(value, str) and value else None


def _record_model(raw) -> int | None:
    for key in ('model', 'model_number'):
        val = raw.get(key)
        if not isinstance(val, bool) and isinstance(val, int):
            return val
    return None


def _record_model_numbers(raw) -> list[int] | None:
    vals = raw.get('model_numbers')
    if not isinstance(vals, list):
        return None
    parsed = [v for v in vals if not isinstance(v, bool) and isinstance(v, int)]
    return parsed if parsed else None


def _document_file_model_numbers(storage_path: str) -> list[int] | None:
    from services.storage_paths import resolve_storage_path
    file_path = resolve_storage_path(storage_path)
    if not file_path.is_file() or file_path.is_symlink():
        return None
    suffix = _structure_suffix(file_path)
    if suffix not in _STRUCTURE_SUFFIXES:
        return None
    try:
        raw = file_path.read_bytes()
        if suffix.endswith('.gz'):
            import gzip
            raw = gzip.decompress(raw)
        elif suffix.endswith('.zst'):
            import pyarrow as pa
            raw = pa.decompress(raw, codec='zstd').to_pybytes()
        if suffix.startswith('.bcif'):
            import io
            from biotite.structure.io.pdbx import BinaryCIFFile
            binary = BinaryCIFFile.read(io.BytesIO(raw))
            block = binary.block
            atom_site = block.get('atom_site')
            if atom_site is None:
                return None
            if 'pdbx_PDB_model_num' in atom_site:
                nums = [int(n) for n in atom_site['pdbx_PDB_model_num'].as_array(str).tolist()]
                return list(dict.fromkeys(nums))
            return [1]
        if suffix.startswith(('.cif', '.mmcif')):
            import io
            from Bio.PDB.MMCIF2Dict import MMCIF2Dict
            cols = MMCIF2Dict(io.StringIO(raw.decode('utf-8')))
            if '_atom_site.id' not in cols:
                return None
            nums = [int(n) for n in cols.get('_atom_site.pdbx_PDB_model_num', ['1'] * len(cols['_atom_site.id']))]
            return list(dict.fromkeys(nums))
        if suffix == '.pdb':
            import io
            from Bio.PDB.PDBParser import PDBParser
            structure = PDBParser(QUIET=True).get_structure('source', io.StringIO(raw.decode('utf-8')))
            return [int(m.serial_num) for m in structure]
    except Exception:
        return None
    return None


def _population_accounting(record_counts: dict, *, mode: str | None = None) -> dict:
    pops = dict(record_counts.get('populations') or {})
    observations = int(record_counts.get('observations', 0))
    molecular = int(record_counts.get('molecular_records', 0))
    total = int(record_counts.get('total', 0))
    excluded = sum(int(v) for k, v in pops.items() if str(k).lower() in _EXCLUDED_POPULATIONS)
    retained = sum(int(v) for k, v in pops.items() if str(k).lower() in _RETAINED_POPULATIONS)
    evaluated_explicit = sum(int(v) for k, v in pops.items() if str(k).lower() in _EVALUATED_POPULATIONS)
    is_eval_mode = str(mode or '').strip().lower() == 'evaluate'
    evaluated = evaluated_explicit if evaluated_explicit or not is_eval_mode else molecular
    generated = 0 if is_eval_mode else max(0, molecular - excluded - evaluated_explicit)
    return {
        'generated': generated,
        'evaluated': evaluated,
        'retained': retained,
        'excluded': excluded,
        'observation_only': observations,
        'total': total,
        'by_population': pops,
    }


def _project_record(job, index_id, position, raw, owned, downloads, *, copy_raw, structure_suffix_fn=None):
    row = copy.deepcopy(raw) if copy_raw else raw
    # The event ordinal is scoped to the immutable publication, never used
    # to pair a metric with a neighboring document or candidate.
    key = f'{index_id}:{position}'
    document = owned.get(row.get('document'))
    target_state = _record_target_state(row)
    doc_model = _record_model(row)
    model_numbers = _record_model_numbers(row)
    structures = []
    seen_structure_ids = set()
    if document is not None:
        primary_doc = {
            'artifact_id': document.id,
            'logical_path': document.logical_path,
            'sha256': document.sha256,
            'primary': True,
            'download_url': downloads[document.id],
        }
        if target_state is not None:
            primary_doc['target_state'] = target_state
        if doc_model is not None:
            primary_doc['model'] = doc_model
        if model_numbers:
            primary_doc['model_numbers'] = list(model_numbers)
        if isinstance(row.get('role'), str) and row['role']:
            primary_doc['role'] = row['role']
        structures.append(primary_doc)
        seen_structure_ids.add(document.id)
        ref = {'kind': 'native_document', 'job_id': job.id, 'artifact_id': document.id}
        if target_state is not None:
            ref['target_state'] = target_state
        if doc_model is not None:
            ref['model'] = doc_model
    elif _has_sequence_payload(row):
        ref = {
            'kind': 'native_sequence',
            'job_id': job.id,
            'publication_ref': index_id,
            'native_output_id': key,
        }
    else:
        ref = {
            'kind': 'native_observation',
            'job_id': job.id,
            'publication_ref': index_id,
            'native_record_id': key,
        }
    for relation in row.get('relations', []):
        related = owned.get(relation.get('document'))
        if related is not None:
            relation.update(
                artifact_id=related.id,
                sha256=related.sha256,
                download_url=downloads[related.id],
            )
            if (
                related.id not in seen_structure_ids
                and relation['role'] in _RELATION_STRUCTURE_ROLES
                and (structure_suffix_fn or _structure_suffix)(Path(related.logical_path)) in _STRUCTURE_SUFFIXES
            ):
                seen_structure_ids.add(related.id)
                rel_struct = {
                    'artifact_id': related.id,
                    'logical_path': related.logical_path,
                    'sha256': related.sha256,
                    'download_url': downloads[related.id],
                    'primary': False,
                    'relation_role': relation['role'],
                    'producer_field': relation['producer_field'],
                }
                rel_state = _record_target_state(relation)
                rel_model = _record_model(relation)
                if rel_state is not None:
                    rel_struct['target_state'] = rel_state
                if rel_model is not None:
                    rel_struct['model'] = rel_model
                structures.append(rel_struct)
    record_kind = (
        'document' if document is not None or row.get('document')
        else 'sequence' if _has_sequence_payload(row)
        else 'observation'
    )
    identity_context = {
        'job_id': job.id,
        'attempt': job.retry_count or 0,
        'publication_ref': index_id,
        'ordinal': position,
        'record_kind': record_kind,
    }
    if getattr(job, 'remote_attempt_id', None) is not None:
        identity_context['remote_attempt_id'] = job.remote_attempt_id
    if document is not None:
        identity_context['artifact_id'] = document.id
    if target_state is not None:
        identity_context['target_state'] = target_state
    if doc_model is not None:
        identity_context['model'] = doc_model
    for ctx_key in ('seed', 'sample_index', 'example_id'):
        ctx_val = row.get(ctx_key)
        if ctx_val is not None and not isinstance(ctx_val, bool):
            identity_context[ctx_key] = ctx_val
    if isinstance(row.get('role'), str) and row['role']:
        identity_context['role'] = row['role']
    elif isinstance(row.get('population'), str) and row['population']:
        identity_context['role'] = row['population']
    relation_roles = [
        rel['role'] for rel in row.get('relations', [])
        if isinstance(rel, dict) and isinstance(rel.get('role'), str) and rel['role']
    ]
    if relation_roles:
        identity_context['relation_roles'] = relation_roles
    row.update(candidate_key=key, candidate_ref=ref, structures=structures, identity_context=identity_context)
    row['record_kind'] = record_kind
    return row


def _normalize_rfd4_backend_token(value):
    if not isinstance(value, str):
        return None
    low = value.strip().lower()
    if low in {'colabfold_cuda', 'colabfold-cuda', 'cf_cuda', 'cf-cuda'}:
        return 'colabfold_cuda'
    if low in {'pytorch', 'reference', 'rfd4_proteina.sif'}:
        return 'pytorch'
    return low or None


def _find_stage_terminal_entry(terminals, role_tokens):
    if not isinstance(terminals, dict):
        return None, None
    for name, entry in terminals.items():
        low = str(name or '').strip().lower()
        if any(tok in low for tok in role_tokens):
            return str(name), entry if isinstance(entry, dict) else {'status': str(entry)}
    return None, None


def build_rfd4_stage_role_evidence(
    job,
    *,
    receipt=None,
    native_request=None,
    records=None,
    observation_errors=None,
    native_execution_status=None,
    record_counts=None,
):
    """Keep generator, evaluation, and refold stage roles independent on reopen (R1.10).

    Invariants:
    - A native validator (e.g. colabfold_cuda Protenix V2 refold oracle) NEVER
      implies native colabfold_cuda generation.
    - An optional failed evaluation or refold stage NEVER erases the primary record.
    """
    params = job.params if isinstance(getattr(job, 'params', None), dict) else {}
    provenance = job.provenance if isinstance(getattr(job, 'provenance', None), dict) else {}
    receipt_doc = receipt if isinstance(receipt, dict) else {}
    req_doc = native_request if isinstance(native_request, dict) else (
        params.get('rfd4_request') if isinstance(params.get('rfd4_request'), dict) else {}
    )
    rec_list = list(records or ())
    obs_errors = [str(e) for e in (observation_errors or ()) if e is not None]
    terminals = provenance.get('stage_terminal_states') if isinstance(provenance.get('stage_terminal_states'), dict) else {}
    stage_decisions = (
        provenance.get('colabfold_cuda_stage_decisions')
        if isinstance(provenance.get('colabfold_cuda_stage_decisions'), dict)
        else params.get('colabfold_cuda_stage_decisions')
        if isinstance(params.get('colabfold_cuda_stage_decisions'), dict)
        else {}
    )

    raw_mode = str(req_doc.get('mode') or '').strip().lower()
    if not raw_mode:
        job_mode = str(getattr(job, 'mode', '') or '').strip().lower()
        raw_mode = 'evaluate' if job_mode == 'evaluate' else 'generate'
    primary_role = 'evaluation' if raw_mode == 'evaluate' else 'generator'

    # Determine actual primary backend strictly from producer receipt (or primary stage decision
    # when receipt was intentionally omitted on a narrow continuation page), NEVER from refold.
    primary_backend = None
    if receipt_doc:
        explicit_rt = _normalize_rfd4_backend_token(receipt_doc.get('runtime_backend'))
        primary_backend = explicit_rt or 'pytorch'
    else:
        gen_dec = stage_decisions.get('RunRFD4Proteina')
        if isinstance(gen_dec, dict):
            primary_backend = _normalize_rfd4_backend_token(gen_dec.get('backend'))

    primary_record_count = int(
        (record_counts or {}).get('total')
        if isinstance(record_counts, dict) and (record_counts or {}).get('total') is not None
        else len(rec_list)
    )
    primary_records_preserved = primary_record_count > 0

    primary_status = str(
        native_execution_status
        or receipt_doc.get('execution_status')
        or getattr(job, 'status', '')
        or 'unknown'
    ).strip().lower()

    # --- Refold stage role (independent of generator & evaluation) ---
    oracle_runtime = (
        receipt_doc.get('oracle_runtime') if isinstance(receipt_doc.get('oracle_runtime'), dict)
        else params.get('oracle_runtime') if isinstance(params.get('oracle_runtime'), dict)
        else {}
    )
    refold_dec = stage_decisions.get('RunRFD4ProteinaRefold') if isinstance(stage_decisions.get('RunRFD4ProteinaRefold'), dict) else None
    refold_term_name, refold_term = _find_stage_terminal_entry(terminals, ('refold', 'oracle'))

    refold_families = set()
    for fam in ('protenix', 'af3', 'af2'):
        if isinstance(oracle_runtime.get(fam), dict) and oracle_runtime.get(fam):
            refold_families.add(fam)
    req_oracle_fam = str(req_doc.get('oracle_parameter_family') or params.get('oracle_parameter_family') or '').strip().lower()
    if req_oracle_fam in {'protenix', 'af3', 'af2'}:
        refold_families.add(req_oracle_fam)
    if refold_dec is not None and refold_dec.get('model_key') == 'protenix':
        refold_families.add('protenix')

    refold_stored = 0
    refold_missing = 0
    refold_metric_hits = 0
    for row in rec_list:
        if not isinstance(row, dict):
            continue
        for rel in row.get('relations') or ():
            if isinstance(rel, dict) and rel.get('role') in {'refold', 'refold_confidence'}:
                if rel.get('availability') == 'stored' or rel.get('artifact_id'):
                    refold_stored += 1
                else:
                    refold_missing += 1
        metrics_map = row.get('metrics')
        if isinstance(metrics_map, dict) and any(
            str(k).startswith(('oracle.', 'oracle_ppi.', 'oracle_dna.', 'oracle_apo.', 'refolded_'))
            for k in metrics_map
        ):
            refold_metric_hits += 1

    refold_errors = [
        err for err in obs_errors
        if any(tok in err.lower() for tok in ('refold', 'oracle', 'protenix', 'af2', 'af3'))
    ]
    refold_requested = bool(
        refold_families or refold_dec is not None or refold_term is not None
        or refold_stored or refold_missing or refold_metric_hits or refold_errors
    )
    refold_backend = None
    if refold_requested:
        if refold_dec is not None and _normalize_rfd4_backend_token(refold_dec.get('backend')):
            refold_backend = _normalize_rfd4_backend_token(refold_dec.get('backend'))
        elif 'protenix' in refold_families:
            px_img = str((oracle_runtime.get('protenix') or {}).get('PROTENIX_IMAGE') or '').lower()
            refold_backend = 'pytorch' if ('protenix.sif' in px_img and 'colabfold_cuda' not in px_img) else 'colabfold_cuda'
        elif refold_families:
            refold_backend = 'pytorch'
        else:
            refold_backend = 'unknown'

    if not refold_requested:
        refold_status = 'not_requested'
    elif refold_term is not None and str(refold_term.get('status') or '').strip().lower() in {'failed', 'cancelled', 'skipped', 'completed'}:
        refold_status = str(refold_term.get('status')).strip().lower()
    elif refold_errors and refold_stored == 0 and refold_metric_hits == 0:
        refold_status = 'failed'
    elif (refold_errors or refold_missing > 0) and (refold_stored > 0 or refold_metric_hits > 0):
        refold_status = 'partial'
    elif refold_stored > 0 or refold_metric_hits > 0:
        refold_status = 'completed'
    elif refold_missing > 0:
        refold_status = 'failed'
    else:
        refold_status = 'not_observed'

    # --- Evaluation stage role (primary when mode=='evaluate', optional otherwise) ---
    eval_term_name, eval_term = _find_stage_terminal_entry(
        terminals, ('evaluate', 'evaluation', 'developability', 'foldseek', 'cath', 'rosetta')
    )
    eval_errors = [
        err for err in obs_errors
        if any(tok in err.lower() for tok in ('evaluate', 'evaluation', 'developability', 'foldseek', 'cath', 'rosetta'))
    ]
    if primary_role == 'evaluation':
        generator_role = {
            'role': 'generator',
            'optional': True,
            'requested': False,
            'status': 'not_requested',
            'backend': None,
            'errors': [],
        }
        evaluation_role = {
            'role': 'evaluation',
            'optional': False,
            'requested': True,
            'status': primary_status,
            'backend': primary_backend,
            'record_count': primary_record_count,
            'errors': eval_errors,
        }
    else:
        # Primary role is generator; optional post/inline evaluation stays isolated.
        gen_errors = [
            err for err in obs_errors
            if err not in refold_errors and err not in eval_errors
        ]
        generator_role = {
            'role': 'generator',
            'optional': False,
            'requested': True,
            'status': primary_status,
            'backend': primary_backend,
            'record_count': primary_record_count,
            'errors': gen_errors,
        }
        providers = req_doc.get('providers') if isinstance(req_doc.get('providers'), dict) else {}
        inline_prof = str(((providers.get('inline_metrics') or {}).get('profile') if isinstance(providers.get('inline_metrics'), dict) else '') or '').strip().lower()
        tags = [str(t).lower() for t in ((req_doc.get('settings') or {}).get('metrics_tags') or ()) if isinstance(req_doc.get('settings'), dict)]
        eval_requested = bool(
            eval_term is not None
            or eval_errors
            or inline_prof == 'developability_metrics'
            or any(any(tok in t for tok in ('rosetta', 'foldseek', 'cath', 'developability')) for t in tags)
            or bool(oracle_runtime.get('foldseek'))
        )
        if not eval_requested:
            eval_status = 'not_requested'
            eval_backend = None
        else:
            eval_backend = 'pytorch'
            if eval_term is not None and str(eval_term.get('status') or '').strip().lower() in {'failed', 'cancelled', 'skipped', 'completed'}:
                eval_status = str(eval_term.get('status')).strip().lower()
            elif eval_errors:
                eval_status = 'failed'
            elif primary_records_preserved:
                eval_status = 'completed'
            else:
                eval_status = 'not_observed'
        evaluation_role = {
            'role': 'evaluation',
            'optional': True,
            'requested': eval_requested,
            'status': eval_status,
            'backend': eval_backend,
            'stage_id': eval_term_name,
            'errors': eval_errors,
        }

    refold_role = {
        'role': 'refold',
        'optional': True,
        'requested': refold_requested,
        'status': refold_status,
        'backend': refold_backend,
        'families': sorted(refold_families),
        'stored_observations': refold_stored,
        'missing_observations': refold_missing,
        'stage_id': refold_term_name or ('RunRFD4ProteinaRefold' if refold_dec is not None else None),
        'errors': refold_errors,
    }

    optional_stage_failures = [
        r['role']
        for r in (evaluation_role, refold_role)
        if r['optional'] and r['status'] == 'failed'
    ]
    active_backends = {
        r['backend']
        for r in (generator_role, evaluation_role, refold_role)
        if r.get('requested') and r.get('backend') not in {None, 'unknown'}
    }
    return {
        'schema': 'bms.rfd4_stage_roles.v1',
        'primary_role': primary_role,
        'primary_records_preserved': primary_records_preserved,
        'primary_record_count': primary_record_count,
        'native_generation_verified': (
            primary_role == 'generator' and generator_role['backend'] == 'colabfold_cuda'
        ),
        'mixed_backend': len(active_backends) > 1,
        'optional_stage_failures': optional_stage_failures,
        'generator': generator_role,
        'evaluation': evaluation_role,
        'refold': refold_role,
    }


async def read_published_generation_page(
    job,
    session,
    *,
    offset=0,
    limit=100,
    include_artifacts=None,
    include_receipt=None,
):
    """Read registered scalar page; missing publication is not zero yield.

    Hydrates only the requested [offset, offset + limit) record slice when an
    indexed manifest is present. Defaults include full artifacts/receipt on
    offset == 0 (for initial workbench/observer/adapter callers) and keep
    continuation pages (offset > 0) page-scoped unless explicitly requested.
    """
    if (
        isinstance(offset, bool) or not isinstance(offset, int) or offset < 0
        or isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000
    ):
        raise ValueError('Invalid native page')
    model, prefix, name, contract, owner, index, receipt, _ = await _load_verified_publication_header(job, session)
    source = _open_manifest_source(index, model, contract, prefer_full=False)
    records, record_counts = source.record_slice_with_counts(offset, limit)
    needed = _needed_relatives(records)
    want_artifacts = (offset == 0) if include_artifacts is None else bool(include_artifacts)
    want_receipt = (offset == 0) if include_receipt is None else bool(include_receipt)
    member_metadata = source.member_metadata() if want_artifacts else None
    owned, downloads, artifacts = await _verify_inventory_and_collect(
        session,
        owner,
        prefix,
        receipt['files'],
        needed_relatives=needed,
        collect_all_artifacts=want_artifacts,
        member_metadata=member_metadata,
        copy_member_relations=source.shared_inline,
    )
    result = [
        _project_record(
            job,
            index.id,
            position,
            raw,
            owned,
            downloads,
            copy_raw=source.shared_inline,
        )
        for position, raw in records
    ]
    publication_out = (
        _copy_publication(receipt)
        if want_receipt
        else _narrow_publication(receipt, [name, *sorted(needed)])
    )
    receipt_doc = source.receipt() if want_receipt else {}
    native_req = source.native_request() if want_receipt else None
    obs_errors = source.observation_errors()
    payload = {
        'receipt': receipt_doc,
        'publication': publication_out,
        'model_id': model,
        'owner_model_id': job.model_id,
        'execution_status': job.status,
        'native_execution_status': source.execution_status,
        'population_completeness': source.population_completeness,
        'observation_errors': obs_errors,
        'missingness': source.missingness(),
        'records': result,
        'offset': offset,
        'limit': limit,
        'total': record_counts['total'],
        'record_counts': record_counts,
        'population_accounting': _population_accounting(record_counts, mode=getattr(job, 'mode', None)),
        'native_request': native_req,
        'artifacts': artifacts if want_artifacts else [],
    }
    if model == 'rfd4_proteina':
        payload['stage_roles'] = build_rfd4_stage_role_evidence(
            job,
            receipt=receipt_doc if want_receipt else None,
            native_request=native_req,
            records=result,
            observation_errors=obs_errors,
            native_execution_status=source.execution_status,
            record_counts=record_counts,
        )
    return payload


async def read_published_generation_inventory(job, session):
    """Deliberate full inventory/export read: all records, full receipt, full artifact custody."""
    model, prefix, name, contract, owner, index, receipt, _ = await _load_verified_publication_header(job, session)
    source = _open_manifest_source(index, model, contract, prefer_full=True)
    if source.index_doc is not None:
        total_expected = int(source.index_doc['record_counts']['total'])
        records, record_counts = source.record_slice_with_counts(0, total_expected)
    else:
        records, record_counts = source.record_slice_with_counts(0, None)
    needed = _needed_relatives(records)
    member_metadata = source.member_metadata()
    owned, downloads, artifacts = await _verify_inventory_and_collect(
        session,
        owner,
        prefix,
        receipt['files'],
        needed_relatives=needed,
        collect_all_artifacts=True,
        member_metadata=member_metadata,
        copy_member_relations=source.shared_inline,
    )
    result = [
        _project_record(
            job,
            index.id,
            position,
            raw,
            owned,
            downloads,
            copy_raw=source.shared_inline,
        )
        for position, raw in records
    ]
    total = record_counts['total']
    receipt_doc = source.receipt()
    native_req = source.native_request()
    obs_errors = source.observation_errors()
    payload = {
        'receipt': receipt_doc,
        'publication': _copy_publication(receipt),
        'model_id': model,
        'owner_model_id': job.model_id,
        'execution_status': job.status,
        'native_execution_status': source.execution_status,
        'population_completeness': source.population_completeness,
        'observation_errors': obs_errors,
        'missingness': source.missingness(),
        'records': result,
        'offset': 0,
        'limit': total,
        'total': total,
        'record_counts': record_counts,
        'population_accounting': _population_accounting(record_counts, mode=getattr(job, 'mode', None)),
        'native_request': native_req,
        'artifacts': artifacts,
    }
    if model == 'rfd4_proteina':
        payload['stage_roles'] = build_rfd4_stage_role_evidence(
            job,
            receipt=receipt_doc,
            native_request=native_req,
            records=result,
            observation_errors=obs_errors,
            native_execution_status=source.execution_status,
            record_counts=record_counts,
        )
    return payload


read_published_generation_results = read_published_generation_inventory


_NATIVE_DOCUMENT_REF_KEYS = frozenset({'kind', 'job_id', 'artifact_id', 'target_state', 'model'})
_NATIVE_SEQUENCE_REF_KEYS = frozenset({'kind', 'job_id', 'publication_ref', 'native_output_id'})
_NATIVE_OBSERVATION_REF_KEYS = frozenset({'kind', 'job_id', 'publication_ref', 'native_record_id'})


async def read_publication_document_record(job, session, ref):
    """Exact native_document lookup projecting only the requested document record and its relations."""
    if not isinstance(ref, dict) or ref.get('kind') != 'native_document':
        raise ValueError('Invalid native record identity')
    if not set(ref).issubset(_NATIVE_DOCUMENT_REF_KEYS):
        raise ValueError('Invalid native record identity')
    if ref.get('job_id') != job.id:
        raise ValueError('Native record publication owner differs')
    artifact_id = ref.get('artifact_id')
    if not isinstance(artifact_id, str) or not artifact_id:
        raise ValueError('Invalid native record identity')
    req_state = ref.get('target_state')
    if req_state is not None and (not isinstance(req_state, str) or not req_state):
        raise ValueError('Invalid native record identity')
    req_model = ref.get('model')
    if req_model is not None and (isinstance(req_model, bool) or not isinstance(req_model, int)):
        raise ValueError('Invalid native record identity')
    model, prefix, name, contract, owner, index, receipt, target = await _load_verified_publication_header(
        job, session, extra_artifact_id=artifact_id
    )
    if target is None:
        raise ValueError('Native record identity differs from registered publication')
    target_relative = target.logical_path.removeprefix(prefix + '/')
    target_info = receipt['files'].get(target_relative)
    if target_info is None or target.sha256 != target_info['sha256'] or target.bytes != target_info['bytes']:
        raise ValueError('Native artifact identity changed')
    source = _open_manifest_source(index, model, contract, prefer_full=False)
    if source.is_known_ambiguous_document(target_relative):
        raise ValueError('Native record identity differs from registered publication')
    native_doc_prov = (target.provenance or {}).get('native_document') or {}
    hinted_ordinal = native_doc_prov.get('record_ordinal')
    raw = None
    offset = None
    if source.index_doc is not None and not isinstance(hinted_ordinal, bool) and isinstance(hinted_ordinal, int) and hinted_ordinal >= 0:
        candidate = source.record_at(hinted_ordinal)
        if candidate is not None and candidate.get('document') == target_relative:
            raw = candidate
            offset = hinted_ordinal
    if raw is None:
        ordinals = source.document_ordinals(target_relative)
        if len(ordinals) != 1:
            raise ValueError('Native record identity differs from registered publication')
        offset = ordinals[0]
        raw = source.record_at(offset)
        if raw is None or raw.get('document') != target_relative:
            raise ValueError('Native record identity differs from registered publication')
    needed = _needed_relatives([(offset, raw)])
    needed.add(target_relative)
    owned, downloads, _ = await _verify_inventory_and_collect(
        session,
        owner,
        prefix,
        receipt['files'],
        needed_relatives=needed,
        collect_all_artifacts=False,
    )
    record = _project_record(
        job,
        index.id,
        offset,
        raw,
        owned,
        downloads,
        copy_raw=source.shared_inline,
    )
    normalized_ref = {k: v for k, v in ref.items() if v is not None}
    if record['candidate_ref'] != normalized_ref:
        # Allow explicit model selection ONLY against an unsplit multi-model container
        # whose actual models include the requested model; never fall back silently.
        rec_ref = record['candidate_ref']
        if (
            req_model is not None
            and rec_ref.get('model') is None
            and {k: v for k, v in normalized_ref.items() if k != 'model'} == rec_ref
        ):
            declared_models = _record_model_numbers(raw)
            available_models = declared_models if declared_models is not None else _document_file_model_numbers(target.storage_path)
            if available_models is None or req_model not in available_models:
                raise ValueError('Requested model is not present in this exact document')
            record['candidate_ref'] = {**rec_ref, 'model': req_model}
            record['identity_context'] = {**record['identity_context'], 'model': req_model}
            if record.get('structures') and record['structures'][0].get('artifact_id') == artifact_id:
                record['structures'][0] = {**record['structures'][0], 'model': req_model}
        else:
            raise ValueError('Native record identity differs from registered publication')
    return record, _narrow_publication(receipt, [name, *sorted(needed)])


async def _read_bodyless_publication_record(job, session, ref):
    """Exact body-less native_sequence / native_observation lookup without page/sibling materialization."""
    kind = ref.get('kind')
    if kind == 'native_sequence':
        if set(ref) != _NATIVE_SEQUENCE_REF_KEYS:
            raise ValueError('Invalid native record identity')
        key = ref.get('native_output_id')
    elif kind == 'native_observation':
        if set(ref) != _NATIVE_OBSERVATION_REF_KEYS:
            raise ValueError('Invalid native record identity')
        key = ref.get('native_record_id')
    else:
        raise ValueError('Invalid native record identity')
    try:
        publication, ordinal = key.rsplit(':', 1)
        offset = int(ordinal)
    except (AttributeError, ValueError) as exc:
        raise ValueError('Invalid native record identity') from exc
    if offset < 0 or str(offset) != ordinal:
        raise ValueError('Invalid native record identity')
    if publication != ref.get('publication_ref') or ref.get('job_id') != job.id:
        raise ValueError('Native record publication owner differs')
    model, prefix, name, contract, owner, index, receipt, _ = await _load_verified_publication_header(job, session)
    if index.id != publication:
        raise ValueError('Native record identity differs from registered publication')
    source = _open_manifest_source(index, model, contract, prefer_full=False)
    raw = source.record_at(offset)
    if raw is None:
        raise ValueError('Native record identity differs from registered publication')
    needed = _needed_relatives([(offset, raw)])
    owned, downloads, _ = await _verify_inventory_and_collect(
        session,
        owner,
        prefix,
        receipt['files'],
        needed_relatives=needed,
        collect_all_artifacts=False,
    )
    record = _project_record(
        job,
        index.id,
        offset,
        raw,
        owned,
        downloads,
        copy_raw=source.shared_inline,
    )
    if record['candidate_ref'] != ref:
        raise ValueError('Native record identity differs from registered publication')
    return record, _narrow_publication(receipt, [name, *sorted(needed)])


async def read_publication_record(job, session, ref):
    """Exact single-record native lookup (body-less sequence/observation or document)."""
    if not isinstance(ref, dict):
        raise ValueError('Invalid native record identity')
    if ref.get('kind') == 'native_document':
        return await read_publication_document_record(job, session, ref)
    return await _read_bodyless_publication_record(job, session, ref)


async def native_result_counts(session, job_ids):
    """Registered native record counts per Job; absent publication stays absent (never zero-filled)."""
    from sqlalchemy import func, select
    from database import JobArtifact
    from db_dialect import json_array_length, json_int
    ids = [str(i) for i in job_ids]
    if not ids:
        return {}
    indexes = {f'{prefix}/{name}' for prefix, name, _ in
               [*PUBLICATIONS.values(), ('collected/laproteina_evaluation', 'manifest.json', '')]}
    rows = await session.execute(
        select(JobArtifact.owner_job_id, JobArtifact.attempt,
               func.coalesce(
                   json_int(JobArtifact.provenance, 'native_generation_manifest_summary', 'record_count'),
                   json_array_length(JobArtifact.provenance, 'native_generation_manifest', 'records'),
               ))
        .where(JobArtifact.owner_job_id.in_(ids), JobArtifact.logical_path.in_(indexes)))
    best = {}
    for job_id, attempt, count in rows.all():
        if count is not None and (job_id not in best or attempt >= best[job_id][0]):
            best[job_id] = (attempt, int(count))
    return {job_id: count for job_id, (_, count) in best.items()}
