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


class _HydratedJobProxy:
    """Read-only Job proxy exposing hydrated candidate publication without mutating ORM state."""
    __slots__ = ('_job', 'provenance')

    def __init__(self, job, hydrated_pub):
        self._job = job
        prov = dict(job.provenance or {})
        prov['core_protein_candidate_publication'] = hydrated_pub
        self.provenance = prov

    def __getattr__(self, name):
        return getattr(self._job, name)


def _hydrate_boltz_publication(job):
    from services.storage_blobs import hydrate_if_blob_ref, is_blob_ref
    raw = (job.provenance or {}).get('core_protein_candidate_publication')
    if is_blob_ref(raw):
        hydrated = hydrate_if_blob_ref(raw)
        return hydrated, _HydratedJobProxy(job, hydrated)
    return raw, job


def _verify_boltz_job_authority_and_inventory(job, root):
    from paths import resolve_runtime_data_path
    from services.boltz_launch_authority import KEY, MAX_BYTES, digest
    from services.boltz_scientific_persistence import _json, _request_matches_launch, _snapshot
    from services.storage_paths import same_storage_path
    import re

    if not isinstance(job.output_dir, str) or not job.output_dir:
        raise ValueError('missing trusted job result root')
    owned_root = resolve_runtime_data_path(job.output_dir)
    if not same_storage_path(root, owned_root):
        raise ValueError('foreign job result root')
    authority = (job.provenance or {}).get(KEY)
    if not isinstance(authority, dict) or set(authority) != {
        'schema_name', 'schema_version', 'job_id', 'attempt', 'result_root',
        'request_sha256', 'tasks', 'input_files', 'model_id', 'mode',
    }:
        raise ValueError('missing or invalid Boltz launch authority')
    if (authority['schema_name'] != KEY or type(authority['schema_version']) is not int
            or authority['schema_version'] != 1 or type(authority['attempt']) is not int
            or authority['attempt'] != job.retry_count or authority['job_id'] != str(job.id)
            or authority['model_id'] != job.model_id or authority['mode'] != job.mode
            or not same_storage_path(authority['result_root'], root)
            or not _request_matches_launch(job, authority['request_sha256'])):
        raise ValueError('Boltz launch authority job/input binding changed')
    authority_bytes = canonical_json_bytes(authority)
    if len(authority_bytes) > MAX_BYTES:
        raise ValueError('Boltz launch authority exceeds byte bound')
    tasks = authority['tasks']
    if not isinstance(tasks, list) or not tasks or len(tasks) > 10000:
        raise ValueError('invalid launch task inventory')
    expected_tasks = {}
    for task in tasks:
        if (not isinstance(task, dict) or set(task) != {'namespace', 'owner', 'metadata', 'input_sha256'}
                or not isinstance(task['namespace'], str)
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', task['namespace'])
                or task['namespace'] in expected_tasks):
            raise ValueError('invalid or duplicate launch task identity')
        expected_tasks[task['namespace']] = task
    workflow_artifact, workflow_bytes = _snapshot(root, 'scientific/boltz_workflow_inventory.json')
    if len(workflow_bytes) > MAX_BYTES:
        raise ValueError('workflow task inventory exceeds byte bound')
    workflow = _json(workflow_bytes)
    expected_workflow = dict(
        schema_name='boltz_workflow_inventory', schema_version=1,
        job_id=authority['job_id'], attempt=authority['attempt'], result_root=authority['result_root'],
        launch_sha256=digest(authority_bytes), tasks=tasks,
    )
    if canonical_json_bytes(workflow) != canonical_json_bytes(expected_workflow):
        raise ValueError('independent workflow task inventory does not match launch authority')
    return authority, authority_bytes, expected_tasks, workflow_artifact


def _verify_boltz_task_manifest(root, authority, authority_bytes, expected_tasks, manifest_key):
    import base64
    import json
    from pathlib import PurePosixPath
    from services import aligned_error_utils
    from lib.boltz_native_identity import COLABFOLD_CUDA_BOLTZ2_DIALECT
    from write_sequence_producer_manifest import _SEQUENCE_FIELDS, _load_metadata
    from services.boltz_launch_authority import MAX_BYTES, digest
    from services.boltz_scientific_persistence import _json, _snapshot

    if (len(manifest_key.parts) != 4 or manifest_key.parts[:2] != ('scientific', 'boltz')
            or manifest_key.name != 'producer_candidates.json' or manifest_key.parts[2] not in expected_tasks):
        raise ValueError('foreign selected producer manifest')
    ns = manifest_key.parts[2]
    expected_task = expected_tasks[ns]
    binding_artifact, binding_bytes = _snapshot(root, (manifest_key.parent / 'boltz_task_binding.json').as_posix())
    expected_binding = dict(
        schema_name='boltz_task_binding', schema_version=1,
        job_id=authority['job_id'], attempt=authority['attempt'], result_root=authority['result_root'],
        launch_sha256=digest(authority_bytes), task=expected_task,
    )
    if len(binding_bytes) > MAX_BYTES or canonical_json_bytes(_json(binding_bytes)) != canonical_json_bytes(expected_binding):
        raise ValueError('Boltz producer task attempt binding differs from launch authority')
    manifest_artifact, content = _snapshot(root, manifest_key.as_posix())
    manifest = _json(content)
    if not isinstance(manifest, dict) or set(manifest) != {'schema_name', 'schema_version', 'candidates'}:
        raise ValueError('producer manifest requires exact fields')
    sequence = manifest['schema_name'] == 'sequence_structure_producer_candidates'
    if (manifest['schema_name'] not in {'sequence_structure_producer_candidates', 'structure_producer_candidates'}
            or type(manifest['schema_version']) is not int or manifest['schema_version'] != 1):
        raise ValueError('unsupported producer manifest schema')
    entries = manifest['candidates']
    if not isinstance(entries, list) or not entries:
        raise ValueError('missing Boltz producer candidate inventory')
    base = manifest_key.parent / 'predictions'
    entries_by_doc = {}
    for entry in entries:
        fields = {
            'producer_method', 'producer_sample', 'producer_rank', 'producer_output_key',
            'producer_artifact_sha256', 'source_format', 'protein_science_contract_revision', 'boltz_native_identity',
        }
        if sequence:
            fields |= _SEQUENCE_FIELDS
        if not isinstance(entry, dict) or set(entry) != fields:
            raise ValueError('producer candidate requires exact fields')
        claimed_preview = entry.get('boltz_native_identity')
        is_cf_boltz2 = isinstance(claimed_preview, dict) and claimed_preview.get('dialect') == COLABFOLD_CUDA_BOLTZ2_DIALECT
        allowed_formats = ('pdb', 'mmcif') if is_cf_boltz2 else ('pdb',)
        if (entry['producer_method'] != 'boltz' or entry['source_format'] not in allowed_formats
                or type(entry['protein_science_contract_revision']) is not int
                or entry['protein_science_contract_revision'] != 1):
            raise ValueError('unsupported native Boltz producer candidate')
        rank = entry['producer_rank']
        if rank is not None and (type(rank) is not int or rank < 0):
            raise ValueError('invalid producer rank')
        document = entry['producer_output_key']
        candidate = document
        structure_key = document
        if sequence:
            metadata = {k: entry[k] for k in _SEQUENCE_FIELDS}
            if (expected_task['owner'] not in ('BoltzFromSequenceTask', 'BoltzFromSequenceWithMSATask')
                    or canonical_json_bytes({k: v for k, v in metadata.items() if k != 'producer_rank'})
                    != canonical_json_bytes({k: v for k, v in expected_task['metadata'].items() if k != 'producer_rank'})):
                raise ValueError('producer input identity differs from launch task')
            _load_metadata(base64.b64encode(json.dumps(metadata).encode()).decode())
            candidate = entry['producer_artifact_id']
            prefix = entry['producer_artifact_key'] + '/'
            if not isinstance(document, str) or not document.startswith(prefix):
                raise ValueError('foreign producer document key')
            structure_key = document[len(prefix):]
        elif expected_task['owner'] != 'BoltzFromComplex' or entry['producer_sample'] != expected_task['namespace']:
            raise ValueError('complex producer sample differs from launch task')
        if not isinstance(document, str) or not document or document in entries_by_doc:
            raise ValueError('duplicate or invalid producer document')
        if not isinstance(structure_key, str) or PurePosixPath(structure_key).name != structure_key:
            raise ValueError('invalid producer structure key')
        entries_by_doc[document] = (entry, candidate, structure_key, is_cf_boltz2)
    return ns, binding_artifact, manifest_artifact, base, entries_by_doc


def _verify_boltz_lightweight_row(
    job,
    row,
    root,
    *,
    prior,
    authority_bundle,
    task_cache,
    structure_only=True,
    required_roles=None,
    need_structure_bytes=True,
):
    """Verify Boltz launch/task/manifest/receipt/DB/structure custody without reading .npz tensors."""
    from pathlib import PurePosixPath
    from services.boltz_scientific_persistence import _snapshot
    from services.core_protein_scientific_contract import verified_regular_artifact
    from services.storage_paths import same_storage_path

    authority, authority_bytes, expected_tasks, workflow_artifact = authority_bundle
    if not isinstance(prior, dict) or prior.get('workflow_inventory') != workflow_artifact:
        raise ValueError('persisted publication receipt mismatch')
    cand_prior = prior['candidates'][row.name]
    manifest_key = Path(cand_prior['manifest']['path']).relative_to(root)
    cache_key = manifest_key.as_posix()
    cached_task = task_cache.get(cache_key)
    if cached_task is None:
        cached_task = _verify_boltz_task_manifest(root, authority, authority_bytes, expected_tasks, manifest_key)
        task_cache[cache_key] = cached_task
    ns, binding_artifact, manifest_artifact, base, entries_by_doc = cached_task
    if ((prior.get('task_bindings') or {}).get(ns) != binding_artifact
            or cand_prior.get('manifest') != manifest_artifact):
        raise ValueError('persisted publication receipt mismatch')
    if row.name not in entries_by_doc:
        raise ValueError('missing selected producer document')
    entry, candidate, structure_key, is_cf_boltz2 = entries_by_doc[row.name]
    claimed = entry['boltz_native_identity']
    if need_structure_bytes:
        structure, source = _snapshot(root, (base / structure_key).as_posix())
        if structure['sha256'] != entry['producer_artifact_sha256']:
            raise ValueError('producer structure hash mismatch')
    else:
        structure, _size = verified_regular_artifact(
            root, (base / structure_key).as_posix(), entry['producer_artifact_sha256'],
        )
        source = None
    if is_cf_boltz2:
        vectors = claimed.get('vectors')
        if not isinstance(vectors, list) or len(vectors) != 1 or not isinstance(vectors[0], dict):
            raise ValueError('invalid colabfold-cuda Boltz-2 vectors descriptor')
        if (vectors[0].get('artifact_key') != claimed['aligned_error'].get('artifact_key')
                or vectors[0].get('artifact_sha256') != claimed['aligned_error'].get('artifact_sha256')):
            raise ValueError('colabfold-cuda Boltz-2 vector artifact disagrees with confidences artifact')
        role_descriptors = {'pae': claimed['aligned_error'], 'metrics': claimed['confidence']}
    else:
        role_descriptors = {
            'ledger': claimed['processed_structure'],
            'pae': claimed['aligned_error'],
            'plddt': claimed['vectors'][0],
            'metrics': claimed['confidence'],
        }
    expected_artifacts = {'structure': structure, 'manifest': manifest_artifact}
    for role, descriptor in role_descriptors.items():
        key = descriptor['artifact_key']
        if not isinstance(key, str) or PurePosixPath(key).name != key:
            raise ValueError('invalid native artifact key')
        expected_artifacts[role] = {
            'path': str(root / base / key),
            'sha256': descriptor['artifact_sha256'],
        }
    if cand_prior != expected_artifacts:
        raise ValueError('persisted publication receipt mismatch')
    confidence = row.confidence_metrics or {}
    persisted_block = confidence.get('core_protein_scientific')
    if (not isinstance(persisted_block, dict)
            or persisted_block.get('schema_name') != 'boltz_scientific_design'
            or persisted_block.get('schema_version') != 1
            or persisted_block.get('design_id') != row.id
            or persisted_block.get('candidate_id') != candidate
            or persisted_block.get('document_id') != row.name
            or persisted_block.get('producer') != {
                k: entry[k] for k in ('producer_method', 'producer_sample', 'producer_rank', 'producer_output_key')
            }
            or persisted_block.get('artifacts') != expected_artifacts
            or confidence.get('core_protein_candidate_artifacts') != expected_artifacts
            or not same_storage_path(row.pdb_path, expected_artifacts['structure']['path'])
            or not same_storage_path(row.json_path, expected_artifacts['metrics']['path'])
            or not same_storage_path(row.aligned_error_path, expected_artifacts['pae']['path'])
            or row.aligned_error_format != claimed['aligned_error']['format']
            or row.aligned_error_key != claimed['aligned_error']['matrix_key']):
        raise ValueError('persisted native design binding mismatch')
    if not structure_only and required_roles is not None:
        for role in required_roles:
            if role in role_descriptors:
                descriptor = role_descriptors[role]
                verified_regular_artifact(
                    root, (base / descriptor['artifact_key']).as_posix(), descriptor['artifact_sha256'],
                )
    block = {k: v for k, v in persisted_block.items() if k != 'design_id'}
    snapshots = {'structure': source} if source is not None else {}
    return dict(
        design_id=row.id,
        publication_root=root,
        artifacts=expected_artifacts,
        block=block,
        snapshots=snapshots,
    )


async def verified_boltz_design(design, session, *, job=None) -> dict[str, Any]:
    """Return freshly verified native identity; no UUID allocation or DB writes.

    Verify selected bytes against launch/workflow authority and the committed
    receipt. Cohort admission is deliberately not repeated for a selected view.
    """
    from paths import resolve_runtime_data_path
    with session.no_autoflush:
        if job is None or str(getattr(job, 'id', None)) != str(design.job_id):
            job = await session.scalar(select(Job).where(Job.id == design.job_id))
        if job is None or revision_for_job(job) != 1 or job.model_id not in ('boltz', 'boltz2'):
            raise ValueError('missing_producer_native_axis_ledger')
        if not isinstance(job.output_dir, str) or not job.output_dir:
            raise ValueError('missing_producer_publication_root')
        root = resolve_runtime_data_path(job.output_dir)
        row = await session.scalar(select(Design).where(
            Design.id == design.id, Design.job_id == job.id, Design.source_stage.is_(None)))
        if row is None:
            raise ValueError('foreign selected design')
        prior, job_for_verify = _hydrate_boltz_publication(job)
        prepared, receipt = _verified_publication(job_for_verify, root, document=row.name)
        selected = prepared[row.name]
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
        from services.storage_paths import same_storage_path
        if (canonical_json_bytes(confidence.get('core_protein_scientific')) != canonical_json_bytes(expected)
                or confidence.get('core_protein_candidate_artifacts') != artifacts
                or not same_storage_path(row.pdb_path, artifacts['structure']['path'])
                or not same_storage_path(row.json_path, artifacts['metrics']['path'])
                or not same_storage_path(row.aligned_error_path, artifacts['pae']['path'])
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
    from services.core_protein_scientific_contract import hydrate_candidate_publication
    artifacts = _persisted_candidate_artifacts(hydrate_candidate_publication(job, cache_key_obj=read), design)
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
    root = resolve_runtime_data_path(job.output_dir)
    structure = resolve_runtime_data_path(design.pdb_path)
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


async def verified_native_design(
    design,
    session,
    *,
    structure_only=False,
    required_roles=None,
    parse_native=True,
    verify_only=False,
    job=None,
):
    if not structure_only and parse_native:
        return await verified_boltz_design(design, session, job=job)
    from paths import resolve_runtime_data_path
    with session.no_autoflush:
        if job is None or str(getattr(job, 'id', None)) != str(design.job_id):
            job = await session.scalar(select(Job).where(Job.id == design.job_id))
        if job is None or revision_for_job(job) != 1 or job.model_id not in ('boltz', 'boltz2'):
            raise ValueError('missing_producer_native_axis_ledger')
        if not isinstance(job.output_dir, str) or not job.output_dir:
            raise ValueError('missing_producer_publication_root')
        root = resolve_runtime_data_path(job.output_dir)
        row = await session.scalar(select(Design).where(
            Design.id == design.id, Design.job_id == job.id, Design.source_stage.is_(None)))
        if row is None:
            raise ValueError('foreign selected design')
        prior, _ = _hydrate_boltz_publication(job)
        authority_bundle = _verify_boltz_job_authority_and_inventory(job, root)
        return _verify_boltz_lightweight_row(
            job,
            row,
            root,
            prior=prior,
            authority_bundle=authority_bundle,
            task_cache={},
            structure_only=structure_only,
            required_roles=required_roles,
            need_structure_bytes=structure_only,
        )


def _batch_documents_sync(job, rows_by_id, designs, root):
    from services.scientific_viewer_contract import ViewerDocument
    prior, _ = _hydrate_boltz_publication(job)
    authority_bundle = _verify_boltz_job_authority_and_inventory(job, root)
    task_cache = {}
    documents = {}
    for design in designs:
        row = rows_by_id.get(design.id)
        if row is None:
            continue
        if (not isinstance(getattr(row, 'confidence_metrics', None), dict)
                or not row.confidence_metrics.get('core_protein_scientific')):
            continue
        try:
            selected = _verify_boltz_lightweight_row(
                job,
                row,
                root,
                prior=prior,
                authority_bundle=authority_bundle,
                task_cache=task_cache,
                structure_only=True,
                need_structure_bytes=False,
            )
            documents[design.id] = ViewerDocument(
                documentId='primary',
                candidateId=design.id,
                contentSha256=selected['artifacts']['structure']['sha256'],
                sourceKind=_structure_source_kind(selected['artifacts']['structure']['path']),
            )
        except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError):
            continue
    return documents


async def scientific_documents(designs, session, *, job=None):
    """Resolve Boltz spatial documents for one Job with one batched verification pass and 0 .npz reads."""
    from paths import resolve_runtime_data_path
    from starlette.concurrency import run_in_threadpool
    if not designs:
        return {}
    eligible = [
        d for d in designs
        if isinstance(getattr(d, 'confidence_metrics', None), dict)
        and d.confidence_metrics.get('core_protein_scientific')
    ]
    if not eligible:
        return {}
    try:
        job_id = eligible[0].job_id
        with session.no_autoflush:
            if job is None or str(getattr(job, 'id', None)) != str(job_id):
                job = await session.scalar(select(Job).where(Job.id == job_id))
            if job is None or revision_for_job(job) != 1 or job.model_id not in ('boltz', 'boltz2'):
                return {}
            if not isinstance(job.output_dir, str) or not job.output_dir:
                return {}
            ids = [d.id for d in eligible]
            rows = (await session.execute(
                select(Design).where(Design.id.in_(ids), Design.job_id == job.id, Design.source_stage.is_(None))
            )).scalars().all()
            rows_by_id = {row.id: row for row in rows}
            root = resolve_runtime_data_path(job.output_dir)
        return await run_in_threadpool(_batch_documents_sync, job, rows_by_id, eligible, root)
    except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError):
        return {}


async def scientific_document(design, session, *, job=None):
    # Missing compact materialization is not an invitation to legacy inference.
    if not isinstance(getattr(design, 'confidence_metrics', None), dict) or not design.confidence_metrics.get('core_protein_scientific'):
        return None
    return (await scientific_documents([design], session, job=job)).get(design.id)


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
