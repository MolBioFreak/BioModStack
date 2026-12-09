"""Controller preparation and portable Protenix input delivery.

Internal service boundary, deliberately not a worker-accessible search endpoint.
Launch preparation calls this boundary before transport and stages the portable
directory as mandatory input. Preview and bundle compilation do not call providers. Public preparation remains unavailable
without the shared provider configuration and cache boundary.
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
for path in (ROOT, ROOT / 'scripts'):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from biomodstack_msa_handoff import digest, package_alignments, resolve_alignments
from biomodstack_msa_policy import apply_msa_policy


def export_protenix_inputs(payload: list, destination: Path, settings: dict, provenance: dict) -> dict:
    from prepare_protenix_msa import iter_protein_chains, all_protein_chains_have_msa
    payload = copy.deepcopy(payload)
    if not all_protein_chains_have_msa(payload):
        raise ValueError('Prepared Protenix input has missing alignments')
    chains = []
    for task, index, chain in iter_protein_chains(payload):
        for role, key in [('paired', 'pairedMsaPath'), ('unpaired', 'unpairedMsaPath')]:
            if chain.get(key):
                chains.append({'chain_id': f'{task}:{index}', 'role': role,
                               'sequence': chain['sequence'], 'source': chain[key]})
                del chain[key]
        # Legacy alignment directories must not leak controller absolute paths.
        if isinstance(chain.get('msa'), dict):
            chain['msa'].pop('precomputed_msa_dir', None)
    manifest = package_alignments(destination, chains=chains, settings=settings, provenance=provenance)
    manifest['model_input'] = payload
    (destination / 'msa-inputs.json').write_text(json.dumps(manifest, sort_keys=True, indent=2))
    return manifest


def materialize_protenix_inputs(source: Path, output_json: Path, settings: dict) -> Path:
    from prepare_protenix_msa import iter_protein_chains
    manifest = json.loads((source / 'msa-inputs.json').read_text())
    payload = copy.deepcopy(manifest['model_input'])
    sequences = {f'{task}:{index}': chain['sequence'] for task, index, chain in iter_protein_chains(payload)}
    inline_ids = {f'{task}:{index}' for task, index, chain in iter_protein_chains(payload)
                  if any(chain.get(key) is not None for key in ('unpairedMsa', 'pairedMsa'))}
    artifact_ids = {item['chain_id'] for item in manifest['artifacts']}
    sequences = {key: value for key, value in sequences.items() if key not in inline_ids or key in artifact_ids}
    paths = resolve_alignments(source, manifest, sequences=sequences, settings=settings)
    for task, index, chain in iter_protein_chains(payload):
        for role, key in [('paired', 'pairedMsaPath'), ('unpaired', 'unpairedMsaPath')]:
            path = paths.get((f'{task}:{index}', role))
            if path is not None:
                chain[key] = str(path)
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(payload, indent=2))
    return output_json


def prepare_remote_protenix_inputs(params: dict, destination: Path) -> dict:
    """Called by launch preparation with native compiled inputs before transport.

    Explicit native alignments or provider/settings-qualified API cache entries
    are packaged here. Legacy query-only caches cannot establish API identity.
    """
    import os
    import tempfile
    from prepare_protenix_msa import load_native_protenix_input
    payload = load_native_protenix_input(params)
    destination.parent.mkdir(parents=True, exist_ok=True)
    configured = os.environ.get('BMS_MSA_CONTROLLER_CONFIG')
    config = Path(configured) if configured else None
    with tempfile.TemporaryDirectory(prefix='.msa-input-', dir=destination.parent) as scratch:
        scratch = Path(scratch)
        # Query-only legacy caches are not provider/settings-qualified inputs.
        input_json = scratch / 'input.json'
        input_json.write_text(json.dumps(payload))
        system_keys = {'msa_cache_dir', 'msa_local_db', 'protenix_container_path',
                       'protenix_model_dir', 'protenix_download_cache_dir',
                       'protenix_gpu_count', 'boltz_gpu_count', 'esmfold2_gpu_count',
                       'colabfold_cuda_container_path', 'colabfold_cuda_weights'}
        settings = {key: value for key, value in params.items()
                    if key.startswith(('msa_', 'protenix_', 'colabfold_'))
                    and not key.startswith('colabfold_cuda_')
                    and key not in system_keys}
        return prepare_protenix_inputs(config, input_json, destination, settings)


def prepare_model_msa(*, sequences: list[str], params: dict) -> dict:
    """All model adapters share the same provider client and persistent cache."""
    from biomodstack_msa_api import prepare_msa
    from services.msa_provider_setup import (
        cache_root, credential_file, provider_settings, selected_provider,
    )
    from biomodstack_msa_api import MSACacheMiss
    from services.msa_provider_setup import controller_config_path
    from biomodstack_msa_controller import prepare
    provider = selected_provider(params)
    arguments = dict(sequences=sequences, provider=provider,
                     settings=provider_settings(params), cache_root=cache_root(),
                     credential_file=None)
    # Replay is always first: neither keys nor egress qualification authorize
    # already verified input bytes. Only the explicit cache-miss error proceeds.
    try:
        return prepare_msa(**arguments, cache_only=True)
    except MSACacheMiss:
        if params.get('msa_cache_only') in (True, 'true', '1', 1):
            raise
    if provider == 'colabfold_api':
        request = {**arguments, 'cache_root': str(arguments['cache_root'])}
        return prepare(controller_config_path(), request,
                       lambda: prepare_msa(**arguments), resume_same_request=True)
    arguments['credential_file'] = credential_file()
    return prepare_msa(**arguments)

def replay_model_msa(*, sequences: list[str], params: dict) -> dict:
    """Use the native provider cache without credentials or submission."""
    return prepare_model_msa(sequences=sequences, params={**params, 'msa_cache_only': True})


def _protenix_paired_headers(data: bytes) -> bytes:
    """Pinned Protenix bd54a05 native row-group header convention.

    colab_request_utils.py:327-336 encodes paired row indices in UniRef
    headers for get_species_ids. These are native opaque pairing groups,
    not claims of biological taxonomy. Raw provider bytes remain cached.
    """
    lines = []
    row = -1
    for line in data.decode('ascii').splitlines():
        if line.startswith('>'):
            row += 1
            if row == 0:
                line = '>query'
            else:
                parts = line[1:].split('\t')
                parts[0] = f'{parts[0]}_{row}/'
                line = '>' + '\t'.join(parts) + f'_{row}'
        lines.append(line)
    return ('\n'.join(lines) + '\n').encode('ascii')


def prepare_protenix_inputs(config_path: Path | None, input_json: Path, destination: Path, settings: dict, *, policy_model: str = 'protenix') -> dict:
    """Package supplied inputs or cached API alignments; no inference install.

    The legacy positional config_path is retained for caller compatibility, not
    used as a fabricated runtime/egress qualification. Provider configuration is
    deployment-owned via the shared setup boundary.
    """
    from prepare_protenix_msa import load_json, all_protein_chains_have_msa, iter_protein_chains
    effective = apply_msa_policy(policy_model, settings)
    payload = load_json(input_json)
    if all_protein_chains_have_msa(payload):
        return export_protenix_inputs(payload, destination, effective, {'backend': 'supplied'})
    if effective.get('protenix_use_msa') in (False, 'false', 0):
        raise ValueError('Preparation cannot search for no-MSA requests')
    if effective.get('protenix_msa_backend') in {'none', 'esm'}:
        raise ValueError('Non-search Protenix backend must use its model compiler')
    from biomodstack_msa_api import validate_settings
    from services.msa_provider_setup import selected_provider, provider_settings
    from biomodstack_boltz_msa import a3m_rows
    from biomodstack_msa_handoff import verified_provider_a3m
    import tempfile
    provider = selected_provider(effective)
    tasks = {}
    for task, index, chain in iter_protein_chains(payload):
        tasks.setdefault(task, []).append((index, chain))
    if not tasks:
        raise ValueError('MSA preparation requires protein chains')
    scientific = validate_settings(provider, provider_settings(effective))
    destination.parent.mkdir(parents=True, exist_ok=True)
    receipts = []
    with tempfile.TemporaryDirectory(prefix='.native-pairing-', dir=destination.parent) as scratch:
        for task, roster in tasks.items():
            if all_protein_chains_have_msa([payload[task]]):
                continue
            chains = [chain for _, chain in roster]
            # Supplied paired groups have no provider-operation identity. Joining
            # them to newly generated rows would invent cross-source pairing.
            supplied = [chain for chain in chains if chain.get('pairedMsaPath') or chain.get('unpairedMsaPath')
                        or any(chain.get(key) is not None for key in ('pairedMsa', 'unpairedMsa'))]
            if supplied and (scientific['pairing_mode'] != 'unpaired'
                             or any(chain.get('pairedMsaPath') for chain in supplied)):
                raise ValueError('Cannot combine supplied and generated paired groups without shared pairing identity')
            missing = [chain for chain in chains if chain not in supplied]
            distinct = len({chain['sequence'] for chain in missing})
            task_mode = scientific['pairing_mode']
            task_params = effective
            pairing_note = None
            if provider == 'colabfold_api' and task_mode != 'unpaired' and distinct < 2:
                # Protenix pairs only when >1 distinct protein sequence exists
                # (msa_featurizer need_pairing); a homomer's paired rows are unused.
                task_mode = 'unpaired'
                task_params = {**effective, 'colabfold_pairing_mode': 'unpaired'}
                pairing_note = 'not_applicable_single_protein_entity'
            result = prepare_model_msa(sequences=[chain['sequence'] for chain in missing], params=task_params)
            seen = set()
            paired_depths = {}
            for artifact in result['artifacts']:
                index, role = artifact['chain_index'], artifact['role']
                if type(index) is not int or not 0 <= index < len(missing):
                    raise ValueError('MSA provider returned an invalid chain identity')
                key = {'unpaired': 'unpairedMsaPath', 'paired': 'pairedMsaPath'}.get(role)
                if key is None or (index, role) in seen:
                    raise ValueError('MSA provider returned a duplicate or invalid alignment role')
                seen.add((index, role))
                data = verified_provider_a3m(artifact, missing[index]['sequence'])
                if role == 'paired':
                    paired_depths[index] = len(a3m_rows(data))
                    if result['provider'] == 'colabfold_api':
                        data = _protenix_paired_headers(data)
                # Export reads paths: give it the verified snapshot, not the cache name.
                path = Path(scratch) / f'task-{task}-chain-{index}-{role}.a3m'
                path.write_bytes(data)
                missing[index][key] = str(path)
            if paired_depths and (set(paired_depths) != set(range(len(missing)))
                                  or len(set(paired_depths.values())) != 1):
                raise ValueError('Paired alignments require equal row counts for every native task chain')
            mode = task_mode
            roles = {'paired', 'unpaired'} if mode == 'unpaired_paired' else {mode}
            if seen != {(index, role) for index in range(len(missing)) for role in roles}:
                raise ValueError('MSA provider result does not cover requested chain roles')
            paired_receipt = None
            paired_provider = effective.get('msa_paired_provider')
            if paired_provider and distinct < 2:
                pairing_note = 'not_applicable_single_protein_entity'
            elif paired_provider:
                # Unpaired depth and paired row groups are independent Protenix
                # inputs; only the paired role needs one shared provider operation.
                if len(missing) != distinct or any(c.get('pairedMsaPath') for c in missing):
                    raise ValueError('Separate paired provider requires one entry per distinct chain')
                paired = prepare_model_msa(sequences=[c['sequence'] for c in missing], params={
                    'msa_provider': paired_provider, 'colabfold_pairing_mode': 'paired',
                    'colabfold_use_env': effective.get('colabfold_use_env', True),
                    'colabfold_use_filter': effective.get('colabfold_use_filter', True),
                    'colabfold_pairing_strategy': effective.get('colabfold_pairing_strategy', 'greedy')})
                depths = {}
                for artifact in paired['artifacts']:
                    index = artifact['chain_index']
                    if artifact['role'] != 'paired' or type(index) is not int or not 0 <= index < len(missing) or index in depths:
                        raise ValueError('Paired provider returned an invalid chain identity or role')
                    data = verified_provider_a3m(artifact, missing[index]['sequence'])
                    depths[index] = len(a3m_rows(data))
                    data = _protenix_paired_headers(data)
                    path = Path(scratch) / f'task-{task}-chain-{index}-paired.a3m'
                    path.write_bytes(data)
                    missing[index]['pairedMsaPath'] = str(path)
                if set(depths) != set(range(len(missing))) or len(set(depths.values())) != 1:
                    raise ValueError('Paired alignments require equal row counts for every native task chain')
                paired_receipt = {**paired['provenance'], 'backend': paired['provider'],
                                  'request_digest': paired['request_digest'], 'cache_hit': paired['cache_hit'],
                                  'paired_conversion': 'protenix-bd54a05-native-row-group-headers-v1'}
            receipts.append({**result['provenance'], 'backend': result['provider'],
                             'task_index': task, 'task_name': payload[task].get('name'),
                             'request_digest': result['request_digest'], 'cache_hit': result['cache_hit'],
                             'paired_conversion': 'protenix-bd54a05-native-row-group-headers-v1'
                                 if paired_depths and result['provider'] == 'colabfold_api' else None,
                             'pairing_note': pairing_note, 'paired_provider_receipt': paired_receipt})
        provenance = receipts[0] if len(receipts) == 1 else {
            'backend': provider, 'task_receipts': receipts,
            'cache_hit': all(receipt['cache_hit'] for receipt in receipts)}
        return export_protenix_inputs(payload, destination, effective, provenance)
