#!/usr/bin/env python3
"""
Extract one or more chains from a multi-chain PDB or mmCIF structure file.

This utility is used to filter target structure files before sending to design pipelines.
When a user selects a specific chain (e.g., Chain I from 7TLY), only that chain
should be passed to RFantibody, BoltzGen, and other target-based design workflows.

Usage:
    python extract_chain.py input.pdb output.pdb --chain I
    python extract_chain.py input.cif output.cif --chain A1 --model-number 2
    python extract_chain.py input.pdb output.pdb --chains A,B  # Multiple chains
"""

import argparse
import sys
from pathlib import Path


MMCIF_SUFFIXES = {'.cif', '.mmcif'}
PDB_SUFFIXES = {'.pdb', '.ent'}


def _is_mmcif_file(path: Path) -> bool:
    suffix = path.suffix.lower()
    if suffix in MMCIF_SUFFIXES:
        return True
    if suffix in PDB_SUFFIXES:
        return False
    with path.open('r', encoding='utf-8', errors='replace') as handle:
        for raw_line in handle:
            stripped = raw_line.strip()
            if not stripped or stripped.startswith('#'):
                continue
            lowered = stripped.lower()
            if lowered.startswith('data_') or lowered.startswith('_atom_site.'):
                return True
            return False
    return False


def _normalize_requested_chains(chains: list[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in chains:
        token = str(raw).strip()
        if not token:
            continue
        if token not in seen:
            seen.add(token)
            normalized.append(token)
    if not normalized:
        raise ValueError('At least one chain ID must be specified')
    return normalized


def _extract_chains_mmcif(
    input_path: Path,
    output_path: Path,
    requested_chains: list[str],
    *,
    renumber: bool = False,
    new_chain_id: str | None = None,
    model_number: int | None = None,
) -> dict:
    import gemmi

    try:
        doc = gemmi.cif.read_file(str(input_path))
        block = doc.sole_block()
        structure = gemmi.make_structure_from_block(block)
    except Exception as exc:
        raise ValueError(f'Failed to parse mmCIF {input_path}: {exc}') from exc

    if len(structure) == 0:
        raise ValueError(f'No coordinate models found in {input_path}')

    if model_number is not None:
        selected_model = None
        for candidate in structure:
            if candidate.num == model_number:
                selected_model = candidate
                break
        if selected_model is None:
            raise ValueError(f'Requested model {model_number} not found in {input_path}')
    else:
        selected_model = structure[0]

    chains_set = set(requested_chains)
    matched_chains: list[gemmi.Chain] = []
    found_chains: set[str] = set()
    for src_chain in selected_model:
        if src_chain.name in chains_set:
            has_atoms = any(len(res) > 0 for res in src_chain)
            if has_atoms:
                matched_chains.append(src_chain)
                found_chains.add(src_chain.name)

    missing_chains = [c for c in requested_chains if c not in found_chains]
    if missing_chains:
        raise ValueError(
            f'Requested chain(s) {missing_chains} not found in {input_path}'
            + (f' (model {model_number})' if model_number is not None else '')
        )

    out_struct = gemmi.Structure()
    out_struct.name = structure.name or input_path.stem
    out_struct.cell = structure.cell
    out_struct.spacegroup_hm = structure.spacegroup_hm

    # Always emit a canonical single-MODEL structure (model_num = 1)
    out_model = gemmi.Model(1)
    atom_count = 0
    unique_residues = 0
    current_new_resnum = 0
    rename_target = new_chain_id.strip() if isinstance(new_chain_id, str) and new_chain_id.strip() else None

    if rename_target is not None:
        merged_chain = gemmi.Chain(rename_target)
        polymer_residues: list[gemmi.Residue] = []
        other_residues: list[gemmi.Residue] = []
        for src_chain in matched_chains:
            for src_res in src_chain:
                if len(src_res) == 0:
                    continue
                cloned = src_res.clone()
                cloned.subchain = ''
                if len(matched_chains) > 1 and cloned.het_flag != 'A':
                    other_residues.append(cloned)
                else:
                    polymer_residues.append(cloned)
        ordered_residues = [*polymer_residues, *other_residues]
        poly_label_seq = 0
        for res in ordered_residues:
            unique_residues += 1
            atom_count += len(res)
            if renumber:
                current_new_resnum += 1
                res.seqid = gemmi.SeqId(current_new_resnum, ' ')
                if res.het_flag == 'A':
                    poly_label_seq += 1
                    res.label_seq = poly_label_seq
                else:
                    res.label_seq = None
            merged_chain.add_residue(res)
        out_model.add_chain(merged_chain)
    else:
        out_chains: dict[str, gemmi.Chain] = {}
        poly_label_seqs: dict[str, int] = {}
        for src_chain in matched_chains:
            out_chain = out_chains.get(src_chain.name)
            if out_chain is None:
                out_chain = gemmi.Chain(src_chain.name)
                out_chains[src_chain.name] = out_chain
                poly_label_seqs[src_chain.name] = 0
            for src_res in src_chain:
                if len(src_res) == 0:
                    continue
                res = src_res.clone()
                unique_residues += 1
                atom_count += len(res)
                if renumber:
                    current_new_resnum += 1
                    res.seqid = gemmi.SeqId(current_new_resnum, ' ')
                    if res.het_flag == 'A':
                        poly_label_seqs[src_chain.name] += 1
                        res.label_seq = poly_label_seqs[src_chain.name]
                    else:
                        res.label_seq = None
                out_chain.add_residue(res)
        for out_chain in out_chains.values():
            if len(out_chain) > 0:
                out_model.add_chain(out_chain)

    if atom_count == 0 or len(out_model) == 0:
        raise ValueError(f'No coordinate atoms remained after extracting chain(s) {requested_chains} from {input_path}')

    out_struct.add_model(out_model)
    out_struct.setup_entities()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.suffix.lower() in PDB_SUFFIXES:
        content = out_struct.make_pdb_string()
    else:
        content = out_struct.make_mmcif_document().as_string()
    if not content.strip():
        raise ValueError(f'Refused to write empty extracted structure for {input_path}')
    output_path.write_text(content, encoding='utf-8')

    return {
        'input_file': str(input_path),
        'output_file': str(output_path),
        'chains_extracted': [c for c in requested_chains if c in found_chains],
        'atom_count': atom_count,
        'residue_count': unique_residues,
        'renumbered': renumber,
        'chain_renamed_to': rename_target,
        'model_number': model_number,
    }


def extract_chains(input_pdb: str, output_pdb: str, chains: list[str],
                   renumber: bool = False, new_chain_id: str = None,
                   model_number: int | None = None) -> dict:
    """
    Extract specified chain(s) from a PDB or mmCIF file.

    Args:
        input_pdb: Path to input PDB or mmCIF file
        output_pdb: Path to output PDB or mmCIF file
        chains: List of exact case-sensitive chain IDs to extract (e.g., ['I'] or ['A', 'a'])
        renumber: If True, renumber residues starting from 1
        new_chain_id: If set, rename all extracted chains to this ID
        model_number: Optional specific MODEL number to extract

    Returns:
        dict with extraction statistics
    """
    input_path = Path(input_pdb)
    output_path = Path(output_pdb)
    requested_chains = _normalize_requested_chains(chains)

    if _is_mmcif_file(input_path):
        return _extract_chains_mmcif(
            input_path,
            output_path,
            requested_chains,
            renumber=renumber,
            new_chain_id=new_chain_id,
            model_number=model_number,
        )

    chains_set = set(requested_chains)

    extracted_lines = []
    atom_count = 0
    found_chains: set[str] = set()
    residue_numbers = {}  # For tracking/renumbering: (chain, orig_resnum, icode) -> new_resnum
    current_new_resnum = 0
    last_res_key = None
    last_atom_kept = False
    inside_model = False
    saw_model_records = False
    keep_current_model = model_number is None
    selected_model_found = model_number is None

    with input_path.open('r', encoding='utf-8') as f:
        for line in f:
            record_type = line[:6].strip()

            if record_type == 'MODEL':
                saw_model_records = True
                inside_model = True
                try:
                    current_model_number = int(line[10:].strip())
                except ValueError:
                    current_model_number = None
                keep_current_model = model_number is None or current_model_number == model_number
                if keep_current_model:
                    selected_model_found = True
                continue

            if record_type == 'ENDMDL':
                inside_model = False
                if model_number is not None and keep_current_model:
                    break
                keep_current_model = model_number is None
                continue

            if inside_model and not keep_current_model:
                continue

            # Keep REMARK, CRYST1, etc. header lines
            if record_type in ['REMARK', 'HEADER', 'TITLE', 'COMPND', 'SOURCE',
                               'KEYWDS', 'EXPDTA', 'AUTHOR', 'CRYST1', 'ORIGX1',
                               'ORIGX2', 'ORIGX3', 'SCALE1', 'SCALE2', 'SCALE3']:
                extracted_lines.append(line)
                continue

            # Process ATOM/HETATM lines
            if record_type in ['ATOM', 'HETATM']:
                chain_id = line[21] if len(line) > 21 else ''

                if chain_id in chains_set:
                    last_atom_kept = True
                    atom_count += 1
                    found_chains.add(chain_id)

                    try:
                        orig_resnum = int(line[22:26])
                    except ValueError:
                        orig_resnum = 0
                    icode = line[26:27] if len(line) > 26 else ' '
                    res_key = (chain_id, orig_resnum, icode)
                    if res_key not in residue_numbers:
                        if res_key != last_res_key:
                            current_new_resnum += 1
                        residue_numbers[res_key] = current_new_resnum
                        last_res_key = res_key

                    if renumber:
                        new_resnum = residue_numbers[res_key]
                        if len(line) > 26:
                            line = line[:22] + f'{new_resnum:4d} ' + line[27:]
                        else:
                            line = line[:22] + f'{new_resnum:4d}' + line[26:]

                    if new_chain_id:
                        line = line[:21] + new_chain_id[0] + line[22:]

                    extracted_lines.append(line)
                else:
                    last_atom_kept = False

            # Keep TER records for extracted chains
            elif record_type == 'TER':
                if len(line) > 21 and line[21].strip():
                    chain_id = line[21]
                    if chain_id in chains_set:
                        if new_chain_id:
                            line = line[:21] + new_chain_id[0] + line[22:]
                        extracted_lines.append(line)
                elif last_atom_kept:
                    # TER without chain info - keep if last atom was from our chain
                    extracted_lines.append(line)
                last_atom_kept = False

    if model_number is not None:
        if saw_model_records and not selected_model_found:
            raise ValueError(f'Requested model {model_number} not found in {input_pdb}')
        if not saw_model_records and model_number != 1:
            raise ValueError(f'Requested model {model_number} not found in {input_pdb}')

    missing_chains = [c for c in requested_chains if c not in found_chains]
    if missing_chains or atom_count == 0:
        raise ValueError(
            f'Requested chain(s) {missing_chains or requested_chains} not found in {input_pdb}'
            + (f' (model {model_number})' if model_number is not None else '')
        )

    # Add END record
    if extracted_lines and not extracted_lines[-1].startswith('END'):
        extracted_lines.append('END\n')

    # Write output
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open('w', encoding='utf-8') as f:
        f.writelines(extracted_lines)

    unique_residues = len(set(residue_numbers.values())) if residue_numbers else 0

    return {
        'input_file': str(input_pdb),
        'output_file': str(output_pdb),
        'chains_extracted': [c for c in requested_chains if c in found_chains],
        'atom_count': atom_count,
        'residue_count': unique_residues or 'unknown',
        'renumbered': renumber,
        'chain_renamed_to': new_chain_id,
        'model_number': model_number,
    }


def main():
    parser = argparse.ArgumentParser(
        description='Extract chain(s) from a PDB or mmCIF file'
    )
    parser.add_argument('input_pdb', help='Input PDB or mmCIF file')
    parser.add_argument('output_pdb', help='Output PDB or mmCIF file')
    parser.add_argument('--chain', '-c',
                        help='Single chain ID to extract (e.g., I)')
    parser.add_argument('--chains',
                        help='Comma-separated chain IDs (e.g., A,B)')
    parser.add_argument('--renumber', '-r', action='store_true',
                        help='Renumber residues starting from 1')
    parser.add_argument('--rename-chain', dest='new_chain_id',
                        help='Rename extracted chain(s) to this ID (e.g., T for target)')
    parser.add_argument('--model-number', type=int,
                        help='Specific MODEL number to extract before chain filtering')

    args = parser.parse_args()

    # Determine chains to extract
    if args.chain:
        chains = [args.chain]
    elif args.chains:
        chains = [c.strip() for c in args.chains.split(',')]
    else:
        print('Error: Must specify --chain or --chains', file=sys.stderr)
        sys.exit(1)

    if not Path(args.input_pdb).exists():
        print(f'Error: Input file not found: {args.input_pdb}', file=sys.stderr)
        sys.exit(1)

    result = extract_chains(
        args.input_pdb,
        args.output_pdb,
        chains,
        renumber=args.renumber,
        new_chain_id=args.new_chain_id,
        model_number=args.model_number
    )

    print(f"Extracted {result['atom_count']} atoms from chain(s) {result['chains_extracted']}")
    print(f"Output: {result['output_file']}")

    if result['renumbered']:
        print(f"  Residues renumbered (1-{result['residue_count']})")
    if result['chain_renamed_to']:
        print(f"  Chain renamed to: {result['chain_renamed_to']}")


if __name__ == '__main__':
    main()
