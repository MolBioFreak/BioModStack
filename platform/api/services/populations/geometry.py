"""Exact coordinate geometry observables for BMS unified populations (R2.22 / C2.22).

BMS owns canonical coordinate mapping, atom identity, PBC/box enforcement, and
per-observation geometric measurement. Statistical occupancy reductions belong
exclusively to Stats Toolkit.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

import gemmi
import numpy as np

GEOMETRY_MAPPING_REVISION = "bms.populations.geometry.v1"

VALID_GEOMETRY_METRICS = frozenset({
    "distance",
    "angle",
    "dihedral",
    "torsion",
    "rmsd",
    "reference_rmsd",
    "contact_count",
    "contact_fraction",
    "contact_event",
})

VALID_PBC_POLICIES = frozenset({
    "none",
    "ignore",
    "minimum_image",
    "unwrap",
    "auto",
})

VALID_FIT_MODES = frozenset({"kabsch", "none"})
VALID_WRAP_INTERVALS = frozenset({"(-180,180]", "[0,360)"})
VALID_ALIGNMENT_MODES = frozenset({"explicit", "residue_number", "sequence_global"})

_LENGTH_UNITS_TO_ANGSTROM: dict[str, float] = {
    "angstrom": 1.0,
    "angstroms": 1.0,
    "a": 1.0,
    "\u00e5": 1.0,
    "nm": 10.0,
    "nanometer": 10.0,
    "nanometers": 10.0,
}

_ANGLE_UNITS_TO_DEG: dict[str, float] = {
    "deg": 1.0,
    "degree": 1.0,
    "degrees": 1.0,
    "rad": 180.0 / math.pi,
    "radian": 180.0 / math.pi,
    "radians": 180.0 / math.pi,
}

_BACKBONE_ATOMS = frozenset({"N", "CA", "C", "O"})
_TRICLINIC_SHIFTS = np.array(
    [[i, j, k] for i in (-1, 0, 1) for j in (-1, 0, 1) for k in (-1, 0, 1)],
    dtype=np.float64,
)


class GeometryError(ValueError):
    """Invalid geometry specification or malformed coordinate source."""


class MissingPeriodicBoxError(GeometryError):
    """Raised when PBC minimum-image/unwrap is required without a valid box."""


def canonical_unit(unit: str | None) -> str | None:
    if unit is None:
        return None
    raw = str(unit).strip()
    if not raw:
        return None
    low = raw.lower()
    if low in {"angstrom", "angstroms", "a", "\u00e5"}:
        return "angstrom"
    if low in {"nm", "nanometer", "nanometers"}:
        return "nm"
    if low in {"deg", "degree", "degrees"}:
        return "deg"
    if low in {"rad", "radian", "radians"}:
        return "rad"
    return raw


def convert_unit(value: float, from_unit: str | None, to_unit: str | None) -> float:
    """Convert a finite scalar between compatible length or angle units."""
    if not math.isfinite(float(value)):
        raise GeometryError("Cannot convert non-finite value")
    src = canonical_unit(from_unit)
    dst = canonical_unit(to_unit)
    if src is None or dst is None or src == dst:
        return float(value)
    src_low = src.lower()
    dst_low = dst.lower()
    if src_low in _LENGTH_UNITS_TO_ANGSTROM and dst_low in _LENGTH_UNITS_TO_ANGSTROM:
        in_ang = float(value) * _LENGTH_UNITS_TO_ANGSTROM[src_low]
        return in_ang / _LENGTH_UNITS_TO_ANGSTROM[dst_low]
    if src_low in _ANGLE_UNITS_TO_DEG and dst_low in _ANGLE_UNITS_TO_DEG:
        in_deg = float(value) * _ANGLE_UNITS_TO_DEG[src_low]
        return in_deg / _ANGLE_UNITS_TO_DEG[dst_low]
    raise GeometryError(f"Incompatible unit conversion from {from_unit!r} to {to_unit!r}")


def wrap_periodic_angle(angle_deg: float, wrap_interval: str = "(-180,180]") -> float:
    """Wrap a signed periodic torsion angle (degrees) into the declared interval."""
    if wrap_interval not in VALID_WRAP_INTERVALS:
        raise GeometryError(f"Unsupported wrap_interval: {wrap_interval!r}")
    val = float(angle_deg)
    if not math.isfinite(val):
        raise GeometryError("Angle must be finite")
    if wrap_interval == "(-180,180]":
        wrapped = ((val + 180.0) % 360.0) - 180.0
        if wrapped <= -180.0 + 1e-12:
            wrapped = 180.0
        if abs(wrapped) <= 1e-15:
            wrapped = 0.0
        return float(wrapped)
    wrapped = val % 360.0
    if wrapped >= 360.0 - 1e-12 or abs(wrapped) <= 1e-15:
        wrapped = 0.0
    return float(wrapped)


def normalize_box_matrix(box: Any) -> np.ndarray | None:
    """Normalize orthorhombic or triclinic box representation into (3, 3) row vectors."""
    if box is None:
        return None
    if isinstance(box, Mapping):
        if "vectors" in box and box["vectors"] is not None:
            return normalize_box_matrix(box["vectors"])
        if "lengths" in box and box["lengths"] is not None:
            return normalize_box_matrix(box["lengths"])
        if all(k in box for k in ("a", "b", "c")):
            a = float(box["a"])
            b = float(box["b"])
            c = float(box["c"])
            alpha = float(box.get("alpha", 90.0))
            beta = float(box.get("beta", 90.0))
            gamma = float(box.get("gamma", 90.0))
            if not all(math.isfinite(x) for x in (a, b, c, alpha, beta, gamma)) or min(a, b, c) <= 0.0:
                return None
            cell = gemmi.UnitCell(a, b, c, alpha, beta, gamma)
            mat = np.asarray(cell.orth.mat.tolist(), dtype=np.float64).T
            if not np.all(np.isfinite(mat)) or abs(float(np.linalg.det(mat))) <= 1e-12:
                return None
            return mat
        return None
    arr = np.asarray(box, dtype=np.float64)
    if arr.shape == (3,):
        if not np.all(np.isfinite(arr)) or np.any(arr <= 0.0):
            return None
        return np.diag(arr)
    if arr.shape == (3, 3):
        if not np.all(np.isfinite(arr)) or abs(float(np.linalg.det(arr))) <= 1e-12:
            return None
        return arr.copy()
    raise GeometryError(f"Periodic box must be length-3 or 3x3 matrix, got shape {arr.shape}")


def _is_orthorhombic_box(box: np.ndarray) -> bool:
    off_diag = box - np.diag(np.diag(box))
    return bool(np.max(np.abs(off_diag)) <= 1e-12 and np.all(np.diag(box) > 0.0))


def minimum_image_displacement(delta: np.ndarray, box: np.ndarray) -> np.ndarray:
    """Compute exact minimum-image displacement vector(s) for orthorhombic or triclinic box.

    ``box`` has lattice vectors as rows: ``[a; b; c]``.
    """
    d = np.asarray(delta, dtype=np.float64)
    b = normalize_box_matrix(box)
    if b is None:
        raise MissingPeriodicBoxError("Valid periodic box is required for minimum-image convention")
    if _is_orthorhombic_box(b):
        lengths = np.diag(b)
        return d - lengths * np.round(d / lengths)
    inv_b = np.linalg.inv(b)
    orig_shape = d.shape
    flat = d.reshape(-1, 3)
    frac = flat @ inv_b
    frac = frac - np.round(frac)
    base = frac @ b
    # Check all 27 neighboring lattice images for exact shortest vector in skewed triclinic cells
    shift_vecs = _TRICLINIC_SHIFTS @ b  # (27, 3)
    candidates = base[:, None, :] + shift_vecs[None, :, :]  # (M, 27, 3)
    sq_norms = np.sum(candidates * candidates, axis=-1)  # (M, 27)
    best_idx = np.argmin(sq_norms, axis=1)
    best = candidates[np.arange(flat.shape[0]), best_idx]
    return best.reshape(orig_shape)


def unwrap_trajectory_coords(
    coords_series: Sequence[np.ndarray],
    boxes: Sequence[np.ndarray | None],
) -> list[np.ndarray]:
    """Unwrap periodic coordinate jumps across an ordered frame sequence."""
    if len(coords_series) != len(boxes):
        raise GeometryError("coords_series and boxes must have equal length")
    if not coords_series:
        return []
    unwrapped: list[np.ndarray] = []
    first_box = normalize_box_matrix(boxes[0])
    if first_box is None:
        raise MissingPeriodicBoxError("Periodic box missing for frame 0 during unwrap")
    prev_raw = np.asarray(coords_series[0], dtype=np.float64)
    prev_unwrapped = prev_raw.copy()
    unwrapped.append(prev_unwrapped)
    for idx in range(1, len(coords_series)):
        box = normalize_box_matrix(boxes[idx])
        if box is None:
            raise MissingPeriodicBoxError(f"Periodic box missing for frame {idx} during unwrap")
        cur_raw = np.asarray(coords_series[idx], dtype=np.float64)
        if cur_raw.shape != prev_raw.shape:
            raise GeometryError(f"Frame {idx} atom count {cur_raw.shape} differs from frame 0 {prev_raw.shape}")
        step_delta = minimum_image_displacement(cur_raw - prev_raw, box)
        cur_unwrapped = prev_unwrapped + step_delta
        unwrapped.append(cur_unwrapped)
        prev_raw = cur_raw
        prev_unwrapped = cur_unwrapped
    return unwrapped


def _resolve_pbc_state(
    pbc_policy: str,
    box: np.ndarray | None,
) -> tuple[bool, np.ndarray | None, str | None]:
    """Resolve whether PBC minimum-image applies or yields missing_periodic_box exclusion."""
    policy = str(pbc_policy or "none").strip().lower()
    if policy not in VALID_PBC_POLICIES:
        raise GeometryError(f"Unsupported pbc_policy: {pbc_policy!r}")
    norm_box = normalize_box_matrix(box)
    if policy in {"none", "ignore"}:
        return False, None, None
    if policy == "minimum_image":
        if norm_box is None:
            return False, None, "missing_periodic_box"
        return True, norm_box, None
    if policy == "unwrap":
        if norm_box is None:
            return False, None, "missing_periodic_box"
        # Unwrapped trajectory coordinates are continuous in space; do not re-wrap modulo box
        return False, norm_box, None
    # auto
    if norm_box is not None:
        return True, norm_box, None
    return False, None, None


def compute_distance(
    p1: Sequence[float] | np.ndarray,
    p2: Sequence[float] | np.ndarray,
    *,
    box: Any = None,
    pbc_policy: str = "none",
    input_unit: str = "angstrom",
    output_unit: str = "angstrom",
) -> tuple[float | None, str | None, bool]:
    """Exact Euclidean or PBC minimum-image distance between two 3D points."""
    use_pbc, norm_box, excl = _resolve_pbc_state(pbc_policy, box)
    if excl is not None:
        return None, excl, False
    a = np.asarray(p1, dtype=np.float64)
    b = np.asarray(p2, dtype=np.float64)
    if a.shape != (3,) or b.shape != (3,) or not (np.all(np.isfinite(a)) and np.all(np.isfinite(b))):
        return None, "nonfinite_coordinates", use_pbc
    delta = b - a
    if use_pbc and norm_box is not None:
        delta = minimum_image_displacement(delta, norm_box)
    dist = float(np.linalg.norm(delta))
    if not math.isfinite(dist):
        return None, "nonfinite_value", use_pbc
    pbc_applied = bool(use_pbc or (str(pbc_policy or "").strip().lower() == "unwrap" and norm_box is not None))
    return convert_unit(dist, input_unit, output_unit), None, pbc_applied


def compute_angle(
    p1: Sequence[float] | np.ndarray,
    p2: Sequence[float] | np.ndarray,
    p3: Sequence[float] | np.ndarray,
    *,
    box: Any = None,
    pbc_policy: str = "none",
    output_unit: str = "deg",
) -> tuple[float | None, str | None, bool]:
    """Exact 3-site unsigned angle p1-p2-p3 in [0, 180] degrees (or radians)."""
    use_pbc, norm_box, excl = _resolve_pbc_state(pbc_policy, box)
    if excl is not None:
        return None, excl, False
    a = np.asarray(p1, dtype=np.float64)
    b = np.asarray(p2, dtype=np.float64)
    c = np.asarray(p3, dtype=np.float64)
    if any(v.shape != (3,) or not np.all(np.isfinite(v)) for v in (a, b, c)):
        return None, "nonfinite_coordinates", use_pbc
    u = a - b
    v = c - b
    if use_pbc and norm_box is not None:
        u = minimum_image_displacement(u, norm_box)
        v = minimum_image_displacement(v, norm_box)
    nu = float(np.linalg.norm(u))
    nv = float(np.linalg.norm(v))
    if nu <= 1e-12 or nv <= 1e-12:
        return None, "degenerate_geometry", use_pbc
    cross_norm = float(np.linalg.norm(np.cross(u, v)))
    dot_val = float(np.dot(u, v))
    angle_rad = math.atan2(cross_norm, dot_val)
    angle_deg = max(0.0, min(180.0, math.degrees(angle_rad)))
    pbc_applied = bool(use_pbc or (str(pbc_policy or "").strip().lower() == "unwrap" and norm_box is not None))
    return convert_unit(angle_deg, "deg", output_unit), None, pbc_applied


def compute_dihedral(
    p1: Sequence[float] | np.ndarray,
    p2: Sequence[float] | np.ndarray,
    p3: Sequence[float] | np.ndarray,
    p4: Sequence[float] | np.ndarray,
    *,
    box: Any = None,
    pbc_policy: str = "none",
    output_unit: str = "deg",
    wrap_interval: str = "(-180,180]",
) -> tuple[float | None, str | None, bool]:
    """Exact 4-site IUPAC signed dihedral angle in (-180, 180] deg (or [0, 360) / rad)."""
    use_pbc, norm_box, excl = _resolve_pbc_state(pbc_policy, box)
    if excl is not None:
        return None, excl, False
    pts = [np.asarray(p, dtype=np.float64) for p in (p1, p2, p3, p4)]
    if any(v.shape != (3,) or not np.all(np.isfinite(v)) for v in pts):
        return None, "nonfinite_coordinates", use_pbc
    r1 = pts[1] - pts[0]
    r2 = pts[2] - pts[1]
    r3 = pts[3] - pts[2]
    if use_pbc and norm_box is not None:
        r1 = minimum_image_displacement(r1, norm_box)
        r2 = minimum_image_displacement(r2, norm_box)
        r3 = minimum_image_displacement(r3, norm_box)
    nr1 = float(np.linalg.norm(r1))
    nr2 = float(np.linalg.norm(r2))
    nr3 = float(np.linalg.norm(r3))
    if nr1 <= 1e-12 or nr2 <= 1e-12 or nr3 <= 1e-12:
        return None, "degenerate_geometry", use_pbc
    n1 = np.cross(r1, r2)
    n2 = np.cross(r2, r3)
    nn1 = float(np.linalg.norm(n1))
    nn2 = float(np.linalg.norm(n2))
    if nn1 <= 1e-12 or nn2 <= 1e-12:
        return None, "degenerate_geometry", use_pbc
    u2 = r2 / nr2
    y = float(np.dot(np.cross(n1, n2), u2))
    x = float(np.dot(n1, n2))
    angle_deg = wrap_periodic_angle(math.degrees(math.atan2(y, x)), wrap_interval=wrap_interval)
    pbc_applied = bool(use_pbc or (str(pbc_policy or "").strip().lower() == "unwrap" and norm_box is not None))
    return convert_unit(angle_deg, "deg", output_unit), None, pbc_applied


def kabsch_superpose_proper(
    moving: np.ndarray,
    fixed: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, list[float], float]:
    """Proper SO(3) Kabsch SVD superposition enforcing det(R) == +1 (never reflection).

    Returns ``(R, t, row_major_4x4, det_R)`` such that ``p_aligned = p @ R.T + t``
    (equivalently ``R @ p + t`` for column vectors).
    """
    p = np.asarray(moving, dtype=np.float64)
    q = np.asarray(fixed, dtype=np.float64)
    if p.ndim != 2 or q.ndim != 2 or p.shape != q.shape or p.shape[1] != 3:
        raise GeometryError("Kabsch superposition requires matched (N, 3) coordinate arrays")
    if p.shape[0] < 3:
        raise GeometryError("insufficient_fit_atoms")
    if not (np.all(np.isfinite(p)) and np.all(np.isfinite(q))):
        raise GeometryError("nonfinite_coordinates")
    p_centroid = np.mean(p, axis=0)
    q_centroid = np.mean(q, axis=0)
    pc = p - p_centroid
    qc = q - q_centroid
    if min(int(np.linalg.matrix_rank(pc)), int(np.linalg.matrix_rank(qc))) < 2:
        raise GeometryError("degenerate_fit_geometry")
    cov = pc.T @ qc
    u, _s, vt = np.linalg.svd(cov)
    raw_det = float(np.linalg.det(vt.T @ u.T))
    sign = -1.0 if raw_det < 0.0 else 1.0
    d = np.diag([1.0, 1.0, sign])
    rotation = vt.T @ d @ u.T
    det_r = float(np.linalg.det(rotation))
    if abs(det_r - 1.0) > 1e-6 or not np.allclose(rotation @ rotation.T, np.eye(3), atol=1e-6):
        raise GeometryError("improper_rotation_rejected")
    translation = q_centroid - (rotation @ p_centroid)
    mat4 = np.eye(4, dtype=np.float64)
    mat4[:3, :3] = rotation
    mat4[:3, 3] = translation
    return rotation, translation, [float(v) for v in mat4.reshape(16)], det_r


def compute_rmsd(
    moving_fit: np.ndarray | None,
    fixed_fit: np.ndarray | None,
    *,
    moving_measure: np.ndarray | None = None,
    fixed_measure: np.ndarray | None = None,
    fit_mode: str = "kabsch",
    input_unit: str = "angstrom",
    output_unit: str = "angstrom",
) -> tuple[float | None, float | None, float | None, str | None]:
    """Compute RMSD with separate fit_selection vs measure_selection.

    Returns ``(measure_rmsd, fit_rmsd, det_R, exclusion_reason)``.
    """
    mode = str(fit_mode or "kabsch").strip().lower()
    if mode not in VALID_FIT_MODES:
        raise GeometryError(f"Unsupported fit_mode: {fit_mode!r}")
    m_meas = np.asarray(moving_measure if moving_measure is not None else moving_fit, dtype=np.float64)
    f_meas = np.asarray(fixed_measure if fixed_measure is not None else fixed_fit, dtype=np.float64)
    if m_meas.ndim != 2 or f_meas.ndim != 2 or m_meas.shape != f_meas.shape or m_meas.shape[1] != 3:
        return None, None, None, "mismatched_measure_atoms"
    if m_meas.shape[0] < 1:
        return None, None, None, "missing_site"
    if not (np.all(np.isfinite(m_meas)) and np.all(np.isfinite(f_meas))):
        return None, None, None, "nonfinite_coordinates"

    if mode == "none":
        diff = m_meas - f_meas
        rmsd_raw = math.sqrt(float(np.mean(np.sum(diff * diff, axis=1))))
        return convert_unit(rmsd_raw, input_unit, output_unit), None, None, None

    if moving_fit is None or fixed_fit is None:
        return None, None, None, "missing_fit_selection"
    m_fit = np.asarray(moving_fit, dtype=np.float64)
    f_fit = np.asarray(fixed_fit, dtype=np.float64)
    if m_fit.ndim != 2 or f_fit.ndim != 2 or m_fit.shape != f_fit.shape or m_fit.shape[1] != 3:
        return None, None, None, "mismatched_fit_atoms"
    if m_fit.shape[0] < 3:
        return None, None, None, "insufficient_fit_atoms"
    try:
        rot, trans, _mat4, det_r = kabsch_superpose_proper(m_fit, f_fit)
    except GeometryError as exc:
        return None, None, None, str(exc)
    aligned_fit = m_fit @ rot.T + trans
    fit_diff = aligned_fit - f_fit
    fit_rmsd_raw = math.sqrt(float(np.mean(np.sum(fit_diff * fit_diff, axis=1))))
    aligned_meas = m_meas @ rot.T + trans
    meas_diff = aligned_meas - f_meas
    meas_rmsd_raw = math.sqrt(float(np.mean(np.sum(meas_diff * meas_diff, axis=1))))
    return (
        convert_unit(meas_rmsd_raw, input_unit, output_unit),
        convert_unit(fit_rmsd_raw, input_unit, output_unit),
        det_r,
        None,
    )


@dataclass(frozen=True, slots=True)
class AtomRecord:
    atom_index: int
    chain_id: str
    res_num: int
    icode: str
    res_name: str
    atom_name: str
    altloc: str
    occupancy: float
    element: str
    is_hydrogen: bool
    coord: tuple[float, float, float]
    label_chain_id: str | None = None
    atom_serial: int | None = None

    def identifier(self) -> dict[str, Any]:
        return {
            "atom_index": int(self.atom_index),
            "atom_serial": self.atom_serial,
            "chain_id": self.chain_id,
            "label_chain_id": self.label_chain_id,
            "res_num": int(self.res_num),
            "icode": self.icode,
            "res_name": self.res_name,
            "atom_name": self.atom_name,
            "altloc": self.altloc,
            "element": self.element,
        }


@dataclass(frozen=True, slots=True)
class StructureFrame:
    atoms: tuple[AtomRecord, ...]
    coords: np.ndarray
    box: np.ndarray | None = None
    model_number: int = 1
    frame_index: int = 0
    time: float | None = None
    time_unit: str | None = None
    step: int | None = None
    source_path: str | None = None
    source_sha256: str | None = None
    length_unit: str = "angstrom"

    def atom_order_signature(self) -> str:
        payload = [
            (a.chain_id, a.res_num, a.icode, a.res_name, a.atom_name, a.altloc)
            for a in self.atoms
        ]
        encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class GeometryMeasurement:
    value: float | None
    unit: str | None
    eligible: bool
    exclusion_reason: str | None
    resolved_atoms: list[dict[str, Any]]
    fit_atoms: list[dict[str, Any]] = field(default_factory=list)
    pbc_applied: bool = False
    rotation_det: float | None = None
    fit_rmsd: float | None = None
    details: dict[str, Any] = field(default_factory=dict)
    mapping_metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "unit": self.unit,
            "eligible": self.eligible,
            "exclusion_reason": self.exclusion_reason,
            "resolved_atoms": list(self.resolved_atoms),
            "fit_atoms": list(self.fit_atoms),
            "pbc_applied": self.pbc_applied,
            "rotation_det": self.rotation_det,
            "fit_rmsd": self.fit_rmsd,
            "details": dict(self.details),
            "mapping_metadata": dict(self.mapping_metadata),
        }


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def structure_frame_from_dict(
    payload: Mapping[str, Any],
    *,
    frame_index: int = 0,
    model_number: int = 1,
) -> StructureFrame:
    """Construct a StructureFrame from an inline/synthetic coordinate dictionary."""
    raw_atoms = payload.get("atoms")
    if not isinstance(raw_atoms, Sequence) or isinstance(raw_atoms, (str, bytes)):
        raise GeometryError("structure dict requires an 'atoms' sequence")
    records: list[AtomRecord] = []
    coords_list: list[list[float]] = []
    for idx, entry in enumerate(raw_atoms):
        if not isinstance(entry, Mapping):
            raise GeometryError(f"atoms[{idx}] must be a mapping")
        raw_coord = entry.get("coord")
        if raw_coord is None and all(k in entry for k in ("x", "y", "z")):
            raw_coord = [entry["x"], entry["y"], entry["z"]]
        if not isinstance(raw_coord, Sequence) or len(raw_coord) != 3:
            raise GeometryError(f"atoms[{idx}] requires 3D coordinates")
        xyz = (float(raw_coord[0]), float(raw_coord[1]), float(raw_coord[2]))
        elem = str(entry.get("element") or "C").strip().upper()
        atom_name = str(entry.get("atom_name") or entry.get("name") or "CA").strip()
        is_h = bool(entry.get("is_hydrogen")) if "is_hydrogen" in entry else (
            elem in {"H", "D"} or (elem == "X" and atom_name.upper().startswith("H"))
        )
        records.append(
            AtomRecord(
                atom_index=idx,
                chain_id=str(entry.get("chain_id") or entry.get("chain") or "A").strip(),
                label_chain_id=str(entry["label_chain_id"]).strip() if entry.get("label_chain_id") else None,
                res_num=int(entry.get("res_num", entry.get("res_id", idx + 1))),
                icode=str(entry.get("icode") or entry.get("insertion_code") or "").strip(),
                res_name=str(entry.get("res_name") or "ALA").strip().upper(),
                atom_name=atom_name,
                altloc=str(entry.get("altloc") or "").strip(),
                occupancy=float(entry.get("occupancy", 1.0)),
                element=elem,
                is_hydrogen=is_h,
                coord=xyz,
                atom_serial=int(entry["atom_serial"]) if entry.get("atom_serial") is not None else idx + 1,
            )
        )
        coords_list.append([xyz[0], xyz[1], xyz[2]])
    coords = np.asarray(coords_list, dtype=np.float64) if coords_list else np.zeros((0, 3), dtype=np.float64)
    box = normalize_box_matrix(payload.get("box"))
    unit = canonical_unit(payload.get("length_unit") or payload.get("unit") or "angstrom") or "angstrom"
    raw_time = payload.get("time")
    return StructureFrame(
        atoms=tuple(records),
        coords=coords,
        box=box,
        model_number=int(payload.get("model_number", model_number)),
        frame_index=int(payload.get("frame_index", frame_index)),
        time=float(raw_time) if raw_time is not None else None,
        time_unit=str(payload["time_unit"]) if payload.get("time_unit") else None,
        step=int(payload["step"]) if payload.get("step") is not None else None,
        source_path=str(payload["source_path"]) if payload.get("source_path") else None,
        source_sha256=str(payload["source_sha256"]) if payload.get("source_sha256") else None,
        length_unit=unit,
    )


def _gemmi_model_to_frame(
    st: gemmi.Structure,
    model: gemmi.Model,
    *,
    frame_index: int,
    source_path: str | None,
    source_sha256: str | None,
) -> StructureFrame:
    box: np.ndarray | None = None
    if st.cell.is_crystal():
        cand = np.asarray(st.cell.orth.mat.tolist(), dtype=np.float64).T
        box = normalize_box_matrix(cand)
    records: list[AtomRecord] = []
    coords_list: list[list[float]] = []
    idx = 0
    for chain in model:
        chain_name = str(chain.name)
        for res in chain:
            res_num = int(res.seqid.num)
            icode = str(res.seqid.icode or "").strip()
            if icode in {".", "?"}:
                icode = ""
            res_name = str(res.name).strip().upper()
            label_chain = str(res.subchain).strip() if getattr(res, "subchain", "") else None
            for atom in res:
                altloc = str(atom.altloc or "").strip()
                if altloc in {"\x00", ".", "?"}:
                    altloc = ""
                elem = str(atom.element.name).strip().upper()
                aname = str(atom.name).strip()
                is_h = bool(atom.is_hydrogen()) or (elem == "X" and aname.upper().startswith("H"))
                xyz = (float(atom.pos.x), float(atom.pos.y), float(atom.pos.z))
                records.append(
                    AtomRecord(
                        atom_index=idx,
                        chain_id=chain_name,
                        label_chain_id=label_chain,
                        res_num=res_num,
                        icode=icode,
                        res_name=res_name,
                        atom_name=aname,
                        altloc=altloc,
                        occupancy=float(atom.occ),
                        element=elem,
                        is_hydrogen=is_h,
                        coord=xyz,
                        atom_serial=int(atom.serial) if atom.serial else idx + 1,
                    )
                )
                coords_list.append([xyz[0], xyz[1], xyz[2]])
                idx += 1
    coords = np.asarray(coords_list, dtype=np.float64) if coords_list else np.zeros((0, 3), dtype=np.float64)
    raw_model_num = getattr(model, "num", None)
    if raw_model_num is None:
        raw_model_num = getattr(model, "name", None)
    try:
        m_num = int(str(raw_model_num).strip())
        if m_num <= 0:
            m_num = frame_index + 1
    except (TypeError, ValueError):
        m_num = frame_index + 1
    return StructureFrame(
        atoms=tuple(records),
        coords=coords,
        box=box,
        model_number=m_num,
        frame_index=frame_index,
        source_path=source_path,
        source_sha256=source_sha256,
        length_unit="angstrom",
    )


def _load_gro_frame(path: Path, *, source_sha256: str | None) -> StructureFrame:
    from biotite.structure.io.gro import GROFile

    gro = GROFile.read(str(path))
    arr = gro.get_structure(model=1)
    box = normalize_box_matrix(arr.box) if arr.box is not None else None
    records: list[AtomRecord] = []
    coords = np.asarray(arr.coord, dtype=np.float64)
    for idx in range(len(arr)):
        aname = str(arr.atom_name[idx]).strip()
        elem = str(arr.element[idx]).strip().upper() if hasattr(arr, "element") and arr.element[idx] else "C"
        is_h = elem in {"H", "D"} or aname.upper().startswith("H")
        chain = str(arr.chain_id[idx]).strip() if arr.chain_id[idx] else "A"
        xyz = (float(coords[idx, 0]), float(coords[idx, 1]), float(coords[idx, 2]))
        records.append(
            AtomRecord(
                atom_index=idx,
                chain_id=chain,
                label_chain_id=None,
                res_num=int(arr.res_id[idx]),
                icode=str(arr.ins_code[idx]).strip() if hasattr(arr, "ins_code") else "",
                res_name=str(arr.res_name[idx]).strip().upper(),
                atom_name=aname,
                altloc="",
                occupancy=1.0,
                element=elem,
                is_hydrogen=is_h,
                coord=xyz,
                atom_serial=idx + 1,
            )
        )
    return StructureFrame(
        atoms=tuple(records),
        coords=coords,
        box=box,
        model_number=1,
        frame_index=0,
        source_path=str(path),
        source_sha256=source_sha256,
        length_unit="angstrom",
    )


def iter_structure_frames(
    source: Path | str | StructureFrame | Mapping[str, Any],
    *,
    model_number: int | None = None,
    topology_path: Path | str | None = None,
    chunk_size: int = 256,
) -> Iterator[StructureFrame]:
    """Stream StructureFrame instances from mmCIF, PDB, GRO, XTC+topology, or inline dicts.

    When ``model_number`` is explicitly requested on a multi-model file and is absent,
    raises ``KeyError('missing_requested_model')`` rather than silently falling back.
    """
    if isinstance(source, StructureFrame):
        if model_number is not None and source.model_number != int(model_number):
            raise KeyError("missing_requested_model")
        yield source
        return
    if isinstance(source, Mapping):
        if "frames" in source and isinstance(source["frames"], Sequence):
            for idx, frame_dict in enumerate(source["frames"]):
                fr = structure_frame_from_dict(frame_dict, frame_index=idx, model_number=idx + 1)
                if model_number is None or fr.model_number == int(model_number):
                    yield fr
            return
        fr = structure_frame_from_dict(source)
        if model_number is not None and fr.model_number != int(model_number):
            raise KeyError("missing_requested_model")
        yield fr
        return

    path = Path(source)
    if not path.is_file():
        raise FileNotFoundError(f"Structure file not found: {path}")
    suffix = path.suffix.lower()
    sha = _sha256_file(path)

    if suffix == ".xtc":
        if topology_path is None:
            raise GeometryError("XTC trajectory requires an explicit topology_path")
        topo_frames = list(iter_structure_frames(Path(topology_path)))
        if not topo_frames:
            raise GeometryError(f"Topology contains no atoms: {topology_path}")
        topo = topo_frames[0]
        from biotite.structure.io.xtc import XTCFile

        start = 0
        step_chunk = max(1, int(chunk_size))
        while True:
            xf = XTCFile.read(str(path), start=start, stop=start + step_chunk)
            coords_block = xf.get_coord()
            if coords_block is None or coords_block.shape[0] == 0:
                break
            times_block = xf.get_time()
            boxes_block = xf.get_box()
            steps_block = xf.get_step() if hasattr(xf, "get_step") else None
            n_block = int(coords_block.shape[0])
            for local_i in range(n_block):
                frame_coords = np.asarray(coords_block[local_i], dtype=np.float64)
                if frame_coords.shape[0] != len(topo.atoms):
                    raise GeometryError(
                        f"XTC frame {start + local_i} atom count ({frame_coords.shape[0]}) "
                        f"disagrees with topology ({len(topo.atoms)})"
                    )
                frame_box = normalize_box_matrix(boxes_block[local_i]) if boxes_block is not None else None
                t_val = float(times_block[local_i]) if times_block is not None else None
                s_val = int(steps_block[local_i]) if steps_block is not None else None
                atoms_updated = tuple(
                    AtomRecord(
                        atom_index=a.atom_index,
                        chain_id=a.chain_id,
                        label_chain_id=a.label_chain_id,
                        res_num=a.res_num,
                        icode=a.icode,
                        res_name=a.res_name,
                        atom_name=a.atom_name,
                        altloc=a.altloc,
                        occupancy=a.occupancy,
                        element=a.element,
                        is_hydrogen=a.is_hydrogen,
                        coord=(float(frame_coords[a.atom_index, 0]), float(frame_coords[a.atom_index, 1]), float(frame_coords[a.atom_index, 2])),
                        atom_serial=a.atom_serial,
                    )
                    for a in topo.atoms
                )
                yield StructureFrame(
                    atoms=atoms_updated,
                    coords=frame_coords,
                    box=frame_box,
                    model_number=1,
                    frame_index=start + local_i,
                    time=t_val,
                    time_unit="ps" if t_val is not None else None,
                    step=s_val,
                    source_path=str(path),
                    source_sha256=sha,
                    length_unit="angstrom",
                )
            if n_block < step_chunk:
                break
            start += n_block
        return

    if suffix == ".gro":
        if model_number is not None and int(model_number) != 1:
            raise KeyError("missing_requested_model")
        yield _load_gro_frame(path, source_sha256=sha)
        return

    st = gemmi.read_structure(str(path))
    if len(st) == 0:
        raise GeometryError(f"Structure contains no models: {path}")
    matched_any = False
    for idx, model in enumerate(st):
        fr = _gemmi_model_to_frame(st, model, frame_index=idx, source_path=str(path), source_sha256=sha)
        if model_number is not None:
            if fr.model_number != int(model_number):
                continue
            matched_any = True
            yield fr
            return
        matched_any = True
        yield fr
    if model_number is not None and not matched_any:
        raise KeyError("missing_requested_model")


def load_structure_frame(
    source: Path | str | StructureFrame | Mapping[str, Any],
    *,
    model_number: int | None = None,
    topology_path: Path | str | None = None,
) -> StructureFrame:
    frames = list(iter_structure_frames(source, model_number=model_number, topology_path=topology_path))
    if not frames:
        raise KeyError("missing_requested_model" if model_number is not None else "empty_structure")
    return frames[0]


def _resolve_altloc_group(candidates: list[AtomRecord], altloc_rule: str) -> tuple[AtomRecord | None, str | None]:
    if not candidates:
        return None, "missing_site"
    if len(candidates) == 1:
        return candidates[0], None
    rule = str(altloc_rule or "first").strip()
    # Exact blank-altloc atom takes precedence if unique and no explicit altloc char was requested
    blanks = [a for a in candidates if not a.altloc]
    if rule == "error_on_ambiguous":
        return None, "ambiguous_site_mapping"
    if rule == "highest_occupancy":
        ordered = sorted(candidates, key=lambda a: (-float(a.occupancy), a.altloc, a.atom_index))
        if len(ordered) >= 2 and abs(ordered[0].occupancy - ordered[1].occupancy) <= 1e-9 and ordered[0].altloc != ordered[1].altloc:
            # Tie-break deterministically by altloc code
            return ordered[0], None
        return ordered[0], None
    if rule == "first":
        if len(blanks) == 1:
            return blanks[0], None
        ordered = sorted(candidates, key=lambda a: (a.altloc == "", a.altloc, a.atom_index))
        return ordered[0], None
    # Explicit altloc identifier (e.g. 'A' or 'B')
    exact = [a for a in candidates if a.altloc.upper() == rule.upper()]
    if len(exact) == 1:
        return exact[0], None
    if len(exact) > 1:
        return None, "ambiguous_site_mapping"
    if len(blanks) == 1:
        return blanks[0], None
    return None, "missing_site"


def resolve_site_atoms(
    frame: StructureFrame,
    site: Mapping[str, Any],
    *,
    chain_mapping: Mapping[str, str] | None = None,
    default_altloc_rule: str = "first",
) -> tuple[list[AtomRecord], str | None]:
    """Resolve an explicit site specification to canonical AtomRecord(s) on ``frame``.

    Independent of file chain/atom order. Never silently drops a missing site.
    """
    if not isinstance(site, Mapping):
        raise GeometryError("Site selector must be a mapping")
    raw_chain = site.get("chain_id", site.get("chain"))
    chain_id = str(raw_chain).strip() if raw_chain is not None and str(raw_chain).strip() else None
    if chain_id is not None and chain_mapping and chain_id in chain_mapping:
        chain_id = str(chain_mapping[chain_id]).strip()
    raw_res_num = site.get("res_num", site.get("res_id"))
    res_num = int(raw_res_num) if raw_res_num is not None else None
    icode = str(site.get("icode", site.get("insertion_code", "")) or "").strip()
    raw_atom = site.get("atom_name", site.get("atom"))
    raw_atom_names = site.get("atom_names")
    if raw_atom_names is not None:
        atom_names = {str(a).strip() for a in raw_atom_names if str(a).strip()}
    elif raw_atom is not None:
        atom_names = {str(raw_atom).strip()}
    else:
        atom_names = {"CA"}
    altloc_rule = str(site.get("altloc_rule", site.get("altloc", default_altloc_rule)) or default_altloc_rule).strip()
    res_name_filter = str(site["res_name"]).strip().upper() if site.get("res_name") else None

    matches: list[AtomRecord] = []
    for atom in frame.atoms:
        if chain_id is not None and atom.chain_id != chain_id and atom.label_chain_id != chain_id:
            continue
        if res_num is not None and atom.res_num != res_num:
            continue
        if "icode" in site or "insertion_code" in site or res_num is not None:
            if atom.icode != icode:
                continue
        if res_name_filter is not None and atom.res_name != res_name_filter:
            continue
        if atom_names == {"heavy"}:
            if atom.is_hydrogen:
                continue
        elif atom_names == {"backbone"}:
            if atom.atom_name not in _BACKBONE_ATOMS:
                continue
        elif atom_names != {"all"} and atom.atom_name not in atom_names:
            continue
        matches.append(atom)

    if not matches:
        return [], "missing_site"

    # Group by (chain_id, res_num, icode, atom_name) to apply altloc policy cleanly
    grouped: dict[tuple[str, int, str, str], list[AtomRecord]] = defaultdict(list)
    for atom in matches:
        grouped[(atom.chain_id, atom.res_num, atom.icode, atom.atom_name)].append(atom)

    # For a single-atom selector (explicit single atom_name and single residue), multiple residue keys = ambiguous
    single_atom_mode = (
        len(atom_names) == 1
        and next(iter(atom_names)) not in {"heavy", "backbone", "all"}
        and res_num is not None
    )
    if single_atom_mode and len(grouped) > 1:
        return [], "ambiguous_site_mapping"

    resolved: list[AtomRecord] = []
    for key in sorted(grouped.keys()):
        chosen, err = _resolve_altloc_group(grouped[key], altloc_rule)
        if err is not None or chosen is None:
            return [], err or "missing_site"
        resolved.append(chosen)
    return resolved, None


def _site_centroid(atoms: Sequence[AtomRecord], coords: np.ndarray) -> np.ndarray:
    idxs = [a.atom_index for a in atoms]
    return np.mean(coords[idxs], axis=0)


def resolve_selection_atoms(
    frame: StructureFrame,
    selection: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
    *,
    chain_mapping: Mapping[str, str] | None = None,
    default_atom_names: Sequence[str] = ("CA",),
    default_altloc_rule: str = "first",
) -> tuple[list[AtomRecord], str | None]:
    """Resolve a multi-atom selection (explicit sites or chain/residue_ranges/atom_names).

    Returns atoms in deterministic canonical key order ``(chain_id, res_num, icode, atom_name)``
    independent of file chain/atom order.
    """
    if selection is None:
        selection = {}
    if isinstance(selection, Sequence) and not isinstance(selection, (str, bytes)):
        resolved: list[AtomRecord] = []
        for site in selection:
            site_atoms, err = resolve_site_atoms(
                frame, site, chain_mapping=chain_mapping, default_altloc_rule=default_altloc_rule
            )
            if err is not None or not site_atoms:
                return [], err or "missing_site"
            resolved.extend(site_atoms)
        return resolved, None

    if not isinstance(selection, Mapping):
        raise GeometryError("Selection must be a mapping or list of site selectors")

    if "sites" in selection and isinstance(selection["sites"], Sequence):
        return resolve_selection_atoms(
            frame,
            selection["sites"],
            chain_mapping=chain_mapping,
            default_atom_names=default_atom_names,
            default_altloc_rule=default_altloc_rule,
        )

    raw_chains = selection.get("chains")
    if raw_chains is None and selection.get("chain_id") is not None:
        raw_chains = [selection["chain_id"]]
    elif raw_chains is None and selection.get("chain") is not None:
        raw_chains = [selection["chain"]]
    chains: list[str] | None = None
    if raw_chains is not None:
        chains = []
        for ch in raw_chains:
            c_str = str(ch).strip()
            if chain_mapping and c_str in chain_mapping:
                c_str = str(chain_mapping[c_str]).strip()
            if c_str:
                chains.append(c_str)

    res_set: set[int] | None = None
    if "residues" in selection and selection["residues"] is not None:
        res_set = {int(r) for r in selection["residues"]}
    if "residue_ranges" in selection and selection["residue_ranges"] is not None:
        res_set = set(res_set or set())
        for item in selection["residue_ranges"]:
            if isinstance(item, int):
                res_set.add(int(item))
            elif isinstance(item, Sequence) and len(item) == 2:
                lo, hi = int(item[0]), int(item[1])
                if hi < lo:
                    raise GeometryError(f"Invalid residue range [{lo}, {hi}]")
                res_set.update(range(lo, hi + 1))
            else:
                raise GeometryError(f"Invalid residue_ranges entry: {item!r}")

    raw_atom_names = selection.get("atom_names", selection.get("atom_name"))
    if raw_atom_names is None:
        atom_names = {str(a).strip() for a in default_atom_names}
    elif isinstance(raw_atom_names, str):
        atom_names = {raw_atom_names.strip()}
    else:
        atom_names = {str(a).strip() for a in raw_atom_names if str(a).strip()}

    altloc_rule = str(selection.get("altloc_rule", default_altloc_rule) or default_altloc_rule).strip()
    chain_order_map = {ch: idx for idx, ch in enumerate(chains)} if chains is not None else {}

    grouped: dict[tuple[int, str, int, str, str], list[AtomRecord]] = defaultdict(list)
    for atom in frame.atoms:
        matched_chain: str | None = None
        if chains is not None:
            if atom.chain_id in chain_order_map:
                matched_chain = atom.chain_id
            elif atom.label_chain_id in chain_order_map:
                matched_chain = str(atom.label_chain_id)
            else:
                continue
        else:
            matched_chain = atom.chain_id
        if res_set is not None and atom.res_num not in res_set:
            continue
        if atom_names == {"heavy"}:
            if atom.is_hydrogen:
                continue
        elif atom_names == {"backbone"}:
            if atom.atom_name not in _BACKBONE_ATOMS:
                continue
        elif atom_names != {"all"} and atom.atom_name not in atom_names:
            continue
        order_idx = chain_order_map.get(matched_chain, 0)
        grouped[(order_idx, matched_chain, atom.res_num, atom.icode, atom.atom_name)].append(atom)

    if not grouped:
        return [], "missing_site"

    resolved: list[AtomRecord] = []
    for key in sorted(grouped.keys()):
        chosen, err = _resolve_altloc_group(grouped[key], altloc_rule)
        if err is not None or chosen is None:
            return [], err or "missing_site"
        resolved.append(chosen)
    return resolved, None


def _match_reference_and_query_atoms(
    ref_frame: StructureFrame,
    query_frame: StructureFrame,
    selection: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
    *,
    chain_mapping: Mapping[str, str] | None = None,
    alignment_mode: str = "explicit",
    default_atom_names: Sequence[str] = ("CA",),
    altloc_rule: str = "first",
) -> tuple[list[AtomRecord], list[AtomRecord], str | None]:
    """Match canonical reference and query atoms independent of chain/atom file order."""
    ref_atoms, ref_err = resolve_selection_atoms(
        ref_frame, selection, default_atom_names=default_atom_names, default_altloc_rule=altloc_rule
    )
    if ref_err is not None or not ref_atoms:
        return [], [], "missing_reference_site" if ref_err == "missing_site" else ref_err

    mode = str(alignment_mode or "explicit").strip().lower()
    if mode not in VALID_ALIGNMENT_MODES:
        raise GeometryError(f"Unsupported alignment_mode: {alignment_mode!r}")

    # Build lookup on query frame
    q_by_key: dict[tuple[str, int, str, str], list[AtomRecord]] = defaultdict(list)
    for qa in query_frame.atoms:
        q_by_key[(qa.chain_id, qa.res_num, qa.icode, qa.atom_name)].append(qa)
        if qa.label_chain_id and qa.label_chain_id != qa.chain_id:
            q_by_key[(qa.label_chain_id, qa.res_num, qa.icode, qa.atom_name)].append(qa)

    if mode == "sequence_global":
        from services.cohort_structural_analytics import ParsedChain, ParsedResidue, align_chains, _residue_one_letter

        def _build_parsed_by_chain(fr: StructureFrame) -> dict[str, ParsedChain]:
            per_chain: dict[str, list[tuple[int, str, str, np.ndarray]]] = defaultdict(list)
            seen_res: set[tuple[str, int, str]] = set()
            for a in fr.atoms:
                if a.atom_name != "CA":
                    continue
                rk = (a.chain_id, a.res_num, a.icode)
                if rk in seen_res:
                    continue
                seen_res.add(rk)
                per_chain[a.chain_id].append((a.res_num, a.icode, a.res_name, fr.coords[a.atom_index]))
            out: dict[str, ParsedChain] = {}
            for ch, rows in per_chain.items():
                rows.sort(key=lambda r: (r[0], r[1]))
                parsed_res = []
                seq_chars = []
                for idx, (rnum, ic, rname, ca_xyz) in enumerate(rows):
                    aa = _residue_one_letter(rname)
                    seq_chars.append(aa)
                    parsed_res.append(
                        ParsedResidue(
                            index=idx,
                            aa=aa,
                            res_num=rnum,
                            icode=ic,
                            label=f"{aa}{rnum}{ic}",
                            ca_coord=ca_xyz,
                            heavy_coords=ca_xyz.reshape(1, 3),
                            plddt=100.0,
                        )
                    )
                out[ch] = ParsedChain(chain_id=ch, sequence="".join(seq_chars), residues=tuple(parsed_res))
            return out

        ref_chains = _build_parsed_by_chain(ref_frame)
        qry_chains = _build_parsed_by_chain(query_frame)
        residue_map: dict[tuple[str, int, str], tuple[str, int, str]] = {}
        for r_chain_id, r_pc in ref_chains.items():
            target_q_chain = chain_mapping.get(r_chain_id, r_chain_id) if chain_mapping else r_chain_id
            q_pc = qry_chains.get(target_q_chain)
            if q_pc is None:
                continue
            pairs = align_chains(r_pc, q_pc, alignment_mode="sequence_global")
            for ri, qi in pairs:
                rr = r_pc.residues[ri]
                qr = q_pc.residues[qi]
                residue_map[(r_chain_id, rr.res_num, rr.icode)] = (target_q_chain, qr.res_num, qr.icode)

        matched_ref: list[AtomRecord] = []
        matched_qry: list[AtomRecord] = []
        for ra in ref_atoms:
            mapped = residue_map.get((ra.chain_id, ra.res_num, ra.icode))
            if mapped is None:
                return [], [], "missing_site"
            cands = q_by_key.get((mapped[0], mapped[1], mapped[2], ra.atom_name), [])
            chosen, err = _resolve_altloc_group(cands, altloc_rule)
            if err is not None or chosen is None:
                return [], [], err or "missing_site"
            matched_ref.append(ra)
            matched_qry.append(chosen)
        return matched_ref, matched_qry, None

    # explicit or residue_number: match by mapped chain + (res_num, icode, atom_name)
    matched_ref = []
    matched_qry = []
    for ra in ref_atoms:
        q_chain = chain_mapping.get(ra.chain_id, ra.chain_id) if chain_mapping else ra.chain_id
        cands = q_by_key.get((q_chain, ra.res_num, ra.icode, ra.atom_name), [])
        chosen, err = _resolve_altloc_group(cands, altloc_rule)
        if err is not None or chosen is None:
            return [], [], err or "missing_site"
        matched_ref.append(ra)
        matched_qry.append(chosen)
    return matched_ref, matched_qry, None


def extract_contact_pairs(
    frame: StructureFrame,
    *,
    selection_a: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    selection_b: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    min_seq_sep: int = 1,
    cutoff_angstrom: float = 4.5,
    pbc_policy: str = "none",
    granularity: str = "residue",
    strict_cutoff: bool = False,
    chain_mapping: Mapping[str, str] | None = None,
    altloc_rule: str = "first",
) -> tuple[set[tuple[Any, Any]], int, list[AtomRecord], bool, str | None]:
    """Compute active contact pairs and eligible pair count on a frame.

    Returns ``(contact_pairs, eligible_pair_count, resolved_atoms, pbc_applied, exclusion_reason)``.
    """
    use_pbc, norm_box, pbc_excl = _resolve_pbc_state(pbc_policy, frame.box)
    if pbc_excl is not None:
        return set(), 0, [], False, pbc_excl
    if cutoff_angstrom <= 0.0 or not math.isfinite(float(cutoff_angstrom)):
        raise GeometryError("cutoff_angstrom must be a positive finite number")
    if int(min_seq_sep) < 0:
        raise GeometryError("min_seq_sep must be >= 0")

    cutoff_in_frame_unit = convert_unit(float(cutoff_angstrom), "angstrom", frame.length_unit)
    atoms_a, err_a = resolve_selection_atoms(
        frame, selection_a, chain_mapping=chain_mapping, default_atom_names=("heavy",), default_altloc_rule=altloc_rule
    )
    if err_a is not None or not atoms_a:
        return set(), 0, [], use_pbc, err_a or "missing_site"

    two_group = selection_b is not None
    if two_group:
        atoms_b, err_b = resolve_selection_atoms(
            frame, selection_b, chain_mapping=chain_mapping, default_atom_names=("heavy",), default_altloc_rule=altloc_rule
        )
        if err_b is not None or not atoms_b:
            return set(), 0, [], use_pbc, err_b or "missing_site"
    else:
        atoms_b = atoms_a

    def _group_entities(atom_list: list[AtomRecord]) -> list[tuple[tuple[Any, ...], np.ndarray]]:
        if granularity == "atom":
            return [
                ((a.chain_id, a.res_num, a.icode, a.atom_name), frame.coords[a.atom_index : a.atom_index + 1])
                for a in atom_list
            ]
        by_res: dict[tuple[str, int, str], list[int]] = defaultdict(list)
        for a in atom_list:
            by_res[(a.chain_id, a.res_num, a.icode)].append(a.atom_index)
        return [(rk, frame.coords[idxs]) for rk, idxs in sorted(by_res.items())]

    ent_a = _group_entities(atoms_a)
    ent_b = _group_entities(atoms_b) if two_group else ent_a
    contacts: set[tuple[Any, Any]] = set()
    eligible_pairs = 0

    def _pair_in_contact(coords_i: np.ndarray, coords_j: np.ndarray) -> bool:
        diff = coords_j[None, :, :] - coords_i[:, None, :]  # (Na, Nb, 3)
        if use_pbc and norm_box is not None:
            diff = minimum_image_displacement(diff, norm_box)
        dists = np.linalg.norm(diff, axis=-1)
        min_d = float(np.min(dists))
        return (min_d < cutoff_in_frame_unit) if strict_cutoff else (min_d <= cutoff_in_frame_unit)

    if not two_group:
        n_ent = len(ent_a)
        for i in range(n_ent):
            ka, ca = ent_a[i]
            for j in range(i + 1, n_ent):
                kb, cb = ent_a[j]
                if ka[0] == kb[0] and abs(int(ka[1]) - int(kb[1])) < int(min_seq_sep):
                    continue
                eligible_pairs += 1
                if _pair_in_contact(ca, cb):
                    contacts.add((ka, kb))
    else:
        seen_pairs: set[tuple[Any, Any]] = set()
        for ka, ca in ent_a:
            for kb, cb in ent_b:
                if ka == kb:
                    continue
                if ka[0] == kb[0] and abs(int(ka[1]) - int(kb[1])) < int(min_seq_sep):
                    continue
                pair_key = (ka, kb)
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                eligible_pairs += 1
                if _pair_in_contact(ca, cb):
                    contacts.add(pair_key)

    all_atoms_map = {a.atom_index: a for a in atoms_a}
    for a in atoms_b:
        all_atoms_map.setdefault(a.atom_index, a)
    resolved_atoms = [all_atoms_map[idx] for idx in sorted(all_atoms_map.keys())]
    pbc_applied = bool(use_pbc or (str(pbc_policy or "").strip().lower() == "unwrap" and norm_box is not None))
    return contacts, eligible_pairs, resolved_atoms, pbc_applied, None


def evaluate_geometry_observable(
    frame: StructureFrame,
    observable: Mapping[str, Any],
    *,
    reference_frame: StructureFrame | None = None,
    pbc_policy: str = "none",
    reference_contact_pairs: set[tuple[Any, Any]] | None = None,
    chain_mapping: Mapping[str, str] | None = None,
    alignment_mode: str = "explicit",
) -> GeometryMeasurement:
    """Evaluate a declared coordinate geometry observable on a single StructureFrame."""
    metric = str(observable.get("metric") or observable.get("kind") or "").strip().lower()
    if metric not in VALID_GEOMETRY_METRICS:
        raise GeometryError(f"Unsupported geometry metric: {metric!r}")
    eff_pbc = str(observable.get("pbc_policy", pbc_policy) or "none").strip().lower()
    eff_chain_map = observable.get("chain_mapping") if isinstance(observable.get("chain_mapping"), Mapping) else chain_mapping
    eff_align = str(observable.get("alignment_mode", alignment_mode) or "explicit").strip().lower()
    altloc_rule = str(observable.get("altloc_rule", "first") or "first").strip()
    mapping_rev = str(observable.get("mapping_revision") or GEOMETRY_MAPPING_REVISION)

    base_meta: dict[str, Any] = {
        "metric": metric,
        "model_number": frame.model_number,
        "frame_index": frame.frame_index,
        "source_path": frame.source_path,
        "source_sha256": frame.source_sha256,
        "pbc_policy": eff_pbc,
        "altloc_rule": altloc_rule,
        "alignment_mode": eff_align,
        "chain_mapping": dict(eff_chain_map) if eff_chain_map else {},
        "mapping_revision": mapping_rev,
        "input_length_unit": frame.length_unit,
        "has_periodic_box": frame.box is not None,
    }

    if metric == "distance":
        sites = observable.get("sites")
        if not isinstance(sites, Sequence) or len(sites) != 2:
            if "site_a" in observable and "site_b" in observable:
                sites = [observable["site_a"], observable["site_b"]]
            else:
                raise GeometryError("distance observable requires exactly 2 sites")
        out_unit = canonical_unit(observable.get("unit") or frame.length_unit) or frame.length_unit
        atoms_1, err_1 = resolve_site_atoms(frame, sites[0], chain_mapping=eff_chain_map, default_altloc_rule=altloc_rule)
        atoms_2, err_2 = resolve_site_atoms(frame, sites[1], chain_mapping=eff_chain_map, default_altloc_rule=altloc_rule)
        if err_1 or err_2:
            return GeometryMeasurement(
                value=None,
                unit=out_unit,
                eligible=False,
                exclusion_reason=err_1 or err_2,
                resolved_atoms=[a.identifier() for a in (atoms_1 + atoms_2)],
                details={"missing_site_indices": [i for i, e in enumerate((err_1, err_2)) if e]},
                mapping_metadata=base_meta,
            )
        p1 = _site_centroid(atoms_1, frame.coords)
        p2 = _site_centroid(atoms_2, frame.coords)
        val, excl, pbc_used = compute_distance(
            p1, p2, box=frame.box, pbc_policy=eff_pbc, input_unit=frame.length_unit, output_unit=out_unit
        )
        return GeometryMeasurement(
            value=val,
            unit=out_unit,
            eligible=excl is None and val is not None,
            exclusion_reason=excl,
            resolved_atoms=[a.identifier() for a in (atoms_1 + atoms_2)],
            pbc_applied=pbc_used,
            mapping_metadata={**base_meta, "unit": out_unit},
        )

    if metric == "angle":
        sites = observable.get("sites")
        if not isinstance(sites, Sequence) or len(sites) != 3:
            raise GeometryError("angle observable requires exactly 3 sites")
        out_unit = canonical_unit(observable.get("unit") or "deg") or "deg"
        resolved_groups = []
        errors = []
        for s in sites:
            a_list, err = resolve_site_atoms(frame, s, chain_mapping=eff_chain_map, default_altloc_rule=altloc_rule)
            resolved_groups.append(a_list)
            errors.append(err)
        if any(errors):
            first_err = next(e for e in errors if e)
            return GeometryMeasurement(
                value=None,
                unit=out_unit,
                eligible=False,
                exclusion_reason=first_err,
                resolved_atoms=[a.identifier() for grp in resolved_groups for a in grp],
                details={"missing_site_indices": [i for i, e in enumerate(errors) if e]},
                mapping_metadata={**base_meta, "angle_kind": "unsigned_3site"},
            )
        pts = [_site_centroid(grp, frame.coords) for grp in resolved_groups]
        val, excl, pbc_used = compute_angle(pts[0], pts[1], pts[2], box=frame.box, pbc_policy=eff_pbc, output_unit=out_unit)
        return GeometryMeasurement(
            value=val,
            unit=out_unit,
            eligible=excl is None and val is not None,
            exclusion_reason=excl,
            resolved_atoms=[a.identifier() for grp in resolved_groups for a in grp],
            pbc_applied=pbc_used,
            mapping_metadata={**base_meta, "unit": out_unit, "angle_kind": "unsigned_3site", "periodic": False},
        )

    if metric in {"dihedral", "torsion"}:
        sites = observable.get("sites")
        if not isinstance(sites, Sequence) or len(sites) != 4:
            raise GeometryError("dihedral observable requires exactly 4 sites")
        out_unit = canonical_unit(observable.get("unit") or "deg") or "deg"
        wrap_interval = str(observable.get("wrap_interval") or "(-180,180]")
        resolved_groups = []
        errors = []
        for s in sites:
            a_list, err = resolve_site_atoms(frame, s, chain_mapping=eff_chain_map, default_altloc_rule=altloc_rule)
            resolved_groups.append(a_list)
            errors.append(err)
        if any(errors):
            first_err = next(e for e in errors if e)
            return GeometryMeasurement(
                value=None,
                unit=out_unit,
                eligible=False,
                exclusion_reason=first_err,
                resolved_atoms=[a.identifier() for grp in resolved_groups for a in grp],
                details={"missing_site_indices": [i for i, e in enumerate(errors) if e]},
                mapping_metadata={**base_meta, "wrap_interval": wrap_interval, "periodic": True},
            )
        pts = [_site_centroid(grp, frame.coords) for grp in resolved_groups]
        val, excl, pbc_used = compute_dihedral(
            pts[0], pts[1], pts[2], pts[3],
            box=frame.box,
            pbc_policy=eff_pbc,
            output_unit=out_unit,
            wrap_interval=wrap_interval,
        )
        return GeometryMeasurement(
            value=val,
            unit=out_unit,
            eligible=excl is None and val is not None,
            exclusion_reason=excl,
            resolved_atoms=[a.identifier() for grp in resolved_groups for a in grp],
            pbc_applied=pbc_used,
            mapping_metadata={**base_meta, "unit": out_unit, "wrap_interval": wrap_interval, "periodic": True},
        )

    if metric in {"rmsd", "reference_rmsd"}:
        out_unit = canonical_unit(observable.get("unit") or frame.length_unit) or frame.length_unit
        fit_mode = str(observable.get("fit_mode", "kabsch") or "kabsch").strip().lower()
        if fit_mode not in VALID_FIT_MODES:
            raise GeometryError(f"Unsupported fit_mode: {fit_mode!r}")
        if reference_frame is None:
            return GeometryMeasurement(
                value=None,
                unit=out_unit,
                eligible=False,
                exclusion_reason="missing_reference",
                resolved_atoms=[],
                mapping_metadata={**base_meta, "fit_mode": fit_mode},
            )
        # Check PBC policy even on RMSD if PBC was explicitly requested without a box
        use_pbc, _norm_box, pbc_excl = _resolve_pbc_state(eff_pbc, frame.box)
        if pbc_excl is not None:
            return GeometryMeasurement(
                value=None,
                unit=out_unit,
                eligible=False,
                exclusion_reason=pbc_excl,
                resolved_atoms=[],
                mapping_metadata={**base_meta, "fit_mode": fit_mode},
            )
        fit_sel = observable.get("fit_selection")
        meas_sel = observable.get("measure_selection")
        if meas_sel is None:
            meas_sel = fit_sel
        if fit_sel is None and fit_mode == "kabsch":
            fit_sel = meas_sel

        ref_meas, qry_meas, meas_err = _match_reference_and_query_atoms(
            reference_frame,
            frame,
            meas_sel,
            chain_mapping=eff_chain_map,
            alignment_mode=eff_align,
            altloc_rule=altloc_rule,
        )
        if meas_err is not None:
            return GeometryMeasurement(
                value=None,
                unit=out_unit,
                eligible=False,
                exclusion_reason=meas_err,
                resolved_atoms=[],
                pbc_applied=use_pbc,
                mapping_metadata={**base_meta, "fit_mode": fit_mode, "reference_sha256": reference_frame.source_sha256},
            )

        ref_fit_atoms: list[AtomRecord] = []
        qry_fit_atoms: list[AtomRecord] = []
        if fit_mode == "kabsch":
            ref_fit_atoms, qry_fit_atoms, fit_err = _match_reference_and_query_atoms(
                reference_frame,
                frame,
                fit_sel,
                chain_mapping=eff_chain_map,
                alignment_mode=eff_align,
                altloc_rule=altloc_rule,
            )
            if fit_err is not None:
                return GeometryMeasurement(
                    value=None,
                    unit=out_unit,
                    eligible=False,
                    exclusion_reason=fit_err,
                    resolved_atoms=[a.identifier() for a in qry_meas],
                    fit_atoms=[],
                    pbc_applied=use_pbc,
                    mapping_metadata={**base_meta, "fit_mode": fit_mode, "reference_sha256": reference_frame.source_sha256},
                )

        # Ensure reference and query coordinates are in matching units before RMSD
        ref_scale = convert_unit(1.0, reference_frame.length_unit, frame.length_unit)
        q_meas_xyz = np.asarray([frame.coords[a.atom_index] for a in qry_meas], dtype=np.float64)
        r_meas_xyz = np.asarray([reference_frame.coords[a.atom_index] for a in ref_meas], dtype=np.float64) * ref_scale
        q_fit_xyz = (
            np.asarray([frame.coords[a.atom_index] for a in qry_fit_atoms], dtype=np.float64)
            if fit_mode == "kabsch"
            else None
        )
        r_fit_xyz = (
            np.asarray([reference_frame.coords[a.atom_index] for a in ref_fit_atoms], dtype=np.float64) * ref_scale
            if fit_mode == "kabsch"
            else None
        )

        meas_rmsd, fit_rmsd, det_r, rmsd_excl = compute_rmsd(
            q_fit_xyz,
            r_fit_xyz,
            moving_measure=q_meas_xyz,
            fixed_measure=r_meas_xyz,
            fit_mode=fit_mode,
            input_unit=frame.length_unit,
            output_unit=out_unit,
        )
        return GeometryMeasurement(
            value=meas_rmsd,
            unit=out_unit,
            eligible=rmsd_excl is None and meas_rmsd is not None,
            exclusion_reason=rmsd_excl,
            resolved_atoms=[a.identifier() for a in qry_meas],
            fit_atoms=[a.identifier() for a in qry_fit_atoms],
            pbc_applied=use_pbc,
            rotation_det=det_r,
            fit_rmsd=fit_rmsd,
            details={
                "fit_atom_count": len(qry_fit_atoms),
                "measure_atom_count": len(qry_meas),
                "fit_mode": fit_mode,
                "reference_model_number": reference_frame.model_number,
            },
            mapping_metadata={
                **base_meta,
                "unit": out_unit,
                "fit_mode": fit_mode,
                "reference_path": reference_frame.source_path,
                "reference_sha256": reference_frame.source_sha256,
                "reference_model_number": reference_frame.model_number,
            },
        )

    # contact_count / contact_fraction / contact_event
    cutoff_angstrom = float(observable.get("cutoff_angstrom", 4.5))
    min_seq_sep = int(observable.get("min_seq_sep", 1))
    granularity = str(observable.get("granularity", "residue") or "residue").strip().lower()
    strict_cutoff = bool(observable.get("strict_cutoff", False))
    sel_a = observable.get("selection_a", observable.get("selection"))
    sel_b = observable.get("selection_b")
    if sel_a is None and isinstance(observable.get("sites"), Sequence) and len(observable["sites"]) == 2:
        sel_a = [observable["sites"][0]]
        sel_b = [observable["sites"][1]]

    contacts, eligible_pairs, resolved_atoms, pbc_used, contact_excl = extract_contact_pairs(
        frame,
        selection_a=sel_a,
        selection_b=sel_b,
        min_seq_sep=min_seq_sep,
        cutoff_angstrom=cutoff_angstrom,
        pbc_policy=eff_pbc,
        granularity=granularity,
        strict_cutoff=strict_cutoff,
        chain_mapping=eff_chain_map,
        altloc_rule=altloc_rule,
    )
    if contact_excl is not None:
        return GeometryMeasurement(
            value=None,
            unit="count" if metric == "contact_count" else "fraction",
            eligible=False,
            exclusion_reason=contact_excl,
            resolved_atoms=[a.identifier() for a in resolved_atoms],
            pbc_applied=pbc_used,
            mapping_metadata={**base_meta, "cutoff_angstrom": cutoff_angstrom, "min_seq_sep": min_seq_sep},
        )

    if metric == "contact_count":
        return GeometryMeasurement(
            value=float(len(contacts)),
            unit="count",
            eligible=True,
            exclusion_reason=None,
            resolved_atoms=[a.identifier() for a in resolved_atoms],
            pbc_applied=pbc_used,
            details={
                "contact_count": len(contacts),
                "eligible_pair_count": eligible_pairs,
                "cutoff_angstrom": cutoff_angstrom,
                "min_seq_sep": min_seq_sep,
            },
            mapping_metadata={**base_meta, "cutoff_angstrom": cutoff_angstrom, "min_seq_sep": min_seq_sep},
        )

    if metric == "contact_event":
        if eligible_pairs <= 0:
            return GeometryMeasurement(
                value=None,
                unit="binary",
                eligible=False,
                exclusion_reason="no_eligible_contact_pairs",
                resolved_atoms=[a.identifier() for a in resolved_atoms],
                pbc_applied=pbc_used,
                mapping_metadata={**base_meta, "cutoff_angstrom": cutoff_angstrom, "min_seq_sep": min_seq_sep},
            )
        return GeometryMeasurement(
            value=1.0 if len(contacts) > 0 else 0.0,
            unit="binary",
            eligible=True,
            exclusion_reason=None,
            resolved_atoms=[a.identifier() for a in resolved_atoms],
            pbc_applied=pbc_used,
            details={
                "contact_count": len(contacts),
                "eligible_pair_count": eligible_pairs,
                "cutoff_angstrom": cutoff_angstrom,
                "min_seq_sep": min_seq_sep,
            },
            mapping_metadata={**base_meta, "cutoff_angstrom": cutoff_angstrom, "min_seq_sep": min_seq_sep},
        )

    # contact_fraction (native contact fraction Q if reference_contact_pairs or reference_frame provided)
    ref_pairs = reference_contact_pairs
    if ref_pairs is None and reference_frame is not None:
        ref_contacts, _ref_elig, _ref_atoms, _ref_pbc, ref_excl = extract_contact_pairs(
            reference_frame,
            selection_a=sel_a,
            selection_b=sel_b,
            min_seq_sep=min_seq_sep,
            cutoff_angstrom=cutoff_angstrom,
            pbc_policy="none" if reference_frame.box is None and eff_pbc == "auto" else eff_pbc,
            granularity=granularity,
            strict_cutoff=strict_cutoff,
            chain_mapping=None,
            altloc_rule=altloc_rule,
        )
        if ref_excl is not None:
            return GeometryMeasurement(
                value=None,
                unit="fraction",
                eligible=False,
                exclusion_reason=f"reference_{ref_excl}",
                resolved_atoms=[a.identifier() for a in resolved_atoms],
                pbc_applied=pbc_used,
                mapping_metadata={**base_meta, "cutoff_angstrom": cutoff_angstrom, "min_seq_sep": min_seq_sep},
            )
        ref_pairs = ref_contacts

    if ref_pairs is not None:
        if len(ref_pairs) == 0:
            return GeometryMeasurement(
                value=None,
                unit="fraction",
                eligible=False,
                exclusion_reason="no_reference_contacts",
                resolved_atoms=[a.identifier() for a in resolved_atoms],
                pbc_applied=pbc_used,
                mapping_metadata={**base_meta, "cutoff_angstrom": cutoff_angstrom, "min_seq_sep": min_seq_sep},
            )
        # Remap query chain names back to reference chain names when chain_mapping was applied
        inv_chain = {v: k for k, v in (eff_chain_map or {}).items()}
        normalized_contacts = {
            ((inv_chain.get(ka[0], ka[0]), *ka[1:]), (inv_chain.get(kb[0], kb[0]), *kb[1:]))
            for ka, kb in contacts
        }
        satisfied = sum(1 for pair in ref_pairs if pair in normalized_contacts or (pair[1], pair[0]) in normalized_contacts)
        frac = float(satisfied) / float(len(ref_pairs))
        return GeometryMeasurement(
            value=frac,
            unit="fraction",
            eligible=True,
            exclusion_reason=None,
            resolved_atoms=[a.identifier() for a in resolved_atoms],
            pbc_applied=pbc_used,
            details={
                "satisfied_reference_contacts": satisfied,
                "reference_contact_count": len(ref_pairs),
                "contact_count": len(contacts),
                "eligible_pair_count": eligible_pairs,
                "cutoff_angstrom": cutoff_angstrom,
                "min_seq_sep": min_seq_sep,
            },
            mapping_metadata={**base_meta, "cutoff_angstrom": cutoff_angstrom, "min_seq_sep": min_seq_sep, "native_contact_fraction": True},
        )

    if eligible_pairs <= 0:
        return GeometryMeasurement(
            value=None,
            unit="fraction",
            eligible=False,
            exclusion_reason="no_eligible_contact_pairs",
            resolved_atoms=[a.identifier() for a in resolved_atoms],
            pbc_applied=pbc_used,
            mapping_metadata={**base_meta, "cutoff_angstrom": cutoff_angstrom, "min_seq_sep": min_seq_sep},
        )
    return GeometryMeasurement(
        value=float(len(contacts)) / float(eligible_pairs),
        unit="fraction",
        eligible=True,
        exclusion_reason=None,
        resolved_atoms=[a.identifier() for a in resolved_atoms],
        pbc_applied=pbc_used,
        details={
            "contact_count": len(contacts),
            "eligible_pair_count": eligible_pairs,
            "cutoff_angstrom": cutoff_angstrom,
            "min_seq_sep": min_seq_sep,
        },
        mapping_metadata={**base_meta, "cutoff_angstrom": cutoff_angstrom, "min_seq_sep": min_seq_sep},
    )
