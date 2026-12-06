"""
Structure Utilities - Biotite-based structure analysis helpers.

This module provides robust structure parsing and analysis using Biotite,
supporting both PDB and CIF formats. These utilities can be used alongside
or as replacements for manual parsing in result_ingester.py.

Usage:
    from services.structure_utils import load_structure, get_residue_plddt
    
    structure = load_structure("path/to/file.pdb")  # or .cif
    plddt_values = get_residue_plddt("path/to/file.cif")
"""

import logging
import re
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)
from typing import Optional, Tuple, List, Union, Dict, Any, Mapping
import numpy as np

# Biotite imports
import biotite.structure as struc
import biotite.structure.io as strucio
from biotite.structure.io.pdb import PDBFile
from biotite.structure.io.pdbx import CIFFile


def load_structure(path: Union[str, Path]) -> struc.AtomArray:
    """
    Load a structure from PDB or CIF file, including B-factors.
    
    Args:
        path: Path to structure file (.pdb or .cif)
        
    Returns:
        AtomArray representing the structure (first model if multi-model)
        
    Raises:
        FileNotFoundError: If file doesn't exist
        ValueError: If format not supported
    """
    import biotite.structure.io.pdbx as pdbx
    
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Structure file not found: {path}")
    
    suffix = path.suffix.lower()
    
    if suffix == ".pdb":
        # Use PDB reader with extra fields to capture B-factors
        pdb_file = PDBFile.read(str(path))
        structure = pdb_file.get_structure(extra_fields=["b_factor", "occupancy"])
    elif suffix in (".cif", ".mmcif"):
        # Use CIF reader - correct API: read file then use get_structure function
        cif_file = pdbx.CIFFile.read(str(path))
        structure = pdbx.get_structure(cif_file, extra_fields=["b_factor"])
    else:
        # Fallback to auto-detection
        structure = strucio.load_structure(str(path))
    
    # If we got a stack (multi-model), take the first model
    if isinstance(structure, struc.AtomArrayStack):
        structure = structure[0]
    
    return structure


def get_residue_plddt(path: Union[str, Path]) -> Tuple[Optional[float], Optional[List[float]]]:
    """
    Extract per-residue pLDDT from structure B-factors (CA atoms).
    
    Works with both PDB and CIF files. This is a drop-in replacement for
    the manual extract_plddt_from_pdb() in result_ingester.py.
    
    Args:
        path: Path to structure file
        
    Returns:
        Tuple of (average_plddt, per_residue_plddt_list)
        Returns (None, None) on error
    """
    try:
        structure = load_structure(path)
        
        # Check if B-factors are available (stored in 'b_factor' annotation)
        if 'b_factor' not in structure.get_annotation_categories():
            logger.info(f"[structure_utils] No B-factors in {path}")
            return None, None
        
        # Get CA atoms for per-residue values
        ca_mask = structure.atom_name == "CA"
        ca_atoms = structure[ca_mask]
        
        if len(ca_atoms) == 0:
            return None, None
        
        # B-factors accessed via annotation array
        b_factors = ca_atoms.get_annotation("b_factor")
        
        # Auto-scale 0-1 to 0-100 (CIF files often use normalized 0-1 pLDDT)
        if len(b_factors) > 0 and np.max(b_factors) <= 1.0:
            b_factors = b_factors * 100.0
        
        per_residue = [round(float(b), 2) for b in b_factors]
        avg_plddt = float(np.mean(b_factors))
        
        return avg_plddt, per_residue
        
    except Exception as e:
        logger.error(f"[structure_utils] Error extracting pLDDT from {path}: {e}")
        return None, None


def get_chain_ids(path: Union[str, Path]) -> List[str]:
    """Get unique chain IDs from a structure."""
    try:
        structure = load_structure(path)
        return list(np.unique(structure.chain_id))
    except Exception:
        return []


def get_residue_count(path: Union[str, Path]) -> int:
    """Get total residue count from a structure."""
    try:
        structure = load_structure(path)
        return struc.get_residue_count(structure)
    except Exception:
        return 0


def get_secondary_structure(path: Union[str, Path]) -> dict:
    """
    Annotate secondary structure using P-SEA algorithm.
    
    Returns:
        Dict with percentages (0-100): {'helix': pct, 'sheet': pct, 'coil': pct}
    """
    try:
        structure = load_structure(path)
        
        # Only works on protein (amino acid residues)
        protein = structure[struc.filter_amino_acids(structure)]
        if len(protein) == 0:
            return {'helix': 0.0, 'sheet': 0.0, 'coil': 0.0}
        
        # Annotate SSE (returns array of 'a'=helix, 'b'=sheet, 'c'=coil per residue)
        sse = struc.annotate_sse(protein)
        
        # Count each type
        total = len(sse)
        if total == 0:
            return {'helix': 0.0, 'sheet': 0.0, 'coil': 0.0}
        
        helix_count = int(np.sum(sse == 'a'))
        sheet_count = int(np.sum(sse == 'b'))
        coil_count = int(np.sum(sse == 'c'))
        
        # Convert to percentages
        return {
            'helix': round(helix_count / total * 100, 1),
            'sheet': round(sheet_count / total * 100, 1),
            'coil': round(coil_count / total * 100, 1)
        }
    except Exception as e:
        logger.error(f"[structure_utils] Error computing SSE for {path}: {e}")
        return {'helix': 0.0, 'sheet': 0.0, 'coil': 0.0}


_SSE_CODE_TO_LABEL: Dict[str, str] = {
    "a": "helix",
    "b": "sheet",
    "c": "coil",
}


def get_per_residue_secondary_structure(
    path: Union[str, Path],
    chain_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Annotate per-residue secondary structure using Biotite's P-SEA algorithm.

    Args:
        path: Path to structure file (.pdb or .cif)
        chain_id: Optional chain ID filter

    Returns:
        List of dicts per residue containing chain_id, res_num, ins_code,
        res_name, sse ('a'/'b'/'c'), and human-readable label.
    """
    try:
        structure = load_structure(path)
        protein = structure[struc.filter_amino_acids(structure)]
        if chain_id is not None:
            target_chain = str(chain_id).strip()
            protein = protein[protein.chain_id == target_chain]
        if len(protein) == 0:
            return []

        sse = struc.annotate_sse(protein)
        starts = struc.get_residue_starts(protein)
        has_ins = "ins_code" in protein.get_annotation_categories()
        result: List[Dict[str, Any]] = []
        for idx, raw_code in zip(starts.tolist(), sse.tolist()):
            code = str(raw_code or "c").strip().lower()
            if code not in _SSE_CODE_TO_LABEL:
                code = "c"
            ins_code = _normalize_ins_code(protein.ins_code[idx]) if has_ins else ""
            result.append(
                {
                    "chain_id": str(protein.chain_id[idx]),
                    "res_num": int(protein.res_id[idx]),
                    "ins_code": ins_code,
                    "res_name": str(protein.res_name[idx]).strip(),
                    "sse": code,
                    "label": _SSE_CODE_TO_LABEL[code],
                }
            )
        return result
    except Exception as e:
        logger.error(f"[structure_utils] Error computing per-residue SSE for {path}: {e}")
        return []


def detect_helix_spans_hbond(
    ca_by_seq: Mapping[int, Any],
    o_by_seq: Mapping[int, Any],
    n_by_seq: Mapping[int, Any],
    *,
    cutoff_angstrom: float = 3.55,
    min_length: int = 4,
) -> List[Tuple[int, int]]:
    """
    Detect alpha-helix spans from backbone O(i) - N(i+4) hydrogen-bond distances.

    Marks residues [s..s+4] helical whenever ||O(s) - N(s+4)|| <= cutoff_angstrom,
    then groups contiguous helical residue runs of length >= min_length into
    inclusive (start_seq, end_seq) tuples.
    """
    if not ca_by_seq:
        return []
    seqs = sorted(int(s) for s in ca_by_seq.keys())
    o_map = {int(k): v for k, v in o_by_seq.items()}
    n_map = {int(k): v for k, v in n_by_seq.items()}
    cutoff = float(cutoff_angstrom)
    min_len = max(1, int(min_length))

    is_h = {s: False for s in seqs}
    for s in seqs:
        if s in o_map and (s + 4) in n_map:
            o_coord = np.asarray(o_map[s], dtype=np.float64)
            n_coord = np.asarray(n_map[s + 4], dtype=np.float64)
            if float(np.linalg.norm(o_coord - n_coord)) <= cutoff:
                for k in range(s, s + 5):
                    if k in is_h:
                        is_h[k] = True

    runs: List[Tuple[int, int]] = []
    cur: Optional[List[int]] = None
    for s in seqs:
        if is_h[s]:
            if cur is None:
                cur = [s, s]
            elif s == cur[1] + 1:
                cur[1] = s
            else:
                if cur[1] - cur[0] + 1 >= min_len:
                    runs.append((cur[0], cur[1]))
                cur = [s, s]
        else:
            if cur is not None:
                if cur[1] - cur[0] + 1 >= min_len:
                    runs.append((cur[0], cur[1]))
                cur = None
    if cur is not None and cur[1] - cur[0] + 1 >= min_len:
        runs.append((cur[0], cur[1]))
    return runs


def compute_rmsd(
    ref_path: Union[str, Path], 
    model_path: Union[str, Path],
    backbone_only: bool = True
) -> Optional[float]:
    """
    Compute RMSD between two structures after superimposition.
    
    Args:
        ref_path: Reference structure path
        model_path: Model structure path  
        backbone_only: If True, use only backbone atoms (N, CA, C)
        
    Returns:
        RMSD in Angstroms, or None on error
    """
    try:
        ref = load_structure(ref_path)
        model = load_structure(model_path)
        
        if backbone_only:
            backbone_atoms = ["N", "CA", "C"]
            ref = ref[np.isin(ref.atom_name, backbone_atoms)]
            model = model[np.isin(model.atom_name, backbone_atoms)]
        
        # Superimpose and compute RMSD
        fitted, _ = struc.superimpose(ref, model)
        rmsd = struc.rmsd(ref, fitted)
        
        return float(rmsd)
    except Exception as e:
        logger.error(f"[structure_utils] Error computing RMSD: {e}")
        return None


def compute_gyration_radius(path: Union[str, Path]) -> Optional[float]:
    """Compute radius of gyration for a structure."""
    try:
        structure = load_structure(path)
        return float(struc.gyration_radius(structure))
    except Exception:
        return None


def convert_cif_to_pdb(cif_path: Union[str, Path], output_path: Union[str, Path]) -> bool:
    """
    Convert CIF file to PDB format.
    
    Useful for mmCIF outputs that need PDB for frontend visualization.
    
    Args:
        cif_path: Input CIF file
        output_path: Output PDB file path
        
    Returns:
        True on success, False on error
    """
    try:
        structure = load_structure(cif_path)
        
        pdb_file = PDBFile()
        pdb_file.set_structure(structure)
        pdb_file.write(str(output_path))
        
        return True
    except Exception as e:
        logger.error(f"[structure_utils] Error converting CIF to PDB: {e}")
        return False


def get_per_chain_metrics(path: Union[str, Path]) -> dict:
    """
    Extract per-chain metrics for proteins AND nucleic acids.
    
    Returns:
        {
            "A": {"type": "protein", "plddt": [...], "length": 500, "avg_plddt": 85.2, "residue_numbers": [1, 2, ...]},
            "B": {"type": "dna", "plddt": [...], "length": 50, "avg_plddt": 72.1, "residue_numbers": [1, 2, ...]},
            ...
        }
    """
    try:
        structure = load_structure(path)
        result = {}
        
        chain_ids = np.unique(structure.chain_id)
        
        for chain_id in chain_ids:
            chain = structure[structure.chain_id == chain_id]
            if len(chain) == 0:
                continue
                
            # Detect chain type
            # Check for amino acids (protein)
            is_protein = struc.filter_amino_acids(chain)
            has_protein = np.any(is_protein)
            
            # Check for nucleotides (DNA/RNA)
            is_nucleic = struc.filter_nucleotides(chain)
            has_nucleic = np.any(is_nucleic)
            
            # Get representative atoms based on type (for pLDDT extraction)
            atoms = None
            chain_type = "unknown"
            
            if has_protein:
                chain_type = "protein"
                # For protein, use CA atoms for pLDDT profile
                atoms = chain[chain.atom_name == "CA"]
                # Fallback if no CA (e.g. coarse grained?) - unlikely for AlphaFold/Boltz
                if len(atoms) == 0:
                    atoms = chain[is_protein] # Use all atoms if no CA found, to just get annot
            
            elif has_nucleic:
                # Distinguish DNA vs RNA based on residue names
                # DNA: DA, DT, DG, DC. RNA: A, U, G, C (typically) or RA, RU...
                # Check for Thymine (DNA specific) vs Uracil (RNA specific)
                res_names = np.unique(chain.res_name)
                is_dna = np.any([r in ["DT", "DA", "DC", "DG", "THY"] for r in res_names])
                is_rna = np.any([r in ["U", "URA"] for r in res_names])
                
                # If ambiguous, check sugar (C2' atom exists in RNA, not DNA? No, O2' exists in RNA)
                # But residue name check is usually sufficient for PDBs
                if is_dna and not is_rna:
                    chain_type = "dna"
                elif is_rna:
                    chain_type = "rna"
                else:
                    # Generic nucleic
                    chain_type = "dna" # Default to DNA if unsure (e.g. all G/C)
                
                # For nucleic acids, P (Phosphorous) is often used as "backbone" representative similar to CA
                # Or C1', C4', etc. Let's use P if available, else C1'
                atoms = chain[chain.atom_name == "P"]
                if len(atoms) == 0:
                    atoms = chain[chain.atom_name == "C1'"]
            
            else:
                # Ligand or Ion
                chain_type = "ligand"
                atoms = chain 
            
            # Extract pLDDT from B-factors if available
            plddt_list = []
            res_nums = []
            
            # For ligands, we might just want a single average, but the schema allows list
            # For polymers (protein/dna), we want per-residue list
            
            if atoms is not None and len(atoms) > 0 and 'b_factor' in atoms.get_annotation_categories():
                b_factors = atoms.get_annotation("b_factor")
                
                # Scale if 0-1
                if len(b_factors) > 0 and np.max(b_factors) <= 1.0:
                    b_factors = b_factors * 100.0
                
                plddt_list = [round(float(b), 2) for b in b_factors]
                res_nums = list(range(1, len(plddt_list) + 1)) # Simple 1-based index for now
                
                # Try to get actual residue numbers if available
                if 'res_id' in atoms.get_annotation_categories():
                    res_ids = atoms.res_id
                    # If strictly increasing, use them. If there are insertion codes (not handled by Biotite simple array),
                    # simple indexing might be safer. But let's try to use res_id.
                    if len(res_ids) == len(plddt_list):
                        res_nums = [int(r) for r in res_ids]

            avg_plddt = float(np.mean(plddt_list)) if plddt_list else None
            
            result[chain_id] = {
                "type": chain_type,
                "length": len(plddt_list),
                "avg_plddt": avg_plddt,
                "plddt": plddt_list,
                "residue_numbers": res_nums
            }
            
        return result
        
    except Exception as e:
        logger.error(f"[structure_utils] Error extracting chain metrics from {path}: {e}")
        return {}


@lru_cache(maxsize=1)
def fampnn_psce_authority():
    """Load the shipped producer owner; cache code, never scientific results."""
    import importlib.util
    from paths import get_code_root
    path = get_code_root() / "scripts" / "analyse_fampnn.py"
    spec = importlib.util.spec_from_file_location("bms_fampnn_psce", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("FA-MPNN pSCE runtime script is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def resolve_fampnn_psce_policy(design, params):
    """Missing historical scope is unknown, never inferred from chain names."""
    owner = fampnn_psce_authority()
    confidence = getattr(design, "confidence_metrics", None) or {}
    provenance = getattr(design, "provenance", None) or {}
    records = [confidence.get("fampnn"), provenance.get("fampnn"),
               (provenance.get("ppiflow") or {}).get("fampnn")]
    policies = [owner.validate_psce_policy(record["psce_policy"])
                for record in records if isinstance(record, dict) and record.get("psce_policy") is not None]
    if policies and any(policy != policies[0] for policy in policies):
        raise ValueError("Conflicting persisted pSCE policies")
    stored = policies[0] if policies else None
    params = params or {}
    if not params:
        return stored
    chain = params.get("chain_id", stored["chain_id"] if stored else None)
    ignore = params.get("ignore_cbeta", stored["ignore_cbeta"] if stored else None)
    if chain is None or ignore is None:
        raise ValueError("Historical pSCE scope unknown: request both chain_id and ignore_cbeta")
    return owner.psce_policy(chain, ignore)


def get_per_chain_fampnn_psce(path: Union[str, Path], ignore_cbeta: bool = False, chain_id: str = "all_chains") -> dict:
    """Compatibility facade; all numerical derivation lives in the producer owner."""
    owner = fampnn_psce_authority()
    return owner.compute_psce_profile(path, owner.psce_policy(chain_id, ignore_cbeta))["chains"]


def _normalize_ins_code(raw: Any) -> str:
    val = str(raw or '').strip()
    return '' if val in {'', '.', '?'} else val


def _atom_residue_keys(atoms) -> List[Tuple[str, int, str]]:
    if len(atoms) == 0:
        return []
    has_ins = (
        'ins_code' in atoms.get_annotation_categories()
        if hasattr(atoms, 'get_annotation_categories')
        else hasattr(atoms, 'ins_code')
    )
    ins_codes = atoms.ins_code.tolist() if has_ins else [''] * len(atoms)
    return [
        (str(cid), int(rid), _normalize_ins_code(ic))
        for cid, rid, ic in zip(atoms.chain_id.tolist(), atoms.res_id.tolist(), ins_codes)
    ]


def _mask_by_residue_keys(atoms, selected_keys: set[Tuple[str, int, str]]) -> np.ndarray:
    if len(atoms) == 0 or not selected_keys:
        return np.zeros(len(atoms), dtype=bool)
    return np.array([key in selected_keys for key in _atom_residue_keys(atoms)], dtype=bool)


def _parse_residue_specs(epitope_residues: List[str]) -> List[Tuple[Optional[str], int, str]]:
    specs: List[Tuple[Optional[str], int, str]] = []
    for res_spec in epitope_residues:
        for raw_token in str(res_spec or '').split(','):
            raw = raw_token.strip()
            if not raw:
                continue
            colon_range = re.fullmatch(r'([^:\s]+)\s*:\s*(-?\d+)\s*(?:-|\.\.)\s*(-?\d+)', raw)
            if colon_range:
                chain_id = colon_range.group(1)
                start_num, end_num = int(colon_range.group(2)), int(colon_range.group(3))
                lo, hi = (start_num, end_num) if start_num <= end_num else (end_num, start_num)
                for num in range(lo, hi + 1):
                    specs.append((chain_id, num, ''))
                continue
            colon_single = re.fullmatch(r'([^:\s]+)\s*:\s*(-?\d+)([A-Za-z]?)', raw)
            if colon_single:
                specs.append((colon_single.group(1), int(colon_single.group(2)), colon_single.group(3)))
                continue
            compact_range = re.fullmatch(r'([A-Za-z]+)(-?\d+)(?:-|\.\.)(-?\d+)', raw)
            if compact_range:
                chain_id = compact_range.group(1)
                start_num, end_num = int(compact_range.group(2)), int(compact_range.group(3))
                lo, hi = (start_num, end_num) if start_num <= end_num else (end_num, start_num)
                for num in range(lo, hi + 1):
                    specs.append((chain_id, num, ''))
                continue
            compact_single = re.fullmatch(r'([A-Za-z]+)(-?\d+)([A-Za-z]?)', raw)
            if compact_single:
                specs.append((compact_single.group(1), int(compact_single.group(2)), compact_single.group(3)))
                continue
            bare_range = re.fullmatch(r'(-?\d+)(?:-|\.\.)(-?\d+)', raw)
            if bare_range:
                start_num, end_num = int(bare_range.group(1)), int(bare_range.group(2))
                lo, hi = (start_num, end_num) if start_num <= end_num else (end_num, start_num)
                for num in range(lo, hi + 1):
                    specs.append((None, num, ''))
                continue
            bare_single = re.fullmatch(r'(-?\d+)([A-Za-z]?)', raw)
            if bare_single:
                specs.append((None, int(bare_single.group(1)), bare_single.group(2)))
    return specs


def _unique_residue_ids(ca_atoms) -> List[int]:
    seen: List[int] = []
    for res_id in ca_atoms.res_id.tolist():
        value = int(res_id)
        if not seen or seen[-1] != value:
            seen.append(value)
    return seen


def _unique_residue_keys(ca_atoms) -> List[Tuple[int, str]]:
    seen: List[Tuple[int, str]] = []
    seen_set: set[Tuple[int, str]] = set()
    for _cid, res_id, ins_code in _atom_residue_keys(ca_atoms):
        key = (res_id, ins_code)
        if key not in seen_set:
            seen_set.add(key)
            seen.append(key)
    return seen


def _format_residue_label(atom) -> str:
    chain_id = str(getattr(atom, 'chain_id', '') or '')
    res_id = int(getattr(atom, 'res_id', 0))
    ins_code = _normalize_ins_code(getattr(atom, 'ins_code', ''))
    res_name = str(getattr(atom, 'res_name', '') or '').strip()
    if res_name:
        return f'{chain_id}{res_id}{ins_code}:{res_name}'
    return f'{chain_id}{res_id}{ins_code}'


def _format_atom_label(atom) -> str:
    residue_label = _format_residue_label(atom)
    atom_name = str(getattr(atom, 'atom_name', '') or '').strip()
    return f'{residue_label}:{atom_name}' if atom_name else residue_label


def _nearest_pair_details(query_atoms, target_atoms) -> Dict[str, Any]:
    if len(query_atoms) == 0 or len(target_atoms) == 0:
        return {
            'distance': None,
            'query_residue': None,
            'target_residue': None,
            'query_atom': None,
            'target_atom': None,
        }

    pairwise_distances = np.linalg.norm(
        query_atoms.coord[:, None, :] - target_atoms.coord[None, :, :],
        axis=2,
    )
    query_idx, target_idx = np.unravel_index(np.argmin(pairwise_distances), pairwise_distances.shape)
    query_atom = query_atoms[query_idx]
    target_atom = target_atoms[target_idx]
    return {
        'distance': float(pairwise_distances[query_idx, target_idx]),
        'query_residue': _format_residue_label(query_atom),
        'target_residue': _format_residue_label(target_atom),
        'query_atom': _format_atom_label(query_atom),
        'target_atom': _format_atom_label(target_atom),
    }


def _calculate_centroid_distance(query_ca, target_ca) -> Optional[float]:
    if len(query_ca) == 0 or len(target_ca) == 0:
        return None
    return float(np.linalg.norm(np.mean(query_ca.coord, axis=0) - np.mean(target_ca.coord, axis=0)))


def _parse_chain_hints(raw: Union[str, List[str], Tuple[str, ...], None]) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        values = [str(item).strip() for item in raw if str(item).strip()]
    else:
        values = [token.strip() for token in re.split(r'[,;|\s]+', str(raw)) if token.strip()]
    seen: set[str] = set()
    ordered: List[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return ordered


def _infer_antibody_chains(
    all_chains: List[str],
    antibody_chain_hint: Union[str, List[str], Tuple[str, ...], None],
    target_chain_hint: Union[str, List[str], Tuple[str, ...], None] = None,
) -> List[str]:
    explicit_antibody_chains: List[str] = []
    for chain_id in _parse_chain_hints(antibody_chain_hint):
        if chain_id in all_chains and chain_id not in explicit_antibody_chains:
            explicit_antibody_chains.append(chain_id)
    if explicit_antibody_chains:
        return explicit_antibody_chains

    excluded_targets = set(_parse_chain_hints(target_chain_hint))
    antibody_chains: List[str] = []
    for chain_id in ['H', 'L']:
        if chain_id in all_chains and chain_id not in excluded_targets and chain_id not in antibody_chains:
            antibody_chains.append(chain_id)
    if antibody_chains:
        return antibody_chains

    if 'A' in all_chains and 'A' not in excluded_targets:
        return ['A']

    if excluded_targets & set(all_chains):
        remaining = [chain_id for chain_id in all_chains if chain_id not in excluded_targets]
        if remaining:
            return [remaining[0]]

    for chain_id in ['H', 'L', 'A']:
        if chain_id in all_chains and chain_id not in antibody_chains:
            antibody_chains.append(chain_id)
    return antibody_chains


def _infer_target_chains(
    all_chains: List[str],
    antibody_chain_ids: List[str],
    target_chain_hint: Union[str, List[str], Tuple[str, ...], None],
    epitope_residues: List[str],
) -> List[str]:
    explicit_targets: List[str] = []
    for hinted_chain in _parse_chain_hints(target_chain_hint):
        if hinted_chain in all_chains and hinted_chain not in antibody_chain_ids and hinted_chain not in explicit_targets:
            explicit_targets.append(hinted_chain)
    if explicit_targets:
        return explicit_targets

    epitope_chains: List[str] = []
    for chain_id, _resnum, _ins_code in _parse_residue_specs(epitope_residues):
        if chain_id and chain_id in all_chains and chain_id not in antibody_chain_ids and chain_id not in epitope_chains:
            epitope_chains.append(chain_id)
    if epitope_chains:
        return epitope_chains

    non_antibody_chains = [chain_id for chain_id in all_chains if chain_id not in antibody_chain_ids]
    for preferred_chain in ['B', 'T']:
        if preferred_chain in non_antibody_chains:
            return [preferred_chain]
    return [non_antibody_chains[0]] if non_antibody_chains else []


def _infer_target_chain(
    all_chains: List[str],
    antibody_chain_ids: List[str],
    target_chain_hint: Union[str, List[str], Tuple[str, ...], None],
    epitope_residues: List[str],
) -> Optional[str]:
    resolved = _infer_target_chains(all_chains, antibody_chain_ids, target_chain_hint, epitope_residues)
    return resolved[0] if resolved else None


def _map_epitope_residue_numbers(
    epitope_residues: List[str],
    design_target_ca,
    target_chain_id: Union[str, List[str], Tuple[str, ...]],
    reference_target_pdb: Optional[Union[str, Path]],
    reference_target_chain: Optional[Union[str, List[str], Tuple[str, ...]]],
) -> Tuple[set[Tuple[str, int, str]], str]:
    target_chain_ids = _parse_chain_hints(target_chain_id)
    if not target_chain_ids and len(design_target_ca) > 0:
        target_chain_ids = list(dict.fromkeys(str(cid) for cid in design_target_ca.chain_id.tolist()))

    parsed_specs = _parse_residue_specs(epitope_residues)
    if not parsed_specs:
        return set(), 'missing_reference' if not reference_target_pdb else 'none'

    design_target_keys = set(_atom_residue_keys(design_target_ca))
    direct_hits_per_spec: List[List[Tuple[str, int, str]]] = []
    direct_matched_keys: set[Tuple[str, int, str]] = set()
    has_direct_miss = False

    for spec_chain, resnum, ins_code in parsed_specs:
        if spec_chain is not None:
            hits = (
                [(spec_chain, resnum, ins_code)]
                if (spec_chain in target_chain_ids and (spec_chain, resnum, ins_code) in design_target_keys)
                else []
            )
        else:
            hits = [
                (tc, resnum, ins_code)
                for tc in target_chain_ids
                if (tc, resnum, ins_code) in design_target_keys
            ]
        direct_hits_per_spec.append(hits)
        if hits:
            direct_matched_keys.update(hits)
        else:
            has_direct_miss = True

    if not has_direct_miss and direct_matched_keys:
        return direct_matched_keys, 'direct'

    if not reference_target_pdb:
        return direct_matched_keys, ('direct' if direct_matched_keys else 'missing_reference')

    reference_target_path = Path(reference_target_pdb)
    if not reference_target_path.exists():
        return direct_matched_keys, ('direct' if direct_matched_keys else 'missing_reference')

    reference_structure = load_structure(reference_target_path)
    reference_chains = list(dict.fromkeys(str(chain_id) for chain_id in reference_structure.chain_id.tolist()))
    ref_hints = _parse_chain_hints(reference_target_chain)

    chain_pairs: List[Tuple[str, str]] = []
    paired_ref: set[str] = set()
    paired_design: set[str] = set()
    for d_chain in target_chain_ids:
        if d_chain in reference_chains:
            chain_pairs.append((d_chain, d_chain))
            paired_ref.add(d_chain)
            paired_design.add(d_chain)

    unpaired_design = [dc for dc in target_chain_ids if dc not in paired_design]
    if unpaired_design:
        candidate_refs = [rc for rc in ref_hints if rc in reference_chains and rc not in paired_ref]
        if len(candidate_refs) < len(unpaired_design):
            spec_refs = list(
                dict.fromkeys(
                    sc for sc, _r, _i in parsed_specs
                    if sc and sc in reference_chains and sc not in paired_ref and sc not in candidate_refs
                )
            )
            candidate_refs.extend(spec_refs)
        if not candidate_refs and len(unpaired_design) == 1:
            remaining_refs = [rc for rc in reference_chains if rc not in paired_ref]
            if len(remaining_refs) == 1:
                candidate_refs = remaining_refs
        for rc, dc in zip(candidate_refs, unpaired_design):
            chain_pairs.append((rc, dc))
            paired_ref.add(rc)
            paired_design.add(dc)

    if not chain_pairs:
        return direct_matched_keys, ('direct' if direct_matched_keys else 'reference_chain_unresolved')

    ordinal_by_pair: Dict[Tuple[str, str], Tuple[Dict[Tuple[int, str], int], List[Tuple[int, str]]]] = {}
    for ref_chain, design_chain in chain_pairs:
        ref_ca = reference_structure[
            (reference_structure.chain_id == ref_chain) & (reference_structure.atom_name == 'CA')
        ]
        des_ca = design_target_ca[design_target_ca.chain_id == design_chain]
        ref_order = _unique_residue_keys(ref_ca)
        des_order = _unique_residue_keys(des_ca)
        if ref_order and des_order:
            ordinal_by_pair[(ref_chain, design_chain)] = (
                {key: idx for idx, key in enumerate(ref_order)},
                des_order,
            )

    if not ordinal_by_pair:
        return direct_matched_keys, ('direct' if direct_matched_keys else 'reference_target_missing')

    mapped_keys: set[Tuple[str, int, str]] = set()
    used_reference = False
    for spec_idx, (spec_chain, resnum, ins_code) in enumerate(parsed_specs):
        if spec_chain is None:
            matching_pairs = list(ordinal_by_pair.keys())
        else:
            matching_pairs = [pair for pair in ordinal_by_pair if pair[0] == spec_chain]
            if not matching_pairs:
                matching_pairs = [pair for pair in ordinal_by_pair if pair[1] == spec_chain]

        spec_ref_hits: List[Tuple[str, int, str]] = []
        for pair in matching_pairs:
            ref_ord_map, des_order = ordinal_by_pair[pair]
            idx = ref_ord_map.get((resnum, ins_code))
            if idx is not None and idx < len(des_order):
                des_res_id, des_ins = des_order[idx]
                spec_ref_hits.append((pair[1], des_res_id, des_ins))

        if spec_ref_hits:
            for hit in spec_ref_hits:
                mapped_keys.add(hit)
                if hit not in direct_hits_per_spec[spec_idx]:
                    used_reference = True
        elif direct_hits_per_spec[spec_idx]:
            mapped_keys.update(direct_hits_per_spec[spec_idx])

    if mapped_keys:
        return mapped_keys, ('reference_order' if used_reference else 'direct')
    return direct_matched_keys, ('direct' if direct_matched_keys else 'reference_mapping_failed')


def compute_contact_geometry_metrics(
    pdb_path: Union[str, Path],
    epitope_residues: List[str],
    antibody_chain: Union[str, List[str], Tuple[str, ...], None] = 'H',
    target_chain: Union[str, List[str], Tuple[str, ...], None] = 'B',
    epitope_contact_distance_threshold: float = 8.0,
    target_contact_distance_threshold: float = 12.0,
    reference_target_pdb: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """
    Compute the full antibody-target geometry bundle used by RF screening.

    Returns the same headline fields the viewer already understands:
    epitope/target contact counts, min distances, centroid distances, nearest
    residue/atom labels, detected chain assignments, and residue counts.
    """
    structure = load_structure(pdb_path)
    all_chains = list(dict.fromkeys(str(chain_id) for chain_id in structure.chain_id.tolist()))

    antibody_chain_ids = _infer_antibody_chains(all_chains, antibody_chain, target_chain_hint=target_chain)
    target_chain_ids = _infer_target_chains(all_chains, antibody_chain_ids, target_chain, epitope_residues)
    antibody_chain_ids = [chain_id for chain_id in antibody_chain_ids if chain_id not in target_chain_ids]

    if not antibody_chain_ids:
        raise ValueError(f'No antibody chains found in structure. Chains: {all_chains}')
    if not target_chain_ids:
        raise ValueError(f'No target chain found in structure. Chains: {all_chains}')

    antibody_ca = structure[np.isin(structure.chain_id, antibody_chain_ids) & (structure.atom_name == 'CA')]
    target_ca = structure[np.isin(structure.chain_id, target_chain_ids) & (structure.atom_name == 'CA')]
    antibody_atoms = structure[np.isin(structure.chain_id, antibody_chain_ids)]
    target_atoms = structure[np.isin(structure.chain_id, target_chain_ids)]

    if len(antibody_ca) == 0:
        raise ValueError(f'No antibody CA atoms found in chains {antibody_chain_ids}')
    if len(target_ca) == 0:
        raise ValueError(f'No target CA atoms found in chains {target_chain_ids}')

    reference_target_chains = _parse_chain_hints(target_chain)
    epitope_residue_keys, epitope_mapping_mode = _map_epitope_residue_numbers(
        epitope_residues,
        design_target_ca=target_ca,
        target_chain_id=target_chain_ids,
        reference_target_pdb=reference_target_pdb,
        reference_target_chain=reference_target_chains or None,
    )

    epitope_residue_count = 0
    epitope_ca = target_ca[:0]
    epitope_atoms = target_atoms[:0]
    if epitope_residue_keys:
        epitope_ca = target_ca[_mask_by_residue_keys(target_ca, epitope_residue_keys)]
        epitope_atoms = target_atoms[_mask_by_residue_keys(target_atoms, epitope_residue_keys)]
        epitope_residue_count = int(len(epitope_ca))

    query_coords = antibody_ca.coord
    target_pairwise = np.linalg.norm(
        query_coords[:, None, :] - target_ca.coord[None, :, :],
        axis=2,
    )
    min_target_distances = np.min(target_pairwise, axis=1)
    target_ca_nearest = _nearest_pair_details(antibody_ca, target_ca)
    target_atom_nearest = _nearest_pair_details(antibody_atoms, target_atoms)

    epitope_contact_count = 0
    epitope_min_distance: Optional[float] = None
    epitope_ca_nearest = {
        'distance': None,
        'query_residue': None,
        'target_residue': None,
        'query_atom': None,
        'target_atom': None,
    }
    epitope_atom_nearest = {
        'distance': None,
        'query_residue': None,
        'target_residue': None,
        'query_atom': None,
        'target_atom': None,
    }
    if len(epitope_ca) > 0:
        epitope_pairwise = np.linalg.norm(
            query_coords[:, None, :] - epitope_ca.coord[None, :, :],
            axis=2,
        )
        min_epitope_distances = np.min(epitope_pairwise, axis=1)
        epitope_contact_count = int(np.sum(min_epitope_distances < epitope_contact_distance_threshold))
        epitope_min_distance = float(np.min(min_epitope_distances))
        epitope_ca_nearest = _nearest_pair_details(antibody_ca, epitope_ca)
        epitope_atom_nearest = _nearest_pair_details(antibody_atoms, epitope_atoms) if len(epitope_atoms) > 0 else epitope_atom_nearest

    return {
        'detected_antibody_chains': ','.join(antibody_chain_ids),
        'detected_target_chain': ','.join(target_chain_ids),
        'antibody_residue_count': int(len(antibody_ca)),
        'target_residue_count': int(len(target_ca)),
        'epitope_residue_count': epitope_residue_count,
        'epitope_mapping_mode': epitope_mapping_mode,
        'epitope_contact_count': epitope_contact_count,
        'epitope_min_distance': epitope_min_distance,
        'epitope_min_atom_distance': epitope_atom_nearest['distance'],
        'epitope_nearest_antibody_residue': epitope_ca_nearest['query_residue'],
        'epitope_nearest_target_residue': epitope_ca_nearest['target_residue'],
        'epitope_nearest_antibody_atom': epitope_atom_nearest['query_atom'],
        'epitope_nearest_target_atom': epitope_atom_nearest['target_atom'],
        'epitope_centroid_distance': _calculate_centroid_distance(antibody_ca, epitope_ca),
        'target_contact_count': int(np.sum(min_target_distances < target_contact_distance_threshold)),
        'target_min_distance': float(np.min(min_target_distances)),
        'target_min_atom_distance': target_atom_nearest['distance'],
        'target_nearest_antibody_residue': target_ca_nearest['query_residue'],
        'target_nearest_target_residue': target_ca_nearest['target_residue'],
        'target_nearest_antibody_atom': target_atom_nearest['query_atom'],
        'target_nearest_target_atom': target_atom_nearest['target_atom'],
        'target_centroid_distance': _calculate_centroid_distance(antibody_ca, target_ca),
    }

def calculate_epitope_contacts(
    pdb_path: Union[str, Path],
    epitope_residues: List[str],
    antibody_chain: Union[str, List[str], Tuple[str, ...], None] = "H",
    target_chain: Union[str, List[str], Tuple[str, ...], None] = "B",
    distance_threshold: float = 8.0
) -> Tuple[int, Optional[float]]:
    """
    Backward-compatible light wrapper around the richer geometry computation.
    """
    try:
        metrics = compute_contact_geometry_metrics(
            pdb_path=pdb_path,
            epitope_residues=epitope_residues,
            antibody_chain=antibody_chain,
            target_chain=target_chain,
            epitope_contact_distance_threshold=distance_threshold,
        )
        return int(metrics.get("epitope_contact_count") or 0), metrics.get("epitope_min_distance")
    except Exception as e:
        logger.error(f"[structure_utils] Error calculating epitope contacts: {e}")
        return 0, None


def compute_contact_map(
    path: Union[str, Path],
    distance_cutoff: float = 8.0,
    max_size: int = 500
) -> Tuple[Optional[List[List[float]]], Optional[List[int]], Optional[List[str]]]:
    """
    Compute Cα-Cα distance matrix for contact map visualization.
    
    Args:
        path: Path to structure file (PDB or CIF)
        distance_cutoff: Distance cutoff for binary contact (Å), not used for distance matrix
        max_size: Maximum matrix dimension (will downsample if larger)
        
    Returns:
        Tuple of (distance_matrix, residue_numbers, chain_ids)
        - distance_matrix: 2D list of distances in Angstroms
        - residue_numbers: List of residue numbers for each row/col
        - chain_ids: List of chain IDs for each residue
        Returns (None, None, None) on error
    """
    try:
        structure = load_structure(path)
        
        # Get CA atoms for protein chains
        protein = structure[struc.filter_amino_acids(structure)]
        if len(protein) == 0:
            logger.warning(f"[structure_utils] No amino acids in {path}")
            return None, None, None
        
        ca_atoms = protein[protein.atom_name == "CA"]
        
        if len(ca_atoms) == 0:
            logger.warning(f"[structure_utils] No CA atoms in {path}")
            return None, None, None
        
        coords = ca_atoms.coord
        n_residues = len(ca_atoms)
        
        # Get residue info
        res_ids = ca_atoms.res_id.tolist() if hasattr(ca_atoms, 'res_id') else list(range(1, n_residues + 1))
        chain_ids = ca_atoms.chain_id.tolist() if hasattr(ca_atoms, 'chain_id') else ['A'] * n_residues
        
        # Compute pairwise distance matrix
        # Use broadcasting for efficiency
        diff = coords[:, np.newaxis, :] - coords[np.newaxis, :, :]
        distances = np.sqrt(np.sum(diff ** 2, axis=-1))
        
        # Downsample if too large
        if n_residues > max_size:
            step = n_residues // max_size
            indices = list(range(0, n_residues, step))[:max_size]
            distances = distances[np.ix_(indices, indices)]
            res_ids = [res_ids[i] for i in indices]
            chain_ids = [chain_ids[i] for i in indices]
        
        # Convert to list for JSON serialization
        distance_matrix = [[round(float(d), 2) for d in row] for row in distances]
        
        return distance_matrix, res_ids, chain_ids
        
    except Exception as e:
        logger.error(f"[structure_utils] Error computing contact map from {path}: {e}")
        return None, None, None
