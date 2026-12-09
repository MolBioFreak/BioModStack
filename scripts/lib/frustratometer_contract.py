"""Canonical stdlib settings, thresholds, and CLI command contract for PyTorch Frustratometer.

Shared by the API backend (platform/api/services/frustratometer/settings.py) and
the container runner (scripts/run_frustratometer.py) without Torch or FastAPI imports.
"""
from __future__ import annotations

import copy
import math
import re
from typing import Any

MODEL_ID = 'pytorch_frustratometer'
CONTRACT = 'bms.pytorch_frustratometer.request.v1'
RESULT_CONTRACT = 'bms.pytorch_frustratometer.result.v1'
BATCH_CONTRACT = 'bms.pytorch_frustratometer.batch.v1'
BATCH_RESULT_CONTRACT = 'bms.pytorch_frustratometer.batch_result.v1'
DIRECTORY = 'pytorch_frustratometer'
MODES = ('singleresidue', 'mutational', 'configurational', 'smooth')
DEFAULT_MODES = ('singleresidue', 'mutational')
DECOY_DISTRIBUTIONS = (
    'sequence',
    'sequence_exclude_native',
    'pseudocount',
    'pseudocount_exclude_native',
)
DEFAULT_ELECTROSTATICS_K = 4.15
DEFAULT_CUTOFF = 9.5
MIN_CUTOFF = 7.5
DEFAULT_MIN_SEQ_SEP = 3
DEFAULT_DECOYS = 100000
MIN_DECOYS = 2000
DEFAULT_DECOY_DISTRIBUTION = 'sequence'
DEFAULT_EXECUTABLE = '/opt/venv/bin/pytorch_frustratometer'

_CHAIN_RE = re.compile(r'^[A-Za-z0-9_.-]{1,16}$')
_CANDIDATE_ID_RE = re.compile(r'^[A-Za-z0-9._-]+$')

# Native thresholds from pytorch_frustratometer/utils/weights.py:34-54
# matching classify_frustration (torch.searchsorted(..., right=False)).
NATIVE_THRESHOLDS: dict[str, dict[str, Any]] = {
    'singleresidue': {
        'highly_max': -1.0,
        'minimally_min': 0.55,
        'inverted': False,
        'scale': '[-1.0, 0.55]',
    },
    'mutational': {
        'highly_max': -1.0,
        'minimally_min': 0.78,
        'inverted': False,
        'scale': '[-1.0, 0.78]',
    },
    'configurational': {
        'highly_max': -1.0,
        'minimally_min': 0.78,
        'inverted': False,
        'scale': '[-1.0, 0.78]',
    },
    'smooth': {
        'highly_min': 0.8,
        'minimally_max': -1.2,
        'inverted': True,
        'scale': '[0.8, -1.2] (inverted)',
    },
}


def default_settings() -> dict[str, Any]:
    """Preprint-aligned and package-doc-aligned default frustration settings."""
    return {
        'modes': list(DEFAULT_MODES),
        'singleresidue_scan': True,
        'mutational_contact_scan': False,
        'min_seq_sep': DEFAULT_MIN_SEQ_SEP,
        'electrostatics': DEFAULT_ELECTROSTATICS_K,
        'cutoff': DEFAULT_CUTOFF,
        'decoys': DEFAULT_DECOYS,
        'decoy_distribution': DEFAULT_DECOY_DISTRIBUTION,
        'chains': None,
    }


def parameter_schema() -> dict[str, Any]:
    """JSON Schema for standalone PyTorch Frustratometer parameters."""
    return {
        '$schema': 'https://json-schema.org/draft/2020-12/schema',
        'type': 'object',
        'additionalProperties': False,
        'properties': {
            'target_pdb': {
                'type': 'string',
                'minLength': 1,
                'description': 'Path to input PDB or mmCIF structure.',
            },
            'modes': {
                'type': 'array',
                'items': {'type': 'string', 'enum': list(MODES)},
                'minItems': 1,
                'uniqueItems': True,
                'default': list(DEFAULT_MODES),
                'description': 'Frustration modes to compute.',
            },
            'singleresidue_scan': {
                'type': 'boolean',
                'default': True,
                'description': 'Run 20-amino-acid deep mutational frustration scan for singleresidue mode.',
            },
            'mutational_contact_scan': {
                'type': 'boolean',
                'default': False,
                'description': 'Opt-in 20x20 per-contact mutational frustration scan (mutational mode only).',
            },
            'min_seq_sep': {
                'type': 'integer',
                'minimum': 1,
                'default': DEFAULT_MIN_SEQ_SEP,
                'description': 'Minimum sequence separation |i-j| >= value for contacts (preprint default 3).',
            },
            'electrostatics': {
                'oneOf': [
                    {'type': 'boolean'},
                    {'type': 'number', 'minimum': 0},
                    {
                        'type': 'array',
                        'items': {'type': 'number', 'minimum': 0},
                        'minItems': 3,
                        'maxItems': 3,
                    },
                    {'type': 'string'},
                ],
                'default': DEFAULT_ELECTROSTATICS_K,
                'description': 'Electrostatics: false (off), true/4.15 (default), single float K, or [k_pp, k_mm, k_pm].',
            },
            'cutoff': {
                'type': 'number',
                'minimum': MIN_CUTOFF,
                'default': DEFAULT_CUTOFF,
                'description': 'Contact distance cutoff in Angstroms (advanced; package minimum 7.5 A, default 9.5 A).',
            },
            'decoys': {
                'type': 'integer',
                'minimum': MIN_DECOYS,
                'default': DEFAULT_DECOYS,
                'description': 'Sampled decoy count for configurational mode (default 100000, minimum 2000).',
            },
            'decoy_distribution': {
                'type': 'string',
                'enum': list(DECOY_DISTRIBUTIONS),
                'default': DEFAULT_DECOY_DISTRIBUTION,
                'description': 'Amino acid decoy sampling distribution.',
            },
            'chains': {
                'oneOf': [
                    {'type': 'null'},
                    {'type': 'string'},
                    {'type': 'array', 'items': {'type': 'string', 'minLength': 1}},
                ],
                'default': None,
                'description': 'Optional chain selection (passed as --chain A,B; changes calculation context).',
            },
        },
        'required': ['target_pdb'],
    }


def _require_finite_nonneg_float(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'{field_name} must be a finite number')
    out = float(value)
    if not math.isfinite(out) or out < 0.0:
        raise ValueError(f'{field_name} must be a finite non-negative number')
    return out


def normalize_electrostatics(value: Any) -> bool | float | list[float]:
    """Normalize electrostatics to False, float K, or [k_pp, k_mm, k_pm]."""
    if value is None or value is True:
        return DEFAULT_ELECTROSTATICS_K
    if value is False:
        return False
    if isinstance(value, str):
        text = value.strip()
        low = text.lower()
        if low in {'', 'true', 'on', 'default'}:
            return DEFAULT_ELECTROSTATICS_K
        if low in {'false', 'off', 'none'}:
            return False
        if ',' in text:
            parts = [p.strip() for p in text.split(',')]
            if len(parts) != 3:
                raise ValueError('electrostatics triple must have exactly 3 comma-separated floats')
            try:
                nums = [float(p) for p in parts]
            except ValueError as exc:
                raise ValueError('electrostatics triple must contain valid numbers') from exc
            return [_require_finite_nonneg_float(n, 'electrostatics') for n in nums]
        try:
            num = float(text)
        except ValueError as exc:
            raise ValueError(f'Invalid electrostatics setting: {value!r}') from exc
        return _require_finite_nonneg_float(num, 'electrostatics')
    if isinstance(value, (int, float)):
        return _require_finite_nonneg_float(value, 'electrostatics')
    if isinstance(value, (list, tuple)):
        if len(value) != 3:
            raise ValueError('electrostatics list must have exactly 3 floats [k_pp, k_mm, k_pm]')
        return [_require_finite_nonneg_float(v, 'electrostatics') for v in value]
    raise ValueError(f'Invalid electrostatics setting: {value!r}')


def format_electrostatics_cli(value: bool | float | list[float]) -> str:
    norm = normalize_electrostatics(value)
    if norm is False:
        return 'false'
    if isinstance(norm, list):
        return ','.join(f'{v:g}' for v in norm)
    return f'{norm:g}'


def normalize_chains(value: Any) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        raw = [part.strip() for part in value.split(',') if part.strip()]
    elif isinstance(value, (list, tuple)):
        raw = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError('chains entries must be strings')
            for part in item.split(','):
                cleaned = part.strip()
                if cleaned:
                    raw.append(cleaned)
    else:
        raise ValueError('chains must be null, a comma-separated string, or a list of chain IDs')
    if not raw:
        return None
    seen: set[str] = set()
    ordered: list[str] = []
    for ch in raw:
        if not _CHAIN_RE.fullmatch(ch):
            raise ValueError(f'Invalid chain identifier: {ch!r}')
        if ch not in seen:
            seen.add(ch)
            ordered.append(ch)
    return ordered


def normalize_settings(raw: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate and normalize frustration_settings against the canonical contract."""
    source = dict(raw or {})
    allowed = set(default_settings())
    unknown = set(source) - allowed
    if unknown:
        raise ValueError(f'Unknown frustration settings: {sorted(unknown)}')

    # Modes
    raw_modes = source.get('modes', DEFAULT_MODES)
    if isinstance(raw_modes, str):
        raw_modes = [m.strip() for m in raw_modes.split(',') if m.strip()]
    if not isinstance(raw_modes, (list, tuple)) or not raw_modes:
        raise ValueError('modes must be a non-empty list of frustration modes')
    requested_modes: set[str] = set()
    for item in raw_modes:
        if not isinstance(item, str):
            raise ValueError('Each mode must be a string')
        mode_name = item.strip().lower()
        if mode_name == 'configurational_exact':
            raise ValueError('configurational_exact is not exposed; use configurational')
        if mode_name not in MODES:
            raise ValueError(f'Unsupported frustration mode: {item!r}')
        requested_modes.add(mode_name)
    modes = [m for m in MODES if m in requested_modes]

    # Single-residue scan
    if 'singleresidue_scan' in source:
        sr_scan = source['singleresidue_scan']
        if not isinstance(sr_scan, bool):
            raise ValueError('singleresidue_scan must be a boolean')
        if sr_scan and 'singleresidue' not in requested_modes:
            raise ValueError('singleresidue_scan requires singleresidue mode to be enabled')
    else:
        sr_scan = 'singleresidue' in requested_modes

    # Per-contact mutational scan
    if 'mutational_contact_scan' in source:
        mc_scan = source['mutational_contact_scan']
        if not isinstance(mc_scan, bool):
            raise ValueError('mutational_contact_scan must be a boolean')
        if mc_scan and 'mutational' not in requested_modes:
            raise ValueError('mutational_contact_scan requires mutational mode to be enabled')
    else:
        mc_scan = False

    # min_seq_sep
    min_seq_sep = source.get('min_seq_sep', DEFAULT_MIN_SEQ_SEP)
    if isinstance(min_seq_sep, bool) or not isinstance(min_seq_sep, int) or min_seq_sep < 1:
        raise ValueError('min_seq_sep must be an integer >= 1')

    # electrostatics
    electrostatics = normalize_electrostatics(source.get('electrostatics', DEFAULT_ELECTROSTATICS_K))

    # cutoff
    cutoff_raw = source.get('cutoff', DEFAULT_CUTOFF)
    if isinstance(cutoff_raw, bool) or not isinstance(cutoff_raw, (int, float)):
        raise ValueError('cutoff must be a finite number >= 7.5')
    cutoff = float(cutoff_raw)
    if not math.isfinite(cutoff) or cutoff < MIN_CUTOFF:
        raise ValueError(f'cutoff must be >= {MIN_CUTOFF} A')

    # decoys
    decoys = source.get('decoys', DEFAULT_DECOYS)
    if isinstance(decoys, bool) or not isinstance(decoys, int) or decoys < MIN_DECOYS:
        raise ValueError(f'decoys must be an integer >= {MIN_DECOYS}')

    # decoy_distribution
    decoy_dist = source.get('decoy_distribution', DEFAULT_DECOY_DISTRIBUTION)
    if not isinstance(decoy_dist, str) or decoy_dist not in DECOY_DISTRIBUTIONS:
        raise ValueError(f'decoy_distribution must be one of {list(DECOY_DISTRIBUTIONS)}')

    # chains
    chains = normalize_chains(source.get('chains', None))

    return {
        'modes': modes,
        'singleresidue_scan': sr_scan,
        'mutational_contact_scan': mc_scan,
        'min_seq_sep': min_seq_sep,
        'electrostatics': electrostatics,
        'cutoff': cutoff,
        'decoys': decoys,
        'decoy_distribution': decoy_dist,
        'chains': chains,
    }


def normalize_params(params: dict[str, Any]) -> dict[str, Any]:
    """Normalize standalone science params (target_pdb + frustration settings)."""
    data = dict(params or {})
    target_pdb = data.pop('target_pdb', None)
    if not isinstance(target_pdb, str) or not target_pdb.strip():
        raise ValueError('target_pdb is required')
    # Allow nested frustratometer_settings convenience dict if flat fields absent
    nested = data.pop('frustratometer_settings', None)
    if nested is None and 'frustration_settings' in data:
        nested = data.pop('frustration_settings', None)
    if nested is not None:
        if not isinstance(nested, dict):
            raise ValueError('frustratometer_settings must be an object')
        merged = {**nested, **data}
    else:
        merged = data
    settings = normalize_settings(merged)
    return {'target_pdb': target_pdb.strip(), **settings}


def normalize_request(document: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(document, dict) or document.get('contract') != CONTRACT:
        raise ValueError('Invalid PyTorch Frustratometer request contract')
    settings = normalize_settings(document.get('settings'))
    out: dict[str, Any] = {'contract': CONTRACT, 'settings': settings}
    if 'source' in document:
        src = document['source']
        if not isinstance(src, dict):
            raise ValueError('Request source metadata must be an object')
        out['source'] = copy.deepcopy(src)
    return out


def normalize_batch_manifest(document: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a multi-structure PyTorch Frustratometer batch manifest."""
    if not isinstance(document, dict) or document.get('contract') != BATCH_CONTRACT:
        raise ValueError('Invalid PyTorch Frustratometer batch manifest contract')
    settings = normalize_settings(document.get('settings'))
    raw_items = document.get('items')
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError('Batch manifest items must be a non-empty list')

    seen_ids: set[str] = set()
    normalized_items: list[dict[str, Any]] = []
    for idx, raw_item in enumerate(raw_items):
        if not isinstance(raw_item, dict):
            raise ValueError(f'Batch manifest item {idx} must be an object')
        raw_cid = raw_item.get('candidate_id')
        if not isinstance(raw_cid, str):
            raise ValueError(f'Batch manifest item {idx} requires a string candidate_id')
        cid = raw_cid.strip()
        if (
            not cid
            or cid in {'.', '..'}
            or '..' in cid
            or '/' in cid
            or '\\' in cid
            or '\x00' in cid
            or not _CANDIDATE_ID_RE.fullmatch(cid)
        ):
            raise ValueError(f'Invalid candidate_id in batch manifest item {idx}: {raw_cid!r}')
        if cid in seen_ids:
            raise ValueError(f'Duplicate candidate_id in batch manifest: {cid!r}')
        seen_ids.add(cid)

        norm_item: dict[str, Any] = {'candidate_id': cid}
        for path_key in ('request_path', 'input_path', 'output_root'):
            val = raw_item.get(path_key)
            if not isinstance(val, str) or not val.strip() or '\x00' in val:
                raise ValueError(f'Batch manifest item {cid!r} requires non-empty {path_key}')
            norm_item[path_key] = val.strip()

        if 'candidate_meta' in raw_item and raw_item['candidate_meta'] is not None:
            meta = raw_item['candidate_meta']
            if not isinstance(meta, dict):
                raise ValueError(f'Batch manifest item {cid!r} candidate_meta must be an object')
            norm_item['candidate_meta'] = copy.deepcopy(meta)

        if 'receipt_out' in raw_item and raw_item['receipt_out'] is not None:
            receipt_out = raw_item['receipt_out']
            if not isinstance(receipt_out, str) or not receipt_out.strip() or '\x00' in receipt_out:
                raise ValueError(f'Batch manifest item {cid!r} receipt_out must be a non-empty string')
            norm_item['receipt_out'] = receipt_out.strip()

        normalized_items.append(norm_item)

    out: dict[str, Any] = {
        'contract': BATCH_CONTRACT,
        'settings': settings,
        'items': normalized_items,
    }
    if 'metadata' in document and document['metadata'] is not None:
        if not isinstance(document['metadata'], dict):
            raise ValueError('Batch manifest metadata must be an object')
        out['metadata'] = copy.deepcopy(document['metadata'])
    return out


def plan_cli_passes(settings: dict[str, Any]) -> list[dict[str, Any]]:
    """Split enabled modes into 1 or 2 native CLI passes to isolate global --DMFS.

    Invariants (verified on pytorch-frustratometer==0.1.0):
    - Pass 1 is primary (write_pdb=True) so B-factor PDB, repair_map.tsv, and
      repair.log are written once; singleresidue stays in Pass 1 whenever enabled.
    - Pass 2 (when needed) runs in a separate output dir with --no-pdb-write so
      Pass 1 PDB/repair_map are never overwritten.
    - configurational never runs with --DMFS (its _configurational_mutations file
      is a global decoy dump, not a 20x20 per-contact scan).
    """
    norm = normalize_settings(settings)
    modes = list(norm['modes'])
    sr_scan = norm['singleresidue_scan']
    mc_scan = norm['mutational_contact_scan']

    if sr_scan and not mc_scan:
        pass1_modes = [m for m in ('singleresidue', 'smooth') if m in modes]
        pass2_modes = [m for m in ('mutational', 'configurational') if m in modes]
        passes = [{'pass_index': 1, 'modes': pass1_modes, 'dmfs': True, 'no_pdb_write': False}]
        if pass2_modes:
            passes.append({'pass_index': 2, 'modes': pass2_modes, 'dmfs': False, 'no_pdb_write': True})
        return passes

    if mc_scan and (sr_scan or 'singleresidue' not in modes):
        pass1_modes = [m for m in ('singleresidue', 'mutational', 'smooth') if m in modes]
        pass2_modes = [m for m in ('configurational',) if m in modes]
        passes = [{'pass_index': 1, 'modes': pass1_modes, 'dmfs': True, 'no_pdb_write': False}]
        if pass2_modes:
            passes.append({'pass_index': 2, 'modes': pass2_modes, 'dmfs': False, 'no_pdb_write': True})
        return passes

    if mc_scan and not sr_scan and 'singleresidue' in modes:
        # User wants singleresidue WITHOUT scan, plus mutational WITH 20x20 scan.
        pass1_modes = [m for m in ('singleresidue', 'configurational', 'smooth') if m in modes]
        pass2_modes = ['mutational']
        return [
            {'pass_index': 1, 'modes': pass1_modes, 'dmfs': False, 'no_pdb_write': False},
            {'pass_index': 2, 'modes': pass2_modes, 'dmfs': True, 'no_pdb_write': True},
        ]

    # Neither scan enabled -> single pass without --DMFS.
    return [{'pass_index': 1, 'modes': modes, 'dmfs': False, 'no_pdb_write': False}]


def build_cli_commands(
    structure_path: str,
    pass_output_dirs: list[str] | str,
    settings: dict[str, Any],
    *,
    executable: str = DEFAULT_EXECUTABLE,
    accelerator: str = 'gpu',
    devices: str = '1',
    num_workers: int = 0,
    batch_size: int | None = None,
) -> list[dict[str, Any]]:
    """Build exact native CLI command argv lists for each pass."""
    norm = normalize_settings(settings)
    if batch_size is not None:
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
            raise ValueError('batch_size must be an integer >= 1')
    passes = plan_cli_passes(norm)
    if isinstance(pass_output_dirs, str):
        out_dirs = [pass_output_dirs] * len(passes)
    else:
        if len(pass_output_dirs) != len(passes):
            raise ValueError('pass_output_dirs length must match planned pass count')
        out_dirs = list(pass_output_dirs)

    elec_arg = format_electrostatics_cli(norm['electrostatics'])
    built: list[dict[str, Any]] = []
    for spec, out_dir in zip(passes, out_dirs):
        argv: list[str] = [
            executable,
            'run',
            '-s', str(structure_path),
            '-o', str(out_dir),
        ]
        for mode in spec['modes']:
            argv.extend(['-m', mode])
        argv.extend([
            '--force',
            '--min-seq-sep', str(norm['min_seq_sep']),
            '--cutoff', f"{norm['cutoff']:g}",
            '--electrostatics', elec_arg,
            '--decoy-distribution', norm['decoy_distribution'],
            '--accelerator', str(accelerator),
            '--devices', str(devices),
            '--num-workers', str(num_workers),
        ])
        if batch_size is not None:
            argv.extend(['--batch-size', str(batch_size)])
        if 'configurational' in spec['modes']:
            argv.extend(['--decoys', str(norm['decoys'])])
        if norm['chains']:
            argv.extend(['--chain', ','.join(norm['chains'])])
        if spec['dmfs']:
            argv.append('--DMFS')
        if spec['no_pdb_write']:
            argv.append('--no-pdb-write')
        built.append({
            **spec,
            'output_dir': str(out_dir),
            'argv': argv,
        })
    return built


def classify_frustration_index(mode: str, value: float | None) -> str:
    """Classify a frustration index using exact native weights.py thresholds.

    Non-finite values return 'unavailable' and are never coerced to 0.
    """
    if value is None or isinstance(value, bool):
        return 'unavailable'
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 'unavailable'
    if not math.isfinite(num):
        return 'unavailable'

    mode_key = str(mode).strip().lower()
    if mode_key == 'singleresidue':
        if num <= -1.0:
            return 'highly'
        if num > 0.55:
            return 'minimally'
        return 'neutral'
    if mode_key in {'mutational', 'configurational'}:
        if num <= -1.0:
            return 'highly'
        if num > 0.78:
            return 'minimally'
        return 'neutral'
    if mode_key == 'smooth':
        # Inverted scale: > 0.8 highly frustrated; <= -1.2 minimally frustrated.
        if num > 0.8:
            return 'highly'
        if num <= -1.2:
            return 'minimally'
        return 'neutral'
    raise ValueError(f'Unsupported frustration mode for classification: {mode!r}')
