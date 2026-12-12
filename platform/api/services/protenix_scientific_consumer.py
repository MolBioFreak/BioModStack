"""Read-only Protenix native confidence through existing publication custody.

The pinned dumper writes the same AtomArray in order and applies the same sample
rank to CIF/summary/full_data. Tokenizer uses standard polymer residues as tokens
and individual atoms otherwise. Hashes authorize these bytes, not correspondence:
we reconstruct and check that native mapping before exposing any metric.
"""
from __future__ import annotations

import hashlib
from io import StringIO
import json
import math
from pathlib import Path

from sqlalchemy import select
from database import Design, Job
# Reuse the existing contained, component-by-component no-follow snapshot reader;
# none of the Boltz scientific/publication assumptions are used here.
from services.boltz_scientific_persistence import _snapshot
from services.core_protein_scientific_contract import revision_for_job
from services.scientific_viewer_contract import (
    ScientificAtomMetric, ScientificChainMetric, ScientificViewerMetric, ViewerDocument,
)

PINNED_PRODUCER = '85767b811c40ed46e73a9b39519cf6bfca8701ba'
COLABFOLD_CUDA_DIALECT = 'colabfold_cuda_af3_v1'
COLABFOLD_CUDA_PRODUCER = 'b3b5187eb624132aa8ab1593cad1dd4793c9d7d9'
ALLOWED_PRODUCERS = frozenset({PINNED_PRODUCER, COLABFOLD_CUDA_PRODUCER})
_STANDARD = frozenset('ALA ARG ASN ASP CYS GLN GLU GLY HIS ILE LEU LYS MET PHE PRO SER THR TRP TYR VAL UNK A G C U N DA DG DC DT DN'.split())
_ERRORS = (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError)




def _resolve_dialect_and_producer(native, binding=None, pub=None):
    dialect = (
        native.get('producer_dialect')
        or (binding or {}).get('producer_dialect')
        or (pub or {}).get('producer_dialect')
    )
    if dialect is None and (
        native.get('runtime_backend') == 'colabfold_cuda'
        or (binding or {}).get('runtime_backend') == 'colabfold_cuda'
        or (pub or {}).get('runtime_backend') == 'colabfold_cuda'
    ):
        dialect = COLABFOLD_CUDA_DIALECT
    if dialect == COLABFOLD_CUDA_DIALECT:
        commit = (
            native.get('producer_runtime_commit')
            or (binding or {}).get('producer_runtime_commit')
            or (pub or {}).get('producer_runtime_commit')
            or COLABFOLD_CUDA_PRODUCER
        )
        if commit != COLABFOLD_CUDA_PRODUCER:
            raise ValueError(f'unpinned colabfold-cuda producer commit: {commit!r}')
        return COLABFOLD_CUDA_DIALECT, COLABFOLD_CUDA_PRODUCER
    if dialect is not None:
        raise ValueError(f'unsupported native producer dialect: {dialect!r}')
    return None, PINNED_PRODUCER


def _json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate native JSON key')
            result[key] = value
        return result
    def constant(value):
        raise ValueError('nonfinite native JSON')
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


def _key(root, path):
    p = Path(path)
    if not p.is_absolute():
        from services.storage_paths import resolve_storage_path
        try:
            return resolve_storage_path(p).resolve().relative_to(Path(root).resolve()).as_posix()
        except ValueError:
            return p.as_posix()
    return p.relative_to(root).as_posix()


def _snapshot_allow_empty(root, key):
    """Component-by-component no-follow snapshot that allows 0-byte producer files for custody checks."""
    import os
    import stat
    from pathlib import PurePosixPath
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
        return {'path': str(Path(root) / key), 'sha256': hashlib.sha256(content).hexdigest()}, content
    finally:
        os.close(fd)


def _checked(root, descriptor, *, allow_empty=False):
    reader = _snapshot_allow_empty if allow_empty else _snapshot
    artifact, raw = reader(root, _key(root, descriptor['path']))
    if artifact != descriptor:
        raise ValueError('changed native publication artifact')
    return artifact, raw


def _return_artifacts(job, root):
    """Old publications can use already-committed return custody, never new hashes."""
    from services.remote_execution.contracts import RemoteResultManifest
    from services.remote_execution.result_generation import identity
    generation = (job.provenance or {}).get('remote_result_generation')
    if not isinstance(generation, dict) or generation != identity(job, generation['manifest_sha256']):
        raise ValueError('missing native confidence custody')
    receipt = (job.provenance or {})['remote_execution_receipt']
    if (receipt['result_manifest_sha256'] != generation['manifest_sha256']
            or receipt['received_manifest_sha256'] != generation['manifest_sha256']):
        raise ValueError('foreign native return receipt')
    artifact, raw = _snapshot(root, 'result-manifest.json')
    if artifact['sha256'] != generation['manifest_sha256']:
        raise ValueError('changed native return manifest')
    manifest = RemoteResultManifest.model_validate(_json(raw))
    if (manifest.job_id != str(job.id) or manifest.attempt_id != job.remote_attempt_id
            or manifest.source_revision != job.execution_source_revision
            or manifest.source_tree != job.execution_source_tree
            or manifest.execution_envelope_sha256 != job.execution_bundle_sha256):
        raise ValueError('foreign native return manifest')
    result = {item.relative_path: item for item in manifest.artifacts}
    if len(result) != len(manifest.artifacts):
        raise ValueError('duplicate native return artifact')
    return result


def _same_storage_path(left: str | None, right: str | None) -> bool:
    if left == right:
        return True
    if not left or not right:
        return False
    from services.storage_paths import resolve_storage_path
    try:
        return resolve_storage_path(left).resolve() == resolve_storage_path(right).resolve()
    except (OSError, ValueError):
        return False


def _expected_job_attempt(job):
    remote_attempt = getattr(job, 'remote_attempt_id', None)
    if remote_attempt is not None and str(remote_attempt).strip():
        return str(remote_attempt).strip()
    prov_attempt = (job.provenance or {}).get('execution_attempt_id')
    if prov_attempt is not None and str(prov_attempt).strip():
        return str(prov_attempt).strip()
    retry_count = getattr(job, 'retry_count', None)
    if retry_count is not None:
        return str(retry_count)
    return None


def _verify_publication_identity_and_attempt(job, pub, binding, native, *, dialect):
    if 'job_id' in pub and str(pub['job_id']) != str(job.id):
        raise ValueError('foreign native publication job_id')
    if 'job_id' in binding and str(binding['job_id']) != str(job.id):
        raise ValueError('foreign native binding job_id')
    declared_attempt = binding.get('attempt_id') if 'attempt_id' in binding else pub.get('attempt_id')
    if declared_attempt is not None:
        expected_attempt = _expected_job_attempt(job)
        if expected_attempt is None or str(declared_attempt) != expected_attempt:
            raise ValueError('stale or foreign native publication attempt')

    from scripts.lib.cf_af3_common import extract_seed_and_sample
    from scripts.write_structure_producer_manifest import protenix_confidence_names
    key_path = native['producer_output_key']
    pub_rel = binding['published_relative_path']
    if Path(key_path).name != Path(pub_rel).name:
        raise ValueError('native publication structure basename disagrees with producer key')
    key_info = extract_seed_and_sample(key_path, dialect=dialect)
    pub_info = extract_seed_and_sample(pub_rel, dialect=dialect)
    if key_info['stem'] != pub_info['stem'] or key_info['sample'] != pub_info['sample']:
        raise ValueError('native publication stem/sample identity disagrees with producer key')
    if key_info['seed'] is not None and pub_info['seed'] is not None and key_info['seed'] != pub_info['seed']:
        raise ValueError('native publication seed identity disagrees with producer key')
    names = protenix_confidence_names(Path(key_path).name, dialect=dialect)
    if names['metrics'] == names['pae']:
        raise ValueError('ambiguous native confidence role names')
    role_id = binding.get('role_identity')
    if role_id is not None:
        if (not isinstance(role_id, dict)
                or role_id.get('stem') != key_info['stem']
                or role_id.get('seed') != key_info['seed']
                or role_id.get('sample') != key_info['sample']
                or role_id.get('coordinates') != Path(key_path).name
                or role_id.get('summary') != names['metrics']
                or role_id.get('full_detail') != names['pae']):
            raise ValueError('native binding role_identity disagrees with exact producer key')
    return names, key_info


def verify_publication(
    job,
    design,
    root,
    *,
    confidence=True,
    scalar_only=False,
    required_roles=None,
    parse_native=True,
    verify_only=False,
    hydrated_pub=None,
):
    """No DB mutation, inference or retrospective publication of discovered files."""
    from services.core_protein_scientific_contract import verified_regular_artifact

    if (job.model_id != 'protenix' or revision_for_job(job) != 1
            or design.job_id != job.id or design.source_stage is not None):
        raise ValueError('foreign selected native design')
    if (job.provenance or {}).get('external_import', {}).get('provider') == 'protenix_native':
        from services.external_imports.protenix import verify_imported_publication
        imp_conf = confidence
        imp_scalar = scalar_only
        if required_roles is not None:
            req = set(required_roles)
            if req == {'structure'}:
                imp_conf = False
            elif 'pae' not in req:
                imp_scalar = True
        elif verify_only or not parse_native:
            imp_scalar = False
        return verify_imported_publication(job, design, root, confidence=imp_conf, scalar_only=imp_scalar)
    native = (design.provenance or {})['native_producer']
    if native['producer_method'] != 'protenix' or native['source_format'] != 'mmcif':
        raise ValueError('foreign native producer')
    artifacts = (design.confidence_metrics or {})['core_protein_candidate_artifacts']
    if hydrated_pub is not None:
        pub_receipt = hydrated_pub
    else:
        from services.storage_blobs import hydrate_if_blob_ref
        pub_receipt = hydrate_if_blob_ref(job.provenance['core_protein_candidate_publication'])
    published = pub_receipt['candidates'][design.name]
    if (artifacts.get('structure') != published.get('structure')
            or not isinstance(artifacts.get('structure'), dict)
            or not _same_storage_path(design.pdb_path, artifacts['structure']['path'])):
        raise ValueError('foreign persisted native candidate')
    has_persisted_metrics = (
        'metrics' in artifacts or 'metrics' in published or design.json_path is not None
    )
    if confidence and has_persisted_metrics:
        if (artifacts.get('metrics') != published.get('metrics')
                or not isinstance(artifacts.get('metrics'), dict)
                or not _same_storage_path(design.json_path, artifacts['metrics']['path'])):
            raise ValueError('foreign persisted native candidate')
    req_set = set(required_roles) if required_roles is not None else None
    need_struct_bytes = (
        not verify_only
        and (not confidence or parse_native or req_set is None or 'structure' in req_set)
    )
    snapshots = {}
    snapshot_sizes = {}
    if need_struct_bytes:
        _, struct_raw = _checked(root, artifacts['structure'])
        snapshots['structure'] = struct_raw
        struct_size = len(struct_raw)
    else:
        struct_art, struct_size = verified_regular_artifact(
            root, _key(root, artifacts['structure']['path']), artifacts['structure']['sha256'],
        )
        if struct_art != artifacts['structure']:
            raise ValueError('changed native publication artifact')
    snapshot_sizes['structure'] = struct_size
    if artifacts['structure']['sha256'] != native['producer_artifact_sha256']:
        raise ValueError('foreign native structure digest')
    matches = []
    seen = set()
    for entry in job.provenance['protenix_primary_publication']:
        pub = _json(_checked(root, entry['publication'])[1])
        manifest = _json(_checked(root, entry['producer_manifest'])[1])
        if (pub['schema_name'] != 'structure_producer_publication' or pub['schema_version'] != 1
                or manifest['schema_name'] not in ('structure_producer_candidates', 'sequence_structure_producer_candidates')
                or manifest['schema_version'] != 1
                or pub['producer_manifest']['sha256'] != entry['producer_manifest']['sha256']
                or pub['producer_manifest']['relative_path'] != _key(root, entry['producer_manifest']['path'])):
            raise ValueError('foreign native publication')
        candidates = {c['producer_output_key']: c for c in manifest['candidates']}
        bindings = {b['producer_output_key']: b for b in pub['bindings']}
        if (not candidates or len(candidates) != len(manifest['candidates'])
                or len(bindings) != len(pub['bindings']) or set(bindings) != set(candidates)
                or seen.intersection(candidates)):
            raise ValueError('duplicate or incomplete native publication')
        seen.update(candidates)
        key = native['producer_output_key']
        if key in candidates:
            binding = bindings[key]
            if (candidates[key] != native or binding['source_format'] != 'mmcif'
                    or binding['sha256'] != artifacts['structure']['sha256']
                    or binding['size_bytes'] != struct_size
                    or binding['published_relative_path'] != _key(root, design.pdb_path)):
                raise ValueError('foreign native publication binding')
            matches.append((binding, pub, entry))
    if len(matches) != 1:
        raise ValueError('missing selected native publication')
    binding, matched_pub, matched_entry = matches[0]
    dialect, producer_version = _resolve_dialect_and_producer(native, binding, matched_pub)
    names, key_info = _verify_publication_identity_and_attempt(job, matched_pub, binding, native, dialect=dialect)
    has_remote_custody = bool(
        (job.provenance or {}).get('remote_result_generation')
        or (job.provenance or {}).get('remote_execution_receipt')
    )
    descriptors = binding.get('confidence')
    returned = None
    if has_remote_custody or (confidence and descriptors is None):
        returned = _return_artifacts(job, root)
        struct_ret = returned.get(binding['published_relative_path'])
        if (struct_ret is None or struct_ret.sha256 != artifacts['structure']['sha256']
                or struct_ret.size_bytes != struct_size):
            raise ValueError('changed or foreign returned native structure')
    role_states = {
        'coordinates': {'state': 'ok', 'reason': None, 'relative_path': binding['published_relative_path']},
        'summary': {'state': 'unchecked', 'reason': None, 'relative_path': None},
        'full_detail': {'state': 'unchecked', 'reason': None, 'relative_path': None},
    }
    selected = dict(design_id=design.id, publication_root=root, snapshots=snapshots, snapshot_sizes=snapshot_sizes,
                    artifacts=dict(artifacts),
                    block=dict(candidate_id=native['producer_output_key'], document_id=native['producer_output_key']),
                    publication_sha256=matched_entry['publication']['sha256'],
                    source_kind='mmcif', producer_dialect=dialect, producer_version=producer_version,
                    seed=key_info['seed'], sample=key_info['sample'], stem=key_info['stem'],
                    role_states=role_states)
    if not confidence:
        return selected
    if descriptors is not None:
        if not isinstance(descriptors, dict) or set(descriptors) - {'metrics', 'pae'}:
            raise ValueError('invalid native confidence role descriptors')
    role_key_map = {'metrics': 'summary', 'pae': 'full_detail'}
    # Verify exact role files strictly in the declared structure directory.
    # Never allow *_summary_confidences.json to satisfy full_detail or cross-seed/attempt paths.
    for kind, name in names.items():
        if scalar_only and kind != 'metrics':
            continue
        key = str(Path(binding['published_relative_path']).parent / name)
        role_needed = scalar_only or req_set is None or kind in req_set
        stat_only = verify_only or (not role_needed) or (not parse_native and not scalar_only and req_set is not None and kind not in req_set)
        if descriptors is not None:
            declared = descriptors.get(kind)
            if declared is None:
                role_states[role_key_map[kind]] = {'state': 'absent', 'reason': 'not_produced', 'relative_path': None}
                if kind == 'metrics' and has_persisted_metrics:
                    raise ValueError('undeclared persisted native summary artifact')
                if scalar_only and kind == 'metrics':
                    continue
                if req_set is not None and kind in req_set:
                    raise ValueError(f'missing native {role_key_map[kind]} role')
                continue
            if declared['published_relative_path'] != key:
                raise ValueError('changed native confidence publication')
            if stat_only:
                artifact, raw_size = verified_regular_artifact(
                    root, key, declared['sha256'], expected_size=declared['size_bytes'],
                    allow_empty=not role_needed,
                )
                raw = None
            else:
                artifact, raw = _snapshot(root, key)
                raw_size = len(raw)
                if declared['sha256'] != artifact['sha256'] or declared['size_bytes'] != raw_size:
                    raise ValueError('changed native confidence publication')
            if returned is not None:
                ret_entry = returned.get(key)
                if ret_entry is None or ret_entry.sha256 != artifact['sha256'] or ret_entry.size_bytes != raw_size:
                    raise ValueError('changed returned native confidence')
        else:
            if key not in returned:
                role_states[role_key_map[kind]] = {'state': 'absent', 'reason': 'not_produced', 'relative_path': None}
                if scalar_only or (req_set is not None and kind in req_set):
                    raise ValueError(f'missing returned native {role_key_map[kind]} role')
                continue
            expected = returned[key]
            if stat_only:
                artifact, raw_size = verified_regular_artifact(
                    root, key, expected.sha256, expected_size=expected.size_bytes,
                    allow_empty=not role_needed,
                )
                raw = None
            else:
                artifact, raw = _snapshot(root, key)
                raw_size = len(raw)
                if expected.sha256 != artifact['sha256'] or expected.size_bytes != raw_size:
                    raise ValueError('changed returned native confidence')
        if kind == 'metrics':
            if not has_persisted_metrics or artifact != artifacts['metrics']:
                raise ValueError('foreign native summary pairing')
        selected['artifacts'][kind] = artifact
        selected['snapshot_sizes'][kind] = raw_size
        if raw is not None:
            selected['snapshots'][kind] = raw
        role_states[role_key_map[kind]] = {'state': 'ok', 'reason': None, 'relative_path': key}
    if scalar_only or verify_only or not parse_native:
        if req_set is not None:
            if 'pae' in req_set and 'pae' not in selected['artifacts']:
                raise ValueError('missing native full_detail role')
            if 'metrics' in req_set and 'metrics' not in selected['artifacts']:
                raise ValueError('missing native summary role')
        return selected
    use_pae = selected['snapshots'].get('pae') if (req_set is None or 'pae' in req_set) else None
    use_metrics = selected['snapshots'].get('metrics') if (req_set is None or 'metrics' in req_set) else None
    if req_set is not None:
        if 'pae' in req_set and use_pae is None:
            raise ValueError('missing native full_detail role')
        if 'metrics' in req_set and use_metrics is None:
            raise ValueError('missing native summary role')
    selected['native'] = derive_native_identity(
        snapshots['structure'], use_pae, use_metrics, selected['block'], dialect=dialect,
    )
    return selected


def derive_native_identity(source, full_raw, summary_raw, binding, *, dialect=None):
    """Reconstruct pinned full-CIF order and check native atom/token/asym maps.

    Supports independent role availability: full_raw (full_detail) and summary_raw
    (summary) may each be None when that optional role was not produced, while
    any supplied role is strictly verified against the native CIF.
    """
    from Bio.PDB.MMCIF2Dict import MMCIF2Dict
    import numpy as np
    from services.aligned_error_utils import load_native_confidence_payload
    cif = MMCIF2Dict(StringIO(source.decode('utf-8')))
    full, is_cf = (
        load_native_confidence_payload(
            full_raw, dialect=dialect, colabfold_dialect=COLABFOLD_CUDA_DIALECT,
        )
        if full_raw is not None
        else (None, dialect == COLABFOLD_CUDA_DIALECT)
    )
    summary = _json(summary_raw) if summary_raw is not None else None

    required_fields = (
        'id', 'label_atom_id', 'type_symbol', 'label_comp_id',
        'label_asym_id', 'auth_asym_id', 'label_entity_id', 'label_seq_id', 'auth_seq_id',
        'pdbx_PDB_ins_code', 'label_alt_id', 'pdbx_PDB_model_num', 'B_iso_or_equiv',
    )
    columns = {key: cif['_atom_site.' + key] for key in required_fields}
    columns['auth_atom_id'] = cif.get('_atom_site.auth_atom_id', columns['label_atom_id'])
    columns['auth_comp_id'] = cif.get('_atom_site.auth_comp_id', columns['label_comp_id'])
    count = len(columns['id'])
    if not count or any(len(v) != count for v in columns.values()):
        raise ValueError('invalid native atom-site shape')
    if columns['id'] != [str(i + 1) for i in range(count)]:
        raise ValueError('reordered native atom positions')

    if full is None:
        values = None
        atom_map, asym = None, None
        atom_chain_ids = None
        token_chain_ids = None
        token_res_ids = None
        bfactor_tol = None
    elif is_cf:
        raw_plddts = full['atom_plddts']
        if (not isinstance(raw_plddts, list) or len(raw_plddts) != count
                or any(type(v) not in (float, int) or not math.isfinite(v) or not 0 <= v <= 100 for v in raw_plddts)):
            raise ValueError('invalid colabfold-cuda atom_plddts vector')
        values = [float(v) / 100.0 for v in raw_plddts]
        atom_chain_ids = full.get('atom_chain_ids')
        if atom_chain_ids is not None:
            if not isinstance(atom_chain_ids, list) or len(atom_chain_ids) != count:
                raise ValueError('invalid colabfold-cuda atom_chain_ids vector')
        token_chain_ids = full['token_chain_ids']
        token_res_ids = full['token_res_ids']
        if (not isinstance(token_chain_ids, list) or not isinstance(token_res_ids, list)
                or len(token_chain_ids) != len(token_res_ids) or not token_chain_ids
                or any(not isinstance(c, str) or not c.strip() for c in token_chain_ids)
                or any(type(r) is not int or r < 1 for r in token_res_ids)):
            raise ValueError('invalid colabfold-cuda token axis metadata')
        atom_map, asym = None, None
        bfactor_tol = 0.015
    else:
        values = full['atom_plddt']
        atom_map, asym = full['atom_to_token_idx'], full['token_asym_id']
        if (len(values) != count or len(atom_map) != count
                or any(type(v) not in (float, int) or not math.isfinite(v) or not 0 <= v <= 1 for v in values)
                or any(type(i) is not int or i < 0 for i in atom_map + asym)):
            raise ValueError('invalid native confidence vector/map')
        atom_chain_ids = None
        token_chain_ids = None
        token_res_ids = None
        bfactor_tol = 0.005051

    polymer = dict(zip(cif.get('_entity_poly.entity_id', []), cif.get('_entity_poly.type', []), strict=True))
    atom_rows, tokens, chains = [], [], {}
    expected_map, expected_asym = [], []
    seen_residues, seen_atoms = set(), set()
    last_key = None
    def clean(value):
        return '' if value in ('.', '?') else value
    for i in range(count):
        row = {k: v[i] for k, v in columns.items()}
        chain, auth, entity = row['label_asym_id'], row['auth_asym_id'], row['label_entity_id']
        if (not all(clean(v) for v in (chain, auth, entity, row['label_atom_id'], row['auth_atom_id']))
                or row['label_comp_id'] != row['auth_comp_id']
                or clean(row['label_alt_id']) or row['pdbx_PDB_model_num'] != '1'):
            raise ValueError('unsupported native atom identity')
        if atom_chain_ids is not None and atom_chain_ids[i] not in (chain, auth):
            raise ValueError('colabfold-cuda atom_chain_ids disagrees with CIF chain')
        # Pinned input assembly and integer-chain annotation are in first-chain
        # occurrence order. Preserve CIF label/auth namespaces independently.
        if chain not in chains:
            chains[chain] = (len(chains), auth, entity)
        chain_index, expected_auth, expected_entity = chains[chain]
        if (auth, entity) != (expected_auth, expected_entity):
            raise ValueError('contradictory native chain labels')
        residue = dict(index=0, chain_id=chain, residue_name=row['label_comp_id'],
            insertion_code=clean(row['pdbx_PDB_ins_code']), selected_model=1, selected_altloc='',
            auth_asym_id=auth, auth_seq_id=int(row['auth_seq_id']), label_asym_id=chain,
            label_seq_id=int(row['label_seq_id']) if clean(row['label_seq_id']) else None,
            source_entity_id=entity, entity_instance_id=f'mmcif:{entity}:{chain}:{auth}')
        residue_key = tuple(residue.values())[1:]
        atom_key = (*residue_key, row['label_atom_id'], row['auth_atom_id'])
        if atom_key in seen_atoms:
            raise ValueError('duplicate native atom identity')
        seen_atoms.add(atom_key)
        atom = dict(residue, index=i, label_atom_id=row['label_atom_id'],
                    auth_atom_id=row['auth_atom_id'], element=row['type_symbol'])
        atom_rows.append(atom)
        is_residue_token = entity in polymer and row['label_comp_id'] in _STANDARD
        if residue_key != last_key:
            if residue_key in seen_residues:
                raise ValueError('noncontiguous native residue')
            seen_residues.add(residue_key)
            if is_residue_token:
                tokens.append(dict(residue, index=len(tokens)))
                expected_asym.append(chain_index)
            last_key = residue_key
        if not is_residue_token:
            tokens.append(dict(atom, index=len(tokens)))
            expected_asym.append(chain_index)
        expected_map.append(len(tokens) - 1)
        bfactor = float(row['B_iso_or_equiv'])
        if not math.isfinite(bfactor):
            raise ValueError('nonfinite CIF B-factor')
        if values is not None and abs(bfactor / 100 - values[i]) > bfactor_tol:
            raise ValueError('native atom confidence/CIF disagreement')

    n = len(tokens)
    if full is None:
        pae = None
        pae_matrix_key = None
    else:
        if is_cf:
            if len(token_chain_ids) != len(tokens):
                raise ValueError('colabfold-cuda token_chain_ids length disagrees with CIF tokens')
            for idx, tok in enumerate(tokens):
                if token_chain_ids[idx] not in (tok['label_asym_id'], tok['auth_asym_id']):
                    raise ValueError('colabfold-cuda token_chain_ids disagrees with CIF token chain')
                if token_res_ids[idx] not in (tok['auth_seq_id'], tok['label_seq_id']):
                    raise ValueError('colabfold-cuda token_res_ids disagrees with CIF token residue')
            pae = full['pae']
            pae_matrix_key = 'pae'
        else:
            if atom_map != expected_map or asym != expected_asym:
                raise ValueError('native token/chain mapping disagrees with source contract')
            pae = full['token_pair_pae']
            pae_matrix_key = 'token_pair_pae'
        if (not isinstance(pae, np.ndarray) or pae.ndim != 2 or pae.shape != (n, n)
                or pae.dtype.kind not in 'iuf' or not bool(np.isfinite(pae).all()) or bool((pae < 0).any())):
            raise ValueError('invalid native token PAE')
    axis = lambda rows: dict(binding, source_sha256=hashlib.sha256(source).hexdigest(), residues=rows)
    # AddAtomArrayAnnot.unique_chain_and_add_ids (pinned parser.py3206-3226):
    # asym IDs enumerate contiguous chains; entity IDs enumerate lexically sorted
    # unique entity labels (NOT int(label)-1); sym IDs count prior entity copies.
    entity_ids = {entity: i for i, entity in enumerate(sorted({value[2] for value in chains.values()}))}
    chain_map = [dict(native_asym_id=index, source_chain_index=index, output_asym_id=None,
                      chain_id=chain, native_entity_id=entity_ids[entity],
                      native_sym_id=sum(1 for prior in list(chains)[:index] if chains[prior][2] == entity))
                 for chain, (index, auth, entity) in chains.items()]
    k = len(chains)
    if summary is None:
        chains_ptm = None
        pair_chains_iptm = None
    else:
        if not isinstance(summary, dict):
            raise ValueError('invalid native summary')
        raw_chain_ptm = summary.get('chain_ptm')
        raw_chain_pair = summary.get('chain_pair_iptm')
        if (not isinstance(raw_chain_ptm, list) or not isinstance(raw_chain_pair, list)
                or len(raw_chain_ptm) != k or len(raw_chain_pair) != k
                or any(not isinstance(row, list) or len(row) != k for row in raw_chain_pair)
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in raw_chain_ptm)
                or any(type(v) not in (int, float) or not math.isfinite(v) for row in raw_chain_pair for v in row)):
            raise ValueError('invalid native chain matrix shape')
        chains_ptm = {str(i): v for i, v in enumerate(raw_chain_ptm)}
        pair_chains_iptm = {str(i): {str(j): v for j, v in enumerate(row)} for i, row in enumerate(raw_chain_pair)}
    return dict(atom_axis=axis(atom_rows), token_axis=axis(tokens), atom_values=values,
                pae=pae, pae_matrix_key=pae_matrix_key, chain_index_map=chain_map,
                chains_ptm=chains_ptm, pair_chains_iptm=pair_chains_iptm)


def native_ipsae_artifact(selected):
    """Project proven residue tokens, never collapse ligand atom tokens or PAE.

    Coordinates come from the exact selected CIF bytes. The derived submatrix's
    native positions are explicit; raw full_data and its token axis stay intact.
    """
    from dataclasses import replace
    import numpy as np
    from services.aligned_error_utils import AlignedErrorArtifact, _strict_structure_records
    records, _ = _strict_structure_records(selected['snapshots']['structure'], True, 1, '')
    fields = ('residue_name', 'insertion_code', 'selected_model', 'selected_altloc',
              'auth_asym_id', 'auth_seq_id', 'label_asym_id', 'label_seq_id', 'source_entity_id')
    lookup = {}
    for record in records:
        key = tuple(getattr(record, field) for field in fields)
        if key in lookup:
            raise ValueError('ambiguous native coordinate mapping')
        lookup[key] = record
    native = selected['native']
    if native.get('pae') is None or 'pae' not in selected.get('artifacts', {}):
        raise ValueError('missing native full_detail PAE artifact')
    residues, positions = [], []
    for token in native['token_axis']['residues']:
        if 'label_atom_id' in token:
            continue  # Atom-token ligands have no residue ipSAE interpretation.
        record = lookup.get(tuple(token[field] for field in fields))
        if record is None or not np.isfinite([record.ca_coord, record.cb_coord]).all():
            raise ValueError('missing native residue coordinates')
        residues.append(replace(record, index=len(residues), chain_id=token['chain_id'],
                                entity_instance_id=token['entity_instance_id']))
        positions.append(token['index'])
    if not residues or len(set(positions)) != len(positions):
        raise ValueError('unsupported native residue token mapping')
    matrix_key = native.get('pae_matrix_key', 'token_pair_pae')
    artifact_format = 'confidence_json' if matrix_key == 'pae' else 'protenix_full_json'
    evidence = dict(artifact_sha256=selected['artifacts']['pae']['sha256'],
        matrix_key=matrix_key, row_axis=native['token_axis'], column_axis=native['token_axis'],
        native_token_positions=positions, excluded_atom_token_count=len(native['pae']) - len(positions))
    return AlignedErrorArtifact(path=Path(selected['artifacts']['pae']['path']),
        format=artifact_format, matrix_key=matrix_key,
        matrix=np.asarray(native['pae'], dtype=float)[np.ix_(positions, positions)],
        residues=residues, row_positions=tuple(range(len(residues))),
        column_positions=tuple(range(len(residues))), identity_evidence=evidence, contract_revision=1)


def project_round_roles(selected, job):
    """Bind explicit request component roles to validated native output chains.

    Only the ordinary ordered, single-copy protein complex adapter is supported
    here. Sequence equality verifies that explicit positional binding; it never
    searches sequences to infer ancestry or chooses between equivalent chains.
    """
    from Bio.SeqUtils import seq1
    if job is None:
        raise ValueError('missing request owner')
    step = (job.provenance or {}).get('binder_round_step') or {}
    if not isinstance(step, dict):
        raise ValueError('invalid request step')
    components = (job.params or {}).get('complex_components')
    if not isinstance(components, list) or not components:
        raise ValueError('missing request component mapping')
    chains = selected['native']['chain_index_map']
    if len(chains) != len(components):
        raise ValueError('unsupported request component copies')
    mapping = {}
    for index, (component, chain) in enumerate(zip(components, chains, strict=True)):
        if not isinstance(component, dict):
            raise ValueError('invalid request component')
        identifier = component.get('id')
        if (not isinstance(identifier, str) or not identifier or identifier in mapping
                or component.get('type', 'protein') not in ('protein', 'peptide')
                or component.get('count', 1) != 1 or component.get('modifications')
                or chain['native_asym_id'] != index):
            raise ValueError('unsupported request component mapping')
        tokens = [t for t in selected['native']['token_axis']['residues'] if t['chain_id'] == chain['chain_id']]
        sequence = component.get('sequence')
        if (not isinstance(sequence, str) or len(tokens) != len(sequence)
                or any('label_atom_id' in t or t['source_entity_id'] != str(index + 1)
                       or t['label_seq_id'] != position + 1 for position, t in enumerate(tokens))
                or ''.join(seq1(t['residue_name']) for t in tokens) != sequence):
            raise ValueError('request component/native residue disagreement')
        mapping[identifier] = chain['chain_id']
    submitted = step.get('input_components')
    if not isinstance(submitted, list) or len(submitted) != len(components):
        raise ValueError('missing explicit input component roles')
    roles = {'binder_chains': [], 'target_chains': []}
    for index, (bound, component) in enumerate(zip(submitted, components, strict=True)):
        if not isinstance(bound, dict) or type(bound.get('index')) is not int:
            raise ValueError('invalid input component binding')
        role = bound.get('role')
        if (bound.get('index') != index or bound.get('id') != component['id']
                or bound.get('sequence') != component['sequence'] or role not in ('binder', 'target')
                or bound.get('source_chain') not in step.get(role + '_chains', [])):
            raise ValueError('inconsistent explicit input component roles')
        roles[role + '_chains'].append(mapping[bound['id']])
    if not all(roles.values()) or set(roles['binder_chains']) & set(roles['target_chains']):
        raise ValueError('missing or overlapping explicit input roles')
    return roles, dict(source='binder_round_step.input_components', input_to_output_chain=mapping)


async def verified_native_design(
    design,
    session,
    *,
    structure_only=False,
    scalar_only=False,
    required_roles=None,
    parse_native=True,
    verify_only=False,
    job=None,
):
    from paths import resolve_runtime_data_path
    with session.no_autoflush:
        if job is None or str(getattr(job, 'id', None)) != str(design.job_id):
            job = await session.scalar(select(Job).where(Job.id == design.job_id))
        row = await session.scalar(select(Design).where(Design.id == design.id, Design.job_id == design.job_id))
        if job is None or row is None or not job.output_dir:
            raise ValueError('missing native publication owner')
        root = resolve_runtime_data_path(job.output_dir)
        return verify_publication(
            job,
            row,
            root,
            confidence=not structure_only,
            scalar_only=scalar_only,
            required_roles=required_roles,
            parse_native=parse_native,
            verify_only=verify_only,
        )


# Pinned protenix/model/sample_confidence.py:112-125,164-168. Native
# summary pLDDT is the atom mean on 0–100, NOT chain_plddt's fraction.
# gPDE is contact-probability-weighted token-pair distance error, NOT PAE.
# Ranking includes the native clash penalty and must not be clamped to 0–1.
SCALAR_DESCRIPTORS = tuple(dict(metric_key=key, unit=unit, scope=scope,
    direction=direction, producer_version=PINNED_PRODUCER,
    derivation_version='protenix-native-summary-v1') for key, unit, scope, direction in (
        ('plddt', 'percent', 'model_atom_mean', 'higher_is_better'),
        ('ptm', 'dimensionless', 'model_tokens', 'higher_is_better'),
        ('iptm', 'dimensionless', 'inter_chain_tokens', 'higher_is_better'),
        ('gpde', 'angstrom', 'contact_weighted_token_pairs', 'lower_is_better'),
        ('ranking_score', 'dimensionless', 'native_complex_ranking', 'higher_is_better'),
    ))


async def verified_scalar_metrics(design, session):
    """Read only bound summary scalars; spatial full_data is not required."""
    selected = await verified_native_design(design, session, scalar_only=True)
    if 'metrics' not in selected['snapshots']:
        if selected['role_states'].get('summary', {}).get('state') == 'absent':
            return scalar_records({},
                dict(selected['block'], artifact_sha256=selected['publication_sha256']),
                producer_version=selected.get('producer_version', PINNED_PRODUCER),
                dialect=selected.get('producer_dialect'))
        raise ValueError('missing native summary snapshot')
    return scalar_records(_json(selected['snapshots']['metrics']),
        dict(selected['block'], artifact_sha256=selected['artifacts']['metrics']['sha256']),
        producer_version=selected.get('producer_version', PINNED_PRODUCER),
        dialect=selected.get('producer_dialect'))


def scalar_records_from_publication(design, job, read):
    """Read bound summary bytes without opening coordinates or full_data."""
    from services.core_protein_result_contract import _persisted_candidate_artifacts
    if (job.provenance or {}).get('external_import', {}).get('provider') == 'protenix_native':
        from services.external_imports.protenix import verify_imported_publication
        from paths import resolve_runtime_data_path
        selected = verify_imported_publication(job, design, resolve_runtime_data_path(job.output_dir), scalar_only=True)
        return scalar_records(_json(selected['snapshots']['metrics']),
            dict(selected['block'], artifact_sha256=selected['artifacts']['metrics']['sha256']),
        producer_version=selected.get('producer_version', PINNED_PRODUCER))
    from services.core_protein_scientific_contract import hydrate_candidate_publication
    artifacts = _persisted_candidate_artifacts(hydrate_candidate_publication(job, cache_key_obj=read), design)
    native = design.provenance['native_producer']
    from paths import get_data_root, resolve_runtime_data_path
    root = resolve_runtime_data_path(job.output_dir)
    key = native['producer_output_key']
    if (design.source_stage is not None or native['producer_method'] != 'protenix' or native['source_format'] != 'mmcif'
            or artifacts['structure']['sha256'] != native['producer_artifact_sha256']):
        raise ValueError('foreign scalar document binding')
    matches = []
    for entry in job.provenance['protenix_primary_publication']:
        candidates = read(entry['producer_manifest'], index=('candidates', 'producer_output_key'))
        publication = read(entry['publication'])
        bindings = read(entry['publication'], index=('bindings', 'producer_output_key'))
        if (publication['schema_name'] != 'structure_producer_publication' or publication['schema_version'] != 1
                or publication['producer_manifest']['sha256'] != entry['producer_manifest']['sha256']
                or publication['producer_manifest']['relative_path'] != _key(root, entry['producer_manifest']['path'])):
            raise ValueError('foreign scalar publication')
        if key in candidates:
            binding = bindings[key]
            if (candidates[key] != native or binding['source_format'] != 'mmcif' or binding['sha256'] != artifacts['structure']['sha256']
                    or _key(root, artifacts['structure']['path']) != binding['published_relative_path']):
                raise ValueError('foreign scalar document binding')
            matches.append((binding, publication, entry))
    if len(matches) != 1:
        raise ValueError('missing selected scalar publication')
    binding, matched_pub, matched_entry = matches[0]
    dialect, producer_version = _resolve_dialect_and_producer(native, binding, matched_pub)
    names, _ = _verify_publication_identity_and_attempt(job, matched_pub, binding, native, dialect=dialect)
    relative = str(Path(binding['published_relative_path']).parent / names['metrics'])
    has_remote_custody = bool(
        (job.provenance or {}).get('remote_result_generation')
        or (job.provenance or {}).get('remote_execution_receipt')
    )
    descriptors = binding.get('confidence')
    has_metrics_artifact = 'metrics' in artifacts and isinstance(artifacts.get('metrics'), dict)
    if descriptors is not None:
        if not isinstance(descriptors, dict) or set(descriptors) - {'metrics', 'pae'}:
            raise ValueError('invalid native confidence role descriptors')
        if 'metrics' not in descriptors:
            if has_metrics_artifact or design.json_path is not None:
                raise ValueError('undeclared persisted native summary artifact')
            if has_remote_custody:
                returned = read(None, returned=(job, root))
                struct_ret = returned.get(binding['published_relative_path'])
                if struct_ret is None or struct_ret.sha256 != artifacts['structure']['sha256']:
                    raise ValueError('changed or foreign returned native structure')
            return scalar_records({}, dict(candidate_id=key, document_id=key,
                artifact_sha256=matched_entry['publication']['sha256']),
                producer_version=producer_version, dialect=dialect)
        if not has_metrics_artifact:
            raise ValueError('missing native summary artifact')
        descriptor = descriptors['metrics']
        if has_remote_custody:
            returned = read(None, returned=(job, root))
            ret_entry = returned.get(relative)
            if ret_entry is None or ret_entry.sha256 != descriptor['sha256']:
                raise ValueError('changed or foreign returned scalar companion')
    else:
        if not has_metrics_artifact:
            raise ValueError('missing native summary artifact')
        # Existing historical return-custody owner, reused once per owning Job.
        returned = read(None, returned=(job, root))
        descriptor = dict(sha256=returned[relative].sha256, published_relative_path=relative)
    if (descriptor['sha256'] != artifacts['metrics']['sha256']
            or descriptor['published_relative_path'] != relative
            or _key(root, artifacts['metrics']['path']) != relative):
        raise ValueError('foreign scalar companion')
    return scalar_records(read(artifacts['metrics']), dict(candidate_id=key, document_id=key,
        artifact_sha256=artifacts['metrics']['sha256']),
        producer_version=producer_version, dialect=dialect)


def scalar_records(summary, source, *, producer_version=PINNED_PRODUCER, dialect=None):
    if not isinstance(summary, dict):
        raise ValueError('invalid native summary')
    is_cf = (
        dialect == COLABFOLD_CUDA_DIALECT
        or producer_version == COLABFOLD_CUDA_PRODUCER
        or (dialect is None and 'mean_plddt' in summary and 'plddt' not in summary)
    )
    eff_producer = COLABFOLD_CUDA_PRODUCER if (is_cf and producer_version == PINNED_PRODUCER) else producer_version
    records = []
    for descriptor in SCALAR_DESCRIPTORS:
        key = descriptor['metric_key']
        if is_cf and key == 'plddt' and 'plddt' not in summary and 'mean_plddt' in summary:
            present = True
            value = summary.get('mean_plddt')
        else:
            present = key in summary
            value = summary.get(key)
        state, reason = 'ok', None
        if not present:
            state, reason = 'unavailable', 'not_reported'
        elif value is None:
            state, reason = 'unavailable', 'native_null'
        elif type(value) not in (int, float) or not math.isfinite(value):
            state, reason = 'invalid', 'not_finite_real'
        elif ((key == 'plddt' and not 0 <= value <= 100)
              or (key in ('ptm', 'iptm') and not 0 <= value <= 1)
              or (key == 'gpde' and value < 0)):
            state, reason = 'invalid', 'out_of_range'
        rec = dict(descriptor, producer_version=eff_producer, state=state,
                   value=value if state == 'ok' else None, reason_code=reason, source=source)
        if is_cf:
            rec['derivation_version'] = COLABFOLD_CUDA_DIALECT
        records.append(rec)
    return records


def _batch_documents_sync(job, rows_by_id, designs, root):
    from services.core_protein_scientific_contract import verified_regular_artifact
    documents = {}
    if (job.provenance or {}).get('external_import', {}).get('provider') == 'protenix_native':
        from services.storage_paths import same_storage_path
        provenance = job.provenance['external_import']
        if job.model_id != 'protenix' or job.mode != 'external_import':
            return {}
        descriptor, raw = _snapshot(root, 'normalized/import-manifest.json')
        if descriptor['sha256'] != provenance['manifest_sha256']:
            return {}
        manifest = _json(raw)
        samples = {s['sample_id']: s for s in manifest['samples']}
        inventory = {a['path']: a for a in manifest['artifacts']}
        for design in designs:
            row = rows_by_id.get(design.id)
            if row is None:
                continue
            try:
                sample_id = row.provenance['external_import']['sample_id']
                sample = samples[sample_id]
                if not same_storage_path(row.pdb_path, root / sample['structure_path']):
                    continue
                expected = inventory[sample['structure_path']]
                artifact, _size = verified_regular_artifact(
                    root, sample['structure_path'], expected['sha256'], expected_size=expected['size_bytes'],
                )
                documents[design.id] = ViewerDocument(
                    documentId='primary', candidateId=design.id,
                    contentSha256=artifact['sha256'], sourceKind='mmcif',
                )
            except _ERRORS:
                continue
        return documents
    from services.storage_blobs import hydrate_if_blob_ref
    pub_receipt = hydrate_if_blob_ref(job.provenance['core_protein_candidate_publication'])
    published_map = pub_receipt['candidates']
    candidate_map = {}
    seen = set()
    for entry in job.provenance['protenix_primary_publication']:
        pub = _json(_checked(root, entry['publication'])[1])
        manifest = _json(_checked(root, entry['producer_manifest'])[1])
        if (pub['schema_name'] != 'structure_producer_publication' or pub['schema_version'] != 1
                or manifest['schema_name'] not in ('structure_producer_candidates', 'sequence_structure_producer_candidates')
                or manifest['schema_version'] != 1
                or pub['producer_manifest']['sha256'] != entry['producer_manifest']['sha256']
                or pub['producer_manifest']['relative_path'] != _key(root, entry['producer_manifest']['path'])):
            raise ValueError('foreign native publication')
        candidates = {c['producer_output_key']: c for c in manifest['candidates']}
        bindings = {b['producer_output_key']: b for b in pub['bindings']}
        if (not candidates or len(candidates) != len(manifest['candidates'])
                or len(bindings) != len(pub['bindings']) or set(bindings) != set(candidates)
                or seen.intersection(candidates)):
            raise ValueError('duplicate or incomplete native publication')
        seen.update(candidates)
        for key, cand in candidates.items():
            candidate_map[key] = (cand, bindings[key], pub, entry)
    has_remote_custody = bool(
        (job.provenance or {}).get('remote_result_generation')
        or (job.provenance or {}).get('remote_execution_receipt')
    )
    returned = _return_artifacts(job, root) if has_remote_custody else None
    for design in designs:
        row = rows_by_id.get(design.id)
        if row is None or row.source_stage is not None:
            continue
        try:
            native = (row.provenance or {})['native_producer']
            if native['producer_method'] != 'protenix' or native['source_format'] != 'mmcif':
                continue
            artifacts = (row.confidence_metrics or {})['core_protein_candidate_artifacts']
            published = published_map[row.name]
            if (artifacts.get('structure') != published.get('structure')
                    or not isinstance(artifacts.get('structure'), dict)
                    or not _same_storage_path(row.pdb_path, artifacts['structure']['path'])):
                continue
            if artifacts['structure']['sha256'] != native['producer_artifact_sha256']:
                continue
            key = native['producer_output_key']
            if key not in candidate_map:
                continue
            cand, binding, matched_pub, _entry = candidate_map[key]
            if (cand != native or binding['source_format'] != 'mmcif'
                    or binding['sha256'] != artifacts['structure']['sha256']
                    or binding['published_relative_path'] != _key(root, row.pdb_path)):
                continue
            dialect, _producer_version = _resolve_dialect_and_producer(native, binding, matched_pub)
            _verify_publication_identity_and_attempt(job, matched_pub, binding, native, dialect=dialect)
            struct_art, struct_size = verified_regular_artifact(
                root,
                _key(root, artifacts['structure']['path']),
                artifacts['structure']['sha256'],
                expected_size=binding['size_bytes'],
            )
            if struct_art != artifacts['structure']:
                continue
            if returned is not None:
                struct_ret = returned.get(binding['published_relative_path'])
                if (struct_ret is None or struct_ret.sha256 != artifacts['structure']['sha256']
                        or struct_ret.size_bytes != struct_size):
                    continue
            documents[design.id] = ViewerDocument(
                documentId='primary', candidateId=design.id,
                contentSha256=artifacts['structure']['sha256'], sourceKind='mmcif',
            )
        except _ERRORS:
            continue
    return documents


async def scientific_documents(designs, session, *, job=None):
    """Resolve Protenix spatial documents for one Job with one batched verification pass."""
    from paths import resolve_runtime_data_path
    from starlette.concurrency import run_in_threadpool
    if not designs:
        return {}
    try:
        job_id = designs[0].job_id
        with session.no_autoflush:
            if job is None or str(getattr(job, 'id', None)) != str(job_id):
                job = await session.scalar(select(Job).where(Job.id == job_id))
            if job is None or job.model_id != 'protenix' or revision_for_job(job) != 1 or not job.output_dir:
                return {}
            ids = [d.id for d in designs]
            rows = (await session.execute(
                select(Design).where(Design.id.in_(ids), Design.job_id == job.id, Design.source_stage.is_(None))
            )).scalars().all()
            rows_by_id = {row.id: row for row in rows}
            root = resolve_runtime_data_path(job.output_dir)
        return await run_in_threadpool(_batch_documents_sync, job, rows_by_id, designs, root)
    except _ERRORS:
        return {}


async def scientific_document(design, session, *, job=None):
    return (await scientific_documents([design], session, job=job)).get(design.id)


def _document(design, selected):
    return ViewerDocument(documentId='primary', candidateId=design.id,
                          contentSha256=selected['artifacts']['structure']['sha256'], sourceKind='mmcif')


def _unavailable(design, metric):
    from services.analysis_registry import unavailable_scientific_identity
    return ScientificViewerMetric.model_validate(unavailable_scientific_identity(
        design, metric, 'missing_or_invalid_protenix_native_evidence'))


async def compute_persisted_native_metric(design, metric, session, *, selected=None):
    try:
        if metric == 'residue_plddt':
            req = ('structure', 'pae')
        elif metric == 'chain_metrics':
            req = ('structure', 'metrics')
        else:
            raise ValueError('unsupported native metric')
        selected = selected or await verified_native_design(design, session, required_roles=req)
        if selected['design_id'] != design.id or selected.get('source_kind') != 'mmcif':
            raise ValueError('foreign selected native snapshot')
        native = selected['native']
        axis = native['atom_axis'] if metric == 'residue_plddt' else native['token_axis']
        payload = dict(schema_name='core_protein_viewer_metric', schema_version=1, contract_revision=1,
            design_id=design.id, design_name=design.name, status='ok', reason=None,
            document=_document(design, selected), producer_binding=selected['block'],
            axis=axis, native_positions=[r['index'] for r in axis['residues']])
        if metric == 'residue_plddt':
            if native.get('atom_values') is None or 'pae' not in selected.get('artifacts', {}):
                raise ValueError('missing native full_detail atom_plddt')
            return ScientificAtomMetric(**payload, metric='atom_plddt', units='fraction',
                artifact_sha256=selected['artifacts']['pae']['sha256'], values=native['atom_values'])
        if metric == 'chain_metrics':
            if (native.get('chains_ptm') is None or native.get('pair_chains_iptm') is None
                    or 'metrics' not in selected.get('artifacts', {})):
                raise ValueError('missing native summary chain_metrics')
            return ScientificChainMetric(**payload, metric=metric,
                artifact_sha256=selected['artifacts']['metrics']['sha256'],
                chain_index_map=native['chain_index_map'], chains_ptm=native['chains_ptm'],
                pair_chains_iptm=native['pair_chains_iptm'], role_assignment=None, role_reason='missing_role_assignment')
        raise ValueError('unsupported native metric')
    except _ERRORS:
        return _unavailable(design, metric)


async def compute_persisted_pae(design, params, session, *, selected=None):
    try:
        selected = selected or await verified_native_design(design, session, required_roles=('structure', 'pae'))
        if selected['design_id'] != design.id or selected.get('source_kind') != 'mmcif':
            raise ValueError('foreign selected native snapshot')
        native = selected['native']
        if native.get('pae') is None or 'pae' not in selected.get('artifacts', {}):
            raise ValueError('missing native full_detail PAE')
        axis, matrix = native['token_axis'], native['pae']
        n = len(matrix)
        maximum = params.get('max_size', 300)
        if type(maximum) is not int or maximum < 1:
            raise ValueError('invalid PAE sample size')
        # Point sampling, never block averaging or ligand-token collapse.
        import numpy as np
        indexes = np.linspace(0, n - 1, min(n, maximum), dtype=int).tolist()
        result = ScientificViewerMetric(schema_name='core_protein_viewer_metric', schema_version=1,
            contract_revision=1, design_id=design.id, design_name=design.name, metric='pae', status='ok', reason=None,
            document=_document(design, selected), producer_binding=selected['block'],
            artifact_sha256=selected['artifacts']['pae']['sha256'], row_axis=axis, column_axis=axis,
            native_row_positions=list(range(n)), native_column_positions=list(range(n)), native_shape=[n, n],
            sampled_row_indices=indexes, sampled_column_indices=indexes,
            pae_matrix=(matrix[np.ix_(indexes, indexes)].tolist() if isinstance(matrix, np.ndarray) else [[matrix[i][j] for j in indexes] for i in indexes]), size=len(indexes))
    except _ERRORS:
        result = _unavailable(design, 'pae')
    payload = result.model_dump(mode='json')
    return payload, {'status': result.status, 'reason': result.reason}, None
