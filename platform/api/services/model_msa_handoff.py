"""Controller-side native MSA packaging; provider I/O belongs to msa_preparation.

No model runtime or HTTP dependency is imported here. Supplied alignments and
explicit no-MSA modes never trigger a provider request.
"""
from __future__ import annotations

import copy
import json
import errno
import os
import stat
import tempfile
from pathlib import Path


def _publish_alignment(target: Path, data: bytes, *, retained_source: Path | None = None) -> None:
    """Publish a private name for a completed alignment, never a writable alias.

    Only this owner's completed operation files are supplied as retained_source.
    External/user/cache files retain the existing independent acquisition. Each
    replacement uses a new inode/name, so retry cannot truncate a sibling seal.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f'.{target.name}.', dir=target.parent)
    temporary = Path(name)
    try:
        os.close(fd)
        linked = False
        if retained_source is not None:
            source = retained_source.resolve()
            mode = source.stat().st_mode
            if stat.S_ISREG(mode) and not mode & 0o222:
                temporary.unlink()
                try:
                    os.link(source, temporary)
                    linked = True
                except OSError as exc:
                    if exc.errno != errno.EXDEV:
                        raise
                # Retain exact validated bytes if a legacy source changed.
                if linked and temporary.read_bytes() != data:
                    temporary.unlink()
                    linked = False
        if not linked:
            with temporary.open('wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.chmod(0o444)
        os.replace(temporary, target)
        directory_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)

from biomodstack_msa_handoff import digest
from biomodstack_boltz_msa import a3m_rows, validate_boltz_msa, write_paired_csv
from biomodstack_msa_handoff import verified_provider_a3m


def generated_msa_service_supported(service) -> bool:
    """Read-only resolver for the generated native consumer actually connected."""
    get = service.get if isinstance(service, dict) else lambda key: getattr(service, key, None)
    consumers = {
        'protenix:generated_msa': {
            'modules/antibody_batch.nf:BatchProtenixValidation',
            'modules/protenix.nf:ProtenixFromComplex',
            'modules/conformational_mapping_protenix.nf:CanonicalProtenixEnsemble',
            'modules/conformational_mapping_opendde.nf:CanonicalOpenDDEEnsemble',
            'modules/conformational_mapping_bioemu2.nf:PrepareBioEmu2Execution',
            'modules/conformational_mapping_confornets.nf:RunCanonicalConforNets'},
        'opendde:generated_msa': {
            'modules/antibody_batch.nf:BatchOpenDDEValidation',
            'modules/opendde.nf:OpenDDEPredict',
            'modules/opendde.nf:OpenDDEFromComplex',
            'modules/opendde_design.nf:OpenDDEDesignBackbone'},
    }
    return (get('state') == 'planned_from_generated_candidates'
            and get('provider') in {'colabfold_api', 'neurosnap_api'}
            and bool(consumers.get(get('logical_id') or '', set()).intersection(
                (get('authority') or '').split('; '))))


def _generated_policy_model(service):
    get = service.get if isinstance(service, dict) else lambda key: getattr(service, key, None)
    if (get('logical_id') or '') == 'opendde:generated_msa':
        return 'opendde'
    return 'protenix'


def generated_protenix_request(payload: list) -> list:
    """Validate the native generated roster without changing names/chains/science.

    This boundary carries generated sequences, not worker filesystem authority.
    Supplied alignments continue through the existing prepared-input path.
    """
    from prepare_protenix_msa import build_native_protenix_input, iter_protein_chains
    native = build_native_protenix_input(seeds=[], native_payload=payload)
    chains = list(iter_protein_chains(native))
    if not chains:
        raise ValueError('Generated MSA roster requires protein chains')
    for _, _, chain in chains:
        if any(chain.get(key) for key in ('pairedMsaPath', 'unpairedMsaPath', 'msa')):
            raise ValueError('Generated service cannot read worker supplied alignment paths')
        sequence = chain.get('sequence')
        if not isinstance(sequence, str) or not sequence or not sequence.isascii() or not sequence.isalpha() or not sequence.isupper():
            raise ValueError('Generated MSA requires exact native protein sequences')
    return native


def opendde_msa_settings(params: dict) -> dict:
    """Normalize and validate OpenDDE v2 controller MSA settings (no local search)."""
    from biomodstack_msa_policy import apply_msa_policy
    system_keys = {
        'msa_cache_dir', 'msa_local_db', 'opendde_container_path',
        'opendde_weights', 'opendde_prepared_msa_dir', 'opendde_prepared_msa_sha256',
        'opendde_cp_size', 'colabfold_cuda_container_path', 'colabfold_cuda_weights',
    }
    raw = {
        key: value for key, value in (params or {}).items()
        if key.startswith(('msa_', 'opendde_use_msa', 'opendde_msa_', 'colabfold_'))
        and not key.startswith('colabfold_cuda_')
        and key not in system_keys
    }
    backend = str(raw.get('opendde_msa_backend') or 'auto').strip().lower()
    if backend == 'local':
        raise ValueError('OpenDDE local MSA search is forbidden; use Neurosnap or ColabFold API controller preparation')
    if backend == 'neurosnap':
        backend = 'neurosnap_api'
    if backend not in {'auto', 'colabfold_api', 'neurosnap_api', 'none'}:
        raise ValueError(f'Unsupported opendde_msa_backend: {backend!r}')
    explicit_provider = raw.get('msa_provider')
    if explicit_provider is not None:
        norm_prov = str(explicit_provider).strip().lower()
        if norm_prov == 'neurosnap':
            norm_prov = 'neurosnap_api'
        if backend in {'colabfold_api', 'neurosnap_api'} and norm_prov != backend:
            raise ValueError(f'Conflicting opendde_msa_backend={backend!r} and msa_provider={explicit_provider!r}')
        raw['msa_provider'] = norm_prov
        if backend == 'auto' and norm_prov in {'colabfold_api', 'neurosnap_api'}:
            backend = norm_prov
    if backend in {'colabfold_api', 'neurosnap_api'}:
        raw['msa_provider'] = backend
    raw['opendde_msa_backend'] = backend
    return apply_msa_policy('opendde', raw)


def generated_opendde_request(payload: list) -> list:
    """Validate generated OpenDDE v2 roster without leaking worker paths."""
    from scripts.prepare_opendde_msa import build_native_opendde_input, iter_protein_chains
    native = build_native_opendde_input(seeds=[], native_payload=payload)
    chains = list(iter_protein_chains(native))
    if not chains:
        raise ValueError('Generated OpenDDE MSA roster requires protein chains')
    for _, _, chain in chains:
        if any(chain.get(key) for key in ('pairedMsaPath', 'unpairedMsaPath', 'msa')):
            raise ValueError('Generated service cannot read worker supplied alignment paths')
        sequence = chain.get('sequence')
        if not isinstance(sequence, str) or not sequence or not sequence.isascii() or not sequence.isalpha() or not sequence.isupper():
            raise ValueError('Generated OpenDDE MSA requires exact native protein sequences')
    return native


def export_opendde_inputs(payload: list, destination: Path, settings: dict, provenance: dict) -> dict:
    """Package supplied or provider-prepared OpenDDE v2 A3M alignments portably."""
    from biomodstack_msa_handoff import package_alignments
    from scripts.prepare_opendde_msa import all_protein_chains_have_msa, iter_protein_chains
    payload = copy.deepcopy(payload)
    if not all_protein_chains_have_msa(payload):
        raise ValueError('Prepared OpenDDE v2 input has missing protein alignments')
    chains = []
    for task, index, chain in iter_protein_chains(payload):
        for role, key in [('paired', 'pairedMsaPath'), ('unpaired', 'unpairedMsaPath')]:
            if chain.get(key):
                chains.append({
                    'chain_id': f'{task}:{index}',
                    'role': role,
                    'sequence': chain['sequence'],
                    'source': chain[key],
                })
                del chain[key]
        msa_block = chain.get('msa')
        if isinstance(msa_block, dict):
            pre = msa_block.pop('precomputed_msa_dir', None)
            if pre:
                pre_dir = Path(pre)
                non_pair = pre_dir / 'non_pairing.a3m'
                pair = pre_dir / 'pairing.a3m'
                if non_pair.is_file() and not any(c['chain_id'] == f'{task}:{index}' and c['role'] == 'unpaired' for c in chains):
                    chains.append({'chain_id': f'{task}:{index}', 'role': 'unpaired', 'sequence': chain['sequence'], 'source': str(non_pair)})
                if pair.is_file() and not any(c['chain_id'] == f'{task}:{index}' and c['role'] == 'paired' for c in chains):
                    chains.append({'chain_id': f'{task}:{index}', 'role': 'paired', 'sequence': chain['sequence'], 'source': str(pair)})
            if not msa_block:
                del chain['msa']
    manifest = package_alignments(destination, chains=chains, settings=settings, provenance=provenance)
    manifest['model_input'] = payload
    (destination / 'msa-inputs.json').write_text(json.dumps(manifest, sort_keys=True, indent=2), encoding='utf-8')
    return manifest


def _is_opendde_backbone_design(params: dict | None) -> bool:
    if not isinstance(params, dict):
        return False
    if str(params.get('mode') or '').strip().lower() == 'design_backbone':
        return True
    if str(params.get('pcad_backend') or params.get('generator') or '').strip().lower() == 'opendde_co':
        return True
    if params.get('pcad_opendde_co_settings_json') is not None or params.get('opendde_design_task') is not None:
        return True
    return False


def _merge_opendde_co_settings(params: dict) -> dict:
    merged = copy.deepcopy(params or {})
    nested = merged.get('pcad_opendde_co_settings_json') or merged.get('opendde_co_settings')
    if isinstance(nested, str) and nested.strip():
        try:
            nested = json.loads(nested)
        except Exception:
            nested = None
    if isinstance(nested, dict):
        for k, v in nested.items():
            if merged.get(k) is None and v is not None:
                merged[k] = copy.deepcopy(v)
    return merged


def load_opendde_msa_tasks(params: dict) -> list:
    if _is_opendde_backbone_design(params):
        from services.opendde_design_service import build_backbone_design_tasks
        from paths import resolve_allowed_path
        resolved_params = _merge_opendde_co_settings(params)
        for key in ('opendde_motif_structure_path', 'opendde_target_structure_path', 'opendde_target_ligand_sdf'):
            raw = str(resolved_params.get(key) or '').strip()
            if raw and not Path(raw).is_absolute():
                try:
                    resolved_params[key] = str(resolve_allowed_path(raw))
                except ValueError:
                    pass
        tasks, _ = build_backbone_design_tasks(resolved_params)
        return tasks
    from scripts.prepare_opendde_msa import load_native_opendde_input
    return load_native_opendde_input(params)


def prepare_opendde_inputs(input_json: Path, destination: Path, settings: dict) -> dict:
    """Controller-side OpenDDE v2 MSA packaging via Neurosnap or ColabFold API (never local)."""
    from biomodstack_msa_api import validate_settings
    from services.msa_provider_setup import selected_provider, provider_settings
    from services.msa_preparation import prepare_model_msa, _protenix_paired_headers
    from scripts.prepare_opendde_msa import all_protein_chains_have_msa, is_masked_protein_sequence, iter_protein_chains
    effective = opendde_msa_settings(settings)
    payload = json.loads(Path(input_json).read_text(encoding='utf-8'))
    if all_protein_chains_have_msa(payload):
        return export_opendde_inputs(payload, destination, effective, {'backend': 'supplied'})
    if effective.get('opendde_use_msa') in (False, 'false', 0) or effective.get('opendde_msa_backend') == 'none':
        raise ValueError('Preparation cannot search for no-MSA OpenDDE requests')
    provider = selected_provider(effective)
    if provider not in {'colabfold_api', 'neurosnap_api'}:
        raise ValueError(f'Unsupported OpenDDE controller MSA provider: {provider!r}')
    tasks = {}
    for task, index, chain in iter_protein_chains(payload):
        tasks.setdefault(task, []).append((index, chain))
    if not tasks:
        raise ValueError('OpenDDE MSA preparation requires protein chains')
    scientific = validate_settings(provider, provider_settings(effective))
    destination.parent.mkdir(parents=True, exist_ok=True)
    receipts = []
    saw_masked = False
    with tempfile.TemporaryDirectory(prefix='.opendde-pairing-', dir=destination.parent) as scratch:
        for task, roster in tasks.items():
            chains = [chain for _, chain in roster]
            supplied = [
                chain for chain in chains
                if chain.get('pairedMsaPath') or chain.get('unpairedMsaPath')
                or (isinstance(chain.get('msa'), dict) and chain['msa'].get('precomputed_msa_dir'))
                or any(chain.get(key) is not None for key in ('pairedMsa', 'unpairedMsa'))
            ]
            masked = [
                chain for chain in chains
                if chain not in supplied and is_masked_protein_sequence(str(chain.get('sequence') or ''))
            ]
            for m_idx, m_chain in enumerate(masked):
                saw_masked = True
                seq = str(m_chain.get('sequence') or '').strip()
                m_path = Path(scratch) / f'task-{task}-masked-{m_idx}-unpaired.a3m'
                m_path.write_text(f'>query{chr(10)}{seq}{chr(10)}', encoding='utf-8')
                m_chain['unpairedMsaPath'] = str(m_path)
            missing = [chain for chain in chains if chain not in supplied and chain not in masked]
            if not missing:
                continue
            if supplied and (scientific['pairing_mode'] != 'unpaired'
                             or any(chain.get('pairedMsaPath') for chain in supplied)):
                raise ValueError('Cannot combine supplied and generated paired groups without shared pairing identity')
            result = prepare_model_msa(sequences=[chain['sequence'] for chain in missing], params=effective)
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
                path = Path(scratch) / f'task-{task}-chain-{index}-{role}.a3m'
                path.write_bytes(data)
                missing[index][key] = str(path)
            if paired_depths and (set(paired_depths) != set(range(len(missing)))
                                  or len(set(paired_depths.values())) != 1):
                raise ValueError('Paired alignments require equal row counts for every native task chain')
            mode = scientific['pairing_mode']
            roles = {'paired', 'unpaired'} if mode == 'unpaired_paired' else {mode}
            if seen != {(index, role) for index in range(len(missing)) for role in roles}:
                raise ValueError('MSA provider result does not cover requested chain roles')
            receipts.append({
                **result['provenance'],
                'backend': result['provider'],
                'task_index': task,
                'task_name': payload[task].get('name'),
                'request_digest': result['request_digest'],
                'cache_hit': result['cache_hit'],
                'paired_conversion': 'opendde-v2-native-row-group-headers-v1'
                    if paired_depths and result['provider'] == 'colabfold_api' else None,
            })
        if not receipts:
            provenance = {'backend': 'masked_query_only' if saw_masked else 'supplied', 'cache_hit': True}
        elif len(receipts) == 1:
            provenance = receipts[0]
        else:
            provenance = {
                'backend': provider,
                'task_receipts': receipts,
                'cache_hit': all(receipt['cache_hit'] for receipt in receipts),
            }
        return export_opendde_inputs(payload, destination, effective, provenance)


def prepare_remote_opendde_inputs(params: dict, destination: Path) -> dict:
    """Compile OpenDDE v2 native input and package controller-prepared MSAs."""
    merged = _merge_opendde_co_settings(params)
    payload = load_opendde_msa_tasks(merged)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.opendde-msa-input-', dir=destination.parent) as scratch:
        input_json = Path(scratch) / 'input.json'
        input_json.write_text(json.dumps(payload), encoding='utf-8')
        return prepare_opendde_inputs(input_json, destination, merged)


def prepare_generated_msa(request: dict, destination: Path) -> str:
    """Controller-only adapter for an already declared native external service."""
    from component_runtime import canonical_bytes, digest as request_digest
    from services.msa_preparation import prepare_protenix_inputs
    import tempfile
    identity = request.get('request_id')
    original = {key: value for key, value in request.items() if key != 'request_id'}
    if not identity or request_digest(original) != identity:
        raise ValueError('Generated MSA request identity mismatch')
    service = request['service']
    if not generated_msa_service_supported(service):
        raise ValueError('Unsupported generated native service')
    policy_model = _generated_policy_model(service)
    payload = generated_opendde_request(request['native_input']) if policy_model == 'opendde' else generated_protenix_request(request['native_input'])
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix='.generated-roster-') as scratch:
        input_json = Path(scratch) / 'input.json'
        input_json.write_bytes(canonical_bytes(payload))
        if policy_model == 'opendde':
            manifest = prepare_opendde_inputs(input_json, destination, service['settings_json'])
        else:
            manifest = prepare_protenix_inputs(None, input_json, destination, service['settings_json'],
                                               policy_model=policy_model)
    manifest['external_service_request_id'] = identity
    path = destination / 'msa-inputs.json'
    path.write_text(json.dumps(manifest, sort_keys=True, indent=2))
    return digest(path.read_bytes())


def accept_generated_msa(runtime, request_id: str, manifest_sha256: str) -> dict:
    """Verify delivered bytes and native identities before ledger publication."""
    from component_runtime import ResultReference, file_identity
    from biomodstack_msa_handoff import hydrate_prepared_protenix_task
    from biomodstack_msa_policy import apply_msa_policy
    import re
    if not re.fullmatch('[0-9a-f]{64}', manifest_sha256):
        raise ValueError('Generated MSA manifest digest is invalid')
    request = runtime.external_service(request_id)
    source = runtime.artifact_root / 'external-services' / request_id / manifest_sha256
    manifest_path = source / 'msa-inputs.json'
    manifest = json.loads(manifest_path.read_bytes())
    policy_model = _generated_policy_model(request['service'])
    expected_settings = (
        opendde_msa_settings(request['service']['settings_json'])
        if policy_model == 'opendde'
        else apply_msa_policy(policy_model, request['service']['settings_json'])
    )
    if (manifest.get('external_service_request_id') != request_id
            or manifest.get('settings') != expected_settings
            or manifest.get('model_input') != request['native_input']):
        raise ValueError('Generated MSA roster/settings/request binding conflicts')
    hydrate_prepared_protenix_task(request['native_input'], source, manifest_sha256)
    sha, size = file_identity(manifest_path)
    reference = ResultReference(request_id, str(manifest_path.relative_to(runtime.artifact_root)), sha, size,
                                'bms.msa-inputs.v1')
    runtime.complete_external_service(request_id, reference)
    return runtime.external_service(request_id)['result']


async def await_controller_service_operation(task, check_fence, *, stop=None):
    """Join this operation on cancellation; a stopped ticket is not a refund."""
    import asyncio
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=0.2)
            await check_fence()
        result = await asyncio.shield(task)
        await check_fence()
        return result
    except BaseException:
        if stop is not None:
            stop.set()  # existing provider polling interruption/ticket authority
        else:
            task.cancel()  # transport owns process-group stop and join
        cleanup = asyncio.gather(task, return_exceptions=True)
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                continue
        cleanup.result()
        raise


async def prepare_generated_msa_on_controller(request, destination, check_fence):
    import asyncio
    import threading
    from biomodstack_msa_api import preparation_stop_scope
    await check_fence()
    stop = threading.Event()
    with preparation_stop_scope(stop):
        task = asyncio.create_task(asyncio.to_thread(prepare_generated_msa, request, destination))
    # Preserve PendingMSA's sanitized provider/ticket/backoff metadata for the
    # reconciliation owner to persist. A bare None loses the provider deadline.
    return await await_controller_service_operation(task, check_fence, stop=stop)


def enabled(value, default=False):
    return default if value is None else str(value).lower() in {'true', '1', 'yes', 'on'}


def native_alignments(result: dict, sequences: list[str], destination: Path, *, model_id: str = 'boltz2') -> list[Path]:
    """Verify cache artifacts; emit A3M or Boltz CSV with shared row-group keys.

    Paired role rows are already ordered by the shared provider. All chains
    must carry the same paired depth; never infer groups from FASTA labels.
    """
    paths = {}
    for artifact in result['artifacts']:
        index, role = artifact['chain_index'], artifact['role']
        if type(index) is not int or not 0 <= index < len(sequences):
            raise ValueError('Provider artifact chain index is invalid')
        if (index, role) in paths or role not in {'paired', 'unpaired'}:
            raise ValueError('Duplicate or invalid provider artifact role')
        data = verified_provider_a3m(artifact, sequences[index])
        destination.mkdir(parents=True, exist_ok=True)
        target = destination / f'chain-{index}-{role}.a3m'
        _publish_alignment(target, data)
        paths[index, role] = target.resolve()
    if any((index, 'unpaired') not in paths for index in range(len(sequences))):
        raise ValueError('Provider result lacks an unpaired alignment for a requested chain')
    (destination / 'provider-provenance.json').write_text(json.dumps({
        key: result.get(key) for key in ('provider', 'request_digest', 'provenance', 'cache_hit')
    }, sort_keys=True, indent=2))
    paired = {i: a3m_rows(p.read_bytes()) for (i, role), p in paths.items() if role == 'paired'}
    if paired and (len(paired) != len(sequences) or len({len(rows) for rows in paired.values()}) != 1):
        raise ValueError('Paired alignments require equal row counts for every requested chain')
    if any(len(rows) > 1 for rows in paired.values()):
        outputs = []
        for index in range(len(sequences)):
            target = destination / f'chain-{index}.csv'
            fd, name = tempfile.mkstemp(prefix=f'.{target.stem}.', suffix='.csv', dir=destination)
            os.close(fd)
            temporary = Path(name)
            try:
                write_paired_csv(temporary, paths[index, 'unpaired'].read_bytes(),
                                 paths[index, 'paired'].read_bytes(),
                                 deduplicates_paired=model_id == 'boltz_cp_experimental')
                with temporary.open('rb') as stream:
                    os.fsync(stream.fileno())
                temporary.chmod(0o444)
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
            outputs.append(target.resolve())
        (destination / 'pairing-groups.json').write_text(json.dumps({
            'schema': 'bms.boltz-row-groups.v1', 'key_semantics': 'provider-paired-row-index-not-taxonomy',
            'chain_indices': list(range(len(sequences))),
            'paired_rows': len(next(iter(paired.values()))) - 1,
        }, sort_keys=True, indent=2))
        return outputs
    return [paths[index, 'unpaired'] for index in range(len(sequences))]


def prepare_launch_msa(model_id: str, params: dict, destination: Path, *, native_invocation=None, roster=None) -> dict:
    """Return native launch parameters, calling the shared controller at most once.

    Invoked by BMS launch preparation before immutable bundle/input sealing.
    Protenix supplies its once-compiled native input roster here; its finalized
    invocation is reused. destination must be in managed input/result storage.
    """
    model_id = model_id.lower()
    effective = copy.deepcopy(params)
    is_opendde_co_design = (
        (model_id == 'opendde' and _is_opendde_backbone_design(effective))
        or (model_id == 'protein_modification_experimental' and _is_opendde_backbone_design(effective))
    )
    if native_invocation is not None and (model_id in {'protenix', 'opendde', 'boltz2', 'boltz_cp_experimental'} or is_opendde_co_design):
        if native_invocation.model_id != model_id:
            raise ValueError('MSA native invocation model mismatch')
        effective.update(copy.deepcopy(native_invocation.native_parameters))
        is_opendde_co_design = (
            (model_id == 'opendde' and _is_opendde_backbone_design(effective))
            or (model_id == 'protein_modification_experimental' and _is_opendde_backbone_design(effective))
        )
    if model_id == 'opendde' or is_opendde_co_design:
        merged = _merge_opendde_co_settings(effective)
        default_use_msa = not is_opendde_co_design
        default_backend = 'none' if is_opendde_co_design else 'auto'
        backend = str(merged.get('opendde_msa_backend') or default_backend).strip().lower()
        if backend == 'local':
            raise ValueError('OpenDDE local MSA search is forbidden; use Neurosnap or ColabFold API controller preparation')
        if not enabled(merged.get('opendde_use_msa'), default_use_msa) or backend == 'none':
            return effective
        if is_opendde_co_design:
            effective['opendde_use_msa'] = True
            effective['opendde_msa_backend'] = backend
        effective.setdefault('sequence_input', effective.get('sequence', ''))
        prepare_remote_opendde_inputs(effective, destination)
        effective['opendde_prepared_msa_dir'] = str(destination.resolve())
        effective['opendde_prepared_msa_sha256'] = digest((destination / 'msa-inputs.json').read_bytes())
        return effective
    if model_id == 'protenix':
        if not enabled(effective.get('protenix_use_msa'), True) or effective.get('protenix_msa_backend') in {'none', 'esm'}:
            return effective
        from services.msa_preparation import prepare_remote_protenix_inputs
        # Compiled complex/batch products take precedence in the shared native
        # adapter. Preserve their paths/names and the caller's request object.
        effective.setdefault('sequence_input', effective.get('sequence', ''))
        prepare_remote_protenix_inputs(effective, destination)
        effective['protenix_prepared_msa_dir'] = str(destination.resolve())
        effective['protenix_prepared_msa_sha256'] = digest((destination / 'msa-inputs.json').read_bytes())
        return effective
    if model_id not in {'boltz2', 'boltz_cp_experimental', 'esmfold2'}:
        return effective
    is_boltz = model_id in {'boltz2', 'boltz_cp_experimental'}
    if (model_id == 'boltz_cp_experimental'
            and effective.get('bcp_input_format', 'config_files') == 'config_files'
            and (effective.get('bcp_input_path') or effective.get('input_path'))):
        for config in fold_cp_config_files(Path(effective.get('bcp_input_path') or effective['input_path']), effective):
            fold_cp_config_proteins(config)
    if is_boltz and not enabled(params.get('boltz_use_msa')):
        return effective
    if not is_boltz:
        return prepare_esmfold2_msa(effective, destination)
    if model_id == 'boltz2' and (roster is not None or native_invocation is not None
            or effective.get('complex_json_path') or effective.get('sequence_batch_json_path')
            or ':' in str(effective.get('sequence_input') or effective.get('sequence') or '')):
        return prepare_boltz_roster(effective, destination, roster=roster,
            native_parameters=native_invocation.native_parameters if native_invocation is not None else None)
    components = effective.get('complex_components')
    if isinstance(components, str):
        components = json.loads(components)
    proteins = [c for c in (components or []) if c.get('type', 'protein') in {'protein', 'peptide'}]
    if model_id == 'boltz_cp_experimental' and (params.get('bcp_input_path') or params.get('input_path')):
        # Native config bundles need their actual chain roster, not a sequence guess.
        return prepare_boltz_cp_bundle(effective, destination)
    if proteins:
        missing = [c for c in proteins if not c.get('msa_path')]
        for c in proteins:
            if c.get('msa_path'):
                validate_boltz_msa(Path(c['msa_path']), c['sequence'])
    else:
        supplied = params.get('msa_path') or params.get('esmf_msa_path')
        sequence = str(params.get('sequence_input') or params.get('sequence') or '').strip()
        if supplied:
            validate_boltz_msa(Path(supplied), sequence)
            return effective
        missing = [{'sequence': sequence}]
    if missing:
        _validate_partial_group(proteins, missing, effective)
        sequences = [str(c['sequence']).strip() for c in missing]
        if any(not s or ':' in s for s in sequences):
            raise ValueError('MSA preparation requires explicit per-chain protein sequences')
        result = _prepare_boltz_msa(sequences, effective)
        paths = native_alignments(result, sequences, destination, model_id=model_id)
        for component, path in zip(missing, paths):
            component['msa_path'] = str(path)
    if proteins:
        effective['complex_components'] = components
    else:
        effective['msa_path' if is_boltz else 'esmf_msa_path'] = missing[0]['msa_path']
    return effective


def prepare_esmfold2_msa(params: dict, destination: Path) -> dict:
    """Fill missing native protein alignments through the shared hosted owner.

    Supplied inputs retain their original identity. Generated bytes receive a
    controller-owned scope/hash receipt; the owning Job persists it separately
    from requested science before bundle sealing and result publication.
    """
    effective = copy.deepcopy(params)
    if not enabled(effective.get('esmf_use_msa')):
        return effective
    if effective.get('core_protein_scientific_contract') != 1:
        raise ValueError('Hosted ESMFold2 MSA requires the current scientific contract')
    from biomodstack_msa_policy import apply_msa_policy
    effective = apply_msa_policy('esmfold2', effective)
    from services.msa_provider_setup import selected_provider, provider_settings
    from biomodstack_msa_api import validate_settings
    provider = selected_provider(effective)
    settings = validate_settings(provider, provider_settings(effective))
    if settings.get('pairing_mode', 'unpaired') != 'unpaired':
        raise ValueError('ESMFold2 accepts native per-chain A3M, not provider paired-row CSV; select unpaired')
    # Use the same native component representation as compile_workflow_request.
    components = effective.get('esmf_complex_components', effective.get('complex_components'))
    raw = effective.get('esmf_complex_components_json') or effective.get('complex_components_json')
    if components is not None and raw:
        raise ValueError('conflicting component sources')
    if raw:
        components = json.loads(raw)
    if isinstance(components, str):
        components = json.loads(components)
    document = components if isinstance(components, dict) else None
    if document is not None:
        components = document.get('components', document.get('sequences', []))
    if effective.get('pdb_sequence_path') or effective.get('esmf_pdb_sequence_path'):
        raise ValueError('Hosted ESMFold2 MSA requires explicit protein sequences, not a PDB sequence source')
    missing = []
    if components:
        if not isinstance(components, list):
            raise ValueError('complex_components must be a list')
        if effective.get('msa_path') or effective.get('esmf_msa_path'):
            raise ValueError('conflicting primary MSA and component-owned launch')
        for component in components:
            if component.get('type', 'protein') not in {'protein', 'peptide'}:
                continue
            if not component.get('msa_path') and 'msa' not in component:
                identity = component.get('id')
                if isinstance(identity, list) and identity and all(isinstance(value, str) and value for value in identity):
                    identity = str(identity)  # same component scope as the ESM runner
                if not isinstance(identity, str) or not identity:
                    raise ValueError('Hosted ESMFold2 MSA requires explicit unique component IDs')
                missing.append(('component:' + identity, component))
    else:
        if effective.get('msa_path') or effective.get('esmf_msa_path'):
            return effective
        sequence = effective.get('esmf_sequence') or effective.get('sequence_input') or effective.get('sequence')
        missing.append(('primary', {'sequence': sequence}))
    if not missing:
        return effective
    scopes = [scope for scope, _ in missing]
    sequences = [component.get('sequence') for _, component in missing]
    import re
    if len(set(scopes)) != len(scopes) or any(not isinstance(s, str) or not re.fullmatch('[A-Z]+', s) for s in sequences):
        raise ValueError('Hosted ESMFold2 MSA requires exact per-chain protein sequences')
    from services.msa_preparation import prepare_model_msa
    result = prepare_model_msa(sequences=sequences, params=effective)
    if any(a.get('role') != 'unpaired' for a in result['artifacts']):
        raise ValueError('ESMFold2 cannot silently discard provider paired alignment roles')
    paths = native_alignments(result, sequences, destination, model_id='esmfold2')
    sources = []
    for (scope, component), path in zip(missing, paths):
        component['msa_path'] = str(path)
        if scope.startswith('component:'):
            for key in ('msa_max_sequences', 'msa_remove_insertions'):
                if key in effective:
                    component.setdefault(key, effective[key])
        data = path.read_bytes()
        sources.append({'scope': scope, 'sha256': digest(data), 'size_bytes': len(data),
                        'sequence_sha256': digest(component['sequence'].encode())})
    if components:
        for key in ('esmf_complex_components_json', 'complex_components_json', 'esmf_complex_components'):
            effective.pop(key, None)
        effective['complex_components'] = components
        if document is not None:
            for key in ('covalent_bonds', 'distogram_conditioning'):
                if key in document:
                    effective.setdefault(key, document[key])
    else:
        effective['msa_path'] = missing[0][1]['msa_path']
    effective['esmf_msa_preparation'] = {
        'provider': provider, 'settings': settings, 'sources': sources,
        'request_digest': result['request_digest'], 'provenance': result.get('provenance'),
    }
    return effective


def _prepare_boltz_msa(sequences, params):
    from services.msa_preparation import prepare_model_msa
    from services.msa_provider_setup import boltz_provider_params
    return prepare_model_msa(sequences=sequences, params=boltz_provider_params(params))


def _validate_partial_group(proteins: list, missing: list, params: dict) -> None:
    if not proteins or not missing or len(missing) == len(proteins):
        return
    from biomodstack_msa_api import validate_settings
    from services.msa_provider_setup import selected_provider, provider_settings
    scientific = validate_settings(selected_provider(params), provider_settings(params))
    if scientific['pairing_mode'] != 'unpaired':
        raise ValueError('Cannot combine supplied and generated paired groups without shared pairing identity')


def _prepare_proteins(proteins, params, destination, *, model_id, base):
    """One native task is one provider pairing operation; empty is not supplied."""
    active = [p for p in proteins if p.get('msa') != 'empty']
    missing = [p for p in active if not p.get('msa')]
    _validate_partial_group(active, missing, params)
    for protein in active:
        if protein.get('msa'):
            source = Path(protein['msa'])
            source = source if source.is_absolute() else base / source
            validate_boltz_msa(source, protein['sequence'])
            protein['msa'] = str(source.resolve())
    receipt = {'backend': 'supplied'}
    if missing:
        sequences = [p['sequence'] for p in missing]
        if any(not s or ':' in s for s in sequences):
            raise ValueError('MSA preparation requires explicit per-chain protein sequences')
        result = _prepare_boltz_msa(sequences, params)
        paths = native_alignments(result, sequences, destination, model_id=model_id)
        for protein, path in zip(missing, paths):
            protein['msa'] = str(path)
        receipt = {key: result.get(key) for key in ('provider', 'request_digest', 'provenance', 'cache_hit')}
    return receipt


def _seal_native_alignment(protein, root):
    if protein.get('msa') == 'empty':
        return {'mode': 'empty'}
    source = Path(protein['msa'])
    data = validate_boltz_msa(source, protein['sequence'])
    sha = digest(data)
    relative = f'alignments/{sha}' + ('.csv' if source.suffix.lower() == '.csv' else '.a3m')
    target = root / relative
    # Only completed alignments from this preparation's operation owner are
    # shared. Supplied alignments (including read-only uploads) keep custody.
    retained = source if source.resolve().is_relative_to((root / 'operations').resolve()) else None
    _publish_alignment(target, data, retained_source=retained)
    return {'mode': 'artifact', 'path': relative, 'sha256': sha, 'size_bytes': len(data),
            'format': 'csv' if relative.endswith('.csv') else 'a3m',
            'sequence_sha256': digest(protein['sequence'].encode())}


def _boltz_roster(params):
    """Read compiler materializations, not a second request or argv compiler."""
    batch = params.get('sequence_batch_json_path')
    if batch:
        entries = json.loads(Path(batch).read_text())
        if not isinstance(entries, list) or not entries:
            raise ValueError('Empty native Boltz batch')
        tasks = []
        for entry in entries:
            if params.get('complex_batch_dir'):
                source = Path(entry['complex_json'])
                payload = json.loads(source.read_text())
                tasks.append({**entry, 'components': payload['components'], 'source_path': str(source)})
            else:
                # Same explicit-ID authority as normalizeProteinDesignSequenceBatchEntries.
                ids = [str(entry[k]).strip() if entry[k] is not None else ''
                       for k in ('producer_artifact_id', 'entry_id', 'id') if k in entry]
                if ids and (not all(ids) or len(set(ids)) != 1):
                    raise ValueError('Native sequence batch explicit IDs must agree')
                tasks.append({**copy.deepcopy(entry), 'name': ids[0] if ids else str(entry.get('name') or '').strip(),
                              'metadata': copy.deepcopy(entry)})
        return tasks
    source = params.get('complex_json_path')
    name = params.get('sequence_name') or ('complex_pred' if source else 'predicted')
    if source:
        task = {'name': name, 'components': json.loads(Path(source).read_text())['components'], 'source_path': source}
    elif params.get('complex_components'):
        components = params['complex_components']
        task = {'name': name, 'components': json.loads(components) if isinstance(components, str) else components}
    else:
        task = {'name': name, 'sequence': params.get('sequence_input') or params.get('sequence')}
    count = int(params.get('num_parallel_jobs', 1))
    if not 1 <= count <= 10000:
        raise ValueError('Boltz task count outside bound')
    return [{**copy.deepcopy(task), 'name': f'{name}_job{i}' if count > 1 else name} for i in range(count)]


def _boltz_task_proteins(task, params):
    """The native task's ordered protein/peptide chains and supplied MSA policy."""
    if 'components' in task:
        from scripts.lib.boltz_fidelity import component_copies
        proteins = []
        for index, component in enumerate(component_copies(task['components'])):
            kind = component.get('type', 'protein')
            if kind not in {'protein', 'peptide'}:
                continue
            sequence = component.get('sequence', '').upper()
            chain_id = component.get('id', 'A')
            # Explicit native empty/path/blank takes precedence over legacy
            # peptide defaults, exactly as the native YAML preparation owner.
            msa = (component['msa'] if 'msa' in component else
                   component.get('msa_path') or ('empty' if kind == 'peptide' and len(sequence) < 30 else None))
            proteins.append({'id': chain_id if isinstance(chain_id, list) else [chain_id],
                             'sequence': sequence, 'msa': msa, 'component_index': index})
        return proteins
    sequence = str(task.get('sequence') or '').strip()
    return [{'id': [chr(ord('A') + i)], 'sequence': s.strip(),
             'msa': params.get('msa_path')} for i, s in enumerate(sequence.split(':'))]


def prepare_boltz_roster(params, destination, *, roster=None, native_parameters=None):
    """Seal ordered task/chain artifacts; keep native input documents immutable."""
    import re
    tasks = copy.deepcopy(roster if roster is not None else _boltz_roster(params))
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 10000:
        raise ValueError('Invalid native Boltz task roster')
    names = [task.get('name') for task in tasks]
    if any(not isinstance(n, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', n) for n in names) or len(set(names)) != len(names):
        raise ValueError('Native Boltz task names must be safe and unique')
    sealed = []
    for task_index, task in enumerate(tasks):
        base = Path(task['source_path']).parent if task.get('source_path') else Path.cwd()
        proteins = _boltz_task_proteins(task, params)
        receipt = _prepare_proteins(proteins, params, destination / 'operations' / str(task_index), model_id='boltz2', base=base)
        chains = []
        for index, protein in enumerate(proteins):
            artifact = _seal_native_alignment(protein, destination)
            chains.append({**{k: v for k, v in protein.items() if k != 'msa'}, 'chain_index': index,
                           'logical_id': f'{task_index}:{index}', 'alignment': artifact})
        sealed.append({'name': task['name'], 'task_index': task_index, 'native_task': task,
                       'chains': chains, 'provenance': receipt})
    manifest = {'schema': 'bms.boltz-msa-inputs.v1', 'tasks': sealed,
                # Request-only defaults stay in provenance, not compiled science.
                'settings': boltz_msa_settings(params if native_parameters is None else native_parameters)}
    destination.mkdir(parents=True, exist_ok=True)
    path = destination / 'msa-inputs.json'
    path.write_text(json.dumps(manifest, sort_keys=True, indent=2))
    return {**params, 'boltz_prepared_msa_dir': str(destination.resolve()),
            'boltz_prepared_msa_sha256': digest(path.read_bytes())}


def boltz_msa_settings(params):
    """Scientific MSA settings, excluding existing launch-only transport bindings."""
    from component_runtime import _LAUNCH_BINDING_KEYS
    return {k: v for k, v in params.items()
            if k.startswith(('msa_', 'colabfold_', 'boltz_'))
            and not k.startswith('colabfold_cuda_')
            and k != 'boltz_gpu_count'
            and not k.endswith(('_path', '_dir')) and k not in _LAUNCH_BINDING_KEYS}


def fold_cp_msa_settings(params):
    return boltz_msa_settings(params)


def _fold_cp_native_config(source: Path) -> tuple[Path, Path]:
    """Fold-CP executes exactly one top-level YAML, even for directory input."""
    if source.is_dir():
        files = sorted(p for p in source.rglob('*') if p.suffix in {'.yaml', '.yml'})
        if len(files) != 1 or files[0].parent != source:
            raise ValueError('Boltz-CP config_files requires exactly one top-level YAML config; multiple or nested configs cannot be executed')
        return files[0], source
    if not source.is_file() or source.suffix not in {'.yaml', '.yml'}:
        raise ValueError('Boltz-CP config_files requires a native YAML config')
    return source, source.parent

def fold_cp_config_files(source: Path, params: dict) -> list[Path]:
    roster = params.get('sequence_batch_json_path')
    if not roster:
        return [_fold_cp_native_config(source)[0]]
    names = [row['name'] + '.yaml' for row in json.loads(Path(roster).read_bytes())]
    actual = {p.relative_to(source).as_posix() for p in source.rglob('*') if p.suffix in {'.yaml', '.yml'}}
    if (not names or len(set(names)) != len(names) or set(names) != actual
            or any(Path(name).name != name for name in names)):
        raise ValueError('Fold-CP batch config roster mismatch')
    return [source / name for name in names]


def fold_cp_config_proteins(source: Path) -> tuple[Path, dict, list[dict]]:
    """Inspect the one executable native config before any provider operation."""
    import yaml
    path, _ = _fold_cp_native_config(source)
    payload = yaml.safe_load(path.read_text())
    if not isinstance(payload, dict) or not isinstance(payload.get('sequences'), list):
        raise ValueError('Invalid native Boltz-CP config')
    proteins = []
    for entry in payload['sequences']:
        if not isinstance(entry, dict):
            raise ValueError('Invalid native Boltz-CP sequence entry')
        if 'protein' in entry:
            protein = entry['protein']
            if not isinstance(protein, dict) or not isinstance(protein.get('sequence'), str):
                raise ValueError('Invalid native Boltz-CP protein entry')
            proteins.append(protein)
    return path, payload, proteins


def fold_cp_msa_intent(params, input_roles):
    """Input preparation, not an MSA request for future prediction outputs."""
    from component_runtime import ExternalServiceIntent, canonical_bytes
    return ExternalServiceIntent('boltz_cp_experimental:msa', params.get('msa_provider'),
        'platform/api/services/model_msa_handoff.py:prepare_boltz_cp_bundle; '
        'platform/api/services/msa_preparation.py; modules/boltz_cp_experimental.nf:RunBoltzCPExperimental',
        canonical_bytes(fold_cp_msa_settings(params)), input_roles,
        ('boltz_cp_experimental:msa_artifacts',),
        'planned_from_native_inputs' if enabled(params.get('boltz_use_msa')) else 'disabled')


def bind_prepared_fold_cp_plan(invocation, supplied):
    """Verify the controller package against the once-compiled native inputs."""
    from dataclasses import replace
    from biomodstack_boltz_msa import resolve_boltz_config
    plan = invocation.execution_plan
    if plan is None:
        raise ValueError('Prepared Fold-CP MSA requires its selected execution plan')
    native = invocation.native_parameters
    root = Path(supplied['bcp_input_path'])
    output = Path(native['out_dir'])
    if (not root.is_absolute() or any(p.is_symlink() for p in (root, *root.parents))
            or not root.resolve().is_relative_to(output.resolve())):
        raise ValueError('Prepared MSA transport unavailable outside compiled job output')
    manifest_path = root / 'msa-inputs.json'
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError('Prepared MSA manifest must be a regular native input')
    sha = supplied['boltz_prepared_msa_sha256']
    if digest(manifest_path.read_bytes()) != sha:
        raise ValueError('Prepared Fold-CP MSA manifest digest mismatch')
    manifest = json.loads(manifest_path.read_bytes())
    if (manifest.get('schema') != 'bms.boltz-cp-msa-inputs.v1'
            or manifest.get('settings') != fold_cp_msa_settings(native)):
        raise ValueError('Prepared Fold-CP MSA schema/scientific settings mismatch')
    services = [s for s in plan.metadata.external_services if s.logical_id == 'boltz_cp_experimental:msa']
    identity = 'sha256:' + sha
    if len(services) != 1 or services[0].state == 'disabled':
        raise ValueError('Prepared Fold-CP MSA has no selected service')
    if services[0].operation_identity not in (None, identity):
        raise ValueError('Prepared MSA plan operation identity changed')
    records = manifest.get('configs', [])
    names = [r['path'] for r in records]
    actual = sorted(str(p.relative_to(root)) for p in root.rglob('*') if p.suffix in {'.yaml', '.yml'})
    source = Path(native['bcp_input_path'])
    files = fold_cp_config_files(source, native)
    if names != [p.name for p in files] or sorted(names) != actual:
        raise ValueError('Prepared Fold-CP native config roster mismatch')
    if services[0].operation_identity is None:
        expected = {str(p.relative_to(source)) if source.is_dir() else p.name: digest(p.read_bytes()) for p in files}
        if {r['path']: r['source_sha256'] for r in records} != expected:
            raise ValueError('Prepared Fold-CP native source identity mismatch')
        import yaml
        for path in files:
            name = str(path.relative_to(source)) if source.is_dir() else path.name
            original = yaml.safe_load(path.read_text())
            prepared = yaml.safe_load((root / name).read_text())
            for document in (original, prepared):
                for entry in document['sequences']:
                    if 'protein' in entry:
                        protein = entry['protein']
                        if protein.get('msa') != 'empty':
                            protein.pop('msa', None)
            if original != prepared:
                raise ValueError('Prepared Fold-CP native scientific input mismatch')
    for name in names:
        resolve_boltz_config(root / name, root=root, manifest_sha256=sha)
    authority = 'biomodstack_boltz_msa.py:resolve_boltz_config'
    return replace(plan, metadata=replace(plan.metadata,
        external_services=tuple(replace(s, state='prepared', operation_identity=identity)
            if s.logical_id == services[0].logical_id else s for s in plan.metadata.external_services),
        artifact_roles=tuple(replace(r, identity_authority=authority,
            native_declaration='msa-inputs.json@' + identity)
            if r.role_id == 'boltz_cp_experimental:msa_artifacts' else r for r in plan.metadata.artifact_roles)))


def prepare_boltz_cp_bundle(params: dict, destination: Path) -> dict:
    """Package each executable config, retaining file and chain identity."""
    import yaml
    if params.get('bcp_input_format', 'config_files') != 'config_files':
        return copy.deepcopy(params)
    source = Path(params.get('bcp_input_path') or params['input_path']).resolve()
    # Validate the complete roster before requesting even the first MSA.
    files = fold_cp_config_files(source, params)
    base = source if source.is_dir() else source.parent
    configs = []
    # Validate every declared config before any provider operation.
    for path in files:
        if not path.resolve().is_relative_to(base):
            raise ValueError('Boltz-CP config escapes input root')
        _, payload, proteins = fold_cp_config_proteins(path)
        configs.append((path, payload, proteins))
    records = []
    for index, (path, payload, proteins) in enumerate(configs):
        receipt = _prepare_proteins(proteins, params, destination / 'operations' / str(index),
                                    model_id='boltz_cp_experimental', base=path.parent)
        relative = path.relative_to(base) if source.is_dir() else Path(path.name)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        chains = []
        for chain_index, protein in enumerate(proteins):
            artifact = _seal_native_alignment(protein, destination)
            if artifact['mode'] != 'empty':
                import os
                protein['msa'] = os.path.relpath(destination / artifact['path'], target.parent)
            chains.append({'chain_index': chain_index, 'id': protein['id'], 'sequence': protein['sequence'],
                           'alignment': artifact})
        target.write_text(yaml.safe_dump(payload, sort_keys=False))
        records.append({'path': str(relative), 'source_sha256': digest(path.read_bytes()),
                        'sha256': digest(target.read_bytes()), 'chains': chains, 'provenance': receipt})
    manifest = {'schema': 'bms.boltz-cp-msa-inputs.v1', 'configs': records,
                'settings': fold_cp_msa_settings(params)}
    manifest_path = destination / 'msa-inputs.json'
    manifest_path.write_text(json.dumps(manifest, sort_keys=True, indent=2))
    return {**params, 'bcp_input_path': str(destination.resolve()),
            'boltz_prepared_msa_sha256': digest(manifest_path.read_bytes())}
