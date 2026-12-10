#!/usr/bin/env python3
'''Consume controller-prepared, supplied, or cached OpenDDE v2 MSAs and emit native inputs/publications.

Strictly v2-only and controller-MSA-only:
- Never triggers local MSA search or downloads template/RNA-MSA databases.
- Converts BMS complex documents into upstream OpenDDE v2 JSON tasks preserving
  proteinChain (+PTMs), dnaSequence (+mods), rnaSequence (+mods), ligand
  (SMILES/CCD/FILE), ion, covalent_bonds, native distance_constraint (site/pair
  <= 32 A), and TFG constraint (movable_chains/contact/epitope).
- Injects controller-prepared A3Ms into proteinChain pairedMsaPath/unpairedMsaPath
  (and optionally proteinChain.msa.precomputed_msa_dir containing non_pairing.a3m
  + optional pairing.a3m).
- Provides the OpenDDE v2 producer manifest & publication writer emitting
  producer_candidates.json, producer_publication/, and structure_publication/.
'''
from __future__ import annotations

import argparse
import base64
import copy
import gzip
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, List, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
LIB_DIR = SCRIPT_DIR / 'lib'
REPO_ROOT = SCRIPT_DIR.parent
for _p in (str(SCRIPT_DIR), str(LIB_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

DEFAULT_COLABFOLD_API_HOST = os.getenv('BMS_COLABFOLD_API_HOST') or 'https://api.colabfold.com'
_MAX_SEED = 2**32 - 1
_RANK_PATTERN = re.compile(r'(?:^|_)sample_?(\d+)(?:\.[^.]+)?\Z', re.IGNORECASE)
COLABFOLD_CUDA_AF3_DIALECT = 'colabfold_cuda_af3_v1'
COLABFOLD_CUDA_COMMIT = 'b3b5187eb624132aa8ab1593cad1dd4793c9d7d9'
_OPTIONAL_PRODUCER_META_KEYS = (
    'producer_dialect',
    'producer_runtime_commit',
    'runtime_backend',
    'fp8_enabled',
)

type_map = {
    'protein': 'proteinChain',
    'peptide': 'proteinChain',
    'dna': 'dnaSequence',
    'rna': 'rnaSequence',
}


def _validate_seed(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError(f'OpenDDE seed must be an integer, not boolean: {value!r}')
    if isinstance(value, int):
        seed = value
    elif isinstance(value, str) and value.strip().isdecimal():
        seed = int(value.strip())
    else:
        raise ValueError(f'Invalid OpenDDE seed: {value!r}')
    if not 0 <= seed <= _MAX_SEED:
        raise ValueError(f'OpenDDE seed out of range [0, {_MAX_SEED}]: {seed}')
    return seed


def parse_seeds(raw: Any, default: str = '101') -> list[int]:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raw = default
    if isinstance(raw, (list, tuple)):
        seeds = [_validate_seed(item) for item in raw]
    else:
        seeds = [_validate_seed(tok) for tok in str(raw).split(',') if tok.strip()]
    if not seeds:
        raise ValueError('At least one OpenDDE seed is required')
    return seeds


def _validate_sample_name(name: Any) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValueError('Compiled OpenDDE task name must be a non-empty string')
    if name.casefold() == 'err':
        raise ValueError(f'OpenDDE task name {name!r} is reserved for error reports')
    if name in {'.', '..'} or '/' in name or chr(92) in name or chr(0) in name:
        raise ValueError(f'OpenDDE task name must be a single safe path component; got {name!r}')
    return name


def _convert_complex_entry(
    bms: dict[str, Any],
    default_name: str,
    seeds: Sequence[int],
    *,
    distance_constraint: dict[str, Any] | None = None,
    tfg_constraint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from opendde_chemistry import validate_chemistry

    if not isinstance(bms, dict):
        raise ValueError(
            'Compiled complex JSON must be a BMS object with components, not a native task list; '
            'native tasks use the native_payload adapter'
        )
    effective_distance = bms.get('distance_constraint') if 'distance_constraint' in bms else distance_constraint
    effective_tfg = bms.get('constraint') if 'constraint' in bms else tfg_constraint
    validation_payload: dict[str, Any] = {'complex_components': bms.get('components', [])}
    if 'covalent_bonds' in bms:
        validation_payload['covalent_bonds'] = bms['covalent_bonds']
    if effective_distance is not None:
        validation_payload['distance_constraint'] = effective_distance
    if effective_tfg is not None:
        validation_payload['constraint'] = effective_tfg
    validate_chemistry(validation_payload)

    sequences = []
    for comp in bms.get('components', []):
        t = comp.get('type', 'protein')
        count = comp.get('count', 1)
        entry: dict[str, Any] = {'count': count}
        ids = comp.get('copy_ids')
        if ids is None:
            label = comp.get('id')
            ids = label if isinstance(label, list) else [label] if label and count == 1 else None
        if ids is not None:
            entry['id'] = copy.deepcopy(ids)
        if t in type_map:
            entry['sequence'] = comp['sequence']
            fields = ['modifications']
            if t in ('protein', 'peptide'):
                fields += ['unpairedMsa', 'pairedMsa', 'unpairedMsaPath', 'pairedMsaPath', 'templatesPath', 'msa']
            elif t == 'rna':
                fields += ['unpairedMsa', 'unpairedMsaPath']
            for key in fields:
                if key in comp:
                    entry[key] = copy.deepcopy(comp[key])
            sequences.append({type_map[t]: entry})
        elif t == 'ligand':
            if comp.get('ligand_file'):
                entry['ligand'] = 'FILE_' + comp['ligand_file']
            elif comp.get('ccd'):
                ccd = comp['ccd']
                entry['ligand'] = ccd if ccd.startswith('CCD_') else 'CCD_' + ccd
            else:
                entry['ligand'] = comp['smiles']
            sequences.append({'ligand': entry})
        elif t == 'ion':
            entry['ion'] = (comp.get('ion') or comp.get('element') or comp['ccd']).upper()
            sequences.append({'ion': entry})

    task: dict[str, Any] = {
        'name': _validate_sample_name(str(bms.get('name') or default_name)),
        'modelSeeds': [_validate_seed(s) for s in seeds],
        'sequences': sequences,
    }
    if 'covalent_bonds' in bms and bms['covalent_bonds'] is not None:
        task['covalent_bonds'] = copy.deepcopy(bms['covalent_bonds'])
    if effective_distance is not None:
        task['distance_constraint'] = copy.deepcopy(effective_distance)
    if effective_tfg is not None:
        task['constraint'] = copy.deepcopy(effective_tfg)
    return task


def build_native_opendde_input(
    *,
    seeds: Sequence[int],
    complexes: Sequence[Tuple[str, dict[str, Any]]] | None = None,
    sequences: Sequence[Tuple[str, str]] | None = None,
    native_payload: list[dict[str, Any]] | None = None,
    distance_constraint: dict[str, Any] | None = None,
    tfg_constraint: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    '''Shared native OpenDDE v2 JSON adapter for controller and Nextflow prep.'''
    if sum(value is not None for value in (complexes, sequences, native_payload)) != 1:
        raise ValueError('Exactly one compiled OpenDDE task roster is required')
    normalized_seeds = [_validate_seed(s) for s in seeds] if seeds else []
    if native_payload is not None:
        payload = copy.deepcopy(native_payload)
    elif complexes is not None:
        payload = [
            _convert_complex_entry(
                bms,
                name,
                normalized_seeds,
                distance_constraint=distance_constraint,
                tfg_constraint=tfg_constraint,
            )
            for name, bms in complexes
        ]
    else:
        assert sequences is not None
        payload = [
            {
                'name': _validate_sample_name(name),
                'modelSeeds': list(normalized_seeds),
                'sequences': [{'proteinChain': {'sequence': seq, 'count': 1}}],
            }
            for name, seq in sequences
        ]
    if not isinstance(payload, list) or not payload:
        raise ValueError('Compiled OpenDDE task roster must be a nonempty list')
    names = [_validate_sample_name(task.get('name')) for task in payload]
    if len(set(names)) != len(names):
        raise ValueError('Compiled OpenDDE task names must be unique')
    return payload


def _load_optional_json_object(raw_path: Any, label: str) -> dict[str, Any] | None:
    if not raw_path:
        return None
    path = Path(str(raw_path))
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError(f'{label} must contain a JSON object')
    return data


def load_native_opendde_input(params: dict[str, Any]) -> list[dict[str, Any]]:
    '''Read compiled native OpenDDE inputs without re-running the scientific compiler.'''
    from opendde_chemistry import validate_checkpoint_name

    if 'opendde_checkpoint' in params and params['opendde_checkpoint'] is not None:
        validate_checkpoint_name(params['opendde_checkpoint'])
    seeds = parse_seeds(params.get('opendde_seeds'), default='101')
    distance_constraint = _load_optional_json_object(
        params.get('opendde_distance_constraint_file'), 'opendde_distance_constraint_file'
    )
    tfg_constraint = _load_optional_json_object(
        params.get('opendde_tfg_constraint_file'), 'opendde_tfg_constraint_file'
    )
    complex_source = (
        params.get('complex_batch_dir')
        or params.get('complex_json_path')
        or params.get('opendde_complex_components_file')
    )
    if complex_source:
        source = Path(str(complex_source))
        files = sorted(p for p in source.glob('*.json') if p.is_file()) if source.is_dir() else [source]
        from lib.portable_inputs import bind_native_document
        return build_native_opendde_input(
            seeds=seeds,
            complexes=[
                (
                    path.stem,
                    bind_native_document(
                        json.loads(path.read_text(encoding='utf-8')),
                        'protenix-complex',
                        owner=path,
                    ),
                )
                for path in files
            ],
            distance_constraint=distance_constraint,
            tfg_constraint=tfg_constraint,
        )
    if params.get('sequence_batch_json_path'):
        entries = json.loads(Path(str(params['sequence_batch_json_path'])).read_text(encoding='utf-8'))
        if any(entry.get('complex_json') for entry in entries):
            raise ValueError('Compiled complex batch requires its complex_batch_dir')
        return build_native_opendde_input(
            seeds=seeds,
            sequences=[(entry['name'], entry['sequence']) for entry in entries],
        )
    if params.get('sequence_batch_entries') or params.get('complex_components'):
        raise ValueError('Controller MSA handoff requires compiled native complex/batch inputs')
    sequence = str(params.get('sequence_input') or '')
    if not sequence or not re.fullmatch(r'[A-Z]+', sequence):
        raise ValueError('Controller MSA handoff requires a compiled literal protein sequence_input')
    return build_native_opendde_input(
        seeds=seeds,
        sequences=[(str(params.get('sequence_name') or 'predicted'), sequence)],
    )


def load_json(path: Path) -> List[Dict[str, Any]]:
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, list):
        raise ValueError(f'Expected top-level list in {path}')
    return data


def dump_json(path: Path, payload: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding='utf-8')


def iter_rna_chains(payload: List[Dict[str, Any]]) -> Iterable[Tuple[int, int, Dict[str, Any]]]:
    for task_idx, task in enumerate(payload):
        sequences = task.get('sequences', [])
        if not isinstance(sequences, list):
            continue
        for seq_idx, wrapper in enumerate(sequences):
            if not isinstance(wrapper, dict):
                continue
            chain = wrapper.get('rnaSequence')
            if isinstance(chain, dict):
                yield task_idx, seq_idx, chain


def is_masked_protein_sequence(sequence: str) -> bool:
    return 'X' in str(sequence or '').upper()


def iter_protein_chains(payload: List[Dict[str, Any]]) -> Iterable[Tuple[int, int, Dict[str, Any]]]:
    for task_idx, task in enumerate(payload):
        sequences = task.get('sequences', [])
        if not isinstance(sequences, list):
            continue
        for seq_idx, wrapper in enumerate(sequences):
            if not isinstance(wrapper, dict):
                continue
            chain = wrapper.get('proteinChain')
            if isinstance(chain, dict):
                yield task_idx, seq_idx, chain


def summarize_payload(payload: List[Dict[str, Any]]) -> Dict[str, int]:
    protein_chains = 0
    total_residues = 0
    unique_sequences = set()
    for _task_idx, _seq_idx, chain in iter_protein_chains(payload):
        sequence = str(chain.get('sequence', '') or '').strip()
        if not sequence:
            continue
        protein_chains += 1
        total_residues += len(sequence)
        unique_sequences.add(sequence)
    return {
        'tasks': len(payload),
        'protein_chains': protein_chains,
        'unique_sequences': len(unique_sequences),
        'total_residues': total_residues,
    }


def _resolve_msa_storage_path(raw: str) -> Path:
    candidate = Path(raw)
    if candidate.is_absolute() and candidate.exists():
        return candidate
    try:
        api_root = str(Path(__file__).resolve().parents[1] / 'platform' / 'api')
        if api_root not in sys.path:
            sys.path.insert(0, api_root)
        from services.storage_paths import resolve_storage_path
        resolved = resolve_storage_path(raw)
        if resolved.exists() or not candidate.is_absolute():
            return resolved
    except Exception:
        pass
    return candidate


def _copy_or_gunzip_a3m(src: Path, dst: Path) -> None:
    raw = src.read_bytes()
    if src.suffix.lower() == '.gz' or raw.startswith(b'\x1f\x8b'):
        dst.write_bytes(gzip.decompress(raw))
    else:
        shutil.copy2(src, dst)


def _existing_msa_paths(chain: Dict[str, Any]) -> Tuple[Path | None, Path | None]:
    paired = chain.get('pairedMsaPath')
    unpaired = chain.get('unpairedMsaPath')
    paired_path = _resolve_msa_storage_path(paired) if isinstance(paired, str) and paired.strip() else None
    unpaired_path = _resolve_msa_storage_path(unpaired) if isinstance(unpaired, str) and unpaired.strip() else None
    return paired_path, unpaired_path


def _hydrate_precomputed_msa_dir(chain: Dict[str, Any]) -> None:
    '''Hydrate OpenDDE proteinChain.msa.precomputed_msa_dir into paired/unpaired paths.'''
    msa_info = chain.get('msa')
    if not isinstance(msa_info, dict):
        return
    precomputed_dir = msa_info.get('precomputed_msa_dir')
    if not isinstance(precomputed_dir, str) or not precomputed_dir.strip():
        return
    precomputed_path = _resolve_msa_storage_path(precomputed_dir)
    for fname in ('pairing.a3m', 'pairing.a3m.gz'):
        pairing = precomputed_path / fname
        if pairing.exists() and not chain.get('pairedMsaPath'):
            chain['pairedMsaPath'] = str(pairing.resolve())
            break
    for fname in ('non_pairing.a3m', 'non_pairing.a3m.gz'):
        non_pairing = precomputed_path / fname
        if non_pairing.exists() and not chain.get('unpairedMsaPath'):
            chain['unpairedMsaPath'] = str(non_pairing.resolve())
            break


def all_protein_chains_have_msa(payload: List[Dict[str, Any]]) -> bool:
    from biomodstack_msa_handoff import validate_a3m

    saw_protein = False
    complete = True
    for _task_idx, _seq_idx, chain in iter_protein_chains(payload):
        saw_protein = True
        _hydrate_precomputed_msa_dir(chain)
        paired_path, unpaired_path = _existing_msa_paths(chain)
        supplied = [path for path in (paired_path, unpaired_path) if path is not None]
        if not supplied and not any(chain.get(key) is not None for key in ('unpairedMsa', 'pairedMsa')):
            complete = False
            continue
        seq_str = str(chain.get('sequence', ''))
        if not is_masked_protein_sequence(seq_str):
            for path in supplied:
                validate_a3m(path, seq_str)
    return saw_protein and complete


def _materialize_precomputed_dirs(payload: List[Dict[str, Any]], base_dir: Path) -> None:
    '''Populate proteinChain.msa.precomputed_msa_dir alongside pairedMsaPath/unpairedMsaPath.'''
    for task_idx, seq_idx, chain in iter_protein_chains(payload):
        paired_path, unpaired_path = _existing_msa_paths(chain)
        if paired_path is None and unpaired_path is None:
            continue
        target_dir = (base_dir / f'task_{task_idx}_chain_{seq_idx}').resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        if unpaired_path is not None and unpaired_path.is_file():
            dst = target_dir / 'non_pairing.a3m'
            _copy_or_gunzip_a3m(unpaired_path, dst)
            chain['unpairedMsaPath'] = str(dst)
        if paired_path is not None and paired_path.is_file():
            dst = target_dir / 'pairing.a3m'
            _copy_or_gunzip_a3m(paired_path, dst)
            chain['pairedMsaPath'] = str(dst)
        chain['msa'] = {'precomputed_msa_dir': str(target_dir)}


def materialize_inline_opendde_msa(payload: List[Dict[str, Any]], inline_dir: Path) -> None:
    '''Validate inline A3Ms and ensure empty-MSA chains stay explicit without triggering search.'''
    from biomodstack_msa_handoff import _validate_a3m

    for task_idx, seq_idx, chain in iter_protein_chains(payload):
        sequence = str(chain.get('sequence', '') or '').strip()
        for inline_key, path_key, filename in (
            ('unpairedMsa', 'unpairedMsaPath', 'non_pairing.a3m'),
            ('pairedMsa', 'pairedMsaPath', 'pairing.a3m'),
        ):
            if inline_key not in chain or chain[inline_key] is None:
                continue
            text = str(chain[inline_key])
            if not text.strip() or is_masked_protein_sequence(sequence):
                a3m_bytes = f'>query\n{sequence}\n'.encode('utf-8')
            else:
                a3m_bytes = _validate_a3m(Path(filename), text.encode('utf-8'), sequence)
            if not chain.get(path_key):
                target_dir = (inline_dir / f'task_{task_idx}_chain_{seq_idx}').resolve()
                target_dir.mkdir(parents=True, exist_ok=True)
                target = target_dir / filename
                target.write_bytes(a3m_bytes)
                chain[path_key] = str(target)


def materialize_aux_opendde_inputs(
    payload: List[Dict[str, Any]],
    aux_dir: Path,
    *,
    use_template: bool = False,
    use_rna_msa: bool = False,
) -> None:
    # Materialize user-supplied RNA MSAs and guard unsupplied chains so local DB search never triggers.
    aux_dir = aux_dir.resolve()
    for task_idx, seq_idx, rna in iter_rna_chains(payload):
        sequence = str(rna.get('sequence', '') or '').strip()
        raw_inline = rna.get('unpairedMsa')
        existing_path = rna.get('unpairedMsaPath')
        if raw_inline is not None and not existing_path:
            text = str(raw_inline)
            content = text if text.strip() else f'>query\n{sequence}\n'
            if not content.endswith('\n'):
                content += '\n'
            dst = aux_dir / 'rna_msa' / f'task_{task_idx}_chain_{seq_idx}.a3m'
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(content, encoding='utf-8')
            rna['unpairedMsaPath'] = str(dst)
            rna.pop('unpairedMsa', None)
            existing_path = str(dst)
        if use_rna_msa and (not existing_path or not Path(str(existing_path)).is_file()):
            if existing_path and not Path(str(existing_path)).is_file():
                raise FileNotFoundError(f'Supplied RNA unpairedMsaPath does not exist: {existing_path}')
            dst = aux_dir / 'rna_msa' / f'task_{task_idx}_chain_{seq_idx}_empty.a3m'
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(f'>query\n{sequence}\n', encoding='utf-8')
            rna['unpairedMsaPath'] = str(dst)
    if use_template:
        for task_idx, seq_idx, chain in iter_protein_chains(payload):
            existing_tpl = chain.get('templatesPath')
            if existing_tpl:
                if not Path(str(existing_tpl)).is_file():
                    raise FileNotFoundError(f'Supplied protein templatesPath does not exist: {existing_tpl}')
                continue
            dst = aux_dir / 'templates' / f'task_{task_idx}_chain_{seq_idx}_empty.a3m'
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text('', encoding='utf-8')
            chain['templatesPath'] = str(dst)


def choose_backend(requested: str) -> str:
    backend = str(requested or 'auto').strip().lower()
    if backend == 'none':
        return 'none'
    from biomodstack_msa_policy import resolve_search_backend
    return resolve_search_backend(backend)


def _cached_a3m_path(cache_root: str | Path | None, sequence: str) -> Path | None:
    if not cache_root or not sequence:
        return None
    full_hash = hashlib.sha256(sequence.encode('utf-8')).hexdigest()
    candidate = Path(cache_root) / full_hash[:2] / f'{full_hash}.a3m.gz'
    return candidate if candidate.is_file() else None


def _iter_a3m_records(path: Path) -> List[Tuple[str, str]]:
    records: List[Tuple[str, str]] = []
    header: str | None = None
    seq_lines: List[str] = []
    open_func = gzip.open if str(path).endswith('.gz') else open
    with open_func(path, 'rt', encoding='utf-8') as handle:
        raw_lines = handle.read().splitlines()
    for raw_line in raw_lines:
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith('>'):
            if header is not None:
                records.append((header, ''.join(seq_lines)))
            header = line[1:] or 'query'
            seq_lines = []
        else:
            seq_lines.append(line)
    if header is not None:
        records.append((header, ''.join(seq_lines)))
    return records


def _write_sanitized_a3m(src: Path, dst: Path, *, query_sequence: str) -> int:
    expected_len = len(query_sequence)
    kept: List[Tuple[str, str]] = [('query', query_sequence)]
    seen = {query_sequence}
    for idx, (header, seq) in enumerate(_iter_a3m_records(src)):
        if idx == 0 and header.lower() == 'query':
            continue
        if len(re.sub(r'[a-z]', '', seq)) != expected_len:
            continue
        if seq in seen:
            continue
        kept.append((header, seq))
        seen.add(seq)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open('w', encoding='utf-8') as handle:
        for header, seq in kept:
            handle.write(f'>{header}\n{seq}\n')
    return len(kept)


def hydrate_chains_from_shared_cache(payload: List[Dict[str, Any]], out_dir: Path, cache_dir: str) -> int:
    if not cache_dir:
        return 0
    cache_root = Path(cache_dir)
    if not cache_root.is_dir():
        return 0
    from biomodstack_msa_handoff import validate_a3m

    hydrated = 0
    seq_to_dir: Dict[str, Path] = {}
    for _task_idx, _seq_idx, chain in iter_protein_chains(payload):
        _hydrate_precomputed_msa_dir(chain)
        paired_path, unpaired_path = _existing_msa_paths(chain)
        if (paired_path and paired_path.exists()) or (unpaired_path and unpaired_path.exists()):
            continue
        if any(chain.get(key) is not None for key in ('unpairedMsa', 'pairedMsa')):
            continue
        sequence = str(chain.get('sequence', '') or '').strip()
        if not sequence:
            continue
        cached = _cached_a3m_path(cache_root, sequence)
        if cached is None:
            continue
        validate_a3m(cached, sequence)
        msa_dir = seq_to_dir.get(sequence)
        if msa_dir is None:
            full_hash = hashlib.sha256(sequence.encode('utf-8')).hexdigest()
            msa_dir = (out_dir / 'local_msa_cache' / full_hash).resolve()
            msa_dir.mkdir(parents=True, exist_ok=True)
            _write_sanitized_a3m(cached, msa_dir / 'non_pairing.a3m', query_sequence=sequence)
            (msa_dir / 'pairing.a3m').write_text(f'>query\n{sequence}\n', encoding='utf-8')
            seq_to_dir[sequence] = msa_dir
        chain['pairedMsaPath'] = str((msa_dir / 'pairing.a3m').resolve())
        chain['unpairedMsaPath'] = str((msa_dir / 'non_pairing.a3m').resolve())
        hydrated += 1
    return hydrated


def write_msa_report(
    report_path: Path,
    payload: List[Dict[str, Any]],
    backend: str,
    stats: Dict[str, int],
) -> None:
    report: Dict[str, Any] = {
        'model': 'opendde',
        'model_version': 'opendde_v2',
        'backend': backend,
        'local_search_allowed': False,
        'use_template': False,
        'use_rna_msa': False,
        'tasks': stats['tasks'],
        'protein_chains': stats['protein_chains'],
        'unique_sequences': stats['unique_sequences'],
        'total_residues': stats['total_residues'],
        'chains': [],
    }
    for task_idx, seq_idx, chain in iter_protein_chains(payload):
        _hydrate_precomputed_msa_dir(chain)
        paired_path, unpaired_path = _existing_msa_paths(chain)
        sequence = str(chain.get('sequence', '') or '').strip()
        precomputed_dir = (chain.get('msa') or {}).get('precomputed_msa_dir') if isinstance(chain.get('msa'), dict) else None
        report['chains'].append({
            'task_index': task_idx,
            'sequence_index': seq_idx,
            'sequence_length': len(sequence),
            'sequence_sha256_16': hashlib.sha256(sequence.encode('utf-8')).hexdigest()[:16] if sequence else None,
            'paired_msa_path': str(paired_path.resolve()) if paired_path and paired_path.exists() else None,
            'unpaired_msa_path': str(unpaired_path.resolve()) if unpaired_path and unpaired_path.exists() else None,
            'precomputed_msa_dir': str(Path(precomputed_dir).resolve()) if precomputed_dir and Path(precomputed_dir).exists() else None,
            'has_paired_msa': bool(paired_path and paired_path.exists()),
            'has_unpaired_msa': bool(unpaired_path and unpaired_path.exists()),
        })
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2), encoding='utf-8')


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as handle:
        while chunk := handle.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _canonical_relative(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if not value or chr(92) in value or path.is_absolute() or any(part in ('', '.', '..') for part in value.split('/')):
        raise ValueError('publication path must be a contained canonical relative path')
    return path


def opendde_confidence_names(structure_name: str, *, dialect: str | None = None) -> dict[str, str]:
    if dialect == COLABFOLD_CUDA_AF3_DIALECT:
        if not re.fullmatch(r'([^/\\]+)\.cif', structure_name):
            raise ValueError(f'Not a native OpenDDE v2 colabfold-cuda AF3 CIF name: {structure_name!r}')
        stem = structure_name[:-4]
        return {
            'metrics': f'{stem}_summary_confidences.json',
            'pae': f'{stem}_confidences.json',
        }
    match = re.fullmatch(r'(.+)_sample_(\d+)\.cif', structure_name)
    if match is not None:
        sample, rank = match.groups()
        return {
            'metrics': f'{sample}_summary_confidence_sample_{rank}.json',
            'pae': f'{sample}_full_data_sample_{rank}.json',
        }
    cf_match = re.fullmatch(r'(.+?)(?:_seed\d+)?_sample(\d+)\.cif', structure_name)
    if cf_match is not None:
        stem = structure_name[:-4]
        return {
            'metrics': f'{stem}_summary_confidences.json',
            'pae': f'{stem}_confidences.json',
        }
    if dialect is None and re.fullmatch(r'([^/\\]+)\.cif', structure_name):
        stem = structure_name[:-4]
        return {
            'metrics': f'{stem}_summary_confidences.json',
            'pae': f'{stem}_confidences.json',
        }
    raise ValueError(f'Not a native OpenDDE v2 full structure name: {structure_name!r}')


def write_opendde_producer_publication(
    *,
    predictions_root: Path,
    output_manifest: Path,
    publication_dir: Path,
    published_structure_root: str,
    producer_sample: str | None = None,
    sequence_metadata: dict[str, Any] | None = None,
    structure_publication_dir: Path | None = None,
    run_manifest: Path | None = None,
    producer_dialect: str | None = None,
    producer_runtime_commit: str | None = None,
    runtime_backend: str | None = None,
    fp8_enabled: bool | None = None,
) -> dict[str, Any]:
    '''Build producer_candidates.json + producer_publication + structure_publication for OpenDDE v2.'''
    root = predictions_root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError('predictions_root must be a directory')

    if run_manifest is not None and run_manifest.is_file() and not run_manifest.is_symlink():
        try:
            rm_payload = json.loads(run_manifest.read_text(encoding='utf-8'))
        except Exception:
            rm_payload = None
        if isinstance(rm_payload, dict) and (
            rm_payload.get('runtime_backend') == 'colabfold_cuda'
            or rm_payload.get('producer_dialect') == COLABFOLD_CUDA_AF3_DIALECT
        ):
            if producer_dialect is None:
                producer_dialect = str(rm_payload.get('producer_dialect') or COLABFOLD_CUDA_AF3_DIALECT)
            if producer_runtime_commit is None:
                producer_runtime_commit = str(
                    rm_payload.get('producer_runtime_commit')
                    or rm_payload.get('upstream_commit')
                    or COLABFOLD_CUDA_COMMIT
                )
            if runtime_backend is None:
                runtime_backend = str(rm_payload.get('runtime_backend') or 'colabfold_cuda')
            if fp8_enabled is None and rm_payload.get('fp8_enabled') is not None:
                fp8_enabled = bool(rm_payload['fp8_enabled'])

    native_candidates: list[dict[str, Any]] = []
    for path in sorted(root.rglob('*'), key=lambda item: item.relative_to(root).as_posix()):
        if not path.is_file() or path.is_symlink():
            continue
        if path.suffix.lower() not in ('.cif', '.mmcif'):
            continue
        relative = path.relative_to(root).as_posix()
        if PurePosixPath(relative).as_posix() != relative:
            raise ValueError('producer output key is noncanonical')
        rank_match = _RANK_PATTERN.search(path.name)
        rank_val = int(rank_match.group(1)) if rank_match is not None else (
            0 if producer_dialect == COLABFOLD_CUDA_AF3_DIALECT else None
        )
        cand_row: dict[str, Any] = {
            'producer_method': 'opendde',
            'producer_sample': producer_sample,
            'producer_rank': rank_val,
            'producer_output_key': relative,
            'producer_artifact_sha256': _sha256_file(path),
            'source_format': 'mmcif',
        }
        if producer_dialect is not None:
            cand_row['producer_dialect'] = producer_dialect
        if producer_runtime_commit is not None:
            cand_row['producer_runtime_commit'] = producer_runtime_commit
        if runtime_backend is not None:
            cand_row['runtime_backend'] = runtime_backend
        if fp8_enabled is not None:
            cand_row['fp8_enabled'] = bool(fp8_enabled)
        native_candidates.append(cand_row)
    if not native_candidates:
        raise ValueError('OpenDDE producer emitted no mmCIF structure candidates')

    if sequence_metadata is not None:
        required = {
            'producer_artifact_id', 'producer_artifact_key', 'producer_sample',
            'producer_sequence', 'producer_fold', 'producer_rank',
            'producer_submission_id', 'producer_submission_name', 'original_submission_identity',
        }
        if (
            not isinstance(sequence_metadata, dict)
            or set(sequence_metadata) != required
            or sequence_metadata['producer_artifact_id'] != sequence_metadata['producer_artifact_key']
            or sequence_metadata['producer_sample'] != sequence_metadata['producer_artifact_id']
        ):
            raise ValueError('typed sequence producer metadata is invalid')
        prefix = str(_canonical_relative(sequence_metadata['producer_artifact_key']))
        manifest: dict[str, Any] = {
            'schema_name': 'sequence_structure_producer_candidates',
            'schema_version': 1,
            'candidates': [
                dict(
                    sequence_metadata,
                    producer_method=row['producer_method'],
                    producer_rank=row['producer_rank'],
                    producer_output_key=prefix + '/' + row['producer_output_key'],
                    producer_artifact_sha256=row['producer_artifact_sha256'],
                    source_format=row['source_format'],
                    **{k: row[k] for k in _OPTIONAL_PRODUCER_META_KEYS if k in row},
                )
                for row in native_candidates
            ],
        }
    else:
        manifest = {
            'schema_name': 'structure_producer_candidates',
            'schema_version': 1,
            'candidates': native_candidates,
        }

    manifest_bytes = (json.dumps(manifest, sort_keys=True, separators=(',', ':')) + '\n').encode('utf-8')
    manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()
    target_root = _canonical_relative(published_structure_root) / manifest_digest
    staged_root = (
        structure_publication_dir
        if structure_publication_dir is not None
        else publication_dir.parent / 'structure_publication'
    ) / manifest_digest

    staged_sources: dict[PurePosixPath, Path] = {}
    bindings: list[dict[str, Any]] = []
    destinations: set[str] = set()
    for native, candidate in zip(native_candidates, manifest['candidates'], strict=True):
        relative = _canonical_relative(native['producer_output_key'])
        source = root.joinpath(*relative.parts)
        if source.is_symlink() or not source.resolve(strict=True).is_relative_to(root):
            raise ValueError('publication source escaped native predictions root')
        digest = _sha256_file(source)
        if digest != candidate['producer_artifact_sha256']:
            raise ValueError('publication source changed after manifest creation')
        destination = (target_root / relative).as_posix()
        if destination in destinations:
            raise ValueError('publication has duplicate native destinations')
        destinations.add(destination)
        staged_sources[relative] = source
        cand_dialect = candidate.get('producer_dialect') or producer_dialect
        cand_commit = candidate.get('producer_runtime_commit') or producer_runtime_commit
        cand_backend = candidate.get('runtime_backend') or runtime_backend
        cand_fp8 = candidate.get('fp8_enabled') if 'fp8_enabled' in candidate else fp8_enabled
        binding: dict[str, Any] = {
            'producer_output_key': candidate['producer_output_key'],
            'published_relative_path': destination,
            'sha256': digest,
            'size_bytes': source.stat().st_size,
            'source_format': candidate['source_format'],
        }
        if cand_dialect is not None:
            binding['producer_dialect'] = cand_dialect
        if cand_commit is not None:
            binding['producer_runtime_commit'] = cand_commit
        if cand_backend is not None:
            binding['runtime_backend'] = cand_backend
        if cand_fp8 is not None:
            binding['fp8_enabled'] = bool(cand_fp8)
        is_native_opendde_cif = (
            source.suffix.lower() == '.cif'
            and (
                cand_dialect == COLABFOLD_CUDA_AF3_DIALECT
                or bool(re.fullmatch(r'(.+)_sample_(\d+)\.cif', source.name))
                or bool(re.fullmatch(r'(.+?)(?:_seed\d+)?_sample(\d+)\.cif', source.name))
            )
        )
        if is_native_opendde_cif:
            confidence: dict[str, Any] = {}
            for kind, name in opendde_confidence_names(source.name, dialect=cand_dialect).items():
                companion = source.with_name(name)
                if companion.exists() and not companion.is_symlink() and companion.resolve(strict=True).is_relative_to(root):
                    raw = companion.read_bytes()
                    companion_rel = relative.with_name(name)
                    staged_sources[companion_rel] = companion
                    confidence[kind] = {
                        'published_relative_path': (target_root / companion_rel).as_posix(),
                        'sha256': hashlib.sha256(raw).hexdigest(),
                        'size_bytes': len(raw),
                    }
            binding['confidence'] = confidence
        bindings.append(binding)

    for pattern in ('*confidence*.json', '*full_data*.json', '*_ranking_scores.csv'):
        for companion in root.rglob(pattern):
            if companion.is_file() and not companion.is_symlink() and companion.resolve(strict=True).is_relative_to(root):
                staged_sources[_canonical_relative(companion.relative_to(root).as_posix())] = companion

    for relative, source in staged_sources.items():
        staged = staged_root.joinpath(*relative.parts)
        staged.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, staged)

    descriptor: dict[str, Any] = {
        'schema_name': 'structure_producer_publication',
        'schema_version': 1,
        'producer_manifest': {
            'relative_path': f'run/opendde/producer/{manifest_digest}/producer_candidates.json',
            'sha256': manifest_digest,
        },
        'bindings': bindings,
    }
    if producer_dialect is not None:
        descriptor['producer_dialect'] = producer_dialect
    if producer_runtime_commit is not None:
        descriptor['producer_runtime_commit'] = producer_runtime_commit
    if runtime_backend is not None:
        descriptor['runtime_backend'] = runtime_backend
    if fp8_enabled is not None:
        descriptor['fp8_enabled'] = bool(fp8_enabled)
    dest_dir = publication_dir / manifest_digest
    dest_dir.mkdir(parents=True, exist_ok=True)
    (dest_dir / 'producer_candidates.json').write_bytes(manifest_bytes)
    (dest_dir / 'publication.json').write_text(
        json.dumps(descriptor, sort_keys=True, separators=(',', ':')) + '\n',
        encoding='utf-8',
    )
    if run_manifest is not None:
        manifest_src = run_manifest.resolve(strict=True)
        if run_manifest.is_symlink() or not manifest_src.is_file():
            raise ValueError('run_manifest must be a regular file')
        shutil.copyfile(manifest_src, dest_dir / 'opendde_run_manifest.json')
    output_manifest.parent.mkdir(parents=True, exist_ok=True)
    output_manifest.write_bytes(manifest_bytes)
    return descriptor


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Prepare OpenDDE v2 controller MSA inputs or write producer publication')
    parser.add_argument('--write-publication', action='store_true', help='Write OpenDDE producer_candidates.json and publication metadata')
    parser.add_argument('--predictions-root', type=Path, default=None)
    parser.add_argument('--producer-sample', default=None)
    parser.add_argument('--producer-sample-base64', default=None)
    parser.add_argument('--sequence-metadata-base64', default=None)
    parser.add_argument('--publication-dir', type=Path, default=None)
    parser.add_argument('--published-structure-root', default=None)
    parser.add_argument('--structure-publication-dir', type=Path, default=None)
    parser.add_argument('--run-manifest', type=Path, default=None)
    parser.add_argument('--producer-dialect', default=None)
    parser.add_argument('--producer-runtime-commit', default=None)
    parser.add_argument('--runtime-backend', default=None)
    parser.add_argument('--fp8-enabled', default=None)
    parser.add_argument('--output', type=Path, default=None)

    parser.add_argument('--generated-service', default='', choices=['', 'opendde:generated_msa'])
    parser.add_argument('--prepared-inputs', default='', help='Controller-owned portable MSA input directory')
    parser.add_argument('--prepared-sha256', default='', help='Envelope-bound MSA manifest digest')
    parser.add_argument('--input_json', default='', help='Input OpenDDE JSON')
    parser.add_argument('--output_json', default='', help='Output JSON with MSA paths')
    parser.add_argument('--out_dir', default='', help='Working directory for MSA artifacts')
    parser.add_argument('--backend', default='auto', choices=['auto', 'colabfold_api', 'neurosnap_api', 'none', 'local'])
    parser.add_argument('--msa-layout', default='paths', choices=['paths', 'precomputed_dir'])
    parser.add_argument('--colabfold-api-host', default=DEFAULT_COLABFOLD_API_HOST)
    parser.add_argument('--cache-dir', default=os.getenv('BMS_MSA_CACHE') or '')
    parser.add_argument('--cache-only', action='store_true')
    parser.add_argument('--use-template', default='false')
    parser.add_argument('--use-rna-msa', default='false')
    parser.add_argument('--report_json', default='')
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.write_publication:
        if not args.predictions_root or not args.publication_dir or not args.published_structure_root or not args.output:
            raise ValueError('--write-publication requires --predictions-root, --publication-dir, --published-structure-root, and --output')
        sample = args.producer_sample
        if args.producer_sample_base64 is not None:
            sample = base64.b64decode(args.producer_sample_base64, validate=True).decode('utf-8')
        seq_meta = None
        if args.sequence_metadata_base64 is not None:
            seq_meta = json.loads(base64.b64decode(args.sequence_metadata_base64, validate=True).decode('utf-8'))
        fp8_val: bool | None = None
        if args.fp8_enabled is not None:
            norm_fp8 = str(args.fp8_enabled).strip().lower()
            if norm_fp8 in {'1', 'true', 'yes', 'on'}:
                fp8_val = True
            elif norm_fp8 in {'0', 'false', 'no', 'off'}:
                fp8_val = False
            else:
                raise ValueError(f'Invalid --fp8-enabled value: {args.fp8_enabled!r}')
        write_opendde_producer_publication(
            predictions_root=args.predictions_root,
            output_manifest=args.output,
            publication_dir=args.publication_dir,
            published_structure_root=args.published_structure_root,
            structure_publication_dir=args.structure_publication_dir,
            producer_sample=sample,
            sequence_metadata=seq_meta,
            run_manifest=args.run_manifest,
            producer_dialect=args.producer_dialect,
            producer_runtime_commit=args.producer_runtime_commit,
            runtime_backend=args.runtime_backend,
            fp8_enabled=fp8_val,
        )
        return 0

    if not args.input_json or not args.output_json or not args.out_dir:
        raise ValueError('--input_json, --output_json, and --out_dir are required')

    if not args.prepared_inputs:
        selected_backend = choose_backend(args.backend)
    else:
        selected_backend = 'controller_prepared'

    input_json = Path(args.input_json).expanduser().resolve()
    output_json = Path(args.output_json).expanduser().resolve()
    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    payload = load_json(input_json)
    stats = summarize_payload(payload)
    t_cnt, p_cnt, u_cnt, r_cnt = stats['tasks'], stats['protein_chains'], stats['unique_sequences'], stats['total_residues']
    print(f'[prepare_opendde_msa] input stats: tasks={t_cnt} protein_chains={p_cnt} unique_sequences={u_cnt} total_residues={r_cnt}', flush=True)

    use_template = str(args.use_template).strip().lower() in {'1', 'true', 'yes', 'on'}
    use_rna_msa = str(args.use_rna_msa).strip().lower() in {'1', 'true', 'yes', 'on'}

    if stats['protein_chains'] == 0 or selected_backend == 'none':
        materialize_aux_opendde_inputs(payload, out_dir / 'aux_inputs', use_template=use_template, use_rna_msa=use_rna_msa)
        dump_json(output_json, payload)
        if args.report_json:
            write_msa_report(Path(args.report_json).expanduser().resolve(), payload, 'none', stats)
        return 0

    if args.generated_service and os.environ.get('BMS_COMPONENT_CONTEXT'):
        if args.prepared_inputs:
            raise ValueError('Generated service and direct prepared inputs are distinct authorities')
        from component_adapter import await_external_service
        import importlib.util
        handoff_path = REPO_ROOT / 'platform' / 'api' / 'services' / 'model_msa_handoff.py'
        spec = importlib.util.spec_from_file_location('bms_model_msa_handoff', handoff_path)
        handoff = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(handoff)
        source, sha = await_external_service(args.generated_service, handoff.generated_opendde_request(payload))
        args.prepared_inputs, args.prepared_sha256 = str(source), sha

    if args.prepared_inputs:
        from biomodstack_msa_handoff import hydrate_prepared_protenix_task
        payload = hydrate_prepared_protenix_task(payload, Path(args.prepared_inputs), args.prepared_sha256)
        materialize_inline_opendde_msa(payload, out_dir / 'inline_msa')
        materialize_aux_opendde_inputs(payload, out_dir / 'aux_inputs', use_template=use_template, use_rna_msa=use_rna_msa)
        if args.msa_layout == 'precomputed_dir':
            _materialize_precomputed_dirs(payload, out_dir / 'precomputed_msa')
        dump_json(output_json, payload)
        if args.report_json:
            write_msa_report(Path(args.report_json).expanduser().resolve(), payload, 'controller_prepared', stats)
        return 0

    materialize_inline_opendde_msa(payload, out_dir / 'inline_msa')
    hydrated = hydrate_chains_from_shared_cache(payload, out_dir, args.cache_dir) if args.cache_dir else 0
    if all_protein_chains_have_msa(payload):
        materialize_aux_opendde_inputs(payload, out_dir / 'aux_inputs', use_template=use_template, use_rna_msa=use_rna_msa)
        if args.msa_layout == 'precomputed_dir':
            _materialize_precomputed_dirs(payload, out_dir / 'precomputed_msa')
        dump_json(output_json, payload)
        backend_label = 'cache' if hydrated else 'precomputed'
        if args.report_json:
            write_msa_report(Path(args.report_json).expanduser().resolve(), payload, backend_label, stats)
        return 0

    raise RuntimeError(
        'Missing controller-prepared OpenDDE MSA inputs. Neurosnap/ColabFold API preparation '
        'must finish on BMS before inference; local worker search is forbidden.'
    )


if __name__ == '__main__':
    raise SystemExit(main())
