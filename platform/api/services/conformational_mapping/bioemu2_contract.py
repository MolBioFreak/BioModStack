'''Shared pure BioEmu2 Conformational Mapping contract helpers and pinned identities.'''

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

BIOEMU2_BACKEND = 'bioemu2_ensemble'
BIOEMU2_MODEL_ID = 'bioemu2-preview'
BIOEMU2_UPSTREAM_REPO = 'https://github.com/microsoft/bioemu2'
BIOEMU2_UPSTREAM_TAG = 'v0.1.0rc0'
BIOEMU2_UPSTREAM_COMMIT = '0d58383376d717fa0192ac02629256f8aeda095a'
BIOEMU2_HF_REPO = 'microsoft/bioemu2'
BIOEMU2_HF_REVISION = 'dd4b0c1b69984b68edcb6200a544213be4d75242'
BIOEMU2_CHECKPOINT_RELPATH = 'bioemu2/bioemu2-preview/checkpoint.ckpt'
BIOEMU2_CHECKPOINT_SHA256 = '3b4ba9236b7b458f47b40b694847b6bb4110c744becd6d2c53de7b1d04c07a81'
BIOEMU2_CHECKPOINT_BYTES = 2047661181
BIOEMU2_CONFIG_RELPATH = 'bioemu2/bioemu2-preview/config.yaml'
BIOEMU2_CONFIG_SHA256 = '90326e3b77e524420f5aad68a777355ecbbbe07bc006ddf88f7ee921b0f772e3'
BIOEMU2_CONFIG_BYTES = 1672
BIOEMU2_CONTAINER_NAME = 'bioemu2.sif'
BIOEMU2_BACKEND_DIR = 'canonical_bioemu2'
BIOEMU2_PAIRWISE_RMSD_FILENAME = 'bioemu2_pairwise_rmsd_v1.json'

BIOEMU2_MODES = ('equilibrium', 'structure')
BIOEMU2_SAMPLER_PRESETS = ('default', 'physicality')
BIOEMU2_PRECISIONS = ('bf16-mixed', '32-true')
BIOEMU2_MATMUL_PRECISIONS = ('high', 'highest', 'medium')
BIOEMU2_PHYSICALITY_MODES = ('high_quality', 'high_quality_per_residue', 'no_violations', 'no_filter')
BIOEMU2_PHYSICALITY_STATUSES = ('passed', 'rejected', 'not_checked')

_CHAIN_ID_RE = re.compile(r'^[A-Za-z0-9_.-]{1,16}$')


class BioEmu2ContractError(ValueError):
    '''Typed BioEmu2 request or candidate contract violation.'''


def default_cm_bioemu2_settings() -> dict[str, Any]:
    return {
        'mode': 'equilibrium',
        'sampler_preset': 'default',
        'num_steps': 200,
        'batch_size': 4,
        'precision': 'bf16-mixed',
        'matmul_precision': 'high',
        'physicality_filter_mode': 'high_quality',
        'contacts': [],
        'compute_pairwise_rmsd': True,
    }


def normalize_bioemu2_contacts(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise BioEmu2ContractError('bioemu2.contacts must be a list')
    if len(value) > 512:
        raise BioEmu2ContractError('bioemu2.contacts exceeds maximum of 512 constraints')
    normalized: list[dict[str, Any]] = []
    allowed_keys = {'chain_a', 'residue_a', 'chain_b', 'residue_b', 'max_distance_angstrom', 'min_distance_angstrom'}
    for idx, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise BioEmu2ContractError(f'bioemu2.contacts[{idx}] must be an object')
        extra = set(item) - allowed_keys
        if extra:
            raise BioEmu2ContractError(f'bioemu2.contacts[{idx}] has unknown keys: {sorted(extra)}')
        chain_a = str(item.get('chain_a') or '').strip()
        chain_b = str(item.get('chain_b') or '').strip()
        if not _CHAIN_ID_RE.fullmatch(chain_a) or not _CHAIN_ID_RE.fullmatch(chain_b):
            raise BioEmu2ContractError(f'bioemu2.contacts[{idx}] requires valid chain_a and chain_b')
        res_a = item.get('residue_a')
        res_b = item.get('residue_b')
        if type(res_a) is not int or res_a < 1 or type(res_b) is not int or res_b < 1:
            raise BioEmu2ContractError(f'bioemu2.contacts[{idx}] requires positive integer residue_a and residue_b')
        max_d = item.get('max_distance_angstrom', 8.0)
        min_d = item.get('min_distance_angstrom', 0.0)
        if isinstance(max_d, bool) or not isinstance(max_d, (int, float)) or float(max_d) <= 0.0 or float(max_d) > 200.0:
            raise BioEmu2ContractError(f'bioemu2.contacts[{idx}].max_distance_angstrom must be in (0, 200]')
        if isinstance(min_d, bool) or not isinstance(min_d, (int, float)) or float(min_d) < 0.0 or float(min_d) >= float(max_d):
            raise BioEmu2ContractError(f'bioemu2.contacts[{idx}].min_distance_angstrom must be in [0, max_distance_angstrom)')
        entry: dict[str, Any] = {
            'chain_a': chain_a,
            'residue_a': res_a,
            'chain_b': chain_b,
            'residue_b': res_b,
            'max_distance_angstrom': float(max_d),
        }
        if float(min_d) > 0.0:
            entry['min_distance_angstrom'] = float(min_d)
        normalized.append(entry)
    return normalized


def normalize_cm_bioemu2_settings(value: Any) -> dict[str, Any]:
    base = default_cm_bioemu2_settings()
    if value is None:
        return base
    if not isinstance(value, Mapping):
        raise BioEmu2ContractError('bioemu2 settings must be an object')
    allowed = set(base.keys())
    extra = set(value.keys()) - allowed
    if extra:
        raise BioEmu2ContractError(f'bioemu2 settings contain unknown keys: {sorted(extra)}')
    mode = str(value.get('mode', base['mode']))
    if mode not in BIOEMU2_MODES:
        raise BioEmu2ContractError(f'bioemu2.mode must be one of {BIOEMU2_MODES}')
    sampler_preset = str(value.get('sampler_preset', base['sampler_preset']))
    if sampler_preset not in BIOEMU2_SAMPLER_PRESETS:
        raise BioEmu2ContractError(f'bioemu2.sampler_preset must be one of {BIOEMU2_SAMPLER_PRESETS}')
    num_steps = value.get('num_steps', base['num_steps'])
    if type(num_steps) is not int or num_steps < 1 or num_steps > 2000:
        raise BioEmu2ContractError('bioemu2.num_steps must be an integer in [1, 2000]')
    batch_size = value.get('batch_size', base['batch_size'])
    if type(batch_size) is not int or batch_size < 1 or batch_size > 128:
        raise BioEmu2ContractError('bioemu2.batch_size must be an integer in [1, 128]')
    precision = str(value.get('precision', base['precision']))
    if precision not in BIOEMU2_PRECISIONS:
        raise BioEmu2ContractError(f'bioemu2.precision must be one of {BIOEMU2_PRECISIONS}')
    matmul_precision = str(value.get('matmul_precision', base['matmul_precision']))
    if matmul_precision not in BIOEMU2_MATMUL_PRECISIONS:
        raise BioEmu2ContractError(f'bioemu2.matmul_precision must be one of {BIOEMU2_MATMUL_PRECISIONS}')
    phys_mode = str(value.get('physicality_filter_mode', base['physicality_filter_mode']))
    if phys_mode not in BIOEMU2_PHYSICALITY_MODES:
        raise BioEmu2ContractError(f'bioemu2.physicality_filter_mode must be one of {BIOEMU2_PHYSICALITY_MODES}')
    compute_rmsd = value.get('compute_pairwise_rmsd', base['compute_pairwise_rmsd'])
    if not isinstance(compute_rmsd, bool):
        raise BioEmu2ContractError('bioemu2.compute_pairwise_rmsd must be a boolean')
    contacts = normalize_bioemu2_contacts(value.get('contacts', []))
    return {
        'mode': mode,
        'sampler_preset': sampler_preset,
        'num_steps': num_steps,
        'batch_size': batch_size,
        'precision': precision,
        'matmul_precision': matmul_precision,
        'physicality_filter_mode': phys_mode,
        'contacts': contacts,
        'compute_pairwise_rmsd': compute_rmsd,
    }


def build_bioemu2_coordinates(
    targets: Sequence[Mapping[str, Any]],
    ordered_seeds: Sequence[int],
    samples_per_seed: int,
) -> list[dict[str, Any]]:
    if not targets or not ordered_seeds or type(samples_per_seed) is not int or samples_per_seed < 1:
        raise BioEmu2ContractError('targets, ordered_seeds, and positive samples_per_seed are required')
    coords: list[dict[str, Any]] = []
    for target in sorted(targets, key=lambda item: int(item['target_order'])):
        tid = str(target['target_id'])
        for seed in ordered_seeds:
            for sample_index in range(samples_per_seed):
                coords.append({
                    'backend': BIOEMU2_BACKEND,
                    'target_id': tid,
                    'ordered_seed': int(seed),
                    'sample_index': int(sample_index),
                })
    return coords


def normalize_candidate_physicality(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise BioEmu2ContractError('candidate physicality record must be an object')
    allowed = {'status', 'reason', 'mode', 'checked'}
    extra = set(value.keys()) - allowed
    if extra:
        raise BioEmu2ContractError(f'candidate physicality has unknown keys: {sorted(extra)}')
    status = str(value.get('status') or '')
    if status not in BIOEMU2_PHYSICALITY_STATUSES:
        raise BioEmu2ContractError(f'candidate physicality.status must be one of {BIOEMU2_PHYSICALITY_STATUSES}')
    reason = value.get('reason')
    if reason is not None and (not isinstance(reason, str) or not reason.strip()):
        raise BioEmu2ContractError('candidate physicality.reason must be null or a non-empty string')
    mode = str(value.get('mode') or '')
    if mode not in BIOEMU2_PHYSICALITY_MODES:
        raise BioEmu2ContractError(f'candidate physicality.mode must be one of {BIOEMU2_PHYSICALITY_MODES}')
    checked = value.get('checked')
    if not isinstance(checked, bool):
        raise BioEmu2ContractError('candidate physicality.checked must be a boolean')
    return {'status': status, 'reason': reason, 'mode': mode, 'checked': checked}
