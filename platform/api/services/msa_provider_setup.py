"""Shared, non-submitting MSA provider setup and admission checks.

Provider credentials and cache roots are deployment-owned, never job settings.
Configured is not authenticated or scientifically accepted.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

from services.msa_provider_credentials import (
    PROVIDER_DESCRIPTORS, PROVIDER_IDS, credential_state,
    credential_file as _provider_credential_file,
    saved_endpoint as _provider_saved_endpoint,
    saved_endpoint_path as _provider_saved_endpoint_path,
)

PROVIDERS = PROVIDER_IDS
NEUROSNAP_FIELDS = frozenset({
    "msa_neurosnap_coverage_percent", "msa_neurosnap_identity_percent",
    "msa_neurosnap_max_sequences", "msa_neurosnap_force_uppercase",
    "msa_neurosnap_pad_sequences",
})


def _read_saved_colabfold_endpoint() -> str | None:
    """Read custom saved ColabFold endpoint if configured via msa_provider_credentials."""
    try:
        configured = _provider_saved_endpoint("colabfold_api")
    except (KeyError, ValueError, OSError):
        configured = None
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    try:
        path = _provider_saved_endpoint_path("colabfold_api")
        info = path.lstat()
        if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and not info.st_mode & 0o022 and 1 <= info.st_size <= 4096):
            value = path.read_text(encoding="ascii").strip()
            return value or None
    except (OSError, UnicodeError, KeyError, ValueError):
        return None
    return None


def resolve_colabfold_endpoint(
    *,
    endpoint: str | None = None,
    params: dict | None = None,
) -> str:
    """Resolve and validate the ColabFold-compatible MSA endpoint URL.

    Priority:
      1. explicit ``endpoint`` argument or ``params['colabfold_api_host']``
      2. saved custom endpoint for ``colabfold_api``
      3. ``BMS_COLABFOLD_API_URL`` environment variable
      4. default ``https://api.colabfold.com``
    """
    from biomodstack_msa_api import PUBLIC_COLABFOLD_ENDPOINT, validate_colabfold_endpoint

    candidate: str | None = None
    if endpoint is not None:
        if not isinstance(endpoint, str):
            raise ValueError("ColabFold endpoint must be a string")
        if endpoint.strip():
            candidate = endpoint.strip()
    if candidate is None and isinstance(params, dict):
        for key in ("colabfold_api_host", "colabfold_endpoint"):
            raw = params.get(key)
            if raw is not None:
                if not isinstance(raw, str):
                    raise ValueError(f"{key} must be a string")
                if raw.strip():
                    candidate = raw.strip()
                    break
    if candidate is None:
        candidate = _read_saved_colabfold_endpoint()
    if candidate is None:
        env_val = os.environ.get("BMS_COLABFOLD_API_URL", "").strip()
        if env_val:
            candidate = env_val
    if candidate is None:
        candidate = PUBLIC_COLABFOLD_ENDPOINT
    return validate_colabfold_endpoint(candidate)


def resolve_provider_endpoint(
    provider: str,
    *,
    endpoint: str | None = None,
    params: dict | None = None,
) -> str:
    """Resolve and validate the target endpoint for any supported MSA provider."""
    from biomodstack_msa_api import resolve_service_url
    if provider == "colabfold_api":
        return resolve_colabfold_endpoint(endpoint=endpoint, params=params)
    return resolve_service_url(provider, endpoint)


def resolve_colabfold_batch_size_option(
    params: dict | None = None,
    *,
    endpoint: str | None = None,
    batch_size: int | None = None,
) -> tuple[int, int, None]:
    """Return (effective, recommended, max_allowed) batch size for ColabFold requests."""
    from biomodstack_msa_api import resolve_colabfold_batch_size

    resolved_endpoint = resolve_colabfold_endpoint(endpoint=endpoint, params=params)
    chosen = batch_size
    if chosen is None and isinstance(params, dict):
        for key in ("colabfold_batch_size", "colabfold_api_batch_size", "msa_batch_size"):
            raw = params.get(key)
            if raw is not None and raw != "":
                if isinstance(raw, bool):
                    raise ValueError(f"{key} must be a positive integer")
                if isinstance(raw, str):
                    try:
                        chosen = int(raw.strip())
                    except ValueError:
                        raise ValueError(f"{key} must be a positive integer") from None
                elif isinstance(raw, int):
                    chosen = raw
                else:
                    raise ValueError(f"{key} must be a positive integer")
                break
    return resolve_colabfold_batch_size(resolved_endpoint, chosen)


def selected_provider(params: dict) -> str:
    from biomodstack_msa_policy import resolve_search_backend
    value = params.get("msa_provider")
    backend = params.get("protenix_msa_backend")
    if value is None and backend not in (None, "auto", "none", "esm"):
        value = backend
    provider = resolve_search_backend(value)
    if backend not in (None, "auto", "none", "esm") and resolve_search_backend(backend) != provider:
        raise ValueError("MSA provider and model backend selections disagree")
    return provider


def boltz_provider_params(params: dict) -> dict:
    # The native CSV writer needs both roles. Adapt its provider operation,
    # not the authored settings or other consumers of the shared cache.
    if params.get('colabfold_pairing_mode') == 'paired' and selected_provider(params) == 'colabfold_api':
        return {**params, 'colabfold_pairing_mode': 'unpaired_paired'}
    return params


def provider_settings(params: dict) -> dict:
    """Only provider scientific controls; local-search tuning is inapplicable.

System paths, model inference controls and secrets must not enter provider cache
identity or HTTP fields. Each provider validates its own closed settings schema.
"""
    aliases = {f"colabfold_{key}": key for key in (
        "use_env", "use_filter", "use_templates", "pairing_mode", "pairing_strategy")}
    # A shared launcher also carries transport/inference colabfold_* keys.
    # Only the five declared scientific aliases belong in provider identity.
    result = {aliases.get(key, key): value for key, value in params.items()
              if key in NEUROSNAP_FIELDS or key in aliases}
    # Nextflow argv parsing yields strings; restore the same typed identity as
    # browser/API JSON, rejecting unknown representations rather than truthiness.
    for key in ("use_env", "use_filter", "use_templates",
                "msa_neurosnap_force_uppercase", "msa_neurosnap_pad_sequences"):
        if key in result and isinstance(result[key], str):
            if result[key].lower() not in ("true", "false"):
                raise ValueError(f"Invalid boolean MSA setting: {key}")
            result[key] = result[key].lower() == "true"
    for key in ("msa_neurosnap_coverage_percent", "msa_neurosnap_identity_percent",
                "msa_neurosnap_max_sequences"):
        if key in result and isinstance(result[key], str):
            value = float(result[key])
            result[key] = int(value) if value.is_integer() else value
    # Other-provider defaults may coexist in a typed model request. They are
    # explicitly inapplicable, not sent as this provider's scientific controls.
    provider = selected_provider(params)
    return {key: value for key, value in result.items()
            if (key.startswith("msa_neurosnap_") if provider == "neurosnap_api"
                else not key.startswith("msa_neurosnap_"))}


def cache_root() -> Path:
    from paths import get_msa_cache_dir
    root = Path(get_msa_cache_dir())
    if not root.is_absolute():
        raise ValueError("Configured MSA cache root must be absolute")
    return root / "provider_api"


def credential_file() -> Path | None:
    """Neurosnap key file: BMS_NEUROSNAP_API_KEY_FILE first, then the key saved from the MSA hub."""
    return _provider_credential_file("neurosnap_api")


def controller_config_path() -> Path:
    """BMS_MSA_CONTROLLER_CONFIG when the deployment sets it, else the file the MSA hub writes."""
    value = os.environ.get('BMS_MSA_CONTROLLER_CONFIG')
    if value:
        if not Path(value).is_absolute():
            raise ValueError('BMS_MSA_CONTROLLER_CONFIG must be an absolute path')
        return Path(value)
    from biomodstack_msa_controller import default_controller_config_path
    return default_controller_config_path()


COLABFOLD_NOT_ENABLED = ('ColabFold searches are not enabled on this computer. Enable them in the MSA hub, '
                         'or run scripts/manage_msa_providers.py --enable-colabfold')


def controller_enabled() -> bool:
    from biomodstack_msa_controller import validate_controller_config
    try:
        validate_controller_config(controller_config_path())
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        return False
    return True


def _credential_configured() -> bool:
    return bool(credential_state("neurosnap_api")["configured"])


def _directory_blockers(label: str, root: Path, blockers: list[str]) -> None:
    """Inspect an owned root or its nearest existing parent; never create it."""
    if not root.is_absolute():
        blockers.append(f'{label} must be absolute')
        return
    if any(path.is_symlink() for path in (root, *root.parents)):
        blockers.append(f'{label} must not traverse symlinks')
        return
    if root.exists():
        info = root.stat()
        if not stat.S_ISDIR(info.st_mode):
            blockers.append(f'{label} must be a directory')
            return
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            blockers.append(f'{label} must be service-owned and not group/world writable')
    parent = root
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
        blockers.append(f'{label} parent is not writable by the service')


def provider_readiness() -> dict:
    """Inspect configuration without reading keys or making provider requests."""
    blockers: list[str] = []
    try:
        roots = [('MSA cache', cache_root()), ('MSA controller state', Path(os.environ.get(
            'BMS_MSA_API_STATE_ROOT', str(Path.home() / '.cache/biomodstack/msa-api-controller'))))]
        for label, root in roots:
            _directory_blockers(label, root, blockers)
    except (OSError, ValueError):
        blockers.append("MSA cache/controller state configuration is invalid")
    result = {}
    for provider in PROVIDERS:
        errors = list(blockers)
        configured = None
        if provider == "colabfold_api":
            from biomodstack_msa_api import MSAAPIError, is_public_colabfold_endpoint
            try:
                resolved_cf = resolve_colabfold_endpoint()
            except (MSAAPIError, ValueError) as exc:
                resolved_cf = None
                errors.append(str(exc))
            if resolved_cf is not None and is_public_colabfold_endpoint(resolved_cf):
                from biomodstack_msa_controller import validate_controller_config
                try:
                    config = validate_controller_config(controller_config_path())
                    _directory_blockers('ColabFold controller state', Path(config['state_dir']), errors)
                except (OSError, ValueError, RuntimeError, KeyError, TypeError):
                    errors.append(COLABFOLD_NOT_ENABLED)
        if provider == "neurosnap_api":
            try:
                configured = _credential_configured()
            except ValueError:
                configured = False
            if not configured:
                errors.append("Save a Neurosnap API key in the MSA hub, or configure BMS_NEUROSNAP_API_KEY_FILE as a readable private nonempty credential file")
        result[provider] = {
            "configured": not errors,
            "credential_configured": configured,
            "authentication": "not_checked" if provider == "neurosnap_api" else "not_required",
            "live_acceptance": "not_checked_by_setup",
            "blockers": errors,
        }
    return {"default_provider": "colabfold_api", "local_search_enabled": False,
            "submission_location": "controller", "cache_identity": "provider-query-effective-settings",
            "providers": result}


def provider_hub_items(readiness: dict | None = None) -> list[dict]:
    """One row per descriptor for the MSA hub. Never contains a key."""
    readiness = readiness if readiness is not None else provider_readiness()
    items = []
    for descriptor in PROVIDER_DESCRIPTORS:
        state = credential_state(descriptor.id)
        blockers = list(readiness["providers"].get(descriptor.id, {}).get("blockers") or [])
        items.append({
            "id": descriptor.id,
            "label": descriptor.label,
            "needs_key": descriptor.needs_key,
            "configured": bool(state["configured"]),
            "source": state["source"],
            "endpoint_configurable": descriptor.endpoint_env is not None,
            "needs_controller": descriptor.needs_controller,
            "controller_enabled": controller_enabled() if descriptor.needs_controller else False,
            "ready": not blockers,
            "message": "Ready" if not blockers else "; ".join(blockers),
        })
    return items


def preflight_msa_provider(model_id: str, params: dict) -> None:
    """Fail missing provider setup before queue insertion, never submit science."""
    from biomodstack_msa_policy import requires_msa_search
    if not requires_msa_search(model_id, params) and not _cache_only_search(model_id, params):
        return
    from biomodstack_msa_api import MSAAPIError, is_public_colabfold_endpoint, validate_settings
    provider = selected_provider(params)
    validate_settings(provider, provider_settings(params))
    resolved_endpoint = None
    if provider == "colabfold_api":
        try:
            resolved_endpoint = resolve_colabfold_endpoint(params=params)
        except MSAAPIError as exc:
            raise ValueError(str(exc)) from None
    observation = inspect_msa_cache(model_id, params)
    if observation['state'] == 'ready':
        return
    if params.get('msa_cache_only') in (True, 'true', '1', 1):
        if observation['state'] == 'miss':
            raise ValueError('MSA provider cache miss for native request roster')
        # Uncompiled input cannot be certified here; launch preparation remains
        # authoritative, but credentials cannot make a cache-only request ready.
        return
    if provider == "colabfold_api" and resolved_endpoint is not None and not is_public_colabfold_endpoint(resolved_endpoint):
        # Custom private ColabFold-compatible MSA endpoint (e.g. GCP MMseqs2-GPU)
        # does not require the public api.colabfold.com controller toggle, but still
        # verifies local cache/controller-state directory safety.
        blockers: list[str] = []
        try:
            roots = [('MSA cache', cache_root()), ('MSA controller state', Path(os.environ.get(
                'BMS_MSA_API_STATE_ROOT', str(Path.home() / '.cache/biomodstack/msa-api-controller'))))]
            for label, root in roots:
                _directory_blockers(label, root, blockers)
        except (OSError, ValueError):
            blockers.append("MSA cache/controller state configuration is invalid")
        if blockers:
            raise ValueError("; ".join(blockers))
        return
    readiness = provider_readiness()["providers"][provider]
    if not readiness["configured"]:
        raise ValueError("; ".join(readiness["blockers"]))


def inspect_msa_cache(model_id: str, params: dict) -> dict:
    """Read-only native task replay; no credential or provider submission."""
    from biomodstack_msa_policy import requires_msa_search
    if not requires_msa_search(model_id, params) and not _cache_only_search(model_id, params):
        return {'state': 'disabled'}
    from biomodstack_msa_api import MSACacheMiss, validate_settings
    from services.model_msa_handoff import (
        _boltz_roster, _boltz_task_proteins, fold_cp_config_files, fold_cp_config_proteins,
    )
    from services.msa_preparation import replay_model_msa
    import json
    import re
    provider = selected_provider(params)
    validate_settings(provider, provider_settings(params))
    # The native compiler expands authoring-time variants into distinct tasks.
    # An uncompiled batch cannot be certified from its placeholder chain.
    if params.get('sequence_batch_entries') and not params.get('sequence_batch_json_path'):
        return {'state': 'unresolved'}
    groups = []
    native_roster = False
    if model_id == 'boltz_cp_experimental' and params.get('bcp_input_format', 'config_files') == 'config_files' and (params.get('bcp_input_path') or params.get('input_path')):
        native_roster = True
        files = fold_cp_config_files(Path(params.get('bcp_input_path') or params['input_path']), params)
        groups = [[p['sequence'] for p in fold_cp_config_proteins(path)[2] if not p.get('msa')] for path in files]
    elif model_id == 'boltz2':
        native_roster = True
        groups = [[p['sequence'] for p in _boltz_task_proteins(task, params)
                   if p.get('msa') != 'empty' and not p.get('msa')]
                  for task in _boltz_roster(params)]
    elif model_id == 'protenix':
        from prepare_protenix_msa import load_native_protenix_input, iter_protein_chains
        if (params.get('complex_batch_dir') or params.get('complex_json_path')
                or params.get('sequence_batch_json_path') or params.get('sequence_input')
                or params.get('sequence')) and not params.get('complex_components'):
            payload = load_native_protenix_input({**params, 'sequence_input': params.get('sequence_input') or params.get('sequence')})
            native_roster = True
            tasks = {}
            for task, _, chain in iter_protein_chains(payload):
                if not (chain.get('pairedMsaPath') or chain.get('unpairedMsaPath')):
                    tasks.setdefault(task, []).append(chain['sequence'])
            groups = list(tasks.values())
    else:
        components = params.get('esmf_complex_components', params.get('complex_components'))
        raw = params.get('esmf_complex_components_json') or params.get('complex_components_json')
        if components is not None and raw:
            raise ValueError('conflicting component sources')
        if raw:
            components = json.loads(raw)
        if isinstance(components, str):
            components = json.loads(components)
        if components:
            groups = [[c['sequence'] for c in components if c.get('type', 'protein') in {'protein', 'peptide'} and not c.get('msa_path')]]
        elif params.get('sequence_input') or params.get('sequence') or params.get('esmf_sequence'):
            groups = [[params.get('esmf_sequence') or params.get('sequence_input') or params['sequence']]]
    groups = [group for group in groups if group]
    if not groups:
        return {'state': 'ready' if (params.get('msa_path') or params.get('esmf_msa_path')
                or native_roster) else 'unresolved'}
    if any(not isinstance(s, str) or not re.fullmatch('[A-Z]+', s) for group in groups for s in group):
        return {'state': 'unresolved'}
    request_params = boltz_provider_params(params) if model_id in {'boltz2', 'boltz_cp_experimental'} else params
    for group in groups:
        try:
            replay_model_msa(sequences=group, params=request_params)
        except MSACacheMiss:
            return {'state': 'miss'}
    return {'state': 'ready'}


def _cache_only_search(model_id: str, params: dict) -> bool:
    """Cache-only disables search egress, not native cache inspection."""
    from biomodstack_msa_policy import requires_msa_search
    return (params.get('msa_cache_only') in (True, 'true', '1', 1)
            and requires_msa_search(model_id, {**params, 'msa_cache_only': False}))
