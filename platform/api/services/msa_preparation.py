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
                       'colabfold_cuda_container_path', 'colabfold_cuda_weights',
                       'msa_prefetch_first'}
        settings = {key: value for key, value in params.items()
                    if key.startswith(('msa_', 'protenix_', 'colabfold_'))
                    and not key.startswith('colabfold_cuda_')
                    and key not in system_keys}
        return prepare_protenix_inputs(config, input_json, destination, settings)


_INFLIGHT_PROVIDER_POLLS_LOCK = __import__('threading').Lock()
_INFLIGHT_PROVIDER_POLLS: dict[tuple[str, str], float] = {}
_INFLIGHT_POLL_TTL_SECONDS = 45.0


def _msa_state_root() -> Path:
    import os
    return Path(os.environ.get(
        'BMS_MSA_API_STATE_ROOT',
        str(Path.home() / '.cache/biomodstack/msa-api-controller'),
    ))


def _msa_active_path(provider: str) -> Path:
    return _msa_state_root() / f'{provider}-active.json'


def _read_active_bindings(provider: str) -> dict[str, dict]:
    """Read legacy single-slot or multi-slot active.json into {digest: binding}."""
    active = _msa_active_path(provider)
    if not active.exists():
        return {}
    try:
        data = json.loads(active.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    if isinstance(data.get('bindings'), dict):
        result: dict[str, dict] = {}
        for key, value in data['bindings'].items():
            if isinstance(key, str) and isinstance(value, dict) and value.get('request_digest') == key:
                result[key] = value
        return result
    if isinstance(data.get('request_digest'), str):
        return {data['request_digest']: data}
    return {}


def _read_polling_state_for_binding(provider: str, binding: dict) -> dict | None:
    """Return state ONLY when binding points to a durable polling ticket with remote_id."""
    digest = binding.get('request_digest')
    cache_entry = binding.get('cache_entry')
    role = binding.get('role')
    if not (isinstance(digest, str) and isinstance(cache_entry, str) and isinstance(role, str)):
        return None
    entry_path = Path(cache_entry)
    state_path = entry_path / 'state.json'
    if not state_path.exists():
        return None
    try:
        state = json.loads(state_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict) or state.get('request_digest') != digest:
        return None
    ticket = (state.get('tickets') or {}).get(role)
    if not isinstance(ticket, dict):
        return None
    # Only durable remote-ID polling tickets may be waited on or drained.
    # Ambiguous submitting tickets (no durable remote_id) must keep failing closed.
    if ticket.get('phase') != 'polling' or not isinstance(ticket.get('remote_id'), str) or not ticket.get('remote_id'):
        return None
    identity = state.get('identity')
    if not isinstance(identity, dict) or identity.get('provider') != provider:
        return None
    return state


def _read_active_polling_tickets(provider: str) -> list[tuple[dict, dict]]:
    tickets: list[tuple[dict, dict]] = []
    for binding in _read_active_bindings(provider).values():
        state = _read_polling_state_for_binding(provider, binding)
        if state is not None:
            tickets.append((binding, state))
    return tickets


def _read_active_polling_ticket(provider: str) -> tuple[dict, dict] | None:
    """Return (binding, state) ONLY when active.json has a durable polling ticket."""
    tickets = _read_active_polling_tickets(provider)
    return tickets[0] if tickets else None


def _mark_provider_poll_inflight(provider: str, digest: str) -> None:
    import time
    with _INFLIGHT_PROVIDER_POLLS_LOCK:
        _INFLIGHT_PROVIDER_POLLS[(provider, digest)] = time.monotonic() + _INFLIGHT_POLL_TTL_SECONDS


def _clear_provider_poll_inflight(provider: str, digests: set[str]) -> None:
    with _INFLIGHT_PROVIDER_POLLS_LOCK:
        for digest in digests:
            _INFLIGHT_PROVIDER_POLLS.pop((provider, digest), None)


def _is_provider_poll_inflight(provider: str, digest: str) -> bool:
    import time
    from biomodstack_msa_api import is_digest_lock_held
    now = time.monotonic()
    with _INFLIGHT_PROVIDER_POLLS_LOCK:
        expires = _INFLIGHT_PROVIDER_POLLS.get((provider, digest), 0.0)
        if expires > now:
            return True
        if expires:
            _INFLIGHT_PROVIDER_POLLS.pop((provider, digest), None)
    return provider == 'neurosnap_api' and is_digest_lock_held(_msa_state_root(), provider, digest)


def _claim_orphan_poll_slot(provider: str, digest: str) -> bool:
    """Atomically claim draining ownership for an orphaned polling ticket."""
    import time
    from biomodstack_msa_api import is_digest_lock_held
    if provider == 'neurosnap_api' and is_digest_lock_held(_msa_state_root(), provider, digest):
        return False
    now = time.monotonic()
    with _INFLIGHT_PROVIDER_POLLS_LOCK:
        expires = _INFLIGHT_PROVIDER_POLLS.get((provider, digest), 0.0)
        if expires > now:
            return False
        _INFLIGHT_PROVIDER_POLLS[(provider, digest)] = now + _INFLIGHT_POLL_TTL_SECONDS
        return True


def _own_msa_request_digests(sequences: list[str], provider: str, settings: dict) -> set[str]:
    from biomodstack_msa_api import MSAClient
    client = MSAClient()
    try:
        if provider == 'neurosnap_api' and isinstance(sequences, list) and len(sequences) > 1:
            return {client._identity([seq], provider, settings)[1] for seq in sequences}
        return {client._identity(sequences, provider, settings)[1]}
    except Exception:
        return set()


def _coordinate_active_provider_operation(*, provider: str, own_digests: set[str], credential_path: Path | None) -> None:
    """Coordinate bounded concurrent Neurosnap slots and safely drain orphaned polling tickets."""
    from biomodstack_msa_api import MSAAPIError, PendingMSA, neurosnap_max_concurrent, prepare_msa
    bindings = _read_active_bindings(provider)
    if not bindings:
        return
    if any(digest in bindings for digest in own_digests):
        return
    cap = neurosnap_max_concurrent() if provider == 'neurosnap_api' else 1
    if len(bindings) < cap:
        return
    # Capacity is full: look for an orphaned durable polling ticket to drain (GET only),
    # or wait if siblings are actively polling. Ambiguous submitting tickets stay fail-closed.
    other_polling = []
    any_live_sibling = False
    for active_digest, binding in bindings.items():
        if active_digest in own_digests:
            continue
        state = _read_polling_state_for_binding(provider, binding)
        if state is None:
            if _is_provider_poll_inflight(provider, active_digest):
                any_live_sibling = True
            continue
        if _is_provider_poll_inflight(provider, active_digest):
            any_live_sibling = True
            continue
        other_polling.append((active_digest, binding, state))
    for active_digest, binding, state in other_polling:
        if not _claim_orphan_poll_slot(provider, active_digest):
            any_live_sibling = True
            continue
        entry_path = Path(binding['cache_entry'])
        identity = state['identity']
        if entry_path.parent.name != provider or entry_path.name != active_digest:
            _clear_provider_poll_inflight(provider, {active_digest})
            continue
        orphan_cache_root = entry_path.parent.parent
        orphan_seqs = identity.get('sequences')
        orphan_settings = identity.get('settings')
        if not isinstance(orphan_seqs, list) or not isinstance(orphan_settings, dict):
            _clear_provider_poll_inflight(provider, {active_digest})
            continue
        try:
            prepare_msa(
                sequences=orphan_seqs,
                provider=provider,
                settings=orphan_settings,
                cache_root=orphan_cache_root,
                credential_file=credential_path if provider == 'neurosnap_api' else None,
            )
        except PendingMSA as exc:
            _mark_provider_poll_inflight(provider, active_digest)
            retry_after = (exc.operation or {}).get('retry_after_seconds', 3)
            raise PendingMSA(
                'draining pending provider operation before starting next request',
                operation={'provider': provider, 'retry_after_seconds': retry_after},
            ) from None
        except MSAAPIError:
            # If the orphaned remote ticket terminated cleanly, biomodstack_msa_api
            # has already cleared its slot; proceed when a slot is free.
            _clear_provider_poll_inflight(provider, {active_digest})
            if len(_read_active_bindings(provider)) >= cap:
                raise
            return
        else:
            _clear_provider_poll_inflight(provider, {active_digest})
            return
    if any_live_sibling:
        raise PendingMSA(
            'another provider operation is actively polling; serialized',
            operation={'provider': provider, 'retry_after_seconds': 3, 'max_concurrent': cap, 'active_count': len(bindings)},
        )


def prepare_model_msa(*, sequences: list[str], params: dict) -> dict:
    """All model adapters share the same provider client and persistent cache."""
    from biomodstack_msa_api import (
        MSACacheMiss, PendingMSA, ReconciliationRequired,
        is_public_colabfold_endpoint, prepare_msa,
    )
    from services.msa_provider_setup import (
        cache_root, credential_file, provider_settings,
        resolve_colabfold_endpoint, selected_provider,
    )
    from services.msa_provider_setup import controller_config_path
    from biomodstack_msa_controller import prepare
    provider = selected_provider(params)
    custom_endpoint = None
    if provider == 'colabfold_api':
        resolved_ep = resolve_colabfold_endpoint(params=params)
        if not is_public_colabfold_endpoint(resolved_ep):
            custom_endpoint = resolved_ep
    arguments = dict(sequences=sequences, provider=provider,
                     settings=provider_settings(params), cache_root=cache_root(),
                     credential_file=None)
    if custom_endpoint is not None:
        arguments['endpoint'] = custom_endpoint
    # Replay is always first: neither keys nor egress qualification authorize
    # already verified input bytes. Only the explicit cache-miss error proceeds.
    try:
        return prepare_msa(**arguments, cache_only=True)
    except MSACacheMiss:
        if params.get('msa_cache_only') in (True, 'true', '1', 1):
            raise
    own_digests = _own_msa_request_digests(sequences, provider, arguments['settings'])
    if provider == 'colabfold_api':
        if custom_endpoint is not None:
            return prepare_msa(**arguments)
        request = {**arguments, 'cache_root': str(arguments['cache_root'])}
        return prepare(controller_config_path(), request,
                       lambda: prepare_msa(**arguments), resume_same_request=True)
    cred_path = credential_file()
    arguments['credential_file'] = cred_path
    _coordinate_active_provider_operation(
        provider=provider,
        own_digests=own_digests,
        credential_path=cred_path,
    )
    try:
        result = prepare_msa(**arguments)
    except PendingMSA:
        for binding, _state in _read_active_polling_tickets(provider):
            if binding['request_digest'] in own_digests:
                _mark_provider_poll_inflight(provider, binding['request_digest'])
        raise
    except ReconciliationRequired as exc:
        if 'another provider operation is pending' in str(exc):
            other_polling = [
                b for b, _s in _read_active_polling_tickets(provider)
                if b['request_digest'] not in own_digests
            ]
            if other_polling:
                raise PendingMSA(
                    'another provider operation is actively polling; serialized',
                    operation={'provider': provider, 'retry_after_seconds': 3},
                ) from None
        raise
    _clear_provider_poll_inflight(provider, own_digests)
    return result


_DEFAULT_PREPARE_MODEL_MSA = prepare_model_msa


def prepare_model_msa_batch(
    *,
    sequences: list[str],
    params: dict,
    endpoint: str | None = None,
    batch_size: int | None = None,
    on_progress=None,
    cancel_event=None,
) -> dict:
    """Controller-side batched MSA pre-warming with public controller gating when required."""
    from biomodstack_msa_api import (
        MSACacheMiss, MSAPreparationInterrupted,
        is_public_colabfold_endpoint, prepare_msa, prepare_msa_batch,
    )
    from biomodstack_msa_controller import prepare as controller_prepare
    from services.msa_provider_setup import (
        cache_root, controller_config_path, credential_file, provider_settings,
        resolve_colabfold_batch_size_option, resolve_colabfold_endpoint, selected_provider,
    )

    provider = selected_provider(params)
    scientific = provider_settings(params)
    root = cache_root()

    if provider == 'neurosnap_api':
        return prepare_msa_batch(
            sequences=sequences,
            provider=provider,
            settings=scientific,
            cache_root=root,
            credential_file=credential_file(),
            batch_size=1,
            on_progress=on_progress,
            cancel_event=cancel_event,
        )

    resolved_endpoint = resolve_colabfold_endpoint(endpoint=endpoint, params=params)
    eff_batch_size, _, _ = resolve_colabfold_batch_size_option(
        params, endpoint=resolved_endpoint, batch_size=batch_size,
    )

    if not is_public_colabfold_endpoint(resolved_endpoint):
        return prepare_msa_batch(
            sequences=sequences,
            provider=provider,
            settings=scientific,
            cache_root=root,
            credential_file=None,
            endpoint=resolved_endpoint,
            batch_size=eff_batch_size,
            on_progress=on_progress,
            cancel_event=cancel_event,
        )

    # Public api.colabfold.com: check cache first without touching controller lock,
    # then run each missing chunk inside the resumable single-egress controller gate.
    unique_sequences = list(dict.fromkeys(sequences))
    results: dict[str, dict] = {}
    errors: dict[str, str] = {}
    missing: list[str] = []
    for seq in unique_sequences:
        try:
            results[seq] = prepare_msa(
                sequences=[seq],
                provider=provider,
                settings=scientific,
                cache_root=root,
                credential_file=None,
                cache_only=True,
            )
        except MSACacheMiss:
            missing.append(seq)

    cached_initial = len(results)
    total_unique = len(unique_sequences)

    def emit(*, completed_count: int, failed_count: int, in_flight: int,
             current_batch: int, total_batches: int, halted_reason: str | None = None):
        if on_progress is not None:
            on_progress({
                'provider': provider,
                'endpoint': resolved_endpoint,
                'batch_size': eff_batch_size,
                'total_unique': total_unique,
                'cached_initial': cached_initial,
                'completed': completed_count,
                'failed': failed_count,
                'in_flight': in_flight,
                'current_batch': current_batch,
                'total_batches': total_batches,
                'halted_reason': halted_reason,
            })

    if not missing:
        emit(completed_count=0, failed_count=0, in_flight=0, current_batch=0, total_batches=0)
        return {
            'provider': provider,
            'endpoint': resolved_endpoint,
            'batch_size': eff_batch_size,
            'total_unique': total_unique,
            'cached_initial': cached_initial,
            'completed': 0,
            'failed': 0,
            'cancelled': False,
            'halted_reason': None,
            'results': results,
            'errors': errors,
        }

    chunks = [missing[i:i + eff_batch_size] for i in range(0, len(missing), eff_batch_size)]
    total_batches = len(chunks)
    completed_count = 0
    cancelled = False
    halted_reason: str | None = None
    emit(completed_count=0, failed_count=0, in_flight=0, current_batch=0, total_batches=total_batches)

    for idx, chunk in enumerate(chunks):
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        emit(completed_count=completed_count, failed_count=len(errors),
             in_flight=len(chunk), current_batch=idx + 1, total_batches=total_batches)
        chunk_request = {
            'kind': 'colabfold_batch_v1',
            'provider': provider,
            'sequences': chunk,
            'settings': scientific,
            'cache_root': str(root),
        }
        try:
            chunk_res = controller_prepare(
                controller_config_path(),
                chunk_request,
                lambda _chunk=chunk: prepare_msa_batch(
                    sequences=_chunk,
                    provider=provider,
                    settings=scientific,
                    cache_root=root,
                    credential_file=None,
                    endpoint=resolved_endpoint,
                    batch_size=len(_chunk),
                    cancel_event=cancel_event,
                ),
                resume_same_request=True,
            )
        except MSAPreparationInterrupted:
            cancelled = True
            break
        except Exception as exc:
            msg = str(exc) or type(exc).__name__
            for seq in chunk:
                errors[seq] = msg
            halted_reason = msg
            emit(completed_count=completed_count, failed_count=len(errors),
                 in_flight=0, current_batch=idx + 1, total_batches=total_batches,
                 halted_reason=halted_reason)
            break

        results.update(chunk_res.get('results') or {})
        completed_count += int(chunk_res.get('completed') or 0)
        if chunk_res.get('errors'):
            errors.update(chunk_res['errors'])
            halted_reason = chunk_res.get('halted_reason') or next(iter(chunk_res['errors'].values()))
            emit(completed_count=completed_count, failed_count=len(errors),
                 in_flight=0, current_batch=idx + 1, total_batches=total_batches,
                 halted_reason=halted_reason)
            break
        if chunk_res.get('cancelled'):
            cancelled = True
            emit(completed_count=completed_count, failed_count=len(errors),
                 in_flight=0, current_batch=idx + 1, total_batches=total_batches)
            break
        emit(completed_count=completed_count, failed_count=len(errors),
             in_flight=0, current_batch=idx + 1, total_batches=total_batches)

    return {
        'provider': provider,
        'endpoint': resolved_endpoint,
        'batch_size': eff_batch_size,
        'total_unique': total_unique,
        'cached_initial': cached_initial,
        'completed': completed_count,
        'failed': len(errors),
        'cancelled': cancelled,
        'halted_reason': halted_reason,
        'results': results,
        'errors': errors,
    }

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
    raw_settings = dict(settings or {})
    requested_batch_size = None
    for batch_key in ('colabfold_batch_size', 'colabfold_api_batch_size', 'msa_batch_size'):
        raw_val = raw_settings.pop(batch_key, None)
        if requested_batch_size is None and raw_val not in (None, ''):
            requested_batch_size = raw_val
    raw_settings.pop('msa_prefetch_first', None)
    effective = apply_msa_policy(policy_model, raw_settings)
    payload = load_json(input_json)
    if all_protein_chains_have_msa(payload):
        return export_protenix_inputs(payload, destination, effective, {'backend': 'supplied'})
    if effective.get('protenix_use_msa') in (False, 'false', 0):
        raise ValueError('Preparation cannot search for no-MSA requests')
    if effective.get('protenix_msa_backend') in {'none', 'esm'}:
        raise ValueError('Non-search Protenix backend must use its model compiler')
    from biomodstack_msa_api import MSAAPIError, validate_settings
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
    # Multi-task ColabFold unpaired jobs: pre-warm all unique missing protein
    # sequences across all tasks in batched tickets so the per-task loop hits
    # 100% local cache instead of submitting N sequential tickets.
    prewarm_cache_hits: dict[str, bool] = {}
    if (len(tasks) > 1
            and provider == 'colabfold_api'
            and scientific['pairing_mode'] == 'unpaired'
            and effective.get('msa_cache_only') not in (True, 'true', '1', 1)
            and prepare_model_msa is _DEFAULT_PREPARE_MODEL_MSA):
        unique_missing: list[str] = []
        seen_missing: set[str] = set()
        for task, roster in tasks.items():
            if all_protein_chains_have_msa([payload[task]]):
                continue
            for _, chain in roster:
                if (chain.get('pairedMsaPath') or chain.get('unpairedMsaPath')
                        or any(chain.get(k) is not None for k in ('pairedMsa', 'unpairedMsa'))):
                    continue
                seq = chain['sequence']
                if seq not in seen_missing:
                    seen_missing.add(seq)
                    unique_missing.append(seq)
        if unique_missing:
            batch_params = {**effective}
            if requested_batch_size is not None:
                batch_params['colabfold_batch_size'] = requested_batch_size
            batch_result = prepare_model_msa_batch(sequences=unique_missing, params=batch_params)
            if batch_result.get('errors'):
                detail = batch_result.get('halted_reason') or next(iter(batch_result['errors'].values()))
                raise MSAAPIError(detail)
            for seq, seq_res in (batch_result.get('results') or {}).items():
                prewarm_cache_hits[seq] = bool(seq_res.get('cache_hit', True))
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
            task_cache_hit = bool(result['cache_hit'])
            if prewarm_cache_hits:
                task_cache_hit = task_cache_hit and all(
                    prewarm_cache_hits.get(chain['sequence'], True) for chain in missing
                )
            receipts.append({**result['provenance'], 'backend': result['provider'],
                             'task_index': task, 'task_name': payload[task].get('name'),
                             'request_digest': result['request_digest'], 'cache_hit': task_cache_hit,
                             'paired_conversion': 'protenix-bd54a05-native-row-group-headers-v1'
                                 if paired_depths and result['provider'] == 'colabfold_api' else None,
                             'pairing_note': pairing_note, 'paired_provider_receipt': paired_receipt})
        provenance = receipts[0] if len(receipts) == 1 else {
            'backend': provider, 'task_receipts': receipts,
            'cache_hit': all(receipt['cache_hit'] for receipt in receipts)}
        return export_protenix_inputs(payload, destination, effective, provenance)
