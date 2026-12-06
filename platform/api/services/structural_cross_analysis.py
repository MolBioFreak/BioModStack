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
)
from services.structure_utils import detect_helix_spans_hbond

STRUCTURAL_CROSS_ANALYSIS_V1 = "structural_cross_analysis_v1"
DEFAULT_RIGID_CORE_PLDDT_CUTOFF = 80.0
DEFAULT_SHIFT_PEAK_THRESHOLD_ANGSTROM = 1.5
MAX_JOBS_PER_CROSS_ANALYSIS = 24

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
    }


def _resolve_structure_path(path_str: str | None) -> Path:
    raw = Path(str(path_str or "")).expanduser()
    return resolve_runtime_data_path(raw) if raw.is_absolute() else raw.resolve()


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

    return {
        "rmsf": _write_immutable_parquet(artifact_dir / "rmsf.parquet", rmsf_table),
        "within_rmsd": _write_immutable_parquet(artifact_dir / "within_rmsd.parquet", within_table),
    }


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
    pairwise_comparisons: list[dict[str, Any]] = []
    for idx_a in range(len(ordered_job_ids)):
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
    )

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

    # Per-canonical-position RMSF track for convenient JSON consumption
    all_canon_positions = sorted({hp for m in rmsf_by_job_canon.values() for hp in m.keys()})
    residue_rmsf_track: list[dict[str, Any]] = []
    for hp in all_canon_positions:
        per_job_rmsf: dict[str, float] = {}
        per_job_plddt: dict[str, float] = {}
        for jid in ordered_job_ids:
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
        "jobs": jobs_output,
        "pairwise_comparisons": pairwise_comparisons,
        "pocket_widths": pocket_widths,
        "residue_rmsf": residue_rmsf_track,
        "parquet_artifacts": parquet_artifacts,
        "stats_toolkit_status": st_block["status"],
        "stats_toolkit": st_block,
    }
    summary_payload: dict[str, Any] = {
        "selection_signature": selection_signature,
        "job_ids": ordered_job_ids,
        "reference_job_id": reference_job_id,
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
            "jobs": [],
            "pairwise_comparisons": [],
            "pocket_widths": [],
            "residue_rmsf": [],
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
        "jobs": jobs_out,
        "pairwise_comparisons": list(full_result.get("pairwise_comparisons") or []),
        "pocket_widths": list(full_result.get("pocket_widths") or []),
        "residue_rmsf": list(full_result.get("residue_rmsf") or []),
        "parquet_artifacts": dict(full_result.get("parquet_artifacts") or {}),
        "stats_toolkit_status": str(full_result.get("stats_toolkit_status") or st_block.get("status") or "unavailable"),
        "stats_toolkit": st_block,
    }


__all__ = [
    "STRUCTURAL_CROSS_ANALYSIS_V1",
    "ParsedBackboneChain",
    "compute_structural_cross_analysis",
    "compute_structural_cross_analysis_selection_signature",
    "format_structural_cross_analysis_response",
    "normalize_exclude_ranges",
    "normalize_pocket_pairs",
    "normalize_residue_crosswalk",
    "normalize_structural_cross_analysis_params",
    "normalize_subdomains",
    "parse_backbone_chain",
]
