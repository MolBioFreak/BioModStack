"""Read-only OpenDDE v2 native confidence through existing publication custody.

Strictly v2-only: rejects opendde_v1 provenance everywhere. Pinned OpenDDE v2
(commit 19bd569566c62e19879f1fd7cf77b55490336b69) dumper writes the same
AtomArray in order and applies the same sample rank to CIF/summary/full_data.
Hashes authorize bytes, not correspondence: we reconstruct and check the native
atom/token/chain mapping before exposing any metric.
"""
from __future__ import annotations

import hashlib
from io import StringIO
import json
import math
from pathlib import Path

from sqlalchemy import select
from database import Design, Job
from services.boltz_scientific_persistence import _snapshot
from services.core_protein_scientific_contract import revision_for_job
from services.scientific_viewer_contract import (
    ScientificAtomMetric, ScientificChainMetric, ScientificViewerMetric, ViewerDocument,
)

PINNED_PRODUCER = '19bd569566c62e19879f1fd7cf77b55490336b69'
COLABFOLD_CUDA_DIALECT = 'colabfold_cuda_af3_v1'
COLABFOLD_CUDA_PRODUCER = 'b3b5187eb624132aa8ab1593cad1dd4793c9d7d9'
ALLOWED_PRODUCERS = frozenset({PINNED_PRODUCER, COLABFOLD_CUDA_PRODUCER})
MODEL_VERSION = 'opendde_v2'
WEIGHTS_LICENSE = 'OpenDDE-v2 Community License'
V2_CHECKPOINTS = frozenset({'opendde_v2', 'opendde_v2_co'})
_STANDARD = frozenset(
    'ALA ARG ASN ASP CYS GLN GLU GLY HIS ILE LEU LYS MET PHE PRO SER THR TRP TYR VAL UNK '
    'A G C U N DA DG DC DT DN'.split()
)
_ERRORS = (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError)


def opendde_confidence_names(cif_name: str, *, dialect: str | None = None) -> dict[str, str]:
    """Exact pinned OpenDDE v2 dumper companion naming for a ranked CIF."""
    from scripts.prepare_opendde_msa import opendde_confidence_names as _names
    return _names(cif_name, dialect=dialect)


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


def _checked(root, descriptor):
    artifact, raw = _snapshot(root, _key(root, descriptor['path']))
    if artifact != descriptor:
        raise ValueError('changed native publication artifact')
    return artifact, raw


def _assert_v2_provenance(job, design):
    params = getattr(job, 'params', None) or getattr(job, 'parameters', None) or {}
    raw_ckpt = params.get('opendde_checkpoint')
    if raw_ckpt is not None:
        norm = str(raw_ckpt).strip().lower()
        if 'v1' in norm or norm not in V2_CHECKPOINTS:
            raise ValueError(f'OpenDDE v1 or invalid checkpoint rejected: {raw_ckpt!r}')
    for owner in (job.provenance or {}, design.provenance or {}):
        v2_meta = owner.get('opendde_v2_provenance')
        if v2_meta is None:
            continue
        if not isinstance(v2_meta, dict):
            raise ValueError('invalid OpenDDE v2 provenance object')
        if v2_meta.get('v2_only') is not True or v2_meta.get('model_version') != MODEL_VERSION:
            raise ValueError('OpenDDE v1 provenance rejected')
        if v2_meta.get('checkpoint_name') not in V2_CHECKPOINTS:
            raise ValueError('invalid OpenDDE v2 checkpoint in provenance')
        if v2_meta.get('weights_license') != WEIGHTS_LICENSE:
            raise ValueError('invalid OpenDDE v2 weights license in provenance')


def _return_artifacts(job, root):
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

    rev = revision_for_job(job)
    if (job.model_id != 'opendde' or rev not in (None, 1)
            or design.job_id != job.id or design.source_stage is not None):
        raise ValueError('foreign selected native design')
    _assert_v2_provenance(job, design)
    native = (design.provenance or {})['native_producer']
    if native['producer_method'] != 'opendde' or native['source_format'] != 'mmcif':
        raise ValueError('foreign native producer')
    artifacts = (design.confidence_metrics or {})['core_protein_candidate_artifacts']
    if hydrated_pub is not None:
        pub_receipt = hydrated_pub
    else:
        from services.storage_blobs import hydrate_if_blob_ref
        pub_receipt = hydrate_if_blob_ref(job.provenance['core_protein_candidate_publication'])
    published = pub_receipt['candidates'][design.name]
    required = ('structure', 'metrics') if confidence else ('structure',)
    if (any(artifacts.get(key) != published.get(key) for key in required)
            or not _same_storage_path(design.pdb_path, artifacts['structure']['path'])
            or (confidence and not _same_storage_path(design.json_path, artifacts['metrics']['path']))):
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
    for entry in job.provenance['opendde_primary_publication']:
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
            matches.append((binding, pub))
    if len(matches) != 1:
        raise ValueError('missing selected native publication')
    binding, matched_pub = matches[0]
    dialect, producer_version = _resolve_dialect_and_producer(native, binding, matched_pub)
    selected = dict(
        design_id=design.id,
        publication_root=root,
        snapshots=snapshots,
        snapshot_sizes=snapshot_sizes,
        artifacts=dict(artifacts),
        block=dict(candidate_id=native['producer_output_key'], document_id=native['producer_output_key']),
        source_kind='mmcif',
        producer_dialect=dialect,
        producer_version=producer_version,
    )
    if not confidence:
        return selected
    names = opendde_confidence_names(Path(native['producer_output_key']).name, dialect=dialect)
    descriptors = binding.get('confidence')
    returned = None if descriptors is not None else _return_artifacts(job, root)
    for kind, name in names.items():
        if scalar_only and kind != 'metrics':
            continue
        key = str(Path(binding['published_relative_path']).parent / name)
        role_needed = scalar_only or req_set is None or kind in req_set
        stat_only = verify_only or (not role_needed)
        if descriptors is not None:
            expected = descriptors[kind]
            if expected['published_relative_path'] != key:
                raise ValueError('changed native confidence publication')
            if stat_only:
                artifact, raw_size = verified_regular_artifact(
                    root, key, expected['sha256'], expected_size=expected['size_bytes'],
                )
                raw = None
            else:
                artifact, raw = _snapshot(root, key)
                raw_size = len(raw)
                if expected['sha256'] != artifact['sha256'] or expected['size_bytes'] != raw_size:
                    raise ValueError('changed native confidence publication')
        else:
            expected = returned[key]
            if stat_only:
                artifact, raw_size = verified_regular_artifact(
                    root, key, expected.sha256, expected_size=expected.size_bytes,
                )
                raw = None
            else:
                artifact, raw = _snapshot(root, key)
                raw_size = len(raw)
                if expected.sha256 != artifact['sha256'] or expected.size_bytes != raw_size:
                    raise ValueError('changed returned native confidence')
        if kind == 'metrics' and artifact != artifacts['metrics']:
            raise ValueError('foreign native summary pairing')
        selected['artifacts'][kind] = artifact
        selected['snapshot_sizes'][kind] = raw_size
        if raw is not None:
            selected['snapshots'][kind] = raw
    if scalar_only or verify_only or not parse_native:
        return selected
    use_pae = selected['snapshots'].get('pae') if (req_set is None or 'pae' in req_set) else None
    use_metrics = selected['snapshots'].get('metrics') if (req_set is None or 'metrics' in req_set) else None
    selected['native'] = derive_native_identity(
        snapshots['structure'], use_pae, use_metrics, selected['block'],
        dialect=dialect,
    )
    return selected


def derive_native_identity(source, full_raw, summary_raw, binding, *, dialect=None):
    """Reconstruct pinned full-CIF order and check native atom/token/asym maps."""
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

    values = None
    atom_map = asym = None
    atom_chain_ids = token_chain_ids = token_res_ids = None
    bfactor_tol = 0.005051
    if full is not None:
        if is_cf:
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
            bfactor_tol = 0.015
        else:
            values = full['atom_plddt']
            atom_map, asym = full['atom_to_token_idx'], full['token_asym_id']
            if (len(values) != count or len(atom_map) != count
                    or any(type(v) not in (float, int) or not math.isfinite(v) or not 0 <= v <= 1 for v in values)
                    or any(type(i) is not int or i < 0 for i in atom_map + asym)):
                raise ValueError('invalid native confidence vector/map')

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
        if chain not in chains:
            chains[chain] = (len(chains), auth, entity)
        chain_index, expected_auth, expected_entity = chains[chain]
        if (auth, entity) != (expected_auth, expected_entity):
            raise ValueError('contradictory native chain labels')
        residue = dict(
            index=0, chain_id=chain, residue_name=row['label_comp_id'],
            insertion_code=clean(row['pdbx_PDB_ins_code']), selected_model=1, selected_altloc='',
            auth_asym_id=auth, auth_seq_id=int(row['auth_seq_id']), label_asym_id=chain,
            label_seq_id=int(row['label_seq_id']) if clean(row['label_seq_id']) else None,
            source_entity_id=entity, entity_instance_id=f'mmcif:{entity}:{chain}:{auth}',
        )
        residue_key = tuple(residue.values())[1:]
        atom_key = (*residue_key, row['label_atom_id'], row['auth_atom_id'])
        if atom_key in seen_atoms:
            raise ValueError('duplicate native atom identity')
        seen_atoms.add(atom_key)
        atom = dict(
            residue, index=i, label_atom_id=row['label_atom_id'],
            auth_atom_id=row['auth_atom_id'], element=row['type_symbol'],
        )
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
            raise ValueError('native atom confidence/CIF disagreement')
        if values is not None and abs(bfactor / 100 - values[i]) > bfactor_tol:
            raise ValueError('native atom confidence/CIF disagreement')

    pae = None
    pae_matrix_key = None
    if full is not None:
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

        n = len(tokens)
        if (not isinstance(pae, np.ndarray) or pae.ndim != 2 or pae.shape != (n, n)
                or pae.dtype.kind not in 'iuf' or not bool(np.isfinite(pae).all()) or bool((pae < 0).any())):
            raise ValueError('invalid native token PAE')
    axis = lambda rows: dict(binding, source_sha256=hashlib.sha256(source).hexdigest(), residues=rows)
    entity_ids = {entity: i for i, entity in enumerate(sorted({value[2] for value in chains.values()}))}
    chain_map = [
        dict(
            native_asym_id=index, source_chain_index=index, output_asym_id=None,
            chain_id=chain, native_entity_id=entity_ids[entity],
            native_sym_id=sum(1 for prior in list(chains)[:index] if chains[prior][2] == entity),
        )
        for chain, (index, auth, entity) in chains.items()
    ]
    chains_ptm = None
    pair_chains_iptm = None
    if summary is not None:
        k = len(chains)
        if (len(summary['chain_ptm']) != k or len(summary['chain_pair_iptm']) != k
                or any(len(row) != k for row in summary['chain_pair_iptm'])):
            raise ValueError('invalid native chain matrix shape')
        chains_ptm = {str(i): v for i, v in enumerate(summary['chain_ptm'])}
        pair_chains_iptm = {
            str(i): {str(j): v for j, v in enumerate(row)}
            for i, row in enumerate(summary['chain_pair_iptm'])
        }
    return dict(
        atom_axis=axis(atom_rows),
        token_axis=axis(tokens),
        atom_values=values,
        pae=pae,
        pae_matrix_key=pae_matrix_key,
        chain_index_map=chain_map,
        chains_ptm=chains_ptm,
        pair_chains_iptm=pair_chains_iptm,
    )


def native_ipsae_artifact(selected):
    from dataclasses import replace
    import numpy as np
    from services.aligned_error_utils import AlignedErrorArtifact, _strict_structure_records
    records, _ = _strict_structure_records(selected['snapshots']['structure'], True, 1, '')
    fields = (
        'residue_name', 'insertion_code', 'selected_model', 'selected_altloc',
        'auth_asym_id', 'auth_seq_id', 'label_asym_id', 'label_seq_id', 'source_entity_id',
    )
    lookup = {}
    for record in records:
        key = tuple(getattr(record, field) for field in fields)
        if key in lookup:
            raise ValueError('ambiguous native coordinate mapping')
        lookup[key] = record
    native = selected['native']
    residues, positions = [], []
    for token in native['token_axis']['residues']:
        if 'label_atom_id' in token:
            continue
        record = lookup.get(tuple(token[field] for field in fields))
        if record is None or not np.isfinite([record.ca_coord, record.cb_coord]).all():
            raise ValueError('missing native residue coordinates')
        residues.append(replace(
            record, index=len(residues), chain_id=token['chain_id'],
            entity_instance_id=token['entity_instance_id'],
        ))
        positions.append(token['index'])
    if not residues or len(set(positions)) != len(positions):
        raise ValueError('unsupported native residue token mapping')
    matrix_key = native.get('pae_matrix_key', 'token_pair_pae')
    artifact_format = 'confidence_json' if matrix_key == 'pae' else 'opendde_full_json'
    evidence = dict(
        artifact_sha256=selected['artifacts']['pae']['sha256'],
        matrix_key=matrix_key,
        row_axis=native['token_axis'],
        column_axis=native['token_axis'],
        native_token_positions=positions,
        excluded_atom_token_count=len(native['pae']) - len(positions),
    )
    return AlignedErrorArtifact(
        path=Path(selected['artifacts']['pae']['path']),
        format=artifact_format,
        matrix_key=matrix_key,
        matrix=np.asarray(native['pae'], dtype=float)[np.ix_(positions, positions)],
        residues=residues,
        row_positions=tuple(range(len(residues))),
        column_positions=tuple(range(len(residues))),
        identity_evidence=evidence,
        contract_revision=1,
    )


def project_round_roles(selected, job):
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


SCALAR_DESCRIPTORS = tuple(
    dict(
        metric_key=key,
        unit=unit,
        scope=scope,
        direction=direction,
        producer_version=PINNED_PRODUCER,
        derivation_version='opendde-v2-native-summary-v1',
    )
    for key, unit, scope, direction in (
        ('plddt', 'percent', 'model_atom_mean', 'higher_is_better'),
        ('ptm', 'dimensionless', 'model_tokens', 'higher_is_better'),
        ('iptm', 'dimensionless', 'inter_chain_tokens', 'higher_is_better'),
        ('gpde', 'angstrom', 'contact_weighted_token_pairs', 'lower_is_better'),
        ('ranking_score', 'dimensionless', 'native_complex_ranking', 'higher_is_better'),
        ('pb_ranking_score', 'dimensionless', 'protein_binder_ranking', 'higher_is_better'),
        ('has_clash', 'boolean_indicator', 'model_clash_flag', 'lower_is_better'),
        ('disorder', 'fraction', 'model_disorder_fraction', 'lower_is_better'),
    )
)


async def verified_scalar_metrics(design, session):
    selected = await verified_native_design(design, session, scalar_only=True)
    return scalar_records(
        _json(selected['snapshots']['metrics']),
        dict(selected['block'], artifact_sha256=selected['artifacts']['metrics']['sha256']),
        producer_version=selected.get('producer_version', PINNED_PRODUCER),
        dialect=selected.get('producer_dialect'),
    )


def scalar_records_from_publication(design, job, read):
    from services.core_protein_result_contract import _persisted_candidate_artifacts
    from paths import get_data_root, resolve_runtime_data_path
    _assert_v2_provenance(job, design)
    from services.core_protein_scientific_contract import hydrate_candidate_publication
    artifacts = _persisted_candidate_artifacts(hydrate_candidate_publication(job, cache_key_obj=read), design)
    native = design.provenance['native_producer']
    root = resolve_runtime_data_path(job.output_dir)
    key = native['producer_output_key']
    if (design.source_stage is not None or native['producer_method'] != 'opendde' or native['source_format'] != 'mmcif'
            or artifacts['structure']['sha256'] != native['producer_artifact_sha256']):
        raise ValueError('foreign scalar document binding')
    matches = []
    for entry in job.provenance['opendde_primary_publication']:
        candidates = read(entry['producer_manifest'], index=('candidates', 'producer_output_key'))
        publication = read(entry['publication'])
        bindings = read(entry['publication'], index=('bindings', 'producer_output_key'))
        if (publication['schema_name'] != 'structure_producer_publication' or publication['schema_version'] != 1
                or publication['producer_manifest']['sha256'] != entry['producer_manifest']['sha256']
                or publication['producer_manifest']['relative_path'] != _key(root, entry['producer_manifest']['path'])):
            raise ValueError('foreign scalar publication')
        if key in candidates:
            binding = bindings[key]
            if (candidates[key] != native or binding['source_format'] != 'mmcif'
                    or binding['sha256'] != artifacts['structure']['sha256']
                    or _key(root, artifacts['structure']['path']) != binding['published_relative_path']):
                raise ValueError('foreign scalar document binding')
            matches.append((binding, publication))
    if len(matches) != 1:
        raise ValueError('missing selected scalar publication')
    binding, matched_pub = matches[0]
    dialect, producer_version = _resolve_dialect_and_producer(native, binding, matched_pub)
    relative = str(Path(binding['published_relative_path']).parent / opendde_confidence_names(Path(key).name, dialect=dialect)['metrics'])
    descriptor = (binding.get('confidence') or {}).get('metrics')
    if descriptor is None:
        returned = read(None, returned=(job, root))
        descriptor = dict(sha256=returned[relative].sha256, published_relative_path=relative)
    if (descriptor['sha256'] != artifacts['metrics']['sha256']
            or descriptor['published_relative_path'] != relative
            or _key(root, artifacts['metrics']['path']) != relative):
        raise ValueError('foreign scalar companion')
    return scalar_records(
        read(artifacts['metrics']),
        dict(candidate_id=key, document_id=key, artifact_sha256=artifacts['metrics']['sha256']),
        producer_version=producer_version,
        dialect=dialect,
    )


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
        elif is_cf and key == 'disorder' and 'disorder' not in summary and 'fraction_disordered' in summary:
            present = True
            value = summary.get('fraction_disordered')
        else:
            present = key in summary
            value = summary.get(key)
        state, reason = 'ok', None
        if not present:
            state, reason = 'unavailable', 'not_reported'
        elif value is None:
            state, reason = 'unavailable', 'native_null'
        elif key == 'has_clash' and isinstance(value, bool):
            value = 1.0 if value else 0.0
        elif type(value) not in (int, float) or not math.isfinite(value):
            state, reason = 'invalid', 'not_finite_real'
        elif ((key == 'plddt' and not 0 <= value <= 100)
              or (key in ('ptm', 'iptm', 'disorder') and not 0 <= value <= 1)
              or (key == 'has_clash' and not 0 <= value <= 1)
              or (key == 'gpde' and value < 0)):
            state, reason = 'invalid', 'out_of_range'
        rec = dict(
            descriptor,
            producer_version=eff_producer,
            state=state,
            value=value if state == 'ok' else None,
            reason_code=reason,
            source=source,
        )
        if is_cf:
            rec['derivation_version'] = COLABFOLD_CUDA_DIALECT
        records.append(rec)
    return records


scalar_metric_records = scalar_records


def _batch_documents_sync(job, rows_by_id, designs, root):
    from services.core_protein_scientific_contract import verified_regular_artifact
    from services.storage_blobs import hydrate_if_blob_ref
    pub_receipt = hydrate_if_blob_ref(job.provenance['core_protein_candidate_publication'])
    published_map = pub_receipt['candidates']
    candidate_map = {}
    seen = set()
    for entry in job.provenance['opendde_primary_publication']:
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
            candidate_map[key] = (cand, bindings[key], pub)
    documents = {}
    for design in designs:
        row = rows_by_id.get(design.id)
        if row is None or row.source_stage is not None:
            continue
        try:
            _assert_v2_provenance(job, row)
            native = (row.provenance or {})['native_producer']
            if native['producer_method'] != 'opendde' or native['source_format'] != 'mmcif':
                continue
            artifacts = (row.confidence_metrics or {})['core_protein_candidate_artifacts']
            published = published_map[row.name]
            if (artifacts.get('structure') != published.get('structure')
                    or not _same_storage_path(row.pdb_path, artifacts['structure']['path'])):
                continue
            if artifacts['structure']['sha256'] != native['producer_artifact_sha256']:
                continue
            key = native['producer_output_key']
            if key not in candidate_map:
                continue
            cand, binding, matched_pub = candidate_map[key]
            if (cand != native or binding['source_format'] != 'mmcif'
                    or binding['sha256'] != artifacts['structure']['sha256']
                    or binding['published_relative_path'] != _key(root, row.pdb_path)):
                continue
            _resolve_dialect_and_producer(native, binding, matched_pub)
            struct_art, _struct_size = verified_regular_artifact(
                root,
                _key(root, artifacts['structure']['path']),
                artifacts['structure']['sha256'],
                expected_size=binding['size_bytes'],
            )
            if struct_art != artifacts['structure']:
                continue
            documents[design.id] = ViewerDocument(
                documentId='primary',
                candidateId=design.id,
                contentSha256=artifacts['structure']['sha256'],
                sourceKind='mmcif',
            )
        except _ERRORS:
            continue
    return documents


async def scientific_documents(designs, session, *, job=None):
    """Resolve OpenDDE v2 spatial documents for one Job with one batched verification pass."""
    from paths import resolve_runtime_data_path
    from starlette.concurrency import run_in_threadpool
    if not designs:
        return {}
    try:
        job_id = designs[0].job_id
        with session.no_autoflush:
            if job is None or str(getattr(job, 'id', None)) != str(job_id):
                job = await session.scalar(select(Job).where(Job.id == job_id))
            rev = revision_for_job(job) if job is not None else None
            if job is None or job.model_id != 'opendde' or rev not in (None, 1) or not job.output_dir:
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
    return ViewerDocument(
        documentId='primary',
        candidateId=design.id,
        contentSha256=selected['artifacts']['structure']['sha256'],
        sourceKind='mmcif',
    )


def _unavailable(design, metric):
    from services.analysis_registry import unavailable_scientific_identity
    return ScientificViewerMetric.model_validate(unavailable_scientific_identity(
        design, metric, 'missing_or_invalid_opendde_native_evidence'
    ))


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
        payload = dict(
            schema_name='core_protein_viewer_metric',
            schema_version=1,
            contract_revision=1,
            design_id=design.id,
            design_name=design.name,
            status='ok',
            reason=None,
            document=_document(design, selected),
            producer_binding=selected['block'],
            axis=axis,
            native_positions=[r['index'] for r in axis['residues']],
        )
        if metric == 'residue_plddt':
            if native.get('atom_values') is None or 'pae' not in selected.get('artifacts', {}):
                raise ValueError('missing native full_detail atom_plddt')
            return ScientificAtomMetric(
                **payload,
                metric='atom_plddt',
                units='fraction',
                artifact_sha256=selected['artifacts']['pae']['sha256'],
                values=native['atom_values'],
            )
        if metric == 'chain_metrics':
            if (native.get('chains_ptm') is None or native.get('pair_chains_iptm') is None
                    or 'metrics' not in selected.get('artifacts', {})):
                raise ValueError('missing native summary chain_metrics')
            return ScientificChainMetric(
                **payload,
                metric=metric,
                artifact_sha256=selected['artifacts']['metrics']['sha256'],
                chain_index_map=native['chain_index_map'],
                chains_ptm=native['chains_ptm'],
                pair_chains_iptm=native['pair_chains_iptm'],
                role_assignment=None,
                role_reason='missing_role_assignment',
            )
        raise ValueError('unsupported native metric')
    except _ERRORS:
        return _unavailable(design, metric)


async def compute_persisted_pae(design, params, session, *, selected=None):
    try:
        selected = selected or await verified_native_design(design, session, required_roles=('structure', 'pae'))
        if selected['design_id'] != design.id or selected.get('source_kind') != 'mmcif':
            raise ValueError('foreign selected native snapshot')
        native = selected['native']
        axis, matrix = native['token_axis'], native['pae']
        n = len(matrix)
        maximum = params.get('max_size', 300)
        if type(maximum) is not int or maximum < 1:
            raise ValueError('invalid PAE sample size')
        import numpy as np
        indexes = np.linspace(0, n - 1, min(n, maximum), dtype=int).tolist()
        result = ScientificViewerMetric(
            schema_name='core_protein_viewer_metric',
            schema_version=1,
            contract_revision=1,
            design_id=design.id,
            design_name=design.name,
            metric='pae',
            status='ok',
            reason=None,
            document=_document(design, selected),
            producer_binding=selected['block'],
            artifact_sha256=selected['artifacts']['pae']['sha256'],
            row_axis=axis,
            column_axis=axis,
            native_row_positions=list(range(n)),
            native_column_positions=list(range(n)),
            native_shape=[n, n],
            sampled_row_indices=indexes,
            sampled_column_indices=indexes,
            pae_matrix=(matrix[np.ix_(indexes, indexes)].tolist() if isinstance(matrix, np.ndarray) else [[matrix[i][j] for j in indexes] for i in indexes]),
            size=len(indexes),
        )
    except _ERRORS:
        result = _unavailable(design, 'pae')
    payload = result.model_dump(mode='json')
    return payload, {'status': result.status, 'reason': result.reason}, None
