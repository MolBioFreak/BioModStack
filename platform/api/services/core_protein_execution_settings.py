"""Compact path-free execution settings from hash-bound producer receipts."""
from __future__ import annotations
import hashlib
import importlib.util
import json
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, FiniteFloat

KEY = 'core_protein_execution_settings'
REQUEST_KEY = 'core_protein_requested_params'

class Closed(BaseModel):
    model_config = ConfigDict(extra='forbid')

Scalar = StrictBool | StrictInt | FiniteFloat | StrictStr | None

class Setting(Closed):
    key: Literal['seed','model_variant','local_files_only','num_loops','num_sampling_steps',
        'num_diffusion_samples','msa_format','msa_max_sequences','msa_remove_insertions',
        'pdb_include_dna_rna','chain_id','cdr_only','force_field','max_iterations',
        'energy_tolerance','restraint_mode','antibody_chain','fix_structure',
        'checkpoint','seeds','n_sample','n_step','n_cycle','dtype','use_msa','msa_backend',
        'use_tfg_guidance','tfg_rigid','need_atom_confidence','cp_size','kernel_mode',
        'low_memory','numeric_mode','triatt_kernel','trimul_kernel','use_template',
        'use_rna_msa','enable_cache','enable_fusion','enable_tf32','deterministic']
    scope: str = Field(min_length=1, max_length=160)
    requested: Scalar
    effective: Scalar
    origin: Literal['request','workflow_default','runner_default']

class Source(Closed):
    scope: str = Field(min_length=1, max_length=160)
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    size_bytes: int | None = Field(default=None, ge=0)

class ExecutionReceipt(Closed):
    model: Literal['esmfold2', 'opendde']
    artifact_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    settings: list[Setting]
    sources: list[Source]

class ExecutionSettings(Closed):
    status: Literal['ok','unavailable']
    reason: Literal['missing_execution_receipt','invalid_execution_receipt'] | None
    receipts: list[ExecutionReceipt]

ESM_KEYS = {'seed','model_variant','local_files_only','num_loops','num_sampling_steps',
    'num_diffusion_samples','msa_format','msa_max_sequences','msa_remove_insertions',
    'pdb_include_dna_rna','chain_id'}

OPENDDE_V2_CHECKPOINTS = ('opendde_v2', 'opendde_v2_co')
OPENDDE_WEIGHTS_LICENSE = 'OpenDDE-v2 Community License'
OPENDDE_KEYS = {
    'checkpoint', 'seeds', 'n_sample', 'n_step', 'n_cycle', 'dtype', 'use_msa',
    'msa_backend', 'use_tfg_guidance', 'tfg_rigid', 'need_atom_confidence',
    'cp_size', 'kernel_mode', 'low_memory', 'numeric_mode', 'triatt_kernel',
    'trimul_kernel', 'use_template', 'use_rna_msa', 'enable_cache',
    'enable_fusion', 'enable_tf32', 'deterministic',
}
OPENDDE_DEFAULTS = {
    'checkpoint': 'opendde_v2',
    'seeds': '101',
    'n_sample': 5,
    'n_step': 200,
    'n_cycle': 10,
    'dtype': 'bf16',
    'use_msa': True,
    'msa_backend': 'colabfold_api',
    'use_tfg_guidance': False,
    'tfg_rigid': None,
    'need_atom_confidence': True,
    'cp_size': 1,
    'kernel_mode': 'auto',
    'low_memory': False,
    'numeric_mode': 'default',
    'triatt_kernel': 'auto',
    'trimul_kernel': 'auto',
    'use_template': False,
    'use_rna_msa': False,
    'enable_cache': True,
    'enable_fusion': True,
    'enable_tf32': True,
    'deterministic': False,
}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _requested(original, model, key, scope):
    if scope.startswith('component:'):
        components = original.get('esmf_complex_components', original.get('complex_components', []))
        selected = [c for c in components if c.get('id') == scope.removeprefix('component:')]
        if len(selected) != 1:
            raise ValueError('ambiguous component request identity')
        component = selected[0]
        if (original.get('esmf_use_msa') is True and not component.get('msa_path')
                and component.get('type', 'protein') in ('protein', 'peptide')
                and key in ('msa_max_sequences', 'msa_remove_insertions') and key not in component):
            return key in original, original.get(key)
        return key in component, component.get(key)
    alias = 'esmf_' + key
    if alias in original and key in original and canonical(original[alias]) != canonical(original[key]):
        raise ValueError('conflicting request aliases')
    name = alias if alias in original else key
    return name in original, original.get(name)


def _esm_sources(original, effective, components, raw_sources, preparation=None):
    """Reconcile trusted inputs, executed paths and the complete staged inventory.

    Staged paths need not survive workflow cleanup; hashes remain producer byte
    evidence. Paths bind first-publication scope, never substitute for hashes.
    """
    required = {}
    generated = {}
    if preparation is not None:
        from services.msa_provider_setup import selected_provider, provider_settings
        from biomodstack_msa_api import validate_settings
        import hashlib
        if original.get('esmf_use_msa') is not True:
            raise ValueError('unrequested generated ESMFold2 MSA')
        provider = selected_provider(original)
        if (preparation.get('provider') != provider or preparation.get('settings') !=
                validate_settings(provider, provider_settings(original))):
            raise ValueError('generated MSA provider/settings differ from request')
        roster = {'primary': _requested(original, 'esmfold2', 'sequence', 'model')[1]}
        roster.update({'component:' + c['id']: c.get('sequence') for c in
            original.get('complex_components', original.get('esmf_complex_components', []))})
        for source in preparation.get('sources', []):
            scope = source.get('scope')
            sequence = roster.get(scope)
            if (scope in generated or not isinstance(sequence, str) or
                    source.get('sequence_sha256') != hashlib.sha256(sequence.encode()).hexdigest()):
                raise ValueError('generated MSA sequence/scope mismatch')
            generated[scope] = source
        if not generated:
            raise ValueError('empty generated MSA authority')

    def require(scope, used, requested):
        if scope in generated:
            if requested or not isinstance(used, str) or not used:
                raise ValueError('generated MSA replaced a supplied source or is missing')
            required[scope] = (None, used)
            return
        if bool(used) != bool(requested):
            raise ValueError('requested and executed source inventories differ')
        if used:
            if not isinstance(used, str) or not isinstance(requested, str):
                raise ValueError('invalid source path')
            if scope in required:
                raise ValueError('duplicate required source scope')
            required[scope] = (requested, used)

    for scope, key in [('primary', 'msa_path'), ('model', 'pdb_sequence_path')]:
        require(scope, effective.get(key), _requested(original, 'esmfold2', key, scope)[1])
    _, requested_components = _requested(original, 'esmfold2', 'complex_components', 'model')
    requested_components = requested_components or []
    if not isinstance(components, list) or not isinstance(requested_components, list):
        raise ValueError('invalid component source inventory')

    def indexed(items):
        result = {}
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not item['id'] or item['id'] in result:
                raise ValueError('ambiguous component source identity')
            result[item['id']] = item
        return result

    requested_by_id, used_by_id = indexed(requested_components), indexed(components)
    if requested_by_id.keys() != used_by_id.keys():
        raise ValueError('requested and executed component inventories differ')
    for identity, component in used_by_id.items():
        require('component:' + identity, component.get('msa_path'), requested_by_id[identity].get('msa_path'))
    if not isinstance(raw_sources, list):
        raise ValueError('invalid source inventory')
    seen = set()
    byte_identities = {}
    for source in raw_sources:
        if not isinstance(source, dict):
            raise ValueError('invalid source entry')
        scope = source.get('scope')
        if not isinstance(scope, str) or scope in seen or scope not in required:
            raise ValueError('duplicate or foreign source scope')
        seen.add(scope)
        if scope in generated:
            expected = generated[scope]
            if (source.get('used_path') != required[scope][1] or
                    (source.get('sha256'), source.get('size_bytes')) !=
                    (expected.get('sha256'), expected.get('size_bytes'))):
                raise ValueError('generated MSA bytes differ from controller authority')
        elif (source.get('requested_path'), source.get('used_path')) != required[scope]:
            raise ValueError('source paths differ from request or executed argv')
        if type(source.get('size_bytes')) is not int or source['size_bytes'] < 0:
            raise ValueError('missing or invalid source byte size')
        identity = (source.get('sha256'), source['size_bytes'])
        used = source['used_path']
        if used in byte_identities and byte_identities[used] != identity:
            raise ValueError('contradictory staged byte identity')
        byte_identities[used] = identity
    if seen != required.keys() or not generated.keys() <= seen:
        raise ValueError('missing required source identity')



def _parse_bool_flag(raw):
    if isinstance(raw, bool):
        return raw
    s = str(raw).strip().lower()
    if s in ('true', '1', 'yes', 'on'):
        return True
    if s in ('false', '0', 'no', 'off'):
        return False
    raise ValueError(f'invalid boolean execution flag: {raw!r}')


def _extract_opendde_cmd_flags(cmd):
    parsed = {}
    tfg_rigid = []
    tokens = list(cmd or [])
    i = 0
    while i < len(tokens):
        tok = str(tokens[i])
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if tok in ('-s', '--seeds') and nxt is not None:
            parsed['seeds'] = str(nxt); i += 2; continue
        if tok == '--sample' and nxt is not None:
            parsed['n_sample'] = int(nxt); i += 2; continue
        if tok == '--step' and nxt is not None:
            parsed['n_step'] = int(nxt); i += 2; continue
        if tok == '--cycle' and nxt is not None:
            parsed['n_cycle'] = int(nxt); i += 2; continue
        if tok == '--dtype' and nxt is not None:
            parsed['dtype'] = str(nxt); i += 2; continue
        if tok == '--use_msa' and nxt is not None:
            parsed['use_msa'] = _parse_bool_flag(nxt); i += 2; continue
        if tok == '--use_template' and nxt is not None:
            parsed['use_template'] = _parse_bool_flag(nxt); i += 2; continue
        if tok == '--use_rna_msa' and nxt is not None:
            parsed['use_rna_msa'] = _parse_bool_flag(nxt); i += 2; continue
        if tok == '--need_atom_confidence' and nxt is not None:
            parsed['need_atom_confidence'] = _parse_bool_flag(nxt); i += 2; continue
        if tok == '--use_tfg_guidance' and nxt is not None:
            parsed['use_tfg_guidance'] = _parse_bool_flag(nxt); i += 2; continue
        if tok == '--tfg_rigid' and nxt is not None:
            tfg_rigid.append(str(nxt)); i += 2; continue
        if tok == '--trimul_kernel' and nxt is not None:
            parsed['trimul_kernel'] = str(nxt); i += 2; continue
        if tok == '--triatt_kernel' and nxt is not None:
            parsed['triatt_kernel'] = str(nxt); i += 2; continue
        if tok == '--enable_cache' and nxt is not None:
            parsed['enable_cache'] = _parse_bool_flag(nxt); i += 2; continue
        if tok == '--enable_fusion' and nxt is not None:
            parsed['enable_fusion'] = _parse_bool_flag(nxt); i += 2; continue
        if tok == '--enable_tf32' and nxt is not None:
            parsed['enable_tf32'] = _parse_bool_flag(nxt); i += 2; continue
        if tok == '--deterministic' and nxt is not None:
            parsed['deterministic'] = _parse_bool_flag(nxt); i += 2; continue
        i += 1
    if tfg_rigid:
        parsed['tfg_rigid'] = ','.join(tfg_rigid)
    return parsed


def _normalize_opendde_scalar(key, value):
    if value is None:
        return None
    if key == 'tfg_rigid' and isinstance(value, (list, tuple)):
        items = [str(v).strip() for v in value if str(v).strip()]
        return ','.join(items) if items else None
    if key == 'seeds' and isinstance(value, (list, tuple)):
        return ','.join(str(v).strip() for v in value)
    if key == 'seeds' and isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return value


def _opendde_requested(original, key):
    alias = 'opendde_' + key
    has_alias = alias in original
    has_key = key in original
    if has_alias and has_key:
        va = _normalize_opendde_scalar(key, original[alias])
        vk = _normalize_opendde_scalar(key, original[key])
        if canonical(va) != canonical(vk):
            raise ValueError('conflicting request aliases')
    if has_alias:
        return True, _normalize_opendde_scalar(key, original[alias])
    if has_key:
        return True, _normalize_opendde_scalar(key, original[key])
    return False, None


def resolve_opendde_execution_settings(requested, manifest, *, artifact_sha256=None, sources=None):
    if not isinstance(manifest, dict):
        raise ValueError('OpenDDE execution manifest must be an object')
    req = dict(requested or {})
    for ck_key in ('opendde_checkpoint', 'checkpoint', 'model_version'):
        raw = req.get(ck_key)
        if raw is not None and ('v1' in str(raw).strip().lower() or str(raw).strip().lower() in ('opendde', 'opendde_abag')):
            raise ValueError('OpenDDE v1 is forbidden; v2-only policy enforced')
    if str(req.get('opendde_msa_backend', '')).strip().lower() == 'local':
        raise ValueError('OpenDDE local MSA search is forbidden')
    if manifest.get('schema_name') not in (None, 'opendde_run_manifest'):
        raise ValueError('invalid OpenDDE execution manifest schema')
    if manifest.get('v2_only') is not True or manifest.get('model_version') != 'opendde_v2':
        raise ValueError('OpenDDE v1 or unversioned manifest rejected; v2-only required')
    checkpoint = manifest.get('checkpoint_name')
    if checkpoint not in OPENDDE_V2_CHECKPOINTS:
        raise ValueError(f'invalid OpenDDE v2 checkpoint in manifest: {checkpoint!r}')
    if manifest.get('use_template') is not False or manifest.get('use_rna_msa') is not False:
        raise ValueError('OpenDDE manifest violates --use_template false / --use_rna_msa false policy')
    if manifest.get('weights_license') != OPENDDE_WEIGHTS_LICENSE:
        raise ValueError('OpenDDE manifest weights_license mismatch')
    cmd_flags = _extract_opendde_cmd_flags(manifest.get('cmd'))
    if cmd_flags.get('use_template') is True or cmd_flags.get('use_rna_msa') is True:
        raise ValueError('OpenDDE cmd violates --use_template false / --use_rna_msa false policy')
    effective = dict(OPENDDE_DEFAULTS)
    effective.update(cmd_flags)
    effective['checkpoint'] = checkpoint
    for mkey in ('cp_size', 'dtype', 'use_msa', 'use_template', 'use_rna_msa', 'use_tfg_guidance', 'kernel_mode', 'low_memory', 'numeric_mode'):
        if mkey in manifest and manifest[mkey] is not None:
            effective[mkey] = manifest[mkey]
    if 'msa_backend' in manifest and manifest['msa_backend'] is not None:
        effective['msa_backend'] = str(manifest['msa_backend']).strip().lower()
    elif req.get('opendde_msa_backend'):
        backend = str(req['opendde_msa_backend']).strip().lower()
        effective['msa_backend'] = 'colabfold_api' if backend == 'auto' else backend
    elif not effective['use_msa']:
        effective['msa_backend'] = 'none'
    if effective['msa_backend'] == 'local':
        raise ValueError('OpenDDE local MSA search is forbidden')
    settings = []
    for key in sorted(OPENDDE_KEYS):
        present, req_val = _opendde_requested(req, key)
        eff_val = _normalize_opendde_scalar(key, effective[key])
        if present:
            origin = 'request'
        elif key in ('checkpoint', 'use_template', 'use_rna_msa', 'msa_backend', 'use_msa', 'dtype', 'kernel_mode', 'low_memory', 'numeric_mode', 'cp_size', 'use_tfg_guidance'):
            origin = 'workflow_default'
        else:
            origin = 'runner_default'
        settings.append(Setting(key=key, scope='run', requested=req_val, effective=eff_val, origin=origin))
    src_list = [Source(scope=s['scope'], sha256=s['sha256'], size_bytes=s.get('size_bytes')) for s in (sources or [])]
    digest_hex = artifact_sha256 or hashlib.sha256(canonical(manifest)).hexdigest()
    return ExecutionReceipt(model='opendde', artifact_sha256=digest_hex, settings=settings, sources=src_list).model_dump()


def prepare_receipt(job, root: Path, path: Path):
    """Hash the retained receipt bytes and independently bind requested origin.

    argv is validated internally and never copied into the API or Design metadata.
    Source file identity is the producer's actual staged-byte SHA, not a path alias.
    """
    from services.core_protein_result_contract import _artifact
    evidence, content = _artifact(root, str(path))
    payload = json.loads(content)
    if not isinstance(payload, dict):
        raise ValueError('execution receipt must be an object')
    if payload.get('schema_name') == 'opendde_run_manifest' or payload.get('model') == 'opendde':
        if type(payload.get('schema_version')) is not int or payload['schema_version'] != 1:
            raise ValueError('invalid execution receipt revision')
        from services.storage_blobs import hydrate_if_blob_ref
        manifest = payload.get('manifest', payload)
        original = hydrate_if_blob_ref((job.provenance or {}).get(REQUEST_KEY))
        if not isinstance(original, dict):
            original = dict(getattr(job, 'parameters', None) or {})
        projection = resolve_opendde_execution_settings(
            original, manifest, artifact_sha256=evidence['sha256'], sources=payload.get('sources') or []
        )
        return {'artifact': evidence, 'receipt': projection}
    if type(payload.get('schema_version')) is not int or payload['schema_version'] != 1 or type(payload.get('core_protein_scientific_contract')) is not int or payload['core_protein_scientific_contract'] != 1:
        raise ValueError('invalid execution receipt revision')
    from services.storage_blobs import hydrate_if_blob_ref
    original = hydrate_if_blob_ref((job.provenance or {}).get(REQUEST_KEY))
    if not isinstance(original, dict):
        raise ValueError('missing trusted request origin')
    model = payload['model']
    if model != 'esmfold2':
        raise ValueError('unsupported execution receipt')
    argv = payload['argv']
    if not isinstance(argv, list) or any(type(v) is not str for v in argv):
        raise ValueError('invalid execution argv')
    runner_path = Path(__file__).resolve().parents[3] / 'scripts/run_esmfold2_inference.py'
    spec = importlib.util.spec_from_file_location('esm_receipt_parser', runner_path)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    try:
        effective = vars(runner.build_parser().parse_args(argv))
    except SystemExit as exc:
        raise ValueError('invalid execution argv') from exc
    component_effective = json.loads(effective['complex_components_json'] or '[]')
    if isinstance(component_effective, dict):
        component_effective = component_effective.get('components', component_effective.get('sequences', []))
    if effective.get('complex_components_file'):
        raise ValueError('unreceipted component file input')
    _esm_sources(original, effective, component_effective, payload['sources'],
                 (job.provenance or {}).get('esmf_msa_preparation'))
    settings = []
    seen = set()
    for raw_key, item in payload['settings'].items():
        key = raw_key.split('.',1)[1] if raw_key.startswith('component:') else raw_key
        if key not in ESM_KEYS:
            continue
        scope = item['scope']
        if (scope,key) in seen: raise ValueError('duplicate scoped setting')
        seen.add((scope,key))
        present, requested = _requested(original, model, key, scope)
        if canonical(item['requested']) != canonical(requested):
            raise ValueError('receipt requested settings differ from owning Job')
        if item['origin'] == 'request' and not present:
            raise ValueError('forged request origin')
        if present and item['origin'] != 'request':
            raise ValueError('lost request origin')
        observed = effective
        if scope.startswith('component:'):
            selected = [c for c in component_effective if c.get('id') == scope.removeprefix('component:')]
            if len(selected) != 1: raise ValueError('ambiguous executed component')
            observed = selected[0]
        if key not in observed or canonical(observed[key]) != canonical(item['effective']):
            raise ValueError('effective settings differ from executed argv')
        settings.append(Setting(key=key, scope=scope, requested=requested,
                                effective=item['effective'], origin=item['origin']))
    if {s.key for s in settings if not s.scope.startswith('component:')} != ESM_KEYS:
        raise ValueError('missing required effective settings')
    required_components = {
        ('component:' + component['id'], key)
        for component in component_effective
        for key in ('msa_format', 'msa_max_sequences', 'msa_remove_insertions')
    }
    observed_components = {(s.scope, s.key) for s in settings if s.scope.startswith('component:')}
    if observed_components != required_components:
        raise ValueError('missing or foreign component effective settings')
    sources = [Source(scope=s['scope'], sha256=s['sha256'], size_bytes=s.get('size_bytes')) for s in payload['sources']]
    projection = ExecutionReceipt(model=model, artifact_sha256=evidence['sha256'], settings=settings, sources=sources).model_dump()
    return {'artifact': evidence, 'receipt': projection}


def verify_receipts(job):
    stored = (job.provenance or {}).get(KEY)
    if not isinstance(stored, list) or not stored:
        return ExecutionSettings(status='unavailable', reason='missing_execution_receipt', receipts=[])
    try:
        from paths import get_data_root, resolve_runtime_data_path
        root = Path(job.output_dir)
        root = resolve_runtime_data_path(root) if root.is_absolute() else get_data_root()/root
        records = [prepare_receipt(job, root, Path(record['artifact']['path'])) for record in stored]
        if canonical(records) != canonical(stored):
            raise ValueError('persisted execution receipt changed')
        return ExecutionSettings(status='ok', reason=None, receipts=[r['receipt'] for r in records])
    except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError):
        return ExecutionSettings(status='unavailable', reason='invalid_execution_receipt', receipts=[])
