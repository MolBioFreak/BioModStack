"""On-demand native output reader for PyTorch Frustratometer.

Parses <stem>.done/FrustrationData/*, repair_map.tsv, source_residue_map.tsv,
repair.log, and run_receipt.json directly from disk without any SQLite cache.
"""
from __future__ import annotations

from array import array
import hashlib
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Iterable

from services.frustratometer.settings import (
    DIRECTORY,
    MODEL_ID,
    NATIVE_THRESHOLDS,
    RESULT_CONTRACT,
    classify_frustration_index,
)

_SD_EPSILON = 1e-8
_AA_ORDER = tuple("ACDEFGHIKLMNPQRSTVWY")
_AA_SET = frozenset(_AA_ORDER)
_SUMMARY_MODE_KEYS = ("singleresidue", "mutational", "configurational", "smooth")
MAX_TOOLKIT_SUMMARY_COLUMNS = 4900
_DIRECT_WELLTYPES = frozenset({"short", "long"})


class FrustratometerReadError(ValueError):
    """Raised when native PyTorch Frustratometer outputs are missing or invalid."""


def _safe_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        val = float(text)
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _safe_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _welltype_group(welltype: str | None) -> str:
    low = str(welltype or "").strip().lower()
    if low in _DIRECT_WELLTYPES:
        return "direct"
    if low in {"water-mediated", "water_mediated", "water"}:
        return "water_mediated"
    return low or "unknown"


def _owned_member(root: Path, relative: str | Path) -> Path:
    relative = Path(relative)
    if relative.is_absolute() or '..' in relative.parts:
        raise FrustratometerReadError("Invalid native artifact path")
    member = root / relative
    if member.resolve() != member:
        raise FrustratometerReadError("Native publication member is not an owned path")
    return member


def _resolve_layout(root: Path) -> dict[str, Any]:
    """Locate FrustrationData, prefix, repair_map, source_residue_map, and receipt."""
    base = Path(root).resolve()
    if not base.exists() or not base.is_dir():
        raise FrustratometerReadError(f"Frustratometer output directory does not exist: {base}")

    pkg_dir: Path | None = None
    receipt: dict[str, Any] | None = None
    done_dir: Path | None = None
    fd_dir: Path | None = None
    source_map_path: Path | None = None

    if (base / DIRECTORY).is_dir():
        pkg_dir = _owned_member(base, DIRECTORY)
    elif (base / "run_receipt.json").is_file():
        pkg_dir = base
    elif base.name == "FrustrationData":
        fd_dir = base
        done_dir = base.parent
        pkg_dir = done_dir.parent
    elif (base / "FrustrationData").is_dir():
        done_dir = base
        fd_dir = base / "FrustrationData"
        pkg_dir = base.parent
    else:
        done_candidates = sorted(p for p in base.iterdir() if p.is_dir() and p.name.endswith(".done"))
        if len(done_candidates) == 1:
            pkg_dir = base
            done_dir = done_candidates[0]
            fd_dir = done_dir / "FrustrationData"

    if pkg_dir is not None and (pkg_dir / "run_receipt.json").is_file():
        try:
            receipt = json.loads(_owned_member(pkg_dir, "run_receipt.json").read_text(encoding="utf-8"))
            if not isinstance(receipt, dict):
                raise FrustratometerReadError("Invalid run_receipt.json")
        except (OSError, json.JSONDecodeError) as exc:
            raise FrustratometerReadError(f"Invalid run_receipt.json: {exc}") from exc
        if done_dir is None and receipt.get("done_dir"):
            cand = _owned_member(pkg_dir, str(receipt["done_dir"]))
            if cand.is_dir():
                done_dir = cand
        if fd_dir is None and receipt.get("frustration_data_dir"):
            cand = _owned_member(pkg_dir, str(receipt["frustration_data_dir"]))
            if cand.is_dir():
                fd_dir = cand
        if receipt.get("source_residue_map"):
            cand = _owned_member(pkg_dir, str(receipt["source_residue_map"]))
            if cand.is_file():
                source_map_path = cand

    if fd_dir is None and pkg_dir is not None:
        done_candidates = sorted(p for p in pkg_dir.iterdir() if p.is_dir() and p.name.endswith(".done"))
        if len(done_candidates) == 1:
            done_dir = done_candidates[0]
            fd_dir = done_dir / "FrustrationData"

    if fd_dir is None or not fd_dir.is_dir():
        raise FrustratometerReadError(f"Could not locate FrustrationData directory under {base}")

    _owned_member(pkg_dir, fd_dir.relative_to(pkg_dir))

    if source_map_path is None:
        for cand_parent in (pkg_dir, done_dir, fd_dir):
            if cand_parent is None:
                continue
            cand = cand_parent / "source_residue_map.tsv"
            if cand.is_file():
                source_map_path = _owned_member(pkg_dir, cand.relative_to(pkg_dir))
                break

    prefix: str | None = None
    repair_maps = sorted(fd_dir.glob("*.repair_map.tsv"))
    if repair_maps:
        prefix = repair_maps[0].name[:-len(".repair_map.tsv")]
    else:
        for suffix in ("_singleresidue", "_mutational", "_configurational", "_smooth"):
            matches = sorted(fd_dir.glob(f"*{suffix}"))
            if matches:
                prefix = matches[0].name[:-len(suffix)]
                break
    if not prefix:
        raise FrustratometerReadError(f"No PyTorch Frustratometer native outputs found in {fd_dir}")

    return {
        "pkg_dir": pkg_dir or fd_dir,
        "done_dir": done_dir or fd_dir.parent,
        "fd_dir": fd_dir,
        "prefix": prefix,
        "receipt": receipt,
        "source_map_path": source_map_path,
    }


def _file_path(layout: dict[str, Any], suffix: str) -> Path | None:
    cand = layout["fd_dir"] / f"{layout['prefix']}{suffix}"
    return _owned_member(layout["fd_dir"], cand.name) if cand.is_file() else None


def _load_source_residue_map(path: Path | None) -> dict[int, dict[str, Any]]:
    if path is None or not path.is_file():
        return {}
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return {}
    header = lines[0].split("\t")
    idx_map = {name.strip(): i for i, name in enumerate(header)}
    required = {"orig_idx", "auth_asym_id", "auth_seq_id"}
    if not required.issubset(idx_map):
        raise FrustratometerReadError(f"Invalid source_residue_map.tsv header in {path}")
    out: dict[int, dict[str, Any]] = {}
    for line in lines[1:]:
        if not line.strip():
            continue
        parts = line.split("\t")

        def _col(name: str) -> str:
            pos = idx_map.get(name)
            return parts[pos].strip() if pos is not None and pos < len(parts) else ""

        orig_idx = _safe_int(_col("orig_idx"))
        if orig_idx is None:
            continue
        ins = _col("ins_code")
        if ins in {".", "?"}:
            ins = ""
        out[orig_idx] = {
            "orig_idx": orig_idx,
            "auth_chain": _col("auth_asym_id"),
            "auth_seq": _safe_int(_col("auth_seq_id")),
            "ins_code": ins,
            "label_chain": _col("label_asym_id") or None,
            "label_seq": _safe_int(_col("label_seq_id")),
            "res_name": _col("res_name") or None,
        }
    return out


_RES_TOKEN_RE = re.compile(r"^(-?\d+)([A-Za-z]?)$")


def _parse_res_token(raw: str | None) -> tuple[int | None, str]:
    if raw is None:
        return None, ""
    text = str(raw).strip()
    if not text or text.lower() in {"nan", "none", "null", ".", "?"}:
        return None, ""
    m = _RES_TOKEN_RE.match(text)
    if m:
        return int(m.group(1)), m.group(2)
    val = _safe_int(text)
    return val, ""


def _load_repair_map(layout: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    source_map = _load_source_residue_map(layout["source_map_path"])
    rm_path = _file_path(layout, ".repair_map.tsv")
    by_res_idx: dict[tuple[str, int], dict[str, Any]] = {}
    by_pdb_auth: dict[tuple[str, int], list[dict[str, Any]]] = {}
    by_pdb_auth_ins: dict[tuple[str, int, str], dict[str, Any]] = {}
    all_rows: list[dict[str, Any]] = []
    has_raw_auth_seq = False
    if rm_path is not None:
        lines = rm_path.read_text(encoding="utf-8").splitlines()
        if lines:
            header = lines[0].split("	")
            idx_map = {name.strip(): i for i, name in enumerate(header)}
            for line in lines[1:]:
                if not line.strip():
                    continue
                parts = line.split("	")

                def _col(name: str) -> str:
                    pos = idx_map.get(name)
                    return parts[pos].strip() if pos is not None and pos < len(parts) else ""

                new_idx = _safe_int(_col("new_idx"))
                orig_idx = _safe_int(_col("orig_idx"))
                chain = _col("chain")
                res_idx = _safe_int(_col("res_idx"))
                raw_auth_seq = _safe_int(_col("auth_seq"))
                raw_ins_code = _col("ins_code")
                if raw_ins_code in {".", "?"}:
                    raw_ins_code = ""
                if raw_auth_seq is not None:
                    has_raw_auth_seq = True
                auth_seq = raw_auth_seq
                ins_code = raw_ins_code
                status = _col("status") or "original"
                auth_chain = chain
                label_chain: str | None = None
                label_seq: int | None = None
                if orig_idx is not None and orig_idx in source_map:
                    src_row = source_map[orig_idx]
                    if src_row.get("auth_chain"):
                        auth_chain = src_row["auth_chain"]
                    if auth_seq is None and src_row.get("auth_seq") is not None:
                        auth_seq = src_row["auth_seq"]
                    if not ins_code and src_row.get("ins_code"):
                        ins_code = src_row["ins_code"]
                    label_chain = src_row.get("label_chain")
                    label_seq = src_row.get("label_seq")
                is_observed = status == "original"
                entry = {
                    "new_idx": new_idx,
                    "orig_idx": orig_idx,
                    "chain": chain,
                    "res_idx": res_idx,
                    "auth_chain": auth_chain,
                    "auth_seq": auth_seq if is_observed else None,
                    "ins_code": ins_code if is_observed else "",
                    "label_chain": label_chain if is_observed else None,
                    "label_seq": label_seq if is_observed else None,
                    "status": status,
                    "is_observed": is_observed,
                    "_raw_auth_seq": raw_auth_seq,
                    "_raw_ins_code": raw_ins_code,
                }
                all_rows.append(entry)
                if res_idx is not None and chain:
                    by_res_idx[(chain, res_idx)] = entry
                if raw_auth_seq is not None and chain:
                    by_pdb_auth.setdefault((chain, raw_auth_seq), []).append(entry)
                    by_pdb_auth_ins.setdefault((chain, raw_auth_seq, raw_ins_code), entry)
    prefix_lower = str(layout.get("prefix") or "").lower()
    pdb_auth_mode = has_raw_auth_seq and (prefix_lower.endswith(".pdb") or not prefix_lower.endswith(".cif"))
    if pdb_auth_mode:
        sample_keys: list[tuple[str, int]] = []
        for suffix, min_cols, r_col, c_col in (
            ("_singleresidue", 8, "Res", "ChainRes"),
            ("_singleresidue_mutations", 7, "Res", "ChainRes"),
            ("_mutational_5adens", 9, "Res", "ChainRes"),
            ("_mutational", 14, "Res1", "ChainRes1"),
        ):
            sp = _file_path(layout, suffix)
            if sp is None:
                continue
            slines = sp.read_text(encoding="utf-8").splitlines()
            if len(slines) <= 1:
                continue
            hdr = {name: idx for idx, name in enumerate(slines[0].split())}
            ri = hdr.get(r_col, 0)
            ci = hdr.get(c_col, 1)
            for sl in slines[1:200]:
                sparts = sl.split()
                if len(sparts) < min_cols:
                    continue
                rn, _ = _parse_res_token(sparts[ri])
                if rn is not None:
                    sample_keys.append((sparts[ci], rn))
            if sample_keys:
                break
        if sample_keys:
            auth_hits = sum(1 for k in sample_keys if k in by_pdb_auth)
            res_idx_hits = sum(1 for k in sample_keys if k in by_res_idx)
            if res_idx_hits > auth_hits:
                pdb_auth_mode = False
    repair_index = {
        "by_res_idx": by_res_idx,
        "by_pdb_auth": by_pdb_auth,
        "by_pdb_auth_ins": by_pdb_auth_ins,
        "pdb_auth_mode": pdb_auth_mode,
    }
    return repair_index, all_rows


def _format_residue_identity(
    chain: str,
    fallback_res_num: int,
    mapped: dict[str, Any] | None,
) -> dict[str, Any]:
    if mapped is None:
        return {
            "chain": chain,
            "res_idx": fallback_res_num,
            "auth_chain": chain,
            "auth_seq": None,
            "ins_code": "",
            "label_chain": None,
            "label_seq": None,
            "status": "unmapped",
            "is_observed": False,
            "label": f"{chain}:[unmapped:{fallback_res_num}]",
        }
    res_idx = mapped["res_idx"] if mapped.get("res_idx") is not None else fallback_res_num
    auth_chain = mapped["auth_chain"] or chain
    auth_seq = mapped["auth_seq"]
    ins_code = mapped["ins_code"] or ""
    is_observed = bool(mapped["is_observed"])
    status = str(mapped["status"])
    if is_observed and auth_seq is not None:
        label = f"{auth_chain}:{auth_seq}{ins_code}"
    elif not is_observed:
        label = f"{auth_chain}:[{status}:{res_idx}]"
    else:
        label = f"{auth_chain}:{res_idx}"
    return {
        "chain": chain,
        "res_idx": res_idx,
        "auth_chain": auth_chain,
        "auth_seq": auth_seq,
        "ins_code": ins_code,
        "label_chain": mapped.get("label_chain"),
        "label_seq": mapped.get("label_seq"),
        "status": status,
        "is_observed": is_observed,
        "label": label,
    }


def _resolve_residue_identity(
    chain: str,
    res_num: int,
    repair_index: dict[str, Any],
    *,
    ins_code: str = "",
    occurrence: int | None = None,
    aa: str | None = None,
    density_res: float | None = None,
    sr_lookup: dict[tuple[str, int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if "by_res_idx" not in repair_index:
        return _format_residue_identity(chain, res_num, repair_index.get((chain, res_num)))

    by_res_idx = repair_index["by_res_idx"]
    if not repair_index["pdb_auth_mode"]:
        return _format_residue_identity(chain, res_num, by_res_idx.get((chain, res_num)))

    by_pdb_auth_ins = repair_index["by_pdb_auth_ins"]
    by_pdb_auth = repair_index["by_pdb_auth"]

    if ins_code:
        exact = by_pdb_auth_ins.get((chain, res_num, ins_code))
        if exact is not None:
            return _format_residue_identity(chain, res_num, exact)

    cands = by_pdb_auth.get((chain, res_num), [])
    if not cands:
        cand_by_idx = by_res_idx.get((chain, res_num))
        if cand_by_idx is not None and cand_by_idx.get("_raw_auth_seq") is None:
            return _format_residue_identity(chain, res_num, cand_by_idx)
        return _format_residue_identity(chain, res_num, None)

    if len(cands) == 1:
        return _format_residue_identity(chain, res_num, cands[0])

    active_cands = [c for c in cands if c.get("status") != "excluded"] or cands
    if len(active_cands) == 1:
        return _format_residue_identity(chain, res_num, active_cands[0])

    if occurrence is not None:
        if 0 <= occurrence < len(active_cands):
            return _format_residue_identity(chain, res_num, active_cands[occurrence])
        exact_blank = by_pdb_auth_ins.get((chain, res_num, ""))
        return _format_residue_identity(chain, res_num, exact_blank or active_cands[-1])

    if sr_lookup and (aa is not None or density_res is not None):
        scored: list[tuple[tuple[int, float], dict[str, Any]]] = []
        for cand in active_cands:
            sr_row = sr_lookup.get((chain, cand["res_idx"]))
            if sr_row is None:
                continue
            aa_miss = 0 if (aa is None or sr_row.get("aa") == aa) else 1
            d_val = sr_row.get("density_res")
            d_diff = abs(float(d_val) - float(density_res)) if (density_res is not None and d_val is not None) else 0.0
            scored.append(((aa_miss, d_diff), cand))
        if scored:
            scored.sort(key=lambda item: item[0])
            return _format_residue_identity(chain, res_num, scored[0][1])

    exact_blank = by_pdb_auth_ins.get((chain, res_num, ""))
    return _format_residue_identity(chain, res_num, exact_blank or active_cands[0])


def _parse_repair_log(layout: dict[str, Any], repair_rows: list[dict[str, Any]]) -> dict[str, Any]:
    log_path = _file_path(layout, ".repair.log")
    lines: list[str] = []
    if log_path is not None:
        lines = [l.rstrip() for l in log_path.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
    status_counts: dict[str, int] = {}
    for row in repair_rows:
        st = str(row.get("status") or "original")
        status_counts[st] = status_counts.get(st, 0) + 1
    return {
        "present": log_path is not None or bool(repair_rows),
        "has_source_residue_map": layout["source_map_path"] is not None,
        "total_mapped_residues": len(repair_rows),
        "status_counts": status_counts,
        "gap_inserted_count": status_counts.get("gap_inserted", 0),
        "excluded_count": status_counts.get("excluded", 0),
        "log_lines": lines,
    }


def _parse_singleresidue(
    layout: dict[str, Any],
    repair_index: dict[str, Any],
) -> list[dict[str, Any]]:
    path = _file_path(layout, "_singleresidue")
    if path is None:
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return []
    header = lines[0].split()
    col = {name: i for i, name in enumerate(header)}
    out: list[dict[str, Any]] = []
    seen_counts: dict[tuple[str, int], int] = {}
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 8:
            continue
        res_num, ins_tok = _parse_res_token(parts[col.get("Res", 0)])
        chain = parts[col.get("ChainRes", 1)]
        if res_num is None:
            continue
        occ = None
        if not ins_tok:
            occ = seen_counts.get((chain, res_num), 0)
            seen_counts[(chain, res_num)] = occ + 1
        ident = _resolve_residue_identity(
            chain, res_num, repair_index, ins_code=ins_tok, occurrence=occ
        )
        frst_index = _safe_float(parts[col.get("FrstIndex", 7)])
        effective_index = frst_index if ident["is_observed"] else None
        frst_state = classify_frustration_index("singleresidue", effective_index)
        out.append({
            **ident,
            "aa": parts[col.get("AA", 3)],
            "density_res": _safe_float(parts[col.get("DensityRes", 2)]),
            "native_energy": _safe_float(parts[col.get("NativeEnergy", 4)]),
            "decoy_energy": _safe_float(parts[col.get("DecoyEnergy", 5)]),
            "sd_energy": _safe_float(parts[col.get("SDEnergy", 6)]),
            "frst_index": effective_index,
            "raw_frst_index": frst_index,
            "frst_state": frst_state,
        })
    return out


def _parse_5adens(
    layout: dict[str, Any],
    mode: str,
    repair_index: dict[str, Any],
) -> list[dict[str, Any]]:
    if mode not in ("mutational", "configurational"):
        return []
    path = _file_path(layout, f"_{mode}_5adens")
    if path is None:
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return []
    header = lines[0].split()
    col = {name: i for i, name in enumerate(header)}
    out: list[dict[str, Any]] = []
    seen_counts: dict[tuple[str, int], int] = {}
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 9:
            continue
        res_num, ins_tok = _parse_res_token(parts[col.get("Res", 0)])
        chain = parts[col.get("ChainRes", 1)]
        if res_num is None:
            continue
        occ = None
        if not ins_tok:
            occ = seen_counts.get((chain, res_num), 0)
            seen_counts[(chain, res_num)] = occ + 1
        ident = _resolve_residue_identity(
            chain, res_num, repair_index, ins_code=ins_tok, occurrence=occ
        )
        out.append({
            **ident,
            "mode": mode,
            "total": _safe_int(parts[col.get("Total", 2)]) or 0,
            "n_highly": _safe_int(parts[col.get("nHighlyFrst", 3)]) or 0,
            "n_neutral": _safe_int(parts[col.get("nNeutrallyFrst", 4)]) or 0,
            "n_minimally": _safe_int(parts[col.get("nMinimallyFrst", 5)]) or 0,
            "rel_highly": _safe_float(parts[col.get("relHighlyFrustrated", 6)]),
            "rel_neutral": _safe_float(parts[col.get("relNeutralFrustrated", 7)]),
            "rel_minimally": _safe_float(parts[col.get("relMinimallyFrustrated", 8)]),
        })
    return out


def _parse_contacts(
    layout: dict[str, Any],
    mode: str,
    repair_index: dict[str, Any],
    sr_lookup: dict[tuple[str, int], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    if mode not in ("mutational", "configurational", "smooth"):
        raise FrustratometerReadError(f"Unsupported contact frustration mode: {mode!r}")
    path = _file_path(layout, f"_{mode}")
    if path is None:
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return []
    if sr_lookup is None and isinstance(repair_index, dict) and repair_index.get("pdb_auth_mode"):
        has_dups = any(len(v) > 1 for v in repair_index.get("by_pdb_auth", {}).values())
        if has_dups:
            sr_rows = _parse_singleresidue(layout, repair_index)
            sr_lookup = {(r["chain"], r["res_idx"]): r for r in sr_rows}
    header = lines[0].split()
    col = {name: i for i, name in enumerate(header)}
    out: list[dict[str, Any]] = []
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 14:
            continue
        raw_r1 = parts[col.get("Res1", 0)]
        raw_r2 = parts[col.get("Res2", 1)]
        res1_num, ins1 = _parse_res_token(raw_r1)
        res2_num, ins2 = _parse_res_token(raw_r2)
        ch1 = parts[col.get("ChainRes1", 2)]
        ch2 = parts[col.get("ChainRes2", 3)]
        if res1_num is None or res2_num is None:
            continue
        density_res1 = _safe_float(parts[col.get("DensityRes1", 4)])
        density_res2 = _safe_float(parts[col.get("DensityRes2", 5)])
        aa1 = parts[col.get("AA1", 6)]
        aa2 = parts[col.get("AA2", 7)]
        id1 = _resolve_residue_identity(
            ch1, res1_num, repair_index, ins_code=ins1, aa=aa1, density_res=density_res1, sr_lookup=sr_lookup
        )
        id2 = _resolve_residue_identity(
            ch2, res2_num, repair_index, ins_code=ins2, aa=aa2, density_res=density_res2, sr_lookup=sr_lookup
        )
        frst_index = _safe_float(parts[col.get("FrstIndex", 11)])
        welltype = parts[col.get("Welltype", 12)]
        raw_state = parts[col.get("FrstState", 13)]
        both_observed = bool(id1["is_observed"] and id2["is_observed"])
        effective_index = frst_index if both_observed else None
        frst_state = classify_frustration_index(mode, effective_index)
        out.append({
            "mode": mode,
            "res1": id1["res_idx"],
            "res2": id2["res_idx"],
            "raw_res1": raw_r1,
            "raw_res2": raw_r2,
            "chain1": ch1,
            "chain2": ch2,
            "residue1": id1,
            "residue2": id2,
            "density_res1": density_res1,
            "density_res2": density_res2,
            "aa1": aa1,
            "aa2": aa2,
            "native_energy": _safe_float(parts[col.get("NativeEnergy", 8)]),
            "decoy_energy": _safe_float(parts[col.get("DecoyEnergy", 9)]),
            "sd_energy": _safe_float(parts[col.get("SDEnergy", 10)]),
            "frst_index": effective_index,
            "raw_frst_index": frst_index,
            "welltype": welltype,
            "welltype_group": _welltype_group(welltype),
            "frst_state": frst_state,
            "native_frst_state": raw_state,
            "is_observed": both_observed,
        })
    return out


def _round_opt(val: Any) -> float | None:
    if val is None or isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    fval = float(val)
    return round(fval, 6) if math.isfinite(fval) else None


def _summarize_counts(rows: Iterable[dict[str, Any]]) -> tuple[dict[str, Any], list[float]]:
    row_list = list(rows)
    scores = [float(r['frst_index']) for r in row_list if r.get('frst_index') is not None]
    highly = sum(1 for r in row_list if r.get('frst_state') == 'highly')
    neutral = sum(1 for r in row_list if r.get('frst_state') == 'neutral')
    minimally = sum(1 for r in row_list if r.get('frst_state') == 'minimally')
    scored = highly + neutral + minimally
    unavailable = len(row_list) - scored
    return ({
        'total': len(row_list),
        'scored': scored,
        'unavailable': unavailable,
        'highly_count': highly,
        'neutral_count': neutral,
        'minimally_count': minimally,
        'highly_fraction': round(highly / scored, 6) if scored else 0.0,
        'neutral_fraction': round(neutral / scored, 6) if scored else 0.0,
        'minimally_fraction': round(minimally / scored, 6) if scored else 0.0,
        'mean_frst_index': None,
        'median_frst_index': None,
        'std_frst_index': None,
        'min_frst_index': None,
        'max_frst_index': None,
        'q1_frst_index': None,
        'q3_frst_index': None,
        'iqr_frst_index': None,
        'histogram': None,
    }, scores)


def _extract_singleresidue_mutation_columns(
    layout: dict[str, Any],
    repair_by_key: dict[str, Any],
) -> tuple[bool, dict[str, list[float]], dict[str, list[float]], int]:
    path = _file_path(layout, "_singleresidue_mutations")
    if path is None:
        return False, {}, {}, 0
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return True, {}, {}, 0
    header = lines[0].split()
    col = {name: i for i, name in enumerate(header)}
    i_res = col.get("Res", 0)
    i_chain = col.get("ChainRes", 1)
    i_aa_nat = col.get("AA_native", 2)
    i_aa_mut = col.get("AA_mutant", 3)
    i_frst = col.get("FrstIndex", 6)
    aa_buckets: dict[str, list[float]] = {aa: [] for aa in _AA_ORDER}
    res_alt_buckets: dict[tuple[str, int], list[float]] = {}
    observed_residues: set[tuple[str, int]] = set()
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 7:
            continue
        r_num, r_ins = _parse_res_token(parts[i_res])
        ch = parts[i_chain]
        if r_num is None:
            continue
        ident = _resolve_residue_identity(ch, r_num, repair_by_key, ins_code=r_ins)
        if not ident["is_observed"]:
            continue
        frst_index = _safe_float(parts[i_frst])
        if frst_index is None:
            continue
        aa_native = parts[i_aa_nat].strip().upper()
        aa_mutant = parts[i_aa_mut].strip().upper()
        res_tuple = (str(ident["chain"]), int(ident["res_idx"]))
        observed_residues.add(res_tuple)
        if aa_mutant in _AA_SET:
            aa_buckets[aa_mutant].append(frst_index)
        if aa_mutant != aa_native:
            res_alt_buckets.setdefault(res_tuple, []).append(frst_index)
    if not observed_residues:
        return True, {}, {}, 0
    aa_cols = {f"aa:{aa}": aa_buckets[aa] for aa in _AA_ORDER}
    res_alt_cols = {
        f"res_alt:{ch}:{idx}": vals
        for (ch, idx), vals in sorted(res_alt_buckets.items())
        if vals
    }
    return True, aa_cols, res_alt_cols, len(observed_residues)


def _hash_summary_columns(cols: dict[str, list[float]]) -> str:
    hasher = hashlib.sha256()
    for key in sorted(cols):
        vals = [0.0 if v == 0.0 else float(v) for v in cols[key]]
        hasher.update(key.encode("utf-8"))
        hasher.update(bytes([0]))
        hasher.update(len(vals).to_bytes(8, "little"))
        arr = array("d", vals)
        if sys.byteorder != "little":
            arr.byteswap()
        hasher.update(arr.tobytes())
    return hasher.hexdigest()


def extract_summary_columns(root: Path) -> tuple[dict[str, list[float]], str, dict[str, Any]]:
    layout = _resolve_layout(root)
    rm, _ = _load_repair_map(layout)
    cols: dict[str, list[float]] = {}
    sr = _parse_singleresidue(layout, rm)
    if sr:
        v = [float(r["frst_index"]) for r in sr if r.get("frst_index") is not None and math.isfinite(float(r["frst_index"]))]
        if v:
            cols["singleresidue"] = v
    for m in ("mutational", "configurational", "smooth"):
        cr = _parse_contacts(layout, m, rm)
        if cr:
            v = [float(r["frst_index"]) for r in cr if r.get("frst_index") is not None and math.isfinite(float(r["frst_index"]))]
            if v:
                cols[m] = v
    mode_keys = sorted(cols.keys())
    mode_count = len(mode_keys)
    has_mut_scan, aa_cols, res_alt_cols, observed_residue_count = _extract_singleresidue_mutation_columns(layout, rm)
    res_alt_truncated = False
    if has_mut_scan and observed_residue_count > 0:
        cols.update(aa_cols)
        if mode_count + len(_AA_ORDER) + observed_residue_count <= MAX_TOOLKIT_SUMMARY_COLUMNS:
            cols.update(res_alt_cols)
        else:
            res_alt_truncated = True
    rec = layout["receipt"] or {}
    arts = list_native_artifacts(root)
    sp = {
        "prefix": layout["prefix"],
        "receipt_artifacts": rec.get("artifacts"),
        "artifacts": [{"relative_path": i["relative_path"], "size_bytes": i["size_bytes"]} for i in arts],
        "column_keys": sorted(cols.keys()),
        "column_digest": _hash_summary_columns(cols),
        "per_residue_alternatives_truncated": res_alt_truncated,
    }
    sig = hashlib.sha256(json.dumps(sp, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    meta = {
        "modes": mode_keys,
        "has_singleresidue_mutations": has_mut_scan,
        "observed_residue_count": observed_residue_count,
        "per_residue_alternatives_truncated": res_alt_truncated,
    }
    return cols, sig, meta


def extract_mode_scores(root: Path) -> tuple[dict[str, list[float]], str]:
    cols, sig, _meta = extract_summary_columns(root)
    return cols, sig


def _safe_toolkit_count(val: Any) -> int:
    if val is None or isinstance(val, bool) or not isinstance(val, (int, float)):
        return 0
    fval = float(val)
    return int(fval) if math.isfinite(fval) and fval >= 0 else 0


def _project_toolkit_histogram(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    re_raw = raw.get("edges") if raw.get("edges") is not None else raw.get("bin_edges")
    edges = [float(x) for x in (re_raw or [])]
    counts = [int(x) for x in (raw.get("counts") or [])]
    return {"edges": edges, "bin_edges": edges, "counts": counts}


def _project_toolkit_stat_block(col: dict[str, Any], *, include_histogram: bool) -> dict[str, Any]:
    block: dict[str, Any] = {
        "count": _safe_toolkit_count(col.get("count")),
        "mean": _round_opt(col.get("mean")),
        "median": _round_opt(col.get("median")),
        "std": _round_opt(col.get("std")),
        "min": _round_opt(col.get("min")),
        "max": _round_opt(col.get("max")),
        "q1": _round_opt(col.get("q1")),
        "q3": _round_opt(col.get("q3")),
        "iqr": _round_opt(col.get("iqr")),
    }
    if include_histogram:
        block["histogram"] = _project_toolkit_histogram(col.get("histogram"))
    return block


def apply_toolkit_summary_outputs(
    summary,
    raw_outputs,
    *,
    stats_status,
    stats_run=None,
    stats_unavailable_reason=None,
    stale=False,
    analysis_run_id=None,
    histogram_bins=20,
    shared_bins=False,
    per_residue_alternatives_truncated: bool | None = None,
):
    bins = max(2, min(200, int(histogram_bins)))
    shared = bool(shared_bins)
    ms = summary.get("mode_summaries") or {}
    oc = raw_outputs.get("columns") if isinstance(raw_outputs, dict) else None
    if isinstance(oc, dict):
        for m, col in oc.items():
            if m not in ms or not isinstance(col, dict):
                continue
            t = ms[m]
            for k in ("mean", "median", "std", "min", "max", "q1", "q3", "iqr"):
                t[f"{k}_frst_index"] = _round_opt(col.get(k))
            hist = _project_toolkit_histogram(col.get("histogram"))
            if hist is not None:
                t["histogram"] = hist

    has_mut_scan = bool((summary.get("available_scans") or {}).get("singleresidue_mutations"))
    mutation_scan_statistics: dict[str, Any] | None = None
    if has_mut_scan and isinstance(oc, dict):
        per_amino_acid: dict[str, dict[str, Any]] = {}
        for aa in _AA_ORDER:
            col = oc.get(f"aa:{aa}")
            if isinstance(col, dict):
                per_amino_acid[aa] = _project_toolkit_stat_block(col, include_histogram=True)
        per_residue_alternatives: dict[str, dict[str, Any]] = {}
        for key, col in oc.items():
            if not isinstance(key, str) or not key.startswith("res_alt:") or not isinstance(col, dict):
                continue
            res_key = key[len("res_alt:"):]
            if res_key:
                per_residue_alternatives[res_key] = _project_toolkit_stat_block(col, include_histogram=False)
        if per_amino_acid or per_residue_alternatives:
            if per_residue_alternatives_truncated is not None:
                truncated = bool(per_residue_alternatives_truncated)
            elif per_residue_alternatives:
                truncated = False
            else:
                mode_count = max(
                    sum(1 for m in _SUMMARY_MODE_KEYS if m in ms and int((ms[m] or {}).get("scored") or 0) > 0),
                    sum(1 for m in _SUMMARY_MODE_KEYS if m in oc),
                )
                sr_scored = int((ms.get("singleresidue") or {}).get("scored") or 0)
                aa_max_count = max((int(v.get("count") or 0) for v in per_amino_acid.values()), default=0)
                observed_count = max(sr_scored, aa_max_count)
                truncated = (mode_count + len(_AA_ORDER) + observed_count) > MAX_TOOLKIT_SUMMARY_COLUMNS
            mutation_scan_statistics = {
                "per_amino_acid": per_amino_acid,
                "per_residue_alternatives": per_residue_alternatives,
                "per_residue_alternatives_truncated": truncated,
            }

    summary.update({
        "stats_status": stats_status,
        "stats_unavailable_reason": stats_unavailable_reason,
        "stats_run": stats_run,
        "stale": bool(stale),
        "analysis_run_id": analysis_run_id,
        "histogram_bins": bins,
        "shared_bins": shared,
        "mutation_scan_statistics": mutation_scan_statistics,
    })
    return summary

def list_native_artifacts(root: Path) -> list[dict[str, Any]]:
    layout = _resolve_layout(root)
    pkg_dir: Path = layout["pkg_dir"]
    items: list[dict[str, Any]] = []
    for path in sorted(p for p in pkg_dir.rglob("*") if not p.is_symlink() and p.is_file()):
        rel = path.relative_to(pkg_dir).as_posix()
        items.append({
            "relative_path": rel,
            "name": path.name,
            "size_bytes": path.stat().st_size,
        })
    return items


def resolve_native_artifact_path(root: Path, relative_path: str) -> Path:
    layout = _resolve_layout(root)
    pkg_dir: Path = layout["pkg_dir"].resolve()
    candidate = _owned_member(pkg_dir, relative_path)
    if not candidate.is_file():
        raise FrustratometerReadError(f"Native artifact not found: {relative_path}")
    return candidate


def resolve_structure_path(root: Path) -> Path:
    layout = _resolve_layout(root)
    fd_dir: Path = layout["fd_dir"]
    prefix: str = layout["prefix"]
    direct = fd_dir / prefix
    if direct.is_file():
        return _owned_member(fd_dir, direct.name)
    for ext in (".pdb", ".cif"):
        matches = sorted(fd_dir.glob(f"*{ext}"))
        if matches:
            return _owned_member(fd_dir, matches[0].name)
    raise FrustratometerReadError(f"No repaired structure file found in {fd_dir}")


def read_summary(root: Path, *, hotspot_limit: int = 20) -> dict[str, Any]:
    layout = _resolve_layout(root)
    repair_by_key, repair_rows = _load_repair_map(layout)
    repair_info = _parse_repair_log(layout, repair_rows)
    available_modes: list[str] = []
    mode_summaries: dict[str, dict[str, Any]] = {}
    mode_scores: dict[str, list[float]] = {}
    chains_seen: list[str] = []

    def _note_chain(ch: str) -> None:
        if ch and ch not in chains_seen:
            chains_seen.append(ch)

    sr_rows = _parse_singleresidue(layout, repair_by_key)
    hotspots: list[dict[str, Any]] = []
    if sr_rows:
        available_modes.append('singleresidue')
        sr_summary, sr_scores = _summarize_counts(sr_rows)
        mode_summaries['singleresidue'] = sr_summary
        mode_scores['singleresidue'] = sr_scores
        for r in sr_rows:
            _note_chain(r['auth_chain'])
        scored_sr = [r for r in sr_rows if r.get('frst_index') is not None]
        scored_sr.sort(key=lambda r: float(r['frst_index']))
        hotspots = scored_sr[: max(1, hotspot_limit)]

    for mode in ('mutational', 'configurational', 'smooth'):
        c_rows = _parse_contacts(layout, mode, repair_by_key)
        if c_rows:
            available_modes.append(mode)
            summary, c_scores = _summarize_counts(c_rows)
            mode_scores[mode] = c_scores
            wt_counts: dict[str, int] = {}
            for r in c_rows:
                _note_chain(r['residue1']['auth_chain'])
                _note_chain(r['residue2']['auth_chain'])
                w = str(r.get('welltype') or 'unknown')
                wt_counts[w] = wt_counts.get(w, 0) + 1
            summary['welltype_counts'] = wt_counts
            summary['has_5adens'] = _file_path(layout, f'_{mode}_5adens') is not None
            mode_summaries[mode] = summary

    for rr in repair_rows:
        if rr.get('is_observed') and rr.get('auth_chain'):
            _note_chain(rr['auth_chain'])

    available_scans = {
        'singleresidue_mutations': _file_path(layout, '_singleresidue_mutations') is not None,
        'mutational_contact_mutations': _file_path(layout, '_mutational_mutations') is not None,
    }

    receipt = layout['receipt'] or {}
    has_any = any(bool(v) for v in mode_scores.values()) or bool(available_scans["singleresidue_mutations"])
    return {
        "contract": RESULT_CONTRACT,
        "stats_status": "not_computed" if has_any else "ready",
        "stats_unavailable_reason": None,
        "stats_run": None,
        "stale": False,
        "analysis_run_id": None,
        "histogram_bins": 20,
        "shared_bins": False,
        "mutation_scan_statistics": None,
        "model_id": MODEL_ID,
        "prefix": layout["prefix"],
        "settings": receipt.get("settings"),
        "source": receipt.get("source"),
        "package_version": receipt.get("package_version"),
        "image_digest": receipt.get("image_digest"),
        "passes": receipt.get("passes") or [],
        "thresholds": NATIVE_THRESHOLDS,
        "available_modes": available_modes,
        "available_scans": available_scans,
        "chains": chains_seen,
        "mode_summaries": mode_summaries,
        "hotspots": hotspots,
        "repair": repair_info,
        "artifacts": list_native_artifacts(root),
    }


def read_residues(
    root: Path,
    *,
    chain: str | None = None,
    state: str | None = None,
    include_rebuilt: bool = True,
) -> dict[str, Any]:
    layout = _resolve_layout(root)
    repair_by_key, _ = _load_repair_map(layout)
    sr_rows = _parse_singleresidue(layout, repair_by_key)
    mut_dens = {(r["chain"], r["res_idx"]): r for r in _parse_5adens(layout, "mutational", repair_by_key)}
    cfg_dens = {(r["chain"], r["res_idx"]): r for r in _parse_5adens(layout, "configurational", repair_by_key)}

    merged: list[dict[str, Any]] = []
    dens_keys = ("total", "n_highly", "n_neutral", "n_minimally", "rel_highly", "rel_neutral", "rel_minimally")
    if sr_rows:
        for row in sr_rows:
            key = (row["chain"], row["res_idx"])
            item = dict(row)
            if key in mut_dens:
                item["mutational_5adens"] = {k: mut_dens[key][k] for k in dens_keys}
            if key in cfg_dens:
                item["configurational_5adens"] = {k: cfg_dens[key][k] for k in dens_keys}
            merged.append(item)
    else:
        keys = sorted(set(mut_dens) | set(cfg_dens), key=lambda k: (k[0], k[1]))
        for key in keys:
            ident = _resolve_residue_identity(key[0], key[1], repair_by_key)
            item = {**ident, "aa": None, "frst_index": None, "frst_state": None}
            if key in mut_dens:
                item["mutational_5adens"] = {k: mut_dens[key][k] for k in dens_keys}
            if key in cfg_dens:
                item["configurational_5adens"] = {k: cfg_dens[key][k] for k in dens_keys}
            merged.append(item)

    filtered = []
    for item in merged:
        if not include_rebuilt and not item.get("is_observed", True):
            continue
        if chain and item.get("auth_chain") != chain and item.get("chain") != chain:
            continue
        if state and item.get("frst_state") != state:
            continue
        filtered.append(item)

    return {
        "contract": RESULT_CONTRACT,
        "total": len(filtered),
        "thresholds": NATIVE_THRESHOLDS["singleresidue"],
        "residues": filtered,
    }


def read_singleresidue_mutations(
    root: Path,
    *,
    chain: str | None = None,
    res_idx: int | None = None,
    auth_seq: int | None = None,
) -> dict[str, Any]:
    layout = _resolve_layout(root)
    path = _file_path(layout, "_singleresidue_mutations")
    if path is None:
        raise FrustratometerReadError("Single-residue mutation scan was not produced for this job")
    repair_by_key, _ = _load_repair_map(layout)
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return {"contract": RESULT_CONTRACT, "total": 0, "amino_acids": list(_AA_ORDER), "mutations": []}
    header = lines[0].split()
    col = {name: i for i, name in enumerate(header)}
    rows: list[dict[str, Any]] = []
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 7:
            continue
        r_num, r_ins = _parse_res_token(parts[col.get("Res", 0)])
        ch = parts[col.get("ChainRes", 1)]
        if r_num is None:
            continue
        ident = _resolve_residue_identity(ch, r_num, repair_by_key, ins_code=r_ins)
        if chain and ident["auth_chain"] != chain and ident["chain"] != chain:
            continue
        if res_idx is not None and ident["res_idx"] != res_idx:
            continue
        if auth_seq is not None and ident["auth_seq"] != auth_seq:
            continue
        frst_index = _safe_float(parts[col.get("FrstIndex", 6)])
        effective_index = frst_index if ident["is_observed"] else None
        rows.append({
            **ident,
            "aa_native": parts[col.get("AA_native", 2)],
            "aa_mutant": parts[col.get("AA_mutant", 3)],
            "native_energy": _safe_float(parts[col.get("NativeEnergy", 4)]),
            "mutant_energy": _safe_float(parts[col.get("MutantEnergy", 5)]),
            "frst_index": effective_index,
            "frst_state": classify_frustration_index("singleresidue", effective_index),
        })
    return {
        "contract": RESULT_CONTRACT,
        "total": len(rows),
        "amino_acids": list(_AA_ORDER),
        "thresholds": NATIVE_THRESHOLDS["singleresidue"],
        "mutations": rows,
    }


def read_contacts(
    root: Path,
    *,
    mode: str = "mutational",
    chain: str | None = None,
    res_idx: int | None = None,
    state: str | None = None,
    welltype: str | None = None,
    min_abs_index: float | None = None,
    offset: int = 0,
    limit: int = 500,
) -> dict[str, Any]:
    if mode not in ("mutational", "configurational", "smooth"):
        raise FrustratometerReadError(f"Unsupported contact mode: {mode!r}")
    layout = _resolve_layout(root)
    repair_by_key, _ = _load_repair_map(layout)
    all_rows = _parse_contacts(layout, mode, repair_by_key)
    if not all_rows and _file_path(layout, f"_{mode}") is None:
        raise FrustratometerReadError(f"Mode {mode!r} was not computed for this job")
    wt_filter = str(welltype or "").strip().lower()
    filtered: list[dict[str, Any]] = []
    for row in all_rows:
        if chain:
            c1 = row["residue1"]["auth_chain"]
            c2 = row["residue2"]["auth_chain"]
            if chain not in {c1, c2, row["chain1"], row["chain2"]}:
                continue
        if res_idx is not None and res_idx not in {row["res1"], row["res2"]}:
            continue
        if state and row.get("frst_state") != state:
            continue
        if wt_filter:
            if wt_filter in {"direct", "water_mediated"}:
                if row.get("welltype_group") != wt_filter:
                    continue
            elif str(row.get("welltype") or "").lower() != wt_filter:
                continue
        if min_abs_index is not None:
            fi = row.get("frst_index")
            if fi is None or abs(float(fi)) < float(min_abs_index):
                continue
        filtered.append(row)
    total = len(filtered)
    start = max(0, int(offset))
    end = start + max(1, min(int(limit), 5000))
    return {
        "contract": RESULT_CONTRACT,
        "mode": mode,
        "thresholds": NATIVE_THRESHOLDS[mode],
        "total": total,
        "offset": start,
        "limit": end - start,
        "has_mutational_contact_scan": (
            mode == "mutational" and _file_path(layout, "_mutational_mutations") is not None
        ),
        "contacts": filtered[start:end],
    }


def read_density(
    root: Path,
    *,
    mode: str = "mutational",
    chain: str | None = None,
) -> dict[str, Any]:
    if mode not in ("mutational", "configurational"):
        raise FrustratometerReadError(
            f"5A density is only available for mutational and configurational modes, not {mode!r}"
        )
    layout = _resolve_layout(root)
    if _file_path(layout, f"_{mode}_5adens") is None:
        raise FrustratometerReadError(f"5A density for mode {mode!r} was not computed for this job")
    repair_by_key, _ = _load_repair_map(layout)
    rows = _parse_5adens(layout, mode, repair_by_key)
    if chain:
        rows = [r for r in rows if r.get("auth_chain") == chain or r.get("chain") == chain]
    return {
        "contract": RESULT_CONTRACT,
        "mode": mode,
        "total": len(rows),
        "density": rows,
    }


def read_contact_mutations(
    root: Path,
    *,
    chain1: str,
    res1: int,
    chain2: str,
    res2: int,
) -> dict[str, Any]:
    """On-demand streaming read of the 20x20 per-contact mutational matrix for one contact.

    Joins against <stem>.<ext>_mutational to obtain DecoyEnergy and SDEnergy and computes
    FrstIndex = (DecoyEnergy - MutantEnergy) / SDEnergy (None if SDEnergy < 1e-8 or non-finite).
    """
    layout = _resolve_layout(root)
    mut_scan_path = _file_path(layout, "_mutational_mutations")
    if mut_scan_path is None:
        raise FrustratometerReadError("Per-contact 20x20 mutational scan was not enabled for this job")
    mut_path = _file_path(layout, "_mutational")
    if mut_path is None:
        raise FrustratometerReadError("Mutational contact table is missing")

    repair_by_key, _ = _load_repair_map(layout)
    contacts = _parse_contacts(layout, "mutational", repair_by_key)

    def _matches_pair(c: dict[str, Any]) -> bool:
        r1_ok = (
            c["res1"] == res1 and (c["chain1"] == chain1 or c["residue1"]["auth_chain"] == chain1)
        ) or (c["residue1"]["auth_seq"] == res1 and c["residue1"]["auth_chain"] == chain1)
        r2_ok = (
            c["res2"] == res2 and (c["chain2"] == chain2 or c["residue2"]["auth_chain"] == chain2)
        ) or (c["residue2"]["auth_seq"] == res2 and c["residue2"]["auth_chain"] == chain2)
        return r1_ok and r2_ok

    contact = next((c for c in contacts if _matches_pair(c)), None)
    if contact is None:
        raise FrustratometerReadError(f"Contact ({chain1}:{res1}, {chain2}:{res2}) not found in mutational table")

    target_r1 = str(contact.get("raw_res1", contact["res1"]))
    target_r2 = str(contact.get("raw_res2", contact["res2"]))
    target_c1 = str(contact["chain1"])
    target_c2 = str(contact["chain2"])
    target_aa1 = str(contact.get("aa1") or "")
    target_aa2 = str(contact.get("aa2") or "")
    decoy_energy = contact.get("decoy_energy")
    sd_energy = contact.get("sd_energy")
    can_compute_fi = (
        contact.get("is_observed", True)
        and decoy_energy is not None
        and sd_energy is not None
        and math.isfinite(decoy_energy)
        and math.isfinite(sd_energy)
        and abs(sd_energy) >= _SD_EPSILON
    )

    cells: list[dict[str, Any]] = []
    with mut_scan_path.open("r", encoding="utf-8") as handle:
        header_line = handle.readline()
        if not header_line:
            raise FrustratometerReadError("Empty mutational_mutations file")
        header = header_line.split()
        col = {name: i for i, name in enumerate(header)}
        i_r1 = col.get("Res1", 0)
        i_r2 = col.get("Res2", 1)
        i_c1 = col.get("ChainRes1", 2)
        i_c2 = col.get("ChainRes2", 3)
        i_aa1_nat = col.get("AA1_native", 4)
        i_aa2_nat = col.get("AA2_native", 5)
        i_aa1_mut = col.get("AA1_mutant", 6)
        i_aa2_mut = col.get("AA2_mutant", 7)
        i_nat_e = col.get("NativeEnergy", 8)
        i_mut_e = col.get("MutantEnergy", 9)
        matched_block = False
        for line in handle:
            parts = line.split()
            if len(parts) < 10:
                continue
            if (
                parts[i_r1] == target_r1
                and parts[i_r2] == target_r2
                and parts[i_c1] == target_c1
                and parts[i_c2] == target_c2
                and (not target_aa1 or parts[i_aa1_nat] == target_aa1)
                and (not target_aa2 or parts[i_aa2_nat] == target_aa2)
            ):
                matched_block = True
                nat_e = _safe_float(parts[i_nat_e])
                mut_e = _safe_float(parts[i_mut_e])
                fi: float | None = None
                if can_compute_fi and mut_e is not None:
                    raw_fi = (float(decoy_energy) - float(mut_e)) / float(sd_energy)
                    if math.isfinite(raw_fi):
                        fi = raw_fi
                cells.append({
                    "aa1_native": parts[i_aa1_nat],
                    "aa2_native": parts[i_aa2_nat],
                    "aa1_mutant": parts[i_aa1_mut],
                    "aa2_mutant": parts[i_aa2_mut],
                    "native_energy": nat_e,
                    "mutant_energy": mut_e,
                    "frst_index": fi,
                    "frst_state": classify_frustration_index("mutational", fi),
                })
            elif matched_block:
                break

    if not cells:
        raise FrustratometerReadError(
            f"No 20x20 mutation rows found for contact ({target_c1}:{target_r1}, {target_c2}:{target_r2})"
        )

    return {
        "contract": RESULT_CONTRACT,
        "mode": "mutational",
        "thresholds": NATIVE_THRESHOLDS["mutational"],
        "amino_acids": list(_AA_ORDER),
        "contact": contact,
        "fi_available": can_compute_fi,
        "total": len(cells),
        "cells": cells,
    }
