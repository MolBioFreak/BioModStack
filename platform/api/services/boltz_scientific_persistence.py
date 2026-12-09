"""Private marked Boltz adapter: verified native snapshots -> compact Design data.

Producer candidate/document IDs are never rewritten to database IDs. No general
canonical-record setter is exposed; records can only follow native verification.
"""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import uuid

from services.core_protein_result_contract import (
    CandidateIntegrityError, validate_candidate_accounting, validate_persisted_publication,
)
from services.core_protein_scientific_contract import validate_metric
from services.canonical_json import canonical_json_bytes


def _snapshot(root, key):
    """Open every component relative to an owned directory, refusing symlinks."""
    if not isinstance(key, str) or not key or '\\' in key:
        raise ValueError('invalid publication artifact key')
    parts = PurePosixPath(key)
    if parts.is_absolute() or parts.as_posix() != key or any(p in ('.', '..') for p in parts.parts):
        raise ValueError('noncanonical publication artifact key')
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in parts.parts[:-1]:
            next_fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        data_fd = os.open(parts.parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(data_fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError('publication artifact is not regular')
            content = stream.read()
        if not content:
            raise ValueError('empty publication artifact')
        return {'path': str(root / key), 'sha256': hashlib.sha256(content).hexdigest()}, content
    finally:
        os.close(fd)


def _json(content):
    from write_sequence_producer_manifest import _reject_duplicate_keys, _reject_json_constant
    return json.loads(content, object_pairs_hook=_reject_duplicate_keys, parse_constant=_reject_json_constant)


def _local_retained_gpu_index(job, params):
    """Return the retained local scheduler GPU index if still bound to this Job."""
    from services.execution_ownership import (
        EXECUTION_ATTEMPTS_PARAM,
        EXECUTION_ATTEMPT_SCHEMA,
        VALID_LANES,
        deterministic_unit_name,
    )

    assigned = getattr(job, 'assigned_gpu', None)
    if assigned is not None:
        return assigned if type(assigned) is int and assigned >= 0 else None
    job_id = str(getattr(job, 'id', ''))
    receipts = params.get('resource_usage_receipts')
    if isinstance(receipts, list):
        for entry in reversed(receipts):
            if not isinstance(entry, dict) or entry.get('job_id') != job_id:
                continue
            dispatch = entry.get('dispatch')
            if isinstance(dispatch, dict):
                gpu = dispatch.get('gpu_index')
                if type(gpu) is int and gpu >= 0:
                    return gpu
    for key in ('_global_dispatch_authority', '_global_resource_admission'):
        record = params.get(key)
        if isinstance(record, dict) and record.get('canonical_job_id') == job_id:
            gpu = record.get('gpu_index')
            if type(gpu) is int and gpu >= 0:
                return gpu
    attempts = params.get(EXECUTION_ATTEMPTS_PARAM)
    if isinstance(attempts, list) and attempts:
        latest = attempts[-1]
        if isinstance(latest, dict) and 'assigned_gpu' in latest and latest['assigned_gpu'] is not None:
            gpu = latest['assigned_gpu']
            lane = latest.get('lane')
            attempt = latest.get('attempt')
            unit = latest.get('unit')
            invocation_id = latest.get('invocation_id')
            run_id = getattr(job, 'nextflow_run_id', None)
            if (
                type(gpu) is int and gpu >= 0
                and latest.get('schema') == EXECUTION_ATTEMPT_SCHEMA
                and latest.get('state') in {'started', 'completed'}
                and lane in VALID_LANES
                and type(attempt) is int and attempt >= 1
                and bool(job_id.strip())
                and isinstance(unit, str)
                and unit == deterministic_unit_name(lane, job_id, attempt)
                and isinstance(invocation_id, str) and bool(invocation_id.strip())
                and isinstance(run_id, str) and run_id == unit
            ):
                return gpu
            return None
    pinned = getattr(job, 'pinned_gpu', None)
    if type(pinned) is int and pinned >= 0:
        return pinned
    return None


def _request_matches_launch(job, expected):
    from services.boltz_launch_authority import request_digest
    from services.execution_ownership import (
        SCHEDULER_GPU_ASSIGNMENT_PARAM, attach_scheduler_gpu_assignment,
    )

    params = job.params or {}
    if request_digest(params) == expected:
        return True
    if SCHEDULER_GPU_ASSIGNMENT_PARAM in params:
        return False
    # Terminal cleanup releases the scheduler's temporary GPU assignment before
    # remote collection or local post-completion readback. Reconstruct only that
    # exact owner transform from retained assignment state, and still compare
    # the entire sealed request. Never rewrite authority, drop scientific fields,
    # or restore Job.params.
    provenance = job.provenance or {}
    assignment = provenance.get('remote_execution_assignment') or {}
    receipt = provenance.get('remote_execution_receipt') or {}
    target = getattr(job, 'execution_target_id', None)
    attempt = getattr(job, 'remote_attempt_id', None)
    if not target and not attempt:
        if assignment or receipt:
            return False
        local_gpu = _local_retained_gpu_index(job, params)
        if local_gpu is None:
            return False
        return request_digest(attach_scheduler_gpu_assignment(params, local_gpu)) == expected
    gpu = assignment.get('gpu_index')
    if (not target or not attempt
        or assignment.get('execution_target_id') != target
        or receipt.get('execution_target_id') != target
        or receipt.get('attempt_id') != attempt
        or type(gpu) is not int or gpu < 0):
        return False
    return request_digest(attach_scheduler_gpu_assignment(params, gpu)) == expected


def _verified_publication(job, root, *, document=None):
    # A selected read retains the launch/task/manifest boundary but does not open
    # unrelated candidate payloads. Full publication admission uses document=None.
    """Read-only exact-byte verification shared by ingestion and consumers.

    This allocates no database identities and never promotes persisted claims.
    """
    # Same scripts-only shared verifier used by the publisher; imported lazily to
    # preserve the API's legacy import path and behavior.
    from services import aligned_error_utils  # registers the shared scripts root
    from paths import get_data_root, resolve_runtime_data_path
    from lib.boltz_native_identity import (
        COLABFOLD_CUDA_BOLTZ2_DIALECT,
        map_cf_boltz2_summary_scalars,
        verify_boltz_native_identity,
        verify_cf_boltz2_native_identity,
    )
    from write_sequence_producer_manifest import _SEQUENCE_FIELDS, _load_metadata
    import base64

    if not isinstance(job.output_dir, str) or not job.output_dir:
        raise ValueError('missing trusted job result root')
    owned_root = Path(job.output_dir)
    owned_root = resolve_runtime_data_path(owned_root) if owned_root.is_absolute() else get_data_root() / owned_root
    if root != owned_root:
        raise ValueError('foreign job result root')
    from services.boltz_launch_authority import KEY, digest, MAX_BYTES
    authority = (job.provenance or {}).get(KEY)
    if not isinstance(authority, dict) or set(authority) != {
        'schema_name', 'schema_version', 'job_id', 'attempt', 'result_root',
        'request_sha256', 'tasks', 'input_files', 'model_id', 'mode'}:
        raise ValueError('missing or invalid Boltz launch authority')
    if (authority['schema_name'] != KEY or type(authority['schema_version']) is not int
        or authority['schema_version'] != 1 or type(authority['attempt']) is not int
        or authority['attempt'] != job.retry_count or authority['job_id'] != str(job.id)
        or authority['model_id'] != job.model_id or authority['mode'] != job.mode
        or authority['result_root'] != str(root)
        or not _request_matches_launch(job, authority['request_sha256'])):
        raise ValueError('Boltz launch authority job/input binding changed')
    authority_bytes = canonical_json_bytes(authority)
    if len(authority_bytes) > MAX_BYTES:
        raise ValueError('Boltz launch authority exceeds byte bound')
    tasks = authority['tasks']
    if not isinstance(tasks, list) or not tasks or len(tasks) > 10000:
        raise ValueError('invalid launch task inventory')
    expected_tasks = {}
    import re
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
    expected_workflow = dict(schema_name='boltz_workflow_inventory', schema_version=1,
        job_id=authority['job_id'], attempt=authority['attempt'], result_root=authority['result_root'],
        launch_sha256=digest(authority_bytes), tasks=tasks)
    if canonical_json_bytes(workflow) != canonical_json_bytes(expected_workflow):
        raise ValueError('independent workflow task inventory does not match launch authority')
    selected_document = document
    prepared = {}
    # Discovery locates producer manifests only. Candidate inventory/IDs and all
    # artifacts come exclusively from their exact declarations, never file scans.
    if selected_document is None:
        manifests = sorted((root / 'scientific/boltz').glob('*/producer_candidates.json'))
    else:
        retained = (job.provenance or {}).get('core_protein_candidate_publication', {})
        manifest_key = Path(retained['candidates'][selected_document]['manifest']['path']).relative_to(root)
        if (len(manifest_key.parts) != 4 or manifest_key.parts[:2] != ('scientific', 'boltz')
                or manifest_key.name != 'producer_candidates.json' or manifest_key.parts[2] not in expected_tasks):
            raise ValueError('foreign selected producer manifest')
        manifests = [root / manifest_key]
    if not manifests:
        raise ValueError('missing Boltz producer candidate declaration')
    if selected_document is None and {p.parent.name for p in manifests} != set(expected_tasks):
        raise ValueError('expected and observed Boltz task membership differ')
    if selected_document is None:
        directories = list((root / 'scientific/boltz').iterdir())
        if {p.name for p in directories} != set(expected_tasks):
            raise ValueError('extra or foreign Boltz task directory')
    task_bindings = {}
    for manifest_path in manifests:
        expected_task = expected_tasks[manifest_path.parent.name]
        binding_artifact, binding_bytes = _snapshot(root,
            (manifest_path.parent.relative_to(root) / 'boltz_task_binding.json').as_posix())
        expected_binding = dict(schema_name='boltz_task_binding', schema_version=1,
            job_id=authority['job_id'], attempt=authority['attempt'], result_root=authority['result_root'],
            launch_sha256=digest(authority_bytes), task=expected_task)
        if len(binding_bytes) > MAX_BYTES or canonical_json_bytes(_json(binding_bytes)) != canonical_json_bytes(expected_binding):
            raise ValueError('Boltz producer task attempt binding differs from launch authority')
        task_bindings[manifest_path.parent.name] = binding_artifact
        selector = manifest_path.relative_to(root).as_posix()
        manifest_artifact, content = _snapshot(root, selector)
        manifest = _json(content)
        if not isinstance(manifest, dict) or set(manifest) != {'schema_name', 'schema_version', 'candidates'}:
            raise ValueError('producer manifest requires exact fields')
        sequence = manifest['schema_name'] == 'sequence_structure_producer_candidates'
        if manifest['schema_name'] not in {'sequence_structure_producer_candidates', 'structure_producer_candidates'} or type(manifest['schema_version']) is not int or manifest['schema_version'] != 1:
            raise ValueError('unsupported producer manifest schema')
        entries = manifest['candidates']
        if not isinstance(entries, list) or not entries:
            raise ValueError('missing Boltz producer candidate inventory')
        base = manifest_path.parent.relative_to(root) / 'predictions'
        seen_documents = set()
        for entry in entries:
            fields = {'producer_method', 'producer_sample', 'producer_rank', 'producer_output_key',
                'producer_artifact_sha256', 'source_format', 'protein_science_contract_revision', 'boltz_native_identity'}
            if sequence:
                fields |= _SEQUENCE_FIELDS
            if not isinstance(entry, dict) or set(entry) != fields:
                raise ValueError('producer candidate requires exact fields')
            claimed_preview = entry.get('boltz_native_identity')
            is_cf_boltz2 = isinstance(claimed_preview, dict) and claimed_preview.get('dialect') == COLABFOLD_CUDA_BOLTZ2_DIALECT
            allowed_formats = ('pdb', 'mmcif') if is_cf_boltz2 else ('pdb',)
            if entry['producer_method'] != 'boltz' or entry['source_format'] not in allowed_formats or type(entry['protein_science_contract_revision']) is not int or entry['protein_science_contract_revision'] != 1:
                raise ValueError('unsupported native Boltz producer candidate')
            rank = entry['producer_rank']
            if rank is not None and (type(rank) is not int or rank < 0):
                raise ValueError('invalid producer rank')
            document = entry['producer_output_key']
            candidate = document
            structure_key = document
            if sequence:
                metadata = {k:entry[k] for k in _SEQUENCE_FIELDS}
                if (expected_task['owner'] not in ('BoltzFromSequenceTask', 'BoltzFromSequenceWithMSATask')
                    or canonical_json_bytes({k:v for k,v in metadata.items() if k != 'producer_rank'})
                    != canonical_json_bytes({k:v for k,v in expected_task['metadata'].items() if k != 'producer_rank'})):
                    raise ValueError('producer input identity differs from launch task')
                _load_metadata(base64.b64encode(json.dumps(metadata).encode()).decode())
                candidate = entry['producer_artifact_id']
                prefix = entry['producer_artifact_key'] + '/'
                if not isinstance(document, str) or not document.startswith(prefix):
                    raise ValueError('foreign producer document key')
                structure_key = document[len(prefix):]
            elif expected_task['owner'] != 'BoltzFromComplex' or entry['producer_sample'] != expected_task['namespace']:
                raise ValueError('complex producer sample differs from launch task')
            if not isinstance(document, str) or not document or document in seen_documents or document in prepared:
                raise ValueError('duplicate or invalid producer document')
            seen_documents.add(document)
            if selected_document is not None and document != selected_document:
                continue
            # Native transport flattens artifacts; no basename fallback for claims.
            if not isinstance(structure_key, str) or PurePosixPath(structure_key).name != structure_key:
                raise ValueError('invalid producer structure key')
            structure, source = _snapshot(root, (base / structure_key).as_posix())
            if structure['sha256'] != entry['producer_artifact_sha256']:
                raise ValueError('producer structure hash mismatch')
            claimed = entry['boltz_native_identity']
            artifacts = {'structure':structure, 'manifest':manifest_artifact}
            snapshots = {'structure': source}
            if is_cf_boltz2:
                vectors = claimed.get('vectors')
                if not isinstance(vectors, list) or len(vectors) != 1 or not isinstance(vectors[0], dict):
                    raise ValueError('invalid colabfold-cuda Boltz-2 vectors descriptor')
                if (vectors[0].get('artifact_key') != claimed['aligned_error'].get('artifact_key')
                        or vectors[0].get('artifact_sha256') != claimed['aligned_error'].get('artifact_sha256')):
                    raise ValueError('colabfold-cuda Boltz-2 vector artifact disagrees with confidences artifact')
                descriptors = {'pae': claimed['aligned_error'], 'metrics': claimed['confidence']}
                for role, descriptor in descriptors.items():
                    key = descriptor['artifact_key']
                    if not isinstance(key, str) or PurePosixPath(key).name != key:
                        raise ValueError('invalid native artifact key')
                    artifact, data = _snapshot(root, (base / key).as_posix())
                    if artifact['sha256'] != descriptor['artifact_sha256']:
                        raise ValueError('native artifact hash mismatch')
                    artifacts[role], snapshots[role] = artifact, data
                native = verify_cf_boltz2_native_identity(
                    claimed=claimed, source=source, structure_name=structure_key,
                    confidences_bytes=snapshots['pae'], summary_bytes=snapshots['metrics'],
                    candidate_id=candidate, document_id=document,
                )
                confidence = map_cf_boltz2_summary_scalars(_json(snapshots['metrics']), native['chain_index_map'])
                trusted_source = {'artifact_sha256':artifacts['metrics']['sha256'], 'candidate_id':candidate, 'document_id':document}
                records = []
                for key, unit, scope in [('ptm', 'dimensionless', 'overall'), ('complex_plddt', 'fraction', 'complex')]:
                    value = confidence[key]
                    if type(value) not in (int, float) or not 0 <= value <= 1:
                        raise ValueError('native scalar outside supported domain')
                    records.append(validate_metric(dict(metric_key=key, state='ok', value=value, reason_code=None,
                        unit=unit, direction='higher_is_better', scope=scope, producer_version=native['provider_revision'],
                        derivation_version='colabfold-cuda-boltz2-scalar-v1', source=trusted_source), expected_source=trusted_source))
                block = dict(schema_name='boltz_scientific_design', schema_version=1,
                    candidate_id=candidate, document_id=document,
                    producer={k:entry[k] for k in ('producer_method','producer_sample','producer_rank','producer_output_key')},
                    artifacts=artifacts, metrics=records,
                    identity={'dialect': COLABFOLD_CUDA_BOLTZ2_DIALECT,
                        'provider_revision':native['provider_revision'], 'source_axis':native['source_axis'],
                        'chain_key_namespace':native['confidence']['chain_key_namespace'],
                        'matrix_key':native['aligned_error']['matrix_key'],
                        'vector_key':native['vectors'][0]['vector_key'], 'vector_unit':'fraction'})
            else:
                descriptors = {'ledger':claimed['processed_structure'], 'pae':claimed['aligned_error'],
                               'plddt':claimed['vectors'][0], 'metrics':claimed['confidence']}
                for role, descriptor in descriptors.items():
                    key = descriptor['artifact_key']
                    if not isinstance(key, str) or PurePosixPath(key).name != key:
                        raise ValueError('invalid native artifact key')
                    artifact, data = _snapshot(root, (base / key).as_posix())
                    if artifact['sha256'] != descriptor['artifact_sha256']:
                        raise ValueError('native artifact hash mismatch')
                    artifacts[role], snapshots[role] = artifact, data
                native = verify_boltz_native_identity(claimed=claimed, source=source, structure_name=structure_key,
                    ledger_bytes=snapshots['ledger'], pae_bytes=snapshots['pae'], plddt_bytes=snapshots['plddt'],
                    confidence_bytes=snapshots['metrics'], candidate_id=candidate, document_id=document)
                confidence = _json(snapshots['metrics'])
                trusted_source = {'artifact_sha256':artifacts['metrics']['sha256'], 'candidate_id':candidate, 'document_id':document}
                records = []
                for key, unit, scope in [('ptm', 'dimensionless', 'overall'), ('complex_plddt', 'fraction', 'complex')]:
                    value = confidence[key]
                    if type(value) not in (int, float) or not 0 <= value <= 1:
                        raise ValueError('native scalar outside supported domain')
                    records.append(validate_metric(dict(metric_key=key, state='ok', value=value, reason_code=None,
                        unit=unit, direction='higher_is_better', scope=scope, producer_version=native['provider_revision'],
                        derivation_version='boltz-native-scalar-v1', source=trusted_source), expected_source=trusted_source))
                block = dict(schema_name='boltz_scientific_design', schema_version=1,
                    candidate_id=candidate, document_id=document,
                    producer={k:entry[k] for k in ('producer_method','producer_sample','producer_rank','producer_output_key')},
                    artifacts=artifacts, metrics=records,
                    identity={'provider_revision':native['provider_revision'], 'source_axis':native['source_axis'],
                        'chain_key_namespace':native['confidence']['chain_key_namespace'],
                        'matrix_key':native['aligned_error']['matrix_key'], 'vector_key':'plddt', 'vector_unit':'fraction'})
            prepared[document] = dict(artifacts=artifacts, block=block, native=native, snapshots=snapshots)
    if selected_document is not None and set(prepared) != {selected_document}:
        raise ValueError('missing selected producer document')
    ids = list(prepared)
    summary = validate_candidate_accounting(stage_id='boltz', requested_count=None, generated_ids=ids,
        dispositions=[{'candidate_id':i, 'disposition':'selected'} for i in ids],
        expected_publication_ids=ids, persisted_ids=ids)
    receipt = {'summary':summary, 'manifest':next(iter(prepared.values()))['artifacts']['manifest'],
        'workflow_inventory': workflow_artifact, 'task_bindings': task_bindings,
        'candidates':{i:p['artifacts'] for i,p in prepared.items()}}
    return prepared, receipt


def _prepare(job, root, existing):
    prepared, receipt = _verified_publication(job, root)
    for candidate in prepared.values():
        candidate['id'] = str(uuid.uuid4())
        candidate['block'] = dict(candidate['block'], design_id=candidate['id'])
    prior = (job.provenance or {}).get('core_protein_candidate_publication')
    if prior is not None or existing:
        if canonical_json_bytes(prior) != canonical_json_bytes(receipt):
            raise ValueError('candidate replay evidence changed')
        validate_persisted_publication(job, existing, root)
        for row in existing:
            expected = dict(prepared[row.name]['block'], design_id=row.id)
            if canonical_json_bytes((row.confidence_metrics or {}).get('core_protein_scientific')) != canonical_json_bytes(expected):
                raise ValueError('canonical scalar replay changed')
    return prepared, receipt


def _revalidate(root, receipt):
    expected = receipt['workflow_inventory']
    current, _ = _snapshot(root, 'scientific/boltz_workflow_inventory.json')
    if current != expected:
        raise ValueError('prepared workflow inventory bytes changed')
    for expected in receipt['task_bindings'].values():
        current, _ = _snapshot(root, Path(expected['path']).relative_to(root).as_posix())
        if current != expected:
            raise ValueError('prepared task binding bytes changed')
    for artifacts in receipt['candidates'].values():
        for expected in artifacts.values():
            key = Path(expected['path']).relative_to(root).as_posix()
            current, _ = _snapshot(root, key)
            if current != expected:
                raise ValueError('prepared publication bytes changed')


async def ingest_verified_boltz(job, root, session, *, commit):
    from sqlalchemy import select, delete
    from database import Design
    with session.no_autoflush:
        existing = list((await session.execute(select(Design).where(
            Design.job_id == job.id, Design.source_stage.is_(None)))).scalars())
        try:
            prepared, receipt = _prepare(job, root, existing)
            _revalidate(root, receipt)
        except (ValueError, TypeError, KeyError, IndexError, OSError) as exc:
            raise CandidateIntegrityError('boltz_publication_invalid', str(exc)) from exc
    if existing:
        return 0
    # No mutation or autoflush can precede validation of the LAST candidate.
    await session.execute(delete(Design).where(Design.job_id == job.id, Design.source_stage.is_not(None)))
    for document, candidate in prepared.items():
        artifacts = candidate['artifacts']
        design = Design(id=candidate['id'], job_id=job.id, name=document, producer_model_id='boltz2',
            pdb_path=artifacts['structure']['path'], json_path=artifacts['metrics']['path'],
            # Existing review/analysis admission needs the actual artifact, not
            # a copied readiness claim. Scientific reads still reverify native
            # ownership through the Job before using these legacy descriptors.
            review_profile_id='structure_prediction_v1', review_contract_version=1,
            review_contract_source='boltz_native_publication',
            aligned_error_path=artifacts['pae']['path'], aligned_error_format=candidate['native']['aligned_error']['format'],
            aligned_error_key=candidate['native']['aligned_error']['matrix_key'],
            stage_family='boltz', stage_mode=job.mode, artifact_group='boltz', artifact_class='structure_prediction',
            confidence_metrics={'core_protein_scientific_contract':1, 'core_protein_candidate_artifacts':artifacts,
                                'core_protein_scientific':candidate['block']})
        session.add(design)
    job.provenance = {**(job.provenance or {}), 'core_protein_candidate_publication':receipt}
    if commit:
        await session.commit()
    else:
        await session.flush()
    return len(prepared)
