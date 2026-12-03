#!/usr/bin/env python3
"""
prep_boltz_batch.py - Generate Boltz YAML configs for a batch of PDBs

This script takes a list of PDB files (which share the same backbone/CDR structure)
and a SHARED MSA file, then generates individual YAML config files for Boltz to process them.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import warnings
from pathlib import Path
from typing import Sequence

import yaml

from prep_boltz_yaml import extract_chain_groups, generate_yaml_config


def file_to_list(file_string):
    """Parses Nextflow string input (space separated or list) into file list"""
    clean = file_string.strip('[]')
    if ',' in clean:
        parts = clean.split(',')
    else:
        parts = clean.split()
    return [p.strip() for p in parts if p.strip()]


def parse_chain_csv(raw: str | None) -> list[str]:
    return [token.strip() for token in (raw or '').split(',') if token.strip()]


def _load_structure(path: Path, structure_id: str = 'structure'):
    from Bio.PDB import MMCIFParser, PDBParser

    if path.suffix.lower() in {'.cif', '.mmcif'}:
        return MMCIFParser(QUIET=True).get_structure(structure_id, str(path))
    return PDBParser(QUIET=True).get_structure(structure_id, str(path))


def _select_single_model(structure, model_number: int | None):
    if model_number is None:
        return next(structure.get_models())
    for model in structure:
        if getattr(model, 'serial_num', None) == model_number:
            return model
    for model in structure:
        if model.id == model_number or model.id == (model_number - 1):
            return model
    raise ValueError(f'Requested target model {model_number} not found')


def extract_structure_residue_positions(
    structure_path: Path,
    *,
    chain_filter: set[str] | None = None,
    model_number: int | None = None,
) -> dict[tuple[str, int, str], int]:
    """Map (chain_id, author_resnum, insertion_code) -> 1-based Boltz polymer ordinal."""
    from Bio.Data.PDBData import protein_letters_3to1_extended

    structure = _load_structure(structure_path, 'source_structure')
    model = _select_single_model(structure, model_number)
    positions: dict[tuple[str, int, str], int] = {}
    for chain in model:
        chain_id = str(chain.id).strip() or '_'
        if chain_filter and chain_id not in chain_filter:
            continue
        residues = [r for r in chain if r.resname.strip() not in {'HOH', 'WAT'}]
        if not residues:
            continue
        names = [r.resname.strip() for r in residues]
        if all(n in {'DA', 'DC', 'DG', 'DT', 'DI', 'DN'} for n in names) or all(
            n in {'A', 'C', 'G', 'U', 'I', 'N'} for n in names
        ):
            polymer_residues = residues
        else:
            polymer_residues = [
                r
                for r in residues
                if 'CA' in r and ('N' in r or r.resname.strip() in protein_letters_3to1_extended)
            ]
        for ordinal, residue in enumerate(polymer_residues, start=1):
            resnum = int(residue.id[1])
            icode = str(residue.id[2]).strip()
            positions[(chain_id, resnum, icode)] = ordinal
    return positions


def build_chain_alias_map(
    source_target_chains: Sequence[str],
    target_chains: Sequence[str],
    *,
    available_source_chains: Sequence[str] = (),
) -> dict[str, str]:
    src = [c for c in source_target_chains if c]
    dst = [c for c in target_chains if c]
    if src and dst and len(src) == len(dst):
        return dict(zip(src, dst))
    if not src and len(dst) == 1:
        unique_src = list(dict.fromkeys(c for c in available_source_chains if c))
        if len(unique_src) == 1 and unique_src[0] != dst[0]:
            return {unique_src[0]: dst[0]}
    return {}


def resolve_boltz_epitope_contacts(
    raw_epitope_residues: str | None,
    *,
    residue_positions: dict[tuple[str, int, str], int],
    chain_aliases: dict[str, str],
    yaml_chain_lengths: dict[str, int],
    target_chains: set[str] | None = None,
    binder_chains: set[str] | None = None,
) -> list[list[object]]:
    """Resolve compact and colon author selectors to validated Boltz [chain, ordinal] contacts."""
    if not (raw_epitope_residues or '').strip():
        return []

    binder_set = set(binder_chains or ())
    allowed_target_chains = {c for c in (target_chains or ()) if c in yaml_chain_lengths and c not in binder_set}
    reverse_aliases: dict[str, list[str]] = {}
    for src_chain, dst_chain in chain_aliases.items():
        reverse_aliases.setdefault(dst_chain, []).append(src_chain)

    max_pos_by_chain: dict[str, int] = {}
    for (chain_id, _resnum, _icode), ordinal in residue_positions.items():
        if ordinal > max_pos_by_chain.get(chain_id, 0):
            max_pos_by_chain[chain_id] = ordinal

    contacts: list[list[object]] = []
    seen: set[tuple[str, int]] = set()

    for raw_token in (raw_epitope_residues or '').split(','):
        token = raw_token.strip()
        if not token:
            continue

        resolved_chain: str | None = None
        resolved_pos: int | None = None

        colon_match = re.fullmatch(r'([^:\s]+)\s*:\s*(-?\d+)([A-Za-z]?)', token)
        if colon_match:
            chain_tok = colon_match.group(1)
            resnum = int(colon_match.group(2))
            icode = colon_match.group(3)
            if (chain_tok, resnum, icode) in residue_positions:
                resolved_chain = chain_aliases.get(chain_tok, chain_tok)
                resolved_pos = residue_positions[(chain_tok, resnum, icode)]
            else:
                rev_matches = [
                    (chain_tok, residue_positions[(src_c, resnum, icode)])
                    for src_c in reverse_aliases.get(chain_tok, ())
                    if (src_c, resnum, icode) in residue_positions
                ]
                if len(rev_matches) == 1:
                    resolved_chain, resolved_pos = rev_matches[0]
                elif not icode and resnum >= 1:
                    if chain_tok in max_pos_by_chain:
                        if resnum <= max_pos_by_chain[chain_tok]:
                            resolved_chain = chain_aliases.get(chain_tok, chain_tok)
                            resolved_pos = resnum
                    elif chain_tok in reverse_aliases:
                        rev_max = max((max_pos_by_chain.get(src_c, 0) for src_c in reverse_aliases[chain_tok]), default=0)
                        if resnum <= rev_max:
                            resolved_chain = chain_tok
                            resolved_pos = resnum
                    elif not residue_positions:
                        resolved_chain = chain_aliases.get(chain_tok, chain_tok)
                        resolved_pos = resnum
        else:
            matches = [
                (chain_aliases.get(chain_id, chain_id), ordinal)
                for (chain_id, num, ins), ordinal in residue_positions.items()
                if token == f'{chain_id}{num}{ins}'
            ]
            if not matches:
                matches = [
                    (chain_aliases[chain_id], ordinal)
                    for (chain_id, num, ins), ordinal in residue_positions.items()
                    if chain_id in chain_aliases and token == f'{chain_aliases[chain_id]}{num}{ins}'
                ]
            if len(matches) == 1:
                resolved_chain, resolved_pos = matches[0]
            elif not residue_positions:
                compact_match = re.fullmatch(r'([A-Za-z]+)(-?\d+)([A-Za-z]?)', token)
                if compact_match and not compact_match.group(3) and int(compact_match.group(2)) >= 1:
                    chain_tok = compact_match.group(1)
                    resolved_chain = chain_aliases.get(chain_tok, chain_tok)
                    resolved_pos = int(compact_match.group(2))

        if resolved_chain is None or resolved_pos is None:
            warnings.warn(f'Boltz epitope {token!r} has no unique mapped residue')
            continue
        if resolved_chain not in yaml_chain_lengths:
            continue
        if resolved_chain in binder_set:
            continue
        if allowed_target_chains and resolved_chain not in allowed_target_chains:
            continue
        if resolved_pos < 1 or resolved_pos > yaml_chain_lengths[resolved_chain]:
            continue

        key = (resolved_chain, int(resolved_pos))
        if key in seen:
            continue
        seen.add(key)
        contacts.append([resolved_chain, int(resolved_pos)])

    return contacts


def main():
    parser = argparse.ArgumentParser(description='Prepare Boltz batch YAMLs')
    parser.add_argument('--pdb_files', required=True, nargs='+', help='List of PDB files (space or comma separated)')
    parser.add_argument('--msa_path', required=True, help='Path to shared MSA file')
    parser.add_argument('--out_dir', required=True, help='Output directory for YAMLs')
    parser.add_argument('--anchor_target', action='store_true', help='Attach structural templates to target chains')
    parser.add_argument('--target_chains', default='', help='Comma-separated target chain IDs in the predicted YAML')
    parser.add_argument('--source_target_chains', default='', help='Optional comma-separated source target chain IDs in --target_pdb')
    parser.add_argument('--target_pdb', default='', help='Optional source target PDB/mmCIF for author residue mapping')
    parser.add_argument('--target_model_number', type=int, default=None, help='Optional MODEL number to read from --target_pdb')
    parser.add_argument('--binder_chains', default='', help='Comma-separated binder chain IDs that should receive the shared MSA')
    parser.add_argument('--template_manifest', default='', help='JSON manifest produced by extract_target_templates.py')
    parser.add_argument('--template_threshold', type=float, default=2.0, help='Template threshold in angstrom for force=true templates')
    parser.add_argument('--epitope_residues', default='', help='Comma-separated epitope residues like X42A, X:42A, A:-5, AA:102A')
    parser.add_argument('--pocket_max_distance', type=float, default=8.0, help='Pocket/contact guidance cutoff in angstrom')
    parser.add_argument('--pocket_force', action='store_true', help='Set force=true on emitted pocket constraints')

    args = parser.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)

    raw_input = args.pdb_files
    if len(raw_input) == 1:
        pdb_files = file_to_list(raw_input[0])
    else:
        pdb_files = raw_input
    msa_abs_path = os.path.abspath(args.msa_path)
    use_shared_msa = 'NO_MSA' not in msa_abs_path
    target_chain_list = parse_chain_csv(args.target_chains)
    target_chains = set(target_chain_list)
    source_target_chain_list = parse_chain_csv(args.source_target_chains)
    binder_chains = parse_chain_csv(args.binder_chains)

    external_target_pdb = Path(args.target_pdb).expanduser().resolve() if (args.target_pdb or '').strip() else None
    external_residue_positions: dict[tuple[str, int, str], int] | None = None
    if external_target_pdb is not None and external_target_pdb.exists():
        external_residue_positions = extract_structure_residue_positions(
            external_target_pdb,
            chain_filter=set(source_target_chain_list) or None,
            model_number=args.target_model_number,
        )

    template_manifest = {}
    if args.anchor_target:
        if not target_chains:
            raise ValueError('--anchor_target requires --target_chains')
        if not args.template_manifest:
            raise ValueError('--anchor_target requires --template_manifest')
        with open(args.template_manifest, 'r', encoding='utf-8') as handle:
            template_manifest = json.load(handle)

    print(f'Generating YAMLs for {len(pdb_files)} PDBs using shared MSA: {args.msa_path}')

    for pdb_file_str in pdb_files:
        pdb_path = Path(pdb_file_str)
        if not pdb_path.exists():
            print(f'Warning: PDB file not found: {pdb_path}')
            continue

        name = pdb_path.stem

        yaml_data = generate_yaml_config(extract_chain_groups(pdb_path))
        entries = yaml_data['sequences']
        yaml_data['sequences'] = []
        chains = {entry['protein']['id'][0]: entry['protein']['sequence'] for entry in entries if 'protein' in entry}
        yaml_chain_lengths: dict[str, int] = {}
        for entry in entries:
            for kind in ('protein', 'dna', 'rna'):
                if kind in entry:
                    seq_len = len(entry[kind].get('sequence', ''))
                    for cid in entry[kind].get('id', []):
                        yaml_chain_lengths[str(cid)] = seq_len

        template_info = template_manifest.get(name) if args.anchor_target else None
        if args.anchor_target and not isinstance(template_info, dict):
            raise ValueError(f'Missing target template manifest entry for {name}')

        shared_msa_bound = False
        present_binder_chains = [cid for cid in binder_chains if cid in yaml_chain_lengths]
        if present_binder_chains:
            shared_msa_chain_ids = set(present_binder_chains)
        elif binder_chains:
            shared_msa_chain_ids = set(binder_chains)
        else:
            shared_msa_chain_ids = {next(iter(chains.keys()))} if chains else set()

        for entry in entries:
            if 'protein' not in entry:
                yaml_data['sequences'].append(entry)
                continue
            chain_id = entry['protein']['id'][0]
            if use_shared_msa:
                entry['protein'].pop('msa', None)
            if use_shared_msa and chain_id in shared_msa_chain_ids:
                entry['protein']['msa'] = msa_abs_path
                shared_msa_bound = True
            elif not use_shared_msa:
                # Be explicit about single-sequence mode so Boltz does not try
                # to auto-generate MSAs for only a subset of chains.
                entry['protein']['msa'] = 'empty'
            elif chain_id in target_chains:
                entry['protein']['msa'] = 'empty'

            if args.anchor_target and chain_id in target_chains:
                template_path = os.path.abspath(str(template_info.get('cif', '')))
                if not template_path:
                    raise ValueError(f'Template path missing for anchored target chain {chain_id} in {name}')
                yaml_data.setdefault('templates', []).append({
                    'cif': template_path,
                    'chain_id': chain_id,
                    'template_id': chain_id,
                    'force': True,
                    'threshold': args.template_threshold,
                })

            yaml_data['sequences'].append(entry)

        if not shared_msa_bound and use_shared_msa:
            protein = next((e['protein'] for e in yaml_data['sequences'] if 'protein' in e), None)
            if protein is not None:
                protein['msa'] = msa_abs_path

        if (args.epitope_residues or '').strip():
            if external_residue_positions is not None:
                residue_positions = external_residue_positions
                source_chain_order = list(dict.fromkeys(cid for cid, _n, _i in residue_positions))
            else:
                residue_positions = extract_structure_residue_positions(pdb_path, model_number=1)
                source_chain_order = list(dict.fromkeys(cid for cid, _n, _i in residue_positions))
            chain_aliases = build_chain_alias_map(
                source_target_chain_list,
                target_chain_list,
                available_source_chains=source_chain_order if external_residue_positions is not None else (),
            )
            effective_binder_chains = present_binder_chains or [
                cid for cid in sorted(shared_msa_chain_ids) if cid in yaml_chain_lengths
            ]
            if not effective_binder_chains:
                effective_binder_chains = [cid for cid in chains if cid not in target_chains]
            epitope_contacts = resolve_boltz_epitope_contacts(
                args.epitope_residues,
                residue_positions=residue_positions,
                chain_aliases=chain_aliases,
                yaml_chain_lengths=yaml_chain_lengths,
                target_chains=target_chains,
                binder_chains=set(effective_binder_chains),
            )
            if epitope_contacts and effective_binder_chains:
                binder_chain = effective_binder_chains[0]
                yaml_data.setdefault('constraints', []).append({
                    'pocket': {
                        'binder': binder_chain,
                        'contacts': epitope_contacts,
                        'max_distance': float(args.pocket_max_distance),
                        'force': bool(args.pocket_force),
                    }
                })

        out_yaml = Path(args.out_dir) / f'{name}.yaml'
        with open(out_yaml, 'w', encoding='utf-8') as f:
            yaml.safe_dump(yaml_data, f, sort_keys=False)

    print('Done generating YAMLs')


if __name__ == '__main__':
    main()
