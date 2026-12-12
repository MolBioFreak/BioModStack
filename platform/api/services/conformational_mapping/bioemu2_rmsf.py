"""Deterministic Kabsch CA-aligned per-residue RMSF computation for BioEmu2 ensembles."""

from __future__ import annotations

import csv
from dataclasses import dataclass
import io
import json
import math
import os
from pathlib import Path, PurePosixPath
import tempfile
from typing import Any, Mapping, Sequence

import numpy as np

from .bioemu2_contract import (
    BIOEMU2_BACKEND,
    BIOEMU2_BACKEND_DIR,
    BIOEMU2_RMSF_FILENAME,
)

BIOEMU2_RMSF_SCHEMA_NAME = "bioemu2_rmsf"
BIOEMU2_RMSF_SCHEMA_VERSION = 1
BIOEMU2_RMSF_ATOM_SELECTION = "CA"
BIOEMU2_RMSF_UNITS = "angstrom"
BIOEMU2_RMSF_ALIGNMENT_METHOD = "kabsch_ca_to_reference"
BIOEMU2_RMSF_CSV_COLUMNS = (
    "scope",
    "scope_id",
    "chain_id",
    "seq_id",
    "res_name",
    "rmsf_angstrom",
    "n_conformers",
)
BIOEMU2_RMSF_MAX_MOBILE_REGIONS = 6
BIOEMU2_RMSF_ZERO_THRESHOLD = 1e-6
BIOEMU2_MDS_ARTIFACT_FILENAME = "cm_bioemu2_mds_v1.json"

_MISSING_CIF_VALUES = {".", "?", ""}
_ACCEPTED_ALTLOCS = {".", "?", "", "A"}
_VALID_STATUSES = {"available", "insufficient_conformers", "unavailable"}
_REQUIRED_PAYLOAD_KEYS = {
    "schema_name",
    "schema_version",
    "status",
    "reason",
    "request_id",
    "atom_selection",
    "units",
    "alignment_method",
    "reference_candidate_id",
    "n_conformers",
    "n_residues",
    "summary",
    "residues",
    "rollouts",
    "clusters",
    "mobile_regions",
}


@dataclass(frozen=True)
class CaResidueAtom:
    """One parsed CA atom record preserving label and author residue identifiers."""

    chain_id: str
    auth_chain_id: str
    seq_id: int
    auth_seq_id: int
    res_name: str
    x: float
    y: float
    z: float


@dataclass(frozen=True)
class ParsedConformer:
    """Parsed CA coordinate map and ensemble metadata for a single conformer."""

    candidate_id: str
    atoms: dict[tuple[str, int], CaResidueAtom]
    backend_coordinates: dict[str, Any]
    order_index: int


def _round_rmsf(value: float) -> float:
    if not math.isfinite(value) or abs(value) < 1e-12:
        return 0.0
    return round(float(value), 6)


def _is_nonneg_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _parse_int(raw: str | None) -> int | None:
    if raw is None or raw in _MISSING_CIF_VALUES:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _parse_finite_float(raw: str | None) -> float | None:
    if raw is None or raw in _MISSING_CIF_VALUES:
        return None
    try:
        val = float(raw)
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _is_safe_relative_posix_path(rel: str) -> bool:
    if not isinstance(rel, str) or not rel or "\\" in rel:
        return False
    posix = PurePosixPath(rel)
    return (
        not posix.is_absolute()
        and posix.as_posix() == rel
        and not any(part in {"", ".", ".."} for part in posix.parts)
    )


def _resolve_contained_regular_file(result_root: Path, relative_path: str) -> Path | None:
    if not _is_safe_relative_posix_path(relative_path):
        return None
    try:
        root_resolved = result_root.resolve(strict=True)
    except OSError:
        return None
    current = result_root
    for part in PurePosixPath(relative_path).parts:
        current = current / part
        if current.is_symlink():
            return None
    try:
        resolved = current.resolve(strict=True)
    except OSError:
        return None
    if not resolved.is_relative_to(root_resolved) or not resolved.is_file():
        return None
    return resolved


def resolve_bioemu2_canonical_result_dir(output_dir: str | Path | None) -> Path | None:
    """Locate the persisted canonical BioEmu2 result directory under a job output_dir."""
    if output_dir is None:
        return None
    raw = str(output_dir).strip()
    if not raw:
        return None
    output_path = Path(raw)
    if not output_path.exists() or output_path.is_symlink() or not output_path.is_dir():
        return None
    exact_roots = (
        output_path / "final" / "conformational_mapping" / BIOEMU2_BACKEND_DIR / "canonical_result",
        output_path / "final" / "conformational_mapping" / BIOEMU2_BACKEND_DIR,
        output_path / BIOEMU2_BACKEND_DIR / "canonical_result",
        output_path / BIOEMU2_BACKEND_DIR,
        output_path,
    )
    for candidate in exact_roots:
        ensemble_path = candidate / "cm_ensemble_v1.json"
        if (
            candidate.exists()
            and not candidate.is_symlink()
            and candidate.is_dir()
            and ensemble_path.exists()
            and not ensemble_path.is_symlink()
            and ensemble_path.is_file()
        ):
            return candidate
    return None


def _tokenize_cif_line(line: str) -> list[str]:
    """Tokenize one non-semicolon mmCIF line following CIF 1.1 quoting rules."""
    tokens: list[str] = []
    n = len(line)
    i = 0
    while i < n:
        while i < n and line[i] in " \t\r":
            i += 1
        if i >= n or line[i] == "#":
            break
        ch = line[i]
        if ch in ("'", '"'):
            quote = ch
            start = i + 1
            j = start
            found_end = -1
            while j < n:
                if line[j] == quote and (j + 1 == n or line[j + 1] in " \t\r"):
                    found_end = j
                    break
                j += 1
            if found_end == -1:
                tokens.append(line[start:])
                break
            tokens.append(line[start:found_end])
            i = found_end + 1
        else:
            start = i
            while i < n and line[i] not in " \t\r":
                i += 1
            tokens.append(line[start:i])
    return tokens


def _is_cif_control_token(token: str) -> bool:
    lowered = token.lower()
    return (
        lowered == "loop_"
        or lowered == "stop_"
        or lowered.startswith("data_")
        or lowered.startswith("save_")
        or token.startswith("_")
    )


def _extract_atom_site_loop(text: str) -> tuple[list[str], list[list[str]]]:
    """Extract the _atom_site.* column names and row token lists from mmCIF text."""
    tokens: list[str] = []
    lines = text.splitlines()
    line_idx = 0
    num_lines = len(lines)
    while line_idx < num_lines:
        line = lines[line_idx]
        if line.startswith(";"):
            block = [line[1:]]
            line_idx += 1
            while line_idx < num_lines and not lines[line_idx].startswith(";"):
                block.append(lines[line_idx])
                line_idx += 1
            tokens.append("\n".join(block))
            line_idx += 1
            continue
        tokens.extend(_tokenize_cif_line(line))
        line_idx += 1

    idx = 0
    total = len(tokens)
    while idx < total:
        if tokens[idx].lower() != "loop_":
            idx += 1
            continue
        idx += 1
        tags: list[str] = []
        while idx < total and tokens[idx].startswith("_"):
            tags.append(tokens[idx])
            idx += 1
        if not tags:
            continue
        is_atom_site = all(tag.startswith("_atom_site.") for tag in tags)
        values: list[str] = []
        while idx < total and not _is_cif_control_token(tokens[idx]):
            if is_atom_site:
                values.append(tokens[idx])
            idx += 1
        if is_atom_site:
            width = len(tags)
            col_names = [tag[len("_atom_site.") :] for tag in tags]
            n_rows = len(values) // width
            rows = [values[r * width : (r + 1) * width] for r in range(n_rows)]
            return col_names, rows
    return [], []


def parse_mmcif_ca_atoms(source: str | bytes | Path) -> dict[tuple[str, int], CaResidueAtom]:
    """Parse model-1 CA atoms (first altloc '.' or 'A') from an mmCIF structure."""
    if isinstance(source, Path):
        text = source.read_text(encoding="utf-8", errors="replace")
    elif isinstance(source, bytes):
        text = source.decode("utf-8", errors="replace")
    else:
        text = str(source)

    col_names, rows = _extract_atom_site_loop(text)
    if not col_names or not rows:
        return {}
    col_idx = {name: i for i, name in enumerate(col_names)}

    x_idx = col_idx.get("Cartn_x")
    y_idx = col_idx.get("Cartn_y")
    z_idx = col_idx.get("Cartn_z")
    if x_idx is None or y_idx is None or z_idx is None:
        return {}

    group_idx = col_idx.get("group_PDB")
    type_symbol_idx = col_idx.get("type_symbol")
    label_atom_idx = col_idx.get("label_atom_id")
    auth_atom_idx = col_idx.get("auth_atom_id")
    alt_idx = col_idx.get("label_alt_id")
    model_idx = col_idx.get("pdbx_PDB_model_num")
    label_asym_idx = col_idx.get("label_asym_id")
    auth_asym_idx = col_idx.get("auth_asym_id")
    label_seq_idx = col_idx.get("label_seq_id")
    auth_seq_idx = col_idx.get("auth_seq_id")
    label_comp_idx = col_idx.get("label_comp_id")
    auth_comp_idx = col_idx.get("auth_comp_id")

    if label_atom_idx is None and auth_atom_idx is None:
        return {}
    if label_seq_idx is None and auth_seq_idx is None:
        return {}

    atoms: dict[tuple[str, int], CaResidueAtom] = {}
    for row in rows:
        if group_idx is not None and row[group_idx] != "ATOM":
            continue
        if model_idx is not None:
            model_raw = row[model_idx]
            if model_raw not in _MISSING_CIF_VALUES:
                model_num = _parse_int(model_raw)
                if model_num != 1:
                    continue
        atom_name = row[label_atom_idx] if label_atom_idx is not None else "."
        if atom_name in _MISSING_CIF_VALUES and auth_atom_idx is not None:
            atom_name = row[auth_atom_idx]
        if atom_name.strip() != "CA":
            continue
        if type_symbol_idx is not None:
            elem = row[type_symbol_idx].strip()
            if elem not in _MISSING_CIF_VALUES and elem.upper() != "C":
                continue
        if alt_idx is not None:
            alt = row[alt_idx].strip()
            if alt not in _ACCEPTED_ALTLOCS:
                continue

        label_chain = row[label_asym_idx].strip() if label_asym_idx is not None else "."
        auth_chain = row[auth_asym_idx].strip() if auth_asym_idx is not None else "."
        chain_id = label_chain if label_chain not in _MISSING_CIF_VALUES else (
            auth_chain if auth_chain not in _MISSING_CIF_VALUES else "A"
        )
        auth_chain_id = auth_chain if auth_chain not in _MISSING_CIF_VALUES else chain_id

        label_seq = _parse_int(row[label_seq_idx]) if label_seq_idx is not None else None
        auth_seq = _parse_int(row[auth_seq_idx]) if auth_seq_idx is not None else None
        seq_id = label_seq if label_seq is not None else auth_seq
        if seq_id is None:
            continue
        auth_seq_id = auth_seq if auth_seq is not None else seq_id

        key = (chain_id, seq_id)
        if key in atoms:
            continue

        x = _parse_finite_float(row[x_idx])
        y = _parse_finite_float(row[y_idx])
        z = _parse_finite_float(row[z_idx])
        if x is None or y is None or z is None:
            continue

        label_comp = row[label_comp_idx].strip() if label_comp_idx is not None else "."
        auth_comp = row[auth_comp_idx].strip() if auth_comp_idx is not None else "."
        res_name = label_comp if label_comp not in _MISSING_CIF_VALUES else (
            auth_comp if auth_comp not in _MISSING_CIF_VALUES else "UNK"
        )
        atoms[key] = CaResidueAtom(
            chain_id=chain_id,
            auth_chain_id=auth_chain_id,
            seq_id=seq_id,
            auth_seq_id=auth_seq_id,
            res_name=res_name,
            x=x,
            y=y,
            z=z,
        )
    return atoms


def kabsch_superpose(mobile_coords: Any, reference_coords: Any) -> np.ndarray:
    """Rigid-body Kabsch superposition (det(R) = +1) aligning mobile_coords onto reference_coords."""
    mobile = np.asarray(mobile_coords, dtype=np.float64)
    reference = np.asarray(reference_coords, dtype=np.float64)
    if (
        mobile.ndim != 2
        or reference.ndim != 2
        or mobile.shape != reference.shape
        or mobile.shape[1] != 3
        or mobile.shape[0] < 1
    ):
        raise ValueError(f"invalid coordinates for Kabsch superposition: {mobile.shape} vs {reference.shape}")
    if not np.isfinite(mobile).all() or not np.isfinite(reference).all():
        raise ValueError("non-finite coordinates encountered during Kabsch superposition")

    centroid_m = mobile.mean(axis=0)
    centroid_r = reference.mean(axis=0)
    p = mobile - centroid_m
    q = reference - centroid_r
    cov = p.T @ q
    u, _s, vt = np.linalg.svd(cov)
    det = float(np.linalg.det(vt.T @ u.T))
    d_sign = np.diag([1.0, 1.0, -1.0 if det < 0.0 else 1.0])
    rotation = vt.T @ d_sign @ u.T
    return (p @ rotation.T) + centroid_r


def compute_kabsch_rmsf(coords_stack: Any, *, reference_index: int = 0) -> np.ndarray:
    """Align all conformers onto reference_index via Kabsch and compute per-residue RMSF in Angstroms."""
    stack = np.asarray(coords_stack, dtype=np.float64)
    if stack.ndim != 3 or stack.shape[0] < 2 or stack.shape[1] < 1 or stack.shape[2] != 3:
        raise ValueError(f"invalid conformer coordinate stack shape: {stack.shape}")
    if not np.isfinite(stack).all():
        raise ValueError("non-finite coordinates in conformer coordinate stack")
    if reference_index < 0 or reference_index >= stack.shape[0]:
        raise ValueError(f"reference_index {reference_index} out of range for {stack.shape[0]} conformers")

    ref = stack[reference_index]
    aligned = np.empty_like(stack, dtype=np.float64)
    for idx in range(stack.shape[0]):
        if idx == reference_index:
            aligned[idx] = ref
        else:
            aligned[idx] = kabsch_superpose(stack[idx], ref)

    mean_coords = aligned.mean(axis=0)
    diff = aligned - mean_coords[None, :, :]
    sq_dist = np.sum(diff * diff, axis=2)
    rmsf = np.sqrt(np.maximum(0.0, np.mean(sq_dist, axis=0)))
    rmsf = np.where(rmsf < 1e-12, 0.0, rmsf)
    return rmsf


def detect_mobile_regions(
    residues: Sequence[Mapping[str, Any]],
    *,
    max_regions: int = BIOEMU2_RMSF_MAX_MOBILE_REGIONS,
) -> list[dict[str, Any]]:
    """Return top non-overlapping contiguous high-flexibility windows ranked descending by max RMSF."""
    if not residues or max_regions <= 0:
        return []
    values = np.asarray([float(item["rmsf_angstrom"]) for item in residues], dtype=np.float64)
    if not np.isfinite(values).all() or float(values.max()) <= BIOEMU2_RMSF_ZERO_THRESHOLD:
        return []

    mean_v = float(values.mean())
    std_v = float(values.std())
    threshold = max(mean_v + 0.5 * std_v, BIOEMU2_RMSF_ZERO_THRESHOLD)

    windows: list[list[int]] = []
    current: list[int] = []
    for idx, res in enumerate(residues):
        if float(values[idx]) >= threshold:
            if current:
                prev_res = residues[current[-1]]
                if (
                    str(res["chain_id"]) == str(prev_res["chain_id"])
                    and int(res["seq_id"]) == int(prev_res["seq_id"]) + 1
                ):
                    current.append(idx)
                else:
                    windows.append(current)
                    current = [idx]
            else:
                current = [idx]
        elif current:
            windows.append(current)
            current = []
    if current:
        windows.append(current)

    regions: list[dict[str, Any]] = []
    for win in windows:
        win_vals = values[win]
        peak_local_idx = int(np.argmax(win_vals))
        start_res = residues[win[0]]
        end_res = residues[win[-1]]
        peak_res = residues[win[peak_local_idx]]
        regions.append(
            {
                "chain_id": str(start_res["chain_id"]),
                "start_seq_id": int(start_res["seq_id"]),
                "end_seq_id": int(end_res["seq_id"]),
                "start_res_name": str(start_res["res_name"]),
                "end_res_name": str(end_res["res_name"]),
                "mean_rmsf_angstrom": _round_rmsf(float(np.mean(win_vals))),
                "max_rmsf_angstrom": _round_rmsf(float(np.max(win_vals))),
                "peak_seq_id": int(peak_res["seq_id"]),
                "peak_res_name": str(peak_res["res_name"]),
            }
        )
    regions.sort(
        key=lambda item: (
            -float(item["max_rmsf_angstrom"]),
            -float(item["mean_rmsf_angstrom"]),
            str(item["chain_id"]),
            int(item["start_seq_id"]),
        )
    )
    return regions[:max_regions]


def build_bioemu2_rmsf_status_payload(
    *,
    request_id: str,
    status: str,
    reason: str,
    n_conformers: int = 0,
) -> dict[str, Any]:
    """Construct an honest non-available or insufficient_conformers BioEmu2 RMSF response."""
    return {
        "schema_name": BIOEMU2_RMSF_SCHEMA_NAME,
        "schema_version": BIOEMU2_RMSF_SCHEMA_VERSION,
        "status": status,
        "reason": reason,
        "request_id": str(request_id),
        "atom_selection": BIOEMU2_RMSF_ATOM_SELECTION,
        "units": BIOEMU2_RMSF_UNITS,
        "alignment_method": BIOEMU2_RMSF_ALIGNMENT_METHOD,
        "reference_candidate_id": None,
        "n_conformers": int(n_conformers),
        "n_residues": 0,
        "summary": None,
        "residues": [],
        "rollouts": [],
        "clusters": [],
        "mobile_regions": [],
    }


def _cluster_sort_key(cluster_id: str) -> tuple[int, int, str]:
    try:
        return (0, int(cluster_id), cluster_id)
    except ValueError:
        return (1, 0, cluster_id)


def _normalize_cluster_id(raw: Any) -> str | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        if raw < 0:
            return None
        return str(raw)
    text = str(raw).strip()
    if not text or text == "-1":
        return None
    return text


def _extract_mds_cluster_info(
    mds_payload: Mapping[str, Any] | None,
    valid_candidate_ids: set[str],
) -> tuple[str | None, dict[str, list[str]], dict[str, str]]:
    """Extract preferred reference medoid, cluster member candidate IDs, and per-cluster medoids."""
    if not isinstance(mds_payload, Mapping) or mds_payload.get("status") != "available":
        return None, {}, {}

    mds_cids_raw = mds_payload.get("candidate_ids")
    mds_cids: list[str] = (
        [str(cid) for cid in mds_cids_raw if isinstance(cid, str) and cid]
        if isinstance(mds_cids_raw, list)
        else []
    )

    cluster_members: dict[str, list[str]] = {}
    seen_per_cluster: dict[str, set[str]] = {}
    raw_coords = mds_payload.get("coordinates")
    if isinstance(raw_coords, list):
        for entry in raw_coords:
            if not isinstance(entry, Mapping):
                continue
            cid = entry.get("candidate_id")
            cl_str = _normalize_cluster_id(entry.get("cluster_id"))
            if isinstance(cid, str) and cid in valid_candidate_ids and cl_str is not None:
                seen = seen_per_cluster.setdefault(cl_str, set())
                if cid not in seen:
                    seen.add(cid)
                    cluster_members.setdefault(cl_str, []).append(cid)

    if not cluster_members:
        raw_labels = mds_payload.get("cluster_labels")
        if isinstance(raw_labels, list) and len(raw_labels) == len(mds_cids):
            for cid, label in zip(mds_cids, raw_labels):
                cl_str = _normalize_cluster_id(label)
                if cid in valid_candidate_ids and cl_str is not None:
                    seen = seen_per_cluster.setdefault(cl_str, set())
                    if cid not in seen:
                        seen.add(cid)
                        cluster_members.setdefault(cl_str, []).append(cid)

    cluster_medoids: dict[str, str] = {}
    preferred_ref: str | None = None
    cluster_summary = mds_payload.get("cluster_summary")
    if isinstance(cluster_summary, Mapping) and isinstance(cluster_summary.get("clusters"), list):
        ranked_clusters: list[tuple[int, tuple[int, int, str], str]] = []
        for entry in cluster_summary["clusters"]:
            if not isinstance(entry, Mapping):
                continue
            cl_str = _normalize_cluster_id(entry.get("cluster_id"))
            if cl_str is None:
                continue
            medoid_cid: str | None = None
            raw_mcid = entry.get("medoid_candidate_id")
            if isinstance(raw_mcid, str) and raw_mcid in valid_candidate_ids:
                medoid_cid = raw_mcid
            else:
                raw_midx = entry.get("medoid_index")
                if _is_nonneg_int(raw_midx) and raw_midx < len(mds_cids):
                    cand = mds_cids[raw_midx]
                    if cand in valid_candidate_ids:
                        medoid_cid = cand
            if medoid_cid is not None:
                cluster_medoids[cl_str] = medoid_cid
                raw_size = entry.get("size")
                size = int(raw_size) if _is_nonneg_int(raw_size) else len(cluster_members.get(cl_str, []))
                ranked_clusters.append((-size, _cluster_sort_key(cl_str), medoid_cid))
        if ranked_clusters:
            ranked_clusters.sort()
            preferred_ref = ranked_clusters[0][2]

    if preferred_ref is None:
        raw_medoid_cids = mds_payload.get("medoid_candidate_ids")
        if isinstance(raw_medoid_cids, list):
            for cid in raw_medoid_cids:
                if isinstance(cid, str) and cid in valid_candidate_ids:
                    preferred_ref = cid
                    break
    if preferred_ref is None:
        raw_medoid_indices = mds_payload.get("medoid_indices")
        if isinstance(raw_medoid_indices, list):
            for midx in raw_medoid_indices:
                if _is_nonneg_int(midx) and midx < len(mds_cids):
                    cand = mds_cids[midx]
                    if cand in valid_candidate_ids:
                        preferred_ref = cand
                        break

    return preferred_ref, cluster_members, cluster_medoids


def compute_bioemu2_rmsf_from_conformers(
    *,
    request_id: str,
    conformers: Sequence[ParsedConformer],
    mds_payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute the full BioEmu2 RMSF payload from parsed conformers and optional MDS metadata."""
    if len(conformers) < 2:
        return build_bioemu2_rmsf_status_payload(
            request_id=request_id,
            status="insufficient_conformers",
            reason="requires_at_least_2_conformers",
            n_conformers=len(conformers),
        )

    common_keys_set: set[tuple[str, int]] = set(conformers[0].atoms.keys())
    for conf in conformers[1:]:
        common_keys_set &= set(conf.atoms.keys())
    common_keys = sorted(common_keys_set, key=lambda key: (key[0], key[1]))
    if not common_keys:
        return build_bioemu2_rmsf_status_payload(
            request_id=request_id,
            status="unavailable",
            reason="no_common_ca_atoms",
            n_conformers=len(conformers),
        )

    cid_to_idx = {conf.candidate_id: idx for idx, conf in enumerate(conformers)}
    preferred_ref_cid, mds_clusters, cluster_medoids = _extract_mds_cluster_info(
        mds_payload,
        set(cid_to_idx.keys()),
    )
    ref_idx = cid_to_idx[preferred_ref_cid] if preferred_ref_cid in cid_to_idx else 0
    ref_conf = conformers[ref_idx]

    coords_stack = np.asarray(
        [
            [[conf.atoms[key].x, conf.atoms[key].y, conf.atoms[key].z] for key in common_keys]
            for conf in conformers
        ],
        dtype=np.float64,
    )

    all_rmsf = compute_kabsch_rmsf(coords_stack, reference_index=ref_idx)

    residues: list[dict[str, Any]] = []
    for pos, key in enumerate(common_keys):
        atom = ref_conf.atoms[key]
        residues.append(
            {
                "chain_id": atom.chain_id,
                "auth_chain_id": atom.auth_chain_id,
                "seq_id": int(atom.seq_id),
                "auth_seq_id": int(atom.auth_seq_id),
                "res_name": atom.res_name,
                "rmsf_angstrom": _round_rmsf(float(all_rmsf[pos])),
            }
        )

    peak_idx = int(np.argmax(all_rmsf))
    peak_res = residues[peak_idx]
    summary = {
        "mean_rmsf_angstrom": _round_rmsf(float(np.mean(all_rmsf))),
        "median_rmsf_angstrom": _round_rmsf(float(np.median(all_rmsf))),
        "min_rmsf_angstrom": _round_rmsf(float(np.min(all_rmsf))),
        "max_rmsf_angstrom": _round_rmsf(float(np.max(all_rmsf))),
        "peak_chain_id": str(peak_res["chain_id"]),
        "peak_seq_id": int(peak_res["seq_id"]),
        "peak_res_name": str(peak_res["res_name"]),
    }

    # Group propagation rollouts by (x0_index, ordered_seed, sample_index)
    rollout_groups: dict[tuple[int, int, int], list[int]] = {}
    for idx, conf in enumerate(conformers):
        bc = conf.backend_coordinates
        if not isinstance(bc, Mapping):
            continue
        x0_index = bc.get("x0_index")
        ordered_seed = bc.get("ordered_seed")
        sample_index = bc.get("sample_index")
        if _is_nonneg_int(x0_index) and _is_nonneg_int(ordered_seed) and _is_nonneg_int(sample_index):
            rollout_groups.setdefault((int(x0_index), int(ordered_seed), int(sample_index)), []).append(idx)

    eligible_rollout_keys = sorted(key for key, idxs in rollout_groups.items() if len(idxs) >= 2)
    distinct_x0 = {key[0] for key in eligible_rollout_keys}
    include_x0_in_label = len(distinct_x0) > 1 or any(x0 != 0 for x0 in distinct_x0)

    rollouts: list[dict[str, Any]] = []
    for x0_index, ordered_seed, sample_index in eligible_rollout_keys:
        member_indices = list(rollout_groups[(x0_index, ordered_seed, sample_index)])
        member_indices.sort(
            key=lambda i: (
                int(conformers[i].backend_coordinates["step_index"])
                if _is_nonneg_int(conformers[i].backend_coordinates.get("step_index"))
                else 10**9,
                float(conformers[i].backend_coordinates["time_ns"])
                if isinstance(conformers[i].backend_coordinates.get("time_ns"), (int, float))
                and not isinstance(conformers[i].backend_coordinates.get("time_ns"), bool)
                and math.isfinite(float(conformers[i].backend_coordinates["time_ns"]))
                else float("inf"),
                conformers[i].order_index,
            )
        )
        sub_stack = coords_stack[member_indices]
        sub_rmsf = compute_kabsch_rmsf(sub_stack, reference_index=0)
        rollout_id = f"x{x0_index}_s{ordered_seed}_r{sample_index}"
        if include_x0_in_label:
            label = f"x0 {x0_index} · Rollout {sample_index + 1} · seed {ordered_seed}"
        else:
            label = f"Rollout {sample_index + 1} · seed {ordered_seed}"
        rollouts.append(
            {
                "rollout_id": rollout_id,
                "label": label,
                "n_conformers": len(member_indices),
                "rmsf_angstrom": [_round_rmsf(float(v)) for v in sub_rmsf],
            }
        )

    # Group MDS clusters (when status == 'available' and cluster has >= 2 conformers)
    clusters: list[dict[str, Any]] = []
    for cl_id in sorted(mds_clusters.keys(), key=_cluster_sort_key):
        member_cids = [cid for cid in mds_clusters[cl_id] if cid in cid_to_idx]
        member_cids.sort(key=lambda cid: conformers[cid_to_idx[cid]].order_index)
        if len(member_cids) < 2:
            continue
        member_indices = [cid_to_idx[cid] for cid in member_cids]
        cl_medoid = cluster_medoids.get(cl_id)
        local_ref_idx = member_cids.index(cl_medoid) if cl_medoid in member_cids else 0
        sub_stack = coords_stack[member_indices]
        sub_rmsf = compute_kabsch_rmsf(sub_stack, reference_index=local_ref_idx)
        clusters.append(
            {
                "cluster_id": cl_id,
                "label": f"Cluster {cl_id}",
                "n_conformers": len(member_indices),
                "rmsf_angstrom": [_round_rmsf(float(v)) for v in sub_rmsf],
            }
        )

    mobile_regions = detect_mobile_regions(residues)

    return {
        "schema_name": BIOEMU2_RMSF_SCHEMA_NAME,
        "schema_version": BIOEMU2_RMSF_SCHEMA_VERSION,
        "status": "available",
        "reason": None,
        "request_id": str(request_id),
        "atom_selection": BIOEMU2_RMSF_ATOM_SELECTION,
        "units": BIOEMU2_RMSF_UNITS,
        "alignment_method": BIOEMU2_RMSF_ALIGNMENT_METHOD,
        "reference_candidate_id": ref_conf.candidate_id,
        "n_conformers": len(conformers),
        "n_residues": len(residues),
        "summary": summary,
        "residues": residues,
        "rollouts": rollouts,
        "clusters": clusters,
        "mobile_regions": mobile_regions,
    }


def _load_mds_payload_from_dir(canonical_result_dir: Path) -> Mapping[str, Any] | None:
    mds_path = canonical_result_dir / BIOEMU2_MDS_ARTIFACT_FILENAME
    if not mds_path.exists() or mds_path.is_symlink() or not mds_path.is_file():
        return None
    try:
        data = json.loads(mds_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    return data if isinstance(data, Mapping) else None


def compute_bioemu2_rmsf_for_result_dir(
    canonical_result_dir: Path,
    *,
    request_id: str | None = None,
    mds_payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute BioEmu2 RMSF read-only from a persisted canonical result directory."""
    resolved_request_id = str(request_id or "")
    if not canonical_result_dir.exists() or canonical_result_dir.is_symlink() or not canonical_result_dir.is_dir():
        return build_bioemu2_rmsf_status_payload(
            request_id=resolved_request_id,
            status="unavailable",
            reason="result_directory_unavailable",
        )

    ensemble_path = canonical_result_dir / "cm_ensemble_v1.json"
    if not ensemble_path.exists() or ensemble_path.is_symlink() or not ensemble_path.is_file():
        return build_bioemu2_rmsf_status_payload(
            request_id=resolved_request_id,
            status="unavailable",
            reason="ensemble_manifest_unavailable",
        )
    try:
        ensemble = json.loads(ensemble_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return build_bioemu2_rmsf_status_payload(
            request_id=resolved_request_id,
            status="unavailable",
            reason="ensemble_manifest_invalid",
        )
    if (
        not isinstance(ensemble, Mapping)
        or ensemble.get("schema_name") != "cm_ensemble"
        or ensemble.get("schema_version") != 1
    ):
        return build_bioemu2_rmsf_status_payload(
            request_id=resolved_request_id,
            status="unavailable",
            reason="ensemble_manifest_invalid",
        )
    if not resolved_request_id:
        resolved_request_id = str(ensemble.get("request_id") or "")
    if ensemble.get("backend") != BIOEMU2_BACKEND:
        return build_bioemu2_rmsf_status_payload(
            request_id=resolved_request_id,
            status="unavailable",
            reason="not_bioemu2_backend",
        )

    raw_candidates = ensemble.get("candidates")
    if not isinstance(raw_candidates, list):
        return build_bioemu2_rmsf_status_payload(
            request_id=resolved_request_id,
            status="unavailable",
            reason="ensemble_candidates_invalid",
        )

    if len(raw_candidates) < 2:
        return build_bioemu2_rmsf_status_payload(
            request_id=resolved_request_id,
            status="insufficient_conformers",
            reason="requires_at_least_2_conformers",
            n_conformers=len(raw_candidates),
        )

    conformers: list[ParsedConformer] = []
    missing_count = 0
    seen_cids: set[str] = set()
    for idx, entry in enumerate(raw_candidates):
        if not isinstance(entry, Mapping):
            missing_count += 1
            continue
        cid = str(entry.get("candidate_id") or "").strip()
        rel_path = entry.get("authoritative_structure_path")
        if not cid or cid in seen_cids or not isinstance(rel_path, str):
            missing_count += 1
            continue
        resolved_file = _resolve_contained_regular_file(canonical_result_dir, rel_path)
        if resolved_file is None:
            missing_count += 1
            continue
        try:
            atoms = parse_mmcif_ca_atoms(resolved_file)
        except OSError:
            missing_count += 1
            continue
        seen_cids.add(cid)
        raw_bc = entry.get("backend_coordinates")
        bc = dict(raw_bc) if isinstance(raw_bc, Mapping) else {}
        conformers.append(
            ParsedConformer(
                candidate_id=cid,
                atoms=atoms,
                backend_coordinates=bc,
                order_index=idx,
            )
        )

    if len(conformers) < 2:
        if missing_count > 0:
            return build_bioemu2_rmsf_status_payload(
                request_id=resolved_request_id,
                status="unavailable",
                reason="conformer_structures_missing",
                n_conformers=len(conformers),
            )
        return build_bioemu2_rmsf_status_payload(
            request_id=resolved_request_id,
            status="insufficient_conformers",
            reason="requires_at_least_2_conformers",
            n_conformers=len(conformers),
        )

    effective_mds = _load_mds_payload_from_dir(canonical_result_dir)
    if effective_mds is None and isinstance(mds_payload, Mapping):
        effective_mds = mds_payload

    return compute_bioemu2_rmsf_from_conformers(
        request_id=resolved_request_id,
        conformers=conformers,
        mds_payload=effective_mds,
    )


def _is_valid_cached_rmsf_payload(payload: Any, *, expected_request_id: str | None) -> bool:
    if not isinstance(payload, dict):
        return False
    if not _REQUIRED_PAYLOAD_KEYS.issubset(payload.keys()):
        return False
    if payload.get("schema_name") != BIOEMU2_RMSF_SCHEMA_NAME or payload.get("schema_version") != BIOEMU2_RMSF_SCHEMA_VERSION:
        return False
    status = payload.get("status")
    if status not in _VALID_STATUSES:
        return False
    if expected_request_id and str(payload.get("request_id") or "") != expected_request_id:
        return False
    if not _is_nonneg_int(payload.get("n_conformers")) or not _is_nonneg_int(payload.get("n_residues")):
        return False
    if not isinstance(payload.get("residues"), list) or not isinstance(payload.get("rollouts"), list):
        return False
    if not isinstance(payload.get("clusters"), list) or not isinstance(payload.get("mobile_regions"), list):
        return False
    if status == "available":
        if not isinstance(payload.get("summary"), dict):
            return False
        if payload["n_conformers"] < 2 or payload["n_residues"] < 1 or len(payload["residues"]) != payload["n_residues"]:
            return False
    return True


def _write_rmsf_cache_atomic(cache_path: Path, payload: Mapping[str, Any]) -> bool:
    """Atomically write cached RMSF JSON via temp file + os.replace; return True on success."""
    cache_dir = cache_path.parent
    if cache_dir.is_symlink() or cache_path.is_symlink():
        return False
    tmp_name: str | None = None
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        if cache_dir.is_symlink() or not cache_dir.is_dir():
            return False
        serialized = json.dumps(payload, indent=2, sort_keys=False) + "\n"
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=cache_dir,
            prefix=".bioemu2_rmsf_",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_name = handle.name
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, cache_path)
        tmp_name = None
        return True
    except OSError:
        return False
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def get_or_compute_bioemu2_rmsf(
    canonical_result_dir: Path,
    *,
    request_id: str | None = None,
    recompute: bool = False,
    mds_payload: Mapping[str, Any] | None = None,
    write_cache: bool = True,
) -> dict[str, Any]:
    """Return cached BioEmu2 RMSF JSON or recompute and atomically persist to native/bioemu2_rmsf_v1.json."""
    cache_path = canonical_result_dir / "native" / BIOEMU2_RMSF_FILENAME
    if not recompute and cache_path.exists() and not cache_path.is_symlink() and cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            cached = None
        if _is_valid_cached_rmsf_payload(cached, expected_request_id=request_id):
            return cached

    payload = compute_bioemu2_rmsf_for_result_dir(
        canonical_result_dir,
        request_id=request_id,
        mds_payload=mds_payload,
    )
    if write_cache and payload.get("status") in {"available", "insufficient_conformers"}:
        _write_rmsf_cache_atomic(cache_path, payload)
    return payload


def serialize_bioemu2_rmsf_csv(payload: Mapping[str, Any]) -> str:
    """Serialize a BioEmu2 RMSF payload into RFC-4180 CSV with Contract 1 columns."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(BIOEMU2_RMSF_CSV_COLUMNS)
    if payload.get("status") != "available":
        return buf.getvalue()

    residues = payload.get("residues") or []
    n_all = int(payload.get("n_conformers") or 0)
    for res in residues:
        writer.writerow(
            (
                "all",
                "all",
                res["chain_id"],
                res["seq_id"],
                res["res_name"],
                f"{float(res['rmsf_angstrom']):.6f}",
                n_all,
            )
        )

    for rollout in payload.get("rollouts") or []:
        rid = str(rollout["rollout_id"])
        n_conf = int(rollout["n_conformers"])
        values = rollout.get("rmsf_angstrom") or []
        for res, val in zip(residues, values):
            writer.writerow(
                (
                    "rollout",
                    rid,
                    res["chain_id"],
                    res["seq_id"],
                    res["res_name"],
                    f"{float(val):.6f}",
                    n_conf,
                )
            )

    for cluster in payload.get("clusters") or []:
        cid = str(cluster["cluster_id"])
        n_conf = int(cluster["n_conformers"])
        values = cluster.get("rmsf_angstrom") or []
        for res, val in zip(residues, values):
            writer.writerow(
                (
                    "cluster",
                    cid,
                    res["chain_id"],
                    res["seq_id"],
                    res["res_name"],
                    f"{float(val):.6f}",
                    n_conf,
                )
            )

    return buf.getvalue()
