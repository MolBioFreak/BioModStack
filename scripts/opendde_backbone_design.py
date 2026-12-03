#!/usr/bin/env python3
'''OpenDDE v2-CO masked polymer backbone design compiler, launcher, and publisher.

Strictly v2-only (checkpoint pinned to opendde_v2_co; opendde_v1 rejected everywhere).
Supports three masked design tasks through OpenDDE native wildcard JSON schema:
  1. unconditional: masked polymer chains ('X' * L protein, 'N' * L RNA/DNA)
  2. motif_scaffolding: mixed fixed residues + 'X'/'N' spans or PDB/CIF contig builder
  3. binder_design: target PDB/CIF + protein/DNA/RNA/ligand/ion context + masked binder
     chain(s) with optional native trunk distance_constraint (<= 32 A) and TFG constraint

Always preserves untouched raw UNK mmCIF outputs in original/ and native_raw/, and
optionally emits UNK->GLY backbone PDBs (N/CA/C/O for UNK while keeping fixed motif
and target identities intact) for downstream inverse folding (ProteinMPNN, LigandMPNN,
FAMPNN, Caliby). Emits only model-native per-design scores and coordinates.
'''
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import random
import re
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
for _path in (str(SCRIPT_DIR), str(SCRIPT_DIR / 'lib'), str(REPO_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from opendde_chemistry import (
    CODE_LICENSE,
    MAX_DISTANCE_CONSTRAINT_ANGSTROM,
    MODEL_VERSION,
    WEIGHTS_LICENSE,
    validate_chemistry,
)
import run_opendde_inference

DESIGN_BACKEND = 'opendde_co'
DESIGN_CHECKPOINT = 'opendde_v2_co'
DESIGN_CHECKPOINT_FILENAME = 'opendde_v2_co.pt'
DESIGN_PUBLICATION_SCHEMA = 'opendde_co_native_v1'
ALLOWED_DESIGN_TASKS = ('unconditional', 'motif_scaffolding', 'binder_design')
ALLOWED_POLYMER_TYPES = ('protein', 'rna', 'dna')
BACKBONE_ATOM_NAMES = frozenset({'N', 'CA', 'C', 'O'})

STANDARD_AA_1 = frozenset('ACDEFGHIKLMNPQRSTVWY')
PROTEIN_MASK_CHARS = frozenset('X')
RNA_BASES = frozenset('ACGU')
DNA_BASES = frozenset('ACGT')
NA_MASK_CHARS = frozenset('N')

THREE_TO_ONE_AA: dict[str, str] = {
    'ALA': 'A', 'ARG': 'R', 'ASN': 'N', 'ASP': 'D', 'CYS': 'C',
    'GLN': 'Q', 'GLU': 'E', 'GLY': 'G', 'HIS': 'H', 'ILE': 'I',
    'LEU': 'L', 'LYS': 'K', 'MET': 'M', 'PHE': 'F', 'PRO': 'P',
    'SER': 'S', 'THR': 'T', 'TRP': 'W', 'TYR': 'Y', 'VAL': 'V',
    'MSE': 'M', 'SEC': 'C', 'PYL': 'K', 'UNK': 'X',
}
DNA_RES_MAP: dict[str, str] = {'DA': 'A', 'DC': 'C', 'DG': 'G', 'DT': 'T', 'DN': 'N', 'DU': 'T'}
RNA_RES_MAP: dict[str, str] = {'A': 'A', 'C': 'C', 'G': 'G', 'U': 'U', 'N': 'N'}
MASKED_RES_COMP_IDS = frozenset({'UNK', 'N', 'DN'})

_CONTIG_MOTIF_COLON_RE = re.compile(r'^([A-Za-z0-9_]+):(-?\d+)([A-Za-z]?)(?:-(-?\d+)([A-Za-z]?))?$')
_CONTIG_MOTIF_COMPACT_RE = re.compile(r'^([A-Za-z])(-?\d+)([A-Za-z]?)(?:-(-?\d+)([A-Za-z]?))?$')
_CONTIG_MOTIF_RE = _CONTIG_MOTIF_COMPACT_RE
_CONTIG_SPAN_RE = re.compile(r'^(\d+)(?:-(\d+))?$')
_SAMPLE_CIF_RE = re.compile(r'^(.+)_sample_(\d+)\.cif$', re.IGNORECASE)
_SEED_DIR_RE = re.compile(r'^seed_(-?\d+)$')
_INT_RE = re.compile(r'^\d+$')
_RIGID_SPLIT_RE = re.compile(r'[,\n]+')
NL = chr(10)
DQUOTE = chr(34)


def parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {'1', 'true', 'yes', 'on'}:
        return True
    if normalized in {'0', 'false', 'no', 'off', ''}:
        return False
    raise ValueError(f'Invalid boolean value: {value!r}')


def validate_design_checkpoint(raw: Any) -> str:
    '''Enforce v2-only opendde_v2_co checkpoint for masked backbone design.'''
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return DESIGN_CHECKPOINT
    if not isinstance(raw, str):
        raise ValueError(f'opendde_checkpoint must be a string; got {type(raw).__name__}')
    name = raw.strip().lower()
    if name in {'opendde_v1', 'opendde', 'opendde_abag', 'opendde.pt', 'opendde_abag.pt'} or 'v1' in name:
        raise ValueError(
            f'OpenDDE v1 ({raw!r}) is forbidden in BioModStack (v2-only); '
            f'masked backbone design requires {DESIGN_CHECKPOINT!r}.'
        )
    if name != DESIGN_CHECKPOINT:
        raise ValueError(
            f'OpenDDE masked backbone design requires checkpoint {DESIGN_CHECKPOINT!r}; got {raw!r}.'
        )
    return DESIGN_CHECKPOINT


def _sanitize_token(value: str, fallback: str = 'opendde_co') -> str:
    cleaned = ''.join(ch if ch.isalnum() or ch in {'_', '-'} else '_' for ch in str(value or '')).strip('_-')
    if not cleaned or cleaned.casefold() == 'err':
        return fallback
    return cleaned


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def parse_seeds(raw: Any, default: str = '101') -> list[int]:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raw = default
    items = raw if isinstance(raw, (list, tuple)) else str(raw).split(',')
    seeds: list[int] = []
    for item in items:
        if isinstance(item, bool):
            raise ValueError(f'Seed must be an integer, not boolean: {item!r}')
        text = str(item).strip()
        if not text:
            continue
        if not _INT_RE.fullmatch(text):
            raise ValueError(f'Invalid OpenDDE seed {item!r}; expected non-negative integer')
        val = int(text)
        if val < 0 or val > (2**32 - 1):
            raise ValueError(f'OpenDDE seed out of range: {val}')
        seeds.append(val)
    if not seeds:
        raise ValueError('At least one OpenDDE seed is required')
    return seeds


def parse_target_lengths(raw: Any) -> list[int]:
    if raw is None:
        return []
    items = raw if isinstance(raw, (list, tuple)) else str(raw).split(',')
    lengths: list[int] = []
    for item in items:
        if isinstance(item, bool):
            raise ValueError(f'Target length must be an integer, not boolean: {item!r}')
        text = str(item).strip()
        if not text:
            continue
        if not _INT_RE.fullmatch(text):
            raise ValueError(f'Invalid target length {item!r}; expected positive integer')
        val = int(text)
        if val <= 0:
            raise ValueError(f'Target length must be positive, got {val}')
        lengths.append(val)
    return lengths


def parse_tfg_rigid_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        tokens = [tok.strip() for tok in _RIGID_SPLIT_RE.split(raw) if tok.strip()]
    elif isinstance(raw, (list, tuple)):
        tokens = [str(tok).strip() for tok in raw if str(tok).strip()]
    else:
        raise ValueError(f'Invalid opendde_tfg_rigid value: {raw!r}')
    for tok in tokens:
        if '=' not in tok:
            raise ValueError(f'Invalid opendde_tfg_rigid entry {tok!r}; expected KEY=VALUE')
        k, v = tok.split('=', 1)
        if not k.strip() or not v.strip():
            raise ValueError(f'Invalid opendde_tfg_rigid entry {tok!r}; expected non-empty KEY=VALUE')
    return tokens


def normalize_masked_sequence(raw: str, polymer_type: str = 'protein') -> str:
    poly = str(polymer_type or 'protein').strip().lower()
    if poly not in ALLOWED_POLYMER_TYPES:
        raise ValueError(f'Unsupported polymer type {polymer_type!r}; expected one of {ALLOWED_POLYMER_TYPES}')
    cleaned = ''.join(ch for ch in str(raw or '').upper() if not ch.isspace())
    if not cleaned:
        raise ValueError('Masked sequence must be non-empty')
    if poly == 'protein':
        allowed = STANDARD_AA_1 | PROTEIN_MASK_CHARS
        mask_char = 'X'
    elif poly == 'rna':
        allowed = RNA_BASES | NA_MASK_CHARS
        mask_char = 'N'
    else:
        allowed = DNA_BASES | NA_MASK_CHARS
        mask_char = 'N'
    invalid = sorted({ch for ch in cleaned if ch not in allowed})
    if invalid:
        raise ValueError(
            f'Invalid {poly} masked sequence character(s): {invalid}; '
            f'use canonical residues plus wildcard {mask_char!r}.'
        )
    return cleaned


def wildcard_char_for_polymer(polymer_type: str) -> str:
    poly = str(polymer_type or 'protein').strip().lower()
    if poly == 'protein':
        return 'X'
    if poly in {'rna', 'dna'}:
        return 'N'
    raise ValueError(f'Unsupported polymer type {polymer_type!r}')


def is_masked_protein_sequence(sequence: str) -> bool:
    return 'X' in str(sequence or '').upper()


def normalize_masked_chains(
    raw: Any,
    *,
    default_polymer_type: str = 'protein',
) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped or stripped == 'null':
            return []
        raw = json.loads(stripped)
    if not isinstance(raw, list):
        raise ValueError('masked_chains must be a list of chain definitions')
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f'masked_chains[{idx}] must be an object')
        poly = str(item.get('polymer_type') or item.get('type') or default_polymer_type or 'protein').strip().lower()
        if poly == 'peptide':
            poly = 'protein'
        seq = normalize_masked_sequence(str(item.get('sequence') or ''), poly)
        count = int(item.get('count') or 1)
        if count < 1 or count > 8:
            raise ValueError(f'masked_chains[{idx}].count must be between 1 and 8, got {count}')
        entry: dict[str, Any] = {'polymer_type': poly, 'sequence': seq, 'count': count}
        name = str(item.get('name') or '').strip()
        if name:
            entry['name'] = name
        copy_ids = item.get('copy_ids')
        if copy_ids is not None:
            if not isinstance(copy_ids, list) or len(copy_ids) != count or len(set(copy_ids)) != count:
                raise ValueError(f'masked_chains[{idx}].copy_ids must contain {count} unique non-empty IDs')
            entry['copy_ids'] = [str(c).strip() for c in copy_ids]
        normalized.append(entry)
    return normalized


# ---------------------------------------------------------------------------
# Pure-Python mmCIF and PDB parsing + UNK -> GLY inverse-folding PDB writer
# ---------------------------------------------------------------------------

def _tokenize_cif_line(line: str) -> list[str]:
    tokens: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        while i < n and line[i].isspace():
            i += 1
        if i >= n:
            break
        ch = line[i]
        if ch == '#':
            break
        if ch == chr(39) or ch == DQUOTE:
            quote = ch
            i += 1
            start = i
            while i < n:
                if line[i] == quote and (i + 1 == n or line[i + 1].isspace()):
                    break
                i += 1
            tokens.append(line[start:i])
            if i < n and line[i] == quote:
                i += 1
        else:
            start = i
            while i < n and not line[i].isspace():
                i += 1
            tokens.append(line[start:i])
    return tokens


def _parse_optional_model_number(raw: Any, field_name: str = 'model_number') -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError(f'{field_name} must be a positive integer, not boolean: {raw!r}')
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped or stripped.lower() == 'null':
            return None
        raw = stripped
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f'Invalid {field_name} {raw!r}; expected positive integer') from exc
    if val <= 0:
        raise ValueError(f'{field_name} must be >= 1, got {val}')
    return val


def _cif_field(row: dict[str, str], *names: str, default: str = '') -> str:
    for name in names:
        val = (row.get(name) or '').strip()
        if val and val not in {'.', '?'}:
            return val
    return default


def parse_mmcif_atom_sites(cif_path: Path) -> list[dict[str, str]]:
    '''Extract all _atom_site loop (or single-record key-value) records from an mmCIF file in pure Python.'''
    lines = Path(cif_path).read_text(encoding='utf-8').splitlines()
    records: list[dict[str, str]] = []
    single_row: dict[str, str] = {}
    idx = 0
    total = len(lines)
    while idx < total:
        stripped = lines[idx].strip()
        if stripped != 'loop_':
            if stripped.startswith('_atom_site.'):
                toks = _tokenize_cif_line(lines[idx])
                if len(toks) >= 2 and toks[0].startswith('_atom_site.'):
                    single_row[toks[0].split('.', 1)[1]] = toks[1]
            idx += 1
            continue
        idx += 1
        columns: list[str] = []
        while idx < total:
            tag = lines[idx].strip()
            if not tag or tag.startswith('#'):
                idx += 1
                continue
            if tag.startswith('_'):
                columns.append(tag)
                idx += 1
            else:
                break
        if not columns or not all(col.startswith('_atom_site.') for col in columns):
            continue
        short_cols = [col.split('.', 1)[1] for col in columns]
        ncols = len(short_cols)
        pending: list[str] = []
        while idx < total:
            raw_line = lines[idx]
            stripped = raw_line.strip()
            if not stripped or stripped.startswith('#'):
                if stripped.startswith('#') and not pending:
                    idx += 1
                    break
                idx += 1
                continue
            if stripped == 'loop_' or stripped.startswith('data_') or stripped.startswith('_'):
                break
            pending.extend(_tokenize_cif_line(raw_line))
            while len(pending) >= ncols:
                row_tokens = pending[:ncols]
                pending = pending[ncols:]
                records.append(dict(zip(short_cols, row_tokens)))
            idx += 1
    if not records and single_row:
        records.append(single_row)
    return records


def _classify_chain_residues(res_names: list[str]) -> str:
    if not res_names:
        return 'protein'
    dna_hits = sum(1 for r in res_names if r in DNA_RES_MAP)
    rna_hits = sum(1 for r in res_names if r in RNA_RES_MAP)
    aa_hits = sum(1 for r in res_names if r in THREE_TO_ONE_AA)
    if dna_hits > aa_hits and dna_hits >= rna_hits:
        return 'dna'
    if rna_hits > aa_hits and rna_hits > dna_hits:
        return 'rna'
    return 'protein'


def _residue_to_one_letter(comp_id: str, polymer_type: str) -> str:
    code = comp_id.strip().upper()
    if polymer_type == 'dna':
        return DNA_RES_MAP.get(code, 'N')
    if polymer_type == 'rna':
        return RNA_RES_MAP.get(code, 'N')
    return THREE_TO_ONE_AA.get(code, 'X')


def extract_chains_from_structure(
    structure_path: Path,
    *,
    model_number: int | None = None,
) -> dict[str, dict[str, Any]]:
    '''Extract polymer chains and ordered residue tables from a PDB or mmCIF file.'''
    path = Path(structure_path)
    if not path.is_file():
        raise FileNotFoundError(f'Structure file not found: {path}')
    requested_model = _parse_optional_model_number(model_number, 'model_number')
    effective_model = requested_model if requested_model is not None else 1
    suffix = path.suffix.lower()
    raw_residues: dict[str, list[tuple[int, str, str]]] = {}
    seen_res: dict[str, set[tuple[int, str]]] = {}

    if suffix in {'.cif', '.mmcif'}:
        atom_sites = parse_mmcif_atom_sites(path)
        if not atom_sites:
            raise ValueError(f'No _atom_site records found in mmCIF: {path}')
        available_models: set[int] = set()
        for row in atom_sites:
            group = _cif_field(row, 'group_PDB', default='ATOM').upper()
            if group != 'ATOM':
                continue
            model_raw = _cif_field(row, 'pdbx_PDB_model_num', default='1')
            try:
                row_model = int(model_raw)
            except ValueError:
                continue
            available_models.add(row_model)
            if row_model != effective_model:
                continue
            alt_id = _cif_field(row, 'label_alt_id', default='')
            if alt_id and alt_id != 'A':
                continue
            chain = _cif_field(row, 'auth_asym_id', 'label_asym_id', default='A')
            seq_str = _cif_field(row, 'auth_seq_id', 'label_seq_id', default='')
            if not seq_str:
                continue
            try:
                resseq = int(seq_str)
            except ValueError:
                continue
            icode = _cif_field(row, 'pdbx_PDB_ins_code', default='')
            comp_id = _cif_field(row, 'auth_comp_id', 'label_comp_id', default='UNK').upper()
            key = (resseq, icode)
            bucket = seen_res.setdefault(chain, set())
            if key not in bucket:
                bucket.add(key)
                raw_residues.setdefault(chain, []).append((resseq, icode, comp_id))
        if requested_model is not None and requested_model not in available_models:
            raise ValueError(
                f'Requested model {requested_model} not found in {path}; '
                f'available models: {sorted(available_models)}'
            )
    elif suffix in {'.pdb', '.ent'}:
        saw_model_records = False
        selected_model_found = False
        in_model: int | None = None
        for line in path.read_text(encoding='utf-8').splitlines():
            if line.startswith('MODEL'):
                saw_model_records = True
                parts = line.split()
                in_model = None
                if len(parts) > 1:
                    try:
                        in_model = int(parts[1])
                    except ValueError:
                        in_model = None
                if in_model == effective_model:
                    selected_model_found = True
            elif line.startswith('ENDMDL'):
                if in_model == effective_model:
                    break
                in_model = None
            elif line.startswith('ATOM  '):
                active_model = in_model if saw_model_records else 1
                if active_model != effective_model:
                    continue
                alt = line[16:17].strip()
                if alt and alt != 'A':
                    continue
                comp_id = line[17:20].strip().upper()
                chain = (line[21:22].strip() or 'A')
                resseq_raw = line[22:26].strip()
                if not resseq_raw:
                    continue
                try:
                    resseq = int(resseq_raw)
                except ValueError:
                    continue
                icode = line[26:27].strip()
                key = (resseq, icode)
                bucket = seen_res.setdefault(chain, set())
                if key not in bucket:
                    bucket.add(key)
                    raw_residues.setdefault(chain, []).append((resseq, icode, comp_id))
        if requested_model is not None:
            if saw_model_records and not selected_model_found:
                raise ValueError(f'Requested model {requested_model} not found in {path}')
            if not saw_model_records and requested_model != 1:
                raise ValueError(f'Requested model {requested_model} not found in {path}')
    else:
        raise ValueError(f'Unsupported structure file extension {suffix!r}; expected .pdb or .cif')

    if not raw_residues:
        raise ValueError(f'No polymer ATOM chains extracted from structure: {path}')

    chains: dict[str, dict[str, Any]] = {}
    for chain_id, entries in raw_residues.items():
        poly_type = _classify_chain_residues([e[2] for e in entries])
        residues = [
            {
                'resseq': resseq,
                'icode': icode,
                'comp_id': comp_id,
                'one_letter': _residue_to_one_letter(comp_id, poly_type),
            }
            for resseq, icode, comp_id in entries
        ]
        chains[chain_id] = {
            'chain_id': chain_id,
            'polymer_type': poly_type,
            'sequence': ''.join(r['one_letter'] for r in residues),
            'residues': residues,
        }
    return chains


def _format_pdb_atom_name(atom_name: str, element: str) -> str:
    name = atom_name.strip()
    if len(name) >= 4:
        return name[:4]
    if len(element.strip()) == 1:
        return f' {name:<3s}'
    return f'{name:<4s}'


def convert_unk_cif_to_poly_gly_pdb(cif_path: Path, pdb_path: Path) -> dict[str, Any]:
    '''Convert OpenDDE UNK mmCIF to an inverse-folding-ready poly-GLY PDB.

    - UNK residues are converted to GLY keeping only backbone heavy atoms (N, CA, C, O).
    - Fixed motif residues, target protein chains, nucleic acids, ligands, and ions keep
      their exact residue identities and full atom sets untouched.
    - Original raw UNK mmCIF is never modified.
    '''
    cif_path = Path(cif_path)
    pdb_path = Path(pdb_path)
    atom_sites = parse_mmcif_atom_sites(cif_path)
    if not atom_sites:
        raise ValueError(f'No _atom_site records found in mmCIF: {cif_path}')

    pdb_lines: list[str] = [
        f'REMARK   1 GENERATED BY BIOMODSTACK OPENDDE V2-CO BACKBONE DESIGN ({DESIGN_CHECKPOINT_FILENAME})',
        'REMARK   2 UNK BACKBONE RESIDUES CONVERTED TO GLY (N/CA/C/O) FOR INVERSE FOLDING HANDOFF',
        'REMARK   3 FIXED MOTIF AND TARGET RESIDUES RETAIN ORIGINAL IDENTITIES AND ATOMS',
    ]
    serial = 0
    prev_chain: str | None = None
    prev_group: str | None = None
    prev_comp = 'GLY'
    prev_resseq = 1
    unk_atoms_dropped = 0

    chain_order: list[str] = []
    seen_chains: set[str] = set()
    designable_positions: dict[str, list[int]] = {}
    fixed_positions: dict[str, list[int]] = {}
    seen_designable: dict[str, set[tuple[int, str]]] = {}
    seen_fixed: dict[str, set[tuple[int, str]]] = {}
    chain_res_masked: dict[str, list[str]] = {}
    chain_res_invfold: dict[str, list[str]] = {}
    seen_seq_res: dict[str, set[tuple[int, str]]] = {}

    for row in atom_sites:
        model_num = row.get('pdbx_PDB_model_num', '1')
        if model_num not in {'1', '.', '?'}:
            continue
        group = (row.get('group_PDB') or 'ATOM').strip().upper()
        if group not in {'ATOM', 'HETATM'}:
            group = 'ATOM'
        raw_comp = (row.get('auth_comp_id') or row.get('label_comp_id') or 'UNK').strip().upper()
        atom_name = (row.get('auth_atom_id') or row.get('label_atom_id') or '').strip()
        element = (row.get('type_symbol') or atom_name[:1] or 'C').strip().upper()
        chain_id = (row.get('auth_asym_id') or row.get('label_asym_id') or 'A').strip()
        seq_raw = row.get('auth_seq_id') or row.get('label_seq_id') or '1'
        try:
            resseq = int(seq_raw)
        except ValueError:
            resseq = 1
        icode = row.get('pdbx_PDB_ins_code', '')
        if icode in {'.', '?'}:
            icode = ' '
        else:
            icode = icode[:1] or ' '
        alt_id = row.get('label_alt_id', '.')
        alt_char = ' ' if alt_id in {'.', '?', ''} else alt_id[:1]

        is_unk = raw_comp == 'UNK'
        is_masked_na = raw_comp in {'N', 'DN'}
        if is_unk:
            if atom_name not in BACKBONE_ATOM_NAMES:
                unk_atoms_dropped += 1
                continue
            out_comp = 'GLY'
            out_group = 'ATOM'
        else:
            out_comp = raw_comp[:3]
            out_group = group

        if chain_id not in seen_chains:
            seen_chains.add(chain_id)
            chain_order.append(chain_id)

        if prev_chain is not None and prev_chain != chain_id and prev_group == 'ATOM':
            serial += 1
            pdb_lines.append(f'TER   {serial:5d}      {prev_comp:>3s} {prev_chain[:1]:1s}{prev_resseq:4d}')

        res_key = (resseq, icode.strip())
        if is_unk or is_masked_na:
            dset = seen_designable.setdefault(chain_id, set())
            if res_key not in dset:
                dset.add(res_key)
                designable_positions.setdefault(chain_id, []).append(resseq)
        elif out_group == 'ATOM':
            fset = seen_fixed.setdefault(chain_id, set())
            if res_key not in fset:
                fset.add(res_key)
                fixed_positions.setdefault(chain_id, []).append(resseq)

        if out_group == 'ATOM':
            sset = seen_seq_res.setdefault(chain_id, set())
            if res_key not in sset:
                sset.add(res_key)
                if is_unk:
                    chain_res_masked.setdefault(chain_id, []).append('X')
                    chain_res_invfold.setdefault(chain_id, []).append('G')
                else:
                    one = THREE_TO_ONE_AA.get(raw_comp) or DNA_RES_MAP.get(raw_comp) or RNA_RES_MAP.get(raw_comp) or 'X'
                    chain_res_masked.setdefault(chain_id, []).append(one)
                    chain_res_invfold.setdefault(chain_id, []).append(one)

        x = float(row.get('Cartn_x', '0.0'))
        y = float(row.get('Cartn_y', '0.0'))
        z = float(row.get('Cartn_z', '0.0'))
        occ_raw = row.get('occupancy', '1.0')
        bfac_raw = row.get('B_iso_or_equiv', '0.0')
        occ = float(occ_raw) if occ_raw not in {'.', '?', ''} else 1.0
        bfac = float(bfac_raw) if bfac_raw not in {'.', '?', ''} else 0.0

        serial += 1
        atom_field = _format_pdb_atom_name(atom_name, element)
        pdb_line = (
            f'{out_group:<6s}{serial:5d} {atom_field:4s}{alt_char:1s}{out_comp:>3s} '
            f'{chain_id[:1]:1s}{resseq:4d}{icode:1s}   '
            f'{x:8.3f}{y:8.3f}{z:8.3f}{occ:6.2f}{bfac:6.2f}          {element:>2s}  '
        )
        pdb_lines.append(pdb_line)
        prev_chain = chain_id
        prev_group = out_group
        prev_comp = out_comp
        prev_resseq = resseq

    if prev_chain is not None and prev_group == 'ATOM':
        serial += 1
        pdb_lines.append(f'TER   {serial:5d}      {prev_comp:>3s} {prev_chain[:1]:1s}{prev_resseq:4d}')
    pdb_lines.append('END')

    pdb_path.parent.mkdir(parents=True, exist_ok=True)
    pdb_path.write_text(NL.join(pdb_lines) + NL, encoding='utf-8')

    designed_chains = [ch for ch in chain_order if designable_positions.get(ch)]
    fixed_chains = [ch for ch in chain_order if not designable_positions.get(ch) and fixed_positions.get(ch)]
    total_unk = sum(len(v) for v in designable_positions.values())

    return {
        'original_cif_sha256': _sha256_file(cif_path),
        'pdb_sha256': _sha256_file(pdb_path),
        'total_atoms_written': sum(1 for l in pdb_lines if l.startswith(('ATOM  ', 'HETATM'))),
        'unk_to_gly_converted_residues': total_unk,
        'unk_atoms_dropped': unk_atoms_dropped,
        'chains': chain_order,
        'designed_chains': designed_chains,
        'fixed_chains': fixed_chains,
        'designable_positions': designable_positions,
        'fixed_positions': fixed_positions,
        'chain_sequences_masked': {ch: ''.join(seq) for ch, seq in chain_res_masked.items()},
        'chain_sequences_inverse_fold': {ch: ''.join(seq) for ch, seq in chain_res_invfold.items()},
        'inverse_fold_handoff_ready': True,
    }


def inspect_raw_cif_chains(cif_path: Path) -> dict[str, Any]:
    '''Inspect chains and UNK positions from a raw mmCIF without writing a PDB.'''
    atom_sites = parse_mmcif_atom_sites(cif_path)
    chain_order: list[str] = []
    seen_chains: set[str] = set()
    designable_positions: dict[str, list[int]] = {}
    fixed_positions: dict[str, list[int]] = {}
    seen_res: dict[str, set[tuple[int, str]]] = {}
    chain_res_masked: dict[str, list[str]] = {}
    chain_comp_ids: dict[str, list[str]] = {}
    unk_protein_count = 0
    masked_na_count = 0
    for row in atom_sites:
        if row.get('pdbx_PDB_model_num', '1') not in {'1', '.', '?'}:
            continue
        group = (row.get('group_PDB') or 'ATOM').strip().upper()
        if group != 'ATOM':
            continue
        chain_id = (row.get('auth_asym_id') or row.get('label_asym_id') or 'A').strip()
        if chain_id not in seen_chains:
            seen_chains.add(chain_id)
            chain_order.append(chain_id)
        seq_raw = row.get('auth_seq_id') or row.get('label_seq_id') or '1'
        try:
            resseq = int(seq_raw)
        except ValueError:
            resseq = 1
        icode = row.get('pdbx_PDB_ins_code', '')
        if icode in {'.', '?'}:
            icode = ''
        res_key = (resseq, icode)
        if res_key in seen_res.setdefault(chain_id, set()):
            continue
        seen_res[chain_id].add(res_key)
        comp = (row.get('auth_comp_id') or row.get('label_comp_id') or 'UNK').strip().upper()
        chain_comp_ids.setdefault(chain_id, []).append(comp)
        if comp == 'UNK':
            unk_protein_count += 1
            designable_positions.setdefault(chain_id, []).append(resseq)
            chain_res_masked.setdefault(chain_id, []).append('X')
        elif comp in {'N', 'DN'}:
            masked_na_count += 1
            designable_positions.setdefault(chain_id, []).append(resseq)
            chain_res_masked.setdefault(chain_id, []).append('N')
        else:
            fixed_positions.setdefault(chain_id, []).append(resseq)
            one = THREE_TO_ONE_AA.get(comp) or DNA_RES_MAP.get(comp) or RNA_RES_MAP.get(comp) or 'X'
            chain_res_masked.setdefault(chain_id, []).append(one)

    polymer_types = {ch: _classify_chain_residues(comps) for ch, comps in chain_comp_ids.items()}
    designed_chains = [ch for ch in chain_order if designable_positions.get(ch)]
    fixed_chains = [ch for ch in chain_order if not designable_positions.get(ch) and fixed_positions.get(ch)]
    return {
        'original_cif_sha256': _sha256_file(cif_path),
        'pdb_sha256': None,
        'unk_to_gly_converted_residues': 0,
        'unk_residue_count': unk_protein_count,
        'masked_nucleic_residues': masked_na_count,
        'chains': chain_order,
        'polymer_types': polymer_types,
        'designed_chains': designed_chains,
        'fixed_chains': fixed_chains,
        'designable_positions': designable_positions,
        'fixed_positions': fixed_positions,
        'chain_sequences_masked': {ch: ''.join(seq) for ch, seq in chain_res_masked.items()},
        'chain_sequences_inverse_fold': {},
        'inverse_fold_handoff_ready': False,
    }


# ---------------------------------------------------------------------------
# Masked Task Compiler (Unconditional / Motif Scaffolding / Target Binder)
# ---------------------------------------------------------------------------

def _parse_motif_contig_segment(seg: str) -> tuple[str, int, str, int, str] | None:
    '''Parse motif contig token (A:-5, A-5, A:-5-10, A:7, A:7A, A:7A-10, A1-12).'''
    match = _CONTIG_MOTIF_COLON_RE.match(seg) or _CONTIG_MOTIF_COMPACT_RE.match(seg)
    if not match:
        return None
    chain_id = match.group(1)
    start = int(match.group(2))
    start_icode = (match.group(3) or '').strip()
    if match.group(4) is not None:
        end = int(match.group(4))
        end_icode = (match.group(5) or '').strip()
    else:
        end = start
        end_icode = start_icode
    return chain_id, start, start_icode, end, end_icode


def _resolve_chain_motif_residues(
    chain_info: dict[str, Any],
    *,
    chain_id: str,
    start: int,
    start_icode: str,
    end: int,
    end_icode: str,
    label: str,
) -> list[dict[str, Any]]:
    if end < start or (end == start and end_icode < start_icode):
        raise ValueError(f'Invalid motif contig range {label!r}: start must be <= end')

    ordered_residues = chain_info['residues']
    res_by_key: dict[tuple[int, str], dict[str, Any]] = {}
    idx_by_key: dict[tuple[int, str], int] = {}
    for idx, entry in enumerate(ordered_residues):
        key = (int(entry['resseq']), str(entry.get('icode') or '').strip())
        if key not in res_by_key:
            res_by_key[key] = entry
            idx_by_key[key] = idx

    start_key = (start, start_icode)
    end_key = (end, end_icode)

    if start_key == end_key:
        entry = res_by_key.get(start_key)
        if entry is None:
            raise ValueError(
                f'Motif contig {label!r} references missing residue {chain_id}:{start}{start_icode} on chain {chain_id!r}'
            )
        return [entry]

    if start_key not in res_by_key:
        raise ValueError(
            f'Motif contig {label!r} references missing start residue {chain_id}:{start}{start_icode} on chain {chain_id!r}'
        )
    if end_key not in res_by_key:
        raise ValueError(
            f'Motif contig {label!r} references missing end residue {chain_id}:{end}{end_icode} on chain {chain_id!r}'
        )

    if start_icode or end_icode:
        start_idx = idx_by_key[start_key]
        end_idx = idx_by_key[end_key]
        if end_idx < start_idx:
            raise ValueError(
                f'Invalid motif contig range {label!r}: end {chain_id}:{end}{end_icode} precedes start {chain_id}:{start}{start_icode}'
            )
        return ordered_residues[start_idx:end_idx + 1]

    selected: list[dict[str, Any]] = []
    missing_nums: list[int] = []
    skip_zero = (
        start < 0 < end
        and (0, '') not in res_by_key
        and (-1, '') in idx_by_key
        and (1, '') in idx_by_key
        and idx_by_key[(1, '')] == idx_by_key[(-1, '')] + 1
    )
    for pos in range(start, end + 1):
        if pos == 0 and skip_zero:
            continue
        entry = res_by_key.get((pos, ''))
        if entry is None:
            missing_nums.append(pos)
        else:
            selected.append(entry)
    if missing_nums:
        raise ValueError(
            f'Motif contig {label!r} references missing residue(s) {missing_nums[:5]} on chain {chain_id!r}'
        )
    return selected


def _compile_contig_sequence(
    structure_chains: dict[str, dict[str, Any]],
    contig: str,
    *,
    polymer_type: str = 'protein',
    rng_seed: int = 101,
) -> tuple[str, list[dict[str, Any]]]:
    '''Build a masked sequence + residue mapping from a contig specification.'''
    wildcard = wildcard_char_for_polymer(polymer_type)
    rng = random.Random(rng_seed)
    segments = [seg.strip() for seg in str(contig or '').replace(',', '/').split('/') if seg.strip()]
    if not segments:
        raise ValueError('Motif contig specification must be non-empty')

    pieces: list[str] = []
    mapping: list[dict[str, Any]] = []
    cursor = 1
    saw_motif = False
    saw_scaffold = False

    for seg in segments:
        parsed_motif = _parse_motif_contig_segment(seg)
        if parsed_motif is not None:
            chain_id, start, start_icode, end, end_icode = parsed_motif
            chain_info = structure_chains.get(chain_id)
            if chain_info is None:
                raise ValueError(
                    f'Motif contig references absent chain {chain_id!r}; available chains: {sorted(structure_chains)}'
                )
            resolved = _resolve_chain_motif_residues(
                chain_info,
                chain_id=chain_id,
                start=start,
                start_icode=start_icode,
                end=end,
                end_icode=end_icode,
                label=seg,
            )
            seq_part = ''.join(r['one_letter'] for r in resolved)
            pieces.append(seq_part)
            mapping.append({
                'kind': 'motif',
                'source_chain': chain_id,
                'source_start': start,
                'source_end': end,
                'source_start_icode': start_icode,
                'source_end_icode': end_icode,
                'designed_start': cursor,
                'designed_end': cursor + len(seq_part) - 1,
                'length': len(seq_part),
                'sequence': seq_part,
            })
            cursor += len(seq_part)
            saw_motif = True
            continue

        m_span = _CONTIG_SPAN_RE.match(seg)
        if m_span:
            low = int(m_span.group(1))
            high = int(m_span.group(2)) if m_span.group(2) is not None else low
            if high < low or low < 0:
                raise ValueError(f'Invalid scaffold span {seg!r}; expected low <= high and non-negative')
            if high == 0:
                continue
            chosen = low if low == high else rng.randint(low, high)
            if chosen > 0:
                span_seq = wildcard * chosen
                pieces.append(span_seq)
                mapping.append({
                    'kind': 'scaffold',
                    'min_length': low,
                    'max_length': high,
                    'designed_start': cursor,
                    'designed_end': cursor + chosen - 1,
                    'length': chosen,
                    'sequence': span_seq,
                })
                cursor += chosen
                saw_scaffold = True
            continue

        raise ValueError(
            f'Invalid motif contig segment {seg!r}; expected scaffold length (e.g. 10 or 8-15) '
            'or chain range (e.g. A1-12, A:-5-10, A:7A).'
        )

    if not saw_motif:
        raise ValueError('Motif contig must include at least one fixed motif chain range (e.g. A1-12)')
    if not saw_scaffold:
        raise ValueError('Motif contig must include at least one masked scaffold span (e.g. 10 or 8-15)')
    return ''.join(pieces), mapping


def _compile_motif_ranges(
    structure_chains: dict[str, dict[str, Any]],
    motif_ranges: list[dict[str, Any]],
    *,
    polymer_type: str = 'protein',
) -> tuple[str, list[dict[str, Any]]]:
    wildcard = wildcard_char_for_polymer(polymer_type)
    pieces: list[str] = []
    mapping: list[dict[str, Any]] = []
    cursor = 1
    saw_scaffold = False
    for item in motif_ranges:
        pad_left = int(item.get('pad_left', 0) or 0)
        if pad_left < 0:
            raise ValueError('motif_ranges pad_left must be >= 0')
        if pad_left > 0:
            s = wildcard * pad_left
            pieces.append(s)
            mapping.append({'kind': 'scaffold', 'designed_start': cursor, 'designed_end': cursor + pad_left - 1, 'length': pad_left, 'sequence': s})
            cursor += pad_left
            saw_scaffold = True
        chain_id = str(item.get('chain') or '').strip()
        start = int(item['start'])
        end = int(item['end'])
        default_icode = str(item.get('icode') or item.get('insertion_code') or '').strip()
        start_icode = str(item.get('start_icode') if item.get('start_icode') is not None else default_icode).strip()
        end_icode = str(
            item.get('end_icode')
            if item.get('end_icode') is not None
            else (default_icode if start == end else '')
        ).strip()
        chain_info = structure_chains.get(chain_id)
        if chain_info is None:
            raise ValueError(f'motif_ranges references absent chain {chain_id!r}')
        resolved = _resolve_chain_motif_residues(
            chain_info,
            chain_id=chain_id,
            start=start,
            start_icode=start_icode,
            end=end,
            end_icode=end_icode,
            label=f'{chain_id}:{start}{start_icode}-{end}{end_icode}',
        )
        seq_part = ''.join(r['one_letter'] for r in resolved)
        pieces.append(seq_part)
        mapping.append({
            'kind': 'motif',
            'source_chain': chain_id,
            'source_start': start,
            'source_end': end,
            'source_start_icode': start_icode,
            'source_end_icode': end_icode,
            'designed_start': cursor,
            'designed_end': cursor + len(seq_part) - 1,
            'length': len(seq_part),
            'sequence': seq_part,
        })
        cursor += len(seq_part)
        pad_right = int(item.get('pad_right', 0) or 0)
        if pad_right < 0:
            raise ValueError('motif_ranges pad_right must be >= 0')
        if pad_right > 0:
            s = wildcard * pad_right
            pieces.append(s)
            mapping.append({'kind': 'scaffold', 'designed_start': cursor, 'designed_end': cursor + pad_right - 1, 'length': pad_right, 'sequence': s})
            cursor += pad_right
            saw_scaffold = True
    if not pieces:
        raise ValueError('motif_ranges must be non-empty')
    if not saw_scaffold:
        raise ValueError('motif_ranges must include at least one non-zero pad_left or pad_right scaffold span')
    return ''.join(pieces), mapping


def _polymer_entry(polymer_type: str, sequence: str, *, count: int = 1, copy_ids: list[str] | None = None, modifications: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    key_map = {'protein': 'proteinChain', 'peptide': 'proteinChain', 'rna': 'rnaSequence', 'dna': 'dnaSequence'}
    body: dict[str, Any] = {'sequence': sequence, 'count': int(count)}
    if copy_ids:
        body['id'] = list(copy_ids)
    if modifications:
        body['modifications'] = copy.deepcopy(modifications)
    return {key_map[polymer_type]: body}


def _component_to_opendde_sequence_entry(comp: dict[str, Any]) -> dict[str, Any]:
    ctype = str(comp.get('type') or 'protein').strip().lower()
    count = int(comp.get('count') or 1)
    ids = comp.get('copy_ids')
    if ids is None:
        raw_id = comp.get('id')
        ids = raw_id if isinstance(raw_id, list) else ([raw_id] if raw_id and count == 1 else None)
    if ctype in {'protein', 'peptide', 'dna', 'rna'}:
        entry = _polymer_entry(ctype, str(comp['sequence']), count=count, copy_ids=ids, modifications=comp.get('modifications'))
        if ctype in {'protein', 'peptide'}:
            for k in ('unpairedMsa', 'pairedMsa', 'unpairedMsaPath', 'pairedMsaPath', 'msa'):
                if comp.get(k) is not None:
                    entry['proteinChain'][k] = copy.deepcopy(comp[k])
        return entry
    if ctype == 'ligand':
        body: dict[str, Any] = {'count': count}
        if ids:
            body['id'] = list(ids)
        if comp.get('ligand_file'):
            lf = str(comp['ligand_file'])
            body['ligand'] = lf if lf.startswith('FILE_') else f'FILE_{lf}'
        elif comp.get('ccd'):
            ccd = str(comp['ccd']).strip()
            body['ligand'] = ccd if ccd.startswith('CCD_') else f'CCD_{ccd}'
        else:
            body['ligand'] = str(comp['smiles']).strip()
        return {'ligand': body}
    if ctype == 'ion':
        body = {'ion': str(comp.get('ion') or comp.get('element') or comp.get('ccd')).strip().upper(), 'count': count}
        if ids:
            body['id'] = list(ids)
        return {'ion': body}
    raise ValueError(f'Unsupported OpenDDE component type: {ctype!r}')


def _collect_target_components(spec: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    '''Collect ordered target chemistry components for binder_design.

    Returns (bms_components_for_validation, opendde_sequence_entries).
    '''
    bms_components: list[dict[str, Any]] = []
    seq_entries: list[dict[str, Any]] = []

    target_struct = str(spec.get('target_structure_path') or '').strip()
    if target_struct:
        raw_target_model = (
            spec.get('target_model_number')
            if spec.get('target_model_number') is not None
            else spec.get('opendde_target_model_number')
        )
        target_model_number = _parse_optional_model_number(raw_target_model, 'target_model_number')
        extracted = extract_chains_from_structure(Path(target_struct), model_number=target_model_number)
        raw_chains = spec.get('target_chains')
        if isinstance(raw_chains, str) and raw_chains.strip():
            wanted = [c.strip() for c in raw_chains.split(',') if c.strip()]
        elif isinstance(raw_chains, (list, tuple)) and raw_chains:
            wanted = [str(c).strip() for c in raw_chains if str(c).strip()]
        else:
            wanted = list(extracted.keys())
        for ch_id in wanted:
            if ch_id not in extracted:
                raise ValueError(
                    f'Target chain {ch_id!r} not found in {target_struct}; available: {sorted(extracted)}'
                )
            info = extracted[ch_id]
            comp = {
                'type': info['polymer_type'],
                'sequence': info['sequence'],
                'count': 1,
                'copy_ids': [ch_id],
            }
            bms_components.append(comp)
            seq_entries.append(_component_to_opendde_sequence_entry(comp))

    explicit = spec.get('complex_components') or spec.get('target_components') or []
    if explicit:
        for raw_comp in explicit:
            comp = copy.deepcopy(raw_comp)
            bms_components.append(comp)
            seq_entries.append(_component_to_opendde_sequence_entry(comp))

    if str(spec.get('target_sequence') or '').strip():
        seq = ''.join(ch for ch in str(spec['target_sequence']).upper() if not ch.isspace())
        comp = {'type': 'protein', 'sequence': seq, 'count': 1}
        bms_components.append(comp)
        seq_entries.append(_component_to_opendde_sequence_entry(comp))

    if str(spec.get('target_dna_sequence') or '').strip():
        dna = ''.join(ch for ch in str(spec['target_dna_sequence']).upper() if not ch.isspace())
        comp = {'type': 'dna', 'sequence': dna, 'count': 1}
        bms_components.append(comp)
        seq_entries.append(_component_to_opendde_sequence_entry(comp))

    if str(spec.get('target_rna_sequence') or '').strip():
        rna = ''.join(ch for ch in str(spec['target_rna_sequence']).upper() if not ch.isspace())
        comp = {'type': 'rna', 'sequence': rna, 'count': 1}
        bms_components.append(comp)
        seq_entries.append(_component_to_opendde_sequence_entry(comp))

    if str(spec.get('target_ligand_smiles') or '').strip():
        comp = {'type': 'ligand', 'smiles': str(spec['target_ligand_smiles']).strip(), 'count': 1}
        bms_components.append(comp)
        seq_entries.append(_component_to_opendde_sequence_entry(comp))

    if str(spec.get('target_ligand_ccd') or '').strip():
        ccd = str(spec['target_ligand_ccd']).strip().upper()
        if not ccd.startswith('CCD_'):
            ccd = f'CCD_{ccd}'
        comp = {'type': 'ligand', 'ccd': ccd, 'count': 1}
        bms_components.append(comp)
        seq_entries.append(_component_to_opendde_sequence_entry(comp))

    if str(spec.get('target_ligand_sdf') or '').strip():
        comp = {'type': 'ligand', 'ligand_file': str(spec['target_ligand_sdf']).strip(), 'count': 1}
        bms_components.append(comp)
        seq_entries.append(_component_to_opendde_sequence_entry(comp))

    if str(spec.get('target_ion') or '').strip():
        comp = {'type': 'ion', 'ion': str(spec['target_ion']).strip().upper(), 'count': 1}
        bms_components.append(comp)
        seq_entries.append(_component_to_opendde_sequence_entry(comp))

    return bms_components, seq_entries


def compile_backbone_design_tasks(spec: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    '''Compile OpenDDE v2-CO native JSON tasks and per-task metadata.

    Returns (opendde_tasks, task_metadata_records).
    '''
    validate_design_checkpoint(spec.get('opendde_checkpoint'))
    task_mode = str(spec.get('design_task') or spec.get('task') or 'unconditional').strip().lower()
    if task_mode not in ALLOWED_DESIGN_TASKS:
        raise ValueError(f'Unsupported OpenDDE backbone design task {task_mode!r}; expected one of {ALLOWED_DESIGN_TASKS}')

    polymer_type = str(spec.get('binder_polymer_type') or 'protein').strip().lower()
    if polymer_type not in ALLOWED_POLYMER_TYPES:
        raise ValueError(f'Unsupported binder_polymer_type {polymer_type!r}; expected one of {ALLOWED_POLYMER_TYPES}')
    wildcard = wildcard_char_for_polymer(polymer_type)

    seeds = parse_seeds(spec.get('opendde_seeds', '101'))
    binder_count = int(spec.get('binder_count') or 1)
    if binder_count < 1 or binder_count > 8:
        raise ValueError(f'binder_count must be between 1 and 8, got {binder_count}')

    job_prefix = _sanitize_token(str(spec.get('job_name') or 'opendde_co'))
    distance_constraint = spec.get('distance_constraint')
    tfg_constraint = spec.get('constraint')
    covalent_bonds = spec.get('covalent_bonds')
    use_tfg = parse_bool(spec.get('opendde_use_tfg_guidance'), default=False)
    tfg_rigid = parse_tfg_rigid_list(spec.get('opendde_tfg_rigid'))

    tasks: list[dict[str, Any]] = []
    task_metas: list[dict[str, Any]] = []

    def _normalize_tfg_constraint(
        raw_tfg: Any,
        bms_comps: list[dict[str, Any]],
        extra_meta: dict[str, Any],
    ) -> Any:
        if not isinstance(raw_tfg, dict):
            return copy.deepcopy(raw_tfg)
        effective = copy.deepcopy(raw_tfg)
        from opendde_chemistry import Component, _resolve_chain_ids
        comp_models = [Component.model_validate(c) for c in bms_comps]
        per_comp_chains, _all_chains = _resolve_chain_ids(comp_models)
        target_count = int(extra_meta.get('target_component_count') or 0)
        designed_chains = [
            ch for group in per_comp_chains[target_count:] for ch in group
        ]
        epi = effective.get('epitope')
        if isinstance(epi, dict):
            raw_res = epi.get('residues')
            if isinstance(raw_res, list):
                norm_res = []
                for item in raw_res:
                    if isinstance(item, dict):
                        r = copy.deepcopy(item)
                        if 'copy_index' in r:
                            ci = r.pop('copy_index')
                            if r.get('copy') is None:
                                r['copy'] = ci
                        if r.get('copy') is None:
                            r['copy'] = 1
                        norm_res.append(r)
                    else:
                        norm_res.append(item)
                epi['residues'] = norm_res
            if ('movable_chains' not in effective or effective['movable_chains'] is None) and designed_chains:
                effective['movable_chains'] = list(designed_chains)
        if isinstance(effective.get('movable_chains'), list) and 'binder' in effective['movable_chains']:
            expanded: list[str] = []
            for tok in effective['movable_chains']:
                if tok == 'binder':
                    for ch in designed_chains:
                        if ch not in expanded:
                            expanded.append(ch)
                elif tok not in expanded:
                    expanded.append(tok)
            effective['movable_chains'] = expanded
        return effective

    def _attach_and_validate(name: str, bms_comps: list[dict[str, Any]], seq_entries: list[dict[str, Any]], extra_meta: dict[str, Any]) -> None:
        effective_tfg = (
            _normalize_tfg_constraint(tfg_constraint, bms_comps, extra_meta)
            if tfg_constraint is not None
            else None
        )
        val_payload: dict[str, Any] = {
            'complex_components': bms_comps,
            'opendde_checkpoint': DESIGN_CHECKPOINT,
        }
        if covalent_bonds is not None:
            val_payload['covalent_bonds'] = covalent_bonds
        if distance_constraint is not None:
            val_payload['distance_constraint'] = distance_constraint
        if effective_tfg is not None:
            val_payload['constraint'] = effective_tfg
        if use_tfg is not None:
            val_payload['opendde_use_tfg_guidance'] = use_tfg
        if tfg_rigid:
            val_payload['opendde_tfg_rigid'] = tfg_rigid
        validate_chemistry(val_payload)

        entry: dict[str, Any] = {
            'name': _sanitize_token(name),
            'modelSeeds': list(seeds),
            'sequences': seq_entries,
        }
        if covalent_bonds is not None:
            entry['covalent_bonds'] = copy.deepcopy(covalent_bonds)
        if distance_constraint is not None:
            entry['distance_constraint'] = copy.deepcopy(distance_constraint)
        if effective_tfg is not None:
            entry['constraint'] = copy.deepcopy(effective_tfg)
        tasks.append(entry)
        task_metas.append({'input_index': len(tasks) - 1, 'input_name': entry['name'], **extra_meta})

    raw_masked_chains = spec.get('masked_chains') if spec.get('masked_chains') is not None else spec.get('opendde_masked_chains')
    masked_chains = normalize_masked_chains(raw_masked_chains, default_polymer_type=polymer_type)

    if masked_chains:
        has_wildcard = any(
            wildcard_char_for_polymer(mc['polymer_type']) in mc['sequence']
            for mc in masked_chains
        )
        if not has_wildcard:
            raise ValueError('masked_chains must include at least one wildcard position (X for protein, N for RNA/DNA)')
        if task_mode == 'motif_scaffolding':
            has_fixed = any(
                any(ch != wildcard_char_for_polymer(mc['polymer_type']) for ch in mc['sequence'])
                for mc in masked_chains
            )
            if not has_fixed:
                raise ValueError('Motif scaffolding masked_chains must contain at least one fixed residue')
        designed_bms: list[dict[str, Any]] = []
        designed_entries: list[dict[str, Any]] = []
        for mc in masked_chains:
            comp: dict[str, Any] = {'type': mc['polymer_type'], 'sequence': mc['sequence'], 'count': mc['count']}
            if mc.get('name'):
                comp['name'] = mc['name']
            if mc.get('copy_ids'):
                comp['copy_ids'] = list(mc['copy_ids'])
            designed_bms.append(comp)
            entry = _polymer_entry(mc['polymer_type'], mc['sequence'], count=mc['count'])
            if mc.get('copy_ids'):
                next(iter(entry.values()))['id'] = list(mc['copy_ids'])
            designed_entries.append(entry)

        ctx_comps: list[dict[str, Any]] = []
        ctx_entries: list[dict[str, Any]] = []
        if task_mode in {'motif_scaffolding', 'binder_design'}:
            ctx_comps, ctx_entries = _collect_target_components(spec)
        if task_mode == 'binder_design' and not ctx_comps:
            raise ValueError(
                'Target-conditioned binder_design requires at least one target chain/entity '
                '(target_structure_path, complex_components, target_sequence, DNA/RNA, ligand, or ion).'
            )
        total_len = sum(len(mc['sequence']) * mc['count'] for mc in masked_chains)
        joined_seq = ':'.join(mc['sequence'] for mc in masked_chains)
        suffix_tag = 'uncond' if task_mode == 'unconditional' else ('motif' if task_mode == 'motif_scaffolding' else 'binder')
        _attach_and_validate(
            f'{job_prefix}_{suffix_tag}_multichain_{len(masked_chains)}c_L{total_len}',
            [*copy.deepcopy(ctx_comps), *designed_bms],
            [*copy.deepcopy(ctx_entries), *designed_entries],
            {
                'design_task': task_mode,
                'polymer_type': masked_chains[0]['polymer_type'],
                'polymer_types': [mc['polymer_type'] for mc in masked_chains],
                'designed_length': total_len,
                'designed_chain_count': sum(mc['count'] for mc in masked_chains),
                'masked_sequence': joined_seq,
                'masked_chains': masked_chains,
                'target_component_count': len(ctx_comps),
            },
        )
        return tasks, task_metas

    if task_mode == 'unconditional':
        raw_masked = str(spec.get('masked_sequence') or '').strip()
        if raw_masked:
            seq = normalize_masked_sequence(raw_masked, polymer_type)
            if wildcard not in seq:
                raise ValueError(f'Unconditional masked_sequence must contain at least one {wildcard!r} token')
            comp = {'type': polymer_type, 'sequence': seq, 'count': binder_count}
            _attach_and_validate(
                f'{job_prefix}_uncond_L{len(seq)}',
                [comp],
                [_polymer_entry(polymer_type, seq, count=binder_count)],
                {'design_task': task_mode, 'polymer_type': polymer_type, 'designed_length': len(seq), 'masked_sequence': seq},
            )
        else:
            lengths = parse_target_lengths(spec.get('target_lengths') or '100')
            if not lengths:
                raise ValueError('Unconditional backbone design requires target_lengths or masked_sequence')
            for length in lengths:
                seq = wildcard * length
                comp = {'type': polymer_type, 'sequence': seq, 'count': binder_count}
                _attach_and_validate(
                    f'{job_prefix}_uncond_L{length}',
                    [comp],
                    [_polymer_entry(polymer_type, seq, count=binder_count)],
                    {'design_task': task_mode, 'polymer_type': polymer_type, 'designed_length': length, 'masked_sequence': seq},
                )

    elif task_mode == 'motif_scaffolding':
        raw_masked = str(spec.get('masked_sequence') or '').strip()
        motif_struct = str(spec.get('motif_structure_path') or '').strip()
        motif_contig = str(spec.get('motif_contig') or '').strip()
        motif_ranges = spec.get('motif_ranges')
        mapping: list[dict[str, Any]] = []
        if raw_masked:
            seq = normalize_masked_sequence(raw_masked, polymer_type)
            if wildcard not in seq:
                raise ValueError(f'Motif scaffolding masked_sequence must contain masked scaffold spans ({wildcard!r})')
            if all(ch == wildcard for ch in seq):
                raise ValueError('Motif scaffolding masked_sequence must contain at least one fixed motif residue')
        elif motif_struct and (motif_contig or motif_ranges):
            raw_motif_model = (
                spec.get('motif_model_number')
                if spec.get('motif_model_number') is not None
                else spec.get('opendde_motif_model_number')
            )
            motif_model_number = _parse_optional_model_number(raw_motif_model, 'motif_model_number')
            extracted = extract_chains_from_structure(Path(motif_struct), model_number=motif_model_number)
            if motif_contig:
                seq, mapping = _compile_contig_sequence(
                    extracted, motif_contig, polymer_type=polymer_type, rng_seed=seeds[0]
                )
            else:
                seq, mapping = _compile_motif_ranges(extracted, motif_ranges, polymer_type=polymer_type)
        else:
            raise ValueError(
                'Motif scaffolding requires either masked_sequence or motif_structure_path + (motif_contig or motif_ranges)'
            )

        bms_comps: list[dict[str, Any]] = []
        seq_entries: list[dict[str, Any]] = []
        ctx_comps, ctx_entries = _collect_target_components(spec)
        bms_comps.extend(ctx_comps)
        seq_entries.extend(ctx_entries)
        designed_comp = {'type': polymer_type, 'sequence': seq, 'count': binder_count}
        bms_comps.append(designed_comp)
        seq_entries.append(_polymer_entry(polymer_type, seq, count=binder_count))
        _attach_and_validate(
            f'{job_prefix}_motif_L{len(seq)}',
            bms_comps,
            seq_entries,
            {
                'design_task': task_mode,
                'polymer_type': polymer_type,
                'designed_length': len(seq),
                'masked_sequence': seq,
                'motif_contig': motif_contig or None,
                'motif_mapping': mapping,
                'target_component_count': len(ctx_comps),
            },
        )

    elif task_mode == 'binder_design':
        target_comps, target_entries = _collect_target_components(spec)
        if not target_comps:
            raise ValueError(
                'Target-conditioned binder_design requires at least one target chain/entity '
                '(target_structure_path, complex_components, target_sequence, DNA/RNA, ligand, or ion).'
            )
        raw_masked = str(spec.get('masked_sequence') or '').strip()
        if raw_masked:
            seq = normalize_masked_sequence(raw_masked, polymer_type)
            if wildcard not in seq:
                raise ValueError(f'Binder masked_sequence must contain at least one {wildcard!r} masked position')
            binder_specs = [(f'{job_prefix}_binder_L{len(seq)}', seq)]
        else:
            lengths = parse_target_lengths(spec.get('target_lengths') or '80')
            if not lengths:
                raise ValueError('Binder design requires target_lengths or masked_sequence')
            binder_specs = [(f'{job_prefix}_binder_L{length}', wildcard * length) for length in lengths]

        for task_name, binder_seq in binder_specs:
            bms_comps = [*copy.deepcopy(target_comps), {'type': polymer_type, 'sequence': binder_seq, 'count': binder_count}]
            seq_entries = [*copy.deepcopy(target_entries), _polymer_entry(polymer_type, binder_seq, count=binder_count)]
            _attach_and_validate(
                task_name,
                bms_comps,
                seq_entries,
                {
                    'design_task': task_mode,
                    'polymer_type': polymer_type,
                    'designed_length': len(binder_seq),
                    'masked_sequence': binder_seq,
                    'target_component_count': len(target_comps),
                },
            )

    return tasks, task_metas


def strip_msa_from_fully_masked_chains(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    '''Ensure fully or partially masked protein chains never carry external target MSA bindings.'''
    cleaned = copy.deepcopy(tasks)
    for task in cleaned:
        for entry in task.get('sequences', []):
            if 'proteinChain' in entry:
                seq = str(entry['proteinChain'].get('sequence', '')).upper()
                if seq and is_masked_protein_sequence(seq):
                    for key in ('unpairedMsa', 'pairedMsa', 'unpairedMsaPath', 'pairedMsaPath', 'msa'):
                        entry['proteinChain'].pop(key, None)
    return cleaned


def materialize_masked_chain_empty_msas(tasks: list[dict[str, Any]], msa_dir: Path) -> list[dict[str, Any]]:
    updated = strip_msa_from_fully_masked_chains(tasks)
    msa_dir = Path(msa_dir).resolve()
    for task_idx, task in enumerate(updated):
        for seq_idx, entry in enumerate(task.get('sequences', [])):
            if 'proteinChain' not in entry:
                continue
            chain = entry['proteinChain']
            seq = str(chain.get('sequence', '') or '').strip().upper()
            if seq and is_masked_protein_sequence(seq):
                dst = msa_dir / f'task_{task_idx}_chain_{seq_idx}_empty.a3m'
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(f'>query{NL}{seq}{NL}', encoding='utf-8')
                chain['unpairedMsaPath'] = str(dst)
    return updated


def build_inference_cli_args(
    spec: dict[str, Any],
    *,
    input_json: Path,
    predictions_dir: Path,
    manifest_out: Path,
    weights_dir: Path,
    work_cache: Path,
    dry_run: bool = False,
) -> list[str]:
    '''Compile argv for scripts/run_opendde_inference.py (strictly opendde_v2_co).'''
    checkpoint = validate_design_checkpoint(spec.get('opendde_checkpoint'))
    msa_backend = str(spec.get('opendde_msa_backend') or 'none').strip().lower()
    if msa_backend == 'local':
        raise ValueError('OpenDDE local MSA search is forbidden; use Neurosnap or ColabFold API or none')
    use_msa = parse_bool(spec.get('opendde_use_msa'), default=False) and msa_backend != 'none'
    use_template = parse_bool(spec.get('opendde_use_template'), default=False)
    use_rna_msa = parse_bool(spec.get('opendde_use_rna_msa'), default=False)
    layernorm_type = str(spec.get('opendde_layernorm_type') or 'torch').strip().lower()
    if layernorm_type not in {'torch', 'fast_layernorm'}:
        raise ValueError(f'Unsupported opendde_layernorm_type {layernorm_type!r}; expected torch or fast_layernorm')
    seeds_str = ','.join(str(s) for s in parse_seeds(spec.get('opendde_seeds', '101')))

    argv = [
        '--weights-dir', str(weights_dir),
        '--work-cache', str(work_cache),
        '--checkpoint', checkpoint,
        '--input', str(input_json),
        '--out-dir', str(predictions_dir),
        '--seeds', seeds_str,
        '--sample', str(int(spec.get('opendde_n_sample') or 5)),
        '--step', str(int(spec.get('opendde_n_step') or 200)),
        '--cycle', str(int(spec.get('opendde_n_cycle') or 10)),
        '--dtype', str(spec.get('opendde_dtype') or 'bf16'),
        '--device', str(spec.get('opendde_device') or 'auto'),
        '--use-msa', 'true' if use_msa else 'false',
        '--use-template', 'true' if use_template else 'false',
        '--use-rna-msa', 'true' if use_rna_msa else 'false',
        '--layernorm-type', layernorm_type,
        '--trimul-kernel', str(spec.get('opendde_trimul_kernel') or 'auto'),
        '--triatt-kernel', str(spec.get('opendde_triatt_kernel') or 'auto'),
        '--enable-cache', 'true' if parse_bool(spec.get('opendde_enable_cache'), True) else 'false',
        '--enable-fusion', 'true' if parse_bool(spec.get('opendde_enable_fusion'), True) else 'false',
        '--enable-tf32', 'true' if parse_bool(spec.get('opendde_enable_tf32'), True) else 'false',
        '--deterministic', 'true' if parse_bool(spec.get('opendde_deterministic'), False) else 'false',
        '--need-atom-confidence', 'true' if parse_bool(spec.get('opendde_need_atom_confidence'), True) else 'false',
        '--use-tfg-guidance', 'true' if parse_bool(spec.get('opendde_use_tfg_guidance'), False) else 'false',
        '--kernel-mode', str(spec.get('opendde_kernel_mode') or 'auto'),
        '--low-memory', 'true' if parse_bool(spec.get('opendde_low_memory'), False) else 'false',
        '--numeric-mode', str(spec.get('opendde_numeric_mode') or 'default'),
        '--cp-size', str(int(spec.get('opendde_cp_size') or 1)),
        '--manifest-out', str(manifest_out),
    ]
    for rigid_token in parse_tfg_rigid_list(spec.get('opendde_tfg_rigid')):
        argv.extend(['--tfg-rigid', rigid_token])
    if dry_run:
        argv.append('--dry-run')
    return argv


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + NL, encoding='utf-8')


def _copy_optional_input(path_value: str, input_dir: Path) -> str:
    raw = str(path_value or '').strip()
    if not raw:
        return ''
    src = Path(raw).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f'Input file not found: {src}')
    input_dir.mkdir(parents=True, exist_ok=True)
    dst = input_dir / src.name
    if src != dst:
        shutil.copy2(src, dst)
    return str(dst)


def publish_backbone_designs(
    *,
    output_dir: Path,
    predictions_dir: Path,
    request: dict[str, Any],
    input_json_path: Path | None,
    run_manifest_path: Path | None,
    native_returncode: int,
    dry_run: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    '''Preserve untouched raw UNK CIFs, optionally convert UNK->GLY PDBs, and publish manifests.'''
    output_dir = Path(output_dir).resolve()
    predictions_dir = Path(predictions_dir).resolve()
    original_dir = output_dir / 'original'
    native_raw_dir = output_dir / 'native_raw'
    raw_pdb_dir = output_dir / 'raw' / 'pdbs'
    raw_meta_dir = output_dir / 'raw' / 'metadata'
    original_dir.mkdir(parents=True, exist_ok=True)
    native_raw_dir.mkdir(parents=True, exist_ok=True)
    raw_pdb_dir.mkdir(parents=True, exist_ok=True)
    raw_meta_dir.mkdir(parents=True, exist_ok=True)

    if input_json_path and input_json_path.is_file():
        shutil.copy2(input_json_path, original_dir / 'opendde_input.json')
    if run_manifest_path and run_manifest_path.is_file():
        shutil.copy2(run_manifest_path, original_dir / 'opendde_run_manifest.json')

    spec = request.get('opendde_co', request)
    emit_poly_gly = parse_bool(spec.get('opendde_emit_poly_gly_pdb'), default=True)
    task_metas = {m['input_name']: m for m in request.get('task_metadata', []) if isinstance(m, dict) and m.get('input_name')}
    prefix = _sanitize_token(str(request.get('job_name') or spec.get('job_name') or 'opendde_co'))
    design_task = str(request.get('task') or spec.get('design_task') or 'unconditional')

    def _rel(p: Path | None) -> str | None:
        return p.relative_to(output_dir).as_posix() if p is not None else None

    manifest: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    errors: list[str] = []

    if predictions_dir.is_dir():
        orig_pred = original_dir / 'predictions'
        if orig_pred.exists():
            shutil.rmtree(orig_pred)
        shutil.copytree(predictions_dir, orig_pred)

        err_dir = predictions_dir / 'ERR'
        if err_dir.is_dir():
            errors = sorted(str(p.relative_to(predictions_dir)) for p in err_dir.rglob('*') if p.is_file())

        cif_paths = sorted(
            [p for p in predictions_dir.rglob('*.cif') if p.is_file() and not p.is_symlink()],
            key=lambda p: p.relative_to(predictions_dir).as_posix(),
        )
        for cif_path in cif_paths:
            rel_parts = cif_path.relative_to(predictions_dir).parts
            m_cif = _SAMPLE_CIF_RE.match(cif_path.name)
            if m_cif:
                sample_stem = m_cif.group(1)
                sample_id = int(m_cif.group(2))
            else:
                sample_stem = cif_path.stem
                sample_id = 0

            seed_val: int | None = None
            for part in rel_parts:
                m_seed = _SEED_DIR_RE.match(part)
                if m_seed:
                    seed_val = int(m_seed.group(1))
                    break
            input_name = rel_parts[0] if len(rel_parts) >= 3 else sample_stem
            task_meta = task_metas.get(input_name, {})
            input_index = int(task_meta.get('input_index', 0))
            seed_label = str(seed_val) if seed_val is not None else 'unknown'

            raw_dest_dir = native_raw_dir / _sanitize_token(input_name) / f'seed_{seed_label}'
            raw_dest_dir.mkdir(parents=True, exist_ok=True)
            retained_cif = raw_dest_dir / cif_path.name
            shutil.copy2(cif_path, retained_cif)

            orig_cif = orig_pred / cif_path.relative_to(predictions_dir)
            summary_name = f'{sample_stem}_summary_confidence_sample_{sample_id}.json'
            full_data_name = f'{sample_stem}_full_data_sample_{sample_id}.json'
            confidence_paths: list[str] = []
            summary: dict[str, Any] | None = None
            summary_error: str | None = None

            summary_src = cif_path.with_name(summary_name)
            if summary_src.is_file():
                retained_summary = raw_dest_dir / summary_name
                shutil.copy2(summary_src, retained_summary)
                confidence_paths.append(_rel(retained_summary) or '')
                try:
                    summary = json.loads(retained_summary.read_text(encoding='utf-8'))
                except (OSError, ValueError) as exc:
                    summary_error = str(exc)

            full_src = cif_path.with_name(full_data_name)
            if full_src.is_file():
                retained_full = raw_dest_dir / full_data_name
                shutil.copy2(full_src, retained_full)
                confidence_paths.append(_rel(retained_full) or '')

            design_id = f'{prefix}_opendde_co_input_{input_index}_seed_{seed_label}_sample_{sample_id}'

            raw_conv = inspect_raw_cif_chains(retained_cif)
            polymer_types = raw_conv.get('polymer_types', {})
            has_protein_designed = any(
                polymer_types.get(ch) == 'protein' for ch in raw_conv.get('designed_chains', [])
            ) or raw_conv.get('unk_residue_count', 0) > 0
            has_any_protein = any(pt == 'protein' for pt in polymer_types.values())
            nucleic_only_design = bool(raw_conv.get('designed_chains')) and not has_protein_designed and not has_any_protein

            pdb_path: Path | None = None
            inverse_fold_note: str | None = None
            if emit_poly_gly and not nucleic_only_design:
                pdb_path = raw_pdb_dir / f'{design_id}.pdb'
                conv = convert_unk_cif_to_poly_gly_pdb(retained_cif, pdb_path)
                conv['polymer_types'] = polymer_types
                conv['masked_nucleic_residues'] = raw_conv.get('masked_nucleic_residues', 0)
            else:
                conv = raw_conv
                if nucleic_only_design:
                    inverse_fold_note = (
                        'Nucleic-acid masked backbones are published as native mmCIFs (N/DN); '
                        'protein inverse-folding models do not decode RNA/DNA sequences.'
                    )

            designed_chains = conv.get('designed_chains', [])
            fixed_chains = conv.get('fixed_chains', [])
            if len(designed_chains) > 1:
                masked_seq = ':'.join(
                    conv.get('chain_sequences_masked', {}).get(ch, '') for ch in designed_chains
                ) or task_meta.get('masked_sequence')
                invfold_seq = (
                    ':'.join(conv.get('chain_sequences_inverse_fold', {}).get(ch, '') for ch in designed_chains)
                    if pdb_path is not None
                    else None
                )
            else:
                primary_chain = designed_chains[0] if designed_chains else (conv.get('chains') or [''])[0]
                masked_seq = conv.get('chain_sequences_masked', {}).get(primary_chain) or task_meta.get('masked_sequence')
                invfold_seq = conv.get('chain_sequences_inverse_fold', {}).get(primary_chain) if pdb_path is not None else None

            native_scores = {
                k: (summary.get(k) if isinstance(summary, dict) else None)
                for k in ('plddt', 'ptm', 'iptm', 'gpde', 'ranking_score', 'pb_ranking_score', 'has_clash', 'disorder', 'num_recycles')
            }

            missing = [
                label
                for label, val in (('summary_confidence', summary),)
                if val is None
            ]

            metadata = {
                'design_id': design_id,
                'source': DESIGN_BACKEND,
                'source_model': 'OpenDDE v2 CO',
                'model_version': MODEL_VERSION,
                'v2_only': True,
                'checkpoint_name': DESIGN_CHECKPOINT,
                'checkpoint_filename': DESIGN_CHECKPOINT_FILENAME,
                'weights_license': WEIGHTS_LICENSE,
                'code_license': CODE_LICENSE,
                'generator_family': 'protein_cad_experimental',
                'generator_mode': design_task,
                'designed_sequence': masked_seq,
                'masked_sequence': masked_seq,
                'inverse_fold_sequence': invfold_seq,
                'native_identity': {
                    'input_index': input_index,
                    'input_name': input_name,
                    'seed': seed_val,
                    'sample_id': sample_id,
                },
                'native_summary_confidence': summary,
                'summary_read_error': summary_error,
                'native_structure_path': _rel(retained_cif),
                'original_cif_path': _rel(orig_cif) if orig_cif.is_file() else _rel(retained_cif),
                'original_cif_sha256': conv.get('original_cif_sha256'),
                'inverse_fold_pdb_path': _rel(pdb_path),
                'inverse_fold_pdb_sha256': conv.get('pdb_sha256'),
                'inverse_fold_handoff_ready': bool(conv.get('inverse_fold_handoff_ready')),
                'inverse_fold_note': inverse_fold_note,
                'unk_to_gly_converted_residues': int(conv.get('unk_to_gly_converted_residues', 0)),
                'masked_nucleic_residues': int(conv.get('masked_nucleic_residues', 0)),
                'polymer_types': conv.get('polymer_types', {}),
                'designed_chains': designed_chains,
                'fixed_chains': fixed_chains,
                'binder_chains': designed_chains,
                'target_chains': fixed_chains,
                'designable_positions': conv.get('designable_positions', {}),
                'fixed_positions': conv.get('fixed_positions', {}),
                'motif_mapping': task_meta.get('motif_mapping'),
                'native_confidence_paths': confidence_paths,
                'missing': missing,
                **native_scores,
            }
            meta_path = raw_meta_dir / f'generator_{design_id}.json'
            _write_json(meta_path, metadata)

            manifest.append({
                'design_id': design_id,
                'sequence': masked_seq,
                'masked_sequence': masked_seq,
                'inverse_fold_sequence': invfold_seq,
                'structure_path': _rel(pdb_path or retained_cif),
                'original_cif_path': metadata['original_cif_path'],
                'native_structure_path': metadata['native_structure_path'],
                'inverse_fold_pdb_path': metadata['inverse_fold_pdb_path'],
                'metadata_path': _rel(meta_path),
                'native_identity': metadata['native_identity'],
                'designed_chains': designed_chains,
                'fixed_chains': fixed_chains,
                'binder_chains': designed_chains,
                'target_chains': fixed_chains,
                'polymer_types': metadata['polymer_types'],
                'designable_positions': metadata['designable_positions'],
                'fixed_positions': metadata['fixed_positions'],
                'unk_to_gly_converted_residues': metadata['unk_to_gly_converted_residues'],
                'masked_nucleic_residues': metadata['masked_nucleic_residues'],
                'inverse_fold_handoff_ready': metadata['inverse_fold_handoff_ready'],
                'inverse_fold_note': metadata['inverse_fold_note'],
                'plddt': native_scores['plddt'],
                'ptm': native_scores['ptm'],
                'iptm': native_scores['iptm'],
                'ranking_score': native_scores['ranking_score'],
                'has_clash': native_scores['has_clash'],
                'missing': missing,
            })

    _write_json(output_dir / 'design_manifest.json', manifest)
    publication = {
        'schema': DESIGN_PUBLICATION_SCHEMA,
        'model_id': DESIGN_BACKEND,
        'model_version': MODEL_VERSION,
        'v2_only': True,
        'checkpoint_name': DESIGN_CHECKPOINT,
        'checkpoint_filename': DESIGN_CHECKPOINT_FILENAME,
        'weights_license': WEIGHTS_LICENSE,
        'code_license': CODE_LICENSE,
        'design_task': design_task,
        'dry_run': bool(dry_run),
        'native_returncode': int(native_returncode),
        'execution_failed': int(native_returncode) != 0,
        'native_errors_present': bool(errors),
        'input_job_count': len(request.get('task_metadata', [])),
        'emitted_sample_count': len(manifest),
        'emit_poly_gly_pdb': emit_poly_gly,
        'preserve_original_unk_cif': True,
        'use_template': parse_bool(spec.get('opendde_use_template'), default=False),
        'use_rna_msa': parse_bool(spec.get('opendde_use_rna_msa'), default=False),
        'layernorm_type': str(spec.get('opendde_layernorm_type') or 'torch').strip().lower(),
        'manifest': 'design_manifest.json',
        'original_root': 'original',
        'native_raw_root': 'native_raw',
        'run_manifest': _rel(run_manifest_path) if (run_manifest_path and run_manifest_path.is_file()) else None,
        'errors': errors,
        'diagnostics': diagnostics,
        'published_at': datetime.now(timezone.utc).isoformat(),
    }
    _write_json(output_dir / 'opendde_co_publication.json', publication)
    return manifest, publication


def prepare_request_bundle(args: argparse.Namespace) -> dict[str, Any]:
    '''Compile CLI / Nextflow params into a normalized protein_cad_request.json + OpenDDE input JSON.'''
    input_dir = Path(args.input_dir).resolve()
    input_dir.mkdir(parents=True, exist_ok=True)

    settings_overlay = args.opendde_settings_json if isinstance(args.opendde_settings_json, dict) else {}
    merged: dict[str, Any] = {
        'job_id': args.job_id,
        'job_name': args.job_name,
        'design_task': args.task,
        'target_lengths': args.target_lengths,
        'masked_sequence': args.masked_sequence,
        'masked_chains': args.masked_chains_json,
        'binder_polymer_type': args.binder_polymer_type,
        'binder_count': args.binder_count,
        'motif_structure_path': args.motif_structure_path,
        'motif_model_number': getattr(args, 'motif_model_number', None),
        'motif_contig': args.motif_contig,
        'motif_ranges': args.motif_ranges_json,
        'target_structure_path': args.target_structure_path,
        'target_model_number': getattr(args, 'target_model_number', None),
        'target_chains': args.target_chains,
        'target_sequence': args.target_sequence,
        'target_dna_sequence': args.target_dna_sequence,
        'target_rna_sequence': args.target_rna_sequence,
        'target_ligand_smiles': args.target_ligand_smiles,
        'target_ligand_ccd': args.target_ligand_ccd,
        'target_ligand_sdf': args.target_ligand_sdf,
        'target_ion': args.target_ion,
        'complex_components': args.complex_components_json,
        'covalent_bonds': args.covalent_bonds_json,
        'distance_constraint': args.distance_constraint_json,
        'constraint': args.tfg_constraint_json,
        'opendde_checkpoint': args.checkpoint,
        'opendde_use_msa': parse_bool(args.use_msa, False),
        'opendde_msa_backend': args.msa_backend,
        'opendde_use_template': parse_bool(args.use_template, False),
        'opendde_use_rna_msa': parse_bool(args.use_rna_msa, False),
        'opendde_layernorm_type': args.layernorm_type,
        'opendde_seeds': args.seeds,
        'opendde_n_sample': args.n_sample,
        'opendde_n_step': args.n_step,
        'opendde_n_cycle': args.n_cycle,
        'opendde_dtype': args.dtype,
        'opendde_enable_cache': parse_bool(args.enable_cache, True),
        'opendde_enable_fusion': parse_bool(args.enable_fusion, True),
        'opendde_enable_tf32': parse_bool(args.enable_tf32, True),
        'opendde_deterministic': parse_bool(args.deterministic, False),
        'opendde_kernel_mode': args.kernel_mode,
        'opendde_low_memory': parse_bool(args.low_memory, False),
        'opendde_numeric_mode': args.numeric_mode,
        'opendde_triatt_kernel': args.triatt_kernel,
        'opendde_trimul_kernel': args.trimul_kernel,
        'opendde_use_tfg_guidance': parse_bool(args.use_tfg_guidance, False),
        'opendde_tfg_rigid': args.tfg_rigid or [],
        'opendde_need_atom_confidence': parse_bool(args.need_atom_confidence, True),
        'opendde_cp_size': args.cp_size,
        'opendde_emit_poly_gly_pdb': parse_bool(args.emit_poly_gly_pdb, True),
        'opendde_preserve_original_unk_cif': True,
    }
    alias_map = {
        'opendde_design_task': 'design_task',
        'opendde_target_lengths': 'target_lengths',
        'opendde_masked_sequence': 'masked_sequence',
        'opendde_masked_chains': 'masked_chains',
        'opendde_binder_polymer_type': 'binder_polymer_type',
        'opendde_binder_count': 'binder_count',
        'opendde_motif_structure_path': 'motif_structure_path',
        'opendde_motif_model_number': 'motif_model_number',
        'opendde_motif_contig': 'motif_contig',
        'opendde_motif_ranges': 'motif_ranges',
        'opendde_target_structure_path': 'target_structure_path',
        'opendde_target_model_number': 'target_model_number',
        'opendde_target_chains': 'target_chains',
        'opendde_target_sequence': 'target_sequence',
        'opendde_target_dna_sequence': 'target_dna_sequence',
        'opendde_target_rna_sequence': 'target_rna_sequence',
        'opendde_target_ligand_smiles': 'target_ligand_smiles',
        'opendde_target_ligand_ccd': 'target_ligand_ccd',
        'opendde_target_ligand_sdf': 'target_ligand_sdf',
        'opendde_target_ion': 'target_ion',
    }
    for key, val in settings_overlay.items():
        if val is None:
            continue
        dest = alias_map.get(key, key)
        merged[dest] = val

    if merged.get('motif_structure_path'):
        merged['motif_structure_path'] = _copy_optional_input(str(merged['motif_structure_path']), input_dir)
    if merged.get('target_structure_path'):
        merged['target_structure_path'] = _copy_optional_input(str(merged['target_structure_path']), input_dir)
    if merged.get('target_ligand_sdf'):
        merged['target_ligand_sdf'] = _copy_optional_input(str(merged['target_ligand_sdf']), input_dir)
    if merged.get('complex_components'):
        staged_comps = []
        for comp in merged['complex_components']:
            c = copy.deepcopy(comp)
            if isinstance(c, dict) and c.get('ligand_file'):
                c['ligand_file'] = _copy_optional_input(str(c['ligand_file']), input_dir)
            staged_comps.append(c)
        merged['complex_components'] = staged_comps

    validate_design_checkpoint(merged.get('opendde_checkpoint'))
    merged['opendde_checkpoint'] = DESIGN_CHECKPOINT
    tasks, task_metas = compile_backbone_design_tasks(merged)
    tasks = strip_msa_from_fully_masked_chains(tasks)

    compiled_input = input_dir / 'opendde_co_input.json'
    _write_json(compiled_input, tasks)

    request_doc: dict[str, Any] = {
        'schema_name': 'opendde_backbone_design_request',
        'schema_version': 1,
        'job_id': merged['job_id'],
        'job_name': merged['job_name'],
        'backend': DESIGN_BACKEND,
        'task': merged['design_task'],
        'num_designs': int(args.num_designs),
        'target_lengths': parse_target_lengths(merged.get('target_lengths')),
        'model_version': MODEL_VERSION,
        'v2_only': True,
        'checkpoint_name': DESIGN_CHECKPOINT,
        'checkpoint_filename': DESIGN_CHECKPOINT_FILENAME,
        'weights_license': WEIGHTS_LICENSE,
        'code_license': CODE_LICENSE,
        'compiled_input_json': str(compiled_input),
        'task_metadata': task_metas,
        'opendde_co': merged,
    }
    if args.output:
        _write_json(Path(args.output).resolve(), request_doc)
    return request_doc


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Compile, run, and publish OpenDDE v2-CO masked backbone designs.')
    parser.add_argument('--prepare-only', action='store_true', help='Compile request and masked task JSON without inference')
    parser.add_argument('--publish-only', action='store_true', help='Collect and publish existing OpenDDE predictions directory')
    parser.add_argument('--dry-run', action='store_true', help='Validate, compile masked tasks, and emit run plan without GPU')
    parser.add_argument('--request', type=Path, default=None, help='Path to prepared protein_cad_request.json')
    parser.add_argument('--output', type=Path, default=None, help='Output request JSON path for --prepare-only')
    parser.add_argument('--input-dir', type=Path, default=Path('protein_cad_inputs'))
    parser.add_argument('--output-dir', type=Path, default=Path('.'))
    parser.add_argument('--predictions-root', type=Path, default=None, help='Existing predictions dir for --publish-only')
    parser.add_argument('--weights-dir', type=Path, default=Path('/opendde_weights'))
    parser.add_argument('--work-cache', type=Path, default=None)
    parser.add_argument('--prepared-msa', type=Path, default=None, help='Optional controller-prepared MSA bundle for fixed target chains')
    parser.add_argument('--prepared-msa-sha256', default='')

    parser.add_argument('--job-id', default='unknown')
    parser.add_argument('--job-name', default='opendde_co_design')
    parser.add_argument('--task', default='unconditional')
    parser.add_argument('--num-designs', type=int, default=5)
    parser.add_argument('--target-lengths', default='100')
    parser.add_argument('--masked-sequence', default='')
    parser.add_argument('--masked-chains-json', type=json.loads, default=None)
    parser.add_argument('--binder-polymer-type', default='protein')
    parser.add_argument('--binder-count', type=int, default=1)
    parser.add_argument('--motif-structure-path', default='')
    parser.add_argument('--motif-model-number', type=int, default=None)
    parser.add_argument('--motif-contig', default='')
    parser.add_argument('--motif-ranges-json', type=json.loads, default=None)
    parser.add_argument('--target-structure-path', default='')
    parser.add_argument('--target-model-number', type=int, default=None)
    parser.add_argument('--target-chains', default='')
    parser.add_argument('--target-sequence', default='')
    parser.add_argument('--target-dna-sequence', default='')
    parser.add_argument('--target-rna-sequence', default='')
    parser.add_argument('--target-ligand-smiles', default='')
    parser.add_argument('--target-ligand-ccd', default='')
    parser.add_argument('--target-ligand-sdf', default='')
    parser.add_argument('--target-ion', default='')
    parser.add_argument('--complex-components-json', type=json.loads, default=None)
    parser.add_argument('--covalent-bonds-json', type=json.loads, default=None)
    parser.add_argument('--distance-constraint-json', type=json.loads, default=None)
    parser.add_argument('--tfg-constraint-json', type=json.loads, default=None)
    parser.add_argument('--opendde-settings-json', type=json.loads, default={})

    parser.add_argument('--checkpoint', default=DESIGN_CHECKPOINT)
    parser.add_argument('--use-msa', default='false')
    parser.add_argument('--msa-backend', default='none')
    parser.add_argument('--use-template', default='false')
    parser.add_argument('--use-rna-msa', default='false')
    parser.add_argument('--layernorm-type', default='torch')
    parser.add_argument('--seeds', default='101')
    parser.add_argument('--n-sample', type=int, default=5)
    parser.add_argument('--n-step', type=int, default=200)
    parser.add_argument('--n-cycle', type=int, default=10)
    parser.add_argument('--dtype', default='bf16')
    parser.add_argument('--enable-cache', default='true')
    parser.add_argument('--enable-fusion', default='true')
    parser.add_argument('--enable-tf32', default='true')
    parser.add_argument('--deterministic', default='false')
    parser.add_argument('--kernel-mode', default='auto')
    parser.add_argument('--low-memory', default='false')
    parser.add_argument('--numeric-mode', default='default')
    parser.add_argument('--triatt-kernel', default='auto')
    parser.add_argument('--trimul-kernel', default='auto')
    parser.add_argument('--use-tfg-guidance', default='false')
    parser.add_argument('--tfg-rigid', action='append', default=[])
    parser.add_argument('--need-atom-confidence', default='true')
    parser.add_argument('--cp-size', type=int, default=1)
    parser.add_argument('--emit-poly-gly-pdb', default='true')
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.prepare_only:
        prepare_request_bundle(args)
        return 0

    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    if args.request is not None:
        request_doc = json.loads(Path(args.request).read_text(encoding='utf-8'))
        spec = request_doc.get('opendde_co', request_doc)
        validate_design_checkpoint(spec.get('opendde_checkpoint'))
        compiled_raw = request_doc.get('compiled_input_json')
        compiled_input = Path(compiled_raw) if compiled_raw else (Path(args.input_dir).resolve() / 'opendde_co_input.json')
        if not compiled_input.is_file():
            candidate = Path(args.input_dir).resolve() / compiled_input.name
            if candidate.is_file():
                compiled_input = candidate
            else:
                tasks, task_metas = compile_backbone_design_tasks(spec)
                tasks = strip_msa_from_fully_masked_chains(tasks)
                compiled_input = output_dir / 'opendde_co_input.json'
                _write_json(compiled_input, tasks)
                request_doc['task_metadata'] = task_metas
    else:
        request_doc = prepare_request_bundle(args)
        spec = request_doc['opendde_co']
        compiled_input = Path(request_doc['compiled_input_json'])

    run_manifest_path = output_dir / 'opendde_run_manifest.json'
    predictions_dir = Path(args.predictions_root).resolve() if args.predictions_root else (output_dir / 'predictions')

    if args.publish_only:
        publish_backbone_designs(
            output_dir=output_dir,
            predictions_dir=predictions_dir,
            request=request_doc,
            input_json_path=compiled_input if compiled_input.is_file() else None,
            run_manifest_path=run_manifest_path if run_manifest_path.is_file() else None,
            native_returncode=0,
            dry_run=False,
        )
        return 0

    effective_input = compiled_input
    msa_backend = str(spec.get('opendde_msa_backend') or 'none').strip().lower()
    use_msa = parse_bool(spec.get('opendde_use_msa'), default=False) and msa_backend != 'none'
    use_template = parse_bool(spec.get('opendde_use_template'), default=False)
    use_rna_msa = parse_bool(spec.get('opendde_use_rna_msa'), default=False)
    if use_msa and args.prepared_msa is not None:
        prep_out = output_dir / 'opendde_co_prepared_input.json'
        msa_dir = output_dir / 'msa_prepared'
        msa_cmd = [
            sys.executable,
            str(SCRIPT_DIR / 'prepare_opendde_msa.py'),
            '--prepared-inputs', str(args.prepared_msa),
            '--input_json', str(compiled_input),
            '--output_json', str(prep_out),
            '--out_dir', str(msa_dir),
            '--report_json', str(msa_dir / 'msa_report.json'),
            '--backend', msa_backend,
            '--use-template', 'true' if use_template else 'false',
            '--use-rna-msa', 'true' if use_rna_msa else 'false',
        ]
        if args.prepared_msa_sha256:
            msa_cmd.extend(['--prepared-sha256', args.prepared_msa_sha256])
        subprocess.run(msa_cmd, check=True)
        prepared_tasks = materialize_masked_chain_empty_msas(
            json.loads(prep_out.read_text(encoding='utf-8')),
            msa_dir / 'masked_empty_msa',
        )
        _write_json(prep_out, prepared_tasks)
        effective_input = prep_out
    elif use_msa:
        prep_out = output_dir / 'opendde_co_prepared_input.json'
        raw_tasks = json.loads(compiled_input.read_text(encoding='utf-8'))
        prepared_tasks = materialize_masked_chain_empty_msas(raw_tasks, output_dir / 'msa_prepared' / 'masked_empty_msa')
        if use_template or use_rna_msa:
            import prepare_opendde_msa
            prepare_opendde_msa.materialize_aux_opendde_inputs(
                prepared_tasks,
                output_dir / 'aux_inputs',
                use_template=use_template,
                use_rna_msa=use_rna_msa,
            )
        _write_json(prep_out, prepared_tasks)
        effective_input = prep_out
    elif use_template or use_rna_msa:
        import prepare_opendde_msa
        prep_out = output_dir / 'opendde_co_aux_input.json'
        aux_tasks = json.loads(compiled_input.read_text(encoding='utf-8'))
        prepare_opendde_msa.materialize_aux_opendde_inputs(
            aux_tasks,
            output_dir / 'aux_inputs',
            use_template=use_template,
            use_rna_msa=use_rna_msa,
        )
        _write_json(prep_out, aux_tasks)
        effective_input = prep_out

    work_cache = args.work_cache or (output_dir / '.opendde_cache')
    cli_args = build_inference_cli_args(
        spec,
        input_json=effective_input,
        predictions_dir=predictions_dir,
        manifest_out=run_manifest_path,
        weights_dir=args.weights_dir,
        work_cache=work_cache,
        dry_run=args.dry_run,
    )

    if args.dry_run:
        rc = run_opendde_inference.main(cli_args)
        publish_backbone_designs(
            output_dir=output_dir,
            predictions_dir=predictions_dir,
            request=request_doc,
            input_json_path=effective_input,
            run_manifest_path=run_manifest_path,
            native_returncode=rc,
            dry_run=True,
        )
        return rc

    log_path = output_dir / 'opendde_co.log'
    cmd = [sys.executable, str(SCRIPT_DIR / 'run_opendde_inference.py'), *cli_args]
    with log_path.open('w', encoding='utf-8') as log_handle:
        log_handle.write(f'[OPENDDE-CO] Command: {shlex.join(cmd)}{NL}')
        log_handle.flush()
        proc = subprocess.run(cmd, stdout=log_handle, stderr=subprocess.STDOUT, check=False)

    publish_backbone_designs(
        output_dir=output_dir,
        predictions_dir=predictions_dir,
        request=request_doc,
        input_json_path=effective_input,
        run_manifest_path=run_manifest_path,
        native_returncode=proc.returncode,
        dry_run=False,
    )
    return int(proc.returncode)


if __name__ == '__main__':
    raise SystemExit(main())
