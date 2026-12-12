'''Shared pure BioEmu2 Conformational Mapping contract helpers and pinned identities.'''

from __future__ import annotations

import hashlib
import math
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
BIOEMU2_ROLLOUT_RMSD_FILENAME = 'bioemu2_rollout_rmsd_v1.json'
BIOEMU2_RMSF_FILENAME = 'bioemu2_rmsf_v1.json'
BIOEMU2_CONVERGENCE_MIN_FRAMES = 12

BIOEMU2_MODES = ('equilibrium', 'structure')
BIOEMU2_SAMPLING_KINDS = ('equilibrium', 'propagation')
BIOEMU2_PROPAGATION_MODES = ('endpoints', 'rollout')
BIOEMU2_SAMPLER_PRESETS = ('default', 'physicality')
BIOEMU2_PRECISIONS = ('bf16-mixed', '32-true')
BIOEMU2_MATMUL_PRECISIONS = ('high', 'highest', 'medium')
BIOEMU2_PHYSICALITY_MODES = ('high_quality', 'high_quality_per_residue', 'no_violations', 'no_filter')
BIOEMU2_UNCHECKED_PHYSICALITY_MODE = 'no_filter'
BIOEMU2_CF_MIN_NUM_STEPS = 2
BIOEMU2_PHYSICALITY_STATUSES = ('passed', 'rejected', 'not_checked')
BIOEMU2_NONFINITE_REASON = 'non_finite_atoms'
BIOEMU2_PHYSICALITY_CHECKER_REQUIRED_PACKAGES = ('bioemu2', 'mdtraj', 'scipy')
BIOEMU2_PHYSICALITY_CHECKER_MISSING_ROLE = (
    'bioemu2_physicality_checker:missing_in_colabfold_cuda_sif(bioemu2,mdtraj,scipy)'
)
BIOEMU2_PHYSICALITY_CHECKER_PACKAGED_ROLE = (
    'bioemu2_physicality_checker(bioemu2,mdtraj,scipy)'
)
BIOEMU2_CONTACT_MIN_DISTANCE = 4.0
BIOEMU2_CONTACT_MAX_DISTANCE = 20.0
BIOEMU2_NONFINITE_OMISSION_PREFIX = 'nonfinite_coordinates:'

_CHAIN_ID_RE = re.compile(r'^[A-Za-z0-9_.-]{1,16}$')
_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
_REL_PATH_RE = re.compile(r'^(?!/)(?!.*//)(?!.*(?:^|/)\.{1,2}(?:/|$))(?!.*\\)(?!.*\/$).+$')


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
        if (
            isinstance(max_d, bool)
            or not isinstance(max_d, (int, float))
            or not math.isfinite(float(max_d))
            or float(max_d) < BIOEMU2_CONTACT_MIN_DISTANCE
            or float(max_d) > BIOEMU2_CONTACT_MAX_DISTANCE
        ):
            raise BioEmu2ContractError(
                f'bioemu2.contacts[{idx}].max_distance_angstrom is outside BioEmu2 supported range [{BIOEMU2_CONTACT_MIN_DISTANCE}, {BIOEMU2_CONTACT_MAX_DISTANCE}]'
            )
        if min_d is not None:
            if isinstance(min_d, bool) or not isinstance(min_d, (int, float)) or not math.isfinite(float(min_d)) or float(min_d) < 0.0:
                raise BioEmu2ContractError(f'bioemu2.contacts[{idx}].min_distance_angstrom must be 0 or omitted')
            if float(min_d) > 0.0:
                raise BioEmu2ContractError(
                    f'bioemu2.contacts[{idx}].min_distance_angstrom is unsupported by BioEmu2 v0.1.0rc0 (only max_distance_angstrom in [{BIOEMU2_CONTACT_MIN_DISTANCE}, {BIOEMU2_CONTACT_MAX_DISTANCE}])'
                )
        entry: dict[str, Any] = {
            'chain_a': chain_a,
            'residue_a': res_a,
            'chain_b': chain_b,
            'residue_b': res_b,
            'max_distance_angstrom': float(max_d),
        }
        normalized.append(entry)
    return normalized


def bioemu2_protein_msa_enabled(feature_policy: Mapping[str, Any]) -> bool:
    """Single canonical protein MSA enablement policy shared by controller and worker."""
    if not isinstance(feature_policy, Mapping):
        raise BioEmu2ContractError('request.feature_policy is required')
    mode = str(feature_policy.get('mode') or '').strip()
    if not mode:
        raise BioEmu2ContractError('request.feature_policy.mode is required')
    raw = feature_policy.get('protein_msa_enabled')
    if raw is None:
        enabled = mode != 'features_disabled_control_v1'
    elif type(raw) is not bool:
        raise BioEmu2ContractError('CM BioEmu2 protein_msa_enabled must be a boolean')
    else:
        enabled = raw
    if mode == 'features_disabled_control_v1' and enabled:
        raise BioEmu2ContractError('CM BioEmu2 feature-disabled control cannot enable protein MSA')
    return enabled


def bioemu2_target_storage_slug(target_id: str) -> str:
    """Collision-free portable directory name for a target_id (preserves distinct case-A vs case_A)."""
    slug = re.sub(r'[^a-z0-9]+', '-', str(target_id).lower()).strip('-')
    if not slug:
        raise BioEmu2ContractError('target identity cannot produce an empty slug')
    suffix = hashlib.sha256(str(target_id).encode('utf-8')).hexdigest()[:12]
    return f'{slug}-{suffix}'


def parse_bioemu2_nonfinite_omitted_candidate_ids(omissions: Sequence[Any]) -> list[str]:
    """Extract unique candidate_ids omitted due to non-finite coordinates."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in omissions:
        if not isinstance(raw, str) or not raw.startswith(BIOEMU2_NONFINITE_OMISSION_PREFIX):
            continue
        rest = raw[len(BIOEMU2_NONFINITE_OMISSION_PREFIX):]
        cid = rest.split(':', 1)[0].strip()
        if not cid:
            raise BioEmu2ContractError(f'malformed nonfinite omission entry: {raw!r}')
        if cid in seen:
            raise BioEmu2ContractError(f'duplicate nonfinite omission for candidate_id: {cid!r}')
        seen.add(cid)
        out.append(cid)
    return out


def normalize_bioemu2_x0_sources(value: Any, *, require_nonempty: bool = True) -> list[dict[str, Any]]:
    if value is None:
        if require_nonempty:
            raise BioEmu2ContractError('bioemu2.propagation.x0_sources must be a non-empty list')
        return []
    if not isinstance(value, list):
        raise BioEmu2ContractError('bioemu2.propagation.x0_sources must be a list')
    if require_nonempty and not value:
        raise BioEmu2ContractError('bioemu2.propagation.x0_sources must contain at least one starting structure')
    if len(value) > 64:
        raise BioEmu2ContractError('bioemu2.propagation.x0_sources exceeds maximum of 64 starting structures')
    allowed = {
        'x0_index',
        'source_id',
        'staged_path',
        'content_sha256',
        'x0_candidate_id',
        'x0_source_request_id',
        'label',
    }
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise BioEmu2ContractError(f'bioemu2.propagation.x0_sources[{idx}] must be an object')
        extra = set(item.keys()) - allowed
        if extra:
            raise BioEmu2ContractError(f'bioemu2.propagation.x0_sources[{idx}] has unknown keys: {sorted(extra)}')
        x0_index = item.get('x0_index', idx)
        if type(x0_index) is not int or x0_index != idx:
            raise BioEmu2ContractError(f'bioemu2.propagation.x0_sources[{idx}].x0_index must equal {idx}')
        source_id = item.get('source_id')
        if not isinstance(source_id, str) or not source_id.strip():
            raise BioEmu2ContractError(f'bioemu2.propagation.x0_sources[{idx}].source_id must be a non-empty string')
        staged_path = item.get('staged_path')
        if not isinstance(staged_path, str) or not _REL_PATH_RE.fullmatch(staged_path):
            raise BioEmu2ContractError(f'bioemu2.propagation.x0_sources[{idx}].staged_path must be a safe relative path')
        content_sha256 = item.get('content_sha256')
        if not isinstance(content_sha256, str) or not _SHA256_RE.fullmatch(content_sha256):
            raise BioEmu2ContractError(f'bioemu2.propagation.x0_sources[{idx}].content_sha256 must be a 64-hex sha256')
        x0_candidate_id = item.get('x0_candidate_id')
        if x0_candidate_id is not None and (not isinstance(x0_candidate_id, str) or not x0_candidate_id.strip()):
            raise BioEmu2ContractError(f'bioemu2.propagation.x0_sources[{idx}].x0_candidate_id must be null or a non-empty string')
        x0_source_request_id = item.get('x0_source_request_id')
        if x0_source_request_id is not None and (not isinstance(x0_source_request_id, str) or not x0_source_request_id.strip()):
            raise BioEmu2ContractError(f'bioemu2.propagation.x0_sources[{idx}].x0_source_request_id must be null or a non-empty string')
        label = item.get('label')
        if label is not None and (not isinstance(label, str) or not label.strip()):
            raise BioEmu2ContractError(f'bioemu2.propagation.x0_sources[{idx}].label must be null or a non-empty string')
        entry: dict[str, Any] = {
            'x0_index': idx,
            'source_id': source_id.strip(),
            'staged_path': staged_path,
            'content_sha256': content_sha256,
            'x0_candidate_id': x0_candidate_id.strip() if isinstance(x0_candidate_id, str) else None,
            'x0_source_request_id': x0_source_request_id.strip() if isinstance(x0_source_request_id, str) else None,
            'label': label.strip() if isinstance(label, str) else None,
        }
        normalized.append(entry)
    return normalized


def normalize_bioemu2_propagation(value: Any, *, require_x0_sources: bool = True) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise BioEmu2ContractError('bioemu2.propagation must be an object when sampling_kind is propagation')
    allowed = {'propagation_mode', 'lag_time_ns', 'rollout_steps', 'x0_sources'}
    extra = set(value.keys()) - allowed
    if extra:
        raise BioEmu2ContractError(f'bioemu2.propagation has unknown keys: {sorted(extra)}')
    propagation_mode = str(value.get('propagation_mode') or '')
    if propagation_mode not in BIOEMU2_PROPAGATION_MODES:
        raise BioEmu2ContractError(f'bioemu2.propagation.propagation_mode must be one of {BIOEMU2_PROPAGATION_MODES}')
    raw_lag = value.get('lag_time_ns')
    if isinstance(raw_lag, bool) or not isinstance(raw_lag, (int, float)):
        raise BioEmu2ContractError('bioemu2.propagation.lag_time_ns must be a finite positive number')
    lag_time_ns = float(raw_lag)
    if not math.isfinite(lag_time_ns) or lag_time_ns <= 0.0 or lag_time_ns > 1_000_000.0:
        raise BioEmu2ContractError('bioemu2.propagation.lag_time_ns must be in (0, 1000000]')
    if propagation_mode == 'endpoints':
        rollout_steps = value.get('rollout_steps', 1)
        if type(rollout_steps) is not int or rollout_steps != 1:
            raise BioEmu2ContractError('bioemu2.propagation.rollout_steps must be 1 for endpoints propagation')
    else:
        rollout_steps = value.get('rollout_steps')
        if type(rollout_steps) is not int or rollout_steps < 1 or rollout_steps > 2000:
            raise BioEmu2ContractError('bioemu2.propagation.rollout_steps must be an integer in [1, 2000] for rollout propagation')
    result: dict[str, Any] = {
        'propagation_mode': propagation_mode,
        'lag_time_ns': lag_time_ns,
        'rollout_steps': rollout_steps,
    }
    if 'x0_sources' in value or require_x0_sources:
        result['x0_sources'] = normalize_bioemu2_x0_sources(
            value.get('x0_sources'),
            require_nonempty=require_x0_sources,
        )
    return result


def is_bioemu2_propagation_settings(settings: Mapping[str, Any] | None) -> bool:
    return isinstance(settings, Mapping) and settings.get('sampling_kind') == 'propagation'


def normalize_cm_bioemu2_settings(
    value: Any,
    *,
    require_x0_sources: bool = True,
) -> dict[str, Any]:
    base = default_cm_bioemu2_settings()
    if value is None:
        return base
    if not isinstance(value, Mapping):
        raise BioEmu2ContractError('bioemu2 settings must be an object')
    allowed = set(base.keys()) | {'sampling_kind', 'propagation'}
    extra = set(value.keys()) - allowed
    if extra:
        raise BioEmu2ContractError(f'bioemu2 settings contain unknown keys: {sorted(extra)}')
    sampling_kind = str(value.get('sampling_kind', 'equilibrium'))
    if sampling_kind not in BIOEMU2_SAMPLING_KINDS:
        raise BioEmu2ContractError(f'bioemu2.sampling_kind must be one of {BIOEMU2_SAMPLING_KINDS}')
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
    normalized: dict[str, Any] = {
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
    if sampling_kind == 'equilibrium':
        if value.get('propagation') is not None:
            raise BioEmu2ContractError('bioemu2.propagation is only valid when sampling_kind is propagation')
        return normalized
    if mode != 'equilibrium':
        raise BioEmu2ContractError('bioemu2 propagation requires mode=equilibrium')
    propagation = normalize_bioemu2_propagation(
        value.get('propagation'),
        require_x0_sources=require_x0_sources,
    )
    normalized['sampling_kind'] = 'propagation'
    normalized['propagation'] = propagation
    return normalized


def build_bioemu2_coordinates(
    targets: Sequence[Mapping[str, Any]],
    ordered_seeds: Sequence[int],
    samples_per_seed: int,
    *,
    bioemu2_settings: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    if not targets or not ordered_seeds or type(samples_per_seed) is not int or samples_per_seed < 1:
        raise BioEmu2ContractError('targets, ordered_seeds, and positive samples_per_seed are required')
    if is_bioemu2_propagation_settings(bioemu2_settings):
        assert bioemu2_settings is not None
        if len(targets) != 1:
            raise BioEmu2ContractError('bioemu2 propagation currently requires exactly one target complex')
        prop = normalize_bioemu2_propagation(bioemu2_settings.get('propagation'), require_x0_sources=True)
        tid = str(sorted(targets, key=lambda item: int(item['target_order']))[0]['target_id'])
        propagation_mode = str(prop['propagation_mode'])
        lag_time_ns = float(prop['lag_time_ns'])
        rollout_steps = int(prop['rollout_steps'])
        x0_sources = prop['x0_sources']
        coords: list[dict[str, Any]] = []
        for x0 in x0_sources:
            x0_index = int(x0['x0_index'])
            x0_sha = str(x0['content_sha256'])
            x0_cid = x0.get('x0_candidate_id')
            for seed in ordered_seeds:
                for sample_index in range(samples_per_seed):
                    if propagation_mode == 'endpoints':
                        coords.append({
                            'backend': BIOEMU2_BACKEND,
                            'target_id': tid,
                            'ordered_seed': int(seed),
                            'sample_index': int(sample_index),
                            'sampling_kind': 'propagation',
                            'propagation_mode': 'endpoints',
                            'x0_index': x0_index,
                            'x0_source_sha256': x0_sha,
                            'x0_candidate_id': x0_cid,
                            'lag_time_ns': lag_time_ns,
                            'step_index': 1,
                            'time_ns': lag_time_ns,
                        })
                    else:
                        for step_index in range(0, rollout_steps + 1):
                            coords.append({
                                'backend': BIOEMU2_BACKEND,
                                'target_id': tid,
                                'ordered_seed': int(seed),
                                'sample_index': int(sample_index),
                                'sampling_kind': 'propagation',
                                'propagation_mode': 'rollout',
                                'x0_index': x0_index,
                                'x0_source_sha256': x0_sha,
                                'x0_candidate_id': x0_cid,
                                'lag_time_ns': lag_time_ns,
                                'step_index': int(step_index),
                                'time_ns': round(step_index * lag_time_ns, 9),
                            })
        return coords

    coords = []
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


def build_bioemu2_trajectory_frame_boundary(
    *,
    expected_frames: int,
    finite_mask: Sequence[bool],
    raw_physicality_records: Sequence[Mapping[str, Any]],
    physicality_filter_mode: str,
) -> dict[str, Any]:
    """Resolve per-frame physicality decisions and original -> finite storage -> retained row mapping.

    Shared across PyTorch reference and colabfold_cuda native trajectories BEFORE any
    finite-only slicing or conformer publication. Explicitly distinguishes non-finite
    coordinate omission from physicality-threshold failure on finite frames.
    """
    if type(expected_frames) is not int or expected_frames < 1:
        raise BioEmu2ContractError(f'expected_frames must be a positive integer, got {expected_frames!r}')
    mode_norm = str(physicality_filter_mode or '').strip()
    if mode_norm not in BIOEMU2_PHYSICALITY_MODES:
        raise BioEmu2ContractError(
            f'physicality_filter_mode must be one of {BIOEMU2_PHYSICALITY_MODES}, got {mode_norm!r}'
        )
    if len(finite_mask) != expected_frames:
        raise BioEmu2ContractError(
            f'finite_mask length {len(finite_mask)} != expected_frames {expected_frames}'
        )
    if len(raw_physicality_records) != expected_frames:
        raise BioEmu2ContractError(
            f'physicality records length {len(raw_physicality_records)} != expected_frames {expected_frames}'
        )

    finite_bools = [bool(ok) for ok in finite_mask]
    finite_indices = [i for i, ok in enumerate(finite_bools) if ok]
    nonfinite_indices = [i for i, ok in enumerate(finite_bools) if not ok]
    original_to_finite: dict[int, int] = {orig_idx: pos for pos, orig_idx in enumerate(finite_indices)}

    phys_records: list[dict[str, Any]] = []
    candidate_physicality_by_frame: list[dict[str, Any]] = []
    frame_classifications: list[dict[str, Any]] = []
    phys_rejected_indices: list[int] = []
    passed_indices: list[int] = []
    not_checked_indices: list[int] = []

    for idx in range(expected_frames):
        raw_entry = raw_physicality_records[idx]
        if not isinstance(raw_entry, Mapping):
            raise BioEmu2ContractError(f'physicality record[{idx}] must be an object')
        frame_num = raw_entry.get('frame', idx)
        if type(frame_num) is not int or frame_num != idx:
            raise BioEmu2ContractError(f'physicality record[{idx}] frame index mismatch: {frame_num!r}')
        raw_status = str(raw_entry.get('status') or '')
        if raw_status not in BIOEMU2_PHYSICALITY_STATUSES:
            raise BioEmu2ContractError(f'physicality record[{idx}] invalid status: {raw_status!r}')
        raw_reason = raw_entry.get('reason')
        if raw_reason is not None and (not isinstance(raw_reason, str) or not raw_reason.strip()):
            raise BioEmu2ContractError(f'physicality record[{idx}] invalid reason: {raw_reason!r}')

        is_finite = finite_bools[idx]
        if not is_finite:
            status = 'rejected'
            reason = raw_reason or BIOEMU2_NONFINITE_REASON
            rejection_source: str | None = 'nonfinite_coordinates'
            finite_pos: int | None = None
        else:
            status = raw_status
            reason = raw_reason
            finite_pos = original_to_finite[idx]
            if status == 'rejected':
                rejection_source = 'physicality_check'
                phys_rejected_indices.append(idx)
            elif status == 'passed':
                rejection_source = None
                passed_indices.append(idx)
            else:
                rejection_source = None
                not_checked_indices.append(idx)

        checked = status != 'not_checked'
        phys_records.append({'frame': idx, 'status': status, 'reason': reason})
        cand_phys = normalize_candidate_physicality({
            'status': status,
            'reason': reason,
            'mode': mode_norm,
            'checked': checked,
        })
        candidate_physicality_by_frame.append(cand_phys)
        frame_classifications.append({
            'original_frame_index': idx,
            'finite': is_finite,
            'finite_storage_index': finite_pos,
            'retained_row_index': finite_pos,
            'nonfinite_omitted': not is_finite,
            'rejection_source': rejection_source,
            'status': status,
            'reason': reason,
            'checked': checked,
        })

    xtc_frame_map = {
        'schema_name': 'bioemu2_xtc_frame_map',
        'schema_version': 1,
        'total_frames': expected_frames,
        'finite_frame_indices': finite_indices,
        'nonfinite_frame_indices': nonfinite_indices,
        'original_to_finite_storage': {str(k): v for k, v in original_to_finite.items()},
        'physicality_rejected_frame_indices': phys_rejected_indices,
    }
    return {
        'physicality_records': phys_records,
        'candidate_physicality_by_frame': candidate_physicality_by_frame,
        'frame_classifications': frame_classifications,
        'finite_mask': finite_bools,
        'finite_frame_indices': finite_indices,
        'nonfinite_frame_indices': nonfinite_indices,
        'physicality_rejected_frame_indices': phys_rejected_indices,
        'passed_frame_indices': passed_indices,
        'not_checked_frame_indices': not_checked_indices,
        'original_to_finite_storage': original_to_finite,
        'xtc_frame_map': xtc_frame_map,
    }
