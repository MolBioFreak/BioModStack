"""Cohort structural comparison engine (Slice 4: cohort_structural_compare_v1).

Computes ONLY 3D structural geometry, Bio.Align sequence correspondence,
confidence-filtered Kabsch 4x4 superpositions, heavy-atom interface contact
counts (< cutoff), per-residue pLDDT / apo-to-holo delta-pLDDT tracks, and
immutable Parquet feature tables in BMS.

ALL statistical summaries, stratified summaries, group tests, Clopper-Pearson
CIs, Fisher exact tests, BH-FDR adjustments, correlation matrices, Pareto
fronts, and PCA ordinations are delegated to BioModStack Stats Toolkit via
StatsToolkitClient (with zero-copy local Parquet import + inline fallback).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Mapping, Sequence

from Bio.Align import PairwiseAligner, substitution_matrices
import gemmi
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from scipy.spatial import cKDTree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from database import Design, Job
from paths import get_scientific_artifact_root, resolve_runtime_data_path
from services import stats_toolkit_client
from services.stats_toolkit_client import (
    STATS_TOOLKIT_UNAVAILABLE_REASON,
    StatsToolkitClient,
    StatsToolkitError,
    StatsToolkitUnavailableError,
)

COHORT_STRUCTURAL_COMPARE_ANALYSIS = "cohort_structural_compare_v1"
DEFAULT_PLDDT_THRESHOLD = 80.0
DEFAULT_CONTACT_CUTOFF_ANGSTROM = 4.5
VALID_ALIGNMENT_MODES = frozenset({"sequence_global", "residue_number"})

_IDENTITY_4X4: list[float] = [
    1.0, 0.0, 0.0, 0.0,
    0.0, 1.0, 0.0, 0.0,
    0.0, 0.0, 1.0, 0.0,
    0.0, 0.0, 0.0, 1.0,
]

_BLOSUM62_ALPHABET = frozenset("ARNDCQEGHILKMFPSTWYVBZX*")
_SEED_RE = re.compile(r"(?:^|[_\-./\s])(?:seed|s)[_\-]?(\d+)(?:$|[_\-./\s])", re.IGNORECASE)
_SAMPLE_RE = re.compile(r"(?:^|[_\-./\s])(?:sample|model|prediction|pred|rank)[_\-]?(\d+)(?:$|[_\-./\s])", re.IGNORECASE)
_UUID_LIKE_RE = re.compile(r"[a-f0-9]{24,}|[a-f0-9]{8}-[a-f0-9-]{27,}", re.IGNORECASE)

_MODEL_METRIC_KEYS: tuple[str, ...] = (
    "iptm",
    "ptm",
    "conf_score",
    "core_rmsd",
    "partner_lrmsd",
    "partner_tilt_deg",
    "interface_contact_count",
    "mean_anchor_plddt",
    "mean_interface_plddt",
)

_RUN_MEDIAN_FIELD_MAP: tuple[tuple[str, str], ...] = (
    ("core_rmsd", "core_rmsd_median"),
    ("partner_lrmsd", "partner_lrmsd_median"),
    ("partner_tilt_deg", "partner_tilt_deg_median"),
    ("iptm", "iptm_median"),
    ("ptm", "ptm_median"),
)

_HIERARCHICAL_METRICS: tuple[str, ...] = (
    "iptm",
    "ptm",
    "conf_score",
    "core_rmsd",
    "partner_lrmsd",
    "partner_tilt_deg",
    "interface_contact_count",
)

_GROUP_TEST_METRICS: tuple[str, ...] = (
    "iptm",
    "ptm",
    "conf_score",
    "core_rmsd",
    "partner_lrmsd",
    "partner_tilt_deg",
    "interface_contact_count",
    "mean_anchor_plddt",
    "mean_interface_plddt",
)

_PARETO_CANDIDATE_OBJECTIVES: tuple[tuple[str, str], ...] = (
    ("iptm", "max"),
    ("core_rmsd", "min"),
    ("partner_lrmsd", "min"),
    ("interface_contact_count", "max"),
    ("mean_anchor_plddt", "max"),
)

_STANDARD_AA_3_TO_1: dict[str, str] = {
    "ALA": "A", "ARG": "R", "ASN": "N", "ASP": "D", "CYS": "C",
    "GLN": "Q", "GLU": "E", "GLY": "G", "HIS": "H", "ILE": "I",
    "LEU": "L", "LYS": "K", "MET": "M", "PHE": "F", "PRO": "P",
    "SER": "S", "THR": "T", "TRP": "W", "TYR": "Y", "VAL": "V",
    "MSE": "M", "SEC": "U", "PYL": "O", "UNK": "X",
}


@dataclass(frozen=True)
class ParsedResidue:
    index: int
    aa: str
    res_num: int
    icode: str
    label: str
    ca_coord: np.ndarray
    heavy_coords: np.ndarray
    plddt: float


@dataclass(frozen=True)
class ParsedChain:
    chain_id: str
    sequence: str
    residues: tuple[ParsedResidue, ...]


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


def normalize_cohort_structural_compare_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    params = dict(raw or {})
    ordered_job_ids = _normalize_str_list(params.get("job_ids"))
    if not ordered_job_ids:
        raise ValueError("job_ids must contain at least one job ID")

    raw_ref = params.get("reference_job_id")
    ref_job_id = str(raw_ref).strip() if raw_ref is not None and str(raw_ref).strip() else ordered_job_ids[0]
    if ref_job_id not in ordered_job_ids:
        raise ValueError(f"reference_job_id '{ref_job_id}' must be one of job_ids")

    anchor_chain = str(params.get("anchor_chain") or "A").strip()
    if not anchor_chain:
        raise ValueError("anchor_chain must be a non-empty chain ID")

    if "partner_chain" not in params:
        partner_chain: str | None = "B"
    else:
        raw_partner = params.get("partner_chain")
        partner_chain = str(raw_partner).strip() if raw_partner is not None and str(raw_partner).strip() else None

    apo_job_ids = sorted(_normalize_str_list(params.get("apo_job_ids")))

    try:
        plddt_threshold = float(params.get("plddt_threshold", DEFAULT_PLDDT_THRESHOLD))
    except (TypeError, ValueError) as exc:
        raise ValueError("plddt_threshold must be a number between 0 and 100") from exc
    if not math.isfinite(plddt_threshold) or plddt_threshold < 0.0 or plddt_threshold > 100.0:
        raise ValueError("plddt_threshold must be between 0 and 100")

    try:
        contact_cutoff = float(params.get("contact_cutoff_angstrom", DEFAULT_CONTACT_CUTOFF_ANGSTROM))
    except (TypeError, ValueError) as exc:
        raise ValueError("contact_cutoff_angstrom must be a positive number <= 20") from exc
    if not math.isfinite(contact_cutoff) or contact_cutoff <= 0.0 or contact_cutoff > 20.0:
        raise ValueError("contact_cutoff_angstrom must be in (0, 20]")

    alignment_mode = str(params.get("alignment_mode") or "sequence_global").strip().lower()
    if alignment_mode not in VALID_ALIGNMENT_MODES:
        raise ValueError(f"Unsupported alignment_mode: {alignment_mode}")

    raw_ref_seq = params.get("reference_sequence")
    if raw_ref_seq is not None and str(raw_ref_seq).strip():
        ref_seq = re.sub(r"\s+", "", str(raw_ref_seq)).upper()
        if not ref_seq.isalpha():
            raise ValueError("reference_sequence must contain only amino-acid letters")
    else:
        ref_seq = None

    raw_offset = params.get("reference_numbering_offset", 1)
    if isinstance(raw_offset, bool):
        raise ValueError("reference_numbering_offset must be an integer")
    try:
        ref_offset = int(raw_offset if raw_offset is not None else 1)
    except (TypeError, ValueError) as exc:
        raise ValueError("reference_numbering_offset must be an integer") from exc

    raw_ref_label = params.get("reference_label")
    ref_label = str(raw_ref_label).strip()[:120] if raw_ref_label is not None and str(raw_ref_label).strip() else None

    raw_max_models = params.get("max_models_per_job")
    if raw_max_models is None:
        max_models_per_job: int | None = None
    else:
        if isinstance(raw_max_models, bool):
            raise ValueError("max_models_per_job must be a positive integer")
        try:
            max_models_per_job = int(raw_max_models)
        except (TypeError, ValueError) as exc:
            raise ValueError("max_models_per_job must be a positive integer") from exc
        if max_models_per_job < 1:
            raise ValueError("max_models_per_job must be >= 1")

    return {
        "job_ids": sorted(ordered_job_ids),
        "reference_job_id": ref_job_id,
        "anchor_chain": anchor_chain,
        "partner_chain": partner_chain,
        "apo_job_ids": apo_job_ids,
        "plddt_threshold": plddt_threshold,
        "contact_cutoff_angstrom": contact_cutoff,
        "alignment_mode": alignment_mode,
        "reference_sequence": ref_seq,
        "reference_numbering_offset": ref_offset,
        "reference_label": ref_label,
        "max_models_per_job": max_models_per_job,
    }


def resolve_job_chain_labels(job: Job | None) -> dict[str, str]:
    """Resolve effective chain display labels from job.params (compatible with Lane A)."""
    if job is None:
        return {}
    try:
        from services.chain_labels import resolve_job_chain_labels as _lane_a_resolve
        resolved = _lane_a_resolve(job)
        if isinstance(resolved, dict):
            return {str(k): str(v) for k, v in resolved.items() if str(k).strip() and str(v).strip()}
    except Exception:
        pass

    params = job.params if isinstance(job.params, dict) else {}
    labels: dict[str, str] = {}

    components = params.get("complex_components")
    if isinstance(components, list):
        for comp in components:
            if not isinstance(comp, dict):
                continue
            name = (
                comp.get("name")
                or comp.get("display_name")
                or comp.get("label")
                or comp.get("title")
            )
            clean_name = str(name).strip()[:120] if name is not None else ""
            if not clean_name:
                continue
            raw_chains = comp.get("chain_ids")
            if isinstance(raw_chains, list):
                chain_ids = [str(c).strip() for c in raw_chains if str(c).strip()]
            else:
                single = comp.get("chain_id") or comp.get("id")
                chain_ids = [str(single).strip()] if single is not None and str(single).strip() else []
            for cid in chain_ids:
                labels[cid] = clean_name

    explicit = params.get("chain_labels")
    if isinstance(explicit, dict):
        for raw_cid, raw_val in explicit.items():
            cid = str(raw_cid).strip()
            if not cid:
                continue
            val = str(raw_val).strip()[:120] if raw_val is not None else ""
            if val:
                labels[cid] = val
            else:
                labels.pop(cid, None)
    return labels


def parse_seed_and_sample(design: Design) -> tuple[int | None, int | None]:
    """Extract (seed, sample) from native_sample/provenance, design name, or pdb_path."""
    seed: int | None = None
    sample: int | None = None

    def _as_int(val: Any) -> int | None:
        if isinstance(val, bool) or val is None:
            return None
        try:
            return int(val)
        except (TypeError, ValueError):
            return None

    sources: list[dict[str, Any]] = []
    for container in (design.provenance, design.confidence_metrics):
        if isinstance(container, dict):
            sources.append(container)
            for nested_key in ("native_sample", "native_producer", "sample_metadata"):
                nested = container.get(nested_key)
                if isinstance(nested, dict):
                    sources.append(nested)

    for src in sources:
        if seed is None:
            for k in ("seed", "producer_seed", "random_seed"):
                cand = _as_int(src.get(k))
                if cand is not None:
                    seed = cand
                    break
        if sample is None:
            for k in ("sample", "sample_index", "producer_sample", "model_index", "producer_rank"):
                cand = _as_int(src.get(k))
                if cand is not None:
                    sample = cand
                    break

    text_candidates: list[str] = []
    if design.name:
        text_candidates.append(str(design.name))
    if design.pdb_path:
        from pathlib import PurePosixPath
        pdb_p = PurePosixPath(str(design.pdb_path).replace("\\", "/"))
        text_candidates.append(pdb_p.stem)
        text_candidates.extend(part for part in reversed(pdb_p.parts[:-1]) if part)

    for text in text_candidates:
        if seed is None:
            m = _SEED_RE.search(text)
            if m:
                seed = int(m.group(1))
        if sample is None:
            m = _SAMPLE_RE.search(text)
            if m:
                sample = int(m.group(1))
        if seed is not None and sample is not None:
            break

    return seed, sample


def format_model_display_label(design: Design, seed: int | None, sample: int | None, index: int) -> str:
    if seed is not None and sample is not None:
        return f"s{seed} · #{sample + 1}"
    if seed is not None:
        return f"s{seed}"
    if sample is not None:
        return f"#{sample + 1}"
    name = str(design.name or "").strip()
    if name and len(name) <= 48 and not _UUID_LIKE_RE.search(name):
        return name
    return f"Model {index + 1}"


def _resolve_structure_path(path_str: str | None) -> Path:
    raw = Path(str(path_str or "")).expanduser()
    return resolve_runtime_data_path(raw)


async def compute_cohort_selection_signature(
    session: AsyncSession,
    normalized_params: dict[str, Any],
) -> str:
    """Compute deterministic SHA-256 selection_signature covering config, jobs, and designs."""
    all_job_ids = sorted(set(normalized_params["job_ids"]) | set(normalized_params.get("apo_job_ids") or []))
    jobs_rows = list(
        (await session.execute(select(Job).where(Job.id.in_(all_job_ids)).order_by(Job.id.asc()))).scalars().all()
    )
    design_rows = list(
        (
            await session.execute(
                select(
                    Design.id,
                    Design.job_id,
                    Design.name,
                    Design.pdb_path,
                    Design.iptm,
                    Design.ptm,
                    Design.conf_score,
                    Design.plddt_overall,
                )
                .where(Design.job_id.in_(all_job_ids))
                .order_by(Design.job_id.asc(), Design.id.asc())
            )
        ).all()
    )

    design_fingerprints: list[dict[str, Any]] = []
    for row in design_rows:
        pdb_path = _resolve_structure_path(row.pdb_path)
        if pdb_path.exists():
            st = pdb_path.stat()
            file_fp: dict[str, Any] = {"exists": True, "size": int(st.st_size), "mtime_ns": int(st.st_mtime_ns)}
        else:
            file_fp = {"exists": False, "path": str(pdb_path)}
        design_fingerprints.append({
            "id": str(row.id),
            "job_id": str(row.job_id),
            "name": str(row.name),
            "file": file_fp,
            "iptm": _safe_float(row.iptm),
            "ptm": _safe_float(row.ptm),
            "conf_score": _safe_float(row.conf_score),
            "plddt_overall": _safe_float(row.plddt_overall),
        })

    payload = {
        "analysis_type": COHORT_STRUCTURAL_COMPARE_ANALYSIS,
        "params": normalized_params,
        "jobs": [
            {
                "id": str(j.id),
                "name": str(j.name),
                "chain_labels": resolve_job_chain_labels(j),
            }
            for j in jobs_rows
        ],
        "designs": design_fingerprints,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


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


def _extract_chain_residues(chain: gemmi.Chain) -> ParsedChain:
    raw_residues: list[tuple[str, int, str, np.ndarray, np.ndarray, float]] = []
    max_b = 0.0
    for res in chain:
        ca_atom = None
        heavy_list: list[list[float]] = []
        for atom in res.first_conformer():
            if atom.name == "CA" and ca_atom is None:
                ca_atom = atom
            is_h = atom.is_hydrogen() or (atom.element.name == "X" and atom.name.strip().startswith("H"))
            if not is_h:
                heavy_list.append([float(atom.pos.x), float(atom.pos.y), float(atom.pos.z)])
        if ca_atom is None or not heavy_list:
            continue
        aa = _residue_one_letter(res.name)
        res_num = int(res.seqid.num)
        icode = str(res.seqid.icode or "").strip()
        b_val = float(ca_atom.b_iso) if math.isfinite(float(ca_atom.b_iso)) else 0.0
        if b_val > max_b:
            max_b = b_val
        ca_coord = np.array([float(ca_atom.pos.x), float(ca_atom.pos.y), float(ca_atom.pos.z)], dtype=np.float64)
        heavy_coords = np.asarray(heavy_list, dtype=np.float64)
        raw_residues.append((aa, res_num, icode, ca_coord, heavy_coords, b_val))

    plddt_scale = 100.0 if (0.0 < max_b <= 1.0 + 1e-6) else 1.0
    parsed: list[ParsedResidue] = []
    seq_chars: list[str] = []
    for idx, (aa, res_num, icode, ca_coord, heavy_coords, b_val) in enumerate(raw_residues):
        plddt = max(0.0, min(100.0, b_val * plddt_scale))
        label = f"{aa}{res_num}{icode}"
        parsed.append(
            ParsedResidue(
                index=idx,
                aa=aa,
                res_num=res_num,
                icode=icode,
                label=label,
                ca_coord=ca_coord,
                heavy_coords=heavy_coords,
                plddt=plddt,
            )
        )
        seq_chars.append(aa)
    return ParsedChain(chain_id=str(chain.name), sequence="".join(seq_chars), residues=tuple(parsed))


def parse_structure_chains(
    structure_path: Path,
    anchor_chain: str,
    partner_chain: str | None,
) -> tuple[ParsedChain, ParsedChain | None]:
    """Parse anchor and optional partner chains read-only using gemmi."""
    if not structure_path.exists():
        raise FileNotFoundError(f"Structure file not found: {structure_path}")
    st = gemmi.read_structure(str(structure_path))
    if len(st) == 0:
        raise ValueError(f"Structure contains no models: {structure_path}")
    model = st[0]

    anchor_obj = model.find_chain(anchor_chain)
    if anchor_obj is None:
        available = [ch.name for ch in model]
        raise ValueError(f"Anchor chain '{anchor_chain}' not found in {structure_path.name} (available: {available})")
    parsed_anchor = _extract_chain_residues(anchor_obj)
    if not parsed_anchor.residues:
        raise ValueError(f"Anchor chain '{anchor_chain}' has no polymer CA residues in {structure_path.name}")

    parsed_partner: ParsedChain | None = None
    if partner_chain:
        partner_obj = model.find_chain(partner_chain)
        if partner_obj is not None:
            cand = _extract_chain_residues(partner_obj)
            if cand.residues:
                parsed_partner = cand

    return parsed_anchor, parsed_partner


def _sanitize_blosum_seq(seq: str) -> str:
    return "".join(ch if ch in _BLOSUM62_ALPHABET else "X" for ch in seq.upper())


def _build_global_aligner() -> PairwiseAligner:
    aligner = PairwiseAligner()
    aligner.mode = "global"
    try:
        aligner.substitution_matrix = substitution_matrices.load("BLOSUM62")
        aligner.open_gap_score = -10.0
        aligner.extend_gap_score = -0.5
    except Exception:
        aligner.match_score = 2.0
        aligner.mismatch_score = -1.0
        aligner.open_gap_score = -5.0
        aligner.extend_gap_score = -0.5
    return aligner


def align_sequences_global(seq_ref: str, seq_query: str) -> list[tuple[int, int]]:
    """Global pairwise sequence alignment via Bio.Align.PairwiseAligner -> (ref_idx, query_idx) pairs."""
    if not seq_ref or not seq_query:
        return []
    if seq_ref == seq_query:
        return [(i, i) for i in range(len(seq_ref))]
    aligner = _build_global_aligner()
    s_ref = _sanitize_blosum_seq(seq_ref)
    s_qry = _sanitize_blosum_seq(seq_query)
    alignment = aligner.align(s_ref, s_qry)[0]
    pairs: list[tuple[int, int]] = []
    ref_blocks, qry_blocks = alignment.aligned
    for (r_start, r_end), (q_start, q_end) in zip(ref_blocks, qry_blocks):
        span = min(int(r_end) - int(r_start), int(q_end) - int(q_start))
        for offset in range(span):
            pairs.append((int(r_start) + offset, int(q_start) + offset))
    return pairs


def align_chains(
    ref_chain: ParsedChain,
    query_chain: ParsedChain,
    alignment_mode: str = "sequence_global",
) -> list[tuple[int, int]]:
    if alignment_mode == "residue_number":
        query_by_key = {(r.res_num, r.icode): r.index for r in query_chain.residues}
        pairs: list[tuple[int, int]] = []
        for ref_res in ref_chain.residues:
            q_idx = query_by_key.get((ref_res.res_num, ref_res.icode))
            if q_idx is not None:
                pairs.append((ref_res.index, q_idx))
        return pairs
    return align_sequences_global(ref_chain.sequence, query_chain.sequence)


def _sequence_identity(seq_a: str, seq_b: str) -> float:
    if not seq_a or not seq_b:
        return 0.0
    if seq_a == seq_b:
        return 1.0
    pairs = align_sequences_global(seq_a, seq_b)
    matches = sum(1 for i, j in pairs if seq_a[i] == seq_b[j])
    return float(matches) / float(max(len(seq_a), len(seq_b)))


def kabsch_superpose(moving: np.ndarray, fixed: np.ndarray) -> tuple[np.ndarray, np.ndarray, list[float]]:
    """Kabsch SVD superposition returning (R, t, row_major_4x4) with column-vector convention p' = R @ p + t.

    Delegates to ``services.populations.geometry.kabsch_superpose_proper`` so proper SO(3)
    rotation enforcement (det(R) == +1, rejecting reflections) is shared across BMS.

    Matches MolstarDirectAdapter.ts Mat4.ofRows layout:
      [R00, R01, R02, tx, R10, R11, R12, ty, R20, R21, R22, tz, 0, 0, 0, 1]
    """
    from services.populations.geometry import kabsch_superpose_proper

    rotation, translation, mat4, _det_r = kabsch_superpose_proper(moving, fixed)
    return rotation, translation, mat4


def _geometric_rmsd(coords_a: np.ndarray, coords_b: np.ndarray) -> float:
    diff = coords_a - coords_b
    sq_sum = float(np.sum(diff * diff))
    return math.sqrt(sq_sum / float(coords_a.shape[0]))


def _compute_anchor_superposition(
    ref_anchor: ParsedChain,
    query_anchor: ParsedChain,
    aligned_pairs: list[tuple[int, int]],
    plddt_threshold: float,
    *,
    is_reference_self: bool = False,
) -> tuple[np.ndarray, np.ndarray, list[float], float | None, int]:
    if not aligned_pairs:
        return np.eye(3, dtype=np.float64), np.zeros(3, dtype=np.float64), list(_IDENTITY_4X4), None, 0

    core_pairs = [
        (r_idx, q_idx)
        for r_idx, q_idx in aligned_pairs
        if ref_anchor.residues[r_idx].plddt >= plddt_threshold
        and query_anchor.residues[q_idx].plddt >= plddt_threshold
    ]
    selected_pairs = core_pairs if len(core_pairs) >= 3 else aligned_pairs
    core_count = len(core_pairs)

    if is_reference_self:
        return np.eye(3, dtype=np.float64), np.zeros(3, dtype=np.float64), list(_IDENTITY_4X4), 0.0, core_count

    if len(selected_pairs) < 3:
        return np.eye(3, dtype=np.float64), np.zeros(3, dtype=np.float64), list(_IDENTITY_4X4), None, core_count

    fixed = np.stack([ref_anchor.residues[r_idx].ca_coord for r_idx, _ in selected_pairs], axis=0)
    moving = np.stack([query_anchor.residues[q_idx].ca_coord for _, q_idx in selected_pairs], axis=0)
    try:
        rot, trans, mat4 = kabsch_superpose(moving, fixed)
    except ValueError:
        if selected_pairs is core_pairs and len(aligned_pairs) >= 3:
            fixed = np.stack([ref_anchor.residues[r_idx].ca_coord for r_idx, _ in aligned_pairs], axis=0)
            moving = np.stack([query_anchor.residues[q_idx].ca_coord for _, q_idx in aligned_pairs], axis=0)
            try:
                rot, trans, mat4 = kabsch_superpose(moving, fixed)
            except ValueError:
                return np.eye(3, dtype=np.float64), np.zeros(3, dtype=np.float64), list(_IDENTITY_4X4), None, core_count
        else:
            return np.eye(3, dtype=np.float64), np.zeros(3, dtype=np.float64), list(_IDENTITY_4X4), None, core_count

    aligned_moving = moving @ rot.T + trans
    core_rmsd = _geometric_rmsd(aligned_moving, fixed)
    return rot, trans, mat4, core_rmsd, core_count


def _compute_partner_geometry(
    ref_partner: ParsedChain | None,
    query_partner: ParsedChain | None,
    anchor_rot: np.ndarray,
    anchor_trans: np.ndarray,
    alignment_mode: str,
    plddt_threshold: float,
    *,
    is_reference_self: bool = False,
) -> tuple[float | None, float | None]:
    if ref_partner is None or query_partner is None:
        return None, None
    if is_reference_self:
        return 0.0, 0.0
    pairs = align_chains(ref_partner, query_partner, alignment_mode=alignment_mode)
    if not pairs:
        return None, None
    core_pairs = [
        (r_idx, q_idx)
        for r_idx, q_idx in pairs
        if ref_partner.residues[r_idx].plddt >= plddt_threshold
        and query_partner.residues[q_idx].plddt >= plddt_threshold
    ]
    selected = core_pairs if len(core_pairs) >= 3 else pairs
    fixed_p = np.stack([ref_partner.residues[r_idx].ca_coord for r_idx, _ in selected], axis=0)
    moving_p = np.stack([query_partner.residues[q_idx].ca_coord for _, q_idx in selected], axis=0)
    moving_in_anchor = moving_p @ anchor_rot.T + anchor_trans
    lrmsd = _geometric_rmsd(moving_in_anchor, fixed_p)

    tilt_deg: float | None = None
    if len(selected) >= 3:
        try:
            rel_rot, _rel_t, _rel_mat = kabsch_superpose(moving_in_anchor, fixed_p)
            cos_theta = max(-1.0, min(1.0, (float(np.trace(rel_rot)) - 1.0) / 2.0))
            tilt_deg = float(math.degrees(math.acos(cos_theta)))
        except ValueError:
            tilt_deg = None
    return lrmsd, tilt_deg


def _compute_heavy_atom_contacts(
    anchor_chain: ParsedChain,
    partner_chain: ParsedChain | None,
    cutoff_angstrom: float,
) -> tuple[dict[int, float], set[int]]:
    """Compute exact minimum heavy-atom distance from each anchor residue to partner chain."""
    if partner_chain is None or not partner_chain.residues:
        return {}, set()
    partner_atoms = np.concatenate([res.heavy_coords for res in partner_chain.residues], axis=0)
    if partner_atoms.shape[0] == 0:
        return {}, set()
    tree = cKDTree(partner_atoms)
    min_dists: dict[int, float] = {}
    contact_indices: set[int] = set()
    for res in anchor_chain.residues:
        dists, _ = tree.query(res.heavy_coords, k=1)
        min_d = float(np.min(dists))
        min_dists[res.index] = min_d
        if min_d < cutoff_angstrom:
            contact_indices.add(res.index)
    return min_dists, contact_indices


def _representative_sort_key(design: Design) -> tuple[Any, ...]:
    def _score_key(val: Any) -> tuple[int, float]:
        fv = _safe_float(val)
        return (1, fv) if fv is not None else (0, -1e9)
    return (
        _score_key(design.iptm),
        _score_key(design.conf_score),
        _score_key(design.ptm),
        _score_key(design.plddt_overall),
        str(design.id),
    )


def _select_designs_for_job(designs: list[Design], max_models_per_job: int | None) -> list[Design]:
    ordered = sorted(designs, key=lambda d: (str(d.name), str(d.id)))
    if max_models_per_job is None or len(ordered) <= max_models_per_job:
        return ordered
    ranked = sorted(ordered, key=_representative_sort_key, reverse=True)
    return ranked[:max_models_per_job]


def _build_canonical_axis(
    ref_anchor: ParsedChain,
    reference_sequence: str | None,
    reference_numbering_offset: int,
    reference_label: str | None,
) -> dict[int, tuple[int, str, str]]:
    """Map ref_anchor residue index -> (aligned_pos, canonical_label, reference_residue)."""
    axis: dict[int, tuple[int, str, str]] = {}
    if reference_sequence:
        pairs = align_sequences_global(reference_sequence, ref_anchor.sequence)
        for c_idx, r_idx in pairs:
            ref_res = ref_anchor.residues[r_idx]
            aligned_pos = int(reference_numbering_offset) + int(c_idx)
            aa = reference_sequence[c_idx]
            canon_label = f"{reference_label}:{aa}{aligned_pos}" if reference_label else f"{aa}{aligned_pos}"
            axis[r_idx] = (aligned_pos, canon_label, ref_res.label)
        return axis

    res_nums = [r.res_num for r in ref_anchor.residues]
    unique_positive = len(set(res_nums)) == len(res_nums) and all(n > 0 for n in res_nums)
    for r_idx, ref_res in enumerate(ref_anchor.residues):
        aligned_pos = int(ref_res.res_num) if unique_positive else int(reference_numbering_offset) + r_idx
        canon_label = f"{reference_label}:{ref_res.aa}{aligned_pos}" if reference_label else f"{ref_res.aa}{aligned_pos}"
        axis[r_idx] = (aligned_pos, canon_label, ref_res.label)
    return axis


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


def _write_cohort_parquet_tables(
    cache_key: str,
    models_rows: list[dict[str, Any]],
    contacts_rows: list[dict[str, Any]],
    plddt_rows: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    artifact_dir = get_scientific_artifact_root() / "by-id" / f"cohort-{cache_key}"
    artifact_dir.mkdir(parents=True, exist_ok=True)

    models_schema = pa.schema([
        ("job_id", pa.string()),
        ("job_name", pa.string()),
        ("design_id", pa.string()),
        ("design_name", pa.string()),
        ("display_label", pa.string()),
        ("seed", pa.int64()),
        ("sample", pa.int64()),
        ("iptm", pa.float64()),
        ("ptm", pa.float64()),
        ("conf_score", pa.float64()),
        ("core_rmsd", pa.float64()),
        ("partner_lrmsd", pa.float64()),
        ("partner_tilt_deg", pa.float64()),
        ("interface_contact_count", pa.int64()),
        ("mean_anchor_plddt", pa.float64()),
        ("mean_interface_plddt", pa.float64()),
    ])
    models_table = pa.Table.from_pydict(
        {field.name: [row.get(field.name) for row in models_rows] for field in models_schema},
        schema=models_schema,
    )

    contacts_schema = pa.schema([
        ("job_id", pa.string()),
        ("job_name", pa.string()),
        ("design_id", pa.string()),
        ("seed", pa.int64()),
        ("sample", pa.int64()),
        ("aligned_pos", pa.int64()),
        ("canonical_label", pa.string()),
        ("residue", pa.string()),
        ("res_num", pa.int64()),
        ("min_dist_angstrom", pa.float64()),
        ("is_contact", pa.bool_()),
    ])
    contacts_table = pa.Table.from_pydict(
        {field.name: [row.get(field.name) for row in contacts_rows] for field in contacts_schema},
        schema=contacts_schema,
    )

    plddt_schema = pa.schema([
        ("job_id", pa.string()),
        ("job_name", pa.string()),
        ("design_id", pa.string()),
        ("aligned_pos", pa.int64()),
        ("canonical_label", pa.string()),
        ("residue", pa.string()),
        ("res_num", pa.int64()),
        ("plddt", pa.float64()),
        ("apo_plddt", pa.float64()),
        ("delta_plddt", pa.float64()),
    ])
    plddt_table = pa.Table.from_pydict(
        {field.name: [row.get(field.name) for row in plddt_rows] for field in plddt_schema},
        schema=plddt_schema,
    )

    return {
        "models": _write_immutable_parquet(artifact_dir / "models.parquet", models_table),
        "contacts": _write_immutable_parquet(artifact_dir / "contacts.parquet", contacts_table),
        "residue_plddt": _write_immutable_parquet(artifact_dir / "residue_plddt.parquet", plddt_table),
    }


def _empty_stats_toolkit_block(status: str = "unavailable", reason: str | None = None) -> dict[str, Any]:
    return {
        "status": status,
        "reason": reason,
        "tools_invoked": [],
        "runs": {},
        "descriptive_by_run": {},
        "seed_stratified": {},
        "group_tests": {},
        "correlations": {},
        "pareto": {},
        "pca": {},
    }


def _record_tool_invoked(block: dict[str, Any], tool_id: str) -> None:
    invoked = block["tools_invoked"]
    if tool_id not in invoked:
        invoked.append(tool_id)


def _run_cohort_stats_toolkit(
    *,
    cache_key: str,
    bms_run_id: str,
    reference_job_id: str,
    ordered_job_ids: list[str],
    runs_list: list[dict[str, Any]],
    models_list: list[dict[str, Any]],
    contacts_list: list[dict[str, Any]],
    contact_min_dists: dict[tuple[str, int], list[float]],
    parquet_artifacts: dict[str, dict[str, Any]],
    client: StatsToolkitClient | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Route ALL statistical summaries & inference through BioModStack Stats Toolkit.

    Never computes local SD/quartiles/medians/p-values/CIs/FDR/correlations/Pareto/PCA.
    When StatsToolkitUnavailableError occurs, returns status='unavailable' while preserving
    all geometry, exact counts, pLDDT tracks, and Parquet artifacts.
    """
    active_client = client if client is not None else stats_toolkit_client.get_stats_toolkit_client()
    st_block = _empty_stats_toolkit_block(status="ready", reason=None)
    idem_prefix = f"bms:cohort:{bms_run_id}"
    primary_stats_run: dict[str, Any] | None = None
    partial_errors: list[str] = []

    try:
        workspace_id = active_client.resolve_workspace_id()
    except StatsToolkitUnavailableError:
        return _empty_stats_toolkit_block(status="unavailable", reason=STATS_TOOLKIT_UNAVAILABLE_REASON), None
    except StatsToolkitError as exc:
        return _empty_stats_toolkit_block(status="unavailable", reason=str(exc)), None

    models_path = Path(parquet_artifacts["models"]["path"])
    models_sha = str(parquet_artifacts["models"]["sha256"])
    dataset_label = f"cohort-{cache_key[:12]}-models"

    # 1a. Overall descriptive.summary via zero-copy local Parquet (with automatic inline fallback)
    overall_cols = [
        col for col in _MODEL_METRIC_KEYS
        if any(_is_finite_number(m.get(col)) for m in models_list)
    ]
    if overall_cols and models_list:
        inline_overall = {
            "columns": {
                col: [float(m[col]) if _is_finite_number(m.get(col)) else None for m in models_list]
                for col in overall_cols
            },
            "histogram_bins": 10,
            "shared_bins": False,
        }
        try:
            run_ref, _overall_out = active_client.run_tool_on_local_parquet(
                "descriptive.summary",
                local_path=models_path,
                dataset_name=dataset_label,
                column_bindings={"columns": overall_cols},
                parameters={"histogram_bins": 10, "shared_bins": False},
                inline_fallback_payload=inline_overall,
                workspace_id=workspace_id,
                expected_sha256=models_sha,
                idempotency_key=f"{idem_prefix}:desc_overall",
            )
            _record_tool_invoked(st_block, "descriptive.summary")
            st_block["runs"]["descriptive_overall"] = run_ref
            primary_stats_run = run_ref
        except StatsToolkitUnavailableError:
            return _empty_stats_toolkit_block(status="unavailable", reason=STATS_TOOLKIT_UNAVAILABLE_REASON), None
        except StatsToolkitError as exc:
            partial_errors.append(f"descriptive.summary(overall): {exc}")

    # 1b. Batched per-run descriptive.summary + per-contact min_dist summary
    models_by_job: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for m in models_list:
        models_by_job[str(m["job_id"])].append(m)

    per_run_columns: dict[str, list[float]] = {}
    for jid in ordered_job_ids:
        job_models = models_by_job.get(jid, [])
        for metric in _MODEL_METRIC_KEYS:
            vals = [float(m[metric]) for m in job_models if _is_finite_number(m.get(metric))]
            if vals:
                per_run_columns[f"run::{jid}::{metric}"] = vals
    for (jid, aligned_pos), dists in sorted(contact_min_dists.items()):
        finite_d = [float(d) for d in dists if math.isfinite(d)]
        if finite_d:
            per_run_columns[f"contact_dist::{jid}::{aligned_pos}"] = finite_d

    per_run_summary_cols: dict[str, dict[str, Any]] = {}
    if per_run_columns:
        all_keys = list(per_run_columns.keys())
        chunk_size = 4500
        for chunk_idx in range(0, len(all_keys), chunk_size):
            chunk_keys = all_keys[chunk_idx : chunk_idx + chunk_size]
            chunk_payload = {
                "columns": {k: per_run_columns[k] for k in chunk_keys},
                "histogram_bins": 10,
                "shared_bins": False,
            }
            try:
                run_ref, out = active_client.run_tool(
                    workspace_id,
                    "descriptive.summary",
                    chunk_payload,
                    idempotency_key=f"{idem_prefix}:desc_by_run:{chunk_idx}",
                )
                _record_tool_invoked(st_block, "descriptive.summary")
                run_key = "descriptive_by_run" if chunk_idx == 0 else f"descriptive_by_run:{chunk_idx}"
                st_block["runs"][run_key] = run_ref
                if primary_stats_run is None:
                    primary_stats_run = run_ref
                cols_out = out.get("columns") if isinstance(out.get("columns"), dict) else {}
                for k, v in cols_out.items():
                    if isinstance(v, dict):
                        per_run_summary_cols[str(k)] = v
            except StatsToolkitUnavailableError:
                if not st_block["tools_invoked"]:
                    return _empty_stats_toolkit_block(status="unavailable", reason=STATS_TOOLKIT_UNAVAILABLE_REASON), None
                partial_errors.append("descriptive.summary(by_run): unavailable")
                break
            except StatsToolkitError as exc:
                partial_errors.append(f"descriptive.summary(by_run): {exc}")

    # Hydrate runs[*].*_median and descriptive_by_run strictly from Toolkit output
    run_by_id = {str(r["job_id"]): r for r in runs_list}
    for jid in ordered_job_ids:
        job_desc: dict[str, Any] = {}
        for metric in _MODEL_METRIC_KEYS:
            col_res = per_run_summary_cols.get(f"run::{jid}::{metric}")
            if col_res is not None:
                job_desc[metric] = col_res
        if job_desc:
            st_block["descriptive_by_run"][jid] = job_desc
        run_entry = run_by_id.get(jid)
        if run_entry is not None:
            for metric, median_field in _RUN_MEDIAN_FIELD_MAP:
                col_res = job_desc.get(metric)
                run_entry[median_field] = _safe_float(col_res.get("median")) if isinstance(col_res, dict) else None

    # Hydrate contacts[*].per_run[*].min_dist_median strictly from Toolkit output
    for contact in contacts_list:
        apos = int(contact["aligned_pos"])
        for jid, cell in contact["per_run"].items():
            col_res = per_run_summary_cols.get(f"contact_dist::{jid}::{apos}")
            cell["min_dist_median"] = _safe_float(col_res.get("median")) if isinstance(col_res, dict) else None

    # 2. descriptive.hierarchical_summary (run x seed outer strata, sample inner coordinates)
    expected_grid: dict[str, list[str]] = {}
    series_grids: dict[str, dict[str, dict[str, float | None]]] = {m: {} for m in _HIERARCHICAL_METRICS}
    for jid in ordered_job_ids:
        by_seed: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for m in models_by_job.get(jid, []):
            seed_lbl = f"seed_{m['seed']}" if m.get("seed") is not None else "default"
            by_seed[seed_lbl].append(m)
        for seed_lbl in sorted(by_seed.keys()):
            outer_key = f"{jid}::{seed_lbl}"
            if len(expected_grid) >= 500:
                break
            inner_keys: list[str] = []
            seen_inner: set[str] = set()
            for idx, m in enumerate(by_seed[seed_lbl]):
                if len(inner_keys) >= 500:
                    break
                base_inner = f"sample_{m['sample']}" if m.get("sample") is not None else f"model_{idx}"
                inner_key = base_inner if base_inner not in seen_inner else f"{base_inner}_{str(m['design_id'])[:8]}"
                seen_inner.add(inner_key)
                inner_keys.append(inner_key)
                for metric in _HIERARCHICAL_METRICS:
                    series_grids[metric].setdefault(outer_key, {})[inner_key] = _safe_float(m.get(metric))
            if inner_keys:
                expected_grid[outer_key] = inner_keys

    non_empty_series = {
        metric: grid
        for metric, grid in series_grids.items()
        if any(
            v is not None
            for inner_map in grid.values()
            for v in inner_map.values()
        )
    }
    total_cells = sum(len(v) for v in expected_grid.values())
    if expected_grid and non_empty_series and len(non_empty_series) * total_cells <= 500_000:
        try:
            run_ref, hier_out = active_client.run_tool(
                workspace_id,
                "descriptive.hierarchical_summary",
                {
                    "expected": expected_grid,
                    "series": non_empty_series,
                    "value_mode": "numeric",
                },
                idempotency_key=f"{idem_prefix}:hier",
            )
            _record_tool_invoked(st_block, "descriptive.hierarchical_summary")
            st_block["runs"]["seed_stratified"] = run_ref
            st_block["seed_stratified"] = hier_out
        except StatsToolkitUnavailableError:
            partial_errors.append("descriptive.hierarchical_summary: unavailable")
        except StatsToolkitError as exc:
            partial_errors.append(f"descriptive.hierarchical_summary: {exc}")

    # 3. Group tests: inference.kruskal_wallis and/or inference.mann_whitney_u
    if len(ordered_job_ids) >= 2:
        for metric in _GROUP_TEST_METRICS:
            metric_tests: dict[str, Any] = {}
            per_job_vals: dict[str, list[float]] = {}
            for jid in ordered_job_ids:
                vals = [float(m[metric]) for m in models_by_job.get(jid, []) if _is_finite_number(m.get(metric))]
                if len(vals) >= 2:
                    per_job_vals[jid] = vals

            kw_job_ids = [jid for jid in ordered_job_ids if jid in per_job_vals]
            if len(kw_job_ids) >= 2:
                kw_values: list[float] = []
                kw_groups: list[str] = []
                for jid in kw_job_ids:
                    kw_values.extend(per_job_vals[jid])
                    kw_groups.extend([jid] * len(per_job_vals[jid]))
                if 6 <= len(kw_values) <= 10_000 and min(kw_values) < max(kw_values):
                    all_rows_complete = (
                        len(kw_values) == len(models_list)
                        and len(kw_job_ids) == len(ordered_job_ids)
                    )
                    kw_inline = {
                        "values": kw_values,
                        "groups": kw_groups,
                        "alpha": 0.05,
                        "level_order": kw_job_ids,
                        "post_hoc": "dunn_holm",
                    }
                    try:
                        if all_rows_complete:
                            run_ref, kw_out = active_client.run_tool_on_local_parquet(
                                "inference.kruskal_wallis",
                                local_path=models_path,
                                dataset_name=dataset_label,
                                column_bindings={"values": [metric], "groups": ["job_id"]},
                                parameters={"alpha": 0.05, "level_order": kw_job_ids, "post_hoc": "dunn_holm"},
                                inline_fallback_payload=kw_inline,
                                workspace_id=workspace_id,
                                expected_sha256=models_sha,
                                idempotency_key=f"{idem_prefix}:kw:{metric}",
                            )
                        else:
                            run_ref, kw_out = active_client.run_tool(
                                workspace_id,
                                "inference.kruskal_wallis",
                                kw_inline,
                                idempotency_key=f"{idem_prefix}:kw:{metric}",
                            )
                        _record_tool_invoked(st_block, "inference.kruskal_wallis")
                        st_block["runs"][f"kruskal_wallis:{metric}"] = run_ref
                        metric_tests["kruskal_wallis"] = kw_out
                    except StatsToolkitUnavailableError:
                        partial_errors.append(f"inference.kruskal_wallis({metric}): unavailable")
                    except StatsToolkitError as exc:
                        partial_errors.append(f"inference.kruskal_wallis({metric}): {exc}")

            ref_vals = per_job_vals.get(reference_job_id)
            if ref_vals and len(ref_vals) <= 10_000:
                mw_by_job: dict[str, Any] = {}
                for jid in ordered_job_ids:
                    if jid == reference_job_id or jid not in per_job_vals:
                        continue
                    other_vals = per_job_vals[jid]
                    if len(other_vals) > 10_000:
                        continue
                    try:
                        run_ref, mw_out = active_client.run_tool(
                            workspace_id,
                            "inference.mann_whitney_u",
                            {
                                "group1": other_vals,
                                "group2": ref_vals,
                                "alternative": "two_sided",
                                "method": "auto",
                                "alpha": 0.05,
                            },
                            idempotency_key=f"{idem_prefix}:mwu:{metric}:{jid}",
                        )
                        _record_tool_invoked(st_block, "inference.mann_whitney_u")
                        st_block["runs"][f"mann_whitney_u:{metric}:{jid}"] = run_ref
                        mw_by_job[jid] = mw_out
                    except StatsToolkitUnavailableError:
                        partial_errors.append(f"inference.mann_whitney_u({metric},{jid}): unavailable")
                    except StatsToolkitError as exc:
                        partial_errors.append(f"inference.mann_whitney_u({metric},{jid}): {exc}")
                if mw_by_job:
                    metric_tests["mann_whitney_vs_ref"] = mw_by_job

            if metric_tests:
                st_block["group_tests"][metric] = metric_tests

    # 4. Contact persistence Clopper-Pearson CI via inference.binomial_exact (deduplicated by (k, n))
    binom_cache: dict[tuple[int, int], tuple[float | None, float | None]] = {}
    binom_run_ref: dict[str, Any] | None = None
    for contact in contacts_list:
        for jid, cell in contact["per_run"].items():
            k_val = int(cell["k"])
            n_val = int(cell["n"])
            if n_val < 1:
                continue
            key = (k_val, n_val)
            if key not in binom_cache:
                try:
                    run_ref, b_out = active_client.run_tool(
                        workspace_id,
                        "inference.binomial_exact",
                        {
                            "successes": k_val,
                            "trials": n_val,
                            "null_probability": 0.5,
                            "alternative": "two-sided",
                            "alpha": 0.05,
                        },
                        idempotency_key=f"{idem_prefix}:binom:{k_val}:{n_val}",
                    )
                    _record_tool_invoked(st_block, "inference.binomial_exact")
                    if binom_run_ref is None:
                        binom_run_ref = run_ref
                        st_block["runs"]["binomial_exact"] = run_ref
                    binom_cache[key] = (_safe_float(b_out.get("ci_low")), _safe_float(b_out.get("ci_high")))
                except StatsToolkitUnavailableError:
                    partial_errors.append("inference.binomial_exact: unavailable")
                    binom_cache[key] = (None, None)
                except StatsToolkitError as exc:
                    partial_errors.append(f"inference.binomial_exact({k_val}/{n_val}): {exc}")
                    binom_cache[key] = (None, None)
            ci_lo, ci_hi = binom_cache[key]
            cell["ci_low"] = ci_lo
            cell["ci_high"] = ci_hi

    # 5. Contact persistence Fisher exact vs reference (inference.two_proportion_test) + BH-FDR (inference.adjust_p_values)
    fisher_cache: dict[tuple[int, int, int, int], float | None] = {}
    fisher_run_ref: dict[str, Any] | None = None
    p_entries: list[tuple[int, str, float, str]] = []
    if len(ordered_job_ids) >= 2:
        for c_idx, contact in enumerate(contacts_list):
            ref_cell = contact["per_run"].get(reference_job_id)
            if not isinstance(ref_cell, dict) or int(ref_cell.get("n", 0)) < 1:
                continue
            k_ref = int(ref_cell["k"])
            n_ref = int(ref_cell["n"])
            for jid, cell in contact["per_run"].items():
                if jid == reference_job_id:
                    cell["fisher_p"] = None
                    cell["fdr_q"] = None
                    continue
                n_val = int(cell.get("n", 0))
                if n_val < 1:
                    continue
                k_val = int(cell["k"])
                fkey = (k_val, n_val, k_ref, n_ref)
                if fkey not in fisher_cache:
                    try:
                        run_ref, f_out = active_client.run_tool(
                            workspace_id,
                            "inference.two_proportion_test",
                            {
                                "successes_a": k_val,
                                "trials_a": n_val,
                                "successes_b": k_ref,
                                "trials_b": n_ref,
                                "method": "fisher_exact",
                                "alternative": "two-sided",
                                "alpha": 0.05,
                            },
                            idempotency_key=f"{idem_prefix}:fisher:{k_val}:{n_val}:{k_ref}:{n_ref}",
                        )
                        _record_tool_invoked(st_block, "inference.two_proportion_test")
                        if fisher_run_ref is None:
                            fisher_run_ref = run_ref
                            st_block["runs"]["two_proportion_test"] = run_ref
                        fisher_cache[fkey] = _safe_float(f_out.get("p_value"))
                    except StatsToolkitUnavailableError:
                        partial_errors.append("inference.two_proportion_test: unavailable")
                        fisher_cache[fkey] = None
                    except StatsToolkitError as exc:
                        partial_errors.append(f"inference.two_proportion_test: {exc}")
                        fisher_cache[fkey] = None
                p_val = fisher_cache[fkey]
                cell["fisher_p"] = p_val
                if p_val is not None:
                    p_entries.append((c_idx, jid, p_val, f"{contact['canonical_label']}:{jid}"))

    if len(p_entries) >= 2:
        bounded_entries = p_entries[:10_000]
        try:
            run_ref, adj_out = active_client.run_tool(
                workspace_id,
                "inference.adjust_p_values",
                {
                    "p_values": [e[2] for e in bounded_entries],
                    "method": "benjamini_hochberg",
                    "alpha": 0.05,
                    "labels": [e[3] for e in bounded_entries],
                },
                idempotency_key=f"{idem_prefix}:fdr_contacts",
            )
            _record_tool_invoked(st_block, "inference.adjust_p_values")
            st_block["runs"]["adjust_p_values"] = run_ref
            adj_vals = adj_out.get("adjusted_p_values")
            if isinstance(adj_vals, list) and len(adj_vals) == len(bounded_entries):
                for (c_idx, jid, _p, _lbl), q_val in zip(bounded_entries, adj_vals):
                    contacts_list[c_idx]["per_run"][jid]["fdr_q"] = _safe_float(q_val)
        except StatsToolkitUnavailableError:
            partial_errors.append("inference.adjust_p_values: unavailable")
        except StatsToolkitError as exc:
            partial_errors.append(f"inference.adjust_p_values: {exc}")
    elif len(p_entries) == 1:
        c_idx, jid, p_val, _lbl = p_entries[0]
        contacts_list[c_idx]["per_run"][jid]["fdr_q"] = p_val

    # 6. inference.correlation_matrix (zero-copy Parquet when complete, else listwise complete inline)
    complete_corr_cols = [
        col for col in _MODEL_METRIC_KEYS
        if models_list and all(_is_finite_number(m.get(col)) for m in models_list)
    ]
    if len(complete_corr_cols) >= 2 and 3 <= len(models_list) <= 10_000:
        corr_inline = {
            "columns": {col: [float(m[col]) for m in models_list] for col in complete_corr_cols},
            "method": "spearman",
            "p_adjust_method": "benjamini_hochberg",
            "alpha": 0.05,
        }
        try:
            run_ref, corr_out = active_client.run_tool_on_local_parquet(
                "inference.correlation_matrix",
                local_path=models_path,
                dataset_name=dataset_label,
                column_bindings={"columns": complete_corr_cols},
                parameters={"method": "spearman", "p_adjust_method": "benjamini_hochberg", "alpha": 0.05},
                inline_fallback_payload=corr_inline,
                workspace_id=workspace_id,
                expected_sha256=models_sha,
                idempotency_key=f"{idem_prefix}:corr",
            )
            _record_tool_invoked(st_block, "inference.correlation_matrix")
            st_block["runs"]["correlations"] = run_ref
            st_block["correlations"] = corr_out
        except StatsToolkitUnavailableError:
            partial_errors.append("inference.correlation_matrix: unavailable")
        except StatsToolkitError as exc:
            partial_errors.append(f"inference.correlation_matrix: {exc}")
    else:
        avail_cols = [col for col in _MODEL_METRIC_KEYS if sum(1 for m in models_list if _is_finite_number(m.get(col))) >= 3]
        if len(avail_cols) >= 2:
            chosen_cols: list[str] = []
            chosen_rows = list(models_list)
            for col in avail_cols:
                cand_rows = [m for m in chosen_rows if _is_finite_number(m.get(col))]
                if len(cand_rows) >= 3:
                    chosen_cols.append(col)
                    chosen_rows = cand_rows
            chosen_rows = chosen_rows[:10_000]
            if len(chosen_cols) >= 2 and len(chosen_rows) >= 3:
                try:
                    run_ref, corr_out = active_client.run_tool(
                        workspace_id,
                        "inference.correlation_matrix",
                        {
                            "columns": {col: [float(m[col]) for m in chosen_rows] for col in chosen_cols},
                            "method": "spearman",
                            "p_adjust_method": "benjamini_hochberg",
                            "alpha": 0.05,
                        },
                        idempotency_key=f"{idem_prefix}:corr_sub",
                    )
                    _record_tool_invoked(st_block, "inference.correlation_matrix")
                    st_block["runs"]["correlations"] = run_ref
                    st_block["correlations"] = corr_out
                except StatsToolkitUnavailableError:
                    partial_errors.append("inference.correlation_matrix: unavailable")
                except StatsToolkitError as exc:
                    partial_errors.append(f"inference.correlation_matrix: {exc}")

    # 7. ranking.pareto_front (zero-copy Parquet when complete)
    complete_pareto_objs = [
        {"key": key, "direction": direction, "weight": 1.0}
        for key, direction in _PARETO_CANDIDATE_OBJECTIVES
        if models_list and all(_is_finite_number(m.get(key)) for m in models_list)
    ]
    if complete_pareto_objs and 1 <= len(models_list) <= 10_000:
        pareto_objs = complete_pareto_objs[:3]
        pareto_keys = [o["key"] for o in pareto_objs]
        pareto_inline = {
            "rows": [{k: float(m[k]) for k in pareto_keys} for m in models_list],
            "objectives": pareto_objs,
        }
        try:
            run_ref, pareto_out = active_client.run_tool_on_local_parquet(
                "ranking.pareto_front",
                local_path=models_path,
                dataset_name=dataset_label,
                column_bindings={"rows": pareto_keys},
                parameters={"objectives": pareto_objs},
                inline_fallback_payload=pareto_inline,
                workspace_id=workspace_id,
                expected_sha256=models_sha,
                idempotency_key=f"{idem_prefix}:pareto",
            )
            _record_tool_invoked(st_block, "ranking.pareto_front")
            st_block["runs"]["pareto"] = run_ref
            st_block["pareto"] = {
                **pareto_out,
                "objectives": pareto_objs,
                "design_ids": [str(m["design_id"]) for m in models_list],
            }
        except StatsToolkitUnavailableError:
            partial_errors.append("ranking.pareto_front: unavailable")
        except StatsToolkitError as exc:
            partial_errors.append(f"ranking.pareto_front: {exc}")
    elif models_list:
        chosen_objs: list[dict[str, Any]] = []
        chosen_rows = list(models_list)
        for key, direction in _PARETO_CANDIDATE_OBJECTIVES:
            cand = [m for m in chosen_rows if _is_finite_number(m.get(key))]
            if cand:
                chosen_objs.append({"key": key, "direction": direction, "weight": 1.0})
                chosen_rows = cand
                if len(chosen_objs) >= 3:
                    break
        chosen_rows = chosen_rows[:10_000]
        if chosen_objs and chosen_rows:
            pareto_keys = [o["key"] for o in chosen_objs]
            try:
                run_ref, pareto_out = active_client.run_tool(
                    workspace_id,
                    "ranking.pareto_front",
                    {
                        "rows": [{k: float(m[k]) for k in pareto_keys} for m in chosen_rows],
                        "objectives": chosen_objs,
                    },
                    idempotency_key=f"{idem_prefix}:pareto_sub",
                )
                _record_tool_invoked(st_block, "ranking.pareto_front")
                st_block["runs"]["pareto"] = run_ref
                st_block["pareto"] = {
                    **pareto_out,
                    "objectives": chosen_objs,
                    "design_ids": [str(m["design_id"]) for m in chosen_rows],
                }
            except StatsToolkitUnavailableError:
                partial_errors.append("ranking.pareto_front: unavailable")
            except StatsToolkitError as exc:
                partial_errors.append(f"ranking.pareto_front: {exc}")

    # 8. multivariate.pca (zero-copy Parquet when complete and 2 <= n <= 5000)
    complete_pca_cols = [
        col for col in _MODEL_METRIC_KEYS
        if models_list and all(_is_finite_number(m.get(col)) for m in models_list)
    ]
    if len(complete_pca_cols) >= 2 and 2 <= len(models_list) <= 5000:
        n_components = min(3, len(complete_pca_cols), len(models_list))
        pca_inline = {
            "matrix": [[float(m[col]) for col in complete_pca_cols] for m in models_list],
            "n_components": n_components,
            "standardize": True,
            "feature_names": complete_pca_cols,
        }
        try:
            run_ref, pca_out = active_client.run_tool_on_local_parquet(
                "multivariate.pca",
                local_path=models_path,
                dataset_name=dataset_label,
                column_bindings={"matrix": complete_pca_cols},
                parameters={"n_components": n_components, "standardize": True},
                inline_fallback_payload=pca_inline,
                workspace_id=workspace_id,
                expected_sha256=models_sha,
                idempotency_key=f"{idem_prefix}:pca",
            )
            _record_tool_invoked(st_block, "multivariate.pca")
            st_block["runs"]["pca"] = run_ref
            st_block["pca"] = {
                **pca_out,
                "design_ids": [str(m["design_id"]) for m in models_list],
                "job_ids": [str(m["job_id"]) for m in models_list],
            }
        except StatsToolkitUnavailableError:
            partial_errors.append("multivariate.pca: unavailable")
        except StatsToolkitError as exc:
            partial_errors.append(f"multivariate.pca: {exc}")
    elif len(models_list) >= 2:
        chosen_cols = []
        chosen_rows = list(models_list)
        for col in _MODEL_METRIC_KEYS:
            cand = [m for m in chosen_rows if _is_finite_number(m.get(col))]
            if len(cand) >= 2:
                chosen_cols.append(col)
                chosen_rows = cand
        chosen_rows = chosen_rows[:5000]
        if len(chosen_cols) >= 2 and len(chosen_rows) >= 2:
            n_components = min(3, len(chosen_cols), len(chosen_rows))
            try:
                run_ref, pca_out = active_client.run_tool(
                    workspace_id,
                    "multivariate.pca",
                    {
                        "matrix": [[float(m[col]) for col in chosen_cols] for m in chosen_rows],
                        "n_components": n_components,
                        "standardize": True,
                        "feature_names": chosen_cols,
                    },
                    idempotency_key=f"{idem_prefix}:pca_sub",
                )
                _record_tool_invoked(st_block, "multivariate.pca")
                st_block["runs"]["pca"] = run_ref
                st_block["pca"] = {
                    **pca_out,
                    "design_ids": [str(m["design_id"]) for m in chosen_rows],
                    "job_ids": [str(m["job_id"]) for m in chosen_rows],
                }
            except StatsToolkitUnavailableError:
                partial_errors.append("multivariate.pca: unavailable")
            except StatsToolkitError as exc:
                partial_errors.append(f"multivariate.pca: {exc}")

    if not st_block["tools_invoked"]:
        st_block["status"] = "unavailable"
        st_block["reason"] = "; ".join(partial_errors) if partial_errors else STATS_TOOLKIT_UNAVAILABLE_REASON
    elif partial_errors:
        st_block["status"] = "partial"
        st_block["reason"] = "; ".join(partial_errors[:5])
    else:
        st_block["status"] = "ready"
        st_block["reason"] = None

    return st_block, primary_stats_run


def _match_apo_jobs_to_holo(
    holo_job_ids: list[str],
    holo_jobs: dict[str, Job],
    holo_rep_seq: dict[str, str],
    apo_job_ids: list[str],
    apo_jobs: dict[str, Job],
    apo_rep_seq: dict[str, str],
) -> dict[str, str]:
    """Pair each holo job_id to its best-matching apo job_id by anchor sequence identity + name overlap."""
    available_apo = [aid for aid in apo_job_ids if aid in apo_rep_seq]
    if not available_apo:
        return {}
    if len(available_apo) == 1:
        return {hid: available_apo[0] for hid in holo_job_ids if hid in holo_rep_seq}

    def _tokens(text: str) -> set[str]:
        return {tok for tok in re.split(r"[^a-z0-9]+", text.lower()) if tok and tok not in {"apo", "holo", "job", "run"}} - {""}

    mapping: dict[str, str] = {}
    for hid in holo_job_ids:
        h_seq = holo_rep_seq.get(hid)
        if not h_seq:
            continue
        h_toks = _tokens(str(holo_jobs[hid].name or hid))
        best_apo = available_apo[0]
        best_score: tuple[int, float, int, str] = (-1, -1.0, -1, "")
        for aid in available_apo:
            a_seq = apo_rep_seq[aid]
            exact = 1 if h_seq == a_seq else 0
            ident = _sequence_identity(h_seq, a_seq)
            a_toks = _tokens(str(apo_jobs[aid].name or aid))
            overlap = len(h_toks & a_toks)
            cand = (exact, round(ident, 6), overlap, aid)
            if cand > best_score:
                best_score = cand
                best_apo = aid
        mapping[hid] = best_apo
    return mapping


async def compute_cohort_structural_compare(
    session: AsyncSession,
    *,
    selection_signature: str,
    params: dict[str, Any],
    cache_key: str,
    bms_run_id: str,
    client: StatsToolkitClient | None = None,
) -> tuple[dict[str, Any], dict[str, Any], None, dict[str, Any] | None]:
    """Execute full cohort structural comparison and Stats Toolkit analysis."""
    cfg = normalize_cohort_structural_compare_params(params)
    job_ids: list[str] = list(cfg["job_ids"])
    reference_job_id: str = str(cfg["reference_job_id"])
    anchor_chain: str = str(cfg["anchor_chain"])
    partner_chain: str | None = cfg["partner_chain"]
    apo_job_ids: list[str] = list(cfg["apo_job_ids"])
    plddt_threshold: float = float(cfg["plddt_threshold"])
    contact_cutoff: float = float(cfg["contact_cutoff_angstrom"])
    alignment_mode: str = str(cfg["alignment_mode"])
    reference_sequence: str | None = cfg["reference_sequence"]
    ref_offset: int = int(cfg["reference_numbering_offset"])
    ref_label: str | None = cfg["reference_label"]
    max_models_per_job: int | None = cfg["max_models_per_job"]

    ordered_job_ids = [reference_job_id] + [jid for jid in job_ids if jid != reference_job_id]
    all_job_ids = sorted(set(ordered_job_ids) | set(apo_job_ids))

    jobs_rows = list((await session.execute(select(Job).where(Job.id.in_(all_job_ids)))).scalars().all())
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
        .where(Design.job_id.in_(all_job_ids))
        .order_by(Design.job_id.asc(), Design.id.asc())
    )
    all_designs = list((await session.execute(design_query)).scalars().all())
    designs_by_job: dict[str, list[Design]] = defaultdict(list)
    for d in all_designs:
        designs_by_job[str(d.job_id)].append(d)

    ref_designs = _select_designs_for_job(designs_by_job.get(reference_job_id, []), max_models_per_job)
    if not ref_designs:
        raise ValueError(f"Reference job '{reference_job_id}' has no designs")
    ref_rep_design = max(ref_designs, key=_representative_sort_key)
    ref_rep_anchor, ref_rep_partner = parse_structure_chains(
        _resolve_structure_path(ref_rep_design.pdb_path),
        anchor_chain,
        partner_chain,
    )

    canonical_axis = _build_canonical_axis(
        ref_rep_anchor,
        reference_sequence=reference_sequence,
        reference_numbering_offset=ref_offset,
        reference_label=ref_label,
    )
    canonical_pos_meta: dict[int, tuple[str, str]] = {
        aligned_pos: (canon_label, ref_res_lbl)
        for _r_idx, (aligned_pos, canon_label, ref_res_lbl) in canonical_axis.items()
    }

    apo_parsed_by_job: dict[str, list[tuple[Design, ParsedChain]]] = {}
    apo_rep_seq: dict[str, str] = {}
    for aid in apo_job_ids:
        if aid not in jobs_by_id:
            continue
        a_designs = _select_designs_for_job(designs_by_job.get(aid, []), max_models_per_job)
        parsed_list: list[tuple[Design, ParsedChain]] = []
        for ad in a_designs:
            try:
                a_anchor, _ = parse_structure_chains(_resolve_structure_path(ad.pdb_path), anchor_chain, None)
                parsed_list.append((ad, a_anchor))
            except Exception:
                continue
        if parsed_list:
            apo_parsed_by_job[aid] = parsed_list
            apo_rep_seq[aid] = parsed_list[0][1].sequence

    holo_parsed_by_job: dict[str, list[tuple[Design, ParsedChain, ParsedChain | None]]] = {}
    holo_rep_seq: dict[str, str] = {}
    for jid in ordered_job_ids:
        selected_designs = _select_designs_for_job(designs_by_job.get(jid, []), max_models_per_job)
        if not selected_designs:
            raise ValueError(f"Job '{jid}' has no designs")
        parsed_models: list[tuple[Design, ParsedChain, ParsedChain | None]] = []
        for d in selected_designs:
            if d.id == ref_rep_design.id:
                parsed_models.append((d, ref_rep_anchor, ref_rep_partner))
            else:
                p_anchor, p_partner = parse_structure_chains(
                    _resolve_structure_path(d.pdb_path),
                    anchor_chain,
                    partner_chain,
                )
                parsed_models.append((d, p_anchor, p_partner))
        holo_parsed_by_job[jid] = parsed_models
        rep_d = max(selected_designs, key=_representative_sort_key)
        rep_anchor = next(pa_c for dm, pa_c, _ in parsed_models if dm.id == rep_d.id)
        holo_rep_seq[jid] = rep_anchor.sequence

    holo_to_apo = _match_apo_jobs_to_holo(
        ordered_job_ids, jobs_by_id, holo_rep_seq, apo_job_ids, jobs_by_id, apo_rep_seq
    )
    apo_plddt_by_apo_job: dict[str, dict[int, float]] = {}
    for aid in sorted(set(holo_to_apo.values())):
        sums: dict[int, float] = defaultdict(float)
        counts: dict[int, int] = defaultdict(int)
        for _ad, a_anchor in apo_parsed_by_job.get(aid, []):
            a_pairs = align_chains(ref_rep_anchor, a_anchor, alignment_mode=alignment_mode)
            for r_idx, q_idx in a_pairs:
                axis_entry = canonical_axis.get(r_idx)
                if axis_entry is None:
                    continue
                aligned_pos = axis_entry[0]
                sums[aligned_pos] += float(a_anchor.residues[q_idx].plddt)
                counts[aligned_pos] += 1
        apo_plddt_by_apo_job[aid] = {
            apos: sums[apos] / float(counts[apos])
            for apos in sums
            if counts[apos] > 0
        }

    runs_list: list[dict[str, Any]] = []
    models_list: list[dict[str, Any]] = []
    plddt_parquet_rows: list[dict[str, Any]] = []
    contact_acc: dict[tuple[str, int], dict[str, Any]] = {}
    raw_contact_observations: list[dict[str, Any]] = []
    contacting_positions: set[int] = set()
    plddt_sum_by_run_pos: dict[tuple[str, int], float] = defaultdict(float)
    plddt_cnt_by_run_pos: dict[tuple[str, int], int] = defaultdict(int)

    for jid in ordered_job_ids:
        job = jobs_by_id[jid]
        job_name = str(job.name or jid)
        chain_labels = resolve_job_chain_labels(job)
        parsed_models = holo_parsed_by_job[jid]
        rep_design = max([dm for dm, _, _ in parsed_models], key=_representative_sort_key)
        matched_apo_id = holo_to_apo.get(jid)
        apo_map = apo_plddt_by_apo_job.get(matched_apo_id, {}) if matched_apo_id else {}

        run_seeds: set[int] = set()
        rep_transform: list[float] = list(_IDENTITY_4X4)
        rep_anchor_length = 0
        rep_aligned_residues = 0
        rep_core_residues = 0

        for idx, (design, p_anchor, p_partner) in enumerate(parsed_models):
            is_ref_self = bool(design.id == ref_rep_design.id)
            aligned_pairs = align_chains(ref_rep_anchor, p_anchor, alignment_mode=alignment_mode)
            rot, trans, mat4, core_rmsd, core_count = _compute_anchor_superposition(
                ref_rep_anchor,
                p_anchor,
                aligned_pairs,
                plddt_threshold,
                is_reference_self=is_ref_self,
            )
            partner_lrmsd, partner_tilt_deg = _compute_partner_geometry(
                ref_rep_partner,
                p_partner,
                rot,
                trans,
                alignment_mode,
                plddt_threshold,
                is_reference_self=is_ref_self,
            )
            min_dists_by_res, contact_res_indices = _compute_heavy_atom_contacts(
                p_anchor,
                p_partner,
                contact_cutoff,
            )

            anchor_plddts = [r.plddt for r in p_anchor.residues]
            mean_anchor_plddt = sum(anchor_plddts) / float(len(anchor_plddts)) if anchor_plddts else None
            iface_plddts = [p_anchor.residues[i].plddt for i in sorted(contact_res_indices)]
            mean_interface_plddt = sum(iface_plddts) / float(len(iface_plddts)) if iface_plddts else None

            seed, sample = parse_seed_and_sample(design)
            if seed is not None:
                run_seeds.add(seed)
            display_label = format_model_display_label(design, seed, sample, idx)

            model_entry: dict[str, Any] = {
                "job_id": jid,
                "job_name": job_name,
                "design_id": str(design.id),
                "design_name": str(design.name),
                "display_label": display_label,
                "seed": seed,
                "sample": sample,
                "iptm": _safe_float(design.iptm),
                "ptm": _safe_float(design.ptm),
                "conf_score": _safe_float(design.conf_score),
                "ipsae": _safe_float(getattr(design, "ipsae", None)),
                "ipsae_min": _safe_float(getattr(design, "ipsae_min", None)),
                "pdockq": _safe_float(getattr(design, "pdockq", None)),
                "pdockq2": _safe_float(getattr(design, "pdockq2", None)),
                "lis": _safe_float(getattr(design, "lis", None)),
                "ranking_score": _safe_float(getattr(design, "ranking_score", None)),
                "buried_sasa": _safe_float(getattr(design, "buried_sasa", None)),
                "interface_ddg": _safe_float(getattr(design, "interface_ddg", None)),
                "core_rmsd": _safe_float(core_rmsd),
                "partner_lrmsd": _safe_float(partner_lrmsd),
                "partner_tilt_deg": _safe_float(partner_tilt_deg),
                "interface_contact_count": int(len(contact_res_indices)),
                "mean_anchor_plddt": _safe_float(mean_anchor_plddt),
                "mean_interface_plddt": _safe_float(mean_interface_plddt),
                "transform_row_major_4x4": mat4,
            }
            models_list.append(model_entry)

            if design.id == rep_design.id:
                rep_transform = mat4
                rep_anchor_length = len(p_anchor.residues)
                rep_aligned_residues = len(aligned_pairs)
                rep_core_residues = core_count

            for r_idx, q_idx in aligned_pairs:
                axis_entry = canonical_axis.get(r_idx)
                if axis_entry is None:
                    continue
                aligned_pos, canon_label, _ref_res_lbl = axis_entry
                q_res = p_anchor.residues[q_idx]

                plddt_sum_by_run_pos[(jid, aligned_pos)] += float(q_res.plddt)
                plddt_cnt_by_run_pos[(jid, aligned_pos)] += 1

                apo_val = apo_map.get(aligned_pos)
                delta_val = (float(q_res.plddt) - float(apo_val)) if apo_val is not None else None
                plddt_parquet_rows.append({
                    "job_id": jid,
                    "job_name": job_name,
                    "design_id": str(design.id),
                    "aligned_pos": int(aligned_pos),
                    "canonical_label": canon_label,
                    "residue": q_res.label,
                    "res_num": int(q_res.res_num),
                    "plddt": float(q_res.plddt),
                    "apo_plddt": float(apo_val) if apo_val is not None else None,
                    "delta_plddt": float(delta_val) if delta_val is not None else None,
                })

                if q_idx in min_dists_by_res:
                    min_d = float(min_dists_by_res[q_idx])
                    is_c = bool(q_idx in contact_res_indices)
                    if is_c:
                        contacting_positions.add(aligned_pos)
                    slot = contact_acc.get((jid, aligned_pos))
                    if slot is None:
                        slot = {
                            "residue": q_res.label,
                            "res_num": int(q_res.res_num),
                            "k": 0,
                            "n": 0,
                            "min_dists": [],
                        }
                        contact_acc[(jid, aligned_pos)] = slot
                    slot["n"] += 1
                    if is_c:
                        slot["k"] += 1
                    slot["min_dists"].append(min_d)
                    raw_contact_observations.append({
                        "job_id": jid,
                        "job_name": job_name,
                        "design_id": str(design.id),
                        "seed": seed,
                        "sample": sample,
                        "aligned_pos": int(aligned_pos),
                        "canonical_label": canon_label,
                        "residue": q_res.label,
                        "res_num": int(q_res.res_num),
                        "min_dist_angstrom": min_d,
                        "is_contact": is_c,
                    })

        runs_list.append({
            "job_id": jid,
            "job_name": job_name,
            "chain_labels": chain_labels,
            "anchor_chain": anchor_chain,
            "partner_chain": partner_chain,
            "n_models": len(parsed_models),
            "n_seeds": len(run_seeds) if run_seeds else (1 if parsed_models else 0),
            "anchor_length": rep_anchor_length,
            "aligned_residues": rep_aligned_residues,
            "core_residues": rep_core_residues,
            "representative_design_id": str(rep_design.id),
            "representative_design_name": str(rep_design.name),
            "representative_pdb_url": f"/api/designs/{rep_design.id}/structure",
            "aligned_cif_url": f"/api/analytics/cohort-compare/{bms_run_id}/aligned-cif?job_id={jid}&design_id={rep_design.id}",
            "transform_row_major_4x4": rep_transform,
            "is_reference": bool(jid == reference_job_id),
            "core_rmsd_median": None,
            "partner_lrmsd_median": None,
            "partner_tilt_deg_median": None,
            "iptm_median": None,
            "ptm_median": None,
        })

    contacts_list: list[dict[str, Any]] = []
    contact_min_dists: dict[tuple[str, int], list[float]] = {}
    for aligned_pos in sorted(contacting_positions):
        canon_label, ref_res_lbl = canonical_pos_meta[aligned_pos]
        per_run: dict[str, dict[str, Any]] = {}
        for jid in ordered_job_ids:
            slot = contact_acc.get((jid, aligned_pos))
            if slot is None:
                continue
            k_val = int(slot["k"])
            n_val = int(slot["n"])
            contact_min_dists[(jid, aligned_pos)] = list(slot["min_dists"])
            per_run[jid] = {
                "residue": str(slot["residue"]),
                "res_num": int(slot["res_num"]),
                "k": k_val,
                "n": n_val,
                "persistence": (float(k_val) / float(n_val)) if n_val > 0 else 0.0,
                "min_dist_median": None,
                "ci_low": None,
                "ci_high": None,
                "fisher_p": None,
                "fdr_q": None,
            }
        contacts_list.append({
            "aligned_pos": int(aligned_pos),
            "canonical_label": canon_label,
            "reference_residue": ref_res_lbl,
            "per_run": per_run,
        })

    contacts_parquet_rows = [
        obs for obs in raw_contact_observations if int(obs["aligned_pos"]) in contacting_positions
    ]

    residue_plddt_list: list[dict[str, Any]] = []
    for aligned_pos in sorted(canonical_pos_meta.keys()):
        canon_label, _ref_res_lbl = canonical_pos_meta[aligned_pos]
        per_run_plddt: dict[str, float] = {}
        per_run_delta_plddt: dict[str, float] = {}
        for jid in ordered_job_ids:
            cnt = plddt_cnt_by_run_pos.get((jid, aligned_pos), 0)
            if cnt <= 0:
                continue
            holo_val = plddt_sum_by_run_pos[(jid, aligned_pos)] / float(cnt)
            per_run_plddt[jid] = round(holo_val, 4)
            matched_apo_id = holo_to_apo.get(jid)
            if matched_apo_id:
                apo_val = apo_plddt_by_apo_job.get(matched_apo_id, {}).get(aligned_pos)
                if apo_val is not None:
                    per_run_delta_plddt[jid] = round(holo_val - float(apo_val), 4)
        if per_run_plddt:
            residue_plddt_list.append({
                "aligned_pos": int(aligned_pos),
                "canonical_label": canon_label,
                "per_run_plddt": per_run_plddt,
                "per_run_delta_plddt": per_run_delta_plddt,
            })

    parquet_artifacts = _write_cohort_parquet_tables(
        cache_key,
        models_rows=models_list,
        contacts_rows=contacts_parquet_rows,
        plddt_rows=plddt_parquet_rows,
    )

    stats_toolkit_block, primary_stats_run = _run_cohort_stats_toolkit(
        cache_key=cache_key,
        bms_run_id=bms_run_id,
        reference_job_id=reference_job_id,
        ordered_job_ids=ordered_job_ids,
        runs_list=runs_list,
        models_list=models_list,
        contacts_list=contacts_list,
        contact_min_dists=contact_min_dists,
        parquet_artifacts=parquet_artifacts,
        client=client,
    )

    full_result: dict[str, Any] = {
        "selection_signature": selection_signature,
        "config": cfg,
        "runs": runs_list,
        "models": models_list,
        "contacts": contacts_list,
        "residue_plddt": residue_plddt_list,
        "parquet_artifacts": parquet_artifacts,
        "stats_toolkit": stats_toolkit_block,
    }
    summary_payload: dict[str, Any] = {
        "selection_signature": selection_signature,
        "job_ids": ordered_job_ids,
        "reference_job_id": reference_job_id,
        "n_runs": len(runs_list),
        "n_models": len(models_list),
        "n_contacts": len(contacts_list),
        "stats_toolkit_status": stats_toolkit_block["status"],
        "tools_invoked": list(stats_toolkit_block["tools_invoked"]),
        "parquet_artifacts": parquet_artifacts,
    }
    return full_result, summary_payload, None, primary_stats_run


def apply_cohort_response_window(
    full_result: Mapping[str, Any] | None,
    *,
    run_id: str,
    status: str,
    cache_hit: bool,
    selection_signature: str,
    config: Mapping[str, Any],
    error_message: str | None = None,
    limit_models: int = 500,
    offset_models: int = 0,
    min_contact_persistence: float = 0.05,
    job_id: str | None = None,
) -> dict[str, Any]:
    """Assemble CohortCompareResponse with bounded model windowing and contact persistence filter."""
    if not isinstance(full_result, Mapping):
        default_st_status = "pending" if status in {"queued", "running"} else "unavailable"
        return {
            "run_id": run_id,
            "status": status,
            "cache_hit": bool(cache_hit),
            "selection_signature": selection_signature,
            "error_message": error_message,
            "config": dict(config),
            "runs": [],
            "models": [],
            "models_total": 0,
            "models_offset": int(offset_models),
            "models_limit": int(limit_models),
            "contacts": [],
            "residue_plddt": [],
            "parquet_artifacts": {},
            "stats_toolkit": _empty_stats_toolkit_block(status=default_st_status, reason=error_message),
        }

    raw_runs = [dict(r) for r in (full_result.get("runs") or []) if isinstance(r, Mapping)]
    for r in raw_runs:
        rep_id = r.get("representative_design_id")
        jid = r.get("job_id")
        if rep_id and jid:
            r["aligned_cif_url"] = f"/api/analytics/cohort-compare/{run_id}/aligned-cif?job_id={jid}&design_id={rep_id}"

    all_models = [dict(m) for m in (full_result.get("models") or []) if isinstance(m, Mapping)]
    if job_id:
        filtered_models = [m for m in all_models if str(m.get("job_id")) == str(job_id)]
    else:
        filtered_models = all_models
    models_total = len(filtered_models)
    start = max(0, int(offset_models))
    lim = max(1, int(limit_models))
    windowed_models = filtered_models[start : start + lim]

    all_contacts = [dict(c) for c in (full_result.get("contacts") or []) if isinstance(c, Mapping)]
    min_p = float(min_contact_persistence)
    filtered_contacts: list[dict[str, Any]] = []
    for c in all_contacts:
        per_run = c.get("per_run") if isinstance(c.get("per_run"), Mapping) else {}
        max_p = max((float(v.get("persistence", 0.0)) for v in per_run.values() if isinstance(v, Mapping)), default=0.0)
        if max_p >= min_p:
            filtered_contacts.append(c)

    return {
        "run_id": run_id,
        "status": status,
        "cache_hit": bool(cache_hit),
        "selection_signature": str(full_result.get("selection_signature") or selection_signature),
        "error_message": error_message,
        "config": dict(full_result.get("config") or config),
        "runs": raw_runs,
        "models": windowed_models,
        "models_total": models_total,
        "models_offset": start,
        "models_limit": lim,
        "contacts": filtered_contacts,
        "residue_plddt": list(full_result.get("residue_plddt") or []),
        "parquet_artifacts": dict(full_result.get("parquet_artifacts") or {}),
        "stats_toolkit": dict(full_result.get("stats_toolkit") or _empty_stats_toolkit_block()),
    }


def render_cohort_tsv(full_result: Mapping[str, Any], *, job_id: str | None = None) -> str:
    """Render tab-separated summary of all cohort models."""
    columns = (
        "job_id",
        "job_name",
        "design_id",
        "design_name",
        "display_label",
        "seed",
        "sample",
        "iptm",
        "ptm",
        "conf_score",
        "core_rmsd",
        "partner_lrmsd",
        "partner_tilt_deg",
        "interface_contact_count",
        "mean_anchor_plddt",
        "mean_interface_plddt",
        "ipsae",
        "ipsae_min",
        "pdockq",
        "pdockq2",
        "lis",
        "ranking_score",
        "buried_sasa",
        "interface_ddg",
    )
    from services.storage_blobs import is_blob_ref
    buf = io.StringIO()
    buf.write("\t".join(columns) + "\n")
    models = full_result.get("models") or []
    for row in models:
        if not isinstance(row, Mapping):
            continue
        if job_id and str(row.get("job_id")) != str(job_id):
            continue
        vals: list[str] = []
        for col in columns:
            v = row.get(col)
            if v is None or is_blob_ref(v):
                vals.append("")
            elif isinstance(v, float):
                vals.append(f"{v:.6g}")
            else:
                vals.append(str(v).replace("\t", " ").replace("\n", " "))
        buf.write("\t".join(vals) + "\n")
    return buf.getvalue()


def render_aligned_mmcif(
    structure_path: Path,
    transform_row_major_4x4: Sequence[float],
    chain_labels: Mapping[str, str],
) -> str:
    """Apply Kabsch 4x4 transform in memory and populate _entity.pdbx_description without modifying disk."""
    if len(transform_row_major_4x4) != 16:
        raise ValueError("transform_row_major_4x4 must have exactly 16 elements")
    m = [float(x) for x in transform_row_major_4x4]
    rot = gemmi.Mat33([
        [m[0], m[1], m[2]],
        [m[4], m[5], m[6]],
        [m[8], m[9], m[10]],
    ])
    vec = gemmi.Vec3(m[3], m[7], m[11])
    transform = gemmi.Transform(rot, vec)

    st = gemmi.read_structure(str(structure_path))
    for model in st:
        for chain in model:
            for res in chain:
                for atom in res:
                    moved = transform.apply(atom.pos)
                    atom.pos = gemmi.Position(moved.x, moved.y, moved.z)

    st.setup_entities()
    st.assign_label_seq_id()
    block = st.make_mmcif_block()

    subchain_to_auth: dict[str, str] = {}
    if len(st) > 0:
        for chain in st[0]:
            for res in chain:
                if res.subchain and res.subchain not in subchain_to_auth:
                    subchain_to_auth[res.subchain] = str(chain.name)

    entity_to_auth_chains: dict[str, list[str]] = defaultdict(list)
    asym_table = block.find(["_struct_asym.id", "_struct_asym.entity_id"])
    for row in asym_table:
        sub_id = gemmi.cif.as_string(row[0])
        ent_id = gemmi.cif.as_string(row[1])
        auth_ch = subchain_to_auth.get(sub_id, sub_id)
        if auth_ch not in entity_to_auth_chains[ent_id]:
            entity_to_auth_chains[ent_id].append(auth_ch)

    entity_ids = [gemmi.cif.as_string(v) for v in block.find_values("_entity.id")]
    entity_types = [gemmi.cif.as_string(v) for v in block.find_values("_entity.type")]
    existing_descs = [gemmi.cif.as_string(v) for v in block.find_values("_entity.pdbx_description")]
    if entity_ids:
        if len(entity_types) != len(entity_ids):
            entity_types = ["polymer"] * len(entity_ids)
        if len(existing_descs) != len(entity_ids):
            existing_descs = ["?"] * len(entity_ids)
        new_rows: list[list[str]] = []
        for eid, etype, old_desc in zip(entity_ids, entity_types, existing_descs):
            auth_chains = entity_to_auth_chains.get(eid, [])
            resolved_names: list[str] = []
            for ach in auth_chains:
                lbl = str(chain_labels.get(ach) or "").strip()
                if lbl and lbl not in resolved_names:
                    resolved_names.append(lbl)
            desc = ", ".join(resolved_names) if resolved_names else (old_desc if old_desc else "?")
            new_rows.append([
                gemmi.cif.quote(eid),
                gemmi.cif.quote(etype),
                gemmi.cif.quote(desc) if desc != "?" else "?",
            ])
        ent_cat = block.find_mmcif_category("_entity.")
        if ent_cat:
            ent_cat.erase()
        loop = block.init_loop("_entity.", ["id", "type", "pdbx_description"])
        for row_vals in new_rows:
            loop.add_row(row_vals)

    return block.as_string()


def build_cohort_population_sources(
    job_ids: Sequence[str],
    *,
    groups_by_job_id: Mapping[str, str] | None = None,
    conditions_by_job_id: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Build uncapped unified population source specs for a cohort of Jobs (R2.05).

    Never applies representative caps (e.g. max_models_per_job) to population membership.
    """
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


async def project_cohort_population(
    session: AsyncSession,
    *,
    job_ids: Sequence[str],
    definition: Mapping[str, Any],
    groups_by_job_id: Mapping[str, str] | None = None,
    conditions_by_job_id: Mapping[str, str] | None = None,
    current_user: Any = None,
):
    """Project the full uncapped cohort into the unified PopulationProjectionResult (R2.05/R2.06/R2.22)."""
    from services.populations import project_population_observations

    sources = build_cohort_population_sources(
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
