from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

import numpy as np

from services.aligned_error_utils import AlignedErrorArtifact, ResidueRecord, validate_numeric_chain_projection


def _ptm_func(values: np.ndarray, d0: float) -> np.ndarray:
    return 1.0 / (1.0 + np.square(values / d0))


def calc_d0(length: int | float, pair_type: str) -> float:
    length_value = max(float(length), 0.0)
    min_value = 2.0 if pair_type == "nucleic_acid" else 1.0
    if length_value > 27.0:
        d0 = 1.24 * math.pow(length_value - 15.0, 1.0 / 3.0) - 1.8
    else:
        d0 = 1.0
    return max(min_value, d0)


def calc_d0_array(lengths: np.ndarray, pair_type: str) -> np.ndarray:
    length_values = np.maximum(np.asarray(lengths, dtype=float), 26.0)
    min_value = 2.0 if pair_type == "nucleic_acid" else 1.0
    return np.maximum(min_value, 1.24 * np.power(length_values - 15.0, 1.0 / 3.0) - 1.8)


def _ordered_unique(values: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return ordered


@dataclass(frozen=True)
class DirectedPairSummary:
    chain_1: str
    chain_2: str
    pair_type: str
    iptm_d0chn_asym: float
    ipsae_d0chn_asym: float
    ipsae_d0dom_asym: float
    ipsae_d0res_asym: float
    n0chn: int
    n0dom: int
    n0res: int
    d0chn: float
    d0dom: float
    d0res: float
    best_iptm_residue: ResidueRecord | None
    best_ipsae_d0chn_residue: ResidueRecord | None
    best_ipsae_d0dom_residue: ResidueRecord | None
    best_ipsae_d0res_residue: ResidueRecord | None
    interface_residue_count_chain_1: int
    interface_residue_count_chain_2: int
    interface_dist_residue_count_chain_1: int
    interface_dist_residue_count_chain_2: int
    valid_pair_count: int
    dist_valid_pair_count: int


@dataclass(frozen=True)
class IpsaePairSummary:
    chain_1: str
    chain_2: str
    pair_type: str
    iptm_d0chn_asym: float
    iptm_d0chn_max: float
    ipsae_d0chn_asym: float
    ipsae_d0chn_max: float
    ipsae_d0dom_asym: float
    ipsae_d0dom_max: float
    ipsae_d0res_asym: float
    ipsae_d0res_max: float
    n0chn: int
    n0dom: int
    n0dom_max: int
    n0res: int
    n0res_max: int
    d0chn: float
    d0dom: float
    d0dom_max: float
    d0res: float
    d0res_max: float
    residue_label_iptm_asym: str | None
    residue_label_ipsae_d0chn_asym: str | None
    residue_label_ipsae_d0dom_asym: str | None
    residue_label_ipsae_d0res_asym: str | None
    residue_label_ipsae_d0res_max: str | None
    interface_residue_count_chain_1: int
    interface_residue_count_chain_2: int
    interface_dist_residue_count_chain_1: int
    interface_dist_residue_count_chain_2: int
    valid_pair_count: int
    dist_valid_pair_count: int


def _residue_label(residue: ResidueRecord | None, contract_revision: int | None = None) -> str | None:
    if residue is None:
        return None
    insertion_code = residue.insertion_code if contract_revision == 1 else ""
    return f"{residue.residue_name:>3} {residue.chain_id:>2} {residue.residue_number:>4}{insertion_code}"


def _round(value: Any, digits: int = 6) -> float | None:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric):
        return None
    return round(numeric, digits)


_DIST_PAIR_CHUNK_SIZE = 500_000


@dataclass(frozen=True)
class _PreparedIpsaeContext:
    residues: list[ResidueRecord]
    strict_identity: bool
    pae_matrix: np.ndarray
    coords: np.ndarray
    residue_numbers: np.ndarray
    chain_indices: dict[str, np.ndarray]
    chain_slices: dict[str, slice | None]
    chain_types: dict[str, str]
    unique_chains: list[str]


def _prepare_ipsae_context(artifact: AlignedErrorArtifact) -> _PreparedIpsaeContext:
    residues = artifact.residues
    strict_identity = artifact.contract_revision == 1
    if strict_identity:
        validate_numeric_chain_projection(residues)
    pae_matrix = np.asarray(artifact.matrix, dtype=float)
    if artifact.row_positions is not None and artifact.column_positions is not None:
        row_pos = np.asarray(artifact.row_positions, dtype=np.intp)
        col_pos = np.asarray(artifact.column_positions, dtype=np.intp)
        expected_order = np.arange(pae_matrix.shape[0], dtype=np.intp)
        if not (np.array_equal(row_pos, expected_order) and np.array_equal(col_pos, expected_order)):
            # Compute in structure order without modifying the native provider matrix.
            pae_matrix = pae_matrix[np.ix_(np.argsort(row_pos), np.argsort(col_pos))]

    coords = np.asarray([residue.cb_coord for residue in residues], dtype=float)
    residue_numbers = np.asarray([residue.residue_number for residue in residues], dtype=np.int64)
    chain_buckets: dict[str, list[int]] = {}
    chain_types: dict[str, str] = {}
    for idx, residue in enumerate(residues):
        chain_id = residue.chain_id
        bucket = chain_buckets.get(chain_id)
        if bucket is None:
            chain_buckets[chain_id] = [idx]
        else:
            bucket.append(idx)
        chain_types[chain_id] = residue.chain_type

    unique_chains = list(chain_buckets.keys())
    chain_indices: dict[str, np.ndarray] = {}
    chain_slices: dict[str, slice | None] = {}
    for chain_id, bucket in chain_buckets.items():
        idx_arr = np.asarray(bucket, dtype=np.intp)
        chain_indices[chain_id] = idx_arr
        if idx_arr.size and int(idx_arr[-1] - idx_arr[0] + 1) == idx_arr.size:
            chain_slices[chain_id] = slice(int(idx_arr[0]), int(idx_arr[-1]) + 1)
        else:
            chain_slices[chain_id] = None

    return _PreparedIpsaeContext(
        residues=residues,
        strict_identity=strict_identity,
        pae_matrix=pae_matrix,
        coords=coords,
        residue_numbers=residue_numbers,
        chain_indices=chain_indices,
        chain_slices=chain_slices,
        chain_types=chain_types,
        unique_chains=unique_chains,
    )


def _directed_pair_summary(
    artifact: AlignedErrorArtifact,
    *,
    chain_1: str,
    chain_2: str,
    pae_cutoff: float,
    dist_cutoff: float,
    _context: _PreparedIpsaeContext | None = None,
) -> DirectedPairSummary:
    ctx = _context if _context is not None else _prepare_ipsae_context(artifact)
    residues = ctx.residues
    strict_identity = ctx.strict_identity

    c1_idx = ctx.chain_indices.get(chain_1)
    if c1_idx is None or not c1_idx.size:
        raise ValueError(f"No residues found for chain {chain_1}")
    c2_idx = ctx.chain_indices.get(chain_2)
    if c2_idx is None:
        c2_idx = np.empty(0, dtype=np.intp)

    n1 = int(c1_idx.size)
    n2 = int(c2_idx.size)
    pair_type = (
        "nucleic_acid"
        if ctx.chain_types.get(chain_1) == "nucleic_acid" or ctx.chain_types.get(chain_2) == "nucleic_acid"
        else "protein"
    )

    n0chn = n1 + n2
    d0chn = calc_d0(n0chn, pair_type)

    c1_slice = ctx.chain_slices.get(chain_1)
    c2_slice = ctx.chain_slices.get(chain_2)
    if n2 == 0:
        sub_pae = np.empty((n1, 0), dtype=float)
    elif c1_slice is not None and c2_slice is not None:
        sub_pae = ctx.pae_matrix[c1_slice, c2_slice]
    else:
        sub_pae = ctx.pae_matrix[np.ix_(c1_idx, c2_idx)]

    sub_valid = sub_pae < pae_cutoff
    n0res_byres = sub_valid.sum(axis=1)
    valid_pair_count = int(n0res_byres.sum())

    if n2 > 0:
        sub_ptm_d0chn = _ptm_func(sub_pae, d0chn)
        iptm_d0chn_byres = sub_ptm_d0chn.mean(axis=1)
    else:
        sub_ptm_d0chn = None
        iptm_d0chn_byres = np.zeros(n1, dtype=float)

    ipsae_d0chn_byres = np.zeros(n1, dtype=float)
    ipsae_d0dom_byres = np.zeros(n1, dtype=float)
    ipsae_d0res_byres = np.zeros(n1, dtype=float)

    d0res_byres = calc_d0_array(n0res_byres, pair_type)

    if valid_pair_count > 0:
        has_valid_1 = n0res_byres > 0
        has_valid_2 = sub_valid.any(axis=0)
        active_counts = n0res_byres[has_valid_1]
        active_valid = sub_valid[has_valid_1]
        ipsae_d0chn_byres[has_valid_1] = (
            np.where(active_valid, sub_ptm_d0chn[has_valid_1], 0.0).sum(axis=1) / active_counts
        )

        if strict_identity:
            interface_residue_count_chain_1 = int(has_valid_1.sum())
            interface_residue_count_chain_2 = int(has_valid_2.sum())
        else:
            c1_resnums = ctx.residue_numbers[c1_idx]
            c2_resnums = ctx.residue_numbers[c2_idx]
            interface_residue_count_chain_1 = int(np.unique(c1_resnums[has_valid_1]).size)
            interface_residue_count_chain_2 = int(np.unique(c2_resnums[has_valid_2]).size)

        c1_coords = ctx.coords[c1_slice] if c1_slice is not None else ctx.coords[c1_idx]
        c2_coords = ctx.coords[c2_slice] if c2_slice is not None else ctx.coords[c2_idx]
        valid_rows, valid_cols = np.nonzero(sub_valid)
        if valid_rows.size <= _DIST_PAIR_CHUNK_SIZE:
            diff = c1_coords[valid_rows] - c2_coords[valid_cols]
            dist_mask = np.sqrt(np.square(diff).sum(axis=1)) < dist_cutoff
            dist_rows = valid_rows[dist_mask]
            dist_cols = valid_cols[dist_mask]
        else:
            dist_row_chunks: list[np.ndarray] = []
            dist_col_chunks: list[np.ndarray] = []
            for start in range(0, valid_rows.size, _DIST_PAIR_CHUNK_SIZE):
                stop = start + _DIST_PAIR_CHUNK_SIZE
                r_chunk = valid_rows[start:stop]
                c_chunk = valid_cols[start:stop]
                diff = c1_coords[r_chunk] - c2_coords[c_chunk]
                mask = np.sqrt(np.square(diff).sum(axis=1)) < dist_cutoff
                if np.any(mask):
                    dist_row_chunks.append(r_chunk[mask])
                    dist_col_chunks.append(c_chunk[mask])
            if dist_row_chunks:
                dist_rows = np.concatenate(dist_row_chunks)
                dist_cols = np.concatenate(dist_col_chunks)
            else:
                dist_rows = np.empty(0, dtype=np.intp)
                dist_cols = np.empty(0, dtype=np.intp)

        dist_valid_pair_count = int(dist_rows.size)
        if dist_valid_pair_count > 0:
            if strict_identity:
                interface_dist_residue_count_chain_1 = int(np.unique(dist_rows).size)
                interface_dist_residue_count_chain_2 = int(np.unique(dist_cols).size)
            else:
                interface_dist_residue_count_chain_1 = int(np.unique(c1_resnums[dist_rows]).size)
                interface_dist_residue_count_chain_2 = int(np.unique(c2_resnums[dist_cols]).size)
        else:
            interface_dist_residue_count_chain_1 = 0
            interface_dist_residue_count_chain_2 = 0

        n0dom = interface_residue_count_chain_1 + interface_residue_count_chain_2
        d0dom = calc_d0(n0dom, pair_type)
        active_pae = sub_pae[has_valid_1]
        active_ptm_d0dom = _ptm_func(active_pae, d0dom)
        ipsae_d0dom_byres[has_valid_1] = (
            np.where(active_valid, active_ptm_d0dom, 0.0).sum(axis=1) / active_counts
        )
        active_ptm_d0res = _ptm_func(active_pae, d0res_byres[has_valid_1, np.newaxis])
        ipsae_d0res_byres[has_valid_1] = (
            np.where(active_valid, active_ptm_d0res, 0.0).sum(axis=1) / active_counts
        )
    else:
        interface_residue_count_chain_1 = 0
        interface_residue_count_chain_2 = 0
        interface_dist_residue_count_chain_1 = 0
        interface_dist_residue_count_chain_2 = 0
        dist_valid_pair_count = 0
        n0dom = 0
        d0dom = calc_d0(0, pair_type)

    best_iptm_local = int(np.argmax(iptm_d0chn_byres))
    best_d0chn_local = int(np.argmax(ipsae_d0chn_byres))
    best_d0dom_local = int(np.argmax(ipsae_d0dom_byres))
    best_d0res_local = int(np.argmax(ipsae_d0res_byres))

    best_iptm_idx = int(c1_idx[best_iptm_local])
    best_d0chn_idx = int(c1_idx[best_d0chn_local])
    best_d0dom_idx = int(c1_idx[best_d0dom_local])
    best_d0res_idx = int(c1_idx[best_d0res_local])

    return DirectedPairSummary(
        chain_1=chain_1,
        chain_2=chain_2,
        pair_type=pair_type,
        iptm_d0chn_asym=float(iptm_d0chn_byres[best_iptm_local]),
        ipsae_d0chn_asym=float(ipsae_d0chn_byres[best_d0chn_local]),
        ipsae_d0dom_asym=float(ipsae_d0dom_byres[best_d0dom_local]),
        ipsae_d0res_asym=float(ipsae_d0res_byres[best_d0res_local]),
        n0chn=int(n0chn),
        n0dom=int(n0dom),
        n0res=int(n0res_byres[best_d0res_local]),
        d0chn=float(d0chn),
        d0dom=float(d0dom),
        d0res=float(d0res_byres[best_d0res_local]),
        best_iptm_residue=residues[best_iptm_idx],
        best_ipsae_d0chn_residue=residues[best_d0chn_idx],
        best_ipsae_d0dom_residue=residues[best_d0dom_idx],
        best_ipsae_d0res_residue=residues[best_d0res_idx],
        interface_residue_count_chain_1=interface_residue_count_chain_1,
        interface_residue_count_chain_2=interface_residue_count_chain_2,
        interface_dist_residue_count_chain_1=interface_dist_residue_count_chain_1,
        interface_dist_residue_count_chain_2=interface_dist_residue_count_chain_2,
        valid_pair_count=valid_pair_count,
        dist_valid_pair_count=dist_valid_pair_count,
    )


def _pair_summaries(
    artifact: AlignedErrorArtifact,
    *,
    pae_cutoff: float,
    dist_cutoff: float,
) -> list[IpsaePairSummary]:
    ctx = _prepare_ipsae_context(artifact)
    unique_chains = ctx.unique_chains
    directed: dict[tuple[str, str], DirectedPairSummary] = {}
    for chain_1 in unique_chains:
        for chain_2 in unique_chains:
            if chain_1 == chain_2:
                continue
            directed[(chain_1, chain_2)] = _directed_pair_summary(
                artifact,
                chain_1=chain_1,
                chain_2=chain_2,
                pae_cutoff=pae_cutoff,
                dist_cutoff=dist_cutoff,
                _context=ctx,
            )

    pair_summaries: list[IpsaePairSummary] = []
    for chain_1 in unique_chains:
        for chain_2 in unique_chains:
            if chain_1 == chain_2:
                continue
            forward = directed[(chain_1, chain_2)]
            reverse = directed[(chain_2, chain_1)]
            max_d0res_source = forward if forward.ipsae_d0res_asym >= reverse.ipsae_d0res_asym else reverse
            max_d0dom_source = forward if forward.ipsae_d0dom_asym >= reverse.ipsae_d0dom_asym else reverse
            pair_summaries.append(
                IpsaePairSummary(
                    chain_1=chain_1,
                    chain_2=chain_2,
                    pair_type=forward.pair_type,
                    iptm_d0chn_asym=forward.iptm_d0chn_asym,
                    iptm_d0chn_max=max(forward.iptm_d0chn_asym, reverse.iptm_d0chn_asym),
                    ipsae_d0chn_asym=forward.ipsae_d0chn_asym,
                    ipsae_d0chn_max=max(forward.ipsae_d0chn_asym, reverse.ipsae_d0chn_asym),
                    ipsae_d0dom_asym=forward.ipsae_d0dom_asym,
                    ipsae_d0dom_max=max(forward.ipsae_d0dom_asym, reverse.ipsae_d0dom_asym),
                    ipsae_d0res_asym=forward.ipsae_d0res_asym,
                    ipsae_d0res_max=max(forward.ipsae_d0res_asym, reverse.ipsae_d0res_asym),
                    n0chn=forward.n0chn,
                    n0dom=forward.n0dom,
                    n0dom_max=max_d0dom_source.n0dom,
                    n0res=forward.n0res,
                    n0res_max=max_d0res_source.n0res,
                    d0chn=forward.d0chn,
                    d0dom=forward.d0dom,
                    d0dom_max=max_d0dom_source.d0dom,
                    d0res=forward.d0res,
                    d0res_max=max_d0res_source.d0res,
                    residue_label_iptm_asym=_residue_label(forward.best_iptm_residue, artifact.contract_revision),
                    residue_label_ipsae_d0chn_asym=_residue_label(forward.best_ipsae_d0chn_residue, artifact.contract_revision),
                    residue_label_ipsae_d0dom_asym=_residue_label(forward.best_ipsae_d0dom_residue, artifact.contract_revision),
                    residue_label_ipsae_d0res_asym=_residue_label(forward.best_ipsae_d0res_residue, artifact.contract_revision),
                    residue_label_ipsae_d0res_max=_residue_label(max_d0res_source.best_ipsae_d0res_residue, artifact.contract_revision),
                    interface_residue_count_chain_1=forward.interface_residue_count_chain_1,
                    interface_residue_count_chain_2=forward.interface_residue_count_chain_2,
                    interface_dist_residue_count_chain_1=forward.interface_dist_residue_count_chain_1,
                    interface_dist_residue_count_chain_2=forward.interface_dist_residue_count_chain_2,
                    valid_pair_count=forward.valid_pair_count,
                    dist_valid_pair_count=forward.dist_valid_pair_count,
                )
            )
    return pair_summaries


def _select_best_pair(
    pair_summaries: list[IpsaePairSummary],
    *,
    preferred_chain_1: set[str] | None,
    preferred_chain_2: set[str] | None,
    score_field: str,
) -> IpsaePairSummary | None:
    candidates = pair_summaries
    if preferred_chain_1 and preferred_chain_2:
        narrowed = [
            pair
            for pair in pair_summaries
            if pair.chain_1 in preferred_chain_1 and pair.chain_2 in preferred_chain_2
        ]
        if narrowed:
            candidates = narrowed
    if not candidates:
        return None
    return max(candidates, key=lambda pair: float(getattr(pair, score_field)))


def compute_ipsae_interface(
    artifact: AlignedErrorArtifact,
    *,
    pae_cutoff: float = 10.0,
    dist_cutoff: float = 10.0,
    binder_chains: list[str] | None = None,
    target_chains: list[str] | None = None,
) -> dict[str, Any]:
    pair_summaries = _pair_summaries(artifact, pae_cutoff=pae_cutoff, dist_cutoff=dist_cutoff)
    binder_set = {chain.strip() for chain in (binder_chains or []) if str(chain).strip()}
    target_set = {chain.strip() for chain in (target_chains or []) if str(chain).strip()}

    binder_to_target = _select_best_pair(
        pair_summaries,
        preferred_chain_1=binder_set or None,
        preferred_chain_2=target_set or None,
        score_field="ipsae_d0res_asym",
    )
    target_to_binder = _select_best_pair(
        pair_summaries,
        preferred_chain_1=target_set or None,
        preferred_chain_2=binder_set or None,
        score_field="ipsae_d0res_asym",
    )
    global_best = _select_best_pair(
        pair_summaries,
        preferred_chain_1=None,
        preferred_chain_2=None,
        score_field="ipsae_d0res_max",
    )

    selected = binder_to_target or global_best
    if binder_to_target and target_to_binder:
        selected = binder_to_target if binder_to_target.ipsae_d0res_asym >= target_to_binder.ipsae_d0res_asym else target_to_binder

    result_pairs = []
    for pair in pair_summaries:
        result_pairs.append(
            {
                "chain_1": pair.chain_1,
                "chain_2": pair.chain_2,
                "pair_type": pair.pair_type,
                "iptm_d0chn_asym": _round(pair.iptm_d0chn_asym),
                "iptm_d0chn_max": _round(pair.iptm_d0chn_max),
                "ipsae_d0chn_asym": _round(pair.ipsae_d0chn_asym),
                "ipsae_d0chn_max": _round(pair.ipsae_d0chn_max),
                "ipsae_d0dom_asym": _round(pair.ipsae_d0dom_asym),
                "ipsae_d0dom_max": _round(pair.ipsae_d0dom_max),
                "ipsae_d0res_asym": _round(pair.ipsae_d0res_asym),
                "ipsae_d0res_max": _round(pair.ipsae_d0res_max),
                "n0chn": int(pair.n0chn),
                "n0dom": int(pair.n0dom),
                "n0dom_max": int(pair.n0dom_max),
                "n0res": int(pair.n0res),
                "n0res_max": int(pair.n0res_max),
                "d0chn": _round(pair.d0chn, 3),
                "d0dom": _round(pair.d0dom, 3),
                "d0dom_max": _round(pair.d0dom_max, 3),
                "d0res": _round(pair.d0res, 3),
                "d0res_max": _round(pair.d0res_max, 3),
                "residue_label_iptm_asym": pair.residue_label_iptm_asym,
                "residue_label_ipsae_d0chn_asym": pair.residue_label_ipsae_d0chn_asym,
                "residue_label_ipsae_d0dom_asym": pair.residue_label_ipsae_d0dom_asym,
                "residue_label_ipsae_d0res_asym": pair.residue_label_ipsae_d0res_asym,
                "residue_label_ipsae_d0res_max": pair.residue_label_ipsae_d0res_max,
                "interface_residue_count_chain_1": int(pair.interface_residue_count_chain_1),
                "interface_residue_count_chain_2": int(pair.interface_residue_count_chain_2),
                "interface_dist_residue_count_chain_1": int(pair.interface_dist_residue_count_chain_1),
                "interface_dist_residue_count_chain_2": int(pair.interface_dist_residue_count_chain_2),
                "valid_pair_count": int(pair.valid_pair_count),
                "dist_valid_pair_count": int(pair.dist_valid_pair_count),
            }
        )

    return {
        "ipsae": _round(selected.ipsae_d0res_asym if selected else None),
        "ipsae_binder_to_target": _round(binder_to_target.ipsae_d0res_asym if binder_to_target else None),
        "ipsae_target_to_binder": _round(target_to_binder.ipsae_d0res_asym if target_to_binder else None),
        "ipsae_global_max": _round(global_best.ipsae_d0res_max if global_best else None),
        "ipsae_d0chn": _round(selected.ipsae_d0chn_asym if selected else None),
        "ipsae_d0dom": _round(selected.ipsae_d0dom_asym if selected else None),
        "ipsae_chain_pair": f"{selected.chain_1}->{selected.chain_2}" if selected else None,
        "ipsae_pair_type": selected.pair_type if selected else None,
        "ipsae_n0res": int(selected.n0res) if selected else None,
        "ipsae_n0chn": int(selected.n0chn) if selected else None,
        "ipsae_n0dom": int(selected.n0dom) if selected else None,
        "ipsae_selected_d0res": _round(selected.d0res, 3) if selected else None,
        "ipsae_selected_d0chn": _round(selected.d0chn, 3) if selected else None,
        "ipsae_selected_d0dom": _round(selected.d0dom, 3) if selected else None,
        "ipsae_selected_residue": selected.residue_label_ipsae_d0res_asym if selected else None,
        "pae_cutoff": _round(pae_cutoff, 3),
        "dist_cutoff": _round(dist_cutoff, 3),
        "pair_scores": result_pairs,
    }
