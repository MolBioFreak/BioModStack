#!/usr/bin/env python3
"""Fail-closed PPIFlow chain-role and hotspot admission before native sampling."""
from __future__ import annotations

import argparse
import re
import shlex
from pathlib import Path


def parse_hotspot_token(token: str) -> tuple[str, int, str] | None:
    """Parse compact (T11A, 210A, A-5) or colon-separated (T:11A, AA:18, A:-5) tokens."""
    cleaned = (token or '').strip()
    if not cleaned:
        return None
    colon_match = re.fullmatch(r'([A-Za-z0-9_]+)\s*:\s*(-?\d+)([A-Za-z]?)', cleaned)
    if colon_match:
        return colon_match.group(1), int(colon_match.group(2)), colon_match.group(3)
    compact_match = re.fullmatch(r'([A-Za-z0-9])(-?\d+)([A-Za-z]?)', cleaned)
    if compact_match:
        return compact_match.group(1), int(compact_match.group(2)), compact_match.group(3)
    return None


def _cif_identities(text: str):
    chains: set[str] = set()
    residues: set[tuple[str, str, str]] = set()
    lines = text.splitlines()
    idx = 0
    total = len(lines)
    while idx < total:
        if lines[idx].strip() == 'loop_':
            idx += 1
            cols: list[str] = []
            while idx < total and lines[idx].strip().startswith('_'):
                cols.append(lines[idx].strip())
                idx += 1
            if cols and all(col.startswith('_atom_site.') for col in cols):
                col_map = {col: pos for pos, col in enumerate(cols)}
                group_idx = col_map.get('_atom_site.group_PDB')
                chain_idx = col_map.get('_atom_site.auth_asym_id', col_map.get('_atom_site.label_asym_id'))
                seq_idx = col_map.get('_atom_site.auth_seq_id', col_map.get('_atom_site.label_seq_id'))
                ins_idx = col_map.get('_atom_site.pdbx_PDB_ins_code')
                while idx < total:
                    row_line = lines[idx].strip()
                    if not row_line or row_line.startswith('#') or row_line == 'loop_' or row_line.startswith('_') or row_line.startswith('data_'):
                        break
                    parts = shlex.split(row_line)
                    idx += 1
                    if len(parts) < len(cols):
                        continue
                    if group_idx is not None and parts[group_idx] != 'ATOM':
                        continue
                    if chain_idx is None or seq_idx is None:
                        raise ValueError('Malformed mmCIF _atom_site record')
                    chain = parts[chain_idx].strip()
                    if not chain or chain in {'.', '?'}:
                        raise ValueError('Malformed or blank-chain ATOM record')
                    seq_raw = parts[seq_idx].strip()
                    icode = parts[ins_idx].strip() if ins_idx is not None else ''
                    if icode in {'.', '?'}:
                        icode = ''
                    chains.add(chain)
                    residues.add((chain, seq_raw, icode))
                continue
        idx += 1
    if not chains:
        raise ValueError('No ATOM chains in PDB')
    return chains, residues


def _pdb_identities(path: Path):
    """Read role and hotspot identities once from the same document bytes."""
    text = path.read_text()
    if path.suffix.lower() in {'.cif', '.mmcif'}:
        return _cif_identities(text)
    chains = set()
    residues = set()
    for line in text.splitlines():
        if line.startswith('ATOM  '):
            if len(line) < 27 or not line[21].strip():
                raise ValueError('Malformed or blank-chain ATOM record')
            chains.add(line[21])
            residues.add((line[21], line[22:26].strip(), line[26].strip()))
    if not chains:
        raise ValueError('No ATOM chains in PDB')
    return chains, residues


def chain_ids(path: Path) -> set[str]:
    return _pdb_identities(path)[0]


def roles(path: Path, heavy: str, light: str, antigen: str, hotspots: str = '') -> str:
    present, residues = _pdb_identities(path)
    is_cif = path.suffix.lower() in {'.cif', '.mmcif'}
    for role, chain in (('heavy', heavy), ('light', light)):
        if role == 'heavy' and not chain:
            raise ValueError('Missing heavy-chain role')
        if chain and (',' in chain or (not is_cif and len(chain) != 1) or chain not in present):
            raise ValueError(f'Requested {role} chain {chain!r} absent from structure {sorted(present)}')
    if light and light == heavy:
        raise ValueError('Heavy and light chains overlap')
    binder = {heavy, light} - {''}
    if antigen:
        if ',' in antigen or (not is_cif and len(antigen) != 1) or antigen not in present:
            raise ValueError(f'Requested antigen chain {antigen!r} absent or unsupported by single-chain native sampler')
        if antigen in binder:
            raise ValueError('Antigen and antibody chain roles overlap')
    else:
        candidates = present - binder
        if len(candidates) != 1:
            raise ValueError(f'Antigen chain role ambiguous: {sorted(candidates)}; specify one exact chain')
        antigen = candidates.pop()
    for token in filter(None, (item.strip() for item in hotspots.split(','))):
        parsed = parse_hotspot_token(token)
        if parsed is None or parsed[0] != antigen:
            raise ValueError(f'Hotspot {token!r} does not identify the selected antigen chain {antigen!r}')
        _chain, number, icode = parsed
        if (antigen, str(number), icode) not in residues:
            raise ValueError(f'Hotspot {token!r} absent from selected antigen structure')
    return antigen


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--pdb', type=Path, required=True)
    parser.add_argument('--heavy', required=True)
    parser.add_argument('--light', default='')
    parser.add_argument('--antigen', default='')
    parser.add_argument('--hotspots', default='')
    args = parser.parse_args()
    print(roles(args.pdb, args.heavy, args.light, args.antigen, args.hotspots))


if __name__ == '__main__':
    main()
