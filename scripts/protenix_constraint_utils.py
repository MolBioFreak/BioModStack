from __future__ import annotations

import math
import re
import warnings
from pathlib import Path
from typing import Iterable, List, Sequence, Tuple

from Bio.PDB import MMCIFParser, PDBParser

ION_CODES = {'ZN', 'MG', 'CA', 'NA', 'K', 'MN', 'FE', 'CO', 'NI', 'CU', 'CL'}


def parse_chain_csv(raw: str | None) -> list[str]:
    return [token.strip() for token in (raw or '').split(',') if token.strip()]


def parse_author_residue_specs(raw: str | None) -> list[tuple[str, int, str, bool]]:
    """Parse colon (X:42A, AA:102A, A:-5) and compact (X42A, A-5, AA102A) tokens.

    Returns (chain_id, residue_number, insertion_code, is_colon) tuples.
    """
    specs: list[tuple[str, int, str, bool]] = []
    for token in (raw or '').split(','):
        item = token.strip()
        if not item:
            continue
        colon_match = re.fullmatch(r'([^:\s]+)\s*:\s*(-?\d+)([A-Za-z]?)', item)
        if colon_match:
            specs.append((colon_match.group(1), int(colon_match.group(2)), colon_match.group(3), True))
            continue
        compact_match = re.fullmatch(r'([A-Za-z]+)(-?\d+)([A-Za-z]?)', item)
        if compact_match:
            specs.append((compact_match.group(1), int(compact_match.group(2)), compact_match.group(3), False))
    return specs


def parse_residue_specs(raw: str | None) -> list[tuple[str, int]]:
    """Parse residue specs without a reference structure (positive 1-based positions only)."""
    residues: list[tuple[str, int]] = []
    for chain_id, position, icode, _is_colon in parse_author_residue_specs(raw):
        if icode or position < 1:
            continue
        residues.append((chain_id, position))
    return residues


def load_structure(path: Path, structure_id: str = 'structure'):
    suffix = path.suffix.lower()
    if suffix in {'.cif', '.mmcif'}:
        return MMCIFParser(QUIET=True).get_structure(structure_id, path)
    return PDBParser(QUIET=True).get_structure(structure_id, path)


def select_single_model(structure, model_number: int | None):
    if model_number is None:
        return next(structure.get_models())
    # Author MODEL serials take precedence over Biopython's zero-based order.
    # Otherwise MODEL 2 appearing first can steal an explicit MODEL 1 request.
    for model in structure:
        if getattr(model, 'serial_num', None) == model_number:
            return model
    for model in structure:
        if model.id == model_number or model.id == (model_number - 1):
            return model
    raise ValueError(f'Requested target model {model_number} not found')


def build_chain_alias_map(
    source_target_chains: Sequence[str],
    predicted_target_chains: Sequence[str],
    *,
    available_source_chains: Sequence[str] = (),
) -> dict[str, str]:
    src = [chain_id for chain_id in source_target_chains if chain_id]
    dst = [chain_id for chain_id in predicted_target_chains if chain_id]
    if src and dst and len(src) == len(dst):
        return dict(zip(src, dst))
    if not src and len(dst) == 1:
        unique_src = list(dict.fromkeys(c for c in available_source_chains if c))
        if len(unique_src) == 1 and unique_src[0] != dst[0]:
            return {unique_src[0]: dst[0]}
    return {}


def extract_target_residue_positions(
    target_pdb: Path,
    *,
    source_target_chains: Sequence[str] | None = None,
    model_number: int | None = None,
) -> dict[tuple[str, int, str], int]:
    """Map (source_chain_id, author_resnum, insertion_code) -> 1-based sequence ordinal."""
    structure = load_structure(target_pdb, 'reference_target')
    model = select_single_model(structure, model_number)
    chain_filter = {c for c in (source_target_chains or ()) if c}
    positions: dict[tuple[str, int, str], int] = {}
    for chain in model:
        chain_id = str(chain.id).strip() or '_'
        if chain_filter and chain_id not in chain_filter:
            continue
        sequence_position = 0
        for residue in chain:
            hetflag = residue.id[0].strip()
            resname = residue.resname.strip().upper()
            if resname in ION_CODES or resname in {'HOH', 'WAT'} or hetflag == 'W' or hetflag.startswith('H_'):
                continue
            if 'CA' not in residue:
                continue
            sequence_position += 1
            positions[(chain_id, int(residue.id[1]), str(residue.id[2]).strip())] = sequence_position
    return positions


def resolve_target_residue_specs(
    raw: str | None,
    *,
    target_pdb: Path | None = None,
    source_target_chains: Sequence[str] = (),
    predicted_target_chains: Sequence[str] = (),
    model_number: int | None = None,
    residue_positions: dict[tuple[str, int, str], int] | None = None,
) -> list[tuple[str, int]]:
    """Resolve compact and colon author selectors to (predicted_chain_id, 1-based ordinal)."""
    if not (raw or '').strip():
        return []

    positions: dict[tuple[str, int, str], int]
    if residue_positions is not None:
        positions = dict(residue_positions)
    elif target_pdb is not None and target_pdb.exists():
        positions = extract_target_residue_positions(
            target_pdb,
            source_target_chains=source_target_chains or None,
            model_number=model_number,
        )
    else:
        positions = {}

    source_chain_order = list(dict.fromkeys(cid for cid, _num, _ins in positions))
    alias_map = build_chain_alias_map(
        source_target_chains,
        predicted_target_chains,
        available_source_chains=source_chain_order,
    )
    reverse_aliases: dict[str, list[str]] = {}
    for src_chain, dst_chain in alias_map.items():
        reverse_aliases.setdefault(dst_chain, []).append(src_chain)

    max_pos_by_chain: dict[str, int] = {}
    for (chain_id, _num, _ins), ordinal in positions.items():
        if ordinal > max_pos_by_chain.get(chain_id, 0):
            max_pos_by_chain[chain_id] = ordinal

    resolved: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for raw_token in (raw or '').split(','):
        token = raw_token.strip()
        if not token:
            continue

        mapped_chain: str | None = None
        mapped_pos: int | None = None

        colon_match = re.fullmatch(r'([^:\s]+)\s*:\s*(-?\d+)([A-Za-z]?)', token)
        if colon_match:
            chain_tok = colon_match.group(1)
            resnum = int(colon_match.group(2))
            icode = colon_match.group(3)
            if (chain_tok, resnum, icode) in positions:
                mapped_chain = alias_map.get(chain_tok, chain_tok)
                mapped_pos = positions[(chain_tok, resnum, icode)]
            else:
                rev_matches = [
                    (chain_tok, positions[(src_c, resnum, icode)])
                    for src_c in reverse_aliases.get(chain_tok, ())
                    if (src_c, resnum, icode) in positions
                ]
                if len(rev_matches) == 1:
                    mapped_chain, mapped_pos = rev_matches[0]
                elif not icode and resnum >= 1:
                    if chain_tok in max_pos_by_chain:
                        if resnum <= max_pos_by_chain[chain_tok]:
                            mapped_chain = alias_map.get(chain_tok, chain_tok)
                            mapped_pos = resnum
                    elif chain_tok in reverse_aliases:
                        rev_max = max((max_pos_by_chain.get(src_c, 0) for src_c in reverse_aliases[chain_tok]), default=0)
                        if resnum <= rev_max:
                            mapped_chain = chain_tok
                            mapped_pos = resnum
                    elif not positions:
                        mapped_chain = alias_map.get(chain_tok, chain_tok)
                        mapped_pos = resnum
        else:
            matches = [
                (alias_map.get(chain_id, chain_id), ordinal)
                for (chain_id, num, ins), ordinal in positions.items()
                if token == f'{chain_id}{num}{ins}'
            ]
            if not matches:
                matches = [
                    (alias_map[chain_id], ordinal)
                    for (chain_id, num, ins), ordinal in positions.items()
                    if chain_id in alias_map and token == f'{alias_map[chain_id]}{num}{ins}'
                ]
            if len(matches) == 1:
                mapped_chain, mapped_pos = matches[0]
            elif not positions:
                compact_match = re.fullmatch(r'([A-Za-z]+)(-?\d+)([A-Za-z]?)', token)
                if compact_match and not compact_match.group(3) and int(compact_match.group(2)) >= 1:
                    chain_tok = compact_match.group(1)
                    mapped_chain = alias_map.get(chain_tok, chain_tok)
                    mapped_pos = int(compact_match.group(2))

        if mapped_chain is None or mapped_pos is None or mapped_pos < 1:
            warnings.warn(f'Protenix epitope {token!r} has no unique mapped residue')
            continue
        key = (mapped_chain, int(mapped_pos))
        if key in seen:
            continue
        seen.add(key)
        resolved.append(key)

    return resolved


def infer_target_pocket_residues(
    *,
    target_pdb: Path,
    source_target_chains: Sequence[str],
    predicted_target_chains: Sequence[str] | None = None,
    model_number: int | None = None,
    max_residues: int = 24,
    neighbor_radius: float = 10.0,
    ion_distance: float = 4.5,
    residue_positions: dict[tuple[str, int, str], int] | None = None,
) -> list[tuple[str, int]]:
    structure = load_structure(target_pdb, 'reference_target')
    model = select_single_model(structure, model_number)

    source_chain_ids = [chain_id for chain_id in source_target_chains if chain_id]
    predicted_chain_ids = list(predicted_target_chains or source_chain_ids)
    if not source_chain_ids:
        return []

    chain_map = {}
    if len(source_chain_ids) == len(predicted_chain_ids):
        chain_map = dict(zip(source_chain_ids, predicted_chain_ids))
    elif len(predicted_chain_ids) == 1 and len(source_chain_ids) == 1:
        chain_map = {source_chain_ids[0]: predicted_chain_ids[0]}
    else:
        chain_map = {chain_id: chain_id for chain_id in source_chain_ids}

    ion_coords: list[tuple[float, float, float]] = []
    residues: list[dict[str, object]] = []

    for chain in model:
        if chain.id not in source_chain_ids:
            continue
        sequence_position = 0
        for residue in chain:
            hetflag = residue.id[0].strip()
            if residue.resname.strip().upper() in ION_CODES or hetflag.startswith('H_'):
                for atom in residue:
                    coord = atom.coord
                    ion_coords.append((float(coord[0]), float(coord[1]), float(coord[2])))
                continue
            if 'CA' not in residue:
                continue
            if residue_positions is not None:
                position = residue_positions.get((chain.id.strip() or '_', int(residue.id[1]), residue.id[2].strip()))
                if position is None:
                    continue
                sequence_position = position
            else:
                sequence_position += 1
            ca = residue['CA'].coord
            atom_coords = []
            for atom in residue:
                coord = atom.coord
                atom_coords.append((float(coord[0]), float(coord[1]), float(coord[2])))
            residues.append(
                {
                    'source_chain': chain.id,
                    'predicted_chain': chain_map.get(chain.id, chain.id),
                    'resseq': int(residue.id[1]),
                    'seq_position': int(sequence_position),
                    'ca': (float(ca[0]), float(ca[1]), float(ca[2])),
                    'atoms': atom_coords,
                }
            )

    if not residues:
        return []

    radius_sq = float(neighbor_radius) ** 2
    ion_distance_sq = float(ion_distance) ** 2
    ranked: list[tuple[int, float, int, str, int]] = []

    for idx, residue in enumerate(residues):
        x1, y1, z1 = residue['ca']  # type: ignore[index]
        neighbors = 0
        for other_idx, other in enumerate(residues):
            if idx == other_idx:
                continue
            x2, y2, z2 = other['ca']  # type: ignore[index]
            dx = x1 - x2
            dy = y1 - y2
            dz = z1 - z2
            if dx * dx + dy * dy + dz * dz <= radius_sq:
                neighbors += 1

        min_ion_dist = math.inf
        if ion_coords:
            for ax, ay, az in residue['atoms']:  # type: ignore[index]
                for ix, iy, iz in ion_coords:
                    dx = ax - ix
                    dy = ay - iy
                    dz = az - iz
                    dist_sq = dx * dx + dy * dy + dz * dz
                    if dist_sq < min_ion_dist:
                        min_ion_dist = dist_sq
        ion_priority = 0 if min_ion_dist <= ion_distance_sq else 1
        ranked.append(
            (
                ion_priority,
                neighbors,
                int(residue['seq_position']),
                str(residue['predicted_chain']),
                idx,
            )
        )

    ranked.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    selected: list[tuple[str, int]] = []
    seen = set()
    limit = max(1, int(max_residues))
    for _ion_priority, _neighbors, _resseq, _chain_id, idx in ranked:
        residue = residues[idx]
        spec = (str(residue['predicted_chain']), int(residue['seq_position']))
        if spec in seen:
            continue
        selected.append(spec)
        seen.add(spec)
        if len(selected) >= limit:
            break
    return selected


def add_pocket_constraint(
    entry: dict,
    *,
    binder_chain_ids: Sequence[str],
    target_residue_specs: Sequence[tuple[str, int]],
    target_chain_ids: Sequence[str] | None = None,
    pocket_max_distance: float = 8.0,
    replace_existing: bool = False,
) -> bool:
    if not isinstance(entry, dict):
        return False
    if entry.get('constraint') and not replace_existing:
        return False

    entity_by_chain: dict[str, tuple[int, int]] = {}
    seq_len_by_chain: dict[str, int | None] = {}
    sequences = entry.get('sequences', [])
    if not isinstance(sequences, list):
        return False

    for entity_index, wrapper in enumerate(sequences, start=1):
        if not isinstance(wrapper, dict):
            continue
        chain = wrapper.get('proteinChain')
        if not isinstance(chain, dict):
            continue
        raw_sequence = chain.get('sequence')
        seq_len = len(str(raw_sequence)) if raw_sequence is not None else None
        ids = chain.get('id')
        if isinstance(ids, list):
            for copy_index, chain_id in enumerate(ids, start=1):
                token = str(chain_id).strip()
                if token:
                    entity_by_chain[token] = (entity_index, copy_index)
                    seq_len_by_chain[token] = seq_len
        elif isinstance(ids, str) and ids.strip():
            token = ids.strip()
            entity_by_chain[token] = (entity_index, 1)
            seq_len_by_chain[token] = seq_len

    binder_set = {str(cid).strip() for cid in binder_chain_ids if str(cid).strip()}
    binder_entity = next((entity_by_chain[chain_id] for chain_id in binder_chain_ids if chain_id in entity_by_chain), None)
    if binder_entity is None:
        return False

    binder_entities = {entity_by_chain[cid] for cid in binder_set if cid in entity_by_chain}
    allowed_target_chains = {str(cid).strip() for cid in (target_chain_ids or ()) if str(cid).strip()} - binder_set

    contact_residues = []
    seen_contacts: set[tuple[int, int, int]] = set()
    for chain_id, position in target_residue_specs:
        chain_tok = str(chain_id).strip()
        if not chain_tok or chain_tok in binder_set:
            continue
        if target_chain_ids and chain_tok not in allowed_target_chains:
            continue
        entity = entity_by_chain.get(chain_tok)
        if entity is None or entity in binder_entities:
            continue
        pos = int(position)
        seq_len = seq_len_by_chain.get(chain_tok)
        if pos < 1 or (seq_len is not None and pos > seq_len):
            continue
        contact_key = (entity[0], entity[1], pos)
        if contact_key in seen_contacts:
            continue
        seen_contacts.add(contact_key)
        contact_residues.append({'entity': entity[0], 'copy': entity[1], 'position': pos})

    if not contact_residues:
        return False

    entry['constraint'] = {
        'pocket': {
            'binder_chain': {'entity': binder_entity[0], 'copy': binder_entity[1]},
            'contact_residues': contact_residues,
            'max_distance': float(pocket_max_distance),
        }
    }
    return True
