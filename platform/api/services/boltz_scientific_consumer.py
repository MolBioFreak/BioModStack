"""Read marked Boltz evidence through its persisted owning Job, never caller claims."""
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select
from database import Design, Job
from services.boltz_scientific_persistence import _verified_publication, _revalidate
from services.core_protein_scientific_contract import revision_for_job
from services.canonical_json import canonical_json_bytes


# Producer summaries, not a universal ranking or profile-derived means.
SCALAR_DESCRIPTORS = {
    'ptm': ('dimensionless', 'overall', 'higher_is_better'),
    'complex_plddt': ('fraction', 'complex', 'higher_is_better'),
    'confidence_score': ('dimensionless', 'native_weighted_complex_confidence', 'higher_is_better'),
    'iptm': ('dimensionless', 'native_interchain', 'higher_is_better'),
    'ligand_iptm': ('dimensionless', 'native_ligand_interface', 'higher_is_better'),
    'protein_iptm': ('dimensionless', 'native_protein_interface', 'higher_is_better'),
    'complex_iplddt': ('fraction', 'native_interface_weighted_complex', 'higher_is_better'),
    'complex_pde': ('angstrom', 'native_contact_weighted_pairs', 'lower_is_better'),
    'complex_ipde': ('angstrom', 'native_contact_weighted_interchain_pairs', 'lower_is_better'),
}


def _structure_source_kind(path_value: str) -> str:
    return 'mmcif' if Path(path_value).suffix.lower() in ('.cif', '.mmcif') else 'pdb'


def _cf_boltz2_helpers():
    from services import aligned_error_utils  # registers shared scripts root
    from lib.boltz_native_identity import (
        COLABFOLD_CUDA_BOLTZ2_DIALECT,
        cf_boltz2_token_plddt_fractions,
        map_cf_boltz2_summary_scalars,
    )
    return COLABFOLD_CUDA_BOLTZ2_DIALECT, map_cf_boltz2_summary_scalars, cf_boltz2_token_plddt_fractions


def scalar_records(confidence, source, producer_version, *, derivation_version='boltz-native-scalar-v1'):
    import math
    from services.core_protein_scientific_contract import validate_metric
    if not isinstance(confidence, dict):
        raise ValueError("native confidence must be an object")
    records = []
    for key, (unit, scope, direction) in SCALAR_DESCRIPTORS.items():
        value = confidence.get(key)
        state, reason = 'ok', None
        if value is None:
            state, reason = 'unavailable', 'not_reported'
        elif (type(value) not in (int, float) or not math.isfinite(value)
              or value < 0 or (unit != 'angstrom' and value > 1)):
            state, reason, value = 'invalid', 'outside_native_domain', None
        records.append(validate_metric(dict(metric_key=key, state=state, value=value,
            reason_code=reason, unit=unit, scope=scope, direction=direction,
            producer_version=producer_version, derivation_version=derivation_version,
            source=source), expected_source=source))
    return records


def cf_boltz2_scalar_records(raw_summary, chain_map, source, producer_version):
    _, map_cf_boltz2_summary_scalars, _ = _cf_boltz2_helpers()
    mapped = map_cf_boltz2_summary_scalars(raw_summary, chain_map)
    return scalar_records(
        mapped, source, producer_version, derivation_version='colabfold-cuda-boltz2-scalar-v1',
    )


async def verified_boltz_design(design, session) -> dict[str, Any]:
    """Return freshly verified native identity; no UUID allocation or DB writes.

    Verify selected bytes against launch/workflow authority and the committed
    receipt. Cohort admission is deliberately not repeated for a selected view.
    """
    from paths import get_data_root, resolve_runtime_data_path
    with session.no_autoflush:
        job = await session.scalar(select(Job).where(Job.id == design.job_id))
        if job is None or revision_for_job(job) != 1 or job.model_id not in ('boltz', 'boltz2'):
            raise ValueError('missing_producer_native_axis_ledger')
        if not isinstance(job.output_dir, str) or not job.output_dir:
            raise ValueError('missing_producer_publication_root')
        root = Path(job.output_dir)
        root = resolve_runtime_data_path(root) if root.is_absolute() else get_data_root() / root
        row = await session.scalar(select(Design).where(
            Design.id == design.id, Design.job_id == job.id, Design.source_stage.is_(None)))
        if row is None:
            raise ValueError('foreign selected design')
        prepared, receipt = _verified_publication(job, root, document=row.name)
        selected = prepared[row.name]
        prior = (job.provenance or {})['core_protein_candidate_publication']
        expected_receipt = dict(receipt,
            workflow_inventory=prior['workflow_inventory'],
            task_bindings={key: prior['task_bindings'][key] for key in receipt['task_bindings']},
            manifest=prior['candidates'][row.name]['manifest'],
            candidates={row.name: prior['candidates'][row.name]})
        if canonical_json_bytes(expected_receipt) != canonical_json_bytes(receipt):
            raise ValueError('persisted publication receipt mismatch')
        confidence = row.confidence_metrics or {}
        expected = dict(selected['block'], design_id=row.id)
        artifacts = selected['artifacts']
        if (canonical_json_bytes(confidence.get('core_protein_scientific')) != canonical_json_bytes(expected)
                or confidence.get('core_protein_candidate_artifacts') != artifacts
                or row.pdb_path != artifacts['structure']['path']
                or row.json_path != artifacts['metrics']['path']
                or row.aligned_error_path != artifacts['pae']['path']
                or row.aligned_error_format != selected['native']['aligned_error']['format']
                or row.aligned_error_key != selected['native']['aligned_error']['matrix_key']):
            raise ValueError('persisted native design binding mismatch')
        # Enrich readback only after the historical compact block and every
        # source byte were verified. Do not rewrite rows or alter replay admission.
        import json
        cf_dialect, _, _ = _cf_boltz2_helpers()
        metric_source = dict(artifact_sha256=artifacts['metrics']['sha256'],
            candidate_id=selected['block']['candidate_id'], document_id=selected['block']['document_id'])
        if selected['native'].get('dialect') == cf_dialect:
            enriched_metrics = cf_boltz2_scalar_records(
                json.loads(selected['snapshots']['metrics']),
                selected['native']['chain_index_map'],
                metric_source,
                selected['native']['provider_revision'],
            )
        else:
            enriched_metrics = scalar_records(
                json.loads(selected['snapshots']['metrics']),
                metric_source,
                selected['native']['provider_revision'],
            )
        selected['block'] = dict(selected['block'], metrics=enriched_metrics)
        # All projections use the no-follow snapshots, not reopened paths.
        return dict(selected, design_id=row.id, publication_root=root, publication_receipt=receipt)


def scalar_records_from_publication(design, job, read):
    """Scalar companion verification with persisted (not rehashed) coordinates."""
    from services.core_protein_result_contract import _persisted_candidate_artifacts
    artifacts = _persisted_candidate_artifacts(job.provenance['core_protein_candidate_publication'], design)
    block = design.confidence_metrics['core_protein_scientific']
    manifest = read(artifacts['manifest'])
    if manifest.get('schema_version') != 1 or manifest.get('schema_name') not in ('structure_producer_candidates', 'sequence_structure_producer_candidates'):
        raise ValueError('foreign scalar manifest')
    entry = read(artifacts['manifest'], index=('candidates', 'producer_output_key'))[design.name]
    native = entry['boltz_native_identity']
    source = dict(candidate_id=entry.get('producer_artifact_id', design.name),
                  document_id=design.name, artifact_sha256=artifacts['metrics']['sha256'])
    base = Path(artifacts['manifest']['path']).parent / 'predictions'
    structure_key = design.name.removeprefix(entry.get('producer_artifact_key', '') + '/')
    cf_dialect, _, _ = _cf_boltz2_helpers()
    is_cf_boltz2 = isinstance(native, dict) and native.get('dialect') == cf_dialect
    allowed_formats = ('pdb', 'mmcif') if is_cf_boltz2 else ('pdb',)
    if (entry['producer_method'] != 'boltz' or entry['source_format'] not in allowed_formats
            or design.source_stage is not None or block['design_id'] != design.id
            or block['candidate_id'] != source['candidate_id'] or block['document_id'] != design.name
            or block['artifacts'] != artifacts
            or artifacts['structure']['sha256'] != entry['producer_artifact_sha256']
            or artifacts['structure']['path'] != str(base / structure_key)
            or artifacts['metrics']['path'] != str(base / native['confidence']['artifact_key'])
            or artifacts['metrics']['sha256'] != native['confidence']['artifact_sha256']):
        raise ValueError('foreign scalar document binding')
    if is_cf_boltz2:
        records = cf_boltz2_scalar_records(
            read(artifacts['metrics']), native['chain_index_map'], source, native['provider_revision'],
        )
    else:
        records = scalar_records(read(artifacts['metrics']), source, native['provider_revision'])
    # The original compact block published only these two scalars.
    for prior in block['metrics']:
        if canonical_json_bytes(prior) not in [canonical_json_bytes(record) for record in records]:
            raise ValueError('changed scalar publication')
    return records


def retained_cp_paths(design, job):
    """Exact historical split-output transport; never scan basenames/other samples."""
    import re
    from paths import get_data_root, resolve_runtime_data_path
    if (job is None or job.id != design.job_id or job.model_id != 'boltz_cp_experimental'
            or revision_for_job(job) == 1 or not job.output_dir or not design.pdb_path):
        return None
    root = Path(job.output_dir)
    root = resolve_runtime_data_path(root) if root.is_absolute() else get_data_root() / root
    structure = Path(design.pdb_path)
    structure = resolve_runtime_data_path(structure) if structure.is_absolute() else get_data_root() / structure
    key = structure.relative_to(root)
    if (len(key.parts) != 5 or key.parts[:2] != ('cif_files', 'predictions')
            or not re.fullmatch(r'predictions_dp\d+_cp0', key.parts[2])):
        return None
    match = re.fullmatch(r'(.+)_model_(\d+)\.cif', key.name)
    if not match or match[1] != key.parts[3]:
        return None
    relative = Path(*key.parts[1:-1])
    return root, dict(structure=key.as_posix(),
        metrics=(Path('json_files') / relative / f'confidence_{structure.stem}.json').as_posix(),
        ledger=f'npz_files/predictions/processed/structures/{match[1]}.npz',
        **{role: (Path('npz_files') / relative / f'{role}_{structure.stem}.npz').as_posix()
           for role in ('pae', 'pde', 'plddt')}), dict(
        producer_method='boltz_cp_experimental', producer_sample=match[1],
        producer_rank=int(match[2]), producer_output_key=key.as_posix(),
        partition=key.parts[2], rank_scope='within_native_input_confidence_order')


def retained_cp_snapshot(design, job, roles=('structure', 'metrics', 'ledger', 'pae', 'plddt')) -> dict[str, Any]:
    from services.boltz_scientific_persistence import _snapshot
    found = retained_cp_paths(design, job)
    if found is None:
        raise ValueError('unsupported_retained_sample_layout')
    root, keys, producer = found
    artifacts, snapshots = {}, {}
    for role in roles:
        artifacts[role], snapshots[role] = _snapshot(root, keys[role])
    return dict(design_id=design.id, root=root, keys=keys, producer=producer,
                artifacts=artifacts, snapshots=snapshots)


def _cp_native_axis(selected):
    """Map the retained processed token order to exact CIF atom identities.

    Only the pinned standard-residue / nonstandard-atom tokenization is used.
    A mismatch leaves the optional metric unavailable, never guesses from B fields.
    """
    import io
    import numpy as np
    from Bio.PDB.MMCIF2Dict import MMCIF2Dict
    from services.scientific_viewer_contract import NativeAxis
    with np.load(io.BytesIO(selected['snapshots']['ledger']), allow_pickle=False) as z:
        chains, residues, atoms, mask = (z[k] for k in ('chains', 'residues', 'atoms', 'mask'))
    cif = MMCIF2Dict(io.StringIO(selected['snapshots']['structure'].decode()))
    def column(key):
        return cif['_atom_site.' + key]
    def clean(v):
        return '' if v in ('.', '?') else v
    def integer(v):
        return int(v) if clean(v) else None
    atom_rows = {}
    for i, name in enumerate(column('label_atom_id')):
        chain = column('auth_asym_id')[i]
        seq = integer(column('auth_seq_id')[i])
        resname = column('label_comp_id')[i]
        identity = (chain, seq, resname, name)
        if identity in atom_rows:
            raise ValueError('ambiguous_written_atom_identity')
        atom_rows[identity] = dict(chain_id=chain, residue_name=resname,
            insertion_code=clean(column('pdbx_PDB_ins_code')[i]),
            selected_model=int(column('pdbx_PDB_model_num')[i]),
            selected_altloc=clean(column('label_alt_id')[i]),
            auth_asym_id=chain, auth_seq_id=seq,
            label_asym_id=column('label_asym_id')[i], label_seq_id=integer(column('label_seq_id')[i]),
            source_entity_id=column('label_entity_id')[i], entity_instance_id=column('label_asym_id')[i],
            label_atom_id=name, auth_atom_id=cif.get('_atom_site.auth_atom_id', column('label_atom_id'))[i],
            element=column('type_symbol')[i])
    tokens, chain_map, seen = [], [], set()
    if mask.dtype.kind != 'b' or mask.shape != (len(chains),):
        raise ValueError('invalid_native_chain_mask')
    for ci, chain in enumerate(chains):
        if not mask[ci]:
            continue
        chain_map.append(dict(native_asym_id=int(chain['asym_id']), source_chain_index=ci,
            output_asym_id=len(chain_map), chain_id=str(chain['name']),
            native_entity_id=int(chain['entity_id']), native_sym_id=int(chain['sym_id'])))
        start, count = int(chain['res_idx']), int(chain['res_num'])
        if start < 0 or count <= 0 or start + count > len(residues):
            raise ValueError('invalid_native_residue_span')
        chain_atom_indexes = []
        for res in residues[start:start + count]:
            ast, anum = int(res['atom_idx']), int(res['atom_num'])
            if ast < 0 or anum <= 0 or ast + anum > len(atoms):
                raise ValueError('invalid_native_atom_span')
            written = []
            for ai in range(ast, ast + anum):
                identity = (str(chain['name']), int(res['res_idx']) + 1, str(res['name']), str(atoms[ai]['name']))
                if identity in seen or identity not in atom_rows:
                    raise ValueError('native_ledger_written_atom_mismatch')
                seen.add(identity)
                chain_atom_indexes.append(ai)
                written.append(atom_rows[identity])
            if bool(res['is_standard']):
                row = {k:v for k,v in written[0].items() if k not in ('label_atom_id','auth_atom_id','element')}
                tokens.append(dict(row, index=len(tokens)))
            else:
                for row in written:
                    tokens.append(dict(row, index=len(tokens)))
        if chain_atom_indexes != list(range(int(chain['atom_idx']), int(chain['atom_idx']) + int(chain['atom_num']))):
            raise ValueError('native_chain_atom_span_mismatch')
    if seen != set(atom_rows):
        raise ValueError('native_ledger_written_atom_coverage_mismatch')
    binding = dict(candidate_id=selected['design_id'], document_id=selected['producer']['producer_output_key'])
    axis = NativeAxis.model_validate(dict(binding,
        source_sha256=selected['artifacts']['structure']['sha256'], residues=tokens)).model_dump()
    return axis, chain_map


def retained_cp_metric(design, job, metric, params=None):
    import io
    import json
    import numpy as np
    from services.scientific_viewer_contract import ScientificViewerMetric, ScientificResidueMetric, ScientificChainMetric
    from services.analysis_registry import unavailable_scientific_identity
    try:
        roles = ('structure', 'ledger') + ({'residue_plddt': ('plddt',),
            'chain_metrics': ('metrics',), 'pae': ('pae',)}[metric])
        selected = retained_cp_snapshot(design, job, roles=roles)
        axis, chain_map = _cp_native_axis(selected)
        n = len(axis['residues'])
        payload = dict(schema_name='core_protein_viewer_metric', schema_version=1, contract_revision=1,
            design_id=design.id, design_name=design.name, metric=metric, status='ok', reason=None,
            document=dict(documentId='primary', candidateId=design.id,
                contentSha256=selected['artifacts']['structure']['sha256'], sourceKind='mmcif'),
            producer_binding={k:axis[k] for k in ('candidate_id','document_id')})
        if metric == 'residue_plddt':
            with np.load(io.BytesIO(selected['snapshots']['plddt']), allow_pickle=False) as z:
                values = z['plddt']
            if values.shape != (n,) or not np.isfinite(values).all() or np.any(values < 0) or np.any(values > 1):
                raise ValueError('invalid_native_confidence_vector')
            return ScientificResidueMetric.model_validate(dict(payload,
                metric='token_plddt' if any('label_atom_id' in r for r in axis['residues']) else 'residue_plddt',
                axis=axis, native_positions=list(range(n)),
                artifact_sha256=selected['artifacts']['plddt']['sha256'], units='fraction', values=values.tolist()))
        if metric == 'chain_metrics':
            confidence = json.loads(selected['snapshots']['metrics'])
            return ScientificChainMetric.model_validate(dict(payload, axis=axis, native_positions=list(range(n)),
                artifact_sha256=selected['artifacts']['metrics']['sha256'], chain_index_map=chain_map,
                chains_ptm=confidence['chains_ptm'], pair_chains_iptm=confidence['pair_chains_iptm'],
                role_assignment=None, role_reason='missing_role_assignment'))
        with np.load(io.BytesIO(selected['snapshots']['pae']), allow_pickle=False) as z:
            matrix = z['pae']
        if matrix.shape != (n, n) or not np.isfinite(matrix).all() or np.any(matrix < 0):
            raise ValueError('invalid_native_pae')
        from services.analysis_registry import normalize_pae_matrix_params
        max_size = normalize_pae_matrix_params(params)['max_size']
        indexes = list(range(0, n, max(1, (n + max_size - 1) // max_size)))
        return ScientificViewerMetric.model_validate(dict(payload,
            artifact_sha256=selected['artifacts']['pae']['sha256'], row_axis=axis, column_axis=axis,
            native_row_positions=list(range(n)), native_column_positions=list(range(n)), native_shape=[n,n],
            sampled_row_indices=indexes, sampled_column_indices=indexes,
            pae_matrix=matrix[np.ix_(indexes, indexes)].tolist(), size=len(indexes)))
    except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError):
        # Retention is not request intent; missing mapping is not "not requested".
        return ScientificViewerMetric.model_validate(unavailable_scientific_identity(
            design, metric, 'retained_native_evidence_unpublished_or_mapping_unavailable'))


async def verified_native_design(design, session, *, structure_only=False):
    return await verified_boltz_design(design, session)


async def scientific_document(design, session):
    # Missing compact materialization is not an invitation to legacy inference.
    if not isinstance(getattr(design, 'confidence_metrics', None), dict) or not design.confidence_metrics.get('core_protein_scientific'):
        return None
    try:
        selected = await verified_boltz_design(design, session)
    except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError):
        return None
    from services.scientific_viewer_contract import ViewerDocument
    return ViewerDocument(documentId='primary', candidateId=design.id,
        contentSha256=selected['artifacts']['structure']['sha256'],
        sourceKind=_structure_source_kind(selected['artifacts']['structure']['path']))


async def compute_persisted_native_metric(design, metric, session, *, selected=None):
    """Project only bytes retained by the independent publication verifier."""
    from io import BytesIO
    import json
    import numpy as np
    from services.scientific_viewer_contract import ScientificResidueMetric, ScientificChainMetric, ScientificViewerMetric
    from services.analysis_registry import unavailable_scientific_identity
    reason = ('missing_producer_residue_axis_ledger' if metric == 'residue_plddt'
              else 'missing_producer_chain_identity_ledger')
    if not isinstance(getattr(design, 'confidence_metrics', None), dict) or not design.confidence_metrics.get('core_protein_scientific'):
        return ScientificViewerMetric.model_validate(unavailable_scientific_identity(design, metric, reason))
    try:
        selected = selected or await verified_boltz_design(design, session)
        if selected['design_id'] != design.id:
            raise ValueError('foreign selected snapshot')
        native = selected['native']
        cf_dialect, map_cf_boltz2_summary_scalars, cf_boltz2_token_plddt_fractions = _cf_boltz2_helpers()
        is_cf_boltz2 = native.get('dialect') == cf_dialect
        source_kind = _structure_source_kind(selected['artifacts']['structure']['path'])
        axis = native['vectors'][0]['axis']
        payload = dict(schema_name='core_protein_viewer_metric', schema_version=1,
            contract_revision=1, design_id=design.id, design_name=design.name,
            metric=metric, status='ok', reason=None,
            document=dict(documentId='primary', candidateId=design.id,
                contentSha256=selected['artifacts']['structure']['sha256'], sourceKind=source_kind),
            producer_binding={k:selected['block'][k] for k in ('candidate_id','document_id')},
            axis=axis, native_positions=[r['index'] for r in axis['residues']])
        if metric == 'residue_plddt':
            if is_cf_boltz2:
                values = cf_boltz2_token_plddt_fractions(
                    source=selected['snapshots']['structure'],
                    is_cif=(source_kind == 'mmcif'),
                    confidences=json.loads(selected['snapshots']['pae']),
                    candidate_id=selected['block']['candidate_id'],
                    document_id=selected['block']['document_id'],
                )
            else:
                with np.load(BytesIO(selected['snapshots']['plddt']), allow_pickle=False) as data:
                    values = data['plddt'].tolist()
            payload.update(artifact_sha256=native['vectors'][0]['artifact_sha256'], units='fraction', values=values)
            payload['metric'] = 'token_plddt' if any('label_atom_id' in r for r in payload['axis']['residues']) else 'residue_plddt'
            result = ScientificResidueMetric.model_validate(payload)
        elif metric == 'chain_metrics':
            raw_metrics = json.loads(selected['snapshots']['metrics'])
            if is_cf_boltz2:
                mapped = map_cf_boltz2_summary_scalars(raw_metrics, native['chain_index_map'])
                chains_ptm = mapped['chains_ptm']
                pair_chains_iptm = mapped['pair_chains_iptm']
                if any(v is None for v in chains_ptm.values()) or any(
                    v is None for row in pair_chains_iptm.values() for v in row.values()
                ):
                    raise ValueError('incomplete_cf_boltz2_chain_metrics')
            else:
                chains_ptm = raw_metrics['chains_ptm']
                pair_chains_iptm = raw_metrics['pair_chains_iptm']
            payload.update(artifact_sha256=native['confidence']['artifact_sha256'],
                chain_index_map=native['chain_index_map'], chains_ptm=chains_ptm,
                pair_chains_iptm=pair_chains_iptm, role_assignment=None,
                role_reason='missing_role_assignment')
            result = ScientificChainMetric.model_validate(payload)
        else:
            raise ValueError('unsupported native metric')
        return result
    except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError):
        return ScientificViewerMetric.model_validate(unavailable_scientific_identity(design, metric, reason))


async def compute_persisted_pae(design, params, session, *, selected=None):
    from services.analysis_subprocess import _compute_pae_matrix
    from services.analysis_registry import unavailable_scientific_identity
    if not isinstance(getattr(design, 'confidence_metrics', None), dict) or not design.confidence_metrics.get('core_protein_scientific'):
        result = unavailable_scientific_identity(design, 'pae', 'missing_producer_native_axis_ledger')
        return result, {'status':'unavailable', 'reason':result['reason']}, None
    try:
        selected = selected or await verified_boltz_design(design, session)
        if selected['design_id'] != design.id:
            raise ValueError('foreign selected snapshot')
        native = selected['native']
        cf_dialect, _, _ = _cf_boltz2_helpers()
        evidence = native['aligned_error']['identity_evidence']
        evidence = {key:evidence[key] for key in ('artifact_sha256', 'matrix_key', 'row_axis', 'column_axis')}
        if (native.get('dialect') == cf_dialect
                and any('label_atom_id' in r for r in evidence['row_axis']['residues'])):
            import json
            import numpy as np
            from services.analysis_registry import normalize_pae_matrix_params
            from services.scientific_viewer_contract import ScientificViewerMetric
            conf_obj = json.loads(selected['snapshots']['pae'])
            matrix = np.asarray(conf_obj[native['aligned_error']['matrix_key']], dtype=float)
            n = len(evidence['row_axis']['residues'])
            if matrix.shape != (n, n) or not np.isfinite(matrix).all() or np.any(matrix < 0):
                raise ValueError('invalid_cf_boltz2_pae')
            max_size = normalize_pae_matrix_params(params)['max_size']
            indexes = list(range(0, n, max(1, (n + max_size - 1) // max_size)))
            source_kind = _structure_source_kind(selected['artifacts']['structure']['path'])
            projected = ScientificViewerMetric.model_validate(dict(
                schema_name='core_protein_viewer_metric', schema_version=1, contract_revision=1,
                design_id=design.id, design_name=design.name, metric='pae', status='ok', reason=None,
                document=dict(documentId='primary', candidateId=design.id,
                    contentSha256=selected['artifacts']['structure']['sha256'], sourceKind=source_kind),
                producer_binding={key:selected['block'][key] for key in ('candidate_id','document_id')},
                artifact_sha256=evidence['artifact_sha256'],
                row_axis=evidence['row_axis'], column_axis=evidence['column_axis'],
                native_row_positions=list(range(n)), native_column_positions=list(range(n)),
                native_shape=[n, n], sampled_row_indices=indexes, sampled_column_indices=indexes,
                pae_matrix=matrix[np.ix_(indexes, indexes)].tolist(), size=len(indexes),
            )).model_dump()
            _revalidate(selected['publication_root'], selected['publication_receipt'])
            return projected, {'status': 'ok', 'native_shape': [n, n]}, None
        # Narrow transport adaptation: paths are verified descriptors, not a
        # mutation of the ORM row or a basename-derived legacy fallback.
        adapted = SimpleNamespace(id=design.id, name=design.name,
            pdb_path=selected['artifacts']['structure']['path'],
            aligned_error_path=selected['artifacts']['pae']['path'],
            aligned_error_format=native['aligned_error']['format'],
            aligned_error_key=native['aligned_error']['matrix_key'])
        result = _compute_pae_matrix(adapted, params, contract_revision=1,
            identity_evidence=evidence, producer_binding={key:selected['block'][key] for key in ('candidate_id','document_id')})
        # The strict loader reopens files. Do not commit a projection if any
        # source, ledger or publication generation changed during that read.
        _revalidate(selected['publication_root'], selected['publication_receipt'])
        return result
    except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError):
        result = unavailable_scientific_identity(design, 'pae', 'invalid_producer_native_evidence')
        return result, {'status':'unavailable', 'reason':result['reason']}, None
