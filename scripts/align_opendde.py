#!/usr/bin/env python3
"""Align OpenDDE v2 structure predictions to source design structures.

Consumes OpenDDE v2 summary_confidence JSON + CIF + full_data JSON outputs,
writes aligned PDB files, copied CIFs, aligned_error full_data sidecars for
ipSAE, and augmented confidence JSONs carrying OpenDDE v2 provenance and
model-native per-candidate CA RMSD fields.

Strictly v2-only: rejects opendde_v1 everywhere.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import re
import shutil
import sys
from collections import Counter
from multiprocessing import Pool
from pathlib import Path
from typing import Iterable

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from Bio.PDB import MMCIFParser, PDBIO, PDBParser, Superimposer

from opendde_chemistry import MODEL_VERSION, WEIGHTS_LICENSE, validate_checkpoint_name
from scientific_alignment_identity import apply_explicit_residue_identities, validate_residue_identities_schema, validate_scientific_revision, validate_scientific_roles

ALIGNED_ERROR_FORMAT = 'opendde_full_json'
ALIGNED_ERROR_MATRIX_KEY = 'token_pair_pae'
_SEED_DIR_RE = re.compile(r'^seed_([A-Za-z0-9._-]+)$')


def setup_logging() -> logging.Logger:
    log = logging.getLogger(__name__)
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(levelname)s - %(message)s',
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    return log


logger = setup_logging()


def copy_optional_file(src: Path, dst: Path) -> bool:
    if not src.exists():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return True


def load_chain_roles(path: Path | None, *, strict: bool = False) -> dict[str, dict[str, list[str]]]:
    if path is None:
        return {}
    payload = json.loads(path.read_text(encoding='utf-8'))
    entries = payload.get('entries', []) if isinstance(payload, dict) else []
    if strict:
        if not isinstance(entries, list) or not entries:
            raise ValueError('Missing producer chain role entries')
        validated: dict[str, dict[str, list[str]]] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError('Invalid producer chain role entry')
            name = entry.get('name')
            binder = entry.get('binder_chain_ids')
            target = entry.get('target_chain_ids')
            if not isinstance(name, str) or not name or name in validated:
                raise ValueError('Missing or duplicate producer chain role identity')
            if not isinstance(binder, list) or not isinstance(target, list) or not binder or not target:
                raise ValueError(f'Missing producer binder/target roles for {name}')
            roles = binder + target
            if any(not isinstance(c, str) or not c or c != c.strip() or ',' in c for c in roles) or len(set(roles)) != len(roles):
                raise ValueError(f'Ambiguous or overlapping producer roles for {name}')
            entry_payload = {'binder_chain_ids': binder, 'target_chain_ids': target}
            if entry.get('residue_identities') is not None:
                validate_residue_identities_schema(entry['residue_identities'])
                entry_payload['residue_identities'] = entry['residue_identities']
            validated[name] = entry_payload
        return validated
    chain_roles: dict[str, dict[str, list[str]]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get('name') or '').strip()
        if not name:
            continue
        chain_roles[name] = {
            'binder_chain_ids': [str(cid).strip() for cid in entry.get('binder_chain_ids', []) if str(cid).strip()],
            'target_chain_ids': [str(cid).strip() for cid in entry.get('target_chain_ids', []) if str(cid).strip()],
            **({'residue_identities': entry['residue_identities']} if isinstance(entry.get('residue_identities'), dict) else {}),
        }
    return chain_roles


def _normalize_conditioning(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def load_validation_conditioning(path: Path | None) -> tuple[str | None, dict[str, str]]:
    if path is None:
        return None, {}
    payload = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(payload, dict):
        return None, {}
    top_level = _normalize_conditioning(payload.get('validation_conditioning'))
    per_entry: dict[str, str] = {}
    entries = payload.get('entries', [])
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get('name') or '').strip()
            if not name:
                continue
            entry_conditioning = _normalize_conditioning(entry.get('validation_conditioning'))
            if entry_conditioning is not None:
                per_entry[name] = entry_conditioning
    return top_level, per_entry


def get_chain_ids(structure) -> list[str]:
    chain_ids: list[str] = []
    seen: set[str] = set()
    for model in structure:
        for chain in model:
            if chain.id in seen:
                continue
            seen.add(chain.id)
            chain_ids.append(chain.id)
    return chain_ids


def remap_mobile_chain_ids_by_order(ref_structure, mobile_structure) -> bool:
    ref_ids = get_chain_ids(ref_structure)
    mobile_ids = get_chain_ids(mobile_structure)
    if len(ref_ids) != len(mobile_ids):
        return False
    for model in mobile_structure:
        chains = list(model)
        if len(chains) != len(ref_ids):
            return False
        new_ids: list[str] = []
        for chain in chains:
            try:
                idx = mobile_ids.index(chain.id)
            except ValueError:
                return False
            new_ids.append(ref_ids[idx])
        for chain in chains:
            model.detach_child(chain.id)
        for chain, new_id in zip(chains, new_ids):
            chain.id = new_id
            model.add(chain)
    return True


def get_ca_atoms_by_key(structure, chains: Iterable[str] | None = None):
    allowed = set(chains) if chains is not None else None
    ca_atoms = {}
    for model in structure:
        for chain in model:
            if allowed is not None and chain.id not in allowed:
                continue
            for residue in chain:
                if 'CA' not in residue:
                    continue
                _, resseq, icode = residue.id
                key = (chain.id, int(resseq), str(icode).strip())
                ca_atoms[key] = residue['CA']
    return ca_atoms


def get_ca_atoms_by_chain_order(structure, chains: Iterable[str] | None = None):
    allowed = set(chains) if chains is not None else None
    ca_atoms = {}
    for model in structure:
        for chain in model:
            if allowed is not None and chain.id not in allowed:
                continue
            ordered = [residue['CA'] for residue in chain if 'CA' in residue]
            if ordered:
                ca_atoms[chain.id] = ordered
    return ca_atoms


def renumber_mobile_residues_by_order(ref_structure, mobile_structure, chains: Iterable[str] | None = None) -> bool:
    allowed = set(chains) if chains is not None else None
    changed = False
    ref_by_chain = {}
    mobile_by_chain = {}
    for model in ref_structure:
        for chain in model:
            if allowed is not None and chain.id not in allowed:
                continue
            residues = [res for res in chain if 'CA' in res]
            if residues:
                ref_by_chain[chain.id] = residues
    for model in mobile_structure:
        for chain in model:
            if allowed is not None and chain.id not in allowed:
                continue
            residues = [res for res in chain if 'CA' in res]
            if residues:
                mobile_by_chain[chain.id] = residues
    for chain_id in sorted(set(ref_by_chain) & set(mobile_by_chain)):
        ref_residues = ref_by_chain[chain_id]
        mobile_residues = mobile_by_chain[chain_id]
        if len(ref_residues) != len(mobile_residues):
            continue
        for ref_res, mob_res in zip(ref_residues, mobile_residues):
            if mob_res.id != ref_res.id:
                mob_res.id = ref_res.id
                changed = True
    return changed


def get_matched_ca_atoms(ref_structure, mobile_structure, chains: list[str] | None = None, *, contract_revision=None):
    validate_scientific_revision(contract_revision)
    ref_map = get_ca_atoms_by_key(ref_structure, chains=chains)
    mobile_map = get_ca_atoms_by_key(mobile_structure, chains=chains)
    common_keys = sorted(set(ref_map.keys()) & set(mobile_map.keys()), key=lambda k: (k[0], k[1], k[2]))

    if len(common_keys) < 3 and contract_revision == 1:
        raise ValueError('Insufficient exact residue identities; sequential fallback prohibited')

    if len(common_keys) < 3:
        ref_ordered = get_ca_atoms_by_chain_order(ref_structure, chains=chains)
        mobile_ordered = get_ca_atoms_by_chain_order(mobile_structure, chains=chains)
        shared_chains = [cid for cid in ref_ordered if cid in mobile_ordered]
        if shared_chains:
            ref_atoms = []
            mobile_atoms = []
            for cid in shared_chains:
                if len(ref_ordered[cid]) != len(mobile_ordered[cid]):
                    continue
                ref_atoms.extend(ref_ordered[cid])
                mobile_atoms.extend(mobile_ordered[cid])
            if len(ref_atoms) >= 3 and len(ref_atoms) == len(mobile_atoms):
                return ref_atoms, mobile_atoms
        region = f'chains {chains}' if chains is not None else 'all chains'
        raise ValueError(
            f'Insufficient matched CA atoms in {region}: matched={len(common_keys)} ref={len(ref_map)} mobile={len(mobile_map)}'
        )

    return [ref_map[k] for k in common_keys], [mobile_map[k] for k in common_keys]


def rmsd_without_refit(ref_atoms, mobile_atoms) -> float:
    if len(ref_atoms) != len(mobile_atoms):
        raise ValueError(f'RMSD atom count mismatch: {len(ref_atoms)} vs {len(mobile_atoms)}')
    if not ref_atoms:
        raise ValueError('No atoms provided for RMSD computation')
    squared = 0.0
    for ref_atom, mobile_atom in zip(ref_atoms, mobile_atoms):
        diff = ref_atom.coord - mobile_atom.coord
        squared += float(diff[0] ** 2 + diff[1] ** 2 + diff[2] ** 2)
    return math.sqrt(squared / len(ref_atoms))


def parse_design_name(json_file: Path) -> tuple[str, Path]:
    stem = json_file.stem
    if '_summary_confidence_sample_' in stem:
        base_name, sample_rank = stem.rsplit('_summary_confidence_sample_', 1)
        design_name = f'{base_name}_sample_{sample_rank}'
        cif_path = json_file.with_name(f'{design_name}.cif')
        return design_name, cif_path
    if stem.endswith('_summary_confidences'):
        design_name = stem[:-len('_summary_confidences')]
        cif_path = json_file.with_name(f'{design_name}.cif')
        return design_name, cif_path
    design_name = json_file.parent.name
    cif_files = sorted(json_file.parent.glob('*.cif'))
    if not cif_files:
        raise FileNotFoundError(f'No CIF file found for {json_file}')
    return design_name, cif_files[0]


def _parse_int_or_str(value: str | None) -> int | str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    return text


def parse_summary_identity(json_file: Path, raw_design_name: str) -> tuple[str, str | None, bool]:
    stem = json_file.stem
    if '_summary_confidence_sample_' in stem:
        source_design_name, sample_rank_str = stem.rsplit('_summary_confidence_sample_', 1)
        return source_design_name, sample_rank_str, True
    if stem.endswith('_summary_confidences'):
        cf_match = re.fullmatch(r'(.+?)(?:_seed\d+)?_sample(\d+)', raw_design_name)
        if cf_match is not None:
            return cf_match.group(1), cf_match.group(2), True
        return raw_design_name, '0', True
    if '_sample_' in raw_design_name:
        source_design_name, sample_rank_str = raw_design_name.rsplit('_sample_', 1)
        return source_design_name, sample_rank_str, False
    return raw_design_name, None, False


def extract_seed_token(
    json_file: Path,
    *,
    opendde_dir: Path | None = None,
    source_design_name: str | None = None,
) -> str | None:
    parts: tuple[str, ...]
    if opendde_dir is not None:
        try:
            parts = json_file.relative_to(opendde_dir).parent.parts
        except ValueError:
            try:
                parts = json_file.resolve().relative_to(opendde_dir.resolve()).parent.parts
            except ValueError:
                parts = ()
    else:
        parent = json_file.parent
        if parent.name == 'predictions':
            parts = (parent.parent.name, parent.name)
        else:
            parts = (parent.name,)
    for part in reversed(parts):
        if source_design_name and part == source_design_name:
            continue
        match = _SEED_DIR_RE.match(part)
        if match:
            return match.group(1)
    stem_match = re.search(r'_seed(\d+)_sample\d+', json_file.stem)
    if stem_match:
        return stem_match.group(1)
    return None


def _fallback_disambiguator(json_file: Path, opendde_dir: Path | None, source_design_name: str) -> str:
    parts: tuple[str, ...] = ()
    if opendde_dir is not None:
        try:
            parts = json_file.relative_to(opendde_dir).parent.parts
        except ValueError:
            try:
                parts = json_file.resolve().relative_to(opendde_dir.resolve()).parent.parts
            except ValueError:
                parts = ()
    filtered = [p for p in parts if p not in (source_design_name, 'predictions')]
    raw = '_'.join(filtered) if filtered else json_file.parent.name
    sanitized = re.sub(r'[^A-Za-z0-9._-]+', '_', raw).strip('_')
    return sanitized or 'run'


def find_full_data_sidecar(summary_json: Path) -> Path | None:
    candidates: list[Path] = []
    if '_summary_confidence_sample_' in summary_json.name:
        candidates.append(summary_json.with_name(summary_json.name.replace('_summary_confidence_sample_', '_full_data_sample_')))
    if summary_json.name.endswith('_summary_confidences.json'):
        candidates.append(
            summary_json.with_name(
                summary_json.name[:-len('_summary_confidences.json')] + '_confidences.json'
            )
        )
    stem = summary_json.stem
    candidates.extend([
        summary_json.with_name(f'{stem}_full_data.json'),
        summary_json.with_name(f'full_data_{stem}.json'),
        summary_json.with_name(f'{stem}_confidences.json'),
        summary_json.parent / 'full_data.json',
    ])
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        if candidate.exists():
            return candidate
    return None


def _augment_and_write_outputs(
    *,
    mobile_structure,
    cif_path: Path,
    json_path: Path,
    output_dir: Path,
    design_name: str,
    rmsd_data: dict[str, float],
    checkpoint_name: str,
    output_json_name: str | None = None,
    output_full_data_name: str | None = None,
    source_design_name: str | None = None,
    seed: int | str | None = None,
    sample_rank: int | str | None = None,
    validation_conditioning: str | None = None,
) -> None:
    out_pdb = output_dir / f'{design_name}.pdb'
    out_cif = output_dir / f'{design_name}.cif'
    out_json = output_dir / (output_json_name or json_path.name)
    full_data_path = find_full_data_sidecar(json_path)
    if full_data_path is None:
        raise FileNotFoundError(f'OpenDDE v2 full-data confidence JSON not found for {json_path.name}')
    out_full_data = output_dir / 'aligned_error' / (output_full_data_name or full_data_path.name)

    io = PDBIO()
    io.set_structure(mobile_structure)
    io.save(str(out_pdb))
    shutil.copy2(cif_path, out_cif)
    if not copy_optional_file(full_data_path, out_full_data):
        raise FileNotFoundError(f'OpenDDE v2 full-data confidence JSON could not be copied for {json_path.name}: {full_data_path}')

    metrics = json.loads(json_path.read_text(encoding='utf-8'))
    metrics.update(rmsd_data)
    metrics['validator'] = 'opendde'
    metrics['model_version'] = MODEL_VERSION
    metrics['checkpoint_name'] = checkpoint_name
    metrics['weights_license'] = WEIGHTS_LICENSE
    metrics['v2_only'] = True
    metrics['aligned_pdb'] = out_pdb.name
    metrics['source_cif'] = out_cif.name
    metrics['validation_geometry_mode'] = 'flexible'
    is_cf_sidecar = full_data_path.name.endswith('_confidences.json')
    metrics['aligned_error_artifact'] = f'aligned_error/{out_full_data.name}'
    metrics['aligned_error_format'] = 'confidence_json' if is_cf_sidecar else ALIGNED_ERROR_FORMAT
    metrics['aligned_error_matrix_key'] = 'pae' if is_cf_sidecar else ALIGNED_ERROR_MATRIX_KEY
    if source_design_name is not None:
        metrics['source_design_name'] = source_design_name
    if seed is not None:
        metrics['seed'] = seed
    if sample_rank is not None:
        metrics['sample_rank'] = sample_rank
    if validation_conditioning is not None:
        metrics['validation_conditioning'] = validation_conditioning

    out_json.write_text(json.dumps(metrics, indent=2) + '\n', encoding='utf-8')


def align_structure(task_args):
    design_path, json_path, output_dir, design_type, binder_chains_arg, target_chains_arg, checkpoint_name = task_args[:7]
    revision = task_args[7] if len(task_args) > 7 else None
    chain_map = task_args[8] if len(task_args) > 8 else None
    task_meta = task_args[9] if len(task_args) > 9 else None
    meta = task_meta if isinstance(task_meta, dict) else {}

    try:
        canonical_checkpoint = validate_checkpoint_name(checkpoint_name)
        validate_scientific_revision(revision)
        raw_design_name, cif_path = parse_design_name(json_path)
        parsed_source_name, parsed_rank_str, _ = parse_summary_identity(json_path, raw_design_name)
        design_name = meta.get('output_design_name') or raw_design_name
        output_json_name = meta.get('output_json_name')
        output_full_data_name = meta.get('output_full_data_name')
        source_design_name = meta.get('source_design_name') or parsed_source_name
        seed_val = (
            meta['seed']
            if 'seed' in meta
            else _parse_int_or_str(extract_seed_token(json_path, source_design_name=source_design_name))
        )
        sample_rank_val = meta['sample_rank'] if 'sample_rank' in meta else _parse_int_or_str(parsed_rank_str)
        validation_conditioning = _normalize_conditioning(meta.get('validation_conditioning'))
        if not design_path.exists():
            raise FileNotFoundError(f'Design PDB not found for {design_name}: {design_path}')
        if not cif_path.exists():
            raise FileNotFoundError(f'OpenDDE v2 CIF not found for {design_name}: {cif_path}')

        ref_structure = PDBParser(QUIET=True).get_structure('design', design_path)
        mobile_structure = MMCIFParser(QUIET=True).get_structure('opendde', cif_path)
        ref_chain_ids = set(get_chain_ids(ref_structure))
        mobile_chain_ids = set(get_chain_ids(mobile_structure))
        rev_kwargs = {'contract_revision': revision} if revision is not None else {}

        if design_type == 'binder':
            if revision == 1:
                validate_scientific_roles(
                    [c.id for c in ref_structure.get_chains()],
                    mobile_structure,
                    [c.strip() for c in binder_chains_arg.split(',') if c.strip()],
                    [c.strip() for c in target_chains_arg.split(',') if c.strip()],
                    chain_map=chain_map,
                )
                mobile_chain_ids = set(get_chain_ids(mobile_structure))
            binder_chains = [c.strip() for c in binder_chains_arg.split(',') if c.strip()] or ['H', 'L']
            target_chains = [c.strip() for c in target_chains_arg.split(',') if c.strip()] or ['T']
            expected = set(binder_chains + target_chains)
            if not (expected <= ref_chain_ids and expected <= mobile_chain_ids):
                if remap_mobile_chain_ids_by_order(ref_structure, mobile_structure):
                    mobile_chain_ids = set(get_chain_ids(mobile_structure))
            if not (expected <= ref_chain_ids and expected <= mobile_chain_ids):
                shared = sorted(ref_chain_ids & mobile_chain_ids)
                if len(shared) >= 2:
                    binder_chains = [shared[0]]
                    target_chains = [shared[1]]
                    logger.warning(
                        'Expected binder/target chains not found for %s. Falling back to shared chains: binder=%s target=%s',
                        design_name,
                        binder_chains,
                        target_chains,
                    )
                elif len(shared) == 1:
                    ref_atoms, mobile_atoms = get_matched_ca_atoms(ref_structure, mobile_structure, None, **rev_kwargs)
                    superimposer = Superimposer()
                    superimposer.set_atoms(ref_atoms, mobile_atoms)
                    superimposer.apply(mobile_structure.get_atoms())
                    rmsd_val = round(float(superimposer.rms), 2)
                    _augment_and_write_outputs(
                        mobile_structure=mobile_structure,
                        cif_path=cif_path,
                        json_path=json_path,
                        output_dir=output_dir,
                        design_name=design_name,
                        rmsd_data={'rmsd_overall': rmsd_val, 'opendde_overall_rmsd': rmsd_val},
                        checkpoint_name=canonical_checkpoint,
                        output_json_name=output_json_name,
                        output_full_data_name=output_full_data_name,
                        source_design_name=source_design_name,
                        seed=seed_val,
                        sample_rank=sample_rank_val,
                        validation_conditioning=validation_conditioning,
                    )
                    return design_name, None
                else:
                    raise ValueError(
                        f'Could not determine binder/target chains. design_chains={sorted(ref_chain_ids)} opendde_chains={sorted(mobile_chain_ids)}'
                    )

            residue_identities = meta.get('residue_identities')
            if residue_identities is not None:
                apply_explicit_residue_identities(ref_structure, mobile_structure, residue_identities)
            elif revision is None:
                renumber_mobile_residues_by_order(
                    ref_structure,
                    mobile_structure,
                    chains=sorted(set(binder_chains + target_chains)),
                )

            ref_target, mobile_target = get_matched_ca_atoms(ref_structure, mobile_structure, target_chains, **rev_kwargs)
            superimposer = Superimposer()
            superimposer.set_atoms(ref_target, mobile_target)
            superimposer.apply(mobile_structure.get_atoms())
            rmsd_target = float(superimposer.rms)

            ref_all, mobile_all = get_matched_ca_atoms(ref_structure, mobile_structure, None, **rev_kwargs)
            rmsd_overall = rmsd_without_refit(ref_all, mobile_all)

            ref_binder, mobile_binder = get_matched_ca_atoms(ref_structure, mobile_structure, binder_chains, **rev_kwargs)
            rmsd_binder = rmsd_without_refit(ref_binder, mobile_binder)

            rmsd_data = {
                'rmsd_overall': round(rmsd_overall, 2),
                'rmsd_target': round(rmsd_target, 2),
                'rmsd_binder': round(rmsd_binder, 2),
                'opendde_overall_rmsd': round(rmsd_overall, 2),
                'opendde_target_rmsd': round(rmsd_target, 2),
                'opendde_binder_rmsd': round(rmsd_binder, 2),
                'raw_target_rmsd': round(rmsd_target, 2),
                'final_target_rmsd': round(rmsd_target, 2),
            }
        else:
            residue_identities = meta.get('residue_identities')
            if residue_identities is not None:
                apply_explicit_residue_identities(ref_structure, mobile_structure, residue_identities)
            elif revision is None:
                renumber_mobile_residues_by_order(ref_structure, mobile_structure, chains=None)
            ref_atoms, mobile_atoms = get_matched_ca_atoms(ref_structure, mobile_structure, None, **rev_kwargs)
            superimposer = Superimposer()
            superimposer.set_atoms(ref_atoms, mobile_atoms)
            superimposer.apply(mobile_structure.get_atoms())
            rmsd_val = round(float(superimposer.rms), 2)
            rmsd_data = {
                'rmsd_overall': rmsd_val,
                'opendde_overall_rmsd': rmsd_val,
            }

        _augment_and_write_outputs(
            mobile_structure=mobile_structure,
            cif_path=cif_path,
            json_path=json_path,
            output_dir=output_dir,
            design_name=design_name,
            rmsd_data=rmsd_data,
            checkpoint_name=canonical_checkpoint,
            output_json_name=output_json_name,
            output_full_data_name=output_full_data_name,
            source_design_name=source_design_name,
            seed=seed_val,
            sample_rank=sample_rank_val,
            validation_conditioning=validation_conditioning,
        )
        return design_name, None
    except Exception as exc:
        logger.error('Failed %s: %s', json_path.name, exc)
        return json_path.name, str(exc)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Align OpenDDE v2 predictions to source designs')
    parser.add_argument('--design_dir', type=Path, required=True, help='Directory with source design PDBs')
    parser.add_argument('--opendde_dir', type=Path, required=True, help='Directory with OpenDDE v2 predictions')
    parser.add_argument('--output_dir', type=Path, required=True, help='Directory for aligned outputs')
    parser.add_argument('--design_type', choices=['binder', 'monomer'], required=True)
    parser.add_argument('--binder_chains', default='', help='Comma-separated binder chains')
    parser.add_argument('--target_chains', default='', help='Comma-separated target chains')
    parser.add_argument('--chain_roles_json', type=Path, default=None, help='Optional JSON sidecar describing per-design binder/target chain roles')
    parser.add_argument('--checkpoint', default='opendde_v2', help='OpenDDE v2 checkpoint identifier (v2-only)')
    parser.add_argument('--ncpus', type=int, default=1, help='Parallel worker count')
    parser.add_argument('--core_protein_scientific_contract', type=int, default=None, help='Trusted admitted-job revision; never inferred from results')
    parser.add_argument('--chain_map_json', type=Path, default=None, help='Explicit complete source-to-output chain map')
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    canonical_checkpoint = validate_checkpoint_name(args.checkpoint)
    validate_scientific_revision(args.core_protein_scientific_contract)
    chain_map = json.loads(args.chain_map_json.read_text(encoding='utf-8')) if args.chain_map_json else None

    args.output_dir.mkdir(parents=True, exist_ok=True)
    design_files = {p.stem: p for p in args.design_dir.glob('*.pdb')}
    logger.info('Found %d design files', len(design_files))

    json_files = sorted(
        set(args.opendde_dir.rglob('*_summary_confidence_sample_*.json'))
        | set(args.opendde_dir.rglob('*_summary_confidences.json'))
    )
    if not json_files:
        json_files = sorted(args.opendde_dir.rglob('confidence.json'))
    if not json_files:
        logger.error('No OpenDDE v2 confidence JSONs found in %s', args.opendde_dir)
        raise SystemExit(1)

    resolved_chain_roles_path = args.chain_roles_json.expanduser().resolve() if args.chain_roles_json else None
    chain_roles = load_chain_roles(
        resolved_chain_roles_path,
        strict=args.core_protein_scientific_contract == 1,
    )
    top_level_conditioning, per_entry_conditioning = load_validation_conditioning(resolved_chain_roles_path)

    records = []
    for json_file in json_files:
        try:
            raw_design_name, _ = parse_design_name(json_file)
        except Exception as exc:
            logger.warning('Skipping %s: %s', json_file.name, exc)
            continue
        source_design_name, sample_rank_str, is_summary_format = parse_summary_identity(json_file, raw_design_name)
        design_path = design_files.get(source_design_name)
        if design_path is None:
            logger.warning('No source design PDB found for %s', raw_design_name)
            continue
        seed_token = extract_seed_token(
            json_file,
            opendde_dir=args.opendde_dir,
            source_design_name=source_design_name,
        )
        records.append({
            'design_path': design_path,
            'json_file': json_file,
            'raw_design_name': raw_design_name,
            'source_design_name': source_design_name,
            'sample_rank_str': sample_rank_str,
            'is_summary_format': is_summary_format,
            'seed_token': seed_token,
        })

    seeds_by_candidate: dict[str, set[str]] = {}
    for rec in records:
        if rec['seed_token'] is not None:
            seeds_by_candidate.setdefault(rec['source_design_name'], set()).add(rec['seed_token'])
    design_name_counts = Counter(rec['raw_design_name'] for rec in records)
    json_name_counts = Counter(rec['json_file'].name for rec in records)
    used_output_design_names: set[str] = set()
    used_output_json_names: set[str] = set()

    tasks = []
    for rec in records:
        design_path = rec['design_path']
        json_file = rec['json_file']
        raw_design_name = rec['raw_design_name']
        source_design_name = rec['source_design_name']
        sample_rank_str = rec['sample_rank_str']
        is_summary_format = rec['is_summary_format']
        seed_token = rec['seed_token']

        multi_seed = len(seeds_by_candidate.get(source_design_name, set())) > 1
        collides = design_name_counts[raw_design_name] > 1 or json_name_counts[json_file.name] > 1
        needs_disambiguation = multi_seed or collides

        if needs_disambiguation:
            effective_seed = (
                seed_token
                if seed_token is not None
                else _fallback_disambiguator(json_file, args.opendde_dir, source_design_name)
            )
            disambig_base = f'{source_design_name}_seed_{effective_seed}'
            is_cf_summary = json_file.name.endswith('_summary_confidences.json')
            if is_cf_summary and sample_rank_str is not None:
                output_design_name = f'{disambig_base}_sample{sample_rank_str}'
                output_json_name = f'{output_design_name}_summary_confidences.json'
                output_full_data_name = f'{output_design_name}_confidences.json'
            elif is_summary_format and sample_rank_str is not None:
                output_design_name = f'{disambig_base}_sample_{sample_rank_str}'
                output_json_name = f'{disambig_base}_summary_confidence_sample_{sample_rank_str}.json'
                output_full_data_name = f'{disambig_base}_full_data_sample_{sample_rank_str}.json'
            else:
                output_design_name = f'{raw_design_name}_seed_{effective_seed}'
                output_json_name = f'{output_design_name}_confidence.json'
                output_full_data_name = f'{output_design_name}_full_data.json'
            dup_idx = 2
            while output_design_name in used_output_design_names or output_json_name in used_output_json_names:
                dedup_base = f'{disambig_base}_dup{dup_idx}'
                if is_cf_summary and sample_rank_str is not None:
                    output_design_name = f'{dedup_base}_sample{sample_rank_str}'
                    output_json_name = f'{output_design_name}_summary_confidences.json'
                    output_full_data_name = f'{output_design_name}_confidences.json'
                elif is_summary_format and sample_rank_str is not None:
                    output_design_name = f'{dedup_base}_sample_{sample_rank_str}'
                    output_json_name = f'{dedup_base}_summary_confidence_sample_{sample_rank_str}.json'
                    output_full_data_name = f'{dedup_base}_full_data_sample_{sample_rank_str}.json'
                else:
                    output_design_name = f'{raw_design_name}_seed_{effective_seed}_dup{dup_idx}'
                    output_json_name = f'{output_design_name}_confidence.json'
                    output_full_data_name = f'{output_design_name}_full_data.json'
                dup_idx += 1
        else:
            output_design_name = raw_design_name
            output_json_name = json_file.name
            output_full_data_name = None

        used_output_design_names.add(output_design_name)
        used_output_json_names.add(output_json_name)

        resolved_roles = chain_roles.get(source_design_name) or chain_roles.get(raw_design_name) or {}
        if args.core_protein_scientific_contract == 1 and args.chain_roles_json is not None:
            if source_design_name in chain_roles and raw_design_name in chain_roles and chain_roles[source_design_name] != chain_roles[raw_design_name]:
                raise ValueError(f'Contradictory producer chain roles for {output_design_name}')
            if not resolved_roles:
                raise ValueError(f'Missing producer chain roles for {output_design_name}; no batch role fallback')
        binder_chain_csv = ','.join(resolved_roles.get('binder_chain_ids') or []) or args.binder_chains
        target_chain_csv = ','.join(resolved_roles.get('target_chain_ids') or []) or args.target_chains
        validation_conditioning = (
            per_entry_conditioning.get(source_design_name)
            or per_entry_conditioning.get(raw_design_name)
            or top_level_conditioning
        )
        task_meta = {
            'output_design_name': output_design_name,
            'output_json_name': output_json_name,
            'output_full_data_name': output_full_data_name,
            'source_design_name': source_design_name,
            'seed': _parse_int_or_str(seed_token),
            'sample_rank': _parse_int_or_str(sample_rank_str),
            'validation_conditioning': validation_conditioning,
            'residue_identities': resolved_roles.get('residue_identities'),
        }
        tasks.append((
            design_path,
            json_file,
            args.output_dir,
            args.design_type,
            binder_chain_csv,
            target_chain_csv,
            canonical_checkpoint,
            args.core_protein_scientific_contract,
            chain_map,
            task_meta,
        ))

    if not tasks:
        logger.error('No alignable OpenDDE v2 tasks were found')
        raise SystemExit(1)

    if args.ncpus > 1:
        with Pool(processes=args.ncpus) as pool:
            results = pool.map(align_structure, tasks)
    else:
        results = [align_structure(task) for task in tasks]

    failures = [name for name, error in results if error]
    logger.info('Alignment complete: %d succeeded, %d failed', len(results) - len(failures), len(failures))
    if failures:
        logger.warning('Failed alignments: %s', ', '.join(failures[:20]))
        raise SystemExit(1)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
