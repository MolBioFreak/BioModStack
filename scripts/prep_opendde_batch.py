#!/usr/bin/env python3
"""Prepare OpenDDE v2 batch validation inputs from binder design PDBs.

Strictly v2-only (opendde_v2 default; opendde_v2_co allowed; opendde_v1 rejected).
Dual Vast + Colab compatible: forbids local template search, target anchoring,
and RNA MSA search (--use_template false --use_rna_msa false).

By default, each input PDB becomes one OpenDDE v2 entry with one proteinChain
entity per observed chain, preserving original PDB chain IDs and order.
When --external-target-as-target is enabled, composes each entry from binder
chains in the source PDB plus target chains (and optional target ions) from
--target_pdb, and emits rewritten reference PDBs plus chain_roles.json.

Blind refolding is unconstrained by default. When --enable_epitope_constraint
is explicitly requested and epitope residues are supplied, emits native
OpenDDE v2 trunk distance_constraint.site bounds (<= 32 A).
"""

from __future__ import annotations

import argparse
import copy
import difflib
import json
import re
import string
import sys
import warnings
from collections import OrderedDict
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from opendde_chemistry import (
    ALLOWED_CHECKPOINTS,
    MAX_DISTANCE_CONSTRAINT_ANGSTROM,
    MODEL_VERSION,
    WEIGHTS_LICENSE,
    validate_checkpoint_name,
    validate_chemistry,
)

AA_CODES = {
    'ALA': 'A', 'ARG': 'R', 'ASN': 'N', 'ASP': 'D', 'CYS': 'C',
    'GLN': 'Q', 'GLU': 'E', 'GLY': 'G', 'HIS': 'H', 'ILE': 'I',
    'LEU': 'L', 'LYS': 'K', 'MET': 'M', 'PHE': 'F', 'PRO': 'P',
    'SER': 'S', 'THR': 'T', 'TRP': 'W', 'TYR': 'Y', 'VAL': 'V',
}

ION_CODES = {'ZN', 'MG', 'CA', 'NA', 'K', 'MN', 'FE', 'CO', 'NI', 'CU', 'CL'}


def parse_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {'1', 'true', 'yes', 'on'}:
        return True
    if normalized in {'0', 'false', 'no', 'off'}:
        return False
    raise ValueError(f'Invalid boolean value: {value!r}')


def _model_allowed(
    *, saw_model_records: bool, current_model: int | None, model_number: int | None
) -> bool:
    if not saw_model_records:
        return True
    if model_number is None:
        return current_model == 1
    return current_model == model_number


def extract_chain_sequences(
    pdb_path: Path,
    *,
    chain_filter: set[str] | None = None,
    model_number: int | None = None,
    residue_positions: dict[tuple[str, int, str], int] | None = None,
    residue_identities: dict[str, list[list[object]]] | None = None,
) -> list[tuple[str, str]]:
    chain_sequences: OrderedDict[str, list[str]] = OrderedDict()
    seen_residues: dict[str, set[tuple[int, str]]] = {}
    current_model: int | None = None
    saw_model_records = False

    with pdb_path.open(encoding='utf-8', errors='replace') as handle:
        for line in handle:
            record = line[:6].strip().upper()
            if record == 'MODEL':
                saw_model_records = True
                try:
                    current_model = int(line[10:14].strip())
                except Exception:
                    current_model = None
                continue
            if record == 'ENDMDL':
                current_model = None
                continue
            if record != 'ATOM' or len(line) < 27:
                continue
            if not _model_allowed(
                saw_model_records=saw_model_records,
                current_model=current_model,
                model_number=model_number,
            ):
                continue
            if line[12:16].strip() != 'CA':
                continue

            res_name = line[17:20].strip()
            chain_id = line[21].strip() or '_'
            if chain_filter and chain_id not in chain_filter:
                continue
            try:
                res_num = int(line[22:26].strip())
            except ValueError:
                continue
            insertion_code = line[26].strip()

            aa = AA_CODES.get(res_name)
            if aa is None:
                continue

            if chain_id not in chain_sequences:
                chain_sequences[chain_id] = []
                seen_residues[chain_id] = set()

            residue_key = (res_num, insertion_code)
            if residue_key in seen_residues[chain_id]:
                continue

            seen_residues[chain_id].add(residue_key)
            chain_sequences[chain_id].append(aa)
            if residue_positions is not None:
                residue_positions[(chain_id, res_num, insertion_code)] = len(chain_sequences[chain_id])
            if residue_identities is not None:
                residue_identities.setdefault(chain_id, []).append([res_num, insertion_code, res_name])

    return [(cid, ''.join(seq)) for cid, seq in chain_sequences.items() if seq]


def _iter_filtered_pdb_records(
    pdb_path: Path,
    *,
    chain_filter: set[str] | None = None,
    model_number: int | None = None,
    include_ions: bool = False,
):
    current_model: int | None = None
    saw_model_records = False

    with pdb_path.open(encoding='utf-8', errors='replace') as handle:
        for raw_line in handle:
            line = raw_line.rstrip('\n')
            record = line[:6].strip().upper()
            if record == 'MODEL':
                saw_model_records = True
                try:
                    current_model = int(line[10:14].strip())
                except Exception:
                    current_model = None
                continue
            if record == 'ENDMDL':
                current_model = None
                continue
            if not _model_allowed(
                saw_model_records=saw_model_records,
                current_model=current_model,
                model_number=model_number,
            ):
                continue

            if record == 'ATOM':
                chain_id = line[21].strip() or '_'
                if chain_filter and chain_id not in chain_filter:
                    continue
                yield line
                continue

            if include_ions and record == 'HETATM':
                residue_name = line[17:20].strip().upper()
                element = line[76:78].strip().upper() if len(line) >= 78 else ''
                ion_code = residue_name if residue_name in ION_CODES else element if element in ION_CODES else None
                if not ion_code:
                    continue
                chain_id = line[21].strip() or '_'
                if chain_filter and chain_id not in chain_filter:
                    continue
                yield line


def _remap_chain_id(record_line: str, new_chain_id: str) -> str:
    return f'{record_line[:21]}{new_chain_id[:1]}{record_line[22:]}'


def _ordered_unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        ordered.append(item)
    return ordered


def _choose_target_aliases(
    source_chain_ids: list[str],
    binder_chain_ids: list[str],
    target_chain_count: int,
) -> list[str]:
    aliases = [cid for cid in source_chain_ids if cid not in binder_chain_ids]
    if len(aliases) >= target_chain_count:
        return aliases[:target_chain_count]

    taken = set(source_chain_ids)
    for candidate in string.ascii_uppercase + string.ascii_lowercase + string.digits:
        if candidate in taken:
            continue
        aliases.append(candidate)
        taken.add(candidate)
        if len(aliases) >= target_chain_count:
            break
    if len(aliases) < target_chain_count:
        raise ValueError('Could not allocate enough target chain aliases for OpenDDE v2 batch input')
    return aliases


def _best_sequence_similarity(sequence: str, candidates: list[str]) -> float:
    best = 0.0
    for candidate in candidates:
        if not candidate:
            continue
        best = max(best, difflib.SequenceMatcher(a=sequence, b=candidate).ratio())
    return best


def _resolve_binder_source_chains(
    source_chain_sequences: list[tuple[str, str]],
    *,
    explicit_binder_source_chains: list[str],
    default_binder_chains: list[str],
    external_target_sequences: list[tuple[str, str]],
) -> list[str]:
    source_chain_ids = [cid for cid, _seq in source_chain_sequences]
    if explicit_binder_source_chains:
        resolved = [cid for cid in source_chain_ids if cid in explicit_binder_source_chains]
        if not resolved:
            raise ValueError(
                f'Requested binder_source_chains {explicit_binder_source_chains} were not present; found {source_chain_ids}'
            )
        return resolved

    if default_binder_chains:
        resolved = [cid for cid in source_chain_ids if cid in default_binder_chains]
        if resolved:
            return resolved

    target_sequences = [seq for _cid, seq in external_target_sequences if seq]
    target_like = [
        cid
        for cid, seq in source_chain_sequences
        if _best_sequence_similarity(seq, target_sequences) >= 0.90
    ]
    if target_like:
        resolved = [cid for cid in source_chain_ids if cid not in set(target_like)]
        if resolved:
            return resolved

    if len(source_chain_ids) > len(external_target_sequences) + 1:
        inferred_count = len(source_chain_ids) - len(external_target_sequences)
        resolved = source_chain_ids[:max(1, inferred_count)]
        if resolved:
            return resolved

    return source_chain_ids


def write_reference_pdb(
    out_path: Path,
    *,
    binder_source_pdb: Path,
    binder_source_chains: list[str],
    target_pdb: Path,
    target_source_chains: list[str],
    target_alias_map: dict[str, str],
    target_model_number: int | None,
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open('w', encoding='utf-8') as handle:
        handle.write('MODEL        1\n')
        for line in _iter_filtered_pdb_records(
            binder_source_pdb,
            chain_filter=set(binder_source_chains),
            model_number=1,
            include_ions=False,
        ):
            handle.write(f'{line}\n')
        for line in _iter_filtered_pdb_records(
            target_pdb,
            chain_filter=set(target_source_chains),
            model_number=target_model_number,
            include_ions=False,
        ):
            src_chain = line[21].strip() or '_'
            handle.write(f'{_remap_chain_id(line, target_alias_map[src_chain])}\n')
        for line in _iter_filtered_pdb_records(
            target_pdb,
            chain_filter=set(target_source_chains),
            model_number=target_model_number,
            include_ions=True,
        ):
            if not line.startswith('HETATM'):
                continue
            src_chain = line[21].strip() or '_'
            handle.write(f'{_remap_chain_id(line, target_alias_map[src_chain])}\n')
        handle.write('ENDMDL\nEND\n')


def extract_target_ion_counts(
    target_pdb: Path | None,
    *,
    target_chains: set[str] | None = None,
    model_number: int | None = None,
) -> OrderedDict[str, int]:
    counts: OrderedDict[str, int] = OrderedDict()
    if target_pdb is None or not target_pdb.exists():
        return counts

    current_model: int | None = None
    saw_model_records = False
    seen_sites: set[tuple[str, str, str, str]] = set()

    with target_pdb.open(encoding='utf-8', errors='replace') as handle:
        for line in handle:
            record = line[:6].strip().upper()
            if record == 'MODEL':
                saw_model_records = True
                try:
                    current_model = int(line[10:14].strip())
                except Exception:
                    current_model = None
                continue
            if record == 'ENDMDL':
                current_model = None
                continue
            if record != 'HETATM':
                continue
            if not _model_allowed(
                saw_model_records=saw_model_records,
                current_model=current_model,
                model_number=model_number,
            ):
                continue

            residue_name = line[17:20].strip().upper()
            chain_id = line[21].strip() or '_'
            residue_number = line[22:26].strip()
            element = line[76:78].strip().upper() if len(line) >= 78 else ''
            ion_code = residue_name if residue_name in ION_CODES else element if element in ION_CODES else None
            if not ion_code:
                continue
            if target_chains and chain_id not in target_chains:
                continue

            site_key = (ion_code, chain_id, residue_number, line[26:27].strip())
            if site_key in seen_sites:
                continue
            seen_sites.add(site_key)
            counts[ion_code] = counts.get(ion_code, 0) + 1

    return counts


def infer_internal_chain_roles(
    chain_sequences: list[tuple[str, str]],
    *,
    default_binder_chains: list[str],
    configured_target_chains: set[str],
) -> tuple[list[str], list[str]]:
    entry_chain_ids = [cid for cid, _seq in chain_sequences]
    target_chain_ids = [cid for cid in entry_chain_ids if cid in configured_target_chains]
    binder_chain_ids = [cid for cid in entry_chain_ids if cid in default_binder_chains]

    if not binder_chain_ids and target_chain_ids:
        binder_chain_ids = [cid for cid in entry_chain_ids if cid not in target_chain_ids]
    if not binder_chain_ids:
        binder_chain_ids = list(entry_chain_ids)

    return _ordered_unique(binder_chain_ids), _ordered_unique(target_chain_ids)


def resolve_epitope_residues(
    raw: str,
    residue_positions: dict[tuple[str, int, str], int],
    aliases: dict[str, str],
) -> list[tuple[str, int]]:
    reverse_aliases: dict[str, list[str]] = {}
    for src_chain, dst_chain in (aliases or {}).items():
        reverse_aliases.setdefault(dst_chain, []).append(src_chain)

    max_pos_by_chain: dict[str, int] = {}
    for (cid, _num, _ins), pos in residue_positions.items():
        if pos > max_pos_by_chain.get(cid, 0):
            max_pos_by_chain[cid] = pos

    result: list[tuple[str, int]] = []
    for token in (raw or '').split(','):
        token = token.strip()
        if not token:
            continue
        colon = re.fullmatch(r'([^:\s]+)\s*:\s*(-?[0-9]+)([A-Za-z]?)', token)
        if colon:
            chain, number, insertion = colon.group(1), int(colon.group(2)), colon.group(3)
            if (chain, number, insertion) in residue_positions:
                result.append((aliases.get(chain, chain), residue_positions[(chain, number, insertion)]))
                continue
            rev_matches = [
                (chain, residue_positions[(src_c, number, insertion)])
                for src_c in reverse_aliases.get(chain, ())
                if (src_c, number, insertion) in residue_positions
            ]
            if len(rev_matches) == 1:
                result.append(rev_matches[0])
                continue
            if not insertion and number >= 1:
                if chain in max_pos_by_chain:
                    if number <= max_pos_by_chain[chain]:
                        result.append((aliases.get(chain, chain), number))
                        continue
                elif chain in reverse_aliases:
                    rev_max = max((max_pos_by_chain.get(src_c, 0) for src_c in reverse_aliases[chain]), default=0)
                    if number <= rev_max:
                        result.append((chain, number))
                        continue
                elif not residue_positions:
                    result.append((aliases.get(chain, chain), number))
                    continue
            warnings.warn(f'Epitope {token!r} has no unique selected source residue')
            continue
        matches = [
            (aliases.get(chain, chain), position)
            for (chain, number, insertion), position in residue_positions.items()
            if token == f'{chain}{number}{insertion}'
        ]
        if not matches:
            matches = [
                (aliases[chain], position)
                for (chain, number, insertion), position in residue_positions.items()
                if chain in aliases and token == f'{aliases[chain]}{number}{insertion}'
            ]
        if len(matches) != 1:
            warnings.warn(f'Epitope {token!r} has no unique selected source residue')
            continue
        result.append(matches[0])
    return result


def parse_seeds(raw: str | None) -> list[int]:
    seeds: list[int] = []
    for token in str(raw or '').split(','):
        token = token.strip()
        if not token:
            continue
        seeds.append(int(token))
    return seeds or [101]


def _load_optional_constraint(raw_json: str | None, raw_file: str | None, label: str) -> dict[str, object] | None:
    text = (raw_json or '').strip()
    if text and text.lower() not in {'null', 'none'}:
        payload = json.loads(text)
    elif (raw_file or '').strip():
        payload = json.loads(Path(str(raw_file).strip()).read_text(encoding='utf-8'))
    else:
        return None
    if not isinstance(payload, dict) or not payload:
        raise ValueError(f'OpenDDE {label} must be a non-empty JSON object')
    return payload


def _canonicalize_copy(item: dict[str, object], *, default_copy: int | None = None, label: str = 'selector') -> dict[str, object]:
    out = copy.deepcopy(item)
    if 'copy_index' in out:
        ci = out.pop('copy_index')
        if ci is not None:
            if 'copy' in out and out['copy'] is not None and out['copy'] != ci:
                raise ValueError(f'Conflicting copy and copy_index in {label}')
            out['copy'] = ci
    if default_copy is not None and out.get('copy') is None:
        out['copy'] = default_copy
    return out


def _positional_chain_letter(index_zero_based: int) -> str:
    alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
    n = index_zero_based
    chars: list[str] = []
    while True:
        chars.append(alphabet[n % 26])
        n = n // 26 - 1
        if n < 0:
            break
    return ''.join(reversed(chars))


def build_entry(
    name: str,
    chain_sequences: list[tuple[str, str]],
    seeds: list[int],
    *,
    target_ion_counts: OrderedDict[str, int] | None = None,
    binder_chain_ids: list[str] | None = None,
    target_chain_ids: set[str] | None = None,
    epitope_residues: list[tuple[str, int]] | None = None,
    enable_epitope_constraint: bool = False,
    epitope_max_distance: float = 8.0,
    distance_constraint: dict[str, object] | None = None,
    tfg_constraint: dict[str, object] | None = None,
    use_tfg_guidance: bool = False,
    target_alias_map: dict[str, str] | None = None,
) -> dict[str, object]:
    if not chain_sequences:
        raise ValueError(f'No amino-acid chain sequences found for {name}')

    sequences: list[dict[str, object]] = [
        {
            'proteinChain': {
                'id': [chain_id],
                'sequence': sequence,
                'count': 1,
            }
        }
        for chain_id, sequence in chain_sequences
    ]
    bms_components: list[dict[str, object]] = [
        {'type': 'protein', 'sequence': sequence, 'count': 1, 'copy_ids': [chain_id]}
        for chain_id, sequence in chain_sequences
    ]
    for ion_code, count in (target_ion_counts or {}).items():
        sequences.append({'ion': {'ion': ion_code, 'count': int(count)}})
        bms_components.append({'type': 'ion', 'ion': ion_code, 'count': int(count)})

    entry: dict[str, object] = {
        'name': name,
        'modelSeeds': seeds,
        'sequences': sequences,
    }

    entity_by_chain = {cid: idx for idx, (cid, _seq) in enumerate(chain_sequences, start=1)}
    alias_map = dict(target_alias_map or {})
    binder_ordered = [cid for cid in (binder_chain_ids or []) if cid in entity_by_chain]
    target_ordered = [cid for cid, _seq in chain_sequences if cid in (target_chain_ids or set())]
    binder_entities = [entity_by_chain[cid] for cid in binder_ordered]
    target_entities = [entity_by_chain[cid] for cid in target_ordered]
    positional_to_chain = {
        _positional_chain_letter(idx): cid
        for idx, (cid, _seq) in enumerate(chain_sequences)
    }

    def _resolve_chain_id(token: str) -> list[str]:
        if token == 'binder':
            if not binder_ordered:
                raise ValueError(f'No binder chains resolved for {name}')
            return list(binder_ordered)
        if token == 'target':
            if not target_ordered:
                raise ValueError(f'No target chains resolved for {name}')
            return list(target_ordered)
        if token in entity_by_chain:
            return [token]
        if token in alias_map and alias_map[token] in entity_by_chain:
            return [alias_map[token]]
        if token in positional_to_chain:
            return [positional_to_chain[token]]
        raise ValueError(f'Constraint references unknown chain {token!r} for {name}')

    def _resolve_selector(sel: object, *, allow_multi: bool, label: str) -> list[dict[str, object]]:
        if not isinstance(sel, dict):
            raise ValueError(f'{label} must be an object')
        item = _canonicalize_copy(sel, label=label)
        role = item.pop('role', None)
        chain_tok = item.pop('chain', None)
        explicit_entity = item.get('entity')
        if role is not None:
            if role not in {'binder', 'target'}:
                raise ValueError(f'Invalid {label} role={role!r}; expected binder or target')
            role_entities = binder_entities if role == 'binder' else target_entities
            if not role_entities:
                raise ValueError(f'No {role} entities available for {name}')
        else:
            role_entities = list(range(1, len(bms_components) + 1))
        if chain_tok is not None:
            mapped = [entity_by_chain[c] for c in _resolve_chain_id(str(chain_tok))]
            if role is not None:
                mapped = [e for e in mapped if e in role_entities]
            if len(mapped) != 1:
                raise ValueError(f'{label} chain={chain_tok!r} does not resolve uniquely')
            if explicit_entity is not None and explicit_entity != mapped[0]:
                raise ValueError(f'{label} entity={explicit_entity} conflicts with chain={chain_tok!r}')
            return [dict(item, entity=mapped[0])]
        if explicit_entity is not None:
            if role is not None and explicit_entity not in role_entities:
                raise ValueError(f'{label} entity={explicit_entity} does not match role={role!r}')
            return [item]
        if role is not None:
            if (not allow_multi or item.get('positions') is not None) and len(role_entities) != 1:
                raise ValueError(f'Ambiguous role={role!r} in {label}; specify chain or entity')
            return [dict(item, entity=e) for e in role_entities]
        raise ValueError(f'{label} must specify entity, chain, or role')

    effective_dist: dict[str, object] = {}
    if distance_constraint is not None:
        if not isinstance(distance_constraint, dict):
            raise ValueError('distance_constraint must be an object')
        raw_dist = copy.deepcopy(distance_constraint)
        if raw_dist.get('site'):
            remapped_sites = []
            for idx, site_item in enumerate(raw_dist['site']):
                if not isinstance(site_item, dict):
                    raise ValueError(f'distance_constraint.site[{idx}] must be an object')
                out_site = copy.deepcopy(site_item)
                sources: list[dict[str, object]] = []
                for s in out_site.get('source') or []:
                    sources.extend(_resolve_selector(s, allow_multi=True, label=f'distance_constraint.site[{idx}].source'))
                sites: list[dict[str, object]] = []
                for s in out_site.get('site') or []:
                    sites.extend(_resolve_selector(s, allow_multi=True, label=f'distance_constraint.site[{idx}].site'))
                out_site['source'] = sources
                out_site['site'] = sites
                remapped_sites.append(out_site)
            effective_dist['site'] = remapped_sites
        if raw_dist.get('pair'):
            remapped_pairs = []
            for idx, pair_item in enumerate(raw_dist['pair']):
                if not isinstance(pair_item, dict):
                    raise ValueError(f'distance_constraint.pair[{idx}] must be an object')
                out_pair = copy.deepcopy(pair_item)
                lefts: list[dict[str, object]] = []
                for s in out_pair.get('left') or []:
                    lefts.extend(_resolve_selector(s, allow_multi=True, label=f'distance_constraint.pair[{idx}].left'))
                rights: list[dict[str, object]] = []
                for s in out_pair.get('right') or []:
                    rights.extend(_resolve_selector(s, allow_multi=True, label=f'distance_constraint.pair[{idx}].right'))
                out_pair['left'] = lefts
                out_pair['right'] = rights
                remapped_pairs.append(out_pair)
            effective_dist['pair'] = remapped_pairs
        if not effective_dist:
            raise ValueError('distance_constraint must provide at least one pair or site entry')

    if enable_epitope_constraint and binder_ordered and target_chain_ids and epitope_residues and not effective_dist.get('site'):
        max_dist = float(epitope_max_distance)
        if max_dist <= 0.0 or max_dist > MAX_DISTANCE_CONSTRAINT_ANGSTROM:
            raise ValueError(
                f'OpenDDE v2 distance_constraint.site max_distance must be in (0, {MAX_DISTANCE_CONSTRAINT_ANGSTROM}]; got {max_dist}'
            )
        source_selectors = [{'entity': entity_by_chain[cid], 'copy': 1} for cid in binder_ordered]
        seq_len_by_chain = {cid: len(seq) for cid, seq in chain_sequences}
        positions_by_entity: OrderedDict[int, list[int]] = OrderedDict()
        for chain_id, position in epitope_residues:
            pos = int(position)
            if (
                chain_id in target_chain_ids
                and chain_id in entity_by_chain
                and chain_id not in binder_ordered
                and 1 <= pos <= seq_len_by_chain[chain_id]
            ):
                entity_idx = entity_by_chain[chain_id]
                bucket = positions_by_entity.setdefault(entity_idx, [])
                if pos not in bucket:
                    bucket.append(pos)
        site_selectors = [
            {'entity': entity_idx, 'copy': 1, 'positions': positions}
            for entity_idx, positions in positions_by_entity.items()
            if positions
        ]
        if source_selectors and site_selectors:
            effective_dist['site'] = [{
                'source': source_selectors,
                'site': site_selectors,
                'max_distance': max_dist,
            }]

    if effective_dist:
        entry['distance_constraint'] = effective_dist

    effective_tfg: dict[str, object] | None = None
    if tfg_constraint is not None:
        if not isinstance(tfg_constraint, dict) or not tfg_constraint:
            raise ValueError('OpenDDE TFG constraint must be a non-empty object')
        effective_tfg = copy.deepcopy(tfg_constraint)
        if 'movable_chains' in effective_tfg and effective_tfg['movable_chains'] is not None:
            if not isinstance(effective_tfg['movable_chains'], list):
                raise ValueError('constraint.movable_chains must be a list of chain IDs')
            expanded_chains: list[str] = []
            for tok in effective_tfg['movable_chains']:
                for cid in _resolve_chain_id(str(tok)):
                    if cid not in expanded_chains:
                        expanded_chains.append(cid)
            effective_tfg['movable_chains'] = expanded_chains
        if effective_tfg.get('contact'):
            remapped_contacts = []
            for idx, contact in enumerate(effective_tfg['contact']):
                if not isinstance(contact, dict):
                    raise ValueError(f'constraint.contact[{idx}] must be an object')
                c = copy.deepcopy(contact)
                for side, num in (('left', '1'), ('right', '2')):
                    ek = f'{side}_entity' if f'{side}_entity' in c else f'entity{num}'
                    cpk = f'{side}_copy' if f'{side}_copy' in c else f'copy{num}'
                    role = c.pop(f'{side}_role', c.pop(f'role{num}', None))
                    chain_tok = c.pop(f'{side}_chain', c.pop(f'chain{num}', None))
                    if role is not None or chain_tok is not None:
                        sel: dict[str, object] = {'role': role, 'chain': chain_tok}
                        if c.get(ek) is not None:
                            sel['entity'] = c[ek]
                        if c.get(cpk) is not None:
                            sel['copy'] = c[cpk]
                        resolved = _resolve_selector(sel, allow_multi=False, label=f'constraint.contact[{idx}].{side}')[0]
                        c[ek] = resolved['entity']
                        if resolved.get('copy') is not None:
                            c[cpk] = resolved['copy']
                remapped_contacts.append(c)
            effective_tfg['contact'] = remapped_contacts
        if effective_tfg.get('epitope'):
            epi = copy.deepcopy(effective_tfg['epitope'])
            if not isinstance(epi, dict) or not isinstance(epi.get('residues'), list):
                raise ValueError('constraint.epitope must provide a residues list')
            remapped_res = []
            for idx, res in enumerate(epi['residues']):
                item = _canonicalize_copy(res, default_copy=1, label=f'constraint.epitope.residues[{idx}]')
                resolved = _resolve_selector(item, allow_multi=False, label=f'constraint.epitope.residues[{idx}]')[0]
                if resolved.get('copy') is None:
                    resolved['copy'] = 1
                remapped_res.append(resolved)
            epi['residues'] = remapped_res
            if 'movable_chains' not in effective_tfg or effective_tfg['movable_chains'] is None:
                if not binder_ordered:
                    raise ValueError('constraint.epitope requires constraint.movable_chains')
                effective_tfg['movable_chains'] = list(binder_ordered)
            paratope = epi.get('paratope')
            if isinstance(paratope, dict) and isinstance(paratope.get('windows'), dict):
                remapped_windows: dict[str, object] = {}
                for chain_key, ranges in paratope['windows'].items():
                    for cid in _resolve_chain_id(str(chain_key)):
                        remapped_windows[cid] = copy.deepcopy(ranges)
                epi['paratope'] = {'windows': remapped_windows}
            effective_tfg['epitope'] = epi
        entry['constraint'] = effective_tfg

    if use_tfg_guidance and 'constraint' not in entry:
        raise ValueError(
            'OpenDDE v2 --use-tfg-guidance=true requires a valid TFG constraint payload (--tfg-constraint-json or --tfg-constraint-file)'
        )

    if 'distance_constraint' in entry or 'constraint' in entry or use_tfg_guidance:
        val_payload: dict[str, object] = {
            'complex_components': bms_components,
            'opendde_use_tfg_guidance': bool(use_tfg_guidance),
        }
        if 'distance_constraint' in entry:
            val_payload['distance_constraint'] = entry['distance_constraint']
        if 'constraint' in entry:
            val_payload['constraint'] = entry['constraint']
        validate_chemistry(val_payload)

    return entry


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Prepare OpenDDE v2 batch validation JSON from PDB files (v2-only)')
    parser.add_argument('--pdb_files', nargs='+', required=True, help='Input design PDB files')
    parser.add_argument('--out_json', required=True, help='Output OpenDDE v2 batch JSON path')
    parser.add_argument('--checkpoint', default='opendde_v2', help='OpenDDE v2 checkpoint (opendde_v2 or opendde_v2_co; v1 rejected)')
    parser.add_argument('--seeds', default='101', help='Comma-separated integer model seeds')
    parser.add_argument('--target_pdb', default='', help='Optional target PDB to source target chains and ions from')
    parser.add_argument('--target_chains', default='', help='Optional comma-separated target chain IDs')
    parser.add_argument('--target_model_number', type=int, default=None, help='Optional MODEL number to read from target_pdb')
    parser.add_argument('--out_pdb_dir', default='', help='Optional directory for rewritten per-entry reference PDBs')
    parser.add_argument('--external-target-as-target', action='store_true', help='Compose each entry from source binder chains plus target chains from --target_pdb')
    parser.add_argument('--binder_source_chains', default='', help='Optional comma-separated binder source chain IDs')
    parser.add_argument('--default_binder_chains', default='', help='Optional comma-separated default binder chain IDs')
    parser.add_argument('--epitope_residues', default='', help='Optional source author residues (e.g. T42,T45A) or CHAIN:pos selectors')
    parser.add_argument('--enable_epitope_constraint', action='store_true', help='Opt-in native OpenDDE v2 distance_constraint.site conditioning (off by default for blind refolding)')
    parser.add_argument('--epitope_max_distance', type=float, default=8.0, help='Max distance in angstroms for distance_constraint.site (<= 32.0 A)')
    parser.add_argument('--distance-constraint-json', '--distance_constraint_json', dest='distance_constraint_json', default='', help='Optional JSON object for OpenDDE v2 distance_constraint (site and/or pair, <= 32 A)')
    parser.add_argument('--distance-constraint-file', '--distance_constraint_file', dest='distance_constraint_file', default='', help='Optional JSON file path for OpenDDE v2 distance_constraint')
    parser.add_argument('--tfg-constraint-json', '--tfg_constraint_json', dest='tfg_constraint_json', default='', help='Optional JSON object for OpenDDE v2 TFG constraint (movable_chains, epitope, contact)')
    parser.add_argument('--tfg-constraint-file', '--tfg_constraint_file', dest='tfg_constraint_file', default='', help='Optional JSON file path for OpenDDE v2 TFG constraint')
    parser.add_argument('--use-tfg-guidance', '--use_tfg_guidance', dest='use_tfg_guidance', default='false', help='Whether OpenDDE v2 TFG guidance is enabled (requires constraint when true)')
    parser.add_argument('--use_template', default='false', help='Must remain false (local template DB search is disabled in BMS)')
    parser.add_argument('--use_rna_msa', default='false', help='Must remain false (local RNA MSA search is disabled in BMS)')
    parser.add_argument('--anchor_target', action='store_true', help='Forbidden for OpenDDE v2 validation (no local template anchoring)')
    parser.add_argument('--chain_roles_json', default='', help='Optional output JSON describing resolved binder/target chain roles')
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    checkpoint = validate_checkpoint_name(args.checkpoint)
    if parse_bool(args.use_template):
        raise ValueError('OpenDDE v2 template search (--use_template true) is disabled in BioModStack')
    if parse_bool(args.use_rna_msa):
        raise ValueError('OpenDDE v2 RNA MSA search (--use_rna_msa true) is disabled in BioModStack')
    if args.anchor_target:
        raise ValueError('Target template anchoring (--anchor_target) is not supported for OpenDDE v2 validation')

    use_tfg_guidance = parse_bool(args.use_tfg_guidance)
    distance_constraint = _load_optional_constraint(
        args.distance_constraint_json, args.distance_constraint_file, 'distance_constraint'
    )
    tfg_constraint = _load_optional_constraint(
        args.tfg_constraint_json, args.tfg_constraint_file, 'constraint'
    )
    if use_tfg_guidance and tfg_constraint is None:
        raise ValueError(
            'OpenDDE v2 --use-tfg-guidance=true requires a valid TFG constraint payload (--tfg-constraint-json or --tfg-constraint-file)'
        )

    pdb_files = [Path(p).expanduser().resolve() for p in args.pdb_files]
    seeds = parse_seeds(args.seeds)
    target_pdb = Path(args.target_pdb).expanduser().resolve() if args.target_pdb else None
    configured_target_chains = {c.strip() for c in (args.target_chains or '').split(',') if c.strip()}
    explicit_binder_source_chains = _ordered_unique([c.strip() for c in (args.binder_source_chains or '').split(',') if c.strip()])
    default_binder_chains = _ordered_unique([c.strip() for c in (args.default_binder_chains or '').split(',') if c.strip()])
    out_pdb_dir = Path(args.out_pdb_dir).expanduser().resolve() if args.out_pdb_dir else None

    external_target_sequences: list[tuple[str, str]] = []
    external_target_residue_positions: dict[tuple[str, int, str], int] = {}
    external_target_residue_identities: dict[str, list[list[object]]] = {}
    if args.external_target_as_target:
        if target_pdb is None or not target_pdb.exists():
            raise FileNotFoundError(f'External target PDB required for --external-target-as-target: {args.target_pdb}')
        external_target_sequences = extract_chain_sequences(
            target_pdb,
            chain_filter=configured_target_chains or None,
            model_number=args.target_model_number,
            residue_positions=external_target_residue_positions,
            residue_identities=external_target_residue_identities,
        )
        if not external_target_sequences:
            raise ValueError(f'No target protein chains extracted from {target_pdb}')

    target_ion_counts = extract_target_ion_counts(
        target_pdb,
        target_chains=configured_target_chains or None,
        model_number=args.target_model_number,
    )

    entries: list[dict[str, object]] = []
    chain_role_entries: list[dict[str, object]] = []
    all_binder_chain_ids: list[str] = []
    all_target_chain_ids: list[str] = []

    for pdb_path in pdb_files:
        source_residue_positions: dict[tuple[str, int, str], int] = {}
        source_residue_identities: dict[str, list[list[object]]] = {}
        source_sequences = extract_chain_sequences(
            pdb_path,
            model_number=1,
            residue_positions=source_residue_positions,
            residue_identities=source_residue_identities,
        )
        if not source_sequences:
            raise ValueError(f'No amino-acid chains found in {pdb_path}')

        source_chain_ids = [cid for cid, _seq in source_sequences]
        source_seq_by_chain = dict(source_sequences)

        if args.external_target_as_target:
            binder_source_chains = _resolve_binder_source_chains(
                source_sequences,
                explicit_binder_source_chains=explicit_binder_source_chains,
                default_binder_chains=default_binder_chains,
                external_target_sequences=external_target_sequences,
            )
            target_source_chains = [cid for cid, _seq in external_target_sequences]
            target_aliases = _choose_target_aliases(
                source_chain_ids=source_chain_ids,
                binder_chain_ids=binder_source_chains,
                target_chain_count=len(target_source_chains),
            )
            target_alias_map = dict(zip(target_source_chains, target_aliases))
            entry_residue_identities: dict[str, list[list[object]]] = {}
            for cid in binder_source_chains:
                if cid in source_residue_identities:
                    entry_residue_identities[cid] = list(source_residue_identities[cid])
            for src_cid in target_source_chains:
                if src_cid in external_target_residue_identities:
                    entry_residue_identities[target_alias_map[src_cid]] = list(external_target_residue_identities[src_cid])
            entry_sequences = [(cid, source_seq_by_chain[cid]) for cid in binder_source_chains] + [
                (target_alias_map[cid], seq) for cid, seq in external_target_sequences
            ]
            binder_chain_ids_for_entry = list(binder_source_chains)
            target_chain_ids_for_entry = [target_alias_map[cid] for cid in target_source_chains]
            mapped_epitope_residues = resolve_epitope_residues(
                args.epitope_residues,
                external_target_residue_positions,
                target_alias_map,
            )
            if out_pdb_dir is not None:
                write_reference_pdb(
                    out_pdb_dir / f'{pdb_path.stem}.pdb',
                    binder_source_pdb=pdb_path,
                    binder_source_chains=binder_source_chains,
                    target_pdb=target_pdb,
                    target_source_chains=target_source_chains,
                    target_alias_map=target_alias_map,
                    target_model_number=args.target_model_number,
                )
        else:
            target_alias_map = {}
            entry_sequences = source_sequences
            entry_residue_identities = {
                cid: list(source_residue_identities[cid])
                for cid, _seq in entry_sequences
                if cid in source_residue_identities
            }
            binder_chain_ids_for_entry, target_chain_ids_for_entry = infer_internal_chain_roles(
                entry_sequences,
                default_binder_chains=default_binder_chains or explicit_binder_source_chains,
                configured_target_chains=configured_target_chains,
            )
            mapped_epitope_residues = resolve_epitope_residues(
                args.epitope_residues,
                source_residue_positions,
                {},
            )
            if out_pdb_dir is not None:
                out_pdb_dir.mkdir(parents=True, exist_ok=True)
                (out_pdb_dir / f'{pdb_path.stem}.pdb').write_text(pdb_path.read_text(encoding='utf-8'), encoding='utf-8')

        entries.append(
            build_entry(
                pdb_path.stem,
                entry_sequences,
                seeds,
                target_ion_counts=target_ion_counts,
                binder_chain_ids=binder_chain_ids_for_entry,
                target_chain_ids=set(target_chain_ids_for_entry),
                epitope_residues=mapped_epitope_residues,
                enable_epitope_constraint=bool(args.enable_epitope_constraint),
                epitope_max_distance=args.epitope_max_distance,
                distance_constraint=distance_constraint,
                tfg_constraint=tfg_constraint,
                use_tfg_guidance=use_tfg_guidance,
                target_alias_map=target_alias_map,
            )
        )
        chain_role_entries.append(
            {
                'name': pdb_path.stem,
                'binder_chain_ids': list(binder_chain_ids_for_entry),
                'target_chain_ids': list(target_chain_ids_for_entry),
                'residue_identities': entry_residue_identities,
            }
        )
        all_binder_chain_ids.extend(binder_chain_ids_for_entry)
        all_target_chain_ids.extend(target_chain_ids_for_entry)

    out_path = Path(args.out_json).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(entries, indent=2) + '\n', encoding='utf-8')

    if args.chain_roles_json:
        chain_roles_path = Path(args.chain_roles_json).expanduser().resolve()
        chain_roles_path.parent.mkdir(parents=True, exist_ok=True)
        chain_roles_payload = {
            'validator': 'opendde',
            'model_version': MODEL_VERSION,
            'checkpoint_name': checkpoint,
            'weights_license': WEIGHTS_LICENSE,
            'v2_only': True,
            'allowed_checkpoints': list(ALLOWED_CHECKPOINTS),
            'entries': chain_role_entries,
            'all_binder_chain_ids': _ordered_unique(all_binder_chain_ids),
            'all_target_chain_ids': _ordered_unique(all_target_chain_ids),
            'validation_conditioning': (
                'epitope_guided'
                if (use_tfg_guidance or any(('distance_constraint' in e or 'constraint' in e) for e in entries))
                else 'blind'
            ),
        }
        chain_roles_path.write_text(json.dumps(chain_roles_payload, indent=2) + '\n', encoding='utf-8')

    ion_note = f' with ions {dict(target_ion_counts)}' if target_ion_counts else ''
    target_note = ' using external target chains' if args.external_target_as_target else ''
    print(f'[prep_opendde_batch] Wrote {len(entries)} OpenDDE v2 entries ({checkpoint}) to {out_path}{ion_note}{target_note}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
