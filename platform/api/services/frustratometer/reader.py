"""On-demand native output reader for PyTorch Frustratometer.

Parses <stem>.done/FrustrationData/*, repair_map.tsv, source_residue_map.tsv,
repair.log, and run_receipt.json directly from disk without any SQLite cache.
"""
from __future__ import annotations

import hashlib
import json
import math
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


def _load_repair_map(layout: dict[str, Any]) -> tuple[dict[tuple[str, int], dict[str, Any]], list[dict[str, Any]]]:
    source_map = _load_source_residue_map(layout["source_map_path"])
    rm_path = _file_path(layout, ".repair_map.tsv")
    by_key: dict[tuple[str, int], dict[str, Any]] = {}
    all_rows: list[dict[str, Any]] = []
    if rm_path is None:
        return by_key, all_rows
    lines = rm_path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return by_key, all_rows
    header = lines[0].split("\t")
    idx_map = {name.strip(): i for i, name in enumerate(header)}
    for line in lines[1:]:
        if not line.strip():
            continue
        parts = line.split("\t")

        def _col(name: str) -> str:
            pos = idx_map.get(name)
            return parts[pos].strip() if pos is not None and pos < len(parts) else ""

        new_idx = _safe_int(_col("new_idx"))
        orig_idx = _safe_int(_col("orig_idx"))
        chain = _col("chain")
        res_idx = _safe_int(_col("res_idx"))
        auth_seq = _safe_int(_col("auth_seq"))
        ins_code = _col("ins_code")
        if ins_code in {".", "?"}:
            ins_code = ""
        status = _col("status") or "original"
        auth_chain = chain
        label_chain: str | None = None
        label_seq: int | None = None
        if orig_idx is not None and orig_idx in source_map:
            src = source_map[orig_idx]
            if src.get("auth_chain"):
                auth_chain = src["auth_chain"]
            if auth_seq is None and src.get("auth_seq") is not None:
                auth_seq = src["auth_seq"]
            if not ins_code and src.get("ins_code"):
                ins_code = src["ins_code"]
            label_chain = src.get("label_chain")
            label_seq = src.get("label_seq")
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
        }
        all_rows.append(entry)
        if res_idx is not None and chain:
            by_key[(chain, res_idx)] = entry
    return by_key, all_rows


def _resolve_residue_identity(
    chain: str,
    res_idx: int,
    repair_by_key: dict[tuple[str, int], dict[str, Any]],
) -> dict[str, Any]:
    mapped = repair_by_key.get((chain, res_idx))
    if mapped is None:
        return {
            "chain": chain,
            "res_idx": res_idx,
            "auth_chain": chain,
            "auth_seq": None,
            "ins_code": "",
            "label_chain": None,
            "label_seq": None,
            "status": "unmapped",
            "is_observed": False,
            "label": f"{chain}:[unmapped:{res_idx}]",
        }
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
    repair_by_key: dict[tuple[str, int], dict[str, Any]],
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
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 8:
            continue
        res_idx = _safe_int(parts[col.get("Res", 0)])
        chain = parts[col.get("ChainRes", 1)]
        if res_idx is None:
            continue
        ident = _resolve_residue_identity(chain, res_idx, repair_by_key)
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
    repair_by_key: dict[tuple[str, int], dict[str, Any]],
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
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 9:
            continue
        res_idx = _safe_int(parts[col.get("Res", 0)])
        chain = parts[col.get("ChainRes", 1)]
        if res_idx is None:
            continue
        ident = _resolve_residue_identity(chain, res_idx, repair_by_key)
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
    repair_by_key: dict[tuple[str, int], dict[str, Any]],
) -> list[dict[str, Any]]:
    if mode not in ("mutational", "configurational", "smooth"):
        raise FrustratometerReadError(f"Unsupported contact frustration mode: {mode!r}")
    path = _file_path(layout, f"_{mode}")
    if path is None:
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return []
    header = lines[0].split()
    col = {name: i for i, name in enumerate(header)}
    out: list[dict[str, Any]] = []
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 14:
            continue
        res1 = _safe_int(parts[col.get("Res1", 0)])
        res2 = _safe_int(parts[col.get("Res2", 1)])
        ch1 = parts[col.get("ChainRes1", 2)]
        ch2 = parts[col.get("ChainRes2", 3)]
        if res1 is None or res2 is None:
            continue
        id1 = _resolve_residue_identity(ch1, res1, repair_by_key)
        id2 = _resolve_residue_identity(ch2, res2, repair_by_key)
        frst_index = _safe_float(parts[col.get("FrstIndex", 11)])
        welltype = parts[col.get("Welltype", 12)]
        raw_state = parts[col.get("FrstState", 13)]
        both_observed = bool(id1["is_observed"] and id2["is_observed"])
        effective_index = frst_index if both_observed else None
        frst_state = classify_frustration_index(mode, effective_index)
        out.append({
            "mode": mode,
            "res1": res1,
            "res2": res2,
            "chain1": ch1,
            "chain2": ch2,
            "residue1": id1,
            "residue2": id2,
            "density_res1": _safe_float(parts[col.get("DensityRes1", 4)]),
            "density_res2": _safe_float(parts[col.get("DensityRes2", 5)]),
            "aa1": parts[col.get("AA1", 6)],
            "aa2": parts[col.get("AA2", 7)],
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


def _populate_toolkit_summaries(
    mode_scores: dict[str, list[float]],
    mode_summaries: dict[str, dict[str, Any]],
    *,
    identity_seed: str,
    histogram_bins: int = 20,
    shared_bins: bool = False,
    recompute: bool = False,
) -> dict[str, Any]:
    from services.stats_toolkit_client import (
        STATS_TOOLKIT_UNAVAILABLE_REASON,
        StatsToolkitError,
        StatsToolkitUnavailableError,
        get_stats_toolkit_client,
    )

    columns = {mode: vals for mode, vals in mode_scores.items() if vals}
    bins = max(2, min(200, int(histogram_bins)))
    shared = bool(shared_bins)
    if not columns:
        return {
            'stats_status': 'ready',
            'stats_unavailable_reason': None,
            'stats_run': None,
            'histogram_bins': bins,
            'shared_bins': shared,
        }

    idem_key: str | None = None
    if not recompute:
        digest_src = json.dumps(
            {'seed': identity_seed, 'bins': bins, 'shared': shared, 'counts': {k: len(v) for k, v in sorted(columns.items())}},
            sort_keys=True,
        )
        idem_key = 'frustratometer-summary-' + hashlib.sha256(digest_src.encode('utf-8')).hexdigest()[:24]

    try:
        client = get_stats_toolkit_client()
        run_ref, outputs = client.run_tool(
            None,
            'descriptive.summary',
            {'columns': columns, 'histogram_bins': bins, 'shared_bins': shared},
            idempotency_key=idem_key,
        )
    except (StatsToolkitUnavailableError, StatsToolkitError):
        return {
            'stats_status': 'unavailable',
            'stats_unavailable_reason': STATS_TOOLKIT_UNAVAILABLE_REASON,
            'stats_run': None,
            'histogram_bins': bins,
            'shared_bins': shared,
        }

    out_cols = outputs.get('columns') if isinstance(outputs, dict) else None
    if isinstance(out_cols, dict):
        for mode, col in out_cols.items():
            if mode not in mode_summaries or not isinstance(col, dict):
                continue
            target = mode_summaries[mode]
            target['mean_frst_index'] = _round_opt(col.get('mean'))
            target['median_frst_index'] = _round_opt(col.get('median'))
            target['std_frst_index'] = _round_opt(col.get('std'))
            target['min_frst_index'] = _round_opt(col.get('min'))
            target['max_frst_index'] = _round_opt(col.get('max'))
            target['q1_frst_index'] = _round_opt(col.get('q1'))
            target['q3_frst_index'] = _round_opt(col.get('q3'))
            target['iqr_frst_index'] = _round_opt(col.get('iqr'))
            hist = col.get('histogram')
            if isinstance(hist, dict):
                target['histogram'] = hist

    return {
        'stats_status': 'ready',
        'stats_unavailable_reason': None,
        'stats_run': run_ref,
        'histogram_bins': bins,
        'shared_bins': shared,
    }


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


def read_summary(
    root: Path,
    *,
    hotspot_limit: int = 20,
    histogram_bins: int = 20,
    shared_bins: bool = False,
    recompute: bool = False,
) -> dict[str, Any]:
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
    seed_src = json.dumps(receipt.get('artifacts') or str(layout['pkg_dir']), sort_keys=True)
    stats_meta = _populate_toolkit_summaries(
        mode_scores,
        mode_summaries,
        identity_seed=seed_src,
        histogram_bins=histogram_bins,
        shared_bins=shared_bins,
        recompute=recompute,
    )
    return {
        'contract': RESULT_CONTRACT,
        **stats_meta,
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
        r_idx = _safe_int(parts[col.get("Res", 0)])
        ch = parts[col.get("ChainRes", 1)]
        if r_idx is None:
            continue
        ident = _resolve_residue_identity(ch, r_idx, repair_by_key)
        if chain and ident["auth_chain"] != chain and ident["chain"] != chain:
            continue
        if res_idx is not None and r_idx != res_idx:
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

    target_r1 = str(contact["res1"])
    target_r2 = str(contact["res2"])
    target_c1 = str(contact["chain1"])
    target_c2 = str(contact["chain2"])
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
