"""Cross-model / cross-job structural comparison engine (Slice 3: structural_cross_analysis_v1).

Computes 3D structural geometry via gemmi:
- Within-job pairwise Ca RMSD matrices (n x n)
- Per-residue Ca RMSF aligned to each job's geometric medoid
- Medoid-to-medoid pairwise comparisons: sequence identity %, rigid-core RMSD,
  multi-segment per-subdomain Kabsch RMSD, inter-subdomain hinge rotation angle
  & COM shift, contiguous Ca shift peaks, and aligned 4x4 Kabsch transforms
- Custom pocket Ca-Ca widths across ensembles
- Per-medoid backbone H-bond (O(i)-N(i+4) <= 3.55 A) helix spans
- Immutable Parquet tables (rmsf.parquet, within_rmsd.parquet)

ALL cross-model statistical summaries (within-ensemble RMSD summaries, pocket
width summaries) and medoid selection / clustering (n >= 3) are delegated to
BioModStack Stats Toolkit via StatsToolkitClient. No local statistical math or
fallback approximations are performed when Stats Toolkit is unavailable.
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
    format_model_display_label,
    kabsch_superpose,
    parse_seed_and_sample,
    resolve_job_chain_labels,
)
from services.conformational_mapping.bioemu2_rmsf import compute_kabsch_rmsf
from services.stats_toolkit_client import (
    STATS_TOOLKIT_UNAVAILABLE_REASON,
    StatsToolkitClient,
    StatsToolkitError,
    StatsToolkitUnavailableError,
    translate_local_parquet_path,
)
from services.structure_utils import detect_helix_spans_hbond

STRUCTURAL_CROSS_ANALYSIS_V1 = "structural_cross_analysis_v1"
DEFAULT_RIGID_CORE_PLDDT_CUTOFF = 80.0
DEFAULT_SHIFT_PEAK_THRESHOLD_ANGSTROM = 1.5
DEFAULT_CONTACT_DISTANCE_CUTOFF_ANGSTROM = 4.5
DEFAULT_SALT_BRIDGE_CUTOFF_ANGSTROM = 4.0
MAX_JOBS_PER_CROSS_ANALYSIS = 250
MAX_JOBS_PER_SURFACE_ANALYSIS = 500
FULL_PAIRWISE_MAX_JOBS = 24

_ACIDIC_SALT_BRIDGE_ATOMS: dict[str, frozenset[str]] = {
    "ASP": frozenset({"OD1", "OD2"}),
    "GLU": frozenset({"OE1", "OE2"}),
}
_BASIC_SALT_BRIDGE_ATOMS: dict[str, frozenset[str]] = {
    "LYS": frozenset({"NZ"}),
    "ARG": frozenset({"NH1", "NH2", "NE"}),
    "HIS": frozenset({"ND1", "NE2"}),
}

_IDENTITY_4X4: list[float] = [
    1.0, 0.0, 0.0, 0.0,
    0.0, 1.0, 0.0, 0.0,
    0.0, 0.0, 1.0, 0.0,
    0.0, 0.0, 0.0, 1.0,
]

_STANDARD_AA_3_TO_1: dict[str, str] = {
    "ALA": "A", "ARG": "R", "ASN": "N", "ASP": "D", "CYS": "C",
    "GLN": "Q", "GLU": "E", "GLY": "G", "HIS": "H", "ILE": "I",
    "LEU": "L", "LYS": "K", "MET": "M", "PHE": "F", "PRO": "P",
    "SER": "S", "THR": "T", "TRP": "W", "TYR": "Y", "VAL": "V",
    "MSE": "M", "SEC": "U", "PYL": "O", "UNK": "X",
}


@dataclass(frozen=True)
class ParsedBackboneChain:
    chain_id: str
    sequence: str
    crop_positions: tuple[int, ...]
    ca_by_seq: dict[int, np.ndarray]
    n_by_seq: dict[int, np.ndarray]
    o_by_seq: dict[int, np.ndarray]
    aa_by_seq: dict[int, str]
    plddt_by_seq: dict[int, float]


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


def normalize_subdomains(raw: Any) -> list[dict[str, Any]]:
    if not raw:
        return []
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise ValueError("subdomains must be a list of {name, ranges} definitions")
    normalized: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValueError("each subdomain entry must be an object with 'name' and 'ranges'")
        name = str(item.get("name") or "").strip()[:64]
        if not name:
            raise ValueError("subdomain name must be non-empty")
        if name in seen_names:
            raise ValueError(f"duplicate subdomain name: '{name}'")
        seen_names.add(name)
        raw_ranges = item.get("ranges")
        if not isinstance(raw_ranges, Sequence) or isinstance(raw_ranges, (str, bytes)) or not raw_ranges:
            raise ValueError(f"subdomain '{name}' must define at least one [start, end] range")
        parsed_ranges: list[list[int]] = []
        for rng in raw_ranges:
            if not isinstance(rng, Sequence) or isinstance(rng, (str, bytes)) or len(rng) != 2:
                raise ValueError(f"subdomain '{name}' ranges must be [start, end] pairs")
            start = _parse_int(rng[0], f"subdomain '{name}' range start")
            end = _parse_int(rng[1], f"subdomain '{name}' range end")
            if start > end:
                raise ValueError(f"subdomain '{name}' has inverted interval [{start}, {end}]")
            parsed_ranges.append([start, end])
        parsed_ranges.sort(key=lambda pair: (pair[0], pair[1]))
        normalized.append({"name": name, "ranges": parsed_ranges})
    return normalized


def normalize_exclude_ranges(raw: Any) -> list[list[int]]:
    if not raw:
        return []
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise ValueError("exclude_ranges must be a list of [start, end] pairs")
    parsed: list[list[int]] = []
    for rng in raw:
        if not isinstance(rng, Sequence) or isinstance(rng, (str, bytes)) or len(rng) != 2:
            raise ValueError("exclude_ranges entries must be [start, end] pairs")
        start = _parse_int(rng[0], "exclude_ranges start")
        end = _parse_int(rng[1], "exclude_ranges end")
        if start > end:
            raise ValueError(f"exclude_ranges has inverted interval [{start}, {end}]")
        parsed.append([start, end])
    parsed.sort(key=lambda pair: (pair[0], pair[1]))
    return parsed


def normalize_pocket_pairs(raw: Any) -> list[dict[str, Any]]:
    if not raw:
        return []
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise ValueError("pocket_pairs must be a list of {label, pos_a, pos_b} definitions")
    normalized: list[dict[str, Any]] = []
    seen_labels: set[str] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValueError("each pocket_pairs entry must be an object with label, pos_a, pos_b")
        label = str(item.get("label") or "").strip()[:128]
        if not label:
            raise ValueError("pocket_pairs label must be non-empty")
        if label in seen_labels:
            raise ValueError(f"duplicate pocket_pairs label: '{label}'")
        seen_labels.add(label)
        pos_a = _parse_int(item.get("pos_a"), f"pocket '{label}' pos_a")
        pos_b = _parse_int(item.get("pos_b"), f"pocket '{label}' pos_b")
        normalized.append({"label": label, "pos_a": pos_a, "pos_b": pos_b})
    return normalized


def normalize_residue_crosswalk(raw: Any) -> dict[str, dict[str, int]] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ValueError("residue_crosswalk must be a mapping of job_id -> {crop_pos: canonical_pos}")
    if not raw:
        return None
    out: dict[str, dict[str, int]] = {}
    for outer_key in sorted(str(k).strip() for k in raw.keys() if str(k).strip()):
        inner = raw.get(outer_key)
        if not isinstance(inner, Mapping):
            raise ValueError(f"residue_crosswalk['{outer_key}'] must be a mapping of crop_pos -> canonical_pos")
        pairs: list[tuple[int, int]] = []
        for crop_k, canon_v in inner.items():
            c_pos = _parse_int(crop_k, f"residue_crosswalk['{outer_key}'] crop_pos")
            h_pos = _parse_int(canon_v, f"residue_crosswalk['{outer_key}']['{crop_k}'] canonical_pos")
            pairs.append((c_pos, h_pos))
        pairs.sort(key=lambda item: item[0])
        if pairs:
            out[outer_key] = {str(c_pos): h_pos for c_pos, h_pos in pairs}
    return out or None


def normalize_paralog_diff_pair(raw: Any, valid_job_ids: Sequence[str]) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ValueError("paralog_diff_pair must be an object with 'job_a_id' and 'job_b_id'")
    if not raw:
        return None
    valid_set = set(valid_job_ids)
    job_a_id = str(raw.get("job_a_id") or "").strip()
    job_b_id = str(raw.get("job_b_id") or "").strip()
    if not job_a_id or not job_b_id:
        raise ValueError("paralog_diff_pair requires non-empty 'job_a_id' and 'job_b_id'")
    if job_a_id not in valid_set:
        raise ValueError(f"paralog_diff_pair.job_a_id '{job_a_id}' must be one of job_ids")
    if job_b_id not in valid_set:
        raise ValueError(f"paralog_diff_pair.job_b_id '{job_b_id}' must be one of job_ids")
    raw_out = raw.get("outgroup_job_id")
    outgroup_job_id = str(raw_out).strip() if raw_out is not None and str(raw_out).strip() else None
    if outgroup_job_id is not None and outgroup_job_id not in valid_set:
        raise ValueError(f"paralog_diff_pair.outgroup_job_id '{outgroup_job_id}' must be one of job_ids")
    raw_rec = raw.get("receptor_chain")
    rec_chain = str(raw_rec).strip() if raw_rec is not None and str(raw_rec).strip() else None
    raw_part = raw.get("partner_chain")
    part_chain = str(raw_part).strip() if raw_part is not None and str(raw_part).strip() else None
    return {
        "job_a_id": job_a_id,
        "job_b_id": job_b_id,
        "outgroup_job_id": outgroup_job_id,
        "receptor_chain": rec_chain,
        "partner_chain": part_chain,
    }


def normalize_structural_cross_analysis_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    params = dict(raw or {})
    ordered_job_ids = _normalize_str_list(params.get("job_ids"))
    if not ordered_job_ids:
        raise ValueError("job_ids must contain at least one job ID")
    if len(ordered_job_ids) > MAX_JOBS_PER_CROSS_ANALYSIS:
        raise ValueError(f"job_ids supports at most {MAX_JOBS_PER_CROSS_ANALYSIS} jobs per cross-analysis")

    anchor_chain = str(params.get("anchor_chain") or "A").strip()
    if not anchor_chain:
        raise ValueError("anchor_chain must be a non-empty chain ID")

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
        ref_offset: int | None = None if cohort_run_id else 1
    else:
        ref_offset = _parse_int(raw_offset, "reference_numbering_offset")

    raw_ref_label = params.get("reference_label")
    ref_label = str(raw_ref_label).strip()[:120] if raw_ref_label is not None and str(raw_ref_label).strip() else None

    residue_crosswalk = normalize_residue_crosswalk(params.get("residue_crosswalk"))

    try:
        rigid_core_cutoff = float(params.get("rigid_core_plddt_cutoff", DEFAULT_RIGID_CORE_PLDDT_CUTOFF))
    except (TypeError, ValueError) as exc:
        raise ValueError("rigid_core_plddt_cutoff must be a number between 0 and 100") from exc
    if not math.isfinite(rigid_core_cutoff) or rigid_core_cutoff < 0.0 or rigid_core_cutoff > 100.0:
        raise ValueError("rigid_core_plddt_cutoff must be between 0 and 100")

    subdomains = normalize_subdomains(params.get("subdomains"))
    exclude_ranges = normalize_exclude_ranges(params.get("exclude_ranges"))
    pocket_pairs = normalize_pocket_pairs(params.get("pocket_pairs"))

    try:
        shift_peak_thresh = float(
            params.get("shift_peak_threshold_angstrom", DEFAULT_SHIFT_PEAK_THRESHOLD_ANGSTROM)
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("shift_peak_threshold_angstrom must be a positive number <= 50") from exc
    if not math.isfinite(shift_peak_thresh) or shift_peak_thresh <= 0.0 or shift_peak_thresh > 50.0:
        raise ValueError("shift_peak_threshold_angstrom must be in (0, 50]")

    raw_max_models = params.get("max_models_per_job")
    if raw_max_models is None:
        max_models_per_job: int | None = None
    else:
        max_models_per_job = _parse_int(raw_max_models, "max_models_per_job")
        if max_models_per_job < 1:
            raise ValueError("max_models_per_job must be >= 1")

    compute_contact_persistence = bool(params.get("compute_contact_persistence", False))

    try:
        contact_cutoff = float(
            params.get("contact_distance_cutoff_angstrom", DEFAULT_CONTACT_DISTANCE_CUTOFF_ANGSTROM)
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("contact_distance_cutoff_angstrom must be a positive number <= 20") from exc
    if not math.isfinite(contact_cutoff) or contact_cutoff <= 0.0 or contact_cutoff > 20.0:
        raise ValueError("contact_distance_cutoff_angstrom must be in (0, 20]")

    raw_rec_chain = params.get("receptor_chain")
    receptor_chain = (
        str(raw_rec_chain).strip()
        if raw_rec_chain is not None and str(raw_rec_chain).strip()
        else None
    )
    raw_part_chain = params.get("partner_chain")
    partner_chain = (
        str(raw_part_chain).strip()
        if raw_part_chain is not None and str(raw_part_chain).strip()
        else None
    )

    paralog_diff_pair = normalize_paralog_diff_pair(params.get("paralog_diff_pair"), ordered_job_ids)

    return {
        "job_ids": sorted(ordered_job_ids),
        "anchor_chain": anchor_chain,
        "cohort_run_id": cohort_run_id,
        "reference_job_id": ref_job_id,
        "reference_sequence": ref_seq,
        "reference_numbering_offset": ref_offset,
        "reference_label": ref_label,
        "residue_crosswalk": residue_crosswalk,
        "rigid_core_plddt_cutoff": rigid_core_cutoff,
        "subdomains": subdomains,
        "exclude_ranges": exclude_ranges,
        "pocket_pairs": pocket_pairs,
        "shift_peak_threshold_angstrom": shift_peak_thresh,
        "max_models_per_job": max_models_per_job,
        "compute_contact_persistence": compute_contact_persistence,
        "contact_distance_cutoff_angstrom": contact_cutoff,
        "receptor_chain": receptor_chain,
        "partner_chain": partner_chain,
        "paralog_diff_pair": paralog_diff_pair,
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


def parse_backbone_chain(structure_path: Path, anchor_chain: str) -> ParsedBackboneChain:
    """Parse CA, N, O coordinates, 1-letter AA, and pLDDT on anchor_chain via gemmi."""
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

    raw_rows: list[tuple[int, str, np.ndarray, np.ndarray | None, np.ndarray | None, float]] = []
    max_b = 0.0
    for res in chain:
        res_upper = res.name.strip().upper()
        if res_upper not in _STANDARD_AA_3_TO_1 and not gemmi.find_tabulated_residue(res_upper).is_amino_acid():
            continue
        ca_atom = None
        n_atom = None
        o_atom = None
        for atom in res.first_conformer():
            name = atom.name.strip()
            if name == "CA" and ca_atom is None:
                ca_atom = atom
            elif name == "N" and n_atom is None:
                n_atom = atom
            elif name == "O" and o_atom is None:
                o_atom = atom
        if ca_atom is None:
            continue
        aa = _residue_one_letter(res.name)
        res_num = int(res.seqid.num)
        b_val = float(ca_atom.b_iso) if math.isfinite(float(ca_atom.b_iso)) else 0.0
        if b_val > max_b:
            max_b = b_val
        ca_vec = np.array([float(ca_atom.pos.x), float(ca_atom.pos.y), float(ca_atom.pos.z)], dtype=np.float64)
        n_vec = (
            np.array([float(n_atom.pos.x), float(n_atom.pos.y), float(n_atom.pos.z)], dtype=np.float64)
            if n_atom is not None
            else None
        )
        o_vec = (
            np.array([float(o_atom.pos.x), float(o_atom.pos.y), float(o_atom.pos.z)], dtype=np.float64)
            if o_atom is not None
            else None
        )
        raw_rows.append((res_num, aa, ca_vec, n_vec, o_vec, b_val))

    if not raw_rows:
        raise ValueError(f"Anchor chain '{anchor_chain}' has no CA residues in {structure_path.name}")

    res_nums = [r[0] for r in raw_rows]
    use_res_num = len(set(res_nums)) == len(res_nums)
    plddt_scale = 100.0 if (0.0 < max_b <= 1.0 + 1e-6) else 1.0

    crop_positions: list[int] = []
    seq_chars: list[str] = []
    ca_by_seq: dict[int, np.ndarray] = {}
    n_by_seq: dict[int, np.ndarray] = {}
    o_by_seq: dict[int, np.ndarray] = {}
    aa_by_seq: dict[int, str] = {}
    plddt_by_seq: dict[int, float] = {}

    for idx, (res_num, aa, ca_vec, n_vec, o_vec, b_val) in enumerate(raw_rows):
        seq_id = res_num if use_res_num else (idx + 1)
        plddt = max(0.0, min(100.0, b_val * plddt_scale))
        crop_positions.append(seq_id)
        seq_chars.append(aa)
        ca_by_seq[seq_id] = ca_vec
        if n_vec is not None:
            n_by_seq[seq_id] = n_vec
        if o_vec is not None:
            o_by_seq[seq_id] = o_vec
        aa_by_seq[seq_id] = aa
        plddt_by_seq[seq_id] = plddt

    return ParsedBackboneChain(
        chain_id=str(chain.name),
        sequence="".join(seq_chars),
        crop_positions=tuple(crop_positions),
        ca_by_seq=ca_by_seq,
        n_by_seq=n_by_seq,
        o_by_seq=o_by_seq,
        aa_by_seq=aa_by_seq,
        plddt_by_seq=plddt_by_seq,
    )



def _is_amino_acid_residue(res: gemmi.Residue) -> bool:
    res_upper = res.name.strip().upper()
    return res_upper in _STANDARD_AA_3_TO_1 or gemmi.find_tabulated_residue(res_upper).is_amino_acid()


def _resolve_complex_chains(
    model: gemmi.Model,
    receptor_chain: str | None,
    partner_chain: str | None,
) -> tuple[gemmi.Chain | None, gemmi.Chain | None]:
    """Resolve receptor and partner polymer chains, defaulting to the first two protein chains."""
    polymer_chains: list[gemmi.Chain] = [
        ch for ch in model if any(_is_amino_acid_residue(res) for res in ch)
    ]
    rec_ch = model.find_chain(receptor_chain) if receptor_chain else (polymer_chains[0] if polymer_chains else None)
    if rec_ch is None:
        return None, None
    if partner_chain:
        part_ch = model.find_chain(partner_chain)
    else:
        part_ch = next((ch for ch in polymer_chains if ch.name != rec_ch.name), None)
    if part_ch is None or part_ch.name == rec_ch.name:
        return rec_ch, None
    return rec_ch, part_ch


def _extract_chain_heavy_atoms(
    chain: gemmi.Chain,
) -> tuple[np.ndarray, list[int], list[str], list[str]]:
    """Extract heavy-atom coordinates (or CA/CB fallback) for amino-acid residues on a chain."""
    raw_residues: list[tuple[int, str, list[tuple[str, np.ndarray]]]] = []
    for res in chain:
        if not _is_amino_acid_residue(res):
            continue
        res_name = res.name.strip().upper()
        res_num = int(res.seqid.num)
        heavy_atoms: list[tuple[str, np.ndarray]] = []
        fallback_atoms: list[tuple[str, np.ndarray]] = []
        for atom in res.first_conformer():
            aname = atom.name.strip().upper()
            elem = atom.element.name.strip().upper() if atom.element else ""
            pos = np.array([float(atom.pos.x), float(atom.pos.y), float(atom.pos.z)], dtype=np.float64)
            if aname in {"CA", "CB"}:
                fallback_atoms.append((aname, pos))
            if elem == "H" or (not elem and aname.startswith("H")):
                continue
            heavy_atoms.append((aname, pos))
        chosen = heavy_atoms if heavy_atoms else fallback_atoms
        if chosen:
            raw_residues.append((res_num, res_name, chosen))

    if not raw_residues:
        return np.empty((0, 3), dtype=np.float64), [], [], []

    res_nums = [r[0] for r in raw_residues]
    use_res_num = len(set(res_nums)) == len(res_nums)

    coords: list[np.ndarray] = []
    atom_res_nums: list[int] = []
    atom_res_names: list[str] = []
    atom_names: list[str] = []
    for idx, (res_num, res_name, atom_list) in enumerate(raw_residues):
        seq_id = res_num if use_res_num else (idx + 1)
        for aname, pos in atom_list:
            coords.append(pos)
            atom_res_nums.append(seq_id)
            atom_res_names.append(res_name)
            atom_names.append(aname)

    return np.stack(coords, axis=0), atom_res_nums, atom_res_names, atom_names


def compute_model_interchain_contacts(
    structure_path: Path,
    *,
    receptor_chain: str | None = None,
    partner_chain: str | None = None,
    distance_cutoff_angstrom: float = DEFAULT_CONTACT_DISTANCE_CUTOFF_ANGSTROM,
    salt_bridge_cutoff_angstrom: float = DEFAULT_SALT_BRIDGE_CUTOFF_ANGSTROM,
) -> tuple[set[tuple[int, int]], set[tuple[int, int]], dict[tuple[int, int], tuple[str, str]], tuple[str | None, str | None]]:
    """Compute heavy-atom inter-chain contacts and salt bridges for a single structure."""
    if not structure_path.exists():
        return set(), set(), {}, (receptor_chain, partner_chain)
    st = gemmi.read_structure(str(structure_path))
    if len(st) == 0:
        return set(), set(), {}, (receptor_chain, partner_chain)
    model = st[0]
    rec_ch, part_ch = _resolve_complex_chains(model, receptor_chain, partner_chain)
    if rec_ch is None or part_ch is None:
        return set(), set(), {}, (rec_ch.name if rec_ch is not None else receptor_chain, partner_chain)

    coords_a, rnums_a, rnames_a, anames_a = _extract_chain_heavy_atoms(rec_ch)
    coords_b, rnums_b, rnames_b, anames_b = _extract_chain_heavy_atoms(part_ch)
    if coords_a.shape[0] == 0 or coords_b.shape[0] == 0:
        return set(), set(), {}, (str(rec_ch.name), str(part_ch.name))

    search_r = max(float(distance_cutoff_angstrom), float(salt_bridge_cutoff_angstrom))
    tree_a = cKDTree(coords_a)
    tree_b = cKDTree(coords_b)
    neighbors = tree_a.query_ball_tree(tree_b, r=search_r)

    contact_pairs: set[tuple[int, int]] = set()
    salt_bridge_pairs: set[tuple[int, int]] = set()
    pair_names: dict[tuple[int, int], tuple[str, str]] = {}

    for idx_a, nbrs_b in enumerate(neighbors):
        if not nbrs_b:
            continue
        ra = rnums_a[idx_a]
        na = rnames_a[idx_a]
        aa_atom = anames_a[idx_a]
        pa_vec = coords_a[idx_a]
        for idx_b in nbrs_b:
            dist = float(np.linalg.norm(pa_vec - coords_b[idx_b]))
            rb = rnums_b[idx_b]
            nb = rnames_b[idx_b]
            ab_atom = anames_b[idx_b]
            key = (ra, rb)
            if dist <= distance_cutoff_angstrom:
                contact_pairs.add(key)
                pair_names.setdefault(key, (na, nb))
            if dist <= salt_bridge_cutoff_angstrom:
                is_sb = (
                    (na in _ACIDIC_SALT_BRIDGE_ATOMS and aa_atom in _ACIDIC_SALT_BRIDGE_ATOMS[na]
                     and nb in _BASIC_SALT_BRIDGE_ATOMS and ab_atom in _BASIC_SALT_BRIDGE_ATOMS[nb])
                    or (nb in _ACIDIC_SALT_BRIDGE_ATOMS and ab_atom in _ACIDIC_SALT_BRIDGE_ATOMS[nb]
                        and na in _BASIC_SALT_BRIDGE_ATOMS and aa_atom in _BASIC_SALT_BRIDGE_ATOMS[na])
                )
                if is_sb:
                    salt_bridge_pairs.add(key)
                    pair_names.setdefault(key, (na, nb))

    return contact_pairs, salt_bridge_pairs, pair_names, (str(rec_ch.name), str(part_ch.name))


def compute_job_contact_persistence(
    designs: Sequence[Design],
    *,
    receptor_chain: str | None = None,
    partner_chain: str | None = None,
    distance_cutoff_angstrom: float = DEFAULT_CONTACT_DISTANCE_CUTOFF_ANGSTROM,
    salt_bridge_cutoff_angstrom: float = DEFAULT_SALT_BRIDGE_CUTOFF_ANGSTROM,
) -> tuple[list[dict[str, Any]], tuple[str | None, str | None]]:
    """Compute per-seed inter-chain contact and salt-bridge persistence across a job's designs."""
    if not designs:
        return [], (receptor_chain, partner_chain)

    parsed_seeds: list[tuple[Design, int | None]] = [
        (d, parse_seed_and_sample(d)[0]) for d in designs
    ]
    has_any_seed = any(seed is not None for _, seed in parsed_seeds)
    seed_groups: dict[str, list[Design]] = defaultdict(list)
    for idx, (design, seed) in enumerate(parsed_seeds):
        if has_any_seed and seed is not None:
            gkey = f"seed:{seed}"
        else:
            gkey = f"model:{idx}:{design.id}"
        seed_groups[gkey].append(design)

    seeds_total = len(seed_groups)
    if seeds_total == 0:
        return [], (receptor_chain, partner_chain)

    counts: dict[tuple[int, int, str], int] = defaultdict(int)
    names_by_pair: dict[tuple[int, int], tuple[str, str]] = {}
    resolved_chains: tuple[str | None, str | None] = (receptor_chain, partner_chain)

    for gkey in sorted(seed_groups.keys()):
        group_contacts: set[tuple[int, int]] = set()
        group_sbs: set[tuple[int, int]] = set()
        for design in seed_groups[gkey]:
            c_pairs, sb_pairs, p_names, chains_used = compute_model_interchain_contacts(
                _resolve_structure_path(design.pdb_path),
                receptor_chain=receptor_chain,
                partner_chain=partner_chain,
                distance_cutoff_angstrom=distance_cutoff_angstrom,
                salt_bridge_cutoff_angstrom=salt_bridge_cutoff_angstrom,
            )
            if chains_used[0] is not None and chains_used[1] is not None:
                resolved_chains = chains_used
            group_contacts.update(c_pairs)
            group_sbs.update(sb_pairs)
            for k, v in p_names.items():
                names_by_pair.setdefault(k, v)
        for ra, rb in group_contacts:
            counts[(ra, rb, "contact")] += 1
        for ra, rb in group_sbs:
            counts[(ra, rb, "salt_bridge")] += 1

    records: list[dict[str, Any]] = []
    for (ra, rb, itype), present in counts.items():
        na, nb = names_by_pair.get((ra, rb), ("UNK", "UNK"))
        records.append({
            "res_a": int(ra),
            "res_b": int(rb),
            "res_a_name": str(na),
            "res_b_name": str(nb),
            "interaction_type": str(itype),
            "seeds_present": int(present),
            "seeds_total": int(seeds_total),
            "persistence": round(float(present) / float(seeds_total), 4),
        })
    records.sort(key=lambda item: (-float(item["persistence"]), int(item["res_a"]), int(item["res_b"]), str(item["interaction_type"])))
    return records, resolved_chains


def _classify_contact_diff_status(persistence_a: float, persistence_b: float) -> str:
    if (persistence_a == 0.0 and persistence_b > 0.0) or (persistence_a < 0.2 and persistence_b >= 0.2):
        return "gained"
    if (persistence_b == 0.0 and persistence_a > 0.0) or (persistence_b < 0.2 and persistence_a >= 0.2):
        return "lost"
    if (persistence_b - persistence_a) <= -0.2:
        return "reduced"
    return "retained"


def _classify_outgroup_polarity(
    persistence_a: float,
    persistence_b: float,
    persistence_outgroup: float | None,
) -> str | None:
    if persistence_outgroup is None:
        return None

    def _matches(val: float, ref: float) -> bool:
        return ((val >= 0.5) == (ref >= 0.5)) and (abs(val - ref) < 0.3)

    a_matches = _matches(persistence_a, persistence_outgroup)
    b_matches = _matches(persistence_b, persistence_outgroup)
    if a_matches and b_matches:
        return "ancestral_retained"
    if a_matches and not b_matches:
        return "derived_b"
    if b_matches and not a_matches:
        return "derived_a"
    return "divergent_both"


def _compute_medoid_residue_sasa(structure_path: Path, chain_id: str | None) -> dict[int, float]:
    if not chain_id or not structure_path.exists():
        return {}
    try:
        from services.structural_surface_analytics import compute_sasa_esp_and_dipole, parse_surface_chain

        surface_chain = parse_surface_chain(structure_path, chain_id)
        res_sasa, _, _, _ = compute_sasa_esp_and_dipole(surface_chain)
        return {int(k): float(v) for k, v in res_sasa.items()}
    except Exception:
        return {}


def _extract_medoid_interface_pae(
    structure_path: Path,
    pae_matrix: Any,
    receptor_chain: str | None,
    partner_chain: str | None,
    partner_res_by_rec_res: Mapping[int, set[int]],
) -> dict[int, float]:
    if not isinstance(pae_matrix, list) or not pae_matrix or not structure_path.exists():
        return {}
    try:
        st = gemmi.read_structure(str(structure_path))
        if len(st) == 0:
            return {}
        model = st[0]
        rec_ch, part_ch = _resolve_complex_chains(model, receptor_chain, partner_chain)
        if rec_ch is None or part_ch is None:
            return {}

        global_idx_map: dict[tuple[str, int], int] = {}
        g_idx = 0
        for ch in model:
            aa_res = [res for res in ch if _is_amino_acid_residue(res)]
            if not aa_res:
                continue
            raw_nums = [int(res.seqid.num) for res in aa_res]
            use_num = len(set(raw_nums)) == len(raw_nums)
            for local_i, res_num in enumerate(raw_nums):
                seq_id = res_num if use_num else (local_i + 1)
                global_idx_map[(str(ch.name), seq_id)] = g_idx
                g_idx += 1

        n_rows = len(pae_matrix)
        out: dict[int, float] = {}
        for rec_res, part_set in partner_res_by_rec_res.items():
            idx_a = global_idx_map.get((str(rec_ch.name), int(rec_res)))
            if idx_a is None or idx_a >= n_rows:
                continue
            row_a = pae_matrix[idx_a]
            if not isinstance(row_a, list):
                continue
            vals: list[float] = []
            for part_res in part_set:
                idx_b = global_idx_map.get((str(part_ch.name), int(part_res)))
                if idx_b is None or idx_b >= n_rows:
                    continue
                if idx_b < len(row_a):
                    v_ab = _safe_float(row_a[idx_b])
                    if v_ab is not None:
                        vals.append(v_ab)
                row_b = pae_matrix[idx_b]
                if isinstance(row_b, list) and idx_a < len(row_b):
                    v_ba = _safe_float(row_b[idx_a])
                    if v_ba is not None:
                        vals.append(v_ba)
            if vals:
                out[int(rec_res)] = sum(vals) / float(len(vals))
        return out
    except Exception:
        return {}


def compute_paralog_diff(
    *,
    job_a_id: str,
    job_b_id: str,
    outgroup_job_id: str | None,
    contacts_a: Sequence[Mapping[str, Any]],
    contacts_b: Sequence[Mapping[str, Any]],
    contacts_outgroup: Sequence[Mapping[str, Any]] | None,
    res_to_ref_a: Mapping[int, int],
    res_to_ref_b: Mapping[int, int],
    res_to_ref_out: Mapping[int, int] | None,
    receptor_chain: str | None,
    partner_chain: str | None,
    distance_cutoff_angstrom: float,
    medoid_path_a: Path | None = None,
    medoid_path_b: Path | None = None,
    pae_matrix_a: Any = None,
    pae_matrix_b: Any = None,
) -> dict[str, Any]:
    """Compute crosswalked per-pair and per-residue paralog diff with optional outgroup polarity."""
    def _index_contacts(
        records: Sequence[Mapping[str, Any]],
        res_to_ref: Mapping[int, int],
    ) -> tuple[dict[tuple[int, int, str], float], dict[int, int]]:
        indexed: dict[tuple[int, int, str], float] = {}
        ref_to_crop: dict[int, int] = {}
        for rec in records:
            ra = int(rec["res_a"])
            rb = int(rec["res_b"])
            itype = str(rec["interaction_type"])
            pers = float(rec["persistence"])
            ref_pos = int(res_to_ref.get(ra, ra))
            ref_to_crop.setdefault(ref_pos, ra)
            key = (ref_pos, rb, itype)
            if key not in indexed or pers > indexed[key]:
                indexed[key] = pers
        return indexed, ref_to_crop

    map_a, ref_to_crop_a = _index_contacts(contacts_a, res_to_ref_a)
    map_b, ref_to_crop_b = _index_contacts(contacts_b, res_to_ref_b)
    for crop_p, ref_p in res_to_ref_a.items():
        ref_to_crop_a.setdefault(int(ref_p), int(crop_p))
    for crop_p, ref_p in res_to_ref_b.items():
        ref_to_crop_b.setdefault(int(ref_p), int(crop_p))

    has_outgroup = outgroup_job_id is not None and contacts_outgroup is not None
    map_out: dict[tuple[int, int, str], float] = {}
    if has_outgroup:
        map_out, _ = _index_contacts(contacts_outgroup or [], res_to_ref_out or {})

    all_keys = sorted(set(map_a.keys()) | set(map_b.keys()))
    contact_diffs: list[dict[str, Any]] = []
    summary = {
        "gained_contacts": 0,
        "lost_contacts": 0,
        "lost_salt_bridges": 0,
        "gained_salt_bridges": 0,
        "retained_contacts": 0,
    }

    diffs_by_ref: dict[int, list[dict[str, Any]]] = defaultdict(list)
    partner_set_by_ref: dict[int, set[int]] = defaultdict(set)

    for ref_pos, partner_pos, itype in all_keys:
        p_a = round(float(map_a.get((ref_pos, partner_pos, itype), 0.0)), 4)
        p_b = round(float(map_b.get((ref_pos, partner_pos, itype), 0.0)), 4)
        p_out = round(float(map_out.get((ref_pos, partner_pos, itype), 0.0)), 4) if has_outgroup else None
        delta = round(p_b - p_a, 4)
        status = _classify_contact_diff_status(p_a, p_b)
        polarity = _classify_outgroup_polarity(p_a, p_b, p_out)

        entry = {
            "ref_pos": int(ref_pos),
            "partner_pos": int(partner_pos),
            "interaction_type": str(itype),
            "persistence_a": p_a,
            "persistence_b": p_b,
            "persistence_outgroup": p_out,
            "delta_persistence": delta,
            "status": status,
            "polarity": polarity,
        }
        contact_diffs.append(entry)
        diffs_by_ref[int(ref_pos)].append(entry)
        partner_set_by_ref[int(ref_pos)].add(int(partner_pos))

        if itype == "contact":
            if status == "gained":
                summary["gained_contacts"] += 1
            elif status == "lost":
                summary["lost_contacts"] += 1
            elif status == "retained":
                summary["retained_contacts"] += 1
        elif itype == "salt_bridge":
            if status == "gained":
                summary["gained_salt_bridges"] += 1
            elif status == "lost":
                summary["lost_salt_bridges"] += 1

    # Per-residue SASA on medoids (if available)
    sasa_a = _compute_medoid_residue_sasa(medoid_path_a, receptor_chain) if medoid_path_a else {}
    sasa_b = _compute_medoid_residue_sasa(medoid_path_b, receptor_chain) if medoid_path_b else {}

    # Per-residue interface PAE on medoids (if available)
    pae_pairs_a: dict[int, set[int]] = {}
    pae_pairs_b: dict[int, set[int]] = {}
    for ref_pos, p_set in partner_set_by_ref.items():
        crop_a = ref_to_crop_a.get(ref_pos, ref_pos)
        crop_b = ref_to_crop_b.get(ref_pos, ref_pos)
        pae_pairs_a[crop_a] = set(p_set)
        pae_pairs_b[crop_b] = set(p_set)
    ipae_a = (
        _extract_medoid_interface_pae(medoid_path_a, pae_matrix_a, receptor_chain, partner_chain, pae_pairs_a)
        if medoid_path_a and pae_matrix_a is not None
        else {}
    )
    ipae_b = (
        _extract_medoid_interface_pae(medoid_path_b, pae_matrix_b, receptor_chain, partner_chain, pae_pairs_b)
        if medoid_path_b and pae_matrix_b is not None
        else {}
    )

    residue_deltas: list[dict[str, Any]] = []
    molstar_diff_values: dict[str, float] = {}
    for ref_pos in sorted(diffs_by_ref.keys()):
        all_entries = diffs_by_ref[ref_pos]
        contact_entries = [e for e in all_entries if e["interaction_type"] == "contact"]
        chosen = contact_entries if contact_entries else all_entries
        mean_a = sum(float(e["persistence_a"]) for e in chosen) / float(len(chosen))
        mean_b = sum(float(e["persistence_b"]) for e in chosen) / float(len(chosen))
        delta_cp = round(mean_b - mean_a, 4)
        mean_out = (
            sum(float(e["persistence_outgroup"]) for e in chosen) / float(len(chosen))
            if has_outgroup
            else None
        )
        res_polarity = _classify_outgroup_polarity(mean_a, mean_b, mean_out)

        crop_a = ref_to_crop_a.get(ref_pos, ref_pos)
        crop_b = ref_to_crop_b.get(ref_pos, ref_pos)
        d_sasa: float | None = None
        if crop_a in sasa_a and crop_b in sasa_b:
            d_sasa = round(float(sasa_b[crop_b]) - float(sasa_a[crop_a]), 2)

        d_ipae: float | None = None
        if crop_a in ipae_a and crop_b in ipae_b:
            d_ipae = round(float(ipae_b[crop_b]) - float(ipae_a[crop_a]), 4)

        residue_deltas.append({
            "ref_pos": int(ref_pos),
            "delta_contact_persistence": delta_cp,
            "delta_sasa": d_sasa,
            "delta_interface_pae": d_ipae,
            "polarity": res_polarity,
        })
        molstar_diff_values[str(ref_pos)] = delta_cp

    return {
        "job_a_id": job_a_id,
        "job_b_id": job_b_id,
        "outgroup_job_id": outgroup_job_id,
        "receptor_chain": receptor_chain,
        "partner_chain": partner_chain,
        "contact_distance_cutoff_angstrom": float(distance_cutoff_angstrom),
        "contact_diffs": contact_diffs,
        "summary": summary,
        "residue_deltas": residue_deltas,
        "molstar_diff_values": molstar_diff_values,
        "delta_persistence_summary": None,
        "stats_toolkit_dataset": None,
    }


def _design_rank_key(design: Design) -> tuple[Any, ...]:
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


def _select_designs_for_job(designs: list[Design], max_models_per_job: int | None) -> list[Design]:
    ranked = sorted(designs, key=_design_rank_key, reverse=True)
    if max_models_per_job is not None and len(ranked) > max_models_per_job:
        return ranked[:max_models_per_job]
    return ranked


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


def _geometric_rmsd(coords_a: np.ndarray, coords_b: np.ndarray) -> float:
    diff = coords_a - coords_b
    sq_sum = float(np.sum(diff * diff))
    return math.sqrt(sq_sum / float(coords_a.shape[0]))


def _kabsch_rmsd(moving: np.ndarray, fixed: np.ndarray) -> tuple[np.ndarray, np.ndarray, list[float], float]:
    """Kabsch superposition returning (R, t, row_major_4x4, rmsd)."""
    rot, trans, mat4 = kabsch_superpose(moving, fixed)
    aligned = moving @ rot.T + trans
    return rot, trans, mat4, _geometric_rmsd(aligned, fixed)


def _rotation_angle_deg(rot: np.ndarray) -> float:
    tr = float(np.trace(rot))
    cos_val = max(-1.0, min(1.0, (tr - 1.0) / 2.0))
    return float(math.degrees(math.acos(cos_val)))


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


def _write_cross_parquet_tables(
    cache_key: str,
    rmsf_rows: list[dict[str, Any]],
    within_rmsd_rows: list[dict[str, Any]],
    paralog_diff_rows: list[dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    artifact_dir = get_scientific_artifact_root() / "by-id" / f"cross-{cache_key}"
    artifact_dir.mkdir(parents=True, exist_ok=True)

    rmsf_schema = pa.schema([
        ("job_id", pa.string()),
        ("job_name", pa.string()),
        ("crop_pos", pa.int64()),
        ("canonical_pos", pa.int64()),
        ("canonical_label", pa.string()),
        ("aa", pa.string()),
        ("rmsf_angstrom", pa.float64()),
        ("mean_plddt", pa.float64()),
        ("medoid_plddt", pa.float64()),
        ("subdomain", pa.string()),
    ])
    rmsf_table = pa.Table.from_pydict(
        {field.name: [row.get(field.name) for row in rmsf_rows] for field in rmsf_schema},
        schema=rmsf_schema,
    )

    within_schema = pa.schema([
        ("job_id", pa.string()),
        ("job_name", pa.string()),
        ("model_i_index", pa.int64()),
        ("model_j_index", pa.int64()),
        ("design_i_id", pa.string()),
        ("design_j_id", pa.string()),
        ("rmsd_angstrom", pa.float64()),
    ])
    within_table = pa.Table.from_pydict(
        {field.name: [row.get(field.name) for row in within_rmsd_rows] for field in within_schema},
        schema=within_schema,
    )

    out_artifacts: dict[str, dict[str, Any]] = {
        "rmsf": _write_immutable_parquet(artifact_dir / "rmsf.parquet", rmsf_table),
        "within_rmsd": _write_immutable_parquet(artifact_dir / "within_rmsd.parquet", within_table),
    }
    if paralog_diff_rows is not None:
        pdiff_schema = pa.schema([
            ("ref_pos", pa.int64()),
            ("partner_pos", pa.int64()),
            ("interaction_type", pa.string()),
            ("persistence_a", pa.float64()),
            ("persistence_b", pa.float64()),
            ("persistence_outgroup", pa.float64()),
            ("delta_persistence", pa.float64()),
            ("status", pa.string()),
            ("polarity", pa.string()),
        ])
        pdiff_table = pa.Table.from_pydict(
            {field.name: [row.get(field.name) for row in paralog_diff_rows] for field in pdiff_schema},
            schema=pdiff_schema,
        )
        out_artifacts["paralog_diff"] = _write_immutable_parquet(artifact_dir / "paralog_diff.parquet", pdiff_table)
    return out_artifacts


async def compute_structural_cross_analysis_selection_signature(
    session: AsyncSession,
    normalized_params: dict[str, Any],
) -> str:
    """Compute deterministic SHA-256 selection_signature for structural cross-analysis."""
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
                    Design.iptm,
                    Design.conf_score,
                )
                .where(Design.job_id.in_(job_ids))
                .order_by(Design.job_id.asc(), Design.id.asc())
            )
        ).all()
    )

    design_fps: list[dict[str, Any]] = []
    for row in design_rows:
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
            "iptm": _safe_float(row.iptm),
            "conf_score": _safe_float(row.conf_score),
        })

    cohort_run_sig: str | None = None
    cohort_run_id = normalized_params.get("cohort_run_id")
    if cohort_run_id:
        c_run = (await session.execute(select(AnalysisRun).where(AnalysisRun.id == str(cohort_run_id)))).scalar_one_or_none()
        if c_run is not None:
            cohort_run_sig = f"{c_run.id}:{c_run.cache_key}:{c_run.status}"

    payload = {
        "analysis_type": STRUCTURAL_CROSS_ANALYSIS_V1,
        "params": normalized_params,
        "cohort_run": cohort_run_sig,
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
        "distance_clustering_by_job": {},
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


async def _load_cohort_canonical_context(
    session: AsyncSession,
    cohort_run_id: str | None,
    anchor_chain: str,
) -> dict[str, Any]:
    """Optionally load canonical numbering context from a completed cohort_structural_compare_v1 run."""
    if not cohort_run_id:
        return {}
    run = (await session.execute(select(AnalysisRun).where(AnalysisRun.id == str(cohort_run_id)))).scalar_one_or_none()
    if run is None or run.analysis_type != COHORT_STRUCTURAL_COMPARE_ANALYSIS:
        raise ValueError(f"Linked cohort_run_id '{cohort_run_id}' not found or is not a cohort_structural_compare_v1 run")
    if run.status != "completed":
        raise ValueError(f"Linked cohort_run_id '{cohort_run_id}' is not completed (status={run.status})")
    result = load_analysis_result(run)
    if not isinstance(result, Mapping):
        return {}
    cfg = result.get("config") if isinstance(result.get("config"), Mapping) else {}
    ctx: dict[str, Any] = {
        "reference_sequence": cfg.get("reference_sequence"),
        "reference_numbering_offset": cfg.get("reference_numbering_offset"),
        "reference_label": cfg.get("reference_label"),
        "reference_job_id": cfg.get("reference_job_id"),
        "cohort_ref_chain": None,
    }
    runs_entries = result.get("runs") if isinstance(result.get("runs"), list) else []
    ref_entry = next((r for r in runs_entries if isinstance(r, Mapping) and r.get("is_reference")), None)
    if ref_entry and ref_entry.get("representative_design_id"):
        rep_did = str(ref_entry["representative_design_id"])
        rep_design = (await session.execute(select(Design).where(Design.id == rep_did))).scalar_one_or_none()
        if rep_design is not None and rep_design.pdb_path:
            try:
                ctx["cohort_ref_chain"] = parse_backbone_chain(
                    _resolve_structure_path(rep_design.pdb_path),
                    str(cfg.get("anchor_chain") or anchor_chain),
                )
            except Exception:
                ctx["cohort_ref_chain"] = None
    return ctx


def _build_reference_axis_map(
    ref_chain: ParsedBackboneChain,
    *,
    reference_sequence: str | None,
    reference_numbering_offset: int,
    reference_label: str | None,
) -> dict[int, tuple[int, str]]:
    """Map reference chain ordinal index -> (canonical_pos, canonical_label)."""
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


async def compute_structural_cross_analysis(
    session: AsyncSession,
    *,
    selection_signature: str,
    params: dict[str, Any],
    cache_key: str,
    bms_run_id: str,
    client: StatsToolkitClient | None = None,
) -> tuple[dict[str, Any], dict[str, Any], None, dict[str, Any] | None]:
    """Execute cross-model / cross-job structural analysis with Stats Toolkit centralization."""
    cfg = normalize_structural_cross_analysis_params(params)
    job_ids: list[str] = list(cfg["job_ids"])
    anchor_chain: str = str(cfg["anchor_chain"])
    cohort_run_id: str | None = cfg["cohort_run_id"]
    reference_job_id: str = str(cfg["reference_job_id"])
    reference_sequence: str | None = cfg["reference_sequence"]
    raw_ref_offset: int | None = cfg["reference_numbering_offset"]
    reference_label: str | None = cfg["reference_label"]
    residue_crosswalk: dict[str, dict[str, int]] | None = cfg["residue_crosswalk"]
    rigid_core_cutoff: float = float(cfg["rigid_core_plddt_cutoff"])
    subdomains: list[dict[str, Any]] = list(cfg["subdomains"])
    exclude_ranges: list[list[int]] = list(cfg["exclude_ranges"])
    pocket_pairs: list[dict[str, Any]] = list(cfg["pocket_pairs"])
    shift_peak_threshold: float = float(cfg["shift_peak_threshold_angstrom"])
    max_models_per_job: int | None = cfg["max_models_per_job"]
    compute_contact_persistence: bool = bool(cfg["compute_contact_persistence"])
    contact_cutoff: float = float(cfg["contact_distance_cutoff_angstrom"])
    receptor_chain: str | None = cfg["receptor_chain"]
    partner_chain: str | None = cfg["partner_chain"]
    paralog_diff_pair: dict[str, Any] | None = cfg["paralog_diff_pair"]

    cohort_ctx = await _load_cohort_canonical_context(session, cohort_run_id, anchor_chain)
    if reference_sequence is None and cohort_ctx.get("reference_sequence"):
        reference_sequence = str(cohort_ctx["reference_sequence"])
    if reference_label is None and cohort_ctx.get("reference_label"):
        reference_label = str(cohort_ctx["reference_label"])
    if raw_ref_offset is None:
        if cohort_ctx.get("reference_numbering_offset") is not None:
            reference_numbering_offset = int(cohort_ctx["reference_numbering_offset"])
        else:
            reference_numbering_offset = 1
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

    # Parse models per job via gemmi
    parsed_by_job: dict[str, list[tuple[Design, ParsedBackboneChain]]] = {}
    for jid in ordered_job_ids:
        selected = _select_designs_for_job(designs_by_job.get(jid, []), max_models_per_job)
        if not selected:
            raise ValueError(f"Job '{jid}' has no designs")
        parsed_models: list[tuple[Design, ParsedBackboneChain]] = []
        for design in selected:
            chain = parse_backbone_chain(_resolve_structure_path(design.pdb_path), anchor_chain)
            parsed_models.append((design, chain))
        parsed_by_job[jid] = parsed_models

    # Stats Toolkit client setup (graceful unavailable handling, zero local statistical fallbacks)
    active_client = client if client is not None else stats_toolkit_client.get_stats_toolkit_client()
    st_block = _empty_stats_toolkit_block(status="ready", reason=None)
    idem_prefix = f"bms:cross:{bms_run_id}"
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

    # Step 1: Within-job pairwise Ca RMSD matrices, Stats Toolkit medoid selection, & RMSF
    medoid_idx_by_job: dict[str, int] = {}
    medoid_design_by_job: dict[str, Design] = {}
    medoid_chain_by_job: dict[str, ParsedBackboneChain] = {}
    medoid_method_by_job: dict[str, str] = {}
    common_seqs_by_job: dict[str, list[int]] = {}
    rmsf_by_job_crop: dict[str, dict[int, float]] = {}
    mean_plddt_by_job_crop: dict[str, dict[int, float]] = {}
    dmat_by_job: dict[str, np.ndarray] = {}
    within_rmsd_parquet_rows: list[dict[str, Any]] = []
    summary_columns: dict[str, list[float]] = {}

    for jid in ordered_job_ids:
        job = jobs_by_id[jid]
        job_name = str(job.name or jid)
        models = parsed_by_job[jid]
        n = len(models)

        common_seqs = sorted(set.intersection(*(set(m.ca_by_seq.keys()) for _, m in models)))
        if not common_seqs:
            raise ValueError(f"Job '{jid}' models share no common CA residue positions on chain '{anchor_chain}'")
        common_seqs_by_job[jid] = common_seqs

        arrs = [np.stack([m.ca_by_seq[s] for s in common_seqs], axis=0) for _, m in models]
        dmat = np.zeros((n, n), dtype=np.float64)
        for i in range(n):
            for j in range(i + 1, n):
                if len(common_seqs) >= 3:
                    try:
                        _, _, _, rmsd = _kabsch_rmsd(arrs[i], arrs[j])
                    except ValueError:
                        c_i = arrs[i] - (np.sum(arrs[i], axis=0) / float(len(common_seqs)))
                        c_j = arrs[j] - (np.sum(arrs[j], axis=0) / float(len(common_seqs)))
                        rmsd = _geometric_rmsd(c_i, c_j)
                else:
                    c_i = arrs[i] - (np.sum(arrs[i], axis=0) / float(len(common_seqs)))
                    c_j = arrs[j] - (np.sum(arrs[j], axis=0) / float(len(common_seqs)))
                    rmsd = _geometric_rmsd(c_i, c_j)
                dmat[i, j] = dmat[j, i] = rmsd
                within_rmsd_parquet_rows.append({
                    "job_id": jid,
                    "job_name": job_name,
                    "model_i_index": i,
                    "model_j_index": j,
                    "design_i_id": str(models[i][0].id),
                    "design_j_id": str(models[j][0].id),
                    "rmsd_angstrom": float(rmsd),
                })
        dmat_by_job[jid] = dmat

        if n >= 2:
            tri_vals = [float(dmat[i, j]) for i in range(n) for j in range(i + 1, n)]
            if tri_vals:
                summary_columns[f"within_rmsd::{jid}"] = tri_vals

        # Medoid selection: delegate to Stats Toolkit multivariate.distance_clustering when n >= 3
        med_idx = 0
        med_method = "trivial_n_lt_3"
        if n >= 3:
            if toolkit_unavailable or workspace_id is None:
                med_idx = 0
                med_method = "unavailable_index_0"
            elif n <= 1000:
                dmat_list = [[float(dmat[i, j]) for j in range(n)] for i in range(n)]
                try:
                    run_ref, clust_out = active_client.run_tool(
                        workspace_id,
                        "multivariate.distance_clustering",
                        {
                            "distance_matrix": dmat_list,
                            "method": "hierarchical",
                            "linkage": "average",
                            "n_clusters": 1,
                            "mds_components": 2,
                        },
                        idempotency_key=f"{idem_prefix}:medoid:{jid}",
                    )
                    _record_tool_invoked(st_block, "multivariate.distance_clustering")
                    st_block["runs"][f"distance_clustering:{jid}"] = run_ref
                    st_block["distance_clustering_by_job"][jid] = clust_out
                    if primary_stats_run is None:
                        primary_stats_run = run_ref
                    clusters = clust_out.get("clusters") if isinstance(clust_out.get("clusters"), list) else []
                    if clusters and isinstance(clusters[0], Mapping) and clusters[0].get("medoid_index") is not None:
                        cand_idx = int(clusters[0]["medoid_index"])
                        if 0 <= cand_idx < n:
                            med_idx = cand_idx
                            med_method = "stats_toolkit_distance_clustering"
                        else:
                            raise StatsToolkitError(f"Invalid medoid_index {cand_idx} for n={n}")
                    else:
                        raise StatsToolkitError("multivariate.distance_clustering output missing clusters[0].medoid_index")
                except StatsToolkitUnavailableError:
                    toolkit_unavailable = True
                    st_block = _empty_stats_toolkit_block(
                        status="unavailable", reason=STATS_TOOLKIT_UNAVAILABLE_REASON
                    )
                    primary_stats_run = None
                    med_idx = 0
                    med_method = "unavailable_index_0"
                except StatsToolkitError as exc:
                    partial_errors.append(f"multivariate.distance_clustering({jid}): {exc}")
                    med_idx = 0
                    med_method = "error_index_0"
            else:
                partial_errors.append(f"multivariate.distance_clustering({jid}): n={n} exceeds toolkit limit 1000")
                med_idx = 0
                med_method = "exceeds_limit_index_0"

        medoid_idx_by_job[jid] = med_idx
        medoid_design_by_job[jid] = models[med_idx][0]
        medoid_chain_by_job[jid] = models[med_idx][1]
        medoid_method_by_job[jid] = med_method

        # Per-residue Ca RMSF aligned to the job's geometric medoid
        if n >= 2:
            rmsf_vec = compute_kabsch_rmsf(np.stack(arrs, axis=0), reference_index=med_idx)
        else:
            rmsf_vec = np.zeros(len(common_seqs), dtype=np.float64)

        rmsf_map: dict[int, float] = {}
        plddt_mean_map: dict[int, float] = {}
        for idx_s, seq_id in enumerate(common_seqs):
            rmsf_map[seq_id] = float(rmsf_vec[idx_s])
            plddt_sum = sum(float(m.plddt_by_seq.get(seq_id, 0.0)) for _, m in models)
            plddt_mean_map[seq_id] = plddt_sum / float(n)
        rmsf_by_job_crop[jid] = rmsf_map
        mean_plddt_by_job_crop[jid] = plddt_mean_map

    # Step 2: Canonical numbering mapping per job (crosswalk > cohort/reference axis)
    axis_ref_chain: ParsedBackboneChain = (
        cohort_ctx["cohort_ref_chain"]
        if isinstance(cohort_ctx.get("cohort_ref_chain"), ParsedBackboneChain)
        else medoid_chain_by_job[reference_job_id]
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
        med_chain = medoid_chain_by_job[jid]
        c2h: dict[int, int] = {}
        h2c: dict[int, int] = {}

        explicit_cw: dict[str, int] | None = None
        if residue_crosswalk:
            explicit_cw = residue_crosswalk.get(jid) or residue_crosswalk.get(job_name)

        if explicit_cw:
            for crop_str, canon_pos in explicit_cw.items():
                cp = int(crop_str)
                hp = int(canon_pos)
                if cp in med_chain.ca_by_seq:
                    c2h[cp] = hp
                    h2c.setdefault(hp, cp)
                    aa = med_chain.aa_by_seq.get(cp, "X")
                    if hp not in canon_label_by_pos:
                        canon_label_by_pos[hp] = f"{reference_label}:{aa}{hp}" if reference_label else f"{aa}{hp}"
        elif reference_sequence:
            pairs = align_sequences_global(reference_sequence, med_chain.sequence)
            for c_idx, q_idx in pairs:
                cp = med_chain.crop_positions[q_idx]
                hp = int(reference_numbering_offset) + int(c_idx)
                aa = reference_sequence[c_idx]
                c2h[cp] = hp
                h2c.setdefault(hp, cp)
                if hp not in canon_label_by_pos:
                    canon_label_by_pos[hp] = f"{reference_label}:{aa}{hp}" if reference_label else f"{aa}{hp}"
        else:
            pairs = align_sequences_global(axis_ref_chain.sequence, med_chain.sequence)
            for r_idx, q_idx in pairs:
                axis_entry = ref_axis.get(r_idx)
                if axis_entry is None:
                    continue
                hp, lbl = axis_entry
                cp = med_chain.crop_positions[q_idx]
                c2h[cp] = hp
                h2c.setdefault(hp, cp)
                if hp not in canon_label_by_pos:
                    canon_label_by_pos[hp] = lbl

        crop_to_canon[jid] = c2h
        canon_to_crop[jid] = h2c

    # Step 3: Build RMSF Parquet rows & per-job helix spans + aligned 4x4 transforms onto reference medoid
    rmsf_parquet_rows: list[dict[str, Any]] = []
    rmsf_by_job_canon: dict[str, dict[int, float]] = {}
    mean_plddt_by_job_canon: dict[str, dict[int, float]] = {}
    medoid_transforms: dict[str, list[float]] = {}
    helix_spans_by_job: dict[str, list[dict[str, Any]]] = {}

    ref_medoid_chain = medoid_chain_by_job[reference_job_id]
    ref_h2c = canon_to_crop[reference_job_id]

    for jid in ordered_job_ids:
        job = jobs_by_id[jid]
        job_name = str(job.name or jid)
        med_chain = medoid_chain_by_job[jid]
        c2h = crop_to_canon[jid]
        h2c = canon_to_crop[jid]
        rmsf_c_map: dict[int, float] = {}
        plddt_c_map: dict[int, float] = {}

        for cp in common_seqs_by_job[jid]:
            hp = c2h.get(cp)
            aa = med_chain.aa_by_seq.get(cp, "X")
            rmsf_val = rmsf_by_job_crop[jid][cp]
            mean_p = mean_plddt_by_job_crop[jid][cp]
            med_p = float(med_chain.plddt_by_seq.get(cp, 0.0))
            if hp is not None:
                rmsf_c_map[hp] = rmsf_val
                plddt_c_map[hp] = mean_p
            lbl = (
                canon_label_by_pos.get(hp, f"{aa}{hp}")
                if hp is not None
                else f"{aa}{cp}"
            )
            rmsf_parquet_rows.append({
                "job_id": jid,
                "job_name": job_name,
                "crop_pos": int(cp),
                "canonical_pos": int(hp) if hp is not None else None,
                "canonical_label": lbl,
                "aa": aa,
                "rmsf_angstrom": float(rmsf_val),
                "mean_plddt": float(mean_p),
                "medoid_plddt": med_p,
                "subdomain": _subdomain_for_pos(hp, subdomains),
            })

        rmsf_by_job_canon[jid] = rmsf_c_map
        mean_plddt_by_job_canon[jid] = plddt_c_map

        # H-bond helix spans on medoid
        raw_helices = detect_helix_spans_hbond(
            med_chain.ca_by_seq,
            med_chain.o_by_seq,
            med_chain.n_by_seq,
        )
        helix_spans_by_job[jid] = [
            {
                "helix_index": h_idx,
                "crop_start": int(s1),
                "crop_end": int(s2),
                "canonical_start": c2h.get(int(s1)),
                "canonical_end": c2h.get(int(s2)),
                "length": int(s2 - s1 + 1),
            }
            for h_idx, (s1, s2) in enumerate(raw_helices, start=1)
        ]

        # Aligned 4x4 Kabsch transform onto reference medoid
        if jid == reference_job_id:
            medoid_transforms[jid] = list(_IDENTITY_4X4)
        else:
            common_ref_pos = sorted(set(ref_h2c.keys()) & set(h2c.keys()))
            rigid_ref_pos = [
                p
                for p in common_ref_pos
                if not _in_ranges(p, exclude_ranges)
                and mean_plddt_by_job_canon[reference_job_id].get(p, 0.0) >= rigid_core_cutoff
                and plddt_c_map.get(p, 0.0) >= rigid_core_cutoff
            ]
            non_excl_pos = [p for p in common_ref_pos if not _in_ranges(p, exclude_ranges)]
            chosen_pos = (
                rigid_ref_pos
                if len(rigid_ref_pos) >= 3
                else (non_excl_pos if len(non_excl_pos) >= 3 else common_ref_pos)
            )
            if len(chosen_pos) >= 3:
                fixed_pts = np.stack([ref_medoid_chain.ca_by_seq[ref_h2c[p]] for p in chosen_pos], axis=0)
                moving_pts = np.stack([med_chain.ca_by_seq[h2c[p]] for p in chosen_pos], axis=0)
                try:
                    _, _, mat4 = kabsch_superpose(moving_pts, fixed_pts)
                    medoid_transforms[jid] = mat4
                except ValueError:
                    medoid_transforms[jid] = list(_IDENTITY_4X4)
            else:
                medoid_transforms[jid] = list(_IDENTITY_4X4)

    # Step 4: Medoid-to-medoid pairwise comparisons
    # Full all-pairs up to FULL_PAIRWISE_MAX_JOBS; O(N) reference-vs-each above that so large cohorts scale cleanly.
    pairwise_mode = "all_pairs" if len(ordered_job_ids) <= FULL_PAIRWISE_MAX_JOBS else "reference_vs_each"
    outer_range = range(len(ordered_job_ids)) if pairwise_mode == "all_pairs" else range(1)
    pairwise_comparisons: list[dict[str, Any]] = []
    for idx_a in outer_range:
        for idx_b in range(idx_a + 1, len(ordered_job_ids)):
            jid_a = ordered_job_ids[idx_a]
            jid_b = ordered_job_ids[idx_b]
            med_a = medoid_chain_by_job[jid_a]
            med_b = medoid_chain_by_job[jid_b]
            h2c_a = canon_to_crop[jid_a]
            h2c_b = canon_to_crop[jid_b]
            plddt_a = mean_plddt_by_job_canon[jid_a]
            plddt_b = mean_plddt_by_job_canon[jid_b]
            rmsf_a = rmsf_by_job_canon[jid_a]
            rmsf_b = rmsf_by_job_canon[jid_b]

            common_pos = sorted(set(h2c_a.keys()) & set(h2c_b.keys()))
            n_common = len(common_pos)
            n_ident = sum(
                1 for p in common_pos
                if med_a.aa_by_seq.get(h2c_a[p]) == med_b.aa_by_seq.get(h2c_b[p])
            )
            seq_id_pct = round(100.0 * n_ident / float(n_common), 2) if n_common > 0 else None

            rmsd_all: float | None = None
            r_all: np.ndarray | None = None
            t_all: np.ndarray | None = None
            if n_common >= 3:
                pts_a_all = np.stack([med_a.ca_by_seq[h2c_a[p]] for p in common_pos], axis=0)
                pts_b_all = np.stack([med_b.ca_by_seq[h2c_b[p]] for p in common_pos], axis=0)
                try:
                    r_all, t_all, _, rmsd_all = _kabsch_rmsd(pts_a_all, pts_b_all)
                except ValueError:
                    rmsd_all = None

            non_excl_pos = [p for p in common_pos if not _in_ranges(p, exclude_ranges)]
            rigid_pos = [
                p
                for p in non_excl_pos
                if plddt_a.get(p, 0.0) >= rigid_core_cutoff and plddt_b.get(p, 0.0) >= rigid_core_cutoff
            ]
            rigid_used = rigid_pos if len(rigid_pos) >= 3 else non_excl_pos
            rigid_core_rmsd: float | None = None
            r_rigid: np.ndarray | None = None
            t_rigid: np.ndarray | None = None
            if len(rigid_used) >= 3:
                pts_a_rig = np.stack([med_a.ca_by_seq[h2c_a[p]] for p in rigid_used], axis=0)
                pts_b_rig = np.stack([med_b.ca_by_seq[h2c_b[p]] for p in rigid_used], axis=0)
                try:
                    r_rigid, t_rigid, _, rigid_core_rmsd = _kabsch_rmsd(pts_a_rig, pts_b_rig)
                except ValueError:
                    rigid_core_rmsd = None

            # Multi-segment subdomain RMSDs
            subdomain_rmsds: dict[str, dict[str, Any]] = {}
            sub_geom_cache: list[dict[str, Any]] = []
            combined_sub_pos_set: set[int] = set()
            for sub in subdomains:
                s_name = str(sub["name"])
                s_ranges = sub["ranges"]
                s_all = [p for p in non_excl_pos if _in_ranges(p, s_ranges)]
                s_rigid = [
                    p
                    for p in s_all
                    if plddt_a.get(p, 0.0) >= rigid_core_cutoff and plddt_b.get(p, 0.0) >= rigid_core_cutoff
                ]
                s_used = s_rigid if len(s_rigid) >= 3 else s_all
                combined_sub_pos_set.update(s_used)
                s_rmsd: float | None = None
                r_sub: np.ndarray | None = None
                t_sub: np.ndarray | None = None
                pts_a_sub: np.ndarray | None = None
                pts_b_sub: np.ndarray | None = None
                if len(s_used) >= 3:
                    pts_a_sub = np.stack([med_a.ca_by_seq[h2c_a[p]] for p in s_used], axis=0)
                    pts_b_sub = np.stack([med_b.ca_by_seq[h2c_b[p]] for p in s_used], axis=0)
                    try:
                        r_sub, t_sub, _, s_rmsd = _kabsch_rmsd(pts_a_sub, pts_b_sub)
                    except ValueError:
                        s_rmsd = None
                subdomain_rmsds[s_name] = {
                    "name": s_name,
                    "ranges": s_ranges,
                    "n_residues": len(s_used),
                    "n_rigid_residues": len(s_rigid),
                    "rmsd_angstrom": round(s_rmsd, 4) if s_rmsd is not None else None,
                }
                sub_geom_cache.append({
                    "name": s_name,
                    "r": r_sub,
                    "t": t_sub,
                    "pts_a": pts_a_sub,
                    "pts_b": pts_b_sub,
                })

            subdomains_combined_rmsd: float | None = None
            if len(combined_sub_pos_set) >= 3:
                comb_pos = sorted(combined_sub_pos_set)
                pts_a_comb = np.stack([med_a.ca_by_seq[h2c_a[p]] for p in comb_pos], axis=0)
                pts_b_comb = np.stack([med_b.ca_by_seq[h2c_b[p]] for p in comb_pos], axis=0)
                try:
                    _, _, _, subdomains_combined_rmsd = _kabsch_rmsd(pts_a_comb, pts_b_comb)
                except ValueError:
                    subdomains_combined_rmsd = None

            # Inter-subdomain hinge rotation angle & COM shift (align on subdomain i, measure on subdomain j)
            inter_subdomain_hinges: list[dict[str, Any]] = []
            for s_i in range(len(sub_geom_cache)):
                for s_j in range(s_i + 1, len(sub_geom_cache)):
                    anchor_sub = sub_geom_cache[s_i]
                    mobile_sub = sub_geom_cache[s_j]
                    hinge_deg: float | None = None
                    com_shift: float | None = None
                    post_align_rmsd: float | None = None
                    if (
                        anchor_sub["r"] is not None
                        and anchor_sub["t"] is not None
                        and mobile_sub["pts_a"] is not None
                        and mobile_sub["pts_b"] is not None
                    ):
                        p_mob_on_anchor = mobile_sub["pts_a"] @ anchor_sub["r"].T + anchor_sub["t"]
                        q_mob = mobile_sub["pts_b"]
                        post_align_rmsd = _geometric_rmsd(p_mob_on_anchor, q_mob)
                        com_p = np.sum(p_mob_on_anchor, axis=0) / float(p_mob_on_anchor.shape[0])
                        com_q = np.sum(q_mob, axis=0) / float(q_mob.shape[0])
                        com_shift = float(np.linalg.norm(com_p - com_q))
                        try:
                            r_hinge, _, _ = kabsch_superpose(p_mob_on_anchor, q_mob)
                            hinge_deg = _rotation_angle_deg(r_hinge)
                        except ValueError:
                            hinge_deg = None
                    inter_subdomain_hinges.append({
                        "anchor_subdomain": anchor_sub["name"],
                        "mobile_subdomain": mobile_sub["name"],
                        "hinge_angle_deg": round(hinge_deg, 3) if hinge_deg is not None else None,
                        "com_shift_angstrom": round(com_shift, 4) if com_shift is not None else None,
                        "post_align_rmsd_angstrom": round(post_align_rmsd, 4) if post_align_rmsd is not None else None,
                    })

            primary_hinge = inter_subdomain_hinges[0] if inter_subdomain_hinges else None

            # Contiguous Ca shift peaks (>= shift_peak_threshold_angstrom, gap tolerance <= 3)
            shift_peaks: list[dict[str, Any]] = []
            align_r = r_rigid if r_rigid is not None else r_all
            align_t = t_rigid if t_rigid is not None else t_all
            if align_r is not None and align_t is not None:
                cur_peak: dict[str, Any] | None = None
                for pos in non_excl_pos:
                    p_al = med_a.ca_by_seq[h2c_a[pos]] @ align_r.T + align_t
                    q_pt = med_b.ca_by_seq[h2c_b[pos]]
                    disp = float(np.linalg.norm(p_al - q_pt))
                    if disp >= shift_peak_threshold:
                        if cur_peak is None or (pos - int(cur_peak["end_pos"])) > 3:
                            if cur_peak is not None:
                                shift_peaks.append(cur_peak)
                            cur_peak = {
                                "start_pos": int(pos),
                                "end_pos": int(pos),
                                "peak_pos": int(pos),
                                "max_shift_angstrom": disp,
                                "_plddt_a": [float(plddt_a.get(pos, 0.0))],
                                "_plddt_b": [float(plddt_b.get(pos, 0.0))],
                                "_rmsf_a": [float(rmsf_a.get(pos, 0.0))],
                                "_rmsf_b": [float(rmsf_b.get(pos, 0.0))],
                            }
                        else:
                            cur_peak["end_pos"] = int(pos)
                            cur_peak["_plddt_a"].append(float(plddt_a.get(pos, 0.0)))
                            cur_peak["_plddt_b"].append(float(plddt_b.get(pos, 0.0)))
                            cur_peak["_rmsf_a"].append(float(rmsf_a.get(pos, 0.0)))
                            cur_peak["_rmsf_b"].append(float(rmsf_b.get(pos, 0.0)))
                            if disp > float(cur_peak["max_shift_angstrom"]):
                                cur_peak["max_shift_angstrom"] = disp
                                cur_peak["peak_pos"] = int(pos)
                if cur_peak is not None:
                    shift_peaks.append(cur_peak)

            formatted_peaks: list[dict[str, Any]] = []
            for pk in sorted(shift_peaks, key=lambda item: -float(item["max_shift_angstrom"])):
                cnt = len(pk["_plddt_a"])
                formatted_peaks.append({
                    "start_pos": int(pk["start_pos"]),
                    "end_pos": int(pk["end_pos"]),
                    "peak_pos": int(pk["peak_pos"]),
                    "max_shift_angstrom": round(float(pk["max_shift_angstrom"]), 4),
                    "n_residues": cnt,
                    "mean_plddt_a": round(sum(pk["_plddt_a"]) / float(cnt), 2),
                    "mean_plddt_b": round(sum(pk["_plddt_b"]) / float(cnt), 2),
                    "mean_rmsf_a": round(sum(pk["_rmsf_a"]) / float(cnt), 4),
                    "mean_rmsf_b": round(sum(pk["_rmsf_b"]) / float(cnt), 4),
                })

            pairwise_comparisons.append({
                "job_a_id": jid_a,
                "job_a_name": str(jobs_by_id[jid_a].name or jid_a),
                "job_b_id": jid_b,
                "job_b_name": str(jobs_by_id[jid_b].name or jid_b),
                "n_common": n_common,
                "n_rigid_core": len(rigid_pos),
                "seq_identity_pct": seq_id_pct,
                "rmsd_all_angstrom": round(rmsd_all, 4) if rmsd_all is not None else None,
                "rigid_core_rmsd_angstrom": round(rigid_core_rmsd, 4) if rigid_core_rmsd is not None else None,
                "subdomains_combined_rmsd_angstrom": (
                    round(subdomains_combined_rmsd, 4) if subdomains_combined_rmsd is not None else None
                ),
                "subdomain_rmsds": subdomain_rmsds,
                "hinge_angle_deg": primary_hinge["hinge_angle_deg"] if primary_hinge else None,
                "com_shift_angstrom": primary_hinge["com_shift_angstrom"] if primary_hinge else None,
                "inter_subdomain_hinges": inter_subdomain_hinges,
                "shift_peaks": formatted_peaks,
            })

    # Step 5: Custom pocket Ca-Ca widths across ensembles
    pocket_widths: list[dict[str, Any]] = []
    for pocket in pocket_pairs:
        lbl = str(pocket["label"])
        pos_a = int(pocket["pos_a"])
        pos_b = int(pocket["pos_b"])
        per_job: dict[str, dict[str, Any]] = {}
        for jid in ordered_job_ids:
            crop_a = canon_to_crop[jid].get(pos_a)
            crop_b = canon_to_crop[jid].get(pos_b)
            if crop_a is None or crop_b is None:
                per_job[jid] = {
                    "crop_pos_a": crop_a,
                    "crop_pos_b": crop_b,
                    "medoid_distance_angstrom": None,
                    "n_models": 0,
                    "per_model_distances": [],
                    "summary": None,
                }
                continue
            med_chain = medoid_chain_by_job[jid]
            med_d: float | None = None
            if crop_a in med_chain.ca_by_seq and crop_b in med_chain.ca_by_seq:
                med_d = round(float(np.linalg.norm(med_chain.ca_by_seq[crop_a] - med_chain.ca_by_seq[crop_b])), 4)
            dists = [
                round(float(np.linalg.norm(m.ca_by_seq[crop_a] - m.ca_by_seq[crop_b])), 4)
                for _, m in parsed_by_job[jid]
                if crop_a in m.ca_by_seq and crop_b in m.ca_by_seq
            ]
            if dists:
                summary_columns[f"pocket::{lbl}::{jid}"] = dists
            per_job[jid] = {
                "crop_pos_a": int(crop_a),
                "crop_pos_b": int(crop_b),
                "medoid_distance_angstrom": med_d,
                "n_models": len(dists),
                "per_model_distances": dists,
                "summary": None,
            }
        pocket_widths.append({
            "label": lbl,
            "pos_a": pos_a,
            "pos_b": pos_b,
            "per_job": per_job,
        })

    # Step 5b: Per-seed contact persistence & crosswalked paralog diff (R2 + R3)
    contact_persistence_by_job: dict[str, list[dict[str, Any]]] | None = None
    paralog_diff_result: dict[str, Any] | None = None
    resolved_chains_by_job: dict[str, tuple[str | None, str | None]] = {}

    eff_rec_chain = (
        (paralog_diff_pair.get("receptor_chain") if paralog_diff_pair else None)
        or receptor_chain
    )
    eff_part_chain = (
        (paralog_diff_pair.get("partner_chain") if paralog_diff_pair else None)
        or partner_chain
    )

    if compute_contact_persistence or paralog_diff_pair is not None:
        target_cp_jobs: list[str] = list(ordered_job_ids) if compute_contact_persistence else []
        if paralog_diff_pair is not None:
            for k_jid in ("job_a_id", "job_b_id", "outgroup_job_id"):
                v_jid = paralog_diff_pair.get(k_jid)
                if v_jid and v_jid not in target_cp_jobs:
                    target_cp_jobs.append(v_jid)
        contact_persistence_by_job = {}
        for jid in target_cp_jobs:
            job_designs = [d for d, _ in parsed_by_job[jid]]
            cp_rows, used_chains = compute_job_contact_persistence(
                job_designs,
                receptor_chain=eff_rec_chain,
                partner_chain=eff_part_chain,
                distance_cutoff_angstrom=contact_cutoff,
            )
            contact_persistence_by_job[jid] = cp_rows
            resolved_chains_by_job[jid] = used_chains

    if paralog_diff_pair is not None and contact_persistence_by_job is not None:
        p_job_a = str(paralog_diff_pair["job_a_id"])
        p_job_b = str(paralog_diff_pair["job_b_id"])
        p_job_out = paralog_diff_pair.get("outgroup_job_id")

        def _build_res_to_ref(jid: str) -> dict[int, int]:
            jname = str(jobs_by_id[jid].name or jid)
            explicit = None
            if residue_crosswalk:
                explicit = residue_crosswalk.get(jid) or residue_crosswalk.get(jname)
            if explicit:
                return {int(k): int(v) for k, v in explicit.items()}
            used_rec = resolved_chains_by_job.get(jid, (eff_rec_chain, eff_part_chain))[0]
            if used_rec is None or used_rec == anchor_chain:
                return dict(crop_to_canon.get(jid, {}))
            return {}

        med_design_a = medoid_design_by_job[p_job_a]
        med_design_b = medoid_design_by_job[p_job_b]
        pae_rows = list(
            (
                await session.execute(
                    select(Design.id, Design.pae_matrix).where(
                        Design.id.in_([med_design_a.id, med_design_b.id])
                    )
                )
            ).all()
        )
        pae_by_did = {str(r[0]): r[1] for r in pae_rows}

        used_a = resolved_chains_by_job.get(p_job_a, (eff_rec_chain, eff_part_chain))
        used_b = resolved_chains_by_job.get(p_job_b, (eff_rec_chain, eff_part_chain))
        resolved_rec = eff_rec_chain or used_a[0] or used_b[0]
        resolved_part = eff_part_chain or used_a[1] or used_b[1]

        paralog_diff_result = compute_paralog_diff(
            job_a_id=p_job_a,
            job_b_id=p_job_b,
            outgroup_job_id=str(p_job_out) if p_job_out else None,
            contacts_a=contact_persistence_by_job.get(p_job_a, []),
            contacts_b=contact_persistence_by_job.get(p_job_b, []),
            contacts_outgroup=(contact_persistence_by_job.get(str(p_job_out), []) if p_job_out else None),
            res_to_ref_a=_build_res_to_ref(p_job_a),
            res_to_ref_b=_build_res_to_ref(p_job_b),
            res_to_ref_out=(_build_res_to_ref(str(p_job_out)) if p_job_out else None),
            receptor_chain=resolved_rec,
            partner_chain=resolved_part,
            distance_cutoff_angstrom=contact_cutoff,
            medoid_path_a=_resolve_structure_path(med_design_a.pdb_path),
            medoid_path_b=_resolve_structure_path(med_design_b.pdb_path),
            pae_matrix_a=pae_by_did.get(str(med_design_a.id)),
            pae_matrix_b=pae_by_did.get(str(med_design_b.id)),
        )
        delta_vals = [float(d["delta_persistence"]) for d in paralog_diff_result["contact_diffs"]]
        if delta_vals:
            summary_columns["paralog_diff::delta_persistence"] = delta_vals

    # Step 6: Delegate ALL ensemble descriptive summaries (within-RMSD + pocket widths) to Stats Toolkit
    desc_cols_out: dict[str, dict[str, Any]] = {}
    if summary_columns and not toolkit_unavailable and workspace_id is not None:
        all_keys = list(summary_columns.keys())
        chunk_size = 4500
        for chunk_idx in range(0, len(all_keys), chunk_size):
            chunk_keys = all_keys[chunk_idx : chunk_idx + chunk_size]
            try:
                run_ref, desc_out = active_client.run_tool(
                    workspace_id,
                    "descriptive.summary",
                    {
                        "columns": {k: summary_columns[k] for k in chunk_keys},
                        "histogram_bins": 10,
                        "shared_bins": False,
                    },
                    idempotency_key=f"{idem_prefix}:desc:{chunk_idx}",
                )
                _record_tool_invoked(st_block, "descriptive.summary")
                run_key = "descriptive_summary" if chunk_idx == 0 else f"descriptive_summary:{chunk_idx}"
                st_block["runs"][run_key] = run_ref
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
                    partial_errors.append("descriptive.summary: unavailable")
                break
            except StatsToolkitError as exc:
                partial_errors.append(f"descriptive.summary: {exc}")

    st_block["descriptive_columns"] = desc_cols_out

    # Hydrate pocket summaries strictly from Stats Toolkit descriptive.summary
    for pocket in pocket_widths:
        lbl = str(pocket["label"])
        for jid, cell in pocket["per_job"].items():
            cell["summary"] = _format_descriptive_summary(desc_cols_out.get(f"pocket::{lbl}::{jid}"))

    # Finalize Stats Toolkit status
    if toolkit_unavailable:
        st_block["status"] = "unavailable"
        st_block["reason"] = st_block.get("reason") or STATS_TOOLKIT_UNAVAILABLE_REASON
    elif not st_block["tools_invoked"]:
        # e.g. single 1-model job with no pockets -> no cross-model statistics needed
        st_block["status"] = "not_applicable" if not partial_errors else "unavailable"
        st_block["reason"] = "; ".join(partial_errors) if partial_errors else None
    elif partial_errors:
        st_block["status"] = "partial"
        st_block["reason"] = "; ".join(partial_errors[:5])
    else:
        st_block["status"] = "ready"
        st_block["reason"] = None

    # Step 7: Write immutable Parquet artifacts
    parquet_artifacts = _write_cross_parquet_tables(
        cache_key,
        rmsf_rows=rmsf_parquet_rows,
        within_rmsd_rows=within_rmsd_parquet_rows,
        paralog_diff_rows=(paralog_diff_result["contact_diffs"] if paralog_diff_result is not None else None),
    )

    if paralog_diff_result is not None:
        paralog_diff_result["delta_persistence_summary"] = _format_descriptive_summary(
            desc_cols_out.get("paralog_diff::delta_persistence")
        )
        pdiff_artifact = parquet_artifacts.get("paralog_diff")
        if pdiff_artifact and not toolkit_unavailable and workspace_id is not None:
            pdiff_path = Path(str(pdiff_artifact["path"]))
            ds_name = f"bms_paralog_diff_{bms_run_id}"
            try:
                if translate_local_parquet_path(pdiff_path) is not None:
                    ds_meta = active_client.register_local_parquet(
                        local_path=pdiff_path,
                        name=ds_name,
                        workspace_id=workspace_id,
                        expected_sha256=str(pdiff_artifact["sha256"]),
                    )
                else:
                    ds_meta = active_client.import_parquet_bytes(
                        workspace_id,
                        ds_name,
                        pdiff_path.read_bytes(),
                        filename="paralog_diff.parquet",
                    )
                ds_ref = {
                    "dataset_version_id": ds_meta.get("dataset_version_id"),
                    "workspace_id": ds_meta.get("workspace_id") or workspace_id,
                    "name": ds_meta.get("name") or ds_name,
                    "parquet_path": str(pdiff_path),
                    "rows": int(pdiff_artifact["rows"]),
                }
                paralog_diff_result["stats_toolkit_dataset"] = ds_ref
                st_block.setdefault("datasets", {})["paralog_diff"] = ds_ref
            except (StatsToolkitUnavailableError, StatsToolkitError) as exc:
                partial_errors.append(f"paralog_diff_export: {exc}")

    # Step 8: Assemble per-job summary records
    jobs_output: list[dict[str, Any]] = []
    for jid in ordered_job_ids:
        job = jobs_by_id[jid]
        models = parsed_by_job[jid]
        med_idx = medoid_idx_by_job[jid]
        med_design = medoid_design_by_job[jid]
        med_chain = medoid_chain_by_job[jid]
        seed, sample = parse_seed_and_sample(med_design)
        dmat = dmat_by_job[jid]
        n = len(models)

        within_summary = _format_descriptive_summary(desc_cols_out.get(f"within_rmsd::{jid}"))
        rmsf_vals = [rmsf_by_job_crop[jid][s] for s in common_seqs_by_job[jid]]
        mean_rmsf = round(sum(rmsf_vals) / float(len(rmsf_vals)), 4) if rmsf_vals else 0.0
        peak_rmsf = round(max(rmsf_vals), 4) if rmsf_vals else 0.0

        jobs_output.append({
            "job_id": jid,
            "job_name": str(job.name or jid),
            "chain_labels": resolve_job_chain_labels(job),
            "anchor_chain": anchor_chain,
            "is_reference": bool(jid == reference_job_id),
            "n_models": n,
            "anchor_length": len(med_chain.crop_positions),
            "mapped_canonical_residues": len(canon_to_crop[jid]),
            "medoid_index": int(med_idx),
            "medoid_design_id": str(med_design.id),
            "medoid_design_name": str(med_design.name),
            "medoid_display_label": format_model_display_label(med_design, seed, sample, med_idx),
            "medoid_plddt": _safe_float(med_design.plddt_overall),
            "medoid_selection_method": medoid_method_by_job[jid],
            "within_rmsd_summary": within_summary,
            "pairwise_rmsd_matrix": (
                [[round(float(dmat[i, j]), 4) for j in range(n)] for i in range(n)]
                if n <= 100
                else None
            ),
            "mean_rmsf_angstrom": mean_rmsf,
            "peak_rmsf_angstrom": peak_rmsf,
            "helix_spans": helix_spans_by_job[jid],
            "transform_row_major_4x4": medoid_transforms[jid],
            "aligned_cif_url": f"/api/analytics/structural-cross-analysis/{bms_run_id}/aligned-cif?job_id={jid}",
        })

    # Per-canonical-position RMSF track (cap inline JSON to 48 jobs; full cohort is in rmsf.parquet)
    track_job_ids = ordered_job_ids[:48] if len(ordered_job_ids) > 48 else ordered_job_ids
    all_canon_positions = sorted({hp for jid in track_job_ids for hp in rmsf_by_job_canon[jid].keys()})
    residue_rmsf_track: list[dict[str, Any]] = []
    for hp in all_canon_positions:
        per_job_rmsf: dict[str, float] = {}
        per_job_plddt: dict[str, float] = {}
        for jid in track_job_ids:
            if hp in rmsf_by_job_canon[jid]:
                per_job_rmsf[jid] = round(float(rmsf_by_job_canon[jid][hp]), 4)
            if hp in mean_plddt_by_job_canon[jid]:
                per_job_plddt[jid] = round(float(mean_plddt_by_job_canon[jid][hp]), 2)
        residue_rmsf_track.append({
            "canonical_pos": int(hp),
            "canonical_label": canon_label_by_pos.get(hp, str(hp)),
            "subdomain": _subdomain_for_pos(hp, subdomains),
            "per_job_rmsf": per_job_rmsf,
            "per_job_plddt": per_job_plddt,
        })

    full_result: dict[str, Any] = {
        "selection_signature": selection_signature,
        "config": cfg,
        "pairwise_mode": pairwise_mode,
        "jobs": jobs_output,
        "pairwise_comparisons": pairwise_comparisons,
        "pocket_widths": pocket_widths,
        "residue_rmsf": residue_rmsf_track,
        "contact_persistence": contact_persistence_by_job,
        "paralog_diff": paralog_diff_result,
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
        "n_pairs": len(pairwise_comparisons),
        "n_pockets": len(pocket_widths),
        "stats_toolkit_status": st_block["status"],
        "tools_invoked": list(st_block["tools_invoked"]),
        "parquet_artifacts": parquet_artifacts,
    }
    return full_result, summary_payload, None, primary_stats_run


def format_structural_cross_analysis_response(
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
            "jobs": [],
            "pairwise_comparisons": [],
            "pocket_widths": [],
            "residue_rmsf": [],
            "contact_persistence": None,
            "paralog_diff": None,
            "parquet_artifacts": {},
            "stats_toolkit_status": default_st,
            "stats_toolkit": _empty_stats_toolkit_block(status=default_st, reason=error_message),
        }

    jobs_out = [dict(item) for item in (full_result.get("jobs") or []) if isinstance(item, Mapping)]
    for item in jobs_out:
        jid = item.get("job_id")
        if jid:
            item["aligned_cif_url"] = f"/api/analytics/structural-cross-analysis/{run_id}/aligned-cif?job_id={jid}"

    st_block = dict(full_result.get("stats_toolkit") or _empty_stats_toolkit_block())
    return {
        "run_id": run_id,
        "status": status,
        "cache_hit": bool(cache_hit),
        "selection_signature": str(full_result.get("selection_signature") or selection_signature),
        "error_message": error_message,
        "config": dict(full_result.get("config") or config),
        "pairwise_mode": str(full_result.get("pairwise_mode") or "all_pairs"),
        "jobs": jobs_out,
        "pairwise_comparisons": list(full_result.get("pairwise_comparisons") or []),
        "pocket_widths": list(full_result.get("pocket_widths") or []),
        "residue_rmsf": list(full_result.get("residue_rmsf") or []),
        "contact_persistence": full_result.get("contact_persistence"),
        "paralog_diff": full_result.get("paralog_diff"),
        "parquet_artifacts": dict(full_result.get("parquet_artifacts") or {}),
        "stats_toolkit_status": str(full_result.get("stats_toolkit_status") or st_block.get("status") or "unavailable"),
        "stats_toolkit": st_block,
    }


def build_cross_analysis_population_sources(
    job_ids: Sequence[str],
    *,
    groups_by_job_id: Mapping[str, str] | None = None,
    conditions_by_job_id: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Build uncapped unified population source specs for structural cross-analysis jobs (R2.05/R2.22)."""
    ordered = _normalize_str_list(job_ids)
    sources: list[dict[str, Any]] = []
    for jid in ordered:
        entry: dict[str, Any] = {
            "source_kind": "structure_prediction",
            "job_id": jid,
            "source_id": jid,
            "group": str(groups_by_job_id[jid]) if (groups_by_job_id and jid in groups_by_job_id) else jid,
        }
        if conditions_by_job_id and jid in conditions_by_job_id:
            entry["condition"] = str(conditions_by_job_id[jid])
        sources.append(entry)
    return sources


async def project_cross_analysis_population(
    session: AsyncSession,
    *,
    job_ids: Sequence[str],
    definition: Mapping[str, Any],
    groups_by_job_id: Mapping[str, str] | None = None,
    conditions_by_job_id: Mapping[str, str] | None = None,
    current_user: Any = None,
):
    """Project the full cross-analysis job set into PopulationProjectionResult without representative truncation."""
    from services.populations import project_population_observations

    sources = build_cross_analysis_population_sources(
        job_ids,
        groups_by_job_id=groups_by_job_id,
        conditions_by_job_id=conditions_by_job_id,
    )
    return await project_population_observations(
        session,
        sources=sources,
        definition=definition,
        current_user=current_user,
    )


__all__ = [
    "STRUCTURAL_CROSS_ANALYSIS_V1",
    "ParsedBackboneChain",
    "build_cross_analysis_population_sources",
    "compute_structural_cross_analysis",
    "compute_structural_cross_analysis_selection_signature",
    "format_structural_cross_analysis_response",
    "normalize_exclude_ranges",
    "normalize_pocket_pairs",
    "normalize_residue_crosswalk",
    "normalize_structural_cross_analysis_params",
    "normalize_paralog_diff_pair",
    "normalize_subdomains",
    "parse_backbone_chain",
    "project_cross_analysis_population",
    "compute_job_contact_persistence",
    "compute_model_interchain_contacts",
    "compute_paralog_diff",
]
