from __future__ import annotations

import csv
import gzip
import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any, Dict, Iterable, List, Mapping, Optional

from paths import get_data_root, get_results_dir, resolve_runtime_data_path

SIDECAR_FILENAME = "_design_arrays.json.gz"
SIDECAR_SCHEMA_VERSION = 1
HEAVY_ARRAY_FIELDS = (
    "residue_plddt",
    "interface_residues",
    "proteinbase_raw_evaluations",
    "ppiflow_stage_dumps",
)


def _attr_or_key(obj: Any, key: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, Mapping):
        return obj.get(key)
    try:
        from sqlalchemy import inspect as sa_inspect

        state = sa_inspect(obj)
        if hasattr(state, "unloaded") and key in state.unloaded:
            return None
    except Exception:
        pass
    return getattr(obj, key, None)


def _safe_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _normalize_plddt_sequence(values: Any) -> Optional[List[float]]:
    if values is None:
        return None
    if hasattr(values, "tolist"):
        values = values.tolist()
    if not isinstance(values, (list, tuple)) or not values:
        return None
    parsed: List[float] = []
    for item in values:
        num = _safe_float(item)
        if num is None:
            continue
        parsed.append(round(num, 4))
    if not parsed:
        return None
    # Normalize fraction-scale (0..1) arrays to canonical 0..100 pLDDT scale.
    if max(parsed) <= 1.0 and min(parsed) >= 0.0:
        parsed = [round(v * 100.0, 2) for v in parsed]
    else:
        parsed = [round(v, 2) for v in parsed]
    return parsed


def _resolve_base_data_dir(data_dir: Optional[str | Path] = None) -> Path:
    if data_dir is not None:
        return Path(data_dir).expanduser().resolve()
    env_data_dir = str(os.getenv("BMS_DATA_DIR") or "").strip()
    if env_data_dir:
        return Path(env_data_dir).expanduser().resolve()
    return get_data_root().resolve()


def get_job_arrays_sidecar_path(
    job_id: str,
    *,
    data_dir: Optional[str | Path] = None,
) -> Path:
    """Canonical per-job compressed JSON sidecar path: $BMS_DATA_DIR/results/<job_id>/_design_arrays.json.gz."""
    safe_job_id = str(job_id).strip()
    if not safe_job_id:
        raise ValueError("job_id is required for design arrays sidecar")
    return _resolve_base_data_dir(data_dir) / "results" / safe_job_id / SIDECAR_FILENAME


def resolve_job_arrays_sidecar_paths(
    job_id: str,
    *,
    job_output_dir: Optional[str | Path] = None,
    data_dir: Optional[str | Path] = None,
) -> List[Path]:
    """Ordered candidate locations for reading an existing per-job _design_arrays.json.gz sidecar."""
    candidates: List[Path] = []
    safe_job_id = str(job_id or "").strip()
    if safe_job_id:
        candidates.append(get_job_arrays_sidecar_path(safe_job_id, data_dir=data_dir))
        if data_dir is None:
            candidates.append(get_results_dir() / safe_job_id / SIDECAR_FILENAME)
    if job_output_dir:
        try:
            out = resolve_runtime_data_path(str(job_output_dir))
            candidates.append(out / SIDECAR_FILENAME)
        except Exception:
            pass
    deduped: List[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = str(path)
        if key not in seen:
            seen.add(key)
            deduped.append(path)
    return deduped


def _read_gzip_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            payload = json.load(fh)
        return payload if isinstance(payload, dict) else None
    except Exception:
        return None


def _atomic_write_gzip_json(path: Path, payload: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, separators=(",", ":"), sort_keys=True, default=str).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix="._design_arrays_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as raw_fh:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw_fh, compresslevel=6, mtime=0) as gz:
                gz.write(encoded)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path


def load_job_design_arrays(
    job_id: str,
    *,
    job_output_dir: Optional[str | Path] = None,
    data_dir: Optional[str | Path] = None,
) -> Dict[str, Dict[str, Any]]:
    """Load the full per-job heavy arrays mapping ``{design_id: {field: payload}}``."""
    for candidate in resolve_job_arrays_sidecar_paths(job_id, job_output_dir=job_output_dir, data_dir=data_dir):
        payload = _read_gzip_json(candidate)
        if not payload:
            continue
        designs = payload.get("designs")
        if isinstance(designs, dict):
            return {str(k): dict(v) for k, v in designs.items() if isinstance(v, Mapping)}
    return {}


def save_job_design_arrays(
    job_id: str,
    entries: Mapping[str, Mapping[str, Any]],
    *,
    merge: bool = True,
    data_dir: Optional[str | Path] = None,
) -> Path:
    """Persist heavy arrays for one or more designs into the single per-job ``_design_arrays.json.gz``."""
    target = get_job_arrays_sidecar_path(job_id, data_dir=data_dir)
    existing: Dict[str, Dict[str, Any]] = {}
    if merge:
        existing = load_job_design_arrays(job_id, data_dir=data_dir)
    for design_id, fields in entries.items():
        if not design_id or not isinstance(fields, Mapping):
            continue
        bucket = existing.setdefault(str(design_id), {})
        for key, value in fields.items():
            if value is not None:
                bucket[str(key)] = value
    payload = {
        "schema_version": SIDECAR_SCHEMA_VERSION,
        "job_id": str(job_id),
        "designs": existing,
    }
    return _atomic_write_gzip_json(target, payload)


def save_design_arrays(
    job_id: str,
    design_id: str,
    payload: Mapping[str, Any],
    *,
    merge: bool = True,
    data_dir: Optional[str | Path] = None,
) -> Path:
    """Persist heavy arrays for a single design into its owning job's ``_design_arrays.json.gz``."""
    return save_job_design_arrays(job_id, {str(design_id): dict(payload)}, merge=merge, data_dir=data_dir)


def _resolve_existing_path(raw_path: Any) -> Optional[Path]:
    if not raw_path:
        return None
    try:
        candidate = resolve_runtime_data_path(str(raw_path))
        if candidate.is_file():
            return candidate
    except Exception:
        pass
    try:
        raw = Path(str(raw_path)).expanduser()
        if raw.is_file():
            return raw
    except Exception:
        pass
    return None


def _extract_plddt_from_npz(path: Path) -> Optional[List[float]]:
    try:
        import numpy as np

        with np.load(path, allow_pickle=False) as data:
            for key in ("plddt", "residue_plddt", "token_plddt", "atom_plddts", "plddts"):
                if key in data:
                    arr = data[key]
                    if getattr(arr, "ndim", 0) == 1 and arr.size > 0:
                        return _normalize_plddt_sequence(arr)
            for key in data.files:
                arr = data[key]
                if getattr(arr, "ndim", 0) == 1 and arr.size > 0:
                    return _normalize_plddt_sequence(arr)
    except Exception:
        return None
    return None


def _extract_plddt_from_json(path: Path) -> Optional[List[float]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    for key in ("residue_plddt", "plddt_per_residue", "token_plddt", "token_plddts", "plddts", "plddt"):
        candidate = payload.get(key)
        if isinstance(candidate, list) and candidate:
            normalized = _normalize_plddt_sequence(candidate)
            if normalized:
                return normalized
    return None


def _extract_plddt_from_pdb_text(path: Path) -> Optional[List[float]]:
    ca_scores: List[float] = []
    residue_accum: Dict[tuple[str, str], List[float]] = {}
    residue_order: List[tuple[str, str]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith("ENDMDL"):
                    break
                if not (line.startswith("ATOM  ") or line.startswith("HETATM")):
                    continue
                if len(line) < 66:
                    continue
                bfactor = _safe_float(line[60:66].strip())
                if bfactor is None:
                    continue
                atom_name = line[12:16].strip()
                if line.startswith("ATOM  ") and atom_name == "CA":
                    ca_scores.append(bfactor)
                chain_id = line[21:22].strip()
                res_key = (chain_id, line[22:27].strip())
                if res_key not in residue_accum:
                    residue_accum[res_key] = []
                    residue_order.append(res_key)
                residue_accum[res_key].append(bfactor)
    except Exception:
        return None
    if ca_scores:
        return _normalize_plddt_sequence(ca_scores)
    if residue_order:
        means = [sum(residue_accum[k]) / len(residue_accum[k]) for k in residue_order if residue_accum[k]]
        return _normalize_plddt_sequence(means)
    return None


def _extract_plddt_from_cif_text(path: Path) -> Optional[List[float]]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return None
    headers: List[str] = []
    in_atom_site = False
    ca_scores: List[float] = []
    residue_accum: Dict[tuple[str, str], List[float]] = {}
    residue_order: List[tuple[str, str]] = []
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line == "loop_":
            headers = []
            in_atom_site = False
            continue
        if line.startswith("_atom_site."):
            headers.append(line)
            in_atom_site = True
            continue
        if in_atom_site and (line.startswith("_") or line.startswith("data_")):
            break
        if in_atom_site and headers:
            tokens = line.split()
            if len(tokens) < len(headers):
                continue
            row = dict(zip(headers, tokens))
            model_num = row.get("_atom_site.pdbx_PDB_model_num")
            if model_num and model_num not in {"1", ".", "?"}:
                continue
            b_val = _safe_float(row.get("_atom_site.B_iso_or_equiv"))
            if b_val is None:
                continue
            atom_id = (row.get("_atom_site.label_atom_id") or row.get("_atom_site.auth_atom_id") or "").strip("'" + '"')
            group_pdb = (row.get("_atom_site.group_PDB") or "ATOM").strip()
            if group_pdb == "ATOM" and atom_id == "CA":
                ca_scores.append(b_val)
            chain_id = row.get("_atom_site.auth_asym_id") or row.get("_atom_site.label_asym_id") or ""
            seq_id = row.get("_atom_site.auth_seq_id") or row.get("_atom_site.label_seq_id") or ""
            res_key = (chain_id, seq_id)
            if res_key not in residue_accum:
                residue_accum[res_key] = []
                residue_order.append(res_key)
            residue_accum[res_key].append(b_val)
    if ca_scores:
        return _normalize_plddt_sequence(ca_scores)
    if residue_order:
        means = [sum(residue_accum[k]) / len(residue_accum[k]) for k in residue_order if residue_accum[k]]
        return _normalize_plddt_sequence(means)
    return None


def _extract_plddt_from_structure_file(structure_path: Path) -> Optional[List[float]]:
    try:
        from services.structure_utils import get_residue_plddt

        _avg, per_residue = get_residue_plddt(structure_path)
        normalized = _normalize_plddt_sequence(per_residue)
        if normalized:
            return normalized
    except Exception:
        pass
    suffix = structure_path.suffix.lower()
    if suffix == ".pdb":
        return _extract_plddt_from_pdb_text(structure_path)
    if suffix in {".cif", ".mmcif"}:
        return _extract_plddt_from_cif_text(structure_path)
    return None


def _confidence_plddt_artifact_paths(design: Any) -> List[Path]:
    paths: List[Path] = []
    cm = _attr_or_key(design, "confidence_metrics")
    if isinstance(cm, Mapping):
        for container_key in ("core_protein_candidate_artifacts",):
            block = cm.get(container_key)
            if isinstance(block, Mapping):
                entry = block.get("plddt")
                if isinstance(entry, Mapping) and entry.get("path"):
                    resolved = _resolve_existing_path(entry.get("path"))
                    if resolved is not None:
                        paths.append(resolved)
        cps = cm.get("core_protein_scientific")
        if isinstance(cps, Mapping):
            artifacts = cps.get("artifacts")
            if isinstance(artifacts, Mapping):
                entry = artifacts.get("plddt")
                if isinstance(entry, Mapping) and entry.get("path"):
                    resolved = _resolve_existing_path(entry.get("path"))
                    if resolved is not None:
                        paths.append(resolved)
    json_path = _resolve_existing_path(_attr_or_key(design, "json_path"))
    if json_path is not None:
        paths.append(json_path)
    pdb_path = _resolve_existing_path(_attr_or_key(design, "pdb_path"))
    if pdb_path is not None:
        parent = pdb_path.parent
        stem = pdb_path.stem
        for sibling in (
            parent / f"plddt_{stem}.npz",
            parent / f"{stem}_plddt.npz",
            parent / f"{stem}_full_data.json",
        ):
            if sibling.is_file():
                paths.append(sibling)
    return paths


def load_residue_plddt(
    design: Any,
    *,
    job: Any = None,
    data_dir: Optional[str | Path] = None,
) -> Optional[List[float]]:
    """Lazy loader for per-residue pLDDT array.

    Resolution order:
      1. Inline ``design.residue_plddt`` column if present and non-empty.
      2. Per-job compressed sidecar ``_design_arrays.json.gz``.
      3. Direct read from existing confidence NPZ/JSON or structure PDB/mmCIF on disk.
    """
    inline = _attr_or_key(design, "residue_plddt")
    normalized = _normalize_plddt_sequence(inline)
    if normalized:
        return normalized

    job_id = _attr_or_key(design, "job_id") or _attr_or_key(job, "id")
    design_id = _attr_or_key(design, "id")
    job_output_dir = _attr_or_key(job, "output_dir")
    if job_id and design_id:
        sidecar = load_job_design_arrays(str(job_id), job_output_dir=job_output_dir, data_dir=data_dir)
        entry = sidecar.get(str(design_id))
        if isinstance(entry, Mapping):
            from_sidecar = _normalize_plddt_sequence(entry.get("residue_plddt"))
            if from_sidecar:
                return from_sidecar

    for artifact_path in _confidence_plddt_artifact_paths(design):
        suffix = artifact_path.suffix.lower()
        if suffix == ".npz":
            values = _extract_plddt_from_npz(artifact_path)
            if values:
                return values
        elif suffix == ".json":
            values = _extract_plddt_from_json(artifact_path)
            if values:
                return values

    pdb_path = _resolve_existing_path(_attr_or_key(design, "pdb_path"))
    if pdb_path is not None:
        return _extract_plddt_from_structure_file(pdb_path)
    return None


def _parse_residue_csv_list(raw: Any) -> List[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str):
        return [tok.strip() for tok in raw.split(",") if tok.strip()]
    return []


def load_interface_residues(
    design: Any,
    *,
    job: Any = None,
    data_dir: Optional[str | Path] = None,
) -> Optional[Dict[str, Any]]:
    """Lazy loader for per-design interface residue lists."""
    job_id = _attr_or_key(design, "job_id") or _attr_or_key(job, "id")
    design_id = _attr_or_key(design, "id")
    job_output_dir = _attr_or_key(job, "output_dir")
    if job_id and design_id:
        sidecar = load_job_design_arrays(str(job_id), job_output_dir=job_output_dir, data_dir=data_dir)
        entry = sidecar.get(str(design_id))
        if isinstance(entry, Mapping) and isinstance(entry.get("interface_residues"), Mapping):
            return dict(entry["interface_residues"])

    cm = _attr_or_key(design, "confidence_metrics")
    if isinstance(cm, Mapping):
        if isinstance(cm.get("interface_residues"), Mapping):
            return dict(cm["interface_residues"])
        binder = _parse_residue_csv_list(cm.get("interface_binder_residues") or cm.get("Interface_Binder_Residues"))
        target = _parse_residue_csv_list(cm.get("interface_target_residues") or cm.get("Interface_Target_Residues"))
        if binder or target:
            return {"binder": binder, "target": target}

    # Direct read fallback from BindCraft2 campaign CSVs on disk.
    design_name = str(_attr_or_key(design, "name") or "").strip()
    search_roots: List[Path] = []
    if job_output_dir:
        resolved = _resolve_existing_path(job_output_dir) or Path(str(job_output_dir))
        if resolved.is_dir():
            search_roots.append(resolved)
    pdb_path = _resolve_existing_path(_attr_or_key(design, "pdb_path"))
    if pdb_path is not None:
        for parent in pdb_path.parents[:3]:
            if parent.is_dir():
                search_roots.append(parent)
    for root in search_roots:
        for rel in (
            "bindcraft2/campaign/3_Ranked/!_Ranked.csv",
            "3_Ranked/!_Ranked.csv",
            "bindcraft2/campaign/2_Refolded/!_Refolded.csv",
            "2_Refolded/!_Refolded.csv",
        ):
            csv_path = root / rel
            if not csv_path.is_file():
                continue
            try:
                with csv_path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                    for row in csv.DictReader(fh):
                        if str(row.get("design") or "").strip() == design_name:
                            binder = _parse_residue_csv_list(row.get("Interface_Binder_Residues"))
                            target = _parse_residue_csv_list(row.get("Interface_Target_Residues"))
                            if binder or target:
                                return {"binder": binder, "target": target, "source": str(csv_path.name)}
            except Exception:
                continue
    return None


def load_proteinbase_raw_evaluations(
    design: Any,
    *,
    job: Any = None,
    data_dir: Optional[str | Path] = None,
) -> Optional[List[Any]]:
    """Lazy loader for ProteinBase ``raw_evaluations`` list."""
    cm = _attr_or_key(design, "confidence_metrics")
    if isinstance(cm, Mapping):
        pb = cm.get("proteinbase")
        if isinstance(pb, Mapping) and pb.get("raw_evaluations") is not None:
            from services.storage_blobs import hydrate_if_blob_ref
            hydrated_evals = hydrate_if_blob_ref(pb.get("raw_evaluations"))
            if isinstance(hydrated_evals, list):
                return list(hydrated_evals)

    job_id = _attr_or_key(design, "job_id") or _attr_or_key(job, "id")
    design_id = _attr_or_key(design, "id")
    job_output_dir = _attr_or_key(job, "output_dir")
    if job_id and design_id:
        sidecar = load_job_design_arrays(str(job_id), job_output_dir=job_output_dir, data_dir=data_dir)
        entry = sidecar.get(str(design_id))
        if isinstance(entry, Mapping) and isinstance(entry.get("proteinbase_raw_evaluations"), list):
            return list(entry["proteinbase_raw_evaluations"])
    return None


def load_ppiflow_stage_dumps(
    design: Any,
    *,
    job: Any = None,
    data_dir: Optional[str | Path] = None,
) -> Optional[Dict[str, Any]]:
    """Lazy loader for PPIFlow per-stage dump payloads."""
    job_id = _attr_or_key(design, "job_id") or _attr_or_key(job, "id")
    design_id = _attr_or_key(design, "id")
    job_output_dir = _attr_or_key(job, "output_dir")
    if job_id and design_id:
        sidecar = load_job_design_arrays(str(job_id), job_output_dir=job_output_dir, data_dir=data_dir)
        entry = sidecar.get(str(design_id))
        if isinstance(entry, Mapping) and isinstance(entry.get("ppiflow_stage_dumps"), Mapping):
            return dict(entry["ppiflow_stage_dumps"])

    prov = _attr_or_key(design, "provenance")
    if isinstance(prov, Mapping) and isinstance(prov.get("ppiflow"), Mapping):
        return dict(prov["ppiflow"])
    cm = _attr_or_key(design, "confidence_metrics")
    if isinstance(cm, Mapping) and isinstance(cm.get("ppiflow"), Mapping):
        return dict(cm["ppiflow"])

    json_path = _resolve_existing_path(_attr_or_key(design, "json_path"))
    if json_path is not None:
        try:
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                return payload
        except Exception:
            pass
    return None


def load_design_array(
    design: Any,
    field: str,
    *,
    job: Any = None,
    data_dir: Optional[str | Path] = None,
) -> Any:
    if field == "residue_plddt":
        return load_residue_plddt(design, job=job, data_dir=data_dir)
    if field == "interface_residues":
        return load_interface_residues(design, job=job, data_dir=data_dir)
    if field in {"proteinbase_raw_evaluations", "proteinbase.raw_evaluations"}:
        return load_proteinbase_raw_evaluations(design, job=job, data_dir=data_dir)
    if field in {"ppiflow_stage_dumps", "ppiflow"}:
        return load_ppiflow_stage_dumps(design, job=job, data_dir=data_dir)
    job_id = _attr_or_key(design, "job_id") or _attr_or_key(job, "id")
    design_id = _attr_or_key(design, "id")
    if job_id and design_id:
        sidecar = load_job_design_arrays(str(job_id), job_output_dir=_attr_or_key(job, "output_dir"), data_dir=data_dir)
        entry = sidecar.get(str(design_id))
        if isinstance(entry, Mapping):
            return entry.get(field)
    return None


def offload_design_heavy_arrays(
    design: Any,
    *,
    job_id: Optional[str] = None,
    data_dir: Optional[str | Path] = None,
    strip_from_design: bool = False,
) -> Dict[str, Any]:
    """Copy heavy per-design arrays into the per-job ``_design_arrays.json.gz`` sidecar."""
    resolved_job_id = str(job_id or _attr_or_key(design, "job_id") or "").strip()
    design_id = str(_attr_or_key(design, "id") or "").strip()
    if not resolved_job_id or not design_id:
        return {"written": False, "fields": []}

    to_store: Dict[str, Any] = {}
    plddt = _normalize_plddt_sequence(_attr_or_key(design, "residue_plddt"))
    if plddt:
        to_store["residue_plddt"] = plddt

    cm = _attr_or_key(design, "confidence_metrics")
    if isinstance(cm, Mapping):
        if isinstance(cm.get("interface_residues"), Mapping):
            to_store["interface_residues"] = dict(cm["interface_residues"])
        pb = cm.get("proteinbase")
        if isinstance(pb, Mapping) and isinstance(pb.get("raw_evaluations"), list) and pb["raw_evaluations"]:
            to_store["proteinbase_raw_evaluations"] = list(pb["raw_evaluations"])

    prov = _attr_or_key(design, "provenance")
    if isinstance(prov, Mapping) and isinstance(prov.get("ppiflow"), Mapping):
        ppiflow_dump = dict(prov["ppiflow"])
        if ppiflow_dump:
            to_store["ppiflow_stage_dumps"] = ppiflow_dump

    if not to_store:
        return {"written": False, "fields": []}

    sidecar_path = save_design_arrays(resolved_job_id, design_id, to_store, merge=True, data_dir=data_dir)
    if strip_from_design and not isinstance(design, Mapping):
        if "residue_plddt" in to_store and hasattr(design, "residue_plddt"):
            design.residue_plddt = None
        if "proteinbase_raw_evaluations" in to_store and isinstance(design.confidence_metrics, dict):
            cm_copy = dict(design.confidence_metrics)
            pb_copy = dict(cm_copy.get("proteinbase") or {})
            pb_copy.pop("raw_evaluations", None)
            cm_copy["proteinbase"] = pb_copy
            design.confidence_metrics = cm_copy
    return {"written": True, "path": str(sidecar_path), "fields": sorted(to_store.keys())}
