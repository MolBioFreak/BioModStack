"""Pure-Python/NumPy constant-pH MD protonation & Henderson-Hasselbalch titration analysis.

Supports both constant-pH GROMACS backends in BioModStack:
- FMM + ProtTaut Dynamics (cphmd_lambda_dat): checks the
  'Using unified output lambda as protonation state' header (default 1),
  filters RorB == 'r' and inhib == 0, normalizes lambda_p so
  lambda_p > cutoff_prot is PROTONATED and lambda_p < cutoff_deprot is
  DEPROTONATED (inverting Histidine when unified == 0), and extracts
  Histidine l_t neutral tautomer populations (l_t < cutoff_deprot ->
  HSE/HIE microstate A, l_t > cutoff_prot -> HSD/HID microstate B on
  deprotonated frames).
- phbuilder / gromacs-constantph (cphmd_coord_<N> + cphmd_phrecord /
  cphmd_sites_manifest): for single-site residues (ASPT/ASHT, GLUT/GLHT,
  ARGT, LYST, CYST, TYRT), raw lambda < cutoff_deprot (qqA) is PROTONATED
  and raw lambda > cutoff_prot (qqB_1) is DEPROTONATED; normalized
  lambda_p = 1 - raw_lambda is reported on the unified protonation scale.
  For 3-state Histidine (HSPT/HIPT), three consecutive coordinates represent
  coord1 (HSP/HIP protonated), coord2 (HSE/HIE neutral), and coord3
  (HSD/HID neutral), with lambda_p = coord1. Trailing buffer coordinates
  are excluded from protein residue sites.

All nonlinear Henderson-Hasselbalch fitting uses a pure-NumPy Levenberg-Marquardt
(damped Gauss-Newton) solver with Jacobian covariance standard errors so it runs
identically inside minimal analysis containers without SciPy.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from ._io import assert_finite_json, open_contained_regular_file

CPHMD_ANALYSIS_SCHEMA = "bms.md.cphmd-analysis.v1"
CPHMD_TITRATION_SCHEMA = "bms.md.cphmd-titration.v1"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_COORD_KEY_RE = re.compile(r"^cphmd_coord_([0-9]+)$")
_UNIFIED_HEADER_RE = re.compile(
    r"Using\s+unified\s+output\s+lambda\s+as\s+protonation\s+state:\s*([01])",
    re.IGNORECASE,
)
_FIXED_PH_HEADER_RE = re.compile(
    r"fixed\s+pH:\s*([-+]?[0-9]+(?:[.][0-9]+)?)",
    re.IGNORECASE,
)
_FMM_SITE_HEADER_RE = re.compile(r"^;\s*Site\s+([0-9]+)\s*$")
_FMM_MICRO_DIFF_RE = re.compile(r"diff\s+([-+]?[0-9]+(?:[.][0-9]+)?)")
_XVG_LEGEND_RE = re.compile(r"Atom\s+Collection\s+([A-Za-z0-9_+-]+)", re.IGNORECASE)

_HISTIDINE_RESNAMES = frozenset({
    "HIS", "HISL", "HIST", "HSP", "HSPT", "HIP", "HIPT",
    "HSE", "HSET", "HIE", "HIET", "HSD", "HSDT", "HID", "HIDT",
})

_TITRATABLE_PHBUILDER_RESNAMES = frozenset({
    "ASPT", "ASHT", "GLUT", "GLHT", "ARGT", "LYST", "CYST", "TYRT",
    "HSPT", "HIPT", "HIST", "HIET", "HIDT", "HSET", "HSDT",
})

_LN10 = math.log(10.0)


def _is_histidine_resname(resname: str) -> bool:
    return resname.strip().upper() in _HISTIDINE_RESNAMES


def _is_buffer_resname(resname: str) -> bool:
    upper = resname.strip().upper()
    return upper == "BUF" or upper == "BUFFER" or upper.startswith("BUF")


def _default_site_label(site_index: int, resname: str, resid: int | None, chain: str) -> str:
    clean_res = resname.strip()
    clean_chain = chain.strip()
    if clean_res and resid is not None:
        if clean_chain:
            return f"{clean_chain}:{clean_res}{resid}"
        return f"{clean_res}{resid}"
    if clean_res:
        return f"{clean_res}_{site_index}"
    return f"site_{site_index}"


def _normalize_chain(raw: Any) -> str:
    if raw is None:
        return ""
    text = str(raw).strip()
    return "" if text in {"", "_", "-"} else text


def _normalize_resid(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    text = str(raw).strip()
    if not text or text in {"-", "_"}:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _read_contained_artifact_bytes(root: Path, record: Mapping[str, Any]) -> bytes:
    raw_path = record.get("path")
    if not isinstance(raw_path, str) or not raw_path or raw_path.startswith("/") or chr(92) in raw_path:
        raise ValueError(f"invalid contained artifact path: {raw_path!r}")
    fd, meta = open_contained_regular_file(root, raw_path)
    try:
        expected_size = record.get("bytes")
        if expected_size is not None:
            if isinstance(expected_size, bool) or not isinstance(expected_size, int) or expected_size < 0:
                raise ValueError(f"invalid artifact byte size for {raw_path}")
            if meta.st_size != expected_size:
                raise ValueError(
                    f"artifact size mismatch for {raw_path}: expected {expected_size}, got {meta.st_size}"
                )
        chunks: list[bytes] = []
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
            digest.update(chunk)
        data = b"".join(chunks)
    finally:
        os.close(fd)
    expected_sha = record.get("sha256")
    if expected_sha is not None:
        if not isinstance(expected_sha, str) or not _SHA256_RE.fullmatch(expected_sha):
            raise ValueError(f"invalid artifact sha256 for {raw_path}")
        if digest.hexdigest() != expected_sha:
            raise ValueError(f"artifact sha256 mismatch for {raw_path}")
    return data


def _read_contained_artifact_text(root: Path, record: Mapping[str, Any]) -> str:
    return _read_contained_artifact_bytes(root, record).decode("utf-8", errors="replace")


def _resolve_target_ph(
    manifest_data: Mapping[str, Any],
    sites_manifest: Mapping[str, Any] | None,
    *,
    header_ph: float | None = None,
) -> float:
    candidates: list[Any] = []
    if sites_manifest is not None:
        candidates.append(sites_manifest.get("ph"))
    if header_ph is not None:
        candidates.append(header_ph)
    config = manifest_data.get("config")
    if isinstance(config, Mapping):
        window_id = manifest_data.get("window_id")
        windows = config.get("windows")
        if isinstance(window_id, str) and isinstance(windows, Sequence):
            for win in windows:
                if isinstance(win, Mapping) and win.get("id") == window_id:
                    candidates.append(win.get("ph"))
                    break
        candidates.append(manifest_data.get("ph"))
        prep = config.get("preparation")
        if isinstance(prep, Mapping):
            cph = prep.get("constant_ph")
            if isinstance(cph, Mapping):
                candidates.append(cph.get("ph"))
            candidates.append(prep.get("ph"))
    else:
        candidates.append(manifest_data.get("ph"))
    for val in candidates:
        if val is None or isinstance(val, bool):
            continue
        try:
            ph = float(val)
        except (TypeError, ValueError):
            continue
        if math.isfinite(ph) and 0.0 <= ph <= 14.0:
            return ph
    raise ValueError("constant-pH target pH is missing or outside [0, 14]")


def _downsample_points(
    times: np.ndarray,
    lambda_p: np.ndarray,
    max_points: int,
) -> list[dict[str, float]]:
    n = int(times.size)
    if n == 0:
        return []
    if n <= max_points:
        indices = np.arange(n, dtype=np.int64)
    elif max_points == 1:
        indices = np.array([0], dtype=np.int64)
    else:
        indices = np.rint(np.linspace(0, n - 1, max_points)).astype(np.int64)
    return [
        {"time_ps": float(times[i]), "lambda_p": float(lambda_p[i])}
        for i in indices
    ]


def _compute_site_metrics(
    *,
    site_index: int,
    label: str,
    resname: str,
    resid: int | None,
    chain: str,
    times: np.ndarray,
    lambda_p: np.ndarray,
    is_prot: np.ndarray,
    is_deprot: np.ndarray,
    is_histidine: bool,
    is_hse: np.ndarray | None,
    is_hsd: np.ndarray | None,
    max_points: int,
    discard_fraction: float,
) -> dict[str, Any]:
    n_total = int(times.size)
    start = min(n_total, int(math.floor(n_total * discard_fraction))) if discard_fraction > 0.0 else 0
    times = times[start:]
    lambda_p = lambda_p[start:]
    is_prot = is_prot[start:]
    is_deprot = is_deprot[start:]
    if is_hse is not None:
        is_hse = is_hse[start:]
    if is_hsd is not None:
        is_hsd = is_hsd[start:]

    sample_count = int(times.size)
    prot_count = int(np.count_nonzero(is_prot))
    deprot_count = int(np.count_nonzero(is_deprot))
    unphys_count = sample_count - prot_count - deprot_count
    phys_count = prot_count + deprot_count

    protonated_fraction = float(prot_count / phys_count) if phys_count > 0 else None
    deprotonated_fraction = float(deprot_count / phys_count) if phys_count > 0 else None
    unphysical_fraction = float(unphys_count / sample_count) if sample_count > 0 else 0.0
    mean_lambda = float(np.mean(lambda_p)) if sample_count > 0 else None

    # Complete 0 <-> 1 crossings between physical protonated and deprotonated states.
    phys_mask = is_prot | is_deprot
    phys_states = is_prot[phys_mask].astype(np.int8)
    transition_count = int(np.count_nonzero(np.diff(phys_states))) if phys_states.size >= 2 else 0

    # 5-block standard error of the mean over contiguous trajectory blocks.
    block_sem: float | None = None
    if sample_count >= 5:
        block_fracs: list[float] = []
        for b in range(5):
            b_start = b * sample_count // 5
            b_stop = (b + 1) * sample_count // 5
            b_prot = int(np.count_nonzero(is_prot[b_start:b_stop]))
            b_deprot = int(np.count_nonzero(is_deprot[b_start:b_stop]))
            b_phys = b_prot + b_deprot
            if b_phys > 0:
                block_fracs.append(b_prot / b_phys)
        if len(block_fracs) >= 2:
            arr = np.asarray(block_fracs, dtype=np.float64)
            block_sem = float(np.std(arr, ddof=1) / math.sqrt(arr.size))

    # Histidine neutral tautomer split (conditional on physical neutral HSE/HSD frames).
    tautomer_hse_fraction: float | None = None
    tautomer_hsd_fraction: float | None = None
    if is_histidine and is_hse is not None and is_hsd is not None:
        hse_count = int(np.count_nonzero(is_hse))
        hsd_count = int(np.count_nonzero(is_hsd))
        taut_total = hse_count + hsd_count
        if taut_total > 0:
            tautomer_hse_fraction = float(hse_count / taut_total)
            tautomer_hsd_fraction = float(hsd_count / taut_total)

    points = _downsample_points(times, lambda_p, max_points)
    return {
        "site_index": int(site_index),
        "label": str(label),
        "resname": str(resname),
        "resid": resid,
        "chain": str(chain),
        "sample_count": sample_count,
        "protonated_count": prot_count,
        "deprotonated_count": deprot_count,
        "unphysical_count": unphys_count,
        "protonated_fraction": protonated_fraction,
        "deprotonated_fraction": deprotonated_fraction,
        "unphysical_fraction": unphysical_fraction,
        "transition_count": transition_count,
        "mean_lambda": mean_lambda,
        "block_sem": block_sem,
        "tautomer_hse_fraction": tautomer_hse_fraction,
        "tautomer_hsd_fraction": tautomer_hsd_fraction,
        "points": points,
    }


def parse_fmm_lambda_dat(text: str) -> dict[str, Any]:
    """Parse an FMM constant-pH lambdaout .dat file.

    Returns a dict containing:
    - unified_output (bool): True when unified protonation polarity is active
      (default True unless header explicitly reports 0).
    - fixed_ph (float | None): simulated pH from header if present.
    - header_his_sites (set[int]): site indices inferred as Histidine from
      asymmetric micro-pKa header comments (fallback when no sites manifest exists).
    - sites (dict[int, dict[str, np.ndarray]]): per-site arrays of
      time_ps, l_p, and l_t filtered to RorB == 'r' and inhib == 0.
    """
    unified_output = True
    fixed_ph: float | None = None
    header_his_sites: set[int] = set()
    current_header_site: int | None = None

    col_time = 0
    col_rorb = 1
    col_site = 2
    col_lp = 3
    col_lt = 4
    col_inhib: int | None = None

    site_buffers: dict[int, tuple[list[float], list[float], list[float]]] = {}

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(";") or line.startswith("#"):
            if line.startswith(";"):
                m_uni = _UNIFIED_HEADER_RE.search(line)
                if m_uni:
                    unified_output = m_uni.group(1) == "1"
                m_ph = _FIXED_PH_HEADER_RE.search(line)
                if m_ph:
                    try:
                        fixed_ph = float(m_ph.group(1))
                    except ValueError:
                        pass
                m_site = _FMM_SITE_HEADER_RE.match(line)
                if m_site:
                    current_header_site = int(m_site.group(1))
                elif current_header_site is not None and "Macro pKa" in line:
                    m_diff = _FMM_MICRO_DIFF_RE.search(line)
                    if m_diff and abs(float(m_diff.group(1))) > 1e-6:
                        header_his_sites.add(current_header_site)
                if "[ time ]" in line and "[ RorB ]" in line:
                    cols = [seg.split("]", 1)[0].strip() for seg in line.split("[")[1:] if "]" in seg]
                    col_map = {name: idx for idx, name in enumerate(cols)}
                    col_time = col_map.get("time", 0)
                    col_rorb = col_map.get("RorB", 1)
                    col_site = col_map.get("site", 2)
                    col_lp = col_map.get("l_p", 3)
                    col_lt = col_map.get("l_t", 4)
                    if "inhib" in col_map:
                        col_inhib = col_map["inhib"]
            continue

        parts = line.split()
        if len(parts) <= max(col_time, col_rorb, col_site, col_lp, col_lt):
            continue
        if parts[col_rorb] != "r":
            continue
        inhib_idx = col_inhib
        if inhib_idx is None:
            if len(parts) >= 20:
                inhib_idx = 19
            elif len(parts) == 6:
                inhib_idx = 5
        if inhib_idx is not None and inhib_idx < len(parts):
            try:
                if int(float(parts[inhib_idx])) != 0:
                    continue
            except ValueError:
                continue
        try:
            t_val = float(parts[col_time])
            site_idx = int(parts[col_site])
            lp_val = float(parts[col_lp])
            lt_val = float(parts[col_lt])
        except ValueError as exc:
            raise ValueError(f"malformed FMM lambda data row: {line!r}") from exc
        if not (math.isfinite(t_val) and math.isfinite(lp_val) and math.isfinite(lt_val)):
            raise ValueError(f"non-finite value in FMM lambda data row: {line!r}")
        bucket = site_buffers.get(site_idx)
        if bucket is None:
            bucket = ([], [], [])
            site_buffers[site_idx] = bucket
        bucket[0].append(t_val)
        bucket[1].append(lp_val)
        bucket[2].append(lt_val)

    sites_arrays = {
        idx: {
            "time_ps": np.asarray(ts, dtype=np.float64),
            "l_p": np.asarray(lps, dtype=np.float64),
            "l_t": np.asarray(lts, dtype=np.float64),
        }
        for idx, (ts, lps, lts) in sorted(site_buffers.items())
    }
    return {
        "unified_output": unified_output,
        "fixed_ph": fixed_ph,
        "header_his_sites": header_his_sites,
        "sites": sites_arrays,
    }


def parse_xvg_coord(text: str) -> tuple[np.ndarray, np.ndarray, str | None]:
    """Parse a two-column GROMACS cphmd-coord-*.xvg file.

    Returns (times_ps, values, legend_resname).
    """
    times: list[float] = []
    vals: list[float] = []
    legend_resname: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line == "&":
            continue
        if line.startswith("#"):
            continue
        if line.startswith("@"):
            if legend_resname is None and "legend" in line:
                m = _XVG_LEGEND_RE.search(line)
                if m:
                    legend_resname = m.group(1).strip()
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        try:
            t_val = float(parts[0])
            v_val = float(parts[1])
        except ValueError as exc:
            raise ValueError(f"malformed XVG data row: {line!r}") from exc
        if not (math.isfinite(t_val) and math.isfinite(v_val)):
            raise ValueError(f"non-finite value in XVG data row: {line!r}")
        times.append(t_val)
        vals.append(v_val)
    return (
        np.asarray(times, dtype=np.float64),
        np.asarray(vals, dtype=np.float64),
        legend_resname,
    )


def parse_phrecord(text: str) -> list[dict[str, Any]]:
    """Parse phbuilder phrecord.dat into ordered titratable protein site descriptors.

    Single-site titratable residues consume 1 consecutive coordinate index;
    3-state Histidine residues (HSPT/HIPT) consume 3 consecutive coordinates.
    Buffer residues are excluded.
    """
    sites: list[dict[str, Any]] = []
    coord_cursor = 1
    site_index = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        tokens = line.split()
        if len(tokens) < 3:
            continue
        resname = tokens[0].strip()
        if _is_buffer_resname(resname):
            continue
        resid = _normalize_resid(tokens[1])
        if resid is None:
            continue
        chain = ""
        is_titratable = False
        if len(tokens) >= 4:
            # Format: RESNAME RESID CHAIN INIT_STATE
            try:
                int(tokens[3])
                is_titratable = True
                chain = _normalize_chain(tokens[2])
            except ValueError:
                is_titratable = False
        elif len(tokens) == 3:
            # Format without chain column: RESNAME RESID INIT_STATE (only for titratable resnames)
            if resname.upper() in _TITRATABLE_PHBUILDER_RESNAMES:
                try:
                    int(tokens[2])
                    is_titratable = True
                    chain = ""
                except ValueError:
                    is_titratable = False
        if not is_titratable:
            continue
        is_his = _is_histidine_resname(resname)
        if is_his:
            coord_indices = [coord_cursor, coord_cursor + 1, coord_cursor + 2]
            coord_cursor += 3
        else:
            coord_indices = [coord_cursor]
            coord_cursor += 1
        sites.append({
            "index": site_index,
            "coord_indices": coord_indices,
            "resname": resname,
            "resid": resid,
            "chain": chain,
            "label": _default_site_label(site_index, resname, resid, chain),
            "is_histidine": is_his,
        })
        site_index += 1
    return sites


def _infer_phbuilder_sites_from_legends(
    coord_data: Mapping[int, tuple[np.ndarray, np.ndarray, str | None]],
) -> list[dict[str, Any]]:
    sites: list[dict[str, Any]] = []
    ordered_ids = sorted(coord_data.keys())
    i = 0
    site_index = 0
    while i < len(ordered_ids):
        cid = ordered_ids[i]
        resname = (coord_data[cid][2] or f"SITE{cid}").strip()
        if _is_buffer_resname(resname):
            i += 1
            continue
        if _is_histidine_resname(resname) and i + 2 < len(ordered_ids):
            c2, c3 = ordered_ids[i + 1], ordered_ids[i + 2]
            r2 = (coord_data[c2][2] or "").strip()
            r3 = (coord_data[c3][2] or "").strip()
            if _is_histidine_resname(r2) and _is_histidine_resname(r3):
                sites.append({
                    "index": site_index,
                    "coord_indices": [cid, c2, c3],
                    "resname": resname,
                    "resid": None,
                    "chain": "",
                    "label": _default_site_label(site_index, resname, None, ""),
                    "is_histidine": True,
                })
                site_index += 1
                i += 3
                continue
        sites.append({
            "index": site_index,
            "coord_indices": [cid],
            "resname": resname,
            "resid": None,
            "chain": "",
            "label": _default_site_label(site_index, resname, None, ""),
            "is_histidine": False,
        })
        site_index += 1
        i += 1
    return sites


def _analyze_fmm_replica(
    root: Path,
    manifest_data: Mapping[str, Any],
    artifacts: Mapping[str, Any],
    sites_manifest: Mapping[str, Any] | None,
    *,
    max_points: int,
    cutoff_deprot: float,
    cutoff_prot: float,
    discard_fraction: float,
) -> dict[str, Any]:
    dat_record = artifacts.get("cphmd_lambda_dat")
    if not isinstance(dat_record, Mapping):
        raise ValueError("FMM constant-pH manifest is missing cphmd_lambda_dat artifact")
    parsed = parse_fmm_lambda_dat(_read_contained_artifact_text(root, dat_record))
    unified = bool(parsed["unified_output"])
    ph = _resolve_target_ph(manifest_data, sites_manifest, header_ph=parsed["fixed_ph"])

    site_defs: list[dict[str, Any]] = []
    if sites_manifest is not None and isinstance(sites_manifest.get("sites"), list):
        for fallback_idx, raw in enumerate(sites_manifest["sites"]):
            if not isinstance(raw, Mapping):
                continue
            resname = str(raw.get("resname") or "SITE").strip()
            if _is_buffer_resname(resname):
                continue
            idx = int(raw.get("index", raw.get("site_index", fallback_idx)))
            resid = _normalize_resid(raw.get("resid"))
            chain = _normalize_chain(raw.get("chain"))
            label = str(raw.get("label") or _default_site_label(idx, resname, resid, chain))
            is_his = bool(raw.get("is_histidine")) if "is_histidine" in raw else _is_histidine_resname(resname)
            site_defs.append({
                "index": idx,
                "resname": resname,
                "resid": resid,
                "chain": chain,
                "label": label,
                "is_histidine": is_his,
            })
    else:
        for idx in sorted(parsed["sites"].keys()):
            is_his = idx in parsed["header_his_sites"]
            resname = "HISL" if is_his else "SITE"
            site_defs.append({
                "index": idx,
                "resname": resname,
                "resid": None,
                "chain": "",
                "label": f"site_{idx}",
                "is_histidine": is_his,
            })

    site_results: list[dict[str, Any]] = []
    empty_arr = np.empty(0, dtype=np.float64)
    for sdef in site_defs:
        idx = sdef["index"]
        raw_data = parsed["sites"].get(idx)
        if raw_data is None:
            times = empty_arr
            raw_lp = empty_arr
            raw_lt = empty_arr
        else:
            times = raw_data["time_ps"]
            raw_lp = raw_data["l_p"]
            raw_lt = raw_data["l_t"]
        is_his = bool(sdef["is_histidine"])
        if unified or not is_his:
            # Unified polarity (and non-His internal polarity): lambda_p > cutoff_prot is PROTONATED.
            lambda_p = raw_lp
            is_prot = lambda_p > cutoff_prot
            is_deprot = lambda_p < cutoff_deprot
        else:
            # Raw FMM internal polarity for Histidine: l_p == 0 is PROTONATED, l_p == 1 is DEPROTONATED.
            lambda_p = 1.0 - raw_lp
            is_prot = raw_lp < cutoff_deprot
            is_deprot = raw_lp > cutoff_prot

        is_hse: np.ndarray | None = None
        is_hsd: np.ndarray | None = None
        if is_his:
            # Neutral His tautomers (only meaningful on deprotonated frames):
            # microstate A (l_t < cutoff_deprot) = HSE/HIE, microstate B (l_t > cutoff_prot) = HSD/HID.
            is_hse = is_deprot & (raw_lt < cutoff_deprot)
            is_hsd = is_deprot & (raw_lt > cutoff_prot)

        site_results.append(
            _compute_site_metrics(
                site_index=idx,
                label=sdef["label"],
                resname=sdef["resname"],
                resid=sdef["resid"],
                chain=sdef["chain"],
                times=times,
                lambda_p=lambda_p,
                is_prot=is_prot,
                is_deprot=is_deprot,
                is_histidine=is_his,
                is_hse=is_hse,
                is_hsd=is_hsd,
                max_points=max_points,
                discard_fraction=discard_fraction,
            )
        )

    result = {
        "schema": CPHMD_ANALYSIS_SCHEMA,
        "backend": "fmm",
        "ph": ph,
        "cutoff_deprotonated": float(cutoff_deprot),
        "cutoff_protonated": float(cutoff_prot),
        "discard_fraction": float(discard_fraction),
        "sites": site_results,
    }
    assert_finite_json(result)
    return result


def _analyze_phbuilder_replica(
    root: Path,
    manifest_data: Mapping[str, Any],
    artifacts: Mapping[str, Any],
    sites_manifest: Mapping[str, Any] | None,
    coord_records: Mapping[int, Mapping[str, Any]],
    *,
    max_points: int,
    cutoff_deprot: float,
    cutoff_prot: float,
    discard_fraction: float,
) -> dict[str, Any]:
    ph = _resolve_target_ph(manifest_data, sites_manifest)
    coord_data: dict[int, tuple[np.ndarray, np.ndarray, str | None]] = {}
    for cid, record in sorted(coord_records.items()):
        coord_data[cid] = parse_xvg_coord(_read_contained_artifact_text(root, record))

    site_defs: list[dict[str, Any]] = []
    if sites_manifest is not None and isinstance(sites_manifest.get("sites"), list):
        for fallback_idx, raw in enumerate(sites_manifest["sites"]):
            if not isinstance(raw, Mapping):
                continue
            resname = str(raw.get("resname") or "SITE").strip()
            if _is_buffer_resname(resname):
                continue
            raw_coords = raw.get("coord_indices")
            if not isinstance(raw_coords, list) or not raw_coords:
                raise ValueError(f"phbuilder site {raw!r} is missing coord_indices")
            coord_indices = [int(c) for c in raw_coords]
            idx = int(raw.get("index", raw.get("site_index", fallback_idx)))
            resid = _normalize_resid(raw.get("resid"))
            chain = _normalize_chain(raw.get("chain"))
            label = str(raw.get("label") or _default_site_label(idx, resname, resid, chain))
            is_his = (
                bool(raw.get("is_histidine"))
                if "is_histidine" in raw
                else (_is_histidine_resname(resname) or len(coord_indices) == 3)
            )
            site_defs.append({
                "index": idx,
                "coord_indices": coord_indices,
                "resname": resname,
                "resid": resid,
                "chain": chain,
                "label": label,
                "is_histidine": is_his,
            })
    elif isinstance(artifacts.get("cphmd_phrecord"), Mapping):
        phrecord_text = _read_contained_artifact_text(root, artifacts["cphmd_phrecord"])
        site_defs = parse_phrecord(phrecord_text)
    else:
        site_defs = _infer_phbuilder_sites_from_legends(coord_data)

    site_results: list[dict[str, Any]] = []
    for sdef in site_defs:
        coord_indices: list[int] = sdef["coord_indices"]
        for cid in coord_indices:
            if cid not in coord_data:
                raise ValueError(
                    f"missing phbuilder coordinate artifact cphmd_coord_{cid} for site {sdef['label']}"
                )
        is_his = bool(sdef["is_histidine"])
        if is_his and len(coord_indices) == 3:
            t1, c1, _ = coord_data[coord_indices[0]]
            t2, c2, _ = coord_data[coord_indices[1]]
            t3, c3, _ = coord_data[coord_indices[2]]
            if not (t1.size == t2.size == t3.size):
                raise ValueError(
                    f"mismatched frame counts across 3-state Histidine coordinates {coord_indices} for {sdef['label']}"
                )
            times = t1
            # 3-state His polarity: coord1 > 0.8 = HSP (protonated),
            # coord2 > 0.8 = HSE/HIE (neutral), coord3 > 0.8 = HSD/HID (neutral).
            is_prot = (c1 > cutoff_prot) & (c2 <= cutoff_prot) & (c3 <= cutoff_prot)
            is_hse = (c2 > cutoff_prot) & (c1 <= cutoff_prot) & (c3 <= cutoff_prot)
            is_hsd = (c3 > cutoff_prot) & (c1 <= cutoff_prot) & (c2 <= cutoff_prot)
            is_deprot = is_hse | is_hsd
            lambda_p = c1
        elif len(coord_indices) == 1:
            times, raw_lam, _ = coord_data[coord_indices[0]]
            # Single-site phbuilder polarity: qqA (raw_lam < 0.2) = PROTONATED,
            # qqB_1 (raw_lam > 0.8) = DEPROTONATED.
            is_prot = raw_lam < cutoff_deprot
            is_deprot = raw_lam > cutoff_prot
            lambda_p = 1.0 - raw_lam
            is_hse = None
            is_hsd = None
        else:
            raise ValueError(
                f"unsupported coordinate count ({len(coord_indices)}) for phbuilder site {sdef['label']}"
            )

        site_results.append(
            _compute_site_metrics(
                site_index=sdef["index"],
                label=sdef["label"],
                resname=sdef["resname"],
                resid=sdef["resid"],
                chain=sdef["chain"],
                times=times,
                lambda_p=lambda_p,
                is_prot=is_prot,
                is_deprot=is_deprot,
                is_histidine=is_his,
                is_hse=is_hse,
                is_hsd=is_hsd,
                max_points=max_points,
                discard_fraction=discard_fraction,
            )
        )

    result = {
        "schema": CPHMD_ANALYSIS_SCHEMA,
        "backend": "phbuilder",
        "ph": ph,
        "cutoff_deprotonated": float(cutoff_deprot),
        "cutoff_protonated": float(cutoff_prot),
        "discard_fraction": float(discard_fraction),
        "sites": site_results,
    }
    assert_finite_json(result)
    return result


def analyze_replica_cphmd(
    manifest_path: Path,
    manifest_data: Mapping[str, Any],
    *,
    max_points: int = 2000,
    cutoff_deprot: float = 0.2,
    cutoff_prot: float = 0.8,
    discard_fraction: float = 0.0,
) -> dict[str, Any] | None:
    """Analyze constant-pH protonation trajectories declared in a replica manifest.

    Returns None for non-CpHMD runs. For CpHMD runs, returns a dict
    conforming to bms.md.cphmd-analysis.v1.
    """
    if max_points < 1:
        raise ValueError("max_points must be >= 1")
    if not (0.0 <= cutoff_deprot < cutoff_prot <= 1.0):
        raise ValueError("cutoffs must satisfy 0.0 <= cutoff_deprot < cutoff_prot <= 1.0")
    if not (0.0 <= discard_fraction <= 0.99):
        raise ValueError("discard_fraction must lie in [0.0, 0.99]")

    artifacts = manifest_data.get("artifacts")
    if not isinstance(artifacts, Mapping):
        return None

    has_fmm = isinstance(artifacts.get("cphmd_lambda_dat"), Mapping)
    coord_records: dict[int, Mapping[str, Any]] = {}
    for key, val in artifacts.items():
        if not isinstance(key, str) or not isinstance(val, Mapping):
            continue
        match = _COORD_KEY_RE.fullmatch(key)
        if match:
            coord_records[int(match.group(1))] = val
    has_phbuilder = bool(coord_records)

    if not has_fmm and not has_phbuilder:
        return None

    root = Path(manifest_path).resolve().parent
    sites_manifest: Mapping[str, Any] | None = None
    raw_sites_record = artifacts.get("cphmd_sites_manifest")
    if isinstance(raw_sites_record, Mapping):
        loaded = json.loads(_read_contained_artifact_text(root, raw_sites_record))
        if not isinstance(loaded, Mapping):
            raise ValueError("cphmd_sites_manifest must be a JSON object")
        sites_manifest = loaded

    preferred_backend = str(sites_manifest.get("backend", "")).strip().lower() if sites_manifest else ""
    if preferred_backend == "fmm" or (has_fmm and preferred_backend != "phbuilder"):
        return _analyze_fmm_replica(
            root,
            manifest_data,
            artifacts,
            sites_manifest,
            max_points=max_points,
            cutoff_deprot=cutoff_deprot,
            cutoff_prot=cutoff_prot,
            discard_fraction=discard_fraction,
        )
    return _analyze_phbuilder_replica(
        root,
        manifest_data,
        artifacts,
        sites_manifest,
        coord_records,
        max_points=max_points,
        cutoff_deprot=cutoff_deprot,
        cutoff_prot=cutoff_prot,
        discard_fraction=discard_fraction,
    )


def _hh_predict(ph: np.ndarray, pka: float, hill_n: float) -> np.ndarray:
    """Numerically stable Henderson-Hasselbalch protonated fraction S(pH) = 1 / (1 + 10^(n*(pH - pKa)))."""
    u = _LN10 * hill_n * (ph - pka)
    out = np.empty_like(u, dtype=np.float64)
    pos = u >= 0.0
    if np.any(pos):
        e = np.exp(-u[pos])
        out[pos] = e / (1.0 + e)
    if np.any(~pos):
        e = np.exp(u[~pos])
        out[~pos] = 1.0 / (1.0 + e)
    return out


def _lm_fit_hh(
    ph: np.ndarray,
    y: np.ndarray,
    *,
    free_hill: bool,
    pka_init: float,
    hill_init: float = 1.0,
    pka_bounds: tuple[float, float] = (-5.0, 20.0),
    hill_bounds: tuple[float, float] = (0.05, 10.0),
    max_iter: int = 250,
) -> tuple[np.ndarray, np.ndarray, float]:
    """Pure-NumPy damped Gauss-Newton (Levenberg-Marquardt) fitter for Henderson-Hasselbalch.

    Returns (theta, stderr, rss) where theta is [pka, hill_n] (if free_hill)
    or [pka] (if fixed hill_n == 1.0), and stderr contains Jacobian covariance
    standard errors (np.nan if rank-deficient or dof <= 0).
    """
    if free_hill:
        theta = np.array([
            float(np.clip(pka_init, pka_bounds[0], pka_bounds[1])),
            float(np.clip(hill_init, hill_bounds[0], hill_bounds[1])),
        ], dtype=np.float64)
        lower = np.array([pka_bounds[0], hill_bounds[0]], dtype=np.float64)
        upper = np.array([pka_bounds[1], hill_bounds[1]], dtype=np.float64)
    else:
        theta = np.array([float(np.clip(pka_init, pka_bounds[0], pka_bounds[1]))], dtype=np.float64)
        lower = np.array([pka_bounds[0]], dtype=np.float64)
        upper = np.array([pka_bounds[1]], dtype=np.float64)

    def eval_res_jac(params: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        pka_val = float(params[0])
        n_val = float(params[1]) if free_hill else 1.0
        pred = _hh_predict(ph, pka_val, n_val)
        res = pred - y
        s_term = pred * (1.0 - pred)
        d_pka = _LN10 * n_val * s_term
        if free_hill:
            d_n = -_LN10 * (ph - pka_val) * s_term
            jac = np.column_stack((d_pka, d_n))
        else:
            jac = d_pka[:, None]
        return res, jac

    res, jac = eval_res_jac(theta)
    rss = float(np.dot(res, res))
    damping = 1e-3
    p = theta.size

    for _ in range(max_iter):
        jtj = jac.T @ jac
        g = jac.T @ res
        diag = np.maximum(np.diag(jtj), 1e-8)
        lhs = jtj + damping * np.diag(diag)
        try:
            step = np.linalg.solve(lhs, -g)
        except np.linalg.LinAlgError:
            step = -np.linalg.pinv(lhs) @ g
        cand = np.clip(theta + step, lower, upper)
        actual_step = cand - theta
        if float(np.max(np.abs(actual_step))) < 1e-12:
            break
        cand_res, cand_jac = eval_res_jac(cand)
        cand_rss = float(np.dot(cand_res, cand_res))
        if cand_rss < rss:
            rel_improv = (rss - cand_rss) / max(rss, 1e-15)
            theta = cand
            res = cand_res
            jac = cand_jac
            rss = cand_rss
            damping = max(damping / 3.0, 1e-12)
            if float(np.max(np.abs(actual_step))) < 1e-10 and rel_improv < 1e-12:
                break
        else:
            damping = min(damping * 5.0, 1e12)
            if damping >= 1e12:
                break

    # Compute Jacobian covariance standard errors: Cov = (RSS / dof) * (J^T J)^(-1).
    m = int(ph.size)
    dof = m - p
    stderr = np.full(p, np.nan, dtype=np.float64)
    if dof > 0:
        jtj = jac.T @ jac
        try:
            svals = np.linalg.svd(jtj, compute_uv=False)
            if svals.size == p and svals[-1] > 1e-12 * max(float(svals[0]), 1.0):
                cov = (rss / dof) * np.linalg.inv(jtj)
                diag_cov = np.diag(cov)
                if np.all(np.isfinite(diag_cov)) and np.all(diag_cov >= -1e-15):
                    stderr = np.sqrt(np.maximum(diag_cov, 0.0))
        except np.linalg.LinAlgError:
            pass
    return theta, stderr, rss


def _initial_hh_guess(ph: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    order = np.argsort(ph)
    ph_s = ph[order]
    y_s = y[order]
    interior = (y_s > 0.02) & (y_s < 0.98)
    if int(np.count_nonzero(interior)) >= 2:
        x_in = ph_s[interior]
        logit = np.log10((1.0 - y_s[interior]) / y_s[interior])
        x_var = float(np.var(x_in))
        if x_var > 1e-12:
            slope = float(np.cov(x_in, logit, ddof=0)[0, 1] / x_var)
            intercept = float(np.mean(logit) - slope * np.mean(x_in))
            n0 = float(np.clip(slope if slope > 0.05 else 1.0, 0.2, 3.0))
            pka0 = float(-intercept / slope) if slope > 0.05 else float(np.mean(x_in))
            return float(np.clip(pka0, float(ph_s[0]) - 2.0, float(ph_s[-1]) + 2.0)), n0
    if int(np.count_nonzero(interior)) == 1:
        idx = int(np.flatnonzero(interior)[0])
        pka0 = float(ph_s[idx] - math.log10((1.0 - y_s[idx]) / y_s[idx]))
        return float(np.clip(pka0, float(ph_s[0]) - 2.0, float(ph_s[-1]) + 2.0)), 1.0
    for i in range(ph_s.size - 1):
        if (y_s[i] >= 0.5 >= y_s[i + 1]) or (y_s[i] <= 0.5 <= y_s[i + 1]):
            return float(0.5 * (ph_s[i] + ph_s[i + 1])), 1.0
    return float(0.5 * (ph_s[0] + ph_s[-1])), 1.0


def _empty_fit_result(status: str) -> dict[str, Any]:
    return {
        "pka": None,
        "pka_stderr": None,
        "hill_n": None,
        "hill_n_stderr": None,
        "pka_fixed_hill": None,
        "pka_fixed_hill_stderr": None,
        "r_squared": None,
        "fit_status": status,
    }


def fit_henderson_hasselbalch(
    points: Sequence[Mapping[str, Any] | Sequence[float]],
) -> dict[str, Any]:
    """Fit free-Hill and fixed-Hill (n=1) Henderson-Hasselbalch curves to titration points.

    Model: S(pH) = 1 / (1 + 10^(n * (pH - pKa))).
    Accepts dicts with ph and protonated_fraction or (ph, fraction) tuples.
    """
    ph_list: list[float] = []
    y_list: list[float] = []
    for item in points:
        if isinstance(item, Mapping):
            raw_ph = item.get("ph")
            raw_y = item.get("protonated_fraction")
        elif isinstance(item, Sequence) and len(item) >= 2:
            raw_ph, raw_y = item[0], item[1]
        else:
            continue
        if raw_ph is None or raw_y is None:
            continue
        try:
            ph_val = float(raw_ph)
            y_val = float(raw_y)
        except (TypeError, ValueError):
            continue
        if math.isfinite(ph_val) and math.isfinite(y_val):
            ph_list.append(ph_val)
            y_list.append(y_val)

    ph = np.asarray(ph_list, dtype=np.float64)
    y = np.asarray(y_list, dtype=np.float64)
    distinct_ph = np.unique(np.round(ph, 6)) if ph.size else np.empty(0)
    if ph.size < 3 or distinct_ph.size < 3:
        return _empty_fit_result("insufficient_points")

    ph_min = float(np.min(ph))
    ph_max = float(np.max(ph))
    y_min = float(np.min(y))
    y_max = float(np.max(y))

    if y_min >= 0.90 or y_max <= 0.10:
        return _empty_fit_result("monotonic_outside_range")

    ss_tot = float(np.sum((y - np.mean(y)) ** 2))
    if ss_tot <= 1e-12:
        return _empty_fit_result("failed")

    pka_guess, n_guess = _initial_hh_guess(ph, y)
    ph_mid = 0.5 * (ph_min + ph_max)

    best_free = _lm_fit_hh(ph, y, free_hill=True, pka_init=pka_guess, hill_init=n_guess)
    alt_free = _lm_fit_hh(ph, y, free_hill=True, pka_init=ph_mid, hill_init=1.0)
    if alt_free[2] < best_free[2]:
        best_free = alt_free

    theta_free, se_free, rss_free = best_free
    pka = float(theta_free[0])
    hill_n = float(theta_free[1])
    r_squared = float(1.0 - rss_free / ss_tot)

    if not (math.isfinite(pka) and math.isfinite(hill_n) and math.isfinite(r_squared)):
        return _empty_fit_result("failed")
    if pka < ph_min - 2.0 or pka > ph_max + 2.0:
        return _empty_fit_result("monotonic_outside_range")
    if r_squared <= 0.0:
        return _empty_fit_result("failed")

    best_fixed = _lm_fit_hh(ph, y, free_hill=False, pka_init=pka)
    alt_fixed = _lm_fit_hh(ph, y, free_hill=False, pka_init=ph_mid)
    if alt_fixed[2] < best_fixed[2]:
        best_fixed = alt_fixed
    theta_fixed, se_fixed, _ = best_fixed
    pka_fixed = float(theta_fixed[0])

    def _opt_finite(value: float) -> float | None:
        return float(value) if math.isfinite(value) else None

    return {
        "pka": pka,
        "pka_stderr": _opt_finite(float(se_free[0])),
        "hill_n": hill_n,
        "hill_n_stderr": _opt_finite(float(se_free[1])),
        "pka_fixed_hill": _opt_finite(pka_fixed),
        "pka_fixed_hill_stderr": _opt_finite(float(se_fixed[0])),
        "r_squared": r_squared,
        "fit_status": "fitted",
    }


def aggregate_cphmd_titration(
    replica_reports: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Aggregate per-replica constant-pH analyses into a multi-window titration report.

    Accepts either full bms.md.analysis.v1 replica reports (with constant_ph)
    or direct bms.md.cphmd-analysis.v1 dicts. Returns None if no constant-pH
    replica reports are present.
    """
    cphmd_entries: list[Mapping[str, Any]] = []
    for report in replica_reports:
        if not isinstance(report, Mapping):
            continue
        if report.get("status") == "failed":
            continue
        nested = report.get("constant_ph")
        if isinstance(nested, Mapping) and nested.get("schema") == CPHMD_ANALYSIS_SCHEMA:
            cphmd_entries.append(nested)
        elif report.get("schema") == CPHMD_ANALYSIS_SCHEMA:
            cphmd_entries.append(report)

    if not cphmd_entries:
        return None

    backends = {
        str(entry.get("backend"))
        for entry in cphmd_entries
        if entry.get("backend") in {"phbuilder", "fmm"}
    }
    backend: str | None = next(iter(backends)) if len(backends) == 1 else None

    all_phs: set[float] = set()
    site_meta: dict[int, dict[str, Any]] = {}
    site_obs: dict[int, dict[float, list[tuple[float, float | None]]]] = {}

    for entry in cphmd_entries:
        raw_ph = entry.get("ph")
        if raw_ph is None or isinstance(raw_ph, bool):
            continue
        ph_val = round(float(raw_ph), 4)
        if not math.isfinite(ph_val):
            continue
        all_phs.add(ph_val)
        sites = entry.get("sites")
        if not isinstance(sites, Sequence):
            continue
        for raw_site in sites:
            if not isinstance(raw_site, Mapping):
                continue
            s_idx = int(raw_site["site_index"])
            if s_idx not in site_meta:
                site_meta[s_idx] = {
                    "site_index": s_idx,
                    "label": str(raw_site.get("label") or f"site_{s_idx}"),
                    "resname": str(raw_site.get("resname") or "SITE"),
                    "resid": _normalize_resid(raw_site.get("resid")),
                    "chain": _normalize_chain(raw_site.get("chain")),
                }
                site_obs[s_idx] = {}
            frac = raw_site.get("protonated_fraction")
            if frac is None or isinstance(frac, bool):
                continue
            frac_val = float(frac)
            if not math.isfinite(frac_val):
                continue
            raw_sem = raw_site.get("block_sem")
            sem_val: float | None = None
            if raw_sem is not None and not isinstance(raw_sem, bool):
                candidate_sem = float(raw_sem)
                if math.isfinite(candidate_sem):
                    sem_val = candidate_sem
            site_obs[s_idx].setdefault(ph_val, []).append((frac_val, sem_val))

    ph_values = sorted(all_phs)
    site_results: list[dict[str, Any]] = []
    for s_idx in sorted(site_meta.keys()):
        meta = site_meta[s_idx]
        by_ph = site_obs[s_idx]
        points: list[dict[str, Any]] = []
        for ph_val in sorted(by_ph.keys()):
            obs = by_ph[ph_val]
            fracs = np.asarray([o[0] for o in obs], dtype=np.float64)
            n_rep = int(fracs.size)
            mean_frac = float(np.mean(fracs))
            if n_rep >= 2:
                sem: float | None = float(np.std(fracs, ddof=1) / math.sqrt(n_rep))
            else:
                sem = obs[0][1]
            points.append({
                "ph": ph_val,
                "protonated_fraction": mean_frac,
                "sem": sem,
                "n_replicates": n_rep,
            })
        fit = fit_henderson_hasselbalch(points)
        site_results.append({
            "site_index": meta["site_index"],
            "label": meta["label"],
            "resname": meta["resname"],
            "resid": meta["resid"],
            "chain": meta["chain"],
            **fit,
            "points": points,
        })

    if len(ph_values) < 3:
        status = "insufficient_windows"
    elif site_results and all(s["fit_status"] == "failed" for s in site_results):
        status = "failed"
    else:
        status = "completed"

    result = {
        "schema": CPHMD_TITRATION_SCHEMA,
        "status": status,
        "backend": backend,
        "ph_values": ph_values,
        "sites": site_results,
    }
    assert_finite_json(result)
    return result
