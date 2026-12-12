"""Structural surface biophysics & electrostatics engine (Slice 4: structural_surface_v1).

Computes 3D physical surface properties on selected/medoid structures via gemmi:
- Vectorized golden-spiral Shrake-Rupley SASA (n_sphere=92, probe=1.4 A)
  accelerated via scipy.spatial.cKDTree neighbor lookup
- Screened Debye-Huckel electrostatic potential (l_B = 7.1 A,
  lambda_D = 3.04 / sqrt(I_M), head-group partial charges, evaluated at
  r_vdw + probe + 0.6 A, min distance 2.0 A, SASA-weighted per-residue ESP in kT/e)
- Whole-domain, multi-segment subdomain, and observed/custom functional patch summaries
- Molecular dipole vector & magnitude in Debye (4.8032 factor)
- Intramolecular salt bridges (<= cutoff between LYS/ARG and ASP/GLU, |i - j| > 1)
- Pairwise exposed surface charge-reversal diffs (+ <-> - at aligned positions
  with SASA >= exposed_sasa_threshold_angstrom2)
- Immutable Parquet table: residue_surface.parquet

Cross-residue / cross-job statistical distributions delegate to BioModStack
Stats Toolkit via StatsToolkitClient. When unavailable, reports
stats_toolkit_status="unavailable" cleanly with zero local statistical fallback
while preserving all physical 3D surface calculations and Parquet outputs.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Mapping, Sequence

import gemmi
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from scipy.spatial import cKDTree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from database import AnalysisRun, Design, Job
from paths import get_scientific_artifact_root, resolve_runtime_data_path
from services import stats_toolkit_client
from services.analysis_runs import load_analysis_result
from services.cohort_structural_analytics import (
    COHORT_STRUCTURAL_COMPARE_ANALYSIS,
    align_sequences_global,
    resolve_job_chain_labels,
)
from services.stats_toolkit_client import (
    STATS_TOOLKIT_UNAVAILABLE_REASON,
    StatsToolkitClient,
    StatsToolkitError,
    StatsToolkitUnavailableError,
)
from services.structural_cross_analysis import (
    FULL_PAIRWISE_MAX_JOBS,
    MAX_JOBS_PER_CROSS_ANALYSIS,
    MAX_JOBS_PER_SURFACE_ANALYSIS,
    STRUCTURAL_CROSS_ANALYSIS_V1,
    normalize_residue_crosswalk,
    normalize_subdomains,
)

STRUCTURAL_SURFACE_V1 = "structural_surface_v1"

DEFAULT_IONIC_STRENGTH_MM = 150.0
DEFAULT_SALT_BRIDGE_CUTOFF_ANGSTROM = 4.0
DEFAULT_EXPOSED_SASA_THRESHOLD_ANGSTROM2 = 20.0
DEFAULT_OBSERVED_CONTACT_MIN_PERSISTENCE = 0.5
DEFAULT_INTERFACE_DISTANCE_CUTOFF_ANGSTROM = 5.0

SHRAKE_RUPLEY_N_SPHERE = 92
SHRAKE_RUPLEY_PROBE_ANGSTROM = 1.4
ESP_SURFACE_OFFSET_ANGSTROM = 0.6
ESP_MIN_DISTANCE_ANGSTROM = 2.0
BJERRUM_LENGTH_ANGSTROM = 7.1
DEBYE_LENGTH_FACTOR = 3.04
DIPOLE_DEBYE_FACTOR = 4.8032

_STANDARD_AA_3_TO_1: dict[str, str] = {
    "ALA": "A", "ARG": "R", "ASN": "N", "ASP": "D", "CYS": "C",
    "GLN": "Q", "GLU": "E", "GLY": "G", "HIS": "H", "ILE": "I",
    "LEU": "L", "LYS": "K", "MET": "M", "PHE": "F", "PRO": "P",
    "SER": "S", "THR": "T", "TRP": "W", "TYR": "Y", "VAL": "V",
    "MSE": "M", "SEC": "U", "PYL": "O", "UNK": "X",
}

CHARGE_PH74: dict[str, float] = {
    "D": -1.0,
    "E": -1.0,
    "K": +1.0,
    "R": +1.0,
    "H": +0.1,
}

HYDROPHOBIC_AAS: frozenset[str] = frozenset("AILMFVWY")

VDW_RADII: dict[str, float] = {
    "C": 1.70,
    "N": 1.55,
    "O": 1.52,
    "S": 1.80,
    "P": 1.80,
    "H": 1.20,
}

HEAD_CHARGES: dict[tuple[str, str], float] = {
    ("ASP", "OD1"): -0.5,
    ("ASP", "OD2"): -0.5,
    ("GLU", "OE1"): -0.5,
    ("GLU", "OE2"): -0.5,
    ("LYS", "NZ"): +1.0,
    ("ARG", "NH1"): +0.5,
    ("ARG", "NH2"): +0.5,
    ("HIS", "ND1"): +0.05,
    ("HIS", "NE2"): +0.05,
}


@dataclass(frozen=True)
class ParsedSurfaceAtom:
    crop_pos: int
    res_name: str
    atom_name: str
    element: str
    coord: tuple[float, float, float]
    b_iso: float


@dataclass(frozen=True)
class ParsedSurfaceChain:
    chain_id: str
    sequence: str
    crop_positions: tuple[int, ...]
    aa_by_seq: dict[int, str]
    atoms: tuple[ParsedSurfaceAtom, ...]


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or value is None:
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _safe_float(value: Any) -> float | None:
    if not _is_finite_number(value):
        return None
    return float(value)


def _normalize_str_list(raw: Any) -> list[str]:
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
    elif isinstance(raw, Sequence):
        items = [str(item).strip() for item in raw if str(item).strip()]
    else:
        items = []
    seen: set[str] = set()
    ordered: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def _parse_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{field_name} must be an integer")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be an integer") from exc


def normalize_custom_patches(raw: Any) -> dict[str, list[int]]:
    if not raw:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("custom_patches must be a mapping of patch_name -> list[int]")
    out: dict[str, list[int]] = {}
    for raw_name in sorted(str(k).strip() for k in raw.keys() if str(k).strip()):
        vals = raw.get(raw_name)
        if not isinstance(vals, Sequence) or isinstance(vals, (str, bytes)):
            raise ValueError(f"custom_patches['{raw_name}'] must be a list of residue positions")
        cleaned = sorted({_parse_int(v, f"custom_patches['{raw_name}']") for v in vals})
        if cleaned:
            out[raw_name[:128]] = cleaned
    return out


def normalize_structural_surface_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    params = dict(raw or {})
    ordered_job_ids = _normalize_str_list(params.get("job_ids"))
    if not ordered_job_ids:
        raise ValueError("job_ids must contain at least one job ID")
    if len(ordered_job_ids) > MAX_JOBS_PER_SURFACE_ANALYSIS:
        raise ValueError(f"job_ids supports at most {MAX_JOBS_PER_SURFACE_ANALYSIS} jobs per surface analysis")

    anchor_chain = str(params.get("anchor_chain") or "A").strip()
    if not anchor_chain:
        raise ValueError("anchor_chain must be a non-empty chain ID")

    raw_cross = params.get("cross_analysis_run_id")
    cross_run_id = str(raw_cross).strip() if raw_cross is not None and str(raw_cross).strip() else None

    raw_cohort = params.get("cohort_run_id")
    cohort_run_id = str(raw_cohort).strip() if raw_cohort is not None and str(raw_cohort).strip() else None

    raw_ref = params.get("reference_job_id")
    if raw_ref is not None and str(raw_ref).strip():
        ref_job_id = str(raw_ref).strip()
        if ref_job_id not in ordered_job_ids:
            raise ValueError(f"reference_job_id '{ref_job_id}' must be one of job_ids")
    else:
        ref_job_id = ordered_job_ids[0]

    raw_ref_seq = params.get("reference_sequence")
    if raw_ref_seq is not None and str(raw_ref_seq).strip():
        ref_seq = re.sub(r"\s+", "", str(raw_ref_seq)).upper()
        if not ref_seq.isalpha():
            raise ValueError("reference_sequence must contain only amino-acid letters")
    else:
        ref_seq = None

    raw_offset = params.get("reference_numbering_offset")
    if raw_offset is None:
        ref_offset: int | None = None if (cross_run_id or cohort_run_id) else 1
    else:
        ref_offset = _parse_int(raw_offset, "reference_numbering_offset")

    raw_ref_label = params.get("reference_label")
    ref_label = str(raw_ref_label).strip()[:120] if raw_ref_label is not None and str(raw_ref_label).strip() else None

    subdomains = normalize_subdomains(params.get("subdomains"))
    custom_patches = normalize_custom_patches(params.get("custom_patches"))
    residue_crosswalk = normalize_residue_crosswalk(params.get("residue_crosswalk"))

    try:
        ionic_strength = float(params.get("ionic_strength_mM", DEFAULT_IONIC_STRENGTH_MM))
    except (TypeError, ValueError) as exc:
        raise ValueError("ionic_strength_mM must be a positive number <= 5000") from exc
    if not math.isfinite(ionic_strength) or ionic_strength <= 0.0 or ionic_strength > 5000.0:
        raise ValueError("ionic_strength_mM must be in (0, 5000]")

    try:
        sb_cutoff = float(params.get("salt_bridge_cutoff_angstrom", DEFAULT_SALT_BRIDGE_CUTOFF_ANGSTROM))
    except (TypeError, ValueError) as exc:
        raise ValueError("salt_bridge_cutoff_angstrom must be a positive number <= 15") from exc
    if not math.isfinite(sb_cutoff) or sb_cutoff <= 0.0 or sb_cutoff > 15.0:
        raise ValueError("salt_bridge_cutoff_angstrom must be in (0, 15]")

    try:
        exposed_thresh = float(
            params.get("exposed_sasa_threshold_angstrom2", DEFAULT_EXPOSED_SASA_THRESHOLD_ANGSTROM2)
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("exposed_sasa_threshold_angstrom2 must be a non-negative number <= 500") from exc
    if not math.isfinite(exposed_thresh) or exposed_thresh < 0.0 or exposed_thresh > 500.0:
        raise ValueError("exposed_sasa_threshold_angstrom2 must be in [0, 500]")

    compute_interface_comp = bool(params.get("compute_interface_complementarity", False))

    raw_rec = params.get("receptor_chain")
    receptor_chain = str(raw_rec).strip() if raw_rec is not None and str(raw_rec).strip() else None
    raw_par = params.get("partner_chain")
    partner_chain = str(raw_par).strip() if raw_par is not None and str(raw_par).strip() else None
    if receptor_chain is not None and partner_chain is not None and receptor_chain == partner_chain:
        raise ValueError("receptor_chain and partner_chain must be different chains")

    try:
        interface_cutoff = float(
            params.get("interface_distance_cutoff_angstrom", DEFAULT_INTERFACE_DISTANCE_CUTOFF_ANGSTROM)
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("interface_distance_cutoff_angstrom must be a positive number <= 20") from exc
    if not math.isfinite(interface_cutoff) or interface_cutoff <= 0.0 or interface_cutoff > 20.0:
        raise ValueError("interface_distance_cutoff_angstrom must be in (0, 20]")

    chosen = params.get('design_by_job')
    if chosen is not None and (not isinstance(chosen,dict) or set(chosen) != set(ordered_job_ids)
            or not all(isinstance(d,str) and d.strip() for d in chosen.values())):
        raise ValueError('Exact surface selection must identify one model per source job')
    return {
        **({'design_by_job':chosen} if chosen is not None else {}),
        "job_ids": sorted(ordered_job_ids),
        "anchor_chain": anchor_chain,
        "cross_analysis_run_id": cross_run_id,
        "cohort_run_id": cohort_run_id,
        "reference_job_id": ref_job_id,
        "reference_sequence": ref_seq,
        "reference_numbering_offset": ref_offset,
        "reference_label": ref_label,
        "subdomains": subdomains,
        "custom_patches": custom_patches,
        "residue_crosswalk": residue_crosswalk,
        "ionic_strength_mM": ionic_strength,
        "salt_bridge_cutoff_angstrom": sb_cutoff,
        "exposed_sasa_threshold_angstrom2": exposed_thresh,
        "compute_interface_complementarity": compute_interface_comp,
        "receptor_chain": receptor_chain,
        "partner_chain": partner_chain,
        "interface_distance_cutoff_angstrom": interface_cutoff,
    }


def _resolve_structure_path(path_str: str | None) -> Path:
    raw = Path(str(path_str or "")).expanduser()
    return resolve_runtime_data_path(raw)


def _residue_one_letter(res_name: str) -> str:
    upper = res_name.strip().upper()
    mapped = _STANDARD_AA_3_TO_1.get(upper)
    if mapped:
        return mapped
    info = gemmi.find_tabulated_residue(upper)
    code = info.one_letter_code
    if code and code.isalpha():
        return code.upper()
    return "X"


def parse_surface_chain(structure_path: Path, anchor_chain: str) -> ParsedSurfaceChain:
    """Parse all heavy protein atoms on anchor_chain via gemmi for SASA/ESP/salt-bridge math."""
    if not structure_path.exists():
        raise FileNotFoundError(f"Structure file not found: {structure_path}")
    st = gemmi.read_structure(str(structure_path))
    if len(st) == 0:
        raise ValueError(f"Structure contains no models: {structure_path}")
    model = st[0]
    chain = model.find_chain(anchor_chain)
    if chain is None:
        available = [ch.name for ch in model]
        raise ValueError(f"Anchor chain '{anchor_chain}' not found in {structure_path.name} (available: {available})")

    raw_residues: list[tuple[int, str, str, list[tuple[str, str, tuple[float, float, float], float]]]] = []
    for res in chain:
        res_upper = res.name.strip().upper()
        if res_upper not in _STANDARD_AA_3_TO_1 and not gemmi.find_tabulated_residue(res_upper).is_amino_acid():
            continue
        res_atoms: list[tuple[str, str, tuple[float, float, float], float]] = []
        for atom in res.first_conformer():
            el_name = atom.element.name.strip().upper() if atom.element else ""
            aname = atom.name.strip().upper()
            is_h = atom.is_hydrogen() or el_name == "H" or (el_name in ("", "X") and aname.startswith("H"))
            if is_h:
                continue
            element = el_name if el_name and el_name != "X" else (aname[0] if aname else "C")
            b_val = float(atom.b_iso) if math.isfinite(float(atom.b_iso)) else 0.0
            res_atoms.append(
                (aname, element, (float(atom.pos.x), float(atom.pos.y), float(atom.pos.z)), b_val)
            )
        if not res_atoms:
            continue
        raw_residues.append((int(res.seqid.num), res_upper, _residue_one_letter(res_upper), res_atoms))

    if not raw_residues:
        raise ValueError(f"Anchor chain '{anchor_chain}' has no polymer heavy atoms in {structure_path.name}")

    res_nums = [r[0] for r in raw_residues]
    use_res_num = len(set(res_nums)) == len(res_nums)

    crop_positions: list[int] = []
    seq_chars: list[str] = []
    aa_by_seq: dict[int, str] = {}
    parsed_atoms: list[ParsedSurfaceAtom] = []
    for idx, (res_num, res_upper, aa, res_atoms) in enumerate(raw_residues):
        seq_id = res_num if use_res_num else (idx + 1)
        crop_positions.append(seq_id)
        seq_chars.append(aa)
        aa_by_seq[seq_id] = aa
        for aname, element, coord, b_val in res_atoms:
            parsed_atoms.append(
                ParsedSurfaceAtom(
                    crop_pos=seq_id,
                    res_name=res_upper,
                    atom_name=aname,
                    element=element,
                    coord=coord,
                    b_iso=b_val,
                )
            )

    return ParsedSurfaceChain(
        chain_id=str(chain.name),
        sequence="".join(seq_chars),
        crop_positions=tuple(crop_positions),
        aa_by_seq=aa_by_seq,
        atoms=tuple(parsed_atoms),
    )


def list_polymer_chains(structure_path: Path) -> list[str]:
    """Return ordered polymer (amino-acid) chain IDs containing heavy atoms in model 0."""
    if not structure_path.exists():
        raise FileNotFoundError(f"Structure file not found: {structure_path}")
    st = gemmi.read_structure(str(structure_path))
    if len(st) == 0:
        raise ValueError(f"Structure contains no models: {structure_path}")
    model = st[0]
    polymer_chains: list[str] = []
    seen: set[str] = set()
    for chain in model:
        cname = str(chain.name)
        if cname in seen:
            continue
        has_heavy_aa = False
        for res in chain:
            res_upper = res.name.strip().upper()
            if res_upper not in _STANDARD_AA_3_TO_1 and not gemmi.find_tabulated_residue(res_upper).is_amino_acid():
                continue
            for atom in res.first_conformer():
                el_name = atom.element.name.strip().upper() if atom.element else ""
                aname = atom.name.strip().upper()
                is_h = atom.is_hydrogen() or el_name == "H" or (el_name in ("", "X") and aname.startswith("H"))
                if not is_h:
                    has_heavy_aa = True
                    break
            if has_heavy_aa:
                break
        if has_heavy_aa:
            seen.add(cname)
            polymer_chains.append(cname)
    return polymer_chains


def _extract_chain_charges(chain: ParsedSurfaceChain) -> tuple[np.ndarray, np.ndarray]:
    """Return (q_coords, q_vals) arrays for head-group partial charges on a parsed chain."""
    q_coords_list: list[tuple[float, float, float]] = []
    q_vals_list: list[float] = []
    for a in chain.atoms:
        q = HEAD_CHARGES.get((a.res_name, a.atom_name), 0.0)
        if q != 0.0:
            q_coords_list.append(a.coord)
            q_vals_list.append(q)
    if not q_coords_list:
        return np.empty((0, 3), dtype=np.float64), np.empty(0, dtype=np.float64)
    return np.array(q_coords_list, dtype=np.float64), np.array(q_vals_list, dtype=np.float64)


def _evaluate_debye_huckel_esp(
    points: np.ndarray,
    q_coords: np.ndarray,
    q_vals: np.ndarray,
    *,
    lam_d: float,
) -> np.ndarray:
    """Evaluate screened Debye-Huckel electrostatic potential (kT/e) at 3D points."""
    n_pts = int(points.shape[0])
    if n_pts == 0:
        return np.empty(0, dtype=np.float64)
    if q_coords.shape[0] == 0:
        return np.zeros(n_pts, dtype=np.float64)
    l_b = BJERRUM_LENGTH_ANGSTROM
    if n_pts <= 512:
        dq = points[:, None, :] - q_coords[None, :, :]
        rq = np.maximum(np.sqrt(np.sum(dq * dq, axis=2)), ESP_MIN_DISTANCE_ANGSTROM)
        return np.sum((l_b * q_vals[None, :] / rq) * np.exp(-rq / lam_d), axis=1)
    out = np.empty(n_pts, dtype=np.float64)
    for start in range(0, n_pts, 512):
        end = min(start + 512, n_pts)
        dq = points[start:end, None, :] - q_coords[None, :, :]
        rq = np.maximum(np.sqrt(np.sum(dq * dq, axis=2)), ESP_MIN_DISTANCE_ANGSTROM)
        out[start:end] = np.sum((l_b * q_vals[None, :] / rq) * np.exp(-rq / lam_d), axis=1)
    return out


def debye_length_angstrom(ionic_strength_mM: float = DEFAULT_IONIC_STRENGTH_MM) -> float:
    """Compute Debye screening length lambda_D = 3.04 / sqrt(I_M) in Angstroms (7.85 A at 150 mM)."""
    ionic_m = float(ionic_strength_mM) / 1000.0
    if ionic_m <= 0.0:
        raise ValueError("ionic_strength_mM must be positive")
    return DEBYE_LENGTH_FACTOR / math.sqrt(ionic_m)


def _golden_spiral_unit_sphere(n_sphere: int = SHRAKE_RUPLEY_N_SPHERE) -> np.ndarray:
    idx = np.arange(n_sphere, dtype=np.float64)
    golden = (1.0 + math.sqrt(5.0)) / 2.0
    theta = 2.0 * math.pi * idx / golden
    phi = np.arccos(1.0 - 2.0 * (idx + 0.5) / float(n_sphere))
    return np.stack(
        [np.sin(phi) * np.cos(theta), np.sin(phi) * np.sin(theta), np.cos(phi)],
        axis=1,
    )


def compute_sasa_esp_and_dipole(
    chain: ParsedSurfaceChain,
    *,
    ionic_strength_mM: float = DEFAULT_IONIC_STRENGTH_MM,
    n_sphere: int = SHRAKE_RUPLEY_N_SPHERE,
    probe_angstrom: float = SHRAKE_RUPLEY_PROBE_ANGSTROM,
) -> tuple[dict[int, float], dict[int, float], np.ndarray, float]:
    """Compute Shrake-Rupley SASA, screened Debye-Huckel ESP (kT/e), and dipole (Debye).

    Uses scipy.spatial.cKDTree for exact neighbor discovery, reproducing the
    golden-spiral Shrake-Rupley SASA and screened Coulomb ESP formulation
    (l_B = 7.1 A, lambda_D = 3.04 / sqrt(I_M), probe = 1.4 A, offset = +0.6 A,
    r_min = 2.0 A).
    """
    atoms = chain.atoms
    if not atoms:
        return {}, {}, np.zeros(3, dtype=np.float64), 0.0

    coords = np.array([a.coord for a in atoms], dtype=np.float64)
    radii = np.array([VDW_RADII.get(a.element, 1.70) + float(probe_angstrom) for a in atoms], dtype=np.float64)
    seqs = np.array([a.crop_pos for a in atoms], dtype=np.int64)
    unit_pts = _golden_spiral_unit_sphere(n_sphere)

    q_coords, q_vals = _extract_chain_charges(chain)
    has_charges = bool(q_coords.shape[0] > 0)

    lam_d = debye_length_angstrom(ionic_strength_mM)

    tree = cKDTree(coords)
    max_radius = float(np.max(radii))
    neighbor_lists = tree.query_ball_tree(tree, r=2.0 * max_radius)

    res_sasa: dict[int, float] = {int(cp): 0.0 for cp in chain.crop_positions}
    res_esp_sum: dict[int, float] = defaultdict(float)
    res_esp_w: dict[int, float] = defaultdict(float)

    n_atoms = len(atoms)
    for i in range(n_atoms):
        cand = neighbor_lists[i]
        if len(cand) > 1:
            cand_arr = np.asarray([j for j in cand if j != i], dtype=np.int64)
            dv = coords[cand_arr] - coords[i]
            d2_atoms = np.sum(dv * dv, axis=1)
            r_sum = radii[i] + radii[cand_arr]
            nbrs = cand_arr[d2_atoms < (r_sum * r_sum)]
        else:
            nbrs = np.empty(0, dtype=np.int64)

        pts = coords[i] + radii[i] * unit_pts
        if nbrs.size > 0:
            d_pts = pts[:, None, :] - coords[nbrs][None, :, :]
            d2 = np.sum(d_pts * d_pts, axis=2)
            r2 = (radii[nbrs] ** 2)[None, :]
            exposed = np.all(d2 >= r2, axis=1)
        else:
            exposed = np.ones(n_sphere, dtype=bool)

        n_exp = int(np.sum(exposed))
        if n_exp == 0:
            continue

        area_pt = 4.0 * math.pi * (radii[i] ** 2) / float(n_sphere)
        area = n_exp * area_pt
        seq_i = int(seqs[i])
        res_sasa[seq_i] = res_sasa.get(seq_i, 0.0) + area

        if has_charges:
            exp_pts = coords[i] + (radii[i] + ESP_SURFACE_OFFSET_ANGSTROM) * unit_pts[exposed]
            phi_pts = _evaluate_debye_huckel_esp(exp_pts, q_coords, q_vals, lam_d=lam_d)
            res_esp_sum[seq_i] += float(np.sum(phi_pts)) * area_pt
            res_esp_w[seq_i] += area
        else:
            res_esp_w[seq_i] += area

    res_esp: dict[int, float] = {
        seq_i: (res_esp_sum[seq_i] / res_esp_w[seq_i] if res_esp_w.get(seq_i, 0.0) > 0.0 else 0.0)
        for seq_i in res_sasa.keys()
    }

    com = np.sum(coords, axis=0) / float(n_atoms)
    if has_charges:
        dip_vec = np.sum((q_coords - com) * q_vals[:, None], axis=0) * DIPOLE_DEBYE_FACTOR
        dip_mag = float(np.linalg.norm(dip_vec))
    else:
        dip_vec = np.zeros(3, dtype=np.float64)
        dip_mag = 0.0

    return res_sasa, res_esp, dip_vec, dip_mag


def find_salt_bridges(
    chain: ParsedSurfaceChain,
    *,
    cutoff_angstrom: float = DEFAULT_SALT_BRIDGE_CUTOFF_ANGSTROM,
    crop_to_canon: Mapping[int, int] | None = None,
) -> list[dict[str, Any]]:
    """Detect intramolecular salt bridges (<= cutoff_angstrom, |seq_p - seq_n| > 1)."""
    pos_atoms: dict[tuple[int, str], list[np.ndarray]] = defaultdict(list)
    neg_atoms: dict[tuple[int, str], list[np.ndarray]] = defaultdict(list)
    for atom in chain.atoms:
        if (atom.res_name == "LYS" and atom.atom_name == "NZ") or (
            atom.res_name == "ARG" and atom.atom_name in ("NH1", "NH2", "NE")
        ):
            pos_atoms[(atom.crop_pos, _residue_one_letter(atom.res_name))].append(
                np.array(atom.coord, dtype=np.float64)
            )
        elif (atom.res_name == "ASP" and atom.atom_name in ("OD1", "OD2")) or (
            atom.res_name == "GLU" and atom.atom_name in ("OE1", "OE2")
        ):
            neg_atoms[(atom.crop_pos, _residue_one_letter(atom.res_name))].append(
                np.array(atom.coord, dtype=np.float64)
            )

    cutoff = float(cutoff_angstrom)
    c2h = crop_to_canon or {}
    bridges: list[dict[str, Any]] = []
    for (sp, ap), p_pts in sorted(pos_atoms.items()):
        for (sn, an), n_pts in sorted(neg_atoms.items()):
            if abs(sp - sn) <= 1:
                continue
            md = min(float(np.linalg.norm(p - n)) for p in p_pts for n in n_pts)
            if md <= cutoff:
                bridges.append({
                    "pos_crop_pos": int(sp),
                    "pos_canonical_pos": int(c2h[sp]) if sp in c2h else None,
                    "pos_aa": ap,
                    "neg_crop_pos": int(sn),
                    "neg_canonical_pos": int(c2h[sn]) if sn in c2h else None,
                    "neg_aa": an,
                    "min_distance_angstrom": round(md, 3),
                })
    return bridges


def _collect_salt_bridge_atoms(
    chain: ParsedSurfaceChain,
) -> tuple[dict[tuple[int, str], list[np.ndarray]], dict[tuple[int, str], list[np.ndarray]]]:
    pos_atoms: dict[tuple[int, str], list[np.ndarray]] = defaultdict(list)
    neg_atoms: dict[tuple[int, str], list[np.ndarray]] = defaultdict(list)
    for atom in chain.atoms:
        if (atom.res_name == "LYS" and atom.atom_name == "NZ") or (
            atom.res_name == "ARG" and atom.atom_name in ("NH1", "NH2", "NE")
        ):
            pos_atoms[(atom.crop_pos, _residue_one_letter(atom.res_name))].append(
                np.array(atom.coord, dtype=np.float64)
            )
        elif (atom.res_name == "ASP" and atom.atom_name in ("OD1", "OD2")) or (
            atom.res_name == "GLU" and atom.atom_name in ("OE1", "OE2")
        ):
            neg_atoms[(atom.crop_pos, _residue_one_letter(atom.res_name))].append(
                np.array(atom.coord, dtype=np.float64)
            )
    return pos_atoms, neg_atoms


def find_interchain_salt_bridges(
    receptor: ParsedSurfaceChain,
    partner: ParsedSurfaceChain,
    *,
    cutoff_angstrom: float = DEFAULT_SALT_BRIDGE_CUTOFF_ANGSTROM,
) -> list[dict[str, Any]]:
    """Detect inter-chain salt bridges (<= cutoff_angstrom) between receptor and partner chains."""
    rec_pos, rec_neg = _collect_salt_bridge_atoms(receptor)
    par_pos, par_neg = _collect_salt_bridge_atoms(partner)
    cutoff = float(cutoff_angstrom)
    bridges: list[dict[str, Any]] = []
    for (sr, ar), r_pts in sorted(rec_pos.items()):
        for (sp, ap), p_pts in sorted(par_neg.items()):
            md = min(float(np.linalg.norm(r - p)) for r in r_pts for p in p_pts)
            if md <= cutoff:
                bridges.append({
                    "receptor_crop_pos": int(sr),
                    "receptor_aa": ar,
                    "partner_crop_pos": int(sp),
                    "partner_aa": ap,
                    "polarity": "receptor_pos_partner_neg",
                    "min_distance_angstrom": round(md, 3),
                })
    for (sr, ar), r_pts in sorted(rec_neg.items()):
        for (sp, ap), p_pts in sorted(par_pos.items()):
            md = min(float(np.linalg.norm(r - p)) for r in r_pts for p in p_pts)
            if md <= cutoff:
                bridges.append({
                    "receptor_crop_pos": int(sr),
                    "receptor_aa": ar,
                    "partner_crop_pos": int(sp),
                    "partner_aa": ap,
                    "polarity": "receptor_neg_partner_pos",
                    "min_distance_angstrom": round(md, 3),
                })
    return bridges


def compute_interface_esp_complementarity(
    structure_path: Path,
    *,
    receptor_chain: str | None = None,
    partner_chain: str | None = None,
    interface_distance_cutoff_angstrom: float = DEFAULT_INTERFACE_DISTANCE_CUTOFF_ANGSTROM,
    ionic_strength_mM: float = DEFAULT_IONIC_STRENGTH_MM,
    salt_bridge_cutoff_angstrom: float = DEFAULT_SALT_BRIDGE_CUTOFF_ANGSTROM,
) -> dict[str, Any]:
    """Compute protein-family-agnostic inter-chain interface electrostatic complementarity.

    Reuses the Debye-Huckel screened ESP formulation (l_B = 7.1 A, lambda_D = 3.04 / sqrt(I_M),
    r_min = 2.0 A) on nearest cross-chain interface atom pairs within
    interface_distance_cutoff_angstrom. Returns status='monomer_no_interface' with None
    metrics for monomeric structures without raising an error.
    """
    cutoff = float(interface_distance_cutoff_angstrom)
    polymer_chains = list_polymer_chains(structure_path)

    def _empty_result(
        status: str,
        *,
        rec_id: str | None,
        par_id: str | None,
        sb_count: int | None = None,
    ) -> dict[str, Any]:
        return {
            "status": status,
            "receptor_chain": rec_id,
            "partner_chain": par_id,
            "available_polymer_chains": list(polymer_chains),
            "interface_distance_cutoff_angstrom": cutoff,
            "n_interface_pairs": 0,
            "n_receptor_interface_residues": 0,
            "n_partner_interface_residues": 0,
            "receptor_interface_net_charge": None,
            "partner_interface_net_charge": None,
            "pearson_r": None,
            "cosine_similarity": None,
            "opposing_charge_fraction": None,
            "net_charge_product": None,
            "interface_salt_bridge_count": sb_count,
            "delta_vs_reference": None,
        }

    if len(polymer_chains) < 2:
        return _empty_result(
            "monomer_no_interface",
            rec_id=receptor_chain or (polymer_chains[0] if polymer_chains else None),
            par_id=partner_chain,
            sb_count=None,
        )

    if receptor_chain is None and partner_chain is None:
        rec_id: str | None = polymer_chains[0]
        par_id: str | None = polymer_chains[1]
    elif receptor_chain is not None and partner_chain is None:
        rec_id = receptor_chain
        par_id = next((c for c in polymer_chains if c != rec_id), None)
    elif receptor_chain is None and partner_chain is not None:
        par_id = partner_chain
        rec_id = next((c for c in polymer_chains if c != par_id), None)
    else:
        rec_id = receptor_chain
        par_id = partner_chain

    if rec_id is None or par_id is None or rec_id == par_id or rec_id not in polymer_chains or par_id not in polymer_chains:
        return _empty_result("chain_not_found", rec_id=rec_id, par_id=par_id, sb_count=None)

    rec_chain = parse_surface_chain(structure_path, rec_id)
    par_chain = parse_surface_chain(structure_path, par_id)

    rec_coords = np.array([a.coord for a in rec_chain.atoms], dtype=np.float64)
    par_coords = np.array([a.coord for a in par_chain.atoms], dtype=np.float64)
    if rec_coords.shape[0] == 0 or par_coords.shape[0] == 0:
        return _empty_result("no_interface_contacts", rec_id=rec_id, par_id=par_id, sb_count=0)

    rec_tree = cKDTree(rec_coords)
    par_tree = cKDTree(par_coords)
    rec_dists, rec_nn = par_tree.query(rec_coords, distance_upper_bound=cutoff + 1e-9)
    par_dists, par_nn = rec_tree.query(par_coords, distance_upper_bound=cutoff + 1e-9)

    pair_set: set[tuple[int, int]] = set()
    for i in range(rec_coords.shape[0]):
        d_val = float(rec_dists[i])
        if math.isfinite(d_val) and d_val <= cutoff:
            pair_set.add((i, int(rec_nn[i])))
    for j in range(par_coords.shape[0]):
        d_val = float(par_dists[j])
        if math.isfinite(d_val) and d_val <= cutoff:
            pair_set.add((int(par_nn[j]), j))

    pairs = sorted(pair_set)
    if not pairs:
        return _empty_result("no_interface_contacts", rec_id=rec_id, par_id=par_id, sb_count=0)

    lam_d = debye_length_angstrom(ionic_strength_mM)
    rec_q_coords, rec_q_vals = _extract_chain_charges(rec_chain)
    par_q_coords, par_q_vals = _extract_chain_charges(par_chain)

    rec_idx = np.array([p[0] for p in pairs], dtype=np.int64)
    par_idx = np.array([p[1] for p in pairs], dtype=np.int64)

    phi_rec = _evaluate_debye_huckel_esp(rec_coords[rec_idx], rec_q_coords, rec_q_vals, lam_d=lam_d)
    phi_par = _evaluate_debye_huckel_esp(par_coords[par_idx], par_q_coords, par_q_vals, lam_d=lam_d)

    pearson_r: float | None = None
    if phi_rec.size >= 2:
        rc = phi_rec - float(np.mean(phi_rec))
        pc = phi_par - float(np.mean(phi_par))
        denom_r = float(np.linalg.norm(rc) * np.linalg.norm(pc))
        if denom_r > 1e-12:
            r_val = float(np.dot(rc, pc) / denom_r)
            pearson_r = round(max(-1.0, min(1.0, r_val)), 6)

    cosine_sim: float | None = None
    if phi_rec.size >= 1:
        denom_cos = float(np.linalg.norm(phi_rec) * np.linalg.norm(phi_par))
        if denom_cos > 1e-12:
            c_val = float(np.dot(phi_rec, phi_par) / denom_cos)
            cosine_sim = round(max(-1.0, min(1.0, c_val)), 6)

    opp_mask = ((phi_rec > 1e-9) & (phi_par < -1e-9)) | ((phi_rec < -1e-9) & (phi_par > 1e-9))
    opp_frac = round(float(np.mean(opp_mask)), 6)

    rec_if_res = sorted({rec_chain.atoms[i].crop_pos for i, _ in pairs})
    par_if_res = sorted({par_chain.atoms[j].crop_pos for _, j in pairs})
    rec_net_q = sum(CHARGE_PH74.get(rec_chain.aa_by_seq.get(cp, "X"), 0.0) for cp in rec_if_res)
    par_net_q = sum(CHARGE_PH74.get(par_chain.aa_by_seq.get(cp, "X"), 0.0) for cp in par_if_res)
    net_q_prod = round(float(rec_net_q * par_net_q), 4)

    inter_sbs = find_interchain_salt_bridges(
        rec_chain,
        par_chain,
        cutoff_angstrom=salt_bridge_cutoff_angstrom,
    )

    return {
        "status": "computed",
        "receptor_chain": rec_id,
        "partner_chain": par_id,
        "available_polymer_chains": list(polymer_chains),
        "interface_distance_cutoff_angstrom": cutoff,
        "n_interface_pairs": len(pairs),
        "n_receptor_interface_residues": len(rec_if_res),
        "n_partner_interface_residues": len(par_if_res),
        "receptor_interface_net_charge": round(float(rec_net_q), 4),
        "partner_interface_net_charge": round(float(par_net_q), 4),
        "pearson_r": pearson_r,
        "cosine_similarity": cosine_sim,
        "opposing_charge_fraction": opp_frac,
        "net_charge_product": net_q_prod,
        "interface_salt_bridge_count": len(inter_sbs),
        "delta_vs_reference": None,
    }


def _in_ranges(pos: int, ranges: Sequence[Sequence[int]]) -> bool:
    for start, end in ranges:
        if start <= pos <= end:
            return True
    return False


def _subdomain_for_pos(pos: int | None, subdomains: Sequence[Mapping[str, Any]]) -> str | None:
    if pos is None:
        return None
    for sub in subdomains:
        if _in_ranges(pos, sub["ranges"]):
            return str(sub["name"])
    return None


def _summarize_region(
    chain: ParsedSurfaceChain,
    res_sasa: Mapping[int, float],
    res_esp: Mapping[int, float],
    crop_to_canon: Mapping[int, int],
    *,
    canonical_filter: set[int] | None,
    exposed_threshold: float,
) -> dict[str, Any]:
    tot_sasa = 0.0
    pos_sasa = 0.0
    neg_sasa = 0.0
    hyd_sasa = 0.0
    net_q_all = 0.0
    net_q_exp = 0.0
    esp_num = 0.0
    esp_den = 0.0
    res_count = 0
    exp_res_count = 0

    for cp in chain.crop_positions:
        hp = crop_to_canon.get(cp)
        if canonical_filter is not None and hp not in canonical_filter:
            continue
        res_count += 1
        area = float(res_sasa.get(cp, 0.0))
        aa = chain.aa_by_seq.get(cp, "X")
        q = CHARGE_PH74.get(aa, 0.0)
        net_q_all += q
        tot_sasa += area
        if area >= exposed_threshold:
            net_q_exp += q
            exp_res_count += 1
        if q > 0.5:
            pos_sasa += area
        elif q < -0.5:
            neg_sasa += area
        if aa in HYDROPHOBIC_AAS:
            hyd_sasa += area
        if area > 0.0 and cp in res_esp:
            esp_num += float(res_esp[cp]) * area
            esp_den += area

    return {
        "sasa": round(tot_sasa, 2),
        "exposed_net_charge": round(net_q_exp, 2),
        "total_net_charge": round(net_q_all, 2),
        "pos_sasa": round(pos_sasa, 2),
        "neg_sasa": round(neg_sasa, 2),
        "hydrophobic_sasa": round(hyd_sasa, 2),
        "mean_esp_kTe": round(esp_num / esp_den, 4) if esp_den > 0.0 else 0.0,
        "residue_count": res_count,
        "exposed_residue_count": exp_res_count,
    }


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_immutable_parquet(target_path: Path, table: pa.Table) -> dict[str, Any]:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if target_path.exists():
        return {
            "path": str(target_path.resolve()),
            "sha256": _sha256_file(target_path),
            "rows": int(pq.ParquetFile(target_path).metadata.num_rows),
        }
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target_path.name}.", suffix=".tmp", dir=str(target_path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        pq.write_table(table, tmp_path, compression="zstd")
        os.chmod(tmp_path, 0o444)
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            try:
                os.chmod(tmp_path, 0o600)
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return {
        "path": str(target_path.resolve()),
        "sha256": _sha256_file(target_path),
        "rows": int(table.num_rows),
    }


def _write_surface_parquet(
    cache_key: str,
    residue_rows: list[dict[str, Any]],
    interface_rows: list[dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    artifact_dir = get_scientific_artifact_root() / "by-id" / f"surface-{cache_key}"
    artifact_dir.mkdir(parents=True, exist_ok=True)

    schema = pa.schema([
        ("job_id", pa.string()),
        ("job_name", pa.string()),
        ("design_id", pa.string()),
        ("crop_pos", pa.int64()),
        ("canonical_pos", pa.int64()),
        ("canonical_label", pa.string()),
        ("aa", pa.string()),
        ("charge_ph74", pa.float64()),
        ("is_hydrophobic", pa.bool_()),
        ("sasa_angstrom2", pa.float64()),
        ("is_exposed", pa.bool_()),
        ("esp_kTe", pa.float64()),
        ("subdomain", pa.string()),
        ("patches", pa.string()),
    ])
    table = pa.Table.from_pydict(
        {field.name: [row.get(field.name) for row in residue_rows] for field in schema},
        schema=schema,
    )
    artifacts: dict[str, dict[str, Any]] = {
        "residue_surface": _write_immutable_parquet(artifact_dir / "residue_surface.parquet", table),
    }
    if interface_rows is not None:
        ic_schema = pa.schema([
            ("job_id", pa.string()),
            ("job_name", pa.string()),
            ("design_id", pa.string()),
            ("is_reference", pa.bool_()),
            ("status", pa.string()),
            ("receptor_chain", pa.string()),
            ("partner_chain", pa.string()),
            ("interface_distance_cutoff_angstrom", pa.float64()),
            ("n_interface_pairs", pa.int64()),
            ("n_receptor_interface_residues", pa.int64()),
            ("n_partner_interface_residues", pa.int64()),
            ("receptor_interface_net_charge", pa.float64()),
            ("partner_interface_net_charge", pa.float64()),
            ("pearson_r", pa.float64()),
            ("cosine_similarity", pa.float64()),
            ("opposing_charge_fraction", pa.float64()),
            ("net_charge_product", pa.float64()),
            ("interface_salt_bridge_count", pa.int64()),
            ("delta_vs_reference", pa.float64()),
        ])
        ic_table = pa.Table.from_pydict(
            {field.name: [row.get(field.name) for row in interface_rows] for field in ic_schema},
            schema=ic_schema,
        )
        artifacts["interface_complementarity"] = _write_immutable_parquet(
            artifact_dir / "interface_complementarity.parquet",
            ic_table,
        )
    return artifacts


def _design_plddt_sort_key(design: Design) -> tuple[Any, ...]:
    def _num(val: Any) -> tuple[int, float]:
        fv = _safe_float(val)
        return (1, fv) if fv is not None else (0, -1e9)

    return (
        _num(design.plddt_overall),
        _num(design.ptm),
        _num(design.conf_score),
        _num(design.iptm),
        str(design.id),
    )


async def compute_structural_surface_selection_signature(
    session: AsyncSession,
    normalized_params: dict[str, Any],
) -> str:
    """Compute deterministic SHA-256 selection_signature for structural surface analytics."""
    job_ids = list(normalized_params["job_ids"])
    jobs_rows = list(
        (await session.execute(select(Job).where(Job.id.in_(job_ids)).order_by(Job.id.asc()))).scalars().all()
    )
    design_rows = list(
        (
            await session.execute(
                select(
                    Design.id,
                    Design.job_id,
                    Design.name,
                    Design.pdb_path,
                    Design.plddt_overall,
                    Design.ptm,
                    Design.conf_score,
                )
                .where(Design.job_id.in_(job_ids))
                .order_by(Design.job_id.asc(), Design.id.asc())
            )
        ).all()
    )

    design_fps: list[dict[str, Any]] = []
    for row in design_rows:
        if normalized_params.get('design_by_job') and normalized_params['design_by_job'][row.job_id]!=row.id:
            continue
        pdb_path = _resolve_structure_path(row.pdb_path)
        if pdb_path.exists():
            st = pdb_path.stat()
            file_fp: dict[str, Any] = {"exists": True, "size": int(st.st_size), "mtime_ns": int(st.st_mtime_ns)}
        else:
            file_fp = {"exists": False, "path": str(pdb_path)}
        design_fps.append({
            "id": str(row.id),
            "job_id": str(row.job_id),
            "name": str(row.name),
            "file": file_fp,
            "plddt_overall": _safe_float(row.plddt_overall),
            "ptm": _safe_float(row.ptm),
            "conf_score": _safe_float(row.conf_score),
        })

    if normalized_params.get('design_by_job') and len(design_fps)!=len(job_ids):
        raise ValueError('An exact surface model is missing or belongs to another job')
    linked_sigs: dict[str, str | None] = {}
    for key in ("cross_analysis_run_id", "cohort_run_id"):
        rid = normalized_params.get(key)
        if rid:
            run_row = (await session.execute(select(AnalysisRun).where(AnalysisRun.id == str(rid)))).scalar_one_or_none()
            linked_sigs[key] = f"{run_row.id}:{run_row.cache_key}:{run_row.status}" if run_row is not None else None
        else:
            linked_sigs[key] = None

    payload = {
        "analysis_type": STRUCTURAL_SURFACE_V1,
        "params": normalized_params,
        "linked_runs": linked_sigs,
        "jobs": [
            {"id": str(j.id), "name": str(j.name), "chain_labels": resolve_job_chain_labels(j)}
            for j in jobs_rows
        ],
        "designs": design_fps,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _empty_stats_toolkit_block(status: str = "unavailable", reason: str | None = None) -> dict[str, Any]:
    return {
        "status": status,
        "reason": reason,
        "tools_invoked": [],
        "runs": {},
        "descriptive_columns": {},
    }


def _record_tool_invoked(block: dict[str, Any], tool_id: str) -> None:
    if tool_id not in block["tools_invoked"]:
        block["tools_invoked"].append(tool_id)


def _format_descriptive_summary(col: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(col, Mapping):
        return None
    count_raw = col.get("count")
    count = int(count_raw) if _is_finite_number(count_raw) else None
    return {
        "count": count,
        "mean": _safe_float(col.get("mean")),
        "std": _safe_float(col.get("std")),
        "median": _safe_float(col.get("median")),
        "q1": _safe_float(col.get("q1")),
        "q3": _safe_float(col.get("q3")),
        "iqr": _safe_float(col.get("iqr")),
        "min": _safe_float(col.get("min")),
        "max": _safe_float(col.get("max")),
    }


async def _load_cross_analysis_context(
    session: AsyncSession,
    cross_run_id: str | None,
) -> dict[str, Any]:
    if not cross_run_id:
        return {}
    run = (await session.execute(select(AnalysisRun).where(AnalysisRun.id == str(cross_run_id)))).scalar_one_or_none()
    if run is None or run.analysis_type != STRUCTURAL_CROSS_ANALYSIS_V1:
        raise ValueError(
            f"Linked cross_analysis_run_id '{cross_run_id}' not found or is not a structural_cross_analysis_v1 run"
        )
    if run.status != "completed":
        raise ValueError(f"Linked cross_analysis_run_id '{cross_run_id}' is not completed (status={run.status})")
    result = load_analysis_result(run)
    if not isinstance(result, Mapping):
        return {}
    medoids_by_job: dict[str, str] = {}
    for entry in (result.get("jobs") or []):
        if isinstance(entry, Mapping) and entry.get("job_id") and entry.get("medoid_design_id"):
            medoids_by_job[str(entry["job_id"])] = str(entry["medoid_design_id"])
    return {
        "medoids_by_job": medoids_by_job,
        "config": dict(result.get("config") or {}) if isinstance(result.get("config"), Mapping) else {},
    }


async def _load_cohort_observed_patches(
    session: AsyncSession,
    cohort_run_id: str | None,
    anchor_chain: str,
    *,
    min_persistence: float = DEFAULT_OBSERVED_CONTACT_MIN_PERSISTENCE,
) -> dict[str, Any]:
    """Import observed contact patches (>= 50% persistence per partner) & canonical axis from cohort_run_id."""
    if not cohort_run_id:
        return {"observed_patches": {}, "patch_meta": {}, "config": {}, "cohort_ref_chain": None}
    run = (await session.execute(select(AnalysisRun).where(AnalysisRun.id == str(cohort_run_id)))).scalar_one_or_none()
    if run is None or run.analysis_type != COHORT_STRUCTURAL_COMPARE_ANALYSIS:
        raise ValueError(
            f"Linked cohort_run_id '{cohort_run_id}' not found or is not a cohort_structural_compare_v1 run"
        )
    if run.status != "completed":
        raise ValueError(f"Linked cohort_run_id '{cohort_run_id}' is not completed (status={run.status})")
    result = load_analysis_result(run)
    if not isinstance(result, Mapping):
        return {"observed_patches": {}, "patch_meta": {}, "config": {}, "cohort_ref_chain": None}

    cfg = dict(result.get("config") or {}) if isinstance(result.get("config"), Mapping) else {}
    runs_entries = [r for r in (result.get("runs") or []) if isinstance(r, Mapping)]
    contacts = [c for c in (result.get("contacts") or []) if isinstance(c, Mapping)]

    partner_by_run_id: dict[str, str] = {}
    for r in runs_entries:
        jid = str(r.get("job_id") or "")
        if not jid:
            continue
        partner_ch = str(r.get("partner_chain") or "").strip()
        chain_labels = r.get("chain_labels") if isinstance(r.get("chain_labels"), Mapping) else {}
        partner_lbl = str(chain_labels.get(partner_ch) or "").strip() if partner_ch else ""
        if not partner_lbl:
            partner_lbl = str(r.get("job_name") or jid).strip()
        partner_by_run_id[jid] = partner_lbl

    partner_positions: dict[str, set[int]] = defaultdict(set)
    for ct in contacts:
        apos_raw = ct.get("aligned_pos")
        if apos_raw is None:
            continue
        apos = int(apos_raw)
        per_run = ct.get("per_run") if isinstance(ct.get("per_run"), Mapping) else {}
        for jid, cell in per_run.items():
            if not isinstance(cell, Mapping):
                continue
            pers = _safe_float(cell.get("persistence"))
            if pers is not None and pers >= min_persistence:
                partner_lbl = partner_by_run_id.get(str(jid), str(jid))
                partner_positions[partner_lbl].add(apos)

    observed_patches: dict[str, list[int]] = {}
    patch_meta: dict[str, dict[str, Any]] = {}
    for partner_lbl in sorted(partner_positions.keys()):
        positions = sorted(partner_positions[partner_lbl])
        if not positions:
            continue
        patch_name = f"observed:{partner_lbl}"
        observed_patches[patch_name] = positions
        patch_meta[patch_name] = {
            "name": patch_name,
            "source": "cohort_observed",
            "partner_label": partner_lbl,
            "cohort_run_id": str(cohort_run_id),
            "min_persistence": min_persistence,
            "positions": positions,
        }

    cohort_ref_chain: ParsedSurfaceChain | None = None
    ref_entry = next((r for r in runs_entries if r.get("is_reference")), None)
    if ref_entry and ref_entry.get("representative_design_id"):
        rep_did = str(ref_entry["representative_design_id"])
        rep_design = (await session.execute(select(Design).where(Design.id == rep_did))).scalar_one_or_none()
        if rep_design is not None and rep_design.pdb_path:
            try:
                cohort_ref_chain = parse_surface_chain(
                    _resolve_structure_path(rep_design.pdb_path),
                    str(cfg.get("anchor_chain") or anchor_chain),
                )
            except Exception:
                cohort_ref_chain = None

    return {
        "observed_patches": observed_patches,
        "patch_meta": patch_meta,
        "config": cfg,
        "cohort_ref_chain": cohort_ref_chain,
    }


def _build_reference_axis_map(
    ref_chain: ParsedSurfaceChain,
    *,
    reference_sequence: str | None,
    reference_numbering_offset: int,
    reference_label: str | None,
) -> dict[int, tuple[int, str]]:
    axis: dict[int, tuple[int, str]] = {}
    if reference_sequence:
        pairs = align_sequences_global(reference_sequence, ref_chain.sequence)
        for c_idx, r_idx in pairs:
            canon_pos = int(reference_numbering_offset) + int(c_idx)
            aa = reference_sequence[c_idx]
            lbl = f"{reference_label}:{aa}{canon_pos}" if reference_label else f"{aa}{canon_pos}"
            axis[r_idx] = (canon_pos, lbl)
        return axis

    crop_pos = list(ref_chain.crop_positions)
    unique_positive = len(set(crop_pos)) == len(crop_pos) and all(p > 0 for p in crop_pos)
    for r_idx, seq_id in enumerate(crop_pos):
        canon_pos = int(seq_id) if unique_positive else (int(reference_numbering_offset) + r_idx)
        aa = ref_chain.aa_by_seq.get(seq_id, "X")
        lbl = f"{reference_label}:{aa}{canon_pos}" if reference_label else f"{aa}{canon_pos}"
        axis[r_idx] = (canon_pos, lbl)
    return axis


async def compute_structural_surface(
    session: AsyncSession,
    *,
    selection_signature: str,
    params: dict[str, Any],
    cache_key: str,
    bms_run_id: str,
    client: StatsToolkitClient | None = None,
) -> tuple[dict[str, Any], dict[str, Any], None, dict[str, Any] | None]:
    """Execute surface biophysics & electrostatics analysis for selected jobs."""
    cfg = normalize_structural_surface_params(params)
    job_ids: list[str] = list(cfg["job_ids"])
    anchor_chain: str = str(cfg["anchor_chain"])
    cross_run_id: str | None = cfg["cross_analysis_run_id"]
    cohort_run_id: str | None = cfg["cohort_run_id"]
    reference_job_id: str = str(cfg["reference_job_id"])
    reference_sequence: str | None = cfg["reference_sequence"]
    raw_ref_offset: int | None = cfg["reference_numbering_offset"]
    reference_label: str | None = cfg["reference_label"]
    subdomains: list[dict[str, Any]] = list(cfg["subdomains"])
    custom_patches: dict[str, list[int]] = dict(cfg["custom_patches"])
    residue_crosswalk: dict[str, dict[str, int]] | None = cfg["residue_crosswalk"]
    ionic_strength_mM: float = float(cfg["ionic_strength_mM"])
    sb_cutoff: float = float(cfg["salt_bridge_cutoff_angstrom"])
    exposed_thresh: float = float(cfg["exposed_sasa_threshold_angstrom2"])
    compute_interface_comp: bool = bool(cfg.get("compute_interface_complementarity", False))
    req_receptor_chain: str | None = cfg.get("receptor_chain")
    req_partner_chain: str | None = cfg.get("partner_chain")
    interface_cutoff: float = float(
        cfg.get("interface_distance_cutoff_angstrom", DEFAULT_INTERFACE_DISTANCE_CUTOFF_ANGSTROM)
    )

    cross_ctx = await _load_cross_analysis_context(session, cross_run_id)
    cohort_ctx = await _load_cohort_observed_patches(session, cohort_run_id, anchor_chain)

    # Inherit optional alignment metadata from linked runs if not explicitly supplied
    cross_cfg = cross_ctx.get("config") if isinstance(cross_ctx.get("config"), Mapping) else {}
    cohort_cfg = cohort_ctx.get("config") if isinstance(cohort_ctx.get("config"), Mapping) else {}
    if not subdomains and cross_cfg.get("subdomains"):
        subdomains = normalize_subdomains(cross_cfg["subdomains"])
    if residue_crosswalk is None and cross_cfg.get("residue_crosswalk"):
        residue_crosswalk = normalize_residue_crosswalk(cross_cfg["residue_crosswalk"])
    if reference_sequence is None:
        reference_sequence = cross_cfg.get("reference_sequence") or cohort_cfg.get("reference_sequence")
    if reference_label is None:
        reference_label = cross_cfg.get("reference_label") or cohort_cfg.get("reference_label")
    if raw_ref_offset is None:
        inherited_off = cross_cfg.get("reference_numbering_offset")
        if inherited_off is None:
            inherited_off = cohort_cfg.get("reference_numbering_offset")
        reference_numbering_offset = int(inherited_off) if inherited_off is not None else 1
    else:
        reference_numbering_offset = int(raw_ref_offset)

    ordered_job_ids = [reference_job_id] + [jid for jid in job_ids if jid != reference_job_id]

    jobs_rows = list((await session.execute(select(Job).where(Job.id.in_(ordered_job_ids)))).scalars().all())
    jobs_by_id = {str(j.id): j for j in jobs_rows}
    missing_jobs = [jid for jid in ordered_job_ids if jid not in jobs_by_id]
    if missing_jobs:
        raise ValueError(f"Jobs not found: {', '.join(missing_jobs)}")

    design_query = (
        select(Design)
        .options(
            defer(Design.pae_matrix, raiseload=True),
            defer(Design.stability_data, raiseload=True),
            defer(Design.residue_plddt, raiseload=True),
            defer(Design.chain_metrics, raiseload=True),
        )
        .where(Design.job_id.in_(ordered_job_ids))
        .order_by(Design.job_id.asc(), Design.id.asc())
    )
    all_designs = list((await session.execute(design_query)).scalars().all())
    designs_by_job: dict[str, list[Design]] = defaultdict(list)
    for d in all_designs:
        designs_by_job[str(d.job_id)].append(d)

    medoids_from_cross: dict[str, str] = dict(cross_ctx.get("medoids_by_job") or {})

    # Pick representative design per job (cross_analysis medoid if linked, else top pLDDT)
    selected_design_by_job: dict[str, Design] = {}
    selection_source_by_job: dict[str, str] = {}
    parsed_chain_by_job: dict[str, ParsedSurfaceChain] = {}

    for jid in ordered_job_ids:
        job_designs = designs_by_job.get(jid, [])
        if not job_designs:
            raise ValueError(f"Job '{jid}' has no designs")
        chosen: Design | None = None
        source_lbl = "top_plddt"
        med_did = medoids_from_cross.get(jid)
        if cfg.get('design_by_job'):
            exact = cfg['design_by_job'][jid]
            chosen = next((d for d in job_designs if d.id==exact),None)
            if chosen is None:
                raise ValueError('Requested surface model is unavailable')
            source_lbl = 'explicit_design'
        elif med_did:
            chosen = next((d for d in job_designs if str(d.id) == med_did), None)
            if chosen is not None:
                source_lbl = "cross_analysis_medoid"
        if chosen is None:
            chosen = max(job_designs, key=_design_plddt_sort_key)
            source_lbl = "top_plddt"
        selected_design_by_job[jid] = chosen
        selection_source_by_job[jid] = source_lbl
        parsed_chain_by_job[jid] = parse_surface_chain(_resolve_structure_path(chosen.pdb_path), anchor_chain)

    # Canonical numbering mapping per job
    axis_ref_chain: ParsedSurfaceChain = (
        cohort_ctx["cohort_ref_chain"]
        if isinstance(cohort_ctx.get("cohort_ref_chain"), ParsedSurfaceChain)
        else parsed_chain_by_job[reference_job_id]
    )
    ref_axis = _build_reference_axis_map(
        axis_ref_chain,
        reference_sequence=reference_sequence,
        reference_numbering_offset=reference_numbering_offset,
        reference_label=reference_label,
    )

    crop_to_canon: dict[str, dict[int, int]] = {}
    canon_to_crop: dict[str, dict[int, int]] = {}
    canon_label_by_pos: dict[int, str] = {}

    for jid in ordered_job_ids:
        job_name = str(jobs_by_id[jid].name or jid)
        chain = parsed_chain_by_job[jid]
        c2h: dict[int, int] = {}
        h2c: dict[int, int] = {}

        explicit_cw: dict[str, int] | None = None
        if residue_crosswalk:
            explicit_cw = residue_crosswalk.get(jid) or residue_crosswalk.get(job_name)

        if explicit_cw:
            for crop_str, canon_pos in explicit_cw.items():
                cp = int(crop_str)
                hp = int(canon_pos)
                if cp in chain.aa_by_seq:
                    c2h[cp] = hp
                    h2c.setdefault(hp, cp)
                    aa = chain.aa_by_seq.get(cp, "X")
                    if hp not in canon_label_by_pos:
                        canon_label_by_pos[hp] = f"{reference_label}:{aa}{hp}" if reference_label else f"{aa}{hp}"
        elif reference_sequence:
            pairs = align_sequences_global(reference_sequence, chain.sequence)
            for c_idx, q_idx in pairs:
                cp = chain.crop_positions[q_idx]
                hp = int(reference_numbering_offset) + int(c_idx)
                aa = reference_sequence[c_idx]
                c2h[cp] = hp
                h2c.setdefault(hp, cp)
                if hp not in canon_label_by_pos:
                    canon_label_by_pos[hp] = f"{reference_label}:{aa}{hp}" if reference_label else f"{aa}{hp}"
        else:
            pairs = align_sequences_global(axis_ref_chain.sequence, chain.sequence)
            for r_idx, q_idx in pairs:
                axis_entry = ref_axis.get(r_idx)
                if axis_entry is None:
                    continue
                hp, lbl = axis_entry
                cp = chain.crop_positions[q_idx]
                c2h[cp] = hp
                h2c.setdefault(hp, cp)
                if hp not in canon_label_by_pos:
                    canon_label_by_pos[hp] = lbl

        crop_to_canon[jid] = c2h
        canon_to_crop[jid] = h2c

    # Combine observed contact patches (>= 50% persistence) + custom patches
    all_patches: dict[str, set[int]] = {}
    patch_definitions: dict[str, dict[str, Any]] = {}
    for pname, pos_list in (cohort_ctx.get("observed_patches") or {}).items():
        all_patches[pname] = set(pos_list)
        patch_definitions[pname] = dict((cohort_ctx.get("patch_meta") or {}).get(pname, {"name": pname, "source": "cohort_observed", "positions": list(pos_list)}))
    for pname, pos_list in custom_patches.items():
        all_patches[pname] = set(pos_list)
        patch_definitions[pname] = {
            "name": pname,
            "source": "custom",
            "positions": list(pos_list),
        }

    # Build subdomain position sets (multi-segment intervals)
    subdomain_pos_sets: dict[str, set[int]] = {}
    for sub in subdomains:
        s_name = str(sub["name"])
        s_set: set[int] = set()
        for start, end in sub["ranges"]:
            s_set.update(range(int(start), int(end) + 1))
        subdomain_pos_sets[s_name] = s_set

    # Compute SASA, Debye-Huckel ESP, dipole, salt bridges, and region summaries per job
    lam_d = debye_length_angstrom(ionic_strength_mM)
    sasa_by_job: dict[str, dict[int, float]] = {}
    esp_by_job: dict[str, dict[int, float]] = {}
    jobs_output: list[dict[str, Any]] = []
    residue_parquet_rows: list[dict[str, Any]] = []
    summary_columns: dict[str, list[float]] = {}

    for jid in ordered_job_ids:
        job = jobs_by_id[jid]
        job_name = str(job.name or jid)
        design = selected_design_by_job[jid]
        chain = parsed_chain_by_job[jid]
        c2h = crop_to_canon[jid]

        res_sasa, res_esp, dip_vec, dip_mag = compute_sasa_esp_and_dipole(
            chain,
            ionic_strength_mM=ionic_strength_mM,
        )
        sasa_by_job[jid] = res_sasa
        esp_by_job[jid] = res_esp

        bridges = find_salt_bridges(chain, cutoff_angstrom=sb_cutoff, crop_to_canon=c2h)

        whole_summary = _summarize_region(
            chain,
            res_sasa,
            res_esp,
            c2h,
            canonical_filter=None,
            exposed_threshold=exposed_thresh,
        )
        subdomain_summaries: dict[str, dict[str, Any]] = {}
        for sub in subdomains:
            s_name = str(sub["name"])
            subdomain_summaries[s_name] = {
                "name": s_name,
                "ranges": sub["ranges"],
                **_summarize_region(
                    chain,
                    res_sasa,
                    res_esp,
                    c2h,
                    canonical_filter=subdomain_pos_sets[s_name],
                    exposed_threshold=exposed_thresh,
                ),
            }

        patch_summaries: dict[str, dict[str, Any]] = {}
        for pname in sorted(all_patches.keys()):
            patch_summaries[pname] = {
                "name": pname,
                "source": patch_definitions[pname]["source"],
                **_summarize_region(
                    chain,
                    res_sasa,
                    res_esp,
                    c2h,
                    canonical_filter=all_patches[pname],
                    exposed_threshold=exposed_thresh,
                ),
            }

        sasa_vals_job: list[float] = []
        esp_vals_job: list[float] = []
        for cp in chain.crop_positions:
            hp = c2h.get(cp)
            aa = chain.aa_by_seq.get(cp, "X")
            q = float(CHARGE_PH74.get(aa, 0.0))
            area = float(res_sasa.get(cp, 0.0))
            esp_v = float(res_esp.get(cp, 0.0))
            is_exp = area >= exposed_thresh
            sasa_vals_job.append(area)
            if area > 0.0:
                esp_vals_job.append(esp_v)
            lbl = canon_label_by_pos.get(hp, f"{aa}{hp}") if hp is not None else f"{aa}{cp}"
            matched_patches = sorted(pname for pname, pset in all_patches.items() if hp is not None and hp in pset)
            residue_parquet_rows.append({
                "job_id": jid,
                "job_name": job_name,
                "design_id": str(design.id),
                "crop_pos": int(cp),
                "canonical_pos": int(hp) if hp is not None else None,
                "canonical_label": lbl,
                "aa": aa,
                "charge_ph74": q,
                "is_hydrophobic": aa in HYDROPHOBIC_AAS,
                "sasa_angstrom2": round(area, 4),
                "is_exposed": is_exp,
                "esp_kTe": round(esp_v, 6),
                "subdomain": _subdomain_for_pos(hp, subdomains),
                "patches": ",".join(matched_patches),
            })

        if sasa_vals_job:
            summary_columns[f"sasa::{jid}"] = sasa_vals_job
        if esp_vals_job:
            summary_columns[f"esp_kTe::{jid}"] = esp_vals_job

        jobs_output.append({
            "job_id": jid,
            "job_name": job_name,
            "chain_labels": resolve_job_chain_labels(job),
            "anchor_chain": anchor_chain,
            "is_reference": bool(jid == reference_job_id),
            "design_id": str(design.id),
            "design_name": str(design.name),
            "design_selection_source": selection_source_by_job[jid],
            "design_plddt": _safe_float(design.plddt_overall),
            "residue_count": len(chain.crop_positions),
            "heavy_atom_count": len(chain.atoms),
            "whole_domain": whole_summary,
            "subdomains": subdomain_summaries,
            "patches": patch_summaries,
            "dipole_vector_debye": [round(float(v), 3) for v in dip_vec.tolist()],
            "dipole_magnitude_debye": round(dip_mag, 2),
            "salt_bridges": bridges,
            "salt_bridge_count": len(bridges),
            "sasa_distribution": None,
            "esp_distribution": None,
        })

    if len(jobs_output) >= 2:
        summary_columns["cohort::whole_sasa"] = [float(j["whole_domain"]["sasa"]) for j in jobs_output]
        summary_columns["cohort::whole_mean_esp_kTe"] = [float(j["whole_domain"]["mean_esp_kTe"]) for j in jobs_output]
        summary_columns["cohort::dipole_magnitude_debye"] = [float(j["dipole_magnitude_debye"]) for j in jobs_output]
        summary_columns["cohort::salt_bridge_count"] = [float(j["salt_bridge_count"]) for j in jobs_output]

    # Pairwise exposed charge-reversal diffs (+ <-> - at aligned canonical positions where SASA >= exposed_thresh)
    # Full all-pairs up to FULL_PAIRWISE_MAX_JOBS; O(N) reference-vs-each above that so up to 500 jobs scale cleanly.
    pairwise_mode = "all_pairs" if len(ordered_job_ids) <= FULL_PAIRWISE_MAX_JOBS else "reference_vs_each"
    outer_range = range(len(ordered_job_ids)) if pairwise_mode == "all_pairs" else range(1)
    pairwise_charge_diffs: list[dict[str, Any]] = []
    for idx_a in outer_range:
        for idx_b in range(idx_a + 1, len(ordered_job_ids)):
            jid_a = ordered_job_ids[idx_a]
            jid_b = ordered_job_ids[idx_b]
            chain_a = parsed_chain_by_job[jid_a]
            chain_b = parsed_chain_by_job[jid_b]
            h2c_a = canon_to_crop[jid_a]
            h2c_b = canon_to_crop[jid_b]
            common_pos = sorted(set(h2c_a.keys()) & set(h2c_b.keys()))

            reversals: list[dict[str, Any]] = []
            exposed_shifts: list[dict[str, Any]] = []
            for hp in common_pos:
                cp_a = h2c_a[hp]
                cp_b = h2c_b[hp]
                aa_a = chain_a.aa_by_seq.get(cp_a, "X")
                aa_b = chain_b.aa_by_seq.get(cp_b, "X")
                q_a = CHARGE_PH74.get(aa_a, 0.0)
                q_b = CHARGE_PH74.get(aa_b, 0.0)
                s_a = float(sasa_by_job[jid_a].get(cp_a, 0.0))
                s_b = float(sasa_by_job[jid_b].get(cp_b, 0.0))
                if max(s_a, s_b) < exposed_thresh:
                    continue
                dq = q_b - q_a
                if abs(dq) < 0.9:
                    continue
                e_a = float(esp_by_job[jid_a].get(cp_a, 0.0))
                e_b = float(esp_by_job[jid_b].get(cp_b, 0.0))
                is_rev = bool((q_a > 0.5 and q_b < -0.5) or (q_a < -0.5 and q_b > 0.5))
                entry = {
                    "canonical_pos": int(hp),
                    "canonical_label": canon_label_by_pos.get(hp, str(hp)),
                    "subdomain": _subdomain_for_pos(hp, subdomains),
                    "aa_a": aa_a,
                    "aa_b": aa_b,
                    "charge_a": round(q_a, 2),
                    "charge_b": round(q_b, 2),
                    "delta_charge": round(dq, 2),
                    "sasa_a": round(s_a, 2),
                    "sasa_b": round(s_b, 2),
                    "esp_a_kTe": round(e_a, 4),
                    "esp_b_kTe": round(e_b, 4),
                    "delta_esp_kTe": round(e_b - e_a, 4),
                    "is_full_reversal": is_rev,
                }
                exposed_shifts.append(entry)
                if is_rev:
                    reversals.append(entry)

            compact_shifts = (
                sorted(exposed_shifts, key=lambda x: (-abs(float(x.get("delta_q", 0.0))), -abs(float(x.get("delta_esp_kTe", 0.0)))))[:40]
                if pairwise_mode == "reference_vs_each" and len(exposed_shifts) > 40
                else exposed_shifts
            )
            pairwise_charge_diffs.append({
                "job_a_id": jid_a,
                "job_a_name": str(jobs_by_id[jid_a].name or jid_a),
                "job_b_id": jid_b,
                "job_b_name": str(jobs_by_id[jid_b].name or jid_b),
                "n_common_canonical": len(common_pos),
                "n_exposed_charge_shifts": len(exposed_shifts),
                "n_full_reversals": len(reversals),
                "reversals": reversals,
                "exposed_shifts": compact_shifts,
            })

    # Optional R5: Inter-chain interface electrostatic complementarity & paralog delta-complementarity
    interface_complementarity_rows: list[dict[str, Any]] | None = None
    if compute_interface_comp:
        interface_complementarity_rows = []
        for jid in ordered_job_ids:
            job = jobs_by_id[jid]
            job_name = str(job.name or jid)
            design = selected_design_by_job[jid]
            ic = compute_interface_esp_complementarity(
                _resolve_structure_path(design.pdb_path),
                receptor_chain=req_receptor_chain,
                partner_chain=req_partner_chain,
                interface_distance_cutoff_angstrom=interface_cutoff,
                ionic_strength_mM=ionic_strength_mM,
                salt_bridge_cutoff_angstrom=sb_cutoff,
            )
            interface_complementarity_rows.append({
                "job_id": jid,
                "job_name": job_name,
                "design_id": str(design.id),
                "is_reference": bool(jid == reference_job_id),
                **ic,
            })

        ref_ic = next((e for e in interface_complementarity_rows if e["job_id"] == reference_job_id), None)
        ref_r = ref_ic.get("pearson_r") if ref_ic is not None else None
        for entry in interface_complementarity_rows:
            cur_r = entry.get("pearson_r")
            if cur_r is not None and ref_r is not None:
                entry["delta_vs_reference"] = round(float(cur_r) - float(ref_r), 6)
            else:
                entry["delta_vs_reference"] = None

        for col_key, field_name in (
            ("cohort::interface_pearson_r", "pearson_r"),
            ("cohort::interface_cosine_similarity", "cosine_similarity"),
            ("cohort::interface_opposing_charge_fraction", "opposing_charge_fraction"),
            ("cohort::interface_net_charge_product", "net_charge_product"),
            ("cohort::interface_salt_bridge_count", "interface_salt_bridge_count"),
            ("cohort::interface_delta_vs_reference", "delta_vs_reference"),
        ):
            vals = [float(e[field_name]) for e in interface_complementarity_rows if _is_finite_number(e.get(field_name))]
            if vals:
                summary_columns[col_key] = vals

    # Write immutable residue_surface.parquet (and optional interface_complementarity.parquet)
    parquet_artifacts = _write_surface_parquet(
        cache_key,
        residue_parquet_rows,
        interface_rows=interface_complementarity_rows,
    )

    # Delegate distribution summaries to BioModStack Stats Toolkit
    active_client = client if client is not None else stats_toolkit_client.get_stats_toolkit_client()
    st_block = _empty_stats_toolkit_block(status="ready", reason=None)
    idem_prefix = f"bms:surface:{bms_run_id}"
    primary_stats_run: dict[str, Any] | None = None
    partial_errors: list[str] = []
    toolkit_unavailable = False
    workspace_id: str | None = None

    try:
        workspace_id = active_client.resolve_workspace_id()
    except StatsToolkitUnavailableError:
        toolkit_unavailable = True
        st_block = _empty_stats_toolkit_block(status="unavailable", reason=STATS_TOOLKIT_UNAVAILABLE_REASON)
    except StatsToolkitError as exc:
        toolkit_unavailable = True
        st_block = _empty_stats_toolkit_block(status="unavailable", reason=str(exc))

    desc_cols_out: dict[str, dict[str, Any]] = {}
    if not toolkit_unavailable and workspace_id is not None:
        # 1. Zero-copy Parquet overall descriptive.summary (with inline fallback)
        surf_path = Path(parquet_artifacts["residue_surface"]["path"])
        surf_sha = str(parquet_artifacts["residue_surface"]["sha256"])
        if residue_parquet_rows:
            inline_overall = {
                "columns": {
                    "sasa_angstrom2": [float(r["sasa_angstrom2"]) for r in residue_parquet_rows],
                    "esp_kTe": [float(r["esp_kTe"]) for r in residue_parquet_rows],
                },
                "histogram_bins": 10,
                "shared_bins": False,
            }
            try:
                run_ref, _overall_out = active_client.run_tool_on_local_parquet(
                    "descriptive.summary",
                    local_path=surf_path,
                    dataset_name=f"surface-{cache_key[:12]}-residues",
                    column_bindings={"columns": ["sasa_angstrom2", "esp_kTe"]},
                    parameters={"histogram_bins": 10, "shared_bins": False},
                    inline_fallback_payload=inline_overall,
                    workspace_id=workspace_id,
                    expected_sha256=surf_sha,
                    idempotency_key=f"{idem_prefix}:desc_overall",
                )
                _record_tool_invoked(st_block, "descriptive.summary")
                st_block["runs"]["descriptive_overall"] = run_ref
                primary_stats_run = run_ref
            except StatsToolkitUnavailableError:
                toolkit_unavailable = True
                st_block = _empty_stats_toolkit_block(status="unavailable", reason=STATS_TOOLKIT_UNAVAILABLE_REASON)
                primary_stats_run = None
            except StatsToolkitError as exc:
                partial_errors.append(f"descriptive.summary(overall): {exc}")

        # 2. Per-job & cohort descriptive.summary
        if summary_columns and not toolkit_unavailable:
            try:
                run_ref, desc_out = active_client.run_tool(
                    workspace_id,
                    "descriptive.summary",
                    {
                        "columns": summary_columns,
                        "histogram_bins": 10,
                        "shared_bins": False,
                    },
                    idempotency_key=f"{idem_prefix}:desc_by_job",
                )
                _record_tool_invoked(st_block, "descriptive.summary")
                st_block["runs"]["descriptive_by_job"] = run_ref
                if primary_stats_run is None:
                    primary_stats_run = run_ref
                cols_map = desc_out.get("columns") if isinstance(desc_out.get("columns"), Mapping) else {}
                for k, v in cols_map.items():
                    if isinstance(v, Mapping):
                        desc_cols_out[str(k)] = dict(v)
            except StatsToolkitUnavailableError:
                if not st_block["tools_invoked"]:
                    toolkit_unavailable = True
                    st_block = _empty_stats_toolkit_block(
                        status="unavailable", reason=STATS_TOOLKIT_UNAVAILABLE_REASON
                    )
                    primary_stats_run = None
                else:
                    partial_errors.append("descriptive.summary(by_job): unavailable")
            except StatsToolkitError as exc:
                partial_errors.append(f"descriptive.summary(by_job): {exc}")

        # 3. Optional zero-copy Parquet interface_complementarity descriptive.summary (with inline fallback)
        if (
            not toolkit_unavailable
            and interface_complementarity_rows
            and "interface_complementarity" in parquet_artifacts
        ):
            inline_ic_cols: dict[str, list[float]] = {}
            for col_name in (
                "pearson_r",
                "cosine_similarity",
                "opposing_charge_fraction",
                "net_charge_product",
                "interface_salt_bridge_count",
                "delta_vs_reference",
            ):
                vals = [float(r[col_name]) for r in interface_complementarity_rows if _is_finite_number(r.get(col_name))]
                if vals:
                    inline_ic_cols[col_name] = vals
            if inline_ic_cols:
                ic_path = Path(parquet_artifacts["interface_complementarity"]["path"])
                ic_sha = str(parquet_artifacts["interface_complementarity"]["sha256"])
                try:
                    run_ref, _ic_out = active_client.run_tool_on_local_parquet(
                        "descriptive.summary",
                        local_path=ic_path,
                        dataset_name=f"surface-{cache_key[:12]}-interface",
                        column_bindings={"columns": list(inline_ic_cols.keys())},
                        parameters={"histogram_bins": 10, "shared_bins": False},
                        inline_fallback_payload={
                            "columns": inline_ic_cols,
                            "histogram_bins": 10,
                            "shared_bins": False,
                        },
                        workspace_id=workspace_id,
                        expected_sha256=ic_sha,
                        idempotency_key=f"{idem_prefix}:desc_interface",
                    )
                    _record_tool_invoked(st_block, "descriptive.summary")
                    st_block["runs"]["interface_complementarity"] = run_ref
                    if primary_stats_run is None:
                        primary_stats_run = run_ref
                except StatsToolkitUnavailableError:
                    if not st_block["tools_invoked"]:
                        toolkit_unavailable = True
                        st_block = _empty_stats_toolkit_block(
                            status="unavailable", reason=STATS_TOOLKIT_UNAVAILABLE_REASON
                        )
                        primary_stats_run = None
                    else:
                        partial_errors.append("descriptive.summary(interface): unavailable")
                except StatsToolkitError as exc:
                    partial_errors.append(f"descriptive.summary(interface): {exc}")

    st_block["descriptive_columns"] = desc_cols_out
    for job_entry in jobs_output:
        jid = str(job_entry["job_id"])
        job_entry["sasa_distribution"] = _format_descriptive_summary(desc_cols_out.get(f"sasa::{jid}"))
        job_entry["esp_distribution"] = _format_descriptive_summary(desc_cols_out.get(f"esp_kTe::{jid}"))

    if toolkit_unavailable:
        st_block["status"] = "unavailable"
        st_block["reason"] = st_block.get("reason") or STATS_TOOLKIT_UNAVAILABLE_REASON
    elif not st_block["tools_invoked"]:
        st_block["status"] = "unavailable" if partial_errors else "not_applicable"
        st_block["reason"] = "; ".join(partial_errors) if partial_errors else None
    elif partial_errors:
        st_block["status"] = "partial"
        st_block["reason"] = "; ".join(partial_errors[:5])
    else:
        st_block["status"] = "ready"
        st_block["reason"] = None

    # Compact per-canonical-position surface track (cap inline JSON to 48 jobs; full cohort is in residue_surface.parquet)
    track_job_ids = ordered_job_ids[:48] if len(ordered_job_ids) > 48 else ordered_job_ids
    all_canon_positions = sorted({hp for jid in track_job_ids for hp in canon_to_crop[jid].keys()})
    residue_surface_track: list[dict[str, Any]] = []
    for hp in all_canon_positions:
        per_job_sasa: dict[str, float] = {}
        per_job_esp: dict[str, float] = {}
        per_job_aa: dict[str, str] = {}
        for jid in track_job_ids:
            cp = canon_to_crop[jid].get(hp)
            if cp is None:
                continue
            per_job_sasa[jid] = round(float(sasa_by_job[jid].get(cp, 0.0)), 2)
            per_job_esp[jid] = round(float(esp_by_job[jid].get(cp, 0.0)), 4)
            per_job_aa[jid] = parsed_chain_by_job[jid].aa_by_seq.get(cp, "X")
        residue_surface_track.append({
            "canonical_pos": int(hp),
            "canonical_label": canon_label_by_pos.get(hp, str(hp)),
            "subdomain": _subdomain_for_pos(hp, subdomains),
            "per_job_aa": per_job_aa,
            "per_job_sasa": per_job_sasa,
            "per_job_esp_kTe": per_job_esp,
        })

    physics_constants = {
        "n_sphere": SHRAKE_RUPLEY_N_SPHERE,
        "probe_angstrom": SHRAKE_RUPLEY_PROBE_ANGSTROM,
        "esp_surface_offset_angstrom": ESP_SURFACE_OFFSET_ANGSTROM,
        "esp_min_distance_angstrom": ESP_MIN_DISTANCE_ANGSTROM,
        "bjerrum_length_angstrom": BJERRUM_LENGTH_ANGSTROM,
        "ionic_strength_mM": ionic_strength_mM,
        "debye_length_angstrom": round(lam_d, 4),
        "salt_bridge_cutoff_angstrom": sb_cutoff,
        "exposed_sasa_threshold_angstrom2": exposed_thresh,
    }

    full_result: dict[str, Any] = {
        "selection_signature": selection_signature,
        "config": cfg,
        "pairwise_mode": pairwise_mode,
        "physics": physics_constants,
        "patch_definitions": patch_definitions,
        "jobs": jobs_output,
        "pairwise_charge_diffs": pairwise_charge_diffs,
        "residue_surface": residue_surface_track,
        "interface_complementarity": interface_complementarity_rows,
        "parquet_artifacts": parquet_artifacts,
        "stats_toolkit_status": st_block["status"],
        "stats_toolkit": st_block,
    }
    summary_payload: dict[str, Any] = {
        "selection_signature": selection_signature,
        "job_ids": ordered_job_ids,
        "reference_job_id": reference_job_id,
        "pairwise_mode": pairwise_mode,
        "n_jobs": len(jobs_output),
        "n_patches": len(patch_definitions),
        "n_pairs": len(pairwise_charge_diffs),
        "debye_length_angstrom": round(lam_d, 4),
        "stats_toolkit_status": st_block["status"],
        "tools_invoked": list(st_block["tools_invoked"]),
        "parquet_artifacts": parquet_artifacts,
    }
    return full_result, summary_payload, None, primary_stats_run


def format_structural_surface_response(
    full_result: Mapping[str, Any] | None,
    *,
    run_id: str,
    status: str,
    cache_hit: bool,
    selection_signature: str,
    config: Mapping[str, Any],
    error_message: str | None = None,
) -> dict[str, Any]:
    if not isinstance(full_result, Mapping):
        default_st = "pending" if status in {"queued", "running"} else "unavailable"
        return {
            "run_id": run_id,
            "status": status,
            "cache_hit": bool(cache_hit),
            "selection_signature": selection_signature,
            "error_message": error_message,
            "config": dict(config),
            "pairwise_mode": "all_pairs",
            "physics": {},
            "patch_definitions": {},
            "jobs": [],
            "pairwise_charge_diffs": [],
            "residue_surface": [],
            "interface_complementarity": None,
            "parquet_artifacts": {},
            "stats_toolkit_status": default_st,
            "stats_toolkit": _empty_stats_toolkit_block(status=default_st, reason=error_message),
        }

    st_block = dict(full_result.get("stats_toolkit") or _empty_stats_toolkit_block())
    return {
        "run_id": run_id,
        "status": status,
        "cache_hit": bool(cache_hit),
        "selection_signature": str(full_result.get("selection_signature") or selection_signature),
        "error_message": error_message,
        "config": dict(full_result.get("config") or config),
        "pairwise_mode": str(full_result.get("pairwise_mode") or "all_pairs"),
        "physics": dict(full_result.get("physics") or {}),
        "patch_definitions": dict(full_result.get("patch_definitions") or {}),
        "jobs": list(full_result.get("jobs") or []),
        "pairwise_charge_diffs": list(full_result.get("pairwise_charge_diffs") or []),
        "residue_surface": list(full_result.get("residue_surface") or []),
        "interface_complementarity": (
            list(full_result["interface_complementarity"])
            if full_result.get("interface_complementarity") is not None
            else None
        ),
        "parquet_artifacts": dict(full_result.get("parquet_artifacts") or {}),
        "stats_toolkit_status": str(full_result.get("stats_toolkit_status") or st_block.get("status") or "unavailable"),
        "stats_toolkit": st_block,
    }


__all__ = [
    "BJERRUM_LENGTH_ANGSTROM",
    "CHARGE_PH74",
    "DEBYE_LENGTH_FACTOR",
    "DIPOLE_DEBYE_FACTOR",
    "HEAD_CHARGES",
    "HYDROPHOBIC_AAS",
    "STRUCTURAL_SURFACE_V1",
    "VDW_RADII",
    "ParsedSurfaceAtom",
    "ParsedSurfaceChain",
    "DEFAULT_INTERFACE_DISTANCE_CUTOFF_ANGSTROM",
    "compute_interface_esp_complementarity",
    "compute_sasa_esp_and_dipole",
    "compute_structural_surface",
    "compute_structural_surface_selection_signature",
    "debye_length_angstrom",
    "find_interchain_salt_bridges",
    "find_salt_bridges",
    "list_polymer_chains",
    "format_structural_surface_response",
    "normalize_custom_patches",
    "normalize_structural_surface_params",
    "parse_surface_chain",
]
