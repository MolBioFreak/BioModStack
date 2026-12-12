"""Pinned ESMFold2 scalar, CIF confidence and raw-token PAE readback."""
import hashlib
import json
import math
from collections import OrderedDict
from pathlib import Path
from zipfile import BadZipFile

from sqlalchemy import select
from database import Design, Job
from services.core_protein_scientific_contract import revision_for_job, validate_metrics

SCALAR_DIALECT = {
    'name': 'biohub_esmfold2_token_scalar_v1',
    'esm_commit': '0e49787c701f63416d39b0007a2ee4269e740620',
}
LEGACY_SCALAR_DIALECTS = (
    {
        'name': 'biohub_esmfold2_token_scalar_v1',
        'esm_commit': 'c94ed8d763bbd7088b296949e5b401e8ea12073a',
        'transformers_commit': '3a8956fb4d4ea16b0ec8e71deef2c2909b6a5cbf',
    },
)
CF_EF2_COMMIT = 'b3b5187eb624132aa8ab1593cad1dd4793c9d7d9'
CF_EF2_DIALECT_NAME = 'colabfold_cuda_ef2_v1'
CF_EF2_DIALECT_DICT = {
    'name': CF_EF2_DIALECT_NAME,
    'colabfold_cuda_commit': CF_EF2_COMMIT,
}
CF_EF2_ACCEPTED_DIALECTS = (CF_EF2_DIALECT_NAME, CF_EF2_DIALECT_DICT)
ACCEPTED_SCALAR_DIALECTS = (SCALAR_DIALECT, *LEGACY_SCALAR_DIALECTS, *CF_EF2_ACCEPTED_DIALECTS)


def _is_cf_ef2_dialect(dialect) -> bool:
    return dialect == CF_EF2_DIALECT_NAME or (
        isinstance(dialect, dict) and dialect.get('name') == CF_EF2_DIALECT_NAME
    )


def _producer_version_for_dialect(dialect):
    if _is_cf_ef2_dialect(dialect):
        commit = (
            dialect.get('colabfold_cuda_commit')
            if isinstance(dialect, dict) and isinstance(dialect.get('colabfold_cuda_commit'), str) and dialect.get('colabfold_cuda_commit')
            else CF_EF2_COMMIT
        )
        return f'colabfold-cuda@{commit}'
    if isinstance(dialect, dict):
        esm_commit = dialect.get('esm_commit')
        transformers_commit = dialect.get('transformers_commit')
        if isinstance(esm_commit, str) and esm_commit:
            if isinstance(transformers_commit, str) and transformers_commit:
                return f'Biohub/esm@{esm_commit};Biohub/transformers@{transformers_commit}'
            return f'Biohub/esm@{esm_commit}'
    return 'Biohub/esm@' + SCALAR_DIALECT['esm_commit']


PRODUCER_VERSION = _producer_version_for_dialect(SCALAR_DIALECT)


def _descriptors_for_dialect(dialect):
    producer_version = _producer_version_for_dialect(dialect)
    if _is_cf_ef2_dialect(dialect):
        derivation_version = CF_EF2_DIALECT_NAME
    elif isinstance(dialect, dict) and isinstance(dialect.get('name'), str):
        derivation_version = dialect['name']
    else:
        derivation_version = SCALAR_DIALECT['name']
    return [
        dict(metric_key=key, unit='fraction' if key == 'plddt' else 'dimensionless', direction='higher_is_better',
             scope='model_token_mean' if key == 'plddt' else 'model',
             producer_version=producer_version, derivation_version=derivation_version)
        for key in ('plddt', 'ptm', 'iptm')
    ]


DESCRIPTORS = _descriptors_for_dialect(SCALAR_DIALECT)


def scalar_block(payload, *, candidate_id, document_id, artifact_sha256):
    source = dict(candidate_id=candidate_id, document_id=document_id, artifact_sha256=artifact_sha256)
    dialect = payload.get('scalar_dialect')
    verified_dialect = dialect in ACCEPTED_SCALAR_DIALECTS
    descriptors = _descriptors_for_dialect(dialect) if verified_dialect else DESCRIPTORS
    records = []
    for descriptor in descriptors:
        key = 'plddt_mean' if descriptor['metric_key'] == 'plddt' else descriptor['metric_key']
        value = payload.get(key)
        state, reason = 'ok', None
        if not verified_dialect:
            state, reason = 'unavailable', 'unverified_scalar_dialect'
        elif (payload.get('scalar_states') or {}).get(key) == 'invalid':
            state, reason = 'invalid', 'invalid_native_scalar'
        elif value is None:
            state, reason = 'unavailable', 'missing_native_scalar'
        elif type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
            state, reason = 'invalid', 'invalid_native_scalar'
        records.append(dict(descriptor, state=state, value=value if state == 'ok' else None,
                            reason_code=reason, source=source))
    return dict(schema_version=1, producer='esmfold2', candidate_id=candidate_id,
        document_id=document_id, metrics=validate_metrics(records, descriptors, expected_source=source))


def canonical_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _resolve_esmfold2_final_root(output_path, job=None):
    if job is not None:
        from services.nextflow import sequence_batch_roster
        params = job.params or {}
        roster = [row['name'] for row in sequence_batch_roster(params)]
        count = params.get('num_parallel_jobs', 1)
        if not roster and type(count) is int and count > 1:
            name = params.get('sequence_name') or 'predicted'
            roster = [f'{name}_job{i}' for i in range(count)]
        if len(roster) > 1:
            from services.core_protein_result_contract import CandidateIntegrityError
            root = output_path / 'final/esmfold2'
            roots = list(root.glob('*/esmfold2_results'))
            if ({p.parent.name for p in roots} != set(roster) or
                    any(not p.resolve().is_relative_to(output_path.resolve()) for p in roots)):
                raise CandidateIntegrityError('candidate_publication_mismatch', 'ESMFold2 task roster mismatch')
            return root

    esmfold2_root = output_path / "final" / "esmfold2"
    # The workflow publishes single-sequence jobs under
    # final/esmfold2/<sequence_name>/esmfold2_results. Keep the older aggregate
    # directory candidates for backward compatibility, but discover only the
    # bounded one-level sequence namespace rather than recursively scanning the
    # job root.
    sequence_roots = (
        sorted(esmfold2_root.glob("*/esmfold2_results"))
        if esmfold2_root.is_dir()
        else []
    )
    candidates = [
        esmfold2_root / "esmfold2_results",
        *sequence_roots,
        esmfold2_root,
        output_path / "esmfold2_results",
        output_path / "pdb_files" / "esmfold2_results",
        output_path,
    ]
    for candidate in candidates:
        if not candidate.exists():
            continue
        try:
            manifest = json.loads((candidate / "manifest.json").read_text())
        except Exception:
            manifest = None
        if isinstance(manifest, dict) and str(manifest.get("workflow") or "").strip().lower() == "esmfold2":
            return candidate
        if any(candidate.glob("*.metrics.json")) and (
            any(candidate.glob("*.cif")) or any(candidate.glob("*.mmcif")) or any(candidate.glob("*.pdb"))
        ):
            return candidate
    return None


async def _verified_publication(job_id, session, *, job=None):
    """Verify one Job's whole publication once; callers select from it."""
    from paths import resolve_runtime_data_path
    from services.core_protein_result_contract import prepare_esmfold2_publication
    with session.no_autoflush:
        if job is None or str(getattr(job, 'id', None)) != str(job_id):
            job = await session.scalar(select(Job).where(Job.id == job_id))
        if job is None or revision_for_job(job) != 1 or job.model_id != 'esmfold2':
            raise ValueError('missing_esmfold2_publication_authority')
        if not isinstance(job.output_dir, str) or not job.output_dir:
            raise ValueError('missing_producer_publication_root')
        root = resolve_runtime_data_path(job.output_dir)
        root = _resolve_esmfold2_final_root(root, job)
        if root is None:
            raise ValueError('missing_producer_publication_root')
        rows = list((await session.execute(select(Design).where(
            Design.job_id == job.id, Design.source_stage.is_(None)))).scalars())
        key = _publication_fingerprint(job, root, rows)
        cached = _VERIFIED_PUBLICATIONS.get(job.id)
        if cached is not None and cached[0] == key:
            _VERIFIED_PUBLICATIONS.move_to_end(job.id)
            prepared, receipt = cached[1], cached[2]
        else:
            prepared, receipt = prepare_esmfold2_publication(job, root, rows)
            _VERIFIED_PUBLICATIONS[job.id] = (key, prepared, receipt)
            _VERIFIED_PUBLICATIONS.move_to_end(job.id)
            while len(_VERIFIED_PUBLICATIONS) > _VERIFIED_PUBLICATION_LIMIT:
                _VERIFIED_PUBLICATIONS.popitem(last=False)
    return {row.id: row for row in rows}, prepared, root, receipt


# Full verification re-reads, hashes and parses every structure in a Job's
# publication; a results page repeated that on every request. The verified
# result is reused only while nothing it depends on has changed: every file
# under the publication root (path, size, mtime, inode, so additions and
# removals that the inventory check would reject also invalidate), the Job's
# recorded provenance, and the Design rows. Any change re-runs the full check.
_VERIFIED_PUBLICATION_LIMIT = 16
_VERIFIED_PUBLICATIONS: "OrderedDict[str, tuple[str, dict, dict]]" = OrderedDict()


def _publication_fingerprint(job, root, rows) -> str:
    digest = hashlib.sha256()
    digest.update(str(root.resolve()).encode())
    # Every persisted column of every Design row: verification also compares
    # the stored scientific blocks with the publication, so an edited row must
    # re-run it.
    row_state = sorted(
        json.dumps({c.key: getattr(r, c.key, None) for c in r.__table__.columns},
                   sort_keys=True, default=str)
        if hasattr(r, '__table__') else json.dumps(vars(r), sort_keys=True, default=str)
        for r in rows
    )
    digest.update(json.dumps({'provenance': job.provenance or {}, 'params': job.params or {},
                              'rows': row_state}, sort_keys=True, default=str).encode())
    for path in sorted(p for p in root.resolve().rglob('*') if p.is_file()):
        stat = path.lstat()
        digest.update(
            f'{path}\0{stat.st_size}\0{stat.st_mtime_ns}\0{stat.st_ctime_ns}\0{stat.st_mode}\0{stat.st_ino}\n'.encode()
        )
    return digest.hexdigest()


async def verified_esmfold2_design(design, session, *, job=None):
    """Return selected {block, artifacts, payload, ...} after whole-set verification.

    block.metrics are native fractional scalars. Only display pLDDT uses x100.
    No DB writes or legacy authority inference; consumers use verified snapshots.
    """
    rows, prepared, root, receipt = await _verified_publication(design.job_id, session, job=job)
    row = rows.get(design.id)
    if row is None:
        raise ValueError('foreign selected design')
    selected = prepared.get(row.name)
    if selected is None:
        raise ValueError('foreign selected design')
    return dict(selected, publication_root=root, publication_receipt=receipt)


async def scientific_documents(designs, session, *, job=None):
    """Documents for one Job's designs from a single publication verification."""
    if not designs:
        return {}
    try:
        rows, prepared, _root, _receipt = await _verified_publication(designs[0].job_id, session, job=job)
    except _ERRORS:
        return {}
    documents = {}
    for design in designs:
        row = rows.get(design.id)
        selected = prepared.get(row.name) if row is not None else None
        if selected is not None:
            documents[design.id] = _document(design, dict(selected, source_kind=_source_kind(selected)))
    return documents


def scalar_records_from_publication(design, job, read):
    """Verify scalar bytes and committed document binding, not coordinate bytes."""
    from services.core_protein_result_contract import _persisted_candidate_artifacts
    from services.core_protein_scientific_contract import hydrate_candidate_publication
    receipt = hydrate_candidate_publication(job, cache_key_obj=read)
    artifacts = _persisted_candidate_artifacts(receipt, design)
    from services.core_protein_result_contract import candidate_manifest
    descriptor = candidate_manifest(receipt, design.name)
    manifest = read(descriptor)
    if manifest.get('schema_version') != 2 or manifest.get('workflow') != 'esmfold2':
        raise ValueError('foreign scalar manifest')
    entries = read(descriptor, index=('samples', 'sample_id'))
    entry = entries[design.name]
    root = Path(descriptor['path']).parent
    cif_decl = entry.get('cif')
    pdb_decl = entry.get('pdb')
    if (cif_decl is not None) == (pdb_decl is not None):
        raise ValueError('foreign scalar document binding')
    structure_role = 'cif' if cif_decl is not None else 'pdb'
    other_role = 'pdb' if structure_role == 'cif' else 'cif'
    declared_structure = entry[structure_role]
    if (design.source_stage is not None
            or artifacts['structure']['path'] != str(root / declared_structure)
            or artifacts['metrics']['path'] != str(root / entry['metrics'])):
        raise ValueError('foreign scalar document binding')
    payload = read(artifacts['metrics'])
    if payload.get('sample_id') != design.name or payload.get(structure_role) != declared_structure or payload.get(other_role) is not None:
        raise ValueError('foreign scalar companion')
    block = scalar_block(payload, candidate_id=design.name, document_id=entry['metrics'],
                         artifact_sha256=artifacts['metrics']['sha256'])
    if canonical_bytes(block) != canonical_bytes(design.confidence_metrics.get('core_protein_scientific')):
        raise ValueError('changed scalar publication')
    return block['metrics']


CONFIDENCE_DIALECT = {**SCALAR_DIALECT, 'name': 'biohub_esmfold2_native_confidence_v1'}
ACCEPTED_CONFIDENCE_DIALECTS = tuple(
    {**dialect, 'name': 'biohub_esmfold2_native_confidence_v1'}
    for dialect in (SCALAR_DIALECT, *LEGACY_SCALAR_DIALECTS)
) + CF_EF2_ACCEPTED_DIALECTS
_ERRORS = (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError, BadZipFile, EOFError)


def _source_kind(selected):
    return 'mmcif' if Path(selected['artifacts']['structure']['path']).suffix.lower() in ('.cif', '.mmcif') else 'pdb'


async def verified_native_design(design, session, *, structure_only=False, required_roles=None, parse_native=True, verify_only=False, job=None):
    # Optional tensor parsing is deliberately NOT part of structure authority.
    selected = await verified_esmfold2_design(design, session, job=job)
    return dict(selected, design_id=design.id, source_kind=_source_kind(selected),
        native={'confidence_dialect': selected['payload'].get('confidence_dialect')})


def _binding(selected):
    return {k: selected['block'][k] for k in ('candidate_id', 'document_id')}


def _document(design, selected):
    from services.scientific_viewer_contract import ViewerDocument
    return ViewerDocument(documentId='primary', candidateId=design.id,
        contentSha256=selected['artifacts']['structure']['sha256'], sourceKind=selected['source_kind'])


async def scientific_document(design, session, *, job=None):
    try:
        return _document(design, await verified_native_design(design, session, structure_only=True, job=job))
    except _ERRORS:
        return None


def _unavailable(design, metric, reason):
    from services.analysis_registry import unavailable_scientific_identity
    from services.scientific_viewer_contract import ScientificViewerMetric
    return ScientificViewerMetric.model_validate(unavailable_scientific_identity(design, metric, reason))


def _pdb_residue_confidence(selected):
    """Read cf-ef2 PDB residue B-factors (0..100 -> /100 fraction) for colabfold_cuda_ef2_v1."""
    dialect = selected['payload'].get('scalar_dialect')
    if selected['source_kind'] != 'pdb' or dialect not in CF_EF2_ACCEPTED_DIALECTS:
        raise ValueError('unverified_esmfold2_pdb_confidence_dialect')
    grouped = {}
    selected_model = 1
    for line in selected['snapshots']['structure'].decode('utf-8').splitlines():
        if line.startswith('MODEL '):
            selected_model = int(line[10:14].strip())
            continue
        if not line.startswith(('ATOM  ', 'HETATM')):
            continue
        if len(line) < 66:
            raise ValueError('malformed_native_pdb_atom_line')
        chain_id = line[21:22].strip()
        auth_seq_raw = line[22:26].strip()
        if not chain_id or not auth_seq_raw:
            raise ValueError('missing_native_pdb_residue_identity')
        auth_seq = int(auth_seq_raw)
        residue_name = line[17:20].strip()
        insertion_code = line[26:27].strip() if len(line) > 26 else ''
        selected_altloc = line[16:17].strip() if len(line) > 16 else ''
        value = float(line[60:66].strip()) / 100.0
        if not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError('invalid_native_pdb_confidence')
        residue = dict(
            chain_id=chain_id,
            residue_name=residue_name,
            insertion_code=insertion_code,
            selected_model=selected_model,
            selected_altloc=selected_altloc,
            auth_asym_id=chain_id,
            auth_seq_id=auth_seq,
            label_asym_id=None,
            label_seq_id=None,
            source_entity_id=None,
            entity_instance_id=None,
        )
        key = tuple(residue.values())
        if key not in grouped:
            grouped[key] = (residue, [value])
        else:
            grouped[key][1].append(value)
    if not grouped:
        raise ValueError('empty_native_pdb_structure')
    residues = [dict(r, index=i) for i, (r, _) in enumerate(grouped.values())]
    values = [sum(scores) / len(scores) for _, scores in grouped.values()]
    axis = dict(
        _binding(selected),
        source_sha256=selected['artifacts']['structure']['sha256'],
        residues=residues,
        producer_version=_producer_version_for_dialect(dialect),
        confidence_scope='collapsed_residue',
        stored_units='percent',
    )
    return axis, values


def _cif_residue_confidence(selected):
    """Pinned writer expands collapsed-residue pLDDT ×100 to all its atoms.

    Read that identified channel, not guessed legacy B-factor meaning. Preserve
    author/label namespaces, heteromers, ligands, insertion codes and altlocs.
    The raw model-token mean remains independently published in scalar_block.
    """
    if selected['source_kind'] == 'pdb':
        return _pdb_residue_confidence(selected)
    from io import StringIO
    from Bio.PDB.MMCIF2Dict import MMCIF2Dict
    if selected['source_kind'] != 'mmcif' or selected['payload'].get('scalar_dialect') not in ACCEPTED_SCALAR_DIALECTS:
        raise ValueError('unverified_esmfold2_cif_confidence_dialect')
    table = MMCIF2Dict(StringIO(selected['snapshots']['structure'].decode('utf-8')))
    scores = table['_atom_site.B_iso_or_equiv']
    def cell(key, i, *, optional=False):
        column = table.get('_atom_site.' + key)
        if column is None and optional:
            return None
        if not isinstance(column, list) or len(column) != len(scores):
            raise ValueError('invalid_native_cif_column')
        return None if column[i] in ('.', '?', '') else column[i]
    def number(value):
        return int(value) if value is not None else None
    grouped = {}
    for i, raw in enumerate(scores):
        auth, label = cell('auth_asym_id', i, optional=True), cell('label_asym_id', i)
        auth_seq, label_seq = number(cell('auth_seq_id', i, optional=True)), number(cell('label_seq_id', i))
        if not (auth and auth_seq is not None or label and label_seq is not None):
            raise ValueError('missing_native_cif_residue_identity')
        residue = dict(chain_id=auth or label, residue_name=cell('label_comp_id', i),
            insertion_code=cell('pdbx_PDB_ins_code', i, optional=True) or '',
            selected_model=number(cell('pdbx_PDB_model_num', i)),
            selected_altloc=cell('label_alt_id', i) or '',
            auth_asym_id=auth, auth_seq_id=auth_seq, label_asym_id=label, label_seq_id=label_seq,
            source_entity_id=cell('label_entity_id', i), entity_instance_id=None)
        value = float(raw) / 100.0
        if not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError('invalid_native_cif_confidence')
        key = tuple(residue.values())
        if key in grouped and grouped[key][1] != value:
            raise ValueError('inconsistent_native_residue_confidence')
        grouped.setdefault(key, (residue, value))
    axis = dict(_binding(selected), source_sha256=selected['artifacts']['structure']['sha256'],
        residues=[dict(r, index=i) for i, (r, _) in enumerate(grouped.values())],
        producer_version=_producer_version_for_dialect(selected['payload'].get('scalar_dialect')),
        confidence_scope='collapsed_residue', stored_units='percent')
    return axis, [value for _, value in grouped.values()]


async def compute_persisted_native_metric(design, metric, session, *, selected=None):
    try:
        selected = selected or await verified_native_design(design, session)
        if selected['design_id'] != design.id:
            raise ValueError('foreign_selected_native_snapshot')
        if metric == 'chain_metrics':
            return _unavailable(design, metric, 'missing_native_chain_axis_mapping')
        if metric != 'residue_plddt':
            raise ValueError('unsupported_native_metric')
        axis, values = _cif_residue_confidence(selected)
        from services.scientific_viewer_contract import ScientificResidueMetric
        return ScientificResidueMetric(schema_name='core_protein_viewer_metric', schema_version=1,
            contract_revision=1, design_id=design.id, design_name=design.name, status='ok', reason=None,
            metric=metric, units='fraction', values=values, document=_document(design, selected),
            producer_binding=_binding(selected), artifact_sha256=selected['artifacts']['structure']['sha256'],
            axis=axis, native_positions=list(range(len(values))))
    except _ERRORS:
        return _unavailable(design, metric, 'missing_or_invalid_esmfold2_native_evidence')


def _native_pae(selected):
    import numpy as np
    from io import BytesIO
    if selected['payload'].get('confidence_dialect') not in ACCEPTED_CONFIDENCE_DIALECTS:
        raise ValueError('unverified_native_confidence_dialect')
    with np.load(BytesIO(selected['snapshots']['native_confidence']), allow_pickle=False) as arrays:
        if arrays['sample_id'].item() != selected['block']['candidate_id']:
            raise ValueError('foreign_native_confidence_sample')
        if 'pae' not in arrays:
            return None, None
        matrix = arrays['pae']
        if (matrix.dtype.kind not in 'fiu' or matrix.ndim != 2 or not matrix.size
                or matrix.shape[0] != matrix.shape[1] or not np.all(np.isfinite(matrix)) or np.any(matrix < 0)):
            raise ValueError('invalid_native_pae')
        n = matrix.shape[0]
        # Available producer metadata is advisory, not chain-instance identity.
        # A malformed metadata vector cannot invalidate otherwise usable PAE.
        metadata = {}
        for key in ('residue_index', 'entity_id'):
            values = arrays[key] if key in arrays else None
            metadata[key] = values.tolist() if values is not None and values.shape == (n,) and values.dtype.kind in 'iu' else [None] * n
        axis = dict(_binding(selected), source_sha256=selected['artifacts']['structure']['sha256'],
            axis_kind='model_token', producer_version=_producer_version_for_dialect(selected['payload'].get('confidence_dialect')),
            mapping_reason='native_token_to_structure_mapping_unavailable', orientation='native_output_order',
            tokens=[dict(index=i, **{k: v[i] for k, v in metadata.items()}) for i in range(n)])
        return axis, matrix


async def compute_persisted_pae(design, params, session, *, selected=None):
    try:
        selected = selected or await verified_native_design(design, session)
        if selected['design_id'] != design.id:
            raise ValueError('foreign_selected_native_snapshot')
        if 'native_confidence' not in selected['artifacts']:
            reason = ('native_pae_not_reported' if selected['payload'].get('confidence_dialect') in ACCEPTED_CONFIDENCE_DIALECTS
                      else 'not_retained_by_producer')
            result = _unavailable(design, 'pae', reason)
        else:
            axis, matrix = _native_pae(selected)
            if matrix is None:
                result = _unavailable(design, 'pae', 'native_pae_not_reported')
            else:
                import numpy as np
                from services.scientific_viewer_contract import ScientificViewerMetric
                n = len(matrix)
                maximum = params.get('max_size', 300)
                if type(maximum) is not int or maximum < 1:
                    raise ValueError('invalid_pae_sample_size')
                indexes = np.linspace(0, n - 1, min(n, maximum), dtype=int).tolist()
                result = ScientificViewerMetric(schema_name='core_protein_viewer_metric', schema_version=1,
                    contract_revision=1, design_id=design.id, design_name=design.name, metric='pae', status='ok', reason=None,
                    document=_document(design, selected), producer_binding=_binding(selected),
                    artifact_sha256=selected['artifacts']['native_confidence']['sha256'], row_axis=axis, column_axis=axis,
                    native_row_positions=list(range(n)), native_column_positions=list(range(n)), native_shape=[n, n],
                    sampled_row_indices=indexes, sampled_column_indices=indexes,
                    pae_matrix=matrix[np.ix_(indexes, indexes)].tolist(), size=len(indexes))
    except _ERRORS:
        result = _unavailable(design, 'pae', 'missing_or_invalid_esmfold2_native_evidence')
    return result.model_dump(mode='json'), {'status': result.status, 'reason': result.reason}, None
